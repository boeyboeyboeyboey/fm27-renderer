"""Lays the kit picture around the shirt instead of projecting it from the front and the back.

The flat projection smears everything that faces sideways, squeezes sponsors and numbers, and leaves out the outer strip of the kit picture
with the piping. Here a point's place across the panel is its distance along the cloth from the middle of the chest or the back, as a share
of the distance to the side seam. It goes to a UV layer of its own, PrintUV: seams, creases, sweat and dirt stay on the first one.
"""
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree

LAYER = "PrintUV"
HALF_PANEL_PX = 151.0      # from the middle of a panel to its last column that shows. The panels are 354 to 670 in the kit template, but their
                           # outer 7 pixels are a seam allowance with its own shade (a grey stripe on some white shirts)
ALLOWANCE_PX = 7.0
INNER = 0.8                # share of the panel that keeps its scale
FRONT_PX, BACK_PX = 655.0, 539.0    # front from here down, back from here up; the collar ring lies between
Z_STEP, ANGLES = 0.01, 240
SMOOTH_ROUNDS = 1500
RINGS = 4                  # points around a fold that give way as well
BACKWARDS, STRETCHED = -0.05, 3.0     # speed of the picture along the cloth that counts as a fold, 1 = as usual


def smooth(t):
    t = np.clip(t, 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def blur(a, rounds, axis, wrap):
    for _ in range(rounds):
        if wrap:
            a = (np.roll(a, 1, axis) + 2 * a + np.roll(a, -1, axis)) / 4
        else:
            p = np.concatenate([a[:1], a, a[-1:]], 0)
            a = (p[:-2] + 2 * p[1:-1] + p[2:]) / 4
    return a


def fill(row, wrap=True):
    ok = ~np.isnan(row)
    i = np.arange(len(row))
    if wrap:
        n = len(row)
        return np.interp(i, np.concatenate([i[ok] - n, i[ok], i[ok] + n]), np.tile(row[ok], 3))
    return np.interp(i, i[ok], row[ok])


def lay_kit_print(obj, armpit_z: float, metres: float = 1.0) -> dict:
    """armpit_z in metres, metres = how long one unit of the mesh is"""
    me = obj.data
    mw = np.array(obj.matrix_world)
    co = np.empty(len(me.vertices) * 3)
    me.vertices.foreach_get("co", co)
    co = (co.reshape(-1, 3) @ mw[:3, :3].T + mw[:3, 3]) * metres
    uv = np.empty(len(me.loops) * 2)
    me.uv_layers[0].data.foreach_get("uv", uv)
    uv = uv.reshape(-1, 2)
    px = np.c_[uv[:, 0], 1.0 - uv[:, 1]] * 1024.0
    kit = {i for i, s in enumerate(obj.material_slots) if s.name.split(".")[0] == "KitCloth"}

    panel = np.zeros(len(me.polygons), int)     # 1 front, 2 back
    for p in me.polygons:
        if p.material_index in kit:
            q = px[p.loop_start:p.loop_start + p.loop_total]
            if np.abs(q[:, 0] - 512.0).max() <= 161.0:
                panel[p.index] = 1 if q[:, 1].min() >= FRONT_PX else 2 if q[:, 1].max() <= BACK_PX else 0
    faces = [tuple(me.polygons[i].vertices) for i in np.nonzero(panel)[0]]
    side = {1: set(), 2: set()}
    for i in np.nonzero(panel)[0]:
        side[panel[i]].update(me.polygons[i].vertices)
    # front and back do not share points along the seam of the picture, but places
    key = lambda i: tuple(np.round(co[i] / 2e-4).astype(int))
    back_places = {key(i) for i in side[2]}
    seam = np.array([co[i] for i in side[1] if key(i) in back_places and abs(co[i][0]) > 0.08])
    tree = BVHTree.FromPolygons([Vector(c) for c in co], faces)
    torso = co[sorted(side[1] | side[2])]
    z0, z1 = torso[:, 2].min() + 0.004, torso[:, 2].max()
    levels = np.arange(z0, z1, Z_STEP)

    mid = np.array([[(lambda b: (b[:, k].min() + b[:, k].max()) / 2 if len(b) else np.nan)(torso[np.abs(torso[:, 2] - z) < 0.012]) for k in (0, 1)] for z in levels])
    mid[:, 0] = 0.0
    mid[:, 1] = blur(fill(mid[:, 1], False)[:, None], 6, 0, False)[:, 0]
    turn = np.linspace(-np.pi, np.pi, ANGLES, endpoint=False)          # 0 = middle of the chest (-Y), + towards +X
    way = np.c_[np.sin(turn), -np.cos(turn)]
    rad = np.full((len(levels), ANGLES), np.nan)
    for i, z in enumerate(levels):
        for k in range(ANGLES):
            far = Vector((mid[i, 0] + way[k, 0] * 0.6, mid[i, 1] + way[k, 1] * 0.6, z))
            hit = tree.ray_cast(far, Vector((-way[k, 0], -way[k, 1], 0.0)), 0.6)[0]
            if hit is not None:
                rad[i, k] = 0.6 - (far - hit).length
    known = (~np.isnan(rad)).mean(1) > 0.6
    first, last = np.nonzero(known)[0][[0, -1]]
    for i in range(len(levels)):
        rad[i] = fill(rad[i]) if known[i] else np.nan
    for k in range(ANGLES):                              # the uneven hem and the open neck take the nearest full level
        rad[:, k] = fill(rad[:, k], False)
    rad = blur(blur(rad, 4, 1, True), 3, 0, False)       # no steps where a crease begins

    pts = rad[:, :, None] * way[None]
    step = np.linalg.norm(np.roll(pts, -1, 1) - pts, axis=2)            # from angle k to k + 1
    m = ANGLES // 2                                                    # index of angle 0
    right = np.concatenate([np.zeros((len(levels), 1)), np.cumsum(step[:, m:], 1)], 1)              # 0 to +180 degrees
    left = np.concatenate([np.zeros((len(levels), 1)), np.cumsum(step[:, :m][:, ::-1], 1)], 1)      # 0 to -180 degrees

    def lookup(table, zi, ang):
        zi = np.clip(zi, 0, len(levels) - 1.001)
        a = np.clip(ang / np.pi * m, 0, m - 1e-6)
        i, k = zi.astype(int), a.astype(int)
        fz, fa = zi - i, a - k
        return (table[i, k] * (1 - fa) + table[i, k + 1] * fa) * (1 - fz) + (table[i + 1, k] * (1 - fa) + table[i + 1, k + 1] * fa) * fz

    seam_ang = np.zeros((len(levels), 2))
    spread = []
    s_ang = np.arctan2(seam[:, 0], -(seam[:, 1] - np.interp(seam[:, 2], levels, mid[:, 1])))
    for j, sign in enumerate((1.0, -1.0)):
        sel = (np.sign(s_ang) == sign) & (seam[:, 2] < armpit_z)
        spread.append(np.degrees(np.percentile(np.abs(s_ang[sel]), [2, 50, 98])).round(0).tolist())
        row = np.array([np.median(np.abs(s_ang[sel & (np.abs(seam[:, 2] - z) < 0.02)])) if (sel & (np.abs(seam[:, 2] - z) < 0.02)).any() else np.nan for z in levels])
        seam_ang[:, j] = blur(fill(row, False)[:, None], 12, 0, False)[:, 0]
    zi_all = np.arange(len(levels), dtype=float)
    to_seam = np.stack([lookup(right, zi_all, seam_ang[:, 0]), lookup(left, zi_all, seam_ang[:, 1])], 1)
    half = np.stack([right[:, -1], left[:, -1]], 1)
    around = half.copy()           # up to the middle of the back at every level, also above the armpit
    pit = int(np.clip((armpit_z - 0.02 - z0) / Z_STEP, 0, len(levels) - 1))
    for t in (to_seam, half):      # above the armpit the arm holes cut the panels, their scale stays
        t[pit:] = t[pit]

    def around_body(c):
        """how far points lie along the cloth from the middle of the chest, their angle and their level"""
        zi = (c[:, 2] - z0) / Z_STEP
        ang = np.arctan2(c[:, 0], -(c[:, 1] - np.interp(c[:, 2], levels, mid[:, 1])))
        return np.where(ang >= 0, lookup(right, zi, np.abs(ang)), lookup(left, zi, np.abs(ang))), ang, zi

    # The seam wanders by a centimetre or two from the smooth line above: let each panel end where its own cloth ends
    reach = {}
    for side_no in (1, 2):
        c = co[sorted(side[side_no])]
        s, ang, zi = around_body(c)
        k = (ang < 0).astype(int)
        d = s if side_no == 1 else np.where(k == 0, np.interp(zi, zi_all, half[:, 0]), np.interp(zi, zi_all, half[:, 1])) - s
        rule = to_seam if side_no == 1 else half - to_seam
        reach[side_no] = rule.copy()
        for j in (0, 1):
            row = np.array([np.percentile(d[(k == j) & (np.abs(zi - i) < 1.3)], 98) if i < pit and ((k == j) & (np.abs(zi - i) < 1.3)).sum() > 8 else np.nan for i in range(len(levels))])
            row = np.where(np.abs(row - rule[:, j]) < 0.04, row, np.nan)
            row[pit:] = rule[pit:, j]
            reach[side_no][:, j] = blur(fill(row, False)[:, None], 4, 0, False)[:, 0]

    layer = me.uv_layers.get(LAYER) or me.uv_layers.new(name=LAYER, do_init=False)
    out = uv.copy()
    moved = []
    for i in np.nonzero(panel)[0]:
        p = me.polygons[i]
        v = np.array(p.vertices)
        c = co[v]
        # a point over the middle line keeps its own side
        s, ang, zi = around_body(c)
        k = np.where(ang >= 0, 0, 1)
        at_level = lambda table: np.where(k == 0, np.interp(zi, zi_all, table[:, 0]), np.interp(zi, zi_all, table[:, 1]))
        width = at_level(reach[panel[i]])
        d = s if panel[i] == 1 else at_level(around) - s
        flat = np.abs(c[:, 0])           # near the shoulders the cloth lies flat, there the distance to the side counts
        up = smooth((c[:, 2] - armpit_z - 0.06) / 0.06)
        d = d * (1 - up) + flat * up
        # The inner part keeps the scale of the whole panel, only the outer part moves closer to leave out the allowance. The arm holes cut it off themselves.
        r = np.minimum(d / width, 1.0)
        whole, last = HALF_PANEL_PX + ALLOWANCE_PX, HALF_PANEL_PX + ALLOWANCE_PX * up
        x = 512.0 + np.sign(c[:, 0]) * np.where(r < INNER, whole * r, whole * INNER + (last - whole * INNER) * (r - INNER) / (1.0 - INNER))
        loops = np.arange(p.loop_start, p.loop_start + p.loop_total)
        moved.append(np.abs(x - px[loops, 0]).max())
        out[loops, 0] = x / 1024.0
    # Where the cloth folds over itself the angle runs backwards while the cloth goes on: even x out there, between the points around it
    corner = np.empty(len(me.loops), int)
    me.loops.foreach_get("vertex_index", corner)
    normal = np.empty(len(me.polygons) * 3)
    me.polygons.foreach_get("normal", normal)
    normal = normal.reshape(-1, 3) @ np.linalg.inv(mw[:3, :3])
    normal /= np.linalg.norm(normal, axis=1, keepdims=True)
    usual = {1: HALF_PANEL_PX / to_seam[:pit].mean(), 2: HALF_PANEL_PX / (half - to_seam)[:pit].mean()}

    def run(x_of, side_no, outside):
        """per face how fast x grows around the body, 1 = as usual, below 0 = backwards. outside: 1 for the outer face of the cloth, 0 for the rest"""
        out_ = []
        for i, o in zip(np.nonzero(panel == side_no)[0], outside):
            v = np.array(me.polygons[i].vertices)
            along = np.cross((0.0, 0.0, 1.0), normal[i])
            size = np.linalg.norm(along)
            if size < 0.3 or o == 0:
                out_.append(1.0)        # lies flat, no sideways direction
                continue
            along /= size
            c = co[v] - co[v].mean(0)
            t = np.c_[c @ along, c @ np.cross(normal[i], along)]
            grow = np.linalg.lstsq(t, x_of(v) - x_of(v).mean(), rcond=None)[0][0]
            out_.append((grow if side_no == 1 else -grow) * o * 1024.0 / usual[side_no])
        return np.array(out_)

    wrong, wrong_after, evened = 0, 0, 0
    for side_no in (1, 2):
        members = np.nonzero(panel == side_no)[0]
        loops = np.concatenate([np.arange(me.polygons[i].loop_start, me.polygons[i].loop_start + me.polygons[i].loop_total) for i in members])
        ids, at = np.unique(corner[loops], return_inverse=True)
        x = np.zeros(len(ids))
        np.add.at(x, at, out[loops, 0])
        x /= np.bincount(at)
        new = np.full(len(co), -1)
        new[ids] = np.arange(len(ids))
        count = {}
        for i in members:
            v = new[np.array(me.polygons[i].vertices)].tolist()
            for q in zip(v, v[1:] + v[:1]):
                q = (min(q), max(q))
                count[q] = count.get(q, 0) + 1
        a, b = np.array(sorted(count)).T
        length = np.linalg.norm(co[ids[a]] - co[ids[b]], axis=1)
        pull = 1.0 / np.maximum(length, 5e-4)
        total = np.bincount(np.r_[a, b], np.r_[pull, pull], len(ids))
        around = lambda v: (np.bincount(a, v[b] * pull, len(ids)) + np.bincount(b, v[a] * pull, len(ids))) / total
        # the seams at the side, the arm holes and the neck stay, the open hem does not
        other = {key(i) for i in side[3 - side_no]}
        rim = np.zeros(len(ids), bool)
        for q, n in count.items():
            if n == 1:
                rim[list(q)] = True
        fixed = rim & ((co[ids][:, 2] > z0 + 0.03) | np.array([key(i) in other for i in ids]))
        # The cloth has an outer and an inner face, joined at the hem. Without its sharp edges it falls apart into the two, each looks one way
        # apart from its folds. Only the outer one counts.
        part = list(range(len(members)))

        def top(i):
            while part[i] != i:
                part[i] = part[part[i]]
                i = part[i]
            return i

        edge_of = {}
        for m, i in enumerate(members):
            for q in me.polygons[i].edge_keys:
                n = edge_of.setdefault(q, m)
                if n != m and normal[i] @ normal[members[n]] > 0.3:
                    part[top(n)] = top(m)
        part = np.array([top(m) for m in range(len(members))])
        first_co = co[[me.polygons[i].vertices[0] for i in members]]
        away = np.sign(normal[members, 0] * first_co[:, 0] + normal[members, 1] * (first_co[:, 1] - np.interp(first_co[:, 2], levels, mid[:, 1])))
        outside = np.zeros(len(members))
        for m in np.unique(part):
            if (part == m).sum() > 500:
                outside[part == m] = max(0.0, np.sign(away[part == m].sum()))      # nobody sees the inner one
        speed = run(lambda v: x[new[v]], side_no, outside)
        low = co[:, 2] < armpit_z + 0.03
        flagged = [i for i, r in zip(members, speed) if (r < BACKWARDS or r > STRETCHED) and low[np.array(me.polygons[i].vertices)].all()]
        wrong += len(flagged)
        far = np.abs(x[a] - x[b]) * 1024.0 > 2.2 * length * 620.0 + 2.0     # farther apart in the picture than on the cloth
        bad = np.bincount(np.r_[a[far], b[far]], minlength=len(ids)) > 0
        for i in flagged:
            bad[new[np.array(me.polygons[i].vertices)]] = True
        for _ in range(RINGS):
            bad |= (np.bincount(a, bad[b], len(ids)) + np.bincount(b, bad[a], len(ids))) > 0
        bad &= ~fixed
        even = x
        for _ in range(SMOOTH_ROUNDS):
            even = np.where(bad, around(even), even)
        left_over = sum(1 for i, r in zip(members, run(lambda v: even[new[v]], side_no, outside)) if (r < BACKWARDS or r > STRETCHED) and low[np.array(me.polygons[i].vertices)].all())
        if left_over < len(flagged):        # some small folds are better left alone
            x = even
            evened += int(bad.sum())
        wrong_after += min(left_over, len(flagged))
        out[loops, 0] = x[at]
    layer.data.foreach_set("uv", out.ravel())
    info = dict(front=int((panel == 1).sum()), back=int((panel == 2).sum()), chest_px_per_m=float(HALF_PANEL_PX / to_seam[pit - 5].mean()), back_px_per_m=float(HALF_PANEL_PX / (half - to_seam)[pit - 5].mean()),
                seam_deg=[float(np.degrees(seam_ang[len(levels) // 4].mean())), float(np.degrees(seam_ang[pit].mean()))], moved_px=[float(np.median(moved)), float(np.max(moved))])
    info.update(evened_out=evened, wrong_faces=[wrong, wrong_after])
    print("[print]", info, "seam angles", spread, "levels", len(levels), first, last)
    return info
