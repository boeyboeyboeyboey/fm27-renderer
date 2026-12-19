"""The bridge picks faces by name and count (FM27FaceLooks.h); own_faces.py makes them. A mismatch gives plastic heads."""

import re
import unittest

import numpy as np

import own_faces

HEADER = (own_faces.ROOT / "ue5/FM27Gate2/Plugins/FM27LiveBridge/Source/FM27LiveBridge/Private/FM27FaceLooks.h")


class OwnFaces(unittest.TestCase):
    def test_bridge_table_matches(self):
        table = re.findall(r'\{ TEXT\("(\w+)"\), (\d+)u \}', HEADER.read_text(encoding="utf-8"))
        self.assertEqual({name: int(count) for name, count in table}, {g: len(p) for g, p in own_faces.GROUPS.items()})

    def test_no_person_twice(self):
        people = [person for group in own_faces.GROUPS.values() for person in group]
        self.assertEqual(len(people), len(set(people)))

    def test_even_out_keeps_pores(self):
        n = 512
        u = np.arange(n) / (n - 1.0)
        patch = 1.0 + 0.3 * np.sin(2 * np.pi * u)          # one wide light and one wide dark patch
        grain = 1.0 + 0.1 * (np.indices((n, n)).sum(0) % 2)  # pixel-sized detail
        before = (0.1 * patch[None, :] * grain)[..., None] * np.array([1.0, 0.5, 0.3])
        after = own_faces.even_out(before)
        wide = lambda a: np.ptp(a[:64, ::2, 0].mean(0)) / a[:64, ::2, 0].mean()
        self.assertLess(wide(after), 0.5 * wide(before))
        fine = lambda a: (a[10, 200:300:2, 0] / a[10, 201:301:2, 0]).mean()
        self.assertAlmostEqual(fine(after), fine(before), delta=0.01)


if __name__ == "__main__":
    unittest.main()
