"""Headless UE 5.8 Stage 3C live-bridge, visual QA, and drop-in GLB verification script."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import struct
import time
import traceback
import unreal
import zlib

ROOT = Path(r"E:\Projects\fm27-renderer")
MAP_PATH = "/Game/Gate3/Maps/Map_Gate3_Live"
QA_DIR = ROOT / "recordings" / "ue5" / "qa_stage3c"
EXPECTED_OFFSETS_PATH = ROOT / "recordings" / "ue5" / "expected_bind_offsets.json"
SAMPLE_STADIUM_DIR = ROOT / "stadiums" / "_test_sample"
FACES_GLB_DIR = ROOT / "faces" / "glb"


def look_at_rotator(cam_pos: tuple[float, float, float], target: tuple[float, float, float]) -> unreal.Rotator:
    dx, dy, dz = target[0] - cam_pos[0], target[1] - cam_pos[1], target[2] - cam_pos[2]
    yaw = math.degrees(math.atan2(dy, dx))
    pitch = math.degrees(math.atan2(dz, math.hypot(dx, dy)))
    return unreal.Rotator(0.0, pitch, yaw)


def quat_abs_dot_err(a: tuple[float, float, float, float], b: list[float]) -> float:
    dot = abs(a[0] * b[0] + a[1] * b[1] + a[2] * b[2] + a[3] * b[3])
    return 1.0 - min(1.0, dot)


def main() -> None:
    mode = os.environ.get("FM27_STAGE3C_CLIP_MODE", "openplay").strip().lower()
    QA_DIR.mkdir(parents=True, exist_ok=True)

    level_sub = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    if not level_sub.load_level(MAP_PATH):
        raise RuntimeError(f"Failed to load {MAP_PATH}")
    world = level_sub.get_current_level().get_world()

    all_actors = actor_sub.get_all_level_actors()
    bridge = next((a for a in all_actors if isinstance(a, unreal.FM27LiveBridgeActor)), None)
    cam_actor = next((a for a in all_actors if a.get_actor_label() == "BroadcastCamera"), None)
    default_stadium = next((a for a in all_actors if a.get_actor_label() == "DefaultStadiumRoot"), None)
    if bridge is None or cam_actor is None or default_stadium is None:
        raise RuntimeError("Missing FM27LiveBridgeActor, BroadcastCamera, or DefaultStadiumRoot in Map_Gate3_Live")

    if not bridge.initialize_live_rig():
        raise RuntimeError("FM27LiveBridgeActor.initialize_live_rig() returned False")

    # 1. Verify BindOffsets[0..35]
    if EXPECTED_OFFSETS_PATH.exists():
        expected = json.loads(EXPECTED_OFFSETS_PATH.read_text(encoding="utf-8"))
        max_off_err = 0.0
        for idx, exp_q in enumerate(expected):
            q = bridge.get_retarget_bind_offset(idx)
            err = quat_abs_dot_err((float(q.x), float(q.y), float(q.z), float(q.w)), exp_q)
            max_off_err = max(max_off_err, err)
        unreal.log(f"Stage3C BindOffset max quat error = {max_off_err:.2e}")
        if max_off_err > 1e-4:
            raise RuntimeError(f"BindOffset mismatch: {max_off_err:.2e}")

    # 2. Pump frames until >= 45 frames received
    deadline = time.perf_counter() + 15.0
    dt = 1.0 / 60.0
    while time.perf_counter() < deadline:
        bridge.poll_and_apply_now(dt)
        if bridge.is_bridge_connected() and bridge.get_frames_received() >= 45:
            break
        time.sleep(0.012)

    if not bridge.is_bridge_connected():
        raise RuntimeError("Bridge failed to connect to Local\\FM27_LiveBridge_v1")

    frames_rx = int(bridge.get_frames_received())
    tear_fails = int(bridge.get_tear_failures())
    on_pitch_players = int(bridge.get_visible_on_pitch_count())
    compute_ms = float(bridge.get_last_tick_compute_ms())
    unreal.log(
        f"Stage3C [{mode}] connected: frames={frames_rx}, tears={tear_fails}, "
        f"players={on_pitch_players}, compute_ms={compute_ms:.3f}, hud='{bridge.get_hud_status_line()}'"
    )
    if frames_rx < 30 or tear_fails != 0 or on_pitch_players != 22:
        raise RuntimeError(f"Live poll assertion failed: frames={frames_rx}, tears={tear_fails}, on_pitch={on_pitch_players}")

    # Officials toggle check
    bridge.toggle_officials()
    if int(bridge.get_visible_on_pitch_count()) != 25:
        raise RuntimeError("Officials toggle ON did not yield 25 entities")
    bridge.toggle_officials()
    if int(bridge.get_visible_on_pitch_count()) != 22:
        raise RuntimeError("Officials toggle OFF did not restore 22 entities")

    # Paused camera snap check: toggle without calling poll_and_apply_now! (0 Broadcast TV -> 1 FM27 Live -> 2 Free-Fly -> 0 Broadcast TV)
    cam_loc_before = cam_actor.get_actor_location()
    cam_f_before = float(cam_actor.get_cine_camera_component().get_editor_property("current_focal_length"))
    bridge.toggle_camera_mode()
    if int(bridge.get_camera_mode()) != 1:
        raise RuntimeError(f"Expected CameraMode 1 after first C toggle, got {bridge.get_camera_mode()}")
    cam_loc_after = cam_actor.get_actor_location()
    cam_f_after = float(cam_actor.get_cine_camera_component().get_editor_property("current_focal_length"))
    cam_dist = math.sqrt(
        (float(cam_loc_after.x) - float(cam_loc_before.x)) ** 2
        + (float(cam_loc_after.y) - float(cam_loc_before.y)) ** 2
        + (float(cam_loc_after.z) - float(cam_loc_before.z)) ** 2
    )
    focal_delta = abs(cam_f_after - cam_f_before)
    if cam_dist <= 1.0 and focal_delta <= 0.1:
        raise RuntimeError(f"Camera toggle did not snap immediately while paused (dist={cam_dist:.2f}, df={focal_delta:.2f})")
    bridge.toggle_camera_mode()
    if int(bridge.get_camera_mode()) != 2:
        raise RuntimeError(f"Expected CameraMode 2 after second C toggle, got {bridge.get_camera_mode()}")
    bridge.toggle_camera_mode()
    if int(bridge.get_camera_mode()) != 0:
        raise RuntimeError(f"Expected CameraMode 0 after third C toggle, got {bridge.get_camera_mode()}")

    # Ball height & pose spatial checks
    pose_comps = [
        comp
        for a in unreal.GameplayStatics.get_all_actors_of_class(world, unreal.Actor)
        if not a.get_editor_property("hidden")
        for comp in a.get_components_by_class(unreal.FM27PoseableMeshComponent)
    ]
    if len(pose_comps) != 22:
        raise RuntimeError(f"Expected 22 visible pose components, found {len(pose_comps)}")

    foot_z_vals = []
    min_foot_pairs = []
    for pc in pose_comps:
        fl = pc.get_socket_transform("foot_l", unreal.RelativeTransformSpace.RTS_WORLD).translation
        fr = pc.get_socket_transform("foot_r", unreal.RelativeTransformSpace.RTS_WORLD).translation
        foot_z_vals.extend((float(fl.z), float(fr.z)))
        min_foot_pairs.append(min(float(fl.z), float(fr.z)))
    min_foot_pairs.sort()
    median_lower_foot_z = min_foot_pairs[len(min_foot_pairs) // 2]

    bpos = bridge.get_latest_ball_location_cm()
    unreal.log(f"Stage3C spatial: ball=({bpos.x:.1f}, {bpos.y:.1f}, {bpos.z:.1f}) cm, med_lower_foot_z={median_lower_foot_z:.2f} cm")
    if mode == "shotsave":
        # Ball in shotsave clip is near ground around 11-12 cm at start/end or in flight
        if float(bpos.z) < 10.5 or float(bpos.z) > 450.0:
            raise RuntimeError(f"Unexpected ball Z in shotsave: {bpos.z}")
    else:
        if float(bpos.z) < 10.5:
            raise RuntimeError(f"Ball Z below ground threshold: {bpos.z}")

    # Render QA PNGs
    rt = unreal.RenderingLibrary.create_render_target2d(
        world, 1280, 720, unreal.TextureRenderTargetFormat.RTF_RGBA8_SRGB
    )
    cap = actor_sub.spawn_actor_from_class(unreal.SceneCapture2D, unreal.Vector(0, 0, 500), unreal.Rotator(0, 0, 0))
    cc = cap.capture_component2d
    cc.set_editor_property("texture_target", rt)
    cc.set_editor_property("capture_source", unreal.SceneCaptureSource.SCS_FINAL_TONE_CURVE_HDR)
    cc.set_editor_property("capture_every_frame", False)
    cc.set_editor_property("capture_on_movement", False)

    def write_png_from_rt(out_path: Path) -> None:
        pixels = unreal.RenderingLibrary.read_render_target(world, rt, normalize=False)
        w, h = 1280, 720
        raw = bytearray()
        for y in range(h):
            raw.append(0)
            row_start = y * w
            for x in range(w):
                c = pixels[row_start + x]
                raw.extend((int(c.r) & 0xFF, int(c.g) & 0xFF, int(c.b) & 0xFF, 255))

        def chunk(tag: bytes, data: bytes) -> bytes:
            return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

        ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
        idat = zlib.compress(bytes(raw), 6)
        out_path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b""))

    def snap_at(filename: str, loc: unreal.Vector, rot: unreal.Rotator, hfov: float) -> None:
        cap.set_actor_location_and_rotation(loc, rot, False, False)
        cc.set_editor_property("fov_angle", hfov)
        cc.capture_scene()
        out_file = QA_DIR / filename
        if out_file.exists():
            out_file.unlink()
        unreal.RenderingLibrary.export_render_target(world, rt, str(QA_DIR), filename)
        if not out_file.exists():
            write_png_from_rt(out_file)
        if not out_file.exists() or out_file.stat().st_size < 1000:
            raise RuntimeError(f"Screenshot export failed for {out_file}")
        unreal.log(f"Captured {filename} ({out_file.stat().st_size} B)")

    def snap_broadcast(filename: str) -> None:
        snap_at(
            filename,
            cam_actor.get_actor_location(),
            cam_actor.get_actor_rotation(),
            float(cam_actor.get_cine_camera_component().get_horizontal_field_of_view()),
        )

    dropin_ok = False
    restore_ok = False
    realfaces_loaded_count = 0
    try:
        bx, by = float(bpos.x), float(bpos.y)
        # Find nearest player to ball AND view from behind their back so we verify shirt numbers + ball + boots
        best_pc = None
        best_d2 = 1e18
        for pc in pose_comps:
            pl = pc.get_owner().get_actor_location()
            d2 = (float(pl.x) - bx) ** 2 + (float(pl.y) - by) ** 2
            if d2 < best_d2:
                best_d2 = d2
                best_pc = pc

        if mode == "openplay":
            bridge.set_lighting_preset(1)  # Daylight
            snap_broadcast("qa3c_01_broadcast_daylight.png")

            # Close-up behind player's back looking toward player + ball + grass
            p_act = best_pc.get_owner()
            ploc = p_act.get_actor_location()
            fwd = p_act.get_actor_forward_vector()
            cam_close = unreal.Vector(
                float(ploc.x) - float(fwd.x) * 320.0 + float(fwd.y) * 90.0,
                float(ploc.y) - float(fwd.y) * 320.0 - float(fwd.x) * 90.0,
                165.0,
            )
            target_close = (0.6 * float(ploc.x) + 0.4 * bx, 0.6 * float(ploc.y) + 0.4 * by, 92.0)
            snap_at(
                "qa3c_02_closeup_turf_ball_numbers.png",
                cam_close,
                look_at_rotator((float(cam_close.x), float(cam_close.y), float(cam_close.z)), target_close),
                44.0,
            )

            bridge.set_lighting_preset(3)  # Night Floodlights
            snap_broadcast("qa3c_04_broadcast_floodlights.png")

            bridge.set_lighting_preset(2)  # Golden Hour
            snap_broadcast("qa3c_05_broadcast_golden_hour.png")

            # Goal net at broadcast distance (checks the far-distance net fade stays a stable semi-solid net)
            bridge.set_lighting_preset(1)
            snap_at(
                "qa3c_09_goal_broadcast_range.png",
                unreal.Vector(-1200.0, -5400.0, 2450.0),
                look_at_rotator((-1200.0, -5400.0, 2450.0), (-5435.0, 0.0, 150.0)),
                40.0,
            )

            bridge.set_lighting_preset(1)  # Restore Daylight
            # Capture FM27 Live camera view to prove South-side live match cameras are unobstructed
            bridge.toggle_camera_mode()  # 0 -> 1 (FM27 Live)
            snap_broadcast("qa3c_07_fm27_live_camera.png")
            bridge.toggle_camera_mode()  # 1 -> 2 (Free-Fly)
            bridge.toggle_camera_mode()  # 2 -> 0 (Broadcast TV)

            if SAMPLE_STADIUM_DIR.exists():
                attached = list(default_stadium.get_attached_actors())
                if len(attached) < 40:
                    raise RuntimeError(f"DefaultStadiumRoot missing attached children: {len(attached)}")
                dropin_ok = bool(bridge.load_custom_stadium_for_test(str(SAMPLE_STADIUM_DIR)))
                if not dropin_ok or not bool(default_stadium.get_editor_property("hidden")):
                    raise RuntimeError(f"Drop-in GLB test failed: loaded={dropin_ok}, hidden={default_stadium.get_editor_property('hidden')}")
                if not all(bool(c.get_editor_property("hidden")) for c in attached):
                    raise RuntimeError("Not all DefaultStadiumRoot children were hidden when drop-in GLB loaded")
                snap_at(
                    "qa3c_06_dropin_glb_test.png",
                    unreal.Vector(0.0, -8400.0, 3200.0),
                    look_at_rotator((0.0, -8400.0, 3200.0), (0.0, 200.0, 200.0)),
                    54.0,
                )
                bridge.restore_default_stadium()
                restore_ok = (
                    (not bool(default_stadium.get_editor_property("hidden")))
                    and all(not bool(c.get_editor_property("hidden")) for c in attached)
                )
                if not restore_ok or str(bridge.get_active_stadium_label()) != "Default":
                    raise RuntimeError("Failed restoring DefaultStadiumRoot after GLB test")

            if FACES_GLB_DIR.exists():
                face_glbs = sorted(FACES_GLB_DIR.glob("*.glb"))
                if len(face_glbs) != 78:
                    raise RuntimeError(f"Expected 78 converted RealFaces GLBs in {FACES_GLB_DIR}, found {len(face_glbs)}")
                for fg in face_glbs:
                    if not bool(bridge.test_load_gltf_mesh_file(str(fg), unreal.Vector(0.0, 0.0, 165.0), unreal.Rotator(0.0, 0.0, 90.0))):
                        raise RuntimeError(f"glTFRuntime failed loading RealFaces GLB {fg}")
                    realfaces_loaded_count += 1
                sample_head = FACES_GLB_DIR / "14060325.glb"
                if not sample_head.exists():
                    sample_head = face_glbs[0]
                bridge.test_load_gltf_mesh_file(str(sample_head), unreal.Vector(0.0, 0.0, 165.0), unreal.Rotator(0.0, 0.0, 90.0))
                snap_at(
                    "qa3c_08_realfaces_head_test.png",
                    unreal.Vector(-55.0, -88.0, 184.0),
                    look_at_rotator((-55.0, -88.0, 184.0), (0.0, 0.0, 183.0)),
                    34.0,
                )
                bridge.test_load_gltf_mesh_file("", unreal.Vector(0.0, 0.0, 0.0), unreal.Rotator(0.0, 0.0, 0.0))
                unreal.log(f"Stage3C RealFaces GLB check: loaded {realfaces_loaded_count} / {len(face_glbs)} cleanly")
        else:
            # Trigger goal-net impact ripple at West goal (X=-5435) and capture goal + net + keeper close-up
            bridge.trigger_goal_net_impact_for_test(unreal.Vector(-5435.0, 35.0, 118.0), unreal.Vector(-1.0, 0.0, 0.0))
            snap_at(
                "qa3c_03_goal_net_wear.png",
                unreal.Vector(-3850.0, -1050.0, 290.0),
                look_at_rotator((-3850.0, -1050.0, 290.0), (-5220.0, 0.0, 105.0)),
                46.0,
            )
    except Exception:
        unreal.log_error("Stage 3C QA capture failed:\n" + traceback.format_exc())
        raise
    finally:
        cap.destroy_actor()
        unreal.RenderingLibrary.release_render_target2d(rt)

    disconnect_ok = False
    if mode == "openplay":
        disc_deadline = time.perf_counter() + 25.0
        while time.perf_counter() < disc_deadline:
            bridge.poll_and_apply_now(dt)
            if not bridge.is_bridge_connected():
                disconnect_ok = (int(bridge.get_visible_on_pitch_count()) == 0) and ("WAITING" in str(bridge.get_hud_status_line()))
                break
            time.sleep(0.05)
        if not disconnect_ok:
            raise RuntimeError(f"Disconnect cleanup failed: connected={bridge.is_bridge_connected()}, hud='{bridge.get_hud_status_line()}'")
        unreal.log(f"Stage3C disconnect check: disconnect_ok={disconnect_ok}, hud='{bridge.get_hud_status_line()}'")

    report = {
        "mode": mode,
        "frames_received": frames_rx,
        "tear_failures": tear_fails,
        "skipped_frames": int(bridge.get_skipped_frames()),
        "on_pitch_players": on_pitch_players,
        "last_tick_compute_ms": compute_ms,
        "ball_cm": [float(bpos.x), float(bpos.y), float(bpos.z)],
        "median_lower_foot_z_cm": median_lower_foot_z,
        "paused_camera_snap_dist_cm": cam_dist,
        "paused_camera_snap_focal_delta_mm": focal_delta,
        "dropin_glb_ok": dropin_ok,
        "restore_default_ok": restore_ok,
        "realfaces_loaded_count": realfaces_loaded_count,
        "disconnect_ok": disconnect_ok,
        "hud_line": str(bridge.get_hud_status_line()),
    }
    (QA_DIR / f"report_{mode}.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    unreal.log(f"Stage3C [{mode}] VERIFY COMPLETE!")


if __name__ == "__main__":
    main()
