"""Build neck_shape_mh.json: the MetaHuman body's own neck surface radius per height and angle, for the RealFaces heads.

The RealFaces neck takes this shape (offset to meet the PES under-chin), so its throat curves like the body's neck
instead of being a straight vertical tube. This casts horizontal rays from the neck axis against the Head and Neck
slots of SKM_FM27_Player_Male_BT2 in its bind pose and keeps the outermost hit. Two steps, run once by hand:

  1. blender.exe -b --factory-startup --python-exit-code 1 --python extract_neck_shape.py -- <body.fbx> <dump.npz>
     (Blender exits 0 even when Python raises: grep its output for "Traceback")
  2. python extract_neck_shape.py <dump.npz> [<out.json>]   (default: neck_shape_mh.json next to this file)

UE component space: X = Blender X, Y = -Blender Y, Z = Blender Z, in cm. Angle 0 = front +Y, 90 = +X.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

AXIS = (0.0, 0.8)
SKIN_SLOTS = ("Head", "Neck")
Z0_CM = 141.0
Z1_CM = 160.0
Z_STEP_CM = 0.25
ANGLE_STEP_DEG = 5.0
MAX_R_CM = 14.0
# A front ray has left the neck and is on the under-chin when the outermost radius rises faster than this per cm of
# height (the throat slopes forward by ~18 degrees = 0.33; the chin underside by 60+ degrees).
JAW_SLOPE = 2.0
JAW_MIN_Z_CM = 152.0              # the throat is never judged to end below this height
SMOOTH_SIGMA_CELLS = 1.0          # light Gaussian blur of the table, in 0.25 cm rows and 5 degree columns


def dump_from_blender(fbx: str, out_npz: str) -> None:
    import bpy  # noqa: PLC0415

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.fbx(filepath=fbx)
    arm = next(o for o in bpy.context.scene.objects if o.type == "ARMATURE")
    mesh = next(o for o in bpy.context.scene.objects if o.type == "MESH")
    for pb in arm.pose.bones:
        pb.matrix_basis.identity()
    bpy.context.view_layer.update()
    me = mesh.data
    me.calc_loop_triangles()
    mw = np.array(mesh.matrix_world)
    co = np.array([v.co[:] for v in me.vertices], dtype=np.float64)
    co = (np.c_[co, np.ones(len(co))] @ mw.T)[:, :3] * 100.0
    ue = np.c_[co[:, 0], -co[:, 1], co[:, 2]]
    tris = np.array([t.vertices[:] for t in me.loop_triangles])
    mat = np.array([t.material_index for t in me.loop_triangles])
    names = np.array([s.material.name if s.material else "" for s in mesh.material_slots])
    keep = ue[tris][:, :, 2].max(axis=1) > 128.0
    np.savez(out_npz, pos=ue, tris=tris[keep], slot=names[mat[keep]])
    print(f"[neckshape] dumped {int(keep.sum())} triangles from {Path(fbx).name}", flush=True)


def ray_radius(p: np.ndarray, tris: np.ndarray, z: np.ndarray, d: np.ndarray) -> np.ndarray:
    """Outermost hit distance of horizontal rays from the neck axis at heights z along unit directions d (n, 2);
    NaN where a ray misses. Moller-Trumbore, rays x triangles."""
    tz = p[tris, 2]
    tris = tris[(tz.max(axis=1) >= z.min()) & (tz.min(axis=1) <= z.max())]
    a = p[tris[:, 0]]
    e1 = p[tris[:, 1]] - a
    e2 = p[tris[:, 2]] - a
    out = np.full(z.shape, np.nan)
    for start in range(0, z.size, 64):
        sl = slice(start, start + 64)
        dd = np.c_[d[sl], np.zeros(d[sl].shape[0])]
        o = np.stack([np.full(dd.shape[0], AXIS[0]), np.full(dd.shape[0], AXIS[1]), z[sl]], axis=1)
        pvec = np.cross(dd[:, None, :], e2[None, :, :])
        det = np.einsum("mk,nmk->nm", e1, pvec)
        safe = np.abs(det) > 1e-9
        inv = np.where(safe, 1.0 / np.where(safe, det, 1.0), 0.0)
        tvec = o[:, None, :] - a[None, :, :]
        u = np.einsum("nmk,nmk->nm", tvec, pvec) * inv
        qvec = np.cross(tvec, e1[None, :, :])
        v = np.einsum("nk,nmk->nm", dd, qvec) * inv
        t = np.einsum("mk,nmk->nm", e2, qvec) * inv
        hit = safe & (u >= 0.0) & (v >= 0.0) & (u + v <= 1.0) & (t > 0.0) & (t < MAX_R_CM)
        out[sl] = np.where(hit, t, -np.inf).max(axis=1)
    out[~np.isfinite(out)] = np.nan
    return out


def _blur(grid: np.ndarray) -> np.ndarray:
    half = int(np.ceil(3.0 * SMOOTH_SIGMA_CELLS))
    k = np.exp(-0.5 * (np.arange(-half, half + 1) / SMOOTH_SIGMA_CELLS) ** 2)
    k /= k.sum()
    for axis, mode in ((0, "edge"), (1, "wrap")):
        pad = [(half, half) if a == axis else (0, 0) for a in range(2)]
        grid = np.apply_along_axis(lambda v: np.convolve(v, k, mode="valid"), axis, np.pad(grid, pad, mode=mode))
    return grid


def build_table(npz: str, out_json: Path) -> None:
    d = np.load(npz)
    pos, tris, slot = d["pos"], d["tris"], d["slot"]
    tris = tris[np.isin(slot, SKIN_SLOTS)]
    zs = np.arange(Z0_CM, Z1_CM + 1e-6, Z_STEP_CM)
    angs = np.arange(0.0, 360.0, ANGLE_STEP_DEG)
    raw = np.full((zs.size, angs.size), np.nan)
    for j, a in enumerate(angs):
        dd = np.tile([np.sin(np.radians(a)), np.cos(np.radians(a))], (zs.size, 1))
        raw[:, j] = ray_radius(pos, tris, zs, dd)
    # The Neck slot ends above the shoulders (z 144 at the front, ~151 at the sides): below it the rays hit nothing.
    # Hold the lowest hit down to Z0_CM; the converter takes the smaller of this and its jersey-aware target there.
    for j in range(angs.size):
        have = np.nonzero(np.isfinite(raw[:, j]))[0]
        if have.size == 0 or np.isnan(raw[have[0]:, j]).any():
            raise RuntimeError(f"neck rays missed the body at {angs[j]:.0f} degrees: check the axis and the slots")
        raw[: have[0], j] = raw[have[0], j]
    # Valid top per angle: the highest height before the outermost radius starts to climb steeply (the rays have
    # reached the under-chin or the jaw). Rows above it are not neck.
    top = np.full(angs.size, Z1_CM)
    for j in range(angs.size):
        r = raw[:, j]
        for i in range(1, zs.size):
            if zs[i] < JAW_MIN_Z_CM:
                continue
            if not np.isfinite(r[i]) or (np.isfinite(r[i - 1]) and (r[i] - r[i - 1]) / Z_STEP_CM > JAW_SLOPE):
                top[j] = zs[i - 1]
                break
    # Rows above the valid top are not neck: hold the last valid radius there so the blur cannot mix chin into the throat.
    held = raw.copy()
    for j in range(angs.size):
        k = int(np.searchsorted(zs, top[j] + 1e-6, side="right")) - 1
        held[k + 1:, j] = raw[k, j]
    smooth = _blur(held)
    # Head registration landmarks of the same skin (front-midline under-chin height and throat depth, see
    # rfh_to_glb.registration_landmarks): every RealFaces head is translated to land on these.
    sys.path.insert(0, str(Path(__file__).parent))
    from rfh_to_glb import registration_landmarks  # noqa: PLC0415

    lm = registration_landmarks(pos, tris)
    if lm is None:
        raise RuntimeError("no under-chin crossing on the MetaHuman midline profile")
    out = {
        "source": "SKM_FM27_Player_Male_BT2.fbx bind pose, slots " + ", ".join(SKIN_SLOTS),
        "generator": "src/fm27_to_ue5/extract_neck_shape.py",
        "axis_ue_cm": list(AXIS),
        "z0_cm": Z0_CM,
        "z_step_cm": Z_STEP_CM,
        "angle_step_deg": ANGLE_STEP_DEG,
        "registration": {"z_u_cm": round(lm[0], 3), "y_j_cm": round(lm[1], 3)},
        "valid_top_z_cm": np.round(top, 2).tolist(),
        "radius_cm": np.round(smooth, 3).tolist(),
    }
    out_json.write_text(json.dumps(out, separators=(",", ":")) + "\n", encoding="utf-8")
    print(f"[neckshape] wrote {out_json} ({zs.size} rows x {angs.size} angles); valid top front {top[0]:.1f}, sides {top[9]:.1f}/{top[27]:.1f}")


if __name__ == "__main__":
    if "--" in sys.argv:
        args = sys.argv[sys.argv.index("--") + 1:]
        dump_from_blender(args[0], args[1])
    else:
        build_table(sys.argv[1], Path(sys.argv[2]) if len(sys.argv) > 2 else Path(__file__).with_name("neck_shape_mh.json"))
