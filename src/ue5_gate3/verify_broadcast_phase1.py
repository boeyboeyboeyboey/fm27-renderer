"""Headless UE 5.8 DX12 verification for Broadcast Visual Overhaul Phase 1.

Verifies:
1. Map_Gate3_Live has exactly 1 SkyLight, 1 SkyAtmosphere, 1 ExponentialHeightFog,
   and 1 VolumetricCloud (0 duplicate AInfo actors).
2. Live replay streaming with MetaHuman bodies + kits + RealFaces into Emirates
   (5114336) and Anfield (676) under HWRT Lumen GI + Reflections + VSM + MegaLights.
3. TV Gantry broadcast camera framing (52 mm telephoto, shadow-preserving near-roof
   hide) across Day Clear, Golden Hour, Night Floodlights, Day Overcast, Day Rain,
   and Night Heavy Rain, plus a 1-frame UE 5.8 Hardware Path Tracer ground-truth
   reference on Emirates and Anfield Day Clear.

Run with replay_streamer.py active in another process, using DX12 (never -dx11):
  UnrealEditor-Cmd.exe FM27Gate2.uproject -dx12 -ExecutePythonScript=verify_broadcast_phase1.py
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
TAG = os.environ.get("FM27_PHASE1_TAG", "run1")
OUT_DIR = ROOT / "recordings" / "ue5" / "qa_broadcast_phase1" / TAG
WIDTH = int(os.environ.get("FM27_PHASE1_W", "1600"))
HEIGHT = int(os.environ.get("FM27_PHASE1_H", "900"))
LUMEN_WARMUP_FRAMES = int(os.environ.get("FM27_LUMEN_WARMUP", "16"))
PT_SAMPLES = int(os.environ.get("FM27_PT_SAMPLES", "64"))
SKIP_PATHTRACER = os.environ.get("FM27_SKIP_PT", "0") == "1"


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


def count_mounted_real_faces(actor_sub: unreal.EditorActorSubsystem) -> int:
    """Count RealFaceHead skeletal components that have a head mesh assigned (mounted RealFaces).

    The bridge has no public getter for this, so read the per-entity components. Returns -1 when the
    component API is unusable so the check reads as a failure, not a quiet zero.
    """
    mounted = 0
    seen = 0
    # The bridge spawns its entity actors RF_Transient; get_all_level_actors() returned none of them (seen=0 in
    # r2base3), so iterate the editor world through GameplayStatics instead.
    world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
    for actor in unreal.GameplayStatics.get_all_actors_of_class(world, unreal.Actor):
        try:
            comps = actor.get_components_by_class(unreal.SkeletalMeshComponent)
        except Exception:
            continue
        for comp in comps:
            if comp.get_name() != "RealFaceHead":
                continue
            seen += 1
            asset = None
            try:
                asset = comp.get_skinned_asset()
            except Exception:
                try:
                    asset = comp.get_editor_property("skeletal_mesh_asset")
                except Exception:
                    asset = None
            if asset is not None:
                mounted += 1
    return mounted if seen > 0 else -1


def sync_capture_ppv(cc: unreal.SceneCaptureComponent2D, ppv: unreal.PostProcessVolume) -> None:
    s = ppv.get_editor_property("settings")
    cc.set_editor_property("post_process_settings", s)
    cc.set_editor_property("post_process_blend_weight", 1.0)


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    level_sub = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    if not level_sub.load_level(MAP_PATH):
        raise RuntimeError(f"Failed to load {MAP_PATH}")
    world = level_sub.get_current_level().get_world()

    all_actors = actor_sub.get_all_level_actors()
    actor_counts = {
        "SkyLight": sum(1 for a in all_actors if isinstance(a, unreal.SkyLight)),
        "SkyAtmosphere": sum(1 for a in all_actors if isinstance(a, unreal.SkyAtmosphere)),
        "ExponentialHeightFog": sum(1 for a in all_actors if isinstance(a, unreal.ExponentialHeightFog)),
        "VolumetricCloud": sum(
            1 for a in all_actors if hasattr(unreal, "VolumetricCloud") and isinstance(a, unreal.VolumetricCloud)
        ),
    }
    unreal.log(f"[Phase1] Map actor counts: {actor_counts}")
    for key, count in actor_counts.items():
        if count != 1:
            raise RuntimeError(f"Expected exactly 1 {key} in Map_Gate3_Live, found {count}")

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

    # Wait for streamed frames from replay_streamer.py so 22 players + ball are populated.
    frames_applied = 0
    deadline = time.time() + 25.0
    while time.time() < deadline and frames_applied < 12:
        if bridge.poll_and_apply_now(0.033):
            frames_applied += 1
        time.sleep(0.03)
    unreal.log(f"[Phase1] Streamed frames applied: {frames_applied}")
    require(frames_applied >= 12, f"Only {frames_applied}/12 streamed frames applied; is replay_streamer.py running?")

    # Wait for async RealFaces loads to finish cleanly.
    rf_deadline = time.time() + 30.0
    while time.time() < rf_deadline:
        pending = int(bridge.get_pending_real_face_load_count())
        if pending <= 0:
            break
        bridge.poll_and_apply_now(0.033)
        time.sleep(0.05)
    unreal.log(f"[Phase1] Pending RealFaces loads after wait: {bridge.get_pending_real_face_load_count()}")
    realfaces_mounted = count_mounted_real_faces(actor_sub)
    checks.check("realfaces-mounted", realfaces_mounted > 0, value=realfaces_mounted, expect="> 0 RealFaceHead meshes mounted")

    cine = cam_actor.get_cine_camera_component()
    filmback = cine.get_editor_property("filmback")
    sensor_w = float(filmback.get_editor_property("sensor_width"))

    # Ensure ray-traced SceneCapture2D + Lumen + MegaLights + PathTracing CVars are active.
    for cmd in (
        "r.RayTracing.SceneCaptures 1",
        "r.Lumen.HardwareRayTracing 1",
        "r.Lumen.HardwareRayTracing.LightingMode 1",
        "r.Lumen.Reflections.HardwareRayTracing 1",
        "r.Lumen.Reflections.HardwareRayTracing.HitLighting 1",
        "r.Shadow.Virtual.Enable 1",
        "r.MegaLights.Allowed 1",
        "r.MegaLights.HardwareRayTracing 1",
        f"r.PathTracing.SamplesPerPixel {PT_SAMPLES}",
        "r.PathTracing.MaxBounces 4",
        "r.PathTracing.EnableReferenceAtmosphere 1",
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

    cap_pt = actor_sub.spawn_actor_from_class(unreal.SceneCapture2D, unreal.Vector(0, 0, 500), unreal.Rotator(0, 0, 0))
    cc_pt = cap_pt.capture_component2d
    cc_pt.set_editor_property("texture_target", rt)
    cc_pt.set_editor_property("capture_source", unreal.SceneCaptureSource.SCS_FINAL_TONE_CURVE_HDR)
    cc_pt.set_editor_property("capture_every_frame", False)
    cc_pt.set_editor_property("capture_on_movement", False)
    cc_pt.set_editor_property("always_persist_rendering_state", True)
    cc_pt.set_editor_property("use_ray_tracing_if_enabled", True)
    pt_flag = unreal.EngineShowFlagsSetting()
    pt_flag.set_editor_property("show_flag_name", "PathTracing")
    pt_flag.set_editor_property("enabled", True)
    cc_pt.set_editor_property("show_flag_settings", [pt_flag])

    report: dict[str, object] = {
        "tag": TAG,
        "resolution": [WIDTH, HEIGHT],
        "actor_counts": actor_counts,
        "frames_applied": frames_applied,
        "realfaces_mounted": realfaces_mounted,
        "skip_pathtracer": SKIP_PATHTRACER,
        "shots": {},
    }

    def snap_lumen(name: str, loc: unreal.Vector, rot: unreal.Rotator, hfov: float) -> None:
        sync_capture_ppv(cc, ppv)
        cap.set_actor_location_and_rotation(loc, rot, False, False)
        cc.set_editor_property("fov_angle", hfov)
        for _ in range(LUMEN_WARMUP_FRAMES):
            cc.capture_scene()
        pixels = unreal.RenderingLibrary.read_render_target(world, rt, normalize=False)
        out_file = OUT_DIR / f"{name}.png"
        stats = write_png_and_stats(out_file, pixels)
        stats["cam_pos"] = [round(loc.x, 1), round(loc.y, 1), round(loc.z, 1)]
        stats["cam_rot"] = [round(rot.pitch, 2), round(rot.yaw, 2), round(rot.roll, 2)]
        stats["hfov"] = round(hfov, 2)
        report["shots"][name] = stats
        unreal.log(f"[Phase1] Captured {out_file.name}: {stats}")

    def snap_pathtracer(name: str, loc: unreal.Vector, rot: unreal.Rotator, hfov: float) -> None:
        if SKIP_PATHTRACER:
            return
        sync_capture_ppv(cc_pt, ppv)
        # Warm up PathTracingMainRG RTPSO + FPathTracingMaterialCHS shaders on an offset capture,
        # then bounce through cc once so UE rebuilds CachedRayTracingMeshCommands with compiled
        # materials instead of sticking on WorldGridMaterial across all 64 samples.
        cap_pt.set_actor_location_and_rotation(loc + unreal.Vector(0.0, 0.0, 5.0), rot, False, False)
        cc_pt.set_editor_property("fov_angle", hfov)
        for _ in range(3):
            cc_pt.capture_scene()
        sync_capture_ppv(cc, ppv)
        cap.set_actor_location_and_rotation(loc, rot, False, False)
        cc.set_editor_property("fov_angle", hfov)
        cc.capture_scene()
        cap_pt.set_actor_location_and_rotation(loc, rot, False, False)
        for _ in range(PT_SAMPLES):
            cc_pt.capture_scene()
        pixels = unreal.RenderingLibrary.read_render_target(world, rt, normalize=False)
        out_file = OUT_DIR / f"{name}.png"
        stats = write_png_and_stats(out_file, pixels)
        stats["pt_samples"] = PT_SAMPLES
        report["shots"][name] = stats
        unreal.log(f"[Phase1] Captured PathTracer {out_file.name}: {stats}")

    plan = [
        (
            "5114336",
            "emirates",
            [
                ("day_clear", 1, 1, True),
                ("golden_clear", 2, 1, False),
                ("night_clear", 3, 1, False),
                ("day_rain", 1, 3, False),
                ("night_heavy_rain", 3, 4, False),
            ],
        ),
        (
            "676",
            "anfield",
            [
                ("day_clear", 1, 1, True),
                ("day_overcast", 1, 2, False),
                ("night_clear", 3, 1, False),
            ],
        ),
    ]

    try:
        bridge.set_use_tv_gantry_camera(True)
        for team_id, label, modes in plan:
            stadium_dir = ROOT / "stadiums" / team_id
            if not (stadium_dir / "stadium.glb").exists():
                raise RuntimeError(f"Missing stadium {stadium_dir}")
            bridge.reset_broadcast_camera()
            free_memory()
            if not bridge.load_custom_stadium_for_test(str(stadium_dir)):
                raise RuntimeError(f"Failed loading stadium {stadium_dir}")
            free_memory()  # the old stadium is unreferenced only after the load
            # Poll once per stadium so all lighting/weather presets share one exact pixel-aligned pose.
            bridge.poll_and_apply_now(0.033)
            unreal.log(f"[Phase1] Loaded stadium {label} ({team_id})")

            reseed(bridge)
            for mode_name, lighting, weather, do_pt in modes:
                bridge.set_lighting_preset(lighting)
                bridge.set_weather_preset(weather)
                # The ad boards take their brightness from the exposure of the last update, so update once more. Without
                # it they keep the previous preset's and come out black by day.
                bridge.advance_atmosphere_for_test(0.0, 1)
                loc = cam_actor.get_actor_location()
                rot = cam_actor.get_actor_rotation()
                hfov = float(cine.get_horizontal_field_of_view())

                snap_lumen(f"{label}_{mode_name}_broadcast", loc, rot, hfov)
                if do_pt:
                    snap_pathtracer(f"{label}_{mode_name}_pathtraced", loc, rot, hfov)

            # One low stands + pitch angle on Day Clear to verify stand bounce lighting & shadows.
            bridge.set_lighting_preset(1)
            bridge.set_weather_preset(1)
            bridge.advance_atmosphere_for_test(0.0, 1)
            stands_pos = (0.0, -2400.0, 1100.0)
            stands_target = (0.0, 4800.0, 1200.0)
            stands_hfov = math.degrees(2.0 * math.atan(sensor_w / (2.0 * 35.0)))
            snap_lumen(f"{label}_day_clear_stands", unreal.Vector(*stands_pos), look_at_rotator(stands_pos, stands_target), stands_hfov)

        checks.finish(report, str(OUT_DIR / "report.json"))
        unreal.log(f"[Phase1] VERIFY COMPLETE -> {OUT_DIR}")
    except Exception:
        unreal.log_error("[Phase1] Verification failed:\n" + traceback.format_exc())
        raise
    finally:
        cap.destroy_actor()
        cap_pt.destroy_actor()
        unreal.RenderingLibrary.release_render_target2d(rt)


if __name__ == "__main__":
    main()
