"""Verified FM27 86-bone humanoid hierarchy and UE5 Manny skeleton mapping."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple
import numpy as np

# Exact 86 active humanoid bones shared by all 48 non-manager entities in FM27
# (index, name, parent_index). Trailing slots 86..125 have parent_index == -1.
FM27_BONES_86: Tuple[Tuple[int, str, int], ...] = (
    (0, "Character_Root", -1),
    (1, "Character_Hips", 0),
    (2, "Character_Spine", 1),
    (3, "Character_Spine1", 2),
    (4, "Character_Spine2", 3),
    (5, "Character_Spine3", 4),
    (6, "Character_Neck", 5),
    (7, "Character_Neck1", 6),
    (8, "Character_Head", 7),
    (9, "Character_LeftEye", 8),
    (10, "Character_LeftEyelidTop", 8),
    (11, "Character_LeftEyelidBtm", 8),
    (12, "Character_RightEye", 8),
    (13, "Character_RightEyelidTop", 8),
    (14, "Character_RightEyelidBtm", 8),
    (15, "Character_Jaw", 8),
    (16, "Character_LeftShoulder", 5),
    (17, "Character_LeftArm", 16),
    (18, "Character_LeftForeArm", 17),
    (19, "Character_LeftHand", 18),
    (20, "Character_LeftThumb1", 19),
    (21, "Character_LeftThumb2", 20),
    (22, "Character_LeftThumb3", 21),
    (23, "Character_LeftThumb_END", 22),
    (24, "Character_LeftIndex1", 19),
    (25, "Character_LeftIndex2", 24),
    (26, "Character_LeftIndex3", 25),
    (27, "Character_LeftIndex_END", 26),
    (28, "Character_LeftMiddle1", 19),
    (29, "Character_LeftMiddle2", 28),
    (30, "Character_LeftMiddle3", 29),
    (31, "Character_LeftMiddle_END", 30),
    (32, "Character_LeftRing1", 19),
    (33, "Character_LeftRing2", 32),
    (34, "Character_LeftRing3", 33),
    (35, "Character_LeftRing_END", 34),
    (36, "Character_LeftPinky1", 19),
    (37, "Character_LeftPinky2", 36),
    (38, "Character_LeftPinky3", 37),
    (39, "Character_LeftPinky_END", 38),
    (40, "Character_Left_Prop", 19),
    (41, "Character_LeftForeArmTwist01", 18),
    (42, "Character_LeftForeArmTwist02", 18),
    (43, "Character_LeftArmTwist01", 17),
    (44, "Character_LeftArmTwist02", 17),
    (45, "Character_RightShoulder", 5),
    (46, "Character_RightArm", 45),
    (47, "Character_RightForeArm", 46),
    (48, "Character_RightHand", 47),
    (49, "Character_RightThumb1", 48),
    (50, "Character_RightThumb2", 49),
    (51, "Character_RightThumb3", 50),
    (52, "Character_RightThumb_END", 51),
    (53, "Character_RightIndex1", 48),
    (54, "Character_RightIndex2", 53),
    (55, "Character_RightIndex3", 54),
    (56, "Character_RightIndex_END", 55),
    (57, "Character_RightMiddle1", 48),
    (58, "Character_RightMiddle2", 57),
    (59, "Character_RightMiddle3", 58),
    (60, "Character_RightMiddle_END", 59),
    (61, "Character_RightRing1", 48),
    (62, "Character_RightRing2", 61),
    (63, "Character_RightRing3", 62),
    (64, "Character_RightRing_END", 63),
    (65, "Character_RightPinky1", 48),
    (66, "Character_RightPinky2", 65),
    (67, "Character_RightPinky3", 66),
    (68, "Character_RightPinky_END", 67),
    (69, "Character_Right_Prop", 48),
    (70, "Character_RightForeArmTwist01", 47),
    (71, "Character_RightForeArmTwist02", 47),
    (72, "Character_RightArmTwist01", 46),
    (73, "Character_RightArmTwist02", 46),
    (74, "Character_LeftUpLeg", 1),
    (75, "Character_LeftLeg", 74),
    (76, "Character_LeftFoot", 75),
    (77, "Character_LeftToeBase", 76),
    (78, "Character_LeftToeBase_END", 77),
    (79, "Character_LeftThighTwist01", 74),
    (80, "Character_RightUpLeg", 1),
    (81, "Character_RightLeg", 80),
    (82, "Character_RightFoot", 81),
    (83, "Character_RightToeBase", 82),
    (84, "Character_RightToeBase_END", 83),
    (85, "Character_RightThighTwist01", 80),
)

FM27_BONE_INDEX_BY_NAME: Dict[str, int] = {name: idx for idx, name, _ in FM27_BONES_86}

# Ordered topological mapping to UE5 Manny (SK_Mannequin):
# (manny_name, manny_parent, fm27_index, fm27_name, group)
# spine_04 is synthetic (50% half-angle + midpoint between Character_Spine2 and Character_Spine3).
FM27_TO_MANNY_BONES: Tuple[Tuple[str, Optional[str], Optional[int], Optional[str], str], ...] = (
    # Core (25 FM27 bones + 1 synthetic spine_04 = 26 Manny bones)
    ("root", None, 0, "Character_Root", "core"),
    ("pelvis", "root", 1, "Character_Hips", "core"),
    ("spine_01", "pelvis", 2, "Character_Spine", "core"),
    ("spine_02", "spine_01", 3, "Character_Spine1", "core"),
    ("spine_03", "spine_02", 4, "Character_Spine2", "core"),
    ("spine_04", "spine_03", None, None, "core"),
    ("spine_05", "spine_04", 5, "Character_Spine3", "core"),
    ("neck_01", "spine_05", 6, "Character_Neck", "core"),
    ("neck_02", "neck_01", 7, "Character_Neck1", "core"),
    ("head", "neck_02", 8, "Character_Head", "core"),
    ("clavicle_l", "spine_05", 16, "Character_LeftShoulder", "core"),
    ("upperarm_l", "clavicle_l", 17, "Character_LeftArm", "core"),
    ("lowerarm_l", "upperarm_l", 18, "Character_LeftForeArm", "core"),
    ("hand_l", "lowerarm_l", 19, "Character_LeftHand", "core"),
    ("clavicle_r", "spine_05", 45, "Character_RightShoulder", "core"),
    ("upperarm_r", "clavicle_r", 46, "Character_RightArm", "core"),
    ("lowerarm_r", "upperarm_r", 47, "Character_RightForeArm", "core"),
    ("hand_r", "lowerarm_r", 48, "Character_RightHand", "core"),
    ("thigh_l", "pelvis", 74, "Character_LeftUpLeg", "core"),
    ("calf_l", "thigh_l", 75, "Character_LeftLeg", "core"),
    ("foot_l", "calf_l", 76, "Character_LeftFoot", "core"),
    ("ball_l", "foot_l", 77, "Character_LeftToeBase", "core"),
    ("thigh_r", "pelvis", 80, "Character_RightUpLeg", "core"),
    ("calf_r", "thigh_r", 81, "Character_RightLeg", "core"),
    ("foot_r", "calf_r", 82, "Character_RightFoot", "core"),
    ("ball_r", "foot_r", 83, "Character_RightToeBase", "core"),
    # Twist bones (10)
    ("upperarm_twist_01_l", "upperarm_l", 43, "Character_LeftArmTwist01", "twist"),
    ("upperarm_twist_02_l", "upperarm_l", 44, "Character_LeftArmTwist02", "twist"),
    ("lowerarm_twist_01_l", "lowerarm_l", 41, "Character_LeftForeArmTwist01", "twist"),
    ("lowerarm_twist_02_l", "lowerarm_l", 42, "Character_LeftForeArmTwist02", "twist"),
    ("upperarm_twist_01_r", "upperarm_r", 72, "Character_RightArmTwist01", "twist"),
    ("upperarm_twist_02_r", "upperarm_r", 73, "Character_RightArmTwist02", "twist"),
    ("lowerarm_twist_01_r", "lowerarm_r", 70, "Character_RightForeArmTwist01", "twist"),
    ("lowerarm_twist_02_r", "lowerarm_r", 71, "Character_RightForeArmTwist02", "twist"),
    ("thigh_twist_01_l", "thigh_l", 79, "Character_LeftThighTwist01", "twist"),
    ("thigh_twist_01_r", "thigh_r", 85, "Character_RightThighTwist01", "twist"),
    # Left fingers (15; Manny metacarpals stay at rest pose)
    ("thumb_01_l", "hand_l", 20, "Character_LeftThumb1", "finger"),
    ("thumb_02_l", "thumb_01_l", 21, "Character_LeftThumb2", "finger"),
    ("thumb_03_l", "thumb_02_l", 22, "Character_LeftThumb3", "finger"),
    ("index_01_l", "hand_l", 24, "Character_LeftIndex1", "finger"),
    ("index_02_l", "index_01_l", 25, "Character_LeftIndex2", "finger"),
    ("index_03_l", "index_02_l", 26, "Character_LeftIndex3", "finger"),
    ("middle_01_l", "hand_l", 28, "Character_LeftMiddle1", "finger"),
    ("middle_02_l", "middle_01_l", 29, "Character_LeftMiddle2", "finger"),
    ("middle_03_l", "middle_02_l", 30, "Character_LeftMiddle3", "finger"),
    ("ring_01_l", "hand_l", 32, "Character_LeftRing1", "finger"),
    ("ring_02_l", "ring_01_l", 33, "Character_LeftRing2", "finger"),
    ("ring_03_l", "ring_02_l", 34, "Character_LeftRing3", "finger"),
    ("pinky_01_l", "hand_l", 36, "Character_LeftPinky1", "finger"),
    ("pinky_02_l", "pinky_01_l", 37, "Character_LeftPinky2", "finger"),
    ("pinky_03_l", "pinky_02_l", 38, "Character_LeftPinky3", "finger"),
    # Right fingers (15)
    ("thumb_01_r", "hand_r", 49, "Character_RightThumb1", "finger"),
    ("thumb_02_r", "thumb_01_r", 50, "Character_RightThumb2", "finger"),
    ("thumb_03_r", "thumb_02_r", 51, "Character_RightThumb3", "finger"),
    ("index_01_r", "hand_r", 53, "Character_RightIndex1", "finger"),
    ("index_02_r", "index_01_r", 54, "Character_RightIndex2", "finger"),
    ("index_03_r", "index_02_r", 55, "Character_RightIndex3", "finger"),
    ("middle_01_r", "hand_r", 57, "Character_RightMiddle1", "finger"),
    ("middle_02_r", "middle_01_r", 58, "Character_RightMiddle2", "finger"),
    ("middle_03_r", "middle_02_r", 59, "Character_RightMiddle3", "finger"),
    ("ring_01_r", "hand_r", 61, "Character_RightRing1", "finger"),
    ("ring_02_r", "ring_01_r", 62, "Character_RightRing2", "finger"),
    ("ring_03_r", "ring_02_r", 63, "Character_RightRing3", "finger"),
    ("pinky_01_r", "hand_r", 65, "Character_RightPinky1", "finger"),
    ("pinky_02_r", "pinky_01_r", 66, "Character_RightPinky2", "finger"),
    ("pinky_03_r", "pinky_02_r", 67, "Character_RightPinky3", "finger"),
)

# The remaining 21 active humanoid bones not retargeted onto Manny.
UNMAPPED_FM27_BONES: Tuple[Tuple[int, str, str], ...] = (
    (9, "Character_LeftEye", "facial_eye"),
    (10, "Character_LeftEyelidTop", "facial_eyelid"),
    (11, "Character_LeftEyelidBtm", "facial_eyelid"),
    (12, "Character_RightEye", "facial_eye"),
    (13, "Character_RightEyelidTop", "facial_eyelid"),
    (14, "Character_RightEyelidBtm", "facial_eyelid"),
    (15, "Character_Jaw", "facial_jaw"),
    (23, "Character_LeftThumb_END", "end_effector_leaf"),
    (27, "Character_LeftIndex_END", "end_effector_leaf"),
    (31, "Character_LeftMiddle_END", "end_effector_leaf"),
    (35, "Character_LeftRing_END", "end_effector_leaf"),
    (39, "Character_LeftPinky_END", "end_effector_leaf"),
    (40, "Character_Left_Prop", "prop_socket"),
    (52, "Character_RightThumb_END", "end_effector_leaf"),
    (56, "Character_RightIndex_END", "end_effector_leaf"),
    (60, "Character_RightMiddle_END", "end_effector_leaf"),
    (64, "Character_RightRing_END", "end_effector_leaf"),
    (68, "Character_RightPinky_END", "end_effector_leaf"),
    (69, "Character_Right_Prop", "prop_socket"),
    (78, "Character_LeftToeBase_END", "end_effector_leaf"),
    (84, "Character_RightToeBase_END", "end_effector_leaf"),
)

# Canonical upright T-pose rotation matrices in Unity character space (+X right, +Y up, +Z forward),
# where columns are each bone's local (X, Y, Z) unit axes as observed in recorded clips.
_BASIS_IDENTITY = np.array([[1, 0, 0], [0, 1, 0], [0, 0, 1]], dtype=np.float64)
_BASIS_SPINE = np.array([[0, -1, 0], [-1, 0, 0], [0, 0, -1]], dtype=np.float64)
_BASIS_LEFT_ARM = np.array([[1, 0, 0], [0, -1, 0], [0, 0, -1]], dtype=np.float64)
_BASIS_LEFT_HAND = np.array([[1, 0, 0], [0, 0, 1], [0, -1, 0]], dtype=np.float64)
_BASIS_RIGHT_HAND = np.array([[1, 0, 0], [0, 0, -1], [0, 1, 0]], dtype=np.float64)
_BASIS_LEFT_LEG = np.array([[0, 1, 0], [1, 0, 0], [0, 0, -1]], dtype=np.float64)
_BASIS_RIGHT_LEG = np.array([[0, 1, 0], [-1, 0, 0], [0, 0, 1]], dtype=np.float64)
_BASIS_LEFT_FOOT = np.array([[0, 1, 0], [0, 0, -1], [-1, 0, 0]], dtype=np.float64)
_BASIS_RIGHT_FOOT = np.array([[0, 1, 0], [0, 0, 1], [1, 0, 0]], dtype=np.float64)

FM27_CANONICAL_REF_BASIS_UNITY: Dict[str, np.ndarray] = {
    "root": _BASIS_IDENTITY,
    "pelvis": _BASIS_IDENTITY,
    "spine_01": _BASIS_SPINE,
    "spine_02": _BASIS_SPINE,
    "spine_03": _BASIS_SPINE,
    "spine_04": _BASIS_SPINE,
    "spine_05": _BASIS_SPINE,
    "neck_01": _BASIS_SPINE,
    "neck_02": _BASIS_SPINE,
    "head": _BASIS_IDENTITY,
    "clavicle_l": _BASIS_LEFT_ARM,
    "upperarm_l": _BASIS_LEFT_ARM,
    "lowerarm_l": _BASIS_LEFT_ARM,
    "hand_l": _BASIS_LEFT_HAND,
    "clavicle_r": _BASIS_IDENTITY,
    "upperarm_r": _BASIS_IDENTITY,
    "lowerarm_r": _BASIS_IDENTITY,
    "hand_r": _BASIS_RIGHT_HAND,
    "thigh_l": _BASIS_LEFT_LEG,
    "calf_l": _BASIS_LEFT_LEG,
    "foot_l": _BASIS_LEFT_FOOT,
    "ball_l": _BASIS_LEFT_FOOT,
    "thigh_r": _BASIS_RIGHT_LEG,
    "calf_r": _BASIS_RIGHT_LEG,
    "foot_r": _BASIS_RIGHT_FOOT,
    "ball_r": _BASIS_RIGHT_FOOT,
    "upperarm_twist_01_l": _BASIS_LEFT_ARM,
    "upperarm_twist_02_l": _BASIS_LEFT_ARM,
    "lowerarm_twist_01_l": _BASIS_LEFT_ARM,
    "lowerarm_twist_02_l": _BASIS_LEFT_ARM,
    "upperarm_twist_01_r": _BASIS_IDENTITY,
    "upperarm_twist_02_r": _BASIS_IDENTITY,
    "lowerarm_twist_01_r": _BASIS_IDENTITY,
    "lowerarm_twist_02_r": _BASIS_IDENTITY,
    "thigh_twist_01_l": _BASIS_LEFT_LEG,
    "thigh_twist_01_r": _BASIS_RIGHT_LEG,
}

# Cyclic basis permutation from Unity (+X right, +Y up, +Z fwd) to UE5 (+X fwd, +Y right, +Z up), det = +1.
UNITY_TO_UE5_BASIS = np.array([[0, 0, 1], [1, 0, 0], [0, 1, 0]], dtype=np.float64)


def _mat_to_quat_xyzw(m: np.ndarray) -> np.ndarray:
    """Convert a 3x3 SO(3) rotation matrix to a unit quaternion (x, y, z, w)."""
    tr = float(m[0, 0] + m[1, 1] + m[2, 2])
    if tr > 0.0:
        s = np.sqrt(tr + 1.0) * 2.0
        w = 0.25 * s
        x = (m[2, 1] - m[1, 2]) / s
        y = (m[0, 2] - m[2, 0]) / s
        z = (m[1, 0] - m[0, 1]) / s
    elif m[0, 0] > m[1, 1] and m[0, 0] > m[2, 2]:
        s = np.sqrt(1.0 + m[0, 0] - m[1, 1] - m[2, 2]) * 2.0
        w = (m[2, 1] - m[1, 2]) / s
        x = 0.25 * s
        y = (m[0, 1] + m[1, 0]) / s
        z = (m[0, 2] + m[2, 0]) / s
    elif m[1, 1] > m[2, 2]:
        s = np.sqrt(1.0 + m[1, 1] - m[0, 0] - m[2, 2]) * 2.0
        w = (m[0, 2] - m[2, 0]) / s
        x = (m[0, 1] + m[1, 0]) / s
        y = 0.25 * s
        z = (m[1, 2] + m[2, 1]) / s
    else:
        s = np.sqrt(1.0 + m[2, 2] - m[0, 0] - m[1, 1]) * 2.0
        w = (m[1, 0] - m[0, 1]) / s
        x = (m[0, 2] + m[2, 0]) / s
        y = (m[1, 2] + m[2, 1]) / s
        z = 0.25 * s
    q = np.array([x, y, z, w], dtype=np.float64)
    return q / np.linalg.norm(q)


def get_fm27_canonical_ue5_ref_quats() -> Dict[str, np.ndarray]:
    """Return canonical T-pose component-space unit quaternions (x, y, z, w) in UE5 space."""
    result: Dict[str, np.ndarray] = {}
    for manny_name, _, _, _, group in FM27_TO_MANNY_BONES:
        if manny_name in FM27_CANONICAL_REF_BASIS_UNITY:
            m_u = FM27_CANONICAL_REF_BASIS_UNITY[manny_name]
        elif group == "finger":
            m_u = _BASIS_LEFT_HAND if manny_name.endswith("_l") else _BASIS_RIGHT_HAND
        else:
            m_u = _BASIS_IDENTITY
        m_ue = UNITY_TO_UE5_BASIS @ m_u @ UNITY_TO_UE5_BASIS.T
        result[manny_name] = _mat_to_quat_xyzw(m_ue)
    return result


@dataclass(frozen=True)
class MappedBone:
    """Single bone entry in a selected UE5 Manny export profile."""

    out_index: int
    manny_name: str
    parent_out_index: int
    manny_parent: Optional[str]
    fm27_index: Optional[int]
    fm27_name: Optional[str]
    group: str


@dataclass(frozen=True)
class BoneProfile:
    """Validated topological list of Manny bones for conversion."""

    name: str
    bones: Tuple[MappedBone, ...]
    index_by_name: Dict[str, int]


_PROFILE_GROUPS = {
    "core": {"core"},
    "body": {"core", "twist"},
    "full": {"core", "twist", "finger"},
}


def select_bone_profile(profile: str) -> BoneProfile:
    """Return a validated topological BoneProfile for 'core', 'body', or 'full'."""
    if profile not in _PROFILE_GROUPS:
        raise ValueError(f"Unknown bone profile {profile!r}; expected one of {sorted(_PROFILE_GROUPS)}")
    allowed = _PROFILE_GROUPS[profile]
    selected_raw = [entry for entry in FM27_TO_MANNY_BONES if entry[4] in allowed]
    idx_by_name: Dict[str, int] = {entry[0]: i for i, entry in enumerate(selected_raw)}
    bones: List[MappedBone] = []
    for i, (manny_name, manny_parent, fm27_idx, fm27_name, group) in enumerate(selected_raw):
        if manny_parent is None:
            p_idx = -1
        else:
            if manny_parent not in idx_by_name:
                raise ValueError(f"Parent bone {manny_parent!r} missing from profile {profile!r}")
            p_idx = idx_by_name[manny_parent]
            if p_idx >= i:
                raise ValueError(f"Non-topological parent order: {manny_name}({i}) -> {manny_parent}({p_idx})")
        bones.append(
            MappedBone(
                out_index=i,
                manny_name=manny_name,
                parent_out_index=p_idx,
                manny_parent=manny_parent,
                fm27_index=fm27_idx,
                fm27_name=fm27_name,
                group=group,
            )
        )
    return BoneProfile(name=profile, bones=tuple(bones), index_by_name=idx_by_name)
