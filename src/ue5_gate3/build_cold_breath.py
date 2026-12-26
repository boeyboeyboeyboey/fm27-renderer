"""Build only the material of the players' breath, M_ColdBreath in the plugin's own Content folder. Changes nothing else.

    UnrealEditor-Cmd.exe FM27Gate2.uproject -run=pythonscript -script=<this file>
"""
import sys
from pathlib import Path

import unreal

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_gate3_live_scene as scene
from build_goal_net import PROP, custom, finish, mel, new_material, uv


def build_breath() -> None:
    """One puff is one flat square (the engine's plane) that faces the camera, with three numbers of its own: a seed for its shape, its age
    from 0 to 1 and how solid it is. Young puffs are round and even, old ones tear into wisps and fade."""
    mat = new_material("M_ColdBreath")
    mat.set_editor_property("blend_mode", unreal.BlendMode.BLEND_TRANSLUCENT)
    mat.set_editor_property("translucency_lighting_mode", unreal.TranslucencyLightingMode.TLM_VOLUMETRIC_NON_DIRECTIONAL)
    mat.set_editor_property("two_sided", True)
    mat.set_editor_property("used_with_instanced_static_meshes", True)
    own = {}
    for k, name in enumerate(("Seed", "Age", "Solid")):
        node = mel.create_material_expression(mat, unreal.MaterialExpressionPerInstanceCustomData, -1100, -100 + 90 * k)
        node.set_editor_property("data_index", k)
        across = mel.create_material_expression(mat, unreal.MaterialExpressionVertexInterpolator, -900, -100 + 90 * k)
        if not mel.connect_material_expressions(node, "", across, ""):
            raise RuntimeError("no input on VertexInterpolator")
        own[name] = (across, "")
    where = mel.create_material_expression(mat, unreal.MaterialExpressionWorldPosition, -900, 420)
    time = mel.create_material_expression(mat, unreal.MaterialExpressionTime, -900, 520)
    solid = custom(mat, -500, 100, "FLOAT1", {"UV": (uv(mat, 0, -900, 300), ""), "Where": (where, ""), "Time": (time, "")} | own, """
        struct Noise {
            float h(float3 p) { p = frac(p * float3(0.1031, 0.1030, 0.0973)); p += dot(p, p.yxz + 33.33); return frac((p.x + p.y) * p.z); }
            float v(float3 p) { float3 i = floor(p), f = frac(p); f = f * f * (3.0 - 2.0 * f);
                return lerp(lerp(lerp(h(i), h(i + float3(1, 0, 0)), f.x), lerp(h(i + float3(0, 1, 0)), h(i + float3(1, 1, 0)), f.x), f.y),
                            lerp(lerp(h(i + float3(0, 0, 1)), h(i + float3(1, 0, 1)), f.x), lerp(h(i + float3(0, 1, 1)), h(i + 1.0), f.x), f.y), f.z); }
        } n;
        // The pattern lies in the air, the same for all puffs there. With one of its own for every puff they averaged out to a smooth ball.
        float3 q = Where / 8.5 - float3(0.35, 0.20, 0.55) * Time;
        float big = n.v(q);
        float mid = n.v(q * 2.3 + 1.7 * big + 5.1);
        float fine = n.v(q * 5.1 + 1.3 * mid + 9.4);
        float2 c = (UV - 0.5) * 2.0;
        c += float2(big - 0.5, mid - 0.5) * lerp(0.5, 1.1, Age);        // no round edge
        float body = pow(saturate(1.0 - dot(c, c)), 1.5);
        float cloud = 0.50 * big + 0.32 * mid + 0.18 * fine;
        float wisp = smoothstep(lerp(0.22, 0.44, Age), lerp(0.62, 0.74, Age), cloud);
        float fade = smoothstep(0.0, 0.06, Age) * pow(1.0 - Age, 1.4);
        return saturate(0.80 * Solid * body * wisp * fade);
    """, "BreathSolid")
    soft = mel.create_material_expression(mat, unreal.MaterialExpressionDepthFade, -200, 100)     # no hard cut where a puff meets a face
    soft.set_editor_property("fade_distance_default", 9.0)
    if not (mel.connect_material_expressions(solid, "", soft, "Opacity") or mel.connect_material_expressions(solid, "", soft, "InOpacity")):
        raise RuntimeError("no input on DepthFade")
    white = mel.create_material_expression(mat, unreal.MaterialExpressionConstant3Vector, -300, -200)
    white.set_editor_property("constant", unreal.LinearColor(0.90, 0.93, 0.97, 1.0))
    mel.connect_material_property(white, "", PROP.MP_BASE_COLOR)
    mel.connect_material_property(soft, "", PROP.MP_OPACITY)
    finish(mat)


if __name__ == "__main__":
    build_breath()
    unreal.log("[ColdBreath] built")
