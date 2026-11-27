"""Headless UE 5.8 live-bridge verifier and GPU screenshot capture for Stage 3B."""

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

MAP_PATH = "/Game/Gate3/Maps/Map_Gate3_Live"
QA_DIR = Path(r"E:\Projects\fm27-renderer\recordings\ue5\qa_stage3b")
EXPECTED_OFFSETS_PATH = Path(r"E:\Projects\fm27-renderer\recordings\ue5\expected_bind_offsets.json")


def look_at_rotator(cam_pos: tuple[float, float, float], target: tuple[float, float, float]) -> unreal.Rotator:
    dx, dy, dz = target[0] - cam_pos[0], target[1] - cam_pos[1], target[2] - cam_pos[2]
    yaw = math.degrees(math.atan2(dy, dx))
    pitch = math.degrees(math.atan2(dz, math.hypot(dx, dy)))
    return unreal.Rotator(0.0, pitch, yaw)


def quat_abs_dot_err(a: tuple[float, float, float, float], b: list[float]) -> float:
    dot = abs(a[0] * b[0] + a[1] * b[1] + a[2] * b[2] + a[3] * b[3])
    return 1.0 - min(1.0, dot)


def main() -> None:
    mode = os.environ.get("FM27_STAGE3B_CLIP_MODE", "openplay").strip().lower()
    QA_DIR.mkdir(parents=True, exist_ok=True)

    level_sub = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    if not level_sub.load_level(MAP_PATH):
        raise RuntimeError(f"Failed to load {MAP_PATH}")
    world = level_sub.get_current_level().get_world()

    all_actors = actor_sub.get_all_level_actors()
    bridge = next((a for a in all_actors if isinstance(a, unreal.FM27LiveBridgeActor)), None)
    cam_actor = next((a for a in all_actors if a.get_actor_label() == "BroadcastCamera"), None)
    if bridge is None or cam_actor is None:
        raise RuntimeError("Missing FM27LiveBridgeActor or BroadcastCamera in Map_Gate3_Live")

    if not bridge.initialize_live_rig():
        raise RuntimeError("FM27LiveBridgeActor.initialize_live_rig() returned False")

    # 1. Verify C++ A-pose BindOffsets[0..35] match Python converter.py exactly
    if EXPECTED_OFFSETS_PATH.exists():
        expected = json.loads(EXPECTED_OFFSETS_PATH.read_text(encoding="utf-8"))
        max_off_err = 0.0
        for idx, exp_q in enumerate(expected):
            q = bridge.get_retarg_bind_offset(idx) if hasattr(bridge, "get_retarg_bind_offset") else bridge.get_retarget_bind_offset(idx)
            err = quat_abs_dot_err((float(q.x), float(q.y), float(q.z), float(q.w)), exp_q)
            if err > max_off_err:
                max_off_err = err
        unreal.log(f"Stage3B BindOffset max quat error vs Python converter.py = {max_off_err:.2e}")
        if max_off_err > 1e-4:
            raise RuntimeError(f"BindOffset mismatch vs Python reference: {max_off_err:.2e}")

    # 2. Connect to shared memory and pump frames until >= 40 frames received (or 15s timeout)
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
        f"Stage3B [{mode}] connected: frames={frames_rx}, tear_failures={tear_fails}, "
        f"on_pitch_players={on_pitch_players}, compute_ms={compute_ms:.3f}, hud='{bridge.get_hud_status_line()}'"
    )
    if frames_rx < 30 or tear_fails != 0 or on_pitch_players != 22:
        raise RuntimeError(
            f"Live poll assertion failed: frames={frames_rx}, tears={tear_fails}, on_pitch={on_pitch_players}"
        )

    # Verify officials toggle shows 25 entities (22 players + 1 ref + 2 assistant refs), then restore
    bridge.toggle_officials()
    on_pitch_with_off = int(bridge.get_visible_on_pitch_count())
    if on_pitch_with_off != 25:
        raise RuntimeError(f"Expected 25 entities with officials toggled ON, got {on_pitch_with_off}")
    bridge.toggle_officials()

    # Deterministic 3D spatial checks (feet vs ground plane Z=0, ball radius Z>=10cm, head height)
    pose_comps = [
        comp
        for a in unreal.GameplayStatics.get_all_actors_of_class(world, unreal.Actor)
        if not a.get_editor_property("hidden")
        for comp in a.get_components_by_class(unreal.FM27PoseableMeshComponent)
    ]
    if len(pose_comps) != 22:
        raise RuntimeError(f"Expected 22 visible FM27PoseableMeshComponent instances, found {len(pose_comps)}")

    foot_z_vals = []
    head_z_vals = []
    min_foot_pairs = []
    for pc in pose_comps:
        fl = pc.get_socket_transform("foot_l", unreal.RelativeTransformSpace.RTS_WORLD).translation
        fr = pc.get_socket_transform("foot_r", unreal.RelativeTransformSpace.RTS_WORLD).translation
        hd = pc.get_socket_transform("head", unreal.RelativeTransformSpace.RTS_WORLD).translation
        foot_z_vals.extend((float(fl.z), float(fr.z)))
        min_foot_pairs.append(min(float(fl.z), float(fr.z)))
        head_z_vals.append(float(hd.z))

    bpos_check = bridge.get_latest_ball_location_cm()
    if float(bpos_check.z) < 9.5 or not math.isfinite(float(bpos_check.x)):
        raise RuntimeError(f"Ball location invalid: {bpos_check}")
    min_foot_pairs_sorted = sorted(min_foot_pairs)
    median_lower_foot_z = min_foot_pairs_sorted[len(min_foot_pairs_sorted) // 2]
    min_foot_z = min(foot_z_vals)
    max_lower_foot_z = max(min_foot_pairs)
    min_head_z = min(head_z_vals)
    max_head_z = max(head_z_vals)
    unreal.log(
        f"Stage3B spatial check: ball=({bpos_check.x:.1f},{bpos_check.y:.1f},{bpos_check.z:.1f})cm, "
        f"lower_foot_z min={min_foot_z:.2f}cm med={median_lower_foot_z:.2f}cm max={max_lower_foot_z:.2f}cm, "
        f"head_z=[{min_head_z:.1f}, {max_head_z:.1f}]cm"
    )
    if min_foot_z < -15.0 or median_lower_foot_z > 30.0 or min_head_z < 80.0:
        raise RuntimeError(
            f"Spatial sanity check failed: min_foot_z={min_foot_z:.2f}, med_lower_foot_z={median_lower_foot_z:.2f}, min_head_z={min_head_z:.2f}"
        )

    # 3. Render GPU inspection screenshots via SceneCapture2D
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
        if not pixels:
            raise RuntimeError(f"read_render_target returned empty for {out_path.name}")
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
        png_bytes = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")
        out_path.write_bytes(png_bytes)

    def snap(filename: str) -> None:
        cam_loc = cam_actor.get_actor_location()
        cam_rot = cam_actor.get_actor_rotation()
        hfov = float(cam_actor.get_cine_camera_component().get_horizontal_field_of_view())
        snap_at(filename, cam_loc, cam_rot, hfov)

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

    try:
        bpos = bridge.get_latest_ball_location_cm()
        bx, by = float(bpos.x), float(bpos.y)
        # Find nearest visible player to the ball so close-up always frames both ball and players
        nearest_px, nearest_py = bx, by
        best_dist2 = 1e18
        for pc in pose_comps:
            ploc = pc.get_owner().get_actor_location()
            dx, dy = float(ploc.x) - bx, float(ploc.y) - by
            d2 = dx * dx + dy * dy
            if d2 < best_dist2:
                best_dist2 = d2
                nearest_px, nearest_py = float(ploc.x), float(ploc.y)

        if mode == "openplay":
            snap("qa3b_01_live_broadcast_openplay.png")
            mid_x, mid_y = 0.5 * (bx + nearest_px), 0.5 * (by + nearest_py)
            close_loc = unreal.Vector(mid_x + 550.0, mid_y - 680.0, 210.0)
            snap_at(
                "qa3b_02_live_closeup_players.png",
                close_loc,
                look_at_rotator((float(close_loc.x), float(close_loc.y), 210.0), (mid_x, mid_y, 95.0)),
                48.0,
            )
            cam_before = (cam_actor.get_actor_location(), cam_actor.get_cine_camera_component().get_editor_property("current_focal_length"))
            bridge.toggle_camera_mode()
            bridge.poll_and_apply_now(dt)
            cam_after = (cam_actor.get_actor_location(), cam_actor.get_cine_camera_component().get_editor_property("current_focal_length"))
            unreal.log(f"Stage3B camera toggle: BroadcastTV={cam_before[0]} f={cam_before[1]:.2f}mm -> FM27Live={cam_after[0]} f={cam_after[1]:.2f}mm")
            snap("qa3b_03_live_fm27cam_mode.png")
            bridge.toggle_camera_mode()
        else:
            close_loc = unreal.Vector(bx + 780.0, by - 680.0, 220.0)
            snap_at(
                "qa3b_04_live_shot_save.png",
                close_loc,
                look_at_rotator((float(close_loc.x), float(close_loc.y), 220.0), (bx - 80.0, by, 100.0)),
                48.0,
            )
    except Exception:
        unreal.log_error("Stage 3B QA capture failed:\n" + traceback.format_exc())
        raise
    finally:
        cap.destroy_actor()
        unreal.RenderingLibrary.release_render_target2d(rt)

    report = {
        "mode": mode,
        "frames_received": frames_rx,
        "tear_failures": tear_fails,
        "skipped_frames": int(bridge.get_skipped_frames()),
        "on_pitch_players": on_pitch_players,
        "on_pitch_with_officials": on_pitch_with_off,
        "last_tick_compute_ms": compute_ms,
        "ball_cm": [float(bpos_check.x), float(bpos_check.y), float(bpos_check.z)],
        "lower_foot_z_cm": {
            "min": min_foot_z,
            "median": median_lower_foot_z,
            "max": max_lower_foot_z,
        },
        "head_z_cm": {"min": min_head_z, "max": max_head_z},
        "hud_line": str(bridge.get_hud_status_line()),
    }
    (QA_DIR / f"report_{mode}.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    unreal.log(f"Stage3B [{mode}] VERIFY COMPLETE!")


if __name__ == "__main__":
    main()
