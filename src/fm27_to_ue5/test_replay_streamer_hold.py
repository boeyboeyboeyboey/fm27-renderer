"""Tests for --hold-frame support in replay_streamer."""

from __future__ import annotations

import unittest
from pathlib import Path

import replay_streamer as rs
from fm27_to_ue5.live_bridge_schema import LiveFrameFlags

CLIP_BASE = Path(r"E:\Projects\fm27-renderer\recordings\clip_20261128_010945")
META = CLIP_BASE.with_suffix(".meta.json")
FRAMES = CLIP_BASE.with_suffix(".frames.bin")


class NextFrameIndexTests(unittest.TestCase):
    def test_normal_advance(self):
        self.assertEqual(rs.next_frame_index(0, 10), (1, False))
        self.assertEqual(rs.next_frame_index(8, 10), (9, False))

    def test_wrap_to_zero_reports_wrapped(self):
        self.assertEqual(rs.next_frame_index(9, 10), (0, True))

    def test_hold_pins_index_and_never_wraps(self):
        self.assertEqual(rs.next_frame_index(3, 10, 7), (7, False))
        self.assertEqual(rs.next_frame_index(9, 10, 7), (7, False))
        self.assertEqual(rs.next_frame_index(7, 10, 0), (0, False))

    def test_hold_disabled_by_default_value(self):
        self.assertEqual(rs.next_frame_index(9, 10, -1), (0, True))


@unittest.skipUnless(META.exists() and FRAMES.exists(), "default clip files are missing")
class HoldZeroVelocityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fm27_to_ue5.converter import read_fm27_clip

        cls.clip = read_fm27_clip(META, FRAMES)
        cls.frame_total = int(cls.clip.match_times.shape[0])

    def test_held_frame_clears_velocity_flag_and_zeroes_velocity(self):
        idx = min(496, self.frame_total - 1)
        slot = rs.build_frame_slot(self.clip, idx, 5, zero_velocity=True)
        self.assertFalse(slot.frame_flags & int(LiveFrameFlags.BALL_VEL_VALID))
        self.assertEqual([float(slot.ball.vel[i]) for i in range(3)], [0.0, 0.0, 0.0])
        self.assertEqual(slot.frame_seq, 5)

    def test_default_keeps_velocity_flag_for_moving_frame(self):
        slot = rs.build_frame_slot(self.clip, 1, 1)
        self.assertTrue(slot.frame_flags & int(LiveFrameFlags.BALL_VEL_VALID))


if __name__ == "__main__":
    unittest.main()
