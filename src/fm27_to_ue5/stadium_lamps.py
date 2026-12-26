"""Find the floodlights of each stadium by shape and write their places to stadiums/<id>/lamps.json, [x, y, z, size] in UE centimetres.

The packs have no marker for lamps and often no telling names. But lamps are small separate pieces, many alike, high up, next to each other and
in both halves of the ground (rows along one side only do exist). python -m src.fm27_to_ue5.stadium_lamps [ids], default: every stadium folder.
"""

from __future__ import annotations

import argparse
import json
import mmap
import re
from collections import defaultdict
from pathlib import Path

import numpy as np

try:
    from . import stadium_pack_checks as checks
except ImportError:     # run as a file from refresh_stadiums_phase3.py
    import stadium_pack_checks as checks

STADIUMS_DIR = Path(__file__).resolve().parents[2] / "stadiums"
LAMP = re.compile(r"lght|lamp|flood|light_?(fix|tow|tube)|lights?(_|\.|$)|spot|reflector|foco|lumin", re.I)
NOT_A_LAMP = re.compile(r"seat|audi|light_?gr|graylight|bluelight|light_color|color_light|crowd|flag|cam|speaker|glass|trans|street|tunnel|glas|veg_|tree|leaf|duct|conc|cncr|pllr", re.I)
LOWEST_CM = 1100.0
MAX_LAMPS = 900
# Every ground was looked at on 27 Dec 2026. Materials whose pieces hang like lamps and are none, by ground:
NOT_LAMPS = {
    "1031": ("metal_aluminum_color.001",),
    "2000516205": ("metal_aluminum_color.001",),
    "105305": ("Kd060",),
    "1205": ("st001_center3_cm012_iron007",),
    "156312": ("st001_center3_cm012_iron007",),
    "2000296805": ("st009_cncr311.001",),
    "838": ("MI_st086_iter002_St.001",),
}
# and grounds where only struts, windows or stairs were found:
NO_LAMPS = set((
    "102443 102452 102454 102455 102550 102554 102969 103143 1032 1042 104749 104750 1061 1064 1080 1185 1186 1191 1226 1241 1299 1300080 "
    "1300229 1300295 1300458 1300548 1300868 1301364 1301365 1301394 1301410 1301427 1315 1317 1351 136488 1427 1429 1439 1458 1464 16152805 "
    "1873 19047509 19342425 2000000718 2000002647 2000017707 2000218189 2000343318 2000345945 2000485807 2000517749 20033742 28007250 "
    "35014241 36036395 4002012 5100174 51008486 53136988 5410623 59094339 614 616 619 63010504 67089814 686786 687519 687597 691 70014610 "
    "70023833 70042979 70081852 70081853 70086091 70086181 70096158 701 715833 7200005 72003114 72018535 72018536 72021006 72047297 732 "
    "741564 741565 741568 745265 753 759 770 776297 7940028 798 7987178 811 82062817 837 880296 8832911 926 934952 948 978652 980 990 995 "
    "_test_sample"
).split())


def _pieces(points: np.ndarray, index: np.ndarray) -> np.ndarray:
    """The number of the connected piece each triangle belongs to. Corners within 2 mm count as one."""
    _, weld = np.unique(np.round(points * 5.0).astype(np.int64), axis=0, return_inverse=True)
    corner = weld.reshape(-1)[index]
    label = np.arange(corner.max() + 1)
    while True:     # every corner takes the smallest number of its triangle until nothing changes
        low = label[corner].min(1)
        new = label.copy()
        for k in range(3):
            np.minimum.at(new, corner[:, k], low)
        new = new[new]
        if (new == label).all():
            return label[corner[:, 0]]
        label = new


def small_parts(glb, yaw: np.ndarray, offset: np.ndarray) -> list[tuple]:
    """(material, triangles, area, centre, sorted size) of every separate piece of 15 cm to 6 m above LOWEST_CM."""
    parts = []
    for mesh_index in sorted(glb.transforms):
        basis, position = glb._ue_transform(mesh_index, yaw, offset)
        for prim in glb.doc["meshes"][mesh_index]["primitives"]:
            name = glb.doc["materials"][prim["material"]].get("name") or "" if "material" in prim else ""
            if NOT_A_LAMP.search(name):
                continue
            points = glb._accessor(prim["attributes"]["POSITION"], "VEC3", {5126: "<f4"}, 3) @ basis.T + position
            if points[:, 2].max() < LOWEST_CM:
                continue
            index = glb._accessor(prim["indices"], "SCALAR", {5121: "u1", 5123: "<u2", 5125: "<u4"}, 1).reshape(-1, 3).astype(np.int64)
            index = index[points[index][:, :, 2].min(1) > LOWEST_CM]
            if not len(index):
                continue
            piece = _pieces(points, index)
            order = np.argsort(piece, kind="stable")
            tri = points[index[order]]
            cuts = np.r_[0, np.flatnonzero(np.diff(piece[order])) + 1]
            low, high = np.minimum.reduceat(tri.min(1), cuts), np.maximum.reduceat(tri.max(1), cuts)
            area = np.add.reduceat(np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1) / 2, cuts)
            size, count = np.sort(high - low, axis=1), np.diff(np.r_[cuts, len(tri)])
            for k in np.flatnonzero((size[:, 2] > 15) & (size[:, 2] < 600) & (size[:, 1] > 12)):
                parts.append((name, int(count[k]), float(area[k]), (low[k] + high[k]) / 2, size[k]))
    return parts


def pick_groups(parts: list[tuple], wrong: tuple[str, ...] = (), loose: bool = False) -> list[tuple[float, str, np.ndarray, float]]:
    """(score, material, centres, size) of the groups of equal pieces that hang like lamps, best first. loose: also few, low or far apart."""
    top = max((p[3][2] for p in parts), default=0.0)
    alike = defaultdict(list)
    for p in parts:
        if p[0] in wrong:
            continue
        alike[(p[0], p[1], round(p[2] / 1000.0))].append(p)
    groups = []
    for (name, _, _), members in alike.items():
        centre, size = np.array([p[3] for p in members]), np.array([p[4] for p in members])
        named, n = bool(LAMP.search(name)), len(members)
        if n < (8 if named or loose else 16) or n > MAX_LAMPS:
            continue
        across, squat, height = np.median(size[:, 2]), np.median(size[:, 1] / size[:, 2]), np.median(centre[:, 2])
        if not 25 <= across <= (300 if named else 220) or squat < (0.3 if named else 0.55) or height < (0.35 if loose else 0.5) * top:
            continue
        gap = np.linalg.norm(centre[:, None] - centre[None], axis=2)
        gap[gap < 5] = 1e9
        near = np.median(gap.min(1))
        sides = min(abs((centre[:, 0] > 0).mean() - 0.5), abs((centre[:, 1] > 0).mean() - 0.5))
        if max(np.ptp(centre[:, 0]), np.ptp(centre[:, 1])) < 4000 or sides > (0.3 if loose else 0.2) or near > (2500 if loose else 1200):
            continue
        compact = np.median(size[:, 0] / size[:, 2]) > 0.4       # a lamp is as deep as it is wide, a strut is not
        groups.append((2.0 * named + np.log10(n) + (near < 300) + 0.5 * (height > 0.75 * top) + 0.6 * compact, name, centre, float(across)))
    return sorted(groups, key=lambda g: -g[0])


def find_lamps(folder: Path) -> tuple[list[list[float]], str]:
    stadium_id = folder.name
    if stadium_id in NO_LAMPS:
        return [], "none, looked at"
    yaw, offset = checks._spec_transform(json.loads((folder / "stadium.json").read_text(encoding="utf-8")))
    path = folder / "stadium.glb"
    with open(path, "rb") as handle, mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as data:
        parts, wrong = small_parts(checks._GlbGeometry(data, len(data), path), yaw, offset), NOT_LAMPS.get(stadium_id, ())
    groups = pick_groups(parts, wrong) or pick_groups(parts, wrong, loose=True)
    if not groups:
        return [], "none"
    # The best group, and the others as good that hang elsewhere. A housing, its glass and its bolt are three groups at one place.
    places, sizes = np.empty((0, 3)), []
    for score, name, centre, across in groups:
        if score < groups[0][0] - 1.0 or len(places) + len(centre) > MAX_LAMPS:
            continue
        # Nameless pieces count only at the height of the best group: at Tottenham (728) 56 roof struts above the lamps look just like them
        if len(places) and not LAMP.search(name) and not low - 200 < np.median(centre[:, 2]) < high + 200:
            continue
        if not len(places):
            low, high = np.percentile(centre[:, 2], (2, 98))
        for c in centre:
            if not len(places) or np.linalg.norm(places - c, axis=1).min() > max(60.0, 0.8 * across):
                places = np.vstack([places, c])
                sizes.append(across)
    return [[*(round(float(v), 1) for v in p), round(s, 1)] for p, s in zip(places, sizes)], f"{groups[0][1]} {groups[0][0]:.1f}, {len(groups)} groups"


def write_lamps(folder: Path) -> str:
    lamps, why = find_lamps(folder)
    (folder / "lamps.json").write_text(json.dumps({"lamps": lamps}), encoding="utf-8")
    return f"{len(lamps)} lamps ({why})"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("ids", nargs="*")
    parser.add_argument("--stadiums", type=Path, default=STADIUMS_DIR, help="folder with the stadiums")
    args = parser.parse_args()
    for stadium_id in args.ids or sorted(p.parent.name for p in args.stadiums.glob("*/stadium.glb")):
        print(f"{stadium_id}: {write_lamps(args.stadiums / stadium_id)}", flush=True)


if __name__ == "__main__":
    main()
