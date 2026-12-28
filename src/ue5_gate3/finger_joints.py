"""Measures where the finger joints of the ten player bodies are and writes FM27FingerJoints.inl for the plugin.

    blender -b --factory-startup --python finger_joints.py -- [--bodies DIR] [--out FILE]

The bodies share one skeleton, but their hands were made for other proportions: the skin lies up to 4 cm beside the finger bones. Nobody sees that
while the fingers rest. As soon as they bend they have to turn around the joints of the skin, or they tear. A joint is the middle of the ring of
skin that a bone and its parent share about equally.
"""
import argparse
import sys
from pathlib import Path

import bpy
import numpy as np

BODIES = Path(r"E:\Projects\fm27-renderer\downloads\stage_b_assets\bodies_shorts2")
OUT = Path(__file__).resolve().parents[2] / "ue5/FM27Gate2/Plugins/FM27LiveBridge/Source/FM27LiveBridge/Private/FM27FingerJoints.inl"
HEAD = """// Written by finger_joints.py. The bodies share one skeleton, but their hands lie up to 4 cm beside its finger bones, each a little differently.
// Fingers that bend around the bones tear, so this is where the joints of the skin are: millimetres from the bone, seen from the hand at rest:
// to the finger tips, to the thumb, out of the palm. Left and right are the mean of both hands.
// Index, middle, ring, little finger, thumb, three joints each
static const int8 FingerJointsMm[10][15][3] = {
"""


def unit(v):
    return v / np.linalg.norm(v)


def measure(path):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.fbx(filepath=str(path))
    arm = next(o for o in bpy.data.objects if o.type == "ARMATURE")
    body = next(o for o in bpy.data.objects if o.type == "MESH")
    places = np.array([body.matrix_world @ v.co for v in body.data.vertices])
    weights = {}
    for v in body.data.vertices:
        for g in v.groups:
            weights.setdefault(body.vertex_groups[g.group].name, {})[v.index] = g.weight
    hands = []
    for side in "lr":
        bone = lambda n: np.array(arm.matrix_world @ arm.data.bones[f"{n}_{side}"].head_local)
        along = unit(bone("middle_01") - bone("hand"))
        thumb = bone("index_01") - bone("pinky_01")
        thumb = unit(thumb - along * (thumb @ along))
        palm = np.cross(along, thumb)
        palm *= np.sign(palm @ (bone("thumb_03") - bone("index_01")))
        rows = []
        for finger in ("index", "middle", "ring", "pinky", "thumb"):
            for k in (1, 2, 3):
                name = f"{finger}_0{k}"
                own = weights[f"{name}_{side}"]
                parent = weights[arm.data.bones[f"{name}_{side}"].parent.name]
                for least in (0.35, 0.3, 0.25, 0.2, 0.15, 0.1):
                    ring = [i for i in own if min(own[i], parent.get(i, 0.0)) > least]
                    if len(ring) >= 8:
                        break
                if len(ring) < 6:
                    raise RuntimeError(f"{path.name}: no ring of skin around {name}_{side}")
                off = (places[ring].min(0) + places[ring].max(0)) / 2 - bone(name)
                rows.append([1000.0 * off @ a for a in (along, thumb, palm)])
        hands.append(rows)
    return np.mean(hands, axis=0)


def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    ap = argparse.ArgumentParser()
    ap.add_argument("--bodies", default=str(BODIES))
    ap.add_argument("--out", default=str(OUT))
    a = ap.parse_args(argv)
    text = HEAD
    for name in [f"{sex}_BT{k}" for sex in ("Male", "Female") for k in range(5)]:
        rows = measure(Path(a.bodies) / f"SKM_FM27_Player_{name}.fbx")
        text += "\t{ " + ", ".join("{ %d, %d, %d }" % tuple(int(round(float(c))) for c in r) for r in rows) + " },\t// " + name + "\n"
    Path(a.out).write_text(text + "};\n", encoding="utf-8", newline="\n")
    print("[FingerJoints] written", a.out)


if __name__ == "__main__":
    main()
