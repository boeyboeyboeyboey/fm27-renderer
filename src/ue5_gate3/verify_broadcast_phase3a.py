"""Headless UE 5.8 DX12 verification for Broadcast Visual Overhaul Phase 3A.

Captures 14 1600x900 DX12 HWRT Lumen + VSM + MegaLights renders across all 6 target
ported stadiums (zero manual per-stadium placement):
  - Emirates (5114336), Anfield (676), Leicester (5110660), Camp Nou (1040),
    La Bombonera (102443), Allianz Arena (8700726)
  - Leicester A/B roof cutaway proof (OFF vs ON, shadow-preserving)
  - 3D VAT spectator close-ups (Idle vs ExtraBigCelebration + Confetti)
  - HomeTargetAttendance early blowout departure (96% vs 52%)
  - Night derby pyro flares (wind-drifted volumetric lit smoke + MegaLights glow)
"""

from __future__ import annotations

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
TAG = os.environ.get("FM27_PHASE3A_TAG", "run1")
OUT_DIR = ROOT / "recordings" / "ue5" / "qa_broadcast_phase3a" / TAG
WIDTH = int(os.environ.get("FM27_PHASE3A_W", "1600"))
HEIGHT = int(os.environ.get("FM27_PHASE3A_H", "900"))
LUMEN_WARMUP_FRAMES = int(os.environ.get("FM27_LUMEN_WARMUP", "14"))
# FM27_DISABLE_FEATURES=cutaway must also win over the explicit set_roof_cutaway_override(True, ...) calls below.
CUTAWAY_ON = "cutaway" not in disabled_features()
MAX_CROWD = 60000  # automatic spectator cap (Camp Nou / Allianz hit it)


def stat_int(summary: str, key: str) -> int:
    """Read one integer field from a get_spawned_crowd_stats() summary; -1 when absent."""
    m = re.search(rf"\b{key}=(\d+)", summary)
    return int(m.group(1)) if m else -1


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
    cam_actor = next((a for a in all_actors if a.get_actor_label() == "BroadcastCamera"), None)
    ppv = next((a for a in all_actors if a.get_actor_label() == "PostProcess_BroadcastTV"), None)
    if bridge is None or cam_actor is None or ppv is None:
        raise RuntimeError("Missing FM27LiveBridgeActor, BroadcastCamera, or PostProcess_BroadcastTV")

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
    require(frames_applied >= 3, f"Phase3A: only {frames_applied}/3 replay frames applied (is replay_streamer.py running?)")
    unreal.log(f"Phase3A QA: applied {frames_applied} replay frames (visible={bridge.get_visible_on_pitch_count()})")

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
    stadium_stats: dict[str, dict] = {}
    loaded_stadium: str | None = None

    def load_stadium(sid: str) -> None:
        nonlocal loaded_stadium
        if loaded_stadium == sid:
            return
        st_dir = str(ROOT / "stadiums" / sid)
        free_memory()
        ok = bridge.load_custom_stadium_for_test(st_dir)
        if not ok:
            raise RuntimeError(f"Failed loading stadium {st_dir}")
        free_memory()  # the old stadium is unreferenced only after the load
        loaded_stadium = sid
        count = int(bridge.get_spawned_crowd_count())
        summary = str(bridge.get_spawned_crowd_stats())
        stadium_stats[sid] = {"spawned_crowd_count": count, "summary": summary}
        checks.check(f"crowds:count:{sid}", 0 < count <= MAX_CROWD, value=count, expect=f"0 < count <= {MAX_CROWD}")
        unreal.log(f"Phase3A Stadium {sid}: {summary}")

    def capture(name: str, cam_pos=None, cam_target=None, fov_deg: float | None = None, warmup: int = LUMEN_WARMUP_FRAMES) -> None:
        bridge.poll_and_apply_now(0.016)
        sync_capture_ppv(cc, ppv)
        if cam_pos is not None and cam_target is not None:
            loc = unreal.Vector(*cam_pos)
            rot = look_at_rotator(cam_pos, cam_target)
            fov = float(fov_deg if fov_deg is not None else 36.0)
        else:
            loc = cam_actor.get_actor_location()
            rot = cam_actor.get_actor_rotation()
            focal = float(cam_actor.get_cine_camera_component().get_editor_property("current_focal_length"))
            fov = math.degrees(2.0 * math.atan(36.0 / (2.0 * max(focal, 12.0))))
        cap.set_actor_location_and_rotation(loc, rot, False, False)
        cc.set_editor_property("fov_angle", fov)
        for _ in range(warmup):
            cc.capture_scene()
        pixels = unreal.RenderingLibrary.read_render_target(world, rt, normalize=False)
        stats = write_png_and_stats(OUT_DIR / f"{name}.png", pixels)
        stats["crowd_count"] = int(bridge.get_spawned_crowd_count())
        stats["stadium"] = str(bridge.get_active_stadium_label())
        stats["crowd_stats"] = str(bridge.get_spawned_crowd_stats())
        results[name] = stats
        unreal.log(f"Captured {name}.png -> luma={stats['mean_luma']} clip={stats['clipped_frac']} crowd={stats['crowd_count']}")

    def lc(r: float, g: float, b: float) -> unreal.LinearColor:
        return unreal.LinearColor(r, g, b, 1.0)

    # Set clean hybrid/grass pitch for stadium atmosphere showcase
    bridge.set_pitch_surface_type(8)
    bridge.set_pitch_condition_rating(192.0)
    # Was set inside block 1; moved here so a part that skips block 1 has it too (it is also the bridge default).
    bridge.set_use_tv_gantry_camera(True)

    # The scene is split into numbered stadium blocks: one load_stadium call plus the captures that follow it. Env
    # FM27_BLOCKS picks the blocks this UE process runs (verify_common.run_block). Each load keeps ~4 GB of commit that
    # GC cannot free, so the runner runs blocks 1-3 and 4-6 in two processes. State a block relies on from an earlier
    # block is set again at the start of the block, and reseed() at the end of each block's setup makes its effect RNGs
    # and animation clocks independent of the blocks before it, so a part renders the same as a full run would.
    gantry_mid_cam = (0.0, -5850.0, 2250.0)
    gantry_mid_tgt = (0.0, 1200.0, 280.0)
    gantry_east_cam = (2400.0, -5650.0, 2150.0)
    gantry_east_tgt = (4600.0, 1600.0, 420.0)

    # ---- 1. Emirates (5114336) Day Clear: Packed stands, flags + surfer banner, mood contrast, blowout ----
    if run_block(1):
        load_stadium("5114336")
        bridge.set_roof_cutaway_override(CUTAWAY_ON, -3350.0, 1150.0)
        bridge.set_lighting_preset(1)
        bridge.set_weather_preset(1)
        bridge.set_crowd_team_colors(lc(0.78, 0.05, 0.07), lc(0.95, 0.95, 0.96), lc(0.06, 0.25, 0.72), lc(0.96, 0.85, 0.14))
        bridge.set_crowd_attendance(0.96, 0.94)
        bridge.set_crowd_moods(3, 0)  # IdleHappy / IdleNeutral
        bridge.set_crowd_tendency_flags(4 | 8)  # Flags + GiantFlags
        bridge.advance_atmosphere_for_test(1.5, 10)
        reseed(bridge)
        capture("01_emirates_day_crowds", cam_pos=gantry_mid_cam, cam_target=gantry_mid_tgt, fov_deg=39.6)
        capture("11_emirates_attendance_96pct", cam_pos=gantry_mid_cam, cam_target=gantry_mid_tgt, fov_deg=39.6)

        # Stand mid-shot close-up: Idle vs Wild Goal Celebration + Confetti
        stand_cam = (-1400.0, 2150.0, 740.0)
        stand_tgt = (-400.0, 5600.0, 620.0)
        bridge.set_crowd_moods(0, 0)
        bridge.set_crowd_tendency_flags(4)
        bridge.advance_atmosphere_for_test(0.8, 6)
        capture("08_emirates_crowd_midshot", cam_pos=stand_cam, cam_target=stand_tgt, fov_deg=34.0)

        bridge.set_crowd_moods(53, 57)  # ExtraBigCelebration vs GoalConcededMajorDisappointment
        bridge.set_crowd_tendency_flags(4 | 2)  # Flags + Confetti
        bridge.advance_atmosphere_for_test(1.6, 16)
        capture("09_emirates_goal_celebration_closeup", cam_pos=stand_cam, cam_target=stand_tgt, fov_deg=34.0)

        # Late blowout early departure: IDENTICAL camera framing as 11_emirates_attendance_96pct -> Home 52%, Away 95%
        bridge.set_crowd_tendency_flags(0)
        bridge.set_crowd_moods(57, 54)
        bridge.set_crowd_attendance(0.52, 0.95)
        bridge.advance_atmosphere_for_test(0.5, 4)
        capture("12_emirates_blowout_52pct", cam_pos=gantry_mid_cam, cam_target=gantry_mid_tgt, fov_deg=39.6)

    # ---- 2. Anfield (676): Day Clear + Night Rain Pyro ----
    if run_block(2):
        load_stadium("676")
        bridge.set_roof_cutaway_override(CUTAWAY_ON, -3350.0, 1150.0)
        bridge.set_lighting_preset(1)
        bridge.set_weather_preset(1)
        bridge.set_crowd_team_colors(lc(0.76, 0.04, 0.06), lc(0.95, 0.94, 0.92), lc(0.08, 0.36, 0.78), lc(0.96, 0.96, 0.98))
        bridge.set_crowd_attendance(0.97, 0.95)
        bridge.set_crowd_moods(20, 3)  # KickOffCheer
        bridge.set_crowd_tendency_flags(4 | 8)
        bridge.advance_atmosphere_for_test(1.2, 8)
        reseed(bridge)
        capture("02_anfield_day_crowds", cam_pos=gantry_mid_cam, cam_target=gantry_mid_tgt, fov_deg=39.6)

        bridge.set_lighting_preset(3)
        bridge.set_weather_preset(3)  # Night Rain
        bridge.set_crowd_moods(53, 57)
        bridge.set_wind_direction_deg(24.0, 0.55)
        bridge.set_crowd_tendency_flags(1 | 4)  # Flares + Flags
        bridge.advance_atmosphere_for_test(6.0, 42)
        capture("14_anfield_night_rain_pyro", cam_pos=gantry_mid_cam, cam_target=(0.0, 1800.0, 520.0), fov_deg=42.0)

    # ---- 3. Leicester (5110660): A/B South Roof Cutaway Proof + PBR Close-up ----
    if run_block(3):
        load_stadium("5110660")
        bridge.set_wind_direction_deg(24.0, 0.55)  # carried from block 2 (Anfield night rain) in a full run
        bridge.set_lighting_preset(1)
        bridge.set_weather_preset(1)
        bridge.set_crowd_team_colors(lc(0.04, 0.22, 0.74), lc(0.96, 0.96, 0.98), lc(0.76, 0.08, 0.10), lc(0.95, 0.95, 0.96))
        bridge.set_crowd_attendance(0.95, 0.93)
        bridge.set_crowd_moods(3, 0)
        bridge.set_crowd_tendency_flags(4)
        bridge.advance_atmosphere_for_test(1.0, 6)
        reseed(bridge)

        # First: cutaway OFF (shows original low South roof bar center1_25/30/69 blocking broadcast camera)
        bridge.set_roof_cutaway_override(False, -3350.0, 1150.0)
        capture("07_leicester_cutaway_OFF_before", cam_pos=gantry_mid_cam, cam_target=gantry_mid_tgt, fov_deg=39.6)

        # Second: cutaway ON (unobstructed broadcast sightline while preserving roof shadows)
        bridge.set_roof_cutaway_override(CUTAWAY_ON, -3350.0, 1150.0)
        capture("03_leicester_day_cutaway", cam_pos=gantry_mid_cam, cam_target=gantry_mid_tgt, fov_deg=39.6)

        # Third: Leicester architectural close-up showing triplanar PBR micro-detail on BaseColor-only geometry
        capture("10_leicester_pbr_closeup", cam_pos=(-1800.0, 2600.0, 880.0), cam_target=(2200.0, 5600.0, 1180.0), fov_deg=34.0)

    # ---- 4. Camp Nou (1040): 60k automatic cap ----
    if run_block(4):
        load_stadium("1040")
        bridge.set_wind_direction_deg(24.0, 0.55)  # carried from block 2 in a full run
        bridge.set_roof_cutaway_override(CUTAWAY_ON, -3350.0, 1150.0)
        bridge.set_lighting_preset(1)
        bridge.set_weather_preset(1)
        bridge.set_crowd_team_colors(lc(0.05, 0.16, 0.56), lc(0.68, 0.06, 0.18), lc(0.92, 0.92, 0.94), lc(0.10, 0.12, 0.18))
        bridge.set_crowd_attendance(0.95, 0.90)
        bridge.set_crowd_moods(36, 1)  # AttackBuildupExcitedAnticipation
        bridge.set_crowd_tendency_flags(4 | 8)
        bridge.advance_atmosphere_for_test(1.2, 8)
        reseed(bridge)
        capture("04_campnou_day_crowds", cam_pos=gantry_mid_cam, cam_target=gantry_mid_tgt, fov_deg=39.6)

    # ---- 5. La Bombonera (102443): Golden Hour + Night Derby Pyro ----
    if run_block(5):
        load_stadium("102443")
        bridge.set_wind_direction_deg(24.0, 0.55)  # carried from block 2 in a full run (day shot); night shot sets -32
        bridge.set_roof_cutaway_override(CUTAWAY_ON, -3350.0, 1150.0)
        bridge.set_lighting_preset(2)  # Golden Hour
        bridge.set_weather_preset(1)
        bridge.set_crowd_team_colors(lc(0.05, 0.18, 0.54), lc(0.96, 0.78, 0.05), lc(0.84, 0.06, 0.08), lc(0.96, 0.96, 0.96))
        bridge.set_crowd_attendance(0.98, 0.94)
        bridge.set_crowd_moods(54, 24)  # BigCelebration vs Booing
        bridge.set_crowd_tendency_flags(4 | 8)
        bridge.advance_atmosphere_for_test(1.5, 10)
        reseed(bridge)
        capture("05_bombonera_day_crowds", cam_pos=gantry_east_cam, cam_target=gantry_east_tgt, fov_deg=42.0)

        # Night derby pyro flares + flags + confetti aimed toward the steep East/North ultras stands
        bridge.set_lighting_preset(3)
        bridge.set_weather_preset(1)
        bridge.set_wind_direction_deg(-32.0, 0.55)
        bridge.set_crowd_moods(53, 21)
        bridge.set_crowd_tendency_flags(1 | 2 | 4 | 8)
        bridge.advance_atmosphere_for_test(6.0, 42)
        capture("13_bombonera_night_derby_flares", cam_pos=gantry_east_cam, cam_target=(4600.0, 1200.0, 720.0), fov_deg=44.0)

    # ---- 6. Allianz Arena (8700726): Night Floodlights ----
    if run_block(6):
        load_stadium("8700726")
        bridge.set_wind_direction_deg(-32.0, 0.55)  # carried from block 5 (night derby) in a full run
        bridge.set_roof_cutaway_override(CUTAWAY_ON, -3350.0, 1150.0)
        bridge.set_lighting_preset(3)
        bridge.set_weather_preset(1)
        bridge.set_crowd_team_colors(lc(0.82, 0.05, 0.09), lc(0.96, 0.96, 0.97), lc(0.94, 0.80, 0.06), lc(0.05, 0.05, 0.06))
        bridge.set_crowd_attendance(0.97, 0.94)
        bridge.set_crowd_moods(4, 0)
        bridge.set_crowd_tendency_flags(4 | 8)
        bridge.advance_atmosphere_for_test(1.5, 10)
        reseed(bridge)
        capture("06_allianz_night_crowds", cam_pos=gantry_mid_cam, cam_target=gantry_mid_tgt, fov_deg=39.6)

    # ---- Tendency props: stats must show each prop family exactly when its flag bit was set ----
    # (bit 1 Flares -> flares + smoke, bit 2 Confetti, bit 8 GiantFlags -> banners). The plain-Flags bit (4) is not
    # countable: "flags=110" is the same number with the mask at 0, so only pixels could show it.
    # Each check reads the capture of one block, so it runs only in the part that ran that block (blocks 1, 2, 5).
    def crowd_stat(shot: str, key: str) -> int:
        return stat_int(results[shot]["crowd_stats"], key)

    if run_block(1):
        checks.check("tendency:giant_flags_present:01", crowd_stat("01_emirates_day_crowds", "banners") > 0,
                     value=crowd_stat("01_emirates_day_crowds", "banners"), expect="banners > 0 with mask 4|8")
        checks.check("tendency:giant_flags_absent:08", crowd_stat("08_emirates_crowd_midshot", "banners") == 0,
                     value=crowd_stat("08_emirates_crowd_midshot", "banners"), expect="banners == 0 with mask 4")
        checks.check("tendency:confetti:09", crowd_stat("09_emirates_goal_celebration_closeup", "confetti") > 0,
                     value=crowd_stat("09_emirates_goal_celebration_closeup", "confetti"), expect="confetti > 0 with mask 4|2")
    if run_block(2):
        checks.check("tendency:flares:14", crowd_stat("14_anfield_night_rain_pyro", "flares") > 0,
                     value=crowd_stat("14_anfield_night_rain_pyro", "flares"), expect="flares > 0 with mask 1|4")
        checks.check("tendency:smoke:14", crowd_stat("14_anfield_night_rain_pyro", "smoke") > 0,
                     value=crowd_stat("14_anfield_night_rain_pyro", "smoke"), expect="smoke > 0 after 6 s of flares")
    if run_block(5):
        pyro13 = {k: crowd_stat("13_bombonera_night_derby_flares", k) for k in ("flares", "smoke", "confetti", "banners")}
        checks.check("tendency:all_props:13", all(v > 0 for v in pyro13.values()), value=pyro13,
                     expect="flares, smoke, confetti, banners all > 0 with mask 1|2|4|8")

    # Attendance only drives a shader parameter (HomeAttendanceFrac): the spawn total is identical at 96% and 52%, so
    # no count check can see it. It is checked in pixels (broadcast_checks/phase3a.py: attendance_stands_differ).

    report = {
        "tag": TAG,
        "resolution": [WIDTH, HEIGHT],
        "stadium_stats": stadium_stats,
        "captures": results,
    }
    unreal.log(f"Phase 3A verification COMPLETE -> {OUT_DIR} ({len(results)} captures)")
    checks.finish(report, OUT_DIR / report_name())


if __name__ == "__main__":
    try:
        main()
    except Exception:
        unreal.log_error(traceback.format_exc())
        raise
