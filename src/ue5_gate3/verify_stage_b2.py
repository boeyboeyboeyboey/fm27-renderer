"""Headless UE 5.8 Stage B2 verification: FallbackHead neck-socket attachment & per-player SkinTone."""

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
QA_DIR = ROOT / "recordings" / "ue5" / "qa_stage_b2"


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
    head_asset = bridge.get_editor_property("fallback_head_mesh_asset")
    mesh_path = mesh_asset.get_path_name() if mesh_asset else "None"
    head_path = head_asset.get_path_name() if head_asset else "None"
    unreal.log(f"StageB2 PlayerMeshAsset={mesh_path} FallbackHeadMeshAsset={head_path}")
    if "SKM_FM27_Player_Headless" not in mesh_path:
        raise RuntimeError(f"Expected SKM_FM27_Player_Headless, got {mesh_path}")
    if "SM_FM27_FallbackHead" not in head_path:
        raise RuntimeError(f"Expected SM_FM27_FallbackHead, got {head_path}")

    deadline = time.perf_counter() + 15.0
    dt = 1.0 / 60.0
    while time.perf_counter() < deadline:
        bridge.poll_and_apply_now(dt)
        if bridge.is_bridge_connected() and bridge.get_frames_received() >= 45:
            break
        time.sleep(0.012)

    if not bridge.is_bridge_connected():
        raise RuntimeError("Bridge failed to connect to Local\\FM27_LiveBridge_v2")

    frames_rx = int(bridge.get_frames_received())
    tear_fails = int(bridge.get_tear_failures())
    on_pitch_players = int(bridge.get_visible_on_pitch_count())
    compute_ms = float(bridge.get_last_tick_compute_ms())
    if frames_rx < 30 or tear_fails != 0 or on_pitch_players != 22:
        raise RuntimeError(
            f"Live poll assertion failed: frames={frames_rx}, tears={tear_fails}, on_pitch={on_pitch_players}"
        )

    pose_comps = [
        comp
        for a in unreal.GameplayStatics.get_all_actors_of_class(world, unreal.Actor)
        if not a.get_editor_property("hidden")
        for comp in a.get_components_by_class(unreal.FM27PoseableMeshComponent)
    ]
    if len(pose_comps) != 22:
        raise RuntimeError(f"Expected 22 visible pose components, found {len(pose_comps)}")

    fallback_heads_visible = 0
    distinct_skins: set[tuple[int, int, int]] = set()
    head_neck_dists: list[float] = []
    head_horiz_offsets: list[float] = []
    player_records = []

    for pc in pose_comps:
        owner = pc.get_owner()
        label = owner.get_actor_label()
        sc = float(owner.get_actor_scale3d().x)
        sm_comps = owner.get_components_by_class(unreal.StaticMeshComponent)
        head_comp = next((c for c in sm_comps if c.get_name() == "FallbackHead"), None)
        if head_comp is None or not head_comp.is_visible():
            raise RuntimeError(f"Missing or hidden FallbackHead component on {label}")
        fallback_heads_visible += 1

        body_skin = pc.get_material(0)
        head_skin = head_comp.get_material(0)
        if not isinstance(body_skin, unreal.MaterialInstanceDynamic) or not isinstance(head_skin, unreal.MaterialInstanceDynamic):
            raise RuntimeError(f"Expected MID skin materials on {label}")
        col_body = body_skin.get_vector_parameter_value("SkinColor")
        col_head = head_skin.get_vector_parameter_value("SkinColor")
        if (
            abs(float(col_body.r) - float(col_head.r)) > 1e-4
            or abs(float(col_body.g) - float(col_head.g)) > 1e-4
            or abs(float(col_body.b) - float(col_head.b)) > 1e-4
        ):
            raise RuntimeError(f"Body/head SkinColor mismatch on {label}: {col_body} vs {col_head}")

        key = (int(round(col_body.r * 1000)), int(round(col_body.g * 1000)), int(round(col_body.b * 1000)))
        distinct_skins.add(key)

        head_xf = pc.get_socket_transform("head", unreal.RelativeTransformSpace.RTS_WORLD)
        neck02_xf = pc.get_socket_transform("neck_02", unreal.RelativeTransformSpace.RTS_WORLD)
        spine05_xf = pc.get_socket_transform("spine_05", unreal.RelativeTransformSpace.RTS_WORLD)
        fb_loc = head_comp.get_world_location()
        dx = float(fb_loc.x) - float(neck02_xf.translation.x)
        dy = float(fb_loc.y) - float(neck02_xf.translation.y)
        dz = float(fb_loc.z) - float(neck02_xf.translation.z)
        dist = math.sqrt(dx * dx + dy * dy + dz * dz) / max(0.5, sc)
        s_dx = float(fb_loc.x) - float(spine05_xf.translation.x)
        s_dy = float(fb_loc.y) - float(spine05_xf.translation.y)
        s_dz = float(fb_loc.z) - float(spine05_xf.translation.z)
        spine_dist = math.sqrt(s_dx * s_dx + s_dy * s_dy + s_dz * s_dz) / max(0.5, sc)
        head_neck_dists.append(dist)
        head_horiz_offsets.append(spine_dist)
        if not (16.5 <= dist <= 20.5) or spine_dist > 10.0:
            raise RuntimeError(
                f"Head attachment regression on {label}: neck02_dist={dist:.2f} cm, spine05_dist={spine_dist:.2f} cm, "
                f"fb_z={fb_loc.z:.2f}, neck02_z={neck02_xf.translation.z:.2f}, spine05_z={spine05_xf.translation.z:.2f}, head_z={head_xf.translation.z:.2f}"
            )

        lum = 0.2126 * float(col_body.r) + 0.7152 * float(col_body.g) + 0.0722 * float(col_body.b)
        player_records.append((lum, pc, head_comp, col_body))

    if len(distinct_skins) < 5:
        raise RuntimeError(f"Expected >= 5 distinct player SkinColor values, got {len(distinct_skins)}")

    player_records.sort(key=lambda r: r[0])
    darkest = player_records[0]
    lightest = player_records[-1]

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

    def snap_head_views(pc: unreal.FM27PoseableMeshComponent, prefix: str) -> None:
        owner = pc.get_owner()
        head_xf = pc.get_socket_transform("head", unreal.RelativeTransformSpace.RTS_WORLD)
        hx, hy, hz = float(head_xf.translation.x), float(head_xf.translation.y), float(head_xf.translation.z)

        sm_comps = owner.get_components_by_class(unreal.StaticMeshComponent)
        num_comp = next((c for c in sm_comps if c.get_name() == "BackShirtNumber"), None)
        if num_comp is not None:
            back_vec = num_comp.get_up_vector()
            fx, fy = -float(back_vec.x), -float(back_vec.y)
        else:
            fwd = owner.get_actor_forward_vector()
            fx, fy = float(fwd.x), float(fwd.y)
        norm = math.hypot(fx, fy)
        if norm < 1e-4:
            fx, fy = 1.0, 0.0
        else:
            fx, fy = fx / norm, fy / norm
        # Left/right perpendicular vector in XY plane
        rx, ry = -fy, fx
        target = (hx, hy, hz - 6.0)

        cam_front = unreal.Vector(hx + fx * 145.0, hy + fy * 145.0, hz + 2.0)
        snap_at(
            f"{prefix}_front.png",
            cam_front,
            look_at_rotator((float(cam_front.x), float(cam_front.y), float(cam_front.z)), target),
            38.0,
        )
        cam_side = unreal.Vector(hx + rx * 145.0, hy + ry * 145.0, hz + 2.0)
        snap_at(
            f"{prefix}_side.png",
            cam_side,
            look_at_rotator((float(cam_side.x), float(cam_side.y), float(cam_side.z)), target),
            38.0,
        )
        diag_x = (fx * 0.75 + rx * 0.66)
        diag_y = (fy * 0.75 + ry * 0.66)
        cam_34 = unreal.Vector(hx + diag_x * 155.0, hy + diag_y * 155.0, hz + 6.0)
        snap_at(
            f"{prefix}_three_quarter.png",
            cam_34,
            look_at_rotator((float(cam_34.x), float(cam_34.y), float(cam_34.z)), target),
            38.0,
        )

    try:
        bridge.set_lighting_preset(1)  # Daylight
        snap_at(
            "b2_01_broadcast_daylight.png",
            cam_actor.get_actor_location(),
            cam_actor.get_actor_rotation(),
            float(cam_actor.get_cine_camera_component().get_horizontal_field_of_view()),
        )
        snap_head_views(lightest[1], "b2_02_light")
        snap_head_views(darkest[1], "b2_03_dark")
    except Exception:
        unreal.log_error("Stage B2 QA capture failed:\n" + traceback.format_exc())
        raise
    finally:
        cap.destroy_actor()
        unreal.RenderingLibrary.release_render_target2d(rt)

    report = {
        "player_mesh": mesh_path,
        "fallback_head_mesh": head_path,
        "frames_received": frames_rx,
        "tear_failures": tear_fails,
        "on_pitch_players": on_pitch_players,
        "fallback_heads_visible": fallback_heads_visible,
        "distinct_skin_colors": len(distinct_skins),
        "last_tick_compute_ms": compute_ms,
        "head_to_neck02_norm_dist_range_cm": [min(head_neck_dists), max(head_neck_dists)],
        "head_base_to_spine05_norm_max_cm": max(head_horiz_offsets),
        "lightest_skin_rgb": [round(float(lightest[3].r), 3), round(float(lightest[3].g), 3), round(float(lightest[3].b), 3)],
        "darkest_skin_rgb": [round(float(darkest[3].r), 3), round(float(darkest[3].g), 3), round(float(darkest[3].b), 3)],
    }
    (QA_DIR / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    unreal.log(f"Stage B2 VERIFY COMPLETE: {json.dumps(report)}")


if __name__ == "__main__":
    main()
