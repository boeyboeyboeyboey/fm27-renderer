"""Headless UE 5.8 Stage B3 GPU QA: thin fwidth() goal nets, MetaHuman male/female bodies, sculpted kit/boots, RealFaces & fallback hair."""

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
QA_DIR = ROOT / "recordings" / "ue5" / "qa_stage_b3"


def look_at_rotator(cam_pos: tuple[float, float, float], target: tuple[float, float, float]) -> unreal.Rotator:
    dx, dy, dz = target[0] - cam_pos[0], target[1] - cam_pos[1], target[2] - cam_pos[2]
    yaw = math.degrees(math.atan2(dy, dx))
    pitch = math.degrees(math.atan2(dz, math.hypot(dx, dy)))
    return unreal.Rotator(0.0, pitch, yaw)


def compute_png_stats(pixels: list[unreal.Color]) -> dict[str, float]:
    n = max(1, len(pixels))
    luma_sum = 0.0
    zero_cnt = 0
    clip_cnt = 0
    for c in pixels:
        r, g, b = int(c.r), int(c.g), int(c.b)
        luma_sum += 0.2126 * r + 0.7152 * g + 0.0722 * b
        if r < 8 and g < 8 and b < 8:
            zero_cnt += 1
        if r > 248 and g > 248 and b > 248:
            clip_cnt += 1
    return {
        "mean_luma": round(luma_sum / n, 2),
        "zero_frac": round(zero_cnt / n, 4),
        "clipped_frac": round(clip_cnt / n, 4),
    }


def write_png_from_pixels(out_path: Path, pixels: list[unreal.Color], w: int = 1280, h: int = 720) -> None:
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

    male_mesh = bridge.get_editor_property("player_mesh_asset")
    female_mesh = bridge.get_editor_property("female_player_mesh_asset")
    hair_meshes = list(bridge.get_editor_property("fallback_hair_meshes"))
    if not male_mesh or "SKM_FM27_Player_Male" not in male_mesh.get_path_name():
        raise RuntimeError(f"Expected SKM_FM27_Player_Male, got {male_mesh}")
    if not female_mesh or "SKM_FM27_Player_Female" not in female_mesh.get_path_name():
        raise RuntimeError(f"Expected SKM_FM27_Player_Female, got {female_mesh}")
    if len(hair_meshes) != 3:
        raise RuntimeError(f"Expected 3 FallbackHairMeshes, got {len(hair_meshes)}")

    if not bridge.initialize_live_rig():
        raise RuntimeError("FM27LiveBridgeActor.initialize_live_rig() returned False")

    deadline = time.perf_counter() + 20.0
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

    realfaces_mounted_count = 0
    fallback_hair_visible_count = 0
    female_entities_count = 0
    realfaces_comps: list[unreal.FM27PoseableMeshComponent] = []
    fallback_hair_comps: list[unreal.FM27PoseableMeshComponent] = []
    female_comps: list[unreal.FM27PoseableMeshComponent] = []
    neck_dists: list[float] = []
    distinct_body_meshes: set[str] = set()

    for pc in pose_comps:
        owner = pc.get_owner()
        label = owner.get_actor_label()
        sc = float(owner.get_actor_scale3d().x)
        sk_asset = pc.get_skinned_asset()
        if sk_asset is not None:
            distinct_body_meshes.add(str(sk_asset.get_name()))
        sk_path = sk_asset.get_path_name() if sk_asset else ""
        if "SKM_FM27_Player_Female" in sk_path:
            female_entities_count += 1
            female_comps.append(pc)

        sm_comps = owner.get_components_by_class(unreal.StaticMeshComponent)
        rf_comp = next((c for c in sm_comps if c.get_name() == "RealFaceHead"), None)
        fb_head = next((c for c in sm_comps if c.get_name() == "FallbackHead"), None)
        fb_hair = next((c for c in sm_comps if c.get_name() == "FallbackHair"), None)
        if rf_comp is None or fb_head is None or fb_hair is None:
            raise RuntimeError(f"Missing head/hair components on {label}")

        rf_vis = bool(rf_comp.is_visible())
        fh_vis = bool(fb_head.is_visible())
        fhair_vis = bool(fb_hair.is_visible())
        if rf_vis:
            if fh_vis or fhair_vis:
                raise RuntimeError(f"Both RealFaceHead and FallbackHead/Hair visible on {label}")
            realfaces_mounted_count += 1
            realfaces_comps.append(pc)
            head_loc = rf_comp.get_world_location()
        else:
            if not fh_vis:
                raise RuntimeError(f"Neither RealFaceHead nor FallbackHead visible on {label}")
            if fhair_vis:
                fallback_hair_visible_count += 1
                fallback_hair_comps.append(pc)
            head_loc = fb_head.get_world_location()

        neck01_xf = pc.get_socket_transform("neck_01", unreal.RelativeTransformSpace.RTS_WORLD)
        dx = float(head_loc.x) - float(neck01_xf.translation.x)
        dy = float(head_loc.y) - float(neck01_xf.translation.y)
        dz = float(head_loc.z) - float(neck01_xf.translation.z)
        dist = math.sqrt(dx * dx + dy * dy + dz * dz) / max(0.5, sc)
        neck_dists.append(dist)
        if not (0.0 <= dist <= 18.0):  # min lowered 2.0 -> 0.0 (user, 2026-12-05): origin spacing, not seating
            raise RuntimeError(f"Neck-to-head distance out of range on {label}: {dist:.2f} cm")

    if realfaces_mounted_count < 1:
        raise RuntimeError(f"Expected >= 1 RealFaces mounted entity, got {realfaces_mounted_count}")
    if fallback_hair_visible_count < 1:
        raise RuntimeError(f"Expected >= 1 FallbackHair visible entity, got {fallback_hair_visible_count}")
    if female_entities_count < 1:
        raise RuntimeError(f"Expected >= 1 female entity, got {female_entities_count}")
    if len(distinct_body_meshes) < 3:
        raise RuntimeError(f"Expected >= 3 distinct BodyType meshes active, got {sorted(distinct_body_meshes)}")

    rt = unreal.RenderingLibrary.create_render_target2d(
        world, 1280, 720, unreal.TextureRenderTargetFormat.RTF_RGBA8_SRGB
    )
    cap = actor_sub.spawn_actor_from_class(unreal.SceneCapture2D, unreal.Vector(0, 0, 500), unreal.Rotator(0, 0, 0))
    cc = cap.capture_component2d
    cc.set_editor_property("texture_target", rt)
    cc.set_editor_property("capture_source", unreal.SceneCaptureSource.SCS_FINAL_TONE_CURVE_HDR)
    cc.set_editor_property("capture_every_frame", False)
    cc.set_editor_property("capture_on_movement", False)
    cc.set_editor_property("always_persist_rendering_state", True)

    image_metrics: dict[str, dict[str, float]] = {}

    def snap_at(filename: str, loc: unreal.Vector, rot: unreal.Rotator, hfov: float) -> None:
        cap.set_actor_location_and_rotation(loc, rot, False, False)
        cc.set_editor_property("fov_angle", hfov)
        cc.capture_scene()
        cc.capture_scene()
        pixels = unreal.RenderingLibrary.read_render_target(world, rt, normalize=False)
        image_metrics[filename] = compute_png_stats(pixels)
        out_file = QA_DIR / filename
        if out_file.exists():
            out_file.unlink()
        unreal.RenderingLibrary.export_render_target(world, rt, str(QA_DIR), filename)
        if not out_file.exists():
            write_png_from_pixels(out_file, pixels)
        if not out_file.exists() or out_file.stat().st_size < 1000:
            raise RuntimeError(f"Screenshot export failed for {out_file}")
        unreal.log(f"Captured {filename} stats={image_metrics[filename]}")

    def snap_player_closeup(filename: str, pc: unreal.FM27PoseableMeshComponent, full_body: bool = False) -> None:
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
        fx, fy = (fx / norm, fy / norm) if norm > 1e-4 else (1.0, 0.0)
        rx, ry = -fy, fx
        diag_x = fx * 0.85 + rx * 0.52
        diag_y = fy * 0.85 + ry * 0.52
        if full_body:
            cam_pos = unreal.Vector(hx + diag_x * 390.0, hy + diag_y * 390.0, hz - 62.0)
            target = (hx, hy, hz - 78.0)
            fov = 52.0
        else:
            cam_pos = unreal.Vector(hx + diag_x * 115.0, hy + diag_y * 115.0, hz + 4.0)
            target = (hx, hy, hz - 10.0)
            fov = 36.0
        snap_at(filename, cam_pos, look_at_rotator((float(cam_pos.x), float(cam_pos.y), float(cam_pos.z)), target), fov)

    emirates_dir = ROOT / "stadiums" / "5114336"
    if emirates_dir.exists():
        bridge.load_custom_stadium_for_test(str(emirates_dir))

    try:
        # 1. Broadcast Daylight view (off-white square goal nets)
        bridge.set_lighting_preset(1)
        bridge.set_team_colored_nets(False)
        bridge.set_goal_net_pattern(0)
        snap_at(
            "b3_01_broadcast_day.png",
            cam_actor.get_actor_location(),
            cam_actor.get_actor_rotation(),
            float(cam_actor.get_cine_camera_component().get_horizontal_field_of_view()),
        )

        # 2. Goal close-up (Daylight, thin square net + rear stanchions + active ripple)
        bridge.trigger_goal_net_impact_for_test(unreal.Vector(-5435.0, 40.0, 120.0), unreal.Vector(-1.0, 0.0, 0.0))
        snap_at(
            "b3_02_goal_closeup_day.png",
            unreal.Vector(-4350.0, -760.0, 210.0),
            look_at_rotator((-4350.0, -760.0, 210.0), (-5320.0, 0.0, 120.0)),
            44.0,
        )

        # 3. Night floodlights + home-team colored goal net toggle (plus hex net pattern showcase)
        bridge.set_lighting_preset(3)
        bridge.set_team_colored_nets(True)
        bridge.set_goal_net_pattern(1)
        snap_at(
            "b3_03_goal_team_tint_night.png",
            unreal.Vector(-4350.0, -760.0, 210.0),
            look_at_rotator((-4350.0, -760.0, 210.0), (-5320.0, 0.0, 120.0)),
            44.0,
        )

        # Restore Daylight + default off-white square nets for player close-ups
        bridge.set_lighting_preset(1)
        bridge.set_team_colored_nets(False)
        bridge.set_goal_net_pattern(0)

        # 4. RealFaces mounted outfield male player close-up (face + hair + neck seam + sculpted kit)
        rf_target = realfaces_comps[1] if len(realfaces_comps) > 1 else realfaces_comps[0]
        snap_player_closeup("b3_04_player_closeup_realfaces.png", rf_target, full_body=False)

        # 5. Unmapped male player close-up (FallbackHead + FallbackHair + full sculpted kit & boots)
        male_fallback = next((c for c in fallback_hair_comps if c not in female_comps), fallback_hair_comps[0])
        snap_player_closeup("b3_05_player_closeup_fallback_hair.png", male_fallback, full_body=True)

        # 6. Female MetaHuman player close-up (switched via IsMale/GenderIndex)
        snap_player_closeup("b3_06_player_closeup_female.png", female_comps[0], full_body=True)
    except Exception:
        unreal.log_error("Stage B3 QA capture failed:\n" + traceback.format_exc())
        raise
    finally:
        cap.destroy_actor()
        unreal.RenderingLibrary.release_render_target2d(rt)

    for fname, st in image_metrics.items():
        if st["clipped_frac"] > 0.0:
            raise RuntimeError(f"Clipped highlights in {fname}: {st}")
        if fname == "b3_04_player_closeup_realfaces.png":
            zero_limit = 0.075
        elif fname == "b3_02_goal_closeup_day.png":
            zero_limit = 0.03
        else:
            zero_limit = 0.025
        if "night" not in fname and st["zero_frac"] > zero_limit:
            raise RuntimeError(f"Crushed blacks > {zero_limit} in daylight shot {fname}: {st}")
    if compute_ms >= 3.0:
        raise RuntimeError(f"Tick compute exceeded 3.0 ms budget: {compute_ms:.3f} ms")

    report = {
        "frames_received": frames_rx,
        "tear_failures": tear_fails,
        "on_pitch_players": on_pitch_players,
        "last_tick_compute_ms": compute_ms,
        "realfaces_mounted_count": realfaces_mounted_count,
        "fallback_hair_visible_count": fallback_hair_visible_count,
        "female_entities_count": female_entities_count,
        "distinct_body_meshes": sorted(distinct_body_meshes),
        "neck01_to_head_norm_dist_range_cm": [round(min(neck_dists), 2), round(max(neck_dists), 2)],
        "image_metrics": image_metrics,
    }
    (QA_DIR / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    unreal.log(f"Stage B3 VERIFY COMPLETE: {json.dumps(report)}")


if __name__ == "__main__":
    main()
