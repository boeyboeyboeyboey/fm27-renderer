"""Resample calibrated FM27 UE5 clips to 30fps and precompute Manny bone tracks + broadcast camera."""

from __future__ import annotations

import json
from pathlib import Path
import struct
import sys
from typing import Dict, List, Tuple
import numpy as np

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from fm27_to_ue5.converter import (  # noqa: E402
    enforce_hemisphere_continuity,
    quat_normalize,
    read_ue5_clip,
)

TARGET_FPS = 30.0
FM27_NEUTRAL_HIPS_Z_CM = 87.0


def slerp_batch(q0: np.ndarray, q1: np.ndarray, alpha: np.ndarray) -> np.ndarray:
    """Vectorized shortest-path SLERP between unit quaternion arrays q0 and q1 at fraction alpha."""
    q0 = quat_normalize(q0)
    q1 = quat_normalize(q1)
    dot = np.sum(q0 * q1, axis=-1)
    flip = dot < 0.0
    if np.any(flip):
        q1 = np.where(flip[..., None], -q1, q1)
        dot = np.abs(dot)
    dot = np.clip(dot, 0.0, 1.0)

    linear = dot > 0.9995
    a = alpha[..., None] if alpha.ndim < q0.ndim else alpha
    # Linear fallback for tiny angles
    res_lin = quat_normalize((1.0 - a) * q0 + a * q1)

    theta_0 = np.arccos(dot)
    sin_theta_0 = np.sin(theta_0)
    safe_sin = np.where(linear, 1.0, sin_theta_0)
    s0 = np.sin((1.0 - alpha) * theta_0) / safe_sin
    s1 = np.sin(alpha * theta_0) / safe_sin
    res_slerp = quat_normalize(s0[..., None] * q0 + s1[..., None] * q1)
    return np.where(linear[..., None], res_lin, res_slerp)


def build_collapsed_timeline(times: np.ndarray, gap_threshold: float = 0.5) -> Tuple[np.ndarray, np.ndarray]:
    """Collapse highlight time jumps (> gap_threshold) to 0.05s and return (playback_times, cut_flags)."""
    n = len(times)
    out_t = np.zeros(n, dtype=np.float64)
    is_cut = np.zeros(n - 1, dtype=bool)
    for i in range(1, n):
        dt = float(times[i] - times[i - 1])
        if dt <= 0.0 or dt > gap_threshold:
            out_t[i] = out_t[i - 1] + 0.05
            is_cut[i - 1] = True
        else:
            out_t[i] = out_t[i - 1] + dt
    return out_t, is_cut


def compute_broadcast_camera(ball_pos: np.ndarray, fps: float = TARGET_FPS) -> Tuple[np.ndarray, np.ndarray]:
    """Compute smooth TV broadcast camera locations (cm) and UE5 (roll, pitch, yaw) deg."""
    n = ball_pos.shape[0]
    smooth_target = np.zeros((n, 3), dtype=np.float64)
    cur = np.array([ball_pos[0, 0], ball_pos[0, 1], 100.0], dtype=np.float64)
    alpha = 1.0 - np.exp(-2.2 / fps)
    for i in range(n):
        if i > 0 and np.linalg.norm(ball_pos[i] - ball_pos[i - 1]) > 800.0:
            cur = np.array([ball_pos[i, 0], ball_pos[i, 1], 100.0], dtype=np.float64)
        else:
            tgt = np.array([ball_pos[i, 0], ball_pos[i, 1], 100.0], dtype=np.float64)
            cur = cur + alpha * (tgt - cur)
        smooth_target[i] = cur

    cam_pos = np.empty((n, 3), dtype=np.float64)
    cam_pos[:, 0] = np.clip(smooth_target[:, 0] * 0.72, -2900.0, 2900.0)
    cam_pos[:, 1] = -4700.0 + np.clip(smooth_target[:, 1] * 0.18, -500.0, 500.0)
    cam_pos[:, 2] = 2150.0

    look_pt = np.empty((n, 3), dtype=np.float64)
    look_pt[:, 0] = np.clip(smooth_target[:, 0] * 0.85, -3600.0, 3600.0)
    look_pt[:, 1] = np.clip(smooth_target[:, 1] * 0.45, -1600.0, 1600.0)
    look_pt[:, 2] = 110.0

    fwd = look_pt - cam_pos
    yaw_deg = np.degrees(np.arctan2(fwd[:, 1], fwd[:, 0]))
    horiz = np.hypot(fwd[:, 0], fwd[:, 1])
    pitch_deg = np.degrees(np.arctan2(fwd[:, 2], horiz))
    roll_deg = np.zeros_like(yaw_deg)
    cam_rot_rpy = np.stack([roll_deg, pitch_deg, yaw_deg], axis=-1)
    return cam_pos, cam_rot_rpy


def prepare_baked_clip(
    clip_base: str,
    calibrated_dir: Path,
    manny_full_path: Path,
    out_dir: Path,
) -> Path:
    """Resample calibrated clip to 30fps and pack UE5-ready binary + metadata."""
    meta, times, ball, roots, cs_bones, local_bones = read_ue5_clip(
        calibrated_dir / f"{clip_base}.ue5.bin",
        calibrated_dir / f"{clip_base}.ue5.meta.json",
    )
    manny_full = json.loads(manny_full_path.read_text(encoding="utf-8"))
    manny_by_name = {b["name"]: b for b in manny_full["bones"]}
    manny_pelvis_z = float(manny_full["pelvis_z_cm"])
    manny_height_m = float(manny_full["estimated_height_m"])

    t_collapsed, is_cut = build_collapsed_timeline(times)
    duration = float(t_collapsed[-1])
    out_frames = max(2, int(round(duration * TARGET_FPS)) + 1)
    t_sample = np.linspace(0.0, duration, out_frames, dtype=np.float64)

    seg_idx = np.searchsorted(t_collapsed, t_sample, side="right") - 1
    seg_idx = np.clip(seg_idx, 0, len(t_collapsed) - 2)
    dt_seg = np.maximum(1e-6, t_collapsed[seg_idx + 1] - t_collapsed[seg_idx])
    alpha = np.clip((t_sample - t_collapsed[seg_idx]) / dt_seg, 0.0, 1.0)
    # Snap across highlight cuts instead of blending across distant positions
    cut_mask = is_cut[seg_idx]
    alpha = np.where(cut_mask, np.where(alpha < 0.5, 0.0, 1.0), alpha)

    # Resample ball, roots, and bone local rotations
    ball_pos = (1.0 - alpha[:, None]) * ball[seg_idx, :3] + alpha[:, None] * ball[seg_idx + 1, :3]
    ball_rot = enforce_hemisphere_continuity(slerp_batch(ball[seg_idx, 3:], ball[seg_idx + 1, 3:], alpha))

    root_pos = (1.0 - alpha[:, None, None]) * roots[seg_idx, :, :3] + alpha[:, None, None] * roots[seg_idx + 1, :, :3]
    root_rot = enforce_hemisphere_continuity(
        slerp_batch(roots[seg_idx, :, 3:], roots[seg_idx + 1, :, 3:], alpha[:, None])
    )

    bone_local_rot = enforce_hemisphere_continuity(
        slerp_batch(
            local_bones[seg_idx, :, :, 3:],
            local_bones[seg_idx + 1, :, :, 3:],
            alpha[:, None, None],
        )
    )

    # Scale pelvis translation cleanly into Manny's rest-pose height so feet meet Z = 0
    pelvis_idx = next(b["index"] for b in meta["bones"] if b["name"] == "pelvis")
    hscales = np.array([float(e["height_scale"]) for e in meta["entities"]], dtype=np.float64)
    pelvis_cs_src = (
        (1.0 - alpha[:, None, None]) * cs_bones[seg_idx, :, pelvis_idx, :3]
        + alpha[:, None, None] * cs_bones[seg_idx + 1, :, pelvis_idx, :3]
    )
    pelvis_pos_manny = (pelvis_cs_src / hscales[None, :, None]) * (manny_pelvis_z / FM27_NEUTRAL_HIPS_Z_CM)
    # cs_bones from calibrated converter output is already in Manny +Y_E mesh frame.
    pelvis_pos_mesh = pelvis_pos_manny

    # Build full (F, E, B, 3) local translations: pelvis uses animated pelvis_pos_mesh; children use Manny native rest local_pos
    bone_count = len(meta["bones"])
    entity_count = len(meta["entities"])
    bone_local_pos = np.empty((out_frames, entity_count, bone_count, 3), dtype=np.float64)
    for b in meta["bones"]:
        bi = int(b["index"])
        bname = b["name"]
        if bname == "pelvis":
            bone_local_pos[:, :, bi, :] = pelvis_pos_mesh
        else:
            bone_local_pos[:, :, bi, :] = np.asarray(manny_by_name[bname]["local_pos_cm"], dtype=np.float64)

    cam_pos, cam_rot_rpy = compute_broadcast_camera(ball_pos)

    out_dir.mkdir(parents=True, exist_ok=True)
    out_bin = out_dir / f"{clip_base}.baked30.bin"
    out_meta = out_dir / f"{clip_base}.baked30.json"

    with open(out_bin, "wb") as f:
        f.write(struct.pack("<iii", out_frames, entity_count, bone_count))
        f.write(ball_pos.astype("<f4").tobytes())
        f.write(ball_rot.astype("<f4").tobytes())
        f.write(cam_pos.astype("<f4").tobytes())
        f.write(cam_rot_rpy.astype("<f4").tobytes())
        f.write(root_pos.astype("<f4").tobytes())
        f.write(root_rot.astype("<f4").tobytes())
        f.write(bone_local_pos.astype("<f4").tobytes())
        f.write(bone_local_rot.astype("<f4").tobytes())

    baked_meta = {
        "source_clip": clip_base,
        "fps": TARGET_FPS,
        "frame_count": out_frames,
        "duration_seconds": duration,
        "entity_count": entity_count,
        "bone_count": bone_count,
        "manny_estimated_height_m": manny_height_m,
        "bone_names": [b["name"] for b in meta["bones"]],
        "home_kit": meta["home_kit"],
        "away_kit": meta["away_kit"],
        "entities": [
            {
                **e,
                "ue_scale": float(e["height_metres"]) / manny_height_m,
            }
            for e in meta["entities"]
        ],
        "binary_file": str(out_bin),
    }
    out_meta.write_text(json.dumps(baked_meta, indent=2), encoding="utf-8")
    print(f"Prepared {clip_base}: {out_frames} frames @ 30fps ({duration:.2f}s) -> {out_bin}")
    return out_meta


def main() -> None:
    cal_dir = Path(r"E:\Projects\fm27-renderer\recordings\ue5\calibrated")
    manny_full = Path(r"E:\Projects\fm27-renderer\recordings\ue5\manny_ref_full.json")
    out_dir = Path(r"E:\Projects\fm27-renderer\recordings\ue5\baked30")
    for c in ("clip_20261128_010945", "clip_20261128_012703"):
        prepare_baked_clip(c, cal_dir, manny_full, out_dir)


if __name__ == "__main__":
    main()
