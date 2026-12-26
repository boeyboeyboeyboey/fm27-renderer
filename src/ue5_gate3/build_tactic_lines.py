"""Build only the material of the tactical lines on the grass, M_TacticLines in the plugin's own Content folder. Changes nothing else.

    UnrealEditor-Cmd.exe FM27Gate2.uproject -run=pythonscript -script=<this file>
"""
import sys
from pathlib import Path

import unreal

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_gate3_live_scene as scene
from build_goal_net import PROP, custom, finish, mel, new_material, uv


def build_lines() -> None:
    """Every ring, line and area is one flat square (the engine's plane) with eight numbers of its own: what it is (0 ring, 1 line along
    X, 2 area that fades along X), its colour, how solid, its size along X and Y and the width of its line, all in cm."""
    mat = new_material("M_TacticLines")
    mat.set_editor_property("blend_mode", unreal.BlendMode.BLEND_TRANSLUCENT)
    mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_UNLIT)
    mat.set_editor_property("translucency_pass", unreal.MaterialTranslucencyPass.MTP_BEFORE_DOF)   # blurred like the grass it lies on
    mat.set_editor_property("output_translucent_velocity", True)      # what is mostly line tells the edge smoothing how it moves
    mat.set_editor_property("opacity_mask_clip_value", 0.25)
    mat.set_editor_property("two_sided", True)
    mat.set_editor_property("used_with_instanced_static_meshes", True)
    own = {}
    for k, name in enumerate(("Kind", "R", "G", "B", "Solid", "SizeX", "SizeY", "Width")):
        node = mel.create_material_expression(mat, unreal.MaterialExpressionPerInstanceCustomData, -1100, -300 + 90 * k)
        node.set_editor_property("data_index", k)
        across = mel.create_material_expression(mat, unreal.MaterialExpressionVertexInterpolator, -900, -300 + 90 * k)
        if not mel.connect_material_expressions(node, "", across, ""):
            raise RuntimeError("no input on VertexInterpolator")
        own[name] = (across, "")
    bright = scene.make_scalar_param(mat, "Brightness", 1.0, -900, -420)
    color = custom(mat, -500, -200, "FLOAT3", {"UV": (uv(mat, 0, -900, 600), "")} | {k: own[k] for k in ("Kind", "R", "G", "B", "SizeX", "Width")} | {"Brightness": (bright, "")}, """
        // A ring has a thin white edge outside, so that every colour stands out from the grass
        float r = length((UV - 0.5) * SizeX);
        float edge = 0.5 * SizeX - 0.30 * Width;
        float white = Kind < 0.5 ? smoothstep(edge - max(fwidth(r), 0.01), edge, r) : 0.0;
        return lerp(float3(R, G, B), 1.0, white) * Brightness;
    """, "TacticColor")
    mel.connect_material_property(color, "", PROP.MP_EMISSIVE_COLOR)
    solid = custom(mat, -500, 100, "FLOAT1", {"UV": (uv(mat, 0, -900, 520), "")} | {k: own[k] for k in ("Kind", "Solid", "SizeX", "SizeY", "Width")}, """
        float2 p = (UV - 0.5) * float2(SizeX, SizeY);
        if (Kind > 1.5) return Solid * (1.0 - smoothstep(0.0, 1.0, UV.x));
        float r = Kind < 0.5 ? length(p) : p.y;
        float soft = max(fwidth(r), 0.01);
        float off = Kind < 0.5 ? abs(r - 0.5 * SizeX + 0.5 * Width + 0.5 * soft) : abs(r);
        // Never thinner than a pixel, then paler instead
        float halfW = max(0.5 * Width, 0.5 * soft);
        float a = (1.0 - smoothstep(halfW - 0.5 * soft, halfW + 0.5 * soft, off)) * saturate(Width / (2.0 * halfW) + 0.15);
        if (Kind < 0.5) a = max(a, 0.10 * step(r, 0.5 * SizeX - 0.5 * Width));
        return Solid * a;
    """, "TacticSolid")
    mel.connect_material_property(solid, "", PROP.MP_OPACITY)
    finish(mat)


if __name__ == "__main__":
    build_lines()
    unreal.log("[TacticLines] built")
