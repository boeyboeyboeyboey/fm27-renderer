"""Build only M_CrowdFans in the plugin's own Content folder: the material of the fans (build_crowd_vat_material) who dress for the weather.
Reads the two animation textures build_gate3_live_scene.py imported, changes nothing else.

    UnrealEditor-Cmd.exe FM27Gate2.uproject -run=pythonscript -script=<this file>
"""
import sys
from pathlib import Path

import unreal

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_gate3_live_scene as scene

# Cold, Warm and Wet are 0 to 1, all 0 = dressed as ever. Everyday 1 = plain clothes in the shares below, 0 = the twelve equal ones of before.
CLOTHES = {
    # What a fan wears, worked out the same way for the shape, the colour and the gloss
    "wear": """
        float coatPick = frac(PalSeed * 31.7 + SkinSeed * 7.3);
        float headPick = frac(SkinSeed * 41.3 + PalSeed * 17.9);
        float neckPick = frac(SkinSeed * 23.9 + PalSeed * 37.1);
        bool poncho = frac(PalSeed * 53.3 + SkinSeed * 11.9) < 0.62 * Wet * OpenSky;
        bool coat = coatPick < 0.97 * max(Cold, 0.6 * Wet);
        bool hood = poncho || (coat && headPick > 1.0 - max(0.10 * Cold, 0.40 * Wet));
        bool hat = !hood && headPick < 0.36 * Cold * Cold;
        bool sunCap = !hood && headPick < 0.14 * Warm;
        bool scarf = !poncho && neckPick < 0.26 * Cold;
        bool longScarf = scarf && frac(neckPick * 83.3) < 0.55;
""",
    # Four numbers per corner. The numbers of the corners are those of _build_spectator_mesh (prepare_phase3_crowd_assets.py)
    "parts": """
            float id = floor(UV.x * 256.0);
            float sleeve = ((id >= 90.0 && id <= 97.0) || (id >= 112.0 && id <= 119.0)) ? 1.0 : 0.0;    // forearm down to the wrist
            float height = (id >= 68.0 && id <= 79.0) ? 0.75 * fmod(id, 2.0) : ((id == 80.0) ? 1.0 : 0.0);  // of a hat, brim to top
            float where = (id >= 37.0 && id <= 48.0) ? 1.0 : ((id >= 90.0) ? -1.0 : 0.0);               // neck, arm, head
            if (id == 19.0 || id == 25.0 || id == 31.0) { where = 1.0; }                                // the middle of the chest, for a hanging scarf
            if (id >= 49.0 && id <= 67.0)                                                               // the face: 1 in front, 0 behind the ears
            {
                float turn = fmod(id - 49.0, 6.0);
                sleeve = (id == 67.0) ? 0.3 : ((turn < 0.5) ? 1.0 : ((turn < 1.5 || turn > 4.5) ? 0.6 : 0.0));
            }
            return float4(sleeve, fmod(id, 2.0), height, where);
            """,
    "shape": """
        // Thick cloth stands away from the body: a coat, a scarf, a hat, a hood. Rings of six corners around the middle of the fan.
        float id = floor(UV.x * 256.0);
        float turn = 0.0, wide = 0.0;
        if (id >= 13.0 && id <= 36.0) { turn = id - 13.0; wide = poncho ? 5.0 : (coat ? 2.4 : 0.0); }
        else if (id >= 37.0 && id <= 48.0) { turn = id - 37.0; wide = scarf ? 4.6 : ((poncho && id <= 42.0) ? 5.0 : ((coat || poncho) ? 2.4 : 0.0)); }
        else if (id >= 68.0 && id <= 79.0) { turn = floor((id - 68.0) * 0.5); wide = hood ? 2.6 : (hat ? 0.9 : 0.0); deltaCm.z += (hat && fmod(id, 2.0) > 0.5) ? 1.8 : 0.0; }
        else if (id >= 49.0 && id <= 66.0) { turn = id - 49.0; float side = fmod(turn, 6.0); wide = (hood && side > 1.5 && side < 4.5) ? 2.6 : 0.0; }
        else if (id == 80.0) { deltaCm.z += hat ? 2.6 : (hood ? 1.6 : 0.0); }
        turn *= 6.2831853 / 6.0;
        deltaCm.xy += wide * float2(cos(turn), -sin(turn));
        """,
    "color": """
        kitCol *= lerp(1.0, 1.33, saturate(FansLight));         // a white shirt reflects about 0.7 of the light, not 0.5
        if (wearsKit) { torsoCol = kitCol * shadeVar; }
        // Plain clothes as in a real stand: mostly black, navy and grey, and the light spots are white, grey and light blue. With twelve equal
        // shares, five of them red, brown and yellow, and all the skin the stands were brown: red against blue 1.8 in the sun, in photos 1.2.
        if (!wearsKit && Everyday > 0.5) {
            float4 plainPal[13] = { float4(0.018, 0.019, 0.022, 0.20), float4(0.020, 0.033, 0.070, 0.36), float4(0.055, 0.060, 0.068, 0.47), float4(0.050, 0.082, 0.150, 0.59),
                                    float4(0.045, 0.105, 0.250, 0.68), float4(0.270, 0.280, 0.295, 0.75), float4(0.500, 0.510, 0.520, 0.82), float4(0.200, 0.300, 0.430, 0.88),
                                    float4(0.110, 0.027, 0.036, 0.91), float4(0.185, 0.038, 0.042, 0.95), float4(0.026, 0.062, 0.042, 0.97), float4(0.068, 0.070, 0.044, 0.985),
                                    float4(0.180, 0.150, 0.105, 1.0) };
            float plainPick = frac(PalSeed * 38.9 + SkinSeed * 21.7);      // not coatHash: that one is tied to who wears a club shirt (17.13 = 3 x 5.71)
            float3 plainCol = plainPal[12].rgb;
            for (int k = 11; k >= 0; --k) { if (plainPick < plainPal[k].w) { plainCol = plainPal[k].rgb; } }
            torsoCol = plainCol * shadeVar;
        }
        // Warm: a good part of the plain clothes are light, and more club shirts come out from under the jackets
        float lightPick = frac(PalSeed * 47.3 + SkinSeed * 3.7);
        if (!wearsKit && lightPick < 0.52 * Warm) {
            float3 lightPal[8] = { float3(0.62, 0.62, 0.60), float3(0.60, 0.61, 0.62), float3(0.40, 0.41, 0.42), float3(0.24, 0.32, 0.46),
                                   float3(0.44, 0.39, 0.30), float3(0.40, 0.22, 0.21), float3(0.42, 0.34, 0.13), float3(0.26, 0.27, 0.29) };
            torsoCol = lightPal[clamp((int)floor(frac(lightPick * 61.7) * 8.0), 0, 7)] * shadeVar;
        } else if (!wearsKit && lightPick < 0.78 * Warm) {
            torsoCol = kitCol * shadeVar;
        }
        // Cold or rain: coats, mostly black, navy and grey. The number behind each colour is the share of the coats up to it.
        if (coat) {
            float4 coatPal[12] = { float4(0.012, 0.012, 0.014, 0.34), float4(0.012, 0.018, 0.040, 0.54), float4(0.040, 0.043, 0.048, 0.65), float4(0.100, 0.104, 0.110, 0.71),
                                   float4(0.042, 0.045, 0.026, 0.79), float4(0.050, 0.032, 0.022, 0.84), float4(0.018, 0.040, 0.028, 0.87), float4(0.065, 0.016, 0.022, 0.90),
                                   float4(0.230, 0.185, 0.125, 0.925), float4(0.030, 0.075, 0.180, 0.945), float4(0.300, 0.300, 0.300, 0.96), float4(0.000, 0.000, 0.000, 1.0) };
            float pick = frac(PalSeed * 29.7 + SkinSeed * 13.1);
            float3 coatCol = pri * 0.40;            // the last few in the club's colour
            for (int c = 10; c >= 0; --c) { if (pick < coatPal[c].w) { coatCol = coatPal[c].rgb; } }
            torsoCol = coatCol * shadeVar;
        }
        float3 headCol = hairCol;
        if (hood) {
            headCol = torsoCol * 0.85;
        } else if (hat || sunCap) {
            float pick = frac(headPick * 97.3);
            // A club in white has few white hats, most are in its darker colour
            float3 club = pri, trim = sec;
            if (priLum > 0.45 && dot(sec, float3(0.2126, 0.7152, 0.0722)) < priLum && frac(headPick * 37.7) < 0.80) { club = sec; trim = pri; }
            headCol = pick < 0.32 ? float3(0.014, 0.014, 0.017) : (pick < 0.46 ? float3(0.014, 0.022, 0.050) : (pick < 0.60 ? float3(0.110, 0.112, 0.118) : (pick < 0.88 ? club * 0.55 : trim * 0.40)));
            if (sunCap && pick < 0.32) { headCol = float3(0.60, 0.60, 0.58); }
            if (hat && Parts.z < 0.30) { headCol *= 0.55; }     // turned-up brim
        }
        // Scarves: a third plain and dark, the others in one club colour or, a few, in both
        float scarfPick = frac(neckPick * 47.9);
        float3 scarfCol = scarfPick < 0.34 ? float3(0.030, 0.032, 0.040) * (1.0 + 2.0 * frac(neckPick * 19.7))
            : (scarfPick < 0.68 ? pri * 0.40 : (scarfPick < 0.80 ? sec * 0.30 : (Parts.y > 0.5 ? pri * 0.42 : sec * 0.32)));
        if (longScarf && v > 0.25 && v <= 0.55 && Parts.w > 0.62) { torsoCol = scarfCol; }
        float3 bareCol = skinCol;
        if (Parts.w > 0.35) {           // neck
            if (scarf) { bareCol = scarfCol; } else if (coat || poncho) { bareCol = torsoCol * 0.9; }
        } else if (Parts.w < -0.35 && (coat || poncho)) {       // arm
            bareCol = Parts.x > 0.75 ? torsoCol : (neckPick > 1.0 - 0.45 * Cold ? float3(0.016, 0.016, 0.019) : skinCol);
        } else if (Parts.w < -0.35 && Parts.x > 0.75 && Everyday > 0.5 && frac(PalSeed * 61.3 + SkinSeed * 5.9) < (wearsKit ? 0.45 : 0.85) * (1.0 - Warm)) {
            bareCol = wearsKit ? float3(0.022, 0.026, 0.036) : torsoCol;   // long sleeves below 18 degrees, under a club shirt a dark pullover
        }
        if (hood && v > 0.55 && v <= 0.80 && Parts.w > -0.35 && Parts.w <= 0.35 && Parts.x < 0.35) { bareCol = headCol; }
        if (poncho) {                   // thin foil, what is under it still shows
            float tint = frac(PalSeed * 71.9);
            float3 foil = tint < 0.60 ? float3(0.55, 0.57, 0.54) : (tint < 0.82 ? float3(0.50, 0.51, 0.38) : float3(0.30, 0.39, 0.52));
            torsoCol = lerp(torsoCol, foil * lerp(0.70, 1.1, frac(PalSeed * 11.29)), 0.52);
            headCol = lerp(hairCol, foil, 0.45);
            if (Parts.w > 0.35 || (Parts.w < -0.35 && Parts.x > 0.75)) { bareCol = torsoCol; }
            else if (Parts.w > -0.35 && Parts.x < 0.35) { bareCol = lerp(skinCol * 0.6, foil, 0.45); }
        }
        float3 col = legCol;
        if (v > 0.80) {
            col = headCol;
        } else if (v > 0.55) {
            col = bareCol;
        } else if (v > 0.25) {
            col = torsoCol;
        }
        """,
}


def main() -> None:
    unreal.AssetRegistryHelpers.get_asset_registry().scan_paths_synchronous(["/FM27LiveBridge"])      # without it an existing material is not found
    textures = {key: unreal.load_asset(f"{scene.TEX_PKG}/{name}") for key, name in {"vat_pos": "T_Crowd_VAT_Pos", "vat_nrm": "T_Crowd_VAT_Nrm"}.items()}
    missing = [key for key, asset in textures.items() if asset is None]
    if missing:
        raise RuntimeError(f"not found: {missing}")
    scene.build_crowd_vat_material(textures, "/FM27LiveBridge/M_CrowdFans", CLOTHES)
    unreal.log("[CrowdFans] built")


if __name__ == "__main__":
    main()
