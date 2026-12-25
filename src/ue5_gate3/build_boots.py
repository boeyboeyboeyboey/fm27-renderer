"""Scanned football boots: the material (M_Boots), the six pictures and the twelve meshes of prepare_boots.py, in the plugin's Content folder.

    UnrealEditor-Cmd.exe FM27Gate2.uproject -run=pythonscript -script="<this file> [material]"

The scans are CC BY 4.0 (Google LLC) but show a brand, so Git ignores their folder (Content/Boots) and every PC builds its own. Without them
players keep the plain boots of their body. The plugin's list of designs (FM27LiveBridgeActor_Boots.cpp) colours them.
"""
import sys
from pathlib import Path

import unreal

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_gate3_live_scene as scene
from build_goal_net import PROP, custom, finish, mel, new_material, uv

SOURCE = Path(r"E:\Projects\fm27-renderer\downloads\stage_b_assets\boots")
TARGET = "/FM27LiveBridge/Boots"
KEEP = (0.25, 0.08, 0.03)       # share of the triangles in versions 1 to 3, used together with the simpler versions of the body


# Since 26 Dec 2026: the print of the ground (T_KitDirt) instead of noise with hard edges, from the sole upwards. MudOn 0 is the old look.
MUD_HLSL = """
if (MudOn > 0.5) {
    float amt = saturate(LowerStain);
    if (amt < 0.01) return float4(BaseCol, BaseRgh);
    float3 n = abs(LNrm);
    float3 a = n.x > max(n.y, n.z) ? float3(0.0, 1.0, 0.0) : float3(1.0, 0.0, 0.0);
    float3 b = n.z > max(n.x, n.y) ? float3(0.0, 1.0, 0.0) : float3(0.0, 0.0, 1.0);
    float3 dx = ddx(LPos), dy = ddy(LPos);
    const float perCm = 1.0 / 48.0;
    float2 shift = frac(StainSeed * float2(0.173, 0.419) + (LPos.x > 0.0 ? 0.0 : 0.37));
    float4 print = Texture2DSampleGrad(Dirt, DirtSampler, float2(dot(LPos, a), dot(LPos, b)) * perCm + shift, float2(dot(dx, a), dot(dx, b)) * perCm, float2(dot(dy, a), dot(dy, b)) * perCm);
    float level = amt * 1.12 - 0.62 * saturate((LPos.z - 1.0) / 11.0);
    float hard = lerp(print.g, print.a, 0.35) * 0.92;
    float far = smoothstep(0.12, 0.60, max(length(dx), length(dy)));
    float mud = level <= 0.0 ? 0.0 : lerp(smoothstep(hard - 0.04, hard + 0.16, level), saturate(level * 1.08), far);
    float thick = saturate((level - hard) * 1.6);
    mud = max(mud, 0.85 * (1.0 - far) * (1.0 - smoothstep(amt * 0.6 - 0.02, amt * 0.6 + 0.02, print.b)));
    float dirtRgh; float3 dirt;
""" + scene.GROUND_COLOURS_HLSL + """
    dirt *= lerp(1.25, 0.70, thick) * lerp(0.80, 1.20, print.a);
    mud *= amount * lerp(0.80, 0.96, thick);
    return float4(lerp(BaseCol, dirt, mud), lerp(BaseRgh, dirtRgh, mud));
}
"""


def build_material() -> None:
    mat = new_material("M_Boots")
    mat.set_editor_property("used_with_skeletal_mesh", True)
    picture = mel.create_material_expression(mat, unreal.MaterialExpressionTextureSampleParameter2D, -1000, -300)
    picture.set_editor_property("parameter_name", "BootPicture")
    picture.set_editor_property("texture", unreal.load_asset("/Engine/EngineResources/DefaultTexture"))
    scalar = lambda name, value, y: (scene.make_scalar_param(mat, name, value, -1000, y), "")
    tint = mel.create_material_expression(mat, unreal.MaterialExpressionVectorParameter, -1000, 180)
    tint.set_editor_property("parameter_name", "Tint")
    tint.set_editor_property("default_value", unreal.LinearColor(1.0, 1.0, 1.0, 1.0))
    # The colours of the scan, turned around the grey axis. White leather ends near 0.7, like the kits.
    colour = custom(mat, -640, -260, "FLOAT3", {"Scan": (picture, "RGB"), "Hue": scalar("Hue", 0.0, -60), "Saturation": scalar("Saturation", 1.0, 20),
                                                "Brightness": scalar("Brightness", 1.0, 100), "Tint": (tint, "")}, """
        float3 k = float3(0.57735, 0.57735, 0.57735);
        float s, c;
        sincos(Hue * 6.2831853, s, c);
        float3 turned = Scan * c + cross(k, Scan) * s + k * dot(k, Scan) * (1.0 - c);
        float grey = dot(turned, float3(0.299, 0.587, 0.114));
        return saturate(lerp(float3(grey, grey, grey), turned, Saturation)) * Tint.rgb * Brightness * 0.82 + 0.012;
    """, "BootColours")
    place = mel.create_material_expression(mat, unreal.MaterialExpressionVertexInterpolator, -820, 520)
    mel.connect_material_expressions(mel.create_material_expression(mat, unreal.MaterialExpressionPreSkinnedPosition, -1000, 520), "", place, "")
    facing = mel.create_material_expression(mat, unreal.MaterialExpressionVertexInterpolator, -820, 680)
    mel.connect_material_expressions(mel.create_material_expression(mat, unreal.MaterialExpressionPreSkinnedNormal, -1000, 680), "", facing, "")
    print_ = mel.create_material_expression(mat, unreal.MaterialExpressionTextureObject, -1000, 780)
    print_.set_editor_property("texture", unreal.load_asset("/FM27LiveBridge/T_KitDirt"))
    print_.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR)
    dirty = custom(mat, -300, -100, "FLOAT4", {
        "LNrm": (facing, ""), "Dirt": (print_, ""), "MudOn": (scene._make_cpd_scalar(mat, "MudOn", 22, 0.0, -1000, 860), ""),
        "BaseCol": (colour, ""), "BaseRgh": scalar("Roughness", 0.36, 180), "LowerStain": (scene._make_cpd_scalar(mat, "LowerStain", 0, 0.0, -1000, 260), ""),
        "StainSeed": (scene._make_cpd_scalar(mat, "StainSeed", 5, 1.0, -1000, 340), ""), "PitchSurfaceType": scalar("PitchSurfaceType", 1.0, 420),
        "Wetness": scalar("WeatherWetness", 0.0, 460), "LPos": (place, ""), "UV": (uv(mat, 0, -1000, 600), "")}, MUD_HLSL + scene.BOOT_STAIN_HLSL, "BootDirt")
    for channels, target, y in (("rgb", PROP.MP_BASE_COLOR, -160), ("a", PROP.MP_ROUGHNESS, 0)):
        mask = mel.create_material_expression(mat, unreal.MaterialExpressionComponentMask, -80, y)
        for channel in "rgba":
            mask.set_editor_property(channel, channel in channels)
        mel.connect_material_expressions(dirty, "", mask, "")
        mel.connect_material_property(mask, "", target)
    finish(mat)


def build_meshes() -> None:
    library = unreal.EditorAssetLibrary
    boots = unreal.load_asset("/FM27LiveBridge/M_Boots")
    kit = unreal.load_asset("/FM27LiveBridge/M_KitCloth") or unreal.load_asset("/Game/Gate3/Materials/M_Gate3_KitCloth")
    editor = unreal.get_editor_subsystem(unreal.SkeletalMeshEditorSubsystem)
    for png in sorted(SOURCE.glob("T_Boots_*.png")):
        scene.import_texture(png, png.stem, "color", TARGET)
    settings = unreal.load_asset(f"{TARGET}/LOD_FM27_Boots") or unreal.AssetToolsHelpers.get_asset_tools().create_asset(
        "LOD_FM27_Boots", TARGET, unreal.SkeletalMeshLODSettings, unreal.DataAssetFactory())
    groups = []
    for keep in (1.0,) + KEEP:
        reduction = unreal.SkeletalMeshOptimizationSettings()
        reduction.set_editor_property("num_of_triangles_percentage", keep)
        reduction.set_editor_property("recalc_normals", False)
        group = unreal.SkeletalMeshLODGroupSettings()
        group.set_editor_property("reduction_settings", reduction)
        groups.append(group)
    settings.set_editor_property("lod_groups", groups)
    library.save_loaded_asset(settings)
    for fbx in sorted(SOURCE.glob("SKM_FM27_Boots_*.fbx")):
        mesh = scene.import_rigged_player_mesh(f"{TARGET}/{fbx.stem}", fbx, boots, kit, boots, {"boot": boots, "sock": kit})
        if not mesh or mesh.get_name() != fbx.stem:
            raise RuntimeError(f"{fbx.stem} was not made")
        mesh.set_editor_property("lod_settings", settings)
        if not editor.regenerate_lod(mesh, 1 + len(KEEP), False, False):
            raise RuntimeError(f"{fbx.stem}: no simpler versions made")
        library.save_loaded_asset(mesh)
        unreal.log(f"[Boots] {fbx.stem} vertices {[editor.get_num_verts(mesh, i) for i in range(editor.get_lod_count(mesh))]} slots {[str(m.material_slot_name) for m in mesh.materials]}")


build_material()
unreal.log("[Boots] material built")
if "material" not in sys.argv[1:]:
    build_meshes()
