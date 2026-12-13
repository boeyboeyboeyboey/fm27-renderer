"""Headless UE 5.8 Stage B3 GPU QA: thin fwidth() goal nets, MetaHuman male/female bodies, sculpted kit/boots, RealFaces & fallback hair."""

from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import struct
import time
import traceback
import unreal
import zlib

ROOT = Path(r"E:\Projects\fm27-renderer")
MAP_PATH = "/Game/Gate3/Maps/Map_Gate3_Live"
QA_DIR = ROOT / "recordings" / "ue5" / "qa_stage_b3"
BODY_HEAD_SECTIONS = ("Head", "Eyes", "LashLine")


def look_at_rotator(cam_pos: tuple[float, float, float], target: tuple[float, float, float]) -> unreal.Rotator:
    dx, dy, dz = target[0] - cam_pos[0], target[1] - cam_pos[1], target[2] - cam_pos[2]
    yaw = math.degrees(math.atan2(dy, dx))
    pitch = math.degrees(math.atan2(dz, math.hypot(dx, dy)))
    return unreal.Rotator(0.0, pitch, yaw)


def facing_xy(owner: unreal.Actor) -> tuple[float, float]:
    """Horizontal unit facing of a player: back shirt number's inverse up vector, else actor forward."""
    sm_comps = owner.get_components_by_class(unreal.StaticMeshComponent)
    num_comp = next((c for c in sm_comps if c.get_name() == "BackShirtNumber"), None)
    if num_comp is not None:
        back_vec = num_comp.get_up_vector()
        fx, fy = -float(back_vec.x), -float(back_vec.y)
    else:
        fwd = owner.get_actor_forward_vector()
        fx, fy = float(fwd.x), float(fwd.y)
    norm = math.hypot(fx, fy)
    return (fx / norm, fy / norm) if norm > 1e-4 else (1.0, 0.0)


def head_face_dir_xy(pc: unreal.FM27PoseableMeshComponent) -> "tuple[float, float] | None":
    """Horizontal unit face direction from the head socket's +Y (UE right vector), or None if pitched too far."""
    head_xf = pc.get_socket_transform("head", unreal.RelativeTransformSpace.RTS_WORLD)
    right = head_xf.rotation.rotator().get_right_vector()
    hx, hy = float(right.x), float(right.y)
    norm = math.hypot(hx, hy)
    if norm < 0.3:
        return None
    return (hx / norm, hy / norm)


def compute_png_stats(pixels: list[unreal.Color]) -> dict[str, float]:
    n = max(1, len(pixels))
    luma_sum = 0.0
    zero_cnt = 0
    clip_cnt = 0
    for c in pixels:
        r, g, b = int(c.r), int(c.g), int(c.b)
        luma_sum += 0.2126 * r + 0.7152 * g + 0.0722 * b
        if r < 8 and g < 8 and b < 8:
            zero_cnt += 1
        if r > 248 and g > 248 and b > 248:
            clip_cnt += 1
    return {
        "mean_luma": round(luma_sum / n, 2),
        "zero_frac": round(zero_cnt / n, 4),
        "clipped_frac": round(clip_cnt / n, 4),
    }


def write_png_from_pixels(out_path: Path, pixels: list[unreal.Color], w: int = 1280, h: int = 720) -> None:
    raw = bytearray()
    for y in range(h):
        raw.append(0)
        row_start = y * w
        for x in range(w):
            c = pixels[row_start + x]
            raw.extend((int(c.r) & 0xFF, int(c.g) & 0xFF, int(c.b) & 0xFF, 255))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw), 6)
    out_path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b""))


def main() -> None:
    QA_DIR.mkdir(parents=True, exist_ok=True)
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

    male_mesh = bridge.get_editor_property("player_mesh_asset")
    female_mesh = bridge.get_editor_property("female_player_mesh_asset")
    hair_meshes = list(bridge.get_editor_property("fallback_hair_meshes"))
    if not male_mesh or "SKM_FM27_Player_Male" not in male_mesh.get_path_name():
        raise RuntimeError(f"Expected SKM_FM27_Player_Male, got {male_mesh}")
    if not female_mesh or "SKM_FM27_Player_Female" not in female_mesh.get_path_name():
        raise RuntimeError(f"Expected SKM_FM27_Player_Female, got {female_mesh}")
    if len(hair_meshes) != 3:
        raise RuntimeError(f"Expected 3 FallbackHairMeshes, got {len(hair_meshes)}")

    if os.environ.get("FM27_SYNC_REALFACES") == "1":  # A/B timing: the old synchronous head loads
        bridge.set_editor_property("async_real_face_loads", False)
    unreal.log(f"RealFaces async loads: {bridge.get_editor_property('async_real_face_loads')}")

    if not bridge.initialize_live_rig():
        raise RuntimeError("FM27LiveBridgeActor.initialize_live_rig() returned False")

    deadline = time.perf_counter() + 20.0
    dt = 1.0 / 60.0
    poll_ms = []  # game-thread time of each poll (head loads land here), for the load-hitch numbers below

    def timed_poll():
        t = time.perf_counter()
        bridge.poll_and_apply_now(dt)
        poll_ms.append((time.perf_counter() - t) * 1000.0)

    while time.perf_counter() < deadline:
        timed_poll()
        if bridge.is_bridge_connected() and bridge.get_frames_received() >= 45:
            break
        time.sleep(0.012)

    if not bridge.is_bridge_connected():
        raise RuntimeError("Bridge failed to connect to Local\\FM27_LiveBridge_v2")

    # RealFaces heads load asynchronously; wait until every queued head is loaded and mounted before counting or shooting them.
    rf_wait_t0 = time.perf_counter()
    rf_wait_deadline = rf_wait_t0 + 60.0
    while int(bridge.get_pending_real_face_load_count()) > 0 and time.perf_counter() < rf_wait_deadline:
        timed_poll()
        time.sleep(0.012)
    rf_pending_left = int(bridge.get_pending_real_face_load_count())
    unreal.log(f"RealFaces async load wait: {time.perf_counter() - rf_wait_t0:.2f} s, pending left {rf_pending_left}")
    slow = sorted(poll_ms, reverse=True)
    unreal.log(f"Poll times through connect and head loading: {len(poll_ms)} polls, max {slow[0]:.1f} ms, "
               f"next {', '.join(f'{v:.0f}' for v in slow[1:6])} ms; over 50 ms: {sum(v > 50 for v in poll_ms)}, "
               f"over 100 ms: {sum(v > 100 for v in poll_ms)}, over 250 ms: {sum(v > 250 for v in poll_ms)}")
    if rf_pending_left > 0:
        unreal.log_warning(f"RealFaces async loads still pending after 60 s: {rf_pending_left}")

    frames_rx = int(bridge.get_frames_received())
    tear_fails = int(bridge.get_tear_failures())
    on_pitch_players = int(bridge.get_visible_on_pitch_count())
    compute_ms = float(bridge.get_last_tick_compute_ms())
    if frames_rx < 30 or tear_fails != 0 or on_pitch_players != 22:
        raise RuntimeError(
            f"Live poll assertion failed: frames={frames_rx}, tears={tear_fails}, on_pitch={on_pitch_players}"
        )

    pose_comps = [
        comp
        for a in unreal.GameplayStatics.get_all_actors_of_class(world, unreal.Actor)
        if not a.get_editor_property("hidden")
        for comp in a.get_components_by_class(unreal.FM27PoseableMeshComponent)
    ]
    if len(pose_comps) != 22:
        raise RuntimeError(f"Expected 22 visible pose components, found {len(pose_comps)}")

    # UNVERIFIED: is_material_section_shown is not checked against a UE stub (stub file not present in repo).
    section_api = hasattr(pose_comps[0], "is_material_section_shown")
    if not section_api:
        unreal.log_warning("is_material_section_shown not exposed; Head/Eyes/LashLine section check skipped")

    realfaces_mounted_count = 0
    realface_eyes_visible = 0
    fallback_hair_visible_count = 0
    fallback_nohead_count = 0
    body_head_count = 0
    any_body_head = False
    female_entities_count = 0
    realfaces_comps: list[unreal.FM27PoseableMeshComponent] = []
    body_head_nonrf_comps: list[unreal.FM27PoseableMeshComponent] = []
    female_comps: list[unreal.FM27PoseableMeshComponent] = []
    neck_dists: list[float] = []
    rf_pose_devs: list[float] = []
    distinct_body_meshes: set[str] = set()
    failures: list[str] = []

    for pc in pose_comps:
        owner = pc.get_owner()
        label = owner.get_actor_label()
        sc = float(owner.get_actor_scale3d().x)
        sk_asset = pc.get_skinned_asset()
        if sk_asset is not None:
            distinct_body_meshes.add(str(sk_asset.get_name()))
        sk_path = sk_asset.get_path_name() if sk_asset else ""
        is_female = "SKM_FM27_Player_Female" in sk_path
        if is_female:
            female_entities_count += 1
            female_comps.append(pc)

        slots = [str(n) for n in pc.get_material_slot_names()]
        body_has_head = "Head" in slots
        if body_has_head:
            any_body_head = True

        sm_comps = owner.get_components_by_class(unreal.StaticMeshComponent)
        # Stage B3 Option 2: RealFaceHead is a skinned follower (SkeletalMeshComponent) of the body's leader pose.
        sk_comps = owner.get_components_by_class(unreal.SkeletalMeshComponent)
        rf_comp = next((c for c in sk_comps if c.get_name() == "RealFaceHead"), None)
        fb_head = next((c for c in sm_comps if c.get_name() == "FallbackHead"), None)
        fb_hair = next((c for c in sm_comps if c.get_name() == "FallbackHair"), None)
        # Logging only (kit smear diagnosis): per-slot material and base material for every entity.
        _rf_vis = rf_comp.is_visible() if (rf_comp is not None and hasattr(rf_comp, "is_visible")) else None
        _sk_name = sk_asset.get_name() if sk_asset is not None else None
        unreal.log(f"[MatDiag] {label} female={is_female} realface_visible={_rf_vis} skmesh={_sk_name}")
        for _si, _sn in enumerate(slots):
            _m = pc.get_material(_si) if hasattr(pc, "get_material") else None
            _mname = _m.get_name() if _m is not None else None
            _mcls = _m.get_class().get_name() if (_m is not None and hasattr(_m, "get_class")) else None
            _base = None
            if _m is not None and hasattr(_m, "get_base_material"):
                _bm = _m.get_base_material()
                _base = _bm.get_name() if _bm is not None else None
            unreal.log(f"[MatDiag]   slot {_si} {_sn} -> {_mname} class={_mcls} base={_base}")
            if _m is not None and "KitCloth" in str(_sn):
                # Logging only: KitCloth MID parameter values (kit smear diagnosis).
                def _mid_param(_names, _pname):
                    for _fn in _names:
                        if hasattr(_m, _fn):
                            return getattr(_m, _fn)(_pname)
                    return "n/a"
                try:
                    _use_kit = _mid_param(["get_scalar_parameter_value", "k2_get_scalar_parameter_value"], "UseKitTexture")
                    _kit_tex = _mid_param(["get_texture_parameter_value", "k2_get_texture_parameter_value"], "KitTexture")
                    _kit_tex_name = _kit_tex.get_name() if (_kit_tex is not None and hasattr(_kit_tex, "get_name")) else _kit_tex
                    _base_col = _mid_param(["get_vector_parameter_value", "k2_get_vector_parameter_value"], "BaseColor")
                    unreal.log(f"[MatDiag]     KitCloth params UseKitTexture={_use_kit} KitTexture={_kit_tex_name} BaseColor={_base_col}")
                except Exception as _e:
                    unreal.log_warning(f"[MatDiag]     KitCloth param read failed on {label}: {_e}")
        if rf_comp is None or fb_head is None or fb_hair is None:
            raise RuntimeError(f"Missing head/hair components on {label}")

        rf_vis = bool(rf_comp.is_visible())
        fh_vis = bool(fb_head.is_visible())
        fhair_vis = bool(fb_hair.is_visible())
        skip_neck = False
        if rf_vis:
            if fh_vis or fhair_vis:
                raise RuntimeError(f"Both RealFaceHead and FallbackHead/Hair visible on {label}")
            realfaces_mounted_count += 1
            realfaces_comps.append(pc)
            if body_has_head and section_api:
                for sec in BODY_HEAD_SECTIONS:
                    if sec not in slots:
                        raise RuntimeError(f"Body on {label} has Head slot but no {sec} slot")
                    if pc.is_material_section_shown(slots.index(sec), 0):
                        raise RuntimeError(f"{sec} section still shown on LOD 0 with RealFace on {label}")
            # Diagnostic only (not a failure): the body Neck stays shown under a RealFace that has a neck texture.
            if "Neck" in slots and section_api:
                try:
                    neck_idx = slots.index("Neck")
                    neck_shown = bool(pc.is_material_section_shown(neck_idx, 0))
                    neck_mat = pc.get_material(neck_idx)
                    neck_mat_name = neck_mat.get_name() if neck_mat else "None"
                    unreal.log(f"[NeckDiag] {label} neck_shown={neck_shown} neck_mat={neck_mat_name}")
                except Exception as exc:
                    unreal.log_warning(f"[NeckDiag] {label} failed: {exc}")
            if rf_comp.get_skinned_asset() is None:
                raise RuntimeError(f"RealFaceHead visible without a skinned asset on {label}")
            # Leader-pose link: the follower's neck/head bones must sit exactly on the body's bones.
            for bone in ("spine_05", "neck_01", "neck_02", "head"):
                fl = rf_comp.get_socket_location(bone)
                ld = pc.get_socket_location(bone)
                gap = math.sqrt((fl.x - ld.x) ** 2 + (fl.y - ld.y) ** 2 + (fl.z - ld.z) ** 2)
                if gap > 0.5:
                    raise RuntimeError(f"RealFaceHead bone {bone} is {gap:.2f} cm off the body bone on {label} (leader pose not linked)")
            head_loc = rf_comp.get_socket_location("head")
            # An unlinked follower draws the reference pose, so the link check only means something when the body's
            # head bone is away from it (SK_Mannequin reference head, component space).
            head_cs = pc.get_socket_transform("head", unreal.RelativeTransformSpace.RTS_COMPONENT).translation
            rf_pose_devs.append(math.sqrt((head_cs.x - 0.0) ** 2 + (head_cs.y - 0.663) ** 2 + (head_cs.z - 162.575) ** 2))
            # Report only (no gate): RealFace eyeballs from the per-head side file (RealFaceEye0/1 static meshes).
            eye_comps = [c for c in sm_comps if c.get_name() in ("RealFaceEye0", "RealFaceEye1")]
            eyes_vis = [c for c in eye_comps if c.is_visible() and c.get_editor_property("static_mesh") is not None]
            eye_face = head_face_dir_xy(pc)
            for c in eyes_vis:
                el = c.get_world_location()
                fwd = ((el.x - head_loc.x) * eye_face[0] + (el.y - head_loc.y) * eye_face[1]) if eye_face else float("nan")
                unreal.log(f"[EyeDiag] {label} {c.get_name()} offset_from_head_cm=({el.x - head_loc.x:.2f}, "
                           f"{el.y - head_loc.y:.2f}, {el.z - head_loc.z:.2f}) forward_cm={fwd:.2f} "
                           f"scale={c.get_world_scale().x:.3f} mat={c.get_material(0).get_name() if c.get_material(0) else None}")
            if len(eyes_vis) == 2:
                realface_eyes_visible += 1
            else:
                unreal.log_warning(f"[EyeDiag] {label} RealFace mounted with {len(eyes_vis)} of 2 eyes visible")
        elif body_has_head:
            if fh_vis:
                raise RuntimeError(f"double head on {label}")
            if section_api and not pc.is_material_section_shown(slots.index("Head"), 0):
                raise RuntimeError(f"no head on {label}: body Head section hidden without a RealFace")
            body_head_count += 1
            if fhair_vis:
                fallback_hair_visible_count += 1
            if not is_female:
                body_head_nonrf_comps.append(pc)
            skip_neck = True
        else:
            if not fh_vis:
                raise RuntimeError(f"Neither RealFaceHead nor FallbackHead visible on {label}")
            fallback_nohead_count += 1
            if fhair_vis:
                fallback_hair_visible_count += 1
            head_loc = fb_head.get_world_location()

        if not skip_neck:
            neck01_xf = pc.get_socket_transform("neck_01", unreal.RelativeTransformSpace.RTS_WORLD)
            dx = float(head_loc.x) - float(neck01_xf.translation.x)
            dy = float(head_loc.y) - float(neck01_xf.translation.y)
            dz = float(head_loc.z) - float(neck01_xf.translation.z)
            dist = math.sqrt(dx * dx + dy * dy + dz * dz) / max(0.5, sc)
            neck_dists.append(dist)
            if not (0.0 <= dist <= 18.0):  # min lowered 2.0 -> 0.0 (user, 2026-12-05): origin spacing, not seating
                raise RuntimeError(f"Neck-to-head distance out of range on {label}: {dist:.2f} cm")

    if realfaces_mounted_count < 1:
        raise RuntimeError(f"Expected >= 1 RealFaces mounted entity, got {realfaces_mounted_count}")
    unreal.log(f"RealFaces body head-bone deviation from reference pose (cm): {[round(v, 2) for v in rf_pose_devs]}")
    if max(rf_pose_devs) < 2.0:
        failures.append(f"Leader-link check inconclusive: every RealFaces body is within 2 cm of the reference pose {rf_pose_devs}")
    if (fallback_nohead_count + body_head_count) >= 1 and fallback_hair_visible_count < 1:
        raise RuntimeError(
            f"Expected >= 1 FallbackHair visible entity among fallback players, got {fallback_hair_visible_count}"
        )
    if any_body_head and body_head_count < 1:
        raise RuntimeError(f"Body has Head slot but no body-head fallback entity counted, got {body_head_count}")
    if female_entities_count < 1:
        raise RuntimeError(f"Expected >= 1 female entity, got {female_entities_count}")
    if len(distinct_body_meshes) < 3:
        raise RuntimeError(f"Expected >= 3 distinct BodyType meshes active, got {sorted(distinct_body_meshes)}")

    rt = unreal.RenderingLibrary.create_render_target2d(
        world, 1280, 720, unreal.TextureRenderTargetFormat.RTF_RGBA8_SRGB
    )
    cap = actor_sub.spawn_actor_from_class(unreal.SceneCapture2D, unreal.Vector(0, 0, 500), unreal.Rotator(0, 0, 0))
    cc = cap.capture_component2d
    cc.set_editor_property("texture_target", rt)
    cc.set_editor_property("capture_source", unreal.SceneCaptureSource.SCS_FINAL_TONE_CURVE_HDR)
    cc.set_editor_property("capture_every_frame", False)
    cc.set_editor_property("capture_on_movement", False)
    cc.set_editor_property("always_persist_rendering_state", True)

    image_metrics: dict[str, dict[str, float]] = {}

    def snap_at(filename: str, loc: unreal.Vector, rot: unreal.Rotator, hfov: float) -> None:
        cap.set_actor_location_and_rotation(loc, rot, False, False)
        cc.set_editor_property("fov_angle", hfov)
        cc.capture_scene()
        cc.capture_scene()
        pixels = unreal.RenderingLibrary.read_render_target(world, rt, normalize=False)
        image_metrics[filename] = compute_png_stats(pixels)
        out_file = QA_DIR / filename
        if out_file.exists():
            out_file.unlink()
        unreal.RenderingLibrary.export_render_target(world, rt, str(QA_DIR), filename)
        if not out_file.exists():
            write_png_from_pixels(out_file, pixels)
        if not out_file.exists() or out_file.stat().st_size < 1000:
            raise RuntimeError(f"Screenshot export failed for {out_file}")
        unreal.log(f"Captured {filename} stats={image_metrics[filename]}")

    def snap_player_closeup(filename: str, pc: unreal.FM27PoseableMeshComponent, full_body: bool = False) -> None:
        head_xf = pc.get_socket_transform("head", unreal.RelativeTransformSpace.RTS_WORLD)
        hx, hy, hz = float(head_xf.translation.x), float(head_xf.translation.y), float(head_xf.translation.z)
        fx, fy = facing_xy(pc.get_owner())
        rx, ry = -fy, fx
        diag_x = fx * 0.85 + rx * 0.52
        diag_y = fy * 0.85 + ry * 0.52
        if full_body:
            cam_pos = unreal.Vector(hx + diag_x * 390.0, hy + diag_y * 390.0, hz - 62.0)
            target = (hx, hy, hz - 78.0)
            fov = 52.0
        else:
            cam_pos = unreal.Vector(hx + diag_x * 115.0, hy + diag_y * 115.0, hz + 4.0)
            target = (hx, hy, hz - 10.0)
            fov = 36.0
        snap_at(filename, cam_pos, look_at_rotator((float(cam_pos.x), float(cam_pos.y), float(cam_pos.z)), target), fov)

    def snap_body_head_closeup(filename: str, pc: unreal.FM27PoseableMeshComponent, distance: float, fov: float) -> None:
        # Eyes sit ~7 cm above the head socket (rest-pose head bone z 162.6 cm).
        head_xf = pc.get_socket_transform("head", unreal.RelativeTransformSpace.RTS_WORLD)
        hx, hy, hz = float(head_xf.translation.x), float(head_xf.translation.y), float(head_xf.translation.z)
        tz = hz + 7.0
        face = head_face_dir_xy(pc)
        if face is None:
            unreal.log_warning("Head pitched too far for face direction; using body facing for close-up")
            face = facing_xy(pc.get_owner())
        fx, fy = face
        cam_pos = unreal.Vector(hx + fx * distance, hy + fy * distance, tz)
        snap_at(filename, cam_pos, look_at_rotator((float(cam_pos.x), float(cam_pos.y), tz), (hx, hy, tz)), fov)

    def pick_best_lit(candidates: list[unreal.FM27PoseableMeshComponent]) -> tuple[unreal.FM27PoseableMeshComponent, float]:
        suns = unreal.GameplayStatics.get_all_actors_of_class(world, unreal.DirectionalLight)
        if not suns:
            unreal.log_warning("No DirectionalLight found; using first body-head candidate, lighting unchecked")
            return candidates[0], float("nan")
        if len(suns) > 1:
            unreal.log_warning(f"{len(suns)} DirectionalLights found; using {suns[0].get_actor_label()}")
        sun_fwd = suns[0].get_actor_forward_vector()
        sx, sy = -float(sun_fwd.x), -float(sun_fwd.y)
        norm = math.hypot(sx, sy)
        if norm < 1e-4:
            unreal.log_warning("Sun is near-vertical; no horizontal direction, using first body-head candidate")
            return candidates[0], float("nan")
        sx, sy = sx / norm, sy / norm
        best_pc, best_dot, best_head = None, -2.0, None
        for pc in candidates:
            head_dir = head_face_dir_xy(pc)
            if head_dir is None:
                unreal.log_warning(f"Head pitched too far for face direction, skipping {pc.get_owner().get_actor_label()}")
                continue
            dot = head_dir[0] * sx + head_dir[1] * sy
            if dot > best_dot:
                best_pc, best_dot, best_head = pc, dot, head_dir
        if best_pc is None:
            unreal.log_warning("No body-head candidate has a usable face direction; using first candidate, lighting unchecked")
            return candidates[0], float("nan")
        bfx, bfy = facing_xy(best_pc.get_owner())
        angle_deg = math.degrees(math.acos(max(-1.0, min(1.0, best_head[0] * bfx + best_head[1] * bfy))))
        unreal.log(
            f"Fallback pick: {best_pc.get_owner().get_actor_label()}, sun dot (head) = {best_dot:.3f}, "
            f"head-vs-body angle = {angle_deg:.1f} deg"
        )
        return best_pc, best_dot

    emirates_dir = ROOT / "stadiums" / "5114336"
    if emirates_dir.exists():
        bridge.load_custom_stadium_for_test(str(emirates_dir))

    try:
        # 1. Broadcast Daylight view (off-white square goal nets)
        bridge.set_lighting_preset(1)
        bridge.set_team_colored_nets(False)
        bridge.set_goal_net_pattern(0)
        snap_at(
            "b3_01_broadcast_day.png",
            cam_actor.get_actor_location(),
            cam_actor.get_actor_rotation(),
            float(cam_actor.get_cine_camera_component().get_horizontal_field_of_view()),
        )

        # 2. Goal close-up (Daylight, thin square net + rear stanchions + active ripple)
        bridge.trigger_goal_net_impact_for_test(unreal.Vector(-5435.0, 40.0, 120.0), unreal.Vector(-1.0, 0.0, 0.0))
        snap_at(
            "b3_02_goal_closeup_day.png",
            unreal.Vector(-4350.0, -760.0, 210.0),
            look_at_rotator((-4350.0, -760.0, 210.0), (-5320.0, 0.0, 120.0)),
            44.0,
        )

        # 3. Night floodlights + home-team colored goal net toggle (plus hex net pattern showcase)
        bridge.set_lighting_preset(3)
        bridge.set_team_colored_nets(True)
        bridge.set_goal_net_pattern(1)
        snap_at(
            "b3_03_goal_team_tint_night.png",
            unreal.Vector(-4350.0, -760.0, 210.0),
            look_at_rotator((-4350.0, -760.0, 210.0), (-5320.0, 0.0, 120.0)),
            44.0,
        )

        # Restore Daylight + default off-white square nets for player close-ups
        bridge.set_lighting_preset(1)
        bridge.set_team_colored_nets(False)
        bridge.set_goal_net_pattern(0)

        # 4. RealFaces mounted outfield male player close-up (face + hair + neck seam + sculpted kit)
        rf_target = realfaces_comps[1] if len(realfaces_comps) > 1 else realfaces_comps[0]
        snap_player_closeup("b3_04_player_closeup_realfaces.png", rf_target, full_body=False)

        # 5. Unmapped male player close-ups (own body Head section, sun-facing choice), wide and tight
        if body_head_nonrf_comps:
            best_pc, best_dot = pick_best_lit(body_head_nonrf_comps)
            best_label = best_pc.get_owner().get_actor_label()
            unreal.log(f"Fallback close-up player: {best_label}, dot toward sun = {best_dot:.3f}")
            if best_dot < 0.3:
                unreal.log_warning(f"Fallback close-up face may be partly in shadow: dot {best_dot:.3f} < 0.3 on {best_label}")
            snap_body_head_closeup("b3_05_player_closeup_fallback.png", best_pc, 115.0, 36.0)
            snap_body_head_closeup("b3_05b_player_face_fallback.png", best_pc, 60.0, 30.0)
        else:
            failures.append("No non-female, no-RealFace body-head player for the fallback close-up")

        # 6. Female MetaHuman player close-up (switched via IsMale/GenderIndex)
        snap_player_closeup("b3_06_player_closeup_female.png", female_comps[0], full_body=True)

        if os.environ.get("FM27_STAGE1_CLOSEUPS") == "1":
            def snap_extra(filename: str, pc, dist: float, cam_dz: float, tgt_dz: float, fov: float, back: bool = False) -> None:
                hxf = pc.get_socket_transform("head", unreal.RelativeTransformSpace.RTS_WORLD)
                ex, ey, ez = float(hxf.translation.x), float(hxf.translation.y), float(hxf.translation.z)
                bfx, bfy = facing_xy(pc.get_owner())
                brx, bry = -bfy, bfx
                if back:
                    dx, dy = -bfx * 0.88 + brx * 0.47, -bfy * 0.88 + bry * 0.47
                else:
                    dx, dy = bfx * 0.85 + brx * 0.52, bfy * 0.85 + bry * 0.52
                cpos = unreal.Vector(ex + dx * dist, ey + dy * dist, ez + cam_dz)
                snap_at(filename, cpos, look_at_rotator((float(cpos.x), float(cpos.y), float(cpos.z)), (ex, ey, ez + tgt_dz)), fov)
                image_metrics.pop(filename, None)

            male_pc = body_head_nonrf_comps[0] if body_head_nonrf_comps else realfaces_comps[0]
            snap_extra("stage1_male_full_front.png", male_pc, 260.0, -75.0, -75.0, 46.0)
            snap_extra("stage1_male_armpit_shorts.png", male_pc, 155.0, -55.0, -60.0, 38.0)
            snap_extra("stage1_female_hem_front.png", female_comps[0], 130.0, -75.0, -75.0, 36.0)
            snap_extra("stage1_female_hem_back.png", female_comps[0], 130.0, -72.0, -78.0, 36.0, back=True)

        if os.environ.get("FM27_REALFACE_CLOSEUPS") == "1":
            # Stage 2 Phase 2C: orbit every RealFaces player's head (face-relative yaw) plus two pitched-down views.
            # (view, yaw deg from face toward the head's right, distance cm, camera dz cm, target dz cm, hfov)
            rf_views = (
                ("front", 0.0, 120.0, 0.0, 0.0, 30.0),
                ("q34", 45.0, 120.0, 0.0, 0.0, 30.0),
                ("side", 90.0, 120.0, 0.0, 0.0, 30.0),
                ("back34", 135.0, 120.0, 0.0, 0.0, 30.0),
                ("back", 180.0, 120.0, 0.0, 0.0, 30.0),
                ("front_high", 20.0, 100.0, 55.0, -6.0, 32.0),
                ("back_high", 180.0, 100.0, 55.0, -6.0, 32.0),
                # Eye close-ups: the eyes sit about 5 cm above the head bone (RealFaces GLB bind pose).
                ("eyes", 0.0, 45.0, 5.0, 5.0, 24.0),
                ("eyes_q34", 35.0, 45.0, 5.0, 5.0, 24.0),
            )
            rf_poses = []
            for rf_idx, rf_pc in enumerate(realfaces_comps):
                rf_label = rf_pc.get_owner().get_actor_label()
                rsc = float(rf_pc.get_owner().get_actor_scale3d().x)
                # Component-space neck/shoulder bone poses at capture, for offline LBS reproduction of the neck.
                bones = {}
                for bone in ("spine_03", "spine_04", "spine_05", "neck_01", "neck_02", "head",
                             "clavicle_l", "clavicle_r", "upperarm_l", "upperarm_r"):
                    bx = rf_pc.get_socket_transform(bone, unreal.RelativeTransformSpace.RTS_COMPONENT)
                    q = bx.rotation
                    bones[bone] = {"t": [bx.translation.x, bx.translation.y, bx.translation.z], "q": [q.x, q.y, q.z, q.w]}
                rf_poses.append({"idx": rf_idx, "label": rf_label, "bones": bones})
                (QA_DIR / "rf_pose.json").write_text(json.dumps(rf_poses, indent=1), encoding="utf-8")
                hxf = rf_pc.get_socket_transform("head", unreal.RelativeTransformSpace.RTS_WORLD)
                hx, hy, hz = float(hxf.translation.x), float(hxf.translation.y), float(hxf.translation.z)
                face = head_face_dir_xy(rf_pc) or facing_xy(rf_pc.get_owner())
                ffx, ffy = face
                frx, fry = -ffy, ffx
                for view, yaw, dist, cam_dz, tgt_dz, fov in rf_views:
                    ca, sa = math.cos(math.radians(yaw)), math.sin(math.radians(yaw))
                    dx, dy = ffx * ca + frx * sa, ffy * ca + fry * sa
                    cpos = unreal.Vector(hx + dx * dist * rsc, hy + dy * dist * rsc, hz + cam_dz * rsc)
                    fname = f"s2_rf{rf_idx}_{rf_label}_{view}.png"
                    snap_at(fname, cpos, look_at_rotator((float(cpos.x), float(cpos.y), float(cpos.z)), (hx, hy, hz + tgt_dz * rsc)), fov)
                    image_metrics.pop(fname, None)
    except Exception:
        unreal.log_error("Stage B3 QA capture failed:\n" + traceback.format_exc())
        raise
    finally:
        cap.destroy_actor()
        unreal.RenderingLibrary.release_render_target2d(rt)

    # Metric gates: collect, don't stop the run. Thresholds unchanged.
    for fname, st in image_metrics.items():
        if st["clipped_frac"] > 0.0:
            failures.append(f"Clipped highlights in {fname}: {st}")
        if fname == "b3_04_player_closeup_realfaces.png":
            zero_limit = 0.075
        elif fname == "b3_02_goal_closeup_day.png":
            zero_limit = 0.03
        else:
            zero_limit = 0.025
        if "night" not in fname and st["zero_frac"] > zero_limit:
            failures.append(f"Crushed blacks > {zero_limit} in daylight shot {fname}: {st}")
    if compute_ms >= 3.0:
        failures.append(f"Tick compute exceeded 3.0 ms budget: {compute_ms:.3f} ms")

    # Repeated-frame check: byte-identical PNGs mean a shot did not render.
    seen_digests: dict[str, str] = {}
    for fname in image_metrics:
        digest = hashlib.sha256((QA_DIR / fname).read_bytes()).hexdigest()
        if digest in seen_digests:
            failures.append(f"Repeated frame: {fname} is byte-identical to {seen_digests[digest]}")
        else:
            seen_digests[digest] = fname

    report = {
        "frames_received": frames_rx,
        "tear_failures": tear_fails,
        "on_pitch_players": on_pitch_players,
        "last_tick_compute_ms": compute_ms,
        "realfaces_mounted_count": realfaces_mounted_count,
        "realface_eyes_visible_count": realface_eyes_visible,
        "fallback_hair_visible_count": fallback_hair_visible_count,
        "body_head_count": body_head_count,
        "female_entities_count": female_entities_count,
        "distinct_body_meshes": sorted(distinct_body_meshes),
        "neck01_to_head_norm_dist_range_cm": [round(min(neck_dists), 2), round(max(neck_dists), 2)],
        "image_metrics": image_metrics,
        "failures": failures,
    }
    (QA_DIR / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    if failures:
        raise RuntimeError("Stage B3 VERIFY FAILED:\n" + "\n".join(failures))
    unreal.log(f"Stage B3 VERIFY COMPLETE: {json.dumps(report)}")


if __name__ == "__main__":
    main()
