"""Capture a motion clip (PNG sequence) from recorded live FM27 slots, for before/after motion videos.

Runs INSIDE UnrealEditor-Cmd via -ExecutePythonScript. Stdlib + `unreal` only (no numpy/PIL).
Pair with make_motion_video.py (system Python) to encode the PNG sequences into an mp4.

Pipeline:
  1. Load Map_Gate3_Live, set up the same day/Emirates stadium as verify_broadcast_phase4a.py.
  2. Stream live frames, then record FM27_CLIP_DATA_FRAMES consecutive applied slots.
  3. Pick the on-pitch runner with the largest displacement across the recorded window.
  4. For each view ("side", "broadcast") and each recorded slot k, apply the slot, then for
     s in 0..SUBSTEPS-1 call apply_pose_interpolation_for_test(alpha) when the bridge has it
     (alpha = s / SUBSTEPS, or 1.0 for k == 0), and capture frame_%04d.png.
  5. Write meta.json next to the frames.

Env vars:
  FM27_CLIP_TAG            required, output folder name
  FM27_CLIP_DATA_FRAMES    default 48 recorded live slots
  FM27_CLIP_SUBSTEPS       default 4 render sub-frames per recorded slot
  FM27_CLIP_W / FM27_CLIP_H default 1280 x 720
  FM27_CLIP_FIRST_WARMUP   default 14 scene captures before the first frame
  FM27_CLIP_STEP_WARMUP    default 2 scene captures before each later frame
  FM27_CLIP_OUT_ROOT       default E:/Projects/fm27-renderer/recordings/ue5/motion_clips
  FM27_CLIP_SYNC_DIR       optional: before recording, write <dir>/ready and wait for <dir>/go. The launcher then
                           restarts the replay streamer from clip frame 0 and writes go, so before/after runs record
                           the same data window instead of wherever the live stream happened to be.
  FM27_CLIP_RUNNER         optional entity index to film (default: largest on-pitch displacement in the window)
  FM27_CLIP_SKIP_FRAMES    with FM27_CLIP_SYNC_DIR: applied frames to skip after go before recording (default 0).
                           Clip frame 0 is a placeholder slot, so the default window starts with players jumping in.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import struct
import time
import zlib

import unreal

MAP_PATH = "/Game/Gate3/Maps/Map_Gate3_Live"
TAG = os.environ.get("FM27_CLIP_TAG", "")
DATA_FRAMES = int(os.environ.get("FM27_CLIP_DATA_FRAMES", "48"))
SUBSTEPS = int(os.environ.get("FM27_CLIP_SUBSTEPS", "4"))
WIDTH = int(os.environ.get("FM27_CLIP_W", "1280"))
HEIGHT = int(os.environ.get("FM27_CLIP_H", "720"))
FIRST_WARMUP = int(os.environ.get("FM27_CLIP_FIRST_WARMUP", "14"))
STEP_WARMUP = int(os.environ.get("FM27_CLIP_STEP_WARMUP", "2"))
OUT_ROOT = Path(os.environ.get("FM27_CLIP_OUT_ROOT", "E:/Projects/fm27-renderer/recordings/ue5/motion_clips"))
SYNC_DIR = os.environ.get("FM27_CLIP_SYNC_DIR", "")
FORCED_RUNNER = int(os.environ.get("FM27_CLIP_RUNNER", "-1"))
SKIP_FRAMES = int(os.environ.get("FM27_CLIP_SKIP_FRAMES", "0"))
STADIUM_PATH = "E:/Projects/fm27-renderer/stadiums/5114336"
BASE_FPS = 16.5
ENTITY_SCAN = 50
# Pitch bounds in cm (105 m x 68 m, centred on origin), with a margin for players at the touchline.
PITCH_HALF_X = 5500.0
PITCH_HALF_Y = 3700.0
SIDE_DISTANCE_CM = 900.0
SIDE_CAM_Z_CM = 120.0
SIDE_TGT_Z_CM = 100.0
SIDE_FOV_DEG = 40.0
BROADCAST_FOV_DEG = 39.6  # same FOV phase4a uses for its broadcast capture


def write_png(out_path: Path, pixels: list[unreal.Color]) -> None:
    if len(pixels) != WIDTH * HEIGHT:
        raise RuntimeError(f"Expected {WIDTH * HEIGHT} pixels, got {len(pixels)}")
    raw = bytearray()
    for y in range(HEIGHT):
        raw.append(0)
        row_start = y * WIDTH
        for x in range(WIDTH):
            c = pixels[row_start + x]
            raw.extend((int(c.r) & 0xFF, int(c.g) & 0xFF, int(c.b) & 0xFF, 255))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", WIDTH, HEIGHT, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw), 6)
    out_path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b""))


def look_at_rotator(cam_pos: tuple[float, float, float], target: tuple[float, float, float]) -> unreal.Rotator:
    dx, dy, dz = target[0] - cam_pos[0], target[1] - cam_pos[1], target[2] - cam_pos[2]
    yaw = math.degrees(math.atan2(dy, dx))
    pitch = math.degrees(math.atan2(dz, math.hypot(dx, dy)))
    return unreal.Rotator(0.0, pitch, yaw)


def sync_capture_ppv(cc: unreal.SceneCaptureComponent2D, ppv: unreal.PostProcessVolume) -> None:
    cc.set_editor_property("post_process_settings", ppv.get_editor_property("settings"))
    cc.set_editor_property("post_process_blend_weight", 1.0)


def step_live_frames(bridge, count: int, dt: float = 0.033) -> int:
    applied = 0
    deadline = time.time() + max(15.0, count * 0.15)
    while applied < count and time.time() < deadline:
        if bridge.poll_and_apply_now(dt):
            applied += 1
        else:
            time.sleep(0.008)
    return applied


def is_hidden(bridge, idx: int) -> bool:
    return str(bridge.get_entity_motion_stats(idx)).startswith("hidden=1")


def on_pitch(loc: unreal.Vector) -> bool:
    return abs(loc.x) <= PITCH_HALF_X and abs(loc.y) <= PITCH_HALF_Y


def main() -> None:
    if not TAG:
        raise RuntimeError("FM27_CLIP_TAG is required")
    if DATA_FRAMES < 2 or SUBSTEPS < 1:
        raise RuntimeError("FM27_CLIP_DATA_FRAMES must be >= 2 and FM27_CLIP_SUBSTEPS >= 1")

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

    has_interp = hasattr(bridge, "apply_pose_interpolation_for_test")
    rng_fn = getattr(bridge, "reseed_effect_rngs", None)
    if callable(rng_fn):
        rng_fn(1234)

    # Same settle and scene setup as verify_broadcast_phase4a.py (day, Emirates).
    if step_live_frames(bridge, 10, 0.033) < 10:
        raise RuntimeError("Fewer than 10 live frames applied during init; is replay_streamer running?")
    for _ in range(45):
        bridge.poll_and_apply_now(0.033)
        time.sleep(0.04)
    if not bridge.load_custom_stadium_for_test(STADIUM_PATH):
        raise RuntimeError(f"Failed loading stadium {STADIUM_PATH}")

    lc = lambda r, g, b: unreal.LinearColor(r, g, b, 1.0)
    bridge.set_pitch_surface_type(8)
    bridge.set_pitch_condition_rating(185.0)
    bridge.set_use_tv_gantry_camera(True)
    bridge.set_lighting_preset(1)  # Day Clear
    bridge.set_weather_preset(1)   # Clear
    bridge.set_crowd_team_colors(lc(0.78, 0.05, 0.07), lc(0.95, 0.95, 0.96), lc(0.06, 0.25, 0.72), lc(0.96, 0.85, 0.14))
    bridge.set_crowd_attendance(0.95, 0.93)
    bridge.set_crowd_moods(3, 0)
    bridge.set_crowd_tendency_flags(4)
    bridge.advance_atmosphere_for_test(0.5, 4)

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

    # Record consecutive live slots. RecordedTestSlots is an unbounded TArray in FM27LiveBridgeActor.cpp
    # (RecordLastSlotForTest only appends), so no chunking is needed; the count is checked below.
    if SYNC_DIR:
        sync = Path(SYNC_DIR)
        (sync / "ready").write_text("ready", encoding="utf-8")
        wait_until = time.time() + 120.0
        while not (sync / "go").exists():
            if time.time() > wait_until:
                raise RuntimeError(f"No go file in {sync} within 120 s")
            time.sleep(0.01)
        unreal.log("capture_motion_clip: sync go received, recording from the restarted stream")
        skipped = 0
        skip_until = time.time() + SKIP_FRAMES / 16.5 * 2.0 + 30.0
        while skipped < SKIP_FRAMES:
            if time.time() > skip_until:
                raise RuntimeError(f"Skipped only {skipped}/{SKIP_FRAMES} frames before the deadline")
            if bridge.poll_and_apply_now(0.033):
                skipped += 1
            else:
                time.sleep(0.003)
        unreal.log(f"capture_motion_clip: skipped {skipped} frames")
    bridge.clear_recorded_test_slots()
    recorded = 0
    deadline = time.time() + max(30.0, DATA_FRAMES * 0.5)
    while recorded < DATA_FRAMES and time.time() < deadline:
        if bridge.poll_and_apply_now(0.033):
            recorded = int(bridge.record_last_slot_for_test())
        else:
            time.sleep(0.005)
    if recorded < DATA_FRAMES:
        raise RuntimeError(f"Recorded only {recorded}/{DATA_FRAMES} live slots before the deadline")
    unreal.log(f"capture_motion_clip: recorded {recorded} consecutive live slots")

    # Pass 1: replay the window and find the on-pitch runner with the largest displacement.
    if callable(rng_fn):
        rng_fn(1234)
    track: dict[int, list[tuple[float, float, float]]] = {}
    for k in range(recorded):
        bridge.apply_recorded_test_slot_for_test(k, 0.033)
        for idx in range(ENTITY_SCAN):
            if is_hidden(bridge, idx):
                continue
            loc = bridge.get_entity_world_location_cm(idx)
            if not on_pitch(loc):
                continue
            track.setdefault(idx, []).append((float(loc.x), float(loc.y), float(loc.z)))

    best_idx = -1
    best_disp = -1.0
    for idx, pts in track.items():
        if len(pts) < recorded:
            continue  # only entities present in every recorded slot
        disp = math.hypot(pts[-1][0] - pts[0][0], pts[-1][1] - pts[0][1])
        if disp > best_disp:
            best_disp = disp
            best_idx = idx
    if FORCED_RUNNER >= 0:
        if FORCED_RUNNER not in track or len(track[FORCED_RUNNER]) < recorded:
            raise RuntimeError(f"FM27_CLIP_RUNNER={FORCED_RUNNER} is not on the pitch for the whole window")
        pts = track[FORCED_RUNNER]
        best_idx = FORCED_RUNNER
        best_disp = math.hypot(pts[-1][0] - pts[0][0], pts[-1][1] - pts[0][1])
    if best_idx < 0:
        raise RuntimeError("No on-pitch entity visible across the whole recorded window")
    path = track[best_idx]
    unreal.log(f"capture_motion_clip: runner idx={best_idx} displacement={best_disp:.1f} cm")

    mid_x = sum(p[0] for p in path) / len(path)
    mid_y = sum(p[1] for p in path) / len(path)
    dir_x, dir_y = path[-1][0] - path[0][0], path[-1][1] - path[0][1]
    dlen = math.hypot(dir_x, dir_y)
    if dlen < 1e-3:
        dir_x, dir_y, dlen = 1.0, 0.0, 1.0
    dir_x, dir_y = dir_x / dlen, dir_y / dlen
    perp_x, perp_y = -dir_y, dir_x

    side_cam = (mid_x + perp_x * SIDE_DISTANCE_CM, mid_y + perp_y * SIDE_DISTANCE_CM, SIDE_CAM_Z_CM)
    side_tgt = (mid_x, mid_y, SIDE_TGT_Z_CM)
    bc_loc = cam_actor.get_actor_location()
    bc_rot = cam_actor.get_actor_rotation()
    bc_cam = (float(bc_loc.x), float(bc_loc.y), float(bc_loc.z))
    # Fixed broadcast transform, read from the BroadcastCamera actor as phase4a does.
    views = [
        ("side", side_cam, look_at_rotator(side_cam, side_tgt), SIDE_FOV_DEG),
        ("broadcast", bc_cam, bc_rot, BROADCAST_FOV_DEG),
    ]

    fps = BASE_FPS * SUBSTEPS
    out_root = OUT_ROOT / TAG
    meta_views: dict[str, dict] = {}
    for view_name, cam_pos, cam_rot, fov in views:
        out_dir = out_root / view_name
        out_dir.mkdir(parents=True, exist_ok=True)
        if callable(rng_fn):
            rng_fn(1234)  # same effect RNG state at the start of every view
        cap.set_actor_location_and_rotation(unreal.Vector(*cam_pos), cam_rot, False, False)
        cc.set_editor_property("fov_angle", fov)
        sync_capture_ppv(cc, ppv)

        frame_idx = 0
        for k in range(recorded):
            # Warm-up before the first frame, a short one before each later frame.
            bridge.apply_recorded_test_slot_for_test(k, 0.033)
            for s in range(SUBSTEPS):
                if has_interp:
                    alpha = 1.0 if k == 0 else s / SUBSTEPS
                    bridge.apply_pose_interpolation_for_test(alpha)
                warm = FIRST_WARMUP if frame_idx == 0 else STEP_WARMUP
                for _ in range(warm):
                    cc.capture_scene()
                pixels = unreal.RenderingLibrary.read_render_target(world, rt, normalize=False)
                write_png(out_dir / f"frame_{frame_idx:04d}.png", pixels)
                frame_idx += 1
        unreal.log(f"capture_motion_clip: wrote {frame_idx} frames to {out_dir}")

        meta_views[view_name] = {
            "frames": frame_idx,
            "camera_location_cm": [round(v, 2) for v in cam_pos],
            "camera_rotation_deg": [round(cam_rot.roll, 3), round(cam_rot.pitch, 3), round(cam_rot.yaw, 3)],
            "fov_deg": fov,
            "dir": str(out_dir),
        }

        meta = {
            "tag": TAG,
            "view": view_name,
            "data_frames": recorded,
            "substeps": SUBSTEPS,
            "fps": fps,
            "fps_source": "16.5 * substeps (slot timestamps are not exposed to Python)",
            "runner_index": best_idx,
            "runner_displacement_cm": round(best_disp, 2),
            "interpolation_available": has_interp,
            "width": WIDTH,
            "height": HEIGHT,
            "frame_count": frame_idx,
            "camera": meta_views[view_name],
        }
        (out_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

    unreal.log(f"capture_motion_clip: done, output under {out_root}")


main()
