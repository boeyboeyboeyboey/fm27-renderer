"""Headless UE 5.8 Stage C Weather & Atmosphere verification script.

Captures 6 Emirates shots across Clear, Overcast, Rain, Night Heavy Rain, Snow,
and a Night Rain close-up while checking exposure/luma bounds and unique frame hashes.
"""

from __future__ import annotations

import hashlib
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
QA_DIR = ROOT / "recordings" / "ue5" / "qa_stage_c"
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
    image_hashes: dict[str, str] = {}
    weather_names: dict[str, str] = {}

    def snap_at(filename: str, loc: unreal.Vector, rot: unreal.Rotator, hfov: float) -> None:
        for _ in range(3):
            bridge.poll_and_apply_now(0.033)
        bridge.set_weather_camera_pose(loc, rot)
        cap.set_actor_location_and_rotation(loc, rot, False, False)
        cc.set_editor_property("fov_angle", hfov)
        for _ in range(4):
            cc.capture_scene()
        pixels = unreal.RenderingLibrary.read_render_target(world, rt, normalize=False)
        image_metrics[filename] = compute_png_stats(pixels)
        weather_names[filename] = str(bridge.get_weather_preset_name())
        out_file = QA_DIR / filename
        if out_file.exists():
            out_file.unlink()
        unreal.RenderingLibrary.export_render_target(world, rt, str(QA_DIR), filename)
        if not out_file.exists():
            write_png_from_pixels(out_file, pixels)
        if not out_file.exists() or out_file.stat().st_size < 1000:
            raise RuntimeError(f"Screenshot export failed for {out_file}")
        image_hashes[filename] = hashlib.sha256(out_file.read_bytes()).hexdigest()[:16]
        unreal.log(f"Captured {filename} weather={weather_names[filename]} stats={image_metrics[filename]}")

    def snap_broadcast(filename: str) -> None:
        snap_at(
            filename,
            cam_actor.get_actor_location(),
            cam_actor.get_actor_rotation(),
            float(cam_actor.get_cine_camera_component().get_horizontal_field_of_view()),
        )

    def snap_night_stadium_wide(filename: str) -> None:
        # Wide low broadcast look across wet pitch + stands + volumetric floodlight air beams.
        loc = unreal.Vector(-300.0, -5200.0, 1150.0)
        snap_at(
            filename,
            loc,
            look_at_rotator((-300.0, -5200.0, 1150.0), (0.0, 1200.0, 620.0)),
            62.0,
        )

    def snap_closeup(filename: str) -> None:
        for _ in range(3):
            bridge.poll_and_apply_now(0.033)
        live_ball = bridge.get_latest_ball_location_cm()
        target_pc = min(
            pose_comps,
            key=lambda pc: math.hypot(
                float(pc.get_owner().get_actor_location().x) - float(live_ball.x),
                float(pc.get_owner().get_actor_location().y) - float(live_ball.y),
            ),
        )
        ploc = target_pc.get_owner().get_actor_location()
        px, py = float(ploc.x), float(ploc.y)
        cam_pos = unreal.Vector(px - 380.0, py - 420.0, 155.0)
        snap_at(
            filename,
            cam_pos,
            look_at_rotator((float(cam_pos.x), float(cam_pos.y), float(cam_pos.z)), (px, py, 75.0)),
            42.0,
        )

    active_stadium = "Default"
    fog_actors = [a for a in all_actors if isinstance(a, unreal.ExponentialHeightFog)]
    hfc = fog_actors[0].component if fog_actors else None
    weather_isms = list(bridge.get_components_by_class(unreal.InstancedStaticMeshComponent))
    try:
        if EMIRATES_DIR.exists():
            if not bridge.load_custom_stadium_for_test(str(EMIRATES_DIR)):
                raise RuntimeError(f"Failed loading Emirates test stadium from {EMIRATES_DIR}")
            active_stadium = str(bridge.get_active_stadium_label())

        bridge.set_lighting_preset(1)  # Daylight
        bridge.set_weather_preset(1)   # Clear
        snap_broadcast("sc_01_day_clear.png")
        day_clear_vol_off = (hfc is not None) and (not bool(hfc.get_editor_property("enable_volumetric_fog")))
        day_clear_ism_off = len(weather_isms) >= 2 and all(not bool(c.is_visible()) for c in weather_isms)

        bridge.set_weather_preset(2)   # Overcast
        snap_broadcast("sc_02_day_overcast.png")

        bridge.set_weather_preset(3)   # Rain
        snap_broadcast("sc_03_day_rain.png")

        bridge.set_lighting_preset(3)  # Night Floodlights
        bridge.set_weather_preset(4)   # Heavy Rain
        snap_night_stadium_wide("sc_04_night_heavy_rain.png")
        night_vol_on = (hfc is not None) and bool(hfc.get_editor_property("enable_volumetric_fog"))
        night_rain_ism_on = len(weather_isms) >= 2 and all(bool(c.is_visible()) for c in weather_isms)

        bridge.set_lighting_preset(1)  # Daylight
        bridge.set_weather_preset(5)   # Snow
        snap_broadcast("sc_05_day_snow.png")

        bridge.set_lighting_preset(3)  # Night Floodlights
        bridge.set_weather_preset(3)   # Rain
        snap_closeup("sc_06_night_rain_closeup.png")

        bridge.set_lighting_preset(2)  # Golden Hour / Evening
        bridge.set_weather_preset(1)   # Clear / Sunny
        snap_broadcast("sc_07_golden_clear.png")

        bridge.set_lighting_preset(2)  # Golden Hour / Evening
        bridge.set_weather_preset(2)   # Overcast + evening floodlights
        snap_night_stadium_wide("sc_08_golden_overcast.png")

        bridge.set_lighting_preset(2)  # Golden Hour / Evening
        bridge.set_weather_preset(3)   # Rain + evening floodlights
        snap_night_stadium_wide("sc_09_golden_rain.png")
    except Exception:
        unreal.log_error("Stage C verify failed:\n" + traceback.format_exc())
        raise
    finally:
        cap.destroy_actor()
        unreal.RenderingLibrary.release_render_target2d(rt)

    expected_names = {
        "sc_01_day_clear.png": "Clear",
        "sc_02_day_overcast.png": "Overcast",
        "sc_03_day_rain.png": "Rain",
        "sc_04_night_heavy_rain.png": "HeavyRain",
        "sc_05_day_snow.png": "Snow",
        "sc_06_night_rain_closeup.png": "Rain",
        "sc_07_golden_clear.png": "Clear",
        "sc_08_golden_overcast.png": "Overcast",
        "sc_09_golden_rain.png": "Rain",
    }
    failures: list[str] = []
    if not day_clear_vol_off or not day_clear_ism_off:
        failures.append(f"Expected VolumetricFog & weather ISMs off during Day Clear (vol_off={day_clear_vol_off}, ism_off={day_clear_ism_off})")
    if not night_vol_on or not night_rain_ism_on:
        failures.append(f"Expected VolumetricFog & weather ISMs active during Night HeavyRain (vol_on={night_vol_on}, ism_on={night_rain_ism_on}, isms={len(weather_isms)})")
    for shot, exp in expected_names.items():
        if weather_names.get(shot) != exp:
            failures.append(f"Weather label mismatch on {shot}: got {weather_names.get(shot)} expected {exp}")
        m = image_metrics[shot]
        if float(m["clipped_frac"]) > 0.01:
            failures.append(f"Highlight clipping > 0.01 in {shot}: {m}")
        if shot in ("sc_01_day_clear.png", "sc_02_day_overcast.png", "sc_03_day_rain.png", "sc_05_day_snow.png", "sc_07_golden_clear.png"):
            if float(m["zero_frac"]) > 0.04:
                failures.append(f"Crushed blacks > 0.04 in {shot}: {m}")
    if len(set(image_hashes.values())) != len(image_hashes):
        failures.append(f"Duplicate frame hashes detected: {image_hashes}")

    report = {
        "frames_received": frames_rx,
        "tear_failures": tear_fails,
        "on_pitch_players": on_pitch_players,
        "last_tick_compute_ms": compute_ms,
        "active_stadium": active_stadium,
        "weather_names": weather_names,
        "image_metrics": image_metrics,
        "image_hashes": image_hashes,
        "failures": failures,
    }
    (QA_DIR / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    if failures:
        raise RuntimeError("Stage C VERIFY FAILED:\n" + "\n".join(failures))
    unreal.log(f"Stage C VERIFY COMPLETE: {json.dumps(report)}")


if __name__ == "__main__":
    main()
