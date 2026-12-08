"""Convert FM27 RealFaces .rfh (RFH1) head files to skinned glTF 2.0 binary (.glb) for UE5 glTFRuntime.

Stage B3 Stage 2 (Option 2): every head is exported in SK_Mannequin bind-pose component space with a
7-joint skin (spine_04, spine_05, neck_01, neck_02, head, clavicle_l, clavicle_r), so the plugin can mount it as a
skeletal follower of the player body. The neck weights are the body's own (neck_skin_weights.json). glTFRuntime's YForward basis maps glTF (x, y, z) metres to UE (100x, 100z, 100y) cm
(ue5/FM27Gate2/Plugins/glTFRuntime/Source/glTFRuntime/Public/glTFRuntimeParser.h:346-348). Offline,
deterministic, no Blender: all body data is hardcoded below or in neck_skin_weights.json.
"""

from __future__ import annotations

import argparse
import io
import json
import math
import struct
import zipfile
import zlib
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageFilter

# PES head-space collar baseline, and where it lands in SK_Mannequin component space. This is the
# Option 1 placement (HeadAnchor at Z 148 cm + RealFaceHeadOffsetZCm -1.8, forward offset -0.5 cm in
# FM27LiveBridgeActor.cpp), which seated the heads correctly.
PES_NECK_Y_M = 1.43
BIND_Z_UE_CM = 146.2
BIND_Y_UE_CM = -0.5

# SK_Mannequin reference pose, component space (cm, quaternion x, y, z, w), from
# recordings/ue5/manny_ref_full.json (SKM_Manny_Simple). The SKM_FM27_Player_* bodies use the same rest pose.
SKIN_BONES: tuple[tuple[str, tuple[float, float, float], tuple[float, float, float, float]], ...] = (
    ("spine_04", (0.0, 3.717967, 121.926401), (-0.058264406, 0.704701791, 0.058269935, -0.704702248)),
    ("spine_05", (0.0, 0.525097, 141.102204), (0.062456445, -0.704343093, -0.062456445, 0.704343093)),
    ("neck_01", (0.0, -1.56671, 152.804482), (0.08491096, 0.70199012, -0.08491096, -0.70199012)),
    ("neck_02", (0.0, -0.348288, 157.767364), (-0.073176751, -0.703310022, 0.073177954, 0.703310147)),
    ("head", (0.0, 0.663123, 162.575101), (-1e-08, 0.707106781, 1e-08, -0.707106781)),
    ("clavicle_l", (1.427904, -1.739814, 146.301051), (3.9093e-05, -0.076540652, 0.023019604, -0.996800695)),
    ("clavicle_r", (-1.427873, -1.73985, 146.300995), (0.996800695, 0.023019604, 0.076540652, 3.9093e-05)),
)
SKIN_PARENTS = (-1, 0, 1, 2, 3, 1, 1)  # index into SKIN_BONES; spine_04 is the skin root
HEAD_JOINT = 4

# The body's own neck and collar skin weights (SKM_FM27_Player_Male_BT2, generated once by
# extract_neck_skin_weights.py): [row][sector][bone], row k centred on z0_cm + k, sector k on k * 30 degrees.
# The face neck takes these, so it bends with the jersey collar instead of swinging out of it.
_NECK_SKIN_CACHE: dict[str, Any] = {}


def _neck_skin_table() -> tuple[float, np.ndarray]:
    """(z0_cm, weights) from neck_skin_weights.json, loaded on first use so the generator can import this module."""
    if not _NECK_SKIN_CACHE:
        data = json.loads(Path(__file__).with_name("neck_skin_weights.json").read_text(encoding="utf-8"))
        if tuple(data["bones"]) != tuple(b[0] for b in SKIN_BONES):
            raise RuntimeError("neck_skin_weights.json bone order does not match SKIN_BONES")
        _NECK_SKIN_CACHE["z0"] = float(data["z0_cm"])
        _NECK_SKIN_CACHE["w"] = np.asarray(data["weights"], dtype=np.float64)
    return _NECK_SKIN_CACHE["z0"], _NECK_SKIN_CACHE["w"]


NECK_SKIN_HEAD_ONLY_Z_CM = (166.0, 168.0)  # blend to head-only over this range (the table's top rows are ~0.99 head)

# Neck conform target (UE component space, cm). Radius around the vertical neck axis per height row and
# angle sector (0 deg = front +Y, 90 deg = +X). Derived on 8 Dec 2026 from the 10 SKM_FM27_Player_* FBXs:
# min(Male_BT2 body neck radius, smallest male jersey radius - 0.6 cm), at most 1 cm wider than the collar
# edge below it, smoothed along Z. Row k covers Z in [141 + k, 142 + k) and is sampled at its centre.
NECK_AXIS_UE_CM = (0.0, 0.8)
NECK_TARGET_Z0_CM = 141.5
NECK_TARGET_R_CM = np.array(
    (
        (7.17, 7.87, 8.04, 7.72, 8.04, 8.16, 8.61, 8.17, 8.01, 7.73, 8.09, 7.93),  # z 141
        (7.17, 7.87, 8.04, 7.72, 8.04, 8.16, 8.61, 8.17, 8.01, 7.73, 8.09, 7.93),  # z 142
        (7.17, 7.87, 8.04, 7.72, 8.04, 8.16, 8.61, 8.17, 8.01, 7.73, 8.09, 7.93),  # z 143
        (6.98, 7.65, 8.04, 7.72, 8.04, 8.16, 8.61, 8.17, 8.01, 7.73, 8.09, 7.75),  # z 144
        (6.41, 6.98, 8.04, 7.72, 8.04, 8.16, 8.61, 8.17, 8.01, 7.73, 8.09, 7.18),  # z 145
        (6.12, 6.33, 7.96, 7.72, 8.04, 8.16, 8.61, 8.17, 8.01, 7.73, 7.95, 6.35),  # z 146
        (6.05, 6.59, 7.54, 7.72, 8.04, 8.16, 8.61, 8.17, 8.01, 7.73, 7.51, 6.60),  # z 147
        (5.69, 6.68, 6.69, 7.68, 8.04, 8.16, 8.61, 8.17, 8.01, 7.62, 6.87, 6.73),  # z 148
        (5.28, 6.34, 6.65, 7.53, 8.04, 8.16, 8.61, 8.17, 8.01, 7.29, 6.78, 6.37),  # z 149
        (5.20, 5.86, 6.90, 7.30, 8.04, 8.16, 8.48, 8.17, 8.01, 7.36, 6.96, 5.79),  # z 150
        (5.35, 5.66, 6.88, 7.52, 8.04, 8.11, 8.09, 8.12, 8.01, 7.55, 6.88, 5.56),  # z 151
        (5.50, 5.64, 6.70, 7.49, 7.92, 7.87, 7.66, 7.87, 7.90, 7.48, 6.68, 5.70),  # z 152
        (5.76, 5.75, 6.52, 7.31, 7.54, 7.41, 7.43, 7.41, 7.52, 7.28, 6.50, 5.81),  # z 153
        (6.21, 6.02, 6.40, 7.19, 6.97, 7.28, 7.43, 7.29, 6.94, 7.17, 6.38, 5.97),  # z 154
        (6.53, 6.27, 6.33, 6.78, 6.83, 7.10, 7.08, 7.16, 6.82, 6.77, 6.30, 6.22),  # z 155
        (6.61, 6.29, 6.28, 6.41, 6.91, 7.03, 6.66, 7.05, 6.89, 6.40, 6.25, 6.30),  # z 156
        (6.61, 6.22, 6.27, 6.29, 6.62, 6.72, 6.42, 6.73, 6.60, 6.27, 6.27, 6.23),  # z 157
        (6.61, 6.20, 6.29, 6.28, 6.13, 6.39, 6.29, 6.40, 6.12, 6.28, 6.29, 6.21),  # z 158
        (6.61, 6.20, 6.30, 6.26, 5.86, 6.21, 6.15, 6.22, 5.84, 6.29, 6.30, 6.21),  # z 159
    ),
    dtype=np.float64,
)
# Hard jersey clearance: smallest male jersey radius in each 30-degree bin (bins centred on the sectors
# above) and 1 cm height row, minus 0.5 cm. 99 = no jersey within 14 cm of the axis there.
NECK_KIT_CAP_R_CM = np.array(
    (
        (8.89, 9.91, 99.00, 99.00, 99.00, 13.35, 11.20, 13.35, 99.00, 99.00, 12.85, 9.92),  # z 141
        (8.55, 9.25, 11.90, 99.00, 99.00, 13.14, 99.00, 13.14, 99.00, 99.00, 12.01, 9.26),  # z 142
        (8.09, 9.41, 12.25, 99.00, 99.00, 13.39, 11.97, 13.39, 99.00, 99.00, 12.12, 9.41),  # z 143
        (7.37, 8.21, 10.04, 99.00, 99.00, 99.00, 10.71, 99.00, 99.00, 99.00, 13.35, 8.25),  # z 144
        (6.51, 7.08, 11.15, 99.00, 99.00, 12.44, 11.79, 12.44, 99.00, 99.00, 10.48, 7.32),  # z 145
        (6.22, 6.43, 9.16, 99.00, 99.00, 11.32, 10.22, 11.32, 99.00, 99.00, 8.94, 6.45),  # z 146
        (6.74, 6.69, 7.82, 13.24, 99.00, 11.01, 11.96, 11.01, 99.00, 12.04, 7.64, 6.70),  # z 147
        (99.00, 6.97, 6.79, 11.00, 99.00, 10.64, 9.60, 10.65, 99.00, 11.11, 6.97, 7.03),  # z 148
        (99.00, 7.31, 6.75, 7.64, 99.00, 10.88, 9.39, 10.89, 99.00, 7.39, 6.88, 7.46),  # z 149
        (99.00, 99.00, 7.14, 7.40, 13.32, 9.98, 8.71, 9.98, 13.32, 7.46, 7.19, 99.00),  # z 150
        (99.00, 99.00, 8.14, 7.73, 12.17, 9.70, 8.19, 9.69, 12.17, 7.77, 8.19, 99.00),  # z 151
        (99.00, 99.00, 99.00, 7.60, 10.94, 8.06, 7.76, 8.05, 11.09, 7.59, 99.00, 99.00),  # z 152
        (99.00, 99.00, 99.00, 7.41, 7.68, 7.51, 7.53, 7.51, 7.66, 7.38, 99.00, 99.00),  # z 153
        (99.00, 99.00, 99.00, 7.46, 7.07, 7.40, 7.71, 7.39, 7.04, 7.43, 99.00, 99.00),  # z 154
        (99.00, 99.00, 99.00, 7.63, 6.93, 7.20, 7.92, 7.26, 6.92, 7.56, 99.00, 99.00),  # z 155
        (99.00, 99.00, 99.00, 99.00, 7.14, 7.46, 7.81, 7.37, 7.11, 99.00, 99.00, 99.00),  # z 156
        (99.00, 99.00, 99.00, 99.00, 7.30, 7.56, 99.00, 7.56, 7.29, 99.00, 99.00, 99.00),  # z 157
        (99.00, 99.00, 99.00, 99.00, 99.00, 99.00, 99.00, 99.00, 99.00, 99.00, 99.00, 99.00),  # z 158
        (99.00, 99.00, 99.00, 99.00, 99.00, 99.00, 99.00, 99.00, 99.00, 99.00, 99.00, 99.00),  # z 159
    ),
    dtype=np.float64,
)
CHIN_EXCLUDE_Y_CM = (7.0, 8.5)   # above Z 155, vertices this far forward are chin, not throat
# Front half: the PES throat meets its under-chin about 2 cm behind where the MetaHuman throat is, so conforming it
# to NECK_TARGET_R_CM pushed the throat out in front of the under-chin (a crease, then a bulge under the jaw). The
# throat is instead held at the PES radius just under the jaw (the anchor) and eased to the target by the collar.
NECK_ANCHOR_STEP_DEG = 10.0
NECK_ANCHOR_MAX_Z_CM = 160.0     # anchors never sit higher than this
NECK_JAW_JUMP_CM = 1.5           # radius rise within 1 cm that marks the jaw underside; the anchor is 1 cm below it
NECK_ANCHOR_OVER_CM = 0.5        # anchor radius at most this far outside the target (else walk down / clamp)
NECK_ANCHOR_UNDER_CM = 2.0       # and at most this far inside it
NECK_ANCHOR_BLEND_CM = 1.0       # raw PES at the anchor height, fully anchored this far below it
NECK_FRONT_DEG = (70.0, 110.0)  # anchored throat within 70 deg of the front, original blend beyond 110 deg
NECK_WAIST_Z_CM = (155.5, 163.5)  # back and sides: search band for the PES neck's narrowest point
# The target table is linear between 1 cm rows and 30-degree sectors; at the back it turns from vertical into the
# trapezius slope at one row (a hard horizontal crease on the nape). Lookups use a copy blurred by these sigmas.
NECK_TARGET_SMOOTH_Z_CM = 1.0
NECK_TARGET_SMOOTH_DEG = 10.0
NECK_CRACK_Z_CM = (146.0, 158.5)  # weld_neck_cracks height band (raw PES placement, below the mouth interior)
NECK_CRACK_MIN_R_CM = 3.5        # and at least this far from the neck axis
NECK_CRACK_MAX_CM = 0.3          # largest crack that is welded
# Neck geometry below the stretch top is stretched down so the open rim sits at RIM_TARGET_Z_CM, deep inside
# every jersey collar. Per sector: 1 cm below the lowest male collar edge, clamped to 152-155 cm.
RIM_STRETCH_TOP_Z_CM = np.array(
    (152.0, 152.0, 152.0, 153.02, 154.74, 154.54, 152.62, 154.57, 154.73, 153.03, 152.0, 152.0), dtype=np.float64
)
RIM_TARGET_Z_CM = 143.8
# Secondary shells (the PES trapezius skirt) are kept this far inside the main head shell in the neck band.
SHELL_TUCK_CM = 0.2
SHELL_LAYER_MAX_CM = 3.0        # other-shell surfaces further outside than this are not a layer of the same skin
SHELL_SHADE_LAYER_CM = 1.0      # inner layers up to this deep are shaded as the outer surface
SHELL_SKIRT_OFFSET_CM = 0.3     # a secondary shell this far outside the main shell (median, below SHELL_SKIRT_MAX_Z_CM) is a skirt
SHELL_SKIRT_MAX_Z_CM = 160.0
SHELL_SKIRT_TUCK_CM = 0.6
# Main-shell nape edge (back window only): pulled from its PES height (z 152-155) down to MAIN_EDGE_Z_CM, 2.1 cm
# under the lowest male back collar top (153.6), by an eased stretch starting MAIN_EDGE_STRETCH_CM above the edge.
MAIN_EDGE_Z_CM = 151.5
MAIN_EDGE_STRETCH_CM = 3.5
MAIN_EDGE_MAX_Z_CM = 158.0       # edges higher than this are not a nape edge; leave them alone
MAIN_EDGE_BACK_DEG = (100.0, 260.0)  # full effect from 120 to 240 degrees, fading to zero over 20 degrees

# Chin vertices forward of CHIN_WEIGHT_Y_CM (above Z 154) follow the head only.
CHIN_WEIGHT_Y_CM = (7.0, 9.0)
# Normals are fully recomputed (smooth, welded) below NECK_NORMAL_Z_CM[0], blending back to the PES normals by [1].
NECK_NORMAL_Z_CM = (159.0, 164.0)
NECK_NORMAL_BLUR_CM = 0.7         # cross-shell normal blur in the neck band (_blur_neck_normals)
NECK_NORMAL_BLUR_MAX_Z_CM = 162.0
# Face texture tone steps across UV seams are feathered below this height (feather_neck_texture_seams).
NECK_SEAM_TOP_Z_CM = 165.0
NECK_SEAM_FEATHER_CM = 2.0        # surface distance over which each side's correction fades out
NECK_SEAM_MAX_STEP = 40.0         # median step (0-255) above which the seam is a real colour edge (hair, ear)
NECK_SEAM_INSET_PX = 4.0          # tone sampled this far inside each side, on a 2 px box blur


def parse_rfh_chunks(raw: bytes) -> dict[str, bytes]:
    if len(raw) < 12:
        raise ValueError(f"RFH file too short ({len(raw)} B)")
    magic, ver, nchunks = struct.unpack_from("<4sII", raw, 0)
    if magic != b"RFH1" or ver != 1:
        raise ValueError(f"Unexpected RFH header magic={magic!r} ver={ver}")
    chunks: dict[str, bytes] = {}
    off = 12
    for _ in range(nchunks):
        if off + 8 > len(raw):
            raise ValueError("Truncated RFH chunk header")
        tag_b, clen = struct.unpack_from("<4sI", raw, off)
        off += 8
        if off + clen > len(raw):
            raise ValueError(f"Truncated RFH chunk {tag_b!r}")
        chunks[tag_b.decode("ascii")] = raw[off : off + clen]
        off += clen
    return chunks


def decode_rfh_mesh(comp_bytes: bytes) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Decode an RFH mesh into glTF axes in SK_Mannequin bind space: positions, normals, UVs, triangles (N x 3)."""
    dec = zlib.decompress(comp_bytes)
    vc, ic = struct.unpack_from("<II", dec, 0)
    if vc == 0 or ic == 0 or (ic % 3) != 0:
        raise ValueError(f"Invalid mesh counts vc={vc}, ic={ic}")
    expected_len = 8 + 34 * vc + 4 * ic
    if len(dec) != expected_len:
        raise ValueError(f"Mesh size mismatch: got {len(dec)}, expected {expected_len}")

    pos_u = np.frombuffer(dec, dtype="<f4", count=vc * 3, offset=8).reshape(vc, 3).copy()
    uv_u = np.frombuffer(dec, dtype="<f4", count=vc * 2, offset=8 + 12 * vc).reshape(vc, 2).copy()
    nrm_i16 = np.frombuffer(dec, dtype="<i2", count=vc * 3, offset=8 + 20 * vc).reshape(vc, 3)
    idx_u = np.frombuffer(dec, dtype="<u4", count=ic, offset=8 + 34 * vc).reshape(-1, 3).copy()

    if not np.all(np.isfinite(pos_u)) or not np.all(np.isfinite(uv_u)):
        raise ValueError("Non-finite vertex positions or UVs in RFH mesh")
    if int(idx_u.max()) >= vc:
        raise ValueError(f"Triangle index out of bounds: max={int(idx_u.max())} vc={vc}")

    # Convert Unity Y-up left-handed -> glTF Y-up right-handed by mirroring X, flipping winding, and flipping V,
    # then move the PES collar baseline to its SK_Mannequin bind-pose position.
    pos_g = pos_u.astype(np.float64)
    pos_g[:, 0] = -pos_g[:, 0]
    pos_g[:, 1] += BIND_Z_UE_CM / 100.0 - PES_NECK_Y_M
    pos_g[:, 2] += BIND_Y_UE_CM / 100.0

    uv_g = uv_u
    uv_g[:, 1] = 1.0 - uv_g[:, 1]

    nrm_g = nrm_i16.astype(np.float32) / 32767.0
    nrm_g[:, 0] = -nrm_g[:, 0]
    norms = np.linalg.norm(nrm_g, axis=1, keepdims=True)
    bad_nrm = norms[:, 0] < 1e-6
    nrm_g = np.where(bad_nrm[:, None], np.array([0.0, 0.0, 1.0], dtype=np.float32), nrm_g / np.maximum(norms, 1e-6))

    # Pick winding per mesh: choose whichever index order makes triangles agree with the vertex normals
    e1 = pos_g[idx_u[:, 1]] - pos_g[idx_u[:, 0]]
    e2 = pos_g[idx_u[:, 2]] - pos_g[idx_u[:, 0]]
    fn = np.cross(e1, e2)
    vn = nrm_g[idx_u[:, 0]] + nrm_g[idx_u[:, 1]] + nrm_g[idx_u[:, 2]]
    if float((np.sum(fn * vn, axis=1) > 0.0).mean()) < 0.5:
        tris = idx_u[:, [0, 2, 1]]
    else:
        tris = idx_u

    return pos_g, nrm_g.astype(np.float64), uv_g, tris.astype(np.uint32)


def gltf_to_ue_cm(pos_g: np.ndarray) -> np.ndarray:
    """glTF metres -> UE component space cm under glTFRuntime's YForward basis."""
    return np.stack([pos_g[:, 0] * 100.0, pos_g[:, 2] * 100.0, pos_g[:, 1] * 100.0], axis=1)


def ue_cm_to_gltf(pos_ue: np.ndarray) -> np.ndarray:
    return np.stack([pos_ue[:, 0] / 100.0, pos_ue[:, 2] / 100.0, pos_ue[:, 1] / 100.0], axis=1)


def _smoothstep(t: np.ndarray) -> np.ndarray:
    t = np.clip(t, 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _neck_angle_deg(pos_ue: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    dx = pos_ue[:, 0] - NECK_AXIS_UE_CM[0]
    dy = pos_ue[:, 1] - NECK_AXIS_UE_CM[1]
    return np.degrees(np.arctan2(dx, dy)) % 360.0, dx, dy


def _sector_lerp(values: np.ndarray, theta_deg: np.ndarray) -> np.ndarray:
    """Linear interpolation of per-sector values (sector k centred on k * 360 / n degrees), wrapping."""
    n_sect = values.shape[-1]
    fa = (theta_deg % 360.0) / (360.0 / n_sect)
    a0 = np.floor(fa).astype(np.int64) % n_sect
    a1 = (a0 + 1) % n_sect
    ta = fa - np.floor(fa)
    return values[..., a0] * (1 - ta) + values[..., a1] * ta


def _coarse_neck_target_r(theta_deg: np.ndarray, z_cm: np.ndarray) -> np.ndarray:
    """Bilinear lookup in NECK_TARGET_R_CM (angle wraps, height clamps)."""
    n_sect = NECK_TARGET_R_CM.shape[1]
    fa = (theta_deg % 360.0) / (360.0 / n_sect)
    a0 = np.floor(fa).astype(np.int64) % n_sect
    a1 = (a0 + 1) % n_sect
    ta = fa - np.floor(fa)
    fz = np.clip(z_cm - NECK_TARGET_Z0_CM, 0.0, NECK_TARGET_R_CM.shape[0] - 1.0)
    z0 = np.floor(fz).astype(np.int64)
    z1 = np.minimum(z0 + 1, NECK_TARGET_R_CM.shape[0] - 1)
    tz = fz - z0
    r00, r01 = NECK_TARGET_R_CM[z0, a0], NECK_TARGET_R_CM[z0, a1]
    r10, r11 = NECK_TARGET_R_CM[z1, a0], NECK_TARGET_R_CM[z1, a1]
    return (r00 * (1 - ta) + r01 * ta) * (1 - tz) + (r10 * (1 - ta) + r11 * ta) * tz


def _smoothed_neck_target_grid() -> np.ndarray:
    """NECK_TARGET_R_CM resampled to 0.1 cm x 1 degree and Gaussian-blurred (height edge-padded, angle wrapped)."""
    zs = NECK_TARGET_Z0_CM + np.arange((NECK_TARGET_R_CM.shape[0] - 1) * 10 + 1) * 0.1
    th = np.arange(360.0)
    grid = _coarse_neck_target_r(np.tile(th, (zs.size, 1)), np.repeat(zs[:, None], th.size, axis=1))
    for axis, sigma, wrap in ((0, NECK_TARGET_SMOOTH_Z_CM / 0.1, False), (1, NECK_TARGET_SMOOTH_DEG, True)):
        half = int(math.ceil(3.0 * sigma))
        k = np.exp(-0.5 * (np.arange(-half, half + 1) / sigma) ** 2)
        k /= k.sum()
        padded = np.pad(grid, [(half, half) if a == axis else (0, 0) for a in range(2)], mode="wrap" if wrap else "edge")
        grid = np.apply_along_axis(lambda v: np.convolve(v, k, mode="valid"), axis, padded)
    return grid


_NECK_TARGET_GRID = _smoothed_neck_target_grid()


def sample_neck_target_r(theta_deg: np.ndarray, z_cm: np.ndarray) -> np.ndarray:
    """Target neck radius: bilinear lookup in the blurred copy of NECK_TARGET_R_CM (angle wraps, height clamps)."""
    g = _NECK_TARGET_GRID
    fa = theta_deg % 360.0
    a0 = np.floor(fa).astype(np.int64) % 360
    a1 = (a0 + 1) % 360
    ta = fa - np.floor(fa)
    fz = np.clip((z_cm - NECK_TARGET_Z0_CM) / 0.1, 0.0, g.shape[0] - 1.0)
    z0 = np.floor(fz).astype(np.int64)
    z1 = np.minimum(z0 + 1, g.shape[0] - 1)
    tz = fz - z0
    return (g[z0, a0] * (1 - ta) + g[z0, a1] * ta) * (1 - tz) + (g[z1, a0] * (1 - ta) + g[z1, a1] * ta) * tz


def sample_neck_kit_cap_r(theta_deg: np.ndarray, z_cm: np.ndarray) -> np.ndarray:
    """Nearest-bin lookup in NECK_KIT_CAP_R_CM (30-degree bins centred on the sectors, 1 cm rows)."""
    n_sect = NECK_KIT_CAP_R_CM.shape[1]
    width = 360.0 / n_sect
    b = np.floor(((theta_deg + width / 2.0) % 360.0) / width).astype(np.int64) % n_sect
    row = np.floor(z_cm - (NECK_TARGET_Z0_CM - 0.5)).astype(np.int64)
    inside = (row >= 0) & (row < NECK_KIT_CAP_R_CM.shape[0])
    cap = np.full(theta_deg.shape, 99.0)
    cap[inside] = NECK_KIT_CAP_R_CM[row[inside], b[inside]]
    return cap


def _welded_vertex_normals(pos_g: np.ndarray, tris: np.ndarray) -> np.ndarray:
    """Area-weighted normals, welded by position so UV seams stay smooth."""
    keys = np.round(pos_g / 1e-5).astype(np.int64)
    _, group = np.unique(keys, axis=0, return_inverse=True)
    group = group.reshape(-1)
    fn = np.cross(pos_g[tris[:, 1]] - pos_g[tris[:, 0]], pos_g[tris[:, 2]] - pos_g[tris[:, 0]])
    acc = np.zeros((int(group.max()) + 1, 3), dtype=np.float64)
    for k in range(3):
        np.add.at(acc, group[tris[:, k]], fn)
    out = acc[group]
    norms = np.linalg.norm(out, axis=1, keepdims=True)
    return out / np.maximum(norms, 1e-12)


def _rim_height_by_angle(pos_ue: np.ndarray, tris: np.ndarray, top_v: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Height (cm) of the mesh's open bottom boundary per 1-degree bin around the neck axis, plus a mask of the
    vertices on that boundary.

    Vertices are welded by position first, so UV-seam duplicates do not count as boundary. Boundary edges with
    both ends below the stretch top are rasterised by angle; each bin keeps the lowest crossing. Bins the
    boundary never crosses are filled by circular interpolation; with no boundary at all, nothing is stretched.
    """
    keys = np.round(pos_ue / 1e-4).astype(np.int64)
    _, weld = np.unique(keys, axis=0, return_inverse=True)
    weld = weld.reshape(-1)
    rep = np.zeros(int(weld.max()) + 1, dtype=np.int64)
    rep[weld] = np.arange(len(weld))
    t = weld[tris]
    edges = np.sort(np.concatenate([t[:, [0, 1]], t[:, [1, 2]], t[:, [2, 0]]]), axis=1)
    uniq, counts = np.unique(edges, axis=0, return_counts=True)
    boundary = uniq[counts == 1]
    rim = np.full(360, np.inf)
    on_rim = np.zeros(len(rep), dtype=bool)
    theta, _, _ = _neck_angle_deg(pos_ue)
    for a_w, b_w in boundary:
        a, b = rep[a_w], rep[b_w]
        if pos_ue[a, 2] >= top_v[a] or pos_ue[b, 2] >= top_v[b]:
            continue
        on_rim[a_w] = True
        on_rim[b_w] = True
        ta, tb = theta[a], theta[b]
        d = (tb - ta + 180.0) % 360.0 - 180.0  # shortest signed arc
        steps = max(2, int(math.ceil(abs(d))) * 2 + 1)
        f = np.linspace(0.0, 1.0, steps)
        bins = np.floor(ta + d * f).astype(np.int64) % 360
        zz = pos_ue[a, 2] + (pos_ue[b, 2] - pos_ue[a, 2]) * f
        np.minimum.at(rim, bins, zz)
    have = np.isfinite(rim)
    if not np.any(have):
        return np.full(360, np.inf), on_rim[weld]
    idx = np.arange(360)
    known = idx[have]
    return np.interp(idx, np.concatenate([known - 360, known, known + 360]), np.tile(rim[have], 3)), on_rim[weld]


def _mesh_shell_labels(pos_ue: np.ndarray, tris: np.ndarray) -> np.ndarray:
    """Connected-shell label per vertex (vertices welded by position, so UV seams do not split a shell)."""
    keys = np.round(pos_ue / 1e-4).astype(np.int64)
    _, weld = np.unique(keys, axis=0, return_inverse=True)
    weld = weld.reshape(-1)
    parent = np.arange(int(weld.max()) + 1)

    def find(x: int) -> int:
        root = x
        while parent[root] != root:
            root = parent[root]
        while parent[x] != root:
            parent[x], x = root, parent[x]
        return root

    for a, b, c in weld[tris]:
        for u, v in ((a, b), (b, c)):
            ru, rv = find(int(u)), find(int(v))
            if ru != rv:
                parent[ru] = rv
    roots = np.array([find(i) for i in range(len(parent))])
    return roots[weld]


def _main_shell_ray_radius(p: np.ndarray, main_tris: np.ndarray, z: np.ndarray, d: np.ndarray) -> np.ndarray:
    """Outermost hit radius of horizontal rays from the neck axis (at heights z, unit directions d) against the main
    shell triangles main_tris of mesh p; -inf where a ray misses."""
    ax, ay = NECK_AXIS_UE_CM
    tz = p[main_tris, 2]
    band = (tz.max(axis=1) >= z.min()) & (tz.min(axis=1) <= z.max())
    main_tris = main_tris[band]
    out = np.full(z.shape, -np.inf)
    if main_tris.size == 0:
        return out
    a = p[main_tris[:, 0]]
    e1 = p[main_tris[:, 1]] - a
    e2 = p[main_tris[:, 2]] - a
    for start in range(0, z.size, 64):
        sl = slice(start, start + 64)
        dd = d[sl]
        o = np.stack([np.full(dd.shape[0], ax), np.full(dd.shape[0], ay), z[sl]], axis=1)
        # Moller-Trumbore, rays x triangles.
        pvec = np.cross(dd[:, None, :], e2[None, :, :])
        det = np.einsum("mk,nmk->nm", e1, pvec)
        safe = np.abs(det) > 1e-9
        inv = np.where(safe, 1.0 / np.where(safe, det, 1.0), 0.0)
        tvec = o[:, None, :] - a[None, :, :]
        u = np.einsum("nmk,nmk->nm", tvec, pvec) * inv
        qvec = np.cross(tvec, e1[None, :, :])
        v = np.einsum("nk,nmk->nm", dd, qvec) * inv
        t = np.einsum("mk,nmk->nm", e2, qvec) * inv
        hit = safe & (u >= 0.0) & (v >= 0.0) & (u + v <= 1.0) & (t > 0.0)
        out[sl] = np.where(hit, t, -np.inf).max(axis=1)
    return out


def _shell_layer_depth(
    p: np.ndarray, tris: np.ndarray, labels: np.ndarray, band: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """Depth (cm, >= 0) of each band vertex under the outermost surface of the OTHER shells along its own radial
    ray from the neck axis at its height; 0 where no other shell lies outside it within SHELL_LAYER_MAX_CM.

    The PES neck is several overlapping shells (head band, lower neck, trapezius skirt). The conform moves the
    outer surface and keeps each inner layer at this depth (capped at SHELL_TUCK_CM), so shells never coincide
    (z-fighting) or swap order (hard polygonal lines where one dives through another). Skirt shells (secondary
    shells whose neck-band vertices sit mostly more than SHELL_SKIRT_OFFSET_CM outside the main shell: the coarse
    flare that PES hides under the shirt) always go under the main shell, SHELL_SKIRT_TUCK_CM deep (the main
    shell's coarse back flap sags more than SHELL_TUCK_CM between its vertices), and do not count as an outer layer
    for other shells. Returns (depth, cap): cap is the depth each vertex keeps where the conform holds fully.
    """
    depth = np.zeros(len(p))
    cap = np.full(len(p), SHELL_TUCK_CM)
    idx = np.nonzero(band)[0]
    if idx.size == 0:
        return depth, cap
    ax, ay = NECK_AXIS_UE_CM
    dx = p[idx, 0] - ax
    dy = p[idx, 1] - ay
    r = np.hypot(dx, dy)
    d = np.zeros((idx.size, 3))
    ok = r > 1e-6
    d[ok, 0] = dx[ok] / r[ok]
    d[ok, 1] = dy[ok] / r[ok]
    ids, counts = np.unique(labels, return_counts=True)
    main = ids[np.argmax(counts)]
    tri_lab = labels[tris[:, 0]]
    single = np.all(labels[tris] == tri_lab[:, None], axis=1)
    main_tris = tris[single & (tri_lab == main)]
    main_hit = _main_shell_ray_radius(p, main_tris, p[idx, 2], d)
    skirts = []
    for sid in np.unique(labels[idx]):
        if sid == main:
            continue
        m = (labels[idx] == sid) & (p[idx, 2] < SHELL_SKIRT_MAX_Z_CM) & np.isfinite(main_hit)
        if np.count_nonzero(m) >= 8 and np.median(r[m] - main_hit[m]) > SHELL_SKIRT_OFFSET_CM:
            skirts.append(sid)
    skirt_tri = np.isin(tri_lab, skirts) & single
    out = np.full(idx.size, -np.inf)
    for sid in np.unique(labels[idx]):
        own = labels[idx] == sid
        other = main_tris if sid in skirts else tris[~(single & (tri_lab == sid)) & ~skirt_tri]
        if other.size:
            out[own] = _main_shell_ray_radius(p, other, p[idx[own], 2], d[own])
    gap = out - r
    dep = np.where(ok & np.isfinite(gap) & (gap > 0.0) & (gap < SHELL_LAYER_MAX_CM), gap, 0.0)
    is_skirt = np.isin(labels[idx], skirts) & ok & np.isfinite(main_hit)
    depth[idx] = np.where(is_skirt, np.maximum(dep, SHELL_SKIRT_TUCK_CM), dep)
    cap[idx[is_skirt]] = SHELL_SKIRT_TUCK_CM
    return depth, cap


def weld_neck_cracks(pos_g: np.ndarray, uv: np.ndarray, tris: np.ndarray) -> np.ndarray:
    """Close hairline cracks in the neck: some PES faces (e.g. 14124634, a 0.19 cm crack across the lower throat)
    have two unwelded open-edge chains with identical UVs a fraction of a centimetre apart. Unwelded, they get
    separate normals and show a thin line with a tone change. Open-edge vertices in the neck band
    (NECK_CRACK_Z_CM, more than NECK_CRACK_MIN_R_CM from the neck axis) that share a UV and lie within
    NECK_CRACK_MAX_CM of each other are snapped to their common centroid."""
    p = gltf_to_ue_cm(pos_g)
    keys = np.round(p / 1e-4).astype(np.int64)
    _, weld = np.unique(keys, axis=0, return_inverse=True)
    weld = weld.reshape(-1)
    e = np.concatenate([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]])
    we = np.sort(weld[e], axis=1)
    u_e, inv, cnt = np.unique(we, axis=0, return_inverse=True, return_counts=True)
    open_v = np.unique(e[cnt[inv.reshape(-1)] == 1])
    r = np.hypot(p[open_v, 0] - NECK_AXIS_UE_CM[0], p[open_v, 1] - NECK_AXIS_UE_CM[1])
    open_v = open_v[(p[open_v, 2] > NECK_CRACK_Z_CM[0]) & (p[open_v, 2] < NECK_CRACK_Z_CM[1]) & (r > NECK_CRACK_MIN_R_CM)]
    if open_v.size < 2:
        return pos_g
    d = np.linalg.norm(p[open_v][:, None, :] - p[open_v][None, :, :], axis=2)
    du = np.abs(uv[open_v][:, None, :] - uv[open_v][None, :, :]).max(axis=2)
    pairs = np.argwhere(np.triu((d > 0.0) & (d < NECK_CRACK_MAX_CM) & (du < 1e-4), k=1))
    if pairs.size == 0:
        return pos_g
    parent = np.arange(open_v.size)

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in pairs:
        ra, rb = find(int(a)), find(int(b))
        if ra != rb:
            parent[ra] = rb
    roots = np.array([find(i) for i in range(open_v.size)])
    out = p.copy()
    for root in np.unique(roots[np.unique(pairs)]):
        members = open_v[roots == root]
        out[members] = p[members].mean(axis=0)
    return ue_cm_to_gltf(out)


def _neck_collar_top_z() -> np.ndarray:
    """Per-sector top of the highest male jersey collar (top of the highest NECK_KIT_CAP_R_CM row with a jersey)."""
    out = np.full(NECK_KIT_CAP_R_CM.shape[1], 150.0)
    for s in range(NECK_KIT_CAP_R_CM.shape[1]):
        rows = np.nonzero(NECK_KIT_CAP_R_CM[:, s] < 98.0)[0]
        if rows.size:
            out[s] = NECK_TARGET_Z0_CM + 0.5 + float(rows.max())
    return out


def _neck_jaw_anchor(p: np.ndarray, main_tris: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Per angle (every NECK_ANCHOR_STEP_DEG from the front): the anchor height just under the PES jaw and the
    main-shell radius there. The jaw underside is where the outermost radius rises by more than NECK_JAW_JUMP_CM
    within 1 cm; the anchor starts 1 cm below that (at most NECK_ANCHOR_MAX_Z_CM) and walks down while it is still
    more than NECK_ANCHOR_OVER_CM outside the target (so it never sits on the jaw)."""
    angs = np.arange(0.0, 360.0, NECK_ANCHOR_STEP_DEG)
    zs = np.arange(153.0, 166.01, 0.25)
    z_top = np.full(angs.size, NECK_ANCHOR_MAX_Z_CM)
    for i, a in enumerate(angs):
        d = np.tile([math.sin(math.radians(a)), math.cos(math.radians(a)), 0.0], (zs.size, 1))
        r = _main_shell_ray_radius(p, main_tris, zs, d)
        zt = NECK_ANCHOR_MAX_Z_CM
        for k in range(4, zs.size):
            if zs[k] > NECK_ANCHOR_MAX_Z_CM + 1.0:
                break
            if np.isfinite(r[k]) and np.all(np.isfinite(r[k - 4 : k])) and r[k] - r[k - 4 : k].min() > NECK_JAW_JUMP_CM:
                zt = min(NECK_ANCHOR_MAX_Z_CM, float(zs[k]) - 1.0)
                break
        rt = sample_neck_target_r(np.full(zs.size, a), zs)
        k = int(np.searchsorted(zs, zt, side="right")) - 1
        while k > 4 and (not np.isfinite(r[k]) or r[k] > rt[k] + NECK_ANCHOR_OVER_CM):
            k -= 1
        z_top[i] = zs[k]
    # Light circular smoothing; never raise an anchor (higher could land on the jaw).
    z_top = np.minimum(np.array([np.mean(np.take(z_top, (i - 1, i, i + 1), mode="wrap")) for i in range(angs.size)]), z_top)
    r_anc = np.zeros(angs.size)
    for i, a in enumerate(angs):
        d = np.array([[math.sin(math.radians(a)), math.cos(math.radians(a)), 0.0]])
        rr = _main_shell_ray_radius(p, main_tris, np.array([z_top[i]]), d)[0]
        rt = float(sample_neck_target_r(np.array([a]), np.array([z_top[i]]))[0])
        r_anc[i] = np.clip(rr if np.isfinite(rr) else rt, rt - NECK_ANCHOR_UNDER_CM, rt + NECK_ANCHOR_OVER_CM)
    return z_top, r_anc


def _neck_waist_anchor(p: np.ndarray, tris: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Per angle (every NECK_ANCHOR_STEP_DEG): height and radius of the narrowest point of the PES neck between
    NECK_WAIST_Z_CM, measured on the outermost surface of all shells. Above it the neck widens into the skull;
    below it the PES template flares into the trapezius skirt, which the conform replaces. Radii are lightly
    smoothed around the neck."""
    angs = np.arange(0.0, 360.0, NECK_ANCHOR_STEP_DEG)
    zs = np.arange(NECK_WAIST_Z_CM[0], NECK_WAIST_Z_CM[1] + 0.01, 0.25)
    z_w = np.full(angs.size, NECK_WAIST_Z_CM[1])
    r_w = np.full(angs.size, np.nan)
    for i, a in enumerate(angs):
        d = np.tile([math.sin(math.radians(a)), math.cos(math.radians(a)), 0.0], (zs.size, 1))
        r = _main_shell_ray_radius(p, tris, zs, d)
        ok = np.isfinite(r)
        if np.any(ok):
            k = int(np.argmin(np.where(ok, r, np.inf)))
            z_w[i], r_w[i] = zs[k], r[k]
    if np.all(np.isnan(r_w)):
        return z_w, sample_neck_target_r(angs, z_w)
    idx = np.arange(angs.size)
    have = ~np.isnan(r_w)
    r_w = np.interp(idx, np.concatenate([idx[have] - angs.size, idx[have], idx[have] + angs.size]), np.tile(r_w[have], 3))
    r_w = np.array([np.mean(np.take(r_w, (i - 1, i, i + 1), mode="wrap")) for i in range(angs.size)])
    z_w = np.array([np.mean(np.take(z_w, (i - 1, i, i + 1), mode="wrap")) for i in range(angs.size)])
    return z_w, r_w


def _blur_neck_normals(n_g: np.ndarray, p: np.ndarray, eligible: np.ndarray) -> np.ndarray:
    """Gaussian-blur glTF normals n_g across shells in the neck band (by 3D distance in UE cm, sigma
    NECK_NORMAL_BLUR_CM, below NECK_NORMAL_BLUR_MAX_Z_CM, eligible vertices only; neighbours facing more than
    60 degrees away are ignored). The PES neck is several shells that meet at shallow folds; welded normals stop at
    each shell's edge, so the junctions lit as hard polygonal lines."""
    band = np.nonzero(eligible & (p[:, 2] < NECK_NORMAL_BLUR_MAX_Z_CM))[0]
    if band.size < 2:
        return n_g
    pts = p[band]
    nb = n_g[band]
    out = n_g.copy()
    for start in range(0, band.size, 256):
        sl = slice(start, start + 256)
        d2 = np.sum((pts[sl][:, None, :] - pts[None, :, :]) ** 2, axis=2)
        w = np.exp(-0.5 * d2 / NECK_NORMAL_BLUR_CM ** 2) * (d2 < (3.0 * NECK_NORMAL_BLUR_CM) ** 2)
        w = w * (nb[sl] @ nb.T > 0.5)
        acc = w @ nb
        out[band[sl]] = acc / np.maximum(np.linalg.norm(acc, axis=1, keepdims=True), 1e-12)
    return out


def reshape_neck(pos_g: np.ndarray, nrm_g: np.ndarray, tris: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Seat the PES neck inside the MetaHuman jersey collar.

    1. Stretch the geometry below the per-angle stretch top down so the open rim reaches RIM_TARGET_Z_CM at every
       angle. The stretch eases in (f(u) = u * (1 + (k - 1) * u^2)), so geometry just below the top barely moves.
    1b. At the back, pull the main head shell's own bottom edge under the collar (MAIN_EDGE_Z_CM).
    2. Conform the neck radius towards NECK_TARGET_R_CM, then cap it inside every male jersey (NECK_KIT_CAP_R_CM).
       Chin vertices are left alone. Front half: the throat is held at the PES radius just under the jaw
       (_neck_jaw_anchor) and eased to the target by 1 cm under the highest collar, so it never sticks out in front
       of the under-chin. Back half: the same, held at the PES neck's narrowest radius (_neck_waist_anchor). This
       removes the trapezius flare that stuck out of the collar and fills the front of the collar that the raw
       template leaves open.
    3. The conform moves the outer surface; inner shell layers keep their PES depth under it, capped at
       SHELL_TUCK_CM (_shell_layer_depth). Moving every shell to the same radius had made them coincide
       (z-fighting on the nape); tucking every secondary shell under the main one made them swap order (a hard
       line under the ear).
    4. Recompute smooth normals over the reshaped neck and wherever vertices moved, from the reshaped geometry
       without the layer offsets (so layers that cross shade as one surface).
    """
    p = gltf_to_ue_cm(pos_g)
    theta, _, _ = _neck_angle_deg(p)
    z = p[:, 2].copy()
    top_v = _sector_lerp(RIM_STRETCH_TOP_Z_CM, theta)

    # 1. Rim stretch. The rim height at each angle comes from the open bottom boundary of the mesh, so every
    #    boundary vertex lands on RIM_TARGET_Z_CM (boundary vertices use their own height, so a rim that folds
    #    back at one angle still lands everywhere).
    rim_curve, on_rim = _rim_height_by_angle(p, tris, top_v)
    rim_v = np.minimum(rim_curve[np.floor(theta).astype(np.int64) % 360], top_v)
    rim_v = np.where(on_rim, z, rim_v)
    span = top_v - rim_v
    k_stretch = np.where(span > 0.05, (top_v - RIM_TARGET_Z_CM) / np.maximum(span, 0.05), 1.0)
    k_stretch = np.maximum(k_stretch, 1.0)
    low = z < top_v
    u = np.clip((top_v[low] - z[low]) / np.maximum(span[low], 0.05), 0.0, None)
    z[low] = top_v[low] - (top_v[low] - z[low]) * (1.0 + (k_stretch[low] - 1.0) * np.minimum(u, 1.0) ** 2)
    z = np.maximum(z, RIM_TARGET_Z_CM)
    p[:, 2] = z

    # 1b. Main-shell nape edge. At the back the main head shell ends at z 152-155, right at the jersey collar top;
    #     in PES the skirt shell covers that edge, but step 2b tucks the skirt inside the main shell, so pull the
    #     main shell's own back edge down to MAIN_EDGE_Z_CM (under the lowest male back collar) with the same eased
    #     stretch, from MAIN_EDGE_STRETCH_CM above the edge. Only main-shell vertices in the back window move.
    labels = _mesh_shell_labels(p, tris)
    shell_ids, shell_counts = np.unique(labels, return_counts=True)
    is_main = labels == shell_ids[np.argmax(shell_counts)]
    # Only boundary edges below MAIN_EDGE_MAX_Z_CM count, so ear and other side-of-head openings never move.
    main_rim, main_on_rim = _rim_height_by_angle(
        p, tris[np.all(is_main[tris], axis=1)], np.full(len(p), MAIN_EDGE_MAX_Z_CM)
    )
    edge = main_rim[np.floor(theta).astype(np.int64) % 360]
    edge = np.where(np.isfinite(edge), edge, MAIN_EDGE_MAX_Z_CM + 1.0)  # no main-shell edge: leave alone
    back_w = _smoothstep((theta - MAIN_EDGE_BACK_DEG[0]) / 20.0) * _smoothstep((MAIN_EDGE_BACK_DEG[1] - theta) / 20.0)
    edge_v = np.where(main_on_rim, z, edge)
    goal = edge_v - back_w * np.clip(edge_v - MAIN_EDGE_Z_CM, 0.0, None)
    top2 = edge_v + MAIN_EDGE_STRETCH_CM
    span2 = top2 - edge_v
    k2 = np.where(span2 > 0.05, (top2 - goal) / np.maximum(span2, 0.05), 1.0)
    sel2 = is_main & (edge_v < MAIN_EDGE_MAX_Z_CM) & (back_w > 0.0) & (z < top2) & (k2 > 1.0)
    u2 = np.clip((top2[sel2] - z[sel2]) / np.maximum(span2[sel2], 0.05), 0.0, 1.0)
    z[sel2] = top2[sel2] - (top2[sel2] - z[sel2]) * (1.0 + (k2[sel2] - 1.0) * u2 ** 2)
    z = np.maximum(z, RIM_TARGET_Z_CM)
    p[:, 2] = z

    # 2. Radial conform around the neck axis, then the hard jersey cap.
    theta, dx, dy = _neck_angle_deg(p)
    r = np.hypot(dx, dy)
    # The conform moves the outer surface (r_out); each inner shell layer keeps its depth under it, capped at
    # SHELL_TUCK_CM where the conform holds fully (see _shell_layer_depth).
    depth, depth_cap = _shell_layer_depth(p, tris, labels, z < NECK_WAIST_Z_CM[1] + 1.0)
    r_out = r + depth
    r_target = sample_neck_target_r(theta, z)
    chin = _smoothstep((p[:, 1] - CHIN_EXCLUDE_Y_CM[0]) / (CHIN_EXCLUDE_Y_CM[1] - CHIN_EXCLUDE_Y_CM[0]))
    eligible = np.where(z < 155.0, 1.0, 1.0 - chin)
    # Front: anchor radius held under the jaw, eased to the target by 1 cm under the highest collar.
    anc_z, anc_r = _neck_jaw_anchor(p, tris[np.all(is_main[tris], axis=1)])
    z_top = _sector_lerp(anc_z, theta)
    r_anc = _sector_lerp(anc_r, theta)
    z_bot = np.minimum(_sector_lerp(_neck_collar_top_z(), theta) - 1.0, z_top - 2.5)
    w_front = _smoothstep((z_top - z) / np.maximum(z_top - z_bot, 0.5))
    # Raw PES at the anchor height, fully anchored NECK_ANCHOR_BLEND_CM below it (no step at the anchor line).
    hold = eligible * _smoothstep((z_top - z) / NECK_ANCHOR_BLEND_CM)
    r_front = r_out + hold * (r_anc + w_front * (r_target - r_anc) - r_out)
    # Back and sides: hold the PES neck's narrowest radius (its waist) below the waist and ease to the target by
    # 1 cm under the highest collar. The outer surface is the same function of angle and height there, so the
    # trapezius skirt and the shell edges under the ear leave no flare or ledge.
    wz, wr = _neck_waist_anchor(p, tris)
    zb_top = _sector_lerp(wz, theta)
    rb_anc = _sector_lerp(wr, theta)
    zb_bot = np.minimum(_sector_lerp(_neck_collar_top_z(), theta) - 1.0, zb_top - 2.5)
    w_back = _smoothstep((zb_top - z) / np.maximum(zb_top - zb_bot, 0.5))
    hold_b = eligible * _smoothstep((zb_top - z) / NECK_ANCHOR_BLEND_CM)
    r_back = r_out + hold_b * (rb_anc + w_back * (r_target - rb_anc) - r_out)
    off_front = np.abs((theta + 180.0) % 360.0 - 180.0)
    f = 1.0 - _smoothstep((off_front - NECK_FRONT_DEG[0]) / (NECK_FRONT_DEG[1] - NECK_FRONT_DEG[0]))
    r_env = np.minimum(f * r_front + (1.0 - f) * r_back, sample_neck_kit_cap_r(theta, z))
    held = f * hold + (1.0 - f) * hold_b
    r_new = r_env - (depth * (1.0 - held) + held * np.minimum(depth, depth_cap))
    scale = np.where(r > 1e-6, r_new / np.maximum(r, 1e-6), 1.0)
    # Shading geometry: thin inner layers (up to SHELL_SHADE_LAYER_CM deep) on the shared outer surface. Lit from
    # their own offset faces, the triangles where one layer crosses another (and the hold ramp, where an inner
    # layer is drawn out to the surface) tilted by 5-10 degrees and showed the shell outline as a bright patch.
    r_shade = r_env - np.where(depth <= SHELL_SHADE_LAYER_CM, 0.0, depth * (1.0 - held))
    scale_shade = np.where(r > 1e-6, r_shade / np.maximum(r, 1e-6), 1.0)
    p_shade = p.copy()
    p_shade[:, 0] = NECK_AXIS_UE_CM[0] + dx * scale_shade
    p_shade[:, 1] = NECK_AXIS_UE_CM[1] + dy * scale_shade
    p[:, 0] = NECK_AXIS_UE_CM[0] + dx * scale
    p[:, 1] = NECK_AXIS_UE_CM[1] + dy * scale

    # 4. Normals: smooth welded normals over the whole reshaped neck (by height), and wherever a vertex moved
    #    (0.5 cm = fully recomputed). Blending by movement alone left hard light patches where it ramped.
    new_pos_g = ue_cm_to_gltf(p)
    moved_cm = np.linalg.norm(gltf_to_ue_cm(new_pos_g) - gltf_to_ue_cm(pos_g), axis=1)
    by_z = 1.0 - _smoothstep((p[:, 2] - NECK_NORMAL_Z_CM[0]) / (NECK_NORMAL_Z_CM[1] - NECK_NORMAL_Z_CM[0]))
    by_z = by_z * eligible  # the chin and lips keep their PES normals
    # Wherever the conform holds, the PES normals belong to the replaced shape (the skirt's flare): never mix them in.
    t = np.maximum(np.maximum(np.clip(moved_cm / 0.5, 0.0, 1.0), by_z), held)[:, None]
    n_new = _blur_neck_normals(_welded_vertex_normals(ue_cm_to_gltf(p_shade), tris), p_shade, eligible > 0.0)
    nrm = nrm_g * (1.0 - t) + n_new * t
    nrm /= np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-12)
    return new_pos_g, nrm


def compute_skin(pos_g: np.ndarray, head_only: bool) -> tuple[np.ndarray, np.ndarray]:
    """JOINTS_0 (uint8, indices into SKIN_BONES) and WEIGHTS_0 (float32, sum 1), sorted by weight."""
    n = pos_g.shape[0]
    n_bones = len(SKIN_BONES)
    head = np.zeros(n_bones)
    head[HEAD_JOINT] = 1.0
    if head_only:
        w = np.tile(head, (n, 1))
    else:
        # Bilinear lookup of the body's own neck weights (angle wraps, height clamps), then head-only on top
        # and on the chin.
        p = gltf_to_ue_cm(pos_g)
        theta, _, _ = _neck_angle_deg(p)
        z = p[:, 2]
        z0_cm, table = _neck_skin_table()
        n_rows, n_sect = table.shape[:2]
        fa = (theta % 360.0) / (360.0 / n_sect)
        a0 = np.floor(fa).astype(np.int64) % n_sect
        a1 = (a0 + 1) % n_sect
        ta = (fa - np.floor(fa))[:, None]
        fz = np.clip(z - z0_cm, 0.0, n_rows - 1.0)
        z0 = np.floor(fz).astype(np.int64)
        z1 = np.minimum(z0 + 1, n_rows - 1)
        tz = (fz - z0)[:, None]
        w = (table[z0, a0] * (1 - ta) + table[z0, a1] * ta) * (1 - tz) + (
            table[z1, a0] * (1 - ta) + table[z1, a1] * ta
        ) * tz
        lo, hi = NECK_SKIN_HEAD_ONLY_Z_CM
        top = _smoothstep((z - lo) / (hi - lo))
        chin = _smoothstep((p[:, 1] - CHIN_WEIGHT_Y_CM[0]) / (CHIN_WEIGHT_Y_CM[1] - CHIN_WEIGHT_Y_CM[0]))
        chin = np.where(z >= 154.0, chin, 0.0)
        to_head = np.maximum(top, chin)[:, None]
        w = w * (1.0 - to_head) + head * to_head
        # glTF JOINTS_0 holds 4 influences: keep the 4 largest.
        drop = np.argsort(w, axis=1, kind="stable")[:, : n_bones - 4]
        np.put_along_axis(w, drop, 0.0, axis=1)
    w /= w.sum(axis=1, keepdims=True)
    order = np.argsort(-w, axis=1, kind="stable")[:, :4]
    joints = order.astype(np.uint8)
    weights = np.take_along_axis(w, order, axis=1).astype(np.float32)
    weights[:, 0] += np.float32(1.0) - weights.sum(axis=1)
    return joints, weights


def _quat_to_mat(q: tuple[float, float, float, float]) -> np.ndarray:
    x, y, z, w = q
    n = math.sqrt(x * x + y * y + z * z + w * w)
    x, y, z, w = x / n, y / n, z / n, w / n
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
        ],
        dtype=np.float64,
    )


def _mat_to_quat(m: np.ndarray) -> list[float]:
    tr = m[0, 0] + m[1, 1] + m[2, 2]
    if tr > 0.0:
        s = math.sqrt(tr + 1.0) * 2.0
        q = [(m[2, 1] - m[1, 2]) / s, (m[0, 2] - m[2, 0]) / s, (m[1, 0] - m[0, 1]) / s, 0.25 * s]
    elif m[0, 0] > m[1, 1] and m[0, 0] > m[2, 2]:
        s = math.sqrt(1.0 + m[0, 0] - m[1, 1] - m[2, 2]) * 2.0
        q = [0.25 * s, (m[0, 1] + m[1, 0]) / s, (m[0, 2] + m[2, 0]) / s, (m[2, 1] - m[1, 2]) / s]
    elif m[1, 1] > m[2, 2]:
        s = math.sqrt(1.0 + m[1, 1] - m[0, 0] - m[2, 2]) * 2.0
        q = [(m[0, 1] + m[1, 0]) / s, 0.25 * s, (m[1, 2] + m[2, 1]) / s, (m[0, 2] - m[2, 0]) / s]
    else:
        s = math.sqrt(1.0 + m[2, 2] - m[0, 0] - m[1, 1]) * 2.0
        q = [(m[0, 2] + m[2, 0]) / s, (m[1, 2] + m[2, 1]) / s, 0.25 * s, (m[1, 0] - m[0, 1]) / s]
    n = math.sqrt(sum(v * v for v in q))
    return [v / n for v in q]


def skin_bind_matrices() -> list[np.ndarray]:
    """Global bind matrices (4x4, column-vector, glTF axes, metres) of SKIN_BONES."""
    swap = np.array([[1.0, 0.0, 0.0], [0.0, 0.0, 1.0], [0.0, 1.0, 0.0]])  # UE (X, Y, Z) <-> glTF (x, z, y)
    out = []
    for _, pos_cm, rot in SKIN_BONES:
        g = np.eye(4)
        g[:3, :3] = swap @ _quat_to_mat(rot) @ swap
        g[:3, 3] = swap @ (np.asarray(pos_cm, dtype=np.float64) / 100.0)
        out.append(g)
    return out


def build_hair_rgba_png(hcol_bytes: bytes, halp_bytes: bytes) -> bytes:
    col_img = Image.open(io.BytesIO(hcol_bytes)).convert("RGB")
    alp_img = Image.open(io.BytesIO(halp_bytes)).convert("L")
    if alp_img.size != col_img.size:
        alp_img = alp_img.resize(col_img.size, Image.Resampling.BILINEAR)

    rgb = np.array(col_img, dtype=np.uint8)
    alpha = np.array(alp_img, dtype=np.uint8)
    valid = alpha > 24
    if not np.any(valid):
        valid = alpha > 0
    if np.any(valid) and not np.all(valid):
        out_rgb = rgb.copy()
        filled = valid.copy()
        h, w = alpha.shape
        # Dilate valid hair RGB into transparent pixels so mipmapping never bleeds white background strips
        for _ in range(8):
            if np.all(filled):
                break
            next_filled = filled.copy()
            pad_rgb = np.pad(out_rgb, ((1, 1), (1, 1), (0, 0)), mode="edge")
            pad_ok = np.pad(filled, ((1, 1), (1, 1)), mode="constant", constant_values=False)
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    if dy == 0 and dx == 0:
                        continue
                    nb_ok = pad_ok[1 + dy : 1 + dy + h, 1 + dx : 1 + dx + w]
                    take = (~next_filled) & nb_ok
                    if np.any(take):
                        out_rgb[take] = pad_rgb[1 + dy : 1 + dy + h, 1 + dx : 1 + dx + w][take]
                        next_filled[take] = True
            filled = next_filled
        if not np.all(filled):
            out_rgb[~filled] = np.median(rgb[valid], axis=0).astype(np.uint8)
        rgb = out_rgb

    out = io.BytesIO()
    Image.fromarray(np.dstack([rgb, alpha]), mode="RGBA").save(out, format="PNG")
    return out.getvalue()


def _uv_islands(tris: np.ndarray, n_verts: int) -> np.ndarray:
    """UV island label per vertex: vertices joined by triangles (UV seams split islands, unlike _mesh_shell_labels)."""
    parent = np.arange(n_verts)

    def find(x: int) -> int:
        root = x
        while parent[root] != root:
            root = parent[root]
        while parent[x] != root:
            parent[x], x = root, parent[x]
        return root

    for a, b, c in tris:
        for u, v in ((a, b), (b, c)):
            ru, rv = find(int(u)), find(int(v))
            if ru != rv:
                parent[ru] = rv
    return np.array([find(i) for i in range(n_verts)])


def _raster_uv_mask(uvpx: np.ndarray, tris: np.ndarray, box: tuple[int, int, int, int]) -> np.ndarray:
    """Texels of box (x0, y0, x1, y1 inclusive) covered by any of tris, in UV pixel space (about 1 px dilated)."""
    x0, y0, x1, y1 = box
    mask = np.zeros((y1 - y0 + 1, x1 - x0 + 1), dtype=bool)
    if tris.size == 0:
        return mask
    q = uvpx[tris]
    lo = np.floor(q.min(axis=1)).astype(int)
    hi = np.ceil(q.max(axis=1)).astype(int)
    keep = (hi[:, 0] >= x0) & (lo[:, 0] <= x1) & (hi[:, 1] >= y0) & (lo[:, 1] <= y1)
    for tq, tl, th in zip(q[keep], lo[keep], hi[keep]):
        ax0, ay0, ax1, ay1 = max(tl[0], x0), max(tl[1], y0), min(th[0], x1), min(th[1], y1)
        (ax, ay), (bx, by), (cx, cy) = tq
        det = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
        if abs(det) < 1e-12:
            continue
        gx, gy = np.meshgrid(np.arange(ax0, ax1 + 1) + 0.5, np.arange(ay0, ay1 + 1) + 0.5)
        w0 = ((by - cy) * (gx - cx) + (cx - bx) * (gy - cy)) / det
        w1 = ((cy - ay) * (gx - cx) + (ax - cx) * (gy - cy)) / det
        mask[ay0 - y0 : ay1 - y0 + 1, ax0 - x0 : ax1 - x0 + 1] |= (w0 >= -0.02) & (w1 >= -0.02) & (w0 + w1 <= 1.02)
    return mask


def feather_neck_texture_seams(jpeg: bytes, pos_g: np.ndarray, uv: np.ndarray, tris: np.ndarray) -> bytes:
    """Face texture with the skin-tone step across each neck UV seam feathered out; the input bytes when none.

    PES paints the two sides of a UV seam separately, so the tone can jump across it (the back-of-neck seam of
    14060325 steps 5-17 of 255 and showed as a pale hard-edged patch). For each seam edge below NECK_SEAM_TOP_Z_CM
    the step along the edge is sampled NECK_SEAM_INSET_PX inside each side, and each side moves half-way to the
    other, fading out over NECK_SEAM_FEATHER_CM of surface. Steps over NECK_SEAM_MAX_STEP are real colour edges.
    """
    img = Image.open(io.BytesIO(jpeg)).convert("RGB")
    tex = np.asarray(img, dtype=np.float64)
    h, w, _ = tex.shape
    blur = np.asarray(img.filter(ImageFilter.BoxBlur(2)), dtype=np.float64)
    p = gltf_to_ue_cm(pos_g)
    uvpx = np.stack([uv[:, 0] * w, uv[:, 1] * h], axis=1).astype(np.float64)
    keys = np.round(p / 1e-4).astype(np.int64)
    _, weld = np.unique(keys, axis=0, return_inverse=True)
    weld = weld.reshape(-1)
    tri_island = _uv_islands(tris, len(p))[tris[:, 0]]
    uses: dict[tuple[int, int], list[tuple[int, int, int, int]]] = {}
    for k, tri in enumerate(tris):
        for c in range(3):
            u, v, o = int(tri[c]), int(tri[(c + 1) % 3]), int(tri[(c + 2) % 3])
            if max(p[u, 2], p[v, 2]) <= NECK_SEAM_TOP_Z_CM:
                uses.setdefault((min(weld[u], weld[v]), max(weld[u], weld[v])), []).append((u, v, o, k))

    def sample(xy: np.ndarray) -> np.ndarray:
        return blur[np.clip(xy[:, 1], 0, h - 1).astype(int), np.clip(xy[:, 0], 0, w - 1).astype(int)]

    num = np.zeros((h, w, 3))
    den = np.zeros((h, w))
    for edge_uses in uses.values():
        if len(edge_uses) != 2:
            continue
        (a0, a1, ao, ka), (b0, b1, bo, kb) = edge_uses
        if weld[a0] != weld[b0]:
            b0, b1 = b1, b0
        if max(np.abs(uvpx[a0] - uvpx[b0]).max(), np.abs(uvpx[a1] - uvpx[b1]).max()) < 1.5:
            continue  # same texels on both sides: not a UV seam
        sides = []
        for e0, e1, eo, k in ((a0, a1, ao, ka), (b0, b1, bo, kb)):
            q0, e = uvpx[e0], uvpx[e1] - uvpx[e0]
            length = float(np.hypot(e[0], e[1]))
            if length < 1.0:
                break
            nrm = np.array([-e[1], e[0]]) / length
            if np.dot(uvpx[eo] - q0, nrm) < 0.0:
                nrm = -nrm  # point into this side's triangle
            sides.append((q0, e, length, nrm, tri_island[k]))
        if len(sides) != 2:
            continue
        n_s = int(max(sides[0][2], sides[1][2])) + 2
        s = np.linspace(0.0, 1.0, n_s)[:, None]
        step = sample(sides[1][0] + s * sides[1][1] + sides[1][3] * NECK_SEAM_INSET_PX) - sample(
            sides[0][0] + s * sides[0][1] + sides[0][3] * NECK_SEAM_INSET_PX
        )
        half = max(1, n_s // 8)
        pad = np.pad(step, ((half, half), (0, 0)), mode="edge")
        box = np.ones(2 * half + 1) / (2 * half + 1)
        step = np.stack([np.convolve(pad[:, c], box, mode="valid") for c in range(3)], axis=1)
        mag = float(np.median(np.abs(step).max(axis=1)))
        if mag < 1.0 or mag > NECK_SEAM_MAX_STEP:
            continue
        edge_cm = float(np.linalg.norm(p[a1] - p[a0]))
        for sign, (q0, e, length, nrm, isl) in ((0.5, sides[0]), (-0.5, sides[1])):
            reach = float(np.clip(NECK_SEAM_FEATHER_CM * length / max(edge_cm, 1e-3), 8.0, 64.0))
            x0, y0 = np.floor(np.minimum(q0, q0 + e) - reach).astype(int)
            x1, y1 = np.ceil(np.maximum(q0, q0 + e) + reach).astype(int)
            x0, y0, x1, y1 = max(int(x0), 0), max(int(y0), 0), min(int(x1), w - 1), min(int(y1), h - 1)
            if x0 > x1 or y0 > y1:
                continue
            gx, gy = np.meshgrid(np.arange(x0, x1 + 1) + 0.5, np.arange(y0, y1 + 1) + 0.5)
            rx, ry = gx - q0[0], gy - q0[1]
            sp = np.clip((rx * e[0] + ry * e[1]) / (length * length), 0.0, 1.0)
            dist = np.hypot(rx - sp * e[0], ry - sp * e[1])
            # Only this side's own island texels (texels it shares with a layer shell, e.g. the head band, follow).
            own = _raster_uv_mask(uvpx, tris[tri_island == isl], (x0, y0, x1, y1))
            wgt = np.where((dist < reach) & (rx * nrm[0] + ry * nrm[1] >= -1.0) & own, (1.0 - dist / reach) ** 2, 0.0)
            off = sign * step[np.clip(np.round(sp * (n_s - 1)).astype(int), 0, n_s - 1)]
            num[y0 : y1 + 1, x0 : x1 + 1] += wgt[..., None] * off
            den[y0 : y1 + 1, x0 : x1 + 1] += wgt
    if not np.any(den > 0.0):
        return jpeg
    out = np.clip(tex + num / np.maximum(den, 1.0)[..., None], 0.0, 255.0).round().astype(np.uint8)
    buf = io.BytesIO()
    Image.fromarray(out).save(buf, format="JPEG", quality=95, subsampling=0)
    return buf.getvalue()


def convert_rfh_bytes_to_glb(raw: bytes) -> bytes:
    chunks = parse_rfh_chunks(raw)
    if "FMSH" not in chunks or "FTEX" not in chunks:
        raise ValueError(f"RFH missing required FMSH/FTEX chunks (found {sorted(chunks.keys())})")

    # Fixed anatomical collar baseline (1.43 m in FM/PES head space) so every head seats at the same neck height
    node_extras: dict[str, Any] = {
        "y_base": PES_NECK_Y_M,
        "bind_space": "SK_Mannequin component space, glTFRuntime YForward",
        "neck_fit": "option2-v1",
    }
    if "META" in chunks:
        try:
            meta = json.loads(chunks["META"].decode("utf-8"))
            for key in ("neckCut", "pesEyeY", "pesNose", "yRange", "zRange"):
                if key in meta:
                    node_extras[key] = meta[key]
        except Exception:
            pass

    bin_buf = bytearray()
    buffer_views: list[dict[str, Any]] = []
    accessors: list[dict[str, Any]] = []
    images: list[dict[str, Any]] = []
    textures: list[dict[str, Any]] = []
    materials: list[dict[str, Any]] = []
    primitives: list[dict[str, Any]] = []

    def append_bin(data: bytes, target: int | None = None) -> int:
        while (len(bin_buf) % 4) != 0:
            bin_buf.append(0)
        offset = len(bin_buf)
        bin_buf.extend(data)
        bv: dict[str, Any] = {"buffer": 0, "byteOffset": offset, "byteLength": len(data)}
        if target is not None:
            bv["target"] = target
        bv_idx = len(buffer_views)
        buffer_views.append(bv)
        return bv_idx

    def add_mesh_primitive(mesh_bytes: bytes, mat_idx: int, is_face: bool) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        pos64, nrm64, uv, tris = decode_rfh_mesh(mesh_bytes)
        if is_face:
            pos64 = weld_neck_cracks(pos64, uv, tris)
            pos64, nrm64 = reshape_neck(pos64, nrm64, tris)
        joints, weights = compute_skin(pos64, head_only=not is_face)
        pos = pos64.astype("<f4")
        nrm = nrm64.astype("<f4")
        uv = uv.astype("<f4")
        idx = tris.reshape(-1).astype("<u4")
        if not (np.all(np.isfinite(pos)) and np.all(np.isfinite(nrm)) and np.all(np.isfinite(weights))):
            raise ValueError("Non-finite position, normal or weight after neck fit")
        vc = int(pos.shape[0])
        ic = int(idx.shape[0])
        bv_pos = append_bin(pos.tobytes(), 34962)
        bv_nrm = append_bin(nrm.tobytes(), 34962)
        bv_uv = append_bin(uv.tobytes(), 34962)
        bv_jnt = append_bin(joints.astype("u1").tobytes(), 34962)
        bv_wgt = append_bin(weights.astype("<f4").tobytes(), 34962)
        bv_idx = append_bin(idx.tobytes(), 34963)

        acc_pos = len(accessors)
        accessors.append(
            {
                "bufferView": bv_pos,
                "componentType": 5126,
                "count": vc,
                "type": "VEC3",
                "min": [float(pos[:, 0].min()), float(pos[:, 1].min()), float(pos[:, 2].min())],
                "max": [float(pos[:, 0].max()), float(pos[:, 1].max()), float(pos[:, 2].max())],
            }
        )
        acc_nrm = len(accessors)
        accessors.append({"bufferView": bv_nrm, "componentType": 5126, "count": vc, "type": "VEC3"})
        acc_uv = len(accessors)
        accessors.append({"bufferView": bv_uv, "componentType": 5126, "count": vc, "type": "VEC2"})
        acc_jnt = len(accessors)
        accessors.append({"bufferView": bv_jnt, "componentType": 5121, "count": vc, "type": "VEC4"})
        acc_wgt = len(accessors)
        accessors.append({"bufferView": bv_wgt, "componentType": 5126, "count": vc, "type": "VEC4"})
        acc_idx = len(accessors)
        accessors.append({"bufferView": bv_idx, "componentType": 5125, "count": ic, "type": "SCALAR"})

        primitives.append(
            {
                "attributes": {
                    "POSITION": acc_pos,
                    "NORMAL": acc_nrm,
                    "TEXCOORD_0": acc_uv,
                    "JOINTS_0": acc_jnt,
                    "WEIGHTS_0": acc_wgt,
                },
                "indices": acc_idx,
                "material": mat_idx,
            }
        )
        return pos64, uv, tris

    # Face mesh first (its final shape locates the neck UV seams), then the face texture & material
    mat_face = len(materials)
    face_pos, face_uv, face_tris = add_mesh_primitive(chunks["FMSH"], mat_face, is_face=True)
    bv_ftex = append_bin(feather_neck_texture_seams(chunks["FTEX"], face_pos, face_uv, face_tris))
    img_face = len(images)
    images.append({"bufferView": bv_ftex, "mimeType": "image/jpeg"})
    tex_face = len(textures)
    textures.append({"sampler": 0, "source": img_face})
    materials.append(
        {
            "name": "FaceSkin",
            "pbrMetallicRoughness": {
                "baseColorTexture": {"index": tex_face},
                "metallicFactor": 0.0,
                "roughnessFactor": 0.75,
            },
        }
    )

    # Optional hair mesh & texture
    if "HMSH" in chunks and "HCOL" in chunks and "HALP" in chunks:
        hair_png = build_hair_rgba_png(chunks["HCOL"], chunks["HALP"])
        bv_htex = append_bin(hair_png)
        img_hair = len(images)
        images.append({"bufferView": bv_htex, "mimeType": "image/png"})
        tex_hair = len(textures)
        textures.append({"sampler": 0, "source": img_hair})
        mat_hair = len(materials)
        materials.append(
            {
                "name": "Hair",
                "pbrMetallicRoughness": {
                    "baseColorTexture": {"index": tex_hair},
                    "metallicFactor": 0.0,
                    "roughnessFactor": 0.92,
                },
                "alphaMode": "MASK",
                "alphaCutoff": 0.35,
                "doubleSided": True,
            }
        )
        add_mesh_primitive(chunks["HMSH"], mat_hair, is_face=False)

    # Skin: joint node 1 + i per SKIN_BONES[i] (spine_04 -> spine_05 -> neck_01 -> neck_02 -> head, and the two
    # clavicles under spine_05) at the SK_Mannequin reference pose. glTFRuntime replaces this bind pose with
    # SK_Mannequin's own when the plugin loads with bOverwriteRefSkeleton, so these nodes matter for other glTF
    # viewers and for FillReferenceSkeleton.
    bind = skin_bind_matrices()
    joint_nodes: list[dict[str, Any]] = []
    for i, (name, _, _) in enumerate(SKIN_BONES):
        parent = SKIN_PARENTS[i]
        local = bind[i] if parent < 0 else np.linalg.inv(bind[parent]) @ bind[i]
        node: dict[str, Any] = {
            "name": name,
            "translation": [float(v) for v in local[:3, 3]],
            "rotation": _mat_to_quat(local[:3, :3]),
        }
        children = [1 + c for c, par in enumerate(SKIN_PARENTS) if par == i]
        if children:
            node["children"] = children
        joint_nodes.append(node)
    ibm = np.stack([np.linalg.inv(g).T.reshape(-1) for g in bind]).astype("<f4")  # column-major per glTF
    bv_ibm = append_bin(ibm.tobytes())
    acc_ibm = len(accessors)
    accessors.append({"bufferView": bv_ibm, "componentType": 5126, "count": len(SKIN_BONES), "type": "MAT4"})

    while (len(bin_buf) % 4) != 0:
        bin_buf.append(0)

    gltf: dict[str, Any] = {
        "asset": {"version": "2.0", "generator": "fm27_rfh_to_glb"},
        "scene": 0,
        "scenes": [{"nodes": [0, 1]}],
        "nodes": [{"mesh": 0, "skin": 0, "name": "RealFaceHead", "extras": node_extras}] + joint_nodes,
        "skins": [{"joints": [1 + i for i in range(len(SKIN_BONES))], "skeleton": 1, "inverseBindMatrices": acc_ibm}],
        "samplers": [{"magFilter": 9729, "minFilter": 9987, "wrapS": 33071, "wrapT": 33071}],
        "images": images,
        "textures": textures,
        "materials": materials,
        "meshes": [{"primitives": primitives}],
        "accessors": accessors,
        "bufferViews": buffer_views,
        "buffers": [{"byteLength": len(bin_buf)}],
    }
    json_bytes = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    while (len(json_bytes) % 4) != 0:
        json_bytes += b" "

    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_buf)
    header = struct.pack("<3I", 0x46546C67, 2, total_len)
    c0 = struct.pack("<II", len(json_bytes), 0x4E4F534A) + json_bytes
    c1 = struct.pack("<II", len(bin_buf), 0x004E4942) + bytes(bin_buf)
    return header + c0 + c1


def main() -> int:
    parser = argparse.ArgumentParser(description="Convert FM27 RealFaces .rfh files into glTF 2.0 .glb meshes.")
    parser.add_argument("--zip", type=Path, help="Input zip containing .rfh files")
    parser.add_argument("--in-dir", type=Path, help="Input directory containing .rfh files")
    parser.add_argument("--out-dir", type=Path, required=True, help="Output directory for <unique_id>.glb files")
    args = parser.parse_args()

    if not args.zip and not args.in_dir:
        raise SystemExit("Provide --zip or --in-dir")

    args.out_dir.mkdir(parents=True, exist_ok=True)
    ok = 0
    failed: list[tuple[str, str]] = []

    if args.zip:
        with zipfile.ZipFile(args.zip) as zf:
            rfh_entries = [n for n in sorted(zf.namelist()) if n.lower().endswith(".rfh")]
            for entry in rfh_entries:
                stem = Path(entry).stem
                try:
                    glb = convert_rfh_bytes_to_glb(zf.read(entry))
                    (args.out_dir / f"{stem}.glb").write_bytes(glb)
                    ok += 1
                except Exception as exc:
                    failed.append((entry, str(exc)))
    else:
        for p in sorted(args.in_dir.rglob("*.rfh")):
            try:
                glb = convert_rfh_bytes_to_glb(p.read_bytes())
                (args.out_dir / f"{p.stem}.glb").write_bytes(glb)
                ok += 1
            except Exception as exc:
                failed.append((str(p), str(exc)))

    print(f"rfh_to_glb complete: ok={ok}, failed={len(failed)}")
    for name, err in failed[:10]:
        print(f"  FAIL {name}: {err}")
    return 0 if ok > 0 and not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
