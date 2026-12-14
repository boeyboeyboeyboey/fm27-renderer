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


def _motion_metric_checks(report):
    """Reserved for knee/leg motion metrics. The harness writes report["motion_metrics"] = {}; a later change fills it
    in and adds its checks here. Returns [] while the dict is empty."""
    metrics = report.get("motion_metrics") or {}
    if not metrics:
        return []
    return []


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

    # RAW (polish off) vs POLISH (on), same captured frame, boot close-up. run5: MAD 33.6 -> threshold 13.5.
    a, b = _load(run_dir, "01_boots_raw.png"), _load(run_dir, "02_boots_ik.png")
    if a is None or b is None:
        out.append(_missing("ab:boots_raw_vs_polish", "01_boots_raw.png / 02_boots_ik.png"))
    else:
        m = mad(a, b, SUBJECT_RECT)
        out.append(check(
            "ab:boots_raw_vs_polish", m >= 13.5, round(m, 2),
            "MAD in the central 50 % x 75 % of the boot close-up >= 13.5 (40 % of 33.6 on run5); fails if motion polish is fully off",
        ))

    # RAW vs POLISH, head + torso close-up. run5: MAD 45.2 -> threshold 18.1.
    a, b = _load(run_dir, "03_head_lean_raw.png"), _load(run_dir, "04_head_lean_polish.png")
    if a is None or b is None:
        out.append(_missing("ab:head_lean_raw_vs_polish", "03_head_lean_raw.png / 04_head_lean_polish.png"))
    else:
        m = mad(a, b, SUBJECT_RECT)
        out.append(check(
            "ab:head_lean_raw_vs_polish", m >= 18.1, round(m, 2),
            "MAD in the central 50 % x 75 % of the head/torso close-up >= 18.1 (40 % of 45.2 on run5); fails if motion polish is fully off",
        ))

    out.extend(_motion_metric_checks(report))
    return out
