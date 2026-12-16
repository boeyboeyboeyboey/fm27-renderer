"""Make the knit of a football shirt: fine vertical ribs of loops with staggered breathing holes. One tile is 1 cm.

Until 16 Dec 2026 the kit used ambientCG Fabric048 here, which is a quilted blanket.

  python src/ue5_gate3/prepare_kit_knit.py

Output: assets/generated/T_KitKnit.png, linear. RG = normal slopes as 0.5 + slope / 2 (u right, v down), B = shade
(1 = none), A = height.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image
from scipy.ndimage import gaussian_filter

OUT = Path(__file__).resolve().parents[2] / "assets" / "generated" / "T_KitKnit.png"
SIZE = 512
RIBS = 14      # columns of loops per centimetre
ROWS = 20      # loops per centimetre along a column
HOLES = 4      # breathing holes per centimetre, every second row shifted


def main() -> None:
    y, x = (np.mgrid[0:SIZE, 0:SIZE] + 0.5) / SIZE
    rng = np.random.default_rng(27)
    sway = gaussian_filter(rng.normal(size=(SIZE, SIZE)), 14, mode="wrap")
    sway *= 0.10 / np.abs(sway).max()
    # Loops: each column is a row of V shapes.
    col = x * RIBS + sway
    across = (col % 1.0) - 0.5
    loop = np.cos((y * ROWS + np.abs(across) * 1.3) * 2 * np.pi)
    thread = np.cos(across * 2 * np.pi)
    height = 0.0040 * thread + 0.0022 * loop * (0.6 + 0.4 * thread)  # centimetres
    row = np.floor(y * HOLES * 2)
    hx = ((x * HOLES + 0.5 * (row % 2)) % 1.0 - 0.5) / HOLES
    hy = ((y * HOLES * 2) % 1.0 - 0.5) / (HOLES * 2)
    hole = np.exp(-((hx / 0.030) ** 2 + (hy / 0.036) ** 2) ** 1.5)
    height -= 0.014 * hole
    height = gaussian_filter(height, 1.5, mode="wrap")
    gy = (np.roll(height, -1, 0) - np.roll(height, 1, 0)) * SIZE / 2
    gx = (np.roll(height, -1, 1) - np.roll(height, 1, 1)) * SIZE / 2
    shade = 1.0 - 0.55 * gaussian_filter(hole, 2, mode="wrap") - 0.10 * (0.5 - 0.5 * thread)
    up = (height - height.min()) / np.ptp(height)
    out = np.stack([0.5 - gx / 2, 0.5 - gy / 2, shade, up], -1)
    Image.fromarray((np.clip(out, 0, 1) * 255 + 0.5).astype(np.uint8), "RGBA").save(OUT)
    print(f"[knit] wrote {OUT.name}: slope p95 {np.percentile(np.abs(gx), 95):.2f}, mean shade {shade.mean():.2f}")


if __name__ == "__main__":
    main()
