"""Build only M_PitchGround in the plugin's own Content folder: the ground under the blades and the water on it, the plugin's own copy of
M_Gate3_BroadcastTurf. Reads the textures build_gate3_live_scene.py imported, changes nothing else.

    UnrealEditor-Cmd.exe FM27Gate2.uproject -run=pythonscript -script=<this file>
"""
import sys
from pathlib import Path

import unreal

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_gate3_live_scene as scene

NAMES = {"g1_col": "T_Grass001_Color", "g1_nrm": "T_Grass001_Normal", "g1_rgh": "T_Grass001_Roughness", "g1_ao": "T_Grass001_AO",
         "g4_col": "T_Grass004_Color", "g4_nrm": "T_Grass004_Normal", "g4_rgh": "T_Grass004_Roughness",
         "soil_col": "T_Soil_Color", "soil_nrm": "T_Soil_Normal", "soil_rgh": "T_Soil_Roughness",
         "surf_agg": "T_Surface_Aggregate", "surf_agg_nrm": "T_Surface_AggregateNrm", "blade_noise": "T_Turf_BladeNoise",
         "live_wear_default": "T_Turf_LiveWearDefault"}
unreal.AssetRegistryHelpers.get_asset_registry().scan_paths_synchronous([scene.TURF_WEAR_PKG])
textures = {key: unreal.load_asset(f"{scene.TEX_PKG}/{name}") for key, name in NAMES.items()}
textures |= {key: unreal.load_asset(f"{scene.TURF_WEAR_PKG}/{name}") for key, name in (("turf_wear", "T_TurfWearMask"), ("turf_dirt", "T_TurfDirt"))}
missing = [key for key, texture in textures.items() if texture is None]
if missing:
    raise RuntimeError(f"textures not found: {missing}")
scene.build_broadcast_turf_material(textures, scene.PITCH_GROUND)
unreal.log("[PitchGround] built")
