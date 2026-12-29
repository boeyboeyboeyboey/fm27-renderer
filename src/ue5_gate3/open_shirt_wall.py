"""Takes the hidden inner wall out of the shirt.

The artist's shirt is a closed shell with a second wall 3 mm under the outer one. Nobody sees that wall except right at the collar, the hem and the
sleeve ends. The bodies for distant views have few triangles, so there the two walls cut through each other, and the inside showed as dark patches on
backs and shoulders. The walls hang together only at the openings: without a band there the shell falls into two sheets, and the inner one goes.
"""
import numpy as np

BAND = np.array([0.02, 0.02, 0.015])           # metres of the inner wall that stay at the hem, the sleeve ends and the collar. Wider ones came through from afar
APART = np.array([0.08, 0.08, 0.05])           # the sheets are told apart further away from the openings: creases near them join the walls


def pieces(corners, count):
    """The number of the piece every triangle belongs to, connected by common points"""
    root = np.arange(count)
    while True:
        low = root[corners].min(1)
        before = root.copy()
        for k in range(3):
            np.minimum.at(root, corners[:, k], low)
        root = root[root]
        if (root == before).all():
            return root[corners[:, 0]]


def neckline(points, neck, parts=72):
    """The innermost point of the shirt in every direction around the neck"""
    high = np.nonzero(points[:, 2] > neck[2] - 0.13)[0]
    x, y = points[high, 0] - neck[0], points[high, 1] - neck[1]
    away, part = np.hypot(x, y), ((np.arctan2(y, x) / (2.0 * np.pi) + 0.5) * parts).astype(int) % parts
    return np.array([points[high[part == k][np.argmin(away[part == k])]] for k in range(parts) if (part == k).any()])


def to_openings(points, arms, neck, parts=36):
    """How far every point is from the hem, the sleeve ends and the collar, in metres: points x 3"""
    room = np.full((len(points), 3), np.inf)
    # The hem is not level, so its height is taken for every 10 degrees around the body, the higher one of neighbours
    part = ((np.arctan2(points[:, 1] - neck[1], points[:, 0] - neck[0]) / (2.0 * np.pi) + 0.5) * parts).astype(int) % parts
    hem = np.array([points[part == k, 2].min() if (part == k).any() else np.inf for k in range(parts)])
    hem = np.where(hem < neck[2] - 0.4, hem, points[:, 2].min())
    room[:, 0] = points[:, 2] - np.max([np.roll(hem, k) for k in (-1, 0, 1)], axis=0)[part]
    for shoulder, elbow in arms:
        along = (elbow - shoulder) / np.linalg.norm(elbow - shoulder)
        t = (points - shoulder) @ along
        off = np.linalg.norm(points - shoulder - t[:, None] * along, axis=1)
        sleeve = (off < 0.13) & (points[:, 0] * shoulder[0] > 0) & (np.abs(points[:, 0]) > abs(shoulder[0]))
        room[sleeve, 1] = t[sleeve].max() - t[sleeve]
    collar = neckline(points, neck)
    for part in np.array_split(np.arange(len(points)), 40):
        room[part, 2] = np.linalg.norm(points[part][:, None] - collar[None], axis=2).min(1)
    return room


def hidden_wall(points, corners, arms, neck):
    """True for every triangle of the inner wall that goes. points in metres, corners triangles x 3, arms (shoulder, elbow) of both sides, neck the neck's joint"""
    away = to_openings(points, arms, neck)
    room, far = ((away - band).min(1)[corners].min(1) for band in (BAND, APART))
    free = np.nonzero(far > 0.0)[0]
    piece = pieces(corners[free], len(points))
    names, sizes = np.unique(piece, return_counts=True)
    order = np.argsort(-sizes)
    if len(names) < 2 or sizes[order[1]] < 0.8 * sizes[order[0]] or sizes[order[:2]].sum() < 0.98 * len(free):
        raise RuntimeError(f"the shirt does not fall into two walls: pieces of {np.sort(sizes)[::-1][:5]} faces")
    a, b, c = (points[corners[:, k]] for k in range(3))
    normal, middle = np.cross(b - a, c - a), (a + b + c) / 3.0
    trunk = (np.abs(middle[:, 0]) < 0.12) & (middle[:, 2] < neck[2] - 0.13)
    outward = ((normal * (middle - neck))[:, :2]).sum(1) > 0.0
    wall = [free[piece == names[k]] for k in order[:2]]
    share = [outward[w][trunk[w]].mean() for w in wall]
    if not (min(share) < 0.1 and max(share) > 0.9):
        raise RuntimeError(f"cannot tell the inner wall of the shirt from the outer one: {share}")
    # From both sheets back towards the openings, step by step at the same pace: creases join the walls there, so each face goes to the wall that comes first
    side = np.zeros(len(corners), int)
    side[wall[int(np.argmax(share))]], side[wall[int(np.argmin(share))]] = 1, 2
    while True:
        touched = np.zeros((3, len(points)), bool)
        for k in (1, 2):
            touched[k, corners[side == k]] = True
        open_faces = (side == 0) & (room > 0.0)
        outer, inner = (open_faces & touched[k][corners].any(1) for k in (1, 2))
        if not (outer | inner).any():
            break
        side[inner] = 2
        side[outer] = 1
    gone = side == 2
    # Scraps of the inner wall that hang on nothing go as well
    piece = np.full(len(corners), -1)
    piece[~gone] = pieces(corners[~gone], len(points))
    names, sizes = np.unique(piece[side == 1], return_counts=True)
    gone |= piece != names[np.argmax(sizes)]
    if not 0.15 < gone.mean() < 0.4:
        raise RuntimeError(f"{gone.mean():.0%} of the shirt would go, about a third is right")
    return gone


def seen_from_outside(points, corners, faces, neck):
    """Which of these triangles can be seen from outside, level or up to 20 degrees from above. In deep folds at the side the inner wall lies outermost.
    Looks across the body don't count, there one looks out through the collar, and neither do looks from below: under the hem"""
    from mathutils import Vector
    from mathutils.bvhtree import BVHTree

    tree = BVHTree.FromPolygons([Vector(p) for p in points], corners.tolist())
    ways = [np.array([np.cos(a) * np.cos(b), np.sin(a) * np.cos(b), np.sin(b)]) for a in np.arange(24) * np.pi / 12.0 for b in np.radians((0.0, 10.0, 20.0))]
    a, b, c = (points[corners[faces, k]] for k in range(3))
    normal, middle = np.cross(b - a, c - a), (a + b + c) / 3.0
    normal /= np.maximum(np.linalg.norm(normal, axis=1), 1e-12)[:, None]
    out = (middle - neck)[:, :2]
    out /= np.maximum(np.linalg.norm(out, axis=1), 1e-12)[:, None]
    seen = np.zeros(len(faces), bool)
    for way in ways:
        for k in np.nonzero(~seen & (normal @ way > 0.05) & (out @ way[:2] > -0.4))[0]:
            seen[k] = tree.ray_cast(Vector(middle[k] + normal[k] * 0.0002), Vector(way))[0] is None
    return seen


def open_shirt_wall(shirt, arms, neck) -> dict:
    """shirt in metres, standing upright. arms: (shoulder, elbow) of both sides, neck: the neck's joint"""
    import bmesh

    me = shirt.data
    points = np.array([v.co[:] for v in me.vertices])
    me.calc_loop_triangles()
    corners, face = (np.array(q) for q in zip(*((t.vertices[:], t.polygon_index) for t in me.loop_triangles)))
    gone = hidden_wall(points, corners, [tuple(np.array(j[:]) for j in arm) for arm in arms], np.array(neck[:]))
    hidden = np.nonzero(gone)[0]
    seen = hidden[seen_from_outside(points, corners, hidden, np.array(neck[:]))]
    folds = len(seen)
    for _ in range(2):                      # with two rows of faces around them, so that no gap opens at their edge
        near = np.zeros(len(points), bool)
        near[corners[seen]] = True
        seen = np.nonzero(near[corners].any(1))[0]
    gone[seen] = False
    gone = np.bincount(face, ~gone, len(me.polygons)) == 0       # faces with four corners are two triangles here
    bm = bmesh.new()
    bm.from_mesh(me)
    bm.faces.ensure_lookup_table()
    bmesh.ops.delete(bm, geom=[bm.faces[int(k)] for k in np.nonzero(gone)[0]], context="FACES")
    bm.to_mesh(me)
    bm.free()
    me.update()
    print(f"[wall] {int(gone.sum())} of {len(gone)} faces of the shirt were hidden inside and are gone, {folds} lie in folds seen from outside and stay")
    return {"faces": int(gone.sum()), "of": len(gone)}
