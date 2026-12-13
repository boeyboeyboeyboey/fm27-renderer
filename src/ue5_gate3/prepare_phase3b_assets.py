"""Generate $0 procedural Phase 3B assets into assets/generated/ (gitignored):
  - T_MatchBall_Winter_Albedo.png  (1024x512 hi-vis winter match ball albedo, fluorescent yellow/orange + cobalt)
  - SM_CornerFlagPole.obj          (16-segment flexible fiberglass pole Z=0..158 cm, UV0.x=Z/158)
  - SM_CornerFlagCloth.obj         (12x6 subdivided corner flag cloth 42x28 cm at Z=128..156 cm)
  - SM_LEDPerimeterPanel.obj       (100x16x96 cm pitchside LED cabinet, front -Y LED screen face UV0=0..1)
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
from PIL import Image


ROOT = Path(__file__).resolve().parents[2]
GEN_DIR = ROOT / "assets" / "generated"


def generate_winter_ball_albedo(out_path: Path, width: int = 1024, height: int = 512) -> None:
    """High-visibility FIFA/UEFA winter match ball (vivid hi-vis yellow-lime, orange accents, dark navy seams)."""
    u = (np.arange(width, dtype=np.float32) + 0.5) / float(width)
    v = (np.arange(height, dtype=np.float32) + 0.5) / float(height)
    uu, vv = np.meshgrid(u, v)

    theta = uu * math.tau
    phi = vv * math.pi
    nx = np.sin(phi) * np.cos(theta)
    ny = np.sin(phi) * np.sin(theta)
    nz = np.cos(phi)

    # Icosahedral symmetry axes (12 vertices) for crisp modern soccer panel graphics
    gr = (1.0 + math.sqrt(5.0)) * 0.5
    raw_axes = [
        (0, 1, gr), (0, -1, gr), (0, 1, -gr), (0, -1, -gr),
        (1, gr, 0), (-1, gr, 0), (1, -gr, 0), (-1, -gr, 0),
        (gr, 0, 1), (-gr, 0, 1), (gr, 0, -1), (-gr, 0, -1),
    ]
    axes = np.array(raw_axes, dtype=np.float32)
    axes /= np.linalg.norm(axes, axis=1, keepdims=True)

    # Dot with all 12 axes -> Voronoi panel distance + graphic ring/chevron bands
    dots = nx[..., None] * axes[:, 0] + ny[..., None] * axes[:, 1] + nz[..., None] * axes[:, 2]
    sorted_dots = np.sort(dots, axis=-1)
    d1 = sorted_dots[..., -1]
    d2 = sorted_dots[..., -2]
    edge_gap = d1 - d2

    # Base hi-vis optic yellow (sRGB ~ #E8F218)
    img = np.zeros((height, width, 3), dtype=np.float32)
    img[..., 0] = 0.94
    img[..., 1] = 0.95
    img[..., 2] = 0.08

    # Bold high-contrast electric blue/navy graphic rings around icosahedron vertices
    ring = (d1 > 0.855) & (d1 < 0.925)
    inner_core = d1 >= 0.925
    orange_band = (d1 > 0.805) & (d1 <= 0.855)

    img[orange_band] = (0.98, 0.34, 0.04)  # fluorescent safety orange collar
    img[ring] = (0.06, 0.14, 0.48)         # deep cobalt navy graphic ring
    img[inner_core] = (0.97, 0.98, 0.12)   # optic yellow center dot

    # Crisp thermal-bonded panel seams
    seam = edge_gap < 0.018
    img[seam] = (0.09, 0.10, 0.14)

    # Subtle micro-dimple texture variation
    dimple = 0.97 + 0.03 * np.sin(uu * 180.0 * math.pi) * np.cos(vv * 90.0 * math.pi)
    img = np.clip(img * dimple[..., None], 0.0, 1.0)
    Image.fromarray(np.round(img * 255.0).astype(np.uint8), mode="RGB").save(out_path)
    print(f"Wrote {out_path.name} ({width}x{height})")


def generate_corner_flag_pole_obj(out_path: Path) -> None:
    """16-segment flexible fiberglass corner flag pole Z=0..158 cm, radius 2.2 cm.

    UV0.x = 0.0..1.0 around circumference (non-degenerate tangents).
    UV0.y (UE space) = Z / 158.0 (pre-flipped 1-v in OBJ) for cantilever WPO bend.
    """
    lines = ["# FM27 Phase 3B flexible corner flag pole (16 rings, UE cm Z-up)", "o SM_CornerFlagPole"]
    nz_seg = 16
    n_rad = 8
    height_cm = 158.0
    verts = []
    rings: list[list[int]] = []
    for iz in range(nz_seg + 1):
        tz = iz / float(nz_seg)
        z = tz * height_cm
        r = 2.25 - 0.35 * tz
        ring = []
        for ir in range(n_rad + 1):
            tr = ir / float(n_rad)
            a = tr * math.tau
            ca, sa = math.cos(a), math.sin(a)
            verts.append((r * ca, r * sa, z, tr, 1.0 - tz, ca, sa, 0.0))
            ring.append(len(verts))
        rings.append(ring)
    tris = []
    for iz in range(nz_seg):
        for ir in range(n_rad):
            a, b = rings[iz][ir], rings[iz][ir + 1]
            c, d = rings[iz + 1][ir + 1], rings[iz + 1][ir]
            tris.append((a, b, c))
            tris.append((a, c, d))
    for vx, vy, vz, u, v, nx, ny, nz in verts:
        lines.append(f"v {vx:.4f} {vy:.4f} {vz:.4f}")
        lines.append(f"vt {u:.5f} {v:.5f}")
        lines.append(f"vn {nx:.5f} {ny:.5f} {nz:.5f}")
    for a, b, c in tris:
        lines.append(f"f {a}/{a}/{a} {b}/{b}/{b} {c}/{c}/{c}")
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {out_path.name} ({len(verts)} verts, {len(tris)} tris)")


def generate_corner_flag_cloth_obj(out_path: Path) -> None:
    """12x6 subdivided corner flag cloth (42 x 28 cm) anchored at pole top Z=128..156 cm.

    Origin sits at the pole's ground socket (0, 0, 0) so cloth & pole share the EXACT same pivot!
    UV0.x = 0.0 at pole -> 1.0 at fly edge (never flipped by OBJ).
    UV0.y (UE space) = Z / 158.0 (so cloth follows pole cantilever bend identically).
    """
    lines = ["# FM27 Phase 3B subdivided corner flag cloth (pivot at pole ground socket Z=0)", "o SM_CornerFlagCloth"]
    nx_seg, nz_seg = 12, 6
    verts = []
    grid: list[list[int]] = []
    for iz in range(nz_seg + 1):
        row = []
        tz = iz / float(nz_seg)
        z = 128.0 + tz * 28.0
        v_ue = z / 158.0
        for ix in range(nx_seg + 1):
            tx = ix / float(nx_seg)
            # Subtle pennant taper toward fly edge
            z_taper = z + (0.5 - tz) * 4.0 * tx
            x = 2.0 + tx * 42.0
            y = math.sin(tx * math.pi * 1.4) * 1.8 * tx
            verts.append((x, y, z_taper, tx, 1.0 - v_ue, 0.0, 1.0, 0.0))
            row.append(len(verts))
        grid.append(row)
    tris = []
    for iz in range(nz_seg):
        for ix in range(nx_seg):
            a, b = grid[iz][ix], grid[iz][ix + 1]
            c, d = grid[iz + 1][ix + 1], grid[iz + 1][ix]
            tris.append((a, b, c))
            tris.append((a, c, d))
    for vx, vy, vz, u, v, nx, ny, nz in verts:
        lines.append(f"v {vx:.4f} {vy:.4f} {vz:.4f}")
        lines.append(f"vt {u:.5f} {v:.5f}")
        lines.append(f"vn {nx:.5f} {ny:.5f} {nz:.5f}")
    for a, b, c in tris:
        lines.append(f"f {a}/{a}/{a} {b}/{b}/{b} {c}/{c}/{c}")
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {out_path.name} ({len(verts)} verts, {len(tris)} tris)")


def generate_led_perimeter_panel_obj(out_path: Path) -> None:
    """100 x 14 x 96 cm pitchside LED display cabinet (centered X=[-50..50], Y=[-7..7], Z=[0..96]).

    Front face (Y = -7 cm, facing -Y into the pitch when placed on North touchline) carries UV0 = (0..1, 0..1)
    where UE UV.x runs left-to-right (-X to +X) and UE UV.y runs top-to-bottom (Z=96 -> 0, pre-flipped for OBJ).
    Back/top/side casing faces carry UV.y = 0.02 (masked in shader as dark matte aluminum bezel!).
    """
    lines = ["# FM27 Phase 3B pitchside LED perimeter panel (100x14x96 cm, front face -Y)", "o SM_LEDPerimeterPanel"]
    hx, hy, hz = 50.0, 7.0, 96.0
    # Each quad: (p0, p1, p2, p3, uv0, uv1, uv2, uv3, normal)
    # Note: UE5 OBJ importer negates Y and flips V (v_ue = 1 - v_obj).
    # Write front face at OBJ Y = +hy so in UE5 it sits at Y = -hy (facing -Y toward South camera!).
    quads = [
        # Front LED screen face (OBJ normal +Y -> UE normal -Y facing South camera).
        # Verified directly in UE 5.8 DX12 run1: looking +Y in left-handed UE puts +X on screen-left
        # and -X on screen-right, while UE OBJ import flips V (v_ue = 1 - v_obj), so flip ONLY u (keep v=0 at bottom, v=1 at top).
        ((-hx, hy, 0.0), (-hx, hy, hz), (hx, hy, hz), (hx, hy, 0.0),
         (1.0, 0.0), (1.0, 1.0), (0.0, 1.0), (0.0, 0.0), (0.0, 1.0, 0.0)),
        # Back matte casing (OBJ v=-0.10..-0.20 -> UE v_ue=1.10..1.20 > 1.02 -> dark aluminum cabinet)
        ((hx, -hy, 0.0), (-hx, -hy, 0.0), (-hx, -hy, hz), (hx, -hy, hz),
         (0.0, -0.10), (1.0, -0.10), (1.0, -0.20), (0.0, -0.20), (0.0, -1.0, 0.0)),
        # Top rubber safety cap (Z = hz)
        ((-hx, hy, hz), (hx, hy, hz), (hx, -hy, hz), (-hx, -hy, hz),
         (0.0, -0.10), (1.0, -0.10), (1.0, -0.20), (0.0, -0.20), (0.0, 0.0, 1.0)),
        # Left end cap (X = -hx)
        ((-hx, -hy, 0.0), (-hx, hy, 0.0), (-hx, hy, hz), (-hx, -hy, hz),
         (0.0, -0.10), (1.0, -0.10), (1.0, -0.20), (0.0, -0.20), (-1.0, 0.0, 0.0)),
        # Right end cap (X = +hx)
        ((hx, hy, 0.0), (hx, -hy, 0.0), (hx, -hy, hz), (hx, hy, hz),
         (0.0, -0.10), (1.0, -0.10), (1.0, -0.20), (0.0, -0.20), (1.0, 0.0, 0.0)),
    ]
    vid = 1
    for p0, p1, p2, p3, uv0, uv1, uv2, uv3, n in quads:
        for p, uv in ((p0, uv0), (p1, uv1), (p2, uv2), (p3, uv3)):
            lines.append(f"v {p[0]:.4f} {p[1]:.4f} {p[2]:.4f}")
            lines.append(f"vt {uv[0]:.5f} {uv[1]:.5f}")
            lines.append(f"vn {n[0]:.4f} {n[1]:.4f} {n[2]:.4f}")
        lines.append(f"f {vid}/{vid}/{vid} {vid+1}/{vid+1}/{vid+1} {vid+2}/{vid+2}/{vid+2}")
        lines.append(f"f {vid}/{vid}/{vid} {vid+2}/{vid+2}/{vid+2} {vid+3}/{vid+3}/{vid+3}")
        vid += 4
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {out_path.name} ({vid - 1} verts, {len(quads) * 2} tris)")


def main() -> None:
    GEN_DIR.mkdir(parents=True, exist_ok=True)
    generate_winter_ball_albedo(GEN_DIR / "T_MatchBall_Winter_Albedo.png")
    generate_corner_flag_pole_obj(GEN_DIR / "SM_CornerFlagPole.obj")
    generate_corner_flag_cloth_obj(GEN_DIR / "SM_CornerFlagCloth.obj")
    generate_led_perimeter_panel_obj(GEN_DIR / "SM_LEDPerimeterPanel.obj")


if __name__ == "__main__":
    main()
