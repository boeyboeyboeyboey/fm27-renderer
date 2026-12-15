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

import datetime
import json
import math
import os
from pathlib import Path
import re
import struct
import sys
import time
import traceback
import unreal
import zlib

try:
    _HERE = Path(__file__).resolve().parent
except NameError:  # __file__ can be missing inside UE's embedded Python
    _HERE = Path("E:/Projects/fm27-renderer/src/ue5_gate3")
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from verify_common import Checks, apply_disabled_features, disabled_features, require, reseed, free_memory, run_block, report_name

ROOT = Path(__file__).resolve().parents[2]
MAP_PATH = "/Game/Gate3/Maps/Map_Gate3_Live"
TAG = os.environ.get("FM27_PHASE3B_TAG", "run1")
OUT_DIR = ROOT / "recordings" / "ue5" / "qa_broadcast_phase3b" / TAG
WIDTH = int(os.environ.get("FM27_PHASE3B_W", "1600"))
HEIGHT = int(os.environ.get("FM27_PHASE3B_H", "900"))
LUMEN_WARMUP_FRAMES = int(os.environ.get("FM27_LUMEN_WARMUP", "14"))
# FM27_DISABLE_FEATURES=sun must also win over the explicit bEnablePhysicalSun argument below.
SUN_ON = "sun" not in disabled_features()
SUN_YEAR = 2027  # day-of-year 355 is 21 Dec; the year only moves the result by a few hundredths of a degree
SUN_TOLERANCE_DEG = 1.0


def noaa_solar_elevation_deg(lat_deg: float, lon_deg: float, year: int, day_of_year: int, local_hour: float, tz_hours: float) -> float:
    """Geometric solar elevation from the NOAA General Solar Position spreadsheet (Meeus) algorithm.

    Written independently of FM27LiveBridgeActor::ComputePhysicalSolarState (which uses the NOAA Fourier-series
    approximation): Julian day -> Julian century -> mean/true longitude, declination, equation of time -> hour angle.
    No refraction and no altitude dip. Stdlib only.
    """
    date = datetime.date(year, 1, 1) + datetime.timedelta(days=int(day_of_year) - 1)
    y, m, d = date.year, date.month, date.day
    if m <= 2:
        y -= 1
        m += 12
    a = y // 100
    b = 2 - a + a // 4
    jd0 = math.floor(365.25 * (y + 4716)) + math.floor(30.6001 * (m + 1)) + d + b - 1524.5
    ut_hours = local_hour - tz_hours
    t = (jd0 + ut_hours / 24.0 - 2451545.0) / 36525.0
    l0 = (280.46646 + t * (36000.76983 + t * 0.0003032)) % 360.0
    m_anom = 357.52911 + t * (35999.05029 - 0.0001537 * t)
    e = 0.016708634 - t * (0.000042037 + 0.0000001267 * t)
    mr = math.radians(m_anom)
    c = (math.sin(mr) * (1.914602 - t * (0.004817 + 0.000014 * t))
         + math.sin(2 * mr) * (0.019993 - 0.000101 * t) + math.sin(3 * mr) * 0.000289)
    omega = 125.04 - 1934.136 * t
    app_long = (l0 + c) - 0.00569 - 0.00478 * math.sin(math.radians(omega))
    mean_obliq = 23.0 + (26.0 + (21.448 - t * (46.815 + t * (0.00059 - t * 0.001813))) / 60.0) / 60.0
    obliq = mean_obliq + 0.00256 * math.cos(math.radians(omega))
    decl = math.degrees(math.asin(math.sin(math.radians(obliq)) * math.sin(math.radians(app_long))))
    vy = math.tan(math.radians(obliq / 2.0)) ** 2
    l0r = math.radians(l0)
    eq_time_min = 4.0 * math.degrees(
        vy * math.sin(2 * l0r) - 2 * e * math.sin(mr) + 4 * e * vy * math.sin(mr) * math.cos(2 * l0r)
        - 0.5 * vy * vy * math.sin(4 * l0r) - 1.25 * e * e * math.sin(2 * mr))
    true_solar_min = (ut_hours * 60.0 + eq_time_min + 4.0 * lon_deg) % 1440.0
    hour_angle = true_solar_min / 4.0 - 180.0
    lat = math.radians(lat_deg)
    dr = math.radians(decl)
    cos_zen = math.sin(lat) * math.sin(dr) + math.cos(lat) * math.cos(dr) * math.cos(math.radians(hour_angle))
    return 90.0 - math.degrees(math.acos(max(-1.0, min(1.0, cos_zen))))


def stat_field(summary: str, key: str, as_float: bool = False):
    """Read key=value from a get_reactive_stadium_stats() / get_physical_sun_summary() string; None when absent."""
    m = re.search(rf"\b{key}=(-?[0-9.]+|[a-z]+)", summary)
    if not m:
        return None
    raw = m.group(1)
    if as_float:
        return float(raw)
    return int(raw) if re.fullmatch(r"-?\d+", raw) else raw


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

    checks = Checks()
    apply_disabled_features(bridge, checks)
    reseed(bridge)

    frames_applied = 0
    for _ in range(90):
        if bridge.poll_and_apply_now(0.033):
            frames_applied += 1
            if frames_applied >= 3:
                break
        time.sleep(0.03)
    require(frames_applied >= 3, f"Phase3B: only {frames_applied}/3 replay frames applied (is replay_streamer.py running?)")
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
        free_memory()
        if not bridge.load_custom_stadium_for_test(st_dir):
            raise RuntimeError(f"Failed loading stadium {st_dir}")
        free_memory()  # the old stadium is unreferenced only after the load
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

    def check_led_stats(name: str, expected_event: int, screens: bool) -> None:
        """The stats string must show the LED rig exists and the board event that was triggered."""
        stats = results[name]["reactive_stats"]
        panels = stat_field(stats, "led_panels")
        lights = stat_field(stats, "bounce_lights")
        event = stat_field(stats, "event")
        checks.check(f"leds:panels:{name}", isinstance(panels, int) and panels > 0, value=panels, expect="led_panels > 0 (fails with leds off)")
        checks.check(f"leds:bounce_lights:{name}", isinstance(lights, int) and lights > 0, value=lights, expect="bounce_lights > 0 (fails with leds off)")
        checks.check(f"leds:event:{name}", event == expected_event, value=event, expect=f"event == {expected_event}")
        if screens:
            n_screens = stat_field(stats, "glb_screens")
            checks.check(f"jumbotron:glb_screens:{name}", isinstance(n_screens, int) and n_screens > 0, value=n_screens, expect="glb_screens > 0")

    def check_sun(name: str, lat: float, lon: float, day: int, local_hour: float, tz: float) -> None:
        """Summary elevation must match an independent NOAA calculation for the same inputs (+-1.0 deg)."""
        summary = results[name]["sun_summary"]
        enabled = stat_field(summary, "enabled")
        elev = stat_field(summary, "elev", as_float=True)
        expected = noaa_solar_elevation_deg(lat, lon, SUN_YEAR, day, local_hour, tz)
        checks.check(f"sun:enabled:{name}", enabled == "yes", value=enabled, expect="enabled=yes (fails with sun off)")
        delta = None if elev is None else round(elev - expected, 2)
        checks.check(f"sun:elevation:{name}", delta is not None and abs(delta) <= SUN_TOLERANCE_DEG,
                     value={"summary_elev": elev, "noaa_elev": round(expected, 2), "delta": delta},
                     expect=f"|summary - NOAA| <= {SUN_TOLERANCE_DEG} deg")

    # Clean Hybrid pitch
    bridge.set_pitch_surface_type(8)
    bridge.set_pitch_condition_rating(190.0)
    # Was set inside block 1; moved here so a part that skips block 1 has it too (it is also the bridge default).
    bridge.set_use_tv_gantry_camera(True)

    # The scene is split into numbered stadium blocks: one load_stadium call plus the captures that follow it. Env
    # FM27_BLOCKS picks the blocks this UE process runs (verify_common.run_block). Each load keeps ~4 GB of commit that
    # GC cannot free, so the runner runs blocks 1-2 and 3-5 in two processes. State a block relies on from an earlier
    # block is set again at the start of the block (comment "carried"), and reseed() makes its effect RNGs and
    # animation clocks independent of the blocks before it, so a part renders the same as a full run would.
    #   1 Emirates night rain LED (01-03) and scoreboard (13-15), 2 Anfield red card (04), 3 Emirates pitch furniture + NOAA sun (05-09),
    #   4 Bombonera sun (10), 5 Emirates match ball (11-12)
    # Anfield colours and moods (block 2) stay in force through blocks 3-5; Bombonera colours (block 4) through block 5.
    anfield_colors = (lc(0.78, 0.04, 0.06), lc(0.96, 0.95, 0.94), lc(0.08, 0.34, 0.78), lc(0.96, 0.96, 0.98))
    bombonera_colors = (lc(0.05, 0.18, 0.54), lc(0.96, 0.78, 0.05), lc(0.84, 0.06, 0.08), lc(0.96, 0.96, 0.96))

    # =========================================================================
    # Sheet 1: Reactive LED Perimeter, Live Jumbotrons & Colored MegaLights Bounce
    # =========================================================================
    led_cam = (0.0, -4900.0, 1620.0)
    led_tgt = (0.0, 2600.0, 260.0)

    if run_block(1):
        load_stadium("5114336")
        bridge.set_roof_cutaway_override(True, -3350.0, 1150.0)
        bridge.set_crowd_team_colors(lc(0.80, 0.05, 0.08), lc(0.96, 0.96, 0.97), lc(0.06, 0.25, 0.76), lc(0.96, 0.86, 0.14))
        bridge.set_crowd_attendance(0.96, 0.94)
        bridge.set_crowd_tendency_flags(4)
        bridge.set_lighting_preset(3)  # Night Floodlights
        bridge.set_weather_preset(3)   # Rain (wet turf mirrors colored LED MegaLights bounce!)

        # Live goal detection: the same score readings the stream gives, through the same code path
        def score(home: int, away: int, minute: int, second: int, replay: bool = False, match: int = 101) -> str:
            return str(bridge.apply_match_score_for_test(home, away, minute, second, replay, match))

        def check_goal(name: str, state: str, reaction: int, side: int, shown: str) -> None:
            got = (stat_field(state, "reaction"), stat_field(state, "side"), re.search(r"score=(\S+)", state).group(1))
            checks.check(f"goal:{name}", got == (reaction, side, shown), value=state, expect=f"reaction={reaction} side={side} score={shown}")

        bridge.set_crowd_moods(3, 0)
        check_goal("joined_mid_match_is_silent", score(1, 0, 60, 0), 0, 0, "1-0")
        check_goal("home_goal", score(2, 0, 61, 0), 1, 0, "2-0")
        moods = re.search(r"moods=(\S+)", str(bridge.get_match_board_state())).group(1)
        checks.check("goal:home_fans_celebrate", moods == "53,57", value=moods, expect="53,57")
        bridge.advance_atmosphere_for_test(16.0, 200)  # 0.08 s is the largest step it takes
        state = str(bridge.get_match_board_state())
        check_goal("settles_after_15s", state, 0, 0, "2-0")
        moods = re.search(r"moods=(\S+)", state).group(1)
        checks.check("goal:moods_restored", moods == "3,0", value=moods, expect="3,0")
        check_goal("away_goal", score(2, 1, 63, 0), 1, 1, "2-1")
        check_goal("goal_ruled_out_stops_it", score(2, 0, 63, 30), 0, 0, "2-0")
        check_goal("replay_is_ignored", score(1, 0, 61, 0, replay=True), 0, 0, "2-0")
        check_goal("skipping_ahead_is_silent", score(3, 0, 80, 0), 0, 0, "3-0")
        check_goal("new_match_is_silent", score(0, 1, 1, 0, match=102), 0, 0, "0-1")
        check_goal("two_goals_in_one_update_is_silent", score(1, 2, 2, 0, match=102), 0, 0, "1-2")
        score(2, 2, 3, 0, match=102)
        bridge.advance_atmosphere_for_test(11.0, 138)
        check_goal("second_goal_takes_over", score(2, 3, 3, 20, match=102), 1, 1, "2-3")
        bridge.advance_atmosphere_for_test(6.0, 75)  # 17 s after the first goal, 6 s after the second
        check_goal("second_goal_restarts_the_clock", str(bridge.get_match_board_state()), 1, 1, "2-3")
        score(0, 0, 0, 0, match=103)
        bridge.advance_atmosphere_for_test(5.0, 63)  # let the crowd settle before the captures

        # 1. Normal Play LED + live scoreboard
        bridge.set_match_board_teams(0, 630)
        bridge.set_crowd_moods(3, 0)
        bridge.set_match_board_event(0, 1, 1, 67, 14)
        bridge.advance_atmosphere_for_test(1.2, 8)
        reseed(bridge)
        capture("01_night_rain_normal_led", led_cam, led_tgt, 38.0)
        check_led_stats("01_night_rain_normal_led", 0, screens=True)

        # 2. GOAL! LED + jumbotron + crimson/gold MegaLights bounce on wet pitch
        bridge.set_crowd_moods(53, 57)
        bridge.set_match_board_event(1, 2, 1, 68, 2)
        bridge.advance_atmosphere_for_test(0.35, 6)
        capture("02_night_rain_goal_led", led_cam, led_tgt, 38.0)
        check_led_stats("02_night_rain_goal_led", 1, screens=True)

        # 3. VAR CHECK LED + purple/amber jumbotron + amber MegaLights bounce
        bridge.set_crowd_moods(38, 38)
        bridge.set_match_board_event(2, 2, 1, 69, 45)
        bridge.advance_atmosphere_for_test(0.4, 6)
        capture("03_night_rain_var_check", led_cam, led_tgt, 38.0)
        check_led_stats("03_night_rain_var_check", 2, screens=True)

        # 13-15. The stadium's own screen with the club's board: normal play, a home goal, an away goal
        # (the far one: the roof cutaway for the TV camera hides the near one)
        screen = max(json.loads((ROOT / "stadiums/5114336/board/board.json").read_text(encoding="utf-8"))["screens"], key=lambda s: s["c"][1])
        board_tgt = tuple(screen["c"])
        board_cam = tuple(c + n * screen["w"] * 1.3 for c, n in zip(screen["c"], screen["n"]))
        for name, event, home, away, side in (("13_board_normal", 0, 1, 1, 0), ("14_board_home_goal", 1, 2, 1, 0), ("15_board_away_goal", 1, 1, 2, 1)):
            bridge.set_match_board_event(event, home, away, 68, 2, side)
            bridge.advance_atmosphere_for_test(0.4, 6)
            capture(name, board_cam, board_tgt, 50.0)

    # 4. Anfield Night Rain RED CARD crimson strobe LED + scoreboard
    if run_block(2):
        load_stadium("676")
        bridge.set_crowd_attendance(0.96, 0.94)  # carried from block 1
        bridge.set_crowd_tendency_flags(4)  # carried from block 1
        bridge.set_roof_cutaway_override(True, -3350.0, 1150.0)
        bridge.set_crowd_team_colors(*anfield_colors)
        bridge.set_lighting_preset(3)
        bridge.set_weather_preset(3)
        bridge.set_crowd_moods(29, 21)
        bridge.set_match_board_event(4, 3, 0, 78, 30)
        bridge.advance_atmosphere_for_test(0.3, 6)
        reseed(bridge)
        capture("04_night_red_card_and_sub", led_cam, led_tgt, 38.0)
        check_led_stats("04_night_red_card_and_sub", 4, screens=False)

    # =========================================================================
    # Sheet 2: BallContact Pitch-Furniture Physics
    # =========================================================================
    if run_block(3):
        load_stadium("5114336")
        bridge.set_crowd_team_colors(*anfield_colors)  # carried from block 2
        bridge.set_crowd_attendance(0.96, 0.94)  # carried from block 1
        bridge.set_crowd_tendency_flags(4)  # carried from block 1
        bridge.set_crowd_moods(29, 21)  # carried from block 2
        bridge.set_roof_cutaway_override(True, -3350.0, 1150.0)

        # 5. Crossbar strike rain-shake (Night Rain, framed perpendicular to impact near peak sin(PostPhase) so both
        #    vibrating crossbar and cascading shaken-off rainwater droplets/mist at Z=244 cm read clearly!)
        bridge.set_lighting_preset(3)
        bridge.set_weather_preset(3)
        bridge.set_match_board_event(0, 2, 1, 71, 5)
        bridge.clear_turf_debris()
        reseed(bridge)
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
        bridge.set_match_board_event(0, 2, 1, 74, 22)
        bridge.trigger_ball_contact_for_test(5, unreal.Vector(0.0, 3643.0, 50.0), unreal.Vector(180.0, 1850.0, -40.0))
        bridge.advance_atmosphere_for_test(0.18, 4)
        capture("08_adhoarding_led_glitch", (-140.0, 3080.0, 92.0), (0.0, 3650.0, 52.0), 42.0)

        # =========================================================================
        # Sheet 3: NOAA Physical Sun (Northern Winter vs Southern Summer) & IsWinterBall
        # =========================================================================
        # 9. Emirates (51.55 N, -0.11 E) Winter Solstice (Day 355), 15:00 GMT -> ~5 deg low grazing winter sun!
        #    R2: the call used 14.65 (sun ~7.4 deg) while the label and wiki say 15:00; it now uses 15.0, which lowers the
        #    sun by about 2 deg and changes this image versus the old runs.
        bridge.set_weather_preset(1)
        bridge.set_match_board_event(0, 1, 0, 34, 10)
        bridge.set_stadium_location_and_solar_time(51.5549, -0.1084, 90.0, 40.0, 355, 15.0, 0.0, SUN_ON)
        bridge.advance_atmosphere_for_test(0.5, 4)
        capture("09_sun_emirates_winter_15h", (0.0, -5850.0, 2250.0), (0.0, 900.0, 180.0), 39.6)
        check_sun("09_sun_emirates_winter_15h", 51.5549, -0.1084, 355, 15.0, 0.0)

    # 10. La Bombonera (-34.64 S, -58.36 W) Southern Hemisphere Summer (Day 355), 16:00 ART (UTC-3) -> high sun from NORTH-WEST!
    if run_block(4):
        load_stadium("102443")
        bridge.set_crowd_attendance(0.96, 0.94)  # carried from block 1
        bridge.set_crowd_tendency_flags(4)  # carried from block 1
        bridge.set_crowd_moods(29, 21)  # carried from block 2
        bridge.set_lighting_preset(3)  # carried from block 3 (its last lighting call is the night shot 08)
        bridge.set_wind_direction_deg(25.0, 0.35)  # carried from block 3
        bridge.focus_turf_clumps_at(unreal.Vector(5250.0, 3400.0, 0.0))  # carried from block 3 (corner flag)
        bridge.set_roof_cutaway_override(True, -3350.0, 1150.0)
        bridge.set_crowd_team_colors(*bombonera_colors)
        bridge.set_match_board_event(0, 2, 0, 58, 40)
        bridge.set_weather_preset(1)
        bridge.set_stadium_location_and_solar_time(-34.6356, -58.3648, 90.0, 12.0, 355, 16.0, -3.0, SUN_ON)
        bridge.advance_atmosphere_for_test(0.5, 4)
        reseed(bridge)
        capture("10_sun_bombonera_summer_16h", (1600.0, -5650.0, 2150.0), (2600.0, 1000.0, 260.0), 42.0)
        check_sun("10_sun_bombonera_summer_16h", -34.6356, -58.3648, 355, 16.0, -3.0)

    # 11 & 12. MatchBall Classic vs Hi-Vis Winter Ball close-up on 3D grass blades
    if run_block(5):
        load_stadium("5114336")
        bridge.set_crowd_team_colors(*bombonera_colors)  # carried from block 4
        bridge.set_crowd_attendance(0.96, 0.94)  # carried from block 1
        bridge.set_crowd_tendency_flags(4)  # carried from block 1
        bridge.set_crowd_moods(29, 21)  # carried from block 2
        bridge.set_roof_cutaway_override(True, -3350.0, 1150.0)  # carried from block 4
        bridge.set_match_board_event(0, 2, 0, 58, 40)  # carried from block 4
        bridge.set_wind_direction_deg(25.0, 0.35)  # carried from block 3
        bridge.set_stadium_location_and_solar_time(51.5549, -0.1084, 90.0, 40.0, 172, 15.0, 0.0, False)
        bridge.set_lighting_preset(1)
        bridge.set_weather_preset(1)
        ball_pos = unreal.Vector(0.0, 0.0, 11.5)
        ball_actor.set_actor_hidden_in_game(False)
        ball_actor.set_actor_location_and_rotation(ball_pos, unreal.Rotator(12.0, 38.0, 18.0), False, False)
        ball_actor.set_actor_scale3d(unreal.Vector(0.22, 0.22, 0.22))
        bridge.focus_turf_clumps_at(ball_pos)
        reseed(bridge)

        ball_cam = (0.0, -108.0, 42.0)
        ball_tgt = (0.0, 0.0, 12.0)
        bridge.set_is_winter_ball(False)
        capture("11_matchball_summer_closeup", ball_cam, ball_tgt, 26.0)

        bridge.set_is_winter_ball(True)
        capture("12_matchball_winter_closeup", ball_cam, ball_tgt, 26.0)
        checks.check("winter_ball:off:11", stat_field(results["11_matchball_summer_closeup"]["reactive_stats"], "winter_ball") == "no",
                     value=stat_field(results["11_matchball_summer_closeup"]["reactive_stats"], "winter_ball"), expect="winter_ball=no")
        checks.check("winter_ball:on:12", stat_field(results["12_matchball_winter_closeup"]["reactive_stats"], "winter_ball") == "yes",
                     value=stat_field(results["12_matchball_winter_closeup"]["reactive_stats"], "winter_ball"), expect="winter_ball=yes")

    report = {
        "tag": TAG,
        "resolution": [WIDTH, HEIGHT],
        "captures": results,
    }
    unreal.log(f"Phase 3B verification COMPLETE -> {OUT_DIR} ({len(results)} captures)")
    checks.finish(report, OUT_DIR / report_name())


if __name__ == "__main__":
    try:
        main()
    except Exception:
        unreal.log_error(traceback.format_exc())
        raise
