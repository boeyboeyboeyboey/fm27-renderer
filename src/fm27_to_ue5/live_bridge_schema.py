"""Binary shared-memory schema for Local\\FM27_LiveBridge_v2 (mirrors LiveBridgeSchema.cs)."""

from __future__ import annotations

import ctypes
from enum import IntEnum, IntFlag
from pathlib import Path
import sys
from typing import Tuple

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from fm27_to_ue5.bone_map import FM27_TO_MANNY_BONES  # noqa: E402

DEFAULT_MAP_NAME = r"Local\FM27_LiveBridge_v2"
MAGIC_BYTES = b"FM27LIVE"
MAGIC_U64 = int.from_bytes(MAGIC_BYTES, "little")
SCHEMA_VERSION = 2

HEADER_BYTES = 256
META_OFFSET = 256
META_BYTES = 8192
RING_OFFSET = 8448
SLOT_BYTES = 51456
RING_SLOT_COUNT = 8
MAX_ENTITIES = 50
BONE_COUNT = 35
KIT_BYTES = 80
ENTITY_DESC_BYTES = 72
ENTITY_APPEARANCE_BYTES = 64
ENTITY_FRAME_BYTES = 1024
TOTAL_BYTES = HEADER_BYTES + META_BYTES + (RING_SLOT_COUNT * SLOT_BYTES)  # 420096

BONE_INDICES_35: Tuple[int, ...] = tuple(
    fm_idx
    for _, _, fm_idx, _, group in FM27_TO_MANNY_BONES
    if group in ("core", "twist") and fm_idx is not None
)
assert len(BONE_INDICES_35) == BONE_COUNT, f"Expected {BONE_COUNT} bones, got {len(BONE_INDICES_35)}"


class LiveStreamFlags(IntFlag):
    NONE = 0
    MATCH_ACTIVE = 1 << 0
    STREAMING_ENABLED = 1 << 1
    IS_PAUSED = 1 << 2
    IS_REPLAY = 1 << 3
    IS_IN_TACTICS_MODE = 1 << 4
    IS_CUTSCENE_PLAYING = 1 << 5


class LiveFrameFlags(IntFlag):
    NONE = 0
    BALL_VALID = 1 << 0
    BALL_VEL_VALID = 1 << 1
    CAMERA_VALID = 1 << 2
    IS_PAUSED = 1 << 3
    IS_REPLAY = 1 << 4
    IS_IN_TACTICS_MODE = 1 << 5
    IS_CUTSCENE_PLAYING = 1 << 6
    CAMERA_FROM_CINEMACHINE = 1 << 7


class LiveEntityDescFlags(IntFlag):
    NONE = 0
    IS_GOALKEEPER = 1 << 0
    IS_MALE = 1 << 1
    IS_HUMANOID_86 = 1 << 2


class LiveEntityFrameFlags(IntFlag):
    NONE = 0
    VALID = 1 << 0
    ON_PITCH = 1 << 1
    IS_PLAYER = 1 << 2
    IS_OFFICIAL = 1 << 3


class LiveEntityAppearanceFlags(IntFlag):
    NONE = 0
    HAS_APPEARANCE_DATA = 1 << 0
    IS_REGENERATED = 1 << 1
    IS_WEARING_HEAD_BANDAGE = 1 << 2
    IS_WEARING_FACE_MASK = 1 << 3
    IS_WEARING_HIJAB = 1 << 4


class LiveEntityKindCode(IntEnum):
    UNKNOWN = 0
    PLAYER = 1
    REFEREE = 2
    ASSISTANT_REFEREE = 3
    MANAGER = 4
    OTHER = 5


class LivePrecipitationType(IntEnum):
    NONE = 0
    DRIZZLE = 1
    RAIN = 2
    HEAVY_RAIN = 3
    SNOW = 4


class GlobalHeader(ctypes.LittleEndianStructure):
    _pack_ = 1
    _fields_ = [
        ("magic", ctypes.c_uint64),
        ("version", ctypes.c_uint32),
        ("header_bytes", ctypes.c_uint32),
        ("meta_offset", ctypes.c_uint32),
        ("meta_bytes", ctypes.c_uint32),
        ("ring_offset", ctypes.c_uint32),
        ("slot_bytes", ctypes.c_uint32),
        ("ring_slot_count", ctypes.c_uint32),
        ("max_entities", ctypes.c_uint32),
        ("bone_count", ctypes.c_uint32),
        ("writer_pid", ctypes.c_uint32),
        ("session_id", ctypes.c_uint64),
        ("match_generation", ctypes.c_uint32),
        ("stream_flags", ctypes.c_uint32),
        ("write_seq", ctypes.c_uint64),
        ("latest_slot_index", ctypes.c_uint32),
        ("dropped_or_skipped_frames", ctypes.c_uint32),
        ("last_heartbeat_ms", ctypes.c_int64),
        ("total_bytes", ctypes.c_int64),
        ("reserved", ctypes.c_uint8 * 160),
    ]


class KitColorsBlock(ctypes.LittleEndianStructure):
    _pack_ = 1
    _fields_ = [
        ("shirt_bg", ctypes.c_float * 4),
        ("shirt_fg", ctypes.c_float * 4),
        ("shirt_number", ctypes.c_float * 4),
        ("shorts_bg", ctypes.c_float * 4),
        ("socks_bg", ctypes.c_float * 4),
    ]


class EntityDescriptor(ctypes.LittleEndianStructure):
    _pack_ = 1
    _fields_ = [
        ("entity_index", ctypes.c_int32),
        ("unique_id", ctypes.c_int32),
        ("team_index", ctypes.c_int32),
        ("shirt_number", ctypes.c_int32),
        ("kind", ctypes.c_uint8),
        ("flags", ctypes.c_uint8),
        ("pad", ctypes.c_uint16),
        ("height_metres", ctypes.c_float),
        ("height_scale", ctypes.c_float),
        ("weight_kilograms", ctypes.c_float),
        ("shirt_name_utf8", ctypes.c_uint8 * 40),
    ]


class EntityAppearance(ctypes.LittleEndianStructure):
    _pack_ = 1
    _fields_ = [
        ("appearance_flags", ctypes.c_uint8),
        ("skin_tone", ctypes.c_uint8),
        ("skin_tone_index", ctypes.c_int8),
        ("ethnicity", ctypes.c_uint8),
        ("body_type", ctypes.c_uint8),
        ("gender_index", ctypes.c_int8),
        ("age", ctypes.c_int8),
        ("hair_length", ctypes.c_uint8),
        ("hair_index", ctypes.c_int8),
        ("hair_color_rgb", ctypes.c_uint8 * 3),
        ("hair_color_hsb", ctypes.c_uint8 * 3),
        ("facial_hair_length", ctypes.c_uint8),
        ("facial_hair_index", ctypes.c_int8),
        ("facial_hair_color_hsb", ctypes.c_uint8 * 3),
        ("eye_color_hsb", ctypes.c_uint8 * 3),
        ("face_detail_index", ctypes.c_int8),
        ("weight_morph", ctypes.c_float),
        ("age_morph", ctypes.c_float),
        ("reserved", ctypes.c_uint8 * 32),
    ]


class MatchMetaBlock(ctypes.LittleEndianStructure):
    _pack_ = 1
    _fields_ = [
        ("meta_seq", ctypes.c_uint64),
        ("match_generation", ctypes.c_uint32),
        ("entity_descriptor_count", ctypes.c_uint32),
        ("pitch_length", ctypes.c_float),
        ("pitch_width", ctypes.c_float),
        ("wetness_strength", ctypes.c_float),
        ("fog_density", ctypes.c_float),
        ("wind_strength", ctypes.c_float),
        ("time_of_day", ctypes.c_float),
        ("weather_day", ctypes.c_int32),
        ("pitch_pattern", ctypes.c_int32),
        ("home_outfield", KitColorsBlock),
        ("home_goalkeeper", KitColorsBlock),
        ("away_outfield", KitColorsBlock),
        ("away_goalkeeper", KitColorsBlock),
        ("home_team_id", ctypes.c_int32),
        ("away_team_id", ctypes.c_int32),
        ("bone_indices", ctypes.c_uint16 * BONE_COUNT),
        ("pad0", ctypes.c_uint16),
        ("entities", EntityDescriptor * MAX_ENTITIES),
        ("stadium_id", ctypes.c_int32),
        ("home_outfield_kit_type", ctypes.c_int8),
        ("home_goalkeeper_kit_type", ctypes.c_int8),
        ("away_outfield_kit_type", ctypes.c_int8),
        ("away_goalkeeper_kit_type", ctypes.c_int8),
        ("precipitation_type", ctypes.c_uint8),
        ("weather_pad", ctypes.c_uint8 * 3),
        ("precipitation_intensity", ctypes.c_float),
        ("reserved", ctypes.c_uint8 * 32),
        ("entity_appearances", EntityAppearance * MAX_ENTITIES),
        ("climate_valid", ctypes.c_uint32),
        ("temperature_c", ctypes.c_float),
        ("stadium_latitude", ctypes.c_float),
        ("stadium_longitude", ctypes.c_float),
        ("pitch_rating_valid", ctypes.c_uint32),
        ("pitch_condition_rating", ctypes.c_float),
        ("meta_reserved2", ctypes.c_uint8 * 872),
    ]


class BallState(ctypes.LittleEndianStructure):
    _pack_ = 1
    _fields_ = [
        ("pos", ctypes.c_float * 3),
        ("rot", ctypes.c_float * 4),
        ("vel", ctypes.c_float * 3),
        ("reserved", ctypes.c_uint8 * 8),
    ]


class CameraState(ctypes.LittleEndianStructure):
    _pack_ = 1
    _fields_ = [
        ("pos", ctypes.c_float * 3),
        ("rot", ctypes.c_float * 4),
        ("vert_fov_deg", ctypes.c_float),
        ("near_clip", ctypes.c_float),
        ("far_clip", ctypes.c_float),
        ("aspect", ctypes.c_float),
        ("reserved", ctypes.c_uint32),
    ]


class EntityFrame(ctypes.LittleEndianStructure):
    _pack_ = 1
    _fields_ = [
        ("entity_flags", ctypes.c_uint32),
        ("root_pos", ctypes.c_float * 3),
        ("root_rot", ctypes.c_float * 4),
        ("bone_pos", ctypes.c_float * (BONE_COUNT * 3)),
        ("bone_rot", ctypes.c_float * (BONE_COUNT * 4)),
        ("reserved", ctypes.c_uint8 * 12),
    ]


class FrameSlot(ctypes.LittleEndianStructure):
    _pack_ = 1
    _fields_ = [
        ("slot_seq", ctypes.c_uint64),
        ("frame_seq", ctypes.c_uint64),
        ("timestamp_us", ctypes.c_int64),
        ("match_generation", ctypes.c_uint32),
        ("match_time", ctypes.c_float),
        ("time_slice", ctypes.c_int32),
        ("clock_minutes", ctypes.c_int32),
        ("clock_seconds", ctypes.c_int32),
        ("injury_time", ctypes.c_int32),
        ("match_period", ctypes.c_int32),
        ("match_state_flags", ctypes.c_int32),
        ("playback_mode", ctypes.c_int32),
        ("playback_speed", ctypes.c_float),
        ("home_goals", ctypes.c_int8),
        ("away_goals", ctypes.c_int8),
        ("active_entity_count", ctypes.c_uint16),
        ("frame_flags", ctypes.c_uint32),
        ("active_entity_mask", ctypes.c_uint64),
        ("on_pitch_entity_mask", ctypes.c_uint64),
        ("header_reserved", ctypes.c_uint8 * 40),
        ("ball", BallState),
        ("camera", CameraState),
        ("entities", EntityFrame * MAX_ENTITIES),
        ("trailing_pad", ctypes.c_uint8 * 32),
    ]


def validate_schema_sizes() -> None:
    """Assert ctypes struct sizes and offsets match LiveBridgeSchema.cs."""
    assert ctypes.sizeof(GlobalHeader) == HEADER_BYTES
    assert ctypes.sizeof(KitColorsBlock) == KIT_BYTES
    assert ctypes.sizeof(EntityDescriptor) == ENTITY_DESC_BYTES
    assert ctypes.sizeof(EntityAppearance) == ENTITY_APPEARANCE_BYTES
    assert ctypes.sizeof(MatchMetaBlock) == META_BYTES
    assert ctypes.sizeof(BallState) == 48
    assert ctypes.sizeof(CameraState) == 48
    assert ctypes.sizeof(EntityFrame) == ENTITY_FRAME_BYTES
    assert ctypes.sizeof(FrameSlot) == SLOT_BYTES
    assert TOTAL_BYTES == 420096
    assert FrameSlot.ball.offset == 128
    assert FrameSlot.camera.offset == 176
    assert FrameSlot.entities.offset == 224
    assert MatchMetaBlock.entities.offset == 448
    assert MatchMetaBlock.precipitation_type.offset == 4056
    assert MatchMetaBlock.precipitation_intensity.offset == 4060
    assert MatchMetaBlock.entity_appearances.offset == 4096
    assert MatchMetaBlock.climate_valid.offset == 7296
    assert MatchMetaBlock.pitch_rating_valid.offset == 7312


validate_schema_sizes()
