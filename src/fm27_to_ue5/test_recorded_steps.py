"""Tests for the recorded time steps of the stand-in and for the ball of old recordings. No game, no Unreal."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fm27_to_ue5 import replay_streamer as rs  # noqa: E402


def clip(times, meta):
    n = len(times)
    x = np.asarray(times, dtype=np.float64) * 10.0  # 10 m/s along x
    return SimpleNamespace(match_times=np.asarray(times), meta=meta, ball_pos=np.stack([x, np.zeros(n), np.zeros(n)], 1), ball_rot=np.tile([0.0, 0.0, 0.0, 1.0], (n, 1)))


class RecordedSteps(unittest.TestCase):
    def test_short_steps_stay_short(self):
        steps = rs.recorded_steps([0.0, 0.05, 0.084, 0.134])
        np.testing.assert_allclose(steps, [0.05, 0.034, 0.05, 0.05], atol=1e-9)

    def test_a_cut_takes_an_ordinary_step(self):
        steps = rs.recorded_steps([0.0, 0.05, 16.05, 16.10])
        np.testing.assert_allclose(steps, [0.05, 0.05, 0.05, 0.05], atol=1e-9)


class LateBall(unittest.TestCase):
    def test_old_recording_is_moved_by_the_measured_delay(self):
        c = clip(np.arange(40) * 0.05, {})
        self.assertTrue(rs.draw_ball_on_time(c))
        self.assertAlmostEqual(c.ball_pos[10, 0], (0.5 + rs.LEGACY_BALL_DELAY_S) * 10.0, places=6)

    def test_new_recording_is_left_alone(self):
        for meta in ({"BallSource": "scene_transform"}, {"BallCentre": True}):
            c = clip(np.arange(40) * 0.05, meta)
            before = c.ball_pos.copy()
            self.assertFalse(rs.draw_ball_on_time(c))
            np.testing.assert_array_equal(c.ball_pos, before)


class BetweenRecordedFrames(unittest.TestCase):
    def setUp(self):
        half = np.sqrt(0.5)
        still, turned = [0.0, 0.0, 0.0, 1.0], [0.0, -half, 0.0, -half]  # a quarter turn around y, with the opposite sign
        c = clip([0.0, 0.05, 9.0, 9.05], {})
        n = 4
        c.ball_rot = np.array([still, turned, still, still])
        c.world_transforms = np.array([[[10.0 * k, 0.0, 0.0, *(turned if k == 1 else still)]] for k in range(n)], dtype=np.float32)
        c.bone_transforms = np.zeros((n, 1, 2, 86, 4), dtype=np.float32)
        c.bone_transforms[:, :, 1] = still
        c.bone_transforms[1, :, 1] = turned
        c.active_bone_counts = np.array([86])
        for k in ("time_slices", "clock_minutes", "clock_seconds", "home_goals", "away_goals"):
            setattr(c, k, np.zeros(n, dtype=np.int32))
        self.frames = rs.BlendedFrames(c)

    def test_half_way_is_half_the_turn(self):
        f = self.frames.at(0.025)
        want = [0.0, np.sin(np.pi / 8), 0.0, np.cos(np.pi / 8)]
        self.assertAlmostEqual(f.world_transforms[1, 0][0], 5.0, places=4)
        np.testing.assert_allclose(f.world_transforms[1, 0][3:7], want, atol=1e-6)
        np.testing.assert_allclose(f.bone_transforms[1, 0, 1, 7], want, atol=1e-6)
        self.assertAlmostEqual(float(f.match_times[1]), 0.025, places=6)

    def test_nothing_is_blended_across_a_cut(self):
        self.assertEqual(self.frames.at(0.09).world_transforms[1, 0][0], 10.0)
        self.assertAlmostEqual(self.frames.at(0.105).world_transforms[1, 0][0], 21.0, places=2)


if __name__ == "__main__":
    unittest.main()
