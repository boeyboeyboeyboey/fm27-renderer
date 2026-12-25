"""The lower edge of the shirt lies on the shorts.

Shirt and shorts took their weights from the skin below, each at its own distance from it, so a raised thigh pushed the shorts through the front
of the shirt. Here the part of the shirt that hangs over the shorts takes the weights of the cloth right under it and moves along with it.
"""
import numpy as np
from mathutils.bvhtree import BVHTree
from mathutils.interpolate import poly_3d_calc

FULL, NONE = 0.03, -0.015       # metres below the top of the shorts where the shirt follows them completely, and not at all
GAP = 0.005                     # the shirt is at least this far outside the shorts
FAR = 0.03


def settle_shirt_hem(shirt, shorts) -> dict:
    """both in metres, with their final weights"""
    cloth = [v.co.copy() for v in shorts.data.vertices]
    faces = [tuple(p.vertices) for p in shorts.data.polygons]
    tree = BVHTree.FromPolygons(cloth, faces)
    top, middle = max(c.z for c in cloth), np.mean([c[:] for c in cloth], axis=0)
    names = {id(o): [g.name for g in o.vertex_groups] for o in (shirt, shorts)}
    weights = lambda o, i: {names[id(o)][g.group]: g.weight for g in o.data.vertices[i].groups if g.weight > 1e-4}
    follows = moved = 0
    for v in shirt.data.vertices:
        t = min(max((top - v.co.z - NONE) / (FULL - NONE), 0.0), 1.0)
        t = t * t * (3.0 - 2.0 * t)
        if t <= 0.0:
            continue
        near, normal, face, distance = tree.find_nearest(v.co)
        mix = {bone: (1.0 - t) * w for bone, w in weights(shirt, v.index).items()}
        for corner, share in zip(faces[face], poly_3d_calc([cloth[k] for k in faces[face]], near)):
            for bone, w in weights(shorts, corner).items():
                mix[bone] = mix.get(bone, 0.0) + t * share * w
        keep = sorted(mix.items(), key=lambda q: -q[1])[:8]
        total = sum(w for _, w in keep)
        for g in v.groups[:]:
            shirt.vertex_groups[g.group].remove([v.index])
        for bone, w in keep:
            if w / total > 0.002:
                (shirt.vertex_groups.get(bone) or shirt.vertex_groups.new(name=bone)).add([v.index], w / total, "REPLACE")
        follows += 1
        if (near.x - middle[0]) * normal.x + (near.y - middle[1]) * normal.y < 0.0:
            normal = -normal
        out = (v.co - near).dot(normal)
        if out < GAP and distance < FAR:
            v.co = v.co + normal * (GAP - out) * t
            moved += 1
    print(f"[hem] {follows} points of the shirt follow the shorts, {moved} moved off them")
    return {"follow": follows, "moved": moved}
