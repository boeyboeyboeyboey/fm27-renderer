"""Convert the static stadium prefab in one Unity AssetBundle to a UE drop-in GLB."""

from __future__ import annotations

import argparse
from collections import Counter
from fractions import Fraction
from io import BytesIO
import json
import math
from pathlib import Path
import struct
from typing import NamedTuple
from zipfile import ZipFile

import UnityPy
from PIL import Image, ImageOps
from UnityPy.helpers.MeshHelper import MeshHandler


IDENTITY_ROTATION = (0.0, 0.0, 0.0, 1.0)
ZERO = (0.0, 0.0, 0.0)
ONE = (1.0, 1.0, 1.0)
TANGENT_EPSILON = 1e-12
FLOAT_POSITION = struct.Struct("<3f")
FLOAT_UV = struct.Struct("<2f")
KNOWN_TEXTURES = {
    "baseColorTexture", "metallicRoughnessTexture", "normalTexture",
    "occlusionTexture", "emissiveTexture", "specularTexture", "_Base_Texture",
}


def components(game_object):
    return {entry.component.type.name: entry.component for entry in game_object.m_Component if entry.component}


def xyz(value):
    return value.x, value.y, value.z


def unity_to_gltf(vector):
    # glTFRuntime's Default maps glTF (x, y, z) to UE (-z, x, y).
    # The combined conversion matches the live Unity (x, y, z) to UE (z, x, y).
    x, y, z = vector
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
        raise ValueError("degenerate UV0 gradient")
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


def recover_zero_tangents(positions, normals, uvs, authored, tangents, triangles, normal_mapped, missing):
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
                    continue
                if has_normal_map:
                    raise ValueError("incident triangle has near-zero but positive spatial area")
            vertex_references_with_area.update(affected)
            if not has_normal_map:
                continue
            location = (group_index, triangle_index)
            repaired_faces.add(location)
            face_uvs = [uvs[index] for index in triangle]
            _, _, source_sign = uv_directions(face_uvs, ab, ac)
            packed_corners = [FLOAT_POSITION.unpack(FLOAT_POSITION.pack(*point)) for point in corners]
            packed_ab, packed_ac = triangle_edges(packed_corners)
            packed_area = cross(packed_ab, packed_ac)
            if (math.hypot(*packed_area) <= TANGENT_EPSILON * math.hypot(*packed_ab) * math.hypot(*packed_ac)
                    or dot(source_area, packed_area) <= 0):
                raise ValueError("incident triangle loses spatial area or winding after FLOAT serialization")
            packed_uvs = [FLOAT_UV.unpack(FLOAT_UV.pack(*uv)) for uv in face_uvs]
            try:
                u_direction, v_direction, uv_sign = uv_directions(packed_uvs, packed_ab, packed_ac)
            except ValueError as exc:
                raise ValueError(f"FLOAT serialization: {exc}") from exc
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
                raise ValueError(f"authored neighbor {conflicting_neighbor} disagrees with UV0 handedness")
            for index in affected:
                normal = normals[index]
                tangent = tangent_projection(u_direction, normal)
                if tangent is None:
                    raise ValueError(f"vertex {index} has no projected UV0 tangent")
                sign = tangent_sign(dot(cross(normal, tangent), v_direction))
                rank_one = sign == 0.0
                if rank_one:
                    if conflicting_neighbor is not None:
                        raise ValueError(f"authored neighbor {conflicting_neighbor} disagrees with UV0 handedness")
                    # Normal interpolation toward a compatible corner gives the
                    # chart's sign where projected derivatives are collinear.
                    adjacent_signs = {corner_signs[i] for i in triangle if i != index and corner_signs[i]}
                    if math.hypot(*cross(normal, v_direction)) <= TANGENT_EPSILON:
                        raise ValueError(f"vertex {index} has ambiguous UV0 handedness")
                    if len(adjacent_signs) == 1 and supporting_signs == adjacent_signs:
                        sign = next(iter(adjacent_signs))
                    elif not adjacent_signs and chart and has_rank_one_chart_witness(
                        normals, tangents, triangle, affected, normal, tangent
                    ):
                        # A same-normal authored corner fixes the chart's orientation
                        # even when every projected +V direction is collinear.
                        sign = uv_sign
                    else:
                        raise ValueError(f"vertex {index} has ambiguous UV0 handedness")
                chart_frame = (tangent, v_direction, uv_sign) if chart and not rank_one else None
                faces_by_vertex[index].append(CornerFrame(
                    location, tangent, v_direction, sign, rank_one, chart_frame
                ))

    unused = 0
    copies = []
    for index, faces in sorted(faces_by_vertex.items()):
        if not faces:
            if index in vertex_references_with_area:
                raise ValueError(f"vertex {index} has no referenced normal-mapped UV0 gradient")
            # No positive-area triangle can use this orientation. Still encode
            # a unit tangent perpendicular to the original vertex normal.
            normal = normals[index]
            least_aligned_axis = min(range(3), key=lambda axis: abs(normal[axis]))
            basis = tuple(float(axis == least_aligned_axis) for axis in range(3))
            tangents[index] = (*unit(cross(normal, basis)), 1.0)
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
    for group_index, triangle_index in repaired_faces:
        triangle = triangles[group_index][triangle_index]
        if len({tangents[i][3] for i in triangle}) != 1:
            raise ValueError(f"triangle {triangle} has conflicting tangent handedness")
    return unused, copies


def exported_tangents(positions, normals, uvs, authored, triangles, materials, mesh_name):
    # The position reflection and the V flip cancel each other in authored W.
    tangents = [
        None if tuple(t[:3]) == ZERO else (*unit(unity_to_gltf(t[:3])), -1.0 if t[3] < 0 else 1.0)
        for t in authored
    ]
    missing = {index for index, tangent in enumerate(tangents) if tangent is None}
    copies = []
    if missing:
        normal_mapped = [
            bool(pointer) and any(name == "normalTexture" and binding.m_Texture
                                  for name, binding in pointer.read().m_SavedProperties.m_TexEnvs)
            for pointer in materials
        ]
        try:
            unused, copies = recover_zero_tangents(positions, normals, uvs, authored, tangents, triangles, normal_mapped, missing)
        except ValueError as exc:
            raise ValueError(f"{mesh_name}: zero-tangent recovery failed: {exc}") from exc
        if len(missing) > unused:
            print(f"{mesh_name}: recovered {len(missing) - unused} zero authored tangent directions from UV0", flush=True)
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


def texture_binding_key(binding):
    reader = binding.m_Texture.deref()
    return (
        id(reader.assets_file), reader.path_id,
        binding.m_Scale.x, binding.m_Scale.y, binding.m_Offset.x, binding.m_Offset.y,
    )


class StadiumGLB:
    def __init__(self):
        self.data = bytearray()
        self.gltf = {"asset": {"version": "2.0", "generator": "fm27_stadium_to_glb"}, "scene": 0}
        self.extensions = set()
        self.images = {}
        self.materials = {}
        self.sampler_indices = {}
        self.material_report = []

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

    def texture(self, binding, role):
        reader = binding.m_Texture.deref()
        cache_key = (id(reader.assets_file), reader.path_id, role == "normalTexture")
        if cache_key not in self.images:
            texture = reader.read()
            image = texture.image.convert("RGBA")
            alpha = image.getchannel("A").getextrema()
            if role == "normalTexture":
                image = normal_image(image)
            elif alpha == (255, 255):
                image = image.convert("RGB")
            png = BytesIO()
            image.save(png, format="PNG")
            source = self.append("images", {
                "name": f"{texture.m_Name}_{reader.path_id}",
                "bufferView": self.buffer_view(png.getvalue()),
                "mimeType": "image/png",
            })
            index = self.append("textures", {"sampler": self.sampler(texture.m_TextureSettings), "source": source})
            self.images[cache_key] = index, alpha
        index, alpha = self.images[cache_key]
        info = {"index": index}
        scale = (binding.m_Scale.x, binding.m_Scale.y)
        offset = (binding.m_Offset.x, binding.m_Offset.y)
        if scale != (1.0, 1.0) or offset != (0.0, 0.0):
            self.extensions.add("KHR_texture_transform")
            info["extensions"] = {"KHR_texture_transform": {"scale": scale, "offset": (offset[0], 1 - scale[1] - offset[1])}}
        return info, alpha

    def material(self, pointer):
        reader = pointer.deref()
        key = (id(reader.assets_file), reader.path_id)
        if key in self.materials:
            return self.materials[key]
        material = reader.read()
        shader = material.m_Shader.read().m_ParsedForm.m_Name
        saved = material.m_SavedProperties
        floats = dict(saved.m_Floats)
        colors = dict(saved.m_Colors)
        textures = {name: binding for name, binding in saved.m_TexEnvs if binding.m_Texture}
        urp_lit_albedo = (
            shader == "Universal Render Pipeline/Lit" and "_BaseMap" in textures
            and textures.keys() <= {"_BaseMap", "_MainTex"}
        )
        base = colors.get("baseColorFactor")
        if urp_lit_albedo:
            # URP Lit samples _BaseMap. A legacy alias must match that binding.
            if "_MainTex" in textures and texture_binding_key(textures["_MainTex"]) != texture_binding_key(textures["_BaseMap"]):
                raise ValueError(f"{material.m_Name}: _BaseMap and _MainTex bindings differ")
            opaque_render_state = {
                "_SrcBlend": 1.0, "_DstBlend": 0.0, "_SrcBlendAlpha": 1.0, "_DstBlendAlpha": 0.0,
                "_ZWrite": 1.0,
            }
            clip = floats.get("_AlphaClip", 0.0)
            cutout = clip == 1.0
            keywords = material.m_ValidKeywords or material.m_ShaderKeywords or ()
            if isinstance(keywords, str):
                keywords = keywords.split()
            expected_keywords = {"_ALPHATEST_ON"} if cutout else set()
            if (set(keywords) != expected_keywords or clip not in (0.0, 1.0)
                    or floats.get("_WorkflowMode", 1.0) != 1.0
                    or floats.get("_SmoothnessTextureChannel", 0.0) != 0.0
                    or floats.get("_Surface", 0.0) != 0.0
                    or floats.get("_AlphaToMask", 0.0) != float(cutout)
                    or floats.get("_Cull", 2.0) not in (0.0, 2.0)
                    or floats.get("_SpecularHighlights", 1.0) != 1.0
                    or floats.get("_EnvironmentReflections", 1.0) != 1.0
                    or floats.get("_ClearCoatMask", 0.0) != 0.0
                    or (cutout and (not 0.0 <= floats.get("_Cutoff", 0.5) <= 1.0
                                    or floats.get("_QueueOffset", 0.0) != 0.0
                                    or getattr(material, "m_CustomRenderQueue", None) not in (None, -1, 2450)))
                    or any(floats.get(name, value) != value for name, value in opaque_render_state.items())):
                raise ValueError(f"{material.m_Name}: unsupported URP Lit surface settings")
            base = colors.get("_BaseColor")
        factor = (base.r, base.g, base.b, base.a) if base is not None else (1.0, 1.0, 1.0, 1.0)
        pbr = {
            "baseColorFactor": factor,
            "metallicFactor": floats.get("metallicFactor", 1.0) if "metallicRoughnessTexture" in textures else floats.get("metallicFactor", 0.0),
            "roughnessFactor": floats.get("roughnessFactor", 1.0),
        }
        result = {"name": material.m_Name, "pbrMetallicRoughness": pbr}
        base_name = "baseColorTexture" if "baseColorTexture" in textures else "_Base_Texture"
        if urp_lit_albedo:
            base_name = "_BaseMap"
            pbr["metallicFactor"] = floats.get("_Metallic", 0.0)
            pbr["roughnessFactor"] = 1.0 - floats.get("_Smoothness", 0.5)
            if not all(0.0 <= value <= 1.0 for value in (*factor, pbr["metallicFactor"], pbr["roughnessFactor"])):
                raise ValueError(f"{material.m_Name}: invalid URP Lit material factors")
        alpha = (255, 255)
        if base_name in textures:
            pbr["baseColorTexture"], alpha = self.texture(textures[base_name], base_name)
        if "metallicRoughnessTexture" in textures:
            pbr["metallicRoughnessTexture"], _ = self.texture(textures["metallicRoughnessTexture"], "metallicRoughnessTexture")
        for slot, parameter, default in (("normalTexture", "scale", 1.0), ("occlusionTexture", "strength", 1.0), ("emissiveTexture", None, None)):
            if slot in textures:
                result[slot], _ = self.texture(textures[slot], slot)
                if parameter is not None:
                    factor_name = {"scale": "normalScale", "strength": "occlusionStrength"}[parameter]
                    result[slot][parameter] = floats.get(factor_name, default)
        emissive = colors.get("emissiveFactor")
        if emissive is not None and any((emissive.r, emissive.g, emissive.b)):
            result["emissiveFactor"] = emissive.r, emissive.g, emissive.b
        if "specularTexture" in textures:
            specular, _ = self.texture(textures["specularTexture"], "specularTexture")
            self.extensions.add("KHR_materials_specular")
            result["extensions"] = {"KHR_materials_specular": {
                "specularTexture": specular, "specularFactor": floats.get("specularFactor", 1.0),
            }}
        if not urp_lit_albedo and not textures.keys() <= KNOWN_TEXTURES:
            raise ValueError(f"Unsupported textures in {material.m_Name}: {sorted(textures.keys() - KNOWN_TEXTURES)}")

        if urp_lit_albedo:
            surface = 0.0
            alpha_clip = cutout
            cull = floats.get("_Cull", 2.0)
        else:
            surface = floats.get("_Surface", floats.get("_BUILTIN_Surface", 0.0))
            alpha_clip = bool(floats.get("_AlphaClip", floats.get("_BUILTIN_AlphaClip", 0.0)))
            cull = floats.get("_Cull", floats.get("_BUILTIN_CullMode"))
        alpha_mode = "OPAQUE"
        if alpha_clip:
            alpha_mode = "MASK"
            cutoff = floats.get("_Cutoff", 0.5)
            result["alphaCutoff"] = cutoff if urp_lit_albedo else floats.get("alphaCutoff", cutoff)
        elif surface and (alpha[0] < 255 or factor[3] < 1):
            alpha_mode = "BLEND"
        result["alphaMode"] = alpha_mode
        result["doubleSided"] = cull == 0.0
        self.material_report.append({
            "name": material.m_Name, "path_id": reader.path_id, "shader": shader,
            "surface": surface, "alpha_clip": alpha_clip, "cull": cull,
            "base_color_alpha_range": alpha, "base_color_alpha_factor": factor[3], "gltf_alpha_mode": alpha_mode,
        })
        self.materials[key] = self.append("materials", result)
        return self.materials[key]

    def mesh(self, mesh, materials, positions, handler, triangles):
        if len(materials) != len(triangles) or any(not pointer for pointer in materials):
            raise ValueError(f"{mesh.m_Name}: expected one valid material per submesh")
        normals = [unit(unity_to_gltf(normal)) for normal in handler.m_Normals]
        uvs = [(u, 1 - v) for u, v in handler.m_UV0]
        uvs1 = [(u, 1 - v) for u, v in handler.m_UV1] if handler.m_UV1 else []
        colors = handler.m_Colors
        tangents, copies = [], []
        if handler.m_Tangents:
            tangents, copies = exported_tangents(positions, normals, uvs, handler.m_Tangents, triangles, materials, mesh.m_Name)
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
            "TEXCOORD_0": self.accessor(uvs, 2),
        }
        if uvs1:
            attributes["TEXCOORD_1"] = self.accessor(uvs1, 2)
        if tangents:
            attributes["TANGENT"] = self.accessor(tangents, 4)
        if colors:
            attributes["COLOR_0"] = self.accessor(colors, 4)

        primitives = [{
            "attributes": attributes,
            "indices": self.accessor([(index,) for tri in group for index in tri], 1, indices=True),
            "material": self.material(material),
        } for group, material in zip(triangles, materials)]
        return self.append("meshes", {"name": mesh.m_Name, "primitives": primitives}), len(copies)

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


def convert(raw, excluded, anchor):
    glb = StadiumGLB()
    mesh_report = []

    def visit(transform, parents):
        game_object = transform.m_GameObject.read()
        if not game_object.m_IsActive:
            return None
        position = xyz(transform.m_LocalPosition)
        q = transform.m_LocalRotation
        rotation = unit((q.x, q.y, q.z, q.w))
        scale = xyz(transform.m_LocalScale)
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
        if {"MeshFilter", "MeshRenderer"} <= component.keys():
            renderer = component["MeshRenderer"].read()
            mesh_pointer = component["MeshFilter"].read().m_Mesh if renderer.m_Enabled else None
            if mesh_pointer:
                mesh = mesh_pointer.read()
                handler = MeshHandler(mesh)
                handler.process()
                if not handler.m_Vertices or not handler.m_Normals or not handler.m_UV0:
                    raise ValueError(f"{mesh.m_Name}: missing positions, normals or UV0")
                positions = [unity_to_gltf(p) for p in handler.m_Vertices]
                triangles = []
                for group, submesh in zip(handler.get_triangles(), mesh.m_SubMeshes):
                    base = submesh.baseVertex or 0
                    triangles.append([(a + base, c + base, b + base) for a, b, c in group])
                signs = inspect_geometry(positions, [unity_to_gltf(n) for n in handler.m_Normals], [tri for group in triangles for tri in group])
                if not signs.get("outward") or signs.get("outward", 0) < signs.get("inward", 0):
                    raise ValueError(f"{mesh.m_Name}: reflected winding fails the normal check ({signs})")
                omit = mesh.m_Name in excluded
                entry = {
                    "node": node["name"], "mesh": mesh.m_Name, "excluded": omit,
                    "vertices": len(positions), "triangles": sum(map(len, triangles)), "winding": signs,
                    "source_local_bounds_m": bounds(handler.m_Vertices),
                    "source_world_bounds_ue_cm": bounds(list(map(unity_to_ue, world_positions(handler.m_Vertices, chain)))),
                }
                mesh_report.append(entry)
                if not omit:
                    node["mesh"], split_vertices = glb.mesh(mesh, renderer.m_Materials, positions, handler, triangles)
                    entry["gltf_mesh_index"] = node["mesh"]
                    if split_vertices:
                        entry["gltf_vertices"] = len(positions) + split_vertices
                        entry["tangent_split_vertices"] = split_vertices
        return glb.append("nodes", node) if children or "mesh" in node else None

    environment = UnityPy.load(raw)
    roots = []
    for reader in environment.objects:
        if reader.type.name == "Transform":
            transform = reader.read()
            if not transform.m_Father and (index := visit(transform, [])) is not None:
                roots.append(index)
    if not roots:
        raise ValueError("The bundle has no active static meshes to export")
    mesh_names = {item["mesh"] for item in mesh_report}
    if missing := excluded - mesh_names:
        raise ValueError(f"Excluded mesh not found: {', '.join(sorted(missing))}")
    offset = ZERO
    if anchor:
        matches = [item for item in mesh_report if item["mesh"] == anchor]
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
    (args.output_dir / "stadium.glb").write_bytes(output)
    (args.output_dir / "stadium.json").write_text(json.dumps(spec, indent=2) + "\n", encoding="utf-8")
    stats = {
        "source": args.source.name, "member": args.member, "center_on": args.center_on, "spec": spec,
        "renderers": meshes, "materials": glb.material_report, "embedded_textures": len(glb.gltf.get("images", ())),
        "glb_bytes": len(output),
    }
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(stats, indent=2) + "\n", encoding="utf-8")
    print(f"Exported {len(glb.gltf['meshes'])} meshes, {len(glb.materials)} materials and {stats['embedded_textures']} images ({len(output):,} bytes)")


if __name__ == "__main__":
    main()
