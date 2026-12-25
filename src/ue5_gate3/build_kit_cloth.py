"""Build only the kit and skin materials the plugin uses, M_KitCloth and M_PlayerSkin in its own Content folder, and T_KitDirt
(python src/ue5_gate3/prepare_kit_dirt.py draws it). They are the materials of build_gate3_live_scene.py under other names, so the old ones
stay as they are. Reads the other textures that script imported, changes nothing else.

    UnrealEditor-Cmd.exe FM27Gate2.uproject -run=pythonscript -script=<this file>
"""
import sys
from pathlib import Path

import unreal

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_gate3_live_scene as scene

NAMES = {"fab48_col": "T_Fabric048_Color", "num_atlas": "T_ShirtNumbers_Atlas", "folds_a": "T_ShirtFolds_A", "folds_b": "T_ShirtFolds_B",
         "kit_seams": "T_KitSeams", "kit_knit": "T_KitKnit", "kit_nrm": "T_KitFabric_Normal",
         "skin_light": "T_BodySkin_Light", "skin_dark": "T_BodySkin_Dark", "skin_relief": "T_BodySkin_Normal", "skin_micro": "T_SkinMicro_Normal",
         "limb_slopes": "T_LimbShape_S", "limb_masks": "T_LimbShape_M"}


class Textures(dict):
    def __missing__(self, key: str) -> unreal.Texture2D:
        texture = unreal.load_asset(f"{scene.TEX_PKG}/{NAMES[key]}")
        if texture is None:
            raise RuntimeError(f"{NAMES[key]} is missing, run build_gate3_live_scene.py first")
        self[key] = texture
        return texture


textures = Textures()
textures["kit_dirt"] = scene.import_texture(scene.GEN_DIR / "T_KitDirt.png", "T_KitDirt", "folds_tile", "/FM27LiveBridge")
scene.build_kit_cloth_material(textures, "/FM27LiveBridge/M_KitCloth")
scene.build_skin_material(textures, "/FM27LiveBridge/M_PlayerSkin")
unreal.log("[KitCloth] materials built")
