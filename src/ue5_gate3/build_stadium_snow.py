"""Build only M_StadiumSnow_Masked and M_StadiumSnow_TwoSided in the plugin's own Content folder: the materials of the stadium parts
(build_stadium_pbr_material) that can also carry snow beside the pitch and get a dark roof at night (RoofNight). Reads what build_gate3_live_scene.py made, changes nothing else.

    UnrealEditor-Cmd.exe FM27Gate2.uproject -run=pythonscript -script=<this file>
"""
import sys
from pathlib import Path

import unreal

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_gate3_live_scene as scene

unreal.AssetRegistryHelpers.get_asset_registry().scan_paths_synchronous(["/FM27LiveBridge"])      # without it an existing material is not found
NAMES = {"def_white": "T_DefaultWhite_4x4", "def_white_col": "T_DefaultWhiteCol_4x4", "def_flat_nrm": "T_DefaultFlatNormal_4x4"}
textures = {key: unreal.load_asset(f"{scene.TEX_PKG}/{name}") for key, name in NAMES.items()}
values = unreal.load_asset(f"{scene.MAT_PKG}/MPC_Gate3_Stadium")
missing = [key for key, asset in {**textures, "MPC_Gate3_Stadium": values}.items() if asset is None]
if missing:
    raise RuntimeError(f"not found: {missing}")


def dark_roof(mat) -> None:
    """Under floodlights the camera is set for the pitch and the underside of the roof is nearly black, on every match photo. Ours was a light
    grey, because light from the pitch reaches it and the packs paint roofs white. RoofNight: how much of its colour the underside of anything
    above 11 to 15 m loses. By which way a face looks, so no part has to be named. RoofSides: from this height (cm) up walls and white steel lose
    three quarters of that too, near the lamps the steel was brighter than the crowd."""
    mel = unreal.MaterialEditingLibrary
    colour = unreal.MaterialProperty.MP_BASE_COLOR
    own = mel.get_material_property_input_node(mat, colour)
    dark = scene.make_custom_node(mat, 860, -420, unreal.CustomMaterialOutputType.CMOT_FLOAT3, ["Own", "WorldPos", "ToCamera", "RoofNight", "RoofSides"], """
        [branch] if (RoofNight > 0.002 && WorldPos.z > 1100.0) {
            float3 side = cross(ddx(WorldPos), ddy(WorldPos));
            float down = -side.z * sign(dot(side, ToCamera)) / max(length(side), 1e-6);      // 1 = level and seen from below
            float under = smoothstep(0.10, 0.45, down) * smoothstep(1100.0, 1500.0, WorldPos.z);
            float beside = 0.75 * smoothstep(-0.75, -0.45, down) * smoothstep(RoofSides, RoofSides + 400.0, WorldPos.z);
            return Own * (1.0 - RoofNight * max(under, beside));
        }
        return Own;
    """, "RoofAtNight")
    where = mel.create_material_expression(mat, unreal.MaterialExpressionWorldPosition, 620, -560)
    camera = mel.create_material_expression(mat, unreal.MaterialExpressionCameraVectorWS, 620, -500)
    amount = scene.make_scalar_param(mat, "RoofNight", 0.0, 620, -300)
    sides = scene.make_scalar_param(mat, "RoofSides", 1.0e6, 620, -220)
    for node, pin in ((own, "Own"), (where, "WorldPos"), (camera, "ToCamera"), (amount, "RoofNight"), (sides, "RoofSides")):
        if node is None or not mel.connect_material_expressions(node, "", dark, pin):
            raise RuntimeError(f"no input {pin}")
    mel.connect_material_property(dark, "", colour)
    mel.recompile_material(mat)
    unreal.EditorAssetLibrary.save_asset(mat.get_path_name().split(".")[0])


for two_sided in (False, True):
    dark_roof(scene.build_stadium_pbr_material(textures, values, two_sided, snow=True))
unreal.log("[StadiumSnow] built")
