"""Build only M_RainVeil in the plugin's own Content folder: the field of fine rain streaks far away and the grey air in front of the far stand,
one pass over the picture before the bloom (r.FM27.RainVeil). The few streaks near the camera are instances (UpdateWeatherParticles).

    UnrealEditor-Cmd.exe FM27Gate2.uproject -run=pythonscript -script=<this file>
"""
import sys
from pathlib import Path

import unreal

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_gate3_live_scene as scene

# distance (m), cell with at most one streak (cm across, cm along the fall), thinnest and widest drop (cm), length (cm, 1/100 s), fall (cm/s),
# share of cells with a streak in the heaviest rain. Chosen on our own pictures beside photos of heavy rain
LAYERS = ((7.0, 13.0, 60.0, 0.16, 0.30, 15.0, 1480.0, 0.45), (17.0, 11.0, 60.0, 0.20, 0.36, 15.0, 1450.0, 0.14), (30.0, 6.0, 50.0, 0.24, 0.45, 14.0, 1420.0, 0.45),
          (50.0, 5.0, 45.0, 0.28, 0.50, 14.0, 1400.0, 0.60), (80.0, 5.0, 45.0, 0.34, 0.60, 14.0, 1380.0, 0.70))


def layer_hlsl(n: int, away: float, across: float, along: float, thin: float, wide: float, length: float, fall: float, share: float) -> str:
    """Streaks on a cylinder around the camera: turning the camera leaves them where they are, the wind slants them.
    A curtain whose streaks would be long lines in the picture (near the camera, long lens) is left out. Every column falls at its own speed and
    starts at its own height, so no rows can be seen. A drop thinner than a pixel is drawn as wide as one, and as much fainter. No streak is
    longer than 3.2% of the picture's height."""
    cm = away * 100.0
    return f"""
        [branch] if (Lens * {length / cm:.5f} < 0.20)
        {{
            float y = CamZ + climb * {cm:.1f}, across = (turn * {cm:.1f} + y * Slant) / {across:.1f} + {n * 37.7:.1f};
            int col = int(floor(across));
            uint k = uint(col) * 374761393u + {n * 9277 + 5}u;
            k = (k ^ (k >> 13)) * 1274126177u; k ^= k >> 16;
            float speed = {fall / along:.4f} * (0.9 + 0.2 * float((k >> 8) & 0xffu) / 255.0);
            float down = y / {along:.1f} + Time * speed + float(k & 0xffu) * 0.051;
            int row = int(floor(down));
            uint h = uint(col) * 374761393u + uint(row) * 668265263u + {n * 9277 + 1}u;
            h = (h ^ (h >> 13)) * 1274126177u; h ^= h >> 16;
            float a = float(h & 0xffu) / 255.0, b = float((h >> 8) & 0xffu) / 255.0, c = float((h >> 16) & 0xffu) / 255.0, e = float(h >> 24) / 255.0;
            float2 from = abs(float2((across - col - (0.2 + 0.6 * a)) * {across:.1f}, (down - row - (0.25 + 0.5 * b)) * {along:.1f}));
            float own = lerp({thin * 0.5:.3f}, {wide * 0.5:.3f}, c * c), r = max(own, 0.6 * PixelAngle * {cm:.1f}), reach = min({length * 0.5:.2f} * (0.7 + 0.6 * c), {0.032 * cm:.1f} / Lens);
            float streak = (1.0 - smoothstep(r * 0.5, r * 1.3, from.x)) * (1.0 - smoothstep(reach * 0.5, reach, from.y)) * min(1.0, own / r);
            veil = 1.0 - (1.0 - veil) * (1.0 - streak * step(e, Amount * {share:.2f} - 0.002) * saturate((away - {cm:.1f}) / {min(300.0, cm * 0.3):.0f}.0) * (1.0 - smoothstep(0.12, 0.20, Lens * {length / cm:.5f})));
        }}"""


CODE = """
        float Depth = DepthRGBA.r;
        // Not from the world position: the sky is so far away that its square is no number any more
        float3 ray = mul(float4((ViewUV.x * 2.0 - 1.0) * 1000.0, (1.0 - ViewUV.y * 2.0) * 1000.0, 1000.0, 1.0), ResolvedView.ScreenToTranslatedWorld).xyz - ResolvedView.TranslatedWorldCameraOrigin.xyz;
        float away = min(Depth, 14000.0) * length(ray) / 1000.0;
        ray = normalize(ray);
        float PixelAngle = clamp(length(ddy(ray)), 0.00002, 0.01);
        float turn = atan2(ray.y, ray.x), CamZ = CamPos.z;
        float climb = ray.z / max(length(ray.xy), 0.2);
        float Lens = abs(ResolvedView.ViewToClip[1][1]);              // a streak of one radian is half of this many pictures high
        float veil = 0.0;
        [branch] if (Amount > 0.002) {""" + "".join(layer_hlsl(n, *values) for n, values in enumerate(LAYERS)) + """
        }
        veil *= smoothstep(0.25, 0.6, length(ray.xy));                 // looking straight down the cylinder has no picture
        float grey = 1.0 - exp(-max(away - 5500.0, 0.0) * Haze * Amount);
        float3 color = lerp(Scene.rgb, HazeColor, grey);
        // Rain shows in front of a dark stand and hardly over bright grass (match photos). A drop that falls through the picture is never solid
        float behind = dot(Scene.rgb, float3(0.3, 0.6, 0.1)) / max(dot(StreakColor, float3(0.3, 0.6, 0.1)), 0.0001);
        return lerp(color, StreakColor, min(veil * Strength * lerp(1.6, 0.45, smoothstep(0.12, 0.6, behind)), 0.5));
"""

unreal.AssetRegistryHelpers.get_asset_registry().scan_paths_synchronous(["/FM27LiveBridge"])      # without it an existing material is not found
mel = unreal.MaterialEditingLibrary
path = "/FM27LiveBridge/M_RainVeil"
mat = scene.ensure_clean_asset(path, unreal.Material, unreal.MaterialFactoryNew())
scene.reset_material_graph(mat)
mat.set_editor_property("material_domain", unreal.MaterialDomain.MD_POST_PROCESS)
places = [name for name in dir(unreal.BlendableLocation) if "BEFORE_BLOOM" in name]
if len(places) != 1:
    raise RuntimeError(f"where before the bloom? {[x for x in dir(unreal.BlendableLocation) if x.startswith('BL')]}")
mat.set_editor_property("blendable_location", getattr(unreal.BlendableLocation, places[0]))     # after the edge smoothing, which would wipe out thin streaks

picture = mel.create_material_expression(mat, unreal.MaterialExpressionSceneTexture, -700, -200)
picture.set_editor_property("scene_texture_id", unreal.SceneTextureId.PPI_POST_PROCESS_INPUT0)
depth = mel.create_material_expression(mat, unreal.MaterialExpressionSceneTexture, -700, -60)
depth.set_editor_property("scene_texture_id", unreal.SceneTextureId.PPI_SCENE_DEPTH)
place = mel.create_material_expression(mat, unreal.MaterialExpressionScreenPosition, -700, 40)
camera = mel.create_material_expression(mat, unreal.MaterialExpressionCameraPositionWS, -700, 100)
inputs = [("Scene", picture, "Color"), ("DepthRGBA", depth, "Color"), ("ViewUV", place, "ViewportUV"), ("CamPos", camera, "")]
for i, (name, value) in enumerate((("Amount", 0.0), ("Time", 0.0), ("Slant", 0.07), ("Haze", 0.000095), ("Strength", 0.62))):
    inputs.append((name, scene.make_scalar_param(mat, name, value, -700, 200 + 80 * i), ""))
for i, name in enumerate(("StreakColor", "HazeColor")):
    inputs.append((name, scene.make_vector_param(mat, name, (1.0, 1.0, 1.0, 1.0), -700, 800 + 160 * i), "RGB"))
node = scene.make_custom_node(mat, -200, 0, unreal.CustomMaterialOutputType.CMOT_FLOAT3, [name for name, _, _ in inputs], CODE, "RainVeil")
for name, source, pin in inputs:
    if not mel.connect_material_expressions(source, pin, node, name):
        raise RuntimeError(f"RainVeil input {name} was not connected")
mel.connect_material_property(node, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)
mel.recompile_material(mat)
unreal.EditorAssetLibrary.save_asset(path, only_if_is_dirty=False)
unreal.log("[RainVeil] built")
