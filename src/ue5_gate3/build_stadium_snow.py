"""Build only M_StadiumSnow_Masked and M_StadiumSnow_TwoSided in the plugin's own Content folder: the materials of the stadium parts
(build_stadium_pbr_material) that can also carry snow beside the pitch. Reads what build_gate3_live_scene.py made, changes nothing else.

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
for two_sided in (False, True):
    scene.build_stadium_pbr_material(textures, values, two_sided, snow=True)
unreal.log("[StadiumSnow] built")
