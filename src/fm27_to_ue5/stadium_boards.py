"""Stadium scoreboard graphics: per-club board specs -> baked art for the UE5 plugin.

A spec (board_specs/<stadium id>.json, format in board_specs/FORMAT.md) describes how the real
board at that ground looks. `bake` writes stadiums/<id>/board/ (board.json + PNGs) which
FM27LiveBridge composites at runtime whenever the score or clock changes. `preview` composites
the same baked files in Python, so a preview shows what the plugin will draw.

Fonts come from the Windows install and crests from the user's own logo pack. Both only ever end
up in gitignored folders.
"""

from __future__ import annotations

import argparse
import functools
import json
import math
import re
import unicodedata
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

from fm27_to_ue5 import board_fonts

REPO = Path(__file__).resolve().parents[2]
SPEC_DIR = Path(__file__).resolve().parent / "board_specs"
STADIUMS_DIR = REPO / "stadiums"
LOGOS_DIR = REPO / "assets" / "generated" / "board_logos"
CREST_ROOT = Path("E:/Sports Interactive/Football Manager 27/graphics/logos")
CLUBS_FILE = SPEC_DIR / "clubs.json"
SCREENS_FILE = SPEC_DIR / "screens.json"
ALIASES_FILE = SPEC_DIR / "aliases.json"  # same ground under another stadium id
HOME_CLUBS_FILE = SPEC_DIR / "home_clubs.json"  # stadium id -> id of the club that plays there
NOT_SPECS = {"clubs.json", "home_clubs.json", "screens.json", "screen_overrides.json", "aliases.json"}
WIN_FONTS = Path("C:/Windows/Fonts")

TOKEN = re.compile(r"\{(HN|AN|HC|AC|HS|AS|MM2|MM|SS|ADD|P)\}")
NAME_TOKENS = {"HN", "AN", "HC", "AC"}
REQUIRED_STATES = ("normal", "goal")
OPTIONAL_STATES = ("goal_away", "half_time", "full_time")
ALL_STATES = REQUIRED_STATES + OPTIONAL_STATES
STATE_SOURCES = {"replica", "extrapolation", "fresh"}
STATE_PHOTO_KEYS = {
    "normal": "live",
    "goal": "goal_home",
    "goal_away": "goal_away",
    "half_time": "half_time",
    "full_time": "full_time",
}
DIGIT_CHARS = "0123456789:'+-.| "
NAME_CHARS = DIGIT_CHARS + "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz&/()!?,’" + "".join(
    chr(c) for c in range(0xC0, 0x180) if c not in (0xD7, 0xF7))
MIN_CONDENSE = 0.6
DOT_CELL_PX = 8

# name -> (file, variation axes or None)
FONTS = {
    "din": ("bahnschrift.ttf", (400, 100)),
    "din_bold": ("bahnschrift.ttf", (700, 100)),
    "din_semi": ("bahnschrift.ttf", (600, 87)),
    "din_cond": ("bahnschrift.ttf", (700, 75)),
    "din_cond_light": ("bahnschrift.ttf", (400, 75)),
    "arial": ("arial.ttf", None),
    "arial_bold": ("arialbd.ttf", None),
    "arial_black": ("ariblk.ttf", None),
    "arial_narrow": ("ARIALNB.TTF", None),
    "impact": ("impact.ttf", None),
    "segoe_bold": ("segoeuib.ttf", None),
    "segoe_black": ("seguibl.ttf", None),
    "segoe_black_italic": ("seguibli.ttf", None),
    "gothic_bold": ("GOTHICB.TTF", None),
    "verdana_bold": ("verdanab.ttf", None),
    "tahoma_bold": ("tahomabd.ttf", None),
    "trebuchet_bold": ("trebucbd.ttf", None),
    "georgia_bold": ("georgiab.ttf", None),
    "georgia": ("georgia.ttf", None),
    "times": ("times.ttf", None),
    "times_bold": ("timesbd.ttf", None),
    "baskerville": ("BASKVILL.TTF", None),
    "palatino": ("pala.ttf", None),
    "palatino_bold": ("palab.ttf", None),
    "mono_bold": ("consolab.ttf", None),
    "arial_bold_italic": ("arialbi.ttf", None),
    "dot": (None, None),  # 5x7 LED matrix font, drawn here
    "club_arsenal": (None, None),
    "club_mancity": (None, None),
    "club_bvb": (None, None),
    "club_schalke": (None, None),
}

_DOT_ROWS = {
    "0": "0E 11 13 15 19 11 0E", "1": "04 0C 04 04 04 04 0E", "2": "0E 11 01 02 04 08 1F", "3": "1F 02 04 02 01 11 0E",
    "4": "02 06 0A 12 1F 02 02", "5": "1F 10 1E 01 01 11 0E", "6": "06 08 10 1E 11 11 0E", "7": "1F 01 02 04 08 08 08",
    "8": "0E 11 11 0E 11 11 0E", "9": "0E 11 11 0F 01 02 0C", "A": "0E 11 11 1F 11 11 11", "B": "1E 11 11 1E 11 11 1E",
    "C": "0E 11 10 10 10 11 0E", "D": "1C 12 11 11 11 12 1C", "E": "1F 10 10 1E 10 10 1F", "F": "1F 10 10 1E 10 10 10",
    "G": "0E 11 10 17 11 11 0F", "H": "11 11 11 1F 11 11 11", "I": "0E 04 04 04 04 04 0E", "J": "07 02 02 02 02 12 0C",
    "K": "11 12 14 18 14 12 11", "L": "10 10 10 10 10 10 1F", "M": "11 1B 15 15 11 11 11", "N": "11 11 19 15 13 11 11",
    "O": "0E 11 11 11 11 11 0E", "P": "1E 11 11 1E 10 10 10", "Q": "0E 11 11 11 15 12 0D", "R": "1E 11 11 1E 14 12 11",
    "S": "0F 10 10 0E 01 01 1E", "T": "1F 04 04 04 04 04 04", "U": "11 11 11 11 11 11 0E", "V": "11 11 11 11 11 0A 04",
    "W": "11 11 11 15 15 15 0A", "X": "11 11 0A 04 0A 11 11", "Y": "11 11 11 0A 04 04 04", "Z": "1F 01 02 04 08 10 1F",
    ":": "00 04 00 00 00 04 00", "-": "00 00 00 1F 00 00 00", "'": "04 04 08 00 00 00 00", "+": "00 04 04 1F 04 04 00",
    ".": "00 00 00 00 00 0C 0C", "!": "04 04 04 04 04 00 04", "/": "00 01 02 04 08 10 00", "&": "0C 12 14 08 15 12 0D",
    "|": "04 04 04 04 04 04 04", " ": "00 00 00 00 00 00 00",
}


class SpecError(ValueError):
    pass


def _rgba(value: str, alpha: float = 1.0) -> tuple[int, int, int, int]:
    if not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        raise SpecError(f"colour must look like #RRGGBB, got {value!r}")
    return (int(value[1:3], 16), int(value[3:5], 16), int(value[5:7], 16), round(255 * alpha))


@functools.lru_cache(maxsize=None)
def _font(name: str, size: int) -> ImageFont.FreeTypeFont:
    file, axes = FONTS[name]
    font = ImageFont.truetype(str(WIN_FONTS / file), size)
    if axes:
        font.set_variation_by_axes(list(axes))
    return font


@functools.lru_cache(maxsize=None)
def _font_for_cap(name: str, cap_px: int) -> ImageFont.FreeTypeFont:
    """Font whose digit/capital height is cap_px, so a text box is as tall as its letters."""
    box = _font(name, 400).getbbox("H0", anchor="ls")
    return _font(name, max(4, round(400 * cap_px / -box[1])))


def _dot_scale(cap_px: int) -> int:
    return max(1, cap_px // 7)


def _glyph(font: str, cap_px: int, ch: str, stretch: float = 1.0, slant: float = 0.0) -> tuple[Image.Image | None, int, int, float]:
    """Return (alpha image or None, x offset, y offset of its top from the baseline, advance)."""
    if font in board_fonts.CUSTOM_FONTS:
        custom = board_fonts.render_custom_glyph(font, cap_px, ch)
        if custom is not None:
            im, ox, oy, advance = custom
            if im is not None and abs(stretch - 1.0) > 1e-3:
                new_w = max(1, round(im.width * stretch))
                im = im.resize((new_w, im.height), Image.LANCZOS)
                ox = round(ox * stretch)
            advance *= stretch
            if im is not None and abs(slant) > 1e-3:
                y_base = -oy
                y_top_shift = slant * (0 - y_base)
                y_bot_shift = slant * (im.height - y_base)
                pad_left = max(0, int(math.ceil(-min(y_top_shift, y_bot_shift, 0.0))) + 1)
                pad_right = max(0, int(math.ceil(max(y_top_shift, y_bot_shift, 0.0))) + 1)
                new_w = im.width + pad_left + pad_right
                c = -pad_left - slant * y_base
                im = im.transform((new_w, im.height), Image.AFFINE, (1.0, slant, c, 0.0, 1.0, 0.0), resample=Image.BILINEAR)
                ox -= pad_left
            return im, ox, oy, advance
        # Non-digit characters fall back cleanly to the paired base TTF.
        font = board_fonts.CUSTOM_FONTS[font]
    if font == "dot":
        key = ch if ch in _DOT_ROWS else _strip_accent(ch).upper()
        rows = [int(v, 16) for v in _DOT_ROWS.get(key, _DOT_ROWS[" "]).split()]
        scale = _dot_scale(cap_px)
        if key == " ":
            return None, 0, 0, 4 * scale * stretch
        im = Image.new("L", (5, 7))
        im.putdata([255 if row >> (4 - x) & 1 else 0 for row in rows for x in range(5)])
        im = im.resize((max(1, round(5 * scale * stretch)), 7 * scale), Image.NEAREST)
        return im, 0, -7 * scale, 6 * scale * stretch
    f = _font_for_cap(font, cap_px)
    left, top, right, bottom = f.getbbox(ch, anchor="ls")
    advance = f.getlength(ch) * stretch
    if right <= left or bottom <= top:
        return None, 0, 0, advance
    im = Image.new("L", (right - left, bottom - top))
    ImageDraw.Draw(im).text((-left, -top), ch, fill=255, font=f, anchor="ls")
    ox, oy = left, top
    if abs(stretch - 1.0) > 1e-3:
        new_w = max(1, round(im.width * stretch))
        im = im.resize((new_w, im.height), Image.LANCZOS)
        ox = round(left * stretch)
    if abs(slant) > 1e-3:
        # Horizontal shear anchored at the baseline (y_img = -oy).
        # Positive slant tilts the top of the glyph to the right (italic).
        y_base = -oy
        # In output coords: x_out = x_in + slant * (y_base - y_in)
        # Inverse mapping for PIL AFFINE (x_in = a*x_out + b*y_out + c):
        # x_in = x_out + slant * (y_out - y_base)
        y_top_shift = slant * (0 - y_base)
        y_bot_shift = slant * (im.height - y_base)
        dx_min = min(y_top_shift, y_bot_shift, 0.0)
        dx_max = max(y_top_shift, y_bot_shift, 0.0)
        pad_left = max(0, int(math.ceil(-dx_min)) + 1)
        pad_right = max(0, int(math.ceil(dx_max)) + 1)
        new_w = im.width + pad_left + pad_right
        c = -pad_left - slant * y_base
        im = im.transform((new_w, im.height), Image.AFFINE, (1.0, slant, c, 0.0, 1.0, 0.0), resample=Image.BILINEAR)
        ox -= pad_left
    return im, ox, oy, advance


def _strip_accent(ch: str) -> str:
    return unicodedata.normalize("NFD", ch)[0]


def draw_run(dst: Image.Image, glyphs: list, box: tuple[float, float, float, float], align: str, color, crisp: bool) -> None:
    """Draw glyphs into box (px). Too-wide text is condensed to MIN_CONDENSE, then shrunk.

    FM27LiveBridgeActor_Boards.cpp repeats this arithmetic: change both together.
    """
    x, y, w, h = box
    width = sum(g[3] for g in glyphs)
    if width <= 0:
        return
    sx = min(1.0, w / width)
    sy = 1.0 if sx >= MIN_CONDENSE else sx / MIN_CONDENSE
    pen = x + {"l": 0.0, "c": (w - width * sx) / 2, "r": w - width * sx}[align]
    base = y + h - (h - h * sy) / 2
    solid = Image.new("RGBA", dst.size, color)
    mask = Image.new("L", dst.size)
    for im, ox, oy, adv in glyphs:
        if im is not None:
            gw, gh = max(1, round(im.width * sx)), max(1, round(im.height * sy))
            scaled = im if (gw, gh) == im.size else im.resize((gw, gh), Image.NEAREST if crisp else Image.BILINEAR)
            at = (round(pen + ox * sx), round(base + oy * sy))
            region = Image.new("L", dst.size)
            region.paste(scaled, at)
            mask = ImageChops.lighter(mask, region)
        pen += adv * sx
    if color[3] != 255:
        mask = mask.point(lambda v: v * color[3] // 255)
    dst.paste(solid, (0, 0), mask)


# ---------------------------------------------------------------- spec


def load_spec(stadium_id: str) -> dict:
    aliases = json.loads(ALIASES_FILE.read_text(encoding="utf-8")) if ALIASES_FILE.is_file() else {}
    spec_id = aliases.get(stadium_id, stadium_id)
    spec = json.loads((SPEC_DIR / f"{spec_id}.json").read_text(encoding="utf-8"))
    validate(spec)
    spec["club_id"] = json.loads(HOME_CLUBS_FILE.read_text(encoding="utf-8")).get(spec_id, 0)
    return spec


def validate(spec: dict) -> None:
    size = spec.get("size")
    if not (isinstance(size, list) and len(size) == 2 and all(isinstance(v, int) and 16 <= v <= 2048 for v in size)):
        raise SpecError("size must be [width_px, height_px], each 16..2048")
    if spec.get("dots") and max(size) * DOT_CELL_PX > 2048:
        raise SpecError(f"a dot board is at most {2048 // DOT_CELL_PX} LEDs wide or tall")
    for state in ALL_STATES:
        if state not in spec:
            if state in REQUIRED_STATES:
                raise SpecError(f"{state} must be a non-empty list of layers")
            continue
        layers = spec.get(state)
        if not isinstance(layers, list) or not layers:
            raise SpecError(f"{state} must be a non-empty list of layers")
        seen_dynamic = False
        for i, layer in enumerate(layers):
            where = f"{state}[{i}]"
            kind = layer.get("t")
            if kind not in ("rect", "ellipse", "poly", "dial", "text", "crest", "line", "stripes", "text_pattern", "image"):
                raise SpecError(f"{where}: unknown layer type {kind!r}")
            if kind in ("poly", "line"):
                min_pts = 3 if kind == "poly" else 2
                if len(layer.get("points", [])) < min_pts:
                    raise SpecError(f"{where}: {kind} needs {min_pts} or more points")
            else:
                box = layer.get("box")
                if not (isinstance(box, list) and len(box) == 4 and all(isinstance(v, (int, float)) for v in box) and box[2] > 0 and box[3] > 0):
                    raise SpecError(f"{where}: box must be [x, y, w, h] as fractions of the screen")
            if kind in ("text", "text_pattern"):
                if layer.get("font") not in FONTS:
                    raise SpecError(f"{where}: unknown font {layer.get('font')!r}, use one of {sorted(FONTS)}")
                if kind == "text" and layer.get("align", "c") not in ("l", "c", "r"):
                    raise SpecError(f"{where}: align must be l, c or r")
                _rgba(layer.get("color"))
                if kind == "text":
                    left = TOKEN.sub("", layer.get("s", ""))
                    if "{" in left or "}" in left:
                        raise SpecError(f"{where}: unknown token in {layer.get('s')!r}")
                if "stretch" in layer and not (0.25 <= float(layer["stretch"]) <= 4.0):
                    raise SpecError(f"{where}: stretch must be 0.25..4.0")
                if "slant" in layer and not (-1.0 <= float(layer["slant"]) <= 1.0):
                    raise SpecError(f"{where}: slant must be -1.0..1.0")
            if kind == "stripes":
                _rgba(layer.get("color"))
            if kind == "line":
                _rgba(layer.get("stroke"))
            if kind == "image":
                if not isinstance(layer.get("src"), str) or not layer["src"]:
                    raise SpecError(f"{where}: image requires non-empty src")
                if "tint" in layer:
                    _rgba(layer["tint"])
            if kind == "crest" and layer.get("side") not in ("home", "away"):
                raise SpecError(f"{where}: crest side must be home or away")
            if kind in ("rect", "ellipse", "poly", "dial"):
                has_fill = "fill" in layer
                has_stroke = "stroke" in layer
                if kind == "dial" and not has_fill:
                    raise SpecError(f"{where}: dial requires fill")
                if not has_fill and not has_stroke and "stops" not in layer:
                    raise SpecError(f"{where}: {kind} requires fill, stops or stroke")
                if has_fill:
                    _rgba(layer["fill"])
                if has_stroke:
                    _rgba(layer["stroke"])
                if "stops" in layer:
                    stops = layer["stops"]
                    if not isinstance(stops, list) or len(stops) < 2:
                        raise SpecError(f"{where}: stops must be a list of [pos, '#RRGGBB']")
                    for pos, col in stops:
                        float(pos)
                        _rgba(col)
            dynamic = _is_dynamic(layer)
            if seen_dynamic and not dynamic:
                raise SpecError(f"{where}: static layers must come before every crest and every text with a {{token}}")
            seen_dynamic = seen_dynamic or dynamic
    tokens = {t for layer in spec["normal"] for t in TOKEN.findall(layer.get("s", ""))}
    if not {"HS", "AS"} <= tokens:
        raise SpecError("normal must show {HS} and {AS}")
    for key in ("home_name", "home_code", "away_word"):
        if not isinstance(spec.get(key), str) or (key == "away_word" and not spec[key]):
            raise SpecError(f"{key} is required")
    if "state_source" in spec:
        ss = spec["state_source"]
        if not isinstance(ss, dict):
            raise SpecError("state_source must be a dict mapping state names to replica/extrapolation/fresh")
        for st, src in ss.items():
            if st not in ALL_STATES:
                raise SpecError(f"state_source: unknown state {st!r}")
            if src not in STATE_SOURCES:
                raise SpecError(f"state_source[{st!r}]: must be one of {sorted(STATE_SOURCES)}, got {src!r}")
    if "state_photos" in spec:
        sp = spec["state_photos"]
        if not isinstance(sp, dict):
            raise SpecError("state_photos must be a dict mapping state names to filename(s)")
        for st, val in sp.items():
            if st not in ALL_STATES:
                raise SpecError(f"state_photos: unknown state {st!r}")
            if isinstance(val, str):
                continue
            if isinstance(val, list) and all(isinstance(v, str) for v in val):
                continue
            raise SpecError(f"state_photos[{st!r}]: must be a filename string or list of strings")
    if "sample_states" in spec:
        sd = spec["sample_states"]
        if not isinstance(sd, dict):
            raise SpecError("sample_states must be a dict mapping state names to sample value dicts")
        for st, val in sd.items():
            if st not in ALL_STATES or not isinstance(val, dict):
                raise SpecError(f"sample_states[{st!r}]: key must be a valid state and value must be a dict")


def _is_dynamic(layer: dict) -> bool:
    return layer["t"] == "crest" or (layer["t"] == "text" and bool(TOKEN.search(layer["s"])))


def _px(box, size) -> tuple[float, float, float, float]:
    return box[0] * size[0], box[1] * size[1], box[2] * size[0], box[3] * size[1]


def _gradient_paint(size: tuple[int, int], bbox: tuple[float, float, float, float], layer: dict) -> Image.Image:
    """Create a full-canvas RGBA gradient image mapped across bbox (px)."""
    w_img, h_img = size
    x, y, bw, bh = bbox
    if "stops" in layer:
        stops = sorted(((float(p), _rgba(c)) for p, c in layer["stops"]), key=lambda it: it[0])
    else:
        a = _rgba(layer["fill"])
        b = _rgba(layer["fill2"])
        stops = [(0.0, a), (1.0, b)]
    xs = np.linspace(0.0, 1.0, max(1, round(bw)), dtype=np.float32)
    ys = np.linspace(0.0, 1.0, max(1, round(bh)), dtype=np.float32)
    gx, gy = np.meshgrid(xs, ys)
    if "angle" in layer:
        rad = math.radians(float(layer["angle"]))
        dx, dy = math.cos(rad), math.sin(rad)
        proj = (gx - 0.5) * dx + (gy - 0.5) * dy
        pmin, pmax = float(proj.min()), float(proj.max())
        t = (proj - pmin) / max(1e-6, pmax - pmin)
    else:
        direction = layer.get("dir", "v")
        if direction == "h":
            t = gx
        elif direction == "d":
            t = 0.5 * (gx + gy)
        elif direction == "d2":
            t = 0.5 * (gx + (1.0 - gy))
        elif direction == "r":
            cx, cy = layer.get("center", [0.5, 0.5])
            rf = float(layer.get("radius_frac", 0.7))
            # Aspect-corrected radial distance across bbox
            aspect = max(1e-3, bw / max(1.0, bh))
            dist = np.hypot((gx - cx) * aspect, gy - cy) / max(1e-4, rf * max(aspect, 1.0))
            t = np.clip(dist, 0.0, 1.0)
        else:
            t = gy
    pos = np.array([s[0] for s in stops], dtype=np.float32)
    cols = np.array([s[1] for s in stops], dtype=np.float32)
    out = np.empty((t.shape[0], t.shape[1], 4), dtype=np.uint8)
    for ch in range(4):
        out[:, :, ch] = np.clip(np.interp(t, pos, cols[:, ch]).round(), 0, 255).astype(np.uint8)
    ramp = Image.fromarray(out, mode="RGBA")
    paint = Image.new("RGBA", size, stops[0][1])
    paint.paste(ramp, (round(x), round(y)))
    return paint


def _apply_blur(im: Image.Image, layer: dict, size: tuple[int, int]) -> Image.Image:
    blur = float(layer.get("blur", 0.0))
    if blur > 0.0:
        return im.filter(ImageFilter.GaussianBlur(radius=blur * size[1]))
    return im


def _paste_alpha(dst: Image.Image, paint: Image.Image, mask: Image.Image, alpha: float = 1.0) -> None:
    if alpha < 1.0:
        mask = mask.point(lambda v: round(v * alpha))
    layer_img = paint.copy()
    layer_img.putalpha(mask)
    dst.alpha_composite(layer_img)


def _draw_static(dst: Image.Image, layer: dict, crisp: bool) -> None:
    size = dst.size
    kind = layer["t"]
    alpha = float(layer.get("alpha", 1.0))
    ss = 1 if crisp else 2
    blur = float(layer.get("blur", 0.0))
    if kind == "text":
        x, y, w, h = _px(layer["box"], size)
        stretch = float(layer.get("stretch", 1.0))
        slant = float(layer.get("slant", 0.0))
        angle = float(layer.get("angle", 0.0))
        glyphs = [_glyph(layer["font"], max(1, round(h)), c, stretch=stretch, slant=slant) for c in layer["s"]]
        tmp = Image.new("RGBA", size, (0, 0, 0, 0))
        draw_run(tmp, glyphs, (x, y, w, h), layer.get("align", "c"), _rgba(layer["color"], alpha), crisp)
        if abs(angle) > 1e-3:
            tmp = tmp.rotate(angle, resample=Image.BICUBIC, center=(x + w / 2, y + h / 2))
        if "shadow" in layer:
            sh = layer["shadow"]
            s_dx = float(sh.get("dx", 0.0)) * size[1]
            s_dy = float(sh.get("dy", 0.006)) * size[1]
            s_blur = float(sh.get("blur", 0.008)) * size[1]
            s_col = _rgba(sh.get("color", "#000000"), float(sh.get("alpha", 0.6)))
            s_alpha = tmp.getchannel("A")
            if s_blur > 0.0:
                s_alpha = s_alpha.filter(ImageFilter.GaussianBlur(radius=s_blur))
            s_alpha = s_alpha.point(lambda v: v * s_col[3] // 255)
            sh_img = Image.new("RGBA", size, (0, 0, 0, 0))
            sh_fill = Image.new("RGBA", size, (s_col[0], s_col[1], s_col[2], 255))
            sh_img.paste(sh_fill, (round(s_dx), round(s_dy)), s_alpha)
            dst.alpha_composite(sh_img)
        if blur > 0.0:
            tmp = _apply_blur(tmp, layer, size)
        dst.alpha_composite(tmp)
        return
    if kind == "image":
        src_path = Path(layer["src"])
        if not src_path.is_absolute():
            cand = LOGOS_DIR / src_path
            src_path = cand if cand.is_file() else (REPO / src_path)
        if not src_path.is_file():
            print(f"[stadium_boards] warning: image not found: {src_path}")
            return
        im = Image.open(src_path).convert("RGBA")
        if "tint" in layer:
            tr, tg, tb, _ = _rgba(layer["tint"])
            a_ch = im.getchannel("A")
            tinted = Image.new("RGBA", im.size, (tr, tg, tb, 255))
            tinted.putalpha(a_ch)
            im = tinted
        bx, by, bw, bh = _px(layer["box"], size)
        fit_mode = layer.get("fit", "contain")
        scale = max(bw / im.width, bh / im.height) if fit_mode == "cover" else min(bw / im.width, bh / im.height)
        nw, nh = max(1, round(im.width * scale)), max(1, round(im.height * scale))
        im = im.resize((nw, nh), Image.LANCZOS)
        if fit_mode == "cover":
            cx0 = max(0, (nw - round(bw)) // 2)
            cy0 = max(0, (nh - round(bh)) // 2)
            im = im.crop((cx0, cy0, cx0 + round(bw), cy0 + round(bh)))
        angle = float(layer.get("angle", 0.0))
        if abs(angle) > 1e-3:
            im = im.rotate(angle, resample=Image.BICUBIC, expand=True)
        if alpha < 1.0:
            im.putalpha(im.getchannel("A").point(lambda v: round(v * alpha)))
        px = round(bx + (bw - im.width) / 2)
        py = round(by + (bh - im.height) / 2)
        layer_img = Image.new("RGBA", size, (0, 0, 0, 0))
        layer_img.paste(im, (px, py), im)
        dst.alpha_composite(layer_img)
        return
    if kind == "line":
        pts = [(p[0] * size[0] * ss, p[1] * size[1] * ss) for p in layer["points"]]
        sw = max(1, round(float(layer.get("stroke_w", 0.006)) * size[1] * ss))
        mask = Image.new("L", (size[0] * ss, size[1] * ss))
        ImageDraw.Draw(mask).line(pts, fill=255, width=sw, joint="curve")
        if ss > 1:
            mask = mask.resize(size, Image.BOX)
        paint = Image.new("RGBA", size, _rgba(layer["stroke"]))
        if alpha < 1.0:
            mask = mask.point(lambda v: round(v * alpha))
        layer_img = paint.copy()
        layer_img.putalpha(mask)
        if blur > 0.0:
            layer_img = _apply_blur(layer_img, layer, size)
        dst.alpha_composite(layer_img)
        return
    if kind == "stripes":
        bx, by, bw, bh = _px(layer["box"], size)
        ang = float(layer.get("angle", 0.0))
        pitch = max(2.0, float(layer.get("pitch", 0.08)) * size[1])
        stripe_w = max(1.0, pitch * float(layer.get("width", 0.5)))
        diag = int(math.hypot(size[0], size[1]) * 1.4)
        pat = Image.new("L", (diag, diag), 0)
        pd = ImageDraw.Draw(pat)
        y_pos = 0.0
        while y_pos < diag:
            pd.rectangle([0, y_pos, diag, y_pos + stripe_w], fill=255)
            y_pos += pitch
        pat = pat.rotate(ang, resample=Image.BILINEAR)
        px0 = (pat.width - size[0]) // 2
        py0 = (pat.height - size[1]) // 2
        pat = pat.crop((px0, py0, px0 + size[0], py0 + size[1]))
        clip = Image.new("L", size, 0)
        cd = ImageDraw.Draw(clip)
        if "clip_poly" in layer:
            cd.polygon([(p[0] * size[0], p[1] * size[1]) for p in layer["clip_poly"]], fill=255)
        else:
            cd.rectangle([bx, by, bx + bw, by + bh], fill=255)
        mask = ImageChops.multiply(pat, clip)
        if alpha < 1.0:
            mask = mask.point(lambda v: round(v * alpha))
        paint = Image.new("RGBA", size, _rgba(layer["color"]))
        layer_img = paint.copy()
        layer_img.putalpha(mask)
        if blur > 0.0:
            layer_img = _apply_blur(layer_img, layer, size)
        dst.alpha_composite(layer_img)
        return
    if kind == "text_pattern":
        bx, by, bw, bh = _px(layer["box"], size)
        cap_px = max(6, round(float(layer.get("size", 0.12)) * size[1]))
        stretch = float(layer.get("stretch", 1.0))
        slant = float(layer.get("slant", 0.0))
        ang = float(layer.get("angle", 0.0))
        step_x = max(8.0, float(layer.get("step_x", 0.25)) * size[0])
        step_y = max(8.0, float(layer.get("step_y", 0.2)) * size[1])
        stagger = float(layer.get("stagger", 0.5)) * step_x
        glyphs = [_glyph(layer["font"], cap_px, c, stretch=stretch, slant=slant) for c in layer["s"]]
        text_w = sum(g[3] for g in glyphs)
        diag = int(math.hypot(size[0], size[1]) * 1.4)
        tile = Image.new("RGBA", (diag, diag), (0, 0, 0, 0))
        col = _rgba(layer["color"], alpha)
        row_idx = 0
        yy = -cap_px
        while yy < diag + cap_px:
            xx = -text_w + (stagger if row_idx % 2 else 0.0)
            while xx < diag + text_w:
                draw_run(tile, glyphs, (xx, yy, max(1.0, text_w), cap_px), "l", col, crisp)
                xx += step_x
            yy += step_y
            row_idx += 1
        if abs(ang) > 1e-3:
            tile = tile.rotate(ang, resample=Image.BILINEAR)
        px0 = (tile.width - size[0]) // 2
        py0 = (tile.height - size[1]) // 2
        tile = tile.crop((px0, py0, px0 + size[0], py0 + size[1]))
        clip = Image.new("L", size, 0)
        ImageDraw.Draw(clip).rectangle([bx, by, bx + bw, by + bh], fill=255)
        tile.putalpha(ImageChops.multiply(tile.getchannel("A"), clip))
        if blur > 0.0:
            tile = _apply_blur(tile, layer, size)
        dst.alpha_composite(tile)
        return
    mask = Image.new("L", (size[0] * ss, size[1] * ss))
    d = ImageDraw.Draw(mask)
    if kind == "poly":
        pts = [(p[0] * size[0] * ss, p[1] * size[1] * ss) for p in layer["points"]]
        d.polygon(pts, fill=255)
        xs, ys = [p[0] for p in layer["points"]], [p[1] for p in layer["points"]]
        x, y, w, h = _px((min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)), size)
    else:
        x, y, w, h = _px(layer["box"], size)
        xy = [x * ss, y * ss, (x + w) * ss - 1, (y + h) * ss - 1]
        if kind == "rect":
            d.rounded_rectangle(xy, radius=float(layer.get("radius", 0.0)) * size[1] * ss, fill=255)
        else:
            if kind == "dial":
                r = min(w, h) / 2
                xy = [(x + w / 2 - r) * ss, (y + h / 2 - r) * ss, (x + w / 2 + r) * ss, (y + h / 2 + r) * ss]
            d.ellipse(xy, fill=255)
    if "fill" in layer or "stops" in layer:
        fill_mask = mask.resize(size, Image.BOX) if ss > 1 else mask
        if "fill2" in layer or "stops" in layer:
            paint = _gradient_paint(size, (x, y, w, h), layer)
        else:
            paint = Image.new("RGBA", size, _rgba(layer["fill"]))
        if blur > 0.0:
            m = fill_mask.filter(ImageFilter.GaussianBlur(radius=blur * size[1]))
            _paste_alpha(dst, paint, m, alpha)
        else:
            _paste_alpha(dst, paint, fill_mask, alpha)
    if "stroke" in layer:
        sw = max(1, round(float(layer.get("stroke_w", 0.008)) * size[1] * ss))
        s_alpha = float(layer.get("stroke_alpha", alpha))
        s_mask = Image.new("L", (size[0] * ss, size[1] * ss))
        sd = ImageDraw.Draw(s_mask)
        if kind == "poly":
            pts = [(p[0] * size[0] * ss, p[1] * size[1] * ss) for p in layer["points"]]
            sd.line(pts + [pts[0]], fill=255, width=sw, joint="curve")
        elif kind == "rect":
            xy = [x * ss, y * ss, (x + w) * ss - 1, (y + h) * ss - 1]
            sd.rounded_rectangle(xy, radius=float(layer.get("radius", 0.0)) * size[1] * ss, outline=255, width=sw)
        else:
            xy = [x * ss, y * ss, (x + w) * ss - 1, (y + h) * ss - 1]
            if kind == "dial":
                r = min(w, h) / 2
                xy = [(x + w / 2 - r) * ss, (y + h / 2 - r) * ss, (x + w / 2 + r) * ss, (y + h / 2 + r) * ss]
            sd.ellipse(xy, outline=255, width=sw)
        if ss > 1:
            s_mask = s_mask.resize(size, Image.BOX)
        s_paint = Image.new("RGBA", size, _rgba(layer["stroke"]))
        _paste_alpha(dst, s_paint, s_mask, s_alpha)
    if kind == "dial":
        d = ImageDraw.Draw(dst)
        hand = _rgba(layer.get("color", "#FFFFFF"))
        cx, cy, r = x + w / 2, y + h / 2, min(w, h) / 2
        for k in range(12):
            s, c = math.sin(k * math.pi / 6), -math.cos(k * math.pi / 6)
            d.line([cx + s * r * 0.82, cy + c * r * 0.82, cx + s * r * 0.95, cy + c * r * 0.95], fill=hand, width=max(1, round(r * 0.05)))
        for turn, length, thick in ((19.75 / 12, 0.5, 0.09), (45 / 60, 0.78, 0.06)):
            s, c = math.sin(turn * 2 * math.pi), -math.cos(turn * 2 * math.pi)
            d.line([cx, cy, cx + s * r * length, cy + c * r * length], fill=hand, width=max(1, round(r * thick)))


# ---------------------------------------------------------------- bake


def bake(spec: dict, out_dir: Path, screens: list[dict] | None = None) -> dict:
    """Write board.json, normal.png, goal.png and glyphs.png. Returns the runtime document."""
    validate(spec)
    size = tuple(spec["size"])
    crisp = bool(spec.get("dots"))
    out_dir.mkdir(parents=True, exist_ok=True)
    sets: dict[tuple[str, int, bool], int] = {}
    doc = {
        "version": 1, "size": list(size), "dot_cell_px": DOT_CELL_PX if crisp else 0,
        "home_name": spec["home_name"], "home_code": spec["home_code"], "away_word": spec["away_word"],
        "away_code_word": spec.get("away_code_word", spec["away_word"]), "club_id": int(spec.get("club_id") or 0), "screens": screens or [], "states": {}, "glyph_sets": [],
    }
    active_states = [s for s in ALL_STATES if s in spec]
    for state in active_states:
        canvas = Image.new("RGBA", size, (0, 0, 0, 255))
        dynamic = []
        for layer in spec[state]:
            if not _is_dynamic(layer):
                _draw_static(canvas, layer, crisp)
                continue
            box = [round(v, 2) for v in _px(layer["box"], size)]
            if layer["t"] == "crest":
                entry = {"t": "crest", "side": layer["side"], "box": box}
                if layer.get("mono"):
                    entry["mono"] = True
                dynamic.append(entry)
                continue
            tokens = set(TOKEN.findall(layer["s"]))
            stretch = round(float(layer.get("stretch", 1.0)), 3)
            slant = round(float(layer.get("slant", 0.0)), 3)
            key = (layer["font"], max(1, round(box[3])), bool(tokens & NAME_TOKENS), stretch, slant)
            index = sets.setdefault(key, len(sets))
            color = _rgba(layer["color"], float(layer.get("alpha", 1.0)))
            dynamic.append({"t": "text", "s": layer["s"], "box": box, "align": layer.get("align", "c"), "color": list(color),
                            "upper": bool(layer.get("upper", True)), "glyphs": index})
        canvas.convert("RGB").save(out_dir / f"{state}.png")
        doc["states"][state] = {"bg": f"{state}.png", "dynamic": dynamic}
    extra = "".join(sorted({c for state in active_states for layer in spec[state] if _is_dynamic(layer) and layer["t"] == "text"
                            for c in TOKEN.sub("", layer["s"])} | set(spec["home_name"] + spec["home_code"] + spec["away_word"])))
    rendered = []
    for (font, cap, names, stretch, slant), _ in sorted(sets.items(), key=lambda kv: kv[1]):
        chars = sorted(set((NAME_CHARS if names else DIGIT_CHARS) + extra + extra.upper()))
        rendered.append({c: _glyph(font, cap, c, stretch=stretch, slant=slant) for c in chars})
    atlas, tables = _pack(rendered)
    atlas.convert("RGB").save(out_dir / "glyphs.png")
    doc["glyph_sets"] = tables
    (out_dir / "board.json").write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return doc


def _pack(rendered: list[dict]) -> tuple[Image.Image, list[list]]:
    width = 2048
    items = [(i, c, g) for i, table in enumerate(rendered) for c, g in table.items()]
    # Rows are [code point, x, y, w, h, x offset, y offset, advance]. A list, not an object keyed by letter:
    # Unreal's JSON object keys ignore case, so "A" and "a" would collide.
    tables: list[list] = [[] for _ in rendered]
    placed, x, y, row = [], 0, 0, 0
    for i, c, (im, ox, oy, adv) in sorted(items, key=lambda it: -(it[2][0].height if it[2][0] else 0)):
        if im is None:
            tables[i].append([ord(c), 0, 0, 0, 0, 0, 0, round(adv, 3)])
            continue
        if x + im.width + 1 > width:
            x, y, row = 0, y + row + 1, 0
        placed.append((im, x, y))
        tables[i].append([ord(c), x, y, im.width, im.height, ox, oy, round(adv, 3)])
        x += im.width + 1
        row = max(row, im.height)
    atlas = Image.new("L", (width, max(1, y + row)))
    for im, px, py in placed:
        atlas.paste(im, (px, py))
    return atlas, tables


# ---------------------------------------------------------------- preview


@functools.lru_cache(maxsize=None)
def _crest_dirs() -> tuple[Path, ...]:
    return tuple(CREST_ROOT.glob("*/*/*/Clubs/normal")) + tuple(CREST_ROOT.glob("*/*/Clubs/normal"))


def crest_image(team_id: int) -> Image.Image | None:
    for folder in _crest_dirs():
        path = folder / f"{team_id}.png"
        if team_id and path.is_file():
            return Image.open(path).convert("RGBA")
    return None


def clubs() -> dict[str, dict]:
    return json.loads(CLUBS_FILE.read_text(encoding="utf-8")) if CLUBS_FILE.is_file() else {}


def to_mono_white(im: Image.Image) -> Image.Image:
    """Convert a club crest to crisp white knockout line-art matching real PL/Arsenal scoreboards."""
    rgba = im.convert("RGBA")
    arr = np.asarray(rgba, dtype=np.float32)
    a = arr[..., 3] / 255.0
    lum = (0.299 * arr[..., 0] + 0.587 * arr[..., 1] + 0.114 * arr[..., 2]) / 255.0
    gray = Image.fromarray(np.round(lum * 255.0).astype(np.uint8), mode="L")
    blur = np.asarray(gray.filter(ImageFilter.GaussianBlur(radius=2.5)), dtype=np.float32) / 255.0
    detail = (lum - blur) * 3.0 + 0.5
    out_a = a * np.clip(np.maximum(lum > 0.72, detail > 0.56).astype(np.float32), 0.0, 1.0)
    out = np.zeros((arr.shape[0], arr.shape[1], 4), dtype=np.uint8)
    out[..., :3] = 255
    out[..., 3] = np.round(out_a * 255.0).astype(np.uint8)
    return Image.fromarray(out, mode="RGBA")


def composite(baked_dir: Path, state: str, values: dict, home_id: int = 0, away_id: int = 0) -> Image.Image:
    doc = json.loads((baked_dir / "board.json").read_text(encoding="utf-8"))
    crisp = doc["dot_cell_px"] > 0
    canvas = Image.open(baked_dir / doc["states"][state]["bg"]).convert("RGBA")
    atlas = Image.open(baked_dir / "glyphs.png").convert("L")
    tables = [{chr(row[0]): row[1:] for row in table} for table in doc["glyph_sets"]]
    for item in doc["states"][state]["dynamic"]:
        x, y, w, h = item["box"]
        if item["t"] == "crest":
            im = crest_image(home_id if item["side"] == "home" else away_id)
            if im is None:
                im = Image.new("RGBA", (200, 200))
                ImageDraw.Draw(im).polygon([(30, 15), (170, 15), (170, 110), (100, 190), (30, 110)], fill=(150, 150, 150, 255), outline=(255, 255, 255, 255), width=6)
            im = im.crop(im.getchannel("A").point(lambda v: 255 if v > 8 else 0).getbbox() or (0, 0, im.width, im.height))
            scale = min(w / im.width, h / im.height)
            im = im.resize((max(1, round(im.width * scale)), max(1, round(im.height * scale))), Image.LANCZOS)
            if item.get("mono"):
                im = to_mono_white(im)
            canvas.alpha_composite(im, (max(0, round(x + (w - im.width) / 2)), max(0, round(y + (h - im.height) / 2))))
            continue
        text = TOKEN.sub(lambda m: str(values[m[1]]), item["s"])
        text = text.upper() if item["upper"] else text
        table = tables[item["glyphs"]]
        glyphs = []
        for c in text:
            g = table.get(c) or table.get(_strip_accent(c)) or table[" "]
            glyphs.append((atlas.crop((g[0], g[1], g[0] + g[2], g[1] + g[3])) if g[2] else None, g[4], g[5], g[6]))
        draw_run(canvas, glyphs, (x, y, w, h), item["align"], tuple(item["color"]), crisp)
    if crisp:
        canvas = _expand_dots(canvas, doc["dot_cell_px"])
    return canvas.convert("RGB")


def _expand_dots(im: Image.Image, cell: int) -> Image.Image:
    big = im.resize((im.width * cell, im.height * cell), Image.NEAREST)
    dot = Image.new("L", (cell, cell))
    c = (cell - 1) / 2
    dot.putdata([round(255 * min(1.0, max(0.10, 1.0 + (cell * 0.42 - math.hypot(x - c, y - c))))) for y in range(cell) for x in range(cell)])
    mask = Image.new("L", big.size)
    for yy in range(0, big.height, cell):
        for xx in range(0, big.width, cell):
            mask.paste(dot, (xx, yy))
    out = Image.new("RGBA", big.size, (0, 0, 0, 255))
    out.paste(big, (0, 0), mask)
    return out


def sample_values(spec: dict, state: str = "normal") -> tuple[dict, int, int]:
    s = dict(spec.get("sample", {}))
    if state == "half_time":
        s.setdefault("min", 45)
        s.setdefault("sec", 0)
        s.setdefault("add", 0)
    elif state == "full_time":
        s.setdefault("min", 90)
        s.setdefault("sec", 0)
        s.setdefault("add", 0)
    overrides = spec.get("sample_states", {}).get(state, {})
    if overrides:
        s.update(overrides)
    table = clubs()
    away_id = int(s.get("away_id") or 0)
    away = table.get(str(away_id), {})
    minute = int(s.get("min", 67))
    return ({
        "HN": spec["home_name"] or s.get("home_name", "Home"), "HC": spec["home_code"] or s.get("home_code", "HOM"), "AN": s.get("away_name") or away.get("name") or spec["away_word"],
        "AC": s.get("away_code") or away.get("code") or spec.get("away_code_word", spec["away_word"]), "HS": s.get("hs", 2), "AS": s.get("as", 1),
        "MM": minute, "MM2": f"{minute:02d}", "SS": f"{int(s.get('sec', 14)):02d}", "ADD": f"+{s['add']}" if s.get("add") else "", "P": 1 if minute < 45 else 2,
    }, int(spec.get("club_id") or 0), away_id)


def _pick_state_photo(spec: dict, state: str, photos_dir: Path | None) -> tuple[Path | None, str]:
    if not photos_dir or not photos_dir.is_dir():
        return None, "NO PHOTOS DIR"
    info_path = photos_dir / "info.json"
    info_images = []
    if info_path.is_file():
        info_images = json.loads(info_path.read_text(encoding="utf-8")).get("images", [])
    by_file = {im.get("file"): im for im in info_images if isinstance(im, dict) and im.get("file")}
    declared = spec.get("state_photos", {}).get(state)
    if declared:
        names = [declared] if isinstance(declared, str) else list(declared)
        for name in names:
            cand = photos_dir / name
            if cand.is_file():
                meta = by_file.get(name, {})
                season = meta.get("season", "")
                comp = meta.get("competition", "")
                tag = f"{name}" + (f" ({season})" if season else "") + (f" [{comp}]" if comp else "")
                return cand, tag
    photo_key = STATE_PHOTO_KEYS[state]
    candidates = [
        im for im in info_images
        if im.get("state") == photo_key and im.get("competition") not in ("UEFA", "FIFA", "cup_final")
    ]
    candidates.sort(key=lambda im: (not bool(im.get("clear", False)), -(im.get("board_px", [0, 0])[0])))
    for meta in candidates:
        name = meta.get("file", "")
        cand = photos_dir / name
        if name and cand.is_file():
            season = meta.get("season", "")
            return cand, f"{name}" + (f" ({season})" if season else "")
    return None, "NO NON-GUEST PHOTO"


def _label_bar(im: Image.Image, text: str, bg: tuple[int, int, int]) -> Image.Image:
    bar_h = 26
    out = Image.new("RGB", (im.width, im.height + bar_h), bg)
    out.paste(im, (0, bar_h))
    d = ImageDraw.Draw(out)
    try:
        font = ImageFont.truetype(str(WIN_FONTS / "consolab.ttf"), 14)
    except OSError:
        font = ImageFont.load_default()
    d.text((8, 5), text, fill=(245, 245, 245), font=font)
    return out


def preview(
    stadium_id: str,
    out: Path,
    photo: Path | None,
    work: Path,
    photos_dir: Path | None = None,
    dump_dir: Path | None = None,
) -> Path:
    """Side by side sheet: single-row legacy preview, or multi-row 5-state comparison sheet."""
    spec = load_spec(stadium_id)
    baked = work / stadium_id.replace("/", "~")
    bake(spec, baked)
    active_states = [s for s in ALL_STATES if s in spec]
    rendered_full = {}
    for state in active_states:
        values, home_id, away_id = sample_values(spec, state)
        im = composite(baked, state, values, home_id, away_id)
        rendered_full[state] = im
        if dump_dir is not None:
            dump_dir.mkdir(parents=True, exist_ok=True)
            im.save(dump_dir / f"{state}.png")

    if photos_dir is None and len(active_states) <= 2:
        images = [rendered_full[s] for s in active_states]
        if photo:
            images.insert(0, Image.open(photo).convert("RGB"))
        height = 420
        images = [im.resize((max(1, round(im.width * height / im.height)), height), Image.LANCZOS) for im in images]
        sheet = Image.new("RGB", (sum(im.width + 10 for im in images), height), (60, 60, 60))
        x = 0
        for im in images:
            sheet.paste(im, (x, 0))
            x += im.width + 10
        out.parent.mkdir(parents=True, exist_ok=True)
        sheet.save(out, quality=88)
        return out

    row_h = 360
    pad = 12
    state_sources = spec.get("state_source", {})
    rows = []
    max_left_w = 1
    max_right_w = 1
    for state in active_states:
        ren = rendered_full[state]
        ren_r = ren.resize((max(1, round(ren.width * row_h / ren.height)), row_h), Image.LANCZOS)
        src_tag = state_sources.get(state, "unspecified").upper()
        badge_bg = {"REPLICA": (24, 108, 60), "EXTRAPOLATION": (160, 108, 20), "FRESH": (110, 56, 148)}.get(src_tag, (60, 60, 60))
        right_tile = _label_bar(ren_r, f"{state} [{src_tag}]", badge_bg)

        ref_path, ref_label = _pick_state_photo(spec, state, photos_dir)
        if ref_path is not None:
            ref_im = Image.open(ref_path).convert("RGB")
            ref_r = ref_im.resize((max(1, round(ref_im.width * row_h / ref_im.height)), row_h), Image.LANCZOS)
            left_tile = _label_bar(ref_r, f"{state} ref: {ref_label}", (40, 48, 64))
        else:
            blank = Image.new("RGB", (ren_r.width, row_h), (78, 78, 84))
            d = ImageDraw.Draw(blank)
            try:
                font = ImageFont.truetype(str(WIN_FONTS / "consolab.ttf"), 18)
            except OSError:
                font = ImageFont.load_default()
            d.text((24, row_h // 2 - 10), ref_label, fill=(210, 210, 215), font=font)
            left_tile = _label_bar(blank, f"{state} ref: {ref_label}", (64, 64, 70))

        max_left_w = max(max_left_w, left_tile.width)
        max_right_w = max(max_right_w, right_tile.width)
        rows.append((left_tile, right_tile))

    sheet_w = max_left_w + max_right_w + pad * 3
    sheet_h = sum(max(lt.height, rt.height) for lt, rt in rows) + pad * (len(rows) + 1)
    sheet = Image.new("RGB", (sheet_w, sheet_h), (34, 34, 38))
    y = pad
    for left_tile, right_tile in rows:
        lx = pad + (max_left_w - left_tile.width) // 2
        rx = pad * 2 + max_left_w + (max_right_w - right_tile.width) // 2
        sheet.paste(left_tile, (lx, y))
        sheet.paste(right_tile, (rx, y))
        y += max(left_tile.height, right_tile.height) + pad
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out, quality=90)
    return out


def bake_all(ids: list[str] | None = None) -> str:
    """Bake the given grounds, or every ground with a spec, into stadiums/<id>/board/ plus the shared club list."""
    if not ids:
        ids = {str(p.relative_to(SPEC_DIR).with_suffix("")).replace("\\", "/") for p in SPEC_DIR.rglob("*.json") if p.name not in NOT_SPECS}
        ids = sorted(ids | {a for a, target in json.loads(ALIASES_FILE.read_text(encoding="utf-8")).items() if target in ids})
    screens = json.loads(SCREENS_FILE.read_text(encoding="utf-8"))
    shared = {"crest_dirs": [str(d).replace("\\", "/") for d in _crest_dirs()], "clubs": [dict(v, id=int(k)) for k, v in clubs().items()]}
    (STADIUMS_DIR / "board_clubs.json").write_text(json.dumps(shared, ensure_ascii=False), encoding="utf-8")
    baked = 0
    for stadium_id in ids:
        if not (STADIUMS_DIR / stadium_id).is_dir() or not screens.get(stadium_id):
            continue
        bake(load_spec(stadium_id), STADIUMS_DIR / stadium_id / "board", screens[stadium_id])
        baked += 1
    return f"baked {baked} boards of {len(ids)}, {len(shared['clubs'])} club names, {len(shared['crest_dirs'])} crest folders"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("preview", help="render one spec next to a reference photo or photos directory")
    p.add_argument("id")
    p.add_argument("--photo", type=Path)
    p.add_argument("--photos-dir", type=Path, help="directory of reference photos with info.json for multi-state sheet")
    p.add_argument("--dump-dir", type=Path, help="optional directory to save full-resolution per-state PNGs")
    p.add_argument("--out", type=Path, required=True)
    b = sub.add_parser("bake", help="write stadiums/<id>/board/ for the given ids, or every spec")
    b.add_argument("ids", nargs="*")
    args = parser.parse_args()
    if args.cmd == "preview":
        print(preview(args.id, args.out, args.photo, args.out.parent / "_baked", photos_dir=args.photos_dir, dump_dir=args.dump_dir))
        return
    print(bake_all(args.ids))


if __name__ == "__main__":
    main()
