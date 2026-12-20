"""Import the hair, beards and head paint made by prepare_hair_styles.py into /Game/Gate3/Hair (run_look.py --hair).

Env FM27_HAIR_STYLES: comma list of style names, default all. FM27_HAIR_PAINT_ONLY=1: only the head paint. Each card style becomes a mesh with four detail levels, its
picture, and a material instance of M_Gate3_RealFaceHair; the bridge actor loads them by name.
"""

from __future__ import annotations

import os
from pathlib import Path
import sys

import unreal

sys.path.insert(0, "E:/Projects/fm27-renderer/src/ue5_gate3")
import prepare_hair_styles as styles

PKG = "/Game/Gate3/Hair"
SRC = Path(r"E:\Projects\fm27-renderer\downloads\stage_b_assets\hair")
# Share of the picture height the hair fills when each level starts: close-up, medium shot, long lens, TV camera.
SCREEN_SIZES = [1.0, 0.30, 0.10, 0.045]
ONLY = [s for s in os.environ.get("FM27_HAIR_STYLES", "").split(",") if s]


def run_import(path: Path, name: str, options=None):
    task = unreal.AssetImportTask()
    task.filename = str(path)
    task.destination_path = PKG
    task.destination_name = name
    task.replace_existing = True
    task.automated = True
    task.save = True
    if options:
        task.options = options
    unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])
    asset = unreal.EditorAssetLibrary.load_asset(f"{PKG}/{name}")
    if asset is None:
        raise RuntimeError(f"could not import {path}")
    return asset


def mesh_options() -> unreal.FbxImportUI:
    opts = unreal.FbxImportUI()
    opts.import_mesh = True
    opts.import_as_skeletal = False
    opts.import_animations = False
    opts.import_materials = False
    opts.import_textures = False
    data = opts.static_mesh_import_data
    data.combine_meshes = True
    data.generate_lightmap_u_vs = False
    data.auto_generate_collision = False
    data.normal_import_method = unreal.FBXNormalImportMethod.FBXNIM_IMPORT_NORMALS
    return opts


def import_picture(name: str, paint: bool) -> unreal.Texture2D:
    tex = run_import(SRC / f"{name}.png", name)
    tex.set_editor_property("srgb", not paint)
    tex.set_editor_property("compression_settings",
                            unreal.TextureCompressionSettings.TC_ALPHA if paint else unreal.TextureCompressionSettings.TC_BC7)
    tex.set_editor_property("address_x", unreal.TextureAddress.TA_CLAMP)
    tex.set_editor_property("address_y", unreal.TextureAddress.TA_CLAMP)
    tex.set_editor_property("never_stream", True)
    if not paint:      # without this the strands thin out in the small copies and the hair goes bald from far away
        tex.set_editor_property("do_scale_mips_for_alpha_coverage", True)
        tex.set_editor_property("alpha_coverage_thresholds", unreal.Vector4(0.0, 0.0, 0.0, 0.40))
    unreal.EditorAssetLibrary.save_asset(f"{PKG}/{name}", only_if_is_dirty=False)
    return tex


def import_style(name: str, parent: unreal.Material) -> None:
    sub = unreal.get_editor_subsystem(unreal.StaticMeshEditorSubsystem)
    tex = import_picture(f"T_Hair_{name}", False)
    mi_path = f"{PKG}/MI_Hair_{name}"
    mi = unreal.EditorAssetLibrary.load_asset(mi_path) if unreal.EditorAssetLibrary.does_asset_exist(mi_path) else None
    if mi is None:
        mi = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            f"MI_Hair_{name}", PKG, unreal.MaterialInstanceConstant, unreal.MaterialInstanceConstantFactoryNew())
    unreal.MaterialEditingLibrary.set_material_instance_parent(mi, parent)
    unreal.MaterialEditingLibrary.set_material_instance_texture_parameter_value(mi, "HairTexture", tex)
    unreal.EditorAssetLibrary.save_asset(mi_path, only_if_is_dirty=False)

    path = f"{PKG}/SM_Hair_{name}"
    if unreal.EditorAssetLibrary.does_asset_exist(path):
        unreal.EditorAssetLibrary.delete_asset(path)
    mesh = run_import(SRC / f"SM_Hair_{name}_L0.fbx", f"SM_Hair_{name}", mesh_options())
    for lod in (1, 2, 3):
        if sub.import_lod(mesh, lod, str(SRC / f"SM_Hair_{name}_L{lod}.fbx")) != lod:
            raise RuntimeError(f"{name}: could not import detail level {lod}")
    for lod in range(4):
        build = sub.get_lod_build_settings(mesh, lod)
        build.recompute_normals = False
        build.recompute_tangents = True
        build.generate_lightmap_u_vs = False
        sub.set_lod_build_settings(mesh, lod, build)
    if not sub.set_lod_screen_sizes(mesh, SCREEN_SIZES):
        raise RuntimeError(f"{name}: could not set the detail distances")
    slots = list(mesh.get_editor_property("static_materials"))
    for slot in slots:
        slot.material_interface = mi
    mesh.set_editor_property("static_materials", slots)
    unreal.EditorAssetLibrary.save_asset(path, only_if_is_dirty=False)
    box = mesh.get_bounding_box()
    unreal.log(f"[Hair] {name}: triangles {[mesh.get_num_triangles(i) for i in range(mesh.get_num_lods())]}, slots {len(slots)}, "
               f"box {box.min.to_tuple()} {box.max.to_tuple()}")


def main() -> None:
    parent = unreal.EditorAssetLibrary.load_asset("/Game/Gate3/Materials/M_Gate3_RealFaceHair")
    if parent is None:
        raise RuntimeError("build M_Gate3_RealFaceHair first")
    unreal.EditorAssetLibrary.make_directory(PKG)
    for name in [] if os.environ.get("FM27_HAIR_PAINT_ONLY") == "1" else styles.STYLES:
        if not ONLY or name in ONLY:
            import_style(name, parent)
    for name in [*styles.STYLES, *styles.PAINTED, "None"]:
        if not ONLY or name in ONLY or name == "None":
            import_picture(f"T_Paint_{name}", True)
    unreal.log("[Hair] done")


main()
