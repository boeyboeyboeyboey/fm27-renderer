"""Generate UE 5.8 MetaHuman headless footballer meshes (full-body export, head cut off by weight) with a fitted
offset-shell kit (jersey with crew neckline + collar band, shorts, socks, boots) + 3 fallback hair caps.

Run via Blender 5.3 (arguments after `--`):
  "C:/Program Files/Blender Foundation/Blender 5.3/blender.exe" --background --factory-startup       --python src/ue5_gate3/prepare_stage_b3_player_meshes.py -- [--variants male_bt2|all|male_bt0,female_bt3,...]       [--out-dir DIR] [--hair]

Default builds all 10 (male/female x bt0..4) and refreshes the legacy SKM_FM27_Player_Male/Female.fbx
copies, so a no-arg run never leaves the set half-updated. `--variants male_bt2` builds a single variant. `--hair` also rebuilds the 3 fallback hair caps (implied by `all`).
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import shutil
import sys
import traceback

import bmesh
import bpy
import mathutils
from mathutils.bvhtree import BVHTree
from mathutils.interpolate import poly_3d_calc
import numpy as np

REPO_ROOT = Path(r"E:\Projects\fm27-renderer")
MANNY_REF_PATH = REPO_ROOT / "recordings" / "ue5" / "manny_ref_full.json"
ASSETS_DIR = REPO_ROOT / "downloads" / "stage_b_assets"
IN_FALLBACK_HEAD_FBX = ASSETS_DIR / "SM_FM27_FallbackHead.fbx"

OUT_MALE_FBX = ASSETS_DIR / "SKM_FM27_Player_Male.fbx"
OUT_FEMALE_FBX = ASSETS_DIR / "SKM_FM27_Player_Female.fbx"
OUT_HAIR_SHORT_FBX = ASSETS_DIR / "SM_FM27_Hair_Short.fbx"
OUT_HAIR_MEDIUM_FBX = ASSETS_DIR / "SM_FM27_Hair_Medium.fbx"
OUT_HAIR_LONG_FBX = ASSETS_DIR / "SM_FM27_Hair_Long.fbx"
OUT_REPORT_JSON = ASSETS_DIR / "stage_b3_mesh_report.json"

ATLAS_SIZE = 1024.0
ALL_VARIANTS = tuple(f"{g}_bt{bt}" for g in ("male", "female") for bt in range(5))
ARTIST_SHORTS_GLB = REPO_ROOT / "downloads" / "khaki_short-sleeved_shorts_sports_suit.glb"  # third-party, glTF importer only
ARTIST_JERSEY_GLB = REPO_ROOT / "downloads" / "free_tee_design.glb"  # third-party, glTF importer only
# Looseness 0.038 -> 0.020 (user, 2026-12-05: skirt look on female bodies). The artist's shorts part into two legs 24 cm above their hem.
# With the crotch at 0.66 only 4 cm of that was left and the shorts read as a skirt (25 Dec 2026).
ARTIST_SHORTS_FIT = dict(hem_z=0.62, crotch_z=0.79, ease_loose=0.020)
SHORTS_INNER_GAP_M = 0.009  # inner wall to thigh, so that the gap between the legs can be seen
SHORTS_MIDDLE_GAP_M = 0.003  # inner wall to the middle, where the thighs touch
ARTIST_SHORTS_LOOSE_MALE = 0.034  # men's match shorts stand clear of the thigh (plan approved 2026-12-16)
SHORTS_Z_BOT_GENERATED = 0.618


def px_to_uv(x_px: float, y_px: float) -> tuple[float, float]:
    return (x_px / ATLAS_SIZE, 1.0 - (y_px / ATLAS_SIZE))


def ue_cm_to_bl_m(v_cm: list[float]) -> mathutils.Vector:
    return mathutils.Vector((v_cm[0] / 100.0, -v_cm[1] / 100.0, v_cm[2] / 100.0))


def ue_cm_to_bl_cm(v_cm: list[float]) -> mathutils.Vector:
    return mathutils.Vector((v_cm[0], -v_cm[1], v_cm[2]))


def clamp01(x: float) -> float:
    return max(0.0, min(1.0, x))


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def ensure_material(name: str, rgba: tuple[float, float, float, float]) -> bpy.types.Material:
    mat = bpy.data.materials.get(name) or bpy.data.materials.new(name=name)
    mat.diffuse_color = rgba
    return mat


def assign_single_material(obj: bpy.types.Object, mat: bpy.types.Material) -> None:
    obj.data.materials.clear()
    obj.data.materials.append(mat)
    for f in obj.data.polygons:
        f.material_index = 0


def build_exact_manny_armature(bones_meta: list[dict]) -> bpy.types.Object:
    arm_data = bpy.data.armatures.new("SK_Mannequin_Arm")
    arm_obj = bpy.data.objects.new("Armature", arm_data)
    bpy.context.collection.objects.link(arm_obj)
    bpy.context.view_layer.objects.active = arm_obj
    bpy.ops.object.mode_set(mode="EDIT")

    s_mat = mathutils.Matrix(((1.0, 0.0, 0.0), (0.0, -1.0, 0.0), (0.0, 0.0, 1.0)))
    edit_bones: dict[str, bpy.types.EditBone] = {}

    for b in bones_meta:
        eb = arm_data.edit_bones.new(b["name"])
        head = ue_cm_to_bl_cm(b["cs_pos_cm"])
        qx, qy, qz, qw = b["cs_rot_xyzw"]
        r_ue = mathutils.Quaternion((qw, qx, qy, qz)).to_matrix()
        r_bl = s_mat @ r_ue @ s_mat
        eb.head = head
        eb.tail = head + r_bl.col[1] * 7.5
        eb.align_roll(r_bl.col[2])
        edit_bones[b["name"]] = eb

    for b in bones_meta:
        pname = b["parent_name"]
        if pname and pname in edit_bones:
            edit_bones[b["name"]].parent = edit_bones[pname]

    bpy.ops.object.mode_set(mode="OBJECT")
    return arm_obj


def remap_mh_weights_to_manny(
    mesh_obj: bpy.types.Object,
    rig_obj: bpy.types.Object,
    valid_bone_names: set[str],
) -> None:
    """Fold MetaHuman corrective/helper vertex groups up parent chain onto SK_Mannequin bones."""
    bone_parent_map: dict[str, str | None] = {}
    for b in rig_obj.data.bones:
        bone_parent_map[b.name] = b.parent.name if b.parent else None

    def resolve_manny_bone(src_name: str) -> str | None:
        cur: str | None = src_name
        seen = set()
        while cur and cur not in seen:
            if cur in valid_bone_names:
                return cur
            seen.add(cur)
            cur = bone_parent_map.get(cur)
        return "pelvis" if "pelvis" in valid_bone_names else None

    # Accumulate remapped weights per vertex cleanly
    remap_cache: dict[int, str] = {}
    for vg in mesh_obj.vertex_groups:
        target = resolve_manny_bone(vg.name)
        if target:
            remap_cache[vg.index] = target

    per_vert_weights: list[dict[str, float]] = []
    for v in mesh_obj.data.vertices:
        acc: dict[str, float] = {}
        for g in v.groups:
            if g.weight <= 1e-6:
                continue
            dst_name = remap_cache.get(g.group)
            if dst_name:
                acc[dst_name] = acc.get(dst_name, 0.0) + float(g.weight)
        per_vert_weights.append(acc)

    mesh_obj.vertex_groups.clear()
    new_vgs: dict[str, bpy.types.VertexGroup] = {}
    for bname in sorted(valid_bone_names):
        new_vgs[bname] = mesh_obj.vertex_groups.new(name=bname)

    for vi, acc in enumerate(per_vert_weights):
        total = sum(acc.values())
        if total <= 1e-6:
            # Fallback to nearest spine/pelvis
            new_vgs["pelvis"].add([vi], 1.0, "REPLACE")
            continue
        for bname, w in acc.items():
            new_vgs[bname].add([vi], w / total, "REPLACE")


def import_and_pose_metahuman(
    fbx_path: Path,
    mbones: dict[str, dict],
    valid_bone_names: set[str],
) -> tuple[bpy.types.Object, dict[str, mathutils.Vector]]:
    """Import raw MetaHuman body FBX, normalize to Manny scale in meters, align A-pose, and remap weights."""
    bpy.ops.import_scene.fbx(filepath=str(fbx_path))
    meshes = [o for o in bpy.context.selected_objects if o.type == "MESH"]
    arms = [o for o in bpy.context.selected_objects if o.type == "ARMATURE"]
    if not meshes or not arms:
        raise RuntimeError(f"Failed importing mesh/armature from {fbx_path}")
    mh_obj = meshes[0]
    rig_obj = arms[0]

    # Ensure UV layer name matches garments ("UVMap")
    if mh_obj.data.uv_layers:
        mh_obj.data.uv_layers[0].name = "UVMap"

    # Bake any parent Empty's 0.01 cm->m scale cleanly onto rig_obj and mh_obj
    bpy.ops.object.mode_set(mode="OBJECT")
    bpy.ops.object.select_all(action="DESELECT")
    for o in list(bpy.data.objects):
        if o.type == "EMPTY":
            for ch in list(o.children):
                mw = ch.matrix_world.copy()
                ch.parent = None
                ch.matrix_world = mw
            bpy.data.objects.remove(o, do_unlink=True)

    # Bake armature scale into edit bones & mesh vertices so both are 1:1 meters with scale=(1,1,1)
    bpy.ops.object.select_all(action="DESELECT")
    rig_obj.select_set(True)
    mh_obj.select_set(True)
    bpy.context.view_layer.objects.active = rig_obj
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    bpy.context.view_layer.update()

    # Normalize scale to meters matching Manny head bone Z (1.6258 m)
    head_bone = rig_obj.data.bones.get("head")
    if head_bone is None:
        raise RuntimeError(f"MetaHuman armature in {fbx_path} missing head bone")
    head_z_m = float((rig_obj.matrix_world @ head_bone.head_local).z)
    target_head_m = float(mbones["head"]["cs_pos_cm"][2]) / 100.0
    scale_fac = target_head_m / max(0.5, head_z_m)

    rig_obj.scale = (scale_fac, scale_fac, scale_fac)
    bpy.context.view_layer.objects.active = rig_obj
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    bpy.context.view_layer.update()

    # Ground lowest vertex to Z = 0.0 m
    depsgraph = bpy.context.evaluated_depsgraph_get()
    eval_mh = mh_obj.evaluated_get(depsgraph)
    eval_mesh = eval_mh.to_mesh()
    min_z_world = min((mh_obj.matrix_world @ v.co).z for v in eval_mesh.vertices)
    eval_mh.to_mesh_clear()
    rig_obj.location.z -= min_z_world
    bpy.context.view_layer.objects.active = rig_obj
    bpy.ops.object.transform_apply(location=True, rotation=False, scale=False)
    bpy.context.view_layer.update()

    # Pose limb segments to match SK_Mannequin A-pose
    bpy.context.view_layer.objects.active = rig_obj
    bpy.ops.object.mode_set(mode="POSE")

    def swing_bone_to_manny(bone_name: str, manny_start: str, manny_end: str, blend: float = 1.0) -> None:
        pb = rig_obj.pose.bones.get(bone_name)
        pb_end = rig_obj.pose.bones.get(manny_end)
        if not pb or not pb_end:
            return
        cur_dir = (pb_end.head - pb.head).normalized()
        tgt_dir = (ue_cm_to_bl_m(mbones[manny_end]["cs_pos_cm"]) - ue_cm_to_bl_m(mbones[manny_start]["cs_pos_cm"])).normalized()
        if cur_dir.length < 1e-6 or tgt_dir.length < 1e-6:
            return
        q_delta = cur_dir.rotation_difference(tgt_dir)
        q_delta = mathutils.Quaternion((1.0, 0.0, 0.0, 0.0)).slerp(q_delta, blend)
        m_rot = q_delta.to_matrix().to_4x4()
        pb.matrix = mathutils.Matrix.Translation(pb.head) @ m_rot @ mathutils.Matrix.Translation(-pb.head) @ pb.matrix
        bpy.context.view_layer.update()

    for side in ("l", "r"):
        swing_bone_to_manny(f"upperarm_{side}", f"upperarm_{side}", f"lowerarm_{side}", 1.0)
        swing_bone_to_manny(f"lowerarm_{side}", f"lowerarm_{side}", f"hand_{side}", 1.0)
        swing_bone_to_manny(f"thigh_{side}", f"thigh_{side}", f"calf_{side}", 1.0)
        swing_bone_to_manny(f"calf_{side}", f"calf_{side}", f"foot_{side}", 1.0)
        swing_bone_to_manny(f"foot_{side}", f"foot_{side}", f"ball_{side}", 0.85)

    # Record actual posed shoulder/elbow positions for garment tailoring
    joint_pos: dict[str, mathutils.Vector] = {}
    for jname in ("upperarm_l", "upperarm_r", "lowerarm_l", "lowerarm_r", "pelvis", "calf_l", "calf_r", "neck_01", "head"):
        pb = rig_obj.pose.bones.get(jname)
        if pb:
            joint_pos[jname] = (rig_obj.matrix_world @ pb.head).copy()

    bpy.ops.object.mode_set(mode="OBJECT")

    # Bake posed mesh into mh_obj vertices
    bpy.context.view_layer.objects.active = mh_obj
    arm_mod = next((m for m in mh_obj.modifiers if m.type == "ARMATURE"), None)
    if arm_mod is not None:
        bpy.ops.object.modifier_apply(modifier=arm_mod.name)

    mh_obj.parent = None
    bpy.context.view_layer.objects.active = mh_obj
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

    # Ensure foot lowest point sits at Z = 0.0 m
    min_z_final = min(v.co.z for v in mh_obj.data.vertices)
    if abs(min_z_final) > 1e-4:
        for v in mh_obj.data.vertices:
            v.co.z -= min_z_final
    mh_obj.data.update()

    remap_mh_weights_to_manny(mh_obj, rig_obj, valid_bone_names)
    bpy.data.objects.remove(rig_obj, do_unlink=True)
    mh_obj.modifiers.clear()

    # Weld MetaHuman UV-seam duplicate vertices in Edit mode (preserves per-loop UVMap & per-vertex weights)
    bpy.ops.object.select_all(action="DESELECT")
    mh_obj.select_set(True)
    bpy.context.view_layer.objects.active = mh_obj
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.remove_doubles(threshold=0.0005)
    bpy.ops.object.mode_set(mode="OBJECT")
    return mh_obj, joint_pos


def bisect_clean_plane(
    bm: bmesh.types.BMesh,
    plane_co: tuple[float, float, float] | mathutils.Vector,
    plane_no: tuple[float, float, float] | mathutils.Vector,
    clear_outer: bool,
    clear_inner: bool,
    geom: list | None = None,
) -> None:
    """Slice geometry with a clean plane and prune any orphaned vertices."""
    target_geom = geom if geom is not None else (list(bm.verts) + list(bm.edges) + list(bm.faces))
    if not target_geom:
        return
    bmesh.ops.bisect_plane(
        bm,
        geom=target_geom,
        plane_co=plane_co,
        plane_no=plane_no,
        clear_outer=clear_outer,
        clear_inner=clear_inner,
    )
    loose = [v for v in bm.verts if not v.link_faces]
    if loose:
        bmesh.ops.delete(bm, geom=loose, context="VERTS")


# ---------------------------------------------------------------------------
# Kit geometry: neck fit, implicit clip regions, crew collar
# ---------------------------------------------------------------------------

HEM_Z_M = 0.925
HEM_Z_FEMALE_M = 0.940
SLEEVE_LEN_M = 0.165
SLEEVE_CLIP_RADIUS_M = 0.09
JERSEY_GAP_M = 0.009
JERSEY_GAP_SHOULDER_M = 0.005  # gap above z 1.38 (shoulders); blends from JERSEY_GAP_M over z 1.30-1.38
JERSEY_HEM_EXTRA_M = 0.007
JERSEY_THICKNESS_M = 0.003
SKIN_MARGIN_M = 0.015
SKIN_IN_SLEEVE_M = 0.12  # --longer-skin: how far arms go on inside the sleeve. Thighs stay short: between the legs longer ones would show
SKIN_THINNER_M = 0.004  # and how much thinner they get there. The skin material also moves them away from the camera (HiddenSkin), so that cloth wins
HEAD_WEIGHT_CUT = 0.5
NECK_FRONT_DEPTH_M = 0.032  # used by fit_neckline's body-side estimate only
NECK_BACK_DEPTH_M = 0.022
NECK_SIDE_CLEARANCE_M = 0.030
COLLAR_HEIGHT_M = 0.018  # band height measured along the skin surface
COLLAR_ABOVE_NECK_BASE_M = 0.009  # collar top edge height above the neck base (skin radius = neck radius + 2.5 cm)
COLLAR_TOP_GAP_M = 0.0050  # outer-surface gap to the skin at the collar top edge (inner face is JERSEY_THICKNESS_M closer)
COLLAR_INWARD_BIAS = 0.5  # climb direction = up + this * radial-inward, projected on the skin tangent plane
COLLAR_TABLE_STEP_DEG = 5
SHELL_MIN_GAP_M = 0.006  # fabric never closer than this to the body (torso); armpit and shoulders use the same floor
PRECLIP_SLACK_M = 0.03  # rough pre-clip margin; exact planar cuts happen on the finished shell
PRESMOOTH_ITERS = 8
TENT_ITERS = 40
ARMPIT_TENT_ITERS = 80

CUT_NONE, CUT_NECK, CUT_HEM, CUT_SLEEVE, CUT_SLEEVE_R = 0, 1, 2, 3, 4


def get_or_new_layer(layers, name: str):
    layer = layers.get(name)
    return layers.new(name) if layer is None else layer


def smoothstep(t: float) -> float:
    t = clamp01(t)
    return t * t * (3.0 - 2.0 * t)


def remove_metahuman_head(obj: bpy.types.Object, head_group: str = "head") -> None:
    """Cut the MetaHuman head off along the head-weight = HEAD_WEIGHT_CUT iso-line (by weight, not by height).

    Everything the head group dominates is removed; the neck below it stays continuous with its weights.
    """
    vg = obj.vertex_groups.get(head_group)
    if vg is None:
        raise RuntimeError(f"{obj.name} has no '{head_group}' vertex group; need the full-body MetaHuman export")
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    dvert = bm.verts.layers.deform.active

    def head_excess(v: bmesh.types.BMVert) -> float:
        return v[dvert].get(vg.index, 0.0) - HEAD_WEIGHT_CUT

    clip_by_vertex_values(bm, head_excess, CUT_NONE)
    keep_largest_component(bm)
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()


def head_face_indices(obj: bpy.types.Object, head_group: str = "head") -> list[int]:
    """Indices of the faces remove_metahuman_head() would delete (same head-weight cut and largest-island rule)."""
    vg = obj.vertex_groups.get(head_group)
    if vg is None:
        raise RuntimeError(f"{obj.name} has no '{head_group}' vertex group; need the full-body MetaHuman export")
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    dvert = bm.verts.layers.deform.active
    src = bm.faces.layers.int.new("fm_src_face")
    for i, f in enumerate(bm.faces):
        f[src] = i

    def head_excess(v: bmesh.types.BMVert) -> float:
        return v[dvert].get(vg.index, 0.0) - HEAD_WEIGHT_CUT

    clip_by_vertex_values(bm, head_excess, CUT_NONE)
    keep_largest_component(bm)
    kept = {f[src] for f in bm.faces}
    bm.free()
    return [i for i in range(len(obj.data.polygons)) if i not in kept]


def split_head_object(obj: bpy.types.Object) -> bpy.types.Object:
    """Copy the faces remove_metahuman_head() would delete (weights kept) into their own object for the Head slot."""
    keep = set(head_face_indices(obj))
    head_obj = obj.copy()
    head_obj.data = obj.data.copy()
    head_obj.name = "Head_MetaHuman"
    bpy.context.collection.objects.link(head_obj)
    bm = bmesh.new()
    bm.from_mesh(head_obj.data)
    drop = [f for i, f in enumerate(bm.faces) if i not in keep]
    bmesh.ops.delete(bm, geom=drop, context="FACES")
    loose = [v for v in bm.verts if not v.link_faces]
    if loose:
        bmesh.ops.delete(bm, geom=loose, context="VERTS")
    bm.to_mesh(head_obj.data)
    bm.free()
    head_obj.data.update()
    return head_obj


def keep_largest_component(bm: bmesh.types.BMesh) -> None:
    """Keep only the largest edge-connected face island."""
    seen: set = set()
    best: list = []
    for f0 in bm.faces:
        if f0 in seen:
            continue
        comp = [f0]
        seen.add(f0)
        stack = [f0]
        while stack:
            cur = stack.pop()
            for e in cur.edges:
                for nf in e.link_faces:
                    if nf not in seen:
                        seen.add(nf)
                        comp.append(nf)
                        stack.append(nf)
        if len(comp) > len(best):
            best = comp
    keep = set(best)
    drop = [f for f in bm.faces if f not in keep]
    if drop:
        bmesh.ops.delete(bm, geom=drop, context="FACES")
    loose = [v for v in bm.verts if not v.link_faces]
    if loose:
        bmesh.ops.delete(bm, geom=loose, context="VERTS")


def fit_neckline(ref_obj: bpy.types.Object, joints: dict[str, mathutils.Vector]) -> dict:
    """Measure the real neck of the full-body MetaHuman (head attached) and derive a crew neckline.

    Returns the neck axis centre, per-direction neck radius and neck-base height, and the key neckline radii
    (front / side / back) that the clip function interpolates. Angle 0 is straight ahead (-Y), 90 deg is +X.
    """
    bm = bmesh.new()
    bm.from_mesh(ref_obj.data)
    tree = mathutils.bvhtree.BVHTree.FromBMesh(bm)
    z_lo = joints["neck_01"].z - 0.04
    z_hi = joints["head"].z
    z_floor = 1.36

    def dirv(theta_deg: float) -> mathutils.Vector:
        t = math.radians(theta_deg)
        return mathutils.Vector((math.sin(t), -math.cos(t), 0.0))

    def surf_r(cx: float, cy: float, theta_deg: float, z: float) -> float | None:
        d = dirv(theta_deg)
        c = mathutils.Vector((cx, cy, z))
        loc, _, _, _ = tree.ray_cast(c + d * 0.6, -d, 0.6)
        return None if loc is None else (loc - c).xy.length

    def neck_radius(cx: float, cy: float, theta_deg: float) -> float:
        rs = []
        z = z_lo
        while z <= z_hi:
            r = surf_r(cx, cy, theta_deg, z)
            if r is not None:
                rs.append(r)
            z += 0.004
        return min(rs)

    cx, cy = 0.0, 0.02
    for _ in range(2):
        cy += 0.5 * (neck_radius(cx, cy, 180.0) - neck_radius(cx, cy, 0.0))

    def neck_base_z(theta_deg: float, r_neck: float) -> float:
        z = z_floor
        while z < z_hi:
            r = surf_r(cx, cy, theta_deg, z)
            if r is not None and r <= r_neck + 0.025:
                return z
            z += 0.001
        return z_hi

    def radius_at_depth(theta_deg: float, z_nb: float, depth: float, r_neck: float) -> float:
        d = dirv(theta_deg)
        z_target = z_nb - depth
        r = r_neck + 0.02
        while r < 0.35:
            o = mathutils.Vector((cx, cy, z_nb + 0.01)) + d * r
            loc, _, _, _ = tree.ray_cast(o, mathutils.Vector((0.0, 0.0, -1.0)), 0.5)
            if loc is not None and loc.z <= z_target:
                return r
            r += 0.002
        return r

    rn_front = neck_radius(cx, cy, 0.0)
    rn_side = 0.5 * (neck_radius(cx, cy, 90.0) + neck_radius(cx, cy, 270.0))
    rn_back = neck_radius(cx, cy, 180.0)
    zb_front = neck_base_z(0.0, rn_front)
    zb_side = 0.5 * (neck_base_z(90.0, rn_side) + neck_base_z(270.0, rn_side))
    zb_back = neck_base_z(180.0, rn_back)
    r_front = radius_at_depth(0.0, zb_front, NECK_FRONT_DEPTH_M, rn_front)
    r_back = radius_at_depth(180.0, zb_back, NECK_BACK_DEPTH_M, rn_back)
    r_side = rn_side + NECK_SIDE_CLEARANCE_M
    bm.free()
    return {
        "cx": cx,
        "cy": cy,
        # Below the deepest part of the neckline: keeps the clip away from the sternum groove.
        "z_floor": min(zb_front - NECK_FRONT_DEPTH_M, zb_side, zb_back - NECK_BACK_DEPTH_M) - 0.03,
        "neck_radius": {"front": rn_front, "side": rn_side, "back": rn_back},
        "neck_base_z": {"front": zb_front, "side": zb_side, "back": zb_back},
        "cut_radius": {"front": r_front, "side": r_side, "back": r_back},
    }


def table_lookup(vals: list[float], theta: float) -> float:
    """Linear periodic lookup in a table sampled every COLLAR_TABLE_STEP_DEG degrees from angle 0 (theta in rad)."""
    n = len(vals)
    a = ((theta % (2.0 * math.pi)) / (2.0 * math.pi)) * n
    i = int(math.floor(a)) % n
    f = a - math.floor(a)
    return vals[i] * (1.0 - f) + vals[(i + 1) % n] * f


def set_neckline_params(neck: dict, shell_tree: mathutils.bvhtree.BVHTree, skin_tree: mathutils.bvhtree.BVHTree) -> None:
    """Skin-hugging crew neckline: a per-angle table (every COLLAR_TABLE_STEP_DEG, left/right symmetric) of the shell
    cut radius and height.

    Per angle the collar TOP is anchored on the skin: the lowest height where the skin radius is down to the neck
    radius + 2.5 cm (the neck base) plus COLLAR_ABOVE_NECK_BASE_M. The cut (collar bottom) is then the point on the tented
    shell that lies COLLAR_HEIGHT_M (path length along the shell, in the vertical plane through the neck axis) below it. A
    shell point is cut when it is inside the radius AND above the height.
    """
    cx, cy = neck["cx"], neck["cy"]
    step = COLLAR_TABLE_STEP_DEG
    n_tab = 360 // step
    down = mathutils.Vector((0.0, 0.0, -1.0))

    def dirv(deg: float) -> mathutils.Vector:
        t = math.radians(deg)
        return mathutils.Vector((math.sin(t), -math.cos(t), 0.0))

    def skin_r(deg: float, z: float) -> float | None:
        d = dirv(deg)
        c = mathutils.Vector((cx, cy, z))
        loc, _, _, _ = skin_tree.ray_cast(c + d * 0.6, -d, 0.6)
        return None if loc is None else (loc - c).xy.length

    def shell_z(deg: float, r: float, z_from: float) -> float | None:
        # Cast from just above the collar top so the neck flank and chin flare above it are never hit.
        o = mathutils.Vector((cx, cy, z_from)) + dirv(deg) * r
        loc, _, _, _ = shell_tree.ray_cast(o, down, 0.2)
        return None if loc is None else loc.z

    r_cut, z_cut, z_cap_tab = {}, {}, {}
    for k in range(0, 180 // step + 1):
        deg = float(k * step)
        # neck column radius at this angle: narrowest skin radius between the neck joint and the head joint
        col = [skin_r(deg, 1.488 + 0.002 * i) for i in range(67)]
        r_col = min(r for r in col if r is not None)
        # neck base at this angle (as in fit_neckline): lowest height where the skin radius is down to neck + 2.5 cm
        z_nb = 1.60
        z = 1.40
        while z < 1.60:
            r = skin_r(deg, z)
            if r is not None and r <= r_col + 0.025:
                z_nb = z
                break
            z += 0.001
        z_top = z_nb + COLLAR_ABOVE_NECK_BASE_M - COLLAR_TOP_GAP_M  # skin height under the collar top edge
        r_top = skin_r(deg, z_top) or (r_col + 0.025)
        top_rz = (r_top, z_top + COLLAR_TOP_GAP_M)  # (radius, height) in the vertical plane through the neck axis
        r = r_top
        r_b, z_b = r_top, z_top
        arc, prev = 0.0, top_rz
        while r < 0.25:
            zs = shell_z(deg, r, z_top + 0.006)
            if zs is not None:
                arc += math.hypot(r - prev[0], zs - prev[1])
                prev = (r, zs)
                if arc >= COLLAR_HEIGHT_M:
                    r_b, z_b = r, zs
                    break
            r += 0.001
        r_cut[k], z_cut[k], z_cap_tab[k] = r_b, z_b, z_nb + COLLAR_ABOVE_NECK_BASE_M

    def mirrored(tab: dict) -> list[float]:
        return [tab[k] if k <= 180 // step else tab[360 // step - k] for k in range(n_tab)]

    def smooth(vals: list[float], iters: int) -> list[float]:
        for _ in range(iters):
            vals = [0.5 * vals[i] + 0.25 * (vals[i - 1] + vals[(i + 1) % n_tab]) for i in range(n_tab)]
        return vals

    radius = smooth(mirrored(r_cut), 2)
    height = smooth(mirrored(z_cut), 2)
    neck["collar_table"] = (radius, height, smooth(mirrored(z_cap_tab), 2), mirrored(r_cut), mirrored(z_cut))  # tuple, not dict: skipped by the report writer
    neck["cut_radius"] = {"front": radius[0], "side": radius[90 // step], "back": radius[180 // step]}
    neck["cut_height"] = {"front": height[0], "side": height[90 // step], "back": height[180 // step]}


def neckline_radius(neck: dict, theta: float) -> float:
    """Radius limit around the neck axis for an angle (rad, 0 = front, symmetric left/right)."""
    return table_lookup(neck["collar_table"][0], theta)


def neckline_height(neck: dict, theta: float) -> float:
    return table_lookup(neck["collar_table"][1], theta)


def kit_clip_functions(
    joints: dict[str, mathutils.Vector],
    neck: dict | None,
    slack: float = 0.0,
    sleeves: bool = True,
    hem_z: float = HEM_Z_M,
) -> list:
    """Implicit regions (value > 0 means outside the jersey) for the hem and both sleeve ends, plus the neckline if
    neck carries cut_height. Every function is linear along the cut direction so the cut is an exact plane (slack > 0
    gives a rough, longer pre-clip). Sleeve and hem are planes, not distance fields.
    """

    fns = [(CUT_HEM, lambda p: (hem_z - slack) - p.z)]
    for side, tag in ((("l", CUT_SLEEVE), ("r", CUT_SLEEVE_R)) if sleeves else ()):
        sh = joints[f"upperarm_{side}"].copy()
        d = (joints[f"lowerarm_{side}"] - sh).normalized()

        def sleeve_fn(p: mathutils.Vector, sh=sh, d=d) -> float:
            q = p - sh
            a = q.dot(d)
            # Only the arm cylinder is cut: elsewhere keep (value < 0). Plane at SLEEVE_LEN perpendicular to the bone.
            return a - (SLEEVE_LEN_M + slack) if (q - d * a).length < SLEEVE_CLIP_RADIUS_M else -1.0

        fns.append((tag, sleeve_fn))
    if neck is not None and "cut_height" in neck:

        def neck_fn(p: mathutils.Vector) -> float:
            dx = p.x - neck["cx"]
            dy = p.y - neck["cy"]
            th = math.atan2(dx, -dy)
            return min(neckline_radius(neck, th) - math.hypot(dx, dy), p.z - neckline_height(neck, th))

        fns.append((CUT_NECK, neck_fn))
    return fns


ARM_GROUP_PREFIXES = ("upperarm", "lowerarm", "hand", "thumb", "index", "middle", "ring", "pinky")


def sleeve_cut_fns(bm_getter, joints: dict[str, mathutils.Vector], arm_groups: dict[str, list], slack: float = 0.0) -> list:
    """Sleeve-end planes as per-vertex functions. Only vertices that belong to the arm (skin weight) are cut, so the
    torso side that hangs next to the arm in the A-pose is never swept up by the cut."""
    fns = []
    for side, tag in (("l", CUT_SLEEVE), ("r", CUT_SLEEVE_R)):
        sh = joints[f"upperarm_{side}"].copy()
        d = (joints[f"lowerarm_{side}"] - sh).normalized()
        idx = arm_groups[side]

        def fn(v: bmesh.types.BMVert, sh=sh, d=d, idx=idx) -> float:
            dvert = bm_getter().verts.layers.deform.active
            if sum(v[dvert].get(i, 0.0) for i in idx) < 0.5:
                return -1.0
            return d.dot(v.co - sh) - (SLEEVE_LEN_M + slack)

        fns.append((tag, fn))
    return fns


def clip_by_function(bm: bmesh.types.BMesh, fn, cut_tag: int) -> None:
    """Cut the mesh exactly along fn(co) == 0 and drop the part where fn > 0."""
    clip_by_vertex_values(bm, lambda v: fn(v.co), cut_tag)


def clip_by_vertex_values(bm: bmesh.types.BMesh, value_fn, cut_tag: int, keep_outside: bool = False) -> None:
    """Cut along the zero level set of a per-vertex scalar (linear along edges) and drop the part where it is > 0.

    New cut vertices get kit_cut = cut_tag. Faces are triangulated first so every cut is exact, not stair-stepped.
    keep_outside=True keeps the part where the scalar is > 0 too: a pure split along the iso-line, nothing deleted.
    """
    tag_layer = get_or_new_layer(bm.verts.layers.int, "kit_cut")
    bmesh.ops.triangulate(bm, faces=list(bm.faces))
    s_val = {v: value_fn(v) for v in bm.verts}
    cut_verts: dict = {}
    drop = []
    for f in list(bm.faces):
        vs = [lp.vert for lp in f.loops]
        ins = [s_val[v] <= 0.0 for v in vs]
        if all(ins):
            continue
        if keep_outside and not any(ins):
            continue
        drop.append(f)
        if not any(ins):
            continue
        poly = []
        poly_out = []
        n = len(vs)
        for i in range(n):
            a, b = vs[i], vs[(i + 1) % n]
            ia, ib = ins[i], ins[(i + 1) % n]
            if ia:
                poly.append(a)
            if s_val[a] >= 0.0:
                poly_out.append(a)
            if ia != ib:
                sa, sb = s_val[a], s_val[b]
                if (ia and sa == 0.0) or (ib and sb == 0.0):
                    continue
                key = frozenset((a, b))
                cv = cut_verts.get(key)
                if cv is None:
                    t = sa / (sa - sb)
                    cv = bm.verts.new(a.co.lerp(b.co, t))
                    cv.copy_from_vert_interp((a, b), t)  # keeps skin weights continuous across the cut
                    cv[tag_layer] = cut_tag
                    s_val[cv] = 0.0
                    cut_verts[key] = cv
                poly.append(cv)
                poly_out.append(cv)
        if len(poly) >= 3:
            nf = bm.faces.new(poly)
            nf.smooth = True
            for lp in nf.loops:
                lp.copy_from_face_interp(f, False)  # UVs only
        if keep_outside and len(poly_out) >= 3:
            nf = bm.faces.new(poly_out)
            nf.smooth = True
            for lp in nf.loops:
                lp.copy_from_face_interp(f, False)
    bmesh.ops.delete(bm, geom=drop, context="FACES")
    quads = [f for f in bm.faces if len(f.verts) > 3]
    if quads:
        bmesh.ops.triangulate(bm, faces=quads)
    loose = [v for v in bm.verts if not v.link_faces]
    if loose:
        bmesh.ops.delete(bm, geom=loose, context="VERTS")


def ordered_boundary_loop(bm: bmesh.types.BMesh, cut_tag: int) -> list[bmesh.types.BMVert]:
    """Ordered ring of the open boundary made of vertices created by the cut_tag clip (must be a single loop)."""
    tag_layer = bm.verts.layers.int.get("kit_cut")
    edges = [e for e in bm.edges if e.is_boundary and e.verts[0][tag_layer] == cut_tag and e.verts[1][tag_layer] == cut_tag]
    adj: dict = {}
    for e in edges:
        adj.setdefault(e.verts[0], []).append(e.verts[1])
        adj.setdefault(e.verts[1], []).append(e.verts[0])
    if not adj:
        return []
    start = next(iter(adj))
    ring = [start]
    prev, cur = None, start
    while len(ring) <= len(adj):
        nxt = next((w for w in adj[cur] if w != prev), None)
        if nxt is None or nxt == start:
            break
        ring.append(nxt)
        prev, cur = cur, nxt
    if len(ring) != len(adj):
        raise RuntimeError(f"cut tag {cut_tag}: boundary is not a single loop ({len(ring)} of {len(adj)} verts)")
    return ring


def add_crew_collar(bm: bmesh.types.BMesh, neck: dict, skin_tree: mathutils.bvhtree.BVHTree) -> list[bmesh.types.BMFace]:
    """Extrude the neckline boundary into a thin crew-collar band that climbs the skin up to the collar top height."""
    # Add custom-data layers first: adding a layer later invalidates existing BMesh element references.
    collar_layer = get_or_new_layer(bm.faces.layers.int, "kit_collar")
    t_layer = get_or_new_layer(bm.verts.layers.float, "collar_t")
    ring = ordered_boundary_loop(bm, CUT_NECK)
    if len(ring) < 12:
        raise RuntimeError(f"neckline loop too short: {len(ring)}")
    n = len(ring)
    cn = mathutils.Vector((neck["cx"], neck["cy"], 0.0))

    # Winding of the adjacent shell face along each rim edge so the band continues it consistently.
    forward = 0
    for i in range(n):
        a, b = ring[i], ring[(i + 1) % n]
        e = bm.edges.get((a, b))
        f = e.link_faces[0]
        for lp in f.loops:
            if lp.vert is a:
                forward += 1 if lp.link_loop_next.vert is b else -1
    flip = forward > 0  # shell traverses a->b, so the band quad must run b->a

    # Even out the polyline left by the triangle-edge cut. The band then climbs the skin: each step moves up (and a
    # little inward) in the skin's tangent plane and is snapped back onto the skin offset surface, so the band hugs
    # the neck instead of rising straight or flaring.
    relax_loop_positions(ring, 6)
    steps = 3
    step_len = COLLAR_HEIGHT_M / steps
    cur = [v.co.copy() for v in ring]
    ring_gap = []
    ring_z = [p.z for p in cur]
    for p in cur:
        loc, nrm, _, _ = skin_tree.find_nearest(p)
        ring_gap.append(max((p - loc).dot(nrm), COLLAR_TOP_GAP_M))
    rings = [ring]
    tag_layer = bm.verts.layers.int.get("kit_cut")
    for k in range(1, steps + 1):
        nxt = []
        for i, p in enumerate(cur):
            loc, nrm, _, _ = skin_tree.find_nearest(p)
            radial_in = mathutils.Vector((cn.x - p.x, cn.y - p.y, 0.0)).normalized()
            want = mathutils.Vector((0.0, 0.0, 1.0)) + radial_in * COLLAR_INWARD_BIAS
            tang = want - nrm * want.dot(nrm)
            tang = tang.normalized() if tang.length > 1e-6 else radial_in
            # Reach the collar top height (z_cap at this angle) in `steps` equal rises; flat skin falls back to a fixed step.
            z_cap = table_lookup(neck["collar_table"][2], math.atan2(p.x - cn.x, -(p.y - cn.y)))
            dz = max(z_cap - ring_z[i], 0.0) / steps
            s_len = min(max(dz / tang.z, 0.002), 1.6 * step_len) if tang.z > 0.25 else step_len
            nxt.append(p + tang * s_len)
        for _ in range(2):  # even out the climb directions along the ring, then snap onto the skin offset surface
            nxt = [nxt[i] * 0.5 + (nxt[i - 1] + nxt[(i + 1) % n]) * 0.25 for i in range(n)]
        cur = []
        for i, q in enumerate(nxt):
            loc, nrm, _, _ = skin_tree.find_nearest(q)
            gap = lerp(ring_gap[i], COLLAR_TOP_GAP_M, k / float(steps))
            cur.append(loc + nrm * gap)
        new_ring = []
        for q in cur:
            nv = bm.verts.new(q)
            nv[tag_layer] = CUT_NONE
            new_ring.append(nv)
        rings.append(new_ring)

    for k, rg in enumerate(rings):
        for v in rg:
            v[t_layer] = k / float(len(rings) - 1)
    band = []
    for k in range(len(rings) - 1):
        lo, hi = rings[k], rings[k + 1]
        for i in range(n):
            j = (i + 1) % n
            quad = (lo[j], lo[i], hi[i], hi[j]) if flip else (lo[i], lo[j], hi[j], hi[i])
            f = bm.faces.new(quad)
            f.smooth = True
            f[collar_layer] = 1
            band.append(f)
    return band


def relax_loop_positions(ring: list, iters: int) -> None:
    """1-2-1 smoothing of a closed vertex loop (keeps it on its plane if it started planar)."""
    n = len(ring)
    for _ in range(iters):
        pts = [v.co.copy() for v in ring]
        for i, v in enumerate(ring):
            v.co = pts[i] * 0.5 + (pts[i - 1] + pts[(i + 1) % n]) * 0.25


def relax_cut_boundary(bm: bmesh.types.BMesh, cut_tag: int, plane: tuple | None, iters: int = 6) -> None:
    """Even out a cut boundary loop along the surface (loop smoothed, projected back on its cut plane), then ease the
    first ring of vertices next to it so the edge reads as one clean line."""
    ring = ordered_boundary_loop(bm, cut_tag)
    relax_loop_positions(ring, iters)
    if plane is not None:
        pco, pno = plane
        for v in ring:
            v.co -= pno * (v.co - pco).dot(pno)
    ring_set = set(ring)
    nb = {e.other_vert(v) for v in ring for e in v.link_edges} - ring_set
    nb = [w for w in nb if not w.is_boundary]
    for _ in range(2):
        tgt = {}
        for w in nb:
            vs = [e.other_vert(w).co for e in w.link_edges]
            tgt[w] = w.co.lerp(sum(vs, mathutils.Vector()) / len(vs), 0.4)
        for w, c in tgt.items():
            w.co = c


def enforce_min_gap(pos: list, ids, ref_tree: mathutils.bvhtree.BVHTree, min_gap: list) -> None:
    """Push shell points out so each is at least min_gap from the body (along the direction away from it)."""
    for i in ids:
        p = pos[i]
        loc, nrm, _, d = ref_tree.find_nearest(p)
        if loc is None:
            continue
        if (p - loc).dot(nrm) > 0.0:
            if d < min_gap[i]:
                pos[i] = loc + (p - loc) / max(d, 1e-9) * min_gap[i]
        else:
            pos[i] = loc + nrm * min_gap[i]


def jersey_gap_m(z: float) -> float:
    return lerp(JERSEY_GAP_M, JERSEY_GAP_SHOULDER_M, smoothstep((z - 1.30) / 0.08))


def tent_shell(
    bm: bmesh.types.BMesh,
    ref_tree: mathutils.bvhtree.BVHTree,
    joints: dict[str, mathutils.Vector],
    target_gap_fn,
) -> dict:
    """One-sided (outward-only) smoothing: fabric rests on the peaks and spans the hollows.

    Each pass moves a vertex toward the average of its neighbours only if that move is outward along the local body
    normal, so convex peaks (pecs, shoulders) never shrink while creases (under-pec, spine, armpit, trapezius hollow)
    fill in. The armpit slot gets extra passes. The minimum gap to the body is re-enforced as it goes.
    """
    verts = list(bm.verts)
    n = len(verts)
    pos = [v.co.copy() for v in verts]
    nbrs = [[e.other_vert(v).index for e in v.link_edges] for v in verts]
    fixed = [v.is_boundary for v in verts]
    body_n = []
    for p in pos:
        loc, nrm, _, _ = ref_tree.find_nearest(p)
        dv = p - loc
        body_n.append(dv.normalized() if dv.length > 1e-6 else nrm.copy())

    # Armpit slot: shell points whose outward body normal runs into another part of the body (arm vs ribcage).
    slot = []
    for i, p in enumerate(pos):
        loc, nrm, _, _ = ref_tree.find_nearest(p)
        hit, _, _, _ = ref_tree.ray_cast(loc + nrm * 0.002, nrm, 0.06)
        if hit is not None and 1.10 < p.z < 1.42 and abs(p.x) > 0.08:
            slot.append(i)
    kd_slot = mathutils.kdtree.KDTree(max(len(slot), 1))
    for i in slot:
        kd_slot.insert(pos[i], i)
    kd_slot.balance()

    arms = [(joints[f"upperarm_{s}"].copy(), (joints[f"lowerarm_{s}"] - joints[f"upperarm_{s}"]).normalized()) for s in "lr"]
    w_t = [0.0] * n
    w_a = [0.0] * n
    for i, p in enumerate(pos):
        w = (1.0 - smoothstep((p.z - 1.30) / 0.08)) * smoothstep((p.z - 0.98) / 0.06)
        for sh, d in arms:
            q = p - sh
            a = q.dot(d)
            if a > -0.03:
                w *= smoothstep(((q - d * a).length - 0.055) / 0.025)
        w_t[i] = w
        if slot:
            w_a[i] = 1.0 - smoothstep(kd_slot.find(p)[2] / 0.005)

    min_gap = []
    for i, p in enumerate(pos):
        tgt = target_gap_fn(p)
        if p.z >= 1.30:
            min_gap.append(min(tgt, SHELL_MIN_GAP_M))  # shoulders: target gap is allowed below the 6 mm torso floor
        else:
            min_gap.append(lerp(tgt, SHELL_MIN_GAP_M, smoothstep((p.z - 0.98) / 0.06)))

    def run(weights: list, iters: int, lam: float, one_sided: bool = True) -> None:
        active = [i for i in range(n) if weights[i] > 1e-3 and not fixed[i]]
        for it in range(iters):
            new = {}
            for i in active:
                avg = sum((pos[j] for j in nbrs[i]), mathutils.Vector()) / len(nbrs[i])
                delta = (avg - pos[i]) * (lam * weights[i])
                if not one_sided or delta.dot(body_n[i]) > 0.0:
                    new[i] = pos[i] + delta
            for i, c in new.items():
                pos[i] = c
            if it % 4 == 3 or it == iters - 1:
                enforce_min_gap(pos, active, ref_tree, min_gap)

    run(w_t, PRESMOOTH_ITERS, 0.5, one_sided=False)  # knocks down small bumps (nipples, navel) before tenting
    run(w_t, TENT_ITERS, 0.5)
    run(w_a, ARMPIT_TENT_ITERS, 0.5, one_sided=False)  # armpit: full membrane bridge over the slot, gap re-enforced
    for v, c in zip(verts, pos):
        v.co = c
    return {"slot_verts": len(slot), "torso_weighted": sum(1 for w in w_t if w > 1e-3), "armpit_weighted": sum(1 for w in w_a if w > 1e-3)}


def extract_anatomical_shell_by_predicate(
    src_obj: bpy.types.Object,
    name: str,
    face_pred,
    offset_m: float,
    smooth_iters: int = 2,
    flare_fn=None,
    post_bm_fn=None,
    after_offset_fn=None,
    clearance_ref: bpy.types.Object | None = None,
) -> bpy.types.Object:
    copy_obj = src_obj.copy()
    copy_obj.data = src_obj.data.copy()
    copy_obj.name = name
    bpy.context.collection.objects.link(copy_obj)

    bvh_src = bmesh.new()
    bvh_src.from_mesh((clearance_ref or src_obj).data)
    bvh_tree = mathutils.bvhtree.BVHTree.FromBMesh(bvh_src)

    bm = bmesh.new()
    bm.from_mesh(copy_obj.data)
    bm.faces.ensure_lookup_table()
    bm.verts.ensure_lookup_table()

    del_faces = [f for f in bm.faces if not face_pred(f)]
    if del_faces:
        bmesh.ops.delete(bm, geom=del_faces, context="FACES")

    loose = [v for v in bm.verts if not v.link_faces]
    if loose:
        bmesh.ops.delete(bm, geom=loose, context="VERTS")

    if post_bm_fn is not None:
        post_bm_fn(bm)

    bm.normal_update()
    interior_verts = [v for v in bm.verts if not v.is_boundary]
    if smooth_iters > 0 and interior_verts:
        for _ in range(smooth_iters):
            bmesh.ops.smooth_vert(bm, verts=interior_verts, factor=0.22, use_axis_x=True, use_axis_y=True, use_axis_z=True)
    bm.normal_update()

    for v in bm.verts:
        extra = flare_fn(v.co, v.normal) if flare_fn else 0.0
        target_clear = offset_m + extra
        v.co += v.normal * target_clear
        loc, nrm, _, _ = bvh_tree.find_nearest(v.co)
        if loc is not None and nrm.length_squared > 1e-8:
            signed = (v.co - loc).dot(nrm)
            if signed < target_clear:
                v.co = loc + nrm * target_clear

    if after_offset_fn is not None:
        after_offset_fn(bm, bvh_tree)
    bvh_src.free()

    bm.normal_update()
    for f in bm.faces:
        f.smooth = True

    bm.to_mesh(copy_obj.data)
    bm.free()
    copy_obj.data.update()
    return copy_obj


def add_solidify_rim(obj: bpy.types.Object, thickness_m: float = 0.003) -> None:
    mod = obj.modifiers.new("RimSolidify", "SOLIDIFY")
    mod.thickness = thickness_m
    mod.offset = -1.0
    mod.use_rim = True
    mod.use_rim_only = False
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.modifier_apply(modifier=mod.name)


DRAPE_DIR = REPO_ROOT / "recordings" / "ue5" / "fmlook" / "drape"
DRAPE_TRI_KEEP = 0.42  # triangles kept after the fold shape is on (faces are split in 4 first)
FLAT_PARTS: dict[str, bpy.types.Object] = {}  # the single-layer kit before folds, kept for --flat-out


def keep_flat_part(obj: bpy.types.Object, part: str) -> None:
    flat = obj.copy()
    flat.data = obj.data.copy()
    flat.name = f"Flat_{part}"
    flat.modifiers.clear()
    bpy.context.collection.objects.link(flat)
    FLAT_PARTS[part] = flat


def split_faces(obj: bpy.types.Object) -> None:
    """Every edge in two. The simulation and the builder both do this, so their points stay in the same order."""
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bmesh.ops.subdivide_edges(bm, edges=bm.edges[:], cuts=1, use_grid_fill=True)
    bm.to_mesh(obj.data)
    bm.free()


def open_edge_points(me: bpy.types.Mesh) -> np.ndarray:
    """Points on the rims of an open mesh: collar, cuffs and hem."""
    loop_edge = np.empty(len(me.loops), dtype=np.int32)
    me.loops.foreach_get("edge_index", loop_edge)
    ends = np.array([e.vertices[:] for e in me.edges])
    return np.unique(ends[np.bincount(loop_edge, minlength=len(ends)) == 1])


def panel_border_points(me: bpy.types.Mesh) -> np.ndarray:
    """Points where the kit picture jumps from one panel to another, with two rings of neighbours, and all rims."""
    uv = np.empty(len(me.loops) * 2)
    me.uv_layers[0].data.foreach_get("uv", uv)
    uv = uv.reshape(-1, 2)
    vert = np.empty(len(me.loops), dtype=np.int32)
    me.loops.foreach_get("vertex_index", vert)
    low, high = np.full((len(me.vertices), 2), 9.0), np.full((len(me.vertices), 2), -9.0)
    np.minimum.at(low, vert, uv)
    np.maximum.at(high, vert, uv)
    border = (high - low).max(1) > 1.0 / 1024
    border[open_edge_points(me)] = True
    ends = np.array([e.vertices[:] for e in me.edges])
    for _ in range(2):
        touch = ends[border[ends].any(1)]
        border[touch.ravel()] = True
    return border


def kit_layout(me: bpy.types.Mesh) -> tuple[list, list, np.ndarray]:
    """Points, triangles and the kit picture coordinates of each triangle corner."""
    me.calc_loop_triangles()
    uv = np.empty(len(me.loops) * 2)
    me.uv_layers[0].data.foreach_get("uv", uv)
    corner = np.array([t.loops[:] for t in me.loop_triangles])
    return [v.co.copy() for v in me.vertices], [t.vertices[:] for t in me.loop_triangles], uv.reshape(-1, 2)[corner]


def restore_kit_layout(me: bpy.types.Mesh, co: list, tris: list, uv: np.ndarray) -> None:
    """Read the kit picture coordinates again from the mesh before thinning, which lets them drift by millimetres:
    printed numbers and logos got wavy edges. Points on panel borders were not thinned and keep theirs."""
    tree = BVHTree.FromPolygons(co, tris)
    border = panel_border_points(me)
    layer = me.uv_layers[0].data
    fresh = {}
    for v in me.vertices:
        if border[v.index]:
            continue
        hit, _, face, _ = tree.find_nearest(v.co)
        a, b, c = (co[i] for i in tris[face])
        w = np.array(poly_3d_calc([a, b, c], hit))
        fresh[v.index] = w @ uv[face]
    moved = []
    for loop in me.loops:
        new = fresh.get(loop.vertex_index)
        if new is not None:
            step = np.abs(new - np.array(layer[loop.index].uv)).max() * 1024
            if step < 12.0:  # a larger jump means the nearest triangle lies on another panel
                layer[loop.index].uv = new
                moved.append(step)
    print(f"[drape] kit picture put back by p50 {np.median(moved):.2f} p99 {np.percentile(moved, 99):.2f} px")


def soften_armpit_weights(obj: bpy.types.Object) -> None:
    """Spread the change from trunk to arm over a hand's width around the armpit.

    The body's own weights change within two centimetres there, which tears cloth into spikes when the arm goes up."""
    me = obj.data
    names = [vg.name for vg in obj.vertex_groups]
    w = np.zeros((len(me.vertices), len(names)))
    for v in me.vertices:
        for g in v.groups:
            w[v.index, g.group] = g.weight
    co = np.array([v.co[:] for v in me.vertices])
    edges = np.array([e.vertices[:] for e in me.edges])
    arm = w[:, [i for i, n in enumerate(names) if n.startswith(("upperarm", "lowerarm"))]].sum(1)
    near = np.zeros(len(co))
    for sign in (1.0, -1.0):
        seam = co[(np.abs(arm - 0.5) < 0.25) & (co[:, 0] * sign > 0)]
        pit = seam[seam[:, 2] < seam[:, 2].min() + 0.03].mean(0)
        dist = np.linalg.norm((co - pit) * [1.0, 1.0, 0.8], axis=1)
        near = np.maximum(near, np.clip((0.15 - dist) / 0.06, 0.0, 1.0))
    # The cuff belongs to the arm all the way round: pinned to the trunk below, it curled up under the arm.
    rim = co[[i for i in open_edge_points(me) if arm[i] > 0.5]]
    to_cuff = np.sqrt(((co[near > 0][:, None] - rim[None]) ** 2).sum(2)).min(1)
    near[near > 0] *= np.clip((to_cuff - 0.015) / 0.04, 0.0, 1.0)
    size = np.maximum(np.bincount(edges.ravel(), minlength=len(co)), 1)[:, None]
    use = np.nonzero(w[near > 0].sum(0) > 0)[0]
    part = w[:, use]
    for _ in range(90):
        total = np.zeros_like(part)
        np.add.at(total, edges[:, 0], part[edges[:, 1]])
        np.add.at(total, edges[:, 1], part[edges[:, 0]])
        part += 0.6 * near[:, None] * (total / size - part)
    part /= np.maximum(part.sum(1, keepdims=True), 1e-9)
    for i in np.nonzero(near > 0)[0]:
        keep = np.argsort(part[i])[-8:]
        share = part[i][keep] / part[i][keep].sum()
        for g in me.vertices[i].groups[:]:
            obj.vertex_groups[g.group].remove([int(i)])
        for k, s in zip(keep, share):
            if s > 0.002:
                obj.vertex_groups[int(use[k])].add([int(i)], float(s), "REPLACE")


def apply_kit_drape(obj: bpy.types.Object, tag: str, weight_ref_obj: bpy.types.Object) -> None:
    """Give the shirt the shape of its own cloth simulation (solve_kit_drape.py), then thin out the triangles.

    The weights come from the fitted shape: from the loose one, cloth near the arm would pick up the arm."""
    path = DRAPE_DIR / f"{tag.lower()}_drape.npz"
    if not path.exists():
        raise RuntimeError(f"{path} is missing: run this script with --flat-out, then solve_kit_drape.py --variant all")
    data = np.load(path)
    split_faces(obj)
    transfer_weights_and_bind(weight_ref_obj, obj)
    soften_armpit_weights(obj)
    me = obj.data
    co = np.empty(len(me.vertices) * 3)
    me.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3)
    if len(co) != len(data["rest"]) or np.abs(co - data["rest"]).max() > 2e-4:
        raise RuntimeError(f"{path.name} was simulated on another shirt: run --flat-out and solve_kit_drape.py again")
    me.vertices.foreach_set("co", (co + data["offset"]).ravel())
    me.update()
    border = panel_border_points(me)
    fine_co, fine_tris, fine_uv = kit_layout(me)
    if DRAPE_TRI_KEEP < 1.0:
        keep = obj.vertex_groups.new(name="DrapeThin")
        # Thinning across a panel border cut the colour edges of the kit into teeth.
        for i in np.nonzero((data["free"] > 0.5) & ~border)[0]:
            keep.add([int(i)], 1.0, "REPLACE")
        mod = obj.modifiers.new("DrapeThin", "DECIMATE")
        mod.ratio = DRAPE_TRI_KEEP
        mod.vertex_group = keep.name
        mod.vertex_group_factor = 1000.0
        bpy.context.view_layer.objects.active = obj
        bpy.ops.object.modifier_apply(modifier=mod.name)
        obj.vertex_groups.remove(obj.vertex_groups["DrapeThin"])
        restore_kit_layout(obj.data, fine_co, fine_tris, fine_uv)
    for p in obj.data.polygons:
        p.use_smooth = True
    print(f"[drape] {tag} shirt: {len(obj.data.polygons)} faces, {border.mean():.0%} of the points on borders, moved p50 {np.median(np.linalg.norm(data['offset'], axis=1)) * 100:.1f} cm")


JERSEY_UV_BAD_MAX_FRAC = 0.01  # build fails if more than this share of a sleeve's faces has collapsed UVs
SLEEVE_CAP_SOFT_PX = 14.0  # sleeve cap behind the shoulder pivot fits in this many px, clear of the collar ring


def project_jersey_uvs(
    jersey_obj: bpy.types.Object,
    joints: dict[str, mathutils.Vector],
    neck: dict,
    hem_z: float = HEM_Z_M,
) -> None:
    bm = bmesh.new()
    bm.from_mesh(jersey_obj.data)
    uv_layer = bm.loops.layers.uv.verify()
    collar_layer = bm.faces.layers.int.get("kit_collar")
    collar_t_layer = bm.verts.layers.float.get("collar_t")
    dvert = bm.verts.layers.deform.active
    sleeve_weight_cut = 0.5

    # Upper-arm bones per side (upperarm and any twist bones), from the jersey's own vertex groups.
    upper_groups = {
        side: [vg.index for vg in jersey_obj.vertex_groups if vg.name.startswith("upperarm") and vg.name.endswith(f"_{side}")]
        for side in ("l", "r")
    }
    for side in ("l", "r"):
        names = [jersey_obj.vertex_groups[i].name for i in upper_groups[side]]
        print(f"[jersey_uv] upper-arm groups {side}: {names}")
        if not names:
            raise RuntimeError(f"jersey has no upperarm vertex group for side {side}")

    def upper_weight(v: bmesh.types.BMVert, side: str) -> float:
        return sum(v[dvert].get(i, 0.0) for i in upper_groups[side])

    # Split the shell along the upper-arm weight = 0.5 iso-line per side (edge loop, nothing deleted).
    collar_before = sum(1 for f in bm.faces if collar_layer is not None and f[collar_layer] == 1)
    for side in ("l", "r"):
        clip_by_vertex_values(bm, lambda v, sd=side: upper_weight(v, sd) - sleeve_weight_cut, CUT_NONE, keep_outside=True)
    bm.faces.ensure_lookup_table()
    collar_after = sum(1 for f in bm.faces if collar_layer is not None and f[collar_layer] == 1)
    print(f"[jersey_uv] collar faces before/after iso split: {collar_before}/{collar_after}")

    # Classify each face by its mean upper-arm weight (>= 0.5 on one side = sleeve on that side, else torso).
    info = []
    for f in bm.faces:
        c = f.calc_center_median()
        is_collar = collar_layer is not None and f[collar_layer] == 1
        side = None
        if not is_collar:
            n_loops = len(f.loops)
            for sd in ("l", "r"):
                if sum(upper_weight(lp.vert, sd) for lp in f.loops) / n_loops >= sleeve_weight_cut:
                    side = sd
                    break
        info.append((f, c, is_collar, side))
    side_of_face = {f: sd for f, _, _, sd in info}

    # Sanity gate: sleeve must stay below the armpit band, never reach the hem, and the seam must sit on the shoulder.
    total = len(info)
    for side in ("l", "r"):
        armpit_z = joints[f"upperarm_{side}"].z - 0.03
        zs = [c.z for _, c, _, sd in info if sd == side]
        n_sleeve = len(zs)
        zmin = min(zs) if zs else float("nan")
        zmax = max(zs) if zs else float("nan")
        n_low = sum(1 for z in zs if z <= hem_z + 0.02)
        seam_mid = []
        for e in bm.edges:
            if len(e.link_faces) != 2:
                continue
            f0, f1 = e.link_faces
            s0, s1 = side_of_face[f0], side_of_face[f1]
            if (s0 == side and s1 is None) or (s1 == side and s0 is None):
                seam_mid.append(0.5 * (e.verts[0].co + e.verts[1].co))
        seam_z = [m.z for m in seam_mid]
        outer_z = [m.z for m in seam_mid if abs(m.x) > 0.12]
        print(
            f"[jersey_uv] side {side}: sleeve faces={n_sleeve}/{total} ({n_sleeve / max(total, 1):.1%}) "
            f"z=[{zmin:.3f}, {zmax:.3f}] armpit_z={armpit_z:.3f} hem_or_below={n_low}"
        )
        print(
            f"[jersey_uv] side {side}: seam edges={len(seam_mid)} seam z=[{min(seam_z, default=float('nan')):.3f}, "
            f"{max(seam_z, default=float('nan')):.3f}] outer(|x|>0.12) z=[{min(outer_z, default=float('nan')):.3f}, "
            f"{max(outer_z, default=float('nan')):.3f}]"
        )
        if n_sleeve == 0:
            raise RuntimeError(f"jersey UV sanity: no {side} sleeve faces found")
        if n_low > 0:
            raise RuntimeError(f"jersey UV sanity: {n_low} {side} sleeve faces at or below hem+0.02 (z <= {hem_z + 0.02:.3f})")
        sh_s = joints[f"upperarm_{side}"]
        d_s = (joints[f"lowerarm_{side}"] - sh_s).normalized()
        axis_max = max((c - sh_s).dot(d_s) for _, c, _, sd in info if sd == side)
        print(f"[jersey_uv] side {side}: max sleeve axis depth={axis_max:.3f} (limit {SLEEVE_LEN_M + 0.02:.3f})")
        if axis_max > SLEEVE_LEN_M + 0.02:
            raise RuntimeError(f"jersey UV sanity: {side} sleeve reaches axis depth {axis_max:.3f} beyond sleeve hem {SLEEVE_LEN_M + 0.02:.3f}")
        if not 0.05 <= n_sleeve / max(total, 1) <= 0.20:
            raise RuntimeError(f"jersey UV sanity: {side} sleeve fraction {n_sleeve / total:.3f} outside 5-20%")

    # Torso extent from the actual torso verts (no fixed value, no clamp).
    torso_faces = [f for f, _, is_collar, sd in info if not is_collar and sd is None]
    torso_half_w = max(abs(loop.vert.co.x) for f in torso_faces for loop in f.loops) + 0.005
    z_hem = hem_z

    # Sleeve frame per side: angle 0 on the arm's top/outer line (world up made perpendicular to the arm), +90 deg at
    # the front, +-180 deg on the inner line (the seam). The full turn spans rows 420-710.
    sleeve_frame = {}
    for sd in ("l", "r"):
        sh = joints[f"upperarm_{sd}"]
        d = (joints[f"lowerarm_{sd}"] - sh).normalized()
        e_top = mathutils.Vector((0.0, 0.0, 1.0)) - d * d.z
        if e_top.length < 0.2:
            raise RuntimeError(f"sleeve UV frame {sd}: arm direction {tuple(round(c, 3) for c in d)} is too close to vertical")
        e_top.normalize()
        e_front = mathutils.Vector((0.0, -1.0, 0.0)) + d * d.y
        e_front -= e_top * e_front.dot(e_top)
        e_front.normalize()
        sleeve_frame[sd] = (sh, d, e_top, e_front)
    sleeve_stats = {sd: {"t_min": math.inf, "t_max": -math.inf, "y_min": math.inf, "y_max": -math.inf} for sd in ("l", "r")}

    for f, c, is_collar, side in info:
        for loop in f.loops:
            v = loop.vert
            p = v.co
            if is_collar:
                # Map the collar band radially across the Sortitoutsi printed collar trim (r=43..53 px around 512,595):
                # band top edge (collar_t = 1) on the inner radius, rim edge (collar_t = 0) on the outer radius.
                r_px = lerp(53.0, 43.0, clamp01(v[collar_t_layer]))
                ang = math.atan2(-(p.y - neck["cy"]), p.x - neck["cx"])
                x_px, y_px = 512.0 + r_px * math.cos(ang), 595.0 + r_px * math.sin(ang)
            elif side is not None:
                sh, d, e_top, e_front = sleeve_frame[side]
                c_rel = c - sh
                rel = p - sh
                ang_c = math.atan2(c_rel.dot(e_front), c_rel.dot(e_top))
                ang_l = math.atan2(rel.dot(e_front), rel.dot(e_top))
                ang = ang_c + ((ang_l - ang_c + math.pi) % (2.0 * math.pi) - math.pi)
                y_px = lerp(420.0, 710.0, 0.5 + ang / (2.0 * math.pi))
                t_len = rel.dot(d) / SLEEVE_LEN_M
                if t_len >= 0.0:
                    off = 188.0 * t_len
                else:
                    # Cap behind the shoulder pivot: squeezed into SLEEVE_CAP_SOFT_PX (value and slope match at 0) so it
                    # stays clear of the collar ring; u / (1 + u) compresses the tip far less than tanh.
                    u = -188.0 * t_len / SLEEVE_CAP_SOFT_PX
                    off = -SLEEVE_CAP_SOFT_PX * u / (1.0 + u)
                x_px = 582.0 + off if side == "l" else 442.0 - off
                st = sleeve_stats[side]
                st["t_min"], st["t_max"] = min(st["t_min"], t_len), max(st["t_max"], t_len)
                st["y_min"], st["y_max"] = min(st["y_min"], y_px), max(st["y_max"], y_px)
            elif c.y < -0.005:
                # Front panel, round-12 map: it still clamps the shoulder tops above z 1.46 (wiki/known-defects.md).
                x_px = lerp(358.0, 666.0, clamp01((p.x + torso_half_w) / (2.0 * torso_half_w)))
                y_px = lerp(656.0, 996.0, clamp01((1.460 - p.z) / (1.460 - z_hem)))
            else:
                # Back panel, round-12 map: clamps above z 1.49.
                x_px = lerp(358.0, 666.0, clamp01((p.x + torso_half_w) / (2.0 * torso_half_w)))
                y_px = lerp(538.0, 140.0, clamp01((1.490 - p.z) / (1.490 - z_hem)))
            loop[uv_layer].uv = px_to_uv(x_px, y_px)

    for sd, st in sleeve_stats.items():
        print(
            f"[jersey_uv] sleeve {sd}: t_len=[{st['t_min']:.3f}, {st['t_max']:.3f}] "
            f"rows=[{st['y_min']:.1f}, {st['y_max']:.1f}] (band 420-710)"
        )

    # Collapse / flip check per region: signed UV area over 3D area. Sleeve collapse is gated (the sleeve smear this
    # map fixes). The torso keeps the round-12 panel map, whose shoulder-top collapse and flank flips are known
    # defects, so it is only reported; sleeve flips sit on faces turned toward the arm axis (armpit wall).
    regions: dict = {}
    for f, c, is_collar, side in info:
        if is_collar:
            continue
        area_3d = f.calc_area()
        if area_3d < 1e-10:
            continue
        uvs = [lp[uv_layer].uv for lp in f.loops]
        signed = 0.5 * sum(uvs[k].x * uvs[k - 1].y - uvs[k - 1].x * uvs[k].y for k in range(len(uvs)))
        where = ""
        if side is not None:
            sh, d, _, _ = sleeve_frame[side]
            c_rel = c - sh
            radial = c_rel - d * c_rel.dot(d)
            where = ("cap" if c_rel.dot(d) < 0.0 else "arm") + ("_facing_axis" if f.normal.dot(radial) < 0.0 else "")
        regions.setdefault(side or "torso", []).append((signed / area_3d, where))
    for key, items in regions.items():
        med = sorted(abs(r) for r, _ in items)[len(items) // 2]
        sign = 1.0 if sum(1 for r, _ in items if r > 0) * 2 >= len(items) else -1.0
        collapsed = sum(1 for r, _ in items if abs(r) < 0.02 * med)
        where_counts: dict = {}
        for r, w in items:
            if abs(r) >= 0.02 * med and r * sign < 0:
                where_counts[w] = where_counts.get(w, 0) + 1
        gated = key != "torso"
        print(
            f"[jersey_uv] check {key}: faces={len(items)} collapsed={collapsed} (gated={gated}) "
            f"flipped={sum(where_counts.values())} flipped_where={where_counts or '-'}"
        )
        if gated and collapsed > JERSEY_UV_BAD_MAX_FRAC * len(items):
            raise RuntimeError(f"jersey UV check {key}: {collapsed} collapsed of {len(items)} faces")

    print(f"[jersey_uv] torso_half_w={torso_half_w:.4f} torso faces={len(torso_faces)}")
    bm.to_mesh(jersey_obj.data)
    bm.free()
    jersey_obj.data.update()


def build_jersey_mesh(
    human_obj: bpy.types.Object,
    joints: dict[str, mathutils.Vector],
    neck: dict,
    skin_ref_obj: bpy.types.Object,
    hem_z: float = HEM_Z_M,
    drape_tag: str | None = None,
) -> bpy.types.Object:
    """Fitted offset shell of the real torso + short-sleeve surface with a crew neckline and rolled collar band."""
    arm_groups = {
        side: [vg.index for vg in human_obj.vertex_groups if vg.name.endswith(f"_{side}") and vg.name.startswith(ARM_GROUP_PREFIXES)]
        for side in "lr"
    }

    def clip_region(bm: bmesh.types.BMesh) -> None:
        # Rough pre-clip only (longer sleeve, lower hem, no neckline); the exact cuts happen on the finished shell.
        for _, fn in kit_clip_functions(joints, None, slack=PRECLIP_SLACK_M, sleeves=False, hem_z=hem_z):
            clip_by_function(bm, fn, CUT_NONE)
        for _, fn in sleeve_cut_fns(lambda: bm, joints, arm_groups, PRECLIP_SLACK_M):
            clip_by_vertex_values(bm, fn, CUT_NONE)
        keep_largest_component(bm)

    def hem_gap(co: mathutils.Vector, nrm: mathutils.Vector) -> float:
        # Untucked jersey hangs a little proud of the shorts waistband below the hips.
        # Above z 1.30 the shoulder gap is below JERSEY_GAP_M, so this flare goes negative there (intended).
        return JERSEY_HEM_EXTRA_M * (1.0 - smoothstep((co.z - hem_z) / 0.12)) + (jersey_gap_m(co.z) - JERSEY_GAP_M)

    def finish_shell(bm: bmesh.types.BMesh, skin_tree: mathutils.bvhtree.BVHTree) -> None:
        bm.verts.ensure_lookup_table()
        # 1. Tent the shell over the body (outward-only smoothing), armpit slot included.
        tent_shell(bm, skin_tree, joints, lambda p: jersey_gap_m(p.z) + hem_gap(p, None))
        # Bridge lower-back glute cleft so cloth drapes smoothly across the back hem
        back_verts = [v for v in bm.verts if v.co.y > 0.04 and v.co.z < 1.08]
        if back_verts:
            center_cleft = [v for v in back_verts if abs(v.co.x) < 0.055]
            if center_cleft:
                for _ in range(12):
                    bmesh.ops.smooth_vert(bm, verts=center_cleft, factor=0.5, use_axis_x=True, use_axis_y=True, use_axis_z=False)
            for z0 in [0.86 + 0.015 * i for i in range(15)]:
                band = [v for v in back_verts if z0 <= v.co.z < z0 + 0.015]
                peaks = [v.co.y for v in band if 0.045 <= abs(v.co.x) <= 0.11]
                if not peaks:
                    continue
                y_peak = sorted(peaks)[int(0.95 * (len(peaks) - 1))]
                for v in band:
                    if abs(v.co.x) < 0.095 and v.co.y < y_peak:
                        w = 1.0 - smoothstep((abs(v.co.x) - 0.055) / 0.040)
                        v.co.y += (y_peak - v.co.y) * w
            for _ in range(12):
                bmesh.ops.smooth_vert(bm, verts=back_verts, factor=0.5, use_axis_x=True, use_axis_y=True, use_axis_z=False)
        bm.normal_update()
        # 2. Neckline curve measured on the tented shell, then exact cuts: sleeve and hem planes, neck prism.
        set_neckline_params(neck, mathutils.bvhtree.BVHTree.FromBMesh(bm), skin_tree)
        for tag, fn in kit_clip_functions(joints, neck, sleeves=False, hem_z=hem_z):
            clip_by_function(bm, fn, tag)
        for tag, fn in sleeve_cut_fns(lambda: bm, joints, arm_groups):
            clip_by_vertex_values(bm, fn, tag)
        keep_largest_component(bm)
        # 3. Relax every cut edge along the surface; sleeve and hem edges stay on their planes.
        planes = {CUT_HEM: ((0.0, 0.0, hem_z), mathutils.Vector((0.0, 0.0, 1.0)))}
        for side, tag in (("l", CUT_SLEEVE), ("r", CUT_SLEEVE_R)):
            sh = joints[f"upperarm_{side}"]
            d = (joints[f"lowerarm_{side}"] - sh).normalized()
            planes[tag] = (sh + d * SLEEVE_LEN_M, d)
        for tag, plane in planes.items():
            relax_cut_boundary(bm, tag, (mathutils.Vector(plane[0]), plane[1]))
        relax_cut_boundary(bm, CUT_NECK, None, iters=6)
        # 4. Keep fabric clear of the body after the relaxation.
        pos = [v.co.copy() for v in bm.verts]
        enforce_min_gap(pos, range(len(pos)), skin_tree, [min(SHELL_MIN_GAP_M, 0.0059)] * len(pos))
        for v, c in zip(bm.verts, pos):
            if (v.co - c).length > 1e-9:
                v.co = c
        bm.normal_update()
        add_crew_collar(bm, neck, skin_tree)

    jersey_obj = extract_anatomical_shell_by_predicate(
        human_obj,
        "JerseyMesh",
        lambda f: True,
        offset_m=JERSEY_GAP_M,
        smooth_iters=1,
        flare_fn=hem_gap,
        post_bm_fn=clip_region,
        after_offset_fn=finish_shell,
        clearance_ref=skin_ref_obj,
    )
    project_jersey_uvs(jersey_obj, joints, neck, hem_z=hem_z)
    keep_flat_part(jersey_obj, "jersey")
    if drape_tag:
        apply_kit_drape(jersey_obj, drape_tag, skin_ref_obj)
    add_solidify_rim(jersey_obj, JERSEY_THICKNESS_M)
    return jersey_obj


def apply_shorts_uvs(obj: bpy.types.Object, z_top: float, z_bot: float) -> None:
    """Sortitoutsi kit-texture UVs for shorts: two cylindrical leg maps (left x>=0, right x<0), v from z_top to z_bot."""
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    uv_layer = bm.loops.layers.uv.verify()

    for f in bm.faces:
        c = f.calc_center_median()
        is_left = c.x >= 0.0
        leg_cx = 0.105 if is_left else -0.105
        face_side = 1.0 if c.y <= 0.0 else -1.0
        for loop in f.loops:
            p = loop.vert.co
            t_z = clamp01((z_top - p.z) / (z_top - z_bot))
            y_px = lerp(788.0, 1016.0, t_z)
            dx = (p.x - leg_cx) if is_left else -(p.x - leg_cx)
            dy = -p.y
            ang = math.atan2(dy, dx)
            a_norm = ang / math.pi
            # The panel ends meet on the inside of the leg. A face across that line stays on the side of its centre.
            if abs(a_norm) > 0.5 and a_norm * face_side < 0.0:
                a_norm = face_side
            aa = abs(a_norm)
            s_a = min(aa, 0.65) * 1.22 + max(0.0, aa - 0.65) * ((1.0 - 0.65 * 1.22) / 0.35)
            t_u = clamp01(0.5 + math.copysign(s_a, a_norm) * 0.46)
            # The two shorts panels are mirror images (logos at x 220 and 804), so the left leg runs right to left.
            x_px = lerp(1010.0, 698.0, t_u) if is_left else lerp(14.0, 326.0, t_u)
            loop[uv_layer].uv = px_to_uv(x_px, y_px)

    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()


def build_shorts_mesh(human_obj: bpy.types.Object) -> bpy.types.Object:
    def pred(f: bmesh.types.BMFace) -> bool:
        c = f.calc_center_median()
        return 0.590 <= c.z <= 1.005 and abs(c.x) <= 0.270

    def post_clean(bm: bmesh.types.BMesh) -> None:
        bisect_clean_plane(bm, (0.0, 0.0, 0.962), (0.0, 0.0, 1.0), clear_outer=True, clear_inner=False)
        bisect_clean_plane(bm, (0.0, 0.0, 0.630), (0.0, 0.0, 1.0), clear_outer=False, clear_inner=True)

    def flare(co: mathutils.Vector, nrm: mathutils.Vector) -> float:
        hem_t = clamp01((0.76 - co.z) / 0.13)
        ang = math.atan2(co.y, abs(co.x) - 0.10)
        fold = 0.0024 * math.sin(ang * 5.0) * hem_t
        waistband = 0.0025 if co.z > 0.93 else 0.0
        return 0.007 * hem_t + fold + waistband

    shorts_obj = extract_anatomical_shell_by_predicate(
        human_obj, "ShortsMesh", pred, offset_m=0.0085, smooth_iters=2, flare_fn=flare, post_bm_fn=post_clean
    )
    add_solidify_rim(shorts_obj, 0.0028)

    apply_shorts_uvs(shorts_obj, z_top=0.985, z_bot=SHORTS_Z_BOT_GENERATED)
    return shorts_obj


LAST_SHORTS_METRICS: dict = {}  # filled by build_artist_shorts_mesh, copied into build_player_variant's report entry


def _shorts_metrics_summary(M: dict, tri_count: int) -> dict:
    """JSON-safe subset of fit_shorts_geometry metrics: poke-through, waistband gap, hem, self-intersections, tri count."""
    keep = {"tris": tri_count, "poke_through": M.get("poke_through"), "waistband_gap": M.get("waistband_gap"),
            "hem": M.get("hem"), "self_intersections": M.get("self_intersections")}
    return json.loads(json.dumps(keep, default=lambda o: o.item() if hasattr(o, "item") else str(o)))


def build_artist_jersey_mesh(
    human_obj: bpy.types.Object,
    shorts_obj: bpy.types.Object,
    joints: dict[str, mathutils.Vector],
    neck: dict,
) -> bpy.types.Object:
    """Artist jersey: fit `downloads/free_tee_design.glb` to human_obj with Sortitoutsi kit UVs."""
    if not ARTIST_JERSEY_GLB.is_file():
        raise FileNotFoundError(f"artist jersey GLB missing: {ARTIST_JERSEY_GLB}")
    fit_dir = str(Path(__file__).resolve().parent)
    if fit_dir not in sys.path:
        sys.path.insert(0, fit_dir)
    import fit_artist_garment

    joint_pts = {k: (float(v.x), float(v.y), float(v.z)) for k, v in joints.items()}
    verts, tris, loop_uvs, metrics = fit_artist_garment.fit_artist_jersey_geometry(
        human_obj,
        ARTIST_JERSEY_GLB,
        (float(neck["cx"]), float(neck["cy"])),
        float(joints["neck_01"].z),
        joints=joint_pts,
        shorts_obj=shorts_obj,
    )
    print(f"[artist-jersey] {metrics}")
    me = bpy.data.meshes.new("JerseyMesh")
    me.from_pydata([tuple(float(c) for c in v) for v in verts], [], [tuple(int(i) for i in t) for t in tris])
    me.update()
    uv_layer = me.uv_layers.new(name="UVMap")
    uv_data = uv_layer.data
    for pi, p in enumerate(me.polygons):
        for ci, li in enumerate(p.loop_indices):
            uv_data[li].uv = (float(loop_uvs[pi, ci, 0]), float(loop_uvs[pi, ci, 1]))
    for m in human_obj.data.materials:
        me.materials.append(m)
    me.shade_smooth()
    obj = bpy.data.objects.new("JerseyMesh", me)
    bpy.context.collection.objects.link(obj)
    return obj


def build_artist_shorts_mesh(human_obj: bpy.types.Object, male: bool = False) -> bpy.types.Object:
    """Artist shorts: the fit of the Style3D GLB to human_obj (posed and head-free, as build_player_variant
    leaves it), then the same Sortitoutsi kit UVs as the generated shorts. Weights are bound by build_player_variant."""
    if not ARTIST_SHORTS_GLB.is_file():
        raise FileNotFoundError(f"artist shorts GLB missing: {ARTIST_SHORTS_GLB}")
    fit_dir = str(Path(__file__).resolve().parent)
    if fit_dir not in sys.path:
        sys.path.insert(0, fit_dir)
    import fit_artist_garment

    verts, tris, _metrics = fit_artist_garment.fit_shorts_geometry(human_obj, ARTIST_SHORTS_GLB,
                                                                  **dict(ARTIST_SHORTS_FIT, **({"ease_loose": ARTIST_SHORTS_LOOSE_MALE} if male else {})))
    LAST_SHORTS_METRICS.clear()
    LAST_SHORTS_METRICS.update(_shorts_metrics_summary(_metrics, len(tris)))
    me = bpy.data.meshes.new("ShortsMesh")
    me.from_pydata([tuple(float(c) for c in v) for v in verts], [], [tuple(int(i) for i in t) for t in tris])
    me.update()
    # Name the layer: bmesh verify() on a mesh without one creates "Float2", which the join leaves off UVMap.
    me.uv_layers.new(name="UVMap")
    for m in human_obj.data.materials:
        me.materials.append(m)
    me.shade_smooth()
    obj = bpy.data.objects.new("ShortsMesh", me)
    bpy.context.collection.objects.link(obj)
    part_shorts_legs(obj, human_obj)
    apply_shorts_uvs(obj, z_top=float(verts[:, 2].max()), z_bot=ARTIST_SHORTS_FIT["hem_z"])
    return obj


def shorts_leg_sides(obj: bpy.types.Object, soft_m: float = 0.06) -> dict[int, tuple[float, float]]:
    """{point: (+1 left leg or -1 right leg, 0 at the crotch to 1 from soft_m below it)} for the points of the shorts below the crotch.

    The inner walls of the legs lie close together at the middle, so the side comes from the leg a point is sewn to, not from its x."""
    co = [v.co for v in obj.data.vertices]
    for step in range(20):  # the seam ends up to a few millimetres below the height the fit aims at
        crotch = ARTIST_SHORTS_FIT["crotch_z"] - 0.002 * step
        parent = {i: i for i, c in enumerate(co) if c.z < crotch}

        def find(i: int) -> int:
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        for e in obj.data.edges:
            a, b = e.vertices
            if a in parent and b in parent:
                parent[find(a)] = find(b)
        legs: dict[int, list[int]] = {}
        for i in parent:
            legs.setdefault(find(i), []).append(i)
        sizes = sorted((len(p) for p in legs.values()), reverse=True)
        if len(sizes) >= 2 and sizes[1] > 200:
            break
    else:
        raise RuntimeError(f"shorts have no two legs: pieces of {sizes[:4]} points below {crotch:.3f} m")
    print(f"[shorts] legs part at {crotch:.3f} m, {sizes[:4]} points")
    out: dict[int, tuple[float, float]] = {}
    for points in legs.values():
        side = 1.0 if sum(co[i].x for i in points) >= 0.0 else -1.0
        for i in points:
            t = clamp01((crotch - co[i].z) / soft_m)
            out[i] = (side, t * t * (3.0 - 2.0 * t))
    return out


def spread_crotch_weights(obj: bpy.types.Object, rounds: int = 24) -> None:
    """Evens out the bone weights around the crotch along the cloth, so that a high kick stretches a hand's width of it and not one row of
    faces between the two legs. The inner walls only meet at the seam, so they don't mix below it."""
    me = obj.data
    co = np.array([v.co[:] for v in me.vertices])
    crotch = ARTIST_SHORTS_FIT["crotch_z"]

    def ramp(t: np.ndarray) -> np.ndarray:
        t = np.clip(t, 0.0, 1.0)
        return t * t * (3.0 - 2.0 * t)

    share = ramp((0.10 - np.abs(co[:, 0])) / 0.04) * ramp((co[:, 2] - crotch + 0.09) / 0.04) * ramp((crotch + 0.12 - co[:, 2]) / 0.05)
    weights = np.zeros((len(co), len(obj.vertex_groups)))
    for v in me.vertices:
        for g in v.groups:
            weights[v.index, g.group] = g.weight
    ends = np.array([e.vertices[:] for e in me.edges])
    count = np.bincount(ends.ravel(), minlength=len(co)).reshape(-1, 1)
    before = np.abs(weights[ends[:, 0]] - weights[ends[:, 1]]).max(axis=1)
    for _ in range(rounds):
        near = np.zeros_like(weights)
        np.add.at(near, ends[:, 0], weights[ends[:, 1]])
        np.add.at(near, ends[:, 1], weights[ends[:, 0]])
        weights += 0.5 * share[:, None] * (near / np.maximum(count, 1) - weights)
    after = np.abs(weights[ends[:, 0]] - weights[ends[:, 1]]).max(axis=1)
    print(f"[shorts] edges with a weight jump over 0.5: {(before > 0.5).sum()} -> {(after > 0.5).sum()}, largest {before.max():.2f} -> {after.max():.2f}")
    for i in np.flatnonzero(share > 0.0):
        for g in obj.vertex_groups:
            w = float(weights[i, g.index])
            if w > 1e-4:
                g.add([int(i)], w, "REPLACE")
            else:
                g.remove([int(i)])


def part_shorts_legs(obj: bpy.types.Object, human_obj: bpy.types.Object) -> None:
    """Narrows each leg of the shorts from the inside until its inner wall lies SHORTS_INNER_GAP_M off the thigh. The outer side stays.

    The fit keeps the same distance all around the thigh, which leaves no gap to see between the legs."""
    legs = shorts_leg_sides(obj, soft_m=0.025)
    co = np.array([v.co[:] for v in obj.data.vertices])
    skin = np.array([v.co[:] for v in human_obj.data.vertices])
    skin = skin[np.abs(skin[:, 0]) < 0.25]
    for side in (1.0, -1.0):
        ids = np.array([i for i, (s, _) in legs.items() if s == side])
        share = np.array([legs[i][1] for i in ids])
        out, z = side * co[ids, 0], co[ids, 2]
        bins = np.arange(z.min(), z.max(), 0.01)
        thigh = skin[side * skin[:, 0] > 0.0]
        rows = []
        for b in bins:
            wall, leg = out[np.abs(z - b) < 0.010], side * thigh[np.abs(thigh[:, 2] - b) < 0.010, 0]
            rows.append((wall.min(), wall.max(), leg.min()) if len(wall) > 5 and len(leg) > 5 else (np.nan,) * 3)
        rows = np.array(rows)
        good = ~np.isnan(rows[:, 0])
        inner, outer, leg = (np.interp(z, bins[good], np.convolve(np.pad(rows[good, k], 2, "edge"), np.ones(5) / 5, "valid")) for k in range(3))
        want = np.maximum(leg - SHORTS_INNER_GAP_M, SHORTS_MIDDLE_GAP_M)
        k = np.where(want > inner, (outer - want) / (outer - inner), 1.0)
        co[ids, 0] = side * (outer - (outer - out) * (1.0 + (k - 1.0) * share))
    obj.data.vertices.foreach_set("co", co.reshape(-1))
    obj.data.update()


def build_socks_mesh(human_obj: bpy.types.Object) -> bpy.types.Object:
    def pred(f: bmesh.types.BMFace) -> bool:
        c = f.calc_center_median()
        return 0.065 <= c.z <= 0.465 and 0.04 <= abs(c.x) <= 0.28

    def post_clean(bm: bmesh.types.BMesh) -> None:
        bisect_clean_plane(bm, (0.0, 0.0, 0.436), (0.0, 0.0, 1.0), clear_outer=True, clear_inner=False)
        bisect_clean_plane(bm, (0.0, 0.0, 0.086), (0.0, 0.0, 1.0), clear_outer=False, clear_inner=True)

    def cuff(co: mathutils.Vector, nrm: mathutils.Vector) -> float:
        return 0.0038 if co.z > 0.398 else 0.0

    socks_obj = extract_anatomical_shell_by_predicate(
        human_obj, "SocksMesh", pred, offset_m=0.0045, smooth_iters=1, flare_fn=cuff, post_bm_fn=post_clean
    )
    add_solidify_rim(socks_obj, 0.0022)

    bm = bmesh.new()
    bm.from_mesh(socks_obj.data)
    uv_layer = bm.loops.layers.uv.verify()
    z_top = 0.445
    z_bot = 0.055

    left_xs = [v.co.x for v in bm.verts if v.co.x > 0.04 and v.co.z > 0.20]
    right_xs = [v.co.x for v in bm.verts if v.co.x < -0.04 and v.co.z > 0.20]
    left_ys = [v.co.y for v in bm.verts if v.co.x > 0.04 and v.co.z > 0.20]
    right_ys = [v.co.y for v in bm.verts if v.co.x < -0.04 and v.co.z > 0.20]
    cx_l = sum(left_xs) / max(1, len(left_xs))
    cx_r = sum(right_xs) / max(1, len(right_xs))
    cy_l = sum(left_ys) / max(1, len(left_ys))
    cy_r = sum(right_ys) / max(1, len(right_ys))

    for f in bm.faces:
        c = f.calc_center_median()
        is_left = c.x >= 0.0
        leg_cx = cx_l if is_left else cx_r
        leg_cy = cy_l if is_left else cy_r
        outward = 1.0 if is_left else -1.0
        angles = [math.atan2((loop.vert.co.x - leg_cx) * outward, leg_cy - loop.vert.co.y) for loop in f.loops]
        if max(angles) - min(angles) > math.pi:     # lies across the back of the leg, where the angle jumps
            angles = [a + math.tau if a < 0.0 else a for a in angles]
        for loop, ang in zip(f.loops, angles):
            p = loop.vert.co
            t_z = clamp01((z_top - p.z) / (z_top - z_bot))
            y_px = lerp(436.0, 692.0, t_z)
            t_u = clamp01(0.5 + (ang / math.pi) * 0.45)
            x_px = lerp(794.0, 1016.0, t_u) if is_left else lerp(8.0, 230.0, t_u)
            loop[uv_layer].uv = px_to_uv(x_px, y_px)

    bm.to_mesh(socks_obj.data)
    bm.free()
    socks_obj.data.update()
    return socks_obj


def build_boots_mesh(human_obj: bpy.types.Object) -> bpy.types.Object:
    """Build sleek sculpted football boots (contoured upper + ankle collar + tongue + 10 studs)."""
    def pred(f: bmesh.types.BMFace) -> bool:
        c = f.calc_center_median()
        return c.z <= 0.106 and abs(c.x) >= 0.04

    raw_boots = extract_anatomical_shell_by_predicate(human_obj, "BootsRawTemp", pred, offset_m=0.0085, smooth_iters=2)

    bm = bmesh.new()
    uv_layer = bm.loops.layers.uv.new("UVMap")

    raw_bm = bmesh.new()
    raw_bm.from_mesh(raw_boots.data)
    for side_sign in (-1.0, 1.0):
        side_pts = [v.co.copy() for v in raw_bm.verts if (v.co.x * side_sign) > 0.03]
        if len(side_pts) < 8:
            continue
        sub_bm = bmesh.new()
        for p in side_pts:
            pz = max(0.014, min(0.104, p.z))
            sub_bm.verts.new((p.x, p.y, pz))
        res = bmesh.ops.convex_hull(sub_bm, input=list(sub_bm.verts))
        hull_geom = set(res["geom"])
        non_hull = [v for v in sub_bm.verts if v not in hull_geom]
        if non_hull:
            bmesh.ops.delete(sub_bm, geom=non_hull, context="VERTS")
        bmesh.ops.subdivide_edges(sub_bm, edges=list(sub_bm.edges), cuts=2, use_grid_fill=True)
        for _ in range(3):
            bmesh.ops.smooth_vert(sub_bm, verts=list(sub_bm.verts), factor=0.32, use_axis_x=True, use_axis_y=True, use_axis_z=True)

        min_y = min(v.co.y for v in sub_bm.verts)
        max_y = max(v.co.y for v in sub_bm.verts)
        cx = sum(v.co.x for v in sub_bm.verts) / len(sub_bm.verts)
        cy = sum(v.co.y for v in sub_bm.verts) / len(sub_bm.verts)
        boot_len = max(0.15, max_y - min_y)

        for v in sub_bm.verts:
            rx, ry = v.co.x - cx, v.co.y - cy
            rlen = math.hypot(rx, ry)
            if rlen > 1e-4:
                v.co.x += (rx / rlen) * 0.0040
                v.co.y += (ry / rlen) * 0.0040
            # Sleeker contoured toe box and rounded heel/tongue silhouette
            t_toe = clamp01((v.co.y - min_y) / boot_len)  # 0 at toe, 1 at heel
            v.co.z = max(0.013, v.co.z)
            if v.co.z > 0.042:
                if t_toe < 0.35:
                    max_toe_z = 0.036 + 0.046 * math.sin(0.5 * math.pi * (t_toe / 0.35))
                    v.co.z = min(v.co.z, max_toe_z)
                elif t_toe > 0.80:
                    v.co.z = max(v.co.z, 0.094)
                else:
                    v.co.z += 0.002

        # 10 firm-ground studs (6 forefoot, 4 heel) spanning z=0.000..0.015
        stud_offsets = [
            (-0.022, lerp(min_y, max_y, 0.14)),
            (0.022, lerp(min_y, max_y, 0.14)),
            (-0.028, lerp(min_y, max_y, 0.28)),
            (0.028, lerp(min_y, max_y, 0.28)),
            (-0.026, lerp(min_y, max_y, 0.42)),
            (0.026, lerp(min_y, max_y, 0.42)),
            (-0.022, lerp(min_y, max_y, 0.78)),
            (0.022, lerp(min_y, max_y, 0.78)),
            (-0.020, lerp(min_y, max_y, 0.91)),
            (0.020, lerp(min_y, max_y, 0.91)),
        ]
        for dx, sy in stud_offsets:
            sx = cx + dx * side_sign
            mat = mathutils.Matrix.Translation((sx, sy, 0.0075))
            bmesh.ops.create_cone(
                sub_bm,
                cap_ends=True,
                cap_tris=False,
                segments=6,
                radius1=0.007,
                radius2=0.0045,
                depth=0.015,
                matrix=mat,
            )

        vert_map = {}
        for v in sub_bm.verts:
            vert_map[v] = bm.verts.new(v.co)
        for f in sub_bm.faces:
            nf = bm.faces.new([vert_map[v] for v in f.verts])
            nf.smooth = True
        sub_bm.free()

    raw_bm.free()
    bpy.data.objects.remove(raw_boots, do_unlink=True)

    for f in bm.faces:
        f.smooth = True
        for loop in f.loops:
            loop[uv_layer].uv = (clamp01(loop.vert.co.x + 0.5), clamp01(loop.vert.co.y + 0.5))

    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    boot_mesh = bpy.data.meshes.new("BootsMesh")
    bm.to_mesh(boot_mesh)
    bm.free()
    boots_obj = bpy.data.objects.new("BootsMesh", boot_mesh)
    bpy.context.collection.objects.link(boots_obj)
    return boots_obj


def thin_hidden_skin(bm: bmesh.types.BMesh, joints: dict[str, mathutils.Vector]) -> None:
    """Pulls the skin inside the sleeves towards the bone, from nothing at the edge of the cloth to SKIN_THINNER_M 8 cm further in."""
    arms = [(joints[f"upperarm_{s}"], (joints[f"lowerarm_{s}"] - joints[f"upperarm_{s}"]).normalized()) for s in ("l", "r")]
    for v in bm.verts:
        if v.co.z < 1.0:
            continue
        top, along = arms[0] if v.co.x * arms[0][0].x > 0.0 else arms[1]
        a = (v.co - top).dot(along)
        out = v.co - top - along * a
        inside = SLEEVE_LEN_M - a
        if 0.005 < inside < SKIN_IN_SLEEVE_M + 0.03 and 0.02 < out.length < SLEEVE_CLIP_RADIUS_M + 0.04:
            t = min((inside - 0.005) / 0.075, 1.0)
            v.co -= out.normalized() * SKIN_THINNER_M * t * t * (3.0 - 2.0 * t)


def trim_covered_skin(
    human_obj: bpy.types.Object,
    joints: dict[str, mathutils.Vector],
    neck: dict,
    keep_upper_z: float | None = None,
    hem_z: float = HEM_Z_M,
    longer: bool = False,
) -> int:
    """Delete skin only where jersey or shorts fully cover it, keeping SKIN_MARGIN_M of skin inside every kit edge. With longer, arms
    go on deeper and get a little thinner there: a camera that looks into a wide sleeve saw the skin end in teeth."""
    bm_b = bmesh.new()
    bm_b.from_mesh(human_obj.data)
    bm_b.verts.ensure_lookup_table()
    bm_b.faces.ensure_lookup_table()
    tagged_fns = kit_clip_functions(joints, neck, hem_z=hem_z)
    clip_fns = [fn for _, fn in tagged_fns]
    margins = [SKIN_IN_SLEEVE_M if longer and tag in (CUT_SLEEVE, CUT_SLEEVE_R) else SKIN_MARGIN_M for tag, _ in tagged_fns]

    inside = [all(fn(v.co) <= 0.0 for fn in clip_fns) for v in bm_b.verts]
    seed = min(
        (v for v in bm_b.verts if inside[v.index]),
        key=lambda v: (v.co - mathutils.Vector((0.0, -0.11, 1.2))).length,
    )
    in_kit = [False] * len(bm_b.verts)
    in_kit[seed.index] = True
    stack = [seed]
    while stack:
        cur = stack.pop()
        for e in cur.link_edges:
            w = e.other_vert(cur)
            if inside[w.index] and not in_kit[w.index]:
                in_kit[w.index] = True
                stack.append(w)
    jersey_deep = [
        in_kit[v.index] and all(fn(v.co) <= -m for fn, m in zip(clip_fns, margins)) for v in bm_b.verts
    ]
    if longer:  # strong arms are wider than SLEEVE_CLIP_RADIUS_M on the side of the chest, there only the weights tell that it is the arm
        dvert = bm_b.verts.layers.deform.active
        arm_idx = [g.index for g in human_obj.vertex_groups if g.name.startswith(ARM_GROUP_PREFIXES)]
        for v in bm_b.verts:
            if jersey_deep[v.index] and sum(v[dvert].get(i, 0.0) for i in arm_idx) >= 0.5:
                top = joints["upperarm_l" if v.co.x * joints["upperarm_l"].x > 0.0 else "upperarm_r"]
                low = joints["lowerarm_l" if v.co.x * joints["lowerarm_l"].x > 0.0 else "lowerarm_r"]
                jersey_deep[v.index] = (v.co - top).dot((low - top).normalized()) <= SLEEVE_LEN_M - SKIN_IN_SLEEVE_M

    def under_shorts(co: mathutils.Vector) -> bool:
        return 0.630 + SKIN_MARGIN_M <= co.z <= 0.962 - SKIN_MARGIN_M and abs(co.x) <= 0.270 - SKIN_MARGIN_M

    del_faces = []
    for f in bm_b.faces:
        c = f.calc_center_median()
        if keep_upper_z is not None and (c.z > keep_upper_z or (c.z > 1.05 and abs(c.x) > 0.14)):
            continue
        if all(jersey_deep[v.index] or under_shorts(v.co) for v in f.verts):
            del_faces.append(f)
        elif f.calc_center_median().z < 0.405:  # lower legs and feet are replaced by socks and boots
            del_faces.append(f)
    if del_faces:
        bmesh.ops.delete(bm_b, geom=del_faces, context="FACES")
    loose = [v for v in bm_b.verts if not v.link_faces]
    if loose:
        bmesh.ops.delete(bm_b, geom=loose, context="VERTS")
    if longer:
        thin_hidden_skin(bm_b, joints)
    bm_b.normal_update()
    for f in bm_b.faces:
        f.smooth = True
    bm_b.to_mesh(human_obj.data)
    bm_b.free()
    human_obj.data.update()
    return len(del_faces)


def transfer_weights_and_bind(src_body: bpy.types.Object, dst_obj: bpy.types.Object) -> None:
    dst_obj.vertex_groups.clear()
    for vg in src_body.vertex_groups:
        dst_obj.vertex_groups.new(name=vg.name)

    mod = dst_obj.modifiers.new("TransferWeights", "DATA_TRANSFER")
    mod.object = src_body
    mod.use_vert_data = True
    mod.data_types_verts = {"VGROUP_WEIGHTS"}
    mod.vert_mapping = "POLYINTERP_NEAREST"
    bpy.context.view_layer.objects.active = dst_obj
    bpy.ops.object.modifier_apply(modifier=mod.name)

    bpy.ops.object.mode_set(mode="WEIGHT_PAINT")
    bpy.ops.object.vertex_group_normalize_all(group_select_mode="ALL", lock_active=False)
    bpy.ops.object.mode_set(mode="OBJECT")


EYE_FRONT_AXIS = mathutils.Vector((0.0, -1.0, 0.0))  # probe eye forward is -Y in Blender default FBX import
EYE_LID_MARGIN_M = 0.0003
EYE_FIT_MAX_MEAN_MM = 0.5
EYE_FIT_MAX_MAX_MM = 1.5
EYE_FIT_ITERS = 300
EYE_REGION_RADIUS_M = 0.06


def _bbox_of(points) -> tuple[mathutils.Vector, mathutils.Vector]:
    lo = mathutils.Vector((min(p[i] for p in points) for i in range(3)))
    hi = mathutils.Vector((max(p[i] for p in points) for i in range(3)))
    return lo, hi


def _mesh_object_from_world(name: str, world_verts: list, polys: list[list[int]]) -> bpy.types.Object:
    """New mesh object (identity transform) from world-space verts and the given polygons."""
    used = sorted({v for f in polys for v in f})
    remap = {v: i for i, v in enumerate(used)}
    me = bpy.data.meshes.new(name)
    me.from_pydata([tuple(world_verts[v]) for v in used], [], [[remap[v] for v in f] for f in polys])
    me.update()
    ob = bpy.data.objects.new(name, me)
    bpy.context.collection.objects.link(ob)
    return ob


def _eye_colour(angle_deg: float) -> tuple[float, float, float, float]:
    if angle_deg < 9.0:
        return (0.01, 0.01, 0.01, 1.0)  # pupil
    if angle_deg < 26.0:
        return (0.20, 0.10, 0.04, 1.0)  # iris
    if angle_deg <= 29.0:
        return (0.06, 0.04, 0.03, 1.0)  # limbal ring
    return (0.85, 0.82, 0.78, 1.0)  # sclera


EYE_FIT_INIT_SCALE = 1.7974 / 1.7199  # body head top / probe head top, metres (round 13 measurement)
EYE_FIT_TOL = 1e-5
EYE_FIT_MIN_GAIN_MM = 0.001  # ICP also needs the mean residual to improve by less than this per iteration to stop
EYE_FRONT_LIMIT_DEG = 70.0
SEG_LASH_MAX_FACES = 8
SEG_LASH_RADIUS_MM = 30.0
SEG_SHELL_RADIUS_MM = 25.0
SEG_MIN_LASH_SHELL_FACES = 100
SEG_CLASS_SLOT = {"SKIN": 0, "OTHER": 1, "LASH": 2, "EYESHELL": 3}


def import_probe_eye_geometry(eyes_fbx: Path):
    """Import the probe FBX, return (world verts, [(poly verts, material index)]) and remove the import again."""
    before_obj = set(bpy.data.objects)
    before_mesh = set(bpy.data.meshes)
    before_arm = set(bpy.data.armatures)
    before_mat = set(bpy.data.materials)
    bpy.ops.import_scene.fbx(filepath=str(eyes_fbx))
    imp_objs = [o for o in bpy.data.objects if o not in before_obj]
    imp_meshes = [o for o in imp_objs if o.type == "MESH"]
    if len(imp_meshes) != 1:
        raise RuntimeError(f"eye FBX must import exactly one mesh, found {len(imp_meshes)}")
    src = imp_meshes[0]
    world = [tuple(src.matrix_world @ v.co) for v in src.data.vertices]
    polys = [(list(p.vertices), p.material_index) for p in src.data.polygons]
    for o in imp_objs:
        bpy.data.objects.remove(o, do_unlink=True)
    for m in set(bpy.data.meshes) - before_mesh:
        bpy.data.meshes.remove(m)
    for a in set(bpy.data.armatures) - before_arm:
        bpy.data.armatures.remove(a)
    for mt in set(bpy.data.materials) - before_mat:
        bpy.data.materials.remove(mt)
    return world, polys


def probe_eye_centres_for_segmentation(head_obj: bpy.types.Object, eyes_fbx: Path) -> list:
    """Probe eye centres at the bbox start placement used by build_eyes_for_head (before any ICP)."""
    world, polys = import_probe_eye_geometry(eyes_fbx)
    skin_idx = {v for vs, mi in polys if mi == 0 for v in vs}
    skin_pts = [mathutils.Vector(world[v]) for v in skin_idx]
    eye_raw = []
    for mi in (3, 4):
        idx = {v for vs, m in polys if m == mi for v in vs}
        lo, hi = _bbox_of([mathutils.Vector(world[v]) for v in idx])
        eye_raw.append((lo + hi) * 0.5)
    body_pts = [head_obj.matrix_world @ v.co for v in head_obj.data.vertices]
    b_lo, b_hi = _bbox_of(body_pts)
    p_lo, p_hi = _bbox_of(skin_pts)
    t0 = mathutils.Vector(((b_lo.x + b_hi.x) * 0.5 - (p_lo.x + p_hi.x) * 0.5,
                           (b_lo.y + b_hi.y) * 0.5 - (p_lo.y + p_hi.y) * 0.5,
                           b_hi.z - p_hi.z))
    return [c + t0 for c in eye_raw]


def _head_face_islands(bm: bmesh.types.BMesh) -> list[list]:
    """Loose parts: faces joined through shared vertices (flood fill)."""
    seen: set[int] = set()
    comps: list[list] = []
    for f0 in bm.faces:
        if f0.index in seen:
            continue
        seen.add(f0.index)
        stack = [f0]
        comp = []
        while stack:
            cur = stack.pop()
            comp.append(cur)
            for v in cur.verts:
                for nf in v.link_faces:
                    if nf.index not in seen:
                        seen.add(nf.index)
                        stack.append(nf)
        comps.append(comp)
    return comps


def segment_head_islands(head_obj: bpy.types.Object, eye_centres: list) -> tuple[dict, dict]:
    """Split the head mesh (as imported, before decimation) into loose islands and classify them.
    EYESHELL islands are deleted. Returns ({'skin','other','lash'}: separate objects, report dict).
    Raises RuntimeError after printing the table when the parts do not look like eye shells and lashes."""
    mw = head_obj.matrix_world.copy()
    bm = bmesh.new()
    bm.from_mesh(head_obj.data)
    bm.faces.ensure_lookup_table()
    bm.faces.index_update()
    comps = _head_face_islands(bm)

    rows = []
    for comp in comps:
        vset = {v for f in comp for v in f.verts}
        pts = [mw @ v.co for v in vset]
        lo, hi = _bbox_of(pts)
        cen = mathutils.Vector((sum(p.x for p in pts) / len(pts),
                                sum(p.y for p in pts) / len(pts),
                                sum(p.z for p in pts) / len(pts)))
        dist_mm = 1000.0 * min((cen - c).length for c in eye_centres)
        rows.append({"faces": len(comp), "verts": len(vset),
                     "bbox_mm": [round(1000.0 * (hi[i] - lo[i]), 2) for i in range(3)],
                     "centroid": cen, "dist_mm": dist_mm, "comp": comp})
    rows.sort(key=lambda r: -r["faces"])
    for i, r in enumerate(rows):
        r["id"] = i
        if i == 0:
            cls = "SKIN"
        elif r["faces"] <= SEG_LASH_MAX_FACES and r["dist_mm"] <= SEG_LASH_RADIUS_MM:
            cls = "LASH"
        elif r["faces"] > SEG_LASH_MAX_FACES and r["dist_mm"] <= SEG_SHELL_RADIUS_MM:
            cls = "EYESHELL"
        else:
            cls = "OTHER"
        r["cls"] = cls

    counts = {k: sum(1 for r in rows if r["cls"] == k) for k in SEG_CLASS_SLOT}
    faces = {k: sum(r["faces"] for r in rows if r["cls"] == k) for k in SEG_CLASS_SLOT}
    print(f"[seg] head islands: {len(rows)}; island counts {counts}; face counts {faces}")

    def _print_row(r: dict) -> None:
        c = r["centroid"]
        print(f"[seg] id {r['id']:5d} cls {r['cls']:8s} faces {r['faces']:6d} verts {r['verts']:6d} "
              f"bbox_mm {r['bbox_mm']} centroid_m ({c.x:.4f}, {c.y:.4f}, {c.z:.4f}) dist_eye_mm {r['dist_mm']:.2f}")

    if len(rows) > 40:
        for r in rows[:15]:
            _print_row(r)
        print("[seg] histogram: faces bucket, islands within 30 mm of an eye centre / elsewhere")
        for lo_f, hi_f, label in ((1, 1, "1"), (2, 8, "2-8"), (9, 50, "9-50"), (51, 500, "51-500"), (501, 10 ** 9, ">500")):
            in_b = [r for r in rows if lo_f <= r["faces"] <= hi_f]
            near = sum(1 for r in in_b if r["dist_mm"] <= 30.0)
            print(f"[seg]   {label:>8}: near {near}, elsewhere {len(in_b) - near}")
    else:
        for r in rows:
            _print_row(r)

    lash_shell = faces["LASH"] + faces["EYESHELL"]
    if counts["EYESHELL"] == 0 or lash_shell < SEG_MIN_LASH_SHELL_FACES:
        bm.free()
        raise RuntimeError(f"[seg] STOP: EYESHELL islands {counts['EYESHELL']}, LASH+EYESHELL faces {lash_shell} "
                           f"(need >= {SEG_MIN_LASH_SHELL_FACES}); parts may be connected to the skin, needs another method")

    temp_names = {"SKIN": "_seg_skin", "OTHER": "_seg_other", "LASH": "_seg_lash", "EYESHELL": "_seg_eyeshell"}
    temp = {}
    head_obj.data.materials.clear()
    for key in ("SKIN", "OTHER", "LASH", "EYESHELL"):
        m = bpy.data.materials.new(temp_names[key])
        temp[key] = m
        head_obj.data.materials.append(m)
    for r in rows:
        for f in r["comp"]:
            f.material_index = SEG_CLASS_SLOT[r["cls"]]
    shell_faces = [f for r in rows if r["cls"] == "EYESHELL" for f in r["comp"]]
    bmesh.ops.delete(bm, geom=shell_faces, context="FACES")
    loose = [v for v in bm.verts if not v.link_faces]
    if loose:
        bmesh.ops.delete(bm, geom=loose, context="VERTS")
    bm.to_mesh(head_obj.data)
    bm.free()
    head_obj.data.update()

    before = set(bpy.data.objects)
    bpy.ops.object.select_all(action="DESELECT")
    head_obj.select_set(True)
    bpy.context.view_layer.objects.active = head_obj
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.separate(type="MATERIAL")
    bpy.ops.object.mode_set(mode="OBJECT")
    cands = [head_obj] + [o for o in bpy.data.objects if o not in before and o.type == "MESH"]

    role_map = {"_seg_skin": ("skin", "Head", (0.76, 0.56, 0.45, 1.0)),
                "_seg_other": ("other", "Head", (0.76, 0.56, 0.45, 1.0)),
                "_seg_lash": ("lash", "Eyelashes", (0.03, 0.02, 0.02, 1.0))}
    pieces: dict = {}
    for ob in cands:
        names = {ob.data.materials[p.material_index].name for p in ob.data.polygons
                 if p.material_index < len(ob.data.materials)}
        if not names:
            bpy.data.objects.remove(ob, do_unlink=True)
            continue
        if len(names) != 1:
            raise RuntimeError(f"[seg] piece {ob.name} has several materials {names}")
        key = names.pop()
        if key not in role_map:
            raise RuntimeError(f"[seg] unexpected piece material {key}")
        role, final_name, rgba = role_map[key]
        ob.data.materials.clear()
        ob.data.materials.append(ensure_material(final_name, rgba))
        for p in ob.data.polygons:
            p.material_index = 0
        if role == "lash":
            for vg in list(ob.vertex_groups):
                ob.vertex_groups.remove(vg)
            hv = ob.vertex_groups.new(name="head")
            hv.add(list(range(len(ob.data.vertices))), 1.0, "REPLACE")
        tag = ob.data.attributes.new(name="seg_lash", type="BOOLEAN", domain="FACE")
        tag.data.foreach_set("value", [role == "lash"] * len(ob.data.polygons))
        ob.name = f"Head_{role}_seg"
        pieces[role] = ob
    for m in temp.values():
        if m.users == 0:
            bpy.data.materials.remove(m)
    if "skin" not in pieces:
        raise RuntimeError("[seg] no skin piece after separation")

    report = {"islands": len(rows), "island_counts": counts, "face_counts": faces}
    print(f"[seg] pieces: {sorted(pieces)}; faces skin {len(pieces['skin'].data.polygons)}, "
          f"other {len(pieces['other'].data.polygons) if 'other' in pieces else 0}, "
          f"lash {len(pieces['lash'].data.polygons) if 'lash' in pieces else 0}")
    return pieces, report


def _dedupe_material_slots(obj: bpy.types.Object) -> None:
    me = obj.data
    uniq: list = []
    remap: dict[int, int] = {}
    for i, m in enumerate(me.materials):
        j = next((k for k, u in enumerate(uniq) if getattr(u, "name", None) == getattr(m, "name", None)), -1)
        if j < 0:
            uniq.append(m)
            j = len(uniq) - 1
        remap[i] = j
    for p in me.polygons:
        p.material_index = remap.get(p.material_index, 0)
    me.materials.clear()
    for m in uniq:
        me.materials.append(m)


def retag_eyelash_faces(obj: bpy.types.Object) -> None:
    """After the final body join, put faces tagged by seg_lash into the Eyelashes slot.
    In the round 13 run the join left the lash faces in Head, so the tag is the source of truth."""
    me = obj.data
    if "seg_lash" not in me.attributes:
        raise RuntimeError("seg_lash attribute missing after join")
    flags = [False] * len(me.polygons)
    me.attributes["seg_lash"].data.foreach_get("value", flags)
    names = [m.name if m else "" for m in me.materials]
    if "Eyelashes" not in names:
        me.materials.append(ensure_material("Eyelashes", (0.03, 0.02, 0.02, 1.0)))
        names.append("Eyelashes")
    lash_i, head_i = names.index("Eyelashes"), names.index("Head")
    for pl, is_lash in zip(me.polygons, flags):
        if is_lash:
            pl.material_index = lash_i
        elif pl.material_index == lash_i:
            pl.material_index = head_i
    me.attributes.remove(me.attributes["seg_lash"])
    print(f"[seg] retagged {sum(flags)} lash faces into Eyelashes")


def _set_line_slots_after_join(obj: bpy.types.Object) -> None:
    """Line mode, after the final body join: set Eyes and LashLine from eye_role (opening and lash-line faces), every
    other face of the head to Head, drop the seg_lash tag and the eye_role attribute."""
    me = obj.data
    if "eye_role" not in me.attributes:
        raise RuntimeError("[line] eye_role attribute missing after join")
    for name in ("Head", "Eyes", "LashLine"):
        if name not in [m.name if m else "" for m in me.materials]:
            me.materials.append(ensure_material(name, (0.03, 0.02, 0.02, 1.0) if name == "LashLine"
                                                else (0.85, 0.82, 0.78, 1.0) if name == "Eyes"
                                                else (0.76, 0.56, 0.45, 1.0)))
    roles = [0] * len(me.polygons)
    me.attributes["eye_role"].data.foreach_get("value", roles)
    names = [m.name if m else "" for m in me.materials]
    slot_of = {EYE_ROLE_SKIN: names.index("Head"), EYE_ROLE_OPEN: names.index("Eyes"),
               EYE_ROLE_LASHLINE: names.index("LashLine")}
    head_i = names.index("Head")
    for pl, r in zip(me.polygons, roles):
        if names[pl.material_index] not in ("Head", "Eyes", "LashLine") and r not in (EYE_ROLE_OPEN, EYE_ROLE_LASHLINE):
            continue  # body, jersey, shorts, socks and boots faces keep their slots
        pl.material_index = slot_of[r] if r in slot_of else head_i
    for attr in ("seg_lash", "eye_role"):
        if attr in me.attributes:
            me.attributes.remove(me.attributes[attr])
    print(f"[line] slots after join: Eyes {sum(1 for p in me.polygons if p.material_index == slot_of[EYE_ROLE_OPEN])}, "
          f"LashLine {sum(1 for p in me.polygons if p.material_index == slot_of[EYE_ROLE_LASHLINE])}")


def assemble_head_pieces(pieces: dict) -> bpy.types.Object:
    """Join skin (decimated), other and lash pieces back into one head object with slots Head and Eyelashes."""
    parts = [pieces[k] for k in ("skin", "other", "lash") if k in pieces]
    bpy.ops.object.select_all(action="DESELECT")
    for p in parts:
        p.select_set(True)
    bpy.context.view_layer.objects.active = pieces["skin"]
    bpy.ops.object.join()
    head = bpy.context.view_layer.objects.active
    head.name = "Head_MetaHuman"
    _dedupe_material_slots(head)
    return head


def build_eyes_for_head(head_obj: bpy.types.Object, eyes_fbx: Path) -> tuple[list[bpy.types.Object], dict, mathutils.bvhtree.BVHTree]:
    """Import probe eyes, align the probe head skin to the body head skin (ICP from EYE_FIT_INIT_SCALE about the
    origin, solving scale and translation), apply that transform to both eyeballs, colour them, and weight them to
    the 'head' group. head_obj must be the skin island only (no eye shells or lashes)."""
    world, polys = import_probe_eye_geometry(eyes_fbx)
    skin_polys = [f for f, mi in polys if mi == 0]
    eye_polys = {"A": [f for f, mi in polys if mi == 3], "B": [f for f, mi in polys if mi == 4]}
    if len(eye_polys["A"]) != 1536 or len(eye_polys["B"]) != 1536:
        raise RuntimeError(f"eye slot face counts are {len(eye_polys['A'])}/{len(eye_polys['B'])}, expected 1536 each")

    skin_obj = _mesh_object_from_world("EyeFit_ProbeHeadSkin_tmp", world, skin_polys)
    eye_objs = [_mesh_object_from_world(f"Eye_{k}", world, eye_polys[k]) for k in ("A", "B")]
    skin_pts = [v.co.copy() for v in skin_obj.data.vertices]
    bpy.data.objects.remove(skin_obj, do_unlink=True)

    # Body head skin surface in world space (skin island only).
    body_pts = [head_obj.matrix_world @ v.co for v in head_obj.data.vertices]
    body_polys = [list(p.vertices) for p in head_obj.data.polygons]
    bvh = mathutils.bvhtree.BVHTree.FromPolygons(body_pts, body_polys)

    # Start: probe placed at the body head scale about the origin, zero translation. ICP solves the rest.
    S = EYE_FIT_INIT_SCALE
    T = mathutils.Vector((0.0, 0.0, 0.0))
    eye_centres_raw = []
    for o in eye_objs:
        lo, hi = _bbox_of([v.co for v in o.data.vertices])
        eye_centres_raw.append((lo + hi) * 0.5)
    skin_cur = [S * p for p in skin_pts]
    eye_centres_cur = [S * c for c in eye_centres_raw]

    # Eye region: probe skin within 6 cm of either eye centre and at or above 2 cm below eye level (mouth excluded).
    z_floor = min(c.z for c in eye_centres_cur) - 0.02
    region = [i for i, p in enumerate(skin_cur)
              if p.z >= z_floor and min((p - c).length for c in eye_centres_cur) <= EYE_REGION_RADIUS_M]
    if len(region) < 50:
        raise RuntimeError(f"eye fit region too small: {len(region)} verts")
    src_pts = [skin_cur[i].copy() for i in region]
    n = len(src_pts)
    init_res = [1000.0 * (p - bvh.find_nearest(p)[0]).length for p in src_pts]
    print(f"[eyes] start: scale {S:.5f}, translation (0, 0, 0), residual mean {sum(init_res) / n:.3f} mm, "
          f"max {max(init_res):.3f} mm over {n} verts")

    fit_iters = 0
    prev_mean_mm = sum(init_res) / n
    for it in range(EYE_FIT_ITERS):
        targets = [bvh.find_nearest(p)[0] for p in src_pts]
        pbar = mathutils.Vector((0.0, 0.0, 0.0))
        qbar = mathutils.Vector((0.0, 0.0, 0.0))
        for p, q in zip(src_pts, targets):
            pbar += p
            qbar += q
        pbar /= n
        qbar /= n
        num = sum((p - pbar).dot(q - qbar) for p, q in zip(src_pts, targets))
        den = sum((p - pbar).length_squared for p in src_pts)
        s = num / den
        t = qbar - s * pbar
        src_pts = [s * p + t for p in src_pts]
        S = s * S
        T = s * T + t
        fit_iters = it + 1
        mean_mm = 1000.0 * sum((p - bvh.find_nearest(p)[0]).length for p in src_pts) / n
        print(f"[eyes] ICP iter {fit_iters:03d}: step scale {s:.7f}, mean residual {mean_mm:.3f} mm")
        # Stop only when the scale has settled AND the residual has stopped falling: the translation can still be
        # converging after the scale settles (male_bt1 and female_bt4 stopped early at 0.534 / 1.118 mm in round 14).
        if abs(s - 1.0) < EYE_FIT_TOL and prev_mean_mm - mean_mm < EYE_FIT_MIN_GAIN_MM:
            break
        prev_mean_mm = mean_mm

    res = [1000.0 * (p - bvh.find_nearest(p)[0]).length for p in src_pts]
    res_mean = sum(res) / n
    res_max = max(res)
    print(f"[eyes] final fit: scale {S:.5f}, translation ({T.x:.5f}, {T.y:.5f}, {T.z:.5f}), "
          f"iterations {fit_iters}, residual mean {res_mean:.3f} mm, max {res_max:.3f} mm over {n} verts")
    if res_mean > EYE_FIT_MAX_MEAN_MM:
        raise RuntimeError(f"eye ICP residual mean {res_mean:.3f} mm exceeds {EYE_FIT_MAX_MEAN_MM} mm; stopping")
    if res_max > EYE_FIT_MAX_MAX_MM:
        raise RuntimeError(f"eye ICP residual max {res_max:.3f} mm exceeds {EYE_FIT_MAX_MAX_MM} mm; stopping")

    def xform(v):
        return S * v + T

    lid_counts: dict[str, int] = {}
    lid_detail: dict[str, dict] = {}
    ring_info: dict[str, dict] = {}
    eye_centres = []
    eye_radii = []
    mat_eyes = ensure_material("Eyes", (0.85, 0.82, 0.78, 1.0))
    for key, o in zip(("L", "R"), eye_objs):
        me = o.data
        for v in me.vertices:
            v.co = xform(v.co)
        me.update()
        lo, hi = _bbox_of([v.co for v in me.vertices])
        ctr = (lo + hi) * 0.5
        radius = sum(hi[i] - lo[i] for i in range(3)) / 3.0 * 0.5
        eye_centres.append(ctr)
        eye_radii.append(radius)

        # Lid check on skin verts only: inside the eyeball by more than EYE_LID_MARGIN_M, split by angle from -Y.
        front = back = inside = 0
        front_depth = back_depth = 0.0
        for bp in body_pts:
            d = bp - ctr
            dist = d.length
            if dist >= radius - EYE_LID_MARGIN_M:
                continue
            inside += 1
            depth_mm = 1000.0 * (radius - dist)
            cosang = max(-1.0, min(1.0, d.normalized().dot(EYE_FRONT_AXIS))) if dist > 1e-9 else 1.0
            if math.degrees(math.acos(cosang)) < EYE_FRONT_LIMIT_DEG:
                front += 1
                front_depth = max(front_depth, depth_mm)
            else:
                back += 1
                back_depth = max(back_depth, depth_mm)
        lid_counts[key] = inside
        lid_detail[key] = {"front": front, "back": back,
                           "front_max_depth_mm": round(front_depth, 3), "back_max_depth_mm": round(back_depth, 3)}

        # Angle from the eye's forward axis, then colour bands.
        angles = []
        for v in me.vertices:
            d = v.co - ctr
            if d.length < 1e-9:
                angles.append(0.0)
                continue
            cosang = max(-1.0, min(1.0, d.normalized().dot(EYE_FRONT_AXIS)))
            angles.append(math.degrees(math.acos(cosang)))
        ca = me.color_attributes.new(name="EyeColor", type="BYTE_COLOR", domain="POINT")
        for i, a in enumerate(angles):
            ca.data[i].color = _eye_colour(a)
        nearest = sorted(angles)[:10]
        ring_info[key] = {
            "mean10_deg": round(sum(nearest) / len(nearest), 3),
            "nearest10_deg": [round(a, 3) for a in nearest],
        }

        vg = o.vertex_groups.new(name="head")
        vg.add(list(range(len(me.vertices))), 1.0, "REPLACE")
        assign_single_material(o, mat_eyes)
        o.name = f"Eyes_{key}"
        print(f"[eyes] {key}: centre {tuple(round(c, 4) for c in ctr)}, radius {radius * 1000:.2f} mm, "
              f"lid-inside skin verts {inside} (front {front}, back {back}), front ring mean10 {ring_info[key]['mean10_deg']} deg")

    eyes_faces = sum(len(o.data.polygons) for o in eye_objs)
    metrics = {
        "eyes_faces": eyes_faces,
        "eye_centres_m": [list(c) for c in eye_centres],
        "eye_radii_m": list(eye_radii),
        "eye_fit_scale": round(S, 5),
        "eye_fit_translation_m": [round(c, 5) for c in T],
        "eye_fit_iterations": fit_iters,
        "eye_fit_region_verts": n,
        "eye_fit_init_residual_mean_mm": round(sum(init_res) / n, 3),
        "eye_fit_residual_mean_mm": round(res_mean, 3),
        "eye_fit_residual_max_mm": round(res_max, 3),
        "eye_lid_inside_count": lid_counts,
        "eye_lid_front_back": lid_detail,
        "eye_front_ring_spacing_deg": {k: v["mean10_deg"] for k, v in ring_info.items()},
        "eye_front_nearest10_deg": {k: v["nearest10_deg"] for k, v in ring_info.items()},
    }
    # Fitted probe skin (same transform as the eyeballs), as a BVH for the opening-face rule. Holes at the eyes
    # are kept, so body skin that sits off this surface near an eye is the cover over the opening.
    fit_used = sorted({v for f in skin_polys for v in f})
    fit_remap = {v: i for i, v in enumerate(fit_used)}
    fit_polys = [[fit_remap[v] for v in f] for f in skin_polys]
    fit_skin_bvh = mathutils.bvhtree.BVHTree.FromPolygons([xform(p) for p in skin_pts], fit_polys)
    return eye_objs, metrics, fit_skin_bvh


EYE_STYLES = ("painted", "mesh")
EYE_PEEL_RADIUS_M = 0.030  # lash peel works within this distance of an eye centre
EYE_PEEL_MAX_PASSES = 50
EYE_PEEL_MAX_FACES = 1500
EYE_SELECT_RADIUS_M = 0.025  # probe rule: candidate faces have centroid within this distance of an eye centre
EYE_SELECT_OFF_PROBE_M = 0.0008  # probe rule: and more than this from the fitted probe skin surface
EYE_SELECT_MIN_FACES = 20  # sanity stop, per eye
EYE_SELECT_MAX_FACES = 3000
EYE_UV_SPAN_M = 0.030  # EyeUV maps a 30 mm square around each eye centre onto 0..1
EYE_ROLE_SKIN, EYE_ROLE_LASH, EYE_ROLE_OPEN = 0, 1, 2
EYE_ROLE_LASHLINE, EYE_ROLE_DELETE = 3, 9  # line mode only: upper-lid line slot; faces removed before decimation
LASH_MODES = ("line", "cards")
SLIVER_FILL_PASSES = 3
LASHLINE_WIDTH_MIN_MM = 1.2  # line mode: a second ring is added when the mean ring width is below this


def _line_mode_lashes(me: bpy.types.Mesh, mw: mathutils.Matrix, role: list, chosen: dict, fedges: list,
                      cent: list, centres: list, eye_radii: list) -> tuple[list, dict]:
    """Line mode, on the skin piece after the opening selection. a) delete lash faces, b) delete stray opening faces
    (XZ distance from the eye centre beyond the eyeball radius), c) fill slivers, d) mark the upper-lid ring as
    LashLine (second ring if the mean width is under LASHLINE_WIDTH_MIN_MM). Then removes the DELETE faces with
    bmesh. Returns the surviving roles in mesh order and the report. chosen is updated in place (face -> eye)."""
    n_f = len(role)
    n_eyes = len(centres)
    fverts = [list(p.vertices) for p in me.polygons]

    def nearest_eye(p):
        k = min(range(n_eyes), key=lambda i: (p - centres[i]).length)
        return k, (p - centres[k]).length

    # a. lash faces (peeled ones) are deleted, the island ones were removed before the paint step.
    lash_deleted = sum(1 for r in role if r == EYE_ROLE_LASH)
    for f in range(n_f):
        if role[f] == EYE_ROLE_LASH:
            role[f] = EYE_ROLE_DELETE

    # b. stray openings: opening faces whose XZ distance from their eye centre is beyond the eyeball radius.
    stray = [0] * n_eyes
    for f in range(n_f):
        if role[f] != EYE_ROLE_OPEN:
            continue
        k = chosen[f]
        if math.hypot(cent[f].x - centres[k].x, cent[f].z - centres[k].z) > eye_radii[k]:
            role[f] = EYE_ROLE_DELETE
            chosen.pop(f, None)
            stray[k] += 1

    # c. sliver fill: skin faces near an eye that share 2+ edges with opening faces become opening faces.
    fill_passes = []
    for _ in range(SLIVER_FILL_PASSES):
        open_edges = set()
        for f in range(n_f):
            if role[f] == EYE_ROLE_OPEN:
                open_edges.update(fedges[f])
        new = []
        for f in range(n_f):
            if role[f] != EYE_ROLE_SKIN:
                continue
            k, d = nearest_eye(cent[f])
            if d > EYE_SELECT_RADIUS_M:
                continue
            if sum(1 for e in fedges[f] if e in open_edges) >= 2:
                new.append((f, k))
        for f, k in new:
            role[f] = EYE_ROLE_OPEN
            chosen[f] = k
        fill_passes.append(len(new))

    # d. lash line: skin faces sharing a vertex with an opening face, centroid above the eye centre (upper lid).
    def upper_lid_ring(vset: set) -> list:
        out = []
        for f in range(n_f):
            if role[f] != EYE_ROLE_SKIN or not any(v in vset for v in fverts[f]):
                continue
            k, _ = nearest_eye(cent[f])
            if cent[f].z > centres[k].z:
                out.append((f, k))
        return out

    open_verts_by_eye = [set() for _ in range(n_eyes)]
    for f in range(n_f):
        if role[f] == EYE_ROLE_OPEN:
            open_verts_by_eye[chosen[f]].update(fverts[f])
    def xz(v: int) -> mathutils.Vector:
        co = mw @ me.vertices[v].co
        return mathutils.Vector((co.x, 0.0, co.z))

    kd_by_eye = []
    for k in range(n_eyes):
        kd = mathutils.kdtree.KDTree(max(len(open_verts_by_eye[k]), 1))
        for v in open_verts_by_eye[k]:
            kd.insert(xz(v), v)
        kd.balance()
        kd_by_eye.append(kd)

    def ring_width_mm(faces: list) -> dict:
        """Per ring face: max over its vertices of the XZ distance to the nearest opening vertex of its eye."""
        per_eye: dict = {k: [] for k in range(n_eyes)}
        for f, k in faces:
            w = max(kd_by_eye[k].find(xz(v))[2] for v in fverts[f])
            per_eye[k].append(1000.0 * w)
        return per_eye

    ring1 = upper_lid_ring(set().union(*open_verts_by_eye))
    for f, _k in ring1:
        role[f] = EYE_ROLE_LASHLINE
    rings = [ring1]
    widths = ring_width_mm(ring1)
    all_w = [w for k in widths for w in widths[k]]
    mean_w = sum(all_w) / len(all_w) if all_w else 0.0
    if all_w and mean_w < LASHLINE_WIDTH_MIN_MM:
        ring1_verts = set()
        for f, _k in ring1:
            ring1_verts.update(fverts[f])
        ring2 = upper_lid_ring(ring1_verts)
        for f, _k in ring2:
            role[f] = EYE_ROLE_LASHLINE
        rings.append(ring2)
    lashline = [(f, k) for f in range(n_f) if role[f] == EYE_ROLE_LASHLINE for k in [nearest_eye(cent[f])[0]]]
    widths = ring_width_mm(lashline)
    all_w = [w for k in widths for w in widths[k]]
    report = {
        "lashes_mode": "line",
        "lash_faces_deleted": lash_deleted,
        "stray_deleted": {("L", "R")[k]: stray[k] for k in range(n_eyes)},
        "sliver_fill_added": fill_passes,
        "lashline_faces": {("L", "R")[k]: sum(1 for _f, kk in lashline if kk == k) for k in range(n_eyes)},
        "lashline_width_mm": {"mean": round(sum(all_w) / len(all_w), 3) if all_w else 0.0,
                              "max": round(max(all_w), 3) if all_w else 0.0},
        "lashline_width_per_eye_mm": {("L", "R")[k]: {"mean": round(sum(widths[k]) / len(widths[k]), 3) if widths[k] else 0.0,
                                                      "max": round(max(widths[k]), 3) if widths[k] else 0.0}
                                      for k in range(n_eyes)},
        "lashline_rings": len(rings),
    }
    print(f"[line] {report}")

    report["eye_opening_faces"] = {("L", "R")[k]: sum(1 for f in range(n_f)
                                                       if role[f] == EYE_ROLE_OPEN and chosen[f] == k)
                                   for k in range(n_eyes)}

    # Physical deletion of DELETE faces (and the loose edges and verts they leave behind).
    bm = bmesh.new()
    bm.from_mesh(me)
    bm.faces.ensure_lookup_table()
    del_faces = [bm.faces[f] for f in range(n_f) if role[f] == EYE_ROLE_DELETE]
    bmesh.ops.delete(bm, geom=del_faces, context="FACES")
    wire = [e for e in bm.edges if not e.link_faces]
    if wire:
        bmesh.ops.delete(bm, geom=wire, context="EDGES")
    loose = [v for v in bm.verts if not v.link_faces]
    if loose:
        bmesh.ops.delete(bm, geom=loose, context="VERTS")
    bm.to_mesh(me)
    bm.free()
    me.update()
    survivors = [r for r in role if r != EYE_ROLE_DELETE]
    if len(survivors) != len(me.polygons):
        raise RuntimeError(f"[line] face count {len(me.polygons)} after deletion, expected {len(survivors)}")
    report["faces_after_delete"] = len(me.polygons)
    return survivors, report


FRONT_RULE_RADIUS_M = 0.040  # front-skin rule: faces with centroid within this distance of an eye centre
FRONT_RULE_MARGIN_M = 0.001  # front-skin rule: delete faces whose centroid is more than this in front of the probe skin
FRONT_RULE_KEEP_R_FRAC = 0.8  # front-skin rule: keep faces within this fraction of R (XZ) of the eye centre (opening)
FRONT_RULE_MAX_PER_EYE = 600  # front-skin rule: sanity stop
FRONT_RULE_MIN_PIECE = 4  # front-skin rule: isolated pieces with fewer faces are deleted


def _skin_face_edges(me: bpy.types.Mesh) -> list:
    out = []
    for p in me.polygons:
        vs = list(p.vertices)
        out.append([tuple(sorted((vs[i], vs[(i + 1) % len(vs)]))) for i in range(len(vs))])
    return out


def _eye_letter(k: int) -> str:
    return ("L", "R")[k]


def _face_components(bm: bmesh.types.BMesh) -> list[list]:
    seen: set = set()
    comps: list[list] = []
    for f0 in bm.faces:
        if f0 in seen:
            continue
        seen.add(f0)
        comp = [f0]
        stack = [f0]
        while stack:
            f = stack.pop()
            for e in f.edges:
                for g in e.link_faces:
                    if g not in seen:
                        seen.add(g)
                        comp.append(g)
                        stack.append(g)
        comps.append(comp)
    return comps


def remove_front_skin_faces(head_obj: bpy.types.Object, role: list, centres: list, eye_radii: list,
                            probe_skin_bvh: mathutils.bvhtree.BVHTree) -> tuple[list, dict]:
    """Front-skin rule, on the skin island before decimation. Within FRONT_RULE_RADIUS_M of an eye centre, deletes
    each skin face whose centroid is more than FRONT_RULE_MARGIN_M in front of the fitted probe skin (signed distance
    along the probe normal at the nearest probe point). Keeps faces within FRONT_RULE_KEEP_R_FRAC * R of the eye
    centre in XZ (the opening). Then deletes isolated pieces under FRONT_RULE_MIN_PIECE faces near an eye and loose
    verts. Returns the role list for the remaining faces and a report. Changes the mesh (face indices shift)."""
    me = head_obj.data
    mw = head_obj.matrix_world.copy()
    cent = [mw @ p.center for p in me.polygons]
    breakdown = {_eye_letter(k): {"above eye": 0, "0 to -10 mm": 0, "-10 to -25 mm": 0, "below -25 mm": 0}
                 for k in range(len(centres))}
    drop_idx: list[int] = []
    per_eye = [0] * len(centres)
    for f in range(len(me.polygons)):
        if role[f] != EYE_ROLE_SKIN:
            continue
        c = cent[f]
        k = min(range(len(centres)), key=lambda i: (c - centres[i]).length)
        if (c - centres[k]).length > FRONT_RULE_RADIUS_M:
            continue
        hit = probe_skin_bvh.find_nearest(c)
        if hit[0] is None or (c - hit[0]).dot(hit[1]) <= FRONT_RULE_MARGIN_M:
            continue
        if math.hypot(c.x - centres[k].x, c.z - centres[k].z) < FRONT_RULE_KEEP_R_FRAC * eye_radii[k]:
            continue
        drop_idx.append(f)
        per_eye[k] += 1
        dz = 1000.0 * (c.z - centres[k].z)
        bucket = ("above eye" if dz > 0 else "0 to -10 mm" if dz >= -10 else
                  "-10 to -25 mm" if dz >= -25 else "below -25 mm")
        breakdown[_eye_letter(k)][bucket] += 1
    print(f"[front] faces to delete per eye {dict(zip(('L', 'R'), per_eye))}; dz breakdown {breakdown}")
    if max(per_eye) > FRONT_RULE_MAX_PER_EYE:
        raise RuntimeError(f"[front] more than {FRONT_RULE_MAX_PER_EYE} faces per eye ({per_eye}); stopping before the build")
    if "eye_role" in me.attributes:
        me.attributes.remove(me.attributes["eye_role"])
    me.attributes.new(name="eye_role", type="INT", domain="FACE")
    me.attributes["eye_role"].data.foreach_set("value", role)
    bm = bmesh.new()
    bm.from_mesh(me)
    bm.faces.ensure_lookup_table()
    if drop_idx:
        bmesh.ops.delete(bm, geom=[bm.faces[f] for f in drop_idx], context="FACES")
    small: list = []
    for comp in _face_components(bm):
        if len(comp) < FRONT_RULE_MIN_PIECE and all(
                min((mw @ f.calc_center_median() - c).length for c in centres) <= FRONT_RULE_RADIUS_M for f in comp):
            small.extend(comp)
    if small:
        bmesh.ops.delete(bm, geom=small, context="FACES")
    loose = [v for v in bm.verts if not v.link_faces]
    if loose:
        bmesh.ops.delete(bm, geom=loose, context="VERTS")
    bm.to_mesh(me)
    bm.free()
    me.update()
    if "eye_role" not in me.attributes or len(me.attributes["eye_role"].data) != len(me.polygons):
        raise RuntimeError("[front] eye_role attribute lost in the bmesh round trip")
    role = [0] * len(me.polygons)
    me.attributes["eye_role"].data.foreach_get("value", role)
    print(f"[front] deleted {sum(per_eye)} front faces, {len(small)} small isolated faces, {len(loose)} loose verts; "
          f"polygons now {len(me.polygons)}")
    return role, {"deleted_per_eye": {_eye_letter(k): per_eye[k] for k in range(len(centres))},
                  "dz_breakdown": breakdown, "small_piece_faces_deleted": len(small),
                  "loose_verts_deleted": len(loose)}


def paint_eye_faces_on_skin(head_obj: bpy.types.Object, eye_centres: list, eye_radii: list,
                            probe_skin_bvh: mathutils.bvhtree.BVHTree | None = None,
                            lashes: str = "line") -> dict:
    """Painted-eye mode, on the skin island before decimation. Peels lash-card faces off the skin (role lash, slot
    Eyelashes, seg_lash True) and marks the eye-opening faces in front of each eyeball (role opening, slot Eyes).
    Roles are stored in the eye_role INT face attribute so they can be checked after decimation."""
    me = head_obj.data
    mw = head_obj.matrix_world.copy()
    n_f = len(me.polygons)
    cent = [mw @ p.center for p in me.polygons]
    fedges = []
    for p in me.polygons:
        vs = list(p.vertices)
        fedges.append([tuple(sorted((vs[i], vs[(i + 1) % len(vs)]))) for i in range(len(vs))])
    centres = [mathutils.Vector(c) for c in eye_centres]
    role = [EYE_ROLE_SKIN] * n_f

    # Lash peel: skin faces within the radius with >= 2 boundary edges (edges used by one remaining skin face).
    within = [f for f in range(n_f) if min((cent[f] - c).length for c in centres) <= EYE_PEEL_RADIUS_M]
    passes: list[int] = []
    for _ in range(EYE_PEEL_MAX_PASSES):
        edge_use: dict = {}
        for f in range(n_f):
            if role[f] == EYE_ROLE_SKIN:
                for e in fedges[f]:
                    edge_use[e] = edge_use.get(e, 0) + 1
        new = [f for f in within if role[f] == EYE_ROLE_SKIN
               and sum(1 for e in fedges[f] if edge_use[e] == 1) >= 2]
        if not new:
            break
        for f in new:
            role[f] = EYE_ROLE_LASH
        passes.append(len(new))
        print(f"[painted] lash peel pass {len(passes)}: {len(new)} faces (total {sum(passes)})")
        if sum(passes) > EYE_PEEL_MAX_FACES:
            raise RuntimeError(f"[painted] lash peel exceeded {EYE_PEEL_MAX_FACES} faces (passes {passes}); "
                               "stopping, it may be eating the lids")
    else:
        print(f"[painted] WARNING: lash peel reached the {EYE_PEEL_MAX_PASSES}-pass cap")

    # Front-skin rule: delete skin faces in front of the probe skin within 40 mm of an eye (not the opening).
    if probe_skin_bvh is not None:
        role, flap_report = remove_front_skin_faces(head_obj, role, centres, eye_radii, probe_skin_bvh)
        n_f = len(me.polygons)
        cent = [mw @ p.center for p in me.polygons]
        fedges = _skin_face_edges(me)
    else:
        flap_report = {"skipped": "no probe skin BVH"}

    # Opening faces, probe rule (default): remaining skin faces within EYE_SELECT_RADIUS_M of an eye centre whose
    # centroid is more than EYE_SELECT_OFF_PROBE_M from the fitted probe skin, i.e. the cover over each opening.
    probe_sel: dict[int, int] = {}
    probe_dist: dict[int, float] = {}
    if probe_skin_bvh is not None:
        for f in range(n_f):
            if role[f] != EYE_ROLE_SKIN:
                continue
            k = min(range(len(centres)), key=lambda i: (cent[f] - centres[i]).length)
            if (cent[f] - centres[k]).length > EYE_SELECT_RADIUS_M:
                continue
            hit = probe_skin_bvh.find_nearest(cent[f])
            dist = hit[3] if hit[3] is not None else float("inf")
            probe_dist[f] = dist
            if dist > EYE_SELECT_OFF_PROBE_M:
                probe_sel[f] = k

    if probe_skin_bvh is None:
        raise RuntimeError("[painted] probe selection needs the fitted probe skin BVH")
    chosen = probe_sel

    per_eye_count = {k: sum(1 for v in chosen.values() if v == k) for k in range(len(centres))}
    select_report = {"per_eye_count": {("L", "R")[k]: per_eye_count[k] for k in per_eye_count},
                     "probe_rule_count": {("L", "R")[k]: sum(1 for v in probe_sel.values() if v == k) for k in range(len(centres))}}
    print(f"[painted] select report: {select_report}")
    print(f"[painted] probe rule: {len(probe_dist)} candidate faces within {EYE_SELECT_RADIUS_M * 1000:.0f} mm, "
          f"{len(probe_sel)} selected")
    for k, cnt in per_eye_count.items():
        if cnt < EYE_SELECT_MIN_FACES or cnt > EYE_SELECT_MAX_FACES:
            raise RuntimeError(f"[painted] eye {('L', 'R')[k]} selected {cnt} opening faces, outside "
                               f"{EYE_SELECT_MIN_FACES}..{EYE_SELECT_MAX_FACES}; stopping before the build")

    open_count = [0] * len(centres)
    for f, k in chosen.items():
        role[f] = EYE_ROLE_OPEN
        open_count[k] += 1

    if lashes not in LASH_MODES:
        raise RuntimeError(f"[painted] unknown lashes mode {lashes!r}")
    if lashes == "line":
        survivors, line_report = _line_mode_lashes(me, mw, role, chosen, fedges, cent, centres, eye_radii)
        # Write back: slots Head(0), Eyes(1), LashLine(2); no Eyelashes slot in line mode.
        me.materials.clear()
        for name, rgba in (("Head", (0.76, 0.56, 0.45, 1.0)), ("Eyes", (0.85, 0.82, 0.78, 1.0)),
                           ("LashLine", (0.03, 0.02, 0.02, 1.0))):
            me.materials.append(ensure_material(name, rgba))
        slot_of = {EYE_ROLE_SKIN: 0, EYE_ROLE_OPEN: 1, EYE_ROLE_LASHLINE: 2}
        for p, r in zip(me.polygons, survivors):
            p.material_index = slot_of[r]
        for attr in ("seg_lash", "eye_role"):
            if attr in me.attributes:
                me.attributes.remove(me.attributes[attr])
        me.attributes.new(name="eye_role", type="INT", domain="FACE")
        me.attributes["eye_role"].data.foreach_set("value", survivors)
        me.update()
        report = {"lash_peel_faces": sum(passes), "lash_peel_passes": passes, "select": select_report, "eye_flap": flap_report, **line_report}
        print(f"[painted] line mode: lash peel {sum(passes)} faces in {len(passes)} passes, report {line_report}")
        return report

    # Write back: slots Head(0), Eyes(1), Eyelashes(2) and the face attributes.
    me.materials.clear()
    for name, rgba in (("Head", (0.76, 0.56, 0.45, 1.0)), ("Eyes", (0.85, 0.82, 0.78, 1.0)),
                       ("Eyelashes", (0.03, 0.02, 0.02, 1.0))):
        me.materials.append(ensure_material(name, rgba))
    slot_of = {EYE_ROLE_SKIN: 0, EYE_ROLE_OPEN: 1, EYE_ROLE_LASH: 2}
    for p, r in zip(me.polygons, role):
        p.material_index = slot_of[r]
    if "seg_lash" not in me.attributes:
        raise RuntimeError("[painted] seg_lash attribute missing on skin piece")
    me.attributes["seg_lash"].data.foreach_set("value", [r == EYE_ROLE_LASH for r in role])
    if "eye_role" in me.attributes:
        me.attributes.remove(me.attributes["eye_role"])
    me.attributes.new(name="eye_role", type="INT", domain="FACE")
    me.attributes["eye_role"].data.foreach_set("value", role)
    me.update()
    report = {"lash_peel_faces": sum(passes), "lash_peel_passes": passes,
              "eye_opening_faces": {k: open_count[i] for i, k in enumerate(("L", "R"))}, "select": select_report,
              "eye_flap": flap_report}
    print(f"[painted] lash peel total {sum(passes)} faces in {len(passes)} passes; opening faces "
          f"L {open_count[0]}, R {open_count[1]}")
    return report


def restore_eye_slots_from_roles(obj: bpy.types.Object) -> dict:
    """Decimation kept the eye_role attribute but not the painted material indices. Set Head, Eyes and Eyelashes
    slots again from eye_role, and report the counts before and after."""
    me = obj.data
    names = [m.name if m else "" for m in me.materials]
    role_slot = {EYE_ROLE_SKIN: "Head", EYE_ROLE_OPEN: "Eyes", EYE_ROLE_LASH: "Eyelashes", EYE_ROLE_LASHLINE: "LashLine"}
    slot_names = [n for n in ("Head", "Eyes", "Eyelashes", "LashLine") if n in names]
    slot = {r: names.index(n) for r, n in role_slot.items() if n in names}
    roles = [0] * len(me.polygons)
    me.attributes["eye_role"].data.foreach_get("value", roles)
    before = {n: sum(1 for p in me.polygons if p.material_index < len(names) and names[p.material_index] == n)
              for n in slot_names}
    for p, r in zip(me.polygons, roles):
        p.material_index = slot[r]
    after = {n: sum(1 for p in me.polygons if names[p.material_index] == n) for n in slot_names}
    return {"roles": eye_role_counts(obj), "slots_before_restore": before, "slots_after_restore": after}


def eye_role_counts(obj: bpy.types.Object) -> dict:
    """Face counts by eye_role attribute (skin / lash / opening) on a mesh object."""
    me = obj.data
    if "eye_role" not in me.attributes:
        return {"missing": True}
    vals = [0] * len(me.polygons)
    me.attributes["eye_role"].data.foreach_get("value", vals)
    counts = {"skin": vals.count(EYE_ROLE_SKIN), "lash": vals.count(EYE_ROLE_LASH), "opening": vals.count(EYE_ROLE_OPEN)}
    if vals.count(EYE_ROLE_LASHLINE):  # only present in line mode, so cards-mode output is unchanged
        counts["lashline"] = vals.count(EYE_ROLE_LASHLINE)
    return counts


def add_eye_uv_layer(obj: bpy.types.Object, eye_centres_m: list) -> dict:
    """Second UV layer EyeUV. Frame: world axes of obj (Z up), in metres (mesh cm / 100). For loops on Eyes faces,
    u = 0.5 + (x - cx) / EYE_UV_SPAN_M and v = 0.5 + (z - cz) / EYE_UV_SPAN_M, with (cx, cz) the nearest eye centre
    of the face. Other faces get (0, 0). The first UV layer stays first and active."""
    me = obj.data
    if len(me.uv_layers) < 1:
        raise RuntimeError("EyeUV: mesh has no UV layer to keep first")
    uv0_name = me.uv_layers[0].name
    eyes_i = next((i for i, m in enumerate(me.materials) if m is not None and m.name == "Eyes"), None)
    if eyes_i is None:
        raise RuntimeError("EyeUV: no Eyes slot")
    layer = me.uv_layers.new(name="EyeUV")
    mw = obj.matrix_world.copy()
    centres = [mathutils.Vector(c) for c in eye_centres_m]
    per_eye = [0] * len(centres)
    uvs = layer.data
    for poly in me.polygons:
        if poly.material_index != eyes_i:
            for li in poly.loop_indices:
                uvs[li].uv = (0.0, 0.0)
            continue
        fc = (mw @ poly.center) / 100.0
        k = min(range(len(centres)), key=lambda i: (fc - centres[i]).length)
        per_eye[k] += 1
        c = centres[k]
        for li in poly.loop_indices:
            co = (mw @ me.vertices[me.loops[li].vertex_index].co) / 100.0
            uvs[li].uv = (0.5 + (co.x - c.x) / EYE_UV_SPAN_M, 0.5 + (co.z - c.z) / EYE_UV_SPAN_M)
    for i, l in enumerate(me.uv_layers):
        l.active_render = (i == 0)
    me.uv_layers.active_index = 0
    vals = [tuple(d.uv) for d in uvs]
    us = [v[0] for v in vals]
    vs = [v[1] for v in vals]
    report = {"uv0_name": uv0_name, "eyeuv_faces_per_eye": per_eye,
              "eyeuv_u_range": [round(min(us), 4), round(max(us), 4)],
              "eyeuv_v_range": [round(min(vs), 4), round(max(vs), 4)],
              "uv_layer_names": [l.name for l in me.uv_layers]}
    print(f"[EyeUV] {report}")
    return report


EYE_STRAY_MAX_FACES = 20      # eye islands at or above this size are never moved
EYE_STRAY_DZ_MM = -6.0        # moved if the island centroid is more than 6 mm below the eye centre
EYE_STRAY_DX_MM = 10.0        # or more than 10 mm to the side of the eye centre


def move_stray_eye_islands_to_head(mesh_obj: bpy.types.Object) -> int:
    """Cleanup on the final body mesh, run once before FBX export on the painted eye path. Mesh units are cm (the object
    was scaled by 100 and applied), so mm = units * 10. Axes match the export: lateral X, up Z, front -Y.
    Eyes faces are split by the sign of x about the midpoint of the Eyes face centroids. In each half the largest
    edge-connected island is the eye. Another island moves to the Head slot when it has fewer than EYE_STRAY_MAX_FACES
    faces and its area-weighted centroid is dz < EYE_STRAY_DZ_MM or |dx| > EYE_STRAY_DX_MM from the eye centre.
    Returns the number of faces moved."""
    me = mesh_obj.data
    names = [m.name if m else "" for m in me.materials]
    for needed in ("Head", "Eyes"):
        if needed not in names:
            raise RuntimeError(f"[eye_strays] slot {needed!r} missing on {mesh_obj.name}; slots are {names}")
    head_i, eyes_i = names.index("Head"), names.index("Eyes")
    polys = me.polygons
    verts = me.vertices
    head_z = [verts[v].co.z for p in polys if p.material_index == head_i for v in p.vertices]
    if not head_z:
        raise RuntimeError(f"[eye_strays] Head slot has no faces on {mesh_obj.name}")
    head_h = max(head_z) - min(head_z)
    if not 15.0 <= head_h <= 35.0:
        raise RuntimeError(f"[eye_strays] head height {head_h:.2f} units is not cm; the mm conversion would be wrong")
    eye_ids = [p.index for p in polys if p.material_index == eyes_i]
    if not eye_ids:
        raise RuntimeError(f"[eye_strays] Eyes slot has no faces on {mesh_obj.name}")
    xs = [polys[i].center.x for i in eye_ids]
    x_mid = (min(xs) + max(xs)) / 2.0

    edge_map: dict = {}
    for i in eye_ids:
        vs = list(polys[i].vertices)
        for k in range(len(vs)):
            a, b = vs[k], vs[(k + 1) % len(vs)]
            edge_map.setdefault((min(a, b), max(a, b)), []).append(i)

    def islands(ids: list) -> list:
        seen: set = set()
        out = []
        for s in ids:
            if s in seen:
                continue
            seen.add(s)
            comp, stack = [], [s]
            while stack:
                f = stack.pop()
                comp.append(f)
                vs = list(polys[f].vertices)
                for k in range(len(vs)):
                    a, b = vs[k], vs[(k + 1) % len(vs)]
                    for g in edge_map.get((min(a, b), max(a, b)), []):
                        if g not in seen:
                            seen.add(g)
                            stack.append(g)
            out.append(comp)
        out.sort(key=len, reverse=True)
        return out

    def area_centroid_xz(ids: list) -> tuple[float, float]:
        a = sum(polys[i].area for i in ids)
        if a <= 0.0:
            raise RuntimeError("[eye_strays] zero-area island")
        cx = sum(polys[i].center.x * polys[i].area for i in ids) / a
        cz = sum(polys[i].center.z * polys[i].area for i in ids) / a
        return cx, cz

    sides = (("+X", [i for i in eye_ids if polys[i].center.x - x_mid > 0.0]),
             ("-X", [i for i in eye_ids if polys[i].center.x - x_mid <= 0.0]))
    moved_total = 0
    for side, ids in sides:
        if not ids:
            raise RuntimeError(f"[eye_strays] no Eyes faces on the {side} side of {mesh_obj.name}")
        groups = islands(ids)
        ecx, ecz = area_centroid_xz(groups[0])
        print(f"[eye_strays] {side} eye: faces {len(ids)}, islands {len(groups)}, "
              f"eye centre x {ecx:.3f} z {ecz:.3f} cm (head height {head_h:.2f} cm)")
        print(f"[eye_strays] {side} {'id':>3} {'faces':>6} {'dx_mm':>8} {'dz_mm':>8} moved")
        for k, g in enumerate(groups):
            cx, cz = area_centroid_xz(g)
            dx_mm = (cx - ecx) * 10.0
            dz_mm = (cz - ecz) * 10.0
            move = (k > 0 and len(g) < EYE_STRAY_MAX_FACES
                    and (dz_mm < EYE_STRAY_DZ_MM or abs(dx_mm) > EYE_STRAY_DX_MM))
            if move:
                for f in g:
                    polys[f].material_index = head_i
                moved_total += len(g)
            print(f"[eye_strays] {side} {k:>3} {len(g):>6} {dx_mm:>8.2f} {dz_mm:>8.2f} {'yes' if move else 'no'}")
    print(f"[eye_strays] moved {moved_total} Eyes faces to the Head slot on {mesh_obj.name}")
    return moved_total


def build_player_variant(
    tag: str,
    raw_fbx: Path,
    out_fbx: Path,
    bones_meta: list[dict],
    mbones: dict[str, dict],
    jersey_mode: str = "artist",
    shorts_mode: str = "artist",
    keep_head: bool = False,
    eyes_from: Path | None = None,
    eye_style: str = "painted",
    lashes: str = "line",
    flat_out: Path | None = None,
    kit_print: bool = False,
    kit_shoulders: bool = False,
    settle_hem: bool = False,
    kit_shade: bool = False,
    longer_skin: bool = False,
    hang_back: bool = False,
    open_wall: bool = False,
) -> dict:
    valid_bone_names = {b["name"] for b in bones_meta}
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.context.scene.unit_settings.system = "METRIC"
    bpy.context.scene.unit_settings.scale_length = 1.0

    human_obj, joints = import_and_pose_metahuman(raw_fbx, mbones, valid_bone_names)

    weight_ref_obj = human_obj.copy()
    weight_ref_obj.data = human_obj.data.copy()
    weight_ref_obj.name = f"WeightRef_{tag}"
    bpy.context.collection.objects.link(weight_ref_obj)

    # Measure the real neck (head still attached) for the neckline, then cut the MetaHuman head off by weight.
    neck = fit_neckline(weight_ref_obj, joints)
    head_obj = split_head_object(human_obj) if keep_head else None
    seg_parts = None
    seg_report = None
    if head_obj is not None and eyes_from is not None:
        # Split loose parts before any decimation: eye shells deleted, lashes to their own slot, skin left for decimation.
        seg_parts, seg_report = segment_head_islands(head_obj, probe_eye_centres_for_segmentation(head_obj, eyes_from))
        head_obj = seg_parts["skin"]
        if eye_style == "painted" and lashes == "line" and "lash" in seg_parts:
            # Line mode: the lash island pieces are deleted, not joined back.
            lash_piece = seg_parts.pop("lash")
            seg_report["lash_island_faces_deleted"] = len(lash_piece.data.polygons)
            bpy.data.objects.remove(lash_piece, do_unlink=True)
    painted_report = None
    eye_pre = None
    probe_skin_bvh = None
    if head_obj is not None and eyes_from is not None and eye_style == "painted":
        # Eye centres and radius come from the fit on the undecimated skin; the probe eyeballs are not joined.
        pre_objs, eye_pre, probe_skin_bvh = build_eyes_for_head(head_obj, eyes_from)
        for o in pre_objs:
            bpy.data.objects.remove(o, do_unlink=True)
        painted_report = paint_eye_faces_on_skin(head_obj, eye_pre["eye_centres_m"], eye_pre["eye_radii_m"],
                                                 probe_skin_bvh=probe_skin_bvh, lashes=lashes)
    remove_metahuman_head(human_obj)

    # Decimate MetaHuman body ~0.48 before garment shell extraction so 22 players stay fast on 8 GB RTX 2070 Super
    dec_pre = human_obj.modifiers.new("PreDecimate", "DECIMATE")
    dec_pre.ratio = 0.48
    bpy.context.view_layer.objects.active = human_obj
    bpy.ops.object.modifier_apply(modifier=dec_pre.name)
    if head_obj is not None:
        dec_head = head_obj.modifiers.new("PreDecimate", "DECIMATE")
        dec_head.ratio = 0.48
        check_eyes = eye_pre is not None and probe_skin_bvh is not None
        bpy.context.view_layer.objects.active = head_obj
        bpy.ops.object.modifier_apply(modifier=dec_head.name)
        if check_eyes:
            del probe_skin_bvh  # fitted probe skin is not exported

    eye_objs: list = []
    eye_metrics: dict | None = None
    if eyes_from is not None:
        if head_obj is None:
            raise RuntimeError("--eyes-from requires --keep-head")
        if eye_style == "mesh":
            eye_objs, eye_metrics, _unused_bvh = build_eyes_for_head(head_obj, eyes_from)
        else:
            eye_metrics = dict(eye_pre)
            restored = restore_eye_slots_from_roles(head_obj)
            print(f"[painted] after decimation: {restored}")
        if eye_metrics is not None and seg_report is not None:
            eye_metrics["eye_islands"] = seg_report

    if seg_parts is not None:
        head_obj = assemble_head_pieces(seg_parts)

    jersey_hem_z = HEM_Z_FEMALE_M if tag.lower().startswith("female") else HEM_Z_M
    FLAT_PARTS.clear()
    drape_tag = None if flat_out else tag
    shorts_obj = build_artist_shorts_mesh(human_obj, male=tag.lower().startswith("male")) if shorts_mode == "artist" else build_shorts_mesh(human_obj)
    if shorts_mode == "artist":
        keep_flat_part(shorts_obj, "shorts")
    jersey_obj = build_artist_jersey_mesh(human_obj, shorts_obj, joints, neck) if jersey_mode == "artist" else build_jersey_mesh(human_obj, joints, neck, weight_ref_obj, hem_z=jersey_hem_z, drape_tag=drape_tag)
    if flat_out:
        return save_flat_kit(flat_out / f"flat_{tag.lower()}.blend", weight_ref_obj, bones_meta)
    for flat in FLAT_PARTS.values():
        bpy.data.objects.remove(flat, do_unlink=True)
    socks_obj = build_socks_mesh(human_obj)
    boots_obj = build_boots_mesh(human_obj)

    skin_faces_removed = trim_covered_skin(human_obj, joints, neck, keep_upper_z=(1.32 if jersey_mode == "artist" else None), hem_z=jersey_hem_z, longer=longer_skin)

    for part in (jersey_obj, shorts_obj, socks_obj, boots_obj):
        if part is jersey_obj and jersey_mode != "artist":
            continue  # bound on the fitted shape in apply_kit_drape
        transfer_weights_and_bind(weight_ref_obj, part)
    bpy.data.objects.remove(weight_ref_obj, do_unlink=True)

    # Prevent cross-leg weight bleed between left/right thighs and calves on shorts and socks during wide strides
    # The inner walls of the shorts follow their own leg. Right under the crotch they still share both, or the cloth would tear apart.
    leg_of = shorts_leg_sides(shorts_obj) if shorts_mode == "artist" else {}
    for leg_part, max_z in ((shorts_obj, 0.86), (socks_obj, 0.50)):
        l_vgs = [leg_part.vertex_groups.get(n) for n in ("thigh_l", "calf_l", "foot_l", "ball_l")]
        r_vgs = [leg_part.vertex_groups.get(n) for n in ("thigh_r", "calf_r", "foot_r", "ball_r")]
        pelvis_vg = leg_part.vertex_groups.get("pelvis")
        for v in leg_part.data.vertices:
            side, share = leg_of.get(v.index, (0.0, 0.0)) if leg_part is shorts_obj else (0.0, 0.0)
            if share == 0.0:
                if v.co.z >= max_z or abs(v.co.x) < 0.015:
                    continue
                side, share = v.co.x, 1.0
            bad_vgs = r_vgs if side > 0.0 else l_vgs
            keep_vg = leg_part.vertex_groups.get("thigh_l" if side > 0.0 else "thigh_r") if leg_part is shorts_obj else leg_part.vertex_groups.get("calf_l" if side > 0.0 else "calf_r")
            reclaimed = 0.0
            for bvg in bad_vgs:
                if bvg is not None:
                    w = next((g.weight for g in v.groups if g.group == bvg.index), 0.0)
                    if w > 1e-6:
                        reclaimed += w * share
                        if share < 1.0:
                            bvg.add([v.index], w * (1.0 - share), "REPLACE")
                        else:
                            bvg.remove([v.index])
            if reclaimed > 1e-6:
                dst = keep_vg or pelvis_vg
                if dst is not None:
                    dst.add([v.index], reclaimed, "ADD")
        if leg_of and leg_part is shorts_obj:
            spread_crotch_weights(shorts_obj)
        bpy.context.view_layer.objects.active = leg_part
        bpy.ops.object.mode_set(mode="WEIGHT_PAINT")
        bpy.ops.object.vertex_group_normalize_all(group_select_mode="ALL", lock_active=False)
        bpy.ops.object.mode_set(mode="OBJECT")

    hem_report = None
    if settle_hem:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from settle_shirt_hem import settle_shirt_hem

        hem_report = settle_shirt_hem(jersey_obj, shorts_obj)
    back_report = None
    if hang_back:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from hang_shirt_back import hang_shirt_back

        back_report = hang_shirt_back(jersey_obj)
    wall_report = None
    if open_wall:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from open_shirt_wall import open_shirt_wall

        wall_report = open_shirt_wall(jersey_obj, [(joints[f"upperarm_{s}"], joints[f"lowerarm_{s}"]) for s in ("l", "r")], joints["neck_01"])

    mat_skin = ensure_material("Skin", (0.76, 0.56, 0.45, 1.0))
    mat_kit = ensure_material("KitCloth", (0.75, 0.10, 0.12, 1.0))
    mat_boots = ensure_material("Boots", (0.08, 0.08, 0.10, 1.0))

    assign_single_material(human_obj, mat_skin)
    if keep_head:
        mat_neck = ensure_material("Neck", (0.76, 0.56, 0.45, 1.0))
        human_obj.data.materials.append(mat_neck)
        neck_slot_idx = len(human_obj.data.materials) - 1
        neck_faces = 0
        for poly in human_obj.data.polygons:
            if poly.center.z >= 1.44 and abs(poly.center.x) < 0.12:
                poly.material_index = neck_slot_idx
                neck_faces += 1
        print(f"[neck] Split {neck_faces} faces into Neck slot on {tag}")
    assign_single_material(jersey_obj, mat_kit)
    assign_single_material(shorts_obj, mat_kit)
    assign_single_material(socks_obj, mat_kit)
    assign_single_material(boots_obj, mat_boots)
    if head_obj is not None and seg_parts is None:
        assign_single_material(head_obj, ensure_material("Head", (0.76, 0.56, 0.45, 1.0)))

    bpy.ops.object.select_all(action="DESELECT")
    for obj in (human_obj, jersey_obj, shorts_obj, socks_obj, boots_obj):
        obj.select_set(True)
    if head_obj is not None:
        head_obj.select_set(True)
    for eo in eye_objs:
        eo.select_set(True)
    bpy.context.view_layer.objects.active = human_obj
    bpy.ops.object.join()
    player_mesh_obj = bpy.context.view_layer.objects.active
    player_mesh_obj.name = f"SKM_FM27_Player_{tag}"
    if seg_parts is not None and eye_style == "painted" and lashes == "line":
        _set_line_slots_after_join(player_mesh_obj)
    elif seg_parts is not None:
        retag_eyelash_faces(player_mesh_obj)
        if "eye_role" in player_mesh_obj.data.attributes:
            # The final join left the painted Eyes faces in the Head slot (the lash slot index collided), so set
            # them from eye_role here. Only opening-role faces may take the Eyes slot.
            me_j = player_mesh_obj.data
            names_j = [m.name if m else "" for m in me_j.materials]
            roles_j = [0] * len(me_j.polygons)
            me_j.attributes["eye_role"].data.foreach_get("value", roles_j)
            eyes_j, head_j = names_j.index("Eyes"), names_j.index("Head")
            moved = 0
            for pl, r in zip(me_j.polygons, roles_j):
                if r == EYE_ROLE_OPEN:
                    if pl.material_index != eyes_j:
                        moved += 1
                    pl.material_index = eyes_j
                elif pl.material_index == eyes_j:
                    pl.material_index = head_j
            print(f"[painted] Eyes slot after join: {moved} opening faces moved from Head/other slots")
            me_j.attributes.remove(me_j.attributes["eye_role"])
    if keep_head:
        # Slot order: ['Skin', 'KitCloth', 'Boots', 'Head'], plus 'Eyes' and 'Eyelashes' when --eyes-from is given.
        me = player_mesh_obj.data
        old_mats = list(me.materials)
        slot_rank = {"Skin": 0, "KitCloth": 1, "Boots": 2, "Head": 3, "Eyes": 4, "Eyelashes": 5, "Neck": 6}
        if eye_style == "painted" and lashes == "line":
            slot_rank = {"Skin": 0, "KitCloth": 1, "Boots": 2, "Head": 3, "Eyes": 4, "LashLine": 5, "Neck": 6}
        order = sorted(range(len(old_mats)), key=lambda i: (slot_rank.get(old_mats[i].name, 9), i))
        remap = {old_i: new_i for new_i, old_i in enumerate(order)}
        new_index = [remap.get(p.material_index, 0) for p in me.polygons]
        me.materials.clear()  # resets every face to slot 0, so the new indices are written after the slots are rebuilt
        for i in order:
            me.materials.append(old_mats[i])
        for p, mi in zip(me.polygons, new_index):
            p.material_index = mi

    # Convert to UE5 centimeters
    bpy.context.scene.unit_settings.system = "METRIC"
    bpy.context.scene.unit_settings.scale_length = 0.01
    bpy.ops.object.select_all(action="DESELECT")
    player_mesh_obj.parent = None
    player_mesh_obj.scale = (100.0, 100.0, 100.0)
    player_mesh_obj.select_set(True)
    bpy.context.view_layer.objects.active = player_mesh_obj
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)

    eye_uv_report = None
    if eye_style == "painted" and eyes_from is not None:
        eye_uv_report = add_eye_uv_layer(player_mesh_obj, eye_pre["eye_centres_m"])
    print_report = None
    if kit_print:
        if len(player_mesh_obj.data.uv_layers) != 2:
            raise RuntimeError("--kit-print needs --eyes-from as well: the kit material reads the third UV layer")
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from lay_kit_print import lay_kit_print

        print_report = lay_kit_print(player_mesh_obj, joints["upperarm_l"].z - 0.09, 0.01)
        if kit_shoulders:
            from lay_kit_shoulders import lay_kit_shoulders

            print_report["shoulders"] = lay_kit_shoulders(player_mesh_obj, (joints["upperarm_l"].z - 0.09) * 100.0, 0.01)

    shade_report = None
    if kit_shade:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from bake_kit_shade import bake_kit_shade

        shade_report = bake_kit_shade(player_mesh_obj, 0.01)

    arm_obj = build_exact_manny_armature(bones_meta)
    mod = player_mesh_obj.modifiers.new("Armature", "ARMATURE")
    mod.object = arm_obj
    player_mesh_obj.parent = arm_obj

    eye_stray_moved = None
    if eye_style == "painted" and eyes_from is not None:
        eye_stray_moved = move_stray_eye_islands_to_head(player_mesh_obj)

    # UE samples the eye texture from UV channel 1, so the painted eye path must export exactly these layers in order.
    if eye_style == "painted" and eyes_from is not None:
        uv_names = [l.name for l in player_mesh_obj.data.uv_layers]
        expected = ["UVMap", "EyeUV"] + (["PrintUV"] if kit_print else [])
        if uv_names != expected:
            raise RuntimeError(f"UV layer order for {tag} is {uv_names}, expected {expected}")

    bpy.ops.object.select_all(action="DESELECT")
    arm_obj.select_set(True)
    player_mesh_obj.select_set(True)
    bpy.context.view_layer.objects.active = arm_obj
    bpy.ops.export_scene.fbx(
        filepath=str(out_fbx),
        use_selection=True,
        object_types={"ARMATURE", "MESH"},
        axis_forward="-Y",
        axis_up="Z",
        global_scale=1.0,
        apply_scale_options="FBX_SCALE_ALL",
        mesh_smooth_type="FACE",
        colors_type="LINEAR",
        add_leaf_bones=False,
        primary_bone_axis="Y",
        secondary_bone_axis="X",
        armature_nodetype="NULL",
    )

    weight_sums = [sum(g.weight for g in v.groups) for v in player_mesh_obj.data.vertices]
    unweighted = sum(1 for s in weight_sums if s < 0.01)

    info = {
        "fbx": str(out_fbx),
        "verts": len(player_mesh_obj.data.vertices),
        "polys": len(player_mesh_obj.data.polygons),
        "materials": [m.name for m in player_mesh_obj.data.materials],
        "z_bounds_cm": [
            round(min(v.co.z for v in player_mesh_obj.data.vertices), 3),
            round(max(v.co.z for v in player_mesh_obj.data.vertices), 3),
        ],
        "unweighted_verts": unweighted,
        "skin_faces_removed": skin_faces_removed,
        "shorts_metrics": dict(LAST_SHORTS_METRICS) if shorts_mode == "artist" else None,
        "neck_fit_m": {
            k: {kk: round(vv, 4) for kk, vv in v.items()} for k, v in neck.items() if isinstance(v, dict)
        },
    }
    if print_report is not None:
        info["kit_print"] = print_report
    if shade_report is not None:
        info["kit_shade"] = shade_report
    if hem_report is not None:
        info["shirt_hem"] = hem_report
    if back_report is not None:
        info["shirt_back"] = back_report
    if wall_report is not None:
        info["shirt_wall"] = wall_report
    if eye_stray_moved is not None:
        info["eye_stray_faces_moved"] = eye_stray_moved
    if keep_head:
        info["head_slot_faces"] =sum(1 for p in player_mesh_obj.data.polygons
                                      if player_mesh_obj.data.materials[p.material_index].name == "Head")
    if eye_metrics is not None:
        info.update(eye_metrics)
        info["eye_style"] = eye_style
        info["lash_peel_faces"] = painted_report["lash_peel_faces"] if painted_report else 0
        info["eye_opening_faces"] = painted_report["eye_opening_faces"] if painted_report else None
        info["eye_select_per_eye"] = painted_report["select"]["probe_rule_count"] if painted_report else None
        info["eyes_faces"] = sum(1 for p in player_mesh_obj.data.polygons
                                 if player_mesh_obj.data.materials[p.material_index].name == "Eyes")
        info["color_attributes"] = [a.name for a in player_mesh_obj.data.color_attributes]
        info["eye_uv"] = eye_uv_report
        if painted_report is not None:
            info["lashes_mode"] = lashes
            if lashes == "line":
                for key in ("lash_faces_deleted", "faces_after_delete", "stray_deleted", "sliver_fill_added",
                            "lashline_faces", "lashline_width_mm", "lashline_width_per_eye_mm", "lashline_rings"):
                    info[key] = painted_report[key]
                info["lashline_faces_final"] = sum(1 for p in player_mesh_obj.data.polygons
                                                   if player_mesh_obj.data.materials[p.material_index].name == "LashLine")
    if keep_head:
        info["eyelashes_faces"] = sum(1 for p in player_mesh_obj.data.polygons
                                      if player_mesh_obj.data.materials[p.material_index].name == "Eyelashes")
    if unweighted != 0:
        raise RuntimeError(f"Mesh integrity check failed for {tag}: {info}")
    return info


def save_flat_kit(path: Path, body: bpy.types.Object, bones_meta: list[dict]) -> dict:
    """Body, single-layer shirt and shorts with weights and the game skeleton, in metres, for prepare_kit_drape.py."""
    arm = build_exact_manny_armature(bones_meta)
    arm.scale = (0.01, 0.01, 0.01)
    bpy.ops.object.select_all(action="DESELECT")
    arm.select_set(True)
    bpy.context.view_layer.objects.active = arm
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    keep = [arm, body, *FLAT_PARTS.values()]
    for part in FLAT_PARTS.values():
        split_faces(part)
        transfer_weights_and_bind(body, part)
    for obj in list(bpy.data.objects):
        if obj not in keep:
            bpy.data.objects.remove(obj, do_unlink=True)
    body.name = "Body"
    for obj in keep[1:]:
        obj.parent = None
        obj.modifiers.clear()
        obj.modifiers.new("Armature", "ARMATURE").object = arm
    path.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.wm.save_as_mainfile(filepath=str(path), compress=True)
    print(f"[drape] flat kit saved: {path.name}")
    return {"flat": str(path), "points": {k: len(o.data.vertices) for k, o in FLAT_PARTS.items()}}


def build_fallback_hair_caps(out_dir: Path = ASSETS_DIR) -> dict:
    """Build 3 clean static hair-cap meshes fitted to SM_FM27_FallbackHead (in cm) with strand UVs."""
    results = {}
    configs = (
        ("Short", out_dir / OUT_HAIR_SHORT_FBX.name, 12.6, 10.6, 0.48, 0.0),
        ("Medium", out_dir / OUT_HAIR_MEDIUM_FBX.name, 10.4, 9.8, 0.78, 0.9),
        ("Long", out_dir / OUT_HAIR_LONG_FBX.name, 5.2, 9.2, 1.08, 3.2),
    )
    for tag, out_fbx, z_nape_cm, z_forehead_cm, thickness_cm, nape_drop_cm in configs:
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.context.scene.unit_settings.system = "METRIC"
        bpy.context.scene.unit_settings.scale_length = 0.01
        bpy.ops.import_scene.fbx(filepath=str(IN_FALLBACK_HEAD_FBX))
        head_obj = [o for o in bpy.context.selected_objects if o.type == "MESH"][0]

        # Build natural scalp/hair shell from FallbackHead upper cranium + temples + nape
        bm = bmesh.new()
        bm.from_mesh(head_obj.data)
        bm.faces.ensure_lookup_table()
        # Keep faces on scalp dome, temples, and back of head (in Blender cm: -Y is face front, +Y is back)
        del_faces = []
        for f in bm.faces:
            c = f.calc_center_median()
            t_back = clamp01((c.y + 6.5) / 10.0)
            z_cut = lerp(z_forehead_cm + 5.6, z_nape_cm, t_back)
            # Natural temple/sideburn extension down in front of ears
            if abs(c.x) > 6.4 and -5.8 < c.y < 0.5 and c.z > 11.4:
                z_cut = min(z_cut, 11.4)
            if c.z < z_cut:
                del_faces.append(f)
        if del_faces:
            bmesh.ops.delete(bm, geom=del_faces, context="FACES")
        loose = [v for v in bm.verts if not v.link_faces]
        if loose:
            bmesh.ops.delete(bm, geom=loose, context="VERTS")

        bm.normal_update()
        bmesh.ops.smooth_vert(bm, verts=list(bm.verts), factor=0.30, use_axis_x=True, use_axis_y=True, use_axis_z=True)
        bm.normal_update()
        for v in bm.verts:
            crown_t = clamp01((v.co.z - 15.0) / 8.5)
            ang = math.atan2(v.co.x, -v.co.y)
            strand_ripple = 0.12 * math.sin(ang * 26.0 + v.co.z * 0.40) + 0.06 * math.sin(ang * 44.0)
            v.co += v.normal * (0.28 + thickness_cm * (0.55 + 0.45 * crown_t) + strand_ripple)
            if nape_drop_cm > 0.0 and v.co.y > 0.0 and v.co.z < 14.5:
                back_t = clamp01(v.co.y / 4.2)
                v.co.z -= nape_drop_cm * back_t
                v.co.y += (0.85 if tag == "Long" else 0.45) * back_t
                if tag == "Long" and abs(v.co.x) < 4.5:
                    # Subtle gathered back sweep for Long female/long hairstyles
                    v.co.x *= 0.88
                    v.co.y += 0.90 * back_t * (1.0 - abs(v.co.x) / 4.5)
        bm.normal_update()
        uv_layer = bm.loops.layers.uv.verify()
        for f in bm.faces:
            f.smooth = True
            for loop in f.loops:
                p = loop.vert.co
                u = (math.atan2(p.x, -p.y) / (2.0 * math.pi)) + 0.5
                v_coord = clamp01((p.z - 2.0) / 23.0)
                loop[uv_layer].uv = (u, v_coord)

        hair_mesh = bpy.data.meshes.new(f"SM_FM27_Hair_{tag}")
        bm.to_mesh(hair_mesh)
        bm.free()
        hair_obj = bpy.data.objects.new(f"SM_FM27_Hair_{tag}", hair_mesh)
        bpy.context.collection.objects.link(hair_obj)
        bpy.data.objects.remove(head_obj, do_unlink=True)

        mat_hair = ensure_material("FallbackHair", (0.12, 0.09, 0.07, 1.0))
        assign_single_material(hair_obj, mat_hair)

        mod = hair_obj.modifiers.new("SolidifyHair", "SOLIDIFY")
        mod.thickness = 0.35
        mod.offset = -1.0
        mod.use_rim = True
        bpy.context.view_layer.objects.active = hair_obj
        bpy.ops.object.modifier_apply(modifier=mod.name)

        bpy.ops.object.select_all(action="DESELECT")
        hair_obj.select_set(True)
        bpy.context.view_layer.objects.active = hair_obj
        bpy.ops.export_scene.fbx(
            filepath=str(out_fbx),
            use_selection=True,
            object_types={"MESH"},
            axis_forward="-Y",
            axis_up="Z",
            global_scale=1.0,
            apply_scale_options="FBX_SCALE_ALL",
            mesh_smooth_type="FACE",
        )
        results[tag] = {
            "fbx": str(out_fbx),
            "verts": len(hair_obj.data.vertices),
            "polys": len(hair_obj.data.polygons),
        }
    return results


def parse_args() -> argparse.Namespace:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    ap = argparse.ArgumentParser(description="Build FM27 player meshes")
    ap.add_argument("--variants", default="all", help="'all' or comma list like male_bt2,female_bt0")
    ap.add_argument("--out-dir", default=str(ASSETS_DIR), help="where the SKM_FM27_Player_*.fbx files are written")
    ap.add_argument("--hair", action="store_true", help="also rebuild the fallback hair caps")
    ap.add_argument("--jersey", choices=["artist", "generated"], default="generated",
                    help="generated: offset-shell jersey (default); artist: fitted free_tee_design.glb")
    ap.add_argument("--shorts", choices=["artist", "generated"], default="artist",
                    help="artist: round-r3 fitted shorts (default); generated: old offset-shell shorts")
    ap.add_argument("--keep-head", action="store_true",
                    help="keep the MetaHuman head on the body (Head material slot) instead of cutting it off")
    ap.add_argument("--eyes-from", default=None,
                    help="probe head FBX (e.g. probe_MH_male_bt2_Head.fbx) to take eyeballs from; requires --keep-head")
    ap.add_argument("--eye-style", choices=list(EYE_STYLES), default="painted",
                    help="painted (default): eyes painted onto the skin opening faces, lashes peeled to Eyelashes; "
                         "mesh: join the probe eyeball meshes (only with --eyes-from)")
    ap.add_argument("--lashes", choices=list(LASH_MODES), default="line",
                    help="painted mode only: line (default) deletes the lash cards and marks a simple upper-lid "
                         "LashLine slot; cards keeps the peeled lash cards in the Eyelashes slot")
    ap.add_argument("--kit-print", action="store_true",
                    help="also lay the kit picture around the shirt, on a third UV layer (lay_kit_print.py)")
    ap.add_argument("--kit-shoulders", action="store_true",
                    help="with --kit-print: and over the shoulders up to the collar (lay_kit_shoulders.py)")
    ap.add_argument("--settle-hem", action="store_true",
                    help="the lower edge of the shirt moves with the shorts under it (settle_shirt_hem.py)")
    ap.add_argument("--kit-shade", action="store_true",
                    help="also store how much light reaches the kit, as vertex colour (bake_kit_shade.py)")
    ap.add_argument("--longer-skin", action="store_true",
                    help="arms go on 12 cm inside the sleeves instead of 1.5")
    ap.add_argument("--hang-back", action="store_true",
                    help="the back of the shirt hangs from the shoulder blades instead of following the spine (hang_shirt_back.py)")
    ap.add_argument("--open-wall", action="store_true",
                    help="without the hidden inner wall of the shirt, which came through the outer one from afar (open_shirt_wall.py)")
    ap.add_argument("--flat-out", default=None,
                    help="only write the kit before its folds, for prepare_kit_drape.py, to this folder")
    args = ap.parse_args(argv)
    if args.eyes_from is not None:
        if not args.keep_head:
            ap.error("--eyes-from requires --keep-head")
        args.eyes_from = Path(args.eyes_from)
        if not args.eyes_from.is_file():
            ap.error(f"--eyes-from file not found: {args.eyes_from}")
    args.variant_list = list(ALL_VARIANTS) if args.variants == "all" else [v.strip() for v in args.variants.split(",") if v.strip()]
    bad = [v for v in args.variant_list if v not in ALL_VARIANTS]
    if bad:
        ap.error(f"unknown variants {bad}; choose from {ALL_VARIANTS}")
    return args


def main() -> None:
    args = parse_args()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    manny_meta = json.loads(MANNY_REF_PATH.read_text(encoding="utf-8"))
    bones_meta = manny_meta["bones"]
    mbones = {b["name"]: b for b in bones_meta}

    if args.flat_out:
        for variant in args.variant_list:
            gender, bt = variant.split("_bt")
            tag = f"{gender.capitalize()}_BT{bt}"
            info = build_player_variant(tag, ASSETS_DIR / f"mh_fullbody_{gender}_bt{bt}_raw.fbx", out_dir / "unused.fbx", bones_meta,
                                        mbones, jersey_mode=args.jersey, shorts_mode=args.shorts, flat_out=Path(args.flat_out))
            print("FLAT_KIT:", json.dumps(info))
        return

    if out_dir == ASSETS_DIR and args.variants == "all":
        report_path = OUT_REPORT_JSON
    elif args.variants == "all":
        report_path = out_dir / "stage_b3_mesh_report.json"
    else:
        report_path = out_dir / "stage_b3_mesh_report.partial.json"

    results: dict[str, dict] = {}
    failures: list[str] = []

    def write_report(final: bool) -> dict:
        report = {"variants": results}
        if final and args.hair:
            report["hair_caps"] = build_fallback_hair_caps(out_dir)
        report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        return report

    for variant in args.variant_list:
        gender, bt = variant.split("_bt")
        tag = f"{gender.capitalize()}_BT{bt}"
        raw_fbx = ASSETS_DIR / f"mh_fullbody_{gender}_bt{bt}_raw.fbx"
        out_fbx = out_dir / f"SKM_FM27_Player_{tag}.fbx"
        # A stale FBX from an earlier run must never pass as this run's output.
        if out_fbx.exists():
            out_fbx.unlink()
        try:
            results[variant] = build_player_variant(tag, raw_fbx, out_fbx, bones_meta, mbones, jersey_mode=args.jersey, shorts_mode=args.shorts, keep_head=args.keep_head, eyes_from=args.eyes_from, eye_style=args.eye_style, lashes=args.lashes, kit_print=args.kit_print, kit_shoulders=args.kit_shoulders, settle_hem=args.settle_hem, kit_shade=args.kit_shade, longer_skin=args.longer_skin, hang_back=args.hang_back, open_wall=args.open_wall)
        except Exception as exc:
            print(f"[FAIL] {variant}: {exc}")
            traceback.print_exc()
            results[variant] = {"failed": True, "error": str(exc)}
            failures.append(variant)
            if out_fbx.exists():
                out_fbx.unlink()
        write_report(final=False)

    if out_dir == ASSETS_DIR:
        for gender, legacy in (("male", OUT_MALE_FBX), ("female", OUT_FEMALE_FBX)):
            if f"{gender}_bt2" in results and not results[f"{gender}_bt2"].get("failed"):
                shutil.copy2(ASSETS_DIR / f"SKM_FM27_Player_{gender.capitalize()}_BT2.fbx", legacy)

    report = write_report(final=True)
    print("STAGE_B3_MESH_REPORT:", json.dumps(report))
    if failures:
        print(f"[SUMMARY] {len(failures)} of {len(args.variant_list)} variant(s) failed: {', '.join(failures)}")
        sys.exit(1)


if __name__ == "__main__":
    main()
