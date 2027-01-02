"""Find the flat screen faces of each stadium's own scoreboards and video walls.

The V4 pack has no marker for the lit part of a screen: the same material often covers the housing,
the truss and the screen. This tool groups coplanar triangles of screen-named meshes into rectangles,
picks one per physical screen, and checks by ray cast that nothing covers it from the pitch side.
Where no part has a screen's name it looks for panels that look like one (stadium_screen_look).
Output: board_specs/screens.json, {stadium id: [{"c","n","w","h"}]} in UE centimetres.
"""

from __future__ import annotations

import argparse
import io
import json
import mmap
import re
from pathlib import Path

import numpy as np
from PIL import Image

from . import stadium_pack_checks as checks
from .stadium_boards import SCREENS_FILE, SPEC_DIR, STADIUMS_DIR
from .stadium_screen_look import unnamed_screens

# Fixed list for grounds whose model alone does not tell: a board with a picture on it or inside an advert, a curved
# board, a cube over the centre spot, windows that look like a board ([] = no screen). Measured from the models.
OVERRIDES_FILE = SPEC_DIR / "screen_overrides.json"
NAME = re.compile(r"elbd|scoreb|scoreclock|score\b|scorescreen|jumbotron|telao|marcador|infinityscreen|palovideowall|tvsc|tv000|tv_black|"
                  r"tv_normal|tv_clock|screen|standtv|adboarddigital|st\d+_cncr001_black|\bled_scoreboard|(?<![a-z])tv(?![a-z])", re.I)
NOT_A_SCREEN = re.compile(r"fleese|parka|tvcm|tvcam|tv_cam|recoil|bancada|monitor|windscreen|tribunas|suporte|pilares|rooms_tv|iron|outerwall|ad_st\d|adboards|tv_tn|publicidad|metalbare_trans", re.I)
MIN_AREA_M2 = 3.5
MAX_ASPECT = 8.0
SAME_SHAPE = 1.35
CLEAR_AHEAD_CM = 400.0
MAX_COVERED = 0.25
PUSHES_CM = (12.0, 25.0, 50.0, 80.0)  # cumulative; model screens are often boxes or slightly curved and poke through a flat panel
RAYS = (33, 9)  # a black strip 7% wide slipped between 9 columns at the Bernabeu


def _texture(glb, material: dict, cache: dict):
    ref = material.get("pbrMetallicRoughness", {}).get("baseColorTexture") or material.get("emissiveTexture")
    if not ref:
        return None
    source = glb.doc["textures"][ref["index"]].get("source")
    if source not in cache:
        view = glb.doc["bufferViews"][glb.doc["images"][source]["bufferView"]]
        start = glb.start + view.get("byteOffset", 0)
        try:
            cache[source] = np.asarray(Image.open(io.BytesIO(glb.data[start:start + view["byteLength"]])).convert("RGB"))
        except OSError:
            cache[source] = None
    return cache[source]


def _flat_groups(points: np.ndarray, index: np.ndarray):
    """Yield arrays of triangle numbers that are connected and coplanar."""
    _, weld = np.unique(np.round(points / 2.0).astype(np.int64), axis=0, return_inverse=True)
    weld = weld.reshape(-1)
    tri = points[index]
    normal = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    area = np.linalg.norm(normal, axis=1) / 2
    normal = normal / np.maximum(2 * area, 1e-9)[:, None]
    ids = np.where(area > 1)[0]
    parent = {int(i): int(i) for i in ids}

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    edges: dict[tuple[int, int], list[int]] = {}
    for t in map(int, ids):
        a, b, c = weld[index[t]]
        for edge in ((a, b), (b, c), (c, a)):
            key = (min(edge), max(edge))
            for other in edges.get(key, ()):
                if normal[t] @ normal[other] > 0.9985:
                    parent[find(t)] = find(other)
            edges.setdefault(key, []).append(t)
    groups: dict[int, list[int]] = {}
    for t in map(int, ids):
        groups.setdefault(find(t), []).append(t)
    for members in groups.values():
        yield np.asarray(members), tri, normal, area


def candidate_faces(glb, yaw: np.ndarray, offset: np.ndarray) -> list[dict]:
    faces, cache = [], {}
    for mesh_index in sorted(glb.transforms):
        mesh = glb.doc["meshes"][mesh_index]
        node = f"{glb.node_names.get(mesh_index, '')}|{mesh.get('name') or ''}"
        basis, position = glb._ue_transform(mesh_index, yaw, offset)
        for prim in mesh["primitives"]:
            material = glb.doc["materials"][prim["material"]]
            label = f"{material.get('name') or ''}|{node}"
            if not NAME.search(label) or NOT_A_SCREEN.search(label):
                continue
            local = glb._accessor(prim["attributes"]["POSITION"], "VEC3", {5126: "<f4"}, 3)
            index = glb._accessor(prim["indices"], "SCALAR", {5121: "u1", 5123: "<u2", 5125: "<u4"}, 1).reshape(-1, 3).astype(int)
            uv = glb._accessor(prim["attributes"]["TEXCOORD_0"], "VEC2", {5126: "<f4"}, 2) if "TEXCOORD_0" in prim["attributes"] else None
            image = _texture(glb, material, cache)
            for members, tri, normal, area in _flat_groups(local @ basis.T + position, index):
                total = area[members].sum()
                if total < MIN_AREA_M2 * 1e4:
                    continue
                n = (normal[members] * area[members][:, None]).sum(0)
                n /= np.linalg.norm(n)
                if abs(n[2]) > 0.75:
                    continue
                right = np.cross([0.0, 0.0, 1.0], n)
                right /= np.linalg.norm(right)
                up = np.cross(n, right)
                v = tri[members].reshape(-1, 3)
                x, y = v @ right, v @ up
                w, h = np.ptp(x), np.ptp(y)
                if total / (w * h) < 0.85 or not 0.8 <= w / h <= 12:
                    continue
                centre = right * (x.min() + x.max()) / 2 + up * (y.min() + y.max()) / 2 + n * (v @ n).mean()
                if centre[2] < 200:
                    continue
                mean, spread = 128.0, 99.0
                if image is not None and uv is not None:
                    weights = np.random.default_rng(0).dirichlet([1, 1, 1], size=(len(members), 40))
                    st = np.einsum("tkc,tcd->tkd", weights, uv[index[members]]).reshape(-1, 2) % 1
                    px = image[(st[:, 1] * image.shape[0]).astype(int) % image.shape[0], (st[:, 0] * image.shape[1]).astype(int) % image.shape[1]].astype(float)
                    mean, spread = float(px.mean()), float(px.std(0).mean())
                faces.append({"c": centre, "n": n, "w": float(w), "h": float(h), "label": label, "mean": mean, "spread": spread})
    return faces


def pick_screens(faces: list[dict]) -> list[dict]:
    """One rectangle per physical screen, turned towards the pitch (or outwards for a centre-hung cube)."""
    clusters: list[list[dict]] = []
    for face in sorted(faces, key=lambda f: -f["w"] * f["h"]):
        for cluster in clusters:
            head = cluster[0]
            gap = face["c"] - head["c"]
            depth = abs(gap @ head["n"])
            if abs(face["n"] @ head["n"]) > 0.97 and depth < 450 and np.linalg.norm(gap - head["n"] * (gap @ head["n"])) < max(head["w"], head["h"]) * 0.45:
                cluster.append(face)
                break
        else:
            clusters.append([face])
    screens = []
    for cluster in clusters:
        plain = [f for f in cluster if f["spread"] < 12 and f["mean"] < 75]
        best = max(plain or cluster, key=lambda f: f["w"] * f["h"])
        hanging = np.linalg.norm(best["c"][:2]) < 2500
        outward = np.array([best["c"][0], best["c"][1], 0.0]) / max(1.0, np.linalg.norm(best["c"][:2]))
        want = outward if hanging else -outward
        n = best["n"] if best["n"] @ want >= 0 else -best["n"]
        covering = [f for f in cluster if f["w"] * f["h"] > 0.5 * best["w"] * best["h"]]
        depth = max((f["c"] - best["c"]) @ n for f in covering)
        screens.append({"c": best["c"] + n * (depth + 4.0), "n": n, "w": best["w"], "h": best["h"], "label": best["label"], "plain": bool(plain)})
    if screens:
        # One board design per stadium: keep the main screens and any other of about the same shape
        screens = [s for s in screens if s["w"] / s["h"] <= MAX_ASPECT]
        main = max(screens, key=lambda s: s["w"] * s["h"], default=None)
        screens = [s for s in screens if s["w"] * s["h"] > 0.18 * main["w"] * main["h"]
                   and 1 / SAME_SHAPE < (s["w"] / s["h"]) / (main["w"] / main["h"]) < SAME_SHAPE]
    return sorted(screens, key=lambda s: -s["w"] * s["h"])


def coverage(glb, yaw: np.ndarray, offset: np.ndarray, screens: list[dict]) -> None:
    """Set screen["covered"]: share of sample rays that hit geometry within CLEAR_AHEAD_CM of the screen's unpushed place."""
    for s in screens:
        right = np.cross([0.0, 0.0, 1.0], s["n"])
        right /= np.linalg.norm(right)
        up = np.cross(s["n"], right)
        s["_o"] = np.stack([s["c"] + right * s["w"] * a + up * s["h"] * b - s["n"] for a in np.linspace(-0.49, 0.49, RAYS[0]) for b in np.linspace(-0.48, 0.48, RAYS[1])])
        s["_hit"] = np.zeros(len(s["_o"]), dtype=bool)
        s["_r"] = np.hypot(s["w"], s["h"]) / 2 + CLEAR_AHEAD_CM
    for mesh_index in sorted(glb.transforms):
        low, high = glb.mesh_bounds(mesh_index, yaw, offset)[0]
        near = [s for s in screens if ((low - s["_r"] <= s["c"]) & (s["c"] <= high + s["_r"])).all()]
        if not near:
            continue
        for tri in glb.triangles(mesh_index, yaw, offset):
            for s in near:
                keep = ((tri.max(1) >= s["c"] - s["_r"]) & (tri.min(1) <= s["c"] + s["_r"])).all(1)
                t = tri[keep]
                if not len(t):
                    continue
                e1, e2 = t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]
                p = np.cross(s["n"], e2)
                det = (e1 * p).sum(1)
                ok = np.abs(det) > 1e-6
                t, e1, e2, p, det = t[ok], e1[ok], e2[ok], p[ok], det[ok]
                for k, origin in enumerate(s["_o"]):
                    if s["_hit"][k]:
                        continue
                    q = origin - t[:, 0]
                    u = (q * p).sum(1) / det
                    r = np.cross(q, e1)
                    v = (r @ s["n"]) / det
                    d = (e2 * r).sum(1) / det
                    s["_hit"][k] = bool(((u >= 0) & (v >= 0) & (u + v <= 1) & (d > 0) & (d < CLEAR_AHEAD_CM - s.get("pushed", 0.0))).any())
    for s in screens:
        s["covered"] = float(s.pop("_hit").mean())
        s.pop("_o"), s.pop("_r")


def _move_clear(glb, yaw: np.ndarray, offset: np.ndarray, screens: list[dict]) -> list[dict]:
    """Set "covered", pushing a covered screen forward in small steps as long as a push at least halves what covers it or saves the screen.

    A thin railing in front is no reason to leave the wall: a board far from its frame is the worse sight.
    """
    coverage(glb, yaw, offset, screens)
    best = [(s["covered"], s["c"]) for s in screens]
    for push in PUSHES_CM:
        blocked = [i for i, (covered, _) in enumerate(best) if covered > 0.01]
        if not blocked:
            break
        for i in blocked:
            screens[i]["c"] = screens[i]["c"] + screens[i]["n"] * push
            screens[i]["pushed"] = screens[i].get("pushed", 0.0) + push
        coverage(glb, yaw, offset, [screens[i] for i in blocked])
        for i in blocked:
            covered = screens[i]["covered"]
            if covered < min(best[i][0] - 0.01, best[i][0] * 0.5) or covered <= MAX_COVERED < best[i][0]:
                best[i] = (screens[i]["covered"], screens[i]["c"])
    for s, (covered, centre) in zip(screens, best):
        s["covered"], s["c"] = covered, centre
    return screens


def find_screens(stadium_id: str, keep_covered: bool = False) -> list[dict]:
    folder = STADIUMS_DIR / stadium_id
    yaw, offset = checks._spec_transform(json.loads((folder / "stadium.json").read_text(encoding="utf-8")))
    path = folder / "stadium.glb"
    override = json.loads(OVERRIDES_FILE.read_text(encoding="utf-8")).get(stadium_id) if OVERRIDES_FILE.is_file() else None
    with open(path, "rb") as handle, mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as data:
        glb = checks._GlbGeometry(data, len(data), path)
        if override is not None:
            screens = [dict(s, c=np.asarray(s["c"], float), n=np.asarray(s["n"], float), label="override", plain=True) for s in override]
            # the coverage rays take a net or a cut-out texture for solid, so a board seen through one is marked in the list and stays where it is
            clear = [dict(s, covered=0.0) for s in screens if s.get("seen_through")]
            screens = clear + _move_clear(glb, yaw, offset, [s for s in screens if not s.get("seen_through")])
        else:
            screens = _move_clear(glb, yaw, offset, pick_screens(candidate_faces(glb, yaw, offset)))
            if not any(s["covered"] <= MAX_COVERED for s in screens):
                screens += _move_clear(glb, yaw, offset, pick_screens(unnamed_screens(glb, yaw, offset)))
    if not keep_covered:
        screens = [s for s in screens if s["covered"] <= MAX_COVERED]
    return screens


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("ids", nargs="*", help="stadium ids; default: every stadium folder")
    args = parser.parse_args()
    ids = args.ids or sorted(str(p.parent.relative_to(STADIUMS_DIR)).replace("\\", "/") for p in STADIUMS_DIR.rglob("stadium.glb"))
    found = json.loads(SCREENS_FILE.read_text(encoding="utf-8")) if args.ids and SCREENS_FILE.is_file() else {}
    for stadium_id in ids:
        everything = find_screens(stadium_id, keep_covered=True)
        screens = [s for s in everything if s["covered"] <= MAX_COVERED]
        found.pop(stadium_id, None)
        if screens:
            found[stadium_id] = [{"c": [round(float(v), 1) for v in s["c"]], "n": [round(float(v), 4) for v in s["n"]], "w": round(s["w"], 1),
                                  "h": round(s["h"], 1), "covered": round(s["covered"], 2)} for s in screens]
        for s in everything:
            print(f"{stadium_id} {s['w']/100:.1f}x{s['h']/100:.1f} m at {[int(v/100) for v in s['c']]} n {[round(float(v), 2) for v in s['n']]} "
                  f"covered {s['covered']:.2f} {'DROPPED ' if s['covered'] > MAX_COVERED else ''}{'plain' if s['plain'] else 'PICTURE'} {s['label'][:50]}")
    SCREENS_FILE.write_text("{\n" + ",\n".join(f"{json.dumps(k)}: {json.dumps(v)}" for k, v in sorted(found.items())) + "\n}\n", encoding="utf-8")
    print(f"{len(found)} stadiums with screens -> {SCREENS_FILE}")


if __name__ == "__main__":
    main()
