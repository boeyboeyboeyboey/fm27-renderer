#pragma once

#include "CoreTypes.h"

static constexpr const wchar_t* FM27SharedVideoMapName = L"Local\\FM27_UE5_Video_v1";
static constexpr const wchar_t* FM27SharedVideoTexNamePrefix = L"Local\\FM27_UE5_Tex_";
static constexpr uint64 FM27SharedVideoMagic = 0x3144495637324D46ULL; // "FM27VID1" little-endian
static constexpr uint32 FM27SharedVideoVersion = 1u;
static constexpr uint32 FM27SharedVideoMaxSlots = 3u;
static constexpr uint32 FM27SharedVideoTotalBytes = 4096u;
static constexpr uint32 FM27SharedVideoCommandRingSize = 16u;

namespace EFM27SharedVideoCommand
{
	static constexpr uint32 None             = 0u;
	static constexpr uint32 CycleCameraMode  = 1u;
	static constexpr uint32 ToggleOfficials  = 2u;
	static constexpr uint32 CycleLighting    = 3u;
	static constexpr uint32 CycleWeather     = 4u;
}

namespace EFM27SharedVideoUe5Flags
{
	static constexpr uint32 OfficialsOn = 1u << 0;
	static constexpr uint32 Exporting   = 1u << 1;
	static constexpr uint32 Idling      = 1u << 2;
}

#pragma pack(push, 1)
struct FFM27SharedVideoBlock
{
	// Header (32 B)
	uint64 Magic;
	uint32 Version;
	uint32 TotalBytes;
	uint32 SlotCount;
	uint32 Reserved0;
	uint64 Reserved1;

	// FM27 -> UE5 (64 B @ offset 32)
	uint32 FmPid;
	uint32 ViewportVisible;
	uint32 InjectionRequested;
	uint32 DesiredWidth;
	uint32 DesiredHeight;
	uint32 Flags;
	uint64 FmHeartbeatMs;
	uint32 CommandSeq;
	uint32 CommandId;
	uint8  CommandRing[16]; // id of command N at [N % 16], so commands sent within one UE5 tick are all kept
	uint8  FmReserved[8];

	// UE5 -> FM27 (64 B @ offset 96)
	uint32 Ue5Pid;
	uint32 ActiveWidth;
	uint32 ActiveHeight;
	uint32 DxgiFormat;
	uint32 Generation;
	uint32 LatestSlot;
	uint64 FrameSeq;
	uint64 Ue5HeartbeatMs;
	uint32 ActiveCameraMode;
	uint32 Ue5StatusFlags;
	uint8  ActiveLightingPreset;
	uint8  ActiveWeatherPreset;
	uint8  EffectiveLightingMode;
	uint8  EffectiveWeatherMode;
	uint8  Ue5Reserved[12];

	// Reverse camera sync (64 B @ offset 160)
	uint32 CamOverrideValid;
	float  CamPos[3];
	float  CamRot[4];
	float  CamVertFovDeg;
	uint32 CamSeq;
	uint8  CamReserved[24];

	// Padding to 4096 B
	uint8  Padding[4096 - 224];
};
#pragma pack(pop)

static_assert(sizeof(FFM27SharedVideoBlock) == FM27SharedVideoTotalBytes, "FFM27SharedVideoBlock must be exactly 4096 bytes");
static_assert(sizeof(FFM27SharedVideoBlock::CommandRing) == FM27SharedVideoCommandRingSize, "CommandRing size");
static_assert(STRUCT_OFFSET(FFM27SharedVideoBlock, CommandSeq) == 64, "CommandSeq offset must match SharedVideoSchema.cs");
static_assert(STRUCT_OFFSET(FFM27SharedVideoBlock, CommandRing) == 72, "CommandRing offset must match SharedVideoSchema.cs");
static_assert(STRUCT_OFFSET(FFM27SharedVideoBlock, Ue5Pid) == 96, "Ue5Pid offset must match SharedVideoSchema.cs");
static_assert(STRUCT_OFFSET(FFM27SharedVideoBlock, ActiveLightingPreset) == 144, "ActiveLightingPreset offset must match SharedVideoSchema.cs");
static_assert(STRUCT_OFFSET(FFM27SharedVideoBlock, ActiveWeatherPreset) == 145, "ActiveWeatherPreset offset must match SharedVideoSchema.cs");
static_assert(STRUCT_OFFSET(FFM27SharedVideoBlock, EffectiveLightingMode) == 146, "EffectiveLightingMode offset must match SharedVideoSchema.cs");
static_assert(STRUCT_OFFSET(FFM27SharedVideoBlock, EffectiveWeatherMode) == 147, "EffectiveWeatherMode offset must match SharedVideoSchema.cs");
static_assert(STRUCT_OFFSET(FFM27SharedVideoBlock, CamOverrideValid) == 160, "CamOverrideValid offset must match SharedVideoSchema.cs");
static_assert(STRUCT_OFFSET(FFM27SharedVideoBlock, CamSeq) == 196, "CamSeq offset must match SharedVideoSchema.cs");
