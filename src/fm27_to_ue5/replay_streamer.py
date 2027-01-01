"""Offline clip-to-shared-memory streamer emulating the FM27 Stage 3A BepInEx writer."""

from __future__ import annotations

import argparse
import ctypes
import mmap
import os
from pathlib import Path
import random
import sys
import time
from types import SimpleNamespace
from typing import Optional, Tuple
import numpy as np

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from fm27_to_ue5.converter import read_fm27_clip  # noqa: E402
from fm27_to_ue5.live_bridge_schema import (  # noqa: E402
    BONE_COUNT,
    BONE_INDICES_35,
    DEFAULT_MAP_NAME,
    HEADER_BYTES,
    MAGIC_U64,
    MAX_ENTITIES,
    META_BYTES,
    META_OFFSET,
    RING_OFFSET,
    RING_SLOT_COUNT,
    SCHEMA_VERSION,
    SLOT_BYTES,
    TOTAL_BYTES,
    FrameSlot,
    GlobalHeader,
    LiveEntityAppearanceFlags,
    LiveEntityDescFlags,
    LiveEntityFrameFlags,
    LiveEntityKindCode,
    LiveFrameFlags,
    LiveStreamFlags,
    MatchMetaBlock,
)


# Clips recorded before BodyType was streamed carry no body type and no weight. Spread the entities over the lean to
# muscular builds of a professional squad; the old (i % 5) + 1 gave every fifth player the heaviest body.
DEFAULT_PRO_BODY_TYPES = (3, 2, 3, 4, 3, 1, 3, 2, 4, 3, 3)


def _kind_to_code(kind: str) -> int:
    mapping = {
        "Player": LiveEntityKindCode.PLAYER,
        "Referee": LiveEntityKindCode.REFEREE,
        "AssistantReferee": LiveEntityKindCode.ASSISTANT_REFEREE,
        "Manager": LiveEntityKindCode.MANAGER,
    }
    return int(mapping.get(kind, LiveEntityKindCode.OTHER))


def _write_kit(dst, kit_dict: Optional[dict]) -> None:
    if not kit_dict:
        return
    for dst_arr, key in (
        (dst.shirt_bg, "ShirtBg"),
        (dst.shirt_fg, "ShirtFg"),
        (dst.shirt_number, "ShirtNumber"),
        (dst.shorts_bg, "ShortsBg"),
        (dst.socks_bg, "SocksBg"),
    ):
        vals = kit_dict.get(key, [0.0, 0.0, 0.0, 1.0])
        for i in range(4):
            dst_arr[i] = float(vals[i])


def _look_rotation_unity_xyzw(cam_pos: np.ndarray, look_pt: np.ndarray) -> Tuple[float, float, float, float]:
    fwd = look_pt - cam_pos
    fwd /= max(1e-6, float(np.linalg.norm(fwd)))
    up = np.array([0.0, 1.0, 0.0], dtype=np.float64)
    right = np.cross(up, fwd)
    right /= max(1e-6, float(np.linalg.norm(right)))
    true_up = np.cross(fwd, right)
    # 3x3 rotation matrix columns = [right, true_up, fwd] -> quaternion xyzw
    m00, m01, m02 = right[0], true_up[0], fwd[0]
    m10, m11, m12 = right[1], true_up[1], fwd[1]
    m20, m21, m22 = right[2], true_up[2], fwd[2]
    tr = m00 + m11 + m22
    if tr > 0.0:
        s = np.sqrt(tr + 1.0) * 2.0
        w = 0.25 * s
        x = (m21 - m12) / s
        y = (m02 - m20) / s
        z = (m10 - m01) / s
    elif m00 > m11 and m00 > m22:
        s = np.sqrt(1.0 + m00 - m11 - m22) * 2.0
        w = (m21 - m12) / s
        x = 0.25 * s
        y = (m01 + m10) / s
        z = (m02 + m20) / s
    elif m11 > m22:
        s = np.sqrt(1.0 + m11 - m00 - m22) * 2.0
        w = (m02 - m20) / s
        x = (m01 + m10) / s
        y = 0.25 * s
        z = (m12 + m21) / s
    else:
        s = np.sqrt(1.0 + m22 - m00 - m11) * 2.0
        w = (m10 - m01) / s
        x = (m02 + m20) / s
        y = (m12 + m21) / s
        z = 0.25 * s
    q = np.array([x, y, z, w], dtype=np.float64)
    q /= max(1e-8, float(np.linalg.norm(q)))
    return float(q[0]), float(q[1]), float(q[2]), float(q[3])


def _parse_precip_type(name: str | None, intensity: float) -> int:
    """Map FM27 weather precipitation enum string onto LivePrecipitationType."""
    s = (name or "").strip().lower()
    if not s or "none" in s or "clear" in s:
        return 0
    if "snow" in s or "sleet" in s or "hail" in s:
        return 4
    if "heavy" in s or "storm" in s:
        return 3
    if "shower" in s or "drizzle" in s:
        return 1 if intensity < 0.7 else 2
    if "rain" in s:
        return 3 if intensity >= 0.8 else 2
    return 0


# Hair for replays: the clips hold none. Numbers are places in FM27's own list for players the game made up (see
# FM27HairStyles.h), grouped by the skin tones they suit and repeated by how common they are.
_HAIR_LIGHT = ((1, 2), (1, 4), (1, 8), (1, 9), (1, 10), (1, 11), (1, 12), (1, 13), (1, 2), (1, 6), (1, 11), (1, 9), (2, 15), (2, 16), (3, 24), (3, 21))
_HAIR_DARK = ((1, 1), (1, 3), (1, 5), (1, 6), (1, 7), (1, 1), (1, 6), (1, 5), (1, 7), (1, 6), (2, 14), (2, 17), (2, 18), (2, 20), (3, 25), (3, 22))
_HAIR_WOMEN = ((3, 15), (3, 17), (3, 19), (3, 23), (2, 4), (2, 7), (3, 26), (2, 12), (1, 2), (3, 21), (2, 5), (3, 15))
_FACIAL = ((0, 0), (0, 0), (0, 0), (1, 1), (1, 2), (1, 3), (1, 2), (1, 1), (3, 5), (3, 9), (3, 5), (3, 7), (2, 4), (1, 3), (0, 0), (2, 6))
_COLOURS_LIGHT = ((46, 32, 24), (95, 62, 32), (70, 46, 30), (178, 138, 72), (34, 26, 22), (120, 84, 48), (150, 74, 34))
_COLOURS_DARK = ((18, 16, 16), (28, 20, 15), (22, 18, 17))


def made_up_hair(unique_id: int, slot: int, skin_tone: int, is_male: bool) -> dict[str, object]:
    """Stable hair, beard and hair colour for one person of a clip."""
    number = unique_id if unique_id > 0 else 7919 * (slot + 1)  # assistants all have -1
    seed = ((number * 2654435761 + slot * 97) & 0xFFFFFFFF) >> 8
    dark = skin_tone >= 12
    styles = (_HAIR_DARK if dark else _HAIR_LIGHT) if is_male else _HAIR_WOMEN
    length, index = styles[seed % len(styles)]
    facial = _FACIAL[(seed >> 5) % len(_FACIAL)] if is_male else (0, 0)
    colours = _COLOURS_DARK if skin_tone >= 8 else _COLOURS_LIGHT
    return {"HairLength": length, "HairIndex": index, "FacialHairLength": facial[0], "FacialHairIndex": facial[1],
            "HairColorRgb": colours[(seed >> 10) % len(colours)]}


def build_meta_block(
    clip,
    match_generation: int = 1,
    meta_seq: int = 2,
    override_unique_ids: dict[int, int] | None = None,
    female_slots: set[int] | None = None,
    body_type_overrides: dict[int, int] | None = None,
    weather_override: str = "auto",
    wetness_override: float | None = None,
    fog_override: float | None = None,
    wind_override: float | None = None,
    time_of_day_override: float | None = None,
    climate_override: tuple[float, float, float, int] | None = None,
    home_kit_override: tuple[int, int] | None = None,
    away_kit_override: tuple[int, int] | None = None,
    stadium_id: int = 0,
    pitch_pattern: int = -1,
    look_overrides: dict[int, dict[str, object]] | None = None,
) -> MatchMetaBlock:
    meta_dict = clip.meta
    pitch = meta_dict.get("Pitch", {})
    weather = meta_dict.get("Weather", {})
    mb = MatchMetaBlock()
    mb.meta_seq = meta_seq
    mb.match_generation = match_generation
    entities = meta_dict.get("Entities", [])[:MAX_ENTITIES]
    mb.entity_descriptor_count = len(entities)
    mb.pitch_length = float(pitch.get("Length", 105.0))
    mb.pitch_width = float(pitch.get("Width", 68.0))
    mb.wetness_strength = float(pitch.get("WetnessStrength", 0.0))
    mb.fog_density = float(weather.get("FogDensity", 0.0))
    mb.wind_strength = float(weather.get("WindStrength", 0.0))
    mb.time_of_day = float(weather.get("TimeOfDay", 15.0))
    mb.weather_day = int(weather.get("Day", 1))
    mb.pitch_pattern = int(pitch.get("PitchPattern", 0))
    clip_intens = max(0.0, min(1.0, float(weather.get("PrecipitationIntensity", 0.0))))
    mb.precipitation_type = _parse_precip_type(weather.get("Precipitation"), clip_intens)
    mb.precipitation_intensity = clip_intens

    w_mode = (weather_override or "auto").strip().lower()
    if w_mode == "clear":
        mb.wetness_strength = 0.0
        mb.fog_density = 0.0
        mb.precipitation_type = 0
        mb.precipitation_intensity = 0.0
    elif w_mode == "overcast":
        mb.wetness_strength = 0.15
        mb.fog_density = max(mb.fog_density, 0.35)
        mb.precipitation_type = 0
        mb.precipitation_intensity = 0.0
    elif w_mode == "rain":
        mb.wetness_strength = max(mb.wetness_strength, 0.65)
        mb.fog_density = max(mb.fog_density, 0.45)
        mb.precipitation_type = 2
        mb.precipitation_intensity = 0.65
    elif w_mode == "heavy_rain":
        mb.wetness_strength = 1.0
        mb.fog_density = max(mb.fog_density, 0.70)
        mb.precipitation_type = 3
        mb.precipitation_intensity = 1.0
    elif w_mode == "snow":
        mb.wetness_strength = 0.35
        mb.fog_density = max(mb.fog_density, 0.55)
        mb.precipitation_type = 4
        mb.precipitation_intensity = 0.85

    if wetness_override is not None:
        mb.wetness_strength = max(0.0, min(1.0, float(wetness_override)))
    if fog_override is not None:
        mb.fog_density = max(0.0, min(1.0, float(fog_override)))
    if wind_override is not None:
        mb.wind_strength = max(0.0, float(wind_override))
    if time_of_day_override is not None:
        mb.time_of_day = float(time_of_day_override)
    if pitch.get("ConditionRating") is not None:
        mb.pitch_rating_valid = 1
        mb.pitch_condition_rating = float(pitch["ConditionRating"])
    # Temperature and place of the ground, for how much players sweat. Clips made before 20 Dec 2026 hold neither.
    climate = climate_override or (weather.get("TemperatureC"), weather.get("Latitude"), weather.get("Longitude"), mb.weather_day)
    if None not in climate:
        mb.climate_valid = 1
        mb.temperature_c, mb.stadium_latitude, mb.stadium_longitude = (float(v) for v in climate[:3])
        mb.weather_day = int(climate[3])

    home_kit = meta_dict.get("HomeKit") or {}
    away_kit = meta_dict.get("AwayKit") or {}
    if home_kit_override:
        home_kit = {**home_kit, "TeamId": home_kit_override[0], "KitType": home_kit_override[1]}
    if away_kit_override:
        away_kit = {**away_kit, "TeamId": away_kit_override[0], "KitType": away_kit_override[1]}
    if stadium_id > 0:
        mb.stadium_id = stadium_id
    if pitch_pattern >= 0:
        mb.pitch_pattern = pitch_pattern
    mb.home_team_id = int(home_kit.get("TeamId", 0))
    mb.away_team_id = int(away_kit.get("TeamId", 0))
    mb.home_outfield_kit_type = int(home_kit.get("KitType", 0))
    mb.home_goalkeeper_kit_type = int(home_kit.get("KitType", 0))
    mb.away_outfield_kit_type = int(away_kit.get("KitType", 0))
    mb.away_goalkeeper_kit_type = int(away_kit.get("KitType", 0))
    _write_kit(mb.home_outfield, home_kit.get("Outfield"))
    _write_kit(mb.home_goalkeeper, home_kit.get("Goalkeeper"))
    _write_kit(mb.away_outfield, away_kit.get("Outfield"))
    _write_kit(mb.away_goalkeeper, away_kit.get("Goalkeeper"))

    for i, b_idx in enumerate(BONE_INDICES_35):
        mb.bone_indices[i] = b_idx

    height_scales = meta_dict.get("HeightScales", [])
    for i, ent in enumerate(entities):
        desc = mb.entities[i]
        desc.entity_index = int(ent.get("Index", i))
        uid = int(ent.get("UniqueId", 0))
        if override_unique_ids and i in override_unique_ids:
            uid = int(override_unique_ids[i])
        desc.unique_id = uid
        desc.team_index = int(ent.get("TeamIndex", -1))
        desc.shirt_number = int(ent.get("ShirtNumber", 0))
        kind_code = _kind_to_code(ent.get("Kind", "Other"))
        desc.kind = kind_code
        is_male = bool(ent.get("IsMale", True))
        if female_slots and i in female_slots:
            is_male = False
        if look_overrides and i in look_overrides:
            ent = {**ent, **look_overrides[i]}
        flags = 0
        if ent.get("IsGoalkeeper"):
            flags |= LiveEntityDescFlags.IS_GOALKEEPER
        if is_male:
            flags |= LiveEntityDescFlags.IS_MALE
        if kind_code != LiveEntityKindCode.MANAGER and int(clip.active_bone_counts[i]) >= 86:
            flags |= LiveEntityDescFlags.IS_HUMANOID_86
        desc.flags = flags
        desc.height_metres = float(ent.get("HeightMetres", 1.8 if is_male else 1.68))
        desc.height_scale = float(height_scales[i]) if i < len(height_scales) else 1.0
        desc.weight_kilograms = float(ent.get("WeightKilograms", 75.0))
        name_bytes = str(ent.get("ShirtName", "")).encode("utf-8")[:39]
        for j, bval in enumerate(name_bytes):
            desc.shirt_name_utf8[j] = bval

        app = mb.entity_appearances[i]
        app.skin_tone = 255
        app.skin_tone_index = -1
        app.ethnicity = 255
        app.body_type = 0
        app.gender_index = 0 if is_male else 1
        app.age = -1
        app.hair_length = 255
        app.hair_index = -1
        app.facial_hair_length = 255
        app.facial_hair_index = -1
        app.face_detail_index = -1
        if kind_code in (
            LiveEntityKindCode.PLAYER,
            LiveEntityKindCode.REFEREE,
            LiveEntityKindCode.ASSISTANT_REFEREE,
        ):
            explicit_skin = ent.get("SkinTone")
            skin_tone = int(explicit_skin) if explicit_skin is not None else ((abs(desc.unique_id) + i * 3) % 20)
            skin_tone = max(0, min(19, skin_tone))
            app.appearance_flags = int(LiveEntityAppearanceFlags.HAS_APPEARANCE_DATA | LiveEntityAppearanceFlags.IS_REGENERATED)
            app.skin_tone = skin_tone
            app.skin_tone_index = skin_tone
            app.ethnicity = int(ent.get("Ethnicity", skin_tone % 11))
            explicit_bt = ent.get("BodyType")
            if explicit_bt is not None and int(explicit_bt) > 0:
                app.body_type = max(1, min(5, int(explicit_bt)))
            elif desc.height_metres > 1.2 and desc.weight_kilograms > 40.0:
                bmi = desc.weight_kilograms / (desc.height_metres * desc.height_metres)
                if bmi < 20.4:
                    app.body_type = 1
                elif bmi < 21.8:
                    app.body_type = 2
                elif bmi < 23.3:
                    app.body_type = 3
                elif bmi < 24.5:
                    app.body_type = 4
                else:
                    app.body_type = 5
            else:
                app.body_type = DEFAULT_PRO_BODY_TYPES[i % len(DEFAULT_PRO_BODY_TYPES)]
            if body_type_overrides and i in body_type_overrides:
                app.body_type = max(1, min(5, int(body_type_overrides[i])))
            app.age = int(ent.get("Age", 24))
            hair = {**made_up_hair(desc.unique_id, i, skin_tone, is_male), **ent}
            app.hair_length = int(hair["HairLength"])
            app.hair_index = int(hair["HairIndex"])
            for j, value in enumerate(hair["HairColorRgb"]):
                app.hair_color_rgb[j] = int(value)
            app.facial_hair_length = int(hair["FacialHairLength"])
            app.facial_hair_index = int(hair["FacialHairIndex"])
    return mb


def next_frame_index(idx: int, frame_total: int, hold_idx: int = -1) -> Tuple[int, bool]:
    """Return (next_idx, wrapped). hold_idx >= 0 pins the output to that frame forever."""
    if hold_idx >= 0:
        return hold_idx, False
    nxt = idx + 1
    if nxt >= frame_total:
        return 0, True
    return nxt, False


def advance_ball(clip, seconds: float, times) -> None:
    """Replace clip.ball_pos and clip.ball_rot with the ball at time t + seconds for every frame t in `times`.

    `times` is the per-frame clip time axis the renderer interpolates on (render_footage.clip_timeline, which
    collapses cuts to zero length), not raw match_times. Positions are lerped and quaternions nlerped (xyzw, shortest
    arc) between the two frames around the target time. Targets past either end hold the first or last value.
    Frame count and all other clip arrays are unchanged.
    """
    tp = np.asarray(times, dtype=np.float64)
    n = int(tp.shape[0])
    if n == 0:
        return
    if clip.ball_pos.shape[0] != n or clip.ball_rot.shape[0] != n:
        raise ValueError(f"times has {n} entries but the clip has {clip.ball_pos.shape[0]} ball frames")
    if np.any(np.diff(tp) < 0.0):
        raise ValueError("times must be non-decreasing")

    target = np.clip(tp + float(seconds), tp[0], tp[-1])
    if n == 1:
        j = np.zeros(n, dtype=np.int64)
        alpha = np.zeros(n, dtype=np.float64)
    else:
        j = np.clip(np.searchsorted(tp, target, side="right") - 1, 0, n - 2)
        span = tp[j + 1] - tp[j]
        safe = np.where(span > 1e-9, span, 1.0)
        alpha = np.where(span > 1e-9, (target - tp[j]) / safe, 0.0)
        alpha = np.clip(alpha, 0.0, 1.0)
    j1 = np.minimum(j + 1, n - 1)

    pos = clip.ball_pos.astype(np.float64)
    a = alpha[:, None]
    new_pos = pos[j] * (1.0 - a) + pos[j1] * a

    rot = clip.ball_rot.astype(np.float64)
    q0 = rot[j]
    q1 = rot[j1]
    flip = np.sum(q0 * q1, axis=1) < 0.0
    q1 = np.where(flip[:, None], -q1, q1)
    q = q0 * (1.0 - a) + q1 * a
    qn = np.linalg.norm(q, axis=1, keepdims=True)
    q = np.where(qn > 1e-12, q / np.where(qn > 1e-12, qn, 1.0), rot[j])

    clip.ball_pos = new_pos.astype(clip.ball_pos.dtype)
    clip.ball_rot = q.astype(clip.ball_rot.dtype)


# Plays a clip as if it were later in the match, to test what builds up over time (sweat). render_footage.py gets it too.
CLOCK_ADD_MINUTES = int(os.environ.get("FM27_CLOCK_ADD_MINUTES", "0"))


# Recordings made before 18 Dec 2026 hold the playback ball, which is this much behind the drawn one (measured on five clips).
LEGACY_BALL_DELAY_S = 0.245
LONGEST_STEP_S = 0.12


def recorded_steps(match_times) -> np.ndarray:
    """Seconds from every data frame to the next one, as recorded. A cut takes as long as an ordinary step, so does the last frame."""
    steps = np.diff(np.asarray(match_times, dtype=np.float64))
    good = (steps > 0.0) & (steps < LONGEST_STEP_S)
    ordinary = float(np.median(steps[good])) if good.any() else 0.05
    return np.append(np.where(good, steps, ordinary), ordinary)


def draw_ball_on_time(clip) -> bool:
    """Moves the late ball of an old recording forward. Recordings that name their ball source are right already."""
    if clip.meta.get("BallSource") or clip.meta.get("BallCentre") is True:
        return False
    steps = np.diff(np.asarray(clip.match_times, dtype=np.float64))
    steps = np.where((steps <= 0.0) | (steps >= LONGEST_STEP_S), 0.0, steps)  # nothing is shifted across a cut
    advance_ball(clip, LEGACY_BALL_DELAY_S, np.concatenate([[0.0], np.cumsum(steps)]))
    return True


class BlendedFrames:
    """A recording at any moment instead of every 0.05 s. FM27 sends every picture it draws, about 60 a second; the recorder kept 21 of them."""

    def __init__(self, clip) -> None:
        self.clip = clip
        steps = recorded_steps(clip.match_times)
        self.starts = np.concatenate([[0.0], np.cumsum(steps[:-1])])
        self.length = float(steps.sum())
        times = np.asarray(clip.match_times, dtype=np.float64)
        self.cut_after = np.append((np.diff(times) <= 0.0) | (np.diff(times) >= LONGEST_STEP_S), True)
        self._last = None

    def at(self, seconds: float) -> SimpleNamespace:
        """A clip of two frames: the one asked for the last time and the moment `seconds` into the play. Give it to build_frame_slot as frame 1."""
        c = self.clip
        i = int(np.clip(np.searchsorted(self.starts, seconds, side="right") - 1, 0, len(self.starts) - 1))
        a = 0.0
        if not self.cut_after[i]:
            a = float(np.clip((seconds - self.starts[i]) / (self.starts[i + 1] - self.starts[i]), 0.0, 1.0))
        j = i + 1 if a > 0.0 else i
        world = _blend(c.world_transforms[i], c.world_transforms[j], a)
        world[..., 3:7] = _blend_rotations(c.world_transforms[i][..., 3:7], c.world_transforms[j][..., 3:7], a)
        bones = _blend(c.bone_transforms[i], c.bone_transforms[j], a)
        bones[:, 1] = _blend_rotations(c.bone_transforms[i][:, 1], c.bone_transforms[j][:, 1], a)
        frame = dict(
            match_times=np.float64(c.match_times[i]) * (1.0 - a) + np.float64(c.match_times[j]) * a,
            ball_pos=_blend(c.ball_pos[i], c.ball_pos[j], a), ball_rot=_blend_rotations(c.ball_rot[i], c.ball_rot[j], a),
            world_transforms=world, bone_transforms=bones,
            **{k: getattr(c, k)[i] for k in ("time_slices", "clock_minutes", "clock_seconds", "home_goals", "away_goals")})
        last, self._last = self._last or frame, frame
        return SimpleNamespace(meta=c.meta, active_bone_counts=c.active_bone_counts, **{k: [last[k], frame[k]] if k not in ("world_transforms", "bone_transforms") else _Newest(frame[k]) for k in frame})


class _Newest:
    """Stands for an array of frames of which only the newest is read."""

    def __init__(self, frame: np.ndarray) -> None:
        self.frame = frame

    def __getitem__(self, key):
        return self.frame[key[1:]]


def _blend(x, y, a: float) -> np.ndarray:
    return np.asarray(x, dtype=np.float32) * np.float32(1.0 - a) + np.asarray(y, dtype=np.float32) * np.float32(a)


def _blend_rotations(x, y, a: float) -> np.ndarray:
    x = np.asarray(x, dtype=np.float32)
    y = np.asarray(y, dtype=np.float32)
    y = np.where(np.sum(x * y, axis=-1, keepdims=True) < 0.0, -y, y)
    q = x * np.float32(1.0 - a) + y * np.float32(a)
    n = np.linalg.norm(q, axis=-1, keepdims=True)
    return np.where(n > 1e-6, q / np.maximum(n, 1e-6), x)


def build_frame_slot(
    clip, frame_idx: int, frame_seq: int, match_generation: int = 1, zero_velocity: bool = False
) -> FrameSlot:
    slot = FrameSlot()
    slot.slot_seq = 2 * frame_seq
    slot.frame_seq = frame_seq
    slot.timestamp_us = int(time.perf_counter() * 1_000_000)
    slot.match_generation = match_generation
    slot.match_time = float(clip.match_times[frame_idx])
    slot.time_slice = int(clip.time_slices[frame_idx])
    slot.clock_minutes = int(clip.clock_minutes[frame_idx]) + CLOCK_ADD_MINUTES
    slot.clock_seconds = int(clip.clock_seconds[frame_idx])
    slot.injury_time = 0
    slot.match_period = 6 if int(clip.clock_minutes[0]) + CLOCK_ADD_MINUTES < 45 else 7  # first or second half by the clip's first frame, recordings don't say
    slot.match_state_flags = 1
    slot.playback_mode = 3
    slot.playback_speed = 1.0
    slot.home_goals = int(clip.home_goals[frame_idx])
    slot.away_goals = int(clip.away_goals[frame_idx])

    bpos = clip.ball_pos[frame_idx]
    brot = clip.ball_rot[frame_idx]
    # Legacy clips record the playback ball at bottom-of-ball (Gate 1 GetBallWorldTransform(1.0f), grass=0); live FM27
    # Ball.transform is the sphere centre, so those get +0.11 m. Clips with "BallCentre": true already store the centre.
    ball_lift = 0.0 if clip.meta.get("BallCentre") is True else 0.11
    slot.ball.pos[0] = float(bpos[0])
    slot.ball.pos[1] = float(bpos[1]) + ball_lift
    slot.ball.pos[2] = float(bpos[2])
    for i in range(4):
        slot.ball.rot[i] = float(brot[i])

    flags = int(LiveFrameFlags.BALL_VALID | LiveFrameFlags.CAMERA_VALID | LiveFrameFlags.CAMERA_FROM_CINEMACHINE)
    if zero_velocity:
        # Held frame: no motion, so the velocity stays zero and BALL_VEL_VALID is cleared.
        pass
    elif frame_idx > 0:
        dt = float(clip.match_times[frame_idx] - clip.match_times[frame_idx - 1])
        if 1e-4 < dt < 0.25:
            vel = (bpos - clip.ball_pos[frame_idx - 1]) / dt
            for i in range(3):
                slot.ball.vel[i] = float(vel[i])
            flags |= int(LiveFrameFlags.BALL_VEL_VALID)

    # Synthetic Unity-space broadcast camera matching Stage 2B framing.
    cam_pos = np.array(
        [
            float(np.clip(bpos[0] * 0.18, -5.0, 5.0)) - 47.0,
            21.5,
            float(np.clip(bpos[2] * 0.72, -29.0, 29.0)),
        ],
        dtype=np.float64,
    )
    look_pt = np.array(
        [
            float(np.clip(bpos[0] * 0.45, -16.0, 16.0)),
            1.1,
            float(np.clip(bpos[2] * 0.85, -36.0, 36.0)),
        ],
        dtype=np.float64,
    )
    qx, qy, qz, qw = _look_rotation_unity_xyzw(cam_pos, look_pt)
    for i in range(3):
        slot.camera.pos[i] = float(cam_pos[i])
    slot.camera.rot[0] = qx
    slot.camera.rot[1] = qy
    slot.camera.rot[2] = qz
    slot.camera.rot[3] = qw
    slot.camera.vert_fov_deg = 24.0
    slot.camera.near_clip = 0.3
    slot.camera.far_clip = 500.0
    slot.camera.aspect = 16.0 / 9.0

    pitch = clip.meta.get("Pitch", {})
    bound_x = float(pitch.get("Width", 68.0)) * 0.5 + 3.0
    bound_z = float(pitch.get("Length", 105.0)) * 0.5 + 3.0

    entities_meta = clip.meta.get("Entities", [])
    active_count = 0
    active_mask = 0
    on_pitch_mask = 0

    for e in range(min(MAX_ENTITIES, len(entities_meta))):
        kind_code = _kind_to_code(entities_meta[e].get("Kind", "Other"))
        is_player = kind_code == LiveEntityKindCode.PLAYER
        is_official = kind_code in (LiveEntityKindCode.REFEREE, LiveEntityKindCode.ASSISTANT_REFEREE)
        if not (is_player or is_official) or int(clip.active_bone_counts[e]) < 86:
            continue

        wt = clip.world_transforms[frame_idx, e]
        ef = slot.entities[e]
        for i in range(3):
            ef.root_pos[i] = float(wt[i])
        for i in range(4):
            ef.root_rot[i] = float(wt[3 + i])

        pos35 = clip.bone_transforms[frame_idx, e, 0, BONE_INDICES_35, :3].astype(np.float32).reshape(-1)
        rot35 = clip.bone_transforms[frame_idx, e, 1, BONE_INDICES_35, :4].astype(np.float32).reshape(-1)
        ctypes.memmove(ef.bone_pos, pos35.tobytes(), pos35.nbytes)
        ctypes.memmove(ef.bone_rot, rot35.tobytes(), rot35.nbytes)

        e_flags = int(LiveEntityFrameFlags.VALID)
        if is_player:
            e_flags |= int(LiveEntityFrameFlags.IS_PLAYER)
        if is_official:
            e_flags |= int(LiveEntityFrameFlags.IS_OFFICIAL)
        if abs(float(wt[0])) <= bound_x and abs(float(wt[2])) <= bound_z:
            e_flags |= int(LiveEntityFrameFlags.ON_PITCH)
            on_pitch_mask |= 1 << e

        ef.entity_flags = e_flags
        active_mask |= 1 << e
        active_count += 1

    slot.active_entity_count = active_count
    slot.frame_flags = flags
    slot.active_entity_mask = active_mask
    slot.on_pitch_entity_mask = on_pitch_mask
    return slot


def add_test_goal(slot: FrameSlot, elapsed_s: float, goal_at_s: float, side: str) -> None:
    """Pretend one side scored `goal_at_s` seconds into the stream. Neither recorded clip contains a goal."""
    if goal_at_s < 0.0 or elapsed_s < goal_at_s:
        return
    if side == "away":
        slot.away_goals += 1
    else:
        slot.home_goals += 1


def stream_clip(
    clip_base: Path,
    map_name: str = DEFAULT_MAP_NAME,
    fps: float = 60.0,
    duration_s: float = 10.0,
    loops: int = 0,
    override_unique_ids: dict[int, int] | None = None,
    female_slots: set[int] | None = None,
    body_type_overrides: dict[int, int] | None = None,
    weather_override: str = "auto",
    wetness_override: float | None = None,
    fog_override: float | None = None,
    wind_override: float | None = None,
    time_of_day_override: float | None = None,
    climate_override: tuple[float, float, float, int] | None = None,
    home_kit_override: tuple[int, int] | None = None,
    away_kit_override: tuple[int, int] | None = None,
    stadium_id: int = 0,
    pitch_pattern: int = -1,
    look_overrides: dict[int, dict[str, object]] | None = None,
    hold_frame: int = -1,
    goal_at_s: float = -1.0,
    goal_side: str = "home",
    game_rate: float = 0.0,
    game_late: float = 0.0,
) -> int:
    clip = read_fm27_clip(
        clip_base.with_suffix(".meta.json"),
        clip_base.with_suffix(".frames.bin"),
    )
    frame_total = int(clip.match_times.shape[0])
    if hold_frame != -1 and not (0 <= hold_frame < frame_total):
        raise SystemExit(
            f"error: --hold-frame {hold_frame} is out of range; the clip has {frame_total} frames "
            f"(valid 0..{frame_total - 1}, or -1 to disable)"
        )
    if draw_ball_on_time(clip):
        print(f"Ball moved forward by {LEGACY_BALL_DELAY_S} s, it is late in this recording")
    mm = mmap.mmap(-1, TOTAL_BYTES, tagname=map_name, access=mmap.ACCESS_WRITE)
    ctypes.windll.winmm.timeBeginPeriod(1)  # sleep() is up to 15 ms late without it, and the match would stutter
    try:
        mm[:] = b"\x00" * TOTAL_BYTES

        hdr = GlobalHeader()
        hdr.magic = MAGIC_U64
        hdr.version = SCHEMA_VERSION
        hdr.header_bytes = HEADER_BYTES
        hdr.meta_offset = META_OFFSET
        hdr.meta_bytes = META_BYTES
        hdr.ring_offset = RING_OFFSET
        hdr.slot_bytes = SLOT_BYTES
        hdr.ring_slot_count = RING_SLOT_COUNT
        hdr.max_entities = MAX_ENTITIES
        hdr.bone_count = BONE_COUNT
        hdr.writer_pid = 99999
        hdr.session_id = int(time.time_ns())
        hdr.match_generation = 1
        hdr.stream_flags = int(LiveStreamFlags.MATCH_ACTIVE | LiveStreamFlags.STREAMING_ENABLED)
        hdr.total_bytes = TOTAL_BYTES
        mm[0 : ctypes.sizeof(GlobalHeader)] = bytes(hdr)

        meta = build_meta_block(
            clip,
            match_generation=1,
            meta_seq=2,
            override_unique_ids=override_unique_ids,
            female_slots=female_slots,
            body_type_overrides=body_type_overrides,
            weather_override=weather_override,
            wetness_override=wetness_override,
            fog_override=fog_override,
            wind_override=wind_override,
            climate_override=climate_override,
            time_of_day_override=time_of_day_override,
            home_kit_override=home_kit_override,
            away_kit_override=away_kit_override,
            stadium_id=stadium_id,
            pitch_pattern=pitch_pattern,
            look_overrides=look_overrides,
        )
        mm[META_OFFSET : META_OFFSET + ctypes.sizeof(MatchMetaBlock)] = bytes(meta)

        # fps is the average: short recorded steps stay short, played evenly the players slow down and speed up.
        steps = recorded_steps(clip.match_times)
        intervals = steps / steps.mean() / max(1.0, fps)
        if hold_frame >= 0:
            intervals = np.full_like(intervals, 1.0 / max(1.0, fps))
        start = time.perf_counter()
        next_tick = start
        seq = 0
        completed_loops = 0
        idx = hold_frame if hold_frame >= 0 else 0
        if hold_frame >= 0:
            print(f"Holding clip frame {hold_frame} of {frame_total} (zero ball velocity, seq still advancing)")

        blended = BlendedFrames(clip) if game_rate > 0.0 and hold_frame < 0 else None
        played = 0.0
        if blended:
            intervals = np.full(frame_total, 1.0 / game_rate)

        while True:
            now = time.perf_counter()
            if duration_s > 0 and (now - start) >= duration_s:
                break
            if loops > 0 and completed_loops >= loops:
                break

            seq += 1
            slot_idx = (seq - 1) % RING_SLOT_COUNT
            slot_off = RING_OFFSET + slot_idx * SLOT_BYTES

            if blended:
                slot = build_frame_slot(blended.at(played), 1, seq, match_generation=1)
            else:
                slot = build_frame_slot(
                    clip, idx, seq, match_generation=1, zero_velocity=hold_frame >= 0
                )
            add_test_goal(slot, now - start, goal_at_s, goal_side)
            raw_slot = bytearray(bytes(slot))

            # Seqlock write: odd -> payload -> even -> header
            mm[slot_off : slot_off + 8] = int(2 * seq - 1).to_bytes(8, "little")
            mm[slot_off + 8 : slot_off + SLOT_BYTES] = raw_slot[8:]
            mm[slot_off : slot_off + 8] = int(2 * seq).to_bytes(8, "little")

            hdr.write_seq = seq
            hdr.latest_slot_index = slot_idx
            hdr.last_heartbeat_ms = int(time.monotonic() * 1000)
            mm[0 : ctypes.sizeof(GlobalHeader)] = bytes(hdr)

            interval = float(intervals[idx])
            idx, wrapped = next_frame_index(idx, frame_total, hold_frame)
            if blended:
                # A game that comes too late for a picture leaves it out and moves on by two.
                late = max(0, int((time.perf_counter() - next_tick) / interval)) or int(random.random() < game_late)
                next_tick += late * interval
                played += (1 + late) * interval
                wrapped = played >= blended.length
                played %= blended.length
            if wrapped:
                completed_loops += 1

            next_tick += interval
            sleep_for = next_tick - time.perf_counter()
            if sleep_for > 0:
                time.sleep(sleep_for)
        return seq
    finally:
        ctypes.windll.winmm.timeEndPeriod(1)
        try:
            sf_off = GlobalHeader.stream_flags.offset
            mm[sf_off : sf_off + 4] = (0).to_bytes(4, "little")
        except Exception:
            pass
        mm.close()


def _parse_kit(text: str) -> tuple[int, int] | None:
    """"618:1" -> (618, 1); empty -> None."""
    if not text.strip():
        return None
    team, _, kit = text.partition(":")
    return int(team), int(kit or 0)


def _parse_climate(text: str) -> tuple[float, float, float, int] | None:
    """"28:1.3:103.9:200" -> (28.0, 1.3, 103.9, 200); empty -> None."""
    if not text.strip():
        return None
    temperature, latitude, longitude, day = text.split(":")
    return float(temperature), float(latitude), float(longitude), int(day)


def main() -> int:
    parser = argparse.ArgumentParser(description="Stream a recorded Gate 1 clip into Stage 3A shared memory.")
    parser.add_argument(
        "--clip",
        default=r"E:\Projects\fm27-renderer\recordings\clip_20261128_010945",
        help="Clip base path without .frames.bin/.meta.json",
    )
    parser.add_argument("--map-name", default=DEFAULT_MAP_NAME)
    parser.add_argument("--fps", type=float, default=60.0)
    parser.add_argument("--game-rate", type=float, default=0.0,
                        help="Send this many frames a second, blended between the recorded ones, like FM27 does (60). Replaces --fps")
    parser.add_argument("--game-late", type=float, default=0.0, help="With --game-rate: share of the frames that are left out, as when the graphics card is busy")
    parser.add_argument("--duration", type=float, default=10.0)
    parser.add_argument("--loops", type=int, default=0)
    parser.add_argument(
        "--override-unique-ids",
        default="",
        help="Optional comma-separated idx=unique_id overrides (e.g. 0=14060325,1=14124634)",
    )
    parser.add_argument(
        "--female-slots",
        default="",
        help="Optional comma-separated entity slot indices to mark female (e.g. 12,13)",
    )
    parser.add_argument(
        "--body-type-overrides",
        default="",
        help="Optional comma-separated idx=body_type overrides, body_type 1..5 (e.g. 12=5 puts entity 12 on body BT4)",
    )
    parser.add_argument(
        "--weather",
        choices=("auto", "clear", "overcast", "rain", "heavy_rain", "snow"),
        default="auto",
        help="Optional weather preset override for Stage C testing (default: clip metadata)",
    )
    parser.add_argument("--wetness", type=float, default=None, help="Optional WetnessStrength override [0..1]")
    parser.add_argument("--fog", type=float, default=None, help="Optional FogDensity override [0..1]")
    parser.add_argument("--wind", type=float, default=None, help="Optional WindStrength override")
    parser.add_argument("--home-kit", default="", help="Optional team_id:kit_type override (kit_type 0 home, 1 away, 2 third)")
    parser.add_argument("--away-kit", default="", help="Optional team_id:kit_type override (kit_type 0 home, 1 away, 2 third)")
    parser.add_argument("--pitch-pattern", type=int, default=-1, help="FM27 mowing pattern: 0 Horizontal, 1 Square, 2 None; -1 = as in the clip")
    parser.add_argument("--stadium-id", type=int, default=0, help="Optional stadiums/<id> folder for the live window (5114336 = Emirates)")
    parser.add_argument("--looks", default="", help="Optional slot=skintone:hairlength:hairindex:faciallength:facialindex:r:g:b, "
                        "comma separated, to dress single players (numbers as FM27 sends them)")
    parser.add_argument("--time-of-day", type=float, default=None, help="Optional TimeOfDay override (hours 0..24)")
    parser.add_argument("--climate", default="", help="Optional temperature:latitude:longitude:day-of-year, e.g. 28:1.3:103.9:200 for Singapore")
    parser.add_argument(
        "--hold-frame",
        type=int,
        default=-1,
        help="Keep streaming this clip frame index forever (zero ball velocity) for deterministic captures; -1 disables",
    )
    parser.add_argument("--goal-at", type=float, default=-1.0, help="Simulate a goal this many seconds into the stream; -1 disables")
    parser.add_argument("--goal-side", choices=("home", "away"), default="home", help="Which side the simulated goal is for")
    args = parser.parse_args()

    uid_overrides: dict[int, int] = {}
    if args.override_unique_ids.strip():
        for pair in args.override_unique_ids.split(","):
            k, v = pair.strip().split("=")
            uid_overrides[int(k)] = int(v)
    fem_slots: set[int] = set()
    if args.female_slots.strip():
        for s in args.female_slots.split(","):
            fem_slots.add(int(s.strip()))
    bt_overrides: dict[int, int] = {}
    if args.body_type_overrides.strip():
        for pair in args.body_type_overrides.split(","):
            k, v = pair.strip().split("=")
            bt_overrides[int(k)] = int(v)
    looks: dict[int, dict[str, object]] = {}
    for pair in filter(None, (p.strip() for p in args.looks.split(","))):
        k, v = pair.split("=")
        fields = [int(x) for x in v.split(":")]
        if len(fields) != 8:
            parser.error(f"--looks {pair}: need 8 numbers, slot=skintone:hairlength:hairindex:faciallength:facialindex:r:g:b")
        tone, hair_len, hair_idx, face_len, face_idx, *rgb = fields
        # The schema fields are bytes: out of range values would wrap silently. Index -1 means no FM27 list entry.
        if not (0 <= tone <= 19 and 0 <= hair_len <= 3 and 0 <= face_len <= 3 and -1 <= hair_idx <= 127
                and -1 <= face_idx <= 127 and all(0 <= c <= 255 for c in rgb)):
            parser.error(f"--looks {pair}: a number is out of range")
        looks[int(k)] = {"SkinTone": tone, "HairLength": hair_len, "HairIndex": hair_idx, "FacialHairLength": face_len,
                         "FacialHairIndex": face_idx, "HairColorRgb": rgb}

    sent = stream_clip(
        Path(args.clip),
        map_name=args.map_name,
        fps=args.fps,
        duration_s=args.duration,
        loops=args.loops,
        override_unique_ids=uid_overrides or None,
        female_slots=fem_slots or None,
        body_type_overrides=bt_overrides or None,
        weather_override=args.weather,
        wetness_override=args.wetness,
        fog_override=args.fog,
        wind_override=args.wind,
        time_of_day_override=args.time_of_day,
        climate_override=_parse_climate(args.climate),
        home_kit_override=_parse_kit(args.home_kit),
        away_kit_override=_parse_kit(args.away_kit),
        stadium_id=args.stadium_id,
        pitch_pattern=args.pitch_pattern,
        look_overrides=looks or None,
        hold_frame=args.hold_frame,
        goal_at_s=args.goal_at,
        goal_side=args.goal_side,
        game_rate=args.game_rate,
        game_late=args.game_late,
    )
    print(f"Streamed {sent} frames to {args.map_name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
