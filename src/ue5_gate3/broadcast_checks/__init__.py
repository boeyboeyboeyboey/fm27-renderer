"""Outside-UE pixel checks and golden diffs for the broadcast verify suite.

Needs numpy and PIL (system Python). Contract: src/ue5_gate3/SUITE_API.md,
section "Outside UE". Images are float32 RGB 0..255, shape HxWx3. Rects are
fractions (x0, y0, x1, y1) in 0..1.
"""

import importlib
import json
import os
import shutil

import numpy as np
from PIL import Image

_PKG = "broadcast_checks"


def load_png(path):
    with Image.open(path) as im:
        return np.asarray(im.convert("RGB"), dtype=np.float32)


def crop(img, rect=None):
    if rect is None:
        return img
    h, w = img.shape[:2]
    x0, y0, x1, y1 = rect
    px0, px1 = int(round(x0 * w)), int(round(x1 * w))
    py0, py1 = int(round(y0 * h)), int(round(y1 * h))
    return img[py0:py1, px0:px1]


def luma(img):
    """Rec.709 luma, HxW float32 on the 0..255 scale."""
    return (0.2126 * img[..., 0] + 0.7152 * img[..., 1] + 0.0722 * img[..., 2]).astype(np.float32)


def mean_rgb(img, rect=None):
    region = crop(img, rect)
    return tuple(float(v) for v in region.reshape(-1, 3).mean(axis=0))


def mean_hsv(img, rect=None):
    """Return (h_deg, s, v). h is the circular mean of hue weighted by saturation.

    s and v are plain means over the region, 0..1.
    """
    region = crop(img, rect).reshape(-1, 3).astype(np.float64) / 255.0
    r, g, b = region[:, 0], region[:, 1], region[:, 2]
    maxc = region.max(axis=1)
    minc = region.min(axis=1)
    delta = maxc - minc
    safe = np.where(delta > 0, delta, 1.0)
    sat = np.where(maxc > 0, delta / np.where(maxc > 0, maxc, 1.0), 0.0)
    hue_r = np.mod((g - b) / safe, 6.0)
    hue_g = (b - r) / safe + 2.0
    hue_b = (r - g) / safe + 4.0
    hue = np.where(maxc == r, hue_r, np.where(maxc == g, hue_g, hue_b)) * 60.0
    hue = np.where(delta > 0, hue, 0.0)
    weight = sat
    total = weight.sum()
    if total > 0:
        rad = np.deg2rad(hue)
        mean_h = np.rad2deg(np.arctan2((weight * np.sin(rad)).sum(), (weight * np.cos(rad)).sum())) % 360.0
    else:
        mean_h = 0.0
    return float(mean_h), float(sat.mean()), float(maxc.mean())


def _pair(a, b, rect):
    ra, rb = crop(a, rect), crop(b, rect)
    if ra.shape != rb.shape:
        raise ValueError(f"shape mismatch {ra.shape} vs {rb.shape}")
    return ra, rb


def mad(a, b, rect=None):
    """Mean absolute difference over RGB."""
    ra, rb = _pair(a, b, rect)
    return float(np.abs(ra - rb).mean())


def block_mad(a, b, rect=None, block=16):
    """MAD between block-averaged images (block x block pixel means). Per-pixel render noise and film grain
    average out; spatially coherent changes (a darker shirt, a specular patch) survive."""
    ra, rb = _pair(a, b, rect)
    h = (ra.shape[0] // block) * block
    w = (ra.shape[1] // block) * block
    if h == 0 or w == 0:
        raise ValueError(f"region smaller than one {block}px block")

    def pool(x):
        x = x[:h, :w]
        return x.reshape(h // block, block, w // block, block, *x.shape[2:]).mean(axis=(1, 3))

    return float(np.abs(pool(ra) - pool(rb)).mean())


def frac_changed(a, b, thresh=24, rect=None):
    """Fraction of pixels whose largest per-channel difference is above thresh."""
    ra, rb = _pair(a, b, rect)
    diff = np.abs(ra - rb).max(axis=2)
    return float((diff > thresh).mean())


def check(name, ok, value=None, expect=""):
    return {"name": name, "ok": bool(ok), "value": value, "expect": expect}


def golden_record(run_dir, golden_dir):
    """Copy every *.png in run_dir to golden_dir. Returns the copied file names."""
    os.makedirs(golden_dir, exist_ok=True)
    copied = []
    for name in sorted(os.listdir(run_dir)):
        if name.lower().endswith(".png"):
            shutil.copy2(os.path.join(run_dir, name), os.path.join(golden_dir, name))
            copied.append(name)
    return copied


def _pngs(folder):
    if not os.path.isdir(folder):
        return set()
    return {n for n in os.listdir(folder) if n.lower().endswith(".png")}


def golden_compare(run_dir, golden_dir, mad_max, frac_max, frac_thresh=24):
    """One check per PNG name. Names missing on either side fail as golden-missing:<file>.

    A size mismatch fails both golden:<file> and golden-size:<file>; no diff is computed.
    """
    run_names = _pngs(run_dir)
    golden_names = _pngs(golden_dir)
    checks = []
    for name in sorted(run_names | golden_names):
        if name not in run_names or name not in golden_names:
            side = "run" if name not in run_names else "golden"
            checks.append(check(f"golden-missing:{name}", False, value={"missing_in": side}, expect="present on both sides"))
            continue
        run_img = load_png(os.path.join(run_dir, name))
        golden_img = load_png(os.path.join(golden_dir, name))
        if run_img.shape != golden_img.shape:
            shapes = {"run": list(run_img.shape), "golden": list(golden_img.shape)}
            checks.append(check(f"golden-size:{name}", False, value=shapes, expect="same image size"))
            checks.append(check(f"golden:{name}", False, value={"mad": None, "frac": None}, expect=f"mad<={mad_max} frac<={frac_max}"))
            continue
        m = mad(run_img, golden_img)
        f = frac_changed(run_img, golden_img, thresh=frac_thresh)
        ok = m <= mad_max and f <= frac_max
        checks.append(check(f"golden:{name}", ok, value={"mad": m, "frac": f}, expect=f"mad<={mad_max} frac<={frac_max}"))
    return checks


def run_phase_checks(phase, run_dir):
    """Run broadcast_checks.<phase>.run(run_dir, report) if that module exists, else []."""
    report_path = os.path.join(run_dir, "report.json")
    report = {}
    if os.path.isfile(report_path):
        with open(report_path, "r", encoding="utf-8") as f:
            report = json.load(f)
    full_name = f"{_PKG}.{phase}"
    try:
        module = importlib.import_module(full_name)
    except ModuleNotFoundError as exc:
        if exc.name == full_name:
            return []
        raise
    return module.run(run_dir, report)
