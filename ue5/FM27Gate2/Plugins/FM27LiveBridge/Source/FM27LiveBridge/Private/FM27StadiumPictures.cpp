#include "FM27StadiumPictures.h"

#include "Async/ParallelFor.h"
#include "Components/StaticMeshComponent.h"
#include "Dom/JsonObject.h"
#include "Engine/Engine.h"
#include "Engine/Texture2D.h"
#include "FM27BlockPack.h"
#include "FM27LiveBridgeModule.h"
#include "HAL/IConsoleManager.h"
#include "IImageWrapper.h"
#include "IImageWrapperModule.h"
#include "ImageUtils.h"
#include "HAL/PlatformTime.h"
#include "Materials/MaterialInstanceDynamic.h"
#include "Modules/ModuleManager.h"
#include "RenderingThread.h"
#include "TextureResource.h"
#include "glTFRuntimeAsset.h"
#include "glTFRuntimeParser.h"

#include <atomic>

static TAutoConsoleVariable<int32> CVarFM27GroundMemory(
	TEXT("r.FM27.GroundMemory"), 2,
	TEXT("Pictures of a ground: 2 = on the graphics card only, large ones packed to a quarter where a ground has more than 1 GB of them, 1 = on the graphics card only, ")
	TEXT("0 = also a second time in main memory, as before 27 Dec 2026. Counts from the next ground that is loaded."));

static TAutoConsoleVariable<int32> CVarFM27QuickPictures(
	TEXT("r.FM27.QuickPictures"), 1,
	TEXT("Pictures of a ground: 1 = read and shrunk on all cores, many at a time, 0 = one after the other by the loader itself, as before 27 Dec 2026. The same pictures come out. ")
	TEXT("Counts from the next ground that is loaded."));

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

	// The ground whose pictures are prepared ahead, everything below only on the game thread. The loader asks for them roughly in the order of the
	// materials, so whenever one is missing it is made together with those after it.
	std::atomic<const FglTFRuntimeParser*> PrepareFor{nullptr};
	struct FPicture { int32 Texture = 0; int32 Image = 0; bool bColour = false; bool bMade = false; };
	TArray<FPicture> Pictures;
	TMap<int32, TArray<FglTFRuntimeMipMap>> Ready;
	int64 ReadyBytes = 0;
	int32 PreparedPictures = 0;
	double PrepareSeconds = 0.0;

	/** Unpacked size with the smaller copies, from the first bytes of a PNG. Other kinds count as nothing. */
	int64 SizeInPng(const TArray64<uint8>& File)
	{
		if (File.Num() <= 24 || File[1] != 'P' || File[2] != 'N' || File[3] != 'G')
		{
			return 0;
		}
		const auto Number = [&File](int32 At) { return (int64(File[At]) << 24) | (int64(File[At + 1]) << 16) | (int64(File[At + 2]) << 8) | int64(File[At + 3]); };
		return Number(16) * Number(20) * 4 * 4 / 3;
	}

	int64 BytesOf(const TArray<FglTFRuntimeMipMap>& Mips)
	{
		int64 Bytes = 0;
		for (const FglTFRuntimeMipMap& Mip : Mips) { Bytes += Mip.Pixels.Num(); }
		return Bytes;
	}

	/** Which pictures the materials use and whether they hold colours, which are shrunk in linear light (FglTFRuntimeParser::LoadMaterial_Internal). */
	void ListPictures(FglTFRuntimeParser& Parser)
	{
		Pictures.Reset();
		const TArray<TSharedPtr<FJsonValue>>* Materials = nullptr;
		const TArray<TSharedPtr<FJsonValue>>* Textures = nullptr;
		const TSharedPtr<FJsonObject> Root = Parser.GetJsonRoot();
		if (!Root.IsValid() || !Root->TryGetArrayField(TEXT("materials"), Materials) || !Root->TryGetArrayField(TEXT("textures"), Textures))
		{
			return;
		}
		TMap<int32, int32> Where;
		TSet<int32> Both;
		const auto Add = [Textures, &Where, &Both](const TSharedPtr<FJsonObject>& Owner, const TCHAR* Slot, bool bColour)
		{
			const TSharedPtr<FJsonObject>* Use = nullptr;
			int32 Texture = INDEX_NONE, Image = INDEX_NONE;
			if (!Owner.IsValid() || !Owner->TryGetObjectField(Slot, Use) || !(*Use)->TryGetNumberField(TEXT("index"), Texture) || !Textures->IsValidIndex(Texture))
			{
				return;
			}
			const TSharedPtr<FJsonObject> Entry = (*Textures)[Texture]->AsObject();
			if (const int32* At = Where.Find(Texture))
			{
				if (Pictures[*At].bColour != bColour) { Both.Add(Texture); }
			}
			else if (Entry.IsValid() && Entry->TryGetNumberField(TEXT("source"), Image))
			{
				Where.Add(Texture, Pictures.Add({Texture, Image, bColour}));
			}
		};
		const auto Child = [](const TSharedPtr<FJsonObject>& Owner, const TCHAR* Name)
		{
			const TSharedPtr<FJsonObject>* Found = nullptr;
			return Owner.IsValid() && Owner->TryGetObjectField(Name, Found) ? *Found : TSharedPtr<FJsonObject>();
		};
		for (const TSharedPtr<FJsonValue>& Value : *Materials)
		{
			const TSharedPtr<FJsonObject> Material = Value->AsObject();
			const TSharedPtr<FJsonObject> Pbr = Child(Material, TEXT("pbrMetallicRoughness"));
			Add(Pbr, TEXT("baseColorTexture"), true);
			Add(Pbr, TEXT("metallicRoughnessTexture"), false);
			Add(Material, TEXT("normalTexture"), false);
			Add(Material, TEXT("occlusionTexture"), false);
			Add(Material, TEXT("emissiveTexture"), true);
			Add(Child(Child(Material, TEXT("extensions")), TEXT("KHR_materials_specular")), TEXT("specularTexture"), false);
		}
		Pictures.RemoveAll([&Both](const FPicture& Picture) { return Both.Contains(Picture.Texture); });	// which use comes first is up to the loader, so it makes these
	}

	/** The same steps and results as FglTFRuntimeParser::LoadBlobToMips. Only PNG, everything else is left to the loader. */
	void ReadPicture(IImageWrapperModule& Reader, const TArray64<uint8>& File, const FPicture& Picture, TArray<FglTFRuntimeMipMap>& Mips)
	{
		const TSharedPtr<IImageWrapper> Png = Reader.DetectImageFormat(File.GetData(), File.Num()) == EImageFormat::PNG ? Reader.CreateImageWrapper(EImageFormat::PNG) : nullptr;
		TArray64<uint8> Pixels;
		if (!Png.IsValid() || !Png->SetCompressed(File.GetData(), File.Num()) || !Png->GetRaw(ERGBFormat::BGRA, 8, Pixels))
		{
			return;
		}
		const int32 Width = Png->GetWidth(), Height = Png->GetHeight();
		if (Width <= 0 || Height <= 0 || Pixels.Num() != int64(Width) * Height * 4)
		{
			return;
		}
		const int32 Count = FMath::IsPowerOfTwo(Width) && FMath::IsPowerOfTwo(Height) ? FMath::FloorLog2(FMath::Max(Width, Height)) + 1 : 1;
		const TArrayView<const FColor> Full(reinterpret_cast<const FColor*>(Pixels.GetData()), Width * Height);		// BGRA in memory, as the picture is
		Mips.Reserve(Count);
		for (int32 Index = 0; Index < Count; ++Index)
		{
			FglTFRuntimeMipMap& Mip = Mips.Emplace_GetRef(Picture.Texture, PF_B8G8R8A8, FMath::Max(Width >> Index, 1), FMath::Max(Height >> Index, 1));
			if (Index > 0)
			{
				Mip.Pixels.SetNumUninitialized(int64(Mip.Width) * Mip.Height * 4);
				FImageUtils::ImageResize(Width, Height, Full, Mip.Width, Mip.Height, TArrayView<FColor>(reinterpret_cast<FColor*>(Mip.Pixels.GetData()), Mip.Width * Mip.Height), Picture.bColour, false);
			}
		}
		Mips[0].Pixels = MoveTemp(Pixels);
	}

	void PreparePictures(FglTFRuntimeParser& Parser, int32 Texture)
	{
		const int32 First = Pictures.IndexOfByPredicate([Texture](const FPicture& Picture) { return Picture.Texture == Texture; });
		IImageWrapperModule* Reader = FModuleManager::LoadModulePtr<IImageWrapperModule>(TEXT("ImageWrapper"));
		if (First == INDEX_NONE || !Reader)
		{
			return;
		}
		const double Start = FPlatformTime::Seconds();
		TArray<FPicture> Now;
		TArray<TArray64<uint8>> Files;
		int64 Bytes = 0;
		for (int32 Index = First; Index < Pictures.Num() && Bytes < PortionBytes; ++Index)
		{
			FPicture& Picture = Pictures[Index];
			TSharedPtr<FJsonObject> Unused;
			TArray64<uint8> File;
			if (Index > First && (Picture.bMade || ReadyBytes > PortionBytes))		// what was made and never asked for must not pile up
			{
				continue;
			}
			Picture.bMade = true;
			if (Parser.LoadImageBytes(Picture.Image, Unused, File) && File.Num() > 24)		// one after the other, the file reader is not made for more
			{
				Bytes += SizeInPng(File);
				Now.Add(Picture);
				Files.Add(MoveTemp(File));
			}
		}
		TArray<TArray<FglTFRuntimeMipMap>> Made;
		Made.SetNum(Now.Num());
		ParallelFor(TEXT("FM27ReadPicture"), Now.Num(), 1, [Reader, &Now, &Files, &Made](int32 Index)
		{
			ReadPicture(*Reader, Files[Index], Now[Index], Made[Index]);
		}, EParallelForFlags::Unbalanced);
		for (int32 Index = 0; Index < Now.Num(); ++Index)
		{
			if (Made[Index].Num() > 0)
			{
				ReadyBytes += BytesOf(Made[Index]);
				Ready.Add(Now[Index].Texture, MoveTemp(Made[Index]));
				++PreparedPictures;
			}
		}
		PrepareSeconds += FPlatformTime::Seconds() - Start;
	}

	void HandPicture(TSharedRef<FglTFRuntimeParser> Parser, const int32 Texture, TSharedRef<FJsonObject>, TSharedRef<FJsonObject>, const TArray64<uint8>&,
		TArray<FglTFRuntimeMipMap>& Mips, const FglTFRuntimeImagesConfig& Config)
	{
		if (PrepareFor.load() != &Parser.Get() || !IsInGameThread() || Mips.Num() > 0 || Config.bForceHDR || Config.bVerticalFlip || Config.MaxWidth > 0 || Config.MaxHeight > 0)
		{
			return;
		}
		if (!Ready.Contains(Texture))
		{
			PreparePictures(Parser.Get(), Texture);
		}
		if (TArray<FglTFRuntimeMipMap>* Found = Ready.Find(Texture))
		{
			ReadyBytes -= BytesOf(*Found);
			Mips = MoveTemp(*Found);
			Ready.Remove(Texture);
		}
	}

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
			if (Parser.LoadImageBytes(Index, Unused, File))
			{
				Bytes += SizeInPng(File);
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
	PackSeconds = PrepareSeconds = 0.0;
	PreparedPictures = 0;
	Started = FPlatformTime::Seconds();
	const TSharedPtr<FglTFRuntimeParser> Parser = Asset.GetParser();
	if (Mode >= 2 && Parser.IsValid() && GPixelFormats[PF_BC7].Supported && GPixelFormats[PF_BC5].Supported && UnpackedBytes(*Parser) > PackAboveBytes)
	{
		static const FDelegateHandle Once = FglTFRuntimeParser::OnTextureFilterMips.AddStatic(&PackPicture);
		PackFor = Parser.Get();
	}
	if (CVarFM27QuickPictures.GetValueOnGameThread() != 0 && Parser.IsValid())
	{
		static const FDelegateHandle Once = FglTFRuntimeParser::OnTextureMips.AddStatic(&HandPicture);
		ListPictures(*Parser);
		PrepareFor = Parser.Get();
		bPrepares = true;
	}
}

FFM27StadiumPictures::~FFM27StadiumPictures()
{
	PackFor = nullptr;
	PrepareFor = nullptr;
	Pictures.Empty();
	Ready.Empty();
	ReadyBytes = 0;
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
	if (GEngine && Mode > 0)
	{
		// The reader holds the whole file and a second copy of all shapes until the next clean-up, which can be a minute away
		GEngine->ForceGarbageCollection(true);
	}
	UE_LOG(LogFM27LiveBridge, Log, TEXT("[Ground] %s: %.2f GB of pictures let go in main memory, %d packed from %.2f to %.2f GB in %.1f s, %d prepared in %.1f s, all in %.1f s"),
		*Label, ReleasedBytes / 1073741824.0, PackedPictures, PackedFromBytes / 1073741824.0, PackedToBytes / 1073741824.0, PackSeconds,
		PreparedPictures, PrepareSeconds, FPlatformTime::Seconds() - Started);
}
