"""Build only the kit material the plugin uses, M_KitCloth in its own Content folder. It is the material of build_gate3_live_scene.py under
another name, so the old one stays as it is. Reads the textures that script imported, changes nothing else.

    UnrealEditor-Cmd.exe FM27Gate2.uproject -run=pythonscript -script=<this file>
"""
import sys
from pathlib import Path

import unreal

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_gate3_live_scene as scene

NAMES = {"fab48_col": "T_Fabric048_Color", "num_atlas": "T_ShirtNumbers_Atlas", "folds_a": "T_ShirtFolds_A", "folds_b": "T_ShirtFolds_B",
         "kit_seams": "T_KitSeams", "kit_knit": "T_KitKnit", "kit_nrm": "T_KitFabric_Normal"}


class Textures(dict):
    def __missing__(self, key: str) -> unreal.Texture2D:
        texture = unreal.load_asset(f"{scene.TEX_PKG}/{NAMES[key]}")
        if texture is None:
            raise RuntimeError(f"{NAMES[key]} is missing, run build_gate3_live_scene.py first")
        self[key] = texture
        return texture


scene.build_kit_cloth_material(Textures(), "/FM27LiveBridge/M_KitCloth")
unreal.log("[KitCloth] material built")
