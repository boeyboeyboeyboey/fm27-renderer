"""Regression checks for batch pitch alignment and camera clearance."""

import json
from itertools import product
import math
from pathlib import Path
import struct
import tempfile
import unittest

import numpy as np

from .stadium_pack_checks import _sightline_volume, assess_stadium


def _report(glb_size, world_triangle, center, y_long):
    markings = (3408, 5295) if y_long else (5295, 3408)
    turf = (3790, 5720) if y_long else (5720, 3790)
    cx, cy, cz = center
    return {
        "center_on": "st081_pitch_0",
        "spec": {
            "file": "stadium.glb",
            "offset_cm": [-cx, -cy, -cz],
            "rotation_deg": [0, 0, 0],
            "scale": 1,
            "hide_default_stadium": True,
            "hide_default_pitch": False,
            "hide_default_goals": False,
            "reverse_tangents": True,
        },
        "glb_bytes": glb_size,
        "renderers": [
            {
                "mesh": name,
                "excluded": True,
                "triangles": 2,
                "source_world_bounds_ue_cm": [
                    [cx - hx, cy - hy, cz + z],
                    [cx + hx, cy + hy, cz + z],
                ],
            }
            for name, (hx, hy), z in [("st081_pitch_0", turf, 0), ("st081_pitch_1", markings, 0.83)]
        ] + [{
            "mesh": "shell",
            "excluded": False,
            "triangles": 1,
            "gltf_mesh_index": 0,
            "source_world_bounds_ue_cm": [list(map(min, zip(*world_triangle))), list(map(max, zip(*world_triangle)))],
        }],
    }


def _glb(ue_world_triangle, edit_doc=None):
    positions = [component / 100 for x, y, z in ue_world_triangle for component in (y, z, -x)]
    binary = struct.pack("<9f3I", *positions, 0, 1, 2)
    doc = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0}],
        "meshes": [{"name": "shell", "primitives": [{"attributes": {"POSITION": 0}, "indices": 1, "material": 0}]}],
        "materials": [{}],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3"},
            {"bufferView": 1, "componentType": 5125, "count": 3, "type": "SCALAR"},
        ],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": 36},
            {"buffer": 0, "byteOffset": 36, "byteLength": 12},
        ],
        "buffers": [{"byteLength": len(binary)}],
    }
    if edit_doc is not None:
        edit_doc(doc)
    metadata = json.dumps(doc).encode()
    metadata += b" " * (-len(metadata) % 4)
    header = struct.pack("<4sIII4s", b"glTF", 2, len(metadata) + len(binary) + 28, len(metadata), b"JSON")
    return header + metadata + struct.pack("<I4s", len(binary), b"BIN\0") + binary


class StadiumPackChecksTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "stadium.glb"

    def export(self, aligned_triangle, *, center=(0, 0, 0), y_long=False, edit_doc=None):
        cx, cy, cz = center
        source = [(y + cx, -x + cy, z + cz) if y_long else (x + cx, y + cy, z + cz)
                  for x, y, z in aligned_triangle]
        glb = _glb(source, edit_doc)
        self.path.write_bytes(glb)
        return _report(len(glb), source, center, y_long)

    def assess(self, aligned_triangle, *, center=(0, 0, 0), y_long=False):
        return assess_stadium(self.path, self.export(aligned_triangle, center=center, y_long=y_long))

    def test_quarter_turn_rotates_nonzero_root_offset(self):
        spec, evidence = self.assess(
            [(7100, -500, 500), (7100, 500, 500), (7100, 0, 1000)],
            center=(1200, -2300, 50), y_long=True,
        )
        self.assertEqual(spec["rotation_deg"], [0, 0, 90])
        self.assertEqual(spec["offset_cm"], [-2300, -1200, -50])
        self.assertTrue(spec["reverse_tangents"])
        self.assertEqual(evidence["pitch"]["source_long_axis"], "Y")
        self.assertNotIn("broadcast_distance_offset_cm", spec)

    def test_aabb_can_reach_the_pitch_without_triangle_overlap(self):
        spec, evidence = self.assess([(5100, 3700, 100), (5500, 3300, 100), (5500, 3700, 100)])
        self.assertEqual(evidence["pitch"]["overlap_candidate_meshes"], 1)
        self.assertNotIn("broadcast_height_offset_cm", spec)
        self.assertEqual(evidence["camera"]["candidate_attempts"][0]["status"], "clear")

    def test_near_coplanar_field_overlay_is_held(self):
        for height in (-0.1, 0, 0.1):
            with self.subTest(height=height), self.assertRaisesRegex(ValueError, "Unverified playable-field overlap: 'shell'"):
                self.assess([(0, 0, height), (500, 0, height), (0, 500, height)])

    def test_turf_hides_surfaces_below_the_coplanarity_band(self):
        buried = [(1464, 3337, -0.5), (1615, 3375, -0.5), (1500, 3395, -0.5)]
        spec, evidence = self.assess(buried)
        self.assertFalse(spec["hide_default_pitch"])
        self.assertEqual(evidence["pitch"]["overlap_triangles_checked"], 0)

        with self.assertRaisesRegex(ValueError, "Unverified playable-field overlap: 'shell'"):
            self.assess([*buried[:2], (1500, 3380, 0.1)])

    def test_nordsjaelland_like_obstacle_uses_the_verified_calibration(self):
        spec, evidence = self.assess([(0, -4312, 1415), (10, -4312, 1865), (-10, -4312, 1865)])
        attempts = evidence["camera"]["candidate_attempts"]
        self.assertEqual(attempts[0]["blocker"]["mesh"], "shell")
        self.assertEqual(attempts[-1]["status"], "clear")
        self.assertEqual(spec["broadcast_distance_offset_cm"], -1500)
        self.assertEqual(spec["broadcast_height_offset_cm"], 100)

    def test_near_touchline_barrier_is_held_if_no_preset_clears(self):
        with self.assertRaisesRegex(ValueError, r"No clear broadcast preset.*'shell'"):
            self.assess([(0, -3410, 100), (50, -3410, 500), (-50, -3410, 500)])

    def test_sightline_volume_contains_field_and_player_rays(self):
        targets = tuple(product((-5250, 5250), (-3400, 3400), (2, 250)))
        for distance, height in [(0, 0), (-1500, 100), (-2200, -1850), (3500, 2750)]:
            with self.subTest(distance=distance, height=height):
                planes = _sightline_volume(distance, height)
                eyes = product((-3600, 3600), (-6100 - distance, -4700 - distance), (2450 + height,))
                for origin, target in product(eyes, targets):
                    segment = np.linspace(origin, target, 11)
                    self.assertGreaterEqual(float((segment @ planes[:, :3].T + planes[:, 3]).min()), -1e-9)

    def test_high_entrance_near_a_goal_line_does_not_block_the_stock_camera(self):
        _, evidence = self.assess([(-5250, -3582, 1691), (-5166, -3554, 1695), (-5200, -3560, 1692)])
        self.assertEqual(len(evidence["camera"]["candidate_attempts"]), 1)
        self.assertEqual(evidence["camera"]["candidate_attempts"][0]["status"], "clear")

    def test_sightline_volume_tapers_the_near_corners(self):
        planes = _sightline_volume(0, 0)
        far_outside_x = np.array([-5230, -3550, 250])
        distances = planes[:, :3] @ far_outside_x + planes[:, 3]
        self.assertTrue((distances[:-2] >= 0).all())
        self.assertLess(float(distances.min()), 0)

    def test_mismatched_report_bounds_cannot_hide_serialized_geometry(self):
        report = self.export([(0, 0, 0), (500, 0, 0), (0, 500, 0)])
        active = report["renderers"][-1]
        active["source_world_bounds_ue_cm"] = [[point + 1e6 for point in corner]
                                               for corner in active["source_world_bounds_ue_cm"]]
        with self.assertRaisesRegex(ValueError, "world bounds disagree"):
            assess_stadium(self.path, report)

    def test_imported_spec_keeps_native_pitch_and_goals_and_hides_default_shell(self):
        report = self.export([(7100, -500, 500), (7100, 500, 500), (7100, 0, 1000)])
        for field, bad_value in (
            ("file", "unverified.glb"), ("hide_default_stadium", False), ("hide_default_pitch", 0),
            ("hide_default_goals", None), ("scale", True), ("scale", float("inf")),
        ):
            with self.subTest(field=field, bad_value=bad_value), self.assertRaises(ValueError):
                mutated = {**report, "spec": {**report["spec"], field: bad_value}}
                assess_stadium(self.path, mutated)

    def test_rotated_descendant_of_nonuniform_scale_cannot_diverge_in_ue(self):
        def add_parent(doc):
            doc["nodes"].append({"children": [0], "scale": [2, 1, 1]})
            doc["nodes"][0]["rotation"] = [0, 0, math.sqrt(0.5), math.sqrt(0.5)]
            doc["scenes"][0]["nodes"] = [1]

        report = self.export([(7100, -500, 500), (7100, 500, 500), (7100, 0, 1000)], edit_doc=add_parent)
        with self.assertRaisesRegex(ValueError, "UE FTransform scale composition"):
            assess_stadium(self.path, report)

    def test_coplanar_apron_is_recorded_for_visual_review(self):
        _spec, evidence = self.assess([(5500, 0, 0), (5900, 0, 0), (5500, 350, 0)])
        self.assertEqual(evidence["pitch"]["coplanar_native_apron"], [
            {"mesh": "shell", "projected_near_plane_triangle_area_m2": 7.0},
        ])

    def test_negative_indices_cannot_address_the_last_record(self):
        for index in ("scene", "node", "mesh", "position", "material"):
            def corrupt(doc):
                records = {
                    "scene": (doc, "scene"),
                    "node": (doc["scenes"][0]["nodes"], 0),
                    "mesh": (doc["nodes"][0], "mesh"),
                    "position": (doc["meshes"][0]["primitives"][0]["attributes"], "POSITION"),
                    "material": (doc["meshes"][0]["primitives"][0], "material"),
                }
                record, key = records[index]
                record[key] = -1

            with self.subTest(index=index), self.assertRaisesRegex(ValueError, "Invalid GLB .* index -1"):
                report = self.export([(7100, -500, 500), (7100, 500, 500), (7100, 0, 1000)], edit_doc=corrupt)
                assess_stadium(self.path, report)

    def test_declared_buffer_cannot_hide_binary_data(self):
        def shorten_buffer(doc):
            doc["buffers"][0]["byteLength"] -= 4

        report = self.export([(7100, -500, 500), (7100, 500, 500), (7100, 0, 1000)], edit_doc=shorten_buffer)
        with self.assertRaisesRegex(ValueError, "Declared GLB buffer length or padding"):
            assess_stadium(self.path, report)


if __name__ == "__main__":
    unittest.main()
