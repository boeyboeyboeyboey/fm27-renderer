"""Build only the three materials of the stadium's shadow in the sun, in the plugin's own Content folder. The plugin draws the stadium's depths
once as seen from the sun (FM27LiveBridgeActor_SunShadow.cpp). From them M_SunShadowAreas draws a small picture of where something is higher at all,
M_SunShadowPitch the finished soft shadow on the pitch, once each. M_SunShadow is the light function of the sun: on the pitch it takes one look
at the finished shadow, on the stands it works from the depths. Changes nothing else.

    UnrealEditor-Cmd.exe FM27Gate2.uproject -run=pythonscript -script=<this file>
"""
import sys
from pathlib import Path

import unreal

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_gate3_live_scene as scene
from build_goal_net import custom, finish, mel, new_material, uv

DOMAIN = unreal.MaterialDomain

# The sun is 0.53 degrees wide, so half the width of an edge is the distance to what throws the shadow times 0.00465: about half a metre in all
# under a stand roof, a hand's width behind a board.
SOFT = """
float cm = 1.0 / SizeCm;
float away = 0.0, covered = 0.0;
[loop] for (int i = 0; i < SEARCH; ++i)
{
    float a = i * 2.399963, r = sqrt(i / (SEARCH - 1.0)) * 80.0;
    float s = ShadowDepth.Load(int3((seen + float2(cos(a), sin(a)) * r * cm) * cells, 0)).r;
    if (s < z) { away += z - s; covered += 1.0; }
}
if (covered == 0.0) return 1.0;
if (covered == SEARCH) return 0.0;
float wide = clamp(away / covered * 0.00465, 3.0, 80.0) * cm, light = 0.0;
[loop] for (int k = 0; k < FILTER; ++k)
{
    float a = k * 2.399963, r = sqrt((k + 0.5) / FILTER) * wide;
    float2 at = (seen + float2(cos(a), sin(a)) * r) * cells - 0.5, f = frac(at);
    int2 c = int2(floor(at));
    float4 s = float4(ShadowDepth.Load(int3(c, 0)).r, ShadowDepth.Load(int3(c + int2(1, 0), 0)).r, ShadowDepth.Load(int3(c + int2(0, 1), 0)).r, ShadowDepth.Load(int3(c + int2(1, 1), 0)).r);
    s = step(z, s);
    light += lerp(lerp(s.x, s.y, f.x), lerp(s.z, s.w, f.x), f.y);
}
return light / FILTER;
"""

# Where a place lies in the picture of the depths, and how far from the sun. A little room (ROOM), or things shade themselves.
SEEN = """
float3 d = place - Origin.xyz;
float2 seen = float2(dot(d, AxisX.xyz), -dot(d, AxisY.xyz)) / SizeCm + 0.5;
float z = dot(d, ToGround.xyz) - ROOM;
if (any(abs(seen - 0.5) > 0.495)) return 1.0;
float2 area = ShadowAreas.Load(int3(int2(seen * 512.0), 0)).rg;
if (area.x < place.z + 1008.0) return 1.0;      // nothing higher than this place around here
if (area.y < z) return 0.0;                     // covered all around
float2 cells; ShadowDepth.GetDimensions(cells.x, cells.y);
"""

AREAS = """
// In this area and as far around it as the softest edge reaches: how high the highest thing is (plus 10 m, never negative) and the farthest depth.
float2 cells; ShadowDepth.GetDimensions(cells.x, cells.y);
int2 c = int2(floor(UV * 512.0)) * int(cells.x / 512.0);
int size = int(cells.x / 512.0), wide = int(ceil(80.0 / SizeCm * cells.x)) + 2;
float high = 0.0, farthest = 0.0;
[loop] for (int y = -wide; y < size + wide; ++y)
[loop] for (int x = -wide; x < size + wide; ++x)
{
    int2 at = clamp(c + int2(x, y), 0, int2(cells) - 1);
    float s = ShadowDepth.Load(int3(at, 0)).r;
    float2 off = ((float2(at) + 0.5) / cells - 0.5) * SizeCm;
    farthest = max(farthest, s);
    if (s < 900000.0) high = max(high, 1000.0 + Origin.z + AxisX.z * off.x - AxisY.z * off.y + ToGround.z * s);
}
return float3(high, min(farthest, 900000.0), 0.0);
"""

# The pattern of looks is turned from pixel to pixel, or bars of a roof leave fine lines in the soft shadow.
PITCH = ("""
float3 place = float3((UV - 0.5) * PitchSize.xy, 0.0);
float turn = 6.2831853 * frac(52.9829189 * frac(dot(floor(UV * float2(4096.0, 2776.0)), float2(0.06711056, 0.00583715))));
""" + SEEN.replace("ROOM", "12.0") + SOFT.replace("SEARCH", "128").replace("FILTER", "128").replace("* 2.399963", "* 2.399963 + turn"))

LIGHT = """
float3 place = WorldPos;
// Grass, players and goals: whatever shades a place above the pitch also shades the spot where the same ray of the sun meets the grass.
float3 below = place + ToGround.xyz * (max(place.z, 0.0) / max(-ToGround.z, 0.05));
if (place.z > -20.0 && place.z < 320.0 && all(abs(below.xy) < PitchSize.xy * 0.5 - 60.0)
    && (place.z < 30.0 || (all(abs(place.xy) < Inside.xy) && all(abs(below.xy) < Inside.xy))))
    return PitchShade.SampleLevel(PitchShadeSampler, below.xy / PitchSize.xy + 0.5, 0).r;
""" + SEEN.replace("ROOM", "5.0") + SOFT.replace("SEARCH", "24").replace("FILTER", "24")


def picture(mat, name: str, y: int):
    node = mel.create_material_expression(mat, unreal.MaterialExpressionTextureObjectParameter, -700, y)
    node.set_editor_property("parameter_name", name)
    node.set_editor_property("texture", unreal.load_asset("/Engine/EngineResources/Black"))
    node.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_COLOR)
    return node, ""


def build(name: str, domain, pictures, kind: str, code: str) -> None:
    mat = new_material(name)
    mat.set_editor_property("material_domain", domain)
    pins = {}
    if domain == DOMAIN.MD_SURFACE:
        mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_UNLIT)
        pins["UV"] = (uv(mat, 0, -700, -100), "")
    else:
        pins["WorldPos"] = (mel.create_material_expression(mat, unreal.MaterialExpressionWorldPosition, -700, -100), "")
    for i, texture in enumerate(pictures):
        pins[texture] = picture(mat, texture, 100 * i)
    for i, vector in enumerate(("Origin", "AxisX", "AxisY", "ToGround", "PitchSize", "Inside")):
        pins[vector] = (scene.make_vector_param(mat, vector, (0.0, 0.0, 0.0, 0.0), -700, 300 + 140 * i), "")
    pins["SizeCm"] = (scene.make_scalar_param(mat, "SizeCm", 26000.0, -700, 1200), "")
    node = custom(mat, -250, 200, kind, pins, code, name)
    if not mel.connect_material_property(node, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR):
        raise RuntimeError(f"{name}: the light was not connected")
    finish(mat)
    unreal.log(f"[SunShadow] {name} built, {mel.get_statistics(mat).num_pixel_shader_instructions} instructions")


if __name__ == "__main__":
    build("M_SunShadowAreas", DOMAIN.MD_SURFACE, ["ShadowDepth"], "FLOAT3", AREAS)
    build("M_SunShadowPitch", DOMAIN.MD_SURFACE, ["ShadowDepth", "ShadowAreas"], "FLOAT1", PITCH)
    build("M_SunShadow", DOMAIN.MD_LIGHT_FUNCTION, ["ShadowDepth", "ShadowAreas", "PitchShade"], "FLOAT1", LIGHT)
