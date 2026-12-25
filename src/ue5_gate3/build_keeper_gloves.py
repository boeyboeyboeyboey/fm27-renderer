"""Goalkeeper gloves and long sleeves: the material of the gloves (M_KeeperGloves) and the ten meshes of prepare_keeper_gloves.py.

    UnrealEditor-Cmd.exe FM27Gate2.uproject -run=pythonscript -script="<this file> [material|meshes]"

The meshes come from the MetaHuman-based bodies, so Git ignores their folder (Content/Keepers2) and every PC builds its own. Without them
goalkeepers keep bare hands and short sleeves. With "material" or "meshes" only that part is made again.
The FBX files need the UV layer PrintUV for the kit picture that goes around the shirt, prepare_keeper_gloves.py writes it.
"""
import sys
from pathlib import Path

import unreal

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_gate3_live_scene as scene
from build_goal_net import PROP, custom, finish, mel, new_material, uv

FBX = Path(r"E:\Projects\fm27-renderer\downloads\stage_b_assets\keeper_gloves2")
TARGET = "/FM27LiveBridge/Keepers2"

# UV0: x wrist 0 to finger tip 1 (fingers from 0.42), y back 0 to palm 1. UV1: x over the strap 0 to 1, below 0 on the hand, y 1 in the middle
# of the back or the palm, 0 at the sides. Style: 0 pads on the fingers, 1 coloured fingers, 2 stripes over the back of the hand.
DRAW = """
    // The import turns y over
    float along = UV0.x, palm = smoothstep(0.47, 0.53, 1.0 - UV0.y), strap = smoothstep(-0.03, 0.01, UV1.x), middle = 1.0 - UV1.y;
    float finger = smoothstep(0.415, 0.445, along) * (1.0 - strap);
    float f = saturate((along - 0.42) / 0.58);
    // three pads per finger with a gap at each joint
    float joint = min(min(abs(f - 0.08), abs(f - 0.42)), abs(f - 0.72));
    float pad = smoothstep(0.018, 0.034, joint) * smoothstep(0.46, 0.58, middle) * finger * (1.0 - palm);
    float hand = (1.0 - finger) * (1.0 - strap) * (1.0 - palm) * smoothstep(0.45, 0.6, middle);
    float stripe = smoothstep(0.44, 0.5, abs(frac(along * 14.0) - 0.5) * 2.0 * 0.5 + 0.22) * hand;
    float accent = Style < 0.5 ? pad : Style < 1.5 ? finger * (1.0 - palm) : max(stripe, pad * 0.0 + step(0.86, along) * (1.0 - palm));
    float3 c = lerp(Back.rgb, Accent.rgb, saturate(accent));
    c = lerp(c, Palm.rgb, palm * (1.0 - strap));
    float tab = smoothstep(0.30, 0.34, UV1.x) * (1.0 - smoothstep(0.80, 0.84, UV1.x));
    c = lerp(c, lerp(Strap.rgb, Accent.rgb, tab * smoothstep(0.55, 0.65, middle) * (1.0 - palm)), strap);
    float edge = strap * smoothstep(0.93, 0.96, UV1.x);
    c = lerp(c, Back.rgb, edge);
    float groove = max(finger * (1.0 - smoothstep(0.0, 0.03, joint)) * (1.0 - palm), strap * (1.0 - smoothstep(0.0, 0.05, min(abs(UV1.x - 0.02), abs(UV1.x - 0.32)))));
    groove = max(groove, (1.0 - smoothstep(0.0, 0.05, abs(UV0.y - 0.5))) * (1.0 - strap) * 0.7);   // the seam between back and palm
"""


def build_material() -> None:
    mat = new_material("M_KeeperGloves")
    mat.set_editor_property("used_with_skeletal_mesh", True)
    colors = {}
    for k, (name, value) in enumerate(dict(Back=(0.9, 0.9, 0.88), Accent=(0.02, 0.02, 0.02), Palm=(0.80, 0.78, 0.70), Strap=(0.02, 0.02, 0.02)).items()):
        colors[name] = mel.create_material_expression(mat, unreal.MaterialExpressionVectorParameter, -900, -400 + 160 * k)
        colors[name].set_editor_property("parameter_name", name)
        colors[name].set_editor_property("default_value", unreal.LinearColor(*value, 1.0))
    style = mel.create_material_expression(mat, unreal.MaterialExpressionScalarParameter, -900, 260)
    style.set_editor_property("parameter_name", "Style")
    pins = {"UV0": (uv(mat, 0, -900, 360), ""), "UV1": (uv(mat, 1, -900, 440), ""), "Style": (style, ""), **{n: (c, "") for n, c in colors.items()}}
    base = custom(mat, -300, -300, "FLOAT3", pins, DRAW + "return c * (1.0 - 0.45 * groove);", "KeeperGloveColor")
    rough = custom(mat, -300, 0, "FLOAT1", pins, DRAW + "return lerp(0.55, 0.82, palm) + 0.1 * strap - 0.12 * saturate(accent);", "KeeperGloveRough")
    mel.connect_material_property(base, "", PROP.MP_BASE_COLOR)
    mel.connect_material_property(rough, "", PROP.MP_ROUGHNESS)
    finish(mat)


def build_meshes() -> None:
    library = unreal.EditorAssetLibrary
    unreal.AssetRegistryHelpers.get_asset_registry().scan_paths_synchronous(["/FM27LiveBridge"], True)
    gloves = library.load_asset("/FM27LiveBridge/M_KeeperGloves")
    if gloves is None:
        raise RuntimeError("M_KeeperGloves is missing, run this script without \"meshes\"")
    kit = next(m.material_interface for m in library.load_asset("/Game/Gate3/Characters/SKM_FM27_Player_Male").materials if str(m.material_slot_name) == "KitCloth")
    for fbx in sorted(FBX.glob("SKM_FM27_Keeper_*.fbx")):
        mesh = scene.import_rigged_player_mesh(f"{TARGET}/{fbx.stem}", fbx, gloves, kit, gloves, {"glove": gloves, "sleeve": kit})
        if not mesh or mesh.get_name() != fbx.stem:
            raise RuntimeError(f"{fbx.stem} was not made")
        editor = unreal.get_editor_subsystem(unreal.SkeletalMeshEditorSubsystem)
        unreal.log(f"[Keepers] {fbx.stem} vertices {editor.get_num_verts(mesh, 0)} slots {[str(m.material_slot_name) for m in mesh.materials]}")


if "meshes" not in sys.argv[1:]:
    build_material()
    unreal.log("[Keepers] material built")
if "material" not in sys.argv[1:]:
    build_meshes()
