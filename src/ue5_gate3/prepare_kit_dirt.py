"""Draw T_KitDirt, the print that grass and soil leave on a kit and on skin.

    python src/ue5_gate3/prepare_kit_dirt.py        writes it into assets/generated, build_kit_cloth.py imports it

A worked example of what happens on the pitch: cloth is pressed on the ground and dragged over it. Every grain and blade under it draws a
scratch, thousands of them on top of each other. Where the cloth lay in a crease it stays clean. Nothing in it comes from a photo or a game.

Every channel says how hard a point has to be pressed before it takes dirt (0 = first, 1 = last, every value equally often), so the material
only compares it with the pressure there. One copy is TILE_CM wide and repeats without a seam.
    R  dragged: scratches along v      G  pressed: grains and short smears in every direction
    B  splashed: drops, in the order in which they land      A  soft patches, for the grass juice and the wet around a mark
"""
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage

from prepare_phase2b_surface_assets import GEN_DIR
from prepare_turf_wear import field

TILE_CM = 48.0          # the same as DIRT_TILE_CM in build_gate3_live_scene.py
SIZE = 1024
FINE = 2 * SIZE         # drawn twice as large
PX = FINE / TILE_CM     # pixels per centimetre while drawing


def rank(a: np.ndarray) -> np.ndarray:
    """0 for the largest value, 1 for the smallest, every value in between equally often"""
    order = np.empty(a.size)
    order[np.argsort(-a, axis=None)] = np.linspace(0.0, 1.0, a.size)
    return order.reshape(a.shape)


def scratches(rng: np.random.Generator, count: int, width_cm, length_cm, spread: float, layers: int = 24, bend: float = 0.05) -> np.ndarray:
    """Thin strokes along y that begin sharply and run out. width_cm and length_cm: (middle, how far they vary)."""
    out = np.zeros((FINE, FINE), np.float32)
    for _ in range(layers):
        n = count // layers
        canvas = Image.new("L", (FINE, FINE))
        draw = ImageDraw.Draw(canvas)
        width = width_cm[0] * np.exp(rng.normal(0, width_cm[1], n)) * PX * 0.5
        length = length_cm[0] * np.exp(rng.normal(0, length_cm[1], n)) * PX
        angle = rng.normal(0, spread, n)
        x, y = rng.uniform(0, FINE, (2, n))
        strength = np.clip(rng.lognormal(4.4, 0.55, n), 12, 255).astype(int)
        for i in np.argsort(strength):
            t = np.linspace(0, 1, 5)
            curve = bend * length[i] * rng.normal() * t * t
            cx = x[i] + np.sin(angle[i]) * length[i] * t + curve
            cy = y[i] + np.cos(angle[i]) * length[i] * t
            half = np.maximum(width[i] * np.array([0.75, 1.0, 0.8, 0.45, 0.05]), 0.35)
            for ox in (0, FINE, -FINE) if cx.min() < 60 or cx.max() > FINE - 60 else (0,):
                for oy in (0, -FINE) if cy.max() > FINE else (0, FINE) if cy.min() < 0 else (0,):
                    draw.polygon([*zip(cx + half + ox, cy + oy), *zip((cx - half + ox)[::-1], (cy + oy)[::-1])], fill=int(strength[i]))
        out += np.asarray(canvas, np.float32)
    return out / out.std()


def creases(rng: np.random.Generator, lines) -> np.ndarray:
    """1 = pressed on the ground, 0 = in the fold. lines: (turns across x, turns along y, place, half width in cm)"""
    y, x = np.mgrid[0:FINE, 0:FINE] / FINE
    keep = np.ones((FINE, FINE), np.float32)
    big = lambda w: np.kron(field(TILE_CM, ((w, 1.0, 1.0),), 0.0, rng, FINE // 8), np.ones((8, 8)))
    for a, b, place, half in lines:
        wave = ndimage.gaussian_filter(big(17.0), 9, mode="wrap") * 0.035 + ndimage.gaussian_filter(big(6.0), 6, mode="wrap") * 0.008
        d = ((a * x + b * y + wave - place + 0.5) % 1.0 - 0.5) / np.hypot(a, b) * TILE_CM      # cm from the fold, one side sharp, one soft
        there = np.clip(0.5 + 1.1 * ndimage.gaussian_filter(big(14.0), 8, mode="wrap"), 0.0, 1.0)      # a fold does not run through
        wide = half * (0.35 + there)
        keep *= 1.0 - there * np.where(d > 0, np.exp(-(d / wide) ** 4), np.exp(-(d / (wide * 0.35)) ** 2))
    return keep


def drops(rng: np.random.Generator) -> np.ndarray:
    """The order in which drops land. Most are as small as a pinhead, few as large as a thumbnail, and a fast one is longer than wide."""
    n = 5200
    radius = np.minimum(0.055 * np.exp(rng.normal(0, 0.62, n)), 0.55) * PX
    canvas = Image.new("F", (FINE, FINE), 1.0)
    draw = ImageDraw.Draw(canvas)
    order = np.linspace(0.0, 0.97, n)
    for i in range(n - 1, -1, -1):          # the first to land is drawn last and stays on top
        x, y = rng.uniform(0, FINE, 2)
        angle, stretch = rng.normal(0, 0.45), 1.0 + rng.gamma(1.4, 0.45)
        t = np.linspace(0, 2 * np.pi, 14, endpoint=False)
        r = radius[i] * (1.0 + 0.16 * np.sin(2 * t + rng.uniform(0, 6)) + 0.10 * np.sin(3 * t + rng.uniform(0, 6)))
        px, py = r * np.cos(t), r * np.sin(t) * stretch
        px, py = px * np.cos(angle) - py * np.sin(angle) + x, px * np.sin(angle) + py * np.cos(angle) + y
        for ox in (0, FINE, -FINE):
            for oy in (0, FINE, -FINE):
                if -60 < x + ox < FINE + 60 and -60 < y + oy < FINE + 60:
                    draw.polygon([*zip(px + ox, py + oy)], fill=float(order[i]))
    return np.asarray(canvas)


def small(a: np.ndarray) -> np.ndarray:
    return a.reshape(SIZE, 2, SIZE, 2).mean((1, 3))


def picture() -> np.ndarray:
    rng = np.random.default_rng(927)
    unit = lambda a: (a - a.mean()) / a.std()
    knit = field(TILE_CM, ((0.14, 1.0, 1.0),), 0.0, rng, FINE)
    # dragged: hair-thin scratches of the blades, broader ones of soil, and the soft smear between them
    fine = unit(scratches(rng, 30000, (0.045, 0.50), (3.0, 0.60), 0.08))
    broad = unit(scratches(rng, 4600, (0.19, 0.55), (4.6, 0.50), 0.07))
    smear = field(TILE_CM, ((1.8, 3.5, 0.8), (0.7, 5.0, 0.6)), np.pi / 2, rng, FINE)
    patch = field(TILE_CM, ((13.0, 1.5, 1.0), (5.0, 1.8, 0.5)), np.pi / 2, rng, FINE)
    folds = creases(rng, ((1, 1, 0.18, 0.55), (1, -2, 0.62, 0.40), (2, 1, 0.35, 0.32), (-1, 2, 0.85, 0.45), (3, 1, 0.05, 0.22)))
    dragged = 0.62 * fine + 0.55 * broad + 0.60 * smear + 0.80 * patch + 0.22 * knit - 3.4 * (1.0 - folds)
    # pressed: grains in clumps, each dragged a few millimetres
    grain = unit(sum(scratches(np.random.default_rng(40 + k), 9000, (0.07, 0.55), (0.45, 0.6), 0.5 * np.pi, 6) for k in range(2)))
    crumbs = unit(scratches(rng, 5200, (0.20, 0.5), (0.55, 0.5), 0.5 * np.pi, 8))
    clumps = field(TILE_CM, ((9.0, 1.0, 1.0), (3.4, 1.0, 0.8), (1.3, 1.0, 0.5)), 0.0, rng, FINE)
    folds2 = creases(rng, ((1, 2, 0.4, 0.45), (2, -1, 0.1, 0.35), (-1, 3, 0.7, 0.25)))
    pressed = 0.60 * grain + 0.45 * crumbs + 0.95 * clumps + 0.25 * knit - 3.0 * (1.0 - folds2)
    soft = field(TILE_CM, ((15.0, 1.0, 1.0), (6.0, 1.0, 0.45), (2.2, 1.0, 0.2)), 0.0, rng, FINE)
    out = np.stack([rank(small(dragged)), rank(small(pressed)), small(drops(rng)), rank(small(soft))], -1)
    return np.clip(np.round(out * 255.0), 0, 255).astype(np.uint8)


if __name__ == "__main__":
    GEN_DIR.mkdir(parents=True, exist_ok=True)
    pixels = picture()
    Image.fromarray(pixels, "RGBA").save(GEN_DIR / "T_KitDirt.png")
    print("T_KitDirt", pixels.shape, [round(float((pixels[..., c] < 128).mean()), 3) for c in range(4)])
