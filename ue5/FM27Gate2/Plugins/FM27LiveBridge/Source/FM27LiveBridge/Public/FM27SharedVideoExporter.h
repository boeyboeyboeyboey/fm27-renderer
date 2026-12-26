#pragma once

#include "CoreMinimal.h"
#include "RHI.h"
#include "RHIResources.h"
#include "FM27SharedVideoSchema.h"

class FViewport;

/**
 * Exports UE5's post-tonemap viewport render target to triple-buffered DX12 shared textures
 * (Local\FM27_UE5_Tex_0..2) coordinated via Local\FM27_UE5_Video_v1.
 * Only copies when FM27 reports InjectionRequested != 0 && ViewportVisible != 0 with a fresh heartbeat.
 */
class FFM27SharedVideoExporter
{
public:
	FFM27SharedVideoExporter();
	~FFM27SharedVideoExporter();

	void Start();
	void Shutdown();

	bool IsRunning() const { return bStarted; }
	bool IsActivelyExporting() const { return bActivelyExporting; }
	bool IsIdling() const { return bIdleThrottled; }
	float GetActiveViewportAspect() const;

	void PublishCameraOverride(
		bool bEnableOverride,
		const FVector& CamLocCm,
		const FQuat& CamQuat,
		float VertFovDeg,
		int32 ActiveCameraMode,
		uint32 Ue5StatusFlags,
		uint8 LightingPreset,
		uint8 WeatherPreset,
		uint8 EffectiveLightingMode,
		uint8 EffectiveWeatherMode);

	bool ConsumePendingCommand(uint32& OutCommandId);
	FFM27CameraControls ReadCameraControls() const;

private:
	void OnViewportRendered(FViewport* Viewport);
	void UpdateViewportResolution(FViewport* Viewport, bool bFmFresh, bool bInjectionRequested);
	void UpdateIdleThrottle(bool bFmFresh, bool bExport);
	void UpdateScreenMessageSuppression(bool bExport);
	void RestoreEngineOverrides();
	bool EnsureMapping();
	void CloseMapping();

	void ReleaseSharedTextures_RenderThread();
	void DiscardPendingSlots_RenderThread();
	bool CreateSharedTextures_RenderThread(uint32 Width, uint32 Height, EPixelFormat UEFormat, uint32 DxgiFormat);
	void ExportViewport_RenderThread(FRHICommandListImmediate& RHICmdList, FTextureRHIRef SrcTex);

	// Hands every finished picture to FM27 (own thread, own fence)
	struct FPublisher;
	bool StartPublisher(void* D3D12Device);
	void StopPublisher();
	void PublishLoop();
	void PublishFinished();
	int32 FindFreeSlot();

	bool bStarted = false;
	bool bActivelyExporting = false;
	bool bWasExporting = false;
	int32 PostWakeSkipFrames = 0;
	bool bIdleThrottled = false;
	bool bSavedMaxFpsValid = false;
	float SavedMaxFps = 0.0f;
	float AppliedIdleFps = 0.0f;
	bool bSuppressedScreenMessages = false;
	bool bSavedScreenMessagesEnabled = true;

	FIntPoint LastViewportSize = FIntPoint::ZeroValue;
	uint32 LastDesiredWidth = 0;
	uint32 LastDesiredHeight = 0;
	int32 LastRequestedWidth = 0;
	int32 LastRequestedHeight = 0;
	double LastResizeRequestSec = 0.0;

	bool bCommandSeqSynced = false;
	uint32 LastHandledCommandSeq = 0;
	FDelegateHandle ViewportRenderedHandle;

	void* MapHandle = nullptr;
	FFM27SharedVideoBlock* VideoBlock = nullptr;

	static constexpr int32 NumSlots = 3;
	struct FExportSlot
	{
		FTextureRHIRef RHI;
		void* Resource = nullptr; // ID3D12Resource*
		void* SharedHandle = nullptr; // HANDLE
		bool bPending = false;
		uint64 PendingFrameSeq = 0;
	};

	TUniquePtr<FPublisher> Publisher;
	FExportSlot Slots[NumSlots];	// bPending and PendingFrameSeq only with the publisher's lock
	uint32 ActiveWidth = 0;
	uint32 ActiveHeight = 0;
	uint32 ActiveDxgiFormat = 0;
	uint32 ActiveGeneration = 0;
	uint32 LastWriteSlot = 0;
	uint64 PublishedFrameSeq = 0;
	uint64 NextFrameSeq = 0;
	bool bLoggedInit = false;
	bool bLoggedError = false;
};
