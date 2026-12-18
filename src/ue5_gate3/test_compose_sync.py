"""Tests for compose_comparison sync. Run: python -m unittest src/ue5_gate3/test_compose_sync.py -v

refine_offset is tested on real video: test5_broadcast.mp4 (5.0 s, 60 fps) is cut into two clips that share the same
frames at a known shift. offset_from_metadata is tested on synthetic JSON and camera.bin files.
"""

import json
import math
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import compose_comparison as cc  # noqa: E402
import fm27_camera as fc  # noqa: E402

TEST5 = cc.REPO_ROOT / "recordings" / "ue5" / "footage" / "test5" / "test5_broadcast.mp4"
FRAME = 1.0 / 60.0


def _ffmpeg_trim(src: Path, dst: Path, start: float, duration: float) -> None:
    ffmpeg, _ = cc.find_tools()
    cmd = [ffmpeg, "-v", "error", "-y", "-ss", f"{start:.4f}", "-i", str(src), "-t", f"{duration:.4f}",
           "-c:v", "libx264", "-crf", "16", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-r", "60", str(dst)]
    subprocess.run(cmd, check=True)


class RefineOffsetTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not TEST5.is_file():
            raise unittest.SkipTest(f"missing {TEST5}")
        cls._tmp = tempfile.TemporaryDirectory()
        d = Path(cls._tmp.name)
        # FM27 stand-in: FM27 time x equals test5 time x + 0.30.
        cls.fm27 = d / "fm27_stub.mp4"
        _ffmpeg_trim(TEST5, cls.fm27, 0.30, 4.6)
        # Ours: our frame 0 equals test5 time 0.60, which is FM27 time 0.30. True offset = 0.30 s.
        cls.ours = d / "ours_stub.mp4"
        _ffmpeg_trim(TEST5, cls.ours, 0.60, 4.4)
        cls.true_offset = 0.30

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "_tmp"):
            cls._tmp.cleanup()

    def test_recovers_known_shift_from_wrong_start(self):
        # Start 0.2 s early, inside the +-0.6 s search. The search must move the offset, not return the start value.
        res = cc.refine_offset(self.fm27, self.ours, initial=0.10, search=0.6, window=3.5, verbose=False)
        self.assertNotAlmostEqual(res["refined"], 0.10, delta=FRAME)
        self.assertLessEqual(abs(res["refined"] - self.true_offset), FRAME + 1e-6,
                             f"refined {res['refined']:.4f} s, true {self.true_offset:.4f} s, corr {res['corr']:.3f}")
        self.assertTrue(res["confident"], f"corr {res['corr']:.3f}")
        self.assertAlmostEqual(res["offset"], res["refined"], places=9)

    def test_weak_match_keeps_initial(self):
        # The thresholds are on Pearson r; a huge impossible gate forces the fallback path (edges, then motion).
        saved_e, saved_m = cc.EDGE_MIN_PEAK_CORR, cc.REFINE_MIN_PEAK_CORR
        cc.EDGE_MIN_PEAK_CORR = cc.REFINE_MIN_PEAK_CORR = 1.01
        try:
            res = cc.refine_offset(self.fm27, self.ours, initial=0.10, search=0.6, window=3.5, verbose=False)
            res_m = cc.refine_offset(self.fm27, self.ours, initial=0.10, search=0.6, window=3.5, verbose=False,
                                     method="motion")
        finally:
            cc.EDGE_MIN_PEAK_CORR, cc.REFINE_MIN_PEAK_CORR = saved_e, saved_m
        self.assertFalse(res["confident"])
        self.assertEqual(res["offset"], 0.10)
        self.assertFalse(res_m["confident"])
        self.assertEqual(res_m["offset"], 0.10)

    def test_motion_method_recovers_known_shift(self):
        res = cc.refine_offset(self.fm27, self.ours, initial=0.10, search=0.6, window=3.5, verbose=False,
                               method="motion")
        self.assertLessEqual(abs(res["refined"] - self.true_offset), FRAME + 1e-6,
                             f"refined {res['refined']:.4f} s, true {self.true_offset:.4f} s, corr {res['corr']:.3f}")


    def test_motion_numpy_and_pure_python_agree(self):
        if cc.np is None:
            self.skipTest("numpy not importable")
        px = cc.REFINE_W * cc.REFINE_H
        buf = bytes((i * 7919) % 256 for i in range(6 * px))
        a = cc._motion(buf, 6, True)
        b = cc._motion(buf, 6, False)
        for x, y in zip(a.tolist(), b):
            self.assertAlmostEqual(x, y, places=9)


def _moving_pattern(t: float):
    """320x180 grey frame at time t: vertical bars sliding at a varying speed, plus horizontal bars. Non-periodic
    enough over a few seconds that one lag scores clearly highest."""
    import numpy as np
    x = np.arange(320)[None, :]
    y = np.arange(180)[:, None]
    xs = 90.0 * t + 20.0 * math.sin(2 * math.pi * t / 2.3)
    ys = 12.0 * t + 6.0 * math.sin(2 * math.pi * t / 1.7)
    bars = ((x - xs) % 24.0) < 12.0
    rungs = ((y - ys) % 36.0) < 18.0
    return (np.where(bars ^ rungs, 230, 25)).astype(np.uint8)


def _write_pattern_mp4(path: Path, first_t: float, seconds: float) -> None:
    import numpy as np
    ffmpeg, _ = cc.find_tools()
    frames = [_moving_pattern(first_t + k / 60.0) for k in range(int(round(seconds * 60)))]
    raw = np.stack(frames).tobytes()
    cmd = [ffmpeg, "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "gray", "-s", "320x180", "-r", "60",
           "-i", "pipe:0", "-c:v", "libx264", "-qp", "0", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(path)]
    subprocess.run(cmd, input=raw, check=True)


class EdgesMethodTest(unittest.TestCase):
    def test_edges_recovers_known_lag_on_synthetic_pattern(self):
        # FM27 frame j shows pattern(j/60) for 12 s. Ours frame k shows pattern(0.25 + k/60): the true offset is 0.25 s.
        with tempfile.TemporaryDirectory() as d:
            fm27 = Path(d) / "fm27_pattern.mp4"
            ours = Path(d) / "ours_pattern.mp4"
            _write_pattern_mp4(fm27, 0.0, 12.0)
            _write_pattern_mp4(ours, 0.25, 10.0)
            res = cc.refine_offset(fm27, ours, initial=0.05, search=0.8, window=3.0, verbose=False)
        self.assertEqual(res["refine_method"], "edges")
        self.assertLessEqual(abs(res["refined"] - 0.25), FRAME + 1e-6,
                             f"refined {res['refined']:.4f} s, corr {res['corr']:.3f}, gap {res['gap']:.3f}")
        self.assertTrue(res["confident"], f"corr {res['corr']:.3f}")

    def test_edges_scan_peak_is_exact_on_arrays(self):
        import numpy as np
        rng = np.random.default_rng(0)
        base = rng.random((120, 400)).astype(np.float32)
        b = np.roll(base, 9, axis=0)  # b[k + 9] == base[k]: ours frame k matches FM27 frame k + 9
        a = base[:60]
        a = a - a.mean(axis=1, keepdims=True)
        a = a / np.linalg.norm(a, axis=1, keepdims=True)
        bn = b - b.mean(axis=1, keepdims=True)
        bn = bn / np.linalg.norm(bn, axis=1, keepdims=True)
        scores = cc._edge_scan(a, bn, range(0, 20))
        self.assertEqual(max(scores, key=scores.get), 9)
        self.assertAlmostEqual(scores[9], 1.0, places=5)


class OffsetFromMetadataTest(unittest.TestCase):
    def test_hand_computed_offset(self):
        # Camera: unityTime = wall_s - 5, matchTime = unityTime (a continuous clock at 60 Hz).
        # Clip time t0 = 2.0 maps to unity 2.0, so camera wall = 2.0 + 5.0 = 7.0 s after the clip started.
        # Our frame 0 is at ctime + 7.0 = 1007.0 s. The FM27 video starts at first_frame_wall = 1005.5 s.
        # Offset = 1007.0 - 1005.5 = 1.5 s.
        samples = []
        for k in range(0, 60 * 12):
            u = k / 60.0
            samples.append(fc.CameraSample(wall_s=u + 5.0, unity_time=u, match_time=u, frame=k, source=0,
                                           pos=(0.0, 0.0, 0.0), rot=(0.0, 0.0, 0.0, 1.0), vfov_deg=40.0,
                                           near=0.1, far=1000.0, aspect=16 / 9))
        clip_match_times = [k / 22.5 for k in range(0, 22 * 22)]
        with tempfile.TemporaryDirectory() as d:
            fm_json = Path(d) / "fm27.json"
            plan_json = Path(d) / "plan.json"
            cam_bin = Path(d) / "clip.camera.bin"
            fm_json.write_text(json.dumps({"frames_bin_ctime": 1000.0, "first_frame_wall": 1005.5}), encoding="utf-8")
            plan_json.write_text(json.dumps({"frames": [{"j": -1, "t": 1.9833, "slot": 1, "alpha": 0.0},
                                                        {"j": 0, "t": 2.0, "slot": 2, "alpha": 0.0}]}),
                                 encoding="utf-8")
            cam_bin.write_bytes(fc.pack_camera_bytes(1920, 1080, samples))
            offset, inputs = cc.offset_from_metadata(fm_json, plan_json, cam_bin, None,
                                                     clip_match_times=clip_match_times)
        self.assertAlmostEqual(inputs["unity_time"], 2.0, delta=1e-3)
        self.assertAlmostEqual(offset, 1.5, delta=1e-3)

    def test_wall_interpolation_between_records(self):
        samples = [fc.CameraSample(0.0, 0.0, 0.0, 0, 0, (0, 0, 0), (0, 0, 0, 1), 40, 0.1, 10, 1.0),
                   fc.CameraSample(2.0, 1.0, 1.0, 1, 0, (0, 0, 0), (0, 0, 0, 1), 40, 0.1, 10, 1.0)]
        wall, extrapolated = cc._wall_at_unity(samples, 0.25)
        self.assertAlmostEqual(wall, 0.5)
        self.assertFalse(extrapolated)


class AutoWindowTest(unittest.TestCase):
    def test_negative_offset_starts_ours_late(self):
        # FM27 starts 0.5 s after our frame 0: ours from 0.5 s, FM27 from 0.0 s.
        ours_start, fm27_start, overlap, used, cut = cc.auto_window(-0.5, 0.0, 5.0, 4.0, None)
        self.assertAlmostEqual(ours_start, 0.5)
        self.assertAlmostEqual(fm27_start, 0.0)
        self.assertAlmostEqual(overlap, 4.0)  # FM27 is the shorter one: min(5.0 - 0.5, 4.0 - 0.0)
        self.assertAlmostEqual(used, 4.0)
        self.assertFalse(cut)

    def test_duration_inside_overlap_is_kept(self):
        ours_start, fm27_start, overlap, used, cut = cc.auto_window(-0.5, 0.0, 5.0, 5.0, 3.0)
        self.assertAlmostEqual(ours_start, 0.5)
        self.assertAlmostEqual(used, 3.0)
        self.assertFalse(cut)

    def test_duration_past_overlap_is_cut(self):
        # Positive offset: our frame 0 is 1.0 s before the FM27 capture starts, so FM27 has 3.0 s left.
        ours_start, fm27_start, overlap, used, cut = cc.auto_window(1.0, 0.0, 5.0, 4.0, 4.0)
        self.assertAlmostEqual(ours_start, 0.0)
        self.assertAlmostEqual(fm27_start, 1.0)
        self.assertAlmostEqual(overlap, 3.0)
        self.assertAlmostEqual(used, 3.0)
        self.assertTrue(cut)


class BandGeometryTest(unittest.TestCase):
    def test_band_metrics_at_1080(self):
        self.assertEqual(cc.band_metrics(1080), (1920, 8, 92))

    def test_band_png_sizes(self):
        from PIL import Image
        H = 1080
        cw, gap, band = cc.band_metrics(H)
        font = cc.font_file()
        with tempfile.TemporaryDirectory() as tmp:
            for layout, size in (("sbs-full", (2 * cw + gap, band)), ("stack-full", (cw, 2 * band))):
                png = Path(tmp) / f"{layout}.png"
                cc.make_band_png(png, layout, H, cc.ACCENT_DEFAULT, "", "Stock FM27 (Unity)", "", "Unreal Engine 5", font)
                with Image.open(png) as im:
                    self.assertEqual(im.size, size)


if __name__ == "__main__":
    unittest.main()
