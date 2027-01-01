"""Build UE 5.8 Stage 3C broadcast pitch, PBR turf, goals/nets, modular stadium, lighting & live bridge."""

from __future__ import annotations

import math
import os
from pathlib import Path
import sys
import unreal

sys.path.insert(0, str(Path(__file__).resolve().parent))
import grass_against_sun
import wet_grass
import kit_print
import shirt_swing
import skin_under_kit
import whole_elbow

ROOT = Path(r"E:\Projects\fm27-renderer")
AMBIENTCG_DIR = ROOT / "assets" / "third_party" / "ambientcg"
GEN_DIR = ROOT / "assets" / "generated"

MANNY_MESH_PATH = "/Game/Characters/Mannequins/Meshes/SKM_Manny_Simple"
PLAYER_MESH_PATH = "/Game/Gate3/Characters/SKM_FM27_Player_Male"
PLAYER_FBX_PATH = ROOT / "downloads" / "stage_b_assets" / "SKM_FM27_Player_Male.fbx"
PLAYER_FEMALE_MESH_PATH = "/Game/Gate3/Characters/SKM_FM27_Player_Female"
PLAYER_FEMALE_FBX_PATH = ROOT / "downloads" / "stage_b_assets" / "SKM_FM27_Player_Female.fbx"
PLAYER_MALE_BT_SPECS = tuple(
    (
        f"/Game/Gate3/Characters/SKM_FM27_Player_Male_BT{bt}",
        ROOT / "downloads" / "stage_b_assets" / f"SKM_FM27_Player_Male_BT{bt}.fbx",
    )
    for bt in range(5)
)
PLAYER_FEMALE_BT_SPECS = tuple(
    (
        f"/Game/Gate3/Characters/SKM_FM27_Player_Female_BT{bt}",
        ROOT / "downloads" / "stage_b_assets" / f"SKM_FM27_Player_Female_BT{bt}.fbx",
    )
    for bt in range(5)
)
FALLBACK_HEAD_PATH = "/Game/Gate3/Characters/SM_FM27_FallbackHead"
FALLBACK_HEAD_FBX_PATH = ROOT / "downloads" / "stage_b_assets" / "SM_FM27_FallbackHead.fbx"
FALLBACK_HAIR_SPECS = (
    ("/Game/Gate3/Characters/SM_FM27_Hair_Short", ROOT / "downloads" / "stage_b_assets" / "SM_FM27_Hair_Short.fbx"),
    ("/Game/Gate3/Characters/SM_FM27_Hair_Medium", ROOT / "downloads" / "stage_b_assets" / "SM_FM27_Hair_Medium.fbx"),
    ("/Game/Gate3/Characters/SM_FM27_Hair_Long", ROOT / "downloads" / "stage_b_assets" / "SM_FM27_Hair_Long.fbx"),
)
FACES_GLB_DIR = ROOT / "faces" / "glb"
MANNY_SKEL_PATH = "/Game/Characters/Mannequins/Meshes/SK_Mannequin.SK_Mannequin"
MAP_PATH = "/Game/Gate3/Maps/Map_Gate3_Live"
TEX_PKG = "/Game/Gate3/Textures"
MAT_PKG = "/Game/Gate3/Materials"
LIGHT_PKG = "/Game/Gate3/Lighting"
TURF_ONE_PASS = "/FM27LiveBridge/M_TurfOnePass"  # in the plugin's own Content folder, see build_turf_one_pass.py
PITCH_GROUND = "/FM27LiveBridge/M_PitchGround"  # the same, see build_pitch_ground.py
TURF_TUFTS = "/FM27LiveBridge/M_TurfTufts"  # the same, see build_turf_tufts.py
STADIUM_SNOW = "/FM27LiveBridge/M_StadiumSnow"   # two materials, _Masked and _TwoSided, see build_stadium_snow.py
TURF_WEAR_PKG = "/FM27LiveBridge"                # T_TurfWearMask and T_TurfDirt, see make_wear_here and import_turf_wear_textures
IES_FLOODLIGHT_PATH = ROOT / "downloads" / "stage_b_assets" / "IES_StadiumFloodlight.ies"
EYE_PAINTED_PNG_PATH = ROOT / "downloads" / "stage_b_assets" / "T_FM27_EyePainted_D.png"
# RealFaces eyeball texture (make_realface_eye_texture.py): larger raised iris, shaded warmer sclera.
REALFACE_EYE_PNG_PATH = ROOT / "downloads" / "stage_b_assets" / "T_FM27_RealFaceEye_D.png"
FALLBACK_HAIR_PNG_PATH = ROOT / "downloads" / "stage_b_assets" / "T_FM27_FallbackHair_D.png"
EYE_UV_INDEX = 1  # player FBX UV layers: UVMap(0), EyeUV(1)


def ensure_clean_asset(asset_path: str, asset_class, factory):
    pkg, name = asset_path.rsplit("/", 1)
    if unreal.EditorAssetLibrary.does_asset_exist(asset_path):
        asset = unreal.EditorAssetLibrary.load_asset(asset_path)
        if asset is not None and isinstance(asset, asset_class):
            return asset
    tools = unreal.AssetToolsHelpers.get_asset_tools()
    return tools.create_asset(name, pkg, asset_class, factory)


def reset_material_graph(mat: unreal.Material) -> None:
    mel = unreal.MaterialEditingLibrary
    if hasattr(mel, "delete_all_material_expressions"):
        mel.delete_all_material_expressions(mat)
    for prop in (
        unreal.MaterialProperty.MP_BASE_COLOR,
        unreal.MaterialProperty.MP_METALLIC,
        unreal.MaterialProperty.MP_SPECULAR,
        unreal.MaterialProperty.MP_ROUGHNESS,
        unreal.MaterialProperty.MP_EMISSIVE_COLOR,
        unreal.MaterialProperty.MP_OPACITY,
        unreal.MaterialProperty.MP_OPACITY_MASK,
        unreal.MaterialProperty.MP_NORMAL,
        unreal.MaterialProperty.MP_AMBIENT_OCCLUSION,
        unreal.MaterialProperty.MP_WORLD_POSITION_OFFSET,
        unreal.MaterialProperty.MP_SUBSURFACE_COLOR,
    ):
        mel.disconnect_material_property(mat, prop)
    for opt_name in ("MP_CUSTOM_DATA0", "MP_CLOTH"):
        opt_prop = getattr(unreal.MaterialProperty, opt_name, None)
        if opt_prop is not None:
            mel.disconnect_material_property(mat, opt_prop)


def import_goal_net_mesh() -> unreal.StaticMesh:
    obj_path = GEN_DIR / "SM_GoalNetPanel.obj"
    if not obj_path.exists():
        raise FileNotFoundError(f"Missing {obj_path}; run prepare_stage3c_assets.py first")
    mesh_pkg = "/Game/Gate3/Meshes"
    asset_path = f"{mesh_pkg}/SM_GoalNetPanel"
    task = unreal.AssetImportTask()
    task.filename = str(obj_path)
    task.destination_path = mesh_pkg
    task.destination_name = "SM_GoalNetPanel"
    task.replace_existing = True
    task.automated = True
    task.save = True
    unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])

    mesh = unreal.EditorAssetLibrary.load_asset(asset_path)
    if mesh is None:
        raise RuntimeError(f"Failed importing {asset_path} from {obj_path}")
    try:
        sm_sub = unreal.get_editor_subsystem(unreal.StaticMeshEditorSubsystem)
        ns = mesh.get_editor_property("nanite_settings")
        ns.enabled = False
        if sm_sub is not None and hasattr(sm_sub, "set_nanite_settings"):
            sm_sub.set_nanite_settings(mesh, ns, apply_changes=True)
        else:
            mesh.set_editor_property("nanite_settings", ns)
            mesh.post_edit_change()
    except Exception:
        pass
    bounds = mesh.get_bounds()
    ext = bounds.box_extent
    unreal.log(f"SM_GoalNetPanel bounds extent = ({ext.x:.2f}, {ext.y:.2f}, {ext.z:.2f})")
    if float(ext.x) < 40.0 or float(ext.y) < 40.0 or float(ext.z) > 5.0:
        raise RuntimeError(f"SM_GoalNetPanel orientation mismatch: extent=({ext.x:.2f}, {ext.y:.2f}, {ext.z:.2f})")
    unreal.EditorAssetLibrary.save_asset(asset_path)
    return mesh


def import_generated_static_mesh(obj_filename: str, asset_name: str) -> unreal.StaticMesh:
    """Import a generated OBJ mesh into /Game/Gate3/Meshes with Nanite disabled."""
    obj_path = GEN_DIR / obj_filename
    if not obj_path.exists():
        raise FileNotFoundError(f"Missing {obj_path}; run generate_weather_assets.py first")
    mesh_pkg = "/Game/Gate3/Meshes"
    asset_path = f"{mesh_pkg}/{asset_name}"
    task = unreal.AssetImportTask()
    task.filename = str(obj_path)
    task.destination_path = mesh_pkg
    task.destination_name = asset_name
    task.replace_existing = True
    task.automated = True
    task.save = True
    unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])

    mesh = unreal.EditorAssetLibrary.load_asset(asset_path)
    if mesh is None:
        raise RuntimeError(f"Failed importing {asset_path} from {obj_path}")
    try:
        sm_sub = unreal.get_editor_subsystem(unreal.StaticMeshEditorSubsystem)
        ns = mesh.get_editor_property("nanite_settings")
        ns.enabled = False
        if sm_sub is not None and hasattr(sm_sub, "set_nanite_settings"):
            sm_sub.set_nanite_settings(mesh, ns, apply_changes=True)
        else:
            mesh.set_editor_property("nanite_settings", ns)
            mesh.post_edit_change()
    except Exception:
        pass
    unreal.EditorAssetLibrary.save_asset(asset_path, only_if_is_dirty=False)
    return mesh


def find_ambientcg_file(asset_id: str, suffix: str) -> Path:
    folder = AMBIENTCG_DIR / asset_id
    matches = sorted(folder.glob(f"*{suffix}.png"))
    if not matches:
        raise FileNotFoundError(f"Missing AmbientCG file *{suffix}.png in {folder}")
    return matches[0]


def import_texture(src_path: Path, ue_name: str, kind: str = "color", package: str = TEX_PKG) -> unreal.Texture2D:
    if not src_path.exists():
        raise FileNotFoundError(f"Missing source texture: {src_path}")
    asset_path = f"{package}/{ue_name}"
    task = unreal.AssetImportTask()
    task.filename = str(src_path)
    task.destination_path = package
    task.destination_name = ue_name
    task.replace_existing = True
    task.automated = True
    task.save = True
    unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])

    tex = unreal.EditorAssetLibrary.load_asset(asset_path)
    if tex is None:
        raise RuntimeError(f"Failed importing texture {asset_path} from {src_path}")

    if kind == "normal":
        tex.set_editor_property("srgb", False)
        tex.set_editor_property("compression_settings", unreal.TextureCompressionSettings.TC_NORMALMAP)
    elif kind == "linear":
        tex.set_editor_property("srgb", False)
        tex.set_editor_property("compression_settings", unreal.TextureCompressionSettings.TC_DEFAULT)
    elif kind in ("folds", "folds_tile"):  # four separate channels, so BC7 rather than BC3
        address = unreal.TextureAddress.TA_WRAP if kind == "folds_tile" else unreal.TextureAddress.TA_CLAMP
        tex.set_editor_property("srgb", False)
        tex.set_editor_property("compression_settings", unreal.TextureCompressionSettings.TC_BC7)
        tex.set_editor_property("address_x", address)
        tex.set_editor_property("address_y", address)
    elif kind == "vat":
        tex.set_editor_property("srgb", False)
        tex.set_editor_property("compression_settings", unreal.TextureCompressionSettings.TC_VECTOR_DISPLACEMENTMAP)
        tex.set_editor_property("mip_gen_settings", unreal.TextureMipGenSettings.TMGS_NO_MIPMAPS)
        tex.set_editor_property("filter", unreal.TextureFilter.TF_NEAREST)
        tex.set_editor_property("address_x", unreal.TextureAddress.TA_CLAMP)
        tex.set_editor_property("address_y", unreal.TextureAddress.TA_CLAMP)
    elif kind == "clamp_linear":
        tex.set_editor_property("srgb", False)
        tex.set_editor_property("compression_settings", unreal.TextureCompressionSettings.TC_DEFAULT)
        tex.set_editor_property("address_x", unreal.TextureAddress.TA_CLAMP)
        tex.set_editor_property("address_y", unreal.TextureAddress.TA_CLAMP)
    elif kind == "clamp_color":
        tex.set_editor_property("srgb", True)
        tex.set_editor_property("compression_settings", unreal.TextureCompressionSettings.TC_DEFAULT)
        tex.set_editor_property("address_x", unreal.TextureAddress.TA_CLAMP)
        tex.set_editor_property("address_y", unreal.TextureAddress.TA_CLAMP)
    else:
        tex.set_editor_property("srgb", True)
        tex.set_editor_property("compression_settings", unreal.TextureCompressionSettings.TC_DEFAULT)

    tex.set_editor_property("never_stream", True)
    unreal.EditorAssetLibrary.save_asset(asset_path)
    return tex


def import_eye_texture(png_path: Path = EYE_PAINTED_PNG_PATH, name: str = "T_FM27_EyePainted_D") -> unreal.Texture2D:
    """Import a painted eye texture (sampled from UV channel 1) into TEX_PKG."""
    if not png_path.exists():
        raise FileNotFoundError(f"Missing eye texture {png_path}; required for the eye material {name}")
    asset_path = f"{TEX_PKG}/{name}"
    task = unreal.AssetImportTask()
    task.filename = str(png_path)
    task.destination_path = TEX_PKG
    task.destination_name = name
    task.replace_existing = True
    task.automated = True
    task.save = True
    unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])
    tex = unreal.EditorAssetLibrary.load_asset(asset_path)
    if tex is None:
        raise RuntimeError(f"Failed importing eye texture {asset_path} from {png_path}")
    tex.set_editor_property("srgb", True)
    tex.set_editor_property("compression_settings", unreal.TextureCompressionSettings.TC_DEFAULT)
    tex.set_editor_property("never_stream", True)
    unreal.EditorAssetLibrary.save_asset(asset_path)
    return tex


def import_fallback_hair_texture() -> unreal.Texture2D:
    """Import the 2x2 fallback hair atlas (Short/Medium/Long quadrants) into TEX_PKG."""
    if not FALLBACK_HAIR_PNG_PATH.exists():
        raise FileNotFoundError(f"Missing fallback hair atlas {FALLBACK_HAIR_PNG_PATH}")
    asset_path = f"{TEX_PKG}/T_FM27_FallbackHair_D"
    task = unreal.AssetImportTask()
    task.filename = str(FALLBACK_HAIR_PNG_PATH)
    task.destination_path = TEX_PKG
    task.destination_name = "T_FM27_FallbackHair_D"
    task.replace_existing = True
    task.automated = True
    task.save = True
    unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])
    tex = unreal.EditorAssetLibrary.load_asset(asset_path)
    if tex is None:
        raise RuntimeError(f"Failed importing fallback hair atlas {asset_path} from {FALLBACK_HAIR_PNG_PATH}")
    tex.set_editor_property("srgb", True)
    tex.set_editor_property("compression_settings", unreal.TextureCompressionSettings.TC_DEFAULT)
    tex.set_editor_property("address_x", unreal.TextureAddress.TA_CLAMP)
    tex.set_editor_property("address_y", unreal.TextureAddress.TA_CLAMP)
    tex.set_editor_property("never_stream", True)
    unreal.EditorAssetLibrary.save_asset(asset_path, only_if_is_dirty=False)
    return tex


def import_turf_wear_textures() -> dict[str, unreal.Texture2D]:
    """The two pictures of prepare_turf_wear.py, for build_turf_one_pass.py. They live in the plugin's Content folder, next to M_TurfOnePass."""
    return {
        "turf_wear": import_texture(GEN_DIR / "T_TurfWearMask.png", "T_TurfWearMask", "folds", TURF_WEAR_PKG),
        "turf_dirt": import_texture(GEN_DIR / "T_TurfDirt.png", "T_TurfDirt", "folds_tile", TURF_WEAR_PKG),
    }


def import_all_textures() -> dict[str, unreal.Texture2D]:
    soil_id = "Ground037" if (AMBIENTCG_DIR / "Ground037").exists() else "Ground054"
    return {
        "g1_col": import_texture(find_ambientcg_file("Grass001", "_Color"), "T_Grass001_Color", "color"),
        "g1_nrm": import_texture(find_ambientcg_file("Grass001", "_NormalDX"), "T_Grass001_Normal", "normal"),
        "g1_rgh": import_texture(find_ambientcg_file("Grass001", "_Roughness"), "T_Grass001_Roughness", "linear"),
        "g1_ao": import_texture(find_ambientcg_file("Grass001", "_AmbientOcclusion"), "T_Grass001_AO", "linear"),
        "g4_col": import_texture(find_ambientcg_file("Grass004", "_Color"), "T_Grass004_Color", "color"),
        "g4_nrm": import_texture(find_ambientcg_file("Grass004", "_NormalDX"), "T_Grass004_Normal", "normal"),
        "g4_rgh": import_texture(find_ambientcg_file("Grass004", "_Roughness"), "T_Grass004_Roughness", "linear"),
        "soil_col": import_texture(find_ambientcg_file(soil_id, "_Color"), "T_Soil_Color", "color"),
        "soil_nrm": import_texture(find_ambientcg_file(soil_id, "_NormalDX"), "T_Soil_Normal", "normal"),
        "soil_rgh": import_texture(find_ambientcg_file(soil_id, "_Roughness"), "T_Soil_Roughness", "linear"),
        "lines_mask": import_texture(GEN_DIR / "T_Pitch_LinesMask.png", "T_Pitch_LinesMask", "clamp_linear"),
        "wear_mask": import_texture(GEN_DIR / "T_Pitch_WearMask.png", "T_Pitch_WearMask", "clamp_linear"),
        "ball_col": import_texture(GEN_DIR / "T_MatchBall_Albedo.png", "T_MatchBall_Albedo", "color"),
        "ball_winter_col": import_texture(GEN_DIR / "T_MatchBall_Winter_Albedo.png", "T_MatchBall_Winter_Albedo", "color"),
        "ball_nrm": import_texture(GEN_DIR / "T_MatchBall_Normal.png", "T_MatchBall_Normal", "normal"),
        "num_atlas": import_texture(GEN_DIR / "T_ShirtNumbers_Atlas.png", "T_ShirtNumbers_Atlas", "clamp_linear"),
        "kit_nrm": import_texture(GEN_DIR / "T_KitFabric_Normal.png", "T_KitFabric_Normal", "normal"),
        "fab48_col": import_texture(find_ambientcg_file("Fabric048", "_Color"), "T_Fabric048_Color", "color"),
        "fab36_nrm": import_texture(find_ambientcg_file("Fabric036", "_NormalDX"), "T_Fabric036_Normal", "normal"),
        "fab36_rgh": import_texture(find_ambientcg_file("Fabric036", "_Roughness"), "T_Fabric036_Roughness", "linear"),
        "crowd_col": import_texture(GEN_DIR / "T_StadiumCrowd_Albedo.png", "T_StadiumCrowd_Albedo", "color"),
        "crowd_rgh": import_texture(GEN_DIR / "T_StadiumCrowd_Roughness.png", "T_StadiumCrowd_Roughness", "linear"),
        "adboard_col": import_texture(GEN_DIR / "T_Adboard_Banner.png", "T_Adboard_Banner", "color"),
        "blade_noise": import_texture(GEN_DIR / "T_Turf_BladeNoise.png", "T_Turf_BladeNoise", "linear"),
        "live_wear_default": import_texture(GEN_DIR / "T_Turf_LiveWearDefault.png", "T_Turf_LiveWearDefault", "clamp_linear"),
        # What the grass materials here start with. The plugin puts its own two pictures in their place (UpdateTurfWear), so these
        # materials also work in a project without them.
        "turf_wear": import_texture(GEN_DIR / "T_Pitch_HotspotWear.png", "T_Pitch_HotspotWear", "clamp_linear"),
        "turf_dirt": import_texture(GEN_DIR / "T_Turf_LiveWearDefault.png", "T_Turf_LiveWearDefault", "clamp_linear"),
        "surf_agg": import_texture(GEN_DIR / "T_Surface_Aggregate.png", "T_Surface_Aggregate", "linear"),
        "surf_agg_nrm": import_texture(GEN_DIR / "T_Surface_AggregateNrm.png", "T_Surface_AggregateNrm", "normal"),
        "vat_pos": import_texture(GEN_DIR / "T_Crowd_VAT_Pos.png", "T_Crowd_VAT_Pos", "vat"),
        "vat_nrm": import_texture(GEN_DIR / "T_Crowd_VAT_Nrm.png", "T_Crowd_VAT_Nrm", "vat"),
        "folds_a": import_texture(GEN_DIR / "T_ShirtFolds_A.png", "T_ShirtFolds_A", "folds"),
        "folds_b": import_texture(GEN_DIR / "T_ShirtFolds_B.png", "T_ShirtFolds_B", "folds"),
        "kit_seams": import_texture(GEN_DIR / "T_KitSeams.png", "T_KitSeams", "folds"),
        "kit_knit": import_texture(GEN_DIR / "T_KitKnit.png", "T_KitKnit", "folds_tile"),
        "skin_light": import_texture(GEN_DIR / "T_BodySkin_Light.png", "T_BodySkin_Light", "folds_tile"),
        "skin_dark": import_texture(GEN_DIR / "T_BodySkin_Dark.png", "T_BodySkin_Dark", "folds_tile"),
        "skin_relief": import_texture(GEN_DIR / "T_BodySkin_Normal.png", "T_BodySkin_Normal", "normal"),
        "kit_dirt": import_texture(GEN_DIR / "T_KitDirt.png", "T_KitDirt", "folds_tile", TURF_WEAR_PKG),
        "skin_micro": import_texture(GEN_DIR / "T_SkinMicro_Normal.png", "T_SkinMicro_Normal", "normal"),
        # The bodies' UVs sit one tile to the right (UDIM 1002): clamped, every limb would sample the edge of the map.
        "limb_slopes": import_texture(GEN_DIR / "T_LimbShape_S.png", "T_LimbShape_S", "folds_tile"),
        "limb_masks": import_texture(GEN_DIR / "T_LimbShape_M.png", "T_LimbShape_M", "folds_tile"),
        "def_white": import_texture(GEN_DIR / "T_DefaultWhite_4x4.png", "T_DefaultWhite_4x4", "linear"),
        "def_white_col": import_texture(GEN_DIR / "T_DefaultWhite_4x4.png", "T_DefaultWhiteCol_4x4", "color"),
        "def_flat_nrm": import_texture(GEN_DIR / "T_DefaultFlatNormal_4x4.png", "T_DefaultFlatNormal_4x4", "normal"),
    }


def make_tex_sample(mat, tex: unreal.Texture2D, x: int, y: int, sampler_type, uv_expr=None):
    mel = unreal.MaterialEditingLibrary
    node = mel.create_material_expression(mat, unreal.MaterialExpressionTextureSample, x, y)
    node.set_editor_property("texture", tex)
    node.set_editor_property("sampler_type", sampler_type)
    if uv_expr is not None:
        mel.connect_material_expressions(uv_expr, "", node, "UVs")
    return node


def make_scalar_param(mat, name: str, default_val: float, x: int, y: int):
    mel = unreal.MaterialEditingLibrary
    node = mel.create_material_expression(mat, unreal.MaterialExpressionScalarParameter, x, y)
    node.set_editor_property("parameter_name", name)
    node.set_editor_property("default_value", float(default_val))
    return node


def make_vector_param(mat, name: str, default_rgba: tuple[float, float, float, float], x: int, y: int):
    mel = unreal.MaterialEditingLibrary
    node = mel.create_material_expression(mat, unreal.MaterialExpressionVectorParameter, x, y)
    node.set_editor_property("parameter_name", name)
    r, g, b, a = default_rgba
    node.set_editor_property("default_value", unreal.LinearColor(float(r), float(g), float(b), float(a)))
    return node


def make_custom_node(
    mat,
    x: int,
    y: int,
    output_type,
    input_names: list[str],
    code: str,
    desc: str = "CustomHLSL",
):
    mel = unreal.MaterialEditingLibrary
    node = mel.create_material_expression(mat, unreal.MaterialExpressionCustom, x, y)
    node.set_editor_property("output_type", output_type)
    node.set_editor_property("description", desc)
    inputs = []
    for name in input_names:
        ci = unreal.CustomInput()
        ci.set_editor_property("input_name", name)
        inputs.append(ci)
    node.set_editor_property("inputs", inputs)
    node.set_editor_property("code", code)
    return node


def add_grass_warmth(mat, col_node, x: int, y: int):
    """Raise the red of the green pixels by GrassWarmth (0 = unchanged). White lines, mud and snow are not green and keep their colour."""
    mel = unreal.MaterialEditingLibrary
    node = make_custom_node(
        mat,
        x,
        y,
        unreal.CustomMaterialOutputType.CMOT_FLOAT3,
        ["Col", "Warmth"],
        """
        float green = saturate((Col.g - max(Col.r, Col.b)) / max(Col.g, 0.0001) * 6.0);
        return float3(Col.r * (1.0 + Warmth * green), Col.g, Col.b);
        """,
        "GrassWarmth",
    )
    mel.connect_material_expressions(col_node, "", node, "Col")
    mel.connect_material_expressions(make_scalar_param(mat, "GrassWarmth", 0.0, x - 200, y + 80), "", node, "Warmth")
    return node


def ensure_floodlight_ies_profile() -> unreal.TextureLightProfile:
    IES_FLOODLIGHT_PATH.parent.mkdir(parents=True, exist_ok=True)
    # Deterministic IESNA LM-63-2002 broad symmetric stadium floodlight beam, smooth rolloff 60-80 deg.
    ies_text = "\n".join(
        [
            "IESNA:LM-63-2002",
            "[TEST] FM27 Broadcast Stadium Floodlight",
            "[MANUFAC] FM27 Free Broadcast Rig",
            "TILT=NONE",
            "1 100000 1.0 19 1 1 2 0.8 0.5 0.2",
            "1.0 1.0 6000",
            "0 5 10 15 20 25 30 35 40 45 50 55 60 65 70 75 80 85 90",
            "0",
            "100000 99500 98500 97000 95000 92500 89500 86000 81500 76000 69500 61500 52000 41000 28000 14000 4000 500 0",
            "",
        ]
    )
    IES_FLOODLIGHT_PATH.write_text(ies_text, encoding="ascii")

    asset_path = f"{LIGHT_PKG}/IES_StadiumFloodlight"
    task = unreal.AssetImportTask()
    task.filename = str(IES_FLOODLIGHT_PATH)
    task.destination_path = LIGHT_PKG
    task.destination_name = "IES_StadiumFloodlight"
    task.replace_existing = True
    task.automated = True
    task.save = True
    unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])

    ies = unreal.EditorAssetLibrary.load_asset(asset_path)
    if ies is None or not isinstance(ies, unreal.TextureLightProfile):
        raise RuntimeError(f"Failed importing IES light profile {asset_path} from {IES_FLOODLIGHT_PATH}")
    unreal.EditorAssetLibrary.save_asset(asset_path)
    return ies


def _shared_wrap_sampler_mode() -> unreal.SamplerSourceMode:
    for name in ("SSM_WRAP_WORLD_GROUP_SETTINGS", "WRAP_WORLD_GROUP_SETTINGS"):
        val = getattr(unreal.SamplerSourceMode, name, None)
        if val is not None:
            return val
    return unreal.SamplerSourceMode.cast(1)


def _pitch_wear_env_hlsl(pos_expr: str = "WorldXY") -> str:
    """Clamp hotspot wear strictly inside the playing pitch (goal lines +/-5250, linesman touchlines +/-3500)."""
    return f"""
        float pitchWearEnv = (1.0 - smoothstep(5215.0, 5268.0, abs(({pos_expr}).x)))
                           * (1.0 - smoothstep(3440.0, 3535.0, abs(({pos_expr}).y)));
    """


def _wear_fbm_hlsl(pos_expr: str = "WorldXY") -> str:
    """Analytical broadcast-visible 2-octave breakup noise (240 cm + 68 cm) in [-0.5, +0.5] that never mipmaps flat."""
    return f"""
        float2 _wp1 = ({pos_expr}) / 240.0;
        float2 _wi1 = floor(_wp1); float2 _wf1 = smoothstep(0.0, 1.0, frac(_wp1));
        float _wa1 = frac(sin(dot(_wi1, float2(127.1, 311.7))) * 43758.5453);
        float _wb1 = frac(sin(dot(_wi1 + float2(1.0, 0.0), float2(127.1, 311.7))) * 43758.5453);
        float _wc1 = frac(sin(dot(_wi1 + float2(0.0, 1.0), float2(127.1, 311.7))) * 43758.5453);
        float _wd1 = frac(sin(dot(_wi1 + float2(1.0, 1.0), float2(127.1, 311.7))) * 43758.5453);
        float _wn1 = lerp(lerp(_wa1, _wb1, _wf1.x), lerp(_wc1, _wd1, _wf1.x), _wf1.y);

        float2 _wp2 = float2(({pos_expr}).x * 0.8 + ({pos_expr}).y * 0.6, -({pos_expr}).x * 0.6 + ({pos_expr}).y * 0.8) / 68.0;
        float2 _wi2 = floor(_wp2); float2 _wf2 = smoothstep(0.0, 1.0, frac(_wp2));
        float _wa2 = frac(sin(dot(_wi2, float2(269.5, 183.3))) * 23421.631);
        float _wb2 = frac(sin(dot(_wi2 + float2(1.0, 0.0), float2(269.5, 183.3))) * 23421.631);
        float _wc2 = frac(sin(dot(_wi2 + float2(0.0, 1.0), float2(269.5, 183.3))) * 23421.631);
        float _wd2 = frac(sin(dot(_wi2 + float2(1.0, 1.0), float2(269.5, 183.3))) * 23421.631);
        float _wn2 = lerp(lerp(_wa2, _wb2, _wf2.x), lerp(_wc2, _wd2, _wf2.x), _wf2.y);

        float wearFbm = (_wn1 * 0.62 + _wn2 * 0.38) - 0.5;
    """


def _rain_water_hlsl() -> str:
    """Water in the rain: short waves and the rings of the drops. RainWater is their strength (1 = normal, 0 = the still mirror before).
    waterSlope: the part a pixel can show. waterLost: the rest, as the variance of the slope, for the roughness, so that a lamp in the
    water becomes a soft sheen from far away instead of flickering. SoftWater 1: from the match camera (2.5 cm per pixel and more) no
    single wave is drawn any more. Each one was a white flake there, and a puddle under floodlights looked like foam."""
    waves = ((0.92, 0.39, 26.0, 0.050), (-0.57, 0.82, 19.0, 0.055), (0.21, -0.98, 13.0, 0.060), (-0.88, -0.47, 9.0, 0.060),
             (0.64, 0.77, 6.0, 0.055), (0.98, -0.19, 4.2, 0.050))       # direction, length in cm, slope
    drops = ((17.0, 2.3), (23.0, 1.9), (31.0, 1.6))                      # one drop per square of this many cm, times per second
    return f"""
        float2 waterSlope = float2(0.0, 0.0);
        float waterLost = 0.0;
        float waterFoot = max(length(ddx(WorldXY)), length(ddy(WorldXY)));       // cm per pixel, along its longer side
        float waveNear = lerp(1.0, saturate((2.5 - waterFoot) / 1.5), SoftWater);
        if (RainWater > 0.0 && Masks.x > 0.02) {{
            static const float4 WAVES[6] = {{ {", ".join("float4(%s)" % ", ".join(f"{v:.3f}" for v in w) for w in waves)} }};
            static const float2 DROPS[3] = {{ {", ".join("float2(%.1f, %.1f)" % d for d in drops)} }};
            float rain = saturate(RainRipples);
            float chop = RainWater * lerp(0.25, 1.0, rain);      // after the rain only the wind moves it
            for (int i = 0; i < 6; ++i) {{
                float2 dir = WAVES[i].xy;
                float k = 6.2832 / WAVES[i].z;
                float speed = sqrt(981.0 / k + 73.0 * k);        // of water waves of this length, cm per second
                // Bent across its way and stronger here than there, otherwise open water shows a zigzag pattern.
                float across = dot(WorldXY, float2(-dir.y, dir.x)) * k;
                float along = dot(WorldXY, dir) * k;
                float bend = 2.6 * sin(across * 0.31 + along * 0.13 + i * 2.1 + TimeSec * 0.9) + 1.7 * sin(across * 0.73 - along * 0.21 + i * 4.3 - TimeSec * 1.7);
                float amp = WAVES[i].w * chop * (0.95 + 0.75 * sin(across * 0.17 - along * 0.27 + i * 1.3 + TimeSec * 0.6));
                float keep = saturate(1.5 - 3.0 * waterFoot / WAVES[i].z) * waveNear;
                waterSlope += dir * (amp * keep * cos(along - k * speed * TimeSec + bend));
                // Of a wave that is too far away to draw only its mean strength counts (1.18 = the mean of the bracket above squared). With the
                // strength of the place, the gloss of the water got a grid of pale dots.
                float lost = lerp(amp * amp, 1.18 * WAVES[i].w * WAVES[i].w * chop * chop, 1.0 - waveNear);
                waterLost += 0.5 * lost * (1.0 - keep * keep);
            }}
            float keepRing = saturate(1.5 - 3.0 * waterFoot / 2.9);
            if (rain > 0.01 && keepRing > 0.0) {{
                for (int j = 0; j < 3; ++j) {{
                    float2 g = WorldXY / DROPS[j].x + j * 7.31;
                    float2 id = floor(g);
                    float h = frac(sin(dot(id, float2(127.1, 311.7)) + j * 17.0) * 43758.5453);
                    float t = TimeSec * DROPS[j].y + h * 9.0;
                    float n = fmod(floor(t), 64.0);
                    t = frac(t);
                    float2 where = frac(sin(float2(dot(id, float2(269.5, 183.3)), dot(id, float2(419.2, 371.9))) + n * 2.39) * 19532.417);
                    float2 d = (frac(g) - 0.5 - (where - 0.5) * 0.36) * DROPS[j].x;
                    float r = length(d);
                    float x = r - t * DROPS[j].x * 0.27;
                    float ring = sin(x * 2.2) * exp(-0.35 * x * x) * (1.0 - t) * step(where.x, 0.2 + 0.7 * rain);
                    waterSlope += d / max(r, 0.05) * (ring * 0.42 * RainWater * keepRing);
                }}
            }}
            waterLost += 0.0035 * rain * RainWater * RainWater * (1.0 - keepRing * keepRing);
        }}
        """


def build_broadcast_turf_material(tex: dict[str, unreal.Texture2D], path: str = f"{MAT_PKG}/M_Gate3_BroadcastTurf") -> unreal.Material:
    """The ground under the blades and the water on it. The plugin draws its own copy of it (build_pitch_ground.py)."""
    mel = unreal.MaterialEditingLibrary
    mat = ensure_clean_asset(path, unreal.Material, unreal.MaterialFactoryNew())
    reset_material_graph(mat)
    mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_SUBSURFACE)

    wp = mel.create_material_expression(mat, unreal.MaterialExpressionWorldPosition, -1400, -100)
    cam_vec_ws = mel.create_material_expression(mat, unreal.MaterialExpressionCameraVectorWS, -1400, 380)
    mask_xy = mel.create_material_expression(mat, unreal.MaterialExpressionComponentMask, -1200, -100)
    mask_xy.set_editor_property("r", True)
    mask_xy.set_editor_property("g", True)
    mask_xy.set_editor_property("b", False)
    mask_xy.set_editor_property("a", False)
    mel.connect_material_expressions(wp, "", mask_xy, "")

    uv_micro = mel.create_material_expression(mat, unreal.MaterialExpressionDivide, -1000, -320)
    uv_micro.set_editor_property("const_b", 240.0)
    wandering_xy = make_wandering_xy(mat, mask_xy, -1180, -400)
    mel.connect_material_expressions(wandering_xy, "", uv_micro, "A")

    uv_blade = mel.create_material_expression(mat, unreal.MaterialExpressionDivide, -1000, -480)
    uv_blade.set_editor_property("const_b", 55.0)
    mel.connect_material_expressions(wandering_xy, "", uv_blade, "A")

    uv_macro = mel.create_material_expression(mat, unreal.MaterialExpressionDivide, -1000, -140)
    uv_macro.set_editor_property("const_b", 1350.0)
    mel.connect_material_expressions(mask_xy, "", uv_macro, "A")

    uv_soil = mel.create_material_expression(mat, unreal.MaterialExpressionDivide, -1000, 40)
    uv_soil.set_editor_property("const_b", 260.0)
    mel.connect_material_expressions(mask_xy, "", uv_soil, "A")

    uv_pitch = make_custom_node(
        mat,
        -1000,
        220,
        unreal.CustomMaterialOutputType.CMOT_FLOAT2,
        ["WorldXY"],
        "return clamp((WorldXY + float2(5300.0, 3950.0)) / float2(10600.0, 7900.0), 0.0005, 0.9995);",
        "PitchNormalizedUV",
    )
    mel.connect_material_expressions(mask_xy, "", uv_pitch, "WorldXY")

    st_col = unreal.MaterialSamplerType.SAMPLERTYPE_COLOR
    st_nrm = unreal.MaterialSamplerType.SAMPLERTYPE_NORMAL
    st_lin = unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR

    s_g1_col = make_tex_sample(mat, tex["g1_col"], -720, -480, st_col, uv_micro)
    s_g1_nrm = make_tex_sample(mat, tex["g1_nrm"], -720, -300, st_nrm, uv_micro)
    s_g1_micro_nrm = make_tex_sample(mat, tex["g1_nrm"], -720, -660, st_nrm, uv_blade)
    s_g1_rgh = make_tex_sample(mat, tex["g1_rgh"], -720, -120, st_lin, uv_micro)
    s_g1_ao = make_tex_sample(mat, tex["g1_ao"], -720, 60, st_lin, uv_micro)

    s_g4_col = make_tex_sample(mat, tex["g4_col"], -720, 240, st_col, uv_macro)
    s_g4_nrm = make_tex_sample(mat, tex["g4_nrm"], -720, 420, st_nrm, uv_macro)
    s_g4_rgh = make_tex_sample(mat, tex["g4_rgh"], -720, 600, st_lin, uv_macro)

    s_soil_col = make_tex_sample(mat, tex["soil_col"], -440, -420, st_col, uv_soil)
    s_soil_nrm = make_tex_sample(mat, tex["soil_nrm"], -440, -240, st_nrm, uv_soil)
    s_soil_rgh = make_tex_sample(mat, tex["soil_rgh"], -440, -60, st_lin, uv_soil)

    s_wear, s_wear_mask, s_patch, p_shift = make_wear_here(mat, tex, mask_xy, uv_pitch, -440, 140)
    s_dirt = make_dirt(mat, tex, mask_xy, s_patch, p_shift, -440, 1400)
    live_wear = make_live_wear(mat, tex, uv_pitch, -440, 280, s_dirt)
    s_blade_n = make_tex_sample(mat, tex["blade_noise"], -440, 400, st_lin, uv_blade)
    s_blade_n.set_editor_property("sampler_source", _shared_wrap_sampler_mode())

    uv_agg = mel.create_material_expression(mat, unreal.MaterialExpressionDivide, -940, 620)
    uv_agg.set_editor_property("const_b", 54.0)
    mel.connect_material_expressions(mask_xy, "", uv_agg, "A")
    s_agg = make_tex_sample(mat, tex["surf_agg"], -440, 1120, st_lin, uv_agg)
    s_agg.set_editor_property("sampler_source", _shared_wrap_sampler_mode())
    s_agg_nrm = make_tex_sample(mat, tex["surf_agg_nrm"], -440, 1260, st_nrm, uv_agg)
    s_agg_nrm.set_editor_property("sampler_source", _shared_wrap_sampler_mode())

    p_wet = mel.create_material_expression(mat, unreal.MaterialExpressionScalarParameter, -440, 520)
    p_wet.set_editor_property("parameter_name", "WetnessStrength")
    p_wet.set_editor_property("default_value", 0.0)

    p_pat = mel.create_material_expression(mat, unreal.MaterialExpressionScalarParameter, -440, 620)
    p_pat.set_editor_property("parameter_name", "PitchPattern")
    p_pat.set_editor_property("default_value", 0.0)

    p_desat = mel.create_material_expression(mat, unreal.MaterialExpressionScalarParameter, -440, 720)
    p_desat.set_editor_property("parameter_name", "TurfDesaturation")
    p_desat.set_editor_property("default_value", 0.14)

    p_bright = mel.create_material_expression(mat, unreal.MaterialExpressionScalarParameter, -440, 820)
    p_bright.set_editor_property("parameter_name", "TurfBrightness")
    p_bright.set_editor_property("default_value", 1.0)

    p_snow = mel.create_material_expression(mat, unreal.MaterialExpressionScalarParameter, -440, 920)
    p_snow.set_editor_property("parameter_name", "SnowCoverage")
    p_snow.set_editor_property("default_value", 0.0)

    p_ripples = mel.create_material_expression(mat, unreal.MaterialExpressionScalarParameter, -440, 1020)
    p_ripples.set_editor_property("parameter_name", "RainRipples")
    p_ripples.set_editor_property("default_value", 0.0)

    p_cond = make_scalar_param(mat, "PitchCondition", 0.95, -240, 920)
    p_surf = make_scalar_param(mat, "PitchSurfaceType", 1.0, -240, 1020)
    p_tuft = make_scalar_param(mat, "TuftAmount", TUFT_AMOUNT, -240, 1120)
    p_water = make_scalar_param(mat, "RainWater", 1.0, -240, 1220)

    n_time = mel.create_material_expression(mat, unreal.MaterialExpressionTime, -1400, 520)

    hlsl_inputs = [
        "WorldXY",
        "CamVecWS",
        "G1Col",
        "G1Nrm",
        "G1MicroNrm",
        "G1Rgh",
        "G1AO",
        "G4Col",
        "G4Nrm",
        "G4Rgh",
        "SoilCol",
        "SoilNrm",
        "SoilRgh",
        "WearRGB",
        "Wetness",
        "Pattern",
        "PitchCond",
        "SurfType",
    ]
    col_inputs = hlsl_inputs + ["WearA", "SurfAggRGB", "SurfAggA", "TurfDesat", "TurfBright", "SnowCov", "Masks", "LiveWearA", "BladeNoise",
                                "TuftAmount", "Dirt", "TurfDrift", "RainWater", "Spots"]
    rgh_inputs = hlsl_inputs + ["SurfAggA", "Masks", "LiveWearA", "Dirt", "TimeSec", "RainRipples", "RainWater", "SoftWater"]
    nrm_inputs = hlsl_inputs + ["SurfAggNrm", "Masks", "TimeSec", "RainRipples", "LiveWearA", "RainWater", "SoftWater"]

    turf_masks = make_custom_node(
        mat,
        -120,
        -480,
        unreal.CustomMaterialOutputType.CMOT_FLOAT4,
        ["WorldXY", "G1Col", "WearRGB", "Wetness", "SnowCov", "PitchCond", "SurfType", "SnowAround"],
        """
        float insidePitch = step(-5250.0, WorldXY.x) * step(WorldXY.x, 5250.0) * step(-3400.0, WorldXY.y) * step(WorldXY.y, 3400.0);
        // 3-octave rotated 2D hash fBm noise (organic puddles, zero zebra stripes)
        float2 p1 = WorldXY / 680.0;
        float2 i1 = floor(p1); float2 f1 = smoothstep(0.0, 1.0, frac(p1));
        float a1 = frac(sin(dot(i1, float2(127.1, 311.7))) * 43758.5453);
        float b1 = frac(sin(dot(i1 + float2(1.0, 0.0), float2(127.1, 311.7))) * 43758.5453);
        float c1 = frac(sin(dot(i1 + float2(0.0, 1.0), float2(127.1, 311.7))) * 43758.5453);
        float d1 = frac(sin(dot(i1 + float2(1.0, 1.0), float2(127.1, 311.7))) * 43758.5453);
        float n1 = lerp(lerp(a1, b1, f1.x), lerp(c1, d1, f1.x), f1.y);

        float2 p2 = float2(WorldXY.x * 0.8 + WorldXY.y * 0.6, -WorldXY.x * 0.6 + WorldXY.y * 0.8) / 210.0;
        float2 i2 = floor(p2); float2 f2 = smoothstep(0.0, 1.0, frac(p2));
        float a2 = frac(sin(dot(i2, float2(269.5, 183.3))) * 23421.631);
        float b2 = frac(sin(dot(i2 + float2(1.0, 0.0), float2(269.5, 183.3))) * 23421.631);
        float c2 = frac(sin(dot(i2 + float2(0.0, 1.0), float2(269.5, 183.3))) * 23421.631);
        float d2 = frac(sin(dot(i2 + float2(1.0, 1.0), float2(269.5, 183.3))) * 23421.631);
        float n2 = lerp(lerp(a2, b2, f2.x), lerp(c2, d2, f2.x), f2.y);

        float2 p3 = (WorldXY + float2(-41.0, 312.0)) / 52.0;
        float2 i3 = floor(p3); float2 f3 = smoothstep(0.0, 1.0, frac(p3));
        float a3 = frac(sin(dot(i3, float2(419.2, 371.9))) * 19532.417);
        float b3 = frac(sin(dot(i3 + float2(1.0, 0.0), float2(419.2, 371.9))) * 19532.417);
        float c3 = frac(sin(dot(i3 + float2(0.0, 1.0), float2(419.2, 371.9))) * 19532.417);
        float d3 = frac(sin(dot(i3 + float2(1.0, 1.0), float2(419.2, 371.9))) * 19532.417);
        float n3 = lerp(lerp(a3, b3, f3.x), lerp(c3, d3, f3.x), f3.y);

        float fbm = n1 * 0.56 + n2 * 0.30 + n3 * 0.14;
        float wearSev = 1.0 - saturate(PitchCond);
        float isSynth = step(1.5, SurfType) * step(SurfType, 3.5);
        float isNonGrass = step(3.5, SurfType) * step(SurfType, 7.5);
        // Worn muddy depressions & non-grass pitches pool slightly more rain water; synthetic drains better
        float puddleBias = lerp(wearSev * WearRGB.r * insidePitch * 0.16, -0.08, isSynth) + isNonGrass * 0.06;
        float puddleField = saturate(fbm * 0.72 + WearRGB.b * 0.36 + puddleBias);
        float puddleMask = smoothstep(0.64, 0.82, puddleField) * smoothstep(0.30, 0.90, saturate(Wetness));

        float bladeTip = saturate(G1Col.g * 1.9 + WearRGB.r * 0.35);
        """ + _snow_hlsl("WorldXY", "sqrt(length(ddx(WorldXY)) * length(ddy(WorldXY)))") + """
        return float4(puddleMask, snowLie, snowDust, snowRaw);
        """,
        "BroadcastTurfMasks",
    )

    turf_col = make_custom_node(
        mat,
        80,
        -220,
        unreal.CustomMaterialOutputType.CMOT_FLOAT3,
        col_inputs,
        f"""
        float inside = step(-5300.0, WorldXY.x) * step(WorldXY.x, 5300.0) * step(-3950.0, WorldXY.y) * step(WorldXY.y, 3950.0);
        float insidePitch = step(-5250.0, WorldXY.x) * step(WorldXY.x, 5250.0) * step(-3400.0, WorldXY.y) * step(WorldXY.y, 3400.0);
        {_pitch_wear_env_hlsl("WorldXY")}
        {_wear_fbm_hlsl("WorldXY")}

        float is3G = step(1.5, SurfType) * step(SurfType, 2.5);
        float is4G = step(2.5, SurfType) * step(SurfType, 3.5);
        float isMixDirt = step(3.5, SurfType) * step(SurfType, 4.5);
        float isGravel = step(4.5, SurfType) * step(SurfType, 5.5);
        float isClay = step(5.5, SurfType) * step(SurfType, 6.5);
        float isSand = step(6.5, SurfType) * step(SurfType, 7.5);
        float isHybrid = step(7.5, SurfType);
        float isNonGrass = saturate(isMixDirt + isGravel + isClay + isSand);

        float wearSev = 1.0 - saturate(PitchCond);
        float effSev = wearSev * lerp(1.0, 0.34, isHybrid);
        float breakNoise = wearFbm * 0.62 + (BladeNoise.r - 0.5) * 0.24 + (BladeNoise.g - 0.5) * 0.18;

        float macroMix = lerp(0.48, 0.80, WearRGB.g);
        float3 baseGrass = lerp(G1Col.rgb, G4Col.rgb, macroMix);
        float lum = max(dot(baseGrass, float3(0.299, 0.587, 0.114)), 0.08);
        float lumGain = clamp(lum / 0.14, 0.70, 1.30);
        float3 hueTint = clamp(baseGrass / lum, 0.78, 1.24);
        float3 natGrass = float3(0.056, 0.104, 0.013) * lerp(1.0, lumGain, 0.65) * lerp(float3(1.0, 1.0, 1.0), hueTint, 0.42);
        natGrass *= lerp(0.92, 1.06, WearRGB.g);
        // Hybrid is slightly richer/deeper; 3G is cooler emerald with black rubber crumb bed; 4G is teal-green carpet
        baseGrass = lerp(natGrass, natGrass * float3(0.92, 1.05, 0.96), isHybrid);
        baseGrass = lerp(baseGrass, float3(0.024, 0.098, 0.027) * lerp(0.94, 1.06, SurfAggRGB.g), is3G);
        baseGrass = lerp(baseGrass, float3(0.020, 0.094, 0.042) * lerp(0.95, 1.05, SurfAggRGB.g), is4G);

        {_mowing_stripe_hlsl("WorldXY", dirt=True)}
        float2 camXY = CamVecWS.xy;
        float camLen = max(length(camXY), 1e-4);
        float viewDotMow = dot(camXY / camLen, mowDir);
        float grazing = pow(1.0 - saturate(abs(CamVecWS.z)), 2.5);
        {TIRED_HLSL}
        {_stripe_gain_hlsl("lerp(0.19, 0.07, is3G) * (1.0 - is4G * 0.75)")}
        baseGrass *= lerp(1.0, stripeGain, insidePitch + (1.0 - insidePitch) * 0.40);
        baseGrass += grazing * 0.008 * float3(0.40, 0.50, 0.24) * (1.0 - is4G * 0.5);
        baseGrass *= 1.0 + 0.16 * wearFbm;
        {_tufts_hlsl("WorldXY")}
        baseGrass *= tuftGain;
        {_drift_hlsl("WorldXY")}
        baseGrass *= driftGain;

        // 7-tier hotspot wear progression for Grass & Hybrid (wide organic multi-scale breakup, zero contour rings)
        float yellowAmt = saturate(smoothstep(0.14, 0.88, effSev * 1.05 + WearRGB.g * 0.42 + wearFbm * 0.24 - 0.34)) * {POOR_PITCH} * pitchWearEnv;
        baseGrass = lerp(baseGrass, float3(0.076, 0.068, 0.024) * lerp(0.88, 1.14, SurfAggRGB.g), yellowAmt * 0.58 * (1.0 - is3G - is4G));
        {_tired_grass_hlsl("baseGrass")}

        float baldThresh = {BALD_THRESH};
        float hotspotBald = smoothstep(baldThresh - 0.26, baldThresh + 0.30, WearRGB.r + breakNoise * 0.46) * pitchWearEnv;
        float liveWearScale = lerp(1.05, 0.42, isHybrid);
        float mudWear = saturate(max(hotspotBald, {LIVE_BARE} * liveWearScale + breakNoise * 0.22 * step(0.08, {LIVE_BARE})));
        mudWear = max(mudWear, thinSoil) * (1.0 - is3G - is4G);

        // 3G black SBR rubber crumb infill bed + displaced infill wear; 4G matted pale carpet traffic wear (NEVER mud!)
        float synthTraffic = saturate((WearRGB.r * wearSev * 0.95 + LiveWearA * 0.55) * pitchWearEnv);
        float crumbGranule = smoothstep(0.32, 0.66, SurfAggRGB.b + (frac(sin(dot(floor(WorldXY * 0.55), float2(41.3, 289.1))) * 43758.5) - 0.5) * 0.32);
        float crumbMask = saturate(max(SurfAggRGB.b * 1.45, crumbGranule * 0.75) * (1.0 + synthTraffic * 0.85));
        float3 g3Base = lerp(baseGrass * 0.82, float3(0.008, 0.009, 0.011), crumbMask * 0.92 * is3G);
        g3Base = lerp(g3Base, float3(0.036, 0.052, 0.030), synthTraffic * 0.32 * is3G);
        float3 g4Base = lerp(baseGrass, float3(0.038, 0.106, 0.056), synthTraffic * 0.36 * is4G);
        baseGrass = lerp(lerp(baseGrass, g3Base, is3G), g4Base, is4G);

        // The same mud in the ground, the layers and the near blades
        {_mud_rag_hlsl("mudWear")}
        float3 soilLoam = mudCol;
        float rootOcclusion = lerp(0.46, 0.92, max(mudWear * 0.85, max(Masks.x * 0.82, is4G * 0.65)));
        float3 turf = lerp(baseGrass * rootOcclusion, soilLoam, mudRag);

        // Non-grass surfaces (4=GravelClaySand, 5=Gravel, 6=Clay, 7=Sand) with multi-scale broadcast texture + drag-mat bands
        float2 _m1p = WorldXY / 1750.0;
        float2 _m1i = floor(_m1p); float2 _m1f = smoothstep(0.0, 1.0, frac(_m1p));
        float _m1n = lerp(
            lerp(frac(sin(dot(_m1i, float2(127.1, 311.7))) * 43758.5), frac(sin(dot(_m1i + float2(1.0, 0.0), float2(127.1, 311.7))) * 43758.5), _m1f.x),
            lerp(frac(sin(dot(_m1i + float2(0.0, 1.0), float2(127.1, 311.7))) * 43758.5), frac(sin(dot(_m1i + float2(1.0, 1.0), float2(127.1, 311.7))) * 43758.5), _m1f.x),
            _m1f.y);
        float2 _m2p = float2(WorldXY.x * 0.7 + WorldXY.y * 0.7, -WorldXY.x * 0.7 + WorldXY.y * 0.7) / 520.0;
        float2 _m2i = floor(_m2p); float2 _m2f = smoothstep(0.0, 1.0, frac(_m2p));
        float _m2n = lerp(
            lerp(frac(sin(dot(_m2i, float2(269.5, 183.3))) * 23421.6), frac(sin(dot(_m2i + float2(1.0, 0.0), float2(269.5, 183.3))) * 23421.6), _m2f.x),
            lerp(frac(sin(dot(_m2i + float2(0.0, 1.0), float2(269.5, 183.3))) * 23421.6), frac(sin(dot(_m2i + float2(1.0, 1.0), float2(269.5, 183.3))) * 23421.6), _m2f.x),
            _m2f.y);
        float ngMacro = (_m1n * 0.52 + _m2n * 0.30 + (0.5 + wearFbm) * 0.18);
        // Subtle 3.4 m longitudinal grooming drag-mat sweeps on Clay/Gravel/Mixed, soft wind-drifted ripples on Sand
        float dragSweep = sin(WorldXY.y / 54.0 + (_m2n - 0.5) * 1.4) * 0.036 + sin(WorldXY.x / 180.0 + _m1n * 2.5) * 0.022;
        float sandRipple = sin((WorldXY.x * 0.6 + WorldXY.y * 0.8) / 28.0 + _m2n * 3.8) * 0.048;
        float groomMod = 1.0 + lerp(dragSweep, sandRipple, isSand) * insidePitch;

        float grain = lerp(0.80, 1.20, SurfAggRGB.r * 0.55 + SurfAggRGB.g * 0.45);
        float macroTone = lerp(0.76, 1.22, ngMacro * 0.72 + WearA * 0.28) * groomMod;
        float ngWear = saturate((WearRGB.r * (0.42 + 0.72 * wearSev) + wearFbm * 0.24 * step(0.10, WearRGB.r) + LiveWearA * 0.95) * pitchWearEnv);
        float3 cMixDirt = lerp(float3(0.175, 0.114, 0.062), float3(0.095, 0.060, 0.032), ngWear * 0.82);
        float3 cGravel  = lerp(float3(0.125, 0.122, 0.116), float3(0.088, 0.086, 0.082), ngWear * 0.65);
        cGravel = lerp(cGravel, float3(0.178, 0.172, 0.162), smoothstep(0.60, 0.88, _m2n) * 0.45);
        float3 cClay    = lerp(float3(0.212, 0.096, 0.068), float3(0.138, 0.060, 0.042), ngWear * 0.72);
        cClay = lerp(cClay, float3(0.268, 0.145, 0.112), smoothstep(0.58, 0.88, _m2n) * 0.36);
        float3 cSand    = lerp(float3(0.248, 0.184, 0.104), float3(0.168, 0.118, 0.062), ngWear * 0.72);
        float3 ngCol = (cMixDirt * isMixDirt + cGravel * isGravel + cClay * isClay + cSand * isSand) * grain * macroTone;
        ngCol = lerp(ngCol, ngCol * 0.58, saturate(LiveWearA * 0.90) * insidePitch);
        turf = lerp(turf, ngCol, isNonGrass);

        // Wet darkening (non-grass darkens noticeably more when damp, puddles stay reflective instead of black tar)
        float wetDark = lerp(0.22, 0.44, isNonGrass);
        turf *= (1.0 - wetDark * saturate(Wetness) - 0.06 * Masks.x - 0.22 * mudRag * saturate(Wetness));
        turf = lerp(turf, float3(0.032, 0.037, 0.016), 0.80 * Masks.x * saturate(RainWater) * (1.0 - isNonGrass) * (1.0 - mudRag));      // soaked ground, in the shade of the blades around it. Mud keeps its colour
        float turfLum = dot(turf, float3(0.299, 0.587, 0.114));
        turf = lerp(turf, float3(turfLum, turfLum, turfLum), saturate(TurfDesat) * (1.0 - isNonGrass * 0.65)) * TurfBright;

        // Under blades this is the bottom of the gaps, without them (gravel, clay, sand) it is the surface the snow lies on.
        {_snow_on_blades_hlsl("turf", "lerp(0.12, 0.34, max(isNonGrass, is4G))", "0.5", "0.0")}
        float snowFoot = sqrt(length(ddx(WorldXY)) * length(ddy(WorldXY)));
        [branch] if (SnowCov > 0.002 && Masks.w > 1.2) {{
            {_snow_lumps_hlsl("WorldXY", "snowFoot", "SnowCov")}
            turf = lerp(turf, {SNOW_WHITE.format("lumpShade")}, smoothstep(1.2, 2.0, Masks.w));
        }}

        // FIFA chalk / lime lines (organic blade-perturbed on grass, sharp lime powder scuffed by wear on non-grass)
        float2 p = WorldXY;
        float2 ap = abs(p);
        float aa = max(1.8, length(fwidth(p)) * 0.85);
        float hw = lerp(5.0, 6.2, isNonGrass) + lerp((BladeNoise.r - 0.5) * 3.4, (SurfAggRGB.r - 0.5) * 1.4, isNonGrass);
        float d = 1e6;
        if (ap.x <= 5257.0 && ap.y <= 3407.0) {{
            d = min(d, min(abs(ap.x - 5250.0), abs(ap.y - 3400.0)));
        }}
        if (ap.y <= 3406.0) d = min(d, abs(p.x));
        d = min(d, abs(length(p) - 915.0));
        d = min(d, max(length(p) - lerp(18.0, 7.0, Spots), 0.0));      // half the width of the line comes on top: 24 cm across, as in match photos
        float2 q = float2(5250.0 - ap.x, ap.y);
        if (q.x >= -6.0 && q.x <= 1656.0 && q.y <= 2022.0) {{
            d = min(d, min(abs(q.x - 1650.0), abs(q.y - 2016.0)));
        }}
        if (q.x >= -6.0 && q.x <= 556.0 && q.y <= 922.0) {{
            d = min(d, min(abs(q.x - 550.0), abs(q.y - 916.0)));
        }}
        d = min(d, max(length(q - float2(1100.0, 0.0)) - lerp(14.0, 7.0, Spots), 0.0));
        if (q.x > 1650.0) {{
            d = min(d, abs(length(q - float2(1100.0, 0.0)) - 915.0));
        }}
        float2 cCorner = float2(5250.0, 3400.0) - ap;
        if (cCorner.x >= 0.0 && cCorner.y >= 0.0) {{
            d = min(d, abs(length(cCorner) - 100.0));
        }}
        float lineScuff = lerp(mudWear * 0.65, ngWear * 0.45, isNonGrass);
        float snowLines = saturate(SnowCov * 10.0);     // in snow the lines are swept and painted orange
        float chalkMask = (1.0 - smoothstep(hw - aa, hw + aa, d)) * insidePitch * (1.0 - lineScuff) * (1.0 - Masks.x * 0.45);
        float3 chalkCol = lerp(lerp(float3(0.48, 0.50, 0.46), float3(0.86, 0.85, 0.81), isNonGrass), float3(0.88, 0.40, 0.08), snowLines);
        chalkMask *= lerp(saturate(0.80 + 0.45 * wearFbm), 1.0, max(isNonGrass, snowLines));
        chalkMask *= 1.0 - 0.88 * {LIVE_BARE};      // the slide took the paint with the grass
        return lerp(turf, chalkCol, chalkMask * lerp(0.74, 0.94, isNonGrass));
        """,
        "BroadcastTurfBaseColor",
    )

    turf_rgh = make_custom_node(
        mat,
        80,
        40,
        unreal.CustomMaterialOutputType.CMOT_FLOAT1,
        rgh_inputs,
        f"""
        float inside = step(-5300.0, WorldXY.x) * step(WorldXY.x, 5300.0) * step(-3950.0, WorldXY.y) * step(WorldXY.y, 3950.0);
        float is3G = step(1.5, SurfType) * step(SurfType, 2.5);
        float is4G = step(2.5, SurfType) * step(SurfType, 3.5);
        float isNonGrass = step(3.5, SurfType) * step(SurfType, 7.5);
        float isHybrid = step(7.5, SurfType);
        float wearSev = 1.0 - saturate(PitchCond);
        float effSev = wearSev * lerp(1.0, 0.34, isHybrid);

        float macroMix = lerp(0.48, 0.80, WearRGB.g);
        float rgh = lerp(G1Rgh.r, G4Rgh.r, macroMix);
        rgh = lerp(0.64, 0.88, rgh);

        {_mowing_stripe_hlsl("WorldXY", dirt=True)}
        float2 camXY = CamVecWS.xy;
        float camLen = max(length(camXY), 1e-4);
        float viewDotMow = dot(camXY / camLen, mowDir);
        float grazing = pow(1.0 - saturate(abs(CamVecWS.z)), 2.5);

        rgh = clamp(rgh + 0.06 + 0.04 * viewDotMow - 0.03 * grazing, 0.55, 0.96);

        float baldThresh = {BALD_THRESH};
        float wearAmt = saturate(max(smoothstep(baldThresh - 0.26, baldThresh + 0.30, WearRGB.r) * inside, {LIVE_BARE} * 0.85)) * (1.0 - is3G - is4G);
        rgh = lerp(rgh, lerp(0.76, 0.95, SoilRgh.r), wearAmt);

        // 4G matted carpet gets slightly glossier in traffic zones; non-grass mineral aggregate is matte when dry
        float synthTraffic = saturate((WearRGB.r * wearSev + LiveWearA * 0.5) * inside);
        rgh = lerp(rgh, lerp(0.62, 0.46, synthTraffic), is4G);
        rgh = lerp(rgh, clamp(0.84 + (SurfAggA - 0.5) * 0.16, 0.72, 0.96), isNonGrass);

        float wetBaseRgh = lerp(0.44, 0.28, isNonGrass);
        float wetRgh = lerp(lerp(rgh, wetBaseRgh, saturate(Wetness) * 0.78), lerp(0.025, 0.34, wearAmt * (1.0 - isNonGrass)), Masks.x * 0.98);      // clear water on grass, muddy water on soil
        // Wet mud has a dull sheen in patches. Any glossier and the floodlights turn it white.
        float mudWetPatch = wearAmt * saturate(Wetness) * smoothstep(-0.4, 1.0, -Dirt.x - 0.3 * Dirt.y);
        wetRgh = lerp(wetRgh, 0.34, mudWetPatch * 0.92);
        // Freshly torn soil is crumbly. With the sheen of old mud it was paler in rain than when dry.
        wetRgh = lerp(wetRgh, 0.80, {LIVE_BARE} * saturate(Wetness) * 0.8);
        {_rain_water_hlsl()}
        if (RainWater > 0.0) {{
            // Roughness 0.06 for the water between the waves. Beckmann's m squared is the variance of the slope.
            wetRgh = lerp(wetRgh, max(wetRgh, pow(0.000013 + waterLost, 0.25)), Masks.x);
        }}
        return lerp(wetRgh, 0.72, Masks.y * 0.85);
        """,
        "BroadcastTurfRoughness",
    )

    turf_nrm = make_custom_node(
        mat,
        80,
        280,
        unreal.CustomMaterialOutputType.CMOT_FLOAT3,
        nrm_inputs,
        """
        float inside = step(-5300.0, WorldXY.x) * step(WorldXY.x, 5300.0) * step(-3950.0, WorldXY.y) * step(WorldXY.y, 3950.0);
        float isNonGrass = step(3.5, SurfType) * step(SurfType, 7.5);
        float isHybrid = step(7.5, SurfType);
        float isSynth = step(1.5, SurfType) * step(SurfType, 3.5);
        float effSev = (1.0 - saturate(PitchCond)) * lerp(1.0, 0.34, isHybrid);
        """ + f"float baldThresh = {BALD_THRESH};" + """

        float3 gBase = lerp(G1Nrm.xyz, G4Nrm.xyz, 0.35);
        float3 gNrm = normalize(gBase + float3(G1MicroNrm.xy * 0.55, 0.0));
        float wearAmt = saturate(max(smoothstep(baldThresh - 0.26, baldThresh + 0.30, WearRGB.r) * inside, """ + LIVE_BARE + """ * 0.80)) * (1.0 - isSynth);
        float3 baseNrm = normalize(lerp(gNrm, SoilNrm.xyz, wearAmt));
        float3 aggNrm = normalize(lerp(SurfAggNrm.xyz, SoilNrm.xyz, 0.25));
        baseNrm = normalize(lerp(baseNrm, aggNrm, isNonGrass));

        // Animated expanding raindrop ripples inside puddles (independent per-cell radial directions, flat water mirror)
        float2 rip = float2(0.0, 0.0);
        """ + _rain_water_hlsl() + """
        if (RainWater > 0.0) {
            rip = waterSlope * Masks.x;
        } else if (RainRipples > 0.01 && Masks.x > 0.02) {
            float2 g1 = WorldXY / 44.0;
            float2 c1 = floor(g1);
            float h1 = frac(sin(dot(c1, float2(12.9898, 78.233))) * 43758.5453);
            float t1 = frac(TimeSec * 1.45 + h1);
            float2 d1 = frac(g1) - float2(0.30 + 0.40 * h1, 0.30 + 0.40 * frac(h1 * 17.3));
            float r1 = length(d1);
            float ring1 = sin((r1 - t1 * 0.48) * 18.0) * exp(-abs(r1 - t1 * 0.48) * 10.0) * (1.0 - t1) * step(0.55, h1);
            float2 dir1 = d1 / max(r1, 1e-4);

            float2 g2 = (WorldXY + 21.0) / 62.0;
            float2 c2 = floor(g2);
            float h2 = frac(sin(dot(c2, float2(39.346, 11.135))) * 31415.926);
            float t2 = frac(TimeSec * 1.25 + h2);
            float2 d2 = frac(g2) - float2(0.30 + 0.40 * h2, 0.30 + 0.40 * frac(h2 * 13.7));
            float r2 = length(d2);
            float ring2 = sin((r2 - t2 * 0.48) * 16.0) * exp(-abs(r2 - t2 * 0.48) * 10.0) * (1.0 - t2) * step(0.55, h2);
            float2 dir2 = d2 / max(r2, 1e-4);

            rip = (dir1 * ring1 + dir2 * ring2 * 0.8) * Masks.x * saturate(RainRipples) * 0.10;
        }
        float3 puddleNrm = normalize(lerp(baseNrm, float3(0.0, 0.0, 1.0), Masks.x * 0.99) + float3(rip, 0.0));
        float3 ownNrm = normalize(lerp(puddleNrm, baseNrm, Masks.y));
        float2 snowStepX = ddx(WorldXY), snowStepY = ddy(WorldXY);
        [branch] if (Masks.w > 1.2) {       // deep snow outside the lines, the same lumps as on the floor of the stadium
            """ + TUFT_NOISE_HLSL + """
            float snowFoot = sqrt(length(snowStepX) * length(snowStepY));
            """ + _snow_lumps_hlsl("WorldXY", "snowFoot", "1.0") + """
            ownNrm = normalize(lerp(ownNrm, float3(-lumpSlope, 1.0), smoothstep(1.2, 2.0, Masks.w)));
        }
        return ownNrm;
        """,
        "BroadcastTurfNormal",
    )

    mel.connect_material_expressions(mask_xy, "", turf_masks, "WorldXY")
    mel.connect_material_expressions(s_g1_col, "RGB", turf_masks, "G1Col")
    mel.connect_material_expressions(s_wear, "", turf_masks, "WearRGB")
    mel.connect_material_expressions(p_wet, "", turf_masks, "Wetness")
    mel.connect_material_expressions(p_snow, "", turf_masks, "SnowCov")
    mel.connect_material_expressions(make_scalar_param(mat, "SnowAround", 1.0, -440, 1120), "", turf_masks, "SnowAround")
    mel.connect_material_expressions(p_cond, "", turf_masks, "PitchCond")
    mel.connect_material_expressions(p_surf, "", turf_masks, "SurfType")

    def wire_all(target_node) -> None:
        mel.connect_material_expressions(mask_xy, "", target_node, "WorldXY")
        mel.connect_material_expressions(cam_vec_ws, "", target_node, "CamVecWS")
        mel.connect_material_expressions(s_g1_col, "RGB", target_node, "G1Col")
        mel.connect_material_expressions(s_g1_nrm, "RGB", target_node, "G1Nrm")
        mel.connect_material_expressions(s_g1_micro_nrm, "RGB", target_node, "G1MicroNrm")
        mel.connect_material_expressions(s_g1_rgh, "R", target_node, "G1Rgh")
        mel.connect_material_expressions(s_g1_ao, "R", target_node, "G1AO")
        mel.connect_material_expressions(s_g4_col, "RGB", target_node, "G4Col")
        mel.connect_material_expressions(s_g4_nrm, "RGB", target_node, "G4Nrm")
        mel.connect_material_expressions(s_g4_rgh, "R", target_node, "G4Rgh")
        mel.connect_material_expressions(s_soil_col, "RGB", target_node, "SoilCol")
        mel.connect_material_expressions(s_soil_nrm, "RGB", target_node, "SoilNrm")
        mel.connect_material_expressions(s_soil_rgh, "R", target_node, "SoilRgh")
        mel.connect_material_expressions(s_wear, "", target_node, "WearRGB")
        mel.connect_material_expressions(p_wet, "", target_node, "Wetness")
        mel.connect_material_expressions(p_pat, "", target_node, "Pattern")
        mel.connect_material_expressions(p_cond, "", target_node, "PitchCond")
        mel.connect_material_expressions(p_surf, "", target_node, "SurfType")

    wire_all(turf_col)
    mel.connect_material_expressions(s_wear_mask, "A", turf_col, "WearA")
    mel.connect_material_expressions(s_agg, "RGB", turf_col, "SurfAggRGB")
    mel.connect_material_expressions(s_agg, "A", turf_col, "SurfAggA")
    mel.connect_material_expressions(p_desat, "", turf_col, "TurfDesat")
    mel.connect_material_expressions(p_bright, "", turf_col, "TurfBright")
    mel.connect_material_expressions(p_snow, "", turf_col, "SnowCov")
    mel.connect_material_expressions(make_scalar_param(mat, "Spots", 1.0, -440, 1220), "", turf_col, "Spots")
    mel.connect_material_expressions(turf_masks, "", turf_col, "Masks")
    mel.connect_material_expressions(live_wear["A"], "", turf_col, "LiveWearA")
    mel.connect_material_expressions(s_blade_n, "RGB", turf_col, "BladeNoise")
    mel.connect_material_expressions(p_tuft, "", turf_col, "TuftAmount")
    mel.connect_material_expressions(s_dirt, "", turf_col, "Dirt")
    mel.connect_material_expressions(make_scalar_param(mat, "TurfDrift", 1.0, -240, 1320), "", turf_col, "TurfDrift")
    wire_all(turf_rgh)
    mel.connect_material_expressions(s_dirt, "", turf_rgh, "Dirt")
    mel.connect_material_expressions(s_agg, "A", turf_rgh, "SurfAggA")
    mel.connect_material_expressions(turf_masks, "", turf_rgh, "Masks")
    mel.connect_material_expressions(live_wear["A"], "", turf_rgh, "LiveWearA")
    wire_all(turf_nrm)
    mel.connect_material_expressions(s_agg_nrm, "RGB", turf_nrm, "SurfAggNrm")
    mel.connect_material_expressions(turf_masks, "", turf_nrm, "Masks")
    mel.connect_material_expressions(n_time, "", turf_nrm, "TimeSec")
    mel.connect_material_expressions(p_ripples, "", turf_nrm, "RainRipples")
    mel.connect_material_expressions(live_wear["A"], "", turf_nrm, "LiveWearA")

    turf_spec = make_custom_node(
        mat,
        80,
        540,
        unreal.CustomMaterialOutputType.CMOT_FLOAT1,
        ["Wetness", "Masks", "WearRGB", "PitchCond", "SurfType", "LiveWearA", "RainWater", "WaterGloss", "SoftWater"],
        f"""
        float effSev = (1.0 - saturate(PitchCond)) * lerp(1.0, 0.34, step(7.5, SurfType));
        float baldThresh = {BALD_THRESH};
        float soil = saturate(max(smoothstep(baldThresh - 0.26, baldThresh + 0.30, WearRGB.r), {LIVE_BARE})) * (1.0 - step(1.5, SurfType) * step(SurfType, 7.5));
        float wetSpec = lerp(0.24, 0.92, saturate(Wetness) * 0.22 + Masks.x * 0.78 * (1.0 - soil));      // muddy water mirrors far less than clear water
        if (RainWater > 0.0) {{
            // Water reflects 2 % when seen from above, that is WaterGloss 0.255. 0.92 was nearly four times as much. Under floodlights the
            // plugin sends less: each of our lamps stands for many that hang apart, so in a mirror it is several times too bright.
            // Thin water is water too. With SoftWater 0 it is as smooth as water there but still shines like wet soil, twice as much.
            float cover = lerp(Masks.x, smoothstep(0.0, 0.30, Masks.x), SoftWater);
            wetSpec = lerp(lerp(0.24, 0.92, saturate(Wetness) * 0.22), WaterGloss, cover * (1.0 - soil));
        }}
        wetSpec *= 1.0 - 0.6 * {LIVE_BARE} * saturate(Wetness);
        return lerp(wetSpec, 0.38, Masks.y);
        """,
        "BroadcastTurfSpecular",
    )
    mel.connect_material_expressions(s_wear, "", turf_spec, "WearRGB")
    mel.connect_material_expressions(p_cond, "", turf_spec, "PitchCond")
    mel.connect_material_expressions(p_surf, "", turf_spec, "SurfType")
    mel.connect_material_expressions(live_wear["A"], "", turf_spec, "LiveWearA")
    mel.connect_material_expressions(p_wet, "", turf_spec, "Wetness")
    mel.connect_material_expressions(turf_masks, "", turf_spec, "Masks")
    mel.connect_material_expressions(make_scalar_param(mat, "WaterGloss", 0.255, -240, 1320), "", turf_spec, "WaterGloss")
    for node in (turf_col, turf_rgh, turf_nrm, turf_spec):
        mel.connect_material_expressions(p_water, "", node, "RainWater")
    p_soft = make_scalar_param(mat, "SoftWater", 1.0, -240, 1420)
    for node in (turf_rgh, turf_nrm, turf_spec):
        if not mel.connect_material_expressions(p_soft, "", node, "SoftWater"):
            raise RuntimeError("SoftWater was not connected")
    mel.connect_material_expressions(n_time, "", turf_rgh, "TimeSec")
    mel.connect_material_expressions(p_ripples, "", turf_rgh, "RainRipples")

    c_met = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, 80, 460)
    c_met.set_editor_property("r", 0.0)
    turf_col = add_grass_warmth(mat, turf_col, 260, -240)
    mul_sub = mel.create_material_expression(mat, unreal.MaterialExpressionMultiply, 460, -80)
    mul_sub.set_editor_property("const_b", 0.22)
    mel.connect_material_expressions(turf_col, "", mul_sub, "A")

    mel.connect_material_property(turf_col, "", unreal.MaterialProperty.MP_BASE_COLOR)
    mel.connect_material_property(turf_rgh, "", unreal.MaterialProperty.MP_ROUGHNESS)
    mel.connect_material_property(turf_nrm, "", unreal.MaterialProperty.MP_NORMAL)
    mel.connect_material_property(s_g1_ao, "R", unreal.MaterialProperty.MP_AMBIENT_OCCLUSION)
    mel.connect_material_property(c_met, "", unreal.MaterialProperty.MP_METALLIC)
    mel.connect_material_property(turf_spec, "", unreal.MaterialProperty.MP_SPECULAR)
    mel.connect_material_property(mul_sub, "", unreal.MaterialProperty.MP_SUBSURFACE_COLOR)

    mat.set_editor_property("used_with_static_lighting", True)
    mel.recompile_material(mat)
    unreal.EditorAssetLibrary.save_asset(path)
    return mat



# Bare soil, from the Dirt input (make_dirt): one dark brown with soft lighter and darker blotches, and clods in it. Measured on a photo of
# a muddy goalmouth: hue 20, saturation 0.32. No streaks, the owner did not want any.
MUD_HLSL = """float3 mudCol = lerp(float3(0.038, 0.0268, 0.0158), float3(0.074, 0.0545, 0.0330), smoothstep(-1.6, 1.6, Dirt.x))
            * (1.0 + 0.13 * clamp(Dirt.y, -2.5, 2.5));"""


def _mud_rag_hlsl(src: str) -> str:
    """mudRag: where the soil shows, from a wear amount. At the edge the grass thins out into single tufts."""
    return f"""
        float mudEdgeBand = 4.0 * saturate({src}) * (1.0 - saturate({src}));
        float mudRag = smoothstep(0.14, 0.82, saturate({src}) + (Dirt.z * 0.20 + Dirt.x * 0.08) * mudEdgeBand);
    """


def _mowing_stripe_hlsl(pos_expr: str = "p", dirt: bool = False) -> str:
    """FM27 PitchPattern: 0 Horizontal (5.5 m bands), 1 Square (true checker), 2 None. These names are the graphics enum
    FM.Graphics.StadiumBuilder.Pattern; the match engine byte can be higher (5 in our clips), which is drawn as bands.

    mowDir is the way the blades lean, along the mower's path (Y, across the pitch), with edges about 18 cm wide that wander
    up to 4 cm. With 60 cm edges the stripes looked like soft shadows next to FC 27's (Dec 2026). The brightness comes from that lean and
    the camera, see _stripe_gain_hlsl.

    On a bad pitch the grass is trodden every way, so there are no stripes left: they start to fade below a rating of 132 and are gone at
    72. In between they are broken up and crooked (dirt: the node has the Dirt input). Needs PitchCond and SurfType."""
    broken = """
        _gone = saturate(_gone + _gone * (1.0 - _gone) * 1.6 * (Dirt.x * 0.7 + Dirt.z * 0.3));
        _mp.x += (Dirt.x * 0.8 + Dirt.z * 0.35) * 75.0 * _gone;""" if dirt else ""
    return f"""
        float2 _mp = ({pos_expr});
        float _gone = smoothstep(0.34, 0.64, (1.0 - saturate(PitchCond)) * lerp(1.0, 0.34, step(7.5, SurfType))) * (1.0 - step(1.5, SurfType) * step(SurfType, 3.5));{broken}
        float pxBand = (_mp.x + (sin(_mp.y * 0.0131 + 1.7) * 0.6 + sin(_mp.y * 0.0371 + 0.4) * 0.4) * 4.0) / 550.0;
        float fxBand = frac(pxBand);
        float sx = lerp(0.5, abs(fmod(floor(pxBand), 2.0)), smoothstep(0.0, 0.016, fxBand) * (1.0 - smoothstep(0.984, 1.0, fxBand)));
        float pyBand = (_mp.y + (sin(_mp.x * 0.0131 + 4.2) * 0.6 + sin(_mp.x * 0.0371 + 2.1) * 0.4) * 4.0) / 550.0;
        float fyBand = frac(pyBand);
        float sy = lerp(0.5, abs(fmod(floor(pyBand), 2.0)), smoothstep(0.0, 0.016, fyBand) * (1.0 - smoothstep(0.984, 1.0, fyBand)));
        float isSquare = step(0.5, Pattern) * step(Pattern, 1.5);
        float stripe = lerp(lerp(sx, sx + sy - 2.0 * sx * sy, isSquare), 0.5, step(1.5, Pattern) * step(Pattern, 2.5));
        stripe = lerp(stripe, 0.5, _gone);
        float2 mowDir = float2(0.0, stripe * 2.0 - 1.0);
    """


def _stripe_gain_hlsl(amp_expr: str) -> str:
    """Stripe brightness: grass leaning away from the camera shows its lit blade sides, grass leaning towards it shows
    tips and shade. Seen along the mowing lines (camera behind the goal) most of the contrast goes, as on TV. At night the plugin sets
    StripeTint below 1 (r.FM27.NightStripes), because the picture of the night has more contrast and stretched the bands."""
    return f"""
        float stripeFlat = lerp(0.45, 1.0, saturate(1.0 - abs(CamVecWS.z)));
        float stripeGain = 1.0 - ({amp_expr}) * (0.85 * viewDotMow * stripeFlat - 0.15 * (stripe * 2.0 - 1.0));
    """


# How much pitch one copy of T_TurfDirt covers, read as dirt and as patches. The same as in prepare_turf_wear.py.
DIRT_TILE_CM, PATCH_TILE_CM = 1700.0, 3600.0
LIVE_BARE = "min(LiveWearA * 2.8, 1.0)"      # soil torn open during the match, only by sliding
# How worn a place has to be before the soil shows, from the pitch rating (effSev: 0 perfect, 1 terrible).
# Bare soil and yellow grass start below a rating of about 110, so a good pitch (130) has neither.
POOR_PITCH = "smoothstep(0.42, 0.64, effSev)"
BALD_THRESH = f"lerp(1.30, 0.50, pow(max(effSev, 1e-4), 0.78)) + 1.1 * (1.0 - {POOR_PITCH})"


# How tired the grass of the whole pitch is, away from the bare places too: 0 at a rating of 136 and above, 0.45 at 80, 0.7 at 60, 1 below 16.
TIRED_HLSL = """float tired = smoothstep(0.32, 0.92, (1.0 - saturate(PitchCond)) * lerp(1.0, 0.34, isHybrid)) * (1.0 - step(1.5, SurfType) * step(SurfType, 7.5));"""


def _tired_grass_hlsl(col: str) -> str:
    """The grass between the bare places of a bad pitch: dull, and thin in soft patches of one to six metres where the soil shines
    through, as in the photo of Tranmere 2020 (P3_mud_bald_pitch). Without it the muddy places lay in a perfect lawn.
    Changes col. Gives mudCol (MUD_HLSL) and thinSoil, how much soil lies open there. Needs tired (TIRED_HLSL), Dirt, WearRGB, wearFbm,
    pitchWearEnv, LiveWearA and Wetness."""
    return f"""{MUD_HLSL}
        mudCol *= 1.0 - (0.34 + 0.26 * saturate(Wetness)) * {LIVE_BARE};      // freshly torn, still moist
        float _tenv = tired * lerp(0.85, 1.0, pitchWearEnv);
        float _thin = Dirt.x * 0.90 + Dirt.z * 0.18 + wearFbm * 0.40 + (WearRGB.r - 0.28) * 2.2;
        float thinGrass = _tenv * smoothstep(-1.2, 1.7, _thin);
        float thinSoil = _tenv * 0.72 * smoothstep(0.9, 3.0, _thin) * pitchWearEnv;
        float _tlum = dot({col}, float3(0.299, 0.587, 0.114));
        {col} = lerp({col}, _tlum * float3(1.16, 1.0, 0.50), 0.34 * _tenv);
        {col} = lerp({col}, lerp({col} * float3(0.94, 0.80, 0.80), mudCol * 1.10, 0.55), thinGrass * 0.70);
    """


def make_wear_sample(mat, tex: dict[str, unreal.Texture2D], parameter: str, x: int, y: int, uv):
    """Reads TurfWearMask or TurfDirt, which the plugin sets."""
    read = unreal.MaterialEditingLibrary.create_material_expression(mat, unreal.MaterialExpressionTextureSampleParameter2D, x, y)
    read.set_editor_property("parameter_name", parameter)
    read.set_editor_property("texture", tex[{"TurfWearMask": "turf_wear", "TurfDirt": "turf_dirt"}[parameter]])
    read.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR)
    unreal.MaterialEditingLibrary.connect_material_expressions(uv, "", read, "UVs")
    return read


def make_wear_here(mat, tex: dict[str, unreal.Texture2D], xy_node, uv_pitch, x: int, y: int, vertex: bool = False):
    """How worn this place is, for every WearRGB input: T_TurfWearMask, broken up into patches that lie elsewhere in every match
    (WearShift.xy, which the plugin draws per match). WearShift.z is 1 once the plugin has put in T_TurfWearMask and T_TurfDirt. At 0
    there are no patches and the soil has one colour. Returns that node, the mask's own node, the patches and WearShift."""
    mel = unreal.MaterialEditingLibrary
    shift = mel.create_material_expression(mat, unreal.MaterialExpressionVectorParameter, x - 420, y + 160)
    shift.set_editor_property("parameter_name", "WearShift")
    shift.set_editor_property("default_value", unreal.LinearColor(0.0, 0.0, 0.0, 0.0))
    uv = make_custom_node(mat, x - 200, y + 120, unreal.CustomMaterialOutputType.CMOT_FLOAT2, ["WorldXY", "Shift"],
                          f"return float2(WorldXY.x * 0.93 + WorldXY.y * 0.37, WorldXY.y * 0.93 - WorldXY.x * 0.37) / {PATCH_TILE_CM} + Shift.xy;", "WearPatchUV")
    mel.connect_material_expressions(xy_node, "", uv, "WorldXY")
    mel.connect_material_expressions(shift, "", uv, "Shift")
    s_mask = make_wear_sample(mat, tex, "TurfWearMask", x, y, uv_pitch)
    s_patch = make_wear_sample(mat, tex, "TurfDirt", x, y + 120, uv)
    s_patch.set_editor_property("sampler_source", _shared_wrap_sampler_mode())
    if vertex:
        for node in (s_mask, s_patch):
            node.set_editor_property("mip_value_mode", unreal.TextureMipValueMode.TMVM_MIP_LEVEL)
            node.set_editor_property("const_mip_value", 0.0)
    here = make_custom_node(mat, x + 200, y, unreal.CustomMaterialOutputType.CMOT_FLOAT3, ["Mask", "Patch", "Shift"], """
        float patches = (Patch - 0.5) * 6.0 * Shift.z;
        return float3(clamp(Mask.r * (1.0 + 0.17 * patches) + 0.03 * patches, 0.0, 1.2), Mask.gb);
        """, "WearHere")
    mel.connect_material_expressions(s_mask, "RGB", here, "Mask")
    mel.connect_material_expressions(s_patch, "A", here, "Patch")
    mel.connect_material_expressions(shift, "", here, "Shift")
    return here, s_mask, s_patch, shift


def make_live_wear(mat, tex: dict[str, unreal.Texture2D], uv_pitch, x: int, y: int, dirt=None, vertex: bool = False):
    """What the match does to the grass. LiveWearTex, which the plugin draws around the feet: RG the way the blades lie, B how flat,
    A soil torn open. SlideMarkTex, where hard slides tore the pitch: RG the way of the slide, as long as the damage is deep (0.35 torn and
    flattened grass, 1 bare soil). Returns the RGB and A of both together. dirt: the Dirt input, frays the edge of the soil."""
    mel = unreal.MaterialEditingLibrary
    reads = []
    for i, parameter in enumerate(("LiveWearTex", "SlideMarkTex")):
        read = mel.create_material_expression(mat, unreal.MaterialExpressionTextureSampleParameter2D, x - 260, y + 160 * i)
        read.set_editor_property("parameter_name", parameter)
        read.set_editor_property("texture", tex["live_wear_default"])      # untouched grass for both
        read.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR)
        if i == 1:
            read.set_editor_property("sampler_source", _shared_wrap_sampler_mode())      # saves one of the 16 samplers, the UVs never wrap
        if vertex:
            read.set_editor_property("mip_value_mode", unreal.TextureMipValueMode.TMVM_MIP_LEVEL)
            read.set_editor_property("const_mip_value", 0.0)
        mel.connect_material_expressions(uv_pitch, "", read, "UVs")
        reads.append(read)
    torn = "float2 slide = (Slide.rg * 255.0 - 128.0) / 127.0; float torn = min(length(slide), 1.0);"
    rgb = make_custom_node(mat, x, y, unreal.CustomMaterialOutputType.CMOT_FLOAT3, ["Live", "Slide"], f"""{torn}
        return lerp(Live, float3(0.5 + slide / max(torn, 0.01) * 0.48, 0.85), smoothstep(0.06, 0.30, torn));""", "LiveWearRGB")
    fray = " + Dirt.z * 0.06" if dirt is not None else ""
    a = make_custom_node(mat, x, y + 160, unreal.CustomMaterialOutputType.CMOT_FLOAT1, ["LiveA", "Slide"] + (["Dirt"] if dirt is not None else []), f"""{torn}
        return max(LiveA, smoothstep(0.42, 0.78, torn{fray}) * step(0.02, torn) / 2.8);     // LIVE_BARE counts from here""", "LiveWearA")
    mel.connect_material_expressions(reads[0], "RGB", rgb, "Live")
    mel.connect_material_expressions(reads[0], "A", a, "LiveA")
    for node in (rgb, a):
        mel.connect_material_expressions(reads[1], "RGB", node, "Slide")
    if dirt is not None:
        mel.connect_material_expressions(dirt, "", a, "Dirt")
    return {"RGB": rgb, "A": a}


def make_dirt(mat, tex: dict[str, unreal.Texture2D], xy_node, s_patch, shift, x: int, y: int):
    """The Dirt input of MUD_HLSL and _mud_rag_hlsl, each value spread like a normal distribution (0 +- 1): x blotches from half a metre
    to six metres, y clods, z tufts of grass at the edge."""
    mel = unreal.MaterialEditingLibrary
    uv = make_custom_node(mat, x - 200, y, unreal.CustomMaterialOutputType.CMOT_FLOAT2, ["WorldXY", "Shift"],
                          f"return float2(WorldXY.x * 0.80 + WorldXY.y * 0.60, WorldXY.y * 0.80 - WorldXY.x * 0.60) / {DIRT_TILE_CM} + Shift.yx;", "DirtUV")
    mel.connect_material_expressions(xy_node, "", uv, "WorldXY")
    mel.connect_material_expressions(shift, "", uv, "Shift")
    read = make_wear_sample(mat, tex, "TurfDirt", x, y, uv)
    read.set_editor_property("sampler_source", _shared_wrap_sampler_mode())
    dirt = make_custom_node(mat, x + 200, y, unreal.CustomMaterialOutputType.CMOT_FLOAT3, ["Here", "Patch", "Shift"], """
        float3 here = (Here - 0.5) * 6.0;
        return float3(here.x * 0.75 + (Patch - 0.5) * 6.0 * 0.66, here.yz) * Shift.z;     // the patches are far larger, so no copy looks like the next
        """, "TurfDirt")
    mel.connect_material_expressions(read, "RGB", dirt, "Here")
    mel.connect_material_expressions(s_patch, "A", dirt, "Patch")
    mel.connect_material_expressions(shift, "", dirt, "Shift")
    return dirt


TUFT_AMOUNT = 1.0


TURF_CALM_HLSL = """
        // x: how far a pixel is past the point where single tufts can be told apart, from the centimetres it covers, so a long lens
        // counts too. y: the height that keeps the brightness the grass has at that distance, fitted to pictures from 8 to 200 m
        // (one value for all distances drew a lighter belt 12 to 17 m from the camera). Heights settle to y by x: the clump
        // picture showed as curly marks of one size all over the pitch on the Tele Broadcast camera. _tufts_hlsl gives the
        // texture there instead.
        float2 cmPx = fwidth(GroundXY);
        float camDist = length(float3(GroundXY, 1.0) - CamPosWS);
        return float2(smoothstep(0.55, 1.5, sqrt(cmPx.x * cmPx.y)) * 0.90,
                      0.275 + 0.17 * smoothstep(950.0, 1700.0, camDist) + 0.13 * smoothstep(1600.0, 5200.0, camDist));
        """
TUFT_NOISE_HLSL = """
        struct TuftNoise {
            float dice(int2 c) {                // whole numbers: with floats two cells could round their shared corner differently
                uint h = uint(c.x) * 374761393u + uint(c.y) * 668265263u;
                h = (h ^ (h >> 13)) * 1274126177u;
                return float((h ^ (h >> 16)) & 0xffffu) / 65535.0;
            }
            float at(float2 p) {
                int2 c = int2(floor(p));
                float2 f = smoothstep(0.0, 1.0, p - floor(p));
                return lerp(lerp(dice(c), dice(c + int2(1, 0)), f.x), lerp(dice(c + int2(0, 1)), dice(c + int2(1, 1)), f.x), f.y) - 0.5;
            }
        };
        TuftNoise tufts;"""


def make_wandering_xy(mat, pos_node, x: int, y: int):
    """Ground position (cm) for a picture that repeats: long waves pull it up to 28 cm aside, so its copies no longer line up.
    Laid side by side, the blades' noise picture showed as a grid of 1 m squares on the TV camera (Dec 2026)."""
    node = make_custom_node(
        mat,
        x,
        y,
        unreal.CustomMaterialOutputType.CMOT_FLOAT2,
        ["Pos"],
        """
        float4 w = sin(Pos.xyxy * float4(0.0151, 0.0133, 0.0089, -0.0097) + Pos.yxyx * float4(0.0067, -0.0074, -0.0113, 0.0104)
            + float4(0.0, 1.9, 4.1, 2.7));
        return Pos + float2(w.x + w.z, w.y + w.w) * 10.0;
        """,
        "WanderingXY",
    )
    unreal.MaterialEditingLibrary.connect_material_expressions(pos_node, "", node, "Pos")
    return node


def _drift_hlsl(pos_expr: str) -> str:
    """Soft lighter, yellower and darker, greener areas of 1 to 15 m, as on a real lawn. FC 27 varies about 2.5% at 0.8 to 2 m
    inside a mowing stripe, ours had 0.5%. Not on artificial grass. More of it on a tired pitch. Needs _tufts_hlsl and tired before it. Gives driftGain, to multiply the grass colour with."""
    return f"""
        float2 _dw = {pos_expr};
        float _drift = (1.0 + 0.4 * tired) * (tufts.at(float2(_dw.x * 0.92 + _dw.y * 0.39, _dw.y * 0.92 - _dw.x * 0.39) / 190.0 + 3.7) * 0.50
            + tufts.at(float2(_dw.x * 0.60 - _dw.y * 0.80, _dw.y * 0.60 + _dw.x * 0.80) / 470.0 + 21.3) * 0.55
            + tufts.at(float2(_dw.x * 0.97 - _dw.y * 0.24, _dw.y * 0.97 + _dw.x * 0.24) / 1500.0 + 57.9) * 0.45);
        float3 driftGain = 1.0 + _drift * TurfDrift * (1.0 - saturate(is3G + is4G)) * float3(0.45, 0.33, 0.30);
    """


def _tufts_hlsl(pos_expr: str = "p") -> str:
    """Grass a TV camera still sees as texture: soft lighter and darker marks from 3 to 75 cm, none of the sizes leading, none of them
    from a picture that repeats. Needs is3G, is4G and TuftAmount.
    Gives tuftGain, to multiply the grass colour with.

    Sizes and strengths are set against FC 27 at the same camera distance (wiki/fm-look-diagnosis.md). Each size fades out
    before it gets smaller than a pixel, so nothing flickers when the camera pans."""
    def noise(period: float, stretch: float, turn: float, shift: float) -> str:
        c, s = math.cos(turn), math.sin(turn)
        return (f"tufts.at(float2(_tw.x * {c / (period * stretch):.5f} + _tw.y * {s / (period * stretch):.5f}, "
                f"_tw.y * {c / period:.5f} - _tw.x * {s / period:.5f}) + {shift})")

    def fade(period: float) -> str:
        return f"(1.0 - smoothstep({period * 0.45:.2f}, {period * 1.1:.2f}, _tfoot))"

    tones = " + ".join(f"{noise(p, stretch, turn, shift)} * {fade(p)} * {weight}" for p, stretch, turn, shift, weight in
                       ((3.0, 2.6, 0.12, 11.3, 0.125), (6.0, 2.6, -0.20, 47.7, 0.150), (13.0, 2.4, 0.30, 83.1, 0.100), (30.0, 2.0, -0.50, 5.9, 0.050),
                        (75.0, 1.6, 0.90, 29.4, 0.028)))
    return f"""{TUFT_NOISE_HLSL}
        float2 _tw = {pos_expr};
        float _tfoot = sqrt(length(ddx(_tw)) * length(ddy(_tw)));        // centimetres per pixel
        float _tsynth = lerp(1.0, 0.3, saturate(is3G + is4G));
        float _tnear = lerp(0.12, 1.0, smoothstep(0.45, 1.3, _tfoot));   // close up the blades themselves are the texture
        float tuftGain = max(1.0 + ({tones}) * TuftAmount * _tsynth * _tnear, 0.35);
    """


SNOW_WHITE = "lerp(float3(0.45, 0.49, 0.57), float3(0.70, 0.72, 0.76), {})"     # snow in its own shade and in the light


def _snow_lumps_hlsl(pos: str, foot: str, amount: str) -> str:
    """Nearly closed snow where nobody runs, with holes and soft lumps of 5 cm to 5 m. By place in the world, so our grass and the floor of
    the stadium carry one and the same snow and the edge between them does not show. pos: cm, foot: cm per pixel (a size that gets smaller
    than a pixel fades out). Needs tufts. Gives lumpRaw (above 0 = snow, 1 = closed), lumpShade (0 to 1) and lumpSlope."""
    return f"""
        float lumpRaw = -9.0, lumpShade = 0.5; float2 lumpSlope = 0.0;
        {{
            float2 _lp = float2(({pos}).x * 0.940 + ({pos}).y * 0.343, ({pos}).y * 0.940 - ({pos}).x * 0.343);
            float _lwide = tufts.at(_lp / float2(520.0, 330.0) + 13.7) * 0.55 + tufts.at(_lp / float2(170.0, 110.0) + 41.3) * 0.45;
            float _k1 = 1.0 - smoothstep(20.0, 48.0, {foot}), _k2 = 1.0 - smoothstep(6.0, 15.0, {foot}), _k3 = 1.0 - smoothstep(2.0, 5.0, {foot});
            float2 _q1 = _lp / float2(52.0, 36.0), _q2 = _lp / float2(16.0, 12.0), _q3 = _lp / 5.0;
            float _n1 = tufts.at(_q1 + 7.1) * _k1, _n2 = tufts.at(_q2 + 23.9) * _k2, _n3 = tufts.at(_q3 + 61.7) * _k3;
            float _llost = 0.16 * (1.0 - _k1 * _k1) + 0.10 * (1.0 - _k2 * _k2) + 0.05 * (1.0 - _k3 * _k3);
            lumpRaw = (_lwide * 0.9 + _n1 * 0.55 + _n2 * 0.42 + _n3 * 0.26 + lerp(-0.42, 0.30, saturate({amount}))) / sqrt(0.02 + 0.10 * _llost);
            lumpShade = saturate(0.50 + _lwide * 0.45 + _n1 * 0.75 + _n2 * 0.75 + _n3 * 0.70);
            lumpSlope = (float2(tufts.at(_q1 + float2(7.4, 7.1)), tufts.at(_q1 + float2(7.1, 7.4))) * _k1 - _n1) * 0.95
                      + (float2(tufts.at(_q2 + float2(24.2, 23.9)), tufts.at(_q2 + float2(23.9, 24.2))) * _k2 - _n2) * 1.10;
        }}
    """


SNOW_FLECKS = ((70.0, 38.0, 0.36, 8.3), (30.0, 17.0, 0.46, 19.7), (13.0, 8.0, 0.52, 33.1), (6.0, 4.0, 0.55, 51.9))


def _snow_hlsl(pos_expr: str, foot_expr: str, areas: str = "float3(n1, n2, n3)") -> str:
    """Where snow lies on the pitch: ragged flecks from 6 to 70 cm drawn out by the wind, evenly scattered, fewer where they run most.
    Needs SnowCov (0 none, 1 as much as heavy snow in FC 27, about a quarter of the pitch), SnowAround, WearRGB and insidePitch.
    Outside the lines nobody runs and the pitch's own snow is swept there: with SnowAround 1 it is nearly closed, like the ground of the
    stadium behind it (_snow_around_hlsl).
    foot_expr: centimetres per pixel. areas: the three sizes of the puddle noise (0 to 1): more or less gathers there,
    and they bend the flecks. Gives snowRaw (above 0 = snow lies here, 1 = all of it), snowLie (the same as a share, 0 to 1)
    and snowDust (thin white on the tips everywhere). _snow_on_blades_hlsl turns them into white blades.

    A size that gets smaller than a pixel fades out, and the edge between snow and grass gets as much softer as that size would have
    broken it up. So nothing flickers when the camera pans, and the amount stays the same at every distance."""
    # Value noise has a variance of 0.046, and a smoothstep of half width s spreads like a variance of s * s / 5.
    flecks = "".join(f"""
            {{ float _sw = {weight} * (1.0 - smoothstep({math.sqrt(a * b) * 0.45:.2f}, {math.sqrt(a * b) * 1.1:.2f}, _sfoot));
              _slost += {weight * weight:.4f} - _sw * _sw;
              if (_sw > 0.0) _sfleck += _sw * tufts.at(_sr / float2({a}, {b}) + {shift}); }}""" for a, b, weight, shift in SNOW_FLECKS)
    return f"""{TUFT_NOISE_HLSL}
        float snowRaw = -9.0, snowLie = 0.0, snowDust = 0.0;
        float _sfoot = {foot_expr};
        [branch] if (SnowCov > 0.002) {{
            float3 _sarea = {areas} - 0.5;
            float2 _sp = {pos_expr} + float2(_sarea.y * 30.0 - _sarea.z * 10.0, _sarea.y * 45.0 + _sarea.z * 14.0);
            float2 _sr = float2(_sp.x * 0.940 + _sp.y * 0.343, _sp.y * 0.940 - _sp.x * 0.343);
            float _sdrift = dot(_sarea.xy, float2(0.60, 0.65));
            float _splay = smoothstep(0.30, 0.95, WearRGB.r) * insidePitch;
            float _sfleck = 0.0, _slost = 0.0;{flecks}
            float _sfall = saturate(SnowCov);
            float _sany = saturate(SnowCov * 10.0);
            float _soff = length(max(abs({pos_expr}) - float2(5250.0, 3400.0), 0.0));       // 0 inside the lines, so nothing of this runs there
            float _sout = smoothstep(15.0, 130.0, _soff + (_sfleck + _sarea.y) * 60.0 * saturate(_soff / 60.0)) * saturate(SnowAround);
            snowRaw = (_sfleck + _sdrift * 0.34 - 0.22 * _splay - 0.38 - 0.36 * (1.0 - _sfall) - 1.5 * (1.0 - _sany)) / sqrt(0.045 + 0.23 * _slost);
            [branch] if (_sout > 0.0) {{
                {_snow_lumps_hlsl(pos_expr, "_sfoot", "SnowCov")}
                // Above 1.8 = deep, only here. Steep, because a wide zone of half snowed-in blades stood out as grey patches with a rim
                snowRaw = lerp(snowRaw, lumpRaw * (lumpRaw > 0.0 ? 7.0 : 1.5), _sout);
            }}
            snowLie = smoothstep(-1.0, 1.0, snowRaw);
            snowDust = clamp(lerp(0.04, 0.13, _sfall) + _sdrift * 0.30 + _sfleck * 0.28 - 0.08 * _splay, 0.0, 0.75) * _sany;
        }}
    """


def _snow_on_blades_hlsl(col: str, height: str, blade: str, calm: str, masks: str = "Masks") -> str:
    """Snow on single blades: it lies on the tips first and reaches the gaps between them only where a fleck is thick. Needs mudRag and
    grazing: seen from low down the tips hide the gaps, so the same snow looks whiter.
    height 0 to 1 up the blade, blade a random number per blade, calm (0 to 0.90) how far a pixel is past showing single blades.
    Near the camera most blades have a white tip: FC 27 too is far whiter close up than from the TV camera."""
    return f"""
        if (SnowCov > 0.002) {{
            float _snear = saturate(1.0 - {calm} / 0.90);     // Calm stops at 0.90
            float _sblade = (({height}) - 0.32) * 2.8 + (({blade}) - 0.5) * 1.9;
            float _sdeep = smoothstep(1.2, 2.0, {masks}.w);     // only outside the lines: the blades are under it
            float _slie = smoothstep(-1.0, 1.0, ({masks}.w + _sblade * _snear * (1.0 - 0.75 * _sdeep)) / lerp(1.6, 1.0, _snear)) * max(lerp(0.62, 0.88, _snear), 0.94 * _sdeep);
            float _stip = lerp({masks}.z * (0.19 + 0.55 * grazing), saturate({masks}.z * 7.0) * smoothstep(0.15, 0.75, {height}), _snear);
            float _swhite = (1.0 - (1.0 - _slie) * (1.0 - _stip)) * (1.0 - saturate(mudRag * 1.2));
            float _sshade = saturate(0.55 + clamp({masks}.w, -1.0, 1.0) * 0.18 + _sblade * _snear * 0.20);
            {col} = lerp({col}, lerp(float3(0.45, 0.49, 0.57), float3(0.70, 0.72, 0.76), _sshade), _swhite);
        }}
    """


def _puddle_fbm_hlsl(pos_expr: str = "WorldXY") -> str:
    """Shared 3-octave rotated 2D hash fBm matching BroadcastTurfMasks & TurfShellMasks."""
    return f"""
        float2 p1 = ({pos_expr}) / 680.0;
        float2 i1 = floor(p1); float2 f1 = smoothstep(0.0, 1.0, frac(p1));
        float a1 = frac(sin(dot(i1, float2(127.1, 311.7))) * 43758.5453);
        float b1 = frac(sin(dot(i1 + float2(1.0, 0.0), float2(127.1, 311.7))) * 43758.5453);
        float c1 = frac(sin(dot(i1 + float2(0.0, 1.0), float2(127.1, 311.7))) * 43758.5453);
        float d1 = frac(sin(dot(i1 + float2(1.0, 1.0), float2(127.1, 311.7))) * 43758.5453);
        float n1 = lerp(lerp(a1, b1, f1.x), lerp(c1, d1, f1.x), f1.y);

        float2 p2 = float2(({pos_expr}).x * 0.8 + ({pos_expr}).y * 0.6, -({pos_expr}).x * 0.6 + ({pos_expr}).y * 0.8) / 210.0;
        float2 i2 = floor(p2); float2 f2 = smoothstep(0.0, 1.0, frac(p2));
        float a2 = frac(sin(dot(i2, float2(269.5, 183.3))) * 23421.631);
        float b2 = frac(sin(dot(i2 + float2(1.0, 0.0), float2(269.5, 183.3))) * 23421.631);
        float c2 = frac(sin(dot(i2 + float2(0.0, 1.0), float2(269.5, 183.3))) * 23421.631);
        float d2 = frac(sin(dot(i2 + float2(1.0, 1.0), float2(269.5, 183.3))) * 23421.631);
        float n2 = lerp(lerp(a2, b2, f2.x), lerp(c2, d2, f2.x), f2.y);

        float2 p3 = (({pos_expr}) + float2(-41.0, 312.0)) / 52.0;
        float2 i3 = floor(p3); float2 f3 = smoothstep(0.0, 1.0, frac(p3));
        float a3 = frac(sin(dot(i3, float2(419.2, 371.9))) * 19532.417);
        float b3 = frac(sin(dot(i3 + float2(1.0, 0.0), float2(419.2, 371.9))) * 19532.417);
        float c3 = frac(sin(dot(i3 + float2(0.0, 1.0), float2(419.2, 371.9))) * 19532.417);
        float d3 = frac(sin(dot(i3 + float2(1.0, 1.0), float2(419.2, 371.9))) * 19532.417);
        float n3 = lerp(lerp(a3, b3, f3.x), lerp(c3, d3, f3.x), f3.y);

        float fbm = n1 * 0.56 + n2 * 0.30 + n3 * 0.14;
    """


def _pitch_chalk_sdf_hlsl() -> str:
    """Shared FIFA 105m x 68m analytic chalk-line SDF snippet expecting float2 p, ap."""
    return """
        float d = 1e6;
        if (ap.x <= 5257.0 && ap.y <= 3407.0) {
            d = min(d, min(abs(ap.x - 5250.0), abs(ap.y - 3400.0)));
        }
        if (ap.y <= 3406.0) d = min(d, abs(p.x));
        d = min(d, abs(length(p) - 915.0));
        d = min(d, max(length(p) - lerp(18.0, 7.0, Spots), 0.0));      // half the width of the line comes on top: 24 cm across, as in match photos
        float2 q = float2(5250.0 - ap.x, ap.y);
        if (q.x >= -6.0 && q.x <= 1656.0 && q.y <= 2022.0) {
            d = min(d, min(abs(q.x - 1650.0), abs(q.y - 2016.0)));
        }
        if (q.x >= -6.0 && q.x <= 556.0 && q.y <= 922.0) {
            d = min(d, min(abs(q.x - 550.0), abs(q.y - 916.0)));
        }
        d = min(d, max(length(q - float2(1100.0, 0.0)) - lerp(14.0, 7.0, Spots), 0.0));
        if (q.x > 1650.0) {
            d = min(d, abs(length(q - float2(1100.0, 0.0)) - 915.0));
        }
        float2 cCorner = float2(5250.0, 3400.0) - ap;
        if (cCorner.x >= 0.0 && cCorner.y >= 0.0) {
            d = min(d, abs(length(cCorner) - 100.0));
        }
    """


def _turf_march_hlsl() -> str:
    """The blade layers of build_turf_grass_material, looked through by one pixel from the top down. Same heights, same blades and same
    rules as TurfShellShearedXY and TurfShellOpacity there: change both together. Only the fine grain of water from afar (SoftWater) is not in them."""
    return f"""
        Hit = 0.0;
        Depth = 0.0;
        Fine = 0.5;
        FineA = 0.5;
        Clump = 0.5;
        if ((SurfType > 3.5 && SurfType < 7.5) || Masks.w > 1.8) {{      // no blades there, or deep under snow
            return Top;
        }}
        // The 16 heights of SM_TurfShells, then the 8 for distant views (FarTurfLayerZCm in the plugin), then 4 of those.
        static const float LayerZ[28] = {{ {", ".join(f"{2.20 - 2.08 * i / 15:.4f}" for i in range(16))},
            1.88, 1.60, 1.40, 1.24, 0.96, 0.76, 0.52, 0.12,
            1.88, 1.40, 0.96, 0.12 }};
        float is3G = step(1.5, SurfType) * step(SurfType, 2.5);
        float is4G = step(2.5, SurfType) * step(SurfType, 3.5);
        float isHybrid = step(7.5, SurfType);
        float ScaleZ = Top.z / 2.20;       // the carpet of 4G is laid lower
        float3 ray = Top - CamPosWS;
        float2 slope = ray.xy / min(ray.z, -0.001);
        {_pitch_wear_env_hlsl("Mid")}
        {_wear_fbm_hlsl("Mid")}

        // Lean of a blade tip: mower, players' feet and wind.
        {_mowing_stripe_hlsl("Mid")}
        float gust = sin(Mid.x * 0.0022 + Mid.y * 0.0014 + TimeSec * 1.9) * 0.55
                   + sin(Mid.x * 0.0055 - Mid.y * 0.0040 + TimeSec * 3.1) * 0.35;
        float2 lean = mowDir * 1.05 + (LiveWearRGB.rg * 2.0 - 1.0) * 2.6 + float2(0.85, 0.52) * gust * saturate(Wind) * 0.45;
        // How far long waves pull the clump picture aside (make_wandering_xy), and how that changes from blade to blade.
        float4 angle = Mid.xyxy * float4(0.0151, 0.0133, 0.0089, -0.0097) + Mid.yxyx * float4(0.0067, -0.0074, -0.0113, 0.0104)
            + float4(0.0, 1.9, 4.1, 2.7);
        float4 w = sin(angle) * 10.0;
        float4 dw = cos(angle) * 10.0;
        float2 wander = float2(w.x + w.z, w.y + w.w);
        float2x2 pull = float2x2(1.0 + 0.0151 * dw.x + 0.0089 * dw.z, 0.0067 * dw.x - 0.0113 * dw.z,
                                 -0.0074 * dw.y + 0.0104 * dw.w, 1.0 + 0.0133 * dw.y - 0.0097 * dw.w);
        float2 dx = ddx(Mid) * View.MaterialTextureDerivativeMultiply;
        float2 dy = ddy(Mid) * View.MaterialTextureDerivativeMultiply;
        // Straight from ddx, so that all four pixels of a block share them: the card samples far slower when they differ.
        float2 dxClump = ddx(Mid + wander) * View.MaterialTextureDerivativeMultiply;
        float2 dyClump = ddy(Mid + wander) * View.MaterialTextureDerivativeMultiply;

        float distMix = smoothstep(1600.0, 5200.0, length(ray));
        float effSev = (1.0 - saturate(PitchCond)) * lerp(1.0, 0.34, isHybrid);
        float natural = 1.0 - is3G - is4G;
        float baldThresh = {BALD_THRESH};
        float liveScale = lerp(1.05, 0.42, isHybrid);
        float liveWear = {LIVE_BARE};
        float yellowThin = saturate(smoothstep(0.14, 0.88, effSev * 1.05 + WearRGB.g * 0.42 + wearFbm * 0.24 - 0.34)) * {POOR_PITCH} * pitchWearEnv * natural;
        float synthMat = saturate(WearRGB.r * (1.0 - saturate(PitchCond)) * 0.55 * pitchWearEnv + LiveWearA * 0.35) * saturate(is3G + is4G);
        float thin = yellowThin * 0.20 + synthMat * 0.22;
        float puddleSub = smoothstep(0.18, 0.86, Masks.x);
        float shallow = saturate(RainWater);        // the longer blades stand out of the water, before they were all under it
        float waterH = puddleSub > 0.02 ? puddleSub * lerp(0.64, lerp(0.42, 0.48, distMix), shallow) : -1.0;
        float full = (1.0 - 0.42 * LiveWearRGB.b) * (puddleSub > 0.02 ? 1.0 - lerp(0.50 * smoothstep(0.25, 0.95, puddleSub), 0.14 * smoothstep(0.10, 0.50, puddleSub), shallow) : 1.0);
        float outside = length(max(abs(Mid) - float2(5250.0, 3400.0), 0.0));
        // Whole tufts stand out of the water. Single blades alone average out at a few metres, then none reached above it.
        float tufts = (1.0 - distMix) * shallow * smoothstep(0.15, 0.55, puddleSub);
        // From the match camera the blades in a puddle broke it up into flakes as large as a tuft, with hard edges, like foam. On photos of
        // flooded pitches they are fine glints that get fewer towards the edge. So there the blades follow a noise about as fine as the picture,
        // from 26 m on, because close shots of the match come from there with a long lens.
        float waterFar = waterH > 0.0 ? SoftWater * shallow * smoothstep(600.0, 2600.0, length(ray)) : 0.0;
        float grain = 0.5;
        [branch] if (waterFar > 0.0) {{
            grain = Texture2DSampleGrad(Noise, NoiseSampler, (Mid + wander) / 130.0, dxClump / 130.0, dyClump / 130.0).a;
            grain = saturate((grain - 0.5) * 2.2 + 0.5);
        }}

        // Below zero: look at half as many heights, then work out which one of the full set the blade reaches.
        // Not in puddles, where the water hides every height below its own.
        bool estimate = Layers < 0.0 && waterH < 0.0;
        bool near = abs(Layers) > 8.5;
        int first = near ? (estimate ? 16 : 0) : (estimate ? 24 : 16);
        int last = near ? (estimate ? 24 : 16) : (estimate ? 28 : 24);
        float missedZ = 0.0;
        float missedBy = 0.0;
        [loop] for (int i = first; i < last; ++i) {{
            float z = LayerZ[i] * ScaleZ;
            float h = saturate((z - 0.10) / lerp(2.10, 0.95, is4G));
            if (h < waterH) {{
                break;      // every deeper layer is under water too
            }}
            float2 at = Top.xy + slope * (z - Top.z);
            float2 blade = at - lean * pow(saturate((z - 0.10) / 2.10), 1.35);
            float4 fine = Texture2DSampleGrad(Noise, NoiseSampler, blade / 44.0, dx / 44.0, dy / 44.0);
            float3 clump = Texture2DSampleGrad(Noise, NoiseSampler, (Mid + wander + mul(pull, blade - Mid)) / 105.0, dxClump / 105.0, dyClump / 105.0).rgb;
            float bladeField = lerp(fine.r, lerp(clump.g, max(clump.g, fine.r * 0.90), 0.42), distMix);
            bladeField = lerp(bladeField, clump.g * 0.55 + fine.r * 0.60, tufts);
            bladeField = lerp(bladeField, clump.g * 0.35 + grain * 0.65, waterFar);
            bladeField = lerp(bladeField, saturate(bladeField * 0.55 + 0.48), is4G);
            bladeField *= lerp(1.0, 0.88, is3G * smoothstep(0.60, 0.05, h));
            float breakNoise = wearFbm * 0.62 + (fine.r - 0.5) * 0.24 + (clump.g - 0.5) * 0.18;
            float hotspotBald = smoothstep(baldThresh - 0.26, baldThresh + 0.30, WearRGB.r + breakNoise * 0.46) * pitchWearEnv;
            float mudWear = saturate(max(hotspotBald, liveWear * liveScale + breakNoise * 0.22 * step(0.08, liveWear))) * natural;
            float tuftBreak = fine.r * 0.50 + clump.g * 0.50 + (0.5 + wearFbm) * 0.35;
            float maxH = full * saturate(1.0 - mudWear * (1.18 - 0.42 * tuftBreak) - thin);
            maxH *= 1.0 - smoothstep(110.0, 190.0, outside + (clump.g - 0.5) * 60.0);
            float density = bladeField * maxH + distMix * (1.0 - h) * (1.0 - mudWear * 0.92) * (1.0 - puddleSub) * 0.14;
            float over = density - (h * 0.86 + 0.04);
            if (over < 0.0) {{
                missedZ = z;
                missedBy = -over;
            }} else {{
                if (estimate) {{
                    // The blade ends between this height and the one before. Take the highest of the full set below its end.
                    // At the first height nothing was missed yet, there the blade goes on for as long as it has more than it needs.
                    float end = i > first ? lerp(z, missedZ, over / max(over + missedBy, 0.0001)) : z + over / 0.86 * lerp(2.10, 0.95, is4G);
                    [loop] for (int k = near ? 0 : 16; k < (near ? 16 : 24); ++k) {{
                        float lower = LayerZ[k] * ScaleZ;
                        z = lower <= end ? max(z, lower) : z;
                    }}
                    at = Top.xy + slope * (z - Top.z);
                }}
                Hit = 1.0;
                Fine = fine.rgb;
                FineA = fine.a;
                Clump = clump;
                float3 found = float3(at, z);
                Depth = length(found - Top);
                return found;
            }}
        }}
        return Top;
        """


def build_turf_shells_material(tex: dict[str, unreal.Texture2D]) -> unreal.Material:
    """Both ways to draw the grass (r.FM27.OnePassTurf), so that they stay the same. The map holds the one with layers."""
    build_turf_grass_material(tex, one_pass=True)
    return build_turf_grass_material(tex, one_pass=False)


def build_turf_grass_material(tex: dict[str, unreal.Texture2D], one_pass: bool) -> unreal.Material:
    """16-layer masked parallax turf shells with anisotropic mowing lay, below-blade puddles,
    blade-pierced chalk lines, distance anti-shimmer blending, and live match wear/bend.

    one_pass: for a single surface at the height of the top layer. Every pixel looks down through the same layers and stops
    at the first blade (_turf_march_hlsl), and everything that does not depend on the height is worked out once."""
    mel = unreal.MaterialEditingLibrary
    path = TURF_ONE_PASS if one_pass else f"{MAT_PKG}/M_Gate3_TurfShells"
    if one_pass:
        # Without this a commandlet does not find the material it is to replace.
        unreal.AssetRegistryHelpers.get_asset_registry().scan_paths_synchronous([path.rsplit("/", 1)[0]])
    mat = ensure_clean_asset(path, unreal.Material, unreal.MaterialFactoryNew())
    reset_material_graph(mat)
    mat.set_editor_property("blend_mode", unreal.BlendMode.BLEND_MASKED)
    mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_SUBSURFACE)
    mat.set_editor_property("two_sided", True)
    mat.set_editor_property("opacity_mask_clip_value", 0.5)

    wpos = mel.create_material_expression(mat, unreal.MaterialExpressionWorldPosition, -1400, -260)
    cam_pos = mel.create_material_expression(mat, unreal.MaterialExpressionCameraPositionWS, -1400, -140)
    cam_vec_ws = mel.create_material_expression(mat, unreal.MaterialExpressionCameraVectorWS, -1400, -20)
    n_time = mel.create_material_expression(mat, unreal.MaterialExpressionTime, -1400, 100)

    mask_xy = mel.create_material_expression(mat, unreal.MaterialExpressionComponentMask, -1200, -260)
    mask_xy.set_editor_property("r", True)
    mask_xy.set_editor_property("g", True)
    mask_xy.set_editor_property("b", False)
    mel.connect_material_expressions(wpos, "", mask_xy, "")
    if one_pass:
        mask_xy = make_custom_node(mat, -1200, -260, unreal.CustomMaterialOutputType.CMOT_FLOAT2, ["Top", "CamPosWS"], """
        // Where this pixel's line of sight is 1 cm above the ground, in the middle of the blades.
        float3 v = Top - CamPosWS;
        return Top.xy + v.xy / min(v.z, -0.001) * (1.0 - Top.z);
        """, "TurfMidXY")
        mel.connect_material_expressions(wpos, "", mask_xy, "Top")
        mel.connect_material_expressions(cam_pos, "", mask_xy, "CamPosWS")

    uv_pitch = make_custom_node(
        mat,
        -1000,
        -80,
        unreal.CustomMaterialOutputType.CMOT_FLOAT2,
        ["WorldXY"],
        "return clamp((WorldXY + float2(5300.0, 3950.0)) / float2(10600.0, 7900.0), float2(0.0005, 0.0005), float2(0.9995, 0.9995));",
        "ShellPitchUV",
    )
    mel.connect_material_expressions(mask_xy, "", uv_pitch, "WorldXY")

    uv_macro = mel.create_material_expression(mat, unreal.MaterialExpressionDivide, -1000, -240)
    uv_macro.set_editor_property("const_b", 1350.0)
    mel.connect_material_expressions(mask_xy, "", uv_macro, "A")

    st_col = unreal.MaterialSamplerType.SAMPLERTYPE_COLOR
    st_lin = unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR

    s_wear, s_wear_mask, s_patch, p_shift = make_wear_here(mat, tex, mask_xy, uv_pitch, -780, -80)
    s_dirt = make_dirt(mat, tex, mask_xy, s_patch, p_shift, -780, 1000)
    live_wear = make_live_wear(mat, tex, uv_pitch, -780, 60, s_dirt)
    s_g4_col = make_tex_sample(mat, tex["g4_col"], -780, -240, st_col, uv_macro)

    uv_agg = mel.create_material_expression(mat, unreal.MaterialExpressionDivide, -940, 220)
    uv_agg.set_editor_property("const_b", 48.0)
    mel.connect_material_expressions(mask_xy, "", uv_agg, "A")
    s_agg = make_tex_sample(mat, tex["surf_agg"], -780, 160, st_lin, uv_agg)
    s_agg.set_editor_property("sampler_source", _shared_wrap_sampler_mode())

    p_wet = make_scalar_param(mat, "WetnessStrength", 0.0, -780, 260)
    p_pat = make_scalar_param(mat, "PitchPattern", 0.0, -780, 320)
    p_desat = make_scalar_param(mat, "TurfDesaturation", 0.06, -780, 380)
    p_bright = make_scalar_param(mat, "TurfBrightness", 1.0, -780, 440)
    p_snow = make_scalar_param(mat, "SnowCoverage", 0.0, -780, 500)
    p_wind = make_scalar_param(mat, "WindStrength", 0.25, -780, 560)
    p_cond = make_scalar_param(mat, "PitchCondition", 0.95, -560, 500)
    p_surf = make_scalar_param(mat, "PitchSurfaceType", 1.0, -560, 560)
    p_tuft = make_scalar_param(mat, "TuftAmount", TUFT_AMOUNT, -560, 620)

    shell_masks = make_custom_node(
        mat,
        -120,
        140,
        unreal.CustomMaterialOutputType.CMOT_FLOAT4,
        ["WorldXY", "WearRGB", "Wetness", "SnowCov", "PitchCond", "SurfType", "SnowAround"],
        """
        float insidePitch = step(-5250.0, WorldXY.x) * step(WorldXY.x, 5250.0) * step(-3400.0, WorldXY.y) * step(WorldXY.y, 3400.0);
        float2 p1 = WorldXY / 680.0;
        float2 i1 = floor(p1); float2 f1 = smoothstep(0.0, 1.0, frac(p1));
        float a1 = frac(sin(dot(i1, float2(127.1, 311.7))) * 43758.5453);
        float b1 = frac(sin(dot(i1 + float2(1.0, 0.0), float2(127.1, 311.7))) * 43758.5453);
        float c1 = frac(sin(dot(i1 + float2(0.0, 1.0), float2(127.1, 311.7))) * 43758.5453);
        float d1 = frac(sin(dot(i1 + float2(1.0, 1.0), float2(127.1, 311.7))) * 43758.5453);
        float n1 = lerp(lerp(a1, b1, f1.x), lerp(c1, d1, f1.x), f1.y);

        float2 p2 = float2(WorldXY.x * 0.8 + WorldXY.y * 0.6, -WorldXY.x * 0.6 + WorldXY.y * 0.8) / 210.0;
        float2 i2 = floor(p2); float2 f2 = smoothstep(0.0, 1.0, frac(p2));
        float a2 = frac(sin(dot(i2, float2(269.5, 183.3))) * 23421.631);
        float b2 = frac(sin(dot(i2 + float2(1.0, 0.0), float2(269.5, 183.3))) * 23421.631);
        float c2 = frac(sin(dot(i2 + float2(0.0, 1.0), float2(269.5, 183.3))) * 23421.631);
        float d2 = frac(sin(dot(i2 + float2(1.0, 1.0), float2(269.5, 183.3))) * 23421.631);
        float n2 = lerp(lerp(a2, b2, f2.x), lerp(c2, d2, f2.x), f2.y);

        float2 p3 = (WorldXY + float2(-41.0, 312.0)) / 52.0;
        float2 i3 = floor(p3); float2 f3 = smoothstep(0.0, 1.0, frac(p3));
        float a3 = frac(sin(dot(i3, float2(419.2, 371.9))) * 19532.417);
        float b3 = frac(sin(dot(i3 + float2(1.0, 0.0), float2(419.2, 371.9))) * 19532.417);
        float c3 = frac(sin(dot(i3 + float2(0.0, 1.0), float2(419.2, 371.9))) * 19532.417);
        float d3 = frac(sin(dot(i3 + float2(1.0, 1.0), float2(419.2, 371.9))) * 19532.417);
        float n3 = lerp(lerp(a3, b3, f3.x), lerp(c3, d3, f3.x), f3.y);

        float fbm = n1 * 0.56 + n2 * 0.30 + n3 * 0.14;
        float wearSev = 1.0 - saturate(PitchCond);
        float isSynth = step(1.5, SurfType) * step(SurfType, 3.5);
        float puddleBias = lerp(wearSev * WearRGB.r * insidePitch * 0.16, -0.08, isSynth);
        float puddleField = saturate(fbm * 0.72 + WearRGB.b * 0.36 + puddleBias);
        float puddleMask = smoothstep(0.64, 0.82, puddleField) * smoothstep(0.30, 0.90, saturate(Wetness));
        """ + _snow_hlsl("WorldXY", "sqrt(length(ddx(WorldXY)) * length(ddy(WorldXY)))") + """
        return float4(puddleMask, snowLie, snowDust, snowRaw);
        """,
        "TurfShellMasks",
    )
    mel.connect_material_expressions(mask_xy, "", shell_masks, "WorldXY")
    mel.connect_material_expressions(s_wear, "", shell_masks, "WearRGB")
    mel.connect_material_expressions(p_wet, "", shell_masks, "Wetness")
    mel.connect_material_expressions(p_snow, "", shell_masks, "SnowCov")
    mel.connect_material_expressions(make_scalar_param(mat, "SnowAround", 1.0, -780, 580), "", shell_masks, "SnowAround")
    mel.connect_material_expressions(p_cond, "", shell_masks, "PitchCond")
    mel.connect_material_expressions(p_surf, "", shell_masks, "SurfType")

    if one_pass:
        noise = mel.create_material_expression(mat, unreal.MaterialExpressionTextureObject, -780, -400)
        noise.set_editor_property("texture", tex["blade_noise"])
        noise.set_editor_property("sampler_type", st_lin)
        march = make_custom_node(
            mat,
            -120,
            -120,
            unreal.CustomMaterialOutputType.CMOT_FLOAT3,
            ["Top", "CamPosWS", "Mid", "Noise", "Pattern", "LiveWearRGB", "LiveWearA", "WearRGB", "TimeSec", "Wind", "Masks", "PitchCond",
             "SurfType", "Layers", "RainWater", "SoftWater"],
            _turf_march_hlsl(),
            "TurfMarch",
        )
        outs = []
        for out_name, out_type in (("Hit", "CMOT_FLOAT1"), ("Depth", "CMOT_FLOAT1"), ("Fine", "CMOT_FLOAT3"), ("FineA", "CMOT_FLOAT1"), ("Clump", "CMOT_FLOAT3")):
            out = unreal.CustomOutput()
            out.set_editor_property("output_name", out_name)
            out.set_editor_property("output_type", getattr(unreal.CustomMaterialOutputType, out_type))
            outs.append(out)
        march.set_editor_property("additional_outputs", outs)
        for node, output, name in ((wpos, "", "Top"), (cam_pos, "", "CamPosWS"), (mask_xy, "", "Mid"), (noise, "", "Noise"), (p_pat, "", "Pattern"),
                                   (live_wear["RGB"], "", "LiveWearRGB"), (live_wear["A"], "", "LiveWearA"), (s_wear, "", "WearRGB"), (n_time, "", "TimeSec"),
                                   (p_wind, "", "Wind"), (shell_masks, "", "Masks"), (p_cond, "", "PitchCond"), (p_surf, "", "SurfType"),
                                   (make_scalar_param(mat, "ShellLayers", 16.0, -560, 740), "", "Layers"),
                                   (make_scalar_param(mat, "RainWater", 1.0, -560, 820), "", "RainWater"),
                                   (make_scalar_param(mat, "SoftWater", 1.0, -560, 900), "", "SoftWater")):
            if not mel.connect_material_expressions(node, output, march, name):
                raise RuntimeError(f"TurfMarch input {name} was not connected")
        blade_fine, blade_fine_a, blade_clump = (march, "Fine"), (march, "FineA"), (march, "Clump")
        shell_opacity, wpos = (march, "Hit"), march
        mat.set_editor_property("pixel_depth_offset_mode", unreal.PixelDepthOffsetMode.PDOM_ALONG_CAMERA_VECTOR)
    else:
        sheared_xy = make_custom_node(
            mat,
            -520,
            -120,
            unreal.CustomMaterialOutputType.CMOT_FLOAT2,
            ["WorldPos", "Pattern", "LiveWearRGB", "TimeSec", "Wind", "PitchCond", "SurfType"],
            f"""
        float h = saturate((WorldPos.z - 0.10) / 2.10);
        float2 p = WorldPos.xy;
        {_mowing_stripe_hlsl("p")}
        float2 bend = (LiveWearRGB.rg * 2.0 - 1.0);
        float gust = sin(p.x * 0.0022 + p.y * 0.0014 + TimeSec * 1.9) * 0.55
                   + sin(p.x * 0.0055 - p.y * 0.0040 + TimeSec * 3.1) * 0.35;
        float2 windVec = float2(0.85, 0.52) * gust * saturate(Wind) * 0.45;
        float bendH = pow(h, 1.35);
        return p - (mowDir * 1.05 + bend * 2.6 + windVec) * bendH;
        """,
            "TurfShellShearedXY",
        )
        mel.connect_material_expressions(wpos, "", sheared_xy, "WorldPos")
        mel.connect_material_expressions(p_pat, "", sheared_xy, "Pattern")
        mel.connect_material_expressions(live_wear["RGB"], "", sheared_xy, "LiveWearRGB")
        mel.connect_material_expressions(n_time, "", sheared_xy, "TimeSec")
        mel.connect_material_expressions(p_wind, "", sheared_xy, "Wind")
        mel.connect_material_expressions(p_cond, "", sheared_xy, "PitchCond")
        mel.connect_material_expressions(p_surf, "", sheared_xy, "SurfType")

        uv_fine = mel.create_material_expression(mat, unreal.MaterialExpressionDivide, -300, -180)
        uv_fine.set_editor_property("const_b", 44.0)
        mel.connect_material_expressions(sheared_xy, "", uv_fine, "A")

        uv_clump = mel.create_material_expression(mat, unreal.MaterialExpressionDivide, -300, -60)
        uv_clump.set_editor_property("const_b", 105.0)
        mel.connect_material_expressions(make_wandering_xy(mat, sheared_xy, -460, -60), "", uv_clump, "A")

        s_blade_fine = make_tex_sample(mat, tex["blade_noise"], -120, -200, st_lin, uv_fine)
        s_blade_clump = make_tex_sample(mat, tex["blade_noise"], -120, -40, st_lin, uv_clump)

        shell_opacity = make_custom_node(
            mat,
            140,
            160,
            unreal.CustomMaterialOutputType.CMOT_FLOAT1,
            ["WorldPos", "CamPosWS", "BladeFine", "BladeClump", "WearRGB", "LiveWearRGB", "LiveWearA", "Masks", "PitchCond", "SurfType", "RainWater"],
            f"""
        float is3G = step(1.5, SurfType) * step(SurfType, 2.5);
        float is4G = step(2.5, SurfType) * step(SurfType, 3.5);
        float isNonGrass = step(3.5, SurfType) * step(SurfType, 7.5);
        float isHybrid = step(7.5, SurfType);
        if (isNonGrass > 0.5 || Masks.w > 1.8) {{
            return 0.0;
        }}
        float2 pW = WorldPos.xy;
        {_pitch_wear_env_hlsl("pW")}
        {_wear_fbm_hlsl("pW")}
        float h = saturate((WorldPos.z - 0.10) / lerp(2.10, 0.95, is4G));
        float camDist = length(WorldPos - CamPosWS);
        float distMix = smoothstep(1600.0, 5200.0, camDist);
        float fineH = BladeFine.r;
        float clumpH = lerp(BladeClump.g, max(BladeClump.g, BladeFine.r * 0.90), 0.42);
        float tufts = (1.0 - distMix) * saturate(RainWater) * smoothstep(0.15, 0.55, smoothstep(0.18, 0.86, Masks.x));      // in water, see _turf_march_hlsl
        float bladeField = lerp(lerp(fineH, clumpH, distMix), BladeClump.g * 0.55 + BladeFine.r * 0.60, tufts);
        // 4G short carpet is dense and uniform; 3G has slightly open lower gaps revealing black rubber crumb
        bladeField = lerp(bladeField, saturate(bladeField * 0.55 + 0.48), is4G);
        bladeField *= lerp(1.0, 0.88, is3G * smoothstep(0.60, 0.05, h));

        float trample = LiveWearRGB.b;
        float wearSev = 1.0 - saturate(PitchCond);
        float effSev = wearSev * lerp(1.0, 0.34, isHybrid);
        float breakNoise = wearFbm * 0.62 + (BladeFine.r - 0.5) * 0.24 + (BladeClump.g - 0.5) * 0.18;
        float baldThresh = {BALD_THRESH};
        float hotspotBald = smoothstep(baldThresh - 0.26, baldThresh + 0.30, WearRGB.r + breakNoise * 0.46) * pitchWearEnv;
        float liveScale = lerp(1.05, 0.42, isHybrid);
        float mudWear = saturate(max(hotspotBald, {LIVE_BARE} * liveScale + breakNoise * 0.22 * step(0.08, {LIVE_BARE}))) * (1.0 - is3G - is4G);
        float yellowThin = saturate(smoothstep(0.14, 0.88, effSev * 1.05 + WearRGB.g * 0.42 + wearFbm * 0.24 - 0.34)) * {POOR_PITCH} * pitchWearEnv * (1.0 - is3G - is4G);
        float synthMat = saturate(WearRGB.r * wearSev * 0.55 * pitchWearEnv + LiveWearA * 0.35) * saturate(is3G + is4G);

        // Organic tuft breakup along worn margins: scatter surviving clumps smoothly instead of a hard contour line
        float tuftBreak = (BladeFine.r * 0.50 + BladeClump.g * 0.50 + (0.5 + wearFbm) * 0.35);
        float maxH = (1.0 - 0.42 * trample) * saturate(1.0 - mudWear * (1.18 - 0.42 * tuftBreak) - yellowThin * 0.20 - synthMat * 0.22);

        // Stadium packs lay their own grass, track and logos about 1 cm above ours from roughly 2 m outside the lines. Blades
        // taller than that poked through as blotches, so ours shorten to nothing before it.
        float outDist = length(max(abs(pW) - float2(5250.0, 3400.0), 0.0)) + (BladeClump.g - 0.5) * 60.0;
        maxH *= 1.0 - smoothstep(110.0, 190.0, outDist);

        float puddle = Masks.x;
        float puddleSub = smoothstep(0.18, 0.86, puddle);
        if (puddleSub > 0.02) {{
            float shallow = saturate(RainWater);
            float waterH = puddleSub * lerp(0.64, lerp(0.42, 0.48, distMix), shallow);
            if (h < waterH) {{
                return 0.0;
            }}
            maxH *= 1.0 - lerp(0.50 * smoothstep(0.25, 0.95, puddleSub), 0.14 * smoothstep(0.10, 0.50, puddleSub), shallow);
        }}

        float density = bladeField * maxH + distMix * (1.0 - h) * (1.0 - mudWear * 0.92) * (1.0 - puddleSub) * 0.14;
        return step(h * 0.86 + 0.04, density);
        """,
            "TurfShellOpacity",
        )
        mel.connect_material_expressions(wpos, "", shell_opacity, "WorldPos")
        mel.connect_material_expressions(cam_pos, "", shell_opacity, "CamPosWS")
        mel.connect_material_expressions(s_blade_fine, "RGB", shell_opacity, "BladeFine")
        mel.connect_material_expressions(s_blade_clump, "RGB", shell_opacity, "BladeClump")
        mel.connect_material_expressions(s_wear, "", shell_opacity, "WearRGB")
        mel.connect_material_expressions(live_wear["RGB"], "", shell_opacity, "LiveWearRGB")
        mel.connect_material_expressions(live_wear["A"], "", shell_opacity, "LiveWearA")
        mel.connect_material_expressions(shell_masks, "", shell_opacity, "Masks")
        mel.connect_material_expressions(p_cond, "", shell_opacity, "PitchCond")
        mel.connect_material_expressions(p_surf, "", shell_opacity, "SurfType")
        mel.connect_material_expressions(make_scalar_param(mat, "RainWater", 1.0, -560, 820), "", shell_opacity, "RainWater")
        blade_fine, blade_fine_a, blade_clump = (s_blade_fine, "RGB"), (s_blade_fine, "A"), (s_blade_clump, "RGB")
        shell_opacity = (shell_opacity, "")

    turf_calm = make_custom_node(mat, -120, 320, unreal.CustomMaterialOutputType.CMOT_FLOAT2, ["GroundXY", "CamPosWS"], TURF_CALM_HLSL, "TurfCalm")
    mel.connect_material_expressions(mask_xy, "", turf_calm, "GroundXY")
    mel.connect_material_expressions(cam_pos, "", turf_calm, "CamPosWS")

    shell_col = make_custom_node(
        mat,
        140,
        -180,
        unreal.CustomMaterialOutputType.CMOT_FLOAT3,
        [
            "WorldPos",
            "GroundXY",
            "CamVecWS",
            "BladeFine",
            "BladeClump",
            "G4Col",
            "WearRGB",
            "WearA",
            "SurfAggRGB",
            "LiveWearRGB",
            "LiveWearA",
            "Wetness",
            "Pattern",
            "TurfDesat",
            "TurfBright",
            "SnowCov",
            "Masks",
            "PitchCond",
            "SurfType",
            "TuftAmount",
            "Dirt",
            "TurfDrift",
            "Calm",
            "RainWater",
            "WetGrass",
            "Spots",
            "StripeTint",
        ],
        f"""
        float is3G = step(1.5, SurfType) * step(SurfType, 2.5);
        float is4G = step(2.5, SurfType) * step(SurfType, 3.5);
        float isHybrid = step(7.5, SurfType);
        float h = saturate((WorldPos.z - 0.10) / lerp(2.10, 0.95, is4G));
        h = lerp(h, Calm.y, Calm.x);
        float fineB = lerp(BladeFine.b, 0.5, Calm.x);
        float2 p = WorldPos.xy;
        float insidePitch = step(-5250.0, p.x) * step(p.x, 5250.0) * step(-3400.0, p.y) * step(p.y, 3400.0);

        float g4Lum = max(dot(G4Col.rgb, float3(0.299, 0.587, 0.114)), 0.08);
        float macroVar = clamp(g4Lum / 0.14, 0.78, 1.24);
        float3 rootTone = float3(0.018, 0.031, 0.004);
        float3 lushGreen = float3(0.046, 0.086, 0.012);
        float3 warmTip = float3(0.082, 0.120, 0.020);
        // Surface-specific chlorophyll / synthetic fiber palette
        lushGreen = lerp(lushGreen, float3(0.041, 0.088, 0.011), isHybrid);
        warmTip   = lerp(warmTip,   float3(0.074, 0.121, 0.018), isHybrid);
        rootTone  = lerp(rootTone,  float3(0.012, 0.044, 0.014), is3G);
        lushGreen = lerp(lushGreen, float3(0.026, 0.108, 0.030), is3G);
        warmTip   = lerp(warmTip,   float3(0.044, 0.132, 0.036), is3G);
        rootTone  = lerp(rootTone,  float3(0.014, 0.056, 0.028), is4G);
        lushGreen = lerp(lushGreen, float3(0.020, 0.096, 0.044), is4G);
        warmTip   = lerp(warmTip,   float3(0.034, 0.114, 0.052), is4G);

        float3 bladeCol = lerp(rootTone, lushGreen, smoothstep(0.0, 0.52, h));
        bladeCol = lerp(bladeCol, warmTip, smoothstep(0.52, 1.0, h) * (0.35 + 0.50 * fineB));
        bladeCol *= lerp(lerp(0.88, 1.14, macroVar), 1.0, saturate(is3G + is4G) * 0.65);
        bladeCol *= lerp(0.92, 1.08, WearRGB.g);
        bladeCol *= lerp(0.90, 1.10, lerp(BladeClump.b, 0.5, Calm.x));

        {_mowing_stripe_hlsl("p", dirt=True)}
        float2 camXY = CamVecWS.xy / max(length(CamVecWS.xy), 1e-4);
        float viewDotMow = dot(camXY, mowDir);
        float grazing = pow(1.0 - saturate(abs(CamVecWS.z)), 2.2);

        {TIRED_HLSL}
        {_stripe_gain_hlsl("StripeTint * lerp(0.19, 0.07, is3G) * (1.0 - is4G * 0.75)")}
        bladeCol *= lerp(1.0, stripeGain, insidePitch + (1.0 - insidePitch) * 0.35);
        bladeCol += grazing * h * 0.008 * float3(0.40, 0.50, 0.24);

        // 7-tier chlorosis yellowing & muddy scuff matching BroadcastTurf soilLoam (zero dark contour ring!)
        {_pitch_wear_env_hlsl("p")}
        {_wear_fbm_hlsl("p")}
        float wearSev = 1.0 - saturate(PitchCond);
        float effSev = wearSev * lerp(1.0, 0.34, isHybrid);
        float yellowAmt = saturate(smoothstep(0.14, 0.88, effSev * 1.05 + WearRGB.g * 0.42 + wearFbm * 0.24 - 0.34)) * {POOR_PITCH} * pitchWearEnv * (1.0 - is3G - is4G);
        bladeCol = lerp(bladeCol, float3(0.080, 0.072, 0.026) * lerp(0.88, 1.14, BladeFine.b), yellowAmt * 0.62);
        {_tired_grass_hlsl("bladeCol")}
        bladeCol *= 1.0 + 0.16 * wearFbm;
        {_tufts_hlsl("GroundXY")}
        bladeCol *= tuftGain;
        {_drift_hlsl("p")}
        bladeCol *= driftGain;

        float trample = LiveWearRGB.b;
        float breakNoise = wearFbm * 0.62 + (BladeFine.r - 0.5) * 0.24 + (BladeClump.g - 0.5) * 0.18;
        float baldThresh = {BALD_THRESH};
        float hotspotEdge = smoothstep(baldThresh - 0.28, baldThresh + 0.28, WearRGB.r + breakNoise * 0.46) * pitchWearEnv;
        float scuff = saturate(max(hotspotEdge, {LIVE_BARE} * lerp(1.05, 0.42, isHybrid)) + (BladeFine.r - 0.5) * 0.22 * step(0.08, {LIVE_BARE} + hotspotEdge)) * (1.0 - is3G - is4G);
        scuff = max(scuff, thinSoil);
        {_mud_rag_hlsl("scuff")}
        bladeCol = lerp(bladeCol, mudCol, mudRag * 0.92);

        float synthTraffic = saturate(WearRGB.r * wearSev * 0.90 * pitchWearEnv + LiveWearA * 0.55);
        // 3G black rubber crumb pellets visible between lower/mid blades and kicked up in worn zones
        float crumbGranule = smoothstep(0.32, 0.66, SurfAggRGB.b + (frac(sin(dot(floor(p * 0.55), float2(41.3, 289.1))) * 43758.5) - 0.5) * 0.32);
        float crumbVis = max(SurfAggRGB.b * 1.4, crumbGranule * 0.85) * smoothstep(0.68, 0.08, h) * (0.95 + 0.65 * synthTraffic);
        bladeCol = lerp(bladeCol, float3(0.008, 0.009, 0.011), saturate(crumbVis * 1.35) * is3G);
        bladeCol = lerp(bladeCol, float3(0.038, 0.064, 0.034), synthTraffic * 0.28 * is3G);
        bladeCol = lerp(bladeCol, float3(0.038, 0.108, 0.056), synthTraffic * 0.34 * is4G);
        bladeCol *= (1.0 - 0.16 * trample);

        bladeCol *= (1.0 - 0.22 * saturate(Wetness) - 0.06 * Masks.x - 0.22 * mudRag * saturate(Wetness));
        bladeCol *= {wet_grass.colour("bladeCol", "(1.0 - mudRag * 0.92) * (1.0 - 0.7 * saturate(is3G + is4G))")};
        float lum = dot(bladeCol, float3(0.299, 0.587, 0.114));
        bladeCol = lerp(bladeCol, float3(lum, lum, lum), saturate(TurfDesat)) * TurfBright;

        {_snow_on_blades_hlsl("bladeCol", "h", "BladeFine.b", "Calm.x")}

        float2 ap = abs(p);
        float aa = max(1.4, length(fwidth(GroundXY)) * 0.80);
        float jitter = (BladeFine.r - 0.5) * 3.6 + (BladeClump.g - 0.5) * 1.4;
        float hw = 5.0 + jitter;
        {_pitch_chalk_sdf_hlsl()}
        float rawLine = (1.0 - smoothstep(hw - aa, hw + aa, d)) * insidePitch;
        float snowLines = saturate(SnowCov * 10.0);     // in snow the lines are swept and painted orange
        float paintHold = smoothstep(0.16, 0.42, h) * (1.0 - smoothstep(0.15, 0.72, scuff) * 0.88) * saturate(0.62 + 0.55 * BladeFine.r) * saturate(0.80 + 0.45 * wearFbm);
        float3 lineCol = lerp(float3(0.50, 0.52, 0.48), float3(0.94, 0.43, 0.08), snowLines);
        paintHold = lerp(paintHold, 0.95, snowLines * (1.0 - saturate(mudRag * 1.2)));
        // Soaked blades: darker from above, pale at a low angle, where the water between them mirrors the sky.
        float soaked = smoothstep(0.08, 0.60, Masks.x) * saturate(RainWater);
        float lowAngle = pow(1.0 - saturate(abs(CamVecWS.z)), 3.0);
        bladeCol = lerp(bladeCol * (1.0 - 0.24 * soaked), float3(0.125, 0.165, 0.110), soaked * lowAngle * 0.45 * (1.0 - 0.35 * {wet_grass.SOAKED}) * saturate(3.0 * fineB - 0.7));
        return lerp(bladeCol, lineCol, rawLine * paintHold);
        """,
        "TurfShellColor",
    )
    mel.connect_material_expressions(wpos, "", shell_col, "WorldPos")
    mel.connect_material_expressions(mask_xy, "", shell_col, "GroundXY")
    mel.connect_material_expressions(turf_calm, "", shell_col, "Calm")
    mel.connect_material_expressions(cam_vec_ws, "", shell_col, "CamVecWS")
    mel.connect_material_expressions(*blade_fine, shell_col, "BladeFine")
    mel.connect_material_expressions(*blade_clump, shell_col, "BladeClump")
    mel.connect_material_expressions(make_scalar_param(mat, "TurfDrift", 1.0, -300, 20), "", shell_col, "TurfDrift")
    mel.connect_material_expressions(s_g4_col, "RGB", shell_col, "G4Col")
    mel.connect_material_expressions(s_wear, "", shell_col, "WearRGB")
    mel.connect_material_expressions(s_wear_mask, "A", shell_col, "WearA")
    mel.connect_material_expressions(s_agg, "RGB", shell_col, "SurfAggRGB")
    mel.connect_material_expressions(live_wear["RGB"], "", shell_col, "LiveWearRGB")
    mel.connect_material_expressions(live_wear["A"], "", shell_col, "LiveWearA")
    mel.connect_material_expressions(p_wet, "", shell_col, "Wetness")
    mel.connect_material_expressions(p_pat, "", shell_col, "Pattern")
    mel.connect_material_expressions(p_desat, "", shell_col, "TurfDesat")
    mel.connect_material_expressions(p_bright, "", shell_col, "TurfBright")
    mel.connect_material_expressions(p_snow, "", shell_col, "SnowCov")
    mel.connect_material_expressions(shell_masks, "", shell_col, "Masks")
    mel.connect_material_expressions(p_cond, "", shell_col, "PitchCond")
    mel.connect_material_expressions(p_surf, "", shell_col, "SurfType")
    mel.connect_material_expressions(p_tuft, "", shell_col, "TuftAmount")
    mel.connect_material_expressions(make_scalar_param(mat, "RainWater", 1.0, -300, 120), "", shell_col, "RainWater")
    p_wet_grass = make_scalar_param(mat, "WetGrass", 0.0, -300, 220)
    mel.connect_material_expressions(p_wet_grass, "", shell_col, "WetGrass")
    mel.connect_material_expressions(make_scalar_param(mat, "Spots", 1.0, -300, 300), "", shell_col, "Spots")
    mel.connect_material_expressions(make_scalar_param(mat, "StripeTint", 1.0, -300, 380), "", shell_col, "StripeTint")
    mel.connect_material_expressions(s_dirt, "", shell_col, "Dirt")

    shell_col = add_grass_warmth(mat, shell_col, 360, -240)

    shell_rgh = make_custom_node(
        mat,
        140,
        20,
        unreal.CustomMaterialOutputType.CMOT_FLOAT1,
        ["WorldPos", "Calm", "Wetness", "Masks", "BladeFine", "RainWater"],
        """
        float h = saturate((WorldPos.z - 0.10) / 2.10);
        h = lerp(h, Calm.y, Calm.x);
        float dryRgh = lerp(0.92, 0.76, h) + (BladeFine.b - 0.5) * 0.06;
        // Keep wet grass blades fibrous (~0.42) so floodlights don't turn whole stripes into white plastic glare
        float wetRgh = lerp(dryRgh, 0.42, saturate(Wetness) * 0.78);
        // A film of water on the blades that stand in it: a soft sheen over the puddle, not only glints between them. Not the same on
        // every blade, otherwise it looks like mist from close up.
        float film = smoothstep(0.15, 0.80, Masks.x) * saturate(RainWater) * saturate(3.0 * BladeFine.b - 0.9);
        wetRgh = lerp(wetRgh, 0.38, film);
        return clamp(lerp(wetRgh, 0.72, max(Masks.y, Masks.z)), 0.34, 0.94);
        """,
        "TurfShellRoughness",
    )
    mel.connect_material_expressions(wpos, "", shell_rgh, "WorldPos")
    mel.connect_material_expressions(turf_calm, "", shell_rgh, "Calm")
    mel.connect_material_expressions(p_wet, "", shell_rgh, "Wetness")
    mel.connect_material_expressions(shell_masks, "", shell_rgh, "Masks")
    mel.connect_material_expressions(*blade_fine, shell_rgh, "BladeFine")
    mel.connect_material_expressions(make_scalar_param(mat, "RainWater", 1.0, -100, 140), "", shell_rgh, "RainWater")

    shell_ao = make_custom_node(
        mat,
        140,
        300,
        unreal.CustomMaterialOutputType.CMOT_FLOAT1,
        ["WorldPos", "Calm", "LiveWearRGB", "Masks", "LampShare"],
        """
        float h = saturate((WorldPos.z - 0.10) / 2.10);
        h = lerp(h, Calm.y, Calm.x);
        float ao = lerp(0.16, 1.0, pow(h, 0.78)) * (1.0 - 0.20 * LiveWearRGB.b);
        ao = lerp(ao, max(ao, 0.85), Masks.y);          // a thick fleck fills the gaps between the blades
        return lerp(ao, 1.0, LampShare);                // the blades do not shade each other from a lamp, stored or not
        """,
        "TurfShellAO",
    )
    mel.connect_material_expressions(wpos, "", shell_ao, "WorldPos")
    mel.connect_material_expressions(turf_calm, "", shell_ao, "Calm")
    mel.connect_material_expressions(live_wear["RGB"], "", shell_ao, "LiveWearRGB")
    mel.connect_material_expressions(shell_masks, "", shell_ao, "Masks")
    mel.connect_material_expressions(make_scalar_param(mat, "StoredLampShare", 0.0, 0, 380), "", shell_ao, "LampShare")

    shell_sub = make_custom_node(
        mat,
        360,
        -80,
        unreal.CustomMaterialOutputType.CMOT_FLOAT3,
        ["WorldPos", "Calm", "BaseCol"],
        """
        float h = saturate((WorldPos.z - 0.10) / 2.10);
        h = lerp(h, Calm.y, Calm.x);
        return BaseCol * lerp(0.06, 0.24, h);
        """,
        "TurfShellSubsurface",
    )
    mel.connect_material_expressions(wpos, "", shell_sub, "WorldPos")
    mel.connect_material_expressions(turf_calm, "", shell_sub, "Calm")
    mel.connect_material_expressions(shell_col, "", shell_sub, "BaseCol")

    shell_nrm = make_custom_node(
        mat,
        140,
        420,
        unreal.CustomMaterialOutputType.CMOT_FLOAT3,
        ["WorldPos", "Calm", "Pattern", "BladeFine", "BladeFineA", "LiveWearRGB", "Wetness", "PitchCond", "SurfType", "Dirt", "WetGrass"],
        f"""
        float h = saturate((WorldPos.z - 0.10) / 2.10);
        h = lerp(h, Calm.y, Calm.x);
        {_mowing_stripe_hlsl("WorldPos.xy", dirt=True)}
        float2 jitter = float2(BladeFine.b - 0.5, BladeFineA - 0.5) * 0.42;
        float2 bend = (LiveWearRGB.rg * 2.0 - 1.0) * 0.35;
        // Wet blades clump and lose their lean; with the full lean one stripe mirrored the floodlights and the next did not.
        // Since the wet blades mirror less (wet_grass.py) they can keep it, and the stripes stay as clear as on a dry pitch.
        return normalize(float3((mowDir * 0.14 * (1.0 - 0.75 * saturate(Wetness) * (1.0 - {wet_grass.SOAKED})) + jitter + bend) * h, 1.0));
        """,
        "TurfShellNormal",
    )
    mel.connect_material_expressions(wpos, "", shell_nrm, "WorldPos")
    mel.connect_material_expressions(turf_calm, "", shell_nrm, "Calm")
    mel.connect_material_expressions(p_pat, "", shell_nrm, "Pattern")
    mel.connect_material_expressions(p_cond, "", shell_nrm, "PitchCond")
    mel.connect_material_expressions(p_surf, "", shell_nrm, "SurfType")
    mel.connect_material_expressions(s_dirt, "", shell_nrm, "Dirt")
    mel.connect_material_expressions(p_wet, "", shell_nrm, "Wetness")
    mel.connect_material_expressions(p_wet_grass, "", shell_nrm, "WetGrass")
    mel.connect_material_expressions(*blade_fine, shell_nrm, "BladeFine")
    mel.connect_material_expressions(*blade_fine_a, shell_nrm, "BladeFineA")
    mel.connect_material_expressions(live_wear["RGB"], "", shell_nrm, "LiveWearRGB")

    c_met = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, 360, 120)
    c_met.set_editor_property("r", 0.0)
    c_spec, shell_sub = grass_against_sun.apply(globals(), mat, cam_vec_ws, shell_sub, 0.20, grass_against_sun.THROUGH, 360, 500)
    c_spec = wet_grass.shine(globals(), mat, c_spec, shell_col, p_wet, p_wet_grass, p_surf, blade_fine, (turf_calm, ""), (shell_masks, ""), 620, 500)

    if one_pass:
        # Python has no name for the pixel depth offset of a material, but this node has a pin for it.
        attrs = mel.create_material_expression(mat, unreal.MaterialExpressionMakeMaterialAttributes, 620, 0)
        for node, output, pin in ((shell_col, "", "BaseColor"), (shell_rgh, "", "Roughness"), (shell_nrm, "", "Normal"), (shell_ao, "", "AmbientOcclusion"),
                                  (*shell_opacity, "OpacityMask"), (c_met, "", "Metallic"), (c_spec, "", "Specular"), (shell_sub, "", "SubsurfaceColor"),
                                  (march, "Depth", "PixelDepthOffset")):
            if not mel.connect_material_expressions(node, output, attrs, pin):
                raise RuntimeError(f"{pin} was not connected")
        mat.set_editor_property("use_material_attributes", True)
        if not mel.connect_material_property(attrs, "", unreal.MaterialProperty.MP_MATERIAL_ATTRIBUTES):
            raise RuntimeError("the material attributes were not connected")
    else:
        mel.connect_material_property(shell_col, "", unreal.MaterialProperty.MP_BASE_COLOR)
        mel.connect_material_property(shell_rgh, "", unreal.MaterialProperty.MP_ROUGHNESS)
        mel.connect_material_property(shell_nrm, "", unreal.MaterialProperty.MP_NORMAL)
        mel.connect_material_property(shell_ao, "", unreal.MaterialProperty.MP_AMBIENT_OCCLUSION)
        mel.connect_material_property(*shell_opacity, unreal.MaterialProperty.MP_OPACITY_MASK)
        mel.connect_material_property(c_met, "", unreal.MaterialProperty.MP_METALLIC)
        mel.connect_material_property(c_spec, "", unreal.MaterialProperty.MP_SPECULAR)
        mel.connect_material_property(shell_sub, "", unreal.MaterialProperty.MP_SUBSURFACE_COLOR)

    mat.set_editor_property("used_with_static_lighting", True)
    mel.recompile_material(mat)
    unreal.EditorAssetLibrary.save_asset(path)
    return mat



def build_turf_clump_material(tex: dict[str, unreal.Texture2D], path: str = f"{MAT_PKG}/M_Gate3_TurfClump3D") -> unreal.Material:
    """Real 3D instanced grass blade clumps with VS WPO mowing/player-bend/wind/distance-fade. The plugin draws its own copy (build_turf_tufts.py)."""
    mel = unreal.MaterialEditingLibrary
    mat = ensure_clean_asset(path, unreal.Material, unreal.MaterialFactoryNew())
    reset_material_graph(mat)
    mat.set_editor_property("blend_mode", unreal.BlendMode.BLEND_OPAQUE)
    mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_TWO_SIDED_FOLIAGE)
    mat.set_editor_property("two_sided", True)
    mat.set_editor_property("tangent_space_normal", False)
    mat.set_editor_property("used_with_instanced_static_meshes", True)

    uv0 = mel.create_material_expression(mat, unreal.MaterialExpressionTextureCoordinate, -1350, -320)
    uv0.set_editor_property("coordinate_index", 0)
    obj_pos = mel.create_material_expression(mat, unreal.MaterialExpressionObjectPositionWS, -1350, -180)
    wpos = mel.create_material_expression(mat, unreal.MaterialExpressionWorldPosition, -1350, -60)
    cam_pos = mel.create_material_expression(mat, unreal.MaterialExpressionCameraPositionWS, -1350, 60)
    cam_vec_ws = mel.create_material_expression(mat, unreal.MaterialExpressionCameraVectorWS, -1350, 180)
    n_time = mel.create_material_expression(mat, unreal.MaterialExpressionTime, -1350, 300)

    obj_xy = mel.create_material_expression(mat, unreal.MaterialExpressionComponentMask, -1120, -180)
    obj_xy.set_editor_property("r", True)
    obj_xy.set_editor_property("g", True)
    obj_xy.set_editor_property("b", False)
    mel.connect_material_expressions(obj_pos, "", obj_xy, "")

    wpos_xy = mel.create_material_expression(mat, unreal.MaterialExpressionComponentMask, -1120, -60)
    wpos_xy.set_editor_property("r", True)
    wpos_xy.set_editor_property("g", True)
    wpos_xy.set_editor_property("b", False)
    mel.connect_material_expressions(wpos, "", wpos_xy, "")

    uv_pitch_vs = make_custom_node(
        mat,
        -920,
        -180,
        unreal.CustomMaterialOutputType.CMOT_FLOAT2,
        ["WorldXY"],
        "return clamp((WorldXY + float2(5300.0, 3950.0)) / float2(10600.0, 7900.0), float2(0.0005, 0.0005), float2(0.9995, 0.9995));",
        "ClumpPitchUV_VS",
    )
    mel.connect_material_expressions(obj_xy, "", uv_pitch_vs, "WorldXY")

    st_col = unreal.MaterialSamplerType.SAMPLERTYPE_COLOR
    st_lin = unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR

    live_vs = make_live_wear(mat, tex, uv_pitch_vs, -680, -200, vertex=True)

    uv_pitch_ps = make_custom_node(
        mat,
        -920,
        -40,
        unreal.CustomMaterialOutputType.CMOT_FLOAT2,
        ["WorldXY"],
        "return clamp((WorldXY + float2(5300.0, 3950.0)) / float2(10600.0, 7900.0), float2(0.0005, 0.0005), float2(0.9995, 0.9995));",
        "ClumpPitchUV_PS",
    )
    mel.connect_material_expressions(wpos_xy, "", uv_pitch_ps, "WorldXY")

    live_ps = make_live_wear(mat, tex, uv_pitch_ps, -680, -40)

    uv_macro = mel.create_material_expression(mat, unreal.MaterialExpressionDivide, -920, 80)
    uv_macro.set_editor_property("const_b", 1350.0)
    mel.connect_material_expressions(wpos_xy, "", uv_macro, "A")

    s_wear, _, s_patch, p_shift = make_wear_here(mat, tex, wpos_xy, uv_pitch_ps, -680, 100)
    s_dirt = make_dirt(mat, tex, wpos_xy, s_patch, p_shift, -680, 900)
    s_wear_vs = make_wear_here(mat, tex, obj_xy, uv_pitch_vs, -680, -560, vertex=True)[0]
    s_g4_col = make_tex_sample(mat, tex["g4_col"], -680, 220, st_col, uv_macro)

    uv_agg = mel.create_material_expression(mat, unreal.MaterialExpressionDivide, -920, 220)
    uv_agg.set_editor_property("const_b", 48.0)
    mel.connect_material_expressions(wpos_xy, "", uv_agg, "A")
    s_agg = make_tex_sample(mat, tex["surf_agg"], -680, 320, st_lin, uv_agg)
    s_agg.set_editor_property("sampler_source", _shared_wrap_sampler_mode())

    p_wet = make_scalar_param(mat, "WetnessStrength", 0.0, -680, 420)
    p_pat = make_scalar_param(mat, "PitchPattern", 0.0, -680, 480)
    p_desat = make_scalar_param(mat, "TurfDesaturation", 0.06, -680, 540)
    p_bright = make_scalar_param(mat, "TurfBrightness", 1.0, -680, 600)
    p_snow = make_scalar_param(mat, "SnowCoverage", 0.0, -680, 660)
    p_wind = make_scalar_param(mat, "WindStrength", 0.25, -680, 720)
    p_cond = make_scalar_param(mat, "PitchCondition", 0.95, -460, 660)
    p_surf = make_scalar_param(mat, "PitchSurfaceType", 1.0, -460, 720)

    clump_wpo = make_custom_node(
        mat,
        -240,
        -260,
        unreal.CustomMaterialOutputType.CMOT_FLOAT3,
        ["UV", "ObjPosWS", "CamPosWS", "LiveWearRGB", "LiveWearA", "WearRGB", "Pattern", "Wetness", "TimeSec", "Wind", "PitchCond", "SurfType"],
        f"""
        // UV.x = 0 at root -> 1 at tip (U is never flipped by OBJ import)
        float tip = saturate(UV.x);
        float tip2 = tip * tip;
        float2 p = ObjPosWS.xy;
        {_mowing_stripe_hlsl("p")}

        float is3G = step(1.5, SurfType) * step(SurfType, 2.5);
        float is4G = step(2.5, SurfType) * step(SurfType, 3.5);
        float isNonGrass = step(3.5, SurfType) * step(SurfType, 7.5);
        float isHybrid = step(7.5, SurfType);
        float wearSev = 1.0 - saturate(PitchCond);
        float effSev = wearSev * lerp(1.0, 0.34, isHybrid);

        {_pitch_wear_env_hlsl("p")}
        {_wear_fbm_hlsl("p")}
        float2 bend = (LiveWearRGB.rg * 2.0 - 1.0);
        float trample = LiveWearRGB.b;
        float clumpRand = frac(sin(dot(floor(p * 0.08), float2(12.9898, 78.233))) * 43758.5453);
        float baldThresh = {BALD_THRESH};
        float hotspotBald = smoothstep(baldThresh - 0.26, baldThresh + 0.30, WearRGB.r + wearFbm * 0.38 + (clumpRand - 0.5) * 0.28) * pitchWearEnv;
        float mudWear = saturate(max(hotspotBald, {LIVE_BARE} * lerp(1.05, 0.42, isHybrid))) * (1.0 - is3G - is4G);
        float yellowShort = saturate(smoothstep(0.14, 0.88, effSev * 1.05 + WearRGB.g * 0.42 + wearFbm * 0.24 - 0.34)) * {POOR_PITCH} * pitchWearEnv * (1.0 - is3G - is4G);
        float synthMat = saturate(WearRGB.r * wearSev * 0.55 * pitchWearEnv + LiveWearA * 0.35) * is3G;
        // Open ~22% of 3G clumps slightly so the black SBR rubber-crumb infill peers between upright fibres
        float g3InfillGap = is3G * step(0.78, clumpRand) * 1.65;

        float gust = sin(p.x * 0.0024 + p.y * 0.0015 + TimeSec * 2.0) * 0.55
                   + sin(p.x * 0.0060 - p.y * 0.0042 + TimeSec * 3.3) * 0.35;
        float2 windVec = float2(0.85, 0.52) * gust * saturate(Wind) * lerp(0.65, 0.25, is3G);

        float camDist = length(ObjPosWS - CamPosWS);
        float fadeSink = smoothstep(1600.0, 2900.0, camDist);

        // Exact puddleField match with BroadcastTurfMasks & TurfShellMasks
        {_puddle_fbm_hlsl("p")}
        float puddleBias = lerp(wearSev * WearRGB.r * 0.16, -0.08, saturate(is3G + is4G));
        float puddleField = saturate(fbm * 0.72 + WearRGB.b * 0.36 + puddleBias);
        float puddleMask = smoothstep(0.64, 0.82, puddleField) * smoothstep(0.30, 0.90, saturate(Wetness));
        float puddleSub = smoothstep(0.18, 0.88, puddleMask);
        float keepThresh = lerp(0.84, 0.95, smoothstep(0.35, 0.80, puddleSub));
        float puddleSink = puddleSub * lerp(5.6, 1.9, step(keepThresh, clumpRand));

        // Sink completely on non-grass / 4G carpet or bald mud cores
        float hideSurface = saturate(isNonGrass + is4G) * 6.0;
        float sinkZ = -tip * (1.55 * trample + 5.2 * mudWear + 0.95 * yellowShort + 0.85 * synthMat + g3InfillGap + puddleSink + 4.4 * fadeSink + hideSurface);
        float2 xyOff = (mowDir * lerp(0.85, 0.35, is3G) + bend * 2.8 + windVec) * tip2 * (1.0 - fadeSink) * (1.0 - saturate(isNonGrass + is4G));
        return float3(xyOff.x, xyOff.y, sinkZ);
        """,
        "TurfClumpWPO",
    )
    mel.connect_material_expressions(uv0, "", clump_wpo, "UV")
    mel.connect_material_expressions(obj_pos, "", clump_wpo, "ObjPosWS")
    mel.connect_material_expressions(cam_pos, "", clump_wpo, "CamPosWS")
    mel.connect_material_expressions(live_vs["RGB"], "", clump_wpo, "LiveWearRGB")
    mel.connect_material_expressions(live_vs["A"], "", clump_wpo, "LiveWearA")
    mel.connect_material_expressions(s_wear_vs, "", clump_wpo, "WearRGB")
    mel.connect_material_expressions(p_pat, "", clump_wpo, "Pattern")
    mel.connect_material_expressions(p_wet, "", clump_wpo, "Wetness")
    mel.connect_material_expressions(n_time, "", clump_wpo, "TimeSec")
    mel.connect_material_expressions(p_wind, "", clump_wpo, "Wind")
    mel.connect_material_expressions(p_cond, "", clump_wpo, "PitchCond")
    mel.connect_material_expressions(p_surf, "", clump_wpo, "SurfType")

    clump_col = make_custom_node(
        mat,
        -240,
        20,
        unreal.CustomMaterialOutputType.CMOT_FLOAT3,
        ["UV", "WorldXY", "CamVecWS", "G4Col", "WearRGB", "SurfAggRGB", "LiveWearRGB", "LiveWearA", "Wetness", "Pattern", "TurfDesat", "TurfBright", "SnowCov", "PitchCond", "SurfType", "Dirt", "SnowAround", "WetGrass", "Spots", "StripeTint"],
        f"""
        float is3G = step(1.5, SurfType) * step(SurfType, 2.5);
        float isHybrid = step(7.5, SurfType);
        float tip = saturate(UV.x);
        float2 p = WorldXY;
        float insidePitch = step(-5250.0, p.x) * step(p.x, 5250.0) * step(-3400.0, p.y) * step(p.y, 3400.0);
        float g4Lum = max(dot(G4Col.rgb, float3(0.299, 0.587, 0.114)), 0.08);
        float macroVar = clamp(g4Lum / 0.14, 0.78, 1.24);
        float bladeHash = frac(sin(dot(floor(p * 0.45), float2(12.9898, 78.233))) * 43758.5453);

        float3 rootTone = float3(0.018, 0.031, 0.004);
        float3 lushGreen = float3(0.046, 0.086, 0.012);
        float3 warmTip = float3(0.082, 0.121, 0.020);
        lushGreen = lerp(lushGreen, float3(0.041, 0.088, 0.011), isHybrid);
        warmTip   = lerp(warmTip,   float3(0.074, 0.121, 0.018), isHybrid);
        rootTone  = lerp(rootTone,  float3(0.012, 0.044, 0.014), is3G);
        lushGreen = lerp(lushGreen, float3(0.026, 0.108, 0.030), is3G);
        warmTip   = lerp(warmTip,   float3(0.044, 0.132, 0.036), is3G);

        float3 col = lerp(rootTone, lushGreen, smoothstep(0.0, 0.48, tip));
        col = lerp(col, warmTip, smoothstep(0.48, 1.0, tip) * (0.35 + 0.55 * bladeHash));
        col *= lerp(lerp(0.88, 1.14, macroVar), 1.0, is3G * 0.65) * lerp(0.92, 1.08, WearRGB.g);

        {_mowing_stripe_hlsl("p", dirt=True)}
        float2 camXY = CamVecWS.xy / max(length(CamVecWS.xy), 1e-4);
        float viewDotMow = dot(camXY, mowDir);
        float grazing = pow(1.0 - saturate(abs(CamVecWS.z)), 2.2);

        {TIRED_HLSL}
        {_stripe_gain_hlsl("StripeTint * lerp(0.13, 0.05, is3G)")}
        col *= lerp(1.0, stripeGain, insidePitch + (1.0 - insidePitch) * 0.35);
        col += grazing * tip * 0.008 * float3(0.40, 0.50, 0.24);

        {_pitch_wear_env_hlsl("p")}
        {_wear_fbm_hlsl("p")}
        float wearSev = 1.0 - saturate(PitchCond);
        float effSev = wearSev * lerp(1.0, 0.34, isHybrid);
        float yellowAmt = saturate(smoothstep(0.14, 0.88, effSev * 1.05 + WearRGB.g * 0.42 + wearFbm * 0.24 - 0.34)) * {POOR_PITCH} * pitchWearEnv * (1.0 - is3G);
        col = lerp(col, float3(0.080, 0.072, 0.026) * lerp(0.88, 1.14, bladeHash), yellowAmt * 0.62);
        {_tired_grass_hlsl("col")}
        col *= 1.0 + 0.16 * wearFbm;

        float baldThresh = {BALD_THRESH};
        float hotspotEdge = smoothstep(baldThresh - 0.28, baldThresh + 0.28, WearRGB.r + wearFbm * 0.38 + (bladeHash - 0.5) * 0.28) * pitchWearEnv;
        float scuff = saturate(max(hotspotEdge, {LIVE_BARE} * lerp(1.05, 0.42, isHybrid)) + (bladeHash - 0.5) * 0.22 * step(0.08, {LIVE_BARE} + hotspotEdge)) * (1.0 - is3G);
        scuff = max(scuff, thinSoil);
        {_mud_rag_hlsl("scuff")}
        col = lerp(col, mudCol, mudRag * 0.92);

        // 3G black SBR rubber-crumb infill granules clearly clinging to lower 45% of synthetic roots
        float crumbGranule = smoothstep(0.28, 0.62, SurfAggRGB.b + (bladeHash - 0.5) * 0.35);
        float crumbVis = max(SurfAggRGB.b * 1.5, crumbGranule * 0.92) * smoothstep(0.58, 0.04, tip) * (1.0 + 0.50 * wearSev * WearRGB.r);
        col = lerp(col, float3(0.007, 0.008, 0.010), saturate(crumbVis * 1.45) * is3G);

        col *= (1.0 - 0.16 * LiveWearRGB.b);
        col *= (1.0 - 0.22 * saturate(Wetness) - 0.22 * mudRag * saturate(Wetness));
        col *= {wet_grass.colour("col", "(1.0 - mudRag * 0.92) * (1.0 - 0.7 * is3G)")};
        float lum = dot(col, float3(0.299, 0.587, 0.114));
        col = lerp(col, float3(lum, lum, lum), saturate(TurfDesat)) * TurfBright;

        // The same flecks as on the layers. These blades are close, so every size of them shows.
        float3 snowAreas = 0.5;
        if (SnowCov > 0.002) {{
            {_puddle_fbm_hlsl("p")}
            snowAreas = float3(n1, n2, n3);
        }}
        {_snow_hlsl("p", "0.3", "snowAreas")}
        float4 snowHere = float4(0.0, snowLie, snowDust, snowRaw);
        {_snow_on_blades_hlsl("col", "tip * 0.85", "bladeHash", "0.0", "snowHere")}

        float2 ap = abs(p);
        float aa = 1.4;
        float hw = 5.6 + (bladeHash - 0.5) * 2.4;
        {_pitch_chalk_sdf_hlsl()}
        float rawLine = (1.0 - smoothstep(hw - aa, hw + aa, d)) * insidePitch;
        float paintHold = smoothstep(0.18, 0.45, tip) * (1.0 - smoothstep(0.15, 0.72, scuff) * 0.88) * saturate(0.76 + 0.36 * bladeHash) * saturate(0.80 + 0.45 * wearFbm);
        float snowLines = saturate(SnowCov * 10.0);
        paintHold = lerp(paintHold, 0.95, snowLines * (1.0 - saturate(mudRag * 1.2)));
        float3 lineCol = lerp(float3(0.60, 0.615, 0.565), float3(0.94, 0.43, 0.08), snowLines);
        return lerp(col, lineCol, rawLine * paintHold);
        """,
        "TurfClumpColor",
    )
    mel.connect_material_expressions(uv0, "", clump_col, "UV")
    mel.connect_material_expressions(wpos_xy, "", clump_col, "WorldXY")
    mel.connect_material_expressions(cam_vec_ws, "", clump_col, "CamVecWS")
    mel.connect_material_expressions(s_g4_col, "RGB", clump_col, "G4Col")
    mel.connect_material_expressions(s_wear, "", clump_col, "WearRGB")
    mel.connect_material_expressions(s_dirt, "", clump_col, "Dirt")
    mel.connect_material_expressions(s_agg, "RGB", clump_col, "SurfAggRGB")
    mel.connect_material_expressions(live_ps["RGB"], "", clump_col, "LiveWearRGB")
    mel.connect_material_expressions(live_ps["A"], "", clump_col, "LiveWearA")
    mel.connect_material_expressions(p_wet, "", clump_col, "Wetness")
    p_wet_grass = make_scalar_param(mat, "WetGrass", 0.0, -680, 820)
    mel.connect_material_expressions(p_wet_grass, "", clump_col, "WetGrass")
    mel.connect_material_expressions(make_scalar_param(mat, "Spots", 1.0, -680, 900), "", clump_col, "Spots")
    mel.connect_material_expressions(make_scalar_param(mat, "StripeTint", 1.0, -680, 980), "", clump_col, "StripeTint")
    mel.connect_material_expressions(p_pat, "", clump_col, "Pattern")
    mel.connect_material_expressions(p_desat, "", clump_col, "TurfDesat")
    mel.connect_material_expressions(p_bright, "", clump_col, "TurfBright")
    mel.connect_material_expressions(p_snow, "", clump_col, "SnowCov")
    mel.connect_material_expressions(make_scalar_param(mat, "SnowAround", 1.0, -680, 740), "", clump_col, "SnowAround")
    mel.connect_material_expressions(p_cond, "", clump_col, "PitchCond")
    mel.connect_material_expressions(p_surf, "", clump_col, "SurfType")

    clump_col = add_grass_warmth(mat, clump_col, 60, -240)

    clump_nrm = make_custom_node(
        mat,
        -240,
        140,
        unreal.CustomMaterialOutputType.CMOT_FLOAT3,
        ["WorldXY", "Pattern", "PitchCond", "SurfType", "Dirt"],
        f"""
        {_mowing_stripe_hlsl("WorldXY", dirt=True)}
        // With tangent_space_normal=False, UE 5.8 (MaterialTemplate.ush:4373-4381) does NOT flip
        // WorldNormal for TwoSided backfaces, so returning +Z directly lights 100% of front AND back blades!
        return normalize(float3(mowDir * 0.14, 0.99));
        """,
        "TurfClumpNormalWS",
    )
    mel.connect_material_expressions(wpos_xy, "", clump_nrm, "WorldXY")
    mel.connect_material_expressions(p_pat, "", clump_nrm, "Pattern")
    mel.connect_material_expressions(p_cond, "", clump_nrm, "PitchCond")
    mel.connect_material_expressions(p_surf, "", clump_nrm, "SurfType")
    mel.connect_material_expressions(s_dirt, "", clump_nrm, "Dirt")

    clump_rgh = make_custom_node(
        mat,
        -240,
        260,
        unreal.CustomMaterialOutputType.CMOT_FLOAT1,
        ["UV", "Wetness"],
        "float tip = saturate(UV.x); return clamp(lerp(lerp(0.90, 0.74, tip), 0.40, saturate(Wetness) * 0.78), 0.34, 0.94);",
        "TurfClumpRoughness",
    )
    mel.connect_material_expressions(uv0, "", clump_rgh, "UV")
    mel.connect_material_expressions(p_wet, "", clump_rgh, "Wetness")

    clump_ao = make_custom_node(
        mat,
        -240,
        380,
        unreal.CustomMaterialOutputType.CMOT_FLOAT1,
        ["UV"],
        "return lerp(0.22, 1.0, pow(saturate(UV.x), 0.72));",
        "TurfClumpAO",
    )
    mel.connect_material_expressions(uv0, "", clump_ao, "UV")

    clump_sub = make_custom_node(
        mat,
        60,
        80,
        unreal.CustomMaterialOutputType.CMOT_FLOAT3,
        ["UV", "BaseCol"],
        "return BaseCol * lerp(0.08, 0.30, saturate(UV.x));",
        "TurfClumpSubsurface",
    )
    mel.connect_material_expressions(uv0, "", clump_sub, "UV")
    mel.connect_material_expressions(clump_col, "", clump_sub, "BaseCol")

    c_met = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, 60, 220)
    c_met.set_editor_property("r", 0.0)
    c_spec, clump_sub = grass_against_sun.apply(globals(), mat, cam_vec_ws, clump_sub, 0.22, grass_against_sun.THROUGH_TUFTS, 60, 500)
    c_spec = wet_grass.shine(globals(), mat, c_spec, clump_col, p_wet, p_wet_grass, p_surf, None, None, None, 320, 500)

    mel.connect_material_property(clump_col, "", unreal.MaterialProperty.MP_BASE_COLOR)
    mel.connect_material_property(clump_nrm, "", unreal.MaterialProperty.MP_NORMAL)
    mel.connect_material_property(clump_rgh, "", unreal.MaterialProperty.MP_ROUGHNESS)
    mel.connect_material_property(clump_ao, "", unreal.MaterialProperty.MP_AMBIENT_OCCLUSION)
    mel.connect_material_property(clump_wpo, "", unreal.MaterialProperty.MP_WORLD_POSITION_OFFSET)
    mel.connect_material_property(c_met, "", unreal.MaterialProperty.MP_METALLIC)
    mel.connect_material_property(c_spec, "", unreal.MaterialProperty.MP_SPECULAR)
    mel.connect_material_property(clump_sub, "", unreal.MaterialProperty.MP_SUBSURFACE_COLOR)

    mat.set_editor_property("used_with_static_lighting", True)
    mel.recompile_material(mat)
    unreal.EditorAssetLibrary.save_asset(path)
    return mat



def build_turf_debris_material() -> unreal.Material:
    """Instanced 3D surface-aware debris (mud/turf clods, 3G rubber crumb, rain droplets, clay/gravel dust)."""
    mel = unreal.MaterialEditingLibrary
    path = f"{MAT_PKG}/M_Gate3_TurfDebris"
    mat = ensure_clean_asset(path, unreal.Material, unreal.MaterialFactoryNew())
    reset_material_graph(mat)
    mat.set_editor_property("blend_mode", unreal.BlendMode.BLEND_OPAQUE)
    mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_DEFAULT_LIT)
    mat.set_editor_property("used_with_instanced_static_meshes", True)

    cd_r = mel.create_material_expression(mat, unreal.MaterialExpressionPerInstanceCustomData, -420, -180)
    cd_r.set_editor_property("data_index", 0)
    cd_r.set_editor_property("const_default_value", 0.05)
    cd_g = mel.create_material_expression(mat, unreal.MaterialExpressionPerInstanceCustomData, -420, -60)
    cd_g.set_editor_property("data_index", 1)
    cd_g.set_editor_property("const_default_value", 0.04)
    cd_b = mel.create_material_expression(mat, unreal.MaterialExpressionPerInstanceCustomData, -420, 60)
    cd_b.set_editor_property("data_index", 2)
    cd_b.set_editor_property("const_default_value", 0.02)
    cd_rgh = mel.create_material_expression(mat, unreal.MaterialExpressionPerInstanceCustomData, -420, 180)
    cd_rgh.set_editor_property("data_index", 3)
    cd_rgh.set_editor_property("const_default_value", 0.82)

    col_node = make_custom_node(
        mat,
        -160,
        -80,
        unreal.CustomMaterialOutputType.CMOT_FLOAT3,
        ["R", "G", "B"],
        "return float3(R, G, B);",
        "DebrisInstanceRGB",
    )
    mel.connect_material_expressions(cd_r, "", col_node, "R")
    mel.connect_material_expressions(cd_g, "", col_node, "G")
    mel.connect_material_expressions(cd_b, "", col_node, "B")

    c_met = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -160, 120)
    c_met.set_editor_property("r", 0.0)
    c_spec = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -160, 200)
    c_spec.set_editor_property("r", 0.45)

    mel.connect_material_property(col_node, "", unreal.MaterialProperty.MP_BASE_COLOR)
    mel.connect_material_property(cd_rgh, "", unreal.MaterialProperty.MP_ROUGHNESS)
    mel.connect_material_property(c_met, "", unreal.MaterialProperty.MP_METALLIC)
    mel.connect_material_property(c_spec, "", unreal.MaterialProperty.MP_SPECULAR)

    mat.set_editor_property("used_with_static_lighting", True)
    mel.recompile_material(mat)
    unreal.EditorAssetLibrary.save_asset(path)
    return mat


def build_turf_mist_material() -> unreal.Material:
    """Two-sided volumetric-lit translucent puff/mist card for reactive rain spray, mineral dust clouds, and earthy wisps."""
    mel = unreal.MaterialEditingLibrary
    path = f"{MAT_PKG}/M_Gate3_TurfMist"
    mat = ensure_clean_asset(path, unreal.Material, unreal.MaterialFactoryNew())
    reset_material_graph(mat)
    mat.set_editor_property("blend_mode", unreal.BlendMode.BLEND_TRANSLUCENT)
    mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_DEFAULT_LIT)
    tlm_val = getattr(unreal.TranslucencyLightingMode, "TLM_VOLUMETRIC_NON_DIRECTIONAL", None)
    if tlm_val is None:
        tlm_val = unreal.TranslucencyLightingMode.cast(0)
    mat.set_editor_property("translucency_lighting_mode", tlm_val)
    mat.set_editor_property("two_sided", True)
    mat.set_editor_property("used_with_instanced_static_meshes", True)

    cd_r = mel.create_material_expression(mat, unreal.MaterialExpressionPerInstanceCustomData, -560, -200)
    cd_r.set_editor_property("data_index", 0)
    cd_r.set_editor_property("const_default_value", 0.55)
    cd_g = mel.create_material_expression(mat, unreal.MaterialExpressionPerInstanceCustomData, -560, -80)
    cd_g.set_editor_property("data_index", 1)
    cd_g.set_editor_property("const_default_value", 0.45)
    cd_b = mel.create_material_expression(mat, unreal.MaterialExpressionPerInstanceCustomData, -560, 40)
    cd_b.set_editor_property("data_index", 2)
    cd_b.set_editor_property("const_default_value", 0.35)
    cd_op = mel.create_material_expression(mat, unreal.MaterialExpressionPerInstanceCustomData, -560, 160)
    cd_op.set_editor_property("data_index", 3)
    cd_op.set_editor_property("const_default_value", 0.25)

    n_uv = mel.create_material_expression(mat, unreal.MaterialExpressionTextureCoordinate, -560, 280)
    n_wp = mel.create_material_expression(mat, unreal.MaterialExpressionWorldPosition, -560, 380)

    col_node = make_custom_node(
        mat,
        -180,
        -80,
        unreal.CustomMaterialOutputType.CMOT_FLOAT3,
        ["R", "G", "B", "UV"],
        """
        // Volumetric-lit albedo automatically adapts to Day Clear, Rain, Golden, and Night Floodlights
        float topLift = lerp(0.84, 1.15, saturate(UV.y));
        return saturate(float3(R, G, B) * topLift);
        """,
        "TurfMistAlbedo",
    )
    mel.connect_material_expressions(cd_r, "", col_node, "R")
    mel.connect_material_expressions(cd_g, "", col_node, "G")
    mel.connect_material_expressions(cd_b, "", col_node, "B")
    mel.connect_material_expressions(n_uv, "", col_node, "UV")

    op_node = make_custom_node(
        mat,
        -180,
        180,
        unreal.CustomMaterialOutputType.CMOT_FLOAT1,
        ["UV", "WorldPos", "OpacityScale"],
        """
        float2 c = (UV - 0.5) * 2.0;
        float r2 = dot(c, c);
        // Tighter radial falloff eliminates visible crossed-quad seam creases
        float gauss = exp(-r2 * 4.4) * pow(saturate(1.0 - r2), 1.35);
        float2 np = WorldPos.xy * 0.14 + float2(WorldPos.z * 0.11, -WorldPos.z * 0.09);
        float wisp = 0.68 + 0.32 * sin(np.x * 2.3 + sin(np.y * 1.9)) * cos(np.y * 2.1 - np.x * 1.3);
        return saturate(gauss * wisp * OpacityScale * 0.85);
        """,
        "TurfMistOpacity",
    )
    mel.connect_material_expressions(n_uv, "", op_node, "UV")
    mel.connect_material_expressions(n_wp, "", op_node, "WorldPos")
    mel.connect_material_expressions(cd_op, "", op_node, "OpacityScale")

    c_rgh = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -180, 40)
    c_rgh.set_editor_property("r", 0.92)
    mel.connect_material_property(col_node, "", unreal.MaterialProperty.MP_BASE_COLOR)
    mel.connect_material_property(c_rgh, "", unreal.MaterialProperty.MP_ROUGHNESS)
    mel.connect_material_property(op_node, "", unreal.MaterialProperty.MP_OPACITY)

    mat.set_editor_property("used_with_static_lighting", True)
    mel.recompile_material(mat)
    unreal.EditorAssetLibrary.save_asset(path)
    return mat


# ---------------------------------------------------------------------------
# Phase 3A: Stadium PBR + Shadow-Preserving Roof Cutaway, VAT 3D Crowds,
# Supporter Flags, Giant Surfer Banners, Confetti, and Lit Pyro Flare Smoke
# ---------------------------------------------------------------------------

def build_stadium_mpc() -> unreal.MaterialParameterCollection:
    path = f"{MAT_PKG}/MPC_Gate3_Stadium"
    mpc = ensure_clean_asset(path, unreal.MaterialParameterCollection, unreal.MaterialParameterCollectionFactoryNew())
    specs = [
        ("RoofCutawayEnabled", 0.0),
        ("RoofCutawayY", -3350.0),
        ("RoofCutawayMinZ", 1150.0),
        ("RoofHighCutawayY", -950.0),
        ("RoofHighCutawayMinZ", 4350.0),
    ]
    params = []
    for name, val in specs:
        p = unreal.CollectionScalarParameter()
        p.set_editor_property("parameter_name", name)
        p.set_editor_property("default_value", float(val))
        params.append(p)
    mpc.set_editor_property("scalar_parameters", params)
    unreal.EditorAssetLibrary.save_asset(path)
    return mpc


def _snow_around_hlsl() -> str:
    """Snow on the ground beside the pitch and on low flat tops there (bench roofs, walls, boards): white and fuller than on the pitch,
    because nobody runs on it. By place and by which way a face looks, so no stadium part has to be named. Where people sit (Seats, one
    texel per metre, 0 = nobody) the floor stays bare, and so do roofs and upper tiers: real ones show almost none.
    Gives the share of snow, its shade (0 to 1) and the slope of its lumps."""
    return f"""{TUFT_NOISE_HLSL}
        float3 px = ddx(WorldPos), py = ddy(WorldPos);
        float4 snow = float4(0.0, 0.0, 0.0, 0.0);
        [branch] if (Amount > 0.002 && WorldPos.z < Reach.w) {{       // the stands leave here
            float3 side = cross(px, py);
            float up = side.z * sign(dot(side, ToCamera)) / max(length(side), 1e-6);     // 1 = level and seen from above
            float off = length(max(abs(WorldPos.xy) - float2(5250.0, 3400.0), 0.0));      // cm outside the lines
            float reach = lerp(Reach.x, Reach.y, smoothstep(Reach.z, Reach.z + 40.0, WorldPos.z));
            float here = smoothstep(0.72, 0.92, up) * (1.0 - smoothstep(reach * 0.85, reach, off)) * (1.0 - smoothstep(Reach.w - 50.0, Reach.w, WorldPos.z));
            if (here > 0.0) here *= 1.0 - Texture2DSampleLevel(Seats, SeatsSampler, WorldPos.xy / float2(19200.0, 16000.0) + 0.5, 0).r;
            if (here > 0.0) {{
                float foot = sqrt(length(px) * length(py));       // cm per pixel
                {_snow_lumps_hlsl("WorldPos.xy", "foot", "Amount")}
                snow = float4(smoothstep(-1.0, 1.0, lumpRaw) * here * saturate(Amount * 10.0), lumpShade, lumpSlope);
            }}
        }}
        return snow;
    """


def build_stadium_pbr_material(
    tex: dict[str, unreal.Texture2D],
    mpc: unreal.MaterialParameterCollection,
    two_sided: bool,
    snow: bool = False,
) -> unreal.Material:
    """Custom glTFRuntime PBR override with triplanar procedural micro-detail and shadow-preserving South roof cutaway.
    snow: the plugin's own copy, which can also carry snow beside the pitch (build_stadium_snow.py, parameter SnowAround)."""
    mel = unreal.MaterialEditingLibrary
    mat_name = "M_Gate3_StadiumPBR_TwoSidedMasked" if two_sided else "M_Gate3_StadiumPBR_Masked"
    path = f"{MAT_PKG}/{mat_name}" if not snow else f"{STADIUM_SNOW}_{'TwoSided' if two_sided else 'Masked'}"
    mat = ensure_clean_asset(path, unreal.Material, unreal.MaterialFactoryNew())
    reset_material_graph(mat)
    mat.set_editor_property("blend_mode", unreal.BlendMode.BLEND_MASKED)
    mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_DEFAULT_LIT)
    mat.set_editor_property("two_sided", bool(two_sided))
    mat.set_editor_property("opacity_mask_clip_value", 0.5)

    def make_tex_param(param_name: str, default_tex: unreal.Texture2D, sampler_type, x: int, y: int):
        node = mel.create_material_expression(mat, unreal.MaterialExpressionTextureSampleParameter2D, x, y)
        node.set_editor_property("parameter_name", param_name)
        node.set_editor_property("texture", default_tex)
        node.set_editor_property("sampler_type", sampler_type)
        node.set_editor_property("sampler_source", _shared_wrap_sampler_mode())
        return node

    def make_mpc_scalar(param_name: str, x: int, y: int):
        node = mel.create_material_expression(mat, unreal.MaterialExpressionCollectionParameter, x, y)
        node.set_editor_property("collection", mpc)
        node.set_editor_property("parameter_name", param_name)
        return node

    t_bc = make_tex_param("baseColorTexture", tex["def_white_col"], unreal.MaterialSamplerType.SAMPLERTYPE_COLOR, -980, -420)
    t_mr = make_tex_param("metallicRoughnessTexture", tex["def_white"], unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR, -980, -160)
    t_nrm = make_tex_param("normalTexture", tex["def_flat_nrm"], unreal.MaterialSamplerType.SAMPLERTYPE_NORMAL, -980, 100)
    t_ao = make_tex_param("occlusionTexture", tex["def_white"], unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR, -980, 360)
    t_em = make_tex_param("emissiveTexture", tex["def_white_col"], unreal.MaterialSamplerType.SAMPLERTYPE_COLOR, -980, 620)

    p_bc_fac = make_vector_param(mat, "baseColorFactor", (1.0, 1.0, 1.0, 1.0), -980, -640)
    p_em_fac = make_vector_param(mat, "emissiveFactor", (0.0, 0.0, 0.0, 1.0), -980, 860)
    p_nrm_sc = make_vector_param(mat, "normalTexScale", (1.0, 1.0, 1.0, 1.0), -700, 100)

    p_rgh_fac = make_scalar_param(mat, "roughnessFactor", 0.85, -700, -240)
    p_met_fac = make_scalar_param(mat, "metallicFactor", 0.0, -700, -140)
    p_spec_fac = make_scalar_param(mat, "specularFactor", 0.5, -700, -40)
    p_alpha_cut = make_scalar_param(mat, "alphaCutoff", 0.5, -700, 520)
    p_alpha_msk = make_scalar_param(mat, "AlphaMask", 0.0, -700, 600)
    p_md_str = make_scalar_param(mat, "MicroDetailStrength", 0.0, -700, 260)
    p_md_type = make_scalar_param(mat, "MicroDetailType", 0.0, -700, 340)

    n_wp = mel.create_material_expression(mat, unreal.MaterialExpressionWorldPosition, -700, 740)
    mpc_en = make_mpc_scalar("RoofCutawayEnabled", -700, 840)
    mpc_y = make_mpc_scalar("RoofCutawayY", -700, 920)
    mpc_z = make_mpc_scalar("RoofCutawayMinZ", -700, 1000)
    mpc_hy = make_mpc_scalar("RoofHighCutawayY", -700, 1080)
    mpc_hz = make_mpc_scalar("RoofHighCutawayMinZ", -700, 1160)

    # Analytical triplanar procedural micro-detail (0 extra texture samplers; struct-wrapped for HLSL Custom node)
    micro_helper = """
        struct StadiumMicroNoise {
            float h3(float3 p) {
                p = frac(p * 0.1031);
                p += dot(p, p.yzx + 33.33);
                return frac((p.x + p.y) * p.z);
            }
            float vnoise3(float3 p) {
                float3 i = floor(p);
                float3 f = frac(p);
                f = f * f * (3.0 - 2.0 * f);
                float n000 = h3(i + float3(0,0,0));
                float n100 = h3(i + float3(1,0,0));
                float n010 = h3(i + float3(0,1,0));
                float n110 = h3(i + float3(1,1,0));
                float n001 = h3(i + float3(0,0,1));
                float n101 = h3(i + float3(1,0,1));
                float n011 = h3(i + float3(0,1,1));
                float n111 = h3(i + float3(1,1,1));
                float nx00 = lerp(n000, n100, f.x);
                float nx10 = lerp(n010, n110, f.x);
                float nx01 = lerp(n001, n101, f.x);
                float nx11 = lerp(n011, n111, f.x);
                return lerp(lerp(nx00, nx10, f.y), lerp(nx01, nx11, f.y), f.z);
            }
        };
        StadiumMicroNoise sn;
    """

    bc_node = make_custom_node(
        mat, -260, -420, unreal.CustomMaterialOutputType.CMOT_FLOAT3,
        ["TexRGB", "FacRGB", "WorldPos", "MdStr", "MdType"],
        micro_helper + """
        float3 col = TexRGB * FacRGB;
        if (MdStr > 0.01) {
            float3 pCoarse = (MdType > 0.5 && MdType < 1.5) ? float3(WorldPos.xy * 0.018, WorldPos.z * 0.004) : (WorldPos * 0.012);
            float3 pFine = WorldPos * ((MdType > 1.5) ? 0.09 : 0.055);
            float n = sn.vnoise3(pCoarse) * 0.65 + sn.vnoise3(pFine) * 0.35;
            float weatherMod = lerp(1.0, 0.90 + 0.20 * n, saturate(MdStr));
            col *= weatherMod;
        }
        return max(col, 0.0);
        """,
        "StadiumPbrBaseColor",
    )
    mel.connect_material_expressions(t_bc, "RGB", bc_node, "TexRGB")
    mel.connect_material_expressions(p_bc_fac, "RGB", bc_node, "FacRGB")
    mel.connect_material_expressions(n_wp, "", bc_node, "WorldPos")
    mel.connect_material_expressions(p_md_str, "", bc_node, "MdStr")
    mel.connect_material_expressions(p_md_type, "", bc_node, "MdType")

    rgh_node = make_custom_node(
        mat, -260, -180, unreal.CustomMaterialOutputType.CMOT_FLOAT1,
        ["MrRGB", "RghFac", "WorldPos", "MdStr", "MdType"],
        micro_helper + """
        float rgh = saturate(MrRGB.g * RghFac);
        if (MdStr > 0.01) {
            float3 pA = (MdType > 0.5 && MdType < 1.5) ? float3(WorldPos.xy * 0.025, WorldPos.z * 0.005) : (WorldPos * 0.016);
            float3 pB = WorldPos * 0.075;
            float n = (sn.vnoise3(pA) * 0.6 + sn.vnoise3(pB) * 0.4) * 2.0 - 1.0;
            float amp = (MdType > 1.5) ? 0.08 : 0.14;
            rgh = saturate(rgh + n * amp * MdStr);
        }
        return clamp(rgh, 0.18, 0.98);
        """,
        "StadiumPbrRoughness",
    )
    mel.connect_material_expressions(t_mr, "RGB", rgh_node, "MrRGB")
    mel.connect_material_expressions(p_rgh_fac, "", rgh_node, "RghFac")
    mel.connect_material_expressions(n_wp, "", rgh_node, "WorldPos")
    mel.connect_material_expressions(p_md_str, "", rgh_node, "MdStr")
    mel.connect_material_expressions(p_md_type, "", rgh_node, "MdType")

    met_node = make_custom_node(
        mat, -260, -40, unreal.CustomMaterialOutputType.CMOT_FLOAT1,
        ["MrRGB", "MetFac"],
        "return saturate(MrRGB.b * MetFac);",
        "StadiumPbrMetallic",
    )
    mel.connect_material_expressions(t_mr, "RGB", met_node, "MrRGB")
    mel.connect_material_expressions(p_met_fac, "", met_node, "MetFac")

    nrm_node = make_custom_node(
        mat, -260, 120, unreal.CustomMaterialOutputType.CMOT_FLOAT3,
        ["NrmRGB", "NrmScale", "WorldPos", "MdStr", "MdType"],
        micro_helper + """
        float3 n = normalize(float3(NrmRGB.xy * NrmScale.xy, max(NrmRGB.z, 0.001)));
        if (MdStr > 0.01) {
            float sc = (MdType > 1.5) ? 0.14 : ((MdType > 0.5) ? 0.06 : 0.09);
            float3 p = WorldPos * sc;
            float c0 = sn.vnoise3(p);
            float cx = sn.vnoise3(p + float3(0.35, 0.0, 0.0));
            float cy = sn.vnoise3(p + float3(0.0, 0.35, 0.35));
            float gain = (MdType > 1.5) ? 0.18 : 0.34;
            n.xy += float2(cx - c0, cy - c0) * (gain * MdStr);
            n = normalize(n);
        }
        return n;
        """,
        "StadiumPbrNormal",
    )
    mel.connect_material_expressions(t_nrm, "RGB", nrm_node, "NrmRGB")
    mel.connect_material_expressions(p_nrm_sc, "RGB", nrm_node, "NrmScale")
    mel.connect_material_expressions(n_wp, "", nrm_node, "WorldPos")
    mel.connect_material_expressions(p_md_str, "", nrm_node, "MdStr")
    mel.connect_material_expressions(p_md_type, "", nrm_node, "MdType")

    em_node = make_custom_node(
        mat, -260, 320, unreal.CustomMaterialOutputType.CMOT_FLOAT3,
        ["EmRGB", "EmFac"],
        "return max(EmRGB * EmFac, 0.0);",
        "StadiumPbrEmissive",
    )
    mel.connect_material_expressions(t_em, "RGB", em_node, "EmRGB")
    mel.connect_material_expressions(p_em_fac, "RGB", em_node, "EmFac")

    base_mask_node = make_custom_node(
        mat, -260, 520, unreal.CustomMaterialOutputType.CMOT_FLOAT1,
        ["TexA", "FacA", "AlphaCut", "UseMask"],
        "return (UseMask > 0.5) ? ((TexA * FacA) - AlphaCut + 0.5) : 1.0;",
        "StadiumBaseOpacityMask",
    )
    mel.connect_material_expressions(t_bc, "A", base_mask_node, "TexA")
    mel.connect_material_expressions(p_bc_fac, "A", base_mask_node, "FacA")
    mel.connect_material_expressions(p_alpha_cut, "", base_mask_node, "AlphaCut")
    mel.connect_material_expressions(p_alpha_msk, "", base_mask_node, "UseMask")

    cam_mask_node = make_custom_node(
        mat, -260, 740, unreal.CustomMaterialOutputType.CMOT_FLOAT1,
        ["BaseMask", "WorldPos", "CutEn", "CutY", "CutMinZ", "HighY", "HighMinZ"],
        """
        if (CutEn > 0.5) {
            bool cutLow = (WorldPos.y < CutY) && (WorldPos.z > CutMinZ);
            bool cutHigh = (WorldPos.y < HighY) && (WorldPos.z > HighMinZ);
            if (cutLow || cutHigh) {
                return 0.0;
            }
        }
        return BaseMask;
        """,
        "StadiumCamCutawayMask",
    )
    mel.connect_material_expressions(base_mask_node, "", cam_mask_node, "BaseMask")
    mel.connect_material_expressions(n_wp, "", cam_mask_node, "WorldPos")
    mel.connect_material_expressions(mpc_en, "", cam_mask_node, "CutEn")
    mel.connect_material_expressions(mpc_y, "", cam_mask_node, "CutY")
    mel.connect_material_expressions(mpc_z, "", cam_mask_node, "CutMinZ")
    mel.connect_material_expressions(mpc_hy, "", cam_mask_node, "HighY")
    mel.connect_material_expressions(mpc_hz, "", cam_mask_node, "HighMinZ")

    if snow:
        n_cam = mel.create_material_expression(mat, unreal.MaterialExpressionCameraVectorWS, 60, -760)
        snow_node = make_custom_node(mat, 260, -700, unreal.CustomMaterialOutputType.CMOT_FLOAT4,
                                     ["WorldPos", "ToCamera", "Amount", "Reach", "Seats"], _snow_around_hlsl(), "SnowAround")
        seats = mel.create_material_expression(mat, unreal.MaterialExpressionTextureObjectParameter, 60, -460)
        seats.set_editor_property("parameter_name", "SnowSeats")
        seats.set_editor_property("texture", unreal.load_asset("/Engine/EngineResources/Black"))
        seats.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_COLOR)
        # SnowReach: how far outside the lines snow lies on the ground and on raised things, up to where it is ground, highest place (cm)
        p_reach = make_vector_param(mat, "SnowReach", (2600.0, 1000.0, 40.0, 350.0), 60, -560)
        for node, pin, name in ((n_wp, "", "WorldPos"), (n_cam, "", "ToCamera"), (make_scalar_param(mat, "SnowAround", 0.0, 60, -660), "", "Amount"),
                                (p_reach, "RGBA", "Reach"), (seats, "", "Seats")):
            mel.connect_material_expressions(node, pin, snow_node, name)

        def under_snow(node, pin: str, kind, code: str, x: int, y: int):
            over = make_custom_node(mat, x, y, kind, ["Own", "Snow"], code, "UnderSnow")
            mel.connect_material_expressions(node, pin, over, "Own")
            mel.connect_material_expressions(snow_node, "", over, "Snow")
            return over

        one, three = unreal.CustomMaterialOutputType.CMOT_FLOAT1, unreal.CustomMaterialOutputType.CMOT_FLOAT3
        bc_node = under_snow(bc_node, "", three, f"return lerp(Own, {SNOW_WHITE.format('Snow.y')}, Snow.x);", 560, -420)
        met_node = under_snow(met_node, "", one, "return Own * (1.0 - Snow.x);", 560, -40)
        p_spec_fac = under_snow(p_spec_fac, "", one, "return lerp(Own, 0.35, Snow.x);", 560, 40)
        rgh_node = under_snow(rgh_node, "", one, "return lerp(Own, 0.74, Snow.x);", 560, -180)
        nrm_node = under_snow(nrm_node, "", three, "return Snow.x > 0.0 ? normalize(float3(lerp(Own.xy, -Snow.zw, Snow.x), max(Own.z, 0.2))) : Own;", 560, 120)
        em_node = under_snow(em_node, "", three, "return Own * (1.0 - Snow.x);", 560, 320)

    mel.connect_material_property(bc_node, "", unreal.MaterialProperty.MP_BASE_COLOR)
    mel.connect_material_property(met_node, "", unreal.MaterialProperty.MP_METALLIC)
    mel.connect_material_property(p_spec_fac, "", unreal.MaterialProperty.MP_SPECULAR)
    mel.connect_material_property(rgh_node, "", unreal.MaterialProperty.MP_ROUGHNESS)
    mel.connect_material_property(nrm_node, "", unreal.MaterialProperty.MP_NORMAL)
    mel.connect_material_property(t_ao, "R", unreal.MaterialProperty.MP_AMBIENT_OCCLUSION)
    mel.connect_material_property(em_node, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)

    # The editor's "ShadowPassSwitch" node is the class UMaterialExpressionShadowReplace (UE 5.8
    # MaterialExpressionShadowReplace.h). Until 18 Dec 2026 this looked up the display name, got None and wired the
    # cutaway mask to every pass, so the cut stand and roof cast no shadow. Fail instead of falling back.
    sps_cls = getattr(unreal, "MaterialExpressionShadowReplace", None)
    if sps_cls is None:
        raise RuntimeError("unreal.MaterialExpressionShadowReplace missing: the roof cutaway would remove shadow casters")
    sps = mel.create_material_expression(mat, sps_cls, 40, 620)
    mel.connect_material_expressions(cam_mask_node, "", sps, "Default")
    mel.connect_material_expressions(base_mask_node, "", sps, "Shadow")
    mel.connect_material_property(sps, "", unreal.MaterialProperty.MP_OPACITY_MASK)

    mat.set_editor_property("used_with_static_lighting", True)
    mel.recompile_material(mat)
    unreal.EditorAssetLibrary.save_asset(path)
    return mat


# Skin, hair, club colours and plain clothes of a fan, from his two random numbers. Also used by build_crowd_people.py
CROWD_COLOURS_HLSL = """
        bool isAway = (TeamInt < 0.0);
        float3 pri = isAway ? AwayPri : HomePri;
        float3 sec = isAway ? AwaySec : HomeSec;
        float kitPct = isAway ? AwayKitPct : HomeKitPct;
        float v = UV.y;

        float3 skinPal[6] = {
            float3(0.58, 0.37, 0.27),
            float3(0.46, 0.28, 0.19),
            float3(0.35, 0.21, 0.14),
            float3(0.24, 0.14, 0.09),
            float3(0.14, 0.08, 0.05),
            float3(0.52, 0.33, 0.24)
        };
        int si = clamp((int)floor(SkinSeed * 6.0), 0, 5);
        float3 skinCol = skinPal[si];

        float hairHash = frac(SkinSeed * 9.37 + PalSeed * 3.11);
        float3 hairPal[6] = {
            float3(0.025, 0.022, 0.020),
            float3(0.065, 0.042, 0.026),
            float3(0.130, 0.075, 0.038),
            float3(0.320, 0.240, 0.130),
            float3(0.280, 0.280, 0.290),
            float3(0.040, 0.032, 0.028)
        };
        int hi = clamp((int)floor(hairHash * 6.0), 0, 5);
        float3 hairCol = (hairHash > 0.90) ? skinCol * 0.92 : hairPal[hi];

        float coatHash = frac(PalSeed * 17.13);
        float3 casualPal[12] = {
            float3(0.018, 0.020, 0.024), // black / charcoal
            float3(0.024, 0.038, 0.072), // dark navy
            float3(0.055, 0.062, 0.070), // slate grey
            float3(0.042, 0.068, 0.115), // dark denim
            float3(0.115, 0.028, 0.036), // muted burgundy
            float3(0.026, 0.062, 0.042), // dark forest green
            float3(0.068, 0.072, 0.044), // muted olive
            float3(0.092, 0.062, 0.042), // warm brown
            float3(0.185, 0.038, 0.042), // muted red
            float3(0.035, 0.085, 0.195), // royal blue
            float3(0.175, 0.125, 0.036), // muted ochre
            float3(0.165, 0.170, 0.180)  // light grey
        };
        int ci = clamp((int)floor(coatHash * 12.0), 0, 11);
        float priLum = dot(pri, float3(0.2126, 0.7152, 0.0722));
        float effKitPct = kitPct * lerp(0.75, 0.38, smoothstep(0.55, 0.85, priLum));
        bool wearsKit = (frac(PalSeed * 5.71) < effKitPct);
        float kitVar = frac(PalSeed * 23.41);
        float3 kitCol = ((kitVar > (priLum > 0.55 ? 0.65 : 0.82)) ? sec : pri) * 0.54;
        float shadeVar = 0.68 + 0.50 * frac(PalSeed * 11.29);
        float3 torsoCol = (wearsKit ? kitCol : casualPal[ci]) * shadeVar;

        float3 legCol = lerp(float3(0.022, 0.025, 0.032), float3(0.060, 0.070, 0.088), frac(PalSeed * 3.77));

        """

# The end of both fan materials (build_crowd_fans.py, build_crowd_people.py). The stored light and the contact shade darken the gaps between people
# already, so taking away half of the colour here as well made the crowd darker than the grass in the same light, in match videos it is not.
CROWD_LIGHT_HLSL = """
        float rowAO = lerp(0.32, 0.78, saturate(v * 1.35));
        float3 lit = col + max(0.0, 0.030 - dot(col, float3(0.2126, 0.7152, 0.0722))) * 0.8;      // black cotton is about 0.03, not 0.012
        lit *= lerp(0.60, 1.0, saturate(v * 1.6)) * (1.0 + 0.5 * saturate(FansLight - 1.0));
        return saturate(lerp(col * rowAO, lit, saturate(FansLight)));
"""


def build_crowd_vat_material(tex: dict[str, unreal.Texture2D], path: str = "", clothes: dict | None = None) -> unreal.Material:
    """GPU-instanced 3D VAT spectator material (6 clips x 16 frames, 69-mood driven, kit/casual mix, early departures).
    clothes: the shader text with which the fans dress for the weather, CLOTHES of build_crowd_fans.py. The match shows that material, so
    run build_crowd_fans.py after every change here."""
    mel = unreal.MaterialEditingLibrary
    path = path or f"{MAT_PKG}/M_Gate3_CrowdVAT"
    mat = ensure_clean_asset(path, unreal.Material, unreal.MaterialFactoryNew())
    reset_material_graph(mat)
    mat.set_editor_property("blend_mode", unreal.BlendMode.BLEND_OPAQUE)
    mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_DEFAULT_LIT)
    mat.set_editor_property("two_sided", False)
    mat.set_editor_property("tangent_space_normal", False)
    mat.set_editor_property("used_with_instanced_static_meshes", True)

    to_pos = mel.create_material_expression(mat, unreal.MaterialExpressionTextureObject, -1100, -400)
    to_pos.set_editor_property("texture", tex["vat_pos"])
    to_nrm = mel.create_material_expression(mat, unreal.MaterialExpressionTextureObject, -1100, -240)
    to_nrm.set_editor_property("texture", tex["vat_nrm"])

    n_uv = mel.create_material_expression(mat, unreal.MaterialExpressionTextureCoordinate, -1100, -80)

    cds = []
    defaults = [0.25, 1.0, 0.35, 0.45, 0.20, 0.50]
    for idx in range(6):
        cd = mel.create_material_expression(mat, unreal.MaterialExpressionPerInstanceCustomData, -1100, 60 + idx * 80)
        cd.set_editor_property("data_index", idx)
        cd.set_editor_property("const_default_value", defaults[idx])
        cds.append(cd)

    p_time = make_scalar_param(mat, "CrowdTime", 0.0, -820, -480)
    p_h_ca = make_scalar_param(mat, "HomeClipA", 0.0, -820, -400)
    p_h_cb = make_scalar_param(mat, "HomeClipB", 1.0, -820, -320)
    p_h_st = make_scalar_param(mat, "HomeStandProb", 0.10, -820, -240)
    p_h_en = make_scalar_param(mat, "HomeEnergy", 0.35, -820, -160)
    p_a_ca = make_scalar_param(mat, "AwayClipA", 0.0, -820, -80)
    p_a_cb = make_scalar_param(mat, "AwayClipB", 1.0, -820, 0)
    p_a_st = make_scalar_param(mat, "AwayStandProb", 0.10, -820, 80)
    p_a_en = make_scalar_param(mat, "AwayEnergy", 0.35, -820, 160)
    p_h_att = make_scalar_param(mat, "HomeAttendanceFrac", 0.96, -820, 240)
    p_a_att = make_scalar_param(mat, "AwayAttendanceFrac", 0.94, -820, 320)
    p_h_kit = make_scalar_param(mat, "HomeKitPct", 0.48, -820, 400)
    p_a_kit = make_scalar_param(mat, "AwayKitPct", 0.56, -820, 480)

    p_h_pri = make_vector_param(mat, "HomePrimaryColor", (0.76, 0.06, 0.08, 1.0), -820, 600)
    p_h_sec = make_vector_param(mat, "HomeSecondaryColor", (0.95, 0.95, 0.96, 1.0), -820, 740)
    p_a_pri = make_vector_param(mat, "AwayPrimaryColor", (0.08, 0.28, 0.72, 1.0), -820, 880)
    p_a_sec = make_vector_param(mat, "AwaySecondaryColor", (0.96, 0.88, 0.18, 1.0), -820, 1020)

    wear_inputs = []
    parts = None
    if clothes:
        open_sky = mel.create_material_expression(mat, unreal.MaterialExpressionPerInstanceCustomData, -1100, 540)
        open_sky.set_editor_property("data_index", 6)
        open_sky.set_editor_property("const_default_value", 0.0)
        wear_inputs = [(make_scalar_param(mat, "Cold", 0.0, -820, 1160), "Cold"), (make_scalar_param(mat, "Warm", 0.0, -820, 1240), "Warm"),
                       (make_scalar_param(mat, "Wet", 0.0, -820, 1320), "Wet"), (make_scalar_param(mat, "Everyday", 1.0, -820, 1400), "Everyday"), (open_sky, "OpenSky"),
                       (make_scalar_param(mat, "FansLight", 1.0, -820, 1480), "FansLight")]
        part_node = make_custom_node(mat, -560, 1160, unreal.CustomMaterialOutputType.CMOT_FLOAT4, ["UV"], clothes["parts"], "FanParts")
        mel.connect_material_expressions(n_uv, "", part_node, "UV")
        parts = mel.create_material_expression(mat, unreal.MaterialExpressionVertexInterpolator, -400, 1160)
        if not mel.connect_material_expressions(part_node, "", parts, ""):
            raise RuntimeError("no input on VertexInterpolator")

    vat_select_hlsl = """
        bool isAway = (TeamInt < 0.0);
        float intensity = abs(TeamInt);
        float clipA = isAway ? AwayClipA : HomeClipA;
        float clipB = isAway ? AwayClipB : HomeClipB;
        float standP = saturate((isAway ? AwayStandProb : HomeStandProb) + (intensity - 0.35) * 0.26);
        float energy = saturate((isAway ? AwayEnergy : HomeEnergy) + (intensity - 0.35) * 0.15);
        float attFrac = isAway ? AwayAtt : HomeAtt;
        float pickHash = frac(PalSeed * 13.73 + PhaseOff * 5.19);
        float activeClip = (pickHash < standP) ? clipA : ((pickHash < saturate(standP + 0.32)) ? clipB : 0.0);
        float fps = lerp(8.0, 16.0, energy) * AnimSpd;
        float frameF = frac(CrowdTime * (fps / 16.0) + PhaseOff) * 16.0;
        float f0 = floor(frameF);
        float f1 = fmod(f0 + 1.0, 16.0);
        float fracF = frameF - f0;
        float row0 = (activeClip * 16.0 + f0 + 0.5) / 96.0;
        float row1 = (activeClip * 16.0 + f1 + 0.5) / 96.0;
    """

    wpo_local = make_custom_node(
        mat, -320, -260, unreal.CustomMaterialOutputType.CMOT_FLOAT3,
        ["VatPosTex", "UV", "PhaseOff", "AnimSpd", "PalSeed", "DepRank", "TeamInt",
         "CrowdTime", "HomeClipA", "HomeClipB", "HomeStandProb", "HomeEnergy",
         "AwayClipA", "AwayClipB", "AwayStandProb", "AwayEnergy", "HomeAtt", "AwayAtt"] + (["SkinSeed"] + [n for _, n in wear_inputs] if clothes else []),
        vat_select_hlsl + """
        if (DepRank > attFrac) {
            return float3(0.0, 0.0, -35000.0);
        }
        float3 d0 = Texture2DSampleLevel(VatPosTex, VatPosTexSampler, float2(UV.x, row0), 0).rgb;
        float3 d1 = Texture2DSampleLevel(VatPosTex, VatPosTexSampler, float2(UV.x, row1), 0).rgb;
        float3 deltaCm = (lerp(d0, d1, fracF) * 2.0 - 1.0) * 135.0;
        deltaCm.y = -deltaCm.y; // UE5 OBJ importer negates Y
        """ + (clothes["wear"] + clothes["shape"] if clothes else "") + """
        return deltaCm;
        """,
        "CrowdVatLocalWPO",
    )
    wpo_inputs = [
        (to_pos, "VatPosTex"), (n_uv, "UV"), (cds[0], "PhaseOff"), (cds[1], "AnimSpd"),
        (cds[2], "PalSeed"), (cds[4], "DepRank"), (cds[5], "TeamInt"),
        (p_time, "CrowdTime"), (p_h_ca, "HomeClipA"), (p_h_cb, "HomeClipB"),
        (p_h_st, "HomeStandProb"), (p_h_en, "HomeEnergy"),
        (p_a_ca, "AwayClipA"), (p_a_cb, "AwayClipB"), (p_a_st, "AwayStandProb"),
        (p_a_en, "AwayEnergy"), (p_h_att, "HomeAtt"), (p_a_att, "AwayAtt"),
    ]
    for src, pin in wpo_inputs + ([(cds[3], "SkinSeed")] + wear_inputs if clothes else []):
        if not mel.connect_material_expressions(src, "", wpo_local, pin):
            raise RuntimeError(f"no input {pin}")

    xform_wpo = mel.create_material_expression(mat, unreal.MaterialExpressionTransform, 40, -260)
    xform_wpo.set_editor_property("transform_source_type", unreal.MaterialVectorCoordTransformSource.TRANSFORMSOURCE_LOCAL)
    xform_wpo.set_editor_property("transform_type", unreal.MaterialVectorCoordTransform.TRANSFORM_WORLD)
    mel.connect_material_expressions(wpo_local, "", xform_wpo, "")

    nrm_local = make_custom_node(
        mat, -320, 80, unreal.CustomMaterialOutputType.CMOT_FLOAT3,
        ["VatNrmTex", "UV", "PhaseOff", "AnimSpd", "PalSeed", "DepRank", "TeamInt",
         "CrowdTime", "HomeClipA", "HomeClipB", "HomeStandProb", "HomeEnergy",
         "AwayClipA", "AwayClipB", "AwayStandProb", "AwayEnergy", "HomeAtt", "AwayAtt"],
        vat_select_hlsl + """
        float3 n0 = Texture2DSampleLevel(VatNrmTex, VatNrmTexSampler, float2(UV.x, row0), 0).rgb * 2.0 - 1.0;
        float3 n1 = Texture2DSampleLevel(VatNrmTex, VatNrmTexSampler, float2(UV.x, row1), 0).rgb * 2.0 - 1.0;
        float3 n = lerp(n0, n1, fracF);
        n.y = -n.y; // UE5 OBJ importer negates Y
        return normalize(n + float3(0.0, 0.0, 1e-4));
        """,
        "CrowdVatLocalNormal",
    )
    for src, pin in [(to_nrm, "VatNrmTex")] + wpo_inputs[1:]:
        mel.connect_material_expressions(src, "", nrm_local, pin)

    xform_nrm = mel.create_material_expression(mat, unreal.MaterialExpressionTransform, 40, 80)
    xform_nrm.set_editor_property("transform_source_type", unreal.MaterialVectorCoordTransformSource.TRANSFORMSOURCE_LOCAL)
    xform_nrm.set_editor_property("transform_type", unreal.MaterialVectorCoordTransform.TRANSFORM_WORLD)
    mel.connect_material_expressions(nrm_local, "", xform_nrm, "")

    bc_node = make_custom_node(
        mat, -320, 460, unreal.CustomMaterialOutputType.CMOT_FLOAT3,
        ["UV", "PalSeed", "SkinSeed", "TeamInt", "HomeKitPct", "AwayKitPct",
         "HomePri", "HomeSec", "AwayPri", "AwaySec"] + ([n for _, n in wear_inputs] + ["Parts"] if clothes else []),
        CROWD_COLOURS_HLSL + (clothes["wear"] + clothes["color"] if clothes else """
        float3 col = legCol;
        if (v > 0.80) {
            col = hairCol;
        } else if (v > 0.55) {
            col = skinCol;
        } else if (v > 0.25) {
            col = torsoCol;
        }
        """) + (CROWD_LIGHT_HLSL if clothes else """
        float rowAO = lerp(0.32, 0.78, saturate(v * 1.35));
        return saturate(col * rowAO);
        """),
        "CrowdVatBaseColor",
    )
    mel.connect_material_expressions(n_uv, "", bc_node, "UV")
    mel.connect_material_expressions(cds[2], "", bc_node, "PalSeed")
    mel.connect_material_expressions(cds[3], "", bc_node, "SkinSeed")
    mel.connect_material_expressions(cds[5], "", bc_node, "TeamInt")
    mel.connect_material_expressions(p_h_kit, "", bc_node, "HomeKitPct")
    mel.connect_material_expressions(p_a_kit, "", bc_node, "AwayKitPct")
    mel.connect_material_expressions(p_h_pri, "RGB", bc_node, "HomePri")
    mel.connect_material_expressions(p_h_sec, "RGB", bc_node, "HomeSec")
    mel.connect_material_expressions(p_a_pri, "RGB", bc_node, "AwayPri")
    mel.connect_material_expressions(p_a_sec, "RGB", bc_node, "AwaySec")
    for src, pin in wear_inputs + ([(parts, "Parts")] if clothes else []):
        if not mel.connect_material_expressions(src, "", bc_node, pin):
            raise RuntimeError(f"no input {pin}")

    rgh_node = make_custom_node(
        mat, -120, 460, unreal.CustomMaterialOutputType.CMOT_FLOAT1,
        ["UV"] + (["PalSeed", "SkinSeed"] + [n for _, n in wear_inputs] if clothes else []),
        (clothes["wear"] + "if (poncho && UV.y > 0.25) { return 0.42; }\n" if clothes else "") + "return (UV.y > 0.58 && UV.y <= 0.76) ? 0.62 : 0.86;",
        "CrowdVatRoughness",
    )
    mel.connect_material_expressions(n_uv, "", rgh_node, "UV")
    for src, pin in ([(cds[2], "PalSeed"), (cds[3], "SkinSeed")] + wear_inputs if clothes else []):
        if not mel.connect_material_expressions(src, "", rgh_node, pin):
            raise RuntimeError(f"no input {pin}")

    mel.connect_material_property(bc_node, "", unreal.MaterialProperty.MP_BASE_COLOR)
    mel.connect_material_property(rgh_node, "", unreal.MaterialProperty.MP_ROUGHNESS)
    vi_cls = getattr(unreal, "MaterialExpressionVertexInterpolator", None)
    if vi_cls is not None:
        # Evaluate VAT normal lookup strictly in the Vertex Shader so UV.x (vertex index) never interpolates across triangles!
        vi_nrm = mel.create_material_expression(mat, vi_cls, 220, 80)
        mel.connect_material_expressions(xform_nrm, "", vi_nrm, "")
        mel.connect_material_property(vi_nrm, "", unreal.MaterialProperty.MP_NORMAL)
    else:
        mel.connect_material_property(xform_nrm, "", unreal.MaterialProperty.MP_NORMAL)
    mel.connect_material_property(xform_wpo, "", unreal.MaterialProperty.MP_WORLD_POSITION_OFFSET)

    mat.set_editor_property("used_with_static_lighting", True)
    mel.recompile_material(mat)
    unreal.EditorAssetLibrary.save_asset(path)
    return mat


def build_crowd_flag_material() -> unreal.Material:
    """Two-sided waving supporter flag material driven by CrowdTime, WindStrength, and PerInstanceCustomData."""
    mel = unreal.MaterialEditingLibrary
    path = f"{MAT_PKG}/M_Gate3_CrowdFlag"
    mat = ensure_clean_asset(path, unreal.Material, unreal.MaterialFactoryNew())
    reset_material_graph(mat)
    mat.set_editor_property("blend_mode", unreal.BlendMode.BLEND_OPAQUE)
    mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_DEFAULT_LIT)
    mat.set_editor_property("two_sided", True)
    mat.set_editor_property("used_with_instanced_static_meshes", True)

    n_uv = mel.create_material_expression(mat, unreal.MaterialExpressionTextureCoordinate, -700, -180)
    cd0 = mel.create_material_expression(mat, unreal.MaterialExpressionPerInstanceCustomData, -700, -60)
    cd0.set_editor_property("data_index", 0)
    cd0.set_editor_property("const_default_value", 0.76)
    cd1 = mel.create_material_expression(mat, unreal.MaterialExpressionPerInstanceCustomData, -700, 20)
    cd1.set_editor_property("data_index", 1)
    cd1.set_editor_property("const_default_value", 0.06)
    cd2 = mel.create_material_expression(mat, unreal.MaterialExpressionPerInstanceCustomData, -700, 100)
    cd2.set_editor_property("data_index", 2)
    cd2.set_editor_property("const_default_value", 0.08)
    cd3 = mel.create_material_expression(mat, unreal.MaterialExpressionPerInstanceCustomData, -700, 180)
    cd3.set_editor_property("data_index", 3)
    cd3.set_editor_property("const_default_value", 0.0)

    p_time = make_scalar_param(mat, "CrowdTime", 0.0, -700, 280)
    p_wind = make_scalar_param(mat, "WindStrength", 0.35, -700, 360)
    p_en = make_scalar_param(mat, "CrowdEnergy", 0.50, -700, 440)
    p_sec = make_vector_param(mat, "HomeSecondaryColor", (0.95, 0.95, 0.96, 1.0), -700, 540)
    p_away_sec = make_vector_param(mat, "AwaySecondaryColor", (0.96, 0.88, 0.18, 1.0), -700, 680)

    bc_node = make_custom_node(
        mat, -280, -80, unreal.CustomMaterialOutputType.CMOT_FLOAT3,
        ["UV", "R", "G", "B", "Seed", "SecRGB", "AwaySecRGB"],
        """
        if (UV.y < 0.14) {
            return float3(0.55, 0.56, 0.58);
        }
        float3 pri = float3(R, G, B);
        float3 secCol = (Seed < 0.0) ? AwaySecRGB : SecRGB;
        float absSeed = abs(Seed);
        float fy = saturate((UV.y - 0.25) / 0.70);
        float fx = UV.x;
        int pat = ((int)floor(absSeed * 7.0)) % 3;
        float m = 0.0;
        if (pat == 0) {
            m = step(0.5, frac(fy * 2.5));
        } else if (pat == 1) {
            m = step(0.5, frac(fx * 2.0));
        } else {
            m = max(step(abs(fx - 0.48), 0.10), step(abs(fy - 0.50), 0.12));
        }
        return saturate(lerp(pri, secCol, m));
        """,
        "CrowdFlagBaseColor",
    )
    mel.connect_material_expressions(n_uv, "", bc_node, "UV")
    mel.connect_material_expressions(cd0, "", bc_node, "R")
    mel.connect_material_expressions(cd1, "", bc_node, "G")
    mel.connect_material_expressions(cd2, "", bc_node, "B")
    mel.connect_material_expressions(cd3, "", bc_node, "Seed")
    mel.connect_material_expressions(p_sec, "RGB", bc_node, "SecRGB")
    mel.connect_material_expressions(p_away_sec, "RGB", bc_node, "AwaySecRGB")

    wpo_local = make_custom_node(
        mat, -280, 200, unreal.CustomMaterialOutputType.CMOT_FLOAT3,
        ["UV", "Seed", "CrowdTime", "Wind", "Energy"],
        """
        float u = (UV.y < 0.14) ? 0.0 : saturate(UV.x);
        float absSeed = abs(Seed);
        float amp = lerp(10.0, 26.0, saturate(Wind * 0.6 + Energy * 0.4)) * pow(max(u, 1e-4), 1.2) * step(0.14, UV.y);
        float freq = lerp(5.5, 11.0, saturate(Wind * 0.5 + Energy * 0.5));
        float w1 = sin(CrowdTime * freq - u * 5.2 + absSeed * 6.28);
        float w2 = cos(CrowdTime * (freq * 0.65) - u * 3.4 + UV.y * 4.0 + absSeed * 3.14);
        float poleSway = sin(CrowdTime * (2.6 + Energy * 2.4) + absSeed * 6.28) * 14.0 * saturate(UV.y);
        return float3(-amp * 0.15 * abs(w1), w1 * amp + poleSway, w2 * amp * 0.35);
        """,
        "CrowdFlagLocalWPO",
    )
    mel.connect_material_expressions(n_uv, "", wpo_local, "UV")
    mel.connect_material_expressions(cd3, "", wpo_local, "Seed")
    mel.connect_material_expressions(p_time, "", wpo_local, "CrowdTime")
    mel.connect_material_expressions(p_wind, "", wpo_local, "Wind")
    mel.connect_material_expressions(p_en, "", wpo_local, "Energy")

    xform_wpo = mel.create_material_expression(mat, unreal.MaterialExpressionTransform, 40, 200)
    xform_wpo.set_editor_property("transform_source_type", unreal.MaterialVectorCoordTransformSource.TRANSFORMSOURCE_LOCAL)
    xform_wpo.set_editor_property("transform_type", unreal.MaterialVectorCoordTransform.TRANSFORM_WORLD)
    mel.connect_material_expressions(wpo_local, "", xform_wpo, "")

    c_rgh = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -40, 40)
    c_rgh.set_editor_property("r", 0.72)
    mel.connect_material_property(bc_node, "", unreal.MaterialProperty.MP_BASE_COLOR)
    mel.connect_material_property(c_rgh, "", unreal.MaterialProperty.MP_ROUGHNESS)
    mel.connect_material_property(xform_wpo, "", unreal.MaterialProperty.MP_WORLD_POSITION_OFFSET)

    mat.set_editor_property("used_with_static_lighting", True)
    mel.recompile_material(mat)
    unreal.EditorAssetLibrary.save_asset(path)
    return mat


def build_crowd_giant_banner_material() -> unreal.Material:
    """Two-sided undulating giant surfer tifo banner draped across supporter sections."""
    mel = unreal.MaterialEditingLibrary
    path = f"{MAT_PKG}/M_Gate3_CrowdGiantBanner"
    mat = ensure_clean_asset(path, unreal.Material, unreal.MaterialFactoryNew())
    reset_material_graph(mat)
    mat.set_editor_property("blend_mode", unreal.BlendMode.BLEND_OPAQUE)
    mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_DEFAULT_LIT)
    mat.set_editor_property("two_sided", True)
    mat.set_editor_property("used_with_instanced_static_meshes", True)

    n_uv = mel.create_material_expression(mat, unreal.MaterialExpressionTextureCoordinate, -660, -140)
    p_time = make_scalar_param(mat, "CrowdTime", 0.0, -660, 0)
    p_pri = make_vector_param(mat, "HomePrimaryColor", (0.76, 0.06, 0.08, 1.0), -660, 120)
    p_sec = make_vector_param(mat, "HomeSecondaryColor", (0.95, 0.95, 0.96, 1.0), -660, 260)

    bc_node = make_custom_node(
        mat, -240, -60, unreal.CustomMaterialOutputType.CMOT_FLOAT3,
        ["UV", "Pri", "Sec"],
        """
        float2 c = UV - 0.5;
        float border = max(step(0.43, abs(c.x)), step(0.42, abs(c.y)));
        float stripe = step(abs(c.y), 0.14);
        float diamond = step(abs(c.x) * 1.55 + abs(c.y) * 1.15, 0.24);
        float innerDiamond = step(abs(c.x) * 1.55 + abs(c.y) * 1.15, 0.16);
        float3 col = Pri;
        col = lerp(col, Sec, stripe * 0.90);
        col = lerp(col, Sec, border * 0.88);
        col = lerp(col, Sec, diamond);
        col = lerp(col, Pri * 0.85, innerDiamond);
        float foldShade = 0.88 + 0.14 * sin(UV.x * 24.0 + UV.y * 8.0) * cos(UV.y * 14.0);
        return saturate(col * 0.76 * foldShade);
        """,
        "GiantBannerColor",
    )
    mel.connect_material_expressions(n_uv, "", bc_node, "UV")
    mel.connect_material_expressions(p_pri, "RGB", bc_node, "Pri")
    mel.connect_material_expressions(p_sec, "RGB", bc_node, "Sec")

    wpo_local = make_custom_node(
        mat, -240, 180, unreal.CustomMaterialOutputType.CMOT_FLOAT3,
        ["UV", "CrowdTime"],
        """
        float env = sin(UV.x * 3.14159) * sin(UV.y * 3.14159);
        float wave = sin(UV.x * 9.0 + CrowdTime * 3.2) * cos(UV.y * 6.0 - CrowdTime * 2.1);
        return float3(0.0, 0.0, wave * 34.0 * env);
        """,
        "GiantBannerWPO",
    )
    mel.connect_material_expressions(n_uv, "", wpo_local, "UV")
    mel.connect_material_expressions(p_time, "", wpo_local, "CrowdTime")

    xform_wpo = mel.create_material_expression(mat, unreal.MaterialExpressionTransform, 40, 180)
    xform_wpo.set_editor_property("transform_source_type", unreal.MaterialVectorCoordTransformSource.TRANSFORMSOURCE_LOCAL)
    xform_wpo.set_editor_property("transform_type", unreal.MaterialVectorCoordTransform.TRANSFORM_WORLD)
    mel.connect_material_expressions(wpo_local, "", xform_wpo, "")

    c_rgh = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -40, 40)
    c_rgh.set_editor_property("r", 0.78)
    mel.connect_material_property(bc_node, "", unreal.MaterialProperty.MP_BASE_COLOR)
    mel.connect_material_property(c_rgh, "", unreal.MaterialProperty.MP_ROUGHNESS)
    mel.connect_material_property(xform_wpo, "", unreal.MaterialProperty.MP_WORLD_POSITION_OFFSET)

    mat.set_editor_property("used_with_static_lighting", True)
    mel.recompile_material(mat)
    unreal.EditorAssetLibrary.save_asset(path)
    return mat


def build_crowd_confetti_material() -> unreal.Material:
    mel = unreal.MaterialEditingLibrary
    path = f"{MAT_PKG}/M_Gate3_CrowdConfetti"
    mat = ensure_clean_asset(path, unreal.Material, unreal.MaterialFactoryNew())
    reset_material_graph(mat)
    mat.set_editor_property("blend_mode", unreal.BlendMode.BLEND_OPAQUE)
    mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_DEFAULT_LIT)
    mat.set_editor_property("two_sided", True)
    mat.set_editor_property("used_with_instanced_static_meshes", True)

    cd_r = mel.create_material_expression(mat, unreal.MaterialExpressionPerInstanceCustomData, -480, -100)
    cd_r.set_editor_property("data_index", 0)
    cd_r.set_editor_property("const_default_value", 0.95)
    cd_g = mel.create_material_expression(mat, unreal.MaterialExpressionPerInstanceCustomData, -480, -20)
    cd_g.set_editor_property("data_index", 1)
    cd_g.set_editor_property("const_default_value", 0.92)
    cd_b = mel.create_material_expression(mat, unreal.MaterialExpressionPerInstanceCustomData, -480, 60)
    cd_b.set_editor_property("data_index", 2)
    cd_b.set_editor_property("const_default_value", 0.88)

    col_node = make_custom_node(
        mat, -160, -20, unreal.CustomMaterialOutputType.CMOT_FLOAT3,
        ["R", "G", "B"],
        "return saturate(float3(R, G, B));",
        "ConfettiColor",
    )
    mel.connect_material_expressions(cd_r, "", col_node, "R")
    mel.connect_material_expressions(cd_g, "", col_node, "G")
    mel.connect_material_expressions(cd_b, "", col_node, "B")

    c_rgh = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -160, 120)
    c_rgh.set_editor_property("r", 0.32)
    mel.connect_material_property(col_node, "", unreal.MaterialProperty.MP_BASE_COLOR)
    mel.connect_material_property(c_rgh, "", unreal.MaterialProperty.MP_ROUGHNESS)

    mat.set_editor_property("used_with_static_lighting", True)
    mel.recompile_material(mat)
    unreal.EditorAssetLibrary.save_asset(path)
    return mat


def build_crowd_flare_core_material() -> unreal.Material:
    """Incandescent pyro flare core with white-hot center and team-colored bloom halo."""
    mel = unreal.MaterialEditingLibrary
    path = f"{MAT_PKG}/M_Gate3_CrowdFlareCore"
    mat = ensure_clean_asset(path, unreal.Material, unreal.MaterialFactoryNew())
    reset_material_graph(mat)
    mat.set_editor_property("blend_mode", unreal.BlendMode.BLEND_OPAQUE)
    mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_UNLIT)
    mat.set_editor_property("used_with_instanced_static_meshes", True)

    cd_r = mel.create_material_expression(mat, unreal.MaterialExpressionPerInstanceCustomData, -480, -100)
    cd_r.set_editor_property("data_index", 0)
    cd_r.set_editor_property("const_default_value", 1.0)
    cd_g = mel.create_material_expression(mat, unreal.MaterialExpressionPerInstanceCustomData, -480, -20)
    cd_g.set_editor_property("data_index", 1)
    cd_g.set_editor_property("const_default_value", 0.25)
    cd_b = mel.create_material_expression(mat, unreal.MaterialExpressionPerInstanceCustomData, -480, 60)
    cd_b.set_editor_property("data_index", 2)
    cd_b.set_editor_property("const_default_value", 0.08)

    em_node = make_custom_node(
        mat, -160, -20, unreal.CustomMaterialOutputType.CMOT_FLOAT3,
        ["R", "G", "B"],
        "return lerp(float3(R, G, B), float3(1.0, 0.96, 0.88), 0.55) * 420.0;",
        "FlareCoreEmissive",
    )
    mel.connect_material_expressions(cd_r, "", em_node, "R")
    mel.connect_material_expressions(cd_g, "", em_node, "G")
    mel.connect_material_expressions(cd_b, "", em_node, "B")
    mel.connect_material_property(em_node, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)

    mat.set_editor_property("used_with_static_lighting", True)
    mel.recompile_material(mat)
    unreal.EditorAssetLibrary.save_asset(path)
    return mat


def build_crowd_flare_smoke_material() -> unreal.Material:
    """Volumetric-lit translucent pyro flare smoke plume drifting through floodlight haze and MegaLights."""
    mel = unreal.MaterialEditingLibrary
    path = f"{MAT_PKG}/M_Gate3_CrowdFlareSmoke"
    mat = ensure_clean_asset(path, unreal.Material, unreal.MaterialFactoryNew())
    reset_material_graph(mat)
    mat.set_editor_property("blend_mode", unreal.BlendMode.BLEND_TRANSLUCENT)
    mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_DEFAULT_LIT)
    tlm_val = getattr(unreal.TranslucencyLightingMode, "TLM_VOLUMETRIC_NON_DIRECTIONAL", None)
    if tlm_val is None:
        tlm_val = unreal.TranslucencyLightingMode.cast(0)
    mat.set_editor_property("translucency_lighting_mode", tlm_val)
    mat.set_editor_property("two_sided", True)
    mat.set_editor_property("used_with_instanced_static_meshes", True)

    cd_r = mel.create_material_expression(mat, unreal.MaterialExpressionPerInstanceCustomData, -560, -200)
    cd_r.set_editor_property("data_index", 0)
    cd_r.set_editor_property("const_default_value", 0.92)
    cd_g = mel.create_material_expression(mat, unreal.MaterialExpressionPerInstanceCustomData, -560, -80)
    cd_g.set_editor_property("data_index", 1)
    cd_g.set_editor_property("const_default_value", 0.25)
    cd_b = mel.create_material_expression(mat, unreal.MaterialExpressionPerInstanceCustomData, -560, 40)
    cd_b.set_editor_property("data_index", 2)
    cd_b.set_editor_property("const_default_value", 0.14)
    cd_op = mel.create_material_expression(mat, unreal.MaterialExpressionPerInstanceCustomData, -560, 160)
    cd_op.set_editor_property("data_index", 3)
    cd_op.set_editor_property("const_default_value", 0.45)

    n_uv = mel.create_material_expression(mat, unreal.MaterialExpressionTextureCoordinate, -560, 280)
    n_wp = mel.create_material_expression(mat, unreal.MaterialExpressionWorldPosition, -560, 380)

    col_node = make_custom_node(
        mat, -180, -80, unreal.CustomMaterialOutputType.CMOT_FLOAT3,
        ["R", "G", "B", "UV"],
        """
        float topLift = lerp(0.86, 1.18, saturate(UV.y));
        return saturate(float3(R, G, B) * topLift);
        """,
        "FlareSmokeAlbedo",
    )
    mel.connect_material_expressions(cd_r, "", col_node, "R")
    mel.connect_material_expressions(cd_g, "", col_node, "G")
    mel.connect_material_expressions(cd_b, "", col_node, "B")
    mel.connect_material_expressions(n_uv, "", col_node, "UV")

    em_node = make_custom_node(
        mat, -180, 60, unreal.CustomMaterialOutputType.CMOT_FLOAT3,
        ["R", "G", "B", "OpacityScale"],
        "float op = saturate(OpacityScale); return float3(R, G, B) * (0.45 * op + 3.4 * op * op);",
        "FlareSmokeScatterEmissive",
    )
    mel.connect_material_expressions(cd_r, "", em_node, "R")
    mel.connect_material_expressions(cd_g, "", em_node, "G")
    mel.connect_material_expressions(cd_b, "", em_node, "B")
    mel.connect_material_expressions(cd_op, "", em_node, "OpacityScale")

    op_node = make_custom_node(
        mat, -180, 200, unreal.CustomMaterialOutputType.CMOT_FLOAT1,
        ["UV", "WorldPos", "OpacityScale"],
        """
        float2 c = (UV - 0.5) * 2.0;
        float r2 = dot(c, c);
        float gauss = exp(-r2 * 4.1) * pow(saturate(1.0 - r2), 1.4);
        float3 p = WorldPos * 0.008;
        float billow = 0.62 + 0.38 * sin(p.x * 2.7 + sin(p.y * 2.3 + p.z * 1.9)) * cos(p.y * 2.1 - p.z * 2.5);
        return saturate(gauss * billow * OpacityScale);
        """,
        "FlareSmokeOpacity",
    )
    mel.connect_material_expressions(n_uv, "", op_node, "UV")
    mel.connect_material_expressions(n_wp, "", op_node, "WorldPos")
    mel.connect_material_expressions(cd_op, "", op_node, "OpacityScale")

    c_rgh = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -180, 340)
    c_rgh.set_editor_property("r", 0.95)
    mel.connect_material_property(col_node, "", unreal.MaterialProperty.MP_BASE_COLOR)
    mel.connect_material_property(em_node, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)
    mel.connect_material_property(c_rgh, "", unreal.MaterialProperty.MP_ROUGHNESS)
    mel.connect_material_property(op_node, "", unreal.MaterialProperty.MP_OPACITY)

    mat.set_editor_property("used_with_static_lighting", True)
    mel.recompile_material(mat)
    unreal.EditorAssetLibrary.save_asset(path)
    return mat


def build_weather_particle_material() -> unreal.Material:
    """Two-sided translucent unlit 3D instanced weather particle card (rain/snow/boot-spray)."""
    mel = unreal.MaterialEditingLibrary
    path = f"{MAT_PKG}/M_Gate3_WeatherParticle"
    mat = ensure_clean_asset(path, unreal.Material, unreal.MaterialFactoryNew())
    reset_material_graph(mat)
    mat.set_editor_property("blend_mode", unreal.BlendMode.BLEND_TRANSLUCENT)
    mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_UNLIT)
    mat.set_editor_property("two_sided", True)
    mat.set_editor_property("used_with_instanced_static_meshes", True)

    p_col = mel.create_material_expression(mat, unreal.MaterialExpressionVectorParameter, -540, -120)
    p_col.set_editor_property("parameter_name", "ParticleColor")
    p_col.set_editor_property("default_value", unreal.LinearColor(0.88, 0.93, 1.0, 1.0))

    p_op = mel.create_material_expression(mat, unreal.MaterialExpressionScalarParameter, -540, 40)
    p_op.set_editor_property("parameter_name", "ParticleOpacity")
    p_op.set_editor_property("default_value", 0.30)

    p_soft = mel.create_material_expression(mat, unreal.MaterialExpressionScalarParameter, -540, 140)
    p_soft.set_editor_property("parameter_name", "Softness")
    p_soft.set_editor_property("default_value", 1.8)

    n_uv = mel.create_material_expression(mat, unreal.MaterialExpressionTextureCoordinate, -540, 260)
    n_wp = mel.create_material_expression(mat, unreal.MaterialExpressionWorldPosition, -740, 380)
    n_wz = mel.create_material_expression(mat, unreal.MaterialExpressionComponentMask, -540, 380)
    n_wz.set_editor_property("r", False)
    n_wz.set_editor_property("g", False)
    n_wz.set_editor_property("b", True)
    n_wz.set_editor_property("a", False)
    mel.connect_material_expressions(n_wp, "", n_wz, "")

    n_shape = make_custom_node(
        mat,
        -240,
        140,
        unreal.CustomMaterialOutputType.CMOT_FLOAT2,
        ["UV", "WorldZ", "ParticleOp", "Softness"],
        """
        float d = length((UV - 0.5) * 2.0);
        float mask = pow(saturate(1.0 - d), max(0.25, Softness));
        float glint = 0.58 + 0.62 * saturate(WorldZ / 1800.0);
        return float2(glint, saturate(mask * ParticleOp));
        """,
        "WeatherParticleCard",
    )
    mel.connect_material_expressions(n_uv, "", n_shape, "UV")
    mel.connect_material_expressions(n_wz, "", n_shape, "WorldZ")
    mel.connect_material_expressions(p_op, "", n_shape, "ParticleOp")
    mel.connect_material_expressions(p_soft, "", n_shape, "Softness")

    c_glint = make_custom_node(mat, -20, -40, unreal.CustomMaterialOutputType.CMOT_FLOAT3, ["p"], "return float3(p.x, p.x, p.x);", "ParticleGlint")
    mel.connect_material_expressions(n_shape, "", c_glint, "p")
    n_em = mel.create_material_expression(mat, unreal.MaterialExpressionMultiply, 140, -40)
    mel.connect_material_expressions(p_col, "RGB", n_em, "A")
    mel.connect_material_expressions(c_glint, "", n_em, "B")

    c_op = make_custom_node(mat, -20, 120, unreal.CustomMaterialOutputType.CMOT_FLOAT1, ["p"], "return p.y;", "ParticleAlpha")
    mel.connect_material_expressions(n_shape, "", c_op, "p")

    mel.connect_material_property(n_em, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)
    mel.connect_material_property(c_op, "", unreal.MaterialProperty.MP_OPACITY)
    mel.recompile_material(mat)
    unreal.EditorAssetLibrary.save_asset(path, only_if_is_dirty=False)
    return mat


def build_kit_material(tex: dict[str, unreal.Texture2D]) -> unreal.Material:
    mel = unreal.MaterialEditingLibrary
    path = f"{MAT_PKG}/M_Gate3_Kit"
    mat = ensure_clean_asset(path, unreal.Material, unreal.MaterialFactoryNew())
    reset_material_graph(mat)

    v_col = mel.create_material_expression(mat, unreal.MaterialExpressionVectorParameter, -320, -140)
    v_col.set_editor_property("parameter_name", "BaseColor")
    v_col.set_editor_property("default_value", unreal.LinearColor(0.2, 0.3, 0.7, 1.0))

    s_rgh = mel.create_material_expression(mat, unreal.MaterialExpressionScalarParameter, -320, 20)
    s_rgh.set_editor_property("parameter_name", "Roughness")
    s_rgh.set_editor_property("default_value", 0.74)

    tc = mel.create_material_expression(mat, unreal.MaterialExpressionTextureCoordinate, -640, 180)
    tc.set_editor_property("u_tiling", 14.0)
    tc.set_editor_property("v_tiling", 14.0)
    s_nrm = make_tex_sample(mat, tex["kit_nrm"], -360, 180, unreal.MaterialSamplerType.SAMPLERTYPE_NORMAL, tc)

    c_met = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -320, 340)
    c_met.set_editor_property("r", 0.0)
    c_spec = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -320, 420)
    c_spec.set_editor_property("r", 0.28)

    mel.connect_material_property(v_col, "", unreal.MaterialProperty.MP_BASE_COLOR)
    mel.connect_material_property(s_rgh, "", unreal.MaterialProperty.MP_ROUGHNESS)
    mel.connect_material_property(s_nrm, "RGB", unreal.MaterialProperty.MP_NORMAL)
    mel.connect_material_property(c_met, "", unreal.MaterialProperty.MP_METALLIC)
    mel.connect_material_property(c_spec, "", unreal.MaterialProperty.MP_SPECULAR)

    mat.set_editor_property("used_with_skeletal_mesh", True)
    mat.set_editor_property("used_with_static_lighting", True)
    mel.recompile_material(mat)
    unreal.EditorAssetLibrary.save_asset(path)
    return mat



def _make_cpd_scalar(mat: unreal.Material, name: str, cpd_index: int, default_val: float, x: int, y: int):
    mel = unreal.MaterialEditingLibrary
    node = mel.create_material_expression(mat, unreal.MaterialExpressionScalarParameter, x, y)
    node.set_editor_property("parameter_name", name)
    node.set_editor_property("default_value", float(default_val))
    node.set_editor_property("use_custom_primitive_data", True)
    node.set_editor_property("primitive_data_index", int(cpd_index))
    return node


def make_custom_hlsl(
    mat: unreal.Material,
    desc: str,
    code: str,
    connections: list[tuple[str, object, str]],
    output_type,
    x: int,
    y: int,
):
    mel = unreal.MaterialEditingLibrary
    node = make_custom_node(mat, x, y, output_type, [c[0] for c in connections], code, desc=desc)
    for in_name, src_node, src_pin in connections:
        mel.connect_material_expressions(src_node, src_pin, node, in_name)
    return node


# Where a shirt is wet (0..1), from the damp armpits and spine of a dry evening to a shirt soaked through. Soak is set per
# player by the bridge from minutes, heat, humidity, wind and rain (FM27LiveBridgeActor_Sweat.cpp).
KIT_SOAK_HLSL = """
struct SoakNoise {
    float h2(float2 p) {
        p = frac(p * float2(123.34, 456.21));
        p += dot(p, p + 45.32);
        return frac(p.x * p.y);
    }
    float vn(float2 p) {
        float2 i = floor(p);
        float2 f = frac(p);
        f = f * f * (3.0 - 2.0 * f);
        return lerp(lerp(h2(i), h2(i + float2(1.0, 0.0)), f.x), lerp(h2(i + float2(0.0, 1.0)), h2(i + float2(1.0, 1.0)), f.x), f.y);
    }
};
SoakNoise sn;
float s = saturate(Soak);
if (s < 0.01) {
    return 0.0;
}
float u = UV.x, v = 1.0 - UV.y, side = abs(u - 0.5);
float torso = saturate((0.168 - side) * 26.0);
float front = torso * saturate((v - 0.012) * 24.0) * saturate((0.42 - v) * 24.0);
float back = torso * saturate((v - 0.42) * 24.0) * saturate((0.88 - v) * 24.0);
float sleeve = saturate((side - 0.155) * 26.0) * saturate((0.262 - side) * 60.0) * saturate((v - 0.29) * 24.0) * saturate((0.61 - v) * 24.0);
float shorts = saturate((side - 0.162) * 26.0) * saturate((0.26 - v) * 24.0);
// How early each part gets wet: armpits and spine, then chest and shoulder blades, then the belly, sleeves and shorts.
float chest = exp(-dot(float2((u - 0.50) / 0.13, (v - 0.29) / 0.12), float2((u - 0.50) / 0.13, (v - 0.29) / 0.12)));
float blades = exp(-dot(float2((u - 0.50) / 0.14, (v - 0.58) / 0.13), float2((u - 0.50) / 0.14, (v - 0.58) / 0.13)));
float spine = exp(-(side * side) / 0.0030) * smoothstep(0.46, 0.58, v) * (1.0 - smoothstep(0.72, 0.88, v));
float3 pitAt = float3((side - 0.165) / 0.050, (v - 0.305) / 0.055, (v - 0.575) / 0.060);
float pit = exp(-pitAt.x * pitAt.x) * max(exp(-pitAt.y * pitAt.y), exp(-pitAt.z * pitAt.z));
float early = front * (0.30 + 0.38 * chest) + back * (0.30 + 0.36 * blades + 0.20 * spine) + sleeve * 0.28 + shorts * (0.06 + 0.22 * saturate((v - 0.08) * 7.0))
            + 0.45 * pit * saturate(front + back + sleeve);
// Only the edge wanders a little. Stronger noise reads as camouflage, not as sweat. Turned, so no edge follows its grid.
float2 cm = float2(0.8 * u - 0.6 * v, 0.6 * u + 0.8 * v) * 198.0;
float n = (sn.vn(cm * 0.09 + Seed * 1.7) + 0.5 * sn.vn(float2(0.6 * cm.x - 0.8 * cm.y, 0.8 * cm.x + 0.6 * cm.y) * 0.21 + Seed)) / 1.5 - 0.5;
float thr = 0.95 - 1.17 * s;
return smoothstep(thr, thr + 0.42, early + 0.26 * n) * saturate(front + back + sleeve + shorts);
"""


# Dirt from the ground on kit and skin: GROUND_HLSL works out what lies on a point of the body (mud, juice, dirt, dirtRgh), the material puts it
# on. FM27LiveBridgeActor_Mud.cpp knows which part of a player touched the ground and sends 15 amounts, three in one number, in the data
# slots 17 to 21 (22 is 1 while this look is on, 23 and 24 are the kind of pitch and how wet it is, for the skin). Place and normal are those of the body at rest, in cm: x to the player's left, y forward, z up.
# All ten bodies have the same bones there. T_KitDirt (prepare_kit_dirt.py) says how hard a point has to be pressed before it takes dirt.
DIRT_TILE_CM = 48.0
# What each kind of pitch leaves (dirt, dirtRgh), how much of it, and how much green juice
GROUND_COLOURS_HLSL = """
int ground = (int)round(PitchSurfaceType);
float wet = saturate(Wetness);
// Soil on grass pitches. Thin dirt is lighter than thick dirt.
dirt = lerp(float3(0.108, 0.083, 0.048), float3(0.062, 0.045, 0.025), wet);
dirtRgh = lerp(0.92, 0.50, wet);
float amount = 1.0, green = lerp(0.85, 0.45, wet);
if (ground == 2) {          // 3G: black rubber crumbs
    dirt = 0.024; dirtRgh = 0.85; amount = 0.62; green = 0.0;
} else if (ground == 3) {   // 4G
    dirt = 0.075; dirtRgh = 0.85; amount = 0.35; green = 0.0;
} else if (ground == 6) {   // clay
    dirt = lerp(float3(0.28, 0.095, 0.045), float3(0.14, 0.042, 0.018), wet); green = 0.0;
} else if (ground == 5) {   // gravel
    dirt = lerp(float3(0.18, 0.185, 0.19), float3(0.08, 0.084, 0.088), wet); green = 0.0;
} else if (ground == 7) {   // sand
    dirt = lerp(float3(0.35, 0.285, 0.185), float3(0.17, 0.135, 0.085), wet); green = 0.0;
} else if (ground == 4) {   // gravel, clay and sand
    dirt = lerp(float3(0.19, 0.13, 0.076), float3(0.09, 0.06, 0.034), wet); green = 0.0;
}
"""
GROUND_HLSL = """
struct Ground {
    float level;        // how hard this point was pressed into the ground, below 0 = not at all
    float3 u, v;        // directions of the print, v = the way it was dragged
    float grain;        // 0 = dragged, 1 = pressed
    float whole;        // 1 = one print across the middle of the body, 0 = one per side, mirrored
    float3 three(float f) {
        uint n = (uint)round(f);        // up to 24 bits, so nothing may be added to it
        return float3(n & 255u, (n >> 8) & 255u, (n >> 16) & 255u) / 255.0;
    }
    // One part of the body. The ground is flat, so a point is pressed less the more it faces away from it. The middle of a mark is dense
    // early on, more dirt makes it wider.
    void part(float amount, float3 n, float3 toGround, float along, float width, float3 dir, float tilt, float grains, float across2) {
        if (amount < 0.01) return;
        float l = amount * 1.45 - 1.15 * ((1.0 - dot(n, toGround)) / width + along * along);
        if (l <= level) return;
        level = l;
        float s, c;
        sincos(tilt, s, c);
        float3 across = across2 > 0.5 ? float3(1.0, 0.0, 0.0) : normalize(cross(toGround, dir));
        u = across * c + dir * s;
        v = dir * c - across * s;
        grain = grains;
        whole = across2;
    }
};
float mud = 0.0, juice = 0.0, dirtRgh = 0.9;
float3 dirt = 0.0;
float3 cmX = ddx(LPos), cmY = ddy(LPos);
if (MudOn > 0.5 && Mud0 + Mud1 + Mud2 + Mud3 + Mud4 > 0.5 && LPos.z < 152.0) {
    Ground gd;
    gd.level = 0.0; gd.u = float3(1.0, 0.0, 0.0); gd.v = float3(0.0, 0.0, 1.0); gd.grain = 1.0; gd.whole = 0.0;
    float3 m0 = gd.three(Mud0), m1 = gd.three(Mud1), m2 = gd.three(Mud2), m3 = gd.three(Mud3), m4 = gd.three(Mud4);
    bool left = LPos.x > 0.0;
    float side = left ? 1.0 : -1.0;
    float3 p = float3(LPos.x * side, LPos.y, LPos.z);           // the right half is the left one mirrored
    float3 n = normalize(float3(LNrm.x * side, LNrm.y, LNrm.z));
    // Limbs have a print each. Hips, back and chest share one, and their two sides fade into each other, so that nothing ends in a straight
    // line down the middle of the body.
    bool limb = OnArm > 0.5 || LPos.z < 62.0;
    float toLeft = smoothstep(-6.0, 6.0, LPos.x);
    float luck = frac(DirtSeed * 0.731 + (limb && !left ? 0.37 : 0.0));
    float4 tilt = (frac(luck * float4(7.13, 13.7, 23.1, 31.9)) - 0.5) * 0.9;
    float legs = left ? m4.y : m4.z;
    if (OnArm > 0.5) {
        // shoulder, elbow, wrist
        float3 a = float3(16.0, 0.7, -22.7), b = float3(12.8, 17.6, -16.4);
        float3 fromS = p - float3(19.0, -2.6, 143.6), fromE = p - float3(35.0, -1.9, 120.9);
        float ta = saturate(dot(fromS, a) / dot(a, a)), tb = saturate(dot(fromE, b) / dot(b, b));
        bool fore = distance(fromE, b * tb) < distance(fromS, a * ta);
        float cm = fore ? 27.8 + 27.2 * tb : 27.8 * ta;
        float amount = left ? m2.y : m2.z;
        gd.part(amount, n, fore ? float3(0.80, -0.59, -0.01) : float3(0.62, -0.62, 0.42), (cm - 31.0) / 27.0, 1.15, normalize(fore ? b : a), tilt.x, 0.65, 0.0);
    } else {
        gd.part(lerp(m0.y, m0.x, toLeft), n, float3(0.80, -0.60, 0.0), (p.z - 84.0) / 27.0, 1.05, float3(0.0, 0.0, 1.0), tilt.x, 0.0, 0.0);      // hip and buttock
        gd.part(lerp(left ? m0.z : m1.x, lerp(m1.x, m0.z, toLeft), smoothstep(70.0, 78.0, p.z)), n, float3(0.26, 0.966, 0.0), (p.z - 73.0) / 17.0, 0.75, float3(0.0, 0.0, 1.0), tilt.y, 0.15, 0.0);     // front of the thigh
        gd.part(lerp(m1.z, m1.y, toLeft), n, float3(0.45, -0.89, 0.0), (p.z - 125.0) / 26.0, 0.85, float3(0.0, 0.0, 1.0), tilt.z, 0.45, 1.0);    // back
        gd.part(m2.x, n, float3(0.0, 1.0, 0.0), (p.z - 116.0) / 25.0, 0.70, float3(0.0, 0.0, 1.0), tilt.w, 0.30, 1.0);              // chest and belly
        gd.part(left ? m3.x : m3.y, n, float3(0.10, 0.995, 0.0), (p.z - 46.0) / 13.0, 1.0, float3(0.0, 0.0, 1.0), tilt.z, 0.40, 0.0);      // knee
        gd.part(left ? m3.z : m4.x, n, float3(0.86, -0.51, 0.0), (p.z - 31.0) / 28.0, 1.10, float3(0.0, 0.0, 1.0), tilt.w, 0.10, 0.0);     // outside of the lower leg
        // What running throws up: brown from below
        float3 flat = abs(n.y) > abs(n.x) ? float3(0.0, n.y > 0.0 ? 1.0 : -1.0, 0.0) : float3(n.x > 0.0 ? 1.0 : -1.0, 0.0, 0.0);
        gd.part(legs * 0.90 * step(p.z, 58.0), flat, flat, sqrt(saturate((p.z - 6.0) / 46.0)), 1.0, float3(0.0, 0.0, 1.0), 0.0, 0.8, 0.0);
    }
    // The same sizes as in prepare_kit_dirt.py
    const float perCm = 1.0 / 48.0;
    float mirror = gd.whole > 0.5 ? 1.0 : side;
    p.x = LPos.x * mirror;
    cmX.x *= mirror; cmY.x *= mirror;
    float cmPixel = max(length(cmX), length(cmY));
    float2 shift = frac(luck * float2(17.3, 41.9));
    float4 print = Texture2DSampleGrad(Dirt, DirtSampler, float2(dot(p, gd.u), dot(p, gd.v)) * perCm + shift,
                                       float2(dot(cmX, gd.u), dot(cmX, gd.v)) * perCm, float2(dot(cmY, gd.u), dot(cmY, gd.v)) * perCm);
    float hard = lerp(print.r, print.g, gd.grain) * 0.92;
    // Nothing on the shoulders and the collar, a fallen player does not lie on them
    float level = gd.level - 0.22 * saturate(Hollow) * step(0.02, gd.level) - 1.2 * smoothstep(136.0, 151.0, LPos.z);
    level = min(level, 0.95);       // where the cloth lay in a crease it stays clean, however hard the fall
    // From far the streaks are smaller than a pixel. The picture is a ranking, so the share of dirty points is the level itself.
    float far = smoothstep(0.12, 0.60, cmPixel);
    float thick = saturate((level - hard) * 1.6);
    // Between the streaks lies a thin film of dust, but not in the folds of the cloth
    float film = 0.42 * smoothstep(0.0, 0.75, level) * (0.6 + 0.8 * print.a) * (1.0 - smoothstep(0.80, 0.92, hard));
    float streaks = smoothstep(hard - 0.05, hard + 0.19, level);
    mud = level <= 0.0 ? 0.0 : lerp(streaks + (1.0 - streaks) * film, saturate(level * 1.08), far);
    juice = level <= 0.0 ? 0.0 : smoothstep(hard - 0.50, hard + 0.30, level) * saturate(level * 5.0);
    // Drops above it, on the legs and the back of the shorts
    float dropLevel = OnArm > 0.5 ? 0.0 : legs * 0.62 * (1.0 - saturate((p.z - 20.0) / 74.0)) * (1.0 - far);
    if (dropLevel > 0.01) {
        float3 w = abs(n.y) > abs(n.x) ? float3(1.0, 0.0, 0.0) : float3(0.0, 1.0, 0.0);
        float order = Texture2DSampleGrad(Dirt, DirtSampler, float2(dot(p, w), p.z) * perCm + shift.yx, float2(dot(cmX, w), cmX.z) * perCm, float2(dot(cmY, w), cmY.z) * perCm).b;
        mud = max(mud, 0.9 * (1.0 - smoothstep(dropLevel - 0.02, dropLevel + 0.02, order)));
    }
""" + GROUND_COLOURS_HLSL + """    dirt *= lerp(1.20, 0.66, thick) * lerp(0.78, 1.22, print.a) * lerp(0.80, 1.35, lerp(hard, 0.45, far));
    mud *= amount * lerp(0.80, 0.96, thick);
    juice *= green;
}
"""
MUD_INPUTS = ("Mud0", "Mud1", "Mud2", "Mud3", "Mud4", "MudOn")      # data slots 17 to 22


def add_ground_dirt(mat, dirt_tex, colour, roughness, on_arm: str, hollow, surface, wetness, juice_strength: float, x: int, y: int, uv=None):
    """Puts the dirt of the ground on a surface. on_arm: HLSL that is 1 on arms and sleeves (UV, LPos). Returns colour and roughness."""
    mel = unreal.MaterialEditingLibrary
    rest = []
    for i, kind in enumerate((unreal.MaterialExpressionPreSkinnedPosition, unreal.MaterialExpressionPreSkinnedNormal)):
        through = mel.create_material_expression(mat, unreal.MaterialExpressionVertexInterpolator, x - 260, y + 100 * i)
        mel.connect_material_expressions(mel.create_material_expression(mat, kind, x - 460, y + 100 * i), "", through, "")
        rest.append(through)
    t_dirt = mel.create_material_expression(mat, unreal.MaterialExpressionTextureObject, x - 260, y + 220)
    t_dirt.set_editor_property("texture", dirt_tex)
    t_dirt.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR)
    if uv is None:
        uv = mel.create_material_expression(mat, unreal.MaterialExpressionTextureCoordinate, x - 460, y + 300)
    arm = make_custom_hlsl(mat, "OnArm", f"return {on_arm};", [("UV", uv, ""), ("LPos", rest[0], "")], unreal.CustomMaterialOutputType.CMOT_FLOAT1, x - 260, y + 340)
    if hollow is None:
        hollow = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, x - 260, y + 420)
    both = make_custom_hlsl(
        mat, "GroundDirt", GROUND_HLSL + f"""
float3 stained = BaseCol * lerp(float3(1.0, 1.0, 1.0), float3(0.62, 0.60, 0.27), juice * {juice_strength});
return float4(lerp(stained, dirt, mud), lerp(BaseRgh, dirtRgh, mud));
""",
        [("BaseCol", colour, ""), ("BaseRgh", roughness, ""), ("LPos", rest[0], ""), ("LNrm", rest[1], ""), ("Dirt", t_dirt, ""), ("OnArm", arm, ""),
         ("Hollow", hollow, ""), ("DirtSeed", _make_cpd_scalar(mat, "StainSeed", 5, 1.0, x - 260, y + 500), ""), ("PitchSurfaceType", surface, ""),
         ("Wetness", wetness, "")]
        + [(name, _make_cpd_scalar(mat, name, 17 + i, 0.0, x - 260, y + 580 + 80 * i), "") for i, name in enumerate(MUD_INPUTS)],
        unreal.CustomMaterialOutputType.CMOT_FLOAT4, x, y)
    outs = []
    for channels in ("rgb", "a"):
        mask = mel.create_material_expression(mat, unreal.MaterialExpressionComponentMask, x + 220, y + 100 * len(outs))
        for channel in "rgba":
            mask.set_editor_property(channel, channel in channels)
        mel.connect_material_expressions(both, "", mask, "")
        outs.append(mask)
    return outs


def build_kit_cloth_material(tex: dict[str, unreal.Texture2D], path: str = f"{MAT_PKG}/M_Gate3_KitCloth") -> unreal.Material:
    """Master kit material: Sortitoutsi kit PNG + our knit, seams and collar ribs + Phase 4B per-player
    surface-aware mud/grass/clay/crumb stains, athletic sweat darkening, and GPU aerodynamic kit flutter.
    Uses CustomPrimitiveData[0..8], [10..16] and, for the dirt of the ground, [17..22] (9 is the boots; 2 is how soaked the shirt is, 13-15 the skin tone under it); slot 8 is the shirt number, printed on the back by KitPrint (kit_print.py), 25-27 the name above it and the number on the shorts, and
    10-12 mix the simulated shirt creases (prepare_shirt_folds.py) with the arms and the back.
    With PrintLayout 1 the kit's colours and the number follow the third UV layer, which goes around the body (lay_kit_print.py).
    Matches use the plugin's own copy, M_KitCloth: run build_kit_cloth.py as well after a change here.
    """
    mel = unreal.MaterialEditingLibrary
    mat = unreal.load_asset(path) or ensure_clean_asset(path, unreal.Material, unreal.MaterialFactoryNew())
    reset_material_graph(mat)
    mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_CLOTH)

    v_col = mel.create_material_expression(mat, unreal.MaterialExpressionVectorParameter, -960, -280)
    v_col.set_editor_property("parameter_name", "BaseColor")
    v_col.set_editor_property("default_value", unreal.LinearColor(0.2, 0.3, 0.7, 1.0))

    p_tex = mel.create_material_expression(mat, unreal.MaterialExpressionTextureSampleParameter2D, -960, -100)
    p_tex.set_editor_property("parameter_name", "KitTexture")
    p_tex.set_editor_property("texture", tex["fab48_col"])
    p_tex.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_COLOR)
    uv_kit = []
    for channel in (0, 2):
        uv_kit.append(mel.create_material_expression(mat, unreal.MaterialExpressionTextureCoordinate, -1300, -100 + 60 * channel))
        uv_kit[-1].set_editor_property("coordinate_index", channel)
    s_layout = make_scalar_param(mat, "PrintLayout", 0.0, -1300, 100)
    uv_print = make_custom_hlsl(
        mat, "PrintPlace", "return lerp(UV, Around, step(0.5, PrintLayout));",
        [("UV", uv_kit[0], ""), ("Around", uv_kit[1], ""), ("PrintLayout", s_layout, "")],
        unreal.CustomMaterialOutputType.CMOT_FLOAT2, -1120, -60)
    mel.connect_material_expressions(uv_print, "", p_tex, "UVs")

    s_use = mel.create_material_expression(mat, unreal.MaterialExpressionScalarParameter, -960, 80)
    s_use.set_editor_property("parameter_name", "UseKitTexture")
    s_use.set_editor_property("default_value", 0.0)

    clamp_use = mel.create_material_expression(mat, unreal.MaterialExpressionClamp, -760, 80)
    mel.connect_material_expressions(s_use, "", clamp_use, "")

    lerp_col = mel.create_material_expression(mat, unreal.MaterialExpressionLinearInterpolate, -580, -180)
    mel.connect_material_expressions(v_col, "", lerp_col, "A")
    mel.connect_material_expressions(p_tex, "RGB", lerp_col, "B")
    mel.connect_material_expressions(clamp_use, "", lerp_col, "Alpha")

    s_rgh = mel.create_material_expression(mat, unreal.MaterialExpressionScalarParameter, -960, 220)
    s_rgh.set_editor_property("parameter_name", "Roughness")
    s_rgh.set_editor_property("default_value", 0.78)

    s_surf = mel.create_material_expression(mat, unreal.MaterialExpressionScalarParameter, -960, 320)
    s_surf.set_editor_property("parameter_name", "PitchSurfaceType")
    s_surf.set_editor_property("default_value", 1.0)

    s_wet = mel.create_material_expression(mat, unreal.MaterialExpressionScalarParameter, -960, 400)
    s_wet.set_editor_property("parameter_name", "WeatherWetness")
    s_wet.set_editor_property("default_value", 0.0)

    # Per-player CustomPrimitiveData[0..7] (zero extra MIDs, zero extra samplers)
    cpd_low = _make_cpd_scalar(mat, "LowerStain", 0, 0.0, -960, 500)
    cpd_upp = _make_cpd_scalar(mat, "UpperStain", 1, 0.0, -960, 580)
    cpd_swt = _make_cpd_scalar(mat, "ShirtSoak", 2, 0.0, -960, 660)
    cpd_ax = _make_cpd_scalar(mat, "AirflowX", 3, 0.0, -960, 740)
    cpd_ay = _make_cpd_scalar(mat, "AirflowY", 4, 0.0, -960, 820)
    cpd_seed = _make_cpd_scalar(mat, "StainSeed", 5, 1.0, -960, 900)
    cpd_side = _make_cpd_scalar(mat, "StainSide", 6, 0.0, -960, 980)
    cpd_flt = _make_cpd_scalar(mat, "FlutterAmp", 7, 0.0, -960, 1060)

    uv0 = mel.create_material_expression(mat, unreal.MaterialExpressionTextureCoordinate, -960, -400)
    cloth_tex = []
    for i, key in enumerate(("kit_knit", "kit_seams")):
        t_cloth = mel.create_material_expression(mat, unreal.MaterialExpressionTextureObject, -1120, 380 + i * 160)
        t_cloth.set_editor_property("texture", tex[key])
        t_cloth.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR)
        cloth_tex.append(t_cloth)
    # How the kit is made: knit with breathing holes (1 cm a tile, prepare_kit_knit.py), and seams, stitched hems and the
    # ribbed collar (prepare_kit_seams.py). rg = slopes, b = shade, a = how rough. Socks have their own ribs in KitPrint.
    c_sewn = make_custom_hlsl(
        mat, "KitSewn", """
float4 seam = Texture2DSample(Seams, SeamsSampler, UV);
float2 px = UV * 1024.0;
float shirt = step(abs(UV.x - 0.5), 0.262);
float shorts = (1.0 - shirt) * step(0.765, UV.y);
float2 k = UV * 198.0; // the template is 1024 pixels for about 198 cm
float4 knit = Texture2DSample(Knit, KnitSampler, k);
float squeezed = step(abs(UV.x - 0.5), 0.15) * saturate(3.0 - min(abs(px.y - 538.0), abs(px.y - 655.0)));
float cloth = saturate(shirt + shorts) * (1.0 - 0.75 * seam.a) * (1.0 - squeezed);
float2 slope = (knit.rg - 0.5) * 2.0 * cloth * KnitAmount + (seam.rg - 0.5) * 2.0 * SeamAmount;
float shade = lerp(1.0, knit.b, cloth * 0.75) * lerp(1.0, seam.b, SeamAmount);
// Seen from far the loops are smaller than a pixel and only their spread is left: rougher, never glossier.
float tiny = saturate(max(fwidth(k.x), fwidth(k.y)) * 1.6);
return float4(slope, shade, 0.94 + 0.10 * cloth * tiny + 0.08 * seam.a);
""",
        [
            ("UV", uv0, ""),
            ("Knit", cloth_tex[0], ""),
            ("Seams", cloth_tex[1], ""),
            ("KnitAmount", make_scalar_param(mat, "KnitAmount", 0.55, -1120, 700), ""),
            ("SeamAmount", make_scalar_param(mat, "SeamAmount", 1.0, -1120, 780), ""),
        ],
        unreal.CustomMaterialOutputType.CMOT_FLOAT4, -880, 420,
    )

    # Sponsor and badge are a plastic film pressed onto the chest: where the art differs from its own blur, it shines more.
    p_soft = mel.create_material_expression(mat, unreal.MaterialExpressionTextureSampleParameter2D, -960, 200)
    p_soft.set_editor_property("parameter_name", "KitTexture")
    p_soft.set_editor_property("texture", tex["fab48_col"])
    p_soft.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_COLOR)
    p_soft.set_editor_property("mip_value_mode", unreal.TextureMipValueMode.TMVM_MIP_LEVEL)
    p_soft.set_editor_property("const_mip_value", 6)
    mel.connect_material_expressions(uv_print, "", p_soft, "UVs")
    mul_rgh = make_custom_hlsl(
        mat, "KitRoughness", """
float2 c = abs(UV - float2(0.5, 0.765));
float chest = saturate((0.115 - c.x) * 40.0) * saturate((0.10 - c.y) * 40.0);
float film = chest * saturate((distance(Art, Soft) - 0.25) * 4.0) * saturate(UseKit);
return Rgh * Sewn.a * lerp(1.0, 0.68, film);
""",
        [("Rgh", s_rgh, ""), ("Sewn", c_sewn, ""), ("UV", uv_print, ""), ("Art", p_tex, "RGB"), ("Soft", p_soft, "RGB"), ("UseKit", s_use, "")],
        unreal.CustomMaterialOutputType.CMOT_FLOAT1, -400, 320,
    )

    # Shirt number printed into the cloth, then kit art turned into cloth colour (RGB + roughness in A).
    cpd_num = _make_cpd_scalar(mat, "ShirtNumber", 8, 0.0, -960, 1140)
    v_num = mel.create_material_expression(mat, unreal.MaterialExpressionVectorParameter, -960, 1220)
    v_num.set_editor_property("parameter_name", "NumberColor")
    v_num.set_editor_property("default_value", unreal.LinearColor(0.9, 0.9, 0.9, 1.0))
    t_num = mel.create_material_expression(mat, unreal.MaterialExpressionTextureObject, -960, 1400)
    t_num.set_editor_property("texture", tex["num_atlas"])
    t_num.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR)
    v_shorts = mel.create_material_expression(mat, unreal.MaterialExpressionVectorParameter, -1160, 1220)
    v_shorts.set_editor_property("parameter_name", "ShortsNumberColor")
    v_shorts.set_editor_property("default_value", unreal.LinearColor(0.9, 0.9, 0.9, 1.0))
    at_rest = mel.create_material_expression(mat, unreal.MaterialExpressionVertexInterpolator, -1160, 1500)
    mel.connect_material_expressions(mel.create_material_expression(mat, unreal.MaterialExpressionPreSkinnedPosition, -1360, 1500), "", at_rest, "")
    v_line = mel.create_material_expression(mat, unreal.MaterialExpressionVectorParameter, -1160, 1300)
    v_line.set_editor_property("parameter_name", "PrintLine")
    v_line.set_editor_property("default_value", unreal.LinearColor(1.0, 1.0, 1.0, 0.0))
    t_name = mel.create_material_expression(mat, unreal.MaterialExpressionTextureObjectParameter, -1160, 1400)
    t_name.set_editor_property("parameter_name", "ShirtNames")      # one texture per match, drawn by the plugin
    t_name.set_editor_property("texture", tex["num_atlas"])
    t_name.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR)
    print_hlsl = kit_print.KIT_PRINT_HLSL + """// Sock ribs, about 4.5 mm apart, gone before they get smaller than a pixel.
float sockV = 1.0 - UV.y;
float sock = step(abs(abs(UV.x - 0.5) - 0.38), 0.125) * step(0.30, sockV) * step(sockV, 0.60);
float ribPhase = UV.x * 1024.0 / 3.0;
float ribFade = saturate(1.4 - fwidth(ribPhase) * 2.2);
art *= 1.0 - sock * ribFade * (0.16 + 0.16 * cos(ribPhase * 6.2832));
// Kit art is drawn to look right on a screen, cloth throws back a share of the light: white polyester about 0.72.
// KitLight 0 is the way of Dec 2026, made for a brighter exposure than today's: coloured shirts were darker against the grass
// than on TV. 1 lifts red and blue by a quarter. The power keeps colours apart as real shirts do (a royal blue shirt has 5 to 11
// times as much blue as green, its art 5): plain scaling turned royal blue into azure. 2 is brighter still, blue gets paler.
float3 clothBefore = art / (2.6 - 1.35 * art);
float3 clothNow = 0.775 * pow(max(art, 0.0), 1.25);
float3 cloth = KitLight < 1.0 ? lerp(clothBefore, clothNow, KitLight) : lerp(clothNow, 0.77 * pow(max(art, 0.0), 1.10), KitLight - 1.0);
float lum = dot(cloth, float3(0.2126, 0.7152, 0.0722));
// Black polyester still throws back about 2% of the light. Below that a black kit was a hole in the picture at night.
cloth = lerp(float3(lum, lum, lum), cloth, KitSaturation) + lerp(0.019, 0.010, saturate(lum / 0.04));
return float4(cloth, lerp(BaseRgh, 0.50, print * 0.8));
"""
    c_print = make_custom_hlsl(
        mat, "KitPrint", print_hlsl,
        [
            ("KitCol", lerp_col, ""),
            ("BaseRgh", mul_rgh, ""),
            ("UV", uv_print, ""),
            ("ShirtNumber", cpd_num, ""),
            ("NumberColor", v_num, ""),
            ("NumTex", t_num, ""),
            ("NameTex", t_name, ""),
            ("NameSlot", _make_cpd_scalar(mat, "NameSlot", 25, 0.0, -960, 1480), ""),
            ("NameSqueeze", _make_cpd_scalar(mat, "NameSqueeze", 26, 1.0, -960, 1540), ""),
            ("ShortsNumber", _make_cpd_scalar(mat, "ShortsNumber", 27, 0.0, -960, 1600), ""),
            ("ShortsNumberColor", v_shorts, ""),
            ("PrintLine", v_line, "RGBA"),
            ("BodyPos", at_rest, ""),
            ("PrintLayout", s_layout, ""),
            ("KitSaturation", make_scalar_param(mat, "KitSaturation", 0.80, -960, 1320), ""),
            ("KitLight", make_scalar_param(mat, "KitLight", 1.0, -960, 1360), ""),
        ],
        unreal.CustomMaterialOutputType.CMOT_FLOAT4, -380, -40,
    )
    print_col = mel.create_material_expression(mat, unreal.MaterialExpressionComponentMask, -280, -140)
    print_rgh = mel.create_material_expression(mat, unreal.MaterialExpressionComponentMask, -280, 80)
    for node, channels in ((print_col, "rgb"), (print_rgh, "a")):
        for channel in "rgba":
            node.set_editor_property(channel, channel in channels)
        mel.connect_material_expressions(c_print, "", node, "")

    # Phase 4B Custom HLSL: UV-targeted surface-aware mud/grass/clay/crumb stains + athletic sweat (returns RGB + Roughness in A)
    stain_hlsl = """
struct KitNoise {
    float h2(float2 p) {
        p = frac(p * float2(123.34, 456.21));
        p += dot(p, p + 45.32);
        return frac(p.x * p.y);
    }
    float vn(float2 p) {
        float2 i = floor(p);
        float2 f = frac(p);
        f = f * f * (3.0 - 2.0 * f);
        float a = h2(i);
        float b = h2(i + float2(1.0, 0.0));
        float c = h2(i + float2(0.0, 1.0));
        float d = h2(i + float2(1.0, 1.0));
        return lerp(lerp(a, b, f.x), lerp(c, d, f.x), f.y);
    }
    float fbm(float2 p) {
        return vn(p) * 0.56 + vn(p * 2.13 + 11.7) * 0.30 + vn(p * 4.61 + 29.3) * 0.14;
    }
};
KitNoise kn;

float3 col = BaseCol;
float rgh = BaseRgh;
float lowA = saturate(LowerStain) * step(MudOn, 0.5);      // the look before 26 Dec 2026, GroundDirt replaces it
float uppA = saturate(UpperStain) * step(MudOn, 0.5);
float wetCloth = saturate(Soaked);
if (lowA + uppA + wetCloth < 0.004) {
    return float4(col, rgh);
}

float u = UV.x;
// UE5 flips V on skeletal FBX import (v_ue = 1 - v_blender = y_px/1024); invert back to Sortitoutsi px_to_uv!
float v = 1.0 - UV.y;
float2 sp = float2(u * 14.0 + StainSeed * 1.37, v * 14.0 + StainSeed * 2.19);
float nMacro = kn.fbm(sp);
float nFine = kn.vn(sp * 3.8 + 7.1);
float nStreak = kn.fbm(float2(u * 8.0 + StainSeed * 0.71, v * 26.0 + StainSeed * 1.83));

// Exact Sortitoutsi 1024x1024 UV region masks
// 1. Socks: u < 0.24 or u > 0.76, v in [0.30, 0.60] (v=0.324 ankle, v=0.574 cuff in Blender px_to_uv)
float sockU = saturate((0.245 - u) * 30.0) + saturate((u - 0.755) * 30.0);
float sockV = saturate((v - 0.29) * 20.0) * saturate((0.61 - v) * 20.0);
float isSock = saturate(sockU) * sockV;
float sockAnkleGrad = saturate((0.52 - v) / 0.20);
float sockStain = isSock * lowA * smoothstep(0.22, 0.76, nMacro * 0.65 + nFine * 0.35 + sockAnkleGrad * 0.52);

// 2. Shorts: u < 0.335 or u > 0.665, v <= 0.255 (v=0.01 hem, v=0.23 waist)
float shortU = saturate((0.338 - u) * 26.0) + saturate((u - 0.662) * 26.0);
float shortV = saturate((0.26 - v) * 24.0);
float isShort = saturate(shortU) * shortV;
float sideBias = (u < 0.5) ? saturate(0.65 - StainSide * 0.45) : saturate(0.65 + StainSide * 0.45);
float shortHemGrad = saturate((0.15 - v) / 0.14);
float shortLow = isShort * lowA * shortHemGrad * smoothstep(0.32, 0.80, nMacro * 0.65 + nFine * 0.35 + 0.18);
float shortSkid = isShort * uppA * sideBias * smoothstep(0.26, 0.72, nStreak * 0.62 + nMacro * 0.38 + 0.22);

// 3. Jersey torso (front v 0.02..0.37, back v 0.47..0.87, u 0.34..0.66) + sleeves (u < 0.345 or u > 0.655, excludes crew collar!)
// Front hem is v=0.027 (y_px=996), back hem is v=0.863 (y_px=140)
float inTorsoU = saturate((u - 0.335) * 26.0) * saturate((0.665 - u) * 26.0);
float isFront = inTorsoU * saturate((v - 0.015) * 24.0) * saturate((0.375 - v) * 24.0);
float isBack = inTorsoU * saturate((v - 0.465) * 24.0) * saturate((0.875 - v) * 24.0);
float sleeveU = saturate(saturate((0.345 - u) * 26.0) + saturate((u - 0.655) * 26.0));
float isSleeve = sleeveU * saturate((v - 0.295) * 24.0) * saturate((0.605 - v) * 24.0) * (1.0 - isSock);
float flankFactor = saturate(abs(u - 0.5) / 0.14);
float lowerTorsoFront = saturate((0.22 - v) / 0.18);
float lowerTorsoBack = saturate((v - 0.68) / 0.18);
float jerseySkidZone = isFront * (0.35 + 0.65 * max(lowerTorsoFront, flankFactor * 0.85))
                     + isBack * (0.45 + 0.55 * max(lowerTorsoBack, flankFactor * 0.80))
                     + isSleeve * 0.65;
float jerseyStain = saturate(jerseySkidZone) * uppA * smoothstep(0.32, 0.78, nStreak * 0.55 + nMacro * 0.45 + 0.12);

// Surface-aware stain pigment (mirrors Phase 2B PitchSurface 1..8)
int sType = (int)round(PitchSurfaceType);
float wet = saturate(Wetness);
float3 mudCol = lerp(float3(0.115, 0.082, 0.044), float3(0.048, 0.032, 0.018), wet);
float3 grassStreakCol = float3(0.068, 0.138, 0.032);
float grassStreakMask = saturate((nStreak - 0.46) * 2.8) * saturate(shortSkid + jerseyStain * 0.85);
float3 stainCol = lerp(mudCol, grassStreakCol, grassStreakMask * 0.52);
float stainRgh = lerp(0.90, 0.36, wet);
float surfMult = 1.0;

if (sType == 8) {
    // Hybrid GrassMaster: cleaner mud, slightly more grass streak
    surfMult = 0.78;
    stainCol = lerp(mudCol * 1.05, grassStreakCol, grassStreakMask * 0.65);
} else if (sType == 2) {
    // 3G SyntheticSoft: black SBR rubber-crumb scuff, never brown mud
    surfMult = 0.72;
    stainCol = float3(0.025, 0.026, 0.028);
    stainRgh = lerp(0.84, 0.48, wet);
} else if (sType == 3) {
    // 4G SyntheticHard: faint neutral carpet scuff
    surfMult = 0.28;
    stainCol = float3(0.075, 0.078, 0.074);
    stainRgh = 0.80;
} else if (sType == 6) {
    // Clay (Ascheplatz): brick terracotta dust skid
    surfMult = 1.10;
    stainCol = lerp(float3(0.28, 0.095, 0.045), float3(0.14, 0.042, 0.018), wet);
    stainRgh = lerp(0.95, 0.44, wet);
} else if (sType == 5) {
    // Gravel: grey shale dust
    surfMult = 0.95;
    stainCol = lerp(float3(0.18, 0.185, 0.19), float3(0.08, 0.084, 0.088), wet);
    stainRgh = lerp(0.94, 0.46, wet);
} else if (sType == 7) {
    // Sand: warm coastal sand
    surfMult = 0.92;
    stainCol = lerp(float3(0.35, 0.285, 0.185), float3(0.17, 0.135, 0.085), wet);
    stainRgh = lerp(0.94, 0.45, wet);
} else if (sType == 4) {
    // GravelClaySand: mixed ochre earth
    surfMult = 1.0;
    stainCol = lerp(float3(0.19, 0.13, 0.076), float3(0.09, 0.06, 0.034), wet);
    stainRgh = lerp(0.94, 0.44, wet);
}

float totalStain = saturate(max(max(sockStain, shortLow), max(shortSkid * 0.92, jerseyStain * 0.86)) * surfMult);

// Wet cloth: darker and stronger in colour. Pale cloth also lets the skin through where it sticks to the body.
float clothLum = dot(col, float3(0.2126, 0.7152, 0.0722));
float3 wetCol = max(lerp(float3(clothLum, clothLum, clothLum), col, 1.25), 0.0) * lerp(0.56, 0.86, smoothstep(0.10, 0.55, clothLum));
float stuck = 1.0 - saturate(Folds.z * 1.6);       // creases stand off the body and stay a little lighter
wetCol = lerp(wetCol, float3(SkinR, SkinG, SkinB), 0.28 * smoothstep(0.22, 0.60, clothLum) * wetCloth * stuck);
col = lerp(col, wetCol, wetCloth * lerp(0.70, 1.0, stuck));
rgh = lerp(rgh, 0.52, wetCloth * 0.8);

// Composite stains on top of kit color & roughness
col = lerp(col, stainCol, totalStain * 0.86);
rgh = lerp(rgh, stainRgh, totalStain * 0.80);

return float4(col, saturate(rgh));
"""
    # Shirt creases: slopes (rg) and cavity (b), mixed by pose. The right arm is the left arm set mirrored.
    folds_hlsl = """
struct SockCloth {
    float h2(float2 p) { p = frac(p * float2(127.1, 311.7)); p += dot(p, p + 34.5); return frac(p.x * p.y); }
    // Smooth noise that repeats after n cells of x, so that it closes at the back of the leg
    float vn(float2 p, float n) {
        float2 i = floor(p), f = frac(p);
        f = f * f * (3.0 - 2.0 * f);
        float l = i.x - n * floor(i.x / n), r = fmod(l + 1.0, n);
        return lerp(lerp(h2(float2(l, i.y)), h2(float2(r, i.y)), f.x), lerp(h2(float2(l, i.y + 1.0)), h2(float2(r, i.y + 1.0)), f.x), f.y);
    }
    // Height of the cloth. q.x: around the leg 0..1, q.y: down the sock 0..1 (1 = 5.5 cm above the ground)
    float up(float2 q, float s) {
        float2 a = float2(q.x * 3.0, q.y * 19.0 + s * 17.3 + 2.4 * vn(float2(q.x * 5.0, q.y * 5.0 + s * 9.1), 5.0));
        float rolls = smoothstep(0.18, 0.84, vn(a, 3.0)) + 0.3 * smoothstep(0.30, 0.80, vn(float2(a.x * 2.0, a.y * 1.8 + 11.0), 6.0));
        float place = 0.8 * smoothstep(0.52, 0.80, q.y) + 0.2 * smoothstep(0.25, 0.50, q.y);
        return rolls * place;
    }
};
// Socks: rolls at the ankle, different for every player and leg
if (UV.y > 0.424 && UV.y < 0.678 && (UV.x < 0.228 || UV.x > 0.772)) {
    float2 q = float2(((UV.x < 0.5 ? UV.x - 0.0078 : UV.x - 0.7754) / 0.2168 - 0.05) / 0.9, (UV.y - 0.4258) / 0.25);
    float seen = saturate(1.0 - fwidth(q.y) * 45.0) * SockFolds;         // too small to see from the TV camera: no flicker
    if (seen <= 0.0) return 0.0;
    SockCloth sc;
    float s = SockSeed + step(0.5, UV.x) * 3.7;
    float2 e = float2(0.0044, 0.0016);
    float h = sc.up(q, s);
    float2 slope = float2(h - sc.up(q + float2(e.x, 0), s), h - sc.up(q + float2(0, e.y), s)) / float2(e.x * 23.4, e.y * 39.0) * 0.8;
    return float3(clamp(slope, -0.9, 0.9) * seen, saturate(0.9 - h) * smoothstep(0.55, 0.80, q.y) * seen);
}
float4 a = Texture2DSample(TexA, TexASampler, UV);
float4 b = Texture2DSample(TexB, TexBSampler, UV);
// Top of the shoulder. The layout squeezes 10 cm of cloth behind it into row 538 and 7 cm in front into row 656: folds would smear there and turn
// single triangles the wrong way. The sleeve between them crumpled in the simulation of the raised arm, on photos it is smooth.
float2 shoulder = float2(abs(UV.x - 0.5), UV.y) * 1024.0;
float onTop = smoothstep(50.0, 60.0, shoulder.x) * (1.0 - smoothstep(150.0, 200.0, shoulder.x)) * ShoulderCalm;
float behind = 538.0 - shoulder.y;
float ahead = shoulder.y - 656.0;
float rows = min(behind > 0.0 ? smoothstep(3.0, 28.0, behind) : smoothstep(1.5, 12.0, -behind), ahead > 0.0 ? smoothstep(3.0, 28.0, ahead) : smoothstep(1.5, 12.0, -ahead));
float smeared = lerp(1.0, rows, onTop);
float raised = lerp(1.0, max(smoothstep(3.0, 28.0, behind), smoothstep(3.0, 28.0, ahead)), onTop);
// Shorts: their own folds, whatever the arms and the back do.
if (UV.y > 0.755 && abs(UV.x - 0.5) > 0.19) {
    return float3((a.rg - 0.5) * 3.0, b.b);
}
float2 uvm = float2(1.0 - UV.x, UV.y);
float4 am = Texture2DSample(TexA, TexASampler, uvm);
float cavM = Texture2DSample(TexB, TexBSampler, uvm).a;
float wl = saturate(ArmL);
float wr = saturate(ArmR);
float wb = saturate(Bend) * 0.8;
float wn = saturate(1.0 - 0.75 * max(max(wl, wr), wb));
float total = max(1.0, (wl + wr + wb + wn) * 0.75);
float2 s = (a.rg - 0.5) * wn + ((a.ba - 0.5) * wl + (am.ba - 0.5) * float2(-1.0, 1.0) * wr) * raised + (b.rg - 0.5) * wb;
float cav = b.b * wn + (b.a * wl + cavM * wr) * raised;
return float3(s * 3.0 * FoldAmount, saturate(cav * FoldAmount)) * smeared / total;
"""
    tex_objs = []
    for i, key in enumerate(("folds_a", "folds_b")):
        t_fold = mel.create_material_expression(mat, unreal.MaterialExpressionTextureObject, -960, 1480 + i * 120)
        t_fold.set_editor_property("texture", tex[key])
        t_fold.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR)
        tex_objs.append(t_fold)
    cpd_arm_l = _make_cpd_scalar(mat, "FoldArmL", 10, 0.0, -960, 1720)
    cpd_arm_r = _make_cpd_scalar(mat, "FoldArmR", 11, 0.0, -960, 1800)
    cpd_bend = _make_cpd_scalar(mat, "FoldBend", 12, 0.0, -960, 1880)
    c_folds = make_custom_hlsl(
        mat, "ShirtFolds", folds_hlsl,
        [
            ("UV", uv0, ""),
            ("TexA", tex_objs[0], ""),
            ("TexB", tex_objs[1], ""),
            ("ArmL", cpd_arm_l, ""),
            ("ArmR", cpd_arm_r, ""),
            ("Bend", cpd_bend, ""),
            ("FoldAmount", make_scalar_param(mat, "FoldAmount", 0.85, -960, 1960), ""),
            ("SockFolds", make_scalar_param(mat, "SockFolds", 1.0, -960, 2300), ""),
            ("SockSeed", cpd_seed, ""),
            ("ShoulderCalm", make_scalar_param(mat, "ShoulderCalm", 1.0, -960, 2360), ""),
        ],
        unreal.CustomMaterialOutputType.CMOT_FLOAT3, -620, 1480,
    )
    # How much light reaches this point: measured per body in Blender (bake_kit_shade.py), 1 on bodies without it. A raised arm opens its armpit,
    # legs apart open the shorts.
    cpd_legs = _make_cpd_scalar(mat, "LegsApart", 16, 0.0, -960, 1880)
    c_shade = make_custom_hlsl(
        mat, "KitShade", """
float side = abs(UV.x - 0.5);
float shorts = step(0.162, side) * step(0.72, UV.y);
// The inside of shorts and sleeves, seen in M_KitCloth_Inside only. Near the hem of the shorts some creases face the leg
// with their outer side. So what counts there is where the visible side points on the body at rest, seen from the thigh bone.
float inner = Side < 0.0 ? 1.0 : 0.0;
float3 seen = cross(ddx(Rest), ddy(Rest));
float2 bone = float2((Rest.x > 0.0 ? 1.0 : -1.0) * lerp(9.97, 12.33, (93.5 - Rest.z) / 43.3), 2.57);
float facing = dot(seen.xy, Rest.xy - bone) / max(length(seen) * length(Rest.xy - bone), 1e-6);
float zone = (1.0 - smoothstep(75.0, 79.0, Rest.z)) * (1.0 - smoothstep(70.0, 72.0, Rest.z) * (1.0 - smoothstep(2.0, 4.0, abs(Rest.x))));      // without the creases at the crotch, those are seen from outside
inner = lerp(inner, 1.0 - smoothstep(-0.15, 0.15, facing), InsideDrawn * shorts * zone);
// A raised arm folds the tip of the armpit over, and its inner side came out as a dark ragged patch. There it is cloth like the rest, in a little shade.
float armUp = saturate(1.4 * (Rest.x > 0.0 ? ArmL : ArmR));
float pit = armUp * smoothstep(12.0, 14.5, abs(Rest.x)) * (1.0 - smoothstep(22.0, 25.0, abs(Rest.x))) * smoothstep(123.0, 126.0, Rest.z) * (1.0 - smoothstep(139.0, 143.0, Rest.z));
float turned = inner * pit * PitOut * (1.0 - shorts);
inner -= turned;
if (side > 0.262 && UV.y < 0.72) return 1.0;      // socks: the shade of their inside would be a dark ring at the top
float open = max((1.0 - shorts) * smoothstep(0.02, 0.10, side) * saturate(UV.x > 0.5 ? ArmL : ArmR) * 0.8, shorts * saturate(LegsApart) * 0.5);
float outer = lerp(1.0, lerp(pow(saturate(Reach), 1.6), 1.0, open), saturate(ShadeAmount) * 0.76) * lerp(1.0, 0.90, turned);
// x for the colour: white needs more shade than navy, lamps shine right into it. y for the light from all around, milder on the inside, or white goes black.
return float2(lerp(outer, InsideShade * lerp(1.0, 0.34, saturate(1.6 * dot(Col, float3(0.21, 0.72, 0.07)))), inner), lerp(outer, 0.6, inner));
""",
        [("Reach", mel.create_material_expression(mat, unreal.MaterialExpressionVertexColor, -620, 1700), "R"), ("UV", uv0, ""),
         ("ArmL", cpd_arm_l, ""), ("ArmR", cpd_arm_r, ""), ("LegsApart", cpd_legs, ""), ("ShadeAmount", make_scalar_param(mat, "ShadeAmount", 1.0, -620, 1800), ""),
         ("Side", mel.create_material_expression(mat, unreal.MaterialExpressionTwoSidedSign, -620, 1860), ""), ("InsideShade", make_scalar_param(mat, "InsideShade", 0.50, -620, 1920), ""),
         ("InsideDrawn", make_scalar_param(mat, "InsideDrawn", 0.0, -620, 1980), ""), ("PitOut", make_scalar_param(mat, "PitOut", 1.0, -620, 2040), ""), ("Rest", at_rest, ""), ("Col", print_col, "")],
        unreal.CustomMaterialOutputType.CMOT_FLOAT2, -420, 1660,
    )
    c_cavity = make_custom_hlsl(
        mat, "FoldCavity", """
float u = UV.x;
float v = 1.0 - UV.y;
float inTorsoU = saturate((u - 0.335) * 26.0) * saturate((0.665 - u) * 26.0);
float isFront = inTorsoU * saturate((v - 0.01) * 24.0) * saturate((0.38 - v) * 24.0);
float isBack  = inTorsoU * saturate((v - 0.46) * 24.0) * saturate((0.88 - v) * 24.0);
float isShort = saturate(saturate((0.338 - u) * 26.0) + saturate((u - 0.662) * 26.0)) * saturate((0.26 - v) * 24.0);
float isSock  = saturate(saturate((0.245 - u) * 30.0) + saturate((u - 0.755) * 30.0)) * saturate((v - 0.29) * 20.0) * saturate((0.61 - v) * 20.0);
float waistAO = isShort * smoothstep(0.14, 0.235, v) * 0.28;
float hemAO = (isFront * (1.0 - smoothstep(0.025, 0.075, v)) + isBack * smoothstep(0.815, 0.868, v)) * 0.16;
float shortHemAO = isShort * (1.0 - smoothstep(0.008, 0.048, v)) * 0.16;
float flankAO = (isFront + isBack) * smoothstep(0.115, 0.162, abs(u - 0.5)) * 0.16;
float sockAO = isSock * smoothstep(0.53, 0.58, v) * 0.16;
float garmentAO = 1.0 - saturate(waistAO + hemAO + shortHemAO + flankAO + sockAO);
return Col * (1.0 - 0.14 * Folds.z) * Sewn.b * garmentAO * Shade.x;
""",
        [("Col", print_col, ""), ("Folds", c_folds, ""), ("Sewn", c_sewn, ""), ("UV", uv0, ""), ("Shade", c_shade, "")],
        unreal.CustomMaterialOutputType.CMOT_FLOAT3, -260, -260,
    )
    around = mel.create_material_expression(mat, unreal.MaterialExpressionComponentMask, -200, 1660)
    for channel in "rgba":
        around.set_editor_property(channel, channel == "g")
    mel.connect_material_expressions(c_shade, "", around, "")
    mel.connect_material_property(around, "", unreal.MaterialProperty.MP_AMBIENT_OCCLUSION)
    c_soak = make_custom_hlsl(
        mat, "KitSoak", KIT_SOAK_HLSL,
        [("UV", uv0, ""), ("Soak", cpd_swt, ""), ("Seed", cpd_seed, "")],
        unreal.CustomMaterialOutputType.CMOT_FLOAT1, -620, 1240,
    )
    cpd_skin = [_make_cpd_scalar(mat, f"SkinTone{c}", 13 + i, 0.2, -960, 2040 + 80 * i) for i, c in enumerate("RGB")]
    c_fold_nrm = make_custom_hlsl(
        mat, "FoldNormal", "return normalize(float3(Sewn.xy * (1.0 - 0.6 * Soaked) + Folds.xy * (1.0 + 0.5 * Soaked), 1.0));",   # water fills the knit, creases stick
        [("Sewn", c_sewn, ""), ("Folds", c_folds, ""), ("Soaked", c_soak, "")],
        unreal.CustomMaterialOutputType.CMOT_FLOAT3, -360, 340,
    )
    c_stain = make_custom_hlsl(
        mat, "KitSurfaceStainSweat", stain_hlsl,
        [
            ("BaseCol", c_cavity, ""),
            ("BaseRgh", print_rgh, ""),
            ("UV", uv0, ""),
            ("LowerStain", cpd_low, ""),
            ("UpperStain", cpd_upp, ""),
            ("Soaked", c_soak, ""),
            ("Folds", c_folds, ""),
            ("SkinR", cpd_skin[0], ""),
            ("SkinG", cpd_skin[1], ""),
            ("SkinB", cpd_skin[2], ""),
            ("StainSeed", cpd_seed, ""),
            ("StainSide", cpd_side, ""),
            ("PitchSurfaceType", s_surf, ""),
            ("Wetness", s_wet, ""),
            ("MudOn", _make_cpd_scalar(mat, "MudOn", 22, 0.0, -960, 2380), ""),
        ],
        unreal.CustomMaterialOutputType.CMOT_FLOAT4, -180, -40,
    )
    mask_col = mel.create_material_expression(mat, unreal.MaterialExpressionComponentMask, 40, -140)
    mask_col.set_editor_property("r", True)
    mask_col.set_editor_property("g", True)
    mask_col.set_editor_property("b", True)
    mask_col.set_editor_property("a", False)
    mel.connect_material_expressions(c_stain, "", mask_col, "")

    mask_rgh = mel.create_material_expression(mat, unreal.MaterialExpressionComponentMask, 40, 80)
    mask_rgh.set_editor_property("r", False)
    mask_rgh.set_editor_property("g", False)
    mask_rgh.set_editor_property("b", False)
    mask_rgh.set_editor_property("a", True)
    mel.connect_material_expressions(c_stain, "", mask_rgh, "")
    # Sleeves by their place in the kit template, the long ones of goalkeepers by their distance from the body
    fold_hollow = make_custom_hlsl(mat, "FoldHollow", "return Folds.z;", [("Folds", c_folds, "")], unreal.CustomMaterialOutputType.CMOT_FLOAT1, 40, -300)
    mask_col, mask_rgh = add_ground_dirt(
        mat, tex["kit_dirt"], mask_col, mask_rgh,
        "max(step(0.155, abs(UV.x - 0.5)) * step(abs(UV.x - 0.5), 0.262) * step(0.38, UV.y) * step(UV.y, 0.72), step(31.0, abs(LPos.x)) * step(95.0, LPos.z))",
        fold_hollow, s_surf, s_wet, 1.0, 420, -900, uv0)

    # Phase 4B GPU Aerodynamic Kit Flutter WPO (strictly loose hems & sleeve cuffs, zero collar/waist/sock WPO)
    n_time = mel.create_material_expression(mat, unreal.MaterialExpressionTime, -580, 960)
    n_wpos = mel.create_material_expression(mat, unreal.MaterialExpressionWorldPosition, -580, 1040)
    n_vnrm = mel.create_material_expression(mat, unreal.MaterialExpressionVertexNormalWS, -580, 1120)

    flutter_wpo_hlsl = """
float amp = saturate(FlutterAmp);
if (amp < 0.005) {
    return float3(0.0, 0.0, 0.0);
}
float u = UV.x;
// Match UE5 FBX V-flip back to Sortitoutsi px_to_uv (front hem v~0.027, back hem v~0.863, shorts hem v~0.008)
float v = 1.0 - UV.y;
// Loose hem masks (zero on collar, tight waist, socks -> zero skin poke-through)
float inTorsoU = saturate((u - 0.345) * 30.0) * saturate((0.655 - u) * 30.0);
float frontHem = inTorsoU * saturate((v - 0.015) * 40.0) * saturate((0.155 - v) / 0.125);
float backHem = inTorsoU * saturate((0.875 - v) * 40.0) * saturate((v - 0.735) / 0.125);
float shortU = saturate((0.332 - u) * 30.0) + saturate((u - 0.668) * 30.0);
float shortHem = saturate(shortU) * saturate((v - 0.004) * 40.0) * saturate((0.095 - v) / 0.085);
// Sleeves map arm length along u (0.248 R cuff -> 0.35 shoulder; 0.752 L cuff -> 0.65 shoulder) and circumference along v (0.307..0.590)
float sleeveV = saturate((v - 0.295) * 28.0) * saturate((0.605 - v) * 28.0);
float rCuff = saturate((u - 0.225) * 35.0) * saturate((0.345 - u) / 0.095);
float lCuff = saturate((0.775 - u) * 35.0) * saturate((u - 0.655) / 0.095);
float sleeveCuff = sleeveV * saturate(rCuff + lCuff) * 0.55;

float mask = saturate(max(max(frontHem, backHem), max(shortHem, sleeveCuff)));
if (mask < 0.002) {
    return float3(0.0, 0.0, 0.0);
}

float2 air = float2(AirflowX, AirflowY);
float airLen = length(air);
float2 airDir = (airLen > 5.0) ? (air / airLen) : float2(0.0, 1.0);
float phase = Time * (8.5 + amp * 5.0) + dot(WPos.xy, airDir) * 0.085 + WPos.z * 0.06 + StainSeed * 3.1;
float wave = sin(phase) * 0.65 + sin(phase * 1.73 + u * 18.0) * 0.35;
// Aerodynamic trailing wind pull + slight outward hem billow (max ~1.6 cm on loose hems, zero on collar/waist)
float3 trail = float3(airDir.x, airDir.y, 0.10) * (0.55 + 0.45 * wave);
float3 billow = VNrm * (0.42 * wave + 0.30);
return (trail * 1.10 + billow * 0.65) * (amp * mask * 1.35);
"""
    c_flutter_wpo = make_custom_hlsl(
        mat, "KitFlutterWPO", flutter_wpo_hlsl,
        [
            ("UV", uv0, ""),
            ("Time", n_time, ""),
            ("WPos", n_wpos, ""),
            ("VNrm", n_vnrm, ""),
            ("AirflowX", cpd_ax, ""),
            ("AirflowY", cpd_ay, ""),
            ("StainSeed", cpd_seed, ""),
            ("FlutterAmp", cpd_flt, ""),
        ],
        unreal.CustomMaterialOutputType.CMOT_FLOAT3, -180, 960,
    )

    # The shirt mesh is draped for an upright player. Leaning forward, the front drops away from the stomach; a raised
    # arm pulls the hem up on its side. Centimetres, straight down or up, so both layers of the shirt move together.
    hang_hlsl = """
float2 px = UV * 1024.0;
float side = abs(UV.x - 0.5);
float torso = saturate((0.165 - side) * 40.0);
float front = torso * saturate((px.y - 730.0) / 250.0);
float back = torso * saturate((430.0 - px.y) / 280.0);
float drop = saturate(Bend) * front * front * lerp(1.0, 0.35, smoothstep(0.05, 0.13, side)) * FrontDrop;
float arm = (UV.x > 0.5) ? saturate(ArmL) : saturate(ArmR);
float lift = arm * max(front, back) * smoothstep(0.01, 0.12, side) * 3.0;
return float3(0.0, 0.0, lift - drop);
"""
    c_hang = make_custom_hlsl(
        mat, "ShirtHang", hang_hlsl,
        [("UV", uv0, ""), ("ArmL", cpd_arm_l, ""), ("ArmR", cpd_arm_r, ""), ("Bend", cpd_bend, ""),
         ("FrontDrop", make_scalar_param(mat, "FrontDrop", 5.5, -420, 1240), "")],      # cm, half of it for bodies whose shorts leave room under the shirt
        unreal.CustomMaterialOutputType.CMOT_FLOAT3, -180, 1160,
    )
    # The lower part swings with steps and turns (shirt_swing.py)
    swing_in = [("UV", uv0, ""), ("WPos", n_wpos, "")] + [(name, _make_cpd_scalar(mat, name, slot, 0.0, -960, 1200 + 70 * k), "") for k, (name, slot) in enumerate(shirt_swing.SLOTS.items())]
    c_swing = make_custom_hlsl(mat, "ShirtSwing", shirt_swing.MOVE_HLSL, swing_in, unreal.CustomMaterialOutputType.CMOT_FLOAT3, -180, 1320)
    c_hang_swing = mel.create_material_expression(mat, unreal.MaterialExpressionAdd, 0, 1160)
    mel.connect_material_expressions(c_hang, "", c_hang_swing, "A")
    mel.connect_material_expressions(c_swing, "", c_hang_swing, "B")
    c_move = mel.create_material_expression(mat, unreal.MaterialExpressionAdd, 40, 1000)
    mel.connect_material_expressions(c_flutter_wpo, "", c_move, "A")
    mel.connect_material_expressions(c_hang_swing, "", c_move, "B")

    # Matching subtle dynamic fabric wrinkle normal perturbation during wind/sprint
    flutter_nrm_hlsl = """
float amp = saturate(FlutterAmp);
if (amp < 0.03) {
    return BaseNrm;
}
float ph = Time * (8.0 + amp * 4.5) + UV.x * 46.0 + UV.y * 28.0 + StainSeed * 2.7;
float wx = cos(ph) * 0.075 * amp;
float wy = sin(ph * 1.37 + UV.x * 19.0) * 0.055 * amp;
return normalize(BaseNrm + float3(wx, wy, 0.0));
"""
    c_flutter_nrm = make_custom_hlsl(
        mat, "KitFlutterNrm", flutter_nrm_hlsl,
        [
            ("BaseNrm", c_fold_nrm, ""),
            ("UV", uv0, ""),
            ("Time", n_time, ""),
            ("StainSeed", cpd_seed, ""),
            ("FlutterAmp", cpd_flt, ""),
        ],
        unreal.CustomMaterialOutputType.CMOT_FLOAT3, -180, 340,
    )

    # Subtle cloth sheen/fuzz tinted by final stained/sweated jersey color
    mul_fuzz = mel.create_material_expression(mat, unreal.MaterialExpressionMultiply, 200, -40)
    c_fuzz_scale = make_custom_hlsl(mat, "FuzzScale", "return 0.65 * (1.0 - 0.8 * Soaked);", [("Soaked", c_soak, "")],
                                    unreal.CustomMaterialOutputType.CMOT_FLOAT1, 40, -20)
    mel.connect_material_expressions(mask_col, "", mul_fuzz, "A")
    mel.connect_material_expressions(c_fuzz_scale, "", mul_fuzz, "B")

    c_met = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, 40, 220)
    c_met.set_editor_property("r", 0.0)
    c_spec = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, 40, 300)
    c_spec.set_editor_property("r", 0.24)

    mel.connect_material_property(mask_col, "", unreal.MaterialProperty.MP_BASE_COLOR)
    mel.connect_material_property(mask_rgh, "", unreal.MaterialProperty.MP_ROUGHNESS)
    c_lean = make_custom_hlsl(mat, "ShirtLean", shirt_swing.LEAN_HLSL, swing_in + [("BaseNrm", c_flutter_nrm, ""), ("VNrm", n_vnrm, "")],
                              unreal.CustomMaterialOutputType.CMOT_FLOAT3, 40, 340)
    mel.connect_material_property(c_lean, "", unreal.MaterialProperty.MP_NORMAL)
    mel.connect_material_property(c_met, "", unreal.MaterialProperty.MP_METALLIC)
    mel.connect_material_property(c_spec, "", unreal.MaterialProperty.MP_SPECULAR)
    mel.connect_material_property(mul_fuzz, "", unreal.MaterialProperty.MP_SUBSURFACE_COLOR)
    c_whole = whole_elbow.add(mat, make_custom_hlsl, c_move, uv0, n_wpos, _make_cpd_scalar(mat, "NameSlot", 25, 0.0, -20, 1400),
                              unreal.load_asset(f"{TEX_PKG}/T_Turf_LiveWearDefault"))
    mel.connect_material_property(c_whole, "", unreal.MaterialProperty.MP_WORLD_POSITION_OFFSET)

    cloth_prop = getattr(unreal.MaterialProperty, "MP_CLOTH", None) or getattr(unreal.MaterialProperty, "MP_CUSTOM_DATA0", None)
    if cloth_prop is not None:
        s_cloth = mel.create_material_expression(mat, unreal.MaterialExpressionScalarParameter, 40, 400)
        s_cloth.set_editor_property("parameter_name", "ClothFuzz")
        s_cloth.set_editor_property("default_value", 0.08)
        mel.connect_material_property(s_cloth, "", cloth_prop)

    mat.set_editor_property("used_with_skeletal_mesh", True)
    mat.set_editor_property("used_with_static_lighting", True)
    mel.recompile_material(mat)
    unreal.EditorAssetLibrary.save_asset(path)
    return mat


SKIN_NOISE_HLSL = """
struct SwNoise {
    float h2(float2 p) {
        p = frac(p * float2(123.34, 456.21));
        p += dot(p, p + 45.32);
        return frac(p.x * p.y);
    }
    float vn(float2 p) {
        float2 i = floor(p);
        float2 f = frac(p);
        f = f * f * (3.0 - 2.0 * f);
        return lerp(lerp(h2(i), h2(i + float2(1.0, 0.0)), f.x), lerp(h2(i + float2(0.0, 1.0)), h2(i + float2(1.0, 1.0)), f.x), f.y);
    }
    float fbm(float2 p) {
        return vn(p) * 0.56 + vn(p * 2.13 + 11.7) * 0.30 + vn(p * 4.61 + 29.3) * 0.14;
    }
};
SwNoise sw;
"""

# Photographed skin is more saturated than our tones in the light parts and shifts less when it is already dark.
# Face, neck and limbs all go through this, so they keep matching.
SKIN_TONE_HLSL = """
struct SkinTone {
    float3 rich(float3 c) {
        float l = max(dot(c, float3(0.2126, 0.7152, 0.0722)), 0.002);
        return l * pow(max(c / l, 0.02), lerp(1.06, 1.30, smoothstep(0.06, 0.40, l)));
    }
};
SkinTone tone;
"""


def ensure_skin_profile() -> unreal.SubsurfaceProfile:
    """The light bleed and the two highlights of Epic's MetaHuman skin (SSP_skin_unified), as our own asset."""
    path = f"{MAT_PKG}/SSP_FM27Skin"
    profile = ensure_clean_asset(path, unreal.SubsurfaceProfile, unreal.SubsurfaceProfileFactory())
    s = profile.get_editor_property("settings")
    for key, value in (
        ("surface_albedo", unreal.LinearColor(1.0, 1.0, 1.0, 1.0)),
        ("mean_free_path_color", unreal.LinearColor(0.35, 0.135624, 0.0875, 1.0)),
        ("mean_free_path_distance", 0.30),
        ("world_unit_scale", 0.1),
        ("tint", unreal.LinearColor(1.0, 1.0, 1.0, 1.0)),
        ("extinction_scale", 18.6),
        ("normal_scale", 0.30),
        ("distance_scale", 10.0),
        ("scattering_distribution", 0.5),
        ("ior", 1.55),
        ("roughness0", 0.80),
        ("roughness1", 1.10),
        ("lobe_mix", 0.50),
        ("transmission_tint_color", unreal.LinearColor(0.10, 0.033, 0.0, 1.0)),
    ):
        s.set_editor_property(key, value)
    profile.set_editor_property("settings", s)
    unreal.EditorAssetLibrary.save_asset(path)
    return profile


def _split_channels(mat, node, x: int, y: int) -> list:
    mel = unreal.MaterialEditingLibrary
    outs = []
    for i, ch in enumerate("rgba"):
        m_ = mel.create_material_expression(mat, unreal.MaterialExpressionComponentMask, x, y + i * 80)
        for c in "rgba":
            m_.set_editor_property(c, c == ch)
        mel.connect_material_expressions(node, "", m_, "")
        outs.append(m_)
    return outs


# Sweat on skin, the same for faces, necks and limbs (wiki/fm-look-diagnosis.md, "Sweat references"). Zones: r oily, g where
# sweat gathers, b flushed. Calm is 1 on the neck. Returns slopes (rg), roughness and specular; 0 = untouched skin.
SKIN_SWEAT_HLSL = SKIN_NOISE_HLSL + """
float s = saturate(Sweat) * (1.0 - 0.9 * Dry);
float2 cm = UV * CmPerUV;
float px = max(length(fwidth(cm)), 1e-4);          // cm on the body per pixel
if (s < 0.01) {
    return float4(0.0, 0.0, BaseRgh, BaseSpec);
}
float oil = Zones.r, wet = Zones.g, cav = saturate(Cavity);
float near = 1.0 - smoothstep(0.02, 0.09, px);     // bumps, replays and close-ups only
float mid = 1.0 - smoothstep(0.35, 1.20, px);      // patches; smaller than a pixel they become their average
float amount = s * lerp(0.12, 1.0, wet) * (1.0 - 0.45 * Calm);
float2 slope = 0.0;
float rgh = BaseRgh, spec = BaseSpec, drop = 0.0;
// Damp skin: a soft, uneven sheen under the glints.
float damp = saturate(s * smoothstep(0.10, 0.75, max(oil, wet)) * lerp(0.55, 1.0, lerp(0.5, sw.fbm(cm * 0.7 + 3.7), mid)) * (1.0 - 0.5 * Calm));
rgh = lerp(rgh, 0.37 + 0.16 * (1.0 - cav), damp);
spec = lerp(spec, 0.46, damp * cav);
// Wet patches of 1 to 2 cm with soft, ragged edges, and on faces narrow tracks that run down.
float thr = lerp(0.86, 0.24 - 0.16 * (Gain - 1.0), amount);
float film = smoothstep(thr, thr + 0.30, sw.fbm(cm * 0.9) + 0.16 * (sw.vn(cm * 6.0) - 0.5));
film = max(film, Runs * 0.75 * smoothstep(0.60, 0.70, sw.fbm(cm * float2(2.4, 0.28) + 11.0)) * smoothstep(0.35, 0.80, amount));
film = lerp(smoothstep(thr - 0.15, thr + 0.45, 0.5), film, mid);
[branch] if (near > 0.0) {
    // The film is bumpy, about 1 mm: one broad highlight breaks into many glints.
    float e = 0.012, f1 = 7.0, f2 = 15.0;
    float h0 = sw.vn(cm * f1) + 0.45 * sw.vn(cm * f2 + 5.3);
    float hx = sw.vn((cm + float2(e, 0.0)) * f1) + 0.45 * sw.vn((cm + float2(e, 0.0)) * f2 + 5.3);
    float hy = sw.vn((cm + float2(0.0, e)) * f1) + 0.45 * sw.vn((cm + float2(0.0, e)) * f2 + 5.3);
    slope -= float2(hx - h0, hy - h0) / e * GlintBump * film * near;
    // Small drops, only where the skin is really wet.
    float drops = 0.45 * smoothstep(0.45, 1.0, amount) * film;
    if (drops > 0.0) {
        float2 p = cm / 0.24, ip = floor(p);
        for (int y = -1; y <= 1; y++) {
            for (int x = -1; x <= 1; x++) {
                float2 c = ip + float2(x, y);
                float r1 = sw.h2(c + 3.1), r2 = sw.h2(c * 1.7 + 17.3), r3 = sw.h2(c * 2.3 + 41.9);
                if (r3 > drops) {
                    continue;
                }
                float2 d = p - (c + 0.3 + 0.4 * float2(r1, r2));
                float q = length(d) / lerp(0.10, 0.26, frac(r3 * 37.7 + r1));
                float edge = smoothstep(1.0, 0.6, q) * near;
                slope += d / max(length(d), 1e-3) * q * 0.45 * edge;
                drop = max(drop, edge);
            }
        }
    }
}
// Without its bumps the film is an even mirror, so it gets rougher with distance.
rgh = lerp(rgh, lerp(FilmRough + 0.17, FilmRough, near) + 0.12 * (1.0 - cav), film * 0.85);
rgh = lerp(rgh, 0.16, drop * 0.8);
spec = lerp(spec, 0.40 + 0.12 * (Gain - 1.0), max(film * 0.85, drop));
return float4(slope, clamp(rgh, 0.14, 0.95), spec);
"""


def _add_skin_sweat(mat, colour, roughness, specular, normal, zones, cavity, cm_per_uv: float, x: int, y: int,
                    dry=None, calm=None, runs: float = 0.0):
    """Sweat for the three skin materials: the look the owner chose as "soft sheen" on 20 Dec 2026.

    SweatLevel (0..1) is set per player by the bridge. cm_per_uv is the size of the whole UV layout on the body, so drops
    and patches have the same size on faces and limbs. dry (0..1) keeps painted hair dry. Wires every output of the
    material except metallic and opacity."""
    mel = unreal.MaterialEditingLibrary
    out = unreal.CustomMaterialOutputType

    def constant(value: float, offset: int):
        node = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, x - 260, y + offset)
        node.set_editor_property("r", value)
        return node

    level = make_scalar_param(mat, "SweatLevel", 0.0, x - 260, y + 160)
    uv = mel.create_material_expression(mat, unreal.MaterialExpressionTextureCoordinate, x - 260, y + 240)
    sweat = make_custom_hlsl(
        mat, "SkinSweat", SKIN_SWEAT_HLSL,
        [("UV", uv, ""), ("CmPerUV", constant(cm_per_uv, 320), ""), ("Sweat", level, ""), ("Dry", dry or constant(0.0, 400), ""),
         ("Calm", calm or constant(0.0, 480), ""), ("Runs", constant(runs, 560), ""), ("Zones", zones, ""), ("Cavity", cavity, ""),
         ("BaseRgh", roughness, ""), ("BaseSpec", specular, ""),
         ("Gain", make_scalar_param(mat, "SweatGain", 1.5, x - 260, y + 640), ""),
         ("GlintBump", make_scalar_param(mat, "GlintBump", 0.065, x - 260, y + 720), ""),
         ("FilmRough", make_scalar_param(mat, "FilmRough", 0.22, x - 260, y + 800), "")],
        out.CMOT_FLOAT4, x, y)
    parts = _split_channels(mat, sweat, x + 220, y)
    flushed = make_custom_hlsl(
        mat, "SweatFlush", """
float light = saturate(dot(Col, float3(0.2126, 0.7152, 0.0722)) * 2.6);   // blood shows through fair skin
return Col * lerp(float3(1.0, 1.0, 1.0), float3(1.08, 0.88, 0.86), Zones.b * saturate(Sweat) * light);
""", [("Col", colour, ""), ("Zones", zones, ""), ("Sweat", level, "")], out.CMOT_FLOAT3, x + 440, y - 120)
    bumped = make_custom_hlsl(mat, "SweatNormal", "return normalize(float3(N.xy / max(N.z, 0.1) + float2(SlopeU, SlopeV), 1.0));",
                              [("N", normal, ""), ("SlopeU", parts[0], ""), ("SlopeV", parts[1], "")], out.CMOT_FLOAT3, x + 440, y + 120)
    for node, prop in ((flushed, unreal.MaterialProperty.MP_BASE_COLOR), (parts[2], unreal.MaterialProperty.MP_ROUGHNESS),
                       (parts[3], unreal.MaterialProperty.MP_SPECULAR), (bumped, unreal.MaterialProperty.MP_NORMAL)):
        mel.connect_material_property(node, "", prop)


def ensure_no_paint_texture() -> unreal.Texture2D:
    """Black picture for heads without painted hair: the default of the three paint slots of M_Gate3_Skin."""
    path = "/Game/Gate3/Hair/T_Paint_None"
    tex = unreal.EditorAssetLibrary.load_asset(path) if unreal.EditorAssetLibrary.does_asset_exist(path) else None
    if tex is None:
        tex = unreal.EditorAssetLibrary.duplicate_asset("/Engine/EngineResources/Black", path)
        tex.set_editor_property("srgb", False)
        tex.set_editor_property("compression_settings", unreal.TextureCompressionSettings.TC_ALPHA)
        unreal.EditorAssetLibrary.save_asset(path, only_if_is_dirty=False)
    return tex


# Hair seen on the skin of a head without a face pack: shaved or parted scalp, stubble and eyebrows (T_Paint_*, head UVs).
# From far away the small copies of these pictures average thin hairs with bare skin, and brows, stubble and partings faded to
# skin. "far" (0 in a close-up, 1 on the match camera) paints them fuller there.
HEAD_FAR_HLSL = "float far = saturate((log2(max(max(fwidth(UV.x), fwidth(UV.y)) * 1024.0, 1.0)) - 2.0) / 2.5);\n"
HEAD_PAINT_HLSL = HEAD_FAR_HLSL + """
float3 amount = (1.0 - exp(-lerp(float3(3.0, 2.2, 3.0), float3(16.0, 4.0, 8.0), far) * float3(HairP, FacialP, BrowP))) * step(140.0, LPos.z);
amount *= float3(0.92, 0.85, 0.95);
float3 col = lerp(SkinRgb, HairCol * 0.9, amount.x);
// Stubble is cut hair half inside the skin, so the skin tints it.
col = lerp(col, lerp(HairCol, col * 0.45, 0.35), amount.y);
// Fair people's eyebrows are darker than their hair.
col = lerp(col, HairCol * lerp(0.95, 0.5, saturate(dot(HairCol, float3(0.2126, 0.7152, 0.0722)) * 4.0)), amount.z);
return float4(col, 1.0 - (1.0 - amount.x) * (1.0 - amount.y) * (1.0 - amount.z));
"""


def build_skin_material(tex: dict[str, unreal.Texture2D], path: str = f"{MAT_PKG}/M_Gate3_Skin") -> unreal.Material:
    """Human skin for arms, legs and fallback heads, lit with MetaHuman's light bleed (SSP_FM27Skin).

    The player's tone with the colour differences, creases and relief of Epic's scanned body skin (prepare_body_skin.py);
    muscles, kneecaps and nails (T_LimbShape_*, FemaleShape picks the body); pores and sweat; dirt of the ground on arms and legs.
    Matches use the plugin's own copy, M_PlayerSkin: run build_kit_cloth.py as well after a change here."""
    mel = unreal.MaterialEditingLibrary
    own = path != f"{MAT_PKG}/M_Gate3_Skin"
    mat = (unreal.load_asset(path) if own else None) or ensure_clean_asset(path, unreal.Material, unreal.MaterialFactoryNew())
    reset_material_graph(mat)
    mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_SUBSURFACE_PROFILE)
    mat.set_editor_property("subsurface_profile", (unreal.load_asset(f"{MAT_PKG}/SSP_FM27Skin") if own else None) or ensure_skin_profile())

    v_skin = mel.create_material_expression(mat, unreal.MaterialExpressionVectorParameter, -360, -140)
    v_skin.set_editor_property("parameter_name", "SkinColor")
    v_skin.set_editor_property("default_value", unreal.LinearColor(0.46, 0.28, 0.20, 1.0))

    s_rgh = mel.create_material_expression(mat, unreal.MaterialExpressionScalarParameter, -360, 20)
    s_rgh.set_editor_property("parameter_name", "Roughness")
    s_rgh.set_editor_property("default_value", 0.62)

    c_met = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -360, 140)
    c_met.set_editor_property("r", 0.0)
    s_spec = mel.create_material_expression(mat, unreal.MaterialExpressionScalarParameter, -360, 220)
    s_spec.set_editor_property("parameter_name", "Specular")
    s_spec.set_editor_property("default_value", 0.36)

    n_lpos_vs = mel.create_material_expression(mat, unreal.MaterialExpressionPreSkinnedPosition, -1000, 60)
    n_lpos = mel.create_material_expression(mat, unreal.MaterialExpressionVertexInterpolator, -820, 60)
    mel.connect_material_expressions(n_lpos_vs, "", n_lpos, "")
    t_light = make_tex_sample(mat, tex["skin_light"], -820, -520, unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR)
    t_dark = make_tex_sample(mat, tex["skin_dark"], -820, -300, unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR)
    t_relief = make_tex_sample(mat, tex["skin_relief"], -640, 620, unreal.MaterialSamplerType.SAMPLERTYPE_NORMAL)
    t_limb_s = make_tex_sample(mat, tex["limb_slopes"], -820, 760, unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR)
    t_limb_m = make_tex_sample(mat, tex["limb_masks"], -820, 1000, unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR)
    s_fem = make_scalar_param(mat, "FemaleShape", 0.0, -820, 1240)
    # One picture for light and one for dark skin (pale palms), mixed for the tones in between. A = 1 on plain skin.
    c_skin = make_custom_hlsl(
        mat, "BodySkinPicture", """
float light = smoothstep(0.10, 0.30, dot(SkinCol, float3(0.2126, 0.7152, 0.0722)));
float body = step(LPos.z, 140.0);   // the head shares this material but not the body's UV layout
float4 skin = lerp(float4(Dark, DarkA), float4(Light, LightA), light);
return lerp(float4(1.0, 1.0, 1.0, 1.0), float4(skin.rgb * skin.rgb * 2.5, skin.a), body);   // TONE_MAX
""",
        [("SkinCol", v_skin, ""), ("LPos", n_lpos, ""), ("Light", t_light, "RGB"), ("LightA", t_light, "A"),
         ("Dark", t_dark, "RGB"), ("DarkA", t_dark, "A")],
        unreal.CustomMaterialOutputType.CMOT_FLOAT4, -700, -420)
    s_hidden = make_scalar_param(mat, "HiddenSkin", 0.0, -820, 1560)
    tone_hlsl = SKIN_TONE_HLSL + skin_under_kit.HLSL + """
float body = step(LPos.z, 140.0);
float3 col = tone.rich(SkinCol) * Skin.rgb;
float hollow = lerp(Limb.r, Limb.g, Fem) * body;   // blood shows in the hollows between muscles
col *= lerp(float3(1.0, 1.0, 1.0), float3(0.93, 0.86, 0.84), hollow * 0.75);
float nail = smoothstep(0.35, 0.75, Limb.b) * body;
col = lerp(col, lerp(col, float3(0.62, 0.40, 0.34), 0.10) * 1.08, nail);
float shortsShadow = smoothstep(53.0, 62.5, LPos.z) * (1.0 - smoothstep(66.0, 74.0, LPos.z)) * body;
float sleeveShadow = smoothstep(113.0, 123.0, LPos.z) * (1.0 - smoothstep(127.0, 136.0, LPos.z)) * body;
col *= (1.0 - 0.26 * shortsShadow - 0.18 * sleeveShadow);
// The thigh goes into the dark of the shorts (hem at 62 cm). The skin ends 3 to 7 cm above it, the edge must not show.
col *= 1.0 - 0.85 * InsideShorts * smoothstep(61.5, 64.5, LPos.z) * (1.0 - smoothstep(70.0, 74.0, LPos.z)) * body;
col *= lerp(float3(1.0, 1.0, 1.0), float3(0.24, 0.15, 0.12), saturate(HiddenSkin) * inSleeve * (1.0 - smoothstep(12.0, 17.0, along)));   // deep shade, hides the edges of lamp shadows in there
return float4(max(col, 0.0), lerp(BaseRgh + 0.20 * (1.0 - Skin.a), 0.36, nail));
"""
    c_tone = make_custom_hlsl(
        mat, "BodySkinTone", tone_hlsl,
        [("SkinCol", v_skin, ""), ("BaseRgh", s_rgh, ""), ("Skin", c_skin, ""), ("LPos", n_lpos, ""),
         ("Limb", t_limb_m, "RGB"), ("Fem", s_fem, ""), ("InsideShorts", make_scalar_param(mat, "InsideShorts", 0.0, -820, 1400), ""), ("HiddenSkin", s_hidden, "")],
        unreal.CustomMaterialOutputType.CMOT_FLOAT4, -560, -140,
    )
    skin_under_kit.push_away(mat, make_custom_hlsl, n_lpos_vs, s_hidden)
    c_spec = make_custom_hlsl(mat, "CreaseSpecular", "return Spec * lerp(0.6, 1.0, Skin.a);",
                              [("Spec", s_spec, ""), ("Skin", c_skin, "")], unreal.CustomMaterialOutputType.CMOT_FLOAT1, -200, 220)
    tone_col = mel.create_material_expression(mat, unreal.MaterialExpressionComponentMask, -300, -220)
    tone_rgh = mel.create_material_expression(mat, unreal.MaterialExpressionComponentMask, -300, -100)
    for node, channels in ((tone_col, "rgb"), (tone_rgh, "a")):
        for channel in "rgba":
            node.set_editor_property(channel, channel in channels)
        mel.connect_material_expressions(c_tone, "", node, "")

    # Pores about 1 mm and the scanned relief fade out through the mipmaps on the TV camera, where the limb shape
    # carries the shading.
    uv_micro = mel.create_material_expression(mat, unreal.MaterialExpressionTextureCoordinate, -820, 420)
    uv_micro.set_editor_property("u_tiling", 24.0)
    uv_micro.set_editor_property("v_tiling", 24.0)
    t_micro = make_tex_sample(mat, tex["skin_micro"], -640, 420, unreal.MaterialSamplerType.SAMPLERTYPE_NORMAL, uv_micro)
    n_all = make_custom_hlsl(
        mat, "SkinNormal", """
float body = step(LPos.z, 140.0);
float2 shape = (lerp(LimbS.rg, float2(LimbS.b, LimbSA), Fem) - 0.5) * lerp(2.3, 1.7, Fem);
shape /= 1.0 + 1.5 * length(shape);   // deep hollows beside the kneecap would read as bruises
float2 relief = Relief.xy / max(Relief.z, 0.3) * lerp(1.0, 0.65, Fem);
float2 pores = Micro.xy / max(Micro.z, 0.3) * lerp(0.70, 0.45, body);
return normalize(float3((shape + relief) * body + pores, 1.0));
""",
        [("LPos", n_lpos, ""), ("LimbS", t_limb_s, "RGB"), ("LimbSA", t_limb_s, "A"), ("Fem", s_fem, ""),
         ("Micro", t_micro, "RGB"), ("Relief", t_relief, "RGB")],
        unreal.CustomMaterialOutputType.CMOT_FLOAT3, -360, 460,
    )

    paint = {}
    for i, name in enumerate(("HairPaint", "FacialPaint", "BrowPaint")):
        p_tex = mel.create_material_expression(mat, unreal.MaterialExpressionTextureSampleParameter2D, -820, -1000 + 220 * i)
        p_tex.set_editor_property("parameter_name", name)
        p_tex.set_editor_property("texture", ensure_no_paint_texture())
        p_tex.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_ALPHA)
        p_tex.set_editor_property("sampler_source", unreal.SamplerSourceMode.SSM_CLAMP_WORLD_GROUP_SETTINGS)
        paint[name] = p_tex
    p_hair = mel.create_material_expression(mat, unreal.MaterialExpressionVectorParameter, -820, -520)
    p_hair.set_editor_property("parameter_name", "HairPaintColor")
    p_hair.set_editor_property("default_value", unreal.LinearColor(0.03, 0.02, 0.015, 1.0))
    uv_head = mel.create_material_expression(mat, unreal.MaterialExpressionTextureCoordinate, -820, -420)
    c_paint = make_custom_hlsl(
        mat, "HeadPaint", HEAD_PAINT_HLSL,
        [("SkinRgb", tone_col, ""), ("HairCol", p_hair, "RGB"), ("HairP", paint["HairPaint"], "A"),
         ("FacialP", paint["FacialPaint"], "A"), ("BrowP", paint["BrowPaint"], "A"), ("LPos", n_lpos, ""),
         ("UV", uv_head, "")],
        unreal.CustomMaterialOutputType.CMOT_FLOAT4, -200, -420)
    painted_col = mel.create_material_expression(mat, unreal.MaterialExpressionComponentMask, -60, -460)
    cover = mel.create_material_expression(mat, unreal.MaterialExpressionComponentMask, -60, -380)
    for node, channels in ((painted_col, "rgb"), (cover, "a")):
        for channel in "rgba":
            node.set_editor_property(channel, channel in channels)
        mel.connect_material_expressions(c_paint, "", node, "")
    painted_rgh = make_custom_hlsl(mat, "HeadPaintRough", "return lerp(Rgh, 0.72, Cover);",
                                   [("Rgh", tone_rgh, ""), ("Cover", cover, "")],
                                   unreal.CustomMaterialOutputType.CMOT_FLOAT1, -60, -300)
    # No light bleed through hair: at full strength the scalp glows like skin.
    c_scatter = make_custom_hlsl(mat, "ScatterOffHair", "return 1.0 - 0.9 * Cover;", [("Cover", cover, "")],
                                 unreal.CustomMaterialOutputType.CMOT_FLOAT1, -360, 320)
    mel.connect_material_property(c_scatter, "", unreal.MaterialProperty.MP_OPACITY)

    # Arms sweat more than legs, hands least. Heights of the body at rest: legs below 80 cm, hands 88 to 105 cm.
    c_zones = make_custom_hlsl(
        mat, "LimbSweatZones", """
float arm = smoothstep(75.0, 85.0, LPos.z);
float hand = arm * (1.0 - smoothstep(99.0, 107.0, LPos.z));
return float3(lerp(lerp(0.35, 0.55, arm), 0.20, hand), lerp(lerp(0.50, 0.75, arm), 0.25, hand), 0.0);
""", [("LPos", n_lpos, "")], unreal.CustomMaterialOutputType.CMOT_FLOAT3, -360, 720)
    c_crease = make_custom_hlsl(mat, "SkinCavity", "return Skin.a;", [("Skin", c_skin, "")],
                                unreal.CustomMaterialOutputType.CMOT_FLOAT1, -360, 820)
    painted_col, painted_rgh = add_ground_dirt(
        mat, tex["kit_dirt"], painted_col, painted_rgh, "step(80.0, LPos.z)", None,
        _make_cpd_scalar(mat, "GroundType", 23, 1.0, -820, 1320), _make_cpd_scalar(mat, "GroundWet", 24, 0.0, -820, 1400), 0.45, 60, -1300)
    _add_skin_sweat(mat, painted_col, painted_rgh, c_spec, n_all, c_zones, c_crease, 154.0, 60, -140, dry=cover)
    mel.connect_material_property(c_met, "", unreal.MaterialProperty.MP_METALLIC)

    mat.set_editor_property("used_with_skeletal_mesh", True)
    mat.set_editor_property("used_with_static_lighting", True)
    mel.recompile_material(mat)
    unreal.EditorAssetLibrary.save_asset(path)
    return mat


# The face picture of a generated head, tinted to the player. It only gives differences from its own average colour, so
# the player keeps the tone FM27 sends; the neck has its own average, so it meets the body without an edge.
# Shade of the eye sockets, nose, mouth and chin, (u, v, half widths, strength): real light gives it, but a head 22 pixels tall
# loses it and the face goes blank. Strongest on the match camera, a hint in a close-up, where the real shade shows.
HEAD_SHADE = ((0.375, 0.360, 0.0500, 0.0212, 0.46), (0.4275, 0.3625, 0.0150, 0.0200, 0.22), (0.440, 0.440, 0.0112, 0.0475, 0.30),
              (0.500, 0.5175, 0.0475, 0.0112, 0.45), (0.500, 0.5838, 0.0650, 0.0056, 0.55), (0.500, 0.6388, 0.0450, 0.0112, 0.32),
              (0.2775, 0.5375, 0.0375, 0.0775, 0.20), (0.2188, 0.3750, 0.0375, 0.0875, 0.15), (0.500, 0.7900, 0.3000, 0.0350, 0.34))
HEAD_FACE_HLSL = SKIN_TONE_HLSL + HEAD_FAR_HLSL + "float shade = 1.0, shadeK = FaceShade * lerp(0.2, 1.0, far);\nfloat2 sq, su = float2(0.5 - abs(UV.x - 0.5), UV.y);\n" + "".join(
    f"sq = (su - float2({u}, {v})) / float2({a}, {b}); shade *= 1.0 - min({k} * shadeK * exp(-0.5 * dot(sq, sq)), 0.9);\n" for u, v, a, b, k in HEAD_SHADE) + """
float neck = smoothstep(0.66, 0.82, UV.y);
float3 ratio = clamp(Face / max(lerp(FaceMean, NeckMean, neck), 0.01), 0.0, 2.5);
// The generator's lips are bluer than its skin, which looks like lipstick on our tones.
ratio.b = lerp(ratio.b, min(ratio.b, ratio.g), 0.75 * saturate((ratio.r / max(ratio.g, 0.05) - 1.12) * 4.0));
float grey = dot(ratio, float3(0.2126, 0.7152, 0.0722));
ratio = lerp(float3(grey, grey, grey), ratio, 0.62);   // full detail in brightness, calmer differences in colour
return tone.rich(SkinCol) * lerp(float3(1.0, 1.0, 1.0), ratio, lerp(1.0, 0.6, neck)) * shade * pow(float3(1.0, 0.97, 0.95), 2.0 * (1.0 - shade));
"""

# Dry skin: the forehead, nose and cheekbones are oilier than the cheeks and jaw, and pores and creases are rough.
HEAD_SHINE_HLSL = """
float cav = saturate(Cavity);
return float2(clamp(BaseRgh + 0.04 - 0.12 * Oily + 0.30 * (1.0 - cav), 0.14, 0.95), BaseSpec * lerp(0.55, 1.0, cav));
"""


def build_head_skin_material() -> unreal.Material:
    """M_Gate3_HeadSkin: head and neck of players without a face pack head, with a generated face (own_faces.py).

    Colour, normal and cavity come from the face's material instance (import_own_faces.py); the tone, hair paint, wetness
    and sweat come from the bridge under the same parameter names as M_Gate3_Skin."""
    mel = unreal.MaterialEditingLibrary
    sampler = unreal.MaterialSamplerType
    zones = unreal.EditorAssetLibrary.load_asset("/Game/Gate3/Faces/T_Face_Zones")
    if zones is None:
        raise RuntimeError("T_Face_Zones is missing: run run_look.py --faces")
    mat = ensure_clean_asset(f"{MAT_PKG}/M_Gate3_HeadSkin", unreal.Material, unreal.MaterialFactoryNew())
    reset_material_graph(mat)
    mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_SUBSURFACE_PROFILE)
    mat.set_editor_property("subsurface_profile", ensure_skin_profile())

    def param(name, texture, kind, y):
        node = mel.create_material_expression(mat, unreal.MaterialExpressionTextureSampleParameter2D, -1000, y)
        node.set_editor_property("parameter_name", name)
        node.set_editor_property("texture", texture)
        node.set_editor_property("sampler_type", kind)
        return node

    def mask(source, channels, x, y):
        node = mel.create_material_expression(mat, unreal.MaterialExpressionComponentMask, x, y)
        for channel in "rgba":
            node.set_editor_property(channel, channel in channels)
        mel.connect_material_expressions(source, "", node, "")
        return node

    def texture(name):
        return unreal.EditorAssetLibrary.load_asset(f"{TEX_PKG}/{name}")

    skin = make_vector_param(mat, "SkinColor", (0.46, 0.28, 0.20, 1.0), -1300, -300)
    face_mean = make_vector_param(mat, "FaceMean", (1.0, 1.0, 1.0, 1.0), -1300, -160)
    neck_mean = make_vector_param(mat, "NeckMean", (1.0, 1.0, 1.0, 1.0), -1300, -20)
    roughness = make_scalar_param(mat, "Roughness", 0.56, -1300, 120)
    specular = make_scalar_param(mat, "Specular", 0.36, -1300, 200)
    uv = mel.create_material_expression(mat, unreal.MaterialExpressionTextureCoordinate, -1300, 280)
    face = param("FaceColor", texture("T_DefaultWhiteCol_4x4"), sampler.SAMPLERTYPE_COLOR, -300)
    face_normal = param("FaceNormal", texture("T_DefaultFlatNormal_4x4"), sampler.SAMPLERTYPE_NORMAL, 500)
    t_zones = make_tex_sample(mat, zones, -1000, 200, sampler.SAMPLERTYPE_MASKS)
    uv_micro = mel.create_material_expression(mat, unreal.MaterialExpressionTextureCoordinate, -1300, 760)
    uv_micro.set_editor_property("u_tiling", 24.0)
    uv_micro.set_editor_property("v_tiling", 24.0)
    micro = make_tex_sample(mat, texture("T_SkinMicro_Normal"), -1000, 760, sampler.SAMPLERTYPE_NORMAL, uv_micro)

    f1, f2, f3, f4 = (getattr(unreal.CustomMaterialOutputType, f"CMOT_FLOAT{i}") for i in (1, 2, 3, 4))
    colour = make_custom_hlsl(mat, "HeadFace", HEAD_FACE_HLSL,
                              [("SkinCol", skin, ""), ("Face", face, "RGB"), ("FaceMean", face_mean, ""), ("NeckMean", neck_mean, ""),
                               ("UV", uv, ""), ("FaceShade", make_scalar_param(mat, "FaceShade", 1.0, -1300, 400), "")], f3, -700, -300)
    lpos_vs = mel.create_material_expression(mat, unreal.MaterialExpressionPreSkinnedPosition, -1300, -900)
    lpos = mel.create_material_expression(mat, unreal.MaterialExpressionVertexInterpolator, -1000, -900)
    mel.connect_material_expressions(lpos_vs, "", lpos, "")
    paint = {}
    for i, name in enumerate(("HairPaint", "FacialPaint", "BrowPaint")):
        paint[name] = param(name, ensure_no_paint_texture(), sampler.SAMPLERTYPE_ALPHA, -1700 + 240 * i)
        paint[name].set_editor_property("sampler_source", unreal.SamplerSourceMode.SSM_CLAMP_WORLD_GROUP_SETTINGS)
    hair = make_vector_param(mat, "HairPaintColor", (0.03, 0.02, 0.015, 1.0), -1300, -1100)
    painted = make_custom_hlsl(mat, "HeadPaint", HEAD_PAINT_HLSL,
                               [("SkinRgb", colour, ""), ("HairCol", hair, "RGB"), ("HairP", paint["HairPaint"], "A"),
                                ("FacialP", paint["FacialPaint"], "A"), ("BrowP", paint["BrowPaint"], "A"), ("LPos", lpos, ""),
                                ("UV", uv, "")],
                               f4, -450, -500)
    painted_rgb, cover = mask(painted, "rgb", -250, -500), mask(painted, "a", -250, -400)
    shine = make_custom_hlsl(mat, "HeadShine", HEAD_SHINE_HLSL,
                             [("BaseRgh", roughness, ""), ("BaseSpec", specular, ""), ("Oily", t_zones, "R"), ("Cavity", face, "A")],
                             f2, -700, 120)
    painted_rgh = make_custom_hlsl(mat, "HeadPaintRough", "return lerp(Rgh, 0.72, Cover);",
                                   [("Rgh", mask(shine, "r", -500, 120), ""), ("Cover", cover, "")], f1, -250, 100)
    scatter = make_custom_hlsl(mat, "ScatterOffHair", "return 1.0 - 0.9 * Cover;", [("Cover", cover, "")], f1, -250, 320)
    normal = make_custom_hlsl(mat, "HeadNormal",
                              "return normalize(float3(Face.xy / max(Face.z, 0.3) + Micro.xy / max(Micro.z, 0.3) * 0.45, 1.0));",
                              [("Face", face_normal, "RGB"), ("Micro", micro, "RGB")], f3, -450, 560)
    metallic = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -250, 220)
    metallic.set_editor_property("r", 0.0)
    neck = make_custom_hlsl(mat, "NeckPart", "return smoothstep(0.66, 0.82, UV.y);", [("UV", uv, "")], f1, -250, 420)
    cavity = make_custom_hlsl(mat, "HeadCavity", "return Cavity;", [("Cavity", face, "A")], f1, -700, -120)
    _add_skin_sweat(mat, painted_rgb, painted_rgh, mask(shine, "g", -500, 220), normal, mask(t_zones, "rgb", -700, 260),
                    cavity, 46.0, 60, -140, dry=cover, calm=neck, runs=1.0)
    for node, prop in ((metallic, unreal.MaterialProperty.MP_METALLIC), (scatter, unreal.MaterialProperty.MP_OPACITY)):
        mel.connect_material_property(node, "", prop)
    mat.set_editor_property("used_with_skeletal_mesh", True)
    mat.set_editor_property("used_with_static_lighting", True)
    mel.recompile_material(mat)
    unreal.EditorAssetLibrary.save_asset(f"{MAT_PKG}/M_Gate3_HeadSkin")
    return mat


# Mud, clay and crumb on boots, for M_Gate3_Boots and the scanned boots (build_boots.py)
BOOT_STAIN_HLSL = """
struct BootNoise {
    float h2(float2 p) {
        p = frac(p * float2(127.1, 311.7));
        p += dot(p, p + 34.5);
        return frac(p.x * p.y);
    }
    float vn(float2 p) {
        float2 i = floor(p);
        float2 f = frac(p);
        f = f * f * (3.0 - 2.0 * f);
        return lerp(lerp(h2(i), h2(i + float2(1, 0)), f.x), lerp(h2(i + float2(0, 1)), h2(i + float2(1, 1)), f.x), f.y);
    }
};
BootNoise bn;

float amt = saturate(LowerStain);
if (amt < 0.005) {
    return float4(BaseCol, BaseRgh);
}
// R5e: caked boots. Noise from the boot UVs and from bind-pose position (either one varies if the other is flat),
// weak bias toward the sole (bind-pose height above sole 0..13 cm). At LowerStain ~0.9 about 80% of the boot is covered.
float hGrad = saturate((13.5 - LPos.z) / 11.5);
float2 q = UV * 110.0 + float2(StainSeed * 3.1, StainSeed * 1.7);
float nUV = bn.vn(q) * 0.55 + bn.vn(q * 2.3 + 5.1) * 0.30 + bn.vn(q * 5.7 + 9.3) * 0.15;
float2 qp = LPos.xy * 0.35 + float2(StainSeed * 2.3, LPos.z * 0.45);
float nPos = bn.vn(qp) * 0.60 + bn.vn(qp * 2.7 + 3.9) * 0.40;
float n = 0.5 * (nUV + nPos);
float zone = amt * (0.84 + 0.16 * hGrad);
float thr = lerp(0.78, 0.30, saturate(zone * 1.1));
float mask = smoothstep(thr, thr + 0.09, n);
int sType = (int)round(PitchSurfaceType);
float wet = saturate(Wetness);
float3 dirt = lerp(float3(0.17, 0.108, 0.048), float3(0.095, 0.057, 0.025), wet);
float dirtRgh = lerp(0.90, 0.66, wet);
float mult = 1.0;
if (sType == 2) {
    dirt = float3(0.022, 0.023, 0.025);
    dirtRgh = 0.78;
    mult = 0.75;
} else if (sType == 3) {
    dirt = float3(0.07, 0.072, 0.07);
    dirtRgh = 0.72;
    mult = 0.25;
} else if (sType == 6) {
    dirt = lerp(float3(0.28, 0.095, 0.044), float3(0.14, 0.042, 0.018), wet);
    dirtRgh = lerp(0.94, 0.42, wet);
    mult = 1.15;
} else if (sType == 5) {
    dirt = lerp(float3(0.18, 0.185, 0.19), float3(0.08, 0.085, 0.088), wet);
    dirtRgh = lerp(0.92, 0.44, wet);
} else if (sType == 7) {
    dirt = lerp(float3(0.35, 0.28, 0.18), float3(0.17, 0.135, 0.082), wet);
    dirtRgh = lerp(0.92, 0.44, wet);
} else if (sType == 4) {
    dirt = lerp(float3(0.19, 0.13, 0.075), float3(0.09, 0.06, 0.032), wet);
    dirtRgh = lerp(0.92, 0.42, wet);
}
float m = saturate(mask * mult);
float grain = 0.75 + 0.5 * bn.vn(q * 3.1 + 2.2);
return float4(lerp(BaseCol, dirt * grain, m * 0.95), lerp(BaseRgh, dirtRgh, m * 0.85));
"""


def build_boots_material() -> unreal.Material:
    """Synthetic leather/knit athletic boot material with Phase 4B per-player surface-aware mud/clay/crumb coating."""
    mel = unreal.MaterialEditingLibrary
    path = f"{MAT_PKG}/M_Gate3_Boots"
    mat = ensure_clean_asset(path, unreal.Material, unreal.MaterialFactoryNew())
    reset_material_graph(mat)

    v_boot = mel.create_material_expression(mat, unreal.MaterialExpressionVectorParameter, -640, -140)
    v_boot.set_editor_property("parameter_name", "BootColor")
    v_boot.set_editor_property("default_value", unreal.LinearColor(0.035, 0.035, 0.045, 1.0))

    s_rgh = mel.create_material_expression(mat, unreal.MaterialExpressionScalarParameter, -640, 20)
    s_rgh.set_editor_property("parameter_name", "Roughness")
    s_rgh.set_editor_property("default_value", 0.36)

    s_surf = mel.create_material_expression(mat, unreal.MaterialExpressionScalarParameter, -640, 120)
    s_surf.set_editor_property("parameter_name", "PitchSurfaceType")
    s_surf.set_editor_property("default_value", 1.0)

    s_wet = mel.create_material_expression(mat, unreal.MaterialExpressionScalarParameter, -640, 200)
    s_wet.set_editor_property("parameter_name", "WeatherWetness")
    s_wet.set_editor_property("default_value", 0.0)

    cpd_low = _make_cpd_scalar(mat, "LowerStain", 0, 0.0, -640, 280)
    cpd_seed = _make_cpd_scalar(mat, "StainSeed", 5, 1.0, -640, 360)
    n_lpos_vs = mel.create_material_expression(mat, unreal.MaterialExpressionPreSkinnedPosition, -820, 440)
    n_lpos = mel.create_material_expression(mat, unreal.MaterialExpressionVertexInterpolator, -640, 440)
    mel.connect_material_expressions(n_lpos_vs, "", n_lpos, "")

    # Boot colour set per player (slot 9, chosen by the actor). 0 = BootColor, the plain black of the officials.
    cpd_style = _make_cpd_scalar(mat, "BootStyle", 9, 0.0, -1000, 280)
    boot_style_hlsl = """
const float3 mainCol[10] = {
    float3(0.030, 0.030, 0.036), float3(0.62, 0.63, 0.64), float3(0.58, 0.60, 0.60), float3(0.52, 0.66, 0.04),
    float3(0.62, 0.05, 0.19), float3(0.62, 0.13, 0.02), float3(0.03, 0.10, 0.42), float3(0.10, 0.44, 0.50),
    float3(0.030, 0.030, 0.034), float3(0.20, 0.06, 0.36)
};
const float3 trimCol[10] = {
    float3(0.50, 0.50, 0.50), float3(0.035, 0.035, 0.040), float3(0.50, 0.03, 0.04), float3(0.030, 0.030, 0.034),
    float3(0.030, 0.030, 0.034), float3(0.60, 0.60, 0.58), float3(0.58, 0.60, 0.60), float3(0.030, 0.035, 0.06),
    float3(0.46, 0.30, 0.07), float3(0.50, 0.62, 0.06)
};
int style = (int)floor(BootStyle + 0.5);
if (style < 1 || style > 10) {
    return BootCol;
}
float3 base = mainCol[style - 1];
float3 trim = trimCol[style - 1];
// Bind pose in cm: z up from the sole, y forward. Sole plate, one rising side flash, and a darker knit collar.
float aa = max(0.12, fwidth(LPos.z) * 0.8);
float sole = 1.0 - smoothstep(1.5 - aa, 1.5 + aa, LPos.z);
float along = saturate((LPos.y + 4.0) / 15.0);
float centre = lerp(6.6, 2.6, pow(along, 0.7));
float width = lerp(0.25, 1.1, saturate(1.0 - abs(along - 0.45) * 2.0));
float flash = (1.0 - smoothstep(width - aa, width + aa, abs(LPos.z - centre))) * step(0.02, along) * step(along, 0.98);
float collar = smoothstep(8.2 - aa, 8.2 + aa, LPos.z);
float3 col = lerp(base, trim, max(sole, flash));
return lerp(col, col * 0.62, collar);
"""
    c_style = make_custom_hlsl(
        mat, "BootStyle", boot_style_hlsl,
        [("BootCol", v_boot, ""), ("BootStyle", cpd_style, ""), ("LPos", n_lpos, "")],
        unreal.CustomMaterialOutputType.CMOT_FLOAT3, -460, -140,
    )
    n_buv = mel.create_material_expression(mat, unreal.MaterialExpressionTextureCoordinate, -640, 520)

    c_bstain = make_custom_hlsl(
        mat, "BootSurfaceStain", BOOT_STAIN_HLSL,
        [
            ("BaseCol", c_style, ""),
            ("BaseRgh", s_rgh, ""),
            ("LowerStain", cpd_low, ""),
            ("StainSeed", cpd_seed, ""),
            ("PitchSurfaceType", s_surf, ""),
            ("Wetness", s_wet, ""),
            ("LPos", n_lpos, ""),
            ("UV", n_buv, ""),
        ],
        unreal.CustomMaterialOutputType.CMOT_FLOAT4, -300, 60,
    )
    m_bcol = mel.create_material_expression(mat, unreal.MaterialExpressionComponentMask, -80, -40)
    m_bcol.set_editor_property("r", True)
    m_bcol.set_editor_property("g", True)
    m_bcol.set_editor_property("b", True)
    m_bcol.set_editor_property("a", False)
    mel.connect_material_expressions(c_bstain, "", m_bcol, "")

    m_brgh = mel.create_material_expression(mat, unreal.MaterialExpressionComponentMask, -80, 120)
    m_brgh.set_editor_property("r", False)
    m_brgh.set_editor_property("g", False)
    m_brgh.set_editor_property("b", False)
    m_brgh.set_editor_property("a", True)
    mel.connect_material_expressions(c_bstain, "", m_brgh, "")

    c_met = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -80, 220)
    c_met.set_editor_property("r", 0.08)
    c_spec = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -80, 300)
    c_spec.set_editor_property("r", 0.55)

    mel.connect_material_property(m_bcol, "", unreal.MaterialProperty.MP_BASE_COLOR)
    mel.connect_material_property(m_brgh, "", unreal.MaterialProperty.MP_ROUGHNESS)
    mel.connect_material_property(c_met, "", unreal.MaterialProperty.MP_METALLIC)
    mel.connect_material_property(c_spec, "", unreal.MaterialProperty.MP_SPECULAR)

    mat.set_editor_property("used_with_skeletal_mesh", True)
    mat.set_editor_property("used_with_static_lighting", True)
    mel.recompile_material(mat)
    unreal.EditorAssetLibrary.save_asset(path)
    return mat



def build_eye_material(tex: unreal.Texture2D, name: str = "M_Gate3_EyePainted", roughness: float = 0.15,
                       specular: float = 0.5) -> unreal.Material:
    """Painted eye material: eye texture sampled from UV channel 1 (EyeUV)."""
    mel = unreal.MaterialEditingLibrary
    path = f"{MAT_PKG}/{name}"
    mat = ensure_clean_asset(path, unreal.Material, unreal.MaterialFactoryNew())
    reset_material_graph(mat)
    tc = mel.create_material_expression(mat, unreal.MaterialExpressionTextureCoordinate, -600, 0)
    tc.set_editor_property("coordinate_index", EYE_UV_INDEX)
    ts = mel.create_material_expression(mat, unreal.MaterialExpressionTextureSample, -350, 0)
    ts.set_editor_property("texture", tex)
    mel.connect_material_expressions(tc, "", ts, "UVs")
    mel.connect_material_property(ts, "RGB", unreal.MaterialProperty.MP_BASE_COLOR)
    r = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -350, 200)
    r.set_editor_property("r", roughness)
    mel.connect_material_property(r, "", unreal.MaterialProperty.MP_ROUGHNESS)
    sp = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -350, 320)
    sp.set_editor_property("r", specular)
    mel.connect_material_property(sp, "", unreal.MaterialProperty.MP_SPECULAR)
    mat.set_editor_property("used_with_skeletal_mesh", True)
    mel.recompile_material(mat)
    unreal.EditorAssetLibrary.save_asset(path)
    return mat


def build_lash_material() -> unreal.Material:
    """Dark lash-line material for the Stage B3 player eyelid mesh slot."""
    mel = unreal.MaterialEditingLibrary
    path = f"{MAT_PKG}/M_Gate3_LashLine"
    mat = ensure_clean_asset(path, unreal.Material, unreal.MaterialFactoryNew())
    reset_material_graph(mat)
    c = mel.create_material_expression(mat, unreal.MaterialExpressionConstant3Vector, -350, 0)
    c.set_editor_property("constant", unreal.LinearColor(0.04, 0.03, 0.025, 1.0))
    mel.connect_material_property(c, "", unreal.MaterialProperty.MP_BASE_COLOR)
    r = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -350, 200)
    r.set_editor_property("r", 0.6)
    mel.connect_material_property(r, "", unreal.MaterialProperty.MP_ROUGHNESS)
    mat.set_editor_property("used_with_skeletal_mesh", True)
    mel.recompile_material(mat)
    unreal.EditorAssetLibrary.save_asset(path)
    return mat


def build_realfaces_skin_material(tex: dict[str, unreal.Texture2D]) -> unreal.Material:
    """Skin for glTFRuntime RealFaces heads and their necks, matching M_Gate3_Skin.

    The face is only a photo, so stubble, pores, brows and lips get their relief and their uneven shine from the local
    contrast of that photo, plus the same pores as the limbs."""
    mel = unreal.MaterialEditingLibrary
    path = f"{MAT_PKG}/M_Gate3_RealFaceSkin"
    mat = ensure_clean_asset(path, unreal.Material, unreal.MaterialFactoryNew())
    reset_material_graph(mat)
    mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_SUBSURFACE_PROFILE)
    mat.set_editor_property("subsurface_profile", ensure_skin_profile())

    uv0 = mel.create_material_expression(mat, unreal.MaterialExpressionTextureCoordinate, -1100, -120)
    p_tint = mel.create_material_expression(mat, unreal.MaterialExpressionVectorParameter, -900, 520)
    p_tint.set_editor_property("parameter_name", "SkinTint")
    p_tint.set_editor_property("default_value", unreal.LinearColor(1.0, 1.0, 1.0, 1.0))

    def face_sample(label: str, offset: tuple[float, float], bias: float, y: int):
        uv = uv0
        if offset != (0.0, 0.0):
            uv = mel.create_material_expression(mat, unreal.MaterialExpressionAdd, -960, y)
            off = mel.create_material_expression(mat, unreal.MaterialExpressionConstant2Vector, -1100, y + 60)
            off.set_editor_property("r", offset[0])
            off.set_editor_property("g", offset[1])
            mel.connect_material_expressions(uv0, "", uv, "A")
            mel.connect_material_expressions(off, "", uv, "B")
        node = mel.create_material_expression(mat, unreal.MaterialExpressionTextureSampleParameter2D, -780, y)
        node.set_editor_property("parameter_name", "FaceTexture")
        node.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_COLOR)
        mel.connect_material_expressions(uv, "", node, "UVs")
        if bias:
            node.set_editor_property("mip_value_mode", unreal.TextureMipValueMode.TMVM_MIP_BIAS)
            node.set_editor_property("const_mip_value", bias)
        return node

    step = 1.5 / 1024.0
    t_here = face_sample("here", (0.0, 0.0), 0.0, -220)
    t_right = face_sample("right", (step, 0.0), 0.0, 0)
    t_down = face_sample("down", (0.0, step), 0.0, 180)
    t_wide = face_sample("wide", (0.0, 0.0), 4.0, 360)

    # Hair painted on the head (scalp, sides, beard) is not skin. Measured on 220 heads, the scalp has 1-25% of the
    # brightness of the nose and bare skin 78% or more. The nose sits at the same place on every face texture.
    uv_nose = mel.create_material_expression(mat, unreal.MaterialExpressionConstant2Vector, -960, 560)
    uv_nose.set_editor_property("r", 0.5)
    uv_nose.set_editor_property("g", 0.435)
    t_nose = mel.create_material_expression(mat, unreal.MaterialExpressionTextureSampleParameter2D, -780, 540)
    t_nose.set_editor_property("parameter_name", "FaceTexture")
    t_nose.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_COLOR)
    t_nose.set_editor_property("mip_value_mode", unreal.TextureMipValueMode.TMVM_MIP_LEVEL)
    t_nose.set_editor_property("const_mip_value", 6)
    mel.connect_material_expressions(uv_nose, "", t_nose, "UVs")
    c_hair = make_custom_hlsl(
        mat, "PaintedHair", """
float3 w = float3(0.2126, 0.7152, 0.0722);
return 1.0 - smoothstep(0.30, 0.62, dot(Wide, w) / max(dot(Nose, w), 0.01));
""", [("Wide", t_wide, "RGB"), ("Nose", t_nose, "RGB")], unreal.CustomMaterialOutputType.CMOT_FLOAT1, -560, 560)

    uv_micro = mel.create_material_expression(mat, unreal.MaterialExpressionTextureCoordinate, -960, 700)
    uv_micro.set_editor_property("u_tiling", 6.0)
    uv_micro.set_editor_property("v_tiling", 6.0)
    t_micro = make_tex_sample(mat, tex["skin_micro"], -780, 700, unreal.MaterialSamplerType.SAMPLERTYPE_NORMAL, uv_micro)

    s_rgh = mel.create_material_expression(mat, unreal.MaterialExpressionScalarParameter, -560, 100)
    s_rgh.set_editor_property("parameter_name", "Roughness")
    s_rgh.set_editor_property("default_value", 0.55)
    c_met = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -360, 180)
    c_met.set_editor_property("r", 0.0)
    s_spec = mel.create_material_expression(mat, unreal.MaterialExpressionScalarParameter, -360, 260)
    s_spec.set_editor_property("parameter_name", "Specular")
    s_spec.set_editor_property("default_value", 0.36)

    # Roughness floor: without it the rain drive turned the smooth neck into a near-white stripe on the nape.
    c_face = make_custom_hlsl(
        mat, "FaceSkinTone", SKIN_TONE_HLSL + """
float3 w = float3(0.2126, 0.7152, 0.0722);
float rel = dot(Here, w) / max(dot(Wide, w), 0.004);   // below 1: pores, stubble, brows, creases
float dry = saturate((1.0 - rel) * 2.2);
float rgh = max(BaseRgh, 0.40) + 0.16 * dry - 0.05 * saturate((rel - 1.0) * 3.0);
return float4(tone.rich(Here) * Tint, lerp(rgh, max(rgh, 0.62), Hair));
""",
        [("Here", t_here, "RGB"), ("Wide", t_wide, "RGB"), ("Tint", p_tint, "RGB"), ("BaseRgh", s_rgh, ""),
         ("Hair", c_hair, "")],
        unreal.CustomMaterialOutputType.CMOT_FLOAT4, -420, -200,
    )
    face_col = mel.create_material_expression(mat, unreal.MaterialExpressionComponentMask, -220, -260)
    face_rgh = mel.create_material_expression(mat, unreal.MaterialExpressionComponentMask, -220, -120)
    for node, channels in ((face_col, "rgb"), (face_rgh, "a")):
        for channel in "rgba":
            node.set_editor_property(channel, channel in channels)
        mel.connect_material_expressions(c_face, "", node, "")

    n_face = make_custom_hlsl(
        mat, "FaceSkinNormal", """
float3 w = float3(0.2126, 0.7152, 0.0722);
float h = dot(Here, w), k = 1.0 / max(dot(Wide, w), 0.02);
float2 slope = float2(h - dot(Right, w), h - dot(Down, w)) * k;   // dark spots sit lower
slope = clamp(slope * lerp(1.1, 1.6, Hair), -0.5, 0.5);
return normalize(float3(slope + Micro.xy / max(Micro.z, 0.3) * 0.70 * (1.0 - Hair), 1.0));
""",
        [("Here", t_here, "RGB"), ("Right", t_right, "RGB"), ("Down", t_down, "RGB"), ("Wide", t_wide, "RGB"),
         ("Micro", t_micro, "RGB"), ("Hair", c_hair, "")],
        unreal.CustomMaterialOutputType.CMOT_FLOAT3, -420, 420,
    )
    # No light bleed through hair: at full strength the scalp glows like skin.
    c_scatter = make_custom_hlsl(mat, "ScatterOffHair", "return 1.0 - 0.9 * Hair;", [("Hair", c_hair, "")],
                                 unreal.CustomMaterialOutputType.CMOT_FLOAT1, -360, 340)
    mel.connect_material_property(c_scatter, "", unreal.MaterialProperty.MP_OPACITY)

    zones = unreal.EditorAssetLibrary.load_asset("/Game/Gate3/Faces/T_Face_Zones_Pack")
    if zones is None:
        raise RuntimeError("T_Face_Zones_Pack is missing: run run_look.py --faces")
    t_zones = make_tex_sample(mat, zones, -780, 960, unreal.MaterialSamplerType.SAMPLERTYPE_MASKS)
    c_zones = make_custom_hlsl(mat, "FaceZones", "return Zones;", [("Zones", t_zones, "RGB")],
                               unreal.CustomMaterialOutputType.CMOT_FLOAT3, -420, 960)
    # Stubble, brows and creases stay dull: the photo is darker there than around it.
    c_cavity = make_custom_hlsl(
        mat, "FaceCavity", """
float3 w = float3(0.2126, 0.7152, 0.0722);
return 1.0 - saturate((1.0 - dot(Here, w) / max(dot(Wide, w), 0.004)) * 2.2);
""", [("Here", t_here, "RGB"), ("Wide", t_wide, "RGB")], unreal.CustomMaterialOutputType.CMOT_FLOAT1, -420, 860)
    c_neck = make_custom_hlsl(mat, "NeckPart", "return smoothstep(0.74, 0.86, UV.y);", [("UV", uv0, "")],
                              unreal.CustomMaterialOutputType.CMOT_FLOAT1, -420, 1060)
    _add_skin_sweat(mat, face_col, face_rgh, s_spec, n_face, c_zones, c_cavity, 45.0, 60, -200, dry=c_hair, calm=c_neck, runs=1.0)
    mel.connect_material_property(c_met, "", unreal.MaterialProperty.MP_METALLIC)
    mat.set_editor_property("used_with_static_lighting", True)
    mat.set_editor_property("used_with_skeletal_mesh", True)
    mel.recompile_material(mat)
    unreal.EditorAssetLibrary.save_asset(path)
    return mat


# Direction of the strands at this pixel, in world space. The card textures run every way (straight, curled, sideways), so
# the direction is read from the picture: brightness changes across a strand, not along it. Four gradients around the
# pixel are averaged as a structure tensor; where the picture says nothing the strand follows V.
HAIR_STRAND_HLSL = """
uint tw, th;
Tex.GetDimensions(tw, th);
float2 size = float2(tw, th);
float2 gx = ddx(UV) * size, gy = ddy(UV) * size;
float lod = clamp(0.5 * log2(max(max(dot(gx, gx), dot(gy, gy)), 1.0)), 0.0, 5.0);
float2 px = exp2(lod) * 1.25 / size;
float f[9];
for (int i = 0; i < 9; ++i) {
    float4 t = Texture2DSampleLevel(Tex, TexSampler, UV + px * float2(i % 3 - 1, i / 3 - 1), lod);
    f[i] = t.a * (0.35 + 2.0 * dot(t.rgb, float3(0.3, 0.6, 0.1)));
}
float3 j = 0.0;
for (int y = 0; y < 2; ++y) {
    for (int x = 0; x < 2; ++x) {
        int k = y * 3 + x;
        float2 g = float2(f[k + 1] + f[k + 4] - f[k] - f[k + 3], f[k + 3] + f[k + 4] - f[k] - f[k + 1]);
        j += float3(g.x * g.x, g.y * g.y, g.x * g.y);
    }
}
float sure = length(float2(j.x - j.y, 2.0 * j.z)) / max(j.x + j.y, 1e-5);
float ang = 0.5 * atan2(2.0 * j.z, j.x - j.y);
float2 along = float2(-sin(ang), cos(ang));                  // texels, at a right angle to the change
along = normalize(lerp(float2(0.0, 1.0), along * (along.y < 0.0 ? -1.0 : 1.0), smoothstep(0.15, 0.5, sure)));
float2 tuv = along / size;

float3 pos = Parameters.WorldPosition_CamRelative;
float3 px1 = ddx(pos), py1 = ddy(pos);
float2 ux = ddx(UV), uy = ddy(UV);
float3 world = (px1 * uy.y - py1 * ux.y) * tuv.x + (py1 * ux.x - px1 * uy.x) * tuv.y;
world *= (ux.x * uy.y - ux.y * uy.x) < 0.0 ? -1.0 : 1.0;
world = normalize(world + 1e-12);
// That is flat per triangle. The smooth vertex normal bends it round the head, or the sheen shows the triangles.
return normalize(world - N * dot(world, N) + float3(0.0, 0.0, 1e-5));
"""


def build_realfaces_hair_material() -> unreal.Material:
    """Hair cards of the face pack heads: Unreal's hair light model, strand direction read from the card picture, and
    soft strand edges (the cut is dithered over frames and TSR averages it)."""
    mel = unreal.MaterialEditingLibrary
    path = f"{MAT_PKG}/M_Gate3_RealFaceHair"
    mat = ensure_clean_asset(path, unreal.Material, unreal.MaterialFactoryNew())
    reset_material_graph(mat)
    mat.set_editor_property("blend_mode", unreal.BlendMode.BLEND_MASKED)
    mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_HAIR)
    mat.set_editor_property("opacity_mask_clip_value", 0.333)
    mat.set_editor_property("two_sided", True)
    mat.set_editor_property("tangent_space_normal", False)

    uv0 = mel.create_material_expression(mat, unreal.MaterialExpressionTextureCoordinate, -980, 60)
    p_tex = mel.create_material_expression(mat, unreal.MaterialExpressionTextureSampleParameter2D, -760, -80)
    p_tex.set_editor_property("parameter_name", "HairTexture")
    p_tex.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_COLOR)
    p_obj = mel.create_material_expression(mat, unreal.MaterialExpressionTextureObjectParameter, -760, 420)
    p_obj.set_editor_property("parameter_name", "HairTexture")
    p_obj.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_COLOR)
    p_tint = mel.create_material_expression(mat, unreal.MaterialExpressionVectorParameter, -760, 180)
    p_tint.set_editor_property("parameter_name", "HairTint")
    p_tint.set_editor_property("default_value", unreal.LinearColor(1.0, 1.0, 1.0, 1.0))

    c_col = make_custom_hlsl(
        # The hair model lights the square root of this colour times about 0.58 (KajiyaKayDiffuseAttenuation), which turns
        # black hair grey and red hair ash. This curve gives the picture's own brightness back (0.16 -> 0.165, 0.35 ->
        # 0.33), so cards match the hair painted on the scalp. Near black it fades to grey with a small floor: there the
        # 8-bit colour buffer rounds green and blue to zero first, and black hair came out dark red.
        mat, "HairColour", """
float3 c = max(Col * Tint, 0.0);
float l = max(dot(c, float3(0.2126, 0.7152, 0.0722)), 1e-4);
// In half shade the light model multiplies the colour cast in again. A power of 1.8 on that too made fair hair orange.
float b = 2.2 * pow(l, 1.8);
float3 cast = lerp(float3(1.0, 1.0, 1.0), pow(c / l, 1.5), smoothstep(0.0, 0.004, b));
return min(b * cast + 0.0004, 0.95);
""", [("Col", p_tex, "RGB"), ("Tint", p_tint, "RGB")],
        unreal.CustomMaterialOutputType.CMOT_FLOAT3, -420, -80)
    mel.connect_material_property(c_col, "", unreal.MaterialProperty.MP_BASE_COLOR)

    # Only about one pixel at the rim of a strand fades. Fading the whole alpha range left salt-and-pepper grain on long
    # lenses, where most of a card is half covered and TSR cannot average that many changing pixels.
    c_cut = make_custom_hlsl(
        mat, "HairCover", "return saturate((A - 0.33) / clamp(fwidth(A), 0.12, 0.40) + 0.5);", [("A", p_tex, "A")],
        unreal.CustomMaterialOutputType.CMOT_FLOAT1, -420, 40)
    dither = mel.create_material_expression(mat, unreal.MaterialExpressionMaterialFunctionCall, -180, 40)
    dither.set_editor_property("material_function", unreal.load_asset(
        "/Engine/Functions/Engine_MaterialFunctions02/Utility/DitherTemporalAA"))
    mel.connect_material_expressions(c_cut, "", dither, "Alpha Threshold")
    # Shadow maps keep a plain cut: a pattern that changes every frame would make them flicker.
    shadow = mel.create_material_expression(mat, unreal.MaterialExpressionShadowReplace, 60, 40)
    mel.connect_material_expressions(dither, "", shadow, "Default")
    mel.connect_material_expressions(c_cut, "", shadow, "Shadow")
    mel.connect_material_property(shadow, "", unreal.MaterialProperty.MP_OPACITY_MASK)

    n_nrm = mel.create_material_expression(mat, unreal.MaterialExpressionVertexNormalWS, -760, 560)
    c_dir = make_custom_hlsl(
        mat, "HairStrandDirection", HAIR_STRAND_HLSL, [("Tex", p_obj, ""), ("UV", uv0, ""), ("N", n_nrm, "")],
        unreal.CustomMaterialOutputType.CMOT_FLOAT3, -420, 420)
    mel.connect_material_property(c_dir, "", unreal.MaterialProperty.MP_NORMAL)

    for name, default, low, prop, y in (
        ("HairRoughness", 0.40, 1.0, unreal.MaterialProperty.MP_ROUGHNESS, 140),
        ("HairScatter", 0.8, 0.55, unreal.MaterialProperty.MP_METALLIC, 200),   # this pin is scatter: it carries the hair's
        # colour. Below 1 because the night lamps all wrap round the head and add up.
        ("HairSpecular", 0.09, 1.0, unreal.MaterialProperty.MP_SPECULAR, 260),
    ):
        node = mel.create_material_expression(mat, unreal.MaterialExpressionScalarParameter, -420, y)
        node.set_editor_property("parameter_name", name)
        node.set_editor_property("default_value", default)
        if low < 1.0:
            # Scatter and sheen do not follow the hair's colour, so under eight lamps black hair came out slate grey.
            node = make_custom_hlsl(mat, f"{name}Dark", f"""
float l = dot(Col * Tint, float3(0.2126, 0.7152, 0.0722)) / max(A, 0.2);
return V * lerp({low}, 1.0, smoothstep(0.015, 0.12, l));""", [("V", node, ""), ("Col", p_tex, "RGB"), ("A", p_tex, "A"), ("Tint", p_tint, "RGB")],
                                    unreal.CustomMaterialOutputType.CMOT_FLOAT1, -180, y)
        if not mel.connect_material_property(node, "", prop):
            raise RuntimeError(f"M_Gate3_RealFaceHair: could not connect {name}")
    mat.set_editor_property("used_with_static_lighting", True)
    mat.set_editor_property("used_with_skeletal_mesh", True)
    mel.recompile_material(mat)
    unreal.EditorAssetLibrary.save_asset(path)
    return mat


def build_fallback_hair_material(hair_tex: unreal.Texture2D) -> unreal.Material:
    """Two-sided masked fallback hair material sampling the 2x2 hair atlas tinted by HairColor."""
    mel = unreal.MaterialEditingLibrary
    path = f"{MAT_PKG}/M_Gate3_FallbackHair"
    mat = ensure_clean_asset(path, unreal.Material, unreal.MaterialFactoryNew())
    reset_material_graph(mat)
    mat.set_editor_property("blend_mode", unreal.BlendMode.BLEND_MASKED)
    mat.set_editor_property("opacity_mask_clip_value", 0.33)
    mat.set_editor_property("two_sided", True)

    p_col = mel.create_material_expression(mat, unreal.MaterialExpressionVectorParameter, -560, -140)
    p_col.set_editor_property("parameter_name", "HairColor")
    p_col.set_editor_property("default_value", unreal.LinearColor(0.08, 0.06, 0.05, 1.0))

    n_tex = make_tex_sample(mat, hair_tex, -560, 80, unreal.MaterialSamplerType.SAMPLERTYPE_COLOR)

    n_mul = mel.create_material_expression(mat, unreal.MaterialExpressionMultiply, -240, -60)
    mel.connect_material_expressions(p_col, "RGB", n_mul, "A")
    mel.connect_material_expressions(n_tex, "RGB", n_mul, "B")

    c_rgh = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -240, 140)
    c_rgh.set_editor_property("r", 0.62)
    c_met = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -240, 220)
    c_met.set_editor_property("r", 0.0)
    c_spec = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -240, 300)
    c_spec.set_editor_property("r", 0.34)

    mel.connect_material_property(n_mul, "", unreal.MaterialProperty.MP_BASE_COLOR)
    mel.connect_material_property(n_tex, "A", unreal.MaterialProperty.MP_OPACITY_MASK)
    mel.connect_material_property(c_rgh, "", unreal.MaterialProperty.MP_ROUGHNESS)
    mel.connect_material_property(c_met, "", unreal.MaterialProperty.MP_METALLIC)
    mel.connect_material_property(c_spec, "", unreal.MaterialProperty.MP_SPECULAR)
    mat.set_editor_property("used_with_static_lighting", True)
    mel.recompile_material(mat)
    unreal.EditorAssetLibrary.save_asset(path, only_if_is_dirty=False)
    return mat


def check_eye_uv_channels(mesh, asset_path: str) -> bool:
    """Eye UV check placeholder: no UE Python API for UV channel count was confirmed, so this only logs.

    Expected: the Eyes slot samples EyeUV on channel 1 (EYE_UV_INDEX). Returns False when unverified.
    """
    unreal.log_warning(
        f"{asset_path}: UV channel count not checked (no confirmed UE Python API); expects EyeUV on channel {EYE_UV_INDEX}"
    )
    return False


def import_rigged_player_mesh(
    asset_path: str,
    fbx_path: Path,
    m_skin: unreal.Material,
    m_kit: unreal.Material,
    m_boots: unreal.Material,
    extra_slots: dict[str, unreal.Material] | None = None,
):
    """Import or load a Stage B3 MetaHuman headless footballer mesh bound to SK_Mannequin.

    extra_slots maps lowercase slot names (eyes, lashline) to materials; slots absent from a mesh are ignored.
    """
    if fbx_path.exists():
        skel = unreal.EditorAssetLibrary.load_asset(MANNY_SKEL_PATH)
        if skel is not None:
            dest_pkg, asset_name = asset_path.rsplit("/", 1)
            task = unreal.AssetImportTask()
            task.filename = str(fbx_path)
            task.destination_path = dest_pkg
            task.destination_name = asset_name
            task.replace_existing = True
            task.automated = True
            task.save = True
            opts = unreal.FbxImportUI()
            opts.import_mesh = True
            opts.import_as_skeletal = True
            opts.import_animations = False
            opts.import_materials = False
            opts.import_textures = False
            opts.skeleton = skel
            task.options = opts
            unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])

            for candidate_path in unreal.EditorAssetLibrary.list_assets(dest_pkg, recursive=False):
                obj = unreal.EditorAssetLibrary.load_asset(candidate_path)
                if isinstance(obj, unreal.Skeleton) and obj.get_path_name() != MANNY_SKEL_PATH:
                    unreal.EditorAssetLibrary.delete_asset(candidate_path)

    player_mesh = unreal.EditorAssetLibrary.load_asset(asset_path)
    if player_mesh is not None:
        mats = list(player_mesh.materials)
        # Keys are matched against the lowercased, stripped slot name (exact match, not substring).
        # "head" uses the skin material; the plugin swaps in the per-player skin MID at runtime.
        slot_map = {"skin": m_skin, "kitcloth": m_kit, "boots": m_boots, "head": m_skin, "neck": m_skin}
        if extra_slots:
            slot_map.update(extra_slots)
        slot_names = [str(sm.material_slot_name) for sm in mats]
        if any(name.strip().lower() == "eyes" for name in slot_names):
            uv_channels_ok = check_eye_uv_channels(player_mesh, asset_path)
            unreal.log(f"{asset_path}: eye UV channel count not verified (see warning above)")
        for sm in mats:
            key = str(sm.material_slot_name).strip().lower()
            if key in slot_map:
                sm.material_interface = slot_map[key]
        # Plain attribute writes do not mark the package dirty; set_editor_property does,
        # and only_if_is_dirty=False forces the save either way.
        player_mesh.set_editor_property("materials", mats)
        unreal.EditorAssetLibrary.save_asset(asset_path, only_if_is_dirty=False)
        saved_mats = list(player_mesh.get_editor_property("materials"))
        mapping = ", ".join(
            f"{str(sm.material_slot_name)} -> {sm.material_interface.get_name() if sm.material_interface else 'None'}"
            for sm in saved_mats
        )
        unreal.log(f"{asset_path} slot mapping: {mapping}")
        return player_mesh
    return unreal.EditorAssetLibrary.load_asset(MANNY_MESH_PATH)


def ensure_player_mesh(
    m_skin: unreal.Material, m_kit: unreal.Material, m_boots: unreal.Material, extra_slots: dict | None = None
):
    """Import or load Stage B3 male MetaHuman footballer mesh bound to SK_Mannequin."""
    return import_rigged_player_mesh(PLAYER_MESH_PATH, PLAYER_FBX_PATH, m_skin, m_kit, m_boots, extra_slots)


def ensure_female_player_mesh(
    m_skin: unreal.Material, m_kit: unreal.Material, m_boots: unreal.Material, extra_slots: dict | None = None
):
    """Import or load Stage B3 female MetaHuman footballer mesh bound to SK_Mannequin."""
    return import_rigged_player_mesh(PLAYER_FEMALE_MESH_PATH, PLAYER_FEMALE_FBX_PATH, m_skin, m_kit, m_boots, extra_slots)


def ensure_body_type_meshes(
    specs: tuple[tuple[str, Path], ...],
    m_skin: unreal.Material,
    m_kit: unreal.Material,
    m_boots: unreal.Material,
    extra_slots: dict | None = None,
) -> list:
    """Import or load the 5 MetaHuman body-type skeletal meshes for one gender."""
    return [
        import_rigged_player_mesh(asset_path, fbx_path, m_skin, m_kit, m_boots, extra_slots)
        for asset_path, fbx_path in specs
    ]


def ensure_fallback_hair_meshes(m_hair: unreal.Material) -> list[unreal.StaticMesh]:
    """Import or load Short/Medium/Long fallback hair-cap static meshes."""
    out: list[unreal.StaticMesh] = []
    for asset_path, fbx_path in FALLBACK_HAIR_SPECS:
        if fbx_path.exists():
            dest_pkg, asset_name = asset_path.rsplit("/", 1)
            task = unreal.AssetImportTask()
            task.filename = str(fbx_path)
            task.destination_path = dest_pkg
            task.destination_name = asset_name
            task.replace_existing = True
            task.automated = True
            task.save = True
            opts = unreal.FbxImportUI()
            opts.import_mesh = True
            opts.import_as_skeletal = False
            opts.import_animations = False
            opts.import_materials = False
            opts.import_textures = False
            task.options = opts
            unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])
        hair_mesh = unreal.EditorAssetLibrary.load_asset(asset_path)
        if hair_mesh is not None:
            sm_mats = list(hair_mesh.get_editor_property("static_materials"))
            for sm in sm_mats:
                sm.material_interface = m_hair
            hair_mesh.set_editor_property("static_materials", sm_mats)
            unreal.EditorAssetLibrary.save_asset(asset_path, only_if_is_dirty=False)
            saved = list(hair_mesh.get_editor_property("static_materials"))
            mapping = ", ".join(
                f"{str(sm.material_slot_name)} -> {sm.material_interface.get_name() if sm.material_interface else 'None'}"
                for sm in saved
            )
            unreal.log(f"{asset_path} static_materials: {mapping}")
            out.append(hair_mesh)
    return out


def ensure_fallback_head_mesh(m_skin: unreal.Material):
    """Import or load Stage B2 fallback head StaticMesh (origin at neck base z=0)."""
    if FALLBACK_HEAD_FBX_PATH.exists():
        dest_pkg, asset_name = FALLBACK_HEAD_PATH.rsplit("/", 1)
        task = unreal.AssetImportTask()
        task.filename = str(FALLBACK_HEAD_FBX_PATH)
        task.destination_path = dest_pkg
        task.destination_name = asset_name
        task.replace_existing = True
        task.automated = True
        task.save = True
        opts = unreal.FbxImportUI()
        opts.import_mesh = True
        opts.import_as_skeletal = False
        opts.import_animations = False
        opts.import_materials = False
        opts.import_textures = False
        task.options = opts
        unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])

    head_mesh = unreal.EditorAssetLibrary.load_asset(FALLBACK_HEAD_PATH)
    if head_mesh is None:
        raise RuntimeError(f"Failed importing fallback head at {FALLBACK_HEAD_PATH}")
    sm_mats = list(head_mesh.static_materials)
    for sm in sm_mats:
        sm.material_interface = m_skin
    head_mesh.static_materials = sm_mats
    b = head_mesh.get_bounds()
    unreal.log(
        f"SM_FM27_FallbackHead bounds origin=({b.origin.x:.2f}, {b.origin.y:.2f}, {b.origin.z:.2f}) "
        f"extent=({b.box_extent.x:.2f}, {b.box_extent.y:.2f}, {b.box_extent.z:.2f})"
    )
    unreal.EditorAssetLibrary.save_asset(FALLBACK_HEAD_PATH)
    return head_mesh


def build_realface_eye_material() -> unreal.Material:
    """M_Gate3_RealFaceEye: T_FM27_RealFaceEye_D, rougher and less specular than the body eyes so the
    whole-ball surface does not mirror the sky (there is no separate cornea)."""
    tex = import_eye_texture(REALFACE_EYE_PNG_PATH, "T_FM27_RealFaceEye_D")
    return build_eye_material(tex, "M_Gate3_RealFaceEye", roughness=0.3, specular=0.35)


def ensure_realface_eye_mesh(m_eyes: unreal.Material):
    """Import SM_FM27_RealFaceEye (static eyeball from src/ue5_gate3/make_realface_eye_mesh.py) and assign the
    painted eye material to its slot."""
    eye_fbx = ROOT / "downloads" / "stage_b_assets" / "SM_FM27_RealFaceEye.fbx"
    eye_path = "/Game/Gate3/Characters/SM_FM27_RealFaceEye"
    if not eye_fbx.exists():
        raise FileNotFoundError(f"Missing {eye_fbx}; run src/ue5_gate3/make_realface_eye_mesh.py first")
    dest_pkg, asset_name = eye_path.rsplit("/", 1)
    task = unreal.AssetImportTask()
    task.filename = str(eye_fbx)
    task.destination_path = dest_pkg
    task.destination_name = asset_name
    task.replace_existing = True
    task.automated = True
    task.save = True
    opts = unreal.FbxImportUI()
    opts.import_mesh = True
    opts.import_as_skeletal = False
    opts.import_animations = False
    opts.import_materials = False
    opts.import_textures = False
    task.options = opts
    unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])

    eye_mesh = unreal.EditorAssetLibrary.load_asset(eye_path)
    if eye_mesh is None:
        raise RuntimeError(f"Failed importing RealFace eye at {eye_path}")
    # set_material persists the slot; assigning a modified static_materials copy left WorldGridMaterial (9 Dec 2026).
    eye_mesh.set_material(0, m_eyes)
    sm_mats = list(eye_mesh.static_materials)
    b = eye_mesh.get_bounds()
    unreal.log(
        f"SM_FM27_RealFaceEye imported bounds origin=({b.origin.x:.2f}, {b.origin.y:.2f}, {b.origin.z:.2f}) "
        f"extent=({b.box_extent.x:.2f}, {b.box_extent.y:.2f}, {b.box_extent.z:.2f}) slots={len(sm_mats)}"
    )
    unreal.EditorAssetLibrary.save_asset(eye_path)
    return eye_mesh


def build_contact_ao_material() -> unreal.Material:
    """Soft unlit ground-hugging shadow quad above the 2.2 cm turf shells so boots anchor in sun, shade, and night."""
    mel = unreal.MaterialEditingLibrary
    path = f"{MAT_PKG}/M_Gate3_ContactAO"
    mat = ensure_clean_asset(path, unreal.Material, unreal.MaterialFactoryNew())
    reset_material_graph(mat)
    mat.set_editor_property("material_domain", unreal.MaterialDomain.MD_SURFACE)
    mat.set_editor_property("blend_mode", unreal.BlendMode.BLEND_TRANSLUCENT)
    mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_UNLIT)

    uv = mel.create_material_expression(mat, unreal.MaterialExpressionTextureCoordinate, -640, -60)
    p_str = make_scalar_param(mat, "Strength", 0.38, -640, 80)

    c_col = mel.create_material_expression(mat, unreal.MaterialExpressionConstant3Vector, -320, -60)
    c_col.set_editor_property("constant", unreal.LinearColor(0.0, 0.0, 0.0, 1.0))

    c_op = make_custom_node(
        mat, -320, 120, unreal.CustomMaterialOutputType.CMOT_FLOAT1,
        ["UV", "Strength"],
        """
        float2 d = (UV - 0.5) * 2.0;
        float r = saturate(length(d));
        float falloff = pow(1.0 - r, 1.9);
        return saturate(Strength) * falloff;
        """,
        "ContactAOOpacity",
    )
    mel.connect_material_expressions(uv, "", c_op, "UV")
    mel.connect_material_expressions(p_str, "", c_op, "Strength")

    mel.connect_material_property(c_col, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)
    mel.connect_material_property(c_op, "", unreal.MaterialProperty.MP_OPACITY)
    mel.recompile_material(mat)
    unreal.EditorAssetLibrary.save_asset(path)
    return mat


LED_BANNER = """\
        float2 scrollUV = float2(frac(UV.x * 1.0 - LedTime * 0.05), saturate(UV.y));
        float3 sponsor = Texture2DSample(BannerTex, BannerTexSampler, scrollUV).rgb;

        // Crisp subtle LED diode pitch micro-grid
        float px = 0.86 + 0.14 * sin(UV.x * 260.0 * 3.14159) * sin(UV.y * 42.0 * 3.14159);
"""


def build_led_perimeter_material(tex: dict[str, unreal.Texture2D], led_path: str = f"{MAT_PKG}/M_Gate3_LEDPerimeter",
                                 picture: str = LED_BANNER, more=lambda mat: [], light: str = "Intensity") -> unreal.Material:
    """Phase 3B: Match-Reactive Animated Emissive LED Perimeter Ribbon + AdHoarding BallContact Glitch.
    picture: HLSL between events, more: its extra pins, light: what the colours are multiplied with. The plugin draws its own M_AdBoards with both (build_ad_boards.py)."""
    mel = unreal.MaterialEditingLibrary
    m_led = ensure_clean_asset(led_path, unreal.Material, unreal.MaterialFactoryNew())
    reset_material_graph(m_led)
    m_led.set_editor_property("two_sided", True)
    led_uv = mel.create_material_expression(m_led, unreal.MaterialExpressionTextureCoordinate, -860, -240)
    led_wp = mel.create_material_expression(m_led, unreal.MaterialExpressionWorldPosition, -860, -140)
    led_tex = mel.create_material_expression(m_led, unreal.MaterialExpressionTextureObject, -860, -20)
    led_tex.set_editor_property("texture", tex["adboard_col"])

    p_ltime = make_scalar_param(m_led, "LedTime", 0.0, -860, 120)
    p_lmode = make_scalar_param(m_led, "LedEventMode", 0.0, -860, 200)
    p_ltmr = make_scalar_param(m_led, "LedEventTimer", 0.0, -860, 280)
    p_lint = make_scalar_param(m_led, "LedIntensity", 85.0, -860, 360)
    p_hcol = make_vector_param(m_led, "HomeColor", (0.78, 0.06, 0.08, 1.0), -860, 460)
    p_hsec = make_vector_param(m_led, "HomeSecColor", (0.95, 0.95, 0.96, 1.0), -860, 600)
    p_acol = make_vector_param(m_led, "AwayColor", (0.08, 0.28, 0.72, 1.0), -860, 740)
    p_hitp = make_vector_param(m_led, "HoardingHitPos", (0.0, 3650.0, 50.0, 1.0), -860, 880)
    p_hita = make_scalar_param(m_led, "HoardingHitAge", 10.0, -860, 1020)

    extra = more(m_led)
    led_em = make_custom_node(
        m_led, -260, 120, unreal.CustomMaterialOutputType.CMOT_FLOAT3,
        ["UV", "WorldPos", "BannerTex", "LedTime", "EventMode", "EventTimer", "Intensity",
         "HomeCol", "HomeSec", "AwayCol", "HitPos", "HitAge"] + [pin for _, pin in extra],
        """
        // Casing / back / top cap faces have UV.y > 1.02 -> matte black housing (0 emissive)
        if (UV.y > 1.02) {
            return float3(0.0, 0.0, 0.0);
        }
        float along = (WorldPos.x + WorldPos.y) * 0.0012;
        float2 scrollUV = float2(frac(UV.x * 1.0 - LedTime * 0.05), saturate(UV.y));
        float3 sponsor = Texture2DSample(BannerTex, BannerTexSampler, scrollUV).rgb;

        // Crisp subtle LED diode pitch micro-grid
        float px = 0.86 + 0.14 * sin(UV.x * 260.0 * 3.14159) * sin(UV.y * 42.0 * 3.14159);
        float3 col = sponsor;

        if (EventMode < 0.5) {
            // Normal play: clean broadcast sponsor ribbon (no chevrons smeared over text)
            col = sponsor;
        } else if (EventMode < 1.5) {
            // 1: GOAL! Explosive high-speed sweeping team-color & gold celebration ribbon
            float sweep = sin(along * 12.0 - LedTime * 16.0);
            float chevron = step(0.45, frac(along * 9.0 - LedTime * 4.5 + abs(UV.y - 0.5) * 2.2));
            float strobe = 0.72 + 0.28 * sin(LedTime * 22.0);
            col = lerp(HomeCol * 1.25, lerp(HomeSec, float3(1.0, 0.82, 0.12), 0.65), chevron) * (0.95 + 0.35 * saturate(sweep)) * strobe;
        } else if (EventMode < 2.5) {
            // 2: VAR CHECK: pulsing purple-amber radar sweep
            float scan = 0.5 + 0.5 * sin(along * 8.0 - LedTime * 8.0);
            float bars = step(0.18, abs(UV.y - 0.5));
            col = lerp(float3(0.24, 0.06, 0.48), float3(1.0, 0.66, 0.08), scan * (1.0 - bars * 0.55)) * 1.25;
        } else if (EventMode < 3.5) {
            // 3: YELLOW CARD: bright amber-gold pulse with diagonal warning stripes
            float diag = step(0.55, frac(along * 10.0 + UV.y * 1.8 - LedTime * 3.0));
            col = lerp(float3(0.96, 0.74, 0.02), float3(0.12, 0.10, 0.04), diag * 0.65) * (0.9 + 0.25 * sin(LedTime * 12.0));
        } else if (EventMode < 4.5) {
            // 4: RED CARD: dramatic crimson strobe wave
            float pulse = 0.55 + 0.45 * sin(LedTime * 16.0 + along * 5.0);
            float stripe = step(0.70, frac(along * 8.0 - LedTime * 4.0));
            col = lerp(float3(0.96, 0.03, 0.05), float3(1.0, 0.92, 0.90), stripe * 0.55) * (0.85 + 0.5 * pulse);
        } else {
            // 5: SUBSTITUTION: crisp emerald green & white directional arrows
            float arrow = step(0.50, frac(along * 8.0 - LedTime * 3.8 + abs(UV.y - 0.5) * 2.5));
            col = lerp(float3(0.04, 0.76, 0.28), float3(0.95, 0.98, 0.96), arrow * 0.85);
        }

        // AdHoarding BallContact localized LED glitch / dead-pixel ripple at exact impact spot!
        if (HitAge < 2.0) {
            float dHit = distance(WorldPos, HitPos);
            float decay = saturate(1.0 - HitAge / 2.0);
            float impactMask = exp(-dHit * 0.0085) * decay;
            // Expanding shockwave ring
            float ringR = HitAge * 260.0;
            float ring = exp(-pow((dHit - ringR) * 0.025, 2.0)) * decay;
            // Broken LED block quantization & RGB scanline tear
            float2 cell = floor(float2(WorldPos.x + WorldPos.y, WorldPos.z) * 0.14);
            float gHash = frac(sin(dot(cell, float2(12.9898, 78.233)) + floor(HitAge * 28.0)) * 43758.5453);
            float3 glitchCol = (gHash < 0.28) ? float3(0.02, 0.02, 0.03)
                : ((gHash < 0.55) ? float3(0.08, 0.98, 0.95)
                : ((gHash < 0.80) ? float3(0.98, 0.08, 0.85) : float3(1.0, 1.0, 1.0)));
            col = lerp(col, glitchCol * 1.6, saturate(impactMask * 1.35));
            col += float3(0.75, 0.95, 1.0) * (ring * 1.4);
        }

        return max(col * px * Intensity, 0.0);
        """.replace(LED_BANNER, picture).replace("px * Intensity", f"px * {light}"),
        "LEDPerimeterEmissive",
    )
    for src, pin in [
        (led_uv, "UV"), (led_wp, "WorldPos"), (led_tex, "BannerTex"),
        (p_ltime, "LedTime"), (p_lmode, "EventMode"), (p_ltmr, "EventTimer"), (p_lint, "Intensity"),
        (p_hcol, "HomeCol"), (p_hsec, "HomeSec"), (p_acol, "AwayCol"),
        (p_hitp, "HitPos"), (p_hita, "HitAge"), *extra,
    ]:
        out_name = "RGB" if pin in ("HomeCol", "HomeSec", "AwayCol", "HitPos") else ""
        mel.connect_material_expressions(src, out_name, led_em, pin)

    led_bc = mel.create_material_expression(m_led, unreal.MaterialExpressionConstant3Vector, -260, -140)
    led_bc.set_editor_property("constant", unreal.LinearColor(0.02, 0.022, 0.026, 1.0))
    led_rgh = mel.create_material_expression(m_led, unreal.MaterialExpressionConstant, -260, 0)
    led_rgh.set_editor_property("r", 0.36)
    mel.connect_material_property(led_bc, "", unreal.MaterialProperty.MP_BASE_COLOR)
    mel.connect_material_property(led_rgh, "", unreal.MaterialProperty.MP_ROUGHNESS)
    mel.connect_material_property(led_em, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)
    m_led.set_editor_property("used_with_static_lighting", True)
    mel.recompile_material(m_led)
    unreal.EditorAssetLibrary.save_asset(led_path)
    return m_led


def build_simple_materials(tex: dict[str, unreal.Texture2D]) -> dict[str, unreal.Material]:
    mel = unreal.MaterialEditingLibrary
    mats: dict[str, unreal.Material] = {}

    def make_solid(name: str, color: tuple[float, float, float], rough: float, metal: float = 0.0, emissive: float = 0.0) -> unreal.Material:
        path = f"{MAT_PKG}/{name}"
        m = ensure_clean_asset(path, unreal.Material, unreal.MaterialFactoryNew())
        reset_material_graph(m)
        c_col = mel.create_material_expression(m, unreal.MaterialExpressionConstant3Vector, -240, -100)
        c_col.set_editor_property("constant", unreal.LinearColor(color[0], color[1], color[2], 1.0))
        c_rgh = mel.create_material_expression(m, unreal.MaterialExpressionConstant, -240, 60)
        c_rgh.set_editor_property("r", rough)
        c_met = mel.create_material_expression(m, unreal.MaterialExpressionConstant, -240, 140)
        c_met.set_editor_property("r", metal)
        mel.connect_material_property(c_col, "", unreal.MaterialProperty.MP_BASE_COLOR)
        mel.connect_material_property(c_rgh, "", unreal.MaterialProperty.MP_ROUGHNESS)
        mel.connect_material_property(c_met, "", unreal.MaterialProperty.MP_METALLIC)
        if emissive > 0.0:
            c_em = mel.create_material_expression(m, unreal.MaterialExpressionConstant3Vector, -240, 240)
            c_em.set_editor_property("constant", unreal.LinearColor(color[0] * emissive, color[1] * emissive, color[2] * emissive, 1.0))
            mel.connect_material_property(c_em, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)
        m.set_editor_property("used_with_static_lighting", True)
        mel.recompile_material(m)
        unreal.EditorAssetLibrary.save_asset(path)
        return m

    # Phase 3B: Goal Post / Crossbar with damped 22 Hz BallContact structural vibration WPO
    gp_path = f"{MAT_PKG}/M_Gate3_GoalPost"
    m_gp = ensure_clean_asset(gp_path, unreal.Material, unreal.MaterialFactoryNew())
    reset_material_graph(m_gp)
    c_gp_col = mel.create_material_expression(m_gp, unreal.MaterialExpressionConstant3Vector, -360, -160)
    c_gp_col.set_editor_property("constant", unreal.LinearColor(0.86, 0.87, 0.86, 1.0))
    c_gp_rgh = mel.create_material_expression(m_gp, unreal.MaterialExpressionConstant, -360, -20)
    c_gp_rgh.set_editor_property("r", 0.28)
    c_gp_met = mel.create_material_expression(m_gp, unreal.MaterialExpressionConstant, -360, 60)
    c_gp_met.set_editor_property("r", 0.15)
    gp_wp = mel.create_material_expression(m_gp, unreal.MaterialExpressionWorldPosition, -620, 180)
    gp_pos = make_vector_param(m_gp, "PostHitPos", (5250.0, 0.0, 244.0, 1.0), -620, 280)
    gp_dir = make_vector_param(m_gp, "PostHitDir", (1.0, 0.0, 0.0, 0.0), -620, 420)
    gp_str = make_scalar_param(m_gp, "PostHitStrength", 0.0, -620, 560)
    gp_ph = make_scalar_param(m_gp, "PostHitPhase", 0.0, -620, 640)
    gp_wpo = make_custom_node(
        m_gp, -220, 280, unreal.CustomMaterialOutputType.CMOT_FLOAT3,
        ["WorldPos", "HitPos", "HitDir", "Strength", "Phase"],
        """
        if (Strength <= 0.001) return float3(0, 0, 0);
        float d = distance(WorldPos, HitPos);
        float falloff = exp(-d * 0.0042) * saturate(WorldPos.z / 45.0);
        return HitDir * (Strength * falloff * sin(Phase));
        """,
        "GoalPostImpactWPO",
    )
    mel.connect_material_expressions(gp_wp, "", gp_wpo, "WorldPos")
    mel.connect_material_expressions(gp_pos, "RGB", gp_wpo, "HitPos")
    mel.connect_material_expressions(gp_dir, "RGB", gp_wpo, "HitDir")
    mel.connect_material_expressions(gp_str, "", gp_wpo, "Strength")
    mel.connect_material_expressions(gp_ph, "", gp_wpo, "Phase")
    mel.connect_material_property(c_gp_col, "", unreal.MaterialProperty.MP_BASE_COLOR)
    mel.connect_material_property(c_gp_rgh, "", unreal.MaterialProperty.MP_ROUGHNESS)
    mel.connect_material_property(c_gp_met, "", unreal.MaterialProperty.MP_METALLIC)
    mel.connect_material_property(gp_wpo, "", unreal.MaterialProperty.MP_WORLD_POSITION_OFFSET)
    m_gp.set_editor_property("used_with_static_lighting", True)
    mel.recompile_material(m_gp)
    unreal.EditorAssetLibrary.save_asset(gp_path)
    mats["goal_post"] = m_gp

    # Phase 3B: Flexible Corner Flag Pole + Wind/Impact Corner Flag Cloth (shared ground-socket cantilever WPO)
    def build_corner_flag_mat(mat_name: str, is_cloth: bool) -> unreal.Material:
        cf_path = f"{MAT_PKG}/{mat_name}"
        m_cf = ensure_clean_asset(cf_path, unreal.Material, unreal.MaterialFactoryNew())
        reset_material_graph(m_cf)
        m_cf.set_editor_property("two_sided", bool(is_cloth))
        cf_uv = mel.create_material_expression(m_cf, unreal.MaterialExpressionTextureCoordinate, -640, -80)
        cf_time = make_scalar_param(m_cf, "FlagTime", 0.0, -640, 20)
        cf_wind = make_scalar_param(m_cf, "WindStrength", 0.35, -640, 100)
        cf_wdir = make_vector_param(m_cf, "WindDir", (0.85, 0.52, 0.0, 0.0), -640, 200)
        cf_hdir = make_vector_param(m_cf, "FlagHitDir", (1.0, 0.0, 0.0, 0.0), -640, 340)
        cf_bend = make_scalar_param(m_cf, "FlagHitBendCm", 0.0, -640, 480)
        if is_cloth:
            cf_col = make_custom_node(
                m_cf, -240, -140, unreal.CustomMaterialOutputType.CMOT_FLOAT3,
                ["UV"],
                "float checker = step(0.5, frac(UV.x * 2.0)) * step(0.5, frac((UV.y - 0.80) * 10.0)); return lerp(float3(0.84, 0.06, 0.05), float3(0.95, 0.72, 0.05), checker * 0.65);",
                "CornerFlagClothColor",
            )
            mel.connect_material_expressions(cf_uv, "", cf_col, "UV")
            cf_wpo = make_custom_node(
                m_cf, -240, 180, unreal.CustomMaterialOutputType.CMOT_FLOAT3,
                ["UV", "FlagTime", "Wind", "WindDir", "HitDir", "BendCm"],
                """
                float zNorm = saturate(UV.y);
                float bendFactor = pow(max(zNorm, 1e-4), 1.85);
                float3 poleDisp = HitDir * (BendCm * bendFactor);
                // Slight vertical drop during large cantilever bend so pole length looks conserved
                poleDisp.z -= (BendCm * BendCm) * 0.0028 * bendFactor;
                // Match CornerFlagPoleWPO micro-sway so cloth stays locked to pole at u=0 in wind
                poleDisp += WindDir * (sin(FlagTime * 2.8) * 1.4 * saturate(Wind) * bendFactor);
                float u = saturate(UV.x);
                float flutterAmp = lerp(3.5, 11.5, saturate(Wind)) * pow(max(u, 1e-4), 1.25);
                float wave = sin(FlagTime * lerp(6.0, 13.0, saturate(Wind)) - u * 5.6);
                float3 perp = float3(-WindDir.y, WindDir.x, 0.0);
                float3 clothDisp = WindDir * (u * 5.0 * saturate(Wind)) + perp * (wave * flutterAmp) + float3(0, 0, wave * flutterAmp * 0.25);
                return poleDisp + clothDisp;
                """,
                "CornerFlagClothWPO",
            )
            rgh_v = 0.74
        else:
            cf_col = mel.create_material_expression(m_cf, unreal.MaterialExpressionConstant3Vector, -240, -140)
            cf_col.set_editor_property("constant", unreal.LinearColor(0.92, 0.92, 0.90, 1.0))
            cf_wpo = make_custom_node(
                m_cf, -240, 180, unreal.CustomMaterialOutputType.CMOT_FLOAT3,
                ["UV", "FlagTime", "Wind", "WindDir", "HitDir", "BendCm"],
                """
                float zNorm = saturate(UV.y);
                float bendFactor = pow(max(zNorm, 1e-4), 1.85);
                float3 poleDisp = HitDir * (BendCm * bendFactor);
                poleDisp.z -= (BendCm * BendCm) * 0.0028 * bendFactor;
                // Gentle wind micro-sway at pole top
                poleDisp += WindDir * (sin(FlagTime * 2.8) * 1.4 * saturate(Wind) * bendFactor);
                return poleDisp;
                """,
                "CornerFlagPoleWPO",
            )
            rgh_v = 0.30
        mel.connect_material_expressions(cf_uv, "", cf_wpo, "UV")
        mel.connect_material_expressions(cf_time, "", cf_wpo, "FlagTime")
        mel.connect_material_expressions(cf_wind, "", cf_wpo, "Wind")
        mel.connect_material_expressions(cf_wdir, "RGB", cf_wpo, "WindDir")
        mel.connect_material_expressions(cf_hdir, "RGB", cf_wpo, "HitDir")
        mel.connect_material_expressions(cf_bend, "", cf_wpo, "BendCm")
        cf_rgh = mel.create_material_expression(m_cf, unreal.MaterialExpressionConstant, -240, 20)
        cf_rgh.set_editor_property("r", rgh_v)
        mel.connect_material_property(cf_col, "", unreal.MaterialProperty.MP_BASE_COLOR)
        mel.connect_material_property(cf_rgh, "", unreal.MaterialProperty.MP_ROUGHNESS)
        mel.connect_material_property(cf_wpo, "", unreal.MaterialProperty.MP_WORLD_POSITION_OFFSET)
        m_cf.set_editor_property("used_with_static_lighting", True)
        mel.recompile_material(m_cf)
        unreal.EditorAssetLibrary.save_asset(cf_path)
        return m_cf

    mats["flag_red"] = build_corner_flag_mat("M_Gate3_CornerFlag", is_cloth=True)
    mats["flag_pole"] = build_corner_flag_mat("M_Gate3_CornerFlagPole", is_cloth=False)
    mats["concrete"] = make_solid("M_Gate3_StadiumConcrete", (0.09, 0.10, 0.11), 0.88, 0.0)
    mats["steel"] = make_solid("M_Gate3_StadiumRoof", (0.035, 0.040, 0.048), 0.45, 0.65)
    mats["track"] = make_solid("M_Gate3_SurroundTrack", (0.045, 0.052, 0.058), 0.82, 0.0)
    mats["fascia"] = make_solid("M_Gate3_StadiumFascia", (0.04, 0.10, 0.22), 0.50, 0.1, emissive=120.0)
    mats["flood_emissive"] = make_solid("M_Gate3_FloodlightEmissive", (1.0, 0.98, 0.94), 0.20, 0.0, emissive=3500.0)

    # Phase 3B Match Ball with MatchBallData.IsWinterBall hi-vis swap
    ball_path = f"{MAT_PKG}/M_Gate3_MatchBall"
    m_ball = ensure_clean_asset(ball_path, unreal.Material, unreal.MaterialFactoryNew())
    reset_material_graph(m_ball)
    sb_col = make_tex_sample(m_ball, tex["ball_col"], -420, -180, unreal.MaterialSamplerType.SAMPLERTYPE_COLOR)
    sb_wcol = make_tex_sample(m_ball, tex["ball_winter_col"], -420, 20, unreal.MaterialSamplerType.SAMPLERTYPE_COLOR)
    p_winter = make_scalar_param(m_ball, "IsWinterBall", 0.0, -420, 220)
    ball_lerp = mel.create_material_expression(m_ball, unreal.MaterialExpressionLinearInterpolate, -140, -60)
    mel.connect_material_expressions(sb_col, "RGB", ball_lerp, "A")
    mel.connect_material_expressions(sb_wcol, "RGB", ball_lerp, "B")
    mel.connect_material_expressions(p_winter, "", ball_lerp, "Alpha")
    sb_nrm = make_tex_sample(m_ball, tex["ball_nrm"], -280, 320, unreal.MaterialSamplerType.SAMPLERTYPE_NORMAL)
    cb_rgh = mel.create_material_expression(m_ball, unreal.MaterialExpressionConstant, -280, 500)
    cb_rgh.set_editor_property("r", 0.28)
    mel.connect_material_property(ball_lerp, "", unreal.MaterialProperty.MP_BASE_COLOR)
    mel.connect_material_property(sb_nrm, "RGB", unreal.MaterialProperty.MP_NORMAL)
    mel.connect_material_property(cb_rgh, "", unreal.MaterialProperty.MP_ROUGHNESS)
    mel.recompile_material(m_ball)
    unreal.EditorAssetLibrary.save_asset(ball_path)
    mats["ball"] = m_ball

    # Goal Nets (Translucent, TwoSided, subdivided SM_GoalNetPanel with fwidth() square/hex cord AA, team tint, and impact WPO)
    def make_goal_net_mat(name: str, u_tile: float, v_tile: float) -> unreal.Material:
        net_path = f"{MAT_PKG}/{name}"
        m_net = ensure_clean_asset(net_path, unreal.Material, unreal.MaterialFactoryNew())
        reset_material_graph(m_net)
        m_net.set_editor_property("blend_mode", unreal.BlendMode.BLEND_TRANSLUCENT)
        tlm = getattr(unreal.TranslucencyLightingMode, "TLM_VOLUMETRIC_NON_DIRECTIONAL", None) or getattr(
            unreal.TranslucencyLightingMode, "TLM_VOLUMETRIC_NONDIRECTIONAL", None
        )
        if tlm is not None:
            m_net.set_editor_property("translucency_lighting_mode", tlm)
        m_net.set_editor_property("two_sided", True)
        tc_net = mel.create_material_expression(m_net, unreal.MaterialExpressionTextureCoordinate, -640, 0)
        tc_net.set_editor_property("u_tiling", u_tile)
        tc_net.set_editor_property("v_tiling", v_tile)
        p_cord_w = mel.create_material_expression(m_net, unreal.MaterialExpressionScalarParameter, -640, 120)
        p_cord_w.set_editor_property("parameter_name", "CordWidthUV")
        p_cord_w.set_editor_property("default_value", 0.020)
        p_pattern = mel.create_material_expression(m_net, unreal.MaterialExpressionScalarParameter, -640, 220)
        p_pattern.set_editor_property("parameter_name", "NetPattern")
        p_pattern.set_editor_property("default_value", 0.0)
        net_grid = make_custom_node(
            m_net,
            -300,
            40,
            unreal.CustomMaterialOutputType.CMOT_FLOAT1,
            ["UV", "CordWidthUV", "NetPattern"],
            """
            float halfW = clamp(CordWidthUV, 0.008, 0.08);
            // Square cord netting (default, NetPattern < 0.5)
            float2 pSq = UV;
            float2 fwSq = max(fwidth(pSq), float2(1e-4, 1e-4));
            float2 dSq = abs(frac(pSq) - 0.5);
            float2 halfEffSq = max(float2(halfW, halfW), fwSq * 0.5);
            float2 aaSq = max(fwSq * 0.55, float2(0.003, 0.003));
            float covX = (1.0 - smoothstep(max(halfEffSq.x - aaSq.x, 0.0), halfEffSq.x + aaSq.x, dSq.x))
                       * clamp(pow(saturate((2.0 * halfW) / max(fwSq.x, 2.0 * halfW)), 0.72), 0.16, 1.0);
            float covY = (1.0 - smoothstep(max(halfEffSq.y - aaSq.y, 0.0), halfEffSq.y + aaSq.y, dSq.y))
                       * clamp(pow(saturate((2.0 * halfW) / max(fwSq.y, 2.0 * halfW)), 0.72), 0.16, 1.0);
            float sqCov = saturate(max(covX, covY));

            // Hexagonal cord netting (NetPattern >= 0.5)
            float2 pHex = UV * float2(1.0, 1.15470054);
            float fwH = max(max(fwidth(pHex.x), fwidth(pHex.y)), 1e-4);
            float2 rHex = float2(1.0, 1.7320508);
            float2 hHex = rHex * 0.5;
            float2 aHex = (pHex - rHex * floor(pHex / rHex)) - hHex;
            float2 bHex = ((pHex + hHex) - rHex * floor((pHex + hHex) / rHex)) - hHex;
            float2 gv = (dot(aHex, aHex) < dot(bHex, bHex)) ? aHex : bHex;
            float edgeDist = 0.5 - max(abs(gv.x), dot(abs(gv), float2(0.5, 0.8660254)));
            float halfEffH = max(halfW, fwH * 0.5);
            float aaH = max(fwH * 0.55, 0.003);
            float hexCov = (1.0 - smoothstep(max(halfEffH - aaH, 0.0), halfEffH + aaH, edgeDist))
                         * clamp(pow(saturate((2.0 * halfW) / max(fwH, 2.0 * halfW)), 0.72), 0.16, 1.0);

            return saturate(((NetPattern < 0.5) ? sqCov : hexCov) * 0.94);
            """,
            "GoalNetGrid",
        )
        mel.connect_material_expressions(tc_net, "", net_grid, "UV")
        mel.connect_material_expressions(p_cord_w, "", net_grid, "CordWidthUV")
        mel.connect_material_expressions(p_pattern, "", net_grid, "NetPattern")

        p_net_col = mel.create_material_expression(m_net, unreal.MaterialExpressionVectorParameter, -640, -260)
        p_net_col.set_editor_property("parameter_name", "NetColor")
        p_net_col.set_editor_property("default_value", unreal.LinearColor(0.93, 0.93, 0.92, 1.0))
        p_team_col = mel.create_material_expression(m_net, unreal.MaterialExpressionVectorParameter, -640, -140)
        p_team_col.set_editor_property("parameter_name", "TeamNetColor")
        p_team_col.set_editor_property("default_value", unreal.LinearColor(0.93, 0.93, 0.92, 1.0))
        p_tint_str = mel.create_material_expression(m_net, unreal.MaterialExpressionScalarParameter, -640, -40)
        p_tint_str.set_editor_property("parameter_name", "TeamNetTintStrength")
        p_tint_str.set_editor_property("default_value", 0.0)
        lerp_col = mel.create_material_expression(m_net, unreal.MaterialExpressionLinearInterpolate, -300, -160)
        mel.connect_material_expressions(p_net_col, "RGB", lerp_col, "A")
        mel.connect_material_expressions(p_team_col, "RGB", lerp_col, "B")
        mel.connect_material_expressions(p_tint_str, "", lerp_col, "Alpha")

        cn_rgh = mel.create_material_expression(m_net, unreal.MaterialExpressionConstant, -300, 180)
        cn_rgh.set_editor_property("r", 0.78)
        mel.connect_material_property(lerp_col, "", unreal.MaterialProperty.MP_BASE_COLOR)
        mel.connect_material_property(net_grid, "", unreal.MaterialProperty.MP_OPACITY)
        mel.connect_material_property(cn_rgh, "", unreal.MaterialProperty.MP_ROUGHNESS)

        wp_net = mel.create_material_expression(m_net, unreal.MaterialExpressionWorldPosition, -640, 340)
        p_imp_pos = mel.create_material_expression(m_net, unreal.MaterialExpressionVectorParameter, -640, 460)
        p_imp_pos.set_editor_property("parameter_name", "NetImpactPos")
        p_imp_pos.set_editor_property("default_value", unreal.LinearColor(0.0, 0.0, 0.0, 0.0))
        p_imp_dir = mel.create_material_expression(m_net, unreal.MaterialExpressionVectorParameter, -640, 640)
        p_imp_dir.set_editor_property("parameter_name", "NetImpactDir")
        p_imp_dir.set_editor_property("default_value", unreal.LinearColor(0.0, 0.0, 0.0, 0.0))
        p_imp_str = mel.create_material_expression(m_net, unreal.MaterialExpressionScalarParameter, -640, 820)
        p_imp_str.set_editor_property("parameter_name", "NetImpactStrength")
        p_imp_str.set_editor_property("default_value", 0.0)
        p_imp_phase = mel.create_material_expression(m_net, unreal.MaterialExpressionScalarParameter, -640, 940)
        p_imp_phase.set_editor_property("parameter_name", "NetImpactPhase")
        p_imp_phase.set_editor_property("default_value", 0.0)

        wpo_node = make_custom_node(
            m_net,
            -180,
            460,
            unreal.CustomMaterialOutputType.CMOT_FLOAT3,
            ["WorldPos", "ImpactPos", "ImpactDir", "Strength", "Phase"],
            """
            float pinFront = saturate((abs(WorldPos.x) - 5255.0) / 25.0);
            float pinGround = saturate(WorldPos.z / 20.0);
            float pinBackTop = saturate(length(float2(abs(WorldPos.x) - 5440.0, WorldPos.z - 244.0)) / 22.0);
            float pinSideTop = saturate(length(float2(abs(WorldPos.y) - 366.0, WorldPos.z - 244.0)) / 22.0);
            float pinBackPost = saturate(length(float2(abs(WorldPos.x) - 5440.0, abs(WorldPos.y) - 366.0)) / 22.0);
            float edgePin = pinFront * pinGround * pinBackTop * pinSideTop * pinBackPost;
            float dist = length(WorldPos - ImpactPos.xyz);
            float falloff = exp(-(dist * dist) / (95.0 * 95.0));
            float wave = 0.70 + 0.30 * cos(dist * 0.08 - Phase);
            return ImpactDir.xyz * (Strength * edgePin * falloff * wave);
            """,
            "GoalNetImpactWPO",
        )
        mel.connect_material_expressions(wp_net, "", wpo_node, "WorldPos")
        mel.connect_material_expressions(p_imp_pos, "", wpo_node, "ImpactPos")
        mel.connect_material_expressions(p_imp_dir, "", wpo_node, "ImpactDir")
        mel.connect_material_expressions(p_imp_str, "", wpo_node, "Strength")
        mel.connect_material_expressions(p_imp_phase, "", wpo_node, "Phase")
        mel.connect_material_property(wpo_node, "", unreal.MaterialProperty.MP_WORLD_POSITION_OFFSET)

        mel.recompile_material(m_net)
        unreal.EditorAssetLibrary.save_asset(net_path)
        return m_net

    mats["net_top"] = make_goal_net_mat("M_Gate3_GoalNet_Top", 16.0, 61.0)
    mats["net_back"] = make_goal_net_mat("M_Gate3_GoalNet_Back", 20.0, 61.0)
    mats["net_side"] = make_goal_net_mat("M_Gate3_GoalNet_Side", 16.0, 20.0)

    # Stadium Crowd (low physical-scale fill so roofed tiers stay legible without glowing at Night)
    crowd_path = f"{MAT_PKG}/M_Gate3_StadiumCrowd"
    m_crowd = ensure_clean_asset(crowd_path, unreal.Material, unreal.MaterialFactoryNew())
    reset_material_graph(m_crowd)
    tc_cr = mel.create_material_expression(m_crowd, unreal.MaterialExpressionTextureCoordinate, -540, 0)
    tc_cr.set_editor_property("u_tiling", 5.0)
    tc_cr.set_editor_property("v_tiling", 2.0)
    sc_col = make_tex_sample(m_crowd, tex["crowd_col"], -280, -80, unreal.MaterialSamplerType.SAMPLERTYPE_COLOR, tc_cr)
    sc_rgh = make_tex_sample(m_crowd, tex["crowd_rgh"], -280, 120, unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR, tc_cr)
    mul_cr_em = mel.create_material_expression(m_crowd, unreal.MaterialExpressionMultiply, -60, 20)
    mul_cr_em.set_editor_property("const_b", 0.5)
    mel.connect_material_expressions(sc_col, "RGB", mul_cr_em, "A")
    mel.connect_material_property(sc_col, "RGB", unreal.MaterialProperty.MP_BASE_COLOR)
    mel.connect_material_property(sc_rgh, "R", unreal.MaterialProperty.MP_ROUGHNESS)
    mel.connect_material_property(mul_cr_em, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)
    m_crowd.set_editor_property("used_with_static_lighting", True)
    mel.recompile_material(m_crowd)
    unreal.EditorAssetLibrary.save_asset(crowd_path)
    mats["crowd"] = m_crowd

    # LED Adboard (calibrated for physical EV100 exposure)
    ad_path = f"{MAT_PKG}/M_Gate3_Adboard"
    m_ad = ensure_clean_asset(ad_path, unreal.Material, unreal.MaterialFactoryNew())
    reset_material_graph(m_ad)
    sa_col = make_tex_sample(m_ad, tex["adboard_col"], -320, -60, unreal.MaterialSamplerType.SAMPLERTYPE_COLOR)
    mul_em = mel.create_material_expression(m_ad, unreal.MaterialExpressionMultiply, -80, 80)
    mul_em.set_editor_property("const_b", 80.0)
    mel.connect_material_expressions(sa_col, "RGB", mul_em, "A")
    ca_rgh = mel.create_material_expression(m_ad, unreal.MaterialExpressionConstant, -80, 200)
    ca_rgh.set_editor_property("r", 0.42)
    mel.connect_material_property(sa_col, "RGB", unreal.MaterialProperty.MP_BASE_COLOR)
    mel.connect_material_property(mul_em, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)
    mel.connect_material_property(ca_rgh, "", unreal.MaterialProperty.MP_ROUGHNESS)
    mel.recompile_material(m_ad)
    unreal.EditorAssetLibrary.save_asset(ad_path)
    mats["adboard"] = m_ad

    mats["led_perimeter"] = build_led_perimeter_material(tex)

    # Phase 3B: Dynamic Stadium Jumbotron / Scoreboard Screen Material
    jb_path = f"{MAT_PKG}/M_Gate3_Jumbotron"
    m_jb = ensure_clean_asset(jb_path, unreal.Material, unreal.MaterialFactoryNew())
    reset_material_graph(m_jb)
    m_jb.set_editor_property("two_sided", True)
    jb_tex = mel.create_material_expression(m_jb, unreal.MaterialExpressionTextureSampleParameter2D, -640, 20)
    jb_tex.set_editor_property("parameter_name", "ScoreboardTex")
    jb_tex.set_editor_property("texture", tex["adboard_col"])
    jb_tex.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_COLOR)
    jb_tex.set_editor_property("sampler_source", _shared_wrap_sampler_mode())
    jb_scale = make_scalar_param(m_jb, "ScreenEmissiveScale", 75.0, -640, 240)

    jb_em = make_custom_node(
        m_jb, -220, 40, unreal.CustomMaterialOutputType.CMOT_FLOAT3,
        ["TexRGB", "EmScale"],
        "return max(TexRGB * EmScale, 0.0);",
        "JumbotronEmissive",
    )
    mel.connect_material_expressions(jb_tex, "RGB", jb_em, "TexRGB")
    mel.connect_material_expressions(jb_scale, "", jb_em, "EmScale")

    jb_bc = mel.create_material_expression(m_jb, unreal.MaterialExpressionConstant3Vector, -220, -140)
    jb_bc.set_editor_property("constant", unreal.LinearColor(0.015, 0.018, 0.022, 1.0))
    jb_rgh = mel.create_material_expression(m_jb, unreal.MaterialExpressionConstant, -220, -20)
    jb_rgh.set_editor_property("r", 0.65)  # LED faces are matt; 0.30 mirrored the sky across the board by day
    mel.connect_material_property(jb_bc, "", unreal.MaterialProperty.MP_BASE_COLOR)
    mel.connect_material_property(jb_rgh, "", unreal.MaterialProperty.MP_ROUGHNESS)
    mel.connect_material_property(jb_em, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)
    m_jb.set_editor_property("used_with_static_lighting", True)
    mel.recompile_material(m_jb)
    unreal.EditorAssetLibrary.save_asset(jb_path)
    mats["jumbotron"] = m_jb

    return mats


def spawn_mesh_actor(
    actor_sub: unreal.EditorActorSubsystem,
    mesh: unreal.StaticMesh,
    mat: unreal.MaterialInterface,
    label: str,
    loc: tuple[float, float, float],
    rot: tuple[float, float, float],
    scale_cm: tuple[float, float, float],
    parent: unreal.Actor | None = None,
    cast_shadow: bool = True,
    base_unit_cm: float = 100.0,
) -> unreal.StaticMeshActor:
    act = actor_sub.spawn_actor_from_class(
        unreal.StaticMeshActor,
        unreal.Vector(loc[0], loc[1], loc[2]),
        unreal.Rotator(rot[0], rot[1], rot[2]),
    )
    act.set_actor_label(label)
    smc = act.static_mesh_component
    smc.set_static_mesh(mesh)
    smc.set_material(0, mat)
    smc.set_cast_shadow(cast_shadow)
    smc.set_collision_enabled(unreal.CollisionEnabled.NO_COLLISION)
    act.set_actor_scale3d(unreal.Vector(scale_cm[0] / base_unit_cm, scale_cm[1] / base_unit_cm, scale_cm[2] / base_unit_cm))
    if parent is not None:
        act.attach_to_actor(parent, unreal.Name(), unreal.AttachmentRule.KEEP_WORLD, unreal.AttachmentRule.KEEP_WORLD, unreal.AttachmentRule.KEEP_WORLD, False)
    return act


def build_goals_and_flags(actor_sub: unreal.EditorActorSubsystem, mats: dict) -> unreal.Actor:
    cyl_mesh = unreal.EditorAssetLibrary.load_asset("/Engine/BasicShapes/Cylinder")
    net_mesh = import_goal_net_mesh()
    cube_mesh = unreal.EditorAssetLibrary.load_asset("/Engine/BasicShapes/Cube")

    goals_root = actor_sub.spawn_actor_from_class(unreal.StaticMeshActor, unreal.Vector(0, 0, 0), unreal.Rotator(0, 0, 0))
    goals_root.set_actor_label("GoalsRoot")
    goals_root.static_mesh_component.set_cast_shadow(False)
    goals_root.static_mesh_component.set_collision_enabled(unreal.CollisionEnabled.NO_COLLISION)

    half_x, half_y = 5250.0, 3400.0
    post_dia = 12.0
    depth = 190.0

    for sign, tag in ((-1.0, "W"), (1.0, "E")):
        gx = sign * half_x
        bx = gx + sign * depth
        # Upright goalposts (cylinder height = 100 cm at scale 1)
        spawn_mesh_actor(actor_sub, cyl_mesh, mats["goal_post"], f"Goal_PostN_{tag}", (gx, 366.0, 122.0), (0, 0, 0), (post_dia, post_dia, 244.0), goals_root, True)
        spawn_mesh_actor(actor_sub, cyl_mesh, mats["goal_post"], f"Goal_PostS_{tag}", (gx, -366.0, 122.0), (0, 0, 0), (post_dia, post_dia, 244.0), goals_root, True)
        # Crossbar (rotated 90 deg Roll so Z-cylinder lies along Y)
        spawn_mesh_actor(actor_sub, cyl_mesh, mats["goal_post"], f"Goal_Crossbar_{tag}", (gx, 0.0, 244.0), (90.0, 0.0, 0.0), (post_dia, post_dia, 744.0), goals_root, True)

        # Rear support stanchions, side ground bars & angled tension struts (level 244 cm box-frame goal)
        spawn_mesh_actor(actor_sub, cyl_mesh, mats["goal_post"], f"Goal_BackN_{tag}", (bx, 366.0, 122.0), (0, 0, 0), (6.5, 6.5, 244.0), goals_root, True)
        spawn_mesh_actor(actor_sub, cyl_mesh, mats["goal_post"], f"Goal_BackS_{tag}", (bx, -366.0, 122.0), (0, 0, 0), (6.5, 6.5, 244.0), goals_root, True)
        spawn_mesh_actor(actor_sub, cyl_mesh, mats["goal_post"], f"Goal_BackTop_{tag}", (bx, 0.0, 244.0), (90.0, 0.0, 0.0), (6.5, 6.5, 738.0), goals_root, True)
        spawn_mesh_actor(actor_sub, cyl_mesh, mats["goal_post"], f"Goal_BackGround_{tag}", (bx, 0.0, 3.5), (90.0, 0.0, 0.0), (6.5, 6.5, 738.0), goals_root, True)
        spawn_mesh_actor(actor_sub, cyl_mesh, mats["goal_post"], f"Goal_SideTopN_{tag}", ((gx + bx) * 0.5, 366.0, 244.0), (0.0, 90.0, 0.0), (6.5, 6.5, depth), goals_root, True)
        spawn_mesh_actor(actor_sub, cyl_mesh, mats["goal_post"], f"Goal_SideTopS_{tag}", ((gx + bx) * 0.5, -366.0, 244.0), (0.0, 90.0, 0.0), (6.5, 6.5, depth), goals_root, True)
        spawn_mesh_actor(actor_sub, cyl_mesh, mats["goal_post"], f"Goal_SideGroundN_{tag}", ((gx + bx) * 0.5, 366.0, 3.5), (0.0, 90.0, 0.0), (6.5, 6.5, depth), goals_root, True)
        spawn_mesh_actor(actor_sub, cyl_mesh, mats["goal_post"], f"Goal_SideGroundS_{tag}", ((gx + bx) * 0.5, -366.0, 3.5), (0.0, 90.0, 0.0), (6.5, 6.5, depth), goals_root, True)

        # Angled rear tension stanchion struts behind the goal box
        strut_dx = -sign * 52.0
        strut_dz = 240.0
        strut_len = math.hypot(strut_dx, strut_dz)
        strut_rot = unreal.MathLibrary.make_rot_from_z(unreal.Vector(strut_dx, 0.0, strut_dz))
        for sy_tag, sy_val in (("N", 366.0), ("S", -366.0)):
            spawn_mesh_actor(
                actor_sub,
                cyl_mesh,
                mats["goal_post"],
                f"Goal_RearStrut{sy_tag}_{tag}",
                (bx + sign * 26.0, sy_val, 124.0),
                (strut_rot.roll, strut_rot.pitch, strut_rot.yaw),
                (5.5, 5.5, strut_len),
                goals_root,
                True,
            )
            spawn_mesh_actor(
                actor_sub,
                cyl_mesh,
                mats["goal_post"],
                f"Goal_RearAnchor{sy_tag}_{tag}",
                (bx + sign * 52.0, sy_val, 4.0),
                (0.0, 0.0, 0.0),
                (14.0, 14.0, 8.0),
                goals_root,
                True,
            )

        # Thin fwidth()-AA net panels (subdivided SM_GoalNetPanel 100x100 XY, normal +Z)
        for n_act in (
            spawn_mesh_actor(actor_sub, net_mesh, mats["net_top"], f"Goal_NetTop_{tag}", ((gx + bx) * 0.5, 0.0, 244.0), (0.0, 0.0, 0.0), (depth, 732.0, 100.0), goals_root, False),
            spawn_mesh_actor(actor_sub, net_mesh, mats["net_back"], f"Goal_NetBack_{tag}", (bx, 0.0, 122.0), (0.0, 90.0, 0.0), (244.0, 732.0, 100.0), goals_root, False),
            spawn_mesh_actor(actor_sub, net_mesh, mats["net_side"], f"Goal_NetSideN_{tag}", ((gx + bx) * 0.5, 366.0, 122.0), (90.0, 0.0, 0.0), (depth, 244.0, 100.0), goals_root, False),
            spawn_mesh_actor(actor_sub, net_mesh, mats["net_side"], f"Goal_NetSideS_{tag}", ((gx + bx) * 0.5, -366.0, 122.0), (90.0, 0.0, 0.0), (depth, 244.0, 100.0), goals_root, False),
        ):
            n_act.static_mesh_component.set_translucent_sort_priority(5)
            n_act.static_mesh_component.set_editor_property("disallow_nanite", True)

    # 4 flexible subdivided corner flags (pole + cloth share exact ground-socket pivot Z=0 for unified cantilever bend!)
    cf_pole_mesh = import_generated_static_mesh("SM_CornerFlagPole.obj", "SM_CornerFlagPole")
    cf_cloth_mesh = import_generated_static_mesh("SM_CornerFlagCloth.obj", "SM_CornerFlagCloth")
    for sx, sy, tag in ((-1, -1, "SW"), (-1, 1, "NW"), (1, -1, "SE"), (1, 1, "NE")):
        fx, fy = sx * half_x, sy * half_y
        flag_yaw = 180.0 if sx < 0 else 0.0
        spawn_mesh_actor(actor_sub, cf_pole_mesh, mats["flag_pole"], f"CornerFlag_Pole_{tag}", (fx, fy, 0.0), (0, 0, flag_yaw), (100.0, 100.0, 100.0), goals_root, True)
        spawn_mesh_actor(actor_sub, cf_cloth_mesh, mats["flag_red"], f"CornerFlag_Cloth_{tag}", (fx, fy, 0.0), (0, 0, flag_yaw), (100.0, 100.0, 100.0), goals_root, False)

    return goals_root


def build_default_stadium(actor_sub: unreal.EditorActorSubsystem, mats: dict) -> unreal.Actor:
    cube_mesh = unreal.EditorAssetLibrary.load_asset("/Engine/BasicShapes/Cube")
    plane_mesh = unreal.EditorAssetLibrary.load_asset("/Engine/BasicShapes/Plane")

    stadium_root = actor_sub.spawn_actor_from_class(unreal.StaticMeshActor, unreal.Vector(0, 0, 0), unreal.Rotator(0, 0, 0))
    stadium_root.set_actor_label("DefaultStadiumRoot")
    stadium_root.static_mesh_component.set_cast_shadow(False)
    stadium_root.static_mesh_component.set_collision_enabled(unreal.CollisionEnabled.NO_COLLISION)

    # Dark surround apron outside grass plane (150m x 106m grass sits at Z=0; track base at Z=-2)
    spawn_mesh_actor(actor_sub, plane_mesh, mats["track"], "Stadium_SurroundApron", (0, 0, -2.5), (0, 0, 0), (19000.0, 15000.0, 100.0), stadium_root, False)

    # Perimeter LED adboards (100 cm tall, 12m chunks so banner UV reads crisply)
    for xi in range(-4, 5):
        cx = xi * 1200.0
        # North adboard (break gap around center tunnel/dugouts? Keep continuous clean line)
        spawn_mesh_actor(actor_sub, cube_mesh, mats["adboard"], f"Adboard_N_{xi+4}", (cx, 3760.0, 50.0), (0, 0, 0), (1180.0, 16.0, 100.0), stadium_root, True)
        spawn_mesh_actor(actor_sub, cube_mesh, mats["adboard"], f"Adboard_S_{xi+4}", (cx, -3760.0, 50.0), (0, 0, 180.0), (1180.0, 16.0, 100.0), stadium_root, True)
    for yi in range(-3, 4):
        cy = yi * 1050.0
        spawn_mesh_actor(actor_sub, cube_mesh, mats["adboard"], f"Adboard_W_{yi+3}", (-5620.0, cy, 50.0), (0, 0, 90.0), (1030.0, 16.0, 100.0), stadium_root, True)
        spawn_mesh_actor(actor_sub, cube_mesh, mats["adboard"], f"Adboard_E_{yi+3}", (5620.0, cy, 50.0), (0, 0, -90.0), (1030.0, 16.0, 100.0), stadium_root, True)

    # Two team dugouts on far touchline
    for sign, tag in ((-1.0, "Home"), (1.0, "Away")):
        dx = sign * 980.0
        spawn_mesh_actor(actor_sub, cube_mesh, mats["steel"], f"Dugout_Back_{tag}", (dx, 3980.0, 105.0), (0, 0, 0), (640.0, 14.0, 210.0), stadium_root, True)
        spawn_mesh_actor(actor_sub, cube_mesh, mats["steel"], f"Dugout_Roof_{tag}", (dx, 3915.0, 212.0), (0, 0, 0), (640.0, 145.0, 12.0), stadium_root, True)
        spawn_mesh_actor(actor_sub, cube_mesh, mats["concrete"], f"Dugout_Bench_{tag}", (dx, 3930.0, 45.0), (0, 0, 0), (600.0, 55.0, 45.0), stadium_root, True)

    # North Stand (main camera-facing background stand: raked lower crowd, LED ribbon, upper crowd, steel canopy)
    spawn_mesh_actor(actor_sub, cube_mesh, mats["concrete"], "StandN_Wall", (0, 4120.0, 75.0), (0, 0, 0), (12400.0, 80.0, 150.0), stadium_root, True)
    spawn_mesh_actor(actor_sub, cube_mesh, mats["crowd"], "StandN_LowerTier", (0, 4880.0, 430.0), (-21.0, 0, 0), (12400.0, 1650.0, 60.0), stadium_root, True)
    spawn_mesh_actor(actor_sub, cube_mesh, mats["fascia"], "StandN_Fascia", (0, 5620.0, 830.0), (0, 0, 0), (12400.0, 90.0, 140.0), stadium_root, True)
    spawn_mesh_actor(actor_sub, cube_mesh, mats["crowd"], "StandN_UpperTier", (0, 6460.0, 1340.0), (-28.0, 0, 0), (12400.0, 1950.0, 60.0), stadium_root, True)
    spawn_mesh_actor(actor_sub, cube_mesh, mats["concrete"], "StandN_BackWall", (0, 7380.0, 1250.0), (0, 0, 0), (12600.0, 140.0, 2500.0), stadium_root, True)
    spawn_mesh_actor(actor_sub, cube_mesh, mats["steel"], "StandN_Roof", (0, 5950.0, 2360.0), (6.0, 0, 0), (12600.0, 3100.0, 80.0), stadium_root, True)

    # East & West Goal-End Stands
    for sign, tag in ((-1.0, "W"), (1.0, "E")):
        yaw = 90.0 if sign < 0 else -90.0
        spawn_mesh_actor(actor_sub, cube_mesh, mats["concrete"], f"Stand{tag}_Wall", (sign * 5900.0, 0, 75.0), (0, 0, yaw), (8600.0, 80.0, 150.0), stadium_root, True)
        spawn_mesh_actor(actor_sub, cube_mesh, mats["crowd"], f"Stand{tag}_LowerTier", (sign * 6650.0, 0, 430.0), (0, sign * 21.0, 0), (1650.0, 8600.0, 60.0), stadium_root, True)
        spawn_mesh_actor(actor_sub, cube_mesh, mats["fascia"], f"Stand{tag}_Fascia", (sign * 7400.0, 0, 830.0), (0, 0, yaw), (8600.0, 90.0, 140.0), stadium_root, True)
        spawn_mesh_actor(actor_sub, cube_mesh, mats["crowd"], f"Stand{tag}_UpperTier", (sign * 8220.0, 0, 1340.0), (0, sign * 28.0, 0), (1950.0, 8600.0, 60.0), stadium_root, True)
        spawn_mesh_actor(actor_sub, cube_mesh, mats["concrete"], f"Stand{tag}_BackWall", (sign * 9120.0, 0, 1250.0), (0, 0, yaw), (8800.0, 140.0, 2500.0), stadium_root, True)
        spawn_mesh_actor(actor_sub, cube_mesh, mats["steel"], f"Stand{tag}_Roof", (sign * 7750.0, 0, 2360.0), (0, sign * -6.0, 0), (3100.0, 8800.0, 80.0), stadium_root, True)

    # Corner blocks connecting stands cleanly (South stand intentionally omitted so FM27 South-side live cameras stay unobstructed)
    for sx, sy, tag in ((-1, 1, "NW"), (1, 1, "NE"), (-1, -1, "SW"), (1, -1, "SE")):
        spawn_mesh_actor(actor_sub, cube_mesh, mats["concrete"], f"CornerTower_{tag}", (sx * 7600.0, sy * 5700.0, 1100.0), (0, 0, 0), (3200.0, 3200.0, 2200.0), stadium_root, True)

    # 4 Corner Floodlight Towers
    for idx, (sx, sy) in enumerate(((-1, -1), (1, -1), (-1, 1), (1, 1))):
        tx, ty = sx * 7200.0, sy * 5200.0
        spawn_mesh_actor(actor_sub, cube_mesh, mats["steel"], f"FloodTower_Pylon_{idx}", (tx, ty, 1950.0), (0, 0, 0), (160.0, 160.0, 3900.0), stadium_root, True)
        yaw = math.degrees(math.atan2(-ty, -tx))
        spawn_mesh_actor(actor_sub, cube_mesh, mats["flood_emissive"], f"FloodTower_Bank_{idx}", (tx * 0.96, ty * 0.96, 3780.0), (0.0, -28.0, yaw), (45.0, 460.0, 220.0), stadium_root, False)

    return stadium_root


def build_lighting_and_postprocess(
    actor_sub: unreal.EditorActorSubsystem,
    ies_profile: unreal.TextureLightProfile,
) -> None:
    sun = actor_sub.spawn_actor_from_class(unreal.DirectionalLight, unreal.Vector(0, 0, 3500), unreal.Rotator(0, -46, 32))
    sun.set_actor_label("Light_StadiumKey")
    sc = sun.light_component
    sc.set_editor_property("mobility", unreal.ComponentMobility.MOVABLE)
    sc.set_editor_property("atmosphere_sun_light", True)
    sc.set_editor_property("atmosphere_sun_light_index", 0)
    sc.set_editor_property("intensity", 95000.0)
    sc.set_editor_property("use_temperature", True)
    sc.set_editor_property("temperature", 5750.0)
    sc.set_editor_property("light_source_angle", 0.85)
    sc.set_editor_property("cast_shadows", True)
    sc.set_editor_property("dynamic_shadow_distance_movable_light", 15000.0)
    sc.set_editor_property("dynamic_shadow_cascades", 4)
    sc.set_editor_property("cascade_distribution_exponent", 2.8)
    sc.set_editor_property("shadow_bias", 0.22)
    sc.set_editor_property("shadow_slope_bias", 0.32)
    sc.set_editor_property("contact_shadow_length", 0.025)

    sky = actor_sub.spawn_actor_from_class(unreal.SkyLight, unreal.Vector(0, 0, 2500), unreal.Rotator(0, 0, 0))
    sky.set_actor_label("Light_StadiumSkyFill")
    slc = sky.light_component
    slc.set_editor_property("mobility", unreal.ComponentMobility.MOVABLE)
    slc.set_editor_property("cast_shadows", False)
    slc.set_editor_property("lower_hemisphere_is_black", False)
    slc.set_editor_property("real_time_capture", False)
    slc.set_editor_property("source_type", unreal.SkyLightSourceType.SLS_CAPTURED_SCENE)
    slc.set_editor_property("intensity", 1.75)
    slc.set_editor_property("light_color", unreal.Color(232, 240, 255, 255))

    atmo = actor_sub.spawn_actor_from_class(unreal.SkyAtmosphere, unreal.Vector(0, 0, 0), unreal.Rotator(0, 0, 0))
    atmo.set_actor_label("Env_SkyAtmosphere")

    cloud_cls = getattr(unreal, "VolumetricCloud", None)
    if cloud_cls is not None:
        cloud = actor_sub.spawn_actor_from_class(cloud_cls, unreal.Vector(0, 0, 0), unreal.Rotator(0, 0, 0))
        cloud.set_actor_label("Env_VolumetricCloud")
        cc = cloud.get_component_by_class(unreal.VolumetricCloudComponent)
        if cc is not None:
            cloud_mat = unreal.EditorAssetLibrary.load_asset(
                "/Engine/EngineSky/VolumetricClouds/m_SimpleVolumetricCloud_Inst"
            )
            if cloud_mat is not None:
                cc.set_editor_property("material", cloud_mat)
            cc.set_editor_property("layer_bottom_altitude", 3.5)
            cc.set_editor_property("layer_height", 5.0)
            cc.set_editor_property("tracing_max_distance", 50.0)

    fog = actor_sub.spawn_actor_from_class(unreal.ExponentialHeightFog, unreal.Vector(0, 0, 0), unreal.Rotator(0, 0, 0))
    fog.set_actor_label("Env_HeightFog")
    fog.component.set_editor_property("fog_density", 0.0020)
    fog.component.set_editor_property("start_distance", 4500.0)

    target_midfield = unreal.Vector(0.0, 0.0, 0.0)
    for idx, (fx, fy) in enumerate(((-5000.0, -3500.0), (5000.0, -3500.0), (-5000.0, 3500.0), (5000.0, 3500.0))):
        loc = unreal.Vector(fx, fy, 2950.0)
        aim_rot = unreal.MathLibrary.find_look_at_rotation(loc, target_midfield)
        fl = actor_sub.spawn_actor_from_class(unreal.SpotLight, loc, aim_rot)
        fl.set_actor_label(f"Light_FloodTower_{idx}")
        flc = fl.spot_light_component
        flc.set_editor_property("mobility", unreal.ComponentMobility.MOVABLE)
        flc.set_editor_property("intensity_units", unreal.LightUnits.CANDELAS)
        flc.set_editor_property("inner_cone_angle", 20.0)
        flc.set_editor_property("outer_cone_angle", 58.0)
        flc.set_editor_property("attenuation_radius", 18500.0)
        flc.set_editor_property("source_radius", 250.0)
        flc.set_editor_property("ies_texture", ies_profile)
        flc.set_editor_property("use_ies_brightness", False)
        flc.set_editor_property("specular_scale", 0.55)
        flc.set_editor_property("intensity", 0.0)
        flc.set_editor_property("cast_shadows", False)
        flc.set_editor_property("allow_mega_lights", True)
        flc.set_editor_property("shadow_resolution_scale", 1.0)
        flc.set_editor_property("shadow_bias", 0.08)
        flc.set_editor_property("shadow_slope_bias", 0.16)
        flc.set_editor_property("contact_shadow_length", 0.025)
        flc.set_editor_property("light_color", unreal.Color(246, 250, 255, 255))

    for idx, (cx, cy) in enumerate(((0.0, -5200.0), (0.0, 5200.0), (-6800.0, 0.0), (6800.0, 0.0))):
        cl = actor_sub.spawn_actor_from_class(unreal.PointLight, unreal.Vector(cx, cy, 2200.0), unreal.Rotator(0.0, 0.0, 0.0))
        cl.set_actor_label(f"Light_StandCanopy_{idx}")
        clc = cl.point_light_component
        clc.set_editor_property("mobility", unreal.ComponentMobility.MOVABLE)
        clc.set_editor_property("intensity_units", unreal.LightUnits.CANDELAS)
        clc.set_editor_property("attenuation_radius", 11000.0)
        clc.set_editor_property("source_radius", 150.0)
        clc.set_editor_property("specular_scale", 0.20)
        clc.set_editor_property("light_color", unreal.Color(244, 248, 255, 255))
        clc.set_editor_property("intensity", 0.0)
        clc.set_editor_property("cast_shadows", False)
        clc.set_editor_property("allow_mega_lights", True)

    refl = actor_sub.spawn_actor_from_class(unreal.SphereReflectionCapture, unreal.Vector(0.0, 0.0, 1200.0), unreal.Rotator(0.0, 0.0, 0.0))
    refl.set_actor_label("Env_PitchReflectionCapture")
    refl.capture_component.set_editor_property("influence_radius", 15000.0)
    refl.capture_component.set_editor_property("runtime_capture", True)

    ppv = actor_sub.spawn_actor_from_class(unreal.PostProcessVolume, unreal.Vector(0, 0, 500), unreal.Rotator(0, 0, 0))
    ppv.set_actor_label("PostProcess_BroadcastTV")
    ppv.set_editor_property("unbound", True)
    s = ppv.get_editor_property("settings")
    s.set_editor_property("override_dynamic_global_illumination_method", True)
    s.set_editor_property("dynamic_global_illumination_method", unreal.DynamicGlobalIlluminationMethod.LUMEN)
    s.set_editor_property("override_reflection_method", True)
    s.set_editor_property("reflection_method", unreal.ReflectionMethod.LUMEN)
    s.set_editor_property("override_lumen_scene_lighting_quality", True)
    s.set_editor_property("lumen_scene_lighting_quality", 2.0)
    s.set_editor_property("override_lumen_final_gather_quality", True)
    s.set_editor_property("lumen_final_gather_quality", 2.0)
    s.set_editor_property("override_lumen_reflection_quality", True)
    s.set_editor_property("lumen_reflection_quality", 2.0)
    if hasattr(unreal, "LumenRayLightingModeOverride"):
        s.set_editor_property("override_lumen_ray_lighting_mode", True)
        s.set_editor_property("lumen_ray_lighting_mode", unreal.LumenRayLightingModeOverride.HIT_LIGHTING)
    s.set_editor_property("override_b_mega_lights", True)
    s.set_editor_property("mega_lights", True)
    s.set_editor_property("override_auto_exposure_method", True)
    s.set_editor_property("auto_exposure_method", unreal.AutoExposureMethod.AEM_MANUAL)
    s.set_editor_property("override_auto_exposure_apply_physical_camera_exposure", True)
    s.set_editor_property("auto_exposure_apply_physical_camera_exposure", False)
    s.set_editor_property("override_auto_exposure_bias", True)
    s.set_editor_property("auto_exposure_bias", -13.6)
    s.set_editor_property("override_film_slope", True)
    s.set_editor_property("film_slope", 0.86)
    s.set_editor_property("override_film_toe", True)
    s.set_editor_property("film_toe", 0.52)
    s.set_editor_property("override_film_shoulder", True)
    s.set_editor_property("film_shoulder", 0.34)
    s.set_editor_property("override_color_saturation", True)
    s.set_editor_property("color_saturation", unreal.Vector4(0.98, 0.98, 0.98, 1.0))
    s.set_editor_property("override_color_contrast", True)
    s.set_editor_property("color_contrast", unreal.Vector4(1.04, 1.04, 1.04, 1.0))
    s.set_editor_property("override_bloom_intensity", True)
    s.set_editor_property("bloom_intensity", 0.16)
    s.set_editor_property("override_bloom_threshold", True)
    s.set_editor_property("bloom_threshold", 2.4)
    s.set_editor_property("override_vignette_intensity", True)
    s.set_editor_property("vignette_intensity", 0.08)
    s.set_editor_property("override_ambient_occlusion_intensity", True)
    s.set_editor_property("ambient_occlusion_intensity", 0.25)
    s.set_editor_property("override_ambient_occlusion_radius", True)
    s.set_editor_property("ambient_occlusion_radius", 65.0)
    s.set_editor_property("override_motion_blur_amount", True)
    s.set_editor_property("motion_blur_amount", 0.20)
    s.set_editor_property("override_motion_blur_max", True)
    s.set_editor_property("motion_blur_max", 1.5)
    ppv.set_editor_property("settings", s)


def main() -> None:
    if os.environ.get("FM27_REALFACE_MATS_ONLY") == "1":
        # Rebuild and save only the two RealFaces materials; Map_Gate3_Live.umap is not loaded or saved.
        build_realfaces_skin_material(import_all_textures())
        build_realfaces_hair_material()
        unreal.log("Stage B3 RealFaces materials-only rebuild COMPLETE (M_Gate3_RealFaceSkin, M_Gate3_RealFaceHair)!")
        return

    if os.environ.get("FM27_PLAYERS_ONLY") == "1":
        names = {
            "m_skin": "M_Gate3_Skin",
            "m_kit_cloth": "M_Gate3_KitCloth",
            "m_boots": "M_Gate3_Boots",
            "m_eyes": "M_Gate3_EyePainted",
            "m_lash": "M_Gate3_LashLine",
        }
        loaded = {k: unreal.EditorAssetLibrary.load_asset(f"{MAT_PKG}/{v}") for k, v in names.items()}
        missing = [names[k] for k, v in loaded.items() if v is None]
        if missing:
            raise RuntimeError(f"Players-only import: missing materials {missing}")
        extra = {"eyes": loaded["m_eyes"], "lashline": loaded["m_lash"]}
        args = (loaded["m_skin"], loaded["m_kit_cloth"], loaded["m_boots"], extra)
        ensure_player_mesh(*args)
        ensure_female_player_mesh(*args)
        ensure_body_type_meshes(PLAYER_MALE_BT_SPECS, *args)
        ensure_body_type_meshes(PLAYER_FEMALE_BT_SPECS, *args)
        unreal.EditorAssetLibrary.save_directory("/Game/Gate3/Characters")
        unreal.log("Stage B3 players-only import COMPLETE (12 meshes)!")
        return

    if os.environ.get("FM27_REALFACE_EYE_ONLY") == "1":
        # Import only SM_FM27_RealFaceEye with its own texture and material; the map is not loaded or saved.
        ensure_realface_eye_mesh(build_realface_eye_material())
        unreal.log("Stage 2 RealFace eye-only import COMPLETE (SM_FM27_RealFaceEye)!")
        return

    tex = import_all_textures()
    ies_profile = ensure_floodlight_ies_profile()
    m_turf = build_broadcast_turf_material(tex)
    m_turf_shells = build_turf_shells_material(tex)
    m_turf_clump = build_turf_clump_material(tex)
    m_turf_debris = build_turf_debris_material()
    m_turf_mist = build_turf_mist_material()
    mpc_stadium = build_stadium_mpc()
    m_stadium_pbr_masked = build_stadium_pbr_material(tex, mpc_stadium, two_sided=False)
    m_stadium_pbr_twosided = build_stadium_pbr_material(tex, mpc_stadium, two_sided=True)
    m_crowd_vat = build_crowd_vat_material(tex)
    m_crowd_flag = build_crowd_flag_material()
    m_crowd_banner = build_crowd_giant_banner_material()
    m_crowd_confetti = build_crowd_confetti_material()
    m_crowd_flare_core = build_crowd_flare_core_material()
    m_crowd_flare_smoke = build_crowd_flare_smoke_material()
    m_kit = build_kit_material(tex)
    m_kit_cloth = build_kit_cloth_material(tex)
    m_skin = build_skin_material(tex)
    m_boots = build_boots_material()
    m_eyes = build_eye_material(import_eye_texture())
    m_lash = build_lash_material()
    player_extra_slots = {"eyes": m_eyes, "lashline": m_lash}
    m_rf_skin = build_realfaces_skin_material(tex)
    m_rf_hair = build_realfaces_hair_material()
    m_fb_hair = build_fallback_hair_material(import_fallback_hair_texture())
    m_particle = build_weather_particle_material()
    mats = build_simple_materials(tex)

    particle_mesh = import_generated_static_mesh("SM_WeatherParticleQuad.obj", "SM_WeatherParticleQuad")
    turf_shells_mesh = import_generated_static_mesh("SM_TurfShells.obj", "SM_TurfShells")
    turf_clump_mesh = import_generated_static_mesh("SM_TurfClump3D.obj", "SM_TurfClump3D")
    turf_debris_mesh = import_generated_static_mesh("SM_TurfDebrisClod.obj", "SM_TurfDebrisClod")
    crowd_spectator_mesh = import_generated_static_mesh("SM_CrowdSpectator.obj", "SM_CrowdSpectator")
    crowd_flag_mesh = import_generated_static_mesh("SM_CrowdFlag.obj", "SM_CrowdFlag")
    crowd_banner_mesh = import_generated_static_mesh("SM_CrowdGiantBanner.obj", "SM_CrowdGiantBanner")
    crowd_confetti_mesh = import_generated_static_mesh("SM_CrowdConfetti.obj", "SM_CrowdConfetti")
    led_perimeter_mesh = import_generated_static_mesh("SM_LEDPerimeterPanel.obj", "SM_LEDPerimeterPanel")

    player_mesh = ensure_player_mesh(m_skin, m_kit_cloth, m_boots, player_extra_slots)
    female_player_mesh = ensure_female_player_mesh(m_skin, m_kit_cloth, m_boots, player_extra_slots)
    male_bt_meshes = ensure_body_type_meshes(PLAYER_MALE_BT_SPECS, m_skin, m_kit_cloth, m_boots, player_extra_slots)
    female_bt_meshes = ensure_body_type_meshes(PLAYER_FEMALE_BT_SPECS, m_skin, m_kit_cloth, m_boots, player_extra_slots)
    fallback_head = ensure_fallback_head_mesh(m_skin)
    fallback_hair_meshes = ensure_fallback_hair_meshes(m_fb_hair)
    realface_eye = ensure_realface_eye_mesh(build_realface_eye_material())
    sphere_mesh = unreal.EditorAssetLibrary.load_asset("/Engine/BasicShapes/Sphere")
    plane_mesh = unreal.EditorAssetLibrary.load_asset("/Engine/BasicShapes/Plane")
    if player_mesh is None or sphere_mesh is None or plane_mesh is None:
        raise RuntimeError("Missing player skeletal mesh or Engine BasicShapes")

    level_sub = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    if unreal.EditorAssetLibrary.does_asset_exist(MAP_PATH):
        if not level_sub.load_level(MAP_PATH):
            raise RuntimeError(f"Failed loading existing level {MAP_PATH}")
        destroy_info_types = tuple(
            cls for cls in (
                unreal.PostProcessVolume,
                unreal.SkyLight,
                unreal.SkyAtmosphere,
                unreal.ExponentialHeightFog,
                getattr(unreal, "VolumetricCloud", None),
            )
            if cls is not None
        )
        for existing in list(actor_sub.get_all_level_actors()):
            if isinstance(existing, destroy_info_types) or not isinstance(
                existing, (unreal.WorldSettings, unreal.Brush, unreal.Info)
            ):
                actor_sub.destroy_actor(existing)
    else:
        if not level_sub.new_level(MAP_PATH):
            raise RuntimeError(f"Failed creating clean level {MAP_PATH}")

    # 1. Pitch plane (150m x 106m, Z=0, base root-bed + below-blade mirror rain puddles)
    pitch = spawn_mesh_actor(
        actor_sub, plane_mesh, m_turf, "Pitch_Surface", (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (15000.0, 10600.0, 100.0), None, False
    )

    # 1b. 16-layer parallax turf shells (Z=+0.12..+2.20 cm, no shadow/RT BVH overhead)
    turf_shells = spawn_mesh_actor(
        actor_sub, turf_shells_mesh, m_turf_shells, "Pitch_TurfShells", (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (15000.0, 10600.0, 100.0), None, False
    )
    turf_shells_smc = turf_shells.static_mesh_component
    turf_shells_smc.set_editor_property("visible_in_ray_tracing", False)
    turf_shells_smc.set_editor_property("affect_dynamic_indirect_lighting", False)
    turf_shells_smc.set_collision_enabled(unreal.CollisionEnabled.NO_COLLISION)

    # 2. Goals, nets, corner flags
    goals_root = build_goals_and_flags(actor_sub, mats)

    # 3. Default modular stadium bowl
    stadium_root = build_default_stadium(actor_sub, mats)

    if len(goals_root.get_attached_actors()) < 15:
        raise RuntimeError(f"GoalsRoot attachment count too low: {len(goals_root.get_attached_actors())}")
    if len(stadium_root.get_attached_actors()) < 40:
        raise RuntimeError(f"DefaultStadiumRoot attachment count too low: {len(stadium_root.get_attached_actors())}")

    # 4. Broadcast lighting + SkyLight recapture + PostProcess
    build_lighting_and_postprocess(actor_sub, ies_profile)

    # 5. Ball, Camera & LiveBridgeActor
    ball_actor = actor_sub.spawn_actor_from_class(
        unreal.StaticMeshActor, unreal.Vector(0.0, 0.0, 11.0), unreal.Rotator(0.0, 0.0, 0.0)
    )
    ball_actor.set_actor_label("MatchBall")
    ball_actor.static_mesh_component.set_static_mesh(sphere_mesh)
    ball_actor.static_mesh_component.set_mobility(unreal.ComponentMobility.MOVABLE)
    ball_actor.static_mesh_component.set_material(0, mats["ball"])
    ball_actor.static_mesh_component.set_cast_shadow(True)
    ball_actor.set_actor_scale3d(unreal.Vector(0.22, 0.22, 0.22))

    cam_actor = actor_sub.spawn_actor_from_class(
        unreal.CineCameraActor, unreal.Vector(0.0, -5850.0, 2250.0), unreal.Rotator(0.0, -19.5, 90.0)
    )
    cam_actor.set_actor_label("BroadcastCamera")
    cam_comp = cam_actor.get_cine_camera_component()
    fb = cam_comp.get_editor_property("filmback")
    fb.set_editor_property("sensor_width", 36.0)
    fb.set_editor_property("sensor_height", 20.25)
    cam_comp.set_editor_property("filmback", fb)
    cam_comp.set_editor_property("constrain_aspect_ratio", False)
    cam_comp.set_editor_property("current_focal_length", 62.0)  # R5b gantry lens; the bridge also sets it at runtime

    bridge = actor_sub.spawn_actor_from_class(
        unreal.FM27LiveBridgeActor, unreal.Vector(0.0, 0.0, 0.0), unreal.Rotator(0.0, 0.0, 0.0)
    )
    if bridge is None:
        raise RuntimeError("Failed spawning FM27LiveBridgeActor")
    bridge.set_actor_label("FM27LiveBridge")
    bridge.set_editor_property("player_mesh_asset", player_mesh)
    bridge.set_editor_property("female_player_mesh_asset", female_player_mesh)
    bridge.set_editor_property("male_body_type_meshes", male_bt_meshes)
    bridge.set_editor_property("female_body_type_meshes", female_bt_meshes)
    bridge.set_editor_property("fallback_head_mesh_asset", fallback_head)
    bridge.set_editor_property("fallback_hair_meshes", fallback_hair_meshes)
    bridge.set_editor_property("kit_base_material", m_kit_cloth)
    bridge.set_editor_property("skin_base_material", m_skin)
    bridge.set_editor_property("boots_base_material", m_boots)
    bridge.set_editor_property("real_face_skin_base_material", m_rf_skin)
    bridge.set_editor_property("real_face_hair_base_material", m_rf_hair)
    bridge.set_editor_property("fallback_hair_base_material", m_fb_hair)
    bridge.set_editor_property("ball_actor", ball_actor)
    bridge.set_editor_property("broadcast_camera", cam_actor)
    bridge.set_editor_property("default_stadium_root", stadium_root)
    bridge.set_editor_property("goals_root", goals_root)
    bridge.set_editor_property("pitch_surface_actor", pitch)
    bridge.set_editor_property("turf_shells_actor", turf_shells)
    bridge.set_editor_property("turf_clump_mesh_asset", turf_clump_mesh)
    bridge.set_editor_property("turf_clump_base_material", m_turf_clump)
    bridge.set_editor_property("turf_debris_mesh_asset", turf_debris_mesh)
    bridge.set_editor_property("turf_debris_base_material", m_turf_debris)
    bridge.set_editor_property("turf_mist_base_material", m_turf_mist)
    bridge.set_editor_property("stadium_pbr_masked_material", m_stadium_pbr_masked)
    bridge.set_editor_property("stadium_pbr_two_sided_masked_material", m_stadium_pbr_twosided)
    bridge.set_editor_property("stadium_mpc_asset", mpc_stadium)
    bridge.set_editor_property("crowd_spectator_mesh_asset", crowd_spectator_mesh)
    bridge.set_editor_property("crowd_spectator_base_material", m_crowd_vat)
    bridge.set_editor_property("crowd_flag_mesh_asset", crowd_flag_mesh)
    bridge.set_editor_property("crowd_flag_base_material", m_crowd_flag)
    bridge.set_editor_property("crowd_giant_banner_mesh_asset", crowd_banner_mesh)
    bridge.set_editor_property("crowd_giant_banner_base_material", m_crowd_banner)
    bridge.set_editor_property("crowd_confetti_mesh_asset", crowd_confetti_mesh)
    bridge.set_editor_property("crowd_confetti_base_material", m_crowd_confetti)
    bridge.set_editor_property("crowd_flare_core_base_material", m_crowd_flare_core)
    bridge.set_editor_property("crowd_flare_smoke_base_material", m_crowd_flare_smoke)
    bridge.set_editor_property("led_perimeter_mesh_asset", led_perimeter_mesh)
    bridge.set_editor_property("led_perimeter_base_material", mats["led_perimeter"])
    bridge.set_editor_property("jumbotron_base_material", mats["jumbotron"])
    bridge.set_editor_property("weather_particle_mesh_asset", particle_mesh)
    bridge.set_editor_property("weather_particle_base_material", m_particle)
    bridge.set_editor_property("ball_z_offset_cm", 0.0)
    bridge.set_editor_property("stadiums_directory", str(ROOT / "stadiums"))
    bridge.set_editor_property("kits_directory", str(ROOT / "kits"))
    bridge.set_editor_property("faces_directory", str(FACES_GLB_DIR))

    world = level_sub.get_current_level().get_world()
    ws = world.get_world_settings()
    ws.set_editor_property("default_game_mode", unreal.FM27LiveGameMode.static_class())
    ws.set_editor_property("force_no_precomputed_lighting", True)

    level_sub.save_current_level()
    unreal.EditorAssetLibrary.save_directory("/Game/Gate3")
    unreal.log("Stage 3C Map_Gate3_Live build COMPLETE!")


if __name__ == "__main__":
    main()
