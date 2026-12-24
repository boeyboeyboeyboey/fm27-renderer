"""Build only the materials of the moving goal net, in the plugin's own Content folder: M_GoalNet (the netting) and M_GoalRig (the poles
behind the goal and their cords). Reads one texture build_gate3_live_scene.py imported, changes nothing else.

    UnrealEditor-Cmd.exe FM27Gate2.uproject -run=pythonscript -script=<this file>
"""
import sys
from pathlib import Path

import unreal

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_gate3_live_scene as scene

mel = unreal.MaterialEditingLibrary
PROP = unreal.MaterialProperty
PKG = "/FM27LiveBridge"


def new_material(name: str) -> unreal.Material:
    # Loaded by name first: at the start of a commandlet the asset registry does not know the plugin's content yet
    mat = unreal.load_asset(f"{PKG}/{name}") or scene.ensure_clean_asset(f"{PKG}/{name}", unreal.Material, unreal.MaterialFactoryNew())
    scene.reset_material_graph(mat)
    return mat


def uv(mat, channel: int, x: int, y: int):
    node = mel.create_material_expression(mat, unreal.MaterialExpressionTextureCoordinate, x, y)
    node.set_editor_property("coordinate_index", channel)
    return node


def custom(mat, x: int, y: int, kind: str, inputs: dict, code: str, name: str):
    node = scene.make_custom_node(mat, x, y, getattr(unreal.CustomMaterialOutputType, f"CMOT_{kind}"), list(inputs), code, name)
    for key, (source, pin) in inputs.items():
        mel.connect_material_expressions(source, pin, node, key)
    return node


def finish(mat) -> None:
    mel.recompile_material(mat)
    unreal.EditorAssetLibrary.save_asset(mat.get_path_name().split(".")[0])


def build_net() -> None:
    """The mesh is the net as a plain box with a corner in every knot. NetShape, which the plugin draws while the net moves, has one pixel
    per knot: how far it is from there, and how much the wind can move it. Its lower half is the same for the picture before. UV0 counts squares, UV1 is the pixel of the knot, UV2 is 0 on a
    rope and 1 one square away from it."""
    mat = new_material("M_GoalNet")
    mat.set_editor_property("blend_mode", unreal.BlendMode.BLEND_TRANSLUCENT)
    mat.set_editor_property("translucency_lighting_mode", unreal.TranslucencyLightingMode.TLM_VOLUMETRIC_NON_DIRECTIONAL)
    mat.set_editor_property("two_sided", True)
    # Without the motion of the cords, TSR breaks a moving net up into rows of dashes. Pixels that are mostly cord write it.
    mat.set_editor_property("output_translucent_velocity", True)
    mat.set_editor_property("opacity_mask_clip_value", 0.25)

    # Cords. The smoothing is that of make_goal_net_mat in build_gate3_live_scene.py, which was tuned against flicker at TV distance.
    cords = custom(mat, -300, 40, "FLOAT1", {
        "Squares": (uv(mat, 0, -700, 0), ""), "Rope": (uv(mat, 2, -700, 100), ""),
        "CordWidthUV": (scene.make_scalar_param(mat, "CordWidthUV", 0.020, -700, 200), ""),
        "RopeWidthUV": (scene.make_scalar_param(mat, "RopeWidthUV", 0.050, -700, 280), ""),
        "NetPattern": (scene.make_scalar_param(mat, "NetPattern", 0.0, -700, 360), ""),
    }, """
        float halfW = clamp(CordWidthUV, 0.008, 0.08);
        float2 pSq = Squares + 0.5;
        float2 fwSq = max(fwidth(pSq), float2(1e-4, 1e-4));
        float2 dSq = abs(frac(pSq) - 0.5);
        float2 halfEffSq = max(float2(halfW, halfW), fwSq * 0.5);
        float2 aaSq = max(fwSq * 0.55, float2(0.003, 0.003));
        float2 thin = clamp(pow(saturate((2.0 * halfW) / max(fwSq, 2.0 * halfW)), 0.72), 0.16, 1.0);
        float2 cov = (1.0 - smoothstep(max(halfEffSq - aaSq, 0.0), halfEffSq + aaSq, dSq)) * thin;
        float net = max(cov.x, cov.y);
        if (NetPattern >= 0.5)
        {
            float2 pHex = Squares * float2(1.0, 1.15470054);
            float fwH = max(max(fwidth(pHex.x), fwidth(pHex.y)), 1e-4);
            float2 rHex = float2(1.0, 1.7320508);
            float2 hHex = rHex * 0.5;
            float2 aHex = (pHex - rHex * floor(pHex / rHex)) - hHex;
            float2 bHex = ((pHex + hHex) - rHex * floor((pHex + hHex) / rHex)) - hHex;
            float2 gv = (dot(aHex, aHex) < dot(bHex, bHex)) ? aHex : bHex;
            float edgeDist = 0.5 - max(abs(gv.x), dot(abs(gv), float2(0.5, 0.8660254)));
            float halfEffH = max(halfW, fwH * 0.5);
            float aaH = max(fwH * 0.55, 0.003);
            net = (1.0 - smoothstep(max(halfEffH - aaH, 0.0), halfEffH + aaH, edgeDist))
                * clamp(pow(saturate((2.0 * halfW) / max(fwH, 2.0 * halfW)), 0.72), 0.16, 1.0);
        }
        float fwR = max(fwidth(Rope.x), 1e-4);
        float halfR = max(RopeWidthUV, fwR * 0.5);
        float rope = (1.0 - smoothstep(max(halfR - fwR * 0.55, 0.0), halfR + fwR * 0.55, Rope.x))
            * clamp(pow(saturate((2.0 * RopeWidthUV) / max(fwR, 2.0 * RopeWidthUV)), 0.72), 0.16, 1.0);
        return saturate(max(net, rope) * 0.94);
    """, "GoalNetCords")
    mel.connect_material_property(cords, "", PROP.MP_OPACITY)

    tint = mel.create_material_expression(mat, unreal.MaterialExpressionLinearInterpolate, -300, -200)
    mel.connect_material_expressions(scene.make_vector_param(mat, "NetColor", (0.93, 0.93, 0.92, 1.0), -700, -360), "RGB", tint, "A")
    mel.connect_material_expressions(scene.make_vector_param(mat, "TeamNetColor", (0.93, 0.93, 0.92, 1.0), -700, -240), "RGB", tint, "B")
    mel.connect_material_expressions(scene.make_scalar_param(mat, "TeamNetTintStrength", 0.0, -700, -120), "", tint, "Alpha")
    mel.connect_material_property(tint, "", PROP.MP_BASE_COLOR)
    rough = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -300, -60)
    rough.set_editor_property("r", 0.78)
    mel.connect_material_property(rough, "", PROP.MP_ROUGHNESS)

    shape = mel.create_material_expression(mat, unreal.MaterialExpressionTextureObjectParameter, -700, 520)
    shape.set_editor_property("parameter_name", "NetShape")
    shape.set_editor_property("texture", unreal.load_asset(f"{scene.TEX_PKG}/T_Turf_LiveWearDefault"))
    shape.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR)
    # SwayWind: where the wind blows seen from this goal, A how far in cm. SwayTime in seconds.
    wind = scene.make_vector_param(mat, "SwayWind", (0.0, 0.0, 0.0, 0.0), -700, 700)
    half = mel.create_material_expression(mat, unreal.MaterialExpressionPreviousFrameSwitch, -500, 940)
    for value, pin in ((0.0, "Current Frame"), (1.0, "Previous Frame")):
        which = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -700, int(940 + 80 * value))
        which.set_editor_property("r", value)
        if not mel.connect_material_expressions(which, "", half, pin):
            raise RuntimeError(f"no input {pin} on PreviousFrameSwitch")
    move = custom(mat, -300, 560, "FLOAT3", {
        "Half": (half, ""),
        "NetShape": (shape, ""), "Knot": (uv(mat, 1, -700, 620), ""), "Wind": (wind, "RGB"), "WindCm": (wind, "A"),
        "Time": (scene.make_scalar_param(mat, "SwayTime", 0.0, -700, 860), ""),
    }, """
        uint shapeWidth, shapeHeight;
        NetShape.GetDimensions(shapeWidth, shapeHeight);
        float4 knot = NetShape.Load(int3(int2(Knot) + int2(0, Half > 0.5 ? int(shapeHeight / 2) : 0), 0));
        float2 at = Knot * 0.35;
        float gust = 0.45 + 0.35 * sin(Time * 1.9 - at.x * 0.55 + at.y * 0.30) + 0.20 * sin(Time * 3.7 + at.x * 0.9 + at.y * 0.7);
        return knot.xyz + Wind * (WindCm * knot.w * gust);
    """, "GoalNetShape")
    to_world = mel.create_material_expression(mat, unreal.MaterialExpressionTransform, -40, 560)
    to_world.set_editor_property("transform_source_type", unreal.MaterialVectorCoordTransformSource.TRANSFORMSOURCE_LOCAL)
    to_world.set_editor_property("transform_type", unreal.MaterialVectorCoordTransform.TRANSFORM_WORLD)
    mel.connect_material_expressions(move, "", to_world, "")
    mel.connect_material_property(to_world, "", PROP.MP_WORLD_POSITION_OFFSET)
    finish(mat)


def build_rig() -> None:
    mat = new_material("M_GoalRig")
    mel.connect_material_property(scene.make_vector_param(mat, "RigColor", (0.03, 0.035, 0.032, 1.0), -400, -100), "RGB", PROP.MP_BASE_COLOR)
    rough = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -400, 60)
    rough.set_editor_property("r", 0.45)
    mel.connect_material_property(rough, "", PROP.MP_ROUGHNESS)
    finish(mat)


if __name__ == "__main__":
    build_net()
    build_rig()
    unreal.log("[GoalNet] built")
