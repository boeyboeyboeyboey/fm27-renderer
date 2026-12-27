"""Build only M_StadiumSnow_Masked and M_StadiumSnow_TwoSided in the plugin's own Content folder: the materials of the stadium parts
(build_stadium_pbr_material) that can also carry snow beside the pitch, get a dark roof at night (RoofNight) and have no dots where lamps shine on them (WallsFlat, WallsCalm). Reads what build_gate3_live_scene.py made, changes nothing else.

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


def calm_walls(mat) -> None:
    """Floodlights made white dots on walls and low roofs. Two causes, two amounts (r.FM27.MattWalls):
    WallsFlat: some packs come with a roughness picture that is 0 everywhere, because the picture it was made from had no gloss channel. So
    plaster was a mirror. The smallest mip tells: near 0 there means near 0 everywhere, and the wall gets an ordinary roughness. Parts without
    fine detail (named glass, lamps, screens) keep theirs.
    WallsCalm: the fine bumps drawn into every surface break up the mirror image of a lamp on anything glossy. The glossier, the fewer bumps."""
    mel = unreal.MaterialEditingLibrary
    rough, normal = unreal.MaterialProperty.MP_ROUGHNESS, unreal.MaterialProperty.MP_NORMAL
    own_rough, own_normal = (mel.get_material_property_input_node(mat, one) for one in (rough, normal))

    def picture(name: str, default: str, kind, y: int, whole: bool = False):
        node = mel.create_material_expression(
            mat, unreal.MaterialExpressionTextureObjectParameter if whole else unreal.MaterialExpressionTextureSampleParameter2D, 620, y)
        node.set_editor_property("parameter_name", name)
        node.set_editor_property("texture", textures[default])
        node.set_editor_property("sampler_type", kind)
        if not whole:
            node.set_editor_property("sampler_source", scene._shared_wrap_sampler_mode())
        return node

    linear = unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR
    here = picture("metallicRoughnessTexture", "def_white", linear, 900)
    whole = picture("metallicRoughnessTexture", "def_white", linear, 1140, whole=True)
    bumps = picture("normalTexture", "def_flat_nrm", unreal.MaterialSamplerType.SAMPLERTYPE_NORMAL, 1300)
    factor = scene.make_scalar_param(mat, "roughnessFactor", 0.85, 620, 1540)
    metal = scene.make_scalar_param(mat, "metallicFactor", 0.0, 620, 1620)
    detail = scene.make_scalar_param(mat, "MicroDetailStrength", 0.0, 620, 1700)
    scale = scene.make_vector_param(mat, "normalTexScale", (1.0, 1.0, 1.0, 1.0), 620, 1780)
    flat = scene.make_scalar_param(mat, "WallsFlat", 0.0, 620, 1940)
    calm = scene.make_scalar_param(mat, "WallsCalm", 0.0, 620, 2020)

    def wire(node, pins) -> None:
        for source, pin_out, pin in pins:
            if source is None or not mel.connect_material_expressions(source, pin_out, node, pin):
                raise RuntimeError(f"no input {pin}")

    matt = scene.make_custom_node(mat, 980, 900, unreal.CustomMaterialOutputType.CMOT_FLOAT1,
                                  ["Own", "Here", "Whole", "Factor", "Metal", "Detail", "Flat", "Calm"], """
        float r = Own;                 // with the fine detail and snow
        if (Detail > 0.01) {
            float bumpy = smoothstep(0.25, 0.55, r);
            r = lerp(r, lerp(clamp(Here.g * Factor, 0.18, 0.98), r, bumpy), Calm);
            [branch] if (Flat > 0.0) {
                float2 all = Texture2DSampleLevel(Whole, WholeSampler, float2(0.5, 0.5), 15.0).gb;
                float unknown = 1.0 - smoothstep(0.10, 0.16, all.x * Factor);
                r = max(r, lerp(0.60, 0.35, saturate(all.y * Metal)) * unknown * Flat);
            }
        }
        return r;
    """, "WallRoughness")
    wire(matt, ((own_rough, "", "Own"), (here, "RGB", "Here"), (whole, "", "Whole"), (factor, "", "Factor"), (metal, "", "Metal"),
                (detail, "", "Detail"), (flat, "", "Flat"), (calm, "", "Calm")))
    mel.connect_material_property(matt, "", rough)

    smooth = scene.make_custom_node(mat, 1240, 1300, unreal.CustomMaterialOutputType.CMOT_FLOAT3,
                                    ["Own", "Bumps", "Scale", "Rough", "Detail", "Calm"], """
        float3 plain = normalize(float3(Bumps.xy * Scale.xy, max(Bumps.z, 0.001)));
        float keep = Detail > 0.01 ? lerp(1.0, smoothstep(0.25, 0.55, Rough), Calm) : 1.0;
        return normalize(lerp(plain, Own, keep));
    """, "WallNormal")
    wire(smooth, ((own_normal, "", "Own"), (bumps, "RGB", "Bumps"), (scale, "RGB", "Scale"), (matt, "", "Rough"), (detail, "", "Detail"), (calm, "", "Calm")))
    mel.connect_material_property(smooth, "", normal)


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
    material = scene.build_stadium_pbr_material(textures, values, two_sided, snow=True)
    calm_walls(material)
    dark_roof(material)      # compiles and saves
unreal.log("[StadiumSnow] built")
