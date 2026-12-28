"""Supporters' flags: writes what Unreal needs into the out folder (default assets/generated/crowd_flags of the renderer).
T_CrowdFlags_Moves.png: 16 bits, one column per corner of the flag, one row per picture of its movement. T_CrowdFlags_Normals.png: the way each faces.
T_CrowdHolders_Moves.png, _Normals.png: the people of bake_crowd_people.py while they hold a pole, laid out like T_CrowdPeople_Moves.
crowd_flags.json: the mesh in two versions, both tables of clips, sizes.

    python bake_crowd_flags.py [out folder]

The cloth takes a minute to calculate (crowd_flag_moves.py) and is kept in cloth.pkl as long as that file does not change."""
import hashlib
import json
import pickle
import sys
from multiprocessing import Pool
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bake_crowd_people as people
import crowd_flag_moves as flags

OUT = Path("E:/Projects/fm27-renderer/assets/generated/crowd_flags")
RANGE = 1300.0      # places are stored as +/- half of this, in centimetres
SIDES = 6           # corners of the pole's cross-section
WIDTH = 448


def pole(grip, way, size):
    """Corners of the pole (bottom ring, top ring, tip) and the way they face."""
    S = flags.SIZES[size]
    u = np.cross(way, [0, -1.0, 0])
    u /= np.linalg.norm(u)
    v = np.cross(way, u)
    turn = np.arange(SIDES) * 2 * np.pi / SIDES
    ring = np.cos(turn)[:, None] * u + np.sin(turn)[:, None] * v
    low, high = grip - way * S["below"], grip + way * S["above"]
    return np.concatenate([low + ring * S["thick"], high + ring * S["thick"], [high + way * S["thick"]]]), np.concatenate([ring, ring, [way]])


def net(step_along, step_down, sides):
    """Triangles of one version: every so many corners of the finest one are left out. Seen from outside a pole's corners go clockwise."""
    A, D = flags.ALONG, flags.DOWN
    number = lambda i, j: i * D + j
    triangles = []
    for i in range(0, A - 1, step_along):
        for j in range(0, D - 1, step_down):
            a, b, c, d = number(i, j), number(i + step_along, j), number(i + step_along, j + step_down), number(i, j + step_down)
            # the diagonal changes its way from field to field, or all folds would lean to one side
            triangles += [[a, b, c], [a, c, d]] if (i // step_along + j // step_down) % 2 else [[a, b, d], [b, c, d]]
    first = A * D
    around = list(range(0, SIDES, SIDES // sides))
    for k, p in enumerate(around):
        q = around[(k + 1) % len(around)]
        triangles += [[first + p, first + q, first + SIDES + p], [first + q, first + SIDES + q, first + SIDES + p], [first + SIDES + p, first + SIDES + q, first + 2 * SIDES]]
    return triangles


def hollows(points, faces):
    """How hollow the cloth is around each corner, seen from the side it faces: 1 deep in a fold, -1 on a ridge. For the shade inside folds."""
    g = points.reshape(flags.ALONG, flags.DOWN, 3)
    wide = np.pad(g, ((2, 2), (2, 2), (0, 0)), mode="reflect", reflect_type="odd")
    out = np.zeros(g.shape[:2])
    n = faces.reshape(g.shape)
    for one, two in ((wide[4:, 2:-2], wide[:-4, 2:-2]), (wide[2:-2, 4:], wide[2:-2, :-4])):
        apart = (np.linalg.norm(one - g, axis=-1) + np.linalg.norm(two - g, axis=-1)) / 2
        out += (((one + two) / 2 - g) * n).sum(-1) / (apart + 1e-6)
    return out.reshape(-1).clip(-1, 1)


def cloth_of_all():
    key = hashlib.md5(Path(flags.__file__).read_bytes()).hexdigest()
    store = OUT / "cloth.pkl"
    if store.exists():
        kept = pickle.loads(store.read_bytes())
        if kept["key"] == key:
            return kept["cloth"]
    with Pool(6) as pool:
        cloth = pool.map(flags.fly, flags.CLIPS, chunksize=1)
    store.write_bytes(pickle.dumps(dict(key=key, cloth=cloth)))
    return cloth


def main():
    global OUT
    OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else OUT
    OUT.mkdir(parents=True, exist_ok=True)
    table, places, facing, hollow = [], [], [], []
    for clip, pictures in zip(flags.CLIPS, cloth_of_all()):
        table.append(dict(name=clip[0], size=clip[1], first=len(places), pictures=len(pictures), seconds=clip[3], rounds=clip[4], still=clip[7]))
        for points, faces, grip, way in pictures:
            pole_points, pole_faces = pole(grip, way, clip[1])
            lift = [0, 0, flags.ON_SEAT if clip[1] == "large" else 0.0]
            places.append(people.to_unreal(np.concatenate([points, pole_points]) + lift) * 100)
            facing.append(people.to_unreal(np.concatenate([faces, pole_faces])))
            hollow.append(np.concatenate([hollows(points, faces), np.zeros(len(pole_points))]))
    places, facing = np.array(places), np.array(facing)
    rest = places[0].copy()
    count = places.shape[1]
    moves = np.zeros((len(places), WIDTH, 4))
    normals = np.zeros((len(places), WIDTH, 4))        # the fourth number: how hollow the cloth is there
    moves[:, :count, :3] = (places - rest) / RANGE + 0.5
    moves[..., 3] = 1
    normals[:, :count, :3] = facing
    normals[:, :count, 3] = hollow
    print("rows", len(places), "columns", count, "largest move", round(np.abs(places - rest).max(), 1), "cm of", RANGE / 2)
    if np.abs(places - rest).max() > RANGE / 2:
        sys.exit("RANGE is too small")
    people.write_png16(str(OUT / "T_CrowdFlags_Moves.png"), (moves.clip(0, 1) * 65535 + 0.5).astype(np.uint16))
    Image.fromarray(((normals * 0.5 + 0.5).clip(0, 1) * 255 + 0.5).astype(np.uint8)).save(OUT / "T_CrowdFlags_Normals.png")

    moments = [flags.person(None, clip) for clip in flags.CLIPS]

    def holders(moves_of_all):
        moments[:] = [flags.person(moves_of_all, clip) for clip in flags.CLIPS]
        return {f"hold {clip[0]}": [(clip[5], clip[3], moment)] for clip, moment in zip(flags.CLIPS, moments)}

    held = people.bake(out_folder=str(OUT), name="CrowdHolders", more=holders)
    known = json.loads((Path(people.DEFAULT_OUT) / "crowd_people.json").read_text())
    for a, b in zip(held["meshes"], known["meshes"]):
        for x, y in zip(a["lods"], b["lods"]):
            if (x["band"], x["column"], x["count"]) != (y["band"], y["column"], y["count"]) or np.abs(np.array(x["rest"]) - np.array(y["rest"])).max() > 0.01:
                sys.exit(f"{a['name']}: the people have changed, run bake_crowd_people.py and build_crowd_people.py first")
    print("hands beside the pole, at most, in cm:", {clip[0]: round(moment.miss * 100, 1) for clip, moment in zip(flags.CLIPS, moments)})
    low, high = places.min((0, 1)), places.max((0, 1))
    json.dump(dict(width=WIDTH, height=len(places), range=RANGE, clips=table, count=count, rest=np.round(rest, 3).tolist(), low=low.tolist(), high=high.tolist(),
                   lods=[net(1, 1, 6), net(2, 2, 3)], holders=dict(rows=held["rows"], bands=held["bands"], height=held["height"], width=held["width"], range=held["range"],
                                                                      clips=[dict(first=c[1], pictures=c[2]) for c in held["clips"]])), open(OUT / "crowd_flags.json", "w"))
    print("written", OUT, "box", low.round(), high.round())


if __name__ == "__main__":
    main()
