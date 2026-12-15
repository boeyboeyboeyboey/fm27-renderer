"""Tests for the scoreboard baker (stadium_boards) and the screen finder (stadium_screens)."""

from __future__ import annotations

import copy
import json
import math
import tempfile
import unittest
from pathlib import Path

import numpy as np

from fm27_to_ue5 import stadium_boards as boards
from fm27_to_ue5 import stadium_screens as screens

SPECS = sorted(p for p in boards.SPEC_DIR.rglob("*.json") if p.name not in boards.NOT_SPECS)


class SpecTests(unittest.TestCase):
    def test_every_tracked_spec_is_valid_and_has_a_screen(self):
        found = json.loads(boards.SCREENS_FILE.read_text(encoding="utf-8"))
        for path in SPECS:
            stadium_id = str(path.relative_to(boards.SPEC_DIR).with_suffix("")).replace("\\", "/")
            with self.subTest(stadium_id):
                boards.validate(boards.load_spec(stadium_id))
                self.assertIn(stadium_id, found)

    def test_every_home_club_has_a_name(self):
        for stadium_id, club_id in json.loads(boards.HOME_CLUBS_FILE.read_text(encoding="utf-8")).items():
            self.assertIn(str(club_id), boards.clubs(), stadium_id)

    def test_a_spec_without_the_away_score_is_rejected(self):
        spec = copy.deepcopy(boards.load_spec("8700726"))
        spec["normal"] = [layer for layer in spec["normal"] if "{AS}" not in layer.get("s", "")]
        with self.assertRaises(boards.SpecError):
            boards.validate(spec)


class BakeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        cls.doc = boards.bake(boards.load_spec("8700726"), cls.dir)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def render(self, hs, as_):
        values = {"HN": "Home", "AN": "Away", "HC": "HOM", "AC": "AWY", "HS": hs, "AS": as_, "MM": 7, "MM2": "07", "SS": "05", "ADD": "", "P": 1}
        return np.asarray(boards.composite(self.dir, "normal", values), dtype=int)

    def test_glyph_tables_cover_digits_and_both_letter_cases(self):
        for layer in self.doc["states"]["normal"]["dynamic"]:
            if layer["t"] != "text":
                continue
            codes = {row[0] for row in self.doc["glyph_sets"][layer["glyphs"]]}
            self.assertTrue(set(map(ord, "0123456789: ")) <= codes)
            if "{HN}" in layer["s"]:
                self.assertTrue(set(map(ord, "AZaz")) <= codes)

    def test_changing_the_score_only_changes_the_score_box(self):
        changed = np.abs(self.render(0, 0) - self.render(3, 0)).max(axis=2) > 8
        self.assertTrue(changed.any())
        box = next(layer["box"] for layer in self.doc["states"]["normal"]["dynamic"] if "{HS}" in layer.get("s", ""))
        ys, xs = np.nonzero(changed)
        self.assertGreaterEqual(xs.min(), box[0] - 2)
        self.assertLessEqual(xs.max(), box[0] + box[2] + 2)
        self.assertGreaterEqual(ys.min(), box[1] - 2)
        self.assertLessEqual(ys.max(), box[1] + box[3] + 2)


class ScreenTests(unittest.TestCase):
    def test_every_screen_is_sane_and_faces_the_pitch_or_hangs_over_it(self):
        for stadium_id, found in json.loads(boards.SCREENS_FILE.read_text(encoding="utf-8")).items():
            for s in found:
                with self.subTest(stadium_id):
                    self.assertAlmostEqual(math.dist((0, 0, 0), s["n"]), 1.0, delta=0.02)
                    self.assertLessEqual(s["w"] / s["h"], screens.MAX_ASPECT)
                    x, y = s["c"][0], s["c"][1]
                    if math.hypot(x, y) > 3000:  # not a cube above the centre circle
                        self.assertLess(x * s["n"][0] + y * s["n"][1], 0.0)


if __name__ == "__main__":
    unittest.main()
