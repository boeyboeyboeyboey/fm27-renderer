"""Build only the material of the water thrown up by ball and boots, M_WaterSpray in the plugin's own Content folder. Changes nothing else.

    UnrealEditor-Cmd.exe FM27Gate2.uproject -run=pythonscript -script=<this file>
"""
import sys
from pathlib import Path

import unreal

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_goal_net import PROP, custom, finish, mel, new_material, uv


def build_spray() -> None:
    """One card stands on the grass where the water was hit and faces the camera. Every drop in it flies its own path: at the time t a place p
    belongs to the drop that was thrown with v = (p + g t t / 2) / t, so a fixed pattern of throws gives drops that fly out and fall back.
    Drawn after the edge smoothing, which would smear the drops. Nothing is lit or hidden by depth there, so both are done here."""
    mat = new_material("M_WaterSpray")
    mat.set_editor_property("blend_mode", unreal.BlendMode.BLEND_TRANSLUCENT)
    mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_UNLIT)
    mat.set_editor_property("translucency_pass", unreal.MaterialTranslucencyPass.MTP_AFTER_MOTION_BLUR)
    mat.set_editor_property("use_translucency_vertex_fog", False)
    mat.set_editor_property("two_sided", True)
    mat.set_editor_property("used_with_instanced_static_meshes", True)
    own = {}
    for k, name in enumerate(("Seed", "Sec", "Lean", "Power", "Amount", "Length")):
        node = mel.create_material_expression(mat, unreal.MaterialExpressionPerInstanceCustomData, -1100, -100 + 90 * k)
        node.set_editor_property("data_index", k)
        across = mel.create_material_expression(mat, unreal.MaterialExpressionVertexInterpolator, -900, -100 + 90 * k)
        if not mel.connect_material_expressions(node, "", across, ""):
            raise RuntimeError("no input on VertexInterpolator")
        own[name] = (across, "")
    behind = mel.create_material_expression(mat, unreal.MaterialExpressionSceneDepth, -900, 560)
    here = mel.create_material_expression(mat, unreal.MaterialExpressionPixelDepth, -900, 640)
    solid = custom(mat, -500, 100, "FLOAT1", {"UV": (uv(mat, 0, -900, 480), ""), "Behind": (behind, ""), "Here": (here, "")} | own, """
        struct Rand { float4 h(float3 p) { float4 q = frac(p.xyzx * float4(0.1031, 0.1030, 0.0973, 0.1099)); q += dot(q, q.wzxy + 33.33); return frac((q.xxyz + q.yzzw) * q.zywx); } } rnd;
        const float G = 981.0;
        float t = max(Sec, 0.012);
        // cm on the card, the same size as in FM27LiveBridgeActor_Spray.cpp (CardWide, CardHigh). The plane's u runs up, v across
        float2 p = float2((UV.y - 0.5) * (260.0 * Power + Length), UV.x * 75.0 * Power);
        float2 px = float2(length(float2(ddx(p.x), ddy(p.x))), length(float2(ddx(p.y), ddy(p.y))));
        float pix = max(max(px.x, px.y), 0.02);
        if (Behind < Here - 3.0) { return 0.0; }                              // a player in front of it hides it
        float turn = floor(Seed * 577.0), seen = 0.0;
        // Cell of the pattern in cm/s, smallest and largest drop in cm. Chosen with recordings of real spray beside it
        const float3 Kind[4] = { float3(6.5, 0.08, 0.14), float3(9.0, 0.10, 0.20), float3(13.0, 0.13, 0.28), float3(19.0, 0.18, 0.42) };
        for (int i = 0; i < 4; i++)
        {
            float cell = Kind[i].x * Power;
            // Behind a rolling ball the four kinds start at four places of the way, so the pieces of the trail join up
            float2 v = float2(p.x - Length * (frac(Seed * 7.13 + 0.25 * i) - 0.5), p.y + 0.5 * G * t * t) / t;
            float2 id = floor(v / cell);
            float4 h = rnd.h(float3(id + 57.0, floor(Seed * 911.0) + 31.0 * i));
            float2 thrown = (id + 0.08 + 0.84 * h.xy) * cell;
            float2 q = (thrown - float2(Lean * 90.0 * Power, 0.0)) / (Power * float2(105.0, 118.0));
            // Thrown out in strands, not evenly
            float a = atan2(q.y, q.x) * 3.4 + 11.0, ia = floor(a), f = smoothstep(0.0, 1.0, a - ia);
            float strand = lerp(rnd.h(float3(ia, turn, 0.0)).x, rnd.h(float3(ia + 1.0, turn, 0.0)).x, f);
            float many = Amount * 1.25 * exp(-1.25 * pow(max(length(q), 0.0001), 1.6)) * smoothstep(0.08, 0.45, q.y) * (0.25 + 1.1 * strand);
            float2 fly = float2(thrown.x, thrown.y - G * t);
            float speed = max(length(fly), 1.0);
            float2 along = fly / speed, d = (v - thrown) * t;
            float r = lerp(Kind[i].y, Kind[i].z, h.w * h.w);
            float wide = max(r, 0.6 * pix);                                   // never thinner than a pixel, but fainter
            float reach = max(abs(dot(d, along)) - 0.002 * speed, 0.0);       // a streak of 1/250 s
            float off = dot(d, float2(-along.y, along.x));
            float drop = smoothstep(1.0, 0.35, length(float2(reach, off)) / wide) * (r / wide) * step(h.z + 0.004, many);      // h can be exactly 0 on the graphics card
            float mean = saturate(many) * 2.0 * r * (0.004 * speed + 2.0 * r) / (cell * cell * t * t);      // what the drops cover on average
            seen += lerp(drop, saturate(mean), smoothstep(1.2, 2.6, pix / (cell * t)));
        }
        // Right after the hit a dense sheet of water at the ground, made of grains, with a ragged foot
        float4 g = rnd.h(float3(floor(p / max(0.5, 1.2 * pix)) + 211.0, turn));
        float2 s = p / (Power * float2(10.0 + 150.0 * t, 4.0 + 70.0 * t) + float2(0.4 * Length, 0.0)) - float2(Lean * 0.35, 0.0);
        seen += Amount * 0.75 * exp(-1.7 * dot(s, s)) * exp(-16.0 * t) * lerp(0.1, 1.0, g.x * g.x) * smoothstep(0.0, 2.2, p.y + 1.6 * g.y);
        // From far away the drops are finer than the picture: together they stay a pale smear, as on TV
        seen *= 1.0 + 1.6 * smoothstep(0.3, 0.7, pix);
        return min(saturate(seen) * smoothstep(0.60, 0.42, t) * lerp(0.35, 1.0, smoothstep(0.01, 0.06, t)), 0.92);      // at first all drops are in one place
    """, "SpraySolid")
    # As bright as wet white cloth in the picture that is shown, by day and under floodlights
    bright = mel.create_material_expression(mat, unreal.MaterialExpressionEyeAdaptationInverse, -500, -100)
    white = custom(mat, -300, -200, "FLOAT3", {"Bright": (bright, "")}, "return float3(0.82, 0.86, 0.90) * Bright;", "SprayColour")
    mel.connect_material_property(white, "", PROP.MP_EMISSIVE_COLOR)
    mel.connect_material_property(solid, "", PROP.MP_OPACITY)
    finish(mat)


if __name__ == "__main__":
    build_spray()
    unreal.log("[WaterSpray] built")
