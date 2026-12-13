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

# Head registration. The RealFaces menton sits 1-2.4 cm above the MetaHuman one and the PES under-chin 1-2 cm behind it,
# so each head is translated (face and hair together, before any neck work) until the front-midline junction of its
# throat and under-chin lands where the MetaHuman body's does. Two landmarks on the front-most midline profile, found
# the same way on the RealFaces face mesh and on the MetaHuman Head+Neck skin (REG_MH_* in neck_shape_mh.json):
#   z_u = height where the front-most y first reaches REG_CROSS_Y_CM going up from REG_SCAN_Z_CM[0] (the under-chin),
#   y_j = front-most y REG_THROAT_BELOW_CM below that (the throat just under the chin).
# Per-head offsets are clamped to REG_WINDOW_CM around REG_GLOBAL_CM (dy, dz), which is also used when detection fails.
REG_CROSS_Y_CM = 9.0
REG_SCAN_Z_CM = (150.0, 164.0)
REG_THROAT_BELOW_CM = 1.0
REG_GLOBAL_CM = (1.14, -1.48)  # (dy, dz): median over the 78 patch heads (std 0.52 and 0.67 cm, so offsets are per head)
REG_WINDOW_CM = (1.0, 1.0)


def _midline_front_profile(p_ue: np.ndarray, tris: np.ndarray, zs: np.ndarray, x0: float = 1e-3) -> np.ndarray:
    """Front-most y of the mesh on the plane x = x0 at each height in zs (NaN where the plane misses)."""
    s = p_ue[:, 0] - x0
    ta, tb, tc = tris[:, 0], tris[:, 1], tris[:, 2]
    sa, sb, sc = s[ta], s[tb], s[tc]
    cross = ~((sa > 0) & (sb > 0) & (sc > 0)) & ~((sa < 0) & (sb < 0) & (sc < 0))
    pts_a, pts_b = [], []
    t3 = tris[cross]
    s3 = s[t3]
    hits = []
    for i, j in ((0, 1), (1, 2), (2, 0)):
        a, b = t3[:, i], t3[:, j]
        hit = s3[:, i] * s3[:, j] < 0
        f = np.where(hit, s3[:, i] / np.where(hit, s3[:, i] - s3[:, j], 1.0), 0.0)[:, None]
        hits.append((hit, p_ue[a][:, 1:] + f * (p_ue[b][:, 1:] - p_ue[a][:, 1:])))
    h = np.stack([x[0] for x in hits], axis=1)
    q = np.stack([x[1] for x in hits], axis=1)  # (T, 3, 2): (y, z)
    ok = h.sum(axis=1) == 2
    order = np.argsort(~h, axis=1, kind="stable")[:, :2]
    ar = np.arange(h.shape[0])
    a_pt, b_pt = q[ar, order[:, 0]][ok], q[ar, order[:, 1]][ok]
    out = np.full(zs.shape, np.nan)
    if a_pt.shape[0] == 0:
        return out
    za, zb = a_pt[:, 1], b_pt[:, 1]
    lo, hi = np.minimum(za, zb), np.maximum(za, zb)
    for k, z in enumerate(zs):
        m = (lo <= z) & (hi >= z) & (hi > lo)
        if m.any():
            u = (z - za[m]) / (zb[m] - za[m])
            out[k] = (a_pt[m, 0] + u * (b_pt[m, 0] - a_pt[m, 0])).max()
    return out


def registration_landmarks(p_ue: np.ndarray, tris: np.ndarray) -> tuple[float, float] | None:
    """(z_u, y_j) of a head mesh in UE cm, or None when the midline profile has no under-chin crossing."""
    zs = np.arange(REG_SCAN_Z_CM[0], REG_SCAN_Z_CM[1] + 1e-9, 0.05)
    f = _midline_front_profile(p_ue, tris, zs)
    ok = np.isfinite(f)
    if not ok[0] or f[0] >= REG_CROSS_Y_CM:
        return None
    idx = np.nonzero(ok[1:] & ok[:-1] & (f[:-1] < REG_CROSS_Y_CM) & (f[1:] >= REG_CROSS_Y_CM))[0]
    if idx.size == 0:
        return None
    i = int(idx[0])
    z_u = float(zs[i] + (REG_CROSS_Y_CM - f[i]) / (f[i + 1] - f[i]) * (zs[i + 1] - zs[i]))
    zj = z_u - REG_THROAT_BELOW_CM
    k = int(np.searchsorted(zs, zj, side="right")) - 1
    if k < 0 or not (np.isfinite(f[k]) and np.isfinite(f[k + 1])):
        return None
    y_j = float(f[k] + (zj - zs[k]) / (zs[k + 1] - zs[k]) * (f[k + 1] - f[k]))
    return z_u, y_j


_REG_MH_CACHE: dict[str, tuple[float, float]] = {}


def _reg_mh_landmarks() -> tuple[float, float]:
    if not _REG_MH_CACHE:
        data = json.loads(Path(__file__).with_name("neck_shape_mh.json").read_text(encoding="utf-8"))
        _REG_MH_CACHE["l"] = (float(data["registration"]["z_u_cm"]), float(data["registration"]["y_j_cm"]))
    return _REG_MH_CACHE["l"]


def head_registration_offset(pos_g: np.ndarray, tris: np.ndarray) -> tuple[float, float, bool]:
    """(dy_cm, dz_cm, detected): the translation that seats this head's throat/under-chin junction on the MetaHuman's."""
    lm = registration_landmarks(gltf_to_ue_cm(pos_g), tris.astype(np.int64))
    gy, gz = REG_GLOBAL_CM
    if lm is None:
        return gy, gz, False
    mz, my = _reg_mh_landmarks()
    dz, dy = mz - lm[0], my - lm[1]
    return (
        float(np.clip(dy, gy - REG_WINDOW_CM[0], gy + REG_WINDOW_CM[0])),
        float(np.clip(dz, gz - REG_WINDOW_CM[1], gz + REG_WINDOW_CM[1])),
        True,
    )


# The MetaHuman body's own neck surface (SKM_FM27_Player_Male_BT2, Head + Neck slots, bind pose, generated once by
# extract_neck_shape.py): outermost radius about NECK_AXIS_UE_CM per 0.5 cm row (from z0_cm) and 10-degree column
# (0 = front +Y, 90 = +X). Above the height where the under-chin starts (valid_top_z_cm) the last neck radius is held.
_NECK_SHAPE_CACHE: dict[str, Any] = {}


def _neck_shape_table() -> tuple[float, float, float, np.ndarray]:
    """(z0_cm, z_step_cm, angle_step_deg, radius table) from neck_shape_mh.json, loaded on first use."""
    if not _NECK_SHAPE_CACHE:
        data = json.loads(Path(__file__).with_name("neck_shape_mh.json").read_text(encoding="utf-8"))
        _NECK_SHAPE_CACHE["t"] = (
            float(data["z0_cm"]),
            float(data["z_step_cm"]),
            float(data["angle_step_deg"]),
            np.asarray(data["radius_cm"], dtype=np.float64),
        )
    return _NECK_SHAPE_CACHE["t"]


def _catmull_rom(t: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    t2, t3 = t * t, t * t * t
    return (-0.5 * t3 + t2 - 0.5 * t, 1.5 * t3 - 2.5 * t2 + 1.0, -1.5 * t3 + 2.0 * t2 + 0.5 * t, 0.5 * t3 - 0.5 * t2)


def sample_neck_shape_r(theta_deg: np.ndarray, z_cm: np.ndarray) -> np.ndarray:
    """MetaHuman neck radius at angle and height: Catmull-Rom (C1) lookup in neck_shape_mh.json (angle wraps, height
    clamps), so the surface and the normals taken from it have no facets from the table cells."""
    z0, dz, da, table = _neck_shape_table()
    n_rows, n_cols = table.shape
    fa = (np.asarray(theta_deg, dtype=np.float64) % 360.0) / da
    a1 = np.floor(fa).astype(np.int64)
    ta = fa - a1
    fz = np.clip((np.asarray(z_cm, dtype=np.float64) - z0) / dz, 0.0, n_rows - 1.0)
    r1 = np.minimum(np.floor(fz).astype(np.int64), n_rows - 2)
    tz = fz - r1
    wa, wz = _catmull_rom(ta), _catmull_rom(tz)
    out = np.zeros(np.broadcast(fa, fz).shape)
    for i in range(4):
        rr = np.clip(r1 + i - 1, 0, n_rows - 1)
        row = 0.0
        for j in range(4):
            row = row + wa[j] * table[rr, (a1 + j - 1) % n_cols]
        out = out + wz[i] * row
    return out


def sample_neck_shape_normal_g(theta_deg: np.ndarray, z_cm: np.ndarray) -> np.ndarray:
    """Outward unit normal of the MetaHuman neck surface (glTF axes) at angle and height, from the gradient of
    sample_neck_shape_r: n ~ u_r - (R_theta / R) u_theta - R_z e_z."""
    th = np.asarray(theta_deg, dtype=np.float64)
    z = np.asarray(z_cm, dtype=np.float64)
    h_a, h_z = 0.5, 0.05
    rr = sample_neck_shape_r(th, z)
    r_th = (sample_neck_shape_r(th + h_a, z) - sample_neck_shape_r(th - h_a, z)) / math.radians(2.0 * h_a)
    r_z = (sample_neck_shape_r(th, z + h_z) - sample_neck_shape_r(th, z - h_z)) / (2.0 * h_z)
    t = np.radians(th)
    ur = np.stack([np.sin(t), np.cos(t), np.zeros_like(t)], axis=-1)
    ut = np.stack([np.cos(t), -np.sin(t), np.zeros_like(t)], axis=-1)
    n = ur - (r_th / np.maximum(rr, 1e-6))[..., None] * ut - r_z[..., None] * np.array([0.0, 0.0, 1.0])
    n /= np.linalg.norm(n, axis=-1, keepdims=True)
    return np.stack([n[..., 0], n[..., 2], n[..., 1]], axis=-1)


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
CHIN_EXCLUDE_Y_CM = (8.2, 9.7)   # above Z 155, vertices this far forward are chin, not throat
# Front half: the PES throat meets its under-chin about 2 cm behind where the MetaHuman throat is, so conforming it
# to NECK_TARGET_R_CM pushed the throat out in front of the under-chin (a crease, then a bulge under the jaw). The
# throat is instead held at the PES radius just under the jaw (the anchor) and eased to the target by the collar.
NECK_ANCHOR_STEP_DEG = 10.0
NECK_ANCHOR_MAX_Z_CM = 157.2     # anchors never sit higher than this (1 cm above the registered under-chin: the face above is untouched)
NECK_JAW_JUMP_CM = 1.5           # radius rise within 1 cm that marks the jaw underside; the anchor is 1 cm below it
NECK_ANCHOR_CLAMP_CM = 2.0       # the anchor radius stays within this of the MetaHuman neck radius there
NECK_ANCHOR_BLEND_CM = 1.0       # raw PES at the anchor height, fully anchored this far below it
NECK_FRONT_DEG = (70.0, 110.0)  # MetaHuman-shaped throat within 70 deg of the front, original blend beyond 110 deg
NECK_RIM_CAP_Z_CM = (145.5, 147.0)  # the target caps the neck below the first height and not at all above the second
# The jersey cap (NECK_KIT_CAP_R_CM) is a worst case over ten jerseys on 30-degree bins and 1 cm rows. Clamped per
# vertex it printed those steps into the skin (a ragged, crumpled collar edge) and released in one step at the
# collar top (a ledge). _NECK_KIT_CAP_SMOOTH is the table resampled to NECK_CAP_STEP_*, eroded (minimum over the
# NECK_CAP_ERODE_* window, so the result never exceeds the table inside it) and blurred by NECK_CAP_BLUR_*.
NECK_CAP_STEP_Z_CM = 0.25
NECK_CAP_STEP_DEG = 2.5
NECK_CAP_ERODE_Z_CM = 0.0
NECK_CAP_ERODE_DEG = 0.0
NECK_CAP_BLUR_Z_CM = 0.3
NECK_CAP_BLUR_DEG = 4.0
NECK_CAP_FREE_R_CM = 20.0        # radius standing in for "no jersey here"
# Fold repair: after the radial conform, triangles whose normal turned against its pre-conform direction
# (dot <= NECK_FOLD_MIN_DOT) are relaxed by smoothing the radial displacement over the mesh, NECK_FOLD_ITERS times at most.
NECK_FOLD_MIN_DOT = 0.1
NECK_FOLD_MIN_AREA_CM2 = 1e-3    # pre-conform triangles smaller than this are ignored
NECK_FOLD_ITERS = 60
NECK_FOLD_EASE = 1.0            # after half the iterations, offending vertices also keep this fraction of their displacement per pass
NECK_FOLD_Z_CM = (144.5, 160.0)
# Below this height the neck is ONE surface: every shell but the main head shell is dropped (see _single_neck_surface),
# so the radial conform maps a single star-shaped sheet and cannot turn the walls between stacked PES layers inside out.
# The registered under-chin junction is 1 cm below the under-chin (z 155.27); the cut sits a little under it.
NECK_SINGLE_TOP_Z_CM = 154.5
NECK_SINGLE_COVER_STEP_DEG = 5.0  # the main shell must be hit by a horizontal ray from the neck axis at every such
NECK_SINGLE_COVER_STEP_Z_CM = 0.5  # angle and height, from the rim to NECK_SINGLE_TOP_Z_CM + 1 cm, or the shells stay
NECK_SHAPE_FADE_CM = 1.5         # the anchor offset fades out within this distance below the anchor
# The rim stretch leaves the front neck with a few rings 2-5 cm apart (rim, one ring under the collar, one at the
# throat), too coarse to hold the MetaHuman throat curve. Before the conform, edges longer than this are split at
# their midpoints (up to NECK_SUBDIV_ROUNDS times) when the midpoint is below NECK_SUBDIV_MAX_Z_CM and within
# NECK_SUBDIV_MAX_DEG of the front; the chin (above NECK_SUBDIV_CHIN_Z_CM and forward of CHIN_EXCLUDE_Y_CM) is skipped.
NECK_SUBDIV_EDGE_CM = 1.0
NECK_SUBDIV_ROUNDS = 3
NECK_SUBDIV_MAX_Z_CM = 157.0
NECK_SUBDIV_CHIN_Z_CM = 155.0
NECK_SUBDIV_MAX_DEG = 130.0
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
CHIN_WEIGHT_Y_CM = (8.2, 10.2)
# Normals are fully recomputed (smooth, welded) below NECK_NORMAL_Z_CM[0], blending back to the PES normals by [1].
NECK_NORMAL_Z_CM = (159.0, 164.0)
NECK_NORMAL_BLUR_CM = 0.7         # cross-shell normal blur in the neck band (_blur_neck_normals)
NECK_NORMAL_BLUR_MAX_Z_CM = 162.0
# Face texture tone steps across UV seams are feathered below this height (feather_neck_texture_seams).
NECK_SEAM_TOP_Z_CM = 165.0
NECK_SEAM_FEATHER_CM = 2.0        # surface distance over which each side's correction fades out
NECK_SEAM_MAX_STEP = 40.0         # median step (0-255) above which the seam is a real colour edge (hair, ear)
NECK_SEAM_INSET_PX = 4.0          # tone sampled this far inside each side, on a 2 px box blur


# --- Body-neck mode (round 13) -----------------------------------------------------------------------------------------
# The body's own Neck slot stays visible under an RF head, so the RF GLB ends just under the jaw: a short skirt tucked
# inside the body neck (cut NECK_OVERLAP_CM under the Neck slot's top line), the visible surface continuing the body
# neck above that line. "conform" keeps the long-neck path above (rounds 10-12) for comparison.
NECK_MODE = "body_neck_bt"  # "body_neck": one shared stub; "body_neck_bt": shared head + one lowest band per male body type
NECK_OVERLAP_CM = 1.2            # the RF cut line is this far under the body Neck slot's top line, per angle
NECK_TUCK_CM = 0.08              # the skirt sits this far inside the smallest of the three male bodies' neck surface
NECK_TUCK_RAMP_CM = 0.8          # from the full tuck up to the cover surface over this height under the top line
NECK_COVER_OUT_CM = 0.02         # at and over the top line the RF sits this far outside the largest body's neck (hides its open top edge)
NECK_COVER_MAX_CM = 0.30         # ... but never more than this outside the smallest body's neck
NECK_NORMAL_BLEND_CM = 1.5       # RF normals follow the body neck's to the top line, then fade back to the PES ones over this height
NECK_SLOPE_SPAN_CM = 0.5         # the neck's slope at the top line is taken over this height under it
NECK_SLOPE_MAX = 1.0             # (dr/dz, cm per cm)
NECK_BLEND_MIN_CM = 2.0          # above the top line the neck surface fades into the PES surface over at least this height
NECK_BLEND_PER_CM = 2.0          # ... and over this many cm per cm of radius gap between PES and body neck at the top line
NECK_BLEND_MAX_CM = 3.0
NECK_DEV_FREE_CM = 1.5           # above the top line, vertices this far (radius) from the body neck are jaw, chin or ear:
NECK_DEV_FADE_CM = 1.5           # the conform fades out over the next NECK_DEV_FADE_CM
NECK_STUB_EDGE_CM = 0.5          # edges longer than this are split below the refine height
NECK_STUB_REFINE_TOP_CM = 0.6    # ... up to this height over the top line
NECK_STUB_COVER_STEP_DEG = 5.0   # main shell must be hit by a ray at every such angle and every 0.5 cm in the stub band
# Body neck table (generated by recordings/stage2_realfaces/round13/gen_body_neck.py from the Neck slot of
# SKM_FM27_Player_Male_BT2, BT1 and BT0, bind pose; round13b/gen_body_neck_b.py): top line height per 5 degrees (0 = front
# +Y, 90 = +X, about NECK_AXIS_UE_CM; mean of the three bodies), then outermost neck surface radius per 0.25 cm row
# u = z - top line from BODY_NECK_U0_CM, per 5 degrees: smallest (lo) and largest (hi) of the three bodies, then the BT2 Neck
# slot's surface normal there as (n_r, n_t, n_z) (outward, towards +theta, up). 0.01 cm int16 (normals 1e-4), zlib, base85.
BODY_NECK_U0_CM = -2.5
BODY_NECK_U_STEP_CM = 0.25
BODY_NECK_ROWS = 15
BODY_NECK_BLOB = (
    "c-rlnX>?RY+Q;kGy|=rQu*sr=3rRY+njK`xM$*|sAds+!kdUzNI|#}kDhh%c1wm0+6mdZWBOo9kE`W%@C<2PIi6gEMl0de;TfP5V"
    "9cJd8Gw-MQ^3FM)I=9oemgo6BTUGTrIgs#i!r_F|3BM#riLDcRCJs)VnfQ3(+Qj!0PbOYV4DtK?Y5pSre1D1mRsRnELH{ZL-~5$+"
    "DXB?P>!kKcF-b{D8A(}5y_5Rj$x2F3@+U<nwM)7usZkR5SNJdczxIFPf6u?(zuZ5^pYKodNBQ0UtBGGG?nrzoadG1G#DR(N&?_bW"
    "ns5djA18Qd2z8!D^fua@wxr>-ExnJ%({$R84yJi%gJ@rxLSxX|k#?Y+XcyW8<H?wjNwe^zV>AixNi>ya&|b6;o(%NG(Qa7Lj<&~|"
    "9y9@c{pdhCln#T$9IWd}yJIwxwxYK~cOx1qIBug&&>9PxJ1`c3IbAU~18agj1EIkW*_}Yz2GTo#ESe@lV>&dagCZH@PD>Gty|FeG"
    "<2`6+$nsGpB*xJ+nk{(pAvYKEoEaUcm)-@v&7r@sXm`OUcY?45o;&H?7;gve1kBGBJVPNP3-9-#U!zfw-v(B9g@=-$KLc7E?<9&R"
    "8E=k<((o3KIUT^_g$Fd)5(CC;c*fxwO8Y}*60GWov3sER4(PuFttH;Qh|#_H)(UK`p|Jya{FvXL4iP*9gl{{;J5i7wg%$1a7LC3n"
    "XbyVE;qi-zIYi0ej|M{<%x?|pQP3OYaV#8O@ADKIi#ZH4?t<=CU<e0GC+Kej9j)>1^f0WAhQvNtlZRO637$9*v=KaBe741^AdeHR"
    "6v2`#o-`4$6v5LGzKnp})>zX4JSmVl7!rqz4C;%y@$h;Z%(<o6@q8>+-iP@b`W@@ri)>ECd}nPwo&m7f;qeI`XHFZDp+TNo9!eJR"
    "OUK+GPmg+;j;=^}v<G_o!sEk58-m=<fLFVVSza_BWIB173OT__Xp81Vq6efqwJ-!M1z0;s_@`5SE<}KbiJ0EvNvmf`hOB?^bcbb8"
    "u=*afNJ#FE-W+(l5N$ZJAP0Gt1aEZ4Jf}*68ITO--jJ9mywn9xH|S2m+*}dq5g;0bTnc(N3N%iPHLMTvWC$XMC8a)_GqE-WW8Gkz"
    "7qPm#o+lc;{ULJ%S|R@Shu%~%uM1f2Lp=SE)d!?Qq1zctfYx|?I#uIj&oHbT0j7Z%O~ktPB4S=qV;$keM6Brr{TU)=X=3-uLJQj0"
    "L-@yuS8I_4G3Xs2c#81^GsvmL1lS)3u2ksEMNG!gG0^M8GgD+|I^^{gwKbd;p%o&J`oMOlUfLm2n#jA(ke?*xW{KU;iBoVd?1L)G"
    "5c4}?W~9hUCh{}`Jo%6~5<~@JAIZUNM`tQ@JGoT|mbr8$ok+(*`(VuI53XFS3+7HS))rx9aDVP1BJJ#NZSg%8IvqduM(ZV5oZUJb"
    "t*^+S81VZ<#s%{~7QF+ZWh5O1xxpN|rLRA{l@FGQU~zaR{XgNE^e4}M9Z!4FI*OeqTI|eyFj|1Rn?~o*dElLn?}g~gg{B;^4n@6="
    "qT{i8BA#*hUWED1u2M`#(+PAkdMD%WD6z_^p?+fbD8~G0bT*{U!ryUNF$5CRQSq_Z%{pU`ZHK2T+I{sjG2lrPJcXD)9c%B$>Z#C@"
    "C*<}LdqFOU96QIrtK;z*w6+jTMPL{Ut>f`IN_f1lxFKbUyNe@p3RoPT>6qhqzF$3$vm196EdhH`97v+k8;gA`UGR($Ji)b-p>Ys;"
    "GwN>>*&?2W!t-P5y^}9arJ#q#iC)M0T#z`scN**%01u4@&rHaiO=rM=#eydj`*N%xiiJ0Niv2ZJ+*ji8I44)O@XvVR+u0(!3K8MV"
    "`deU{*t-UZ-MdKSSD`qu^F_vuK+kAABg8qJEp9>yurdvrhk`QbpE=-}h_}4@Q>>@hp_9bzpudPjX8k(nL~>5{5#YbYGZA_mzdAD#"
    "#4WHF-kl6A_&d!|aWl!UXDqCbm1BEPVR!IsA1Qd8405a-Etq@3#zb+K%LIRpkTy{0OBN?|mN-d^!Q;eh7FLeOoW9~r>WP*p&WS$a"
    "EE+C&oco@0a|_mFkjK%~yZ&^F!IO-)!S(*R#WP0S9r}p-K?-Pc@HXu4nb%KLY%gebs&W*(G6Sn-;&U8kWs5sRyzpzH$cO$StBdL@"
    "H+Yl06~h8?erI7#JZO4|v%43xjYcj8<24iC#@3&kS>haa;#r6p)4@De<hoPO{Y3RR=h|efnI$S=Ec7@hszVc7e*@?RYlevXNTIlY"
    "4iz!W|2xl6@e9Ja-}Dfb>-@SH1S=;&;#^TBQ$&U339Z>eS}}U2&<E)Q7@dT-d~x^46IJ5uKC?t6Ob6RAtVyk}!&q^X&lJCg^6Pnm"
    "EVuHfSls`doyECTbw>^N5Op(H@XW*>G8b~EAtOeMydNwgJrZNH!Lp1lr4M0-<0a=NP>jFhFg63Db44XM@ydbpU~UF0A+!Ge7~~1E"
    "3=<V!RBu^7!Q(`$J3bTO(ZM30ojvV-A$JOh#)?`jg3VLVyNE8KtLX|bEvEB@FQy=GCgXFO*e9Hov#_cF*$}J)XNO3@w_YONLH`ug"
    "v*e3<5Bevs{(kK2E77pQFL*{_Z=H)hf1dEr47^Q-zM!^w^igoE_&<22{~MkZ;h|eRIl?DFp5gz(Q}8c5@&A@*CODk4<xigfW}Y{-"
    "Gn&foV+HIr_BU3_w&Cw0_7HoLeadQ>#md<hybofn7-eU)5^bE8uJzI$)h=o=Y&P4(cC)=~KjwbHK4S;jC+q-wi_K!4*byyXYpONU"
    "?$X}Xe$>KPZ}u`q|6qzw_0_QtFl!Ur$lhe{V#P^z8sA4Uh3(eHYm2o5T4OeZJ;!!n^j-E2dzP(cYuQm|GmkIK_dY9R!`L{M!@}4$"
    "ZILz#Ol!5PS`vEztRF(&hwLMEj2&i&&<;YvJQmHq(dKE<TCCPj+oAocb%KTKK>iCOK95iGeF!ZM&s*$0wg-OL2b~%0JM952Pn)jo"
    ")>^Si>?QUhtlZ0XikX}6o%$O1+`f~n4_Mw{+u3@S#%^lwYp-gDv=COzHn6YRCA7<|iiP@aLhfbuBRd6216hT(PMfK{43_4Mu?N{>"
    "tOWEInaLdgd<P5OgqC+8^%M3nw2fynE7eA5gS82;;4awzBy9K`7QT<sH$eS0RyKewXW^Y8Y!^n3VXOq+ie~X_BHPT)u>kC~ncLS0"
    "EzBq5yW|VN`)gpsZ7hUkBBp-<%_8;)Th3l(UxM7@)7kIr0%W}o8CwvoRqQDi!@kg7(gtX!qLxPOjGC=gX&Gz;vf&^!zYg|e>^zfw"
    "A-+nG4QHca&rwMG1Y?WwHij)h4*Z0ODxe6h=TUtWj}2XK!QY824xdZdGLerDv4`37>}~cv3xm{~$fPrn^$HkwvB@l#ozy02by06e"
    "z2-gQ{luFe)kgbFYl9rxhw-=J$8WJhhV&DV77N+$u(OEF3FP~eYzmu-&wcegu6mwO%$D(H!;-hzboeHf&452QBZ9BOhE(`z6?_-w"
    "YlwN($hQ}e;~S8Lo!Lb#OnV^evUh`bmUoYLyZ4lLOjKpmYON)k11mOw={H0o6xp+p4QB0FcSP(4YXCVvqncJh%WLr06~W`=e2~ZG"
    "bLcGiU^iO|-%LXeAB3Fm;MZ=fIV3%c7&icq+gE{Feugas&Cl94&4{`)>VS8XcZrvIr+WK)^~mzbY2G1Gy|lk-eNnF)ke41|@pkye"
    "2M?u!C&bqTx+~dn#Bd+1z64zjG3y^ZF1+iA>&J-13&@T0n9%?{$B}W3!1NR{zM+Whc~sU)R>Ul=mG(tcfj7$A-8<Op_wI>Y7kM#a"
    "dPGjd!ie6H$Gk_QLXjQoA=3rRIV|hIB9LwA$V8W~G4$0U@(0k)pq^^k0(deE{f$K}{s?=kK>7*%w;o=)f?RJXcygE<`$Yje0x4mL"
    "=~viYO4z;Zc+>{(!N}~0;}K0F(;_!UHj7*sF(<qzd`x&u_}1{;$fvyXwN%JDjcS*Df578S*soeM_~$HYwSlnz9Q1t(+izmGd<fb-"
    "U~#fk@f|}oRe<oQsOFE5gQ4)-H_+V;QZ8ums4B<L)glwevx(Yc-lWLo;Xk%64BrucC45K3wTP^U?C{v|gm8EG?C{$ohkJ9hZs0kK"
    "%B8+5sNBZvoF=nmR9p?DH}sj<MGm6+FTy+5k?p7d7tccUmBAmI;h|62HLURXPGkS@u^+VW!Lt**A-*c`Y(YN7Yx&*=k@4ZBts}x8"
    "3f~^S_)nfcdHy4w-8`OH#6=I$FnYKBwZ2aup^pj-3v3L88`G^Q`(^&PG#bB1B8kFl%mzl0emL-2AXT4koHx7JSNUS8E$%~yq^&&C"
    "K5iYcrrMZE7sz+23tX}8O4oYVDf$R$NRs&HR%ffk`qA!B?xwBP5_PM(Uwus-p?;wJMV=&G;}7swJet42KO}D2P#z~Yl@HLP`cb`9"
    "|2A+j5T@rDm#p*l3Q{U}R=-jDNPBp1tEVwXKO5K_h|>ocADM3Z7@scPjXRo)e#Uj{gmv6{)XpSb={h+<UG9o^UvN!uEs={zEN^cW"
    "7#ob!W;44rS7?ngQ{Ak7sIFAgRZB^h-nW<AEA1Wj8GA9mPDaz-@<>^hkJBz@fst;U)|2&gy~t>7Z{a!8VH`>q)Q4$HNw;U2ZH!p`"
    "bRbQSGgg@wtS5McbWZw78Y#WS^X!0SS|{w4WCHz49;QC(y3IYw^^}^Zbma5R?#3FusWIO?U@f<I(B{fj<pp)GI!@Kp70MQSi}j;9"
    "%KY9cweRO`rBCU{@@I0I`~%%%ziFN~EPaK3R^Mu5+tW$8bWYB2eXHVEm~=niVNEn+jADJ1-q?sUU$>(90rH5{Tbf5!^K*8loo;vI"
    "6=Wy%E6=KvTu-=))kl>+$`Gt6*O$Tf=ZrXOw*3?xD_@m+sLRxH<p*UgU1CLAmyI%glDWcOLN3XR)DEsyYP52XT*6yhP0c38LH$`H"
    "(lo7R(q$T=Hg-SkdWptKo%om5i{=7jl|EAs=q=18);)Y9nIiR&9w*Q9lXjM!V-Mhsr0?leWvg1?8t95rhbqZRL&MZ}>h1I_eTjbE"
    "xM`<KztcRqt1?ZQp)6EBB)^!g%sl<Gz-;|{Gfw(hiFbGNtZ{Eq_sa{&dFuspsnOJEVt#3+*&j#~lw~f<UFq(qj+VOc3Tq2SH|X>9"
    "a$PYeT21)#q)6&4tt2n-&+T4zU%Qy!E9vx6Wv@EamF0?5Q<RtF4~?(&m_Wa}L4osuQlmXjA(y1B^mi$bj*?%J!+Ae*oj$0pbKS(i"
    "%f@z+u5@;<_3ZRacBiQQXfra!e#JUy-f4BRAL9>8JJlKPz8=l<g!?>wmSpnPRtvLCe?`BpUodW(m+WOESL!HjAZz$X;OS#e<HMwf"
    "<Q>XEwY$qw_bZRfpOcG5bK|GlLA49(4hL$DVm^puNiRrCr6tmCX{uCb4l-V=`@CjU?Z`l^nMM}K1@63%n9$WBkGqE}Ptw~+7M~5t"
    "-FaKmK`K^%a~FD=dVX;0v``vNzO-9dFCiNY{XOFz^OE(E;CY+8#6Lj1QtY1m2|81`t{hU!)#2)CIh0n~myAgUuZ^xfSNl$&ySbY0"
    "BuP>`X_QnTeMOq_Y~!my&zkqEFV_qVoHbSAl^c2<4BZg6IxIA_&UIe7Tl$E9YHzSt^Ahrk^sbWSS>$QqIq5z~OQeU0imLz8a2eFt"
    "V<em7>}k?wse`nLY~ok#Vq3OL>_&93a!vVEJ+HP=*UGO-wtc~vVGOIgqc*B`cil?kul8ngjT|FhDO7ry-);^K@S2uYYpU+7`LwRa"
    "tmKE}{+@H8F%4EVC<&|b{Or0ypC@hkANCGzkuT^%b&983$kU#u-S5dQ=pNFI&#-i(rE#xOXLzlAK2`cmYAbaiTX-CQ*uH6%*e01S"
    "zpK2h9#d<S339q5^HWBte!g~P&HS34bzO}`)=oZz3?r|SCZyQ97&u$IzpBB_(wnoZo7JU&r$Wy3oDa=zu%p3&u-K5c?*8&mWFRN}"
    "ecnRy$m`Teo`E5|Jb!V!l^ps#$>xt)jm!w6gVEd^W6cH6Vfg-^c`lOn@@i$hdPu#j^p)?G%Iz<WVftIOb84p4#MiYoimYWkktC4&"
    "$$oy-To-t?c79dGjTJYGs-?OnfAajv^B?iNP@P_Ldu@X{Z{T_TusOk=XYaBn@jd)1e}HtBaGQ_|)EHL}_XbauCoQBT<cpANA;&^`"
    "hs^QZ?|#Siv1%*tC@Yjz%A3kWWtcKqIikF-zTtYvUE-M$VubVz%?SN9WO>L1&o1{$^)@A+J_`QL(g<E-TlT#?g)6+DonuuRUG;r+"
    "jcdQF{;=xa>hPLRYO?~b=#z|z_IP`${j<G|f6wDc6>&@9(lOi}O4VlW&F<MAU&!2$r6GAC=RDyaKTfr0)bBvETq#jrREm@VO0Kd="
    "nTwlG22P+#5WR!8K4eBnoTrg%o4kvbN-d>KX&Y(91K_!xx8|qpCH6d=m{)P0Osr9=msefDPUNZkByduHUC*;lTC1)3R%gD88~jJ&"
    "k}Q%%cPbUiJ-DfyR%Q3k?kU(GJ9!>)-|w2Q<|}*TsdBEonx;uJX_TBOua<L_CF;|zjqZV-jh@M#x7};8zkjYyQ=&0zpVUOUO*+NX"
    "`R&LEH{WH?wlzD>*snhoI9yv<U0Suc>O@s!O={hbfu*`0c)(a<?l-$xxppca$=47CJS(LzWxw*C@`kcn`Bdqsu2sKL52#FSqh!g8"
    ">7BS6%F;8~-Iik4T_@?%d^!wFqtt*J=GvzE)%NOkb)Ax+<jSwmz0!3uhRop;cn)vM7u&t9KGrm|NFSto0*h)xYM!d9y|MGg@tYsj"
    "yjC|pFevb)ew+EY+1fg79kGA0FLDzR>m~J~@p6)~Oc|?8Qr0Vnl#|LUN-JfgypKlFV^X2?9>K{%9w+NbjI>2+j=S$7Ia@iSaGV?8"
    "Dqkyev9h7U<aV@?G?)zFseC-23?B_Q+nAZ=34K#wTEMD(t7dD}PdCCU?yQt=WLCXi^VizP>dpl64cXjcF0fYFN9;y?ExB7tkTmH7"
    "QX^fLPsk0G5#V}WDO4`WUF5f@Mo&nQ(kk*4*+3SPM~N(Lm0HmEXbxtsP!1~ll(&_^$_Hc%T}gLIA<|M}a~}`qJ-KDSXpGmJ83jg0"
    ";LW;5b!jzYtCSn7E7p`Bt~gsM-#lEkqk3;mY3)6MJM>p^muO<|wRa<Gjih+#47r0;;hS4JEp3Od9+5NT6SRx?FQ%`g%VY_8625ta"
    "%q3rtQi;;LXn$Hw=gXz?b8^0X2Mr?=@SEWZd526VKk*3Og3ElU^|}6AV0mC<K(0MmbD}!A>iCUWm0c>Tum4gmRSvE^Rk`8D=QrC`"
    "FRaO}YZ=JXH=670jX34A$X(JJ@(16@7x9(6k}o86xM4&~mE>u%h^!=wc{Z63mJ;kI<46p7kiSTtBd^0#L#4-Xb391;5sNn=o5)eJ"
    "k))B0yg6^cx7uyZ<NA%jp1P`<JyjE{R^AwQ<3Q#9in--?TyJ+h<NDs~vE?P@T`P>rBR4zOepVNwe{AI8&OgeYZ*Sl~@HM;_Dxx=E"
    "%N5wVi)<&45sjR~Z<xt}O7ko~iIM$$2R~wt3jA(W;5XE>xKaE;o*|*+d#u04`-0!*yK#fuYhSUywO%uh>PG_eY8Tv`Sh=BMY<bg)"
    "H_EqP?{xi_YYEqWyDFDmDf_l8P`18&XyxGQ$hvm=S)<D8Ylqr<tVgV`a97-Cx$Rf%aK4Uv;D?DMnS95S`8D$|fd=Mp_ILKT_EGzg"
    "ebJZ|P^{s+f)7BwttX5u<862!K8Y9bC-@h3Iero4K~9wQfbooes;*IWc}3ImlCsCju9i(Md+^%J*EU`&zq;w_;cMH<UMwpu%PuFC"
    "SE_!hjnHozzgRu-3#QbXY%R3*TZPs>Yq<TpJ%eB7X`~Ol^8xbUjQMb&@jvlgHtrAnVRq)Hcr2Mh77(2e;lJ80-h;Q}efc)K!a9n*"
    "WQ~2dHOH8%KUnu%)tePZuXij<DO*$4vaG|k{(tiP$@3ra{15olfy4"
)
_BODY_NECK_CACHE: dict[str, Any] = {}


def _body_neck_tables() -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """(top (72,), lo (rows, 72), hi (rows, 72), cover (rows, 72), nrm (3, rows, 72)); lengths in cm. cover is the surface
    the RF takes at and over the top line: hi + NECK_COVER_OUT_CM, held to at most NECK_COVER_MAX_CM over lo."""
    if not _BODY_NECK_CACHE:
        import base64

        a = np.frombuffer(zlib.decompress(base64.b85decode(BODY_NECK_BLOB)), dtype="<i2").astype(np.float64)
        n = 72 * BODY_NECK_ROWS
        top = a[:72] / 100.0
        lo = (a[72 : 72 + n] / 100.0).reshape(BODY_NECK_ROWS, 72)
        hi = (a[72 + n : 72 + 2 * n] / 100.0).reshape(BODY_NECK_ROWS, 72)
        nrm = (a[72 + 2 * n :] / 1e4).reshape(3, BODY_NECK_ROWS, 72)
        cover = np.minimum(hi + NECK_COVER_OUT_CM, lo + NECK_COVER_MAX_CM)
        _BODY_NECK_CACHE["t"] = (top.copy(), lo.copy(), hi.copy(), cover, nrm.copy())
    return _BODY_NECK_CACHE["t"]


def sample_body_neck(table: np.ndarray, theta_deg: np.ndarray, u_cm: np.ndarray) -> np.ndarray:
    """Catmull-Rom (C1) lookup in a (rows, 72) body-neck table at angle and height under the top line (angle wraps, u clamps)."""
    n_rows, n_cols = table.shape
    fa = (np.asarray(theta_deg, dtype=np.float64) % 360.0) / (360.0 / n_cols)
    a1 = np.floor(fa).astype(np.int64)
    ta = fa - a1
    fz = np.clip((np.asarray(u_cm, dtype=np.float64) - BODY_NECK_U0_CM) / BODY_NECK_U_STEP_CM, 0.0, n_rows - 1.0)
    r1 = np.minimum(np.floor(fz).astype(np.int64), n_rows - 2)
    tz = fz - r1
    wa, wz = _catmull_rom(ta), _catmull_rom(tz)
    out = np.zeros(np.broadcast(fa, fz).shape)
    for i in range(4):
        rr = np.clip(r1 + i - 1, 0, n_rows - 1)
        row = 0.0
        for j in range(4):
            row = row + wa[j] * table[rr, (a1 + j - 1) % n_cols]
        out = out + wz[i] * row
    return out


def body_neck_top_z(theta_deg: np.ndarray) -> np.ndarray:
    return _sector_lerp(_body_neck_tables()[0], theta_deg)


def body_neck_goal_r(theta_deg: np.ndarray, u_cm: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(goal, visible): the radius the RF surface takes at angle and height u under (u < 0) or over (u > 0) the body Neck
    slot's top line. visible is the cover surface (just outside the largest body's neck, held above the line at its own
    slope). goal is the same at and above the line; under it, goal dives to NECK_TUCK_CM inside the smallest body's neck
    over NECK_TUCK_RAMP_CM, so the cut edge is hidden and the RF crosses each body's neck surface once."""
    _, lo, _, cover, _ = _body_neck_tables()
    u = np.asarray(u_cm, dtype=np.float64)
    vis = sample_body_neck(cover, theta_deg, np.minimum(u, 0.0))
    # Over the line the neck surface continues straight on at its own slope (no crease where the PES surface takes over).
    slope = (vis - sample_body_neck(cover, theta_deg, np.minimum(u, 0.0) - NECK_SLOPE_SPAN_CM)) / NECK_SLOPE_SPAN_CM
    vis = vis + np.clip(slope, -NECK_SLOPE_MAX, NECK_SLOPE_MAX) * np.maximum(u, 0.0)
    inner = sample_body_neck(lo, theta_deg, u) - NECK_TUCK_CM
    t = np.clip((u + NECK_TUCK_RAMP_CM) / NECK_TUCK_RAMP_CM, 0.0, 1.0)
    s = 0.5 * t + 0.5 * _smoothstep(t)  # shallower through the middle than a smoothstep, soft at the ends
    return inner + s * (vis - inner), vis


def body_neck_normal_ue(theta_deg: np.ndarray, u_cm: np.ndarray) -> np.ndarray:
    """BT2 Neck slot surface normal (unit, UE axes) at angle and height u (held above the top line)."""
    nrm = _body_neck_tables()[4]
    th = np.asarray(theta_deg, dtype=np.float64)
    uu = np.minimum(np.asarray(u_cm, dtype=np.float64), 0.0)
    n_r, n_t, n_z = (sample_body_neck(nrm[k], th, uu) for k in range(3))
    s, c = np.sin(np.radians(th)), np.cos(np.radians(th))
    n = np.stack([n_r * s + n_t * c, n_r * c - n_t * s, n_z], axis=-1)
    return n / np.maximum(np.linalg.norm(n, axis=-1, keepdims=True), 1e-12)


def _cut_tris_by_curve(
    p: np.ndarray, attrs: list[np.ndarray], tris: np.ndarray, f: np.ndarray
) -> tuple[np.ndarray, list[np.ndarray], np.ndarray]:
    """Keep the part of the mesh where f >= 0. Triangles that cross f = 0 are split along it: each crossed edge gets one
    new vertex (shared by both triangles on it; computed from the below end so UV-seam duplicates land on the same point),
    so the new open edge is a polyline of those points, not a triangle edge. attrs interpolate linearly."""
    above = f[tris] >= 0.0
    n_above = above.sum(axis=1)
    keep_full = tris[n_above == 3]
    t1 = tris[n_above == 1]
    t2 = tris[n_above == 2]
    new_p: list[np.ndarray] = []
    new_a: list[list[np.ndarray]] = [[] for _ in attrs]
    cache: dict[tuple[int, int], int] = {}
    base = len(p)

    def cut_vertex(below: int, up: int) -> int:
        key = (below, up)
        if key not in cache:
            t = -f[below] / (f[up] - f[below])
            cache[key] = base + len(new_p)
            new_p.append(p[below] + t * (p[up] - p[below]))
            for k, a in enumerate(attrs):
                new_a[k].append(a[below] + t * (a[up] - a[below]))
        return cache[key]

    out: list[tuple[int, int, int]] = [tuple(t) for t in keep_full]
    for tri in t1:  # one vertex above: rotate so it is first
        i = int(np.nonzero(f[tri] >= 0.0)[0][0])
        a_, b_, c_ = tri[i], tri[(i + 1) % 3], tri[(i + 2) % 3]
        out.append((int(a_), cut_vertex(int(b_), int(a_)), cut_vertex(int(c_), int(a_))))
    for tri in t2:  # one vertex below: rotate so it is first
        i = int(np.nonzero(f[tri] < 0.0)[0][0])
        b_, a1, a2 = tri[i], tri[(i + 1) % 3], tri[(i + 2) % 3]
        m1, m2 = cut_vertex(int(b_), int(a1)), cut_vertex(int(b_), int(a2))
        out.append((m1, int(a1), int(a2)))
        out.append((m1, int(a2), m2))
    p2 = np.concatenate([p, np.array(new_p).reshape(-1, p.shape[1])])
    attrs2 = [np.concatenate([a, np.array(n).reshape(-1, a.shape[1])]) for a, n in zip(attrs, new_a)]
    tris2 = np.array(out, dtype=np.int64).reshape(-1, 3)
    used = np.zeros(len(p2), dtype=bool)
    used[tris2.reshape(-1)] = True
    remap = np.cumsum(used) - 1
    return p2[used], [a[used] for a in attrs2], remap[tris2]


SPLIT_ON_CM = 0.01  # _split_tris_by_curve: a vertex this close to the curve (cm) is on it, so no split piece is a sliver of a few microns


def _curve_side(f: np.ndarray) -> np.ndarray:
    """+1 / -1 / 0 (on the curve, within SPLIT_ON_CM) per vertex, for _split_tris_by_curve."""
    return np.where(np.abs(f) < SPLIT_ON_CM, 0, np.sign(f)).astype(np.int8)


def _split_tris_by_curve(
    p: np.ndarray, attrs: list[np.ndarray], tris: np.ndarray, f: np.ndarray
) -> tuple[np.ndarray, list[np.ndarray], np.ndarray]:
    """As _cut_tris_by_curve, but both sides are kept: triangles with vertices on both sides of f = 0 are split along it
    (winding kept), so the mesh gets a row of vertices on the curve (to within the error of interpolating f linearly
    along an edge). A vertex within SPLIT_ON_CM of the curve counts as on it: a triangle through it splits in two, not
    three. Vertices keep their indices (new ones are appended); the uncrossed triangles come first, in their order,
    then the split ones."""
    side = _curve_side(f)
    st = side[tris]
    crossed = (st > 0).any(axis=1) & (st < 0).any(axis=1)
    keep = tris[~crossed]
    new_p: list[np.ndarray] = []
    new_a: list[list[np.ndarray]] = [[] for _ in attrs]
    cache: dict[tuple[int, int], int] = {}
    base = len(p)

    def cut_vertex(i: int, j: int) -> int:
        below, up = (i, j) if side[i] < 0 else (j, i)  # from the below end, so UV-seam duplicates land on the same point
        key = (below, up)
        if key not in cache:
            t = -f[below] / (f[up] - f[below])
            cache[key] = base + len(new_p)
            new_p.append(p[below] + t * (p[up] - p[below]))
            for k, a in enumerate(attrs):
                new_a[k].append(a[below] + t * (a[up] - a[below]))
        return cache[key]

    out: list[tuple[int, int, int]] = []
    for tri in tris[crossed]:
        s3 = side[tri]
        if (s3 == 0).any():  # one vertex on the curve, the other two on either side: (o, a, m), (o, m, b)
            i = int(np.nonzero(s3 == 0)[0][0])
            o, a_, b_ = int(tri[i]), int(tri[(i + 1) % 3]), int(tri[(i + 2) % 3])
            m = cut_vertex(a_, b_)
            out += [(o, a_, m), (o, m, b_)]
            continue
        lone = 1 if (s3 > 0).sum() == 1 else -1  # the vertex alone on its side: (a, m_ab, m_ac), (m_ab, b, c), (m_ab, c, m_ac)
        i = int(np.nonzero(s3 == lone)[0][0])
        a_, b_, c_ = int(tri[i]), int(tri[(i + 1) % 3]), int(tri[(i + 2) % 3])
        mb, mc = cut_vertex(a_, b_), cut_vertex(a_, c_)
        out += [(a_, mb, mc), (mb, b_, c_), (mb, c_, mc)]
    p2 = np.concatenate([p, np.array(new_p).reshape(-1, p.shape[1])])
    attrs2 = [np.concatenate([a, np.array(n).reshape(-1, a.shape[1])]) for a, n in zip(attrs, new_a)]
    return p2, attrs2, np.concatenate([keep, np.array(out, dtype=np.int64).reshape(-1, 3)])


def body_neck_stub(
    pos_g: np.ndarray, nrm_g: np.ndarray, tris: np.ndarray, uv: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """End the RF face under the jaw on the body's own neck (NECK_MODE "body_neck").

    1. Inner layers: other shells' triangles that reach below the blend top (top line + blend height) are dropped when
       the main head shell covers that band all the way round (otherwise they are kept and cut and conformed like it).
    2. Cut at z_cut(theta) = top line(theta) - NECK_OVERLAP_CM along the curve (triangles split, _cut_tris_by_curve).
    3. Radial conform about the neck axis: at and under the top line the vertex takes the body-neck goal radius (the cover
       surface, just outside the largest body's neck, at the line; tucked NECK_TUCK_CM inside the smallest body's neck by
       NECK_TUCK_RAMP_CM under it, like MetaHuman's Head slot overlapping its Neck slot);
       above it the goal fades into the PES radius over the blend height (NECK_BLEND_* from the radius gap at the line), and
       vertices far from the body neck (jaw, chin, ear) are left alone (NECK_DEV_*).
    4. Normals: welded smooth normals of the new surface where it moved, PES normals above; the body neck's normals over
       the visible band (to NECK_NORMAL_BLEND_CM over the line).
    """
    p = gltf_to_ue_cm(pos_g)
    theta, dx, dy = _neck_angle_deg(p)
    z_top = body_neck_top_z(theta)
    angs = np.arange(0.0, 360.0, NECK_STUB_COVER_STEP_DEG)
    ray_d = np.stack([np.sin(np.radians(angs)), np.cos(np.radians(angs)), np.zeros(angs.size)], axis=1)
    top_a = body_neck_top_z(angs)

    # Radius gap between the PES main shell and the body neck at the top line, per angle, sets the blend height.
    labels = _mesh_shell_labels(p, tris)
    ids, counts = np.unique(labels, return_counts=True)
    main = ids[np.argmax(counts)]
    tri_lab = labels[tris[:, 0]]
    in_main = np.all(labels[tris] == tri_lab[:, None], axis=1) & (tri_lab == main)
    r_pes_top = _main_shell_ray_radius(p, tris[in_main], top_a, ray_d)
    r_vis_top = body_neck_goal_r(angs, np.zeros(angs.size))[1]
    gap = np.where(np.isfinite(r_pes_top), np.abs(r_pes_top - r_vis_top), 0.0)
    blend_a = np.clip(NECK_BLEND_PER_CM * gap, NECK_BLEND_MIN_CM, NECK_BLEND_MAX_CM)
    blend_a = np.array([np.mean(np.take(blend_a, (i - 1, i, i + 1), mode="wrap")) for i in range(angs.size)])
    blend = _sector_lerp(blend_a, theta)

    # 1. Inner layers.
    work_top = z_top + blend
    drop = ~in_main & (p[tris, 2] < work_top[tris]).any(axis=1)
    if drop.any():
        ok = True
        for k, a in enumerate(angs):
            zz = np.arange(top_a[k] - NECK_OVERLAP_CM, top_a[k] + blend_a[k] + 0.01, 0.5)
            d = np.tile(ray_d[k], (zz.size, 1))
            if not np.all(np.isfinite(_main_shell_ray_radius(p, tris[in_main], zz, d))):
                ok = False
                break
        if ok:
            tris = tris[~drop]
    used = np.zeros(len(p), dtype=bool)
    used[tris.reshape(-1)] = True
    remap = np.cumsum(used) - 1
    p, nrm_g, uv, tris = p[used], nrm_g[used], uv[used], remap[tris]
    pos0_g = pos_g[used]

    # 1b. Refine the band the cut and the tuck ramp live in, so both follow their curves (3 rounds: edges <= NECK_STUB_EDGE_CM).
    def select(a: np.ndarray, b: np.ndarray, mid: np.ndarray) -> np.ndarray:
        th_m = _neck_angle_deg(mid)[0]
        return (np.linalg.norm(b - a, axis=1) > NECK_STUB_EDGE_CM) & (mid[:, 2] - body_neck_top_z(th_m) < NECK_STUB_REFINE_TOP_CM)

    p, (nrm_g, uv, pos0_g), tris = _subdivide_neck(p, [nrm_g, uv, pos0_g], tris, select=select, rounds=3)

    # 2. Cut along z_cut(theta).
    theta, dx, dy = _neck_angle_deg(p)
    f = p[:, 2] - (body_neck_top_z(theta) - NECK_OVERLAP_CM)
    p, (nrm_g, uv, pos0_g), tris = _cut_tris_by_curve(p, [nrm_g, uv, pos0_g], tris, f)

    # 3. Conform.
    theta, dx, dy = _neck_angle_deg(p)
    r = np.hypot(dx, dy)
    z_top = body_neck_top_z(theta)
    blend = _sector_lerp(blend_a, theta)
    u = p[:, 2] - z_top
    goal, vis = body_neck_goal_r(theta, u)
    w_h = np.where(u <= 0.0, 1.0, 1.0 - _smoothstep(u / blend))
    dev = np.abs(r - vis)
    prot = np.where(u <= 0.0, 1.0, 1.0 - _smoothstep((dev - NECK_DEV_FREE_CM) / NECK_DEV_FADE_CM))
    w = w_h * prot
    r_new = r + w * (goal - r)
    scale = np.where(r > 1e-6, r_new / np.maximum(r, 1e-6), 1.0)
    q = p.copy()
    q[:, 0] = NECK_AXIS_UE_CM[0] + dx * scale
    q[:, 1] = NECK_AXIS_UE_CM[1] + dy * scale

    # 4. Normals.
    n_new = _welded_vertex_normals(ue_cm_to_gltf(q), tris)
    n_new = _blur_neck_normals(n_new, q, u < blend + 0.5)
    b = (1.0 - _smoothstep((u - blend) / 0.5))[:, None]
    nrm = nrm_g * (1.0 - b) + n_new * b
    # Over the body neck's visible band the RF takes the body neck's own normals (so its shading runs on from the neck's
    # across the seam), fading back to the stub / PES normals over NECK_NORMAL_BLEND_CM above the top line.
    n_body = body_neck_normal_ue(theta, u)[:, [0, 2, 1]]
    wn = np.where(u <= 0.0, 1.0, 1.0 - _smoothstep(u / NECK_NORMAL_BLEND_CM)) * prot
    nrm = nrm * (1.0 - wn[:, None]) + n_body * wn[:, None]
    nrm /= np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-12)
    return ue_cm_to_gltf(q), nrm, uv, tris



# ---------------------------------------------------------------------------------------------------------------------
# NECK_MODE "body_neck_bt": one shared head plus five versions of the lowest band, one per MetaHuman male body type
# (SKM_FM27_Player_Male_BT0..BT4). Tables: body_necks_bt.json (recordings/stage2_realfaces/round14/gen_body_neck_bt.py).
# ---------------------------------------------------------------------------------------------------------------------
BODY_NECK_BT_COUNT = 5
BODY_NECK_BT_JSON = "body_necks_bt.json"
BODY_NECK_BT_MATERIALS = tuple(f"FaceSkinNeckBT{k}" for k in range(BODY_NECK_BT_COUNT))
NECK_BT_HOLD_CM = 0.5           # body_neck_stub_bt: the conform is full this far over the top line
NECK_BT_PROT_RAMP_CM = 0.5      # body_neck_stub_bt: ... then the NECK_DEV_* protection ramps in over this height
NECK_BT_NAPE_THETA_DEG = (90.0, 270.0)  # body_neck_stub_bt: at the back (this theta range, faded over NECK_BT_NAPE_FADE_DEG) ...
NECK_BT_NAPE_FADE_DEG = 20.0
NECK_BT_NAPE_INNER_MAX_CM = 2.4  # ... a vertex up to this far inside the body neck gets no NECK_DEV_* protection (fading back in
NECK_BT_NAPE_INNER_FADE_CM = 0.4  # over this much more depth): it is the PES nape, which then tapers over the w_h fade instead of
                                  # dropping back to the PES radius in 0.3 cm (a lit ledge 0.5-0.8 cm over the line, 2000061414)
NECK_BT_FILL_THETA_DEG = (130.0, 230.0)  # body_neck_stub_bt nape fill: full in this theta range, fading to nothing over
NECK_BT_FILL_FADE_DEG = 20.0             # ... this much more each side (clear of the ears)
NECK_BT_FILL_U_MAX_CM = 8.0              # the occiput is looked for up to this height over the mean top line
NECK_BT_FILL_HOLLOW_CM = 0.3             # hollow kept under the hull from the top line to the occiput (the MetaHuman's own: 0.30-0.34)
NECK_BT_FILL_SOFT_CM = 0.3               # the push eases in over this much (C1 soft maximum)
NECK_BT_FILL_SIGMA_DEG = 7.5             # Gaussian smoothing of the push field across theta ...
NECK_BT_FILL_SIGMA_CM = 0.3              # ... and height
NECK_BT_FILL_SLOPE_MAX = 0.5             # over NECK_BT_HOLD_CM the back of the head widens at most this much per cm going up (27 deg; the
                                         # MetaHuman's steepest is about 0.42): a low occiput shelf is pulled in to that cone (76014900)
NECK_BT_FILL_SKIP_CM = (2.0, 2.6)        # a head whose back profile (full window, under NECK_BT_FILL_PULL_TOP_CM[1]) reaches this far outside
                                         # the cone carries a hair volume in its face mesh (23167669: 3.75, 16279486: 6.0; skull shelves
                                         # reach 1.7 at most over the 78 test heads): its fill fades out between these excesses
NECK_BT_FILL_PULL_TOP_CM = (3.0, 5.0)    # the pull fades out between these heights (a low shelf, not the skull's own width)
NECK_BT_FILL_TAPER_CM = 2.0              # the whole field fades to nothing over the top this much of the grid (no step at its edge)
NECK_BT_FILL_EDGE_CM = 0.6               # in the fill zone (window, up to NECK_BT_FILL_REFINE_U_CM over the mean top line) edges longer
NECK_BT_FILL_REFINE_U_CM = 6.0           # than this are split before the push, so the filled surface is smooth, not faceted
NECK_BT_FILL_STEP_DEG = 2.5
NECK_BT_FILL_STEP_CM = 0.1
NECK_BT_REFINE_ROUNDS = 6        # body_neck_stub_bt: edge splitting rounds (stops early once every edge in the band is short)
NECK_BT_SAME_TOL = 1e-6          # a vertex is shared by all five variants when position and normal differ by less than this
NECK_BT_COVER_JITTER_DEG = 0.3   # a coverage ray that misses the main shell is retried this far either side (grazing an edge)
NECK_BT_FILLER_UV = 1.0 / 1024.0  # a triangle whose UVs all lie within this (both ways) is flat filler (one texel)
NECK_BT_FILLER_TOP_CM = 8.0      # non-main flat filler triangles are dropped up to this far over the highest top line ...
NECK_BT_FILLER_HALF_DEG = 80.0   # ... within this angle of the back (theta 100-260: clear of the ears and mouth)
NECK_BT_DUP_SHELL_CM = 0.5       # a non-main shell whose vertices each have a main-shell vertex this close ...
NECK_BT_DUP_SHELL_UV = 0.002     # ... with UVs this close (both ways) ...
NECK_BT_DUP_SHELL_FRAC = 0.95    # ... for this fraction of its vertices is a duplicate skin layer, dropped whole (49050070's copy
                                 # strays up to 0.26 cm on 9% of its vertices around the chin; on 78 heads no other shell matches over 20%)
NECK_BT_DUP_SHELL_MIN_VERTS = 30  # smaller shells are never treated as duplicates
NECK_BT_TUCK_CM = 0.2            # body_neck_bt: under the top line the RF dives this far inside the body neck ...
NECK_BT_TUCK_RAMP_CM = 0.25      # ... over this height, so the body neck alone shows under the line (no interleaving)
NECK_BT_LIFT_U_CM = (2.5, 4.0)   # body_neck_stub_bt throat lift (_throat_lift): full from NECK_BT_HOLD_CM over the top line up to
                                 # the first height, gone by the second
NECK_BT_LIFT_CAP_CM = 1.0        # the lift is at most this (soft over +-NECK_BT_LIFT_SOFT_CM) ...
NECK_BT_LIFT_SOFT_CM = 0.25
NECK_BT_LIFT_DEPTH_CM = (2.5, 3.0)  # ... and fades out for points this far inside the target (the interior, not the neck surface)
NECK_BT_MOVED_NRM_CM = 0.05      # a vertex moved this far by the lift takes the reshaped mesh's normal, not the PES one
NECK_BT_FILL_ROUND_CM = 0.7      # nape fill: the filled back profile is Gaussian-smoothed over this height (sigma), so the cone into
                                 # the occiput has no crease (76014900's dark band, 2000061414's bands)
NECK_BT_FILL_NRM_CM = 0.05       # nape fill: a vertex moved this far takes the reshaped mesh's normal (was 0.15 until round 23)
_BODY_NECK_BT_CACHE: dict[str, Any] = {}


def _body_neck_bt_tables() -> list[tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """[(top (72,), r (rows, 72), nrm (3, rows, 72)) per body type]; lengths in cm, rows u = z - top_k from BODY_NECK_U0_CM."""
    if not _BODY_NECK_BT_CACHE:
        import base64
        from pathlib import Path

        meta = json.loads(Path(__file__).with_name(BODY_NECK_BT_JSON).read_text(encoding="utf-8"))
        rows = int(meta["rows"])
        if rows != BODY_NECK_ROWS or int(meta["n_bodies"]) != BODY_NECK_BT_COUNT or int(meta["n_theta"]) != 72:
            raise ValueError("body_necks_bt.json does not match the converter's grid")
        a = np.frombuffer(zlib.decompress(base64.b85decode(meta["blob"])), dtype="<i2").astype(np.float64)
        per = 72 + rows * 72 + 3 * rows * 72
        out = []
        for k in range(BODY_NECK_BT_COUNT):
            b = a[k * per : (k + 1) * per]
            top = b[:72] / 100.0
            r = (b[72 : 72 + rows * 72] / 100.0).reshape(rows, 72)
            nrm = (b[72 + rows * 72 :] / 1e4).reshape(3, rows, 72)
            out.append((top.copy(), r.copy(), nrm.copy()))
        _BODY_NECK_BT_CACHE["t"] = out
    return _BODY_NECK_BT_CACHE["t"]


def body_neck_bt_top_z(k: int, theta_deg: np.ndarray) -> np.ndarray:
    return _sector_lerp(_body_neck_bt_tables()[k][0], theta_deg)


def body_neck_bt_goal_r(k: int, theta_deg: np.ndarray, u_cm: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """body_neck_goal_r for body type k alone: (goal, visible) radius at angle and height u = z - top line of body k.
    visible is that body's neck surface + NECK_COVER_OUT_CM (continued over the line at its own slope); goal dives to
    NECK_BT_TUCK_CM inside the surface over NECK_BT_TUCK_RAMP_CM under the line."""
    r_tab = _body_neck_bt_tables()[k][1]
    cover = r_tab + NECK_COVER_OUT_CM
    u = np.asarray(u_cm, dtype=np.float64)
    vis = sample_body_neck(cover, theta_deg, np.minimum(u, 0.0))
    slope = (vis - sample_body_neck(cover, theta_deg, np.minimum(u, 0.0) - NECK_SLOPE_SPAN_CM)) / NECK_SLOPE_SPAN_CM
    vis = vis + np.clip(slope, -NECK_SLOPE_MAX, NECK_SLOPE_MAX) * np.maximum(u, 0.0)
    inner = sample_body_neck(r_tab, theta_deg, u) - NECK_BT_TUCK_CM
    t = np.clip((u + NECK_BT_TUCK_RAMP_CM) / NECK_BT_TUCK_RAMP_CM, 0.0, 1.0)
    s = 0.5 * t + 0.5 * _smoothstep(t)
    return inner + s * (vis - inner), vis


def body_neck_bt_normal_ue(k: int, theta_deg: np.ndarray, u_cm: np.ndarray) -> np.ndarray:
    nrm = _body_neck_bt_tables()[k][2]
    th = np.asarray(theta_deg, dtype=np.float64)
    uu = np.minimum(np.asarray(u_cm, dtype=np.float64), 0.0)
    n_r, n_t, n_z = (sample_body_neck(nrm[i], th, uu) for i in range(3))
    s, c = np.sin(np.radians(th)), np.cos(np.radians(th))
    n = np.stack([n_r * s + n_t * c, n_r * c - n_t * s, n_z], axis=-1)
    return n / np.maximum(np.linalg.norm(n, axis=-1, keepdims=True), 1e-12)


def _compact_tris(arrs: list[np.ndarray], tris: np.ndarray) -> tuple[list[np.ndarray], np.ndarray]:
    used = np.zeros(len(arrs[0]), dtype=bool)
    used[tris.reshape(-1)] = True
    remap = np.cumsum(used) - 1
    return [a[used] for a in arrs], remap[tris]


def _nape_weight(theta_deg: np.ndarray) -> np.ndarray:
    """1 at the back (NECK_BT_NAPE_THETA_DEG), fading to 0 over NECK_BT_NAPE_FADE_DEG (as in the body_neck_stub_bt conform)."""
    return _smoothstep((theta_deg - NECK_BT_NAPE_THETA_DEG[0]) / NECK_BT_NAPE_FADE_DEG) * _smoothstep(
        (NECK_BT_NAPE_THETA_DEG[1] - theta_deg) / NECK_BT_NAPE_FADE_DEG
    )


def _throat_lift(k: int, theta_deg: np.ndarray, u_cm: np.ndarray, r: np.ndarray) -> np.ndarray:
    """Outward radial lift (cm) of a point at radius r, angle theta and height u over body k's top line.

    Over NECK_BT_HOLD_CM the per-body conform fades back to the PES surface, and where the PES neck is narrower than the
    body neck the skin dipped back in just over the line, a crease along the seam (round 21: on 48 of 78 heads more than
    3 mm under the line radius, mostly under the ears and the jaw angle on BT4; 2000351894 1.9 cm). The point comes out
    to the body neck's radius at the line (continued inward at the body's own slope, never outward), at most
    NECK_BT_LIFT_CAP_CM, fading out over NECK_BT_LIFT_U_CM; not at the back, which the nape fill shapes."""
    u = np.asarray(u_cm, dtype=np.float64)
    vis0 = body_neck_bt_goal_r(k, theta_deg, np.zeros_like(u))[1]
    target = np.minimum(body_neck_bt_goal_r(k, theta_deg, u)[1], vis0)
    depth = target - r
    c, s = NECK_BT_LIFT_CAP_CM, NECK_BT_LIFT_SOFT_CM
    x = np.maximum(depth, 0.0)
    lift = np.where(x <= c - s, x, np.where(x >= c + s, c, c - (c + s - x) ** 2 / (4.0 * s)))
    u0, u1 = NECK_BT_LIFT_U_CM
    w_u = _smoothstep(u / NECK_BT_HOLD_CM) * (1.0 - _smoothstep((u - u0) / (u1 - u0)))
    d0, d1 = NECK_BT_LIFT_DEPTH_CM
    w_d = 1.0 - _smoothstep((depth - d0) / (d1 - d0))
    return lift * w_u * w_d * (1.0 - _nape_weight(theta_deg))


def _throat_lift_hair(skin: tuple[np.ndarray, np.ndarray], ph: np.ndarray, nb: int) -> np.ndarray:
    """Throat lift for hair points ph (UE cm): the most any body's skin on the ray through the point is lifted, so a beard
    is never buried (on a smaller body it can stand off the skin by up to the spread of the bodies' necks there)."""
    p_s, t_s = skin
    theta = _neck_angle_deg(ph)[0]
    tops = np.stack([body_neck_bt_top_z(k, theta) for k in range(nb)])
    out = np.zeros(len(ph))
    cand = (ph[:, 2] > tops.min(axis=0)) & (ph[:, 2] < tops.max(axis=0) + NECK_BT_LIFT_U_CM[1]) & (_nape_weight(theta) < 1.0)
    if not cand.any():
        return out
    idx = np.nonzero(cand)[0]
    a = np.radians(theta[idx])
    r_s = _main_shell_ray_radius(p_s, t_s, ph[idx, 2], np.stack([np.sin(a), np.cos(a), np.zeros(idx.size)], axis=1))
    ok = np.isfinite(r_s)
    if not ok.any():
        return out
    idx, r_s = idx[ok], r_s[ok]
    out[idx] = np.max([_throat_lift(k, theta[idx], ph[idx, 2] - tops[k, idx], r_s) for k in range(nb)], axis=0)
    return out


def _duplicate_shell_tris(p: np.ndarray, uv: np.ndarray, tris: np.ndarray, labels: np.ndarray, main: int) -> np.ndarray:
    """Triangles of duplicate skin shells. 15 of 78 sampled RealFaces heads (e.g. 2000018468, 14148163) carry a vertex-for-
    vertex copy of the head skin 0.1-0.2 mm outside it with the same UVs (49050070: a near copy). The neck drop cut that
    copy at the blend end and left its open rim 0.1-0.2 mm over the conformed main skin all round the neck (not the cause
    of 2000018468's visible line under the jaw, which UE showed unchanged without it). A shell where at least
    NECK_BT_DUP_SHELL_FRAC of the vertices have a main-shell vertex within NECK_BT_DUP_SHELL_CM with UVs within
    NECK_BT_DUP_SHELL_UV renders the same as the main shell under it, so all of it is dropped."""
    mv = np.nonzero(labels == main)[0]
    ids, counts = np.unique(labels, return_counts=True)
    dup_ids = []
    for sid, n in zip(ids, counts):
        if sid == main or n < NECK_BT_DUP_SHELL_MIN_VERTS:
            continue
        v = np.nonzero(labels == sid)[0]
        ok = np.zeros(v.size, dtype=bool)
        for s in range(0, v.size, 256):
            vv = v[s : s + 256]
            d = np.linalg.norm(p[vv][:, None, :] - p[mv][None, :, :], axis=2)
            du = np.abs(uv[vv][:, None, :] - uv[mv][None, :, :]).max(axis=2)
            ok[s : s + 256] = np.any((d < NECK_BT_DUP_SHELL_CM) & (du < NECK_BT_DUP_SHELL_UV), axis=1)
        if ok.mean() >= NECK_BT_DUP_SHELL_FRAC:
            dup_ids.append(sid)
    if not dup_ids:
        return np.zeros(len(tris), dtype=bool)
    return np.all(np.isin(labels[tris], dup_ids), axis=1)


def _main_shell_covers(p: np.ndarray, tris: np.ndarray, in_main: np.ndarray, cand: np.ndarray) -> np.ndarray:
    """For triangles tris[cand]: True where the main shell (tris[in_main]) is hit by the horizontal radial ray through each
    vertex, edge midpoint and the centroid. A ray that misses is retried NECK_BT_COVER_JITTER_DEG either side, so a ray
    grazing a main-shell edge does not count as a hole."""
    w = np.array([[1, 0, 0], [0, 1, 0], [0, 0, 1], [0.5, 0.5, 0], [0, 0.5, 0.5], [0.5, 0, 0.5], [1 / 3, 1 / 3, 1 / 3]])
    pts = np.einsum("sk,tkc->tsc", w, p[tris[cand]]).reshape(-1, 3)
    th = _neck_angle_deg(pts)[0]
    order = np.argsort(pts[:, 2], kind="stable")  # chunks of similar height keep the triangle filter tight
    hit = np.zeros(len(pts), dtype=bool)
    main_tris = tris[in_main]
    for start in range(0, len(order), 256):
        idx = order[start : start + 256]
        for jit in (0.0, -NECK_BT_COVER_JITTER_DEG, NECK_BT_COVER_JITTER_DEG):
            todo = idx[~hit[idx]]
            if todo.size == 0:
                break
            a = np.radians(th[todo] + jit)
            d = np.stack([np.sin(a), np.cos(a), np.zeros(todo.size)], axis=1)
            hit[todo] = np.isfinite(_main_shell_ray_radius(p, main_tris, pts[todo, 2], d))
    return hit.reshape(-1, w.shape[0]).all(axis=1)


def body_neck_stub_bt(
    pos_g: np.ndarray,
    nrm_g: np.ndarray,
    tris: np.ndarray,
    uv: np.ndarray,
    return_kept: bool = False,
    fill_out: dict | None = None,
) -> tuple:
    """body_neck_stub for all five body types at once: ((pos, nrm, uv, tris) shared, [band BT0..BT4 (pos, nrm, uv, tris)]),
    plus, with return_kept, the input triangles left after the layer drop (input vertex indexing).

    Inner-layer drop, refinement and cut run once on one topology (cut at the smallest top line over the bodies minus
    NECK_OVERLAP_CM; every blend ends at z_end = largest top line + the largest gap-rule blend height). Then each body's
    conform (the body_neck_stub step 3 and 4 against that body alone) gives five meshes of the same topology. A vertex is
    shared when all five agree on position and normal, a triangle when its three vertices are shared; the other triangles
    are the band. Shared vertices carry variant 0's values in every output, so the seam is bit-identical."""
    nb = BODY_NECK_BT_COUNT
    tabs = _body_neck_bt_tables()
    p = gltf_to_ue_cm(pos_g)
    theta, dx, dy = _neck_angle_deg(p)
    angs = np.arange(0.0, 360.0, NECK_STUB_COVER_STEP_DEG)
    ray_d = np.stack([np.sin(np.radians(angs)), np.cos(np.radians(angs)), np.zeros(angs.size)], axis=1)
    tops_a = np.stack([body_neck_bt_top_z(k, angs) for k in range(nb)])
    t_min_a, t_max_a = tops_a.min(axis=0), tops_a.max(axis=0)

    labels = _mesh_shell_labels(p, tris)
    ids, counts = np.unique(labels, return_counts=True)
    main = ids[np.argmax(counts)]
    tri_lab = labels[tris[:, 0]]
    in_main = np.all(labels[tris] == tri_lab[:, None], axis=1) & (tri_lab == main)
    blend_k = []
    for k in range(nb):
        r_pes_top = _main_shell_ray_radius(p, tris[in_main], tops_a[k], ray_d)
        r_vis_top = body_neck_bt_goal_r(k, angs, np.zeros(angs.size))[1]
        gap = np.where(np.isfinite(r_pes_top), np.abs(r_pes_top - r_vis_top), 0.0)
        blend_k.append(np.clip(NECK_BLEND_PER_CM * gap, NECK_BLEND_MIN_CM, NECK_BLEND_MAX_CM))
    blend_a = np.max(blend_k, axis=0)
    blend_a = np.array([np.mean(np.take(blend_a, (i - 1, i, i + 1), mode="wrap")) for i in range(angs.size)])
    z_end_a = t_max_a + blend_a

    # 1. Inner layers (as body_neck_stub, against the common blend end), decided per triangle: a non-main triangle in the
    # work zone is dropped where the main shell is hit by the radial rays through its vertices, edge midpoints and
    # centroid, and kept over a real hole in the main shell. (body_neck_stub's all-or-nothing rule kept every inner layer
    # of a head when one coverage ray missed, e.g. one grazing ray on 98017542, and the hold zone then pushed that layer out.)
    work_top = _sector_lerp(z_end_a, theta)
    drop = ~in_main & (p[tris, 2] < work_top[tris]).any(axis=1)
    # 1c. Flat filler: a non-main triangle whose three UVs sit on one texel renders one flat colour (PES grey or black
    # fill). At the back, up to NECK_BT_FILLER_TOP_CM over the top line, it goes too (2000061414: the upper part of its
    # back shell is mapped to one grey texel and shows as a grey fin under the hair).
    uvt = uv[tris]
    flat = np.all(uvt.max(axis=1) - uvt.min(axis=1) < NECK_BT_FILLER_UV, axis=1)
    cen_th = _neck_angle_deg(p[tris].mean(axis=1))[0]
    filler_top = _sector_lerp(t_max_a, theta) + NECK_BT_FILLER_TOP_CM
    drop |= ~in_main & flat & (p[tris, 2] < filler_top[tris]).any(axis=1) & (np.abs(cen_th - 180.0) <= NECK_BT_FILLER_HALF_DEG)
    if drop.any():
        drop[np.nonzero(drop)[0][~_main_shell_covers(p, tris, in_main, np.nonzero(drop)[0])]] = False
    # 1d. Duplicate skin shells go whole, whatever their height (see _duplicate_shell_tris).
    drop |= _duplicate_shell_tris(p, uv, tris, labels, main)
    if drop.any():
        tris = tris[~drop]
    kept_tris = tris.copy()  # input indexing: the surface the neck texture bake and the nape softening must sample
    (p, nrm_g, uv), tris = _compact_tris([p, nrm_g, uv], tris)

    # 1b. Refine from the lowest cut to over the highest top line.
    def select(a: np.ndarray, b: np.ndarray, mid: np.ndarray) -> np.ndarray:
        th_m = _neck_angle_deg(mid)[0]
        tops_m = np.stack([body_neck_bt_top_z(k, th_m) for k in range(nb)])
        # Long edges that reach into the band are split whatever their midpoint (a 5 cm lateral PES triangle would otherwise
        # chord across the cut and the top line), over up to NECK_BT_REFINE_ROUNDS rounds.
        reach = (np.minimum(a[:, 2], b[:, 2]) < tops_m.max(axis=0) + NECK_STUB_REFINE_TOP_CM) & (
            np.maximum(a[:, 2], b[:, 2]) > tops_m.min(axis=0) - NECK_OVERLAP_CM - NECK_STUB_EDGE_CM
        )
        zr_m = tops_m.mean(axis=0)
        fill = (_nape_fill_window(th_m) > 0.0) & (mid[:, 2] > tops_m.min(axis=0) - NECK_OVERLAP_CM) & (mid[:, 2] < zr_m + NECK_BT_FILL_REFINE_U_CM)
        # the throat lift zone, where the PES neck is inside the largest body neck (lifted vertices on long edges would facet)
        r_m = np.hypot(mid[:, 0] - NECK_AXIS_UE_CM[0], mid[:, 1] - NECK_AXIS_UE_CM[1])
        vis_m = np.max([body_neck_bt_goal_r(k, th_m, np.zeros(th_m.size))[1] for k in range(nb)], axis=0)
        lift = (_nape_weight(th_m) < 1.0) & (mid[:, 2] > tops_m.min(axis=0)) & (mid[:, 2] < tops_m.max(axis=0) + NECK_BT_LIFT_U_CM[1]) & (r_m < vis_m)
        ln = np.linalg.norm(b - a, axis=1)
        return ((ln > NECK_STUB_EDGE_CM) & reach) | ((ln > NECK_BT_FILL_EDGE_CM) & (fill | lift))

    p, (nrm_g, uv), tris = _subdivide_neck(p, [nrm_g, uv], tris, select=select, rounds=NECK_BT_REFINE_ROUNDS)

    # 2. Cut along the lowest cut line over the bodies.
    theta, dx, dy = _neck_angle_deg(p)
    t_min = np.min([body_neck_bt_top_z(k, theta) for k in range(nb)], axis=0)
    p, (nrm_g, uv), tris = _cut_tris_by_curve(p, [nrm_g, uv], tris, p[:, 2] - (t_min - NECK_OVERLAP_CM))

    # 2b. Nape fill (shared by all bodies): the PES nape narrows under a small occiput, or a low occiput overhangs right
    # over the line, so the conformed neck met it at a crease, pinch or shelf 1-4 cm over the line. The back of the head
    # is moved radially toward the MetaHuman's kind of nape (rising gently into the occiput); the per-body fade below then
    # runs from the body neck to this surface. The hair mesh gets the same displacement (fill_out["nape_fill"]).
    field = _nape_fill_field(p, tris, nb)
    if fill_out is not None:
        fill_out["nape_fill"] = field
    disp = _nape_fill_eval(field, p, nb)
    if np.any(disp != 0.0):
        p = _radial_move(p, disp)
        a = _smoothstep(np.abs(disp) / NECK_BT_FILL_NRM_CM)[:, None]
        nrm_g = nrm_g * (1.0 - a) + _welded_vertex_normals(ue_cm_to_gltf(p), tris) * a
        nrm_g /= np.maximum(np.linalg.norm(nrm_g, axis=1, keepdims=True), 1e-12)

    # 3 and 4, per body type, each on its own copy of the mesh split along that body's top line (new vertices within
    # about 0.15 mm of it): without a row of vertices on the line, a triangle chording from over it (cover radius) to the tuck under it sits up to 1 mm inside
    # the body neck at its open top edge, and the gap shows as a dark line (2000018468 under the jaw). Original vertices
    # keep their indices in every copy; the new ones are appended.
    n0 = len(p)
    tris0 = tris
    crossed = np.zeros(len(tris0), dtype=bool)
    pos_v, nrm_v, uv_v, tris_v = [], [], [], []
    for k in range(nb):
        f_k = p[:, 2] - body_neck_bt_top_z(k, _neck_angle_deg(p)[0])
        st = _curve_side(f_k)[tris0]
        crossed |= (st > 0).any(axis=1) & (st < 0).any(axis=1)
        pk, (ng_k, uv_k), tris = _split_tris_by_curve(p, [nrm_g, uv], tris0, f_k)
        theta, dx, dy = _neck_angle_deg(pk)
        r = np.hypot(dx, dy)
        z = pk[:, 2]
        z_end = _sector_lerp(z_end_a, theta)
        elig = z < z_end + 0.5
        b = (1.0 - _smoothstep((z - z_end) / 0.5))[:, None]
        top = body_neck_bt_top_z(k, theta)
        u = z - top
        goal, vis = body_neck_bt_goal_r(k, theta, u)
        # full conform up to NECK_BT_HOLD_CM over the line (no chord across the line toward a half-conformed vertex), then the fade
        w_h = np.where(u <= NECK_BT_HOLD_CM, 1.0, 1.0 - _smoothstep((u - NECK_BT_HOLD_CM) / np.maximum(z_end - top - NECK_BT_HOLD_CM, 1e-6)))
        dev = np.abs(r - vis)
        # the jaw/chin/ear protection fades in over NECK_BT_PROT_RAMP_CM above the line, so a triangle across the line is not dragged
        # inside the body neck; at the back, a nape inside the body neck (not too deep: not an inner layer) is not protected
        nape = _smoothstep((theta - NECK_BT_NAPE_THETA_DEG[0]) / NECK_BT_NAPE_FADE_DEG) * _smoothstep((NECK_BT_NAPE_THETA_DEG[1] - theta) / NECK_BT_NAPE_FADE_DEG)
        inner = (r < vis) * (1.0 - _smoothstep((dev - NECK_BT_NAPE_INNER_MAX_CM) / NECK_BT_NAPE_INNER_FADE_CM))
        prot = 1.0 - _smoothstep((dev - NECK_DEV_FREE_CM) / NECK_DEV_FADE_CM) * _smoothstep((u - NECK_BT_HOLD_CM) / NECK_BT_PROT_RAMP_CM) * (1.0 - nape * inner)
        r_new = r + w_h * prot * (goal - r)
        # 3b. Throat lift (_throat_lift): over the hold, a PES neck narrower than this body's does not dip back in.
        lift = _throat_lift(k, theta, u, r)
        r_new = np.where(lift > 0.0, np.maximum(r_new, r + lift), r_new)
        b = np.maximum(b, _smoothstep(np.abs(r_new - r) / NECK_BT_MOVED_NRM_CM)[:, None])
        scale = np.where(r > 1e-6, r_new / np.maximum(r, 1e-6), 1.0)
        q = pk.copy()
        q[:, 0] = NECK_AXIS_UE_CM[0] + dx * scale
        q[:, 1] = NECK_AXIS_UE_CM[1] + dy * scale
        n_new = _welded_vertex_normals(ue_cm_to_gltf(q), tris)
        n_new = _blur_neck_normals(n_new, q, elig)
        nrm = ng_k * (1.0 - b) + n_new * b
        n_body = body_neck_bt_normal_ue(k, theta, u)[:, [0, 2, 1]]
        wn = np.where(u <= 0.0, 1.0, 1.0 - _smoothstep(u / NECK_NORMAL_BLEND_CM)) * prot
        nrm = nrm * (1.0 - wn[:, None]) + n_body * wn[:, None]
        nrm /= np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-12)
        pos_v.append(ue_cm_to_gltf(q))
        nrm_v.append(nrm)
        uv_v.append(uv_k)
        tris_v.append(tris)

    if fill_out is not None:
        fill_out["throat"] = (p.copy(), tris0.copy())  # the skin before the per-body conform, for the hair's throat lift

    # Split. Only original vertices can be shared, and none of a triangle that any body's line crosses.
    same = np.ones(n0, dtype=bool)
    for k in range(1, nb):
        same &= np.all(np.abs(pos_v[k][:n0] - pos_v[0][:n0]) <= NECK_BT_SAME_TOL, axis=1)
        same &= np.all(np.abs(nrm_v[k][:n0] - nrm_v[0][:n0]) <= NECK_BT_SAME_TOL, axis=1)
    same[tris0[crossed].reshape(-1)] = False
    for k in range(1, nb):  # shared vertices are variant 0's, bit for bit, in every output
        pos_v[k][:n0] = np.where(same[:, None], pos_v[0][:n0], pos_v[k][:n0])
        nrm_v[k][:n0] = np.where(same[:, None], nrm_v[0][:n0], nrm_v[k][:n0])
    tri_same = same[tris0].all(axis=1)
    (s_pos, s_nrm, s_uv), s_tris = _compact_tris([pos_v[0][:n0], nrm_v[0][:n0], uv], tris0[tri_same])
    bands = []
    for k in range(nb):
        same_k = np.concatenate([same, np.zeros(len(pos_v[k]) - n0, dtype=bool)])
        (b_pos, b_nrm, b_uv), b_tris = _compact_tris([pos_v[k], nrm_v[k], uv_v[k]], tris_v[k][~same_k[tris_v[k]].all(axis=1)])
        bands.append((b_pos, b_nrm, b_uv, b_tris))
    if return_kept:
        return (s_pos, s_nrm, s_uv, s_tris), bands, kept_tris
    return (s_pos, s_nrm, s_uv, s_tris), bands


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


def _nape_fill_window(theta_deg: np.ndarray) -> np.ndarray:
    th0, th1 = NECK_BT_FILL_THETA_DEG
    fade = NECK_BT_FILL_FADE_DEG
    return _smoothstep((theta_deg - (th0 - fade)) / fade) * _smoothstep(((th1 + fade) - theta_deg) / fade)


def _radial_move(p: np.ndarray, disp: np.ndarray) -> np.ndarray:
    """p (UE cm) moved by disp (cm) along its horizontal radial direction from the neck axis."""
    rr = np.hypot(p[:, 0] - NECK_AXIS_UE_CM[0], p[:, 1] - NECK_AXIS_UE_CM[1])
    sc = np.where(rr > 1e-6, np.maximum(rr + disp, 0.0) / np.maximum(rr, 1e-6), 1.0)
    q = p.copy()
    q[:, 0] = NECK_AXIS_UE_CM[0] + (p[:, 0] - NECK_AXIS_UE_CM[0]) * sc
    q[:, 1] = NECK_AXIS_UE_CM[1] + (p[:, 1] - NECK_AXIS_UE_CM[1]) * sc
    return q


def _nape_fill_field(p: np.ndarray, tris: np.ndarray, nb: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Radial displacement grid (angles, heights over the mean top line, disp cm) for the nape fill in body_neck_stub_bt.
    Per theta in the back window, the outer profile r(u) of p (UE cm) is taken with r(0) = the mean body neck radius.
    Pull: r over the cone r(0) + NECK_BT_FILL_SLOPE_MAX * (u - NECK_BT_HOLD_CM) comes in to it (soft minimum; up to
    NECK_BT_FILL_PULL_TOP_CM). Push: the pulled profile under
    its upper hull less NECK_BT_FILL_HOLLOW_CM goes out to it (soft maximum). A head reaching NECK_BT_FILL_SKIP_CM
    outside the cone (a hair volume) is left alone. The grid is smoothed and faded at the window edges and over its top
    NECK_BT_FILL_TAPER_CM."""
    th0, th1 = NECK_BT_FILL_THETA_DEG
    fade = NECK_BT_FILL_FADE_DEG
    angs = np.arange(th0 - fade, th1 + fade + 1e-9, NECK_BT_FILL_STEP_DEG)
    us = np.arange(0.0, NECK_BT_FILL_U_MAX_CM + 1e-9, NECK_BT_FILL_STEP_CM)
    na, nu = angs.size, us.size
    d = np.stack([np.sin(np.radians(angs)), np.cos(np.radians(angs)), np.zeros(na)], axis=1)
    z_ref = np.mean([body_neck_bt_top_z(k, angs) for k in range(nb)], axis=0)
    r_anchor = np.mean([body_neck_bt_goal_r(k, angs, np.zeros(na))[1] for k in range(nb)], axis=0)
    zz = (z_ref[:, None] + us[None, :]).reshape(-1)
    r_out = _main_shell_ray_radius(p, tris, zz, np.repeat(d, nu, axis=0)).reshape(na, nu)
    w = NECK_BT_FILL_SOFT_CM
    w_th = _nape_fill_window(angs)
    disp = np.zeros((na, nu))
    excess = 0.0
    for i in range(na):
        ok = np.isfinite(r_out[i])
        ok[0] = True
        if ok.sum() < 3:
            continue
        r = np.where(ok, r_out[i], 0.0)
        r[0] = r_anchor[i]
        cone = r_anchor[i] + NECK_BT_FILL_SLOPE_MAX * np.maximum(us - NECK_BT_HOLD_CM, 0.0)
        e = r - cone
        if w_th[i] >= 1.0:
            excess = max(excess, float(np.max(np.where(ok & (us <= NECK_BT_FILL_PULL_TOP_CM[1]), e, 0.0))))
        w_pull = 1.0 - _smoothstep((us - NECK_BT_FILL_PULL_TOP_CM[0]) / (NECK_BT_FILL_PULL_TOP_CM[1] - NECK_BT_FILL_PULL_TOP_CM[0]))
        pulled = r - w_pull * np.where(e <= 0.0, 0.0, np.where(e < w, e * e / (2.0 * w), e - 0.5 * w))
        x, y = us[ok], pulled[ok]
        hx, hy = [], []
        for px, py in zip(x, y):
            while len(hx) >= 2 and (hx[-1] - hx[-2]) * (py - hy[-2]) - (hy[-1] - hy[-2]) * (px - hx[-2]) >= 0.0:
                hx.pop()
                hy.pop()
            hx.append(px)
            hy.append(py)
        e = np.interp(us, hx, hy) - NECK_BT_FILL_HOLLOW_CM - pulled
        pushed = pulled + np.where(e <= 0.0, 0.0, np.where(e < w, e * e / (2.0 * w), e - 0.5 * w))
        if NECK_BT_FILL_ROUND_CM > 0.0:
            sg = NECK_BT_FILL_ROUND_CM / NECK_BT_FILL_STEP_CM
            n = int(np.ceil(3.0 * sg))
            kern = np.exp(-0.5 * (np.arange(-n, n + 1) / sg) ** 2)
            kern /= kern.sum()
            yy = np.interp(us, us[ok], pushed[ok])
            pushed = np.where(ok, np.convolve(np.pad(yy, n, mode="edge"), kern, mode="valid"), pushed)
        dr = np.where(ok, pushed - r, 0.0)
        dr[0] = dr[1]  # the anchor row is the body, not the RF: carry the next row down
        disp[i] = dr
    sig_a = NECK_BT_FILL_SIGMA_DEG / NECK_BT_FILL_STEP_DEG
    sig_u = NECK_BT_FILL_SIGMA_CM / NECK_BT_FILL_STEP_CM
    for axis, sig in ((0, sig_a), (1, sig_u)):
        n = int(np.ceil(3.0 * sig))
        k = np.exp(-0.5 * (np.arange(-n, n + 1) / sig) ** 2)
        k /= k.sum()
        disp = np.apply_along_axis(lambda v: np.convolve(np.pad(v, n, mode="edge"), k, mode="valid"), axis, disp)
    taper = 1.0 - _smoothstep((us - (NECK_BT_FILL_U_MAX_CM - NECK_BT_FILL_TAPER_CM)) / NECK_BT_FILL_TAPER_CM)
    keep = 1.0 - _smoothstep((excess - NECK_BT_FILL_SKIP_CM[0]) / (NECK_BT_FILL_SKIP_CM[1] - NECK_BT_FILL_SKIP_CM[0]))
    return angs, us, disp * w_th[:, None] * taper[None, :] * keep


def _nape_fill_eval(field: tuple[np.ndarray, np.ndarray, np.ndarray], p: np.ndarray, nb: int) -> np.ndarray:
    """Bilinear lookup of the nape fill displacement at points p (UE cm): none outside the window or over the grid;
    under the mean top line the u = 0 row (the per-body conform overrides it there)."""
    angs, us, disp = field
    th_v = _neck_angle_deg(p)[0]
    zr_v = np.mean([body_neck_bt_top_z(k, th_v) for k in range(nb)], axis=0)
    fa = (th_v - angs[0]) / (angs[1] - angs[0])
    fu = np.clip(p[:, 2] - zr_v, 0.0, None) / (us[1] - us[0])
    inside = (fa >= 0.0) & (fa <= angs.size - 1) & (fu <= us.size - 1)
    out = np.zeros(len(p))
    if inside.any():
        a, u = fa[inside], fu[inside]
        a0 = np.minimum(np.floor(a).astype(int), angs.size - 2)
        u0 = np.minimum(np.floor(u).astype(int), us.size - 2)
        ta, tu = a - a0, u - u0
        out[inside] = (
            disp[a0, u0] * (1 - ta) * (1 - tu) + disp[a0 + 1, u0] * ta * (1 - tu)
            + disp[a0, u0 + 1] * (1 - ta) * tu + disp[a0 + 1, u0 + 1] * ta * tu
        )
    return out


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


def _blur_axis(a: np.ndarray, sigma_px: float, axis: int, wrap: bool) -> np.ndarray:
    rad = max(1, int(math.ceil(3.0 * sigma_px)))
    k = np.exp(-0.5 * (np.arange(-rad, rad + 1) / sigma_px) ** 2)
    k /= k.sum()
    mode = "wrap" if wrap else "edge"
    pad = [(0, 0)] * a.ndim
    pad[axis] = (rad, rad)
    ap = np.pad(a, pad, mode=mode)
    out = np.zeros_like(a)
    for i, w in enumerate(k):
        sl = [slice(None)] * a.ndim
        sl[axis] = slice(i, i + a.shape[axis])
        out += w * ap[tuple(sl)]
    return out


def _min_axis(a: np.ndarray, rad_px: int, axis: int, wrap: bool) -> np.ndarray:
    mode = "wrap" if wrap else "edge"
    pad = [(0, 0)] * a.ndim
    pad[axis] = (rad_px, rad_px)
    ap = np.pad(a, pad, mode=mode)
    out = np.full_like(a, np.inf)
    for i in range(2 * rad_px + 1):
        sl = [slice(None)] * a.ndim
        sl[axis] = slice(i, i + a.shape[axis])
        out = np.minimum(out, ap[tuple(sl)])
    return out


def _smooth_kit_cap_grid() -> tuple[float, np.ndarray]:
    """NECK_KIT_CAP_R_CM (99 = none -> NECK_CAP_FREE_R_CM) resampled to NECK_CAP_STEP_* (nearest cell), then eroded and
    blurred (see NECK_CAP_STEP_Z_CM). Rows start at NECK_TARGET_Z0_CM - 0.5, the lower edge of the first table row."""
    tab = np.minimum(NECK_KIT_CAP_R_CM, NECK_CAP_FREE_R_CM)
    n_rows, n_sect = tab.shape
    z0 = NECK_TARGET_Z0_CM - 0.5
    zs = z0 + np.arange(int(round(n_rows / NECK_CAP_STEP_Z_CM))) * NECK_CAP_STEP_Z_CM + 0.5 * NECK_CAP_STEP_Z_CM
    ths = np.arange(0.0, 360.0, NECK_CAP_STEP_DEG)
    row = np.clip(np.floor(zs - (NECK_TARGET_Z0_CM - 0.5)).astype(np.int64), 0, n_rows - 1)
    col = np.floor((ths + 0.5 * 360.0 / n_sect) / (360.0 / n_sect)).astype(np.int64) % n_sect
    g = tab[row][:, col]  # nearest table cell: the cell value holds over the whole cell
    g = _min_axis(g, int(round(NECK_CAP_ERODE_Z_CM / NECK_CAP_STEP_Z_CM)), 0, False)
    g = _min_axis(g, int(round(NECK_CAP_ERODE_DEG / NECK_CAP_STEP_DEG)), 1, True)
    g = _blur_axis(g, NECK_CAP_BLUR_Z_CM / NECK_CAP_STEP_Z_CM, 0, False)
    g = _blur_axis(g, NECK_CAP_BLUR_DEG / NECK_CAP_STEP_DEG, 1, True)
    return z0, g


_NECK_KIT_CAP_SMOOTH = _smooth_kit_cap_grid()


def sample_neck_kit_cap_r(theta_deg: np.ndarray, z_cm: np.ndarray) -> np.ndarray:
    """Jersey cap radius (cm): the smoothed table _NECK_KIT_CAP_SMOOTH, bilinear (angle wraps, height clamps).
    NECK_CAP_FREE_R_CM above and below the table rows (no jersey)."""
    z0, g = _NECK_KIT_CAP_SMOOTH
    n_rows, n_th = g.shape
    fa = (np.asarray(theta_deg, dtype=np.float64) % 360.0) / NECK_CAP_STEP_DEG
    a0 = np.floor(fa).astype(np.int64) % n_th
    a1 = (a0 + 1) % n_th
    ta = fa - np.floor(fa)
    fz = np.clip((np.asarray(z_cm, dtype=np.float64) - z0) / NECK_CAP_STEP_Z_CM - 0.5, 0.0, n_rows - 1.0)
    r0 = np.floor(fz).astype(np.int64)
    r1 = np.minimum(r0 + 1, n_rows - 1)
    tz = fz - r0
    return (g[r0, a0] * (1 - ta) + g[r0, a1] * ta) * (1 - tz) + (g[r1, a0] * (1 - ta) + g[r1, a1] * ta) * tz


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
    within 1 cm; the anchor is 1 cm below that (at most NECK_ANCHOR_MAX_Z_CM). Registered heads (head_registration_
    offset) have their throat on the MetaHuman's there, so the radius is only clamped to NECK_ANCHOR_CLAMP_CM
    around the MetaHuman neck radius."""
    angs = np.arange(0.0, 360.0, NECK_ANCHOR_STEP_DEG)
    zs = np.arange(150.0, 166.01, 0.25)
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
        z_top[i] = zt
    # Light circular smoothing; never raise an anchor (higher could land on the jaw).
    z_top = np.minimum(np.array([np.mean(np.take(z_top, (i - 1, i, i + 1), mode="wrap")) for i in range(angs.size)]), z_top)
    r_anc = np.zeros(angs.size)
    for i, a in enumerate(angs):
        d = np.array([[math.sin(math.radians(a)), math.cos(math.radians(a)), 0.0]])
        rr = _main_shell_ray_radius(p, main_tris, np.array([z_top[i]]), d)[0]
        rm = float(sample_neck_shape_r(np.array([a]), np.array([z_top[i]]))[0])
        r_anc[i] = np.clip(rr if np.isfinite(rr) else rm, rm - NECK_ANCHOR_CLAMP_CM, rm + NECK_ANCHOR_CLAMP_CM)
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


def _subdivide_neck(
    p: np.ndarray, attrs: list[np.ndarray], tris: np.ndarray, select: Any = None, rounds: int = NECK_SUBDIV_ROUNDS
) -> tuple[np.ndarray, list[np.ndarray], np.ndarray]:
    """Split the long edges of the front neck at their midpoints (see NECK_SUBDIV_EDGE_CM). Edges are keyed by vertex
    index pair, so the two sides of a UV seam each get their own midpoint at the same position. attrs (per-vertex
    arrays, e.g. normals and UVs) are interpolated linearly; returns the new positions, attrs and triangles. select
    (a, b, mid) -> bool mask replaces the front-neck edge choice (body-neck mode)."""
    attrs = list(attrs)
    for _ in range(rounds):
        e = np.stack([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]], axis=1)  # (T, 3, 2)
        key = np.sort(e, axis=2).reshape(-1, 2)
        uk, inv = np.unique(key, axis=0, return_inverse=True)
        inv = inv.reshape(-1)
        a, b = p[uk[:, 0]], p[uk[:, 1]]
        mid = 0.5 * (a + b)
        _, mdx, mdy = _neck_angle_deg(mid)
        off = np.abs(np.degrees(np.arctan2(mdx, mdy)))
        chin = (mid[:, 2] > NECK_SUBDIV_CHIN_Z_CM) & (mid[:, 1] > CHIN_EXCLUDE_Y_CM[0])
        split = (np.linalg.norm(b - a, axis=1) > NECK_SUBDIV_EDGE_CM) & (mid[:, 2] < NECK_SUBDIV_MAX_Z_CM) & (off < NECK_SUBDIV_MAX_DEG) & ~chin
        if select is not None:
            split = select(a, b, mid)
        if not split.any():
            break
        new_idx = np.full(uk.shape[0], -1, dtype=np.int64)
        new_idx[split] = p.shape[0] + np.arange(int(split.sum()))
        p = np.concatenate([p, mid[split]])
        attrs = [np.concatenate([x, 0.5 * (x[uk[split, 0]] + x[uk[split, 1]])]) for x in attrs]
        m = new_idx[inv].reshape(-1, 3)  # midpoint index of edges (v0,v1), (v1,v2), (v2,v0), or -1
        out: list[np.ndarray] = []
        v0, v1, v2 = tris[:, 0], tris[:, 1], tris[:, 2]
        has = m >= 0
        code = has[:, 0] * 1 + has[:, 1] * 2 + has[:, 2] * 4
        out.append(tris[code == 0])
        for c in range(1, 8):
            sel = np.nonzero(code == c)[0]
            if sel.size == 0:
                continue
            # Rotate each triangle so its split edges are (a, b) and, for two, also (b, c).
            rot = {1: 0, 2: 1, 4: 2, 3: 0, 6: 1, 5: 2, 7: 0}[c]
            r = np.stack([v0[sel], v1[sel], v2[sel]], axis=1)
            mm = m[sel]
            r = np.roll(r, -rot, axis=1)
            mm = np.roll(mm, -rot, axis=1)
            a_, b_, c_ = r[:, 0], r[:, 1], r[:, 2]
            m0, m1, m2 = mm[:, 0], mm[:, 1], mm[:, 2]
            if c == 1 or c == 2 or c == 4:  # one split edge: m0 on (a, b)
                out.append(np.stack([a_, m0, c_], axis=1))
                out.append(np.stack([m0, b_, c_], axis=1))
            elif c == 7:
                out.append(np.stack([a_, m0, m2], axis=1))
                out.append(np.stack([m0, b_, m1], axis=1))
                out.append(np.stack([m2, m1, c_], axis=1))
                out.append(np.stack([m0, m1, m2], axis=1))
            else:  # two split edges (a,b) and (b,c): m0, m1
                out.append(np.stack([m0, b_, m1], axis=1))
                out.append(np.stack([a_, m0, m1], axis=1))
                out.append(np.stack([a_, m1, c_], axis=1))
        tris = np.concatenate(out).astype(tris.dtype)
    return p, attrs, tris


def _single_neck_surface(
    p: np.ndarray, attrs: list[np.ndarray], tris: np.ndarray
) -> tuple[np.ndarray, list[np.ndarray], np.ndarray, bool]:
    """Keep only the main head shell below NECK_SINGLE_TOP_Z_CM: every other triangle that reaches below that height
    (the inner layers, skirts and edge pieces of the PES neck, stacked shells joined by radial walls) is deleted, and
    the vertices nothing uses any more are dropped. Done only when a horizontal ray from the neck axis hits the main
    shell at every NECK_SINGLE_COVER_STEP_DEG angle and NECK_SINGLE_COVER_STEP_Z_CM height from the rim up to the top of
    the deleted triangles (so the deletion opens no hole in the neck); otherwise returns the inputs and False. attrs are per-vertex arrays that follow the vertex compaction."""
    labels = _mesh_shell_labels(p, tris)
    ids, counts = np.unique(labels, return_counts=True)
    main = ids[np.argmax(counts)]
    tri_lab = labels[tris[:, 0]]
    in_main = np.all(labels[tris] == tri_lab[:, None], axis=1) & (tri_lab == main)
    drop = ~in_main & (p[tris, 2].min(axis=1) < NECK_SINGLE_TOP_Z_CM)
    if not drop.any():
        return p, attrs, tris, False
    zs = np.arange(RIM_TARGET_Z_CM + 0.2, p[tris[drop], 2].max() + 0.25, NECK_SINGLE_COVER_STEP_Z_CM)
    angs = np.arange(0.0, 360.0, NECK_SINGLE_COVER_STEP_DEG)
    zz, aa = np.meshgrid(zs, angs, indexing="ij")
    d = np.stack([np.sin(np.radians(aa.ravel())), np.cos(np.radians(aa.ravel())), np.zeros(aa.size)], axis=1)
    if not np.all(np.isfinite(_main_shell_ray_radius(p, tris[in_main], zz.ravel(), d))):
        return p, attrs, tris, False
    tris = tris[~drop]
    used = np.zeros(len(p), dtype=bool)
    used[tris.reshape(-1)] = True
    remap = np.cumsum(used) - 1
    return p[used], [a[used] for a in attrs], remap[tris], True


def _repair_neck_folds(p: np.ndarray, tris: np.ndarray, dx: np.ndarray, dy: np.ndarray, r: np.ndarray, r_new: np.ndarray) -> np.ndarray:
    """Radial conform without folds. The conform sets each vertex's radius on its own, so triangles that are steep
    in the radial direction (the walls between the PES neck layers) are sheared through themselves: their normal
    turns against its pre-conform direction. Vertices of such triangles (pre-conform area at least
    NECK_FOLD_MIN_AREA_CM2, inside NECK_FOLD_Z_CM) get their radial displacement r_new - r blended with the mean of
    their neighbours', repeatedly (at most NECK_FOLD_ITERS times, the repaired set only grows) until no triangle
    has dot(pre normal, new normal) <= NECK_FOLD_MIN_DOT. Returns the repaired radii."""
    e = np.concatenate([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]])
    e = np.unique(np.sort(e, axis=1), axis=0)
    ea = np.concatenate([e[:, 0], e[:, 1]])
    eb = np.concatenate([e[:, 1], e[:, 0]])
    deg = np.maximum(np.bincount(ea, minlength=len(p)), 1).astype(np.float64)
    zt = p[tris, 2].mean(axis=1)
    zone = (zt > NECK_FOLD_Z_CM[0]) & (zt < NECK_FOLD_Z_CM[1])
    n0 = np.cross(p[tris[:, 1]] - p[tris[:, 0]], p[tris[:, 2]] - p[tris[:, 0]])
    n0l = np.linalg.norm(n0, axis=1)
    zone &= 0.5 * n0l >= NECK_FOLD_MIN_AREA_CM2
    if not zone.any():
        return r_new
    ok = r > 1e-6
    dr = r_new - r
    sel = np.zeros(len(p), dtype=bool)
    for it in range(NECK_FOLD_ITERS):
        sc = np.where(ok, (r + dr) / np.maximum(r, 1e-6), 1.0)
        q = p.copy()
        q[:, 0] = NECK_AXIS_UE_CM[0] + dx * sc
        q[:, 1] = NECK_AXIS_UE_CM[1] + dy * sc
        n1 = np.cross(q[tris[:, 1]] - q[tris[:, 0]], q[tris[:, 2]] - q[tris[:, 0]])
        dot = (n0 * n1).sum(axis=1) / np.maximum(n0l * np.linalg.norm(n1, axis=1), 1e-12)
        bad = zone & (dot <= NECK_FOLD_MIN_DOT)
        if not bad.any():
            break
        hit = np.zeros(len(p), dtype=bool)
        hit[np.unique(tris[bad])] = True
        sel |= hit
        if it % 5 == 4:  # a fold the smoothing cannot lift: widen the repaired set by one ring
            ring = np.zeros(len(p), dtype=bool)
            ring[eb[hit[ea]]] = True
            sel |= ring
        mean = np.bincount(ea, weights=dr[eb], minlength=len(p)) / deg
        dr = np.where(sel, 0.5 * dr + 0.5 * mean, dr)
        if it >= NECK_FOLD_ITERS // 2:  # still folded: ease the offending vertices back toward the PES radius
            dr = np.where(hit, NECK_FOLD_EASE * dr, dr)
    return r + dr


def reshape_neck(
    pos_g: np.ndarray, nrm_g: np.ndarray, tris: np.ndarray, uv: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Seat the PES neck inside the MetaHuman jersey collar.

    1. Stretch the geometry below the per-angle stretch top down so the open rim reaches RIM_TARGET_Z_CM at every
       angle. The stretch eases in (f(u) = u * (1 + (k - 1) * u^2)), so geometry just below the top barely moves.
    1b. At the back, pull the main head shell's own bottom edge under the collar (MAIN_EDGE_Z_CM).
    1c. Split the long edges of the front neck (_subdivide_neck): the stretch leaves only a few rings there, too
       coarse to hold a curved throat. Returns the new UVs and triangles with the positions and normals.
    2. Conform the neck radius, then cap it inside every male jersey (NECK_KIT_CAP_R_CM). Chin vertices are left
       alone. Front and sides: the throat takes the MetaHuman neck shape (sample_neck_shape_r: concave above the
       collar, then sloping forward to the chin), shifted sideways so it meets the PES radius at the anchor just
       under the jaw (_neck_jaw_anchor); the shift fades to zero over the 4 cm under the anchor (at most down to
       1 cm under the highest collar). The anchor keeps the throat from sticking out in front of the PES under-chin,
       which sits about 2 cm behind the MetaHuman one. Back: held at the PES neck's narrowest radius
       (_neck_waist_anchor) and eased to NECK_TARGET_R_CM. This removes the trapezius flare that stuck out of the
       collar and fills the front of the collar that the raw template leaves open.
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

    # 1b2. One surface below the junction (the radial conform below cannot fold a single star-shaped sheet).
    p, (nrm_g, uv, pos_g), tris, single_surface = _single_neck_surface(p, [nrm_g, uv, pos_g], tris)
    z = p[:, 2].copy()

    # 1c. Split the long front-neck edges so the conform has vertices to shape the throat with. The original
    #     positions ride along (the normals below blend by how far each vertex moved).
    p, (nrm_g, uv, pos_g), tris = _subdivide_neck(p, [nrm_g, uv, pos_g], tris)
    z = p[:, 2].copy()
    labels = _mesh_shell_labels(p, tris)
    shell_ids, shell_counts = np.unique(labels, return_counts=True)
    is_main = labels == shell_ids[np.argmax(shell_counts)]

    # 2. Radial conform around the neck axis, then the hard jersey cap.
    theta, dx, dy = _neck_angle_deg(p)
    r = np.hypot(dx, dy)
    # The conform moves the outer surface (r_out); each inner shell layer keeps its depth under it, capped at
    # SHELL_TUCK_CM where the conform holds fully (see _shell_layer_depth).
    depth, depth_cap = _shell_layer_depth(p, tris, labels, z < NECK_WAIST_Z_CM[1] + 1.0)
    r_out = r + depth
    chin = _smoothstep((p[:, 1] - CHIN_EXCLUDE_Y_CM[0]) / (CHIN_EXCLUDE_Y_CM[1] - CHIN_EXCLUDE_Y_CM[0]))
    eligible = np.where(z < 155.0, 1.0, 1.0 - chin)
    # Front and sides: the exact MetaHuman neck surface below the anchor under the jaw. The head is registered, so
    # the PES radius at the anchor is within a few mm of the MetaHuman's at the front; where it is not (sides), the
    # difference fades out over NECK_SHAPE_FADE_CM under the anchor. The cap is the jersey only (r_env below).
    anc_z, anc_r = _neck_jaw_anchor(p, tris[np.all(is_main[tris], axis=1)])
    wz, wr = _neck_waist_anchor(p, tris)
    collar_top = _neck_collar_top_z()

    def envelope(th: np.ndarray, zz: np.ndarray) -> tuple[np.ndarray, ...]:
        """The conform target at angle th and height zz (each vertex keeps its own raw radius r_out): (r_unc, cap,
        r_env, hold, hold_b, f). r_env is a smooth function of (th, zz) where the conform holds, so the exported normals
        are taken from it (see below) rather than from the faceted triangles."""
        z_top = _sector_lerp(anc_z, th)
        r_anc = _sector_lerp(anc_r, th)
        g = 1.0 - _smoothstep((z_top - zz) / NECK_SHAPE_FADE_CM)
        r_mh = sample_neck_shape_r(th, zz)
        r_goal = r_mh + (r_anc - sample_neck_shape_r(th, z_top)) * g
        # Raw PES at the anchor height, fully anchored NECK_ANCHOR_BLEND_CM below it (no step at the anchor line).
        hold = eligible * _smoothstep((z_top - zz) / NECK_ANCHOR_BLEND_CM)
        r_front = r_out + hold * (r_goal - r_out)
        # Back and sides: hold the PES neck's narrowest radius (its waist) below the waist and ease to the MetaHuman
        # neck by 1 cm under the highest collar. The outer surface is the same function of angle and height there, so
        # the trapezius skirt and the shell edges under the ear leave no flare or ledge.
        zb_top = _sector_lerp(wz, th)
        rb_anc = _sector_lerp(wr, th)
        zb_bot = np.minimum(_sector_lerp(collar_top, th) - 1.0, zb_top - 2.5)
        w_back = _smoothstep((zb_top - zz) / np.maximum(zb_top - zb_bot, 0.5))
        hold_b = eligible * _smoothstep((zb_top - zz) / NECK_ANCHOR_BLEND_CM)
        r_back = r_out + hold_b * (rb_anc + w_back * (r_mh - rb_anc) - r_out)
        off_front = np.abs((th + 180.0) % 360.0 - 180.0)
        f = 1.0 - _smoothstep((off_front - NECK_FRONT_DEG[0]) / (NECK_FRONT_DEG[1] - NECK_FRONT_DEG[0]))
        r_unc = f * r_front + (1.0 - f) * r_back
        # Cap: the smallest male jersey (minus 0.5 cm). Down in the collar (rim and the hidden skin above it) the
        # tighter jersey-aware target applies as well: posed, the collar moves away from the neck and only that keeps
        # the rim in.
        cap = sample_neck_kit_cap_r(th, zz)
        w_rim = 1.0 - _smoothstep((zz - NECK_RIM_CAP_Z_CM[0]) / (NECK_RIM_CAP_Z_CM[1] - NECK_RIM_CAP_Z_CM[0]))
        cap = cap + w_rim * (np.minimum(cap, sample_neck_target_r(th, zz)) - cap)
        return r_unc, cap, np.minimum(r_unc, cap), hold, hold_b, f

    r_unc, cap, r_env, hold, hold_b, f = envelope(theta, z)
    held = f * hold + (1.0 - f) * hold_b
    r_new = r_env - (depth * (1.0 - held) + held * np.minimum(depth, depth_cap))
    r_new0 = r_new
    if not single_surface:  # stacked layers kept (shell coverage failed): relax the folds the radial map makes in them
        r_new = _repair_neck_folds(p, tris, dx, dy, r, r_new)
    scale = np.where(r > 1e-6, r_new / np.maximum(r, 1e-6), 1.0)
    # Shading geometry: thin inner layers (up to SHELL_SHADE_LAYER_CM deep) on the shared outer surface. Lit from
    # their own offset faces, the triangles where one layer crosses another (and the hold ramp, where an inner
    # layer is drawn out to the surface) tilted by 5-10 degrees and showed the shell outline as a bright patch.
    r_shade = r_env - np.where(depth <= SHELL_SHADE_LAYER_CM, 0.0, depth * (1.0 - held)) + (r_new - r_new0)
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
    # Where the vertex sits on the MetaHuman surface (conformed, not held back by a jersey cap) it takes that
    # surface's own smooth normal: the subdivided PES mesh has no say in the shading there.
    c_mh = (held * (1.0 - _smoothstep((r_unc - cap) / 0.3)))[:, None]
    n_mh = sample_neck_shape_normal_g(theta, z)
    nrm = nrm * (1.0 - c_mh) + n_mh * c_mh
    nrm /= np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-12)
    return new_pos_g, nrm, uv, tris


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
        "neck_fit": {"body_neck_bt": "body-neck-bt-v1", "body_neck": "body-neck-v1"}.get(NECK_MODE, "option2-v1"),
    }
    if NECK_MODE == "body_neck_bt":
        node_extras["neck_band_materials"] = list(BODY_NECK_BT_MATERIALS)
    if "META" in chunks:
        try:
            meta = json.loads(chunks["META"].decode("utf-8"))
            for key in ("neckCut", "pesEyeY", "pesNose", "yRange", "zRange"):
                if key in meta:
                    node_extras[key] = meta[key]
        except Exception:
            pass

    # Register the head (face and hair together) on the MetaHuman throat/under-chin junction before any neck work.
    face0, _, _, face_tris0 = decode_rfh_mesh(chunks["FMSH"])
    reg_dy, reg_dz, reg_found = head_registration_offset(face0, face_tris0)
    reg_g = np.array([0.0, reg_dz / 100.0, reg_dy / 100.0])  # glTF axes: x, y = UE z, z = UE y
    node_extras["head_reg_cm"] = [round(reg_dy, 3), round(reg_dz, 3)]

    bin_buf = bytearray()
    buffer_views: list[dict[str, Any]] = []
    accessors: list[dict[str, Any]] = []
    images: list[dict[str, Any]] = []
    textures: list[dict[str, Any]] = []
    materials: list[dict[str, Any]] = []
    primitives: list[dict[str, Any]] = []
    pre_cut: dict[str, Any] = {}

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
        pos64 = pos64 + reg_g
        if is_face:
            pos64 = weld_neck_cracks(pos64, uv, tris)
            if NECK_MODE == "body_neck_bt":
                # the registered RF surface after the layer drop (so a dropped shell is never sampled), for the neck
                # texture bake and the nape softening
                pre_pos, pre_uv = pos64.copy(), uv.copy()
                (pos64, nrm64, uv, tris), pre_cut["bands"], kept = body_neck_stub_bt(pos64, nrm64, tris, uv, return_kept=True, fill_out=pre_cut)
                pre_cut["face"] = (pre_pos, pre_uv, kept)
            elif NECK_MODE == "body_neck":
                pre_cut["face"] = (pos64.copy(), uv.copy(), tris.copy())  # the registered RF surface, for the neck texture bake
                pos64, nrm64, uv, tris = body_neck_stub(pos64, nrm64, tris, uv)
            else:
                pos64, nrm64, uv, tris = reshape_neck(pos64, nrm64, tris, uv)
        elif "nape_fill" in pre_cut:
            # the hair follows the skin under it (body_neck_stub_bt nape fill)
            ph = _radial_move(gltf_to_ue_cm(pos64), _nape_fill_eval(pre_cut["nape_fill"], gltf_to_ue_cm(pos64), BODY_NECK_BT_COUNT))
            if "throat" in pre_cut:
                ph = _radial_move(ph, _throat_lift_hair(pre_cut["throat"], ph, BODY_NECK_BT_COUNT))
            pos64 = ue_cm_to_gltf(ph)
        return emit_primitive(pos64, nrm64, uv, tris, mat_idx, is_face)

    def emit_primitive(
        pos64: np.ndarray, nrm64: np.ndarray, uv: np.ndarray, tris: np.ndarray, mat_idx: int, is_face: bool
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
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
    if NECK_MODE == "body_neck_bt":
        # The seams are located on the shared head plus the BT1 band (welded back together), one texture for every band.
        b_pos, _, b_uv, b_tris = pre_cut["bands"][1]
        m_pos = np.concatenate([face_pos, b_pos])
        m_uv = np.concatenate([face_uv, b_uv])
        m_tris = np.concatenate([face_tris, b_tris + len(face_pos)])
        _, first, inv = np.unique(np.concatenate([m_pos, m_uv], axis=1).astype("<f4"), axis=0, return_index=True, return_inverse=True)
        inv = inv.reshape(-1)
        face_jpeg = feather_neck_texture_seams(chunks["FTEX"], m_pos[first], m_uv[first], inv[m_tris])
    else:
        face_jpeg = feather_neck_texture_seams(chunks["FTEX"], face_pos, face_uv, face_tris)
    # Per-body bands: soften the nape detail just over the body Neck top line so the face texture fades into the smooth baked
    # neck under it (PES nape textures often end in streaks or padding there; see nape_soften.py). The bake below samples this.
    if NECK_MODE == "body_neck_bt" and "face" in pre_cut:
        try:
            from . import nape_soften
        except ImportError:
            import nape_soften

        p_s, uv_s, t_s = pre_cut["face"]
        top_s = np.mean([t[0] for t in _body_neck_bt_tables()], axis=0)
        rgb_s = np.asarray(Image.open(io.BytesIO(face_jpeg)).convert("RGB"))
        rgb_s = nape_soften.soften_nape_texture(rgb_s, gltf_to_ue_cm(p_s), uv_s, t_s, top_s)
        buf_s = io.BytesIO()
        Image.fromarray(rgb_s).save(buf_s, format="JPEG", quality=95, subsampling=0)
        face_jpeg = buf_s.getvalue()
    bv_ftex = append_bin(face_jpeg)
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

    # Body-neck BT mode: the lowest band once per male body type, same texture as the face, one material (= slot) each.
    if NECK_MODE == "body_neck_bt":
        for k, (b_pos, b_nrm, b_uv, b_tris) in enumerate(pre_cut["bands"]):
            mat_band = len(materials)
            materials.append({**materials[mat_face], "name": BODY_NECK_BT_MATERIALS[k]})
            emit_primitive(b_pos, b_nrm, b_uv, b_tris, mat_band, True)

    # Body-neck mode: the body's own Neck slot is shown with a skin texture baked from the registered RF surface (before the
    # cut, so the neck under the cut line can still be sampled) and the final face JPEG. It is the last image, with a texture
    # entry but no material (images = [face, hair?, neck]); the UE bridge builds the neck material from it.
    if NECK_MODE in ("body_neck", "body_neck_bt") and "face" in pre_cut:
        try:
            from . import neck_bake
        except ImportError:
            import neck_bake

        pos0, uv0, tris0 = pre_cut["face"]
        top_line = (
            np.mean([t[0] for t in _body_neck_bt_tables()], axis=0) if NECK_MODE == "body_neck_bt" else _body_neck_tables()[0]
        )
        face_rgb = np.asarray(Image.open(io.BytesIO(face_jpeg)).convert("RGB"))
        neck_rgb = neck_bake.bake_neck_texture(
            face_rgb, gltf_to_ue_cm(pos0), uv0, tris0, size=1024, top_line_z_cm=top_line
        )
        buf = io.BytesIO()
        Image.fromarray(neck_rgb).save(buf, format="JPEG", quality=95, subsampling=0)
        bv_neck = append_bin(buf.getvalue())
        images.append({"bufferView": bv_neck, "mimeType": "image/jpeg"})
        textures.append({"sampler": 0, "source": len(images) - 1})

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
