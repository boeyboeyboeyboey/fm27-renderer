"""Build only the material of the earth, grass and rubber thrown up by boots and slides, M_TurfBits in the plugin's own Content folder. Changes
nothing else.

    UnrealEditor-Cmd.exe FM27Gate2.uproject -run=pythonscript -script=<this file>
"""
import sys
from pathlib import Path

import unreal

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_goal_net import PROP, custom, finish, mel, new_material, uv


def build_bits() -> None:
    """The same idea as the water in build_water_spray.py: a card stands on the grass, every bit in it has its own throw and falls back.
    What = 0 pieces of a good pitch, 1 clods from a muddy one, 2 rubber crumbs of artificial grass, 3 a step on a good pitch, 4 snow."""
    mat = new_material("M_TurfBits")
    mat.set_editor_property("blend_mode", unreal.BlendMode.BLEND_TRANSLUCENT)
    mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_UNLIT)
    mat.set_editor_property("translucency_pass", unreal.MaterialTranslucencyPass.MTP_AFTER_MOTION_BLUR)
    mat.set_editor_property("use_translucency_vertex_fog", False)
    mat.set_editor_property("two_sided", True)
    mat.set_editor_property("used_with_instanced_static_meshes", True)
    own = {}
    for k, name in enumerate(("Seed", "Sec", "Lean", "Power", "Amount", "Length", "What")):
        node = mel.create_material_expression(mat, unreal.MaterialExpressionPerInstanceCustomData, -1100, -100 + 90 * k)
        node.set_editor_property("data_index", k)
        across = mel.create_material_expression(mat, unreal.MaterialExpressionVertexInterpolator, -900, -100 + 90 * k)
        if not mel.connect_material_expressions(node, "", across, ""):
            raise RuntimeError("no input on VertexInterpolator")
        own[name] = (across, "")
    behind = mel.create_material_expression(mat, unreal.MaterialExpressionSceneDepth, -900, 560)
    here = mel.create_material_expression(mat, unreal.MaterialExpressionPixelDepth, -900, 640)
    # Colour already multiplied by its cover: rgb, a
    bits = custom(mat, -500, 100, "FLOAT4", {"UV": (uv(mat, 0, -900, 480), ""), "Behind": (behind, ""), "Here": (here, "")} | own, """
        struct Rand { float4 h(float3 p) { float4 q = frac(p.xyzx * float4(0.1031, 0.1030, 0.0973, 0.1099)); q += dot(q, q.wzxy + 33.33); return frac((q.xxyz + q.yzzw) * q.zywx); }
            float smooth01(float2 p, float k)
            {
                float2 i = floor(p), f = p - i; f = f * f * (3.0 - 2.0 * f);
                return lerp(lerp(h(float3(i, k)).x, h(float3(i + float2(1, 0), k)).x, f.x), lerp(h(float3(i + float2(0, 1), k)).x, h(float3(i + 1.0, k)).x, f.x), f.y);
            } } rnd;
        const float G = 981.0;
        float t = max(Sec, 0.012);
        // cm on the card, the same size as in FM27LiveBridgeActor_Spray.cpp (CardWide, CardHigh). The plane's u runs up, v across
        float2 p = float2((UV.y - 0.5) * (340.0 * Power + Length), UV.x * 130.0 * Power);
        float2 px = float2(length(float2(ddx(p.x), ddy(p.x))), length(float2(ddx(p.y), ddy(p.y))));
        float w = 0.7 * max(max(px.x, px.y), 0.02);
        if (Behind < Here - 3.0) { return 0.0; }                              // a player in front of it hides it
        int what = (int)round(What);
        // Cell of the pattern in cm/s, smallest and largest half size in cm, how many. Numbers chosen beside match photos
        const float4 Kind[15] = { float4(6, 0.16, 0.46, 2.2), float4(14, 0.35, 1.2, 1.7), float4(38, 1.0, 4.8, 0.85),
                                  float4(17, 0.25, 0.8, 1.3), float4(30, 0.6, 2.4, 1.2), float4(52, 1.4, 6.0, 1.0),
                                  float4(2.2, 0.12, 0.22, 3.0), float4(3.0, 0.13, 0.24, 2.6), float4(4.5, 0.15, 0.30, 2.0),
                                  float4(6, 0.12, 0.32, 1.4), float4(14, 0.25, 0.8, 1.0), float4(34, 0.4, 1.5, 0.4),
                                  float4(5, 0.12, 0.40, 2.6), float4(12, 0.3, 1.1, 1.5), float4(32, 0.7, 2.8, 0.5) };
        // How fast it flies to the sides and up in cm/s, share of blades, green on the clods
        const float4 Way[5] = { float4(115, 170, 0.42, 0.30), float4(120, 190, 0.05, 0.0), float4(30, 185, 0.0, 0.0), float4(70, 140, 0.60, 0.15), float4(110, 160, 0.0, 0.0) };
        const float3 Earth = what == 4 ? float3(0.55, 0.58, 0.64) : what == 2 ? float3(0.018, 0.018, 0.020) : float3(0.086, 0.065, 0.047), Leaf = float3(0.085, 0.145, 0.038);
        float4 F = Way[what];
        bool slideOnRubber = what == 2 && Length > 1.0;
        if (slideOnRubber) { F.x *= 1.0 + 0.012 * Length; }                 // along its whole way, not in three columns
        float take = floor(Seed * 911.0);
        float4 sum = 0.0;
        for (int i = 0; i < 3; i++)
        {
            float4 K = Kind[what * 3 + i];
            if (slideOnRubber) { K.xyz *= float3(2.2, 1.8, 1.8); }          // fewer and larger, spread that far fine ones look like smoke
            float cell = K.x * (what == 2 ? 1.0 : Power);                      // rubber is as dense in a hard slide as behind a step
            float2 v = float2(p.x - Length * (frac(Seed * 7.13 + 0.33 * i) - 0.5), p.y + 0.5 * G * t * t) / t;      // a slide throws them up along its way
            float2 id; id.x = floor(v.x / cell);
            float shift = rnd.h(float3(id.x + 91.0, 7.0 + i, take)).x;         // columns shifted, so there are no rows
            id.y = floor(v.y / cell + shift);
            float4 h = rnd.h(float3(id + 57.0, take + 31.0 * i)), g = rnd.h(float3(id + float2(157.0, 257.0), take + 31.0 * i));
            float2 thrown = float2(id.x + 0.3 + 0.4 * h.x, id.y - shift + 0.3 + 0.4 * h.y) * cell;
            float2 q = (thrown - float2(Lean * 0.9 * F.x * Power, 0.0)) / (Power * F.xy);
            float many = Amount * K.w * exp(-1.1 * pow(max(length(q), 0.0001), 1.7)) * smoothstep(0.02, 0.25, q.y);
            if (h.z + 0.004 >= many) { continue; }
            float r = min(lerp(K.y, K.z, h.w * h.w), 0.34 * cell * t);
            float2 d = (v - thrown) * t;
            float spin = 6.283 * g.x + (g.y - 0.5) * 26.0 * t, cs = cos(spin), sn = sin(spin);
            float2 u = float2(d.x * cs + d.y * sn, d.y * cs - d.x * sn);
            bool blade = g.z < F.z;
            if (blade) { r = min(r, 0.9); }                                 // 5 cm long at most
            float2 shape = blade ? float2(2.8, 0.27) : float2(1.15, 0.50 + 0.35 * g.w);
            // Clods are ragged and crumbly: noise moves their edge and makes light and dark inside, and green where grass still hangs on them
            float rough = 1.0, inside = 1.0;
            float3 col = lerp(Leaf, float3(0.32, 0.28, 0.11), g.w * g.w);     // blades, some of them dry
            if (!blade)
            {
                float of = floor(g.z * 50.0) + 3.0;
                float2 at = u / max(r, 0.01);
                float fine = rnd.smooth01(at * 4.1 + 80.0, of);
                rough = 0.55 + 0.75 * rnd.smooth01(at * 1.5 + 40.0, of) + 0.45 * fine;
                inside = 0.55 + 0.9 * fine;
                col = F.w > 0.0 ? lerp(Earth, Leaf, smoothstep(0.60, 0.68, rnd.smooth01(at * 1.9 + 120.0, of) + F.w - 0.15)) : Earth;
            }
            float gap = length(u / shape) - r * rough;
            // Smaller than a pixel: fainter, but as many times as there are bits in this pixel
            float together = max(1.0, w / (0.7 * cell * t));
            float cover = saturate(0.5 - gap / (2.0 * w)) * min(1.0, r * r * shape.x * shape.y / (0.6 * w * w) * together * together);
            col *= (0.65 + 0.75 * saturate(0.5 + 0.5 * d.y / max(r, 0.01))) * (0.75 + 0.5 * g.w) * inside;
            sum = float4(sum.rgb * (1.0 - cover) + col * cover, sum.a * (1.0 - cover) + cover);
        }
        return sum * smoothstep(0.95, 0.75, t);
    """, "TurfBits")
    bright = mel.create_material_expression(mat, unreal.MaterialExpressionEyeAdaptationInverse, -500, -100)
    colour = custom(mat, -200, -100, "FLOAT3", {"Bits": (bits, ""), "Bright": (bright, "")}, "return Bits.rgb / max(Bits.a, 0.001) * Bright;", "BitsColour")
    cover = custom(mat, -200, 100, "FLOAT1", {"Bits": (bits, "")}, "return saturate(Bits.a);", "BitsCover")
    mel.connect_material_property(colour, "", PROP.MP_EMISSIVE_COLOR)
    mel.connect_material_property(cover, "", PROP.MP_OPACITY)
    finish(mat)


if __name__ == "__main__":
    build_bits()
    unreal.log("[TurfBits] built")
