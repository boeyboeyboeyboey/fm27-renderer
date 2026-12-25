"""Goalkeeper gloves and long sleeves for the ten player bodies.

    blender -b --factory-startup --python prepare_keeper_gloves.py -- [--bodies DIR] [--variants Male_BT2,...] [--out-dir DIR]

The gloves are the body's own artist-made hand: the skin is copied, freed of nails and knuckle lines and moved outwards. So they follow every
pose with the same weights and the hand can't come through. The long sleeve is one tube. Its top lies on the last centimetres of the short sleeve
and copies that surface, its picture and its weights, so the two move as one and no hem shows; from there it narrows to a loose fit around the
arm and ends under the strap. Gloves and sleeves are a mesh of their own on the same skeleton; the plugin puts it on goalkeepers only.
Glove UVs are not a picture layout, the material draws the glove from them:
  UVMap: x 0 at the wrist to 1 at the finger tip, y 0 back of the hand to 1 palm. Glove2: x 0 to 1 over the wrist strap (below 0 = hand),
  y how far around a finger or the hand from its middle line, 0 to 1. The sleeve wears the kit's own material: below the old hem its UVMap lies
  37 to 49% of the way down the short sleeve of the kit picture, so stripes run on to the wrist. Nearer the cuff that material lets the cloth
  flutter, and sponsors sit there.
"""
import argparse
import sys
from pathlib import Path

import bpy
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree

ASSETS = Path(r"E:\Projects\fm27-renderer\downloads\stage_b_assets")
FINGERS = ("thumb", "index", "middle", "ring", "pinky")
GLOVE_M = 0.0064        # fingers: foam and latex around them
HAND_M = 0.0074         # back and palm
STRAP_M = 0.0074        # the strap lies over the sleeve
STRAP_LONG_M = 0.072    # photos: 6 to 8 cm
SLEEVE_M = 0.0034       # at the wrist, under the strap
SLEEVE_LOOSE_M = 0.0085 # around the forearm and the elbow
SLEEVE_END_M = 0.018    # above the wrist, hidden by the strap
OVERLAP_M = 0.035       # how far the tube reaches up over the short sleeve
NARROW_M = 0.125        # from the width of the short sleeve to the loose fit
COLUMNS = 40
PICTURE = (0.49, 0.37)    # the long part wears this stretch of the short sleeve, 0 shoulder to 1 cuff: of 600 keeper kits the fewest have a badge there
CUFF = 0.90             # the last tenth is a cuff in another colour on 4 of 10 kits, it would be a ring around the upper arm


def smooth(t):
    t = np.clip(t, 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def body_arrays(body):
    me = body.data
    mw = np.array(body.matrix_world)
    co = np.empty(len(me.vertices) * 3)
    me.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3) @ mw[:3, :3].T + mw[:3, 3]
    groups = [g.name for g in body.vertex_groups]
    weights = [{groups[e.group]: e.weight for e in v.groups if e.weight > 1e-4} for v in me.vertices]
    return co, weights


def weld(co, faces, weights):
    """FBX splits points along picture seams; equal places become one point again."""
    _, first, inv = np.unique(np.round(co / 1e-5).astype(np.int64), axis=0, return_index=True, return_inverse=True)
    inv = inv.ravel()
    out, seen = [], set()
    for f in faces:
        g = tuple(dict.fromkeys(int(inv[i]) for i in f))
        if len(g) >= 3 and frozenset(g) not in seen:
            seen.add(frozenset(g))
            out.append(g)
    return co[first], out, [weights[i] for i in first]


def neighbours(n, faces):
    near = [set() for _ in range(n)]
    for f in faces:
        for a, b in zip(f, f[1:] + f[:1]):
            near[a].add(b)
            near[b].add(a)
    return near


def edge_points(faces):
    count = {}
    for f in faces:
        for a, b in zip(f, f[1:] + f[:1]):
            k = (min(a, b), max(a, b))
            count[k] = count.get(k, 0) + 1
    return {i for k, c in count.items() if c == 1 for i in k}


def relax(co, near, fixed, rounds, keep=0.5):
    """Smooths without shrinking (Taubin)."""
    idx = [np.array(sorted(s), int) for s in near]
    co = co.copy()
    for _ in range(rounds):
        for step in (keep, -keep * 1.05):
            mean = np.array([co[i].mean(0) if len(i) else co[k] for k, i in enumerate(idx)])
            d = (mean - co) * step
            d[fixed] = 0.0
            co += d
    return co


def normals(co, faces):
    n = np.zeros_like(co)
    for f in faces:
        p = co[list(f)]
        k = np.cross(p[1] - p[0], p[2] - p[0]) if len(f) == 3 else np.cross(p[2] - p[0], p[3] - p[1])
        for i in f:
            n[i] += k
    return n / np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)


def spread(values, near, rounds):
    """Evens out a number or direction per point with its neighbours."""
    idx = [np.array(sorted(s | {k}), int) for k, s in enumerate(near)]
    for _ in range(rounds):
        values = np.array([values[i].mean(0) for i in idx])
    return values


def clip(co, faces, weights, value):
    """Cuts the faces along value = 0 and keeps the part above it, so that an edge is straight and doesn't follow the triangles."""
    co, weights, value, made, out = list(co), list(weights), list(value), {}, []

    def between(a, b):
        k = (min(a, b), max(a, b))
        if k not in made:
            t = value[a] / (value[a] - value[b])
            made[k] = len(co)
            co.append(co[a] + (co[b] - co[a]) * t)
            weights.append({n: weights[a].get(n, 0.0) * (1 - t) + weights[b].get(n, 0.0) * t for n in set(weights[a]) | set(weights[b])})
            value.append(0.0)
        return made[k]

    for f in faces:
        g = []
        for a, b in zip(f, f[1:] + f[:1]):
            if value[a] >= 0:
                g.append(a)
            if (value[a] > 0) != (value[b] > 0) and value[a] != 0 and value[b] != 0:
                g.append(between(a, b))
        g = tuple(dict.fromkeys(g))
        if len(g) >= 3:
            out.append(g)
    return np.array(co), out, weights


def along(p, a, b):
    d = b - a
    return float(np.dot(p - a, d) / np.dot(d, d))


def mix(a, b, t):
    return {n: a.get(n, 0.0) * (1 - t) + b.get(n, 0.0) * t for n in set(a) | set(b)}


def corner_share(p, tri):
    """How much each corner of a triangle counts at a point on it."""
    a, b, c = tri
    n = np.cross(b - a, c - a)
    area = max(np.dot(n, n), 1e-18)
    u, v = np.dot(np.cross(c - b, p - b), n) / area, np.dot(np.cross(a - c, p - c), n) / area
    out = np.clip([u, v, 1 - u - v], 0, 1)
    return out / out.sum()


def sleeve(body, co_all, w_all, skin, shoulder, elbow, wrist, side):
    """One tube from the end of the short sleeve to the wrist strap, in rows down the arm and columns around it, the first column below the arm."""
    me = body.data
    uv = me.uv_layers[0].data
    kit = [i for i, s in enumerate(body.material_slots) if s.name.split(".")[0] == "KitCloth"]
    on_arm = np.array([sum(v for n, v in w.items() if n.endswith(f"_{side}") and n.startswith(("upperarm", "lowerarm"))) for w in w_all]) > 0.25
    tris, tri_uv = [], []
    me.calc_loop_triangles()
    for t in me.loop_triangles:
        x = np.mean([uv[l].uv[0] for l in t.loops]) * 1024.0
        if t.material_index in kit and all(on_arm[i] for i in t.vertices) and (x > 575 if side == "l" else x < 449):
            tris.append(tuple(t.vertices))
            tri_uv.append([(uv[l].uv[0] * 1024.0, (1.0 - uv[l].uv[1]) * 1024.0) for l in t.loops])
    shirt = BVHTree.FromPolygons([Vector(v) for v in co_all], tris)
    s_co, s_faces, s_w = skin
    s_tris = [(f[0], f[k], f[k + 1]) for f in s_faces for k in range(1, len(f) - 1)]
    arm = BVHTree.FromPolygons([Vector(v) for v in s_co], s_tris)

    upper, fore = np.linalg.norm(elbow - shoulder), np.linalg.norm(wrist - elbow)
    line = lambda d: shoulder + (elbow - shoulder) * d / upper if d < upper else elbow + (wrist - elbow) * (d - upper) / fore

    def around(d):
        """A point on the bones d metres from the shoulder, and the directions down the arm, up and to the front there"""
        near = np.array([line(d + e) for e in np.linspace(-0.03, 0.03, 7)])
        way = near[-1] - near[0]
        way /= np.linalg.norm(way)
        top = np.array([0.0, 0.0, 1.0]) - way * way[2]
        top /= np.linalg.norm(top)
        front = np.array([0.0, -1.0, 0.0]) + way * way[1]
        front -= top * (front @ top)
        return near.mean(0), way, top, front / np.linalg.norm(front)

    # the middle of the flesh, because the bones run close to the skin at the wrist
    places = np.arange(0.08, upper + fore + 0.021, 0.005)
    shift = []
    for d in places:
        mid, way, top, front = around(d)
        flat = s_co - mid
        ring_of = flat[(np.abs(flat @ way) < 0.012) & (np.linalg.norm(flat, axis=1) < 0.12)]
        shift.append([(ring_of @ x).min() / 2 + (ring_of @ x).max() / 2 for x in (top, front)] if len(ring_of) > 12 else [np.nan] * 2)
    shift = np.array(shift)
    for k in range(2):
        known = ~np.isnan(shift[:, k])
        shift[:, k] = np.convolve(np.pad(np.interp(places, places[known], shift[known, k]), 3, "edge"), np.ones(7) / 7, "valid")

    def frame(d):
        mid, _, top, front = around(d)
        return mid + top * np.interp(d, places, shift[:, 0]) + front * np.interp(d, places, shift[:, 1]), top, front

    def hit(tree, d, ang):
        mid, top, front = frame(d)
        out = np.cos(ang) * top + np.sin(ang) * front
        p, _, k, _ = tree.ray_cast(Vector(mid + out * 0.3), Vector(-out), 0.3)
        return (None, None, None, mid, out) if p is None else (np.array(p), k, (np.array(p) - mid) @ out, mid, out)

    angles = np.linspace(-np.pi, np.pi, COLUMNS + 1)[:-1]
    steps = np.arange(0.09, 0.24, 0.002)
    hem = np.array([max((d for d in steps if hit(shirt, d, x)[0] is not None), default=np.nan) for x in angles])
    if np.isnan(hem).any():
        raise RuntimeError("no short sleeve found all the way round")
    ring = lambda v, n: v if n == 0 else ring((np.roll(v, 1) + 2 * v + np.roll(v, -1)) / 4, n - 1)
    hem = np.minimum(ring(hem, 2), hem) - 0.002
    last = upper + fore - SLEEVE_END_M
    rows = [("on", x) for x in np.linspace(1, 0, 6)] + [("off", x) for x in np.r_[0.012, np.linspace(0.05, 1, 30)]]
    q = np.zeros((len(rows), COLUMNS, 3))
    pic = np.zeros((len(rows), COLUMNS + 1, 2))
    wts = [[None] * COLUMNS for _ in rows]
    width = np.zeros((len(rows), COLUMNS))
    base = np.zeros((len(rows), COLUMNS, 3))
    for r, (kind, x) in enumerate(rows):
        for c, ang in enumerate(angles):
            d = hem[c] - OVERLAP_M * x if kind == "on" else hem[c] + (last - hem[c]) * x
            if kind == "on":
                p, k, rad, mid, out = hit(shirt, d, ang)
                share = corner_share(p, co_all[list(tris[k])])
                pic[r, c] = share @ np.array(tri_uv[k])
                w = {}
                for i, v in zip(tris[k], share):
                    w = {n: w.get(n, 0.0) + w_all[i].get(n, 0.0) * v for n in set(w) | set(w_all[i])}
                wts[r][c] = w
                width[r, c] = rad + 0.0008 + 0.0024 * (1 - x)
            else:
                p, k, rad, mid, out = hit(arm, d, ang)
                for more in np.arange(0.003, 0.05, 0.003):                # the bodies have no skin far up inside the short sleeve
                    if p is None:
                        p, k, rad, _, _ = hit(arm, d + more, ang)
                if p is None:
                    raise RuntimeError(f"no arm found {d:.3f} m from the shoulder")
                left = upper + fore - d                                   # to the wrist
                loose = SLEEVE_M + (SLEEVE_LOOSE_M - SLEEVE_M) * smooth((left - STRAP_LONG_M + 0.004) / 0.035)
                t = float(smooth((d - hem[c]) / NARROW_M))
                share = corner_share(p, s_co[list(s_tris[k])])
                w = {}
                for i, v in zip(s_tris[k], share):
                    w = {n: w.get(n, 0.0) + s_w[i].get(n, 0.0) * v for n in set(w) | set(s_w[i])}
                wts[r][c] = mix(wts[5][c], w, t)
                width[r, c] = max(rad + loose, width[5, c] * (1 - t) + (rad + loose) * t)
                far = PICTURE[0] + (PICTURE[1] - PICTURE[0]) * x
                pic[r, c] = (582.0 + 188.0 * far if side == "l" else 442.0 - 188.0 * far), 0.0
            base[r, c] = mid + out * max(width[r, c] - 0.004, 0.0)
            q[r, c] = mid + out * width[r, c]
    limit = 582.0 + 188.0 * CUFF if side == "l" else 442.0 - 188.0 * CUFF
    for r in range(1, 6):
        pic[r, :, 0] = pic[0, :, 0] + (limit - pic[0, :, 0]) * r / 5
    # around the picture: the seam below the arm is the first and the last column
    low, high = 426.0, 704.0        # 420 to 710 with a margin: right on the edge the picture beside the sleeve shone through as a thin line
    even = np.linspace(low, high, COLUMNS + 1)
    for r, (kind, x) in enumerate(rows):
        if kind == "on":
            y = pic[r, :COLUMNS, 1].copy()
            first = np.arange(COLUMNS) < COLUMNS // 4
            y = np.where(first & (y > 600), y - 290, y)
            y = np.where((np.arange(COLUMNS) > 3 * COLUMNS // 4) & (y < 530), y + 290, y)
            pic[r, :COLUMNS, 1] = np.clip(y, low, high)
            pic[r, COLUMNS] = pic[r, 0, 0], high
            pic[r, 0, 1] = low
        else:
            t = float(smooth(x / 0.5))
            pic[r, :, 1] = pic[5, :, 1] * (1 - t) + even * t
            pic[r, COLUMNS, 0] = pic[r, 0, 0]
    cell = lambda r, c: r * COLUMNS + c % COLUMNS
    picture = lambda r, c: (pic[r, c, 0] / 1024.0, 1.0 - pic[r, c, 1] / 1024.0)
    faces, corners = [], []
    for r in range(len(rows) - 1):
        for c in range(COLUMNS):
            f = [(r, c), (r + 1, c), (r + 1, c + 1), (r, c + 1)]
            faces.append(f)
    flat = q.reshape(-1, 3)
    a, b, e = (flat[cell(*faces[0][k])] for k in (0, 1, 3))
    if np.dot(np.cross(b - a, e - a), a - frame(hem[0])[0]) < 0:         # faces look outwards on both arms
        faces = [f[::-1] for f in faces]
    corners = [[picture(*k) for k in f] for f in faces]
    ids = [tuple(cell(*k) for k in f) for f in faces]
    down = np.repeat([[x if kind == "off" else 0.0, 1.0 if side == "l" else -1.0] for kind, x in rows], COLUMNS, axis=0)
    plain = np.array([[picture(r, c) for c in range(COLUMNS)] for r in range(len(rows))]).reshape(-1, 2)
    print(f"[gloves] sleeve {side}: hem {hem.min():.3f} to {hem.max():.3f} m from the shoulder, picture x {pic[:6, :, 0].min():.0f} to {pic[:6, :, 0].max():.0f}")
    return "Sleeve", flat, ids, [w for row in wts for w in row], plain, down, base.reshape(-1, 3), corners


def make(body, arm, name, out_dir):
    co_all, w_all = body_arrays(body)
    skin = [i for i, s in enumerate(body.material_slots) if s.name.split(".")[0] == "Skin"]
    head = {b.name: np.array(arm.matrix_world @ b.head_local) for b in arm.data.bones}
    tail = {b.name: np.array(arm.matrix_world @ b.tail_local) for b in arm.data.bones}
    parts = []
    for side in ("l", "r"):
        wrist, elbow, shoulder = head[f"hand_{side}"], head[f"lowerarm_{side}"], head[f"upperarm_{side}"]
        up = (elbow - wrist) / np.linalg.norm(elbow - wrist)       # from the wrist to the elbow
        fore = np.linalg.norm(elbow - wrist)
        finger = {f: f"{f}_%02d_{side}" for f in FINGERS}
        is_hand = lambda n: n == f"hand_{side}" or n.endswith(f"metacarpal_{side}") or (n.endswith(f"_{side}") and n.split("_")[0] in FINGERS)
        is_arm = lambda n: n.endswith(f"_{side}") and n.startswith(("lowerarm", "upperarm")) or is_hand(n)
        in_arm = np.array([sum(v for n, v in w.items() if is_arm(n)) for w in w_all]) > 0.5
        faces = [tuple(p.vertices) for p in body.data.polygons if p.material_index in skin and all(in_arm[i] for i in p.vertices)]
        co, faces, weights = weld(co_all, faces, w_all)
        used = sorted({i for f in faces for i in f})
        new = {o: k for k, o in enumerate(used)}
        co, weights, faces = co[used], [weights[i] for i in used], [tuple(new[i] for i in f) for f in faces]
        upper_dir = (elbow - shoulder) / np.linalg.norm(elbow - shoulder)

        # the palm side of the hand: away from the back, seen across the knuckles
        across = head[f"index_01_{side}"] - head[f"pinky_01_{side}"]
        point = head[f"middle_01_{side}"] - wrist
        palm = np.cross(across, point)
        palm /= np.linalg.norm(palm)
        if np.dot(head[f"middle_03_{side}"] - head[f"middle_01_{side}"], palm) < 0:   # relaxed fingers bend towards the palm
            palm = -palm

        def piece(mesh, rounds):
            c, fs, ws = mesh
            ids = sorted({i for f in fs for i in f})
            m = {o: k for k, o in enumerate(ids)}
            fs, c, ws = [tuple(m[i] for i in f) for f in fs], c[ids], [ws[i] for i in ids]
            near = neighbours(len(ids), fs)
            rim = np.zeros(len(ids), bool)
            rim[list(edge_points(fs))] = True
            p = relax(c, near, rim, rounds)
            return ws, fs, near, rim, p, spread(normals(p, fs), near, 3), (p - wrist) @ up

        # gloves: hand and strap
        ws, fs, near, rim, p, n, a = piece(clip(co, faces, weights, STRAP_LONG_M - (co - wrist) @ up), 14)
        n -= np.outer((n @ up) * smooth(a / 0.02), up)      # the strap stands straight off the arm, otherwise its edge is ragged
        n /= np.linalg.norm(n, axis=1, keepdims=True)
        tip, fing = np.zeros(len(p)), np.zeros(len(p))
        for k in range(len(p)):
            best, share = None, 0.0
            for f in FINGERS:
                s = sum(v for b, v in ws[k].items() if b.startswith(f + "_0"))
                if s > share:
                    best, share = f, s
            if best and share > 0.35:
                b1, b3 = head[finger[best] % 1], tail[finger[best] % 3]
                t = along(p[k], b1, b3)
                tip[k], fing[k] = 0.42 + 0.58 * np.clip(t, 0, 1), min(1.0, share * 1.3)
            else:
                tip[k] = 0.42 * np.clip(along(p[k], wrist, head[f"middle_01_{side}"]), 0, 1)
        tip, fing = spread(tip, near, 2), spread(fing, near, 2)
        side_of = n @ palm                                           # 1 palm, -1 back
        thick = HAND_M + (GLOVE_M - HAND_M) * fing
        thick = np.where(a > 0.0, STRAP_M + (thick - STRAP_M) * (1 - smooth(a / 0.012)), thick)
        thick = spread(thick, near, 2)
        q = p + n * thick[:, None]
        strap = a / STRAP_LONG_M
        uv = np.c_[tip, 0.5 + 0.5 * side_of]
        uv2 = np.c_[strap, np.abs(side_of)]
        parts.append(("Glove", q, fs, ws, uv, uv2, p, None))

        parts.append(sleeve(body, co_all, w_all, (co, faces, weights), shoulder, elbow, wrist, side))

    # one mesh, with the rims of the strap turned in so that no open edge shows
    verts, polys, slot, uvs, uvs2, wts, corner, soft = [], [], [], [], [], [], [], []
    for mat, q, fs, ws, uv, uv2, p, corners in parts:
        base = len(verts)
        verts += [tuple(v) for v in q]; uvs += [tuple(v) for v in uv]; uvs2 += [tuple(v) for v in uv2]; wts += ws
        polys += [tuple(base + i for i in f) for f in fs]; slot += [mat] * len(fs)
        corner += corners or [[tuple(uv[i]) for i in f] for f in fs]
        soft += [True] * len(fs)
        inner = {}
        count = {}
        for f in fs:
            for x, y in zip(f, f[1:] + f[:1]):
                count[(x, y)] = count.get((x, y), 0) + 1
        for (x, y) in [k for k in count if (k[1], k[0]) not in count]:
            for i in (x, y):
                if i not in inner:
                    inner[i] = len(verts)
                    verts.append(tuple(p[i] + (q[i] - p[i]) * 0.15)); uvs.append(tuple(uv[i])); uvs2.append(tuple(uv2[i])); wts.append(ws[i])
            polys.append((base + y, base + x, inner[x], inner[y])); slot.append(mat)
            corner.append([tuple(uv[y]), tuple(uv[x]), tuple(uv[x]), tuple(uv[y])])
            soft.append(False)
    me = bpy.data.meshes.new(name)
    inv = np.linalg.inv(np.array(body.matrix_world))
    me.from_pydata((np.array(verts) @ inv[:3, :3].T + inv[:3, 3]).tolist(), [], polys)
    for m in ("Glove", "Sleeve"):
        me.materials.append(bpy.data.materials.new(m))
    me.polygons.foreach_set("material_index", [0 if s == "Glove" else 1 for s in slot])
    me.polygons.foreach_set("use_smooth", soft)
    for layer in ("UVMap", "Glove2", "PrintUV"):     # the sleeve lies the same in both layouts of the kit picture
        l = me.uv_layers.new(name=layer)
        for k, poly in enumerate(me.polygons):
            for n, loop in enumerate(poly.loop_indices):
                l.data[loop].uv = corner[k][n] if layer != "Glove2" else uvs2[me.loops[loop].vertex_index]
    ob = bpy.data.objects.new(name, me)
    bpy.context.collection.objects.link(ob)
    ob.matrix_world = body.matrix_world
    used_groups = sorted({b for w in wts for b in w})
    vg = {b: ob.vertex_groups.new(name=b) for b in used_groups}
    for i, w in enumerate(wts):
        total = sum(w.values())
        for b, v in w.items():
            vg[b].add([i], v / total, "REPLACE")
    ob.parent = arm
    ob.matrix_world = body.matrix_world
    ob.modifiers.new("Armature", "ARMATURE").object = arm
    me.validate()
    print(f"[gloves] {name}: {len(verts)} points, {len(polys)} faces, glove {sum(s == 'Glove' for s in slot)}")
    if out_dir:
        bpy.ops.object.select_all(action="DESELECT")
        arm.select_set(True); ob.select_set(True)
        bpy.context.view_layer.objects.active = arm
        Path(out_dir).mkdir(parents=True, exist_ok=True)
        # as the bodies are exported (prepare_stage_b3_player_meshes.py)
        bpy.ops.export_scene.fbx(filepath=str(Path(out_dir) / f"{name}.fbx"), use_selection=True, object_types={"ARMATURE", "MESH"}, axis_forward="-Y",
                                 axis_up="Z", global_scale=1.0, apply_scale_options="FBX_SCALE_ALL", mesh_smooth_type="FACE", add_leaf_bones=False,
                                 primary_bone_axis="Y", secondary_bone_axis="X", armature_nodetype="NULL")
    return ob


def load_body(folder, variant):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.fbx(filepath=str(Path(folder) / f"SKM_FM27_Player_{variant}.fbx"))
    arm = next(o for o in bpy.data.objects if o.type == "ARMATURE")
    return next(o for o in bpy.data.objects if o.type == "MESH"), arm


def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    ap = argparse.ArgumentParser()
    ap.add_argument("--bodies", default=str(ASSETS / "bodies_shorts2"))
    ap.add_argument("--variants", default=",".join(f"{s}_BT{i}" for s in ("Male", "Female") for i in range(5)))
    ap.add_argument("--out-dir", default=str(ASSETS / "keeper_gloves2"))
    a = ap.parse_args(argv)
    for v in a.variants.split(","):
        body, arm = load_body(a.bodies, v)
        make(body, arm, f"SKM_FM27_Keeper_{v}", a.out_dir)


if __name__ == "__main__":
    main()
