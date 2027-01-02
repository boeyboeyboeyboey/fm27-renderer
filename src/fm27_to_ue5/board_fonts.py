"""Hand-drawn 4x-supersampled vector numeral fonts matching real stadium scoreboards.

Every glyph is drawn in a normalized [0..w, 0..100] coordinate space where y=0 is cap top
and y=100 is baseline, then downsampled with Image.BOX for crisp anti-aliasing.
"""

from __future__ import annotations

from PIL import Image, ImageDraw

CUSTOM_FONTS = {
    "club_arsenal": "din_bold",
    "club_mancity": "gothic_bold",
    "club_bvb": "arial_black",
    "club_schalke": "impact",
}

_SS = 4


def _canvas(w: float, pad: float = 4.0) -> tuple[Image.Image, ImageDraw.ImageDraw, float, float]:
    cw = max(1, round((w + pad * 2) * _SS))
    ch = max(1, round((100 + pad * 2) * _SS))
    im = Image.new("L", (cw, ch), 0)
    return im, ImageDraw.Draw(im), pad * _SS, pad * _SS


def _p(pts: list[tuple[float, float]], ox: float, oy: float) -> list[tuple[float, float]]:
    return [(x * _SS + ox, y * _SS + oy) for x, y in pts]


def _poly(d: ImageDraw.ImageDraw, pts: list[tuple[float, float]], ox: float, oy: float, fill: int = 255) -> None:
    d.polygon(_p(pts, ox, oy), fill=fill)


def _rect(d: ImageDraw.ImageDraw, x0: float, y0: float, x1: float, y1: float, ox: float, oy: float, r: float = 0.0, fill: int = 255) -> None:
    xy = [x0 * _SS + ox, y0 * _SS + oy, x1 * _SS + ox, y1 * _SS + oy]
    if r > 0.0:
        d.rounded_rectangle(xy, radius=r * _SS, fill=fill)
    else:
        d.rectangle(xy, fill=fill)


def _ellipse(d: ImageDraw.ImageDraw, x0: float, y0: float, x1: float, y1: float, ox: float, oy: float, fill: int = 255) -> None:
    d.ellipse([x0 * _SS + ox, y0 * _SS + oy, x1 * _SS + ox, y1 * _SS + oy], fill=fill)


def _line(d: ImageDraw.ImageDraw, pts: list[tuple[float, float]], ox: float, oy: float, width: float, fill: int = 255) -> None:
    d.line(_p(pts, ox, oy), fill=fill, width=max(1, round(width * _SS)), joint="curve")


def _finalize(im: Image.Image, adv_units: float, pad_units: float, cap_px: int) -> tuple[Image.Image | None, int, int, float]:
    scale = cap_px / 100.0
    bbox = im.getbbox()
    advance = adv_units * scale
    if not bbox:
        return None, 0, 0, advance
    # Downsample to target pixel height while preserving pad margin cleanly
    tw = max(1, round(im.width / _SS * scale))
    th = max(1, round(im.height / _SS * scale))
    out = im.resize((tw, th), Image.LANCZOS)
    ob = out.getbbox()
    if not ob:
        return None, 0, 0, advance
    cropped = out.crop(ob)
    ox = round(ob[0] - pad_units * scale)
    oy = round(ob[1] - (100.0 + pad_units) * scale)
    return cropped, ox, oy, advance


# ------------------------------------------------------------------ Arsenal (Emirates 5114336)
# Upright, dead-vertical stems, heavy 45-degree chamfered athletic numerals (traced from rectified ref.jpg).

def _draw_arsenal(ch: str) -> tuple[Image.Image, float] | None:
    pad = 4.0
    t = 18.0   # stroke thickness
    w = 60.0
    adv = 69.0
    c = 14.0   # outer chamfer
    if ch == " ":
        return Image.new("L", (1, 1), 0), 28.0
    if ch == "1":
        w, adv = 36.0, 44.0
        im, d, ox, oy = _canvas(w, pad)
        _poly(d, [(0, 18), (18, 0), (36, 0), (36, 100), (16, 100), (16, 20), (0, 29)], ox, oy)
        return im, adv
    if ch == "2":
        im, d, ox, oy = _canvas(w, pad)
        # Top chamfered arch + right stub + thick sweeping diagonal + flat bottom foot
        _poly(d, [
            (c, 0), (w - c, 0), (w, c), (w, 40),
            (20, 82), (w, 82), (w, 100), (0, 100), (0, 74),
            (40, 34), (40, 19), (20, 19), (20, 33), (0, 33), (0, c),
        ], ox, oy)
        return im, adv
    if ch == "0":
        im, d, ox, oy = _canvas(w, pad)
        _poly(d, [(c, 0), (w - c, 0), (w, c), (w, 100 - c), (w - c, 100), (c, 100), (0, 100 - c), (0, c)], ox, oy)
        ic = 6.0
        _poly(d, [(t + ic, t), (w - t - ic, t), (w - t, t + ic), (w - t, 100 - t - ic),
                  (w - t - ic, 100 - t), (t + ic, 100 - t), (t, 100 - t - ic), (t, t + ic)], ox, oy, fill=0)
        return im, adv
    if ch == "3":
        im, d, ox, oy = _canvas(w, pad)
        _poly(d, [(c, 0), (w - c, 0), (w, c), (w, 41), (w - 9, 50), (w, 59), (w, 100 - c), (w - c, 100), (c, 100), (0, 100 - c),
                  (0, 69), (t, 69), (t, 81), (w - t, 81), (w - t, 59), (22, 59), (22, 41), (w - t, 41), (w - t, 19), (t, 19), (t, 30), (0, 30), (0, c)], ox, oy)
        return im, adv
    if ch == "4":
        im, d, ox, oy = _canvas(w, pad)
        _poly(d, [(0, 0), (18, 0), (18, 52), (40, 52), (40, 0), (w, 0), (w, 100), (40, 100), (40, 70), (0, 70)], ox, oy)
        return im, adv
    if ch == "5":
        im, d, ox, oy = _canvas(w, pad)
        _poly(d, [(0, 0), (w, 0), (w, 19), (t, 19), (t, 38), (w - c, 38), (w, 38 + c), (w, 100 - c), (w - c, 100), (c, 100),
                  (0, 100 - c), (0, 69), (t, 69), (t, 81), (w - t, 81), (w - t, 57), (0, 57)], ox, oy)
        return im, adv
    if ch == "6":
        im, d, ox, oy = _canvas(w, pad)
        _poly(d, [(c, 0), (w - c, 0), (w, c), (w, 30), (w - t, 30), (w - t, 19), (t, 19), (t, 41), (w - c, 41), (w, 41 + c),
                  (w, 100 - c), (w - c, 100), (c, 100), (0, 100 - c), (0, c)], ox, oy)
        _rect(d, t, 59, w - t, 81, ox, oy, fill=0)
        return im, adv
    if ch == "7":
        im, d, ox, oy = _canvas(w, pad)
        _poly(d, [(0, 0), (w, 0), (w, 22), (30, 100), (10, 100), (40, 19), (0, 19)], ox, oy)
        return im, adv
    if ch == "8":
        im, d, ox, oy = _canvas(w, pad)
        _poly(d, [(c, 0), (w - c, 0), (w, c), (w, 41), (w - 9, 50), (w, 59), (w, 100 - c), (w - c, 100), (c, 100), (0, 100 - c),
                  (0, 59), (9, 50), (0, 41), (0, c)], ox, oy)
        _rect(d, t, 18, w - t, 41, ox, oy, fill=0)
        _rect(d, t, 59, w - t, 82, ox, oy, fill=0)
        return im, adv
    if ch == "9":
        im, d, ox, oy = _canvas(w, pad)
        _poly(d, [(c, 0), (w - c, 0), (w, c), (w, 100 - c), (w - c, 100), (c, 100), (0, 100 - c), (0, 70), (t, 70), (t, 81),
                  (w - t, 81), (w - t, 59), (c, 59), (0, 59 - c), (0, c)], ox, oy)
        _rect(d, t, 19, w - t, 41, ox, oy, fill=0)
        return im, adv
    if ch == ":":
        im, d, ox, oy = _canvas(20, pad)
        _rect(d, 2, 22, 18, 40, ox, oy)
        _rect(d, 2, 62, 18, 80, ox, oy)
        return im, 28.0
    if ch == "-":
        im, d, ox, oy = _canvas(44, pad)
        _rect(d, 0, 42, 44, 60, ox, oy)
        return im, 52.0
    return None


# ------------------------------------------------------------------ Man City (Etihad 5114325)
# Clean wide geometric heavy sans matching 5114325/ref.jpg.

def _draw_mancity(ch: str) -> tuple[Image.Image, float] | None:
    pad = 4.0
    t = 17.5
    if ch == " ":
        return Image.new("L", (1, 1), 0), 26.0
    if ch == "-":
        im, d, ox, oy = _canvas(42, pad)
        _rect(d, 0, 43, 42, 59, ox, oy)
        return im, 50.0
    if ch == ":":
        im, d, ox, oy = _canvas(20, pad)
        _ellipse(d, 2, 24, 18, 40, ox, oy)
        _ellipse(d, 2, 62, 18, 78, ox, oy)
        return im, 28.0
    if ch == "1":
        w, adv = 38.0, 46.0
        im, d, ox, oy = _canvas(w, pad)
        _poly(d, [(0, 14), (16, 0), (35, 0), (35, 100), (17, 100), (17, 19), (0, 29)], ox, oy)
        return im, adv
    if ch == "4":
        w, adv = 74.0, 82.0
        im, d, ox, oy = _canvas(w, pad)
        _poly(d, [(40, 0), (57, 0), (57, 62), (72, 62), (72, 78), (57, 78), (57, 100), (40, 100), (40, 78), (0, 78), (0, 62)], ox, oy)
        _poly(d, [(18, 62), (40, 62), (40, 28)], ox, oy, fill=0)
        return im, adv
    if ch == "0":
        w, adv = 72.0, 80.0
        im, d, ox, oy = _canvas(w, pad)
        _ellipse(d, 0, 0, w, 100, ox, oy)
        _ellipse(d, t, t, w - t, 100 - t, ox, oy, fill=0)
        return im, adv
    if ch == "2":
        w, adv = 68.0, 76.0
        im, d, ox, oy = _canvas(w, pad)
        _ellipse(d, 2, 0, w - 2, 62, ox, oy)
        _ellipse(d, t, 16, w - t, 48, ox, oy, fill=0)
        _rect(d, 0, 31, 34, 65, ox, oy, fill=0)
        _poly(d, [(w - 5, 42), (w - 19, 32), (2, 85), (2, 100), (w - 2, 100), (w - 2, 83), (24, 83)], ox, oy)
        # Re-carve upper counter slightly so the diagonal joins the arch seamlessly without a bulge
        _ellipse(d, t, 16, w - t, 44, ox, oy, fill=0)
        _rect(d, 0, 31, 32, 50, ox, oy, fill=0)
        _poly(d, [(w - 2, 31), (w - 1, 52), (68, 52), (68, 31)], ox, oy, fill=0)
        return im, adv
    if ch == "3":
        w, adv = 66.0, 74.0
        im, d, ox, oy = _canvas(w, pad)
        _ellipse(d, 2, 0, w - 2, 56, ox, oy)
        _ellipse(d, 0, 42, w, 100, ox, oy)
        _ellipse(d, t, 15, w - t, 42, ox, oy, fill=0)
        _ellipse(d, t, 56, w - t, 85, ox, oy, fill=0)
        _rect(d, 0, 28, 22, 70, ox, oy, fill=0)
        _rect(d, 26, 41, 46, 57, ox, oy)
        return im, adv
    if ch == "5":
        w, adv = 66.0, 74.0
        im, d, ox, oy = _canvas(w, pad)
        _rect(d, 4, 0, w - 2, 16, ox, oy)
        _rect(d, 4, 0, 21, 52, ox, oy)
        _ellipse(d, 0, 34, w, 100, ox, oy)
        _ellipse(d, t, 50, w - t, 84, ox, oy, fill=0)
        _rect(d, 0, 46, 20, 72, ox, oy, fill=0)
        return im, adv
    if ch == "6":
        w, adv = 68.0, 76.0
        im, d, ox, oy = _canvas(w, pad)
        _poly(d, [(32, 0), (50, 0), (22, 56), (4, 48)], ox, oy)
        _ellipse(d, 0, 34, w, 100, ox, oy)
        _ellipse(d, t, 50, w - t, 84, ox, oy, fill=0)
        return im, adv
    if ch == "7":
        w, adv = 64.0, 72.0
        im, d, ox, oy = _canvas(w, pad)
        _rect(d, 0, 0, w, 17, ox, oy)
        _poly(d, [(w, 0), (w, 17), (26, 100), (6, 100), (42, 17)], ox, oy)
        return im, adv
    if ch == "8":
        w, adv = 68.0, 76.0
        im, d, ox, oy = _canvas(w, pad)
        _ellipse(d, 3, 0, w - 3, 55, ox, oy)
        _ellipse(d, 0, 42, w, 100, ox, oy)
        _ellipse(d, t + 1, 15, w - t - 1, 41, ox, oy, fill=0)
        _ellipse(d, t, 56, w - t, 85, ox, oy, fill=0)
        return im, adv
    if ch == "9":
        w, adv = 68.0, 76.0
        im, d, ox, oy = _canvas(w, pad)
        _poly(d, [(36, 100), (18, 100), (46, 44), (64, 52)], ox, oy)
        _ellipse(d, 0, 0, w, 66, ox, oy)
        _ellipse(d, t, 16, w - t, 50, ox, oy, fill=0)
        return im, adv
    return None


# ------------------------------------------------------------------ Borussia Dortmund (Signal Iduna Park 1293)
# Authentic ultra-wide extended Eurostile/squircle heavy display with balanced horizontal & vertical stroke weight.

def _draw_bvb(ch: str) -> tuple[Image.Image, float] | None:
    pad = 5.0
    th = 24.0   # horizontal bar thickness
    tv = 31.0   # slightly thicker vertical stem (optically balanced when ultra-wide)
    r_out = 30.0
    r_in = 12.0
    if ch == " ":
        return Image.new("L", (1, 1), 0), 42.0
    if ch == "-":
        im, d, ox, oy = _canvas(92, pad)
        _rect(d, 0, 35, 92, 65, ox, oy, r=2)
        return im, 108.0
    if ch == ":":
        im, d, ox, oy = _canvas(36, pad)
        _rect(d, 0, 14, 36, 38, ox, oy, r=3)
        _rect(d, 0, 62, 36, 86, ox, oy, r=3)
        return im, 54.0
    if ch == "1":
        w, adv = 114.0, 130.0
        im, d, ox, oy = _canvas(w, pad)
        _poly(d, [(0, 18), (38, 0), (92, 0), (92, 100), (50, 100), (50, 28), (0, 40)], ox, oy)
        return im, adv
    if ch == "5":
        w, adv = 152.0, 168.0
        im, d, ox, oy = _canvas(w, pad)
        # Top bar and left stem flush at x=0 for a clean straight outer edge.
        _rect(d, 0, 0, w - 6, th, ox, oy, r=2)
        _rect(d, 0, 0, tv + 4, 34 + th, ox, oy)
        # Wide rounded-squircle lower bowl aligned flush at x=0.
        _rect(d, 0, 34, w, 100, ox, oy, r=r_out)
        _rect(d, tv + 4, 34 + th, w - tv - 4, 100 - th, ox, oy, r=r_in, fill=0)
        # Single clean cutout flush at y=34+th joining seamlessly into the inner bowl.
        _rect(d, -1, 34 + th, tv + 4 + r_in, 100 - th, ox, oy, fill=0)
        return im, adv
    if ch == "0":
        w, adv = 148.0, 164.0
        im, d, ox, oy = _canvas(w, pad)
        _rect(d, 0, 0, w, 100, ox, oy, r=r_out)
        _rect(d, tv, th, w - tv, 100 - th, ox, oy, r=r_in, fill=0)
        return im, adv
    if ch == "9":
        w, adv = 148.0, 164.0
        im, d, ox, oy = _canvas(w, pad)
        _rect(d, 0, 0, w, 100, ox, oy, r=r_out)
        _rect(d, tv, th, w - tv, 100 - th, ox, oy, r=r_in, fill=0)
        _rect(d, 0, 56, 34, 74, ox, oy, fill=0)
        _rect(d, 0, 42, w, 42 + th, ox, oy)
        _rect(d, tv, 42 + th, w - tv, 100 - th, ox, oy, fill=0)
        return im, adv
    if ch == "2":
        w, adv = 148.0, 164.0
        im, d, ox, oy = _canvas(w, pad)
        _rect(d, 0, 0, w, 58, ox, oy, r=r_out)
        _rect(d, tv, th, w - tv, 100, ox, oy, r=r_in, fill=0)
        _rect(d, 0, 34, w - tv, 66, ox, oy, fill=0)
        _poly(d, [(w, 34), (w, 56), (48, 80), (0, 80), (0, 60), (60, 42)], ox, oy)
        _rect(d, 0, 100 - th, w, 100, ox, oy, r=2)
        return im, adv
    if ch == "3":
        w, adv = 148.0, 164.0
        im, d, ox, oy = _canvas(w, pad)
        _rect(d, 0, 0, w, 56, ox, oy, r=26)
        _rect(d, 0, 44, w, 100, ox, oy, r=26)
        _rect(d, tv, th - 2, w - tv, 56 - th + 10, ox, oy, r=10, fill=0)
        _rect(d, tv, 44 + th - 10, w - tv, 100 - th + 2, ox, oy, r=10, fill=0)
        _rect(d, 0, 28, 42, 72, ox, oy, fill=0)
        return im, adv
    if ch == "4":
        w, adv = 152.0, 168.0
        im, d, ox, oy = _canvas(w, pad)
        _rect(d, w - tv - 14, 0, w - 14, 100, ox, oy)
        _rect(d, 0, 56, w, 56 + th, ox, oy)
        _poly(d, [(0, 56), (26, 56), (92, 0), (60, 0)], ox, oy)
        return im, adv
    if ch == "6":
        w, adv = 148.0, 164.0
        im, d, ox, oy = _canvas(w, pad)
        _rect(d, 0, 0, w, 100, ox, oy, r=r_out)
        _rect(d, tv, th, w - tv, 100 - th, ox, oy, r=r_in, fill=0)
        _rect(d, w - 34, 26, w, 44, ox, oy, fill=0)
        _rect(d, 0, 58 - th, w, 58, ox, oy)
        _rect(d, tv, th, w - tv, 58 - th, ox, oy, fill=0)
        return im, adv
    if ch == "7":
        w, adv = 144.0, 160.0
        im, d, ox, oy = _canvas(w, pad)
        _rect(d, 0, 0, w, th, ox, oy, r=2)
        _poly(d, [(w, 0), (w, th), (62, 100), (22, 100), (104, th)], ox, oy)
        return im, adv
    if ch == "8":
        w, adv = 148.0, 164.0
        im, d, ox, oy = _canvas(w, pad)
        _rect(d, 0, 0, w, 58, ox, oy, r=26)
        _rect(d, 0, 42, w, 100, ox, oy, r=26)
        _rect(d, tv, th - 2, w - tv, 58 - th + 10, ox, oy, r=10, fill=0)
        _rect(d, tv, 42 + th - 10, w - tv, 100 - th + 2, ox, oy, r=10, fill=0)
        return im, adv
    return None


# ------------------------------------------------------------------ Schalke 04 (Veltins-Arena 1311)
# Ultra-tall narrow rounded-pill condensed heavy display with round colon dots matching 1311/ref.jpg.

def _draw_schalke(ch: str) -> tuple[Image.Image, float] | None:
    pad = 4.0
    if ch == " ":
        return Image.new("L", (1, 1), 0), 16.0
    if ch == ":":
        im, d, ox, oy = _canvas(24, pad)
        _ellipse(d, 2, 26, 22, 46, ox, oy)
        _ellipse(d, 2, 56, 22, 76, ox, oy)
        return im, 30.0
    if ch == "-":
        im, d, ox, oy = _canvas(26, pad)
        _rect(d, 0, 44, 26, 56, ox, oy, r=2)
        return im, 32.0
    if ch == "1":
        w, adv = 31.0, 36.0
        im, d, ox, oy = _canvas(w, pad)
        _poly(d, [(0, 11), (13, 0), (30, 0), (30, 100), (12, 100), (12, 18), (0, 26)], ox, oy)
        return im, adv
    if ch == "0":
        w, adv = 45.0, 50.0
        im, d, ox, oy = _canvas(w, pad)
        _rect(d, 0, 0, w, 100, ox, oy, r=21)
        _rect(d, 15, 16, w - 15, 84, ox, oy, r=7, fill=0)
        return im, adv
    if ch == "2":
        w, adv = 40.0, 46.0
        im, d, ox, oy = _canvas(w, pad)
        _rect(d, 0, 0, w, 52, ox, oy, r=18)
        _rect(d, 12, 14, w - 12, 42, ox, oy, r=6, fill=0)
        _rect(d, 0, 26, 26, 54, ox, oy, fill=0)
        _poly(d, [(w, 34), (w, 50), (14, 86), (w, 86), (w, 100), (0, 100), (0, 82), (26, 44)], ox, oy)
        return im, adv
    if ch == "3":
        w, adv = 40.0, 46.0
        im, d, ox, oy = _canvas(w, pad)
        _rect(d, 0, 0, w, 54, ox, oy, r=18)
        _rect(d, 0, 46, w, 100, ox, oy, r=18)
        _rect(d, 12, 14, w - 12, 44, ox, oy, r=6, fill=0)
        _rect(d, 12, 56, w - 12, 86, ox, oy, r=6, fill=0)
        _rect(d, 0, 26, 16, 74, ox, oy, fill=0)
        return im, adv
    if ch == "4":
        w, adv = 42.0, 48.0
        im, d, ox, oy = _canvas(w, pad)
        _rect(d, 22, 0, 36, 100, ox, oy)
        _rect(d, 0, 58, w, 72, ox, oy)
        _poly(d, [(0, 58), (13, 58), (24, 0), (11, 0)], ox, oy)
        return im, adv
    if ch == "5":
        w, adv = 40.0, 46.0
        im, d, ox, oy = _canvas(w, pad)
        _rect(d, 0, 0, w, 14, ox, oy)
        _rect(d, 0, 0, 13, 52, ox, oy)
        _rect(d, 0, 38, w, 100, ox, oy, r=18)
        _rect(d, 12, 52, w - 12, 86, ox, oy, r=6, fill=0)
        _rect(d, 0, 54, 15, 70, ox, oy, fill=0)
        return im, adv
    if ch == "6":
        w, adv = 44.0, 49.0
        im, d, ox, oy = _canvas(w, pad)
        _rect(d, 0, 0, w, 100, ox, oy, r=19)
        _rect(d, 14, 15, w - 14, 85, ox, oy, r=6, fill=0)
        _rect(d, 14, 26, w, 44, ox, oy, fill=0)
        _rect(d, 0, 42, w, 56, ox, oy)
        _rect(d, 14, 56, w - 14, 85, ox, oy, r=5, fill=0)
        return im, adv
    if ch == "7":
        w, adv = 38.0, 44.0
        im, d, ox, oy = _canvas(w, pad)
        _rect(d, 0, 0, w, 15, ox, oy)
        _poly(d, [(w, 0), (w, 15), (18, 100), (4, 100), (24, 15)], ox, oy)
        return im, adv
    if ch == "8":
        w, adv = 40.0, 46.0
        im, d, ox, oy = _canvas(w, pad)
        _rect(d, 0, 0, w, 54, ox, oy, r=18)
        _rect(d, 0, 46, w, 100, ox, oy, r=18)
        _rect(d, 12, 14, w - 12, 44, ox, oy, r=6, fill=0)
        _rect(d, 12, 56, w - 12, 86, ox, oy, r=6, fill=0)
        return im, adv
    if ch == "9":
        w, adv = 44.0, 49.0
        im, d, ox, oy = _canvas(w, pad)
        _rect(d, 0, 0, w, 100, ox, oy, r=19)
        _rect(d, 14, 15, w - 14, 85, ox, oy, r=6, fill=0)
        _rect(d, 0, 56, w - 14, 74, ox, oy, fill=0)
        _rect(d, 0, 44, w, 58, ox, oy)
        _rect(d, 14, 15, w - 14, 44, ox, oy, r=5, fill=0)
        return im, adv
    return None


_DRAWERS = {
    "club_arsenal": _draw_arsenal,
    "club_mancity": _draw_mancity,
    "club_bvb": _draw_bvb,
    "club_schalke": _draw_schalke,
}


def render_custom_glyph(font_name: str, cap_px: int, ch: str) -> tuple[Image.Image | None, int, int, float] | None:
    """Return (im, ox, oy, advance) for a custom club glyph, or None to fall back to the paired TTF."""
    drawer = _DRAWERS.get(font_name)
    if not drawer:
        return None
    res = drawer(ch)
    if res is None:
        return None
    im, adv_units = res
    pad = 5.0 if font_name == "club_bvb" else 4.0
    return _finalize(im, adv_units, pad, cap_px)
