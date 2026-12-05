"""Paint the eye texture used by the Eyes slot (EyeUV layer).

Writes a 1024x1024 sRGB PNG, centred on the eye. Radii are in UV units from the centre (UV 0.5, 0.5):
  r < 0.067          pupil (0.02, 0.02, 0.02)
  0.067 .. 0.19      iris (0.32, 0.18, 0.08) with fine radial streaks and slightly darker towards the pupil
  0.19 .. 0.205      limbal ring (0.08, 0.06, 0.05), softened over 0.01 on each side
  above 0.205        sclera (0.90, 0.87, 0.84), fading to (0.80, 0.70, 0.66) at r 0.5
Pupil edge is antialiased with a smoothstep over 0.004. Colours are written as sRGB values without conversion.
Output is deterministic (seeded numpy RNG).

Usage: python make_painted_eye_texture.py [out_png]
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
from PIL import Image

SIZE = 1024
SEED = 1305
STREAK_SECTORS = 180
PUPIL_R = 0.067
IRIS_R = 0.19
LIMBAL_R = 0.205
LIMBAL_SOFT = 0.01
PUPIL_AA = 0.004

PUPIL_RGB = np.array([0.02, 0.02, 0.02])
IRIS_RGB = np.array([0.32, 0.18, 0.08])
LIMBAL_RGB = np.array([0.08, 0.06, 0.05])
SCLERA_RGB = np.array([0.90, 0.87, 0.84])
SCLERA_EDGE_RGB = np.array([0.80, 0.70, 0.66])

DEFAULT_OUT = Path(__file__).resolve().parents[2] / "recordings" / "ue5" / "qa_stage_b3_phase1" / "round13_eyes" / "T_FM27_EyePainted_D.png"


def smoothstep(e0: float, e1: float, x: np.ndarray) -> np.ndarray:
    t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def streak_table(rng: np.random.Generator) -> np.ndarray:
    """Per-sector multiplier 0.8..1.15, smoothed around the circle (3-tap, applied twice)."""
    raw = rng.uniform(0.8, 1.15, STREAK_SECTORS)
    for _ in range(2):
        raw = (np.roll(raw, 1) + 2.0 * raw + np.roll(raw, -1)) / 4.0
    return raw


def paint() -> np.ndarray:
    rng = np.random.default_rng(SEED)
    table = streak_table(rng)

    idx = (np.arange(SIZE) + 0.5) / SIZE
    u, v = np.meshgrid(idx, 1.0 - idx)  # row 0 is the top of the PNG (v = 1 in UE space)
    du, dv = u - 0.5, v - 0.5
    r = np.sqrt(du * du + dv * dv)
    theta = np.arctan2(dv, du) % (2.0 * np.pi)

    # Angular streak factor, linearly interpolated between sector values so there are no steps.
    pos = theta / (2.0 * np.pi) * STREAK_SECTORS
    i0 = np.floor(pos).astype(int) % STREAK_SECTORS
    i1 = (i0 + 1) % STREAK_SECTORS
    f = pos - np.floor(pos)
    streak = table[i0] * (1.0 - f) + table[i1] * f

    # Iris: darker towards the pupil, then streaked.
    iris_t = np.clip((r - PUPIL_R) / (IRIS_R - PUPIL_R), 0.0, 1.0)
    darken = 0.85 + 0.15 * iris_t
    iris = IRIS_RGB[None, None, :] * (streak * darken)[..., None]

    # Limbal ring: inner blend around IRIS_R, outer blend around LIMBAL_R, each LIMBAL_SOFT wide.
    half = LIMBAL_SOFT / 2.0
    in_w = smoothstep(IRIS_R - half, IRIS_R + half, r)
    out_w = 1.0 - smoothstep(LIMBAL_R - half, LIMBAL_R + half, r)
    limbal_w = (in_w * out_w)[..., None]

    # Sclera: from the outer limbal edge to r 0.5, fading to the far colour.
    sclera_w = smoothstep(LIMBAL_R - half, LIMBAL_R + half, r)[..., None]
    fade = np.clip((r - LIMBAL_R) / (0.5 - LIMBAL_R), 0.0, 1.0)[..., None]
    sclera = SCLERA_RGB[None, None, :] * (1.0 - fade) + SCLERA_EDGE_RGB[None, None, :] * fade

    # Pupil: antialiased edge over PUPIL_AA into the iris colour.
    pupil_w = (1.0 - smoothstep(PUPIL_R - PUPIL_AA, PUPIL_R + PUPIL_AA, r))[..., None]

    rgb = sclera * sclera_w
    inside = 1.0 - sclera_w
    rgb = rgb + iris * inside
    rgb = rgb * (1.0 - limbal_w) + LIMBAL_RGB[None, None, :] * limbal_w
    rgb = rgb * (1.0 - pupil_w) + PUPIL_RGB[None, None, :] * pupil_w
    return np.clip(rgb, 0.0, 1.0)


def main() -> None:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_OUT
    out.parent.mkdir(parents=True, exist_ok=True)
    rgb8 = np.round(paint() * 255.0).astype(np.uint8)
    Image.fromarray(rgb8, mode="RGB").save(out, format="PNG")
    print(f"wrote {out} size {SIZE}x{SIZE} sRGB, mean {rgb8.reshape(-1, 3).mean(axis=0).round(1).tolist()}")


if __name__ == "__main__":
    main()
