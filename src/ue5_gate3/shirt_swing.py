"""How the kit material moves a shirt that swings (r.FM27.ShirtSwing). The plugin sends four points at the hem, front, back, left and right, as
offsets in the world (FM27LiveBridgeActor_ShirtSwing.cpp): three times 8 bits in one number, 0.1 cm each, and the place of the hips. Only the lower 40 cm of the shirt
move, as on films of real players. Text of two nodes in build_kit_cloth_material (build_gate3_live_scene.py)."""

_POINTS = """
struct ShirtSwinger {
    float3 point_(float packed_) {
        uint v = uint(round(packed_));
        return float3(v & 255u, (v >> 8) & 255u, (v >> 16) & 255u) * 0.1 - 12.7;
    }
    // Where this place of the kit picture would go if it were at the hem
    float3 way(float2 uv, float front, float4 p, float3 fromHips) {
        float side = smoothstep(0.02, 0.155, abs(uv.x - 0.5));
        float3 off = lerp(point_(front > 0.5 ? p.x : p.y), point_(uv.x > 0.5 ? p.z : p.w), side);
        // Never towards the body: the cloth lies on the shorts, what is left of the movement goes along them
        float2 away = normalize(fromHips.xy + float2(0.001, 0.0));
        off.xy -= away * min(dot(off.xy, away), 0.0);
        return off;
    }
    // 0 from 40 cm above the hem upwards, 1 at the hem. Front hem at pixel row 996 of 1024, back hem at 140
    float down(float2 uv, float front) {
        float y = uv.y * 1024.0;
        return saturate(front > 0.5 ? (y - 790.0) / 206.0 : (375.0 - y) / 235.0) * step(abs(uv.x - 0.5), 0.165);
    }
};
ShirtSwinger swinger;
float front = step(597.0 / 1024.0, UV.y);
float low = swinger.down(UV, front);
"""

MOVE_HLSL = _POINTS + """
if (Swing < 0.001 || low <= 0.0) { return float3(0.0, 0.0, 0.0); }
return swinger.way(UV, front, float4(SwingFront, SwingBack, SwingLeft, SwingRight), WPos - float3(HipX, HipY, HipZ)) * (pow(low, 1.8) * Swing);
"""

# The cloth leans where it stands off, or the light would not show the movement
LEAN_HLSL = _POINTS + """
if (Swing < 0.001 || low <= 0.0) { return BaseNrm; }
float off = dot(swinger.way(UV, front, float4(SwingFront, SwingBack, SwingLeft, SwingRight), WPos - float3(HipX, HipY, HipZ)), normalize(VNrm)) * Swing;
float slope = clamp(off * 1.8 * pow(low, 0.8) / 41.0, -0.45, 0.45);
return normalize(BaseNrm + float3(0.0, front > 0.5 ? -slope : slope, 0.0));
"""

SLOTS = {"SwingFront": 28, "SwingBack": 29, "SwingLeft": 30, "SwingRight": 31, "Swing": 32, "HipX": 33, "HipY": 34, "HipZ": 35}
