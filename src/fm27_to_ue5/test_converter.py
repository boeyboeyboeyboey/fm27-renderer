"""Algebraic and end-to-end verification tests for fm27_to_ue5."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import numpy as np

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from fm27_to_ue5.bone_map import (  # noqa: E402
    FM27_BONES_86,
    UNITY_TO_UE5_BASIS,
    get_fm27_canonical_ue5_ref_quats,
    select_bone_profile,
)
from fm27_to_ue5.converter import (  # noqa: E402
    Q_UE5_YAW_POS90,
    convert_clip,
    load_manny_ref_offsets,
    quat_conj,
    quat_mul,
    quat_normalize,
    quat_rotate_vec,
    quat_slerp_identity,
    quat_to_mat,
    read_fm27_clip,
    unity_pos_to_ue5_cm,
    unity_quat_to_ue5,
    verify_converted_clip,
)


def test_coordinate_and_quaternion_algebra() -> None:
    """Verify cyclic basis permutation det=+1, conjugation, multiplication, and slerp."""
    assert abs(np.linalg.det(UNITY_TO_UE5_BASIS) - 1.0) < 1e-12
    rng = np.random.default_rng(12345)
    q_u = quat_normalize(rng.normal(size=(1000, 4)))
    q_ue = unity_quat_to_ue5(q_u)
    m_u = quat_to_mat(q_u)
    m_ue_from_basis = UNITY_TO_UE5_BASIS @ m_u @ UNITY_TO_UE5_BASIS.T
    m_ue_from_quat = quat_to_mat(q_ue)
    assert np.max(np.abs(m_ue_from_basis - m_ue_from_quat)) < 1e-12

    q2_u = quat_normalize(rng.normal(size=(1000, 4)))
    q2_ue = unity_quat_to_ue5(q2_u)
    prod_err = np.max(np.abs(unity_quat_to_ue5(quat_mul(q_u, q2_u)) - quat_mul(q_ue, q2_ue)))
    assert prod_err < 1e-12

    v_u = rng.normal(size=(1000, 3))
    v_rot_u = quat_rotate_vec(q_u, v_u)
    v_rot_ue = quat_rotate_vec(q_ue, unity_pos_to_ue5_cm(v_u) / 100.0)
    assert np.max(np.abs(unity_pos_to_ue5_cm(v_rot_u) / 100.0 - v_rot_ue)) < 1e-12

    # Half-angle slerp verification including negative-w inputs
    q_test = q_u.copy()
    q_test[:500] *= -1.0
    q_half = quat_slerp_identity(q_test, 0.5)
    q_double = quat_mul(q_half, q_half)
    dot = np.abs(np.sum(q_double * q_test, axis=-1))
    assert np.min(dot) > 1.0 - 1e-12


def test_profiles_and_synthetic_manny_retarget() -> None:
    """Verify bone profile sizes, topological ordering, and bind-pose calibration invariance."""
    assert len(FM27_BONES_86) == 86
    assert len(select_bone_profile("core").bones) == 26
    assert len(select_bone_profile("body").bones) == 36
    profile = select_bone_profile("full")
    assert len(profile.bones) == 66

    fm27_ref = get_fm27_canonical_ue5_ref_quats()
    rng = np.random.default_rng(77)
    rand_quats = quat_normalize(rng.normal(size=(len(profile.bones), 4)))
    synth_manny_ref = {b.manny_name: rand_quats[b.out_index].tolist() for b in profile.bones}

    with tempfile.TemporaryDirectory() as tmp:
        ref_path = Path(tmp) / "manny_ref.json"
        ref_path.write_text(json.dumps(synth_manny_ref), encoding="utf-8")
        offsets = load_manny_ref_offsets(ref_path, profile)
        assert offsets is not None
        for b in profile.bones:
            # Applying reference input must reproduce exact synthetic Manny reference orientation.
            q_out = quat_mul(Q_UE5_YAW_POS90, quat_mul(fm27_ref[b.manny_name], offsets[b.out_index]))
            assert np.max(np.abs(q_out - rand_quats[b.out_index])) < 1e-12
            # Applying world delta q_delta on FM27 input must rotate Manny output by yaw90 * q_delta * yaw90^-1.
            q_delta = rand_quats[(b.out_index + 3) % len(profile.bones)]
            q_in_rot = quat_mul(q_delta, fm27_ref[b.manny_name])
            q_out_rot = quat_mul(Q_UE5_YAW_POS90, quat_mul(q_in_rot, offsets[b.out_index]))
            q_expected = quat_mul(
                quat_mul(Q_UE5_YAW_POS90, quat_mul(q_delta, quat_conj(Q_UE5_YAW_POS90))),
                rand_quats[b.out_index],
            )
            assert np.max(np.abs(q_out_rot - q_expected)) < 1e-12


def test_canonical_ref_against_standing_entity() -> None:
    """Verify canonical T-pose ref quats have no flipped/transposed axes vs standing Entity 11."""
    rec_dir = Path("E:/Projects/fm27-renderer/recordings")
    clip = read_fm27_clip(
        rec_dir / "clip_20261128_010945.meta.json",
        rec_dir / "clip_20261128_010945.frames.bin",
    )
    fm27_ref = get_fm27_canonical_ue5_ref_quats()
    profile = select_bone_profile("full")
    # Entity 11 (Steele) frame 0 is standing upright; arms hang down (~90 deg from T-pose), legs/feet/spine near ref.
    rots_ue = unity_quat_to_ue5(clip.bone_transforms[0, 11, 1, :86, :])
    max_angle_by_group = {}
    for b in profile.bones:
        if b.fm27_index is None:
            continue
        q_obs = rots_ue[b.fm27_index]
        q_ref = fm27_ref[b.manny_name]
        dot = float(np.clip(abs(np.dot(q_obs, q_ref)), 0.0, 1.0))
        angle_deg = float(np.degrees(2.0 * np.arccos(dot)))
        max_angle_by_group[b.manny_name] = angle_deg
        # Standing pose should never exhibit 120-180 deg axis flips on spine/legs/feet/hands.
        if b.group == "core" and b.manny_name not in {"upperarm_l", "lowerarm_l", "upperarm_r", "lowerarm_r", "hand_l", "hand_r"}:
            assert angle_deg < 45.0, f"Canonical ref mismatch on {b.manny_name}: {angle_deg:.1f} deg"
        elif b.manny_name in {"hand_l", "hand_r"}:
            assert angle_deg < 90.0, f"Canonical hand ref mismatch on {b.manny_name}: {angle_deg:.1f} deg"


def test_real_gate1_clips() -> None:
    """Convert and verify both Gate 1 recordings end-to-end."""
    rec_dir = Path("E:/Projects/fm27-renderer/recordings")
    out_dir = rec_dir / "ue5"
    clips = [
        ("clip_20261128_010945", 992, 22, {11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34}),
        ("clip_20261128_012703", 222, 22, {11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 24, 25, 26, 28, 29, 30, 31, 32, 33, 38, 46}),
    ]
    for base_name, exp_frames, exp_players, exp_ids in clips:
        meta_path = rec_dir / f"{base_name}.meta.json"
        bin_path = rec_dir / f"{base_name}.frames.bin"
        out_bin, out_meta = convert_clip(
            meta_path=meta_path,
            bin_path=bin_path,
            out_dir=out_dir,
            profile_name="body",
            sample_frames=2,
        )
        with open(out_meta, "r", encoding="utf-8") as f:
            m = json.load(f)
        actual_ids = {int(e["source_entity_index"]) for e in m["entities"]}
        assert actual_ids == exp_ids, f"{base_name}: {actual_ids} != {exp_ids}"
        report = verify_converted_clip(out_bin, out_meta, source_meta_path=meta_path, source_bin_path=bin_path)
        assert report["frame_count"] == exp_frames
        assert report["entity_count"] == exp_players
        assert report["bone_count"] == 36
        print(f"Verified {base_name}: {json.dumps(report)}")

    # Verify full convert_clip + verify_converted_clip pipeline with synthetic --manny-ref (curved spine)
    profile = select_bone_profile("body")
    rng = np.random.default_rng(99)
    synth_ref = {b.manny_name: q.tolist() for b, q in zip(profile.bones, quat_normalize(rng.normal(size=(36, 4))))}
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        ref_path = tmp_dir / "synth_manny_ref.json"
        ref_path.write_text(json.dumps(synth_ref), encoding="utf-8")
        meta_path = rec_dir / "clip_20261128_012703.meta.json"
        bin_path = rec_dir / "clip_20261128_012703.frames.bin"
        out_bin, out_meta = convert_clip(
            meta_path=meta_path,
            bin_path=bin_path,
            out_dir=tmp_dir,
            profile_name="body",
            manny_ref_path=ref_path,
        )
        cal_report = verify_converted_clip(out_bin, out_meta, source_meta_path=meta_path, source_bin_path=bin_path)
        assert cal_report["frame_count"] == 222
        assert cal_report["fk_max_pos_err_cm"] < 0.02

    # If UE 5.8 manny_ref_full.json is present, verify exact A-pose limb alignment (< 0.05 deg)
    manny_full_path = out_dir / "manny_ref_full.json"
    if manny_full_path.exists():
        from fm27_to_ue5.converter import read_ue5_clip

        manny_full = json.loads(manny_full_path.read_text(encoding="utf-8"))
        m_by_name = {b["name"]: b for b in manny_full["bones"]}
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            meta_path = rec_dir / "clip_20261128_010945.meta.json"
            bin_path = rec_dir / "clip_20261128_010945.frames.bin"
            out_bin, out_meta = convert_clip(
                meta_path=meta_path,
                bin_path=bin_path,
                out_dir=tmp_dir,
                profile_name="body",
                manny_ref_path=manny_full_path,
            )
            _, _, _, _, cs_cal, _ = read_ue5_clip(out_bin, out_meta)
            src = read_fm27_clip(meta_path, bin_path)
            idx_by_name = {b["name"]: int(b["index"]) for b in json.loads(out_meta.read_text())["bones"]}
            segs = [
                ("pelvis", 1, "spine_01", 2),
                ("upperarm_l", 17, "lowerarm_l", 18),
                ("lowerarm_l", 18, "hand_l", 19),
                ("upperarm_r", 46, "lowerarm_r", 47),
                ("lowerarm_r", 47, "hand_r", 48),
                ("thigh_l", 74, "calf_l", 75),
                ("foot_l", 76, "ball_l", 77),
                ("thigh_r", 80, "calf_r", 81),
                ("foot_r", 82, "ball_r", 83),
            ]
            for s_ent, src_ent in [(0, 11), (1, 12)]:
                pos_ue = unity_pos_to_ue5_cm(src.bone_transforms[0, src_ent, 0, :86, :3])
                for an, ai, bn, bi in segs:
                    v_true = quat_rotate_vec(Q_UE5_YAW_POS90, pos_ue[bi] - pos_ue[ai])
                    v_true /= np.linalg.norm(v_true)
                    pa = np.asarray(m_by_name[an]["cs_pos_cm"], dtype=np.float64)
                    pb = np.asarray(m_by_name[bn]["cs_pos_cm"], dtype=np.float64)
                    qm = np.asarray(m_by_name[an]["cs_rot_xyzw"], dtype=np.float64)
                    v_m_local = quat_rotate_vec(quat_conj(qm), (pb - pa) / np.linalg.norm(pb - pa))
                    v_pred = quat_rotate_vec(cs_cal[0, s_ent, idx_by_name[an], 3:], v_m_local)
                    ang = float(np.degrees(np.arccos(np.clip(np.dot(v_true, v_pred), -1.0, 1.0))))
                    assert ang < 0.05, f"Manny A-pose alignment err on ent {src_ent} {an}->{bn}: {ang:.3f} deg"


def main() -> int:
    test_coordinate_and_quaternion_algebra()
    test_profiles_and_synthetic_manny_retarget()
    test_canonical_ref_against_standing_entity()
    test_real_gate1_clips()
    print("ALL STAGE 2A TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
