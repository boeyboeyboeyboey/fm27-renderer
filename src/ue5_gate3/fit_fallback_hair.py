"""Fit CC0 MakeHuman hairstyles (Short, Medium, Long) onto MetaHuman skulls and export UE-ready FBXs.

Evaluates MakeHuman `.mhclo` + `.obj` meshes on MakeHuman's canonical `base.obj`, maps the
cranium onto `SKM_FM27_Player_Male_BT2`, subdivides bridging scalp edges, enforces vertex
and face-center scalp clearance against the MetaHuman `Head` mesh, remaps UVs into the 2x2
`T_FM27_FallbackHair_D.png` atlas, exports FBXs in `HeadAnchor` local space (`z - 148.0 cm`),
computes the 10-variant `(offset_ue_cm, scale)` table, verifies face-center clearance across
variants, and renders multi-angle QA sheets in Eevee.

Run via Blender 5.3:
  "C:/Program Files/Blender Foundation/Blender 5.3/blender.exe" -b --factory-startup \
      --python-exit-code 1 --python src/ue5_gate3/fit_fallback_hair.py -- [--install]
"""

from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import shutil
import sys

import bmesh
import bpy
import mathutils
from mathutils.bvhtree import BVHTree

REPO_ROOT = Path(r"E:\Projects\fm27-renderer")
ASSETS_DIR = REPO_ROOT / "downloads" / "stage_b_assets"
MH_HAIR_ROOT = REPO_ROOT / "downloads" / "third_party" / "makehuman_hair_cc0" / "selected" / "hair"
MPFB_BASE_OBJ = Path(
    os.path.expandvars(
        r"%USERPROFILE%\AppData\Roaming\Blender Foundation\Blender\5.3\extensions\blender_org\mpfb\data\3dobjs\base.obj"
    )
)
OUT_DIR = REPO_ROOT / "recordings" / "ue5" / "qa_stage_b3_phase1" / "round15_hair"
ATLAS_PNG = OUT_DIR / "T_FM27_FallbackHair_D.png"

HEAD_ANCHOR_Z_CM = 148.0
VARIANT_TOP_BAND_CM = 16.5      # Symmetric skull+ears band for X/Y scaling across the 10 MetaHuman variants
BASE_TO_REF_TOP_BAND_CM = 11.5  # Pure cranium above brow/nose for MakeHuman base.obj -> Male_BT2 alignment
MIN_VERT_CLEARANCE_CM = 0.20
TARGET_VERT_CLEARANCE_CM = 0.26
MIN_FACE_CLEARANCE_CM = 0.16
TARGET_FACE_CLEARANCE_CM = 0.24
SUBDIV_EDGE_MAX_CM = 0.90

ALL_VARIANTS = tuple(f"{g}_bt{bt}" for g in ("male", "female") for bt in range(5))

# Quadrant (u_min, u_max, v_min, v_max) with 4 px padding inside 2048x2048 atlas.
PAD = 4.0 / 2048.0
STYLES = (
    (
        "Short",
        MH_HAIR_ROOT / "culturalibre_hair_02" / "mhair02.obj",
        MH_HAIR_ROOT / "culturalibre_hair_02" / "culturalibre_hair_02.mhclo",
        (PAD, 0.5 - PAD, 0.5 + PAD, 1.0 - PAD),
    ),
    (
        "Medium",
        MH_HAIR_ROOT / "culturalibre_hair_05" / "hair_05.obj",
        MH_HAIR_ROOT / "culturalibre_hair_05" / "culturalibre_hair_05.mhclo",
        (0.5 + PAD, 1.0 - PAD, 0.5 + PAD, 1.0 - PAD),
    ),
    (
        "Long",
        MH_HAIR_ROOT / "rehmanpolanski_hair_bun_brown" / "hair_bun_brown.obj",
        MH_HAIR_ROOT / "rehmanpolanski_hair_bun_brown" / "rehmanpolanski_hair_bun_brown.mhclo",
        (PAD, 0.5 - PAD, PAD, 0.5 - PAD),
    ),
)


def parse_obj_raw(obj_path: Path) -> tuple[list[mathutils.Vector], list[tuple[float, float]], list[list[tuple[int, int | None]]]]:
    """Parse an OBJ preserving exact vertex indices (converted from dm Y-up +Z-fwd to Blender cm Z-up -Y-fwd)."""
    verts: list[mathutils.Vector] = []
    uvs: list[tuple[float, float]] = []
    faces: list[list[tuple[int, int | None]]] = []
    for line in obj_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        parts = s.split()
        cmd = parts[0]
        if cmd == "v":
            x, y, z = float(parts[1]) * 10.0, float(parts[2]) * 10.0, float(parts[3]) * 10.0
            verts.append(mathutils.Vector((x, -z, y)))
        elif cmd == "vt":
            uvs.append((float(parts[1]), float(parts[2])))
        elif cmd == "f":
            face_loops: list[tuple[int, int | None]] = []
            for tok in parts[1:]:
                sub = tok.split("/")
                vi = int(sub[0]) - 1
                ti = int(sub[1]) - 1 if len(sub) > 1 and sub[1] else None
                face_loops.append((vi, ti))
            if len(face_loops) >= 3:
                faces.append(face_loops)
    return verts, uvs, faces


def parse_mhclo_and_eval(mhclo_path: Path, base_verts: list[mathutils.Vector]) -> list[mathutils.Vector]:
    """Evaluate `.mhclo` vertex anchors/offsets onto MakeHuman `base.obj` vertices in Blender cm space."""
    x_scale = y_scale = z_scale = None
    in_verts = False
    entries: list[tuple[tuple[int, int, int], tuple[float, float, float], tuple[float, float, float]]] = []

    for line in mhclo_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        words = s.split()
        key = words[0]
        if in_verts:
            if not key.lstrip("-").isdigit():
                in_verts = False
            else:
                if len(words) == 1:
                    vi = int(words[0])
                    entries.append(((vi, vi, vi), (1.0, 0.0, 0.0), (0.0, 0.0, 0.0)))
                else:
                    v0, v1, v2 = int(words[0]), int(words[1]), int(words[2])
                    w0, w1, w2 = float(words[3]), float(words[4]), float(words[5])
                    d0, d1, d2 = float(words[6]), float(words[7]), float(words[8])
                    entries.append(((v0, v1, v2), (w0, w1, w2), (d0, d1, d2)))
                continue
        if key == "x_scale":
            x_scale = (int(words[1]), int(words[2]), float(words[3]))
        elif key == "y_scale":
            y_scale = (int(words[1]), int(words[2]), float(words[3]))
        elif key == "z_scale":
            z_scale = (int(words[1]), int(words[2]), float(words[3]))
        elif key == "verts":
            in_verts = True

    if not x_scale or not y_scale or not z_scale:
        raise RuntimeError(f"Missing scale directives in {mhclo_path}")

    x_size = abs(base_verts[x_scale[0]].x - base_verts[x_scale[1]].x) / x_scale[2]
    z_size = abs(base_verts[z_scale[0]].y - base_verts[z_scale[1]].y) / z_scale[2]
    y_size = abs(base_verts[y_scale[0]].z - base_verts[y_scale[1]].z) / y_scale[2]

    out: list[mathutils.Vector] = []
    for (v0, v1, v2), (w0, w1, w2), (d0, d1, d2) in entries:
        base_p = base_verts[v0] * w0 + base_verts[v1] * w1 + base_verts[v2] * w2
        # Matches MPFB2 mhclo.py:129 + clothesservice.py:229 (d0->X, -d2->Y_bl, d1->Z_bl).
        off = mathutils.Vector((d0 * x_size, -d2 * z_size, d1 * y_size))
        out.append(base_p + off)
    return out


def cranium_bounds(pts: list[mathutils.Vector], top_band_cm: float) -> tuple[mathutils.Vector, mathutils.Vector, float]:
    z_max = max(p.z for p in pts)
    sel = [p for p in pts if p.z >= (z_max - top_band_cm)]
    if not sel:
        raise RuntimeError(f"No points in top {top_band_cm} cm")
    bmin = mathutils.Vector((min(p.x for p in sel), min(p.y for p in sel), min(p.z for p in sel)))
    bmax = mathutils.Vector((max(p.x for p in sel), max(p.y for p in sel), max(p.z for p in sel)))
    ctr = (bmin + bmax) * 0.5
    half = (bmax - bmin) * 0.5
    return ctr, half, z_max


def load_head_bvh_and_pts(fbx_path: Path) -> tuple[bpy.types.Object, list[mathutils.Vector], BVHTree]:
    """Import player FBX in Blender cm space and return (mesh_obj, head_slot_world_pts, head_bvh)."""
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.context.scene.unit_settings.system = "METRIC"
    bpy.context.scene.unit_settings.scale_length = 0.01
    bpy.ops.import_scene.fbx(filepath=str(fbx_path))
    meshes = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    obj = max(meshes, key=lambda o: len(o.data.vertices))
    head_idx = next(i for i, m in enumerate(obj.data.materials) if m and m.name == "Head")

    mw = obj.matrix_world
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.verts.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    non_head = [f for f in bm.faces if f.material_index != head_idx]
    if non_head:
        bmesh.ops.delete(bm, geom=non_head, context="FACES")
    loose = [v for v in bm.verts if not v.link_faces]
    if loose:
        bmesh.ops.delete(bm, geom=loose, context="VERTS")
    for v in bm.verts:
        v.co = mw @ v.co
    bm.normal_update()
    pts = [v.co.copy() for v in bm.verts]
    bvh = BVHTree.FromBMesh(bm)
    bm.free()
    return obj, pts, bvh


def measure_all_craniums() -> dict[str, dict]:
    """Measure all 10 variants and compute proportional HeadAnchor UE transforms."""
    raw: dict[str, tuple[mathutils.Vector, mathutils.Vector, float]] = {}
    for variant in ALL_VARIANTS:
        g, bt = variant.split("_bt")
        fbx = ASSETS_DIR / f"SKM_FM27_Player_{g.capitalize()}_BT{bt}.fbx"
        _, pts, _ = load_head_bvh_and_pts(fbx)
        ctr, half, z_max = cranium_bounds(pts, VARIANT_TOP_BAND_CM)
        raw[variant] = (ctr, half, z_max)

    ref_ctr, ref_half, ref_z_max = raw["male_bt2"]
    anchor_bl = mathutils.Vector((0.0, 0.0, HEAD_ANCHOR_Z_CM))
    ref_rel_xy = (ref_ctr.x - anchor_bl.x, ref_ctr.y - anchor_bl.y)

    report: dict[str, dict] = {}
    for variant, (ctr, half, z_max) in raw.items():
        scale_x = half.x / ref_half.x
        scale_y = half.y / ref_half.y
        # Scale Z proportionally to crown height above HeadAnchor (148.0 cm) so off_z = 0 seats crown at z_max.
        scale_z = (z_max - HEAD_ANCHOR_Z_CM) / (ref_z_max - HEAD_ANCHOR_Z_CM)
        off_x = (ctr.x - anchor_bl.x) - scale_x * ref_rel_xy[0]
        off_y = (ctr.y - anchor_bl.y) - scale_y * ref_rel_xy[1]
        off_bl = [off_x, off_y, 0.0]
        # UE FBX import flips Y (Y_ue = -Y_bl), verified against step7_scene_build.log.
        off_ue = [round(off_x, 4), round(-off_y, 4), 0.0]
        report[variant] = {
            "cranium_center_bl_cm": [round(x, 4) for x in ctr],
            "cranium_half_cm": [round(x, 4) for x in half],
            "z_max_bl_cm": round(z_max, 4),
            "offset_bl_cm": [round(x, 4) for x in off_bl],
            "offset_ue_cm": off_ue,
            "scale": [round(scale_x, 5), round(scale_y, 5), round(scale_z, 5)],
        }
    return report


def is_upper_scalp_point(p: mathutils.Vector) -> bool:
    """True on cranium/forehead/occiput above ears & brow (excludes ear pinna pockets)."""
    if p.z < 165.0:
        return False
    # Exclude ear pinna recesses on sides (around |x| >= 8.4, -4.5 <= y <= 1.0, z < 171.0)
    if abs(p.x) >= 8.4 and -4.5 <= p.y <= 1.0 and p.z < 171.0:
        return False
    return True


def build_hair_bmesh_and_fit(
    verts: list[mathutils.Vector],
    uvs: list[tuple[float, float]],
    faces: list[list[tuple[int, int | None]]],
    uv_rect: tuple[float, float, float, float],
    bvh: BVHTree,
    subdivide_long_edges: bool,
) -> tuple[bmesh.types.BMesh, dict]:
    """Build BMesh in world cm space, subdivide long scalp spans if requested, and enforce vertex + face clearance."""
    u0, u1, v0, v1 = uv_rect
    bm = bmesh.new()
    bm_verts = [bm.verts.new(v) for v in verts]
    bm.verts.ensure_lookup_table()
    uv_layer = bm.loops.layers.uv.new("UVMap")

    for fl in faces:
        try:
            f = bm.faces.new([bm_verts[vi] for vi, _ in fl])
        except ValueError:
            continue
        f.smooth = True
        for loop, (_, ti) in zip(f.loops, fl):
            if ti is not None and ti < len(uvs):
                su, sv = uvs[ti]
            else:
                su, sv = 0.75, 0.25
            loop[uv_layer].uv = (u0 + su * (u1 - u0), v0 + sv * (v1 - v0))

    if subdivide_long_edges:
        bm.edges.ensure_lookup_table()
        long_edges = [
            e for e in bm.edges
            if e.calc_length() > SUBDIV_EDGE_MAX_CM
            and (e.verts[0].co.z >= 163.0 or e.verts[1].co.z >= 163.0)
        ]
        if long_edges:
            bmesh.ops.subdivide_edges(bm, edges=long_edges, cuts=1, use_grid_fill=True)

    bm.verts.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    bm.normal_update()

    def count_face_penetrations() -> tuple[int, float]:
        inside_fc = 0
        min_fc = 999.0
        for f in bm.faces:
            c = f.calc_center_median()
            if not is_upper_scalp_point(c):
                continue
            hit_loc, hit_nrm, _, _ = bvh.find_nearest(c)
            if hit_loc is None:
                continue
            s = (c - hit_loc).dot(hit_nrm)
            if s < min_fc:
                min_fc = s
            if s < 0.0:
                inside_fc += 1
        return inside_fc, min_fc

    fc_before, min_fc_before = count_face_penetrations()
    pushed_total = 0

    for _ in range(5):
        # 1. Push vertices on upper scalp (no 1.5 cm cutoff) or near hairline (< 1.2 cm).
        for v in bm.verts:
            hit_loc, hit_nrm, _, dist = bvh.find_nearest(v.co)
            if hit_loc is None:
                continue
            signed = (v.co - hit_loc).dot(hit_nrm)
            on_scalp = is_upper_scalp_point(v.co) and is_upper_scalp_point(hit_loc)
            if (on_scalp or dist < 1.2) and signed < MIN_VERT_CLEARANCE_CM:
                v.co = hit_loc + hit_nrm * TARGET_VERT_CLEARANCE_CM
                pushed_total += 1

        # 2. Push vertices of any upper-scalp face whose midpoint dips inside the curved skull.
        for f in bm.faces:
            c = f.calc_center_median()
            if not is_upper_scalp_point(c):
                continue
            hit_loc, hit_nrm, _, _ = bvh.find_nearest(c)
            if hit_loc is None:
                continue
            signed = (c - hit_loc).dot(hit_nrm)
            if signed < MIN_FACE_CLEARANCE_CM:
                delta = hit_nrm * (TARGET_FACE_CLEARANCE_CM - signed)
                for v in f.verts:
                    v.co += delta
                pushed_total += len(f.verts)

    bm.normal_update()
    fc_after, min_fc_after = count_face_penetrations()

    return bm, {
        "verts": len(bm.verts),
        "polys": len(bm.faces),
        "pushed_ops": pushed_total,
        "scalp_face_centers_inside_before": fc_before,
        "min_face_center_cm_before": round(min_fc_before, 4),
        "scalp_face_centers_inside_after": fc_after,
        "min_face_center_cm_after": round(min_fc_after, 4),
    }


def check_bm_variant_clearance(bm: bmesh.types.BMesh, off_bl: list[float], scale: list[float], fbx: Path) -> dict:
    _, _, bvh = load_head_bvh_and_pts(fbx)
    anchor = mathutils.Vector((0.0, 0.0, HEAD_ANCHOR_Z_CM))
    off_v = mathutils.Vector(off_bl)
    sc_v = mathutils.Vector(scale)
    inside_fc = 0
    min_fc = 999.0
    for f in bm.faces:
        c = f.calc_center_median()
        rel = c - anchor
        cv = anchor + off_v + mathutils.Vector((rel.x * sc_v.x, rel.y * sc_v.y, rel.z * sc_v.z))
        if not is_upper_scalp_point(cv):
            continue
        hit_loc, hit_nrm, _, _ = bvh.find_nearest(cv)
        if hit_loc is not None:
            s = (cv - hit_loc).dot(hit_nrm)
            if s < min_fc:
                min_fc = s
            if s < 0.0:
                inside_fc += 1
    return {"scalp_face_centers_inside": inside_fc, "min_face_center_cm": round(min_fc, 4)}


def export_hair_fbx_from_bm(name: str, bm_world: bmesh.types.BMesh, out_fbx: Path) -> dict:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.context.scene.unit_settings.system = "METRIC"
    bpy.context.scene.unit_settings.scale_length = 0.01

    bm = bm_world.copy()
    for v in bm.verts:
        v.co.z -= HEAD_ANCHOR_Z_CM
    bm.normal_update()
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()

    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    mat = bpy.data.materials.new("FallbackHair")
    obj.data.materials.append(mat)

    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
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
    return {"fbx": str(out_fbx), "verts": len(obj.data.vertices), "polys": len(obj.data.polygons)}


def make_hair_material(img: bpy.types.Image, hair_color=(0.07, 0.05, 0.035, 1.0)) -> bpy.types.Material:
    mat = bpy.data.materials.new("PreviewHair")
    mat.use_nodes = True
    mat.use_backface_culling = False
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.inputs["Roughness"].default_value = 0.58
    tex = nt.nodes.new("ShaderNodeTexImage")
    tex.image = img
    mix = nt.nodes.new("ShaderNodeMix")
    mix.data_type = "RGBA"
    mix.blend_type = "MULTIPLY"
    mix.inputs["Factor"].default_value = 1.0
    mix.inputs[7].default_value = hair_color
    clip = nt.nodes.new("ShaderNodeMath")
    clip.operation = "GREATER_THAN"
    clip.inputs[1].default_value = 0.33

    nt.links.new(tex.outputs["Color"], mix.inputs[6])
    nt.links.new(mix.outputs[2], bsdf.inputs["Base Color"])
    nt.links.new(tex.outputs["Alpha"], clip.inputs[0])
    nt.links.new(clip.outputs["Value"], bsdf.inputs["Alpha"])
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    return mat


def make_skin_material(color=(0.56, 0.40, 0.31, 1.0)) -> bpy.types.Material:
    mat = bpy.data.materials.new("PreviewSkin")
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    if bsdf:
        bsdf.inputs["Base Color"].default_value = color
        bsdf.inputs["Roughness"].default_value = 0.52
    return mat


def render_row(
    body_fbx: Path,
    bm_world: bmesh.types.BMesh,
    off_bl: list[float],
    scale: list[float],
    row_tag: str,
    shot_dir: Path,
) -> list[tuple[str, Path]]:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.context.scene.unit_settings.system = "METRIC"
    bpy.context.scene.unit_settings.scale_length = 0.01
    bpy.ops.import_scene.fbx(filepath=str(body_fbx))

    skin_mat = make_skin_material()
    dark_mat = make_skin_material((0.05, 0.05, 0.05, 1.0))
    for obj in bpy.context.scene.objects:
        if obj.type == "MESH":
            for i, m in enumerate(obj.data.materials):
                if m and m.name in ("Skin", "Head"):
                    obj.data.materials[i] = skin_mat
                elif m and m.name in ("Eyes", "LashLine"):
                    obj.data.materials[i] = dark_mat

    img = bpy.data.images.load(str(ATLAS_PNG))
    hair_mat = make_hair_material(img)

    bm = bm_world.copy()
    for v in bm.verts:
        v.co.z -= HEAD_ANCHOR_Z_CM
    bm.normal_update()
    mesh = bpy.data.meshes.new(f"Hair_{row_tag}")
    bm.to_mesh(mesh)
    bm.free()
    hair_obj = bpy.data.objects.new(f"Hair_{row_tag}", mesh)
    bpy.context.collection.objects.link(hair_obj)
    hair_obj.location = (off_bl[0], off_bl[1], HEAD_ANCHOR_Z_CM + off_bl[2])
    hair_obj.scale = tuple(scale)
    hair_obj.data.materials.append(hair_mat)

    scene = bpy.context.scene
    scene.render.engine = "BLENDER_EEVEE"
    scene.render.resolution_x = 512
    scene.render.resolution_y = 512
    world = bpy.data.worlds.new("W")
    scene.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg:
        bg.inputs["Color"].default_value = (0.14, 0.16, 0.19, 1.0)
        bg.inputs["Strength"].default_value = 0.9

    for name, loc, energy, rot_deg in (
        ("KeySun", (120, -180, 260), 3.2, (52, 0, -28)),
        ("FillSun", (-140, -120, 200), 1.4, (65, 0, 42)),
        ("RimSun", (0, 180, 230), 2.0, (-55, 0, 180)),
    ):
        ld = bpy.data.lights.new(name, type="SUN")
        ld.energy = energy
        lo = bpy.data.objects.new(name, ld)
        lo.location = loc
        lo.rotation_euler = tuple(math.radians(a) for a in rot_deg)
        bpy.context.collection.objects.link(lo)

    cam_data = bpy.data.cameras.new("Cam")
    cam_data.lens = 55.0
    cam_data.clip_start = 1.0
    cam_data.clip_end = 2000.0
    cam = bpy.data.objects.new("Cam", cam_data)
    bpy.context.collection.objects.link(cam)
    scene.camera = cam

    target = mathutils.Vector((0.0, -2.5, 171.5))
    angles = (
        ("front", mathutils.Vector((0.0, -68.0, 173.0))),
        ("3q", mathutils.Vector((-48.0, -48.0, 174.5))),
        ("side", mathutils.Vector((-68.0, -2.0, 173.5))),
        ("back", mathutils.Vector((0.0, 68.0, 174.5))),
    )
    rendered: list[tuple[str, Path]] = []
    for angle_name, cam_pos in angles:
        cam.location = cam_pos
        direction = target - cam_pos
        cam.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
        out_png = shot_dir / f"{row_tag}_{angle_name}.png"
        scene.render.filepath = str(out_png)
        bpy.ops.render.render(write_still=True)
        rendered.append((f"{row_tag} {angle_name}", out_png))
    return rendered


def main() -> None:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    ap = argparse.ArgumentParser(description="Fit CC0 MakeHuman hair onto MetaHuman skulls")
    ap.add_argument("--install", action="store_true", help="Copy fitted FBXs and atlas into downloads/stage_b_assets/")
    args = ap.parse_args(argv)

    if not ATLAS_PNG.is_file():
        raise FileNotFoundError(f"Missing fallback hair atlas {ATLAS_PNG}")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    shot_dir = OUT_DIR / "blender_renders"
    shot_dir.mkdir(parents=True, exist_ok=True)

    print("[1/4] Measuring 10 MetaHuman craniums...")
    variants_report = measure_all_craniums()

    base_verts, _, _ = parse_obj_raw(MPFB_BASE_OBJ)
    base_ctr, base_half, _ = cranium_bounds(base_verts, BASE_TO_REF_TOP_BAND_CM)
    _, male_bt2_pts, male_bt2_bvh = load_head_bvh_and_pts(ASSETS_DIR / "SKM_FM27_Player_Male_BT2.fbx")
    ref_ctr, ref_half, _ = cranium_bounds(male_bt2_pts, BASE_TO_REF_TOP_BAND_CM)
    base_to_ref_scale = mathutils.Vector(
        (ref_half.x / base_half.x, ref_half.y / base_half.y, ref_half.z / base_half.z)
    )
    print(f"base_ctr={tuple(round(x,2) for x in base_ctr)} -> male_bt2_ctr={tuple(round(x,2) for x in ref_ctr)} scale={tuple(round(x,4) for x in base_to_ref_scale)}")

    styles_report: dict[str, dict] = {}
    fitted_bms: dict[str, bmesh.types.BMesh] = {}

    print("[2/4] Fitting Short, Medium, Long onto Male_BT2...")
    for style_tag, obj_path, mhclo_path, uv_rect in STYLES:
        _, uvs, faces = parse_obj_raw(obj_path)
        mh_verts = parse_mhclo_and_eval(mhclo_path, base_verts)

        margin = (1.028, 1.036, 1.022) if style_tag == "Medium" else (1.018, 1.024, 1.016)
        mapped: list[mathutils.Vector] = []
        for p in mh_verts:
            d = p - base_ctr
            mapped.append(
                ref_ctr
                + mathutils.Vector(
                    (
                        d.x * base_to_ref_scale.x * margin[0],
                        d.y * base_to_ref_scale.y * margin[1],
                        d.z * base_to_ref_scale.z * margin[2],
                    )
                )
            )

        bm_fitted, push_stats = build_hair_bmesh_and_fit(
            mapped, uvs, faces, uv_rect, male_bt2_bvh, subdivide_long_edges=(style_tag == "Medium")
        )
        out_fbx = OUT_DIR / f"SM_FM27_Hair_{style_tag}.fbx"
        exp_stats = export_hair_fbx_from_bm(f"SM_FM27_Hair_{style_tag}", bm_fitted, out_fbx)
        fitted_bms[style_tag] = bm_fitted

        cross_check = {}
        for check_var in ("male_bt0", "male_bt4", "female_bt0", "female_bt2", "female_bt4"):
            g, bt = check_var.split("_bt")
            fbx = ASSETS_DIR / f"SKM_FM27_Player_{g.capitalize()}_BT{bt}.fbx"
            vr = variants_report[check_var]
            cross_check[check_var] = check_bm_variant_clearance(bm_fitted, vr["offset_bl_cm"], vr["scale"], fbx)

        styles_report[style_tag] = {**exp_stats, **push_stats, "cross_check": cross_check}
        print(f"  {style_tag}: {styles_report[style_tag]}")

    if args.install:
        for style_tag, _, _, _ in STYLES:
            src = OUT_DIR / f"SM_FM27_Hair_{style_tag}.fbx"
            shutil.copy2(src, ASSETS_DIR / src.name)
        shutil.copy2(ATLAS_PNG, ASSETS_DIR / ATLAS_PNG.name)
        print(f"Installed hair FBXs and atlas into {ASSETS_DIR}")

    print("[3/4] Rendering Blender multi-angle QA sheet...")
    rows_spec = (
        ("Male_BT2_Short", ASSETS_DIR / "SKM_FM27_Player_Male_BT2.fbx", "Short", variants_report["male_bt2"]),
        ("Male_BT2_Medium", ASSETS_DIR / "SKM_FM27_Player_Male_BT2.fbx", "Medium", variants_report["male_bt2"]),
        ("Male_BT2_Long", ASSETS_DIR / "SKM_FM27_Player_Male_BT2.fbx", "Long", variants_report["male_bt2"]),
        ("Female_BT2_Long", ASSETS_DIR / "SKM_FM27_Player_Female_BT2.fbx", "Long", variants_report["female_bt2"]),
    )
    tiles: list[tuple[str, Path]] = []
    for row_tag, body_fbx, style_tag, vr in rows_spec:
        tiles.extend(
            render_row(body_fbx, fitted_bms[style_tag], vr["offset_bl_cm"], vr["scale"], row_tag, shot_dir)
        )

    for bm in fitted_bms.values():
        bm.free()

    manifest = [(label, str(p)) for label, p in tiles]
    manifest_path = OUT_DIR / "render_tiles.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    report = {"variants": variants_report, "styles": styles_report, "tiles": manifest}
    report_path = OUT_DIR / "hair_fit_report.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"[4/4] Done! Report: {report_path}")

    print("\n--- C++ UE Hair Transform Table (offset_ue_cm, scale) ---")
    for v in ALL_VARIANTS:
        vr = variants_report[v]
        print(f"  {v:10s}: off=({vr['offset_ue_cm'][0]:+.4f}, {vr['offset_ue_cm'][1]:+.4f}, {vr['offset_ue_cm'][2]:+.4f}) scale=({vr['scale'][0]:.5f}, {vr['scale'][1]:.5f}, {vr['scale'][2]:.5f})")


if __name__ == "__main__":
    main()
