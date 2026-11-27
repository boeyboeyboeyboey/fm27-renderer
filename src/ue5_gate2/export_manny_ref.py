"""Export SKM_Manny_Simple reference pose and inspect UE 5.8 Python APIs."""

import json
from pathlib import Path
import unreal

OUT_DIR = Path(r"E:\Projects\fm27-renderer\recordings\ue5")
OUT_DIR.mkdir(parents=True, exist_ok=True)
MANNY_MESH_PATH = "/Game/Characters/Mannequins/Meshes/SKM_Manny_Simple"


def quat_to_xyzw(q: unreal.Quat) -> list[float]:
    return [float(q.x), float(q.y), float(q.z), float(q.w)]


def vec_to_xyz(v: unreal.Vector) -> list[float]:
    return [float(v.x), float(v.y), float(v.z)]


def main() -> None:
    mesh = unreal.EditorAssetLibrary.load_asset(MANNY_MESH_PATH)
    if mesh is None:
        raise RuntimeError(f"Failed to load {MANNY_MESH_PATH}")

    skel = mesh.skeleton
    unreal.log(f"Loaded mesh={mesh.get_path_name()}, skeleton={skel.get_path_name() if skel else None}")

    world = unreal.EditorLevelLibrary.get_editor_world()
    actor = unreal.EditorLevelLibrary.spawn_actor_from_class(
        unreal.SkeletalMeshActor,
        unreal.Vector(0.0, 0.0, 0.0),
        unreal.Rotator(0.0, 0.0, 0.0),
    )
    comp = actor.skeletal_mesh_component
    comp.set_skeletal_mesh_asset(mesh)

    num_bones = comp.get_num_bones()
    unreal.log(f"SKM_Manny_Simple bone count = {num_bones}")

    ref_pose_quats = {}
    bones_full = []
    # Check ReferenceSkeleton via SkeletalMesh.get_ref_pose_position / bone transforms via component
    for i in range(num_bones):
        bname = str(comp.get_bone_name(i))
        pname = str(comp.get_parent_bone(bname))
        p_idx = comp.get_bone_index(pname) if pname and pname != "None" else -1
        cs_xform = comp.get_socket_transform(bname, unreal.RelativeTransformSpace.RTS_COMPONENT)
        ls_xform = comp.get_socket_transform(bname, unreal.RelativeTransformSpace.RTS_PARENT_BONE_SPACE)
        q_cs = cs_xform.rotation
        t_cs = cs_xform.translation
        q_ls = ls_xform.rotation
        t_ls = ls_xform.translation
        ref_pose_quats[bname] = quat_to_xyzw(q_cs)
        bones_full.append(
            {
                "index": i,
                "name": bname,
                "parent_index": int(p_idx),
                "parent_name": None if p_idx < 0 else pname,
                "cs_pos_cm": vec_to_xyz(t_cs),
                "cs_rot_xyzw": quat_to_xyzw(q_cs),
                "local_pos_cm": vec_to_xyz(t_ls),
                "local_rot_xyzw": quat_to_xyzw(q_ls),
            }
        )

    actor.destroy_actor()

    head_pos = next((b["cs_pos_cm"] for b in bones_full if b["name"] == "head"), [0.0, 0.0, 165.0])
    pelvis_pos = next((b["cs_pos_cm"] for b in bones_full if b["name"] == "pelvis"), [0.0, 0.0, 90.0])
    # Add ~15 cm above head joint center to approximate top of head (mannequin standing height ~180 cm)
    est_height_m = (head_pos[2] + 15.0) / 100.0

    # Inspect key UE 5.8 Python APIs for Stage 2B scene/anim builder
    api_probe = {
        "has_AnimationDataController": hasattr(unreal, "AnimationDataController"),
        "anim_seq_methods": [m for m in dir(unreal.AnimSequence) if "controller" in m.lower() or "skeleton" in m.lower()],
        "has_SequencerTools": hasattr(unreal, "SequencerTools"),
        "has_LevelSequence": hasattr(unreal, "LevelSequence"),
        "has_MovieSceneSkeletalAnimationTrack": hasattr(unreal, "MovieSceneSkeletalAnimationTrack"),
        "has_MovieScene3DTransformTrack": hasattr(unreal, "MovieScene3DTransformTrack"),
        "has_MovieSceneCameraCutTrack": hasattr(unreal, "MovieSceneCameraCutTrack"),
        "has_LevelSequenceActor": hasattr(unreal, "LevelSequenceActor"),
        "has_MaterialEditingLibrary": hasattr(unreal, "MaterialEditingLibrary"),
        "has_CineCameraActor": hasattr(unreal, "CineCameraActor"),
    }

    full_out = {
        "mesh_path": mesh.get_path_name(),
        "skeleton_path": skel.get_path_name() if skel else None,
        "num_bones": num_bones,
        "pelvis_z_cm": pelvis_pos[2],
        "head_z_cm": head_pos[2],
        "estimated_height_m": est_height_m,
        "api_probe": api_probe,
        "bones": bones_full,
    }

    (OUT_DIR / "manny_ref_pose.json").write_text(json.dumps(ref_pose_quats, indent=2), encoding="utf-8")
    (OUT_DIR / "manny_ref_full.json").write_text(json.dumps(full_out, indent=2), encoding="utf-8")
    unreal.log(f"Exported manny_ref_pose.json and manny_ref_full.json (pelvis_z={pelvis_pos[2]:.2f}cm, head_z={head_pos[2]:.2f}cm)")


if __name__ == "__main__":
    main()
