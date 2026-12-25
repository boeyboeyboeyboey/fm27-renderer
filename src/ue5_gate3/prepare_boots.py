"""Fits scans of real football boots to our players: both feet, on our skeleton, one FBX per design for men and one for women.

    blender -b --factory-startup --python prepare_boots.py -- [--designs F50,Predator] [--sexes Male,Female]

The scans are Google Scanned Objects (CC BY 4.0, "Copyright 2020 Google LLC", see SCANS for their names on fuel.gazebosim.org). Nothing of
their shape is changed apart from size, the bend at the toes and a collar that is widened to fit around the leg. Our socks end 8.6 cm above
the ground, higher than the collar of a real boot, so each boot also brings a short piece of sock that reaches down into it (slot Sock, laid
out as the socks of the kit).
"""
import argparse
import math
import sys
from pathlib import Path

import bpy
import numpy as np
from mathutils import Vector
from mathutils.kdtree import KDTree

ASSETS = Path(r"E:\Projects\fm27-renderer\downloads\stage_b_assets")
GSO = Path(r"E:\Projects\fm27-renderer\downloads\boots_gso")
SCANS = {"F50": "adizero_F50_TRX_FG_LEA", "Predator": "Predator_LZ_TRX_FG", "Predito": "Predito_LZ_TRX_FG_W", "F10": "F10_TRX_FG_ssscuo9tGxb",
         "F5": "F5_TRX_FG", "Pro11": "11pro_SL_TRX_FG"}
SCAN_IS_LEFT = False            # the scans are right shoes (arch on the +X side, toes to -Y), the left one is their mirror image
HEEL, FOREFOOT = 0.88, 0.27     # where the middle of a foot is taken, as a share of its length from the toes
LENGTH = {"Male": 0.293, "Female": 0.283}       # outside, for feet of 28 and 27 cm
SOCK_TOP, SOCK_DOWN = 0.096, 0.062              # the piece of sock, in metres above the ground
SEGMENTS = 40
COLLAR_LOW, COLLAR_HIGH = 0.042, 0.072          # between these heights a boot begins to give way to the leg
COLLAR_ROOM = 0.001                             # the inside of the collar stands this far off the sock
WALL = 0.004
HULL = 0.006                    # the old boots stand this much farther back than a real one
TEXTURE = 1024
PLAIN = {"F10": ((270, 332, 808, 842), (478, 524, 794, 842))}       # name and sign of one player: left, right, top, bottom


def slot_points(body, slot):
    me = body.data
    m = np.array(body.matrix_world)
    names = [s.name.split(".")[0] for s in body.material_slots]
    ids = sorted({v for p in me.polygons if names[p.material_index] == slot for v in p.vertices})
    co = np.array([me.vertices[i].co[:] for i in ids])
    return np.array(ids), co @ m[:3, :3].T + m[:3, 3]


def middle_line(p):
    """middle of the heel and of the forefoot of one foot with its toes roughly to -Y, and the direction from heel to toe"""
    axis = np.array([0.0, -1.0])
    for _ in range(4):
        side = np.array([-axis[1], axis[0]])
        along, across = p[:, :2] @ axis, p[:, :2] @ side
        toe, length = along.max(), np.ptp(along)
        spots = []
        for t in (HEEL, FOREFOOT):
            near = np.abs(toe - along - t * length) < 0.05 * length
            spots.append(axis * (toe - t * length) + side * (across[near].min() + across[near].max()) / 2)
        axis = (spots[1] - spots[0]) / np.linalg.norm(spots[1] - spots[0])
    return spots[0], spots[1], axis, (p[:, :2] @ axis).min()


def read_scan(name):
    bpy.ops.wm.obj_import(filepath=str(GSO / name / "model" / "meshes" / "model.obj"), forward_axis="Y", up_axis="Z")
    ob = bpy.context.selected_objects[0]
    me = ob.data
    co = np.array([v.co[:] for v in me.vertices])
    faces = [tuple(p.vertices) for p in me.polygons]
    uv = [[tuple(me.uv_layers[0].data[l].uv) for l in p.loop_indices] for p in me.polygons]
    bpy.data.objects.remove(ob, do_unlink=True)
    return co, faces, uv


def reach(points, centre, steps, pick, fill=True):
    """distance from the middle for each direction, the farthest or the nearest of the points there; gaps are filled or not a number"""
    d = points[:, :2] - centre
    angle, far = np.arctan2(d[:, 0], d[:, 1]), np.linalg.norm(d, axis=1)
    gap = np.abs((angle[None] - steps[:, None] + np.pi) % (2 * np.pi) - np.pi)
    out = np.array([pick(far[g < 0.13]) if (g < 0.13).any() else np.nan for g in gap])
    ok = ~np.isnan(out)
    if fill and ok.any():
        out = np.interp(steps, np.r_[steps[ok] - 2 * np.pi, steps[ok], steps[ok] + 2 * np.pi], np.tile(out[ok], 3))
    return out


def smooth(t):
    t = np.clip(t, 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def sock_uv(p, sign, middle):
    """as build_socks_mesh in prepare_stage_b3_player_meshes.py lays out the socks"""
    down = min(max((0.445 - max(p[2], 0.078)) / (0.445 - 0.055), 0.0), 1.0)        # lower down the kit picture has no sock
    out = (p[0] - middle[0]) * sign
    turn = min(max(0.5 + math.atan2(out, -(p[1] - middle[1])) / math.pi * 0.45, 0.0), 1.0)
    x = 794.0 + (1016.0 - 794.0) * turn if sign > 0 else 8.0 + (230.0 - 8.0) * turn
    return x / 1024.0, 1.0 - (436.0 + (692.0 - 436.0) * down) / 1024.0


def make(sex, design, body, arm, out_dir):
    scan, faces, uvs = read_scan(SCANS[design])
    scan[:, 2] -= scan[:, 2].min()
    low = scan[(scan[:, 2] > 0.012) & (scan[:, 2] < 0.05)]
    heel, _, axis, _ = middle_line(low)
    scan[:, :2] = (scan[:, :2] - heel) @ np.array([[-axis[1], -axis[0]], [axis[0], -axis[1]]])      # heel at 0, forefoot straight at -Y
    scan[:, 1] -= scan[:, 1].max()
    scan *= LENGTH[sex] / np.ptp(scan[:, 1])
    boot = slot_points(body, "Boots")[1]
    kit_ids, kit = slot_points(body, "KitCloth")
    groups = {g.index: g.name for g in body.vertex_groups}
    joint = {b: np.array(arm.matrix_world @ arm.data.bones[b].head_local) for b in ("ball_l", "ball_r")}

    verts, polys, slots, corner, weights = [], [], [], [], []
    for sign, tag in ((1.0, "l"), (-1.0, "r")):
        foot = boot[(boot[:, 0] * sign > 0) & (boot[:, 2] > 0.018) & (boot[:, 2] < 0.05)]
        heel, forefoot, axis, back = middle_line(foot)
        back += HULL                # the back of the heel along the foot
        middle = heel + axis * (back - heel @ axis)
        flip = sign < 0 if SCAN_IS_LEFT else sign > 0
        p = scan * ((-1.0, 1.0, 1.0) if flip else (1.0, 1.0, 1.0))
        turn = np.array([[-axis[1], -axis[0]], [axis[0], -axis[1]]])        # from -Y to the direction of the foot
        p[:, :2] = p[:, :2] @ turn.T + middle
        # The leg in the boot: how far the kit's sock reaches from its middle, for every direction and height
        near = (kit[:, 0] * sign > 0) & (kit[:, 2] < 0.150)
        ring, ids = kit[near], kit_ids[near]
        low = ring[ring[:, 2] < 0.100]
        centre = (low[:, :2].min(0) + low[:, :2].max(0)) / 2
        steps = np.linspace(-np.pi, np.pi, SEGMENTS, endpoint=False)
        leg = lambda z0, z1: reach(ring[(ring[:, 2] >= z0) & (ring[:, 2] < z1)], centre, steps, np.max)
        radius = leg(0.0, 0.094)
        levels = np.arange(0.062, 0.1301, 0.004)
        legs = [radius if z < 0.09 else leg(z - 0.006, z + 0.006) for z in levels]
        out = p[:, :2] - centre
        boot_angle, boot_far = np.arctan2(out[:, 0], out[:, 1]), np.linalg.norm(out, axis=1)

        def wall(z):
            """the inside of the boot at this height: 4 mm in from its outside, the lining of the scans is not reliable"""
            level = (np.abs(p[:, 2] - z) < 0.004) & (boot_far > 0.012) & (boot_far < 0.085)
            return reach(p[level], centre, steps, np.max, fill=False) - WALL if level.any() else np.full(SEGMENTS, np.nan)

        room = np.zeros(SEGMENTS)
        for z, wide in zip(levels, legs):
            room = np.fmax(room, wide + COLLAR_ROOM - wall(z))
        room = np.clip(room, 0.0, 0.016)
        for _ in range(3):
            room = np.maximum(room, (np.roll(room, 1) + 2.0 * room + np.roll(room, -1)) / 4.0)
        at = lambda values, angle: np.interp(angle, np.r_[steps, np.pi], np.r_[values, values[0]])
        give = at(room, boot_angle) * smooth((p[:, 2] - COLLAR_LOW) / (COLLAR_HIGH - COLLAR_LOW)) * smooth((0.075 - boot_far) / 0.03)
        p[:, :2] += out / np.maximum(boot_far, 1e-6)[:, None] * give[:, None]
        boot_far = boot_far + give
        print(f"[boots] {sex} {design} {tag}: collar widened by {1000 * room.mean():.1f} mm on average, {1000 * room.max():.1f} at most")
        tree = KDTree(len(ring))
        for i, c in enumerate(ring):
            tree.insert(Vector(c), i)
        tree.balance()

        def leg_weights(q):
            v = body.data.vertices[int(ids[tree.find(Vector(q))[1]])]
            w = {groups[g.group]: g.weight for g in v.groups if g.weight > 0.01}
            total = sum(w.values())
            return {b: x / total for b, x in w.items()}

        base = len(verts)
        verts += p.tolist()
        bend = smooth(((p[:, :2] - joint[f"ball_{tag}"][:2]) @ axis + 0.025) / 0.05)
        # The collar and the top of the tongue go with the sock, so that a stretched ankle does not come through them
        soft = smooth((p[:, 2] - 0.058) / 0.030) * smooth((at(radius, boot_angle) + 0.026 - boot_far) / 0.014)
        for q, w, k in zip(p.tolist(), bend.tolist(), soft.tolist()):
            mix = {f"foot_{tag}": (1.0 - w) * (1.0 - k), f"ball_{tag}": w * (1.0 - k)}
            if k > 0.0:
                for bone, x in leg_weights((q[0], q[1], max(q[2], 0.087))).items():
                    mix[bone] = mix.get(bone, 0.0) + k * x
            weights.append(mix)
        for f, t in zip(faces, uvs):
            polys.append(tuple(base + i for i in (f[::-1] if flip else f)))
            corner.append(t[::-1] if flip else t)
            slots.append(0)

        # the piece of sock: goes on where the kit's sock ends, down into the boot
        base = len(verts)
        heights = [SOCK_TOP, 0.089, 0.086, 0.080, 0.072, SOCK_DOWN]
        shin = kit[(kit[:, 0] * sign > 0.04) & (kit[:, 2] > 0.20) & (kit[:, 2] < 0.44)]
        shin_middle = shin[:, :2].mean(0)
        for z in heights:
            own = radius - (0.0035 if z > 0.088 else 0.0004)        # hidden in the kit's sock above its end, level with it below
            inside = own if z > 0.088 else np.fmin(own, wall(z) - 0.001) - max(0.080 - z, 0.0) * 0.55       # narrower with depth, out of the way of a bent ankle
            for a, r in zip(steps, inside):
                q = (centre[0] + math.sin(a) * r, centre[1] + math.cos(a) * r, z)
                verts.append(list(q))
                weights.append(leg_weights((q[0], q[1], max(z, 0.087))))
        for i in range(len(heights) - 1):
            for k in range(SEGMENTS):
                n = (k + 1) % SEGMENTS
                f = [base + i * SEGMENTS + k, base + i * SEGMENTS + n, base + (i + 1) * SEGMENTS + n, base + (i + 1) * SEGMENTS + k]
                t = [sock_uv(verts[j], sign, shin_middle) for j in f]
                if max(x for x, _ in t) - min(x for x, _ in t) > 0.1:       # the ring closes at the back of the leg
                    edge = max(x for x, _ in t)
                    t = [(edge, y) for _, y in t]
                polys.append(tuple(f)); corner.append(t); slots.append(1)

    me = bpy.data.meshes.new("m")
    inv = np.linalg.inv(np.array(body.matrix_world))
    me.from_pydata((np.array(verts) @ inv[:3, :3].T + inv[:3, 3]).tolist(), [], polys)
    for name in ("Boot", "Sock"):
        me.materials.append(bpy.data.materials.new(name))
    me.polygons.foreach_set("material_index", slots)
    me.polygons.foreach_set("use_smooth", [True] * len(polys))
    for layer in ("UVMap", "Second", "PrintUV"):        # the kit material reads the third layer, socks lie the same in both
        l = me.uv_layers.new(name=layer)
        l.data.foreach_set("uv", np.array([c for t in corner for c in t], float).ravel())
    me.update()
    name = f"SKM_FM27_Boots_{design}_{sex}"
    ob = bpy.data.objects.new(name, me)
    bpy.context.collection.objects.link(ob)
    ob.matrix_world = body.matrix_world
    used = {b: ob.vertex_groups.new(name=b) for b in sorted({b for w in weights for b in w})}
    for i, w in enumerate(weights):
        for b, x in w.items():
            if x > 0.001:
                used[b].add([i], x, "REPLACE")
    ob.parent = arm
    ob.matrix_world = body.matrix_world
    ob.modifiers.new("Armature", "ARMATURE").object = arm
    me.validate()
    print(f"[boots] {name}: {len(verts)} points, {len(polys)} faces, bones {sorted(used)}")
    if out_dir:
        Path(out_dir).mkdir(parents=True, exist_ok=True)
        bpy.ops.object.select_all(action="DESELECT")
        arm.select_set(True)
        ob.select_set(True)
        bpy.context.view_layer.objects.active = arm
        bpy.ops.export_scene.fbx(filepath=str(Path(out_dir) / f"{name}.fbx"), use_selection=True, object_types={"ARMATURE", "MESH"}, axis_forward="-Y",
                                 axis_up="Z", global_scale=1.0, apply_scale_options="FBX_SCALE_ALL", mesh_smooth_type="FACE", add_leaf_bones=False,
                                 primary_bone_axis="Y", secondary_bone_axis="X", armature_nodetype="NULL")
    return ob


def small_texture(design, out_dir):
    """The picture of a scan at 1024 pixels. Its background is black and would show at the seams from far away, so the colours grow into it."""
    image = bpy.data.images.load(str(GSO / SCANS[design] / "model" / "materials" / "textures" / "texture.png"))
    size = image.size[0]
    pixels = np.empty(size * size * 4, np.float32)
    image.pixels.foreach_get(pixels)
    rgb = pixels.reshape(size, size, 4)[..., :3]
    known = (rgb.max(2) > 0.004).astype(np.float32)
    n = size // TEXTURE
    blocks = lambda a: a.reshape(TEXTURE, n, TEXTURE, n, -1).mean((1, 3))
    share = blocks(known[..., None])
    small = np.where(share > 0, blocks(rgb * known[..., None]) / np.maximum(share, 1e-6), 0.0)
    small = small[::-1]                                             # rows from the top
    for x0, x1, y0, y1 in PLAIN.get(design, ()):                    # a player's own name does not belong on everybody's boots
        t = np.linspace(0.0, 1.0, y1 - y0)[:, None, None]
        small[y0:y1, x0:x1] = small[y0 - 2:y0, x0:x1].mean(0) * (1 - t) + small[y1:y1 + 2, x0:x1].mean(0) * t
    have = share[::-1, :, 0] > 0
    for _ in range(48):
        total, count = np.zeros_like(small), np.zeros(have.shape)
        for shift, axis in ((1, 0), (-1, 0), (1, 1), (-1, 1)):
            near = np.roll(have, shift, axis)
            total += np.roll(small, shift, axis) * near[..., None]
            count += near
        grow = ~have & (count > 0)
        small[grow] = total[grow] / count[grow][:, None]
        have |= grow
    small[~have] = small[have].mean(0)
    out = bpy.data.images.new(f"T_Boots_{design}", TEXTURE, TEXTURE)
    out.pixels.foreach_set(np.dstack([small[::-1], np.ones((TEXTURE, TEXTURE))]).astype(np.float32).ravel())
    out.filepath_raw = str(Path(out_dir) / f"T_Boots_{design}.png")
    out.file_format = "PNG"
    out.save()


def load_body(sex, folder):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.fbx(filepath=str(Path(folder) / f"SKM_FM27_Player_{sex}_BT2.fbx"))
    arm = next(o for o in bpy.data.objects if o.type == "ARMATURE")
    return next(o for o in bpy.data.objects if o.type == "MESH"), arm


def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    ap = argparse.ArgumentParser()
    ap.add_argument("--designs", default=",".join(SCANS))
    ap.add_argument("--sexes", default="Male,Female")
    ap.add_argument("--bodies", default=str(ASSETS / "bodies_print3"))
    ap.add_argument("--out-dir", default=str(ASSETS / "boots"))
    ap.add_argument("--pictures-only", action="store_true")
    a = ap.parse_args(argv)
    for design in a.designs.split(","):
        for sex in () if a.pictures_only else a.sexes.split(","):
            body, arm = load_body(sex, a.bodies)
            make(sex, design, body, arm, a.out_dir)
        small_texture(design, a.out_dir)


if __name__ == "__main__":
    main()
