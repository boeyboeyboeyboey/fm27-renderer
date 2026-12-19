"""Bake muscles, tendons, kneecaps and knuckles of two lean MetaHuman bodies into maps for build_skin_material.

The player bodies lose this shape twice: they are ordinary builds, and their mesh is cut to 48% of the triangles.
All MetaHuman bodies share one mesh layout, so the surface detail (everything finer than about 4 cm) of the
muscular body can be written in the same UVs as slopes.

  "C:/Program Files/Blender Foundation/Blender 5.3/blender.exe" -b --factory-startup --python-exit-code 1 \\
      --python src/ue5_gate3/prepare_limb_shape.py

Input: downloads/stage_b_assets/mh_body_{male,female}_{bt2,muscle}_raw.fbx from export_metahuman_bodies.py and the
nail mask T_region_body_C.1002 from export_metahuman_skin.py.
Output in assets/generated/:
  T_LimbShape_S.png  RG slopes male, BA slopes female, stored as 0.5 + slope / 2
  T_LimbShape_M.png  R hollows male, G hollows female (0 = none), B fingernails, A raised parts of both (tendons, bones)
"""

from pathlib import Path
import sys

import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from prepare_shirt_folds import ROOT, SIZE, save_png, smooth, to_texture  # noqa: E402

SRC = ROOT / "downloads" / "stage_b_assets"
OUT = ROOT / "assets" / "generated"
GAIN = 1.45  # running muscles are tensed; the bodies are exported relaxed


def load(path: Path) -> dict:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.fbx(filepath=str(path))
    obj = max((o for o in bpy.data.objects if o.type == "MESH"), key=lambda o: len(o.data.vertices))
    me = obj.data
    me.transform(obj.matrix_world)
    co = np.empty(len(me.vertices) * 3)
    me.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3)
    if np.ptp(co[:, 2]) > 10.0:
        co *= 0.01
    # Points are doubled along the UV seams: weld them, or the smoothing would stop there.
    _, first, weld = np.unique(np.round(co, 5), axis=0, return_index=True, return_inverse=True)
    weld = weld.ravel()
    me.calc_loop_triangles()
    tri_v = np.array([t.vertices[:] for t in me.loop_triangles])
    tri_l = np.array([t.loops[:] for t in me.loop_triangles])
    uv = np.empty(len(me.loops) * 2)
    me.uv_layers[0].data.foreach_get("uv", uv)
    co, tri_v = co[first], weld[tri_v]
    tri_uv = uv.reshape(-1, 2)[tri_l]
    tri_uv -= np.floor(tri_uv.mean(1, keepdims=True))  # the body sits in UV tile 1002
    face = np.cross(co[tri_v[:, 1]] - co[tri_v[:, 0]], co[tri_v[:, 2]] - co[tri_v[:, 0]])
    nrm = np.zeros_like(co)
    for k in range(3):
        np.add.at(nrm, tri_v[:, k], face)
    nrm /= np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-12)
    edges = np.unique(np.sort(np.vstack([tri_v[:, [0, 1]], tri_v[:, [1, 2]], tri_v[:, [2, 0]]]), axis=1), axis=0)
    return dict(co=co, nrm=nrm, tri_v=tri_v, tri_uv=tri_uv, edges=edges)


def detail(d: dict, label: str) -> tuple[np.ndarray, np.ndarray]:
    """Slopes and height (cm) of everything finer than about 4 cm."""
    rounds = 36
    tilt = d["nrm"] - smooth(d["nrm"], d["edges"], rounds)
    height = ((d["co"] - smooth(d["co"], d["edges"], rounds)) * d["nrm"]).sum(1, keepdims=True) * 100.0
    height = (height - smooth(height, d["edges"], 2 * rounds))[:, 0]  # a round limb is not a raised part
    length = np.linalg.norm(d["co"][d["edges"][:, 0]] - d["co"][d["edges"][:, 1]], axis=1) * 100.0
    print(f"[LIMB] {label}: {len(d['co'])} points, edge {np.median(length):.2f} cm, height p5 {np.percentile(height, 5):.2f} "
          f"p95 {np.percentile(height, 95):.2f} cm")
    return to_texture(d["tri_v"], d["tri_uv"], d["co"], d["nrm"], tilt, height)


def calm_knees(a: np.ndarray) -> np.ndarray:
    """Half strength around the kneecaps: the hollows beside them look like bruises."""
    yy, xx = np.mgrid[0:SIZE, 0:SIZE] / SIZE
    xx = np.minimum(xx, 1.0 - xx)
    keep = 1.0 - 0.55 * np.exp(-((xx - 0.115) ** 2 + (yy - 0.655) ** 2) / (2 * 0.08 ** 2))
    return a * keep.reshape(SIZE, SIZE, *[1] * (a.ndim - 2))


def main() -> None:
    slopes, hollows, raised = [], [], []
    for sex in ("male", "female"):
        s_own, h_own = detail(load(SRC / f"mh_body_{sex}_bt2_raw.fbx"), f"{sex} player")
        s_lean, h_lean = detail(load(SRC / f"mh_body_{sex}_muscle_raw.fbx"), f"{sex} muscle")
        slopes.append(calm_knees(np.clip(GAIN * s_lean - 0.6 * s_own, -1.0, 1.0)))  # the game mesh still has part of its own shape
        hollows.append(calm_knees(np.clip(-h_lean / 0.9, 0.0, 1.0)))
        raised.append(np.clip(h_lean / 0.9, 0.0, 1.0))
        print(f"[LIMB] {sex}: slope p95 {np.percentile(np.abs(slopes[-1]), 95):.3f}")
    nails = bpy.data.images.load(str(SRC / "mh_skin" / "T_region_body_C.1002.png"))
    nails.colorspace_settings.name = "Non-Color"
    px = np.empty(nails.size[0] * nails.size[1] * nails.channels, dtype=np.float32)
    nails.pixels.foreach_get(px)
    step = nails.size[0] // SIZE
    nail = px.reshape(nails.size[1], nails.size[0], nails.channels)[::-1, :, 1]
    nail = nail.reshape(SIZE, step, SIZE, step).mean((1, 3))
    save_png(OUT / "T_LimbShape_S.png", np.dstack([0.5 + s / 2.0 for s in slopes]))
    save_png(OUT / "T_LimbShape_M.png", np.dstack([hollows[0], hollows[1], nail, 0.5 * (raised[0] + raised[1])]))
    print("[LIMB] saved")


if __name__ == "__main__":
    main()
