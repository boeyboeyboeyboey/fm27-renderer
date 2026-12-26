#include "FM27StadiumPictures.h"

#include "Async/ParallelFor.h"
#include "Components/StaticMeshComponent.h"
#include "Dom/JsonObject.h"
#include "Engine/Engine.h"
#include "Engine/Texture2D.h"
#include "FM27BlockPack.h"
#include "FM27LiveBridgeModule.h"
#include "HAL/IConsoleManager.h"
#include "HAL/PlatformTime.h"
#include "Materials/MaterialInstanceDynamic.h"
#include "RenderingThread.h"
#include "TextureResource.h"
#include "glTFRuntimeAsset.h"
#include "glTFRuntimeParser.h"

#include <atomic>

static TAutoConsoleVariable<int32> CVarFM27GroundMemory(
	TEXT("r.FM27.GroundMemory"), 2,
	TEXT("Pictures of a ground: 2 = on the graphics card only, large ones packed to a quarter where a ground has more than 1 GB of them, 1 = on the graphics card only, ")
	TEXT("0 = also a second time in main memory, as before 27 Dec 2026. Counts from the next ground that is loaded."));

namespace
{
	constexpr int64 PackAboveBytes = 1ll << 30;	// of all pictures of a ground, unpacked with their smaller copies. 42 of 386 grounds
	constexpr int32 PackFromPixels = 1024;		// the longer side
	constexpr int64 PortionBytes = 256ll << 20;

	// The ground whose pictures are packed. Faces and kits are read by other threads at the same time, with readers of their own
	std::atomic<const FglTFRuntimeParser*> PackFor{nullptr};
	int32 PackedPictures = 0;
	int64 PackedFromBytes = 0, PackedToBytes = 0;
	double PackSeconds = 0.0;

	/** Unpacked size with the smaller copies, from the first bytes of each PNG. Other kinds count as nothing. */
	int64 UnpackedBytes(FglTFRuntimeParser& Parser)
	{
		const TArray<TSharedPtr<FJsonValue>>* Images = nullptr;
		if (!Parser.GetJsonRoot().IsValid() || !Parser.GetJsonRoot()->TryGetArrayField(TEXT("images"), Images))
		{
			return 0;
		}
		int64 Bytes = 0;
		for (int32 Index = 0; Index < Images->Num(); ++Index)
		{
			TSharedPtr<FJsonObject> Unused;
			TArray64<uint8> File;
			if (Parser.LoadImageBytes(Index, Unused, File) && File.Num() > 24 && File[1] == 'P' && File[2] == 'N' && File[3] == 'G')
			{
				const auto Number = [&File](int32 At) { return (int64(File[At]) << 24) | (int64(File[At + 1]) << 16) | (int64(File[At + 2]) << 8) | int64(File[At + 3]); };
				Bytes += Number(16) * Number(20) * 4 * 4 / 3;
			}
		}
		return Bytes;
	}

	void PackPicture(TSharedRef<FglTFRuntimeParser> Parser, TArray<FglTFRuntimeMipMap>& Mips, const FglTFRuntimeImagesConfig& Config)
	{
		if (PackFor.load() != &Parser.Get() || Mips.Num() < 3 || FMath::Max(Mips[0].Width, Mips[0].Height) < PackFromPixels || (Mips[0].Width | Mips[0].Height) & 3)
		{
			return;
		}
		for (const FglTFRuntimeMipMap& Mip : Mips)
		{
			if (Mip.PixelFormat != PF_B8G8R8A8 || Mip.Pixels.Num() != int64(Mip.Width) * Mip.Height * 4)
			{
				return;
			}
		}
		const double Start = FPlatformTime::Seconds();
		const bool bNormal = Config.Compression == TC_Normalmap;
		for (FglTFRuntimeMipMap& Mip : Mips)
		{
			const int32 Across = FM27BlockPack::BlocksAcross(Mip.Width), Down = FM27BlockPack::BlocksAcross(Mip.Height);
			TArray64<uint8> Packed;
			Packed.SetNumUninitialized(int64(Across) * Down * FM27BlockPack::BlockBytes);
			ParallelFor(TEXT("FM27PackPicture"), Down, 8, [&Mip, &Packed, Across, bNormal](int32 Row)
			{
				FM27BlockPack::PackRow(Mip.Pixels.GetData(), Mip.Width, Mip.Height, Row, bNormal, Packed.GetData() + int64(Row) * Across * FM27BlockPack::BlockBytes);
			});
			PackedFromBytes += Mip.Pixels.Num();
			PackedToBytes += Packed.Num();
			Mip.Pixels = MoveTemp(Packed);
			Mip.PixelFormat = bNormal ? PF_BC5 : PF_BC7;
		}
		++PackedPictures;
		PackSeconds += FPlatformTime::Seconds() - Start;
	}
}

FFM27StadiumPictures::FFM27StadiumPictures(UglTFRuntimeAsset& Asset)
	: Mode(CVarFM27GroundMemory.GetValueOnGameThread())
{
	check(IsInGameThread());
	PackedPictures = 0;
	PackedFromBytes = PackedToBytes = 0;
	PackSeconds = 0.0;
	const TSharedPtr<FglTFRuntimeParser> Parser = Asset.GetParser();
	if (Mode >= 2 && Parser.IsValid() && GPixelFormats[PF_BC7].Supported && GPixelFormats[PF_BC5].Supported && UnpackedBytes(*Parser) > PackAboveBytes)
	{
		static const FDelegateHandle Once = FglTFRuntimeParser::OnTextureFilterMips.AddStatic(&PackPicture);
		PackFor = Parser.Get();
	}
}

FFM27StadiumPictures::~FFM27StadiumPictures()
{
	PackFor = nullptr;
}

void FFM27StadiumPictures::Release(const UStaticMeshComponent& Smc)
{
	if (Mode <= 0)
	{
		return;
	}
	for (int32 MatIdx = 0; MatIdx < Smc.GetNumMaterials(); ++MatIdx)
	{
		const UMaterialInstanceDynamic* Mid = Cast<UMaterialInstanceDynamic>(Smc.GetMaterial(MatIdx));
		if (!Mid)
		{
			continue;
		}
		for (const FTextureParameterValue& Value : Mid->TextureParameterValues)
		{
			// Only pictures that glTFRuntime has just made, never one from a file of the project: that one is streamed from its file
			UTexture2D* Tex = Cast<UTexture2D>(Value.ParameterValue);
			FTexturePlatformData* Data = (Tex && Tex->GetPackage() == GetTransientPackage() && Tex->NeverStream && Tex->GetResource()) ? Tex->GetPlatformData() : nullptr;
			if (!Data)
			{
				continue;
			}
			// UpdateResource has already copied them for the upload. Unreal gives its own copy away only if it could read it from a file again
			// (FBulkData::CanDiscardInternalData), which is not the case here.
			for (FTexture2DMipMap& Mip : Data->Mips)
			{
				if (Mip.BulkData.IsBulkDataLoaded())
				{
					ReleasedBytes += Mip.BulkData.GetBulkDataSize();
					QueuedBytes += Mip.BulkData.GetBulkDataSize();
					Mip.BulkData.RemoveBulkData();
				}
			}
		}
	}
	// The whole ground is loaded within one frame, and nothing goes to the graphics card before that frame ends. Without this the copies for the
	// upload pile up as well: Camp Nou took 8 GB more than what stays and never finished under the 28 GB guard.
	if (QueuedBytes >= PortionBytes)
	{
		QueuedBytes = 0;
		FlushRenderingCommands();
	}
}

void FFM27StadiumPictures::Finish(const FString& Label)
{
	if (Mode <= 0)
	{
		return;
	}
	if (GEngine)
	{
		// The reader holds the whole file and a second copy of all shapes until the next clean-up, which can be a minute away
		GEngine->ForceGarbageCollection(true);
	}
	UE_LOG(LogFM27LiveBridge, Log, TEXT("[Ground] %s: %.2f GB of pictures let go in main memory, %d packed from %.2f to %.2f GB in %.1f s"),
		*Label, ReleasedBytes / 1073741824.0, PackedPictures, PackedFromBytes / 1073741824.0, PackedToBytes / 1073741824.0, PackSeconds);
}
