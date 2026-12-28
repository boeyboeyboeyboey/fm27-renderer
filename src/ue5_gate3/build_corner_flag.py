"""Build only the material of the cloth corner flags, M_CornerFlag in the plugin's own Content folder. Changes nothing else.

    UnrealEditor-Cmd.exe FM27Gate2.uproject -run=pythonscript -script=<this file>
"""
import sys
from pathlib import Path

import unreal

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_gate3_live_scene as scene
from build_goal_net import PROP, custom, finish, mel, new_material, uv


def build_flag() -> None:
    """The mesh is a flag upright with its cloth flat. FlagShape, which the plugin draws, has one pixel per point: in the first row how far
    the point is from there, in the second the same for the picture before, in the third the direction it faces. UV0 runs over the cloth
    from the pole and from the top. On the pole it is -1 and how far up the sleeve of the cloth, below 0 on the bare pole. UV1 is the pixel
    of the point. ClothColor is the home club's. The assistant referees' flags use the same material: SecondColor's alpha is the number of
    fields along each side of the cloth, 0 = one plain colour."""
    mat = new_material("M_CornerFlag")
    mat.set_editor_property("two_sided", True)
    mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_TWO_SIDED_FOLIAGE)  # the sun shines through thin cloth
    mat.set_editor_property("tangent_space_normal", False)

    shape = mel.create_material_expression(mat, unreal.MaterialExpressionTextureObjectParameter, -900, 520)
    shape.set_editor_property("parameter_name", "FlagShape")
    shape.set_editor_property("texture", unreal.load_asset(f"{scene.TEX_PKG}/T_Turf_LiveWearDefault"))
    shape.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR)
    point = uv(mat, 1, -900, 640)
    row = mel.create_material_expression(mat, unreal.MaterialExpressionPreviousFrameSwitch, -700, 760)
    for value, pin in ((0.0, "Current Frame"), (1.0, "Previous Frame")):
        which = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -900, int(760 + 80 * value))
        which.set_editor_property("r", value)
        if not mel.connect_material_expressions(which, "", row, pin):
            raise RuntimeError(f"no input {pin} on PreviousFrameSwitch")
    move = custom(mat, -500, 560, "FLOAT3", {"FlagShape": (shape, ""), "Point": (point, ""), "Row": (row, "")},
                  "return FlagShape.Load(int3(int(Point.x), int(Row + 0.5), 0)).xyz;", "CornerFlagMove")
    mel.connect_material_property(move, "", PROP.MP_WORLD_POSITION_OFFSET)

    faces = custom(mat, -500, 300, "FLOAT3", {"FlagShape": (shape, ""), "Point": (point, "")},
                   "return FlagShape.Load(int3(int(Point.x), 2, 0)).xyz;", "CornerFlagFaces")
    per_point = mel.create_material_expression(mat, unreal.MaterialExpressionVertexInterpolator, -300, 300)
    if not mel.connect_material_expressions(faces, "", per_point, ""):
        raise RuntimeError("no input on VertexInterpolator")
    to_camera = mel.create_material_expression(mat, unreal.MaterialExpressionCameraVectorWS, -300, 420)
    normal = custom(mat, -100, 300, "FLOAT3", {"Faces": (per_point, ""), "ToCamera": (to_camera, "")},
                    "float3 n = normalize(Faces + float3(0.0, 0.0, 1e-4)); return dot(n, ToCamera) < 0.0 ? -n : n;", "CornerFlagNormal")
    mel.connect_material_property(normal, "", PROP.MP_NORMAL)

    # One plain colour with a sewn edge, pulled over the top of the pole like a sleeve
    cloth_color = mel.create_material_expression(mat, unreal.MaterialExpressionVectorParameter, -700, -60)
    cloth_color.set_editor_property("parameter_name", "ClothColor")
    cloth_color.set_editor_property("default_value", unreal.LinearColor(0.62, 0.03, 0.03, 1.0))
    second_color = mel.create_material_expression(mat, unreal.MaterialExpressionVectorParameter, -700, 40)
    second_color.set_editor_property("parameter_name", "SecondColor")
    second_color.set_editor_property("default_value", unreal.LinearColor(0.0, 0.0, 0.0, 0.0))
    pole_color = mel.create_material_expression(mat, unreal.MaterialExpressionVectorParameter, -700, 140)
    pole_color.set_editor_property("parameter_name", "PoleColor")
    pole_color.set_editor_property("default_value", unreal.LinearColor(0.92, 0.92, 0.90, 1.0))
    color = custom(mat, -300, -200, "FLOAT4", {"UV": (uv(mat, 0, -700, -200), ""), "Cloth": (cloth_color, ""), "Second": (second_color, "RGBA"), "Pole": (pole_color, "")}, """
        bool onPole = UV.x < -0.01;
        if (onPole && UV.y < 0.0) return float4(Pole.rgb, 0.0);
        float edge = onPole ? UV.y * 0.9 : min(min(UV.y, 1.0 - UV.y) * 0.9, 1.0 - UV.x);
        float3 cloth = Cloth.rgb;
        if (Second.a > 0.5) {
            // on the sleeve UV.y runs from below, on the cloth from the top
            float2 field = floor(saturate(onPole ? float2(0.0, 1.0 - UV.y) : UV) * Second.a * 0.9999);
            if (frac((field.x + field.y) * 0.5) > 0.25) cloth = Second.rgb;
        }
        return float4(cloth * lerp(0.72, 1.0, smoothstep(0.018, 0.030, edge)), 1.0);
    """, "CornerFlagColor")
    base = custom(mat, -60, -240, "FLOAT3", {"C": (color, "")}, "return C.rgb;", "CornerFlagBase")
    through = custom(mat, -60, -120, "FLOAT3", {"C": (color, "")}, "return C.rgb * C.a * 0.55;", "CornerFlagThrough")
    rough = custom(mat, -60, 0, "FLOAT1", {"C": (color, "")}, "return lerp(0.35, 0.74, C.a);", "CornerFlagRough")
    mel.connect_material_property(base, "", PROP.MP_BASE_COLOR)
    mel.connect_material_property(through, "", PROP.MP_SUBSURFACE_COLOR)
    mel.connect_material_property(rough, "", PROP.MP_ROUGHNESS)
    finish(mat)


if __name__ == "__main__":
    build_flag()
    unreal.log("[CornerFlag] built")
