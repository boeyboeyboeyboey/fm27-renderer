"""Headless UE 5.8 DX12 verification for Broadcast Visual Overhaul Phase 2 (Hybrid 3D Turf).

Captures 1600x900 DX12 HWRT Lumen + VSM + MegaLights renders on Emirates (5114336)
and Anfield (676) across:
  1. Broadcast Day Clear (fresh 0-min pitch vs worn 75-min pitch with live trails + slide scars)
  2. Broadcast Day Rain & Night Heavy Rain (below-blade mirror puddles with standing grass tips)
  3. Broadcast Night Clear & Golden Hour
  4. Low-angle 3.5 m Close-Up on players' boots, ball, chalk line, and puddles (Day Clear,
     Worn 75-min Pitch, and Day Rain) to verify real 3D grass blades + blade-pierced chalk
  5. Broadcast pan shimmer check (3 stepped frames 150 cm apart, measuring high-frequency
     variance / shimmer stability)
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
TAG = os.environ.get("FM27_PHASE2_TAG", "run1")
OUT_DIR = ROOT / "recordings" / "ue5" / "qa_broadcast_phase2" / TAG
WIDTH = int(os.environ.get("FM27_PHASE2_W", "1600"))
HEIGHT = int(os.environ.get("FM27_PHASE2_H", "900"))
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


def _find_puddle_peak(x_min: float, x_max: float, y_min: float, y_max: float) -> tuple[float, float, float]:
    """Evaluate the exact TurfShellMasks fbm noise to locate a real rain puddle for close-up QA."""
    def frac(v: float) -> float:
        return v - math.floor(v)

    def hash2(ix: float, iy: float, kx: float, ky: float, m: float) -> float:
        return frac(math.sin(ix * kx + iy * ky) * m)

    def smooth(t: float) -> float:
        return t * t * (3.0 - 2.0 * t)

    def vnoise(px: float, py: float, kx: float, ky: float, m: float) -> float:
        ix, iy = math.floor(px), math.floor(py)
        fx, fy = smooth(px - ix), smooth(py - iy)
        a = hash2(ix, iy, kx, ky, m)
        b = hash2(ix + 1.0, iy, kx, ky, m)
        c = hash2(ix, iy + 1.0, kx, ky, m)
        d = hash2(ix + 1.0, iy + 1.0, kx, ky, m)
        return (a + (b - a) * fx) + ((c + (d - c) * fx) - (a + (b - a) * fx)) * fy

    best = (0.0, 0.5 * (x_min + x_max), 0.5 * (y_min + y_max))
    for xi in range(int(x_min), int(x_max) + 1, 40):
        for yi in range(int(y_min), int(y_max) + 1, 40):
            x, y = float(xi), float(yi)
            n1 = vnoise(x / 680.0, y / 680.0, 127.1, 311.7, 43758.5453)
            n2 = vnoise((x * 0.8 + y * 0.6) / 210.0, (-x * 0.6 + y * 0.8) / 210.0, 269.5, 183.3, 23421.631)
            n3 = vnoise((x - 41.0) / 52.0, (y + 312.0) / 52.0, 419.2, 371.9, 19532.417)
            fbm = n1 * 0.56 + n2 * 0.30 + n3 * 0.14
            if fbm > best[0]:
                best = (fbm, x, y)
    return (best[1], best[2], best[0])


def find_turf_clump_ism(bridge: unreal.FM27LiveBridgeActor):
    """The 3D grass clump instanced mesh the bridge creates at runtime, or None."""
    try:
        comps = bridge.get_components_by_class(unreal.InstancedStaticMeshComponent)
    except Exception:
        return None
    return next((c for c in comps if c.get_name() == "TurfClump3D_ISM"), None)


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
    shells_actor = next((a for a in all_actors if a.get_actor_label() == "Pitch_TurfShells"), None)
    ball_actor = next((a for a in all_actors if a.get_actor_label() == "MatchBall"), None)
    if bridge is None or cam_actor is None or ppv is None or shells_actor is None:
        raise RuntimeError("Missing FM27LiveBridgeActor, BroadcastCamera, PostProcess_BroadcastTV, or Pitch_TurfShells")

    if not bridge.initialize_live_rig():
        raise RuntimeError("FM27LiveBridgeActor.initialize_live_rig() returned False")
    checks = Checks()
    apply_disabled_features(bridge, checks)
    reseed(bridge)

    # Apply ~24 live frames so players run and stamp live boot trails onto LiveWearTex.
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

    def snap(name: str, loc: unreal.Vector, rot: unreal.Rotator, hfov: float) -> None:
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
        report["shots"][name] = stats
        unreal.log(f"[Phase2] Captured {out_file.name}: {stats}")

    try:
        bridge.set_use_tv_gantry_camera(True)

        # --- Emirates (5114336) ---
        bridge.reset_broadcast_camera()
        free_memory()
        if not bridge.load_custom_stadium_for_test(str(ROOT / "stadiums" / "5114336")):
            raise RuntimeError("Failed loading Emirates 5114336")
        free_memory()  # the old stadium is unreferenced only after the load
        bridge.poll_and_apply_now(0.033)
        b_loc = cam_actor.get_actor_location()
        b_rot = cam_actor.get_actor_rotation()
        b_hfov = float(cine.get_horizontal_field_of_view())
        # R2: the gantry follows the ball, and on the held replay frame the ball is at midfield, which puts the
        # goalmouth wear out of shot. Pin the fresh/worn pair to the run6 gantry pose over the left penalty area.
        wear_cam = (-3600.0, -6200.0, 2250.0)
        b_loc = unreal.Vector(*wear_cam)
        b_rot = look_at_rotator(wear_cam, (-3900.0, -1500.0, 0.0))

        # 1. Fresh pitch. The 24 live frames above stamped boot trails into LiveWearTex, so wipe it and
        # capture straight away with no frame applied in between. (Before R2 this capture was not clean.)
        bridge.reset_match_wear()
        reseed(bridge)
        bridge.set_lighting_preset(1)
        bridge.set_weather_preset(1)
        snap("emirates_day_clear_fresh", b_loc, b_rot, b_hfov)

        # 2. Seed 75 minutes of match wear + slide-tackle scars on the exact same frame
        bridge.seed_match_wear_for_test(75.0)
        snap("emirates_day_clear_worn75", b_loc, b_rot, b_hfov)

        # 3. Golden, Night Clear, Day Rain, Night Heavy Rain (with below-blade puddles)
        bridge.set_lighting_preset(2)
        bridge.set_weather_preset(1)
        snap("emirates_golden_clear", b_loc, b_rot, b_hfov)

        bridge.set_lighting_preset(3)
        bridge.set_weather_preset(1)
        snap("emirates_night_clear", b_loc, b_rot, b_hfov)

        bridge.set_lighting_preset(1)
        bridge.set_weather_preset(3)
        snap("emirates_day_rain", b_loc, b_rot, b_hfov)

        bridge.set_lighting_preset(3)
        bridge.set_weather_preset(4)
        snap("emirates_night_heavy_rain", b_loc, b_rot, b_hfov)

        # 4. Low-angle 3.8 m close-up right around the ball & penalty box chalk line + slide scar
        ball_loc = ball_actor.get_actor_location() if ball_actor is not None else unreal.Vector(-3600.0, -500.0, 11.0)
        cu_target = (float(ball_loc.x), float(ball_loc.y), 38.0)
        cu_pos = (cu_target[0] + 140.0, cu_target[1] - 350.0, 95.0)
        cu_hfov = math.degrees(2.0 * math.atan(sensor_w / (2.0 * 50.0)))
        bridge.focus_turf_clumps_at(unreal.Vector(cu_target[0], cu_target[1], 0.0))

        bridge.set_lighting_preset(1)
        bridge.set_weather_preset(1)
        snap("emirates_closeup_boots_worn75_day", unreal.Vector(*cu_pos), look_at_rotator(cu_pos, cu_target), cu_hfov)

        # Same pose with the 3D clump mesh hidden: the pixel check needs a pair that only differs by clumps.
        clump_ism = find_turf_clump_ism(bridge)
        checks.check("clump-ism-found", clump_ism is not None, value=str(clump_ism), expect="TurfClump3D_ISM present")
        if clump_ism is not None:
            clumps_visible = bool(clump_ism.is_visible())
            clump_instances = int(clump_ism.get_instance_count())
            checks.check("clump-ism-visible", clumps_visible, value=clumps_visible, expect="True (FM27_DISABLE_FEATURES=clumps hides it)")
            checks.check("clump-ism-instances", clump_instances > 0, value=clump_instances, expect="> 0 near the close-up focus")
            clump_ism.set_visibility(False, False)
            snap("emirates_closeup_boots_worn75_day_noclumps", unreal.Vector(*cu_pos), look_at_rotator(cu_pos, cu_target), cu_hfov)
            clump_ism.set_visibility(clumps_visible, False)

        # Low-angle rain puddle close-up aimed squarely at the mirror puddle visible in run6 (-2980, -2520)
        px, py = -2980.0, -2520.0
        unreal.log(f"[Phase2] Puddle close-up target ({px:.1f}, {py:.1f})")
        pud_target = (px, py, 4.0)
        pud_pos = (px + 130.0, py - 310.0, 92.0)
        bridge.focus_turf_clumps_at(unreal.Vector(px, py, 0.0))
        bridge.set_lighting_preset(1)
        bridge.set_weather_preset(4)
        snap("emirates_closeup_puddles_rain_day", unreal.Vector(*pud_pos), look_at_rotator(pud_pos, pud_target), cu_hfov)

        # Low-angle chalk line + curved organic slide scar macro crossing penalty box edge (-3600, -430)
        scar_target = (-3610.0, -430.0, 6.0)
        scar_pos = (-3410.0, -760.0, 76.0)
        bridge.focus_turf_clumps_at(unreal.Vector(scar_target[0], scar_target[1], 0.0))
        bridge.set_lighting_preset(1)
        bridge.set_weather_preset(1)
        snap("emirates_closeup_chalk_slide_scar", unreal.Vector(*scar_pos), look_at_rotator(scar_pos, scar_target), cu_hfov)

        # 5. Broadcast pan shimmer check (3 stepped camera positions 150 cm apart)
        bridge.focus_turf_clumps_at(unreal.Vector(float(ball_loc.x), float(ball_loc.y), 0.0))
        for idx, dx in enumerate((-150.0, 0.0, 150.0)):
            pan_loc = unreal.Vector(b_loc.x + dx, b_loc.y, b_loc.z)
            snap(f"emirates_pan_step_{idx}", pan_loc, b_rot, b_hfov)

        # --- Anfield (676) ---
        bridge.reset_broadcast_camera()
        bridge.reset_match_wear()
        bridge.seed_match_wear_for_test(60.0)
        free_memory()
        if not bridge.load_custom_stadium_for_test(str(ROOT / "stadiums" / "676")):
            raise RuntimeError("Failed loading Anfield 676")
        free_memory()  # the old stadium is unreferenced only after the load
        bridge.poll_and_apply_now(0.033)
        a_loc = cam_actor.get_actor_location()
        a_rot = cam_actor.get_actor_rotation()
        a_hfov = float(cine.get_horizontal_field_of_view())

        bridge.set_lighting_preset(1)
        bridge.set_weather_preset(1)
        snap("anfield_day_clear_worn60", a_loc, a_rot, a_hfov)

        bridge.set_lighting_preset(3)
        bridge.set_weather_preset(1)
        snap("anfield_night_clear", a_loc, a_rot, a_hfov)

        checks.finish(report, str(OUT_DIR / "report.json"))
        unreal.log(f"[Phase2] VERIFY COMPLETE -> {OUT_DIR}")
    except Exception:
        unreal.log_error("[Phase2] Verification failed:\n" + traceback.format_exc())
        raise
    finally:
        cap.destroy_actor()
        unreal.RenderingLibrary.release_render_target2d(rt)


if __name__ == "__main__":
    main()
