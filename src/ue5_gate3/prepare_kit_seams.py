"""Draw how the kit is sewn: seams, stitched hems and cuffs, puckers beside them, and the ribbed collar.

The panel borders come from our own kit mesh (prepare_kit_drape.py --layout), so every seam sits where two panels
really meet.

  python src/ue5_gate3/prepare_kit_seams.py

Output: assets/generated/T_KitSeams.png, 2048 x 2048, linear. RG = normal slopes as 0.5 + slope / 2 (u right, v down),
B = shade (1 = none), A = hem and collar cloth (two layers, so it shines a little less and hangs stiffer).
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image
from scipy.ndimage import gaussian_filter, gaussian_filter1d
from scipy.spatial import cKDTree

from solve_kit_drape import DRAPE, ROOT, blender

OUT = ROOT / "assets" / "generated" / "T_KitSeams.png"
SIZE = 2048
PX_PER_CM = 124.0 / 24.0 * SIZE / 1024.0  # the 24 cm shirt number is 124 template pixels tall
COLLAR_RIBS = 132


def fill(tris: np.ndarray) -> np.ndarray:
    """Texels covered by some triangles (pixel coordinates)."""
    mask = np.zeros((SIZE, SIZE), bool)
    for p in tris:
        e1, e2 = p[1] - p[0], p[2] - p[0]
        det = e1[0] * e2[1] - e1[1] * e2[0]
        if abs(det) < 1e-6:
            continue
        x0, y0 = np.maximum(np.floor(p.min(0)).astype(int), 0)
        x1, y1 = np.minimum(np.ceil(p.max(0)).astype(int), SIZE - 1)
        gx, gy = np.meshgrid(np.arange(x0, x1 + 1), np.arange(y0, y1 + 1))
        dx, dy = gx + 0.5 - p[0, 0], gy + 0.5 - p[0, 1]
        b1, b2 = (dx * e2[1] - dy * e2[0]) / det, (dy * e1[0] - dx * e1[1]) / det
        mask[y0:y1 + 1, x0:x1 + 1] |= (b1 > -0.02) & (b2 > -0.02) & (b1 + b2 < 1.02)
    return mask


def islands(tri_v: np.ndarray, px: np.ndarray) -> np.ndarray:
    """One label per triangle: pieces of the layout that hang together."""
    keys = np.round(px * 4).astype(np.int64)
    ids = np.unique(np.concatenate([tri_v[..., None], keys], axis=2).reshape(-1, 3), axis=0, return_inverse=True)[1].reshape(-1, 3)
    label = np.arange(ids.max() + 1)
    while True:
        low = label[ids].min(1)
        new = label.copy()
        for k in range(3):
            np.minimum.at(new, ids[:, k], low)
        new = new[new]
        if (new == label).all():
            return label[ids[:, 0]]
        label = new


def border(tri_v: np.ndarray, px: np.ndarray, free_edges: set) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Points every half texel along the border of one island, with the length walked so far; split into free and sewn."""
    count: dict = {}
    for tv, tp in zip(tri_v, np.round(px, 1)):
        for i, j in ((0, 1), (1, 2), (2, 0)):
            a, b = (tv[i], *tp[i]), (tv[j], *tp[j])
            count.setdefault((min(a, b), max(a, b)), 0)
            count[(min(a, b), max(a, b))] += 1
    segments = [k for k, c in count.items() if c == 1 and np.hypot(k[0][1] - k[1][1], k[0][2] - k[1][2]) > 0.05]
    at: dict = {}
    for n, (a, b) in enumerate(segments):
        at.setdefault(a, []).append(n)
        at.setdefault(b, []).append(n)
    left, pts, walk, free = set(range(len(segments))), [], [], []
    length = 0.0
    while left:
        n = left.pop()
        here, there = segments[n]
        began, first = length, len(pts)
        while True:
            p, q = np.array(here[1:]), np.array(there[1:])
            size = np.hypot(*(q - p))
            t = np.arange(0.0, size, 0.5) / size
            pts.append(p + (q - p) * t[:, None])
            walk.append(length + t * size)
            free.append(np.full(len(t), (min(here[0], there[0]), max(here[0], there[0])) in free_edges))
            length += size
            follow = [m for m in at[there] if m in left]
            if not follow:
                break
            left.discard(follow[0])
            a, b = segments[follow[0]]
            here, there = (a, b) if a == there else (b, a)
        if length - began < 20 * PX_PER_CM:  # buttonholes and scraps, not a panel
            del pts[first:], walk[first:], free[first:]
    return np.concatenate(pts), np.concatenate(walk), np.concatenate(free)


def wobble(rng, length_px: float, wave_cm: float) -> np.ndarray:
    n = int(length_px) + 64
    w = gaussian_filter1d(rng.normal(size=n), wave_cm * PX_PER_CM / 4.0, mode="wrap")
    return w / w.std()


def main() -> None:
    blender("--variant", "male_bt2", "--layout")
    d = np.load(DRAPE / "male_bt2_layout.npz")
    rng = np.random.default_rng(27)
    height = np.zeros((SIZE, SIZE))
    shade = np.ones((SIZE, SIZE))
    double = np.zeros((SIZE, SIZE))
    used = np.zeros((SIZE, SIZE), int)
    slopes = np.zeros((SIZE, SIZE, 2))
    for part in ("jersey", "shorts"):
        tri_v, uv, collar = d[f"{part}_tri_v"], d[f"{part}_tri_uv"], d[f"{part}_collar"] > 0
        px = uv * [SIZE, -SIZE] + [0.0, SIZE]
        edges = np.sort(np.vstack([tri_v[:, [0, 1]], tri_v[:, [1, 2]], tri_v[:, [2, 0]]]), axis=1)
        uniq, count = np.unique(edges, axis=0, return_counts=True)
        free_edges = set(map(tuple, uniq[count == 1]))
        label = islands(tri_v, px)
        for piece in np.unique(label):
            m = (label == piece) & ~collar
            if m.sum() < 400:
                continue
            mask = fill(px[m])
            pts, walk, free = border(tri_v[m], px[m], free_edges)
            # The layout squeezes the top of the chest and back panels into one line each: a seam there would smear.
            row, squeezed = pts[:, 1] * 1024 / SIZE, np.abs(pts[:, 0] / SIZE - 0.5) < 0.15
            keep = ~(squeezed & ((np.abs(row - 538.0) < 2.5) | (np.abs(row - 655.0) < 2.5)))
            pts, walk, free = pts[keep], walk[keep], free[keep]
            ys, xs = np.nonzero(mask)
            texel = np.stack([xs, ys], 1) + 0.5
            h, dark, two = np.zeros(len(texel)), np.zeros(len(texel)), np.zeros(len(texel))
            for is_free in (False, True):
                use = free == is_free
                if use.sum() < 40:
                    continue
                dist, idx = cKDTree(pts[use]).query(texel, workers=-1)
                cm = dist / PX_PER_CM
                near_seam = np.clip((6.0 - cm) / 3.0, 0.0, 1.0)
                along = walk[use][idx]
                fine, broad = wobble(rng, walk.max(), 1.1)[along.astype(int)], wobble(rng, walk.max(), 2.6)[along.astype(int)]
                if is_free:  # turned-up hem: two layers up to a double row of stitches
                    h += 0.035 / (1.0 + np.exp(np.clip((cm - 2.1) / 0.05, -40, 40)))
                    for row in (1.75, 2.15):
                        dash = 0.55 + 0.45 * np.sin(along / PX_PER_CM * 2 * np.pi / 0.32)
                        h -= 0.030 * np.exp(-((cm - row) / 0.07) ** 2) * dash
                        dark += 0.22 * np.exp(-((cm - row) / 0.08) ** 2) * dash
                    h += (0.022 * fine + 0.016 * broad) * np.exp(-((cm - 1.6) / 1.1) ** 2) * near_seam
                    two = np.maximum(two, (cm < 2.2).astype(float))
                else:  # overlocked seam pressed flat, one row of stitches beside it
                    h -= 0.070 * np.exp(-(cm / 0.13) ** 2)
                    dark += 0.42 * np.exp(-(cm / 0.13) ** 2)
                    dash = 0.55 + 0.45 * np.sin(along / PX_PER_CM * 2 * np.pi / 0.32)
                    h -= 0.018 * np.exp(-((cm - 0.55) / 0.07) ** 2) * dash
                    dark += 0.12 * np.exp(-((cm - 0.55) / 0.08) ** 2) * dash
                    h += (0.020 * fine * np.exp(-cm / 0.9) + 0.030 * broad * np.exp(-cm / 2.0)) * np.minimum(cm / 0.25, 1.0) * near_seam
            piece_h = np.zeros((SIZE, SIZE))
            piece_h[ys, xs] = h
            # Slopes only from texels of this panel: fill the outside with the panel's own average first.
            w = gaussian_filter(mask.astype(float), 2.0)
            fillin = gaussian_filter(piece_h, 2.0) / np.maximum(w, 1e-3)
            piece_h = np.where(mask, piece_h, np.where(w > 1e-3, fillin, 0.0))
            gy, gx = np.gradient(piece_h, 1.0 / PX_PER_CM)
            near = w > 0.02
            fresh = near & ((used == 0) | (mask & (used == 1)))
            both = mask & (used == 2)  # shoulder: sleeve and back share these texels, so neither gets a line here
            slopes[fresh] = -np.stack([gx, gy], -1)[fresh]  # a rise to the right tilts the normal to the left
            s = np.ones((SIZE, SIZE))
            s[ys, xs] = 1.0 - np.minimum(dark, 0.6)
            shade[mask] = s[mask]
            double[ys, xs] = np.maximum(double[ys, xs], two)
            slopes[both] = 0.0
            shade[both] = 1.0
            used[near & (used == 0)] = 1
            used[mask] = 2
            print(f"[seams] {part} piece {piece}: {m.sum()} triangles, {(~free).sum() // 2} px sewn, {free.sum() // 2} px hemmed, {both.sum()} shared texels")
        if collar.any():  # ring in the middle of the layout: ribs run across the band
            mask = fill(px[collar])
            c = px[collar].reshape(-1, 2)
            mid = (c.min(0) + c.max(0)) / 2
            ys, xs = np.nonzero(mask)
            dx, dy = xs + 0.5 - mid[0], ys + 0.5 - mid[1]
            r, ang = np.hypot(dx, dy), np.arctan2(dy, dx)
            wave = ang * COLLAR_RIBS
            rib = 0.45 * np.cos(wave)
            t = (r - r.min()) / np.ptp(r)
            edge = np.exp(-((t - 0.92) / 0.07) ** 2)
            slopes[ys, xs] = np.stack([np.sin(ang), -np.cos(ang)], -1) * rib[:, None]  # minus the rise along the ring
            shade[ys, xs] = (0.93 + 0.07 * np.sin(wave)) * (1.0 - 0.35 * edge)
            double[ys, xs] = 1.0
    out = np.stack([0.5 + slopes[..., 0] / 2, 0.5 + slopes[..., 1] / 2, shade, double], -1)
    Image.fromarray((np.clip(out, 0, 1) * 255 + 0.5).astype(np.uint8), "RGBA").save(OUT)
    print(f"[seams] wrote {OUT}, slope p99 {np.percentile(np.abs(slopes[used == 2]), 99):.2f}")


if __name__ == "__main__":
    main()
