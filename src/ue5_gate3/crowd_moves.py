"""What the fans do. Every clip gives, for a moment (0 to 1), how each bone is turned in space and where the hips are.
Metres, z up, a fan looks along -y, his left is +x (as MakeHuman). Seated poses come from the CC0 pack poses01
(https://static.makehumancommunity.org/assets/assetpacks.html), arms and legs reach for points.

bake_crowd_people.py imports this file as crowd_moves.
"""
import math

import numpy as np

IDENTITY = np.eye(3)
FORWARD = np.array([0, -1.0, 0])
UP = np.array([0, 0, 1.0])
LEFT = np.array([1.0, 0, 0])
# BVH files are y up. This matrix turns their axes into z up.
BVH_TO_Z_UP = np.array([[1, 0, 0], [0, 0, -1], [0, 1, 0.0]])
TAU = 2 * math.pi
SEAT = 0.55

# BVH joint name for each rig bone
BONE_TO_BVH = dict(
    pelvis="spine05",
    spine_01="spine04",
    spine_02="spine02",
    spine_03="spine01",
    neck_01="neck02",
    head="head",
)
for side, side_upper in (("l", "L"), ("r", "R")):
    BONE_TO_BVH.update({
        f"clavicle_{side}": f"shoulder01.{side_upper}",
        f"upperarm_{side}": f"upperarm02.{side_upper}",
        f"lowerarm_{side}": f"lowerarm02.{side_upper}",
        f"hand_{side}": f"wrist.{side_upper}",
        f"thigh_{side}": f"upperleg02.{side_upper}",
        f"calf_{side}": f"lowerleg02.{side_upper}",
        f"foot_{side}": f"foot.{side_upper}",
    })


def rotation(axis, degrees):
    """Matrix that turns by degrees around the axis vector."""
    unit_axis = np.asarray(axis, float)
    unit_axis = unit_axis / np.linalg.norm(unit_axis)
    angle = math.radians(degrees)
    cross_matrix = np.array([
        [0, -unit_axis[2], unit_axis[1]],
        [unit_axis[2], 0, -unit_axis[0]],
        [-unit_axis[1], unit_axis[0], 0],
    ])
    return IDENTITY + math.sin(angle) * cross_matrix + (1 - math.cos(angle)) * cross_matrix @ cross_matrix


def between(start, end):
    """Matrix that turns the direction start onto the direction end."""
    start = start / np.linalg.norm(start)
    end = end / np.linalg.norm(end)
    cross = np.cross(start, end)
    cosine = start @ end
    if cosine < -0.9999:
        # opposite directions: a half turn around z, the cross product is no help there
        return rotation([0, 0, 1], 180)
    cross_matrix = np.array([
        [0, -cross[2], cross[1]],
        [cross[2], 0, -cross[0]],
        [-cross[1], cross[0], 0],
    ])
    return IDENTITY + cross_matrix + cross_matrix @ cross_matrix / (1 + cosine)


def sin_turn(fraction):
    """Sine over one full cycle: a fraction of 1.0 is one whole turn of the clip."""
    return math.sin(TAU * fraction)


def cos_turn(fraction):
    """Cosine over one full cycle, see sin_turn."""
    return math.cos(TAU * fraction)


def arm_bones(side):
    return (f"upperarm_{side}", f"lowerarm_{side}", f"hand_{side}")


def leg_bones(side):
    return (f"thigh_{side}", f"calf_{side}", f"foot_{side}")


def read_bvh(path):
    """Reads a BVH motion file and returns the global turn matrix of every named joint, in z up axes.
    Only the last frame is used: the pose files hold one frame."""
    tokens = open(path).read().split()
    joints = []         # [name, parent index] for each joint, in file order
    parent_stack = []
    current = 0
    channels = []       # (joint index, channel name) in file order
    i = 0
    while tokens[i] != "MOTION":
        token = tokens[i]
        if token in ("ROOT", "JOINT"):
            joints.append([tokens[i + 1], parent_stack[-1] if parent_stack else None])
            current = len(joints) - 1
            i += 2
            continue
        if token == "End":
            joints.append([None, parent_stack[-1]])
            current = len(joints) - 1
            i += 2
            continue
        if token == "{":
            parent_stack.append(current)
        elif token == "}":
            parent_stack.pop()
        elif token == "CHANNELS":
            count = int(tokens[i + 1])
            channels += [(current, name) for name in tokens[i + 2:i + 2 + count]]
            i += 2 + count
            continue
        i += 1
    frame_count = int(tokens[i + 2])
    values = [float(x) for x in tokens[i + 6:]]
    values = values[(frame_count - 1) * len(channels):frame_count * len(channels)]
    local_turns = {}
    axis_vectors = {"X": [1, 0, 0], "Y": [0, 1, 0], "Z": [0, 0, 1]}
    for (joint, channel), value in zip(channels, values):
        if channel.endswith("rotation"):
            local_turns[joint] = local_turns.get(joint, IDENTITY) @ rotation(axis_vectors[channel[0]], value)
    global_turns = {}
    for k, (name, parent) in enumerate(joints):
        parent_turn = global_turns[parent] if parent is not None else IDENTITY
        global_turns[k] = parent_turn @ (BVH_TO_Z_UP @ local_turns.get(k, IDENTITY) @ BVH_TO_Z_UP.T)
    return {name: global_turns[k] for k, (name, parent) in enumerate(joints) if name}


class Body:
    """One skeleton: each bone's rest head position and parent, and the order to place the bones in (parents first)."""

    def __init__(self, bones):
        self.head = {name: np.array(bone[0]) for name, bone in bones.items()}
        self.parent = {name: bone[2] for name, bone in bones.items()}
        self.order = []

        def add(name):
            if name in self.order:
                return
            if self.parent[name]:
                add(self.parent[name])
            self.order.append(name)

        for name in bones:
            add(name)

    def place(self, turns, hips):
        """Head position of every bone with the hips at hips. A bone with no turn of its own copies its parent's turn,
        so turns is filled in as well."""
        positions = {}
        for name in self.order:
            parent = self.parent[name]
            if name not in turns:
                turns[name] = turns[parent] if parent in turns else IDENTITY
            if name == "pelvis":
                positions[name] = np.array(hips)
            elif parent and parent in positions:
                positions[name] = positions[parent] + turns[parent] @ (self.head[name] - self.head[parent])
            else:
                positions[name] = self.head[name] + np.array(hips) - self.head["pelvis"]
        return positions

    def reach(self, turns, hips, chain, target, hint):
        """Turns two bones so that the third one starts at the target. The joint between the two points towards hint."""
        upper, lower, end_bone = chain
        turns = dict(turns)
        for name in (upper, lower, end_bone):
            turns.pop(name, None)
        for name in self.order:
            # what hangs on the hand follows it
            current = name
            while current:
                if current == end_bone and name != end_bone:
                    turns.pop(name, None)
                current = self.parent[current]
        base = turns.get(self.parent[upper])
        shoulder_position = self.place(dict(turns), hips)[upper]
        base = base if base is not None else IDENTITY
        upper_length = np.linalg.norm(self.head[lower] - self.head[upper])
        lower_length = np.linalg.norm(self.head[end_bone] - self.head[lower])
        offset = np.asarray(target, float) - shoulder_position
        reach_length = min(max(np.linalg.norm(offset), abs(upper_length - lower_length) + 0.02), upper_length + lower_length - 0.004)
        direction = offset / np.linalg.norm(offset)
        along = (upper_length * upper_length - lower_length * lower_length + reach_length * reach_length) / (2 * reach_length)
        across = math.sqrt(max(upper_length * upper_length - along * along, 0))
        hint_direction = np.asarray(hint, float)
        hint_direction = hint_direction - direction * (hint_direction @ direction)
        hint_direction = hint_direction / np.linalg.norm(hint_direction)
        joint_point = shoulder_position + direction * along + hint_direction * across
        tip_point = shoulder_position + direction * reach_length
        turns[upper] = between(base @ (self.head[lower] - self.head[upper]), joint_point - shoulder_position) @ base
        turns[lower] = between(turns[upper] @ (self.head[end_bone] - self.head[lower]), tip_point - joint_point) @ turns[upper]
        turns[end_bone] = turns[lower]
        return turns


class Moves:
    """The clips. clips() gives, for each clip name, a list of (frame count, seconds, function(body, moment)) entries."""

    def __init__(self, packs):
        poses_folder = packs.rstrip("/") + "/poses01/poses/"
        self.sit = {}
        sitting_files = dict(
            default="callharvey3d_sittingdefault",
            natural="callharvey3d_sittingnatural",
            lap="sweetan008_sitting-pose",
            crossed="callharvey3d_sittinglegscrossed",
            lean="anrico_sitting07",
            side="anrico_sitting03",
            turn="anrico_sitting10",
        )
        for pose_key, file_name in sitting_files.items():
            joint_turns = read_bvh(f"{poses_folder}{file_name}/{file_name}.bvh")
            self.sit[pose_key] = {bone: joint_turns[joint] for bone, joint in BONE_TO_BVH.items() if joint in joint_turns}

    def seated(self, body, name="default", lean=0.0, yaw=0.0, breath=0.0, look=(0, 0), height=SEAT, hips=(0, 0)):
        """Seated pose from the sitting file called name, leaned, turned and breathing. The head looks at the look angles."""
        turns = dict(self.sit[name])
        hip_position = np.array([hips[0], hips[1], height])
        body_turn = rotation(LEFT, lean) @ rotation(UP, yaw)
        for bone in turns:
            if bone == "pelvis" or bone.startswith(("thigh", "calf", "foot")):
                continue
            if bone == "spine_01":
                turns[bone] = (rotation(LEFT, lean * 0.5) @ rotation(UP, yaw * 0.4)) @ turns[bone]
            else:
                turns[bone] = body_turn @ turns[bone]
        for bone in turns:
            if bone in ("spine_02", "spine_03", "neck_01", "head") or bone.startswith(("clavicle", "upperarm", "lowerarm", "hand")):
                turns[bone] = rotation(LEFT, -1.3 * breath) @ turns[bone]
        # the head looks at the pitch whatever the back does
        turns["head"] = (rotation(UP, look[0]) @ rotation(LEFT, look[1])
                         @ between(turns["head"] @ FORWARD, FORWARD + np.array([0, 0, -0.12])) @ turns["head"])
        # and stays upright: at most 8 degrees of a tilt to the side are left
        gaze, crown = turns["head"] @ FORWARD, turns["head"] @ UP
        level = UP - gaze * (UP @ gaze)
        level /= np.linalg.norm(level)
        tilt = math.degrees(math.atan2(np.cross(crown, level) @ gaze, crown @ level))
        turns["head"] = rotation(gaze, tilt - max(-8.0, min(8.0, tilt))) @ turns["head"]
        turns["neck_01"] = (turns["neck_01"] + turns["head"]) / 2
        u, _, v = np.linalg.svd(turns["neck_01"])
        turns["neck_01"] = u @ v
        if name != "crossed":           # both feet on the floor, and not out in the row in front
            places = body.place(dict(turns), hip_position)
            for side, sx in (("l", 1), ("r", -1)):
                foot = places[f"foot_{side}"]
                target = np.array([foot[0], max(foot[1], hip_position[1] - 0.44), 0.09])
                turns = body.reach(turns, hip_position, leg_bones(side), target, FORWARD + 0.6 * UP)
                turns[f"foot_{side}"] = rotation(UP, 10 * sx)
        return turns, hip_position

    def standing(self, body, lean=0.0, yaw=0.0, sway=0.0, drop=0.03, rise=0.0, look=(0, 0), feet=0.12, knees=0.0):
        """Standing pose. The feet stay on the floor unless rise lifts everything."""
        turns = {}
        hip_height = body.head["pelvis"][2] - body.head["foot_l"][2] + 0.09
        hip_position = np.array([sway, 0.03 + 0.002 * lean, hip_height - drop + rise])
        turns["pelvis"] = rotation(UP, yaw * 0.3)
        for k, bone in enumerate(("spine_01", "spine_02", "spine_03")):
            turns[bone] = rotation(LEFT, lean * (k + 1) / 3) @ rotation(UP, yaw * (k + 2) / 4)
        turns["head"] = rotation(UP, look[0]) @ rotation(LEFT, look[1] + 5)
        turns["neck_01"] = rotation(LEFT, lean * 0.6) @ rotation(UP, yaw * 0.6)
        for side in ("l", "r"):
            turns[f"clavicle_{side}"] = turns["spine_03"]
        for side, sx in (("l", 1), ("r", -1)):
            target = np.array([sx * feet, 0.03, 0.09 + max(0, rise - knees)])
            turns = body.reach(turns, hip_position, leg_bones(side), target, FORWARD + np.array([0.15 * sx, 0, 0]))
            turns[f"foot_{side}"] = rotation(LEFT, 35 * min(1, rise / 0.2) if rise > 0 else 0)
        return turns, hip_position

    def hands(self, body, turns, hips, left=None, right=None, hint=None, shrug=0.0):
        """Puts the hands on targets given from the middle between the shoulders as (outwards, forwards, up)."""
        for side, target, sx in (("l", left, 1), ("r", right, -1)):
            if target is None:
                continue
            turns = dict(turns)
            turns[f"clavicle_{side}"] = rotation(FORWARD, sx * shrug) @ turns["spine_03"]
            places = body.place(dict(turns), hips)
            middle = (places["upperarm_l"] + places["upperarm_r"]) / 2
            frame = turns["spine_03"] if target[2] < 0.25 else IDENTITY
            goal = middle + frame @ np.array([sx * target[0], -target[1], target[2]])
            hint_point = hint or (0.5, -0.1, -1.0)
            turns = body.reach(turns, hips, arm_bones(side), goal, np.array([sx * hint_point[0], -hint_point[1], hint_point[2]]))
        return turns

    def clips(self):
        def idle(name, k, amp=15, lean=0.0, arms=None):
            def clip_moment(body, moment):
                turns, hip = self.seated(
                    body, name,
                    lean=lean + 1.5 * sin_turn(moment + k * 0.13),
                    yaw=3 * sin_turn(moment + 0.2 * k),
                    breath=sin_turn(2 * moment),
                    look=(amp * sin_turn(moment + 0.37 * k), 3 * cos_turn(moment + 0.2 * k)),
                )
                if arms:
                    turns = self.hands(body, turns, hip, **arms)
                return turns, hip
            return clip_moment

        def clap(standing_pose, k):
            def clip_moment(body, moment):
                g = 0.5 + 0.5 * cos_turn(moment)
                up = -0.25 + (0.07 if standing_pose else 0) + 0.07 * k      # in front of the chest, elbows down
                left_target = (0.035 + 0.13 * g, 0.34 - 0.03 * g, up + 0.02 * g)
                if standing_pose:
                    turns, hip = self.standing(body, lean=3 + 2 * g, sway=0.01 * sin_turn(moment))
                else:
                    turns, hip = self.seated(body, "default", lean=5 + 2 * g, look=(8 * (k - 0.5), 0))
                right_target = (left_target[0], left_target[1] - 0.01, left_target[2] + 0.02)
                turns = self.hands(body, turns, hip, left=left_target, right=right_target, hint=(0.45, -0.1, -1.0))
                return turns, hip
            return clip_moment

        def tense(k):
            def clip_moment(body, moment):
                w = sin_turn(moment)
                if k == 0:
                    turns, hip = self.seated(body, "default", lean=30 + 2 * w, look=(6 * w, -4))
                    return self.hands(body, turns, hip, left=(0.03, 0.30, -0.02 + 0.01 * w),
                                      right=(0.03, 0.29, -0.05 + 0.01 * w), hint=(0.6, 0.3, -1)), hip
                if k == 1:
                    turns, hip = self.seated(body, "default", lean=8 + 3 * w, look=(5 * w, -2))
                    return self.hands(body, turns, hip, left=(0.10, 0.02, 0.27), right=(0.10, 0.02, 0.27), hint=(1, 0.35, 0.1)), hip
                turns, hip = self.seated(body, "natural", lean=20 + 3 * w, look=(8 * w, -3))
                return self.hands(body, turns, hip, left=(0.04, 0.17, 0.10), right=(0.03, 0.18, 0.08), hint=(0.5, 0.2, -1)), hip
            return clip_moment

        def cheer(k):
            def clip_moment(body, moment):
                w = sin_turn(2 * moment)
                b = abs(sin_turn(moment))
                turns, hip = self.standing(body, lean=-3 + 3 * w, yaw=6 * sin_turn(moment) + 9 * (k - 2), sway=0.03 * sin_turn(moment) + 0.02 * (k - 2),
                                           drop=0.02 + 0.05 * b + 0.02 * (k % 3), look=(8 * sin_turn(moment) - 9 * (k - 2), -6), feet=0.09 + 0.03 * k)
                if k == 0:
                    return self.hands(body, turns, hip, left=(0.24 + 0.03 * w, 0.10, 0.50 + 0.07 * w),
                                      right=(0.24 - 0.03 * w, 0.10, 0.50 + 0.07 * w), hint=(1, 0.2, 0.1), shrug=14), hip
                if k == 1:
                    return self.hands(body, turns, hip, left=(0.26, 0.18, -0.30 + 0.03 * w),
                                      right=(0.17, 0.26 + 0.08 * w, 0.34 + 0.13 * w), hint=(0.9, -0.1, -0.5), shrug=6), hip
                if k == 3:          # claps above the head
                    g = 0.5 + 0.5 * cos_turn(3 * moment)
                    return self.hands(body, turns, hip, left=(0.03 + 0.14 * g, 0.16, 0.40), right=(0.03 + 0.14 * g, 0.16, 0.41),
                                      hint=(1, 0.3, 0.0), shrug=10), hip
                if k == 4:          # shakes both fists in front of the face
                    return self.hands(body, turns, hip, left=(0.20, 0.27, 0.06 + 0.06 * w), right=(0.17, 0.29, 0.10 - 0.06 * w),
                                      hint=(0.7, -0.1, -1), shrug=5), hip
                return self.hands(body, turns, hip, left=(0.42 + 0.03 * w, 0.14, 0.38 + 0.07 * w),
                                  right=(0.36 + 0.03 * w, 0.18, 0.30 - 0.07 * w), hint=(0.7, -0.2, -1), shrug=12), hip
            return clip_moment

        def jump(k):
            def clip_moment(body, moment):
                a = sin_turn(moment)
                up = max(0, a)
                low = max(0, -a)
                turns, hip = self.standing(body, lean=-4 * up + 9 * low, yaw=(8 if k else -5) * cos_turn(moment) + 8 * (2 - k),
                                           drop=0.03 + 0.13 * low, rise=(0.24 - 0.03 * k) * up, knees=(0.05 + 0.02 * k) * up, look=(-8 * (2 - k), -8), feet=0.10 + 0.025 * k)
                w = 0.06 * a
                if k == 0:
                    return self.hands(body, turns, hip, left=(0.20, 0.08, 0.52 + w), right=(0.20, 0.08, 0.52 + w),
                                      hint=(1, 0.2, 0.1), shrug=16), hip
                if k == 2:          # one fist up, the other arm bent
                    return self.hands(body, turns, hip, left=(0.33, 0.20, -0.12 + w), right=(0.14, 0.20, 0.46 + w),
                                      hint=(0.9, -0.2, -0.4), shrug=8), hip
                if k == 3:          # both fists beside the head
                    return self.hands(body, turns, hip, left=(0.34, 0.16, 0.10 + w), right=(0.31, 0.20, 0.15 + w),
                                      hint=(0.8, 0, -1), shrug=6), hip
                if k == 4:          # arms wide open
                    return self.hands(body, turns, hip, left=(0.42, 0.22, 0.14 + w), right=(0.44, 0.12, 0.30 + w),
                                      hint=(0.6, -0.3, -1), shrug=8), hip
                return self.hands(body, turns, hip, left=(0.27, 0.16, 0.40 + w), right=(0.34, 0.10, 0.44 + w),
                                  hint=(1, 0, -0.3), shrug=12), hip
            return clip_moment

        def groan(k):
            def clip_moment(body, moment):
                w = sin_turn(moment)
                if k == 0:
                    turns, hip = self.standing(body, lean=4 + 4 * w, yaw=9 * w, drop=0.05, look=(-6 * w, 8))
                    return self.hands(body, turns, hip, left=(0.10, 0.03, 0.28), right=(0.10, 0.03, 0.28), hint=(1, 0.4, 0.1)), hip
                if k == 1:
                    turns, hip = self.standing(body, lean=7 + 3 * w, yaw=7 * cos_turn(moment), drop=0.05, look=(5 * w, 4))
                    return self.hands(body, turns, hip, left=(0.42, 0.30, -0.14 + 0.07 * w),
                                      right=(0.42, 0.30, -0.14 + 0.07 * w), hint=(0.6, -0.6, -1), shrug=8), hip
                turns, hip = self.seated(body, "natural", lean=24 + 2 * w, look=(0, 26 + 3 * w))
                return self.hands(body, turns, hip, left=(0.05, 0.16, 0.12), right=(0.30, 0.22, -0.36), hint=(0.6, 0.2, -1)), hip
            return clip_moment

        folded = dict(left=(-0.13, 0.25, -0.21), right=(-0.12, 0.28, -0.25), hint=(1, 0, -0.7))
        lap = dict(left=(0.04, 0.32, -0.44), right=(0.04, 0.33, -0.45), hint=(1, -0.2, -0.4))
        phone = dict(left=(0.05, 0.33, -0.20), right=(0.17, 0.33, -0.42), hint=(0.6, -0.1, -1))
        chin = dict(left=(0.02, 0.16, 0.05), right=(-0.05, 0.24, -0.24), hint=(0.4, 0.2, -1))
        knees = dict(left=(0.17, 0.42, -0.42), right=(0.18, 0.42, -0.42), hint=(1, -0.2, -0.3))
        clip_table = {
            "idle": [
                (8, 6.0, idle("default", 0)),
                (8, 7.0, idle("natural", 1, 20)),
                (8, 6.5, idle("lap", 2)),
                (8, 8.0, idle("crossed", 3)),
                (8, 6.0, idle("default", 4, 12, 6, folded)),
                (8, 7.5, idle("natural", 5, 18, 10, lap)),
                (8, 6.8, idle("default", 6, 8, 8, phone)),
                (8, 7.2, idle("natural", 7, 10, 16, chin)),
                (8, 6.3, idle("default", 8, 16, 12, knees)),
                (8, 7.7, idle("turn", 9, 10, 4, folded)),
            ],
            "clap": [
                (8, 0.46, clap(False, 0)),
                (8, 0.40, clap(False, 1)),
                (8, 0.43, clap(True, 1)),
            ],
            "tense": [(8, 3.6, tense(k)) for k in range(3)],
            "cheer": [(16, 1.3, cheer(0)), (16, 1.0, cheer(1)), (16, 1.5, cheer(2)), (16, 1.35, cheer(3)), (16, 0.9, cheer(4))],
            "jump": [(16, 0.62, jump(0)), (16, 0.70, jump(1)), (16, 0.66, jump(2)), (16, 0.58, jump(3)), (16, 0.74, jump(4))],
            "groan": [(8, 3.2, groan(k)) for k in range(3)],
        }
        return clip_table
