#include "FM27SharedVideoExporter.h"
#include "FM27SharedVideoSchema.h"
#include "FM27Retargeter.h"
#include "FM27LiveBridgeModule.h"

#include "Engine/Engine.h"
#include "Engine/GameViewportClient.h"
#include "HAL/CriticalSection.h"
#include "HAL/Event.h"
#include "HAL/IConsoleManager.h"
#include "HAL/PlatformMisc.h"
#include "HAL/PlatformProcess.h"
#include "HAL/PlatformTime.h"
#include "HAL/Thread.h"
#include "Misc/ScopeLock.h"
#include "RenderingThread.h"
#include "UnrealClient.h"
#include "UnrealEngine.h"

#if PLATFORM_WINDOWS
#include "ID3D12DynamicRHI.h"
#include "Windows/AllowWindowsPlatformTypes.h"
#include <windows.h>
#include <d3d12.h>
#include <dxgi1_4.h>
#include "Windows/HideWindowsPlatformTypes.h"
#endif

static TAutoConsoleVariable<int32> CVarFM27SharedVideoMaxWidth(
	TEXT("r.FM27.SharedVideoMaxWidth"),
	0,
	TEXT("Max auto-resized width for FM27 shared video export (0 = match FM27 native width). Preserves FM27 aspect ratio."),
	ECVF_Default);

static TAutoConsoleVariable<float> CVarFM27SharedVideoIdleFps(
	TEXT("r.FM27.SharedVideoIdleFps"),
	5.0f,
	TEXT("Max FPS when FM27 is alive but between highlights or injection is off and UE5 is unfocused."),
	ECVF_Default);

static TAutoConsoleVariable<int32> CVarFM27SharedVideoDirect(
	TEXT("r.FM27.SharedVideoDirect"),
	1,
	TEXT("1: every picture goes to FM27 the moment the graphics card has finished it, and none is thrown away. ")
	TEXT("0: as before, once per drawn picture, and a picture without a free slot is lost (half of them when the card is behind)."),
	ECVF_RenderThreadSafe);

struct FFM27SharedVideoExporter::FPublisher
{
	FCriticalSection SlotLock;
	std::atomic<bool> bStop{ false };
	FEventRef PictureQueued{ EEventMode::AutoReset };
	FEventRef SlotFreed{ EEventMode::AutoReset };
#if PLATFORM_WINDOWS
	ID3D12Fence* Fence = nullptr;	// reaches N when picture N is complete in its slot
	HANDLE FenceReached = nullptr;
#endif
	FThread Thread;
};

namespace
{
#if PLATFORM_WINDOWS
	DXGI_FORMAT NormalizeSharedDxgiFormat(DXGI_FORMAT InFormat)
	{
		switch (InFormat)
		{
		case DXGI_FORMAT_B8G8R8A8_TYPELESS:
		case DXGI_FORMAT_B8G8R8A8_UNORM_SRGB:
			return DXGI_FORMAT_B8G8R8A8_UNORM;
		case DXGI_FORMAT_R8G8B8A8_TYPELESS:
		case DXGI_FORMAT_R8G8B8A8_UNORM_SRGB:
			return DXGI_FORMAT_R8G8B8A8_UNORM;
		case DXGI_FORMAT_R10G10B10A2_TYPELESS:
			return DXGI_FORMAT_R10G10B10A2_UNORM;
		default:
			return InFormat;
		}
	}

	uint64 GetWallMs()
	{
		return static_cast<uint64>(GetTickCount64());
	}

	bool IsCurrentProcessForegroundWindow()
	{
		HWND Fg = GetForegroundWindow();
		if (!Fg)
		{
			return false;
		}
		DWORD FgPid = 0;
		GetWindowThreadProcessId(Fg, &FgPid);
		return FgPid == GetCurrentProcessId();
	}
#endif
}

FFM27SharedVideoExporter::FFM27SharedVideoExporter() = default;

FFM27SharedVideoExporter::~FFM27SharedVideoExporter()
{
	Shutdown();
}

bool FFM27SharedVideoExporter::EnsureMapping()
{
#if PLATFORM_WINDOWS
	if (VideoBlock)
	{
		return true;
	}

	HANDLE hMap = CreateFileMappingW(
		INVALID_HANDLE_VALUE,
		nullptr,
		PAGE_READWRITE,
		0,
		FM27SharedVideoTotalBytes,
		FM27SharedVideoMapName);
	if (!hMap)
	{
		if (!bLoggedError)
		{
			bLoggedError = true;
			UE_LOG(LogFM27LiveBridge, Warning, TEXT("[SharedVideo] CreateFileMappingW('%s') failed: err=%u"),
				FM27SharedVideoMapName, static_cast<uint32>(GetLastError()));
		}
		return false;
	}

	const bool bAlreadyExisted = (GetLastError() == ERROR_ALREADY_EXISTS);
	void* View = MapViewOfFile(hMap, FILE_MAP_ALL_ACCESS, 0, 0, FM27SharedVideoTotalBytes);
	if (!View)
	{
		if (!bLoggedError)
		{
			bLoggedError = true;
			UE_LOG(LogFM27LiveBridge, Warning, TEXT("[SharedVideo] MapViewOfFile failed: err=%u"),
				static_cast<uint32>(GetLastError()));
		}
		CloseHandle(hMap);
		return false;
	}

	MapHandle = hMap;
	VideoBlock = reinterpret_cast<FFM27SharedVideoBlock*>(View);
	if (!bAlreadyExisted || VideoBlock->Magic != FM27SharedVideoMagic || VideoBlock->Version != FM27SharedVideoVersion)
	{
		FMemory::Memzero(VideoBlock, FM27SharedVideoTotalBytes);
		VideoBlock->Magic = FM27SharedVideoMagic;
		VideoBlock->Version = FM27SharedVideoVersion;
		VideoBlock->TotalBytes = FM27SharedVideoTotalBytes;
		VideoBlock->SlotCount = FM27SharedVideoMaxSlots;
	}
	// FM27 keeps the block alive across UE5 restarts: drop the previous run's frame and status, and continue its
	// generation so FM27 always reopens the textures.
	ActiveGeneration = FMath::Max(ActiveGeneration, VideoBlock->Generation);
	VideoBlock->FrameSeq = 0;
	VideoBlock->LatestSlot = 0;
	VideoBlock->ActiveCameraMode = 0;
	VideoBlock->Ue5StatusFlags = 0;
	VideoBlock->ActiveLightingPreset = 0;
	VideoBlock->ActiveWeatherPreset = 0;
	VideoBlock->EffectiveLightingMode = 0;
	VideoBlock->EffectiveWeatherMode = 0;
	VideoBlock->CamOverrideValid = 0u;
	VideoBlock->CamSeq = 0u;
	FPlatformMisc::MemoryBarrier();
	VideoBlock->Ue5Pid = static_cast<uint32>(GetCurrentProcessId());
	VideoBlock->Ue5HeartbeatMs = GetWallMs();
	FPlatformMisc::MemoryBarrier();
	return true;
#else
	return false;
#endif
}

void FFM27SharedVideoExporter::CloseMapping()
{
#if PLATFORM_WINDOWS
	if (VideoBlock)
	{
		VideoBlock->CamOverrideValid = 0;
		VideoBlock->Ue5StatusFlags = 0;
		VideoBlock->Ue5HeartbeatMs = 0;
		VideoBlock->Ue5Pid = 0;
		FPlatformMisc::MemoryBarrier();
		UnmapViewOfFile(VideoBlock);
		VideoBlock = nullptr;
	}
	if (MapHandle)
	{
		CloseHandle(static_cast<HANDLE>(MapHandle));
		MapHandle = nullptr;
	}
#endif
}

float FFM27SharedVideoExporter::GetActiveViewportAspect() const
{
	if (LastViewportSize.X > 0 && LastViewportSize.Y > 0)
	{
		return static_cast<float>(LastViewportSize.X) / static_cast<float>(LastViewportSize.Y);
	}
	if (ActiveWidth > 0 && ActiveHeight > 0)
	{
		return static_cast<float>(ActiveWidth) / static_cast<float>(ActiveHeight);
	}
	return 16.0f / 9.0f;
}

void FFM27SharedVideoExporter::PublishCameraOverride(
	bool bEnableOverride,
	const FVector& CamLocCm,
	const FQuat& CamQuat,
	float VertFovDeg,
	int32 ActiveCameraMode,
	uint32 Ue5StatusFlags,
	uint8 LightingPreset,
	uint8 WeatherPreset,
	uint8 EffectiveLightingMode,
	uint8 EffectiveWeatherMode)
{
#if PLATFORM_WINDOWS
	if (!bStarted || !VideoBlock)
	{
		return;
	}

	VideoBlock->ActiveCameraMode = static_cast<uint32>(FMath::Max(0, ActiveCameraMode));
	VideoBlock->Ue5StatusFlags = Ue5StatusFlags;
	VideoBlock->ActiveLightingPreset = LightingPreset;
	VideoBlock->ActiveWeatherPreset = WeatherPreset;
	VideoBlock->EffectiveLightingMode = EffectiveLightingMode;
	VideoBlock->EffectiveWeatherMode = EffectiveWeatherMode;

	if (!bEnableOverride || !bActivelyExporting || !FMath::IsFinite(VertFovDeg) || VertFovDeg < 5.0f || VertFovDeg > 120.0f)
	{
		VideoBlock->CamOverrideValid = 0u;
		FPlatformMisc::MemoryBarrier();
		return;
	}

	float PosU[3];
	float RotU[4];
	FFM27Retargeter::UE5CmToUnityPos(CamLocCm, PosU);
	FFM27Retargeter::UE5QuatToUnity(CamQuat, RotU);

	if (!FMath::IsFinite(PosU[0]) || !FMath::IsFinite(PosU[1]) || !FMath::IsFinite(PosU[2]) ||
		!FMath::IsFinite(RotU[0]) || !FMath::IsFinite(RotU[1]) || !FMath::IsFinite(RotU[2]) || !FMath::IsFinite(RotU[3]))
	{
		VideoBlock->CamOverrideValid = 0u;
		FPlatformMisc::MemoryBarrier();
		return;
	}

	// Seqlock: odd while writing, even when consistent.
	uint32 Seq = (VideoBlock->CamSeq & ~1u) + 1u;
	VideoBlock->CamSeq = Seq;
	FPlatformMisc::MemoryBarrier();

	VideoBlock->CamPos[0] = PosU[0];
	VideoBlock->CamPos[1] = PosU[1];
	VideoBlock->CamPos[2] = PosU[2];
	VideoBlock->CamRot[0] = RotU[0];
	VideoBlock->CamRot[1] = RotU[1];
	VideoBlock->CamRot[2] = RotU[2];
	VideoBlock->CamRot[3] = RotU[3];
	VideoBlock->CamVertFovDeg = VertFovDeg;
	VideoBlock->CamOverrideValid = 1u;

	FPlatformMisc::MemoryBarrier();
	VideoBlock->CamSeq = Seq + 1u;
	FPlatformMisc::MemoryBarrier();
#endif
}

FFM27CameraControls FFM27SharedVideoExporter::ReadCameraControls() const
{
	FFM27CameraControls Out;
#if PLATFORM_WINDOWS
	if (!bStarted || !VideoBlock)
	{
		return Out;
	}
	const volatile FFM27SharedVideoBlock& Block = *VideoBlock;
	Out.bAvailable = Block.CamControls != 0;
	if (!Out.bAvailable)
	{
		return Out;
	}
	for (int32 View = 0; View < FM27CameraViewCount; ++View)
	{
		Out.HeightLevel[View] = FMath::Clamp<int32>(Block.ViewHeight[View], 0, 20);
		Out.ZoomLevel[View] = FMath::Clamp<int32>(Block.ViewZoom[View], 0, 20);
	}
	Out.FreeCamSpeed = FMath::Clamp<int32>(Block.FreeCamSpeed, 1, 3);
	// A button must not stay held when FM27 stops responding or closes.
	const uint64 NowMs = GetWallMs();
	const uint64 FmHb = Block.FmHeartbeatMs;
	if (NowMs < FmHb || NowMs - FmHb < 300ULL)
	{
		Out.FreeCamButtons = Block.FreeCamButtons;
	}
#endif
	return Out;
}

bool FFM27SharedVideoExporter::ConsumePendingCommand(uint32& OutCommandId)
{
	OutCommandId = EFM27SharedVideoCommand::None;
#if PLATFORM_WINDOWS
	if (!bStarted || !VideoBlock)
	{
		return false;
	}

	const uint32 Seq = *const_cast<const volatile uint32*>(&VideoBlock->CommandSeq);
	FPlatformMisc::MemoryBarrier();
	if (!bCommandSeqSynced)
	{
		// Commands sent before UE5 was running are dropped, not replayed.
		LastHandledCommandSeq = Seq;
		bCommandSeqSynced = true;
		return false;
	}
	if (Seq - LastHandledCommandSeq > FM27SharedVideoCommandRingSize)
	{
		// Older entries have been overwritten (or the block was reset): keep only what the ring still holds.
		LastHandledCommandSeq = Seq - FM27SharedVideoCommandRingSize;
	}
	while (LastHandledCommandSeq != Seq)
	{
		++LastHandledCommandSeq;
		uint8& RingEntry = VideoBlock->CommandRing[LastHandledCommandSeq % FM27SharedVideoCommandRingSize];
		uint32 Cmd = RingEntry;
		RingEntry = 0;
		if (Cmd == EFM27SharedVideoCommand::None && LastHandledCommandSeq == Seq)
		{
			// A plugin built before the ring only fills CommandId.
			Cmd = VideoBlock->CommandId;
		}
		if (Cmd != EFM27SharedVideoCommand::None)
		{
			OutCommandId = Cmd;
			return true;
		}
	}
	return false;
#else
	return false;
#endif
}

void FFM27SharedVideoExporter::UpdateViewportResolution(FViewport* Viewport, bool bFmFresh, bool bInjectionRequested)
{
#if PLATFORM_WINDOWS
	if (!bFmFresh || !bInjectionRequested)
	{
		LastDesiredWidth = 0;
		LastDesiredHeight = 0;
		LastRequestedWidth = 0;
		LastRequestedHeight = 0;
		return;
	}
	if (!Viewport || !VideoBlock)
	{
		return;
	}
	// Only auto-resize standalone game windows (-game / packaged), never Editor PIE viewports.
	if (GIsEditor && !IsRunningGame())
	{
		return;
	}

	const uint32 DesiredW = VideoBlock->DesiredWidth;
	const uint32 DesiredH = VideoBlock->DesiredHeight;
	if (DesiredW < 320u || DesiredH < 200u || DesiredW > 7680u || DesiredH > 4320u)
	{
		return;
	}

	const int32 MaxW = CVarFM27SharedVideoMaxWidth.GetValueOnGameThread();
	double Scale = 1.0;
	if (MaxW > 0 && static_cast<int32>(DesiredW) > MaxW)
	{
		Scale = static_cast<double>(MaxW) / static_cast<double>(DesiredW);
	}

	int32 TargetW = FMath::Clamp(FMath::RoundToInt(static_cast<double>(DesiredW) * Scale), 320, 7680);
	int32 TargetH = FMath::Clamp(FMath::RoundToInt(static_cast<double>(DesiredH) * Scale), 200, 4320);

	// Exact match: one row too many would make FM27 resample the whole picture, which softens it.
	const FIntPoint CurSize = Viewport->GetSizeXY();
	if (CurSize.X == TargetW && CurSize.Y == TargetH)
	{
		LastDesiredWidth = DesiredW;
		LastDesiredHeight = DesiredH;
		LastRequestedWidth = TargetW;
		LastRequestedHeight = TargetH;
		return;
	}

	// Avoid resize-spam loops if Windows DWM clamps the windowed height slightly below TargetH.
	if (DesiredW == LastDesiredWidth && DesiredH == LastDesiredHeight &&
		TargetW == LastRequestedWidth && TargetH == LastRequestedHeight)
	{
		return;
	}

	const double NowSec = FPlatformTime::Seconds();
	if ((NowSec - LastResizeRequestSec) < 0.5)
	{
		return;
	}

	LastDesiredWidth = DesiredW;
	LastDesiredHeight = DesiredH;
	LastRequestedWidth = TargetW;
	LastRequestedHeight = TargetH;
	LastResizeRequestSec = NowSec;

	UE_LOG(LogFM27LiveBridge, Log,
		TEXT("[SharedVideo] Auto-resizing viewport %dx%d -> %dx%d to match FM27 %ux%u (maxW=%d)."),
		CurSize.X, CurSize.Y, TargetW, TargetH, DesiredW, DesiredH, MaxW);
	FSystemResolution::RequestResolutionChange(TargetW, TargetH, EWindowMode::Windowed);
#endif
}

void FFM27SharedVideoExporter::UpdateIdleThrottle(bool bFmFresh, bool bExport)
{
#if PLATFORM_WINDOWS
	const bool bShouldIdle = bFmFresh && !bExport && !IsCurrentProcessForegroundWindow();
	static IConsoleVariable* const MaxFpsVar = IConsoleManager::Get().FindConsoleVariable(TEXT("t.MaxFPS"));

	// -ExecCmds runs after the first tick, so a launch cap can arrive while already idle: keep it for wake-up, stay idle now.
	if (bIdleThrottled && MaxFpsVar && bSavedMaxFpsValid && !FMath::IsNearlyEqual(MaxFpsVar->GetFloat(), AppliedIdleFps))
	{
		SavedMaxFps = MaxFpsVar->GetFloat();
		MaxFpsVar->Set(AppliedIdleFps, ECVF_SetByConsole);
		UE_LOG(LogFM27LiveBridge, Log, TEXT("[SharedVideo] t.MaxFPS changed to %.1f while idle: kept for wake-up."), SavedMaxFps);
	}
	if (bShouldIdle == bIdleThrottled)
	{
		return;
	}

	if (bShouldIdle)
	{
		if (MaxFpsVar)
		{
			if (!bSavedMaxFpsValid)
			{
				SavedMaxFps = MaxFpsVar->GetFloat();
				bSavedMaxFpsValid = true;
			}
			const float IdleFps = FMath::Clamp(CVarFM27SharedVideoIdleFps.GetValueOnGameThread(), 1.0f, 30.0f);
			MaxFpsVar->Set(IdleFps, ECVF_SetByConsole);
			AppliedIdleFps = MaxFpsVar->GetFloat();
		}
		bIdleThrottled = true;
		UE_LOG(LogFM27LiveBridge, Log, TEXT("[SharedVideo] Entered idle throttle (%.1f FPS; saved=%.1f)."),
			FMath::Clamp(CVarFM27SharedVideoIdleFps.GetValueOnGameThread(), 1.0f, 30.0f), SavedMaxFps);
	}
	else
	{
		if (MaxFpsVar && bSavedMaxFpsValid)
		{
			MaxFpsVar->Set(SavedMaxFps, ECVF_SetByConsole);
		}
		bSavedMaxFpsValid = false;
		bIdleThrottled = false;
		UE_LOG(LogFM27LiveBridge, Log, TEXT("[SharedVideo] Exited idle throttle (restored t.MaxFPS=%.1f)."), SavedMaxFps);
	}
#endif
}

void FFM27SharedVideoExporter::UpdateScreenMessageSuppression(bool bExport)
{
#if PLATFORM_WINDOWS
	if (bExport)
	{
		if (!bSuppressedScreenMessages)
		{
			bSavedScreenMessagesEnabled = GAreScreenMessagesEnabled;
			GAreScreenMessagesEnabled = false;
			bSuppressedScreenMessages = true;
		}
	}
	else if (bSuppressedScreenMessages)
	{
		GAreScreenMessagesEnabled = bSavedScreenMessagesEnabled;
		bSuppressedScreenMessages = false;
	}
#endif
}

void FFM27SharedVideoExporter::RestoreEngineOverrides()
{
#if PLATFORM_WINDOWS
	if (bIdleThrottled)
	{
		if (IConsoleVariable* MaxFpsVar = IConsoleManager::Get().FindConsoleVariable(TEXT("t.MaxFPS")))
		{
			if (bSavedMaxFpsValid)
			{
				MaxFpsVar->Set(SavedMaxFps, ECVF_SetByConsole);
			}
		}
		bSavedMaxFpsValid = false;
		bIdleThrottled = false;
	}
	if (bSuppressedScreenMessages)
	{
		GAreScreenMessagesEnabled = bSavedScreenMessagesEnabled;
		bSuppressedScreenMessages = false;
	}
#endif
}

void FFM27SharedVideoExporter::Start()
{
#if PLATFORM_WINDOWS
	if (bStarted)
	{
		return;
	}
	bCommandSeqSynced = false;
	LastHandledCommandSeq = 0;
	EnsureMapping();
	ViewportRenderedHandle = UGameViewportClient::OnViewportRendered().AddRaw(
		this, &FFM27SharedVideoExporter::OnViewportRendered);
	bStarted = true;
	UE_LOG(LogFM27LiveBridge, Log, TEXT("[SharedVideo] Exporter started (map='%s')."), FM27SharedVideoMapName);
#endif
}

void FFM27SharedVideoExporter::Shutdown()
{
#if PLATFORM_WINDOWS
	if (!bStarted && !MapHandle && !Slots[0].RHI.IsValid() && !Publisher)
	{
		return;
	}

	if (ViewportRenderedHandle.IsValid())
	{
		UGameViewportClient::OnViewportRendered().Remove(ViewportRenderedHandle);
		ViewportRenderedHandle.Reset();
	}
	bStarted = false;
	bActivelyExporting = false;
	bWasExporting = false;
	PostWakeSkipFrames = 0;
	RestoreEngineOverrides();

	// Flush on engine exit too: a queued export still reads VideoBlock, which CloseMapping() unmaps below.
	if (GIsRHIInitialized)
	{
		ENQUEUE_RENDER_COMMAND(FM27ReleaseSharedVideo)(
			[this](FRHICommandListImmediate&)
			{
				ReleaseSharedTextures_RenderThread();
			});
		FlushRenderingCommands();
	}
	else
	{
		ReleaseSharedTextures_RenderThread();
	}

	StopPublisher();	// it writes into the block that is unmapped next
	CloseMapping();
	UE_LOG(LogFM27LiveBridge, Log, TEXT("[SharedVideo] Exporter stopped."));
#endif
}

void FFM27SharedVideoExporter::OnViewportRendered(FViewport* Viewport)
{
#if PLATFORM_WINDOWS
	if (!Viewport || !bStarted || !IsRHID3D12())
	{
		return;
	}
	if (!EnsureMapping() || !VideoBlock)
	{
		return;
	}

	LastViewportSize = Viewport->GetSizeXY();

	const uint64 NowMs = GetWallMs();
	VideoBlock->Ue5Pid = static_cast<uint32>(GetCurrentProcessId());
	VideoBlock->Ue5HeartbeatMs = NowMs;

	const uint32 InjectionReq = VideoBlock->InjectionRequested;
	const uint32 ViewportVis = VideoBlock->ViewportVisible;
	const uint64 FmHb = VideoBlock->FmHeartbeatMs;
	const bool bFmFresh = (FmHb != 0) && (NowMs >= FmHb ? (NowMs - FmHb) < 3500ULL : true);

	const bool bExport = (InjectionReq != 0 && ViewportVis != 0 && bFmFresh);
	const bool bPrevExport = bWasExporting;
	bActivelyExporting = bExport;
	bWasExporting = bExport;

	UpdateViewportResolution(Viewport, bFmFresh, InjectionReq != 0);
	UpdateIdleThrottle(bFmFresh, bExport);
	UpdateScreenMessageSuppression(bExport);

	if (!bExport)
	{
		VideoBlock->CamOverrideValid = 0u;
		FPlatformMisc::MemoryBarrier();
		if (bPrevExport)
		{
			ENQUEUE_RENDER_COMMAND(FM27DiscardPendingSharedVideo)(
				[this](FRHICommandListImmediate&)
				{
					DiscardPendingSlots_RenderThread();
				});
		}
		PostWakeSkipFrames = 0;
		return;
	}

	if (!bPrevExport)
	{
		// Discard any stale in-flight slots from a previous highlight/session and skip this pre-wake
		// frame (which rendered before Tick() polled the new highlight's state).
		ENQUEUE_RENDER_COMMAND(FM27DiscardPendingSharedVideo)(
			[this](FRHICommandListImmediate&)
			{
				DiscardPendingSlots_RenderThread();
			});
		PostWakeSkipFrames = 1;
		return;
	}

	if (PostWakeSkipFrames > 0)
	{
		--PostWakeSkipFrames;
		return;
	}

	FTextureRHIRef SrcTex = Viewport->GetRenderTargetTexture();

	ENQUEUE_RENDER_COMMAND(FM27ExportSharedVideo)(
		[this, SrcTex](FRHICommandListImmediate& RHICmdList)
		{
			ExportViewport_RenderThread(RHICmdList, SrcTex);
		});
#endif
}

bool FFM27SharedVideoExporter::StartPublisher(void* D3D12Device)
{
#if PLATFORM_WINDOWS
	if (Publisher)
	{
		return true;
	}
	TUniquePtr<FPublisher> New = MakeUnique<FPublisher>();
	const HRESULT hr = static_cast<ID3D12Device*>(D3D12Device)->CreateFence(NextFrameSeq, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&New->Fence));
	New->FenceReached = CreateEventW(nullptr, 0, 0, nullptr);
	if (FAILED(hr) || !New->Fence || !New->FenceReached)
	{
		UE_LOG(LogFM27LiveBridge, Error, TEXT("[SharedVideo] No fence for the shared pictures: 0x%08X"), static_cast<uint32>(hr));
		if (New->Fence)
		{
			New->Fence->Release();
		}
		if (New->FenceReached)
		{
			CloseHandle(New->FenceReached);
		}
		return false;
	}
	Publisher = MoveTemp(New);
	Publisher->Thread = FThread(TEXT("FM27SharedVideo"), [this]() { PublishLoop(); }, 0, TPri_AboveNormal);
	return true;
#else
	return false;
#endif
}

void FFM27SharedVideoExporter::StopPublisher()
{
#if PLATFORM_WINDOWS
	if (!Publisher)
	{
		return;
	}
	Publisher->bStop = true;
	Publisher->PictureQueued->Trigger();
	SetEvent(Publisher->FenceReached);
	if (Publisher->Thread.IsJoinable())
	{
		Publisher->Thread.Join();
	}
	// The card may still have to signal the last pictures. Without an answer the fence is left alone rather than taken away under it.
	const double GiveUpAtSec = FPlatformTime::Seconds() + 0.5;
	while (Publisher->Fence->GetCompletedValue() < NextFrameSeq && FPlatformTime::Seconds() < GiveUpAtSec)
	{
		FPlatformProcess::Sleep(0.001f);
	}
	if (Publisher->Fence->GetCompletedValue() >= NextFrameSeq)
	{
		Publisher->Fence->Release();
	}
	CloseHandle(Publisher->FenceReached);
	Publisher.Reset();
#endif
}

void FFM27SharedVideoExporter::PublishLoop()
{
#if PLATFORM_WINDOWS
	while (!Publisher->bStop)
	{
		uint64 Oldest = 0;
		{
			FScopeLock Lock(&Publisher->SlotLock);
			for (const FExportSlot& Slot : Slots)
			{
				if (Slot.bPending && (Oldest == 0 || Slot.PendingFrameSeq < Oldest))
				{
					Oldest = Slot.PendingFrameSeq;
				}
			}
		}
		if (Oldest == 0 || CVarFM27SharedVideoDirect.GetValueOnAnyThread() == 0)
		{
			Publisher->PictureQueued->Wait(100);
			continue;
		}
		if (Publisher->Fence->GetCompletedValue() < Oldest)
		{
			if (FAILED(Publisher->Fence->SetEventOnCompletion(Oldest, Publisher->FenceReached)))
			{
				FPlatformProcess::Sleep(0.001f);
			}
			else
			{
				WaitForSingleObject(Publisher->FenceReached, 100);
			}
			continue;	// look again: it may have been the event of an older wait
		}
		PublishFinished();
	}
#endif
}

void FFM27SharedVideoExporter::PublishFinished()
{
#if PLATFORM_WINDOWS
	const uint64 Finished = Publisher->Fence->GetCompletedValue();
	FScopeLock Lock(&Publisher->SlotLock);
	bool bFreed = false;
	for (int32 i = 0; i < NumSlots; ++i)
	{
		if (Slots[i].bPending && Slots[i].PendingFrameSeq <= Finished)
		{
			if (Slots[i].PendingFrameSeq > PublishedFrameSeq && VideoBlock)
			{
				PublishedFrameSeq = Slots[i].PendingFrameSeq;
				VideoBlock->LatestSlot = static_cast<uint32>(i);
				FPlatformMisc::MemoryBarrier();
				VideoBlock->FrameSeq = PublishedFrameSeq;
				FPlatformMisc::MemoryBarrier();
			}
			Slots[i].bPending = false;
			bFreed = true;
		}
	}
	if (bFreed)
	{
		Publisher->SlotFreed->Trigger();
	}
#endif
}

int32 FFM27SharedVideoExporter::FindFreeSlot()
{
	FScopeLock Lock(&Publisher->SlotLock);
	for (int32 Offset = 1; Offset <= NumSlots; ++Offset)
	{
		const int32 Candidate = (static_cast<int32>(LastWriteSlot) + Offset) % NumSlots;
		if (!Slots[Candidate].bPending && static_cast<uint32>(Candidate) != VideoBlock->LatestSlot)
		{
			return Candidate;
		}
	}
	return INDEX_NONE;
}

void FFM27SharedVideoExporter::DiscardPendingSlots_RenderThread()
{
#if PLATFORM_WINDOWS
	if (!Publisher)
	{
		return;		// no picture yet
	}
	FScopeLock Lock(&Publisher->SlotLock);
	for (int32 i = 0; i < NumSlots; ++i)
	{
		Slots[i].bPending = false;
		Slots[i].PendingFrameSeq = 0;
	}
#endif
}

void FFM27SharedVideoExporter::ReleaseSharedTextures_RenderThread()
{
#if PLATFORM_WINDOWS
	DiscardPendingSlots_RenderThread();
	for (int32 i = 0; i < NumSlots; ++i)
	{
		Slots[i].RHI.SafeRelease();
		if (Slots[i].SharedHandle)
		{
			CloseHandle(static_cast<HANDLE>(Slots[i].SharedHandle));
			Slots[i].SharedHandle = nullptr;
		}
		if (Slots[i].Resource)
		{
			static_cast<ID3D12Resource*>(Slots[i].Resource)->Release();
			Slots[i].Resource = nullptr;
		}
		Slots[i].bPending = false;
		Slots[i].PendingFrameSeq = 0;
	}

	ActiveWidth = 0;
	ActiveHeight = 0;
	ActiveDxgiFormat = 0;
#endif
}

bool FFM27SharedVideoExporter::CreateSharedTextures_RenderThread(
	uint32 Width,
	uint32 Height,
	EPixelFormat UEFormat,
	uint32 DxgiFormat)
{
#if PLATFORM_WINDOWS
	ReleaseSharedTextures_RenderThread();

	ID3D12DynamicRHI* D3D12RHI = GetID3D12DynamicRHI();
	if (!D3D12RHI)
	{
		return false;
	}
	ID3D12Device* Device = D3D12RHI->RHIGetDevice(0);
	if (!Device || !StartPublisher(Device))
	{
		return false;
	}

	HRESULT hr = S_OK;

	D3D12_HEAP_PROPERTIES HeapProps{};
	HeapProps.Type = D3D12_HEAP_TYPE_DEFAULT;
	HeapProps.CPUPageProperty = D3D12_CPU_PAGE_PROPERTY_UNKNOWN;
	HeapProps.MemoryPoolPreference = D3D12_MEMORY_POOL_UNKNOWN;
	HeapProps.CreationNodeMask = 1;
	HeapProps.VisibleNodeMask = 1;

	D3D12_RESOURCE_DESC ResDesc{};
	ResDesc.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
	ResDesc.Alignment = 0;
	ResDesc.Width = Width;
	ResDesc.Height = Height;
	ResDesc.DepthOrArraySize = 1;
	ResDesc.MipLevels = 1;
	ResDesc.Format = static_cast<DXGI_FORMAT>(DxgiFormat);
	ResDesc.SampleDesc.Count = 1;
	ResDesc.SampleDesc.Quality = 0;
	ResDesc.Layout = D3D12_TEXTURE_LAYOUT_UNKNOWN;
	ResDesc.Flags = D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET | D3D12_RESOURCE_FLAG_ALLOW_SIMULTANEOUS_ACCESS;

	for (int32 i = 0; i < NumSlots; ++i)
	{
		ID3D12Resource* Res = nullptr;
		hr = Device->CreateCommittedResource(
			&HeapProps,
			D3D12_HEAP_FLAG_SHARED,
			&ResDesc,
			D3D12_RESOURCE_STATE_COMMON,
			nullptr,
			IID_PPV_ARGS(&Res));
		if (FAILED(hr) || !Res)
		{
			UE_LOG(LogFM27LiveBridge, Error, TEXT("[SharedVideo] CreateCommittedResource[%d] %ux%u fmt=%u failed: 0x%08X"),
				i, Width, Height, DxgiFormat, static_cast<uint32>(hr));
			ReleaseSharedTextures_RenderThread();
			return false;
		}

		const FString TexName = FString::Printf(TEXT("%s%d"), FM27SharedVideoTexNamePrefix, i);
		HANDLE SharedHandle = nullptr;
		hr = Device->CreateSharedHandle(Res, nullptr, GENERIC_ALL, *TexName, &SharedHandle);
		if (FAILED(hr) || !SharedHandle)
		{
			UE_LOG(LogFM27LiveBridge, Error, TEXT("[SharedVideo] CreateSharedHandle[%d] '%s' failed: 0x%08X"),
				i, *TexName, static_cast<uint32>(hr));
			Res->Release();
			ReleaseSharedTextures_RenderThread();
			return false;
		}

		FTextureRHIRef Wrapped = D3D12RHI->RHICreateTexture2DFromResource(
			UEFormat,
			TexCreate_RenderTargetable | TexCreate_ShaderResource,
			FClearValueBinding::None,
			Res);
		if (!Wrapped.IsValid())
		{
			UE_LOG(LogFM27LiveBridge, Error, TEXT("[SharedVideo] RHICreateTexture2DFromResource[%d] failed."), i);
			CloseHandle(SharedHandle);
			Res->Release();
			ReleaseSharedTextures_RenderThread();
			return false;
		}

		Slots[i].Resource = Res;
		Slots[i].SharedHandle = SharedHandle;
		Slots[i].RHI = Wrapped;
	}

	ActiveWidth = Width;
	ActiveHeight = Height;
	ActiveDxgiFormat = DxgiFormat;
	++ActiveGeneration;
	LastWriteSlot = NumSlots - 1;
	FScopeLock Lock(&Publisher->SlotLock);
	PublishedFrameSeq = 0;

	if (VideoBlock)
	{
		VideoBlock->ActiveWidth = ActiveWidth;
		VideoBlock->ActiveHeight = ActiveHeight;
		VideoBlock->DxgiFormat = ActiveDxgiFormat;
		VideoBlock->SlotCount = NumSlots;
		VideoBlock->LatestSlot = 0;
		VideoBlock->FrameSeq = 0;
		FPlatformMisc::MemoryBarrier();
		VideoBlock->Generation = ActiveGeneration;
		FPlatformMisc::MemoryBarrier();
	}

	UE_LOG(LogFM27LiveBridge, Log, TEXT("[SharedVideo] Created %d shared textures: %ux%u dxgi=%u gen=%u"),
		NumSlots, ActiveWidth, ActiveHeight, ActiveDxgiFormat, ActiveGeneration);
	bLoggedInit = true;
	return true;
#else
	return false;
#endif
}

void FFM27SharedVideoExporter::ExportViewport_RenderThread(FRHICommandListImmediate& RHICmdList, FTextureRHIRef SrcTex)
{
#if PLATFORM_WINDOWS
	if (!VideoBlock)
	{
		return;
	}

	ID3D12DynamicRHI* D3D12RHI = GetID3D12DynamicRHI();
	if (!D3D12RHI)
	{
		return;
	}

	if (!SrcTex.IsValid())
	{
		if (FRHIViewport* SingletonVP = D3D12RHI->RHIGetSingletonViewport())
		{
			SrcTex = RHIGetViewportBackBuffer(SingletonVP);
		}
	}

	if (!SrcTex.IsValid())
	{
		if (!bLoggedError)
		{
			bLoggedError = true;
			UE_LOG(LogFM27LiveBridge, Warning, TEXT("[SharedVideo] ExportViewport_RenderThread: both Viewport->GetRenderTargetTexture() and RHIGetSingletonViewport() backbuffer are null."));
		}
		return;
	}

	ID3D12Resource* SrcRes = D3D12RHI->RHIGetResource(SrcTex);
	if (!SrcRes)
	{
		return;
	}

	const D3D12_RESOURCE_DESC SrcDesc = SrcRes->GetDesc();
	const uint32 Width = static_cast<uint32>(SrcDesc.Width);
	const uint32 Height = static_cast<uint32>(SrcDesc.Height);
	const uint32 DxgiFmt = static_cast<uint32>(NormalizeSharedDxgiFormat(SrcDesc.Format));
	if (Width == 0 || Height == 0 || DxgiFmt == 0)
	{
		return;
	}

	if (Width != ActiveWidth || Height != ActiveHeight || DxgiFmt != ActiveDxgiFormat || !Slots[0].RHI.IsValid())
	{
		if (!CreateSharedTextures_RenderThread(Width, Height, SrcTex->GetDesc().Format, DxgiFmt))
		{
			return;
		}
	}

	PublishFinished();
	int32 WriteSlot = FindFreeSlot();
	if (WriteSlot < 0 && CVarFM27SharedVideoDirect.GetValueOnRenderThread() != 0)
	{
		// The card is two pictures behind: one slot is on screen in FM27, two wait for the card. Before, this picture was thrown away.
		// The card has the next one queued already, so it does not run dry while we wait.
		const double GiveUpAtSec = FPlatformTime::Seconds() + 0.1;
		while (WriteSlot < 0 && FPlatformTime::Seconds() < GiveUpAtSec)
		{
			Publisher->SlotFreed->Wait(5);
			WriteSlot = FindFreeSlot();
		}
	}
	if (WriteSlot < 0)
	{
		return;
	}

	FTextureRHIRef DstTex = Slots[WriteSlot].RHI;
	if (!DstTex.IsValid())
	{
		return;
	}

	RHICmdList.Transition(FRHITransitionInfo(SrcTex, ERHIAccess::Unknown, ERHIAccess::CopySrc));
	RHICmdList.Transition(FRHITransitionInfo(DstTex, ERHIAccess::Unknown, ERHIAccess::CopyDest));
	RHICmdList.CopyTexture(SrcTex, DstTex, FRHICopyTextureInfo());
	RHICmdList.Transition(FRHITransitionInfo(DstTex, ERHIAccess::CopyDest, ERHIAccess::SRVMask));
	RHICmdList.Transition(FRHITransitionInfo(SrcTex, ERHIAccess::CopySrc, ERHIAccess::Present));

	const uint64 Seq = ++NextFrameSeq;
	RHICmdList.EnqueueLambda([Fence = Publisher->Fence, Seq](FRHICommandListImmediate& ExecutingCmdList)
	{
		GetID3D12DynamicRHI()->RHISignalManualFence(ExecutingCmdList, Fence, Seq);
	});
	RHICmdList.ImmediateFlush(EImmediateFlushType::DispatchToRHIThread);

	{
		FScopeLock Lock(&Publisher->SlotLock);
		Slots[WriteSlot].PendingFrameSeq = Seq;
		Slots[WriteSlot].bPending = true;
	}
	LastWriteSlot = static_cast<uint32>(WriteSlot);
	Publisher->PictureQueued->Trigger();
#endif
}
