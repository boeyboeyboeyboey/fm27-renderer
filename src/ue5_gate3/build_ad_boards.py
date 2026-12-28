"""Build only the advertising boards in the plugin's own Content folder: T_AdBoards (python src/ue5_gate3/draw_ad_boards.py draws it), M_AdBoards (dots
of light, one message over many metres, all events of the old boards) and M_AdPrinted (printed boards of small grounds). Changes nothing else.

    UnrealEditor-Cmd.exe FM27Gate2.uproject -run=pythonscript -script=<this file>
"""
import sys
from pathlib import Path

import unreal

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ad_boards_hlsl as hlsl
import build_gate3_live_scene as scene

PKG = "/FM27LiveBridge"
mel = unreal.MaterialEditingLibrary
unreal.AssetRegistryHelpers.get_asset_registry().scan_paths_synchronous([PKG])
ads = scene.import_texture(scene.GEN_DIR / "T_AdBoards.png", "T_AdBoards", "color", PKG)
banner = unreal.load_asset(f"{scene.TEX_PKG}/T_Adboard_Banner")
if banner is None:
    raise RuntimeError("T_Adboard_Banner is missing, run build_gate3_live_scene.py first")


for name in ("M_AdBoards", "M_AdPrinted"):        # fresh ones: clearing the graph of an old one leaves nodes behind
    if unreal.EditorAssetLibrary.does_asset_exist(f"{PKG}/{name}") and not unreal.EditorAssetLibrary.delete_asset(f"{PKG}/{name}"):
        raise RuntimeError(f"{name} could not be deleted")


def inputs(mat) -> list[tuple]:
    """Pins the new pictures need: (node, pin)"""
    ads_node = mel.create_material_expression(mat, unreal.MaterialExpressionTextureObject, -860, 1180)
    ads_node.set_editor_property("texture", ads)
    club = mel.create_material_expression(mat, unreal.MaterialExpressionTextureObjectParameter, -860, 1300)
    club.set_editor_property("parameter_name", "ClubTex")
    club.set_editor_property("texture", ads)
    return [(ads_node, "AdsTex"), (club, "ClubTex"), (scene.make_scalar_param(mat, "BoardSeed", 0.0, -860, 1420), "BoardSeed"),
            (scene.make_scalar_param(mat, "ClubKnown", 0.0, -860, 1580), "ClubKnown")]


def lights(mat) -> list[tuple]:
    tint = mel.create_material_expression(mat, unreal.MaterialExpressionVectorParameter, -860, 1660)      # takes back the camera's white balance under clouds
    tint.set_editor_property("parameter_name", "LedTint")
    tint.set_editor_property("default_value", unreal.LinearColor(1.0, 1.0, 1.0, 1.0))
    return inputs(mat) + [(scene.make_scalar_param(mat, "AdBoards", 1.0, -860, 1500), "AdBoards"), (tint, "LedTint")]


scene.build_led_perimeter_material({"adboard_col": banner}, f"{PKG}/M_AdBoards", hlsl.NORMAL, lights, "Intensity * LedTint.rgb")

mat = scene.ensure_clean_asset(f"{PKG}/M_AdPrinted", unreal.Material, unreal.MaterialFactoryNew())
scene.reset_material_graph(mat)
pins = inputs(mat) + [(mel.create_material_expression(mat, unreal.MaterialExpressionTextureCoordinate, -860, 0), "UV"),
                      (mel.create_material_expression(mat, unreal.MaterialExpressionWorldPosition, -860, 120), "WorldPos")]
sheet = scene.make_custom_node(mat, -260, 0, unreal.CustomMaterialOutputType.CMOT_FLOAT3, [pin for _, pin in pins], hlsl.PRINTED, "AdPrinted")
for source, pin in pins:
    if not mel.connect_material_expressions(source, "", sheet, pin):
        raise RuntimeError(f"{pin} was not connected")
mel.connect_material_property(sheet, "", unreal.MaterialProperty.MP_BASE_COLOR)
mel.connect_material_property(scene.make_scalar_param(mat, "SheetRoughness", 0.62, -260, 200), "", unreal.MaterialProperty.MP_ROUGHNESS)
mel.connect_material_property(scene.make_scalar_param(mat, "SheetSpecular", 0.25, -260, 280), "", unreal.MaterialProperty.MP_SPECULAR)
mel.recompile_material(mat)
unreal.EditorAssetLibrary.save_asset(f"{PKG}/M_AdPrinted")
unreal.log("[AdBoards] built")
