"""Copies the player bodies into the plugin's own Content folder and gives each copy simpler versions for distant views.

    UnrealEditor-Cmd.exe FM27Gate2.uproject -run=pythonscript -script=<this file>

The copies hold MetaHuman-based meshes, so Git ignores the folder (Content/Players) and every PC builds its own. Without them the plugin
uses the originals in /Game/Gate3/Characters, which have only the full version.
"""
from pathlib import Path

import unreal

SOURCE = "/Game/Gate3/Characters"
TARGET = "/FM27LiveBridge/Players"
KEEP = (0.40, 0.16, 0.06)  # share of the triangles in versions 1 to 3 (PlayerLodPixels in FM27LiveBridgeActor.cpp picks one)

library = unreal.EditorAssetLibrary
editor = unreal.get_editor_subsystem(unreal.SkeletalMeshEditorSubsystem)
# UE5 cannot delete assets without a window, so the copies of the last run go as files.
for old in (Path(unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_plugins_dir())) / "FM27LiveBridge" / "Content" / "Players").glob("*.uasset"):
    old.unlink()
unreal.AssetRegistryHelpers.get_asset_registry().scan_paths_synchronous([SOURCE, TARGET], True)

settings = unreal.AssetToolsHelpers.get_asset_tools().create_asset("LOD_FM27_Player", TARGET, unreal.SkeletalMeshLODSettings, unreal.DataAssetFactory())
groups = []
for keep in (1.0,) + KEEP:
    reduction = unreal.SkeletalMeshOptimizationSettings()
    reduction.set_editor_property("num_of_triangles_percentage", keep)
    reduction.set_editor_property("recalc_normals", False)
    group = unreal.SkeletalMeshLODGroupSettings()
    group.set_editor_property("reduction_settings", reduction)
    groups.append(group)
settings.set_editor_property("lod_groups", groups)
library.save_loaded_asset(settings)

for body in ["Male", "Female"] + [f"{sex}_BT{i}" for sex in ("Male", "Female") for i in range(5)]:
    name = f"SKM_FM27_Player_{body}"
    mesh = library.duplicate_asset(f"{SOURCE}/{name}", f"{TARGET}/{name}")
    if not mesh:
        raise RuntimeError(f"{name} was not copied")
    if not unreal.FM27PlayerLodTools.tuck_shorts_under_shirt(mesh):
        raise RuntimeError(f"{name}: found no shorts under the shirt")
    mesh.set_editor_property("lod_settings", settings)
    if not editor.regenerate_lod(mesh, 1 + len(KEEP), False, False):
        raise RuntimeError(f"{name}: no simpler versions made")
    library.save_loaded_asset(mesh)
    count = editor.get_lod_count(mesh)
    unreal.log(f"[PlayerLods] {name} vertices {[editor.get_num_verts(mesh, i) for i in range(count)]} sections {[editor.get_num_sections(mesh, i) for i in range(count)]}")
