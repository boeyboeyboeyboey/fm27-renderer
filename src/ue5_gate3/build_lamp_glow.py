"""Build only M_LampGlow in the plugin's own Content folder: the white point and the soft glow of a floodlight. Changes nothing else.

    UnrealEditor-Cmd.exe FM27Gate2.uproject -run=pythonscript -script=<this file>
"""
import sys
from pathlib import Path

import unreal

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_gate3_live_scene as scene
from build_goal_net import PROP, custom, finish, mel, new_material, uv

LENS = """
        float3 toEye = Eye - float3(X, Y, Z);
        float dist = max(length(toEye), 1.0);
        toEye /= dist;
        float zoom = abs(ResolvedView.ViewToClip[1][1]);
        float pixel = 2.0 * dist / (zoom * ResolvedView.ViewSizeAndInvSize.y);
        float own = 0.36 * Wide;                                   // the glass is narrower than its housing
        float core = max(own, 1.1 * pixel);                        // never thinner than the picture can hold
        // The glow is a few lamps wide, wider in rain, and never more than a tenth of the picture's height
        float reach = max(min(lerp(7.0, 11.0, Wet) * own, 0.1 * dist / zoom), 4.0 * core);
"""


def build_glow() -> None:
    """One lamp is one flat square with seven numbers of its own: where it is, how wide, and where it points. The square turns to the camera
    and grows for the glow. It is drawn over everything and asks the depth picture itself whether the lamp can be seen: the glow arises in the
    lens of the camera, so the roof above the lamp must not cut it."""
    mat = new_material("M_LampGlow")
    mat.set_editor_property("blend_mode", unreal.BlendMode.BLEND_ADDITIVE)
    mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_UNLIT)
    mat.set_editor_property("two_sided", True)
    mat.set_editor_property("disable_depth_test", True)
    mat.set_editor_property("used_with_instanced_static_meshes", True)
    own = {}
    for k, name in enumerate(("X", "Y", "Z", "Wide", "AimX", "AimY", "AimZ")):
        node = mel.create_material_expression(mat, unreal.MaterialExpressionPerInstanceCustomData, -1500, 90 * k)
        node.set_editor_property("data_index", k)
        own[name] = (node, "")
    here = mel.create_material_expression(mat, unreal.MaterialExpressionWorldPosition, -1500, 700)
    here.set_editor_property("world_position_shader_offset", unreal.WorldPositionIncludedOffsets.WPT_EXCLUDE_ALL_SHADER_OFFSETS)
    eye = mel.create_material_expression(mat, unreal.MaterialExpressionCameraPositionWS, -1500, 800)
    wet = scene.make_scalar_param(mat, "Wet", 0.0, -1500, 900)
    common = {k: own[k] for k in ("X", "Y", "Z", "Wide")} | {"Eye": (eye, ""), "Wet": (wet, "")}
    move = custom(mat, -900, 0, "FLOAT3", common | {"UV": (uv(mat, 0, -1300, 1000), ""), "Here": (here, "")}, LENS + """
        float3 side = normalize(cross(float3(0.0, 0.0, 1.0), toEye) + float3(1e-5, 0.0, 0.0));
        float3 up = cross(toEye, side);
        float2 c = (UV - 0.5) * 2.0;
        return float3(X, Y, Z) + reach * (c.x * side + c.y * up) - Here;
    """, "LampCard")
    mel.connect_material_property(move, "", PROP.MP_WORLD_POSITION_OFFSET)
    # Worked out once per corner: how wide the glow is in lamps, how much the lamp looks at the camera, how much light a pixel of it has left
    facts = custom(mat, -900, 240, "FLOAT3", common | {k: own[k] for k in ("AimX", "AimY", "AimZ")}, LENS + """
        return float3(reach / core, dot(float3(AimX, AimY, AimZ), toEye), saturate(own * own / (core * core)));
    """, "LampFacts")
    # Where the middle of the lamp is in the picture, how far away, and how much of the picture's height half of it takes
    place = custom(mat, -900, 420, "FLOAT4", common | {"RoofCut": (scene.make_vector_param(mat, "RoofCut", (-1e6, 0.0, -1e6, 0.0), -1500, 1000), "RGBA")}, LENS + """
        float4 clip = mul(float4(float3(X, Y, Z) - Eye + ResolvedView.TranslatedWorldCameraOrigin.xyz, 1.0), ResolvedView.TranslatedWorldToClip);
        bool cut = Wide < 1.0 || (Y < RoofCut.x && Z > RoofCut.y) || (Y < RoofCut.z && Z > RoofCut.w);
        return float4(clip.xy / max(clip.w, 1.0) * float2(0.5, -0.5) + 0.5, cut ? -1.0 : clip.w, 0.25 * Wide * zoom / max(clip.w, 1.0));
    """, "LampOnScreen")
    across = []
    for node, y in ((facts, 240), (place, 420)):
        i = mel.create_material_expression(mat, unreal.MaterialExpressionVertexInterpolator, -600, y)
        if not mel.connect_material_expressions(node, "", i, ""):
            raise RuntimeError("no input on VertexInterpolator")
        across.append((i, ""))
    wide = mel.create_material_expression(mat, unreal.MaterialExpressionVertexInterpolator, -600, 560)
    if not mel.connect_material_expressions(own["Wide"][0], "", wide, ""):
        raise RuntimeError("no input on VertexInterpolator")
    # CalcSceneDepth is only there when the material uses the depth picture somewhere
    depth = mel.create_material_expression(mat, unreal.MaterialExpressionSceneDepth, -600, 660)
    seen = custom(mat, -400, 420, "FLOAT1", {"Place": across[1], "Wide": (wide, ""), "Depth": (depth, "")}, """
        // The middle of the lamp and four points around it: a lamp behind a beam loses its light bit by bit. Its own glass may stand in front.
        if (Place.z < 30.0) { return 0.0; }
        float2 step_ = Place.w * float2(ResolvedView.ViewSizeAndInvSize.y * ResolvedView.ViewSizeAndInvSize.z, 1.0);
        float2 off[5] = { float2(0, 0), float2(1, 0), float2(-1, 0), float2(0, 1), float2(0, -1) };
        float sum = 0.0;
        for (int k = 0; k < 5; ++k)
        {
            float2 at = clamp(Place.xy + off[k] * step_, 0.001, 0.999);
            sum += CalcSceneDepth(ViewportUVToBufferUV(at)) > Place.z - 0.8 * Wide - 25.0 ? 0.2 : 0.0;
        }
        // Outside the picture nobody can ask: there the glow goes out, slowly
        float2 edge = min(Place.xy, 1.0 - Place.xy);
        return sum * smoothstep(-0.04, 0.0, min(edge.x, edge.y)) + 0.0 * Depth;
    """, "LampSeen")
    bright = scene.make_scalar_param(mat, "Brightness", 1.0, -600, 760)
    glow = scene.make_scalar_param(mat, "Glow", 1.0, -600, 840)
    light = custom(mat, -100, 200, "FLOAT3", {"UV": (uv(mat, 0, -600, 120), ""), "Facts": across[0], "Seen": (seen, ""), "Wet": (wet, ""),
                                              "Brightness": (bright, ""), "Glow": (glow, "")}, """
        float d = length((UV - 0.5) * 2.0);
        float q = d * Facts.x;                                     // in lamps
        float face = saturate(Facts.y);
        float lit = smoothstep(-0.05, 0.30, Facts.y);              // from behind a lamp is dark
        float hot = pow(face, 45.0);                               // a floodlight has a narrow beam: only one that looks at the camera blinds it
        float glass = (1.0 - smoothstep(0.75, 1.25, q)) * lerp(1.8, 12.0, hot) * max(Facts.z, 0.35);
        float window = saturate(1.0 - d * d);
        float halo = window * window * (0.55 * exp(-0.9 * q) + 0.10 / (1.0 + 0.35 * q * q)) * lerp(0.16, 2.6, hot) * (1.0 + 0.9 * Wet) * max(Facts.z, 0.25);
        float3 cold = float3(0.88, 0.96, 1.10);
        return (glass * float3(0.97, 1.0, 1.03) + Glow * halo * cold) * lit * Seen * Brightness;
    """, "LampLight")
    mel.connect_material_property(light, "", PROP.MP_EMISSIVE_COLOR)
    finish(mat)


if __name__ == "__main__":
    build_glow()
    unreal.log("[LampGlow] built")
