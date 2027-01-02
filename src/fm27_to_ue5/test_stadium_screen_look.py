"""Tests for the search for unnamed screens (stadium_screen_look) on small made-up stadiums, and on Anfield's model."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from fm27_to_ue5 import stadium_boards as boards
from fm27_to_ue5 import stadium_screen_look as look
from fm27_to_ue5 import stadium_screens as screens

WALL, DARK, WHITE = (0.5, 0.45, 0.4), (0.02, 0.02, 0.02), (0.9, 0.9, 0.9)


class FakeGlb:
    """One mesh per upright rectangle (centre x, y, z, width, height, colour), all facing down the pitch and named alike."""

    def __init__(self, rectangles):
        self.points, self.doc = [], {"meshes": [], "materials": []}
        self.transforms, self.node_names = dict.fromkeys(range(len(rectangles))), {}
        for i, (x, y, z, w, h, colour) in enumerate(rectangles):
            self.points.append(np.array([[x, y - w / 2, z - h / 2], [x, y + w / 2, z - h / 2], [x, y + w / 2, z + h / 2], [x, y - w / 2, z + h / 2]]))
            self.doc["materials"].append({"name": "iron", "pbrMetallicRoughness": {"baseColorFactor": [*colour, 1.0]}})
            self.doc["meshes"].append({"name": "part", "primitives": [{"material": i, "attributes": {"POSITION": i}, "indices": -1}]})

    def _ue_transform(self, mesh_index, yaw, offset):
        return np.eye(3), np.zeros(3)

    def _accessor(self, index, kind, types, width):
        return np.array([0, 1, 2, 0, 2, 3]) if index == -1 else self.points[index]


def found(*rectangles):
    return look.unnamed_screens(FakeGlb(rectangles), np.eye(3), np.zeros(3))


class LookTests(unittest.TestCase):
    wall = (8000, 0, 1500, 15990, 3000, WALL)

    def test_pairs_become_groups(self):
        label = look.connected(6, np.array([4, 1, 2]), np.array([3, 2, 4]))
        self.assertEqual([0, 1, 1, 1, 1, 5], label.tolist())

    def test_dark_panel_in_front_of_a_wall_is_a_screen(self):
        screen, = found(self.wall, (7900, 300, 1500, 1000, 500, DARK))
        np.testing.assert_allclose(screen["c"], [7900, 300, 1500])
        self.assertAlmostEqual(1000, screen["w"])
        self.assertAlmostEqual(500, screen["h"])

    def test_white_panel_counts_only_without_a_dark_one(self):
        white = (7900, -1500, 1500, 1000, 500, WHITE)
        self.assertEqual(1, len(found(self.wall[:5] + (DARK,), white)))
        self.assertEqual([300], [s["c"][1] for s in found(self.wall, white, (7900, 300, 1500, 1000, 500, DARK))])

    def test_a_dark_wall_and_a_panel_lost_in_it_are_no_screens(self):
        dark_wall = self.wall[:5] + (DARK,)
        self.assertEqual([], found(dark_wall))
        self.assertEqual([], found(dark_wall, (7990, 300, 1500, 1000, 500, DARK)))

    def test_a_row_of_equal_windows_is_no_screen(self):
        self.assertEqual([], found(self.wall, *((7990, y, 1500, 500, 300, DARK) for y in range(-2400, 2401, 800))))

    def test_a_hidden_panel_is_no_screen(self):
        self.assertEqual([], found(self.wall, (7900, 300, 1500, 1000, 500, DARK), (7000, 300, 1400, 1500, 2000, WALL)))

    def test_a_side_wall_that_runs_past_the_eye_hides_what_is_behind_it(self):
        glb = FakeGlb([(0, 0, 0, 1, 1, WALL)])
        glb.points[0] = np.array([[-2000, 3000, 0], [9000, 3000, 0], [9000, 3000, 3000], [-2000, 3000, 3000]])
        scene = look.Scene(glb, np.eye(3), np.zeros(3))
        _, depth, own = scene.look(np.array([[7900.0, 5000.0, 1500.0], [7900.0, 2900.0, 1500.0]]))
        self.assertAlmostEqual(3000 / 5000 * 7900, depth[0], delta=1)
        self.assertGreater(depth[1], own[1])
        on_wall = np.array([[3600.0, 3000.0, z] for z in range(100, 3000, 100)])  # runs through all three pieces of the cut wall
        np.testing.assert_allclose(scene.look(look.EYE + (on_wall - look.EYE) * 1.5)[1], 3600, atol=1)

    def test_a_steep_look_up_is_blocked_too(self):
        scene = look.Scene(FakeGlb([(900, 0, 2700, 600, 400, WALL)]), np.eye(3), np.zeros(3))
        _, depth, _ = scene.look(np.array([[1000.0, 0.0, 2900.0]]))
        self.assertAlmostEqual(900, depth[0], delta=1)

    def test_a_picture_on_a_wall_that_runs_past_the_eye_stays_in_place(self):
        glb = FakeGlb([(0, 0, 0, 1, 1, (1, 1, 1))])
        glb.points[0] = np.array([[-2000, 3000, 0], [9000, 3000, 0], [9000, 3000, 3000], [-2000, 3000, 3000]])
        glb.points.append(np.array([[0, 0], [1, 0], [1, 1], [0, 1]]))
        glb.doc["meshes"][0]["primitives"][0]["attributes"]["TEXCOORD_0"] = 1
        scene = look.Scene(glb, np.eye(3), np.zeros(3))
        black_then_white = np.array([[[0, 0, 0, 255], [255, 255, 255, 255]]])  # the change is at x = 3500
        with mock.patch.object(scene, "image", return_value=black_then_white):
            on_wall = np.array([[3100.0, 3000.0, 1000.0], [3400.0, 3000.0, 1000.0], [3600.0, 3000.0, 1000.0], [4500.0, 3000.0, 1000.0]])
            colour, depth, _ = scene.look(look.EYE + (on_wall - look.EYE) * 1.5)
            np.testing.assert_allclose(depth, on_wall[:, 0], atol=1)
            self.assertEqual([False, False, True, True], (colour[:, 0] > 50).tolist())
            self.assertEqual((1, 4), scene.texels({}, np.array([[np.inf, 0.0]])).shape)


class PushTests(unittest.TestCase):
    """coverage is replaced by a list: what covers the screen at its place and after each push of PUSHES_CM."""

    def pushed(self, *covered):
        at = dict(zip(np.cumsum((0.0,) + screens.PUSHES_CM), covered, strict=True))

        def coverage(glb, yaw, offset, faces):
            for face in faces:
                face["covered"] = at[face.get("pushed", 0.0)]

        with mock.patch.object(screens, "coverage", coverage):
            face, = screens._move_clear(None, None, None, [{"c": np.zeros(3), "n": np.array([1.0, 0.0, 0.0])}])
        return face["c"][0], face["covered"]

    def test_a_small_gain_leaves_the_screen_on_its_wall(self):
        self.assertEqual((0.0, 0.2), self.pushed(0.2, 0.18, 0.16, 0.14, 0.11))

    def test_a_push_that_halves_the_cover_is_taken(self):
        self.assertEqual((37.0, 0.05), self.pushed(0.2, 0.15, 0.05, 0.05, 0.04))

    def test_a_push_that_saves_the_screen_is_taken(self):
        self.assertEqual((12.0, 0.22), self.pushed(0.4, 0.22, 0.2, 0.2, 0.2))

    def test_the_look_rule_runs_only_without_a_clear_named_screen(self):
        for covered, looked in ((0.1, 0), (0.6, 1)):
            face = {"c": np.zeros(3), "n": np.array([1.0, 0.0, 0.0]), "covered": covered}
            with tempfile.TemporaryDirectory() as folder, mock.patch.multiple(
                    screens, STADIUMS_DIR=Path(folder), checks=mock.DEFAULT, candidate_faces=mock.DEFAULT, unnamed_screens=mock.DEFAULT,
                    pick_screens=mock.Mock(side_effect=[[face], []]), _move_clear=lambda glb, yaw, offset, faces: faces) as fakes:
                fakes["checks"]._spec_transform.return_value = (None, None)
                (Path(folder) / "made_up").mkdir()
                (Path(folder) / "made_up" / "stadium.json").write_text("{}", encoding="utf-8")
                (Path(folder) / "made_up" / "stadium.glb").write_bytes(b"glb")
                screens.find_screens("made_up")
            self.assertEqual(looked, fakes["unnamed_screens"].call_count)

    def test_a_listed_board_seen_through_a_net_keeps_its_place(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.multiple(
                screens, STADIUMS_DIR=Path(folder), OVERRIDES_FILE=Path(folder) / "list.json", checks=mock.DEFAULT,
                _move_clear=lambda glb, yaw, offset, faces: [dict(f, covered=0.5) for f in faces]) as fakes:
            fakes["checks"]._spec_transform.return_value = (None, None)
            (Path(folder) / "made_up").mkdir()
            (Path(folder) / "made_up" / "stadium.json").write_text("{}", encoding="utf-8")
            (Path(folder) / "made_up" / "stadium.glb").write_bytes(b"glb")
            face = {"c": [6000, 0, 500], "n": [-1, 0, 0], "w": 560, "h": 320}
            (Path(folder) / "list.json").write_text(json.dumps({"made_up": [dict(face, seen_through=True), face]}), encoding="utf-8")
            kept, = screens.find_screens("made_up")
        self.assertEqual((0.0, [6000, 0, 500]), (kept["covered"], kept["c"].tolist()))


class AnfieldTests(unittest.TestCase):
    def test_table_has_both_faces_of_the_corner_board_and_no_exception_for_it(self):
        faces = json.loads(boards.SCREENS_FILE.read_text(encoding="utf-8"))["676"]
        self.assertEqual(2, len(faces))
        self.assertNotIn("676", json.loads(screens.OVERRIDES_FILE.read_text(encoding="utf-8")))

    @unittest.skipUnless((boards.STADIUMS_DIR / "676" / "stadium.glb").is_file(), "needs the converted stadium")
    def test_the_finder_gives_the_table(self):
        faces = json.loads(boards.SCREENS_FILE.read_text(encoding="utf-8"))["676"]
        for face, again in zip(faces, screens.find_screens("676"), strict=True):
            np.testing.assert_allclose(again["c"], face["c"], atol=0.1)
            np.testing.assert_allclose([again["w"], again["h"]], [face["w"], face["h"]], atol=0.1)


if __name__ == "__main__":
    unittest.main()
