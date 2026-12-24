"""Build only what lies in the plugin's own Content folder: M_TurfOnePass and the two pictures of the wear, T_TurfWearMask and T_TurfDirt
(python src/ue5_gate3/prepare_turf_wear.py draws them). Reads the other textures build_gate3_live_scene.py imported, changes nothing else.

    UnrealEditor-Cmd.exe FM27Gate2.uproject -run=pythonscript -script=<this file>
"""
import sys
from pathlib import Path

import unreal

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_gate3_live_scene as scene

NAMES = {"live_wear_default": "T_Turf_LiveWearDefault", "g4_col": "T_Grass004_Color",
         "surf_agg": "T_Surface_Aggregate", "blade_noise": "T_Turf_BladeNoise"}
textures = {key: unreal.load_asset(f"{scene.TEX_PKG}/{name}") for key, name in NAMES.items()}
scene.build_turf_grass_material(textures | scene.import_turf_wear_textures(), one_pass=True)
unreal.log("[TurfOnePass] built")
