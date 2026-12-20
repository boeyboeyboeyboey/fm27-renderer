"""Offline eye-opening measurement for RealFaces head GLBs (numpy + Pillow only).

Per head GLB it finds both visible eye openings as seen from the front and
computes where an eyeball of a given radius must sit so that it fills the
opening without poking through the lid skin. Output is one
``<uid>.eyes.json`` side file per head.

Method (all orthographic, along -Z, glTF space: metres, +Y up, +Z forward):
1. Rasterise the FaceSkin primitive into a front z-buffer (max z per pixel).
2. Lid reference surface = grey-scale closing of the z-buffer with a vertical
   window taller than any opening (0 horizontal extent: a horizontal window
   would bridge the nose and flag the whole eye socket), which fills any pit
   shorter than the window and leaves the smooth skin alone.
3. Opening pixels = reference z - z > threshold (or nothing hit). Connected
   components are scored by size/aspect/position; the best pair (one per side)
   wins.
4. Opening = centroid + moment-based half extents. Eyeball centre x,y = opening
   centre; z = most forward value for which the sphere stays behind every
   FaceSkin vertex and z-buffer pixel that is outside the opening mask but
   inside the sphere's projected disc (+0.05 cm margin).

Usage:
  python -I rf_eyes.py GLB_DIR OUT_DIR [--ids a,b,c] [--radius-cm 1.2]
         [--report PATH] [--sheet PATH --sheet-ids a,b,c]
"""
from __future__ import annotations

import argparse
import collections
import io
import json
import math
import os
import struct
import sys
import time

import numpy as np

# ---------------------------------------------------------------- constants
RES = 0.0004          # raster resolution, metres (0.4 mm)
WIN_X = 0.070         # raster half-width around x = 0
PIT_THRESHOLD = 0.0080    # vertex counts as lid skin if within 8 mm of the reference
CORE_DEPTH = 0.012    # deep slit core: > 12 mm behind the lid reference
CORE_MIN = 0.005      # core threshold floor for shallow-socket heads
EXT_DEPTH = 0.006     # (full-depth heads) opening extent: > core/2 behind the reference ...
EXT_MIN = 0.004       # extent threshold floor
EXT_FRAC = 0.70       # extent threshold as a fraction of the core threshold
SKIN_BAND_UNUSED = 0.015     # lid skin = within 15 mm of the lid plane (excludes unmasked
                      # deep slit ends, skull interior seen through holes)
PIXEL_SKIN_BELOW = 0.010  # ignore samples > 1 cm behind the lid (holes showing the skull interior)
BAND_MM = 1.0         # poke band: mask dilated by this many mm is exempt (set by --band-mm)
AREA_MM2 = 20.0       # eyes with poke area (outside the band) at or below this are not pulled back
NEAR_PX = 2           # lid-margin band the ball may hide: mask dilated by 2 px (+ half px ~ 1 mm)
APEX_BELOW = 0.001    # apex target: 1 mm behind the outer lid surface
SKIN_BELOW = 0.003    # outer lid skin = samples within 3 mm below the lid surface
RING_PX = 15          # lid-surface ring: up to 6 mm outside the opening ...
RING_MAXDEPTH = 0.005 # ... excluding pixels > 5 mm behind the closing reference
CLOSED_D90_MM = 9.0   # r5 only (r6 has no closed rule): closed if the head-mean opening p90 depth was below this (mm)
                      # (the r4 14.5 mm + texture rule flagged slits whose texture paints no eye; a ball
                      # behind a closed lid is hidden by the lid anyway). 18107092 (nose-bridge blob) is 8.2.
MIN_EYE_SEP = 0.018   # an opening centre closer than 1.8 cm to the face midline is not an eye (nose bridge); r6 drops
                      # such candidates before pairing. r5 full pack: real eyes are 2.08-4.28 cm off the midline.
CLOSED_TEX_CONTRAST = 18.0  # r4 texture cue; r5 no longer uses it (plain-skin textures paint no eye), kept for the report
SPUR_FACTOR = 1.5     # r5: columns taller than this x the outer-part column height are nose-side spurs; 0 = off
SPUR_EDGE = 1.25      # ... and the cut is moved outward while the column height is above this x that reference
SPUR_START = 0.35     # spurs are only looked for in the inner 65% of the mask width
GROW_PX = 6           # ... and within 6 px (2.4 mm) of the core
VCLOSE = 0.026        # vertical closing window (> tallest opening)
POKE_MARGIN = 0.0005  # 0.05 cm
EYE_X_MIN, EYE_X_MAX = 0.010, 0.060
NOSE_BAND = (0.010, 0.065)    # raster band: 1.0..6.5 cm above the nose tip
EYE_ABOVE_NOSE = (0.016, 0.050)  # opening centre 1.6..5.0 cm above nose tip (seen: 2.2..4.0)
# r7 fallback, only for heads where the search above finds no candidate on either side (139 r5 'flat caps' + 7):
# their deep pocket is 1.3-1.8 cm wide (the outer lid opening is a shallow painted surface), some sit up to 5.8 cm
# above the nose tip, and on flat-profile heads the frontmost midline point is the lips, not the nose
FB_W_MIN = 0.012      # fallback minimum opening width (strict: 1.8 cm)
FB_BAND_HI = 0.058    # fallback: opening centre up to 5.8 cm above the nose tip (strict: 5.0)
FB_IPD = (0.046, 0.085)  # fallback pair sanity: eye spacing (r6 full pack, two-eye heads: 4.66-8.42 cm)
FB_DY_MAX = 0.005     # fallback pair sanity: left/right height difference
# r8, only for heads the searches above leave without eyes (21 of 11,492, mostly because the pits of both eyes join over
# the nose bridge): the height where two eye-sized ellipses are deepest, at the usual spacing. Against 294 heads with eyes
# found by the search the height is off by 0.3 mm (median) and 4.5 mm (worst), the spacing by 1.2 mm and 3.9 mm (95%).
TWO_SPACING = 0.0301                 # eye centre to midline, median
TWO_OPENING = (0.0135, 0.0050)       # half width and half height of the opening


# ---------------------------------------------------------------- GLB reading
def load_glb(path, want_texture=False):
    b = open(path, "rb").read()
    n = struct.unpack_from("<I", b, 12)[0]
    j = json.loads(b[20:20 + n])
    off = 20 + n
    bl = struct.unpack_from("<I", b, off)[0]
    bin_ = b[off + 8:off + 8 + bl]

    def acc(i):
        a = j["accessors"][i]
        bv = j["bufferViews"][a["bufferView"]]
        ct = {5126: np.float32, 5123: np.uint16, 5125: np.uint32,
              5121: np.uint8}[a["componentType"]]
        nc = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}[a["type"]]
        o = bv.get("byteOffset", 0) + a.get("byteOffset", 0)
        arr = np.frombuffer(bin_, dtype=ct, count=a["count"] * nc, offset=o)
        return arr.reshape(a["count"], nc) if nc > 1 else arr

    for pr in j["meshes"][0]["primitives"]:
        mat = j["materials"][pr["material"]]
        if mat.get("name") != "FaceSkin":
            continue
        pos = acc(pr["attributes"]["POSITION"]).astype(np.float64)
        uv = acc(pr["attributes"]["TEXCOORD_0"]).astype(np.float64)
        tris = acc(pr["indices"]).reshape(-1, 3).astype(np.int64)
        tex = None
        if want_texture:
            from PIL import Image
            ti = mat["pbrMetallicRoughness"]["baseColorTexture"]["index"]
            im = j["images"][j["textures"][ti]["source"]]
            bv = j["bufferViews"][im["bufferView"]]
            o = bv.get("byteOffset", 0)
            tex = Image.open(io.BytesIO(bin_[o:o + bv["byteLength"]])).convert("RGB")
        return pos, tris, uv, tex
    raise ValueError("no FaceSkin primitive in " + str(path))


# ---------------------------------------------------------------- raster
def rasterise(pos, tris, uv, x0, x1, y0, y1, res):
    """Front z-buffer (max z) + interpolated uv, orthographic along -Z."""
    W = int(round((x1 - x0) / res))
    H = int(round((y1 - y0) / res))
    zb = np.full((H, W), -np.inf)
    uvb = np.zeros((H, W, 2))
    P = pos[tris]                                   # (T,3,3)
    keep = ((P[:, :, 0].max(1) >= x0) & (P[:, :, 0].min(1) <= x1) &
            (P[:, :, 1].max(1) >= y0) & (P[:, :, 1].min(1) <= y1))
    for ti in np.nonzero(keep)[0]:
        a, b, c = P[ti]
        xs = ((np.array([a[0], b[0], c[0]]) - x0) / res) - 0.5
        ys = ((y1 - np.array([a[1], b[1], c[1]])) / res) - 0.5
        i0 = max(int(math.floor(xs.min())), 0)
        i1 = min(int(math.ceil(xs.max())), W - 1)
        j0 = max(int(math.floor(ys.min())), 0)
        j1 = min(int(math.ceil(ys.max())), H - 1)
        if i1 < i0 or j1 < j0:
            continue
        d = (ys[1] - ys[2]) * (xs[0] - xs[2]) + (xs[2] - xs[1]) * (ys[0] - ys[2])
        if abs(d) < 1e-12:
            continue
        I, J = np.meshgrid(np.arange(i0, i1 + 1), np.arange(j0, j1 + 1))
        l0 = ((ys[1] - ys[2]) * (I - xs[2]) + (xs[2] - xs[1]) * (J - ys[2])) / d
        l1 = ((ys[2] - ys[0]) * (I - xs[2]) + (xs[0] - xs[2]) * (J - ys[2])) / d
        l2 = 1.0 - l0 - l1
        m = (l0 >= -1e-6) & (l1 >= -1e-6) & (l2 >= -1e-6)
        if not m.any():
            continue
        z = l0 * a[2] + l1 * b[2] + l2 * c[2]
        sub = zb[j0:j1 + 1, i0:i1 + 1]
        upd = m & (z > sub)
        if not upd.any():
            continue
        sub[upd] = z[upd]
        t = tris[ti]
        u = (l0[..., None] * uv[t[0]] + l1[..., None] * uv[t[1]]
             + l2[..., None] * uv[t[2]])
        uvb[j0:j1 + 1, i0:i1 + 1][upd] = u[upd]
    return zb, uvb


def _filt1d(a, w, axis, fn):
    """Running min/max over a window of w pixels (edge-replicated)."""
    if w <= 1:
        return a
    lo = (w - 1) // 2
    hi = w - 1 - lo
    pad = [(0, 0)] * a.ndim
    pad[axis] = (lo, hi)
    p = np.pad(a, pad, mode="edge")
    out = p
    span = 1
    # doubling: after k steps out[i] = fn(p[i .. i+span-1])
    while span * 2 <= w:
        s = [slice(None)] * a.ndim
        t = [slice(None)] * a.ndim
        n = out.shape[axis]
        s[axis] = slice(0, n - span)
        t[axis] = slice(span, n)
        out = fn(out[tuple(s)], out[tuple(t)])
        span *= 2
    if span < w:
        n = out.shape[axis]
        s = [slice(None)] * a.ndim
        t = [slice(None)] * a.ndim
        s[axis] = slice(0, n - (w - span))
        t[axis] = slice(w - span, n)
        out = fn(out[tuple(s)], out[tuple(t)])
    n = a.shape[axis]
    sl = [slice(None)] * a.ndim
    sl[axis] = slice(0, n)
    return out[tuple(sl)]


def closing(z, wy, wx):
    d = _filt1d(_filt1d(z, wy, 0, np.maximum), wx, 1, np.maximum)
    return _filt1d(_filt1d(d, wx, 1, np.minimum), wy, 0, np.minimum)


def trim_body(rows, cols):
    """Cut thin bridges: keep the widest part that survives a 7x7 opening (the
    slit; blobs near the nose are compact), re-grown by 3 px so slit tips and
    edges survive."""
    r0, c0 = rows.min() - 4, cols.min() - 4
    loc = np.zeros((rows.max() - rows.min() + 9, cols.max() - cols.min() + 9), bool)
    loc[rows - r0, cols - c0] = True
    op = open_mask(loc, 3)
    if not op.any():
        return rows, cols
    body = max(components(op), key=lambda c: c[1].max() - c[1].min())
    bm = np.zeros_like(loc)
    bm[body] = True
    keep = loc & dilate(bm, 3)
    cc = max(components(keep), key=lambda c: len(c[0]))
    return cc[0] + r0, cc[1] + c0


def trim_spur(rows, cols, outer_is_low):
    """r5: cut the nose-side lobe (inner-corner crease) off a pit mask. The lid
    slit has a roughly constant column height; the lobe is much taller. Columns
    are counted from the outer corner; the mask is cut at the first inner column
    (past SPUR_START of the width) whose 3-column mean height exceeds
    SPUR_FACTOR x the 75th percentile of the column heights over the outer 60%."""
    if SPUR_FACTOR <= 0:
        return rows, cols
    c0, c1 = int(cols.min()), int(cols.max())
    n = c1 - c0 + 1
    e = np.bincount(cols - c0, minlength=n).astype(float)
    if not outer_is_low:
        e = e[::-1]
    es = np.convolve(np.pad(e, 1, mode="edge"), np.ones(3) / 3.0, mode="valid")
    k = max(int(n * 0.6), 5)
    ref = es[:k][es[:k] > 0]
    if len(ref) == 0:
        return rows, cols
    p75 = float(np.percentile(ref, 75))
    T = SPUR_FACTOR * p75
    hi = np.nonzero(es > T)[0]
    hi = hi[hi >= int(SPUR_START * n)]
    if len(hi) == 0:
        return rows, cols
    cut = int(hi.min())                      # keep outer-ordered columns [0, cut)
    while cut > 5 and es[cut - 1] > SPUR_EDGE * p75:   # shave the lobe's ragged foot
        cut -= 1
    oc = (cols - c0) if outer_is_low else (c1 - cols)
    keep = oc < cut
    if keep.sum() < 60:
        return rows, cols
    r_, c_ = rows[keep], cols[keep]
    comp = max(components_xy(r_, c_), key=lambda t: len(t[0]))
    return comp


def trim_outer_spur(r, rows, cols, side, xm):
    """r8: cut an outer (temple-side) lobe off a pit mask before inner trim_spur.
    On shallow-socket heads the temple depression can bridge the outer corner,
    shifting cx outward, dragging lid_z backward, and exempting lower-outer skin
    from the poke check. Walks outward from the deepest valid column in the real-eye
    band (2.2-4.2 cm from midline, filtering pinholes > 1.25 * dscale) and cuts on
    either a sudden height jump (> SPUR_FACTOR * eye_h) or an outer-corner pinch
    followed by a second lobe."""
    if SPUR_FACTOR <= 0:
        return rows, cols
    outer_is_low = (side == "x_neg")
    c0, c1 = int(cols.min()), int(cols.max())
    n = c1 - c0 + 1
    if n < 15:
        return rows, cols
    e = np.bincount(cols - c0, minlength=n).astype(float)
    dmax = np.zeros(n)
    dep = r.depth[rows, cols]
    dep = np.where(np.isfinite(r.zb[rows, cols]) & (dep <= r.dscale * 1.25), dep, 0.0)
    np.maximum.at(dmax, cols - c0, dep)
    col_x = r.x0 + (np.arange(c0, c1 + 1) + 0.5) * RES
    if outer_is_low:
        e = e[::-1]
        dmax = dmax[::-1]
        col_x = col_x[::-1]
    es = np.convolve(np.pad(e, 1, mode="edge"), np.ones(3) / 3.0, mode="valid")
    ds = np.convolve(np.pad(dmax, 1, mode="edge"), np.ones(3) / 3.0, mode="valid")

    dist = np.abs(col_x - xm)
    valid = (dist >= 0.022) & (dist <= 0.042) & (es > 0)
    if not valid.any():
        valid = (dist >= MIN_EYE_SEP) & (es > 0)
    if not valid.any():
        return rows, cols
    anchor = int(np.argmax(np.where(valid, ds, -1.0)))

    lo_a, hi_a = max(0, anchor - 6), min(n, anchor + 7)
    eye_h = float(np.median(es[lo_a:hi_a]))
    if eye_h <= 0:
        return rows, cols

    cut_outer = n
    peak_h = eye_h
    min_h = es[anchor]
    min_i = anchor
    for i in range(anchor + 1, n):
        hi = es[i]
        if hi > peak_h and i <= anchor + 15:
            peak_h = hi
            min_h = hi
            min_i = i
        if hi < min_h:
            min_h = hi
            min_i = i
        if i >= anchor + 5 and hi > SPUR_FACTOR * eye_h:
            cut = i
            while cut > anchor + 3 and es[cut - 1] > SPUR_EDGE * eye_h:
                cut -= 1
            cut_outer = cut
            break
        if min_h <= 0.65 * peak_h and min_h <= 16.0 and hi >= max(1.6 * min_h, min_h + 7.5):
            cut_outer = min_i + 1
            break

    if cut_outer < n:
        ic = (c1 - cols) if outer_is_low else (cols - c0)
        keep = ic < cut_outer
        if keep.sum() >= 60:
            r_, c_ = rows[keep], cols[keep]
            comp = max(components_xy(r_, c_), key=lambda t: len(t[0]))
            if (comp[1].max() - comp[1].min()) * RES >= 0.010:
                rb, cb = trim_spur(comp[0], comp[1], outer_is_low)
                if len(rb) == len(comp[0]):
                    # Double-lobe fallback: if trim_spur returned uncut (a wide nose-bridge lobe
                    # can poison its outer-60% p75 once the outer lobe is removed), walk inward
                    # from the same eye anchor using eye_h.
                    cut_in = -1
                    for i in range(anchor - 5, -1, -1):
                        if es[i] > SPUR_FACTOR * eye_h:
                            cut_in = i
                            while cut_in < anchor - 3 and es[cut_in + 1] > SPUR_EDGE * eye_h:
                                cut_in += 1
                            break
                    if cut_in >= 0:
                        ic_c = (c1 - comp[1]) if outer_is_low else (comp[1] - c0)
                        keep_in = ic_c > cut_in
                        if keep_in.sum() >= 60:
                            comp_in = max(components_xy(comp[0][keep_in], comp[1][keep_in]), key=lambda t: len(t[0]))
                            if ((comp_in[1].max() - comp_in[1].min()) * RES >= 0.010
                                    and abs(float(px_to_xy(r, comp_in[1], comp_in[0])[0].mean()) - xm) >= MIN_EYE_SEP):
                                return comp_in
                if len(cb) and abs(float(px_to_xy(r, cb, rb)[0].mean()) - xm) >= MIN_EYE_SEP:
                    return comp
    return rows, cols


def components_xy(rows, cols):
    r0, c0 = rows.min(), cols.min()
    m = np.zeros((rows.max() - r0 + 1, cols.max() - c0 + 1), bool)
    m[rows - r0, cols - c0] = True
    return [(a + r0, b + c0) for a, b in components(m)]


def components(mask):
    """4-connected components (BFS). Returns list of (rows, cols) arrays."""
    H, W = mask.shape
    seen = np.zeros_like(mask, dtype=bool)
    out = []
    for r, c in zip(*np.nonzero(mask)):
        if seen[r, c]:
            continue
        stack = [(r, c)]
        seen[r, c] = True
        rr, cc = [], []
        while stack:
            y, x = stack.pop()
            rr.append(y)
            cc.append(x)
            for ny, nx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
                if 0 <= ny < H and 0 <= nx < W and mask[ny, nx] and not seen[ny, nx]:
                    seen[ny, nx] = True
                    stack.append((ny, nx))
        out.append((np.array(rr), np.array(cc)))
    return out


def open_mask(mask, k=1):
    """Binary opening with a (2k+1)^2 box (removes 1-2 px slivers)."""
    def er(m):
        o = m.copy()
        for dy in range(-k, k + 1):
            for dx in range(-k, k + 1):
                o &= np.roll(np.roll(m, dy, 0), dx, 1)
        return o

    def di(m):
        o = m.copy()
        for dy in range(-k, k + 1):
            for dx in range(-k, k + 1):
                o |= np.roll(np.roll(m, dy, 0), dx, 1)
        return o
    return di(er(mask))


# ---------------------------------------------------------------- analysis
class Raster:
    pass


def nose_tip_y(pos):
    """y of the nose tip: forward-most vertex near the midline, searched in a
    band above the mesh's lower cut (every head is cut at the same neck y)."""
    ymin = pos[:, 1].min()
    m = (np.abs(pos[:, 0]) < 0.012) & (pos[:, 1] > ymin + 0.02) & (pos[:, 1] < ymin + 0.11)
    k = int(np.argmax(np.where(m, pos[:, 2], -9.0)))
    return float(pos[k, 1])


def nose_tip_y_protrusion(pos):
    """r7 fallback nose tip: the midline point that sticks out furthest beyond the cheeks (2.5-3.5 cm out),
    in the same band as nose_tip_y. On flat-profile heads the frontmost point is the lips or brow, not the nose."""
    ymin = pos[:, 1].min()
    best = None
    for y in np.arange(ymin + 0.02, ymin + 0.11, 0.0025):
        band = np.abs(pos[:, 1] - y) < 0.00125
        mid = band & (np.abs(pos[:, 0]) < 0.012)
        ch = band & (np.abs(pos[:, 0]) > 0.025) & (np.abs(pos[:, 0]) < 0.035)
        if not mid.any() or ch.sum() < 2:
            continue
        p = pos[mid, 2].max() - np.median(pos[ch, 2])
        if best is None or p > best[0]:
            best = (p, float(y))
    return best[1] if best else nose_tip_y(pos)


def make_raster(pos, tris, uv, ny=None):
    ny = nose_tip_y(pos) if ny is None else ny
    r = Raster()
    r.ny = ny
    r.x0, r.x1, r.y0, r.y1 = -WIN_X, WIN_X, ny + NOSE_BAND[0], ny + NOSE_BAND[1]
    r.zb, r.uvb = rasterise(pos, tris, uv, r.x0, r.x1, r.y0, r.y1, RES)
    r.tris, r.uv = tris, uv
    return r


def px_to_xy(r, cols, rows):
    return r.x0 + (cols + 0.5) * RES, r.y1 - (rows + 0.5) * RES


def find_openings(r, w_min=0.018, band_hi=None):
    """Return list of candidate dicts for each side, plus the pit mask."""
    zb = r.zb
    hit = np.isfinite(zb)
    zfill = np.where(hit, zb, np.nanmin(np.where(hit, zb, np.nan)) - 0.05)
    H, W = zb.shape
    wy = int(round(VCLOSE / RES))
    ref = closing(zfill, wy, 1)
    depth = ref - zfill
    # eye-zone depth scale: shallow-socket heads have 6-10 mm openings instead
    # of 20-40 mm slits, so scale the thresholds to the deepest pits in the zone
    zone_y = (r.y1 - (np.arange(H) + 0.5) * RES) - r.ny
    zone_x = r.x0 + (np.arange(W) + 0.5) * RES
    band_hi = EYE_ABOVE_NOSE[1] if band_hi is None else band_hi
    zone = ((zone_y >= EYE_ABOVE_NOSE[0]) & (zone_y <= band_hi))[:, None] &            ((np.abs(zone_x) >= EYE_X_MIN) & (np.abs(zone_x) <= EYE_X_MAX))[None, :]
    if not zone.any():  # eye zone outside the raster (only with a moved nose tip): no candidates
        return {"x_neg": [], "x_pos": []}
    dscale = float(np.percentile(depth[zone], 99.5))
    core_d = min(max(0.5 * dscale, CORE_MIN), CORE_DEPTH)
    ext_d = max(EXT_FRAC * core_d, EXT_MIN)
    r.core_d, r.ext_d, r.dscale = core_d, ext_d, dscale
    core = open_mask(depth > core_d, 1)
    grown = _filt1d(_filt1d(core.astype(np.uint8), 2 * GROW_PX + 1, 0, np.maximum),
                    2 * GROW_PX + 1, 1, np.maximum).astype(bool)
    pit = open_mask(grown & (depth > ext_d), 1)
    r.ref = ref
    r.depth = depth
    r.pit = pit
    cands = {"x_neg": [], "x_pos": []}
    for rows, cols in components(pit):
        if len(rows) < 60:
            continue
        rows, cols = trim_body(rows, cols)
        n = len(rows)
        if n < 60:
            continue
        xs, ys = px_to_xy(r, cols, rows)
        w = xs.max() - xs.min()
        h = ys.max() - ys.min()
        cx, cy = xs.mean(), ys.mean()
        if not (EYE_X_MIN <= abs(cx) <= EYE_X_MAX):
            continue
        if not (EYE_ABOVE_NOSE[0] <= cy - r.ny <= band_hi):
            continue
        if not (w_min <= w <= 0.060 and 0.004 <= h <= 0.030 and w / h >= 1.3):
            continue
        area = n * RES * RES
        side = "x_neg" if cx < 0 else "x_pos"
        cands[side].append(dict(rows=rows, cols=cols, area=area, cx=cx, cy=cy, w=w, h=h))
    return cands


def pick_pair(cands):
    """Choose one candidate per side; prefer large area, matching height."""
    best = {"x_neg": None, "x_pos": None}
    L, R = cands["x_neg"], cands["x_pos"]
    if L and R:
        bs = None
        for a in L:
            for b in R:
                pen = (abs(a["cy"] - b["cy"]) * 100.0 * 2.0
                       + abs(abs(a["cx"]) - abs(b["cx"])) * 100.0
                       - 8.0 * math.sqrt(a["area"] * b["area"]) * 100.0)
                if bs is None or pen < bs:
                    bs = pen
                    best = {"x_neg": a, "x_pos": b}
    else:
        for side in best:
            if cands[side]:
                best[side] = max(cands[side], key=lambda c: c["area"])
    return best


def fit_opening(r, cand):
    """Moment-based ellipse (axis-aligned half extents) + angle."""
    xs, ys = px_to_xy(r, cand["cols"], cand["rows"])
    # centre weighted by depth^2: the dark slit dominates, shallow lid-fold
    # pixels that leak into the mask barely move it
    w = np.maximum(r.depth[cand["rows"], cand["cols"]], 1e-6) ** 2
    cx, cy = float((w * xs).sum() / w.sum()), float((w * ys).sum() / w.sum())
    cov = np.cov(np.stack([xs - xs.mean(), ys - ys.mean()]))
    a = 2.0 * math.sqrt(max(cov[0, 0], 1e-12))
    b = 2.0 * math.sqrt(max(cov[1, 1], 1e-12))
    ev, evec = np.linalg.eigh(cov)
    ang = math.degrees(math.atan2(evec[1, 1], evec[0, 1]))
    if ang > 90:
        ang -= 180
    if ang < -90:
        ang += 180
    ri, ci = int(round((r.y1 - cy) / RES - 0.5)), int(round((cx - r.x0) / RES - 0.5))
    # lid front depth: median reference z on the ring just outside the mask
    return dict(cx=cx, cy=cy, a=a, b=b, angle_deg=ang)


def dilate(m, k):
    return _filt1d(_filt1d(m.astype(np.uint8), 2 * k + 1, 0, np.maximum),
                   2 * k + 1, 1, np.maximum).astype(bool)


def midline_s(r):
    """Face midline from mirror symmetry of the z-buffer. Returns s such that
    column i mirrors to column s - i (x_mid = x0 + (s/2 + 0.5) * RES). Uses the
    median |z(i) - z(s-i)| over 1.0..5.5 cm either side, so it does not depend
    on the eyes being detected."""
    zb = np.where(np.isfinite(r.zb), r.zb, np.nan)
    H, W = zb.shape
    ci = np.arange(W)
    best, bs = None, W - 1
    for s in range(W - 1 - 30, W - 1 + 31):
        j = s - ci
        dist = np.abs(ci - s / 2.0) * RES
        v = (j >= 0) & (j < W) & (dist >= 0.010) & (dist <= 0.055)
        d = float(np.nanmedian(np.abs(zb[:, ci[v]] - zb[:, j[v]])))
        if best is None or d < best:
            best, bs = d, s
    return bs


def build_eye(r, pos, cand, radius):
    """Fit the opening and place the sphere. Apex target = outer lid surface
    - APEX_BELOW; pulled back only as far as needed to stay POKE_MARGIN behind
    outer lid skin samples (z-buffer pixels and vertices) inside the disc."""
    H, W = r.zb.shape
    fit = fit_opening(r, cand)
    mask = np.zeros((H, W), bool)
    mask[cand["rows"], cand["cols"]] = True
    dep = r.depth[cand["rows"], cand["cols"]]
    d90 = float(np.percentile(dep, 90))
    ref_med = float(np.median(r.ref[cand["rows"], cand["cols"]]))
    near = dilate(mask, NEAR_PX)                 # mask + its steep boundary (~1 mm)
    ring = dilate(mask, RING_PX) & ~near & np.isfinite(r.zb) & (r.depth <= RING_MAXDEPTH)
    if ring.sum() >= 30:
        lid = float(np.median(r.zb[ring]))
    else:
        lid = ref_med
    cx, cy = fit["cx"], fit["cy"]
    c0 = max(int(math.floor((cx - radius - r.x0) / RES)), 0)
    c1 = min(int(math.ceil((cx + radius - r.x0) / RES)), W - 1)
    r0 = max(int(math.floor((r.y1 - (cy + radius)) / RES)), 0)
    r1 = min(int(math.ceil((r.y1 - (cy - radius)) / RES)), H - 1)
    # --- r2 placement: apex = outer lid - 0.1 cm, pulled back to stay POKE_MARGIN
    # behind outer-skin samples (coarse z-buffer pixels within SKIN_BELOW of the
    # lid surface and outside the mask + 0.8 mm, plus vertices on the same rule).
    JJ, II = np.meshgrid(np.arange(r0, r1 + 1), np.arange(c0, c1 + 1), indexing="ij")
    px = r.x0 + (II + 0.5) * RES
    py = r.y1 - (JJ + 0.5) * RES
    zz = r.zb[r0:r1 + 1, c0:c1 + 1]
    selc = (((px - cx) ** 2 + (py - cy) ** 2) < radius ** 2) & np.isfinite(zz) &            ~near[r0:r1 + 1, c0:c1 + 1] & (zz >= lid - SKIN_BELOW)
    ax, ay, az = [px[selc]], [py[selc]], [zz[selc]]
    sel = ((pos[:, 0] - cx) ** 2 + (pos[:, 1] - cy) ** 2) < radius ** 2
    vx, vy, vz = pos[sel, 0], pos[sel, 1], pos[sel, 2]
    ci = np.clip(np.floor((vx - r.x0) / RES).astype(int), 0, W - 1)
    ri = np.clip(np.floor((r.y1 - vy) / RES).astype(int), 0, H - 1)
    ok = ~near[ri, ci] & (vz >= lid - SKIN_BELOW)
    ax.append(vx[ok]); ay.append(vy[ok]); az.append(vz[ok])
    ax, ay, az = np.concatenate(ax), np.concatenate(ay), np.concatenate(az)
    sph = np.sqrt(np.maximum(radius ** 2 - ((ax - cx) ** 2 + (ay - cy) ** 2), 0.0))
    cz_apex = lid - APEX_BELOW - radius
    bound, lim_xy, lim_z = "apex", (cx, cy), lid
    cz = cz_apex
    if len(az):
        lim = az - POKE_MARGIN - sph
        k = int(np.argmin(lim))
        if lim[k] < cz_apex:
            cz, bound, lim_xy, lim_z = float(lim[k]), "skin", (float(ax[k]), float(ay[k])), float(az[k])
    cz_r2 = float(cz)
    # --- r4 poke check: fine (0.2 mm) front-view samples outside the mask dilated
    # by BAND_MM; poke area = sphere-in-front-of-skin samples. Pull back only if
    # the area exceeds AREA_MM2, and only as far as needed to get under it.
    xf0, xf1 = r.x0 + c0 * RES, r.x0 + (c1 + 1) * RES
    yf1, yf0 = r.y1 - r0 * RES, r.y1 - (r1 + 1) * RES
    fres = RES / 2.0
    mf = np.repeat(np.repeat(mask[r0:r1 + 1, c0:c1 + 1], 2, 0), 2, 1)
    zf = rasterise(pos, r.tris, r.uv, xf0, xf1, yf0, yf1, fres)[0]
    FX, FY = np.meshgrid(xf0 + (np.arange(zf.shape[1]) + 0.5) * fres,
                         yf1 - (np.arange(zf.shape[0]) + 0.5) * fres)
    d2f = (FX - cx) ** 2 + (FY - cy) ** 2
    base = (d2f < radius ** 2) & np.isfinite(zf) & (zf >= lid - PIXEL_SKIN_BELOW)
    sphf = np.sqrt(np.maximum(radius ** 2 - d2f, 0.0))
    pix_mm2 = (fres * 1000.0) ** 2
    def viol(band_mm, cz_):
        nb = int(round(band_mm / (fres * 1000.0)))
        outside = base & ~dilate(mf, nb)
        return (cz_ + sphf - zf)[outside]            # >0 where the ball is in front of skin
    area_r2 = {f"{b:.1f}": r4(float((viol(b, cz_r2) > 0).sum() * pix_mm2)) for b in (1.0, 1.5, 2.0)}
    v = viol(BAND_MM, cz_r2)
    allowed = int(AREA_MM2 / pix_mm2)
    if (v > 0).sum() > allowed:
        vs = np.sort(v)[::-1]
        cz = cz_r2 - float(vs[allowed])
        bound = "poke"
        lim_xy, lim_z = (cx, cy), lid
    if len(az):
        margin = float(np.min(az - (cz + sph)))
    else:
        margin = 9.99
    # independent check on a grid offset by 0.15 mm
    off = 1.5e-4
    zq = rasterise(pos, r.tris, r.uv, xf0 + off, xf1 + off, yf0 - off, yf1 - off, fres)[0]
    QX, QY = FX + off, FY - off
    qc = np.clip(np.floor((QX - r.x0) / RES).astype(int), 0, W - 1)
    qr = np.clip(np.floor((r.y1 - QY) / RES).astype(int), 0, H - 1)
    nbq = int(round(BAND_MM / (fres * 1000.0)))
    bandq = dilate(mask, max(int(round(BAND_MM / (RES * 1000.0))), 0))
    d2q = (QX - cx) ** 2 + (QY - cy) ** 2
    frontq = cz + np.sqrt(np.maximum(radius ** 2 - d2q, 0.0))
    poke_px = int(((d2q < radius ** 2) & np.isfinite(zq) & ~bandq[qr, qc] & (zq >= lid - PIXEL_SKIN_BELOW) & (frontq > zq)).sum())
    poke_area_check = poke_px * pix_mm2
    # visible opening in the column through the eye centre (cm rel. to centre)
    col = min(max(int(round((cx - r.x0) / RES - 0.5)), 0), W - 1)
    rin = np.nonzero(mask[:, col])[0]
    if len(rin) == 0:
        cs = np.nonzero(mask.any(0))[0]
        col = int(cs[np.argmin(np.abs(cs - col))])
        rin = np.nonzero(mask[:, col])[0]
    top_cm = (r.y1 - rin.min() * RES - cy) * 100.0
    bot_cm = (r.y1 - (rin.max() + 1) * RES - cy) * 100.0
    rowi = np.arange(H)[:, None]
    rmin = np.where(mask, rowi, 10 ** 6).min(0)
    rmax = np.where(mask, rowi, -1).max(0)
    anyc = mask.any(0)
    maxh_cm = float((rmax[anyc] - rmin[anyc] + 1).max() * RES * 100.0)
    xs, ys = px_to_xy(r, cand["cols"], cand["rows"])
    d = np.hypot(xs - cx, ys - cy)
    tex_std, tex_contrast = tex_stats(r, cand, ring)
    return dict(cand=cand, poke_px=poke_px, poke_area_check=poke_area_check, area_r2=area_r2,
                cz_r2=cz_r2, moved_r2=float(cz - cz_r2), open_top_cm=float(top_cm), open_bot_cm=float(bot_cm),
                open_maxh_cm=maxh_cm, tex_std=tex_std, tex_contrast=tex_contrast, fit=fit, mask=mask, cz=float(cz), lid_z=lid, lid_ref=ref_med,
                cz_r1b=ref_med - radius - APEX_BELOW, bound=bound, lim_xy=lim_xy, lim_z=lim_z,
                margin=margin, cov=float((d <= radius).mean()),
                d95=float(np.percentile(d, 95)), dmax=float(d.max()), d90=d90,
                front_behind=lid - (cz + radius), moved=float(cz - (ref_med - radius - APEX_BELOW)),
                n_skin=int(len(az)), mirrored=False)


def tex_stats(r, cand, ring):
    """Face-texture cue for closed lids: std of luma inside the opening mask and
    mean colour distance (0-255 RGB) between mask and the surrounding lid ring.
    Painted open eyes have sclera/iris/lash contrast; closed-lid faces have skin."""
    if getattr(r, "texa", None) is None:
        return 0.0, 0.0
    ta = r.texa
    def col(rows, cols):
        u = r.uvb[rows, cols]
        tu = np.clip((u[:, 0] * ta.shape[1]).astype(int), 0, ta.shape[1] - 1)
        tv = np.clip((u[:, 1] * ta.shape[0]).astype(int), 0, ta.shape[0] - 1)
        return ta[tv, tu].astype(float)
    cm = col(cand["rows"], cand["cols"])
    luma = cm @ np.array([0.299, 0.587, 0.114])
    rr, cc = np.nonzero(ring)
    if len(rr) < 30:
        return float(luma.std()), 0.0
    cr = col(rr, cc)
    return float(luma.std()), float(np.linalg.norm(cm.mean(0) - cr.mean(0)))


def eyes_at_usual_spacing(pos, tris, uv, radius):
    """Both eyes where two ellipses at the usual spacing are deepest against their rim: (raster, {side: eye}) or (None, {})."""
    best = None
    for ny in (nose_tip_y(pos), nose_tip_y_protrusion(pos)):
        r = make_raster(pos, tris, uv, ny=ny)
        find_openings(r)                                        # fills depth and ref, which build_eye reads
        xm = r.x0 + (midline_s(r) / 2.0 + 0.5) * RES
        rows, cols = np.mgrid[0:r.zb.shape[0], 0:r.zb.shape[1]]
        xs, ys = px_to_xy(r, cols, rows)
        depth = np.where(np.isfinite(r.depth), r.depth, 0.0).clip(0.0, 0.010)
        across = (np.abs(np.abs(xs - xm) - TWO_SPACING) / TWO_OPENING[0]) ** 2
        for y in r.y1 - (np.arange(18, r.zb.shape[0] - 18) + 0.5) * RES:
            size = np.sqrt(across + ((ys - y) / TWO_OPENING[1]) ** 2)
            score = depth[size <= 1.0].mean() - 0.5 * depth[(size > 1.12) & (size <= 1.35)].mean()
            if best is None or score > best[0]:
                best = (score, y, xm, r)
    _, y, xm, r = best
    rows, cols = np.mgrid[0:r.zb.shape[0], 0:r.zb.shape[1]]
    xs, ys = px_to_xy(r, cols, rows)
    built = {}
    for side, cx in (("x_neg", xm - TWO_SPACING), ("x_pos", xm + TWO_SPACING)):
        k = (((xs - cx) / TWO_OPENING[0]) ** 2 + ((ys - y) / TWO_OPENING[1]) ** 2 <= 1.0) & np.isfinite(r.zb)
        if k.sum() < 60:
            return None, {}
        cand = dict(rows=rows[k], cols=cols[k], area=float(k.sum()) * RES * RES, cx=cx, cy=y,
                    w=2 * TWO_OPENING[0], h=2 * TWO_OPENING[1])
        built[side] = build_eye(r, pos, cand, radius)
    return r, built


def mirror_cand(r, cand, s):
    W = r.zb.shape[1]
    cols = s - cand["cols"]
    ok = (cols >= 0) & (cols < W)
    rows, cols = cand["rows"][ok], cols[ok]
    xs, ys = px_to_xy(r, cols, rows)
    return dict(rows=rows, cols=cols, area=len(rows) * RES * RES, cx=float(xs.mean()),
                cy=float(ys.mean()), w=float(xs.max() - xs.min()), h=float(ys.max() - ys.min()))


def gltf_to_ue_cm(p):
    return [p[0] * 100.0, p[2] * 100.0, p[1] * 100.0]


def r4(v):
    return round(float(v) + 0.0, 4)


def _candidates(r, w_min=0.018, band_hi=None):
    """find_openings plus the r6 midline rule. Returns (cands, s_mid, xm, n_near)."""
    cands = find_openings(r, w_min, band_hi)
    s_mid = midline_s(r)
    xm = r.x0 + (s_mid / 2.0 + 0.5) * RES
    # r6: a pit centred within MIN_EYE_SEP of the face midline is not an eye (nose bridge, inner-corner groove
    # or under-eye hollow merged with the slit): drop it before pairing, so the real slit wins or the other
    # eye is mirrored. r5 applied this per head after building and flagged the whole head closed.
    n_near = 0
    for side in cands:
        kept = []
        for c in cands[side]:
            cx = c["cx"]
            if abs(cx - xm) < MIN_EYE_SEP:  # judge by the spur-trimmed mask the eye would be built from
                rr_, cc_ = trim_outer_spur(r, c["rows"], c["cols"], side, xm)
                rr_, cc_ = trim_spur(rr_, cc_, side == "x_neg")
                cx = float(px_to_xy(r, cc_, rr_)[0].mean()) if len(cc_) else xm
            if abs(cx - xm) >= MIN_EYE_SEP:
                kept.append(c)
        n_near += len(cands[side]) - len(kept)
        cands[side] = kept
    return cands, s_mid, xm, n_near


def analyse(path, radius_m, closed_d90=None, want_texture=False, prev=None):
    """closed_d90 is ignored since r6 (no closed rule); kept so older callers still run."""
    t0 = time.time()
    pos, tris, uv, tex = load_glb(path, want_texture)
    r = make_raster(pos, tris, uv)
    r.texa = np.asarray(tex) if tex is not None else None
    cands, s_mid, xm, n_near = _candidates(r)
    fallback = ""
    if not cands["x_neg"] and not cands["x_pos"]:
        # r7 fallback (FB_* constants): F1 relaxes the width and height limits; F2 also re-finds the nose tip.
        # Prefer a stage that finds both sides, then one that finds either side.
        f1 = _candidates(r, FB_W_MIN, FB_BAND_HI)
        r2 = make_raster(pos, tris, uv, ny=nose_tip_y_protrusion(pos))
        r2.texa = r.texa
        f2 = _candidates(r2, FB_W_MIN, FB_BAND_HI)
        both = lambda f: bool(f[0]["x_neg"]) and bool(f[0]["x_pos"])
        anyc = lambda f: bool(f[0]["x_neg"]) or bool(f[0]["x_pos"])
        pick = next(((n, rr, f) for n, rr, f, test in (("F1", r, f1, both), ("F2", r2, f2, both), ("F1", r, f1, anyc), ("F2", r2, f2, anyc))
                     if test(f)), None)
        if pick:  # r already holds that stage's find_openings state (pit, depth, ref): f1 ran on r after the strict pass
            fallback, r = pick[0], pick[1]
            cands, s_mid, xm, n_near = pick[2]
    best = pick_pair(cands)
    for side in best:
        cd = best[side]
        if cd is not None:
            rr_, cc_ = trim_outer_spur(r, cd["rows"], cd["cols"], side, xm)
            rr_, cc_ = trim_spur(rr_, cc_, side == "x_neg")
            if len(rr_) != len(cd["rows"]):
                xs_, ys_ = px_to_xy(r, cc_, rr_)
                best[side] = dict(rows=rr_, cols=cc_, area=len(rr_) * RES * RES, cx=float(xs_.mean()),
                                  cy=float(ys_.mean()), w=float(xs_.max() - xs_.min()),
                                  h=float(ys_.max() - ys_.min()), spur_cut=len(cd["rows"]) - len(rr_))
    res = dict(uid=os.path.splitext(os.path.basename(path))[0], raster=r, tex=tex, eyes={},
               closed={}, notes=[], n_cands={k: len(v) for k, v in cands.items()},
               xm=xm, radius_m=radius_m, fallback=fallback)
    if fallback:
        res["notes"].append(f"fallback search {fallback}")
        L, R = best["x_neg"], best["x_pos"]
        if L is not None and R is not None and not (FB_IPD[0] <= R["cx"] - L["cx"] <= FB_IPD[1] and abs(R["cy"] - L["cy"]) <= FB_DY_MAX):
            res["notes"].append(f"fallback pair rejected: spacing {(R['cx'] - L['cx']) * 100:.2f} cm, dy {abs(R['cy'] - L['cy']) * 100:.2f} cm")
            best = {"x_neg": None, "x_pos": None}
    if n_near:
        res["notes"].append(f"{n_near} candidate(s) within {MIN_EYE_SEP * 100:.1f} cm of the midline dropped")
    built = {}
    for side in ("x_neg", "x_pos"):
        if best[side] is not None:
            built[side] = build_eye(r, pos, best[side], radius_m)
    for side in ("x_neg", "x_pos"):
        if side in built:
            continue
        other = "x_pos" if side == "x_neg" else "x_neg"
        if other not in built:
            res["notes"].append(f"{side}: no candidate and no partner to mirror")
            continue
        mc = mirror_cand(r, built[other]["cand"], s_mid)
        e = build_eye(r, pos, mc, radius_m)
        e["mirrored"] = True
        built[side] = e
        res["notes"].append(f"{side}: mirrored from {other} (d90={e['d90'] * 1000:.1f} mm)")
    # r6: no closed rule. Every resolved head gets eyeballs: the r5 rule (head-mean p90 opening depth
    # < 9 mm = closed) flagged 34 full-pack heads whose slits are shallow but open (painted irises on
    # 79011215, 91144903), and a ball behind a really closed lid is hidden by the lid. res["closed"] stays
    # empty. Safety net: an eye still within MIN_EYE_SEP of the midline after trimming or mirroring
    # drops the head's eyes.
    if built:
        md = np.mean([e["d90"] for e in built.values()])
        mt = np.mean([e["tex_contrast"] for e in built.values()])
        res["head_d90_mm"], res["head_tex_contrast"] = md * 1000, mt
        sep = min(abs(e["fit"]["cx"] - res["xm"]) for e in built.values())
        if sep < MIN_EYE_SEP:
            res["notes"].append(f"eye within {MIN_EYE_SEP * 100:.1f} cm of the midline after fitting: no eyes")
            built = {}
    if not built:
        r_two, built = eyes_at_usual_spacing(pos, tris, uv, radius_m)
        if built:
            r_two.texa = r.texa
            res["raster"], res["fallback"] = r_two, "two"
            res["notes"].append("eyes placed at the usual spacing")
    if built:
        for side, e in built.items():
            e["moved_prev"] = (e["cz"] - prev[side]) if prev and side in prev else None
            res["eyes"][side] = e
    res["secs"] = time.time() - t0
    res["pos"] = pos
    return res


def side_file(res, radius_m):
    eyes = []
    for side in ("x_neg", "x_pos"):
        e = res["eyes"].get(side)
        if e is None:
            continue
        f = e["fit"]
        centre = [f["cx"], f["cy"], e["cz"]]
        eyes.append({
            "side": side,
            "centre_cm": [r4(v) for v in gltf_to_ue_cm(centre)],
            "forward_ue": [0, 1, 0],
            "opening": {
                "centre_cm": [r4(v) for v in gltf_to_ue_cm([f["cx"], f["cy"], e["lid_z"]])],
                "half_width_cm": r4(f["a"] * 100.0),
                "half_height_cm": r4(f["b"] * 100.0),
            },
            "coverage": r4(e["cov"]),
            "front_behind_lid_cm": r4(e["front_behind"] * 100.0),
            "poke_margin_cm": r4(e["margin"] * 100.0),
            "debug_gltf_m": {
                "centre": [r4(v) for v in centre],
                "lid_z_outer": r4(e["lid_z"]),
                "lid_z_closing_ref": r4(e["lid_ref"]),
                "moved_vs_r1b_cm": r4(e["moved"] * 100.0),
                "moved_vs_prev_cm": None if e["moved_prev"] is None else r4(e["moved_prev"] * 100.0),
                "moved_vs_r2_cm": r4(e["moved_r2"] * 100.0),
                "poke_area_at_r2_mm2": e["area_r2"],
                "poke_area_final_check_mm2": r4(e["poke_area_check"]),
                "poke_px": e["poke_px"],
                "opening_top_cm": r4(e["open_top_cm"]),
                "opening_bottom_cm": r4(e["open_bot_cm"]),
                "opening_max_height_cm": r4(e["open_maxh_cm"]),
                "depth_bound": e["bound"],
                "mirrored": e["mirrored"],
                "spur_cut_px": int(e["cand"].get("spur_cut", 0)),
                "opening_depth_p90_mm": r4(e["d90"] * 1000.0),
                "opening_angle_deg": r4(f["angle_deg"]),
                "opening_area_cm2": r4(e["cand"]["area"] * 1e4),
                "opening_width_cm": r4(e["cand"]["w"] * 100.0),
                "opening_height_cm": r4(e["cand"]["h"] * 100.0),
                "radius_95pct_cover_cm": r4(e["d95"] * 100.0),
                "radius_full_cover_cm": r4(e["dmax"] * 100.0),
                "limiting_xyz": [r4(e["lim_xy"][0]), r4(e["lim_xy"][1]), r4(e["lim_z"])],
            },
        })
    return {"version": 1, "uid": res["uid"],
            "space": "UE cm, SK_Mannequin bind-pose component space",
            "radius_cm": r4(radius_m * 100.0),
            "closed": bool(res["closed"]),
            "closed_sides": sorted(res["closed"].keys()),
            "midline_x_cm": r4(res["xm"] * 100.0),
            "eyes": eyes, **({"search_fallback": res["fallback"]} if res.get("fallback") else {})}


# ---------------------------------------------------------------- sheet
def _side_panel(res, e, SC_PW=150, SC_PH=168):
    from PIL import Image, ImageDraw
    r = res["raster"]
    rad = res["radius_m"]
    zlo, zhi = e["lid_z"] - 0.030, e["lid_z"] + 0.006
    ylo, yhi = e["fit"]["cy"] - 0.020, e["fit"]["cy"] + 0.020
    im = Image.new("RGB", (SC_PW, SC_PH), (20, 20, 20))
    dr = ImageDraw.Draw(im)
    X = lambda z: (z - zlo) / (zhi - zlo) * SC_PW
    Y = lambda y: (yhi - y) / (yhi - ylo) * SC_PH
    c = int(round((e["fit"]["cx"] - r.x0) / RES - 0.5))
    c = min(max(c, 0), r.zb.shape[1] - 1)
    pts = []
    for row in range(r.zb.shape[0]):
        z = r.zb[row, c]
        y = r.y1 - (row + 0.5) * RES
        if np.isfinite(z) and ylo <= y <= yhi:
            pts.append((X(z), Y(y)))
    if len(pts) > 1:
        dr.line(pts, fill=(255, 255, 255), width=1)
    dr.line([X(e["lid_z"]), 0, X(e["lid_z"]), SC_PH], fill=(0, 200, 0), width=1)
    cz, cy = e["cz"], e["fit"]["cy"]
    ppm = SC_PW / (zhi - zlo)
    dr.ellipse([X(cz) - rad * ppm, Y(cy) - rad * ppm, X(cz) + rad * ppm, Y(cy) + rad * ppm],
               outline=(0, 255, 255), width=1)
    dr.ellipse([X(cz + rad) - 2, Y(cy) - 2, X(cz + rad) + 2, Y(cy) + 2], fill=(255, 40, 40))
    dr.text((2, 2), f"{'x-' if e['cand']['cx'] < 0 else 'x+'} apex {-e['front_behind'] * 100:+.2f}", fill=(255, 255, 0))
    return im


def render_sheet(results, path):
    from PIL import Image, ImageDraw
    SC = 1.2
    cells = []
    for res in results:
        r = res["raster"]
        zb = r.zb
        hit = np.isfinite(zb)
        eyes = dict(res["eyes"])
        allq = dict(res["closed"]); allq.update(eyes)
        cy = float(np.mean([e["fit"]["cy"] for e in allq.values()])) if allq else r.ny + 0.034
        half = 0.028
        rr0 = max(int((r.y1 - (cy + half)) / RES), 0)
        rr1 = min(int((r.y1 - (cy - half)) / RES), zb.shape[0])
        cc0, cc1 = int(0.002 / RES), zb.shape[1] - int(0.002 / RES)
        sub = zb[rr0:rr1, cc0:cc1]
        h_ = hit[rr0:rr1, cc0:cc1]
        vals = sub[h_]
        lo, hi = np.percentile(vals, 2), np.percentile(vals, 98)
        g = np.where(h_, np.clip((sub - lo) / (hi - lo + 1e-9), 0, 1), 0)
        gy, gx = np.gradient(np.where(h_, sub, np.nan))
        sh = np.clip(0.5 + np.nan_to_num(-(gx * 0.7 + gy * 0.7) / RES) * 0.5, 0, 1)
        panel1 = np.stack([(0.55 * g + 0.45 * sh) * 255] * 3, -1).astype(np.uint8)
        if res["tex"] is not None:
            tex = res["tex"]
            ta = np.asarray(tex)
            uvs = r.uvb[rr0:rr1, cc0:cc1]
            tu = np.clip((uvs[..., 0] * tex.size[0]).astype(int), 0, tex.size[0] - 1)
            tv = np.clip((uvs[..., 1] * tex.size[1]).astype(int), 0, tex.size[1] - 1)
            col = ta[tv, tu].copy()
            col[~h_] = 0
        else:
            col = panel1.copy()
        panels = []
        for base in (panel1, col):
            im = Image.fromarray(base).resize((int(base.shape[1] * SC), int(base.shape[0] * SC)), Image.BILINEAR)
            dr = ImageDraw.Draw(im)
            for side, e in allq.items():
                closed = side in res["closed"]
                m = e["mask"][rr0:rr1, cc0:cc1]
                edge = m & ~(np.roll(m, 1, 0) & np.roll(m, -1, 0) & np.roll(m, 1, 1) & np.roll(m, -1, 1))
                ys_, xs_ = np.nonzero(edge)
                for y_, x_ in zip(ys_, xs_):
                    dr.rectangle([x_ * SC, y_ * SC, x_ * SC + 1, y_ * SC + 1],
                                 fill=(255, 150, 0) if closed else (255, 40, 40))
                f = e["fit"]
                px_ = ((f["cx"] - r.x0) / RES - cc0) * SC
                py_ = ((r.y1 - f["cy"]) / RES - rr0) * SC
                if not closed:
                    rad = res["radius_m"] / RES * SC
                    dr.ellipse([px_ - rad, py_ - rad, px_ + rad, py_ + rad], outline=(0, 255, 255), width=1)
                    dr.line([px_ - 3, py_, px_ + 3, py_], fill=(0, 255, 0))
                    dr.line([px_, py_ - 3, px_, py_ + 3], fill=(0, 255, 0))
                lab = (f"{side} CLOSED d90={e['d90'] * 1000:.1f}mm" if closed else
                       f"{side}{' mirr' if e['mirrored'] else ''} cov={e['cov']:.2f}")
                dr.text((px_ - 45, 2 + (0 if side == "x_neg" else 12)), lab, fill=(255, 255, 255))
            dr.text((4, im.size[1] - 12), f"uid {res['uid']} open={len(eyes)} closed={len(res['closed'])}", fill=(255, 255, 0))
            panels.append(im)
        for side in ("x_neg", "x_pos"):
            if side in eyes:
                panels.append(_side_panel(res, eyes[side]))
        w = sum(p.size[0] for p in panels)
        h = max(p.size[1] for p in panels)
        cell = Image.new("RGB", (w, h))
        x = 0
        for p in panels:
            cell.paste(p, (x, 0))
            x += p.size[0]
        cells.append(cell)
    W = max(c.size[0] for c in cells)
    sheet = Image.new("RGB", (W, sum(c.size[1] + 2 for c in cells)), (30, 30, 30))
    y = 0
    for c in cells:
        sheet.paste(c, (0, y))
        y += c.size[1] + 2
    q = 80
    while True:
        sheet.save(path, quality=q, optimize=True)
        if os.path.getsize(path) < 480_000 or q <= 40:
            break
        q -= 8


# ---------------------------------------------------------------- CLI
def main(argv=None):
    global BAND_MM, AREA_MM2, SPUR_FACTOR
    ap = argparse.ArgumentParser()
    ap.add_argument("glb_dir")
    ap.add_argument("out_dir")
    ap.add_argument("--ids", default="")
    ap.add_argument("--radius-cm", type=float, default=1.2)
    ap.add_argument("--closed-d90-mm", type=float, default=CLOSED_D90_MM,
                    help="ignored since r6 (no closed rule)")
    ap.add_argument("--report", default="")
    ap.add_argument("--sheet", default="")
    ap.add_argument("--sheet-ids", default="")
    ap.add_argument("--band-mm", type=float, default=BAND_MM)
    ap.add_argument("--area-mm2", type=float, default=AREA_MM2)
    ap.add_argument("--spur-factor", type=float, default=SPUR_FACTOR, help="nose-side spur trim; 0 = off (r4 masks)")
    ap.add_argument("--sheet-moved", type=int, default=0, help="also sheet the N heads that moved most vs --prev-dir")
    ap.add_argument("--prev-dir", default="", help="previous side-file dir for moved-vs-previous")
    a = ap.parse_args(argv)
    BAND_MM, AREA_MM2, SPUR_FACTOR = a.band_mm, a.area_mm2, a.spur_factor
    radius = a.radius_cm / 100.0
    os.makedirs(a.out_dir, exist_ok=True)
    if a.ids:
        ids = [s for s in a.ids.split(",") if s]
    else:
        ids = sorted(os.path.splitext(f)[0] for f in os.listdir(a.glb_dir) if f.lower().endswith(".glb"))
    sheet_ids = [s for s in a.sheet_ids.split(",") if s] if a.sheet else []
    rows = []
    for uid in ids:
        path = os.path.join(a.glb_dir, uid + ".glb")
        prev = None
        if a.prev_dir and os.path.exists(os.path.join(a.prev_dir, uid + ".eyes.json")):
            pj = json.load(open(os.path.join(a.prev_dir, uid + ".eyes.json")))
            prev = {e["side"]: e["centre_cm"][1] / 100.0 for e in pj["eyes"]}
        try:
            res = analyse(path, radius, a.closed_d90_mm / 1000.0, want_texture=True, prev=prev)
            sf = side_file(res, radius)
            with open(os.path.join(a.out_dir, uid + ".eyes.json"), "w", newline="\n") as f:
                json.dump(sf, f, indent=1)
                f.write("\n")
        except Exception as ex:  # one bad head must not stop the run
            print(f"{uid} FAILED {type(ex).__name__}: {ex}", flush=True)
            continue
        res["raster"] = None; res["tex"] = None; res["pos"] = None
        for e in list(res["eyes"].values()) + list(res["closed"].values()):
            e["mask"] = None
        rows.append((uid, res))
        msg = f"{uid} open={len(res['eyes'])} closed={sorted(res['closed'])} secs={res['secs']:.2f}"
        for side, e in res["eyes"].items():
            mp = f" vsr2={e['moved_r2'] * 100:+.2f} a1.0={e['area_r2']['1.0']:.2f} a1.5={e['area_r2']['1.5']:.2f} a2.0={e['area_r2']['2.0']:.2f}"
            msg += (f" | {side}{'(m)' if e['mirrored'] else ''} cov={e['cov']:.2f} d90={e['d90'] * 1000:.1f} "
                    f"behind={e['front_behind'] * 100:.2f}{mp} {e['bound']} poke_px={e['poke_px']}")
        for n in res["notes"]:
            msg += " | " + n
        print(msg, flush=True)
    if a.sheet:
        extra = []
        if a.sheet_moved:
            mm = sorted(((max([abs(e["moved_r2"]) for e in r["eyes"].values()] or [0]), u)
                         for u, r in rows if u not in sheet_ids), reverse=True)
            extra = [u for _, u in mm[:a.sheet_moved]]
        keep = {}
        for uid in sheet_ids + extra:
            if uid in ids:
                try:
                    keep[uid] = analyse(os.path.join(a.glb_dir, uid + ".glb"), radius, a.closed_d90_mm / 1000.0, want_texture=True)
                except Exception as ex:
                    print(f"{uid} sheet FAILED {type(ex).__name__}: {ex}", flush=True)
        if keep:
            render_sheet([keep[u] for u in sheet_ids + extra if u in keep], a.sheet)
        print("sheet heads:", sheet_ids + extra)
    if a.report:
        write_report(a.report, rows, radius)
    return 0


def write_report(path, rows, radius):
    out = []
    n = len(rows)
    out.append(f"heads={n} radius_cm={radius * 100:.2f} r8: r6/r7 + outer temple-lobe trim; candidates within {MIN_EYE_SEP * 100:.1f}cm of the midline dropped")
    ok = [(u, r) for u, r in rows if len(r["eyes"]) + len(r["closed"]) == 2]
    out.append(f"heads with both sides resolved (open, closed or mirrored): {len(ok)}/{n}")
    for u, r in rows:
        if len(r["eyes"]) + len(r["closed"]) < 2:
            out.append(f"UNRESOLVED {u}: {r['notes']}")
    out.append("closed heads: " + ", ".join(f"{u}(d90={r['head_d90_mm']:.1f}mm,tcon={r['head_tex_contrast']:.1f})" for u, r in rows if r["closed"]))
    out.append("mirrored eyes: " + ", ".join(f"{u}:{s}" for u, r in rows for s, e in {**r['eyes'], **r['closed']}.items() if e["mirrored"]))
    allq = [(u, s, e) for u, r in rows for s, e in {**r["eyes"], **r["closed"]}.items()]
    d90 = np.array([e["d90"] * 1000 for _, _, e in allq])
    edges = [0, 2, 4, 6, 8, 10, 12, 14, 16, 20, 25, 30, 40, 100]
    h, _ = np.histogram(d90, edges)
    out.append("opening depth p90 histogram (mm bins, all candidate eyes): " +
               " ".join(f"[{edges[i]}-{edges[i + 1]}):{h[i]}" for i in range(len(h))))
    both = [(u, r) for u, r in rows if len(r["eyes"]) == 2]
    dxm = [(abs(r["eyes"]["x_neg"]["fit"]["cx"] + r["eyes"]["x_pos"]["fit"]["cx"] - 2 * r["xm"]) * 100, u) for u, r in both]
    dy = [(abs(r["eyes"]["x_neg"]["fit"]["cy"] - r["eyes"]["x_pos"]["fit"]["cy"]) * 100, u) for u, r in both]
    out.append(f"symmetry about fitted midline: max {max((d for d, _ in dxm), default=0):.3f} cm, >0.3: {[u for d, u in dxm if d > 0.3]}")
    out.append(f"|dy| max {max((d for d, _ in dy), default=0):.3f} cm, >0.3: {[u for d, u in dy if d > 0.3]}")
    eyes = [(u, s, e) for u, r in rows for s, e in r["eyes"].items()]
    if eyes:
        cv = np.array([e["cov"] for _, _, e in eyes])
        out.append(f"open eyes={len(eyes)} coverage median={np.median(cv):.3f} min={cv.min():.3f} under0.75={int((cv < 0.75).sum())}")
        out.append(f"apex vs outer lid (cm, negative=behind): max={max(-e['front_behind'] for _, _, e in eyes) * 100:.3f}; "
                   f"poke margin min={min(e['margin'] for _, _, e in eyes) * 100:.3f}")
        mv = np.array([e["moved"] * 100 for _, _, e in eyes])
        out.append(f"moved vs r1b (cm): median={np.median(mv):.2f} min={mv.min():.2f} max={mv.max():.2f}; skin-bound eyes={sum(e['bound'] == 'skin' for _, _, e in eyes)}")
        out.append(f"secs/head mean={np.mean([r['secs'] for _, r in rows]):.2f} max={max(r['secs'] for _, r in rows):.2f}")
    out.append("--- per eye: uid side moved_vs_r1b_cm apex_behind_lid_cm bound d90_mm cov (flag: moved<-0.3 or bound=skin or mirrored or cov<0.75)")
    for u, s, e in eyes:
        if e["moved"] < -0.003 or e["bound"] == "skin" or e["mirrored"] or e["cov"] < 0.75:
            out.append(f"{u} {s} {e['moved'] * 100:+.2f} {e['front_behind'] * 100:.2f} {e['bound']} {e['d90'] * 1000:.1f} {e['cov']:.2f}{' mirrored' if e['mirrored'] else ''}")
 
    out.append(f"poke area outside band={BAND_MM} mm, check grid: max={max((e['poke_area_check'] for _, _, e in eyes), default=0):.3f} mm2, eyes over {AREA_MM2} mm2: {[(u, sd, round(e['poke_area_check'], 2)) for u, sd, e in eyes if e['poke_area_check'] > AREA_MM2]}")
    pm = [(e["moved_r2"] * 100, u, sd) for u, sd, e in eyes]
    if pm:
        v = np.array([m for m, _, _ in pm])
        out.append(f"moved vs r2 (cm, negative = backward): median={np.median(v):.2f} min={v.min():.2f} max={v.max():.2f}; eyes moved back >0.3: {int((v < -0.3).sum())}")
        out.append("moved most: " + ", ".join(f"{u}:{sd}:{m:+.2f}" for m, u, sd in sorted(pm)[:12]))
    out.append("apex more than 0.3 cm behind outer lid: " + ", ".join(f"{u}:{sd}:{e['front_behind'] * 100:.2f}" for u, sd, e in eyes if e["front_behind"] > 0.003))
    def q(vals):
        if not len(vals):
            return "n/a (empty)"
        v = np.array(vals); return f"median={np.median(v):.2f} p10={np.percentile(v, 10):.2f} p90={np.percentile(v, 90):.2f}"
    for name, sel in (("ALL open eyes", eyes), ("TEST heads (16 approved)", [t for t in eyes if t[0] in TEST_HEADS])):
        out.append(f"{name} n={len(sel)}: top_cm {q([e['open_top_cm'] for _, _, e in sel])} | bottom_cm {q([e['open_bot_cm'] for _, _, e in sel])} | "
                   f"max_height_cm {q([e['open_maxh_cm'] for _, _, e in sel])}")
    out.append("--- opening (cm rel. eye centre) per eye: uid side top bottom maxheight")
    for u, sd, e in eyes:
        out.append(f"{u} {sd} {e['open_top_cm']:+.2f} {e['open_bot_cm']:+.2f} {e['open_maxh_cm']:.2f}")
    open(path, "w").write("\n".join(out) + "\n")


TEST_HEADS = {"2000018468", "14060325", "14124634", "14136117", "14148163", "83228804", "2000280807", "2000298881",
              "2000061414", "98017542", "2000351894", "16279486", "58033864", "76014900", "2000044562", "2000032325"}


if __name__ == "__main__":
    sys.exit(main())
