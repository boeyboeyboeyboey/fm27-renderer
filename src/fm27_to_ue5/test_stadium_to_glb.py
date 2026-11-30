"""Tests for stadium tangent reconstruction and verified URP Lit albedo bindings."""

import math
from hashlib import sha256
from io import BytesIO
import struct
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from PIL import Image

from stadium_to_glb import CHANNEL_SPLIT, StadiumGLB, convert, exported_tangents


class Pointer:
    def __init__(self, target, path_id):
        self.reader = SimpleNamespace(assets_file=object(), path_id=path_id, read=lambda: target)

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

    def test_near_collinear_but_positive_area_is_not_treated_as_unused(self):
        positions = [(0, 0, 0), (1, 0, 0), (2, 1e-15, 0)]
        normals = [(0, 0, 1)] * 3
        with self.assertRaisesRegex(ValueError, "near-zero but positive"):
            self.export(positions, normals, [(0, 0), (1, 0), (0, 1)], [(0, 0, 0, 1)] * 3)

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


class NullMeshTests(unittest.TestCase):
    def test_skip_explicit_null_mesh_without_losing_rendered_child(self):
        null = MagicMock()
        null.__bool__.return_value = False
        null.read.side_effect = AssertionError("Null mesh read")
        mesh = SimpleNamespace(m_Name="seats", m_SubMeshes=[SimpleNamespace(baseVertex=0)])
        handler = SimpleNamespace(
            m_Vertices=[(0, 0, 0), (1, 0, 0), (0, 0, 1)],
            m_Normals=[(0, 1, 0)] * 3, m_UV0=[(0, 0), (0, 1), (1, 0)],
            m_UV1=[], m_Tangents=[], m_Colors=[], process=lambda: None,
            get_triangles=lambda: [[(0, 2, 1)]],
        )

        def transform(name, mesh_pointer, children):
            entry = {
                "MeshRenderer": Pointer(SimpleNamespace(m_Enabled=True, m_Materials=[material_pointer([])]), 2),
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
        root = transform("null", null, [Pointer(child, 8)])
        environment = SimpleNamespace(objects=[SimpleNamespace(type=SimpleNamespace(name="Transform"), read=lambda: root)])
        with (patch("stadium_to_glb.UnityPy.load", return_value=environment),
              patch("stadium_to_glb.components", side_effect=lambda obj: obj.views),
              patch("stadium_to_glb.MeshHandler", return_value=handler)):
            glb, roots, report, _ = convert(b"", set(), None)
        self.assertEqual([item["mesh"] for item in report], ["seats"])
        self.assertEqual(glb.gltf["nodes"][roots[0]], {"name": "null", "children": [0]})
        null.read.assert_not_called()


if __name__ == "__main__":
    unittest.main()
