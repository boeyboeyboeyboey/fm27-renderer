#pragma once

#include "CoreMinimal.h"
#include "RHI.h"
#include "RHIResources.h"

class FViewport;
struct FFM27SharedVideoBlock;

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

private:
	void OnViewportRendered(FViewport* Viewport);
	bool EnsureMapping();
	void CloseMapping();

	void ReleaseSharedTextures_RenderThread();
	bool CreateSharedTextures_RenderThread(uint32 Width, uint32 Height, EPixelFormat UEFormat, uint32 DxgiFormat);
	void ExportViewport_RenderThread(FRHICommandListImmediate& RHICmdList, FTextureRHIRef SrcTex);

	bool bStarted = false;
	bool bActivelyExporting = false;
	FDelegateHandle ViewportRenderedHandle;

	void* MapHandle = nullptr;
	FFM27SharedVideoBlock* VideoBlock = nullptr;

	static constexpr int32 NumSlots = 3;
	struct FExportSlot
	{
		FTextureRHIRef RHI;
		FGPUFenceRHIRef Fence;
		void* Resource = nullptr; // ID3D12Resource*
		void* SharedHandle = nullptr; // HANDLE
		bool bPending = false;
		uint64 PendingFrameSeq = 0;
	};

	FExportSlot Slots[NumSlots];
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
