"""Tests for stadium tangent reconstruction and verified URP Lit albedo bindings."""

import math
from hashlib import sha1, sha256
from io import BytesIO
from pathlib import Path
import struct
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from PIL import Image

from stadium_to_glb import (
    CHANNEL_SPLIT, SHARED_TEMPLATE_TEXTURES, StadiumGLB, _level_pitch_quaternion,
    _should_drop_playable_field_triangle, bounds, centered_pitch_corners, most_common_colour,
    convert, duplicate_turf_materials, exported_tangents, pack_pitch_roles,
    parent_local_vertical_offset, world_positions,
)


class Pointer:
    def __init__(self, target, path_id):
        self.reader = SimpleNamespace(assets_file=object(), path_id=path_id, read=lambda: target,
                                      peek_name=lambda: getattr(target, "m_Name", None))

    def deref(self):
        return self.reader

    def read(self):
        return self.reader.read()


def binding(pointer, scale=(1.0, 1.0), offset=(0.0, 0.0)):
    return SimpleNamespace(
        m_Texture=pointer,
        m_Scale=SimpleNamespace(x=scale[0], y=scale[1]),
        m_Offset=SimpleNamespace(x=offset[0], y=offset[1]),
    )


def material_pointer(textures, shader="Universal Render Pipeline/Lit", floats=(), colors=(), keywords=(), queue=None):
    return Pointer(SimpleNamespace(
        m_Name="fixture",
        m_Shader=Pointer(SimpleNamespace(m_ParsedForm=SimpleNamespace(m_Name=shader)), 2),
        m_SavedProperties=SimpleNamespace(m_Floats=floats, m_Colors=colors, m_TexEnvs=textures),
        m_ValidKeywords=keywords,
        m_ShaderKeywords=None,
        m_CustomRenderQueue=queue,
    ), 1)


class ZeroTangentTests(unittest.TestCase):
    def export(self, positions, normals, uvs, authored, triangles=None):
        material = material_pointer([("normalTexture", binding(object()))])
        tangents, _ = exported_tangents(positions, normals, uvs, authored,
                                       [triangles or [(0, 1, 2)]], [material], "fixture")
        return tangents

    def test_valid_tangents_keep_the_previous_conversion(self):
        tangent = (0.0, 0.0, 2.0, 1.0)
        self.assertEqual(self.export([], [], [], [tangent]), [(0.0, 0.0, -1.0, 1.0)])

    def test_unrecoverable_uv_uses_counted_perpendicular_unit_tangent(self):
        material = material_pointer([("_BumpMap", binding(object()))])
        positions = [(0, 0, 0), (1, 0, 0), (0, 1, 0)]
        normals = [(0, 0, 1)] * 3
        fallback = set()
        triangles = [[(0, 1, 2)]]
        tangents, copies = exported_tangents(positions, normals, [(0, 0)] * 3,
            [(0, 0, 0, 1), (1, 0, 0, -1), (1, 0, 0, 1)], triangles, [material], "fixture", fallback=fallback)
        self.assertEqual(fallback, {0})
        self.assertEqual(copies, [1])
        self.assertEqual(triangles, [[(0, 3, 2)]])
        for index in (0, 3):
            self.assertEqual(tangents[index][3], 1.0)
            self.assertAlmostEqual(math.hypot(*tangents[index][:3]), 1.0)
            self.assertEqual(tangents[index][2], 0.0)
        self.assertEqual(tangents[1], (1.0, 0.0, 0.0, -1.0))

    def test_invalid_float_cannot_be_replaced_with_fallback(self):
        with self.assertRaisesRegex(ValueError, "non-finite authored tangent"):
            exported_tangents([(0, 0, 0)], [(0, 0, 1)], [(0, 0)], [(0, 0, 0, math.nan)],
                              [], [], "fixture", fallback=set())

    def test_mirrored_uv_supplies_the_missing_sign(self):
        positions = [(0, 0, 0), (1, 0, 0), (0, 1, 0)]
        normals = [(0, 0, 1)] * 3
        uvs = [(0, 0), (-1, 0), (0, 1)]
        authored = [(0, 0, 0, 1), (-1, 0, 0, -1), (-1, 0, 0, -1)]
        self.assertEqual(self.export(positions, normals, uvs, authored), [(-1, 0, 0, -1)] * 3)

    def test_rank_one_uses_a_consistent_adjacent_orientation(self):
        positions = [(0, 0, 0), (0, -1, -1), (0, -1, -2)]
        normals = [(0, 1, 0), (-1, 0, 0), (-1, 0, 0)]
        uvs = [(0, 0), (1, 0), (0, 1)]
        authored = [(0, 0, 0, 1), (0, -1, 1, -1), (0, -1, 1, -1)]
        self.assertEqual(self.export(positions, normals, uvs, authored)[0], (0, 0, -1, -1))

    def test_rank_one_rejects_opposing_adjacent_orientations(self):
        positions = [(0, 0, 0), (0, -1, -1), (0, -1, -2)]
        normals = [(0, 1, 0), (-1, 0, 0), (1, 0, 0)]
        uvs = [(0, 0), (1, 0), (0, 1)]
        authored = [(0, 0, 0, 1), (0, -1, 1, -1), (0, -1, 1, 1)]
        with self.assertRaisesRegex(ValueError, "ambiguous UV0 handedness"):
            self.export(positions, normals, uvs, authored)

    def test_rank_one_rejects_invalid_authored_w_as_evidence(self):
        positions = [(0, 0, 0), (0, -1, -1), (0, -1, -2)]
        normals = [(0, 1, 0), (-1, 0, 0), (-1, 0, 0)]
        uvs = [(0, 0), (1, 0), (0, 1)]
        authored = [(0, 0, 0, 1)] + [(0, -1, 1, float("-inf"))] * 2
        with self.assertRaisesRegex(ValueError, "non-finite authored tangent"):
            self.export(positions, normals, uvs, authored)

    def test_rank_one_uses_same_normal_authored_chart_when_all_projected_sides_vanish(self):
        positions = [(0, 0, 0), (1, 0, 0), (1, 1, 0)]
        normal = (0, 1, 0)
        uvs = [(0, 0), (1, 0), (0, 1)]
        authored = [(0, 0, 0, 1), (1, 0, 0, 1), (0, 0, 0, 1)]
        self.assertEqual(self.export(positions, [normal] * 3, uvs, authored), [(1, 0, 0, 1)] * 3)
        with self.assertRaisesRegex(ValueError, "ambiguous UV0 handedness"):
            self.export(positions, [normal, (0.6, 0.8, 0), normal], uvs, authored)
        authored[0] = (0, 0, 0, -1)
        with self.assertRaisesRegex(ValueError, "ambiguous UV0 handedness"):
            self.export(positions, [normal] * 3, uvs, authored)

    def test_local_uv_degeneracy_still_fails(self):
        with self.assertRaisesRegex(ValueError, "degenerate UV0 gradient"):
            self.export([(0, 0, 0), (1, 0, 0), (0, 1, 0)], [(0, 0, 1)] * 3,
                        [(0, 0)] * 3, [(0, 0, 0, 1)] * 3)

    def test_collinear_and_unreferenced_vertices_get_unused_tangents(self):
        positions = [(0, 0, 0), (1, 1, 0), (2, 2, 0), (0, 1, 0)]
        normals = [(0, 0, 1)] * 4
        uvs = [(0, 0)] * 4
        authored = [(0, 0, 0, -1)] * 4
        triangles = [(0, 1, 2)]
        self.assertEqual(self.export(positions, normals, uvs, authored, triangles), [(0, 1, 0, 1)] * 4)
        self.assertEqual(triangles, [(0, 1, 2)])

    def test_collinear_reference_does_not_override_positive_area_evidence(self):
        positions = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (2, 0, 0), (3, 0, 0)]
        normals = [(0, 0, 1)] * 5
        uvs = [(0, 0), (1, 0), (0, 1), (0, 0), (0, 0)]
        tangents = [(0, 0, 0, -1)] + [(1, 0, 0, 1)] * 4
        triangles = [(0, 1, 2), (0, 3, 4)]
        self.assertEqual(self.export(positions, normals, uvs, tangents, triangles), [(1, 0, 0, 1)] * 5)

    def test_near_collinear_but_positive_area_falls_back_to_perpendicular_tangents(self):
        positions = [(0, 0, 0), (1, 0, 0), (2, 1e-15, 0)]
        normals = [(0, 0, 1)] * 3
        tangents = self.export(positions, normals, [(0, 0), (1, 0), (0, 1)], [(0, 0, 0, 1)] * 3)
        self.assertEqual(len(tangents), 3)

    def test_collinearity_must_survive_float32_position_serialization(self):
        positions = [(1.0, 0, 0), (1.0 + 2 ** -24, 1, 0), (1.0 + 2 ** -23, 2, 0)]
        normals = [(0, 0, 1)] * 3
        with self.assertRaisesRegex(ValueError, "nonzero spatial area after FLOAT serialization"):
            self.export(positions, normals, [(0, 0), (1, 0), (0, 1)], [(0, 0, 0, 1)] * 3)

    def test_positive_area_uv_gradient_must_survive_float32_serialization(self):
        positions = [(0, 0, 0), (1, 0, 0), (0, 1, 0)]
        normals = [(0, 0, 1)] * 3
        uvs = [(0, 1 - 1e-8), (1, 1 - 1e-8), (0, 1)]
        authored = [(0, 0, 0, 1), (1, 0, 0, 1), (1, 0, 0, 1)]
        with self.assertRaisesRegex(ValueError, "FLOAT serialization: degenerate UV0 gradient"):
            self.export(positions, normals, uvs, authored)

    def test_positive_area_non_normal_mapped_reference_is_not_unused(self):
        material = material_pointer([])
        with self.assertRaisesRegex(ValueError, "no referenced normal-mapped"):
            exported_tangents([(0, 0, 0), (1, 0, 0), (0, 1, 0)], [(0, 0, 1)] * 3,
                              [(0, 0), (1, 0), (0, 1)], [(0, 0, 0, 1)] * 3,
                              [[(0, 1, 2)]], [material], "fixture")

    def test_averaged_tangent_preserves_every_incident_orientation(self):
        def direction(angle):
            return math.cos(math.radians(angle)), math.sin(math.radians(angle)), 0.0

        positions = [(0, 0, 0), direction(0), direction(5), direction(60), direction(65)]
        normals = [(0, 0, 1)] * 5
        uvs = [(0, 0), (1, 0), (0, 1), (1, 0), (0, 1)]
        authored = [(0, 0, 0, -1)] + [(*direction(0), 1)] * 2 + [(*direction(60), 1)] * 2
        with self.assertRaisesRegex(ValueError, "after tangent averaging"):
            self.export(positions, normals, uvs, authored, [(0, 1, 2), (0, 3, 4)])

    def test_verified_chart_preserves_shared_w_across_shading_normal_fold(self):
        positions = [(0, 0, 0), (1, 0, 0), (0, 1, 0)]
        normals = [(0, 0, -1), (0, 0, -1), (0, 0, 1)]
        uvs = [(0, 0), (1, 0), (0, 1)]
        authored = [(0, 0, 0, 1), (1, 0, 0, 1), (1, 0, 0, 1)]
        self.assertEqual(self.export(positions, normals, uvs, authored), [(1, 0, 0, 1)] * 3)

    def test_conflicting_authored_corner_needs_verified_chart(self):
        positions = [(0, 0, 0), (1, 0, 0), (0, 1, 0)]
        normals = [(0, 0, 1), (0, 0, -1), (0, 0, 1)]
        uvs = [(0, 0), (1, 0), (0, 1)]
        authored = [(0, 0, 0, -1), (1, 0, 0, 1), (1, 0, 0, 1)]
        with self.assertRaisesRegex(ValueError, "authored neighbor 1 disagrees"):
            self.export(positions, normals, uvs, authored)

    def test_nonzero_tangents_parallel_to_normals_do_not_verify_chart(self):
        positions = [(0, 0, 0), (1, 0, 0), (0, 1, 0)]
        normals = [(0, 0, -1)] * 3
        uvs = [(0, 0), (1, 0), (0, 1)]
        authored = [(0, 0, 0, 1), (0, 0, 1, 1), (0, 0, -1, 1)]
        with self.assertRaisesRegex(ValueError, "conflicting tangent handedness"):
            self.export(positions, normals, uvs, authored)

    def test_opposing_chart_tangents_split_only_missing_vertex_and_keep_attributes(self):
        positions = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (-1, 0, 0), (0, -1, 0)]
        handler = SimpleNamespace(
            m_Normals=[(0, 0, -1)] * 5,
            m_UV0=[(0, 1), (1, 1), (0, 0), (1, 1), (0, 0)],
            m_UV1=[(i / 8, i / 4) for i in range(5)],
            m_Colors=[(i / 8, i / 4, 0.5, 1.0) for i in range(5)],
            m_Tangents=[(0, 0, 0, 1)] + [(1, 0, 0, 1)] * 2 + [(-1, 0, 0, 1)] * 2,
        )
        texture = Pointer(SimpleNamespace(
            m_Name="normal", image=Image.new("RGBA", (1, 1), (128, 128, 255, 255)),
            m_TextureSettings=SimpleNamespace(m_FilterMode=1, m_WrapU=0, m_WrapV=1),
        ), 3)
        glb = StadiumGLB()
        index, copies, fallback = glb.mesh(SimpleNamespace(m_Name="fixture"),
                                          [material_pointer([("normalTexture", binding(texture))])],
                                          positions, handler, [[(0, 1, 2), (0, 3, 4)]])
        self.assertEqual(copies, 1)
        self.assertEqual(fallback, 0)
        primitive = glb.gltf["meshes"][index]["primitives"][0]

        def values(accessor_index):
            accessor = glb.gltf["accessors"][accessor_index]
            view = glb.gltf["bufferViews"][accessor["bufferView"]]
            start = view["byteOffset"]
            type_code = {"SCALAR": "I", "VEC2": "2f", "VEC3": "3f", "VEC4": "4f"}[accessor["type"]]
            return list(struct.iter_unpack("<" + type_code, glb.data[start : start + view["byteLength"]]))

        self.assertEqual(values(primitive["indices"]), [(0,), (1,), (2,), (5,), (3,), (4,)])
        for name, accessor in primitive["attributes"].items():
            components = values(accessor)
            self.assertEqual(len(components), 6)
            if name == "TANGENT":
                self.assertEqual(components, [(1, 0, 0, 1)] * 3 + [(-1, 0, 0, 1)] * 3)
            else:
                self.assertEqual(components[0], components[5])


class URPLitMaterialTests(unittest.TestCase):
    def setUp(self):
        self.texture = Pointer(SimpleNamespace(
            m_Name="albedo", image=Image.new("RGBA", (1, 1), (32, 64, 128, 255)),
            m_TextureSettings=SimpleNamespace(m_FilterMode=1, m_WrapU=0, m_WrapV=1),
        ), 3)
        self.albedo = binding(self.texture, (2.0, 3.0), (0.25, 0.5))

    def test_duplicate_alias_exports_one_base_texture_with_urp_factors(self):
        glb = StadiumGLB()
        color = SimpleNamespace(r=0.25, g=0.5, b=0.75, a=1.0)
        pointer = material_pointer(
            [("_BaseMap", self.albedo), ("_MainTex", binding(self.texture, (2.0, 3.0), (0.25, 0.5)))],
            floats=[("_Metallic", 0.25), ("_Smoothness", 0.75)], colors=[("_BaseColor", color)],
        )
        material_index = glb.material(pointer)
        material = glb.gltf["materials"][material_index]["pbrMetallicRoughness"]
        self.assertEqual(material["baseColorFactor"], (0.25, 0.5, 0.75, 1.0))
        self.assertEqual((material["metallicFactor"], material["roughnessFactor"]), (0.25, 0.25))
        self.assertEqual(len(glb.gltf["images"]), 1)
        transform = material["baseColorTexture"]["extensions"]["KHR_texture_transform"]
        self.assertEqual(transform, {"scale": (2.0, 3.0), "offset": (0.25, -2.5)})

    def test_conflicting_legacy_alias_warns_and_keeps_base_map(self):
        pointer = material_pointer([("_BaseMap", self.albedo), ("_MainTex", binding(self.texture))])
        glb = StadiumGLB()
        index = glb.material(pointer)
        result = glb.gltf["materials"][index]
        self.assertEqual(result["pbrMetallicRoughness"]["baseColorTexture"]["extensions"]["KHR_texture_transform"]["scale"], (2.0, 3.0))
        self.assertEqual(glb.material_report[0]["warnings"][0]["texture_slots"], ["_MainTex"])

    def test_extra_slot_and_property_warn_without_dropping_albedo(self):
        pointer = material_pointer([("_BaseMap", self.albedo), ("_GrainMap", binding(object()))],
                                   shader="Custom/Pitch", floats=[("_GrainStrength", 0.25)])
        glb = StadiumGLB()
        index = glb.material(pointer)
        result = glb.gltf["materials"][index]
        self.assertIn("baseColorTexture", result["pbrMetallicRoughness"])
        self.assertEqual(glb.material_report[0]["warnings"], [{
            "kind": "ignored_material_inputs", "texture_slots": ["_GrainMap"], "shader_properties": ["_GrainStrength"],
        }])

    def test_unusable_surface_and_unreadable_albedo_still_fail(self):
        with self.assertRaisesRegex(ValueError, "no usable surface definition"):
            StadiumGLB().material(material_pointer([("_GrainMap", self.albedo)], shader="Custom/Pitch"))
        self.texture.read().image = None
        with self.assertRaisesRegex(ValueError, "unreadable texture data"):
            StadiumGLB().material(material_pointer([("_BaseMap", self.albedo)]))

    def test_urp_glass_keeps_alpha_and_warns_on_premultiplied_transfer(self):
        self.texture.read().image.putpixel((0, 0), (32, 64, 128, 96))
        tint = SimpleNamespace(r=0.8, g=0.9, b=1.0, a=0.37)
        glb = StadiumGLB()
        pointer = material_pointer([("_MainTex", self.albedo)],
            floats=[("_Surface", 1), ("_SrcBlend", 1), ("_DstBlend", 10), ("_ZWrite", 0)],
            colors=[("_BaseColor", tint)], keywords=["_SURFACE_TYPE_TRANSPARENT", "_ALPHAPREMULTIPLY_ON"], queue=3000)
        index = glb.material(pointer)
        result = glb.gltf["materials"][index]
        self.assertEqual(result["alphaMode"], "BLEND")
        self.assertEqual(result["pbrMetallicRoughness"]["baseColorFactor"], (0.8, 0.9, 1.0, 0.37))
        self.assertEqual(glb.material_report[0]["base_color_alpha_range"], (96, 96))
        self.assertEqual(glb.material_report[0]["warnings"][0]["kind"], "transparent_blend_approximation")

    def texture_pixel(self, glb, info):
        texture = glb.gltf["textures"][info["index"]]
        image = glb.gltf["images"][texture["source"]]
        view = glb.gltf["bufferViews"][image["bufferView"]]
        start = view["byteOffset"]
        return Image.open(BytesIO(glb.data[start:start + view["byteLength"]])).getpixel((0, 0))

    def texture_binding(self, pixel, path_id, color_space=0):
        return binding(Pointer(SimpleNamespace(
            m_Name=f"texture-{path_id}", image=Image.new("RGBA", (1, 1), pixel),
            m_TextureFormat=12, m_ColorSpace=color_space,
            m_TextureSettings=SimpleNamespace(m_FilterMode=1, m_WrapU=0, m_WrapV=1),
        ), path_id))

    def test_urp_maps_dxt5nm_and_bakes_green_occlusion_strength(self):
        normal = self.texture_binding((255, 128, 0, 128), 4)
        ao = self.texture_binding((7, 64, 1, 255), 5)
        glb = StadiumGLB()
        source = material_pointer([("_BaseMap", self.albedo), ("_BumpMap", normal), ("_OcclusionMap", ao)],
                                  floats=[("_BumpScale", 0.5), ("_OcclusionStrength", 0.5)])
        index = glb.material(source)
        result = glb.gltf["materials"][index]
        self.assertEqual(self.texture_pixel(glb, result["normalTexture"]), (128, 127, 255))
        self.assertEqual(result["normalTexture"]["scale"], 0.5)
        self.assertEqual(self.texture_pixel(glb, result["occlusionTexture"]), (160, 255, 255))
        self.assertEqual(result["normalTexture"]["extensions"], result["occlusionTexture"]["extensions"])

    def test_channel_split_packs_verified_channels_and_ignores_mtl(self):
        shader_bytes = b"compiled direct3d shader fixture"
        source = material_pointer([
            ("_BaseMap", self.albedo), ("_NRM_Green", self.texture_binding((255, 128, 1, 128), 4)),
            ("_SRM_Red", self.texture_binding((64, 19, 21, 255), 5)),
            ("_SRM_Green", self.texture_binding((32, 19, 21, 255), 6)),
            ("_SRM_Blue", self.texture_binding((128, 19, 21, 255), 7)), ("_MTL_Red", binding(object())),
        ], shader=CHANNEL_SPLIT, floats=[("_Surface", 1), ("_OcclusionStrength", 0.5), ("_Smoothness", 0.5),
                                        ("_Metallic", 0.5), ("_Cutoff", 0.65)])
        shader = source.read().m_Shader.read()
        shader.platforms, shader.compressedBlob = [4], shader_bytes
        glb = StadiumGLB()
        with patch("stadium_to_glb.CHANNEL_SPLIT_SHADERS", {sha256(shader_bytes).hexdigest()}):
            index = glb.material(source)
        result = glb.gltf["materials"][index]
        pbr = result["pbrMetallicRoughness"]
        self.assertEqual(self.texture_pixel(glb, pbr["metallicRoughnessTexture"]), (160, 144, 64))
        self.assertEqual(pbr["metallicRoughnessTexture"], result["occlusionTexture"])
        self.assertEqual(self.texture_pixel(glb, result["normalTexture"]), (128, 127, 255))
        self.assertEqual((result["alphaMode"], result["alphaCutoff"]), ("MASK", 0.65))
        self.assertEqual(glb.material_report[0]["warnings"][0]["texture_slots"], ["_MTL_Red"])

    def test_differing_urp_render_state_is_rejected(self):
        for field, value in (
            ("_SrcBlend", 0.0), ("_DstBlend", 1.0),
            ("_SrcBlendAlpha", 0.0), ("_DstBlendAlpha", 1.0),
            ("_ZWrite", 0.0), ("_AlphaToMask", 1.0),
        ):
            with self.subTest(field=field):
                pointer = material_pointer([("_BaseMap", self.albedo)], floats=[(field, value)])
                with self.assertRaisesRegex(ValueError, "unsupported URP Lit surface"):
                    StadiumGLB().material(pointer)

    def test_additive_urp_keeps_alpha_and_records_approximation(self):
        for source in (1, 5):
            with self.subTest(source=source):
                glb = StadiumGLB()
                pointer = material_pointer(
                    [("_BaseMap", self.albedo)],
                    floats=[("_Surface", 1), ("_SrcBlend", source), ("_DstBlend", 1),
                            ("_SrcBlendAlpha", 1), ("_DstBlendAlpha", 1), ("_ZWrite", 0)],
                    colors=[("_BaseColor", SimpleNamespace(r=0.8, g=0.7, b=0.6, a=0.4))],
                    keywords=["_ALPHAPREMULTIPLY_ON"],
                )
                index = glb.material(pointer)
                material = glb.gltf["materials"][index]
                self.assertEqual(material["alphaMode"], "BLEND")
                self.assertEqual(material["pbrMetallicRoughness"]["baseColorFactor"][-1], 0.4)
                self.assertIn("baseColorTexture", material["pbrMetallicRoughness"])
                self.assertEqual(glb.material_report[0]["warnings"][0]["source_blend"], "additive")

    def test_standard_cutout_keeps_texture_alpha_tint_cutoff_and_culling(self):
        self.texture.read().image.putpixel((0, 0), (32, 64, 128, 64))
        color = SimpleNamespace(r=0.25, g=0.5, b=0.75, a=0.8)
        for cull in (0.0, 2.0):
            with self.subTest(cull=cull):
                glb = StadiumGLB()
                pointer = material_pointer(
                    [("_BaseMap", self.albedo), ("_MainTex", self.albedo)],
                    floats=[("_AlphaClip", 1), ("_AlphaToMask", 1), ("_Cutoff", 0.6),
                            ("alphaCutoff", 0.2), ("_Cull", cull)],
                    colors=[("_BaseColor", color)], keywords=["_ALPHATEST_ON"], queue=2450,
                )
                index = glb.material(pointer)
                result = glb.gltf["materials"][index]
                self.assertEqual((result["alphaMode"], result["alphaCutoff"], result["doubleSided"]),
                                 ("MASK", 0.6, cull == 0))
                self.assertEqual(result["pbrMetallicRoughness"]["baseColorFactor"], (0.25, 0.5, 0.75, 0.8))
                self.assertEqual(glb.material_report[0]["base_color_alpha_range"], (64, 64))

    def test_cutout_rejects_invalid_cutoff_and_incompatible_blend_state(self):
        slots = [("_BaseMap", self.albedo)]
        cutout = {"_AlphaClip": 1, "_AlphaToMask": 1}
        for field, value in (("_SrcBlend", 5), ("_ZWrite", 0), ("_Surface", 9), ("_Cutoff", -0.5)):
            with self.subTest(field=field):
                pointer = material_pointer(
                    slots, floats=(cutout | {field: value}).items(), keywords=["_ALPHATEST_ON"], queue=2450,
                )
                with self.assertRaisesRegex(ValueError, "unsupported URP Lit surface|invalid alpha cutoff"):
                    StadiumGLB().material(pointer)


class SharedTemplateTextureTests(unittest.TestCase):
    """The generic rule for shared template textures (SHARED_TEMPLATE_TEXTURES), on synthetic bundles."""

    BLUE, RED = (8, 72, 120), (200, 30, 30)

    def setUp(self):
        self.objects = {}
        self.assets = SimpleNamespace(objects=self.objects)
        template = Image.new("RGBA", (4, 4), self.BLUE + (255,))
        for x in range(4):
            template.putpixel((x, 0), self.RED + (255,))
        self.template = self.texture("au_seat", template, 7)
        self.templates = {sha1(template.tobytes()).hexdigest(): ((4, 4), "fixture template")}
        patcher = patch.dict(SHARED_TEMPLATE_TEXTURES, self.templates, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def texture(self, name, image, path_id):
        texture = SimpleNamespace(m_Name=name, m_Width=image.width, m_Height=image.height, image=image,
                                  m_TextureSettings=SimpleNamespace(m_FilterMode=1, m_WrapU=0, m_WrapV=0))
        reader = SimpleNamespace(path_id=path_id, assets_file=self.assets, type=SimpleNamespace(name="Texture2D"),
                                 read=lambda: texture, peek_name=lambda: name)
        self.objects[path_id] = reader
        return SimpleNamespace(deref=lambda: reader, path_id=path_id)

    def bind(self, pointer, slot="_BaseMap"):
        """Add a material in the bundle that binds the texture in the given slot."""
        material = SimpleNamespace(m_SavedProperties=SimpleNamespace(m_TexEnvs=[(slot, binding(pointer))]))
        path_id = 1000 + len(self.objects)
        self.objects[path_id] = SimpleNamespace(path_id=path_id, type=SimpleNamespace(name="Material"),
                                                read=lambda: material, peek_name=lambda: "material")
        return pointer

    def plain(self, name, colour, path_id, noise=0, alpha=255, slot="_BaseMap"):
        image = Image.new("RGBA", (4, 4), colour + (alpha,))
        if noise:
            image.putpixel((0, 0), tuple(value + noise for value in colour) + (alpha,))
        pointer = self.texture(name, image, path_id)
        return self.bind(pointer, slot) if slot else pointer

    def export(self, *pointers):
        glb = StadiumGLB()
        # Keep every material alive: the material cache keys on id(assets_file).
        materials = [material_pointer([("_BaseMap", binding(pointer))]) for pointer in pointers]
        for material in materials:
            glb.material(material)
        images = []
        for image in glb.gltf["images"]:
            view = glb.gltf["bufferViews"][image["bufferView"]]
            png = bytes(glb.data[view["byteOffset"]:view["byteOffset"] + view["byteLength"]])
            images.append((image["name"], set(Image.open(BytesIO(png)).convert("RGB").getdata())))
        warnings = [warning for entry in glb.material_report for warning in entry["warnings"]
                    if warning["kind"] == "shared_template_texture"]
        return images, warnings

    def test_other_textures_are_untouched(self):
        seat = self.plain("seat_blue", (20, 40, 200), 9)
        images, warnings = self.export(seat)
        self.assertEqual([name for name, _ in images], ["seat_blue_9"])
        self.assertEqual(warnings, [])

    def test_template_uses_the_plainest_base_colour_seat_texture_in_the_bundle(self):
        crest = Image.new("RGBA", (4, 4), (20, 40, 200, 255))
        crest.paste((240, 200, 40, 255), (1, 1, 3, 3))
        self.bind(self.texture("prop_seat_crest", crest, 8))
        self.plain("seat_slightly_worn", (20, 40, 200), 10, noise=12)
        self.plain("concrete", (120, 120, 120), 11)
        self.plain("seat_normal", (128, 128, 255), 13, slot="_BumpMap")
        self.plain("seat_unused", (1, 1, 1), 14, slot=None)
        self.plain("seat_cutout", (2, 2, 2), 15, alpha=0)
        vinyl = self.plain("vinyl_seat_cushion", (30, 50, 150), 12)
        images, warnings = self.export(self.template, vinyl)
        self.assertEqual(images, [("vinyl_seat_cushion_12", {(30, 50, 150)})])
        self.assertEqual(warnings, [{"kind": "shared_template_texture", "texture": "au_seat_7",
                                     "template": "fixture template", "replacement": "vinyl_seat_cushion_12"}])

    def test_equally_plain_seat_textures_tie_break_on_name(self):
        self.plain("z_seat", (1, 2, 3), 9)
        self.plain("a_seat", (4, 5, 6), 10)
        images, _ = self.export(self.template)
        self.assertEqual([name for name, _ in images], ["a_seat_10"])

    def test_template_without_a_plain_seat_texture_uses_its_most_common_colour(self):
        self.plain("concrete", (120, 120, 120), 9)
        self.plain("seat_too_busy", (20, 40, 200), 10, noise=40)
        images, warnings = self.export(self.template)
        self.assertEqual(images, [("au_seat_7_flat_084878", {self.BLUE})])
        self.assertEqual(warnings[0]["replacement"], "au_seat_7_flat_084878")

    def test_another_template_copy_is_never_a_replacement(self):
        copy = Image.new("RGBA", (4, 4), (5, 5, 5, 255))
        self.bind(self.texture("seat_template_copy", copy, 9))
        SHARED_TEMPLATE_TEXTURES[sha1(copy.tobytes()).hexdigest()] = ((4, 4), "second template")
        images, _ = self.export(self.template)
        self.assertEqual([name for name, _ in images], ["au_seat_7_flat_084878"])

    def test_size_gate_and_unreadable_detection_leave_the_texture_alone(self):
        self.templates[next(iter(self.templates))] = ((8, 8), "fixture template")
        SHARED_TEMPLATE_TEXTURES.update(self.templates)
        images, warnings = self.export(self.template)
        self.assertEqual(([name for name, _ in images], warnings), (["au_seat_7"], []))
        broken = SimpleNamespace(path_id=20, assets_file=self.assets, read=MagicMock(side_effect=OSError("bad")))
        self.assertIsNone(StadiumGLB().shared_template_fix(broken))

    def test_failed_replacement_keeps_the_template_and_logs_one_line(self):
        with patch("stadium_to_glb.plain_seat_texture", side_effect=OSError("broken bundle")):
            images, warnings = self.export(self.template)
        self.assertEqual([name for name, _ in images], ["au_seat_7"])
        self.assertEqual(warnings, [{"kind": "shared_template_texture", "texture": "au_seat_7",
                                     "template": "fixture template", "replacement": None,
                                     "skipped": "OSError: broken bundle"}])

    def test_rule_only_applies_to_the_base_colour_slot(self):
        glb = StadiumGLB()
        glb.texture(binding(self.template), "color")
        self.assertEqual([image["name"] for image in glb.gltf["images"]], ["au_seat_7"])

    def test_most_common_colour_breaks_ties_on_the_lowest_colour(self):
        image = Image.new("RGB", (2, 1), (9, 9, 9))
        image.putpixel((1, 0), (1, 2, 3))
        self.assertEqual(most_common_colour(image), (1, 2, 3))


class StaticMeshTests(unittest.TestCase):
    def fixture(self, *, vertices=None, normals=None, uvs=None, material=None, root_mesh=None, root_handler=None):
        mesh = SimpleNamespace(m_Name="seats", m_SubMeshes=[SimpleNamespace(baseVertex=0)])
        handler = SimpleNamespace(
            m_Vertices=[(0, 0, 0), (1, 0, 0), (0, 0, 1)] if vertices is None else vertices,
            m_Normals=[(0, 1, 0)] * 3 if normals is None else normals,
            m_UV0=[(0, 0), (0, 1), (1, 0)] if uvs is None else uvs,
            m_UV1=[], m_Tangents=[], m_Colors=[], process=lambda: None,
            get_triangles=lambda: [[(0, 2, 1)]],
        )
        material = material or material_pointer([])

        def transform(name, mesh_pointer, children):
            entry = {
                "MeshRenderer": Pointer(SimpleNamespace(m_Enabled=True, m_Materials=[material]), 2),
                "MeshFilter": Pointer(SimpleNamespace(m_Mesh=mesh_pointer), 3),
            }
            obj = SimpleNamespace(m_IsActive=True, m_Name=name, views=entry)
            return SimpleNamespace(
                m_GameObject=Pointer(obj, 1), m_Father=None, m_Children=children,
                m_LocalPosition=SimpleNamespace(x=0, y=0, z=0),
                m_LocalRotation=SimpleNamespace(x=0, y=0, z=0, w=1),
                m_LocalScale=SimpleNamespace(x=1, y=1, z=1),
            )

        child = transform("rendered", Pointer(mesh, 9), [])
        null = MagicMock()
        null.__bool__.return_value = False
        null.read.side_effect = AssertionError("Null mesh read")
        root = transform("null", null if root_mesh is None else root_mesh, [Pointer(child, 8)])
        environment = SimpleNamespace(objects=[SimpleNamespace(type=SimpleNamespace(name="Transform"), read=lambda: root)])
        root_target = None if root_mesh is None else root_mesh.read() if root_handler else None
        with (patch("stadium_to_glb.UnityPy.load", return_value=environment),
              patch("stadium_to_glb.components", side_effect=lambda obj: obj.views),
              patch("stadium_to_glb.MeshHandler",
                    side_effect=lambda m: root_handler if root_handler and m is root_target else handler)):
            glb, roots, report, _ = convert(b"", set(), None)
        if root_mesh is None:
            null.read.assert_not_called()
        return glb, roots, report

    def test_skip_explicit_null_mesh_without_losing_rendered_child(self):
        glb, roots, report = self.fixture()
        self.assertEqual([item["mesh"] for item in report], ["seats"])
        self.assertEqual(glb.gltf["nodes"][roots[0]], {"name": "null", "children": [0]})

    def test_missing_positions_still_fails(self):
        with self.assertRaisesRegex(ValueError, "missing positions"):
            self.fixture(vertices=[])

    def test_empty_mesh_is_skipped_without_losing_rendered_child(self):
        empty = SimpleNamespace(m_Name="empty", m_SubMeshes=[SimpleNamespace(baseVertex=0)],
                                m_VertexData=SimpleNamespace(m_VertexCount=0))
        handler = SimpleNamespace(m_Vertices=[], m_Normals=[], m_UV0=[], process=lambda: None,
                                  get_triangles=lambda: [[]])
        glb, roots, report = self.fixture(root_mesh=Pointer(empty, 7), root_handler=handler)
        self.assertEqual([item["mesh"] for item in report], ["seats"])
        self.assertEqual(glb.gltf["nodes"][roots[0]], {"name": "null", "children": [0]})

    def test_vertexless_mesh_with_triangles_still_fails(self):
        broken = SimpleNamespace(m_Name="broken", m_SubMeshes=[SimpleNamespace(baseVertex=0)],
                                 m_VertexData=SimpleNamespace(m_VertexCount=0))
        handler = SimpleNamespace(m_Vertices=[], m_Normals=[], m_UV0=[], process=lambda: None,
                                  get_triangles=lambda: [[(0, 1, 2)]])
        with self.assertRaisesRegex(ValueError, "broken: missing positions"):
            self.fixture(root_mesh=Pointer(broken, 7), root_handler=handler)

    def test_unity_builtin_mesh_reference_is_skipped_without_losing_rendered_child(self):
        def unresolved():
            raise FileNotFoundError("File unity default resources not found in bundle")

        builtin = Pointer(SimpleNamespace(m_Name="Cube"), 7)
        builtin.reader.read = unresolved
        builtin.reader.peek_name = unresolved
        glb, roots, report = self.fixture(root_mesh=builtin)
        self.assertEqual([item["mesh"] for item in report], ["seats"])
        self.assertEqual(glb.gltf["nodes"][roots[0]], {"name": "null", "children": [0]})

    def test_other_missing_mesh_resource_still_fails(self):
        def unresolved():
            raise FileNotFoundError("File CAB-deadbeef not found in bundle")

        missing = Pointer(SimpleNamespace(m_Name="Cube"), 7)
        missing.reader.read = unresolved
        with self.assertRaisesRegex(FileNotFoundError, "CAB-deadbeef"):
            self.fixture(root_mesh=missing)

    def test_untextured_uvless_mesh_generates_upward_normals(self):
        glb, _, report = self.fixture(normals=[], uvs=[])
        primitive = glb.gltf["meshes"][0]["primitives"][0]
        self.assertEqual(set(primitive["attributes"]), {"POSITION", "NORMAL"})
        accessor = glb.gltf["accessors"][primitive["attributes"]["NORMAL"]]
        offset = glb.gltf["bufferViews"][accessor["bufferView"]]["byteOffset"]
        self.assertEqual(struct.unpack_from("<9f", glb.data, offset), (0, 1, 0) * 3)
        self.assertEqual(report[0]["winding"], {"outward": 1})
        self.assertEqual([warning["kind"] for warning in report[0]["warnings"]],
                         ["generated_vertex_normals", "missing_uv0"])

    def test_uvless_prop_uses_factor_variant_without_mutating_textured_material(self):
        texture = Pointer(SimpleNamespace(
            m_Name="albedo", image=Image.new("RGBA", (1, 1), (40, 70, 90, 200)),
            m_TextureSettings=SimpleNamespace(m_FilterMode=1, m_WrapU=0, m_WrapV=1),
        ), 3)
        tint = SimpleNamespace(r=0.3, g=0.4, b=0.5, a=0.6)
        pointer = material_pointer([("_BaseMap", binding(texture)), ("_BumpMap", binding(texture))],
                                   colors=[("_BaseColor", tint)])
        glb, _, report = self.fixture(uvs=[], material=pointer)
        primitive = glb.gltf["meshes"][0]["primitives"][0]
        material = glb.gltf["materials"][primitive["material"]]
        pbr = material["pbrMetallicRoughness"]
        self.assertEqual(pbr["baseColorFactor"], (0.3, 0.4, 0.5, 0.6))
        self.assertNotIn("baseColorTexture", pbr)
        self.assertNotIn("normalTexture", material)
        self.assertNotIn("TANGENT", primitive["attributes"])
        self.assertEqual(report[0]["warnings"][-1], {
            "kind": "missing_uv0_texture_fallback", "texture_slots": ["_BaseMap", "_BumpMap"], "submesh": 0,
        })
        textured = glb.gltf["materials"][glb.material(pointer)]
        self.assertIn("baseColorTexture", textured["pbrMetallicRoughness"])
        self.assertIn("normalTexture", textured)


class PitchReferenceTests(unittest.TestCase):
    def renderer(self, node, name, texture=None):
        materials = ([material_pointer([("_MainTex", binding(Pointer(SimpleNamespace(m_Name=texture), 3)))])]
                     if texture else [])
        return node, Pointer(SimpleNamespace(m_Name=name), 4), SimpleNamespace(m_Materials=materials), ()

    def test_alt_pitch_prefers_canonical_node_and_accepts_verified_texture_role(self):
        roles = pack_pitch_roles([
            self.renderer("st081_pitch_0", "st081_pitch_0.001"),
            self.renderer("marking renderer", "different_line_name", "line_alp"),
            self.renderer("stands", "stands"),
        ])
        self.assertEqual((roles["grass"][0][0], roles["grass"][1]), ("st081_pitch_0.001", "canonical_node"))
        self.assertEqual((roles["markings"][0][0], roles["markings"][1:]),
                         ("different_line_name", ("material", ["line_alp"])))

    def test_ambiguous_pitch_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Ambiguous source pitch grass"):
            pack_pitch_roles([self.renderer("grass A", "first", "FootballField_albedo"),
                              self.renderer("grass B", "second", "FootballField_albedo")])

    def test_centered_shell_needs_actual_flags_at_four_distinct_corners(self):
        flags = [{"mesh": f"MESH_flag{index}", "source_world_bounds_ue_cm": [[x - 10, y, 0], [x, y + 8, 150]]}
                 for index, (x, y) in enumerate(((-5250, -3400), (-5250, 3400), (5250, -3400), (5250, 3400)))]
        self.assertTrue(centered_pitch_corners(flags))
        self.assertFalse(centered_pitch_corners(flags[:-1]))
        flags[2]["source_world_bounds_ue_cm"] = [[-10, 0, 0], [10, 8, 150]]
        self.assertFalse(centered_pitch_corners(flags))

    def test_duplicate_turf_requires_plane_coverage_and_verified_material(self):
        points = [(-7500, -5300, -0.1), (7500, -5300, -0.1), (7500, 5300, -0.1), (-7500, 5300, -0.1)]
        renderer = SimpleNamespace(m_Materials=[Pointer(SimpleNamespace(m_Name="st059_turf001"), 1)])
        faces = [(0, 1, 2), (0, 2, 3)]
        self.assertEqual(duplicate_turf_materials(renderer, points, bounds(points), faces, (0, 0, 0), False),
                         ["st059_turf001"])
        self.assertEqual(duplicate_turf_materials(renderer, points, bounds(points), faces[:1], (0, 0, 0), False), [])
        self.assertEqual(duplicate_turf_materials(renderer, points, bounds(points), faces, (0, 0, 1), False), [])
        renderer.m_Materials = [Pointer(SimpleNamespace(m_Name="concrete"), 1)]
        self.assertEqual(duplicate_turf_materials(renderer, points, bounds(points), faces, (0, 0, 0), False), [])

    def test_turf_vertical_offset_preserves_world_xy_under_rotated_scaled_parents(self):
        q = math.sqrt(0.5)
        parents = [((10, 3, -2), (0, 0, q, q), (2, 3, 1)),
                   ((-1, 2, 7), (q, 0, 0, q), (2, 2, 2))]
        local = (3, -4, 5)
        delta = parent_local_vertical_offset(-0.4, parents)
        origin, moved = world_positions([local, tuple(a + b for a, b in zip(local, delta))], parents)
        for axis, expected in enumerate((0, -0.004, 0)):
            self.assertAlmostEqual(moved[axis] - origin[axis], expected)

    def test_four_component_normals_unpack_cleanly(self):
        glb, _, report = StaticMeshTests().fixture(normals=[(0, 1, 0, 1)] * 3)
        self.assertEqual(report[0]["triangles"], 1)
        self.assertIn("NORMAL", glb.gltf["meshes"][0]["primitives"][0]["attributes"])

    def test_playable_field_triangle_filter_drops_overlays_and_slivers_only(self):
        # Flat overlay inside pitch at z=2 cm -> dropped
        self.assertTrue(_should_drop_playable_field_triangle((0, 0, 2.0), (100, 0, 2.0), (0, 100, 2.0)))
        # Tiny stray sliver near origin at z=8.5 cm -> dropped
        self.assertTrue(_should_drop_playable_field_triangle((-1.4, 0, 8.5), (0, 0, 8.5), (-0.7, 0.1, 8.1)))
        # Corner flag at (5200, 3350) -> kept
        self.assertFalse(_should_drop_playable_field_triangle((5190, 3340, 8.0), (5200, 3340, 8.0), (5195, 3350, 8.5)))
        # Stand triangle outside pitch -> kept
        self.assertFalse(_should_drop_playable_field_triangle((6000, 0, 2.0), (6100, 0, 2.0), (6000, 100, 2.0)))

    def test_inward_normals_regenerate_outward_and_zero_area_mesh_is_skipped(self):
        glb, _, report = StaticMeshTests().fixture(normals=[(0, -1, 0)] * 3)
        self.assertEqual(report[0]["winding"], {"outward": 1})
        self.assertEqual(report[0]["warnings"][0]["kind"], "regenerated_inconsistent_normals")

    def test_nonfinite_vertex_drops_incident_triangle_and_sanitizes_normals_uvs(self):
        verts = [(0, 0, 0), (1, 0, 0), (0, 0, 1), (float("nan"), 0, 0)]
        norms = [(0, 1, 0), (0, float("inf"), 0), (0, 1, 0), (0, 1, 0)]
        uvs = [(0, 0), (float("nan"), 1), (1, 0), (0, 0)]
        mesh = SimpleNamespace(m_Name="seats", m_SubMeshes=[SimpleNamespace(baseVertex=0)])
        handler = SimpleNamespace(
            m_Vertices=verts, m_Normals=norms, m_UV0=uvs,
            m_UV1=[], m_Tangents=[], m_Colors=[], process=lambda: None,
            get_triangles=lambda: [[(0, 2, 1), (1, 2, 3)]],
        )
        obj = SimpleNamespace(m_IsActive=True, m_Name="root", views={
            "MeshRenderer": Pointer(SimpleNamespace(m_Enabled=True, m_Materials=[material_pointer([])]), 2),
            "MeshFilter": Pointer(SimpleNamespace(m_Mesh=Pointer(mesh, 9)), 3),
        })
        root = SimpleNamespace(
            m_GameObject=Pointer(obj, 1), m_Father=None, m_Children=[],
            m_LocalPosition=SimpleNamespace(x=0, y=0, z=0),
            m_LocalRotation=SimpleNamespace(x=0, y=0, z=0, w=1),
            m_LocalScale=SimpleNamespace(x=1, y=1, z=1),
        )
        env = SimpleNamespace(objects=[SimpleNamespace(type=SimpleNamespace(name="Transform"), read=lambda: root)])
        with (patch("stadium_to_glb.UnityPy.load", return_value=env),
              patch("stadium_to_glb.components", side_effect=lambda o: o.views),
              patch("stadium_to_glb.MeshHandler", return_value=handler)):
            glb, roots, report, _ = convert(b"", set(), None)
        self.assertEqual(report[0]["triangles"], 1)
        self.assertEqual(len(roots), 1)

    def test_negative_and_zero_scale_nodes_bake_or_skip_cleanly(self):
        mesh = SimpleNamespace(m_Name="seats", m_SubMeshes=[SimpleNamespace(baseVertex=0)])
        handler = SimpleNamespace(
            m_Vertices=[(0, 0, 0), (1, 0, 0), (0, 0, 1)],
            m_Normals=[(0, 1, 0)] * 3,
            m_UV0=[(0, 0), (0, 1), (1, 0)],
            m_UV1=[], m_Tangents=[], m_Colors=[], process=lambda: None,
            get_triangles=lambda: [[(0, 2, 1)]],
        )
        mat = material_pointer([])
        def make_node(name, sc, mesh_ptr, children):
            views = ({"MeshRenderer": Pointer(SimpleNamespace(m_Enabled=True, m_Materials=[mat]), 2),
                      "MeshFilter": Pointer(SimpleNamespace(m_Mesh=mesh_ptr), 3)} if mesh_ptr else {})
            obj = SimpleNamespace(m_IsActive=True, m_Name=name, views=views)
            return SimpleNamespace(
                m_GameObject=Pointer(obj, 1), m_Father=None, m_Children=children,
                m_LocalPosition=SimpleNamespace(x=0, y=0, z=0),
                m_LocalRotation=SimpleNamespace(x=0, y=0, z=0, w=1),
                m_LocalScale=SimpleNamespace(x=sc[0], y=sc[1], z=sc[2]),
            )
        zero_child = make_node("zero_collapsed", (0, 1, 1), Pointer(mesh, 8), [])
        neg_child = make_node("neg_child", (-1, 1, 1), Pointer(mesh, 9), [])
        root = make_node("root", (1, 1, 1), None, [Pointer(zero_child, 6), Pointer(neg_child, 7)])
        env = SimpleNamespace(objects=[SimpleNamespace(type=SimpleNamespace(name="Transform"), read=lambda: root)])
        with (patch("stadium_to_glb.UnityPy.load", return_value=env),
              patch("stadium_to_glb.components", side_effect=lambda o: o.views),
              patch("stadium_to_glb.MeshHandler", return_value=handler)):
            glb, roots, report, _ = convert(b"", set(), None)
        self.assertEqual(len(report), 1)
        self.assertEqual(len(roots), 1)
        self.assertNotIn("scale", glb.gltf["nodes"][roots[0]])
        self.assertEqual(report[0]["winding"], {"outward": 1})

    def test_duplicate_canonical_pitch_deduplicates_and_tilted_pitch_levels(self):
        roles = pack_pitch_roles([
            self.renderer("st081_pitch_0", "st081_pitch_0"),
            self.renderer("st081_pitch_0_dup", "st081_pitch_0"),
            self.renderer("st081_pitch_1", "st081_pitch_1"),
        ])
        self.assertEqual(roles["grass"][0][0], "st081_pitch_0")
        q_tilt = (0.05, 0.25, -0.02, math.sqrt(max(0.0, 1.0 - 0.05**2 - 0.25**2 - 0.02**2)))
        q_level = _level_pitch_quaternion([((0.0, 0.0, 0.0), q_tilt, (1.0, 1.0, 1.0))])
        self.assertIsNotNone(q_level)
        pts = world_positions([(50.0, 0.0, 0.0), (0.0, 0.0, 30.0)],
                              [((0.0, 0.0, 0.0), q_level, (1.0, 1.0, 1.0)), ((0.0, 0.0, 0.0), q_tilt, (1.0, 1.0, 1.0))])
        self.assertAlmostEqual(pts[0][1], 0.0, places=4)
        self.assertAlmostEqual(pts[1][1], 0.0, places=4)


class PublishTests(unittest.TestCase):
    def test_failed_geometry_analysis_leaves_the_folder_as_it_was(self):
        """A model without its settings would load with sun and rain under a closed roof."""
        import stadium_to_glb
        glb = SimpleNamespace(gltf={"meshes": []}, materials=[], material_report=[], pitch_reference={}, to_bytes=lambda roots: b"new")
        checks = SimpleNamespace(analyze_stadium_phase3=MagicMock(return_value=({"roof_closed": True}, {})))
        with TemporaryDirectory() as folder:
            source = Path(folder, "ground.bundle")
            source.write_bytes(b"")
            out = Path(folder, "out")
            argv = ["stadium_to_glb.py", str(source), "--output-dir", str(out)]
            with patch.object(sys, "argv", argv), patch.dict(sys.modules, {"stadium_pack_checks": checks}), \
                    patch.object(stadium_to_glb, "convert", return_value=(glb, [], [], [0, 0, 0])), \
                    patch.object(stadium_to_glb, "reverse_runtime_tangents", return_value=False), patch("builtins.print"):
                stadium_to_glb.main()
                self.assertEqual(sorted(p.name for p in out.iterdir()), ["stadium.glb", "stadium.json"])
                settings = (out / "stadium.json").read_bytes()
                self.assertIn(b'"roof_closed": true', settings)
                glb.to_bytes = lambda roots: b"newer"
                checks.analyze_stadium_phase3.side_effect = ValueError("bad mesh")
                with self.assertRaises(SystemExit):
                    stadium_to_glb.main()
            self.assertEqual(sorted(p.name for p in out.iterdir()), ["stadium.glb", "stadium.json"])
            self.assertEqual((out / "stadium.glb").read_bytes(), b"new")
            self.assertEqual((out / "stadium.json").read_bytes(), settings)


if __name__ == "__main__":
    unittest.main()
