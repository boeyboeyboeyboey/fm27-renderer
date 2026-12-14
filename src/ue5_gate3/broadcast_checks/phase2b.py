"""Pixel checks for verify_broadcast_phase2b (surface types, condition ratings, reactive debris).

Broadcast-camera pairs use the pitch rect (0.2, 0.05, 0.9, 1.0) of the Emirates gantry frame. Thresholds are
about 40% of the MAD measured on run3, never below the 3.0 floor:
- surface-natural-vs-hybrid: wear_grass_poor_50 vs durability_hybrid_poor_50 (both condition 50, clear day). run3 8.53, min 3.4.
- surface-natural-vs-3g: wear_grass_poor_50 vs durability_3g_poor_50. run3 10.15, min 4.0.
- surface-hybrid-vs-3g: durability_hybrid_poor_50 vs durability_3g_poor_50. run3 5.58, min 3.0 (floor).
  These fail when set_pitch_surface_type stops changing the pitch material (surfaces render identically).
- condition-perfect-vs-terrible: wear_grass_perfect_200 vs wear_grass_terrible_0. run3 7.96, min 3.2.
  Fails when the condition rating no longer drives the wear/thinning look.
- debris-burst-specks: dark pixels (luma < 35) in the burst rect (0.30, 0.42, 0.60, 0.70) of the close-up.
  Grass clods and soil specks are far darker than the grass and chalk there. run3 burst shot: 449 dark pixels;
  three control rects without debris: 0. Pass when burst minus pre-burst >= 180 (about 40% of 449).
  From R2 the harness writes debris_pre_burst_grass_slide_clods (same pose, no particles). Runs that predate it
  use the absolute count. Fails under FM27_DISABLE_FEATURES=debris because burst and pre-burst are then identical.
UE-side checks (getters return what was set, debris_active > 0 after each burst) live in the harness.
"""

import os

import broadcast_checks as bc

PITCH_RECT = (0.20, 0.05, 0.90, 1.00)
SURFACE_PAIRS = (
    ("surface-natural-vs-hybrid", "wear_grass_poor_50", "durability_hybrid_poor_50", 3.4),
    ("surface-natural-vs-3g", "wear_grass_poor_50", "durability_3g_poor_50", 4.0),
    ("surface-hybrid-vs-3g", "durability_hybrid_poor_50", "durability_3g_poor_50", 3.0),
)
CONDITION_PAIR = ("condition-perfect-vs-terrible", "wear_grass_perfect_200", "wear_grass_terrible_0", 3.2)

BURST_RECT = (0.30, 0.42, 0.60, 0.70)
DARK_LUMA = 35.0
BURST_SPECKS_MIN = 180
BURST_SHOT = "debris_grass_slide_clods"
PRE_BURST_SHOT = "debris_pre_burst_grass_slide_clods"


def _load(run_dir, name):
    path = os.path.join(run_dir, name + ".png")
    return bc.load_png(path) if os.path.isfile(path) else None


def _mad_check(run_dir, name, shot_a, shot_b, min_mad):
    a, b = _load(run_dir, shot_a), _load(run_dir, shot_b)
    if a is None or b is None:
        return bc.check(name, False, value="shot missing", expect=f"{shot_a} and {shot_b} PNGs")
    m = bc.mad(a, b, PITCH_RECT)
    return bc.check(name, m >= min_mad, value=round(m, 3), expect=f"MAD >= {min_mad} in rect {PITCH_RECT}")


def _dark_pixels(img):
    region = bc.crop(bc.luma(img)[..., None], BURST_RECT)[..., 0]
    return int((region < DARK_LUMA).sum())


def run(run_dir, report):
    out = [_mad_check(run_dir, *pair) for pair in SURFACE_PAIRS]
    out.append(_mad_check(run_dir, *CONDITION_PAIR))

    burst = _load(run_dir, BURST_SHOT)
    pre = _load(run_dir, PRE_BURST_SHOT)
    if burst is None:
        out.append(bc.check("debris-burst-specks", False, value="burst shot missing", expect=f"{BURST_SHOT} PNG"))
    elif pre is None and report.get("harness_r2"):
        out.append(bc.check("debris-burst-specks", False, value="pre-burst shot missing", expect=f"{PRE_BURST_SHOT} PNG"))
    else:
        burst_dark = _dark_pixels(burst)
        pre_dark = _dark_pixels(pre) if pre is not None else 0
        delta = burst_dark - pre_dark
        out.append(
            bc.check(
                "debris-burst-specks",
                delta >= BURST_SPECKS_MIN,
                value={"burst": burst_dark, "pre": pre_dark if pre is not None else "absent (pre-R2 run, baseline 0)", "delta": delta},
                expect=f"burst - pre dark pixels >= {BURST_SPECKS_MIN} in rect {BURST_RECT}",
            )
        )
    return out
