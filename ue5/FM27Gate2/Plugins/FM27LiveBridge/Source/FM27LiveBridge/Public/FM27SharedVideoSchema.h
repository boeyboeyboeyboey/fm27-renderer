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
	static constexpr uint32 ResetFreeCamera  = 5u;
	static constexpr uint32 PreviousPlayer   = 6u; // player camera
	static constexpr uint32 NextPlayer       = 7u;
	static constexpr uint32 Replay            = 8u; // starts and ends the replay of the last half minute
	static constexpr uint32 ReplayPlayPause   = 9u;
	static constexpr uint32 ReplayStepBack    = 10u;
	static constexpr uint32 ReplayStepForward = 11u;
	static constexpr uint32 ReplaySlower      = 12u;
	static constexpr uint32 ReplayFaster      = 13u;
	static constexpr uint32 ReplayHideBar     = 14u;
	static constexpr uint32 ReplayPhoto           = 15u; // photo mode on and off
	static constexpr uint32 ReplayNextSetting     = 16u;
	static constexpr uint32 ReplayPreviousSetting = 17u;
	static constexpr uint32 ReplaySavePicture     = 18u;
	static constexpr uint32 ReplayResetPhoto      = 19u;
	static constexpr uint32 TacticLines           = 20u; // the next set of lines on the grass, or none
	static constexpr uint32 DronePicture          = 21u; // the small picture from above: after the ball, whole pitch, none
}

namespace EFM27SharedVideoUe5Flags
{
	static constexpr uint32 OfficialsOn = 1u << 0;
	static constexpr uint32 Exporting   = 1u << 1;
	static constexpr uint32 Idling      = 1u << 2;
	static constexpr uint32 Replaying   = 1u << 3; // the picture shows the past, FM27's names over the players do not fit
}

// Buttons of the free camera that are held down in FM27's panel.
namespace EFM27FreeCamButton
{
	static constexpr uint32 Forward   = 1u << 0;
	static constexpr uint32 Back      = 1u << 1;
	static constexpr uint32 Left      = 1u << 2;
	static constexpr uint32 Right     = 1u << 3;
	static constexpr uint32 Up        = 1u << 4;
	static constexpr uint32 Down      = 1u << 5;
	static constexpr uint32 LookUp    = 1u << 6;
	static constexpr uint32 LookDown  = 1u << 7;
	static constexpr uint32 LookLeft  = 1u << 8;
	static constexpr uint32 LookRight = 1u << 9;
	static constexpr uint32 ZoomIn    = 1u << 10;
	static constexpr uint32 ZoomOut   = 1u << 11;
	static constexpr uint32 WindBack    = 1u << 12; // replay
	static constexpr uint32 WindForward = 1u << 13;
	static constexpr uint32 ValueUp     = 1u << 14; // photo mode
	static constexpr uint32 ValueDown   = 1u << 15;
}

static constexpr int32 FM27CameraViewCount = 6;

// What FM27's camera panel asks for.
struct FFM27CameraControls
{
	bool   bAvailable = false; // false without FM27, or with an FM27 plugin from before the camera panel
	int32  HeightLevel[FM27CameraViewCount] = { 10, 10, 10, 10, 10, 10 };
	int32  ZoomLevel[FM27CameraViewCount] = { 10, 10, 10, 10, 10, 10 };
	int32  FreeCamSpeed = 2;
	uint32 FreeCamButtons = 0;
};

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

	// Camera controls, FM27 -> UE5 (16 B @ offset 224)
	uint8  CamControls;     // 1 when the FM27 plugin has the camera panel, 0 in older plugins
	uint8  FreeCamSpeed;    // 1 slow, 2 normal, 3 fast
	uint16 FreeCamButtons;  // EFM27FreeCamButton, held right now
	uint8  ViewHeight[FM27CameraViewCount]; // by camera mode, 0 to 20, 10 = the view's own height
	uint8  ViewZoom[FM27CameraViewCount];   // by camera mode, 0 to 20, 10 = the view's own zoom

	// Padding to 4096 B
	uint8  Padding[4096 - 240];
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
static_assert(STRUCT_OFFSET(FFM27SharedVideoBlock, CamControls) == 224, "CamControls offset must match SharedVideoSchema.cs");
static_assert(STRUCT_OFFSET(FFM27SharedVideoBlock, ViewHeight) == 228, "ViewHeight offset must match SharedVideoSchema.cs");
static_assert(STRUCT_OFFSET(FFM27SharedVideoBlock, ViewZoom) == 234, "ViewZoom offset must match SharedVideoSchema.cs");
