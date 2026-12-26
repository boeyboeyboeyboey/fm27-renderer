"""Build only M_SnowVeil in the plugin's own Content folder: the many small flakes far away and the grey they make in front of the far
stand, one pass over the finished picture (r.FM27.SnowVeil). The few flakes near the camera are instances (UpdateWeatherParticles).

    UnrealEditor-Cmd.exe FM27Gate2.uproject -run=pythonscript -script=<this file>
"""
import sys
from pathlib import Path

import unreal

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_gate3_live_scene as scene

# distance (m), cell with one flake (cm), smallest and largest flake (cm), fall (cm/s)
LAYERS = ((13.0, 16.0, 0.9, 2.0, 135.0), (24.0, 16.0, 1.0, 2.2, 120.0), (42.0, 18.0, 1.2, 2.5, 128.0), (70.0, 22.0, 1.5, 3.0, 118.0))


def layer_hlsl(n: int, away: float, cell: float, small: float, large: float, fall: float) -> str:
    """Flakes on a cylinder around the camera: turning the camera leaves them where they are, moving it sideways and the wind shift them (Drift).
    A flake smaller than a pixel is drawn as large as one, and as much fainter. Every row is shifted by its own amount and nearly half
    of the cells are empty: with a flake in almost every cell the far layers looked like a grid of dots."""
    cm = away * 100.0
    return f"""
        {{
            float2 at = float2(turn * {cm:.1f} + Drift, CamZ + climb * {cm:.1f} + Time * {fall:.1f}) / {cell:.1f} + {n * 37.7:.1f};
            uint row = uint(int(floor(at.y))) * 2654435761u;
            at.x += float((row >> 16) & 0xffu) * 0.0371;
            int2 cell = int2(floor(at));
            uint h = uint(cell.x) * 374761393u + uint(cell.y) * 668265263u + {n * 9277 + 1}u;
            h = (h ^ (h >> 13)) * 1274126177u; h ^= h >> 16;
            float a = float(h & 0xffu) / 255.0, b = float((h >> 8) & 0xffu) / 255.0, c = float((h >> 16) & 0xffu) / 255.0, e = float(h >> 24) / 255.0;
            float sway = sin(Time * (1.1 + c) + e * 6.283) * 0.05;
            float2 from = (frac(at) - float2(0.17 + 0.66 * a + sway, 0.13 + 0.74 * b)) * {cell:.1f};
            float pixel = PixelAngle * {cm:.1f};
            float own = lerp({small * 0.5:.2f}, {large * 0.5:.2f}, c * c);
            float r = max(own, 0.75 * pixel);
            from.x += from.y * Slant;                                  // slanted by the wind, and drawn out by the
            from.y /= 1.0 + 0.35 / r;                                  // way a flake falls while the shutter is open
            float flake = 1.0 - smoothstep(r * 0.55, r * 1.25, length(from));
            float there = saturate((away - {cm:.1f}) / 250.0) * step(e, Amount * 0.62);
            veil = 1.0 - (1.0 - veil) * (1.0 - flake * there * min(1.0, own / r) * {0.95 - 0.08 * n:.2f});
        }}"""


CODE = """
        float Depth = DepthRGBA.r;
        // Not from the world position: the sky is so far away that its square is no number any more
        float3 ray = mul(float4((ViewUV.x * 2.0 - 1.0) * 1000.0, (1.0 - ViewUV.y * 2.0) * 1000.0, 1000.0, 1.0), ResolvedView.ScreenToTranslatedWorld).xyz - ResolvedView.TranslatedWorldCameraOrigin.xyz;
        float away = min(Depth, 14000.0) * length(ray) / 1000.0;
        ray = normalize(ray);
        float PixelAngle = clamp(length(ddy(ray)), 0.00002, 0.01);
        float turn = atan2(ray.y, ray.x), CamZ = CamPos.z;
        float level = max(length(ray.xy), 0.2), climb = ray.z / level;
        float veil = 0.0;
        [branch] if (Amount > 0.002) {""" + "".join(layer_hlsl(n, *values) for n, values in enumerate(LAYERS)) + """
        }
        veil *= smoothstep(0.25, 0.6, length(ray.xy));                 // looking straight down the cylinder has no picture
        float grey = 1.0 - exp(-max(away - 2500.0, 0.0) * Haze * Amount);
        float3 color = lerp(Scene.rgb, HazeColor, grey);
        return lerp(color, FlakeColor, veil * Strength);
"""

unreal.AssetRegistryHelpers.get_asset_registry().scan_paths_synchronous(["/FM27LiveBridge"])      # without it an existing material is not found
mel = unreal.MaterialEditingLibrary
path = "/FM27LiveBridge/M_SnowVeil"
mat = scene.ensure_clean_asset(path, unreal.Material, unreal.MaterialFactoryNew())
scene.reset_material_graph(mat)
mat.set_editor_property("material_domain", unreal.MaterialDomain.MD_POST_PROCESS)
places = [name for name in dir(unreal.BlendableLocation) if "BEFORE_BLOOM" in name]
if len(places) != 1:
    raise RuntimeError(f"where before the bloom? {[x for x in dir(unreal.BlendableLocation) if x.startswith('BL')]}")
mat.set_editor_property("blendable_location", getattr(unreal.BlendableLocation, places[0]))     # after the edge smoothing, which would wipe out flakes of one pixel

picture = mel.create_material_expression(mat, unreal.MaterialExpressionSceneTexture, -700, -200)
picture.set_editor_property("scene_texture_id", unreal.SceneTextureId.PPI_POST_PROCESS_INPUT0)
depth = mel.create_material_expression(mat, unreal.MaterialExpressionSceneTexture, -700, -60)
depth.set_editor_property("scene_texture_id", unreal.SceneTextureId.PPI_SCENE_DEPTH)
place = mel.create_material_expression(mat, unreal.MaterialExpressionScreenPosition, -700, 40)
camera = mel.create_material_expression(mat, unreal.MaterialExpressionCameraPositionWS, -700, 100)
inputs = [("Scene", picture, "Color"), ("DepthRGBA", depth, "Color"), ("ViewUV", place, "ViewportUV"), ("CamPos", camera, "")]
for i, (name, value) in enumerate((("Amount", 0.0), ("Time", 0.0), ("Drift", 0.0), ("Slant", 0.0), ("Haze", 0.00004), ("Strength", 0.85))):
    inputs.append((name, scene.make_scalar_param(mat, name, value, -700, 200 + 80 * i), ""))
for i, name in enumerate(("FlakeColor", "HazeColor")):
    inputs.append((name, scene.make_vector_param(mat, name, (1.0, 1.0, 1.0, 1.0), -700, 800 + 160 * i), "RGB"))
node = scene.make_custom_node(mat, -200, 0, unreal.CustomMaterialOutputType.CMOT_FLOAT3, [name for name, _, _ in inputs], CODE, "SnowVeil")
for name, source, pin in inputs:
    if not mel.connect_material_expressions(source, pin, node, name):
        raise RuntimeError(f"SnowVeil input {name} was not connected")
mel.connect_material_property(node, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)
mel.recompile_material(mat)
unreal.EditorAssetLibrary.save_asset(path, only_if_is_dirty=False)
unreal.log("[SnowVeil] built")
