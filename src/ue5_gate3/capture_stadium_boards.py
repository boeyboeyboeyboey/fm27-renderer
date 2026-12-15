"""Review pictures of the club scoreboards, rendered in their stadiums.

Run inside UE with replay_streamer.py active (see run_broadcast_suite.py for the command line). Environment:
  FM27_BOARD_IDS   comma separated stadium ids; about 4 per UE process, each load keeps about 4 GB
  FM27_BOARD_OUT   output folder
  FM27_BOARD_AWAY  away team id for the crest and name (default 1736)
Writes <id>_near.png, <id>_goal.png and <id>_wide.png per stadium. Lighting is night, or day for ids ending in ":day"
(file names then start with <id>_day).
"""

from __future__ import annotations

import json
import math
import os
import sys
import time
from pathlib import Path

import unreal

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify_broadcast_phase1 as p1
from verify_common import free_memory, require

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(os.environ["FM27_BOARD_OUT"])
AWAY_ID = int(os.environ.get("FM27_BOARD_AWAY", "1736"))


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    level = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    actors = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    require(level.load_level(p1.MAP_PATH), "map did not load")
    world = level.get_current_level().get_world()
    everything = actors.get_all_level_actors()
    bridge = next(a for a in everything if isinstance(a, unreal.FM27LiveBridgeActor))
    ppv = next(a for a in everything if a.get_actor_label() == "PostProcess_BroadcastTV")
    require(bridge.initialize_live_rig(), "live rig did not start")
    applied = 0
    for _ in range(300):
        applied += bool(bridge.poll_and_apply_now(0.033))
        time.sleep(0.03)
        if applied >= 3:
            break
    require(applied >= 3, "no replay frames (is replay_streamer.py running?)")
    for command in ("r.RayTracing.SceneCaptures 1", "r.Lumen.HardwareRayTracing 1"):
        unreal.SystemLibrary.execute_console_command(world, command)

    target = unreal.RenderingLibrary.create_render_target2d(world, p1.WIDTH, p1.HEIGHT, unreal.TextureRenderTargetFormat.RTF_RGBA8_SRGB)
    cap = actors.spawn_actor_from_class(unreal.SceneCapture2D, unreal.Vector(0, 0, 500), unreal.Rotator(0, 0, 0))
    comp = cap.capture_component2d
    for key, value in (("texture_target", target), ("capture_source", unreal.SceneCaptureSource.SCS_FINAL_TONE_CURVE_HDR), ("capture_every_frame", False),
                       ("capture_on_movement", False), ("always_persist_rendering_state", True), ("use_ray_tracing_if_enabled", True)):
        comp.set_editor_property(key, value)

    def shoot(name: str, pos, look, fov: float) -> None:
        p1.sync_capture_ppv(comp, ppv)
        cap.set_actor_location_and_rotation(unreal.Vector(*pos), p1.look_at_rotator(pos, look), False, False)
        comp.set_editor_property("fov_angle", fov)
        for _ in range(p1.LUMEN_WARMUP_FRAMES):
            comp.capture_scene()
        pixels = unreal.RenderingLibrary.read_render_target(world, target, normalize=False)
        unreal.log(f"[Boards] {name} {p1.write_png_and_stats(OUT / (name + '.png'), pixels)}")

    try:
        for entry in os.environ["FM27_BOARD_IDS"].split(","):
            stadium_id, _, light = entry.strip().partition(":")
            screens = json.loads((ROOT / "stadiums" / stadium_id / "board" / "board.json").read_text(encoding="utf-8"))["screens"]
            free_memory()
            require(bridge.load_custom_stadium_for_test(str(ROOT / "stadiums" / stadium_id)), f"{stadium_id} did not load")
            free_memory()
            bridge.set_roof_cutaway_override(False, -3350.0, 1150.0)
            bridge.set_lighting_preset(1 if light == "day" else 3)
            bridge.set_weather_preset(1)
            bridge.set_match_board_teams(0, AWAY_ID)
            c, n, w = screens[0]["c"], screens[0]["n"], screens[0]["w"]
            near = tuple(c[i] + n[i] * max(w * 1.25, 900.0) for i in range(3))
            # Wide: from the far side of the centre circle, at the height of the lower stand
            reach = math.hypot(c[0], c[1]) + 2500.0
            wide = (c[0] + n[0] * reach, c[1] + n[1] * reach, 900.0)
            name = stadium_id.replace("/", "~") + ("_day" if light == "day" else "")
            bridge.set_match_board_event(0, 1, 0, 63, 12)
            bridge.advance_atmosphere_for_test(0.1, 2)
            shoot(f"{name}_near", near, tuple(c), 50.0)
            shoot(f"{name}_wide", wide, tuple(c), 40.0)
            bridge.set_match_board_event(1, 2, 0, 63, 14)
            bridge.advance_atmosphere_for_test(0.4, 6)
            shoot(f"{name}_goal", near, tuple(c), 50.0)
            unreal.log(f"[Boards] {stadium_id} {bridge.get_match_board_state()}")
        unreal.log("[Boards] DONE")
    finally:
        cap.destroy_actor()
        unreal.RenderingLibrary.release_render_target2d(target)


if __name__ == "__main__":
    main()
