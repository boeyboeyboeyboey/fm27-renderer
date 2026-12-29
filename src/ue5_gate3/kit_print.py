"""What is printed on a kit: the number on the back, the player's name above it and the small number on the shorts. Text of the KitPrint node in
build_kit_cloth_material (build_gate3_live_scene.py). The names come from a texture the plugin draws for each match
(FM27LiveBridgeActor_ShirtNames.cpp): 2 columns of 1024 x 104 pixels, capitals 60 high, one field per player. Where a dark print would be lost on
a dark stripe the plugin asks for a thin line around it (PrintLine, alpha 1), as real shirts have it.

Sizes: UEFA Equipment Regulations, articles 10 and 11: number on the back 25 to 35 cm, on the shorts 10 to 15 cm, letters up to 7.5 cm."""

KIT_PRINT_HLSL = """
struct KitPrinter {
    // All prints: x = the print, y = the line around it: is there print within reach? Far away the line fades out before it thickens the letters
    float edge;
    float around(Texture2D T, SamplerState S, float2 uv, float texels, float2 reach) {
        if (edge < 0.5) return 0.0;
        float lod = log2(max(texels, 1.0));
        float ink = 0.0;
        for (int i = 0; i < 12; i++) {
            float2 way;
            sincos(i * 0.5235988, way.x, way.y);
            ink = max(ink, T.SampleLevel(S, uv + way * reach, max(lod, 0.5)).r);
        }
        return smoothstep(0.25, 0.75, ink) * saturate(1.0 - 0.5 * (lod - 2.5));
    }
    float2 digit(Texture2D T, SamplerState S, float2 cell, int d, float2 gx, float2 gy) {
        float2 uv = (float2(d % 4, d / 4) + 0.5 + cell) * 0.25;
        return abs(cell.x) < 0.5 && abs(cell.y) < 0.5 ? float2(T.SampleGrad(S, uv, gx, gy).r, around(T, S, uv, 1024.0 * max(length(gx), length(gy)), float2(6.0, 6.0) / 1024.0)) : float2(0.0, 0.0);
    }
    // q: place from the middle of the number in digit heights, right and down, dx and dy its change from pixel to pixel
    float2 number(Texture2D T, SamplerState S, float2 q, int num, float2 dx, float2 dy) {
        // Ink width / height of each digit in T_ShirtNumbers_Atlas (printed by generate_shirt_numbers_atlas).
        const float inkW[10] = { 0.582, 0.312, 0.596, 0.601, 0.673, 0.582, 0.577, 0.572, 0.620, 0.577 };
        int ones = num % 10;
        int tens = num / 10;
        float wO = inkW[ones];
        float wT = (tens > 0) ? inkW[tens] + 0.09 : 0.0;
        float total = wO + wT;
        float2 cell = q * 0.8125;                 // a digit fills 208 of its 256 px cell
        dx *= 0.8125 * 0.25;
        dy *= 0.8125 * 0.25;
        float2 ink = digit(T, S, cell - float2((total - wO) * 0.5, 0.0) * 0.8125, ones, dx, dy);
        return tens > 0 ? max(ink, digit(T, S, cell + float2((total - wT + 0.09) * 0.5, 0.0) * 0.8125, tens, dx, dy)) : ink;
    }
    // p: place from the middle of the name in letter heights
    float2 name(Texture2D T, SamplerState S, float2 p, float2 dx, float2 dy, int slot, float squeeze) {
        const float2 perLetter = float2(60.0 / 1024.0 * squeeze, 60.0 / 104.0);
        p.y -= 0.03 * p.x * p.x;                    // a slight arch, both ends lower
        float2 cell = p * perLetter;
        if (abs(cell.x) >= 0.5 || abs(cell.y) >= 0.5) return float2(0.0, 0.0);
        const float2 perCell = float2(0.5, 1.0 / 25.0);
        float2 gx = dx * perLetter * perCell;
        float2 gy = dy * perLetter * perCell;
        float2 uv = (float2(slot % 2, slot / 2) + 0.5 + cell) * perCell;
        float ink = T.SampleGrad(S, uv, gx, gy).r;
        // Larger on the screen than in the texture: a sharp edge instead of a soft one
        float texels = max(length(gx * float2(2048.0, 2600.0)), length(gy * float2(2048.0, 2600.0)));
        return float2(saturate((ink - 0.5) / clamp(texels, 0.3, 1.0) + 0.5), around(T, S, uv, texels, float2(5.0 * squeeze, 5.0) / float2(2048.0, 2600.0)));
    }
};
KitPrinter printer;
printer.edge = PrintLine.a * saturate(max(NameSlot, 0.0) + ShortsNumber);      // none with r.FM27.ShirtNames 0
float2 inks = float2(0.0, 0.0);
float onShorts = 0.0;
int num = (int)floor(ShirtNumber + 0.5);
// The back panel is upside down in the kit template, so right and down (seen from behind) are -u and -v.
// The digits are 124 template pixels tall, about 24 cm. The width undoes how the shirt squeezes the picture sideways: 1.02 when it is
// projected, 1.17 when it goes around the body (about 605 template pixels a metre across, 517 down).
float wide = lerp(1.02, 1.17, step(0.5, PrintLayout));
float2 q = float2(0.5 - UV.x, 0.329 - UV.y) * 1024.0 / (float2(wide, 1.0) * 124.0); // in digit heights
float2 qx = ddx(q);
float2 qy = ddy(q);
if (num > 0 && num < 100) {
    inks = printer.number(NumTex, NumTexSampler, q, num, qx, qy);
    // On the front of one leg, above the maker's badge: 48 template pixels, about 12 cm
    float2 s = (UV - float2(0.748, 0.893)) * 1024.0 / 48.0;
    float2 sx = ddx(UV) * 1024.0 / 48.0;
    float2 sy = ddy(UV) * 1024.0 / 48.0;
    if (ShortsNumber > 0.5 && all(abs(s) < float2(1.0, 0.6))) {
        onShorts = printer.number(NumTex, NumTexSampler, s, num, sx, sy).x;
    }
}
// Letters of 5.4 cm, 6 cm above the number. How far to the side a letter stands comes from the body at rest (BodyPos, cm, the player looks along
// +y): the kit's picture is laid unevenly over the shoulder blades, which made some letters wide and others lean.
const float letters = 5.4 / 24.0;
float2 onName = float2(-BodyPos.x / 5.4, (q.y + 0.5 + 6.0 / 24.0) / letters + 0.5);
float2 nx = ddx(onName);
float2 ny = ddy(onName);
int slot = (int)floor(NameSlot + 0.5);
if (slot > 0 && abs(0.5 - UV.x) < 0.17) {      // only the back: the socks lie at the same height of the picture
    inks = max(inks, printer.name(NameTex, NameTexSampler, onName, nx, ny, slot - 1, max(NameSqueeze, 1.0)));
}
float around = inks.y * printer.edge;
float3 art = saturate(lerp(lerp(lerp(KitCol, PrintLine.rgb, around), NumberColor, inks.x), ShortsNumberColor, onShorts));
float print = max(max(inks.x, around), onShorts);
"""
