"""Generate $0 procedural Phase 3A crowd, VAT, atmosphere, and default PBR assets.

Outputs into assets/generated/ (gitignored):
  - SM_CrowdSpectator.obj        (159-vert / 246-tri seam-split articulated 3D spectator, UE cm, Z-up, +X forward)
  - T_Crowd_VAT_Pos.png          (256x96 linear RGB displacement VAT: 6 clips x 16 frames, [-135..+135] cm)
  - T_Crowd_VAT_Nrm.png          (256x96 linear RGB deformed normal VAT: [-1..+1] -> [0..255])
  - SM_CrowdFlag.obj             (waving supporter flag + pole, UV0.x=0 at pole -> 1 at fly edge)
  - SM_CrowdGiantBanner.obj      (14m x 9m subdivided surfer tifo banner draped over stands)
  - SM_CrowdConfetti.obj         (7cm x 4cm confetti quad for celebration bursts)
  - T_DefaultWhite_4x4.png       (4x4 white linear/color default for M_Gate3_StadiumPBR_*)
  - T_DefaultFlatNormal_4x4.png  (4x4 flat tangent normal (128,128,255) for M_Gate3_StadiumPBR_*)
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
from PIL import Image


ROOT = Path(__file__).resolve().parents[2]
GEN_DIR = ROOT / "assets" / "generated"

VAT_WIDTH = 256
NUM_CLIPS = 6
FRAMES_PER_CLIP = 16
VAT_HEIGHT = NUM_CLIPS * FRAMES_PER_CLIP  # 96
POS_RANGE_CM = 135.0  # [-135, +135] cm displacement range (covers max ~118 cm arm overhead jump with headroom)


# ---------------------------------------------------------------------------
# Lightweight 13-bone articulated spectator rig & LBS skinning in Python
# Coordinates: UE5 cm, Z-up, facing +X, +Y = viewer-left / spectator-right
# ---------------------------------------------------------------------------
BONE_NAMES = [
    "pelvis",     # 0
    "spine",      # 1
    "chest",      # 2
    "head",       # 3
    "uarm_l",     # 4  (Y < 0 side = spectator left)
    "farm_l",     # 5
    "uarm_r",     # 6  (Y > 0 side = spectator right)
    "farm_r",     # 7
    "thigh_l",    # 8
    "shin_l",     # 9
    "thigh_r",    # 10
    "shin_r",     # 11
]
BONE_PARENT = [-1, 0, 1, 2, 2, 4, 2, 6, 0, 8, 0, 10]
BONE_REST_POS = np.array([
    [0.0,   0.0,  86.0],   # 0 pelvis
    [0.0,   0.0, 106.0],   # 1 spine
    [0.0,   0.0, 134.0],   # 2 chest
    [1.0,   0.0, 152.0],   # 3 head base
    [0.0, -21.0, 138.0],   # 4 uarm_l
    [1.0, -23.0, 110.0],   # 5 farm_l
    [0.0,  21.0, 138.0],   # 6 uarm_r
    [1.0,  23.0, 110.0],   # 7 farm_r
    [0.0, -10.5,  84.0],   # 8 thigh_l
    [0.0, -10.5,  44.0],   # 9 shin_l
    [0.0,  10.5,  84.0],   # 10 thigh_r
    [0.0,  10.5,  44.0],   # 11 shin_r
], dtype=np.float64)


def _rot_xyz(rx_deg: float, ry_deg: float, rz_deg: float) -> np.ndarray:
    rx, ry, rz = math.radians(rx_deg), math.radians(ry_deg), math.radians(rz_deg)
    cx, sx = math.cos(rx), math.sin(rx)
    cy, sy = math.cos(ry), math.sin(ry)
    cz, sz = math.cos(rz), math.sin(rz)
    Rx = np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]], dtype=np.float64)
    Ry = np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]], dtype=np.float64)
    Rz = np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]], dtype=np.float64)
    return Rz @ Ry @ Rx


def _eval_rig(root_offset: np.ndarray, bone_eulers: list[tuple[float, float, float]]) -> tuple[np.ndarray, np.ndarray]:
    """Return world positions (12,3) and world rotations (12,3,3) for each bone."""
    n = len(BONE_NAMES)
    w_pos = np.zeros((n, 3), dtype=np.float64)
    w_rot = np.zeros((n, 3, 3), dtype=np.float64)
    for i in range(n):
        R_loc = _rot_xyz(*bone_eulers[i])
        p = BONE_PARENT[i]
        if p < 0:
            w_pos[i] = BONE_REST_POS[i] + root_offset
            w_rot[i] = R_loc
        else:
            rel = BONE_REST_POS[i] - BONE_REST_POS[p]
            w_pos[i] = w_pos[p] + w_rot[p] @ rel
            w_rot[i] = w_rot[p] @ R_loc
    return w_pos, w_rot


def _build_spectator_mesh() -> tuple[np.ndarray, list[tuple[int, int, int]], np.ndarray, list[list[tuple[int, float]]]]:
    """Build a crisp <=256-vertex seam-split articulated 3D human spectator mesh.

    Returns:
      verts: (N, 3) rest-pose positions in cm
      tris:  list of (i0, i1, i2) CCW outward triangles
      v_part: (N,) body-part V coordinate in UE space [0..1]:
              0.08 = trousers/shoes
              0.38 = torso/jersey (0.30..0.52 carries stripe/collar variation)
              0.68 = skin (face, neck, hands)
              0.85 = hair cap
              0.96 = scarf/collar accent
      weights: per-vertex list of (bone_idx, weight)
    """
    verts: list[list[float]] = []
    v_part: list[float] = []
    weights: list[list[tuple[int, float]]] = []
    tris: list[tuple[int, int, int]] = []

    def add_ring(cx: float, cy: float, z: float, rx: float, ry: float, n_seg: int,
                 part_v: float, bw: list[tuple[int, float]], yaw_off: float = 0.0) -> list[int]:
        idxs = []
        for k in range(n_seg):
            a = yaw_off + (k / float(n_seg)) * math.tau
            verts.append([cx + rx * math.cos(a), cy + ry * math.sin(a), z])
            v_part.append(part_v)
            weights.append(bw)
            idxs.append(len(verts) - 1)
        return idxs

    def bridge(r0: list[int], r1: list[int]) -> None:
        n = len(r0)
        for k in range(n):
            kn = (k + 1) % n
            tris.append((r0[k], r0[kn], r1[kn]))
            tris.append((r0[k], r1[kn], r1[k]))

    def cap_top(ring: list[int], cx: float, cy: float, z: float, part_v: float, bw: list[tuple[int, float]]) -> int:
        c = len(verts)
        verts.append([cx, cy, z])
        v_part.append(part_v)
        weights.append(bw)
        n = len(ring)
        for k in range(n):
            tris.append((ring[k], ring[(k + 1) % n], c))
        return c

    def cap_bottom(ring: list[int], cx: float, cy: float, z: float, part_v: float, bw: list[tuple[int, float]]) -> int:
        c = len(verts)
        verts.append([cx, cy, z])
        v_part.append(part_v)
        weights.append(bw)
        n = len(ring)
        for k in range(n):
            tris.append((ring[(k + 1) % n], ring[k], c))
        return c

    # 1. Torso + Pelvis (seam-split per body-part so ZERO triangles interpolate across material boundaries!)
    # Part IDs: 0.10 = trousers/shoes, 0.40 = torso/sleeves, 0.70 = skin (neck/face/hands), 0.90 = hair
    r_pelvis_leg = add_ring(0.0, 0.0, 80.0, 12.0, 17.5, 6, 0.10, [(0, 1.0)])
    r_waist_leg  = add_ring(0.0, 0.0, 92.0, 11.6, 16.8, 6, 0.10, [(0, 0.65), (1, 0.35)])
    cap_bottom(r_pelvis_leg, 0.0, 0.0, 77.0, 0.10, [(0, 1.0)])
    bridge(r_pelvis_leg, r_waist_leg)

    r_waist_top  = add_ring(0.0, 0.0, 92.0, 11.8, 17.0, 6, 0.40, [(0, 0.65), (1, 0.35)])
    r_mid        = add_ring(0.5, 0.0, 116.0, 13.0, 19.5, 6, 0.40, [(1, 0.40), (2, 0.60)])
    r_chest      = add_ring(0.5, 0.0, 138.0, 13.2, 22.0, 6, 0.40, [(2, 1.0)])
    r_collar_top = add_ring(0.5, 0.0, 146.5, 8.2, 11.0, 6, 0.40, [(2, 0.75), (3, 0.25)])
    bridge(r_waist_top, r_mid)
    bridge(r_mid, r_chest)
    bridge(r_chest, r_collar_top)

    # Neck (skin = 0.70, duplicated at collar seam so torso never bleeds skin)
    r_neck_base = add_ring(0.6, 0.0, 146.5, 7.2, 8.0, 6, 0.70, [(2, 0.65), (3, 0.35)])
    r_neck_top  = add_ring(1.0, 0.0, 152.5, 6.2, 6.4, 6, 0.70, [(2, 0.25), (3, 0.75)])
    bridge(r_neck_base, r_neck_top)

    # 2. Head (skin = 0.70) + Separate Hair Cap (hair = 0.90) — zero cross-boundary stripe interpolation!
    r_jaw   = add_ring(1.4, 0.0, 157.5, 9.0, 8.2, 6, 0.70, [(3, 1.0)])
    r_brow  = add_ring(1.4, 0.0, 166.0, 9.8, 8.7, 6, 0.70, [(3, 1.0)])
    r_head_t = add_ring(0.8, 0.0, 172.0, 7.0, 6.4, 6, 0.70, [(3, 1.0)])
    bridge(r_neck_top, r_jaw)
    bridge(r_jaw, r_brow)
    bridge(r_brow, r_head_t)
    cap_top(r_head_t, 0.5, 0.0, 174.5, 0.70, [(3, 1.0)])

    # Sculpted hair cap sitting cleanly over the upper/back cranium (slightly proud by 0.9 cm)
    r_hair_low = []
    r_hair_mid = []
    for k in range(6):
        a = (k / 6.0) * math.tau
        ca, sa = math.cos(a), math.sin(a)
        # Hair sits higher across the forehead (+X) and drapes lower down the back/sides
        z_low = 166.5 if ca > 0.2 else 157.0
        verts.append([0.8 + 10.4 * ca, 9.4 * sa, z_low])
        v_part.append(0.90)
        weights.append([(3, 1.0)])
        r_hair_low.append(len(verts) - 1)

        verts.append([0.6 + 8.6 * ca, 7.8 * sa, 173.2])
        v_part.append(0.90)
        weights.append([(3, 1.0)])
        r_hair_mid.append(len(verts) - 1)
    bridge(r_hair_low, r_hair_mid)
    cap_top(r_hair_mid, 0.4, 0.0, 176.8, 0.90, [(3, 1.0)])

    # 3. Left & Right Arms (seam-split sleeves=0.40 vs forearms/hands=0.70)
    for side, u_bone, f_bone in ((-1.0, 4, 5), (1.0, 6, 7)):
        y_sh = side * 21.5
        y_el = side * 23.5
        y_wr = side * 23.0
        ra0 = add_ring(0.0, y_sh, 139.0, 6.2, 5.8, 4, 0.40, [(2, 0.35), (u_bone, 0.65)], math.pi * 0.25)
        ra1 = add_ring(0.8, y_el, 114.0, 5.2, 5.0, 4, 0.40, [(u_bone, 0.55), (f_bone, 0.45)], math.pi * 0.25)
        cap_top(ra0, 0.0, y_sh, 143.0, 0.40, [(2, 0.4), (u_bone, 0.6)])
        bridge(ra0, ra1)

        ra1_sk = add_ring(0.8, y_el, 114.0, 4.9, 4.7, 4, 0.70, [(u_bone, 0.55), (f_bone, 0.45)], math.pi * 0.25)
        ra2 = add_ring(2.5, y_wr, 91.0, 4.3, 4.1, 4, 0.70, [(f_bone, 1.0)], math.pi * 0.25)
        ra3 = add_ring(3.2, y_wr, 82.0, 3.8, 3.4, 4, 0.70, [(f_bone, 1.0)], math.pi * 0.25)
        bridge(ra1_sk, ra2)
        bridge(ra2, ra3)
        cap_bottom(ra3, 3.2, y_wr, 79.0, 0.70, [(f_bone, 1.0)])

    # 4. Left & Right Legs (all trousers/shoes = 0.10)
    for side, th_bone, sh_bone in ((-1.0, 8, 9), (1.0, 10, 11)):
        yl = side * 10.5
        rl0 = add_ring(0.0, yl, 82.0, 8.2, 7.6, 4, 0.10, [(0, 0.35), (th_bone, 0.65)], math.pi * 0.25)
        rl1 = add_ring(1.0, yl, 47.0, 6.4, 6.0, 4, 0.10, [(th_bone, 0.50), (sh_bone, 0.50)], math.pi * 0.25)
        rl2 = add_ring(0.5, yl, 12.0, 5.2, 4.8, 4, 0.10, [(sh_bone, 1.0)], math.pi * 0.25)
        rl3 = add_ring(4.5, yl, 2.0, 7.5, 4.8, 4, 0.10, [(sh_bone, 1.0)], math.pi * 0.25)
        bridge(rl0, rl1)
        bridge(rl1, rl2)
        bridge(rl2, rl3)
        cap_bottom(rl3, 4.5, yl, 0.0, 0.10, [(sh_bone, 1.0)])

    v_arr = np.array(verts, dtype=np.float64)
    p_arr = np.array(v_part, dtype=np.float64)
    assert len(v_arr) <= VAT_WIDTH, f"Vertex count {len(v_arr)} exceeds VAT_WIDTH={VAT_WIDTH}"
    return v_arr, tris, p_arr, weights


def _compute_vertex_normals(verts: np.ndarray, tris: list[tuple[int, int, int]]) -> np.ndarray:
    nrm = np.zeros_like(verts)
    for i0, i1, i2 in tris:
        v0, v1, v2 = verts[i0], verts[i1], verts[i2]
        fn = np.cross(v1 - v0, v2 - v0)
        nrm[i0] += fn
        nrm[i1] += fn
        nrm[i2] += fn
    lens = np.linalg.norm(nrm, axis=1, keepdims=True)
    lens = np.maximum(lens, 1e-8)
    return nrm / lens


def _pose_for_clip_frame(clip: int, phase: float) -> tuple[np.ndarray, list[tuple[float, float, float]]]:
    """Return (root_offset_cm, bone_eulers_deg[12]) for clip 0..5 and phase [0..1)."""
    s1 = math.sin(phase * math.tau)
    c1 = math.cos(phase * math.tau)
    s2 = math.sin(phase * math.tau * 2.0)
    c2 = math.cos(phase * math.tau * 2.0)

    # Default neutral standing eulers (rx=roll, ry=pitch (+ry pitches +Z toward +X), rz=yaw)
    # Note: with Ry(+deg), vector (0,0,-1) (downward limb) rotates toward (-sin, 0, -cos) = backward!
    # So to lift arm/thigh FORWARD (+X), use NEGATIVE ry!
    e = [(0.0, 0.0, 0.0) for _ in range(12)]
    root = np.array([0.0, 0.0, 0.0], dtype=np.float64)

    if clip == 0:
        # 0: Seated Idle (hips dropped onto seat, thighs forward, forearms resting, gentle head look)
        root = np.array([-4.0, 0.0, -37.0 + 1.0 * s1])
        e[1] = (0.0, 4.0 + 1.5 * s1, 0.0)
        e[2] = (0.0, 2.0, 3.0 * s1)
        e[3] = (0.0, 3.0 + 2.0 * c1, 14.0 * s1)
        e[4] = (-10.0, -24.0, 6.0)
        e[5] = (0.0, -56.0, 12.0)
        e[6] = (10.0, -24.0, -6.0)
        e[7] = (0.0, -56.0, -12.0)
        e[8] = (0.0, -84.0, -4.0)
        e[9] = (0.0, 82.0, 0.0)
        e[10] = (0.0, -84.0, 4.0)
        e[11] = (0.0, 82.0, 0.0)
    elif clip == 1:
        # 1: Seated Clap / Applause (2 rhythmic claps per cycle)
        clap = 0.5 + 0.5 * s2  # 0=apart, 1=clapped together
        root = np.array([-2.0, 0.0, -36.0 + 1.8 * c2])
        e[1] = (0.0, 10.0 + 3.0 * s2, 0.0)
        e[2] = (0.0, 4.0 + 2.0 * s2, 0.0)
        e[3] = (0.0, -4.0 + 3.0 * s2, 5.0 * s1)
        e[4] = (-14.0 + 12.0 * clap, -42.0 - 8.0 * clap, 18.0 + 18.0 * clap)
        e[5] = (0.0, -62.0 - 10.0 * clap, 22.0 + 18.0 * clap)
        e[6] = (14.0 - 12.0 * clap, -42.0 - 8.0 * clap, -18.0 - 18.0 * clap)
        e[7] = (0.0, -62.0 - 10.0 * clap, -22.0 - 18.0 * clap)
        e[8] = (0.0, -84.0, -5.0)
        e[9] = (0.0, 82.0, 0.0)
        e[10] = (0.0, -84.0, 5.0)
        e[11] = (0.0, 82.0, 0.0)
    elif clip == 2:
        # 2: Tense / Edge of Seat (leaning forward, hands near knees/head)
        root = np.array([6.0, 0.0, -28.0 + 2.5 * s1])
        e[1] = (0.0, 22.0 + 4.0 * s1, 0.0)
        e[2] = (0.0, 10.0, 4.0 * c1)
        e[3] = (0.0, -18.0, 7.0 * s1)
        e[4] = (-18.0, -52.0 - 10.0 * s1, 12.0)
        e[5] = (0.0, -45.0, 14.0)
        e[6] = (18.0, -52.0 + 10.0 * s1, -12.0)
        e[7] = (0.0, -45.0, -14.0)
        e[8] = (0.0, -66.0, -6.0)
        e[9] = (0.0, 68.0, 0.0)
        e[10] = (0.0, -66.0, 6.0)
        e[11] = (0.0, 68.0, 0.0)
    elif clip == 3:
        # 3: Standing Cheer / Scarf Wave (standing up, both arms pumping high)
        pump = s2
        root = np.array([2.0, 0.0, -2.0 + 5.0 * abs(s1)])
        e[1] = (0.0, 4.0 * s1, 5.0 * c1)
        e[2] = (0.0, -4.0 + 4.0 * pump, 4.0 * s1)
        e[3] = (0.0, -6.0, 6.0 * s1)
        e[4] = (-26.0 - 10.0 * pump, -142.0 - 18.0 * pump, 0.0)
        e[5] = (0.0, -18.0 - 14.0 * pump, 8.0)
        e[6] = (26.0 + 10.0 * pump, -138.0 + 18.0 * pump, 0.0)
        e[7] = (0.0, -18.0 + 14.0 * pump, -8.0)
        e[8] = (0.0, -8.0, -3.0)
        e[9] = (0.0, 12.0, 0.0)
        e[10] = (0.0, -8.0, 3.0)
        e[11] = (0.0, 12.0, 0.0)
    elif clip == 4:
        # 4: Wild Goal Jump / Bouncing (explosive vertical jump arc, arms flung wide overhead)
        jump = max(0.0, s2)
        crouch = max(0.0, -s2)
        root = np.array([4.0, 5.0 * s1, 26.0 * jump - 10.0 * crouch])
        e[0] = (4.0 * s1, 0.0, 8.0 * s1)
        e[1] = (0.0, -6.0 * jump + 8.0 * crouch, 0.0)
        e[2] = (0.0, -8.0 * jump, 6.0 * c1)
        e[3] = (0.0, -10.0 * jump, 8.0 * s1)
        e[4] = (-42.0 - 14.0 * jump, -158.0 - 12.0 * jump, 0.0)
        e[5] = (0.0, -10.0, 0.0)
        e[6] = (42.0 + 14.0 * jump, -158.0 - 12.0 * jump, 0.0)
        e[7] = (0.0, -10.0, 0.0)
        e[8] = (0.0, -24.0 * crouch - 16.0 * jump, -5.0)
        e[9] = (0.0, 38.0 * crouch + 24.0 * jump, 0.0)
        e[10] = (0.0, -24.0 * crouch - 16.0 * jump, 5.0)
        e[11] = (0.0, 38.0 * crouch + 24.0 * jump, 0.0)
    else:
        # 5: Angry / Groan / Protest (half-standing, arms flung out in disbelief / hands on head)
        protest = 0.5 + 0.5 * s1
        root = np.array([5.0, 0.0, -14.0 + 4.0 * s1])
        e[1] = (0.0, 16.0 + 5.0 * s1, 0.0)
        e[2] = (0.0, 6.0, 8.0 * c1)
        e[3] = (0.0, 8.0 - 12.0 * protest, 16.0 * c1)
        e[4] = (-68.0 - 16.0 * protest, -68.0 - 20.0 * protest, 15.0)
        e[5] = (0.0, -42.0 + 20.0 * protest, 12.0)
        e[6] = (68.0 + 16.0 * protest, -68.0 - 20.0 * protest, -15.0)
        e[7] = (0.0, -42.0 + 20.0 * protest, -12.0)
        e[8] = (0.0, -34.0, -4.0)
        e[9] = (0.0, 36.0, 0.0)
        e[10] = (0.0, -34.0, 4.0)
        e[11] = (0.0, 36.0, 0.0)
    return root, e


def _skin_mesh(rest_verts: np.ndarray, weights: list[list[tuple[int, float]]],
               w_pos: np.ndarray, w_rot: np.ndarray) -> np.ndarray:
    out = np.zeros_like(rest_verts)
    for i, bw in enumerate(weights):
        p = rest_verts[i]
        acc = np.zeros(3, dtype=np.float64)
        for b, w in bw:
            acc += w * (w_pos[b] + w_rot[b] @ (p - BONE_REST_POS[b]))
        out[i] = acc
    return out


def generate_spectator_and_vat() -> None:
    verts, tris, v_part, weights = _build_spectator_mesh()
    n_verts = len(verts)
    rest_nrm = _compute_vertex_normals(verts, tris)

    # Export SM_CrowdSpectator.obj
    # UV0.x = (vid + 0.5) / VAT_WIDTH (never flipped by OBJ importer!)
    # UV0.y = 1.0 - v_part (pre-flipped because UE5 OBJ importer flips V -> 1-v!)
    lines = [
        f"# FM27 Phase 3A articulated 3D VAT spectator ({n_verts} verts, {len(tris)} tris, UE cm Z-up +X fwd)",
        "o SM_CrowdSpectator",
    ]
    for vid in range(n_verts):
        vx, vy, vz = verts[vid]
        nx, ny, nz = rest_nrm[vid]
        u = (vid + 0.5) / float(VAT_WIDTH)
        v_obj = 1.0 - float(v_part[vid])
        lines.append(f"v {vx:.4f} {vy:.4f} {vz:.4f}")
        lines.append(f"vt {u:.6f} {v_obj:.6f}")
        lines.append(f"vn {nx:.5f} {ny:.5f} {nz:.5f}")
    for i0, i1, i2 in tris:
        a, b, c = i0 + 1, i1 + 1, i2 + 1
        lines.append(f"f {a}/{a}/{a} {b}/{b}/{b} {c}/{c}/{c}")
    (GEN_DIR / "SM_CrowdSpectator.obj").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # Bake VAT Position Delta and Normal textures (VAT_WIDTH x VAT_HEIGHT)
    pos_img = np.full((VAT_HEIGHT, VAT_WIDTH, 3), 128, dtype=np.uint8)
    nrm_img = np.full((VAT_HEIGHT, VAT_WIDTH, 3), 128, dtype=np.uint8)
    max_abs_delta = 0.0

    for clip in range(NUM_CLIPS):
        for f in range(FRAMES_PER_CLIP):
            row = clip * FRAMES_PER_CLIP + f
            phase = f / float(FRAMES_PER_CLIP)
            root_off, eulers = _pose_for_clip_frame(clip, phase)
            w_pos, w_rot = _eval_rig(root_off, eulers)
            def_v = _skin_mesh(verts, weights, w_pos, w_rot)
            def_n = _compute_vertex_normals(def_v, tris)
            delta = def_v - verts
            max_abs_delta = max(max_abs_delta, float(np.max(np.abs(delta))))

            enc_p = np.clip((delta / POS_RANGE_CM) * 0.5 + 0.5, 0.0, 1.0)
            enc_n = np.clip(def_n * 0.5 + 0.5, 0.0, 1.0)
            pos_img[row, :n_verts, :] = np.round(enc_p * 255.0).astype(np.uint8)
            nrm_img[row, :n_verts, :] = np.round(enc_n * 255.0).astype(np.uint8)

    Image.fromarray(pos_img, mode="RGB").save(GEN_DIR / "T_Crowd_VAT_Pos.png")
    Image.fromarray(nrm_img, mode="RGB").save(GEN_DIR / "T_Crowd_VAT_Nrm.png")

    meta = {
        "vertex_count": n_verts,
        "triangle_count": len(tris),
        "vat_width": VAT_WIDTH,
        "vat_height": VAT_HEIGHT,
        "num_clips": NUM_CLIPS,
        "frames_per_clip": FRAMES_PER_CLIP,
        "pos_range_cm": POS_RANGE_CM,
        "max_abs_delta_cm": round(max_abs_delta, 3),
    }
    (GEN_DIR / "crowd_vat_meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote SM_CrowdSpectator.obj ({n_verts} verts, {len(tris)} tris), max delta={max_abs_delta:.1f} cm")


def generate_crowd_flag_obj(out_path: Path) -> None:
    """Waving supporter flag on a 215 cm pole, cloth 120 x 78 cm.

    UV0.x: 0.0 along pole -> 1.0 at flying edge (never flipped by OBJ).
    UV0.y (UE space): 0.05 for pole, 0.25..0.95 for flag cloth (pre-flipped 1-v in OBJ).
    """
    lines = ["# FM27 Phase 3A supporter waving flag (pole + subdivided cloth, UE cm Z-up)", "o SM_CrowdFlag"]
    verts: list[tuple[float, float, float, float, float, float, float, float]] = []
    tris: list[tuple[int, int, int]] = []

    # Pole: 4-sided tapered cylinder from Z=0 to Z=218 cm with non-degenerate UVs (UV0.y <= 0.12 = pole)
    pole_r0, pole_r1 = 1.6, 1.1
    ring0 = []
    ring1 = []
    for k in range(5):
        a = (k / 4.0) * math.tau
        ca, sa = math.cos(a), math.sin(a)
        u_pole = 0.002 + 0.016 * (k / 4.0)
        verts.append((pole_r0 * ca, pole_r0 * sa, 0.0, u_pole, 1.0 - 0.02, ca, sa, 0.0))
        ring0.append(len(verts))
        verts.append((pole_r1 * ca, pole_r1 * sa, 218.0, u_pole, 1.0 - 0.10, ca, sa, 0.0))
        ring1.append(len(verts))
    for k in range(4):
        tris.append((ring0[k], ring0[k + 1], ring1[k + 1]))
        tris.append((ring0[k], ring1[k + 1], ring1[k]))

    # Subdivided flag cloth extending along +X from pole at Z=138..216 cm (10 x 5 grid)
    nx_seg, nz_seg = 10, 5
    grid: list[list[int]] = []
    for iz in range(nz_seg + 1):
        row = []
        tz = iz / float(nz_seg)
        z = 138.0 + tz * 78.0
        v_ue = 0.25 + tz * 0.70
        for ix in range(nx_seg + 1):
            tx = ix / float(nx_seg)
            x = 1.5 + tx * 124.0
            y = math.sin(tx * math.pi * 1.5) * 3.5 * tx
            verts.append((x, y, z, tx, 1.0 - v_ue, 0.0, 1.0, 0.0))
            row.append(len(verts))
        grid.append(row)
    for iz in range(nz_seg):
        for ix in range(nx_seg):
            a, b = grid[iz][ix], grid[iz][ix + 1]
            c, d = grid[iz + 1][ix + 1], grid[iz + 1][ix]
            tris.append((a, b, c))
            tris.append((a, c, d))

    for vx, vy, vz, u, v, nx, ny, nz in verts:
        lines.append(f"v {vx:.4f} {vy:.4f} {vz:.4f}")
        lines.append(f"vt {u:.5f} {v:.5f}")
        lines.append(f"vn {nx:.5f} {ny:.5f} {nz:.5f}")
    for a, b, c in tris:
        lines.append(f"f {a}/{a}/{a} {b}/{b}/{b} {c}/{c}/{c}")
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {out_path.name} ({len(verts)} verts, {len(tris)} tris)")


def generate_giant_banner_obj(out_path: Path) -> None:
    """15m x 9m subdivided giant surfer tifo banner (X=depth down slope, Y=width along stand)."""
    lines = ["# FM27 Phase 3A giant surfer tifo banner (15m x 9m, UE cm Z-up)", "o SM_CrowdGiantBanner"]
    nx_seg, ny_seg = 12, 16
    depth_cm = 900.0
    width_cm = 1500.0
    verts = []
    grid: list[list[int]] = []
    for ix in range(nx_seg + 1):
        row = []
        tx = ix / float(nx_seg)
        x = (tx - 0.5) * depth_cm
        for iy in range(ny_seg + 1):
            ty = iy / float(ny_seg)
            y = (ty - 0.5) * width_cm
            # Gentle pillowed dome so the surfer cloth sits cleanly above raised crowd hands
            dome = math.sin(tx * math.pi) * math.sin(ty * math.pi) * 28.0
            verts.append((x, y, dome, ty, 1.0 - tx, 0.0, 0.0, 1.0))
            row.append(len(verts))
        grid.append(row)
    tris = []
    for ix in range(nx_seg):
        for iy in range(ny_seg):
            a, b = grid[ix][iy], grid[ix][iy + 1]
            c, d = grid[ix + 1][iy + 1], grid[ix + 1][iy]
            tris.append((a, b, c))
            tris.append((a, c, d))
    for vx, vy, vz, u, v, nx, ny, nz in verts:
        lines.append(f"v {vx:.4f} {vy:.4f} {vz:.4f}")
        lines.append(f"vt {u:.5f} {v:.5f}")
        lines.append(f"vn {nx:.5f} {ny:.5f} {nz:.5f}")
    for a, b, c in tris:
        lines.append(f"f {a}/{a}/{a} {b}/{b}/{b} {c}/{c}/{c}")
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {out_path.name} ({len(verts)} verts, {len(tris)} tris)")


def generate_confetti_obj(out_path: Path) -> None:
    """Small 9cm x 5cm two-tri confetti strip for celebration bursts."""
    lines = [
        "# FM27 Phase 3A confetti strip quad (9cm x 5cm, UE cm Z-up)",
        "o SM_CrowdConfetti",
        "v -4.5000 -2.5000 0.0000",
        "vt 0.0 1.0",
        "vn 0.0 0.0 1.0",
        "v 4.5000 -2.5000 0.0000",
        "vt 1.0 1.0",
        "vn 0.0 0.0 1.0",
        "v 4.5000 2.5000 0.0000",
        "vt 1.0 0.0",
        "vn 0.0 0.0 1.0",
        "v -4.5000 2.5000 0.0000",
        "vt 0.0 0.0",
        "vn 0.0 0.0 1.0",
        "f 1/1/1 2/2/2 3/3/3",
        "f 1/1/1 3/3/3 4/4/4",
    ]
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {out_path.name} (4 verts, 2 tris)")


def generate_default_pbr_textures() -> None:
    white = np.full((4, 4, 4), 255, dtype=np.uint8)
    Image.fromarray(white, mode="RGBA").save(GEN_DIR / "T_DefaultWhite_4x4.png")
    flat_nrm = np.zeros((4, 4, 3), dtype=np.uint8)
    flat_nrm[..., 0] = 128
    flat_nrm[..., 1] = 128
    flat_nrm[..., 2] = 255
    Image.fromarray(flat_nrm, mode="RGB").save(GEN_DIR / "T_DefaultFlatNormal_4x4.png")
    print("Wrote T_DefaultWhite_4x4.png and T_DefaultFlatNormal_4x4.png")


def main() -> None:
    GEN_DIR.mkdir(parents=True, exist_ok=True)
    generate_spectator_and_vat()
    generate_crowd_flag_obj(GEN_DIR / "SM_CrowdFlag.obj")
    generate_giant_banner_obj(GEN_DIR / "SM_CrowdGiantBanner.obj")
    generate_confetti_obj(GEN_DIR / "SM_CrowdConfetti.obj")
    generate_default_pbr_textures()


if __name__ == "__main__":
    main()
