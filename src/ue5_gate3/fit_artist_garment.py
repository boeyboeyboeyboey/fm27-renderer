"""Fit an artist-made garment (Wearable3D football jersey) to a Stage B3 player body. Runs inside Blender (bpy).

Idea: keep the designer's shape and deform it (anisotropic scale, region-wise vertical warp, then a smoothed
displacement field that pushes the cloth off the skin). Nothing here generates cloth.

Units: metres, Z up, body faces -Y, body +X is the character's left (as in the Stage B3 pipeline).
The functions below are meant to be called in order by a driver script; see
recordings/ue5/qa_stage_b3_phase1/round5_fit/run_fit.py.
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import bmesh
import bpy
import numpy as np
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree

REPO_ROOT = Path(r"E:\Projects\fm27-renderer")
GATE3_DIR = REPO_ROOT / "src" / "ue5_gate3"
if str(GATE3_DIR) not in sys.path:
    sys.path.insert(0, str(GATE3_DIR))


def _psm():
    import prepare_stage_b3_player_meshes as psm  # noqa: WPS433 (imported lazily; it needs bpy)
    return psm


# ----------------------------------------------------------------------------------------------
# generic mesh helpers
# ----------------------------------------------------------------------------------------------
def mesh_arrays(obj, evaluated=False):
    """World-space vertices (n,3) and triangles (m,3) of obj (optionally after modifiers)."""
    if evaluated:
        dg = bpy.context.evaluated_depsgraph_get()
        ev = obj.evaluated_get(dg)
        me = ev.to_mesh()
    else:
        me = obj.data
    n = len(me.vertices)
    co = np.empty(n * 3, dtype=np.float64)
    me.vertices.foreach_get("co", co)
    co = co.reshape(n, 3)
    M = np.array(obj.matrix_world)
    co = co @ M[:3, :3].T + M[:3, 3]
    me.calc_loop_triangles()
    tris = np.empty(len(me.loop_triangles) * 3, dtype=np.int64)
    me.loop_triangles.foreach_get("vertices", tris)
    tris = tris.reshape(-1, 3)
    if evaluated:
        ev.to_mesh_clear()
    return co, tris


def set_vertices(obj, co_world):
    """Write world-space positions back into obj.data (obj.matrix_world must be identity)."""
    obj.data.vertices.foreach_set("co", np.asarray(co_world, dtype=np.float64).ravel())
    obj.data.update()


def bvh_from(co, tris):
    return BVHTree.FromPolygons([tuple(v) for v in co], [tuple(t) for t in tris])


def vertex_adjacency(obj):
    """Edge arrays (a, b) of a mesh, unique."""
    me = obj.data
    e = np.empty(len(me.edges) * 2, dtype=np.int64)
    me.edges.foreach_get("vertices", e)
    e = e.reshape(-1, 2)
    return e[:, 0], e[:, 1]


def laplace_smooth(field, ea, eb, iters, lam=0.5, fixed=None):
    """Uniform-Laplacian smoothing of a per-vertex array (n,k). 'fixed' is a bool mask of vertices left untouched."""
    n = field.shape[0]
    deg = np.bincount(np.concatenate([ea, eb]), minlength=n).astype(np.float64)
    deg[deg == 0] = 1.0
    f = field.copy()
    for _ in range(iters):
        acc = np.zeros_like(f)
        np.add.at(acc, ea, f[eb])
        np.add.at(acc, eb, f[ea])
        new = f + lam * (acc / deg[:, None] - f)
        if fixed is not None:
            new[fixed] = f[fixed]
        f = new
    return f


def smoothstep(x):
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3.0 - 2.0 * x)


# ----------------------------------------------------------------------------------------------
# body + armature, built the way prepare_stage_b3_player_meshes.build_player_variant does
# ----------------------------------------------------------------------------------------------
def build_body_and_rig(variant="male_bt2", decimate_ratio=0.48):
    """Returns dict(body, weight_ref, arm, joints, bones_meta).

    body: head cut off + decimated 0.48 (the surface the pipeline exports), metres, Manny vertex groups, bind pose.
    weight_ref: the full-resolution body with head (weight source).
    arm: the Manny armature, built in cm and scaled 0.01 so it lines up with the metre-scale body.
    The body carries an Armature modifier on arm, so posing arm deforms body.
    """
    psm = _psm()
    meta = json.loads(psm.MANNY_REF_PATH.read_text(encoding="utf-8"))
    bones_meta = meta["bones"]
    mbones = {b["name"]: b for b in bones_meta}
    valid = {b["name"] for b in bones_meta}
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.context.scene.unit_settings.system = "METRIC"
    bpy.context.scene.unit_settings.scale_length = 1.0
    gender, bt = variant.split("_bt")
    raw = psm.ASSETS_DIR / f"mh_fullbody_{gender}_bt{bt}_raw.fbx"
    body, joints = psm.import_and_pose_metahuman(raw, mbones, valid)
    weight_ref = body.copy()
    weight_ref.data = body.data.copy()
    weight_ref.name = "WeightRef"
    bpy.context.collection.objects.link(weight_ref)
    psm.remove_metahuman_head(body)
    dec = body.modifiers.new("PreDecimate", "DECIMATE")
    dec.ratio = decimate_ratio
    bpy.context.view_layer.objects.active = body
    bpy.ops.object.modifier_apply(modifier=dec.name)
    body.name = "Body"
    arm = psm.build_exact_manny_armature(bones_meta)
    arm.scale = (0.01, 0.01, 0.01)
    bpy.context.view_layer.update()
    mod = body.modifiers.new("Armature", "ARMATURE")
    mod.object = arm
    weight_ref.hide_set(True)
    return {"body": body, "weight_ref": weight_ref, "arm": arm, "joints": joints, "bones_meta": bones_meta}


def bone_world(arm, name, which="head"):
    pb = arm.pose.bones[name]
    p = pb.head if which == "head" else pb.tail
    return arm.matrix_world @ p


def reset_pose(arm):
    for pb in arm.pose.bones:
        pb.matrix_basis = Matrix.Identity(4)
    bpy.context.view_layer.update()


def rotate_bone_to_direction(arm, bone, target_dir):
    """Rotate pose bone about its head so (child head - head) points along target_dir (world). Applied on top of current pose."""
    pb = arm.pose.bones[bone]
    child = pb.children[0] if pb.children else None
    cur = (arm.matrix_world @ child.head) - (arm.matrix_world @ pb.head)
    q = cur.normalized().rotation_difference(Vector(target_dir).normalized())
    hw = arm.matrix_world @ pb.head
    Rw = Matrix.Translation(hw) @ q.to_matrix().to_4x4() @ Matrix.Translation(-hw)
    M = arm.matrix_world
    pb.matrix = M.inverted() @ Rw @ M @ pb.matrix
    bpy.context.view_layer.update()


def rotate_bone_about_world_axis(arm, bone, axis, deg):
    pb = arm.pose.bones[bone]
    M = arm.matrix_world
    hw = M @ pb.head
    Rw = Matrix.Translation(hw) @ Matrix.Rotation(math.radians(deg), 4, axis) @ Matrix.Translation(-hw)
    pb.matrix = M.inverted() @ Rw @ M @ pb.matrix
    bpy.context.view_layer.update()


# ----------------------------------------------------------------------------------------------
# garment import
# ----------------------------------------------------------------------------------------------
def import_garment_glb(glb_path, keep=("Object_2", "Object_5", "Object_6", "Object_3", "Object_4")):
    """Import with Blender's glTF importer only, bake the root transform and the cm->m scale into the vertices.

    Returns {name: object} for the parts in `keep` (all other imported objects are deleted).
    """
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=str(glb_path))
    new = [o for o in bpy.data.objects if o not in before]
    bpy.context.view_layer.update()
    parts = {}
    for o in new:
        if o.type == "MESH" and o.name in keep:
            me = o.data
            me.transform(Matrix.Scale(0.01, 4) @ o.matrix_world)
            o.parent = None
            o.matrix_world = Matrix.Identity(4)
            parts[o.name] = o
    for o in new:
        if o.name not in parts:
            bpy.data.objects.remove(o, do_unlink=True)
    bpy.context.view_layer.update()
    return parts


# ----------------------------------------------------------------------------------------------
# garment clean-up
# ----------------------------------------------------------------------------------------------
def tri_count(obj):
    return sum(max(len(p.vertices) - 2, 0) for p in obj.data.polygons)


def weld_vertices(obj, dist):
    """Merge coincident vertices (per-loop UVs are kept, so UV seams stay). Returns (verts_before, verts_after, islands_after)."""
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    n0 = len(bm.verts)
    bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=dist)
    seen, islands = set(), 0
    for f in bm.faces:
        if f.index in seen:
            continue
        islands += 1
        st = [f]
        seen.add(f.index)
        while st:
            x = st.pop()
            for e in x.edges:
                for g in e.link_faces:
                    if g.index not in seen:
                        seen.add(g.index)
                        st.append(g)
    n1 = len(bm.verts)
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()
    return n0, n1, islands


def decimate_to(obj, target_tris, delimit=("UV", "MATERIAL")):
    """Collapse-decimate obj to about target_tris triangles, keeping UV borders so seams survive."""
    bpy.context.view_layer.objects.active = obj
    for o in bpy.context.selected_objects:
        o.select_set(False)
    obj.select_set(True)
    n0 = tri_count(obj)
    mod = obj.modifiers.new("Dec", "DECIMATE")
    mod.decimate_type = "COLLAPSE"
    mod.ratio = min(1.0, target_tris / max(n0, 1))
    mod.delimit = set(delimit)
    mod.use_collapse_triangulate = True
    bpy.ops.object.modifier_apply(modifier=mod.name)
    return n0, tri_count(obj)


def outward_sign(co, tris, centre_line_xy=(0.0, 0.0)):
    """+1 if triangle normals of a garment mostly point away from the vertical axis through centre_line_xy, else -1."""
    a, b, c = co[tris[:, 0]], co[tris[:, 1]], co[tris[:, 2]]
    n = np.cross(b - a, c - a)
    cen = (a + b + c) / 3.0
    radial = cen[:, :2] - np.array(centre_line_xy)
    return 1.0 if float(np.sum(np.einsum("ij,ij->i", n[:, :2], radial))) >= 0 else -1.0


def flip_normals(obj):
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bmesh.ops.reverse_faces(bm, faces=bm.faces[:])
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()


def layer_offset_report(part, shell_co, shell_tris, n=3000):
    """Where a trim part sits relative to the outer shell: median signed offset (mm, + = outside) and share of faces
    whose normal agrees with the shell normal. Used to pick the visible trim layer."""
    q = SurfaceQuery(shell_co, shell_tris)
    co, tris = mesh_arrays(part)
    a, b, c = co[tris[:, 0]], co[tris[:, 1]], co[tris[:, 2]]
    cen = (a + b + c) / 3.0
    fn = np.cross(b - a, c - a)
    fn /= np.maximum(np.linalg.norm(fn, axis=1, keepdims=True), 1e-12)
    sel = np.linspace(0, len(cen) - 1, min(n, len(cen))).astype(int)
    _, nq, sd, _ = q.query(cen[sel])
    return {"tris": int(len(tris)), "median_offset_mm": float(np.median(sd) * 1000),
            "p10_p90_offset_mm": [float(np.percentile(sd, 10) * 1000), float(np.percentile(sd, 90) * 1000)],
            "pct_normal_agrees_with_shell": float(100.0 * (np.einsum("ij,ij->i", fn[sel], nq) > 0).mean())}


def prepare_garment(parts, outer_tris=14500, trim_tris=(2600,), trim_names=("Object_6",)):
    """Keep the outer shell and the trims, drop the near-duplicate inner shell and Object_4, decimate, and join.

    The outer shell comes first in the joined mesh so vertex indices [0, n_outer) are the shell.
    Returns (jersey_obj, n_outer, report).
    """
    rep = {}
    outer = parts["Object_2"]
    drop = [k for k in list(parts) if k not in ("Object_2",) + tuple(trim_names)]
    # layer report for every trim candidate before anything is removed (welded copies of the outer shell are used)
    ref_co, ref_tris = mesh_arrays(outer)
    ref_co = ref_co  # raw coordinates; trims are compared in the same frame
    for name in [k for k in ("Object_5", "Object_6") if k in parts]:
        rep[f"layer_{name}"] = layer_offset_report(parts[name], ref_co, ref_tris)
    for k in drop:
        if k in parts:
            bpy.data.objects.remove(parts.pop(k), do_unlink=True)
    for name in ("Object_2",) + tuple(trim_names):   # the pattern pieces are unwelded islands: weld coincident seam vertices
        rep[f"{name}_weld"] = weld_vertices(parts[name], 0.0003)
    rep["outer_decimate"] = decimate_to(outer, outer_tris)
    for name, t in zip(trim_names, trim_tris):
        rep[f"{name}_decimate"] = decimate_to(parts[name], t)
    co, tris = mesh_arrays(outer)
    sgn = outward_sign(co, tris, (float(np.median(co[:, 0])), float(np.median(co[:, 1]))))
    rep["normals_flipped"] = sgn < 0
    objs = [outer] + [parts[n] for n in trim_names]
    if sgn < 0:
        for o in objs:
            flip_normals(o)
    n_outer = len(outer.data.vertices)
    bpy.ops.object.select_all(action="DESELECT")
    for o in objs:
        o.select_set(True)
    bpy.context.view_layer.objects.active = outer
    bpy.ops.object.join()
    outer.name = "Jersey"
    outer.data.name = "Jersey"
    rep["tris_total"] = tri_count(outer)
    rep["materials"] = [m.name for m in outer.data.materials]
    return outer, n_outer, rep


# ----------------------------------------------------------------------------------------------
# body measurements
# ----------------------------------------------------------------------------------------------
ARM_PREFIXES = ("upperarm", "lowerarm", "hand", "thumb", "index", "middle", "ring", "pinky")
FOREARM_PREFIXES = ("lowerarm", "hand", "thumb", "index", "middle", "ring", "pinky")


def body_group_weights(body):
    """Dense (n_verts, n_groups) weight matrix and the group names."""
    names = [g.name for g in body.vertex_groups]
    W = np.zeros((len(body.data.vertices), len(names)))
    for v in body.data.vertices:
        for g in v.groups:
            W[v.index, g.group] = g.weight
    return W, names


def region_masks(W, names):
    arm_cols = [i for i, n in enumerate(names) if n.startswith(ARM_PREFIXES)]
    neck_cols = [i for i, n in enumerate(names) if n.startswith(("neck", "head"))]
    arm_w = W[:, arm_cols].sum(1)
    neck_w = W[:, neck_cols].sum(1)
    fore_cols = [i for i, n in enumerate(names) if n.startswith(FOREARM_PREFIXES)]
    return {"arm": arm_w > 0.5, "neck": neck_w > 0.5, "torso": (arm_w <= 0.5), "forearm": W[:, fore_cols].sum(1) > 0.5}


def ensure_outward_normals(co, tris, axis_xy=(0.0, 0.0), z_lo=1.0, z_hi=1.4):
    """Return tris with a winding such that body normals point away from the vertical axis (torso band test)."""
    a, b, c = co[tris[:, 0]], co[tris[:, 1]], co[tris[:, 2]]
    n = np.cross(b - a, c - a)
    cen = (a + b + c) / 3.0
    sel = (cen[:, 2] > z_lo) & (cen[:, 2] < z_hi) & (np.abs(cen[:, 0]) < 0.12)
    radial = cen[:, :2] - np.array(axis_xy)
    s = np.sum(np.einsum("ij,ij->i", n[sel, :2], radial[sel]))
    return tris if s >= 0 else tris[:, ::-1].copy()


class SurfaceQuery:
    """Nearest-point / signed-distance queries against a triangle mesh with outward normals."""

    def __init__(self, co, tris):
        self.co, self.tris = co, tris
        self.bvh = bvh_from(co, tris)
        a, b, c = co[tris[:, 0]], co[tris[:, 1]], co[tris[:, 2]]
        n = np.cross(b - a, c - a)
        self.fn = n / np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)

    def query(self, pts):
        """Returns (q, n, sd, face): nearest point, face normal, signed distance (+ = outside), face index."""
        m = len(pts)
        q = np.empty((m, 3))
        face = np.empty(m, dtype=np.int64)
        for i, p in enumerate(pts):
            loc, nrm, idx, dist = self.bvh.find_nearest(Vector(p))
            q[i] = loc
            face[i] = idx
        n = self.fn[face]
        d = pts - q
        dist = np.linalg.norm(d, axis=1)
        sd = np.einsum("ij,ij->i", d, n)
        sgn = np.where(sd >= 0, 1.0, -1.0)
        return q, n, sgn * dist, face

    def barycentric(self, pts, q, face):
        t = self.tris[face]
        a, b, c = self.co[t[:, 0]], self.co[t[:, 1]], self.co[t[:, 2]]
        v0, v1, v2 = b - a, c - a, q - a
        d00 = np.einsum("ij,ij->i", v0, v0)
        d01 = np.einsum("ij,ij->i", v0, v1)
        d11 = np.einsum("ij,ij->i", v1, v1)
        d20 = np.einsum("ij,ij->i", v2, v0)
        d21 = np.einsum("ij,ij->i", v2, v1)
        den = np.maximum(d00 * d11 - d01 * d01, 1e-20)
        v = (d11 * d20 - d01 * d21) / den
        w = (d00 * d21 - d01 * d20) / den
        u = 1.0 - v - w
        bw = np.stack([u, v, w], axis=1)
        bw = np.clip(bw, 0.0, None)
        return t, bw / np.maximum(bw.sum(1, keepdims=True), 1e-12)


# ----------------------------------------------------------------------------------------------
# pose match
# ----------------------------------------------------------------------------------------------
def measure_sleeve_axes(co, x_min=0.205, z_max=1.50):
    """Sleeve axis angle in the front (XZ) plane for each sleeve, from the principal axis of the sleeve vertices.

    co: garment vertices in metres, centred on x = 0, Z-up. 'l' = +X. Only the XZ angle is used (the Y lean of a
    principal axis is dominated by the sleeve cap, so it is not trusted).
    """
    out = {}
    for side, sg in (("l", 1.0), ("r", -1.0)):
        sel = co[(sg * co[:, 0] > x_min) & (co[:, 2] < z_max)]
        c = sel.mean(0)
        xz = np.stack([sg * (sel[:, 0] - c[0]), sel[:, 2] - c[2]], axis=1)
        w, v = np.linalg.eigh(np.cov(xz.T))
        ax = v[:, int(np.argmax(w))]
        if ax[1] > 0:
            ax = -ax
        out[side] = {"angle_from_vertical_deg": math.degrees(math.atan2(abs(ax[0]), abs(ax[1]))),
                     "outward_sign": sg, "n": int(len(sel)), "centroid": c.tolist()}
    return out


def match_arm_pose(arm, axes, blend=1.0):
    """Rotate both upper arms about the shoulder so their front-plane angle matches the sleeves (Y lean is kept).

    blend < 1 only goes part of the way (useful when the arm would sink into the ribs).
    """
    reset_pose(arm)
    log = {}
    for side in ("l", "r"):
        pb = arm.pose.bones[f"upperarm_{side}"]
        cur = ((arm.matrix_world @ pb.children[0].head) - (arm.matrix_world @ pb.head)).normalized()
        a = math.radians(axes[side]["angle_from_vertical_deg"])
        sg = axes[side]["outward_sign"]
        k = math.sqrt(max(1.0 - cur.y * cur.y, 1e-9))
        tgt = Vector((sg * math.sin(a) * k, cur.y, -math.cos(a) * k)).normalized()
        q = Quaternion_slerp(cur.rotation_difference(tgt), blend)
        hw = arm.matrix_world @ pb.head
        Rw = Matrix.Translation(hw) @ q.to_matrix().to_4x4() @ Matrix.Translation(-hw)
        M = arm.matrix_world
        pb.matrix = M.inverted() @ Rw @ M @ pb.matrix
        bpy.context.view_layer.update()
        new = ((arm.matrix_world @ pb.children[0].head) - (arm.matrix_world @ pb.head)).normalized()
        log[side] = {"before_deg_from_vertical": math.degrees(math.acos(abs(cur.z))),
                     "after_deg_from_vertical": math.degrees(math.acos(abs(new.z))),
                     "target_front_plane_deg": axes[side]["angle_from_vertical_deg"]}
    return log


def Quaternion_slerp(q, t):
    from mathutils import Quaternion
    return Quaternion((1.0, 0.0, 0.0, 0.0)).slerp(q, t)


# ----------------------------------------------------------------------------------------------
# region-wise placement and warp
# ----------------------------------------------------------------------------------------------
def gauss_smooth_1d(y, sigma_bins):
    r = int(3 * sigma_bins) + 1
    k = np.exp(-0.5 * (np.arange(-r, r + 1) / sigma_bins) ** 2)
    k /= k.sum()
    pad = np.pad(y, r, mode="edge")
    return np.convolve(pad, k, mode="valid")


def place_and_warp(G, n_outer, body_co, torso_mask, neck_xy, neck_z, params):
    """Return new garment vertex positions (same order as G).

    1. translate: back-collar top onto neck_01 height, collar centre onto neck_01 XY
    2. vertical warp: hem profile -> level hem at hem_z (torso), sleeve ends -> sleeve_end_z (sleeves), identity above
    3. per-height x/y scale and y shift so the cloth encloses the torso slice plus ease (never shrinks the designer's size)
    """
    p = dict(params)
    P = G.copy()
    outer = P[:n_outer]
    zmax = outer[:, 2].max()
    top = outer[outer[:, 2] >= zmax - 0.03]
    cxj, cyj = float(np.median(top[:, 0])), float(np.median(top[:, 1]))
    back = top[top[:, 1] > cyj]
    zback = float(back[:, 2].max())
    T = np.array([neck_xy[0] - cxj, neck_xy[1] - cyj, neck_z + p["collar_dz"] - zback])
    P += T
    info = {"translate_m": T.tolist(), "garment_collar_centre_xy_before": [cxj, cyj]}

    # ---- vertical warp ----
    zU = p["armhole_z_raw"] + T[2]           # garment armhole bottom after translate
    hem_t = p["hem_z"]
    lowv = P[:n_outer][P[:n_outer, 2] < zU - 0.15]
    cen_xy = np.array([0.5 * (lowv[:, 0].min() + lowv[:, 0].max()), 0.5 * (lowv[:, 1].min() + lowv[:, 1].max())])
    ang = np.arctan2(P[:, 1] - cen_xy[1], P[:, 0] - cen_xy[0])
    nb = 36
    edges = np.linspace(-math.pi, math.pi, nb + 1)
    low = (P[:n_outer, 2] < zU - 0.15)
    zmin_global = float(P[:n_outer, 2].min())
    hem_prof = np.full(nb, np.nan)
    for i in range(nb):
        sel = low & (ang[:n_outer] >= edges[i]) & (ang[:n_outer] < edges[i + 1])
        if sel.any():
            hem_prof[i] = np.percentile(P[:n_outer][sel][:, 2], 1.0)
    # fill empty bins, then smooth around the circle
    idx = np.arange(nb)
    good = ~np.isnan(hem_prof)
    hem_prof = np.interp(idx, idx[good], hem_prof[good], period=nb)
    hem_prof = (np.roll(hem_prof, 1) + 2 * hem_prof + np.roll(hem_prof, -1)) / 4.0
    centres = 0.5 * (edges[:-1] + edges[1:])
    hem_v = np.interp(ang, np.concatenate([[centres[-1] - 2 * math.pi], centres, [centres[0] + 2 * math.pi]]),
                      np.concatenate([[hem_prof[-1]], hem_prof, [hem_prof[0]]]))
    info["hem_profile_before_z_m"] = {"min": float(hem_prof.min()), "max": float(hem_prof.max())}
    z = P[:, 2].copy()
    u = np.clip((z - hem_v) / np.maximum(zU - hem_v, 1e-6), 0.0, None)
    z_tor = np.where(z < zU, hem_t + u * (zU - hem_t), z)
    # sleeves: compress along z about zr so the end lands at sleeve_end_z
    sel = (np.abs(P[:n_outer, 0]) > 0.23) & (P[:n_outer, 2] < p["sleeve_top_z"])
    z_end_before = float(P[:n_outer][sel][:, 2].min())
    ks = (p["sleeve_top_z"] - p["sleeve_end_z"]) / max(p["sleeve_top_z"] - z_end_before, 1e-6)
    z_slv = np.where(z < p["sleeve_top_z"], p["sleeve_top_z"] - (p["sleeve_top_z"] - z) * ks, z)
    ws = smoothstep((np.abs(P[:, 0]) - p["sleeve_blend_x0"]) / (p["sleeve_blend_x1"] - p["sleeve_blend_x0"]))
    P[:, 2] = (1.0 - ws) * z_tor + ws * z_slv
    info.update({"hem_centre_xy": cen_xy.tolist(), "zU_after_translate": zU, "sleeve_end_before_warp_z": z_end_before, "sleeve_compress_k": ks})

    # ---- per-height x/y scale (never shrink) ----
    e = p["ease_m"]
    bins = np.arange(p["hem_z"] - 0.02, zU + 0.0001, 0.02)
    sx = np.ones(len(bins))
    sy = np.ones(len(bins))
    sh = np.zeros(len(bins))
    Bt = body_co[torso_mask]
    for i, zb in enumerate(bins):
        gs = P[:n_outer][(np.abs(P[:n_outer, 2] - zb) < 0.012) & (np.abs(P[:n_outer, 0]) < 0.19)]
        bs = Bt[np.abs(Bt[:, 2] - zb) < 0.012]
        if len(gs) < 20 or len(bs) < 20:
            continue
        hw_g = np.percentile(np.abs(gs[:, 0]), 99)
        hw_b = np.abs(bs[:, 0]).max()
        sx[i] = max(1.0, (hw_b + e) / hw_g)
        yg0, yg1 = gs[:, 1].min(), gs[:, 1].max()
        yb0, yb1 = bs[:, 1].min(), bs[:, 1].max()
        sy[i] = max(1.0, (yb1 - yb0 + 2 * e) / (yg1 - yg0))
        sh[i] = 0.5 * (yb0 + yb1) - 0.5 * (yg0 + yg1) * 1.0
        # shift is applied about the garment slice centre (scaled), so centre alignment needs no extra term
    sx_s, sy_s, sh_s = (gauss_smooth_1d(a, p["profile_sigma_bins"]) for a in (sx, sy, sh))
    sx_s, sy_s = np.maximum(sx_s, 1.0), np.maximum(sy_s, 1.0)
    info["slice_profile"] = {"z": bins.tolist(), "sx": sx_s.tolist(), "sy": sy_s.tolist(), "shift_y": sh_s.tolist()}
    zq = np.clip(P[:, 2], bins[0], bins[-1])      # above the armhole: constant, equal to the armhole value
    SX = np.interp(zq, bins, sx_s)
    SY = np.interp(zq, bins, sy_s)
    SH = np.interp(zq, bins, sh_s)
    gyc = np.interp(zq, bins, [0.5 * (P[:n_outer][np.abs(P[:n_outer, 2] - b) < 0.012][:, 1].min()
                                    + P[:n_outer][np.abs(P[:n_outer, 2] - b) < 0.012][:, 1].max())
                               if (np.abs(P[:n_outer, 2] - b) < 0.012).any() else neck_xy[1] for b in bins])
    P[:, 0] = P[:, 0] * SX
    P[:, 1] = gyc + (P[:, 1] - gyc) * SY + SH
    return P, info


# ----------------------------------------------------------------------------------------------
# displacement field: push out of the skin, smooth the displacement not the positions
# ----------------------------------------------------------------------------------------------
def push_out_field(P0, n_outer, ea, eb, skin, min_gap, iters=60, smooth_iters=4, lam=0.5, tol=0.0005, log=None,
                   hard_iters=25):
    """Smooth displacement field D on the outer shell so every shell vertex ends >= min_gap outside the skin.

    Each round: D += (min_gap - signed_distance)+ along the skin normal, then Laplacian-smooth D (the displacement,
    not the positions, so the designer's folds survive). Where the smooth field cannot reach the target (tight creases,
    e.g. the armpit) the last `hard_iters` rounds only nudge the violating vertices, with one light smoothing pass.
    Returns D with shape (n_outer, 3).
    """
    sub = P0[:n_outer]
    D = np.zeros_like(sub)
    for it in range(iters + hard_iters):
        q, n, sd, _ = skin.query(sub + D)
        need = np.maximum(0.0, min_gap - sd)
        worst = float(need.max())
        if log is not None:
            log.append((it, round(worst, 5), int((need > tol).sum())))
        if worst < tol:
            break
        D = D + need[:, None] * n
        D = laplace_smooth(D, ea, eb, smooth_iters if it < iters else 1, lam if it < iters else 0.3)
    return D


def extend_to_trims(P0, n_outer, shell_tris, D):
    """Give trim vertices (index >= n_outer) the displacement of the nearest shell point (barycentric over its triangle)."""
    if len(P0) <= n_outer:
        return D
    q = SurfaceQuery(P0[:n_outer], shell_tris)
    pts = P0[n_outer:]
    qq, _, _, face = q.query(pts)
    t, bw = q.barycentric(pts, qq, face)
    return np.vstack([D, np.einsum("ij,ijk->ik", bw, D[t])])


# ----------------------------------------------------------------------------------------------
# weights, skinning, return to bind pose
# ----------------------------------------------------------------------------------------------
def skin_matrices(arm, names):
    """World-space 4x4 skinning matrix per bone (pose * inverse rest) as an (nb,4,4) array."""
    W = arm.matrix_world
    Wi = W.inverted()
    out = np.zeros((len(names), 4, 4))
    for i, n in enumerate(names):
        pb = arm.pose.bones.get(n)
        out[i] = np.array(W @ (pb.matrix @ pb.bone.matrix_local.inverted()) @ Wi) if pb else np.eye(4)
    return out


def lbs(co, Wg, mats):
    S = np.einsum("vb,bij->vij", Wg, mats)
    return np.einsum("vij,vj->vi", S[:, :3, :3], co) + S[:, :3, 3]


def inverse_lbs(co_posed, Wg, mats):
    S = np.einsum("vb,bij->vij", Wg, mats)
    return np.einsum("vij,vj->vi", np.linalg.inv(S[:, :3, :3]), co_posed - S[:, :3, 3])


def transfer_weights(posed_skin, body_W, pts, ea, eb, names, top_k=4, global_iters=3, armhole_iters=14):
    """Nearest-face barycentric weight transfer from the posed body, then smoothing (extra around the armhole)."""
    q, _, _, face = posed_skin.query(pts)
    t, bw = posed_skin.barycentric(pts, q, face)
    Wg = np.einsum("ij,ijk->ik", bw, body_W[t])
    Wg = laplace_smooth(Wg, ea, eb, global_iters, 0.5)
    arm_cols = [i for i, n in enumerate(names) if n.startswith(ARM_PREFIXES + ("clavicle",))]
    aw = Wg[:, arm_cols].sum(1)
    mask = (aw > 0.02) & (aw < 0.98)
    for _ in range(3):  # widen the armhole band by three rings
        m2 = mask.copy()
        m2[ea[mask[eb]]] = True
        m2[eb[mask[ea]]] = True
        mask = m2
    Wg = laplace_smooth(Wg, ea, eb, armhole_iters, 0.5, fixed=~mask)
    if top_k:
        idx = np.argsort(-Wg, axis=1)[:, top_k:]
        np.put_along_axis(Wg, idx, 0.0, axis=1)
    Wg /= np.maximum(Wg.sum(1, keepdims=True), 1e-9)
    return Wg


def write_weights(obj, Wg, names):
    obj.vertex_groups.clear()
    vgs = [obj.vertex_groups.new(name=n) for n in names]
    for j in range(Wg.shape[1]):
        nz = np.nonzero(Wg[:, j] > 1e-5)[0]
        for i in nz:
            vgs[j].add([int(i)], float(Wg[i, j]), "REPLACE")


# ----------------------------------------------------------------------------------------------
# metrics
# ----------------------------------------------------------------------------------------------
def boundary_vertices(obj):
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    out = sorted({v.index for e in bm.edges if e.is_boundary for v in e.verts})
    bm.free()
    return np.array(out, dtype=np.int64)


def torso_metrics(jer_co, jer_tris, n_outer, body_co, body_tris, masks, collar_idx, arm_end=None, z_lo=1.0, z_hi=1.55):
    """Poke-through count and gap statistics for the torso band. Garment normals must point outward."""
    jq = SurfaceQuery(jer_co[:n_outer], jer_tris[jer_tris.max(1) < n_outer])
    sel = (body_co[:, 2] >= z_lo) & (body_co[:, 2] <= z_hi) & ~masks["neck"]
    if arm_end is not None:  # arm vertices count only up to the sleeve end, measured along the upper arm
        for side, sg in (("l", 1.0), ("r", -1.0)):
            sj, ax, t_lim = arm_end[side]
            t = (body_co - sj) @ ax / np.dot(ax, ax)
            sel &= ~(masks["arm"] & (sg * body_co[:, 0] > 0) & (t > t_lim))
    pts = body_co[sel]
    q, n, sd, face = jq.query(pts)
    from mathutils.kdtree import KDTree
    kd = KDTree(len(collar_idx))
    for i, vi in enumerate(collar_idx):
        kd.insert(Vector(jer_co[vi]), i)
    kd.balance()
    dcol = np.array([kd.find(Vector(p))[2] for p in pts])
    near_col = dcol < 0.015
    poke = sd > 0.0
    reg = {"arm_verts": int((poke & masks["arm"][sel]).sum()), "torso_verts": int((poke & masks["torso"][sel]).sum())}
    inside = ~poke
    gaps = -sd[inside & ~near_col]
    return {
        "torso_verts_tested": int(sel.sum()),
        "outside_jersey_total": int(poke.sum()),
        "outside_jersey_excl_open_edge": int((poke & ~near_col).sum()),
        "outside_near_open_edge_(<15mm)": int((poke & near_col).sum()),
        "outside_by_region": reg,
        "outside_torso_verts_bbox_m": ([body_co[sel][poke & masks["torso"][sel]].min(0).round(3).tolist(),
                                        body_co[sel][poke & masks["torso"][sel]].max(0).round(3).tolist()]
                                       if (poke & masks["torso"][sel]).any() else None),
        "gap_min_mm": float(gaps.min() * 1000) if len(gaps) else None,
        "gap_median_mm": float(np.median(gaps) * 1000) if len(gaps) else None,
        "gap_p5_mm": float(np.percentile(gaps, 5) * 1000) if len(gaps) else None,
    }


def collar_gap(jer_co, collar_idx, body_skin):
    pts = jer_co[collar_idx]
    pts = pts[pts[:, 2] > 1.42]
    _, _, sd, _ = body_skin.query(pts)
    return {"collar_edge_verts": int(len(pts)), "collar_gap_min_mm": float(sd.min() * 1000),
            "collar_gap_median_mm": float(np.median(sd) * 1000), "collar_gap_max_mm": float(sd.max() * 1000)}


def hem_metrics(jer_co, n_outer, centre_xy):
    o = jer_co[:n_outer]
    low = o[o[:, 2] < o[:, 2].min() + 0.06]
    ang = np.degrees(np.arctan2(low[:, 1] - centre_xy[1], low[:, 0] - centre_xy[0]))
    res = {}
    for name, a0 in (("front", -90.0), ("back", 90.0), ("left_+x", 0.0), ("right_-x", 180.0)):
        d = np.abs((ang - a0 + 180.0) % 360.0 - 180.0)
        w = low[d < 15.0]
        res[name] = float(np.mean(np.sort(w[:, 2])[: max(3, len(w) // 20)])) if len(w) else None
    vals = [v for v in res.values() if v is not None]
    res["spread_cm"] = float((max(vals) - min(vals)) * 100)
    return res


def sleeve_end_metrics(jer_co, sleeve_idx, arm):
    """Sleeve end = top 3 percent of arm-weighted shell vertices by distance along the upper arm (shoulder joint -> elbow)."""
    res = {}
    for side, sg in (("l", 1.0), ("r", -1.0)):
        idx = sleeve_idx[sg * jer_co[sleeve_idx, 0] > 0]
        sj = np.array(arm.matrix_world @ arm.pose.bones[f"upperarm_{side}"].head)
        el = np.array(arm.matrix_world @ arm.pose.bones[f"lowerarm_{side}"].head)
        ax = el - sj
        t = (jer_co[idx] - sj) @ ax / np.dot(ax, ax)
        end = idx[t >= np.percentile(t, 97)]
        c = jer_co[end].mean(0)
        res[side] = {"end_centroid_m": c.tolist(), "end_z_m": float(c[2]),
                     "fraction_of_upper_arm_from_shoulder_joint": float(t[t >= np.percentile(t, 97)].mean())}
    return res


def level_hem(co, centre_xy, hem_z, band=0.12, nb=36):
    """Make the hem rim level at hem_z: shift each vertex vertically by (hem_z - rim height at its angle), fading out
    over `band` metres above the rim. Rim height per angle = lowest 1 percent of vertices in that angular bin."""
    ang = np.arctan2(co[:, 1] - centre_xy[1], co[:, 0] - centre_xy[0])
    edges = np.linspace(-math.pi, math.pi, nb + 1)
    centres = 0.5 * (edges[:-1] + edges[1:])
    low = co[:, 2] < co[:, 2].min() + 0.08
    prof = np.full(nb, np.nan)
    for i in range(nb):
        sel = low & (ang >= edges[i]) & (ang < edges[i + 1])
        if sel.any():
            prof[i] = np.percentile(co[sel, 2], 1.0)
    idx = np.arange(nb)
    good = ~np.isnan(prof)
    prof = np.interp(idx, idx[good], prof[good], period=nb)
    prof = (np.roll(prof, 1) + 2 * prof + np.roll(prof, -1)) / 4.0
    h = np.interp(ang, np.concatenate([[centres[-1] - 2 * math.pi], centres, [centres[0] + 2 * math.pi]]),
                  np.concatenate([[prof[-1]], prof, [prof[0]]]))
    shift = (hem_z - h) * (1.0 - smoothstep((co[:, 2] - h) / band))
    out = co.copy()
    out[:, 2] += shift
    return out


def winding_metrics(jer_co, jer_tris, body_skin, groups=None):
    a, b, c = jer_co[jer_tris[:, 0]], jer_co[jer_tris[:, 1]], jer_co[jer_tris[:, 2]]
    n = np.cross(b - a, c - a)
    n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)
    cen = (a + b + c) / 3.0
    q, nb_, sd, _ = body_skin.query(cen)
    near = (sd > 0.0) & (sd < 0.04)      # cloth lying on the outside of the skin, within 4 cm
    bad = (np.einsum("ij,ij->i", n, nb_) < 0) & near
    by_group = {}
    for gname, gmask in (groups or {}).items():
        by_group[gname] = {"tris": int(gmask.sum()), "into_body": int((bad & gmask).sum())}
    return {"by_group": by_group, "tris_total": int(len(jer_tris)), "tris_on_skin_within_4cm": int(near.sum()),
            "tris_normal_into_body": int(bad.sum()),
            "pct_into_body_of_near": float(100.0 * bad.sum() / max(near.sum(), 1)),
            "pct_into_body_of_all": float(100.0 * bad.sum() / len(jer_tris))}


def self_intersections(jer_co, jer_tris, n_outer):
    """Non-adjacent intersecting triangle pairs within the outer shell (trims sit on the shell and are excluded)."""
    jer_tris = jer_tris[jer_tris.max(1) < n_outer]
    bvh = bvh_from(jer_co, jer_tris)
    pairs = bvh.overlap(bvh)
    cnt = 0
    for i, j in pairs:
        if i < j and not (set(jer_tris[i]) & set(jer_tris[j])):
            cnt += 1
    return {"self_intersecting_tri_pairs_(non-adjacent)": cnt}


# ----------------------------------------------------------------------------------------------
# export
# ----------------------------------------------------------------------------------------------
def export_test_fbx(body, jersey, arm, out_fbx, materials=None):
    """Scale the metre-scale body and jersey to cm (as the pipeline does), parent to the cm armature, export FBX."""
    bpy.ops.object.mode_set(mode="OBJECT") if bpy.context.object and bpy.context.object.mode != "OBJECT" else None
    reset_pose(arm)
    for o in (body, jersey):
        for m in list(o.modifiers):
            if m.type == "ARMATURE":
                o.modifiers.remove(m)
        o.parent = None
        bpy.ops.object.select_all(action="DESELECT")
        o.select_set(True)
        bpy.context.view_layer.objects.active = o
        o.scale = (100.0, 100.0, 100.0)
        bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    arm.scale = (1.0, 1.0, 1.0)
    bpy.context.view_layer.update()
    for o in (body, jersey):
        mod = o.modifiers.new("Armature", "ARMATURE")
        mod.object = arm
        o.parent = arm
    bpy.ops.object.select_all(action="DESELECT")
    for o in (arm, body, jersey):
        o.select_set(True)
    bpy.context.view_layer.objects.active = arm
    bpy.ops.export_scene.fbx(
        filepath=str(out_fbx), use_selection=True, object_types={"ARMATURE", "MESH"},
        axis_forward="-Y", axis_up="Z", global_scale=1.0, apply_scale_options="FBX_SCALE_ALL",
        mesh_smooth_type="FACE", add_leaf_bones=False, primary_bone_axis="Y", secondary_bone_axis="X",
        armature_nodetype="NULL")


# ==============================================================================================
# Shorts (Style3D "khaki short-sleeved shorts sports suit", millimetres, thick-slab panels)
# Added for the standalone shorts fit. Pieces: four leg panels (front/back per leg), the waistband ring, and the two
# back yokes that close the gap between the back panels and the band. Everything is resampled to a single outer
# sheet, seam-welded, warped to the body in bind pose, pushed off the skin and rigged by weight transfer.
# ==============================================================================================
SHORTS_PANELS = ("Object_10", "Object_12", "Object_11", "Object_14")
SHORTS_YOKES = ("Object_9", "Object_15")
SHORTS_BAND = "Object_13"
SHORTS_KEEP = SHORTS_PANELS + SHORTS_YOKES + (SHORTS_BAND,)
SHORTS_SIDE = {"Object_10": "L", "Object_12": "L", "Object_9": "L", "Object_11": "R", "Object_14": "R",
               "Object_15": "R", "Object_13": "W"}


def import_shorts_glb(glb_path, keep=SHORTS_KEEP):
    """Blender glTF importer; import_garment_glb assumes centimetres, the shorts file is millimetres, so rescale by 0.1."""
    parts = import_garment_glb(glb_path, keep=keep)
    for o in parts.values():
        o.data.transform(Matrix.Scale(0.1, 4))
        o.data.update()
    return parts


def mesh_arrays_uv(obj):
    """(co, tris, uv_per_corner) with uv shaped (m, 3, 2), world-space co."""
    co, tris = mesh_arrays(obj)
    me = obj.data
    lt = me.loop_triangles
    loops = np.empty(len(lt) * 3, dtype=np.int64)
    lt.foreach_get("loops", loops)
    loops = loops.reshape(-1, 3)
    uv = np.empty(len(me.loops) * 2)
    me.uv_layers.active.data.foreach_get("uv", uv)
    return co, tris, uv.reshape(-1, 2)[loops]


def _face_components(ftri):
    """Connected-component label per face (faces connected when they share a vertex id)."""
    parent = {}

    def find(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b, c in ftri.tolist():
        ra, rb, rc = find(a), find(b), find(c)
        parent[rb] = ra
        parent[find(rc)] = find(ra)
    return np.array([find(a) for a in ftri[:, 0].tolist()])


def shorts_outer_sheet(obj, centre_xy, ring=False, pair_range=(0.0015, 0.007), ray_max=0.012):
    """Reduce a ~4 mm thick closed slab to its outer layer. A face belongs to the slab skin when a ray along its
    inverted normal hits the opposite layer 1.5-7 mm away (this drops the rim strip). The two layers then split into
    separate components; the outer one has the larger area-weighted outward (radial) normal sum. For the folded
    waistband ring (both layers form one component) outer faces are taken by the radial normal sign instead.
    Returns (co, tris, uv) with tris indexing co (unused verts are kept; stitch_shorts compacts)."""
    co, tris, uv = mesh_arrays_uv(obj)
    bvh = bvh_from(co, tris)
    a, b, c = co[tris[:, 0]], co[tris[:, 1]], co[tris[:, 2]]
    nn = np.cross(b - a, c - a)
    area = 0.5 * np.linalg.norm(nn, axis=1)
    n = nn / np.maximum(2 * area[:, None], 1e-15)
    cen = (a + b + c) / 3.0
    paired = np.zeros(len(tris), bool)
    for i in range(len(tris)):
        r = bvh.ray_cast(Vector(cen[i] - n[i] * 1e-4), Vector(-n[i]), ray_max)
        if r[0] is not None and pair_range[0] < r[3] < pair_range[1]:
            paired[i] = True
    rad = np.einsum("ij,ij->i", n[:, :2], cen[:, :2] - np.asarray(centre_xy))
    if ring:
        paired &= rad > 0
    _, vid = np.unique(np.round(co / 1e-5).astype(np.int64), axis=0, return_inverse=True)
    vid = vid.ravel()
    sel = np.nonzero(paired)[0]
    lab = _face_components(vid[tris[sel]])
    score = {}
    for l in np.unique(lab):
        m = lab == l
        score[l] = float(area[sel][m].sum() if ring else (rad * area)[sel][m].sum())
    pick = max(score, key=score.get)
    f = sel[lab == pick]
    return co, tris[f], uv[f]


def trim_overlaps(sheets, names, axis_xy, max_d=0.009, rim_clear=0.004, z_min=0.99):
    """Delete the hidden part of sheets that lie under another sheet (yoke or panel under the band, panel under a yoke):
    a face is removed when the nearest point on the other sheet is within max_d, is not near that sheet's rim (so seam
    rows survive) and lies farther from the body axis than the face itself. Only the band and yokes are hosts/guests."""
    wide = {"Object_9", "Object_15", "Object_13"}
    bvhs = [bvh_from(co, t) for co, t, _ in sheets]
    rims = []
    for co, t, _ in sheets:
        e = np.sort(np.vstack([t[:, [0, 1]], t[:, [1, 2]], t[:, [2, 0]]]), axis=1)
        u, c = np.unique(e, axis=0, return_counts=True)
        rims.append(co[np.unique(u[c == 1])])
    keep = [np.ones(len(sh[1]), bool) for sh in sheets]
    ax = np.asarray(axis_xy)
    for xi, (co, t, _) in enumerate(sheets):
        cen = co[t].mean(1)
        for yi in range(len(sheets)):
            if xi == yi or not (names[xi] in wide or names[yi] in wide):
                continue
            for f in np.nonzero(keep[xi] & (cen[:, 2] > z_min))[0]:
                loc, _, _, dist = bvhs[yi].find_nearest(Vector(cen[f]), max_d)
                if loc is None:
                    continue
                q = np.array(loc)
                if np.linalg.norm(rims[yi] - q, axis=1).min() < rim_clear:
                    continue
                if np.linalg.norm(cen[f, :2] - ax) < np.linalg.norm(q[:2] - ax) - 0.0005:
                    keep[xi][f] = False
    rep = {names[i]: int((~k).sum()) for i, k in enumerate(keep)}
    return [(co, t[k], uv[k]) for (co, t, uv), k in zip(sheets, keep)], rep


def stitch_shorts(sheets, names, tol=0.0055, same_piece_hops=6, tol_wide=0.009):
    """Join outer sheets into one mesh and weld their rims: rim vertices of different sheets closer than tol are
    clustered (union-find) and merged to the cluster centroid. Degenerate and duplicate triangles are dropped.
    sheets: list of (co, tris, uv). Returns dict(co, tris, uv, piece, info)."""
    co_l, tri_l, uv_l, pc_l = [], [], [], []
    off = 0
    for pi, (co, tris, uv) in enumerate(sheets):
        used = np.unique(tris)
        remap = -np.ones(len(co), dtype=np.int64)
        remap[used] = np.arange(len(used)) + off
        co_l.append(co[used])
        tri_l.append(remap[tris])
        uv_l.append(uv)
        pc_l.append(np.full(len(used), pi))
        off += len(used)
    co, tris, uv, pc = np.vstack(co_l), np.vstack(tri_l), np.vstack(uv_l), np.concatenate(pc_l)
    e = np.sort(np.vstack([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]]), axis=1)
    u, cnt = np.unique(e, axis=0, return_counts=True)
    rim = np.unique(u[cnt == 1])
    R = co[rim]
    d = np.linalg.norm(R[:, None, :] - R[None, :, :], axis=2)
    same_piece = pc[rim][:, None] == pc[rim][None, :]
    wide = np.array([names[int(p)] in ("Object_9", "Object_15", "Object_13") for p in pc[rim]])
    tolm = np.where(wide[:, None] | wide[None, :], tol_wide, tol)   # band/yoke seams were trimmed, so they gap more
    close = (d < tolm) & ~same_piece
    # rim vertices of one sheet that meet (the two ends of the waistband ring): allowed when they are not neighbours
    # along the same rim chain (more than same_piece_hops edges apart)
    be = u[cnt == 1]
    pos = {int(v): k for k, v in enumerate(rim)}
    nbr = {}
    for a_, b_ in be.tolist():
        nbr.setdefault(pos[a_], set()).add(pos[b_])
        nbr.setdefault(pos[b_], set()).add(pos[a_])
    for i, j in zip(*np.nonzero(np.triu((d < tol) & same_piece, 1))):
        seen, front = {int(i)}, {int(i)}
        for _ in range(same_piece_hops):
            front = {m for f_ in front for m in nbr.get(f_, ()) if m not in seen}
            seen |= front
        if int(j) not in seen:
            close[i, j] = True
    parent = np.arange(len(rim))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i, j in zip(*np.nonzero(np.triu(close, 1))):
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[rj] = ri
    root = np.array([find(i) for i in range(len(rim))])
    vmap = np.arange(len(co))
    newco = co.copy()
    clusters = {}
    for k, r in enumerate(root):
        clusters.setdefault(int(r), []).append(k)
    lr_z, multi, wpts = [], 0, []
    for r, mem in clusters.items():
        if len(mem) < 2:
            continue
        multi += 1
        gv = rim[mem]
        newco[rim[r]] = co[gv].mean(0)
        wpts.append(newco[rim[r]].copy())
        vmap[gv] = rim[r]
        sides = {SHORTS_SIDE[names[int(pc[g])]] for g in gv}
        if "L" in sides and "R" in sides:
            lr_z.append(float(newco[rim[r]][2]))
    t2 = vmap[tris]
    ok = (t2[:, 0] != t2[:, 1]) & (t2[:, 1] != t2[:, 2]) & (t2[:, 0] != t2[:, 2])
    key = np.sort(t2, axis=1)
    _, first = np.unique(key, axis=0, return_index=True)
    dup = np.ones(len(t2), bool)
    dup[first] = False
    ok &= ~dup
    t2, uv = t2[ok], uv[ok]
    used = np.unique(t2)
    rm = -np.ones(len(co), dtype=np.int64)
    rm[used] = np.arange(len(used))
    info = {"rim_verts": int(len(rim)), "weld_tol_mm": tol * 1000, "clusters_merged": multi,
            "tris_before": int(len(tris)), "tris_after": int(len(t2)),
            "left_right_clusters": len(lr_z), "left_right_z_range": [min(lr_z), max(lr_z)] if lr_z else None,
            "left_right_z_p5": float(np.percentile(lr_z, 5)) if lr_z else None}
    return {"co": newco[used], "tris": rm[t2], "uv": uv, "piece": pc[used], "info": info,
            "weld_pts": np.array(wpts)}


def shorts_object(co, tris, uv, name="Shorts"):
    me = bpy.data.meshes.new(name)
    me.from_pydata([tuple(v) for v in co], [], [tuple(int(i) for i in t) for t in tris])
    me.update()
    layer = me.uv_layers.new(name="UVMap")
    layer.data.foreach_set("uv", uv.reshape(-1).astype(np.float32))
    obj = bpy.data.objects.new(name, me)
    bpy.context.collection.objects.link(obj)
    return obj


def topology_report(co, tris):
    """Edge/loop statistics: boundary loops (count, edges, z range), non-manifold edges (>2 faces), degenerate tris."""
    e = np.sort(np.vstack([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]]), axis=1)
    u, cnt = np.unique(e, axis=0, return_counts=True)
    be = u[cnt == 1]
    parent = {}

    def find(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in be.tolist():
        parent[find(a)] = find(b)
    loops = {}
    for a, b in be.tolist():
        loops.setdefault(find(a), []).append((a, b))
    rep = []
    for _, es in loops.items():
        vs = np.unique(np.array(es).ravel())
        rep.append({"edges": len(es), "z_min": round(float(co[vs, 2].min()), 3), "z_max": round(float(co[vs, 2].max()), 3)})
    rep.sort(key=lambda r: -r["edges"])
    a, b, c = co[tris[:, 0]], co[tris[:, 1]], co[tris[:, 2]]
    ar = 0.5 * np.linalg.norm(np.cross(b - a, c - a), axis=1)
    return {"boundary_edges": int(len(be)), "boundary_loops": rep, "nonmanifold_edges_(>2_faces)": int((cnt > 2).sum()),
            "tris": int(len(tris)), "verts": int(len(np.unique(tris))), "degenerate_tris_(area<1e-9)": int((ar < 1e-9).sum())}


def fill_small_holes(obj, max_edges=12):
    """Fill boundary loops of at most max_edges edges (eyelet slits in the band)."""
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bedges = [e for e in bm.edges if e.is_boundary]
    seen, fill = set(), []
    for e in bedges:
        if e.index in seen:
            continue
        comp, st = [], [e]
        seen.add(e.index)
        while st:
            x = st.pop()
            comp.append(x)
            for v in x.verts:
                for g in v.link_edges:
                    if g.is_boundary and g.index not in seen:
                        seen.add(g.index)
                        st.append(g)
        if len(comp) <= max_edges:
            fill += comp
    n = 0
    if fill:
        r = bmesh.ops.holes_fill(bm, edges=fill, sides=max_edges)
        n = len(r["faces"])
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()
    return n


def drop_small_islands(obj, min_tris=300):
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    seen, kill = set(), []
    for f in bm.faces:
        if f.index in seen:
            continue
        st, comp = [f], []
        seen.add(f.index)
        while st:
            x = st.pop()
            comp.append(x)
            for ed in x.edges:
                for g in ed.link_faces:
                    if g.index not in seen:
                        seen.add(g.index)
                        st.append(g)
        if len(comp) < min_tris:
            kill += comp
    if kill:
        bmesh.ops.delete(bm, geom=kill, context="FACES")
    loose = [v for v in bm.verts if not v.link_faces]
    if loose:
        bmesh.ops.delete(bm, geom=loose, context="VERTS")
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()
    return len(kill)


def cut_below_z(obj, z):
    """Level cut: remove everything below the plane z (new boundary vertices lie exactly on the plane)."""
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    geom = bm.verts[:] + bm.edges[:] + bm.faces[:]
    bmesh.ops.bisect_plane(bm, geom=geom, plane_co=(0.0, 0.0, z), plane_no=(0.0, 0.0, 1.0), clear_inner=True,
                           clear_outer=False, dist=1e-7)
    loose = [v for v in bm.verts if not v.link_faces]
    if loose:
        bmesh.ops.delete(bm, geom=loose, context="VERTS")
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()


def shorts_vertical_map(z, zc_raw, zc_t, top_raw, top_t):
    """Piecewise-linear height map: crotch zc_raw -> zc_t, waistband top top_raw -> top_t, slope 1 below the crotch."""
    k = (top_t - zc_t) / (top_raw - zc_raw)
    return np.where(z >= zc_raw, zc_t + (z - zc_raw) * k, zc_t + (z - zc_raw))


def shorts_slice_scale(P, body_co, body_mask, z_lo, z_hi, ease_band, ease_loose, band_z0, sigma_bins=1.5, step=0.02):
    """Per-height x/y scale + shift of the garment about its slice box so the box matches the body slice box plus ease
    (ease_band at/above band_z0, ease_loose lower, smooth ramp). The whole slice (both legs together) is scaled, so
    seams stay welded and the legs keep their relative position. Returns (P_new, info)."""
    bins = np.arange(z_lo, z_hi + 1e-6, step)
    rows = []
    for zb in bins:
        gs = P[np.abs(P[:, 2] - zb) < 0.012]
        bs = body_co[body_mask & (np.abs(body_co[:, 2] - zb) < 0.012) & (np.abs(body_co[:, 0]) < 0.25)]
        if len(gs) < 20 or len(bs) < 20:
            rows.append([np.nan] * 6)
            continue
        gx0, gx1 = np.percentile(gs[:, 0], [0.5, 99.5])
        gy0, gy1 = np.percentile(gs[:, 1], [0.5, 99.5])
        rows.append([gx0, gx1, gy0, gy1, bs[:, 0].min(), bs[:, 0].max()] + [bs[:, 1].min(), bs[:, 1].max()])
    rows = [r if len(r) == 8 else [np.nan] * 8 for r in rows]
    A = np.array(rows)
    good = ~np.isnan(A[:, 0])
    A = np.stack([np.interp(bins, bins[good], A[good, k]) for k in range(8)], axis=1)
    gx0, gx1, gy0, gy1, bx0, bx1, by0, by1 = A.T
    w = smoothstep((band_z0 - bins) / 0.06)
    ease = ease_band + (ease_loose - ease_band) * w
    sx = (bx1 - bx0 + 2 * ease) / (gx1 - gx0)
    sy = (by1 - by0 + 2 * ease) / (gy1 - gy0)
    gxc, gyc, bxc, byc = 0.5 * (gx0 + gx1), 0.5 * (gy0 + gy1), 0.5 * (bx0 + bx1), 0.5 * (by0 + by1)
    sm = [gauss_smooth_1d(v, sigma_bins) for v in (sx, sy, gxc, gyc, bxc, byc)]
    sx, sy, gxc, gyc, bxc, byc = sm
    zq = np.clip(P[:, 2], bins[0], bins[-1])
    f = lambda v: np.interp(zq, bins, v)  # noqa: E731
    Q = P.copy()
    Q[:, 0] = f(bxc) + (P[:, 0] - f(gxc)) * f(sx)
    Q[:, 1] = f(byc) + (P[:, 1] - f(gyc)) * f(sy)
    return Q, {"z": bins.round(3).tolist(), "sx": sx.round(3).tolist(), "sy": sy.round(3).tolist(),
               "garment_x_width_m": (gx1 - gx0).round(3).tolist(), "body_x_width_m": (bx1 - bx0).round(3).tolist()}


def _band_step(need, n, w, vertical=False):
    """Displacement that changes the signed skin distance by `need`. With vertical=True (round 2, --band-step) the
    vertical part of the normal is removed in proportion to w (the band): moving along -n on a tapering torso would
    otherwise creep the band downwards. Default off (round 1 behaviour): the step is along n."""
    ne = n.copy()
    if vertical:
        ne[:, 2] *= (1.0 - w)
    k = need / np.maximum(np.einsum("ij,ij->i", n, ne), 0.5)
    return k[:, None] * ne


def shorts_push_field(P0, ea, eb, skin, min_gap, band_gap, min_gap_band, band_z0, ramp, iters=140, smooth_iters=3,
                      lam=0.5, tol=0.0004, hard_iters=60, log=None, band_step=False):
    """Smooth displacement field with two regimes. Below band_z0 - ramp: push out only (every vertex >= min_gap off the
    skin). At/above band_z0: pull in or push out to band_gap (snug waistband). In between they blend by a smoothstep.
    As in push_out_field the displacement, not the position, is smoothed so the designer's folds survive."""
    w = smoothstep((P0[:, 2] - (band_z0 - ramp)) / ramp)
    lo = min_gap_band + (min_gap - min_gap_band) * (1.0 - w)
    D = np.zeros_like(P0)
    for it in range(iters + hard_iters):
        q, n, sd, _ = skin.query(P0 + D)
        need = w * (band_gap - sd) + (1.0 - w) * np.maximum(0.0, lo - sd)
        worst = float(np.abs(need).max())
        if log is not None:
            log.append((it, round(worst, 5), int((np.abs(need) > tol).sum())))
        if worst < tol:
            break
        D = D + _band_step(need, n, w, vertical=band_step)
        D = laplace_smooth(D, ea, eb, smooth_iters if it < iters else 1, lam if it < iters else 0.3)
        D[:, 2] *= (1.0 - w)           # the waistband never slides vertically along the body's taper
    for it in range(40):   # polish: nudge only the vertices still closer than their minimum gap, no smoothing
        q, n, sd, _ = skin.query(P0 + D)
        viol = sd < lo - 0.0002
        if not viol.any():
            break
        D[viol] += _band_step(lo - sd, n, w, vertical=band_step)[viol]
    return D


def inside_by_parity(co, tris, pts, ndirs=8, max_hits=8):
    """Horizontal ray-parity inside test. Every horizontal slice of the shorts is a set of closed loops (one around both
    legs above the crotch, one per leg below), so a point inside the cloth crosses an odd number of sheets along a
    horizontal ray. A point counts as inside when at least 5 of ndirs rays agree. Returns (inside bool array, votes)."""
    bvh = bvh_from(co, tris)
    votes = np.zeros(len(pts), dtype=np.int64)
    for k in range(ndirs):
        a = 2.0 * math.pi * (k + 0.37) / ndirs
        d = Vector((math.cos(a), math.sin(a), 0.0))
        for i, p in enumerate(pts):
            o, hits = Vector(p), 0
            for _ in range(max_hits):
                r = bvh.ray_cast(o, d)
                if r[0] is None:
                    break
                hits += 1
                o = r[0] + d * 1e-5
            votes[i] += hits & 1
    return votes >= 5, votes


def shorts_poke_through(co, tris, body_co, body_tris, arm_mask, z_lo=0.66, z_hi=0.96, margin=0.005):
    """Body vertices outside the shorts (bind pose): nearest point on the garment + the garment's outward face normal.
    Garment tris must be wound outward. Returns counts and the closest inside gap."""
    q = SurfaceQuery(co, tris)
    sel = (body_co[:, 2] >= z_lo + margin) & (body_co[:, 2] <= z_hi) & ~arm_mask & (np.abs(body_co[:, 0]) < 0.25)
    pts = body_co[sel]
    _, _, sd, _ = q.query(pts)
    inside_p, _votes = inside_by_parity(co, tris, pts)
    outp = ~inside_p
    out = sd > 0.0
    res = {"body_verts_tested": int(sel.sum()), "outside_shorts_ray_parity": int(outp.sum()),
           "outside_shorts_nearest_normal_test": int(out.sum()),
           "nearest_normal_test_outside_with_abs_x_gt_5cm": int((out & (np.abs(pts[:, 0]) > 0.05)).sum()),
           "parity_outside_bbox_m": ([pts[outp].min(0).round(3).tolist(), pts[outp].max(0).round(3).tolist()]
                                     if outp.any() else None),
           "outside_shorts": int(outp.sum()),
           "inside_gap_min_mm": float(-sd[~out].max() * 1000) if (~out).any() else None}
    if out.any():
        zb = np.histogram(pts[out][:, 2], bins=np.arange(z_lo, z_hi + 0.0201, 0.02))
        res["outside_by_z_2cm_bins"] = {f"{b:.2f}": int(c) for b, c in zip(zb[1][:-1], zb[0])}
        res["outside_sd_mm_p50_p90_max"] = [float(np.percentile(sd[out], p) * 1000) for p in (50, 90, 100)]
        res["outside_x_hist_5cm"] = {f"{b:.2f}": int(c) for b, c in zip(*(lambda h: (h[1][:-1], h[0]))(
            np.histogram(pts[out][:, 0], bins=np.arange(-0.25, 0.2501, 0.05))))}
        res["outside_y_p10_p50_p90"] = [float(np.percentile(pts[out][:, 1], p)) for p in (10, 50, 90)]
        res["outside_bbox_m"] = [pts[out].min(0).round(3).tolist(), pts[out].max(0).round(3).tolist()]
        res["outside_max_mm"] = float(sd[out].max() * 1000)
    return res


def shorts_band_gap(co, body_skin, z_lo=0.925, z_hi=0.98):
    """Signed distance (mm, + = outside skin) of garment vertices in the waistband height range."""
    sel = (co[:, 2] >= z_lo) & (co[:, 2] <= z_hi)
    _, _, sd, _ = body_skin.query(co[sel])
    return {"verts": int(sel.sum()), "gap_min_mm": float(sd.min() * 1000), "gap_median_mm": float(np.median(sd) * 1000),
            "gap_p95_mm": float(np.percentile(sd, 95) * 1000), "gap_max_mm": float(sd.max() * 1000)}


def shorts_hem_metrics(co, rim_idx, centre_xy=(0.0, -0.03)):
    z = co[rim_idx, 2]
    ang = np.degrees(np.arctan2(co[rim_idx, 1] - centre_xy[1], co[rim_idx, 0] - centre_xy[0]))
    res = {"rim_verts": int(len(rim_idx)), "z_min": float(z.min()), "z_max": float(z.max())}
    for name, a0 in (("front", -90.0), ("back", 90.0), ("left_+x", 0.0), ("right_-x", 180.0)):
        dd = np.abs((ang - a0 + 180.0) % 360.0 - 180.0)
        res[name] = float(z[dd < 25.0].mean()) if (dd < 25.0).any() else None
    vals = [v for k, v in res.items() if k in ("front", "back", "left_+x", "right_-x") and v is not None]
    res["spread_cm"] = float((max(vals) - min(vals)) * 100)
    return res


def fit_shorts_geometry(body, glb_path, arm=None, out_dir=None, uv_out=None, tag="shorts", stop_after=None,
                        hem_z=0.66, crotch_z=0.675, top_z=0.98, ease_loose=0.028, ease_band=0.004, band_z0=0.925,
                        min_gap=0.008, min_gap_band=0.003, band_gap=0.004, target_tris=8000, weld_tol=0.0055,
                        trim=False, wide_tol=False, band_step=False, seam_smooth=False):
    """Fit the Style3D shorts to `body` (already in bind pose, or pass `arm` to reset its pose) and return the fitted
    geometry in bind pose as (verts Nx3 float, tris Mx3 int, metrics dict). No weights, no export.
    Only the imported GLB parts and the temporary fit mesh are created and removed here; the body is not modified.
    If uv_out is a dict it receives uv_out["uv"], an (M,3,2) per-corner UV array aligned with tris (from the stitch UVs).
    out_dir (optional) receives the diagnostic npz files. stop_after='stitch' or 'stitch2' returns (None, None, M).
    Round-2 switches, all default off (round-1 behaviour): trim (trim_overlaps), wide_tol (9 mm band/yoke weld),
    band_step (vertical normal removal in the band), seam_smooth (4 Laplacian passes within 1.5 cm of the welds)."""
    if out_dir is not None:
        out_dir = Path(out_dir)
    mesh_ids_before = {c: set(getattr(bpy.data, c)) for c in ("meshes", "materials", "images")}
    M = {"params": dict(hem_z=hem_z, crotch_z=crotch_z, top_z=top_z, ease_loose=ease_loose, ease_band=ease_band,
                        band_z0=band_z0, min_gap=min_gap, min_gap_band=min_gap_band, band_gap=band_gap,
                        target_tris=target_tris, weld_tol=weld_tol, trim=trim, wide_tol=wide_tol,
                        band_step=band_step, seam_smooth=seam_smooth)}
    if arm is not None:
        reset_pose(arm)
    bind_co, body_tris0 = mesh_arrays(body, evaluated=True)
    body_tris = ensure_outward_normals(bind_co, body_tris0)
    Wb, names = body_group_weights(body)
    masks = region_masks(Wb, names)
    M["body"] = {"verts": len(bind_co), "winding_flipped": bool((body_tris != body_tris0).any())}

    # ---- pieces -> single outer sheets -> weld
    parts = import_shorts_glb(glb_path)
    raw = {k: mesh_arrays(o)[0] for k, o in parts.items()}
    cent = {}
    for s in "LRW":
        pts = np.vstack([raw[k] for k in parts if SHORTS_SIDE[k] == s])
        cent[s] = pts[:, :2].mean(0)
    order = [k for k in SHORTS_KEEP if k in parts]
    sheets = []
    for k in order:
        c = cent["W"] if k in SHORTS_YOKES or k == SHORTS_BAND else cent[SHORTS_SIDE[k]]
        sheets.append(shorts_outer_sheet(parts[k], c, ring=(k == SHORTS_BAND)))
    M["sheet_tris"] = {k: int(len(s[1])) for k, s in zip(order, sheets)}
    for o in list(parts.values()):
        bpy.data.objects.remove(o, do_unlink=True)
    if trim:
        sheets, M["overlap_tris_removed"] = trim_overlaps(sheets, order, cent["W"])
    else:
        M["overlap_tris_removed"] = 0
    st = stitch_shorts(sheets, order, tol=weld_tol, tol_wide=(0.009 if wide_tol else weld_tol))
    M["stitch"] = st["info"]
    M["stitch_topology"] = topology_report(st["co"], st["tris"])
    if stop_after == "stitch":
        if out_dir is not None:
            np.savez(out_dir / "stitch_debug.npz", co=st["co"], tris=st["tris"], piece=st["piece"])
        return None, None, M
    sh = shorts_object(st["co"], st["tris"], st["uv"])
    sh.data.materials.append(bpy.data.materials.new("KitCloth"))
    M["holes_filled_tris"] = fill_small_holes(sh)
    if stop_after == "stitch2":
        co2, t2_ = mesh_arrays(sh)
        if out_dir is not None:
            np.savez(out_dir / "stitch_debug.npz", co=co2, tris=t2_, piece=np.zeros(len(co2)))
        M["stitch_topology_after_fill"] = topology_report(co2, t2_)
        bpy.data.objects.remove(sh, do_unlink=True)
        return None, None, M
    # ---- raw frame: lift crotch/top to body heights, then cut level
    co = np.array([v.co[:] for v in sh.data.vertices])
    zc_raw = st["info"]["left_right_z_p5"]
    top_raw = float(co[:, 2].max())
    M["raw"] = {"crotch_z_raw": zc_raw, "top_z_raw": top_raw}
    co[:, 2] = shorts_vertical_map(co[:, 2], zc_raw, crotch_z, top_raw, top_z)
    set_vertices(sh, co)
    cut_below_z(sh, hem_z)
    M["dropped_island_tris"] = drop_small_islands(sh, 300)
    M["cut"] = {"tris_after_cut": tri_count(sh)}
    M["decimate"] = decimate_to(sh, target_tris)
    sh.data.update()
    P, jt = mesh_arrays(sh)
    jt = jt.copy()
    # outward winding (centre line through the body axis)
    sgn = outward_sign(P, jt, (0.0, -0.03))
    M["normals_flipped"] = sgn < 0
    if sgn < 0:
        flip_normals(sh)
        P, jt = mesh_arrays(sh)
    ea, eb = vertex_adjacency(sh)
    arm_mask = masks["arm"]
    skin_tris = body_tris[~arm_mask[body_tris].any(1)]
    skin = SurfaceQuery(bind_co, skin_tris)
    body_mask = (~arm_mask) & (bind_co[:, 2] < 1.1)
    # ---- slice-wise scale to the body
    wp = st["weld_pts"].copy()
    wp[:, 2] = shorts_vertical_map(wp[:, 2], zc_raw, crotch_z, top_raw, top_z)
    dmin = np.full(len(P), 9.0)
    for i0 in range(0, len(wp), 64):
        dmin = np.minimum(dmin, np.linalg.norm(P[:, None, :] - wp[None, i0:i0 + 64, :], axis=2).min(1))
    seam_band = dmin < 0.015
    M["seam_band_verts"] = int(seam_band.sum())
    P1, sinfo = shorts_slice_scale(P, bind_co, body_mask, hem_z, top_z, ease_band, ease_loose, band_z0)
    M["slice_scale"] = sinfo
    if seam_smooth:
        P1 = laplace_smooth(P1, ea, eb, 4, 0.5, fixed=~seam_band)   # 1.5 cm either side of every welded seam
    log = []
    D = shorts_push_field(P1, ea, eb, skin, min_gap, band_gap, min_gap_band, band_z0, 0.05, log=log,
                          band_step=band_step)
    M["push"] = {"log_last": log[-3:], "max_disp_cm": float(np.linalg.norm(D, axis=1).max() * 100)}
    Pf = P1 + D
    if out_dir is not None:
        np.savez(out_dir / f"dbg_{tag}.npz", P=P, P1=P1, D=D, tris=jt, seam=seam_band)
    # level hem: boundary vertices at the cut stay on the plane, neighbours relax
    bnd = boundary_vertices(sh)
    rim = bnd[np.abs(P[bnd, 2] - hem_z) < 0.004]
    Pf[rim, 2] = hem_z
    # second pass in case levelling or smoothing left a violation
    q, n, sd, _ = skin.query(Pf)
    viol = (sd < 0.002) & (Pf[:, 2] < band_z0)
    if viol.any():
        Pf[viol] += (np.maximum(0.0, min_gap - sd[viol]))[:, None] * n[viol]
        Pf[rim, 2] = hem_z
    set_vertices(sh, Pf)
    try:
        sh.data.shade_smooth()
    except Exception:
        sh.data.polygons.foreach_set("use_smooth", [True] * len(sh.data.polygons))
        sh.data.update()
    # ---- metrics
    co_f, tr_f = mesh_arrays(sh)
    M["tris_total"] = int(len(tr_f))
    M["topology"] = topology_report(co_f, tr_f)
    M["poke_through"] = shorts_poke_through(co_f, tr_f, bind_co, body_tris, arm_mask, z_lo=hem_z)
    shr = co_f.copy()
    shr[:, :2] = np.array([0.0, -0.03]) + (shr[:, :2] - np.array([0.0, -0.03])) * 0.9
    M["poke_through_validation_shrunk_0.9"] = shorts_poke_through(shr, tr_f, bind_co, body_tris, arm_mask, z_lo=hem_z)
    M["waistband_gap"] = shorts_band_gap(co_f, skin)
    M["waistband_gap_top_edge_z_range"] = [float(co_f[:, 2].max())]
    bnd = boundary_vertices(sh)
    rim = bnd[np.abs(co_f[bnd, 2] - hem_z) < 0.004]
    M["hem"] = shorts_hem_metrics(co_f, rim)
    sel = co_f[:, 2] >= band_z0
    _, _, sdall, _ = skin.query(co_f)
    M["gap_all_mm"] = {"min": float(sdall.min() * 1000), "p5": float(np.percentile(sdall, 5) * 1000),
                       "median": float(np.median(sdall) * 1000), "below_5mm_count": int((sdall < 0.005).sum()),
                       "min_below_band": float(sdall[~sel].min() * 1000)}
    low = co_f[:, 2] < band_z0 - 0.05
    M["gap_below_z_0.875_mm"] = {"verts": int(low.sum()), "min": float(sdall[low].min() * 1000),
                                 "p5": float(np.percentile(sdall[low], 5) * 1000),
                                 "median": float(np.median(sdall[low]) * 1000),
                                 "p95": float(np.percentile(sdall[low], 95) * 1000)}
    M["self_intersections"] = self_intersections(co_f, tr_f, len(co_f))
    _bv = bvh_from(co_f, tr_f)
    _zs = [float(co_f[tr_f[i]][:, 2].mean()) for i, j in _bv.overlap(_bv) if i < j and not (set(tr_f[i]) & set(tr_f[j]))]
    M["self_intersection_z_hist_2cm"] = {f"{b:.2f}": int(c) for b, c in zip(*(lambda h: (h[1][:-1], h[0]))(
        np.histogram(_zs, bins=np.arange(hem_z, top_z + 0.0201, 0.02))))} if _zs else {}
    M["left_right_gap_mm_at_hem"] = None
    verts_out = np.array([v.co[:] for v in sh.data.vertices], dtype=float)
    tris_out = np.array([list(p.vertices) for p in sh.data.polygons], dtype=int)
    if uv_out is not None:
        if any(len(p.vertices) != 3 for p in sh.data.polygons):
            raise RuntimeError("fit_shorts_geometry: final shorts mesh is not all triangles")
        uvl = sh.data.uv_layers[0].data
        uv_out["uv"] = np.array([[uvl[l].uv[:] for l in p.loop_indices] for p in sh.data.polygons], dtype=float)
    mesh = sh.data
    bpy.data.objects.remove(sh, do_unlink=True)
    bpy.data.meshes.remove(mesh)
    # drop the imported GLB materials/images/meshes that nothing references any more
    for c in ("meshes", "materials", "images"):
        for b in list(getattr(bpy.data, c)):
            if b not in mesh_ids_before[c] and b.users == 0:
                getattr(bpy.data, c).remove(b)
    return verts_out, tris_out, M


def fit_shorts(glb_path, out_dir, variant="male_bt2", tag="shorts", hem_z=0.66, crotch_z=0.675, top_z=0.98,
               ease_loose=0.028, ease_band=0.004, band_z0=0.925, min_gap=0.008, min_gap_band=0.003, band_gap=0.004,
               target_tris=8000, weld_tol=0.0055, stop_after=None, trim=False, wide_tol=False, band_step=False,
               seam_smooth=False):
    """Standalone fit of the Style3D shorts to one body in bind pose; writes <out_dir>/<variant>_artist_shorts_<tag>.fbx
    and metrics_<tag>.json. Returns the metrics dict. stop_after='stitch' stops after welding (diagnostics).
    Builds the body with build_body_and_rig, fits it with fit_shorts_geometry, then adds weights and exports."""
    out_dir = Path(out_dir)
    rig = build_body_and_rig(variant)
    body, arm = rig["body"], rig["arm"]
    uv_out = {}
    verts, tris, M = fit_shorts_geometry(
        body, glb_path, arm=arm, out_dir=out_dir, uv_out=uv_out, tag=tag, stop_after=stop_after,
        hem_z=hem_z, crotch_z=crotch_z, top_z=top_z, ease_loose=ease_loose, ease_band=ease_band, band_z0=band_z0,
        min_gap=min_gap, min_gap_band=min_gap_band, band_gap=band_gap, target_tris=target_tris, weld_tol=weld_tol,
        trim=trim, wide_tol=wide_tol, band_step=band_step, seam_smooth=seam_smooth)
    if verts is None:
        return M
    bind_co, body_tris0 = mesh_arrays(body, evaluated=True)
    body_tris = ensure_outward_normals(bind_co, body_tris0)
    Wb, names = body_group_weights(body)
    masks = region_masks(Wb, names)
    skin = SurfaceQuery(bind_co, body_tris[~masks["arm"][body_tris].any(1)])
    sh = shorts_object(verts, tris, uv_out["uv"])
    sh.data.materials.append(bpy.data.materials.new("KitCloth"))
    try:
        sh.data.shade_smooth()
    except Exception:
        sh.data.polygons.foreach_set("use_smooth", [True] * len(sh.data.polygons))
        sh.data.update()
    ea, eb = vertex_adjacency(sh)
    Wg = transfer_weights(skin, Wb, verts, ea, eb, names)
    write_weights(sh, Wg, names)
    mod = sh.modifiers.new("Armature", "ARMATURE")
    mod.object = arm
    fbx = out_dir / f"{variant}_artist_shorts_{tag}.fbx"
    export_test_fbx(body, sh, arm, str(fbx))
    M["fbx"] = str(fbx)
    (out_dir / f"metrics_{tag}.json").write_text(
        json.dumps(M, indent=1, default=lambda o: o.tolist() if hasattr(o, "tolist") else str(o)), encoding="utf-8")
    return M


def _tag_free_tee_panels(outer_obj, trim_obj):
    """Assign material indices (0=front, 1=back, 2=sleeve_l, 3=sleeve_r, 4=collar) from artist UVs & 3D geometry."""
    panel_names = ("front", "back", "sleeve_l", "sleeve_r", "collar")
    for obj in (outer_obj, trim_obj):
        obj.data.materials.clear()
        for pname in panel_names:
            obj.data.materials.append(bpy.data.materials.get(pname) or bpy.data.materials.new(pname))

    # Tag outer_obj: sleeves by artist UV islands, torso front/back by 3D Y (<0 is front in Blender)
    uv_outer = outer_obj.data.uv_layers[0].data
    for p in outer_obj.data.polygons:
        us = [uv_outer[li].uv[0] for li in p.loop_indices]
        vs = [uv_outer[li].uv[1] for li in p.loop_indices]
        um = sum(us) / len(us)
        vm = sum(vs) / len(vs)
        c = p.center
        if um > 0.65 and (vm < 0.30 or vm > 0.70):
            p.material_index = 2  # sleeve_l
        elif um < 0.25 and (vm < 0.30 or vm > 0.70):
            p.material_index = 3  # sleeve_r
        elif c.y < 0.0:
            p.material_index = 0  # front
        else:
            p.material_index = 1  # back

    # Tag trim_obj (collar & cuff ribs) using local bounds
    for p in trim_obj.data.polygons:
        c = p.center
        if c.z > 1.50:
            p.material_index = 4  # collar
        elif c.x > 0.12:
            p.material_index = 2  # sleeve_l cuff
        elif c.x < -0.12:
            p.material_index = 3  # sleeve_r cuff
        else:
            p.material_index = 4


def _map_free_tee_sortitoutsi_uvs(obj, tris_arr, neck_xy):
    """Map each preserved artist panel symmetrically from 3D coordinates onto the Sortitoutsi 1024x1024 kit atlas."""
    verts = np.array([v.co[:] for v in obj.data.vertices], dtype=float)
    n_polys = len(obj.data.polygons)
    cx = float(neck_xy[0])

    torso_verts = verts[[vi for p in obj.data.polygons if p.material_index in (0, 1) for vi in p.vertices]]
    front_hw = max(float(np.percentile(np.abs(torso_verts[:, 0] - cx), 99)) if len(torso_verts) else 0.21, 0.19)
    z_hem = float(verts[:, 2].min())
    z_top = float(np.percentile(verts[:, 2], 99.5))
    z_span = max(z_top - z_hem, 0.20)

    sleeve_stats: dict[int, tuple[float, float, float, float]] = {}
    for pid in (2, 3):
        sv = verts[[vi for p in obj.data.polygons if p.material_index == pid for vi in p.vertices]]
        if len(sv):
            ax = np.abs(sv[:, 0])
            sleeve_stats[pid] = (
                float(np.percentile(ax, 5)),
                float(np.percentile(ax, 99)),
                float(sv[:, 1].mean()),
                float(sv[:, 2].mean()),
            )
        else:
            sleeve_stats[pid] = (0.17, 0.28, 0.0, 1.40)

    collar_zs = [verts[vi, 2] for p in obj.data.polygons if p.material_index == 4 for vi in p.vertices]
    cz_min = float(min(collar_zs)) if collar_zs else 1.45
    cz_max = float(max(collar_zs)) if collar_zs else 1.50
    cz_span = max(cz_max - cz_min, 1e-4)

    out_uv = np.zeros((n_polys, 3, 2), dtype=float)

    def px_to_uv(px_x: float, px_y: float) -> tuple[float, float]:
        return px_x / 1024.0, 1.0 - px_y / 1024.0

    for pi, p in enumerate(obj.data.polygons):
        pid = p.material_index
        for ci, vi in enumerate(p.vertices):
            vx, vy, vz = float(verts[vi, 0]), float(verts[vi, 1]), float(verts[vi, 2])
            if pid == 0:  # front (-Y): centered at 512 px, +/-158 px across chest
                px_x = 512.0 + float(np.clip((vx - cx) / front_hw, -1.0, 1.0)) * 158.0
                px_y = 996.0 - float(np.clip((vz - z_hem) / z_span, 0.0, 1.0)) * (996.0 - 605.0)
                out_uv[pi, ci] = px_to_uv(px_x, px_y)
            elif pid == 1:  # back (+Y): centered at 512 px
                px_x = 512.0 - float(np.clip((vx - cx) / front_hw, -1.0, 1.0)) * 158.0
                px_y = 140.0 + float(np.clip((vz - z_hem) / z_span, 0.0, 1.0)) * (538.0 - 140.0)
                out_uv[pi, ci] = px_to_uv(px_x, px_y)
            elif pid in (2, 3):  # sleeves: shoulder -> cuff along x, stripes on top of shoulder (ang=0)
                x_sh, x_cuff, cy_s, cz_s = sleeve_stats[pid]
                t_arm = float(np.clip((abs(vx) - x_sh) / max(x_cuff - x_sh, 0.05), 0.0, 1.0))
                ang = math.atan2(vy - cy_s, vz - cz_s)
                px_y = 565.0 + (ang / math.pi) * 145.0
                if pid == 2:  # left (+X): 582 (shoulder) -> 770 (cuff)
                    px_x = 582.0 + t_arm * (770.0 - 582.0)
                else:  # right (-X): 442 (shoulder) -> 234 (cuff)
                    px_x = 442.0 - t_arm * (442.0 - 234.0)
                out_uv[pi, ci] = px_to_uv(px_x, px_y)
            else:  # collar ring around (512, 595), radius 43..53 px
                dx = vx - neck_xy[0]
                dy = vy - neck_xy[1]
                ang = math.atan2(-dy, dx)
                t_c = float(np.clip((vz - cz_min) / cz_span, 0.0, 1.0))
                rad = 53.0 - t_c * 10.0
                px_x = 512.0 + rad * math.cos(ang)
                px_y = 595.0 + rad * math.sin(ang)
                out_uv[pi, ci] = px_to_uv(px_x, px_y)
    return out_uv


def fit_artist_jersey_geometry(
    body,
    glb_path,
    neck_xy,
    neck_z,
    joints=None,
    shorts_obj=None,
    hem_z=0.885,
    ease_m=0.014,
    min_gap=0.005,
    outer_tris=10000,
    trim_tris=2000,
):
    """Fit `free_tee_design.glb` onto `body` in bind A-pose (swinging sleeves to match upper arms) and clear `shorts_obj`."""
    mesh_ids_before = {c: set(getattr(bpy.data, c)) for c in ("meshes", "materials", "images")}
    bind_co, body_tris0 = mesh_arrays(body, evaluated=True)
    body_tris = ensure_outward_normals(bind_co, body_tris0)
    Wb, names = body_group_weights(body)
    masks = region_masks(Wb, names)

    hand_forearm = masks.get("hand", np.zeros(len(bind_co), dtype=bool))
    for i, nm in enumerate(names):
        if "lowerarm" in nm or "hand" in nm:
            hand_forearm = hand_forearm | (Wb[:, i] > 0.25)
    skin_tris = body_tris[~hand_forearm[body_tris].any(1)]

    parts = import_garment_glb(glb_path, keep=("Object_2", "Object_5"))
    if "Object_2" not in parts or "Object_5" not in parts:
        raise RuntimeError(f"Expected Object_2 and Object_5 in {glb_path}, got {list(parts.keys())}")
    outer_obj = parts["Object_2"]
    trim_obj = parts["Object_5"]
    _tag_free_tee_panels(outer_obj, trim_obj)

    weld_vertices(outer_obj, 0.0003)
    decimate_to(outer_obj, outer_tris, delimit=("UV", "MATERIAL"))
    decimate_to(trim_obj, trim_tris, delimit=("UV", "MATERIAL"))
    for o in (outer_obj, trim_obj):
        co_o, tr_o = mesh_arrays(o)
        if outward_sign(co_o, tr_o, (0.0, 0.0)) < 0:
            flip_normals(o)

    n_outer = len(outer_obj.data.vertices)
    bpy.ops.object.select_all(action="DESELECT")
    outer_obj.select_set(True)
    trim_obj.select_set(True)
    bpy.context.view_layer.objects.active = outer_obj
    bpy.ops.object.join()
    jer = outer_obj

    G, jtris = mesh_arrays(jer)
    jtris = jtris.copy()

    torso_mask = (~masks["arm"]) & (~hand_forearm) & (bind_co[:, 2] >= hem_z - 0.08)

    arm_verts = G[:n_outer][np.abs(G[:n_outer, 0]) > 0.19]
    armhole_z_raw = float(arm_verts[:, 2].min()) if len(arm_verts) else 1.32
    sleeve_top_z = float(arm_verts[:, 2].max()) if len(arm_verts) else 1.56
    upper_mask = np.zeros(len(bind_co), dtype=bool)
    for i, nm in enumerate(names):
        if "upperarm" in nm:
            upper_mask = upper_mask | (Wb[:, i] > 0.35)
    elbow_z = float(bind_co[upper_mask, 2].min()) if upper_mask.any() else 1.24

    params = {
        "collar_dz": 0.0,
        "armhole_z_raw": armhole_z_raw,
        "hem_z": hem_z,
        "sleeve_top_z": sleeve_top_z,
        "sleeve_end_z": max(elbow_z + 0.03, 1.25),
        "sleeve_blend_x0": 0.16,
        "sleeve_blend_x1": 0.22,
        "ease_m": ease_m,
        "profile_sigma_bins": 2.0,
    }
    P1, _ = place_and_warp(G, n_outer, bind_co, torso_mask, neck_xy, neck_z, params)

    if joints and "upperarm_l" in joints and "upperarm_r" in joints:
        sh_x = 0.5 * (abs(float(joints["upperarm_l"][0])) + abs(float(joints["upperarm_r"][0])))
        sh_z = 0.5 * (float(joints["upperarm_l"][2]) + float(joints["upperarm_r"][2]))
    else:
        sh_x, sh_z = 0.185, 1.43

    # Raise boxy streetwear armhole up to athletic armpit height before A-pose sleeve rotation (moves shell + trims together)
    z_pit = sh_z - 0.11
    abs_x_p1 = np.abs(P1[:, 0])
    w_ah = (
        smoothstep((abs_x_p1 - (sh_x - 0.045)) / 0.045)
        * smoothstep((P1[:, 2] - 1.18) / 0.06)
        * (1.0 - smoothstep((P1[:, 2] - (sh_z - 0.02)) / 0.05))
    )
    if (w_ah > 0.01).any():
        P1[:, 2] += np.maximum(0.0, z_pit - P1[:, 2]) * w_ah * 0.90

    # Swing sleeves around each shoulder pivot to match the body's A-pose upperarm angle
    if joints and all(k in joints for k in ("upperarm_l", "lowerarm_l", "upperarm_r", "lowerarm_r")):
        axes = measure_sleeve_axes(P1[:n_outer], x_min=0.17, z_max=1.55)
        for side, sg in (("l", 1.0), ("r", -1.0)):
            sh = np.array(joints[f"upperarm_{side}"], dtype=float)
            el = np.array(joints[f"lowerarm_{side}"], dtype=float)
            arm_vec = el - sh
            arm_vec /= max(float(np.linalg.norm(arm_vec)), 1e-6)
            a_slv = math.radians(axes[side]["angle_from_vertical_deg"])
            slv_vec = np.array([sg * math.sin(a_slv), arm_vec[1], -math.cos(a_slv)], dtype=float)
            slv_vec /= max(float(np.linalg.norm(slv_vec)), 1e-6)
            q = Vector(slv_vec).rotation_difference(Vector(arm_vec))
            R = np.array(q.to_matrix(), dtype=float)
            # Blend rotation smoothly across the raised armhole/upper-arm (never the torso hem!)
            side_x = P1[:, 0] * sg
            w_rot = smoothstep((side_x - (sh_x - 0.04)) / 0.05) * smoothstep((P1[:, 2] - 1.24) / 0.06)
            rel = P1 - sh
            rot_p = sh + (rel @ R.T)
            P1 = P1 * (1.0 - w_rot[:, None]) + rot_p * w_rot[:, None]

    shell_tris = jtris[np.all(jtris < n_outer, axis=1)]
    e_outer = set()
    for a, b, c in shell_tris.tolist():
        for u, v in ((a, b), (b, c), (c, a)):
            e_outer.add((u, v) if u < v else (v, u))
    ea_o, eb_o = (np.array(sorted(e_outer), dtype=np.int32).T if e_outer else (np.zeros(0, dtype=np.int32), np.zeros(0, dtype=np.int32)))

    # Clear both bind-pose body skin AND fitted shorts waistband so nothing clips
    if shorts_obj is not None:
        sh_co, sh_tris = mesh_arrays(shorts_obj)
        comb_co = np.vstack([bind_co, sh_co.copy()])
        comb_tris = np.vstack([skin_tris, sh_tris.copy() + len(bind_co)])
        bind_guard = SurfaceQuery(comb_co, comb_tris)
    else:
        bind_guard = SurfaceQuery(bind_co, skin_tris)

    log = []
    D_outer = push_out_field(P1, n_outer, ea_o, eb_o, bind_guard, min_gap, iters=60, smooth_iters=4, lam=0.5, log=log, hard_iters=25)
    D_all = extend_to_trims(P1, n_outer, shell_tris, D_outer)
    Pf = P1 + D_all
    Pf = level_hem(Pf, (neck_xy[0], neck_xy[1]), hem_z, band=0.10)

    # Tailor oversized street-tee shoulder cap, armpit, and sleeves to an athletic fit (6 mm shoulder/armpit -> 9 mm cuff)
    skin_only = SurfaceQuery(bind_co, skin_tris)
    for _ in range(2):
        q_slv, n_slv, sd_slv, _ = skin_only.query(Pf[:n_outer])
        abs_x = np.abs(Pf[:n_outer, 0])
        z_v = Pf[:n_outer, 2]
        w_cap = smoothstep((abs_x - (sh_x - 0.065)) / 0.05) * smoothstep((z_v - (sh_z - 0.18)) / 0.07)
        w_arm = smoothstep((abs_x - (sh_x - 0.01)) / 0.035) * smoothstep((z_v - 1.16) / 0.06)
        w_slv = np.maximum(w_cap, w_arm)
        t_cuff = np.clip((abs_x - sh_x) / 0.11, 0.0, 1.0)
        max_gap_slv = 0.006 + 0.003 * t_cuff
        need_pull = (sd_slv > max_gap_slv) & (w_slv > 0.01)
        delta = np.zeros_like(Pf[:n_outer])
        if need_pull.any():
            target = q_slv[need_pull] + max_gap_slv[need_pull, None] * n_slv[need_pull]
            delta[need_pull] = (target - Pf[:n_outer][need_pull]) * w_slv[need_pull, None]
        D_pull = laplace_smooth(0.85 * delta, ea_o, eb_o, 2, 0.30)
        D_pull_all = extend_to_trims(Pf, n_outer, shell_tris, D_pull)
        Pf = Pf + D_pull_all
        _, n_slv2, sd_slv2, _ = skin_only.query(Pf[:n_outer])
        viol_slv = (w_slv > 0.05) & (sd_slv2 < min_gap)
        if viol_slv.any():
            Pf[:n_outer][viol_slv] += (min_gap - sd_slv2[viol_slv])[:, None] * n_slv2[viol_slv]
    _, n_trim, sd_trim, _ = skin_only.query(Pf[n_outer:])
    viol_trim = sd_trim < 0.0035
    if viol_trim.any():
        Pf[n_outer:][viol_trim] += (0.0035 - sd_trim[viol_trim])[:, None] * n_trim[viol_trim]

    _, n_f, sd_f, _ = bind_guard.query(Pf[:n_outer])
    req_gap = np.where(Pf[:n_outer, 2] < 0.98, 0.014, min_gap)
    viol = sd_f < req_gap
    if viol.any():
        n_push = n_f.copy()
        n_push[Pf[:n_outer, 2] < 0.98, 2] = 0.0
        Pf[:n_outer][viol] += (req_gap[viol] - sd_f[viol])[:, None] * n_push[viol]
    if shorts_obj is not None:
        # Guarantee zero shorts waistband poke-through by checking distance to shorts surface directly
        sh_co_q, sh_tr_q = mesh_arrays(shorts_obj)
        sh_q = SurfaceQuery(sh_co_q.copy(), sh_tr_q.copy())
        q_s, _, _, _ = sh_q.query(Pf[:n_outer])
        rad_dir = Pf[:n_outer].copy()
        rad_dir[:, 2] = 0.0
        rad_nrm = np.linalg.norm(rad_dir, axis=1, keepdims=True)
        rad_dir = rad_dir / np.maximum(rad_nrm, 1e-6)
        inward = np.einsum("ij,ij->i", Pf[:n_outer] - q_s, rad_dir) < 0.007
        need_sh = (Pf[:n_outer, 2] < 0.98) & inward
        if need_sh.any():
            push_amt = 0.007 - np.einsum("ij,ij->i", Pf[:n_outer][need_sh] - q_s[need_sh], rad_dir[need_sh])
            Pf[:n_outer][need_sh] += push_amt[:, None] * rad_dir[need_sh]
    Pf = level_hem(Pf, (neck_xy[0], neck_xy[1]), hem_z, band=0.06)
    Pf[:, 2] = np.maximum(Pf[:, 2], hem_z)

    set_vertices(jer, Pf)
    jer.data.polygons.foreach_set("use_smooth", [True] * len(jer.data.polygons))
    jer.data.update()

    loop_uvs = _map_free_tee_sortitoutsi_uvs(jer, jtris, neck_xy)
    verts_out = np.array([v.co[:] for v in jer.data.vertices], dtype=float)
    tris_out = np.array([list(p.vertices) for p in jer.data.polygons], dtype=int)
    _, _, sd_all, _ = bind_guard.query(verts_out[:n_outer])
    metrics = {
        "tris_total": int(len(tris_out)),
        "verts_total": int(len(verts_out)),
        "min_gap_mm": round(float(sd_all.min() * 1000.0), 2),
        "p5_gap_mm": round(float(np.percentile(sd_all, 5) * 1000.0), 2),
        "hem_z_min": round(float(verts_out[:, 2].min()), 4),
    }

    mesh = jer.data
    bpy.data.objects.remove(jer, do_unlink=True)
    bpy.data.meshes.remove(mesh)
    for c in ("meshes", "materials", "images"):
        for b in list(getattr(bpy.data, c)):
            if b not in mesh_ids_before[c] and b.users == 0:
                getattr(bpy.data, c).remove(b)
    return verts_out, tris_out, loop_uvs, metrics


def _main_shorts(argv):
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--garment", choices=["shorts"], required=True)
    ap.add_argument("--glb", default=str(REPO_ROOT / "downloads" / "khaki_short-sleeved_shorts_sports_suit.glb"))
    ap.add_argument("--out", default=str(REPO_ROOT / "recordings" / "ue5" / "qa_stage_b3_phase1" / "round7_shorts"))
    ap.add_argument("--variant", default="male_bt2")
    ap.add_argument("--tag", default="v1")
    ap.add_argument("--hem-z", type=float, default=0.66)
    ap.add_argument("--crotch-z", type=float, default=0.675)
    ap.add_argument("--top-z", type=float, default=0.98)
    ap.add_argument("--ease-loose", type=float, default=0.028)
    ap.add_argument("--tris", type=int, default=8000)
    ap.add_argument("--weld-tol", type=float, default=0.0055)
    ap.add_argument("--stop-after", default=None)
    ap.add_argument("--trim-overlaps", action="store_true", help="round 2: call trim_overlaps (default off)")
    ap.add_argument("--wide-tol", action="store_true", help="round 2: 9 mm weld tol for band/yoke seams (default off)")
    ap.add_argument("--band-step", action="store_true", help="round 2: vertical normal removal in _band_step (default off)")
    ap.add_argument("--seam-smooth", action="store_true", help="round 2: Laplacian smoothing near welds (default off)")
    a = ap.parse_args(argv)
    M = fit_shorts(a.glb, a.out, a.variant, a.tag, hem_z=a.hem_z, crotch_z=a.crotch_z, top_z=a.top_z,
                   ease_loose=a.ease_loose, target_tris=a.tris, weld_tol=a.weld_tol, stop_after=a.stop_after,
                   trim=a.trim_overlaps, wide_tol=a.wide_tol, band_step=a.band_step, seam_smooth=a.seam_smooth)
    print("[SHORTS]", json.dumps({k: v for k, v in M.items() if k not in ("slice_scale",)}, indent=1,
                                 default=lambda o: o.tolist() if hasattr(o, "tolist") else str(o)))


if __name__ == "__main__" and "--garment" in sys.argv:
    _main_shorts(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else [])
