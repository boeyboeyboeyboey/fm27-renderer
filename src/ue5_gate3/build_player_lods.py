"""Makes the player bodies the plugin uses, in its own Content folder, each with simpler versions for distant views.

    UnrealEditor-Cmd.exe FM27Gate2.uproject -run=pythonscript -script="<this file> [set]"

Without a set it copies the bodies of /Game/Gate3/Characters to Content/Players. With a set (see SETS) it imports that set's FBX files to a
folder of its own and leaves the others alone; `r.FM27.PlayerBodies` chooses between them. All of them hold MetaHuman-based meshes, so Git
ignores the folders and every PC builds its own. Without them the plugin uses the originals, which have only the full version.

The FBX files of the set "shorts" come from Blender, for each of male_bt0 to male_bt4 and female_bt0 to female_bt4:
    blender -b --factory-startup --python prepare_stage_b3_player_meshes.py -- --variants male_bt0 --keep-head
        --eyes-from <stage_b_assets>/probe_MH_male_bt2_Head.fbx --out-dir <stage_b_assets>/bodies_shorts2
The set "print" is the same with --kit-print and bodies_print3: its bodies also have the layout of the kit picture that goes around the shirt.
The set "hem" is made with --kit-print --settle-hem --kit-shade and bodies_hem4: the lower edge of its shirt moves with the shorts under it,
and its vertex colour says how much light reaches the kit.
The set "tuck" takes the same files, its shorts are 2 to 3.5 cm narrower under the shirt, so that they don't come through it.
The set "shoulders" is "tuck" with --kit-shoulders as well and bodies_shoulders3: the kit picture goes over the shoulders up to the collar.
The set "repaired" takes the same files. The few points without a tangent or normal, where Unreal drew black triangles, are moved a little.
The set "skin" is "repaired" with --longer-skin as well and bodies_skin1: arms go on 12 cm inside the sleeves.
The set "back" is "skin" with --hang-back --open-wall as well and bodies_back3: the back of the shirt hangs from the shoulder blades, and the shirt has no hidden inner wall.
Give Unreal the path of this script with forward slashes, it reads the start of \\ue5_gate3 as a sign otherwise.
"""
import sys
from pathlib import Path

import unreal

SOURCE = "/Game/Gate3/Characters"
KEEP = (0.40, 0.16, 0.06)  # share of the triangles in versions 1 to 3 (PlayerLodPixels in FM27LiveBridgeActor.cpp picks one)
# name: (folder in the plugin's Content, folder with the FBX files of prepare_stage_b3_player_meshes.py)
SETS = {"shorts": ("Players2", Path(r"E:\Projects\fm27-renderer\downloads\stage_b_assets\bodies_shorts2")),
        "print": ("Players3", Path(r"E:\Projects\fm27-renderer\downloads\stage_b_assets\bodies_print3")),
        "hem": ("Players4", Path(r"E:\Projects\fm27-renderer\downloads\stage_b_assets\bodies_hem4")),
        "tuck": ("Players5", Path(r"E:\Projects\fm27-renderer\downloads\stage_b_assets\bodies_hem4")),
        "shoulders": ("Players6", Path(r"E:\Projects\fm27-renderer\downloads\stage_b_assets\bodies_shoulders3")),
        "repaired": ("Players7", Path(r"E:\Projects\fm27-renderer\downloads\stage_b_assets\bodies_shoulders3")),
        "skin": ("Players8", Path(r"E:\Projects\fm27-renderer\downloads\stage_b_assets\bodies_skin1")),
        "back": ("Players9", Path(r"E:\Projects\fm27-renderer\downloads\stage_b_assets\bodies_back3"))}
TUCK = {"tuck": (3.5, 2.0), "shoulders": (3.5, 2.0), "repaired": (3.5, 2.0), "skin": (3.5, 2.0), "back": (3.5, 2.0)}  # cm that the shorts get narrower under the shirt, in front and elsewhere (r.FM27.PlayerBodies 3 to 7)

chosen = sys.argv[1] if len(sys.argv) > 1 else ""
folder, fbx_dir = SETS[chosen] if chosen else ("Players", None)
TARGET = f"/FM27LiveBridge/{folder}"

library = unreal.EditorAssetLibrary
editor = unreal.get_editor_subsystem(unreal.SkeletalMeshEditorSubsystem)
BODIES = [f"SKM_FM27_Player_{b}" for b in ["Male", "Female"] + [f"{sex}_BT{i}" for sex in ("Male", "Female") for i in range(5)]]
only = sys.argv[2].split(",") if len(sys.argv) > 2 else []     # e.g. Female_BT0,Male_BT3: only these again, the others stay
BODIES = [n for n in BODIES if not only or n.replace("SKM_FM27_Player_", "") in only]
if only and len(BODIES) != len(only):
    raise ValueError(f"unknown body in {only}")
missing = [n for n in BODIES if fbx_dir and not (fbx_dir / f"{n}.fbx").is_file()]
if missing:
    raise FileNotFoundError(f"{fbx_dir} has no {missing}, nothing was changed")
# UE5 cannot delete assets without a window, so the copies of the last run go as files.
for old in (Path(unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_plugins_dir())) / "FM27LiveBridge" / "Content" / folder).glob("*.uasset"):
    if not only or old.stem in BODIES:
        old.unlink()
unreal.AssetRegistryHelpers.get_asset_registry().scan_paths_synchronous([SOURCE, TARGET], True)

settings = library.load_asset(f"{TARGET}/LOD_FM27_Player") if only else unreal.AssetToolsHelpers.get_asset_tools().create_asset("LOD_FM27_Player", TARGET, unreal.SkeletalMeshLODSettings, unreal.DataAssetFactory())
if not settings:
    raise RuntimeError(f"{TARGET} is not there yet, make all bodies first")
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


def make_body(name: str) -> unreal.SkeletalMesh:
    if fbx_dir is None:
        return library.duplicate_asset(f"{SOURCE}/{name}", f"{TARGET}/{name}")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import build_gate3_live_scene as scene

    fbx = fbx_dir / f"{name}.fbx"
    slots = {str(m.material_slot_name).strip().lower(): m.material_interface for m in library.load_asset(f"{SOURCE}/{name}").materials}
    return scene.import_rigged_player_mesh(f"{TARGET}/{name}", fbx, slots["skin"], slots["kitcloth"], slots["boots"],
                                           {k: v for k, v in slots.items() if k not in ("skin", "kitcloth", "boots")})


for name in BODIES:
    mesh = make_body(name)
    if not mesh or mesh.get_name() != name:
        raise RuntimeError(f"{name} was not made")
    if not unreal.FM27PlayerLodTools.tuck_shorts_under_shirt(mesh, *TUCK.get(chosen, (0.0, 0.0))):
        raise RuntimeError(f"{name}: found no shorts under the shirt")
    if chosen in ("repaired", "skin", "back") and unreal.FM27PlayerLodTools.repair_broken_normals(mesh) != 0:
        raise RuntimeError(f"{name}: points without a tangent or normal are left")
    mesh.set_editor_property("lod_settings", settings)
    if not editor.regenerate_lod(mesh, 1 + len(KEEP), False, False):
        raise RuntimeError(f"{name}: no simpler versions made")
    library.save_loaded_asset(mesh)
    unreal.log(f"[PlayerLods] {name} points without a tangent or normal in all versions, crumbs too: {unreal.FM27PlayerLodTools.count_broken_normals(mesh)}")
    count = editor.get_lod_count(mesh)
    unreal.log(f"[PlayerLods] {name} vertices {[editor.get_num_verts(mesh, i) for i in range(count)]} sections {[editor.get_num_sections(mesh, i) for i in range(count)]}")
