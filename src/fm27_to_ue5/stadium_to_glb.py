"""Convert the static stadium prefab in one Unity AssetBundle to a UE drop-in GLB."""

from __future__ import annotations

import argparse
from collections import Counter
from fractions import Fraction
from hashlib import sha1, sha256
from io import BytesIO
import json
import math
from pathlib import Path
import re
import struct
from typing import NamedTuple
from zipfile import ZipFile

import UnityPy
from PIL import Image, ImageOps, ImageStat
from UnityPy.helpers.MeshHelper import MeshHandler


IDENTITY_ROTATION = (0.0, 0.0, 0.0, 1.0)
ZERO = (0.0, 0.0, 0.0)
ONE = (1.0, 1.0, 1.0)
TANGENT_EPSILON = 1e-12
FLOAT_POSITION = struct.Struct("<3f")
FLOAT_UV = struct.Struct("<2f")
BASE_SLOTS = ("baseColorTexture", "_Base_Texture", "_BaseMap", "_MainTex")
NORMAL_SLOTS = ("normalTexture", "_BumpMap", "_NormalMap", "_NRM_Green")
CHANNEL_SPLIT = "Stadium/PBR_ChannelSplit"
PACK_PITCH = ("st081_pitch_0", "st081_pitch_1")
PITCH_TEXTURES = ("FootballField_albedo", "line_alp")
TURF_MATERIAL_NAME = re.compile(r"st\d+_turf\d+(?:\.\d+)?", re.IGNORECASE)
CHANNEL_SPLIT_SRM = ("_SRM_Red", "_SRM_Green", "_SRM_Blue")
CHANNEL_SPLIT_SHADERS = {
    "134552f531da0f5de7a7324f12f39d5a388ea80bf817dbec9cebe1bb058340ab",
    "bd7b7a3b5e4f4bcf349b58d24d26c039922043cc4aa0feffc83d26ed88c23fef",
}
# Shared template textures. Some BassyBoy V4.0 bundles ship the same "au_seat" seat colour map,
# a PSG-style design that paints red and white Eiffel Tower shapes into other clubs' stands
# (PSG's own bundle has a different au_seat). A template is recognised by the SHA-1 of its
# decoded RGBA pixels, whatever its name or path ID, so the same rule runs on every bundle with
# no per-stadium data. Wherever a template is a base colour texture, the converter uses the
# bundle's own plain seat texture instead (see plain_seat_texture). A bundle without one gets a
# flat image of the template's most common colour. Each replacement is logged in the material
# report. See wiki/stage-a-stadiums.md.
SHARED_TEMPLATE_TEXTURES = {
    "956d3f247b5f20bd20ffbfec8aa03f03c1dff369": ((512, 512), "au_seat copy with red and white Eiffel Tower shapes"),
}
SEAT_TEXTURE_NAME = re.compile(r"seat", re.IGNORECASE)
PLAIN_TEXTURE_MAX_STDDEV = 8.0


class UnresolvedUVTangent(ValueError):
    pass


def components(game_object):
    return {entry.component.type.name: entry.component for entry in game_object.m_Component if entry.component}


def xyz(value):
    return value.x, value.y, value.z


def unity_to_gltf(vector):
    # glTFRuntime's Default maps glTF (x, y, z) to UE (-z, x, y).
    # The combined conversion matches the live Unity (x, y, z) to UE (z, x, y).
    if len(vector) not in (3, 4):
        raise ValueError(f"Expected 3D or 4D vector, got {len(vector)}")
    x, y, z = vector[:3]
    return x, y, -z


def unity_to_ue(vector):
    x, y, z = vector
    return 100.0 * z, 100.0 * x, 100.0 * y


def cross(a, b):
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def unit(vector):
    length = math.hypot(*vector)
    if not math.isfinite(length) or not length:
        raise ValueError(f"Invalid direction: {vector}")
    return tuple(value / length for value in vector)


def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def triangle_edges(points):
    a, b, c = points
    return tuple(end - start for start, end in zip(a, b)), tuple(end - start for start, end in zip(a, c))


def exact_zero_area(points):
    # The exported positions are binary floats. Preserve their exact values
    # when checking a face that could have canceled in floating point.
    exact_points = [tuple(map(Fraction, point)) for point in points]
    return not any(cross(*triangle_edges(exact_points)))


def uv_directions(uvs, ab, ac):
    (ua, va), (ub, vb), (uc, vc) = uvs
    ub, vb = ub - ua, vb - va
    uc, vc = uc - ua, vc - va
    determinant = ub * vc - uc * vb
    if abs(determinant) <= TANGENT_EPSILON * (abs(ub * vc) + abs(uc * vb)):
        raise UnresolvedUVTangent("degenerate UV0 gradient")
    return (
        unit(tuple((x * vc - y * vb) / determinant for x, y in zip(ab, ac))),
        unit(tuple((y * ub - x * uc) / determinant for x, y in zip(ab, ac))),
        math.copysign(1.0, determinant),
    )


def tangent_sign(value):
    if abs(value) <= TANGENT_EPSILON:
        return 0.0
    return math.copysign(1.0, value)


def tangent_projection(direction, normal):
    component = dot(normal, direction)
    projection = tuple(axis - n * component for axis, n in zip(direction, normal))
    return unit(projection) if math.hypot(*projection) > TANGENT_EPSILON else None


def has_authored_chart(normals, authored, tangents, triangle, affected, u, sign):
    # A face's recorded W and its stored UV winding can establish chart parity
    # when a shading normal turns through the face's tangent plane.
    if any(authored[i][3] != sign for i in triangle):
        return False
    for index in triangle:
        if index not in affected:
            normal = normals[index]
            authored_direction = tangent_projection(tangents[index][:3], normal)
            u_direction = tangent_projection(u, normal)
            if authored_direction is not None and u_direction is not None and dot(authored_direction, u_direction) > TANGENT_EPSILON:
                return True
    return False


def has_rank_one_chart_witness(normals, tangents, triangle, affected, normal, tangent):
    for index in triangle:
        if index not in affected and normals[index] == normal:
            witness = tangent_projection(tangents[index][:3], normal)
            if witness is not None and dot(witness, tangent) >= 1.0 - TANGENT_EPSILON:
                return True
    return False


class CornerFrame(NamedTuple):
    location: tuple
    tangent: tuple
    v_direction: tuple
    sign: float
    rank_one: bool
    chart: tuple | None


def perpendicular_tangent(normal):
    least_aligned_axis = min(range(3), key=lambda axis: abs(normal[axis]))
    basis = tuple(float(axis == least_aligned_axis) for axis in range(3))
    return (*unit(cross(normal, basis)), 1.0)


def normal_slot(textures):
    primary = next((name for name in NORMAL_SLOTS if name in textures), None)
    return primary or min((name for name in textures if name.startswith("_NRM_")), default=None)


def material_has_normal(pointer):
    return bool(pointer) and normal_slot({name for name, binding in pointer.read().m_SavedProperties.m_TexEnvs
                                         if binding.m_Texture}) is not None


def shared_chart_tangent(normal, charts):
    directions, v_directions, signs = zip(*charts)
    if len(set(signs)) != 1 or any(dot(a, b) <= 0.0 for i, a in enumerate(directions) for b in directions[i + 1:]):
        return None
    average = unit(tuple(map(sum, zip(*directions))))
    # When both the corner basis and the source chart agree on positive V,
    # sharing a tangent must retain that agreement.
    constrain_v = [
        v for direction, v, sign in charts
        if tangent_sign(dot(cross(normal, direction), v)) == sign
    ]
    for choice in (average, *directions):
        if all(dot(choice, u) > TANGENT_EPSILON for u in directions) and all(
            tangent_sign(dot(cross(normal, choice), v)) == signs[0] for v in constrain_v
        ):
            return (*choice, signs[0])
    return None


def recover_zero_tangents(positions, normals, uvs, authored, tangents, triangles, normal_mapped, missing, fallback):
    faces_by_vertex = {index: [] for index in missing}
    repaired_faces = set()
    vertex_references_with_area = set()
    for group_index, (group, has_normal_map) in enumerate(zip(triangles, normal_mapped)):
        for triangle_index, triangle in enumerate(group):
            affected = missing.intersection(triangle)
            if not affected:
                continue
            corners = [positions[index] for index in triangle]
            ab, ac = triangle_edges(corners)
            source_area = cross(ab, ac)
            if math.hypot(*source_area) <= TANGENT_EPSILON * math.hypot(*ab) * math.hypot(*ac):
                if exact_zero_area(corners):
                    packed_corners = [FLOAT_POSITION.unpack(FLOAT_POSITION.pack(*point)) for point in corners]
                    if not exact_zero_area(packed_corners):
                        raise ValueError("incident triangle has nonzero spatial area after FLOAT serialization")
                # Near-zero-area slivers cannot supply a stable UV tangent; let fallback handle them.
                continue
            vertex_references_with_area.update(affected)
            if not has_normal_map:
                continue
            location = (group_index, triangle_index)
            packed_corners = [FLOAT_POSITION.unpack(FLOAT_POSITION.pack(*point)) for point in corners]
            packed_ab, packed_ac = triangle_edges(packed_corners)
            packed_area = cross(packed_ab, packed_ac)
            if (math.hypot(*packed_area) <= TANGENT_EPSILON * math.hypot(*packed_ab) * math.hypot(*packed_ac)
                    or dot(source_area, packed_area) <= 0):
                raise ValueError("incident triangle loses spatial area or winding after FLOAT serialization")
            frames = {}
            try:
                face_uvs = [uvs[index] for index in triangle]
                _, _, source_sign = uv_directions(face_uvs, ab, ac)
                packed_uvs = [FLOAT_UV.unpack(FLOAT_UV.pack(*uv)) for uv in face_uvs]
                try:
                    u_direction, v_direction, uv_sign = uv_directions(packed_uvs, packed_ab, packed_ac)
                except UnresolvedUVTangent as exc:
                    raise UnresolvedUVTangent(f"FLOAT serialization: {exc}") from exc
                if uv_sign != source_sign:
                    raise ValueError("incident triangle changes UV0 winding after FLOAT serialization")
                chart = has_authored_chart(normals, authored, tangents, triangle, affected, u_direction, uv_sign)
                uv_normal = cross(u_direction, v_direction)
                corner_signs = {i: tangent_sign(dot(normals[i], uv_normal)) for i in triangle}
                supporting_signs = set()
                conflicting_neighbor = None
                for index in triangle:
                    if index in affected:
                        continue
                    tangent = tangents[index]
                    sign = tangent_sign(dot(cross(normals[index], tangent[:3]), v_direction))
                    if sign and sign != tangent[3]:
                        conflicting_neighbor = index
                    if sign and sign == corner_signs[index] and authored[index][3] in (-1.0, 1.0):
                        supporting_signs.add(sign)
                if conflicting_neighbor is not None and not chart:
                    raise UnresolvedUVTangent(f"authored neighbor {conflicting_neighbor} disagrees with UV0 handedness")
                for index in affected:
                    normal = normals[index]
                    tangent = tangent_projection(u_direction, normal)
                    if tangent is None:
                        raise UnresolvedUVTangent(f"vertex {index} has no projected UV0 tangent")
                    sign = tangent_sign(dot(cross(normal, tangent), v_direction))
                    rank_one = sign == 0.0
                    if rank_one:
                        if conflicting_neighbor is not None:
                            raise UnresolvedUVTangent(f"authored neighbor {conflicting_neighbor} disagrees with UV0 handedness")
                        # Normal interpolation toward a compatible corner gives the
                        # chart's sign where projected derivatives are collinear.
                        adjacent_signs = {corner_signs[i] for i in triangle if i != index and corner_signs[i]}
                        if math.hypot(*cross(normal, v_direction)) <= TANGENT_EPSILON:
                            raise UnresolvedUVTangent(f"vertex {index} has ambiguous UV0 handedness")
                        if len(adjacent_signs) == 1 and supporting_signs == adjacent_signs:
                            sign = next(iter(adjacent_signs))
                        elif not adjacent_signs and chart and has_rank_one_chart_witness(
                            normals, tangents, triangle, affected, normal, tangent
                        ):
                            # A same-normal authored corner fixes the chart's orientation
                            # even when every projected +V direction is collinear.
                            sign = uv_sign
                        else:
                            raise UnresolvedUVTangent(f"vertex {index} has ambiguous UV0 handedness")
                    chart_frame = (tangent, v_direction, uv_sign) if chart and not rank_one else None
                    frames[index] = CornerFrame(
                        location, tangent, v_direction, sign, rank_one, chart_frame
                    )
            except UnresolvedUVTangent:
                if fallback is None:
                    raise
                continue
            repaired_faces.add(location)
            for index, frame in frames.items():
                faces_by_vertex[index].append(frame)

    unused = 0
    copies = []

    def use_fallback(index):
        fallback.add(index)
        tangents[index] = perpendicular_tangent(normals[index])

    for index, faces in sorted(faces_by_vertex.items()):
        if not faces:
            if index in vertex_references_with_area:
                if fallback is None:
                    raise ValueError(f"vertex {index} has no referenced normal-mapped UV0 gradient")
                use_fallback(index)
                continue
            # No positive-area triangle can use this orientation. Still encode
            # a unit tangent perpendicular to the original vertex normal.
            tangents[index] = perpendicular_tangent(normals[index])
            unused += 1
            continue
        normal = normals[index]
        directions = [face.tangent for face in faces]
        conflicts = len({face.sign for face in faces}) != 1 or any(
            dot(a, b) <= 0.0 for i, a in enumerate(directions) for b in directions[i + 1:]
        )
        rejects_average = conflicts
        if not conflicts:
            tangent = unit(tuple(map(sum, zip(*directions))))
            bitangent = cross(normal, tangent)
            rejects_average = any(
                tangent_sign(dot(bitangent, face.v_direction)) * face.sign < (0 if face.rank_one else 1)
                for face in faces
            )
        if not rejects_average and all(
            face.chart is None or (face.chart[2] == face.sign and dot(tangent, face.chart[0]) > TANGENT_EPSILON)
            for face in faces
        ):
            tangents[index] = (*tangent, faces[0].sign)
            continue
        charts = [face.chart for face in faces]
        if any(chart is None for chart in charts):
            if fallback is not None:
                use_fallback(index)
                continue
            if conflicts:
                raise ValueError(f"vertex {index} has conflicting incident UV0 frames")
            raise ValueError(f"vertex {index} has conflicting UV0 handedness after tangent averaging")
        shared = shared_chart_tangent(normal, charts)
        if shared is not None:
            tangents[index] = shared
            continue
        # Keep every original face and all its other corner data. A missing
        # tangent on a shared vertex can need different directions on each face.
        first, *remaining = faces
        tangents[index] = (*first.chart[0], first.chart[2])
        for face in remaining:
            group_index, triangle_index = face.location
            triangle = triangles[group_index][triangle_index]
            new_index = len(tangents)
            triangles[group_index][triangle_index] = tuple(new_index if i == index else i for i in triangle)
            tangents.append((*face.chart[0], face.chart[2]))
            copies.append(index)
    for group_index, triangle_index in sorted(repaired_faces):
        triangle = triangles[group_index][triangle_index]
        if len({tangents[i][3] for i in triangle}) != 1:
            if fallback is None:
                raise ValueError(f"triangle {triangle} has conflicting tangent handedness")
            for index in missing.intersection(triangle):
                use_fallback(index)
    if fallback:
        # A normal-mapped face must have uniform W. Isolate its other corners
        # only where a fallback would otherwise produce an undefined basis.
        for group, mapped in zip(triangles, normal_mapped):
            if not mapped:
                continue
            for triangle_index, triangle in enumerate(group):
                if fallback.isdisjoint(triangle) or all(tangents[i][3] == 1.0 for i in triangle):
                    continue
                replacement = []
                for index in triangle:
                    if tangents[index][3] == 1.0:
                        replacement.append(index)
                    else:
                        replacement.append(len(tangents))
                        original = copies[index - len(positions)] if index >= len(positions) else index
                        projected = tangent_projection(tangents[index][:3], normals[original])
                        tangents.append((*projected, 1.0) if projected is not None else perpendicular_tangent(normals[original]))
                        copies.append(original)
                group[triangle_index] = tuple(replacement)
    return unused, copies


def exported_tangents(positions, normals, uvs, authored, triangles, materials, mesh_name, *, fallback=None):
    # The position reflection and the V flip cancel each other in authored W.
    tangents = []
    for index, tangent in enumerate(authored):
        if not all(map(math.isfinite, tangent)):
            raise ValueError(f"{mesh_name}: non-finite authored tangent at vertex {index}")
        direction = unity_to_gltf(tangent[:3])
        if direction == ZERO or (fallback is not None and tangent_projection(direction, normals[index]) is None):
            tangents.append(None)
        else:
            tangents.append((*unit(direction), -1.0 if tangent[3] < 0 else 1.0))
    missing = {index for index, tangent in enumerate(tangents) if tangent is None}
    copies = []
    if missing:
        normal_mapped = [material_has_normal(pointer) for pointer in materials]
        try:
            unused, copies = recover_zero_tangents(positions, normals, uvs, authored, tangents, triangles, normal_mapped, missing, fallback)
        except ValueError as exc:
            raise ValueError(f"{mesh_name}: zero-tangent recovery failed: {exc}") from exc
        recovered = len(missing) - unused - len(fallback or ())
        if recovered:
            print(f"{mesh_name}: recovered {recovered} zero authored tangent directions from UV0", flush=True)
        if unused:
            print(f"{mesh_name}: supplied perpendicular tangents at {unused} vertices with no positive-area reference", flush=True)
        if copies:
            print(f"{mesh_name}: added {len(copies)} tangent seam vertices", flush=True)
    return tangents, copies


def transform_point(point, transform):
    position, rotation, scale = transform
    scaled = tuple(a * b for a, b in zip(point, scale))
    first = cross(rotation[:3], scaled)
    second = cross(rotation[:3], first)
    return tuple(p + t + 2 * (a * rotation[3] + b) for p, t, a, b in zip(scaled, position, first, second))


def bounds(points):
    channels = list(zip(*points))
    return [tuple(map(min, channels)), tuple(map(max, channels))]


def normal_image(image):
    # Unity DXT5nm can store X in alpha and Y in green, with R/B fixed to white.
    red, green, blue, alpha = image.split()
    packed = red.getextrema() == blue.getextrema() == (255, 255)
    if packed:
        # A saturated constant X in these packed textures carries no horizontal detail.
        red = Image.new("L", image.size, 128) if alpha.getextrema() == (255, 255) else alpha
    green = ImageOps.invert(green)
    if not packed:
        return Image.merge("RGB", (red, green, blue))

    # Reconstruct a forward-facing unit vector from the packed two-channel map.
    output = bytearray()
    for r, g in zip(red.tobytes(), green.tobytes()):
        x, y = 2 * r / 255 - 1, 2 * g / 255 - 1
        scale = max(1.0, math.hypot(x, y))
        x, y = x / scale, y / scale
        z = math.sqrt(max(0.0, 1 - x * x - y * y))
        output.extend(round(127.5 * (value + 1)) for value in (x, y, z))
    return Image.frombytes("RGB", image.size, bytes(output))


def srgb_to_linear(value):
    return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4


def linear_channel(image, channel, texture):
    data = image.getchannel(channel)
    if channel != "A" and getattr(texture, "m_ColorSpace", 0) == 1:
        data = data.point([round(255 * srgb_to_linear(value / 255)) for value in range(256)])
    return data


def packed_normal_image(texture, image):
    red = linear_channel(image, "R", texture)
    green = linear_channel(image, "G", texture)
    alpha = image.getchannel("A")
    output = bytearray()
    for r, g, a in zip(red.tobytes(), green.tobytes(), alpha.tobytes()):
        x, y = 2 * r * a / 65025 - 1, 1 - 2 * g / 255
        length = max(1.0, math.hypot(x, y))
        x, y = x / length, y / length
        z = math.sqrt(max(0.0, 1 - x * x - y * y))
        output.extend(round(127.5 * (axis + 1)) for axis in (x, y, z))
    return Image.frombytes("RGB", image.size, bytes(output))


def read_texture(reader):
    texture = reader.read()
    image = texture.image
    if image is None or min(image.size) <= 0:
        raise ValueError(f"{texture.m_Name}: unreadable texture data")
    return texture, image.convert("RGBA")


def most_common_colour(image):
    """The most frequent RGB colour; ties go to the lowest (r, g, b)."""
    rgb = image.convert("RGB")
    return min(rgb.getcolors(rgb.width * rgb.height), key=lambda item: (-item[0], item[1]))[1]


def base_colour_texture_ids(assets_file):
    """Path IDs of the textures that some material in the file binds in a base colour slot."""
    ids = set()
    for reader in assets_file.objects.values():
        if reader.type.name != "Material":
            continue
        try:
            for slot, binding in reader.read().m_SavedProperties.m_TexEnvs:
                if slot in BASE_SLOTS and binding.m_Texture:
                    ids.add(binding.m_Texture.path_id)
        except Exception:
            continue
    return ids


def plain_seat_texture(template):
    """The plainest seat texture in the template's serialized file, or None.

    Candidates are Texture2D objects whose name matches SEAT_TEXTURE_NAME, that some material
    binds as base colour, that are fully opaque and not a shared template, and whose RGB
    standard deviation is at most PLAIN_TEXTURE_MAX_STDDEV in every channel. Ties go to the
    lower spread, then the name, then the path ID.
    """
    candidates = []
    base_colour = None
    for reader in template.assets_file.objects.values():
        if reader.path_id == template.path_id or reader.type.name != "Texture2D":
            continue
        name = reader.peek_name() or ""
        if not SEAT_TEXTURE_NAME.search(name):
            continue
        if base_colour is None:
            base_colour = base_colour_texture_ids(template.assets_file)
        if reader.path_id not in base_colour:
            continue
        try:
            _, image = read_texture(reader)
        except Exception:
            continue
        if image.getchannel("A").getextrema() != (255, 255) or sha1(image.tobytes()).hexdigest() in SHARED_TEMPLATE_TEXTURES:
            continue
        spread = max(ImageStat.Stat(image.convert("RGB")).stddev)
        if spread <= PLAIN_TEXTURE_MAX_STDDEV:
            candidates.append((spread, name, reader.path_id, reader))
    return min(candidates, key=lambda candidate: candidate[:3])[3] if candidates else None


def is_urp_additive(floats):
    return (floats.get("_Surface", floats.get("_BUILTIN_Surface")) == 1
            and floats.get("_AlphaClip", floats.get("_BUILTIN_AlphaClip", 0)) == 0
            and floats.get("_SrcBlend") in (1, 5) and floats.get("_DstBlend") == 1)


def material_mode(material, floats, shader):
    surface = floats.get("_Surface", floats.get("_BUILTIN_Surface", 0.0))
    clip = floats.get("_AlphaClip", floats.get("_BUILTIN_AlphaClip", 0.0))
    if shader == "Universal Render Pipeline/Lit":
        additive = is_urp_additive(floats)
        state = {"_SrcBlend": (1, 5) if surface == 1 else (1,),
                 "_DstBlend": (1,) if additive else (10,) if surface == 1 else (0,),
                 "_SrcBlendAlpha": (0, 1, 5) if surface == 1 else (1,),
                 "_DstBlendAlpha": (0, 1, 10) if additive else (0, 10) if surface == 1 else (0,),
                 "_ZWrite": (0, 1) if surface == 1 else (1,),
                 "_AlphaToMask": (0, 1) if clip else (0,)}
        if surface not in (0, 1) or clip not in (0, 1) or any(
                name in floats and floats[name] not in values for name, values in state.items()):
            raise ValueError(f"{material.m_Name}: unsupported URP Lit surface settings")
    if shader == CHANNEL_SPLIT:
        if surface not in (0, 1, 2, 3):
            raise ValueError(f"{material.m_Name}: unsupported ChannelSplit surface settings")
        return {0: "OPAQUE", 1: "MASK", 2: "BLEND", 3: "BLEND"}[surface], surface
    if shader == "Standard" or shader.startswith("Standard ("):
        mode = floats.get("_Mode", 0)
        if mode not in (0, 1, 2, 3):
            raise ValueError(f"{material.m_Name}: unsupported Standard surface settings")
        return ("OPAQUE", "MASK", "BLEND", "BLEND")[int(mode)], mode
    if not math.isfinite(surface) or not math.isfinite(clip):
        raise ValueError(f"{material.m_Name}: non-finite surface settings")
    return "MASK" if clip else "BLEND" if surface else "OPAQUE", surface


def texture_binding_key(binding):
    reader = binding.m_Texture.deref()
    return (
        id(reader.assets_file), reader.path_id,
        binding.m_Scale.x, binding.m_Scale.y, binding.m_Offset.x, binding.m_Offset.y,
    )


class StadiumGLB:
    def __init__(self):
        self.template_fixes = {}
        self.data = bytearray()
        self.gltf = {"asset": {"version": "2.0", "generator": "fm27_stadium_to_glb"}, "scene": 0}
        self.extensions = set()
        self.images = {}
        self.materials = {}
        self.sampler_indices = {}
        self.material_report = []
        self.pitch_reference = {}
        self.channel_split_shaders = {}

    def append(self, key, value):
        values = self.gltf.setdefault(key, [])
        values.append(value)
        return len(values) - 1

    def buffer_view(self, data, target=None):
        self.data.extend(b"\0" * (-len(self.data) % 4))
        view = {"buffer": 0, "byteOffset": len(self.data), "byteLength": len(data)}
        if target is not None:
            view["target"] = target
        self.data.extend(data)
        return self.append("bufferViews", view)

    def accessor(self, values, components, *, indices=False, position=False):
        code, component_type, target = ("I", 5125, 34963) if indices else ("f", 5126, 34962)
        if not indices and any(not all(map(math.isfinite, value)) for value in values):
            raise ValueError("Non-finite vertex attribute")
        pack = struct.Struct(f"<{components}{code}").pack
        view = self.buffer_view(b"".join(pack(*value) for value in values), target)
        accessor = {"bufferView": view, "componentType": component_type, "count": len(values)}
        accessor["type"] = "SCALAR" if components == 1 else f"VEC{components}"
        if position:
            accessor["min"], accessor["max"] = bounds(values)
        return self.append("accessors", accessor)

    def sampler(self, settings):
        wrap = {0: 10497, 1: 33071, 2: 33648, 3: 33071}
        filtering = {0: (9728, 9984), 1: (9729, 9985), 2: (9729, 9987)}
        mag, minimum = filtering[settings.m_FilterMode]
        key = (mag, minimum, wrap[settings.m_WrapU], wrap[settings.m_WrapV])
        if key not in self.sampler_indices:
            sampler = dict(zip(("magFilter", "minFilter", "wrapS", "wrapT"), key))
            self.sampler_indices[key] = self.append("samplers", sampler)
        return self.sampler_indices[key]

    def embed_texture(self, image, settings, name):
        png = BytesIO()
        image.save(png, format="PNG")
        source = self.append("images", {
            "name": name, "bufferView": self.buffer_view(png.getvalue()), "mimeType": "image/png",
        })
        return self.append("textures", {"sampler": self.sampler(settings), "source": source})

    def texture_info(self, index, binding):
        scale = (binding.m_Scale.x, binding.m_Scale.y)
        offset = (binding.m_Offset.x, binding.m_Offset.y)
        if not all(map(math.isfinite, (*scale, *offset))):
            raise ValueError("non-finite texture coordinates")
        info = {"index": index}
        if scale != (1.0, 1.0) or offset != (0.0, 0.0):
            self.extensions.add("KHR_texture_transform")
            info["extensions"] = {"KHR_texture_transform": {"scale": scale, "offset": (offset[0], 1 - scale[1] - offset[1])}}
        return info

    def shared_template_fix(self, reader):
        """Check a base colour texture against SHARED_TEMPLATE_TEXTURES once per texture.

        Returns None for any other texture. For a template it returns {"replacement": ...,
        "log": ...}, where the replacement is ("texture", reader), ("flat", texture index), or
        None when no replacement could be built and the template is kept.
        """
        key = (id(reader.assets_file), reader.path_id)
        if key not in self.template_fixes:
            self.template_fixes[key] = self._shared_template_fix(reader)
        return self.template_fixes[key]

    def _shared_template_fix(self, reader):
        # Detection and replacement never fail a conversion: the normal texture path still
        # reports unreadable textures, and a failed replacement keeps the template and logs why.
        try:
            texture = reader.read()
            if (texture.m_Width, texture.m_Height) not in {size for size, _ in SHARED_TEMPLATE_TEXTURES.values()}:
                return None
            digest = sha1(texture.image.convert("RGBA").tobytes()).hexdigest()
        except Exception:
            return None
        if digest not in SHARED_TEMPLATE_TEXTURES:
            return None
        log = {"kind": "shared_template_texture", "texture": f"{texture.m_Name}_{reader.path_id}",
               "template": SHARED_TEMPLATE_TEXTURES[digest][1]}
        try:
            seat = plain_seat_texture(reader)
            if seat is not None:
                replacement = ("texture", seat)
                log["replacement"] = f"{seat.peek_name()}_{seat.path_id}"
            else:
                rgb = most_common_colour(texture.image)
                name = f"{texture.m_Name}_{reader.path_id}_flat_{''.join(f'{value:02x}' for value in rgb)}"
                image = Image.new("RGB", (4, 4), rgb)
                replacement = ("flat", self.embed_texture(image, texture.m_TextureSettings, name))
                log["replacement"] = name
        except Exception as error:
            replacement = None
            log.update(replacement=None, skipped=f"{type(error).__name__}: {error}")
        return {"replacement": replacement, "log": log}

    def texture(self, binding, role, *, uv=None, strength=1.0, base_color=False):
        reader = binding.m_Texture.deref()
        fix = self.shared_template_fix(reader) if base_color else None
        if fix is not None and fix["replacement"] is not None:
            kind, value = fix["replacement"]
            if kind == "flat":
                return self.texture_info(value, uv if uv is not None else binding), (255, 255)
            reader = value
        cache_key = (id(reader.assets_file), reader.path_id, role, strength)
        if cache_key not in self.images:
            texture, image = read_texture(reader)
            alpha = image.getchannel("A").getextrema()
            if role == "normalTexture":
                image = normal_image(image)
            elif role == "packed_normal":
                if getattr(texture, "m_TextureFormat", None) == 12:
                    image = packed_normal_image(texture, image)
                else:
                    image = normal_image(image)
            elif role == "ao_green":
                channel = linear_channel(image, "G", texture)
                ao = channel.point([round(255 + (value - 255) * strength) for value in range(256)])
                white = Image.new("L", ao.size, 255)
                image = Image.merge("RGB", (ao, white, white))
            elif role == "metal_gloss":
                metal = linear_channel(image, "R", texture)
                rough = image.getchannel("A").point([round(255 - value * strength) for value in range(256)])
                image = Image.merge("RGB", (Image.new("L", image.size, 255), rough, metal))
            elif alpha == (255, 255):
                image = image.convert("RGB")
            index = self.embed_texture(image, texture.m_TextureSettings, f"{texture.m_Name}_{reader.path_id}")
            self.images[cache_key] = index, alpha
        index, alpha = self.images[cache_key]
        return self.texture_info(index, uv if uv is not None else binding), alpha

    def channel_split_srm(self, textures, base, ao, gloss, metal):
        readers = tuple(textures[name].m_Texture.deref() if name in textures else None for name in CHANNEL_SPLIT_SRM)
        if not any(readers):
            return None
        key = ("channel_split_srm", tuple((id(r.assets_file), r.path_id) if r else None for r in readers), ao, gloss, metal)
        if key not in self.images:
            maps = [read_texture(reader) if reader else None for reader in readers]
            present = [item for item in maps if item is not None]
            first, first_image = present[0]

            def signature(texture, image):
                settings = texture.m_TextureSettings
                return (image.size, getattr(texture, "m_MipCount", 1), settings.m_FilterMode,
                        settings.m_WrapU, settings.m_WrapV, getattr(settings, "m_Aniso", 1),
                        getattr(settings, "m_MipBias", 0))

            if any(signature(*item) != signature(first, first_image) for item in present[1:]):
                return None
            red, green, blue = [linear_channel(item[1], "R", item[0]) if item else Image.new("L", first_image.size, default)
                                for item, default in zip(maps, (255, 255, 0))]
            red = red.point([round(255 + (value - 255) * ao) for value in range(256)])
            green = green.point([round(255 + (value - 255) * gloss) for value in range(256)])
            blue = blue.point([round(value * metal) for value in range(256)])
            image = Image.merge("RGB", (red, green, blue))
            self.images[key] = self.embed_texture(image, first.m_TextureSettings, f"{first.m_Name}_SRM")
        return self.texture_info(self.images[key], base)

    def material(self, pointer, *, without_uv0=False):
        reader = pointer.deref()
        key = (id(reader.assets_file), reader.path_id)
        removed_slots = []
        if without_uv0:
            material = reader.read()
            removed_slots = sorted(name for name, binding in material.m_SavedProperties.m_TexEnvs
                                   if binding.m_Texture)
            if removed_slots:
                key = (*key, "without_uv0")
        if key in self.materials:
            return self.materials[key]
        if not without_uv0:
            material = reader.read()
        shader_reader = material.m_Shader.deref()
        shader_object = shader_reader.read()
        shader = shader_object.m_ParsedForm.m_Name
        saved = material.m_SavedProperties
        floats = dict(saved.m_Floats)
        colors = dict(saved.m_Colors)
        textures = {name: binding for name, binding in saved.m_TexEnvs if binding.m_Texture}
        keywords = material.m_ValidKeywords or material.m_ShaderKeywords or ()
        keywords = set(keywords.split() if isinstance(keywords, str) else keywords)
        urp = shader == "Universal Render Pipeline/Lit"
        standard = shader == "Standard" or shader.startswith("Standard (")
        split = shader == CHANNEL_SPLIT
        unity_pbr = urp or standard or split
        preferred = ("_BaseMap", "_MainTex", *BASE_SLOTS) if urp or split else ("_MainTex", *BASE_SLOTS) if standard else BASE_SLOTS
        base_name = next((name for name in preferred if name in textures), None)
        base = textures.get(base_name)
        color_slots = ("_Color", "_BaseColor", "baseColorFactor") if standard else (
            ("_BaseColor", "_Color", "baseColorFactor") if unity_pbr else ("baseColorFactor", "_BaseColor", "_Color"))
        color_name = next((name for name in color_slots if name in colors), None)
        tint = colors.get(color_name)
        if base is None and tint is None and not unity_pbr:
            raise ValueError(f"{material.m_Name}: no usable surface definition")
        if removed_slots:
            base = None
            textures = {}
        factor = (tint.r, tint.g, tint.b, tint.a) if tint is not None else (1.0, 1.0, 1.0, 1.0)
        if split:
            factor = (*map(srgb_to_linear, factor[:3]), factor[3])
        mode, surface = material_mode(material, floats, shader)
        cull = floats.get("_Cull", floats.get("_BUILTIN_CullMode", 2.0))
        if not math.isfinite(cull):
            raise ValueError(f"{material.m_Name}: non-finite culling mode")
        pbr = {
            "baseColorFactor": factor,
            "metallicFactor": floats.get("metallicFactor", float("metallicRoughnessTexture" in textures)),
            "roughnessFactor": floats.get("roughnessFactor", 1.0),
        }
        result = {"name": material.m_Name, "pbrMetallicRoughness": pbr}
        warnings = []
        if removed_slots:
            warnings.append({"kind": "missing_uv0_texture_fallback", "texture_slots": removed_slots})
        consumed = {base_name}
        if split:
            pbr.update(metallicFactor=0.0, roughnessFactor=1.0)
        elif urp or standard:
            pbr.update(metallicFactor=floats.get("_Metallic", 0.0),
                       roughnessFactor=1.0 - floats.get("_Smoothness", floats.get("_Glossiness", 0.5)))
        alpha = (255, 255)
        if base is not None:
            pbr["baseColorTexture"], alpha = self.texture(base, "color", base_color=True)
            base_reader = base.m_Texture.deref()
            fix = self.template_fixes.get((id(base_reader.assets_file), base_reader.path_id))
            if fix is not None:
                warnings.append(fix["log"])
            for name in set(BASE_SLOTS) & textures.keys():
                if texture_binding_key(textures[name]) == texture_binding_key(base):
                    consumed.add(name)
        if "metallicRoughnessTexture" in textures:
            pbr["metallicRoughnessTexture"], _ = self.texture(textures["metallicRoughnessTexture"], "color")
            consumed.add("metallicRoughnessTexture")
        elif (urp or standard) and "_MetallicGlossMap" in textures and floats.get("_WorkflowMode", 1.0) == 1.0 and not floats.get("_SmoothnessTextureChannel", 0.0):
            gloss = floats.get("_Smoothness", floats.get("_GlossMapScale", 1.0))
            if not 0.0 <= gloss <= 1.0:
                raise ValueError(f"{material.m_Name}: invalid metallic gloss strength")
            pbr["metallicRoughnessTexture"], _ = self.texture(textures["_MetallicGlossMap"], "metal_gloss", uv=base, strength=gloss)
            pbr.update(metallicFactor=1.0, roughnessFactor=1.0)
            consumed.add("_MetallicGlossMap")
        normal = normal_slot(textures)
        if normal:
            packed = normal == "_BumpMap" or split and normal == "_NRM_Green"
            role = "packed_normal" if packed else "normalTexture"
            result["normalTexture"], _ = self.texture(textures[normal], role, uv=base if urp or split else None)
            result["normalTexture"]["scale"] = floats.get("normalScale", floats.get("_BumpScale", floats.get("_NormalScale", 1.0)))
            if not math.isfinite(result["normalTexture"]["scale"]):
                raise ValueError(f"{material.m_Name}: non-finite normal strength")
            consumed.add(normal)
        if split:
            shader_key = (id(shader_reader.assets_file), shader_reader.path_id)
            if shader_key not in self.channel_split_shaders:
                self.channel_split_shaders[shader_key] = (getattr(shader_object, "platforms", None) == [4]
                    and sha256(bytes(getattr(shader_object, "compressedBlob", ()) or ())).hexdigest() in CHANNEL_SPLIT_SHADERS)
            if self.channel_split_shaders[shader_key] and "_USE_MTL" not in keywords and base is not None:
                scales = (floats.get("_SRM_RedScale", 1.0) * floats.get("_OcclusionStrength", 1.0),
                          floats.get("_SRM_GreenScale", 1.0) * floats.get("_Smoothness", 0.5),
                          floats.get("_SRM_BlueScale", 1.0) * floats.get("_Metallic", 1.0))
                if all(0.0 <= scale <= 1.0 for scale in scales) and (srm := self.channel_split_srm(textures, base, *scales)):
                    pbr["metallicRoughnessTexture"] = srm
                    pbr["metallicFactor"] = 1.0
                    if "_SRM_Red" in textures:
                        result["occlusionTexture"] = srm
                    consumed.update(CHANNEL_SPLIT_SRM)
            if (textures.keys() & set(CHANNEL_SPLIT_SRM)) - consumed:
                warnings.append({"kind": "channel_split_safe_factors", "reason": "unverified channel layout, scale or sampler"})
        ao = next((name for name in ("occlusionTexture", "_OcclusionMap") if name in textures), None)
        if ao and "occlusionTexture" not in result:
            strength = floats.get("occlusionStrength", floats.get("_OcclusionStrength", 1.0))
            if not 0.0 <= strength <= 1.0:
                raise ValueError(f"{material.m_Name}: invalid occlusion strength")
            if ao == "occlusionTexture":
                result[ao], _ = self.texture(textures[ao], "color")
                result[ao]["strength"] = strength
            else:
                result["occlusionTexture"], _ = self.texture(textures[ao], "ao_green", uv=base if unity_pbr else None,
                                                              strength=strength)
            consumed.add(ao)
        for slot in ("emissiveTexture", "specularTexture"):
            if slot not in textures:
                continue
            info, _ = self.texture(textures[slot], "color")
            if slot == "emissiveTexture":
                result[slot] = info
            else:
                self.extensions.add("KHR_materials_specular")
                result["extensions"] = {"KHR_materials_specular": {slot: info, "specularFactor": floats.get("specularFactor", 1.0)}}
            consumed.add(slot)
        emissive = colors.get("emissiveFactor") or colors.get("_EmissionColor")
        if emissive is not None and any((emissive.r, emissive.g, emissive.b)):
            rgb = (emissive.r, emissive.g, emissive.b)
            if not all(math.isfinite(channel) and channel >= 0 for channel in rgb):
                raise ValueError(f"{material.m_Name}: invalid emissive factor")
            strength = max(1.0, *rgb)
            result["emissiveFactor"] = tuple(channel / strength for channel in rgb) if strength > 1.0 else rgb
            if strength > 1.0:
                self.extensions.add("KHR_materials_emissive_strength")
                result.setdefault("extensions", {})["KHR_materials_emissive_strength"] = {"emissiveStrength": strength}
        if split and surface == 3:
            glass = colors.get("_GlassTint")
            glass_rgb = (glass.r, glass.g, glass.b) if glass is not None else (0.9, 0.95, 1.0)
            factor = (*(channel * srgb_to_linear(tint) for channel, tint in zip(factor, glass_rgb)),
                      factor[3] * floats.get("_GlassAlpha", 0.3))
            pbr.update(baseColorFactor=factor, roughnessFactor=1.0 - floats.get("_GlassSmoothness", 0.95))
        if not all(0.0 <= value <= 1.0 for value in (*factor, pbr["metallicFactor"], pbr["roughnessFactor"])):
            raise ValueError(f"{material.m_Name}: invalid material factors")
        if mode == "MASK":
            cutoff = floats.get("_Cutoff", 0.5) if unity_pbr else floats.get("alphaCutoff", floats.get("_Cutoff", 0.5))
            if not 0.0 <= cutoff <= 1.0:
                raise ValueError(f"{material.m_Name}: invalid alpha cutoff")
            result["alphaCutoff"] = cutoff
        elif mode == "BLEND" and not unity_pbr and alpha == (255, 255) and factor[3] == 1.0:
            mode = "OPAQUE"
        if mode == "BLEND" and urp and is_urp_additive(floats):
            warnings.append({"kind": "transparent_blend_approximation", "source_blend": "additive",
                             "reason": "glTF BLEND uses straight alpha instead of additive color"})
        elif mode == "BLEND" and ("_ALPHAPREMULTIPLY_ON" in keywords or split and surface == 3):
            warnings.append({"kind": "transparent_blend_approximation", "reason": "glTF BLEND uses straight alpha"})
        result["alphaMode"] = mode
        result["doubleSided"] = cull == 0.0
        extra_slots = sorted(textures.keys() - consumed)
        known_properties = {
            "_Surface", "_BUILTIN_Surface", "_Mode", "_AlphaClip", "_BUILTIN_AlphaClip", "_Cull", "_BUILTIN_CullMode",
            "_Cutoff", "alphaCutoff", "_SrcBlend", "_DstBlend", "_SrcBlendAlpha", "_DstBlendAlpha", "_ZWrite", "_AlphaToMask",
            "_Metallic", "_Smoothness", "_Glossiness", "_GlossMapScale", "metallicFactor", "roughnessFactor", "_BumpScale",
            "_NormalScale", "normalScale", "_OcclusionStrength", "occlusionStrength", "_WorkflowMode", "_SmoothnessTextureChannel",
            "_SRM_RedScale", "_SRM_GreenScale", "_SRM_BlueScale", "specularFactor", "emissiveFactor", "_EmissionColor",
            "_GlassTint", "_GlassAlpha", "_GlassSmoothness", color_name,
        }
        extra_properties = sorted((floats.keys() | colors.keys() | dict(getattr(saved, "m_Ints", ()) or ()).keys()) - known_properties)
        if extra_slots or extra_properties:
            warnings.append({"kind": "ignored_material_inputs", "texture_slots": extra_slots, "shader_properties": extra_properties})
        self.material_report.append({
            "name": material.m_Name, "path_id": reader.path_id, "shader": shader,
            "surface": surface, "alpha_clip": mode == "MASK", "cull": cull,
            "base_color_alpha_range": alpha, "base_color_alpha_factor": factor[3], "gltf_alpha_mode": mode,
            "warnings": warnings,
        })
        self.materials[key] = self.append("materials", result)
        return self.materials[key]

    def mesh(self, mesh, materials, positions, handler, triangles, *, generated_normals=None,
             uv0_override=None, tangents_override=None):
        if len(materials) != len(triangles) or any(not pointer for pointer in materials):
            raise ValueError(f"{mesh.m_Name}: expected one valid material per submesh")
        normals = (generated_normals if generated_normals is not None else
                   [unit(unity_to_gltf(normal)) for normal in handler.m_Normals])
        uv0_src = handler.m_UV0 if uv0_override is None else uv0_override
        uvs = [(u, 1 - v) for u, v in (uv0_src or ())]
        uvs1 = [(u, 1 - v) for u, v in handler.m_UV1] if handler.m_UV1 else []
        colors = handler.m_Colors
        tangents, copies = [], []
        fallback = set()
        authored = handler.m_Tangents if tangents_override is None else tangents_override
        if uvs and not authored and any(material_has_normal(pointer) for pointer in materials):
            authored = [(*ZERO, 1.0)] * len(positions)
        if authored:
            if len(authored) != len(positions):
                raise ValueError(f"{mesh.m_Name}: tangent count differs from vertex count")
            if not all(math.isfinite(value) for tangent in authored for value in tangent):
                raise ValueError(f"{mesh.m_Name}: non-finite authored tangent")
            if uvs:
                tangents, copies = exported_tangents(positions, normals, uvs, authored, triangles, materials, mesh.m_Name,
                                                      fallback=fallback)
        if copies:
            positions = positions + [positions[i] for i in copies]
            normals.extend(normals[i] for i in copies)
            uvs.extend(uvs[i] for i in copies)
            if uvs1:
                uvs1.extend(uvs1[i] for i in copies)
            if colors:
                colors = [*colors, *(colors[i] for i in copies)]
        attributes = {
            "POSITION": self.accessor(positions, 3, position=True),
            "NORMAL": self.accessor(normals, 3),
        }
        if uvs:
            attributes["TEXCOORD_0"] = self.accessor(uvs, 2)
        if uvs1:
            attributes["TEXCOORD_1"] = self.accessor(uvs1, 2)
        if tangents:
            attributes["TANGENT"] = self.accessor(tangents, 4)
        if colors:
            attributes["COLOR_0"] = self.accessor(colors, 4)

        primitives = [{
            "attributes": attributes,
            "indices": self.accessor([(index,) for tri in group for index in tri], 1, indices=True),
            "material": self.material(material, without_uv0=not uvs),
        } for group, material in zip(triangles, materials)]
        return self.append("meshes", {"name": mesh.m_Name, "primitives": primitives}), len(copies), len(fallback)

    def to_bytes(self, roots):
        self.data.extend(b"\0" * (-len(self.data) % 4))
        self.gltf["buffers"] = [{"byteLength": len(self.data)}]
        self.gltf["scenes"] = [{"nodes": roots}]
        if self.extensions:
            self.gltf["extensionsUsed"] = sorted(self.extensions)
        metadata = json.dumps(self.gltf, separators=(",", ":"), allow_nan=False).encode("utf-8")
        metadata += b" " * (-len(metadata) % 4)
        header = struct.pack("<4sII", b"glTF", 2, 28 + len(metadata) + len(self.data))
        return header + struct.pack("<I4s", len(metadata), b"JSON") + metadata + struct.pack("<I4s", len(self.data), b"BIN\0") + self.data


def inspect_geometry(positions, normals, triangles):
    signs = Counter()
    for a, b, c in triangles:
        if not all(0 <= index < len(positions) for index in (a, b, c)):
            raise ValueError(f"Triangle index out of range: {(a, b, c)}")
        u = tuple(end - start for start, end in zip(positions[a], positions[b]))
        v = tuple(end - start for start, end in zip(positions[a], positions[c]))
        n = tuple(sum(axis) for axis in zip(normals[a], normals[b], normals[c]))
        dot = sum(side * direction for side, direction in zip(cross(u, v), n))
        signs["outward" if dot > 0 else "inward" if dot < 0 else "zero_dot"] += 1
    return dict(signs)


def world_positions(points, chain):
    for transform in reversed(chain):
        points = [transform_point(point, transform) for point in points]
    return points


def active_mesh(component):
    if not {"MeshFilter", "MeshRenderer"} <= component.keys():
        return None, None
    renderer = component["MeshRenderer"].read()
    return (component["MeshFilter"].read().m_Mesh if renderer.m_Enabled else None), renderer


def local_transform(transform, name):
    position = xyz(transform.m_LocalPosition)
    q = transform.m_LocalRotation
    rotation = unit((q.x, q.y, q.z, q.w))
    scale = xyz(transform.m_LocalScale)
    if not all(map(math.isfinite, (*position, *scale))):
        raise ValueError(f"{name}: non-finite transform")
    return position, rotation, scale


def static_renderers(transform, parents=()):
    obj = transform.m_GameObject.read()
    if not obj.m_IsActive:
        return
    chain = (*parents, local_transform(transform, obj.m_Name))
    mesh, renderer = active_mesh(components(obj))
    if mesh:
        yield obj.m_Name, mesh, renderer, chain
    for child in transform.m_Children:
        yield from static_renderers(child.read(), chain)


def source_texture_names(renderer):
    for material in renderer.m_Materials:
        if not material:
            continue
        for _, binding in material.read().m_SavedProperties.m_TexEnvs:
            if binding.m_Texture:
                yield binding.m_Texture.deref().peek_name()


def _align_ue_point(point, ground_offset, long_axis):
    px = point[0] + ground_offset[0]
    py = point[1] + ground_offset[1]
    pz = point[2] + ground_offset[2]
    return (-py, px, pz) if long_axis else (px, py, pz)


def _should_drop_playable_field_triangle(va, vb, vc):
    tx0, tx1 = min(va[0], vb[0], vc[0]), max(va[0], vb[0], vc[0])
    ty0, ty1 = min(va[1], vb[1], vc[1]), max(va[1], vb[1], vc[1])
    tz0, tz1 = min(va[2], vb[2], vc[2]), max(va[2], vb[2], vc[2])
    if tx1 < -5250.0 or tx0 > 5250.0 or ty1 < -3400.0 or ty0 > 3400.0 or tz1 < -0.25 or tz0 > 250.0:
        return False
    # Flat ground-level decals/overlays on the pitch (e.g. rain, confetti, center_nr, ad strips).
    if -0.25 <= tz0 and tz1 <= 7.0:
        ab = (vb[0] - va[0], vb[1] - va[1], vb[2] - va[2])
        ac = (vc[0] - va[0], vc[1] - va[1], vc[2] - va[2])
        n = cross(ab, ac)
        norm = math.hypot(*n)
        if norm > 0.0 and abs(n[2]) >= 0.95 * norm:
            return True
    # Tiny stray slivers or origin stubs inside the pitch prism (excluding the 4 corner flags).
    ox0, ox1 = max(tx0, -5250.0), min(tx1, 5250.0)
    oy0, oy1 = max(ty0, -3400.0), min(ty1, 3400.0)
    if (ox1 - ox0) <= 25.0 and (oy1 - oy0) <= 25.0:
        cx = 0.5 * (ox0 + ox1)
        cy = 0.5 * (oy0 + oy1)
        if not (abs(cx) > 5150.0 and abs(cy) > 3300.0):
            return True
    return False


def _quat_to_mat3(q):
    x, y, z, w = q
    return (
        (1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)),
        (2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)),
        (2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)),
    )


def _mat3_mul(a, b):
    return tuple(
        tuple(sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3))
        for i in range(3)
    )


def _mat3_vec(m, v):
    return (
        m[0][0] * v[0] + m[0][1] * v[1] + m[0][2] * v[2],
        m[1][0] * v[0] + m[1][1] * v[1] + m[1][2] * v[2],
        m[2][0] * v[0] + m[2][1] * v[1] + m[2][2] * v[2],
    )


def _mat3_det(m):
    return (
        m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1])
        - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
        + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0])
    )


def _mat3_inv_transpose(m):
    det = _mat3_det(m)
    if abs(det) <= 1e-18:
        return None
    c00 = (m[1][1] * m[2][2] - m[1][2] * m[2][1]) / det
    c01 = (m[1][2] * m[2][0] - m[1][0] * m[2][2]) / det
    c02 = (m[1][0] * m[2][1] - m[1][1] * m[2][0]) / det
    c10 = (m[2][1] * m[0][2] - m[2][2] * m[0][1]) / det
    c11 = (m[2][2] * m[0][0] - m[2][0] * m[0][2]) / det
    c12 = (m[2][0] * m[0][1] - m[2][1] * m[0][0]) / det
    c20 = (m[0][1] * m[1][2] - m[0][2] * m[1][1]) / det
    c21 = (m[0][2] * m[1][0] - m[0][0] * m[1][2]) / det
    c22 = (m[0][0] * m[1][1] - m[0][1] * m[1][0]) / det
    return ((c00, c01, c02), (c10, c11, c12), (c20, c21, c22))


def _mat3_to_quat(m):
    trace = m[0][0] + m[1][1] + m[2][2]
    if trace > 0.0:
        s = math.sqrt(trace + 1.0) * 2.0
        return unit(((m[2][1] - m[1][2]) / s, (m[0][2] - m[2][0]) / s, (m[1][0] - m[0][1]) / s, 0.25 * s))
    if m[0][0] > m[1][1] and m[0][0] > m[2][2]:
        s = math.sqrt(1.0 + m[0][0] - m[1][1] - m[2][2]) * 2.0
        return unit((0.25 * s, (m[0][1] + m[1][0]) / s, (m[0][2] + m[2][0]) / s, (m[2][1] - m[1][2]) / s))
    if m[1][1] > m[2][2]:
        s = math.sqrt(1.0 + m[1][1] - m[0][0] - m[2][2]) * 2.0
        return unit(((m[0][1] + m[1][0]) / s, 0.25 * s, (m[1][2] + m[2][1]) / s, (m[0][2] - m[2][0]) / s))
    s = math.sqrt(1.0 + m[2][2] - m[0][0] - m[1][1]) * 2.0
    return unit(((m[0][2] + m[2][0]) / s, (m[1][2] + m[2][1]) / s, 0.25 * s, (m[1][0] - m[0][1]) / s))


def _level_pitch_quaternion(chain):
    mat, _ = _chain_world_linear(chain)
    ex = unit((mat[0][0], mat[1][0], mat[2][0]))
    ey = unit((mat[0][1], mat[1][1], mat[2][1]))
    if ey[1] < 0.0:
        ey = (-ey[0], -ey[1], -ey[2])
    if abs(ey[1]) >= 0.9999 and max(abs(ex[0]), abs(ex[2])) >= 0.9999:
        return None
    ez_s = unit(cross(ex, ey))
    ex_s = unit(cross(ey, ez_s))
    if abs(ex_s[0]) >= abs(ex_s[2]):
        tx = (1.0 if ex_s[0] >= 0.0 else -1.0, 0.0, 0.0)
    else:
        tx = (0.0, 0.0, 1.0 if ex_s[2] >= 0.0 else -1.0)
    ty = (0.0, 1.0, 0.0)
    tz = cross(tx, ty)
    # R_level maps [ex_s, ey, ez_s] -> [tx, ty, tz]: R_level = T @ S^T
    r_level = tuple(
        tuple(tx[i] * ex_s[j] + ty[i] * ey[j] + tz[i] * ez_s[j] for j in range(3))
        for i in range(3)
    )
    return _mat3_to_quat(r_level)


def _chain_world_linear(chain):
    # Match glTF/UE node composition: chain[0] is root, chain[-1] is local.
    mat = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    rigid = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    acc_pos = (0.0, 0.0, 0.0)
    ue_pos = (0.0, 0.0, 0.0)
    acc_scale = (1.0, 1.0, 1.0)
    has_nonpositive = False
    for pos, rot, sc in chain:
        if any(s <= 0.0 for s in sc):
            has_nonpositive = True
        rmat = _quat_to_mat3(rot)
        lmat = tuple(tuple(rmat[i][j] * sc[j] for j in range(3)) for i in range(3))
        t_true = _mat3_vec(mat, pos)
        acc_pos = (acc_pos[0] + t_true[0], acc_pos[1] + t_true[1], acc_pos[2] + t_true[2])
        mat = _mat3_mul(mat, lmat)
        t_ue = _mat3_vec(rigid, (acc_scale[0] * pos[0], acc_scale[1] * pos[1], acc_scale[2] * pos[2]))
        ue_pos = (ue_pos[0] + t_ue[0], ue_pos[1] + t_ue[1], ue_pos[2] + t_ue[2])
        rigid = _mat3_mul(rigid, rmat)
        acc_scale = (acc_scale[0] * sc[0], acc_scale[1] * sc[1], acc_scale[2] * sc[2])
    runtime = tuple(tuple(rigid[i][j] * acc_scale[j] for j in range(3)) for i in range(3))
    mismatch = (
        any(abs(mat[i][j] - runtime[i][j]) > 1e-8 for i in range(3) for j in range(3))
        or any(abs(acc_pos[i] - ue_pos[i]) > 1e-5 for i in range(3))
    )
    return mat, has_nonpositive or mismatch


def _is_unity_builtin_resource_error(exc):
    # Unity's built-in primitives live in an external resource file that no bundle ships.
    text = str(exc).lower()
    return "unity default resources" in text or "unity_builtin_extra" in text


def pack_pitch_roles(renderers):
    entries = []
    for node, mesh, renderer, chain in renderers:
        try:
            name = mesh.deref().peek_name()
        except FileNotFoundError as exc:
            if not _is_unity_builtin_resource_error(exc):
                raise
            continue
        entries.append((name, node, renderer, mesh, chain))
    if all(sum(name == canonical for name, *_ in entries) >= 1 for canonical in PACK_PITCH):
        return {role: (next(entry for entry in entries if entry[0] == name), "canonical_mesh", [])
                for role, name in zip(("grass", "markings"), PACK_PITCH)}
    roles = {}
    textures_by_renderer = {}
    for role, canonical, texture in zip(("grass", "markings"), PACK_PITCH, PITCH_TEXTURES):
        matches = [entry for entry in entries if entry[0] == canonical or entry[1] == canonical]
        evidence = "canonical_node"
        if len(matches) > 1 and all(entry[0] == canonical for entry in matches):
            matches = [matches[0]]
        if not matches:
            matches = []
            for index, entry in enumerate(entries):
                if index not in textures_by_renderer:
                    try:
                        textures_by_renderer[index] = set(source_texture_names(entry[2]))
                    except (ValueError, FileNotFoundError, KeyError, AttributeError):
                        # An unresolved source reference cannot establish a pitch role.
                        textures_by_renderer[index] = set()
                if texture in textures_by_renderer[index]:
                    matches.append(entry)
            evidence = "material"
        if not matches:
            continue
        if len(matches) != 1:
            raise ValueError(f"Ambiguous source pitch {role}: {', '.join(entry[0] for entry in matches)}")
        entry = matches[0]
        if entry[1] != canonical and evidence == "canonical_node":
            evidence = "canonical_mesh"
        roles[role] = entry, evidence, [texture] if evidence == "material" else []
    return roles


def generated_vertex_normals(positions, triangles, mesh_name):
    totals = [[0.0, 0.0, 0.0] for _ in positions]
    first = [None] * len(positions)
    for triangle in triangles:
        if not all(0 <= index < len(positions) for index in triangle):
            raise ValueError(f"{mesh_name}: triangle index out of range: {triangle}")
        normal = cross(*triangle_edges([positions[index] for index in triangle]))
        if normal == ZERO:
            continue
        for index in triangle:
            if first[index] is None:
                first[index] = normal
            for axis in range(3):
                totals[index][axis] += normal[axis]
    reference = next((normal for normal in first if normal is not None), None)
    if reference is None:
        raise ValueError(f"{mesh_name}: cannot generate normals without a nondegenerate face")
    return [unit(total if any(total) else incident or reference) for total, incident in zip(totals, first)]


def centered_pitch_corners(renderers):
    flags = [entry for entry in renderers
             if entry["mesh"].lower().startswith(("mesh_va_flag", "mesh_flag"))]
    corners = set()
    for entry in flags:
        low, high = entry["source_world_bounds_ue_cm"]
        x, y = (5250 if low[0] > 0 else -5250), (3400 if low[1] > 0 else -3400)
        if (max(abs(low[0] - x), abs(high[0] - x), abs(low[1] - y), abs(high[1] - y)) > 125
                or max(high[0] - low[0], high[1] - low[1]) > 60
                or not (-5 <= low[2] <= 20 and 40 <= high[2] <= 200)):
            return False
        corners.add((x, y))
    return len(flags) == len(corners) == 4


def duplicate_turf_materials(renderer, points, world_bounds, triangles, offset, long_axis):
    def aligned(point):
        x, y, z = (value + delta for value, delta in zip(point, offset))
        return (-y, x, z) if long_axis else (x, y, z)

    low, high = bounds(list(map(aligned, world_bounds)))
    if not (-7750 <= low[0] <= -5250 <= 5250 <= high[0] <= 7750
            and -5700 <= low[1] <= -3400 <= 3400 <= high[1] <= 5700
            and -0.22 <= low[2] <= high[2] <= 0 and high[2] - low[2] <= 0.02):
        return []
    materials = [pointer.deref().peek_name() if pointer else "" for pointer in renderer.m_Materials]
    if not materials or not all(name and TURF_MATERIAL_NAME.fullmatch(name) for name in materials):
        return []
    ordered = list(map(aligned, points))
    # Full-pitch bounds alone can also describe an apron ring with no grass in the middle.
    samples = {(x, y) for x in (-5250, -2625, 0, 2625, 5250) for y in (-3400, -1700, 0, 1700, 3400)}
    for a, b, c in triangles:
        face = [ordered[index] for index in (a, b, c)]
        edges = [(start, stop[0] - start[0], stop[1] - start[1])
                 for start, stop in zip(face, (face[1], face[2], face[0]))]
        if abs(edges[0][1] * edges[1][2] - edges[0][2] * edges[1][1]) <= 0.01:
            continue
        for sample in tuple(samples):
            sides = [dx * (sample[1] - start[1]) - dy * (sample[0] - start[0])
                     for start, dx, dy in edges]
            if min(sides) >= -0.01 or max(sides) <= 0.01:
                samples.remove(sample)
        if not samples:
            return sorted(set(materials))
    return []


def parent_local_vertical_offset(offset_cm, parents):
    delta = (0.0, offset_cm / 100, 0.0)
    for _, (x, y, z, w), scale in parents:
        rotated = transform_point(delta, (ZERO, (-x, -y, -z, w), ONE))
        delta = tuple(value / axis_scale for value, axis_scale in zip(rotated, scale))
    return delta


def convert(raw, excluded, anchor):
    glb = StadiumGLB()
    mesh_report = []
    pitch_roles = {}
    requested_pack_pitch = anchor == PACK_PITCH[0] and set(PACK_PITCH) <= excluded
    reference = {}
    ground_offset = ZERO
    long_axis = False
    centered_candidate = False
    environment = UnityPy.load(raw)
    root_transforms = []
    for reader in environment.objects:
        if reader.type.name == "Transform":
            transform = reader.read()
            if not transform.m_Father:
                root_transforms.append(transform)
    level_quat = None
    level_parents = []
    if requested_pack_pitch:
        pitch_roles = pack_pitch_roles(entry for root in root_transforms for entry in static_renderers(root))
        if len(pitch_roles) == 2:
            grass, markings = (pitch_roles[role][0] for role in ("grass", "markings"))
            if grass[0] == markings[0]:
                raise ValueError("Source pitch grass and markings use the same mesh name")
            if (grass[0], markings[0]) != PACK_PITCH:
                reference = {"mode": "source_meshes", "anchor_mesh": grass[0], "markings_mesh": markings[0]}
                excluded = (excluded - set(PACK_PITCH)) | {grass[0], markings[0]}
                anchor = grass[0]
            grass_handler = MeshHandler(grass[3].read())
            grass_handler.process()
            if not grass_handler.m_Vertices:
                raise ValueError(f"{grass[0]}: missing positions")
            raw_low, raw_high = bounds(list(map(unity_to_ue, world_positions(grass_handler.m_Vertices, grass[4]))))
            if raw_high[2] - raw_low[2] > 10.0:
                level_quat = _level_pitch_quaternion(grass[4])
                if level_quat is not None:
                    level_parents = [(ZERO, level_quat, ONE)]
            low, high = (bounds(list(map(unity_to_ue, world_positions(grass_handler.m_Vertices, [*level_parents, *grass[4]]))))
                         if level_parents else (raw_low, raw_high))
            mark_handler = MeshHandler(markings[3].read())
            mark_handler.process()
            if mark_handler.m_Vertices:
                mlow, mhigh = bounds(list(map(unity_to_ue, world_positions(mark_handler.m_Vertices, [*level_parents, *markings[4]]))))
                gcx, gcy = 0.5 * (low[0] + high[0]), 0.5 * (low[1] + high[1])
                mcx, mcy = 0.5 * (mlow[0] + mhigh[0]), 0.5 * (mlow[1] + mhigh[1])
                if abs(mcx - gcx) > 50.0 or abs(mcy - gcy) > 50.0:
                    low, high = mlow, mhigh
                    anchor = markings[0]
            ground_offset = tuple(-(a + b) / 2 for a, b in zip(low, high))
            long_axis = high[1] - low[1] > high[0] - low[0]
        elif not pitch_roles:
            centered_candidate = True
            excluded = excluded - set(PACK_PITCH)
            anchor = None
        else:
            missing = "markings" if "grass" in pitch_roles else "grass"
            raise ValueError(f"No verified source pitch {missing} for native-pitch alignment")

    baked_roots = []

    def visit(transform, parents):
        game_object = transform.m_GameObject.read()
        if not game_object.m_IsActive:
            return None
        position, rotation, scale = local_transform(transform, game_object.m_Name)
        if any(abs(s) <= 1e-12 for s in scale):
            return None
        chain = parents + [(position, rotation, scale)]
        component = components(game_object)
        children = [index for child in transform.m_Children if (index := visit(child.read(), chain)) is not None]
        if not children and not {"MeshFilter", "MeshRenderer"} <= component.keys():
            return None
        node = {"name": game_object.m_Name}
        if position != ZERO:
            node["translation"] = unity_to_gltf(position)
        if rotation != IDENTITY_ROTATION:
            node["rotation"] = (-rotation[0], -rotation[1], rotation[2], rotation[3])
        if scale != ONE:
            node["scale"] = scale
        if children:
            node["children"] = children
        mesh_pointer, renderer = active_mesh(component)
        if mesh_pointer:
            try:
                mesh = mesh_pointer.read()
            except FileNotFoundError as exc:
                if not _is_unity_builtin_resource_error(exc):
                    raise
                mesh_pointer = None
            else:
                handler = MeshHandler(mesh)
                handler.process()
                if not handler.m_Vertices:
                    if getattr(getattr(mesh, "m_VertexData", None), "m_VertexCount", 0) or any(handler.get_triangles()):
                        raise ValueError(f"{mesh.m_Name}: missing positions")
                    # A mesh with no vertices and no triangles has nothing to export.
                    mesh_pointer = None
        emit_baked = False
        if mesh_pointer:
            if any(values and len(values) != len(handler.m_Vertices)
                   for values in (handler.m_Normals, handler.m_UV0)):
                raise ValueError(f"{mesh.m_Name}: normals or UV0 count differs from vertex count")
            raw_verts = list(handler.m_Vertices)
            bad_verts = {i for i, v in enumerate(raw_verts) if not all(map(math.isfinite, v))}
            if bad_verts:
                raw_verts = [(0.0, 0.0, 0.0) if i in bad_verts else v for i, v in enumerate(raw_verts)]
            raw_uv0 = ([(0.0, 0.0) if not all(map(math.isfinite, uv)) else uv for uv in handler.m_UV0]
                       if handler.m_UV0 else None)
            raw_tangents = ([(0.0, 0.0, 0.0, 1.0) if not all(map(math.isfinite, t)) else t for t in handler.m_Tangents]
                            if handler.m_Tangents else None)
            world_mat, needs_bake = _chain_world_linear(chain)
            det = _mat3_det(world_mat)
            if needs_bake:
                unity_verts = world_positions(raw_verts, chain)
                positions = [unity_to_gltf(p) for p in unity_verts]
            else:
                unity_verts = raw_verts
                positions = [unity_to_gltf(p) for p in raw_verts]
            triangles = []
            materials = list(renderer.m_Materials)
            kept_mats = []
            for group, mat in zip(handler.get_triangles(), materials):
                base = mesh.m_SubMeshes[len(kept_mats)].baseVertex or 0
                sub_tris = []
                for a, b, c in group:
                    ia, ib, ic = a + base, c + base, b + base
                    if bad_verts and (ia in bad_verts or ib in bad_verts or ic in bad_verts):
                        continue
                    sub_tris.append((ia, ic, ib) if (needs_bake and det < 0.0) else (ia, ib, ic))
                if sub_tris:
                    triangles.append(sub_tris)
                    kept_mats.append(mat)
            materials = kept_mats
            if not triangles:
                return glb.append("nodes", node) if (children and all(s > 0.0 for s in scale)) else None
            faces = [tri for group in triangles for tri in group]
            generated = None
            if not handler.m_Normals:
                generated = generated_vertex_normals(positions, faces, mesh.m_Name)
                normals = generated
            else:
                has_bad_normals = any(not all(map(math.isfinite, n[:3])) for n in handler.m_Normals)
                raw_normals = [(0.0, 1.0, 0.0) if not all(map(math.isfinite, n[:3])) else n[:3]
                               for n in handler.m_Normals]
                if needs_bake:
                    inv_t = _mat3_inv_transpose(world_mat)
                    normals = []
                    for n in raw_normals:
                        tn = _mat3_vec(inv_t, n) if inv_t else n
                        ln = math.hypot(*tn)
                        normals.append(unity_to_gltf((tn[0] / ln, tn[1] / ln, tn[2] / ln) if ln > 1e-12 else (0.0, 1.0, 0.0)))
                    generated = normals
                elif has_bad_normals:
                    normals = [unit(unity_to_gltf(n)) for n in raw_normals]
                    generated = normals
                else:
                    normals = [unity_to_gltf(n) for n in raw_normals]
            if needs_bake and raw_tangents:
                baked_t = []
                wsign = -1.0 if det < 0.0 else 1.0
                for t in raw_tangents:
                    tv = _mat3_vec(world_mat, t[:3])
                    lt = math.hypot(*tv)
                    if lt > 1e-12:
                        gx, gy, gz = unity_to_gltf((tv[0] / lt, tv[1] / lt, tv[2] / lt))
                        baked_t.append((gx, gy, gz, t[3] * wsign))
                    else:
                        baked_t.append((0.0, 0.0, 0.0, t[3] * wsign))
                raw_tangents = baked_t
            signs = inspect_geometry(positions, normals, faces)
            warnings = []
            if not signs.get("outward") and not signs.get("inward"):
                if all(math.hypot(*cross(*triangle_edges([positions[i] for i in tri]))) <= 1e-12 for tri in faces):
                    return glb.append("nodes", node) if (children and all(s > 0.0 for s in scale)) else None
                generated = generated_vertex_normals(positions, faces, mesh.m_Name)
                normals = generated
                signs = inspect_geometry(positions, normals, faces)
                warnings.append({"kind": "regenerated_inconsistent_normals", "original_winding": signs})
            elif signs.get("inward", 0) > signs.get("outward", 0):
                orig_signs = dict(signs)
                generated = generated_vertex_normals(positions, faces, mesh.m_Name)
                normals = generated
                signs = inspect_geometry(positions, normals, faces)
                warnings.append({"kind": "regenerated_inconsistent_normals", "original_winding": orig_signs})
            if not signs.get("outward") or signs.get("outward", 0) < signs.get("inward", 0):
                raise ValueError(f"{mesh.m_Name}: reflected winding fails the normal check ({signs})")
            omit = mesh.m_Name in excluded
            world = list(map(unity_to_ue, unity_verts if needs_bake else world_positions(raw_verts, chain)))
            entry = {
                "node": node["name"], "mesh": mesh.m_Name, "excluded": omit,
                "vertices": len(positions), "triangles": sum(map(len, triangles)), "winding": signs,
                "source_local_bounds_m": bounds(raw_verts),
                "source_world_bounds_ue_cm": bounds(world),
            }
            if generated is not None:
                warnings.append({"kind": "generated_vertex_normals", "vertices": len(generated)})
            if not handler.m_UV0:
                warnings.append({"kind": "missing_uv0", "submeshes": len(triangles)})
            if warnings:
                entry["warnings"] = warnings
            if reference:
                for role, (source, evidence, textures) in pitch_roles.items():
                    if mesh.m_Name == source[0]:
                        entry.update(pitch_role=role, pitch_role_evidence=evidence)
                        if textures:
                            entry["source_pitch_textures"] = textures
            if (requested_pack_pitch and not omit and not children and not needs_bake and len(materials) == len(triangles)
                    and all(axis != 0 for _, _, sc in parents for axis in sc)):
                turf = duplicate_turf_materials(
                    renderer, world, entry["source_world_bounds_ue_cm"], faces, ground_offset, long_axis)
                if turf:
                    # Retain visible apron outside the native plane while putting this sheet below its turf.
                    lowering = -0.5 - (entry["source_world_bounds_ue_cm"][1][2] + ground_offset[2])
                    delta = parent_local_vertical_offset(lowering, parents)
                    node["translation"] = unity_to_gltf(tuple(value + shift for value, shift in zip(position, delta)))
                    entry.update(pitch_role="duplicate_turf", pitch_role_evidence="turf_material",
                                 source_turf_materials=turf, covers_playable_pitch=True, turf_lowering_cm=lowering)
            if requested_pack_pitch and not omit and not centered_candidate:
                aligned = [_align_ue_point(pt, ground_offset, long_axis) for pt in world]
                alow, ahigh = bounds(aligned)
                if ("turf_lowering_cm" not in entry and not children
                        and (needs_bake or all(axis != 0 for _, _, sc in parents for axis in sc))
                        and -0.25 <= alow[2] <= ahigh[2] <= 0.05
                        and ahigh[0] >= -5240.0 and alow[0] <= 5240.0
                        and ahigh[1] >= -3390.0 and alow[1] <= 3390.0):
                    lowering = -0.5 - ahigh[2]
                    if needs_bake:
                        shift_m = lowering / 100.0
                        positions = [(px, py + shift_m, pz) for px, py, pz in positions]
                    else:
                        delta = parent_local_vertical_offset(lowering, parents)
                        node["translation"] = unity_to_gltf(tuple(value + shift for value, shift in zip(position, delta)))
                    world = [(wx, wy, wz + lowering) for wx, wy, wz in world]
                    entry["source_world_bounds_ue_cm"] = bounds(world)
                elif (ahigh[0] >= -5250.0 and alow[0] <= 5250.0
                        and ahigh[1] >= -3400.0 and alow[1] <= 3400.0
                        and ahigh[2] >= -0.25 and alow[2] <= 250.0):
                    kept_groups, kept_mats, dropped = [], [], 0
                    for group, mat in zip(triangles, materials):
                        kept = [tri for tri in group
                                if not _should_drop_playable_field_triangle(aligned[tri[0]], aligned[tri[1]], aligned[tri[2]])]
                        dropped += len(group) - len(kept)
                        if kept:
                            kept_groups.append(kept)
                            kept_mats.append(mat)
                    if dropped:
                        if not kept_groups:
                            return glb.append("nodes", node) if (children and all(s > 0.0 for s in scale)) else None
                        triangles = kept_groups
                        materials = kept_mats
                        entry["triangles"] = sum(map(len, triangles))
            mesh_report.append(entry)
            if not omit:
                mesh_idx, split_vertices, fallback_vertices = glb.mesh(
                    mesh, materials, positions, handler, triangles,
                    generated_normals=generated, uv0_override=raw_uv0, tangents_override=raw_tangents)
                entry["gltf_mesh_index"] = mesh_idx
                if not handler.m_UV0:
                    primitives = glb.gltf["meshes"][mesh_idx]["primitives"]
                    for index, primitive in enumerate(primitives):
                        material_warnings = glb.material_report[primitive["material"]]["warnings"]
                        warnings.extend({**warning, "submesh": index} for warning in material_warnings
                                        if warning["kind"] == "missing_uv0_texture_fallback")
                if fallback_vertices:
                    entry["tangent_fallback_vertices"] = fallback_vertices
                if split_vertices:
                    entry["gltf_vertices"] = len(positions) + split_vertices
                    entry["tangent_split_vertices"] = split_vertices
                if needs_bake:
                    baked_roots.append(glb.append("nodes", {"name": game_object.m_Name, "mesh": mesh_idx}))
                    emit_baked = True
                else:
                    node["mesh"] = mesh_idx
        return glb.append("nodes", node) if ((children or "mesh" in node) and all(s > 0.0 for s in scale)) else None

    roots = [index for transform in root_transforms if (index := visit(transform, level_parents)) is not None]
    if level_quat is not None and roots:
        roots = [glb.append("nodes", {
            "name": "LevelRoot",
            "rotation": (-level_quat[0], -level_quat[1], level_quat[2], level_quat[3]),
            "children": roots,
        })]
    roots.extend(baked_roots)
    if not roots:
        raise ValueError("The bundle has no active static meshes to export")
    mesh_names = {item["mesh"] for item in mesh_report}
    if missing := excluded - mesh_names:
        raise ValueError(f"Excluded mesh not found: {', '.join(sorted(missing))}")
    if centered_candidate:
        if not centered_pitch_corners(mesh_report):
            raise ValueError("No verified source pitch meshes or four centered corner flags")
        reference = {"mode": "centered_corner_flags"}
    glb.pitch_reference = reference
    offset = ZERO
    if anchor:
        matches = [item for item in mesh_report if item["mesh"] == anchor]
        if len(matches) > 1 and requested_pack_pitch:
            matches = [max(matches, key=lambda m: (
                (m["source_world_bounds_ue_cm"][1][0] - m["source_world_bounds_ue_cm"][0][0])
                * (m["source_world_bounds_ue_cm"][1][1] - m["source_world_bounds_ue_cm"][0][1])
            ))]
        if len(matches) != 1:
            raise ValueError(f"Expected one centering mesh named {anchor!r}, found {len(matches)}")
        offset = tuple(-(low + high) / 2 for low, high in zip(*matches[0]["source_world_bounds_ue_cm"]))
    return glb, roots, mesh_report, offset


def reverse_runtime_tangents(gltf):
    # The UE loader reflects glTF's authored tangent basis without changing W.
    # Its global reversal also affects generated tangents, so normal-mapped
    # primitives must all use the same tangent source.
    authored = {
        "TANGENT" in primitive["attributes"]
        for mesh in gltf["meshes"]
        for primitive in mesh["primitives"]
        if "normalTexture" in gltf["materials"][primitive["material"]]
    }
    if authored == {True, False}:
        raise ValueError("Normal-mapped submeshes mix authored and generated tangents")
    return authored == {True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="A standalone .bundle or a ZIP containing it")
    parser.add_argument("--member", help="Exact .bundle member path when using a ZIP")
    parser.add_argument("--output-dir", required=True, type=Path, help="Directory for stadium.glb and stadium.json")
    parser.add_argument("--exclude-mesh", action="append", default=[], help="Exact mesh name to omit. Repeat for each mesh.")
    parser.add_argument("--center-on", help="Exact name of the mesh whose world bounds center is moved to UE's origin")
    parser.add_argument("--hide-default-pitch", action="store_true", help="Hide the native UE pitch when the imported pitch is retained")
    parser.add_argument("--broadcast-distance-offset-cm", type=float, default=0.0, help="Broadcast TV distance adjustment. Negative moves toward the pitch.")
    parser.add_argument("--broadcast-height-offset-cm", type=float, default=0.0, help="Broadcast TV camera height adjustment")
    parser.add_argument("--no-phase3-hints", action="store_true", help="Skip deterministic offline Phase 3 roof-cutaway and crowd-coverage analysis")
    parser.add_argument("--report", type=Path, help="Optional machine-readable conversion report")
    args = parser.parse_args()
    if not -2200.0 <= args.broadcast_distance_offset_cm <= 3500.0:
        parser.error("Broadcast distance offset must be between -2200 and 3500 cm")
    if not -1850.0 <= args.broadcast_height_offset_cm <= 2750.0:
        parser.error("Broadcast height offset must be between -1850 and 2750 cm")
    if args.member:
        with ZipFile(args.source) as archive:
            raw = archive.read(args.member)
    else:
        if args.source.suffix.lower() != ".bundle":
            parser.error("Supply a .bundle path or select a ZIP member using --member")
        raw = args.source.read_bytes()

    glb, roots, meshes, offset = convert(raw, set(args.exclude_mesh), args.center_on)
    spec = {
        "file": "stadium.glb", "offset_cm": offset, "rotation_deg": ZERO, "scale": 1.0,
        "hide_default_stadium": True, "hide_default_pitch": args.hide_default_pitch, "hide_default_goals": False,
        "reverse_tangents": reverse_runtime_tangents(glb.gltf),
    }
    if args.broadcast_distance_offset_cm:
        spec["broadcast_distance_offset_cm"] = args.broadcast_distance_offset_cm
    if args.broadcast_height_offset_cm:
        spec["broadcast_height_offset_cm"] = args.broadcast_height_offset_cm
    output = glb.to_bytes(roots)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    # The renderer loads any stadium.glb, even without stadium.json, so the name is only given once the analysis passed.
    glb_path = args.output_dir / "stadium.glb"
    unchecked_path = args.output_dir / "stadium.glb.unchecked"
    unchecked_path.write_bytes(output)
    phase3_report = None
    if not args.no_phase3_hints:
        try:
            try:
                from .stadium_pack_checks import analyze_stadium_phase3
            except ImportError:
                from stadium_pack_checks import analyze_stadium_phase3
            phase3_hints, phase3_report = analyze_stadium_phase3(unchecked_path, spec)
            spec.update(phase3_hints)
        except Exception as exc:
            unchecked_path.unlink()
            raise SystemExit(f"Geometry analysis failed, nothing written: {exc} (to run it separately: --no-phase3-hints, then refresh_stadiums_phase3.py --write-hints)") from exc
    (args.output_dir / "stadium.json").write_text(json.dumps(spec, indent=2) + "\n", encoding="utf-8")
    unchecked_path.replace(glb_path)
    stats = {
        "source": args.source.name, "member": args.member, "center_on": args.center_on, "spec": spec,
        "renderers": meshes, "materials": glb.material_report, "embedded_textures": len(glb.gltf.get("images", ())),
        "glb_bytes": len(output),
        "tangent_fallback_vertices": sum(mesh.get("tangent_fallback_vertices", 0) for mesh in meshes),
        "material_warning_count": sum(len(material["warnings"]) for material in glb.material_report),
    }
    if phase3_report is not None:
        stats["phase3"] = phase3_report
    if glb.pitch_reference:
        stats["pitch_reference"] = glb.pitch_reference
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(stats, indent=2) + "\n", encoding="utf-8")
    print(f"Exported {len(glb.gltf['meshes'])} meshes, {len(glb.materials)} materials and {stats['embedded_textures']} images ({len(output):,} bytes)")


if __name__ == "__main__":
    main()
