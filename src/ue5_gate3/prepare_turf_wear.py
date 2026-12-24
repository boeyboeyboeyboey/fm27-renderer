"""Draw the two pictures behind the wear on the pitch: where players run (T_TurfWearMask) and what bare soil looks like (T_TurfDirt).

    python src/ue5_gate3/prepare_turf_wear.py        writes both into assets/generated, build_turf_one_pass.py imports them

Both are our own noise, nothing in them comes from a game or a photo."""
from pathlib import Path

import numpy as np
from PIL import Image

from prepare_phase2b_surface_assets import GEN_DIR, _fbm_2d, _smoothstep

DIRT_SIZE = 1024
DIRT_TILE_CM, PATCH_TILE_CM = 1700.0, 3600.0       # how much pitch one copy covers, the same as in build_gate3_live_scene.py
# (width cm, how many times longer, weight). Soil has no direction, so its spots are as long as they are wide.
BLOTCHES = ((260.0, 1.0, 0.50), (120.0, 1.0, 0.60), (55.0, 1.0, 0.35))
CLODS = ((26.0, 1.0, 0.45), (13.0, 1.0, 0.60), (7.0, 1.0, 0.40))
TUFTS = ((50.0, 1.0, 0.50), (24.0, 1.0, 0.60), (11.0, 1.0, 0.45))
PATCHES = ((620.0, 1.3, 0.50), (260.0, 1.4, 0.55), (120.0, 1.4, 0.35), (55.0, 1.3, 0.18))


def field(tile_cm: float, parts, angle: float, rng: np.random.Generator, size: int = DIRT_SIZE) -> np.ndarray:
    """Noise that repeats without a seam. Mean 0, spread 1, spots of the given sizes, drawn out along the angle (radians)."""
    f = np.fft.fftfreq(size, tile_cm / size)
    fy, fx = np.meshgrid(f, f, indexing="ij")
    along = fx * np.cos(angle) + fy * np.sin(angle)
    across = fy * np.cos(angle) - fx * np.sin(angle)
    out = np.zeros((size, size))
    for width, stretch, weight in parts:
        r2 = (along * width * stretch) ** 2 + (across * width) ** 2
        part = np.fft.ifft2(np.fft.fft2(rng.standard_normal((size, size))) * r2 * np.exp(-3.2 * r2)).real
        out += weight * part / part.std()
    return out / out.std()


def pack(q: np.ndarray) -> np.ndarray:
    return np.clip(np.round((0.5 + q / 6.0) * 255.0), 0, 255).astype(np.uint8)


def dirt_picture() -> np.ndarray:
    """R: blotches, dark to light. G: clods. B: tufts of grass at the edge of the soil. A: where the wear breaks up into patches."""
    fields = ((DIRT_TILE_CM, BLOTCHES, 30), (DIRT_TILE_CM, CLODS, 40), (DIRT_TILE_CM, TUFTS, 61), (PATCH_TILE_CM, PATCHES, 5))
    return np.stack([pack(field(tile, parts, 0.6, np.random.default_rng(seed))) for tile, parts, seed in fields], axis=-1)


def where_they_run(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """0 to 1, centimetres from the middle of the pitch. Goalmouth, penalty spot and box, centre circle, wings, the assistants' runs."""
    goal = 5250.0 - np.abs(x)
    spot = lambda u, v, a, b, much: much * np.exp(-((u / a) ** 2) - ((v / b) ** 2))
    band = lambda v, a: np.exp(-((v / a) ** 2))
    run = _smoothstep(-300.0, 500.0, x * np.sign(y)) * (1.0 - _smoothstep(4700.0, 5250.0, np.abs(x)))      # each assistant has half a line
    parts = (spot(goal - 230.0, y, 330.0, 430.0, 1.0), spot(goal - 1080.0, y, 450.0, 560.0, 0.90), spot(goal - 1400.0, y, 1100.0, 1700.0, 0.62),
             spot(x, y, 330.0, 330.0, 0.80), spot(x, y, 1250.0, 1250.0, 0.62), spot(x, y, 3300.0, 2000.0, 0.40),
             0.36 * band(np.abs(y) - 2780.0, 520.0) * (1.0 - _smoothstep(2500.0, 4900.0, np.abs(x))),
             0.62 * band(np.abs(y) - 3490.0, 75.0) * run,
             0.66 * band(y + 3730.0, 110.0) * band(np.abs(x) - 1100.0, 560.0),       # in front of the two benches
             spot(np.abs(x) - 5230.0, np.abs(y) - 3380.0, 190.0, 190.0, 0.62))
    return sum(np.clip(p, 0.0, 1.0) ** 3.0 for p in parts) ** (1.0 / 3.0)


def mask_picture(width: int = 1024, height: int = 512) -> np.ndarray:
    """R: where they run. G: where grass turns yellow on a poor pitch. B, A: puddles and bare ground's tone, as in T_Pitch_HotspotWear.
    The patches of the dirt picture break R up, at another place in every match (WearHere in build_gate3_live_scene.py)."""
    old = np.asarray(Image.open(GEN_DIR / "T_Pitch_HotspotWear.png").convert("RGBA").resize((width, height), Image.BOX))
    rng = np.random.default_rng(20261214)
    macro, detail, patch = _fbm_2d(height, width, 6, 10, 4, rng), _fbm_2d(height, width, 24, 40, 3, rng), _fbm_2d(height, width, 10, 16, 4, rng)
    x = np.linspace(-5300.0, 5300.0, width)[None, :]
    x = x + ((macro - 0.5) * 900.0 + (detail - 0.5) * 220.0) * (1.0 - _smoothstep(3900.0, 4900.0, np.abs(x)))
    y = np.linspace(-3950.0, 3950.0, height)[:, None] + (patch - 0.5) * 900.0 + (detail[:, ::-1] - 0.5) * 220.0
    inside = np.abs(np.linspace(-3950.0, 3950.0, height))[:, None] < 3440.0
    straight = where_they_run(np.linspace(-5300.0, 5300.0, width)[None, :], np.linspace(-3950.0, 3950.0, height)[:, None])
    run = np.where(inside, where_they_run(x, y), straight) * (0.72 + 0.56 * detail)
    run = np.clip(np.maximum(run, 0.05 + 0.30 * (macro * 0.55 + patch * 0.45) * (0.65 + 0.70 * detail)), 0.0, 1.0)
    yellow = np.clip(np.maximum(run * 0.80, patch * 0.72 + detail * 0.24), 0.0, 1.0)
    return np.dstack([np.round(run * 255.0).astype(np.uint8), np.round(yellow * 255.0).astype(np.uint8), old[..., 2], old[..., 3]])


if __name__ == "__main__":
    for name, picture in (("T_TurfDirt", dirt_picture()), ("T_TurfWearMask", mask_picture())):
        Image.fromarray(picture, "RGBA").save(GEN_DIR / f"{name}.png")
        print(name, picture.shape, "mean", picture.reshape(-1, 4).mean(0).round(1), "spread", picture.reshape(-1, 4).std(0).round(1))
