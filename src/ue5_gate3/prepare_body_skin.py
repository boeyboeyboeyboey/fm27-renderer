"""Pack the body skin masks for build_skin_material (system Python with Pillow and NumPy).

assets/generated/T_BodySkin_Masks.png, in the bodies' UV layout:
  R  blotches (blood under the skin), 0.5 = neutral
  G  finer pigment mottling, 0.5 = neutral
  B  knees, elbows and the backs of the hands: redder, darker and rougher
  A  inner arm and palms: paler, most visible on dark skin
Input: downloads/stage_b_assets/mh_skin/ from export_metahuman_skin.py.
"""

from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "downloads" / "stage_b_assets" / "mh_skin"
OUT = ROOT / "assets" / "generated"
SIZE = 1024


def channel(name: str, index: int) -> np.ndarray:
    # Split before resizing: Pillow weights RGBA by alpha, and the alpha of these maps is another mask.
    img = Image.open(SRC / name).split()[index].resize((SIZE, SIZE), Image.LANCZOS)
    return np.asarray(img).astype(np.float32) / 255.0


def blur(mask: np.ndarray, radius: float) -> np.ndarray:
    img = Image.fromarray((np.clip(mask, 0, 1) * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(radius))
    return np.asarray(img).astype(np.float32) / 255.0


def centred(noise: np.ndarray) -> np.ndarray:
    lo, hi = np.percentile(noise, [2, 98])
    return np.clip((noise - np.median(noise)) / max(hi - lo, 1e-4) * 0.9 + 0.5, 0, 1)


def main() -> None:
    blotch = centred(channel("T_region_noises.1002.tga", 1))
    pigment = centred(channel("T_region_noises.1002.tga", 0))

    # The template texture paints a pale band around every elbow and knee.
    guide = Image.open(SRC / "T_Gray_Body_D.png").convert("RGB").filter(ImageFilter.MedianFilter(9)).resize((SIZE, SIZE), Image.BOX)
    r, g, b = np.moveaxis(np.asarray(guide).astype(np.float32), -1, 0)
    yy, xx = np.mgrid[0:SIZE, 0:SIZE] / SIZE
    xx = np.minimum(xx, 1.0 - xx)
    elbow = (xx < 0.34) & (yy > 0.17) & (yy < 0.33) & (r > 155) & (r > b + 8)
    knee = (xx < 0.33) & (yy > 0.54) & (yy < 0.72) & (g > 160) & (g > r + 4)
    hands = channel("T_region_body_C.1002.tga", 0)
    joints = np.maximum(blur(np.maximum(elbow, knee).astype(np.float32), 14) * 0.9, blur(hands, 4) * 0.55)
    pale = blur(channel("T_region_body_B.1002.tga", 2), 10)
    print(f"elbow {elbow.mean():.4f}, knee {knee.mean():.4f}, hands {hands.mean():.4f}, inner arm {pale.mean():.4f}")

    packed = np.stack([blotch, pigment, joints, pale], axis=-1)
    Image.fromarray((packed * 255 + 0.5).astype(np.uint8), "RGBA").save(OUT / "T_BodySkin_Masks.png")
    for src, dst in (("T_SkinMicroNormal.png", "T_SkinMicro_Normal.png"), ("T_SkinMicro3_N.png", "T_SkinCrease_Normal.png")):
        Image.open(SRC / src).convert("RGB").resize((SIZE, SIZE), Image.LANCZOS).save(OUT / dst)


if __name__ == "__main__":
    main()
