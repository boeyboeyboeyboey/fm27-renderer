"""Headless UE 5.8 Stage B1 verification: human player body, Sortitoutsi 3D kits, Cloth shader, front/back close-ups."""

from __future__ import annotations

import json
import math
from pathlib import Path
import struct
import time
import traceback
import unreal
import zlib

ROOT = Path(r"E:\Projects\fm27-renderer")
MAP_PATH = "/Game/Gate3/Maps/Map_Gate3_Live"
QA_DIR = ROOT / "recordings" / "ue5" / "qa_stage_b1"


def look_at_rotator(cam_pos: tuple[float, float, float], target: tuple[float, float, float]) -> unreal.Rotator:
    dx, dy, dz = target[0] - cam_pos[0], target[1] - cam_pos[1], target[2] - cam_pos[2]
    yaw = math.degrees(math.atan2(dy, dx))
    pitch = math.degrees(math.atan2(dz, math.hypot(dx, dy)))
    return unreal.Rotator(0.0, pitch, yaw)


def main() -> None:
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

    mesh_asset = bridge.get_editor_property("player_mesh_asset")
    mesh_path = mesh_asset.get_path_name() if mesh_asset else "None"
    unreal.log(f"StageB1 PlayerMeshAsset = {mesh_path}")
    if "SKM_FM27_Player_Headless" not in mesh_path:
        raise RuntimeError(f"Expected SKM_FM27_Player_Headless on bridge, got {mesh_path}")

    # Pump frames until >= 45 frames received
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
    if frames_rx < 30 or tear_fails != 0 or on_pitch_players != 22:
        raise RuntimeError(f"Live poll assertion failed: frames={frames_rx}, tears={tear_fails}, on_pitch={on_pitch_players}")

    pose_comps = [
        comp
        for a in unreal.GameplayStatics.get_all_actors_of_class(world, unreal.Actor)
        if not a.get_editor_property("hidden")
        for comp in a.get_components_by_class(unreal.FM27PoseableMeshComponent)
    ]
    if len(pose_comps) != 22:
        raise RuntimeError(f"Expected 22 visible pose components, found {len(pose_comps)}")

    # Check foot grounding and material bindings
    min_foot_pairs = []
    actor_scales = []
    pelvis_zs = []
    arsenal_outfield = []
    arsenal_gk = []
    brighton_outfield = []
    for pc in pose_comps:
        owner = pc.get_owner()
        sc = owner.get_actor_scale3d()
        actor_scales.append(float(sc.x))
        pelvis_z = float(pc.get_socket_transform("pelvis", unreal.RelativeTransformSpace.RTS_WORLD).translation.z)
        pelvis_zs.append(pelvis_z)
        if not (0.85 <= sc.x <= 1.25) or not (60.0 <= pelvis_z <= 125.0):
            raise RuntimeError(
                f"Player scale/pelvis regression on {owner.get_actor_label()}: "
                f"actor_scale={sc}, pelvis_z_cm={pelvis_z:.2f}"
            )
        fl = pc.get_socket_transform("foot_l", unreal.RelativeTransformSpace.RTS_WORLD).translation
        fr = pc.get_socket_transform("foot_r", unreal.RelativeTransformSpace.RTS_WORLD).translation
        min_foot_pairs.append(min(float(fl.z), float(fr.z)))
        kit_mat = pc.get_material(1)
        if kit_mat is not None:
            # Check BaseColor fallback R vs B to separate Brighton (blue) from Arsenal (red) and GK
            col = kit_mat.get_vector_parameter_value("BaseColor")
            if col.r > 0.45 and col.b < 0.2:
                arsenal_outfield.append(pc)
            elif col.b > 0.35 and col.r < 0.2:
                brighton_outfield.append(pc)
            else:
                arsenal_gk.append(pc)
    min_foot_pairs.sort()
    median_lower_foot_z = min_foot_pairs[len(min_foot_pairs) // 2]

    # Render helper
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

    def snap_player_front_back(pc: unreal.FM27PoseableMeshComponent, prefix: str) -> None:
        # Derive torso back vector from BackShirtNumber's outward +Z normal (or actor -forward fallback)
        pelvis_xf = pc.get_socket_transform("pelvis", unreal.RelativeTransformSpace.RTS_WORLD)
        px, py = float(pelvis_xf.translation.x), float(pelvis_xf.translation.y)
        owner = pc.get_owner()
        num_comps = owner.get_components_by_class(unreal.StaticMeshComponent)
        if num_comps:
            back_vec = num_comps[0].get_up_vector()
            fx, fy = -float(back_vec.x), -float(back_vec.y)
        else:
            fwd = owner.get_actor_forward_vector()
            fx, fy = float(fwd.x), float(fwd.y)
        norm = math.hypot(fx, fy)
        if norm < 1e-4:
            fx, fy = 1.0, 0.0
        else:
            fx, fy = fx / norm, fy / norm

        # Full-body Front view (head neck-cut down to boots on grass)
        cam_front = unreal.Vector(px + fx * 340.0, py + fy * 340.0, 108.0)
        snap_at(
            f"{prefix}_front.png",
            cam_front,
            look_at_rotator((float(cam_front.x), float(cam_front.y), float(cam_front.z)), (px, py, 86.0)),
            48.0,
        )
        # Full-body Back view
        cam_back = unreal.Vector(px - fx * 340.0, py - fy * 340.0, 112.0)
        snap_at(
            f"{prefix}_back.png",
            cam_back,
            look_at_rotator((float(cam_back.x), float(cam_back.y), float(cam_back.z)), (px, py, 86.0)),
            48.0,
        )
        # Tight Chest & Back Number close-ups (crest, sponsor, collar, weave, shirt number)
        if "602_home" in prefix:
            cam_cf = unreal.Vector(px + fx * 185.0, py + fy * 185.0, 122.0)
            snap_at(
                f"{prefix}_chest.png",
                cam_cf,
                look_at_rotator((float(cam_cf.x), float(cam_cf.y), float(cam_cf.z)), (px, py, 118.0)),
                44.0,
            )
            cam_cb = unreal.Vector(px - fx * 185.0, py - fy * 185.0, 126.0)
            snap_at(
                f"{prefix}_upper_back.png",
                cam_cb,
                look_at_rotator((float(cam_cb.x), float(cam_cb.y), float(cam_cb.z)), (px, py, 122.0)),
                44.0,
            )

    try:
        bridge.set_lighting_preset(1)  # Daylight
        snap_at(
            "b1_01_broadcast_daylight.png",
            cam_actor.get_actor_location(),
            cam_actor.get_actor_rotation(),
            float(cam_actor.get_cine_camera_component().get_horizontal_field_of_view()),
        )

        # Pick Arsenal outfield player nearest midfield/ball
        bpos = bridge.get_latest_ball_location_cm()
        target_arsenal = min(
            arsenal_outfield or pose_comps,
            key=lambda c: (
                (float(c.get_owner().get_actor_location().x) - float(bpos.x)) ** 2
                + (float(c.get_owner().get_actor_location().y) - float(bpos.y)) ** 2
            ),
        )
        snap_player_front_back(target_arsenal, "b1_02_arsenal_602_home")

        if brighton_outfield:
            target_brighton = min(
                brighton_outfield,
                key=lambda c: (
                    (float(c.get_owner().get_actor_location().x) - float(bpos.x)) ** 2
                    + (float(c.get_owner().get_actor_location().y) - float(bpos.y)) ** 2
                ),
            )
            snap_player_front_back(target_brighton, "b1_03_brighton_618_home")

        if arsenal_gk:
            # Find GK on +X or -X end with grey/green GK kit
            gk_pc = max(arsenal_gk, key=lambda c: float(c.get_owner().get_actor_location().x))
            snap_player_front_back(gk_pc, "b1_04_gk")

    except Exception:
        unreal.log_error("Stage B1 QA capture failed:\n" + traceback.format_exc())
        raise
    finally:
        cap.destroy_actor()
        unreal.RenderingLibrary.release_render_target2d(rt)

    sample_pc = target_arsenal
    slot_names = [str(n) for n in sample_pc.get_material_slot_names()] if hasattr(sample_pc, "get_material_slot_names") else []
    use_tex_vals = {}
    for idx, label in ((0, "slot0"), (1, "slot1"), (2, "slot2")):
        m = sample_pc.get_material(idx)
        if m is not None and isinstance(m, unreal.MaterialInstanceDynamic):
            parent = m.get_editor_property("parent")
            use_tex_vals[label] = {
                "mat": parent.get_name() if parent else m.get_name(),
                "use_kit_tex": float(m.get_scalar_parameter_value("UseKitTexture")),
            }

    report = {
        "player_mesh": mesh_path,
        "frames_received": frames_rx,
        "tear_failures": tear_fails,
        "on_pitch_players": on_pitch_players,
        "last_tick_compute_ms": compute_ms,
        "median_lower_foot_z_cm": median_lower_foot_z,
        "actor_scale_range": [min(actor_scales), max(actor_scales)],
        "pelvis_z_range_cm": [min(pelvis_zs), max(pelvis_zs)],
        "arsenal_outfield_count": len(arsenal_outfield),
        "brighton_outfield_count": len(brighton_outfield),
        "gk_count": len(arsenal_gk),
        "sample_slot_names": slot_names,
        "sample_materials": use_tex_vals,
    }
    (QA_DIR / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    unreal.log(f"Stage B1 VERIFY COMPLETE: {json.dumps(report)}")


if __name__ == "__main__":
    main()
