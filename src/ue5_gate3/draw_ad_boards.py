"""Draws the messages of the advertising boards: assets/generated/T_AdBoards.png, one row of 2048 x 128 pixels for each, about 15 m of a board 96 cm
high, without a seam at the end. All advertisers are invented (names searched on 28 Dec 2026, no company found). The rows are counted in
ad_boards_hlsl.py, the first two stay empty: the club's own message is drawn by the plugin. Prints the mean colours GetAdLight needs.

    python src/ue5_gate3/draw_ad_boards.py [--sheet <sheet.png>]"""
import math
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

FONTS = Path("E:/Epic Games/UE_5.8/Engine/Content/Slate/Fonts")
W, H, UP = 2048, 128, 2      # drawn twice as large, then made smaller


def font(name: str, size: float) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONTS / f"Roboto-{name}.ttf"), round(size * UP))


class Row:
    """One message that repeats: `every` pixels long, drawn as often as it fits into the row"""

    def __init__(self, ground: str, every: int = W):
        self.every = every
        self.im = Image.new("RGB", (every * UP, H * UP), ground)
        self.d = ImageDraw.Draw(self.im)

    def text(self, x: float, words: str, face: str, size: float, color: str, y: float = H / 2, gap: float = 0.0) -> float:
        """Words with their left edge at x and the middle of their capitals at y. Gives back where they end."""
        f = font(face, size)
        top, bottom = f.getbbox("H")[1], f.getbbox("H")[3]
        for ch in (words if gap else [words]):
            self.d.text((x * UP, y * UP - (top + bottom) / 2), ch, font=f, fill=color)
            x += f.getlength(ch) / UP + gap
        return x - gap

    def poly(self, points: list[tuple[float, float]], color: str) -> None:
        self.d.polygon([(x * UP, y * UP) for x, y in points], fill=color)

    def disc(self, x: float, y: float, r: float, color: str, hole: float = 0.0, ground: str = "#000000") -> None:
        for radius, c in ((r, color), (hole, ground)):
            if radius > 0:
                self.d.ellipse([(x - radius) * UP, (y - radius) * UP, (x + radius) * UP, (y + radius) * UP], fill=c)

    def done(self) -> Image.Image:
        one = self.im.resize((self.every, H), Image.LANCZOS)
        row = Image.new("RGB", (W, H))
        for x in range(0, W, self.every):
            row.paste(one, (x, 0))
        return row


def rows() -> list[tuple[str, Image.Image]]:
    out = []

    def add(name: str, r: Row) -> None:
        out.append((name, r.done()))

    r = Row("#0b1f3f", 1024)                                       # airline: dark blue, wing of three stripes
    for k in range(3):
        r.poly([(60 + 26 * k, 98 - 26 * k), (190 + 14 * k, 98 - 26 * k), (212 + 14 * k, 82 - 26 * k), (82 + 26 * k, 82 - 26 * k)], ("#f2f5fa", "#8fb8e8", "#4d86cf")[k])
    r.text(270, "NORDVELA", "Black", 82, "#f2f5fa", gap=5)
    r.text(800, "airways", "Light", 62, "#8fb8e8")
    add("nordvela", r)

    r = Row("#eef0ee", 1024)                                       # bank: white, green
    r.poly([(70, 98), (70, 30), (92, 30), (92, 98)], "#0f7a4f")
    r.poly([(104, 98), (104, 52), (126, 52), (126, 98)], "#0f7a4f")
    r.poly([(138, 98), (138, 30), (160, 30), (160, 98)], "#0f7a4f")
    r.text(200, "Halvenor", "Bold", 88, "#0c3b2a")
    r.text(620, "Bank", "Light", 88, "#0f7a4f")
    add("halvenor", r)

    r = Row("#e4431b", 1024)                                       # energy drink: orange, slanted
    x = r.text(70, "BRISKORA", "BlackItalic", 98, "#fff4e6")
    r.poly([(x + 40, 104), (x + 96, 24), (x + 88, 58), (x + 124, 58), (x + 64, 112), (x + 78, 76), (x + 44, 76)], "#ffd23a")
    r.text(x + 160, "ENERGY", "BoldCondensedItalic", 66, "#5a1204")
    add("briskora", r)

    r = Row("#4a1d78", 1024)                                       # telephone: violet
    r.disc(110, 64, 36, "#f4e9ff", 18, "#4a1d78")
    r.disc(146, 40, 12, "#ff8ad0")
    r.text(190, "ostrelia", "Bold", 92, "#f4e9ff")
    r.text(560, "mobile", "Light", 92, "#ff8ad0")
    add("ostrelia", r)

    r = Row("#15171a", 2048)                                       # cars: one long line on nearly black
    r.poly([(80, 64), (112, 28), (144, 64), (112, 100)], "#c9ced6")
    r.poly([(96, 64), (112, 46), (128, 64), (112, 82)], "#15171a")
    r.text(180, "KESTRANO", "Medium", 84, "#e6e9ee", gap=16)
    r.text(1000, "Made for the long way home.", "Light", 66, "#9aa1ab")
    add("kestrano", r)

    r = Row("#f3e6c4", 1024)                                       # tea: cream and dark red
    r.disc(110, 64, 40, "#8c1c24", 32, "#f3e6c4")
    r.disc(110, 64, 22, "#8c1c24")
    r.text(180, "Quenbury", "BoldItalic", 88, "#8c1c24")
    r.text(620, "TEA", "Black", 58, "#3a2415", gap=14)
    add("quenbury", r)

    r = Row("#f7f8f8", 1024)                                       # sports clothes: black on white
    r.poly([(60, 40), (150, 40), (104, 78), (170, 78), (148, 96), (44, 96), (92, 58), (46, 58)], "#111315")
    r.text(210, "ZUNDARA", "BlackItalic", 92, "#111315", gap=2)
    add("zundara", r)

    r = Row("#f2b90c", 1024)                                       # tools: yellow with black slanted stripes at the end
    r.text(60, "TARNHOLT", "Black", 92, "#17181a", gap=1)
    r.text(610, "TOOLS", "BoldCondensed", 92, "#17181a")
    for k in range(3):
        r.poly([(884 + 34 * k, 128), (930 + 34 * k, 0), (946 + 34 * k, 0), (900 + 34 * k, 128)], "#17181a")
    add("tarnholt", r)

    r = Row("#123a4a", 2048)                                       # insurance: long sentence
    r.text(80, "Marlovane", "Bold", 84, "#ffffff")
    r.poly([(560, 34), (600, 34), (600, 72), (580, 98), (560, 72)], "#5fd0c5")
    r.text(660, "Insurance that picks up the phone.", "Regular", 70, "#5fd0c5")
    add("marlovane", r)

    r = Row("#dfeaf2", 1024)                                       # outdoor clothes: mountains
    r.poly([(50, 100), (110, 32), (140, 66), (160, 46), (206, 100)], "#2b5873")
    r.poly([(96, 48), (110, 32), (124, 48), (112, 56)], "#ffffff")
    r.text(240, "fjellmora", "Black", 86, "#2b5873")
    add("fjellmora", r)

    r = Row("#0e5fb3", 1024)                                       # travel: blue, sun
    r.disc(112, 64, 24, "#ffd84a")
    for k in range(12):
        a = k * math.pi / 6
        r.poly([(112 + 32 * math.cos(a - .1), 64 + 32 * math.sin(a - .1)), (112 + 46 * math.cos(a), 64 + 46 * math.sin(a)), (112 + 32 * math.cos(a + .1), 64 + 32 * math.sin(a + .1))], "#ffd84a")
    r.text(190, "Pellovia", "Bold", 90, "#ffffff")
    r.text(560, "holidays", "Light", 90, "#cfe6ff")
    add("pellovia", r)

    r = Row("#1d2b1f", 1024)                                       # brewery: dark green and gold
    r.poly([(70, 30), (150, 30), (150, 70), (110, 104), (70, 70)], "#d9a441")
    r.text(92, "C", "Black", 48, "#1d2b1f", y=60)
    r.text(190, "COBBLEWICK", "Bold", 82, "#d9a441", gap=2)
    r.text(800, "ALES", "Light", 74, "#f0e2c0", gap=6)
    add("cobblewick", r)
    return out


def main() -> None:
    out = Path(__file__).resolve().parents[2] / "assets" / "generated" / "T_AdBoards.png"
    drawn = rows()
    atlas = Image.new("RGB", (W, H * 16))
    for k, (_, im) in enumerate(drawn):
        atlas.paste(im, (0, H * (k + 2)))
    out.parent.mkdir(parents=True, exist_ok=True)
    atlas.save(out)
    print(f"{len(drawn)} messages, {atlas.size}")
    for name, im in drawn:
        v = np.asarray(im, np.float64) / 255
        r, g, b = np.where(v <= 0.04045, v / 12.92, ((v + 0.055) / 1.055) ** 2.4).mean((0, 1))
        print(f"FLinearColor({r:.3f}f, {g:.3f}f, {b:.3f}f),   // {name}")
    if "--sheet" in sys.argv:
        s = Image.new("RGB", (1600, len(drawn) * 112), "#303030")
        for k, (_, im) in enumerate(drawn):
            s.paste(im.resize((1600, 100), Image.LANCZOS), (0, k * 112))
        s.save(sys.argv[sys.argv.index("--sheet") + 1], quality=90)


if __name__ == "__main__":
    main()
