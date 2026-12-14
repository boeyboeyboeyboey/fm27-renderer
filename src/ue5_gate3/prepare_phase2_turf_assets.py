"""Generate deterministic $0 procedural assets for Broadcast Overhaul Phase 2 turf.

Outputs under assets/generated/:
  1. T_Turf_BladeNoise.png (1024x1024 seamless linear RGBA):
     - R: fine tapered grass blade height field (dense roots -> sparse sharp tips)
     - G: clump-scale broadcast height field (anti-shimmer mid/far density)
     - B: per-blade warmth/straw micro-variation
     - A: per-blade directional scatter noise
  2. T_Turf_LiveWearDefault.png (4x4 linear RGBA):
     - Neutral (128, 128, 0, 0) default for LiveWearTex parameter before runtime bind.
  3. SM_TurfShells.obj:
     - 16 stacked horizontal quads spanning [-50, +50] cm (matching Engine Plane),
       Z from +0.12 cm to +2.20 cm (32 triangles, upward +Z normals, clean [0,1] UVs).
  4. SM_TurfClump3D.obj:
     - 72 curved, tapered 3D grass blades arranged organically across a 26 cm disc
       (heights 2.1..3.7 cm, 2 height segments per blade, UV.x = 0 root -> 1 tip).
"""

from __future__ import annotations

import math
from pathlib import Path
import random
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
GEN_DIR = ROOT / "assets" / "generated"


def _periodic_value_noise(size: int, freq: int, rng: np.random.Generator) -> np.ndarray:
    """Smooth tileable 2D value noise on [0, 1] at integer frequency `freq`."""
    grid = rng.random((freq, freq), dtype=np.float32)
    coords = np.linspace(0.0, float(freq), size, endpoint=False, dtype=np.float32)
    ix = np.floor(coords).astype(np.int32)
    fx = coords - ix
    # Quintic smoothstep
    sx = fx * fx * fx * (fx * (fx * 6.0 - 15.0) + 10.0)
    ix0 = ix % freq
    ix1 = (ix0 + 1) % freq

    v00 = grid[ix0[:, None], ix0[None, :]]
    v10 = grid[ix0[:, None], ix1[None, :]]
    v01 = grid[ix1[:, None], ix0[None, :]]
    v11 = grid[ix1[:, None], ix1[None, :]]

    top = v00 + (v10 - v00) * sx[None, :]
    bot = v01 + (v11 - v01) * sx[None, :]
    return top + (bot - top) * sx[:, None]


def _periodic_voronoi_blades(size: int, cells: int, rng: np.random.Generator) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Tileable 2D cellular grass-blade distance + per-cell height and warmth.

    Returns (height_field, cell_warmth, cell_scatter) all float32 in [0, 1].
    """
    pts_y = rng.random((cells, cells), dtype=np.float32)
    pts_x = rng.random((cells, cells), dtype=np.float32)
    cell_h = 0.36 + 0.64 * rng.random((cells, cells), dtype=np.float32)
    cell_warm = rng.random((cells, cells), dtype=np.float32)
    cell_ang = rng.random((cells, cells), dtype=np.float32)

    gy = np.linspace(0.0, float(cells), size, endpoint=False, dtype=np.float32)
    gx = np.linspace(0.0, float(cells), size, endpoint=False, dtype=np.float32)
    iy = np.floor(gy).astype(np.int32)
    ix = np.floor(gx).astype(np.int32)
    fy = gy - iy
    fx = gx - ix

    best_d2 = np.full((size, size), 1e9, dtype=np.float32)
    best_h = np.zeros((size, size), dtype=np.float32)
    best_w = np.zeros((size, size), dtype=np.float32)
    best_a = np.zeros((size, size), dtype=np.float32)

    for dy in (-1, 0, 1):
        ny = (iy + dy) % cells
        for dx in (-1, 0, 1):
            nx = (ix + dx) % cells
            px = pts_x[ny[:, None], nx[None, :]] + float(dx)
            py = pts_y[ny[:, None], nx[None, :]] + float(dy)
            ddx = px - fx[None, :]
            ddy = py - fy[:, None]
            d2 = ddx * ddx + ddy * ddy
            mask = d2 < best_d2
            best_d2 = np.where(mask, d2, best_d2)
            best_h = np.where(mask, cell_h[ny[:, None], nx[None, :]], best_h)
            best_w = np.where(mask, cell_warm[ny[:, None], nx[None, :]], best_w)
            best_a = np.where(mask, cell_ang[ny[:, None], nx[None, :]], best_a)

    dist = np.sqrt(np.maximum(best_d2, 0.0))
    # Tapered blade cone with crisp inter-blade dark pockets so shell layers read as real grass fibers.
    taper = np.clip(1.0 - dist / 0.62, 0.0, 1.0)
    height = np.clip((taper ** 1.10) * best_h, 0.0, 1.0)
    return height, best_w, best_a


def generate_blade_noise_texture(out_path: Path, size: int = 1024) -> None:
    rng = np.random.default_rng(20261213)
    # Fine blades (72x72 cells over 42cm tile -> ~0.58 cm blade pitch)
    fine_h, fine_w, fine_a = _periodic_voronoi_blades(size, 72, rng)
    # Secondary interleaved blade layer (112x112 cells) for lush overlap
    mid_h, mid_w, _ = _periodic_voronoi_blades(size, 112, rng)
    r_field = np.maximum(fine_h, mid_h * 0.92)

    # Clump-scale broadcast height field (anti-shimmer at 25-85 m distance with crisp tuft grain)
    clump_n1 = _periodic_value_noise(size, 16, rng)
    clump_n2 = _periodic_value_noise(size, 32, rng)
    clump_n3 = _periodic_value_noise(size, 64, rng)
    g_field = np.clip(0.08 + 0.42 * clump_n1 + 0.30 * clump_n2 + 0.28 * clump_n3, 0.0, 1.0)
    g_field = np.clip((g_field - 0.14) / 0.80, 0.0, 1.0) ** 1.15

    b_field = np.clip(0.55 * fine_w + 0.25 * mid_w + 0.20 * clump_n2, 0.0, 1.0)
    a_field = np.clip(0.65 * fine_a + 0.35 * clump_n3, 0.0, 1.0)

    rgba = np.stack([r_field, g_field, b_field, a_field], axis=-1)
    u8 = np.clip(np.round(rgba * 255.0), 0, 255).astype(np.uint8)
    Image.fromarray(u8, mode="RGBA").save(out_path)

    # Seamless edge check
    edge_diff_x = float(np.mean(np.abs(rgba[:, 0, :2] - rgba[:, -1, :2])))
    edge_diff_y = float(np.mean(np.abs(rgba[0, :, :2] - rgba[-1, :, :2])))
    print(f"Wrote {out_path.name} ({size}x{size}, R mean={r_field.mean():.3f}, G mean={g_field.mean():.3f}, seam_diff={edge_diff_x:.4f}/{edge_diff_y:.4f})")


def generate_default_live_wear_texture(out_path: Path) -> None:
    # Neutral RGBA = (128, 128, 0, 0): zero bend (0.5, 0.5), zero trample, zero permanent mud/wear
    arr = np.zeros((4, 4, 4), dtype=np.uint8)
    arr[:, :, 0] = 128
    arr[:, :, 1] = 128
    Image.fromarray(arr, mode="RGBA").save(out_path)
    print(f"Wrote {out_path.name} (4x4 neutral 128,128,0,0)")


def generate_turf_shells_obj(out_path: Path, num_layers: int = 16, z_min: float = 0.12, z_max: float = 2.20) -> None:
    """16 stacked horizontal quads [-50, +50] cm in UE (X, Y, Z) matching Engine Plane."""
    lines = [
        "# FM27 Phase 2 16-layer parallax turf shells ([-50, +50] cm unit plane, Z in [0.12, 2.20] cm)",
        "o SM_TurfShells",
    ]
    v_idx = 1
    vt_idx = 1
    vn_idx = 1
    lines.append("vn 0.0 0.0 1.0")
    for layer in range(num_layers):
        t = (layer + 1) / float(num_layers)
        z = z_min + (z_max - z_min) * (layer / float(max(num_layers - 1, 1)))
        # Counter-clockwise winding viewed from +Z so normal points +Z
        verts = [
            (-50.0, -50.0, z, 0.0, 0.0),
            ( 50.0, -50.0, z, 1.0, 0.0),
            ( 50.0,  50.0, z, 1.0, 1.0),
            (-50.0,  50.0, z, 0.0, 1.0),
        ]
        for vx, vy, vz, u, v in verts:
            lines.append(f"v {vx:.4f} {vy:.4f} {vz:.4f}")
            lines.append(f"vt {u:.4f} {v:.4f}")
        a, b, c, d = v_idx, v_idx + 1, v_idx + 2, v_idx + 3
        ta, tb, tc, td = vt_idx, vt_idx + 1, vt_idx + 2, vt_idx + 3
        lines.append(f"f {a}/{ta}/{vn_idx} {b}/{tb}/{vn_idx} {c}/{tc}/{vn_idx}")
        lines.append(f"f {a}/{ta}/{vn_idx} {c}/{tc}/{vn_idx} {d}/{td}/{vn_idx}")
        v_idx += 4
        vt_idx += 4
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {out_path.name} ({num_layers} layers, {num_layers * 2} tris, Z=[{z_min:.2f}, {z_max:.2f}] cm)")


def generate_turf_clump_obj(out_path: Path, num_blades: int = 72) -> None:
    """72 organically curved, tapered 3D grass blades across a 26 cm disc.

    Each blade has 2 height segments (quad + tip triangle = 3 tris -> 216 tris total per clump).
    UV.x = 0 at root -> 1 at tip (U is never flipped by OBJ importers); UV.y = 0..1 across width.
    """
    rng = random.Random(20261213)
    lines = [
        "# FM27 Phase 2 3D grass blade clump (72 curved tapered blades, 216 tris, UE cm Z-up)",
        "o SM_TurfClump3D",
    ]
    v_idx = 1
    vt_idx = 1
    vn_idx = 1
    tri_count = 0

    for i in range(num_blades):
        # Golden-angle spiral disc distribution for lush, even coverage across 26 cm diameter
        r = 13.0 * math.sqrt((i + 0.5) / float(num_blades))
        theta = i * 2.399963229728653 + rng.uniform(-0.28, 0.28)
        bx = r * math.cos(theta)
        by = r * math.sin(theta)

        yaw = rng.uniform(0.0, math.tau)
        lx, ly = math.cos(yaw), math.sin(yaw)
        tx, ty = -ly, lx

        height = rng.uniform(2.1, 3.7)
        half_w0 = rng.uniform(0.36, 0.54)
        half_w1 = half_w0 * 0.58
        lean1 = rng.uniform(0.35, 0.78)
        lean2 = lean1 + rng.uniform(0.60, 1.30)
        z0 = -0.08  # root anchored into soil
        z1 = height * 0.54
        z2 = height

        p0l = (bx - tx * half_w0, by - ty * half_w0, z0)
        p0r = (bx + tx * half_w0, by + ty * half_w0, z0)
        p1l = (bx + lx * lean1 - tx * half_w1, by + ly * lean1 - ty * half_w1, z1)
        p1r = (bx + lx * lean1 + tx * half_w1, by + ly * lean1 + ty * half_w1, z1)
        p2  = (bx + lx * lean2, by + ly * lean2, z2)

        nx, ny, nz = lx * 0.18, ly * 0.18, 0.984
        n_len = math.sqrt(nx * nx + ny * ny + nz * nz)
        nx, ny, nz = nx / n_len, ny / n_len, nz / n_len

        # Store tip height [0=root, 1=tip] in U (UV0.x) so OBJ V-flip never inverts root/tip!
        pts = [
            (p0l, 0.00, 0.0),
            (p0r, 0.00, 1.0),
            (p1l, 0.55, 0.15),
            (p1r, 0.55, 0.85),
            (p2,  1.00, 0.5),
        ]
        for (vx, vy, vz), u, v in pts:
            lines.append(f"v {vx:.4f} {vy:.4f} {vz:.4f}")
            lines.append(f"vt {u:.4f} {v:.4f}")
        lines.append(f"vn {nx:.4f} {ny:.4f} {nz:.4f}")

        i0l, i0r, i1l, i1r, i2 = v_idx, v_idx + 1, v_idx + 2, v_idx + 3, v_idx + 4
        lines.append(f"f {i0l}/{i0l}/{vn_idx} {i0r}/{i0r}/{vn_idx} {i1r}/{i1r}/{vn_idx}")
        lines.append(f"f {i0l}/{i0l}/{vn_idx} {i1r}/{i1r}/{vn_idx} {i1l}/{i1l}/{vn_idx}")
        lines.append(f"f {i1l}/{i1l}/{vn_idx} {i1r}/{i1r}/{vn_idx} {i2}/{i2}/{vn_idx}")
        v_idx += 5
        vt_idx += 5
        vn_idx += 1
        tri_count += 3

    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {out_path.name} ({num_blades} blades, {tri_count} tris)")


def main() -> None:
    GEN_DIR.mkdir(parents=True, exist_ok=True)
    generate_blade_noise_texture(GEN_DIR / "T_Turf_BladeNoise.png", size=1024)
    generate_default_live_wear_texture(GEN_DIR / "T_Turf_LiveWearDefault.png")
    generate_turf_shells_obj(GEN_DIR / "SM_TurfShells.obj")
    generate_turf_clump_obj(GEN_DIR / "SM_TurfClump3D.obj")


if __name__ == "__main__":
    main()
