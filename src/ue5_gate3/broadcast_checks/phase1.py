"""Pixel checks for verify_broadcast_phase1 (ray-traced lighting stack).

Image-side proof that the Lumen shots are sane:
- lumen-vs-pt:<shot>: each HWRT Lumen shot has the same mean luma as its Path Tracer twin (+-30% of the
  path-traced value). The path tracer is the ground truth, so a broken GI, shadow or sky/sun setup moves the
  Lumen shot away from it. Old run3: Emirates day_clear 2.3% off, Anfield day_clear 6.5% off.
- clipped:<shot>: fraction of pixels with all three channels >= 254 stays <= 0.005 (old run3: 0.0 everywhere).
UE-only checks (frames applied, RealFaces mounted) live in the harness.
"""

import os

import numpy as np

import broadcast_checks as bc

# R2: measured |lumen-pt|/pt across runs: run1 0.15/0.01, run2 0.25/0.02, run3 0.02/0.065, r2base3 0.21/0.21
# (Emirates/Anfield). 0.10 failed two of four healthy runs, so the gate only catches gross breakage now.
LUMA_REL_TOL = 0.30
CLIPPED_MAX = 0.005
MIN_PT_PAIRS = 2  # the harness plan takes a path-traced twin on Emirates and Anfield Day Clear


def _clipped_frac(img):
    return float((img.min(axis=2) >= 254.0).mean())


def run(run_dir, report):
    out = []
    shots = report.get("shots", {})
    images = {}
    for name in shots:
        path = os.path.join(run_dir, name + ".png")
        if not os.path.isfile(path):
            out.append(bc.check(f"shot-file:{name}", False, value="missing", expect="PNG present for every report shot"))
            continue
        images[name] = bc.load_png(path)

    for name, img in images.items():
        frac = _clipped_frac(img)
        out.append(bc.check(f"clipped:{name}", frac <= CLIPPED_MAX, value=round(frac, 5), expect=f"<= {CLIPPED_MAX}"))

    pairs = 0
    for name, pt_img in images.items():
        if not name.endswith("_pathtraced"):
            continue
        lumen_name = name[: -len("_pathtraced")] + "_broadcast"
        pairs += 1
        if lumen_name not in images:
            out.append(bc.check(f"lumen-vs-pt:{lumen_name}", False, value="Lumen twin missing", expect="twin shot present"))
            continue
        lumen_mean = float(bc.luma(images[lumen_name]).mean())
        pt_mean = float(bc.luma(pt_img).mean())
        rel = abs(lumen_mean - pt_mean) / max(pt_mean, 1e-6)
        out.append(
            bc.check(
                f"lumen-vs-pt:{lumen_name}",
                rel <= LUMA_REL_TOL,
                value={"lumen_luma": round(lumen_mean, 2), "pt_luma": round(pt_mean, 2), "rel_diff": round(rel, 4)},
                expect=f"|lumen-pt|/pt <= {LUMA_REL_TOL}",
            )
        )

    if not report.get("skip_pathtracer", False):
        out.append(bc.check("pt-pairs-present", pairs >= MIN_PT_PAIRS, value=pairs, expect=f">= {MIN_PT_PAIRS} path-traced shots"))
    return out
