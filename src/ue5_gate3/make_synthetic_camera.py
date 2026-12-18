"""Synthetic FM27 camera file for clip_20261128_010945: the broadcast gantry camera written in the recorder's format.

Purpose: a later Unreal run of `render_footage.py --views broadcast,fm27` over the same range should give near-identical frames,
because the fm27 view replays these poses and the broadcast view computes the same poses from the ball. This tests the
round trip only (gantry -> inverse Unity conversion -> fm27_camera -> UE pose). It says nothing about what FM27 records.

capture_motion_clip.py imports `unreal`, so its gantry math is mirrored here (gantry_camera, SmoothedBall, look_at_rotator).
Ball: the clip's data-frame ball (Unity metres, +0.11 m on y as in replay_streamer.build_frame_slot), mapped to UE cm and
interpolated with the plan alpha. The real MatchBall actor location needs Unreal to read, so that step is unverified.

Sample layout: one sample per plan frame time (60 Hz, the gantry poses exactly), plus one sample at each clip data-frame
arrival that falls between them, so matchTime steps exactly at the clip's data frames (as FM27 does). Arrival-only samples get
the gantry pose interpolated from their 60 Hz neighbours; render frames never land on them.

Usage (system Python with numpy):
  python make_synthetic_camera.py                 # writes recordings/clip_20261128_010945.camera.bin (or _synthetic if it exists)
  python make_synthetic_camera.py --verify-only --camera <path>
Env: FM27_CLIP_BROADCAST_FOV overrides the broadcast horizontal FOV, as in capture_motion_clip.py (default 62 mm on 36 mm).
"""

from __future__ import annotations

import argparse
import bisect
import math
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import fm27_camera as fc  # noqa: E402
import render_footage as rf  # noqa: E402  (build_plan, clip_timeline: the same plan the renderer uses)

GANTRY_SMOOTH_RATE = 2.2  # FM27LiveBridgeActor_Camera.cpp:154, capture_motion_clip.GANTRY_SMOOTH_RATE
BALL_Y_OFFSET_M = 0.11  # replay_streamer.build_frame_slot: slot.ball.pos[1] += 0.11
DEFAULT_BC_FOV_DEG = math.degrees(2.0 * math.atan(36.0 / (2.0 * 62.0)))  # capture_motion_clip fallback lens, 62 mm
SCREEN_W, SCREEN_H = 2560, 1440
TOL = 2e-6  # plan times are rounded to 1e-6 s
CLIP = rf.DEFAULT_CLIP


def clampf(v: float, lo: float, hi: float) -> float:
    return min(max(v, lo), hi)


def gantry_camera(sx: float, sy: float):
    """capture_motion_clip.gantry_camera (FM27LiveBridgeActor_Camera.cpp:158-177), zero user offsets."""
    pos = (clampf(sx * 0.78, -3600.0, 3600.0), -5850.0 + clampf(sy * 0.15, -350.0, 500.0), 2250.0)
    look = (clampf(sx * 0.92, -4600.0, 4600.0), clampf(sy * 0.90 + 350.0, -2900.0, 3300.0), 140.0)
    return pos, look


class SmoothedBall:
    """capture_motion_clip.SmoothedBall (FM27LiveBridgeActor_Camera.cpp:145-156)."""

    def __init__(self) -> None:
        self.p = None

    def step(self, bx: float, by: float, dt: float):
        if self.p is None or math.hypot(bx - self.p[0], by - self.p[1]) > 800.0:
            self.p = (bx, by)
        else:
            a = 1.0 - math.exp(-GANTRY_SMOOTH_RATE * min(max(dt, 0.001), 0.1))
            self.p = (self.p[0] + a * (bx - self.p[0]), self.p[1] + a * (by - self.p[1]))
        return self.p


def look_at_pitch_yaw_roll(cam, target):
    """capture_motion_clip.look_at_rotator, returned as (pitch, yaw, roll) with roll 0."""
    dx, dy, dz = target[0] - cam[0], target[1] - cam[1], target[2] - cam[2]
    yaw = math.degrees(math.atan2(dy, dx))
    pitch = math.degrees(math.atan2(dz, math.hypot(dx, dy)))
    return pitch, yaw, 0.0


def rotator_to_quat(pitch: float, yaw: float, roll: float) -> tuple:
    """UE FRotator::Quaternion() (same formula as test_fm27_camera.ue_rotator_to_quat). Returns (x, y, z, w)."""
    p, y, r = (math.radians(a) / 2.0 for a in (pitch, yaw, roll))
    sp, cp, sy, cy, sr, cr = math.sin(p), math.cos(p), math.sin(y), math.cos(y), math.sin(r), math.cos(r)
    return (cr * sp * sy - sr * cp * cy, -cr * sp * cy - sr * cp * sy, cr * cp * sy - sr * sp * cy, cr * cp * cy + sr * sp * sy)


def hfov_to_vfov_deg(hfov_deg: float) -> float:
    """Vertical FOV of the 36 x 20.25 mm filmback whose horizontal FOV is hfov_deg (inverse of fm27_camera.vfov_to_ue_camera)."""
    focal = fc.SENSOR_W_MM / (2.0 * math.tan(math.radians(hfov_deg) / 2.0))
    return math.degrees(2.0 * math.atan(fc.SENSOR_H_MM / (2.0 * focal)))


def ue_to_unity_pos(p) -> tuple:
    """Exact inverse of fm27_camera.unity_pos_to_ue_cm: UE (x, y, z) cm -> Unity (x, y, z) m."""
    return (p[1] / 100.0, p[2] / 100.0, p[0] / 100.0)


def ue_to_unity_quat(q) -> tuple:
    """Exact inverse of fm27_camera.unity_quat_to_ue: UE (x, y, z, w) -> Unity (x, y, z, w)."""
    return (q[1], q[2], q[0], q[3])


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--clip", type=Path, default=CLIP)
    ap.add_argument("--start", type=float, default=12.5)
    ap.add_argument("--end", type=float, default=14.5)
    ap.add_argument("--fps", type=float, default=60.0)
    ap.add_argument("--warmup", type=float, default=1.0)
    ap.add_argument("--camera", type=Path, default=None, help="with --verify-only: the file to check")
    ap.add_argument("--verify-only", action="store_true")
    args = ap.parse_args()

    from fm27_to_ue5.converter import read_fm27_clip  # noqa: E402
    clip = read_fm27_clip(args.clip.with_suffix(".meta.json"), args.clip.with_suffix(".frames.bin"))
    mt = [float(x) for x in clip.match_times]
    bc_fov = float(os.environ.get("FM27_CLIP_BROADCAST_FOV", "0")) or DEFAULT_BC_FOV_DEG

    if args.verify_only:
        cam_path = args.camera
        if cam_path is None:
            raise SystemExit("--verify-only needs --camera")
        cam = fc.load_camera(cam_path)
        frames = rf.build_plan(clip, args.start, args.end, args.fps, args.warmup)["frames"]
        gantry = gantry_poses(clip, frames, args.fps, bc_fov)
        return verify(cam, mt, gantry)

    plan = rf.build_plan(clip, args.start, args.end, args.fps, args.warmup)
    frames = plan["frames"]
    gantry = gantry_poses(clip, frames, args.fps, bc_fov)  # [(t, pos UE cm, quat UE, rotator, hfov)], one per plan frame

    # Arrival samples: clip data frames whose time falls strictly between the plan's 60 Hz times.
    tp = [float(x) for x in rf.clip_timeline(clip.match_times)]
    grid_t = [g[0] for g in gantry]
    t_lo, t_hi = grid_t[0], grid_t[-1]
    arrivals = [i for i, t in enumerate(tp) if t_lo - TOL < t <= t_hi + TOL and all(abs(t - g) > TOL for g in grid_t)]

    rows = []  # (clip time, pose UE pos, quat UE, hfov, match time)
    for g in gantry:
        t = g[0]
        i = bisect.bisect_right(tp, t + TOL) - 1
        rows.append((t, g[1], g[2], bc_fov, mt[i]))
    for i in arrivals:
        ta = tp[i]
        k = bisect.bisect_right(grid_t, ta) - 1
        f = (ta - grid_t[k]) / (grid_t[k + 1] - grid_t[k])
        pa, pb = gantry[k][1], gantry[k + 1][1]
        pos = fc.lerp3(pa, pb, f)
        quat = fc.slerp(gantry[k][2], gantry[k + 1][2], f)
        rows.append((ta, pos, quat, bc_fov, mt[i]))
    rows.sort(key=lambda r: r[0])

    samples = []
    for n, (t, pos, quat, hfov, m) in enumerate(rows):
        samples.append(fc.CameraSample(
            wall_s=t, unity_time=t, match_time=m, frame=n, source=0,
            pos=ue_to_unity_pos(pos), rot=ue_to_unity_quat(quat), vfov_deg=hfov_to_vfov_deg(hfov),
            near=0.3, far=1000.0, aspect=SCREEN_W / SCREEN_H))

    out = CLIP.parent / (CLIP.name + ".camera.bin")
    if out.exists():
        out = CLIP.parent / (CLIP.name + "_synthetic.camera.bin")
        if out.exists():
            raise SystemExit(f"{out} exists; move it first")
    out.write_bytes(fc.pack_camera_bytes(SCREEN_W, SCREEN_H, samples))
    print(f"wrote {out}: {len(samples)} samples ({len(gantry)} at 60 Hz, {len(arrivals)} at data-frame arrivals), "
          f"clip time {rows[0][0]:.4f}..{rows[-1][0]:.4f} s, broadcast hfov {bc_fov:.4f} deg")
    cam = fc.load_camera(out)
    return verify(cam, mt, gantry)


def gantry_poses(clip, frames, fps: float, bc_fov: float):
    """Gantry pose per plan frame, stepping the ball smoother once per frame as capture_motion_clip does (warm-up included)."""
    ball_ue = [fc.unity_pos_to_ue_cm((float(b[0]), float(b[1]) + BALL_Y_OFFSET_M, float(b[2]))) for b in clip.ball_pos]
    sm = SmoothedBall()
    dt = 1.0 / fps
    out = []
    for fr in frames:
        i = int(fr["slot"]) - 1
        b = fc.lerp3(ball_ue[i], ball_ue[i + 1], float(fr["alpha"]))
        sx, sy = sm.step(b[0], b[1], dt)
        pos, look = gantry_camera(sx, sy)
        pitch, yaw, roll = look_at_pitch_yaw_roll(pos, look)
        out.append((float(fr["t"]), pos, rotator_to_quat(pitch, yaw, roll), (pitch, yaw, roll), bc_fov))
    return out


def verify(cam: fc.CameraFile, mt, gantry) -> int:
    """Poses from fm27_camera at the plan times against the gantry poses. Errors over the frames with j >= 0 are the ones saved."""
    track = fc.CameraTrack(cam.samples, mt, display_delay_s=0.0)
    poses = track.poses([g[0] for g in gantry])
    pos_err = rot_err = rpy_err = hfov_err = 0.0
    cuts = invalid = 0
    for p, g in zip(poses, gantry):
        pos_err = max(pos_err, math.dist(p.location_cm, g[1]))
        rot_err = max(rot_err, fc._quat_angle_deg(p.quat_xyzw, g[2]))
        rpy_err = max(rpy_err, max(abs(a - b) for a, b in zip(p.rotator_deg, g[3])))
        hfov_err = max(hfov_err, abs(p.hfov_deg - g[4]))
        cuts += p.is_cut
        invalid += not p.valid
    ok = pos_err <= 1.0 and rot_err <= 0.05 and hfov_err <= 0.05
    print(f"round trip over {len(poses)} plan frames: max position error {pos_err:.6f} cm, max rotation error "
          f"{rot_err:.6f} deg (rotator {rpy_err:.6f} deg), max hfov error {hfov_err:.6f} deg, cut frames {cuts}, invalid {invalid}")
    print("PASS" if ok else "FAIL: outside 1 cm / 0.05 deg / 0.05 deg")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
