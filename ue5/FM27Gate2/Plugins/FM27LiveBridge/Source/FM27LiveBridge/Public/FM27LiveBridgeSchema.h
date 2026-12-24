#pragma once

#include "CoreMinimal.h"
#include <cstddef>
#include <cstdint>

inline constexpr const TCHAR* FM27_LIVE_MAP_NAME = TEXT("Local\\FM27_LiveBridge_v2");
inline constexpr uint64 FM27_MAGIC_U64 = 0x4556494C37324D46ULL; // "FM27LIVE" little-endian
inline constexpr uint32 FM27_SCHEMA_VERSION = 2u;
inline constexpr uint32 FM27_HEADER_BYTES = 256u;
inline constexpr uint32 FM27_META_OFFSET = 256u;
inline constexpr uint32 FM27_META_BYTES = 8192u;
inline constexpr uint32 FM27_RING_OFFSET = 8448u;
inline constexpr uint32 FM27_SLOT_BYTES = 51456u;
inline constexpr uint32 FM27_RING_SLOT_COUNT = 8u;
inline constexpr uint32 FM27_MAX_ENTITIES = 50u;
inline constexpr uint32 FM27_BONE_COUNT = 35u;
inline constexpr uint32 FM27_KIT_BYTES = 80u;
inline constexpr uint32 FM27_ENTITY_DESC_BYTES = 72u;
inline constexpr uint32 FM27_ENTITY_APPEARANCE_BYTES = 64u;
inline constexpr uint32 FM27_ENTITY_FRAME_BYTES = 1024u;
inline constexpr int64 FM27_TOTAL_BYTES = 420096LL;

inline constexpr uint16 FM27_EXPECTED_BONE_INDICES_35[FM27_BONE_COUNT] = {
	0, 1, 2, 3, 4, 5, 6, 7, 8,
	16, 17, 18, 19,
	45, 46, 47, 48,
	74, 75, 76, 77,
	80, 81, 82, 83,
	43, 44, 41, 42,
	72, 73, 70, 71,
	79, 85
};

namespace EFM27StreamFlags
{
	inline constexpr uint32 MatchActive       = 1u << 0;
	inline constexpr uint32 StreamingEnabled  = 1u << 1;
	inline constexpr uint32 IsPaused          = 1u << 2;
	inline constexpr uint32 IsReplay          = 1u << 3;
	inline constexpr uint32 IsInTacticsMode   = 1u << 4;
	inline constexpr uint32 IsCutscenePlaying = 1u << 5;
}

namespace EFM27FrameFlags
{
	inline constexpr uint32 BallValid             = 1u << 0;
	inline constexpr uint32 BallVelValid          = 1u << 1;
	inline constexpr uint32 CameraValid           = 1u << 2;
	inline constexpr uint32 IsPaused              = 1u << 3;
	inline constexpr uint32 IsReplay              = 1u << 4;
	inline constexpr uint32 IsInTacticsMode       = 1u << 5;
	inline constexpr uint32 IsCutscenePlaying     = 1u << 6;
	inline constexpr uint32 CameraFromCinemachine = 1u << 7;
}

namespace EFM27EntityDescFlags
{
	inline constexpr uint8 IsGoalkeeper = 1u << 0;
	inline constexpr uint8 IsMale       = 1u << 1;
	inline constexpr uint8 IsHumanoid86 = 1u << 2;
}

namespace EFM27EntityFrameFlags
{
	inline constexpr uint32 Valid      = 1u << 0;
	inline constexpr uint32 OnPitch    = 1u << 1;
	inline constexpr uint32 IsPlayer   = 1u << 2;
	inline constexpr uint32 IsOfficial = 1u << 3;
}

namespace EFM27EntityAppearanceFlags
{
	inline constexpr uint8 HasAppearanceData    = 1u << 0;
	inline constexpr uint8 IsRegenerated        = 1u << 1;
	inline constexpr uint8 IsWearingHeadBandage = 1u << 2;
	inline constexpr uint8 IsWearingFaceMask    = 1u << 3;
	inline constexpr uint8 IsWearingHijab       = 1u << 4;
}

namespace EFM27EntityKindCode
{
	inline constexpr uint8 Unknown          = 0;
	inline constexpr uint8 Player           = 1;
	inline constexpr uint8 Referee          = 2;
	inline constexpr uint8 AssistantReferee = 3;
	inline constexpr uint8 Manager          = 4;
	inline constexpr uint8 Other            = 5;
}

namespace EFM27PrecipitationType
{
	inline constexpr uint8 None      = 0;
	inline constexpr uint8 Drizzle   = 1;
	inline constexpr uint8 Rain      = 2;
	inline constexpr uint8 HeavyRain = 3;
	inline constexpr uint8 Snow      = 4;
}

#pragma pack(push, 1)

struct FFM27GlobalHeader
{
	uint64 Magic;
	uint32 Version;
	uint32 HeaderBytes;
	uint32 MetaOffset;
	uint32 MetaBytes;
	uint32 RingOffset;
	uint32 SlotBytes;
	uint32 RingSlotCount;
	uint32 MaxEntities;
	uint32 BoneCount;
	uint32 WriterPid;
	uint64 SessionId;
	uint32 MatchGeneration;
	uint32 StreamFlags;
	uint64 WriteSeq;
	uint32 LatestSlotIndex;
	uint32 DroppedOrSkippedFrames;
	int64  LastHeartbeatMs;
	int64  TotalBytes;
	uint8  Reserved[160];
};

struct FFM27KitColorsBlock
{
	float ShirtBg[4];
	float ShirtFg[4];
	float ShirtNumber[4];
	float ShortsBg[4];
	float SocksBg[4];
};

struct FFM27EntityDescriptor
{
	int32  EntityIndex;
	int32  UniqueId;
	int32  TeamIndex;
	int32  ShirtNumber;
	uint8  Kind;
	uint8  Flags;
	uint16 Pad;
	float  HeightMetres;
	float  HeightScale;
	float  WeightKilograms;
	uint8  ShirtNameUtf8[40];
};

struct FFM27EntityAppearance
{
	uint8 AppearanceFlags;
	uint8 SkinTone;
	int8  SkinToneIndex;
	uint8 Ethnicity;
	uint8 BodyType;
	int8  GenderIndex;
	int8  Age;
	uint8 HairLength;
	int8  HairIndex;
	uint8 HairColorRgb[3];
	uint8 HairColorHsb[3];
	uint8 FacialHairLength;
	int8  FacialHairIndex;
	uint8 FacialHairColorHsb[3];
	uint8 EyeColorHsb[3];
	int8  FaceDetailIndex;
	float WeightMorph;
	float AgeMorph;
	uint8 Reserved[32];
};

struct FFM27MatchMetaBlock
{
	uint64                MetaSeq;
	uint32                MatchGeneration;
	uint32                EntityDescriptorCount;
	float                 PitchLength;
	float                 PitchWidth;
	float                 WetnessStrength;
	float                 FogDensity;
	float                 WindStrength;
	float                 TimeOfDay;
	int32                 WeatherDay;
	int32                 PitchPattern;
	FFM27KitColorsBlock   HomeOutfield;
	FFM27KitColorsBlock   HomeGoalkeeper;
	FFM27KitColorsBlock   AwayOutfield;
	FFM27KitColorsBlock   AwayGoalkeeper;
	int32                 HomeTeamId;
	int32                 AwayTeamId;
	uint16                BoneIndices[35];
	uint16                Pad0;
	FFM27EntityDescriptor Entities[50];
	int32                 StadiumId;
	int8                  HomeOutfieldKitType;
	int8                  HomeGoalkeeperKitType;
	int8                  AwayOutfieldKitType;
	int8                  AwayGoalkeeperKitType;
	uint8                 PrecipitationType;
	uint8                 WeatherPad[3];
	float                 PrecipitationIntensity;
	uint8                 Reserved[32];
	FFM27EntityAppearance EntityAppearances[50];
	uint32                ClimateValid; // 1 = the next three come from the game
	float                 TemperatureC;
	float                 StadiumLatitude;
	float                 StadiumLongitude;
	uint32                PitchRatingValid; // 1 = the next one comes from the game
	float                 PitchConditionRating; // 0 terrible .. 200 perfect
	uint8                 MetaReserved2[872];
};

struct FFM27BallState
{
	float Pos[3];
	float Rot[4];
	float Vel[3];
	uint8 Reserved[8];
};

struct FFM27CameraState
{
	float  Pos[3];
	float  Rot[4];
	float  VertFovDeg;
	float  NearClip;
	float  FarClip;
	float  Aspect;
	uint32 Reserved;
};

struct FFM27EntityFrame
{
	uint32 EntityFlags;
	float  RootPos[3];
	float  RootRot[4];
	float  BonePos[105];
	float  BoneRot[140];
	uint8  Reserved[12];
};

struct FFM27FrameSlot
{
	uint64           SlotSeq;
	uint64           FrameSeq;
	int64            TimestampUs;
	uint32           MatchGeneration;
	float            MatchTime;
	int32            TimeSlice;
	int32            ClockMinutes;
	int32            ClockSeconds;
	int32            InjuryTime;
	int32            MatchPeriod;
	int32            MatchStateFlags;
	int32            PlaybackMode;
	float            PlaybackSpeed;
	int8             HomeGoals;
	int8             AwayGoals;
	uint16           ActiveEntityCount;
	uint32           FrameFlags;
	uint64           ActiveEntityMask;
	uint64           OnPitchEntityMask;
	uint8            HeaderReserved[40];
	FFM27BallState   Ball;
	FFM27CameraState Camera;
	FFM27EntityFrame Entities[50];
	uint8            TrailingPad[32];
};

#pragma pack(pop)

// Compile-time binary layout parity assertions against LiveBridgeSchema.cs and live_bridge_schema.py.
static_assert(sizeof(FFM27GlobalHeader) == FM27_HEADER_BYTES, "FFM27GlobalHeader must be 256 bytes");
static_assert(sizeof(FFM27KitColorsBlock) == FM27_KIT_BYTES, "FFM27KitColorsBlock must be 80 bytes");
static_assert(sizeof(FFM27EntityDescriptor) == FM27_ENTITY_DESC_BYTES, "FFM27EntityDescriptor must be 72 bytes");
static_assert(sizeof(FFM27EntityAppearance) == FM27_ENTITY_APPEARANCE_BYTES, "FFM27EntityAppearance must be 64 bytes");
static_assert(sizeof(FFM27MatchMetaBlock) == FM27_META_BYTES, "FFM27MatchMetaBlock must be 8192 bytes");
static_assert(sizeof(FFM27BallState) == 48, "FFM27BallState must be 48 bytes");
static_assert(sizeof(FFM27CameraState) == 48, "FFM27CameraState must be 48 bytes");
static_assert(sizeof(FFM27EntityFrame) == FM27_ENTITY_FRAME_BYTES, "FFM27EntityFrame must be 1024 bytes");
static_assert(sizeof(FFM27FrameSlot) == FM27_SLOT_BYTES, "FFM27FrameSlot must be 51456 bytes");
static_assert(FM27_HEADER_BYTES + FM27_META_BYTES + (FM27_RING_SLOT_COUNT * FM27_SLOT_BYTES) == FM27_TOTAL_BYTES, "Total map bytes must be 420096");

static_assert(offsetof(FFM27GlobalHeader, SessionId) == 48, "GlobalHeader::SessionId offset mismatch");
static_assert(offsetof(FFM27GlobalHeader, MatchGeneration) == 56, "GlobalHeader::MatchGeneration offset mismatch");
static_assert(offsetof(FFM27GlobalHeader, WriteSeq) == 64, "GlobalHeader::WriteSeq offset mismatch");
static_assert(offsetof(FFM27GlobalHeader, LatestSlotIndex) == 72, "GlobalHeader::LatestSlotIndex offset mismatch");
static_assert(offsetof(FFM27GlobalHeader, TotalBytes) == 88, "GlobalHeader::TotalBytes offset mismatch");

static_assert(offsetof(FFM27MatchMetaBlock, HomeOutfield) == 48, "MatchMetaBlock::HomeOutfield offset mismatch");
static_assert(offsetof(FFM27MatchMetaBlock, HomeTeamId) == 368, "MatchMetaBlock::HomeTeamId offset mismatch");
static_assert(offsetof(FFM27MatchMetaBlock, BoneIndices) == 376, "MatchMetaBlock::BoneIndices offset mismatch");
static_assert(offsetof(FFM27MatchMetaBlock, Entities) == 448, "MatchMetaBlock::Entities offset mismatch");
static_assert(offsetof(FFM27MatchMetaBlock, PrecipitationType) == 4056, "MatchMetaBlock::PrecipitationType offset mismatch");
static_assert(offsetof(FFM27MatchMetaBlock, PrecipitationIntensity) == 4060, "MatchMetaBlock::PrecipitationIntensity offset mismatch");
static_assert(offsetof(FFM27MatchMetaBlock, EntityAppearances) == 4096, "MatchMetaBlock::EntityAppearances offset mismatch");
static_assert(offsetof(FFM27MatchMetaBlock, ClimateValid) == 7296, "MatchMetaBlock::ClimateValid offset mismatch");
static_assert(offsetof(FFM27MatchMetaBlock, PitchRatingValid) == 7312, "MatchMetaBlock::PitchRatingValid offset mismatch");

static_assert(offsetof(FFM27EntityFrame, RootPos) == 4, "EntityFrame::RootPos offset mismatch");
static_assert(offsetof(FFM27EntityFrame, RootRot) == 16, "EntityFrame::RootRot offset mismatch");
static_assert(offsetof(FFM27EntityFrame, BonePos) == 32, "EntityFrame::BonePos offset mismatch");
static_assert(offsetof(FFM27EntityFrame, BoneRot) == 452, "EntityFrame::BoneRot offset mismatch");

static_assert(offsetof(FFM27FrameSlot, Ball) == 128, "FrameSlot::Ball offset mismatch");
static_assert(offsetof(FFM27FrameSlot, Camera) == 176, "FrameSlot::Camera offset mismatch");
static_assert(offsetof(FFM27FrameSlot, Entities) == 224, "FrameSlot::Entities offset mismatch");
