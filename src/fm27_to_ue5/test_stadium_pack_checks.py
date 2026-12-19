"""Regression checks for batch pitch alignment and camera clearance."""

from copy import deepcopy
import json
from itertools import product
import math
from pathlib import Path
import struct
import tempfile
import unittest

import numpy as np

from .stadium_pack_checks import (
    _field_spec,
    _sightline_volume,
    analyze_stadium_phase3,
    assess_stadium,
)
from .refresh_stadiums_phase3 import _apply_hints_to_spec, run_audit


def _report(glb_size, world_vertices, center, y_long, name):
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
            "mesh": name,
            "excluded": False,
            "triangles": len(world_vertices) // 3,
            "gltf_mesh_index": 0,
            "source_world_bounds_ue_cm": [list(map(min, zip(*world_vertices))), list(map(max, zip(*world_vertices)))],
        }],
    }


def _glb(ue_world_vertices, name, edit_doc=None):
    positions = [component / 100 for x, y, z in ue_world_vertices for component in (y, z, -x)]
    count = len(ue_world_vertices)
    vertex_bytes = 12 * count
    binary = struct.pack(f"<{len(positions)}f{count}I", *positions, *range(count))
    doc = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0}],
        "meshes": [{"name": name, "primitives": [{"attributes": {"POSITION": 0}, "indices": 1, "material": 0}]}],
        "materials": [{}],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": count, "type": "VEC3"},
            {"bufferView": 1, "componentType": 5125, "count": count, "type": "SCALAR"},
        ],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": vertex_bytes},
            {"buffer": 0, "byteOffset": vertex_bytes, "byteLength": 4 * count},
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

    def export(self, aligned_vertices, *, center=(0, 0, 0), y_long=False, name="shell", edit_doc=None):
        cx, cy, cz = center
        source = [(y + cx, -x + cy, z + cz) if y_long else (x + cx, y + cy, z + cz)
                  for x, y, z in aligned_vertices]
        glb = _glb(source, name, edit_doc)
        self.path.write_bytes(glb)
        return _report(len(glb), source, center, y_long, name)

    def assess(self, aligned_vertices, **kwargs):
        return assess_stadium(self.path, self.export(aligned_vertices, **kwargs))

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

    def test_large_flat_plane_only_clears_below_native_visual_turf(self):
        def sheet(z):
            a, b, c, d = [(-7500, -5400, z), (7500, -5400, z), (7500, 5400, z), (-7500, 5400, z)]
            return [a, b, c, a, c, d]

        _, evidence = self.assess(sheet(-0.15), name="97_43_mesh97")
        self.assertEqual(evidence["pitch"]["retained_geometry_exceptions"][0]["rule"], "subsurface_pitch_plane")
        for z in (-0.10, -0.055, 0):
            with self.subTest(z=z), self.assertRaisesRegex(ValueError, "Unverified playable-field overlap: 'Plane'"):
                self.assess(sheet(z), name="Plane")

    def test_flat_boundary_detail_no_higher_than_five_centimeters(self):
        def edge(z):
            return [(-300, -3450, z), (300, -3450, z), (0, -3320, z)]

        name = "161_0_mesh161"
        _, evidence = self.assess(edge(5), name=name)
        self.assertEqual(evidence["pitch"]["low_boundary_detail_meshes"], [name])
        self.assertEqual(evidence["camera"]["candidate_attempts"][0]["low_boundary_detail_meshes"], [name])

        for triangles in (
            edge(5.01),
            edge(2) + [(0, 0, 2), (50, 0, 2), (0, 50, 2)],
            [(-50, -3350, 0), (50, -3350, 5), (0, -3350, 2)],
        ):
            with self.subTest(triangles=triangles), self.assertRaisesRegex(ValueError, "Unverified playable-field overlap"):
                self.assess(triangles, name=name)

    def test_corner_flags_require_measured_corner_placement_and_compact_bounds(self):
        flags = ((-5230, -3370, 0), (-5230, -3370, 160), (-5255, -3380, 165))
        for name in ("MESH_va_flag001_c", "MESH_flag1"):
            with self.subTest(name=name):
                _, evidence = self.assess(flags, name=name)
                self.assertEqual(evidence["pitch"]["retained_geometry_exceptions"][0]["rule"], "corner_flag")
                midpoint_flags = [(x + 5230, y + 3370, z) for x, y, z in flags]
                with self.assertRaisesRegex(ValueError, "Unverified playable-field overlap"):
                    self.assess(midpoint_flags, name=name)
                too_wide = [*flags[:2], (-5310, -3380, 165)]
                with self.assertRaisesRegex(ValueError, "Unverified playable-field overlap"):
                    self.assess(too_wide, name=name)
                sideline_flags = [(-20, -3410, 2), (0, -3410, 150), (20, -3410, 150)]
                with self.assertRaisesRegex(ValueError, "No clear broadcast preset"):
                    self.assess(sideline_flags, name=name)

    def test_full_touchline_slab_is_held_after_cumulative_projected_overlap(self):
        def strip(inner_edge):
            a, b, c, d = [(-5250, -3400, 5), (5250, -3400, 5), (5250, inner_edge, 5), (-5250, inner_edge, 5)]
            return [a, b, c, a, c, d]

        self.assess(strip(-3385), name="thin_line")
        with self.assertRaisesRegex(ValueError, "Unverified playable-field overlap: 'slab'"):
            self.assess(strip(-3300), name="slab")

    def test_alternate_pitch_reference_requires_role_and_geometry(self):
        report = self.export([(7100, -500, 500), (7100, 500, 500), (7100, 0, 1000)])
        pitch, markings = report["renderers"][:2]
        pitch.update(mesh="st081_pitch_0.001", node="st081_pitch_0", pitch_role="grass", pitch_role_evidence="canonical_node")
        markings.update(mesh="st081_pitch_1.001", pitch_role="markings", pitch_role_evidence="material",
                        source_pitch_textures=["line_alp"])
        reference = {"mode": "source_meshes", "anchor_mesh": pitch["mesh"], "markings_mesh": markings["mesh"]}
        report["pitch_reference"] = reference
        _, evidence = assess_stadium(self.path, report)
        self.assertEqual(evidence["pitch"]["pitch_reference"], reference)

        for index, key, value, message in (
            (0, "node", "stadium_shell", "Unverified grass role"),
            (1, "source_pitch_textures", ["FootballField_albedo"], "Unverified markings role"),
            (1, "excluded", False, "Expected one nonempty excluded"),
            (1, "source_world_bounds_ue_cm", [[-1500, -1500, 1], [1500, 1500, 2]], "Unverified source pitch dimensions"),
        ):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, message):
                mutated = deepcopy(report)
                mutated["renderers"][index][key] = value
                assess_stadium(self.path, mutated)

    def test_centered_shell_requires_one_positioned_flag_per_corner(self):
        report = self.export([(7100, -500, 500), (7100, 500, 500), (7100, 0, 1000)])
        report["pitch_reference"] = {"mode": "centered_corner_flags"}
        report["renderers"] = report["renderers"][2:]
        for index, (x, y) in enumerate(product((-5250, 5250), (-3400, 3400)), start=1):
            report["renderers"].append({
                "mesh": f"mesh_va_FLAG{index}", "excluded": False, "triangles": 1,
                "source_world_bounds_ue_cm": [[x - 10, y - 10, 0], [x + 10, y + 10, 165]],
            })
        _, _, evidence = _field_spec(report)
        self.assertEqual(evidence["pitch_reference"], {"mode": "centered_corner_flags"})

        mutated = deepcopy(report)
        mutated["spec"]["offset_cm"] = [0, 0, 1]
        with self.assertRaisesRegex(ValueError, "zero stadium root offset and rotation"):
            _field_spec(mutated)

        mutated = deepcopy(report)
        mutated["renderers"][0]["node"] = "st081_pitch_1"
        with self.assertRaisesRegex(ValueError, "shell without source pitch and markings"):
            _field_spec(mutated)

        for bounds in ([[0, 0, 0], [20, 20, 165]], [[5240, 3390, -8.5], [5260, 3410, 8.5]]):
            with self.subTest(bounds=bounds), self.assertRaisesRegex(ValueError, "one verified ground-level flag"):
                mutated = deepcopy(report)
                mutated["renderers"][-1]["source_world_bounds_ue_cm"] = bounds
                _field_spec(mutated)

    def test_lowered_duplicate_turf_requires_coverage_material_and_near_native_bounds(self):
        a, b, c, d = [(-7516, -5299, -0.5), (7516, -5299, -0.5), (7516, 5521, -0.5), (-7516, 5521, -0.5)]
        report = self.export([a, b, c, a, c, d], name="Plane")
        report["renderers"][-1].update({
            "pitch_role": "duplicate_turf", "turf_lowering_cm": -0.4,
            "pitch_role_evidence": "turf_material", "source_turf_materials": ["st059_turf001"],
            "covers_playable_pitch": True, "source_world_bounds_ue_cm": [[-7516, -5299, -0.10], [7516, 5521, -0.10]],
        })
        _, evidence = assess_stadium(self.path, report)
        self.assertEqual(evidence["pitch"]["retained_geometry_exceptions"][0]["rule"], "lowered_duplicate_pitch_plane")
        self.assertEqual(evidence["pitch"]["excluded_extra_turf_layers"], [])
        for key, value in (
            ("covers_playable_pitch", False),
            ("source_turf_materials", ["stadium_concrete"]),
            ("source_world_bounds_ue_cm", [[-7516, -3200, -0.10], [7516, 5521, -0.10]]),
            ("source_world_bounds_ue_cm", [[-7516, -5299, -0.10], [7516, 5800, -0.10]]),
            ("source_world_bounds_ue_cm", [[-7516, -5299, -0.10], [7516, 5521, 0.2]]),
            ("turf_lowering_cm", -4),
        ):
            with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, "Unverified lowering"):
                mutated = deepcopy(report)
                mutated["renderers"][-1][key] = value
                assess_stadium(self.path, mutated)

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

    def test_under_roof_negative_height_preset_clears_near_roof(self):
        # A near-side roof canopy at y=-3600, z=2000..4000 blocks positive heights and clears under-roof.
        spec, evidence = self.assess([(-1000, -3600, 2000), (1000, -3600, 2000), (0, -3600, 4000)])
        self.assertEqual(evidence["camera"]["candidate_attempts"][-1]["status"], "clear")
        self.assertLess(spec.get("broadcast_height_offset_cm", 0), 0)

    def test_best_effort_camera_fallback_succeeds_when_enabled(self):
        report = self.export([(0, -3410, 100), (50, -3410, 500), (-50, -3410, 500)])
        spec, evidence = assess_stadium(self.path, report, allow_best_effort_camera=True)
        self.assertEqual(evidence["camera"]["clearance"], "best_effort_minimum_obstruction")
        self.assertIn("broadcast_height_offset_cm", spec)

    def test_phase3_low_south_roof_emits_custom_min_z_hint(self):
        # Low South stand roof slab at Y=-4400..-3600, Z=800 (below default 1150 cm cutaway).
        tris = [
            (-2000, -4400, 800), (2000, -4400, 800), (2000, -3600, 800),
            (-2000, -4400, 800), (2000, -3600, 800), (-2000, -3600, 800),
        ]
        report = self.export(tris, name="south_roof")
        hints, p3 = analyze_stadium_phase3(self.path, report["spec"])
        self.assertNotIn("roof_cutaway_y_cm", hints)
        self.assertIn("roof_cutaway_min_z_cm", hints)
        self.assertLess(hints["roof_cutaway_min_z_cm"], 1150.0)
        self.assertGreaterEqual(hints["roof_cutaway_min_z_cm"], 500.0)
        self.assertTrue(p3["uses_custom_roof_cutaway"])
        self.assertGreater(p3["south_low_roof_area_m2"], 10.0)

    def test_phase3_closed_dome_and_west_end_roof_do_not_trigger_south_overhang(self):
        # High closed dome roof at Z=3200 (> camera frustum upper ray) should NOT trigger overhang.
        dome = [
            (-3000, -3000, 3200), (3000, -3000, 3200), (3000, -1800, 3200),
            (-3000, -3000, 3200), (3000, -1800, 3200), (-3000, -1800, 3200),
        ]
        report = self.export(dome, name="dome_roof")
        hints, p3 = analyze_stadium_phase3(self.path, report["spec"])
        self.assertEqual(hints, {})
        self.assertFalse(p3["uses_custom_roof_cutaway"])

        # West end-stand shed roof behind the West goal line (X=-6400..-5600) must NOT trigger South Y cut.
        west_shed = [
            (-6400, -3000, 900), (-5600, -3000, 900), (-5600, 500, 900),
            (-6400, -3000, 900), (-5600, 500, 900), (-6400, 500, 900),
        ]
        report2 = self.export(west_shed, name="west_shed_roof")
        hints2, _p3_2 = analyze_stadium_phase3(self.path, report2["spec"])
        self.assertEqual(hints2, {})

    def test_pitch_day_shade_follows_the_sun_and_is_only_written_when_it_matters(self):
        def slab(x0, x1, y0, y1, z):
            return [(x0, y0, z), (x1, y0, z), (x1, y1, z), (x0, y0, z), (x1, y1, z), (x0, y1, z)]

        # The Day Clear sun throws the shadow of a slab at 3000 cm 2457 cm east and 1535 cm north.
        dx, dy = 2457, 1535
        covered = slab(-5250 - dx, 5250 - dx, -3400 - dy, 1700 - dy, 3000)  # shades y from -3400 to 1700: 51 of 68 m
        report = self.export(covered, name="dome_roof")
        hints, p3 = analyze_stadium_phase3(self.path, report["spec"])
        self.assertAlmostEqual(p3["pitch_day_shade"], 0.75, delta=0.02)
        self.assertAlmostEqual(hints["pitch_day_shade"], 0.75, delta=0.02)
        self.assertFalse(p3["uses_custom_roof_cutaway"])

        half = slab(-5250 - dx, 0 - dx, -3400 - dy, 3400 - dy, 3000)  # shades the west half
        report = self.export(half, name="dome_roof")
        hints, p3 = analyze_stadium_phase3(self.path, report["spec"])
        self.assertAlmostEqual(p3["pitch_day_shade"], 0.5, delta=0.02)
        self.assertNotIn("pitch_day_shade", hints)

        # One roof triangle far larger than the pitch still covers every cell.
        report = self.export([(-90000, -60000, 3000), (90000, -60000, 3000), (0, 90000, 3000)], name="dome_roof")
        hints, p3 = analyze_stadium_phase3(self.path, report["spec"])
        self.assertEqual(p3["pitch_day_shade"], 1.0)

        # A refresh drops a hint that no longer applies.
        spec, changed = _apply_hints_to_spec({"pitch_day_shade": 0.8}, {})
        self.assertEqual((spec, changed), ({}, True))

    def test_closed_roof_and_indoor_lighting_come_from_the_open_sky(self):
        def quad(a, b, c, d):
            return [a, b, c, a, c, d]

        def hall(roof_x):  # a box 180 x 140 m and 45 m high; the roof spans x from -9000 to roof_x
            x, y, z = 9000, 7000, 4500
            return (quad((-x, -y, z), (roof_x, -y, z), (roof_x, y, z), (-x, y, z))
                    + quad((-x, -y, 0), (x, -y, 0), (x, -y, z), (-x, -y, z)) + quad((-x, y, 0), (x, y, 0), (x, y, z), (-x, y, z))
                    + quad((-x, -y, 0), (-x, y, 0), (-x, y, z), (-x, -y, z)) + quad((x, -y, 0), (x, y, 0), (x, y, z), (x, -y, z)))

        def glass(doc):
            doc["materials"][0]["alphaMode"] = "BLEND"

        def measure(vertices, **kwargs):
            return analyze_stadium_phase3(self.path, self.export(vertices, name="hall", **kwargs)["spec"])

        hints, p3 = measure(hall(9000))
        self.assertLess(p3["pitch_open_sky_or_glass"], 0.01)
        self.assertEqual((hints["roof_closed"], hints["indoor_lighting"]), (True, True))

        # The same hall in glass keeps rain out but lets the day in.
        hints, p3 = measure(hall(9000), edit_doc=glass)
        self.assertLess(p3["pitch_open_sky"], 0.01)
        self.assertGreater(p3["pitch_open_sky_or_glass"], 0.99)
        self.assertTrue(hints["roof_closed"])
        self.assertNotIn("indoor_lighting", hints)

        # Half a roof is open: the open half of the view holds most of half the sky light.
        hints, p3 = measure(hall(0))
        self.assertAlmostEqual(p3["pitch_open_sky"], 0.40, delta=0.05)
        self.assertNotIn("roof_closed", hints)

        # Roof cables 20 cm wide, 4 m apart, hide only their own width.
        cables = [v for y in range(-9000, 9000, 400) for v in quad((-9000, y, 4500), (9000, y, 4500), (9000, y + 20, 4500), (-9000, y + 20, 4500))]
        hints, p3 = measure(cables)
        self.assertGreater(p3["pitch_open_sky"], 0.85)
        self.assertNotIn("roof_closed", hints)

    def test_phase3_deep_south_overhang_over_pitch_emits_custom_y_hint(self):
        # Cantilevered South roof overhanging playing pitch at Y=-3200..-2400, Z=1600.
        overhang = [
            (-2500, -3200, 1600), (2500, -3200, 1600), (2500, -2400, 1600),
            (-2500, -3200, 1600), (2500, -2400, 1600), (-2500, -2400, 1600),
        ]
        report = self.export(overhang, name="south_overhang")
        hints, p3 = analyze_stadium_phase3(self.path, report["spec"])
        self.assertIn("roof_cutaway_y_cm", hints)
        self.assertGreater(hints["roof_cutaway_y_cm"], -3350.0)
        self.assertLessEqual(hints["roof_cutaway_y_cm"], -1400.0)
        self.assertGreater(p3["south_overhang_area_m2"], 10.0)

    def test_phase3_sloped_and_vertical_ribbon_c_sections_measure_seats(self):
        # Sloped C_front1_C1-HardcoreHome seating deck on North stand (Y=4500..5500, Z=200..800)
        sloped = [
            (-4000, 4500, 200), (4000, 4500, 200), (4000, 5500, 800),
            (-4000, 4500, 200), (4000, 5500, 800), (-4000, 5500, 800),
        ]
        report = self.export(sloped, name="C_front1_C1-HardcoreHome")
        _hints, p3 = analyze_stadium_phase3(self.path, report["spec"])
        self.assertEqual(p3["seat_mode"], "c_section")
        self.assertTrue(p3["seat_coverage_ok"])
        self.assertGreater(p3["estimated_spectators"], 1000)

        # Pure vertical PES crowd ribbon quad (abs(nz) == 0, like 450553 / 70061165)
        vertical_rows = []
        for row in range(6):
            y = 4500 + row * 95
            z0 = 100 + row * 45
            z1 = z0 + 70
            vertical_rows.extend([
                (-4000, y, z0), (4000, y, z0), (4000, y, z1),
                (-4000, y, z0), (4000, y, z1), (-4000, y, z1),
            ])
        report2 = self.export(vertical_rows, name="C_front1_C1-HardcoreHome")
        _hints2, p3_2 = analyze_stadium_phase3(self.path, report2["spec"])
        self.assertEqual(p3_2["seat_mode"], "c_section_vertical_ribbon")
        self.assertTrue(p3_2["seat_coverage_ok"])
        self.assertGreater(p3_2["estimated_spectators"], 500)

    def test_phase3_outlier_bounds_vs_mountain_backdrop(self):
        # 10 km mountain backdrop (1,000,000 cm) passes the 20 km threshold.
        mountain = [(900000, 900000, 500), (950000, 900000, 500), (925000, 950000, 2000)]
        report_ok = self.export(mountain, name="cm041_mntn001_0")
        _h1, p3_ok = analyze_stadium_phase3(self.path, report_ok["spec"])
        self.assertTrue(p3_ok["bounds_ok"])

        # 1,000 km stray mesh (like 838's 1e9 m artifact) is flagged as an outlier.
        stray = [(1e8, 0, 100), (1e8 + 100, 0, 100), (1e8, 100, 200)]
        report_bad = self.export(stray, name="st009_sc2020_front_others_7")
        _h2, p3_bad = analyze_stadium_phase3(self.path, report_bad["spec"])
        self.assertFalse(p3_bad["bounds_ok"])
        self.assertEqual(len(p3_bad["outlier_bounds_meshes"]), 1)

    def test_phase3_refresh_cli_writes_and_updates_hints_atomically(self):
        tris = [
            (-2000, -4400, 800), (2000, -4400, 800), (2000, -3600, 800),
            (-2000, -4400, 800), (2000, -3600, 800), (-2000, -3600, 800),
        ]
        report = self.export(tris, name="south_roof")
        json_path = self.path.parent / "stadium.json"
        json_path.write_text(json.dumps(report["spec"], indent=2) + "\n", encoding="utf-8")

        dry = run_audit([self.path.parent], root_for_rel=self.path.parent.parent, write_hints=False)
        self.assertEqual(dry["summary"]["specs_changed_count"], 1)
        self.assertEqual(dry["summary"]["specs_written_count"], 0)
        self.assertNotIn("roof_cutaway_min_z_cm", json.loads(json_path.read_text(encoding="utf-8")))

        written = run_audit([self.path.parent], root_for_rel=self.path.parent.parent, write_hints=True)
        self.assertEqual(written["summary"]["specs_written_count"], 1)
        saved = json.loads(json_path.read_text(encoding="utf-8"))
        self.assertIn("roof_cutaway_min_z_cm", saved)
        self.assertLess(saved["roof_cutaway_min_z_cm"], 1150.0)

        # Re-running is idempotent (0 further writes)
        second = run_audit([self.path.parent], root_for_rel=self.path.parent.parent, write_hints=True)
        self.assertEqual(second["summary"]["specs_changed_count"], 0)
        self.assertEqual(second["summary"]["specs_written_count"], 0)

    def test_phase3_fallback_stand_requires_pitch_facing_slope(self):
        # Back-facing slope on North stand (tilted away from pitch: Z drops as Y increases -> HorizN points +Y away from pitch)
        back_facing = [
            (-3000, 4500, 900), (3000, 4500, 900), (3000, 5500, 300),
            (-3000, 4500, 900), (3000, 5500, 300), (-3000, 5500, 300),
        ]
        rep_back = self.export(back_facing, name="north_rear_slope")
        _h1, p3_back = analyze_stadium_phase3(self.path, rep_back["spec"])
        self.assertEqual(p3_back["seat_mode"], "fallback_stand")
        self.assertEqual(p3_back["usable_seat_area_m2"], 0.0)
        self.assertFalse(p3_back["seat_coverage_ok"])

        # Pitch-facing slope on North stand (Z rises as Y increases -> HorizN points -Y toward pitch)
        pitch_facing = [
            (-3000, 4500, 300), (3000, 4500, 300), (3000, 5500, 900),
            (-3000, 4500, 300), (3000, 5500, 900), (-3000, 5500, 900),
        ]
        rep_front = self.export(pitch_facing, name="north_tier_seating")
        _h2, p3_front = analyze_stadium_phase3(self.path, rep_front["spec"])
        self.assertEqual(p3_front["seat_mode"], "fallback_stand")
        self.assertGreater(p3_front["usable_seat_area_m2"], 50.0)
        self.assertGreater(p3_front["estimated_spectators"], 100)

    def test_phase3_assess_stadium_recomputes_cutaway_post_quarter_turn(self):
        # Pre-rotation mesh sits on +X (East), which after +90 deg Z quarter-turn lands on +Y (North),
        # so any stale pre-rotation roof_cutaway_* hint must be popped cleanly post-rotation.
        report = self.export([(7100, -500, 500), (7100, 500, 500), (7100, 0, 1000)], y_long=True)
        report["spec"]["roof_cutaway_y_cm"] = -1800.0
        report["spec"]["roof_cutaway_min_z_cm"] = 650.0
        spec, evidence = assess_stadium(self.path, report)
        self.assertEqual(spec["rotation_deg"], [0, 0, 90])
        self.assertNotIn("roof_cutaway_y_cm", spec)
        self.assertNotIn("roof_cutaway_min_z_cm", spec)
        self.assertFalse(evidence["phase3"]["uses_custom_roof_cutaway"])


if __name__ == "__main__":
    unittest.main()
