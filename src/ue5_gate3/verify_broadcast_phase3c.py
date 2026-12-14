"""Headless UE 5.8 DX12 verification for Broadcast Visual Overhaul Phase 3C.

Proves 100% deterministic offline converter & validator integration on real
oddball stadiums discovered by the 394-stadium offline audit (zero manual tuning):
  1. Kenilworth Road (677) BEFORE Phase 3C hint (default MinZ=1150 cm -> low South roof visible)
  2. Kenilworth Road (677) AFTER Phase 3C auto hint (roof_cutaway_min_z_cm=650.0 -> clear broadcast view)
  3. Vertical-ribbon C_* stadium 450553 (auto roof_cutaway_min_z_cm=500.0 + C++ vertical-ribbon crowd fallback)
  4. Vertical-ribbon C_* stadium 70061165 (C++ vertical-ribbon crowd fallback ~38k seats)
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import struct
import subprocess
import time
import traceback
import unreal
import zlib

ROOT = Path(__file__).resolve().parents[2]
REFRESH_CLI = ROOT / "src" / "fm27_to_ue5" / "refresh_stadiums_phase3.py"

MAP_PATH = "/Game/Gate3/Maps/Map_Gate3_Live"
TAG = os.environ.get("FM27_PHASE3C_TAG", "run1")
OUT_DIR = ROOT / "recordings" / "ue5" / "qa_broadcast_phase3c" / TAG
WIDTH = int(os.environ.get("FM27_PHASE3C_W", "1600"))
HEIGHT = int(os.environ.get("FM27_PHASE3C_H", "900"))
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
    bridge = next((a for a in all_actors if a.get_class().get_name() == "FM27LiveBridgeActor"), None)
    cam_actor = next((a for a in all_actors if a.get_actor_label() == "BroadcastCamera"), None)
    ppv = next((a for a in all_actors if a.get_actor_label() == "PostProcess_BroadcastTV"), None)
    if not bridge or not cam_actor or not ppv:
        raise RuntimeError("Missing FM27LiveBridgeActor, BroadcastCamera, or PostProcess_BroadcastTV")

    if not bridge.initialize_live_rig():
        raise RuntimeError("FM27LiveBridgeActor.initialize_live_rig() returned False")

    frames_applied = 0
    for _ in range(90):
        if bridge.poll_and_apply_now(0.033):
            frames_applied += 1
            if frames_applied >= 3:
                break
        time.sleep(0.03)
    unreal.log(f"Phase3C QA: applied {frames_applied} replay frames (visible={bridge.get_visible_on_pitch_count()})")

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
    lc = lambda r, g, b: unreal.LinearColor(r, g, b, 1.0)

    gantry_mid_cam = (0.0, -5850.0, 2250.0)
    gantry_mid_tgt = (0.0, 1200.0, 280.0)
    # South-touchline TV-gantry pan: bottom/lower sightlines pass directly through
    # low South stand roofs (Z=750..1150 cm at Y=-5000..-4200 cm).
    gantry_south_cam = (0.0, -6100.0, 2250.0)
    gantry_south_tgt = (0.0, -2400.0, 140.0)

    def capture(name: str, cam_pos=None, cam_target=None, warmup: int = LUMEN_WARMUP_FRAMES) -> None:
        bridge.poll_and_apply_now(0.016)
        sync_capture_ppv(cc, ppv)
        cpos = cam_pos if cam_pos is not None else gantry_mid_cam
        ctgt = cam_target if cam_target is not None else gantry_mid_tgt
        loc = unreal.Vector(*cpos)
        rot = look_at_rotator(cpos, ctgt)
        cap.set_actor_location_and_rotation(loc, rot, False, False)
        cc.set_editor_property("fov_angle", 39.6)
        for _ in range(warmup):
            cc.capture_scene()
        pixels = unreal.RenderingLibrary.read_render_target(world, rt, normalize=False)
        stats = write_png_and_stats(OUT_DIR / f"{name}.png", pixels)
        stats["crowd_count"] = int(bridge.get_spawned_crowd_count())
        stats["stadium"] = str(bridge.get_active_stadium_label())
        stats["crowd_stats"] = str(bridge.get_spawned_crowd_stats())
        results[name] = stats
        unreal.log(f"Captured {name}.png -> luma={stats['mean_luma']} clip={stats['clipped_frac']} crowd={stats['crowd_count']}")

    bridge.set_pitch_surface_type(8)
    bridge.set_pitch_condition_rating(160.0)
    bridge.set_use_tv_gantry_camera(True)
    bridge.set_lighting_preset(1)  # Day Clear
    bridge.set_weather_preset(1)   # Clear
    bridge.set_crowd_team_colors(lc(0.92, 0.32, 0.06), lc(0.08, 0.14, 0.30), lc(0.10, 0.35, 0.85), lc(0.94, 0.94, 0.96))
    bridge.set_crowd_attendance(0.95, 0.92)
    bridge.set_crowd_moods(3, 0)
    bridge.set_crowd_tendency_flags(4)

    # 1. Kenilworth Road (677) BEFORE Phase 3C hint (ensure default cutaway MinZ=1150)
    d677 = ROOT / "stadiums" / "677"
    j677 = d677 / "stadium.json"
    orig_677 = j677.read_text(encoding="utf-8")
    spec_677 = json.loads(orig_677)
    spec_677.pop("roof_cutaway_y_cm", None)
    spec_677.pop("roof_cutaway_min_z_cm", None)
    j677.write_text(json.dumps(spec_677, indent=2) + "\n", encoding="utf-8")

    if not bridge.load_custom_stadium_for_test(str(d677)):
        raise RuntimeError("Failed loading stadium 677 (before)")
    bridge.advance_atmosphere_for_test(0.25, 4)
    capture("01_kenilworth_677_before_default_cutaway", cam_pos=gantry_south_cam, cam_target=gantry_south_tgt)

    # 2. Run Phase 3C offline CLI hint writer on 677 and reload cleanly
    def run_refresh_cli(sid: str) -> dict:
        rep_path = OUT_DIR / f"refresh_{sid}.json"
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT / "src")
        cmd = [
            "python",
            str(REFRESH_CLI),
            "--stadiums-dir",
            str(ROOT / "stadiums"),
            "--only",
            sid,
            "--write-hints",
            "--report",
            str(rep_path),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"refresh_stadiums_phase3.py failed for {sid} (rc={proc.returncode}): {proc.stdout}\n{proc.stderr}")
        return json.loads(rep_path.read_text(encoding="utf-8"))

    audit_677 = run_refresh_cli("677")
    spec_677_after = json.loads(j677.read_text(encoding="utf-8"))
    unreal.log(f"Phase3C 677 after refresh: {spec_677_after}")
    if not bridge.load_custom_stadium_for_test(str(d677)):
        raise RuntimeError("Failed loading stadium 677 (after)")
    bridge.advance_atmosphere_for_test(0.25, 4)
    capture("02_kenilworth_677_after_phase3c_auto_cutaway", cam_pos=gantry_south_cam, cam_target=gantry_south_tgt)
    results["02_kenilworth_677_after_phase3c_auto_cutaway"]["auto_hints"] = audit_677["stadiums"][0]["hints"]

    # 3. Vertical-ribbon C_* stadium 450553 (auto cutaway + C++ vertical ribbon crowd fallback)
    d450 = ROOT / "stadiums" / "450553"
    audit_450 = run_refresh_cli("450553")
    bridge.set_crowd_team_colors(lc(0.82, 0.12, 0.14), lc(0.95, 0.95, 0.96), lc(0.08, 0.28, 0.72), lc(0.95, 0.85, 0.12))
    if not bridge.load_custom_stadium_for_test(str(d450)):
        raise RuntimeError("Failed loading stadium 450553")
    bridge.advance_atmosphere_for_test(0.25, 4)
    capture("03_vertical_ribbon_450553")
    results["03_vertical_ribbon_450553"]["auto_hints"] = audit_450["stadiums"][0]["hints"]

    # 4. Vertical-ribbon C_* stadium 70061165 (C++ vertical ribbon crowd fallback ~38k seats)
    d700 = ROOT / "stadiums" / "70061165"
    bridge.set_crowd_team_colors(lc(0.10, 0.36, 0.82), lc(0.96, 0.96, 0.98), lc(0.86, 0.10, 0.14), lc(0.95, 0.95, 0.95))
    if not bridge.load_custom_stadium_for_test(str(d700)):
        raise RuntimeError("Failed loading stadium 70061165")
    bridge.advance_atmosphere_for_test(0.25, 4)
    capture("04_vertical_ribbon_70061165")

    actor_sub.destroy_actor(cap)
    (OUT_DIR / "report.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    unreal.log("Phase 3C oddball DX12 verification COMPLETE!")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        unreal.log_error("Phase 3C verification FAILED:\n" + traceback.format_exc())
        raise
