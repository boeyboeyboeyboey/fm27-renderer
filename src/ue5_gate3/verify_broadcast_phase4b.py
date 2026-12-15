"""Headless UE 5.8 DX12 verification for Broadcast Visual Overhaul Phase 4B.

Verifies per-player surface realism & atmosphere on real streamed FM27 frames (with RealFaces):
  1. Clean minute-1 kit baseline vs wet Grass 75-min mud & grass skid stains
  2. Dry Clay terracotta dust skid stains vs 3G black SBR rubber-crumb scuffs
  3. Night floodlights athletic sweat sheen (darkened jersey sweat zone + skin specular + safe RealFaces nape)
  4. GPU vertex-shader aerodynamic kit flutter A/B (OFF vs ON, zero collar/waist/sock skin poke-through)
  5. Cold-weather volumetric lit breath vapor (-1.5 C night close-up + Snow broadcast)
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
except NameError:  # __file__ can be missing inside UE
    _HERE = Path("E:/Projects/fm27-renderer/src/ue5_gate3")
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from verify_common import Checks, _resolve_prop, apply_disabled_features, disabled_features, require, reseed, free_memory  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
MAP_PATH = "/Game/Gate3/Maps/Map_Gate3_Live"
TAG = os.environ.get("FM27_PHASE4B_TAG", "run1")
OUT_DIR = ROOT / "recordings" / "ue5" / "qa_broadcast_phase4b" / TAG
WIDTH = int(os.environ.get("FM27_PHASE4B_W", "1600"))
HEIGHT = int(os.environ.get("FM27_PHASE4B_H", "900"))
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


def parse_entity_stats(line: str) -> dict | None:
    if line.startswith("hidden=1"):
        return None
    m = re.search(
        r"idx=(\d+)\s+pos=\(([-\d.]+),([-\d.]+),([-\d.]+)\)\s+spd=([-\d.]+).*?rf=(\d+)",
        line,
    )
    if not m:
        return None
    return {
        "idx": int(m.group(1)),
        "pos": (float(m.group(2)), float(m.group(3)), float(m.group(4))),
        "spd": float(m.group(5)),
        "rf": int(m.group(6)),
    }


def is_los_clear(cam_xy: tuple[float, float], tgt_xy: tuple[float, float], subject_idx: int, all_ents: list[dict], clearance_cm: float = 110.0) -> bool:
    ax, ay = cam_xy
    bx, by = tgt_xy
    vx, vy = bx - ax, by - ay
    vlen2 = max(1e-6, vx * vx + vy * vy)
    for other in all_ents:
        if other["idx"] == subject_idx:
            continue
        ox, oy = other["pos"][0], other["pos"][1]
        t = max(0.0, min(1.0, ((ox - ax) * vx + (oy - ay) * vy) / vlen2))
        if t < 0.05 or t > 0.98:
            continue
        px, py = ax + t * vx, ay + t * vy
        if math.hypot(ox - px, oy - py) < clearance_cm:
            return False
    return True


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    level_sub = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    if not level_sub.load_level(MAP_PATH):
        raise RuntimeError(f"Failed to load {MAP_PATH}")
    world = level_sub.get_current_level().get_world()

    all_actors = actor_sub.get_all_level_actors()
    bridge = next((a for a in all_actors if a.get_class().get_name() == "FM27LiveBridgeActor"), None)
    ppv = next((a for a in all_actors if a.get_actor_label() == "PostProcess_BroadcastTV"), None)
    if not bridge or not ppv:
        raise RuntimeError("Missing FM27LiveBridgeActor or PostProcess_BroadcastTV")

    if not bridge.initialize_live_rig():
        raise RuntimeError("FM27LiveBridgeActor.initialize_live_rig() returned False")

    checks = Checks()
    apply_disabled_features(bridge, checks)
    reseed(bridge)

    # Verify live ApplyFrame exertion/stain accumulation across 25 live streamed frames before freezing A/B slot
    bridge.clear_player_surface_state_for_test()
    bridge.set_pitch_surface_type(1)
    bridge.set_weather_preset(3)
    live_accum_before = [str(bridge.get_player_surface_stats(k)) for k in range(11, 25)]
    applied = 0
    deadline = time.time() + 18.0
    while applied < 25 and time.time() < deadline:
        if bridge.poll_and_apply_now(0.033):
            applied += 1
        else:
            time.sleep(0.01)
    require(applied >= 25, f"Phase4B: only {applied}/25 live frames applied; is replay_streamer running?")
    for _ in range(45):
        bridge.poll_and_apply_now(0.033)
        time.sleep(0.035)
    live_accum_after = [str(bridge.get_player_surface_stats(k)) for k in range(11, 25)]

    # Freeze one clean live frame in RecordedTestSlots so all A/B comparisons shoot the EXACT same player pose!
    bridge.clear_recorded_test_slots()
    bridge.record_last_slot_for_test()

    free_memory()
    if not bridge.load_custom_stadium_for_test(str(ROOT / "stadiums" / "5114336")):
        raise RuntimeError("Failed loading stadium 5114336")

    lc = lambda r, g, b: unreal.LinearColor(r, g, b, 1.0)
    bridge.set_use_tv_gantry_camera(True)
    bridge.set_crowd_team_colors(lc(0.78, 0.05, 0.07), lc(0.95, 0.95, 0.96), lc(0.06, 0.25, 0.72), lc(0.96, 0.85, 0.14))
    bridge.set_crowd_attendance(0.95, 0.93)
    bridge.set_crowd_moods(3, 0)
    bridge.set_crowd_tendency_flags(4)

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

    # Scan visible players and pick an unoccluded RealFaces subject (prefer white-shorts Arsenal home player so mud/clay/crumb stains pop visually!)
    ents = []
    for idx in range(50):
        st = parse_entity_stats(str(bridge.get_entity_motion_stats(idx)))
        if st is not None:
            ents.append(st)
    if not ents:
        raise RuntimeError("No visible entities found")

    def find_best_subject():
        best = None
        best_sc = -1e9
        for e in ents:
            px, py, _pz = e["pos"]
            if abs(px) > 4500.0 or abs(py) > 2800.0:
                continue
            for az_deg in (-125.0, -55.0, 55.0, 125.0, -90.0, 90.0):
                rad = math.radians(az_deg)
                cx = px + math.cos(rad) * 340.0
                cy = py + math.sin(rad) * 340.0
                if is_los_clear((cx, cy), (px, py), e["idx"], ents, 115.0):
                    # Also check tight 210 cm head/torso cam clearance
                    hcx = px + math.cos(rad) * 215.0
                    hcy = py + math.sin(rad) * 215.0
                    if not is_los_clear((hcx, hcy), (px, py), e["idx"], ents, 90.0):
                        continue
                    sc = e["rf"] * 50.0 + (20.0 if e["idx"] >= 20 else 0.0) - abs(px) * 0.002
                    if sc > best_sc:
                        best_sc = sc
                        best = (e, az_deg)
        return best

    picked = find_best_subject()
    if picked is None:
        subject, az_deg = max(ents, key=lambda e: e["rf"]), -90.0
    else:
        subject, az_deg = picked
    sidx = subject["idx"]
    sx, sy, _sz = subject["pos"]
    rad = math.radians(az_deg)
    full_cam = (sx + math.cos(rad) * 420.0, sy + math.sin(rad) * 420.0, 118.0)
    full_tgt = (sx, sy, 86.0)
    upper_cam = (sx + math.cos(rad) * 245.0, sy + math.sin(rad) * 245.0, 150.0)
    upper_tgt = (sx, sy, 138.0)
    hem_cam = (sx + math.cos(rad) * 235.0, sy + math.sin(rad) * 235.0, 102.0)
    hem_tgt = (sx, sy, 92.0)
    unreal.log(f"Phase4B subject idx={sidx} rf={subject['rf']} pos=({sx:.1f},{sy:.1f}) az={az_deg}deg")

    results: dict[str, dict] = {}

    def set_sweat_enabled(flag: bool) -> None:
        # Resolve UE's Python name for bEnablePlayerSweat and read it back; fail loudly if it does not stick.
        attr = _resolve_prop(bridge, "bEnablePlayerSweat")
        bridge.set_editor_property(attr, flag)
        if bridge.get_editor_property(attr) is not flag:
            raise RuntimeError(f"Cannot set the bridge sweat flag ({attr})")

    def capture(name: str, cam_pos: tuple[float, float, float], cam_target: tuple[float, float, float], fov_deg: float, warmup: int = LUMEN_WARMUP_FRAMES) -> dict:
        sync_capture_ppv(cc, ppv)
        cap.set_actor_location_and_rotation(unreal.Vector(*cam_pos), look_at_rotator(cam_pos, cam_target), False, False)
        cc.set_editor_property("fov_angle", fov_deg)
        for _ in range(warmup):
            cc.capture_scene()
        pixels = unreal.RenderingLibrary.read_render_target(world, rt, normalize=False)
        stats = write_png_and_stats(OUT_DIR / f"{name}.png", pixels)
        stats["surface_stats"] = str(bridge.get_player_surface_stats(sidx))
        stats["breath_puffs"] = int(bridge.get_active_breath_particle_count())
        results[name] = stats
        unreal.log(f"Captured {name}.png -> luma={stats['mean_luma']} clip={stats['clipped_frac']} breath={stats['breath_puffs']}")
        return stats

    # ---- Sheet 1: Surface-aware progressive kit/boot stains (same pose, same camera!) ----
    # 1. Clean minute-1 Grass kit baseline
    bridge.set_lighting_preset(1)  # Day Clear
    bridge.set_weather_preset(1)   # Clear
    bridge.set_pitch_surface_type(1)  # Grass
    bridge.set_pitch_condition_rating(195.0)
    bridge.clear_player_surface_state_for_test()
    bridge.set_kit_flutter_override_for_test(0.0, 0.0, 0.0)
    bridge.advance_atmosphere_for_test(0.25, 4)
    reseed(bridge)  # immediately before the first capture
    capture("01_kit_clean_grass", full_cam, full_tgt, 42.0)

    # 2. Wet Grass 75-min + slide tackle mud & grass skid stains
    bridge.set_weather_preset(3)  # Rain (wet mud & glossy sheen)
    bridge.set_pitch_surface_type(1)  # Grass
    bridge.set_pitch_condition_rating(45.0)  # Poor muddy pitch
    bridge.seed_player_exertion_for_test(0.85, 0.88, 0.72)
    bridge.trigger_player_slide_stain_for_test(sidx, 0.95, 0.92, 0.85)
    bridge.advance_atmosphere_for_test(0.25, 4)
    capture("02_kit_mud_grass_75min", full_cam, full_tgt, 42.0)

    # 3. Dry Clay (Ascheplatz) terracotta dust stains
    bridge.set_weather_preset(1)  # Dry Clear
    bridge.set_pitch_surface_type(6)  # Clay
    bridge.set_pitch_condition_rating(80.0)
    bridge.seed_player_exertion_for_test(0.75, 0.88, 0.78)
    bridge.trigger_player_slide_stain_for_test(sidx, 0.94, 0.92, -0.85)
    bridge.advance_atmosphere_for_test(0.25, 4)
    capture("03_kit_clay_dust_skid", full_cam, full_tgt, 42.0)

    # 4. 3G Synthetic black SBR rubber-crumb scuffs (zero brown mud)
    bridge.set_weather_preset(1)  # Clear
    bridge.set_pitch_surface_type(2)  # 3G SyntheticSoft
    bridge.set_pitch_condition_rating(95.0)
    bridge.seed_player_exertion_for_test(0.75, 0.86, 0.78)
    bridge.trigger_player_slide_stain_for_test(sidx, 0.92, 0.88, 0.80)
    bridge.advance_atmosphere_for_test(0.25, 4)
    capture("04_kit_3g_rubber_crumb", full_cam, full_tgt, 42.0)

    # 4b. Stain control: identical light, weather, pitch, pose and exertion as 04, stains zeroed. Only the stains
    # differ, so 04 vs 11 isolates FM27_DISABLE_FEATURES=stains (the 01..04 pairs also differ in weather/pitch light).
    bridge.seed_player_exertion_for_test(0.75, 0.0, 0.0)
    bridge.set_kit_flutter_override_for_test(0.0, 0.0, 0.0)
    bridge.advance_atmosphere_for_test(0.25, 4)
    capture("11_kit_stain_control_clean", full_cam, full_tgt, 42.0)

    # ---- Sheet 2: Sweat sheen, GPU aerodynamic kit flutter A/B, and cold-weather breath vapor ----
    # 5. Night floodlights athletic sweat sheen (darkened jersey sweat patch + forearm/face specular, safe nape)
    bridge.set_lighting_preset(3)  # Night Floodlights
    bridge.set_weather_preset(3)   # Rain
    bridge.set_pitch_surface_type(8)  # Hybrid
    bridge.set_pitch_condition_rating(160.0)
    bridge.seed_player_exertion_for_test(0.95, 0.55, 0.45)
    bridge.trigger_player_slide_stain_for_test(sidx, 0.45, 0.35, 0.5)
    bridge.set_kit_flutter_override_for_test(0.0, 0.0, 0.0)
    bridge.set_ambient_temperature_for_test(12.0)  # Warm night -> 0 breath
    bridge.advance_atmosphere_for_test(0.25, 4)
    capture("05_night_sweat_sheen", upper_cam, upper_tgt, 34.0)

    # 5b. Sweat A/B pair under CLEAR night weather: rain particles differ between captures, and in rain the
    # sweat-off pair still differed by MAD 3.85 with sweat disabled (r2mut2), the same as the real sweat effect.
    # 05c = sweat on, 12 = same shot with sweat forced off at runtime. The kit-flutter setter re-pushes every
    # player's surface data (it is the cheapest public re-push); flutter stays 0 here.
    bridge.set_weather_preset(1)  # Clear
    bridge.seed_player_exertion_for_test(0.95, 0.55, 0.45)
    bridge.set_kit_flutter_override_for_test(0.0, 0.0, 0.0)
    bridge.advance_atmosphere_for_test(0.25, 4)
    capture("05c_night_clear_sweat_on", upper_cam, upper_tgt, 34.0)
    sweat_default = "sweat" not in disabled_features()
    set_sweat_enabled(False)
    bridge.set_kit_flutter_override_for_test(0.0, 0.0, 0.0)
    capture("12_night_sweat_off", upper_cam, upper_tgt, 34.0)
    set_sweat_enabled(sweat_default)
    bridge.set_kit_flutter_override_for_test(0.0, 0.0, 0.0)

    # 6 & 7. GPU Aerodynamic Kit Flutter A/B (Day Clear, exact same hem close-up: OFF vs ON)
    bridge.set_lighting_preset(1)
    bridge.set_weather_preset(1)
    bridge.clear_player_surface_state_for_test()
    bridge.set_kit_flutter_override_for_test(0.0, 0.0, 0.0)
    capture("06_flutter_off", hem_cam, hem_tgt, 34.0)

    bridge.set_kit_flutter_override_for_test(0.95, 680.0, -420.0)
    capture("07_flutter_on", hem_cam, hem_tgt, 34.0)
    # The flutter wave is driven by the material Time node, so one capture can land near a zero crossing.
    # A second capture ~0.35 s later gives the pixel check a max over two phases (R2 baseline: 6.5 vs 3.2 MAD).
    time.sleep(0.35)
    capture("07b_flutter_on_later", hem_cam, hem_tgt, 34.0)

    # 8. Cold-weather volumetric lit breath vapor (-1.5 C night close-up on RealFaces subject)
    bridge.set_lighting_preset(3)  # Night Floodlights (crisp backlit breath contrast!)
    bridge.set_weather_preset(1)   # Clear crisp cold air
    bridge.set_pitch_surface_type(8)
    bridge.set_pitch_condition_rating(175.0)
    bridge.seed_player_exertion_for_test(0.80, 0.35, 0.25)
    bridge.set_kit_flutter_override_for_test(0.35, 220.0, 110.0)
    bridge.set_ambient_temperature_for_test(-1.5)
    # Step 0.28 s (7 steps) so exhaled breath puffs sit cleanly right in front of the mouth
    bridge.advance_atmosphere_for_test(0.28, 7)
    capture("08_cold_breath_night_minus1c", upper_cam, upper_tgt, 34.0)

    # 9. Wide Emirates TV Gantry broadcast in Snow (clear manual temp override to exercise Snow auto-cold <= 0.5 C!)
    gantry_cam = (0.0, -5850.0, 2250.0)
    gantry_tgt = (0.0, 1200.0, 280.0)
    bridge.clear_player_surface_state_for_test()
    bridge.seed_player_exertion_for_test(0.75, 0.45, 0.35)
    bridge.set_lighting_preset(3)  # Night Snow
    bridge.set_weather_preset(5)   # Snow -> auto-cold temp_c <= 0.5 C without manual override
    bridge.advance_atmosphere_for_test(0.95, 19)
    capture("09_cold_snow_broadcast", gantry_cam, gantry_tgt, 39.6)

    # Optional extra (off by default, not a gating shot): the same gantry view in Day Snow for snow look work.
    if os.environ.get("FM27_R5F_DAY_SNOW") == "1":
        bridge.set_lighting_preset(1)  # Day Clear light
        bridge.set_weather_preset(5)   # Snow
        bridge.advance_atmosphere_for_test(0.95, 19)
        capture("09b_day_snow_broadcast", gantry_cam, gantry_tgt, 39.6)

    # 10. Wide Emirates TV Gantry broadcast in wet Day Rain with 75-min muddy Grass & stained kits
    bridge.set_lighting_preset(1)
    bridge.set_weather_preset(3)
    bridge.set_pitch_surface_type(1)
    bridge.set_pitch_condition_rating(45.0)
    bridge.set_ambient_temperature_for_test(11.0)
    bridge.seed_player_exertion_for_test(0.85, 0.85, 0.72)
    bridge.advance_atmosphere_for_test(0.25, 4)
    capture("10_wet_rain_broadcast_stained", gantry_cam, gantry_tgt, 39.6)

    actor_sub.destroy_actor(cap)

    # ---- Checks that only exist inside UE (particle counts). Pixel checks run outside UE from
    # broadcast_checks/phase4b.py. Warm controls: 01 (14 C), 05 (12 C) and 10 (11 C) are all above the 5 C vapor limit. ----
    breath = {name: int(r["breath_puffs"]) for name, r in results.items()}
    checks.check("breath:cold_night_minus1c_gt0", breath["08_cold_breath_night_minus1c"] >= 9, breath["08_cold_breath_night_minus1c"],
                 ">= 9 active puffs at -1.5 C (66 on run3; fails with FM27_DISABLE_FEATURES=breath: 0)")
    checks.check("breath:cold_snow_gt0", breath["09_cold_snow_broadcast"] >= 9, breath["09_cold_snow_broadcast"],
                 ">= 9 active puffs in the snow shot at 0.5 C (29 on run3; fails with breath)")
    warm = {n: breath[n] for n in ("01_kit_clean_grass", "05_night_sweat_sheen", "10_wet_rain_broadcast_stained")}
    checks.check("breath:warm_controls_zero", all(v == 0 for v in warm.values()), warm, "0 puffs in the 14 C, 12 C and 11 C shots")

    out_report = {
        "subject": subject,
        "az_deg": az_deg,
        "live_accum_sample_before": live_accum_before[:4],
        "live_accum_sample_after": live_accum_after[:4],
        "captures": results,
    }
    checks.finish(out_report, OUT_DIR / "report.json")
    unreal.log("Phase 4B DX12 verification COMPLETE!")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        unreal.log_error("Phase 4B verification FAILED:\n" + traceback.format_exc())
        raise
