"""Build UE 5.8 Stage 3B live broadcast arena (/Game/Gate3/Maps/Map_Gate3_Live)."""

from __future__ import annotations

from pathlib import Path
import sys
import unreal

GATE2_DIR = Path(r"E:\Projects\fm27-renderer\src\ue5_gate2")
if str(GATE2_DIR) not in sys.path:
    sys.path.insert(0, str(GATE2_DIR))

from build_gate2_scene import build_pitch_and_lighting  # noqa: E402

MAP_PATH = "/Game/Gate3/Maps/Map_Gate3_Live"


def load_gate2_materials() -> dict[str, unreal.MaterialInterface]:
    paths = {
        "grass": "/Game/Gate2/Materials/M_Gate2_BroadcastGrass",
        "line": "/Game/Gate2/Materials/MI_Gate2_Line",
        "ball": "/Game/Gate2/Materials/MI_Gate2_Ball",
        "solid": "/Game/Gate2/Materials/M_Gate2_Solid",
    }
    mats: dict[str, unreal.MaterialInterface] = {}
    for key, asset_path in paths.items():
        mat = unreal.EditorAssetLibrary.load_asset(asset_path)
        if mat is None:
            raise RuntimeError(f"Missing Gate 2 material asset: {asset_path}")
        if key in ("grass", "solid"):
            unreal.MaterialEditingLibrary.recompile_material(mat)
            unreal.EditorAssetLibrary.save_asset(asset_path, only_if_is_dirty=False)
        mats[key] = mat
    return mats


def main() -> None:
    mats = load_gate2_materials()
    mesh = unreal.EditorAssetLibrary.load_asset("/Game/Characters/Mannequins/Meshes/SKM_Manny_Simple")
    sphere_mesh = unreal.EditorAssetLibrary.load_asset("/Engine/BasicShapes/Sphere")
    if mesh is None or sphere_mesh is None:
        raise RuntimeError("Missing SKM_Manny_Simple or /Engine/BasicShapes/Sphere")

    level_sub = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    if unreal.EditorAssetLibrary.does_asset_exist(MAP_PATH):
        if not level_sub.load_level(MAP_PATH):
            raise RuntimeError(f"Failed to load existing level {MAP_PATH}")
        clear_classes = (
            unreal.StaticMeshActor,
            unreal.CineCameraActor,
            unreal.DirectionalLight,
            unreal.SkyLight,
            unreal.SkyAtmosphere,
            unreal.ExponentialHeightFog,
            unreal.FM27LiveBridgeActor,
        )
        for existing in list(actor_sub.get_all_level_actors()):
            if isinstance(existing, clear_classes):
                actor_sub.destroy_actor(existing)
    else:
        if not level_sub.new_level(MAP_PATH):
            raise RuntimeError(f"Failed to create level {MAP_PATH}")

    build_pitch_and_lighting(actor_sub, mats)

    ball_actor = actor_sub.spawn_actor_from_class(
        unreal.StaticMeshActor, unreal.Vector(0.0, 0.0, 11.0), unreal.Rotator(0.0, 0.0, 0.0)
    )
    ball_actor.set_actor_label("MatchBall")
    ball_actor.static_mesh_component.set_static_mesh(sphere_mesh)
    ball_actor.static_mesh_component.set_mobility(unreal.ComponentMobility.MOVABLE)
    ball_actor.static_mesh_component.set_material(0, mats["ball"])
    ball_actor.set_actor_scale3d(unreal.Vector(0.22, 0.22, 0.22))

    cam_actor = actor_sub.spawn_actor_from_class(
        unreal.CineCameraActor, unreal.Vector(0.0, -4700.0, 2150.0), unreal.Rotator(0.0, -23.0, 90.0)
    )
    cam_actor.set_actor_label("BroadcastCamera")
    cam_comp = cam_actor.get_cine_camera_component()
    fb = cam_comp.get_editor_property("filmback")
    fb.set_editor_property("sensor_width", 36.0)
    fb.set_editor_property("sensor_height", 20.25)
    cam_comp.set_editor_property("filmback", fb)
    cam_comp.set_editor_property("current_focal_length", 48.0)

    bridge = actor_sub.spawn_actor_from_class(
        unreal.FM27LiveBridgeActor, unreal.Vector(0.0, 0.0, 0.0), unreal.Rotator(0.0, 0.0, 0.0)
    )
    if bridge is None:
        raise RuntimeError("Failed to spawn FM27LiveBridgeActor (is FM27LiveBridge plugin loaded?)")
    bridge.set_actor_label("FM27LiveBridge")
    bridge.set_editor_property("player_mesh_asset", mesh)
    bridge.set_editor_property("kit_base_material", mats["solid"])
    bridge.set_editor_property("ball_actor", ball_actor)
    bridge.set_editor_property("broadcast_camera", cam_actor)

    world = level_sub.get_current_level().get_world()
    ws = world.get_world_settings()
    ws.set_editor_property("default_game_mode", unreal.FM27LiveGameMode.static_class())

    level_sub.save_current_level()
    unreal.EditorAssetLibrary.save_directory("/Game/Gate3")
    unreal.log("Stage 3B Map_Gate3_Live build COMPLETE!")


if __name__ == "__main__":
    main()
