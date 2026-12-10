"""Paint the RealFaces eyeball texture (T_FM27_RealFaceEye_D) for SM_FM27_RealFaceEye.

The eyeball mesh is front-projected over a 3.0 cm span (UV_SPAN_CM, make_realface_eye_mesh.py) and drawn
at scale radius_cm / 1.3684 (FM27LiveBridgeActor), so sizes below are given in displayed cm for the side
files' radius (DISPLAY_RADIUS_CM) and converted to UV units.

Compared with T_FM27_EyePainted_D (make_painted_eye_texture.py, used by the MetaHuman body eyes):
  - iris 1.00 cm wide, pupil 0.25 cm (10 Dec 2026, user: the dark part looked too big). Measured on renders and on a
    frontal reference photo: iris / opening width 0.57 at 1.2 cm vs 0.37-0.46 for real eyes (published iris 11.71 mm,
    opening 25.6-31 mm); PES openings are narrower than real, so a true-size iris reads too big. Centre raised so the
    upper lid covers the iris top by 1-2 mm, as in real eyes;
  - sclera darker and warmer, darkened towards the ball edge and under the upper lid (no lid shadow
    reaches the ball otherwise, so a flat white sclera reads as a stare).
Writes a 1024x1024 sRGB PNG. Deterministic (seeded numpy RNG).

Usage: python -I make_realface_eye_texture.py [out_png]
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
from PIL import Image

SIZE = 1024
SEED = 1305
STREAK_SECTORS = 180

UV_SPAN_CM = 3.0
NATIVE_RADIUS_CM = 1.3684
DISPLAY_RADIUS_CM = 1.2
CM_TO_UV = 1.0 / (UV_SPAN_CM * DISPLAY_RADIUS_CM / NATIVE_RADIUS_CM)  # displayed cm -> UV units

IRIS_DIAM_CM = 1.00
PUPIL_DIAM_CM = 0.25
IRIS_RAISE_CM = 0.12  # iris centre above the ball centre (UV v up)
LIMBAL_CM = 0.025  # dark ring width outside the iris
SOFT_CM = 0.025

PUPIL_RGB = np.array([0.02, 0.02, 0.02])
IRIS_RGB = np.array([0.42, 0.27, 0.15])
IRIS_OUTER_RGB = np.array([0.28, 0.17, 0.09])
LIMBAL_RGB = np.array([0.15, 0.11, 0.08])
SCLERA_RGB = np.array([0.77, 0.72, 0.65])
SCLERA_EDGE_RGB = np.array([0.62, 0.50, 0.46])

# Shading baked into the sclera and iris (multipliers), in displayed cm from the ball centre.
EDGE_DARK_FROM_CM, EDGE_DARK_TO_CM, EDGE_DARK = 0.6, 1.2, 0.35  # towards the ball silhouette
LID_SHADOW_FROM_CM, LID_SHADOW_TO_CM, LID_SHADOW = 0.20, 0.62, 0.45  # under the upper lid (v above centre)
LOWER_SHADOW_FROM_CM, LOWER_SHADOW_TO_CM, LOWER_SHADOW = 0.35, 0.70, 0.20

DEFAULT_OUT = Path(__file__).resolve().parents[2] / "downloads" / "stage_b_assets" / "T_FM27_RealFaceEye_D.png"


def smoothstep(e0: float, e1: float, x: np.ndarray) -> np.ndarray:
    t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def streak_table(rng: np.random.Generator) -> np.ndarray:
    """Per-sector multiplier 0.75..1.2, smoothed around the circle (3-tap, applied twice)."""
    raw = rng.uniform(0.75, 1.2, STREAK_SECTORS)
    for _ in range(2):
        raw = (np.roll(raw, 1) + 2.0 * raw + np.roll(raw, -1)) / 4.0
    return raw


def paint() -> np.ndarray:
    rng = np.random.default_rng(SEED)
    table = streak_table(rng)

    idx = (np.arange(SIZE) + 0.5) / SIZE
    u, v = np.meshgrid(idx, 1.0 - idx)  # row 0 is the top of the PNG (v = 1, up on the eye)
    # Displayed cm from the ball centre (x right, y up).
    x_cm = (u - 0.5) / CM_TO_UV
    y_cm = (v - 0.5) / CM_TO_UV
    r_ball = np.sqrt(x_cm * x_cm + y_cm * y_cm)
    yi = y_cm - IRIS_RAISE_CM
    r = np.sqrt(x_cm * x_cm + yi * yi)  # cm from the iris centre
    theta = np.arctan2(yi, x_cm) % (2.0 * np.pi)

    pos = theta / (2.0 * np.pi) * STREAK_SECTORS
    i0 = np.floor(pos).astype(int) % STREAK_SECTORS
    i1 = (i0 + 1) % STREAK_SECTORS
    f = pos - np.floor(pos)
    streak = table[i0] * (1.0 - f) + table[i1] * f

    pupil_r, iris_r = PUPIL_DIAM_CM / 2.0, IRIS_DIAM_CM / 2.0
    iris_t = np.clip((r - pupil_r) / (iris_r - pupil_r), 0.0, 1.0)[..., None]
    iris = (IRIS_RGB[None, None, :] * (1.0 - iris_t) + IRIS_OUTER_RGB[None, None, :] * iris_t) * streak[..., None]
    # Lighter collarette ring around the pupil.
    iris = iris * (1.0 + 0.25 * np.exp(-((r - pupil_r * 1.6) / 0.05) ** 2))[..., None]

    fade = np.clip((r_ball - iris_r) / (1.2 - iris_r), 0.0, 1.0)[..., None]
    sclera = SCLERA_RGB[None, None, :] * (1.0 - fade) + SCLERA_EDGE_RGB[None, None, :] * fade

    half = SOFT_CM / 2.0
    sclera_w = smoothstep(iris_r + LIMBAL_CM - half, iris_r + LIMBAL_CM + half, r)[..., None]
    limbal_w = (smoothstep(iris_r - LIMBAL_CM, iris_r, r) * (1.0 - sclera_w[..., 0]))[..., None]
    pupil_w = (1.0 - smoothstep(pupil_r - 0.008, pupil_r + 0.008, r))[..., None]

    rgb = sclera * sclera_w + iris * (1.0 - sclera_w)
    rgb = rgb * (1.0 - limbal_w) + LIMBAL_RGB[None, None, :] * limbal_w
    rgb = rgb * (1.0 - pupil_w) + PUPIL_RGB[None, None, :] * pupil_w

    shade = 1.0 - EDGE_DARK * smoothstep(EDGE_DARK_FROM_CM, EDGE_DARK_TO_CM, r_ball)
    shade = shade * (1.0 - LID_SHADOW * smoothstep(LID_SHADOW_FROM_CM, LID_SHADOW_TO_CM, y_cm))
    shade = shade * (1.0 - LOWER_SHADOW * smoothstep(LOWER_SHADOW_FROM_CM, LOWER_SHADOW_TO_CM, -y_cm))
    return np.clip(rgb * shade[..., None], 0.0, 1.0)


def main() -> None:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_OUT
    out.parent.mkdir(parents=True, exist_ok=True)
    rgb8 = np.round(paint() * 255.0).astype(np.uint8)
    Image.fromarray(rgb8, mode="RGB").save(out, format="PNG")
    print(f"wrote {out} size {SIZE}x{SIZE} sRGB, iris {IRIS_DIAM_CM} cm = UV radius {IRIS_DIAM_CM / 2 * CM_TO_UV:.3f}, "
          f"mean {rgb8.reshape(-1, 3).mean(axis=0).round(1).tolist()}")


if __name__ == "__main__":
    main()
