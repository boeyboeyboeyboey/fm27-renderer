"""Export Epic's MetaHuman hair cards, their atlases, the painted skin maps and the head they were made on.

Needs "MetaHuman Creator Core Data" (Epic Games Launcher, Unreal Engine 5.8, Options). Run against an empty project with
the MetaHumanCharacter plugin on, like export_metahuman_bodies.py; about 10 min the first time:
  UnrealEditor-Cmd.exe <scratch>/MHExport.uproject -ExecutePythonScript=<this file> -unattended -nop4 -nosplash -dx11
Writes downloads/third_party/epic_metahuman_hair (grooms.json, raw/). Epic's terms: never put these files in Git or a release.
Next: prepare_hair_styles.py.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import unreal

OUT = Path(r"E:\Projects\fm27-renderer\downloads\third_party\epic_metahuman_hair")
GROOMS = "/MetaHumanCharacter/Optional/Grooms"
KINDS = ("Hair", "Beards", "Mustaches", "Eyebrows")
LODS = (0, 1, 3, 4)
# Epic's three groom heads (GroomMesh/). Each groom binding targets one of them.
HEADS = ("MH_Groom_Head", "SKM_Groom_Head_Legacy01", "SKM_Groom_Head_Legacy02")
# FM27_HAIR_HEADS_ONLY=1 exports only the heads and heads.json, skipping grooms, cards and atlases.
HEADS_ONLY = os.environ.get("FM27_HAIR_HEADS_ONLY") == "1"
EAL = unreal.EditorAssetLibrary


def export(obj, path: Path, exporter, options=None) -> None:
    task = unreal.AssetExportTask()
    task.object = obj
    task.filename = str(path)
    task.automated = True
    task.prompt = False
    task.replace_identical = True
    task.exporter = exporter
    if options:
        task.options = options
    if not unreal.Exporter.run_asset_export_task(task):
        raise RuntimeError(f"could not export {path.name}")


def prop(obj, *names):
    # Try each editor property name in turn; log the real names if none works, so the probe shows what 5.8 uses.
    for name in names:
        try:
            return obj.get_editor_property(name)
        except Exception:
            pass
    unreal.log_warning(f"[EpicHair] none of {names} on {obj.get_name()}; properties: "
                       f"{[n for n in dir(obj) if not n.startswith('_')][:200]}")
    return None


def export_binding_map(raw_parent: Path) -> None:
    # One row per groom binding asset (all kinds): which groom it holds and which head it targets.
    rows = []
    classes = set()
    for path in EAL.list_assets(f"{GROOMS}/Bindings", recursive=True):
        data = EAL.find_asset_data(path)
        classes.add(str(data.asset_class_path.asset_name))
        if str(data.asset_class_path.asset_name) != "GroomBindingAsset":
            continue
        binding = data.get_asset()
        groom = prop(binding, "groom", "groom_asset")
        target = prop(binding, "target_skeletal_mesh", "target_skeletal_mesh_asset")
        source = prop(binding, "source_skeletal_mesh", "source_skeletal_mesh_asset")
        segments = path.split(".")[0].split("/")
        kind = segments[segments.index("Bindings") + 1] if "Bindings" in segments and len(segments) > segments.index("Bindings") + 2 else None
        rows.append({"binding": path, "kind": kind,
                     "groom": groom.get_name() if groom else None,
                     "groom_path": groom.get_path_name() if groom else None,
                     "target": target.get_path_name() if target else None,
                     "source": source.get_path_name() if source else None})
    unreal.log(f"[EpicHair] binding asset classes seen: {sorted(classes)}")
    (raw_parent / "heads.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
    unreal.log(f"[EpicHair] {len(rows)} bindings -> {raw_parent / 'heads.json'}")


def main() -> None:
    raw = OUT / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    unreal.AssetRegistryHelpers.get_asset_registry().scan_paths_synchronous([GROOMS], True)
    opts = unreal.FbxExportOption()
    opts.ascii = False
    opts.vertex_color = True
    opts.level_of_detail = False
    opts.collision = False
    opts.export_source_mesh = True
    for head in HEADS:
        export(EAL.load_asset(f"{GROOMS}/GroomMesh/{head}.{head}"), raw / f"{head}.fbx",
               unreal.SkeletalMeshExporterFBX(), opts)
    export_binding_map(OUT)
    if HEADS_ONLY:
        unreal.log(f"[EpicHair] heads only: {len(HEADS)} heads and heads.json -> {raw}")
        return
    report = {}
    for kind in KINDS:
        for path in EAL.list_assets(f"{GROOMS}/GroomAssets/{kind}", recursive=True):
            data = EAL.find_asset_data(path)
            name = path.split(".")[-1]
            if str(data.asset_class_path.asset_name) == "Texture2D" and name.lower().endswith("_baked"):
                export(data.get_asset(), raw / f"{name}.png", unreal.TextureExporterPNG())
            if str(data.asset_class_path.asset_name) != "GroomAsset":
                continue
            cards = []
            for card in data.get_asset().get_editor_property("hair_groups_cards"):
                mesh, tex = card.get_editor_property("imported_mesh"), card.get_editor_property("textures")
                cards.append({"g": card.get_editor_property("group_index"), "lod": card.get_editor_property("lod_index"),
                              "mesh": mesh.get_path_name(), "tris": mesh.get_num_triangles(0),
                              "tex": [t.get_path_name() if t else None for t in tex.get_editor_property("textures")]})
                if cards[-1]["lod"] in LODS or (cards[-1]["lod"] == 2 and name == "Hair_M_TwistedBraids"):  # it stops at 2
                    export(mesh, raw / f"{name}_g{cards[-1]['g']}_l{cards[-1]['lod']}.fbx", unreal.StaticMeshExporterFBX(), opts)
            for tex in cards[0]["tex"] if cards else []:
                if tex:
                    tag = "Tan" if "Tangent" in tex.split("/")[-1] else "Att"
                    export(EAL.load_asset(tex), raw / f"{name}_{tag}.png", unreal.TextureExporterPNG())
            report[name] = {"kind": kind, "cards": cards}
    (OUT / "grooms.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    unreal.log(f"[EpicHair] {len(report)} styles -> {OUT}")


try:
    main()
finally:
    unreal.SystemLibrary.quit_editor()
