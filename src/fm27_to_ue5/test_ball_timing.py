"""Tests for the ball timing shift (advance_ball) and the bottom-of-ball lift in build_frame_slot. No Unreal needed."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

import numpy as np

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from fm27_to_ue5.converter import FM27ClipData  # noqa: E402
from fm27_to_ue5 import replay_streamer as rs  # noqa: E402

SPEED = 5.0  # m/s along x
HZ = 22.5


def make_clip(times: np.ndarray, meta: dict | None = None) -> FM27ClipData:
    """Same dataclass the converter returns; only ball and time fields are filled, the rest are empty stand-ins."""
    f = len(times)
    rot = np.tile(np.array([0.0, 0.0, 0.0, 1.0], dtype=np.float32), (f, 1))
    return FM27ClipData(
        meta=dict(meta or {}),
        active_bone_counts=np.zeros(0, dtype=np.int32),
        parent_indices=np.zeros((0, 0), dtype=np.int32),
        match_times=np.asarray(times, dtype=np.float32),
        time_slices=np.zeros(f, dtype=np.int32),
        clock_minutes=np.zeros(f, dtype=np.int32),
        clock_seconds=np.zeros(f, dtype=np.int32),
        home_goals=np.zeros(f, dtype=np.int32),
        away_goals=np.zeros(f, dtype=np.int32),
        ball_pos=np.zeros((f, 3), dtype=np.float32),
        ball_rot=rot,
        world_transforms=np.zeros((f, 0, 7), dtype=np.float32),
        bone_transforms=np.zeros((f, 0, 2, 0, 4), dtype=np.float32),
    )


def collapse_cuts(match_times: np.ndarray, cut_s: float = 0.25) -> np.ndarray:
    """Same rule as render_footage.clip_timeline: gaps above cut_s take zero time (copied to keep this test standalone)."""
    dt = np.diff(match_times.astype(np.float64))
    dt = np.where((dt > cut_s) | (dt <= 0.0), 0.0, dt)
    return np.concatenate([[0.0], np.cumsum(dt)])


def x_at(t: float) -> float:
    return SPEED * t


class AdvanceBallTests(unittest.TestCase):
    def test_uniform_axis_shifts_linear_motion_and_holds_ends(self) -> None:
        times = np.arange(200) / HZ
        clip = make_clip(times)
        clip.ball_pos[:, 0] = [x_at(t) for t in times]
        frames_before = clip.ball_pos.shape[0]

        rs.advance_ball(clip, 0.25, times)

        self.assertEqual(clip.ball_pos.shape[0], frames_before)
        inside = [i for i in range(len(times)) if times[i] + 0.25 <= times[-1]]
        self.assertTrue(inside)
        for i in inside:
            self.assertAlmostEqual(float(clip.ball_pos[i, 0]), x_at(times[i] + 0.25), delta=1e-4)  # float32 storage
        # Frames whose target lies past the clip end hold the last value.
        held = [i for i in range(len(times)) if times[i] + 0.25 > times[-1]]
        self.assertTrue(held)
        for i in held:
            self.assertAlmostEqual(float(clip.ball_pos[i, 0]), x_at(times[-1]), delta=1e-4)
        self.assertEqual(clip.ball_pos.dtype, np.float32)

    def test_gap_axis_matches_collapsed_time(self) -> None:
        # 2 s of play, a 1 s match_time gap (a cut), then 2 s of play. The renderer's axis drops the gap.
        raw = np.concatenate([np.arange(45) / HZ, 45 / HZ + 1.0 + np.arange(45) / HZ])
        axis = collapse_cuts(raw)
        clip = make_clip(raw)
        clip.ball_pos[:, 0] = [x_at(t) for t in axis]  # ball moves on the renderer's time axis

        rs.advance_ball(clip, 0.25, axis)

        for i in range(len(axis)):
            target = min(axis[i] + 0.25, axis[-1])
            self.assertAlmostEqual(float(clip.ball_pos[i, 0]), x_at(target), delta=1e-4, msg=f"frame {i}")
        self.assertEqual(clip.ball_pos.shape[0], len(raw))

    def test_rotation_is_nlerped_and_normalised(self) -> None:
        times = np.arange(10) / HZ
        clip = make_clip(times)
        # Yaw 0 at frame 0 and 90 deg about y at frame 1. Half a frame ahead gives alpha 0.5, so the nlerp
        # result is the 45 deg yaw normalised: (0, sin 22.5 deg, 0, cos 22.5 deg).
        clip.ball_rot[1] = np.array([0.0, np.sin(np.pi / 4), 0.0, np.cos(np.pi / 4)], dtype=np.float32)
        rs.advance_ball(clip, 0.5 / HZ, times)
        q = clip.ball_rot[0].astype(np.float64)
        self.assertAlmostEqual(float(np.linalg.norm(q)), 1.0, places=5)
        np.testing.assert_allclose(q, [0.0, np.sin(np.pi / 8), 0.0, np.cos(np.pi / 8)], atol=1e-5)

    def test_rejects_mismatched_axis(self) -> None:
        clip = make_clip(np.arange(5) / HZ)
        with self.assertRaises(ValueError):
            rs.advance_ball(clip, 0.25, np.arange(4) / HZ)


class BottomOfBallLiftTests(unittest.TestCase):
    def slot_y(self, meta: dict) -> float:
        times = np.arange(3) / HZ
        clip = make_clip(times, meta)
        clip.ball_pos[0] = [1.0, 2.0, 3.0]
        slot = rs.build_frame_slot(clip, 0, 1)
        return float(slot.ball.pos[1])

    def test_legacy_clip_without_flag_gets_lift(self) -> None:
        self.assertAlmostEqual(self.slot_y({}), 2.11, places=5)

    def test_legacy_clip_with_playback_source_gets_lift(self) -> None:
        self.assertAlmostEqual(self.slot_y({"BallSource": "playback_controller"}), 2.11, places=5)

    def test_ball_centre_clip_gets_no_lift(self) -> None:
        self.assertAlmostEqual(self.slot_y({"BallCentre": True, "BallSource": "scene_transform"}), 2.0, places=5)


if __name__ == "__main__":
    unittest.main()
