"""Lays the kit picture over the shoulders, after lay_kit_print.py has laid it around the body.

The kit template has a part for the shoulders: front and back meet on row 582, stripes run there from the neck to the sleeve, and the arm hole
is drawn between chest and sleeve. The first layout never showed it. All cloth behind the shoulder had the last row of the back (538), all in
front the first row of the chest (656), so that part of every kit was a smear with a torn seam.
Here front and back count as one cloth above the armpit. Chest, back and the edge of the collar keep their place in the picture, the arm hole goes to
the arm hole of the picture, and the points between them spread evenly, each in the middle of its neighbours. The upper end of the sleeve moves out to
the same line, the rest with signs and badges stays as in the first layer. Only the layer PrintUV changes.
"""
import numpy as np

LAYER = "PrintUV"
FRONT_ROW, BACK_ROW = 660.0, 532.0      # the chest from here down and the back from here up stay as they are
FRONT_LOW, BACK_LOW = 735.0, 440.0      # beside the arm hole they give way as far as here
NEAR = 100.0                            # columns from the middle that count as chest and back, beyond is beside the arm hole
TRUNK_OFF, SLEEVE_OFF = 2.0, 2.5         # columns that body and sleeve keep off the line, many kits have a grey seam on it
SIGNS = 3.5                             # columns beside the line from where the sleeve stays as it is: makers' signs begin there on every third kit
GIVE = 3.0                              # cm below the armpit line where the two sides of the arm hole may still move
CUT, MIDDLE_ROW = 150.0, 565.0           # rows between corners at one place that count as front and back, on the shoulder it is 118 at most. The middle of a sleeve
# the arm hole of the template, read off hooped and halved kits: columns from the middle for these rows. Below row 708 it runs out to the side seam,
# our chest ends earlier there
HOLE_ROWS, HOLE_COLUMNS = (445.0, 473.0, 540.0, 617.0, 664.0, 708.0, 740.0), (122.0, 121.0, 124.0, 129.5, 132.0, 136.5, 141.0)
# On the shoulder chest and back take the rows of the sleeve beside them, so that stripes run through: the chest from its row FRONT_HOLE up, all of it
# where the sleeve has the row STRIPES (stripes end there), the back between these two rows of its own.
FRONT_HOLE, STRIPES, BACK_HOLE = 665.0, 604.0, (440.0, 539.0)
HOLE_ENDS, BEGIN = (435.0, 735.0), 40.0
RING, RING_WIDE, RING_HIGH, SQUARE = np.array([512.0, 600.0]), 56.0, 54.0, 3.5     # neck ring of the template, a rounded box
FRONT, BACK, ARM, COLLAR = 1, 2, 3, 4


def outside_ring(px):
    """the cloth begins just outside the neck ring: its rim often has a colour of its own, which would run into the shoulder"""
    d = px - RING
    r = ((np.abs(d[:, 0]) / RING_WIDE) ** SQUARE + (np.abs(d[:, 1]) / RING_HIGH) ** SQUARE) ** (1.0 / SQUARE)
    return np.where(r[:, None] < 1.0, RING + d / np.maximum(r, 1e-3)[:, None], px)


def same(keys):
    """a number for each different row"""
    return np.unique(keys, axis=0, return_inverse=True)[1].reshape(-1)


def connected(a, b, n):
    """a label for each point, the same for all that hang together"""
    label = np.arange(n)
    while True:
        low = np.minimum(label[a], label[b])
        new = label.copy()
        np.minimum.at(new, a, low)
        np.minimum.at(new, b, low)
        new = new[new]
        if (new == label).all():
            return label
        label = new


def pulls_of_cloth(at, cm, polygon_start, n):
    """how strongly the points of each edge pull at each other, from the shape of the triangles beside it (cotangents). The result does not depend
    on how the cloth is cut into triangles, so stripes stay straight. Returns the ends of the edges and the pull."""
    size = np.diff(np.r_[polygon_start, n])
    fans = [np.stack([polygon_start[size > k + 1], polygon_start[size > k + 1] + k, polygon_start[size > k + 1] + k + 1], 1) for k in range(1, size.max() - 1)]
    t = at[np.concatenate(fans)]
    t = t[(t >= 0).all(1) & (t[:, 0] != t[:, 1]) & (t[:, 1] != t[:, 2]) & (t[:, 2] != t[:, 0])]
    ends, pull = [], []
    for k in range(3):
        o, i, j = t[:, k], t[:, (k + 1) % 3], t[:, (k + 2) % 3]
        u, v = cm[i] - cm[o], cm[j] - cm[o]
        ends.append(np.sort(np.stack([i, j], 1), 1))
        pull.append((u * v).sum(1) / np.maximum(np.linalg.norm(np.cross(u, v), axis=1), 1e-6) / 2.0)
    edges, name = np.unique(np.concatenate(ends), axis=0, return_inverse=True)
    return edges[:, 0], edges[:, 1], np.clip(np.bincount(name.reshape(-1), np.concatenate(pull)), 0.02, 20.0)


def middle_of_neighbours(a, b, pull, free, x, rounds=4000, exact=1e-4):
    """moves the free points until each lies in the pulled middle of its neighbours (conjugate gradients)"""
    n = len(x)
    total = np.maximum(np.bincount(a, pull, n) + np.bincount(b, pull, n), 1e-9)     # points that hang on nothing stay

    def tension(v):
        return np.stack([total * v[:, k] - np.bincount(a, pull * v[b, k], n) - np.bincount(b, pull * v[a, k], n) for k in range(v.shape[1])], 1)

    out = x.copy()
    rest = np.where(free[:, None], -tension(out), 0.0)
    step = rest / total[:, None]
    way, size = step.copy(), (rest * step).sum(0)
    for turn in range(rounds):
        bend = np.where(free[:, None], tension(way), 0.0)
        far = size / np.maximum((way * bend).sum(0), 1e-30)
        out += way * far
        rest -= bend * far
        step = rest / total[:, None]
        if np.abs(step).max() < exact:
            break
        new = (rest * step).sum(0)
        way = step + way * (new / np.maximum(size, 1e-30))
        size = new
    return out, turn + 1


def seam_by_row(seam, step=6.0, pick=np.min):
    """where a piece ends at the arm hole for each row of the picture: rows, columns from the middle"""
    rows = np.arange(seam[:, 1].min(), seam[:, 1].max() + step, step)
    column = np.abs(seam[:, 0] - 512.0)
    near = [column[np.abs(seam[:, 1] - r) <= step] for r in rows]
    known = np.array([len(c) > 0 for c in near])
    begin = np.array([pick(c) if len(c) else 0.0 for c in near])
    begin = np.interp(rows, rows[known], begin[known])
    for _ in range(3):
        begin = np.convolve(np.pad(begin, 1, mode="edge"), (0.25, 0.5, 0.25), "valid")
    return rows, begin


def spread(places, first, px, weld_cm, polygon_start):
    """places: cm per corner, first: the corner in the first layer, px: in PrintUV, both in pixels of 1,024. Corners of a polygon follow each other."""
    n = len(places)
    after = np.arange(n) + 1
    after[np.r_[polygon_start[1:], n] - 1] = polygon_start      # the next corner around the polygon
    spot = np.round(places * 100.0).astype(np.int64)
    point = same(np.c_[spot, np.round(first / 4.0).astype(np.int64)])
    piece = connected(point, point[after], point.max() + 1)[point]
    kind = np.zeros(n, int)
    for p in np.unique(piece):
        m = piece == p
        if m.sum() < 1500:
            continue
        c0, c1, r0, r1 = first[m, 0].min(), first[m, 0].max(), first[m, 1].min(), first[m, 1].max()
        kind[m] = COLLAR if c0 > 440 and c1 < 590 else ARM if c1 < 470 or c0 > 550 else FRONT if r0 > 600 else BACK if r1 < 600 else 0
    found = [int((kind == k).sum()) for k in (FRONT, BACK, ARM, COLLAR)]
    if min(found) == 0:
        raise RuntimeError(f"shirt without front, back, sleeves or collar: {found}")

    px = px.copy()
    px[kind == ARM] = first[kind == ARM]     # lay_kit_print.py takes the inner strip of the sleeves for a part of the back
    trunk = np.isin(kind, (FRONT, BACK))
    use = trunk | (kind == ARM)
    high = places[:, 2] > weld_cm
    whole = np.where(high & trunk, 9, kind)  # above the armpit front and back are one cloth
    # Under the arm chest, back and the two cut ends of the sleeve meet: front and back stay apart there
    name = same(spot)
    low, top = np.full(n, 1e9), np.full(n, -1e9)
    np.minimum.at(low, name[use], first[use, 1])
    np.maximum.at(top, name[use], first[use, 1])
    end = np.where((top - low)[name] > CUT, np.where(first[:, 1] > MIDDLE_ROW, 1, 2), 0)
    at = np.full(n, -1)
    at[use] = same(np.c_[spot, whole, end][use])
    m = at.max() + 1
    where = at[use]
    count = np.bincount(where, minlength=m)
    mean = lambda v: np.stack([np.bincount(where, v[use, k], m) / count for k in range(v.shape[1])], 1)
    # Above the armpit the back is narrower than in the picture: make each row as wide as there, or prints reach the sleeves
    arms = np.bincount(name[kind == ARM], minlength=n)
    for side in (-1.0, 1.0):
        c = np.nonzero((kind == BACK) & (side * (px[:, 0] - 512.0) > 0) & (px[:, 1] > HOLE_ENDS[0]))[0]
        seam = c[(arms[name[c]] > 0) & high[c]]
        wide = np.interp(px[c, 1], HOLE_ROWS, HOLE_COLUMNS) / np.interp(px[c, 1], *seam_by_row(px[seam], pick=np.max))
        begun = np.clip((px[c, 1] - HOLE_ENDS[0]) / BEGIN, 0.0, 1.0)
        begun = begun * begun * (3.0 - 2.0 * begun)
        px[c, 0] = 512.0 + (px[c, 0] - 512.0) * (1.0 + (np.clip(wide, 1.0, 1.4) - 1.0) * begun)
    x, cm = mean(px), mean(places)
    corner = np.nonzero(use)[0]
    trunk_at = np.zeros(m, bool)
    trunk_at[at[trunk]] = True

    # what stays: chest, back, the edge of the collar, and the edge of the arm hole below the line
    row_front, row_back = np.full(m, -1e9), np.full(m, 1e9)
    np.maximum.at(row_front, at[kind == FRONT], px[kind == FRONT, 1])
    np.minimum.at(row_back, at[kind == BACK], px[kind == BACK, 1])
    inner = np.abs(x[:, 0] - 512.0) < NEAR
    fixed = trunk_at & (((row_front > FRONT_ROW) & (inner | (row_front > FRONT_LOW))) | ((row_back < BACK_ROW) & (inner | (row_back < BACK_LOW))))
    of_collar = np.full(n, -1)
    of_collar[name[kind == COLLAR]] = np.nonzero(kind == COLLAR)[0]
    edge = corner[(of_collar[name[corner]] >= 0) & trunk[corner] & ~fixed[at[corner]]]
    x[at[edge]] = outside_ring(px[of_collar[name[edge]]])
    fixed[at[edge]] = True
    arm_row = np.bincount(name[kind == ARM], first[kind == ARM, 1], n) / np.maximum(arms, 1)
    on_seam = corner[trunk[corner] & (arms[name[corner]] > 0)]
    fixed[at[on_seam[places[on_seam, 2] < weld_cm - GIVE]]] = True

    # Chest, shoulder and back end on the arm hole of the picture. On the shoulder they take the rows of the sleeve, so stripes run through.
    placed = fixed.copy()
    for side in (FRONT, BACK):
        c = on_seam[(kind[on_seam] == side) & high[on_seam] & (px[on_seam, 1] > HOLE_ENDS[0]) & (px[on_seam, 1] < HOLE_ENDS[1])]
        c = c[~placed[at[c]]]
        if side == FRONT:
            row = arm_row[name[c]]
            until = max(np.median(row[np.argsort(np.abs(px[c, 1] - FRONT_HOLE))[:20]]), STRIPES + 12.0)
            share = np.clip((row - STRIPES) / (until - STRIPES), 0.0, 1.0)
        else:
            share = np.clip((px[c, 1] - BACK_HOLE[1]) / (BACK_HOLE[0] - BACK_HOLE[1]), 0.0, 1.0)
        share = share * share * (3.0 - 2.0 * share)
        rows = arm_row[name[c]] * (1.0 - share) + px[c, 1] * share
        # it begins at the armpit with the column it has below, and goes over to the line
        begun = np.clip(np.abs(px[c, 1] - HOLE_ENDS[side == FRONT]) / BEGIN, 0.0, 1.0)
        begun = begun * begun * (3.0 - 2.0 * begun)
        columns = np.abs(px[c, 0] - 512.0) * (1.0 - begun) + (np.interp(rows, HOLE_ROWS, HOLE_COLUMNS) - TRUNK_OFF) * begun
        x[at[c]] = np.c_[512.0 + np.sign(px[c, 0] - 512.0) * columns, rows]
        fixed[at[c]] = True

    a, b, pull = pulls_of_cloth(np.where(trunk, at, -1), cm, polygon_start, n)
    held = connected(a, b, m)
    has = np.zeros(m, bool)
    has[held[fixed]] = True
    free = trunk_at & ~fixed & has[held]
    x, turns = middle_of_neighbours(a, b, pull, free, x)

    # The sleeve lies evenly in the first layer, only its upper end reaches over the arm hole, by about 9 cm: our sleeve is that much longer than the one
    # in the picture. All of that takes the thin strip beside the line, which is plain on most kits, so that signs and sponsors keep their shape.
    trunks = np.bincount(name[trunk], minlength=n)
    out = px.copy()
    for side in (-1.0, 1.0):
        c = np.nonzero((kind == ARM) & (side * (first[:, 0] - 512.0) > 0))[0]
        begins = seam_by_row(first[c][trunks[name[c]] > 0])
        column, row = np.abs(first[c, 0] - 512.0), first[c, 1]
        begin, line = np.interp(row, *begins), np.interp(row, HOLE_ROWS, HOLE_COLUMNS)
        natural = line + SIGNS
        press = (column < natural) & (begin < line)
        column[press] = (natural - (natural - column) * ((SIGNS - SLEEVE_OFF) / (natural - begin)))[press]
        out[c, 0] = 512.0 + side * np.where(press, np.maximum(column, line + SLEEVE_OFF), column)
    moving = fixed & ~placed | free
    moving[at[edge]] = True
    c = corner[moving[at[corner]] & trunk[corner]]
    out[c] = x[at[c]]
    return out, dict(corners=found, points=int(m), free=int(free.sum()), collar=int(len(np.unique(at[edge]))), turns=turns)


def lay_kit_shoulders(obj, armpit_z: float, metres: float = 1.0) -> dict:
    """armpit_z in the units of the mesh, metres = how long one of them is"""
    me = obj.data
    mw = np.array(obj.matrix_world)
    co = np.empty(len(me.vertices) * 3)
    me.vertices.foreach_get("co", co)
    co = (co.reshape(-1, 3) @ mw[:3, :3].T + mw[:3, 3]) * metres * 100.0
    kit = {i for i, slot in enumerate(obj.material_slots) if slot.name.split(".")[0] == "KitCloth"}

    def pixels(name):
        uv = np.empty(len(me.loops) * 2)
        me.uv_layers[name].data.foreach_get("uv", uv)
        uv = uv.reshape(-1, 2) * 1024.0
        uv[:, 1] = 1024.0 - uv[:, 1]
        return uv

    first, px = pixels(me.uv_layers[0].name), pixels(LAYER)
    chosen, start = [], []
    for p in me.polygons:
        if p.material_index in kit and first[p.loop_start, 1] < 1020 and np.abs(first[p.loop_start, 0] - 512.0) < 290:
            start.append(len(chosen))
            chosen.extend(range(p.loop_start, p.loop_start + p.loop_total))
    chosen = np.array(chosen)
    corner = np.empty(len(me.loops), int)
    me.loops.foreach_get("vertex_index", corner)
    new, info = spread(co[corner[chosen]], first[chosen], px[chosen], armpit_z * metres * 100.0, np.array(start))
    info["moved_px"] = [float(v) for v in np.percentile(np.linalg.norm(new - px[chosen], axis=1), [50, 90, 100]).round(1)]
    px[chosen] = new
    px[:, 1] = 1024.0 - px[:, 1]
    me.uv_layers[LAYER].data.foreach_set("uv", (px / 1024.0).ravel())
    print("[shoulders]", info)
    return info
