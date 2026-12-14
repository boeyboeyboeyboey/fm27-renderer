"""Headless UE 5.8 DX12 verification for Broadcast Visual Overhaul Phase 2B.

Captures 21 1600x900 DX12 HWRT Lumen + VSM + MegaLights renders on Emirates (5114336):
  A. Continuous 7-tier PitchCondition wear progression on Grass (200 -> 130 -> 80 -> 50 -> 0,
     plus Terrible Day Rain mudbath and a 6 m goalmouth wear close-up)
  B. Equal-condition durability comparison at Poor (50): Grass vs Hybrid vs 3G vs 4G
  C. All 8 FM27 PitchSurface profiles (3G rubber-crumb close-up, Clay dry/close-up/rain,
     Gravel, Sand, GravelClaySand)
  D. Surface-aware reactive 3D debris bursts with ground scars (Grass slide mud/turf clods,
     Rain water splash, 3G black rubber-crumb splash, Clay terracotta dust & grit plume)
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import struct
import sys
import time
import traceback
import unreal
import zlib

try:
    _HERE = Path(__file__).resolve().parent
except NameError:  # __file__ can be missing inside UE
    _HERE = Path("E:/Projects/fm27-renderer/src/ue5_gate3")
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from verify_common import Checks, apply_disabled_features, require, reseed, free_memory

ROOT = Path(__file__).resolve().parents[2]
MAP_PATH = "/Game/Gate3/Maps/Map_Gate3_Live"
TAG = os.environ.get("FM27_PHASE2B_TAG", "run1")
OUT_DIR = ROOT / "recordings" / "ue5" / "qa_broadcast_phase2b" / TAG
WIDTH = int(os.environ.get("FM27_PHASE2B_W", "1600"))
HEIGHT = int(os.environ.get("FM27_PHASE2B_H", "900"))
LUMEN_WARMUP_FRAMES = int(os.environ.get("FM27_LUMEN_WARMUP", "16"))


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


def set_surface(bridge: unreal.FM27LiveBridgeActor, checks: Checks, surf_id: int) -> None:
    """set_pitch_surface_type plus a check that the effective getter returns what was set."""
    bridge.set_pitch_surface_type(surf_id)
    got = int(bridge.get_effective_pitch_surface_type())
    checks.check(f"surface-getter:{surf_id}", got == surf_id, value=got, expect=str(surf_id))


def set_condition(bridge: unreal.FM27LiveBridgeActor, checks: Checks, rating: float) -> None:
    """set_pitch_condition_rating plus a check that the effective getter returns what was set."""
    bridge.set_pitch_condition_rating(rating)
    got = float(bridge.get_effective_pitch_condition_rating())
    checks.check(f"condition-getter:{rating:g}", abs(got - rating) <= 0.5, value=round(got, 2), expect=f"{rating:g} +-0.5")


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
    deadline = time.time() + 25.0
    while time.time() < deadline and frames_applied < 24:
        if bridge.poll_and_apply_now(0.033):
            frames_applied += 1
        time.sleep(0.03)
    require(frames_applied >= 24, f"Only {frames_applied}/24 streamed frames applied; is replay_streamer.py running?")

    rf_deadline = time.time() + 30.0
    while time.time() < rf_deadline:
        if int(bridge.get_pending_real_face_load_count()) <= 0:
            break
        bridge.poll_and_apply_now(0.033)
        time.sleep(0.05)

    cine = cam_actor.get_cine_camera_component()
    filmback = cine.get_editor_property("filmback")
    sensor_w = float(filmback.get_editor_property("sensor_width"))

    for cmd in (
        "r.RayTracing.SceneCaptures 1",
        "r.Lumen.HardwareRayTracing 1",
        "r.Lumen.HardwareRayTracing.LightingMode 1",
        "r.Lumen.Reflections.HardwareRayTracing 1",
        "r.Lumen.Reflections.HardwareRayTracing.HitLighting 1",
        "r.Shadow.Virtual.Enable 1",
        "r.MegaLights.Allowed 1",
        "r.MegaLights.HardwareRayTracing 1",
    ):
        unreal.SystemLibrary.execute_console_command(world, cmd)

    rt = unreal.RenderingLibrary.create_render_target2d(
        world, WIDTH, HEIGHT, unreal.TextureRenderTargetFormat.RTF_RGBA8_SRGB
    )
    cap = actor_sub.spawn_actor_from_class(unreal.SceneCapture2D, unreal.Vector(0, 0, 500), unreal.Rotator(0, 0, 0))
    cc = cap.capture_component2d
    cc.set_editor_property("texture_target", rt)
    cc.set_editor_property("capture_source", unreal.SceneCaptureSource.SCS_FINAL_TONE_CURVE_HDR)
    cc.set_editor_property("capture_every_frame", False)
    cc.set_editor_property("capture_on_movement", False)
    cc.set_editor_property("always_persist_rendering_state", True)
    cc.set_editor_property("use_ray_tracing_if_enabled", True)

    report: dict[str, object] = {
        "tag": TAG,
        "resolution": [WIDTH, HEIGHT],
        "frames_applied": frames_applied,
        "harness_r2": True,
        "shots": {},
    }

    def snap(name: str, loc: unreal.Vector, rot: unreal.Rotator, hfov: float, extra: dict | None = None) -> None:
        sync_capture_ppv(cc, ppv)
        cap.set_actor_location_and_rotation(loc, rot, False, False)
        cc.set_editor_property("fov_angle", hfov)
        for _ in range(LUMEN_WARMUP_FRAMES):
            cc.capture_scene()
        pixels = unreal.RenderingLibrary.read_render_target(world, rt, normalize=False)
        out_file = OUT_DIR / f"{name}.png"
        stats = write_png_and_stats(out_file, pixels)
        stats["cam_pos"] = [round(loc.x, 1), round(loc.y, 1), round(loc.z, 1)]
        stats["hfov"] = round(hfov, 2)
        stats["surface"] = int(bridge.get_effective_pitch_surface_type())
        stats["condition"] = round(float(bridge.get_effective_pitch_condition_rating()), 1)
        stats["debris_active"] = int(bridge.get_active_turf_debris_count())
        if extra:
            stats.update(extra)
        report["shots"][name] = stats
        unreal.log(f"[Phase2B] Captured {out_file.name}: {stats}")

    try:
        bridge.set_use_tv_gantry_camera(True)
        bridge.reset_broadcast_camera()
        free_memory()
        if not bridge.load_custom_stadium_for_test(str(ROOT / "stadiums" / "5114336")):
            raise RuntimeError("Failed loading Emirates 5114336")
        bridge.poll_and_apply_now(0.033)
        bridge.clear_turf_debris()
        bridge.reset_match_wear()

        b_loc = cam_actor.get_actor_location()
        b_rot = cam_actor.get_actor_rotation()
        b_hfov = float(cine.get_horizontal_field_of_view())
        cu_hfov = math.degrees(2.0 * math.atan(sensor_w / (2.0 * 50.0)))

        # =====================================================================
        # Group A: 7-Tier PitchCondition Hotspot Wear Progression on Grass (1)
        # =====================================================================
        set_surface(bridge, checks, 1)
        bridge.set_lighting_preset(1)
        bridge.set_weather_preset(1)

        reseed(bridge)
        for cond_val, label in (
            (200.0, "wear_grass_perfect_200"),
            (130.0, "wear_grass_good_130"),
            (80.0, "wear_grass_ok_80"),
            (50.0, "wear_grass_poor_50"),
            (0.0, "wear_grass_terrible_0"),
        ):
            set_condition(bridge, checks, cond_val)
            snap(label, b_loc, b_rot, b_hfov)

        # Terrible (0) Day Rain mudbath (broadcast)
        bridge.set_weather_preset(4)
        snap("wear_grass_terrible_0_rain", b_loc, b_rot, b_hfov)

        # Terrible (0) Day Clear 6-yard goalmouth close-up (verify hotspot geometry & thinned blades)
        bridge.set_weather_preset(1)
        gm_target = (-4960.0, 0.0, 10.0)
        gm_pos = (-4380.0, -390.0, 155.0)
        bridge.focus_turf_clumps_at(unreal.Vector(gm_target[0], gm_target[1], 0.0))
        snap("wear_grass_terrible_0_goalmouth_cu", unreal.Vector(*gm_pos), look_at_rotator(gm_pos, gm_target), cu_hfov)

        # =====================================================================
        # Group B: Equal-Condition Durability at Poor (50): Hybrid vs 3G vs 4G
        # =====================================================================
        bridge.set_lighting_preset(1)
        bridge.set_weather_preset(1)
        set_condition(bridge, checks, 50.0)

        for surf_id, label in (
            (8, "durability_hybrid_poor_50"),
            (2, "durability_3g_poor_50"),
            (3, "durability_4g_poor_50"),
        ):
            set_surface(bridge, checks, surf_id)
            snap(label, b_loc, b_rot, b_hfov)

        # =====================================================================
        # Group C: All Non-Grass FM27 Surfaces + 3G Rubber-Crumb Close-Up
        # =====================================================================
        # 3G SyntheticSoft (2) 3.2 m close-up showing black SBR rubber-crumb pellets
        set_surface(bridge, checks, 2)
        set_condition(bridge, checks, 170.0)
        cu3g_target = (-3610.0, -430.0, 5.0)
        cu3g_pos = (-3440.0, -710.0, 74.0)
        bridge.focus_turf_clumps_at(unreal.Vector(cu3g_target[0], cu3g_target[1], 0.0))
        snap("surface_3g_closeup", unreal.Vector(*cu3g_pos), look_at_rotator(cu3g_pos, cu3g_target), cu_hfov)

        # Clay (6) dry broadcast, close-up, and Day Rain wet puddles
        set_surface(bridge, checks, 6)
        set_condition(bridge, checks, 120.0)
        bridge.set_weather_preset(1)
        snap("surface_clay_dry", b_loc, b_rot, b_hfov)
        snap("surface_clay_closeup", unreal.Vector(*cu3g_pos), look_at_rotator(cu3g_pos, cu3g_target), cu_hfov)
        bridge.set_weather_preset(4)
        snap("surface_clay_rain", b_loc, b_rot, b_hfov)

        # Gravel (5), Sand (7), GravelClaySand (4) dry broadcast
        bridge.set_weather_preset(1)
        set_condition(bridge, checks, 120.0)
        for surf_id, label in (
            (5, "surface_gravel_dry"),
            (7, "surface_sand_dry"),
            (4, "surface_gravelclaysand_dry"),
        ):
            set_surface(bridge, checks, surf_id)
            snap(label, b_loc, b_rot, b_hfov)

        # =====================================================================
        # Group D: Reactive 3D Surface-Aware Debris Bursts (2.4 m Close-Ups)
        # =====================================================================
        burst_pos = unreal.Vector(-3585.0, -410.0, 0.0)
        burst_dir = unreal.Vector(0.76, 0.65, 0.0)
        deb_target = (-3585.0, -405.0, 14.0)
        deb_pos = (-3445.0, -640.0, 62.0)
        deb_rot = look_at_rotator(deb_pos, deb_target)

        debris_specs = [
            ("debris_grass_slide_clods", 1, 130.0, 1, 1, 90),
            ("debris_rain_water_splash", 1, 150.0, 4, 2, 56),
            ("debris_3g_rubber_crumb", 2, 160.0, 1, 3, 96),
            ("debris_clay_dust_plume", 6, 120.0, 1, 4, 52),
        ]
        for label, surf_id, cond_val, wx_preset, burst_kind, count in debris_specs:
            bridge.clear_turf_debris()
            bridge.reset_match_wear()
            set_surface(bridge, checks, surf_id)
            set_condition(bridge, checks, cond_val)
            bridge.set_lighting_preset(1)
            bridge.set_weather_preset(wx_preset)
            bridge.focus_turf_clumps_at(burst_pos)
            if burst_kind == 1:
                # Pre-burst twin of the grass shot (same pose, no particles): the pixel check diffs the two.
                snap("debris_pre_burst_grass_slide_clods", unreal.Vector(*deb_pos), deb_rot, cu_hfov)
            bridge.trigger_reactive_debris_burst_for_test(burst_pos, burst_dir, burst_kind, count)
            active_now = int(bridge.get_active_turf_debris_count())
            checks.check(f"debris-active:{label}", active_now > 0, value=active_now, expect="> 0 right after the burst (FM27_DISABLE_FEATURES=debris gives 0)")
            snap(label, unreal.Vector(*deb_pos), deb_rot, cu_hfov, {"burst_kind": burst_kind})

        bridge.clear_turf_debris()
        checks.finish(report, str(OUT_DIR / "report.json"))
        unreal.log(f"[Phase2B] VERIFY COMPLETE -> {OUT_DIR}")
    except Exception:
        unreal.log_error("[Phase2B] Verification failed:\n" + traceback.format_exc())
        raise
    finally:
        cap.destroy_actor()
        unreal.RenderingLibrary.release_render_target2d(rt)


if __name__ == "__main__":
    main()
