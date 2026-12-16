"""Let the cut shirt fall over the body until it rests (system Python with NumPy and SciPy).

Blender's cloth crept up the body and crumpled. The pose is fixed here, so a small solver made for this is steadier
and takes about a minute: implicit steps with edge springs, bending and friction (projective dynamics, one matrix
factorised once), against a distance grid of the body and the shorts.

  python src/ue5_gate3/solve_kit_drape.py --variant all [--preview out.png]

Reads <variant>_drape_in.npz from prepare_kit_drape.py and writes <variant>_drape.npz to the same folder. Raised-arm and
bent-back poses were tried too and did not hold up (the sleeve slips through the arm), so there is one shape per body.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import time

import numpy as np
from scipy import sparse
from scipy.ndimage import gaussian_filter, map_coordinates
from scipy.sparse.linalg import splu
from scipy.spatial import cKDTree

ROOT = Path(__file__).resolve().parents[2]
DRAPE = ROOT / "recordings" / "ue5" / "fmlook" / "drape"
BLENDER = "C:/Program Files/Blender Foundation/Blender 5.3/blender.exe"
VARIANTS = [f"{sex}_bt{i}" for sex in ("male", "female") for i in range(5)]

DENSITY = 0.14     # kg per square metre, polyester jersey
STRETCH = 40.0     # N per metre
SQUASH = 0.55      # share of the stretch stiffness that also resists squashing; cloth would rather fold
BEND = 2.0e-5      # N m
GAP = 0.0055       # cloth to skin
EASE = 0.0055      # extra below the shoulders: bridges the chest muscles instead of tracing them
RUB = 0.20
WIND = 0.08        # N per square metre, from the front
STEP = 1.0 / 120.0
CELL = 0.005
SMOOTH = 0.007     # m


def smoothstep(t: np.ndarray) -> np.ndarray:
    t = np.clip(t, 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def vertex_normals(co: np.ndarray, tri: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    face = np.cross(co[tri[:, 1]] - co[tri[:, 0]], co[tri[:, 2]] - co[tri[:, 0]])
    n = np.zeros_like(co)
    for k in range(3):
        np.add.at(n, tri[:, k], face)
    size = np.linalg.norm(n, axis=1)
    return n / np.maximum(size, 1e-12)[:, None], size / 6.0


def flat_laplacian(co: np.ndarray, tri: np.ndarray, least: float = -8.0) -> sparse.csr_matrix:
    """Cotangent weights: zero wherever the cloth is flat, however uneven its triangles are (least=0 only averages)."""
    n = len(co)
    rows, cols, vals = [], [], []
    for k in range(3):
        i, j, o = tri[:, k], tri[:, (k + 1) % 3], tri[:, (k + 2) % 3]
        a, b = co[i] - co[o], co[j] - co[o]
        cot = (a * b).sum(1) / np.maximum(np.linalg.norm(np.cross(a, b), axis=1), 1e-12)
        w = 0.5 * np.clip(cot, least, 8.0)
        rows += [i, j, i, j]
        cols += [j, i, i, j]
        vals += [w, w, -w, -w]
    return sparse.csr_matrix((np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))), (n, n))


def distance_grid(shapes: list[tuple[np.ndarray, np.ndarray, float]], lo: np.ndarray, hi: np.ndarray) -> np.ndarray:
    """Signed distance to the nearest of some surfaces, on a grid."""
    dims = np.ceil((hi - lo) / CELL).astype(int) + 1
    axes = [lo[k] + np.arange(dims[k]) * CELL for k in range(3)]
    cells = np.stack(np.meshgrid(*axes, indexing="ij"), axis=-1).reshape(-1, 3)
    best = np.full(len(cells), 1e9)
    for co, nrm, reach in shapes:
        dist, idx = cKDTree(co).query(cells, k=4, workers=-1)
        w = 1.0 / np.maximum(dist, 1e-4) ** 2
        w /= w.sum(1, keepdims=True)
        plane = ((cells[:, None, :] - co[idx]) * nrm[idx]).sum(-1)
        d = (plane * w).sum(1)
        d = np.where(d > 0, np.maximum(d, dist[:, 0] * 0.6), -np.abs(d))  # far from the surface the plane alone lies
        best = np.minimum(best, np.where((d < 0) & (dist[:, 0] > reach), 1e9, d))  # an open tube has no inside
    return best.reshape(dims)


def solve(variant: str, steps: int) -> dict:
    t0 = time.time()
    d = dict(np.load(DRAPE / f"{variant}_drape_in.npz"))
    rest, cut, blend, tri, edges = d["rest"], d["cut"], d["blend"], d["tri_v"], d["edges"]
    n = len(rest)
    skin = np.einsum("vij,vj->vi", blend[:, :, :3], rest) + blend[:, :, 3]
    x = np.einsum("vij,vj->vi", blend[:, :, :3], cut) + blend[:, :, 3]
    length = np.linalg.norm(cut[edges[:, 0]] - cut[edges[:, 1]], axis=1)
    _, area = vertex_normals(cut, tri)
    mass = np.maximum(area, 1e-6) * DENSITY

    neck_z = rest[:, 2].max()
    r = np.hypot(rest[:, 0], rest[:, 1])
    held = np.clip((rest[:, 2] - (neck_z - 0.075)) / 0.03, 0, 1) * np.clip((0.145 - r) / 0.03, 0, 1)
    pin = 60.0 * held ** 2

    rows = np.arange(len(edges))
    diff = sparse.csr_matrix((np.r_[np.ones(len(edges)), -np.ones(len(edges))], (np.r_[rows, rows], np.r_[edges[:, 0], edges[:, 1]])), (len(edges), n))
    lap = flat_laplacian(cut, tri)
    border = np.zeros(n, bool)
    sides = np.sort(np.vstack([tri[:, [0, 1]], tri[:, [1, 2]], tri[:, [2, 0]]]), axis=1)
    uniq, count = np.unique(sides, axis=0, return_counts=True)
    border[np.unique(uniq[count == 1])] = True
    bend = BEND / np.maximum(area, 4e-6)
    bend[border] = 0.0
    # Hem and cuffs are two layers sewn together: stiffer, and they keep their length.
    k_edge = np.full(len(edges), STRETCH)
    seam = border[edges].all(1)
    k_edge[seam] *= 4.0
    inertia = mass / STEP ** 2
    system = (sparse.diags(inertia + pin) + diff.T @ sparse.diags(k_edge) @ diff + lap.T @ sparse.diags(bend) @ lap).tocsc()
    lu = splu(system, permc_spec="MMD_AT_PLUS_A", options=dict(SymmetricMode=True))

    lo, hi = np.minimum(x.min(0), skin.min(0)) - 0.10, np.maximum(x.max(0), skin.max(0)) + 0.10
    # The waistband has linings and pockets that face inward: keep the outside only.
    top = d["shorts"][:, 2] > d["shorts"][:, 2].max() - 0.16
    around = (d["shorts"] - d["shorts"][top].mean(0))[:, :2]
    top &= (around * d["shorts_n"][:, :2]).sum(1) > 0.35 * np.linalg.norm(around, axis=1)
    grid = distance_grid([(d["body"], d["body_n"], 1.0), (d["shorts"][top], d["shorts_n"][top], 0.035)], lo, hi)
    grid = gaussian_filter(grid, 1.6)  # drawcords and pocket edges do not show through a shirt
    grad = np.stack(np.gradient(grid, CELL), axis=0)

    def touch(p: np.ndarray, gap: np.ndarray, before: np.ndarray) -> np.ndarray:
        at = ((p - lo) / CELL).T
        dist = map_coordinates(grid, at, order=1, mode="nearest")
        deep = dist < gap
        if deep.any():
            g = np.stack([map_coordinates(grad[k], at[:, deep], order=1, mode="nearest") for k in range(3)], axis=1)
            g /= np.maximum(np.linalg.norm(g, axis=1, keepdims=True), 1e-9)
            push = np.minimum(gap[deep] - dist[deep], 0.01)[:, None] * g
            slide = p[deep] - before[deep]
            slide -= (slide * g).sum(1, keepdims=True) * g
            size = np.linalg.norm(slide, axis=1, keepdims=True)
            hold = np.minimum(1.0, RUB * np.linalg.norm(push, axis=1, keepdims=True) / np.maximum(size, 1e-9))
            p = p.copy()
            p[deep] += push - slide * hold
        return p

    # The fitted shirt may sit closer than GAP at the collar and shoulders; never push those points off it.
    own = map_coordinates(grid, ((skin - lo) / CELL).T, order=1, mode="nearest")
    gap = np.where(held > 0, np.minimum(GAP, np.maximum(own, 0.0)), GAP + EASE * smoothstep((neck_z - 0.06 - rest[:, 2]) / 0.10))

    rng = np.random.default_rng(sum(ord(c) for c in variant))
    x = x + rng.normal(0, 0.0006, x.shape) * (1 - held)[:, None]
    v = np.zeros_like(x)
    for step in range(steps):
        nrm, now_area = vertex_normals(x, tri)
        front = -nrm[:, 1]  # 1 where the cloth faces the air stream (the player looks along -Y)
        ease = 1.0 if step < steps * 0.8 else 0.4
        force = np.zeros_like(x)
        force[:, 2] = -9.81 * mass
        force[:, 1] += WIND * ease * now_area * (0.5 + 0.5 * np.abs(front))
        before = x
        goal = x + STEP * v + STEP ** 2 * force / mass[:, None]
        p = goal
        for _ in range(5):
            e = diff @ p
            size = np.linalg.norm(e, axis=1)
            want = np.where(size > length, length, length * SQUASH + size * (1 - SQUASH))
            rhs = inertia[:, None] * goal + pin[:, None] * skin + diff.T @ (k_edge[:, None] * e * (want / np.maximum(size, 1e-9))[:, None])
            p = touch(lu.solve(rhs), gap, before)
        if step % 4 == 3:  # layers that touch: keep points of different parts of the cloth 4 mm apart
            pairs = cKDTree(p).query_pairs(0.004, output_type="ndarray")
            if len(pairs):
                far = np.linalg.norm(cut[pairs[:, 0]] - cut[pairs[:, 1]], axis=1) > 0.016
                pairs = pairs[far]
                gapv = p[pairs[:, 0]] - p[pairs[:, 1]]
                size = np.maximum(np.linalg.norm(gapv, axis=1, keepdims=True), 1e-6)
                fix = 0.5 * (0.004 - size) * gapv / size
                move = np.zeros_like(p)
                hits = np.zeros(n)
                np.add.at(move, pairs[:, 0], fix)
                np.add.at(move, pairs[:, 1], -fix)
                np.add.at(hits, pairs.ravel(), 1.0)
                p = p + move / np.maximum(hits, 1.0)[:, None]
        v = (p - before) / STEP * 0.94
        speed = np.linalg.norm(v, axis=1, keepdims=True)
        v *= np.minimum(1.0, 1.5 / np.maximum(speed, 1e-9))
        x = p
        if step % 60 == 0 or step == steps - 1:
            print(f"[drape] {variant} step {step}: hem z {np.percentile(x[:, 2], 1):.3f}, speed p95 {np.percentile(speed, 95) * 100:.1f} cm/s, {time.time() - t0:.0f} s", flush=True)

    rim = edges[seam]
    size = np.maximum(np.bincount(rim.ravel(), minlength=n), 1)[:, None]
    for _ in range(40):  # hem and cuffs: no fraying along the edge
        near = np.zeros_like(x)
        np.add.at(near, rim[:, 0], x[rim[:, 1]])
        np.add.at(near, rim[:, 1], x[rim[:, 0]])
        x = np.where((border & (held < 0.02))[:, None], 0.5 * x + 0.5 * near / size, x)
    # Creases finer than about a centimetre belong in the normal map; as geometry they only look like noise.
    flat = sparse.diags(np.where(border | (held > 0.02), 1e3, 1.0) * area)
    soft = splu((flat - SMOOTH ** 2 * flat_laplacian(cut, tri, 0.0)).tocsc()).solve(flat @ x)
    x = touch(soft, gap, soft)

    offset = np.einsum("vij,vj->vi", np.linalg.inv(blend[:, :, :3]), x - skin)
    # Where arm and trunk share a point, skinning stretches every small crease when the arm goes up: keep those wide,
    # and the cloth near the fitted shape.
    pit_z = rest[(np.abs(d["arm_w"] - 0.5) < 0.2), 2].min()
    shared = np.clip(6.0 * d["arm_w"] * (1.0 - d["arm_w"]), 0, 1) * smoothstep((pit_z + 0.10 - rest[:, 2]) / 0.05)
    wide = splu((sparse.diags(area) - 0.028 ** 2 * flat_laplacian(cut, tri, 0.0)).tocsc())
    shared = np.clip(2.0 * wide.solve(area * shared), 0, 1)[:, None]
    calm = wide.solve(wide.solve(area[:, None] * offset) * area[:, None])
    offset += shared * (calm * (1.0 - 0.45 * shared) - offset)
    offset = tidy_sleeve_underside(offset, d)
    for _ in range(2):  # the join between the two, at the armpit
        offset += shared * (wide.solve(area[:, None] * offset) - offset)
    x = skin + np.einsum("vij,vj->vi", blend[:, :, :3], offset)
    sim_n, _ = vertex_normals(x, tri)
    base_n, _ = vertex_normals(skin, tri)
    out = ((x - skin) * base_n).sum(1) * 100.0
    waist = (np.abs(rest[:, 2] - 1.08) < 0.02) & (d["arm_w"] < 0.2)
    print(f"[drape] {variant}: outward cm p5 {np.percentile(out, 5):.1f} median {np.median(out):.1f} p95 {np.percentile(out, 95):.1f}; "
          f"waist width {np.ptp(skin[waist, 0]) * 100:.0f} -> {np.ptp(x[waist, 0]) * 100:.0f} cm, depth {np.ptp(skin[waist, 1]) * 100:.0f} -> {np.ptp(x[waist, 1]) * 100:.0f} cm")
    return dict(rest=rest, offset=offset, free=(held < 0.02).astype(np.float32), base=skin, base_n=base_n, sim=x, sim_n=sim_n,
                tri_v=tri, tri_uv=d["tri_uv"], edges=edges, blend=blend)


def tidy_sleeve_underside(offset: np.ndarray, d: dict) -> np.ndarray:
    """Give the part of the sleeve that faces the trunk its cut shape back, at half the extra width.

    The trunk side drags it along: the cuff ended up 4.5 cm higher under the arm and curled over."""
    row = np.zeros(len(offset))
    row[d["tri_v"].ravel()] = (1.0 - d["tri_uv"].reshape(-1, 2)[:, 1]) * 1024
    seam = np.minimum(np.abs(row - 415.0), np.abs(row - 711.0))  # template pixels from the seam under the arm
    under = smoothstep((135.0 - seam) / 115.0) * smoothstep((d["arm_w"] - 0.55) / 0.35)
    return offset + under[:, None] * (0.5 * (d["cut"] - d["rest"]) - offset)


def blender(*args: str) -> None:
    cmd = [BLENDER, "-b", "--factory-startup", "--python-exit-code", "1", "--python", str(ROOT / "src" / "ue5_gate3" / "prepare_kit_drape.py"), "--", *args]
    proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    if proc.returncode:
        raise SystemExit(proc.stdout[-3000:] + proc.stderr[-3000:])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--variant", default="male_bt2", help="comma separated, or all")
    ap.add_argument("--steps", type=int, default=480)
    ap.add_argument("--preview", default="")
    args = ap.parse_args()
    variants = VARIANTS if args.variant == "all" else args.variant.split(",")
    blender("--variant", ",".join(variants))
    for variant in variants:
        np.savez_compressed(DRAPE / f"{variant}_drape.npz", **solve(variant, args.steps))
        if args.preview:
            blender("--variant", variant, "--preview", args.preview)


if __name__ == "__main__":
    main()
