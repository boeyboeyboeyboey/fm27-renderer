"""Phase 3C pixel checks: auto roof-cutaway hint on Kenilworth Road (677) and vertical-ribbon crowds.

Count, hint and stadium-load checks live in verify_broadcast_phase3c.py (they need UE and the refresh CLI).
Rects are fractions (x0, y0, x1, y1) of the 1600x900 frame.

Calibration run: recordings/ue5/qa_broadcast_phase3c/run2. Thresholds are about 40% of the value measured there.
"""

import os

import numpy as np

from . import check, crop, load_png, luma, mad

# South-touchline gantry shot of 677: the low South roof bar fills the bottom quarter of the frame in 01 and is gone
# in 02 once roof_cutaway_min_z_cm is lowered from 1150 to 650 by the auto hint.
ROOF_STRIP = (0.0, 0.75, 1.0, 1.0)
# Upper 45% of the default gantry frame is stands for the two vertical-ribbon stadiums.
STANDS_TOP = (0.0, 0.0, 1.0, 0.45)


def _load(run_dir, name):
    path = os.path.join(run_dir, name + ".png")
    return load_png(path) if os.path.isfile(path) else None


def _missing(name):
    return check(f"missing:{name}", False, value=None, expect="capture present")


def _detail(img, rect):
    """Mean absolute horizontal luma gradient (spectator rows are high-frequency)."""
    region = luma(crop(img, rect))
    return float(np.abs(np.diff(region, axis=1)).mean())


def run(run_dir, report):
    out = []

    # 1. The auto hint changes what the camera sees: 677 before (default MinZ 1150) vs after (hint 650).
    #    Run2: 49.6 MAD (47% of pixels changed by > 24), threshold 20.0.
    #    Fails with FM27_DISABLE_FEATURES=cutaway (cutaway off in both loads, so both frames keep the roof bar),
    #    and when the hint is not written / not honoured by the loader.
    before = _load(run_dir, "01_kenilworth_677_before_default_cutaway")
    after = _load(run_dir, "02_kenilworth_677_after_phase3c_auto_cutaway")
    if before is None or after is None:
        out.append(_missing("01/02"))
    else:
        v = mad(before, after, ROOF_STRIP)
        out.append(check("auto_cutaway_hint_differs", v >= 20.0, value=round(v, 2), expect="mad >= 20.0 in (0,0.75,1,1)"))

    # 2. Vertical-ribbon crowds exist: spectator-scale detail in the stands band. Run2: 13.3 (450553) and 13.4
    #    (70061165); bare turf in shot 01 measures 3.7. Threshold 5.3. Fails with crowds off only if bare stands are
    #    smoother than that (unverified against a crowds-off render; the spawn-count floor in the harness is the
    #    primary guard).
    for name in ("03_vertical_ribbon_450553", "04_vertical_ribbon_70061165"):
        img = _load(run_dir, name)
        if img is None:
            out.append(_missing(name))
            continue
        d = _detail(img, STANDS_TOP)
        out.append(check(f"ribbon_crowd_detail:{name}", d >= 5.3, value=round(d, 2), expect=">= 5.3 mean |dLuma/dx| in (0,0,1,0.45)"))

    return out
