"""Render 4 GPU inspection screenshots of Map_Gate2_Broadcast at key clip frames."""

from __future__ import annotations

import json
import math
from pathlib import Path
import struct
import time
import traceback
import unreal
import zlib

BAKED_DIR = Path(r"E:\Projects\fm27-renderer\recordings\ue5\baked30")
QA_DIR = Path(r"E:\Projects\fm27-renderer\recordings\ue5\qa_renders")
MAP_PATH = "/Game/Gate2/Maps/Map_Gate2_Broadcast"


def load_baked(clip_base: str) -> dict:
    meta = json.loads((BAKED_DIR / f"{clip_base}.baked30.json").read_text(encoding="utf-8"))
    f_cnt, e_cnt, b_cnt = int(meta["frame_count"]), int(meta["entity_count"]), int(meta["bone_count"])
    with open(meta["binary_file"], "rb") as f:
        f.seek(12)
        payload = f.read()

    def take(off: int, cnt: int):
        return struct.unpack_from(f"<{cnt}f", payload, off), off + cnt * 4

    off = 0
    bpos, off = take(off, f_cnt * 3)
    brot, off = take(off, f_cnt * 4)
    cpos, off = take(off, f_cnt * 3)
    crpy, off = take(off, f_cnt * 3)
    rpos, off = take(off, f_cnt * e_cnt * 3)
    rrot, off = take(off, f_cnt * e_cnt * 4)
    return {
        "meta": meta,
        "f_cnt": f_cnt,
        "e_cnt": e_cnt,
        "bpos": bpos,
        "brot": brot,
        "cpos": cpos,
        "crpy": crpy,
        "rpos": rpos,
        "rrot": rrot,
    }


def look_at_rotator(cam_pos: tuple[float, float, float], target: tuple[float, float, float]) -> unreal.Rotator:
    dx, dy, dz = target[0] - cam_pos[0], target[1] - cam_pos[1], target[2] - cam_pos[2]
    yaw = math.degrees(math.atan2(dy, dx))
    pitch = math.degrees(math.atan2(dz, math.hypot(dx, dy)))
    return unreal.Rotator(0.0, pitch, yaw)


def apply_pose(
    data: dict,
    fi: int,
    player_actors: list[unreal.SkeletalMeshActor],
    ball_actor: unreal.StaticMeshActor,
    anims: list[unreal.AnimSequence],
) -> tuple[float, float, float]:
    e_cnt = data["e_cnt"]
    ents_meta = data["meta"]["entities"]
    t_sec = float(fi) / 30.0
    for ei, act in enumerate(player_actors):
        p_off = (fi * e_cnt + ei) * 3
        r_off = (fi * e_cnt + ei) * 4
        loc = unreal.Vector(data["rpos"][p_off], data["rpos"][p_off + 1], data["rpos"][p_off + 2])
        q = unreal.Quat(data["rrot"][r_off], data["rrot"][r_off + 1], data["rrot"][r_off + 2], data["rrot"][r_off + 3])
        act.set_actor_location_and_rotation(loc, q.rotator(), False, False)
        sc = float(ents_meta[ei]["ue_scale"])
        act.set_actor_scale3d(unreal.Vector(sc, sc, sc))
        smc = act.skeletal_mesh_component
        smc.set_relative_scale3d(unreal.Vector(1.0, 1.0, 1.0))
        smc.override_animation_data(anims[ei], is_looping=False, is_playing=False, position=t_sec, play_rate=1.0)

    bx, by, bz = data["bpos"][fi * 3], data["bpos"][fi * 3 + 1], data["bpos"][fi * 3 + 2] + 11.0
    bq = unreal.Quat(data["brot"][fi * 4], data["brot"][fi * 4 + 1], data["brot"][fi * 4 + 2], data["brot"][fi * 4 + 3])
    ball_actor.set_actor_location_and_rotation(unreal.Vector(bx, by, bz), bq.rotator(), False, False)
    return (bx, by, bz)


def main() -> None:
    QA_DIR.mkdir(parents=True, exist_ok=True)
    level_sub = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    cur_lvl = level_sub.get_current_level()
    world = cur_lvl.get_world() if cur_lvl is not None else None
    if world is None or world.get_name() != "Map_Gate2_Broadcast":
        if not level_sub.load_level(MAP_PATH):
            raise RuntimeError(f"Failed to load {MAP_PATH}")
        world = level_sub.get_current_level().get_world()
    all_actors = actor_sub.get_all_level_actors()
    player_actors = sorted(
        [a for a in all_actors if isinstance(a, unreal.SkeletalMeshActor) and a.get_actor_label().startswith("Player_")],
        key=lambda a: a.get_actor_label(),
    )
    ball_actor = next(a for a in all_actors if a.get_actor_label() == "MatchBall")
    cam_actor = next(a for a in all_actors if a.get_actor_label() == "BroadcastCamera")
    broadcast_hfov = float(cam_actor.get_cine_camera_component().get_horizontal_field_of_view())
    unreal.log(f"BroadcastCamera hfov = {broadcast_hfov:.3f} deg")
    if len(player_actors) != 22:
        raise RuntimeError(f"Expected 22 Player_ actors, found {len(player_actors)}")

    c1 = load_baked("clip_20261128_010945")
    c2 = load_baked("clip_20261128_012703")

    def load_anims(clip_data: dict) -> list[unreal.AnimSequence]:
        cname = clip_data["meta"]["source_clip"]
        out = []
        for ei, ent in enumerate(clip_data["meta"]["entities"]):
            path = f"/Game/Gate2/Anims/{cname}/Anim_{cname}_E{ei:02d}_T{ent['team_index']}_N{ent['shirt_number']}"
            anim = unreal.EditorAssetLibrary.load_asset(path)
            if anim is None:
                raise RuntimeError(f"Missing anim {path}")
            out.append(anim)
        return out

    anims1 = load_anims(c1)
    anims2 = load_anims(c2)

    rt = unreal.RenderingLibrary.create_render_target2d(
        world, 1280, 720, unreal.TextureRenderTargetFormat.RTF_RGBA8_SRGB
    )
    cap = actor_sub.spawn_actor_from_class(unreal.SceneCapture2D, unreal.Vector(0, 0, 500), unreal.Rotator(0, 0, 0))
    cc = cap.capture_component2d
    cc.set_editor_property("texture_target", rt)
    cc.set_editor_property("capture_source", unreal.SceneCaptureSource.SCS_FINAL_TONE_CURVE_HDR)
    cc.set_editor_property("capture_every_frame", False)
    cc.set_editor_property("capture_on_movement", False)

    def write_png_from_rt(out_path: Path) -> None:
        pixels = unreal.RenderingLibrary.read_render_target(world, rt, normalize=False)
        if not pixels:
            raise RuntimeError(f"read_render_target returned empty for {out_path.name}")
        w, h = 1280, 720
        raw = bytearray()
        for y in range(h):
            raw.append(0)  # filter type 0
            row_start = y * w
            for x in range(w):
                c = pixels[row_start + x]
                raw.extend((int(c.r) & 0xFF, int(c.g) & 0xFF, int(c.b) & 0xFF, 255))

        def chunk(tag: bytes, data: bytes) -> bytes:
            return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

        ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
        idat = zlib.compress(bytes(raw), 6)
        png_bytes = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")
        out_path.write_bytes(png_bytes)

    def snap(filename: str, loc: tuple[float, float, float], rot: unreal.Rotator, fov: float) -> None:
        cap.set_actor_location_and_rotation(unreal.Vector(*loc), rot, False, False)
        cc.set_editor_property("fov_angle", fov)
        cc.capture_scene()
        out_file = QA_DIR / filename
        if out_file.exists():
            out_file.unlink()
        unreal.RenderingLibrary.export_render_target(world, rt, str(QA_DIR), filename)
        if not out_file.exists():
            write_png_from_rt(out_file)
        unreal.log(f"Captured {filename} ({out_file.stat().st_size} B)")

    try:
        unreal.log("Starting QA captures...")
        # Shot 1 & 2: clip_010945 midfield aerial action at frame 450 (t=15.0s)
        bx1, by1, bz1 = apply_pose(c1, 450, player_actors, ball_actor, anims1)
        c1_loc = (c1["cpos"][450 * 3], c1["cpos"][450 * 3 + 1], c1["cpos"][450 * 3 + 2])
        c1_rot = unreal.Rotator(c1["crpy"][450 * 3], c1["crpy"][450 * 3 + 1], c1["crpy"][450 * 3 + 2])
        snap("qa_01_broadcast_openplay.png", c1_loc, c1_rot, broadcast_hfov)

        close1_loc = (bx1 + 650.0, by1 - 750.0, 210.0)
        snap("qa_02_closeup_players.png", close1_loc, look_at_rotator(close1_loc, (bx1, by1, 100.0)), 48.0)

        # Shot 3 & 4: clip_012703 Kepa save at frame 161 (t=5.37s)
        bx2, by2, bz2 = apply_pose(c2, 161, player_actors, ball_actor, anims2)
        c2_loc = (c2["cpos"][161 * 3], c2["cpos"][161 * 3 + 1], c2["cpos"][161 * 3 + 2])
        c2_rot = unreal.Rotator(c2["crpy"][161 * 3], c2["crpy"][161 * 3 + 1], c2["crpy"][161 * 3 + 2])
        snap("qa_03_broadcast_shot_save.png", c2_loc, c2_rot, broadcast_hfov)

        close2_loc = (bx2 + 780.0, by2 - 680.0, 220.0)
        snap("qa_04_closeup_keeper_save.png", close2_loc, look_at_rotator(close2_loc, (bx2 - 80.0, by2, 100.0)), 48.0)
        unreal.log("QA renders COMPLETE!")
    except Exception:
        unreal.log_error("QA capture failed:\n" + traceback.format_exc())
        raise
    finally:
        cap.destroy_actor()
        unreal.RenderingLibrary.release_render_target2d(rt)


if __name__ == "__main__":
    main()
