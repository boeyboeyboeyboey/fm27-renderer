"""Headless UE 5.8 DX12 verification for Broadcast Visual Overhaul Phase 3B.

Captures 12 1600x900 DX12 HWRT Lumen + VSM + MegaLights renders verifying:
  1. Match-reactive emissive LED perimeter adboards & live C++ dynamic jumbotrons
     (Normal, GOAL!, VAR CHECK, RED CARD) with colored ARectLight MegaLights bounce on wet turf
  2. Physical pitch-furniture reactions driven by BallContactID:
     - Crossbar (1) micro-vibration + wet rainwater droplet shake-off
     - CornerFlag (6) wind rest vs impact cantilever bend/rebound
     - AdHoarding (5) localized RGB dead-pixel glitch + shockwave ripple
  3. NOAA physical solar elevation/azimuth (Emirates Northern winter vs Bombonera Southern summer)
  4. MatchBallData.IsWinterBall classic vs hi-vis winter ball close-up
"""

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

ROOT = Path(__file__).resolve().parents[2]
MAP_PATH = "/Game/Gate3/Maps/Map_Gate3_Live"
TAG = os.environ.get("FM27_PHASE3B_TAG", "run1")
OUT_DIR = ROOT / "recordings" / "ue5" / "qa_broadcast_phase3b" / TAG
WIDTH = int(os.environ.get("FM27_PHASE3B_W", "1600"))
HEIGHT = int(os.environ.get("FM27_PHASE3B_H", "900"))
LUMEN_WARMUP_FRAMES = int(os.environ.get("FM27_LUMEN_WARMUP", "14"))


def write_png_and_stats(out_path: Path, pixels: list[unreal.Color]) -> dict[str, float]:
    if len(pixels) != WIDTH * HEIGHT:
        raise RuntimeError(f"Expected {WIDTH * HEIGHT} pixels, got {len(pixels)}")
    raw = bytearray()
    lumas: list[float] = []
    clipped = 0
    zeros = 0
    n = WIDTH * HEIGHT
    for y in range(HEIGHT):
        raw.append(0)
        row_start = y * WIDTH
        for x in range(WIDTH):
            c = pixels[row_start + x]
            r, g, b = int(c.r) & 0xFF, int(c.g) & 0xFF, int(c.b) & 0xFF
            raw.extend((r, g, b, 255))
            if r >= 254 and g >= 254 and b >= 254:
                clipped += 1
            if r <= 2 and g <= 2 and b <= 2:
                zeros += 1
            if (x & 3) == 0 and (y & 3) == 0:
                lumas.append((0.2126 * r + 0.7152 * g + 0.0722 * b) / 255.0)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", WIDTH, HEIGHT, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw), 6)
    out_path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b""))

    lumas.sort()
    m = len(lumas)
    return {
        "mean_luma": round(sum(lumas) / max(m, 1), 4),
        "p10_luma": round(lumas[int(m * 0.10)], 4),
        "p50_luma": round(lumas[int(m * 0.50)], 4),
        "p95_luma": round(lumas[int(m * 0.95)], 4),
        "clipped_frac": round(clipped / n, 5),
        "zero_frac": round(zeros / n, 5),
    }


def look_at_rotator(cam_pos: tuple[float, float, float], target: tuple[float, float, float]) -> unreal.Rotator:
    dx, dy, dz = target[0] - cam_pos[0], target[1] - cam_pos[1], target[2] - cam_pos[2]
    yaw = math.degrees(math.atan2(dy, dx))
    pitch = math.degrees(math.atan2(dz, math.hypot(dx, dy)))
    return unreal.Rotator(0.0, pitch, yaw)


def sync_capture_ppv(cc: unreal.SceneCaptureComponent2D, ppv: unreal.PostProcessVolume) -> None:
    cc.set_editor_property("post_process_settings", ppv.get_editor_property("settings"))
    cc.set_editor_property("post_process_blend_weight", 1.0)


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    level_sub = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    if not level_sub.load_level(MAP_PATH):
        raise RuntimeError(f"Failed to load {MAP_PATH}")
    world = level_sub.get_current_level().get_world()

    all_actors = actor_sub.get_all_level_actors()
    bridge = next((a for a in all_actors if isinstance(a, unreal.FM27LiveBridgeActor)), None)
    ball_actor = next((a for a in all_actors if a.get_actor_label() == "MatchBall"), None)
    ppv = next((a for a in all_actors if a.get_actor_label() == "PostProcess_BroadcastTV"), None)
    if bridge is None or ball_actor is None or ppv is None:
        raise RuntimeError("Missing FM27LiveBridgeActor, MatchBall, or PostProcess_BroadcastTV")

    if not bridge.initialize_live_rig():
        raise RuntimeError("FM27LiveBridgeActor.initialize_live_rig() returned False")

    frames_applied = 0
    for _ in range(90):
        if bridge.poll_and_apply_now(0.033):
            frames_applied += 1
            if frames_applied >= 3:
                break
        time.sleep(0.03)
    unreal.log(f"Phase3B QA: applied {frames_applied} replay frames (visible={bridge.get_visible_on_pitch_count()})")

    rt = unreal.RenderingLibrary.create_render_target2d(
        world, WIDTH, HEIGHT, unreal.TextureRenderTargetFormat.RTF_RGBA8_SRGB
    )
    cap = actor_sub.spawn_actor_from_class(unreal.SceneCapture2D, unreal.Vector(0, -5850, 2250), unreal.Rotator(0, -20, 90))
    cc = cap.capture_component2d
    cc.set_editor_property("texture_target", rt)
    cc.set_editor_property("capture_source", unreal.SceneCaptureSource.SCS_FINAL_TONE_CURVE_HDR)
    cc.set_editor_property("capture_every_frame", False)
    cc.set_editor_property("capture_on_movement", False)
    cc.set_editor_property("always_persist_rendering_state", True)
    try:
        cc.set_editor_property("use_ray_tracing_if_enabled", True)
    except Exception:
        pass

    results: dict[str, dict] = {}
    loaded_stadium: str | None = None

    def load_stadium(sid: str) -> None:
        nonlocal loaded_stadium
        if loaded_stadium == sid:
            return
        st_dir = str(ROOT / "stadiums" / sid)
        if not bridge.load_custom_stadium_for_test(st_dir):
            raise RuntimeError(f"Failed loading stadium {st_dir}")
        loaded_stadium = sid
        unreal.log(f"Phase3B Stadium {sid}: {bridge.get_reactive_stadium_stats()}")

    def capture(name: str, cam_pos, cam_target, fov_deg: float = 39.6, warmup: int = LUMEN_WARMUP_FRAMES) -> None:
        sync_capture_ppv(cc, ppv)
        cap.set_actor_location_and_rotation(unreal.Vector(*cam_pos), look_at_rotator(cam_pos, cam_target), False, False)
        cc.set_editor_property("fov_angle", float(fov_deg))
        for _ in range(warmup):
            cc.capture_scene()
        pixels = unreal.RenderingLibrary.read_render_target(world, rt, normalize=False)
        stats = write_png_and_stats(OUT_DIR / f"{name}.png", pixels)
        stats["reactive_stats"] = str(bridge.get_reactive_stadium_stats())
        stats["sun_summary"] = str(bridge.get_physical_sun_summary())
        results[name] = stats
        unreal.log(f"Captured {name}.png -> luma={stats['mean_luma']} clip={stats['clipped_frac']}")

    def lc(r: float, g: float, b: float) -> unreal.LinearColor:
        return unreal.LinearColor(r, g, b, 1.0)

    # Clean Hybrid pitch
    bridge.set_pitch_surface_type(8)
    bridge.set_pitch_condition_rating(190.0)

    # =========================================================================
    # Sheet 1: Reactive LED Perimeter, Live Jumbotrons & Colored MegaLights Bounce
    # =========================================================================
    load_stadium("5114336")
    bridge.set_use_tv_gantry_camera(True)
    bridge.set_roof_cutaway_override(True, -3350.0, 1150.0)
    bridge.set_crowd_team_colors(lc(0.80, 0.05, 0.08), lc(0.96, 0.96, 0.97), lc(0.06, 0.25, 0.76), lc(0.96, 0.86, 0.14))
    bridge.set_crowd_attendance(0.96, 0.94)
    bridge.set_crowd_tendency_flags(4)
    bridge.set_lighting_preset(3)  # Night Floodlights
    bridge.set_weather_preset(3)   # Rain (wet turf mirrors colored LED MegaLights bounce!)

    led_cam = (0.0, -4900.0, 1620.0)
    led_tgt = (0.0, 2600.0, 260.0)

    # 1. Normal Play LED + live scoreboard
    bridge.set_crowd_moods(3, 0)
    bridge.set_match_board_event(0, 1, 1, 67, 14, "ARS", "CHE")
    bridge.advance_atmosphere_for_test(1.2, 8)
    capture("01_night_rain_normal_led", led_cam, led_tgt, 38.0)

    # 2. GOAL! LED + jumbotron + crimson/gold MegaLights bounce on wet pitch
    bridge.set_crowd_moods(53, 57)
    bridge.set_match_board_event(1, 2, 1, 68, 2, "ARS", "CHE")
    bridge.advance_atmosphere_for_test(0.35, 6)
    capture("02_night_rain_goal_led", led_cam, led_tgt, 38.0)

    # 3. VAR CHECK LED + purple/amber jumbotron + amber MegaLights bounce
    bridge.set_crowd_moods(38, 38)
    bridge.set_match_board_event(2, 2, 1, 69, 45, "ARS", "CHE")
    bridge.advance_atmosphere_for_test(0.4, 6)
    capture("03_night_rain_var_check", led_cam, led_tgt, 38.0)

    # 4. Anfield Night Rain RED CARD crimson strobe LED + scoreboard
    load_stadium("676")
    bridge.set_roof_cutaway_override(True, -3350.0, 1150.0)
    bridge.set_crowd_team_colors(lc(0.78, 0.04, 0.06), lc(0.96, 0.95, 0.94), lc(0.08, 0.34, 0.78), lc(0.96, 0.96, 0.98))
    bridge.set_lighting_preset(3)
    bridge.set_weather_preset(3)
    bridge.set_crowd_moods(29, 21)
    bridge.set_match_board_event(4, 3, 0, 78, 30, "LIV", "MCI")
    bridge.advance_atmosphere_for_test(0.3, 6)
    capture("04_night_red_card_and_sub", led_cam, led_tgt, 38.0)

    # =========================================================================
    # Sheet 2: BallContact Pitch-Furniture Physics
    # =========================================================================
    load_stadium("5114336")
    bridge.set_roof_cutaway_override(True, -3350.0, 1150.0)

    # 5. Crossbar strike rain-shake (Night Rain, framed perpendicular to impact near peak sin(PostPhase) so both
    #    vibrating crossbar and cascading shaken-off rainwater droplets/mist at Z=244 cm read clearly!)
    bridge.set_lighting_preset(3)
    bridge.set_weather_preset(3)
    bridge.set_match_board_event(0, 2, 1, 71, 5, "ARS", "CHE")
    bridge.clear_turf_debris()
    bridge.trigger_ball_contact_for_test(1, unreal.Vector(-5250.0, 0.0, 244.0), unreal.Vector(-2400.0, 140.0, 200.0))
    # Advance ~0.125 s so rainwater droplets cascade 10..40 cm off the bar while PostPhase hits a clear vibration peak
    bridge.advance_atmosphere_for_test(0.125, 8)
    capture("05_crossbar_rain_shake", (-4720.0, -560.0, 250.0), (-5260.0, 20.0, 215.0), 34.0)

    # 6 & 7. Corner Flag (NE corner: 5250, 3400, 0): Wind Rest vs Impact Cantilever Bend
    bridge.set_lighting_preset(1)
    bridge.set_weather_preset(1)
    bridge.set_wind_direction_deg(25.0, 0.35)
    bridge.focus_turf_clumps_at(unreal.Vector(5250.0, 3400.0, 0.0))
    cf_cam = (4910.0, 3060.0, 118.0)
    cf_tgt = (5265.0, 3415.0, 96.0)
    bridge.advance_atmosphere_for_test(3.0, 20)  # settle any prior impact
    capture("06_corner_flag_wind_rest", cf_cam, cf_tgt, 36.0)

    bridge.trigger_ball_contact_for_test(6, unreal.Vector(5250.0, 3400.0, 115.0), unreal.Vector(1450.0, 950.0, 0.0))
    bridge.advance_atmosphere_for_test(0.01, 1)
    capture("07_corner_flag_impact_bent", cf_cam, cf_tgt, 36.0)

    # 8. AdHoarding BallContact localized LED glitch & shockwave ripple
    bridge.set_lighting_preset(3)
    bridge.set_weather_preset(3)
    bridge.set_match_board_event(0, 2, 1, 74, 22, "ARS", "CHE")
    bridge.trigger_ball_contact_for_test(5, unreal.Vector(0.0, 3643.0, 50.0), unreal.Vector(180.0, 1850.0, -40.0))
    bridge.advance_atmosphere_for_test(0.18, 4)
    capture("08_adhoarding_led_glitch", (-140.0, 3080.0, 92.0), (0.0, 3650.0, 52.0), 42.0)

    # =========================================================================
    # Sheet 3: NOAA Physical Sun (Northern Winter vs Southern Summer) & IsWinterBall
    # =========================================================================
    # 9. Emirates (51.55 N, -0.11 E) Winter Solstice (Day 355), 14:40 GMT -> ~11 deg low grazing winter sun!
    bridge.set_weather_preset(1)
    bridge.set_match_board_event(0, 1, 0, 34, 10, "ARS", "TOT")
    bridge.set_stadium_location_and_solar_time(51.5549, -0.1084, 90.0, 40.0, 355, 14.65, 0.0, True)
    bridge.advance_atmosphere_for_test(0.5, 4)
    capture("09_sun_emirates_winter_15h", (0.0, -5850.0, 2250.0), (0.0, 900.0, 180.0), 39.6)

    # 10. La Bombonera (-34.64 S, -58.36 W) Southern Hemisphere Summer (Day 355), 16:00 ART (UTC-3) -> high sun from NORTH-WEST!
    load_stadium("102443")
    bridge.set_roof_cutaway_override(True, -3350.0, 1150.0)
    bridge.set_crowd_team_colors(lc(0.05, 0.18, 0.54), lc(0.96, 0.78, 0.05), lc(0.84, 0.06, 0.08), lc(0.96, 0.96, 0.96))
    bridge.set_match_board_event(0, 2, 0, 58, 40, "BOC", "RIV")
    bridge.set_weather_preset(1)
    bridge.set_stadium_location_and_solar_time(-34.6356, -58.3648, 90.0, 12.0, 355, 16.0, -3.0, True)
    bridge.advance_atmosphere_for_test(0.5, 4)
    capture("10_sun_bombonera_summer_16h", (1600.0, -5650.0, 2150.0), (2600.0, 1000.0, 260.0), 42.0)

    # 11 & 12. MatchBall Classic vs Hi-Vis Winter Ball close-up on 3D grass blades
    load_stadium("5114336")
    bridge.set_stadium_location_and_solar_time(51.5549, -0.1084, 90.0, 40.0, 172, 15.0, 0.0, False)
    bridge.set_lighting_preset(1)
    bridge.set_weather_preset(1)
    ball_pos = unreal.Vector(0.0, 0.0, 11.5)
    ball_actor.set_actor_hidden_in_game(False)
    ball_actor.set_actor_location_and_rotation(ball_pos, unreal.Rotator(12.0, 38.0, 18.0), False, False)
    ball_actor.set_actor_scale3d(unreal.Vector(0.22, 0.22, 0.22))
    bridge.focus_turf_clumps_at(ball_pos)

    ball_cam = (0.0, -108.0, 42.0)
    ball_tgt = (0.0, 0.0, 12.0)
    bridge.set_is_winter_ball(False)
    capture("11_matchball_summer_closeup", ball_cam, ball_tgt, 26.0)

    bridge.set_is_winter_ball(True)
    capture("12_matchball_winter_closeup", ball_cam, ball_tgt, 26.0)

    report = {
        "tag": TAG,
        "resolution": [WIDTH, HEIGHT],
        "captures": results,
    }
    (OUT_DIR / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    unreal.log(f"Phase 3B verification COMPLETE -> {OUT_DIR} ({len(results)} captures)")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        unreal.log_error(traceback.format_exc())
        raise
