"""Tests for fm27_camera. Run: python -m unittest src/ue5_gate3/test_fm27_camera.py -v   (or python src/ue5_gate3/test_fm27_camera.py)

Everything here is synthetic: no real camera.bin exists yet. What these tests cannot prove is listed in the fm27_camera report:
the camera cut thresholds, the real arrival jitter, and display_delay_s all need a real recording.
"""

import math
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fm27_camera as fc  # noqa: E402

S45 = math.sin(math.radians(45.0))
C45 = math.cos(math.radians(45.0))


def rot_vec(q, v):
    """Rotate v by unit quaternion q (x, y, z, w) with the standard q v q^-1 formula (both engines use it)."""
    x, y, z, w = q
    t = (2 * (y * v[2] - z * v[1]), 2 * (z * v[0] - x * v[2]), 2 * (x * v[1] - y * v[0]))
    return (v[0] + w * t[0] + (y * t[2] - z * t[1]),
            v[1] + w * t[1] + (z * t[0] - x * t[2]),
            v[2] + w * t[2] + (x * t[1] - y * t[0]))


def qmul(a, b):
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (aw * bx + ax * bw + ay * bz - az * by, aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw, aw * bw - ax * bx - ay * by - az * bz)


def ue_rotator_to_quat(pitch, yaw, roll):
    """UE FRotator::Quaternion(), written out independently to check ue_quat_to_rotator."""
    p, y, r = (math.radians(a) / 2 for a in (pitch, yaw, roll))
    sp, cp, sy, cy, sr, cr = math.sin(p), math.cos(p), math.sin(y), math.cos(y), math.sin(r), math.cos(r)
    return (cr * sp * sy - sr * cp * cy, -cr * sp * cy - sr * cp * sy, cr * cp * sy - sr * sp * cy, cr * cp * cy + sr * sp * sy)


def sample(u, m, pos=(0.0, 0.0, 0.0), rot=(0.0, 0.0, 0.0, 1.0), vfov=30.0, frame=0, source=0):
    return fc.CameraSample(u - 50.0, u, m, frame, source, pos, rot, vfov, 0.3, 1000.0, 16 / 9)


def synth(pieces, hz=60.0, u0=50.0, data_hz=22.5):
    """Camera samples at hz. Each piece (duration s, match time at start, shot index): matchTime steps at data_hz, camera x = unity
    time (so UE Y = 100 * unity time), y = 50 * shot (a 50 m jump when the shot changes). Returns (samples, clip match times)."""
    samples, clip = [], []
    u = u0
    frame = 0
    for dur, m0, shot in pieces:
        n = int(round(dur * hz))
        for i in range(n):
            local = i / hz
            m = m0 + math.floor(local * data_hz + 1e-9) / data_hz
            samples.append(sample(u + local, m, pos=(u + local, 50.0 * shot, 0.0), frame=frame))
            frame += 1
        u += n / hz
        clip.extend(m0 + k / data_hz for k in range(int(dur * data_hz)))
    return samples, clip


class ParseTests(unittest.TestCase):
    def test_layout_sizes(self):
        self.assertEqual(fc.HEADER_BYTES, 24)
        self.assertEqual(fc.RECORD_BYTES, 72)

    def test_round_trip(self):
        src = [sample(10.0 + i / 60, 100.0 + i / 30, pos=(1.5, 2.5, -3.5), rot=(0.1, 0.2, 0.3, 0.9), vfov=33.0, frame=i, source=i % 2)
               for i in range(5)]
        src[2] = sample(10.05, float("nan"))
        data = fc.pack_camera_bytes(1920, 1080, src)
        self.assertEqual(len(data), 24 + 5 * 72)
        cf = fc.parse_camera_bytes(data)
        self.assertEqual((cf.width, cf.height, len(cf.samples)), (1920, 1080, 5))
        for a, b in zip(src, cf.samples):
            self.assertAlmostEqual(a.unity_time, b.unity_time, places=9)
            self.assertEqual(a.frame, b.frame)
            self.assertEqual(a.source, b.source)
            self.assertAlmostEqual(a.vfov_deg, b.vfov_deg, places=4)
            if math.isnan(a.match_time):
                self.assertTrue(math.isnan(b.match_time))
            else:
                self.assertAlmostEqual(a.match_time, b.match_time, places=3)
        self.assertEqual(cf.samples[0].pos, (1.5, 2.5, -3.5))

    def test_bad_inputs(self):
        good = fc.pack_camera_bytes(1280, 720, [sample(1.0, 2.0)])
        with self.assertRaises(ValueError):
            fc.parse_camera_bytes(b"XXXXXXXX" + good[8:])
        with self.assertRaises(ValueError):
            fc.parse_camera_bytes(good[:10])
        bad_rec = bytearray(good)
        bad_rec[20:24] = (64).to_bytes(4, "little")
        with self.assertRaises(ValueError):
            fc.parse_camera_bytes(bytes(bad_rec))

    def test_torn_last_record_dropped(self):
        data = fc.pack_camera_bytes(1280, 720, [sample(1.0, 2.0), sample(1.1, 2.1)])
        self.assertEqual(len(fc.parse_camera_bytes(data[:-10]).samples), 1)


class ConversionTests(unittest.TestCase):
    def assertTupleAlmost(self, a, b, places=6):
        self.assertEqual(len(a), len(b))
        for x, y in zip(a, b):
            self.assertAlmostEqual(x, y, places=places)

    def test_position(self):  # FM27Retargeter.cpp:133-139: (z, x, y) * 100
        self.assertTupleAlmost(fc.unity_pos_to_ue_cm((1.0, 2.0, 3.0)), (300.0, 100.0, 200.0))
        self.assertTupleAlmost(fc.unity_pos_to_ue_cm((0.0, 0.0, 0.0)), (0.0, 0.0, 0.0))
        self.assertTupleAlmost(fc.unity_pos_to_ue_cm((-10.5, 20.0, -52.5)), (-5250.0, -1050.0, 2000.0))

    def test_identity(self):
        q = fc.unity_quat_to_ue((0, 0, 0, 1))
        self.assertTupleAlmost(q, (0, 0, 0, 1))
        self.assertTupleAlmost(fc.ue_quat_to_rotator(q), (0, 0, 0))

    def test_yaw_90(self):  # Unity yaw 90 about +Y -> UE yaw +90 about Z (Unity +Z forward turns to +X, UE +X turns to +Y)
        q = fc.unity_quat_to_ue((0, S45, 0, C45))
        self.assertTupleAlmost(q, (0, 0, S45, C45))
        self.assertTupleAlmost(fc.ue_quat_to_rotator(q), (0, 90, 0), places=5)

    def test_pitch_down_30(self):  # Unity +30 about X looks down; UE pitch is negative when looking down
        s, c = math.sin(math.radians(15)), math.cos(math.radians(15))
        q = fc.unity_quat_to_ue((s, 0, 0, c))
        self.assertTupleAlmost(q, (0, s, 0, c))
        self.assertTupleAlmost(fc.ue_quat_to_rotator(q), (-30, 0, 0), places=5)
        fwd = rot_vec(q, (1.0, 0.0, 0.0))  # UE forward (+X) points down
        self.assertLess(fwd[2], -0.49)

    def test_roll_20(self):  # Unity +20 about Z (right side up) -> UE roll -20
        s, c = math.sin(math.radians(10)), math.cos(math.radians(10))
        q = fc.unity_quat_to_ue((0, 0, s, c))
        self.assertTupleAlmost(q, (s, 0, 0, c))
        self.assertTupleAlmost(fc.ue_quat_to_rotator(q), (0, 0, -20), places=5)

    def test_combined_pose_matches_formula(self):
        # Unity yaw 90 about Y applied after pitch down 30 about X (Euler order Z, X, Y): q = qy * qx
        a, b = math.radians(90) / 2, math.radians(30) / 2
        qy = (0.0, math.sin(a), 0.0, math.cos(a))
        qx = (math.sin(b), 0.0, 0.0, math.cos(b))
        uq = qmul(qy, qx)
        pitch, yaw, roll = fc.ue_quat_to_rotator(fc.unity_quat_to_ue(uq))
        self.assertAlmostEqual(pitch, -30.0, places=4)
        self.assertAlmostEqual(yaw, 90.0, places=4)
        self.assertAlmostEqual(roll, 0.0, places=4)

    def test_rotation_commutes_with_axis_map(self):
        # For any rotation, rotating a Unity vector then mapping to UE equals mapping then rotating by the converted quaternion.
        rnd = random.Random(7)
        for _ in range(50):
            q = tuple(rnd.uniform(-1, 1) for _ in range(4))
            n = math.sqrt(sum(c * c for c in q))
            q = tuple(c / n for c in q)
            v = tuple(rnd.uniform(-5, 5) for _ in range(3))
            lhs = fc.unity_pos_to_ue_cm(rot_vec(q, v))
            rhs = rot_vec(fc.unity_quat_to_ue(q), fc.unity_pos_to_ue_cm(v))
            self.assertTupleAlmost(lhs, rhs, places=6)

    def test_rotator_round_trip(self):
        for p, y, r in [(10, 20, 30), (-45, 170, -10), (0, -90, 5), (30, 0, 0), (-80, 45, 120)]:
            got = fc.ue_quat_to_rotator(ue_rotator_to_quat(p, y, r))
            self.assertTupleAlmost(got, (p, y, r), places=4)

    def test_fov_16_9(self):  # FM27LiveBridgeActor_Camera.cpp:125-129 on a 36 x 20.25 filmback
        v, focal, h = fc.vfov_to_ue_camera(60.0)
        self.assertAlmostEqual(h, 91.49, places=2)  # 60 deg vertical at 16:9
        self.assertAlmostEqual(v, 60.0)
        v, focal, h = fc.vfov_to_ue_camera(30.0)
        self.assertAlmostEqual(h, math.degrees(2 * math.atan(math.tan(math.radians(15)) * 16 / 9)), places=9)
        self.assertAlmostEqual(h, 50.9, places=1)  # not 50.4
        self.assertAlmostEqual(focal, 20.25 / (2 * math.tan(math.radians(15))), places=9)
        self.assertAlmostEqual(focal, 37.79, places=2)
        # the vertical FOV recovered from the horizontal one on a 16:9 viewport is the input
        vv = math.degrees(2 * math.atan(math.tan(math.radians(h / 2)) * 9 / 16))
        self.assertAlmostEqual(vv, 30.0, places=6)

    def test_fov_clamp(self):
        self.assertEqual(fc.vfov_to_ue_camera(2.0)[0], 10.0)
        self.assertEqual(fc.vfov_to_ue_camera(170.0)[0], 100.0)
        self.assertLessEqual(fc.vfov_to_ue_camera(100.0)[1], 300.0)
        self.assertGreaterEqual(fc.vfov_to_ue_camera(100.0)[1], 8.0)


class InterpolationTests(unittest.TestCase):
    def test_slerp_shortest_path(self):
        def zrot(deg):
            a = math.radians(deg) / 2
            return (0.0, 0.0, math.sin(a), math.cos(a))
        a, b = zrot(10), zrot(350)  # 20 degrees apart the short way, dot < 0
        self.assertLess(sum(x * y for x, y in zip(a, b)), 0.0)
        mid = fc.slerp(a, b, 0.5)  # halfway is 0 degrees (identity), not 180
        self.assertAlmostEqual(abs(mid[3]), 1.0, places=9)
        self.assertAlmostEqual(mid[2], 0.0, places=9)
        # a quarter of the way from 10 deg toward 350 deg is 5 deg, not 95
        q = fc.slerp(a, b, 0.25)
        self.assertAlmostEqual(math.degrees(2 * math.atan2(q[2], q[3])), 5.0, places=6)
        # endpoints
        self.assertAlmostEqual(fc.slerp(a, b, 0.0)[2], a[2], places=9)

    def test_slerp_close_quats_stay_unit(self):
        a = (0.0, 0.0, 0.0, 1.0)
        b = (1e-5, 0.0, 0.0, 1.0)
        q = fc.slerp(a, b, 0.5)
        self.assertAlmostEqual(math.sqrt(sum(c * c for c in q)), 1.0, places=12)


class MappingTests(unittest.TestCase):
    def test_clip_timeline_cuts(self):
        tp = fc.clip_timeline([0.0, 0.05, 0.10, 16.1, 16.15, 16.0, 16.05])  # gap, then a backwards step
        self.assertEqual(tp[:4], [0.0, 0.05, 0.10, 0.10])
        self.assertAlmostEqual(tp[4], 0.15)
        self.assertEqual(tp[5], tp[4])
        self.assertAlmostEqual(tp[6], 0.20)

    def test_stepwise_match_time_gives_monotonic_continuous_time(self):
        samples, clip = synth([(8.0, 100.0, 0)])
        segs = fc.build_match_segments(samples)
        self.assertEqual(len(segs), 1)
        seg = segs[0]
        self.assertGreater(len(seg.m), 150)  # 8 s * 22.5 Hz minus the first
        self.assertTrue(all(b > a for a, b in zip(seg.u, seg.u[1:])))
        self.assertTrue(all(b > a for a, b in zip(seg.m, seg.m[1:])))
        # raw arrival times jitter by a render frame; smoothing removes it
        def spread(xs):
            d = [b - a for a, b in zip(xs, xs[1:])]
            mean = sum(d) / len(d)
            return math.sqrt(sum((x - mean) ** 2 for x in d) / len(d))
        self.assertGreater(spread(seg.u_raw), 0.004)
        self.assertLess(spread(seg.u), spread(seg.u_raw) / 4)
        # smoothed unity time follows the true arrival time k / 22.5 to within the half-frame detection bias (1/120 s) plus 3 ms
        for m, u in zip(seg.m[10:-10], seg.u[10:-10]):
            self.assertLess(abs((u - 50.0) - (m - 100.0) - 1 / 120), 0.003)

    def test_track_time_is_continuous_and_monotonic_at_render_fps(self):
        samples, clip = synth([(8.0, 100.0, 0)])
        track = fc.CameraTrack(samples, clip)
        poses = track.poses(1.0 + j / 60.0 for j in range(60 * 5))
        us = [p.unity_time for p in poses]
        self.assertTrue(all(b > a for a, b in zip(us, us[1:])))
        steps = [b - a for a, b in zip(us, us[1:])]
        self.assertLess(max(steps) - min(steps), 0.002)  # 60 fps render of 1x playback: constant step
        self.assertTrue(all(p.valid for p in poses))
        self.assertFalse(any(p.is_cut for p in poses))
        for j, p in enumerate(poses):  # camera x (UE Y / 100) is the unity time itself
            self.assertAlmostEqual(p.location_cm[1] / 100.0, p.unity_time, delta=1e-3)
            self.assertAlmostEqual(p.unity_time, 50.0 + 1.0 + j / 60.0, delta=0.012)

    def test_display_delay_shifts_camera(self):
        samples, clip = synth([(6.0, 100.0, 0)])
        a = fc.CameraTrack(samples, clip).at(3.0)
        b = fc.CameraTrack(samples, clip, display_delay_s=0.044).at(3.0)
        self.assertAlmostEqual(b.unity_time - a.unity_time, 0.044, places=9)

    def test_start_of_clip_extrapolates_short_way(self):
        samples, clip = synth([(4.0, 100.0, 0)])
        track = fc.CameraTrack(samples, clip)
        p = track.at(0.0)  # before the first observed arrival (the first sample is not an arrival)
        self.assertTrue(p.valid)
        self.assertAlmostEqual(p.unity_time, 50.0, delta=0.02)

    def test_camera_cut_is_never_blended(self):
        samples, clip = synth([(3.0, 100.0, 0), (3.0, 100.0 + 3.0, 1)])  # camera jumps 50 m at 3 s, match time continuous
        track = fc.CameraTrack(samples, clip)
        self.assertEqual(track.pose_report()["camera_cuts"], 1)
        poses = track.poses(j / 60.0 for j in range(60 * 5))
        shots = [round(p.location_cm[2] / 100.0, 6) for p in poses]  # UE Z = unity y: 0 or 50, nothing in between
        self.assertEqual(set(shots), {0.0, 50.0})
        cuts = [j for j, p in enumerate(poses) if p.is_cut]
        self.assertEqual(len(cuts), 1)
        self.assertEqual(shots[cuts[0] - 1], 0.0)
        self.assertEqual(shots[cuts[0]], 50.0)
        self.assertAlmostEqual(cuts[0] / 60.0, 3.0, delta=0.05)

    def test_smooth_motion_is_not_a_cut(self):
        samples, clip = synth([(4.0, 100.0, 0)])
        samples = [fc.CameraSample(s.wall_s, s.unity_time, s.match_time, s.frame, s.source,
                                   (s.pos[0], 0.0, 2.0 * (s.unity_time - 50.0)), s.rot, s.vfov_deg, s.near, s.far, s.aspect)
                   for s in samples]  # 2 m/s sideways pan
        track = fc.CameraTrack(samples, clip)
        self.assertEqual(track.pose_report()["camera_cuts"], 0)
        poses = track.poses(j / 60.0 for j in range(60 * 3))
        self.assertFalse(any(p.is_cut for p in poses))

    def test_match_time_cut_is_a_hard_cut(self):
        # 16 s jump in match time (as in clip_20261128_010945), camera shot unchanged
        samples, clip = synth([(3.0, 100.0, 0), (3.0, 116.0, 0)])
        track = fc.CameraTrack(samples, clip)
        self.assertEqual(len(track.segments), 2)
        self.assertAlmostEqual(track.total_s, 6.0, delta=0.2)  # clip frames are whole data intervals
        tcut = fc.clip_timeline(clip)[67]  # first data frame after the jump (3 s * 22.5 Hz = 67 frames before it)
        poses = track.poses(j / 60.0 for j in range(int(5.5 * 60)))
        cuts = [j for j, p in enumerate(poses) if p.is_cut]
        self.assertEqual(len(cuts), 1)
        self.assertAlmostEqual(cuts[0] / 60.0, tcut, delta=0.05)
        us = [p.unity_time for p in poses]
        self.assertTrue(all(b > a for a, b in zip(us, us[1:])))  # unity time keeps running through the cut

    def test_replay_uses_the_later_camera_segment(self):
        # play 100..103, then 110..112, then a replay that goes back to 101..103 (match time repeats)
        samples, clip = synth([(3.0, 100.0, 0), (2.0, 110.0, 0), (2.0, 101.0, 0)])
        track = fc.CameraTrack(samples, clip)
        self.assertEqual(len(track.segments), 3)
        self.assertEqual(track.pose_report()["assignment"], [[0], [1], [2]])
        t_replay = fc.clip_timeline(clip)[67 + 45]  # first replay data frame (cuts take zero time)
        p = track.at(t_replay + 0.5)
        self.assertGreater(p.unity_time, 50.0 + 5.0)  # later in the file than the first pass
        self.assertAlmostEqual(p.unity_time, 50.0 + 5.0 + 0.5, delta=0.05)
        # while the same match time in the first pass maps to the first segment
        p0 = track.at(1.5)  # match time 101.5
        self.assertAlmostEqual(p0.unity_time, 50.0 + 1.5, delta=0.05)

    def test_uncovered_time_is_flagged(self):
        samples, _ = synth([(3.0, 100.0, 0)])
        clip = [100.0 + k / 22.5 for k in range(200)] + [300.0 + k / 22.5 for k in range(50)]  # second half not in the camera file
        track = fc.CameraTrack(samples, clip)
        self.assertTrue(track.at(1.0).valid)
        self.assertFalse(track.at(track.total_s - 0.2).valid)


if __name__ == "__main__":
    unittest.main()
