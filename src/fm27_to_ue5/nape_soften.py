"""Soften the RealFaces face texture over the nape, above the body Neck slot's top line.

The PES nape texture is a low-resolution, horizontally stretched stubble/skin fade with block and streak fragments. Below the
top line the neck bake (neck_bake.py) blurs it by depth; above the line the face mesh shows the raw texels, so a rough
band ends at the seam. This module blurs the face texture over the back of the head, strongest at the top line (the bake's
blend position there, neck_bake.SMOOTH_TOP_T, in the same physical sigmas) and fading to nothing H_MAX_CM higher, so the two
sides meet without a step. Texels at or under the line (h < 0) are left alone: the bake blurs them.

Texture-space only: the triangles visible between the line and +H_MAX_CM (theta 90-270, with a smooth fade over FADE_DEG
at both ends) are rasterised into the texture to get each texel's height and angle; only those texels change. The blur is
a masked (nape texels only), separable, anisotropic Gaussian, periodic across the u=0/u=1 edge, sized in cm via the
measured UV density of the visible triangles (about 14 px/cm along the arc, 40 px/cm up). numpy only, deterministic.
"""
from __future__ import annotations

import numpy as np

try:
    from . import neck_bake as _nb  # type: ignore
except ImportError:  # run as a plain module from src/fm27_to_ue5
    import neck_bake as _nb  # type: ignore

H_MAX_CM = 2.0            # softening fades to nothing this far above the top line
H_MIN_CM = -1.0           # triangles down to here are rasterised as blur support (texels under the line are not changed)
THETA_RANGE_DEG = (90.0, 270.0)
FADE_DEG = 20.0
MARGIN_PX = 64


def _smoothstep(t):
    t = np.clip(t, 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _gauss_aniso_masked(img: np.ndarray, mask: np.ndarray, su: float, sv: float) -> np.ndarray:
    """Normalised-convolution Gaussian of img over mask (periodic FFT); sigmas in px along x (u) and y (v)."""
    ny, nx = mask.shape
    fy = np.fft.fftfreq(ny)[:, None]
    fx = np.fft.rfftfreq(nx)[None, :]
    kern = np.exp(-2.0 * np.pi ** 2 * ((su * fx) ** 2 + (sv * fy) ** 2))
    m = mask.astype(np.float64)
    den = np.fft.irfft2(np.fft.rfft2(m) * kern, s=(ny, nx))
    out = np.zeros(img.shape, dtype=np.float64)
    for c in range(img.shape[2]):
        num = np.fft.irfft2(np.fft.rfft2(img[:, :, c].astype(np.float64) * m) * kern, s=(ny, nx))
        out[:, :, c] = num / np.maximum(den, 1e-6)
    return out


def soften_nape_texture(
    face_rgb: np.ndarray,
    pos_ue_cm: np.ndarray,
    uv: np.ndarray,
    tris: np.ndarray,
    top_line_z_cm: np.ndarray,
    _info: dict | None = None,
) -> np.ndarray:
    """face_rgb (H,W,3) uint8 -> softened copy. pos_ue_cm (N,3): the registered RF surface before the neck cut, UE cm, bind
    pose (rfh_to_glb pre_cut['face'] positions through gltf_to_ue_cm). uv (N,2) glTF UVs (v down). tris (M,3).
    top_line_z_cm (72,): height of the body Neck slot's top line per 5 degrees, 0 = front +Y (the same array that goes to
    bake_neck_texture(top_line_z_cm=...): the mean over the five body types)."""
    face_rgb = np.asarray(face_rgb)
    hgt, wid = face_rgb.shape[:2]
    pos = np.asarray(pos_ue_cm, dtype=np.float64)
    uv = np.asarray(uv, dtype=np.float64)
    tris = np.asarray(tris, dtype=np.int64)
    top = np.asarray(top_line_z_cm, dtype=np.float64)
    axis = _nb._neck_axis()

    th, r = _nb._polar(pos, axis)
    tl = np.interp(th, np.r_[np.arange(top.size) * (360.0 / top.size), 360.0], np.r_[top, top[0]])
    h = pos[:, 2] - tl
    lo, hi = THETA_RANGE_DEG[0] - 5.0, THETA_RANGE_DEG[1] + 5.0
    ht, tt = h[tris], th[tris]
    sel = (ht.max(1) >= H_MIN_CM) & (ht.min(1) <= H_MAX_CM + 0.5) & (tt.min(1) >= lo) & (tt.max(1) <= hi) & (r[tris].min(1) > 0.5)
    if not sel.any():
        return face_rgb.copy()
    t_sel = tris[sel]
    # UV-space rasterisation: per texel height, angle
    px = uv[t_sel] * np.array([wid, hgt], dtype=np.float64)  # (m,3,2)
    x0 = np.clip(np.floor(px[:, :, 0].min(1) - 0.5).astype(np.int64), 0, wid - 1)
    x1 = np.clip(np.ceil(px[:, :, 0].max(1) - 0.5).astype(np.int64), 0, wid - 1)
    y0 = np.clip(np.floor(px[:, :, 1].min(1) - 0.5).astype(np.int64), 0, hgt - 1)
    y1 = np.clip(np.ceil(px[:, :, 1].max(1) - 0.5).astype(np.int64), 0, hgt - 1)
    hmap = np.full((hgt, wid), np.nan)
    tmap = np.zeros((hgt, wid))
    for tri, ix, iy in _nb._bbox_pairs(x0, x1, y0, y1):
        t = px[tri]
        l0, l1, l2, ok = _nb._barycentric(ix + 0.5, iy + 0.5, t[:, 0], t[:, 1], t[:, 2])
        ins = ok & (l0 >= -1e-3) & (l1 >= -1e-3) & (l2 >= -1e-3)
        tri, ix, iy, l0, l1, l2 = tri[ins], ix[ins], iy[ins], l0[ins], l1[ins], l2[ins]
        v = t_sel[tri]
        hmap[iy, ix] = h[v[:, 0]] * l0 + h[v[:, 1]] * l1 + h[v[:, 2]] * l2
        tmap[iy, ix] = th[v[:, 0]] * l0 + th[v[:, 1]] * l1 + th[v[:, 2]] * l2
    mask = ~np.isnan(hmap)
    if not mask.any():
        return face_rgb.copy()

    # UV density (px per cm) along the arc and up, median over the triangles, from the per-triangle linear map
    rm = r[t_sel].mean(1)
    thm = th[t_sel]
    d1 = np.stack([np.radians(thm[:, 1] - thm[:, 0]) * rm, h[t_sel[:, 1]] - h[t_sel[:, 0]]], axis=1)
    d2 = np.stack([np.radians(thm[:, 2] - thm[:, 0]) * rm, h[t_sel[:, 2]] - h[t_sel[:, 0]]], axis=1)
    u1, u2 = px[:, 1] - px[:, 0], px[:, 2] - px[:, 0]
    det = d1[:, 0] * d2[:, 1] - d1[:, 1] * d2[:, 0]
    uv_area = np.abs(u1[:, 0] * u2[:, 1] - u1[:, 1] * u2[:, 0])
    good = (np.abs(det) > 1e-6) & (uv_area > 0.5)  # some selected triangles have zero-size UVs: ignore them
    # M maps (arc, h) -> uv px: M @ [d1 d2] = [u1 u2]
    # D = [[d1x, d2x],[d1y, d2y]] ; D^-1 = 1/det * [[d2y, -d2x],[-d1y, d1x]]
    dinv = np.stack([np.stack([d2[:, 1], -d2[:, 0]], 1), np.stack([-d1[:, 1], d1[:, 0]], 1)], 1) / np.where(good, det, 1.0)[:, None, None]
    U = np.stack([np.stack([u1[:, 0], u2[:, 0]], 1), np.stack([u1[:, 1], u2[:, 1]], 1)], 1)  # [[u1x,u2x],[u1y,u2y]]
    M = U @ dinv  # (m,2,2): columns = d(uv px)/d(arc), d(uv px)/d(h)
    dens_arc = np.linalg.norm(M[:, :, 0], axis=1)[good]
    dens_up = np.linalg.norm(M[:, :, 1], axis=1)[good]
    dens_arc = float(np.clip(np.median(dens_arc), 4.0, 60.0)) if len(dens_arc) else 14.0
    dens_up = float(np.clip(np.median(dens_up), 10.0, 120.0)) if len(dens_up) else 40.0

    # per-texel blend position along the bake's blur levels
    sig_cm = np.asarray(_nb.SMOOTH_SIGMAS_PX, dtype=np.float64) * _nb.NECK_PX_CM
    t_top = min(float(_nb.SMOOTH_TOP_T), len(sig_cm) - 1.0)
    wth = _smoothstep((tmap - THETA_RANGE_DEG[0]) / FADE_DEG) * _smoothstep((THETA_RANGE_DEG[1] - tmap) / FADE_DEG)
    tpos = t_top * (1.0 - np.clip(hmap / H_MAX_CM, 0.0, 1.0)) * wth
    active = mask & (hmap >= 0.0) & (tpos > 1e-3)
    if not active.any():
        return face_rgb.copy()

    # rows needed (with blur margin), levels needed
    rows = np.nonzero(mask.any(1))[0]
    r0, r1 = max(int(rows.min()) - MARGIN_PX, 0), min(int(rows.max()) + MARGIN_PX + 1, hgt)
    sub = face_rgb[r0:r1].astype(np.float64)
    msub = mask[r0:r1]
    n_lv = int(np.ceil(tpos[active].max())) + 1
    levels = [sub]
    for k in range(1, n_lv):
        levels.append(_gauss_aniso_masked(sub, msub, sig_cm[k] * dens_arc, sig_cm[k] * dens_up))
    iy, ix = np.nonzero(active)
    tp = tpos[iy, ix]
    k = np.minimum(np.floor(tp).astype(np.int64), n_lv - 2) if n_lv > 1 else np.zeros_like(tp, dtype=np.int64)
    f = (tp - k)[:, None]
    stack = np.stack(levels)
    val = stack[k, iy - r0, ix] * (1.0 - f) + stack[k + 1, iy - r0, ix] * f
    out = face_rgb.copy()
    out[iy, ix] = np.clip(np.rint(val), 0, 255).astype(np.uint8)
    if _info is not None:
        _info.update(texels=int(len(iy)), dens_arc=dens_arc, dens_up=dens_up, levels=n_lv)
    return out
