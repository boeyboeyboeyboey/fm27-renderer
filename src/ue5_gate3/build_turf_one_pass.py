"""Build only M_TurfOnePass, into the plugin's own Content folder. Reads the textures build_gate3_live_scene.py imported, changes nothing else.

    UnrealEditor-Cmd.exe FM27Gate2.uproject -run=pythonscript -script=<this file>
"""
import sys
from pathlib import Path

import unreal

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_gate3_live_scene as scene

NAMES = {"hotspot_wear": "T_Pitch_HotspotWear", "live_wear_default": "T_Turf_LiveWearDefault", "g4_col": "T_Grass004_Color",
         "surf_agg": "T_Surface_Aggregate", "blade_noise": "T_Turf_BladeNoise"}
scene.build_turf_grass_material({key: unreal.load_asset(f"{scene.TEX_PKG}/{name}") for key, name in NAMES.items()}, one_pass=True)
unreal.log("[TurfOnePass] built")
