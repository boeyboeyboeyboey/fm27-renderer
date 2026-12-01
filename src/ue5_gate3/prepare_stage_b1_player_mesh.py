"""Generate a headless CC0 MPFB2 athletic footballer mesh rigged to UE5 SK_Mannequin with Sortitoutsi 3D kit UVs.

Run via Blender:
  blender.exe --background --python src/ue5_gate3/prepare_stage_b1_player_mesh.py
"""

from __future__ import annotations

import json
import math
from pathlib import Path
import sys

import bmesh
import bpy
import mathutils
from bl_ext.blender_org.mpfb.services.humanservice import HumanService
from bl_ext.blender_org.mpfb.services.targetservice import TargetService

REPO_ROOT = Path(r"E:\Projects\fm27-renderer")
MANNY_REF_PATH = REPO_ROOT / "recordings" / "ue5" / "manny_ref_full.json"
OUT_DIR = REPO_ROOT / "downloads" / "stage_b_assets"
OUT_PLAYER_FBX = OUT_DIR / "SKM_FM27_Player_Headless.fbx"
OUT_HEAD_FBX = OUT_DIR / "SM_FM27_FallbackHead.fbx"
OUT_REPORT_JSON = OUT_DIR / "player_mesh_report.json"

# Sortitoutsi 1024x1024 kit UV layout (measured directly from 602_home_3d.png / 602_gk_home_3d.png).
# Image coordinates (px in 0..1024, origin top-left) -> Blender UV (u = x/1024, v = 1 - y/1024).
ATLAS_SIZE = 1024.0


def px_to_uv(x_px: float, y_px: float) -> tuple[float, float]:
    return (x_px / ATLAS_SIZE, 1.0 - (y_px / ATLAS_SIZE))


def ue_cm_to_bl_m(v_cm: list[float]) -> mathutils.Vector:
    return mathutils.Vector((v_cm[0] / 100.0, -v_cm[1] / 100.0, v_cm[2] / 100.0))


def clamp01(x: float) -> float:
    return max(0.0, min(1.0, x))


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def ensure_material(name: str, rgba: tuple[float, float, float, float]) -> bpy.types.Material:
    mat = bpy.data.materials.get(name) or bpy.data.materials.new(name=name)
    mat.diffuse_color = rgba
    return mat


def ue_cm_to_bl_cm(v_cm: list[float]) -> mathutils.Vector:
    return mathutils.Vector((v_cm[0], -v_cm[1], v_cm[2]))


def build_exact_manny_armature(bones_meta: list[dict]) -> bpy.types.Object:
    arm_data = bpy.data.armatures.new("SK_Mannequin_Arm")
    arm_obj = bpy.data.objects.new("Armature", arm_data)
    bpy.context.collection.objects.link(arm_obj)
    bpy.context.view_layer.objects.active = arm_obj
    bpy.ops.object.mode_set(mode="EDIT")

    # Reflection S = diag(1, -1, 1) turns UE5 left-handed basis into Blender right-handed basis (det = +1).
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


def pose_mpfb_to_manny(bm_obj: bpy.types.Object, rig_obj: bpy.types.Object, mbones: dict[str, dict]) -> None:
    """Scale/shift MPFB2 human to Manny height and swing limb bones to match SK_Mannequin A-pose."""
    # First normalize height & floor contact on the mesh+rig pair before posing
    zs = [v.co.z for v in bm_obj.data.vertices]
    min_z, max_z = min(zs), max(zs)
    cur_h = max(0.5, max_z - min_z)
    target_h = 1.776  # Match Manny estimated_height_m (head_z 162.6 cm + ~15 cm cranium)
    scale_fac = target_h / cur_h

    # Compute ankle/foot center Z shift so foot_l matches Manny foot_l Z (~0.082 m) and toes touch Z=0
    bpy.ops.object.mode_set(mode="OBJECT")
    rig_obj.scale = (scale_fac, scale_fac, scale_fac)
    bpy.context.view_layer.objects.active = rig_obj
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)

    # Shift rig+mesh vertically so lowest foot vertex sits at Z = 0.002 m
    bpy.context.view_layer.update()
    depsgraph = bpy.context.evaluated_depsgraph_get()
    eval_bm = bm_obj.evaluated_get(depsgraph)
    eval_mesh = eval_bm.to_mesh()
    min_z_world = min((bm_obj.matrix_world @ v.co).z for v in eval_mesh.vertices)
    eval_bm.to_mesh_clear()

    z_shift = -min_z_world
    rig_obj.location.z += z_shift
    bpy.context.view_layer.objects.active = rig_obj
    bpy.ops.object.transform_apply(location=True, rotation=False, scale=False)
    bpy.context.view_layer.update()

    # Align torso / limbs in Pose Mode to match Manny's joint directions cleanly
    bpy.context.view_layer.objects.active = rig_obj
    bpy.ops.object.mode_set(mode="POSE")

    def swing_bone_to_manny(mpfb_bname: str, manny_start: str, manny_end: str, blend: float = 1.0) -> None:
        pb = rig_obj.pose.bones.get(mpfb_bname)
        if not pb:
            return
        cur_dir = (pb.tail - pb.head).normalized()
        tgt_dir = (ue_cm_to_bl_m(mbones[manny_end]["cs_pos_cm"]) - ue_cm_to_bl_m(mbones[manny_start]["cs_pos_cm"])).normalized()
        if cur_dir.length < 1e-6 or tgt_dir.length < 1e-6:
            return
        q_delta = cur_dir.rotation_difference(tgt_dir)
        q_delta = mathutils.Quaternion((1.0, 0.0, 0.0, 0.0)).slerp(q_delta, blend)
        # Apply world/armature-space delta to pose bone matrix
        m_rot = q_delta.to_matrix().to_4x4()
        pb.matrix = mathutils.Matrix.Translation(pb.head) @ m_rot @ mathutils.Matrix.Translation(-pb.head) @ pb.matrix
        bpy.context.view_layer.update()

    for side in ("l", "r"):
        swing_bone_to_manny(f"upperarm_{side}", f"upperarm_{side}", f"lowerarm_{side}", 1.0)
        swing_bone_to_manny(f"lowerarm_{side}", f"lowerarm_{side}", f"hand_{side}", 1.0)
        swing_bone_to_manny(f"thigh_{side}", f"thigh_{side}", f"calf_{side}", 1.0)
        swing_bone_to_manny(f"calf_{side}", f"calf_{side}", f"foot_{side}", 1.0)
        swing_bone_to_manny(f"foot_{side}", f"foot_{side}", f"ball_{side}", 0.85)

    bpy.ops.object.mode_set(mode="OBJECT")

    # Bake posed mesh into bm_obj vertices
    bpy.context.view_layer.objects.active = bm_obj
    arm_mod = next((m for m in bm_obj.modifiers if m.type == "ARMATURE"), None)
    if arm_mod is not None:
        bpy.ops.object.modifier_apply(modifier=arm_mod.name)

    # Apply bm_obj world transform to vertices
    bm_obj.parent = None
    bpy.context.view_layer.objects.active = bm_obj
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

    # Fine-align pelvis height / foot floor after pose bake
    min_z_final = min(v.co.z for v in bm_obj.data.vertices)
    if abs(min_z_final) > 1e-4:
        for v in bm_obj.data.vertices:
            v.co.z -= min_z_final
    bm_obj.data.update()


def clean_mpfb_helper_geometry(bm_obj: bpy.types.Object) -> None:
    """Keep only external body surface (remove MakeHuman HelperGeometry, JointCubes, genitals, inner mouth)."""
    keep_vg = bm_obj.vertex_groups.get("body")
    helper_vg = bm_obj.vertex_groups.get("HelperGeometry")
    joint_vg = bm_obj.vertex_groups.get("JointCubes")
    genital_vg = bm_obj.vertex_groups.get("genitals")
    if not keep_vg:
        return

    bm = bmesh.new()
    bm.from_mesh(bm_obj.data)
    bm.verts.ensure_lookup_table()
    dlayer = bm.verts.layers.deform.active

    drop_indices = set()
    for v in bm.verts:
        deform = v[dlayer] if dlayer else {}
        in_body = keep_vg.index in deform
        is_helper = (helper_vg and helper_vg.index in deform) or (joint_vg and joint_vg.index in deform)
        is_genital = genital_vg and genital_vg.index in deform
        if not in_body or is_helper or is_genital:
            drop_indices.add(v.index)

    to_del = [v for v in bm.verts if v.index in drop_indices]
    if to_del:
        bmesh.ops.delete(bm, geom=to_del, context="VERTS")
    bm.to_mesh(bm_obj.data)
    bm.free()
    bm_obj.data.update()


def remap_mpfb_weights_to_manny(bm_obj: bpy.types.Object, valid_bone_names: set[str]) -> None:
    """Map MPFB2 game_engine vertex groups onto UE5 SK_Mannequin bone names and drop helper groups."""
    # Rename Root -> root
    if "Root" in bm_obj.vertex_groups and "root" not in bm_obj.vertex_groups:
        bm_obj.vertex_groups["Root"].name = "root"

    # Distribute spine_02 -> spine_02/spine_03, spine_03 -> spine_04/spine_05, neck_01 -> neck_01/neck_02
    mesh = bm_obj.data
    def split_group_by_z(src_name: str, low_name: str, high_name: str, z_low: float, z_high: float) -> None:
        src = bm_obj.vertex_groups.get(src_name)
        if not src:
            return
        g_low = bm_obj.vertex_groups.get(low_name) or bm_obj.vertex_groups.new(name=low_name)
        g_high = bm_obj.vertex_groups.get(high_name) or bm_obj.vertex_groups.new(name=high_name)
        for v in mesh.vertices:
            w = 0.0
            for g in v.groups:
                if g.group == src.index:
                    w = g.weight
                    break
            if w <= 1e-5:
                continue
            t = clamp01((v.co.z - z_low) / max(1e-4, z_high - z_low))
            if low_name != src_name:
                g_low.add([v.index], w * (1.0 - t), "ADD")
            if high_name != src_name:
                g_high.add([v.index], w * t, "ADD")
            if low_name == src_name:
                g_low.add([v.index], w * (1.0 - t), "REPLACE")
            elif high_name == src_name:
                g_high.add([v.index], w * t, "REPLACE")

    # First copy spine_03 -> spine_04/spine_05 before overwriting spine_03
    split_group_by_z("spine_03", "spine_04", "spine_05", 1.22, 1.42)
    if "spine_03" in bm_obj.vertex_groups:
        bm_obj.vertex_groups.remove(bm_obj.vertex_groups["spine_03"])
    split_group_by_z("spine_02", "spine_02", "spine_03", 1.06, 1.16)
    split_group_by_z("neck_01", "neck_01", "neck_02", 1.46, 1.54)

    # Remove non-bone helper vertex groups (body, Left, Mid, Right, genitals, etc.) before normalizing
    for vg in list(bm_obj.vertex_groups):
        if vg.name not in valid_bone_names:
            bm_obj.vertex_groups.remove(vg)

    # Normalize all bone vertex weights cleanly
    bpy.context.view_layer.objects.active = bm_obj
    bpy.ops.object.mode_set(mode="WEIGHT_PAINT")
    bpy.ops.object.vertex_group_normalize_all(group_select_mode="ALL", lock_active=False)
    bpy.ops.object.mode_set(mode="OBJECT")


def build_uv_cylinder_garment(
    name: str,
    rings: list[tuple[list[mathutils.Vector], float]],
    u_fn,
    v_fn,
    closed_top: bool = False,
    closed_bottom: bool = False,
    flip_normals: bool = False,
) -> bpy.types.Object:
    """Create a clean quad-grid garment shell from vertex rings with explicit Sortitoutsi UVs."""
    bm = bmesh.new()
    uv_layer = bm.loops.layers.uv.new("UVMap")
    ring_verts: list[list[bmesh.types.BMVert]] = []
    n_seg = len(rings[0][0])

    for pts, _ in rings:
        row = [bm.verts.new(p) for p in pts]
        ring_verts.append(row)

    bm.verts.ensure_lookup_table()
    for r in range(len(ring_verts) - 1):
        row_a = ring_verts[r]
        row_b = ring_verts[r + 1]
        for i in range(n_seg):
            j = (i + 1) % n_seg
            verts = [row_a[i], row_a[j], row_b[j], row_b[i]]
            if flip_normals:
                verts = list(reversed(verts))
            f = bm.faces.new(verts)
            f.smooth = True
            for loop in f.loops:
                v = loop.vert
                # Find (r_idx, i_idx)
                if v in row_a:
                    ri, ii = r, row_a.index(v)
                else:
                    ri, ii = r + 1, row_b.index(v)
                u = u_fn(ri, ii, n_seg, v.co)
                vv = v_fn(ri, ii, len(ring_verts), v.co)
                loop[uv_layer].uv = (u, vv)

    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    return obj


def extract_anatomical_shell_by_predicate(
    src_obj: bpy.types.Object,
    name: str,
    face_pred,
    offset_m: float,
    smooth_iters: int = 2,
    flare_fn=None,
    post_bm_fn=None,
) -> bpy.types.Object:
    """Copy faces from posed body, apply smooth drape, guarantee >= offset_m skin clearance."""
    copy_obj = src_obj.copy()
    copy_obj.data = src_obj.data.copy()
    copy_obj.name = name
    bpy.context.collection.objects.link(copy_obj)

    # Build BVH of underlying skin mesh so smoothed cloth never shrinks inside skin
    bvh_src = bmesh.new()
    bvh_src.from_mesh(src_obj.data)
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
    if smooth_iters > 0:
        for _ in range(smooth_iters):
            bmesh.ops.smooth_vert(bm, verts=list(bm.verts), factor=0.25, use_axis_x=True, use_axis_y=True, use_axis_z=True)
    bm.normal_update()

    # Offset outward and enforce minimum clearance against src skin BVH (prevents all poke-through)
    for v in bm.verts:
        extra = flare_fn(v.co, v.normal) if flare_fn else 0.0
        target_clear = offset_m + extra
        v.co += v.normal * target_clear
        loc, nrm, _, _ = bvh_tree.find_nearest(v.co)
        if loc is not None and nrm.length_squared > 1e-8:
            signed = (v.co - loc).dot(nrm)
            if signed < target_clear:
                v.co = loc + nrm * target_clear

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


def project_jersey_uvs(jersey_obj: bpy.types.Object, mbones: dict[str, dict]) -> None:
    """Map jersey front, back, collar, and short sleeves onto Sortitoutsi 1024x1024 atlas."""
    bm = bmesh.new()
    bm.from_mesh(jersey_obj.data)
    uv_layer = bm.loops.layers.uv.verify()

    sh_l = ue_cm_to_bl_m(mbones["upperarm_l"]["cs_pos_cm"])
    sh_r = ue_cm_to_bl_m(mbones["upperarm_r"]["cs_pos_cm"])
    el_l = ue_cm_to_bl_m(mbones["lowerarm_l"]["cs_pos_cm"])
    el_r = ue_cm_to_bl_m(mbones["lowerarm_r"]["cs_pos_cm"])

    arm_dir_l = (el_l - sh_l).normalized()
    arm_dir_r = (el_r - sh_r).normalized()

    # Torso bounds
    z_hem = 0.892
    z_neck = 1.405
    torso_half_w = 0.205

    def unwrap_sleeve_loop_v(v_perp_loop: mathutils.Vector, v_perp_center: mathutils.Vector) -> float:
        # Unwrap continuously relative to face center so no triangle ever crosses the +-pi armpit branch cut
        ang_c = math.atan2(-v_perp_center.y, v_perp_center.z)
        ang_l = math.atan2(-v_perp_loop.y, v_perp_loop.z)
        da = (ang_l - ang_c + math.pi) % (2.0 * math.pi) - math.pi
        ang_cont = max(-math.pi, min(math.pi, ang_c + da))
        t_wrap = clamp01(0.5 + ang_cont / math.pi)
        return lerp(420.0, 710.0, t_wrap)

    # Split faces cleanly into: collar, left sleeve, right sleeve, front torso, back torso
    for f in bm.faces:
        c = f.calc_center_median()
        is_collar = c.z > 1.382 and abs(c.x) < 0.105
        proj_l = (c - sh_l).dot(arm_dir_l)
        proj_r = (c - sh_r).dot(arm_dir_r)
        is_left_sleeve = c.x > 0.192 and proj_l > 0.005
        is_right_sleeve = c.x < -0.192 and proj_r > 0.005
        c_perp_l = (c - sh_l) - arm_dir_l * proj_l
        c_perp_r = (c - sh_r) - arm_dir_r * proj_r

        for loop in f.loops:
            p = loop.vert.co
            if is_collar:
                ang = math.atan2(-(p.y + 0.020), p.x)
                u = 0.500 + 0.038 * math.cos(ang)
                v_px = 585.0 + 38.0 * math.sin(ang)
                loop[uv_layer].uv = (clamp01(u), clamp01(1.0 - v_px / ATLAS_SIZE))
            elif is_left_sleeve:
                t_len = clamp01((p - sh_l).dot(arm_dir_l) / 0.165)
                x_px = lerp(582.0, 770.0, t_len)
                v_perp = (p - sh_l) - arm_dir_l * (p - sh_l).dot(arm_dir_l)
                y_px = unwrap_sleeve_loop_v(v_perp, c_perp_l)
                loop[uv_layer].uv = px_to_uv(x_px, y_px)
            elif is_right_sleeve:
                t_len = clamp01((p - sh_r).dot(arm_dir_r) / 0.165)
                x_px = lerp(442.0, 254.0, t_len)
                v_perp = (p - sh_r) - arm_dir_r * (p - sh_r).dot(arm_dir_r)
                y_px = unwrap_sleeve_loop_v(v_perp, c_perp_r)
                loop[uv_layer].uv = px_to_uv(x_px, y_px)
            elif c.y < -0.005:
                # Shirt FRONT (-Y in Blender): wearer's right (-X) -> x_px=360, wearer's left (+X) -> x_px=664
                t_x = clamp01((p.x + torso_half_w) / (2.0 * torso_half_w))
                x_px = lerp(358.0, 666.0, t_x)
                t_z = clamp01((z_neck - p.z) / (z_neck - z_hem))  # 0 at neck, 1 at hem
                y_px = lerp(590.0, 996.0, t_z)
                loop[uv_layer].uv = px_to_uv(x_px, y_px)
            else:
                # Shirt BACK (+Y in Blender): flipped vertically above neck (y_px=540 at neck -> 138 at hem)
                t_x = clamp01((p.x + torso_half_w) / (2.0 * torso_half_w))
                x_px = lerp(358.0, 666.0, t_x)
                t_z = clamp01((z_neck - p.z) / (z_neck - z_hem))
                y_px = lerp(540.0, 140.0, t_z)
                loop[uv_layer].uv = px_to_uv(x_px, y_px)

    bm.to_mesh(jersey_obj.data)
    bm.free()
    jersey_obj.data.update()


def build_shorts_mesh(human_obj: bpy.types.Object) -> bpy.types.Object:
    """Build tailored football shorts over pelvis & upper thighs (never arms/hands) with Sortitoutsi UVs."""
    # Restrict strictly to pelvis/thigh X range (|x| <= 0.245 m) so A-pose hands/arms are excluded!
    def pred(f: bmesh.types.BMFace) -> bool:
        c = f.calc_center_median()
        return 0.635 <= c.z <= 0.965 and abs(c.x) <= 0.245

    def post_clean(bm: bmesh.types.BMesh) -> None:
        # Snap open top waistband & thigh hem boundary edges to clean horizontal planes
        for v in bm.verts:
            if v.is_boundary:
                if v.co.z > 0.92:
                    v.co.z = 0.962
                elif v.co.z < 0.675:
                    v.co.z = 0.635

    def flare(co: mathutils.Vector, nrm: mathutils.Vector) -> float:
        hem_t = clamp01((0.76 - co.z) / 0.125)
        ang = math.atan2(co.y, abs(co.x) - 0.10)
        fold = 0.002 * math.sin(ang * 5.0) * hem_t
        return 0.006 * hem_t + fold

    shorts_obj = extract_anatomical_shell_by_predicate(
        human_obj, "ShortsMesh", pred, offset_m=0.0085, smooth_iters=2, flare_fn=flare, post_bm_fn=post_clean
    )
    add_solidify_rim(shorts_obj, 0.0025)

    # Project UVs onto bottom-left (right leg) and bottom-right (left leg) Sortitoutsi shorts panels
    bm = bmesh.new()
    bm.from_mesh(shorts_obj.data)
    uv_layer = bm.loops.layers.uv.verify()
    z_top = 0.985
    z_bot = 0.620

    for f in bm.faces:
        c = f.calc_center_median()
        is_left = c.x >= 0.0
        leg_cx = 0.105 if is_left else -0.105
        for loop in f.loops:
            p = loop.vert.co
            t_z = clamp01((z_top - p.z) / (z_top - z_bot))
            y_px = lerp(788.0, 1016.0, t_z)
            # Wrap angle around leg center so outer thigh (+X for left, -X for right) hits stripe center
            dx = (p.x - leg_cx) if is_left else -(p.x - leg_cx)
            dy = -p.y  # +1 forward (-Y_bl), -1 back (+Y_bl)
            # Outer seam (dx > 0, dy = 0) -> angle = 0 -> middle of panel
            ang = math.atan2(dy, dx)  # [-pi, pi], 0 at outer side, +pi/2 front, -pi/2 back
            t_u = clamp01(0.5 + (ang / math.pi) * 0.46)
            if is_left:
                x_px = lerp(698.0, 1010.0, t_u)
            else:
                x_px = lerp(14.0, 326.0, t_u)
            loop[uv_layer].uv = px_to_uv(x_px, y_px)

    bm.to_mesh(shorts_obj.data)
    bm.free()
    shorts_obj.data.update()
    return shorts_obj


def build_socks_mesh(human_obj: bpy.types.Object) -> bpy.types.Object:
    """Build knee-high football socks terminated cleanly above boots with centered shin UVs."""
    def pred(f: bmesh.types.BMFace) -> bool:
        c = f.calc_center_median()
        return 0.084 <= c.z <= 0.440 and 0.04 <= abs(c.x) <= 0.28

    def post_clean(bm: bmesh.types.BMesh) -> None:
        # Flatten top cuff & bottom ankle boundary vertices cleanly (ends inside boot cuff)
        for v in bm.verts:
            if v.is_boundary:
                if v.co.z > 0.395:
                    v.co.z = 0.436
                elif v.co.z < 0.098:
                    v.co.z = 0.086

    def cuff(co: mathutils.Vector, nrm: mathutils.Vector) -> float:
        if co.z > 0.400:
            return 0.003
        return 0.0

    socks_obj = extract_anatomical_shell_by_predicate(
        human_obj, "SocksMesh", pred, offset_m=0.0045, smooth_iters=1, flare_fn=cuff, post_bm_fn=post_clean
    )
    add_solidify_rim(socks_obj, 0.002)

    bm = bmesh.new()
    bm.from_mesh(socks_obj.data)
    uv_layer = bm.loops.layers.uv.verify()
    z_top = 0.445
    z_bot = 0.055

    # Measure true MPFB calf centers dynamically so front shin logo sits centered (not offset medial)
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
            if is_left:
                x_px = lerp(794.0, 1016.0, t_u)
            else:
                x_px = lerp(8.0, 230.0, t_u)
            loop[uv_layer].uv = px_to_uv(x_px, y_px)

    bm.to_mesh(socks_obj.data)
    bm.free()
    socks_obj.data.update()
    return socks_obj


def build_boots_mesh(human_obj: bpy.types.Object) -> bpy.types.Object:
    """Build sleek sculpted football boots with clearance outside socks + molded studs."""
    def pred(f: bmesh.types.BMFace) -> bool:
        c = f.calc_center_median()
        return c.z <= 0.105 and abs(c.x) >= 0.04

    raw_boots = extract_anatomical_shell_by_predicate(human_obj, "BootsRawTemp", pred, offset_m=0.0085, smooth_iters=2)

    bm = bmesh.new()
    uv_layer = bm.loops.layers.uv.new("UVMap")

    # Build a smooth convex hull + subdivided boot upper per foot, then expand XY to clear sock cuff
    raw_bm = bmesh.new()
    raw_bm.from_mesh(raw_boots.data)
    for side_sign in (-1.0, 1.0):
        side_pts = [v.co.copy() for v in raw_bm.verts if (v.co.x * side_sign) > 0.03]
        if len(side_pts) < 8:
            continue
        sub_bm = bmesh.new()
        for p in side_pts:
            pz = max(0.014, min(0.102, p.z))
            sub_bm.verts.new((p.x, p.y, pz))
        res = bmesh.ops.convex_hull(sub_bm, input=list(sub_bm.verts))
        hull_geom = set(res["geom"])
        non_hull = [v for v in sub_bm.verts if v not in hull_geom]
        if non_hull:
            bmesh.ops.delete(sub_bm, geom=non_hull, context="VERTS")
        bmesh.ops.subdivide_edges(sub_bm, edges=list(sub_bm.edges), cuts=2, use_grid_fill=True)
        bmesh.ops.smooth_vert(sub_bm, verts=list(sub_bm.verts), factor=0.25, use_axis_x=True, use_axis_y=True, use_axis_z=True)

        min_y = min(v.co.y for v in sub_bm.verts)
        max_y = max(v.co.y for v in sub_bm.verts)
        cx = sum(v.co.x for v in sub_bm.verts) / len(sub_bm.verts)
        cy = sum(v.co.y for v in sub_bm.verts) / len(sub_bm.verts)
        # Re-expand slightly outward in XY after smoothing so boot never shrinks inside sock
        for v in sub_bm.verts:
            rx, ry = v.co.x - cx, v.co.y - cy
            rlen = math.hypot(rx, ry)
            if rlen > 1e-4:
                v.co.x += (rx / rlen) * 0.0045
                v.co.y += (ry / rlen) * 0.0045
            if v.co.z < 0.016:
                v.co.z = 0.014
            elif v.co.z > 0.075:
                v.co.z = max(v.co.z, 0.098) if v.co.z > 0.092 else v.co.z + 0.003

        # Add 8 conical studs (4 forefoot, 4 heel) spanning z=0.000..0.015
        stud_offsets = [
            (-0.024, lerp(min_y, max_y, 0.15)),
            (0.024, lerp(min_y, max_y, 0.15)),
            (-0.028, lerp(min_y, max_y, 0.34)),
            (0.028, lerp(min_y, max_y, 0.34)),
            (-0.022, lerp(min_y, max_y, 0.78)),
            (0.022, lerp(min_y, max_y, 0.78)),
            (-0.020, lerp(min_y, max_y, 0.92)),
            (0.020, lerp(min_y, max_y, 0.92)),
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

        # Merge sub_bm into master boots bmesh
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


def build_jersey_mesh(human_obj: bpy.types.Object, mbones: dict[str, dict]) -> bpy.types.Object:
    """Extract smooth athletic short-sleeve jersey with collar band from posed body."""
    sh_l = ue_cm_to_bl_m(mbones["upperarm_l"]["cs_pos_cm"])
    sh_r = ue_cm_to_bl_m(mbones["upperarm_r"]["cs_pos_cm"])
    el_l = ue_cm_to_bl_m(mbones["lowerarm_l"]["cs_pos_cm"])
    el_r = ue_cm_to_bl_m(mbones["lowerarm_r"]["cs_pos_cm"])
    arm_dir_l = (el_l - sh_l).normalized()
    arm_dir_r = (el_r - sh_r).normalized()

    def pred(f: bmesh.types.BMFace) -> bool:
        c = f.calc_center_median()
        if c.z < 0.892 or c.z > 1.406:
            return False
        # Exclude lower arms/forearms hanging alongside torso in A-pose
        if abs(c.x) > 0.34:
            return False
        # Cut crew-neck collar opening cleanly below neck cut (z=1.416) & chin
        neck_dx = c.x
        neck_dy = c.y + 0.022
        if c.z > 1.374 and (neck_dx * neck_dx / (0.072 ** 2) + neck_dy * neck_dy / (0.082 ** 2)) < 1.0:
            return False
        if c.z > 1.386 and c.y < -0.052:
            return False
        # Cut sleeves partway down upper arm (short sleeve)
        if c.x > 0.175 and (c - sh_l).dot(arm_dir_l) > 0.155:
            return False
        if c.x < -0.175 and (c - sh_r).dot(arm_dir_r) > 0.155:
            return False
        return True

    def post_clean(bm: bmesh.types.BMesh) -> None:
        # Smoothly level bottom hem boundary so jersey sits cleanly above shorts
        for v in bm.verts:
            if v.is_boundary and v.co.z < 0.925 and abs(v.co.x) < 0.25:
                v.co.z = 0.892

    def drape(co: mathutils.Vector, nrm: mathutils.Vector) -> float:
        # Stay cleanly outside shorts waistband (shorts = 0.0085+0.0025 rim; jersey >= 0.013..0.022)
        hem_t = clamp01((1.03 - co.z) / 0.14)
        ang = math.atan2(co.y, co.x)
        fold = 0.0018 * math.sin(ang * 6.0) * hem_t
        cuff_flare = 0.004 if abs(co.x) > 0.23 else 0.0
        return 0.010 * hem_t + fold + cuff_flare

    jersey_obj = extract_anatomical_shell_by_predicate(
        human_obj, "JerseyMesh", pred, offset_m=0.012, smooth_iters=2, flare_fn=drape, post_bm_fn=post_clean
    )
    add_solidify_rim(jersey_obj, 0.0025)
    project_jersey_uvs(jersey_obj, mbones)
    return jersey_obj


def split_headless_body_and_fallback_head(human_obj: bpy.types.Object) -> tuple[bpy.types.Object, int]:
    """Create SM_FM27_FallbackHead from upper neck+head and slice/cap headless body cleanly at z=1.416."""
    head_obj = human_obj.copy()
    head_obj.data = human_obj.data.copy()
    head_obj.name = "SM_FM27_FallbackHead"
    bpy.context.collection.objects.link(head_obj)

    # Trim fallback head to z >= 1.414 m and rebase origin at neck base z = 1.414 m
    bm_h = bmesh.new()
    bm_h.from_mesh(head_obj.data)
    bm_h.verts.ensure_lookup_table()
    drop_h = [v for v in bm_h.verts if v.co.z < 1.414]
    if drop_h:
        bmesh.ops.delete(bm_h, geom=drop_h, context="VERTS")
    for v in bm_h.verts:
        v.co.z -= 1.414
    bm_h.normal_update()
    for f in bm_h.faces:
        f.smooth = True
    bm_h.to_mesh(head_obj.data)
    bm_h.free()
    head_obj.data.update()

    # Slice headless body cleanly below chin/jaw at z = 1.416 m using bisect_plane
    bm_b = bmesh.new()
    bm_b.from_mesh(human_obj.data)
    bmesh.ops.bisect_plane(
        bm_b,
        geom=list(bm_b.verts) + list(bm_b.edges) + list(bm_b.faces),
        plane_co=(0.0, 0.0, 1.416),
        plane_no=(0.0, 0.0, 1.0),
        clear_outer=True,
        clear_inner=False,
    )

    # Remove occluded inner torso/calf faces (stop at 1.360 so collar + lower neck stay solid)
    bm_b.faces.ensure_lookup_table()
    del_faces = []
    for f in bm_b.faces:
        c = f.calc_center_median()
        if 0.680 <= c.z <= 1.360 and abs(c.x) < 0.165:
            del_faces.append(f)
        elif c.z < 0.390 and abs(c.x) >= 0.04:
            del_faces.append(f)
    if del_faces:
        bmesh.ops.delete(bm_b, geom=del_faces, context="FACES")
    loose = [v for v in bm_b.verts if not v.link_faces]
    if loose:
        bmesh.ops.delete(bm_b, geom=loose, context="VERTS")

    # Drop any tiny disconnected high fragments (mouth/jaw remnants) via BFS
    visited = set()
    small_islands = []
    for v in bm_b.verts:
        if v in visited:
            continue
        comp = []
        stack = [v]
        visited.add(v)
        while stack:
            cur = stack.pop()
            comp.append(cur)
            for e in cur.link_edges:
                nxt = e.other_vert(cur)
                if nxt not in visited:
                    visited.add(nxt)
                    stack.append(nxt)
        if len(comp) < 40 and max(cv.co.z for cv in comp) > 1.30:
            small_islands.extend(comp)
    if small_islands:
        bmesh.ops.delete(bm_b, geom=small_islands, context="VERTS")

    # Cap closed top neck boundary loop at z = 1.416 with explicit +Z outward normals (no recalc_face_normals!)
    bm_b.edges.ensure_lookup_table()
    neck_ring = [v for v in bm_b.verts if v.is_boundary and v.co.z > 1.405]
    neck_ring_set = set(neck_ring)
    downward_cap_tris = 0
    if len(neck_ring) >= 3:
        neck_center = sum((v.co for v in neck_ring), mathutils.Vector((0.0, 0.0, 0.0))) / len(neck_ring)
        v_cap = bm_b.verts.new((neck_center.x, neck_center.y, 1.416))
        for e in list(bm_b.edges):
            if e.is_boundary and e.verts[0] in neck_ring_set and e.verts[1] in neck_ring_set:
                cf = bm_b.faces.new((e.verts[0], e.verts[1], v_cap))
                cf.normal_update()
                if cf.normal.z < 0.0:
                    cf.normal_flip()
                    cf.normal_update()
                if cf.normal.z < 0.0:
                    downward_cap_tris += 1

    bm_b.normal_update()
    for f in bm_b.faces:
        f.smooth = True
    bm_b.to_mesh(human_obj.data)
    bm_b.free()
    human_obj.data.update()

    # Bind the newly created neck cap center vertex cleanly to neck_02
    neck_vg = human_obj.vertex_groups.get("neck_02") or human_obj.vertex_groups.get("neck_01")
    if neck_vg is not None:
        cap_verts = [v.index for v in human_obj.data.vertices if sum(g.weight for g in v.groups) < 0.01]
        if cap_verts:
            neck_vg.add(cap_verts, 1.0, "REPLACE")

    return head_obj, downward_cap_tris


def transfer_weights_and_bind(src_body: bpy.types.Object, dst_obj: bpy.types.Object) -> None:
    """Transfer bone vertex weights from src_body onto dst_obj via DATA_TRANSFER."""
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


def assign_single_material(obj: bpy.types.Object, mat: bpy.types.Material) -> None:
    obj.data.materials.clear()
    obj.data.materials.append(mat)
    for f in obj.data.polygons:
        f.material_index = 0


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    manny_meta = json.loads(MANNY_REF_PATH.read_text(encoding="utf-8"))
    bones_meta = manny_meta["bones"]
    mbones = {b["name"]: b for b in bones_meta}

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.context.scene.unit_settings.system = "METRIC"
    bpy.context.scene.unit_settings.scale_length = 1.0

    # 1. Generate athletic male human via MPFB2 (CC0) with male macros applied directly
    macros = TargetService.get_default_macro_info_dict()
    macros["gender"] = 1.0
    macros["age"] = 0.25
    macros["muscle"] = 0.78
    macros["weight"] = 0.54
    macros["proportions"] = 0.50
    macros["cupsize"] = 0.0
    macros["height"] = 0.68
    human_obj = HumanService.create_human(
        mask_helpers=True,
        detailed_helpers=False,
        extra_vertex_groups=True,
        feet_on_ground=True,
        scale=0.1,
        macro_detail_dict=macros,
    )
    bpy.context.view_layer.update()
    # Bake macro shape keys into base mesh so rig & modifiers can be applied cleanly
    bpy.context.view_layer.objects.active = human_obj
    if human_obj.data.shape_keys is not None:
        bpy.ops.object.shape_key_remove(all=True, apply_mix=True)

    mpfb_rig = HumanService.add_builtin_rig(human_obj, "game_engine", import_weights=True)
    pose_mpfb_to_manny(human_obj, mpfb_rig, mbones)
    bpy.data.objects.remove(mpfb_rig, do_unlink=True)
    human_obj.modifiers.clear()
    clean_mpfb_helper_geometry(human_obj)
    remap_mpfb_weights_to_manny(human_obj, {b["name"] for b in bones_meta})

    # Keep an untrimmed copy of the full posed body as weight-transfer source
    weight_ref_obj = human_obj.copy()
    weight_ref_obj.data = human_obj.data.copy()
    weight_ref_obj.name = "WeightRefBody"
    bpy.context.collection.objects.link(weight_ref_obj)

    # 2. Build anatomically fitted kit garments + boots before trimming occluded skin
    jersey_obj = build_jersey_mesh(human_obj, mbones)
    shorts_obj = build_shorts_mesh(human_obj)
    socks_obj = build_socks_mesh(human_obj)
    boots_obj = build_boots_mesh(human_obj)

    # 3. Split fallback head + headless body
    fallback_head_obj, neck_cap_downward_tris = split_headless_body_and_fallback_head(human_obj)

    # 4. Transfer SK_Mannequin weights from full untrimmed weight_ref_obj to garments + boots
    for part in (jersey_obj, shorts_obj, socks_obj, boots_obj):
        transfer_weights_and_bind(weight_ref_obj, part)
    bpy.data.objects.remove(weight_ref_obj, do_unlink=True)

    # 5. Assign 3 clean material slots (0=Skin, 1=KitCloth, 2=Boots)
    mat_skin = ensure_material("Skin", (0.76, 0.56, 0.45, 1.0))
    mat_kit = ensure_material("KitCloth", (0.75, 0.10, 0.12, 1.0))
    mat_boots = ensure_material("Boots", (0.08, 0.08, 0.10, 1.0))

    assign_single_material(human_obj, mat_skin)
    assign_single_material(jersey_obj, mat_kit)
    assign_single_material(shorts_obj, mat_kit)
    assign_single_material(socks_obj, mat_kit)
    assign_single_material(boots_obj, mat_boots)
    assign_single_material(fallback_head_obj, mat_skin)

    # 6. Join body + jersey + shorts + socks + boots into one SkeletalMesh object
    bpy.ops.object.select_all(action="DESELECT")
    for obj in (human_obj, jersey_obj, shorts_obj, socks_obj, boots_obj):
        obj.select_set(True)
    bpy.context.view_layer.objects.active = human_obj
    bpy.ops.object.join()
    player_mesh_obj = bpy.context.view_layer.objects.active
    player_mesh_obj.name = "SKM_FM27_Player_Headless"

    # Remap 100% of any head weights on headless body/collar onto neck_02 so head rotations never pull the neck
    head_vg = player_mesh_obj.vertex_groups.get("head")
    neck_dst_vg = player_mesh_obj.vertex_groups.get("neck_02") or player_mesh_obj.vertex_groups.get("neck_01")
    if head_vg is not None and neck_dst_vg is not None:
        for v in player_mesh_obj.data.vertices:
            hw = next((g.weight for g in v.groups if g.group == head_vg.index), 0.0)
            if hw > 1e-6:
                neck_dst_vg.add([v.index], hw, "ADD")
        player_mesh_obj.vertex_groups.remove(head_vg)
        bpy.context.view_layer.objects.active = player_mesh_obj
        bpy.ops.object.mode_set(mode="WEIGHT_PAINT")
        bpy.ops.object.vertex_group_normalize_all(group_select_mode="ALL", lock_active=False)
        bpy.ops.object.mode_set(mode="OBJECT")

    # 7. Convert scene & meshes to UE5 centimeters (scale_length = 0.01) so bone translations import 1:1 in cm
    bpy.context.scene.unit_settings.system = "METRIC"
    bpy.context.scene.unit_settings.scale_length = 0.01
    for obj in (player_mesh_obj, fallback_head_obj):
        bpy.ops.object.select_all(action="DESELECT")
        obj.parent = None
        obj.scale = (100.0, 100.0, 100.0)
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj
        bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)

    # 8. Construct exact UE5 SK_Mannequin armature in cm and parent player mesh
    arm_obj = build_exact_manny_armature(bones_meta)
    mod = player_mesh_obj.modifiers.new("Armature", "ARMATURE")
    mod.object = arm_obj
    player_mesh_obj.parent = arm_obj

    # 9. Export headless player skeletal FBX (1 unit = 1 cm matching UE5)
    bpy.ops.object.select_all(action="DESELECT")
    arm_obj.select_set(True)
    player_mesh_obj.select_set(True)
    bpy.context.view_layer.objects.active = arm_obj
    bpy.ops.export_scene.fbx(
        filepath=str(OUT_PLAYER_FBX),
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

    # 10. Export static fallback head FBX for Stage B2
    bpy.ops.object.select_all(action="DESELECT")
    fallback_head_obj.select_set(True)
    bpy.context.view_layer.objects.active = fallback_head_obj
    bpy.ops.export_scene.fbx(
        filepath=str(OUT_HEAD_FBX),
        use_selection=True,
        object_types={"MESH"},
        axis_forward="-Y",
        axis_up="Z",
        global_scale=1.0,
        apply_scale_options="FBX_SCALE_ALL",
        mesh_smooth_type="FACE",
    )

    # Verify every vertex has valid skinning weights and zero head weights remain on headless body
    weight_sums = [sum(g.weight for g in v.groups) for v in player_mesh_obj.data.vertices]
    min_w = min(weight_sums) if weight_sums else 0.0
    max_w = max(weight_sums) if weight_sums else 0.0
    unweighted = sum(1 for s in weight_sums if s < 0.01)
    head_vg_check = player_mesh_obj.vertex_groups.get("head")
    head_weighted_verts = (
        sum(1 for v in player_mesh_obj.data.vertices if any(g.group == head_vg_check.index and g.weight > 1e-5 for g in v.groups))
        if head_vg_check is not None
        else 0
    )

    report = {
        "player_fbx": str(OUT_PLAYER_FBX),
        "fallback_head_fbx": str(OUT_HEAD_FBX),
        "player_verts": len(player_mesh_obj.data.vertices),
        "player_polys": len(player_mesh_obj.data.polygons),
        "player_materials": [m.name for m in player_mesh_obj.data.materials],
        "player_z_bounds_cm": [
            min(v.co.z for v in player_mesh_obj.data.vertices),
            max(v.co.z for v in player_mesh_obj.data.vertices),
        ],
        "weight_sum_min": min_w,
        "weight_sum_max": max_w,
        "unweighted_verts": unweighted,
        "head_weighted_verts": head_weighted_verts,
        "neck_cap_downward_tris": neck_cap_downward_tris,
        "fallback_head_verts": len(fallback_head_obj.data.vertices),
    }
    OUT_REPORT_JSON.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("PLAYER_MESH_REPORT:", json.dumps(report))
    if unweighted != 0 or head_weighted_verts != 0 or neck_cap_downward_tris != 0:
        raise RuntimeError(f"Mesh integrity check failed: {report}")


if __name__ == "__main__":
    main()
