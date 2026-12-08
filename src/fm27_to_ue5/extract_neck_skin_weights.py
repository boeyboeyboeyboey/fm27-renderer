"""Build neck_skin_weights.json: the MetaHuman body's own neck and collar skin weights, for the RealFaces heads.

The RealFaces neck must bend like the body's neck and jersey collar around it, or it swings out of the collar when
the head nods or turns. This samples the artist-made skin weights of SKM_FM27_Player_Male_BT2 (slots Neck,
KitCloth and Head, within 12.5 cm of the neck axis) onto a cylinder grid around the neck axis, which
rfh_to_glb.compute_skin then looks up per vertex. Two steps, run once by hand:

  1. blender.exe -b --factory-startup --python-exit-code 1 --python extract_neck_skin_weights.py -- <body.fbx> <dump.npz>
  2. python extract_neck_skin_weights.py <dump.npz> [<out.json>]   (default: neck_skin_weights.json next to this file)

UE component space: X = Blender X, Y = -Blender Y, Z = Blender Z, in cm.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

BONES = ("spine_04", "spine_05", "neck_01", "neck_02", "head", "clavicle_l", "clavicle_r")
FOLD = {"upperarm_l": "clavicle_l", "upperarm_r": "clavicle_r"}  # small shoulder weights go to the clavicle
SOURCE_SLOTS = ("Neck", "KitCloth", "Head")
AXIS = (0.0, 0.8)
Z0_CM = 141.5  # row k is centred on Z0_CM + k
N_ROWS = 27  # 141.5 .. 167.5
N_SECTORS = 12  # sector k centred on k * 30 degrees (0 = front +Y, 90 = +X)
MAX_R_CM = 12.5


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
    mw = np.array(mesh.matrix_world)
    co = np.array([v.co[:] for v in me.vertices], dtype=np.float64)
    co = (np.c_[co, np.ones(len(co))] @ mw.T)[:, :3] * 100.0
    ue = np.c_[co[:, 0], -co[:, 1], co[:, 2]]
    slot_names = [s.material.name if s.material else "" for s in mesh.material_slots]
    vslot = np.full(len(ue), -1)
    for poly in me.polygons:
        for vi in poly.vertices:
            vslot[vi] = poly.material_index
    gnames = [g.name for g in mesh.vertex_groups]
    sel = np.nonzero((ue[:, 2] > 138.0) & (ue[:, 2] < 171.0) & (np.hypot(ue[:, 0] - AXIS[0], ue[:, 1] - AXIS[1]) < 16.0))[0]
    weights = np.zeros((len(sel), len(BONES)), dtype=np.float64)
    for k, vi in enumerate(sel):
        for g in me.vertices[vi].groups:
            name = FOLD.get(gnames[g.group], gnames[g.group])
            if name in BONES:
                weights[k, BONES.index(name)] += g.weight
    np.savez(out_npz, pos=ue[sel], slot=np.array([slot_names[s] if s >= 0 else "" for s in vslot[sel]]), weights=weights)
    print(f"[neckw] dumped {len(sel)} vertices from {Path(fbx).name}", flush=True)


def build_table(npz: str, out_json: Path) -> None:
    sys.path.insert(0, str(Path(__file__).parent))
    import rfh_to_glb as R  # noqa: PLC0415

    d = np.load(npz)
    pos, slot, w = d["pos"], d["slot"], d["weights"]
    keep = np.isin(slot, SOURCE_SLOTS) & (w.sum(axis=1) > 0.5)
    pos, w = pos[keep], w[keep] / w[keep].sum(axis=1, keepdims=True)
    dx, dy = pos[:, 0] - AXIS[0], pos[:, 1] - AXIS[1]
    th_b = np.degrees(np.arctan2(dx, dy)) % 360.0
    r_b = np.hypot(dx, dy)
    near = r_b < MAX_R_CM
    pos, w, th_b, r_b = pos[near], w[near], th_b[near], r_b[near]
    table = np.zeros((N_ROWS, N_SECTORS, len(BONES)))
    for i in range(N_ROWS):
        z = Z0_CM + i
        for k in range(N_SECTORS):
            a = k * 360.0 / N_SECTORS
            # Distance on the face neck's own cylinder (its conform radius), plus half the radial offset.
            r_face = float(R.sample_neck_target_r(np.array([a]), np.array([min(z, 159.5)]))[0])
            dth = np.radians((th_b - a + 180.0) % 360.0 - 180.0)
            d2 = (r_face * dth) ** 2 + (pos[:, 2] - z) ** 2 + 0.25 * (r_b - r_face) ** 2
            for sigma in (1.0, 1.5, 2.5, 4.0):  # widen until enough body vertices contribute
                kw = np.exp(-d2 / (2.0 * sigma * sigma))
                kw[d2 > (3.0 * sigma) ** 2] = 0.0
                if kw.sum() > 3.0:
                    break
            table[i, k] = (kw[:, None] * w).sum(axis=0) / kw.sum()
    # Average with the left/right mirror (sector k <-> -k, clavicles swapped): the source differs by < 0.03.
    mirror = table[:, [(-k) % N_SECTORS for k in range(N_SECTORS)]][:, :, [0, 1, 2, 3, 4, 6, 5]]
    table = 0.5 * (table + mirror)
    table /= table.sum(axis=2, keepdims=True)
    out = {
        "source": "SKM_FM27_Player_Male_BT2.fbx skin weights, slots " + ", ".join(SOURCE_SLOTS),
        "generator": "src/fm27_to_ue5/extract_neck_skin_weights.py",
        "axis_ue_cm": list(AXIS),
        "z0_cm": Z0_CM,
        "row_step_cm": 1.0,
        "sector_deg": 360.0 / N_SECTORS,
        "bones": list(BONES),
        "weights": np.round(table, 4).tolist(),
    }
    out_json.write_text(json.dumps(out, separators=(",", ":")) + "\n", encoding="utf-8")
    print(f"[neckw] wrote {out_json} ({N_ROWS} rows x {N_SECTORS} sectors x {len(BONES)} bones)")


if __name__ == "__main__":
    if "--" in sys.argv:
        args = sys.argv[sys.argv.index("--") + 1:]
        dump_from_blender(args[0], args[1])
    else:
        build_table(sys.argv[1], Path(sys.argv[2]) if len(sys.argv) > 2 else Path(__file__).with_name("neck_skin_weights.json"))
