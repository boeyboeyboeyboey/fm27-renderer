"""Generate UE 5.8 MetaHuman male & female headless footballer meshes with sculpted Option A kit/boots + 3 fallback hair caps.

Run via Blender 5.3:
  "C:/Program Files/Blender Foundation/Blender 5.3/blender.exe" --background --python src/ue5_gate3/prepare_stage_b3_player_meshes.py
"""

from __future__ import annotations

import json
import math
from pathlib import Path
import shutil

import bmesh
import bpy
import mathutils

REPO_ROOT = Path(r"E:\Projects\fm27-renderer")
MANNY_REF_PATH = REPO_ROOT / "recordings" / "ue5" / "manny_ref_full.json"
ASSETS_DIR = REPO_ROOT / "downloads" / "stage_b_assets"
IN_MALE_FBX = ASSETS_DIR / "mh_body_male_raw.fbx"
IN_FEMALE_FBX = ASSETS_DIR / "mh_body_female_raw.fbx"
IN_FALLBACK_HEAD_FBX = ASSETS_DIR / "SM_FM27_FallbackHead.fbx"

OUT_MALE_FBX = ASSETS_DIR / "SKM_FM27_Player_Male.fbx"
OUT_FEMALE_FBX = ASSETS_DIR / "SKM_FM27_Player_Female.fbx"
OUT_HAIR_SHORT_FBX = ASSETS_DIR / "SM_FM27_Hair_Short.fbx"
OUT_HAIR_MEDIUM_FBX = ASSETS_DIR / "SM_FM27_Hair_Medium.fbx"
OUT_HAIR_LONG_FBX = ASSETS_DIR / "SM_FM27_Hair_Long.fbx"
OUT_REPORT_JSON = ASSETS_DIR / "stage_b3_mesh_report.json"

ATLAS_SIZE = 1024.0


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
    for jname in ("upperarm_l", "upperarm_r", "lowerarm_l", "lowerarm_r", "pelvis", "calf_l", "calf_r"):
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


def trace_upper_collar_loop(bm: bmesh.types.BMesh) -> list[bmesh.types.BMVert]:
    """Trace the single closed top boundary loop around the MetaHuman shoulders/clavicles."""
    be_all = [e for e in bm.edges if e.is_boundary]
    adj_all: dict[bmesh.types.BMVert, list[bmesh.types.BMVert]] = {}
    for e in be_all:
        adj_all.setdefault(e.verts[0], []).append(e.verts[1])
        adj_all.setdefault(e.verts[1], []).append(e.verts[0])
    if not adj_all:
        return []

    start_v = max(adj_all.keys(), key=lambda v: v.co.z)
    ordered = [start_v]
    prev_v = None
    cur_v = start_v
    while True:
        nbrs = adj_all.get(cur_v, [])
        nxt = next((w for w in nbrs if w != prev_v), None)
        if nxt is None or nxt == start_v:
            break
        ordered.append(nxt)
        prev_v, cur_v = cur_v, nxt
        if len(ordered) > len(adj_all) + 2:
            break
    return ordered


def loft_jersey_shoulders_to_crew_collar(bm: bmesh.types.BMesh) -> None:
    """Loft the already-offset MetaHuman shoulder/clavicle rim smoothly into an anatomical crew-neck collar."""
    def shoulder_cap_max_z(x: float, y: float) -> float:
        t_x = clamp01((abs(x) - 0.062) / 0.155)
        sx = t_x * t_x * (3.0 - 2.0 * t_x)
        t_front = clamp01((-y + 0.09) / 0.20)
        z_inner = lerp(1.490, 1.456, t_front)
        z_outer = lerp(1.448, 1.434, t_front)
        return lerp(z_inner, z_outer, sx)

    # Softly envelope the entire upper torso/shoulder rim before tracing & lofting so outer deltoids drop monotonically
    for v in bm.verts:
        if v.co.z > 1.36:
            z_max = shoulder_cap_max_z(v.co.x, v.co.y)
            thresh = z_max - 0.012
            if v.co.z > thresh:
                v.co.z = z_max - 0.012 * math.exp(-(v.co.z - thresh) / 0.012)

    loop_verts = trace_upper_collar_loop(bm)
    if len(loop_verts) < 12:
        return

    collar_cx, collar_cy = 0.0, -0.005
    collar_rx, collar_ry = 0.062, 0.068

    n_rings = 4
    prev_ring = loop_verts
    n_pts = len(loop_verts)
    loft_interior_rings: list[bmesh.types.BMVert] = []

    for ring_i in range(1, n_rings + 1):
        u = ring_i / float(n_rings)
        su = u * u * (3.0 - 2.0 * u)
        new_ring: list[bmesh.types.BMVert] = []
        for sv0 in loop_verts:
            dx = sv0.co.x - collar_cx
            dy = sv0.co.y - collar_cy
            ang = math.atan2(dy, dx)
            tx = collar_cx + collar_rx * math.cos(ang)
            ty = collar_cy + collar_ry * math.sin(ang)
            front_t = clamp01((-math.sin(ang) + 1.0) * 0.5)
            tz = 1.490 - 0.032 * (front_t ** 1.4)
            nx = lerp(sv0.co.x, tx, su)
            ny = lerp(sv0.co.y, ty, su)
            nz = lerp(sv0.co.z, tz, su)
            new_ring.append(bm.verts.new((nx, ny, nz)))

        for j in range(n_pts):
            jn = (j + 1) % n_pts
            f = bm.faces.new((prev_ring[j], prev_ring[jn], new_ring[jn], new_ring[j]))
            f.smooth = True
        if ring_i < n_rings:
            loft_interior_rings.extend(new_ring)
        prev_ring = new_ring

    bm.normal_update()
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)

    inner_rim = set(prev_ring)
    smooth_verts = list({
        v for v in (list(loop_verts) + loft_interior_rings + [w for w in bm.verts if w.co.z > 1.41])
        if v not in inner_rim
    })
    if smooth_verts:
        for _ in range(2):
            bmesh.ops.smooth_vert(bm, verts=smooth_verts, factor=0.35, use_axis_x=False, use_axis_y=True, use_axis_z=True)

    bm.normal_update()
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)


def extract_anatomical_shell_by_predicate(
    src_obj: bpy.types.Object,
    name: str,
    face_pred,
    offset_m: float,
    smooth_iters: int = 2,
    flare_fn=None,
    post_bm_fn=None,
    after_offset_fn=None,
) -> bpy.types.Object:
    copy_obj = src_obj.copy()
    copy_obj.data = src_obj.data.copy()
    copy_obj.name = name
    bpy.context.collection.objects.link(copy_obj)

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

    bvh_src.free()
    if after_offset_fn is not None:
        after_offset_fn(bm)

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


def project_jersey_uvs(jersey_obj: bpy.types.Object, joints: dict[str, mathutils.Vector]) -> None:
    bm = bmesh.new()
    bm.from_mesh(jersey_obj.data)
    uv_layer = bm.loops.layers.uv.verify()

    sh_l = joints["upperarm_l"]
    sh_r = joints["upperarm_r"]
    el_l = joints["lowerarm_l"]
    el_r = joints["lowerarm_r"]
    arm_dir_l = (el_l - sh_l).normalized()
    arm_dir_r = (el_r - sh_r).normalized()
    sleeve_x_thresh = max(0.145, min(abs(sh_l.x), abs(sh_r.x)) + 0.006)

    z_hem = 0.888
    z_neck = 1.498
    torso_half_w = max(0.185, sleeve_x_thresh + 0.015)

    def unwrap_sleeve_loop_v(v_perp_loop: mathutils.Vector, v_perp_center: mathutils.Vector) -> float:
        ang_c = math.atan2(-v_perp_center.y, v_perp_center.z)
        ang_l = math.atan2(-v_perp_loop.y, v_perp_loop.z)
        da = (ang_l - ang_c + math.pi) % (2.0 * math.pi) - math.pi
        ang_cont = max(-math.pi, min(math.pi, ang_c + da))
        t_wrap = clamp01(0.5 + ang_cont / math.pi)
        return lerp(420.0, 710.0, t_wrap)

    for f in bm.faces:
        c = f.calc_center_median()
        collar_r = math.hypot(c.x / 0.082, (c.y + 0.005) / 0.088)
        is_collar = c.z > 1.452 and collar_r < 0.96
        proj_l = (c - sh_l).dot(arm_dir_l)
        proj_r = (c - sh_r).dot(arm_dir_r)
        is_left_sleeve = c.x > sleeve_x_thresh and proj_l > 0.022 and c.z < (sh_l.z + 0.020)
        is_right_sleeve = c.x < -sleeve_x_thresh and proj_r > 0.022 and c.z < (sh_r.z + 0.020)
        c_perp_l = (c - sh_l) - arm_dir_l * proj_l
        c_perp_r = (c - sh_r) - arm_dir_r * proj_r

        for loop in f.loops:
            p = loop.vert.co
            if is_collar:
                # Map narrow crew-neck band radially across the Sortitoutsi printed collar trim (r=43..53 px around 512,595)
                r_cur = math.hypot(p.x / 0.062, (p.y + 0.005) / 0.068)
                t_r = clamp01((r_cur - 1.0) / 0.30)
                r_px = lerp(43.0, 53.0, t_r)
                ang = math.atan2(-(p.y + 0.005), p.x)
                loop[uv_layer].uv = px_to_uv(512.0 + r_px * math.cos(ang), 595.0 + r_px * math.sin(ang))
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

    bm.to_mesh(jersey_obj.data)
    bm.free()
    jersey_obj.data.update()


def build_jersey_mesh(human_obj: bpy.types.Object, joints: dict[str, mathutils.Vector]) -> bpy.types.Object:
    sh_l = joints["upperarm_l"]
    sh_r = joints["upperarm_r"]
    el_l = joints["lowerarm_l"]
    el_r = joints["lowerarm_r"]
    arm_dir_l = (el_l - sh_l).normalized()
    arm_dir_r = (el_r - sh_r).normalized()
    sleeve_x_thresh = max(0.145, min(abs(sh_l.x), abs(sh_r.x)) + 0.006)

    def pred(f: bmesh.types.BMFace) -> bool:
        c = f.calc_center_median()
        if c.z < 0.855 or c.z > 1.560:
            return False
        if abs(c.x) > 0.36:
            return False
        if c.x > sleeve_x_thresh and (c - sh_l).dot(arm_dir_l) > 0.210:
            return False
        if c.x < -sleeve_x_thresh and (c - sh_r).dot(arm_dir_r) > 0.210:
            return False
        return True

    def post_clean(bm: bmesh.types.BMesh) -> None:
        # 1. Razor-straight bisect cuts for waist hem and both sleeve cuffs BEFORE tracing the collar loop
        bisect_clean_plane(bm, (0.0, 0.0, 0.888), (0.0, 0.0, 1.0), clear_outer=False, clear_inner=True)

        bm.faces.ensure_lookup_table()
        left_faces = [f for f in bm.faces if f.calc_center_median().x > sleeve_x_thresh]
        left_verts = list({v for f in left_faces for v in f.verts})
        left_edges = list({e for f in left_faces for e in f.edges})
        bisect_clean_plane(
            bm,
            sh_l + arm_dir_l * 0.165,
            arm_dir_l,
            clear_outer=True,
            clear_inner=False,
            geom=left_verts + left_edges + left_faces,
        )

        bm.faces.ensure_lookup_table()
        right_faces = [f for f in bm.faces if f.calc_center_median().x < -sleeve_x_thresh]
        right_verts = list({v for f in right_faces for v in f.verts})
        right_edges = list({e for f in right_faces for e in f.edges})
        bisect_clean_plane(
            bm,
            sh_r + arm_dir_r * 0.165,
            arm_dir_r,
            clear_outer=True,
            clear_inner=False,
            geom=right_verts + right_edges + right_faces,
        )

    def drape(co: mathutils.Vector, nrm: mathutils.Vector) -> float:
        hem_t = clamp01((1.03 - co.z) / 0.14)
        ang = math.atan2(co.y, co.x)
        fold = 0.0018 * math.sin(ang * 6.0 + co.z * 14.0) * hem_t
        chest_t = clamp01(1.0 - abs(co.z - 1.18) / 0.16)
        waist_crease = 0.0018 * math.sin(co.z * 38.0 + ang * 2.0) * (1.0 - chest_t * 0.5)
        cuff_flare = 0.0040 if abs(co.x) > (sleeve_x_thresh + 0.045) else 0.0
        return 0.004 * hem_t + fold + waist_crease + cuff_flare

    jersey_obj = extract_anatomical_shell_by_predicate(
        human_obj,
        "JerseyMesh",
        pred,
        offset_m=0.011,
        smooth_iters=1,
        flare_fn=drape,
        post_bm_fn=post_clean,
        after_offset_fn=loft_jersey_shoulders_to_crew_collar,
    )
    add_solidify_rim(jersey_obj, 0.0030)
    project_jersey_uvs(jersey_obj, joints)
    return jersey_obj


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

    bm = bmesh.new()
    bm.from_mesh(shorts_obj.data)
    uv_layer = bm.loops.layers.uv.verify()
    z_top = 0.985
    z_bot = 0.618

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

    bm.to_mesh(shorts_obj.data)
    bm.free()
    shorts_obj.data.update()
    return shorts_obj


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


def slice_and_cap_headless_body(human_obj: bpy.types.Object, joints: dict[str, mathutils.Vector]) -> int:
    """Trim occluded inner skin under garments and add a clean inner neck throat cylinder inside the collar."""
    bm_b = bmesh.new()
    bm_b.from_mesh(human_obj.data)
    sleeve_x_thresh = max(0.145, min(abs(joints["upperarm_l"].x), abs(joints["upperarm_r"].x)) + 0.006)
    arm_dir_l = (joints["lowerarm_l"] - joints["upperarm_l"]).normalized()
    arm_dir_r = (joints["lowerarm_r"] - joints["upperarm_r"]).normalized()

    bm_b.faces.ensure_lookup_table()
    del_faces = []
    for f in bm_b.faces:
        c = f.calc_center_median()
        # Keep only forearms below sleeve cuffs (c.z > 0.65 prevents matching feet/toes!) and thighs between shorts and socks
        is_left_forearm = c.z > 0.65 and c.x > sleeve_x_thresh and (c - joints["upperarm_l"]).dot(arm_dir_l) > 0.148
        is_right_forearm = c.z > 0.65 and c.x < -sleeve_x_thresh and (c - joints["upperarm_r"]).dot(arm_dir_r) > 0.148
        if is_left_forearm or is_right_forearm:
            continue
        if 0.675 <= c.z <= 1.560 and abs(c.x) < 0.320:
            del_faces.append(f)
        elif c.z > 1.340 and abs(c.x) <= sleeve_x_thresh + 0.05:
            del_faces.append(f)
        elif c.z < 0.405:
            del_faces.append(f)
    if del_faces:
        bmesh.ops.delete(bm_b, geom=del_faces, context="FACES")
    loose = [v for v in bm_b.verts if not v.link_faces]
    if loose:
        bmesh.ops.delete(bm_b, geom=loose, context="VERTS")

    # Add a slim tapered neck throat stub inside the crew-neck collar (z=1.445..1.498) weighted to neck_01
    n_seg = 24
    neck_cx, neck_cy = 0.0, -0.005
    rings_spec = ((1.445, 0.046, 0.048), (1.472, 0.045, 0.047), (1.498, 0.044, 0.046))
    neck_rings: list[list[bmesh.types.BMVert]] = []
    for rz, rx, ry in rings_spec:
        ring = []
        for s in range(n_seg):
            ang = (2.0 * math.pi * s) / n_seg
            ring.append(bm_b.verts.new((neck_cx + rx * math.cos(ang), neck_cy + ry * math.sin(ang), rz)))
        neck_rings.append(ring)

    for ri in range(len(neck_rings) - 1):
        r0, r1 = neck_rings[ri], neck_rings[ri + 1]
        for s in range(n_seg):
            sn = (s + 1) % n_seg
            f = bm_b.faces.new((r0[s], r0[sn], r1[sn], r1[s]))
            f.smooth = True

    top_ring = neck_rings[-1]
    v_cap = bm_b.verts.new((neck_cx, neck_cy, 1.498))
    downward_cap_tris = 0
    for s in range(n_seg):
        sn = (s + 1) % n_seg
        cf = bm_b.faces.new((top_ring[s], top_ring[sn], v_cap))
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

    neck_vg = human_obj.vertex_groups.get("neck_01") or human_obj.vertex_groups.get("neck_02")
    if neck_vg is not None:
        cap_verts = [v.index for v in human_obj.data.vertices if sum(g.weight for g in v.groups) < 0.01]
        if cap_verts:
            neck_vg.add(cap_verts, 1.0, "REPLACE")

    return downward_cap_tris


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

    # Decimate MetaHuman body ~0.48 before garment shell extraction so 22 players stay fast on 8 GB RTX 2070 Super
    dec_pre = human_obj.modifiers.new("PreDecimate", "DECIMATE")
    dec_pre.ratio = 0.48
    bpy.context.view_layer.objects.active = human_obj
    bpy.ops.object.modifier_apply(modifier=dec_pre.name)

    jersey_obj = build_jersey_mesh(human_obj, joints)
    shorts_obj = build_shorts_mesh(human_obj)
    socks_obj = build_socks_mesh(human_obj)
    boots_obj = build_boots_mesh(human_obj)

    downward_cap_tris = slice_and_cap_headless_body(human_obj, joints)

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

    # Stabilize upper-collar & inner-trapezius weights on jersey_obj so clavicle/upperarm swings never fold the collar
    vg_spine5 = jersey_obj.vertex_groups.get("spine_05")
    vg_neck1 = jersey_obj.vertex_groups.get("neck_01")
    vg_ua_l = jersey_obj.vertex_groups.get("upperarm_l")
    vg_ua_r = jersey_obj.vertex_groups.get("upperarm_r")
    vg_clav_l = jersey_obj.vertex_groups.get("clavicle_l")
    vg_clav_r = jersey_obj.vertex_groups.get("clavicle_r")
    if vg_spine5 is not None and vg_neck1 is not None:
        for v in jersey_obj.data.vertices:
            if v.co.z <= 1.430:
                continue
            ax = abs(v.co.x)
            if ax < 0.115:
                for vg in jersey_obj.vertex_groups:
                    vg.remove([v.index])
                neck_w = clamp01(1.0 - (ax / 0.115)) * 0.25
                vg_spine5.add([v.index], 1.0 - neck_w, "REPLACE")
                vg_neck1.add([v.index], neck_w, "REPLACE")
            elif ax < 0.160:
                clav_vg = vg_clav_l if v.co.x >= 0.0 else vg_clav_r
                ua_vg = vg_ua_l if v.co.x >= 0.0 else vg_ua_r
                if ua_vg is not None and clav_vg is not None:
                    ua_w = next((g.weight for g in v.groups if g.group == ua_vg.index), 0.0)
                    if ua_w > 1e-5:
                        ua_vg.remove([v.index])
                        clav_vg.add([v.index], ua_w, "ADD")
        bpy.context.view_layer.objects.active = jersey_obj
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

    bpy.ops.object.select_all(action="DESELECT")
    for obj in (human_obj, jersey_obj, shorts_obj, socks_obj, boots_obj):
        obj.select_set(True)
    bpy.context.view_layer.objects.active = human_obj
    bpy.ops.object.join()
    player_mesh_obj = bpy.context.view_layer.objects.active
    player_mesh_obj.name = f"SKM_FM27_Player_{tag}"

    # Remap any head weights on headless body/collar onto neck_02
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
    head_vg_check = player_mesh_obj.vertex_groups.get("head")
    head_weighted_verts = (
        sum(1 for v in player_mesh_obj.data.vertices if any(g.group == head_vg_check.index and g.weight > 1e-5 for g in v.groups))
        if head_vg_check is not None
        else 0
    )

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
        "head_weighted_verts": head_weighted_verts,
        "neck_cap_downward_tris": downward_cap_tris,
    }
    if unweighted != 0 or head_weighted_verts != 0 or downward_cap_tris != 0:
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


def main() -> None:
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    manny_meta = json.loads(MANNY_REF_PATH.read_text(encoding="utf-8"))
    bones_meta = manny_meta["bones"]
    mbones = {b["name"]: b for b in bones_meta}

    male_bts = {}
    female_bts = {}
    for bt in range(5):
        in_m = ASSETS_DIR / f"mh_body_male_bt{bt}_raw.fbx"
        out_m = ASSETS_DIR / f"SKM_FM27_Player_Male_BT{bt}.fbx"
        male_bts[str(bt)] = build_player_variant(f"Male_BT{bt}", in_m, out_m, bones_meta, mbones)

        in_f = ASSETS_DIR / f"mh_body_female_bt{bt}_raw.fbx"
        out_f = ASSETS_DIR / f"SKM_FM27_Player_Female_BT{bt}.fbx"
        female_bts[str(bt)] = build_player_variant(f"Female_BT{bt}", in_f, out_f, bones_meta, mbones)

    shutil.copy2(ASSETS_DIR / "SKM_FM27_Player_Male_BT2.fbx", OUT_MALE_FBX)
    shutil.copy2(ASSETS_DIR / "SKM_FM27_Player_Female_BT2.fbx", OUT_FEMALE_FBX)

    report = {
        "male": male_bts["2"],
        "female": female_bts["2"],
        "male_body_types": male_bts,
        "female_body_types": female_bts,
        "hair_caps": build_fallback_hair_caps(),
    }
    OUT_REPORT_JSON.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("STAGE_B3_MESH_REPORT:", json.dumps(report))


if __name__ == "__main__":
    main()
