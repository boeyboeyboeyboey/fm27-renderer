"""Unit tests for verify_common and broadcast_checks (synthetic images only)."""

import json
import os
import tempfile
import unittest
from unittest import mock

import numpy as np
from PIL import Image

import verify_common
from broadcast_checks import (
    frac_changed,
    golden_compare,
    golden_record,
    mad,
    mean_hsv,
    run_phase_checks,
)
from broadcast_checks.phase4a import _motion_ab_checks


def _write_png(path, arr):
    Image.fromarray(arr.astype(np.uint8)).save(path)


class MetricTests(unittest.TestCase):
    def test_mad_full_and_rect(self):
        a = np.zeros((4, 4, 3), dtype=np.float32)
        b = a.copy()
        b[:, 2:, :] = 30.0  # right half differs by 30
        self.assertAlmostEqual(mad(a, b), 15.0, places=5)
        self.assertAlmostEqual(mad(a, b, rect=(0, 0, 0.5, 1)), 0.0, places=5)
        self.assertAlmostEqual(mad(a, b, rect=(0.5, 0, 1, 1)), 30.0, places=5)

    def test_block_mad_cancels_grain_keeps_patches(self):
        from broadcast_checks import block_mad
        a = np.zeros((32, 32, 3), dtype=np.float32)
        grain = a.copy()
        grain[::2, ::2, :] = 40.0  # checkerboard-like grain, mean 10 per 16 px block
        grain2 = a.copy()
        grain2[1::2, 1::2, :] = 40.0  # same density, different pixels
        self.assertGreater(mad(grain, grain2), 15.0)
        self.assertAlmostEqual(block_mad(grain, grain2, block=16), 0.0, places=5)
        patch = a.copy()
        patch[:16, :16, :] = 20.0  # one coherent 16 px patch
        self.assertAlmostEqual(block_mad(a, patch, block=16), 5.0, places=5)
        with self.assertRaises(ValueError):
            block_mad(a[:8, :8], a[:8, :8], block=16)

    def test_frac_changed_full_and_rect(self):
        a = np.zeros((4, 4, 3), dtype=np.float32)
        b = a.copy()
        b[0, :2, 1] = 30.0  # 2 of 16 pixels change above threshold
        b[1, 0, 0] = 20.0  # below threshold 24
        self.assertAlmostEqual(frac_changed(a, b), 2 / 16, places=6)
        self.assertAlmostEqual(frac_changed(a, b, thresh=10), 3 / 16, places=6)
        self.assertAlmostEqual(frac_changed(a, b, rect=(0.5, 0, 1, 1)), 0.0, places=6)

    def test_mean_hsv_pure_green(self):
        img = np.zeros((2, 2, 3), dtype=np.float32)
        img[..., 1] = 255.0
        h, s, v = mean_hsv(img)
        self.assertAlmostEqual(h, 120.0, places=3)
        self.assertAlmostEqual(s, 1.0, places=5)
        self.assertAlmostEqual(v, 1.0, places=5)

    def test_mean_hsv_grey_has_zero_saturation(self):
        img = np.full((2, 2, 3), 128.0, dtype=np.float32)
        h, s, v = mean_hsv(img)
        self.assertEqual(h, 0.0)
        self.assertAlmostEqual(s, 0.0, places=6)
        self.assertAlmostEqual(v, 128 / 255, places=5)


class GoldenTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self.run_dir = os.path.join(self.root, "run")
        self.golden_dir = os.path.join(self.root, "golden")
        os.makedirs(self.run_dir)
        rng = np.random.default_rng(0)
        self.img = rng.integers(0, 256, size=(16, 16, 3), dtype=np.uint8)
        _write_png(os.path.join(self.run_dir, "shot.png"), self.img)

    def tearDown(self):
        self._tmp.cleanup()

    def test_identical_passes_changed_fails(self):
        golden_record(self.run_dir, self.golden_dir)
        checks = golden_compare(self.run_dir, self.golden_dir, mad_max=2.0, frac_max=0.01)
        self.assertEqual([c["name"] for c in checks], ["golden:shot.png"])
        self.assertTrue(checks[0]["ok"])

        _write_png(os.path.join(self.run_dir, "shot.png"), np.full((16, 16, 3), 255, dtype=np.uint8))
        checks = golden_compare(self.run_dir, self.golden_dir, mad_max=2.0, frac_max=0.01)
        self.assertFalse(checks[0]["ok"])

    def test_missing_golden_is_failed_check(self):
        checks = golden_compare(self.run_dir, self.golden_dir, mad_max=2.0, frac_max=0.01)
        names = {c["name"]: c["ok"] for c in checks}
        self.assertEqual(names, {"golden-missing:shot.png": False})

    def test_size_mismatch_is_failed_check(self):
        golden_record(self.run_dir, self.golden_dir)
        _write_png(os.path.join(self.golden_dir, "shot.png"), np.zeros((8, 8, 3), dtype=np.uint8))
        checks = {c["name"]: c["ok"] for c in golden_compare(self.run_dir, self.golden_dir, 2.0, 0.01)}
        self.assertFalse(checks["golden-size:shot.png"])
        self.assertFalse(checks["golden:shot.png"])


class PhaseChecksTests(unittest.TestCase):
    def test_unknown_phase_returns_empty(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(run_phase_checks("no_such_phase", d), [])


class ChecksFinishTests(unittest.TestCase):
    def test_finish_writes_report_then_raises_on_failure(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "report.json")
            checks = verify_common.Checks()
            checks.check("good", True, value=1, expect="1")
            checks.check("bad", False, value=0, expect="1")
            with self.assertRaises(RuntimeError) as ctx:
                checks.finish({}, path)
            self.assertIn("bad", str(ctx.exception))
            with open(path, encoding="utf-8") as f:
                report = json.load(f)
            self.assertEqual(report["checks_failed"], 1)
            self.assertEqual(len(report["checks"]), 2)

    def test_finish_does_not_raise_when_all_pass(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "report.json")
            checks = verify_common.Checks()
            checks.check("good", True)
            checks.finish({}, path)
            with open(path, encoding="utf-8") as f:
                self.assertEqual(json.load(f)["checks_failed"], 0)


class DisabledFeaturesTests(unittest.TestCase):
    def test_parses_env(self):
        with mock.patch.dict(os.environ, {"FM27_DISABLE_FEATURES": " wear, clumps ,,sun "}):
            self.assertEqual(verify_common.disabled_features(), {"wear", "clumps", "sun"})
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(verify_common.disabled_features(), set())


def _ab_mode(**overrides):
    mode = {
        "knee_onsets": 5, "mean_knee_onset_deg": 2.0, "max_knee_onset_deg": 10.0,
        "release_gap_samples": 4, "mean_release_gap_cm": 3.0, "max_release_gap_cm": 8.0,
        "release_step_samples": 4, "mean_release_step_excess_cm": 0.5, "max_release_step_excess_cm": 2.0,
        "final_sole_err_cm": 0.6, "slip_reduction_pct": 40.0, "locked_pct": 60.0,
    }
    mode.update(overrides)
    return mode


def _ab_checks_by_name(ab):
    return {c["name"]: c for c in _motion_ab_checks(ab)}


class MotionAbChecksTests(unittest.TestCase):
    def test_r3_better_on_everything_passes_all(self):
        ab = {
            "legacy": _ab_mode(),
            "r3": _ab_mode(mean_knee_onset_deg=1.0, max_knee_onset_deg=6.0, mean_release_gap_cm=2.0,
                           max_release_gap_cm=5.0, mean_release_step_excess_cm=0.2,
                           max_release_step_excess_cm=1.0, final_sole_err_cm=0.4,
                           slip_reduction_pct=45.0, locked_pct=60.3),
        }
        checks = _ab_checks_by_name(ab)
        self.assertEqual(set(checks), {
            "motion:knee_onset_vs_legacy", "motion:release_gap_vs_legacy", "motion:release_step_reported",
            "motion:sole_err_no_regression", "motion:slip_no_regression", "motion:locked_pct_matches",
        })
        for name, c in checks.items():
            self.assertTrue(c["ok"], name)

    def test_r3_knee_mean_worse_fails_knee_check(self):
        ab = {"legacy": _ab_mode(), "r3": _ab_mode(mean_knee_onset_deg=2.5)}
        checks = _ab_checks_by_name(ab)
        self.assertFalse(checks["motion:knee_onset_vs_legacy"]["ok"])
        self.assertTrue(checks["motion:release_gap_vs_legacy"]["ok"])

    def test_missing_r3_max_release_gap_fails_release_check(self):
        r3 = _ab_mode()
        del r3["max_release_gap_cm"]
        ab = {"legacy": _ab_mode(), "r3": r3}
        checks = _ab_checks_by_name(ab)
        self.assertFalse(checks["motion:release_gap_vs_legacy"]["ok"])

    def test_r3_sole_error_above_1cm_fails_sole_check(self):
        ab = {"legacy": _ab_mode(final_sole_err_cm=0.6), "r3": _ab_mode(final_sole_err_cm=1.2)}
        checks = _ab_checks_by_name(ab)
        self.assertFalse(checks["motion:sole_err_no_regression"]["ok"])


if __name__ == "__main__":
    unittest.main()
