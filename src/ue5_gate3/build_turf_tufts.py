"""Build only M_TurfTufts in the plugin's own Content folder: the single blades near the ball, the plugin's own copy of M_Gate3_TurfClump3D.
Reads the textures build_gate3_live_scene.py imported, changes nothing else.

    UnrealEditor-Cmd.exe FM27Gate2.uproject -run=pythonscript -script=<this file>
"""
import sys
from pathlib import Path

import unreal

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_gate3_live_scene as scene

NAMES = {"live_wear_default": "T_Turf_LiveWearDefault", "g4_col": "T_Grass004_Color", "surf_agg": "T_Surface_Aggregate", "blade_noise": "T_Turf_BladeNoise"}
unreal.AssetRegistryHelpers.get_asset_registry().scan_paths_synchronous([scene.TURF_TUFTS.rsplit("/", 1)[0]])
textures = {key: unreal.load_asset(f"{scene.TEX_PKG}/{name}") for key, name in NAMES.items()}
textures |= {key: unreal.load_asset(f"{scene.TURF_WEAR_PKG}/{name}") for key, name in (("turf_wear", "T_TurfWearMask"), ("turf_dirt", "T_TurfDirt"))}
missing = [key for key, texture in textures.items() if texture is None]
if missing:
    raise RuntimeError(f"textures not found: {missing}")
scene.build_turf_clump_material(textures, scene.TURF_TUFTS)
unreal.log("[TurfTufts] built")
