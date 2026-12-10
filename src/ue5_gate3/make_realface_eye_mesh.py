"""Make the static RealFaces eyeball mesh SM_FM27_RealFaceEye from the MetaHuman eyeball in the probe head FBX.

Headless run (Blender exits 0 even when this raises, so grep the log for "Traceback"):
  "C:/Program Files/Blender Foundation/Blender 5.3/blender.exe" --background --factory-startup --python src/ue5_gate3/make_realface_eye_mesh.py

Steps: keep material slot 3 (eyeball A) of the probe head FBX, apply transforms, least-squares sphere fit,
move the sphere centre to the origin, rotate the cornea axis onto Blender forward (-Y), write two front-projected
UV layers (UVMap, EyeUV), export FBX with the body-mesh export settings, and write a JSON report next to it.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import sys
import traceback

import bpy
import mathutils
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
SRC_FBX = ROOT / "downloads" / "stage_b_assets" / "probe_MH_male_bt2_Head.fbx"
OUT_DIR = ROOT / "downloads" / "stage_b_assets"
OUT_NAME = "SM_FM27_RealFaceEye"
EYE_SLOT = 3  # eyeball A; slot 4 is eyeball B
EXPECTED_FACES = 1536
UV_SPAN_M = 0.030  # same span as EYE_UV_SPAN_M in prepare_stage_b3_player_meshes.py
FRONT = mathutils.Vector((0.0, -1.0, 0.0))  # Blender forward the body meshes are exported with (axis_forward -Y)
MAX_FRONT_ANGLE_DEG = 30.0  # cornea axis further than this from -Y aborts the run
# Horizontal widening (Blender X) applied before the UVs, so the iris stays round and the same size. A sphere's sides
# curve out of sight before the PES lid corners, leaving dark corners that make the iris read too big (10 Dec 2026).
X_SCALE = float(os.environ.get("FM27_EYE_X_SCALE", "1.2"))  # 1.2 since 10 Dec 2026; 1.0 = plain MetaHuman ball


def main() -> None:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.fbx(filepath=str(SRC_FBX))
    meshes = [o for o in bpy.data.objects if o.type == "MESH"]
    if len(meshes) != 1:
        raise RuntimeError(f"probe FBX must import exactly one mesh, found {len(meshes)}")
    src = meshes[0]
    if len(src.material_slots) <= EYE_SLOT:
        raise RuntimeError(f"probe FBX has {len(src.material_slots)} material slots, need slot {EYE_SLOT}")

    # Eyeball A: faces of slot 3, world-space vertices (transforms applied).
    polys = [p for p in src.data.polygons if p.material_index == EYE_SLOT]
    if len(polys) != EXPECTED_FACES:
        raise RuntimeError(f"slot {EYE_SLOT} has {len(polys)} faces, expected {EXPECTED_FACES}")
    used = sorted({v for p in polys for v in p.vertices})
    remap = {v: i for i, v in enumerate(used)}
    faces = [[remap[v] for v in p.vertices] for p in polys]
    pts = [src.matrix_world @ src.data.vertices[v].co for v in used]
    X = np.array([[p.x, p.y, p.z] for p in pts], dtype=np.float64)

    # Algebraic least-squares sphere: |x|^2 = 2 x.c + k, with k = r^2 - |c|^2.
    A = np.hstack([2.0 * X, np.ones((len(X), 1))])
    b = (X ** 2).sum(axis=1)
    sol, *_ = np.linalg.lstsq(A, b, rcond=None)
    centre = sol[:3]
    radius = math.sqrt(sol[3] + centre @ centre)
    dist = np.linalg.norm(X - centre, axis=1)
    resid = dist - radius
    fit_rms_m = float(math.sqrt((resid ** 2).mean()))

    # Cornea axis: centre to the vertex farthest from the centre.
    i_far = int(np.argmax(dist))
    axis = mathutils.Vector(X[i_far] - centre).normalized()
    front_angle = math.degrees(axis.angle(FRONT))
    if front_angle > MAX_FRONT_ANGLE_DEG:
        raise RuntimeError(
            f"cornea axis {tuple(round(a, 4) for a in axis)} is {front_angle:.1f} deg from -Y; "
            f"limit {MAX_FRONT_ANGLE_DEG} deg. Stopping."
        )

    # Move centre to origin, then rotate cornea axis onto -Y (rotation about the centre).
    c = mathutils.Vector(centre)
    rot = axis.rotation_difference(FRONT)
    final = [rot @ (p - c) for p in pts]
    final = [mathutils.Vector((v.x * X_SCALE, v.y, v.z)) for v in final]
    axis_after = rot @ axis

    me = bpy.data.meshes.new(OUT_NAME)
    me.from_pydata([tuple(v) for v in final], [], faces)
    me.update()
    for poly in me.polygons:
        poly.use_smooth = True
    uv_main = me.uv_layers.new(name="UVMap")
    uv_eye = me.uv_layers.new(name="EyeUV")
    mat = bpy.data.materials.new("RealFaceEye")
    me.materials.append(mat)
    for poly in me.polygons:
        for li in poly.loop_indices:
            co = me.vertices[me.loops[li].vertex_index].co
            uv = (0.5 + co.x / UV_SPAN_M, 0.5 + co.z / UV_SPAN_M)
            uv_main.data[li].uv = uv
            uv_eye.data[li].uv = uv

    def uv_range(layer) -> dict:
        us = [d.uv[0] for d in layer.data]
        vs = [d.uv[1] for d in layer.data]
        return {"min": [min(us), min(vs)], "max": [max(us), max(vs)]}

    ob = bpy.data.objects.new(OUT_NAME, me)
    bpy.context.collection.objects.link(ob)

    fbx_path = OUT_DIR / f"{OUT_NAME}.fbx"
    bpy.ops.object.select_all(action="DESELECT")
    ob.select_set(True)
    bpy.context.view_layer.objects.active = ob
    bpy.ops.export_scene.fbx(
        filepath=str(fbx_path),
        use_selection=True,
        object_types={"MESH"},
        axis_forward="-Y",
        axis_up="Z",
        global_scale=1.0,
        apply_scale_options="FBX_SCALE_ALL",
        mesh_smooth_type="FACE",
        add_leaf_bones=False,
    )

    report = {
        "source": str(SRC_FBX),
        "output_fbx": str(fbx_path),
        "eye_slot": EYE_SLOT,
        "sphere_centre_source_m": [float(v) for v in centre],
        "sphere_radius_m": radius,
        "sphere_radius_cm": radius * 100.0,
        "fit_rms_m": fit_rms_m,
        "fit_rms_mm": fit_rms_m * 1000.0,
        "cornea_axis_before_rotation": [float(v) for v in axis],
        "cornea_angle_from_minus_y_deg": front_angle,
        "cornea_axis_after_rotation": [float(v) for v in axis_after],
        "vertex_count": len(me.vertices),
        "face_count": len(me.polygons),
        "uv_span_m": UV_SPAN_M,
        "x_scale": X_SCALE,
        "uv_layers": {"UVMap": uv_range(uv_main), "EyeUV": uv_range(uv_eye)},
        "material_slots": [s.material.name for s in ob.material_slots],
        "export": {"axis_forward": "-Y", "axis_up": "Z", "global_scale": 1.0, "apply_scale_options": "FBX_SCALE_ALL"},
    }
    report_path = OUT_DIR / f"{OUT_NAME}.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"[realface_eye] radius {radius * 100:.3f} cm, fit RMS {fit_rms_m * 1000:.3f} mm, "
          f"cornea angle from -Y {front_angle:.3f} deg, verts {len(me.vertices)}, faces {len(me.polygons)}")
    print(f"[realface_eye] wrote {fbx_path}")
    print(f"[realface_eye] wrote {report_path}")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        sys.exit(1)
