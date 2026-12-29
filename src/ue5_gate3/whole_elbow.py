"""The shirt bends around hanging arms, for the kit material (build_gate3_live_scene.py), switch r.FM27.WholeElbows.

A hanging arm lies partly inside the loose side of the shirt, and the cloth cut a round piece out of the elbow. The plugin sends the middle line
of both arms with their thickness (FM27LiveBridgeActor_ShirtArms.cpp), and every point of the shirt's body part inside an arm goes towards the
body until it lies outside. Points near the arm's outer side go less far, they are hidden inside it.

ShirtArms: one row per player, in the lower half the same for the picture before. Pixels 0 to 4 left arm, 5 to 9 right arm, from the upper arm to the
wrist, w = thickness in cm on the flat side. Pixel 10 the hips, w = 1000 for a player whose arms count. Pixel 11 the way from the hips to the neck.
Pixels 12 to 21 the direction in which the arm is widest, w = how much thicker it is there. Pixel 22 how much each arm hangs, 0 for a bent elbow."""
import unreal

HLSL = """
int who = int(floor(abs(Who) + 0.5)) - 1;
// Heights at rest in cm: from the waist to the armpit
float much = step(abs(UV.x - 0.5), 0.165) * smoothstep(92.0, 102.0, Rest.z) * (1.0 - smoothstep(130.0, 138.0, Rest.z));
if (who < 0 || much <= 0.0) { return Move; }
uint across, rows;
ShirtArms.GetDimensions(across, rows);
int row = who + (Before > 0.5 ? int(rows / 2) : 0);
float4 hips = ShirtArms.Load(int3(10, row, 0));
if (hips.w < 100.0) { return Move; }
float3 up = ShirtArms.Load(int3(11, row, 0)).xyz;
float2 hangs = ShirtArms.Load(int3(22, row, 0)).xy;
float3 at = WPos + Move;
float3 start = at;
for (int arm = 0; arm < 2; arm++) {
    float share = arm == 0 ? hangs.x : hangs.y;
    if (share <= 0.0) { continue; }
    float4 a = ShirtArms.Load(int3(5 * arm, row, 0));
    float4 wideA = ShirtArms.Load(int3(12 + 5 * arm, row, 0));
    for (int k = 1; k < 5; k++) {
        float4 b = ShirtArms.Load(int3(5 * arm + k, row, 0));
        float4 wideB = ShirtArms.Load(int3(12 + 5 * arm + k, row, 0));
        float len = max(length(b.xyz - a.xyz), 0.01);
        float3 along = (b.xyz - a.xyz) / len;
        float3 q = at - a.xyz;
        float t = saturate(dot(q, along) / len);
        float3 off = q - along * (t * len);
        float apart = dot(off, off);
        float4 wide = lerp(wideA, wideB, t);
        wide.xyz /= max(length(wide.xyz), 0.01);
        float thin = lerp(a.w, b.w, t);
        float s = dot(off, wide.xyz);
        float thick = thin + wide.w * s * s / max(apart, 0.0001);        // the arm is an oval
        if (apart < thick * thick) {
            float3 inwards = hips.xyz + up * dot(at - hips.xyz, up) - at;
            inwards -= along * dot(inwards, along);
            inwards /= max(length(inwards), 0.01);
            float h = dot(off, inwards);
            float mid = 0.01;          // half the way through the arm at this place
            for (int again = 0; again < 3; again++) {
                mid = sqrt(max(h * h - apart + thick * thick, 0.0001));
                float3 there = off + inwards * (mid - h);
                s = dot(there, wide.xyz);
                thick = thin + wide.w * s * s / max(dot(there, there), 0.0001);
            }
            at += inwards * (share * max(mid - h, 0.0) * smoothstep(0.0, 0.3, (h + mid) / (2.0 * mid)));      // nothing at the outer side, so that the cloth has no jump
        }
        a = b;
        wideA = wideB;
    }
}
return Move + (at - start) * much;
"""


def add(mat, make_custom_hlsl, move, uv, world, who, nothing):
    """The movement of the kit with the bend added, for the world position offset. nothing: any small texture, for a kit without the plugin"""
    mel = unreal.MaterialEditingLibrary
    rest = mel.create_material_expression(mat, unreal.MaterialExpressionPreSkinnedPosition, -20, 1240)
    arms = mel.create_material_expression(mat, unreal.MaterialExpressionTextureObjectParameter, -20, 1320)
    arms.set_editor_property("parameter_name", "ShirtArms")
    arms.set_editor_property("texture", nothing)
    arms.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR)
    before = mel.create_material_expression(mat, unreal.MaterialExpressionPreviousFrameSwitch, -20, 1480)      # or the edge smoothing would not know the bend
    for value, pin in ((0.0, "Current Frame"), (1.0, "Previous Frame")):
        which = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -220, int(1480 + 80 * value))
        which.set_editor_property("r", value)
        if not mel.connect_material_expressions(which, "", before, pin):
            raise RuntimeError(f"no input {pin} on PreviousFrameSwitch")
    return make_custom_hlsl(
        mat, "WholeElbow", HLSL,
        [("Move", move, ""), ("UV", uv, ""), ("WPos", world, ""), ("Rest", rest, ""), ("Who", who, ""), ("Before", before, ""), ("ShirtArms", arms, "")],
        unreal.CustomMaterialOutputType.CMOT_FLOAT3, 240, 1000)
