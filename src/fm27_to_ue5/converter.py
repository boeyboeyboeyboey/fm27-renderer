"""Convert recorded FM27 Unity bone-pose clips into UE5 Manny space."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import struct
from typing import Any, Dict, List, Optional, Sequence, Tuple
import numpy as np

from .bone_map import (
    BoneProfile,
    FM27_BONES_86,
    UNMAPPED_FM27_BONES,
    get_fm27_canonical_ue5_ref_quats,
    select_bone_profile,
)

FM27CLIP_MAGIC = b"FM27CLIP"
FM27UE5_MAGIC = b"FM27UE5\x00"
FM27UE5_VERSION = 1

# +90 deg rotation around UE5 Z-up axis maps actor +X_E forward into SKM_Manny +Y_E mesh forward.
_SQRT_HALF = float(np.sqrt(0.5))
Q_UE5_YAW_POS90 = np.array([0.0, 0.0, _SQRT_HALF, _SQRT_HALF], dtype=np.float64)


def quat_normalize(q: np.ndarray) -> np.ndarray:
    """Normalize quaternions along the last axis."""
    norm = np.linalg.norm(q, axis=-1, keepdims=True)
    safe = np.where(norm > 1e-12, norm, 1.0)
    out = q / safe
    zero_mask = (norm[..., 0] <= 1e-12)
    if np.any(zero_mask):
        out = out.copy()
        out[zero_mask] = np.array([0.0, 0.0, 0.0, 1.0], dtype=q.dtype)
    return out


def quat_conj(q: np.ndarray) -> np.ndarray:
    """Conjugate (inverse for unit quaternion) of (..., 4) xyzw quaternions."""
    out = q.copy()
    out[..., :3] = -out[..., :3]
    return out


def quat_mul(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Hamilton product of (..., 4) xyzw quaternions."""
    ax, ay, az, aw = a[..., 0], a[..., 1], a[..., 2], a[..., 3]
    bx, by, bz, bw = b[..., 0], b[..., 1], b[..., 2], b[..., 3]
    return np.stack(
        [
            aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw,
            aw * bw - ax * bx - ay * by - az * bz,
        ],
        axis=-1,
    )


def quat_rotate_vec(q: np.ndarray, v: np.ndarray) -> np.ndarray:
    """Rotate 3D vector(s) v by unit quaternion(s) q (xyzw): v' = v + 2*w*(q_xyz x v) + 2*(q_xyz x (q_xyz x v))."""
    q_xyz = q[..., :3]
    q_w = q[..., 3:4]
    t = 2.0 * np.cross(q_xyz, v)
    return v + q_w * t + np.cross(q_xyz, t)


def quat_to_mat(q: np.ndarray) -> np.ndarray:
    """Convert unit quaternion(s) (..., 4) xyzw to 3x3 rotation matrices (..., 3, 3)."""
    x, y, z, w = q[..., 0], q[..., 1], q[..., 2], q[..., 3]
    xx, yy, zz = x * x, y * y, z * z
    xy, xz, yz = x * y, x * z, y * z
    xw, yw, zw = x * w, y * w, z * w
    m = np.empty(q.shape[:-1] + (3, 3), dtype=np.float64)
    m[..., 0, 0] = 1.0 - 2.0 * (yy + zz)
    m[..., 0, 1] = 2.0 * (xy - zw)
    m[..., 0, 2] = 2.0 * (xz + yw)
    m[..., 1, 0] = 2.0 * (xy + zw)
    m[..., 1, 1] = 1.0 - 2.0 * (xx + zz)
    m[..., 1, 2] = 2.0 * (yz - xw)
    m[..., 2, 0] = 2.0 * (xz - yw)
    m[..., 2, 1] = 2.0 * (yz + xw)
    m[..., 2, 2] = 1.0 - 2.0 * (xx + yy)
    return m


def quat_slerp_identity(q: np.ndarray, t: float) -> np.ndarray:
    """Shortest-path slerp from identity (0,0,0,1) toward unit quaternion q at fraction t."""
    q_u = quat_normalize(q.astype(np.float64))
    sign = np.where(q_u[..., 3:4] < 0.0, -1.0, 1.0)
    q_pos = q_u * sign
    w = np.clip(q_pos[..., 3], -1.0, 1.0)
    half_angle = np.arccos(w)
    sin_half = np.sin(half_angle)

    small = sin_half < 1e-6
    safe_sin = np.where(small, 1.0, sin_half)
    scale0 = np.where(small, 1.0 - t, np.sin((1.0 - t) * half_angle) / safe_sin)
    scale1 = np.where(small, t, np.sin(t * half_angle) / safe_sin)

    out = np.empty_like(q_pos)
    out[..., :3] = scale1[..., None] * q_pos[..., :3]
    out[..., 3] = scale0 + scale1 * q_pos[..., 3]
    return quat_normalize(out)


def enforce_hemisphere_continuity(q_seq: np.ndarray) -> np.ndarray:
    """Flip quaternion signs along axis 0 so consecutive frames stay in the same hemisphere."""
    if q_seq.shape[0] <= 1:
        return q_seq
    out = q_seq.copy()
    dots = np.sum(out[:-1] * out[1:], axis=-1)
    flips = np.cumprod(np.where(dots < 0.0, -1.0, 1.0), axis=0)
    out[1:] *= flips[..., None]
    return out


def unity_pos_to_ue5_cm(pos_u: np.ndarray) -> np.ndarray:
    """Convert Unity Y-up meters (x, y, z) to UE5 Z-up centimeters (z, x, y) * 100."""
    return np.stack([pos_u[..., 2], pos_u[..., 0], pos_u[..., 1]], axis=-1).astype(np.float64) * 100.0


def unity_quat_to_ue5(q_u: np.ndarray) -> np.ndarray:
    """Convert Unity xyzw quaternion to UE5 xyzw via cyclic basis permutation (qz, qx, qy, qw)."""
    q_ue = np.stack([q_u[..., 2], q_u[..., 0], q_u[..., 1], q_u[..., 3]], axis=-1).astype(np.float64)
    return quat_normalize(q_ue)


@dataclass
class FM27ClipData:
    """Validated in-memory representation of a Gate 1 FM27 recording."""

    meta: Dict[str, Any]
    active_bone_counts: np.ndarray  # (E,)
    parent_indices: np.ndarray  # (E, B)
    match_times: np.ndarray  # (F,)
    time_slices: np.ndarray  # (F,)
    clock_minutes: np.ndarray  # (F,)
    clock_seconds: np.ndarray  # (F,)
    home_goals: np.ndarray  # (F,)
    away_goals: np.ndarray  # (F,)
    ball_pos: np.ndarray  # (F, 3)
    ball_rot: np.ndarray  # (F, 4)
    world_transforms: np.ndarray  # (F, E, 7)
    bone_transforms: np.ndarray  # (F, E, 2, B, 4)


def compute_active_bone_counts(parent_indices: np.ndarray) -> np.ndarray:
    """Determine active bone count per entity strictly from ParentBoneIndices (never 0xCDCDCDCD)."""
    entity_count, bone_count = parent_indices.shape
    counts = np.zeros(entity_count, dtype=np.int32)
    for e in range(entity_count):
        active = [b for b in range(bone_count) if b == 0 or parent_indices[e, b] >= 0]
        expected = list(range(len(active)))
        if active != expected:
            raise ValueError(f"Entity {e} active bones are non-contiguous: {active[:10]}...")
        counts[e] = len(active)
    return counts


def read_fm27_clip(meta_path: Path, bin_path: Path) -> FM27ClipData:
    """Load and validate an FM27 Gate 1 recording (.meta.json + .frames.bin)."""
    with open(meta_path, "r", encoding="utf-8") as f:
        meta = json.load(f)

    expected_names = [name for _, name, _ in FM27_BONES_86]
    actual_names = meta.get("BoneTransformNames", [])[:86]
    if actual_names != expected_names:
        raise ValueError("Clip BoneTransformNames[0..85] do not match FM27_BONES_86")

    entity_count = int(meta["EntityCount"])
    bone_count = int(meta["BoneCount"])
    parent_indices = np.array(meta["ParentBoneIndices"], dtype=np.int32).reshape(entity_count, bone_count)
    active_bone_counts = compute_active_bone_counts(parent_indices)

    with open(bin_path, "rb") as f:
        header = f.read(24)
        if len(header) != 24:
            raise ValueError(f"Truncated header in {bin_path}")
        magic = header[:8]
        if magic != FM27CLIP_MAGIC:
            raise ValueError(f"Invalid magic {magic!r} in {bin_path}")
        ver, bin_e, bin_b, bin_bf4 = struct.unpack("<Iiii", header[8:])
        expected_bf4 = entity_count * 2 * bone_count
        if ver != 1 or bin_e != entity_count or bin_b != bone_count or bin_bf4 != expected_bf4:
            raise ValueError(
                f"Header mismatch: ver={ver}, E={bin_e}/{entity_count}, B={bin_b}/{bone_count}, BF4={bin_bf4}/{expected_bf4}"
            )
        payload = f.read()

    frame_size = 18 + 28 + 4 + entity_count * 28 + 4 + bin_bf4 * 16
    if len(payload) % frame_size != 0:
        raise ValueError(f"Payload {len(payload)} bytes is not divisible by frame_size={frame_size}")
    frame_count = len(payload) // frame_size

    match_times = np.empty(frame_count, dtype=np.float32)
    time_slices = np.empty(frame_count, dtype=np.int32)
    clock_minutes = np.empty(frame_count, dtype=np.int32)
    clock_seconds = np.empty(frame_count, dtype=np.int32)
    home_goals = np.empty(frame_count, dtype=np.int8)
    away_goals = np.empty(frame_count, dtype=np.int8)
    ball_pos = np.empty((frame_count, 3), dtype=np.float32)
    ball_rot = np.empty((frame_count, 4), dtype=np.float32)
    world_transforms = np.empty((frame_count, entity_count, 7), dtype=np.float32)
    bone_transforms = np.empty((frame_count, entity_count, 2, bone_count, 4), dtype=np.float32)

    world_off = 18 + 28 + 4
    bone_off = world_off + entity_count * 28 + 4
    for fi in range(frame_count):
        base = fi * frame_size
        mt, ts, cm, cs, hg, ag = struct.unpack_from("<fiiibb", payload, base)
        wc, = struct.unpack_from("<i", payload, base + 46)
        bc, = struct.unpack_from("<i", payload, base + world_off + entity_count * 28)
        if wc != entity_count or bc != bin_bf4:
            raise ValueError(f"Frame {fi} buffer count mismatch: wc={wc}, bc={bc}")

        match_times[fi] = mt
        time_slices[fi] = ts
        clock_minutes[fi] = cm
        clock_seconds[fi] = cs
        home_goals[fi] = hg
        away_goals[fi] = ag

        b_arr = np.frombuffer(payload, dtype="<f4", count=7, offset=base + 18)
        ball_pos[fi] = b_arr[:3]
        ball_rot[fi] = b_arr[3:]
        world_transforms[fi] = np.frombuffer(
            payload, dtype="<f4", count=entity_count * 7, offset=base + world_off
        ).reshape(entity_count, 7)
        bone_transforms[fi] = np.frombuffer(
            payload, dtype="<f4", count=bin_bf4 * 4, offset=base + bone_off
        ).reshape(entity_count, 2, bone_count, 4)

    return FM27ClipData(
        meta=meta,
        active_bone_counts=active_bone_counts,
        parent_indices=parent_indices,
        match_times=match_times,
        time_slices=time_slices,
        clock_minutes=clock_minutes,
        clock_seconds=clock_seconds,
        home_goals=home_goals,
        away_goals=away_goals,
        ball_pos=ball_pos,
        ball_rot=ball_rot,
        world_transforms=world_transforms,
        bone_transforms=bone_transforms,
    )


def select_entities(
    meta: Dict[str, Any],
    world_transforms: np.ndarray,
    include_officials: bool = False,
) -> List[int]:
    """Select active on-pitch players (and optionally match officials) by pitch bounds."""
    pitch = meta.get("Pitch", {})
    half_len = float(pitch.get("Length", 105.0)) * 0.5 + 2.0
    half_wid = float(pitch.get("Width", 68.0)) * 0.5 + 2.0

    selected: List[int] = []
    for ent in meta["Entities"]:
        idx = int(ent["Index"])
        kind = ent.get("Kind", "")
        if kind == "Player":
            pos = world_transforms[:, idx, :3]
            on_pitch = np.any((np.abs(pos[:, 0]) <= half_wid) & (np.abs(pos[:, 2]) <= half_len))
            if on_pitch:
                selected.append(idx)
        elif include_officials and kind in {"Referee", "AssistantReferee"}:
            selected.append(idx)
    return selected


def _quat_from_two_vecs(v_from: np.ndarray, v_to: np.ndarray) -> np.ndarray:
    """Return shortest-arc unit quaternion (x, y, z, w) rotating unit vector v_from to v_to."""
    a = v_from / np.linalg.norm(v_from)
    b = v_to / np.linalg.norm(v_to)
    d = float(np.clip(np.dot(a, b), -1.0, 1.0))
    if d > 1.0 - 1e-8:
        return np.array([0.0, 0.0, 0.0, 1.0], dtype=np.float64)
    if d < -1.0 + 1e-8:
        ortho = np.array([0.0, 0.0, 1.0], dtype=np.float64) if abs(a[2]) < 0.9 else np.array([1.0, 0.0, 0.0], dtype=np.float64)
        axis = np.cross(a, ortho)
        axis /= np.linalg.norm(axis)
        return np.array([axis[0], axis[1], axis[2], 0.0], dtype=np.float64)
    c = np.cross(a, b)
    q = np.array([c[0], c[1], c[2], 1.0 + d], dtype=np.float64)
    return q / np.linalg.norm(q)


def _align_fm27_ref_to_manny_rest_pose(
    fm27_tpose_ref: Dict[str, np.ndarray],
    manny_bones_by_name: Dict[str, Dict[str, Any]],
) -> Dict[str, np.ndarray]:
    """Swing FM27's canonical T-pose ref orientations to match Manny's A-pose bone directions."""
    segments = [
        ("pelvis", "spine_01", np.array([0.0, 1.0, 0.0], dtype=np.float64)),
        ("spine_05", "neck_01", np.array([-1.0, 0.0, 0.0], dtype=np.float64)),
        ("clavicle_l", "upperarm_l", np.array([-1.0, 0.0, 0.0], dtype=np.float64)),
        ("upperarm_l", "lowerarm_l", np.array([-1.0, 0.0, 0.0], dtype=np.float64)),
        ("lowerarm_l", "hand_l", np.array([-1.0, 0.0, 0.0], dtype=np.float64)),
        ("clavicle_r", "upperarm_r", np.array([1.0, 0.0, 0.0], dtype=np.float64)),
        ("upperarm_r", "lowerarm_r", np.array([1.0, 0.0, 0.0], dtype=np.float64)),
        ("lowerarm_r", "hand_r", np.array([1.0, 0.0, 0.0], dtype=np.float64)),
        ("thigh_l", "calf_l", np.array([-1.0, 0.0, 0.0], dtype=np.float64)),
        ("calf_l", "foot_l", np.array([-1.0, 0.0, 0.0], dtype=np.float64)),
        ("foot_l", "ball_l", np.array([-1.0, 0.0, 0.0], dtype=np.float64)),
        ("thigh_r", "calf_r", np.array([1.0, 0.0, 0.0], dtype=np.float64)),
        ("calf_r", "foot_r", np.array([1.0, 0.0, 0.0], dtype=np.float64)),
        ("foot_r", "ball_r", np.array([1.0, 0.0, 0.0], dtype=np.float64)),
    ]
    inv_yaw90 = quat_conj(Q_UE5_YAW_POS90)
    aligned = dict(fm27_tpose_ref)
    for a_name, b_name, local_dir_u in segments:
        if a_name not in manny_bones_by_name or b_name not in manny_bones_by_name:
            continue
        pa = np.asarray(manny_bones_by_name[a_name]["cs_pos_cm"], dtype=np.float64)
        pb = np.asarray(manny_bones_by_name[b_name]["cs_pos_cm"], dtype=np.float64)
        diff = pb - pa
        norm = float(np.linalg.norm(diff))
        if norm < 1e-6:
            continue
        v_manny_actor = quat_rotate_vec(inv_yaw90, diff / norm)
        local_dir_ue = np.array([local_dir_u[2], local_dir_u[0], local_dir_u[1]], dtype=np.float64)
        v_fm_actor = quat_rotate_vec(fm27_tpose_ref[a_name], local_dir_ue)
        q_swing = _quat_from_two_vecs(v_fm_actor, v_manny_actor)
        aligned[a_name] = quat_normalize(quat_mul(q_swing, fm27_tpose_ref[a_name]))

    # Propagate spine/limb rest-pose swings to intermediate and distal child bones.
    for sp in ("spine_01", "spine_02", "spine_03", "spine_04"):
        aligned[sp] = aligned["spine_05"]
    aligned["neck_01"] = aligned["spine_05"]
    aligned["neck_02"] = aligned["spine_05"]
    for side in ("l", "r"):
        q_delta_la = quat_mul(aligned[f"lowerarm_{side}"], quat_conj(fm27_tpose_ref[f"lowerarm_{side}"]))
        aligned[f"hand_{side}"] = quat_normalize(quat_mul(q_delta_la, fm27_tpose_ref[f"hand_{side}"]))
        q_delta_foot = quat_mul(aligned[f"foot_{side}"], quat_conj(fm27_tpose_ref[f"foot_{side}"]))
        aligned[f"ball_{side}"] = quat_normalize(quat_mul(q_delta_foot, fm27_tpose_ref[f"ball_{side}"]))
        for t in ("upperarm_twist_01", "upperarm_twist_02"):
            aligned[f"{t}_{side}"] = aligned[f"upperarm_{side}"]
        for t in ("lowerarm_twist_01", "lowerarm_twist_02"):
            aligned[f"{t}_{side}"] = aligned[f"lowerarm_{side}"]
        aligned[f"thigh_twist_01_{side}"] = aligned[f"thigh_{side}"]
    return aligned


def load_manny_ref_offsets(
    manny_ref_path: Optional[Path],
    profile: BoneProfile,
) -> Optional[np.ndarray]:
    """Build per-bone right-multiplied bind offsets q_bind_offset(b) when manny_ref JSON is provided."""
    if manny_ref_path is None:
        return None
    with open(manny_ref_path, "r", encoding="utf-8") as f:
        manny_ref_raw = json.load(f)

    fm27_ref = get_fm27_canonical_ue5_ref_quats()
    if isinstance(manny_ref_raw, dict) and "bones" in manny_ref_raw:
        manny_by_name = {b["name"]: b for b in manny_ref_raw["bones"]}
        fm27_ref = _align_fm27_ref_to_manny_rest_pose(fm27_ref, manny_by_name)
        manny_quats = {name: b["cs_rot_xyzw"] for name, b in manny_by_name.items()}
    else:
        manny_quats = manny_ref_raw

    inv_yaw90 = quat_conj(Q_UE5_YAW_POS90)
    offsets = np.zeros((len(profile.bones), 4), dtype=np.float64)
    offsets[:, 3] = 1.0

    for bone in profile.bones:
        if bone.manny_name not in manny_quats:
            raise ValueError(f"Manny reference JSON missing bone {bone.manny_name!r}")
        q_m_ref = quat_normalize(np.asarray(manny_quats[bone.manny_name], dtype=np.float64))
        q_f_ref = fm27_ref[bone.manny_name]
        # q_manny_cs(t) = q_yaw90 * q_fm27_ue(t) * q_bind_offset
        offsets[bone.out_index] = quat_normalize(quat_mul(quat_conj(q_f_ref), quat_mul(inv_yaw90, q_m_ref)))
    return offsets


def _map_pose_to_profile(
    clip: FM27ClipData,
    entity_indices: Sequence[int],
    profile: BoneProfile,
    bind_offsets: Optional[np.ndarray],
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Map selected entity active bones (0..85) into UE5 component and parent-local transforms."""
    frame_count = clip.match_times.shape[0]
    sel_count = len(entity_indices)
    out_bone_count = len(profile.bones)

    cs_pos_cm = np.empty((frame_count, sel_count, out_bone_count, 3), dtype=np.float64)
    cs_rot = np.empty((frame_count, sel_count, out_bone_count, 4), dtype=np.float64)

    for s_idx, ent_idx in enumerate(entity_indices):
        if clip.active_bone_counts[ent_idx] < 86:
            raise ValueError(f"Entity {ent_idx} has only {clip.active_bone_counts[ent_idx]} active bones")
        # Extract strictly active humanoid slots [0..85]; ignore unused slots [86..125].
        pos_u = clip.bone_transforms[:, ent_idx, 0, :86, :3]
        rot_u = clip.bone_transforms[:, ent_idx, 1, :86, :]
        if not (np.all(np.isfinite(pos_u)) and np.all(np.isfinite(rot_u))):
            raise ValueError(f"Non-finite values in active bones [0..85] for entity {ent_idx}")

        ent_cs_pos = unity_pos_to_ue5_cm(pos_u)
        ent_cs_rot = unity_quat_to_ue5(rot_u)

        for bone in profile.bones:
            b = bone.out_index
            if bone.fm27_index is not None:
                cs_pos_cm[:, s_idx, b, :] = ent_cs_pos[:, bone.fm27_index, :]
                cs_rot[:, s_idx, b, :] = ent_cs_rot[:, bone.fm27_index, :]
            elif bone.manny_name == "spine_04":
                # Synthetic bone interpolated halfway between Character_Spine2 (4) and Character_Spine3 (5).
                q_s2 = ent_cs_rot[:, 4, :]
                q_s3 = ent_cs_rot[:, 5, :]
                q_rel = quat_mul(quat_conj(q_s2), q_s3)
                q_half = quat_slerp_identity(q_rel, 0.5)
                cs_rot[:, s_idx, b, :] = quat_normalize(quat_mul(q_s2, q_half))
                cs_pos_cm[:, s_idx, b, :] = 0.5 * (ent_cs_pos[:, 4, :] + ent_cs_pos[:, 5, :])
            else:
                raise ValueError(f"Unsupported synthetic bone {bone.manny_name!r}")

    if bind_offsets is not None:
        # Rotate component-space coordinates into SKM_Manny +Y_E mesh frame, keeping root alignment intact.
        yaw90_b = np.broadcast_to(Q_UE5_YAW_POS90, cs_rot.shape)
        cs_pos_cm = quat_rotate_vec(np.broadcast_to(Q_UE5_YAW_POS90, (frame_count, sel_count, out_bone_count, 4)), cs_pos_cm)
        cs_rot = quat_normalize(quat_mul(yaw90_b, quat_mul(cs_rot, bind_offsets[None, None, :, :])))

    # Enforce temporal sign continuity on component-space rotations before computing parent-local rotations.
    cs_rot = enforce_hemisphere_continuity(cs_rot)

    local_pos_cm = np.empty_like(cs_pos_cm)
    local_rot = np.empty_like(cs_rot)
    for bone in profile.bones:
        b = bone.out_index
        p = bone.parent_out_index
        if p < 0:
            local_pos_cm[:, :, b, :] = cs_pos_cm[:, :, b, :]
            local_rot[:, :, b, :] = cs_rot[:, :, b, :]
        else:
            p_rot = cs_rot[:, :, p, :]
            p_rot_inv = quat_conj(p_rot)
            local_rot[:, :, b, :] = quat_normalize(quat_mul(p_rot_inv, cs_rot[:, :, b, :]))
            local_pos_cm[:, :, b, :] = quat_rotate_vec(p_rot_inv, cs_pos_cm[:, :, b, :] - cs_pos_cm[:, :, p, :])

    local_rot = enforce_hemisphere_continuity(local_rot)
    return cs_pos_cm, cs_rot, local_pos_cm, local_rot


def _filter_in_window_events(meta: Dict[str, Any], min_slice: int, max_slice: int) -> List[Dict[str, Any]]:
    """Return commentary events overlapping the clip's recorded time-slice range."""
    events = meta.get("Events", [])
    return [
        ev
        for ev in events
        if int(ev.get("TimeSlice", -1)) + int(ev.get("DurationTimeSlices", 0)) >= min_slice
        and int(ev.get("TimeSlice", -1)) <= max_slice
    ]


def convert_clip(
    meta_path: Path,
    bin_path: Path,
    out_dir: Path,
    profile_name: str = "body",
    include_officials: bool = False,
    manny_ref_path: Optional[Path] = None,
    sample_frames: int = 0,
) -> Tuple[Path, Path]:
    """Convert an FM27 recording to UE5 Manny binary + JSON metadata."""
    profile = select_bone_profile(profile_name)
    clip = read_fm27_clip(meta_path, bin_path)
    selected_indices = select_entities(clip.meta, clip.world_transforms, include_officials=include_officials)
    if not selected_indices:
        raise ValueError("No active pitch entities selected for conversion")

    bind_offsets = load_manny_ref_offsets(manny_ref_path, profile)

    ball_pos_cm = unity_pos_to_ue5_cm(clip.ball_pos)
    ball_rot = enforce_hemisphere_continuity(unity_quat_to_ue5(clip.ball_rot))

    sel_world = clip.world_transforms[:, selected_indices, :]
    root_pos_cm = unity_pos_to_ue5_cm(sel_world[:, :, :3])
    root_rot = enforce_hemisphere_continuity(unity_quat_to_ue5(sel_world[:, :, 3:]))

    cs_pos_cm, cs_rot, local_pos_cm, local_rot = _map_pose_to_profile(
        clip, selected_indices, profile, bind_offsets
    )

    out_dir.mkdir(parents=True, exist_ok=True)
    clip_base = clip.meta.get("ClipBaseName") or bin_path.name.replace(".frames.bin", "")
    out_bin_path = out_dir / f"{clip_base}.ue5.bin"
    out_meta_path = out_dir / f"{clip_base}.ue5.meta.json"

    frame_count = int(clip.match_times.shape[0])
    entity_count = len(selected_indices)
    bone_count = len(profile.bones)

    # Pack per-frame records cleanly in float32 for UE5 Blueprint/Python loading.
    with open(out_bin_path, "wb") as f:
        f.write(FM27UE5_MAGIC)
        f.write(struct.pack("<Iiii", FM27UE5_VERSION, frame_count, entity_count, bone_count))
        for fi in range(frame_count):
            f.write(
                struct.pack(
                    "<fiiibbH",
                    float(clip.match_times[fi]),
                    int(clip.time_slices[fi]),
                    int(clip.clock_minutes[fi]),
                    int(clip.clock_seconds[fi]),
                    int(clip.home_goals[fi]),
                    int(clip.away_goals[fi]),
                    0,
                )
            )
            ball_f32 = np.concatenate([ball_pos_cm[fi], ball_rot[fi]]).astype("<f4")
            f.write(ball_f32.tobytes())

            roots_f32 = np.concatenate([root_pos_cm[fi], root_rot[fi]], axis=-1).astype("<f4")
            f.write(roots_f32.tobytes())

            bones_f32 = np.concatenate(
                [cs_pos_cm[fi], cs_rot[fi], local_pos_cm[fi], local_rot[fi]], axis=-1
            ).astype("<f4")
            f.write(bones_f32.tobytes())

    pitch_src = clip.meta.get("Pitch", {})
    height_scales = clip.meta.get("HeightScales", [])
    ent_lookup = {int(e["Index"]): e for e in clip.meta["Entities"]}
    entities_meta = []
    for out_idx, src_idx in enumerate(selected_indices):
        src_ent = ent_lookup[src_idx]
        entities_meta.append(
            {
                "output_index": out_idx,
                "source_entity_index": src_idx,
                "unique_id": src_ent["UniqueId"],
                "kind": src_ent["Kind"],
                "team_index": src_ent["TeamIndex"],
                "shirt_number": src_ent["ShirtNumber"],
                "shirt_name": src_ent["ShirtName"],
                "billboard_name": src_ent["BillboardName"],
                "is_goalkeeper": src_ent["IsGoalkeeper"],
                "is_male": src_ent["IsMale"],
                "height_metres": src_ent["HeightMetres"],
                "height_scale": height_scales[src_idx] if src_idx < len(height_scales) else 1.0,
            }
        )

    min_slice = int(clip.time_slices.min()) if frame_count > 0 else 0
    max_slice = int(clip.time_slices.max()) if frame_count > 0 else 0
    out_meta = {
        "format": "FM27UE5",
        "version": FM27UE5_VERSION,
        "source_clip": clip_base,
        "profile": profile.name,
        "manny_ref_applied": bind_offsets is not None,
        "frame_count": frame_count,
        "entity_count": entity_count,
        "bone_count": bone_count,
        "start_match_time": float(clip.match_times[0]) if frame_count > 0 else 0.0,
        "end_match_time": float(clip.match_times[-1]) if frame_count > 0 else 0.0,
        "duration_seconds": float(clip.match_times[-1] - clip.match_times[0]) if frame_count > 1 else 0.0,
        "coordinate_system": {
            "source": "Unity Y-up left-handed meters (+X right, +Y up, +Z forward)",
            "target": "UE5 Z-up left-handed centimeters (+X forward, +Y right, +Z up)",
            "position_map": "(z_u, x_u, y_u) * 100.0",
            "quaternion_map_xyzw": "(qz_u, qx_u, qy_u, qw_u)",
            "basis_determinant": 1,
            "bone_payload_per_bone_f32": [
                "cs_pos_cm[3]",
                "cs_rot_xyzw[4]",
                "local_pos_cm[3]",
                "local_rot_xyzw[4]",
            ],
            "manny_actor_note": (
                "If manny_ref_applied is false, orientations are in UE5 actor-aligned character space "
                "(+X forward). Supply --manny-ref exported from UE5 SKM_Manny to bake bind-pose offsets."
            ),
        },
        "pitch_cm": {
            "length_x": float(pitch_src.get("Length", 105.0)) * 100.0,
            "width_y": float(pitch_src.get("Width", 68.0)) * 100.0,
            "wetness_strength": pitch_src.get("WetnessStrength"),
            "condition_rating": pitch_src.get("ConditionRating"),
            "precipitation": pitch_src.get("Precipitation"),
            "pitch_type": pitch_src.get("PitchType"),
            "pitch_pattern": pitch_src.get("PitchPattern"),
        },
        "weather": clip.meta.get("Weather"),
        "home_kit": clip.meta.get("HomeKit"),
        "away_kit": clip.meta.get("AwayKit"),
        "entities": entities_meta,
        "bones": [
            {
                "index": b.out_index,
                "name": b.manny_name,
                "parent_index": b.parent_out_index,
                "parent_name": b.manny_parent,
                "fm27_index": b.fm27_index,
                "fm27_name": b.fm27_name,
                "group": b.group,
            }
            for b in profile.bones
        ],
        "unmapped_fm27_bones": [
            {"fm27_index": idx, "fm27_name": name, "reason": reason}
            for idx, name, reason in UNMAPPED_FM27_BONES
        ],
        "in_window_events": _filter_in_window_events(clip.meta, min_slice, max_slice),
    }

    with open(out_meta_path, "w", encoding="utf-8") as f:
        json.dump(out_meta, f, indent=2)

    if sample_frames > 0 and frame_count > 0:
        sample_count = min(sample_frames, frame_count)
        sample_out = {
            "source_clip": clip_base,
            "profile": profile.name,
            "frames": [],
        }
        for fi in range(sample_count):
            sample_out["frames"].append(
                {
                    "frame_index": fi,
                    "match_time": float(clip.match_times[fi]),
                    "ball_pos_cm": np.round(ball_pos_cm[fi], 3).tolist(),
                    "ball_rot_xyzw": np.round(ball_rot[fi], 6).tolist(),
                    "first_entity": {
                        "shirt_name": entities_meta[0]["shirt_name"],
                        "root_pos_cm": np.round(root_pos_cm[fi, 0], 3).tolist(),
                        "root_rot_xyzw": np.round(root_rot[fi, 0], 6).tolist(),
                        "core_bones": [
                            {
                                "name": b.manny_name,
                                "cs_pos_cm": np.round(cs_pos_cm[fi, 0, b.out_index], 3).tolist(),
                                "cs_rot_xyzw": np.round(cs_rot[fi, 0, b.out_index], 6).tolist(),
                                "local_pos_cm": np.round(local_pos_cm[fi, 0, b.out_index], 3).tolist(),
                                "local_rot_xyzw": np.round(local_rot[fi, 0, b.out_index], 6).tolist(),
                            }
                            for b in profile.bones[:10]
                        ],
                    },
                }
            )
        sample_path = out_dir / f"{clip_base}.ue5.sample.json"
        with open(sample_path, "w", encoding="utf-8") as f:
            json.dump(sample_out, f, indent=2)

    return out_bin_path, out_meta_path


def read_ue5_clip(
    bin_path: Path, meta_path: Path
) -> Tuple[Dict[str, Any], np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Read back a converted .ue5.bin + .ue5.meta.json for verification or UE5 import."""
    with open(meta_path, "r", encoding="utf-8") as f:
        meta = json.load(f)

    with open(bin_path, "rb") as f:
        hdr = f.read(24)
        if len(hdr) != 24 or hdr[:8] != FM27UE5_MAGIC:
            raise ValueError(f"Invalid FM27UE5 header in {bin_path}")
        ver, frame_count, entity_count, bone_count = struct.unpack("<Iiii", hdr[8:])
        if ver != FM27UE5_VERSION:
            raise ValueError(f"Unsupported FM27UE5 version {ver}")
        payload = f.read()

    frame_stride = 20 + 28 + entity_count * 28 + entity_count * bone_count * 56
    if len(payload) != frame_count * frame_stride:
        raise ValueError(f"Payload length {len(payload)} != expected {frame_count * frame_stride}")

    times = np.empty(frame_count, dtype=np.float64)
    ball = np.empty((frame_count, 7), dtype=np.float64)
    roots = np.empty((frame_count, entity_count, 7), dtype=np.float64)
    bones = np.empty((frame_count, entity_count, bone_count, 14), dtype=np.float64)

    root_off = 20 + 28
    bone_off = root_off + entity_count * 28
    for fi in range(frame_count):
        base = fi * frame_stride
        times[fi], = struct.unpack_from("<f", payload, base)
        ball[fi] = np.frombuffer(payload, dtype="<f4", count=7, offset=base + 20)
        roots[fi] = np.frombuffer(
            payload, dtype="<f4", count=entity_count * 7, offset=base + root_off
        ).reshape(entity_count, 7)
        bones[fi] = np.frombuffer(
            payload, dtype="<f4", count=entity_count * bone_count * 14, offset=base + bone_off
        ).reshape(entity_count, bone_count, 14)

    return meta, times, ball, roots, bones[..., :7], bones[..., 7:]


def verify_converted_clip(
    bin_path: Path,
    meta_path: Path,
    source_meta_path: Optional[Path] = None,
    source_bin_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Verify converted UE5 clip integrity, FK round-trip, spine_04 math, and limb lengths."""
    meta, times, ball, roots, cs_bones, local_bones = read_ue5_clip(bin_path, meta_path)
    frame_count, entity_count, bone_count, _ = cs_bones.shape
    bones_meta = meta["bones"]
    parents = [int(b["parent_index"]) for b in bones_meta]
    idx_by_name = {b["name"]: int(b["index"]) for b in bones_meta}

    if not (
        np.all(np.isfinite(ball))
        and np.all(np.isfinite(roots))
        and np.all(np.isfinite(cs_bones))
        and np.all(np.isfinite(local_bones))
    ):
        raise AssertionError("Non-finite values detected in converted UE5 clip")

    q_norms = np.concatenate(
        [
            np.linalg.norm(ball[:, 3:], axis=-1).ravel(),
            np.linalg.norm(roots[:, :, 3:], axis=-1).ravel(),
            np.linalg.norm(cs_bones[:, :, :, 3:], axis=-1).ravel(),
            np.linalg.norm(local_bones[:, :, :, 3:], axis=-1).ravel(),
        ]
    )
    min_q_norm = float(q_norms.min())
    max_q_norm = float(q_norms.max())
    if min_q_norm < 0.99995 or max_q_norm > 1.00005:
        raise AssertionError(f"Quaternion norm out of tolerance: [{min_q_norm}, {max_q_norm}]")

    # Root trajectory bounds check (cm, includes touchline/bench apron in case a player is subbed off)
    pitch_half_x = float(meta["pitch_cm"]["length_x"]) * 0.5 + 300.0
    pitch_half_y = float(meta["pitch_cm"]["width_y"]) * 0.5 + 800.0
    max_abs_x = float(np.max(np.abs(roots[:, :, 0])))
    max_abs_y = float(np.max(np.abs(roots[:, :, 1])))
    min_z = float(np.min(roots[:, :, 2]))
    max_z = float(np.max(roots[:, :, 2]))
    if max_abs_x > pitch_half_x or max_abs_y > pitch_half_y or min_z < -50.0 or max_z > 300.0:
        raise AssertionError(f"Root out of pitch bounds: x={max_abs_x}, y={max_abs_y}, z=[{min_z},{max_z}]")

    # Contiguous-frame root speed check (handles highlight jumps in clip_012703)
    dt = np.diff(times)
    contig = (dt > 1e-4) & (dt < 0.25)
    max_speed_mps = 0.0
    if np.any(contig):
        disp_cm = np.linalg.norm(np.diff(roots[:, :, :3], axis=0)[contig], axis=-1)
        speeds_mps = (disp_cm / 100.0) / dt[contig, None]
        max_speed_mps = float(speeds_mps.max())

    # Full-clip FK reconstruction check from (local_pos_cm, local_rot) -> (cs_pos_cm, cs_rot)
    fk_pos = np.empty((frame_count, entity_count, bone_count, 3), dtype=np.float64)
    fk_rot = np.empty((frame_count, entity_count, bone_count, 4), dtype=np.float64)
    for b in range(bone_count):
        p = parents[b]
        lp = local_bones[:, :, b, :3]
        lr = local_bones[:, :, b, 3:]
        if p < 0:
            fk_pos[:, :, b, :] = lp
            fk_rot[:, :, b, :] = lr
        else:
            fk_pos[:, :, b, :] = fk_pos[:, :, p, :] + quat_rotate_vec(fk_rot[:, :, p, :], lp)
            fk_rot[:, :, b, :] = quat_normalize(quat_mul(fk_rot[:, :, p, :], lr))

    fk_pos_err_cm = float(np.max(np.abs(fk_pos - cs_bones[:, :, :, :3])))
    q_dot = np.abs(np.sum(fk_rot * cs_bones[:, :, :, 3:], axis=-1))
    fk_rot_err = float(np.max(1.0 - np.clip(q_dot, 0.0, 1.0)))
    if fk_pos_err_cm > 0.02 or fk_rot_err > 1e-4:
        raise AssertionError(f"FK round-trip error too large: pos={fk_pos_err_cm}cm, rot={fk_rot_err}")

    # Verify synthetic spine_04 midpoint and (when uncalibrated) half-angle slerp composition
    spine04_pos_err_cm = 0.0
    spine04_rot_err = 0.0
    if {"spine_03", "spine_04", "spine_05"}.issubset(idx_by_name):
        s3, s4, s5 = idx_by_name["spine_03"], idx_by_name["spine_04"], idx_by_name["spine_05"]
        mid_pos = 0.5 * (cs_bones[:, :, s3, :3] + cs_bones[:, :, s5, :3])
        spine04_pos_err_cm = float(np.max(np.abs(cs_bones[:, :, s4, :3] - mid_pos)))
        if spine04_pos_err_cm > 0.02:
            raise AssertionError(f"spine_04 midpoint error: pos={spine04_pos_err_cm}cm")
        if not meta.get("manny_ref_applied", False):
            q_s4_local = local_bones[:, :, s4, 3:]
            q_s5_local = local_bones[:, :, s5, 3:]
            s4_s5_dot = np.abs(np.sum(q_s4_local * q_s5_local, axis=-1))
            spine04_rot_err = float(np.max(1.0 - np.clip(s4_s5_dot, 0.0, 1.0)))
            if spine04_rot_err > 1e-4:
                raise AssertionError(f"spine_04 rotation error: rot={spine04_rot_err}")

    # Check limb bone length stability in cm
    limb_pairs = [
        ("thigh_l", "calf_l"),
        ("calf_l", "foot_l"),
        ("thigh_r", "calf_r"),
        ("calf_r", "foot_r"),
        ("upperarm_l", "lowerarm_l"),
        ("lowerarm_l", "hand_l"),
        ("upperarm_r", "lowerarm_r"),
        ("lowerarm_r", "hand_r"),
    ]
    limb_stats: Dict[str, Dict[str, float]] = {}
    for a_name, b_name in limb_pairs:
        a_i, b_i = idx_by_name[a_name], idx_by_name[b_name]
        dists = np.linalg.norm(cs_bones[:, :, b_i, :3] - cs_bones[:, :, a_i, :3], axis=-1)
        per_ent_std = np.std(dists, axis=0)
        limb_stats[f"{a_name}->{b_name}"] = {
            "mean_cm_ent0": float(np.mean(dists[:, 0])),
            "max_std_cm": float(np.max(per_ent_std)),
        }
        if np.max(per_ent_std) > 0.5:
            raise AssertionError(f"Limb {a_name}->{b_name} length unstable: max_std={np.max(per_ent_std):.3f}cm")

    # Cross-check against source clip if provided
    source_len_err_cm = 0.0
    if source_meta_path is not None and source_bin_path is not None:
        src = read_fm27_clip(source_meta_path, source_bin_path)
        src_indices = [int(e["source_entity_index"]) for e in meta["entities"]]
        src_thigh_l = np.linalg.norm(
            src.bone_transforms[:, src_indices, 0, 75, :3] - src.bone_transforms[:, src_indices, 0, 74, :3],
            axis=-1,
        ) * 100.0
        ue_thigh_l = np.linalg.norm(
            cs_bones[:, :, idx_by_name["calf_l"], :3] - cs_bones[:, :, idx_by_name["thigh_l"], :3],
            axis=-1,
        )
        source_len_err_cm = float(np.max(np.abs(src_thigh_l - ue_thigh_l)))
        if source_len_err_cm > 0.02:
            raise AssertionError(f"Source thigh_l length mismatch: {source_len_err_cm}cm")

    return {
        "frame_count": frame_count,
        "entity_count": entity_count,
        "bone_count": bone_count,
        "quat_norm_min": min_q_norm,
        "quat_norm_max": max_q_norm,
        "max_abs_x_cm": max_abs_x,
        "max_abs_y_cm": max_abs_y,
        "root_z_range_cm": [min_z, max_z],
        "max_contig_speed_mps": max_speed_mps,
        "fk_max_pos_err_cm": fk_pos_err_cm,
        "fk_max_rot_err": fk_rot_err,
        "spine04_max_pos_err_cm": spine04_pos_err_cm,
        "spine04_max_rot_err": spine04_rot_err,
        "source_thigh_l_max_err_cm": source_len_err_cm,
        "limb_stats": limb_stats,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Convert an FM27 recording to UE5 Manny clip format.")
    parser.add_argument("--clip", required=True, help="Clip base path without .meta.json/.frames.bin suffix.")
    parser.add_argument("--out-dir", required=True, help="Output directory for .ue5.bin and .ue5.meta.json.")
    parser.add_argument("--profile", default="body", choices=("core", "body", "full"), help="Bone export profile.")
    parser.add_argument("--include-officials", action="store_true", help="Include referee and assistant referees.")
    parser.add_argument("--manny-ref", default=None, help="Optional UE5 SKM_Manny reference pose JSON.")
    parser.add_argument("--sample-frames", type=int, default=0, help="Optional sample JSON frame count.")
    parser.add_argument("--verify", action="store_true", help="Run full verification on output files.")
    args = parser.parse_args(argv)

    clip_base = Path(args.clip)
    meta_path = Path(f"{clip_base}.meta.json")
    bin_path = Path(f"{clip_base}.frames.bin")
    manny_ref = Path(args.manny_ref) if args.manny_ref else None

    out_bin, out_meta = convert_clip(
        meta_path=meta_path,
        bin_path=bin_path,
        out_dir=Path(args.out_dir),
        profile_name=args.profile,
        include_officials=args.include_officials,
        manny_ref_path=manny_ref,
        sample_frames=args.sample_frames,
    )
    print(f"Converted: {out_bin} ({out_bin.stat().st_size} B), {out_meta}")

    if args.verify:
        report = verify_converted_clip(out_bin, out_meta, source_meta_path=meta_path, source_bin_path=bin_path)
        print("Verify PASS:", json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
