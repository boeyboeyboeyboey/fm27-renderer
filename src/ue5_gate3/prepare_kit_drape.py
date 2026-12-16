"""Cut a straight, loose football shirt and pose it for solve_kit_drape.py (Blender half).

The shirt from prepare_stage_b3_player_meshes.py follows the body like paint. Here the same mesh is cut wider (a
straight tube below the chest, wider sleeves) and put in a jogging pose; solve_kit_drape.py lets it fall over the real
body and shorts and turns the result back into the bind pose. The mesh builder then gives the game shirt that shape,
so the outline, the shadows and the folds are real geometry.

  blender.exe -b --factory-startup --python-exit-code 1 --python src/ue5_gate3/prepare_stage_b3_player_meshes.py -- \\
      --variants all --flat-out E:/Projects/fm27-renderer/recordings/ue5/fmlook/drape
  python src/ue5_gate3/solve_kit_drape.py --variant all          (runs this script first)

The shirts are then built by prepare_stage_b3_player_meshes.py. prepare_shirt_folds.py and prepare_kit_seams.py also
read the flat shirts. The whole order is in wiki/stage-b3-player-assets.md, "Pipeline order".
"""

from __future__ import annotations

import argparse
import math
from pathlib import Path
import sys

import bmesh
import bpy
from mathutils import Vector
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from prepare_shirt_folds import POSES, ROOT, evaluated, set_pose, turn  # noqa: E402

sys.stdout.reconfigure(line_buffering=True)
DRAPE = ROOT / "recordings" / "ue5" / "fmlook" / "drape"
# The cut. chest: wider than the body-hugging shirt at chest height; below it the shirt keeps that width down to the hem.
CUT = {"male": dict(chest=1.12, hem=1.04, sleeve=1.46, longer=0.035, cuff=0.025),
       "female": dict(chest=1.08, hem=1.03, sleeve=1.36, longer=0.030, cuff=0.020)}
CHEST_Z = {"male": 1.28, "female": 1.25}
# Arms well off the body: the side panels hang free and the armpit skin does not press into itself.
JOG = dict(POSES["neutral"], arm_l=Vector((0.62, 0.0, -0.78)), arm_r=Vector((-0.62, 0.0, -0.78)), bend=5.0)


def points(obj) -> np.ndarray:
    co = np.empty(len(obj.data.vertices) * 3)
    obj.data.vertices.foreach_get("co", co)
    return co.reshape(-1, 3)


def smoothstep(x):
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3.0 - 2.0 * x)


def weight_matrix(obj, bones: list[str]) -> np.ndarray:
    index = {g.index: bones.index(g.name) for g in obj.vertex_groups if g.name in bones}
    w = np.zeros((len(obj.data.vertices), len(bones)))
    for v in obj.data.vertices:
        for g in v.groups:
            if g.group in index:
                w[v.index, index[g.group]] = g.weight
    return w / np.maximum(w.sum(1, keepdims=True), 1e-9)


def cut_shirt(co: np.ndarray, arm_w: np.ndarray, joints: dict, sex: str) -> np.ndarray:
    """The pattern: the same points on a wider shirt."""
    cut = CUT[sex]
    out = co.copy()
    torso = arm_w < 0.35
    z = co[:, 2]
    hem_z, neck_z = z.min(), z.max()
    levels = np.linspace(hem_z, CHEST_Z[sex], 24)
    size = []
    for level in levels:
        band = torso & (np.abs(z - level) < 0.014)
        size.append((np.percentile(np.abs(co[band, 0]), 99), *np.percentile(co[band, 1], [1, 99])))
    size = np.array(size)
    half_w, mid_y, half_d = size[:, 0], (size[:, 1] + size[:, 2]) / 2, (size[:, 2] - size[:, 1]) / 2
    chest_w, chest_d = half_w[-1] * cut["chest"], half_d[-1] * cut["chest"]
    t = (levels - levels[0]) / (levels[-1] - levels[0])
    want_w = np.maximum(chest_w * (cut["hem"] + (1.0 - cut["hem"]) * t), half_w * 1.03)
    want_d = np.maximum(chest_d * (cut["hem"] + (1.0 - cut["hem"]) * t), half_d * 1.03)
    zc = np.clip(z, levels[0], levels[-1])
    fade = 1.0 - smoothstep((z - CHEST_Z[sex]) / 0.14)  # back to the fitted shoulders
    kx = 1.0 + (np.interp(zc, levels, want_w / half_w) - 1.0) * fade
    ky = 1.0 + (np.interp(zc, levels, want_d / half_d) - 1.0) * fade
    cy = np.interp(zc, levels, mid_y)
    low = z - cut["longer"] * np.clip((levels[-1] - z) / (levels[-1] - levels[0]), 0, 1)
    body = np.stack([co[:, 0] * kx, cy + (co[:, 1] - cy) * ky, low], axis=1)
    sleeve = co.copy()
    for side, sign in (("l", 1.0), ("r", -1.0)):
        sh, el = joints[f"upperarm_{side}"], joints[f"lowerarm_{side}"]
        d = (el - sh) / np.linalg.norm(el - sh)
        rel = co - sh
        along = rel @ d
        axis = sh + along[:, None] * d
        k = 1.0 + (cut["sleeve"] - 1.0) * smoothstep((along + 0.01) / 0.09)
        m = co[:, 0] * sign > 0
        reach = np.clip(along / along[m & (arm_w > 0.9)].max(), 0, 1)
        wide = axis + (co - axis) * k[:, None] + (cut["cuff"] * reach)[:, None] * d
        sleeve[m] = wide[m]
    a = smoothstep((arm_w - 0.15) / 0.7)[:, None]
    out = body * (1.0 - a) + sleeve * a
    yoke = smoothstep((z - (neck_z - 0.10)) / 0.06) * smoothstep((0.17 - np.abs(co[:, 0])) / 0.05)
    return out * (1.0 - yoke[:, None]) + co * yoke[:, None]


def bend_legs(arm, left: float, right: float, frame: int) -> None:
    side = Vector((1.0, 0.0, 0.0))
    from mathutils import Matrix
    for s, deg in (("l", left), ("r", right)):
        turn(arm, f"thigh_{s}", Matrix.Rotation(math.radians(-deg), 4, side))
        turn(arm, f"calf_{s}", Matrix.Rotation(math.radians(max(8.0, deg * 0.9)), 4, side))
        for name in (f"thigh_{s}", f"calf_{s}"):
            arm.pose.bones[name].keyframe_insert("rotation_quaternion", frame=frame)
            arm.pose.bones[name].keyframe_insert("location", frame=frame)


def prepare(variant: str) -> None:
    """Write everything solve_kit_drape.py needs: the cut shirt in the pose, what it can touch, and the mesh layout."""
    sex = variant.split("_")[0]
    bpy.ops.wm.open_mainfile(filepath=str(DRAPE / f"flat_{variant}.blend"))
    arm = next(o for o in bpy.data.objects if o.type == "ARMATURE")
    body, shirt, shorts = (bpy.data.objects[n] for n in ("Body", "Flat_jersey", "Flat_shorts"))
    joints = {b.name: np.array(b.head_local) for b in arm.data.bones}
    names = [b.name for b in arm.data.bones]
    rest = points(shirt)
    weights = weight_matrix(shirt, names)
    arm_w = weights[:, [i for i, n in enumerate(names) if n.startswith(("upperarm", "lowerarm"))]].sum(1)
    cut = cut_shirt(rest, arm_w, joints, sex)

    set_pose(arm, JOG, 0, 1)
    bend_legs(arm, 24.0, -10.0, 1)
    bpy.context.scene.frame_set(1)
    mats = np.array([np.array(arm.pose.bones[n].matrix @ arm.data.bones[n].matrix_local.inverted()) for n in names])
    blend = np.einsum("vb,bij->vij", weights, mats)[:, :3, :]

    body_w = weight_matrix(body, names)
    far = body_w[:, [i for i, n in enumerate(names) if n.startswith(("hand", "thumb", "index", "middle", "ring", "pinky", "head", "calf", "foot", "ball"))]].sum(1) > 0.3
    body_co, body_n = evaluated(body)
    shorts_co, shorts_n = evaluated(shorts)
    me = shirt.data
    me.calc_loop_triangles()
    tri_v = np.array([t.vertices[:] for t in me.loop_triangles])
    tri_l = np.array([t.loops[:] for t in me.loop_triangles])
    uv = np.empty(len(me.loops) * 2)
    me.uv_layers[0].data.foreach_get("uv", uv)
    np.savez(DRAPE / f"{variant}_drape_in.npz", rest=rest, cut=cut, blend=blend, tri_v=tri_v, tri_uv=uv.reshape(-1, 2)[tri_l],
             edges=np.array([e.vertices[:] for e in me.edges]), body=body_co[~far], body_n=body_n[~far],
             shorts=shorts_co, shorts_n=shorts_n, arm_w=arm_w)
    print(f"[drape] prepared {variant}")


def preview(d: dict, path: Path) -> None:
    """Clay picture: simulated pose and bind pose, front and back."""
    scene = bpy.context.scene
    bpy.data.objects["Flat_jersey"].hide_render = True
    faces = [tuple(int(i) for i in t) for t in d["tri_v"]]
    from mathutils import Matrix
    x = 0.0
    for label, co, pose_body in (("posed", d["sim"], True), ("bind", d["rest"] + d["offset"], False)):
        for turned in (False, True):
            me = bpy.data.meshes.new(label)
            me.from_pydata([tuple(p) for p in co], [], faces)
            parts = [bpy.data.objects.new(label, me)]
            for name in ("Body", "Flat_shorts"):
                src = bpy.data.objects[name]
                src_me = bpy.data.meshes.new_from_object(src.evaluated_get(bpy.context.evaluated_depsgraph_get())) if pose_body else src.data.copy()
                parts.append(bpy.data.objects.new(name + label, src_me))
            for o in parts:
                for p in o.data.polygons:
                    p.use_smooth = True
                o.matrix_world = Matrix.Translation((x, 0, 0)) @ Matrix.Rotation(math.pi if turned else 0.0, 4, "Z")
                scene.collection.objects.link(o)
            x += 1.05
    for name in ("Body", "Flat_shorts"):
        bpy.data.objects[name].hide_render = True
    scene.render.engine = "BLENDER_WORKBENCH"
    sh = scene.display.shading
    sh.light, sh.color_type, sh.single_color = "STUDIO", "SINGLE", (0.8, 0.8, 0.8)
    sh.show_shadows = True
    scene.render.resolution_x, scene.render.resolution_y = 2000, 560
    cam = bpy.data.cameras.new("c")
    cam.type, cam.ortho_scale = "ORTHO", 4.2
    co = bpy.data.objects.new("c", cam)
    scene.collection.objects.link(co)
    co.location, co.rotation_euler = (1.575, -6.0, 1.12), (math.pi / 2, 0.0, 0.0)
    scene.camera = co
    scene.render.filepath = str(path)
    bpy.ops.render.render(write_still=True)


def save_layout(variant: str) -> None:
    """Triangles and kit layout of the fitted shirt and shorts, for prepare_kit_seams.py."""
    bpy.ops.wm.open_mainfile(filepath=str(DRAPE / f"flat_{variant}.blend"))
    out = {}
    for part in ("jersey", "shorts"):
        me = bpy.data.objects[f"Flat_{part}"].data
        me.calc_loop_triangles()
        uv = np.empty(len(me.loops) * 2)
        me.uv_layers[0].data.foreach_get("uv", uv)
        collar = np.zeros(len(me.polygons), dtype=np.int32)
        if "kit_collar" in me.attributes:
            me.attributes["kit_collar"].data.foreach_get("value", collar)
        out[f"{part}_tri_v"] = np.array([t.vertices[:] for t in me.loop_triangles])
        out[f"{part}_tri_uv"] = uv.reshape(-1, 2)[np.array([t.loops[:] for t in me.loop_triangles])]
        out[f"{part}_collar"] = collar[np.array([t.polygon_index for t in me.loop_triangles])]
    np.savez(DRAPE / f"{variant}_layout.npz", **out)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--variant", default="male_bt2", help="comma separated")
    ap.add_argument("--preview", default="", help="clay picture of a solved drape instead of preparing")
    ap.add_argument("--layout", action="store_true", help="only write <variant>_layout.npz")
    args = ap.parse_args(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else [])
    for variant in args.variant.split(","):
        if args.layout:
            save_layout(variant)
            continue
        prepare(variant)
        if args.preview:
            preview(dict(np.load(DRAPE / f"{variant}_drape.npz")), Path(args.preview))


if __name__ == "__main__":
    main()
