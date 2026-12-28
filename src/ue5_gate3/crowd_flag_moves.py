"""How supporters wave their flags: where the pole is at every moment, what the cloth does behind it, and how the person who holds it stands.
Metres, z up, the person looks along -y and has his left at +x, as in crowd_moves.py. bake_crowd_flags.py imports this file.

The cloth is a net of points with real weight, pulled along by its edge on the pole and slowed down by the air. Nothing of its shape is drawn
by hand."""
import math

import numpy as np

import crowd_moves

TAU = 2 * math.pi
FPS = 24            # pictures of the cloth per second, blended in between
ALONG, DOWN = 25, 17        # points of the cloth away from the pole and along it
AIR = 1.2           # kg per cubic metre
CLOTH = 0.11        # kg per square metre, thin polyester
CARRIED = 0.13      # kg of air per square metre that a wide cloth takes along when it moves against its face

# Large flag: 2.7 m of pole above the lower hand, 0.35 m below. Small one: a stick for one hand
SIZES = {
    "large": dict(above=2.70, below=0.35, thick=0.016, fly=2.00, hoist=1.40),
    "small": dict(above=0.95, below=0.12, thick=0.007, fly=0.78, hoist=0.52),
}


HANDS_APART = 0.34      # metres between the two hands on a large pole


def pole_direction(side, ahead):
    """The way from the lower hand to the tip: side = degrees towards the person's left, ahead = degrees towards the pitch."""
    a, b = math.radians(side), math.radians(ahead)
    return np.array([math.sin(a), -math.cos(a) * math.sin(b), math.cos(a) * math.cos(b)])


def eight(m):
    """The tip draws a lying eight."""
    s = math.sin(TAU * m)
    return np.array([0.04 - 0.09 * s, -0.30, 1.08]), pole_direction(52 * s, 24 + 15 * math.sin(2 * TAU * m + 0.6))


def sweep(m):
    s = math.sin(TAU * m)
    return np.array([-0.02 - 0.07 * s, -0.31, 1.04]), pole_direction(8 + 40 * s, 30 + 7 * math.cos(TAU * m))


def circle(m):
    """Held high, the tip goes round."""
    s, c = math.sin(TAU * m), math.cos(TAU * m)
    return np.array([-0.05 * s, -0.22, 1.28 + 0.03 * c]), pole_direction(34 * s, 20 + 24 * c)


def hold(m):
    s, c = math.sin(TAU * m), math.cos(TAU * m)
    return np.array([-0.03, -0.27, 1.02]), pole_direction(-13 + 4 * s, 15 + 3 * c)


def shoulder(m):
    s, c = math.sin(TAU * m), math.cos(TAU * m)
    return np.array([0.03, -0.25, 1.05]), pole_direction(31 + 4 * s, 9 + 4 * c)


def other_shoulder(m):
    s, c = math.sin(TAU * m), math.cos(TAU * m)
    return np.array([-0.05, -0.26, 1.04]), pole_direction(-33 + 4 * s, 13 + 4 * c)


def shake(m):
    s = math.sin(TAU * m)
    return np.array([-0.27 + 0.06 * s, -0.20, 1.70]), pole_direction(30 * s - 6, 22 + 8 * math.cos(TAU * m))


def wave(m):
    s = math.sin(TAU * m)
    return np.array([-0.27 + 0.09 * s, -0.22, 1.66 + 0.03 * math.cos(2 * TAU * m)]), pole_direction(46 * s, 20 + 6 * math.cos(TAU * m))


def lowered(m):
    s = math.sin(TAU * m)
    return np.array([-0.33, -0.24, 1.52]), pole_direction(-27 + 5 * s, 24 + 3 * math.cos(TAU * m))


# name, size, path, seconds of one round of the pole, rounds in the stored piece, pictures of the person per round, wind in m/s (left, back, up).
# The first of a size are the waving ones, "still" the quiet ones
CLIPS = [
    ("eight", "large", eight, 2.6, 2, 12, (0.7, 0.5, 0.0), False),
    ("sweep", "large", sweep, 3.3, 2, 12, (-0.6, 0.7, 0.0), False),
    ("circle", "large", circle, 2.4, 2, 12, (0.6, -0.4, 0.0), False),
    ("hold", "large", hold, 6.0, 1, 8, (1.7, 0.7, 0.0), True),
    ("shoulder", "large", shoulder, 6.0, 1, 8, (1.5, -0.5, 0.0), True),
    ("shake", "small", shake, 0.78, 4, 12, (0.6, 0.5, 0.0), False),
    ("wave", "small", wave, 1.25, 3, 12, (-0.6, 0.6, 0.0), False),
    ("lowered", "small", lowered, 5.0, 1, 8, (-2.4, 0.7, 0.0), True),
    ("other shoulder", "large", other_shoulder, 6.0, 1, 8, (-1.7, 0.3, 0.0), True),
]
ON_SEAT = 0.43      # metres: who holds a large flag stands on his seat, or the crowd hides him


def pairs(first, second, colours):
    """Threads between points, sorted into groups in which no point comes twice, so that a whole group can be pulled straight at once."""
    return [(first[colours == c], second[colours == c]) for c in np.unique(colours)]


class Cloth:
    def __init__(self, fly, hoist):
        i, j = np.meshgrid(np.arange(ALONG), np.arange(DOWN), indexing="ij")
        number = i * DOWN + j
        self.fly, self.hoist, self.number = fly, hoist, number
        self.rest = np.stack([i / (ALONG - 1) * fly, j / (DOWN - 1) * hoist], -1).reshape(-1, 2)
        self.groups = []
        for di, dj, soft in ((1, 0, 0.0), (0, 1, 0.0), (1, 1, 2e-6), (1, -1, 2e-6), (2, 0, 8e-4), (0, 2, 8e-4)):
            a = number[: ALONG - di, max(0, -dj): DOWN - max(0, dj)]
            b = number[di:, max(0, dj): DOWN + min(0, dj)]
            ii, jj = i[: ALONG - di, max(0, -dj): DOWN - max(0, dj)], j[: ALONG - di, max(0, -dj): DOWN - max(0, dj)]
            colour = (ii // max(di, 1)) % 2 if di else (jj // max(dj, 1)) % 2
            for p, q in pairs(a.ravel(), b.ravel(), colour.ravel()):
                self.groups.append((p, q, np.linalg.norm(self.rest[q] - self.rest[p], axis=1)[:, None], soft))
        self.weight = np.ones((ALONG * DOWN, 1))
        self.weight[number[0]] = 0          # sewn to the pole

    def faces(self, points):
        """The way each point of the cloth faces."""
        g = points.reshape(ALONG, DOWN, 3)
        n = np.cross(np.gradient(g, axis=0), np.gradient(g, axis=1))
        return (n / (np.linalg.norm(n, axis=-1, keepdims=True) + 1e-9)).reshape(-1, 3)


def fly(clip):
    """Moves the cloth of one clip. Gives, for every stored picture, the points (ALONG x DOWN), the way they face, the lower hand and the pole."""
    name, size, path, seconds, rounds, _, breeze, still = clip
    S = SIZES[size]
    cloth = Cloth(S["fly"], S["hoist"])
    pictures = round(seconds * rounds * FPS)
    steps = 40 if size == "large" else 48
    length = seconds * rounds
    h = length / pictures / steps
    random = np.random.default_rng(len(name) * 7 + rounds)
    gusts = [(random.integers(1, 5 if still else 9), random.uniform(0, TAU, 3), random.normal(0, 1, 3), random.normal(0, 2.2, 3)) for _ in range(6)]
    breeze = np.array(breeze)
    along = cloth.rest[:, 1:2]

    def edge(t):
        grip, way = path((t / seconds) % 1.0)
        top = grip + way * (S["above"] - 0.03)
        return grip, way, top - way * along[cloth.number[0]]

    grip, way, seam = edge(0.0)
    aside = breeze / np.linalg.norm(breeze)
    points = np.repeat(seam, ALONG, 0).reshape(DOWN, ALONG, 3).transpose(1, 0, 2).reshape(-1, 3) + cloth.rest[:, :1] * (aside * 0.95 - way * 0.2)
    speed = np.zeros_like(points)
    gravity = np.array([0, 0, -9.81])
    kept = []
    warm = pictures * (2 if seconds * rounds > 4 else 3)
    for picture in range(warm + pictures):
        for step in range(steps):
            t = ((picture - warm - 1) * steps + step + 1) * h        # picture k is moment k of the pole's path, as for the person
            wind = np.repeat(breeze[None], len(points), 0)
            strong = 0.45 * np.linalg.norm(breeze) if still else 0.6
            for wave_number, start, way_of, where in gusts:
                wind = wind + strong * 0.6 * way_of * np.sin(TAU * wave_number * t / length + points @ where[:, None] + start)
            n = cloth.faces(points)
            against = wind - speed
            across = (against * n).sum(1, keepdims=True)
            push = across * n * (1 - np.exp(-0.5 * AIR * 1.25 / (CLOTH + CARRIED) * np.abs(across) * h))
            slide = against - across * n
            rub = slide * (1 - np.exp(-0.5 * AIR * 0.05 / CLOTH * np.linalg.norm(slide, axis=1, keepdims=True) * h))
            fall = gravity - (n @ gravity)[:, None] * n * CARRIED / (CLOTH + CARRIED)
            speed = speed + push + rub + fall * h
            # threads rub on each other: neighbours calm each other down
            g = speed.reshape(ALONG, DOWN, 3)
            padded = np.pad(g, ((1, 1), (1, 1), (0, 0)), mode="edge")
            around = (padded[2:, 1:-1] + padded[:-2, 1:-1] + padded[1:-1, 2:] + padded[1:-1, :-2]) / 4
            speed = (g + (around - g) * min(1.0, 9.0 * h)).reshape(-1, 3)
            before = points
            points = points + speed * h * cloth.weight
            grip, way, seam = edge(t)
            points[cloth.number[0]] = seam
            for p, q, rest, soft in cloth.groups:
                d = points[q] - points[p]
                far = np.linalg.norm(d, axis=1, keepdims=True) + 1e-9
                wp, wq = cloth.weight[p], cloth.weight[q]
                give = wp + wq + (soft / (h * h) if soft else 0.0)
                pull = d / far * (far - rest) / np.maximum(give, 1e-6)
                points[p] += wp * pull
                points[q] -= wq * pull
            speed = (points - before) / h
        kept.append((points.copy(), grip, way))
    # The end runs over into the beginning: the last quarter is mixed with what came before the first picture
    out = []
    last = max(pictures // 4, 4)
    for k in range(pictures):
        points, grip, way = kept[warm + k]
        mix = (k - (pictures - last) + 1) / (last + 1)
        if mix > 0:
            mix = mix * mix * (3 - 2 * mix)
            points = points * (1 - mix) + kept[warm + k - pictures][0] * mix
        out.append((points, cloth.faces(points), grip, way))
    return out


def person(moves, clip):
    """The one who holds it, as a clip for bake_crowd_people.pose_corners: stands, both hands (one for a small flag) at the pole."""
    name, size, path, _, _, _, _, still = clip

    def moment(body, m):
        grip, way = path(m)
        lean = 2 + 26 * max(0.0, -way[1] - 0.2)
        turns, hips = moves.standing(body, lean=lean if size == "large" else 2, yaw=30 * way[0], sway=0.07 * way[0], drop=0.04,
                                     look=(-18 * way[0], -7 if not still else 2), feet=0.15)
        marks = [("r", grip)] + ([("l", grip + way * HANDS_APART)] if size == "large" else [])
        if size == "small":
            turns = moves.hands(body, turns, hips, left=(0.10, 0.30, -0.30) if still else (0.30, 0.24, -0.10), hint=(0.6, -0.1, -1))
        for hand, mark in marks:
            wrist = mark
            for _ in range(3):          # the pole lies in the palm, 8 cm beyond the wrist
                sx = 1 if hand == "l" else -1
                turned = body.reach(turns, hips, crowd_moves.arm_bones(hand), wrist, np.array([0.7 * sx, 0.1, -1.0]))
                places = body.place(dict(turned), hips)
                ahead = turned[f"hand_{hand}"] @ (body.head[f"hand_{hand}"] - body.head[f"lowerarm_{hand}"])
                wrist = mark - 0.08 * ahead / np.linalg.norm(ahead)
            turns = turned
        moment.miss = max(getattr(moment, "miss", 0), *(np.linalg.norm(body.place(dict(turns), hips)[f"hand_{hand}"] + 0.08 * (
            lambda v: v / np.linalg.norm(v))(turns[f"hand_{hand}"] @ (body.head[f"hand_{hand}"] - body.head[f"lowerarm_{hand}"])) - mark) for hand, mark in marks))
        return turns, hips + np.array([0, 0, ON_SEAT if size == "large" else 0.0])
    return moment
