"""Simulate a loose football shirt on our own body in three playing poses and bake only the creases into the kit layout.

The big folds are in the shirt mesh itself (solve_kit_drape.py). M_Gate3_KitCloth adds these finer creases to the
lighting (slopes and cavities) and mixes the poses per player from the arm and back angles (custom primitive data 10-12).
The shorts part of the pictures holds the folds the artist modelled into the shorts, made deeper.

  "C:/Program Files/Blender Foundation/Blender 5.3/blender.exe" -b --factory-startup --python-exit-code 1 \\
      --python src/ue5_gate3/prepare_shirt_folds.py -- [--poses neutral,arm,bend] [--preview <folder>]

Output: assets/generated/T_ShirtFolds_A.png (RG slopes neutral, BA slopes left arm up) and T_ShirtFolds_B.png
(RG slopes bent forward, B cavity neutral, A cavity left arm up). Slopes are stored as 0.5 + slope / 3. The right arm
uses the left arm picture mirrored: the kit template is symmetric about u = 0.5.
"""

from __future__ import annotations

import argparse
import math
from pathlib import Path
import sys

import bmesh
import bpy
from mathutils import Matrix, Vector
import numpy as np

sys.stdout.reconfigure(line_buffering=True)

ROOT = Path(__file__).resolve().parents[2]
FLAT = ROOT / "recordings" / "ue5" / "fmlook" / "drape" / "flat_male_bt2.blend"
CACHE = ROOT / "recordings" / "ue5" / "fmlook" / "folds"
OUT_A = ROOT / "assets" / "generated" / "T_ShirtFolds_A.png"
OUT_B = ROOT / "assets" / "generated" / "T_ShirtFolds_B.png"
SIZE = 1024
SLOPE_RANGE = 3.0
SHORTS_DEPTH = 0.8  # added on top of the mesh, which already has the folds once; at 1.5 white shorts looked stained
LOOSE = 0.11  # the shirt is cut 11% wider than the body shell, about 110 cm around a 100 cm chest
FRONT = Vector((0.0, -1.0, 0.0))  # the body looks along -Y in Blender


def world(x: float, front: float, up: float) -> Vector:
    return Vector((x, 0.0, up)) + FRONT * front


# Upper arm and forearm directions (x = the player's left, front, up) and back angles in degrees.
POSES = {
    "neutral": dict(arm_l=world(0.30, 0.02, -0.95), fore_l=world(0.12, 0.75, -0.65), arm_r=world(-0.30, 0.02, -0.95),
                    fore_r=world(-0.12, 0.75, -0.65), clav_l=0.0, bend=6.0, twist=0.0),
    "arm": dict(arm_l=world(0.62, 0.62, 0.30), fore_l=world(0.20, 0.80, 0.50), arm_r=world(-0.45, -0.50, -0.75),
                fore_r=world(-0.20, 0.50, -0.80), clav_l=14.0, bend=10.0, twist=16.0),
    "bend": dict(arm_l=world(0.70, 0.35, -0.60), fore_l=world(0.15, 0.80, -0.50), arm_r=world(-0.70, 0.35, -0.60),
                 fore_r=world(-0.15, 0.80, -0.50), clav_l=0.0, bend=44.0, twist=0.0),
}


def load_shirt() -> tuple[bpy.types.Object, bpy.types.Object]:
    """The fitted single-layer shirt with skin weights and its armature, in metres (builder with --flat-out)."""
    bpy.ops.wm.open_mainfile(filepath=str(FLAT))
    arm = next(o for o in bpy.data.objects if o.type == "ARMATURE")
    shirt = bpy.data.objects["Flat_jersey"]
    for name in ("Body", "Flat_shorts"):
        bpy.data.objects.remove(bpy.data.objects[name], do_unlink=True)
    shirt.name = "Shirt"
    bm = bmesh.new()
    bm.from_mesh(shirt.data)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=0.0025)  # edges far below a millimetre slow the solver down
    bm.to_mesh(shirt.data)
    bm.free()
    for p in shirt.data.polygons:
        p.use_smooth = True
    return arm, shirt


def turn(arm, name: str, rot: Matrix) -> None:
    pb = arm.pose.bones[name]
    head = pb.head.copy()
    pb.matrix = Matrix.Translation(head) @ rot @ Matrix.Translation(-head) @ pb.matrix
    bpy.context.view_layer.update()


def aim(arm, name: str, child: str, direction: Vector) -> None:
    cur = (arm.pose.bones[child].head - arm.pose.bones[name].head).normalized()
    turn(arm, name, cur.rotation_difference(direction.normalized()).to_matrix().to_4x4())


def set_pose(arm, pose: dict, frame_rest: int, frame_pose: int) -> None:
    bones = arm.pose.bones
    for pb in bones:
        pb.rotation_mode = "QUATERNION"
        pb.keyframe_insert("rotation_quaternion", frame=frame_rest)
        pb.keyframe_insert("location", frame=frame_rest)
    side = Vector((1.0, 0.0, 0.0))
    for name in ("spine_01", "spine_02", "spine_03", "spine_04"):
        turn(arm, name, Matrix.Rotation(math.radians(pose["bend"] / 4.0), 4, side))
        turn(arm, name, Matrix.Rotation(math.radians(-pose["twist"] / 4.0), 4, "Z"))
    if pose["clav_l"]:
        turn(arm, "clavicle_l", Matrix.Rotation(math.radians(-pose["clav_l"]), 4, "Y"))
    for s in "lr":
        aim(arm, f"upperarm_{s}", f"lowerarm_{s}", pose[f"arm_{s}"])
        aim(arm, f"lowerarm_{s}", f"hand_{s}", pose[f"fore_{s}"])
    for pb in bones:
        pb.keyframe_insert("rotation_quaternion", frame=frame_pose)
        pb.keyframe_insert("location", frame=frame_pose)


def evaluated(obj) -> tuple[np.ndarray, np.ndarray]:
    ev = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    me = ev.to_mesh()
    co = np.empty(len(me.vertices) * 3)
    no = np.empty(len(me.vertices) * 3)
    me.vertices.foreach_get("co", co)
    me.vertices.foreach_get("normal", no)
    ev.to_mesh_clear()
    return co.reshape(-1, 3), no.reshape(-1, 3)


def simulate(name: str, frames: int = 110) -> dict:
    """Return points and normals of the plain posed shirt and of the simulated one, plus the mesh layout."""
    arm, shirt = load_shirt()
    scene = bpy.context.scene
    scene.render.fps = 30
    scene.frame_start, scene.frame_end = 1, frames

    # The body under the shirt: the shirt shell itself, 5 mm in, moving with the same skin weights.
    core = shirt.copy()
    core.data = shirt.data.copy()
    core.name = "Core"
    scene.collection.objects.link(core)
    core.modifiers.new("Coarse", "DECIMATE").ratio = 0.25  # the collision shape; a fine one makes the solver crawl
    bpy.context.view_layer.objects.active = core
    bpy.ops.object.modifier_move_to_index(modifier="Coarse", index=0)
    bpy.ops.object.modifier_apply(modifier="Coarse")
    nrm = np.empty(len(core.data.vertices) * 3)
    core.data.vertices.foreach_get("normal", nrm)
    co = np.empty_like(nrm)
    core.data.vertices.foreach_get("co", co)
    core.data.vertices.foreach_set("co", co - nrm * 0.005)
    core.modifiers.new("Col", "COLLISION")
    core.collision.thickness_outer = 0.002
    core.collision.cloth_friction = 6.0

    bpy.context.view_layer.objects.active = shirt
    for o in scene.objects:
        o.select_set(o == shirt)

    neck_z = max(v.co.z for v in shirt.data.vertices)
    pin = shirt.vertex_groups.new(name="Pin")
    tight = shirt.vertex_groups.new(name="Tight")
    for v in shirt.data.vertices:
        r = math.hypot(v.co.x, v.co.y)
        yoke = max(0.0, min(1.0, (v.co.z - (neck_z - 0.115)) / 0.06)) * max(0.0, min(1.0, (0.17 - abs(v.co.x)) / 0.05))
        if yoke > 0.0:
            tight.add([v.index], yoke, "REPLACE")
        if v.co.z > neck_z - 0.055 and r < 0.125:
            pin.add([v.index], 1.0, "REPLACE")

    plain = shirt.copy()
    plain.data = shirt.data.copy()
    plain.name = "Plain"
    scene.collection.objects.link(plain)

    cl = shirt.modifiers.new("Cloth", "CLOTH")
    s = cl.settings
    s.quality = 10
    s.mass = 0.16
    s.tension_stiffness = 18.0
    s.compression_stiffness = 6.0
    s.shear_stiffness = 4.0
    s.bending_stiffness = 0.12
    s.tension_damping = s.compression_damping = s.shear_damping = 4.0
    s.bending_damping = 0.3
    s.air_damping = 1.5
    s.vertex_group_mass = "Pin"
    s.pin_stiffness = 1.0
    s.vertex_group_shrink = "Tight"
    s.shrink_min = -LOOSE
    s.shrink_max = 0.0
    c = cl.collision_settings
    c.collision_quality = 4
    c.distance_min = 0.002
    c.use_self_collision = True
    c.self_distance_min = 0.002
    c.self_friction = 3.0
    cl.point_cache.frame_start, cl.point_cache.frame_end = 1, frames

    set_pose(arm, POSES[name], 1, 40)
    for f in range(1, frames + 1):
        scene.frame_set(f)
        if f % 10 == 0:
            print(f"[FOLDS] {name} frame {f}")
    base, base_n = evaluated(plain)
    sim, sim_n = evaluated(shirt)
    me = shirt.data
    me.calc_loop_triangles()
    tri_v = np.array([t.vertices[:] for t in me.loop_triangles])
    tri_l = np.array([t.loops[:] for t in me.loop_triangles])
    uv = np.empty(len(me.loops) * 2)
    me.uv_layers[0].data.foreach_get("uv", uv)
    edges = np.array([e.vertices[:] for e in me.edges])
    gap = ((sim - base) * base_n).sum(1) * 100.0
    print(f"[FOLDS] {name}: {len(sim)} points, out of the body shell by cm: p5 {np.percentile(gap, 5):.2f} "
          f"median {np.median(gap):.2f} p95 {np.percentile(gap, 95):.2f}")
    return dict(base=base, base_n=base_n, sim=sim, sim_n=sim_n, tri_v=tri_v, tri_uv=uv.reshape(-1, 2)[tri_l], edges=edges)


def smooth(values: np.ndarray, edges: np.ndarray, rounds: int) -> np.ndarray:
    out = values.copy()
    deg = np.bincount(edges.ravel(), minlength=len(values)).astype(float)
    for _ in range(rounds):
        acc = np.zeros_like(out)
        np.add.at(acc, edges[:, 0], out[edges[:, 1]])
        np.add.at(acc, edges[:, 1], out[edges[:, 0]])
        out = 0.5 * out + 0.5 * acc / np.maximum(deg, 1.0)[:, None]
    return out


def bake(d: dict) -> tuple[np.ndarray, np.ndarray]:
    """Creases as texture-space slopes and a 0..1 cavity."""
    # Keep the creases, drop the wide shape change (the mesh silhouette does not have it).
    tilt = d["sim_n"] - d["base_n"]
    tilt -= 0.75 * smooth(tilt, d["edges"], 140)
    height = ((d["sim"] - d["base"]) * d["base_n"]).sum(1, keepdims=True) * 100.0
    # Free edges curl under in the simulation, which the game mesh cannot do: fade the creases out near hem and cuffs.
    e_sorted = np.sort(np.vstack([d["tri_v"][:, [0, 1]], d["tri_v"][:, [1, 2]], d["tri_v"][:, [2, 0]]]), axis=1)
    uniq, count = np.unique(e_sorted, axis=0, return_counts=True)
    dist = np.full(len(d["base"]), 1e9)
    dist[np.unique(uniq[count == 1])] = 0.0
    length = np.linalg.norm(d["base"][d["edges"][:, 0]] - d["base"][d["edges"][:, 1]], axis=1)
    for _ in range(24):
        np.minimum.at(dist, d["edges"][:, 0], dist[d["edges"][:, 1]] + length)
        np.minimum.at(dist, d["edges"][:, 1], dist[d["edges"][:, 0]] + length)
    fade = np.clip((dist - 0.045) / 0.045, 0.0, 1.0)[:, None]
    tilt *= fade
    valley = smooth(height, d["edges"], 2) - smooth(height, d["edges"], 22)
    cavity = np.clip(-valley / 0.55, 0.0, 1.0) * fade
    return to_texture(d["tri_v"], d["tri_uv"], d["base"], d["base_n"], tilt, cavity[:, 0])


def to_texture(tri_v, tri_uv, base, base_n, tilt, cavity) -> tuple[np.ndarray, np.ndarray]:
    """Per-point normal tilts (and one mask) as texture-space slopes (u right, v down as in Unreal), SIZE x SIZE."""
    slopes = np.zeros((SIZE, SIZE, 2))
    cav = np.zeros((SIZE, SIZE))
    weight = np.zeros((SIZE, SIZE))
    for tv, tuv in zip(tri_v, tri_uv):
        p = tuv * [1.0, -1.0] + [0.0, 1.0]  # Unreal v
        e1, e2 = p[1] - p[0], p[2] - p[0]
        det = e1[0] * e2[1] - e1[1] * e2[0]
        if abs(det) < 1e-9:
            continue
        q1, q2 = base[tv[1]] - base[tv[0]], base[tv[2]] - base[tv[0]]
        tan = (q1 * e2[1] - q2 * e1[1]) / det
        bit = (q2 * e1[0] - q1 * e2[0]) / det
        tan /= max(np.linalg.norm(tan), 1e-9)
        bit /= max(np.linalg.norm(bit), 1e-9)
        corner = np.empty((3, 3))
        for k, v in enumerate(tv):
            t = tilt[v]
            nz = max(0.35, 1.0 + t @ base_n[v])
            corner[k] = (t @ tan / nz, t @ bit / nz, cavity[v])
        px = p * SIZE
        x0, y0 = np.floor(px.min(0) - 0.5).astype(int)
        x1, y1 = np.ceil(px.max(0) + 0.5).astype(int)
        x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1, SIZE - 1), min(y1, SIZE - 1)
        gx, gy = np.meshgrid(np.arange(x0, x1 + 1) + 0.5, np.arange(y0, y1 + 1) + 0.5)
        dx, dy = gx / SIZE - p[0, 0], gy / SIZE - p[0, 1]
        b1 = (dx * e2[1] - dy * e2[0]) / det
        b2 = (dy * e1[0] - dx * e1[1]) / det
        b0 = 1.0 - b1 - b2
        inside = (b0 > -0.02) & (b1 > -0.02) & (b2 > -0.02)
        val = b0[..., None] * corner[0] + b1[..., None] * corner[1] + b2[..., None] * corner[2]
        ys, xs = gy[inside].astype(int), gx[inside].astype(int)
        slopes[ys, xs] += val[inside][:, :2]
        cav[ys, xs] += val[inside][:, 2]
        weight[ys, xs] += 1.0
    hit = weight > 0
    slopes[hit] /= weight[hit][:, None]
    cav[hit] /= weight[hit]
    for _ in range(10):  # grow past the panel edges so filtering never mixes in empty texels
        grow_w = np.zeros_like(weight)
        grow_s = np.zeros_like(slopes)
        grow_c = np.zeros_like(cav)
        for sx, sy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            h = np.roll(hit, (sy, sx), (0, 1))
            grow_w += h
            grow_s += np.roll(slopes, (sy, sx), (0, 1)) * h[..., None]
            grow_c += np.roll(cav, (sy, sx), (0, 1)) * h
        new = (~hit) & (grow_w > 0)
        slopes[new] = grow_s[new] / grow_w[new][:, None]
        cav[new] = grow_c[new] / grow_w[new]
        hit = hit | new
    print(f"[FOLDS] slope p50 {np.percentile(np.abs(slopes[hit]), 50):.3f} p95 {np.percentile(np.abs(slopes[hit]), 95):.3f}")
    return slopes, cav


def shorts_folds() -> tuple[np.ndarray, np.ndarray]:
    """Slopes of the narrow folds already modelled in the artist's shorts, outer faces only, and an empty cavity."""
    bpy.ops.wm.open_mainfile(filepath=str(FLAT))
    me = bpy.data.objects["Flat_shorts"].data
    me.calc_loop_triangles()
    co = np.empty(len(me.vertices) * 3)
    me.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3)
    no = np.empty_like(co).ravel()
    me.vertices.foreach_get("normal", no)
    no = no.reshape(-1, 3)
    tri_v = np.array([t.vertices[:] for t in me.loop_triangles])
    uv = np.empty(len(me.loops) * 2)
    me.uv_layers[0].data.foreach_get("uv", uv)
    tri_uv = uv.reshape(-1, 2)[np.array([t.loops[:] for t in me.loop_triangles])]
    face = np.cross(co[tri_v[:, 1]] - co[tri_v[:, 0]], co[tri_v[:, 2]] - co[tri_v[:, 0]])
    face /= np.maximum(np.linalg.norm(face, axis=1, keepdims=True), 1e-12)
    mid = co[tri_v].mean(1)
    out = mid - np.stack([np.sign(mid[:, 0]) * 0.09 * np.clip((0.88 - mid[:, 2]) / 0.12, 0, 1), np.full(len(mid), -0.015), mid[:, 2]], 1)
    out /= np.maximum(np.linalg.norm(out, axis=1, keepdims=True), 1e-9)
    outer = (face * out).sum(1) > 0.25
    edges = np.array([e.vertices[:] for e in me.edges])
    broad = smooth(no, edges, 20)  # narrow folds only: wider ones are the shape of the hips
    broad /= np.maximum(np.linalg.norm(broad, axis=1, keepdims=True), 1e-9)
    print(f"[FOLDS] shorts: {outer.sum()} of {len(outer)} outer faces")
    return to_texture(tri_v[outer], tri_uv[outer], co, broad, SHORTS_DEPTH * (no - broad), np.zeros(len(co)))


def save_png(path: Path, rgba: np.ndarray) -> None:
    img = bpy.data.images.new(path.stem, SIZE, SIZE, alpha=True, float_buffer=False)
    img.colorspace_settings.name = "Non-Color"
    img.alpha_mode = "CHANNEL_PACKED"
    img.pixels.foreach_set(np.clip(rgba[::-1], 0.0, 1.0).astype(np.float32).ravel())
    img.filepath_raw = str(path)
    img.file_format = "PNG"
    img.save()


def main() -> None:
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    ap = argparse.ArgumentParser()
    ap.add_argument("--sim-only", action="store_true", help="stop after the simulation (to run poses side by side)")
    ap.add_argument("--poses", default=",".join(POSES), help="poses to simulate again; the others come from the cache")
    args = ap.parse_args(argv)
    CACHE.mkdir(parents=True, exist_ok=True)
    again = [p for p in args.poses.split(",") if p]
    if args.sim_only:
        for name in again:
            np.savez_compressed(CACHE / f"{name}.npz", **simulate(name))
        return
    layers = {}
    for name in POSES:
        cache = CACHE / f"{name}.npz"
        if name in again or not cache.exists():
            np.savez_compressed(cache, **simulate(name))
        layers[name] = bake(dict(np.load(cache)))

    rows, cols = np.mgrid[0:SIZE, 0:SIZE] / SIZE
    legs = (rows > 0.755) & (np.abs(cols - 0.5) > 0.19)
    slopes, cavity = shorts_folds()
    layers["neutral"][0][legs], layers["neutral"][1][legs] = np.clip(slopes[legs], -0.45, 0.45), cavity[legs]

    def enc(slope):
        return 0.5 + slope / SLOPE_RANGE

    a = np.dstack([enc(layers["neutral"][0]), enc(layers["arm"][0])])
    b = np.dstack([enc(layers["bend"][0]), layers["neutral"][1], layers["arm"][1]])
    save_png(OUT_A, a)
    save_png(OUT_B, b)
    print("[FOLDS] saved", OUT_A.name, OUT_B.name)


if __name__ == "__main__":
    main()
