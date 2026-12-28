"""Supporters' flags: the mesh SM_CrowdFlags with two levels of detail, its textures, those of the people who hold a pole, and the material M_CrowdFlags.

    UnrealEditor-Cmd.exe FM27Gate2.uproject -run=pythonscript -script="<this file> [material]"

Before it: python src/ue5_gate3/bake_crowd_flags.py. After it: build_crowd_people.py material, because the people's material shows the holders. Mesh and
textures are kept out of Git (Content/Crowd), every PC builds its own. Without them the plugin shows the plain flags of before."""
import json
import sys
from pathlib import Path

import unreal

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_gate3_live_scene as scene
from build_goal_net import PROP, custom, finish, mel, new_material

SOURCE = Path(r"E:\Projects\fm27-renderer\assets\generated\crowd_flags")
TARGET = "/FM27LiveBridge/Crowd"
DATA = json.loads((SOURCE / "crowd_flags.json").read_text()) if (SOURCE / "crowd_flags.json").exists() else None
ALONG, DOWN = 25, 17        # corners of the cloth, as in crowd_flag_moves.py

# How much somebody waves: 0 = holds the flag still. The calm ones start only when the stand gets loud. Flag and holder have to use the same lines
WAVING = "float waving = smoothstep(0.0, 0.10, (Side < 0.0 ? AwayEnergy : HomeEnergy) - lerp(0.30, 0.72, Rank));"


def clip_table(first: str) -> str:
    """HLSL: for every clip its first row, its pictures, seconds of one round and rounds. Flag and person of a clip take the same time."""
    clips = DATA["clips"]
    if first == "holders":
        rows = [(q["first"], q["pictures"], c["seconds"], 1) for q, c in zip(DATA["holders"]["clips"], clips)]
    else:
        rows = [(c["first"], c["pictures"], c["seconds"], c["rounds"]) for c in clips]
    return f"const float4 holds[{len(rows)}] = {{ " + ", ".join(f"float4({a}.0, {b}.0, {s:.3f}, {r}.0)" for a, b, s, r in rows) + " };\n"


def blend(texture: str, column: str, row_of: str, height: int) -> str:
    """HLSL: sum = the picture at this moment, the waving clip and the still one mixed. Wants Code, Phase, Speed, CrowdTime and waving."""
    return f"""
        float4 sum = 0.0;
        for (int k = 0; k < 2; ++k) {{
            float share = k == 0 ? waving : 1.0 - waving;
            if (share > 0.001) {{
                int code = (int)floor(Code + 0.5);
                float4 clip = holds[k == 0 ? code / 16 : code % 16];
                float frameF = frac((CrowdTime / clip.z * Speed + Phase) / clip.w) * clip.y;
                float f0 = min(floor(frameF), clip.y - 1.0);
                float f1 = (f0 + 1.0 < clip.y) ? f0 + 1.0 : 0.0;
                float4 a = Texture2DSampleLevel({texture}, {texture}Sampler, float2({column}, ({row_of} + clip.x + f0 + 0.5) / {height}.0), 0);
                float4 b = Texture2DSampleLevel({texture}, {texture}Sampler, float2({column}, ({row_of} + clip.x + f1 + 0.5) / {height}.0), 0);
                sum += share * lerp(a, b, frameF - f0);
            }}
        }}
"""


def import_moves(name: str) -> None:
    for kind in ("Moves", "Normals"):
        texture = scene.import_texture(SOURCE / f"T_{name}_{kind}.png", f"T_{name}_{kind}", "linear", TARGET)
        settings = unreal.TextureCompressionSettings
        texture.set_editor_property("compression_settings", settings.TC_HDR if kind == "Moves" else settings.TC_VECTOR_DISPLACEMENTMAP)
        texture.set_editor_property("mip_gen_settings", unreal.TextureMipGenSettings.TMGS_NO_MIPMAPS)
        texture.set_editor_property("filter", unreal.TextureFilter.TF_NEAREST)
        texture.set_editor_property("never_stream", True)
        for axis in "xy":
            texture.set_editor_property(f"address_{axis}", unreal.TextureAddress.TA_CLAMP)
        unreal.EditorAssetLibrary.save_loaded_asset(texture)


def texture_object(mat, name: str, y: int):
    node = mel.create_material_expression(mat, unreal.MaterialExpressionTextureObject, -1100, y)
    node.set_editor_property("texture", unreal.load_asset(f"{TARGET}/{name}"))
    node.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR)
    return node


# u runs from the pole, v from the top. a() makes an edge as wide as a pixel, waves() the same for stripes
DESIGN = """
        float u = Cloth.x, v = Cloth.y;
        float tint = frac(Design);
        if (u < -0.01) {
            return float4(tint < 0.4 ? float3(0.60, 0.61, 0.62) : (tint < 0.7 ? float3(0.30, 0.19, 0.10) : float3(0.05, 0.05, 0.055)), 0.0);
        }
        u = saturate(u); v = saturate(v);
        bool away = Side < 0.0;
        float3 one = away ? AwayPri : HomePri;
        float3 two = away ? AwaySec : HomeSec;
        float2 crestIs = away ? AwayCrestIs.xy : HomeCrestIs.xy;
        int code = (int)floor(Design + 0.001);
        int kind = code % 16;
        bool crest = (code / 16) % 2 == 1 && crestIs.x > 0.5;
        // A crest stands on the colour it can be seen on
        float3 field = crestIs.y > 0.5 ? two : one, other = crestIs.y > 0.5 ? one : two;
        if (code >= 32) { float3 first = one; one = two; two = first; }
        float fu = max(fwidth(u), 1e-4), fv = max(fwidth(v), 1e-4);
        #define EDGE(x, w) saturate((x) / (w) + 0.5)
        #define WAVES(x, w) saturate((abs(frac(x) - 0.5) - 0.25) / (w) + 0.5)
        #define EITHER(p, q) ((p) + (q) - 2.0 * (p) * (q))
        float m = 0.0;
        if (kind == 0) { m = EDGE(u - 0.5, fu); }
        else if (kind == 1) { m = EDGE(v - 0.5, fv); }
        else if (kind == 2) { m = EITHER(EDGE(u - 0.5, fu), EDGE(v - 0.5, fv)); }
        else if (kind == 3) { m = EITHER(WAVES(u * 3.0 + 0.25, fu * 3.0), WAVES(v * 2.0 + 0.25, fv * 2.0)); }
        else if (kind == 4) { m = WAVES(v * 2.5 + 0.25, fv * 2.5); }
        else if (kind == 5) { m = WAVES(u * 2.5 + 0.25, fu * 2.5); }
        else if (kind == 6) { float w = fu * 3.5 + fv * 2.5; m = EITHER(WAVES(u * 3.5 + v * 2.5, w), WAVES(u * 3.5 - v * 2.5, w)); }
        else if (kind == 7) { float w = fu + fv; m = max(EDGE(0.10 - abs(v - u), w), EDGE(0.10 - abs(v + u - 1.0), w)); }
        else if (kind == 8) { m = EDGE(v - u, fu + fv); }
        else if (kind == 9) { m = max(EDGE(0.075 - abs(u - 0.5), fu), EDGE(0.11 - abs(v - 0.5), fv)); }
        else if (kind == 10) { m = 0.0; }
        else if (kind == 11) { m = 1.0 - min(EDGE(min(u, 1.0 - u) - 0.075, fu), EDGE(min(v, 1.0 - v) - 0.11, fv)); }
        else { m = max(EDGE(0.27 - v, fv), EDGE(v - 0.73, fv)); }
        bool plain = kind == 10 || kind == 11;      // these take the crest as they are, a pattern gets a round field
        float3 col = lerp(one, two, m);
        if (crest) {
            if (plain) { col = lerp(field, other, m); }
            else {
                float r = length(float2((u - 0.5) * 1.43, v - 0.5)), w = fu * 1.43 + fv;
                col = lerp(col, other, EDGE(0.375 - r, w));
                col = lerp(col, field, EDGE(0.350 - r, w));
            }
            float4 seen = away ? AwayCrest : HomeCrest;
            float2 at = abs(CrestAt - 0.5);
            col = lerp(col, seen.rgb, max(at.x, at.y) < 0.5 ? seen.a : 0.0);
        }
        float hem = min(min(v, 1.0 - v) * 1.4, min(u, 1.0 - u) * 2.0);
        col *= lerp(0.78, 1.0, smoothstep(0.020, 0.034, hem));
        // Cloth is never as white as paper or as black as a hole, old ones have faded
        col = lerp(col, dot(col, float3(0.3, 0.59, 0.11)).xxx, 0.16 * tint) * lerp(0.80, 0.96, frac(tint * 7.7));
        return float4(clamp(col, 0.012, 0.74), 1.0);
"""


def build_material() -> None:
    mat = new_material("M_CrowdFlags")
    mat.set_editor_property("two_sided", True)
    mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_TWO_SIDED_FOLIAGE)      # light comes through thin cloth
    mat.set_editor_property("tangent_space_normal", False)
    mat.set_editor_property("used_with_instanced_static_meshes", True)
    moves, normals = texture_object(mat, "T_CrowdFlags_Moves", -500), texture_object(mat, "T_CrowdFlags_Normals", -340)
    place = mel.create_material_expression(mat, unreal.MaterialExpressionTextureCoordinate, -1100, -180)
    own = {}
    for i, (name, value) in enumerate((("Phase", 0.0), ("Speed", 1.0), ("Code", 3.0), ("Design", 0.5), ("Side", 1.0), ("Rank", 0.5))):
        node = mel.create_material_expression(mat, unreal.MaterialExpressionPerInstanceCustomData, -1100, 60 + 80 * i)
        node.set_editor_property("data_index", i)
        node.set_editor_property("const_default_value", value)
        own[name] = (node, "")
    given = {name: (scene.make_scalar_param(mat, name, value, -820, -480 + 80 * i), "") for i, (name, value) in enumerate((("CrowdTime", 0.0), ("HomeEnergy", 0.35), ("AwayEnergy", 0.35)))}
    last = mel.create_material_expression(mat, unreal.MaterialExpressionPreviousFrameSwitch, -600, -560)
    for source, pin in ((given["CrowdTime"][0], "Current Frame"), (scene.make_scalar_param(mat, "CrowdTimeLast", 0.0, -820, -560), "Previous Frame")):
        if not mel.connect_material_expressions(source, "", last, pin):
            raise RuntimeError(f"no input {pin} on PreviousFrameSwitch")
    given["CrowdTime"] = (last, "")
    motion = {name: own[name] for name in ("Phase", "Speed", "Code", "Side", "Rank")} | given
    column = f"(floor(UV.x + 0.5) + 0.5) / {DATA['width']}.0"
    move = custom(mat, -320, -260, "FLOAT3", {"Moves": (moves, ""), "UV": (place, ""), **motion},
                  WAVING + "\n" + clip_table("flags") + blend("Moves", column, "0.0", DATA["height"]) + f"return (sum.rgb - 0.5) * {DATA['range']:.1f};", "FlagMove")
    turn = custom(mat, -320, 80, "FLOAT3", {"Normals": (normals, ""), "UV": (place, ""), **motion},
                  WAVING + "\n" + clip_table("flags") + blend("Normals", column, "0.0", DATA["height"]) + "return normalize(sum.rgb * 2.0 - 1.0 + float3(0.0, 0.0, 1e-3));", "FlagFaces")
    fold = custom(mat, -320, 300, "FLOAT1", {"Normals": (normals, ""), "UV": (place, ""), **motion},
                  WAVING + "\n" + clip_table("flags") + blend("Normals", column, "0.0", DATA["height"]) + "return sum.a * 2.0 - 1.0;", "FlagHollow")
    world = []
    for node, y in ((move, -260), (turn, 80)):
        to_world = mel.create_material_expression(mat, unreal.MaterialExpressionTransform, 40, y)
        to_world.set_editor_property("transform_source_type", unreal.MaterialVectorCoordTransformSource.TRANSFORMSOURCE_LOCAL)
        to_world.set_editor_property("transform_type", unreal.MaterialVectorCoordTransform.TRANSFORM_WORLD)
        mel.connect_material_expressions(node, "", to_world, "")
        world.append(to_world)
    mel.connect_material_property(world[0], "", PROP.MP_WORLD_POSITION_OFFSET)

    def through(node, y):
        passed = mel.create_material_expression(mat, unreal.MaterialExpressionVertexInterpolator, 220, y)
        if not mel.connect_material_expressions(node, "", passed, ""):
            raise RuntimeError("no input on VertexInterpolator")
        return passed

    to_camera = mel.create_material_expression(mat, unreal.MaterialExpressionCameraVectorWS, 220, 200)
    faces = through(world[1], 80)
    normal = custom(mat, 420, 80, "FLOAT3", {"Faces": (faces, ""), "ToCamera": (to_camera, "")},
                    "float3 n = normalize(Faces + float3(0.0, 0.0, 1e-4)); return dot(n, ToCamera) < 0.0 ? -n : n;", "FlagNormal")
    mel.connect_material_property(normal, "", PROP.MP_NORMAL)

    # Where on the cloth: the corners are numbered along the pole, column by column. After them come those of the pole
    cloth = through(custom(mat, -320, 460, "FLOAT2", {"UV": (place, "")}, f"""
        int n = (int)floor(UV.x + 0.5);
        return n < {ALONG * DOWN} ? float2(float(n / {DOWN}) / {ALONG - 1}.0, float(n % {DOWN}) / {DOWN - 1}.0) : float2(-1.0, 0.0);
    """, "PlaceOnCloth"), 460)
    side = mel.create_material_expression(mat, unreal.MaterialExpressionTwoSidedSign, 220, 560)
    at = custom(mat, 420, 520, "FLOAT2", {"Cloth": (cloth, ""), "Face": (side, "")}, """
        float2 p = float2((Cloth.x - 0.5) * 1.43, Cloth.y - 0.5) / 0.54;
        return float2(Face < 0.0 ? p.x : -p.x, p.y) + 0.5;         // sewn on both sides, never the wrong way round
    """, "PlaceOnCrest")
    colours = {}
    for i, (pin, name, value) in enumerate((("HomePri", "HomePrimaryColor", (0.76, 0.06, 0.08, 1.0)), ("HomeSec", "HomeSecondaryColor", (0.95, 0.95, 0.96, 1.0)),
                                            ("AwayPri", "AwayPrimaryColor", (0.08, 0.28, 0.72, 1.0)), ("AwaySec", "AwaySecondaryColor", (0.96, 0.88, 0.18, 1.0)),
                                            ("HomeCrestIs", "HomeCrestIs", (0.0, 0.0, 0.0, 0.0)), ("AwayCrestIs", "AwayCrestIs", (0.0, 0.0, 0.0, 0.0)))):
        colours[pin] = (scene.make_vector_param(mat, name, value, 420, 700 + 140 * i), "RGB")
    for i, name in enumerate(("HomeCrest", "AwayCrest")):
        crest = mel.create_material_expression(mat, unreal.MaterialExpressionTextureSampleParameter2D, 640, 520 + 220 * i)
        crest.set_editor_property("parameter_name", name)
        crest.set_editor_property("texture", unreal.load_asset("/Engine/EngineResources/WhiteSquareTexture"))
        crest.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_COLOR)
        mel.connect_material_expressions(at, "", crest, "UVs")
        colours[name] = (crest, "RGBA")
    colour = custom(mat, 940, 460, "FLOAT4", {"Cloth": (cloth, ""), "CrestAt": (at, ""), "Design": own["Design"], "Side": own["Side"], **colours}, DESIGN, "FlagColour")
    # Less light reaches the inside of a fold: hollow on the side we look at
    shade = custom(mat, 940, 300, "FLOAT1", {"Hollow": (through(fold, 300), ""), "Faces": (faces, ""), "ToCamera": (to_camera, "")},
                   "return 1.0 - 0.70 * smoothstep(0.0, 0.42, dot(Faces, ToCamera) < 0.0 ? -Hollow : Hollow);", "FoldShade")
    base = custom(mat, 1160, 400, "FLOAT3", {"C": (colour, ""), "Shade": (shade, "")}, "return C.rgb * Shade;", "FlagBase")
    light = custom(mat, 1160, 500, "FLOAT3", {"C": (colour, ""), "Shade": (shade, "")}, "return C.rgb * C.a * 0.55 * Shade;", "FlagThrough")
    rough = custom(mat, 1160, 600, "FLOAT1", {"C": (colour, "")}, "return lerp(0.42, 0.72, C.a);", "FlagRough")
    mel.connect_material_property(base, "", PROP.MP_BASE_COLOR)
    mel.connect_material_property(light, "", PROP.MP_SUBSURFACE_COLOR)
    mel.connect_material_property(rough, "", PROP.MP_ROUGHNESS)
    finish(mat)
    unreal.log("[CrowdFlags] material built")


def build_mesh() -> None:
    name = "SM_CrowdFlags"
    material = unreal.load_asset("/FM27LiveBridge/M_CrowdFlags")
    mesh = unreal.load_asset(f"{TARGET}/{name}") or unreal.AssetToolsHelpers.get_asset_tools().create_asset(name, TARGET, unreal.StaticMesh, None)
    versions = []
    for triangles in DATA["lods"]:
        shape = unreal.StaticMesh.create_static_mesh_description(mesh)
        group = shape.create_polygon_group()
        shape.set_polygon_group_material_slot_name(group, "Flag")
        corners = {}
        for i in sorted({i for triangle in triangles for i in triangle}):
            vertex = shape.create_vertex()
            shape.set_vertex_position(vertex, unreal.Vector(*DATA["rest"][i]))
            corners[i] = shape.create_vertex_instance(vertex)
            shape.set_vertex_instance_uv(corners[i], unreal.Vector2D(i, 0.0), 0)
        for triangle in triangles:
            shape.create_triangle(group, [corners[i] for i in triangle])
        versions.append(shape)
    # Room for the whole movement, or flags at the edge of the picture vanish while they are still in it
    rest_low, rest_high = ([pick(p[axis] for p in DATA["rest"]) for axis in range(3)] for pick in (min, max))
    mesh.set_editor_property("positive_bounds_extension", unreal.Vector(*[max(0.0, a - b) for a, b in zip(DATA["high"], rest_high)]))
    mesh.set_editor_property("negative_bounds_extension", unreal.Vector(*[max(0.0, b - a) for a, b in zip(DATA["low"], rest_low)]))
    mesh.set_editor_property("static_materials", [unreal.StaticMaterial(material_interface=material, material_slot_name="Flag")])
    mesh.build_from_static_mesh_descriptions(versions, False, False)
    unreal.FM27PlayerLodTools.keep_own_versions(mesh)
    unreal.EditorAssetLibrary.save_loaded_asset(mesh)
    box = mesh.get_bounding_box()
    unreal.log(f"[CrowdFlags] {name} triangles {[mesh.get_num_triangles(i) for i in range(mesh.get_num_lods())]} of {[len(t) for t in DATA['lods']]} box {box.min} {box.max}")


if __name__ == "__main__":
    if "material" not in sys.argv[1:]:
        import_moves("CrowdFlags")
        import_moves("CrowdHolders")
    build_material()
    if "material" not in sys.argv[1:]:
        build_mesh()
