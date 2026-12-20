"""The generated faces of players without a face pack head: which ones, and packing their pictures for import.

Epic's MetaHuman face generator makes the skin pictures (generate_own_faces.py), this file packs them, and
import_own_faces.py brings them into /Game/Gate3/Faces; run_look.py --faces does all three. Epic content: it stays out of
Git and out of releases. The names and counts must match GGroups in FM27FaceLooks.h.
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "downloads" / "stage_b_assets" / "faces"
RAW = SRC / "raw"
# Skin tone each group is generated at (u, v of the generator). The material tints it to the player's own tone.
TONES = {"Fair": (0.18, 0.75), "Mid": (0.50, 0.50), "Dark": (0.85, 0.45)}
# Group -> the generator's person numbers (of 153), picked by eye on our head.
GROUPS = {
    "M_Fair": [83, 101, 57, 93, 125],
    "M_Mid": [32, 15, 45],
    "M_Dark": [94, 85, 3, 81],
    "F_Fair": [33, 0],
    "F_Mid": [49],
    "F_Dark": [56],
}


def faces() -> list[tuple[str, int, float, float]]:
    """(name, person, u, v) of every face: M_Fair1, M_Fair2, ..."""
    return [(f"{group}{i + 1}", person, *TONES[group.split("_")[1]])
            for group, people in GROUPS.items() for i, person in enumerate(people)]


def zones_picture(face_pack: bool = False):
    """Where a face is oily (red), where sweat gathers (green) and where it flushes (blue).

    In MetaHuman head UVs, or in the layout of the face pack heads (eyes at 0.39 and 0.61 across and 0.37 down, nose tip at
    0.50, mouth at 0.61, ears at 0.14 and 0.86, neck from 0.80)."""
    import numpy as np
    from PIL import Image

    n = 512
    v, u = np.mgrid[0:n, 0:n] / (n - 1.0)

    def blob(cx, cy, sx, sy, a=1.0):
        return a * np.exp(-(((u - cx) / sx) ** 2 + ((v - cy) / sy) ** 2))

    def both(off, *r):
        return blob(0.5 - off, *r) + blob(0.5 + off, *r)

    oily = (blob(.5, .25, .16, .07) + blob(.5, .42, .035, .09) + blob(.5, .47, .05, .035) + both(.13, .44, .06, .03, .7)
            + blob(.5, .67, .05, .03, .5) + blob(.5, .545, .05, .015, .5))
    sweat = (blob(.5, .24, .22, .09) + both(.22, .34, .05, .08, .9) + blob(.5, .44, .04, .08, .8) + blob(.5, .545, .06, .018, .9)
             + both(.11, .42, .06, .025, .6) + blob(.5, .66, .06, .03, .4) + blob(.5, .86, .6, .10, .7) + blob(.5, .08, .5, .10, .6))
    flush = both(.16, .50, .07, .06, .9) + blob(.5, .47, .05, .04, .8) + both(.34, .46, .05, .08, .9) + blob(.5, .24, .14, .06, .35)
    if face_pack:
        oily = (blob(.5, .23, .17, .06) + blob(.5, .42, .03, .08) + blob(.5, .49, .045, .03) + both(.17, .45, .06, .035, .7)
                + blob(.5, .71, .05, .03, .5) + blob(.5, .565, .05, .015, .5))
        sweat = (blob(.5, .22, .22, .07) + both(.26, .33, .05, .08, .9) + blob(.5, .43, .035, .07, .8) + blob(.5, .565, .06, .016, .9)
                 + both(.15, .43, .06, .03, .6) + blob(.5, .70, .06, .03, .4) + blob(.5, .88, .6, .08, .7) + blob(.5, .08, .5, .08, .6))
        flush = both(.18, .51, .07, .06, .9) + blob(.5, .49, .045, .035, .8) + both(.36, .46, .04, .08, .9) + blob(.5, .23, .14, .05, .35)
    return Image.fromarray((np.dstack([oily, sweat, flush]).clip(0, 1) * 255).astype("uint8"))


def even_out(a, strength: float = 0.7, lips: float = 0.35):
    """Calm the large light and dark patches of a linear colour picture; pores, moles and creases stay.

    The generator's dark faces have grey foreheads and orange cheeks (soft patches of 14 to 29%, fair faces 8 to 15% in
    red), which looks dirty under floodlights. Lips are left out of the patches and pulled towards the skin instead."""
    import numpy as np
    from PIL import Image

    n, s = a.shape[0], 128
    sigma = s * 0.025
    kernel = np.exp(-0.5 * (np.arange(-10, 11) / sigma) ** 2)
    kernel /= kernel.sum()

    def resize(x, size, how):
        return np.dstack([np.asarray(Image.fromarray(x[..., c].astype("float32")).resize((size, size), how)) for c in range(x.shape[2])])

    def soft(x):
        for axis in (0, 1):
            pad = [(10, 10) if i == axis else (0, 0) for i in range(3)]
            x = np.apply_along_axis(np.convolve, axis, np.pad(x, pad, "edge"), kernel, "valid")
        return x

    v, u = np.mgrid[0:s, 0:s] / (s - 1.0)
    lip = np.clip(1.6 - ((u - 0.5) / 0.10) ** 2 - ((v - 0.587) / 0.036) ** 2, 0, 1)[..., None]
    skin = 1.001 - lip
    patches = resize(soft(resize(a, s, Image.BOX) * skin) / soft(skin), n, Image.BICUBIC)
    mean = plain_skin(a).mean(0)
    a = a * (mean / np.maximum(patches, 1e-3)) ** strength
    return mean * (a / mean) ** (1.0 - lips * resize(lip, n, Image.BICUBIC).clip(0, 1))


def plain_skin(a):
    """Pixels of the forehead, cheeks and jaw: lips, ears and eyelids would shift the average."""
    import numpy as np

    h = a.shape[0]
    boxes = ((.22, .28, .38, .62), (.48, .55, .28, .36), (.48, .55, .64, .72), (.60, .66, .30, .40), (.60, .66, .60, .70))
    return np.vstack([a[int(v0 * h):int(v1 * h), int(u0 * h):int(u1 * h)].reshape(-1, a.shape[2]) for v0, v1, u0, u1 in boxes])


def pack() -> None:
    """raw/<name>_{basecolor,normal,cavity}.png -> T_Face_<name>_D.png (cavity in alpha), T_Face_<name>_N.png, means.json."""
    import numpy as np
    from PIL import Image

    means = {}
    for name, *_ in faces():
        a = np.asarray(Image.open(RAW / f"{name}_basecolor.png").convert("RGB"), float) / 255.0
        a = np.where(a <= 0.04045, a / 12.92, ((a + 0.055) / 1.055) ** 2.4)
        if "Dark" in name:
            a = even_out(a)
        srgb = np.where(a <= 0.0031308, a * 12.92, 1.055 * np.maximum(a, 1e-6) ** (1 / 2.4) - 0.055)
        colour = Image.fromarray((srgb.clip(0, 1) * 255.0).round().astype("uint8"))
        # The generator's cavity is about 0.2 on plain skin. The material wants 1 there and less only in pores and creases.
        cavity = np.asarray(Image.open(RAW / f"{name}_cavity.png").convert("RGB").getchannel("R").resize(colour.size), float)
        cavity = (cavity / np.median(plain_skin(cavity[..., None]))).clip(0, 1) ** 0.5
        colour.putalpha(Image.fromarray((cavity * 255.0).round().astype("uint8")))
        colour.save(SRC / f"T_Face_{name}_D.png")
        Image.open(RAW / f"{name}_normal.png").convert("RGB").save(SRC / f"T_Face_{name}_N.png")

        h = a.shape[0]
        neck = a[int(.84 * h):int(.95 * h), int(.15 * h):int(.85 * h)].reshape(-1, 3)
        means[name] = {"face": [round(float(x), 4) for x in plain_skin(a).mean(0)], "neck": [round(float(x), 4) for x in neck.mean(0)]}
    zones_picture().save(SRC / "T_Face_Zones.png")
    zones_picture(face_pack=True).save(SRC / "T_Face_Zones_Pack.png")
    (SRC / "means.json").write_text(json.dumps(means, indent=1), encoding="utf-8")
    print(f"packed {len(means)} faces into {SRC}")


if __name__ == "__main__":
    pack()
