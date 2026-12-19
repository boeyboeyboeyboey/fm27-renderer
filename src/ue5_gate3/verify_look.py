"""Fixed picture set for the pitch-and-players look work (wiki/fm-look-diagnosis.md).

Renders the same frame of the test clip under several conditions and lenses, so each stage can be compared with the
stage before it and with the reference stills:
  set A  Emirates, clip kits (Brighton blue v Arsenal red): five conditions wide, two telephoto views, two close-ups
  set B  Anfield, swapped kits (Liverpool away white v Chelsea away black), checked pitch: overcast and night
  set H  hair: twelve heads with very different hair on the Emirates players, front and back, day and night, plus the
         same heads on a long lens from the TV gantry. Its pictures use the live window's anti-aliasing (TSR).

It starts and stops its own replay streamer, because set B needs another one with other kits. Run with run_look.py.
Env: FM27_LOOK_TAG, FM27_LOOK_SETS (default "A,B"), FM27_LOOK_ONLY (comma separated name parts), FM27_PY (system
Python), FM27_LOOK_HOLD (clip frame, default 496), FM27_LOOK_WARMUP (default 16).
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback

import unreal

_HERE = Path("E:/Projects/fm27-renderer/src/ue5_gate3")
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from verify_common import Checks, finish_realface_eyes, free_memory, require, reseed

ROOT = _HERE.parents[1]
MAP_PATH = "/Game/Gate3/Maps/Map_Gate3_Live"
OUT_DIR = ROOT / "recordings" / "ue5" / "look" / os.environ.get("FM27_LOOK_TAG", "run1")
SETS = [s.strip() for s in os.environ.get("FM27_LOOK_SETS", "A,B").split(",") if s.strip()]
ONLY = [s.strip() for s in os.environ.get("FM27_LOOK_ONLY", "").split(",") if s.strip()]
PY = os.environ.get("FM27_PY", "python")
HOLD = int(os.environ.get("FM27_LOOK_HOLD", "496"))
WARMUP = int(os.environ.get("FM27_LOOK_WARMUP", "16"))
WIDTH, HEIGHT = 1600, 900
UIDS = "0=14060325,1=14124634,12=14136117,13=14148163"
EXTRA_STREAMER_ARGS = os.environ.get("FM27_LOOK_STREAMER_ARGS", "").split()

# (name, lighting preset, weather preset): presets as in verify_broadcast_phase1.py
CONDITIONS_A = [("day", 1, 1), ("overcast", 1, 2), ("golden", 2, 1), ("night", 3, 1), ("rain", 1, 3)]
CONDITIONS_B = [("overcast", 1, 2), ("night", 3, 1), ("day", 1, 1)]
# Set W (only when asked for): every weather that sets A and B leave out, wide view only.
CONDITIONS_W = [("heavyrain", 1, 4), ("snow", 1, 5), ("goldovercast", 2, 2), ("goldrain", 2, 3), ("nightovercast", 3, 2),
                ("nightrain", 3, 3), ("nightheavyrain", 3, 4), ("nightsnow", 3, 5)]


def h_conditions() -> list[tuple[str, int, int]]:
    """Picture set H conditions. FM27_H_CONDITIONS="day,rain,..." picks names from A and W; unset means day and night."""
    raw = os.environ.get("FM27_H_CONDITIONS", "").strip()
    if not raw:
        return [("day", 1, 1), ("night", 3, 1)]
    table = {name: (name, lighting, weather) for name, lighting, weather in CONDITIONS_A + CONDITIONS_W}
    names = [n.strip() for n in raw.split(",") if n.strip()]
    unknown = [n for n in names if n not in table]
    if unknown:
        raise SystemExit(f"FM27_H_CONDITIONS: unknown {', '.join(unknown)}; valid: {', '.join(table)}")
    return [table[n] for n in names]
# Telephoto views: pixel in the 1280x720 wide frame to centre on, and the horizontal field of view.
TELES = {"teleA": (640.0, 515.0, 6.0), "teleB": (925.0, 570.0, 7.5), "teleC": (1070.0, 360.0, 8.0)}


# Set H: entity slot -> face pack head. Slot 32 has no face pack head, so it shows our own hair.
HAIR_HEADS = {16: (2000220048, "cropped"), 33: (36152916, "tzolis"), 14: (29179241, "haaland"), 15: (67215284, "cucurella"),
              17: (653054, "modric"), 18: (28116386, "gordon"), 20: (37024025, "vandijk"), 25: (18106083, "doku"),
              27: (18004457, "debruyne"), 28: (43424738, "calafiori"), 30: (45111891, "mitoma"), 19: (98028755, "salah"),
              32: (None, "nopack"),
              # No-pack players (no faces/glb/<uid>.glb). Each fake uid is brute-forced so the mirrored FM27 PickLook
              # (FM27Hair::PickLook, FM27HairStyles.h:91-148) gives the style in the comment. HairIndex 250 is out of
              # range, so the style comes from the Men table: Men[african][length-1][seed % 4].
              21: (2000600001, "np_messy_beard"),       # light 3, len 1, seed%4=0 -> Men[0][0][0] Messy; beard1 (len 3)
              22: (2000600006, "np_sidesweep_stache"),  # light 3, len 2, seed%4=2 -> Men[0][1][2] SideSweep; moustache
              26: (2000600008, "np_curlyfade_goatee"),  # dark 14, len 1, seed%4=1 -> Men[1][0][1] CurlyFade; goatee (len 2)
              29: (2000600009, "np_coil_stubble"),      # dark 14, len 2, seed%4=1 -> Men[1][1][1] Coil; stubble2 (len 1)
              31: (2000600007, "np_bobcurly"),          # light 3, len 3, seed%4=2 -> Men[0][2][2] BobCurly; no facial hair
              34: (2000600003, "np_braids")}            # dark 14, len 3, seed%4=3 -> Men[1][2][3] Braids; no facial hair
# Looks for the no-pack slots, slot=skintone:hairlength:hairindex:faciallength:facialindex:r:g:b (replay_streamer --looks).
HAIR_LOOKS = ",".join([
    "21=3:1:-1:3:5:70:45:25",     # dark brown hair, full beard (Beard1)
    "22=3:2:-1:2:6:210:175:100",  # blond hair, moustache
    "26=14:1:-1:2:4:22:20:20",    # black hair, goatee
    "29=14:2:-1:1:2:25:22:22",    # black hair, stubble (Stubble2)
    "31=3:3:-1:0:0:140:100:60",   # light brown hair, no facial hair
    "34=14:3:-1:0:0:20:18:18",    # black hair, no facial hair
])
HAIR_LONG_LENS = ("cropped", "cucurella", "debruyne", "mitoma", "salah", "nopack",
                  "np_messy_beard", "np_sidesweep_stache", "np_curlyfade_goatee", "np_coil_stubble", "np_bobcurly", "np_braids")


class Streamer:
    def __init__(self, extra: list[str]):
        cmd = [PY, str(ROOT / "src" / "fm27_to_ue5" / "replay_streamer.py"), "--fps", "16.5", "--loops", "0",
               "--duration", "0", "--hold-frame", str(HOLD), "--override-unique-ids", UIDS, *EXTRA_STREAMER_ARGS, *extra]
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PYTHON")}
        self.log = open(OUT_DIR / "streamer.log", "a", encoding="utf-8")
        self.proc = subprocess.Popen(cmd, stdout=self.log, stderr=self.log, env=env, creationflags=0x08000000)
        time.sleep(2.0)

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(timeout=10)
        self.log.close()


def pixel_rotation(rot: unreal.Rotator, hfov: float, px: float, py: float) -> unreal.Rotator:
    """Rotation that puts pixel (px, py) of a 1280x720 view with this rotation and field of view in the centre."""
    f = 640.0 / math.tan(math.radians(hfov) * 0.5)
    fwd, right, up = (unreal.MathLibrary.get_forward_vector(rot), unreal.MathLibrary.get_right_vector(rot),
                      unreal.MathLibrary.get_up_vector(rot))
    d = fwd * f + right * (px - 640.0) + up * (360.0 - py)
    return unreal.Rotator(0.0, math.degrees(math.atan2(d.z, math.hypot(d.x, d.y))), math.degrees(math.atan2(d.y, d.x)))


def look_at(a: unreal.Vector, b: unreal.Vector) -> unreal.Rotator:
    d = b - a
    return unreal.Rotator(0.0, math.degrees(math.atan2(d.z, math.hypot(d.x, d.y))), math.degrees(math.atan2(d.y, d.x)))


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    level_sub = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    require(level_sub.load_level(MAP_PATH), f"Failed to load {MAP_PATH}")
    world = level_sub.get_current_level().get_world()
    actors = actor_sub.get_all_level_actors()
    bridge = next(a for a in actors if isinstance(a, unreal.FM27LiveBridgeActor))
    cam = next(a for a in actors if a.get_actor_label() == "BroadcastCamera")
    ppv = next(a for a in actors if a.get_actor_label() == "PostProcess_BroadcastTV")
    cine = cam.get_cine_camera_component()
    h_set = h_conditions()  # validate FM27_H_CONDITIONS before the scene work starts
    checks = Checks()
    report: dict[str, object] = {"shots": {}, "hold": HOLD}
    finish_realface_eyes(checks)

    for cmd in ("r.RayTracing.SceneCaptures 1", "r.Lumen.HardwareRayTracing 1", "r.Shadow.Virtual.Enable 1",
                "r.MegaLights.Allowed 1", "r.MegaLights.HardwareRayTracing 1"):
        unreal.SystemLibrary.execute_console_command(world, cmd)

    rt = unreal.RenderingLibrary.create_render_target2d(world, WIDTH, HEIGHT, unreal.TextureRenderTargetFormat.RTF_RGBA8_SRGB)
    cap = actor_sub.spawn_actor_from_class(unreal.SceneCapture2D, unreal.Vector(0, 0, 500), unreal.Rotator(0, 0, 0))
    cc = cap.capture_component2d
    for key, value in (("texture_target", rt), ("capture_source", unreal.SceneCaptureSource.SCS_FINAL_TONE_CURVE_HDR),
                       ("capture_every_frame", False), ("capture_on_movement", False),
                       ("always_persist_rendering_state", True), ("use_ray_tracing_if_enabled", True)):
        cc.set_editor_property(key, value)

    def snap(name: str, loc: unreal.Vector, rot: unreal.Rotator, hfov: float) -> None:
        if ONLY and not any(part in name for part in ONLY):
            return
        cc.set_editor_property("post_process_settings", ppv.get_editor_property("settings"))
        cc.set_editor_property("post_process_blend_weight", 1.0)
        cap.set_actor_location_and_rotation(loc, rot, False, False)
        cc.set_editor_property("fov_angle", hfov)
        t0 = time.time()
        for _ in range(WARMUP):
            cc.capture_scene()
        target = OUT_DIR / f"{name}.png"
        if target.exists():
            target.unlink()
        unreal.RenderingLibrary.export_render_target(world, rt, str(OUT_DIR), f"{name}.png")
        checks.check(f"shot:{name}", target.exists(), value=round(time.time() - t0, 1), expect="png written")
        report["shots"][name] = {"hfov": round(hfov, 2), "seconds": round(time.time() - t0, 2)}

    def feed(frames: int) -> int:
        applied, deadline = 0, time.time() + 30.0
        while time.time() < deadline and applied < frames:
            if bridge.poll_and_apply_now(0.033):
                applied += 1
            time.sleep(0.02)
        deadline = time.time() + 40.0
        while time.time() < deadline and int(bridge.get_pending_real_face_load_count()) > 0:
            bridge.poll_and_apply_now(0.033)
            time.sleep(0.05)
        return applied

    def run_set(label: str, stadium: str, streamer_args: list[str], conditions: list[tuple[str, int, int]], close: bool) -> None:
        streamer = Streamer(streamer_args)
        try:
            n = feed(14)
            checks.check(f"{label}:frames", n >= 14, value=n, expect=">= 14")
            bridge.set_use_tv_gantry_camera(True)
            bridge.reset_broadcast_camera()
            free_memory()
            require(bridge.load_custom_stadium_for_test(str(ROOT / "stadiums" / stadium)), f"stadium {stadium} did not load")
            free_memory()
            bridge.poll_and_apply_now(0.033)
            reseed(bridge)
            # Exertion builds up over the first half: A looks like minute 15, B like minute 25 and later.
            bridge.seed_player_exertion_for_test(0.45 if label == "A" else 0.9, 0.15, 0.04)
            for cond, lighting, weather in conditions:
                bridge.set_lighting_preset(lighting)
                bridge.set_weather_preset(weather)
                bridge.advance_atmosphere_for_test(0.0, 1)
                loc, rot, hfov = cam.get_actor_location(), cam.get_actor_rotation(), float(cine.get_horizontal_field_of_view())
                snap(f"{label}_{cond}_wide", loc, rot, hfov)
                if cond in ("day", "night") or label == "B":
                    for tele, (px, py, fov) in TELES.items():
                        if cond == "night" and tele == "teleC":
                            continue
                        snap(f"{label}_{cond}_{tele}", loc, pixel_rotation(rot, hfov, px, py), fov)
                if close and cond == "day":
                    # Players nearest to the telephoto centres, seen from 4.6 m on the camera side and the far side.
                    f = 640.0 / math.tan(math.radians(hfov) * 0.5)
                    fwd, right, up = (unreal.MathLibrary.get_forward_vector(rot), unreal.MathLibrary.get_right_vector(rot),
                                      unreal.MathLibrary.get_up_vector(rot))
                    seen = {}
                    for i in range(50):
                        p = bridge.get_entity_world_location_cm(i)
                        if p.length() < 1.0:
                            continue
                        v = p + unreal.Vector(0.0, 0.0, 95.0) - loc
                        z = v.dot(fwd)
                        if z > 100.0:
                            seen[i] = (round(640.0 + f * v.dot(right) / z), round(360.0 - f * v.dot(up) / z), p)
                    report[f"{label}_pixels"] = {i: s[:2] for i, s in seen.items()}
                    for tag, (px, py) in {"closeA": (640, 515), "closeB": (955, 585)}.items():
                        i = min(seen, key=lambda k: (seen[k][0] - px) ** 2 + (seen[k][1] - py) ** 2)
                        eye = seen[i][2] + unreal.Vector(0.0, 0.0, 100.0)
                        for side, sgn in (("near", -1.0), ("far", 1.0)):
                            pos = eye + unreal.Vector(-110.0, 450.0 * sgn, 25.0)
                            snap(f"{label}_{cond}_{tag}_{side}", pos, look_at(pos, eye), 44.0)
                            if tag == "closeB":
                                feet = seen[i][2] + unreal.Vector(0.0, 0.0, 14.0)
                                low = feet + unreal.Vector(-60.0, 190.0 * sgn, 45.0)
                                snap(f"{label}_{cond}_{tag}_{side}feet", low, look_at(low, feet), 34.0)
                                chest = seen[i][2] + unreal.Vector(0.0, 0.0, 125.0)
                                mid = chest + unreal.Vector(-70.0, 230.0 * sgn, 15.0)
                                snap(f"{label}_{cond}_{tag}_{side}chest", mid, look_at(mid, chest), 34.0)
        finally:
            streamer.stop()

    def run_hair_set() -> None:
        ids = UIDS + "," + ",".join(f"{slot}={uid}" for slot, (uid, _) in HAIR_HEADS.items() if uid)
        streamer = Streamer(["--override-unique-ids", ids, "--looks", HAIR_LOOKS])
        try:
            n = feed(14)
            checks.check("H:frames", n >= 14, value=n, expect=">= 14")
            bridge.set_use_tv_gantry_camera(True)
            bridge.reset_broadcast_camera()
            require(bridge.load_custom_stadium_for_test(str(ROOT / "stadiums" / "5114336")), "stadium did not load")
            free_memory()
            bridge.poll_and_apply_now(0.033)
            reseed(bridge)
            bridge.seed_player_exertion_for_test(0.45, 0.15, 0.04)
            flags = [unreal.EngineShowFlagsSetting(show_flag_name="TemporalAA", enabled=True)]
            cc.set_editor_property("show_flag_settings", flags)
            anchors = {}
            for actor in unreal.GameplayStatics.get_all_actors_of_class(world, unreal.Actor):  # the players are transient
                label = actor.get_actor_label()
                if label.startswith("FM27_Entity_") and int(label[-2:]) in HAIR_HEADS:
                    anchors[int(label[-2:])] = next(
                        c for c in actor.get_components_by_class(unreal.SceneComponent) if c.get_name() == "HeadAnchor")
            require(len(anchors) == len(HAIR_HEADS), f"found {len(anchors)} of {len(HAIR_HEADS)} players")
            for cond, lighting, weather in h_set:
                bridge.set_lighting_preset(lighting)
                bridge.set_weather_preset(weather)
                bridge.advance_atmosphere_for_test(0.0, 1)
                gantry = cam.get_actor_location()
                for slot, (_, name) in HAIR_HEADS.items():
                    place = anchors[slot].get_world_transform()
                    # The anchor sits 148 cm up the upright body; the face looks along its +Y axis.
                    head = unreal.MathLibrary.transform_location(place, unreal.Vector(0.0, 1.0, 17.0))
                    for side, off in (("front", unreal.Vector(85.0, 125.0, 12.0)), ("back", unreal.Vector(-70.0, -130.0, 30.0))):
                        pos = head + unreal.MathLibrary.transform_direction(place, off)
                        snap(f"H_{cond}_{name}_{side}", pos, look_at(pos, head), 27.0)
                    if name in HAIR_LONG_LENS:
                        snap(f"H_{cond}_{name}_lens", gantry, look_at(gantry, head), 1.6)
        finally:
            streamer.stop()

    try:
        if "H" in SETS:
            run_hair_set()
        if "A" in SETS:
            run_set("A", "5114336", [], CONDITIONS_A, True)
        if "B" in SETS:
            run_set("B", "676", ["--home-kit", "676:1", "--away-kit", "630:1", "--pitch-pattern", "1"], CONDITIONS_B, False)
        if "W" in SETS:
            run_set("W", "5114336", [], CONDITIONS_W, False)
        checks.finish(report, str(OUT_DIR / "report.json"))
        unreal.log(f"[Look] VERIFY COMPLETE -> {OUT_DIR}")
    except Exception:
        unreal.log_error("[Look] failed:\n" + traceback.format_exc())
        raise
    finally:
        cap.destroy_actor()
        unreal.RenderingLibrary.release_render_target2d(rt)


if __name__ == "__main__":
    main()
