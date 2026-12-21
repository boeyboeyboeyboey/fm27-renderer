#include "FM27SharedVideoExporter.h"
#include "FM27SharedVideoSchema.h"
#include "FM27LiveBridgeModule.h"

#include "Engine/GameViewportClient.h"
#include "HAL/PlatformMisc.h"
#include "HAL/PlatformProcess.h"
#include "RenderingThread.h"
#include "UnrealClient.h"

#if PLATFORM_WINDOWS
#include "ID3D12DynamicRHI.h"
#include "Windows/AllowWindowsPlatformTypes.h"
#include <windows.h>
#include <d3d12.h>
#include <dxgi1_4.h>
#include "Windows/HideWindowsPlatformTypes.h"
#endif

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

void FFM27SharedVideoExporter::Start()
{
#if PLATFORM_WINDOWS
	if (bStarted)
	{
		return;
	}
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
	if (!bStarted && !MapHandle && !Slots[0].Fence.IsValid())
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

	if (GIsRHIInitialized && !IsEngineExitRequested())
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

	const uint64 NowMs = GetWallMs();
	VideoBlock->Ue5Pid = static_cast<uint32>(GetCurrentProcessId());
	VideoBlock->Ue5HeartbeatMs = NowMs;

	const uint32 InjectionReq = VideoBlock->InjectionRequested;
	const uint32 ViewportVis = VideoBlock->ViewportVisible;
	const uint64 FmHb = VideoBlock->FmHeartbeatMs;
	const bool bFmFresh = (FmHb != 0) && (NowMs >= FmHb ? (NowMs - FmHb) < 3500ULL : true);

	const bool bExport = (InjectionReq != 0 && ViewportVis != 0 && bFmFresh);
	bActivelyExporting = bExport;
	if (!bExport)
	{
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

void FFM27SharedVideoExporter::ReleaseSharedTextures_RenderThread()
{
#if PLATFORM_WINDOWS
	for (int32 i = 0; i < NumSlots; ++i)
	{
		Slots[i].Fence.SafeRelease();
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
	if (!Device)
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
		Slots[i].Fence = RHICreateGPUFence(*FString::Printf(TEXT("FM27SharedVideoFence_%d"), i));
		Slots[i].bPending = false;
		Slots[i].PendingFrameSeq = 0;
	}

	ActiveWidth = Width;
	ActiveHeight = Height;
	ActiveDxgiFormat = DxgiFormat;
	++ActiveGeneration;
	LastWriteSlot = NumSlots - 1;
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

	if (Width != ActiveWidth || Height != ActiveHeight || DxgiFmt != ActiveDxgiFormat || !Slots[0].Fence.IsValid())
	{
		if (!CreateSharedTextures_RenderThread(Width, Height, SrcTex->GetDesc().Format, DxgiFmt))
		{
			return;
		}
	}

	for (int32 i = 0; i < NumSlots; ++i)
	{
		if (Slots[i].bPending && Slots[i].Fence.IsValid() && Slots[i].Fence->Poll())
		{
			if (Slots[i].PendingFrameSeq > PublishedFrameSeq)
			{
				PublishedFrameSeq = Slots[i].PendingFrameSeq;
				VideoBlock->LatestSlot = static_cast<uint32>(i);
				FPlatformMisc::MemoryBarrier();
				VideoBlock->FrameSeq = PublishedFrameSeq;
				FPlatformMisc::MemoryBarrier();
			}
			Slots[i].bPending = false;
		}
	}

	int32 WriteSlot = -1;
	for (int32 Offset = 1; Offset <= NumSlots; ++Offset)
	{
		const int32 Candidate = (static_cast<int32>(LastWriteSlot) + Offset) % NumSlots;
		if (!Slots[Candidate].bPending && static_cast<uint32>(Candidate) != VideoBlock->LatestSlot)
		{
			WriteSlot = Candidate;
			break;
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
	Slots[WriteSlot].Fence->Clear();
	RHICmdList.WriteGPUFence(Slots[WriteSlot].Fence);
	RHICmdList.ImmediateFlush(EImmediateFlushType::DispatchToRHIThread);

	Slots[WriteSlot].PendingFrameSeq = Seq;
	Slots[WriteSlot].bPending = true;
	LastWriteSlot = static_cast<uint32>(WriteSlot);
#endif
}
