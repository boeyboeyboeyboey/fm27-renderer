"""Find a stadium's blank screens by how they look from the pitch, whatever their parts are called.

Most models do not name their screens (Anfield's is "st004_iron002"). A screen is an upright flat
rectangle of one plain colour that a player on the centre spot can see and that stands out from what
is around it on all four sides. Windows, walls and seat rows fail at least one of those tests.
Everything is measured from the model, so the same model always gives the same answer.
"""

from __future__ import annotations

import io

import numpy as np
from PIL import Image

EYE = np.array([0.0, 0.0, 200.0])  # a player's eyes on the centre spot
TEXTURE_SIDE = 2048
MIN_AREA_M2 = 9.0
MIN_HEIGHT_CM = 350.0
ASPECT = (1.0, 5.1)
LONG_ASPECT = 3.3  # anything longer could be a wall or a seat row and has to pass stricter tests
MAX_TWINS = 4  # more panels of one size are windows
MAX_PLAIN_SPREAD = 9.6
MIN_FACING = 0.35
SEEN = 0.6
COLOUR_STEP = 14  # of 255
STEP_BEHIND_CM = 60.0
NEAR_CM = 30.0
EDGE_OFFSETS_CM = (15.0, 40.0, 80.0, 150.0)
_AXES = [np.array(a, float) for a in ((1, 0, 0), (0, 1, 0), (-1, 0, 0), (0, -1, 0))]


def connected(count: int, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Label 0..count-1 so that the two ends of every pair (a[i], b[i]) share a label."""
    label = np.arange(count)
    while True:
        low, high = np.minimum(label[a], label[b]), np.maximum(label[a], label[b])
        apart = low != high
        if not apart.any():
            return label
        np.minimum.at(label, high[apart], low[apart])
        while (label[label] != label).any():
            label = label[label]


def flat_rectangles(points: np.ndarray, index: np.ndarray) -> list[dict]:
    """Connected coplanar triangles that fill an upright rectangle of a screen's size and shape."""
    tri = points[index]
    normal = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    length = np.linalg.norm(normal, axis=1)
    normal = normal / np.maximum(length, 1e-9)[:, None]
    ids = np.where((length > 2) & (np.abs(normal[:, 2]) < 0.75))[0]
    if not len(ids):
        return []
    tri, normal, area = tri[ids], normal[ids], length[ids] / 2
    _, weld = np.unique(np.round(points / 2.0).astype(np.int64), axis=0, return_inverse=True)
    corner = weld.reshape(-1)[index[ids]].astype(np.int64)
    a, b = corner.T.reshape(-1), np.roll(corner, -1, axis=1).T.reshape(-1)
    owner = np.tile(np.arange(len(ids)), 3)
    key = np.minimum(a, b) * (corner.max() + 1) + np.maximum(a, b)
    order = np.argsort(key, kind="stable")
    key, owner = key[order], owner[order]
    pairs = []
    for step in (1, 2, 3):  # an edge can carry up to four triangles (front and back of a thin panel)
        same = key[step:] == key[:-step]
        x, y = owner[step:][same], owner[:-step][same]
        flat = (normal[x] * normal[y]).sum(1) > 0.9985
        pairs.append((x[flat], y[flat]))
    label = connected(len(ids), *(np.concatenate(p) for p in zip(*pairs)))
    total = np.bincount(label, area, len(ids))
    found = []
    big = np.where(total[label] >= MIN_AREA_M2 * 1e4 * 0.85)[0]
    big = big[np.argsort(label[big], kind="stable")]
    for members in np.split(big, np.flatnonzero(np.diff(label[big])) + 1) if len(big) else []:
        n = (normal[members] * area[members][:, None]).sum(0)
        if np.linalg.norm(n) < 1e-6:
            continue
        n /= np.linalg.norm(n)
        right = np.cross([0.0, 0.0, 1.0], n)
        right /= np.linalg.norm(right)
        up = np.cross(n, right)
        v = tri[members].reshape(-1, 3)
        x, y = v @ right, v @ up
        w, h = float(np.ptp(x)), float(np.ptp(y))
        centre = right * (x.min() + x.max()) / 2 + up * (y.min() + y.max()) / 2 + n * (v @ n).mean()
        if (w * h >= MIN_AREA_M2 * 1e4 and area[members].sum() / (w * h) >= 0.85 and ASPECT[0] <= w / h <= ASPECT[1]
                and centre[2] >= MIN_HEIGHT_CM and abs((centre - EYE) @ n) / np.linalg.norm(centre - EYE) >= MIN_FACING):
            found.append({"c": centre, "n": n, "w": w, "h": h, "members": ids[members]})
    return found


def cut_at_eye(corners: np.ndarray, depth: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Cut triangles that reach from in front of the eye to behind it, and keep the part in front.

    corners (k, 3, values) hold anything that runs evenly over a triangle. Returns the pieces, their depths and
    the number of the triangle each piece came from.
    """
    front = depth > NEAR_CM
    single = front.sum(1) == 1  # one corner in front, else two
    lone = np.where(single, front.argmax(1), (~front).argmax(1))
    rows, order = np.arange(len(depth))[:, None], (lone[:, None] + np.arange(3)) % 3
    v = np.concatenate([corners, depth[..., None]], 2).astype(float)[rows, order]
    cut = [v[:, 0] + (v[:, k] - v[:, 0]) * ((NEAR_CM - v[:, 0, -1]) / (v[:, k, -1] - v[:, 0, -1]))[:, None] for k in (1, 2)]
    pair = ~single
    pieces = np.concatenate([np.stack([v[single, 0], cut[0][single], cut[1][single]], 1),
                             np.stack([cut[0][pair], v[pair, 1], v[pair, 2]], 1), np.stack([cut[0][pair], v[pair, 2], cut[1][pair]], 1)])
    source = np.concatenate([np.flatnonzero(single), np.flatnonzero(pair), np.flatnonzero(pair)])
    return pieces[..., :-1], pieces[..., -1], source


class Scene:
    """All triangles of a model, and what a player on the centre spot sees in a given direction."""

    def __init__(self, glb, yaw: np.ndarray, offset: np.ndarray):
        self.glb, self._images = glb, {}
        self.faces, self.materials, tris, uvs, owners = [], [], [], [], []
        for mesh_index in sorted(glb.transforms):
            mesh = glb.doc["meshes"][mesh_index]
            basis, position = glb._ue_transform(mesh_index, yaw, offset)
            for prim in mesh["primitives"]:
                material = glb.doc["materials"][prim["material"]] if "material" in prim else {}
                points = glb._accessor(prim["attributes"]["POSITION"], "VEC3", {5126: "<f4"}, 3) @ basis.T + position
                index = glb._accessor(prim["indices"], "SCALAR", {5121: "u1", 5123: "<u2", 5125: "<u4"}, 1).reshape(-1, 3).astype(np.int64)
                uv = glb._accessor(prim["attributes"]["TEXCOORD_0"], "VEC2", {5126: "<f4"}, 2) if "TEXCOORD_0" in prim["attributes"] else None
                label = f"{material.get('name') or ''}|{glb.node_names.get(mesh_index, '')}|{mesh.get('name') or ''}"
                for face in flat_rectangles(points, index):
                    self.faces.append({**face, "label": label, "material": material, "points": points[index[face["members"]]],
                                       "uv": None if uv is None else uv[index[face["members"]]]})
                if material.get("alphaMode") == "BLEND" and "glas" in (material.get("name") or "").lower():
                    continue  # see through window panes
                self.materials.append(material)
                tris.append(points[index].astype(np.float32))
                uvs.append((np.full((len(points), 2), np.nan, np.float32) if uv is None else uv)[index].astype(np.float32))
                owners.append(np.full(len(index), len(self.materials) - 1, np.int32))
        self.tri, self.uv, self.owner = np.concatenate(tris), np.concatenate(uvs), np.concatenate(owners)
        self._views = [self._project(axis) for axis in _AXES]

    def _project(self, axis: np.ndarray) -> dict:
        """The triangles in front of the eye along one axis, in perspective coordinates."""
        right = np.cross([0.0, 0.0, 1.0], axis)
        q = self.tri - EYE.astype(np.float32)
        depth = q @ axis.astype(np.float32)
        front = (depth > NEAR_CM).sum(1)
        ids, across = np.where(front == 3)[0], np.where((front == 1) | (front == 2))[0]
        pieces, piece_depth, source = cut_at_eye(np.concatenate([q[across], self.uv[across]], 2), depth[across])
        q = np.concatenate([q[ids], pieces[..., :3].astype(np.float32)])
        uv = np.concatenate([self.uv[ids], pieces[..., 3:].astype(np.float32)])
        depth = np.concatenate([depth[ids], piece_depth.astype(np.float32)])
        ids = np.concatenate([ids, across[source]])
        xy = np.stack([(q @ right.astype(np.float32)) / depth, q[:, :, 2] / depth], -1)
        low, high = xy.min(1), xy.max(1)
        keep = (low[:, 0] <= 1) & (high[:, 0] >= -1)
        return {"axis": axis, "right": right, "ids": ids[keep], "uv": uv[keep], "xy": xy[keep], "depth": depth[keep], "low": low[keep], "high": high[keep]}

    def image(self, material: dict):
        ref = material.get("pbrMetallicRoughness", {}).get("baseColorTexture") or material.get("emissiveTexture")
        if not ref:
            return None
        source = self.glb.doc["textures"][ref["index"]].get("source")
        if source not in self._images:
            view = self.glb.doc["bufferViews"][self.glb.doc["images"][source]["bufferView"]]
            start = self.glb.start + view.get("byteOffset", 0)
            try:
                picture = Image.open(io.BytesIO(self.glb.data[start:start + view["byteLength"]]))
                picture.thumbnail((TEXTURE_SIDE, TEXTURE_SIDE))
                self._images[source] = np.asarray(picture.convert("RGBA"))
            except OSError:
                self._images[source] = None
        return self._images[source]

    def texels(self, material: dict, uv: np.ndarray) -> np.ndarray:
        """RGBA 0..1 of a material at texture coordinates (k, 2)."""
        factor = np.asarray(material.get("pbrMetallicRoughness", {}).get("baseColorFactor", [1, 1, 1, 1]), float)
        image = self.image(material)
        if image is None or not np.isfinite(uv).all():
            return np.tile(factor, (len(uv), 1))
        st = uv - np.floor(uv)
        rows = np.minimum((st[:, 1] * image.shape[0]).astype(int), image.shape[0] - 1)
        cols = np.minimum((st[:, 0] * image.shape[1]).astype(int), image.shape[1] - 1)
        return image[rows, cols] / 255.0 * factor

    def look(self, points: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Towards each point: the colour seen (0..255), its depth, and the point's own depth along the same axis."""
        colour, depth = np.full((len(points), 3), 205.0), np.full(len(points), 1e12)
        q = points - EYE
        forward = np.stack([q @ axis for axis in _AXES], 1)
        side, own = forward.argmax(1), forward.max(1)
        for k in np.unique(side):
            view, mine = self._views[k], np.where(side == k)[0]
            at = np.stack([q[mine] @ view["right"], q[mine][:, 2]], 1) / own[mine][:, None]
            near = np.where(((view["low"] <= at.max(0)) & (view["high"] >= at.min(0))).all(1))[0]
            inside = ((view["low"][near][None] <= at[:, None]) & (view["high"][near][None] >= at[:, None])).all(2)
            ray, t = np.nonzero(inside)
            t = near[t]
            a, b, c = (view["xy"][t][:, i].astype(float) for i in range(3))
            p = at[ray]
            area = (b[:, 1] - c[:, 1]) * (a[:, 0] - c[:, 0]) + (c[:, 0] - b[:, 0]) * (a[:, 1] - c[:, 1])
            area[np.abs(area) < 1e-15] = np.nan
            wa = ((b[:, 1] - c[:, 1]) * (p[:, 0] - c[:, 0]) + (c[:, 0] - b[:, 0]) * (p[:, 1] - c[:, 1])) / area
            wb = ((c[:, 1] - a[:, 1]) * (p[:, 0] - c[:, 0]) + (a[:, 0] - c[:, 0]) * (p[:, 1] - c[:, 1])) / area
            weight = np.stack([wa, wb, 1 - wa - wb], 1)
            hit = (weight >= 0).all(1)
            ray, t, weight = ray[hit], t[hit], weight[hit] / view["depth"][t[hit]]
            z = 1 / weight.sum(1)
            order = np.lexsort((t, z, ray))
            ray, t, z, weight = ray[order], t[order], z[order], weight[order] * z[order][:, None]
            uv = np.einsum("kc,kcd->kd", weight, view["uv"][t])
            owner = self.owner[view["ids"][t]]
            waiting = np.ones(len(mine), dtype=bool)
            while len(ray):  # nearest hit first; go on behind the holes of a cut-out texture
                first = np.flatnonzero(np.r_[True, ray[1:] != ray[:-1]])
                seen = np.zeros((len(first), 4))
                for o in np.unique(owner[first]):
                    m = owner[first] == o
                    seen[m] = self.texels(self.materials[o], uv[first][m])
                    if self.materials[o].get("alphaMode", "OPAQUE") == "OPAQUE" or self.image(self.materials[o]) is None:
                        seen[m, 3] = 1.0
                solid = first[seen[:, 3] >= 0.5]
                tri = self.tri[view["ids"][t[solid]]].astype(float)
                normal = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
                shade = 0.6 + 0.4 * np.abs(normal @ view["axis"]) / np.maximum(np.linalg.norm(normal, axis=1), 1e-9)
                colour[mine[ray[solid]]] = 255 * np.minimum(1, seen[seen[:, 3] >= 0.5, :3]) ** 0.8 * shade[:, None]
                depth[mine[ray[solid]]] = z[solid]
                waiting[ray[solid]] = False
                rest = np.ones(len(ray), dtype=bool)
                rest[first] = False
                rest &= waiting[ray]
                ray, t, z, uv, owner = ray[rest], t[rest], z[rest], uv[rest], owner[rest]
        return colour, depth, own


def _paint(scene: Scene, face: dict) -> None:
    """The face's own colour and how much its texture varies, from 600 fixed sample points."""
    rng = np.random.default_rng(0)
    tri = face["points"]
    area = np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1)
    pick = rng.choice(len(tri), 600, p=area / area.sum())
    weight = rng.dirichlet([1, 1, 1], 600)
    uv = np.full((600, 2), np.nan) if face["uv"] is None else np.einsum("kc,kcd->kd", weight, face["uv"][pick])
    rgba = scene.texels(face["material"], uv) * 255
    face["rgb"], face["spread"], face["solid"] = rgba[:, :3].mean(0), float(rgba[:, :3].std(0).mean()), float(rgba[:, 3].mean() / 255)
    face["mean"] = float(face["rgb"].mean())


def _measure(scene: Scene, face: dict) -> None:
    """Set how much of the face is seen from the centre spot, how plain it looks, and how it stands out on each side."""
    gaze = face["c"] - EYE
    n = face["n"] if gaze @ face["n"] < 0 else -face["n"]
    right = np.cross([0.0, 0.0, 1.0], n)
    right /= np.linalg.norm(right)
    up = np.cross(n, right)
    c, w, h = face["c"] + n * 3, face["w"], face["h"]
    colour, depth, own = scene.look(np.array([c + right * w * u + up * h * v for u in np.linspace(-0.44, 0.44, 15) for v in np.linspace(-0.42, 0.42, 9)]))
    seen = depth > own * 0.995 - 25
    face["facing"], face["seen"], face["plain"], face["edges"], face["behind"] = abs(gaze @ n) / np.linalg.norm(gaze), float(seen.mean()), 0.0, [0.0] * 4, [0.0] * 4
    if face["seen"] < SEEN:
        return
    middle = np.median(colour[seen], 0)
    face["plain"] = float((np.abs(colour[seen] - middle).max(1) < COLOUR_STEP).mean())
    along = np.linspace(-0.42, 0.42, 17)
    around = np.array([c + (right * w * s + up * sign * (h / 2 + o) if side == 0 else up * h * s + right * sign * (w / 2 + o))
                       for side in (0, 1) for sign in (1, -1) for o in EDGE_OFFSETS_CM for s in along])
    colour, depth, own = scene.look(around)
    shape = (4, len(EDGE_OFFSETS_CM), len(along))
    other = (np.abs(colour - middle).max(1) > COLOUR_STEP).reshape(shape).mean(2).max(1)
    behind = (depth - own > STEP_BEHIND_CM).reshape(shape).mean(2).max(1)
    face["edges"], face["behind"] = sorted(np.maximum(other, behind).tolist()), sorted(behind.tolist())


def _dark(f: dict) -> bool:
    return f["mean"] <= 90 and np.ptp(f["rgb"]) <= 20 and f["spread"] <= MAX_PLAIN_SPREAD


def _dark_screen(f: dict) -> bool:
    return f["twins"] <= MAX_TWINS and f["plain"] >= 0.65 and f["edges"][0] >= 0.8 and f["edges"][1] >= 0.9


def _light(f: dict) -> bool:
    return f["spread"] <= 35 and f["w"] * f["h"] >= 35e4 and 1.2 <= f["w"] / f["h"] <= 2.6 and f["c"][2] >= 800


def _light_screen(f: dict) -> bool:
    return (f["twins"] <= 2 and f["facing"] >= 0.8 and f["seen"] >= 0.8 and (f["plain"] >= 0.65 or f["spread"] <= 5)
            and f["edges"][0] >= 0.95 and f["behind"][2] >= 0.5)


def same_place(a: dict, b: dict) -> bool:
    gap = a["c"] - b["c"]
    depth = gap @ b["n"]
    return bool(abs(a["n"] @ b["n"]) > 0.9 and abs(depth) < 450 and np.linalg.norm(gap - b["n"] * depth) < 0.5 * max(a["w"], b["w"], a["h"], b["h"]))


def unnamed_screens(glb, yaw: np.ndarray, offset: np.ndarray) -> list[dict]:
    """The faces that look like a screen: the dark ones, or when there are none the light or coloured ones."""
    if not glb.transforms:
        return []
    scene = Scene(glb, yaw, offset)
    for face in scene.faces:
        _paint(scene, face)
    for right_colour, is_screen in ((_dark, _dark_screen), (_light, _light_screen)):
        faces = [f for f in scene.faces if f["solid"] > 0.9 and right_colour(f)]
        for face in faces:
            _measure(scene, face)
        faces = [f for f in faces if f["seen"] >= SEEN]
        for face in faces:
            twins: list[dict] = []
            for other in faces:
                if abs(other["w"] - face["w"]) < 0.03 * face["w"] and abs(other["h"] - face["h"]) < 0.03 * face["h"] and not any(same_place(other, t) for t in twins):
                    twins.append(other)
            face["twins"] = len(twins)
        screens = [f for f in faces if is_screen(f) and (
            f["w"] / f["h"] <= LONG_ASPECT or (f["edges"][0] >= 0.9 and f["plain"] >= 0.78 and f["behind"][2] >= 0.5))]
        if screens:
            return screens
    return []
