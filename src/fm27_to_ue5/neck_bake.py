"""Bake the RealFaces (RF) player's skin onto the MetaHuman (MH) body Neck material section.

The body Neck slot (BT2, bind pose, UE component cm) is rasterised in its UV0 space. For every covered texel the 3D
point on the MH neck is projected radially (horizontal ray from NECK_AXIS_UE_CM) onto the RF FaceSkin surface and the
RF face texture is sampled there. The RF surface is turned into a cylindrical map (angle x height -> outermost hit
radius and UV) once per head, so the per-texel work is a table lookup.

Cross-body check (recordings/stage2_realfaces/round13_bake/xbody_check.py): the Neck UV layout of BT0, BT1, BT3 and BT4
differs from BT2 by a median 2.5-5.4 px (p95 6-17 px) at 1024, so one bake fits the male bodies. FemBT2 does not.

Deterministic, numpy + PIL-free (the caller supplies the decoded face image).
"""
from __future__ import annotations

import json
import os
from typing import Any

import numpy as np

# UE imports FBX UVs with V flipped (v_ue = 1 - v_blender) and samples images with row 0 at v_ue = 0, so the image row
# of a Blender-convention v is (1 - v) * size. Set False if the UE render shows the neck upside down.
MH_UV_V_FLIP = True

_FALLBACK_AXIS_UE_CM = (0.0, 0.8)
_JSON_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mh_neck_uv.json")

CYL_Z_MIN_CM = 141.0       # cylindrical RF map: height range and resolution
CYL_Z_MAX_CM = 166.0
CYL_DZ_CM = 0.05
CYL_COLS = 1440            # 0.25 degree per column (angle 0 = front +Y, 90 = +X)
DILATE_PX = 10             # >= 8 px of edge padding, wrap-aware across the u seam
RASTER_EPS = 1e-3          # barycentric tolerance so shared triangle edges leave no pinholes
_PAIR_CHUNK = 4_000_000
SMOOTH_FREE_CM = 0.0       # depth under the body Neck slot's top line where the ramp starts (was 1.0 before round 14t)
SMOOTH_FULL_CM = 3.0       # full smoothing from this depth down (was 4.0 before round 14t)
SMOOTH_SIGMAS_PX = (0.0, 3.0, 8.0, 20.0)  # Gaussian levels the depth ramp blends between (neck texture px)
NECK_PX_CM = 0.046         # surface size of one neck texture px (measured on the MH Neck island, same both ways)
# Blend position (0 = unblurred level ... len-1 = widest) at the top line. Round 14t: the ramp starts here instead of at 0 so
# the bake meets the nape-softened face texture (nape_soften.py, which uses the same value at h = 0) without a step.
SMOOTH_TOP_T = 0.5
# u=0 / u=1 wrap seam tone match (the PES texture's left and right edges differ in tone by up to ~15 levels at the nape)
SEAM_FIX = True
SEAM_COLS_AVG = 12         # columns (0.25 deg each) either side of the seam averaged to measure the tone step
SEAM_FEATHER_DEG = 5.0     # the correction (half the step, opposite signs) fades out over this angle on each side
SEAM_SMOOTH_ROWS = 20      # the per-row step is box-averaged over +-this many rows (1 cm) so texture noise is not "corrected"

_MH_CACHE: dict[str, Any] = {}


def _mh_neck() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    if not _MH_CACHE:
        with open(_JSON_PATH, "r", encoding="utf-8") as fh:
            d = json.load(fh)
        _MH_CACHE["v"] = (
            np.asarray(d["pos"], dtype=np.float64),
            np.asarray(d["uv"], dtype=np.float64),
            np.asarray(d["tris"], dtype=np.int64),
        )
    return _MH_CACHE["v"]


def _neck_axis() -> tuple[float, float]:
    try:
        from . import rfh_to_glb as _r  # type: ignore

        return (float(_r.NECK_AXIS_UE_CM[0]), float(_r.NECK_AXIS_UE_CM[1]))
    except Exception:
        try:
            import rfh_to_glb as _r  # type: ignore

            return (float(_r.NECK_AXIS_UE_CM[0]), float(_r.NECK_AXIS_UE_CM[1]))
        except Exception:
            return _FALLBACK_AXIS_UE_CM


def _bbox_pairs(x0, x1, y0, y1):
    """Yield (tri, ix, iy) for every integer cell in each inclusive integer bbox, in chunks."""
    w = np.maximum(x1 - x0 + 1, 0)
    h = np.maximum(y1 - y0 + 1, 0)
    n = w * h
    start = 0
    ntri = len(n)
    cs = np.cumsum(n)
    while start < ntri:
        base = cs[start - 1] if start else 0
        end = int(np.searchsorted(cs, base + _PAIR_CHUNK, side="right"))
        end = min(max(end, start + 1), ntri)
        nn = n[start:end]
        tot = int(nn.sum())
        if tot:
            tri = np.repeat(np.arange(start, end), nn)
            off = np.cumsum(nn) - nn
            local = np.arange(tot) - np.repeat(off, nn)
            ww = w[tri]
            yield tri, x0[tri] + local % ww, y0[tri] + local // ww
        start = end


def _barycentric(px, py, a, b, c):
    """Barycentrics of points (px,py) in triangles a,b,c (each (n,2)); also returns |det|."""
    v0 = b - a
    v1 = c - a
    det = v0[:, 0] * v1[:, 1] - v0[:, 1] * v1[:, 0]
    ok = np.abs(det) > 1e-12
    inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
    dx = px - a[:, 0]
    dy = py - a[:, 1]
    l1 = (dx * v1[:, 1] - dy * v1[:, 0]) * inv
    l2 = (v0[:, 0] * dy - v0[:, 1] * dx) * inv
    return 1.0 - l1 - l2, l1, l2, ok


def _rasterise_neck_uv(size: int):
    """Returns (mask (size,size) bool, pts3d (size,size,3), ) for the MH Neck island in UE image space."""
    pos, uv, tris = _mh_neck()
    px = uv[:, 0] * size
    py = ((1.0 - uv[:, 1]) if MH_UV_V_FLIP else uv[:, 1]) * size
    scr = np.stack([px, py], axis=1)
    ts = scr[tris]  # (m,3,2)
    x0 = np.clip(np.floor(ts[:, :, 0].min(1)).astype(np.int64), 0, size - 1)
    x1 = np.clip(np.ceil(ts[:, :, 0].max(1)).astype(np.int64), 0, size - 1)
    y0 = np.clip(np.floor(ts[:, :, 1].min(1)).astype(np.int64), 0, size - 1)
    y1 = np.clip(np.ceil(ts[:, :, 1].max(1)).astype(np.int64), 0, size - 1)
    pts = np.zeros((size, size, 3), dtype=np.float64)
    owner = np.full((size, size), -1, dtype=np.int64)
    for tri, ix, iy in _bbox_pairs(x0, x1, y0, y1):
        cx = ix + 0.5
        cy = iy + 0.5
        t = ts[tri]
        l0, l1, l2, ok = _barycentric(cx, cy, t[:, 0], t[:, 1], t[:, 2])
        inside = ok & (l0 >= -RASTER_EPS) & (l1 >= -RASTER_EPS) & (l2 >= -RASTER_EPS)
        if not inside.any():
            continue
        tri, ix, iy, l0, l1, l2 = tri[inside], ix[inside], iy[inside], l0[inside], l1[inside], l2[inside]
        p3 = pos[tris[tri]]
        pts[iy, ix] = p3[:, 0] * l0[:, None] + p3[:, 1] * l1[:, None] + p3[:, 2] * l2[:, None]
        owner[iy, ix] = tri  # later triangles win on shared texels; deterministic
    return owner >= 0, pts


def _polar(p_ue_cm: np.ndarray, axis) -> tuple[np.ndarray, np.ndarray]:
    dx = p_ue_cm[:, 0] - axis[0]
    dy = p_ue_cm[:, 1] - axis[1]
    return np.degrees(np.arctan2(dx, dy)) % 360.0, np.hypot(dx, dy)


def _cylindrical_map(pos: np.ndarray, uv: np.ndarray, tris: np.ndarray, axis):
    """Outermost RF surface per (height row, angle column): returns (radius (R,C) nan=none, uv (R,C,2))."""
    nrow = int(round((CYL_Z_MAX_CM - CYL_Z_MIN_CM) / CYL_DZ_CM))
    ncol = CYL_COLS
    dth = 360.0 / ncol
    th, r = _polar(pos, axis)
    z = pos[:, 2]
    zt = z[tris]
    keep = (zt.max(1) >= CYL_Z_MIN_CM) & (zt.min(1) <= CYL_Z_MAX_CM) & (r[tris].min(1) > 0.2)
    tris = tris[keep]
    tht = th[tris].copy()
    wrap = (tht.max(1) - tht.min(1)) > 180.0
    tht[wrap[:, None] & (tht < 180.0)] += 360.0
    xs = tht / dth
    ys = (z[tris] - CYL_Z_MIN_CM) / CYL_DZ_CM
    x0 = np.floor(xs.min(1) - 0.5).astype(np.int64)
    x1 = np.ceil(xs.max(1) - 0.5).astype(np.int64)
    y0 = np.clip(np.floor(ys.min(1) - 0.5).astype(np.int64), 0, nrow - 1)
    y1 = np.clip(np.ceil(ys.max(1) - 0.5).astype(np.int64), 0, nrow - 1)
    rt = r[tris]
    uvt = uv[tris]
    keys, rads, uvs = [], [], []
    scr = np.stack([xs, ys], axis=2)
    for tri, ix, iy in _bbox_pairs(x0, x1, y0, y1):
        t = scr[tri]
        l0, l1, l2, ok = _barycentric(ix + 0.5, iy + 0.5, t[:, 0], t[:, 1], t[:, 2])
        inside = ok & (l0 >= -RASTER_EPS) & (l1 >= -RASTER_EPS) & (l2 >= -RASTER_EPS) & (iy >= 0)
        tri, ix, iy, l0, l1, l2 = tri[inside], ix[inside], iy[inside], l0[inside], l1[inside], l2[inside]
        rr = rt[tri, 0] * l0 + rt[tri, 1] * l1 + rt[tri, 2] * l2
        u = uvt[tri]
        uvv = u[:, 0] * l0[:, None] + u[:, 1] * l1[:, None] + u[:, 2] * l2[:, None]
        keys.append(iy * ncol + (ix % ncol))
        rads.append(rr)
        uvs.append(uvv)
    rad_map = np.full(nrow * ncol, np.nan)
    uv_map = np.zeros((nrow * ncol, 2))
    if keys:
        key = np.concatenate(keys)
        rr = np.concatenate(rads)
        uvv = np.concatenate(uvs)
        order = np.lexsort((rr, key))  # by cell, then radius ascending: last of each cell = outermost
        key, rr, uvv = key[order], rr[order], uvv[order]
        last = np.ones(len(key), dtype=bool)
        last[:-1] = key[1:] != key[:-1]
        rad_map[key[last]] = rr[last]
        uv_map[key[last]] = uvv[last]
    return rad_map.reshape(nrow, ncol), uv_map.reshape(nrow, ncol, 2)


def _fill_columns(rad: np.ndarray, uv: np.ndarray):
    """Fill empty cells from the nearest covered cell in the same angle column (up or down; below the lowest RF row
    this is the clamp to the lowest valid row). Returns (rad, uv, fill_kind) with kind 0 hit, 1 gap, 2 below, 3 above."""
    nrow, ncol = rad.shape
    have = ~np.isnan(rad)
    rows = np.arange(nrow)[:, None]
    lo = np.where(have, rows, -1)
    lo = np.maximum.accumulate(lo, axis=0)  # nearest covered row at or below index
    hi = np.where(have, rows, nrow * 2)
    hi = np.minimum.accumulate(hi[::-1], axis=0)[::-1]  # nearest covered row at or above index
    has_lo = lo >= 0
    has_hi = hi < nrow
    use_lo = has_lo & (~has_hi | ((rows - lo) <= (hi - rows)))
    src = np.where(use_lo, lo, np.where(has_hi, hi, 0))
    anycov = has_lo | has_hi
    cols = np.arange(ncol)[None, :]
    rad_f = np.where(anycov, rad[src, cols], np.nan)
    uv_f = np.where(anycov[..., None], uv[src, cols], 0.0)
    kind = np.zeros((nrow, ncol), dtype=np.int8)
    kind[~have & has_lo & has_hi] = 1
    kind[~have & ~has_lo & has_hi] = 2
    kind[~have & has_lo & ~has_hi] = 3
    kind[~anycov] = 4
    return rad_f, uv_f, kind


def _fill_empty_columns(rad: np.ndarray, uv: np.ndarray, kind: np.ndarray):
    """Columns with no hit at all take the nearest covered column (wrapping)."""
    nrow, ncol = rad.shape
    col_ok = ~np.isnan(rad).all(axis=0)
    if col_ok.all() or not col_ok.any():
        return rad, uv, kind
    idx = np.arange(ncol)
    d = np.full(ncol, ncol)
    src = np.zeros(ncol, dtype=np.int64)
    for k in range(ncol):
        if col_ok[k]:
            continue
        dd = np.abs(idx - k)
        dd = np.minimum(dd, ncol - dd)
        dd[~col_ok] = ncol * 2
        s = int(dd.argmin())
        src[k] = s
    bad = ~col_ok
    rad = rad.copy()
    uv = uv.copy()
    kind = kind.copy()
    rad[:, bad] = rad[:, src[bad]]
    uv[:, bad] = uv[:, src[bad]]
    kind[:, bad] = 5
    return rad, uv, kind


def _sample_bilinear(img: np.ndarray, uv: np.ndarray) -> np.ndarray:
    """Bilinear sample of an (H,W,3) image at glTF UVs (row 0 = top, v down), edges clamped. Returns float (n,3)."""
    h, w = img.shape[:2]
    x = np.clip(uv[:, 0] * w - 0.5, 0.0, w - 1.0)
    y = np.clip(uv[:, 1] * h - 0.5, 0.0, h - 1.0)
    x0 = np.floor(x).astype(np.int64)
    y0 = np.floor(y).astype(np.int64)
    x1 = np.minimum(x0 + 1, w - 1)
    y1 = np.minimum(y0 + 1, h - 1)
    fx = (x - x0)[:, None]
    fy = (y - y0)[:, None]
    f = img.astype(np.float32)
    top = f[y0, x0] * (1 - fx) + f[y0, x1] * fx
    bot = f[y1, x0] * (1 - fx) + f[y1, x1] * fx
    return top * (1 - fy) + bot * fy


def _dilate(img: np.ndarray, mask: np.ndarray, iters: int) -> tuple[np.ndarray, np.ndarray]:
    """Grow the covered region by `iters` px (8-neighbour mean), wrapping across the u seam, not across v."""
    rows = np.where(mask.any(axis=1))[0]
    if len(rows) == 0:
        return img, mask
    r0 = max(int(rows.min()) - iters - 1, 0)
    r1 = min(int(rows.max()) + iters + 2, mask.shape[0])
    sub = img[r0:r1].astype(np.float32).copy()
    m = mask[r0:r1].copy()
    for _ in range(iters):
        pm = np.pad(m, ((1, 1), (0, 0)))
        pm = np.pad(pm, ((0, 0), (1, 1)), mode="wrap")
        pi = np.pad(sub * m[..., None], ((1, 1), (0, 0), (0, 0)))
        pi = np.pad(pi, ((0, 0), (1, 1), (0, 0)), mode="wrap")
        acc = np.zeros_like(sub)
        cnt = np.zeros(m.shape, dtype=np.float32)
        h, w = m.shape
        for dy in (0, 1, 2):
            for dx in (0, 1, 2):
                if dy == 1 and dx == 1:
                    continue
                acc += pi[dy:dy + h, dx:dx + w]
                cnt += pm[dy:dy + h, dx:dx + w]
        new = (~m) & (cnt > 0)
        sub[new] = acc[new] / cnt[new][:, None]
        m = m | new
    out = img.astype(np.float32).copy()
    om = mask.copy()
    out[r0:r1] = sub
    om[r0:r1] = m
    return out, om


def _gauss_masked(img: np.ndarray, mask: np.ndarray, sigma_px: float) -> np.ndarray:
    """Gaussian blur of img over the mask only (normalised convolution, FFT, periodic): the colour of texels outside the
    mask never leaks in, and the mean colour of the masked texels is kept."""
    ny, nx = mask.shape
    fy = np.fft.fftfreq(ny)[:, None]
    fx = np.fft.rfftfreq(nx)[None, :]
    kern = np.exp(-2.0 * (np.pi * sigma_px) ** 2 * (fx * fx + fy * fy))
    m = mask.astype(np.float64)
    den = np.fft.irfft2(np.fft.rfft2(m) * kern, s=(ny, nx))
    out = np.zeros_like(img, dtype=np.float64)
    for c in range(img.shape[2]):
        num = np.fft.irfft2(np.fft.rfft2(img[:, :, c].astype(np.float64) * m) * kern, s=(ny, nx))
        out[:, :, c] = num / np.maximum(den, 1e-6)
    return out


def _smooth_by_depth(img: np.ndarray, mask: np.ndarray, depth_cm: np.ndarray, iy: np.ndarray, ix: np.ndarray) -> np.ndarray:
    """Seam-preserving smoothing of the island texels: none within SMOOTH_FREE_CM of the top line, rising to the widest
    Gaussian by SMOOTH_FULL_CM, so the lower and back neck lose the flat polygonal patches of the PES texture padding
    while the colour match with the RF face at the seam is untouched. Piecewise-linear blend between the levels."""
    levels = [img.astype(np.float64)] + [_gauss_masked(img, mask, s) for s in SMOOTH_SIGMAS_PX[1:]]
    top = min(SMOOTH_TOP_T, len(levels) - 1.0)
    t = top + ((len(levels) - 1.0) - top) * np.clip((depth_cm - SMOOTH_FREE_CM) / (SMOOTH_FULL_CM - SMOOTH_FREE_CM), 0.0, 1.0)
    k = np.minimum(np.floor(t).astype(np.int64), len(levels) - 2)
    f = (t - k)[:, None]
    out = img.astype(np.float64).copy()
    stack = np.stack(levels)  # (L, H, W, 3)
    out[iy, ix] = stack[k, iy, ix] * (1.0 - f) + stack[k + 1, iy, ix] * f
    return out


def _wrap_seam_correction(face_rgb: np.ndarray, uv_f: np.ndarray, kind: np.ndarray) -> np.ndarray | None:
    """Per-cell colour correction (nrow, ncol, 3) that removes the tone step where the cylindrical map crosses the face
    texture's u=0 / u=1 edge, or None when the map has no such seam. The step is measured per row from the mean colour of
    SEAM_COLS_AVG columns either side, box-smoothed over rows; each side moves half-way, fading out over SEAM_FEATHER_DEG."""
    nrow, ncol = uv_f.shape[:2]
    jump = np.abs(uv_f[:, 1:, 0] - uv_f[:, :-1, 0]) > 0.5  # (nrow, ncol-1): between column c and c+1
    jump &= (kind[:, 1:] == 0) & (kind[:, :-1] == 0)
    cnt = jump.sum(axis=0)
    if cnt.max() < 0.2 * nrow:
        return None
    cs = int(np.argmax(cnt))  # seam sits between columns cs and cs+1
    w = SEAM_COLS_AVG
    cols_l = (cs - np.arange(w)) % ncol
    cols_r = (cs + 1 + np.arange(w)) % ncol
    flat = _sample_bilinear(face_rgb, uv_f.reshape(-1, 2)).reshape(nrow, ncol, 3)
    valid = (kind == 0)
    def side_mean(cols):
        v = valid[:, cols].astype(np.float64)
        return (flat[:, cols] * v[..., None]).sum(1) / np.maximum(v.sum(1), 1.0)[:, None], v.sum(1)
    ml, nl = side_mean(cols_l)
    mr, nr = side_mean(cols_r)
    ok = (nl >= w // 2) & (nr >= w // 2) & jump[:, cs]
    delta = np.where(ok[:, None], mr - ml, 0.0)
    wgt = ok.astype(np.float64)
    ker = np.ones(2 * SEAM_SMOOTH_ROWS + 1)
    num = np.stack([np.convolve(delta[:, c], ker, mode="same") for c in range(3)], axis=1)
    den = np.convolve(wgt, ker, mode="same")
    delta = np.where((den > 0)[:, None], num / np.maximum(den, 1e-6)[:, None], 0.0)
    nf = SEAM_FEATHER_DEG / (360.0 / ncol)
    corr = np.zeros((nrow, ncol, 3))
    d = np.arange(int(nf) + 1)
    fall = 1.0 - _smoothstep01(d / nf)
    for i, f in enumerate(fall):
        corr[:, (cs - i) % ncol] += 0.5 * f * delta
        corr[:, (cs + 1 + i) % ncol] -= 0.5 * f * delta
    return corr


def _smoothstep01(t):
    t = np.clip(t, 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def bake_neck_texture(
    face_rgb: np.ndarray,
    rf_pos_ue_cm: np.ndarray,
    rf_uv: np.ndarray,
    rf_tris: np.ndarray,
    size: int = 1024,
    _info: dict | None = None,
    top_line_z_cm: np.ndarray | None = None,
) -> np.ndarray:
    """Skin texture for the MH body Neck slot (UV0, UE image space) sampled from the RF FaceSkin surface.

    face_rgb: (H,W,3) uint8 RF face texture. rf_pos_ue_cm: (N,3) FaceSkin positions, UE cm, bind pose. rf_uv: (N,2)
    glTF-convention UVs (v down). rf_tris: (M,3) indices. Returns (size,size,3) uint8; texels outside the neck island
    are the dilated edge colour, then the island mean. top_line_z_cm: (72,) height of the body Neck slot's top line per
    5 degrees (0 = front +Y); when given, the texture is smoothed by depth under it (see _smooth_by_depth).
    """
    axis = _neck_axis()
    pos = np.asarray(rf_pos_ue_cm, dtype=np.float64)
    uv = np.asarray(rf_uv, dtype=np.float64)
    tris = np.asarray(rf_tris, dtype=np.int64)

    rad_map, uv_map = _cylindrical_map(pos, uv, tris, axis)
    rad_f, uv_f, kind = _fill_columns(rad_map, uv_map)
    rad_f, uv_f, kind = _fill_empty_columns(rad_f, uv_f, kind)

    mask, pts = _rasterise_neck_uv(size)
    iy, ix = np.nonzero(mask)
    p = pts[iy, ix]
    th, _ = _polar(p, axis)
    nrow, ncol = rad_f.shape
    row = np.clip(np.floor((p[:, 2] - CYL_Z_MIN_CM) / CYL_DZ_CM).astype(np.int64), 0, nrow - 1)
    col = np.floor(th / (360.0 / ncol)).astype(np.int64) % ncol
    hit_uv = uv_f[row, col]
    cols = _sample_bilinear(face_rgb, hit_uv)
    if SEAM_FIX:
        corr = _wrap_seam_correction(face_rgb, uv_f, kind)
        if corr is not None:
            cols = np.clip(cols + corr[row, col], 0.0, 255.0)
            if _info is not None:
                _info["seam_fix_max"] = float(np.abs(corr).max())

    img = np.zeros((size, size, 3), dtype=np.float32)
    img[iy, ix] = cols
    mean = cols.mean(axis=0) if len(cols) else np.array([128.0, 128.0, 128.0])
    if top_line_z_cm is not None:
        top = np.asarray(top_line_z_cm, dtype=np.float64)
        ang = np.arange(top.size) * (360.0 / top.size)
        top_t = np.interp(th, np.r_[ang, 360.0], np.r_[top, top[0]])
        img = _smooth_by_depth(img, mask, top_t - p[:, 2], iy, ix).astype(np.float32)
        img[~mask] = 0.0
    img, covered = _dilate(img, mask, DILATE_PX)
    img[~covered] = mean
    if _info is not None:
        k = kind[row, col]
        _info.update({f"kind{i}": int((k == i).sum()) for i in range(6)})
        _info["texels"] = int(len(iy))
    return np.clip(np.rint(img), 0, 255).astype(np.uint8)
