"""Phase 3A pixel checks: 3D crowds, attendance, moods, roof cutaway.

Count/stat checks (crowd count per stadium, tendency props) live in verify_broadcast_phase3a.py because the
numbers only exist inside UE. Rects are fractions (x0, y0, x1, y1) of the 1600x900 frame.

Calibration run: recordings/ue5/qa_broadcast_phase3a/run5. "Differs" thresholds are about 40% of the value
measured there. Repeat-capture noise in the crowd band is about 5 MAD there (01 vs 11 are the same scene),
not 1 MAD, so the crowd-band thresholds are set well above that.
"""

import os

import numpy as np

from . import check, crop, load_png, luma, mad

# Top 30% of the gantry frame is stands (see 11_emirates_attendance_96pct).
STANDS_TOP = (0.0, 0.0, 1.0, 0.30)
# Stands band used for attendance: top 36% (stands plus the lower tier above the hoardings).
STANDS_BAND = (0.0, 0.0, 1.0, 0.36)
# Bottom 10% of the Leicester gantry frame: the low South roof bar that the cutaway removes.
ROOF_STRIP = (0.0, 0.90, 1.0, 1.0)

CROWD_SHOTS = (
    "01_emirates_day_crowds",
    "02_anfield_day_crowds",
    "03_leicester_day_cutaway",
    "04_campnou_day_crowds",
    "05_bombonera_day_crowds",
    "06_allianz_night_crowds",
)


def _detail(img, rect):
    """Mean absolute horizontal luma gradient. Spectator rows are high-frequency; bare seats and sky are not."""
    region = luma(crop(img, rect))
    return float(np.abs(np.diff(region, axis=1)).mean())


def _load(run_dir, name):
    path = os.path.join(run_dir, name + ".png")
    return load_png(path) if os.path.isfile(path) else None


def _missing(name):
    return check(f"missing:{name}", False, value=None, expect="capture present")


def run(run_dir, report):
    out = []

    # 1. Crowd present: stands band has spectator-scale detail in every stadium shot.
    #    Run5 values 11.3 (Leicester) .. 20.7 (Anfield); threshold 4.5 = 40% of the minimum.
    #    Fails with FM27_DISABLE_FEATURES=crowds if bare seats are smoother than that (not yet verified against a
    #    crowds-off render; the spawn-count check in the harness is the primary crowds-off guard).
    for name in CROWD_SHOTS:
        img = _load(run_dir, name)
        if img is None:
            out.append(_missing(name))
            continue
        d = _detail(img, STANDS_TOP)
        out.append(check(f"crowd_band_detail:{name}", d >= 4.5, value=round(d, 2), expect=">= 4.5 mean |dLuma/dx| in (0,0,1,0.30)"))

    # 2. Attendance 96% vs 52%: same camera, same stadium, stands band must change.
    #    Run5: 25.1 MAD, repeat noise (01 vs 11, same state) 4.9. Threshold = max(10.0, 2 x noise).
    #    Mood (3,0 -> 57,54) and tendency flags also change between these two shots, so this proves "the stands
    #    respond to the crowd state", not attendance alone (attendance is shader-side; no count exists to check).
    #    Fails with crowds off (stands band identical).
    a11 = _load(run_dir, "11_emirates_attendance_96pct")
    a12 = _load(run_dir, "12_emirates_blowout_52pct")
    a01 = _load(run_dir, "01_emirates_day_crowds")
    if a11 is None or a12 is None or a01 is None:
        out.append(_missing("11/12/01"))
    else:
        v = mad(a11, a12, STANDS_BAND)
        noise = mad(a01, a11, STANDS_BAND)
        thr = max(10.0, 2.0 * noise)
        out.append(check("attendance_stands_differ", v >= thr,
                         value={"mad_96_vs_52": round(v, 2), "noise_01_vs_11": round(noise, 2)},
                         expect=f"mad >= {thr:.1f} in (0,0,1,0.36)"))

    # 3. Mood: Idle (0,0) vs ExtraBigCelebration/GoalConcededMajorDisappointment (53,57) in the stand close-up.
    #    The frame is all stands. Run5: 43.2 MAD, threshold 17.0. Confetti and the flags mask also change between
    #    these two shots. Fails with crowds off (both frames show the same bare stand).
    m08 = _load(run_dir, "08_emirates_crowd_midshot")
    m09 = _load(run_dir, "09_emirates_goal_celebration_closeup")
    if m08 is None or m09 is None:
        out.append(_missing("08/09"))
    else:
        v = mad(m08, m09)
        out.append(check("mood_celebration_differs", v >= 17.0, value=round(v, 2), expect="mad >= 17.0 over full frame"))

    # 4. Roof cutaway: Leicester OFF vs ON, same camera. Bottom strip holds the low roof bar in OFF only.
    #    Run5: 64.7 MAD (about 100% of pixels changed), threshold 26.0.
    #    Fails with FM27_DISABLE_FEATURES=cutaway (harness keeps the override off, so ON looks like OFF).
    c07 = _load(run_dir, "07_leicester_cutaway_OFF_before")
    c03 = _load(run_dir, "03_leicester_day_cutaway")
    if c07 is None or c03 is None:
        out.append(_missing("07/03"))
    else:
        v = mad(c07, c03, ROOF_STRIP)
        out.append(check("cutaway_differs", v >= 26.0, value=round(v, 2), expect="mad >= 26.0 in (0,0.90,1,1)"))

    return out
