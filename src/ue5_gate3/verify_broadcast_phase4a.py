"""Headless UE 5.8 DX12 verification for Broadcast Visual Overhaul Phase 4A.

Verifies C++ in-motion realism & player physicality on real streamed FM27 match frames
(clip_20261128_010945):
  - Exact same-frame A/B close-up of boot ground-contact & 2-bone leg IK (RAW vs IK)
  - Exact same-frame A/B close-up of RealFaces head ball-tracking + inertial torso lean (RAW vs POLISH)
  - 4-frame live sequential stride/turn motion strip (grounded boots, lean, clean RealFaces neck)
  - Emirates TV Gantry broadcast frame + 150-frame quantitative telemetry (sub-ground clipping,
    stance sole error, stance foot slip reduction %, max lean, max head look-at, teleport cut resets)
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
TAG = os.environ.get("FM27_PHASE4A_TAG", "run1")
OUT_DIR = ROOT / "recordings" / "ue5" / "qa_broadcast_phase4a" / TAG
WIDTH = int(os.environ.get("FM27_PHASE4A_W", "1600"))
HEIGHT = int(os.environ.get("FM27_PHASE4A_H", "900"))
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
        r"idx=(\d+)\s+pos=\(([-\d.]+),([-\d.]+),([-\d.]+)\)\s+spd=([-\d.]+)\s+"
        r"rawSole=\(([-\d.]+),([-\d.]+)\)\s+finalSole=\(([-\d.]+),([-\d.]+)\)\s+"
        r"locked=\((\d+),(\d+)\)\s+lean=\(([-\d.]+),([-\d.]+)\)\s+"
        r"look=\(([-\d.]+),([-\d.]+)\)\s+rf=(\d+)",
        line,
    )
    if not m:
        return None
    return {
        "idx": int(m.group(1)),
        "pos": (float(m.group(2)), float(m.group(3)), float(m.group(4))),
        "spd": float(m.group(5)),
        "raw_sole": (float(m.group(6)), float(m.group(7))),
        "final_sole": (float(m.group(8)), float(m.group(9))),
        "locked": (int(m.group(10)), int(m.group(11))),
        "lean": (float(m.group(12)), float(m.group(13))),
        "look": (float(m.group(14)), float(m.group(15))),
        "rf": int(m.group(16)),
    }


def parse_telemetry(summary: str) -> dict[str, float]:
    out: dict[str, float] = {}
    for key, val in re.findall(r"([A-Za-z_]+)=(-?[\d.]+)", summary):
        out[key] = float(val)
    return out


def step_live_frames(bridge, count: int, dt: float = 0.033) -> int:
    applied = 0
    deadline = time.time() + max(15.0, count * 0.15)
    while applied < count and time.time() < deadline:
        if bridge.poll_and_apply_now(dt):
            applied += 1
        else:
            time.sleep(0.008)
    return applied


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

    checks = Checks()
    apply_disabled_features(bridge, checks)
    reseed(bridge)
    dis = disabled_features()

    def polish_on() -> None:
        # set_motion_polish_options_for_test() overwrites all five bridge flags, so a plain (True x5) call would
        # silently undo FM27_DISABLE_FEATURES. Pass the disabled-aware values instead.
        bridge.set_motion_polish_options_for_test(
            "polish" not in dis, "smoothing" not in dis, "footik" not in dis, "lean" not in dis, "headlook" not in dis
        )

    # Wait for initial frames & async RealFaces loads to mount cleanly
    require(step_live_frames(bridge, 10, 0.033) >= 10, "Phase4A: fewer than 10 live frames applied during init; is replay_streamer running?")
    for _ in range(45):
        bridge.poll_and_apply_now(0.033)
        time.sleep(0.04)

    # Load Emirates (5114336) for realistic broadcast context
    free_memory()
    if not bridge.load_custom_stadium_for_test(str(ROOT / "stadiums" / "5114336")):
        raise RuntimeError("Failed loading stadium 5114336")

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

    results: dict[str, dict] = {}

    def capture(name: str, cam_pos: tuple[float, float, float], cam_target: tuple[float, float, float], fov_deg: float, warmup: int = LUMEN_WARMUP_FRAMES) -> dict:
        sync_capture_ppv(cc, ppv)
        cap.set_actor_location_and_rotation(unreal.Vector(*cam_pos), look_at_rotator(cam_pos, cam_target), False, False)
        cc.set_editor_property("fov_angle", fov_deg)
        for _ in range(warmup):
            cc.capture_scene()
        pixels = unreal.RenderingLibrary.read_render_target(world, rt, normalize=False)
        stats = write_png_and_stats(OUT_DIR / f"{name}.png", pixels)
        results[name] = stats
        unreal.log(f"Captured {name}.png -> luma={stats['mean_luma']} clip={stats['clipped_frac']}")
        return stats

    def scan_visible_entities() -> list[dict]:
        out = []
        for idx in range(50):
            s = parse_entity_stats(str(bridge.get_entity_motion_stats(idx)))
            if s is not None:
                out.append(s)
        return out

    # ---- 1. Enable MotionPolish ON and stream 60 frames to settle ----
    polish_on()
    bridge.reset_motion_polish_telemetry_for_test()
    require(step_live_frames(bridge, 60, 0.033) >= 60, "Phase4A: fewer than 60 live frames applied in the settle phase")
    ents = scan_visible_entities()
    if not ents:
        raise RuntimeError("No visible entities after streaming 60 frames")

    # Pick best player for boot ground-contact A/B: prefer locked stance with notable raw sole error
    def boot_score(e: dict) -> float:
        locked_any = 1.0 if (e["locked"][0] or e["locked"][1]) else 0.0
        err_imp = (abs(e["raw_sole"][0]) - abs(e["final_sole"][0])) + (abs(e["raw_sole"][1]) - abs(e["final_sole"][1]))
        subg = (1.0 if min(e["raw_sole"]) < -0.2 else 0.0) * 3.0
        return locked_any * 4.0 + subg + max(0.0, err_imp) + min(e["spd"] / 300.0, 1.5)

    reseed(bridge)  # immediately before the first capture
    boot_ent = max(ents, key=boot_score)
    bx, by, _bz = boot_ent["pos"]
    boot_cam = (bx - 165.0, by - 165.0, 52.0)
    boot_tgt = (bx, by, 30.0)
    s_ik = capture("02_boots_ik", boot_cam, boot_tgt, 30.0)
    s_ik["entity"] = boot_ent

    # Freeze exact same match frame with MotionPolish OFF for pixel-accurate A/B
    bridge.set_motion_polish_options_for_test(False, False, False, False, False)
    bridge.reapply_last_frame_for_test(0.033)
    s_raw = capture("01_boots_raw", boot_cam, boot_tgt, 30.0)
    s_raw["entity_raw_stats"] = str(bridge.get_entity_motion_stats(boot_ent["idx"]))

    def is_los_clear(cam_xy: tuple[float, float], tgt_xy: tuple[float, float], subject_idx: int, all_ents: list[dict], clearance_cm: float = 90.0) -> bool:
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

    def pick_clear_head_cam(e: dict, all_ents: list[dict], ball_loc) -> tuple[tuple[float, float, float] | None, float]:
        hx, hy, _hz = e["pos"]
        to_ball_x = float(ball_loc.x) - hx
        to_ball_y = float(ball_loc.y) - hy
        bdist = max(1.0, math.hypot(to_ball_x, to_ball_y))
        ux, uy = to_ball_x / bdist, to_ball_y / bdist
        for deg in (28.0, -28.0, 48.0, -48.0, 12.0, -12.0):
            ang = math.radians(deg)
            cx = hx + (ux * math.cos(ang) - uy * math.sin(ang)) * 255.0
            cy = hy + (ux * math.sin(ang) + uy * math.cos(ang)) * 255.0
            if is_los_clear((cx, cy), (hx, hy), e["idx"], all_ents, 95.0):
                return (cx, cy, 160.0), deg
        return None, 0.0

    # ---- 2. Re-enable MotionPolish ON, stream 35 more frames for unoccluded RealFaces head-tracking + torso lean A/B ----
    polish_on()
    require(step_live_frames(bridge, 35, 0.033) >= 35, "Phase4A: fewer than 35 live frames applied before the head/lean A/B")
    ents2 = scan_visible_entities()
    ball_loc = bridge.get_latest_ball_location_cm()

    def head_score(e: dict) -> float:
        look_mag = abs(e["look"][0]) + abs(e["look"][1])
        lean_mag = abs(e["lean"][0]) + abs(e["lean"][1])
        moving_bonus = 6.0 if e["spd"] >= 150.0 else 0.0
        cam_ok, _ = pick_clear_head_cam(e, ents2, ball_loc)
        clear_bonus = 40.0 if cam_ok is not None else -100.0
        return clear_bonus + e["rf"] * 30.0 + moving_bonus + look_mag * 2.5 + lean_mag * 2.5 + min(e["spd"] / 200.0, 3.0)

    head_ent = max(ents2, key=head_score)
    hx, hy, _hz = head_ent["pos"]
    head_cam, chosen_ang = pick_clear_head_cam(head_ent, ents2, ball_loc)
    if head_cam is None:
        to_ball_x = float(ball_loc.x) - hx
        to_ball_y = float(ball_loc.y) - hy
        bdist = max(1.0, math.hypot(to_ball_x, to_ball_y))
        head_cam = (hx + to_ball_x / bdist * 255.0, hy + to_ball_y / bdist * 255.0, 160.0)
    head_tgt = (hx, hy, 148.0)
    s_hp = capture("04_head_lean_polish", head_cam, head_tgt, 34.0)
    s_hp["entity"] = head_ent
    s_hp["cam_angle_deg"] = chosen_ang
    s_hp["ball_pos"] = [round(float(ball_loc.x), 1), round(float(ball_loc.y), 1), round(float(ball_loc.z), 1)]

    bridge.set_motion_polish_options_for_test(False, False, False, False, False)
    bridge.reapply_last_frame_for_test(0.033)
    s_hr = capture("03_head_lean_raw", head_cam, head_tgt, 34.0)
    s_hr["entity_raw_stats"] = str(bridge.get_entity_motion_stats(head_ent["idx"]))

    # ---- 3. True consecutive 4-frame sequential motion strip (buffered live slots so DX12 capture stalls never skip frames!) ----
    polish_on()
    bridge.clear_recorded_test_slots()
    buf_count = 0
    buf_deadline = time.time() + 15.0
    while buf_count < 16 and time.time() < buf_deadline:
        if bridge.poll_and_apply_now(0.033):
            buf_count = int(bridge.record_last_slot_for_test())
        else:
            time.sleep(0.005)
    unreal.log(f"Phase4A buffered {buf_count} consecutive live slots for sequential motion strip")
    if buf_count < 16:
        raise RuntimeError(f"Expected 16 buffered slots for motion strip, got {buf_count}")

    # Pre-scan buffered slots 0..15 to pick a fast runner + camera azimuth with 100% clear LOS across all 4 panels
    strip_slots = (6, 9, 12, 15)
    slot_entities: dict[int, list[dict]] = {}
    for slot_i in range(16):
        bridge.apply_recorded_test_slot_for_test(slot_i, 0.033)
        if slot_i in strip_slots:
            slot_entities[slot_i] = scan_visible_entities()

    radius_cm = 540.0
    candidate_azimuths = (-118.0, -62.0, 62.0, 118.0, -90.0, 90.0, -145.0, -35.0)
    best_choice = None
    best_score = -1e9
    for cand in slot_entities[6]:
        cid = cand["idx"]
        # Require runner visible in all 4 capture slots
        per_slot = []
        ok_all = True
        for sl in strip_slots:
            found = next((e for e in slot_entities[sl] if e["idx"] == cid), None)
            if found is None:
                ok_all = False
                break
            per_slot.append((sl, found))
        if not ok_all:
            continue
        avg_spd = sum(f["spd"] for _, f in per_slot) / 4.0
        for az_deg in candidate_azimuths:
            rad = math.radians(az_deg)
            ox, oy = math.cos(rad) * radius_cm, math.sin(rad) * radius_cm
            clear_count = 0
            for sl, f in per_slot:
                rx, ry = f["pos"][0], f["pos"][1]
                if is_los_clear((rx + ox, ry + oy), (rx, ry), cid, slot_entities[sl], 125.0):
                    clear_count += 1
            score = clear_count * 500.0 + avg_spd + cand["rf"] * 150.0
            if score > best_score:
                best_score = score
                best_choice = (cid, ox, oy, az_deg, clear_count)

    if best_choice is None:
        raise RuntimeError("No runner visible across all 4 buffered strip slots")
    runner_idx, strip_ox, strip_oy, strip_az_deg, strip_clear_count = best_choice
    unreal.log(f"Phase4A strip runner idx={runner_idx} az={strip_az_deg}deg clear_panels={strip_clear_count}/4")

    # Replay slots 0..15 deterministically from clean start and capture exact slots 6, 9, 12, 15 (+0, +3, +6, +9)
    capture_slots = {6: 0, 9: 1, 12: 2, 15: 3}
    for slot_i in range(16):
        bridge.apply_recorded_test_slot_for_test(slot_i, 0.033)
        if slot_i in capture_slots:
            step_i = capture_slots[slot_i]
            st = parse_entity_stats(str(bridge.get_entity_motion_stats(runner_idx)))
            if st is None:
                st = scan_visible_entities()[0]
            rx, ry, _rz = st["pos"]
            scam = (rx + strip_ox, ry + strip_oy, 138.0)
            stgt = (rx, ry, 100.0)
            sn = capture(f"0{5 + step_i}_strip_f{step_i}", scam, stgt, 42.0, warmup=10)
            sn["entity"] = st
            sn["buffered_slot"] = slot_i
            sn["strip_az_deg"] = strip_az_deg
            sn["strip_clear_panels"] = strip_clear_count

    # ---- 4. 150-frame live telemetry sweep + Emirates TV Gantry broadcast capture ----
    bridge.reset_motion_polish_telemetry_for_test()
    bridge.reset_broadcast_camera()
    applied_sweep = step_live_frames(bridge, 150, 0.033)
    require(applied_sweep >= 150, f"Phase4A: telemetry sweep applied only {applied_sweep}/150 live frames")
    telemetry_summary = str(bridge.get_motion_polish_telemetry_summary())
    unreal.log(f"Phase4A 150-frame telemetry (applied={applied_sweep}): {telemetry_summary}")

    # R5b: use the bridge's own TV gantry pose (it follows the ball) instead of a fixed pose, so the
    # frame matches what live play shows; previously a fixed 39.6 deg hfov camera aimed at (0, 1200, 280).
    gantry_loc = cam_actor.get_actor_location()
    gantry_fwd = cam_actor.get_actor_rotation().get_forward_vector()
    gantry_cam = (gantry_loc.x, gantry_loc.y, gantry_loc.z)
    gantry_tgt = (gantry_loc.x + gantry_fwd.x * 10000.0, gantry_loc.y + gantry_fwd.y * 10000.0, gantry_loc.z + gantry_fwd.z * 10000.0)
    gantry_hfov = float(cam_actor.get_cine_camera_component().get_horizontal_field_of_view())
    s_bc = capture("09_broadcast_emirates_polish", gantry_cam, gantry_tgt, gantry_hfov)
    s_bc["cam_pos"] = [round(v, 1) for v in gantry_cam]
    s_bc["hfov"] = round(gantry_hfov, 2)
    s_bc["telemetry_summary"] = telemetry_summary
    s_bc["sweep_frames_applied"] = applied_sweep

    # ---- 5. Render-rate pose interpolation: two consecutive live frames, then alpha 0 / 0.5 / 1 on the same entity ----
    require(step_live_frames(bridge, 2, 0.033) >= 2, "Phase4A: fewer than 2 live frames applied for the interpolation check")

    def entity_locations() -> dict[int, tuple[float, float, float]]:
        locs: dict[int, tuple[float, float, float]] = {}
        for idx in range(50):
            v = bridge.get_entity_world_location_cm(idx)
            if v.x != 0.0 or v.y != 0.0 or v.z != 0.0:  # hidden entities report ZeroVector
                locs[idx] = (float(v.x), float(v.y), float(v.z))
        return locs

    bridge.apply_pose_interpolation_for_test(0.0)
    locs_a0 = entity_locations()
    bridge.apply_pose_interpolation_for_test(1.0)
    locs_a1 = entity_locations()
    interp: dict = {"entities_visible": len(locs_a1)}
    # Moving entity: largest 0 -> 1 step that is not a teleport (the interpolation holds teleports, so they show 0)
    steps = {
        i: math.dist(locs_a0[i], locs_a1[i])
        for i in locs_a1
        if i in locs_a0 and 0.0 < math.dist(locs_a0[i], locs_a1[i]) <= 300.0
    }
    if steps:
        mover = max(steps, key=lambda i: steps[i])
        bridge.apply_pose_interpolation_for_test(0.0)
        p0 = entity_locations().get(mover, (0.0, 0.0, 0.0))
        bridge.apply_pose_interpolation_for_test(0.5)
        p5 = entity_locations().get(mover, (0.0, 0.0, 0.0))
        bridge.apply_pose_interpolation_for_test(1.0)
        p1 = entity_locations().get(mover, (0.0, 0.0, 0.0))
        mid = tuple((a + b) * 0.5 for a, b in zip(p0, p1))
        interp.update({
            "entity": mover,
            "loc_alpha0": [round(c, 2) for c in p0],
            "loc_alpha05": [round(c, 2) for c in p5],
            "loc_alpha1": [round(c, 2) for c in p1],
            "step_0_to_1_cm": round(math.dist(p0, p1), 2),
            "mid_error_cm": round(math.dist(p5, mid), 3),
        })
    # Ball: same alpha 0 / 0.5 / 1 sweep on the BallActor (only meaningful when the ball moved between the two frames)
    ball_actor = bridge.get_editor_property("ball_actor")

    def ball_loc() -> tuple[float, float, float]:
        v = ball_actor.get_actor_location()
        return (float(v.x), float(v.y), float(v.z))

    ball_ok, ball_value = True, "ball static"
    if ball_actor is not None:
        bridge.apply_pose_interpolation_for_test(0.0)
        bb0 = ball_loc()
        bridge.apply_pose_interpolation_for_test(1.0)
        bb1 = ball_loc()
        bridge.apply_pose_interpolation_for_test(0.5)
        bb5 = ball_loc()
        bridge.apply_pose_interpolation_for_test(1.0)
        ball_step = math.dist(bb0, bb1)
        interp["ball_step_0_to_1_cm"] = round(ball_step, 2)
        if ball_step > 5.0:
            ball_mid_err = math.dist(bb5, tuple((a + b) * 0.5 for a, b in zip(bb0, bb1)))
            interp["ball_mid_error_cm"] = round(ball_mid_err, 3)
            ball_ok, ball_value = ball_mid_err <= 2.0, round(ball_mid_err, 3)
    checks.check(
        "interp:ball_midpoint", ball_ok, ball_value,
        "alpha 0.5 ball location within 2 cm of the midpoint of the alpha 0 and alpha 1 locations when the ball moved > 5 cm (else skipped)",
    )
    checks.check(
        "interp:step_between_frames",
        bool(steps) and interp.get("step_0_to_1_cm", 0.0) > 5.0,
        interp.get("step_0_to_1_cm"), "alpha 0 and alpha 1 locations of a moving entity differ by > 5 cm",
    )
    checks.check(
        "interp:midpoint",
        bool(steps) and interp.get("mid_error_cm", 1e9) <= 2.0,
        interp.get("mid_error_cm"), "alpha 0.5 location within 2 cm of the midpoint of the alpha 0 and alpha 1 locations",
    )

    actor_sub.destroy_actor(cap)

    # ---- 4b. Old vs new foot-lock A/B on identical recorded frames. Runs after every capture and the interpolation
    # check so the images and those checks are unaffected; it overwrites the bridge pose state and the telemetry
    # counters, so the sweep telemetry was already read into telemetry_summary above. ----
    polish_on()
    bridge.clear_recorded_test_slots()
    ab_count = 0
    ab_deadline = time.time() + 40.0
    while ab_count < 150 and time.time() < ab_deadline:
        if bridge.poll_and_apply_now(0.0606):
            ab_count = int(bridge.record_last_slot_for_test())
        else:
            time.sleep(0.005)
    require(ab_count >= 150, f"Phase4A 4b: recorded only {ab_count}/150 live slots for the foot-lock A/B")

    legacy_attr = _resolve_prop(bridge, "bLegacyFootLockForTest")

    def set_legacy_footlock(flag: bool) -> None:
        bridge.set_editor_property(legacy_attr, flag)
        if bridge.get_editor_property(legacy_attr) is not flag:
            raise RuntimeError(f"Cannot set the bridge legacy foot-lock flag ({legacy_attr})")

    motion_ab: dict[str, dict] = {}
    try:
        for mode_name, legacy in (("r3", False), ("legacy", True)):
            set_legacy_footlock(legacy)
            for slot_i in range(30):  # warm-up: lock state settles and the previous mode's carry-over state is flushed
                require(bridge.apply_recorded_test_slot_for_test(slot_i, 0.0606), f"Phase4A 4b: slot {slot_i} did not apply ({mode_name})")
            bridge.reset_motion_polish_telemetry_for_test()
            for slot_i in range(30, 150):
                require(bridge.apply_recorded_test_slot_for_test(slot_i, 0.0606), f"Phase4A 4b: slot {slot_i} did not apply ({mode_name})")
            summary_ab = str(bridge.get_motion_polish_telemetry_summary())
            t_ab = parse_telemetry(summary_ab)
            unreal.log(f"Phase4A 4b {mode_name} (legacy={legacy}) telemetry: {summary_ab}")
            motion_ab[mode_name] = {
                "legacy_footlock": legacy,
                "knee_onsets": t_ab.get("knee_onsets", float("nan")),
                "max_knee_onset_deg": t_ab.get("max_knee_onset_deg", float("nan")),
                "mean_knee_onset_deg": t_ab.get("mean_knee_onset_deg", float("nan")),
                "release_gap_samples": t_ab.get("release_gap_samples", float("nan")),
                "max_release_gap_cm": t_ab.get("max_release_gap_cm", float("nan")),
                "mean_release_gap_cm": t_ab.get("mean_release_gap_cm", float("nan")),
                "release_step_samples": t_ab.get("release_step_samples", float("nan")),
                "max_release_step_excess_cm": t_ab.get("max_release_step_excess_cm", float("nan")),
                "mean_release_step_excess_cm": t_ab.get("mean_release_step_excess_cm", float("nan")),
                "samples": t_ab.get("samples", float("nan")),
                "locked_pct": t_ab.get("locked_pct", float("nan")),
                "raw_slip_cm": t_ab.get("raw_slip_cm", float("nan")),
                "final_slip_cm": t_ab.get("final_slip_cm", float("nan")),
                "slip_reduction_pct": t_ab.get("slip_reduction_pct", float("nan")),
                "final_sole_err_cm": t_ab.get("final_sole_err_cm", float("nan")),
                "telemetry_summary": summary_ab,
            }
    finally:
        set_legacy_footlock(False)

    # ---- Checks that only exist inside UE (telemetry numbers, runner displacement). Pixel checks run outside UE
    # from broadcast_checks/phase4a.py. Each check names the FM27_DISABLE_FEATURES entry that should make it fail. ----
    tel = parse_telemetry(telemetry_summary)

    def tget(key: str) -> float:
        return tel.get(key, float("nan"))

    checks.check("telemetry:samples", tget("samples") >= 500, tget("samples"), ">= 500 sampled entity-frames in the 150-frame sweep")
    checks.check(
        "telemetry:final_subground<=raw", tget("final_subground") <= tget("raw_subground"),
        [tget("raw_subground"), tget("final_subground")], "final sub-ground count <= raw count",
    )
    checks.check(
        "telemetry:sole_error_bound",
        tget("final_sole_err_cm") <= 1.0 and tget("final_sole_err_cm") <= 0.5 * tget("raw_sole_err_cm"),
        [tget("raw_sole_err_cm"), tget("final_sole_err_cm")],
        "final sole error <= 1.0 cm and <= 0.5 x raw (fails with FM27_DISABLE_FEATURES=footik: final == raw)",
    )
    checks.check("telemetry:locked_pct", 40.0 <= tget("locked_pct") <= 100.0, tget("locked_pct"), "40..100 % of stance samples locked (fails with footik: 0)")
    checks.check(
        "telemetry:slip_reduction", tget("slip_reduction_pct") >= 15.0 and tget("final_slip_cm") < tget("raw_slip_cm"),
        [tget("raw_slip_cm"), tget("final_slip_cm"), tget("slip_reduction_pct")],
        "slip reduction >= 15 % and final slip < raw slip (fails with footik)",
    )
    checks.check("telemetry:max_lean_deg", tget("max_lean_deg") >= 3.0, tget("max_lean_deg"), ">= 3.0 deg (fails with lean)")
    checks.check("telemetry:max_head_look_deg", tget("max_head_look_deg") >= 8.0, tget("max_head_look_deg"), ">= 8.0 deg (fails with headlook)")

    strip_pos = [results[f"0{5 + i}_strip_f{i}"]["entity"]["pos"] for i in range(4)]
    strip_dist = math.hypot(strip_pos[3][0] - strip_pos[0][0], strip_pos[3][1] - strip_pos[0][1])
    # Live frames: 3 data frames (~0.18 s at 16.5 Hz) gave 53-100 cm across R2 runs; 30 cm (~1.7 m/s) still
    # proves the subject moves without failing on a jogging runner.
    checks.check("strip:runner_displacement_cm", strip_dist >= 30.0, round(strip_dist, 1), ">= 30 cm between strip frames f0 and f3 (subject really moves)")

    out_report = {
        "telemetry_summary": telemetry_summary,
        "sweep_frames_applied": applied_sweep,
        "captures": results,
        "motion_metrics": {
            "knee_onsets": tget("knee_onsets"),
            "max_knee_onset_deg": tget("max_knee_onset_deg"),
            "mean_knee_onset_deg": tget("mean_knee_onset_deg"),
            "release_gap_samples": tget("release_gap_samples"),
            "max_release_gap_cm": tget("max_release_gap_cm"),
            "mean_release_gap_cm": tget("mean_release_gap_cm"),
            "release_step_samples": tget("release_step_samples"),
            "max_release_step_excess_cm": tget("max_release_step_excess_cm"),
            "mean_release_step_excess_cm": tget("mean_release_step_excess_cm"),
            "interpolation": interp,
        },
        "motion_ab": motion_ab,
    }
    checks.finish(out_report, OUT_DIR / "report.json")
    unreal.log("Phase 4A DX12 verification COMPLETE!")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        unreal.log_error("Phase 4A verification FAILED:\n" + traceback.format_exc())
        raise
