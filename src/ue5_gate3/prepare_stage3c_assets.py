"""Download CC0 AmbientCG turf/soil textures and generate Stage 3C UE5 broadcast textures + sample GLB."""

from __future__ import annotations

import json
import math
from pathlib import Path
import struct
import urllib.request
import zipfile
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(r"E:\Projects\fm27-renderer")
THIRD_PARTY_DIR = ROOT / "assets" / "third_party"
AMBIENTCG_DIR = THIRD_PARTY_DIR / "ambientcg"
GEN_DIR = ROOT / "assets" / "generated"
STADIUMS_DIR = ROOT / "stadiums"

AMBIENTCG_IDS = ("Grass001", "Grass004", "Ground037")
AMBIENTCG_FALLBACK_GROUND = "Ground054"


def download_ambientcg(asset_id: str, dest_dir: Path) -> dict[str, str]:
    asset_dir = dest_dir / asset_id
    asset_dir.mkdir(parents=True, exist_ok=True)
    existing = list(asset_dir.glob("*.png"))
    if any("Color" in p.name for p in existing) and any("NormalDX" in p.name for p in existing):
        return {"id": asset_id, "status": "cached", "url": f"https://ambientcg.com/view?id={asset_id}"}

    api_url = f"https://ambientcg.com/api/v2/full_json?id={asset_id}&include=downloadData"
    req = urllib.request.Request(api_url, headers={"User-Agent": "FM27Renderer/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    downloads = (
        data.get("foundAssets", [{}])[0]
        .get("downloadFolders", {})
        .get("default", {})
        .get("downloadFiletypeCategories", {})
        .get("zip", {})
        .get("downloads", [])
    )
    chosen = None
    for item in downloads:
        if item.get("attribute") == "2K-PNG":
            chosen = item
            break
    if chosen is None and downloads:
        chosen = downloads[0]
    if chosen is None or not chosen.get("downloadLink"):
        raise RuntimeError(f"No 2K-PNG download link found for {asset_id}")

    zip_url = chosen["downloadLink"]
    zip_path = asset_dir / f"{asset_id}_2K-PNG.zip"
    req_zip = urllib.request.Request(zip_url, headers={"User-Agent": "FM27Renderer/1.0"})
    with urllib.request.urlopen(req_zip, timeout=120) as resp, open(zip_path, "wb") as f:
        while True:
            chunk = resp.read(1024 * 256)
            if not chunk:
                break
            f.write(chunk)

    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.namelist():
            low = member.lower()
            if low.endswith(".png") and any(
                k in low for k in ("_color", "_normaldx", "_roughness", "_ambientocclusion")
            ):
                target = asset_dir / Path(member).name
                with zf.open(member) as src, open(target, "wb") as dst:
                    dst.write(src.read())

    zip_path.unlink(missing_ok=True)
    return {
        "id": asset_id,
        "status": "downloaded",
        "url": f"https://ambientcg.com/view?id={asset_id}",
        "zip_url": zip_url,
    }


def fbm_noise_2d(h: int, w: int, seed: int, octaves: tuple[int, ...] = (4, 8, 16, 32, 64)) -> np.ndarray:
    rng = np.random.default_rng(seed)
    acc = np.zeros((h, w), dtype=np.float32)
    amp = 1.0
    amp_sum = 0.0
    for grid in octaves:
        gy = max(2, grid)
        gx = max(2, int(round(grid * (w / max(1, h)))))
        coarse = rng.random((gy, gx), dtype=np.float32)
        # Periodic wrap by tiling 1 pixel border before bilinear resize
        coarse_img = Image.fromarray((coarse * 255.0).astype(np.uint8), mode="L").resize((w, h), Image.Resampling.BICUBIC)
        acc += (np.asarray(coarse_img, dtype=np.float32) / 255.0) * amp
        amp_sum += amp
        amp *= 0.5
    return np.clip(acc / max(1e-6, amp_sum), 0.0, 1.0)


def generate_pitch_lines_mask(out_path: Path) -> None:
    # 4096 x 2048 mapped strictly to playing area X in [-5250, +5250] cm, Y in [-3400, +3400] cm
    # Also note: we draw a small 2px transparent border? No, in shader we clamp & mask outside [-5250,5250]x[-3400,3400]
    # Actually let's map UV [0..1] to X in [-5300, +5300] (106 m) and Y in [-3950, +3950] (79 m) so technical boxes fit!
    w, h = 4096, 2048
    img = Image.new("L", (w, h), 0)
    draw = ImageDraw.Draw(img)

    half_map_x = 5300.0
    half_map_y = 3950.0

    def wx_to_px(x_cm: float) -> float:
        return (x_cm + half_map_x) / (2.0 * half_map_x) * (w - 1)

    def wy_to_py(y_cm: float) -> float:
        return (y_cm + half_map_y) / (2.0 * half_map_y) * (h - 1)

    px_per_cm_x = (w - 1) / (2.0 * half_map_x)
    px_per_cm_y = (h - 1) / (2.0 * half_map_y)
    lw_px = max(2, int(round(12.0 * 0.5 * (px_per_cm_x + px_per_cm_y))))

    def line_w(x0: float, y0: float, x1: float, y1: float, width_px: int = lw_px) -> None:
        draw.line((wx_to_px(x0), wy_to_py(y0), wx_to_px(x1), wy_to_py(y1)), fill=255, width=width_px)

    def rect_w(x0: float, y0: float, x1: float, y1: float, width_px: int = lw_px) -> None:
        line_w(x0, y0, x1, y0, width_px)
        line_w(x1, y0, x1, y1, width_px)
        line_w(x1, y1, x0, y1, width_px)
        line_w(x0, y1, x0, y0, width_px)

    def circle_w(cx: float, cy: float, r_cm: float, a0: float = 0.0, a1: float = 360.0, width_px: int = lw_px) -> None:
        steps = 180
        pts = []
        for s in range(steps + 1):
            ang = math.radians(a0 + (a1 - a0) * (s / steps))
            pts.append((wx_to_px(cx + r_cm * math.cos(ang)), wy_to_py(cy + r_cm * math.sin(ang))))
        draw.line(pts, fill=255, width=width_px, joint="curve")

    def spot_w(cx: float, cy: float, r_cm: float) -> None:
        rx = r_cm * px_per_cm_x
        ry = r_cm * px_per_cm_y
        px, py = wx_to_px(cx), wy_to_py(cy)
        draw.ellipse((px - rx, py - ry, px + rx, py + ry), fill=255)

    hx, hy = 5250.0, 3400.0
    # Outer boundary + halfway
    rect_w(-hx, -hy, hx, hy)
    line_w(0.0, -hy, 0.0, hy)
    # Center circle & spot
    circle_w(0.0, 0.0, 915.0)
    spot_w(0.0, 0.0, 22.0)

    # Penalty areas (16.5m x 40.32m), six-yard boxes (5.5m x 18.32m), penalty spots (11m from goal line)
    for sign in (-1.0, 1.0):
        gx = sign * hx
        px_edge = sign * (hx - 1650.0)
        sx_edge = sign * (hx - 550.0)
        rect_w(min(gx, px_edge), -2016.0, max(gx, px_edge), 2016.0)
        rect_w(min(gx, sx_edge), -916.0, max(gx, sx_edge), 916.0)
        spot_x = sign * (hx - 1100.0)
        spot_w(spot_x, 0.0, 16.0)
        # Penalty arc: R=915 around penalty spot, outside X=px_edge
        # Distance from spot to box edge is 550 cm -> cos(theta) = 550 / 915 = 0.60109 -> theta = 53.05 deg
        theta = math.degrees(math.acos(550.0 / 915.0))
        if sign < 0:
            circle_w(spot_x, 0.0, 915.0, -theta, theta)
        else:
            circle_w(spot_x, 0.0, 915.0, 180.0 - theta, 180.0 + theta)

    # 4 corner arcs (R=100 cm)
    circle_w(-hx, -hy, 100.0, 0.0, 90.0)
    circle_w(hx, -hy, 100.0, 90.0, 180.0)
    circle_w(hx, hy, 100.0, 180.0, 270.0)
    circle_w(-hx, hy, 100.0, 270.0, 360.0)

    # Technical area boxes on far touchline (Y = +3550 .. +3850 cm, X = +/- 400 .. +/- 1400 cm)
    thin_lw = max(2, lw_px // 2)
    for sign in (-1.0, 1.0):
        x0 = sign * 500.0
        x1 = sign * 1500.0
        rect_w(min(x0, x1), 3550.0, max(x0, x1), 3850.0, thin_lw)

    # Slight 0.6px anti-aliasing blur so chalk edges sit naturally in grass
    img = img.filter(ImageFilter.GaussianBlur(radius=0.6))
    img.save(out_path)


def generate_pitch_wear_mask(out_path: Path) -> None:
    # 2048 x 1024 RGB mapped to X in [-5300, +5300], Y in [-3950, +3950]
    w, h = 2048, 1024
    xs = np.linspace(-5300.0, 5300.0, w, dtype=np.float32)[None, :]
    ys = np.linspace(-3950.0, 3950.0, h, dtype=np.float32)[:, None]

    noise_a = fbm_noise_2d(h, w, seed=101, octaves=(6, 12, 24, 48))
    noise_b = fbm_noise_2d(h, w, seed=202, octaves=(4, 10, 20, 40))

    # R: dirt/wear in six-yard goalmouths, penalty spots, center circle spot, and linesman tracks
    wear = np.zeros((h, w), dtype=np.float32)
    for sign in (-1.0, 1.0):
        # Goalmouth box wear
        dx_gm = np.maximum(0.0, np.abs(xs - sign * 5000.0) - 220.0) / 360.0
        dy_gm = np.maximum(0.0, np.abs(ys) - 380.0) / 420.0
        gm = np.exp(-0.5 * (dx_gm * dx_gm + dy_gm * dy_gm))
        wear = np.maximum(wear, 0.72 * gm)
        # Penalty spot wear
        d_ps = np.sqrt((xs - sign * 4150.0) ** 2 + ys ** 2) / 170.0
        wear = np.maximum(wear, 0.55 * np.exp(-0.5 * d_ps * d_ps))

    # Center spot & kickoff wear
    d_cs = np.sqrt(xs ** 2 + ys ** 2) / 210.0
    wear = np.maximum(wear, 0.42 * np.exp(-0.5 * d_cs * d_cs))

    # Linesman touchline patrol paths (subtle)
    for sign_y in (-1.0, 1.0):
        dy_lm = np.abs(ys - sign_y * 3480.0) / 65.0
        in_half = np.where((xs * sign_y) >= 0.0, 1.0, 0.15)
        wear = np.maximum(wear, 0.25 * in_half * np.exp(-0.5 * dy_lm * dy_lm))

    # Break up wear smoothly with multi-octave FBM noise
    wear = np.clip(wear * (0.55 + 0.90 * noise_a) - 0.08 * (1.0 - noise_b), 0.0, 1.0)

    # G: macro lushness variation across the pitch
    lush = np.clip(0.25 + 0.55 * noise_b + 0.20 * noise_a, 0.0, 1.0)

    # B: moisture / puddle mask
    moisture = np.clip((noise_a * 0.6 + noise_b * 0.4) * 1.15 - 0.15, 0.0, 1.0)

    rgb = np.stack([wear, lush, moisture], axis=-1)
    Image.fromarray((rgb * 255.0).astype(np.uint8), mode="RGB").save(out_path)


def generate_match_ball(albedo_path: Path, normal_path: Path) -> None:
    # 1024 x 512 equirectangular sphere map
    w, h = 1024, 512
    u = np.linspace(0.0, 1.0, w, endpoint=False, dtype=np.float32)[None, :]
    v = np.linspace(0.0, 1.0, h, endpoint=False, dtype=np.float32)[:, None]
    theta = u * (2.0 * math.pi)
    phi = v * math.pi
    sx = np.sin(phi) * np.cos(theta)
    sy = np.sin(phi) * np.sin(theta)
    sz = np.broadcast_to(np.cos(phi), (h, w))

    # Truncated-icosahedron-inspired 12 pentagon / 20 hexagon pattern using golden-ratio axes
    phi_g = (1.0 + math.sqrt(5.0)) * 0.5
    dirs = []
    for a in (-1.0, 1.0):
        for b in (-phi_g, phi_g):
            dirs.append((0.0, a, b))
            dirs.append((a, b, 0.0))
            dirs.append((b, 0.0, a))
    dirs_np = np.array(dirs, dtype=np.float32)
    dirs_np /= np.linalg.norm(dirs_np, axis=1, keepdims=True)

    pts = np.stack([sx, sy, sz], axis=-1)  # H x W x 3
    dots = np.einsum("hwc,nc->hwn", pts, dirs_np)  # H x W x 12
    max_dot = np.max(dots, axis=-1)
    sorted_dots = np.sort(dots, axis=-1)
    second_dot = sorted_dots[..., -2]
    seam_dist = max_dot - second_dot  # 0 along Voronoi edges

    # Base bright pearl-white leather (~80% white so ball pops clearly at 45m broadcast height)
    alb = np.ones((h, w, 3), dtype=np.float32) * np.array([0.94, 0.95, 0.94], dtype=np.float32)
    # Crisp geometric navy/teal/amber accents near vertices & seams (like modern broadcast balls)
    pent_center = np.clip((max_dot - 0.962) / 0.012, 0.0, 1.0)[..., None]
    alb = alb * (1.0 - pent_center) + np.array([0.06, 0.14, 0.36], dtype=np.float32) * pent_center
    accent_ring = np.clip(1.0 - np.abs(max_dot - 0.942) / 0.011, 0.0, 1.0)[..., None]
    alb = alb * (1.0 - accent_ring) + np.array([0.05, 0.62, 0.52], dtype=np.float32) * accent_ring
    # Fine panel seam dark lines
    seam_line = np.clip(1.0 - seam_dist / 0.014, 0.0, 1.0)[..., None]
    alb = alb * (1.0 - 0.72 * seam_line)

    Image.fromarray((np.clip(alb, 0.0, 1.0) * 255.0).astype(np.uint8), mode="RGB").save(albedo_path)

    # Heightmap -> DirectX normal map (-Y)
    height = 1.0 - 0.65 * np.clip(1.0 - seam_dist / 0.022, 0.0, 1.0)
    dh_dx = np.roll(height, -1, axis=1) - np.roll(height, 1, axis=1)
    dh_dy = np.roll(height, -1, axis=0) - np.roll(height, 1, axis=0)
    strength = 4.5
    nx = -dh_dx * strength
    ny = dh_dy * strength  # DirectX flipped Y
    nz = np.ones_like(nx)
    nlen = np.sqrt(nx * nx + ny * ny + nz * nz)
    nrgb = np.stack([(nx / nlen) * 0.5 + 0.5, (ny / nlen) * 0.5 + 0.5, (nz / nlen) * 0.5 + 0.5], axis=-1)
    Image.fromarray((np.clip(nrgb, 0.0, 1.0) * 255.0).astype(np.uint8), mode="RGB").save(normal_path)


def generate_goal_net_alpha(out_path: Path) -> None:
    # 512 x 512 seamless diamond-mesh goal net RGBA (anti-aliased 6x6 cells to avoid moire)
    s = 512
    y, x = np.mgrid[0:s, 0:s].astype(np.float32) / float(s)
    freq = 6.0
    d1 = np.abs(((x + y) * freq) % 1.0 - 0.5) * 2.0
    d2 = np.abs(((x - y) * freq) % 1.0 - 0.5) * 2.0
    dist_strand = np.minimum(d1, d2)
    alpha = np.clip((0.18 - dist_strand) / 0.07, 0.0, 1.0)
    rgba = np.zeros((s, s, 4), dtype=np.uint8)
    rgba[..., 0] = 228
    rgba[..., 1] = 230
    rgba[..., 2] = 232
    rgba[..., 3] = (alpha * 255.0).astype(np.uint8)
    Image.fromarray(rgba, mode="RGBA").save(out_path)


def generate_shirt_numbers_atlas(out_path: Path) -> None:
    """White coverage mask of the digits 0-9 in a 4x4 grid of 256 px cells (row by row), for the print on the shirt.

    Power of two so Unreal builds mipmaps. Every digit is 208 px tall and centred in its cell; the margin keeps
    neighbours apart in the small mips. Prints the ink widths used by build_kit_cloth_material.
    """
    cell, ink_h = 256, 208
    img = Image.new("L", (cell * 4, cell * 4), 0)

    def load(size: int) -> ImageFont.FreeTypeFont:
        for candidate in ("bahnschrift.ttf", "arialbd.ttf", "segoeuib.ttf"):
            path = Path(r"C:\Windows\Fonts") / candidate
            if path.exists():
                font = ImageFont.truetype(str(path), size)
                if candidate == "bahnschrift.ttf":
                    font.set_variation_by_axes([700, 100])
                return font
        raise FileNotFoundError("No bold system font for the shirt numbers")

    font = load(1024)
    widths = []
    for digit in range(10):
        big = Image.new("L", (1200, 1400), 0)
        ImageDraw.Draw(big).text((200, 100), str(digit), font=font, fill=255)
        ink = big.crop(big.getbbox())
        w = round(ink.width * ink_h / ink.height)
        widths.append(round(w / ink_h, 3))
        img.paste(ink.resize((w, ink_h), Image.LANCZOS), ((digit % 4) * cell + (cell - w) // 2, (digit // 4) * cell + (cell - ink_h) // 2))
    img.convert("RGB").save(out_path)
    print("digit widths / height:", widths)


def generate_kit_fabric_normal(out_path: Path) -> None:
    s = 512
    y, x = np.mgrid[0:s, 0:s].astype(np.float32) / float(s)
    # Subtle micro-knit athletic weave
    hmap = (
        0.5 * np.sin(x * 2.0 * math.pi * 64.0) * np.cos(y * 2.0 * math.pi * 64.0)
        + 0.25 * np.sin((x + y) * 2.0 * math.pi * 32.0)
    )
    dh_dx = np.roll(hmap, -1, axis=1) - np.roll(hmap, 1, axis=1)
    dh_dy = np.roll(hmap, -1, axis=0) - np.roll(hmap, 1, axis=0)
    strength = 0.28
    nx = -dh_dx * strength
    ny = dh_dy * strength
    nz = np.ones_like(nx)
    nlen = np.sqrt(nx * nx + ny * ny + nz * nz)
    nrgb = np.stack([(nx / nlen) * 0.5 + 0.5, (ny / nlen) * 0.5 + 0.5, (nz / nlen) * 0.5 + 0.5], axis=-1)
    Image.fromarray((np.clip(nrgb, 0.0, 1.0) * 255.0).astype(np.uint8), mode="RGB").save(out_path)


def generate_stadium_crowd_textures(albedo_path: Path, rough_path: Path) -> None:
    w, h = 2048, 1024
    rng = np.random.default_rng(777)
    rows = 32
    cols = 128
    row_h = h // rows
    col_w = w // cols

    # Palette of realistic broadcast crowd clothing + dark seats + occasional club colours
    palette = np.array(
        [
            [0.14, 0.16, 0.20],  # dark jacket
            [0.22, 0.25, 0.30],  # charcoal
            [0.30, 0.33, 0.38],  # slate
            [0.16, 0.28, 0.56],  # navy blue
            [0.64, 0.14, 0.16],  # red shirt/scarf
            [0.72, 0.73, 0.74],  # light shirt
            [0.30, 0.24, 0.18],  # brown coat
            [0.14, 0.36, 0.20],  # dark green
            [0.66, 0.50, 0.16],  # amber scarf
        ],
        dtype=np.float32,
    )
    probs = np.array([0.24, 0.20, 0.16, 0.12, 0.10, 0.08, 0.05, 0.03, 0.02], dtype=np.float32)

    img = np.zeros((h, w, 3), dtype=np.float32)
    rough = np.full((h, w), 0.88, dtype=np.float32)

    for r in range(rows):
        y0 = r * row_h
        y1 = y0 + row_h
        # Concrete step shadow band at bottom of each tier row
        img[y0 : y0 + 7, :] = np.array([0.07, 0.08, 0.09], dtype=np.float32)
        img[y0 + 7 : y1, :] = np.array([0.11, 0.12, 0.14], dtype=np.float32)
        for c in range(cols):
            # Vertical concrete staircase aisles every 32 seats
            if c % 32 == 0:
                x0 = c * col_w
                img[y0:y1, x0 : x0 + col_w] = np.array([0.16, 0.17, 0.18], dtype=np.float32)
                rough[y0:y1, x0 : x0 + col_w] = 0.92
                continue
            x0 = c * col_w
            x1 = x0 + col_w
            col = palette[rng.choice(len(palette), p=probs)]
            jitter = rng.uniform(0.82, 1.18)
            seat_col = np.clip(col * jitter, 0.0, 1.0)
            # Torso block + tiny head dot
            img[y0 + 10 : y1 - 2, x0 + 2 : x1 - 2] = seat_col
            head_col = np.array([0.52, 0.40, 0.32], dtype=np.float32) * rng.uniform(0.75, 1.15)
            hx0 = x0 + col_w // 2 - 2
            img[y0 + 5 : y0 + 11, hx0 : hx0 + 4] = np.clip(head_col, 0.0, 1.0)
            rough[y0 + 5 : y1 - 2, x0 + 2 : x1 - 2] = rng.uniform(0.72, 0.90)

    alb_img = Image.fromarray((img * 255.0).astype(np.uint8), mode="RGB").filter(ImageFilter.GaussianBlur(radius=1.1))
    alb_img.save(albedo_path)
    Image.fromarray((rough * 255.0).astype(np.uint8), mode="L").save(rough_path)


def generate_adboard_banner(out_path: Path) -> None:
    w, h = 2048, 256
    img = Image.new("RGB", (w, h), (10, 18, 36))
    draw = ImageDraw.Draw(img)

    # Clean geometric broadcast LED segments (2 wide panels for crisp close-up legibility)
    segments = [
        ((10, 22, 54), (16, 175, 130), "MATCHDAY LIVE"),
        ((18, 32, 68), (225, 172, 42), "WORLD FOOTBALL"),
    ]
    seg_w = w // len(segments)
    font = None
    for candidate in (r"C:\Windows\Fonts\impact.ttf", r"C:\Windows\Fonts\arialbd.ttf"):
        if Path(candidate).exists():
            font = ImageFont.truetype(candidate, 84)
            break
    if font is None:
        font = ImageFont.load_default()

    for idx, (bg, accent, label) in enumerate(segments):
        x0 = idx * seg_w
        x1 = x0 + seg_w
        draw.rectangle((x0, 0, x1, h), fill=bg)
        draw.polygon([(x0, 0), (x0 + 90, 0), (x0 + 30, h), (x0, h)], fill=accent)
        draw.rectangle((x0, h - 14, x1, h), fill=accent)
        bbox = draw.textbbox((0, 0), label, font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        tx = x0 + 80 + (seg_w - 90 - tw) * 0.5 - bbox[0]
        ty = (h - th) * 0.5 - bbox[1]
        draw.text((tx, ty), label, font=font, fill=(240, 244, 248))

    img.save(out_path)


def generate_test_glb(out_path: Path) -> None:
    """Create a minimal valid glTF 2.0 binary (.glb) pavilion outside the far touchline (+Z_gltf / +Y_ue)."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    # Build two boxes: a dark slate stand block + gold canopy arch in glTF meters (Y-up, right-handed)
    # Placed behind far touchline: Z_gltf = -44..-52 m or +44..+52 m (let's place two symmetrical test pavilions at Z = +/-44 m so visible in Broadcast!)
    def make_box(cx: float, cy: float, cz: float, sx: float, sy: float, sz: float):
        hx, hy, hz = sx * 0.5, sy * 0.5, sz * 0.5
        # 24 vertices (4 per face) for crisp flat normals
        faces = [
            # +Z
            ((0, 0, 1), [(-hx, -hy, hz), (hx, -hy, hz), (hx, hy, hz), (-hx, hy, hz)]),
            # -Z
            ((0, 0, -1), [(hx, -hy, -hz), (-hx, -hy, -hz), (-hx, hy, -hz), (hx, hy, -hz)]),
            # +X
            ((1, 0, 0), [(hx, -hy, hz), (hx, -hy, -hz), (hx, hy, -hz), (hx, hy, hz)]),
            # -X
            ((-1, 0, 0), [(-hx, -hy, -hz), (-hx, -hy, hz), (-hx, hy, hz), (-hx, hy, -hz)]),
            # +Y
            ((0, 1, 0), [(-hx, hy, hz), (hx, hy, hz), (hx, hy, -hz), (-hx, hy, -hz)]),
            # -Y
            ((0, -1, 0), [(-hx, -hy, -hz), (hx, -hy, -hz), (hx, -hy, hz), (-hx, -hy, hz)]),
        ]
        pos = []
        nrm = []
        idx = []
        base = 0
        for n, corners in faces:
            for x, y, z in corners:
                pos.append((cx + x, cy + y, cz + z))
                nrm.append(n)
            idx.extend((base, base + 1, base + 2, base, base + 2, base + 3))
            base += 4
        return pos, nrm, idx

    # North pavilion (visible in BroadcastCamera): X=0, Y=6m height (center Y=6), Z=-46m (or +46m depending on glTF->UE axis; put at both or test!)
    # Note: in UE glTFRuntime default, glTF X/Y/Z map to UE meters: Z_ue = Y_gltf. Put 2 twin pavilions at Z_gltf = -46 and +46 just outside touchline +/-34m, height 10m!
    p1, n1, i1 = make_box(-60.0, 5.0, 0.0, 8.0, 10.0, 50.0)
    p2, n2, i2 = make_box(47.0, 5.0, 0.0, 8.0, 10.0, 50.0)
    positions = p1 + p2
    normals = n1 + n2
    offset = len(p1)
    indices = i1 + [k + offset for k in i2]

    pos_bytes = b"".join(struct.pack("<3f", *v) for v in positions)
    nrm_bytes = b"".join(struct.pack("<3f", *v) for v in normals)
    idx_bytes = b"".join(struct.pack("<H", v) for v in indices)
    while len(idx_bytes) % 4 != 0:
        idx_bytes += b"\x00"

    bin_blob = pos_bytes + nrm_bytes + idx_bytes
    xs = [v[0] for v in positions]
    ys = [v[1] for v in positions]
    zs = [v[2] for v in positions]

    gltf = {
        "asset": {"version": "2.0", "generator": "fm27_stage3c_test_glb"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0, "name": "TestDropInStadiumPavilion"}],
        "materials": [
            {
                "name": "TestStadiumGoldSlate",
                "pbrMetallicRoughness": {
                    "baseColorFactor": [0.76, 0.58, 0.18, 1.0],
                    "metallicFactor": 0.15,
                    "roughnessFactor": 0.45,
                },
            }
        ],
        "meshes": [
            {
                "primitives": [
                    {
                        "attributes": {"POSITION": 0, "NORMAL": 1},
                        "indices": 2,
                        "material": 0,
                    }
                ]
            }
        ],
        "buffers": [{"byteLength": len(bin_blob)}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(pos_bytes), "target": 34962},
            {"buffer": 0, "byteOffset": len(pos_bytes), "byteLength": len(nrm_bytes), "target": 34962},
            {"buffer": 0, "byteOffset": len(pos_bytes) + len(nrm_bytes), "byteLength": len(idx_bytes), "target": 34963},
        ],
        "accessors": [
            {
                "bufferView": 0,
                "componentType": 5126,
                "count": len(positions),
                "type": "VEC3",
                "min": [min(xs), min(ys), min(zs)],
                "max": [max(xs), max(ys), max(zs)],
            },
            {"bufferView": 1, "componentType": 5126, "count": len(normals), "type": "VEC3"},
            {"bufferView": 2, "componentType": 5123, "count": len(indices), "type": "SCALAR"},
        ],
    }
    json_bytes = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    while len(json_bytes) % 4 != 0:
        json_bytes += b" "

    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_blob)
    glb = (
        struct.pack("<III", 0x46546C67, 2, total_len)
        + struct.pack("<II", len(json_bytes), 0x4E4F534A)
        + json_bytes
        + struct.pack("<II", len(bin_blob), 0x004E4942)
        + bin_blob
    )
    out_path.write_bytes(glb)


def write_stadiums_readme() -> None:
    STADIUMS_DIR.mkdir(parents=True, exist_ok=True)
    (STADIUMS_DIR / "bundles").mkdir(parents=True, exist_ok=True)
    (STADIUMS_DIR / "README.md").write_text(
        """# Drop-In 3D Stadiums (`stadiums/`)

Place custom `.glb` / `.gltf` 3D stadiums here for automatic runtime loading in Unreal Engine (`Map_Gate3_Live`), or drop Unity `.bundle` stadium files into `stadiums/bundles/` for future conversion.

## Lookup order in UE5 (`FM27LiveBridge`)

1. `stadiums/config.json` (optional map of FM27 `HomeTeamId` string or `"default"` -> relative folder or `.glb` path).
2. `stadiums/<HomeTeamId>/stadium.glb` (plus optional `stadiums/<HomeTeamId>/stadium.json`).
3. `stadiums/default/stadium.glb` (plus optional `stadiums/default/stadium.json`).
4. Built-in default UE5 modular stadium bowl (`DefaultStadiumRoot`).

## Optional `stadium.json` schema

```json
{
  "file": "stadium.glb",
  "offset_cm": [0.0, 0.0, 0.0],
  "rotation_deg": [0.0, 0.0, 0.0],
  "scale": 1.0,
  "hide_default_stadium": true,
  "hide_default_pitch": false,
  "hide_default_goals": false
}
```

## Notes for BassyBoy FM27/FM26 `.bundle` stadium packs

- BassyBoy's stadium megapacks ship as Unity AssetBundles (`.bundle`) managed with tools like `BassyStadiumTools`.
- UE5 cannot load `.bundle` files directly; place any standalone `.bundle` stadium file you want to convert inside `stadiums/bundles/`.
- Press `R` in UE5 PIE to hot-reload drop-in `.glb` stadiums without restarting.
""",
        encoding="utf-8",
    )


def generate_goal_net_mesh_obj(out_path: Path, nx: int = 16, ny: int = 12) -> None:
    """Create a 100x100 cm subdivided XY plane matching /Engine/BasicShapes/Plane (written Y-up for UE5 Interchange)."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Subdivided 100x100 cm Goal Net Panel for WPO impact ripple", "o SM_GoalNetPanel"]
    # Emit vertices row by row spanning [-50, +50] cm in X and Y_ue (written as X, 0.0, -Y_ue -> UE Interchange Y-up->Z-up yields XY plane)
    for j in range(ny + 1):
        v = j / float(ny)
        y_ue = -50.0 + 100.0 * v
        for i in range(nx + 1):
            u = i / float(nx)
            x_ue = -50.0 + 100.0 * u
            # UE5 Interchange AssetImportTask reads OBJ coordinates directly as UE (X, Y, Z)
            lines.append(f"v {x_ue:.4f} {y_ue:.4f} 0.0000")
            lines.append(f"vt {u:.5f} {1.0 - v:.5f}")
    lines.append("vn 0.0000 0.0000 1.0000")
    cols = nx + 1
    for j in range(ny):
        for i in range(nx):
            i0 = j * cols + i + 1
            i1 = i0 + 1
            i2 = i0 + cols + 1
            i3 = i0 + cols
            lines.append(f"f {i0}/{i0}/1 {i1}/{i1}/1 {i2}/{i2}/1")
            lines.append(f"f {i0}/{i0}/1 {i2}/{i2}/1 {i3}/{i3}/1")
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    THIRD_PARTY_DIR.mkdir(parents=True, exist_ok=True)
    AMBIENTCG_DIR.mkdir(parents=True, exist_ok=True)
    GEN_DIR.mkdir(parents=True, exist_ok=True)

    records = []
    for asset_id in AMBIENTCG_IDS:
        try:
            records.append(download_ambientcg(asset_id, AMBIENTCG_DIR))
        except Exception as exc:
            if asset_id == "Ground037":
                records.append(download_ambientcg(AMBIENTCG_FALLBACK_GROUND, AMBIENTCG_DIR))
            else:
                raise RuntimeError(f"Failed downloading AmbientCG {asset_id}: {exc}") from exc

    generate_pitch_lines_mask(GEN_DIR / "T_Pitch_LinesMask.png")
    generate_pitch_wear_mask(GEN_DIR / "T_Pitch_WearMask.png")
    generate_match_ball(GEN_DIR / "T_MatchBall_Albedo.png", GEN_DIR / "T_MatchBall_Normal.png")
    generate_goal_net_alpha(GEN_DIR / "T_GoalNet_Alpha.png")
    generate_shirt_numbers_atlas(GEN_DIR / "T_ShirtNumbers_Atlas.png")
    generate_kit_fabric_normal(GEN_DIR / "T_KitFabric_Normal.png")
    generate_stadium_crowd_textures(GEN_DIR / "T_StadiumCrowd_Albedo.png", GEN_DIR / "T_StadiumCrowd_Roughness.png")
    generate_adboard_banner(GEN_DIR / "T_Adboard_Banner.png")
    generate_goal_net_mesh_obj(GEN_DIR / "SM_GoalNetPanel.obj")
    generate_test_glb(STADIUMS_DIR / "_test_sample" / "stadium.glb")
    (STADIUMS_DIR / "_test_sample" / "stadium.json").write_text(
        json.dumps(
            {
                "file": "stadium.glb",
                "offset_cm": [0.0, 0.0, 0.0],
                "rotation_deg": [0.0, 0.0, 0.0],
                "scale": 1.0,
                "hide_default_stadium": True,
                "hide_default_pitch": False,
                "hide_default_goals": False,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    write_stadiums_readme()

    lines = [
        "# Third-Party Assets & Licenses",
        "",
        "## AmbientCG Textures (CC0 1.0 Public Domain)",
        "",
    ]
    for rec in records:
        lines.append(f"- `{rec['id']}` (`2K-PNG`): {rec['url']} — License: `CC0 1.0 Universal` ({rec['status']}, 2026-11-28)")
    lines.extend(
        [
            "",
            "## Runtime glTF Loader Plugin",
            "",
            "- `glTFRuntime` (`ue5/FM27Gate2/Plugins/glTFRuntime`): https://github.com/rdeioris/glTFRuntime — License: `MIT` (2026-11-28)",
        ]
    )
    (THIRD_PARTY_DIR / "LICENSES.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("Stage 3C asset preparation COMPLETE:", json.dumps(records))


if __name__ == "__main__":
    main()
