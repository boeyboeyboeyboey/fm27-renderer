"""The back of the shirt hangs from the shoulder blades.

The artist's shirt is laid close around the body and followed the groove of the spine, 1 to 1.5 cm deep, and the hollow of the lower back, up to 7 cm deep.
From behind a player looked painted. Real cloth spans across both. Here the back panel is seen as a relief from behind: the groove is bridged
completely, the hollow by a good half, and the cloth lies on the smoothed result. Points only ever move backwards, away from the body, so nothing can come through.
"""
import numpy as np

HOLLOW = 0.6                    # share of the hollow of the lower back that is bridged
HALF_WIDTH, SIDE_FADE = 0.18, 0.08      # metres from the middle, fading out over the outer 8 cm: further out the crease under the arm got deeper
TOP, TOP_FADE = 1.51, 0.08      # metres above the ground: nothing moves at the collar
STEP = 0.005                    # grid of the relief
SOFT = 3.2                      # steps, how far the new surface is smoothed
STEEPEST = 1.1                  # the back moves only where it falls away less than this, in cm per cm
LOOSE = 0.7                     # how much further than its neighbour a point can go, per cm of cloth between them
PANEL, BACK = 0.17, 0.56        # the back in the kit picture: this far from the middle column, above this row. The sleeves have a few points there too, they lie too far out to move


def smooth(t):
    t = np.clip(t, 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def outer_line(y):
    """The tightest line over a row of heights that bulges outwards only. nan = nothing there"""
    there = np.nonzero(~np.isnan(y))[0]
    out = y.copy()
    if len(there) < 3:
        return out
    corners = []
    for k in there:
        while len(corners) > 1 and (y[corners[-1]] - y[corners[-2]]) * (k - corners[-2]) <= (y[k] - y[corners[-2]]) * (corners[-1] - corners[-2]):
            corners.pop()
        corners.append(k)
    out[there] = np.interp(there, corners, y[corners])
    return out


def blur(a, width):
    reach = int(3 * width) + 1
    bell = np.exp(-0.5 * (np.arange(-reach, reach + 1) / width) ** 2)
    bell /= bell.sum()
    for axis in (0, 1):
        a = np.apply_along_axis(lambda row: np.convolve(np.pad(row, reach, "edge"), bell, "valid"), axis, a)
    return a


def relief(corners, xs, zs):
    """How far back the cloth lies at every place of the grid, the outermost layer. corners: triangles x 3 x (x, y, z), y grows towards the back"""
    grid = np.full((len(zs), len(xs)), np.nan)
    for tri in corners:
        x, z, y = (tri[:, 0] - xs[0]) / STEP, (tri[:, 2] - zs[0]) / STEP, tri[:, 1]
        i0, i1 = max(int(np.ceil(x.min())), 0), min(int(x.max()), len(xs) - 1)
        k0, k1 = max(int(np.ceil(z.min())), 0), min(int(z.max()), len(zs) - 1)
        area = (x[1] - x[0]) * (z[2] - z[0]) - (x[2] - x[0]) * (z[1] - z[0])
        if i1 < i0 or k1 < k0 or abs(area) < 1e-9:
            continue
        gx, gz = np.meshgrid(np.arange(i0, i1 + 1), np.arange(k0, k1 + 1))
        u = ((gx - x[0]) * (z[2] - z[0]) - (x[2] - x[0]) * (gz - z[0])) / area
        v = ((x[1] - x[0]) * (gz - z[0]) - (gx - x[0]) * (z[1] - z[0])) / area
        height = y[0] * (1.0 - u - v) + y[1] * u + y[2] * v
        part = grid[k0:k1 + 1, i0:i1 + 1]
        nearer = (u >= -1e-6) & (v >= -1e-6) & (u + v <= 1.0 + 1e-6) & ~(part >= height)
        part[nearer] = height[nearer]
    return grid


def shift_of(points, corners, uv):
    """How far every point goes back, in metres. points n x 3 (y grows towards the back), corners triangles x 3, uv their places in the kit picture
    with the row counted from the top"""
    panel = (np.abs(uv[..., 0] - 0.5).max(1) < PANEL) & (uv[..., 1].max(1) < BACK)
    xs, zs = np.arange(-0.24, 0.2401, STEP), np.arange(0.84, 1.5601, STEP)
    seen = relief(points[corners[panel]], xs, zs)
    inside = seen.copy()
    inside[:, np.abs(xs) > HALF_WIDTH] = np.nan
    across = np.array([outer_line(row) for row in inside])
    along = np.array([outer_line(row) for row in across.T]).T
    wanted = across * (1.0 - HOLLOW) + along * HOLLOW
    there = ~np.isnan(wanted)
    filled = lambda a: np.where(there, blur(np.where(there, a, 0.0), SOFT) / np.maximum(blur(there.astype(float), SOFT), 1e-6), 0.0)     # over the places that have cloth only
    far = np.where(there, np.maximum(filled(wanted) - np.nan_to_num(inside), 0.0), 0.0)
    # Where the back turns into the side it falls away steeply. There a shift tears the cloth, and the crease under the arm gets deeper
    steep = np.abs(np.gradient(filled(np.nan_to_num(inside)), STEP, axis=1))
    level = np.where(there, smooth((STEEPEST - steep) / 0.5), 0.0)
    middle = len(xs) // 2
    for side in (range(middle, len(xs)), range(middle, -1, -1)):      # from the middle outwards, once it is steep nothing further out moves
        level[:, list(side)] = np.minimum.accumulate(level[:, list(side)], 1)
    far *= blur(level, 2.0) * smooth((HALF_WIDTH - np.abs(xs)) / SIDE_FADE)[None] * smooth((TOP - zs) / TOP_FADE)[:, None]
    moved = np.zeros(len(points), bool)
    moved[np.unique(corners[panel])] = True
    moved = np.nonzero(moved)[0]
    i, k = np.clip((points[moved, 0] - xs[0]) / STEP, 0, len(xs) - 1.001), np.clip((points[moved, 2] - zs[0]) / STEP, 0, len(zs) - 1.001)
    i0, k0 = i.astype(int), k.astype(int)
    a, b = i - i0, k - k0
    shift = np.zeros(len(points))
    shift[moved] = (far[k0, i0] * (1 - a) + far[k0, i0 + 1] * a) * (1 - b) + (far[k0 + 1, i0] * (1 - a) + far[k0 + 1, i0 + 1] * a) * b
    # No point goes much further than its neighbours, so no edge can get twice as long, not even beside the parts that stay
    ends = edges(corners)
    room = LOOSE * np.linalg.norm(points[ends[:, 0]] - points[ends[:, 1]], axis=1)
    for _ in range(400):
        before = shift.copy()
        np.minimum.at(shift, ends[:, 0], before[ends[:, 1]] + room)
        np.minimum.at(shift, ends[:, 1], before[ends[:, 0]] + room)
        if np.abs(shift - before).max() < 1e-6:
            break
    return shift


def edges(corners):
    return np.unique(np.sort(np.concatenate([corners[:, [0, 1]], corners[:, [1, 2]], corners[:, [2, 0]]]), 1), axis=0)


def torn(points, corners, shift):
    """Edges that get more than twice as long and more than 1 cm longer, there must be none"""
    ends = edges(corners)
    after = points + np.array([0.0, 1.0, 0.0]) * shift[:, None]
    old, new = (np.linalg.norm(p[ends[:, 0]] - p[ends[:, 1]], axis=1) for p in (points, after))
    return int(((new > 2 * old) & (new > old + 0.01)).sum())


def hang_shirt_back(shirt) -> dict:
    """shirt in metres, standing upright, its back towards +Y"""
    me = shirt.data
    points = np.array([v.co[:] for v in me.vertices])
    me.calc_loop_triangles()
    corners = np.array([t.vertices[:] for t in me.loop_triangles])
    uv = np.array([q.uv[:] for q in me.uv_layers["UVMap"].data])[np.array([t.loops[:] for t in me.loop_triangles])]
    uv[..., 1] = 1.0 - uv[..., 1]
    shift = shift_of(points, corners, uv)
    count = torn(points, corners, shift)
    if count:
        raise RuntimeError(f"{count} edges of the shirt would tear")
    for index in np.nonzero(shift > 0.0)[0]:
        me.vertices[int(index)].co.y += shift[index]
    me.update()
    print(f"[back] {int((shift > 0.0005).sum())} points moved, at most {shift.max() * 100:.1f} cm")
    return {"points": int((shift > 0.0005).sum()), "most_cm": float(shift.max() * 100)}
