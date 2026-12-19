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
  FM27_CLIP_LIGHT / FM27_CLIP_WEATHER   bridge lighting and weather preset index (default 1 / 1 = Day Clear / Clear)
  FM27_CLIP_STADIUM        stadium folder (default stadiums/5114336, Emirates)

Footage mode (real-speed, any fps; started by render_footage.py, which also feeds the slots):
  FM27_FOOTAGE_PLAN        path to plan.json: output frames as (clip slot, alpha) pairs, see render_footage.py. Output frame
                           j is rendered from the bridge's own pose interpolation between two data frames, so motion is
                           even at any fps. Broadcast = the C++ TV gantry rig re-evaluated at every output frame (the
                           bridge only moves it once per data frame), side = a trackside camera that follows the ball.
  FM27_FEED_PORT           socket of the slot feeder in render_footage.py
  FM27_CLIP_VIEWS          comma list of views (broadcast, side), default both
  FM27_CLIP_BROADCAST_FOV  horizontal FOV override in degrees (default: from the BroadcastCamera lens and filmback)
  FM27_CLIP_SIDE_Y / _Z / _FOV   trackside camera (default y -3900 cm, z 200 cm, 38 deg)
  FM27_CLIP_FAST_PNG       1 (default) writes PNGs with the engine's ImageWriteQueue, 0 uses the slow Python writer
  FM27_CLIP_ANIMATE        1 (default) advances crowd, LED and effect clocks by 1/fps every frame
  FM27_CLIP_PNG_CHECK      1 also writes frame 0 with the Python writer as check_python.png for a pixel comparison
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import socket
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
STADIUM_PATH = os.environ.get("FM27_CLIP_STADIUM", "E:/Projects/fm27-renderer/stadiums/5114336")
LIGHT_PRESET = int(os.environ.get("FM27_CLIP_LIGHT", "1"))
WEATHER_PRESET = int(os.environ.get("FM27_CLIP_WEATHER", "1"))
PLAN_PATH = os.environ.get("FM27_FOOTAGE_PLAN", "")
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
    bridge.set_lighting_preset(LIGHT_PRESET)  # 1 = Day Clear
    bridge.set_weather_preset(WEATHER_PRESET)  # 1 = Clear
    # Crowd colours come from the match's kits (ApplyKitMetadata); do not override them here.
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


# ---------------------------------------------------------------------------------------------------------------------
# Footage mode
# ---------------------------------------------------------------------------------------------------------------------
GANTRY_SMOOTH_RATE = 2.2  # 1/s, FM27LiveBridgeActor_Camera.cpp:154


class FeedClient:
    def __init__(self, port: int) -> None:
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=60)
        self.rfile = self.sock.makefile("rb")

    def feed(self, idx: int) -> None:
        self.sock.sendall(f"{idx}\n".encode())
        if self.rfile.readline().strip() != b"ok":
            raise RuntimeError(f"slot feeder did not confirm slot {idx}")


class SmoothedBall:
    """Follows the ball like FM27LiveBridgeActor_Camera.cpp:145-156 (snap when more than 8 m away, else exp smoothing)."""

    def __init__(self) -> None:
        self.p: tuple[float, float] | None = None

    def step(self, bx: float, by: float, dt: float) -> tuple[float, float]:
        if self.p is None or math.hypot(bx - self.p[0], by - self.p[1]) > 800.0:  # the C++ test is 3D with z = 100 on both
            self.p = (bx, by)
        else:
            a = 1.0 - math.exp(-GANTRY_SMOOTH_RATE * min(max(dt, 0.001), 0.1))
            self.p = (self.p[0] + a * (bx - self.p[0]), self.p[1] + a * (by - self.p[1]))
        return self.p


def clampf(v: float, lo: float, hi: float) -> float:
    return min(max(v, lo), hi)


def gantry_camera(sx: float, sy: float) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """TV gantry position and look point, FM27LiveBridgeActor_Camera.cpp:158-177 with the default (zero) user offsets."""
    pos = (clampf(sx * 0.78, -3600.0, 3600.0), -5850.0 + clampf(sy * 0.15, -350.0, 500.0), 2250.0)
    look = (clampf(sx * 0.92, -4600.0, 4600.0), clampf(sy * 0.90 + 350.0, -2900.0, 3300.0), 140.0)
    return pos, look


def make_png_writer(world, rt):
    """Returns write(path, force_python=False). Engine ImageWriteQueue when available, else the slow Python writer."""
    use_fast = os.environ.get("FM27_CLIP_FAST_PNG", "1") != "0" and hasattr(unreal, "ImageWriteBlueprintLibrary")
    opts = None
    if use_fast:
        try:
            opts = unreal.ImageWriteOptions()
            opts.set_editor_property("format", unreal.DesiredImageFormat.PNG)
            opts.set_editor_property("overwrite_file", True)
            opts.set_editor_property("async_", False)
            opts.set_editor_property("compression_quality", 0)
        except Exception as exc:  # pragma: no cover - depends on the engine build
            unreal.log_warning(f"capture_motion_clip: ImageWriteOptions unavailable ({exc}), using the Python PNG writer")
            use_fast = False

    def write(path: Path, force_python: bool = False) -> None:
        if use_fast and not force_python:
            unreal.ImageWriteBlueprintLibrary.export_to_disk(rt, str(path), opts)
        else:
            write_png(path, unreal.RenderingLibrary.read_render_target(world, rt, normalize=False))

    unreal.log(f"capture_motion_clip: PNG writer = {'ImageWriteQueue' if use_fast else 'python'}")
    return write


def footage_main():
    """Generator: yields while loading slots and once per saved frame so the driver can let the engine tick (see run_footage)."""
    plan = json.loads(Path(PLAN_PATH).read_text(encoding="utf-8"))
    fps = float(plan["fps"])
    dt_out = 1.0 / fps
    first_slot, last_slot = int(plan["first_slot"]), int(plan["last_slot"])
    frames = plan["frames"]
    views_wanted = [v for v in os.environ.get("FM27_CLIP_VIEWS", "broadcast,side").split(",") if v]
    fm27_cams = (plan.get("cameras") or {}).get("fm27")  # per plan frame, written by render_footage.add_fm27_cameras
    if "fm27" in views_wanted and (fm27_cams is None or len(fm27_cams) != len(frames)):
        raise RuntimeError("plan.json has no fm27 cameras for this range; rerun render_footage.py with fm27 in --views")
    animate = os.environ.get("FM27_CLIP_ANIMATE", "1") != "0"
    feed = FeedClient(int(os.environ["FM27_FEED_PORT"])).feed
    side_y = float(os.environ.get("FM27_CLIP_SIDE_Y", "-3900"))
    side_z = float(os.environ.get("FM27_CLIP_SIDE_Z", "200"))
    side_fov = float(os.environ.get("FM27_CLIP_SIDE_FOV", "38"))
    t_start = time.time()
    TICK_EVERY = int(os.environ.get("FM27_CLIP_TICK_EVERY", "1"))
    RECORD_TICK_EVERY = int(os.environ.get("FM27_CLIP_RECORD_TICK_EVERY", "20"))  # 0, or FM27_FOOTAGE_NO_TICK=1: all slots in one engine frame

    level_sub = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    if not level_sub.load_level(MAP_PATH):
        raise RuntimeError(f"Failed to load {MAP_PATH}")
    world = level_sub.get_current_level().get_world()
    all_actors = actor_sub.get_all_level_actors()
    bridge = next((a for a in all_actors if a.get_class().get_name() == "FM27LiveBridgeActor"), None)
    cam_actor = next((a for a in all_actors if a.get_actor_label() == "BroadcastCamera"), None)
    ppv = next((a for a in all_actors if a.get_actor_label() == "PostProcess_BroadcastTV"), None)
    ball_actor = next((a for a in all_actors if a.get_actor_label() == "MatchBall"), None)
    if not bridge or not cam_actor or not ppv:
        raise RuntimeError("Missing FM27LiveBridgeActor, BroadcastCamera, or PostProcess_BroadcastTV")
    if ball_actor is None:
        raise RuntimeError("No actor labelled MatchBall in the level; cannot follow the ball")
    try:
        bridge.set_editor_property("show_hud", False)  # bShowHud: the HUD only draws in a game viewport, never in a capture
    except Exception as exc:
        unreal.log_warning(f"capture_motion_clip: could not switch the HUD off: {exc}")
    if not bridge.initialize_live_rig():
        raise RuntimeError("FM27LiveBridgeActor.initialize_live_rig() returned False")
    rng_fn = getattr(bridge, "reseed_effect_rngs", None)
    if callable(rng_fn):
        rng_fn(1234)

    def poll_fed(idx: int, tries: int = 400) -> None:
        feed(idx)
        for _ in range(tries):
            if bridge.poll_and_apply_now(dt_out):
                return
            time.sleep(0.005)
        raise RuntimeError(f"bridge did not apply fed slot {idx}")

    # Settle on the first slot, as main() does on the live stream.
    for _ in range(10):
        poll_fed(first_slot)
    for _ in range(45):
        poll_fed(first_slot)
        time.sleep(0.04)
    if not bridge.load_custom_stadium_for_test(STADIUM_PATH):
        raise RuntimeError(f"Failed loading stadium {STADIUM_PATH}")
    lc = lambda r, g, b: unreal.LinearColor(r, g, b, 1.0)
    bridge.set_pitch_surface_type(8)
    bridge.set_pitch_condition_rating(185.0)
    bridge.set_use_tv_gantry_camera(True)
    bridge.set_lighting_preset(LIGHT_PRESET)
    bridge.set_weather_preset(WEATHER_PRESET)
    # Crowd colours come from the match's kits (ApplyKitMetadata); do not override them here.
    bridge.set_crowd_attendance(0.95, 0.93)
    bridge.set_crowd_moods(3, 0)
    bridge.set_crowd_tendency_flags(4)
    bridge.advance_atmosphere_for_test(0.5, 4)
    pending = getattr(bridge, "get_pending_real_face_load_count", None)
    if callable(pending):
        deadline = time.time() + 180.0
        while pending() > 0 and time.time() < deadline:
            poll_fed(first_slot)
            time.sleep(0.1)
        unreal.log(f"capture_motion_clip: real face loads pending after wait: {pending()}")

    rt = unreal.RenderingLibrary.create_render_target2d(
        world, WIDTH, HEIGHT, unreal.TextureRenderTargetFormat.RTF_RGBA8_SRGB)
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
    write_frame = make_png_writer(world, rt)

    # The bridge's own Tick would re-run its wall-clock pose interpolation and atmosphere between our frames; this script
    # drives both itself (apply_pose_interpolation_for_test, advance_atmosphere_for_test), so keep the actor out of the
    # engine ticks that run at every yield below (see run_footage).
    bridge.set_actor_tick_enabled(False)

    # Record the slots the plan needs, one by one, in clip order. Every slot queues a skinning update on the GPU; about
    # 480 or more of them in one engine frame ran past Windows' 2 s GPU limit, so let a frame finish every few slots.
    bridge.clear_recorded_test_slots()
    for n, idx in enumerate(range(first_slot, last_slot + 1), 1):
        poll_fed(idx)
        recorded = int(bridge.record_last_slot_for_test())
        if RECORD_TICK_EVERY > 0 and n % RECORD_TICK_EVERY == 0:
            yield
    if recorded != last_slot - first_slot + 1:
        raise RuntimeError(f"Recorded {recorded} slots, expected {last_slot - first_slot + 1}")
    unreal.log(f"capture_motion_clip: recorded slots {first_slot}..{last_slot} ({recorded})")

    # Broadcast lens: horizontal FOV from the BroadcastCamera's focal length and filmback (what the live view uses).
    bc_fov = float(os.environ.get("FM27_CLIP_BROADCAST_FOV", "0"))
    if bc_fov <= 0.0:
        try:
            cine = cam_actor.get_cine_camera_component()
            focal = float(cine.get_editor_property("current_focal_length"))
            sensor_w = float(cine.get_editor_property("filmback").get_editor_property("sensor_width"))
            bc_fov = math.degrees(2.0 * math.atan(sensor_w / (2.0 * focal)))
            unreal.log(f"capture_motion_clip: broadcast lens {focal:.1f} mm on {sensor_w:.2f} mm sensor -> hfov {bc_fov:.2f} deg")
        except Exception as exc:
            bc_fov = math.degrees(2.0 * math.atan(36.0 / (2.0 * 62.0)))  # 62 mm lens, 36 mm filmback (FM27LiveBridgeActor.cpp:558)
            unreal.log_warning(f"capture_motion_clip: lens read failed ({exc}), using hfov {bc_fov:.2f} deg")

    out_root = OUT_ROOT / TAG
    sample_idx = range(ENTITY_SCAN)
    for view in views_wanted:
        out_dir = out_root / view
        out_dir.mkdir(parents=True, exist_ok=True)
        for old in out_dir.glob("frame_*.png"):
            old.unlink()
        if callable(rng_fn):
            rng_fn(1234)
        sm = SmoothedBall()
        applied_k = -1
        log_rows: list[dict] = []
        t_view = time.time()
        saved = 0
        fov = bc_fov if view == "broadcast" else side_fov
        sync_capture_ppv(cc, ppv)
        for fi, fr in enumerate(frames):
            k = int(fr["slot"]) - first_slot
            while applied_k < k:
                applied_k += 1
                bridge.apply_recorded_test_slot_for_test(applied_k, 1.0 / 16.5)
            bridge.apply_pose_interpolation_for_test(float(fr["alpha"]))
            ball = ball_actor.get_actor_location()
            sx, sy = sm.step(float(ball.x), float(ball.y), dt_out)
            frame_fov = fov
            if view == "fm27":
                # Recorded FM27 camera (plan cameras.fm27): location in UE cm, rotator (pitch, yaw, roll), horizontal FOV.
                # Same setters as the gantry branch: SceneCapture2D location/rotation and fov_angle (horizontal degrees).
                cp = fm27_cams[fi]
                cam_pos = tuple(cp["loc"])
                cam_rot = unreal.Rotator(cp["rot"][2], cp["rot"][0], cp["rot"][1])  # Rotator(roll, pitch, yaw)
                frame_fov = cp["hfov"]
            elif view == "broadcast":
                cam_pos, look = gantry_camera(sx, sy)
                cam_rot = look_at_rotator(cam_pos, look)
            else:
                cam_pos, look = (sx, side_y, side_z), (sx, sy * 0.9, 100.0)
                cam_rot = look_at_rotator(cam_pos, look)
            if animate:
                bridge.advance_atmosphere_for_test(dt_out, 1)
            if fr["j"] < 0:
                continue  # run-in: the simulation state advances, nothing is saved
            cap.set_actor_location_and_rotation(unreal.Vector(*cam_pos), cam_rot, False, False)
            cc.set_editor_property("fov_angle", frame_fov)
            warm = FIRST_WARMUP if saved == 0 else STEP_WARMUP
            for _ in range(warm):
                cc.capture_scene()
            write_frame(out_dir / f"frame_{saved:06d}.png")
            if saved == 0 and os.environ.get("FM27_CLIP_PNG_CHECK") == "1":
                write_frame(out_dir.parent / f"check_python_{view}.png", force_python=True)
            ents = {}
            for idx in sample_idx:
                if not is_hidden(bridge, idx):
                    loc = bridge.get_entity_world_location_cm(idx)
                    ents[str(idx)] = [round(float(loc.x), 2), round(float(loc.y), 2), round(float(loc.z), 2)]
            log_rows.append({"j": fr["j"], "t": fr["t"], "slot": fr["slot"], "alpha": fr["alpha"],
                             "ball": [round(float(ball.x), 3), round(float(ball.y), 3), round(float(ball.z), 3)],
                             "cam": [round(v, 2) for v in cam_pos],
                             "cam_rot": [round(cam_rot.roll, 4), round(cam_rot.pitch, 4), round(cam_rot.yaw, 4)],
                             "ents": ents})
            saved += 1
            if saved % 20 == 0:
                unreal.log(f"capture_motion_clip: {view} {saved}/{plan['frame_count']} frames, "
                           f"{(time.time() - t_view) / saved:.2f} s/frame")
            if TICK_EVERY > 0 and saved % TICK_EVERY == 0:
                yield
        wall = time.time() - t_view
        meta = {
            "tag": TAG, "view": view, "mode": "footage", "fps": fps, "fps_source": "footage plan (time-based sampling)",
            "frame_count": saved, "width": WIDTH, "height": HEIGHT, "start_s": plan["start_s"], "end_s": plan["end_s"],
            "slots": [first_slot, last_slot], "hfov_deg": fov if view != "fm27" else "per frame, plan cameras.fm27",
            "lighting_preset": LIGHT_PRESET, "weather_preset": WEATHER_PRESET,
            "stadium": STADIUM_PATH, "seconds_per_frame": round(wall / max(saved, 1), 3), "view_wall_s": round(wall, 1),
            "frames_log": log_rows,
        }
        (out_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        unreal.log(f"capture_motion_clip: {view}: {saved} frames in {wall:.0f} s ({wall / max(saved, 1):.2f} s/frame)")
    unreal.log(f"capture_motion_clip: footage done in {time.time() - t_start:.0f} s, output under {out_root}")


def run_footage() -> None:
    """Footage mode needs real engine frames between captures. scene captures allocate render-thread and RHI resources
    (about 13 MB per saved frame at 1920x1080) that are only released at the engine's frame end, and a script that
    renders all frames inside one blocking Python call never lets a frame end happen (UE private commit passed 28 GB
    after about 350 frames). So footage_main is a generator and a Slate post-tick callback advances it one frame per
    engine tick. This needs the script started by `-ExecCmds="py <file>"`: with -ExecutePythonScript the engine quits
    right after the script returns, and the script must call quit_editor itself. FM27_FOOTAGE_NO_TICK=1 runs the generator to the end in one call (old behaviour)."""
    gen = footage_main()
    if os.environ.get("FM27_FOOTAGE_NO_TICK") == "1":
        try:
            for _ in gen:
                pass
        except BaseException:
            import traceback
            unreal.log_error("capture_motion_clip: footage failed\n" + traceback.format_exc())
        unreal.SystemLibrary.quit_editor()
        return
    state = {"handle": None, "done": False, "busy": False}

    def finish() -> None:
        state["done"] = True
        unreal.unregister_slate_post_tick_callback(state["handle"])
        unreal.SystemLibrary.quit_editor()

    def tick(_dt: float) -> None:
        if state["done"] or state["busy"]:
            return  # nested ticks run inside blocking engine calls (level load, texture waits) while the generator is active
        state["busy"] = True
        try:
            next(gen)
        except StopIteration:
            finish()
        except BaseException:
            import traceback
            unreal.log_error("capture_motion_clip: footage failed\n" + traceback.format_exc())
            finish()
        finally:
            state["busy"] = False

    state["handle"] = unreal.register_slate_post_tick_callback(tick)


run_footage() if PLAN_PATH else main()
