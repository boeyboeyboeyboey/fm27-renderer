"""Import the faces packed by own_faces.py into /Game/Gate3/Faces (run_look.py --faces).

Each face becomes two pictures and a material instance of M_Gate3_HeadSkin, MI_Face_<name>; the bridge actor loads it by
name. The level is not touched.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys

import unreal

sys.path.insert(0, "E:/Projects/fm27-renderer/src/ue5_gate3")
import build_gate3_live_scene as scene
import own_faces

PKG = "/Game/Gate3/Faces"
MEL, EAL = unreal.MaterialEditingLibrary, unreal.EditorAssetLibrary


def import_picture(name: str, kind: str) -> unreal.Texture2D:
    path: Path = own_faces.SRC / f"{name}.png"
    if not path.exists():
        raise FileNotFoundError(path)
    task = unreal.AssetImportTask()
    task.filename = str(path)
    task.destination_path = PKG
    task.destination_name = name
    task.replace_existing = True
    task.automated = True
    task.save = True
    unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])
    tex = EAL.load_asset(f"{PKG}/{name}")
    if tex is None:
        raise RuntimeError(f"could not import {path}")
    settings = unreal.TextureCompressionSettings
    tex.set_editor_property("srgb", kind == "color")
    tex.set_editor_property("compression_settings",
                            {"color": settings.TC_DEFAULT, "normal": settings.TC_NORMALMAP, "mask": settings.TC_MASKS}[kind])
    tex.set_editor_property("never_stream", True)
    EAL.save_asset(f"{PKG}/{name}", only_if_is_dirty=False)
    return tex


def main() -> None:
    means = json.loads((own_faces.SRC / "means.json").read_text(encoding="utf-8"))
    import_picture("T_Face_Zones", "mask")
    import_picture("T_Face_Zones_Pack", "mask")
    parent = scene.build_head_skin_material()
    for name, *_ in own_faces.faces():
        colour, normal = import_picture(f"T_Face_{name}_D", "color"), import_picture(f"T_Face_{name}_N", "normal")
        path = f"{PKG}/MI_Face_{name}"
        mi = EAL.load_asset(path) if EAL.does_asset_exist(path) else None
        if mi is None:
            mi = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
                f"MI_Face_{name}", PKG, unreal.MaterialInstanceConstant, unreal.MaterialInstanceConstantFactoryNew())
        MEL.set_material_instance_parent(mi, parent)
        MEL.set_material_instance_texture_parameter_value(mi, "FaceColor", colour)
        MEL.set_material_instance_texture_parameter_value(mi, "FaceNormal", normal)
        MEL.set_material_instance_vector_parameter_value(mi, "FaceMean", unreal.LinearColor(*means[name]["face"], 1.0))
        MEL.set_material_instance_vector_parameter_value(mi, "NeckMean", unreal.LinearColor(*means[name]["neck"], 1.0))
        EAL.save_asset(path, only_if_is_dirty=False)
    stats = MEL.get_statistics(parent)  # waits for the shader, so a broken one shows up in this log
    unreal.log(f"[Faces] IMPORTED {len(means)} faces, M_Gate3_HeadSkin {stats.num_pixel_shader_instructions} pixel instructions, "
               f"{stats.num_pixel_texture_samples} texture reads")


main()
