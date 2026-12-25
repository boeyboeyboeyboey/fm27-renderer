"""Build only M_SunShadow and M_SunShadowAreas, in the plugin's own Content folder. The first is the shadow of the stadium under the sun, read
from a picture of the depths seen from the sun (FM27LiveBridgeActor_SunShadow.cpp), as a light function. The second draws a small picture of
it, once: the highest thing and the farthest depth in every area, so that most places need one look only. Changes nothing else.

    UnrealEditor-Cmd.exe FM27Gate2.uproject -run=pythonscript -script=<this file>
"""
import sys
from pathlib import Path

import unreal

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_gate3_live_scene as scene

mel = unreal.MaterialEditingLibrary


def picture(mat, name: str, y: int):
    node = mel.create_material_expression(mat, unreal.MaterialExpressionTextureObjectParameter, -700, y)
    node.set_editor_property("parameter_name", name)
    node.set_editor_property("texture", unreal.load_asset("/Engine/EngineResources/Black"))
    node.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_COLOR)
    return node, ""


def build(name: str, domain, inputs, kind, code: str) -> None:
    path = f"/FM27LiveBridge/{name}"
    mat = unreal.load_asset(path) or scene.ensure_clean_asset(path, unreal.Material, unreal.MaterialFactoryNew())
    scene.reset_material_graph(mat)
    mat.set_editor_property("material_domain", domain)
    if domain == unreal.MaterialDomain.MD_SURFACE:
        mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_UNLIT)
    pins = inputs(mat)
    for i, vector in enumerate(("Origin", "AxisX", "AxisY", "ToGround")):
        node = mel.create_material_expression(mat, unreal.MaterialExpressionVectorParameter, -700, 300 + 140 * i)
        node.set_editor_property("parameter_name", vector)
        pins[vector] = (node, "")
    pins["SizeCm"] = (scene.make_scalar_param(mat, "SizeCm", 26000.0, -700, 900), "")
    node = scene.make_custom_node(mat, -250, 200, kind, list(pins), code, name)
    for key, (source, pin) in pins.items():
        if not mel.connect_material_expressions(source, pin, node, key):
            raise RuntimeError(f"{key} was not connected")
    if not mel.connect_material_property(node, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR):
        raise RuntimeError("the light was not connected")
    mel.recompile_material(mat)
    unreal.EditorAssetLibrary.save_asset(path)
    unreal.log(f"[SunShadow] {name} built")


AREAS = """
// In this area and as far around it as the softest edge reaches: how high the highest thing is (plus 10 m, never negative) and the farthest depth.
float2 cells; ShadowDepth.GetDimensions(cells.x, cells.y);
int2 c = int2(floor(UV * 512.0)) * int(cells.x / 512.0);
int size = int(cells.x / 512.0), wide = int(ceil(50.0 / SizeCm * cells.x)) + 2;
float high = 0.0, farthest = 0.0;
[loop] for (int y = -wide; y < size + wide; ++y)
[loop] for (int x = -wide; x < size + wide; ++x)
{
    int2 at = clamp(c + int2(x, y), 0, int2(cells) - 1);
    float s = ShadowDepth.Load(int3(at, 0)).r;
    float2 off = ((float2(at) + 0.5) / cells - 0.5) * SizeCm;
    farthest = max(farthest, s);
    if (s < 60000.0) high = max(high, 1000.0 + Origin.z + AxisX.z * off.x - AxisY.z * off.y + ToGround.z * s);
}
return float3(high, min(farthest, 60000.0), 0.0);
"""
SHADOW = """
// A place is in shade if the sun sees something before it. The sun is 0.53 degrees wide, so the edge is as wide as the distance to what throws the
// shadow times 0.0093: about half a metre under a stand roof, a hand's width behind a board.
float3 d = WorldPos - Origin.xyz;
float2 uv = float2(dot(d, AxisX.xyz), -dot(d, AxisY.xyz)) / SizeCm + 0.5;
float z = dot(d, ToGround.xyz) - 12.0;
if (any(abs(uv - 0.5) > 0.498)) return 1.0;
float2 area = ShadowAreas.Load(int3(int2(uv * 512.0), 0)).rg;
if (area.x < WorldPos.z + 1008.0) return 1.0;      // nothing higher than this place around here
if (area.y < z) return 0.0;                        // covered all around
float2 cells; ShadowDepth.GetDimensions(cells.x, cells.y);
float cm = 1.0 / SizeCm;
float far = 0.0, covered = 0.0;
[loop] for (int i = 0; i < 32; ++i)
{
    float a = i * 2.399963, r = sqrt(i / 31.0) * 50.0;
    float s = ShadowDepth.Load(int3((uv + float2(cos(a), sin(a)) * r * cm) * cells, 0)).r;
    if (s < z) { far += z - s; covered += 1.0; }
}
if (covered == 0.0) return 1.0;
if (covered == 32.0) return 0.0;
float wide = clamp(far / covered * 0.00465, 3.0, 50.0) * cm, light = 0.0;
[loop] for (int k = 0; k < 32; ++k)
{
    float a = k * 2.399963, r = sqrt((k + 0.5) / 32.0) * wide;
    float2 at = (uv + float2(cos(a), sin(a)) * r) * cells - 0.5, f = frac(at);
    int2 c = int2(floor(at));
    float4 s = float4(ShadowDepth.Load(int3(c, 0)).r, ShadowDepth.Load(int3(c + int2(1, 0), 0)).r, ShadowDepth.Load(int3(c + int2(0, 1), 0)).r, ShadowDepth.Load(int3(c + int2(1, 1), 0)).r);
    s = step(z, s);
    light += lerp(lerp(s.x, s.y, f.x), lerp(s.z, s.w, f.x), f.y);
}
return light / 32.0;
"""
build("M_SunShadowAreas", unreal.MaterialDomain.MD_SURFACE, lambda mat: {"ShadowDepth": picture(mat, "ShadowDepth", 0), "UV": (mel.create_material_expression(mat, unreal.MaterialExpressionTextureCoordinate, -700, 150), "")},
      unreal.CustomMaterialOutputType.CMOT_FLOAT3, AREAS)
build("M_SunShadow", unreal.MaterialDomain.MD_LIGHT_FUNCTION, lambda mat: {"ShadowDepth": picture(mat, "ShadowDepth", 0), "ShadowAreas": picture(mat, "ShadowAreas", 80),
      "WorldPos": (mel.create_material_expression(mat, unreal.MaterialExpressionWorldPosition, -700, 150), "")}, unreal.CustomMaterialOutputType.CMOT_FLOAT1, SHADOW)
