"""Build only M_SunFlare in the plugin's own Content folder: what a low sun does in the lens of a camera that looks towards it. One pass over the
picture before the bloom (r.FM27.SunFlare), drawn only while the sun is in the picture or just outside.

    UnrealEditor-Cmd.exe FM27Gate2.uproject -run=pythonscript -script=<this file>
"""
import sys
from pathlib import Path

import unreal

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_gate3_live_scene as scene

# Soft spots on the line from the sun through the middle of the picture: how far beyond the middle (1 = as far as the sun on the other side),
# radius (picture heights), strength, colour. Few and faint: in match photos most lenses show two to four.
GHOSTS = ((0.34, 0.016, 0.07, (0.65, 1.00, 0.45)), (0.58, 0.042, 0.04, (0.90, 1.00, 0.40)), (0.86, 0.011, 0.09, (0.60, 1.00, 0.50)), (1.22, 0.070, 0.035, (1.00, 0.72, 0.35)))


def ghost_hlsl(along: float, radius: float, strength: float, color: tuple[float, float, float]) -> str:
    return f"""
        {{
            float d = length((ViewUV - (0.5 + (0.5 - sun) * {along:.2f})) * wide) / {radius:.3f};
            light += Ghosts * {strength:.3f} * (1.0 - smoothstep(0.55, 1.0, d)) * (0.7 + 0.3 * saturate(d)) * float3({color[0]:.2f}, {color[1]:.2f}, {color[2]:.2f});
        }}"""


CODE = """
        float4 clip = mul(float4(SunDir, 0.0), ResolvedView.TranslatedWorldToClip);      // the sun is so far away that only its direction counts
        [branch] if (Amount <= 0.001 || clip.w < 0.1) { return Scene.rgb; }
        float2 wide = float2(ResolvedView.ViewSizeAndInvSize.x * ResolvedView.ViewSizeAndInvSize.w, 1.0);        // all lengths in picture heights
        float2 sun = clip.xy / clip.w * float2(0.5, -0.5) + 0.5;
        float2 past = max(abs(sun - 0.5) - 0.5, 0.0) * wide;
        float out_ = length(past), fade = 1.0 - smoothstep(0.12, 0.70, out_);
        [branch] if (fade <= 0.0) { return Scene.rgb; }

        // How much of the sun is free: twelve points on its disc. Outside the picture nobody can ask. There the nearest edge has to answer: sky at
        // the edge means sky beyond it, a stand at the edge goes on upwards. Roofs of glass or
        // clear plastic hide nothing: behind them the sun still arrives many times brighter than white.
        float disc = max(0.0024 * abs(ResolvedView.ViewToClip[1][1]), 0.004) + 0.05 * smoothstep(0.0, 0.06, out_), open = 0.0;
        for (int k = 0; k < 12; ++k)
        {
            float a = 2.39996 * k, q = sqrt((k + 0.5) / 12.0);
            float2 at = clamp(sun + disc * q * float2(cos(a), sin(a)) / wide, 0.002, 0.998);
            open += SceneTextureLookup(ViewportUVToSceneTextureUV(at, 1), 1, false).r > 60000.0 ? 1.0 / 12.0 : 0.0;
        }

        // The air around the sun is burnt out to white, also where a roof covers the sun itself. Only what is bright already, so the sky turns white,
        // the stand in front of it stays dark, and no edge has to be found. In degrees, a long lens sees nothing but white there.
        float bright = smoothstep(0.12, 0.45, dot(Scene.rgb, float3(0.3, 0.6, 0.1)) / max(Brightness, 0.0001));
        float2 q2 = (ViewUV - 0.5) * float2(2.0, -2.0), tanHalf = 1.0 / float2(ResolvedView.ViewToClip[0][0], ResolvedView.ViewToClip[1][1]);
        float3 ray = float3(q2 * tanHalf, 1.0), toSun = float3(clip.xy / clip.w * tanHalf, 1.0);
        float away = degrees(acos(min(dot(ray, toSun) / (length(ray) * length(toSun)), 1.0)));
        float3 air = 1.0 + Amount * fade * bright * Air * exp(-away / 4.0) * float3(1.20, 1.0, 0.70);
        float3 seen = Scene.rgb * air;
        [branch] if (open <= 0.0) { return seen; }

        // The veil in the lens falls with the square of the distance to the sun (measured on match photos: 0.15 of white at 0.15 picture heights, 0.05 at
        // 0.25, 0.02 at 0.4), white in the middle, golden around it, nearly without colour far away
        float2 p = (ViewUV - sun) * wide;
        float r = length(p), angle = atan2(p.y, p.x);
        float veil = Veil / (r * r + 0.0006);
        float3 tone = lerp(lerp(float3(1.0, 0.93, 0.80), Tint, smoothstep(0.03, 0.14, r)), float3(1.12, 1.0, 0.76), smoothstep(0.30, 0.80, r));
        // Rays of the iris, of uneven length, only close to the sun
        float beam = pow(abs(cos(9.0 * angle + 0.4)), 14.0) * (0.55 + 0.45 * cos(5.0 * angle + 2.0)) * smoothstep(0.02, 0.06, r) * exp(-r / 0.075);
        float3 light = veil * (1.0 + Rays * beam) * tone;
""" + "".join(ghost_hlsl(*g) for g in GHOSTS) + """
        return seen + light * (Amount * open * fade * Brightness);
"""

unreal.AssetRegistryHelpers.get_asset_registry().scan_paths_synchronous(["/FM27LiveBridge"])      # without it an existing material is not found
mel = unreal.MaterialEditingLibrary
path = "/FM27LiveBridge/M_SunFlare"
mat = scene.ensure_clean_asset(path, unreal.Material, unreal.MaterialFactoryNew())
scene.reset_material_graph(mat)
mat.set_editor_property("material_domain", unreal.MaterialDomain.MD_POST_PROCESS)
places = [name for name in dir(unreal.BlendableLocation) if "BEFORE_BLOOM" in name]
if len(places) != 1:
    raise RuntimeError(f"where before the bloom? {[x for x in dir(unreal.BlendableLocation) if x.startswith('BL')]}")
mat.set_editor_property("blendable_location", getattr(unreal.BlendableLocation, places[0]))

picture = mel.create_material_expression(mat, unreal.MaterialExpressionSceneTexture, -700, -200)
picture.set_editor_property("scene_texture_id", unreal.SceneTextureId.PPI_POST_PROCESS_INPUT0)
depth = mel.create_material_expression(mat, unreal.MaterialExpressionSceneTexture, -700, -60)      # SceneTextureLookup needs a node that asks for the depth
depth.set_editor_property("scene_texture_id", unreal.SceneTextureId.PPI_SCENE_DEPTH)
place = mel.create_material_expression(mat, unreal.MaterialExpressionScreenPosition, -700, 40)
inputs = [("Scene", picture, "Color"), ("DepthRGBA", depth, "Color"), ("ViewUV", place, "ViewportUV")]
for i, (name, value) in enumerate((("Amount", 0.0), ("Brightness", 1.0), ("Veil", 0.0042), ("Rays", 1.6), ("Ghosts", 1.0), ("Air", 9.0))):
    inputs.append((name, scene.make_scalar_param(mat, name, value, -700, 200 + 80 * i), ""))
for i, (name, value) in enumerate((("SunDir", (-0.82, -0.4, 0.41, 0.0)), ("Tint", (1.60, 1.0, 0.40, 1.0)))):
    inputs.append((name, scene.make_vector_param(mat, name, value, -700, 800 + 160 * i), "RGB"))
node = scene.make_custom_node(mat, -200, 0, unreal.CustomMaterialOutputType.CMOT_FLOAT3, [name for name, _, _ in inputs], CODE, "SunFlare")
for name, source, pin in inputs:
    if not mel.connect_material_expressions(source, pin, node, name):
        raise RuntimeError(f"SunFlare input {name} was not connected")
mel.connect_material_property(node, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)
mel.recompile_material(mat)
count = mel.get_statistics(mat).num_pixel_shader_instructions
unreal.EditorAssetLibrary.save_asset(path, only_if_is_dirty=False)
# A mistake in the code above is reported nowhere else, only the picture stays as it was
unreal.log(f"[SunFlare] built, {count} instructions" if count > 0 else "[SunFlare] built, shaders broken or not made: start it with -AllowCommandletRendering to check them")
