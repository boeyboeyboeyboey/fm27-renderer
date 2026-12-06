"""Metrics and contact sheets for the stadium lighting QA renders (system Python, numpy + Pillow).

Reads recordings/ue5/qa_lighting_stands/<tag>/<stadium>_<mode>_<A|B>.png written by
verify_stadium_lighting.py and writes report.json, metrics.csv and two JPEG contact sheets.

Regions: view B dark_frac / p10 / median use the bottom 60% of the frame (stand area below the
roofline; sky pixels are excluded). Whole-frame values are kept as dark_frac_full / median_full.
View A dark_frac uses the top 45%; pitch_median uses the bottom 50%.

Usage: python stadium_lighting_metrics.py [tag] [--compare baseline_tag]
  tag defaults to the FM27_QA_TAG env var, else "baseline".
  --compare also writes <tag>_compare_stands.jpg / <tag>_compare_broadcast.jpg (baseline tile above
  tag tile; modes missing from the baseline show the new tile only) and prints a metrics table
  with pass/fail against the stage criteria.
"""

from __future__ import annotations

import csv
import json
import os
from pathlib import Path
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[2]
STADIUM_IDS = ["5114336", "676", "5110660", "100076"]
ORIGINAL_MODES = ["day_clear", "day_overcast", "golden_clear", "night_clear"]
# Known modes in sheet column order. Sheets and tables use only the modes present in the tag's renders.
MODES = ORIGINAL_MODES + ["golden_rain", "night_heavy_rain",
                          "night_overcast", "night_rain", "night_snow", "golden_overcast", "golden_snow"]
DARK_Y = 0.04
A_TOP_FRACTION = 0.45
A_PITCH_FRACTION = 0.50  # bottom half of view A, used as the pitch look guard
B_STAND_FRACTION = 0.60  # bottom 60% of view B = stand area below the roofline
TILE_W, TILE_H = 320, 180
LABEL_H = 22
JPEG_QUALITY = 85
MAX_SHEET_BYTES = 500 * 1024
DARK_LIMITS = {"day_clear": 0.02, "golden_clear": 0.02, "night_clear": 0.05, "night_heavy_rain": 0.05, "golden_rain": 0.03}


def luma(arr: np.ndarray) -> np.ndarray:
    return 0.2126 * arr[..., 0] + 0.7152 * arr[..., 1] + 0.0722 * arr[..., 2]


def load(path: Path) -> np.ndarray:
    return np.asarray(Image.open(path).convert("RGB"), dtype=np.float64) / 255.0


def metrics_for(path: Path, view: str) -> dict:
    arr = load(path)
    h = arr.shape[0]
    full = luma(arr).ravel()
    if view == "A":
        region = luma(arr[: int(round(h * A_TOP_FRACTION))]).ravel()
        pitch = round(float(np.median(luma(arr[int(round(h * (1.0 - A_PITCH_FRACTION))):]))), 4)
    else:
        region = luma(arr[int(round(h * (1.0 - B_STAND_FRACTION))):]).ravel()
        pitch = ""
    return {
        "dark_frac": round(float(np.mean(region < DARK_Y)), 4),
        "p10": round(float(np.percentile(region, 10)), 4),
        "median": round(float(np.median(region)), 4),
        "pitch_median": pitch,
        "dark_frac_full": round(float(np.mean(full < DARK_Y)), 4),
        "median_full": round(float(np.median(full)), 4),
    }


def load_font(size: int) -> ImageFont.ImageFont:
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def present_modes(rows: list[dict]) -> list[str]:
    seen = {r["mode"] for r in rows}
    return [m for m in MODES if m in seen]


def collect(out_dir: Path) -> list[dict]:
    rows: list[dict] = []
    for stadium in STADIUM_IDS:
        for mode in MODES:
            for view in ("A", "B"):
                file_name = f"{stadium}_{mode}_{view}.png"
                path = out_dir / file_name
                if not path.exists():
                    continue
                rows.append({
                    "stadium": stadium, "mode": mode, "view": view,
                    "region": f"top_{int(A_TOP_FRACTION * 100)}pct" if view == "A" else f"bottom_{int(B_STAND_FRACTION * 100)}pct",
                    "file": file_name, **metrics_for(path, view),
                })
    if not rows:
        raise FileNotFoundError(out_dir)
    return rows


def save_jpeg(sheet: Image.Image, out_path: Path) -> int:
    quality = JPEG_QUALITY
    while True:
        sheet.save(out_path, "JPEG", quality=quality, optimize=True)
        if out_path.stat().st_size <= MAX_SHEET_BYTES or quality <= 30:
            return quality
        quality -= 5


def build_sheet(out_dir: Path, view: str, rows: list[dict], out_name: str,
                base_dir: Path | None = None, base_rows: list[dict] | None = None) -> int:
    """Per stadium row: baseline tile on top (when given and available), new tile below."""
    paired = base_dir is not None
    cell_h = (2 if paired else 1) * (TILE_H + LABEL_H)
    modes = present_modes(rows)
    sheet = Image.new("RGB", (len(modes) * TILE_W, len(STADIUM_IDS) * cell_h), (32, 32, 32))
    draw = ImageDraw.Draw(sheet)
    font = load_font(14)
    new_l = {(r["stadium"], r["mode"]): r for r in rows if r["view"] == view}
    base_l = {(r["stadium"], r["mode"]): r for r in (base_rows or []) if r["view"] == view}
    for ri, stadium in enumerate(STADIUM_IDS):
        for ci, mode in enumerate(modes):
            layers = []
            if paired:
                layers.append(("base", base_dir, base_l.get((stadium, mode))))
            layers.append(("new" if paired else "", out_dir, new_l.get((stadium, mode))))
            for k, (name, src, r) in enumerate(layers):
                x, y = ci * TILE_W, ri * cell_h + k * (TILE_H + LABEL_H)
                if r is None:
                    draw.text((x + 4, y + 4), f"{name} {stadium} {mode} (no baseline)", fill=(150, 150, 150), font=font)
                    continue
                tile = Image.open(src / r["file"]).convert("RGB").resize((TILE_W, TILE_H), Image.LANCZOS)
                sheet.paste(tile, (x, y + LABEL_H))
                draw.text((x + 4, y + 4), f"{name} {stadium} {mode} dark={r['dark_frac'] * 100:.1f}%".strip(), fill=(255, 255, 255), font=font)
    return save_jpeg(sheet, out_dir / out_name)


def compare_table(base_rows: list[dict], rows: list[dict]) -> None:
    bl = {(r["stadium"], r["mode"], r["view"]): r for r in base_rows}
    nw = {(r["stadium"], r["mode"], r["view"]): r for r in rows}
    print("stadium mode | B(bottom60) dark base->new | B median base->new | B dark full-frame new | A top dark base->new | A pitch median base->new (pct)")
    fails: list[str] = []
    for st in STADIUM_IDS:
        for mo in present_modes(rows):
            b1, a1 = nw.get((st, mo, "B")), nw.get((st, mo, "A"))
            if b1 is None or a1 is None:
                continue
            b0, a0 = bl.get((st, mo, "B")), bl.get((st, mo, "A"))
            if b0 and a0:
                dp = (a1["pitch_median"] / a0["pitch_median"] - 1.0) * 100.0
                print(f"{st:8s} {mo:16s} | {b0['dark_frac']:.3f}->{b1['dark_frac']:.3f} | {b0['median']:.3f}->{b1['median']:.3f} | {b1['dark_frac_full']:.3f} | "
                      f"{a0['dark_frac']:.3f}->{a1['dark_frac']:.3f} | {a0['pitch_median']:.3f}->{a1['pitch_median']:.3f} ({dp:+.1f}%)")
                if abs(dp) > 10.0:
                    fails.append(f"{st} {mo}: A pitch median {dp:+.1f}% vs baseline (limit +/-10%)")
                if mo == "day_overcast" and (abs(b1["median"] / b0["median"] - 1) > 0.01 or abs(b1["dark_frac"] - b0["dark_frac"]) > 0.005):
                    fails.append(f"{st} {mo}: changed vs baseline")
            else:
                print(f"{st:8s} {mo:16s} | abs {b1['dark_frac']:.3f} | median {b1['median']:.3f} | {b1['dark_frac_full']:.3f} | "
                      f"{a1['dark_frac']:.3f} | pitch {a1['pitch_median']:.3f}")
            lim = DARK_LIMITS.get(mo)
            if lim is not None and b1["dark_frac"] > lim:
                fails.append(f"{st} {mo}: B dark_frac {b1['dark_frac']:.3f} > {lim}")
    print("FAILS:" if fails else "ALL CRITERIA MET")
    for f in fails:
        print("  " + f)


def main() -> None:
    args = sys.argv[1:]
    compare_tag = None
    if "--compare" in args:
        k = args.index("--compare")
        compare_tag = args[k + 1]
        del args[k:k + 2]
    tag = args[0] if args else os.environ.get("FM27_QA_TAG", "baseline")
    root = ROOT / "recordings" / "ue5" / "qa_lighting_stands"
    out_dir = root / tag
    rows = collect(out_dir)
    report = {
        "tag": tag,
        "dark_threshold_Y": DARK_Y,
        "luma": "Y = 0.2126R + 0.7152G + 0.0722B on sRGB-encoded 0-1 values",
        "regions": "view B dark_frac/p10/median = bottom 60% of frame; *_full = whole frame; view A dark_frac = top 45%, pitch_median = bottom 50%",
        "entries": rows,
    }
    (out_dir / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    with (out_dir / "metrics.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    q_b = build_sheet(out_dir, "B", rows, f"{tag}_stands_sheet.jpg")
    q_a = build_sheet(out_dir, "A", rows, f"{tag}_broadcast_sheet.jpg")
    print(f"entries={len(rows)} stands_quality={q_b} broadcast_quality={q_a} out={out_dir}")
    if compare_tag:
        base_dir = root / compare_tag
        base_rows = collect(base_dir)
        qc_b = build_sheet(out_dir, "B", rows, f"{tag}_compare_stands.jpg", base_dir, base_rows)
        qc_a = build_sheet(out_dir, "A", rows, f"{tag}_compare_broadcast.jpg", base_dir, base_rows)
        print(f"compare sheets quality stands={qc_b} broadcast={qc_a}")
        compare_table(base_rows, rows)


if __name__ == "__main__":
    main()
