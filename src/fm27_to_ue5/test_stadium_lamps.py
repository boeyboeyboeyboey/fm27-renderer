"""Tests for the floodlight finder (stadium_lamps)."""

from __future__ import annotations

import unittest

import numpy as np

from fm27_to_ue5 import stadium_lamps as lamps


def part(name: str, x: float, y: float, z: float, size=(40.0, 70.0, 80.0), triangles: int = 60) -> tuple:
    return name, triangles, 9000.0, np.array([x, y, z]), np.array(size)


def row(name: str, z: float, **shape) -> list[tuple]:
    """20 pieces 2.5 m apart along both long sides"""
    return [part(name, x, y, z, **shape) for y in (-6000.0, 6000.0) for x in np.arange(-2375.0, 2400.0, 250.0)]


class LampTests(unittest.TestCase):
    def test_two_loose_boxes_are_two_pieces(self):
        box = np.array([[0, 0, 0], [50, 0, 0], [0, 50, 0], [0, 0, 50]], float)
        points = np.vstack([box, box + 300.0, box[:1]])        # the first corner twice, as at a seam of the texture
        index = np.array([[0, 1, 2], [8, 2, 3], [4, 5, 6], [4, 6, 7]])
        piece = lamps._pieces(points, index)
        self.assertEqual(piece[0], piece[1])
        self.assertEqual(piece[2], piece[3])
        self.assertNotEqual(piece[0], piece[2])

    def test_lamps_in_rows_on_both_sides_are_found(self):
        groups = lamps.pick_groups(row("Export24", 3600.0))
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0][2]), 40)
        self.assertEqual(groups[0][3], 80.0)

    def test_struts_one_corner_and_low_pieces_are_not(self):
        self.assertEqual(lamps.pick_groups(row("steel", 3600.0, size=(10.0, 12.0, 300.0))), [])
        self.assertEqual(lamps.pick_groups([p for p in row("box", 3600.0) if p[3][0] > 0 and p[3][1] > 0]), [])
        self.assertEqual(lamps.pick_groups(row("box", 1200.0) + [part("roof", 0.0, 0.0, 4000.0)]), [])

    def test_a_name_wins_and_a_wrong_material_is_left_out(self):
        parts = row("steel", 3600.0) + row("lamp.001", 3500.0)
        self.assertEqual(lamps.pick_groups(parts)[0][1], "lamp.001")
        self.assertEqual([g[1] for g in lamps.pick_groups(parts, wrong=("lamp.001",))], ["steel"])


if __name__ == "__main__":
    unittest.main()
