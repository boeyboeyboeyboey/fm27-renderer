"""Makes the crowd people: six fan bodies built from CC0 parts of the MakeHuman community. Each body has three levels of detail,
saved with bone weights and the paths of its textures. bake_crowd_people.py reads the result.

Run it with Blender, with the two arguments after the double dash (both optional):
blender --background --python prepare_crowd_people.py -- <folder with the unpacked packs> <out.npz>
Without them the packs are read from E:/Projects/fm27-renderer/assets/third_party/makehuman/unpacked and the file is
written to E:/Projects/fm27-renderer/assets/generated/crowd_people/people.npz.

The parts are CC0 from https://static.makehumancommunity.org/assets/assetpacks.html. Put the packs makehuman_system_assets,
shirts01, pants01, hair01, poses01 and unpacked next to each other in the packs folder.
"""
import json
import os
import sys

import bpy
import bmesh
import numpy as np
from bl_ext.blender_org.mpfb.services.humanservice import HumanService
from bl_ext.blender_org.mpfb.services.targetservice import TargetService

DEFAULT_PACKS = "E:/Projects/fm27-renderer/assets/third_party/makehuman/unpacked"
DEFAULT_OUT = "E:/Projects/fm27-renderer/assets/generated/crowd_people/people.npz"

# Blender passes its own arguments first, the ones for this script come after "--"
script_arguments = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
PACKS = (script_arguments[0] if len(script_arguments) > 0 else DEFAULT_PACKS).rstrip("/") + "/"
OUT = script_arguments[1] if len(script_arguments) > 1 else DEFAULT_OUT

SYSTEM_FOLDER = "makehuman_system_assets/"
CLOTHES = SYSTEM_FOLDER + "clothes/"
HAIR = SYSTEM_FOLDER + "hair/"
SKINS = SYSTEM_FOLDER + "skins/"


def mhclo(folder, name):
    """Path of a MakeHuman clothes file inside its own folder, e.g. clothes/shoes05/shoes05.mhclo."""
    return f"{folder}{name}/{name}.mhclo"


PEOPLE = [
    {
        "n": "young",
        "m": {"gender": 1, "age": 0.42, "muscle": 0.5, "weight": 0.42, "height": 0.60, "proportions": 0.5},
        "wear": [mhclo(CLOTHES, "male_casualsuit02"), mhclo(CLOTHES, "shoes05")],
        "hair": mhclo(HAIR, "short02"),
        "skin": "young_caucasian_male/young_lightskinned_male_diffuse.png",
    },
    {
        "n": "heavy",
        "m": {"gender": 1, "age": 0.62, "muscle": 0.42, "weight": 0.86, "height": 0.52, "proportions": 0.4},
        "wear": [mhclo(CLOTHES, "male_casualsuit05"), mhclo(CLOTHES, "shoes01")],
        "hair": mhclo(HAIR, "short04"),
        "skin": "middleage_caucasian_male/middleage_lightskinned_male_diffuse.png",
    },
    {
        "n": "old",
        "m": {"gender": 1, "age": 0.85, "muscle": 0.4, "weight": 0.58, "height": 0.45, "proportions": 0.4},
        "wear": [
            "shirts01/clothes/" + mhclo("", "toigo_fisherman_sweater"),
            "pants01/clothes/" + mhclo("", "toigo_wool_pants"),
            mhclo(CLOTHES, "shoes03"),
        ],
        "hair": None,
        "skin": "old_caucasian_male/old_lightskinned_male_diffuse.png",
    },
    {
        "n": "shirt",
        "m": {"gender": 1, "age": 0.55, "muscle": 0.52, "weight": 0.55, "height": 0.56, "proportions": 0.6},
        "wear": [mhclo(CLOTHES, "male_casualsuit03"), mhclo(CLOTHES, "shoes04")],
        "hair": mhclo(HAIR, "short01"),
        "skin": "young_caucasian_male2/",
    },
    {
        "n": "woman",
        "m": {"gender": 0, "age": 0.45, "muscle": 0.45, "weight": 0.48, "height": 0.55, "proportions": 0.5},
        "wear": [
            "shirts01/clothes/" + mhclo("", "toigo_fisherman_sweater"),
            "pants01/clothes/" + mhclo("", "toigo_wool_pants"),
            mhclo(CLOTHES, "shoes05"),
        ],
        "hair": "hair01/hair/" + mhclo("", "toigo_inverted_bob"),
        "skin": "young_caucasian_female/young_lightskinned_female_diffuse.png",
    },
    {
        "n": "woman2",
        "m": {"gender": 0, "age": 0.62, "muscle": 0.42, "weight": 0.66, "height": 0.52, "proportions": 0.4},
        "wear": [
            "shirts01/clothes/" + mhclo("", "toigo_fisherman_sweater"),
            "pants01/clothes/" + mhclo("", "cortu_cargo_pants"),
            mhclo(CLOTHES, "shoes01"),
        ],
        "hair": "hair01/hair/" + mhclo("", "culturalibre_hair_02"),
        "skin": "middleage_caucasian_female/middleage_lightskinned_female_diffuse.png",
    },
]

# triangles per part for levels of detail 0, 1 and 2 (0 is the most detailed): head with neck, hands, top, trousers, shoes, hair
BUDGET = {
    "head": (150, 60, 28),
    "hands": (76, 16, 8),
    "top": (230, 100, 42),
    "legs": (170, 64, 28),
    "shoes": (60, 20, 8),
    "hair": (120, 48, 24),
}


def select_only(obj):
    """Selects one object and makes it the active one, so that operators act on it alone."""
    bpy.ops.object.select_all(action='DESELECT')
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj


def flatten_mesh(obj):
    """Leaves the mesh as it is without its skeleton: masks applied, shape keys gone."""
    select_only(obj)
    if obj.data.shape_keys:
        bpy.ops.object.shape_key_remove(all=True, apply_mix=True)
    for modifier in list(obj.modifiers):
        if modifier.type == 'ARMATURE':
            obj.modifiers.remove(modifier)
        else:
            bpy.ops.object.modifier_apply(modifier=modifier.name)


def keep_faces(obj, keep):
    """Keeps the faces for which keep(face) is true, then drops the vertices that no kept face uses."""
    mesh = bmesh.new()
    mesh.from_mesh(obj.data)
    mesh.verts.ensure_lookup_table()
    bmesh.ops.delete(mesh, geom=[face for face in mesh.faces if not keep(face)], context='FACES')
    bmesh.ops.delete(mesh, geom=[vert for vert in mesh.verts if not vert.link_faces], context='VERTS')
    mesh.to_mesh(obj.data)
    mesh.free()


def mesh_islands(mesh):
    """Number of the connected piece (island) each vertex belongs to, found by joining vertices along the edges."""
    parent = list(range(len(mesh.vertices)))

    def root(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for edge in mesh.edges:
        parent[root(edge.vertices[0])] = root(edge.vertices[1])
    return [root(i) for i in range(len(parent))]


def texture_file_of(clothes_file):
    """Diffuse texture that the material file (.mhmat) next to a clothes file names, as a path."""
    folder = os.path.dirname(PACKS + clothes_file)
    for name in sorted(os.listdir(folder)):
        if name.endswith(".mhmat"):
            with open(os.path.join(folder, name), errors="ignore") as material:
                for line in material:
                    words = line.split()
                    if len(words) > 1 and words[0] == "diffuseTexture":
                        return os.path.join(folder, os.path.basename(words[1])).replace("\\", "/")
    return ""


def build_person(index, person, result, info):
    """Builds one person from the MakeHuman base body and its clothes, then adds its three levels of detail to result."""
    bpy.ops.wm.read_factory_settings(use_empty=True)
    macro = TargetService.get_default_macro_info_dict()
    macro.update(person["m"])
    macro["cupsize"] = 0.5
    # detailed_helpers: without the joint markers every skeleton is that of the default body, whatever the person's size
    human = HumanService.create_human(
        mask_helpers=True, detailed_helpers=True, extra_vertex_groups=True, feet_on_ground=False, scale=0.1, macro_detail_dict=macro)
    bpy.context.view_layer.update()
    rig = HumanService.add_builtin_rig(human, "game_engine", import_weights=True)

    for clothes_file in person["wear"] + ([person["hair"]] if person["hair"] else []):
        clothes_obj = HumanService.add_mhclo_asset(PACKS + clothes_file, human, asset_type="Clothes", subdiv_levels=0, material_type="NONE")
        clothes_obj["file"] = clothes_file

    bones = {bone.name: (list(bone.head_local), list(bone.tail_local), bone.parent.name if bone.parent else "") for bone in rig.data.bones}
    waist = bones["pelvis"][0][2] + 0.03
    neck = bones["neck_01"][0]
    head = bones["head"][0]
    objs = [obj for obj in bpy.data.objects if obj.type == 'MESH' and obj is not human]
    for obj in objs + [human]:
        flatten_mesh(obj)
    group = {g.index: g.name for g in human.vertex_groups}
    bone_names = set(bones)

    def weight(vert, names):
        return sum(g.weight for g in vert.groups if group.get(g.group) in names)

    # the head and the hands, cut out of the base body by how much weight their bones have on each vertex
    skinny = {
        "head": {"head", "neck_01"},
        "hands": {name for name in bones if name.startswith(("hand_", "thumb", "index", "middle", "ring", "pinky"))},
    }
    own = {}
    for part, names in skinny.items():
        copy = human.copy()
        copy.data = human.data.copy()
        bpy.context.scene.collection.objects.link(copy)
        weights = [weight(vert, names) for vert in copy.data.vertices]
        # what sits under collar and cuffs has to reach a little into them
        keep_faces(copy, lambda face: sum(weights[v.index] for v in face.verts) / len(face.verts) > (0.35 if part == "head" else 0.5))
        own[part] = copy

    scalp = None
    if not person["hair"]:
        # an old man's short hair: his scalp, a little larger
        head_part = own["head"]
        top = max(v.co.z for v in head_part.data.vertices)
        scalp = head_part.copy()
        scalp.data = head_part.data.copy()
        bpy.context.scene.collection.objects.link(scalp)
        crown_y = [v.co.y for v in head_part.data.vertices if v.co.z > top - 0.12]
        ymid = sum(crown_y) / max(1, len(crown_y))

        def hairy(face):
            centre = face.calc_center_median()
            lift = max(0, min(1, (centre.y - ymid + 0.03) / 0.08))
            return centre.z > top - 0.055 - 0.10 * lift and centre.y > ymid - 0.075

        keep_faces(scalp, hairy)
        for vert in scalp.data.vertices:
            vert.co += vert.normal * 0.007
        scalp["file"] = ""
        objs.append(scalp)

    for obj in objs:
        clothes_file = obj["file"]
        if obj is scalp or (person["hair"] and clothes_file == person["hair"]):
            kind = "hair"
        elif "/shoes" in clothes_file:
            kind = "shoes"
        else:
            kind = "cloth"
        if kind != "cloth":
            own[kind] = obj
            continue
        # a garment is split into its top (above the waist) and its legs, island by island
        islands = mesh_islands(obj.data)
        island_zs = {}
        for vert, island in zip(obj.data.vertices, islands):
            island_zs.setdefault(island, []).append(vert.co.z)
        up = {island: (sum(zs) / len(zs) > waist or max(zs) > neck[2] - 0.12) for island, zs in island_zs.items()}
        for part, want in (("top", True), ("legs", False)):
            if not any(is_up == want for is_up in up.values()):
                continue
            copy = obj.copy()
            copy.data = obj.data.copy()
            copy["file"] = clothes_file
            bpy.context.scene.collection.objects.link(copy)
            if not all(is_up == want for is_up in up.values()):
                keep_faces(copy, lambda face: up[islands[face.verts[0].index]] == want)
            own.setdefault(part, copy)

    skin = person["skin"]
    textures = {"head": PACKS + SKINS + skin}
    if skin.endswith("/"):
        # a folder of skins: take its diffuse picture
        skin_folder = PACKS + SKINS + skin
        textures["head"] = skin_folder + [name for name in sorted(os.listdir(skin_folder)) if name.endswith(".png") and "diffuse" in name][0]
    for part, obj in own.items():
        if obj.get("file"):
            textures[part] = texture_file_of(obj["file"])

    names = sorted(bone_names)
    bone_index = {name: i for i, name in enumerate(names)}
    counts = {}
    for lod in range(3):
        vertices, weights_out, faces, face_parts, face_uvs = [], [], [], [], []
        for part in ("legs", "shoes", "top", "head", "hands", "hair"):
            if part not in own:
                print("MISSING", person["n"], part)
                continue
            obj = own[part].copy()
            obj.data = own[part].data.copy()
            bpy.context.scene.collection.objects.link(obj)
            select_only(obj)
            mesh = bmesh.new()
            mesh.from_mesh(obj.data)
            bmesh.ops.triangulate(mesh, faces=mesh.faces)
            bmesh.ops.remove_doubles(mesh, verts=mesh.verts, dist=0.0004)
            mesh.to_mesh(obj.data)
            mesh.free()
            face_count = len(obj.data.polygons)
            want_faces = BUDGET[part][lod]
            decimate = obj.modifiers.new("d", 'DECIMATE')
            decimate.ratio = min(1, want_faces / face_count)
            decimate.use_collapse_triangulate = True
            bpy.ops.object.modifier_apply(modifier="d")
            mesh = obj.data
            base = len(vertices)
            group_names = {g.index: g.name for g in obj.vertex_groups}
            uv_layer = mesh.uv_layers.active
            for vert in mesh.vertices:
                weights = np.zeros(len(names))
                for g in vert.groups:
                    if group_names.get(g.group) in bone_index:
                        weights[bone_index[group_names[g.group]]] = g.weight
                if weights.sum() < 0.0001:
                    # hair and what has no weights of its own: the head
                    weights[bone_index["head"]] = 1
                vertices.append(tuple(vert.co))
                weights_out.append(weights / weights.sum())
            for face in mesh.polygons:
                faces.append([base + i for i in face.vertices])
                face_parts.append(part)
                face_uvs.append([tuple(uv_layer.data[loop].uv) if uv_layer else (0, 0) for loop in face.loop_indices])
            counts[f"{part}{lod}"] = (face_count, len(mesh.polygons))
            bpy.data.objects.remove(obj, do_unlink=True)
        result.update({
            f"{index}_{lod}_v": np.array(vertices),
            f"{index}_{lod}_w": np.array(weights_out),
            f"{index}_{lod}_f": np.array(faces),
            f"{index}_{lod}_p": np.array(face_parts),
            f"{index}_{lod}_uv": np.array(face_uvs),
        })
    info.append(dict(name=person["n"], bones=bones, names=names, tex=textures, waist=waist))
    print("PERSON", person["n"], counts, {key: os.path.exists(path) for key, path in textures.items()})


result = {}
info = []
for index, person in enumerate(PEOPLE):
    build_person(index, person, result, info)
result["info"] = np.array(json.dumps(info))
np.savez_compressed(OUT, **result)
print("PEOPLEDONE", sum(len(result[f"{t}_0_f"]) for t in range(len(PEOPLE))) / len(PEOPLE))
