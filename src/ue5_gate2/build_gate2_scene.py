"""Build UE 5.8 Gate 2 broadcast level, procedural materials, AnimSequences, and LevelSequences."""

from __future__ import annotations

import json
import math
from pathlib import Path
import struct
import unreal

BAKED_DIR = Path(r"E:\Projects\fm27-renderer\recordings\ue5\baked30")
MANNY_MESH_PATH = "/Game/Characters/Mannequins/Meshes/SKM_Manny_Simple"
MANNY_SKEL_PATH = "/Game/Characters/Mannequins/Meshes/SK_Mannequin"
MAP_PATH = "/Game/Gate2/Maps/Map_Gate2_Broadcast"


def read_baked_clip(meta_path: Path) -> dict:
    """Load pre-resampled 30fps clip binary and JSON metadata using stdlib struct."""
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    f_cnt = int(meta["frame_count"])
    e_cnt = int(meta["entity_count"])
    b_cnt = int(meta["bone_count"])
    bin_path = Path(meta["binary_file"])

    with open(bin_path, "rb") as f:
        hdr_f, hdr_e, hdr_b = struct.unpack("<iii", f.read(12))
        if (hdr_f, hdr_e, hdr_b) != (f_cnt, e_cnt, b_cnt):
            raise ValueError(f"Header mismatch in {bin_path}")
        payload = f.read()

    def take_floats(offset: int, count: int) -> tuple[tuple[float, ...], int]:
        vals = struct.unpack_from(f"<{count}f", payload, offset)
        return vals, offset + count * 4

    off = 0
    ball_pos_flat, off = take_floats(off, f_cnt * 3)
    ball_rot_flat, off = take_floats(off, f_cnt * 4)
    cam_pos_flat, off = take_floats(off, f_cnt * 3)
    cam_rpy_flat, off = take_floats(off, f_cnt * 3)
    root_pos_flat, off = take_floats(off, f_cnt * e_cnt * 3)
    root_rot_flat, off = take_floats(off, f_cnt * e_cnt * 4)
    bone_pos_flat, off = take_floats(off, f_cnt * e_cnt * b_cnt * 3)
    bone_rot_flat, off = take_floats(off, f_cnt * e_cnt * b_cnt * 4)
    if off != len(payload):
        raise ValueError(f"Payload length mismatch: consumed {off} of {len(payload)}")

    return {
        "meta": meta,
        "f_cnt": f_cnt,
        "e_cnt": e_cnt,
        "b_cnt": b_cnt,
        "ball_pos": ball_pos_flat,
        "ball_rot": ball_rot_flat,
        "cam_pos": cam_pos_flat,
        "cam_rpy": cam_rpy_flat,
        "root_pos": root_pos_flat,
        "root_rot": root_rot_flat,
        "bone_pos": bone_pos_flat,
        "bone_rot": bone_rot_flat,
    }


def ensure_clean_asset(asset_path: str, asset_class, factory):
    """Load existing asset or create a new one cleanly without ForceDeleteObjects."""
    pkg, name = asset_path.rsplit("/", 1)
    if unreal.EditorAssetLibrary.does_asset_exist(asset_path):
        asset = unreal.EditorAssetLibrary.load_asset(asset_path)
        if asset is not None and isinstance(asset, asset_class):
            return asset
    tools = unreal.AssetToolsHelpers.get_asset_tools()
    return tools.create_asset(name, pkg, asset_class, factory)


def build_materials() -> dict[str, unreal.MaterialInterface]:
    """Create procedural broadcast grass, pitch lines, ball, and kit materials."""
    mel = unreal.MaterialEditingLibrary

    # 1. Procedural mowed-stripe broadcast grass
    grass_path = "/Game/Gate2/Materials/M_Gate2_BroadcastGrass"
    m_grass = ensure_clean_asset(grass_path, unreal.Material, unreal.MaterialFactoryNew())
    mel.delete_all_material_expressions(m_grass) if hasattr(mel, "delete_all_material_expressions") else None
    # Disconnect existing links cleanly in case of re-run
    for prop in (
        unreal.MaterialProperty.MP_BASE_COLOR,
        unreal.MaterialProperty.MP_ROUGHNESS,
        unreal.MaterialProperty.MP_METALLIC,
        unreal.MaterialProperty.MP_SPECULAR,
    ):
        mel.disconnect_material_property(m_grass, prop)

    wp = mel.create_material_expression(m_grass, unreal.MaterialExpressionWorldPosition, -900, 0)
    mask_x = mel.create_material_expression(m_grass, unreal.MaterialExpressionComponentMask, -720, 0)
    mask_x.set_editor_property("r", True)
    mask_x.set_editor_property("g", False)
    mask_x.set_editor_property("b", False)
    mask_x.set_editor_property("a", False)
    mel.connect_material_expressions(wp, "", mask_x, "")

    div_w = mel.create_material_expression(m_grass, unreal.MaterialExpressionDivide, -560, 0)
    div_w.set_editor_property("const_b", 550.0)  # 5.5m mowed stripe width
    mel.connect_material_expressions(mask_x, "", div_w, "A")

    flr = mel.create_material_expression(m_grass, unreal.MaterialExpressionFloor, -420, 0)
    mel.connect_material_expressions(div_w, "", flr, "")

    fmod = mel.create_material_expression(m_grass, unreal.MaterialExpressionFmod, -280, 0)
    const_two = mel.create_material_expression(m_grass, unreal.MaterialExpressionConstant, -420, 120)
    const_two.set_editor_property("r", 2.0)
    mel.connect_material_expressions(flr, "", fmod, "A")
    mel.connect_material_expressions(const_two, "", fmod, "B")

    abs_n = mel.create_material_expression(m_grass, unreal.MaterialExpressionAbs, -140, 0)
    mel.connect_material_expressions(fmod, "", abs_n, "")

    col_dark = mel.create_material_expression(m_grass, unreal.MaterialExpressionConstant3Vector, -300, -240)
    col_dark.set_editor_property("constant", unreal.LinearColor(0.016, 0.082, 0.014, 1.0))
    col_light = mel.create_material_expression(m_grass, unreal.MaterialExpressionConstant3Vector, -300, -120)
    col_light.set_editor_property("constant", unreal.LinearColor(0.030, 0.132, 0.024, 1.0))

    lerp = mel.create_material_expression(m_grass, unreal.MaterialExpressionLinearInterpolate, 20, -120)
    mel.connect_material_expressions(col_dark, "", lerp, "A")
    mel.connect_material_expressions(col_light, "", lerp, "B")
    mel.connect_material_expressions(abs_n, "", lerp, "Alpha")
    mel.connect_material_property(lerp, "", unreal.MaterialProperty.MP_BASE_COLOR)

    rough = mel.create_material_expression(m_grass, unreal.MaterialExpressionConstant, 0, 80)
    rough.set_editor_property("r", 0.84)
    mel.connect_material_property(rough, "", unreal.MaterialProperty.MP_ROUGHNESS)

    spec = mel.create_material_expression(m_grass, unreal.MaterialExpressionConstant, 0, 160)
    spec.set_editor_property("r", 0.22)
    mel.connect_material_property(spec, "", unreal.MaterialProperty.MP_SPECULAR)

    metal = mel.create_material_expression(m_grass, unreal.MaterialExpressionConstant, 0, 240)
    metal.set_editor_property("r", 0.0)
    mel.connect_material_property(metal, "", unreal.MaterialProperty.MP_METALLIC)

    m_grass.set_editor_property("used_with_static_lighting", True)
    mel.recompile_material(m_grass)
    unreal.EditorAssetLibrary.save_asset(grass_path)

    # 2. Parameterized base material for goal frames, ball, and kits
    kit_base_path = "/Game/Gate2/Materials/M_Gate2_Solid"
    m_solid = ensure_clean_asset(kit_base_path, unreal.Material, unreal.MaterialFactoryNew())
    mel.delete_all_material_expressions(m_solid) if hasattr(mel, "delete_all_material_expressions") else None
    for prop in (
        unreal.MaterialProperty.MP_BASE_COLOR,
        unreal.MaterialProperty.MP_ROUGHNESS,
        unreal.MaterialProperty.MP_METALLIC,
    ):
        mel.disconnect_material_property(m_solid, prop)

    v_col = mel.create_material_expression(m_solid, unreal.MaterialExpressionVectorParameter, -260, -80)
    v_col.set_editor_property("parameter_name", "BaseColor")
    v_col.set_editor_property("default_value", unreal.LinearColor(0.85, 0.85, 0.85, 1.0))
    mel.connect_material_property(v_col, "", unreal.MaterialProperty.MP_BASE_COLOR)

    s_rough = mel.create_material_expression(m_solid, unreal.MaterialExpressionScalarParameter, -260, 80)
    s_rough.set_editor_property("parameter_name", "Roughness")
    s_rough.set_editor_property("default_value", 0.62)
    mel.connect_material_property(s_rough, "", unreal.MaterialProperty.MP_ROUGHNESS)

    c_met = mel.create_material_expression(m_solid, unreal.MaterialExpressionConstant, -260, 180)
    c_met.set_editor_property("r", 0.0)
    mel.connect_material_property(c_met, "", unreal.MaterialProperty.MP_METALLIC)

    m_solid.set_editor_property("used_with_skeletal_mesh", True)
    m_solid.set_editor_property("used_with_static_lighting", True)
    mel.recompile_material(m_solid)
    unreal.EditorAssetLibrary.save_asset(kit_base_path)

    def make_mi(name: str, rgba: list[float], roughness_val: float) -> unreal.MaterialInstanceConstant:
        mi_path = f"/Game/Gate2/Materials/{name}"
        mi = ensure_clean_asset(mi_path, unreal.MaterialInstanceConstant, unreal.MaterialInstanceConstantFactoryNew())
        mi.set_editor_property("parent", m_solid)
        # Unity Color RGB is sRGB [0..1]; convert to LinearColor approximately via gamma 2.2 so UE5 matches Unity hue
        lin = [math.pow(max(0.0, min(1.0, float(c))), 2.2) for c in rgba[:3]]
        mel.set_material_instance_vector_parameter_value(
            mi, "BaseColor", unreal.LinearColor(lin[0], lin[1], lin[2], 1.0)
        )
        mel.set_material_instance_scalar_parameter_value(mi, "Roughness", roughness_val)
        unreal.EditorAssetLibrary.save_asset(mi_path)
        return mi

    mats = {
        "grass": m_grass,
        "line": make_mi("MI_Gate2_Line", [0.92, 0.92, 0.92, 1.0], 0.85),
        "ball": make_mi("MI_Gate2_Ball", [0.95, 0.95, 0.95, 1.0], 0.35),
    }
    return mats, make_mi


def bake_anim_sequences(clip_data: dict, skel: unreal.Skeleton) -> list[unreal.AnimSequence]:
    """Bake one UAnimSequence per player entity at 30fps."""
    clip_name = clip_data["meta"]["source_clip"]
    f_cnt = clip_data["f_cnt"]
    e_cnt = clip_data["e_cnt"]
    b_cnt = clip_data["b_cnt"]
    bone_names = clip_data["meta"]["bone_names"]
    bpos = clip_data["bone_pos"]
    brot = clip_data["bone_rot"]

    factory = unreal.AnimSequenceFactory()
    factory.target_skeleton = skel
    scale_keys = [unreal.Vector(1.0, 1.0, 1.0)] * f_cnt

    anims: list[unreal.AnimSequence] = []
    for ei in range(e_cnt):
        ent = clip_data["meta"]["entities"][ei]
        safe_name = f"Anim_{clip_name}_E{ei:02d}_T{ent['team_index']}_N{ent['shirt_number']}"
        anim_path = f"/Game/Gate2/Anims/{clip_name}/{safe_name}"
        anim = ensure_clean_asset(anim_path, unreal.AnimSequence, factory)
        ctrl = anim.controller
        ctrl.open_bracket(unreal.Text(f"Bake {safe_name}"))
        ctrl.remove_all_bone_tracks()
        ctrl.set_frame_rate(unreal.FrameRate(30, 1))
        ctrl.set_number_of_frames(unreal.FrameNumber(f_cnt))

        for bi, bname in enumerate(bone_names):
            ctrl.add_bone_curve(bname)
            pos_list = []
            rot_list = []
            for fi in range(f_cnt):
                base_idx = ((fi * e_cnt + ei) * b_cnt + bi)
                p_off = base_idx * 3
                r_off = base_idx * 4
                if bname == "root":
                    pos_list.append(unreal.Vector(0.0, 0.0, 0.0))
                    rot_list.append(unreal.Quat(0.0, 0.0, 0.0, 1.0))
                else:
                    pos_list.append(unreal.Vector(bpos[p_off], bpos[p_off + 1], bpos[p_off + 2]))
                    rot_list.append(unreal.Quat(brot[r_off], brot[r_off + 1], brot[r_off + 2], brot[r_off + 3]))
            ctrl.set_bone_track_keys(bname, pos_list, rot_list, scale_keys)

        ctrl.close_bracket()
        unreal.EditorAssetLibrary.save_asset(anim_path)
        anims.append(anim)
    return anims


def unwrap_euler_sequence(quats_flat: tuple[float, ...], f_cnt: int, stride_elems: int, elem_offset: int) -> tuple[list[float], list[float], list[float]]:
    """Convert xyzw quaternions into continuous unwrapped (roll, pitch, yaw) degree lists."""
    rolls, pitches, yaws = [], [], []
    for fi in range(f_cnt):
        off = (fi * stride_elems + elem_offset) * 4
        r = unreal.Quat(quats_flat[off], quats_flat[off + 1], quats_flat[off + 2], quats_flat[off + 3]).rotator()
        rl, pt, yw = float(r.roll), float(r.pitch), float(r.yaw)
        if fi > 0:
            rl = rolls[-1] + ((rl - rolls[-1] + 180.0) % 360.0 - 180.0)
            pt = pitches[-1] + ((pt - pitches[-1] + 180.0) % 360.0 - 180.0)
            yw = yaws[-1] + ((yw - yaws[-1] + 180.0) % 360.0 - 180.0)
        rolls.append(rl)
        pitches.append(pt)
        yaws.append(yw)
    return rolls, pitches, yaws


def unwrap_rpy_tuples(rpy_flat: tuple[float, ...], f_cnt: int) -> tuple[list[float], list[float], list[float]]:
    """Unwrap precomputed (roll, pitch, yaw) tuples across frames."""
    rolls, pitches, yaws = [], [], []
    for fi in range(f_cnt):
        rl, pt, yw = rpy_flat[fi * 3], rpy_flat[fi * 3 + 1], rpy_flat[fi * 3 + 2]
        if fi > 0:
            rl = rolls[-1] + ((rl - rolls[-1] + 180.0) % 360.0 - 180.0)
            pt = pitches[-1] + ((pt - pitches[-1] + 180.0) % 360.0 - 180.0)
            yw = yaws[-1] + ((yw - yaws[-1] + 180.0) % 360.0 - 180.0)
        rolls.append(rl)
        pitches.append(pt)
        yaws.append(yw)
    return rolls, pitches, yaws


def key_transform_track(
    binding,
    f_cnt: int,
    xs: list[float],
    ys: list[float],
    zs: list[float],
    rolls: list[float],
    pitches: list[float],
    yaws: list[float],
    uniform_scale: float | None = None,
) -> None:
    """Write 30fps location + rotation (and optional uniform scale) keys onto a Sequencer binding."""
    for tr in list(binding.find_tracks_by_type(unreal.MovieScene3DTransformTrack)):
        binding.remove_track(tr)
    t_track = binding.add_track(unreal.MovieScene3DTransformTrack)
    sec = t_track.add_section()
    sec.set_range(0, f_cnt)
    chans = sec.get_all_channels()
    # Channel order: 0=TX, 1=TY, 2=TZ, 3=RX(Roll), 4=RY(Pitch), 5=RZ(Yaw), 6=SX, 7=SY, 8=SZ
    series = (xs, ys, zs, rolls, pitches, yaws)
    for ci, vals in enumerate(series):
        ch = chans[ci]
        for fi, val in enumerate(vals):
            ch.add_key(unreal.FrameNumber(fi), float(val))
    if uniform_scale is not None:
        for ci in (6, 7, 8):
            chans[ci].add_key(unreal.FrameNumber(0), float(uniform_scale))
            chans[ci].add_key(unreal.FrameNumber(max(0, f_cnt - 1)), float(uniform_scale))


def build_level_sequence(
    seq_name: str,
    clip_data: dict,
    anims: list[unreal.AnimSequence],
    player_actors: list[unreal.SkeletalMeshActor],
    ball_actor: unreal.StaticMeshActor,
    cam_actor: unreal.CineCameraActor,
) -> unreal.LevelSequence:
    """Assemble LevelSequence driving 22 players, ball, and BroadcastCamera at 30fps."""
    f_cnt = clip_data["f_cnt"]
    e_cnt = clip_data["e_cnt"]
    ls_path = f"/Game/Gate2/Sequences/{seq_name}"
    ls = ensure_clean_asset(ls_path, unreal.LevelSequence, unreal.LevelSequenceFactoryNew())

    for tr in list(ls.get_tracks()):
        ls.remove_track(tr)
    for b in list(ls.get_bindings()):
        b.remove()

    ls.set_display_rate(unreal.FrameRate(30, 1))
    ls.set_tick_resolution_directly(unreal.FrameRate(30, 1))
    ls.set_playback_start(0)
    ls.set_playback_end(f_cnt)
    ls.set_view_range_start(0.0)
    ls.set_view_range_end(float(f_cnt) / 30.0)
    ls.set_work_range_start(0.0)
    ls.set_work_range_end(float(f_cnt) / 30.0)

    # Players
    rpos = clip_data["root_pos"]
    rrot = clip_data["root_rot"]
    ents_meta = clip_data["meta"]["entities"]
    for ei in range(e_cnt):
        binding = ls.add_possessable(player_actors[ei])
        xs = [rpos[(fi * e_cnt + ei) * 3] for fi in range(f_cnt)]
        ys = [rpos[(fi * e_cnt + ei) * 3 + 1] for fi in range(f_cnt)]
        zs = [rpos[(fi * e_cnt + ei) * 3 + 2] for fi in range(f_cnt)]
        rls, pts, yws = unwrap_euler_sequence(rrot, f_cnt, e_cnt, ei)
        ent_scale = float(ents_meta[ei]["ue_scale"])
        key_transform_track(binding, f_cnt, xs, ys, zs, rls, pts, yws, uniform_scale=ent_scale)

        a_track = binding.add_track(unreal.MovieSceneSkeletalAnimationTrack)
        a_sec = a_track.add_section()
        a_sec.set_range(0, f_cnt)
        a_sec.params.animation = anims[ei]

    # Ball (raise radius 11 cm above Z=0 when resting on turf)
    b_binding = ls.add_possessable(ball_actor)
    bpos = clip_data["ball_pos"]
    brot = clip_data["ball_rot"]
    bxs = [bpos[fi * 3] for fi in range(f_cnt)]
    bys = [bpos[fi * 3 + 1] for fi in range(f_cnt)]
    bzs = [bpos[fi * 3 + 2] + 11.0 for fi in range(f_cnt)]
    brls, bpts, byws = unwrap_euler_sequence(brot, f_cnt, 1, 0)
    key_transform_track(b_binding, f_cnt, bxs, bys, bzs, brls, bpts, byws, uniform_scale=0.22)

    # Broadcast camera + CameraCut track
    c_binding = ls.add_possessable(cam_actor)
    cpos = clip_data["cam_pos"]
    crpy = clip_data["cam_rpy"]
    cxs = [cpos[fi * 3] for fi in range(f_cnt)]
    cys = [cpos[fi * 3 + 1] for fi in range(f_cnt)]
    czs = [cpos[fi * 3 + 2] for fi in range(f_cnt)]
    crls, cpts, cyws = unwrap_rpy_tuples(crpy, f_cnt)
    key_transform_track(c_binding, f_cnt, cxs, cys, czs, crls, cpts, cyws)

    cut_track = ls.add_track(unreal.MovieSceneCameraCutTrack)
    cut_sec = cut_track.add_section()
    cut_sec.set_range(0, f_cnt)
    cut_sec.set_camera_binding_id(ls.get_binding_id(c_binding))

    unreal.EditorAssetLibrary.save_asset(ls_path)
    return ls


def spawn_box_line(
    actor_sub: unreal.EditorActorSubsystem,
    cube_mesh: unreal.StaticMesh,
    mat: unreal.MaterialInterface,
    label: str,
    loc: tuple[float, float, float],
    scale_cm: tuple[float, float, float],
) -> None:
    """Spawn a scaled cube mesh for pitch markings or goalposts (Engine Cube is 100x100x100 cm)."""
    act = actor_sub.spawn_actor_from_class(
        unreal.StaticMeshActor,
        unreal.Vector(*loc),
        unreal.Rotator(0.0, 0.0, 0.0),
    )
    act.set_actor_label(label)
    smc = act.static_mesh_component
    smc.set_static_mesh(cube_mesh)
    smc.set_material(0, mat)
    smc.set_cast_shadow(False)
    act.set_actor_scale3d(unreal.Vector(scale_cm[0] / 100.0, scale_cm[1] / 100.0, scale_cm[2] / 100.0))


def build_pitch_and_lighting(actor_sub: unreal.EditorActorSubsystem, mats: dict) -> None:
    """Build flat 105x68m pitch, markings, goal frames, floodlight lighting, and TV post-process."""
    plane_mesh = unreal.EditorAssetLibrary.load_asset("/Engine/BasicShapes/Plane")
    cube_mesh = unreal.EditorAssetLibrary.load_asset("/Engine/BasicShapes/Cube")

    # Pitch + apron (Engine Plane is 100x100 cm)
    pitch = actor_sub.spawn_actor_from_class(unreal.StaticMeshActor, unreal.Vector(0, 0, 0), unreal.Rotator(0, 0, 0))
    pitch.set_actor_label("Pitch_Surface")
    pitch.static_mesh_component.set_static_mesh(plane_mesh)
    pitch.static_mesh_component.set_material(0, mats["grass"])
    pitch.static_mesh_component.set_cast_shadow(False)
    pitch.set_actor_scale3d(unreal.Vector(165.0, 125.0, 1.0))  # 165m x 125m apron

    # Standard 105m x 68m markings raised cleanly above Z=0 to prevent grazing-angle Z-fighting
    lw = 20.0
    lh = 4.0
    lz = 1.5
    half_x, half_y = 5250.0, 3400.0
    m_line = mats["line"]
    spawn_box_line(actor_sub, cube_mesh, m_line, "Line_TouchNorth", (0, half_y, lz), (10500 + lw, lw, lh))
    spawn_box_line(actor_sub, cube_mesh, m_line, "Line_TouchSouth", (0, -half_y, lz), (10500 + lw, lw, lh))
    spawn_box_line(actor_sub, cube_mesh, m_line, "Line_GoalWest", (-half_x, 0, lz), (lw, 6800 + lw, lh))
    spawn_box_line(actor_sub, cube_mesh, m_line, "Line_GoalEast", (half_x, 0, lz), (lw, 6800 + lw, lh))
    spawn_box_line(actor_sub, cube_mesh, m_line, "Line_Halfway", (0, 0, lz), (lw, 6800, lh))

    for sign, tag in ((-1.0, "W"), (1.0, "E")):
        gx = sign * half_x
        px = gx - sign * 1650.0
        sx = gx - sign * 550.0
        spawn_box_line(actor_sub, cube_mesh, m_line, f"Line_PenBoxFront_{tag}", (px, 0, lz), (lw, 4032 + lw, lh))
        spawn_box_line(actor_sub, cube_mesh, m_line, f"Line_PenBoxN_{tag}", ((gx + px) * 0.5, 2016, lz), (1650, lw, lh))
        spawn_box_line(actor_sub, cube_mesh, m_line, f"Line_PenBoxS_{tag}", ((gx + px) * 0.5, -2016, lz), (1650, lw, lh))
        spawn_box_line(actor_sub, cube_mesh, m_line, f"Line_SixFront_{tag}", (sx, 0, lz), (lw, 1832 + lw, lh))
        spawn_box_line(actor_sub, cube_mesh, m_line, f"Line_SixN_{tag}", ((gx + sx) * 0.5, 916, lz), (550, lw, lh))
        spawn_box_line(actor_sub, cube_mesh, m_line, f"Line_SixS_{tag}", ((gx + sx) * 0.5, -916, lz), (550, lw, lh))
        spawn_box_line(actor_sub, cube_mesh, m_line, f"Line_PenSpot_{tag}", (gx - sign * 1100.0, 0, lz), (30, 30, lh))

        # Simple white goal frame (732 cm wide x 244 cm high, post radius ~14 cm)
        post_t = 14.0
        spawn_box_line(actor_sub, cube_mesh, m_line, f"Goal_PostN_{tag}", (gx, 366, 122), (post_t, post_t, 244))
        spawn_box_line(actor_sub, cube_mesh, m_line, f"Goal_PostS_{tag}", (gx, -366, 122), (post_t, post_t, 244))
        spawn_box_line(actor_sub, cube_mesh, m_line, f"Goal_Crossbar_{tag}", (gx, 0, 244), (post_t, 732 + post_t, post_t))
        spawn_box_line(actor_sub, cube_mesh, m_line, f"Goal_BackN_{tag}", (gx + sign * 180, 366, 122), (10, 10, 244))
        spawn_box_line(actor_sub, cube_mesh, m_line, f"Goal_BackS_{tag}", (gx + sign * 180, -366, 122), (10, 10, 244))
        spawn_box_line(actor_sub, cube_mesh, m_line, f"Goal_BackTop_{tag}", (gx + sign * 180, 0, 244), (10, 732, 10))
        spawn_box_line(actor_sub, cube_mesh, m_line, f"Goal_SideTopN_{tag}", (gx + sign * 90, 366, 244), (180, 10, 10))
        spawn_box_line(actor_sub, cube_mesh, m_line, f"Goal_SideTopS_{tag}", (gx + sign * 90, -366, 244), (180, 10, 10))

    r_cc = 915.0
    segs = 48
    seg_len = 2.0 * math.pi * r_cc / segs + 8.0
    for si in range(segs):
        ang = (2.0 * math.pi * si) / segs
        cx = r_cc * math.cos(ang)
        cy = r_cc * math.sin(ang)
        act = actor_sub.spawn_actor_from_class(
            unreal.StaticMeshActor,
            unreal.Vector(cx, cy, lz),
            unreal.Rotator(0.0, 0.0, math.degrees(ang)),
        )
        act.set_actor_label(f"Line_CenterCircle_{si:02d}")
        act.static_mesh_component.set_static_mesh(cube_mesh)
        act.static_mesh_component.set_material(0, m_line)
        act.static_mesh_component.set_cast_shadow(False)
        act.set_actor_scale3d(unreal.Vector(lw / 100.0, seg_len / 100.0, lh / 100.0))

    # Non-Lumen floodlight lighting + dynamic player shadows
    sun = actor_sub.spawn_actor_from_class(unreal.DirectionalLight, unreal.Vector(0, 0, 3000), unreal.Rotator(0, -38, 35))
    sun.set_actor_label("Light_StadiumKey")
    sc = sun.light_component
    sc.set_editor_property("intensity", 6.5)
    sc.set_editor_property("light_color", unreal.Color(255, 246, 235, 255))
    sc.set_editor_property("cast_shadows", True)
    sc.set_editor_property("dynamic_shadow_distance_movable_light", 18000.0)
    sc.set_editor_property("dynamic_shadow_cascades", 4)

    sky = actor_sub.spawn_actor_from_class(unreal.SkyLight, unreal.Vector(0, 0, 2000), unreal.Rotator(0, 0, 0))
    sky.set_actor_label("Light_StadiumSkyFill")
    sky.light_component.set_editor_property("intensity", 0.35)
    sky.light_component.set_editor_property("light_color", unreal.Color(185, 210, 255, 255))

    atmo = actor_sub.spawn_actor_from_class(unreal.SkyAtmosphere, unreal.Vector(0, 0, 0), unreal.Rotator(0, 0, 0))
    atmo.set_actor_label("Env_SkyAtmosphere")

    fog = actor_sub.spawn_actor_from_class(unreal.ExponentialHeightFog, unreal.Vector(0, 0, 0), unreal.Rotator(0, 0, 0))
    fog.set_actor_label("Env_HeightFog")
    fog.component.set_editor_property("fog_density", 0.00025)

    for idx, (fx, fy) in enumerate(((-5800, -3800), (5800, -3800), (-5800, 3800), (5800, 3800))):
        fl = actor_sub.spawn_actor_from_class(unreal.PointLight, unreal.Vector(fx, fy, 3200), unreal.Rotator(0, 0, 0))
        fl.set_actor_label(f"Light_FloodTower_{idx}")
        flc = fl.light_component
        flc.set_editor_property("intensity", 3500.0)
        flc.set_editor_property("attenuation_radius", 14000.0)
        flc.set_editor_property("cast_shadows", False)
        flc.set_editor_property("light_color", unreal.Color(245, 248, 255, 255))

    ppv = actor_sub.spawn_actor_from_class(unreal.PostProcessVolume, unreal.Vector(0, 0, 500), unreal.Rotator(0, 0, 0))
    ppv.set_actor_label("PostProcess_BroadcastTV")
    ppv.set_editor_property("unbound", True)
    settings = ppv.get_editor_property("settings")
    settings.set_editor_property("override_auto_exposure_method", True)
    settings.set_editor_property("auto_exposure_method", unreal.AutoExposureMethod.AEM_HISTOGRAM)
    settings.set_editor_property("override_auto_exposure_min_brightness", True)
    settings.set_editor_property("auto_exposure_min_brightness", 1.0)
    settings.set_editor_property("override_auto_exposure_max_brightness", True)
    settings.set_editor_property("auto_exposure_max_brightness", 1.0)
    settings.set_editor_property("override_auto_exposure_bias", True)
    settings.set_editor_property("auto_exposure_bias", -1.1)
    settings.set_editor_property("override_bloom_intensity", True)
    settings.set_editor_property("bloom_intensity", 0.16)
    settings.set_editor_property("override_vignette_intensity", True)
    settings.set_editor_property("vignette_intensity", 0.20)
    settings.set_editor_property("override_color_saturation", True)
    settings.set_editor_property("color_saturation", unreal.Vector4(1.06, 1.06, 1.06, 1.0))
    settings.set_editor_property("override_color_contrast", True)
    settings.set_editor_property("color_contrast", unreal.Vector4(1.06, 1.06, 1.06, 1.0))
    ppv.set_editor_property("settings", settings)


def main() -> None:
    clip1_meta = BAKED_DIR / "clip_20261128_010945.baked30.json"
    clip2_meta = BAKED_DIR / "clip_20261128_012703.baked30.json"
    c1 = read_baked_clip(clip1_meta)
    c2 = read_baked_clip(clip2_meta)

    mesh = unreal.EditorAssetLibrary.load_asset(MANNY_MESH_PATH)
    skel = unreal.EditorAssetLibrary.load_asset(MANNY_SKEL_PATH)
    sphere_mesh = unreal.EditorAssetLibrary.load_asset("/Engine/BasicShapes/Sphere")
    if mesh is None or skel is None:
        raise RuntimeError("Failed to load SKM_Manny_Simple or SK_Mannequin")

    mats, make_mi = build_materials()
    hk = c1["meta"]["home_kit"]
    ak = c1["meta"]["away_kit"]
    kit_mats = {
        (0, False): (make_mi("MI_Kit_HomeOut_Shorts", hk["Outfield"]["ShortsBg"], 0.68), make_mi("MI_Kit_HomeOut_Shirt", hk["Outfield"]["ShirtBg"], 0.62)),
        (0, True):  (make_mi("MI_Kit_HomeGK_Shorts",  hk["Goalkeeper"]["ShortsBg"], 0.68), make_mi("MI_Kit_HomeGK_Shirt",  hk["Goalkeeper"]["ShirtBg"], 0.62)),
        (1, False): (make_mi("MI_Kit_AwayOut_Shorts", ak["Outfield"]["ShortsBg"], 0.68), make_mi("MI_Kit_AwayOut_Shirt", ak["Outfield"]["ShirtBg"], 0.62)),
        (1, True):  (make_mi("MI_Kit_AwayGK_Shorts",  ak["Goalkeeper"]["ShortsBg"], 0.68), make_mi("MI_Kit_AwayGK_Shirt",  ak["Goalkeeper"]["ShirtBg"], 0.62)),
    }

    unreal.log("Baking 44 UAnimSequence assets (22 players x 2 clips)...")
    anims1 = bake_anim_sequences(c1, skel)
    anims2 = bake_anim_sequences(c2, skel)

    level_sub = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    if not level_sub.new_level(MAP_PATH):
        raise RuntimeError(f"Failed to create level {MAP_PATH}")

    build_pitch_and_lighting(actor_sub, mats)

    # Spawn 22 mannequins matching clip 1 entities (clip 2 substitutes reuse slot indices 0..21)
    player_actors: list[unreal.SkeletalMeshActor] = []
    for ei, ent in enumerate(c1["meta"]["entities"]):
        act = actor_sub.spawn_actor_from_class(unreal.SkeletalMeshActor, unreal.Vector(0, 0, 0), unreal.Rotator(0, 0, 0))
        tag = "GK" if ent["is_goalkeeper"] else "OF"
        act.set_actor_label(f"Player_{ei:02d}_T{ent['team_index']}_{tag}_{ent['shirt_number']}")
        smc = act.skeletal_mesh_component
        smc.set_skeletal_mesh_asset(mesh)
        # SKM_Manny faces +Y_E in mesh space; Yaw=-90 aligns mesh +Y_E with Actor +X_E forward
        smc.set_relative_rotation(unreal.Rotator(0.0, 0.0, -90.0), False, False)
        smc.set_relative_scale3d(unreal.Vector(1.0, 1.0, 1.0))
        sc = float(ent["ue_scale"])
        act.set_actor_scale3d(unreal.Vector(sc, sc, sc))
        shorts_mi, shirt_mi = kit_mats[(int(ent["team_index"]), bool(ent["is_goalkeeper"]))]
        smc.set_material(0, shorts_mi)
        smc.set_material(1, shirt_mi)
        smc.set_cast_shadow(True)
        player_actors.append(act)

    ball_actor = actor_sub.spawn_actor_from_class(unreal.StaticMeshActor, unreal.Vector(0, 0, 11), unreal.Rotator(0, 0, 0))
    ball_actor.set_actor_label("MatchBall")
    ball_actor.static_mesh_component.set_static_mesh(sphere_mesh)
    ball_actor.static_mesh_component.set_material(0, mats["ball"])
    ball_actor.set_actor_scale3d(unreal.Vector(0.22, 0.22, 0.22))  # 22 cm diameter FIFA ball

    cam_actor = actor_sub.spawn_actor_from_class(unreal.CineCameraActor, unreal.Vector(0, -4700, 2150), unreal.Rotator(0, -23, 90))
    cam_actor.set_actor_label("BroadcastCamera")
    cam_comp = cam_actor.get_cine_camera_component()
    fb = cam_comp.get_editor_property("filmback")
    fb.set_editor_property("sensor_width", 36.0)
    fb.set_editor_property("sensor_height", 20.25)
    cam_comp.set_editor_property("filmback", fb)
    cam_comp.set_editor_property("current_focal_length", 48.0)

    unreal.log("Building LevelSequences...")
    ls1 = build_level_sequence("LS_Clip_010945_OpenPlay", c1, anims1, player_actors, ball_actor, cam_actor)
    ls2 = build_level_sequence("LS_Clip_012703_ShotAndSave", c2, anims2, player_actors, ball_actor, cam_actor)

    # Primary auto-playing LevelSequenceActor for Gate 2 evaluation
    lsa1 = actor_sub.spawn_actor_from_class(unreal.LevelSequenceActor, unreal.Vector(0, 0, 0), unreal.Rotator(0, 0, 0))
    lsa1.set_actor_label("SeqPlayer_OpenPlay_Auto")
    lsa1.set_sequence(ls1)
    pb1 = lsa1.get_editor_property("playback_settings")
    pb1.set_editor_property("auto_play", True)
    pb1.set_editor_property("loop_count", unreal.MovieSceneSequenceLoopCount(value=-1))
    lsa1.set_editor_property("playback_settings", pb1)

    lsa2 = actor_sub.spawn_actor_from_class(unreal.LevelSequenceActor, unreal.Vector(0, 0, 0), unreal.Rotator(0, 0, 0))
    lsa2.set_actor_label("SeqPlayer_ShotAndSave_Manual")
    lsa2.set_sequence(ls2)
    pb2 = lsa2.get_editor_property("playback_settings")
    pb2.set_editor_property("auto_play", False)
    pb2.set_editor_property("loop_count", unreal.MovieSceneSequenceLoopCount(value=-1))
    lsa2.set_editor_property("playback_settings", pb2)

    level_sub.save_current_level()
    unreal.EditorAssetLibrary.save_directory("/Game/Gate2")
    unreal.log("Gate 2 Stage 2B scene build COMPLETE!")


if __name__ == "__main__":
    main()
