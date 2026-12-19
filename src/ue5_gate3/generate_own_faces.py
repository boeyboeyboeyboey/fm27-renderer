"""Make the skin pictures of own_faces.py with Epic's MetaHuman face generator (runs inside Unreal, about 1 s per face).

Needs "MetaHuman Creator Core Data" in the engine and a project with the MetaHumanCharacter plugin; run_look.py --faces
makes a throwaway one. Saves no asset, only PNG files.
"""

from __future__ import annotations

from pathlib import Path
import sys

import unreal

sys.path.insert(0, "E:/Projects/fm27-renderer/src/ue5_gate3")
import own_faces

KINDS = ("BASECOLOR", "NORMAL", "CAVITY")


def save_png(world, tex, path: Path, srgb: bool) -> None:
    n = tex.blueprint_get_size_x()
    fmt = unreal.TextureRenderTargetFormat.RTF_RGBA8_SRGB if srgb else unreal.TextureRenderTargetFormat.RTF_RGBA8
    rt = unreal.RenderingLibrary.create_render_target2d(world, n, n, fmt)
    canvas, _, ctx = unreal.RenderingLibrary.begin_draw_canvas_to_render_target(world, rt)
    canvas.draw_texture(tex, unreal.Vector2D(0, 0), unreal.Vector2D(n, n), unreal.Vector2D(0, 0), unreal.Vector2D(1, 1),
                        unreal.LinearColor(1, 1, 1, 1), unreal.BlendMode.BLEND_OPAQUE)
    unreal.RenderingLibrary.end_draw_canvas_to_render_target(world, ctx)
    path.unlink(missing_ok=True)
    unreal.RenderingLibrary.export_render_target(world, rt, str(path.parent), path.name)
    unreal.RenderingLibrary.release_render_target2d(rt)
    if not path.exists():
        raise RuntimeError(f"could not write {path}")


def main() -> None:
    own_faces.RAW.mkdir(parents=True, exist_ok=True)
    world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
    sub = unreal.get_editor_subsystem(unreal.MetaHumanCharacterEditorSubsystem)
    character = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
        "OwnFace", "/Game", unreal.MetaHumanCharacter, unreal.new_object(type=unreal.MetaHumanCharacterFactoryNew))
    if not sub.try_add_object_to_edit(character):
        raise RuntimeError("cannot edit the MetaHuman character")
    try:
        for name, person, u, v in own_faces.faces():
            skin = unreal.MetaHumanCharacterSkinProperties()
            skin.u, skin.v, skin.face_texture_index = u, v, person
            settings = unreal.MetaHumanCharacterSkinSettings()
            settings.skin = skin
            sub.commit_skin_settings(character, settings)
            done = set()
            for key, tex in character.get_editor_property("synthesized_face_textures").items():
                kind = str(key).split(".")[-1].split(":")[0].strip("<> ")
                if kind in KINDS:
                    save_png(world, tex, own_faces.RAW / f"{name}_{kind.lower()}.png", kind == "BASECOLOR")
                    done.add(kind)
            if len(done) != len(KINDS):
                raise RuntimeError(f"{name}: only got {sorted(done)}")
            unreal.log(f"[Faces] {name} (person {person})")
    finally:
        sub.remove_object_to_edit(character)
    unreal.log("[Faces] GENERATED")


main()
