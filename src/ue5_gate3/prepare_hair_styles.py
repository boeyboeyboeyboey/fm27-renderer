"""Hair, beards and head paint for players without a face pack head, from Epic's MetaHuman cards (export_epic_hair.py).

Our player heads are Epic's groom head scaled by about 1.11 (checked over the shared UV layout, median error 0.3 mm), so
every card style is first moved from the head Epic made it on (heads.json) onto the groom head, then placed by one similarity
transform; nothing is shaped by hand. Where our head or neck sits outside Epic's, cards that Epic had on its skin are lifted
back to the skin (push_out).
  python src/ue5_gate3/prepare_hair_styles.py [--only Messy,Beard1]
Writes downloads/stage_b_assets/hair: SM_Hair_<style>_L<n>.fbx in HeadAnchor space (male BT2), T_Hair_<style>.png (grey
strand shade, cover in alpha), T_Paint_<name>.png (what is painted on the skin, head UVs) and fit.json (the ten heads).
"""

from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path
import subprocess
import sys

try:                                                          # Unreal's Python has no numpy and only reads the tables below
    import numpy as np
except ImportError:
    np = None

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "downloads" / "third_party" / "epic_metahuman_hair" / "raw"
BODIES = ROOT / "downloads" / "stage_b_assets"
OUT = BODIES / "hair"
WORK = OUT / "work"
BLENDER = Path("C:/Program Files/Blender Foundation/Blender 5.3/blender.exe")
ANCHOR_Z = 1.48            # HeadAnchor height in the body's bind pose, metres
PAINT = 1024

# Our style name -> Epic's styles (hair, or beard plus moustache), and how far the hair stands off the head (1 = as made).
STYLES: dict[str, tuple[tuple[str, ...], float]] = {
    "AfroFade": (("Hair_S_AfroFade",), 1.0),
    "Messy": (("Hair_S_Messy",), 1.0),
    "Coil": (("Hair_S_Coil",), 1.0),
    "BrushCut": (("Hair_S_BrushCut",), 1.0),
    "CurlyFade": (("Hair_S_CurlyFade",), 1.0),
    "SideSweep": (("Hair_S_SideSweptFringe",), 1.0),
    "SlickBack": (("Hair_S_SlickBack",), 1.0),
    "SweptUp": (("Hair_S_SweptUp",), 1.0),
    "Clean": (("Hair_S_Clean",), 1.0),
    "Casual": (("Hair_S_Casual",), 1.0),
    "Pixie": (("Hair_S_Pixie",), 1.0),
    "PulledBack": (("Hair_S_PulledBack",), 1.0),
    "BobLayered": (("Hair_S_BobLayered",), 1.0),
    "Layered": (("Hair_M_Layered",), 1.0),
    "Braids": (("Hair_M_TwistedBraids",), 1.0),
    "Cornrows": (("Hair_S_Cornrows",), 1.0),
    "Ponytail": (("Hair_S_LowPonytail",), 1.0),
    "Afro": (("Hair_L_AfroCurly",), 0.85),
    "AfroSmall": (("Hair_L_AfroCurly",), 0.50),
    "BobCurly": (("Hair_M_BobCurly",), 1.0),
    "BobBangs": (("Hair_M_BobBangs",), 1.0),
    "BobStraight": (("Hair_M_BobStraight",), 1.0),
    "BobMessy": (("Hair_M_BobMessy",), 1.0),
    "UpdoBuns": (("Hair_S_UpdoBuns",), 1.0),
    "UpdoBraids": (("Hair_S_UpdoBraids",), 1.0),
    "Updo": (("Hair_S_Updo",), 1.0),
    "HalfUp": (("Hair_L_MessyClumps",), 1.0),
    "Goatee": (("Goatee_M_Soulpatch", "Mustache_S_Full"), 1.0),
    "Beard1": (("Beard_S_Full", "Mustache_S_Full"), 1.0),
    "Beard2": (("Beard_S_Curly", "Mustache_S_Curly"), 1.0),
    "Beard3": (("Beard_M_Curly", "Mustache_M_Curly"), 1.0),
    "Beard4": (("Beard_L_Full", "Mustache_L_Full"), 1.0),
    "Moustache": (("Mustache_L_Full",), 1.0),
}
SCALP_SHOWS = ("Cornrows", "Braids", "UpdoBraids")     # the rows of skin between the braids belong there
# Painted only: shaved heads, stubble and eyebrows. Epic's own painted maps, added up.
PAINTED: dict[str, tuple[str, ...]] = {
    "Buzz": ("Hair_S_BuzzCut_baked",),
    "CoilBuzz": ("Hair_S_CoilBuzzCut_baked",),
    "Stubble1": ("Beard_S_Stubble_baked", "Mustache_S_Stubble_baked"),
    "Stubble2": ("Beard_M_Stubble_baked", "Mustache_M_Stubble_baked"),
    "Stubble3": ("Beard_S_Stubble_baked", "Beard_M_Stubble_baked", "Mustache_L_Stubble_baked"),
    "Brow1": ("Eyebrows_M_Full_baked",),
    "Brow2": ("Eyebrows_M_Dense_baked",),
    "Brow3": ("Eyebrows_M_Messy_baked",),
    "Brow4": ("Eyebrows_M_Thick_baked",),
    "Brow5": ("Eyebrows_M_Wide_baked",),
    "BrowF1": ("Eyebrows_M_Natural_baked",),
    "BrowF2": ("Eyebrows_M_Thin_baked",),
    "BrowF3": ("Eyebrows_M_SlightArch_baked",),
}
# Epic made every groom on one of three heads (heads.json, from the in-engine bindings). Each head is the same mesh, UV layout
# and topology but not the same size or shape, so cards are first moved from their own head onto MH_Groom_Head.
HEADS_JSON = ROOT / "downloads" / "third_party" / "epic_metahuman_hair" / "heads.json"
HEAD_FILES = {"MH_Groom_Head": "MH_Groom_Head", "SKM_Groom_Head_Legacy01": "SKM_Groom_Head_Legacy01",
              "SKM_Groom_Head_Legacy02": "SKM_Groom_Head_Legacy02"}
BROW_Z, JAW_Z = 1.515, 1.44    # on MH_Groom_Head, metres: just above the eyes (scalp above this), below the mouth (jaw below this)
RIGID_MM = 3.0                 # both regions within this at p95: the similarity alone keeps Epic's shape; otherwise add the field
FIELD_STEP, FIELD_NEAR, FIELD_FAR = 0.01, 0.03, 0.08   # correction grid (m); full strength within NEAR of the skin, none past FAR
CLEARANCE, SPREAD, MAX_PUSH = 0.0015, 0.015, 0.02   # m on our skin: least gap kept where Epic's cards were on the skin; falloff along the card; cap
BAKED_NAMES = {"Hair_S_BrushCut": "Hair_S_Brushcut"}     # Epic's own spelling
VARIANTS = [f"{g}_BT{i}" for g in ("Male", "Female") for i in range(5)]


# --- Blender side ------------------------------------------------------------------------------------------------------

def blender_main(only: list[str]) -> None:
    import bpy
    from mathutils import Vector
    from mathutils.bvhtree import BVHTree

    def load(path: Path):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.import_scene.fbx(filepath=str(path))
        obj = max((o for o in bpy.data.objects if o.type == "MESH"), key=lambda o: len(o.data.vertices))
        me = obj.data
        co = np.empty(len(me.vertices) * 3)
        me.vertices.foreach_get("co", co)
        mat = np.array(obj.matrix_world)
        co = co.reshape(-1, 3) @ mat[:3, :3].T + mat[:3, 3]
        me.calc_loop_triangles()
        tri = np.empty(len(me.loop_triangles) * 3, int)
        me.loop_triangles.foreach_get("loops", tri)
        vert = np.empty(len(me.loops), int)
        me.loops.foreach_get("vertex_index", vert)
        uv = np.empty(len(me.loops) * 2)
        me.uv_layers[0].data.foreach_get("uv", uv)
        slot = np.empty(len(me.loop_triangles), int)
        me.loop_triangles.foreach_get("material_index", slot)
        nrm = np.empty(len(me.loops) * 3)
        me.corner_normals.foreach_get("vector", nrm)
        nrm = nrm.reshape(-1, 3) @ np.linalg.inv(mat[:3, :3])
        nrm /= np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-9)
        tri = tri.reshape(-1, 3)
        return {"co": co, "tri": vert[tri], "uv": uv.reshape(-1, 2)[tri], "nrm": nrm[tri], "slot": slot,
                "slots": [s.name for s in obj.material_slots]}

    WORK.mkdir(parents=True, exist_ok=True)
    head = load(RAW / "MH_Groom_Head.fbx")
    face = head["slot"] == 0
    groom = {k: head[k][face] for k in ("tri", "uv", "nrm")} | {"co": head["co"]}

    # 1. The ten player heads against the groom head: same UV layout, so the same UV is the same spot on the skin.
    fit = similarity_fits(load, groom)
    (OUT / "fit.json").write_text(json.dumps(fit, indent=1), encoding="utf-8")
    ref = fit["Male_BT2"]
    scale, shift = ref["scale"], np.array(ref["shift"]) - (0.0, 0.0, ANCHOR_Z)

    # The head each style was made on, moved onto the groom head (similarity, plus a smooth field where that is not close enough).
    on_groom = uv_lookup(groom)
    wanted = source_heads()
    heads = {"MH_Groom_Head": {"scale": 1.0, "rot": np.eye(3).tolist(), "shift": [0.0, 0.0, 0.0], "grid": None, "field": False,
                               "bvh": skin_bvh(groom["co"], groom["tri"])}}
    for name in sorted({wanted[s_] for sources, _ in STYLES.values() for s_ in sources}):
        if name not in heads:
            heads[name] = fit_source_head(load, groom, on_groom, name)
    (OUT / "head_fits.json").write_text(json.dumps({k: {a: b for a, b in v.items() if a not in ("grid", "bvh")} for k, v in heads.items()},
                                                   indent=1), encoding="utf-8")

    # What renders at the back of the head and the neck: the body's head and neck slots, in the final frame.
    body = load(BODIES / "SKM_FM27_Player_Male_BT2.fbx")
    mine = np.isin(body["slot"], [body["slots"].index("Head"), body["slots"].index("Neck")])
    ours = skin_bvh(body["co"] - (0.0, 0.0, ANCHOR_Z), body["tri"][mine])
    pushed = {}

    # 2. Points all over the head in UV space, for the paint under the cards.
    pos, nor, seen = raster_head(groom, 512)
    skull = BVHTree.FromPolygons([tuple(p) for p in groom["co"]], groom["tri"].tolist())

    for style, (sources, stand) in STYLES.items():
        if only and style not in only:
            continue
        for out_lod, lod in enumerate((0, 1, 3, 4)):
            parts = []
            for part, source in enumerate(sources):
                files = sorted(RAW.glob(f"{source}_g*_l{lod}.fbx")) or sorted(RAW.glob(f"{source}_g*_l2.fbx"))
                for path in files:
                    cards = load(path)
                    cards["co"] = to_groom_head(heads[wanted[source]], cards["co"])
                    cards["nrm"] = cards["nrm"] @ np.array(heads[wanted[source]]["rot"]).T
                    cards["src"] = [wanted[source]] * len(cards["co"])
                    if len(sources) == 2:                     # two atlases side by side
                        cards["uv"] = cards["uv"] * (0.5, 1.0) + (0.5 * part, 0.0)
                    parts.append(cards)
            base = np.cumsum([0] + [len(p["co"]) for p in parts])
            co = np.concatenate([p["co"] for p in parts])
            tri = np.concatenate([p["tri"] + b for p, b in zip(parts, base)])
            uv = np.concatenate([p["uv"] for p in parts])
            nrm = np.concatenate([p["nrm"] for p in parts])
            if stand != 1.0:
                for i, p in enumerate(co):
                    near, _, _, _ = skull.find_nearest(Vector(p))
                    co[i] = np.array(near) + (p - np.array(near)) * stand
            move, most = push_out(co, [n for p in parts for n in p["src"]], heads, ours, scale, shift)
            co = co + move
            pushed.setdefault(style, {})[f"L{out_lod}"] = {"max_mm": round(most, 2), "points": int((np.linalg.norm(move, axis=1) > 1e-6).sum())}
            if out_lod == 1:
                np.savez(WORK / f"{style}_under.npz", hits=under_cards(BVHTree, Vector, co, tri, uv, pos, nor, seen))
            write_fbx(bpy, f"SM_Hair_{style}_L{out_lod}", co * scale + shift, tri, uv, nrm)
            print(f"[hair] {style} L{out_lod}: {len(tri)} triangles")
    np.savez(WORK / "seen.npz", seen=seen)
    log = OUT / "nape_push.json"
    pushed = (json.loads(log.read_text(encoding="utf-8")) if log.exists() else {}) | pushed
    log.write_text(json.dumps(pushed, indent=1), encoding="utf-8")


def uv_lookup(groom, grid: int = 256):
    """Function: UV points (n, 2) -> the groom head's position at that UV (n, 3), NaN where the UV is not covered."""
    tri_uv, tri_co = groom["uv"], groom["co"][groom["tri"]]
    cell = defaultdict(list)
    low, high = np.floor(tri_uv.min(1) * grid).astype(int), np.floor(tri_uv.max(1) * grid).astype(int)
    for i, (a, b) in enumerate(zip(low, high)):
        if (b - a).max() <= 12:
            for x in range(a[0], b[0] + 1):
                for y in range(a[1], b[1] + 1):
                    cell[(x, y)].append(i)

    def on_groom(q):
        found = np.full((len(q), 3), np.nan)
        for k, p in enumerate(q):
            near = cell.get((int(p[0] * grid), int(p[1] * grid)))
            if not near:
                continue
            t = tri_uv[near]
            w = barycentric(t, p)
            j = w.min(1).argmax()
            if w[j].min() > -0.02:
                found[k] = w[j] @ tri_co[near[j]]
        return found

    return on_groom


def similarity(a, b):
    ca, cb = a.mean(0), b.mean(0)
    u, s, vt = np.linalg.svd((a - ca).T @ (b - cb))
    d = np.array([1.0, 1.0, np.sign(np.linalg.det(u @ vt))])
    rot = (u * d @ vt).T
    sc = (s * d).sum() / ((a - ca) ** 2).sum()
    return sc, rot, cb - sc * rot @ ca


def ransac_similarity(a, b, tol: float, scale_range=(0.8, 1.25)):
    """Similarity a -> b over the points that agree (the mouth shares the UV space, so not all do). Returns (sc, rot, tr, keep)."""
    rng, best = np.random.default_rng(0), None
    for _ in range(300):
        pick = rng.choice(len(a), 4, replace=False)
        sc, rot, tr = similarity(a[pick], b[pick])
        good = np.linalg.norm(a @ (sc * rot).T + tr - b, axis=1) < tol
        if scale_range[0] < sc < scale_range[1] and (best is None or good.sum() > best.sum()):
            best = good
    if best is None:
        raise RuntimeError(f"no 4-point sample gave a scale inside {scale_range}: the heads do not share a UV layout")
    for _ in range(6):
        sc, rot, tr = similarity(a[best], b[best])
        err = np.linalg.norm(a @ (sc * rot).T + tr - b, axis=1)
        best = err < tol * 1.25
    return sc, rot, tr, best


def head_points(body, slot_name: str, on_groom):
    """Vertices of one slot of a head mesh: (vertex ids, their positions, the groom head's position at the same UV)."""
    mine = body["slot"] == body["slots"].index(slot_name)
    vert, _ = np.unique(np.c_[body["tri"][mine].ravel(), np.round(body["uv"][mine].reshape(-1, 2), 5)], axis=0, return_index=True)
    there = on_groom(vert[:, 1:])
    ok = ~np.isnan(there[:, 0])
    ids = vert[ok, 0].astype(int)
    return ids, body["co"][ids], there[ok]


def source_heads() -> dict[str, str]:
    """Groom name -> the head Epic made it on (name of the head mesh)."""
    rows = json.loads(HEADS_JSON.read_text(encoding="utf-8"))
    return {r["groom"]: r["source"].rsplit("/", 1)[-1].split(".")[0] for r in rows}


def smooth_step(x):
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3.0 - 2.0 * x)


def fit_source_head(load, groom, on_groom, name: str) -> dict:
    """Similarity from head `name` onto MH_Groom_Head by UV correspondence (RANSAC), its residuals by region, and, where the
    residual is over RIGID_MM, a smooth field of what is left over (the part the similarity cannot move)."""
    from mathutils.kdtree import KDTree

    head = load(RAW / f"{HEAD_FILES[name]}.fbx")
    ids, a, b = head_points(head, head["slots"][0], on_groom)
    sc, rot, tr, keep = ransac_similarity(a, b, 0.012, (0.5, 1.5))
    mapped = a @ (sc * rot).T + tr
    err = np.linalg.norm(mapped - b, axis=1) * 1000.0
    keep = err < 15.0                                        # the mouth shares the UV space: ignore points that do not agree

    def stats(mask):
        e = err[mask & keep]
        return {"points": int(len(e)), "median_mm": float(np.median(e)), "p95_mm": float(np.percentile(e, 95))}

    regions = {"all": np.ones(len(b), bool), "scalp": b[:, 2] > BROW_Z, "jaw": (b[:, 2] < JAW_Z) & (b[:, 1] < 0.0)}
    out = {"scale": float(sc), "rot": rot.tolist(), "shift": tr.tolist(), "inliers": int(keep.sum()), "points": len(a),
           **{k: stats(m) for k, m in regions.items()}}
    out["field"] = bool(max(out["scalp"]["p95_mm"], out["jaw"]["p95_mm"]) > RIGID_MM)
    print(f"[hair] head {name}: scale {sc:.4f}, scalp p95 {out['scalp']['p95_mm']:.2f} mm, jaw p95 {out['jaw']['p95_mm']:.2f} mm, "
          f"field {out['field']}")
    out["grid"] = None
    out["bvh"] = None
    if out["field"]:
        m, d = mapped[keep], (b - mapped)[keep]             # skin points on MH, and the way each still has to move
        tree = KDTree(len(m))
        for i, p in enumerate(m):
            tree.insert(p, i)
        tree.balance()
        lo = m.min(0) - FIELD_FAR
        n = np.ceil((m.max(0) + FIELD_FAR - lo) / FIELD_STEP).astype(int) + 1
        grid = np.zeros((*n, 3))
        for ix in range(n[0]):
            for iy in range(n[1]):
                for iz in range(n[2]):
                    at = lo + np.array([ix, iy, iz]) * FIELD_STEP
                    near = tree.find_n(at, 24)
                    dist = near[0][2]
                    if dist >= FIELD_FAR:
                        continue
                    w = np.exp(-(np.array([r for _, _, r in near]) / 0.01) ** 2) + 1e-9
                    grid[ix, iy, iz] = (w @ d[[i for _, i, _ in near]]) / w.sum() * (1.0 - smooth_step((dist - FIELD_NEAR) / (FIELD_FAR - FIELD_NEAR)))
        out["grid"] = (lo, grid)
    out["bvh"] = skin_bvh(to_groom_head(out, head["co"]), head["tri"][head["slot"] == 0])
    return out


def skin_bvh(co, tri):
    from mathutils.bvhtree import BVHTree
    return BVHTree.FromPolygons([tuple(p) for p in co], tri.tolist())


def push_out(co, src, heads, ours, scale, shift):
    """Cards that sat on Epic's skin but sink into ours (our head and neck are a little different) go back out.
    co: card points on the groom head (n, 3); src: the head each point was made on; ours: BVH of our head and neck in the final
    frame, which is co * scale + shift. A point is lifted along our surface normal to min(Epic's own gap, CLEARANCE) when it is
    under that now; points Epic put inside its own head stay. Neighbours within SPREAD follow with a smooth falloff.
    Returns the move in the groom-head frame, and the largest move in mm."""
    from mathutils import Vector
    from mathutils.kdtree import KDTree

    mine = co * scale + shift
    push, direct = np.zeros_like(co), []
    for i, p in enumerate(mine):
        at = Vector(p)
        loc, nrm, _, _ = ours.find_nearest(at)
        gap = (at - loc).dot(nrm)
        if gap >= CLEARANCE:
            continue
        loc2, nrm2, _, _ = heads[src[i]]["bvh"].find_nearest(Vector(co[i]))
        epic = (Vector(co[i]) - loc2).dot(nrm2) * scale
        if epic < 0.0:
            continue
        move = min(min(epic, CLEARANCE) - gap, MAX_PUSH)
        if move > 0.0:
            push[i] = np.array(nrm) * move
            direct.append(i)
    if direct:
        tree = KDTree(len(co))
        for i, p in enumerate(co):
            tree.insert(p, i)
        tree.balance()
        spread = push.copy()
        for i in direct:
            for _, j, dist in tree.find_range(co[i], SPREAD / scale):
                f = push[i] * smooth_step(1.0 - dist * scale / SPREAD)
                if f @ f > spread[j] @ spread[j]:
                    spread[j] = f
        push = spread
    return push / scale, float(np.linalg.norm(push, axis=1).max() * 1000.0)


def to_groom_head(fit: dict, co):
    """Card points on a source head -> MH_Groom_Head space."""
    out = co @ (fit["scale"] * np.array(fit["rot"])).T + np.array(fit["shift"])
    if fit["grid"] is None:
        return out
    lo, grid = fit["grid"]
    f = (out - lo) / FIELD_STEP
    inside = ((f >= 0.0) & (f <= np.array(grid.shape[:3]) - 1.001)).all(1)
    i0 = np.clip(np.floor(f).astype(int), 0, np.array(grid.shape[:3]) - 2)
    t = np.clip(f - i0, 0.0, 1.0)
    move = np.zeros_like(out)
    for dx in (0, 1):
        for dy in (0, 1):
            for dz in (0, 1):
                w = (t[:, 0] if dx else 1 - t[:, 0]) * (t[:, 1] if dy else 1 - t[:, 1]) * (t[:, 2] if dz else 1 - t[:, 2])
                move += w[:, None] * grid[i0[:, 0] + dx, i0[:, 1] + dy, i0[:, 2] + dz]
    return out + move * inside[:, None]


def similarity_fits(load, groom) -> dict:
    on_groom = uv_lookup(groom)
    out = {}
    for name in VARIANTS:
        body = load(BODIES / f"SKM_FM27_Player_{name}.fbx")
        _, b, a = head_points(body, "Head", on_groom)
        sc, rot, tr, best = ransac_similarity(a, b, 0.012)
        # The turn is under 0.1 degrees, so it is left out.
        tr = (b[best] - sc * a[best]).mean(0)
        err = np.linalg.norm(sc * a[best] + tr - b[best], axis=1) * 1000.0
        out[name] = {"scale": float(sc), "shift": tr.tolist(), "points": int(best.sum()),
                     "err_mm_median": float(np.median(err)), "err_mm_p95": float(np.percentile(err, 95))}
        print(f"[hair] {name}: {out[name]}")
        if out[name]["err_mm_p95"] > 3.0 or best.sum() < 3000:
            raise RuntimeError(f"{name} does not match Epic's groom head")
    return out


def barycentric(t, p):
    v0, v1, v2 = t[:, 1] - t[:, 0], t[:, 2] - t[:, 0], p - t[:, 0]
    d = v0[:, 0] * v1[:, 1] - v0[:, 1] * v1[:, 0]
    d = np.where(np.abs(d) < 1e-14, 1e-14, d)
    b = (v2[:, 0] * v1[:, 1] - v2[:, 1] * v1[:, 0]) / d
    c = (v0[:, 0] * v2[:, 1] - v0[:, 1] * v2[:, 0]) / d
    return np.stack([1.0 - b - c, b, c], axis=1)


def raster_head(groom, size: int):
    pos, nor = np.zeros((size, size, 3)), np.zeros((size, size, 3))
    seen = np.zeros((size, size), bool)
    for uv, vert, nrm in zip(groom["uv"], groom["tri"], groom["nrm"]):
        px = uv * size - 0.5
        lo, hi = np.maximum(np.floor(px.min(0)).astype(int), 0), np.minimum(np.ceil(px.max(0)).astype(int), size - 1)
        if (hi - lo).max() > 40 or (hi < lo).any():
            continue
        x, y = np.meshgrid(np.arange(lo[0], hi[0] + 1), np.arange(lo[1], hi[1] + 1))
        w = barycentric(np.broadcast_to(px, (x.size, 3, 2)), np.stack([x.ravel(), y.ravel()], 1).astype(float))
        hit = w.min(1) > -0.05
        gx, gy = x.ravel()[hit], y.ravel()[hit]
        pos[gy, gx], nor[gy, gx], seen[gy, gx] = w[hit] @ groom["co"][vert], w[hit] @ nrm, True
    nor /= np.maximum(np.linalg.norm(nor, axis=2, keepdims=True), 1e-9)
    return pos, nor, seen


def under_cards(bvh_type, vec, co, tri, uv, pos, nor, seen):
    """For each spot on the head: the card spots (atlas UV) straight above it, up to 1.2 cm away, at most five."""
    bvh = bvh_type.FromPolygons([tuple(p) for p in co], tri.tolist())
    hits = np.full(seen.shape + (5, 2), -1.0, np.float32)
    for y, x in zip(*np.nonzero(seen)):
        if pos[y, x, 2] < 1.36:                               # neck and shoulders
            continue
        way = vec(nor[y, x])
        at, left = vec(pos[y, x]) - way * 0.002, 0.014
        for k in range(5):
            spot, _, face, dist = bvh.ray_cast(at, way, left)
            if spot is None:
                break
            a, b, c = (vec(co[i]) for i in tri[face])
            n = (b - a).cross(c - a)
            area = max(n.dot(n), 1e-18)
            wb, wc = n.dot((spot - a).cross(c - a)) / area, n.dot((b - a).cross(spot - a)) / area
            hits[y, x, k] = uv[face].T @ np.array([1.0 - wb - wc, wb, wc])
            at, left = spot + way * 0.0002, left - dist - 0.0002
    return hits


def write_fbx(bpy, name: str, co_m, tri, uv, nrm) -> None:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.context.scene.unit_settings.system = "METRIC"
    bpy.context.scene.unit_settings.scale_length = 0.01
    me = bpy.data.meshes.new(name)
    me.from_pydata((co_m * 100.0).tolist(), [], tri.tolist())
    layer = me.uv_layers.new(name="UVMap")
    layer.data.foreach_set("uv", uv.reshape(-1))
    me.polygons.foreach_set("use_smooth", np.ones(len(tri), bool))
    me.normals_split_custom_set(nrm.reshape(-1, 3).tolist())
    obj = bpy.data.objects.new(name, me)
    bpy.context.collection.objects.link(obj)
    me.materials.append(bpy.data.materials.new("Hair"))
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.export_scene.fbx(filepath=str(OUT / f"{name}.fbx"), use_selection=True, object_types={"MESH"}, axis_forward="-Y",
                             axis_up="Z", global_scale=1.0, apply_scale_options="FBX_SCALE_ALL", mesh_smooth_type="FACE")


# --- pictures ----------------------------------------------------------------------------------------------------------

def open_map(name: str, size: int):
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = None
    img = Image.open(RAW / f"{name}.png").convert("RGBA")
    return np.asarray(img.resize((size, size), Image.BOX), dtype=np.float32) / 255.0


def card_picture(source: str, size: int):
    """Grey shade per strand (its own seed, darker at the root and deep in the card), and cover."""
    att, tan = open_map(f"{source}_Att", size), open_map(f"{source}_Tan", size)
    cover, depth, seed, along = att[..., 0], att[..., 1], att[..., 2], tan[..., 3]
    shade = 0.62 * (0.72 + 0.56 * seed) * (0.55 + 0.45 * np.clip(along / 0.35, 0.0, 1.0)) * (0.80 + 0.28 * depth)
    # Shrinking thins the strands out. Bring back the share of the card that is solid at full size.
    full = open_map(f"{source}_Att", 4096)[..., 0]
    solid = (full > 0.4).mean()
    gain = 0.40 / max(float(np.quantile(cover, 1.0 - solid)), 0.05)
    return shade, np.clip(cover * max(gain, 1.0), 0.0, 1.0)


def save_paint(name: str, cover) -> None:
    from PIL import Image
    Image.fromarray((np.clip(cover, 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8), "L").save(OUT / f"T_Paint_{name}.png")


def fill_partings(under):
    """Paint of the gaps inside a hair style up to about 2 cm wide. Epic's cards leave partings that wide, and bare scalp in them
    looked like a bald strip. The outline of the hair stays."""
    from PIL import Image, ImageFilter

    small = Image.fromarray((under * 255).astype(np.uint8)).resize((PAINT // 4, PAINT // 4), Image.BOX).filter(ImageFilter.GaussianBlur(1))
    closed = small.filter(ImageFilter.MaxFilter(17)).filter(ImageFilter.MinFilter(17)).filter(ImageFilter.GaussianBlur(2))
    closed = np.asarray(closed.resize((PAINT, PAINT), Image.BICUBIC), np.float32) / 255.0
    return np.maximum(under, np.clip(closed * 1.6, 0.0, 0.95) * np.clip(closed * 4.0 - 0.6, 0.0, 1.0))


def pictures(only: list[str]) -> None:
    from PIL import Image, ImageFilter

    seen = np.load(WORK / "seen.npz")["seen"]
    scalp = open_map("Hair_S_BuzzCut_baked", 512)[..., 3] > 0.05
    scalp = Image.fromarray((scalp * 255).astype(np.uint8)).filter(ImageFilter.MaxFilter(25)).filter(ImageFilter.GaussianBlur(5))
    scalp = np.asarray(scalp, np.float32) / 255.0
    for style, (sources, _) in STYLES.items():
        if only and style not in only:
            continue
        made = [card_picture(s, 1024 if len(sources) == 2 else 2048) for s in sources]
        shade, cover = (np.concatenate([m[k] for m in made], axis=1) for k in (0, 1))
        rgb = np.clip(shade, 0.0, 1.0) ** (1.0 / 2.2)
        Image.fromarray((np.dstack([rgb, rgb, rgb, cover]) * 255.0 + 0.5).astype(np.uint8), "RGBA").save(OUT / f"T_Hair_{style}.png")

        # Paint under the cards: what the cards above each spot hide, looked up in a blurred cover map.
        soft = np.asarray(Image.fromarray((cover * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(8)), np.float32) / 255.0
        hits = np.load(WORK / f"{style}_under.npz")["hits"]
        px = np.clip((hits[..., 0] * cover.shape[1]).astype(int), 0, cover.shape[1] - 1)
        py = np.clip(((1.0 - hits[..., 1]) * cover.shape[0]).astype(int), 0, cover.shape[0] - 1)
        through = np.where(hits[..., 0] >= 0.0, 1.0 - soft[py, px], 1.0).prod(axis=2)
        under = np.where(seen, 1.0 - through, 0.0)[::-1]                      # picture rows run down, V runs up
        if sources[0].startswith("Hair"):
            under = under * scalp
        under = np.asarray(Image.fromarray((under * 255).astype(np.uint8)).resize((PAINT, PAINT), Image.BICUBIC)
                           .filter(ImageFilter.GaussianBlur(3)), np.float32) / 255.0
        baked = [f"{BAKED_NAMES.get(s, s)}_baked" for s in sources if (RAW / f"{BAKED_NAMES.get(s, s)}_baked.png").exists()]
        for name in baked:
            under = np.maximum(under, open_map(name, PAINT)[..., 3])
        if sources[0].startswith("Hair") and style not in SCALP_SHOWS:
            under = fill_partings(under)
        save_paint(style, under)
        print(f"[hair] {style}: cover {cover.mean():.3f}, painted {under.mean():.3f}, baked {baked}")
    for name, sources in PAINTED.items():
        if not only or name in only:
            save_paint(name, np.sum([open_map(s, PAINT)[..., 3] for s in sources], axis=0))
    save_paint("None", np.zeros((4, 4), np.float32))


if __name__ == "__main__":
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else sys.argv[1:]
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    ap.add_argument("--blender", action="store_true")
    ap.add_argument("--pictures", action="store_true", help="only the pictures, from the last mesh run")
    args = ap.parse_args(argv)
    names = [n for n in args.only.split(",") if n]
    OUT.mkdir(parents=True, exist_ok=True)
    if args.blender:
        blender_main(names)
    else:
        if not args.pictures:
            subprocess.run([str(BLENDER), "-b", "--factory-startup", "--python-exit-code", "1", "--python", str(Path(__file__)),
                            "--", "--blender", "--only", args.only], check=True, stdout=sys.stdout)
        pictures(names)
