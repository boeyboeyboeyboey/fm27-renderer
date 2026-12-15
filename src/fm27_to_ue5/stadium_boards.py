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

from PIL import Image, ImageChops, ImageDraw, ImageFont

REPO = Path(__file__).resolve().parents[2]
SPEC_DIR = Path(__file__).resolve().parent / "board_specs"
STADIUMS_DIR = REPO / "stadiums"
CREST_ROOT = Path("E:/Sports Interactive/Football Manager 27/graphics/logos")
CLUBS_FILE = SPEC_DIR / "clubs.json"
SCREENS_FILE = SPEC_DIR / "screens.json"
ALIASES_FILE = SPEC_DIR / "aliases.json"  # same ground under another stadium id
HOME_CLUBS_FILE = SPEC_DIR / "home_clubs.json"  # stadium id -> id of the club that plays there
NOT_SPECS = {"clubs.json", "home_clubs.json", "screens.json", "screen_overrides.json", "aliases.json"}
WIN_FONTS = Path("C:/Windows/Fonts")

TOKEN = re.compile(r"\{(HN|AN|HC|AC|HS|AS|MM2|MM|SS|ADD|P)\}")
NAME_TOKENS = {"HN", "AN", "HC", "AC"}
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
    "mono_bold": ("consolab.ttf", None),
    "arial_bold_italic": ("arialbi.ttf", None),
    "dot": (None, None),  # 5x7 LED matrix font, drawn here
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


def _glyph(font: str, cap_px: int, ch: str) -> tuple[Image.Image | None, int, int, float]:
    """Return (alpha image or None, x offset, y offset of its top from the baseline, advance)."""
    if font == "dot":
        key = ch if ch in _DOT_ROWS else _strip_accent(ch).upper()
        rows = [int(v, 16) for v in _DOT_ROWS.get(key, _DOT_ROWS[" "]).split()]
        scale = _dot_scale(cap_px)
        if key == " ":
            return None, 0, 0, 4 * scale
        im = Image.new("L", (5, 7))
        im.putdata([255 if row >> (4 - x) & 1 else 0 for row in rows for x in range(5)])
        return im.resize((5 * scale, 7 * scale), Image.NEAREST), 0, -7 * scale, 6 * scale
    f = _font_for_cap(font, cap_px)
    left, top, right, bottom = f.getbbox(ch, anchor="ls")
    advance = f.getlength(ch)
    if right <= left or bottom <= top:
        return None, 0, 0, advance
    im = Image.new("L", (right - left, bottom - top))
    ImageDraw.Draw(im).text((-left, -top), ch, fill=255, font=f, anchor="ls")
    return im, left, top, advance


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
    for state in ("normal", "goal"):
        layers = spec.get(state)
        if not isinstance(layers, list) or not layers:
            raise SpecError(f"{state} must be a non-empty list of layers")
        seen_dynamic = False
        for i, layer in enumerate(layers):
            where = f"{state}[{i}]"
            kind = layer.get("t")
            if kind not in ("rect", "ellipse", "poly", "dial", "text", "crest"):
                raise SpecError(f"{where}: unknown layer type {kind!r}")
            if kind == "poly":
                if len(layer.get("points", [])) < 3:
                    raise SpecError(f"{where}: poly needs 3 or more points")
            else:
                box = layer.get("box")
                if not (isinstance(box, list) and len(box) == 4 and all(isinstance(v, (int, float)) for v in box) and box[2] > 0 and box[3] > 0):
                    raise SpecError(f"{where}: box must be [x, y, w, h] as fractions of the screen")
            if kind == "text":
                if layer.get("font") not in FONTS:
                    raise SpecError(f"{where}: unknown font {layer.get('font')!r}, use one of {sorted(FONTS)}")
                if layer.get("align", "c") not in ("l", "c", "r"):
                    raise SpecError(f"{where}: align must be l, c or r")
                _rgba(layer.get("color"))
                left = TOKEN.sub("", layer.get("s", ""))
                if "{" in left or "}" in left:
                    raise SpecError(f"{where}: unknown token in {layer.get('s')!r}")
            if kind == "crest" and layer.get("side") not in ("home", "away"):
                raise SpecError(f"{where}: crest side must be home or away")
            if kind in ("rect", "ellipse", "poly", "dial"):
                _rgba(layer.get("fill"))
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


def _is_dynamic(layer: dict) -> bool:
    return layer["t"] == "crest" or (layer["t"] == "text" and bool(TOKEN.search(layer["s"])))


def _px(box, size) -> tuple[float, float, float, float]:
    return box[0] * size[0], box[1] * size[1], box[2] * size[0], box[3] * size[1]


def _draw_static(dst: Image.Image, layer: dict, crisp: bool) -> None:
    size = dst.size
    kind = layer["t"]
    alpha = float(layer.get("alpha", 1.0))
    ss = 1 if crisp else 2
    if kind == "text":
        x, y, w, h = _px(layer["box"], size)
        glyphs = [_glyph(layer["font"], max(1, round(h)), c) for c in layer["s"]]
        draw_run(dst, glyphs, (x, y, w, h), layer.get("align", "c"), _rgba(layer["color"], alpha), crisp)
        return
    mask = Image.new("L", (size[0] * ss, size[1] * ss))
    d = ImageDraw.Draw(mask)
    if kind == "poly":
        d.polygon([(p[0] * size[0] * ss, p[1] * size[1] * ss) for p in layer["points"]], fill=255)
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
    if ss > 1:
        mask = mask.resize(size, Image.BOX)
    if alpha < 1.0:
        mask = mask.point(lambda v: round(v * alpha))
    a = _rgba(layer["fill"])
    if "fill2" in layer:
        b = _rgba(layer["fill2"])
        horizontal = layer.get("dir", "v") == "h"
        n = max(2, round(w if horizontal else h))
        ramp = Image.new("RGBA", (n, 1))
        ramp.putdata([tuple(round(a[k] + (b[k] - a[k]) * i / (n - 1)) for k in range(4)) for i in range(n)])
        if not horizontal:
            ramp = ramp.transpose(Image.ROTATE_270)
        ramp = ramp.resize((max(1, round(w)), max(1, round(h))))
        paint = Image.new("RGBA", size, a)
        paint.paste(ramp, (round(x), round(y)))
    else:
        paint = Image.new("RGBA", size, a)
    dst.paste(paint, (0, 0), mask)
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
    for state in ("normal", "goal"):
        canvas = Image.new("RGBA", size, (0, 0, 0, 255))
        dynamic = []
        for layer in spec[state]:
            if not _is_dynamic(layer):
                _draw_static(canvas, layer, crisp)
                continue
            box = [round(v, 2) for v in _px(layer["box"], size)]
            if layer["t"] == "crest":
                dynamic.append({"t": "crest", "side": layer["side"], "box": box})
                continue
            tokens = set(TOKEN.findall(layer["s"]))
            key = (layer["font"], max(1, round(box[3])), bool(tokens & NAME_TOKENS))
            index = sets.setdefault(key, len(sets))
            color = _rgba(layer["color"], float(layer.get("alpha", 1.0)))
            dynamic.append({"t": "text", "s": layer["s"], "box": box, "align": layer.get("align", "c"), "color": list(color),
                            "upper": bool(layer.get("upper", True)), "glyphs": index})
        canvas.convert("RGB").save(out_dir / f"{state}.png")
        doc["states"][state] = {"bg": f"{state}.png", "dynamic": dynamic}
    extra = "".join(sorted({c for state in ("normal", "goal") for layer in spec[state] if _is_dynamic(layer) and layer["t"] == "text"
                            for c in TOKEN.sub("", layer["s"])} | set(spec["home_name"] + spec["home_code"] + spec["away_word"])))
    rendered = []
    for (font, cap, names), _ in sorted(sets.items(), key=lambda kv: kv[1]):
        chars = sorted(set((NAME_CHARS if names else DIGIT_CHARS) + extra + extra.upper()))
        rendered.append({c: _glyph(font, cap, c) for c in chars})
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


def sample_values(spec: dict) -> tuple[dict, int, int]:
    s = spec.get("sample", {})
    table = clubs()
    away_id = int(s.get("away_id") or 0)
    away = table.get(str(away_id), {})
    minute = int(s.get("min", 67))
    return ({
        "HN": spec["home_name"] or s.get("home_name", "Home"), "HC": spec["home_code"] or s.get("home_code", "HOM"), "AN": s.get("away_name") or away.get("name") or spec["away_word"],
        "AC": s.get("away_code") or away.get("code") or spec.get("away_code_word", spec["away_word"]), "HS": s.get("hs", 2), "AS": s.get("as", 1),
        "MM": minute, "MM2": f"{minute:02d}", "SS": f"{int(s.get('sec', 14)):02d}", "ADD": f"+{s['add']}" if s.get("add") else "", "P": 1 if minute < 45 else 2,
    }, int(spec.get("club_id") or 0), away_id)


def preview(stadium_id: str, out: Path, photo: Path | None, work: Path) -> Path:
    """Side by side sheet: reference photo (if given), normal state, goal state."""
    spec = load_spec(stadium_id)
    baked = work / stadium_id.replace("/", "~")
    bake(spec, baked)
    values, home_id, away_id = sample_values(spec)
    images = [composite(baked, state, values, home_id, away_id) for state in ("normal", "goal")]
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
    p = sub.add_parser("preview", help="render one spec next to a reference photo")
    p.add_argument("id")
    p.add_argument("--photo", type=Path)
    p.add_argument("--out", type=Path, required=True)
    b = sub.add_parser("bake", help="write stadiums/<id>/board/ for the given ids, or every spec")
    b.add_argument("ids", nargs="*")
    args = parser.parse_args()
    if args.cmd == "preview":
        print(preview(args.id, args.out, args.photo, args.out.parent / "_baked"))
        return
    print(bake_all(args.ids))


if __name__ == "__main__":
    main()
