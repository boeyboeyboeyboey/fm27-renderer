"""Headless UE 5.8 QA render: stadium stands and broadcast view under each lighting mode.

Pattern follows verify_stage_c.py (load_custom_stadium_for_test, set_lighting_preset,
set_weather_preset, SceneCapture2D with SCS_FINAL_TONE_CURVE_HDR, 3x poll + 4x capture_scene).
Unlike verify_stage_c.py this does not wait for the FM27 live bridge connection, because
the QA run is done with FM27 closed.

Output: recordings/ue5/qa_lighting_stands/<FM27_QA_TAG>/<stadium>_<mode>_<A|B>.png
  A = broadcast camera as the runtime places it for the stadium
  B = stands camera at (0, -1500, 1200) cm looking at (0, 6000, 1800) cm, 35 mm lens
"""

from __future__ import annotations

import math
import os
from pathlib import Path
import struct
import traceback
import unreal
import zlib

ROOT = Path(__file__).resolve().parents[2]
MAP_PATH = "/Game/Gate3/Maps/Map_Gate3_Live"
TAG = os.environ.get("FM27_QA_TAG", "baseline")
OUT_DIR = ROOT / "recordings" / "ue5" / "qa_lighting_stands" / TAG
STADIUM_IDS = ["5114336", "676", "5110660", "100076"]
# mode name -> (lighting preset, weather preset). Lighting 1 Day, 2 Golden, 3 Night.
# Weather 1 Clear, 2 Overcast, 3 Rain, 4 Heavy Rain, 5 Snow.
ALL_MODES = [
    ("day_clear", 1, 1),
    ("day_overcast", 1, 2),
    ("golden_clear", 2, 1),
    ("night_clear", 3, 1),
    ("golden_rain", 2, 3),
    ("night_heavy_rain", 3, 4),
    ("night_overcast", 3, 2),
    ("night_rain", 3, 3),
    ("night_snow", 3, 5),
    ("golden_overcast", 2, 2),
    ("golden_snow", 2, 5),
]
DEFAULT_MODE_COUNT = 6  # the original modes, used when FM27_QA_MODES is unset
# Optional FM27_QA_MODES=name1,name2 limits which modes render (order follows ALL_MODES).
_MODE_FILTER = [m.strip() for m in os.environ.get("FM27_QA_MODES", "").split(",") if m.strip()]
if _MODE_FILTER:
    _unknown = [m for m in _MODE_FILTER if m not in {name for name, _, _ in ALL_MODES}]
    if _unknown:
        raise ValueError(f"Unknown FM27_QA_MODES entries: {_unknown}")
    MODES = [m for m in ALL_MODES if m[0] in _MODE_FILTER]
else:
    MODES = ALL_MODES[:DEFAULT_MODE_COUNT]
# Optional FM27_QA_GLOOM_LIST=0.6,1.0:2.0 renders day_overcast once per entry, each entry
# DayOvercastGloom[:DayOvercastFog], into its own folder <TAG>_gNN or <TAG>_gNN_fNN (NN = value x 10).
# Other modes still go to <TAG>.
def _parse_variant(entry: str) -> tuple[float, float | None]:
    gloom, _, fog = entry.partition(":")
    return float(gloom), (float(fog) if fog.strip() else None)


GLOOM_LIST = [_parse_variant(v) for v in os.environ.get("FM27_QA_GLOOM_LIST", "").split(",") if v.strip()]
if GLOOM_LIST and not any(name == "day_overcast" for name, _, _ in MODES):
    raise ValueError("FM27_QA_GLOOM_LIST only applies to day_overcast, which FM27_QA_MODES leaves out")


def _tenths(x: float) -> str:
    return f"{int(x * 10 + 0.5):02d}"  # round half up, so 0.25 -> 03, not banker's 02
WIDTH, HEIGHT = 1280, 720
STANDS_POS = (0.0, -1500.0, 1200.0)
STANDS_TARGET = (0.0, 6000.0, 1800.0)
STANDS_FOCAL_MM = 35.0


def look_at_rotator(cam_pos: tuple[float, float, float], target: tuple[float, float, float]) -> unreal.Rotator:
    dx, dy, dz = target[0] - cam_pos[0], target[1] - cam_pos[1], target[2] - cam_pos[2]
    yaw = math.degrees(math.atan2(dy, dx))
    pitch = math.degrees(math.atan2(dz, math.hypot(dx, dy)))
    return unreal.Rotator(0.0, pitch, yaw)


def write_png_from_pixels(out_path: Path, pixels: list[unreal.Color]) -> None:
    if len(pixels) != WIDTH * HEIGHT:
        raise RuntimeError(f"Expected {WIDTH * HEIGHT} pixels, got {len(pixels)}")
    raw = bytearray()
    for y in range(HEIGHT):
        raw.append(0)
        row_start = y * WIDTH
        for x in range(WIDTH):
            c = pixels[row_start + x]
            raw.extend((int(c.r) & 0xFF, int(c.g) & 0xFF, int(c.b) & 0xFF, 255))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", WIDTH, HEIGHT, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw), 6)
    out_path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b""))


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    level_sub = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    if not level_sub.load_level(MAP_PATH):
        raise RuntimeError(f"Failed to load {MAP_PATH}")
    world = level_sub.get_current_level().get_world()

    all_actors = actor_sub.get_all_level_actors()
    bridge = next((a for a in all_actors if isinstance(a, unreal.FM27LiveBridgeActor)), None)
    cam_actor = next((a for a in all_actors if a.get_actor_label() == "BroadcastCamera"), None)
    if bridge is None or cam_actor is None:
        raise RuntimeError("Missing FM27LiveBridgeActor or BroadcastCamera in Map_Gate3_Live")
    if not bridge.initialize_live_rig():
        raise RuntimeError("FM27LiveBridgeActor.initialize_live_rig() returned False")
    default_gloom = float(bridge.get_editor_property("day_overcast_gloom"))
    default_fog = float(bridge.get_editor_property("day_overcast_fog"))

    cine = cam_actor.get_cine_camera_component()
    filmback = cine.get_editor_property("filmback")
    sensor_w = float(filmback.get_editor_property("sensor_width"))
    stands_hfov = math.degrees(2.0 * math.atan(sensor_w / (2.0 * STANDS_FOCAL_MM)))
    unreal.log(f"QA stands hfov={stands_hfov:.3f} deg (sensor_width={sensor_w} mm, focal={STANDS_FOCAL_MM} mm)")

    rt = unreal.RenderingLibrary.create_render_target2d(
        world, WIDTH, HEIGHT, unreal.TextureRenderTargetFormat.RTF_RGBA8_SRGB
    )
    cap = actor_sub.spawn_actor_from_class(unreal.SceneCapture2D, unreal.Vector(0, 0, 500), unreal.Rotator(0, 0, 0))
    cc = cap.capture_component2d
    cc.set_editor_property("texture_target", rt)
    cc.set_editor_property("capture_source", unreal.SceneCaptureSource.SCS_FINAL_TONE_CURVE_HDR)
    cc.set_editor_property("capture_every_frame", False)
    cc.set_editor_property("capture_on_movement", False)
    cc.set_editor_property("always_persist_rendering_state", True)

    def snap(out_file: Path, loc: unreal.Vector, rot: unreal.Rotator, hfov: float) -> None:
        for _ in range(3):
            bridge.poll_and_apply_now(0.033)
        cap.set_actor_location_and_rotation(loc, rot, False, False)
        cc.set_editor_property("fov_angle", hfov)
        for _ in range(4):
            cc.capture_scene()
        pixels = unreal.RenderingLibrary.read_render_target(world, rt, normalize=False)
        if out_file.exists():
            out_file.unlink()
        write_png_from_pixels(out_file, pixels)
        if not out_file.exists() or out_file.stat().st_size < 1000:
            raise RuntimeError(f"Screenshot write failed for {out_file}")
        unreal.log(f"Captured {out_file.name} weather={bridge.get_weather_preset_name()}")

    try:
        for team_id in STADIUM_IDS:
            stadium_dir = ROOT / "stadiums" / team_id
            if not (stadium_dir / "stadium.glb").exists():
                raise RuntimeError(f"Missing stadium {stadium_dir}")
            bridge.reset_broadcast_camera()
            if not bridge.load_custom_stadium_for_test(str(stadium_dir)):
                raise RuntimeError(f"Failed loading stadium {stadium_dir}")
            unreal.log(f"Active stadium: {bridge.get_active_stadium_label()} (team {team_id})")

            for mode_name, lighting, weather in MODES:
                variants = GLOOM_LIST if (mode_name == "day_overcast" and GLOOM_LIST) else [None]
                for variant in variants:
                    gloom, fog = variant if variant is not None else (1.0, None)
                    if variant is None:
                        out_dir = OUT_DIR
                    else:
                        suffix = f"_g{_tenths(gloom)}" + ("" if fog is None else f"_f{_tenths(fog)}")
                        out_dir = OUT_DIR.parent / f"{TAG}{suffix}"
                    out_dir.mkdir(parents=True, exist_ok=True)
                    # Plain runs (and variants without a fog value) use the actor's own defaults.
                    bridge.set_editor_property("day_overcast_gloom", default_gloom if variant is None else gloom)
                    bridge.set_editor_property("day_overcast_fog", default_fog if fog is None else fog)
                    bridge.set_lighting_preset(lighting)
                    bridge.set_weather_preset(weather)
                    stem = f"{team_id}_{mode_name}"

                    snap(
                        out_dir / f"{stem}_A.png",
                        cam_actor.get_actor_location(),
                        cam_actor.get_actor_rotation(),
                        float(cine.get_horizontal_field_of_view()),
                    )
                    snap(
                        out_dir / f"{stem}_B.png",
                        unreal.Vector(*STANDS_POS),
                        look_at_rotator(STANDS_POS, STANDS_TARGET),
                        stands_hfov,
                    )
    except Exception:
        unreal.log_error("Stadium lighting QA failed:\n" + traceback.format_exc())
        raise
    finally:
        cap.destroy_actor()
        unreal.RenderingLibrary.release_render_target2d(rt)

    unreal.log(f"Stadium lighting QA renders complete: {OUT_DIR}")


if __name__ == "__main__":
    main()
