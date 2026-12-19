"""Pack the body skin pictures for build_skin_material (system Python with Pillow, NumPy and SciPy).

Output in assets/generated/, in the bodies' UV layout:
  T_BodySkin_Light.png, T_BodySkin_Dark.png
      RGB  sqrt(m / TONE_MAX), where m multiplies the player's own tone; m averages 1 over forearm, leg and hand, so the
           limbs keep the tone FM27 sends and match the neck
      A    1 on plain skin, 0 in deep creases
  T_BodySkin_Normal.png   relief: pores, creases, veins and tendons
  T_SkinMicro_Normal.png  tiling 1 mm pores
Input: downloads/stage_b_assets/mh_skin/ from export_metahuman_skin.py (Epic content: never in Git or a release).
"""

from pathlib import Path

import numpy as np
from PIL import Image
from scipy import ndimage

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "downloads" / "stage_b_assets" / "mh_skin"
OUT = ROOT / "assets" / "generated"
SIZE = 2048
TONE_MAX = 2.5  # also in build_skin_material
LUMA = np.array([0.2126, 0.7152, 0.0722])
PERSON = "0015"  # young skin; 0035 gives the hands of an old man
# Epic's colour picture, and how strongly its colour differences show.
PICTURES = {"Light": ("T_Skin_V1_Body_BC", 0.6), "Dark": ("T_Skin_V2_Body_BC", 1.0)}
CREASE_TINT = np.array([0.88, 0.81, 0.79])
# Share of the detail finer than about 3 mm that is kept, (arms and legs, fingers). At full strength the pores of a
# forearm look like stubble; without them it looks like plastic.
KEEP_COLOUR, KEEP_CREASE, KEEP_RELIEF = (0.65, 0.90), (0.55, 0.90), (0.85, 1.00)
FINE = 3.0
FOREARM, LEG, HAND = np.s_[330:760, 260:520], np.s_[950:1650, 100:500], np.s_[90:330, 650:900]
# (wrist x, y), (a point in that hand x, y): backs of both hands, then both palms.
KNEES, KNEE_RELIEF = ((205, 1345), (1843, 1345)), 1.8  # the scan's kneecap wrinkles are faint on a bent, lit knee
HANDS = (((830, 40), (780, 180)), ((1218, 40), (1268, 180)), ((175, 735), (140, 640)), ((1873, 735), (1908, 640)))


def load(name: str) -> np.ndarray:
    return np.asarray(Image.open(SRC / f"{name}.png").convert("RGB")).astype(np.float64) / 255.0


def finger_mask() -> np.ndarray:
    """0 on arms, legs and wrists, rising to 1 on the fingers."""
    filled = load("T_Chr0005_Body_Ca")[..., 2]  # this person's map is black between the UV pieces
    inside = ndimage.binary_closing(ndimage.uniform_filter(filled, 9) > 8 / 255, iterations=6)
    inside = ndimage.binary_fill_holes(ndimage.binary_opening(inside, iterations=3))
    core, _ = ndimage.label(ndimage.distance_transform_edt(inside) > 14)  # shrunk, so that touching pieces part
    near = ndimage.distance_transform_edt(core == 0, return_distances=False, return_indices=True)
    piece = core[near[0], near[1]] * inside
    yy, xx = np.mgrid[0:SIZE, 0:SIZE]
    mask = np.zeros((SIZE, SIZE))
    for (wrist_x, wrist_y), (x, y) in HANDS:
        hand = piece == piece[y, x]
        if not piece[y, x] or not 0.005 < hand.mean() < 0.03:
            raise RuntimeError(f"no hand found at {x}, {y}")
        t = np.clip((np.hypot(xx - wrist_x, yy - wrist_y) - 70) / 160, 0, 1)
        hand = ndimage.binary_dilation(hand, iterations=6)
        mask[hand] = (t * t * (3 - 2 * t))[hand]
    return mask


def knee_mask() -> np.ndarray:
    yy, xx = np.mgrid[0:SIZE, 0:SIZE]
    return sum(np.exp(-((xx - x) ** 2 + (yy - y) ** 2) / (2 * 75.0 ** 2)) for x, y in KNEES)


def soften(a: np.ndarray, keep: tuple[float, float], fingers: np.ndarray) -> np.ndarray:
    """Keep only a share of the fine detail; folds and veins stay."""
    if a.ndim == 3:
        return np.dstack([soften(a[..., i], keep, fingers) for i in range(a.shape[-1])])
    wide = ndimage.gaussian_filter(a, FINE)
    return wide + (a - wide) * (keep[0] + (keep[1] - keep[0]) * fingers)


def tone(rgb: np.ndarray, crease: np.ndarray, strength: float) -> np.ndarray:
    """The picture as a multiplier of the player's tone, 1 on average over forearm, leg and hand."""
    def multiplier(mean: np.ndarray) -> np.ndarray:
        ratio = np.clip((np.maximum(rgb, 0.02) / mean) ** (2.2 * strength), 0.35, 2.2)
        grey = (ratio @ LUMA)[..., None]
        return (grey + 0.85 * (ratio - grey)) * (CREASE_TINT + (1 - CREASE_TINT) * crease[..., None])

    average = lambda a: np.mean([a[part].reshape(-1, 3).mean(0) for part in (FOREARM, LEG, HAND)], axis=0)
    mean = average(rgb)
    for _ in range(12):
        mean = mean * average(multiplier(mean)) ** (1 / (2.2 * strength))
    return multiplier(mean)


def save(name: str, channels: np.ndarray) -> None:
    Image.fromarray((np.clip(channels, 0, 1) * 255 + 0.5).astype(np.uint8)).save(OUT / f"{name}.png")


def main() -> None:
    knees = knee_mask()
    fingers = np.maximum(finger_mask(), knees)  # where the fine detail stays
    valley = load(f"T_Chr{PERSON}_Body_Ca")[..., 0]  # bright in creases and pores
    plain, deep = np.percentile(np.r_[valley[150:850, 180:620].ravel(), valley[850:1750, 60:620].ravel()], (50, 99))
    crease = np.clip(soften(1 - np.clip((valley - plain) / (deep - plain), 0, 1), KEEP_CREASE, fingers), 0, 1)
    for look, (picture, strength) in PICTURES.items():
        m = tone(np.clip(soften(load(picture), KEEP_COLOUR, fingers), 0, 1), crease, strength)
        save(f"T_BodySkin_{look}", np.dstack([np.sqrt(m / TONE_MAX), crease]))
        print(look, {part: m[where].reshape(-1, 3).mean(0).round(3).tolist()
                     for part, where in (("forearm", FOREARM), ("leg", LEG), ("hand", HAND))}, f"max {m.max():.2f}")

    n = load(f"T_Chr{PERSON}_Body_N") * 2 - 1
    slopes = soften(n[..., :2] / np.maximum(n[..., 2:], 0.3), KEEP_RELIEF, fingers)
    slopes *= 1 + (KNEE_RELIEF - 1) * knees[..., None]
    n = np.dstack([slopes, np.ones((SIZE, SIZE))])
    save("T_BodySkin_Normal", n / np.linalg.norm(n, axis=2, keepdims=True) * 0.5 + 0.5)
    micro = Image.open(SRC / "T_SkinMicroNormal.png").convert("RGB").resize((1024, 1024), Image.LANCZOS)
    micro.save(OUT / "T_SkinMicro_Normal.png")


if __name__ == "__main__":
    main()
