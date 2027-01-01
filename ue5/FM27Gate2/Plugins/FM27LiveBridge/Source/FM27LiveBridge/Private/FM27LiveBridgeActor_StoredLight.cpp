#include "FM27LiveBridgeActor.h"
#include "FM27LiveBridgeActorInternal.h"
#include "FM27LiveBridgeModule.h"

#include "Async/ParallelFor.h"
#include "ComponentRecreateRenderStateContext.h"
#include "Components/DirectionalLightComponent.h"
#include "Components/SkyAtmosphereComponent.h"
#include "Components/InstancedStaticMeshComponent.h"
#include "Components/PointLightComponent.h"
#include "Components/ReflectionCaptureComponent.h"
#include "Components/SkyLightComponent.h"
#include "Components/SpotLightComponent.h"
#include "Engine/DirectionalLight.h"
#include "Engine/MapBuildDataRegistry.h"
#include "Engine/PointLight.h"
#include "Engine/SkyLight.h"
#include "Engine/SphereReflectionCapture.h"
#include "Engine/SpotLight.h"
#include "Engine/StaticMesh.h"
#include "Engine/World.h"
#include "HAL/FileManager.h"
#include "HAL/PlatformMisc.h"
#include "HAL/PlatformTime.h"
#include "Math/PackedVector.h"
#include "Misc/FileHelper.h"
#include "Misc/Paths.h"
#include "PrecomputedVolumetricLightmap.h"
#include "Rendering/SkyAtmosphereCommonData.h"
#include "RenderingThread.h"
#include "RHICommandList.h"
#include "UObject/UObjectIterator.h"

static TAutoConsoleVariable<int32> CVarFM27StoredLight(
	TEXT("r.FM27.StoredLight"),
	1,
	TEXT("Without ray tracing: 1 = sky light, bounce light and the light on the stands come from Saved/StoredLight/<stadium>_<kind of light>.bin, calculated during the match if it does not exist yet, 0 = the same sky light everywhere, 2 = write the sun, lamps and sky of this kind of light anew for all stadiums, calculate nothing."),
	ECVF_Default);

static TAutoConsoleVariable<int32> CVarFM27StoredLamps(
	TEXT("r.FM27.StoredLamps"),
	1,
	TEXT("1 = lamps that throw no shadows are not drawn, their light on pitch, players and stands comes from the stored light too, 0 = all lamps are drawn."),
	ECVF_Default);

static TAutoConsoleVariable<int32> CVarFM27QuickLight(
	TEXT("r.FM27.QuickLight"),
	1,
	TEXT("At a ground without stored light: 1 = a rough one is calculated first and shown until the full one is there, 0 = the same sky light everywhere until then."),
	ECVF_Default);

static TAutoConsoleVariable<float> CVarFM27StandShade(
	TEXT("r.FM27.StandShade"), 2.5f,
	TEXT("Light in the shade of the stands on a clear day: 2.5 = two and a half times as much, as in match videos, 1 = as before 29 Dec 2026. Rows in the sun hardly change, pitch and players not at all. Can be changed during a match."));

/** Share of a lamp's stored power that is its direct light: none for lamps with shadows, none in rain, because the wet pitch mirrors
 *  the lamps, and on clear days and evenings only for the four far lamps (r.FM27.DayFloodlights 0). */
static float StoredLampShare(const FString& Kind, const ULightComponent* Lamp)
{
	const USpotLightComponent* Spot = Cast<USpotLightComponent>(Lamp);
	const bool bRain = Kind.EndsWith(TEXT("3")) || Kind.EndsWith(TEXT("4"));
	const bool bFarLamps = Kind == TEXT("day1") || Kind == TEXT("evening1");
	return (CVarFM27StoredLamps.GetValueOnGameThread() == 0 || Kind.IsEmpty() || bRain || !Spot || Spot->Intensity <= 0.0f || Spot->CastShadows || Spot->bUseInverseSquaredFalloff == bFarLamps)
		? 0.0f : 1.0f / FMath::Max(Spot->IndirectLightingIntensity, 0.01f);
}

int32 FM27EvenLamps();	// FM27LiveBridgeActor_Atmosphere.cpp
bool FM27GreyEvenings();	// the same file

/** The letter for the aim of the floodlights */
static const TCHAR* LampAimLetter()
{
	const int32 Aim = FM27EvenLamps();
	return Aim == 0 ? TEXT("") : (Aim == 1 ? TEXT("e") : TEXT("w"));
}

/** The kind of light as in the file names: day, evening, night or gevening (r.FM27.GreyEvenings) and the weather, with an l in front if the file also holds the direct light of lamps that are not drawn, an e
 *  or w before that if the floodlights are aimed for even light (r.FM27.EvenLamps 1 or 2), and an r before that if they shine through a low roof. */
static FString StoredLightFileKind(const FString& Kind, const TArray<TObjectPtr<ASpotLight>>& Lamps, bool bLampsThroughRoof)
{
	const bool bAny = Lamps.ContainsByPredicate([&Kind](const ASpotLight* Lamp) { return IsValid(Lamp) && StoredLampShare(Kind, Lamp->GetLightComponent()) > 0.0f; });
	const bool bFloodlights = Lamps.ContainsByPredicate([](const ASpotLight* Lamp)		// the far lamps of clear days and evenings are the same everywhere
	{
		const USpotLightComponent* Spot = IsValid(Lamp) ? Cast<USpotLightComponent>(Lamp->GetLightComponent()) : nullptr;
		return Spot && Spot->Intensity > 0.0f && Spot->bUseInverseSquaredFalloff;
	});
	return FString(bFloodlights && bLampsThroughRoof ? TEXT("r") : TEXT("")) + (bFloodlights ? LampAimLetter() : TEXT("")) + (bAny ? TEXT("l") : TEXT("")) + Kind;
}

static FString StoredLightFolder()
{
	// ProjectSavedDir() is in the user profile with -game.
	return FM27BridgeInternal::FindDataFolder(TEXT("Saved/StoredLight"), TEXT("Saved/StoredLight"));
}

static FString RoughStoredLight(const FString& Stadium, const FString& FileKind)
{
	return FPaths::Combine(StoredLightFolder(), FString::Printf(TEXT("%s_%s.rough"), *Stadium, *FileKind));
}

void AFM27LiveBridgeActor::UpdateStoredLightIfDue()
{
	const double Now = FPlatformTime::Seconds();
	if (StoredLightCalculation.IsValid() && Now - StoredLightLookedAt > 1.0)
	{
		StoredLightLookedAt = Now;
		if (!FPlatformProcess::IsProcRunning(StoredLightCalculation))
		{
			FPlatformProcess::CloseProc(StoredLightCalculation);
			StoredLightCalculating.Reset();
			if (!StoredLight || bStoredLightWithoutLamps || bStoredLightRough)
			{
				StoredLightPath.Reset();	// a file for another sun may have been replaced
				bStoredLightDue = true;
			}
		}
		else if (!StoredLight && CVarFM27QuickLight.GetValueOnGameThread() != 0
			&& FPaths::FileExists(RoughStoredLight(ActiveStadiumLabel, StoredLightFileKind(StoredLightKind, FloodLightActors, bLampsThroughRoof))))
		{
			bStoredLightDue = true;
		}
	}
	static int32 LampSetting = 1, QuickSetting = 1;
	static float ShadeSetting = CVarFM27StandShade.GetValueOnGameThread();
	if (CVarFM27StandShade.GetValueOnGameThread() != ShadeSetting)
	{
		ShadeSetting = CVarFM27StandShade.GetValueOnGameThread();
		StoredLightPath.Reset();	// the file is read again
		bStoredLightDue = true;
	}
	if (bStoredLightDue || CVarFM27StoredLight.GetValueOnGameThread() != StoredLightSetting || CVarFM27StoredLamps.GetValueOnGameThread() != LampSetting
		|| CVarFM27QuickLight.GetValueOnGameThread() != QuickSetting)
	{
		LampSetting = CVarFM27StoredLamps.GetValueOnGameThread();
		QuickSetting = CVarFM27QuickLight.GetValueOnGameThread();
		UpdateStoredLight();
	}
	// Not at once: light and weather may change a few times in a row, and a stadium has just been loaded.
	if (StoredLightMissingSince > 0.0 && Now - StoredLightMissingSince > 3.0)
	{
		StoredLightMissingSince = 0.0;
		CalculateStoredLight();
	}
}

/** Lets a separate program (src/fm27_to_ue5/stored_light/bake.cpp) work out the light that is missing here, beside the match and only
 *  in time nothing else needs. All weathers of this time of day at once: their rays are the same. */
void AFM27LiveBridgeActor::CalculateStoredLight()
{
	const FString Folder = StoredLightFolder(), Program = FPaths::Combine(Folder, TEXT("bake.exe"));
	const FString Stadium = FPaths::Combine(ActiveStadiumDir, TEXT("stadium.glb")), FileKind = StoredLightFileKind(StoredLightKind, FloodLightActors, bLampsThroughRoof);
	const FString Wanted = FString::Printf(TEXT("%s_%s"), *ActiveStadiumLabel, *FileKind);
	if (ActiveStadiumDir.IsEmpty() || StoredLightKind.IsEmpty() || StoredLightTried.Contains(Wanted) || StoredLightCalculating.Contains(Wanted))
	{
		return;
	}
	StoredLightTried.Add(Wanted);
	if (!FPaths::FileExists(Program) || !FPaths::FileExists(FPaths::Combine(Folder, TEXT("Parts"), ActiveStadiumLabel + TEXT(".parts"))))
	{
		UE_LOG(LogFM27LiveBridge, Warning, TEXT("Stored light: cannot calculate '%s', run bake_stadium.py setup first"), *ActiveStadiumLabel);
		return;
	}
	StopStoredLightCalculation();

	// Sun, lamps and sky are the same at nearly all stadiums. A low or closed roof has its own lamps in some weathers: there only
	// this weather, as the lamps of the others are not known yet.
	const bool bOwnLamps = bStadiumRoofBlocksLamps || bStadiumRoofClosed;
	const FString Lights = DescribeStoredLightLamps(), Shared = FPaths::Combine(Folder, TEXT("Kinds"), FileKind);
	FString Known, Kinds;
	if (!bOwnLamps && (!FFileHelper::LoadFileToString(Known, *(Shared + TEXT(".light"))) || !FPaths::FileExists(Shared + TEXT(".sky"))))
	{
		WriteStoredLightKind(Shared, Lights);
		Known = Lights;
	}
	if (!bOwnLamps && Known == Lights)
	{
		FString TimeOfDay = StoredLightKind.LeftChop(1);
		TimeOfDay.RemoveFromStart(TEXT("g"));		// grey evenings, see below
		for (int32 Weather = 1; Weather <= 5; ++Weather)
		{
			FString Kind = FString::Printf(TEXT("%s%d"), *TimeOfDay, Weather);
			if (TimeOfDay == TEXT("evening") && Weather >= 2 && Weather <= 4 && FM27GreyEvenings())
			{
				Kind = TEXT("g") + Kind;
			}
			// The other weathers of this time of day: clear evenings, and days, are lit by the far lamps, which have only one aim
			const FString Aimed = !Kind.StartsWith(TEXT("day")) && Kind != TEXT("evening1") ? LampAimLetter() : TEXT("");
			if (Kind == StoredLightKind)
			{
				Kind = FileKind;
			}
			else if (CVarFM27StoredLamps.GetValueOnGameThread() != 0 && FPaths::FileExists(FPaths::Combine(Folder, TEXT("Kinds"), Aimed + TEXT("l") + Kind + TEXT(".light"))))
			{
				Kind = Aimed + TEXT("l") + Kind;
			}
			else
			{
				Kind = Aimed + Kind;
			}
			const FString Input = FPaths::Combine(Folder, TEXT("Kinds"), Kind);
			if (Kind == FileKind || (FPaths::FileExists(Input + TEXT(".light")) && FPaths::FileExists(Input + TEXT(".sky"))
				&& !FPaths::FileExists(FPaths::Combine(Folder, FString::Printf(TEXT("%s_%s.bin"), *ActiveStadiumLabel, *Kind)))))
			{
				Kinds += (Kinds.IsEmpty() ? TEXT("") : TEXT(",")) + Kind;
				StoredLightCalculating.Add(FString::Printf(TEXT("%s_%s"), *ActiveStadiumLabel, *Kind));
			}
		}
	}
	else
	{
		WriteStoredLightKind(FPaths::Combine(Folder, TEXT("Kinds"), Wanted), Lights);
		Kinds = TEXT("own:") + FileKind;
		StoredLightCalculating.Add(Wanted);
	}
	WriteStoredLightCrowd(FPaths::Combine(Folder, ActiveStadiumLabel + TEXT(".crowd")));
	const int32 Threads = FMath::Clamp(FPlatformMisc::NumberOfCoresIncludingHyperthreads() / 3, 2, 4);
	// First a rough one of the light that is wanted now, unless there is already something to look at.
	const bool bRoughFirst = CVarFM27QuickLight.GetValueOnGameThread() != 0 && !StoredLight;
	const FString Rough = bRoughFirst ? FString::Printf(TEXT("quick:%s%s "), Kinds.StartsWith(TEXT("own:")) ? TEXT("own:") : TEXT(""), *FileKind) : FString();
	if (bRoughFirst && IFileManager::Get().Delete(*RoughStoredLight(ActiveStadiumLabel, FileKind), false, false, true))
	{
		StoredLightPath.Reset();	// one that is there and not shown did not fit, the new one has the same name
	}
	const FString Arguments = FString::Printf(TEXT("\"%s\" \"%s\" \"%s\" %d %s%s"), *Folder, *ActiveStadiumLabel, *FPaths::ConvertRelativePathToFull(Stadium), Threads, *Rough, *Kinds);
	StoredLightCalculation = FPlatformProcess::CreateProc(*Program, *Arguments, true, true, true, nullptr, -2, nullptr, nullptr);
	StoredLightLookedAt = FPlatformTime::Seconds();
	UE_LOG(LogFM27LiveBridge, Log, TEXT("Stored light: calculating %s%s for '%s'%s"), *Rough, *Kinds, *ActiveStadiumLabel, StoredLightCalculation.IsValid() ? TEXT("") : TEXT(", but the program did not start"));
}

void AFM27LiveBridgeActor::StopStoredLightCalculation()
{
	if (StoredLightCalculation.IsValid())
	{
		if (FPlatformProcess::IsProcRunning(StoredLightCalculation))
		{
			FPlatformProcess::TerminateProc(StoredLightCalculation);
			for (const FString& Unfinished : StoredLightCalculating)
			{
				StoredLightTried.Remove(Unfinished);
			}
		}
		FPlatformProcess::CloseProc(StoredLightCalculation);
	}
	StoredLightCalculating.Reset();
}

void AFM27LiveBridgeActor::RemoveStoredLight()
{
	if (!StoredLight)
	{
		return;
	}
	FPrecomputedVolumetricLightmapData* Data = StoredLight->Data;
	StoredLight->RemoveFromScene(GetWorld() ? GetWorld()->Scene : nullptr);
	if (Data)
	{
		// Not left to the garbage collection: every load copies all that is still there, so a few quick changes took gigabytes.
		BeginReleaseResource(Data);
	}
	FlushRenderingCommands();	// the render thread still holds both pointers until here
	StoredLight.Reset();
	StoredLampShareOnGrass = 0.0f;
	StoredLightRegistry = nullptr;
}

/** More of the stored light where the stands are. The file holds the light of sky, bounce and lamps, not of the sun, so rows in the sun hardly
	change. Over the pitch and up to the boards the factor is 1. No place is raised above 60% of the light in the open:
	a mast or the front of a roof stand under the open sky and keep what they have. False if the file
	has no light over the pitch to compare with: then nothing changes. */
static bool LiftStands(FPrecomputedVolumetricLightmapData& Data, const FBox& Room, float Factor)
{
	constexpr int32 Points = 5;		// a brick has 4 steps and one more point on its far side
	const FIntVector Cells = Data.IndirectionTextureDimensions, Texels = Data.BrickDataDimensions, Slots = Texels / Points;
	const FVector CellSize = Room.GetSize() / FVector(Cells);
	const uint8* Read = Data.IndirectionTexture.Data.GetData();
	FFloat3Packed* Light = reinterpret_cast<FFloat3Packed*>(Data.BrickData.AmbientVector.Data.GetData());
	// Every brick once, whichever of its cells still shows it: small bricks lie over parts of the large ones, often over their first cell.
	struct FBrick { FIntVector Slot; FIntVector Cell; int32 Size; };
	TArray<FBrick> Bricks;
	TBitArray<> Known(false, Slots.X * Slots.Y * Slots.Z);
	for (int32 Z = 0; Z < Cells.Z; ++Z)
	{
		for (int32 Y = 0; Y < Cells.Y; ++Y)
		{
			for (int32 X = 0; X < Cells.X; ++X, Read += 4)
			{
				const int32 Size = Read[3];		// in cells
				const int32 Index = Read[0] + Slots.X * (Read[1] + Slots.Y * Read[2]);
				if (Size == 0 || Read[0] >= Slots.X || Read[1] >= Slots.Y || Read[2] >= Slots.Z || Known[Index])
				{
					continue;
				}
				Known[Index] = true;
				Bricks.Add({ FIntVector(Read[0], Read[1], Read[2]), FIntVector(X / Size, Y / Size, Z / Size) * Size, Size });
			}
		}
	}
	auto Brightness = [](const FFloat3Packed& Point) { return Point.ToLinearColor().GetLuminance(); };
	// The light in the open: the mean over the pitch or, in a nearly closed bowl whose pitch lies in the shade, nearly the brightest above the roofs.
	double Pitch = 0.0;
	int32 Places = 0;
	TArray<float> Above;
	for (const FBrick& Brick : Bricks)
	{
		const FVector Middle = Room.Min + (FVector(Brick.Cell) + Brick.Size * 0.5) * CellSize;
		const bool bPitch = FMath::Abs(Middle.X) < 4500.0 && FMath::Abs(Middle.Y) < 2800.0 && Middle.Z > 500.0 && Middle.Z < 2500.0;
		const bool bAbove = FMath::Max(FMath::Abs(Middle.X) - 5900.0, FMath::Abs(Middle.Y) - 4000.0) > 500.0 && Middle.Z > Room.Min.Z + 0.8 * Room.GetSize().Z;
		if (bPitch || bAbove)
		{
			const FIntVector At = Brick.Slot * Points + FIntVector(2);
			const float Here = Brightness(Light[At.X + int64(Texels.X) * (At.Y + int64(Texels.Y) * At.Z)]);
			if (bAbove)
			{
				Above.Add(Here);
			}
			else
			{
				Pitch += Here;
				++Places;
			}
		}
	}
	if (Places == 0)
	{
		return false;
	}
	Above.Sort();
	const float Most = 0.6f * FMath::Max(static_cast<float>(Pitch / Places), Above.IsEmpty() ? 0.0f : Above[Above.Num() * 9 / 10]);
	ParallelFor(Bricks.Num(), [&](int32 BrickIndex)
	{
		const FBrick& Brick = Bricks[BrickIndex];
		const FIntVector First = Brick.Slot * Points;
		for (int32 PY = 0; PY < Points; ++PY)
		{
			const double WorldY = Room.Min.Y + (Brick.Cell.Y + Brick.Size * PY / double(Points - 1)) * CellSize.Y;
			for (int32 PX = 0; PX < Points; ++PX)
			{
				const double WorldX = Room.Min.X + (Brick.Cell.X + Brick.Size * PX / double(Points - 1)) * CellSize.X;
				const double Outside = FMath::Max(FMath::Abs(WorldX) - 5900.0, FMath::Abs(WorldY) - 4000.0);
				const float Stand = static_cast<float>(FMath::SmoothStep(0.0, 500.0, Outside));
				for (int32 PZ = 0; Stand > 0.0f && PZ < Points; ++PZ)
				{
					FFloat3Packed& Point = Light[(First.X + PX) + int64(Texels.X) * ((First.Y + PY) + int64(Texels.Y) * (First.Z + PZ))];
					const float Gain = FMath::Clamp(Most / FMath::Max(Brightness(Point), 1.0e-6f), 1.0f, Factor);
					Point = FFloat3Packed(Point.ToLinearColor() * FMath::Lerp(1.0f, Gain, Stand));
				}
			}
		}
	}, EParallelForFlags::Unbalanced);
	return true;
}

/** Sky light, bounce light and the lamps of the stands, worked out beforehand for one stadium and one kind of light, handed to the engine as its volumetric lightmap:
 *  every movable part then reads per pixel how much light reaches that place from each direction. The file holds the engine's own
 *  layout. */
void AFM27LiveBridgeActor::UpdateStoredLight()
{
	UWorld* World = GetWorld();
	USkyLightComponent* Sky = SkyLightActor ? SkyLightActor->GetLightComponent() : nullptr;
	const UDirectionalLightComponent* Sun = KeyLightActor ? Cast<UDirectionalLightComponent>(KeyLightActor->GetLightComponent()) : nullptr;
	if (!World || !World->Scene || !Sky || !Sun || World->WorldType != EWorldType::Game)
	{
		return;
	}
	bStoredLightDue = false;
	StoredLightSetting = CVarFM27StoredLight.GetValueOnGameThread();
	const FString Folder = StoredLightFolder();
	const FString FileKind = StoredLightFileKind(StoredLightKind, FloodLightActors, bLampsThroughRoof);
	const FString Path = FPaths::Combine(Folder, FString::Printf(TEXT("%s_%s.bin"), *ActiveStadiumLabel, *FileKind));
	const FVector ToSun = (Sun->Intensity > 0.0f) ? -Sun->GetDirection() : FVector::ZeroVector;
	if (StoredLightSetting == 2 && !StoredLightKind.IsEmpty())
	{
		WriteStoredLightKind(FPaths::Combine(Folder, TEXT("Kinds"), FileKind), DescribeStoredLightLamps());
	}

	// Made for another sun (more than 8 degrees away), its light would come from the wrong side.
	auto SameSun = [&ToSun](const FVector& Other)
	{
		return Other.IsNearlyZero() == ToSun.IsNearlyZero() && (ToSun.IsNearlyZero() || FVector::DotProduct(Other, ToSun) > 0.99);
	};
	FString Wanted = (StoredLightSetting != 0 && !StoredLightKind.IsEmpty() && FPaths::FileExists(Path)) ? Path : FString();
	bStoredLightWithoutLamps = false;
	if (Wanted.IsEmpty() && StoredLightSetting == 1 && FileKind != StoredLightKind)
	{
		// Until the file with the lamps is calculated, the one without them will do, and all lamps are drawn.
		// Never the one of the other aim: its bounced light would keep the patches, and with it there no rough one is calculated.
		const bool bAimed = FileKind.Contains(TEXT("e") + StoredLightKind) || FileKind.Contains(TEXT("el") + StoredLightKind);
		const FString Without = FPaths::Combine(Folder, FString::Printf(TEXT("%s_%s%s.bin"), *ActiveStadiumLabel, bAimed ? TEXT("e") : TEXT(""), *StoredLightKind));
		bStoredLightWithoutLamps = FPaths::FileExists(Without);
		Wanted = bStoredLightWithoutLamps ? Without : Wanted;
	}
	bStoredLightRough = false;
	if (Wanted.IsEmpty() && StoredLightSetting == 1 && !StoredLightKind.IsEmpty() && CVarFM27QuickLight.GetValueOnGameThread() != 0)
	{
		const FString Rough = RoughStoredLight(ActiveStadiumLabel, FileKind);
		bStoredLightRough = FPaths::FileExists(Rough);
		Wanted = bStoredLightRough ? Rough : Wanted;
	}
	StoredLightMissingSince = 0.0;
	if (StoredLightSetting != 1)
	{
		StopStoredLightCalculation();
	}
	if (Wanted == StoredLightPath && SameSun(StoredLightToSun))
	{
		if ((!StoredLight || bStoredLightWithoutLamps || bStoredLightRough) && StoredLightSetting == 1)
		{
			StoredLightMissingSince = FPlatformTime::Seconds();
		}
		return;	// also for a file that did not fit: it is read again only when something changes
	}
	const bool bHad = StoredLight.IsValid();
	RemoveStoredLight();
	StoredLightPath = Wanted;
	StoredLightToSun = ToSun;

	struct FHeader { int32 Magic; FIntVector Cells; FIntVector Texels; int32 Bricks; FVector3f Min; FVector3f Max; FVector3f ToSun; };
	static_assert(sizeof(FHeader) == 68);
	TArray64<uint8> File;
	bool bLoaded = !Wanted.IsEmpty() && FFileHelper::LoadFileToArray(File, *Wanted) && File.Num() > static_cast<int64>(sizeof(FHeader));
	if (bLoaded)
	{
		const FHeader& Head = *reinterpret_cast<const FHeader*>(File.GetData());
		const int64 Cells = int64(Head.Cells.X) * Head.Cells.Y * Head.Cells.Z, Texels = int64(Head.Texels.X) * Head.Texels.Y * Head.Texels.Z;
		const int64 Rest = File.Num() - static_cast<int64>(sizeof(FHeader)) - Cells * 4 - Texels * 33;	// files with the light of lamps end with its share on the pitch
		bLoaded = Head.Magic == 0x344D4C46 && Head.Cells.GetMin() > 0 && Head.Texels.GetMin() > 0 && Head.Cells.GetMax() <= 1024 && Head.Texels.GetMax() <= 2048
			&& (Rest == 0 || Rest == sizeof(float)) && SameSun(FVector(Head.ToSun));
		if (bLoaded)
		{
			StoredLightRegistry = NewObject<UMapBuildDataRegistry>(this, NAME_None, RF_Transient);
			FPrecomputedVolumetricLightmapData& Data = StoredLightRegistry->AllocateLevelPrecomputedVolumetricLightmapBuildData(FGuid::NewGuid());
			Data.InitializeOnImport(FBox(FVector(Head.Min), FVector(Head.Max)), 4);
			const uint8* Read = File.GetData() + sizeof(FHeader);
			auto Fill = [&Read](FVolumetricLightmapDataLayer& Layer, EPixelFormat Format, int64 Bytes)
			{
				Layer.Format = Format;
				Layer.Resize(static_cast<int32>(Bytes));
				FMemory::Memcpy(Layer.Data.GetData(), Read, Bytes);
				Read += Bytes;
			};
			Data.IndirectionTextureDimensions = Head.Cells;
			Data.BrickDataDimensions = Head.Texels;
			Fill(Data.IndirectionTexture, PF_R8G8B8A8_UINT, Cells * 4);
			Fill(Data.BrickData.AmbientVector, PF_FloatR11G11B10, Texels * 4);
			for (FVolumetricLightmapDataLayer& Layer : Data.BrickData.SHCoefficients)
			{
				Fill(Layer, PF_R8G8B8A8, Texels * 4);
			}
			Fill(Data.BrickData.SkyBentNormal, PF_R8G8B8A8, Texels * 4);
			Fill(Data.BrickData.DirectionalLightShadowing, PF_G8, Texels);
			if (Rest == sizeof(float))
			{
				FMemory::Memcpy(&StoredLampShareOnGrass, Read, sizeof(float));
				StoredLampShareOnGrass = FMath::Clamp(StoredLampShareOnGrass, 0.0f, 1.0f);
			}
			const float Shade = FMath::Clamp(CVarFM27StandShade.GetValueOnGameThread(), 1.0f, 4.0f);
			if (Shade > 1.0f && StoredLightKind == TEXT("day1") && !bStadiumRoofClosed && !bStadiumIndoorLighting)
			{
				const double Started = FPlatformTime::Seconds();
				const bool bLifted = LiftStands(Data, FBox(FVector(Head.Min), FVector(Head.Max)), Shade);
				UE_LOG(LogFM27LiveBridge, Display, TEXT("[StandShade] %s: %.1f times the light in the stands, %.1f ms"), *ActiveStadiumLabel, bLifted ? Shade : 1.0f, (FPlatformTime::Seconds() - Started) * 1000.0);
			}
			Data.FinalizeImport();
			StoredLight = MakeShared<FPrecomputedVolumetricLightmap>();
			StoredLight->AddToScene(World->Scene, StoredLightRegistry, &Data, true);
			StoredLightToSun = FVector(Head.ToSun);
			if (!bStoredLightRough)
			{
				StoredLightTried.Remove(FPaths::GetBaseFilename(Wanted));	// may be calculated again if the file goes or the sun moves
			}
			IFileManager::Get().SetTimeStamp(*Wanted, FDateTime::UtcNow());	// the calculator removes what was not used for longest
		}
	}
	if ((!bLoaded || bStoredLightWithoutLamps || bStoredLightRough) && StoredLightSetting == 1)
	{
		StoredLightMissingSince = FPlatformTime::Seconds();
	}
	ShowStandLamps();
	if (bLoaded || bHad)
	{
		// The volume holds the sky's light too. A stationary sky light with shadows takes its share per place from the volume, which
		// says none, so only its reflections are left.
		Sky->CastShadows = bLoaded;
		Sky->Mobility = bLoaded ? EComponentMobility::Stationary : EComponentMobility::Movable;
		// Parts choose their shader when they enter the scene.
		TArray<UActorComponent*> Parts = { Sky };
		for (UPrimitiveComponent* Part : TObjectRange<UPrimitiveComponent>())
		{
			if (Part->GetWorld() == World)
			{
				Parts.Add(Part);
			}
		}
		FGlobalComponentRecreateRenderStateContext RecreateParts(Parts);
		if (bStadiumRoofBlocksLamps || bStadiumRoofClosed)
		{
			// A lamp only shades parts that were there before it (r.Visibility.LocalLightPrimitiveInteraction with MegaLights in
			// the project), so the lamps enter again, at the end of this frame. Elsewhere their shadows do not show.
			for (ASpotLight* Lamp : FloodLightActors)
			{
				Lamp->GetLightComponent()->MarkRenderStateDirty();
			}
		}
	}
	UE_LOG(LogFM27LiveBridge, Log, TEXT("Stored light: %s"), bLoaded ? *StoredLightPath : *FString::Printf(TEXT("none for '%s' %s"), *ActiveStadiumLabel, *FileKind));
}

/** The stand lamps are only needed without stored light, except indoors. The same goes for floodlights without shadows, whose direct
 *  light is in the file: half of them on dry evenings and nights, all four on clear days and evenings. */
void AFM27LiveBridgeActor::ShowStandLamps()
{
	for (const APointLight* Lamp : StandCanopyLightActors)
	{
		if (IsValid(Lamp))
		{
			Lamp->GetLightComponent()->SetVisibility(bStadiumIndoorLighting || !StoredLight);
		}
	}
	// At night skin and grass would lose half their gloss with half the lamps, so the ones left shine for both. By day the sun does.
	float Shine = 0.0f;
	int32 Hidden = 0, Drawn = 0;
	for (const ASpotLight* Actor : FloodLightActors)
	{
		if (ULightComponent* Lamp = IsValid(Actor) ? Actor->GetLightComponent() : nullptr; Lamp && Lamp->Intensity > 0.0f)
		{
			const bool bHide = StoredLampShareOnGrass > 0.0f && StoredLampShare(StoredLightKind, Lamp) > 0.0f;	// only if their light is in the file
			Lamp->SetVisibility(!bHide);
			(bHide ? Hidden : Drawn) += 1;
			Shine = Lamp->CastShadows ? Shine : Lamp->SpecularScale;	// never changed on a lamp without shadows
		}
	}
	for (const ASpotLight* Actor : FloodLightActors)
	{
		if (ULightComponent* Lamp = IsValid(Actor) ? Actor->GetLightComponent() : nullptr; Lamp && Lamp->Intensity > 0.0f && Lamp->CastShadows && Shine > 0.0f)
		{
			Lamp->SetSpecularScale(Shine * (Hidden + Drawn) / Drawn);
		}
	}
}

/** Light of the sun on level ground right below it, in lux, reddened by the air as in the picture */
FLinearColor FM27KeyLightOnGround(const UDirectionalLightComponent& Sun, const USkyAtmosphereComponent* Air)
{
	return Sun.GetColoredLightBrightness() * ((Air && Sun.IsUsedAsAtmosphereSunLight()) ? FAtmosphereSetup(*Air).GetTransmittanceAtGroundLevel(-Sun.GetDirection()) : FLinearColor::White);
}

/** Sun (and the strength of the stand lamps) and lamps as they are now, one line each, for the calculation. */
FString AFM27LiveBridgeActor::DescribeStoredLightLamps() const
{
	const UDirectionalLightComponent* Sun = Cast<UDirectionalLightComponent>(KeyLightActor->GetLightComponent());
	const FVector ToSun = -Sun->GetDirection();
	const FLinearColor SunLux = FM27KeyLightOnGround(*Sun, SkyAtmosphereComp);
	FString Text = FString::Printf(TEXT("%.5f %.5f %.5f %.1f %.1f %.1f %d %.1f\n"), ToSun.X, ToSun.Y, ToSun.Z, SunLux.R, SunLux.G, SunLux.B, Sun->CastShadows ? 1 : 0, StandLampLux);
	const bool bShares = StoredLightFileKind(StoredLightKind, FloodLightActors, bLampsThroughRoof) != StoredLightKind;
	auto AddLamp = [this, &Text, bShares](const ALight* Actor)
	{
		const UPointLightComponent* Lamp = IsValid(Actor) ? Cast<UPointLightComponent>(Actor->GetLightComponent()) : nullptr;
		if (!Lamp || Lamp->Intensity <= 0.0f)
		{
			return;
		}
		// Candela, or lux for lamps without inverse square falloff.
		const FLinearColor Power = Lamp->GetColoredLightBrightness() * (Lamp->IndirectLightingIntensity * (Lamp->bUseInverseSquaredFalloff ? 1.0e-4f : 1.0f));
		const USpotLightComponent* Spot = Cast<USpotLightComponent>(Lamp);
		const FVector At = Lamp->GetComponentLocation(), Aim = Lamp->GetForwardVector();
		Text += FString::Printf(TEXT("%.0f %.0f %.0f %.5f %.5f %.5f %.0f %.5f %.5f %.1f %.1f %.1f %d %.3f %d %d%s\n"), At.X, At.Y, At.Z, Aim.X, Aim.Y, Aim.Z, Lamp->AttenuationRadius,
			Spot ? FMath::Cos(FMath::DegreesToRadians(Spot->InnerConeAngle)) : -2.0f, Spot ? FMath::Cos(FMath::DegreesToRadians(Spot->OuterConeAngle)) : -3.0f,
			Power.R, Power.G, Power.B, Lamp->bUseInverseSquaredFalloff ? 1 : 0, Lamp->LightFalloffExponent, Lamp->bUseInverseSquaredFalloff && Spot && !bLampsThroughRoof ? 1 : 0, Lamp->IESTexture ? 1 : 0,
			bShares ? *FString::Printf(TEXT(" %.4f"), StoredLampShare(StoredLightKind, Lamp)) : TEXT(""));
	};
	for (const ASpotLight* Lamp : FloodLightActors)
	{
		AddLamp(Lamp);
	}
	if (bStadiumIndoorLighting)
	{
		for (const APointLight* Lamp : StandCanopyLightActors)
		{
			AddLamp(Lamp);
		}
	}
	return Text;
}

/** One kind of light for the calculation: sun and lamps (.light) and the captured sky (.sky). */
void AFM27LiveBridgeActor::WriteStoredLightKind(const FString& Path, const FString& Lights) const
{
	const USkyLightComponent* Sky = SkyLightActor->GetLightComponent();
	FFileHelper::SaveStringToFile(Lights, *(Path + TEXT(".light")), FFileHelper::EEncodingOptions::ForceAnsi);
	FlushRenderingCommands();
	if (const FTexture* SkyTexture = Sky->GetProcessedSkyTexture())
	{
		// 16 x 16 per cube side, in the light's own units.
		const FLinearColor Tint = FLinearColor(Sky->GetLightColor()) * Sky->Intensity;
		TArray<FVector3f> Cells;
		Cells.SetNumZeroed(6 * 16 * 16);
		ENQUEUE_RENDER_COMMAND(FM27ReadSky)([SkyTexture, &Cells](FRHICommandListImmediate& RHICmdList)
		{
			const int32 Size = SkyTexture->GetSizeX();
			for (int32 Face = 0; Face < 6 && Size >= 16; ++Face)
			{
				TArray<FFloat16Color> Pixels;
				RHICmdList.ReadSurfaceFloatData(SkyTexture->TextureRHI, FIntRect(0, 0, Size, Size), Pixels, static_cast<ECubeFace>(Face), 0, 0);
				for (int32 Pixel = 0; Pixel < Pixels.Num(); ++Pixel)
				{
					const int32 Cell = Face * 256 + (Pixel / Size) * 16 / Size * 16 + (Pixel % Size) * 16 / Size;
					Cells[Cell] += FVector3f(Pixels[Pixel].R.GetFloat(), Pixels[Pixel].G.GetFloat(), Pixels[Pixel].B.GetFloat()) * (256.0f / (Size * Size));
				}
			}
		});
		FlushRenderingCommands();
		for (FVector3f& Cell : Cells)
		{
			Cell *= FVector3f(Tint.R, Tint.G, Tint.B);
		}
		FFileHelper::SaveArrayToFile(TArrayView<const uint8>(reinterpret_cast<const uint8*>(Cells.GetData()), Cells.Num() * sizeof(FVector3f)), *(Path + TEXT(".sky")));
	}
}

/** Where people sit, for the calculation: eight corners per person. */
void AFM27LiveBridgeActor::WriteStoredLightCrowd(const FString& Path) const
{
	TArray<FVector3f> Corners;
	if (CrowdSpectatorISM && CrowdSpectatorISM->GetStaticMesh() && CrowdSpectatorISM->GetInstanceCount() > 0)
	{
		const FBox Body = CrowdSpectatorISM->GetStaticMesh()->GetBoundingBox();
		for (int32 Index = 0; Index < CrowdSpectatorISM->GetInstanceCount(); ++Index)
		{
			FTransform At;
			CrowdSpectatorISM->GetInstanceTransform(Index, At, true);
			for (int32 Corner = 0; Corner < 8; ++Corner)
			{
				Corners.Add(FVector3f(At.TransformPosition(FVector((Corner & 1) ? Body.Max.X : Body.Min.X, (Corner & 2) ? Body.Max.Y : Body.Min.Y, (Corner & 4) ? Body.Max.Z : Body.Min.Z))));
			}
		}
	}
	FFileHelper::SaveArrayToFile(TArrayView<const uint8>(reinterpret_cast<const uint8*>(Corners.GetData()), Corners.Num() * sizeof(FVector3f)), *Path);
}
