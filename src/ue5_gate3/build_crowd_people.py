"""Fans with human shapes: six meshes with three levels of detail, the textures with their movements and faces, and the material M_CrowdPeople.

    UnrealEditor-Cmd.exe FM27Gate2.uproject -run=pythonscript -script="<this file> [material]"

Before it: blender --background --python src/ue5_gate3/prepare_crowd_people.py (people from CC0 parts) and python src/ue5_gate3/bake_crowd_people.py
(their movements). Then bake_crowd_flags.py and build_crowd_flags.py: this material also moves the people who hold a flag. Meshes and textures are kept out of Git (Content/Crowd), every PC builds its own. Without them the plugin shows the plain fans of
SM_CrowdSpectator. What the fans wear and the colours are those of build_crowd_fans.py, so run this one too after a change there."""
import json
import sys
from pathlib import Path

import unreal

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_gate3_live_scene as scene
from build_crowd_fans import CLOTHES
from build_crowd_flags import DATA as FLAGS, WAVING, blend, clip_table
from build_goal_net import PROP, custom, finish, mel, new_material

SOURCE = Path(r"E:\Projects\fm27-renderer\assets\generated\crowd_people")
TARGET = "/FM27LiveBridge/Crowd"
DATA = json.loads((SOURCE / "crowd_people.json").read_text())


def build_textures() -> None:
    for name in ("Moves", "Normals", "Detail"):
        texture = scene.import_texture(SOURCE / f"T_CrowdPeople_{name}.png", f"T_CrowdPeople_{name}", "linear", TARGET)
        if name != "Detail":
            settings = unreal.TextureCompressionSettings
            texture.set_editor_property("compression_settings", settings.TC_HDR if name == "Moves" else settings.TC_VECTOR_DISPLACEMENTMAP)
            texture.set_editor_property("mip_gen_settings", unreal.TextureMipGenSettings.TMGS_NO_MIPMAPS)
            texture.set_editor_property("filter", unreal.TextureFilter.TF_NEAREST)
            texture.set_editor_property("never_stream", True)
        for axis in "xy":
            texture.set_editor_property(f"address_{axis}", unreal.TextureAddress.TA_CLAMP)
        unreal.EditorAssetLibrary.save_loaded_asset(texture)


def table_hlsl() -> str:
    clips = DATA["clips"]
    kinds = ["idle", "clap", "tense", "cheer", "jump", "groan"]         # the six moods' clips, in the plugin's order
    first = [next(i for i, c in enumerate(clips) if c[0] == kind) for kind in kinds]
    count = [sum(c[0] == kind for c in clips) for kind in kinds]
    rows = ", ".join(f"float3({c[1]}.0, {c[2]}.0, {c[3]:.3f})" for c in clips)
    return f"""
        const float3 clips[{len(clips)}] = {{ {rows} }};      // first row, rows, seconds
        const int first[6] = {{ {', '.join(map(str, first))} }};
        const int count[6] = {{ {', '.join(map(str, count))} }};
        bool isAway = (TeamInt < 0.0);
        float intensity = abs(TeamInt);
        float standP = saturate((isAway ? AwayStandProb : HomeStandProb) + (intensity - 0.35) * 0.26);
        float energy = saturate((isAway ? AwayEnergy : HomeEnergy) + (intensity - 0.35) * 0.15);
        float pickHash = frac(PalSeed * 13.73 + PhaseOff * 5.19);
        float mood = (pickHash < standP) ? (isAway ? AwayClipA : HomeClipA) : ((pickHash < saturate(standP + 0.32)) ? (isAway ? AwayClipB : HomeClipB) : 0.0);
        int kind = clamp((int)floor(mood + 0.5), 0, 5);
        // In a quiet moment most of those who would clap just sit: with the plain fans' rule a third of the stand applauded without a pause
        if (kind == 1 && energy < 0.6 && frac(PalSeed * 71.3 + SkinSeed * 3.3) > energy * 0.6) {{ kind = 0; }}
        float3 clip = clips[first[kind] + min((int)floor(frac(PalSeed * 47.13 + SkinSeed * 9.71) * count[kind]), count[kind] - 1)];
        float frameF = frac(CrowdTime / clip.z * AnimSpd * lerp(0.85, 1.20, energy) + PhaseOff) * clip.y;
        float f0 = floor(frameF);
        float f1 = (f0 + 1.0 < clip.y) ? f0 + 1.0 : 0.0;
        float fracF = frameF - f0;
        float band = floor(UV.y + 0.5) * {DATA['rows']}.0;
        float column = (floor(UV.x + 0.5) + 0.5) / {DATA['width']}.0;
        float row0 = (band + clip.x + f0 + 0.5) / {DATA['height']}.0;
        float row1 = (band + clip.x + f1 + 0.5) / {DATA['height']}.0;
"""


NORMAL = """
        float3 n = lerp(Texture2DSampleLevel(Normals, NormalsSampler, float2(column, row0), 0).rgb, Texture2DSampleLevel(Normals, NormalsSampler, float2(column, row1), 0).rgb, fracF) * 2.0 - 1.0;
        n = normalize(n + float3(0.0, 0.0, 1e-4));
"""


TURNED = "n = normalize(sum.rgb * 2.0 - 1.0 + float3(0.0, 0.0, 1e-3));"


def holder(picture: str, then: str) -> str:
    """HLSL: the few who hold a flag (their seat's DepRank is minus 1 minus the flag's code) do what bake_crowd_flags.py made for them."""
    if not FLAGS:
        return ""
    H = FLAGS["holders"]
    return f"""
        if (DepRank < -0.5 && HoldFlags > 0.5) {{
            float Side = TeamInt, Rank = PalSeed, Code = -DepRank - 1.0, Phase = PhaseOff, Speed = AnimSpd;
            {WAVING}
            {clip_table("holders")}
            {blend(picture, f"(floor(UV.x + 0.5) + 0.5) / {H['width']}.0", f"floor(UV.y + 0.5) * {H['rows']}.0", H["height"])}
            {then}
        }}
"""


def build_material() -> None:
    mat = new_material("M_CrowdPeople")
    mat.set_editor_property("tangent_space_normal", False)
    mat.set_editor_property("used_with_instanced_static_meshes", True)

    def picture(name, kind, y):
        node = mel.create_material_expression(mat, unreal.MaterialExpressionTextureObject, -1100, y)
        node.set_editor_property("texture", unreal.load_asset(f"{TARGET}/T_CrowdPeople_{name}"))
        node.set_editor_property("sampler_type", getattr(unreal.MaterialSamplerType, f"SAMPLERTYPE_{kind}"))
        return node

    moves, normals = picture("Moves", "LINEAR_COLOR", -500), picture("Normals", "LINEAR_COLOR", -340)
    held = {}
    if FLAGS:
        for i, kind in enumerate(("Moves", "Normals")):
            node = mel.create_material_expression(mat, unreal.MaterialExpressionTextureObject, -1100, -820 + 160 * i)
            node.set_editor_property("texture", unreal.load_asset(f"{TARGET}/T_CrowdHolders_{kind}"))
            node.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR)
            held[f"Held{kind}"] = (node, "")
        held["HoldFlags"] = (scene.make_scalar_param(mat, "HoldFlags", 0.0, -820, -640), "")
    place = mel.create_material_expression(mat, unreal.MaterialExpressionTextureCoordinate, -1100, -180)
    fan = {}
    for i, (name, value) in enumerate((("PhaseOff", 0.25), ("AnimSpd", 1.0), ("PalSeed", 0.35), ("SkinSeed", 0.45), ("DepRank", 0.20), ("TeamInt", 0.50), ("OpenSky", 0.0))):
        node = mel.create_material_expression(mat, unreal.MaterialExpressionPerInstanceCustomData, -1100, 60 + 80 * i)
        node.set_editor_property("data_index", i)
        node.set_editor_property("const_default_value", value)
        fan[name] = (node, "")
    scalars = {"CrowdTime": 0.0, "HomeClipA": 0.0, "HomeClipB": 1.0, "HomeStandProb": 0.10, "HomeEnergy": 0.35, "AwayClipA": 0.0, "AwayClipB": 1.0,
               "AwayStandProb": 0.10, "AwayEnergy": 0.35, "HomeAttendanceFrac": 0.96, "AwayAttendanceFrac": 0.94, "HomeKitPct": 0.48, "AwayKitPct": 0.56,
               "Cold": 0.0, "Warm": 0.0, "Wet": 0.0, "Everyday": 1.0}
    given = {name: (scene.make_scalar_param(mat, name, value, -820, -480 + 80 * i), "") for i, (name, value) in enumerate(scalars.items())}
    # The time of the last picture, for the motion blur and the smoothing
    last = mel.create_material_expression(mat, unreal.MaterialExpressionPreviousFrameSwitch, -600, -560)
    for source, pin in ((given["CrowdTime"][0], "Current Frame"), (scene.make_scalar_param(mat, "CrowdTimeLast", 0.0, -820, -560), "Previous Frame")):
        if not mel.connect_material_expressions(source, "", last, pin):
            raise RuntimeError(f"no input {pin}: {mel.get_material_expression_input_names(last)}")
    given["CrowdTime"] = (last, "")
    pick = lambda *names: {name: (fan | given)[name] for name in names}
    motion = pick("PhaseOff", "AnimSpd", "PalSeed", "SkinSeed", "TeamInt", "CrowdTime", "HomeClipA", "HomeClipB", "HomeStandProb", "HomeEnergy",
                  "AwayClipA", "AwayClipB", "AwayStandProb", "AwayEnergy")
    wear = pick("Cold", "Warm", "Wet", "OpenSky")
    corner = "float2((floor(UV.x + 0.5) + 0.5) / %d.0, (floor(UV.y + 0.5) * %d.0 + %d.5) / %d.0)"
    size = lambda last: (DATA["width"], DATA["rows"], DATA["rows"] - last, DATA["height"])
    # What a corner belongs to: how much sleeve, stripe of the scarf, height on the hat, neck, arm or head. Then its place in the picture of faces and cloth, and the part
    parts = f"Texture2DSampleLevel(Moves, MovesSampler, {corner % size(2)}, 0)"
    where = f"Texture2DSampleLevel(Moves, MovesSampler, {corner % size(1)}, 0)"
    through = []
    for i, code in enumerate((f"return {parts} * 2.0 - 1.0;", f"return {where};")):
        node = custom(mat, -560, 1160 + 120 * i, "FLOAT4", {"Moves": (moves, ""), "UV": (place, "")}, code, "FanParts" if i == 0 else "FanPlace")
        passed = mel.create_material_expression(mat, unreal.MaterialExpressionVertexInterpolator, -400, 1160 + 120 * i)
        if not mel.connect_material_expressions(node, "", passed, ""):
            raise RuntimeError("no input on VertexInterpolator")
        through.append(passed)

    move = custom(mat, -320, -260, "FLOAT3", {"Moves": (moves, ""), "Normals": (normals, ""), "UV": (place, ""), **pick("DepRank", "HomeAttendanceFrac", "AwayAttendanceFrac"), **motion, **wear, **held},
                  "if (DepRank > (TeamInt < 0.0 ? AwayAttendanceFrac : HomeAttendanceFrac)) { return float3(0.0, 0.0, -35000.0); }\n" + table_hlsl() + CLOTHES["wear"] + f"""
        float3 cm = (lerp(Texture2DSampleLevel(Moves, MovesSampler, float2(column, row0), 0).rgb, Texture2DSampleLevel(Moves, MovesSampler, float2(column, row1), 0).rgb, fracF) - 0.5) * {DATA['range']:.1f};
{holder("HeldMoves", "cm = (sum.rgb - 0.5) * %.1f;" % FLAGS["holders"]["range"] if FLAGS else "")}
        // Thick cloth stands away from the body: a coat, a scarf, a hat, a hood
        float4 parts = {parts} * 2.0 - 1.0;
        float v = {where}.z;
        float wide = 0.0;
        if (v > 0.80) {{ wide = parts.z > -0.1 ? (hood ? 2.4 : (hat ? 1.2 : 0.0)) : (hood ? 1.6 : 0.0); }}
        else if (v > 0.55) {{ wide = parts.w > 0.35 ? (scarf ? 3.6 : ((coat || poncho) ? 3.4 : 0.0)) : ((parts.w < -0.35 && parts.x > 0.5 && (coat || poncho)) ? (poncho ? 2.8 : 3.6) : 0.0); }}
        else if (v > 0.25) {{ wide = poncho ? 4.8 : (coat ? 3.6 : 0.0); }}
        if (wide > 0.0) {{
""" + NORMAL + holder("HeldNormals", TURNED) + """
            cm += n * wide;
        }
        return cm;
""", "FanMove")
    turn = custom(mat, -320, 80, "FLOAT3", {"Normals": (normals, ""), "UV": (place, ""), **motion, **pick("DepRank"), **{k: v for k, v in held.items() if k != "HeldMoves"}},
                  table_hlsl() + NORMAL + holder("HeldNormals", TURNED) + "return n;", "FanNormal")
    for node, target, y in ((move, PROP.MP_WORLD_POSITION_OFFSET, -260), (turn, PROP.MP_NORMAL, 80)):
        world = mel.create_material_expression(mat, unreal.MaterialExpressionTransform, 40, y)
        world.set_editor_property("transform_source_type", unreal.MaterialVectorCoordTransformSource.TRANSFORMSOURCE_LOCAL)
        world.set_editor_property("transform_type", unreal.MaterialVectorCoordTransform.TRANSFORM_WORLD)
        mel.connect_material_expressions(node, "", world, "")
        if target == PROP.MP_NORMAL:
            passed = mel.create_material_expression(mat, unreal.MaterialExpressionVertexInterpolator, 220, y)
            mel.connect_material_expressions(world, "", passed, "")
            world = passed
        mel.connect_material_property(world, "", target)

    part = custom(mat, -240, 1280, "FLOAT2", {"Place": (through[1], "")}, "return float2(0.0, Place.z);", "PartOfFan")
    spot = custom(mat, -240, 1400, "FLOAT2", {"Place": (through[1], "")}, "return Place.xy;", "PlaceInPicture")
    detail = mel.create_material_expression(mat, unreal.MaterialExpressionTextureSample, -60, 1400)
    detail.set_editor_property("texture", unreal.load_asset(f"{TARGET}/T_CrowdPeople_Detail"))
    detail.set_editor_property("sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_LINEAR_COLOR)
    mel.connect_material_expressions(spot, "", detail, "UVs")
    colours = {}
    for i, (pin, name, value) in enumerate((("HomePri", "HomePrimaryColor", (0.76, 0.06, 0.08, 1.0)), ("HomeSec", "HomeSecondaryColor", (0.95, 0.95, 0.96, 1.0)),
                                            ("AwayPri", "AwayPrimaryColor", (0.08, 0.28, 0.72, 1.0)), ("AwaySec", "AwaySecondaryColor", (0.96, 0.88, 0.18, 1.0)))):
        colours[pin] = (scene.make_vector_param(mat, name, value, -820, 1000 + 140 * i), "RGB")
    # Long hair below a hat stays hair
    dress = CLOTHES["color"].replace("            col = headCol;", "            col = (Parts.z < -0.02 && !hood) ? hairCol : headCol;")
    if dress == CLOTHES["color"]:
        raise RuntimeError("build_crowd_fans.py has changed: the line with headCol was not found")
    colour = custom(mat, -320, 460, "FLOAT3", {"UV": (part, ""), "Parts": (through[0], ""), "Detail": (detail, "RGB"), **colours,
                                               **pick("PalSeed", "SkinSeed", "TeamInt", "HomeKitPct", "AwayKitPct", "Everyday"), **wear},
                    scene.CROWD_COLOURS_HLSL + "        if (hi == 4 && hairHash <= 0.90) { hairCol *= 0.6; }     // grey hair, in the sun it was white\n" + CLOTHES["wear"] + dress + """
        if (v < 0.04) { col = float3(0.050, 0.052, 0.060); }         // the seat
        bool covered = (v > 0.80 && (hood || hat || sunCap) && Parts.z >= -0.02) || (poncho && v > 0.25);
        col *= covered ? 1.0 : Detail * 2.0;
        float rowAO = lerp(0.32, 0.78, saturate(v * 1.35));
        return saturate(col * rowAO);
""", "FanColour")
    rough = custom(mat, -120, 640, "FLOAT1", {"UV": (part, ""), **pick("PalSeed", "SkinSeed"), **wear},
                   CLOTHES["wear"] + "if (poncho && UV.y > 0.25) { return 0.42; }\nreturn (UV.y > 0.58 && UV.y <= 0.76) ? 0.62 : 0.86;", "FanRoughness")
    mel.connect_material_property(colour, "", PROP.MP_BASE_COLOR)
    mel.connect_material_property(rough, "", PROP.MP_ROUGHNESS)
    finish(mat)
    unreal.log("[CrowdPeople] material built")


def build_meshes() -> None:
    """From which size on the picture a simpler version is shown is set by the plugin when it loads them (FM27LiveBridgeActor_CrowdPeople.cpp)."""
    material = unreal.load_asset("/FM27LiveBridge/M_CrowdPeople")
    for number, person in enumerate(DATA["meshes"]):
        name = f"SM_CrowdPeople_{number}"
        mesh = unreal.load_asset(f"{TARGET}/{name}") or unreal.AssetToolsHelpers.get_asset_tools().create_asset(name, TARGET, unreal.StaticMesh, None)
        versions = []
        for lod in person["lods"]:
            shape = unreal.StaticMesh.create_static_mesh_description(mesh)
            group = shape.create_polygon_group()
            shape.set_polygon_group_material_slot_name(group, "Fan")
            corners = []
            for i, (x, y, z) in enumerate(lod["rest"]):
                vertex = shape.create_vertex()
                shape.set_vertex_position(vertex, unreal.Vector(x, y, z))
                corner = shape.create_vertex_instance(vertex)
                shape.set_vertex_instance_uv(corner, unreal.Vector2D(lod["column"] + i, lod["band"]), 0)
                corners.append(corner)
            for a, b, c in lod["triangles"]:
                shape.create_triangle(group, [corners[a], corners[b], corners[c]])
            versions.append(shape)
        # Room for raised arms and jumps, or fans at the edge of the picture vanish with their hands still in it
        mesh.set_editor_property("positive_bounds_extension", unreal.Vector(20.0, 45.0, 110.0))
        mesh.set_editor_property("negative_bounds_extension", unreal.Vector(30.0, 45.0, 10.0))
        mesh.set_editor_property("static_materials", [unreal.StaticMaterial(material_interface=material, material_slot_name="Fan")])
        mesh.build_from_static_mesh_descriptions(versions, False, False)
        unreal.FM27PlayerLodTools.keep_own_versions(mesh)
        unreal.EditorAssetLibrary.save_loaded_asset(mesh)
        box = mesh.get_bounding_box()
        count = mesh.get_num_lods()
        unreal.log(f"[CrowdPeople] {name} {person['name']} triangles {[mesh.get_num_triangles(i) for i in range(count)]} of {[len(q['triangles']) for q in person['lods']]} box {box.min} {box.max}")


if "material" not in sys.argv[1:]:
    build_textures()
build_material()
if "material" not in sys.argv[1:]:
    build_meshes()
