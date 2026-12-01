"""Headless UE 5.8 Lighting, Shadows, Turf & Stadium Calibration GPU QA script."""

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
QA_DIR = ROOT / "recordings" / "ue5" / "qa_lighting"
EMIRATES_DIR = ROOT / "stadiums" / "5114336"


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
    ppvs = [a for a in all_actors if isinstance(a, unreal.PostProcessVolume)]
    if len(ppvs) != 1:
        raise RuntimeError(f"Expected exactly 1 PostProcessVolume in Map_Gate3_Live, found {len(ppvs)}")
    bridge = next((a for a in all_actors if isinstance(a, unreal.FM27LiveBridgeActor)), None)
    cam_actor = next((a for a in all_actors if a.get_actor_label() == "BroadcastCamera"), None)
    if bridge is None or cam_actor is None:
        raise RuntimeError("Missing FM27LiveBridgeActor or BroadcastCamera in Map_Gate3_Live")

    if not bridge.initialize_live_rig():
        raise RuntimeError("FM27LiveBridgeActor.initialize_live_rig() returned False")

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

    # Pick a player near midfield/ball for grounded shadow & turf close-up inspection.
    ball_loc = bridge.get_latest_ball_location_cm()
    focus_pc = min(
        pose_comps,
        key=lambda pc: math.hypot(
            float(pc.get_owner().get_actor_location().x) - float(ball_loc.x),
            float(pc.get_owner().get_actor_location().y) - float(ball_loc.y),
        ),
    )
    focus_loc = focus_pc.get_owner().get_actor_location()
    fx, fy = float(focus_loc.x), float(focus_loc.y)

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

    def snap_broadcast(filename: str) -> None:
        snap_at(
            filename,
            cam_actor.get_actor_location(),
            cam_actor.get_actor_rotation(),
            float(cam_actor.get_cine_camera_component().get_horizontal_field_of_view()),
        )

    def snap_closeup(filename: str) -> None:
        cam_pos = unreal.Vector(fx - 380.0, fy - 420.0, 155.0)
        target = (fx, fy, 75.0)
        snap_at(
            filename,
            cam_pos,
            look_at_rotator((float(cam_pos.x), float(cam_pos.y), float(cam_pos.z)), target),
            42.0,
        )

    calibrated_mats = 0
    active_stadium = "Default"
    try:
        bridge.restore_default_stadium()
        bridge.set_lighting_preset(1)  # Daylight
        snap_broadcast("lo_01_day_default_broadcast.png")

        if EMIRATES_DIR.exists():
            if not bridge.load_custom_stadium_for_test(str(EMIRATES_DIR)):
                raise RuntimeError(f"Failed loading Emirates test stadium from {EMIRATES_DIR}")
            calibrated_mats = int(bridge.get_last_calibrated_stadium_material_count())
            active_stadium = str(bridge.get_active_stadium_label())
            if calibrated_mats <= 0:
                raise RuntimeError(f"Expected >0 calibrated stadium materials, got {calibrated_mats}")

        bridge.set_lighting_preset(1)  # Daylight
        snap_broadcast("lo_02_day_emirates_broadcast.png")
        snap_closeup("lo_03_day_emirates_closeup.png")

        bridge.set_lighting_preset(2)  # Golden Hour
        snap_broadcast("lo_04_golden_emirates_broadcast.png")
        snap_closeup("lo_05_golden_emirates_closeup.png")

        bridge.set_lighting_preset(3)  # Night Floodlights
        snap_broadcast("lo_06_night_emirates_broadcast.png")
        snap_closeup("lo_07_night_emirates_closeup.png")
    except Exception:
        unreal.log_error("Lighting Overhaul QA failed:\n" + traceback.format_exc())
        raise
    finally:
        cap.destroy_actor()
        unreal.RenderingLibrary.release_render_target2d(rt)

    shot_zero_limits = {
        "lo_01_day_default_broadcast.png": 0.15,
        "lo_02_day_emirates_broadcast.png": 0.025,
        "lo_03_day_emirates_closeup.png": 0.025,
        "lo_04_golden_emirates_broadcast.png": 0.025,
        "lo_05_golden_emirates_closeup.png": 0.025,
    }
    for shot, limit in shot_zero_limits.items():
        zf = float(image_metrics[shot]["zero_frac"])
        if zf > limit:
            raise RuntimeError(f"SkyLight shadow-fill regression in {shot}: zero_frac={zf:.4f} > {limit:.2f}")
    for shot, metrics in image_metrics.items():
        cf = float(metrics["clipped_frac"])
        if cf > 0.005:
            raise RuntimeError(f"Highlight clipping regression in {shot}: clipped_frac={cf:.4f} > 0.005")

    report = {
        "frames_received": frames_rx,
        "tear_failures": tear_fails,
        "on_pitch_players": on_pitch_players,
        "last_tick_compute_ms": compute_ms,
        "active_stadium": active_stadium,
        "calibrated_stadium_material_count": calibrated_mats,
        "image_metrics": image_metrics,
    }
    (QA_DIR / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    unreal.log(f"Lighting Overhaul VERIFY COMPLETE: {json.dumps(report)}")


if __name__ == "__main__":
    main()
