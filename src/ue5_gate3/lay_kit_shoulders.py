"""Lays the kit picture over the shoulders, after lay_kit_print.py has laid it around the body.

The kit template has a part for the shoulders: front and back meet on row 582, stripes run there from the neck to the sleeve, and the arm hole
is drawn between chest and sleeve. The first layout never showed it. All cloth behind the shoulder had the last row of the back (538), all in
front the first row of the chest (656), so that part of every kit was a smear with a torn seam.
Here front, back and sleeves count as one cloth above the armpit. Chest, back, outer sleeve and the edge of the collar keep their place in the
picture, and the points between them spread evenly, each in the middle of its neighbours. The sleeves lie as in the first layer. Only the layer PrintUV changes.
"""
import numpy as np

LAYER = "PrintUV"
FRONT_ROW, BACK_ROW = 660.0, 532.0      # the chest from here down and the back from here up stay as they are
FRONT_LOW, BACK_LOW = 735.0, 440.0      # beside the arm hole they give way as far as here
NEAR = 100.0                            # columns from the middle that count as chest and back, beyond is beside the arm hole
SLEEVE = 165.0                          # columns from the middle from where the sleeve stays, with its badges
GIVE = 3.0                              # cm below the armpit line where the two sides of the arm hole may still move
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


def middle_of_neighbours(a, b, pull, free, x, rounds=4000, exact=1e-4):
    """moves the free points until each lies in the pulled middle of its neighbours (conjugate gradients)"""
    n = len(x)
    total = np.bincount(a, pull, n) + np.bincount(b, pull, n)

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
    use = np.isin(kind, (FRONT, BACK, ARM))
    high = places[:, 2] > weld_cm
    whole = np.where(high, 9, kind)          # above the armpit front, back and sleeves are one cloth
    at = np.full(n, -1)
    at[use] = same(np.c_[spot, whole, np.where(high, 0, np.sign(spot[:, 0]))][use])
    m = at.max() + 1
    where = at[use]
    count = np.bincount(where, minlength=m)
    mean = lambda v: np.stack([np.bincount(where, v[use, k], m) / count for k in range(v.shape[1])], 1)
    x, cm = mean(px), mean(places)
    row_front, row_back, sleeve = np.full(m, -1e9), np.full(m, 1e9), np.zeros(m)
    np.maximum.at(row_front, at[kind == FRONT], px[kind == FRONT, 1])
    np.minimum.at(row_back, at[kind == BACK], px[kind == BACK, 1])
    np.maximum.at(sleeve, at[kind == ARM], np.abs(px[kind == ARM, 0] - 512.0))
    inner = np.abs(x[:, 0] - 512.0) < NEAR
    fixed = ((row_front > FRONT_ROW) & (inner | (row_front > FRONT_LOW))) | ((row_back < BACK_ROW) & (inner | (row_back < BACK_LOW))) | (sleeve > SLEEVE)

    # the edge of the collar, and both sides of the arm hole below the line
    name = same(spot)
    of_collar = np.full(name.max() + 1, -1)
    of_collar[name[kind == COLLAR]] = np.nonzero(kind == COLLAR)[0]
    arm, body = np.zeros(name.max() + 1, bool), np.zeros(name.max() + 1, bool)
    arm[name[kind == ARM]] = True
    body[name[np.isin(kind, (FRONT, BACK))]] = True
    corner = np.nonzero(use)[0]
    edge = corner[(of_collar[name[corner]] >= 0) & ~fixed[at[corner]]]
    x[at[edge]] = outside_ring(px[of_collar[name[edge]]])
    fixed[at[edge]] = True
    hole = corner[arm[name[corner]] & body[name[corner]] & (places[corner, 2] < weld_cm - GIVE)]
    fixed[at[hole]] = True

    both = np.nonzero(use & use[after])[0]
    a, b = np.sort(np.stack([at[both], at[after[both]]], 1), 1).T
    a, b = np.unique(np.stack([a, b], 1)[a != b], axis=0).T
    held = connected(a, b, m)
    has = np.zeros(m, bool)
    has[held[fixed]] = True
    free = ~fixed & has[held]
    pull = 1.0 / np.maximum(np.linalg.norm(cm[a] - cm[b], axis=1), 0.05)
    x, turns = middle_of_neighbours(a, b, pull, free, x)
    out = px.copy()
    moving = free.copy()
    moving[at[edge]] = True
    c = corner[moving[at[corner]]]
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
