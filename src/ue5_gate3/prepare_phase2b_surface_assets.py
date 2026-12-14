"""Generate deterministic $0 procedural assets for Broadcast Overhaul Phase 2B.

Outputs under assets/generated/:
  1. T_Pitch_HotspotWear.png (2048x1024 linear RGBA, exact [-5300..+5300] x [-3950..+3950] cm):
     - R: football traffic/baldness hotspot priority (6-yard goalmouths, penalty spots,
          centre spot/circle, penalty boxes, linesman touchline trenches, technical areas,
          corner arcs, plus organic FBM breakup)
     - G: patchy chlorosis / grass yellowing / thatch stress
     - B: micro-drainage standing-water depression bias
     - A: aggregate / drag-mat / rubber-crumb macro variation
  2. T_Surface_Aggregate.png (1024x1024 seamless linear RGBA):
     - R: fine granular grit / sand / crushed-brick height
     - G: medium aggregate clumping & brushed drag-mat streak height
     - B: sharp scattered black SBR rubber-crumb pellets for 3G SyntheticSoftType
     - A: micro-roughness / quartz sparkle variation
  3. T_Surface_AggregateNrm.png (1024x1024 seamless tangent-space Normal map)
  4. SM_TurfDebrisClod.obj (20-tri organic faceted clod/droplet mesh for reactive bursts)
"""

from __future__ import annotations

import math
from pathlib import Path
import random
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
GEN_DIR = ROOT / "assets" / "generated"


def _periodic_value_noise(h: int, w: int, freq_y: int, freq_x: int, rng: np.random.Generator) -> np.ndarray:
    grid = rng.random((freq_y, freq_x), dtype=np.float32)
    cy = np.linspace(0.0, float(freq_y), h, endpoint=False, dtype=np.float32)
    cx = np.linspace(0.0, float(freq_x), w, endpoint=False, dtype=np.float32)
    iy = np.floor(cy).astype(np.int32)
    ix = np.floor(cx).astype(np.int32)
    fy = cy - iy
    fx = cx - ix
    sy = fy * fy * fy * (fy * (fy * 6.0 - 15.0) + 10.0)
    sx = fx * fx * fx * (fx * (fx * 6.0 - 15.0) + 10.0)
    iy0 = iy % freq_y
    iy1 = (iy0 + 1) % freq_y
    ix0 = ix % freq_x
    ix1 = (ix0 + 1) % freq_x

    v00 = grid[iy0[:, None], ix0[None, :]]
    v10 = grid[iy0[:, None], ix1[None, :]]
    v01 = grid[iy1[:, None], ix0[None, :]]
    v11 = grid[iy1[:, None], ix1[None, :]]
    top = v00 + (v10 - v00) * sx[None, :]
    bot = v01 + (v11 - v01) * sx[None, :]
    return top + (bot - top) * sy[:, None]


def _fbm_2d(h: int, w: int, base_fy: int, base_fx: int, octaves: int, rng: np.random.Generator) -> np.ndarray:
    acc = np.zeros((h, w), dtype=np.float32)
    amp = 0.5
    norm = 0.0
    for o in range(octaves):
        scale = 1 << o
        acc += amp * _periodic_value_noise(h, w, base_fy * scale, base_fx * scale, rng)
        norm += amp
        amp *= 0.52
    return acc / max(norm, 1e-6)


def _smoothstep(edge0: float, edge1: float, x: np.ndarray) -> np.ndarray:
    t = np.clip((x - edge0) / (edge1 - edge0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def generate_hotspot_wear_texture(out_path: Path, width: int = 2048, height: int = 1024) -> None:
    rng = np.random.default_rng(20261214)

    # Exact world-space pitch mapping matching HLSL uv_pitch:
    # u = (x + 5300) / 10600, v = (y + 3950) / 7900
    xs = np.linspace(-5300.0, 5300.0, width, dtype=np.float32)[None, :]
    ys = np.linspace(-3950.0, 3950.0, height, dtype=np.float32)[:, None]
    ax = np.abs(xs)
    ay = np.abs(ys)

    fbm_macro = _fbm_2d(height, width, 6, 10, 4, rng)
    fbm_detail = _fbm_2d(height, width, 24, 40, 3, rng)
    fbm_patch = _fbm_2d(height, width, 10, 16, 4, rng)
    warp_x = (fbm_macro - 0.5) * 340.0 + (fbm_detail - 0.5) * 110.0
    warp_y = (fbm_patch - 0.5) * 300.0 + (fbm_detail - 0.5) * 110.0

    # 1. Six-yard goalmouth mud pits (organic ragged lobe right in front of the goal line, not a rectangle)
    gx = ax + warp_x * 0.95
    gy = ay + warp_y * 0.95
    d_goal = np.sqrt(((ax - 5130.0) / 310.0) ** 2 + (ys / 430.0) ** 2) + (fbm_macro - 0.5) * 0.55 + (fbm_detail - 0.5) * 0.35
    goal_core = (1.0 - _smoothstep(0.45, 1.25, d_goal)) * (1.0 - _smoothstep(5255.0, 5330.0, ax))
    d_six = np.sqrt(((ax - 4920.0) / 560.0) ** 2 + (ys / 820.0) ** 2) + (fbm_patch - 0.5) * 0.65 + (fbm_detail - 0.5) * 0.40
    six_yard = (1.0 - _smoothstep(0.55, 1.35, d_six)) * (1.0 - _smoothstep(5255.0, 5340.0, ax)) * 0.72

    # 2. Penalty spots (|x|=4150, y=0) + run-up scuff toward top of box
    d_pen = np.sqrt((ax - 4150.0) ** 2 + (ys * 1.1) ** 2) + (fbm_detail - 0.5) * 55.0
    pen_spot = (1.0 - _smoothstep(42.0, 135.0, d_pen)) * 0.94
    pen_runup = (
        _smoothstep(3820.0, 4020.0, ax)
        * (1.0 - _smoothstep(4140.0, 4220.0, ax))
        * (1.0 - _smoothstep(45.0, 165.0, ay))
    ) * 0.52

    # 3. Penalty box central traffic (crowding, clearances, set pieces)
    pen_box = (
        _smoothstep(3480.0, 3820.0, gx)
        * (1.0 - _smoothstep(4850.0, 5240.0, gx))
        * (1.0 - _smoothstep(750.0, 1550.0, gy))
    ) * (0.38 + 0.34 * fbm_detail)

    # 4. Centre spot, centre-circle scuff ring, and central midfield spine
    r_center = np.sqrt(xs * xs + ys * ys) + (fbm_detail - 0.5) * 120.0
    center_spot = (1.0 - _smoothstep(55.0, 185.0, r_center)) * 0.86
    center_ring = (1.0 - _smoothstep(85.0, 250.0, np.abs(r_center - 915.0))) * (0.36 + 0.28 * fbm_detail)
    midfield_spine = (
        (1.0 - _smoothstep(950.0, 2700.0, ax + warp_x * 0.5))
        * (1.0 - _smoothstep(700.0, 1850.0, ay + warp_y * 0.5))
    ) * (0.34 + 0.32 * fbm_macro)

    # 5. Wide wing corridors (wingers/fullbacks sprinting along flanks)
    wing_lanes = (
        (1.0 - _smoothstep(1800.0, 4600.0, ax))
        * _smoothstep(2150.0, 2650.0, ay + warp_y * 0.4)
        * (1.0 - _smoothstep(3150.0, 3420.0, ay))
    ) * (0.28 + 0.32 * fbm_patch)

    # 6. Assistant referee ("linesman") touchline trenches (organic broken wear along opposite halves)
    ar_wobble = (fbm_detail - 0.5) * 55.0
    ar_north = (
        _smoothstep(-80.0, 260.0, xs)
        * (1.0 - _smoothstep(4950.0, 5260.0, xs))
        * (1.0 - _smoothstep(25.0, 105.0, np.abs(ys - 3495.0 + ar_wobble)))
    ) * (0.48 + 0.36 * fbm_patch)
    ar_south = (
        _smoothstep(-80.0, 260.0, -xs)
        * (1.0 - _smoothstep(4950.0, 5260.0, -xs))
        * (1.0 - _smoothstep(25.0, 105.0, np.abs(ys + 3495.0 + ar_wobble)))
    ) * (0.48 + 0.36 * fbm_patch)

    # 7. Technical areas ("manager's trench" on South side)
    tech_area = (
        _smoothstep(480.0, 660.0, ax)
        * (1.0 - _smoothstep(1520.0, 1750.0, ax))
        * (1.0 - _smoothstep(45.0, 155.0, np.abs(ys + 3730.0 + ar_wobble)))
    ) * (0.54 + 0.30 * fbm_detail)

    # 8. Corner-kick arcs (all 4 corners)
    d_corner = np.sqrt((ax - 5250.0) ** 2 + (ay - 3400.0) ** 2) + (fbm_detail - 0.5) * 65.0
    corners = (1.0 - _smoothstep(90.0, 265.0, d_corner)) * 0.72

    # Organic background wear so Terrible (0) breaks up patchy grass across the whole pitch
    base_organic = np.clip(0.06 + 0.36 * (fbm_macro * 0.55 + fbm_patch * 0.45) * (0.65 + 0.70 * fbm_detail), 0.0, 0.45)

    # Combine with jagged clump breakup so edges never look like airbrushed ovals
    hotspot = np.maximum.reduce([
        goal_core,
        six_yard,
        pen_spot,
        pen_runup,
        pen_box,
        center_spot,
        center_ring,
        midfield_spine,
        wing_lanes,
        ar_north,
        ar_south,
        tech_area,
        corners,
        base_organic,
    ])
    clump_edge = 0.76 + 0.46 * fbm_detail
    r_wear = np.clip(hotspot * clump_edge, 0.0, 1.0)

    # G: patchy chlorosis / grass yellowing stress (leads baldness so wear starts by yellowing/thinning)
    g_stress = np.clip(np.maximum(r_wear * 0.88, fbm_patch * 0.72 + fbm_detail * 0.24), 0.0, 1.0)

    # B: micro-drainage standing-water depressions (correlates with low-lying worn pockets + patchy basins)
    fbm_puddle = _fbm_2d(height, width, 8, 14, 4, rng)
    b_drain = np.clip(fbm_puddle * 0.72 + goal_core * 0.22 + wing_lanes * 0.28 + pen_box * 0.14, 0.0, 1.0)

    # A: subtle drag-mat sweep lines (along X) + broad tonal aggregate/crumb density variation
    drag_streaks = _periodic_value_noise(height, width, 96, 6, rng)
    a_macro = np.clip(0.66 * fbm_macro + 0.12 * drag_streaks + 0.22 * fbm_detail, 0.0, 1.0)

    rgba = np.stack([r_wear, g_stress, b_drain, a_macro], axis=-1)
    u8 = np.clip(np.round(rgba * 255.0), 0, 255).astype(np.uint8)
    Image.fromarray(u8, mode="RGBA").save(out_path)
    print(
        f"Wrote {out_path.name} ({width}x{height}, R mean={r_wear.mean():.3f} max={r_wear.max():.3f}, "
        f"G mean={g_stress.mean():.3f}, B mean={b_drain.mean():.3f})"
    )


def generate_surface_aggregate_textures(out_data: Path, out_nrm: Path, size: int = 1024) -> None:
    rng = np.random.default_rng(20261215)

    # Fine high-frequency mineral grain (sand, crushed brick, stone dust)
    fine_n = _fbm_2d(size, size, 96, 96, 3, rng)
    speck = rng.random((size, size), dtype=np.float32)
    r_fine = np.clip(fine_n * 0.72 + speck * 0.28, 0.0, 1.0)

    # Medium aggregate clumping + subtle drag-mat brush direction
    med_n = _fbm_2d(size, size, 24, 24, 3, rng)
    brush_n = _periodic_value_noise(size, size, 64, 8, rng)
    g_med = np.clip(med_n * 0.70 + brush_n * 0.30, 0.0, 1.0)

    # Sharp scattered black SBR rubber-crumb pellets for 3G SyntheticSoftType (~14% crisp speckles)
    crumb_field = np.zeros((size, size), dtype=np.float32)
    num_pellets = 16000
    py = rng.integers(0, size, size=num_pellets)
    px = rng.integers(0, size, size=num_pellets)
    rad = rng.choice([1, 1, 2], size=num_pellets)
    val = rng.uniform(0.65, 1.0, size=num_pellets).astype(np.float32)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            d2 = dx * dx + dy * dy
            if d2 == 0:
                crumb_field[py, px] = np.maximum(crumb_field[py, px], val)
            elif d2 == 1:
                m = rad >= 2
                crumb_field[(py[m] + dy) % size, (px[m] + dx) % size] = np.maximum(
                    crumb_field[(py[m] + dy) % size, (px[m] + dx) % size], val[m] * 0.85
                )
            else:
                m = rad >= 2
                crumb_field[(py[m] + dy) % size, (px[m] + dx) % size] = np.maximum(
                    crumb_field[(py[m] + dy) % size, (px[m] + dx) % size], val[m] * 0.45
                )

    # Micro-roughness / quartz sparkle variation
    a_rgh = np.clip(0.55 * fine_n + 0.45 * rng.random((size, size), dtype=np.float32), 0.0, 1.0)

    rgba = np.stack([r_fine, g_med, crumb_field, a_rgh], axis=-1)
    u8 = np.clip(np.round(rgba * 255.0), 0, 255).astype(np.uint8)
    Image.fromarray(u8, mode="RGBA").save(out_data)

    # Tangent-space normal map from combined aggregate height (wrap-around Sobel for seamless tiling)
    h_map = r_fine * 0.58 + g_med * 0.42
    gx = (
        np.roll(h_map, -1, axis=1) - np.roll(h_map, 1, axis=1)
        + 0.5 * (np.roll(np.roll(h_map, -1, axis=1), -1, axis=0) - np.roll(np.roll(h_map, 1, axis=1), -1, axis=0))
        + 0.5 * (np.roll(np.roll(h_map, -1, axis=1), 1, axis=0) - np.roll(np.roll(h_map, 1, axis=1), 1, axis=0))
    )
    gy = (
        np.roll(h_map, -1, axis=0) - np.roll(h_map, 1, axis=0)
        + 0.5 * (np.roll(np.roll(h_map, -1, axis=0), -1, axis=1) - np.roll(np.roll(h_map, 1, axis=0), -1, axis=1))
        + 0.5 * (np.roll(np.roll(h_map, -1, axis=0), 1, axis=1) - np.roll(np.roll(h_map, 1, axis=0), 1, axis=1))
    )
    strength = 2.6
    nx = -gx * strength
    ny = -gy * strength
    nz = np.ones_like(nx, dtype=np.float32)
    inv_len = 1.0 / np.sqrt(nx * nx + ny * ny + nz * nz)
    nrm_rgb = np.stack([(nx * inv_len) * 0.5 + 0.5, (ny * inv_len) * 0.5 + 0.5, (nz * inv_len) * 0.5 + 0.5], axis=-1)
    Image.fromarray(np.clip(np.round(nrm_rgb * 255.0), 0, 255).astype(np.uint8), mode="RGB").save(out_nrm)

    seam_x = float(np.mean(np.abs(h_map[:, 0] - h_map[:, -1])))
    seam_y = float(np.mean(np.abs(h_map[0, :] - h_map[-1, :])))
    print(
        f"Wrote {out_data.name} & {out_nrm.name} ({size}x{size}, crumb mean={crumb_field.mean():.3f}, "
        f"seam_diff={seam_x:.4f}/{seam_y:.4f})"
    )


def generate_debris_clod_obj(out_path: Path, radius_cm: float = 1.35) -> None:
    """20-tri organic jittered icosahedron for reactive turf clods, rubber crumb, spray, and dust puffs."""
    rng = random.Random(20261214)
    phi = (1.0 + math.sqrt(5.0)) * 0.5
    raw_verts = [
        (-1, phi, 0), (1, phi, 0), (-1, -phi, 0), (1, -phi, 0),
        (0, -1, phi), (0, 1, phi), (0, -1, -phi), (0, 1, -phi),
        (phi, 0, -1), (phi, 0, 1), (-phi, 0, -1), (-phi, 0, 1),
    ]
    verts = []
    for vx, vy, vz in raw_verts:
        ln = math.sqrt(vx * vx + vy * vy + vz * vz)
        r = radius_cm * rng.uniform(0.76, 1.24)
        verts.append((vx / ln * r, vy / ln * r, vz / ln * r * 0.78))

    faces = [
        (0, 11, 5), (0, 5, 1), (0, 1, 7), (0, 7, 10), (0, 10, 11),
        (1, 5, 9), (5, 11, 4), (11, 10, 2), (10, 7, 6), (7, 1, 8),
        (3, 9, 4), (3, 4, 2), (3, 2, 6), (3, 6, 8), (3, 8, 9),
        (4, 9, 5), (2, 4, 11), (6, 2, 10), (8, 6, 7), (9, 8, 1),
    ]
    lines = ["# FM27 Phase 2B organic debris clod (20 tris, UE cm)", "o SM_TurfDebrisClod"]
    for vx, vy, vz in verts:
        lines.append(f"v {vx:.4f} {vy:.4f} {vz:.4f}")
        ln = max(math.sqrt(vx * vx + vy * vy + vz * vz), 1e-5)
        lines.append(f"vn {vx / ln:.4f} {vy / ln:.4f} {vz / ln:.4f}")
        u = 0.5 + math.atan2(vy, vx) / math.tau
        v = 0.5 + vz / (2.0 * radius_cm)
        lines.append(f"vt {u:.4f} {v:.4f}")
    for a, b, c in faces:
        ia, ib, ic = a + 1, b + 1, c + 1
        lines.append(f"f {ia}/{ia}/{ia} {ib}/{ib}/{ib} {ic}/{ic}/{ic}")
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {out_path.name} ({len(verts)} verts, {len(faces)} tris)")


def main() -> None:
    GEN_DIR.mkdir(parents=True, exist_ok=True)
    generate_hotspot_wear_texture(GEN_DIR / "T_Pitch_HotspotWear.png")
    generate_surface_aggregate_textures(GEN_DIR / "T_Surface_Aggregate.png", GEN_DIR / "T_Surface_AggregateNrm.png")
    generate_debris_clod_obj(GEN_DIR / "SM_TurfDebrisClod.obj")


if __name__ == "__main__":
    main()
