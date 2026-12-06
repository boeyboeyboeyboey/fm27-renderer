"""Headless UE 5.8 visual spot-check for newly ported Stage A stadiums."""

from __future__ import annotations

import json
from pathlib import Path
import struct
import zlib

import unreal


ROOT = Path(__file__).resolve().parents[2]
MAP_PATH = "/Game/Gate3/Maps/Map_Gate3_Live"
OUT_DIR = ROOT / "recordings" / "ue5" / "qa_stage_a_complete"
WIDTH, HEIGHT = 1280, 720

CANDIDATES = [
    ("676", "anfield"),
    ("1040", "camp_nou"),
    ("8700726", "allianz_arena"),
    ("1229", "napoli"),
    ("102443", "bombonera"),
    ("1100", "as_roma"),
]


def save_png(world, target, out_path: Path) -> None:
    pixels = unreal.RenderingLibrary.read_render_target(world, target, normalize=False)
    if len(pixels) != WIDTH * HEIGHT:
        raise RuntimeError(f"Expected {WIDTH * HEIGHT} pixels, got {len(pixels)}")
    rows = bytearray()
    for y in range(HEIGHT):
        rows.append(0)
        row = pixels[y * WIDTH:(y + 1) * WIDTH]
        for px in row:
            rows.extend((int(px.r), int(px.g), int(px.b), 255))

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload))

    png = bytearray(b"\x89PNG\r\n\x1a\n")
    png.extend(chunk(b"IHDR", struct.pack(">IIBBBBB", WIDTH, HEIGHT, 8, 6, 0, 0, 0)))
    png.extend(chunk(b"IDAT", zlib.compress(bytes(rows), 6)))
    png.extend(chunk(b"IEND", b""))
    out_path.write_bytes(bytes(png))


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    route = OUT_DIR / "route"
    route.mkdir(exist_ok=True)

    level = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    if not level.load_level(MAP_PATH):
        raise RuntimeError(f"Failed to load {MAP_PATH}")
    world = level.get_current_level().get_world()
    actors = {actor.get_actor_label(): actor for actor in actor_sub.get_all_level_actors()}
    bridge = actors["FM27LiveBridge"]
    camera = actors["BroadcastCamera"]
    if not bridge.initialize_live_rig():
        raise RuntimeError("Could not initialize the bridge rig")
    bridge.set_lighting_preset(1)

    target = unreal.RenderingLibrary.create_render_target2d(
        world, WIDTH, HEIGHT, unreal.TextureRenderTargetFormat.RTF_RGBA8_SRGB
    )
    capture = actor_sub.spawn_actor_from_class(unreal.SceneCapture2D, unreal.Vector(), unreal.Rotator())
    capture_comp = capture.capture_component2d
    capture_comp.set_editor_property("texture_target", target)
    capture_comp.set_editor_property("capture_source", unreal.SceneCaptureSource.SCS_FINAL_TONE_CURVE_HDR)
    capture_comp.set_editor_property("capture_every_frame", False)
    capture_comp.set_editor_property("capture_on_movement", False)
    capture_comp.set_editor_property("always_persist_rendering_state", True)

    targets = list(CANDIDATES)
    if not (ROOT / "stadiums" / "1100" / "stadium.glb").exists():
        targets[-1] = ("734", "west_brom")

    report = []
    for team_id, slug in targets:
        stadium_dir = ROOT / "stadiums" / team_id
        if not (stadium_dir / "stadium.glb").exists():
            raise RuntimeError(f"Missing stadium {stadium_dir}")
        sub_route = route / team_id
        sub_route.mkdir(exist_ok=True)
        (sub_route / "config.json").write_text(json.dumps({"default": str(stadium_dir)}), encoding="utf-8")
        bridge.reset_broadcast_camera()
        bridge.set_editor_property("stadiums_directory", str(sub_route))
        if not bridge.reload_drop_in_stadium():
            raise RuntimeError(f"reload_drop_in_stadium failed for {team_id} ({slug})")
        label = bridge.get_active_stadium_label()
        custom = next(
            (a for a in unreal.GameplayStatics.get_all_actors_of_class(world, unreal.Actor)
             if a.get_actor_label() == f"CustomStadium_{team_id}"),
            None,
        )
        mesh_count = len(custom.get_components_by_class(unreal.StaticMeshComponent)) if custom else 0
        fov = float(camera.get_cine_camera_component().get_horizontal_field_of_view())
        capture.set_actor_location_and_rotation(camera.get_actor_location(), camera.get_actor_rotation(), False, False)
        capture_comp.set_editor_property("fov_angle", fov)
        for _ in range(4):
            capture_comp.capture_scene()
        png_path = OUT_DIR / f"{slug}_{team_id}.png"
        save_png(world, target, png_path)
        if png_path.stat().st_size < 10_000:
            raise RuntimeError(f"Empty capture for {team_id} ({slug}): {png_path.stat().st_size} bytes")
        report.append({
            "team_id": team_id,
            "slug": slug,
            "active_label": label,
            "mesh_components": mesh_count,
            "png": str(png_path),
        })
        # Unload back to stock so the next isolated route loads via config.json.
        bridge.reload_drop_in_stadium()

    (OUT_DIR / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
