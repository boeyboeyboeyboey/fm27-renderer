"""Pixel checks for verify_broadcast_phase4a (foot-locking IK, smoothing, torso lean, head tracking).

Run outside UE by broadcast_checks.run_phase_checks("phase4a", run_dir). Telemetry-number checks and the runner
displacement check live in the harness (they only exist inside UE). Rects are fractions (x0, y0, x1, y1).

Calibration run: recordings/ue5/qa_broadcast_phase4a/run5 (values quoted below). Threshold = 40 % of that value.
Caveat measured on run5: the RAW and POLISH A/B pairs differ in pose by a lot (MAD 34-45 in the subject rect), so the
A/B checks prove "motion polish changes the picture" and fail only when ALL of FM27_DISABLE_FEATURES=polish (or
smoothing+footik+lean+headlook together) are off. The per-feature proof is the telemetry checks in the harness
(footik -> locked_pct / slip_reduction / sole error, lean -> max_lean_deg, headlook -> max_head_look_deg).
"""

import os

from . import check, frac_changed, load_png, mad

# Subject rect for the boot and head close-ups: the camera is aimed at the subject, so it sits in the frame centre.
SUBJECT_RECT = (0.25, 0.15, 0.75, 0.90)
# Subject rect for the strip: the runner stays centred, covers roughly the middle 40 % of the width.
STRIP_RECT = (0.30, 0.05, 0.70, 0.98)

STRIP_FILES = ["05_strip_f0.png", "06_strip_f1.png", "07_strip_f2.png", "08_strip_f3.png"]


def _load(run_dir, name):
    path = os.path.join(run_dir, name)
    return load_png(path) if os.path.isfile(path) else None


def _missing(name, what):
    return check(name, False, value=what, expect="capture present")


# Absolute R3 thresholds, only used when a report has no motion_ab (older runs): guesses, never calibrated
KNEE_ONSET_MAX_DEG = 4.0
RELEASE_GAP_MEAN_CM = 6.0


def _motion_ab_checks(ab):
    """Old vs new foot-lock on identical recorded frames (report["motion_ab"] = {"r3": {...}, "legacy": {...}}).
    Passes when R3 is no worse than the pre-R3 behaviour (bLegacyFootLockForTest) on the same frames for release gap,
    knee-onset mean, stance sole error, slip reduction and locked %. Release-step excess (catch-up step size) is reported
    only: R3 is worse there by design (r3ab3 max 18.9 vs 13.9 cm), and the signed mean cancels lag against catch-up, so
    read the max. Sole-error tolerance +0.75 cm is a chosen tolerance set after r3ab3 (0.64 vs 0.16), not calibrated."""
    r3, legacy = ab.get("r3") or {}, ab.get("legacy") or {}

    def num(d, key):
        v = d.get(key)
        return v if isinstance(v, (int, float)) and v == v else None

    def both(key):
        return num(r3, key), num(legacy, key)

    out = []
    (r3_mean, lg_mean), (r3_max, lg_max) = both("mean_knee_onset_deg"), both("max_knee_onset_deg")
    onsets_r3, onsets_lg = r3.get("knee_onsets") or 0, legacy.get("knee_onsets") or 0
    out.append(check(
        "motion:knee_onset_vs_legacy",
        None not in (r3_mean, lg_mean) and onsets_r3 >= 1 and onsets_lg >= 1 and r3_mean <= lg_mean,
        {"r3": {"mean_deg": r3_mean, "max_deg": r3_max, "onsets": onsets_r3},
         "legacy": {"mean_deg": lg_mean, "max_deg": lg_max, "onsets": onsets_lg}},
        "R3 mean knee flex change at lock onset <= pre-R3 on the same 120 recorded frames (max reported only: ~28-30 deg "
        "outliers in both modes on r3ab)",
    ))
    r3_gap, lg_gap = both("mean_release_gap_cm")
    r3_rel_max, lg_rel_max = both("max_release_gap_cm")
    n_r3, n_lg = r3.get("release_gap_samples") or 0, legacy.get("release_gap_samples") or 0
    out.append(check(
        "motion:release_gap_vs_legacy",
        None not in (r3_gap, lg_gap, r3_rel_max, lg_rel_max) and n_r3 >= 1 and n_lg >= 1 and r3_gap <= lg_gap
        and r3_rel_max <= lg_rel_max,
        {"r3": {"mean_cm": r3_gap, "max_cm": r3_rel_max, "samples": n_r3},
         "legacy": {"mean_cm": lg_gap, "max_cm": lg_rel_max, "samples": n_lg}},
        "R3 mean and max horizontal gap between rendered and raw foot in the first 3 frames after a release <= pre-R3 "
        "on the same recorded frames",
    ))

    # Counter-metric: rendered-foot step minus raw-foot step on the first 3 frames after a release (positive = drawn foot jumps).
    r3_step_mean, lg_step_mean = both("mean_release_step_excess_cm")
    r3_step_max, lg_step_max = both("max_release_step_excess_cm")
    n_r3_step = r3.get("release_step_samples") or 0
    n_lg_step = legacy.get("release_step_samples") or 0
    out.append(check(
        "motion:release_step_reported",
        n_r3_step >= 1 and n_lg_step >= 1
        and None not in (r3_step_mean, r3_step_max, lg_step_mean, lg_step_max),
        {"r3": {"mean_cm": r3_step_mean, "max_cm": r3_step_max, "samples": n_r3_step},
         "legacy": {"mean_cm": lg_step_mean, "max_cm": lg_step_max, "samples": n_lg_step}},
        "release continuity (rendered minus raw foot step on the 3 frames after a release) reported for both modes. "
        "Report only: it trades off against release gap by construction (r3ab3: r3 mean/max 2.90/18.9 cm vs legacy "
        "1.98/13.9 cm while gap fell 6.70 -> 2.87 cm), so the side-by-side video decides, not a gate",
    ))

    r3_sole, lg_sole = both("final_sole_err_cm")
    out.append(check(
        "motion:sole_err_no_regression",
        None not in (r3_sole, lg_sole) and r3_sole <= 1.0 and r3_sole <= lg_sole + 0.75,
        {"r3": r3_sole, "legacy": lg_sole},
        "R3 final sole error <= 1.0 cm and <= pre-R3 + 0.75 cm on the same recorded frames",
    ))

    r3_slip, lg_slip = both("slip_reduction_pct")
    out.append(check(
        "motion:slip_no_regression",
        None not in (r3_slip, lg_slip) and r3_slip >= lg_slip - 3.0,
        {"r3": r3_slip, "legacy": lg_slip},
        "R3 slip reduction % >= pre-R3 slip reduction % - 3.0 on the same recorded frames",
    ))

    r3_locked, lg_locked = both("locked_pct")
    out.append(check(
        "motion:locked_pct_matches",
        None not in (r3_locked, lg_locked) and abs(r3_locked - lg_locked) <= 0.5,
        {"r3": r3_locked, "legacy": lg_locked},
        "R3 locked % of stance samples within 0.5 points of pre-R3 on the same recorded frames",
    ))
    return out


def _motion_metric_checks(report):
    """Knee pop at foot-lock onset and foot drag after release, from the harness's 150-frame telemetry sweep.
    report["motion_metrics"] is filled by verify_broadcast_phase4a.py. Returns [] while the dict is empty.
    With report["motion_ab"] the checks compare R3 against the pre-R3 foot-lock instead of absolute numbers."""
    if report.get("motion_ab"):
        return _motion_ab_checks(report["motion_ab"])
    metrics = report.get("motion_metrics") or {}
    if not metrics:
        return []
    out = []
    onsets = metrics.get("knee_onsets", 0) or 0
    max_deg = metrics.get("max_knee_onset_deg")
    out.append(check(
        "motion:knee_onset_max_deg",
        onsets >= 1 and max_deg is not None and max_deg <= KNEE_ONSET_MAX_DEG,
        {"max_deg": max_deg, "mean_deg": metrics.get("mean_knee_onset_deg"), "onsets": onsets},
        "max knee flex change the foot-lock IK makes on a lock-onset frame (final vs incoming flex) <= %.1f deg over >= 1 onset "
        "(threshold not yet calibrated against a real run)" % KNEE_ONSET_MAX_DEG,
    ))
    samples = metrics.get("release_gap_samples", 0) or 0
    mean_cm = metrics.get("mean_release_gap_cm")
    out.append(check(
        "motion:release_gap_mean_cm",
        samples >= 1 and mean_cm is not None and mean_cm <= RELEASE_GAP_MEAN_CM,
        {"mean_cm": mean_cm, "max_cm": metrics.get("max_release_gap_cm"), "samples": samples},
        "mean horizontal gap between rendered and raw foot over the first 3 frames after a lock release <= %.1f cm over >= 1 sample "
        "(threshold not yet calibrated against a real run)" % RELEASE_GAP_MEAN_CM,
    ))
    return out


def run(run_dir, report):
    out = []

    # Strip frames differ from each other in the subject area (the runner actually moves between the 4 frames).
    # run5: consecutive-pair MAD 24.3 / 26.1 / 25.4 in STRIP_RECT -> min 24.3, threshold 40 % = 9.7.
    frames = [_load(run_dir, n) for n in STRIP_FILES]
    if any(f is None for f in frames):
        out.append(_missing("strip:frames_differ", [n for n, f in zip(STRIP_FILES, frames) if f is None]))
    else:
        pair_mad = [mad(frames[i], frames[i + 1], STRIP_RECT) for i in range(3)]
        pair_frac = [frac_changed(frames[i], frames[i + 1], 24, STRIP_RECT) for i in range(3)]
        out.append(check(
            "strip:frames_differ", min(pair_mad) >= 9.7,
            {"mad_pairs": [round(v, 2) for v in pair_mad], "frac_pairs": [round(v, 3) for v in pair_frac]},
            "min consecutive-pair MAD in the central 40 % x 93 % of the frame >= 9.7 (40 % of 24.3 on run5)",
        ))

    # RAW (polish off) vs POLISH (on), boot close-up. Advisory since R3 (2026-12-15): with polish disabled for the whole
    # run (r3polishoff) the two captures still differ by MAD 27.34, inside the healthy 25.2-41.5 range, and r3full
    # scored 9.45 with polish on. The pair is not the same rendered pose, so the MAD does not isolate polish; the
    # telemetry gates and the motion A/B do. FM27_ENFORCE_BOOTS_PIXELS=1 gates at 13.5 (40 % of run5's 33.6).
    a, b = _load(run_dir, "01_boots_raw.png"), _load(run_dir, "02_boots_ik.png")
    if a is None or b is None:
        out.append(_missing("ab:boots_raw_vs_polish", "01_boots_raw.png / 02_boots_ik.png"))
    else:
        m = mad(a, b, SUBJECT_RECT)
        enforce = os.environ.get("FM27_ENFORCE_BOOTS_PIXELS") == "1"
        would_pass = m >= 13.5
        out.append(check(
            "ab:boots_raw_vs_polish", would_pass if enforce else True,
            {"mad": round(m, 2), "would_pass": would_pass, "advisory": not enforce},
            "advisory: MAD in the central 50 % x 75 % of the boot close-up (the two captures are not the same pose even "
            "with polish off; telemetry gates catch polish off)",
        ))

    # RAW vs POLISH, head + torso close-up. Advisory since R3 (2026-12-15): 03 and 04 come from different live frames,
    # so the MAD measures frame-to-frame motion, not polish. Polish-off control r3polishoff scored 40.71 while polish-on
    # r3ab3 scored 5.07 (healthy runs 5.1-49.9). Polish off is caught by the telemetry gates instead (r3polishoff failed
    # locked_pct, slip_reduction, max_lean_deg and max_head_look_deg). FM27_ENFORCE_HEAD_LEAN_PIXELS=1 gates at 18.1.
    a, b = _load(run_dir, "03_head_lean_raw.png"), _load(run_dir, "04_head_lean_polish.png")
    if a is None or b is None:
        out.append(_missing("ab:head_lean_raw_vs_polish", "03_head_lean_raw.png / 04_head_lean_polish.png"))
    else:
        m = mad(a, b, SUBJECT_RECT)
        enforce = os.environ.get("FM27_ENFORCE_HEAD_LEAN_PIXELS") == "1"
        would_pass = m >= 18.1
        out.append(check(
            "ab:head_lean_raw_vs_polish", would_pass if enforce else True,
            {"mad": round(m, 2), "would_pass": would_pass, "advisory": not enforce},
            "advisory: MAD in the central 50 % x 75 % of the head/torso close-up (raw and polish captures are different "
            "live frames, so this does not isolate polish; telemetry gates catch polish off)",
        ))

    out.extend(_motion_metric_checks(report))
    return out
