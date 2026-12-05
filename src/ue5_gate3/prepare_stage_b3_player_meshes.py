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

import bmesh
import bpy
import mathutils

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
ARTIST_SHORTS_R3 = dict(hem_z=0.62, crotch_z=0.66, ease_loose=0.020)  # r3 fit; looseness 0.038 -> 0.020 (user, 2026-12-05: skirt look on female bodies)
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
SLEEVE_LEN_M = 0.165
SLEEVE_CLIP_RADIUS_M = 0.09
JERSEY_GAP_M = 0.009
JERSEY_GAP_SHOULDER_M = 0.005  # gap above z 1.38 (shoulders); blends from JERSEY_GAP_M over z 1.30-1.38
JERSEY_HEM_EXTRA_M = 0.007
JERSEY_THICKNESS_M = 0.003
SKIN_MARGIN_M = 0.015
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


def kit_clip_functions(joints: dict[str, mathutils.Vector], neck: dict | None, slack: float = 0.0, sleeves: bool = True) -> list:
    """Implicit regions (value > 0 means outside the jersey) for the hem and both sleeve ends, plus the neckline if
    neck carries cut_height. Every function is linear along the cut direction so the cut is an exact plane (slack > 0
    gives a rough, longer pre-clip). Sleeve and hem are planes, not distance fields.
    """

    fns = [(CUT_HEM, lambda p: (HEM_Z_M - slack) - p.z)]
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


def project_jersey_uvs(
    jersey_obj: bpy.types.Object,
    joints: dict[str, mathutils.Vector],
    neck: dict,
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
        n_low = sum(1 for z in zs if z <= HEM_Z_M + 0.02)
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
            raise RuntimeError(f"jersey UV sanity: {n_low} {side} sleeve faces at or below hem+0.02 (z <= {HEM_Z_M + 0.02:.3f})")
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
    z_hem = HEM_Z_M

    def unwrap_sleeve_loop_v(v_perp_loop: mathutils.Vector, v_perp_center: mathutils.Vector) -> float:
        ang_c = math.atan2(-v_perp_center.y, v_perp_center.z)
        ang_l = math.atan2(-v_perp_loop.y, v_perp_loop.z)
        da = (ang_l - ang_c + math.pi) % (2.0 * math.pi) - math.pi
        ang_cont = max(-math.pi, min(math.pi, ang_c + da))
        t_wrap = clamp01(0.5 + ang_cont / math.pi)
        return lerp(420.0, 710.0, t_wrap)

    for f, c, is_collar, side in info:
        for loop in f.loops:
            p = loop.vert.co
            if is_collar:
                # Map the collar band radially across the Sortitoutsi printed collar trim (r=43..53 px around 512,595):
                # band top edge (collar_t = 1) on the inner radius, rim edge (collar_t = 0) on the outer radius.
                r_px = lerp(53.0, 43.0, clamp01(loop.vert[collar_t_layer]))
                ang = math.atan2(-(p.y - neck["cy"]), p.x - neck["cx"])
                loop[uv_layer].uv = px_to_uv(512.0 + r_px * math.cos(ang), 595.0 + r_px * math.sin(ang))
            elif side is not None:
                sh = joints[f"upperarm_{side}"]
                arm_dir = (joints[f"lowerarm_{side}"] - sh).normalized()
                c_perp = (c - sh) - arm_dir * (c - sh).dot(arm_dir)
                t_len = clamp01((p - sh).dot(arm_dir) / 0.165)
                v_perp = (p - sh) - arm_dir * (p - sh).dot(arm_dir)
                y_px = unwrap_sleeve_loop_v(v_perp, c_perp)
                x_px = lerp(582.0, 770.0, t_len) if side == "l" else lerp(442.0, 254.0, t_len)
                loop[uv_layer].uv = px_to_uv(x_px, y_px)
            elif c.y < -0.005:
                t_x = clamp01((p.x + torso_half_w) / (2.0 * torso_half_w))
                x_px = lerp(358.0, 666.0, t_x)
                t_z = clamp01((1.460 - p.z) / (1.460 - z_hem))
                y_px = lerp(656.0, 996.0, t_z)
                loop[uv_layer].uv = px_to_uv(x_px, y_px)
            else:
                t_x = clamp01((p.x + torso_half_w) / (2.0 * torso_half_w))
                x_px = lerp(358.0, 666.0, t_x)
                t_z = clamp01((1.490 - p.z) / (1.490 - z_hem))
                y_px = lerp(538.0, 140.0, t_z)
                loop[uv_layer].uv = px_to_uv(x_px, y_px)

    print(f"[jersey_uv] torso_half_w={torso_half_w:.4f} torso faces={len(torso_faces)}")
    bm.to_mesh(jersey_obj.data)
    bm.free()
    jersey_obj.data.update()


def build_jersey_mesh(
    human_obj: bpy.types.Object,
    joints: dict[str, mathutils.Vector],
    neck: dict,
    skin_ref_obj: bpy.types.Object,
) -> bpy.types.Object:
    """Fitted offset shell of the real torso + short-sleeve surface with a crew neckline and rolled collar band."""
    arm_groups = {
        side: [vg.index for vg in human_obj.vertex_groups if vg.name.endswith(f"_{side}") and vg.name.startswith(ARM_GROUP_PREFIXES)]
        for side in "lr"
    }

    def clip_region(bm: bmesh.types.BMesh) -> None:
        # Rough pre-clip only (longer sleeve, lower hem, no neckline); the exact cuts happen on the finished shell.
        for _, fn in kit_clip_functions(joints, None, slack=PRECLIP_SLACK_M, sleeves=False):
            clip_by_function(bm, fn, CUT_NONE)
        for _, fn in sleeve_cut_fns(lambda: bm, joints, arm_groups, PRECLIP_SLACK_M):
            clip_by_vertex_values(bm, fn, CUT_NONE)
        keep_largest_component(bm)

    def hem_gap(co: mathutils.Vector, nrm: mathutils.Vector) -> float:
        # Untucked jersey hangs a little proud of the shorts waistband below the hips.
        # Above z 1.30 the shoulder gap is below JERSEY_GAP_M, so this flare goes negative there (intended).
        return JERSEY_HEM_EXTRA_M * (1.0 - smoothstep((co.z - HEM_Z_M) / 0.12)) + (jersey_gap_m(co.z) - JERSEY_GAP_M)

    def finish_shell(bm: bmesh.types.BMesh, skin_tree: mathutils.bvhtree.BVHTree) -> None:
        bm.verts.ensure_lookup_table()
        # 1. Tent the shell over the body (outward-only smoothing), armpit slot included.
        tent_shell(bm, skin_tree, joints, lambda p: jersey_gap_m(p.z) + hem_gap(p, None))
        bm.normal_update()
        # 2. Neckline curve measured on the tented shell, then exact cuts: sleeve and hem planes, neck prism.
        set_neckline_params(neck, mathutils.bvhtree.BVHTree.FromBMesh(bm), skin_tree)
        for tag, fn in kit_clip_functions(joints, neck, sleeves=False):
            clip_by_function(bm, fn, tag)
        for tag, fn in sleeve_cut_fns(lambda: bm, joints, arm_groups):
            clip_by_vertex_values(bm, fn, tag)
        keep_largest_component(bm)
        # 3. Relax every cut edge along the surface; sleeve and hem edges stay on their planes.
        planes = {CUT_HEM: ((0.0, 0.0, HEM_Z_M), mathutils.Vector((0.0, 0.0, 1.0)))}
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
    project_jersey_uvs(jersey_obj, joints, neck)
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
        for loop in f.loops:
            p = loop.vert.co
            t_z = clamp01((z_top - p.z) / (z_top - z_bot))
            y_px = lerp(788.0, 1016.0, t_z)
            dx = (p.x - leg_cx) if is_left else -(p.x - leg_cx)
            dy = -p.y
            ang = math.atan2(dy, dx)
            t_u = clamp01(0.5 + (ang / math.pi) * 0.46)
            x_px = lerp(698.0, 1010.0, t_u) if is_left else lerp(14.0, 326.0, t_u)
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


def build_artist_shorts_mesh(human_obj: bpy.types.Object) -> bpy.types.Object:
    """Artist shorts: the round-r3 fit of the Style3D GLB to human_obj (posed and head-free, as build_player_variant
    leaves it), then the same Sortitoutsi kit UVs as the generated shorts. Weights are bound by build_player_variant."""
    if not ARTIST_SHORTS_GLB.is_file():
        raise FileNotFoundError(f"artist shorts GLB missing: {ARTIST_SHORTS_GLB}")
    fit_dir = str(Path(__file__).resolve().parent)
    if fit_dir not in sys.path:
        sys.path.insert(0, fit_dir)
    import fit_artist_garment

    verts, tris, _metrics = fit_artist_garment.fit_shorts_geometry(human_obj, ARTIST_SHORTS_GLB, **ARTIST_SHORTS_R3)
    LAST_SHORTS_METRICS.clear()
    LAST_SHORTS_METRICS.update(_shorts_metrics_summary(_metrics, len(tris)))
    me = bpy.data.meshes.new("ShortsMesh")
    me.from_pydata([tuple(float(c) for c in v) for v in verts], [], [tuple(int(i) for i in t) for t in tris])
    me.update()
    for m in human_obj.data.materials:
        me.materials.append(m)
    me.shade_smooth()
    obj = bpy.data.objects.new("ShortsMesh", me)
    bpy.context.collection.objects.link(obj)
    apply_shorts_uvs(obj, z_top=float(verts[:, 2].max()), z_bot=ARTIST_SHORTS_R3["hem_z"])
    return obj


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
        for loop in f.loops:
            p = loop.vert.co
            t_z = clamp01((z_top - p.z) / (z_top - z_bot))
            y_px = lerp(436.0, 692.0, t_z)
            dx = (p.x - leg_cx) if is_left else -(p.x - leg_cx)
            dy_front = -(p.y - leg_cy)
            ang = math.atan2(dx, dy_front)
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


def trim_covered_skin(
    human_obj: bpy.types.Object,
    joints: dict[str, mathutils.Vector],
    neck: dict,
) -> int:
    """Delete skin only where jersey or shorts fully cover it, keeping SKIN_MARGIN_M of skin inside every kit edge."""
    bm_b = bmesh.new()
    bm_b.from_mesh(human_obj.data)
    bm_b.verts.ensure_lookup_table()
    bm_b.faces.ensure_lookup_table()
    clip_fns = [fn for _, fn in kit_clip_functions(joints, neck)]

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
        in_kit[v.index] and all(fn(v.co) <= -SKIN_MARGIN_M for fn in clip_fns) for v in bm_b.verts
    ]


    def under_shorts(co: mathutils.Vector) -> bool:
        return 0.630 + SKIN_MARGIN_M <= co.z <= 0.962 - SKIN_MARGIN_M and abs(co.x) <= 0.270 - SKIN_MARGIN_M

    del_faces = []
    for f in bm_b.faces:
        if all(jersey_deep[v.index] or under_shorts(v.co) for v in f.verts):
            del_faces.append(f)
        elif f.calc_center_median().z < 0.405:  # lower legs and feet are replaced by socks and boots
            del_faces.append(f)
    if del_faces:
        bmesh.ops.delete(bm_b, geom=del_faces, context="FACES")
    loose = [v for v in bm_b.verts if not v.link_faces]
    if loose:
        bmesh.ops.delete(bm_b, geom=loose, context="VERTS")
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


def build_player_variant(
    tag: str,
    raw_fbx: Path,
    out_fbx: Path,
    bones_meta: list[dict],
    mbones: dict[str, dict],
    shorts_mode: str = "artist",
    keep_head: bool = False,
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
    remove_metahuman_head(human_obj)

    # Decimate MetaHuman body ~0.48 before garment shell extraction so 22 players stay fast on 8 GB RTX 2070 Super
    dec_pre = human_obj.modifiers.new("PreDecimate", "DECIMATE")
    dec_pre.ratio = 0.48
    bpy.context.view_layer.objects.active = human_obj
    bpy.ops.object.modifier_apply(modifier=dec_pre.name)
    if head_obj is not None:
        dec_head = head_obj.modifiers.new("PreDecimate", "DECIMATE")
        dec_head.ratio = 0.48
        bpy.context.view_layer.objects.active = head_obj
        bpy.ops.object.modifier_apply(modifier=dec_head.name)

    jersey_obj = build_jersey_mesh(human_obj, joints, neck, weight_ref_obj)
    shorts_obj = build_artist_shorts_mesh(human_obj) if shorts_mode == "artist" else build_shorts_mesh(human_obj)
    socks_obj = build_socks_mesh(human_obj)
    boots_obj = build_boots_mesh(human_obj)

    skin_faces_removed = trim_covered_skin(human_obj, joints, neck)

    for part in (jersey_obj, shorts_obj, socks_obj, boots_obj):
        transfer_weights_and_bind(weight_ref_obj, part)
    bpy.data.objects.remove(weight_ref_obj, do_unlink=True)

    # Prevent cross-leg weight bleed between left/right thighs and calves on shorts and socks during wide strides
    for leg_part, max_z in ((shorts_obj, 0.86), (socks_obj, 0.50)):
        l_vgs = [leg_part.vertex_groups.get(n) for n in ("thigh_l", "calf_l", "foot_l", "ball_l")]
        r_vgs = [leg_part.vertex_groups.get(n) for n in ("thigh_r", "calf_r", "foot_r", "ball_r")]
        pelvis_vg = leg_part.vertex_groups.get("pelvis")
        for v in leg_part.data.vertices:
            if v.co.z >= max_z or abs(v.co.x) < 0.015:
                continue
            bad_vgs = r_vgs if v.co.x > 0.0 else l_vgs
            keep_vg = leg_part.vertex_groups.get("thigh_l" if v.co.x > 0.0 else "thigh_r") if leg_part is shorts_obj else leg_part.vertex_groups.get("calf_l" if v.co.x > 0.0 else "calf_r")
            reclaimed = 0.0
            for bvg in bad_vgs:
                if bvg is not None:
                    w = next((g.weight for g in v.groups if g.group == bvg.index), 0.0)
                    if w > 1e-6:
                        reclaimed += w
                        bvg.remove([v.index])
            if reclaimed > 1e-6:
                dst = keep_vg or pelvis_vg
                if dst is not None:
                    dst.add([v.index], reclaimed, "ADD")
        bpy.context.view_layer.objects.active = leg_part
        bpy.ops.object.mode_set(mode="WEIGHT_PAINT")
        bpy.ops.object.vertex_group_normalize_all(group_select_mode="ALL", lock_active=False)
        bpy.ops.object.mode_set(mode="OBJECT")

    mat_skin = ensure_material("Skin", (0.76, 0.56, 0.45, 1.0))
    mat_kit = ensure_material("KitCloth", (0.75, 0.10, 0.12, 1.0))
    mat_boots = ensure_material("Boots", (0.08, 0.08, 0.10, 1.0))

    assign_single_material(human_obj, mat_skin)
    assign_single_material(jersey_obj, mat_kit)
    assign_single_material(shorts_obj, mat_kit)
    assign_single_material(socks_obj, mat_kit)
    assign_single_material(boots_obj, mat_boots)
    if head_obj is not None:
        assign_single_material(head_obj, ensure_material("Head", (0.76, 0.56, 0.45, 1.0)))

    bpy.ops.object.select_all(action="DESELECT")
    for obj in (human_obj, jersey_obj, shorts_obj, socks_obj, boots_obj):
        obj.select_set(True)
    if head_obj is not None:
        head_obj.select_set(True)
    bpy.context.view_layer.objects.active = human_obj
    bpy.ops.object.join()
    player_mesh_obj = bpy.context.view_layer.objects.active
    player_mesh_obj.name = f"SKM_FM27_Player_{tag}"
    if keep_head:
        # Move the "Head" slot to the end so the FBX reads ['Skin', 'KitCloth', 'Boots', 'Head'].
        me = player_mesh_obj.data
        old_mats = list(me.materials)
        order = sorted(range(len(old_mats)), key=lambda i: (old_mats[i].name == "Head", i))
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

    arm_obj = build_exact_manny_armature(bones_meta)
    mod = player_mesh_obj.modifiers.new("Armature", "ARMATURE")
    mod.object = arm_obj
    player_mesh_obj.parent = arm_obj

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
    if keep_head:
        info["head_slot_faces"] = sum(1 for p in player_mesh_obj.data.polygons
                                      if player_mesh_obj.data.materials[p.material_index].name == "Head")
    if unweighted != 0:
        raise RuntimeError(f"Mesh integrity check failed for {tag}: {info}")
    return info


def build_fallback_hair_caps() -> dict:
    """Build 3 clean static hair-cap meshes fitted to SM_FM27_FallbackHead (in cm) with strand UVs."""
    results = {}
    configs = (
        ("Short", OUT_HAIR_SHORT_FBX, 12.6, 10.6, 0.48, 0.0),
        ("Medium", OUT_HAIR_MEDIUM_FBX, 10.4, 9.8, 0.78, 0.9),
        ("Long", OUT_HAIR_LONG_FBX, 5.2, 9.2, 1.08, 3.2),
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
    ap.add_argument("--shorts", choices=["artist", "generated"], default="artist",
                    help="artist: round-r3 fitted shorts (default); generated: old offset-shell shorts")
    ap.add_argument("--keep-head", action="store_true",
                    help="keep the MetaHuman head on the body (Head material slot) instead of cutting it off")
    args = ap.parse_args(argv)
    args.variant_list = list(ALL_VARIANTS) if args.variants == "all" else [v.strip() for v in args.variants.split(",") if v.strip()]
    bad = [v for v in args.variant_list if v not in ALL_VARIANTS]
    if bad:
        ap.error(f"unknown variants {bad}; choose from {ALL_VARIANTS}")
    if args.variants == "all":
        args.hair = True
    return args


def main() -> None:
    args = parse_args()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    manny_meta = json.loads(MANNY_REF_PATH.read_text(encoding="utf-8"))
    bones_meta = manny_meta["bones"]
    mbones = {b["name"]: b for b in bones_meta}

    results: dict[str, dict] = {}
    for variant in args.variant_list:
        gender, bt = variant.split("_bt")
        tag = f"{gender.capitalize()}_BT{bt}"
        raw_fbx = ASSETS_DIR / f"mh_fullbody_{gender}_bt{bt}_raw.fbx"
        out_fbx = out_dir / f"SKM_FM27_Player_{tag}.fbx"
        results[variant] = build_player_variant(tag, raw_fbx, out_fbx, bones_meta, mbones, shorts_mode=args.shorts, keep_head=args.keep_head)

    if out_dir == ASSETS_DIR:
        for gender, legacy in (("male", OUT_MALE_FBX), ("female", OUT_FEMALE_FBX)):
            if f"{gender}_bt2" in results:
                shutil.copy2(ASSETS_DIR / f"SKM_FM27_Player_{gender.capitalize()}_BT2.fbx", legacy)

    report = {"variants": results}
    if args.hair:
        report["hair_caps"] = build_fallback_hair_caps()
    if args.variants == "all":
        report_path = OUT_REPORT_JSON
    else:
        report_path = out_dir / "stage_b3_mesh_report.partial.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("STAGE_B3_MESH_REPORT:", json.dumps(report))


if __name__ == "__main__":
    main()
