#include "FM27LiveBridgeActor.h"
#include "FM27LiveBridgeModule.h"
#include "FM27PoseableMeshComponent.h"
#include "FM27RealFaceLoadTask.h"

#include "Animation/Skeleton.h"
#include "CineCameraActor.h"
#include "CineCameraComponent.h"
#include "Components/DirectionalLightComponent.h"
#include "Components/ExponentialHeightFogComponent.h"
#include "Components/InstancedStaticMeshComponent.h"
#include "Components/PointLightComponent.h"
#include "Components/RectLightComponent.h"
#include "Components/SkeletalMeshComponent.h"
#include "Components/ReflectionCaptureComponent.h"
#include "Components/SkyAtmosphereComponent.h"
#include "Components/SkyLightComponent.h"
#include "Components/SpotLightComponent.h"
#include "Components/StaticMeshComponent.h"
#include "Components/VolumetricCloudComponent.h"
#include "Dom/JsonObject.h"
#include "Dom/JsonValue.h"
#include "Engine/DirectionalLight.h"
#include "Engine/ExponentialHeightFog.h"
#include "Engine/PointLight.h"
#include "Engine/PostProcessVolume.h"
#include "Engine/RectLight.h"
#include "Engine/SkeletalMesh.h"
#include "Engine/SkyLight.h"
#include "Engine/SphereReflectionCapture.h"
#include "Engine/SpotLight.h"
#include "Engine/StaticMesh.h"
#include "Engine/StaticMeshActor.h"
#include "Engine/Texture2D.h"
#include "Engine/TextureLightProfile.h"
#include "Engine/World.h"
#include "EngineUtils.h"
#include "GameFramework/PlayerController.h"
#include "HAL/FileManager.h"
#include "HAL/PlatformTime.h"
#include "Async/Async.h"
#include "Async/TaskGraphInterfaces.h"
#include "IImageWrapper.h"
#include "IImageWrapperModule.h"
#include "Materials/Material.h"
#include "Engine/TextureCube.h"
#include "Materials/MaterialInstanceDynamic.h"
#include "Materials/MaterialInterface.h"
#include "Materials/MaterialParameterCollection.h"
#include "Materials/MaterialParameterCollectionInstance.h"
#include "Misc/App.h"
#include "Misc/FileHelper.h"
#include "Misc/Paths.h"
#include "Modules/ModuleManager.h"
#include "ReferenceSkeleton.h"
#include "RenderingThread.h"
#include "RHITypes.h"
#include "Serialization/JsonReader.h"
#include "Serialization/JsonSerializer.h"
#include "StaticMeshAttributes.h"
#include "StaticMeshResources.h"
#include "TextureResource.h"
#include "XmlFile.h"

#include "glTFRuntimeAsset.h"
#include "glTFRuntimeFunctionLibrary.h"

#if WITH_EDITOR
#include "AssetCompilingManager.h"
#include "ShaderCompiler.h"
#endif
#include "FM27LiveBridgeActorInternal.h"

using namespace FM27BridgeInternal;

static TAutoConsoleVariable<float> CVarFM27GrassLowSun(
	TEXT("r.FM27.GrassLowSun"), 1.0f,
	TEXT("Grass in pictures towards a low sun: 1 = green, as in match photos, 0 = like straw, as before 28 Dec 2026. Can be changed during a match."));

static TAutoConsoleVariable<float> CVarFM27WetGrass(
	TEXT("r.FM27.WetGrass"), 1.0f,
	TEXT("Grass in rain: 1 = darker and olive with clear stripes, as in match photos, 0 = pale and shiny, as before 28 Dec 2026. Can be changed during a match."));

static TAutoConsoleVariable<float> CVarFM27NightStripes(
	TEXT("r.FM27.NightStripes"), 1.0f,
	TEXT("Mowing stripes under floodlight: 1 = as clear as on TV and in FC 27, 0 = with dark bands almost like shadows, as before 29 Dec 2026. The higher the weaker, 2 = no difference in colour. Can be changed during a match."));

static TAutoConsoleVariable<float> CVarFM27SmallSpots(
	TEXT("r.FM27.SmallSpots"), 1.0f,
	TEXT("Centre spot and penalty spots: 1 = 24 cm across, as in match photos, 0 = 46 and 38 cm, as before 29 Dec 2026. Can be changed during a match."));

static TAutoConsoleVariable<int32> CVarFM27FarTurf(
	TEXT("r.FM27.FarTurf"), 1,
	TEXT("1 = draw the grass with 8 blade layers instead of 16 in distant views, 0 = always 16."));

static TAutoConsoleVariable<int32> CVarFM27OnePassTurf(
	TEXT("r.FM27.OnePassTurf"), 1,
	TEXT("1 = one surface looks through the grass layers down to the first blade, 0 = every layer is drawn. Both show the same blades."));

static TAutoConsoleVariable<int32> CVarFM27QuickTurf(
	TEXT("r.FM27.QuickTurf"), 1,
	TEXT("1 = look for the grass blades at half as many heights and work out where they end, 0 = at every height. Only with r.FM27.OnePassTurf 1."));

static TAutoConsoleVariable<float> CVarFM27RainWater(
	TEXT("r.FM27.RainWater"), 1.0f,
	TEXT("Water on the pitch in rain: 1 = waves and drops break up what it reflects, higher = rougher water, 0 = a still mirror as before 26 Dec 2026. Can be changed during a match."));

static TAutoConsoleVariable<float> CVarFM27WaterGloss(
	TEXT("r.FM27.WaterGloss"), 0.08f,
	TEXT("How much the water on the pitch mirrors at night, 0.255 = like real water. Only with r.FM27.RainWater above 0."));

static TAutoConsoleVariable<float> CVarFM27SoftWater(
	TEXT("r.FM27.SoftWater"), 1.0f,
	TEXT("Puddles in rain under floodlights, on every kind of pitch: 1 = fine glints and a soft rim from the match camera, 0 = white flakes that looked like foam, as before 30 Dec 2026. Nothing changes by day. Only with r.FM27.RainWater above 0. Can be changed during a match."));

void AFM27LiveBridgeActor::InitializeLiveWearTexture()
{
	if (!LiveWearTex)
	{
		LiveWearTex = UTexture2D::CreateTransient(LiveWearWidth, LiveWearHeight, PF_B8G8R8A8, TEXT("T_FM27_LiveMatchWear"));
		if (LiveWearTex)
		{
			LiveWearTex->SRGB = false;
			LiveWearTex->CompressionSettings = TC_Default;
			LiveWearTex->AddressX = TA_Clamp;
			LiveWearTex->AddressY = TA_Clamp;
			LiveWearTex->NeverStream = true;
			LiveWearTex->Filter = TF_Bilinear;
			LiveWearTex->UpdateResource();
		}
	}
	if (!SlideMarkTex)
	{
		SlideMarkTex = UTexture2D::CreateTransient(SlideMarkWidth, SlideMarkHeight, PF_R8G8, TEXT("T_FM27_SlideMarks"));
		if (SlideMarkTex)
		{
			SlideMarkTex->SRGB = false;
			SlideMarkTex->AddressX = TA_Clamp;
			SlideMarkTex->AddressY = TA_Clamp;
			SlideMarkTex->NeverStream = true;
			SlideMarkTex->Filter = TF_Bilinear;
			SlideMarkTex->UpdateResource();
		}
	}
	LiveWearPixels.SetNumUninitialized(LiveWearWidth * LiveWearHeight);
	ResetMatchWear();
	BindLiveWearTextureToTurfMids();
}

void AFM27LiveBridgeActor::BindLiveWearTextureToTurfMids()
{
	for (UMaterialInstanceDynamic* Mid : { PitchSurfaceMid.Get(), TurfShellsMid.Get(), TurfClumpMid.Get() })
	{
		if (IsValid(Mid) && IsValid(LiveWearTex))
		{
			Mid->SetTextureParameterValue(TEXT("LiveWearTex"), LiveWearTex);
		}
		if (IsValid(Mid) && IsValid(SlideMarkTex))
		{
			Mid->SetTextureParameterValue(TEXT("SlideMarkTex"), SlideMarkTex);
		}
	}
}

void AFM27LiveBridgeActor::ResetMatchWear()
{
	if (LiveWearPixels.Num() != LiveWearWidth * LiveWearHeight)
	{
		LiveWearPixels.SetNumUninitialized(LiveWearWidth * LiveWearHeight);
	}
	const FColor Neutral(128, 128, 0, 0);
	for (FColor& Px : LiveWearPixels)
	{
		Px = Neutral;
	}
	LiveWearRelaxCursor = 0;
	MarkLiveWearDirty(0, 0, LiveWearWidth - 1, LiveWearHeight - 1);
	UploadLiveWearRows(0, LiveWearHeight - 1);
	ResetSlideMarks();
	BindLiveWearTextureToTurfMids();
	ResetAllPlayerSurfaceState();
	FlushRenderingCommands();
}

void AFM27LiveBridgeActor::FocusTurfClumpsAt(const FVector& WorldPosCm)
{
	UpdateTurfClumpGrid(WorldPosCm, true);
}

void AFM27LiveBridgeActor::StampLiveWearDisc(
	const FVector& WorldPosCm,
	const FVector2D& BendDir,
	float RadiusCm,
	float TrampleStrength,
	float PermanentWearStrength,
	int32& InOutDirtyMinY,
	int32& InOutDirtyMaxY)
{
	if (LiveWearPixels.Num() != LiveWearWidth * LiveWearHeight || RadiusCm <= 0.1f)
	{
		return;
	}
	const double U = (WorldPosCm.X + 5300.0) / 10600.0;
	const double V = (WorldPosCm.Y + 3950.0) / 7900.0;
	if (U < 0.0 || U > 1.0 || V < 0.0 || V > 1.0)
	{
		return;
	}
	const float Cx = static_cast<float>(U * (LiveWearWidth - 1));
	const float Cy = static_cast<float>(V * (LiveWearHeight - 1));
	const float RadX = FMath::Max(1.0f, RadiusCm * (static_cast<float>(LiveWearWidth) / 10600.0f));
	const float RadY = FMath::Max(1.0f, RadiusCm * (static_cast<float>(LiveWearHeight) / 7900.0f));

	const int32 MinX = FMath::Clamp(FMath::FloorToInt(Cx - RadX), 0, LiveWearWidth - 1);
	const int32 MaxX = FMath::Clamp(FMath::CeilToInt(Cx + RadX), 0, LiveWearWidth - 1);
	const int32 MinY = FMath::Clamp(FMath::FloorToInt(Cy - RadY), 0, LiveWearHeight - 1);
	const int32 MaxY = FMath::Clamp(FMath::CeilToInt(Cy + RadY), 0, LiveWearHeight - 1);
	if (MinX > MaxX || MinY > MaxY)
	{
		return;
	}

	const float TargetR = FMath::Clamp(128.0f + BendDir.X * 124.0f, 0.0f, 255.0f);
	const float TargetG = FMath::Clamp(128.0f + BendDir.Y * 124.0f, 0.0f, 255.0f);
	const float InvRadX = 1.0f / RadX;
	const float InvRadY = 1.0f / RadY;

	for (int32 y = MinY; y <= MaxY; ++y)
	{
		const float Dy = (static_cast<float>(y) - Cy) * InvRadY;
		FColor* RowPtr = LiveWearPixels.GetData() + y * LiveWearWidth;
		for (int32 x = MinX; x <= MaxX; ++x)
		{
			const float Dx = (static_cast<float>(x) - Cx) * InvRadX;
			const float D2 = Dx * Dx + Dy * Dy;
			if (D2 >= 1.0f)
			{
				continue;
			}
			const float Falloff = (1.0f - D2) * (1.0f - D2);
			FColor& Px = RowPtr[x];
			const float Blend = FMath::Clamp(Falloff * FMath::Max(TrampleStrength, 0.35f), 0.0f, 0.85f);
			Px.R = static_cast<uint8>(FMath::Clamp(FMath::RoundToInt(FMath::Lerp(static_cast<float>(Px.R), TargetR, Blend)), 0, 255));
			Px.G = static_cast<uint8>(FMath::Clamp(FMath::RoundToInt(FMath::Lerp(static_cast<float>(Px.G), TargetG, Blend)), 0, 255));
			const int32 NewB = FMath::Max(static_cast<int32>(Px.B), FMath::RoundToInt(Falloff * TrampleStrength * 255.0f));
			Px.B = static_cast<uint8>(FMath::Clamp(NewB, 0, 255));
			const int32 NewA = static_cast<int32>(Px.A) + FMath::RoundToInt(Falloff * PermanentWearStrength * 255.0f);
			Px.A = static_cast<uint8>(FMath::Clamp(NewA, 0, 255));
		}
	}
	MarkLiveWearDirty(MinX, MinY, MaxX, MaxY);
	InOutDirtyMinY = FMath::Min(InOutDirtyMinY, MinY);
	InOutDirtyMaxY = FMath::Max(InOutDirtyMaxY, MaxY);
}

void AFM27LiveBridgeActor::MarkLiveWearDirty(int32 MinX, int32 MinY, int32 MaxX, int32 MaxY)
{
	const int32 FirstTile = MinX / LiveWearTileWidth;
	const int32 LastTile = MaxX / LiveWearTileWidth;
	const uint64 Bits = (MAX_uint64 >> (63 - (LastTile - FirstTile))) << FirstTile;
	for (int32 Row = MinY / LiveWearTileHeight; Row <= MaxY / LiveWearTileHeight; ++Row)
	{
		LiveWearDirtyTiles[Row] |= Bits;
	}
}

// Sends the changed tiles of the rows MinY..MaxY. Each run of neighbouring tiles is one copy region.
void AFM27LiveBridgeActor::UploadLiveWearRows(int32 MinY, int32 MaxY)
{
	if (!IsValid(LiveWearTex) || LiveWearPixels.Num() != LiveWearWidth * LiveWearHeight)
	{
		return;
	}
	if (!LiveWearTex->GetResource() || !FApp::CanEverRender())
	{
		return;
	}
	MinY = FMath::Clamp(MinY, 0, LiveWearHeight - 1);
	MaxY = FMath::Clamp(MaxY, MinY, LiveWearHeight - 1);

	TArray<FUpdateTextureRegion2D, TInlineAllocator<256>> Runs;
	int32 PackX = 0;
	int32 PackY = 0;
	for (int32 Row = MinY / LiveWearTileHeight; Row <= MaxY / LiveWearTileHeight; ++Row)
	{
		uint64 Bits = LiveWearDirtyTiles[Row];
		LiveWearDirtyTiles[Row] = 0;
		while (Bits != 0)
		{
			const int32 First = static_cast<int32>(FMath::CountTrailingZeros64(Bits));
			const int32 Count = static_cast<int32>(FMath::CountTrailingZeros64(~(Bits >> First)));
			Bits = (First + Count >= 64) ? 0 : (Bits & (MAX_uint64 << (First + Count)));
			const int32 Width = Count * LiveWearTileWidth;
			if (PackX + Width > LiveWearWidth)
			{
				PackX = 0;
				PackY += LiveWearTileHeight;
			}
			Runs.Emplace(First * LiveWearTileWidth, Row * LiveWearTileHeight, PackX, PackY, Width, LiveWearTileHeight);
			PackX += Width;
		}
	}
	if (Runs.Num() == 0)
	{
		return;
	}

	const uint32 RowPitch = static_cast<uint32>(LiveWearWidth * sizeof(FColor));
	uint8* CopyBuf = new uint8[static_cast<SIZE_T>(PackY + LiveWearTileHeight) * RowPitch];
	FUpdateTextureRegion2D* Regions = new FUpdateTextureRegion2D[Runs.Num()];
	for (int32 i = 0; i < Runs.Num(); ++i)
	{
		const FUpdateTextureRegion2D& Run = Runs[i];
		Regions[i] = Run;
		for (uint32 y = 0; y < Run.Height; ++y)
		{
			FMemory::Memcpy(
				CopyBuf + (Run.SrcY + y) * RowPitch + Run.SrcX * sizeof(FColor),
				LiveWearPixels.GetData() + (Run.DestY + y) * LiveWearWidth + Run.DestX,
				Run.Width * sizeof(FColor));
		}
	}
	LiveWearTex->UpdateTextureRegions(
		0,
		Runs.Num(),
		Regions,
		RowPitch,
		sizeof(FColor),
		CopyBuf,
		[](uint8* SrcData, const FUpdateTextureRegion2D* Regions)
		{
			delete[] SrcData;
			delete[] Regions;
		});
}

// The parts of the body that can tear the pitch: both shins, both thighs with the hip. Front and Back count into Body of
// TrackPlayerSlides. A part lies on the grass while both ends are lower than their height. Soil: more or fewer patches of bare soil.
struct FSlidePart { int32 Front, Back; float FrontZCm, BackZCm, FrontRadiusCm, BackRadiusCm, Soil; };
static constexpr FSlidePart SlideParts[] = {
	{ 1, 2, 14.0f, 18.0f, 10.0f, 7.0f, 0.0f },
	{ 3, 4, 14.0f, 18.0f, 10.0f, 7.0f, 0.0f },
	{ 1, 0, 16.0f, 27.0f, 7.0f, 10.0f, -0.26f },
	{ 3, 0, 16.0f, 27.0f, 7.0f, 10.0f, -0.26f },
};
// Only a hard slide tears the pitch: this fast for this far while the body is on the grass. The one tackle in our recordings has 2 to
// 3 m/s for 0.3 m and leaves nothing. A slide on both knees is rare and always meant, so it needs less.
static TAutoConsoleVariable<float> CVarSlideMarkMinSpeed(
	TEXT("r.FM27.SlideMarkMinSpeed"), 350.0f,
	TEXT("How fast (cm/s) a player has to slide over the grass to tear it. Lower: more tackles leave a mark."), ECVF_Default);
static constexpr float KneeSlideMinSpeedCm = 250.0f;
static constexpr float SlideHardCm = 40.0f;
static constexpr float SlideEndSpeedCm = 110.0f;
static constexpr float SlideMaxSpeedCm = 1200.0f;	// faster is a jump in the data
static constexpr float SlideFullForceCm = 250.0f;	// this much faster than the limit: the deepest damage

void AFM27LiveBridgeActor::ResetSlideMarks()
{
	for (int32 i = 0; i < FM27_MAX_ENTITIES; ++i)
	{
		StopPlayerSlides(i);
	}
	SlideMarkPixels.Init(0x8080, SlideMarkWidth * SlideMarkHeight);
	UploadSlideMarks(0, 0, SlideMarkWidth - 1, SlideMarkHeight - 1);
}

void AFM27LiveBridgeActor::EndSlide(int32 EntityIndex, int32 Part)
{
	FSlideTrack& Track = SlideTracks[EntityIndex][Part];
	if (Track.bDown && (Track.bTorn || Track.DraggedCm > 20.0f))
	{
		// To set r.FM27.SlideMarkMinSpeed by real matches
		UE_LOG(LogTemp, Log, TEXT("[FM27LiveBridge] Slide: player %d part %d, %.1f m at up to %.1f m/s, %s"), EntityIndex, Part,
			Track.DraggedCm * 0.01f, Track.PeakSpeedCm * 0.01f, Track.bTorn ? TEXT("marks the pitch") : TEXT("too soft for a mark"));
	}
	Track = FSlideTrack();
}

void AFM27LiveBridgeActor::StopPlayerSlides(int32 EntityIndex)
{
	for (int32 p = 0; p < SlidePartCount; ++p)
	{
		EndSlide(EntityIndex, p);
	}
}

// Follows the parts of a player's body and tears the pitch where one slides over it hard. Body: pelvis, left knee, left ankle, right
// knee, right ankle.
void AFM27LiveBridgeActor::TrackPlayerSlides(int32 EntityIndex, const FVector (&Body)[5], float Dt)
{
	static_assert(UE_ARRAY_COUNT(SlideParts) == SlidePartCount, "one track per part");
	const FVector2D Hip(Body[0]);
	const FVector2D ShinL = FVector2D(Body[1] - Body[2]).GetSafeNormal();
	const FVector2D ShinR = FVector2D(Body[3] - Body[4]).GetSafeNormal();
	// Both shins on the grass and side by side. In a tackle one leg is stretched out, so they point apart.
	const bool bBothShins = Body[1].Z < 16.0 && Body[2].Z < 20.0 && Body[3].Z < 16.0 && Body[4].Z < 20.0 && FVector2D::DotProduct(ShinL, ShinR) > 0.7;
	const float TackleMinCm = FMath::Max(CVarSlideMarkMinSpeed.GetValueOnGameThread(), SlideEndSpeedCm);
	for (int32 p = 0; p < SlidePartCount; ++p)
	{
		const FSlidePart& Part = SlideParts[p];
		FSlideTrack& Track = SlideTracks[EntityIndex][p];
		const FVector2D Front(Body[Part.Front]);
		const FVector2D Back(Body[Part.Back]);
		const float Slack = (Track.bDown && Track.bTorn) ? 5.0f : 0.0f;	// a body bounces a little while it slides
		if (Body[Part.Front].Z > Part.FrontZCm + Slack || Body[Part.Back].Z > Part.BackZCm + Slack)
		{
			EndSlide(EntityIndex, p);
			continue;
		}
		const FVector2D Step = Track.bDown ? Front - Track.LastFront : FVector2D::ZeroVector;
		const FVector2D Way = Step.GetSafeNormal();
		const float StepCm = static_cast<float>(Step.Size());
		const float SpeedCm = StepCm / Dt;
		// In a tackle and on both knees a knee goes ahead of the hip, 17 to 44 cm in our poses. In a dive, on the belly and in a fall both
		// knees trail, 6 cm ahead at most: too little weight on any one spot to tear the grass. Upright on both knees the hip is above them.
		const double KneeAheadCm = FMath::Max(FVector2D::DotProduct(FVector2D(Body[1]) - Hip, Way), FVector2D::DotProduct(FVector2D(Body[3]) - Hip, Way));
		const bool bKneeSlide = bBothShins && FVector2D::DotProduct(ShinL, Way) > 0.5;
		const double MinAheadCm = (bKneeSlide && Body[0].Z > 32.0) ? -10.0 : (Track.bTorn ? 0.0 : 10.0);
		if (!Track.bDown || SpeedCm < SlideEndSpeedCm || SpeedCm > SlideMaxSpeedCm || KneeAheadCm < MinAheadCm)
		{
			EndSlide(EntityIndex, p);
			Track.bDown = true;
			Track.StartFront = Track.LastFront = Front;
			Track.StartBack = Track.LastBack = Back;
			continue;
		}
		const float MinSpeedCm = bKneeSlide ? FMath::Min(KneeSlideMinSpeedCm, TackleMinCm) : TackleMinCm;
		Track.DraggedCm += StepCm;
		Track.HardCm += SpeedCm >= MinSpeedCm ? StepCm : 0.0f;
		Track.PeakSpeedCm = FMath::Max(Track.PeakSpeedCm, SpeedCm);
		if (Track.bTorn)
		{
			StampSlideMark(Track, p, Front, Back, StepCm, FMath::SmoothStep(SlideEndSpeedCm * 0.8f, SlideEndSpeedCm * 2.0f, SpeedCm));
		}
		else if (Track.HardCm >= SlideHardCm)
		{
			// Hard enough: tear it from where the slide began
			Track.bTorn = true;
			Track.Force = FMath::SmoothStep(0.0f, SlideFullForceCm, Track.PeakSpeedCm - MinSpeedCm);
			Track.Dir = (Front - Track.StartFront).GetSafeNormal();
			Track.LastFront = Track.StartFront;
			Track.LastBack = Track.StartBack;
			StampSlideMark(Track, p, Front, Back, Track.DraggedCm, 1.0f);
		}
		Track.LastFront = Front;
		Track.LastBack = Back;
	}
}

// Tears the pitch where a part of the body went from its last place to Front and Back: ragged patches of bare soil about as wide as a
// knee, and torn, flattened grass between them. The harder the slide, the more soil.
void AFM27LiveBridgeActor::StampSlideMark(const FSlideTrack& Track, int32 PartIndex, const FVector2D& Front, const FVector2D& Back, float StepCm, float Fade)
{
	if (SlideMarkPixels.Num() != SlideMarkWidth * SlideMarkHeight)
	{
		return;
	}
	const FSlidePart& Part = SlideParts[PartIndex];
	const FVector2D PixelsPerCm((SlideMarkWidth - 1) / 10600.0, (SlideMarkHeight - 1) / 7900.0);
	const FVector2D Origin(5300.0, 3950.0);
	FBox2D Box(ForceInit);
	for (const FVector2D& P : { Front, Back, Track.LastFront, Track.LastBack })
	{
		Box += (P + Origin) * PixelsPerCm;
	}
	Box = Box.ExpandBy(FMath::Max(Part.FrontRadiusCm, Part.BackRadiusCm) * 1.3 * PixelsPerCm.X);
	// The edge stays untouched, because the materials stretch it over everything outside
	const int32 MinX = FMath::Max(FMath::FloorToInt32(Box.Min.X), 4);
	const int32 MinY = FMath::Max(FMath::FloorToInt32(Box.Min.Y), 4);
	const int32 MaxX = FMath::Min(FMath::CeilToInt32(Box.Max.X), SlideMarkWidth - 5);
	const int32 MaxY = FMath::Min(FMath::CeilToInt32(Box.Max.Y), SlideMarkHeight - 5);
	if (MinX > MaxX || MinY > MaxY)
	{
		return;
	}
	const FVector2D MoveDir = (Front - Track.LastFront).GetSafeNormal();
	const int32 Poses = FMath::Clamp(FMath::CeilToInt32(StepCm / 4.0f), 1, 32);
	const FVector2D Side(-Track.Dir.Y, Track.Dir.X);
	const FVector2D NoiseShift(FMath::Fmod(FMath::Abs(Track.StartFront.X), 97.0) + PartIndex * 11.3, FMath::Fmod(FMath::Abs(Track.StartFront.Y), 89.0));
	for (int32 y = MinY; y <= MaxY; ++y)
	{
		uint16* Row = SlideMarkPixels.GetData() + y * SlideMarkWidth;
		for (int32 x = MinX; x <= MaxX; ++x)
		{
			const FVector2D Here = FVector2D(x, y) / PixelsPerCm - Origin;
			float Torn = 0.0f;
			for (int32 k = 0; k <= Poses; ++k)
			{
				const float T = static_cast<float>(k) / static_cast<float>(Poses);
				const FVector2D A = FMath::Lerp(Track.LastFront, Front, T);
				const FVector2D AB = FMath::Lerp(Track.LastBack, Back, T) - A;
				const float Along = FMath::Clamp(static_cast<float>(FVector2D::DotProduct(Here - A, AB) / FMath::Max(AB.SizeSquared(), 1.0)), 0.0f, 1.0f);
				const float Dist = static_cast<float>(FVector2D::Distance(Here, A + AB * Along)) / FMath::Lerp(Part.FrontRadiusCm, Part.BackRadiusCm, Along);
				const float Begin = FMath::SmoothStep(0.0f, 22.0f, Track.DraggedCm - StepCm * (1.0f - T));
				Torn = FMath::Max(Torn, (1.3f - Dist) * Begin);
			}
			if (Torn <= 0.0f)
			{
				continue;
			}
			const FVector2D Local(FVector2D::DotProduct(Here - Track.StartFront, Track.Dir), FVector2D::DotProduct(Here - Track.StartFront, Side));
			const float Rag = FMath::PerlinNoise2D(FVector2D(Local.X / 9.0, Local.Y / 5.0) + NoiseShift);
			const float Clump = FMath::PerlinNoise2D(FVector2D(Local.X / 30.0, Local.Y / 26.0) + NoiseShift);
			const float Patch = FMath::SmoothStep(-0.10f, 0.12f, Clump + Rag * 0.22f + FMath::Lerp(-0.06f, 0.08f, Track.Force) + Part.Soil);
			const float Amount = FMath::SmoothStep(0.05f, 0.55f, Torn + Rag * 0.45f) * FMath::Lerp(0.36f, 1.0f, Patch) * Fade;
			const float Old = FVector2D((Row[x] & 0xFF) - 128.0, (Row[x] >> 8) - 128.0).Size() / 127.0f;
			if (Amount > Old)
			{
				const int32 R = FMath::Clamp(FMath::RoundToInt32(128.0 + 127.0 * Amount * MoveDir.X), 0, 255);
				const int32 G = FMath::Clamp(FMath::RoundToInt32(128.0 + 127.0 * Amount * MoveDir.Y), 0, 255);
				Row[x] = static_cast<uint16>(R | (G << 8));
			}
		}
	}
	UploadSlideMarks(MinX, MinY, MaxX, MaxY);
}

void AFM27LiveBridgeActor::UploadSlideMarks(int32 MinX, int32 MinY, int32 MaxX, int32 MaxY)
{
	if (!IsValid(SlideMarkTex) || !SlideMarkTex->GetResource() || !FApp::CanEverRender() || SlideMarkPixels.Num() != SlideMarkWidth * SlideMarkHeight)
	{
		return;
	}
	const int32 Width = MaxX - MinX + 1;
	const int32 Height = MaxY - MinY + 1;
	uint16* CopyBuf = new uint16[static_cast<SIZE_T>(Width) * Height];
	for (int32 y = 0; y < Height; ++y)
	{
		FMemory::Memcpy(CopyBuf + y * Width, SlideMarkPixels.GetData() + (MinY + y) * SlideMarkWidth + MinX, Width * sizeof(uint16));
	}
	SlideMarkTex->UpdateTextureRegions(0, 1, new FUpdateTextureRegion2D(MinX, MinY, 0, 0, Width, Height), Width * sizeof(uint16), sizeof(uint16),
		reinterpret_cast<uint8*>(CopyBuf),
		[](uint8* SrcData, const FUpdateTextureRegion2D* Region)
		{
			delete[] reinterpret_cast<uint16*>(SrcData);
			delete Region;
		});
}

#if WITH_EDITOR
void AFM27LiveBridgeActor::SeedMatchWearForTest(float MatchMinutes)
{
	if (!IsValid(LiveWearTex))
	{
		InitializeLiveWearTexture();
	}
	ResetMatchWear();
	const float Scale = FMath::Clamp(MatchMinutes / 90.0f, 0.0f, 1.25f);
	if (Scale <= 0.001f)
	{
		return;
	}
	const float WearScale = Scale * GetSurfaceWearDurabilityFactor(GetEffectivePitchSurfaceType());
	int32 MinY = LiveWearHeight;
	int32 MaxY = -1;
	FRandomStream Rng(20261213);

	for (int32 Side = -1; Side <= 1; Side += 2)
	{
		const double XSign = static_cast<double>(Side);
		// Heavily chewed 6-yard goalkeeper zone (especially right in front of the goal line)
		// R5d: 75 min of live stamping covered 0.2 % of the pitch (18 m2, wornPx 4651) and was invisible from the gantry;
		// the goalmouth is now a wide bare patch with a ragged edge, plus worn ground in front of the 6-yard box.
		for (int32 k = 0; k < 150; ++k)
		{
			const FVector Pos(XSign * (5220.0 - Rng.FRandRange(15.0f, 700.0f)), Rng.FRandRange(-600.0f, 600.0f), 0.0);
			const FVector2D Dir = FVector2D(Rng.FRandRange(-1.0f, 1.0f), Rng.FRandRange(-1.0f, 1.0f)).GetSafeNormal();
			StampLiveWearDisc(Pos, Dir, Rng.FRandRange(40.0f, 95.0f), 0.72f * Scale, 0.50f * WearScale, MinY, MaxY);
		}
		for (int32 k = 0; k < 70; ++k)
		{
			const FVector Pos(XSign * (4500.0 - Rng.FRandRange(0.0f, 700.0f)), Rng.FRandRange(-1300.0f, 1300.0f), 0.0);
			const FVector2D Dir = FVector2D(Rng.FRandRange(-1.0f, 1.0f), Rng.FRandRange(-1.0f, 1.0f)).GetSafeNormal();
			StampLiveWearDisc(Pos, Dir, Rng.FRandRange(35.0f, 80.0f), 0.60f * Scale, 0.30f * WearScale, MinY, MaxY);
		}
		// Scuffed penalty spot and run-up mark
		StampLiveWearDisc(FVector(XSign * 4150.0, 0.0, 0.0), FVector2D(-XSign, 0.0), 95.0f, 0.80f * Scale, 1.0f * WearScale, MinY, MaxY);
	}

	// Midfield & penalty-box boot tracks / running lanes (R5d: wider, heavier patches; 260 x 5 x r24 x 0.11 was invisible)
	for (int32 k = 0; k < 400; ++k)
	{
		const double Px = Rng.FRandRange(-4800.0f, 4800.0f);
		const double Py = Rng.FRandRange(-2800.0f, 2800.0f);
		const FVector2D Dir = FVector2D(Rng.FRandRange(-1.0f, 1.0f), Rng.FRandRange(-0.7f, 0.7f)).GetSafeNormal();
		for (int32 step = 0; step < 7; ++step)
		{
			const FVector P(Px + Dir.X * step * 80.0, Py + Dir.Y * step * 80.0, 0.0);
			StampLiveWearDisc(P, Dir, 52.0f, 0.56f * Scale, 0.26f * WearScale, MinY, MaxY);
		}
	}
	// Centre spot and the two touchline channels where wingers run all match
	StampLiveWearDisc(FVector(0.0, 0.0, 0.0), FVector2D(1.0, 0.0), 110.0f, 0.70f * Scale, 0.9f * WearScale, MinY, MaxY);
	for (int32 k = 0; k < 140; ++k)
	{
		const double Py = (Rng.FRandRange(0.0f, 1.0f) < 0.5f ? -1.0 : 1.0) * Rng.FRandRange(2500.0f, 3200.0f);
		const FVector P(Rng.FRandRange(-4300.0f, 4300.0f), Py, 0.0);
		StampLiveWearDisc(P, FVector2D(1.0, 0.0), Rng.FRandRange(45.0f, 90.0f), 0.50f * Scale, 0.30f * WearScale, MinY, MaxY);
	}

	// Organic, slightly curved and patchy slide-tackle skid marks (not straight ruler lines)
	struct FSlideSpec { FVector Start; FVector2D Dir; float Length; float CurveCm; };
	const FSlideSpec Slides[5] = {
		{ FVector(-3685.0, -510.0, 0.0), FVector2D(0.74f, 0.67f), 175.0f,  18.0f },  // crosses (-3600, -430) penalty box line
		{ FVector(-4440.0, -420.0, 0.0), FVector2D(0.84f, 0.54f), 165.0f, -16.0f },  // visible inside Emirates broadcast penalty box
		{ FVector(-3350.0,  280.0, 0.0), FVector2D(-0.75f, 0.66f), 150.0f,  14.0f },
		{ FVector( 3850.0,  420.0, 0.0), FVector2D(-0.84f, -0.54f), 160.0f, -15.0f },
		{ FVector( -420.0, -240.0, 0.0), FVector2D(0.92f, 0.39f), 170.0f,  20.0f }
	};
	for (const FSlideSpec& Sl : Slides)
	{
		const FVector2D Dir = Sl.Dir.GetSafeNormal();
		const FVector2D Perp(-Dir.Y, Dir.X);
		const int32 Steps = 18;
		for (int32 s = 0; s <= Steps; ++s)
		{
			const float T = static_cast<float>(s) / static_cast<float>(Steps);
			// Natural arc + subtle random lateral wobble and patchy intensity breaks
			const float Arc = Sl.CurveCm * 4.0f * T * (1.0f - T) + Rng.FRandRange(-4.5f, 4.5f);
			const float Env = FMath::Sin(T * PI);
			const float Patch = 0.45f + 0.55f * Rng.FRandRange(0.2f, 1.0f);
			const FVector Center(
				Sl.Start.X + Dir.X * Sl.Length * T + Perp.X * Arc,
				Sl.Start.Y + Dir.Y * Sl.Length * T + Perp.Y * Arc,
				0.0);
			const float Sep = Rng.FRandRange(5.0f, 8.0f);
			const FVector G1(Center.X + Perp.X * Sep, Center.Y + Perp.Y * Sep, 0.0);
			const FVector G2(Center.X - Perp.X * Sep, Center.Y - Perp.Y * Sep, 0.0);
			const float Rad = FMath::Lerp(13.0f, 8.5f, T) * Rng.FRandRange(0.85f, 1.18f);
			StampLiveWearDisc(G1, Dir, Rad, 0.92f * Scale * Env, 0.36f * WearScale * Env * Patch, MinY, MaxY);
			if (s > 2 && s < Steps - 1)
			{
				StampLiveWearDisc(G2, Dir, Rad * 0.80f, 0.80f * Scale * Env, 0.24f * WearScale * Env * Patch, MinY, MaxY);
			}
		}
	}

	int32 NonZeroA = 0;
	for (const FColor& Px : LiveWearPixels)
	{
		if (Px.A >= 32)
		{
			++NonZeroA;
		}
	}
	if (MaxY >= MinY)
	{
		UploadLiveWearRows(MinY, MaxY);
		BindLiveWearTextureToTurfMids();
		FlushRenderingCommands();
	}
	UE_LOG(LogTemp, Log, TEXT("[FM27LiveBridge] SeedMatchWearForTest(%.1f min): rows %d..%d, wornPx(A>=32)=%d"), MatchMinutes, MinY, MaxY, NonZeroA);
}
#endif // WITH_EDITOR

void AFM27LiveBridgeActor::InitializeTurfClumps()
{
	if (!TurfClumpMeshAsset || !TurfClumpBaseMaterial)
	{
		return;
	}
	if (!IsValid(TurfClumpMid))
	{
		TurfClumpMid = UMaterialInstanceDynamic::Create(TurfClumpBaseMaterial, this);
	}
	if (!IsValid(TurfClumpISM))
	{
		TurfClumpISM = NewObject<UInstancedStaticMeshComponent>(this, TEXT("TurfClump3D_ISM"), RF_Transient);
		TurfClumpISM->SetupAttachment(GetRootComponent());
		TurfClumpISM->SetAbsolute(true, true, true);
		TurfClumpISM->SetStaticMesh(TurfClumpMeshAsset);
		if (IsValid(TurfClumpMid))
		{
			TurfClumpISM->SetMaterial(0, TurfClumpMid);
		}
		TurfClumpISM->SetMobility(EComponentMobility::Movable);
		TurfClumpISM->SetCollisionEnabled(ECollisionEnabled::NoCollision);
		TurfClumpISM->SetGenerateOverlapEvents(false);
		TurfClumpISM->SetCastShadow(false);
		TurfClumpISM->bCastDynamicShadow = false;
		TurfClumpISM->bCastStaticShadow = false;
		TurfClumpISM->bCastContactShadow = false;
		TurfClumpISM->bCastFarShadow = false;
		TurfClumpISM->bAffectDistanceFieldLighting = false;
		TurfClumpISM->bReceivesDecals = false;
		TurfClumpISM->bVisibleInRayTracing = false;
		TurfClumpISM->bAffectDynamicIndirectLighting = false;
		TurfClumpISM->bUseAttachParentBound = false;
		TurfClumpISM->bEvaluateWorldPositionOffset = true;
		TurfClumpISM->SetWorldPositionOffsetDisableDistance(3200.0f);
		TurfClumpISM->SetCullDistances(3000, 3500);
		TurfClumpISM->SetVisibility(bEnable3DTurfClumps, false);
		TurfClumpISM->RegisterComponent();
	}
	BindLiveWearTextureToTurfMids();
	UpdateTurfClumpGrid(FVector::ZeroVector, true);
}

FVector AFM27LiveBridgeActor::GetTurfClumpFocusPos() const
{
	if (CameraMode == 2)
	{
		return FreeCamLoc + FreeCamRot.Vector() * 1200.0;
	}
	if (MatchShot.Kind == EFM27Shot::Run || MatchShot.Kind == EFM27Shot::Stand || MatchShot.Kind == EFM27Shot::Reaction || MatchShot.Kind == EFM27Shot::Taker)
	{
		return MatchShot.PosCm;
	}
	if (CameraMode == 1 && IsValid(BroadcastCamera))
	{
		return BroadcastCamera->GetActorLocation() + BroadcastCamera->GetActorForwardVector() * 1400.0;
	}
	return bHasSmoothTarget ? SmoothTargetCm : LatestBallPosCm;
}

void AFM27LiveBridgeActor::UpdateTurfClumpGrid(const FVector& FocusPosCm, bool bForceRebuild)
{
	if (!IsValid(TurfClumpISM))
	{
		return;
	}
	const bool bShouldShowClumps = bEnable3DTurfClumps
		&& !bHideDefaultPitchActive
		&& DoesSurfaceHave3DBlades(GetEffectivePitchSurfaceType());
	TurfClumpISM->SetVisibility(bShouldShowClumps, false);
	if (!bShouldShowClumps)
	{
		return;
	}
	static constexpr double CellStepCm = 20.0;
	static constexpr double SnapStepCm = CellStepCm * 8.0; // 160 cm world snap prevents blade swimming
	static constexpr int32 HalfCells = 70;                 // 141 x 141 = ~19,881 clumps (~1.43M 3D blades, ~28m x 28m zone)

	const FVector2D ClampedFocus(
		FMath::Clamp(FocusPosCm.X, -5250.0, 5250.0),
		FMath::Clamp(FocusPosCm.Y, -3400.0, 3400.0));
	const FVector2D SnappedCenter(
		FMath::RoundToDouble(ClampedFocus.X / SnapStepCm) * SnapStepCm,
		FMath::RoundToDouble(ClampedFocus.Y / SnapStepCm) * SnapStepCm);

	if (!bForceRebuild && bTurfClumpsPopulated && FVector2D::DistSquared(SnappedCenter, LastTurfClumpCenterCm) < (640.0 * 640.0))
	{
		return;
	}

	// Outside the lines the blades are under the snow there (ShowSnowAround), only their tips made dark dots in it
	const bool bSnowedIn = SnowAroundShown > 0.6f;
	const double MaxX = bSnowedIn ? 5290.0 : 5420.0;
	const double MaxY = bSnowedIn ? 3440.0 : 3580.0;
	const int32 BaseCellX = FMath::RoundToInt(SnappedCenter.X / CellStepCm);
	const int32 BaseCellY = FMath::RoundToInt(SnappedCenter.Y / CellStepCm);

	TArray<FTransform> Transforms;
	Transforms.Reserve((HalfCells * 2 + 1) * (HalfCells * 2 + 1));

	auto HashCell = [](int32 X, int32 Y, uint32 Salt) -> float
	{
		uint32 H = static_cast<uint32>(X * 374761393) ^ static_cast<uint32>(Y * 668265263) ^ Salt;
		H = (H ^ (H >> 13)) * 1274126177u;
		H ^= (H >> 16);
		return static_cast<float>(H & 0x00FFFFFFu) / 16777216.0f;
	};

	for (int32 dy = -HalfCells; dy <= HalfCells; ++dy)
	{
		const int32 Gy = BaseCellY + dy;
		const double BaseY = static_cast<double>(Gy) * CellStepCm;
		if (FMath::Abs(BaseY) > MaxY)
		{
			continue;
		}
		for (int32 dx = -HalfCells; dx <= HalfCells; ++dx)
		{
			const int32 Gx = BaseCellX + dx;
			const double BaseX = static_cast<double>(Gx) * CellStepCm;
			if (FMath::Abs(BaseX) > MaxX)
			{
				continue;
			}
			const double Jx = (HashCell(Gx, Gy, 0x9E3779B9u) - 0.5) * 12.0;
			const double Jy = (HashCell(Gx, Gy, 0x85EBCA6Bu) - 0.5) * 12.0;
			const double YawDeg = HashCell(Gx, Gy, 0xC2B2AE35u) * 360.0;
			const double ScaleXY = 0.92 + HashCell(Gx, Gy, 0x27D4EB2Fu) * 0.28;
			const double ScaleZ = 0.86 + HashCell(Gx, Gy, 0x165667B1u) * 0.34;
			Transforms.Emplace(
				FRotator(0.0, YawDeg, 0.0),
				FVector(BaseX + Jx, BaseY + Jy, 0.0),
				FVector(ScaleXY, ScaleXY, ScaleZ));
		}
	}

	TurfClumpISM->ClearInstances();
	if (Transforms.Num() > 0)
	{
		TurfClumpISM->AddInstances(Transforms, false, true);
	}
	LastTurfClumpCenterCm = SnappedCenter;
	bTurfClumpsPopulated = true;
}

int32 AFM27LiveBridgeActor::GetEffectivePitchSurfaceType() const
{
	if (PitchSurfaceOverride >= 1 && PitchSurfaceOverride <= 8)
	{
		return PitchSurfaceOverride;
	}
	return 1; // Grass default until LiveBridge v3 streams SI.Match.PitchSetupInfo.pitchType
}

float AFM27LiveBridgeActor::GetEffectivePitchConditionRating() const
{
	if (PitchConditionOverride >= 0.0f)
	{
		return FMath::Clamp(PitchConditionOverride, 0.0f, 200.0f);
	}
	return FeedPitchRating >= 0.0f ? FeedPitchRating : 190.0f;
}

// Takes over the game's pitch rating and tells the grass materials where the patches of wear lie in this match (WearShift).
// The pitch keeps its condition from kick-off to the end. Only slides add to it (StampLiveWearDisc).
void AFM27LiveBridgeActor::UpdateTurfWear(const FFM27MatchMetaBlock& Meta)
{
	const float Rating = (Meta.PitchRatingValid == 1u && Meta.PitchConditionRating >= 0.0f && Meta.PitchConditionRating <= 200.0f) ? Meta.PitchConditionRating : -1.0f;
	if (Rating != FeedPitchRating)
	{
		FeedPitchRating = Rating;
		ApplyPitchSurfaceAndCondition();
	}
	// The same match always gets the same pitch, another match another one.
	uint32 Seed = HashCombine(GetTypeHash(Meta.StadiumId), GetTypeHash(Meta.HomeTeamId));
	Seed = HashCombine(HashCombine(Seed, GetTypeHash(Meta.AwayTeamId)), GetTypeHash(Meta.WeatherDay));
	if (bTurfWearPushed && Seed == TurfWearSeed)
	{
		return;
	}
	TurfWearSeed = Seed;
	bTurfWearPushed = true;
	if (!bTurfWearPicturesLoaded)
	{
		bTurfWearPicturesLoaded = true;
		TurfWearMaskTex = LoadObject<UTexture2D>(nullptr, TEXT("/FM27LiveBridge/T_TurfWearMask.T_TurfWearMask"));
		TurfDirtTex = LoadObject<UTexture2D>(nullptr, TEXT("/FM27LiveBridge/T_TurfDirt.T_TurfDirt"));
		if (!TurfWearMaskTex || !TurfDirtTex)
		{
			UE_LOG(LogTemp, Warning, TEXT("[Turf] T_TurfWearMask or T_TurfDirt is missing (build_turf_one_pass.py imports them), drawing bare soil in one colour"));
		}
	}
	const bool bPictures = TurfWearMaskTex && TurfDirtTex;
	FRandomStream Rng(static_cast<int32>(Seed));
	const float ShiftX = Rng.FRand();
	const float ShiftY = Rng.FRand();
	for (UMaterialInstanceDynamic* Mid : { PitchSurfaceMid.Get(), TurfShellsMid.Get(), TurfClumpMid.Get() })
	{
		if (IsValid(Mid))
		{
			Mid->SetVectorParameterValue(TEXT("WearShift"), FLinearColor(ShiftX, ShiftY, bPictures ? 1.0f : 0.0f, 0.0f));
			if (bPictures)
			{
				Mid->SetTextureParameterValue(TEXT("TurfWearMask"), TurfWearMaskTex);
				Mid->SetTextureParameterValue(TEXT("TurfDirt"), TurfDirtTex);
			}
		}
	}
}

float AFM27LiveBridgeActor::GetSurfaceWearDurabilityFactor(int32 SurfaceType)
{
	switch (SurfaceType)
	{
	case 2: return 0.22f; // 3G SyntheticSoftType
	case 3: return 0.18f; // 4G SyntheticHardType
	case 4: return 0.88f; // GravelClaySand
	case 5: return 0.80f; // Gravel
	case 6: return 0.90f; // Clay
	case 7: return 1.00f; // Sand
	case 8: return 0.34f; // Hybrid GrassSyntheticMix
	case 1:
	default: return 1.00f; // Natural Grass
	}
}

// SM_TurfShells has 16 blade layers and the GPU works out every layer for every pixel. Where a pixel covers more turf than
// the gap between layers, the extra ones can't be told apart, so the distant view gets this mesh with half of them. The
// heights are chosen so the grass colour per pixel stays closest to the 16-layer mesh (turf_layers.py in the harness folder).
static constexpr float FarTurfLayerZCm[] = { 0.12f, 0.52f, 0.76f, 0.96f, 1.24f, 1.40f, 1.60f, 1.88f };
// The one surface that looks through the layers (_turf_march_hlsl in build_gate3_live_scene.py) lies where the top layer is.
static constexpr float OnePassTurfZCm[] = { 2.20f };

UStaticMesh* AFM27LiveBridgeActor::BuildTurfLayersMesh(TConstArrayView<float> LayerZCm)
{
	FMeshDescription Desc;
	FStaticMeshAttributes Attr(Desc);
	Attr.Register();
	const FPolygonGroupID Group = Desc.CreatePolygonGroup();
	TVertexAttributesRef<FVector3f> Positions = Attr.GetVertexPositions();
	TVertexInstanceAttributesRef<FVector3f> Normals = Attr.GetVertexInstanceNormals();
	TVertexInstanceAttributesRef<FVector3f> Tangents = Attr.GetVertexInstanceTangents();
	TVertexInstanceAttributesRef<float> BinormalSigns = Attr.GetVertexInstanceBinormalSigns();
	TVertexInstanceAttributesRef<FVector2f> UVs = Attr.GetVertexInstanceUVs();
	static const FVector2f Corners[4] = { { 0.0f, 0.0f }, { 1.0f, 0.0f }, { 1.0f, 1.0f }, { 0.0f, 1.0f } };
	for (const float Z : LayerZCm)
	{
		FVertexInstanceID V[4];
		for (int32 c = 0; c < 4; ++c)
		{
			const FVertexID Vert = Desc.CreateVertex();
			Positions[Vert] = FVector3f(Corners[c].X * 100.0f - 50.0f, Corners[c].Y * 100.0f - 50.0f, Z);
			V[c] = Desc.CreateVertexInstance(Vert);
			Normals[V[c]] = FVector3f::ZAxisVector;
			Tangents[V[c]] = FVector3f::XAxisVector;
			BinormalSigns[V[c]] = 1.0f;
			UVs.Set(V[c], 0, Corners[c]);
		}
		Desc.CreateTriangle(Group, { V[0], V[2], V[1] });
		Desc.CreateTriangle(Group, { V[0], V[3], V[2] });
	}

	UStaticMesh* Mesh = NewObject<UStaticMesh>(this, NAME_None, RF_Transient);
	Mesh->GetStaticMaterials().Add(FStaticMaterial());
	UStaticMesh::FBuildMeshDescriptionsParams Params;
	Params.bMarkPackageDirty = false;
	Params.bCommitMeshDescription = false;
	Params.bFastBuild = true;
	return Mesh->BuildFromMeshDescriptions({ &Desc }, Params) ? Mesh : nullptr;
}

/** Makes TurfShellsMid from the material for one pass or for drawn layers. A change keeps all settings: both have the same ones. */
void AFM27LiveBridgeActor::ChooseTurfMaterial()
{
	UStaticMeshComponent* Shells = IsValid(TurfShellsActor) ? TurfShellsActor->GetStaticMeshComponent() : nullptr;
	UMaterialInterface* Current = Shells ? Shells->GetMaterial(0) : nullptr;
	const bool bWanted = CVarFM27OnePassTurf.GetValueOnGameThread() != 0;
	if (!Current || (IsValid(TurfShellsMid) && Current == TurfShellsMid && bWanted == bOnePassTurfWanted))
	{
		return;
	}
	if (!TurfLayersMaterial || !Current->IsA<UMaterialInstanceDynamic>())
	{
		TurfLayersMaterial = Current;
	}
	bOnePassTurfWanted = bWanted;
	UMaterialInterface* Base = bWanted ? LoadObject<UMaterialInterface>(nullptr, TEXT("/FM27LiveBridge/M_TurfOnePass.M_TurfOnePass")) : nullptr;
	bOnePassTurf = Base != nullptr;
	if (bWanted && !Base)
	{
		UE_LOG(LogTemp, Warning, TEXT("[Turf] M_TurfOnePass is missing (build_turf_one_pass.py makes it), drawing the grass in layers"));
	}
	if (UMaterialInstanceDynamic* Mid = UMaterialInstanceDynamic::Create(Base ? Base : TurfLayersMaterial.Get(), this))
	{
		if (IsValid(TurfShellsMid))
		{
			Mid->CopyParameterOverrides(TurfShellsMid);
		}
		TurfShellsMid = Mid;
		Shells->SetMaterial(0, Mid);
	}
	if (IsValid(FarTurfShellsComp))
	{
		FarTurfShellsComp->DestroyComponent();
		FarTurfShellsComp = nullptr;
		Shells->SetVisibility(true);
	}
}

void AFM27LiveBridgeActor::UpdateTurfShellLayers()
{
	ChooseTurfMaterial();
	ShowSnowAround();
	UpdateSnowVeil();
	UpdateRainVeil();
	// How much water mirrors: 0.255 is real water. Each of our floodlights stands for many that hang apart, so its mirror image is
	// several times too bright.
	const float WaterGloss = EffectiveLightingMode == 3 ? CVarFM27WaterGloss.GetValueOnGameThread() : (EffectiveLightingMode == 2 ? 0.15f : 0.255f);
	// Only where lamps light the water. By day it has no lamp to mirror, and more open water would show as dark patches.
	const float SoftWater = EffectiveLightingMode >= 2 ? FMath::Clamp(CVarFM27SoftWater.GetValueOnGameThread(), 0.0f, 1.0f) : 0.0f;
	for (UMaterialInstanceDynamic* Mid : { PitchSurfaceMid.Get(), TurfShellsMid.Get() })
	{
		if (IsValid(Mid))
		{
			Mid->SetScalarParameterValue(TEXT("RainWater"), CVarFM27RainWater.GetValueOnGameThread());
			Mid->SetScalarParameterValue(TEXT("WaterGloss"), WaterGloss);
			Mid->SetScalarParameterValue(TEXT("SoftWater"), SoftWater);
			Mid->SetScalarParameterValue(TEXT("SnowAround"), SnowAroundSwitch());
		}
	}
	if (IsValid(TurfClumpMid))
	{
		TurfClumpMid->SetScalarParameterValue(TEXT("SnowAround"), SnowAroundSwitch());
	}
	const float SmallSpots = FMath::Clamp(CVarFM27SmallSpots.GetValueOnGameThread(), 0.0f, 1.0f);
	for (UMaterialInstanceDynamic* Mid : { PitchSurfaceMid.Get(), TurfShellsMid.Get(), TurfClumpMid.Get() })
	{
		if (IsValid(Mid))
		{
			Mid->SetScalarParameterValue(TEXT("Spots"), SmallSpots);
		}
	}
	// Towards a low sun the blades mirrored it like a film of straw, see grass_against_sun.py. Under a high sun the pale sheen is right (two match photos).
	// The grass in layers has the old material, then the tufts keep their old look too.
	const bool bSunOnGrass = bOnePassTurf && EffectiveLightingMode != 3 && EffectiveWeatherMode == 1 && !bStadiumIndoorLighting && !bStadiumRoofClosed && IsValid(KeyLightActor);
	const FVector ToSun = bSunOnGrass ? -KeyLightActor->GetActorForwardVector() : FVector::UpVector;
	const float SunDeg = static_cast<float>(FMath::RadiansToDegrees(FMath::Asin(FMath::Clamp(ToSun.Z, -1.0, 1.0))));
	const float SunGrass = bSunOnGrass ? FMath::Clamp(CVarFM27GrassLowSun.GetValueOnGameThread(), 0.0f, 1.0f) * (1.0f - FMath::SmoothStep(28.0f, 42.0f, SunDeg)) : 0.0f;
	// Soaked grass is darker than dry grass, see wet_grass.py. How wet it is comes from the weather (WetnessStrength). By day the grass in rain was
	// already a fifth darker against the lines than under dry clouds and needs half of it, at night it was brighter than on a dry night.
	const float WetGrass = bOnePassTurf ? FMath::Clamp(CVarFM27WetGrass.GetValueOnGameThread(), 0.0f, 1.0f)
		* (EffectiveLightingMode == 3 ? 1.0f : (EffectiveLightingMode == 2 ? 0.8f : 0.5f)) : 0.0f;
	// The picture of the night has more contrast than by day and stretched the same mowing stripes from 1.5 to 1.86, light divided by dark.
	const float StripeTint = bOnePassTurf && EffectiveLightingMode == 3 ? 1.0f - 0.5f * FMath::Clamp(CVarFM27NightStripes.GetValueOnGameThread(), 0.0f, 2.0f) : 1.0f;
	for (UMaterialInstanceDynamic* Mid : { TurfShellsMid.Get(), TurfClumpMid.Get() })
	{
		if (IsValid(Mid))
		{
			Mid->SetVectorParameterValue(TEXT("SunDir"), FLinearColor(static_cast<float>(ToSun.X), static_cast<float>(ToSun.Y), static_cast<float>(ToSun.Z), 0.0f));
			Mid->SetScalarParameterValue(TEXT("SunGrass"), SunGrass);
			Mid->SetScalarParameterValue(TEXT("WetGrass"), WetGrass);
			Mid->SetScalarParameterValue(TEXT("StripeTint"), StripeTint);
		}
	}
	UStaticMeshComponent* Shells = IsValid(TurfShellsActor) ? TurfShellsActor->GetStaticMeshComponent() : nullptr;
	double TanH = 0.0;
	double TanV = 0.0;
	FVector2D Pixels;
	const bool bOurView = GetViewHalfSize(TanH, TanV, Pixels);
	if (!Shells || (!bOurView && !bOnePassTurf && !IsValid(FarTurfShellsComp)))
	{
		return;
	}
	// Centimetres of turf per pixel at the nearest turf in the picture, which is at its lower edge. 0 (all layers) for any
	// other camera.
	double CmPerPixel = 0.0;
	if (bOurView)
	{
		const UCineCameraComponent* Cam = BroadcastCamera->GetCineCameraComponent();
		const double Down = TanV * Cam->GetUpVector().Z - Cam->GetForwardVector().Z;
		const double HeightCm = FMath::Max(Cam->GetComponentLocation().Z, 0.0);
		CmPerPixel = Down > 1.0e-3 ? 2.0 * TanH * HeightCm / (Down * Pixels.X) : 0.0;
	}

	// Two limits, so a slow zoom doesn't switch back and forth.
	static constexpr double FarCmPerPixel = 0.80;
	static constexpr double NearCmPerPixel = 0.70;
	bFarTurfShells = CmPerPixel > (bFarTurfShells ? NearCmPerPixel : FarCmPerPixel);

	// A second component, because a static one can't change its mesh during play.
	if ((bFarTurfShells || bOnePassTurf) && !IsValid(FarTurfShellsComp))
	{
		if (UStaticMesh* FarMesh = BuildTurfLayersMesh(bOnePassTurf ? MakeConstArrayView(OnePassTurfZCm) : MakeConstArrayView(FarTurfLayerZCm)))
		{
			FarTurfShellsComp = NewObject<UStaticMeshComponent>(TurfShellsActor, NAME_None, RF_Transient, Shells);
			FarTurfShellsComp->SetupAttachment(Shells);
			FarTurfShellsComp->SetRelativeTransform(FTransform::Identity);
			FarTurfShellsComp->SetStaticMesh(FarMesh);
			FarTurfShellsComp->bIgnoreInstanceForTextureStreaming = true;	// made at run time, the texture streaming of a packaged program has no numbers for it
			FarTurfShellsComp->RegisterComponent();
		}
	}
	const bool bFewLayers = bFarTurfShells && CVarFM27FarTurf.GetValueOnGameThread() != 0;
	const bool bShowFar = (bOnePassTurf || bFewLayers) && IsValid(FarTurfShellsComp);
	if (bOnePassTurf && IsValid(TurfShellsMid))
	{
		// Below zero: the quick search. Right at a boot it draws thin lines between the blades, so there every height is looked at.
		static constexpr double QuickCmPerPixel = 0.15;
		static constexpr double ExactCmPerPixel = 0.12;
		const bool bWasQuick = TurfShellsMid->K2_GetScalarParameterValue(TEXT("ShellLayers")) < 0.0f;
		const bool bQuick = CVarFM27QuickTurf.GetValueOnGameThread() != 0 && CmPerPixel > (bWasQuick ? ExactCmPerPixel : QuickCmPerPixel);
		TurfShellsMid->SetScalarParameterValue(TEXT("ShellLayers"), (bFewLayers ? 8.0f : 16.0f) * (bQuick ? -1.0f : 1.0f));
		TurfShellsMid->SetScalarParameterValue(TEXT("StoredLampShare"), StoredLampShareOnGrass);
	}
	if (IsValid(FarTurfShellsComp))
	{
		// The material instance is made anew when the scene is set up again.
		if (FarTurfShellsComp->GetMaterial(0) != Shells->GetMaterial(0))
		{
			FarTurfShellsComp->SetMaterial(0, Shells->GetMaterial(0));
		}
		FarTurfShellsComp->SetVisibility(bShowFar);
	}
	Shells->SetVisibility(!bShowFar);
}

float AFM27LiveBridgeActor::GetSurfaceShellHeightScale(int32 SurfaceType)
{
	if (SurfaceType >= 4 && SurfaceType <= 7)
	{
		return 0.0f; // Non-grass mineral surfaces have no grass shells
	}
	if (SurfaceType == 3)
	{
		return 0.45f; // 4G SyntheticHardType short flat carpet
	}
	return 1.0f; // Grass, 3G, Hybrid
}

bool AFM27LiveBridgeActor::DoesSurfaceHave3DBlades(int32 SurfaceType)
{
	return SurfaceType == 1 || SurfaceType == 2 || SurfaceType == 8;
}

float AFM27LiveBridgeActor::NextDebrisRand01()
{
	uint32 X = DebrisRngState;
	X ^= X << 13;
	X ^= X >> 17;
	X ^= X << 5;
	DebrisRngState = (X == 0u) ? 0x20261214u : X;
	return static_cast<float>(DebrisRngState & 0x00FFFFFFu) / 16777216.0f;
}

void AFM27LiveBridgeActor::ApplyPitchSurfaceAndCondition()
{
	const int32 EffSurface = GetEffectivePitchSurfaceType();
	const float EffCondNorm = FMath::Clamp(GetEffectivePitchConditionRating() / 200.0f, 0.0f, 1.0f);
	auto PushOne = [&](UMaterialInstanceDynamic* Mid)
	{
		if (!IsValid(Mid))
		{
			return;
		}
		Mid->SetScalarParameterValue(TEXT("PitchSurfaceType"), static_cast<float>(EffSurface));
		Mid->SetScalarParameterValue(TEXT("PitchCondition"), EffCondNorm);
	};
	PushOne(PitchSurfaceMid);
	PushOne(TurfShellsMid);
	PushOne(TurfClumpMid);
	bTurfWearPushed = false;	// a grass material may be new: UpdateTurfWear tells it again
	for (UMaterialInstanceDynamic* KitMid : KitShirtMats)
	{
		if (IsValid(KitMid))
		{
			KitMid->SetScalarParameterValue(TEXT("PitchSurfaceType"), static_cast<float>(EffSurface));
			KitMid->SetScalarParameterValue(TEXT("WeatherWetness"), LastEffectiveWetness);
		}
	}
	for (UMaterialInstanceDynamic* KitMid : KitShortsMats)
	{
		if (IsValid(KitMid))
		{
			KitMid->SetScalarParameterValue(TEXT("PitchSurfaceType"), static_cast<float>(EffSurface));
			KitMid->SetScalarParameterValue(TEXT("WeatherWetness"), LastEffectiveWetness);
		}
	}
	SetBootParameter(TEXT("PitchSurfaceType"), static_cast<float>(EffSurface));
	SetBootParameter(TEXT("WeatherWetness"), LastEffectiveWetness);

	const float ShellZ = GetSurfaceShellHeightScale(EffSurface);
	const bool bShowShells = !bHideDefaultPitchActive && (ShellZ > 0.01f);
	if (IsValid(TurfShellsActor))
	{
		SetActorTreeHidden(TurfShellsActor, !bShowShells);
		if (bShowShells)
		{
			FVector CurScale = TurfShellsActor->GetActorScale3D();
			const float BaseZ = bInitialTurfShellsCached ? FMath::Max(static_cast<float>(InitialTurfShellsScale.Z), 0.1f) : 1.0f;
			CurScale.Z = static_cast<double>(BaseZ * ShellZ);
			TurfShellsActor->SetActorScale3D(CurScale);
			UpdateTurfShellLayers();	// showing the actor showed both of its parts
		}
	}
	const bool bShowClumps = bEnable3DTurfClumps && !bHideDefaultPitchActive && DoesSurfaceHave3DBlades(EffSurface);
	if (IsValid(TurfClumpISM))
	{
		TurfClumpISM->SetVisibility(bShowClumps, false);
		if (bShowClumps && !bTurfClumpsPopulated)
		{
			UpdateTurfClumpGrid(GetTurfClumpFocusPos(), true);
		}
	}
}

void AFM27LiveBridgeActor::SetPitchSurfaceType(int32 SurfaceType)
{
	PitchSurfaceOverride = FMath::Clamp(SurfaceType, 0, 8);
	ApplyPitchSurfaceAndCondition();
	if (DoesSurfaceHave3DBlades(GetEffectivePitchSurfaceType()))
	{
		UpdateTurfClumpGrid(GetTurfClumpFocusPos(), false);
	}
	UE_LOG(LogTemp, Log, TEXT("[FM27LiveBridge] SetPitchSurfaceType(%d) -> effective=%d"), SurfaceType, GetEffectivePitchSurfaceType());
}

void AFM27LiveBridgeActor::SetPitchConditionRating(float Rating0To200)
{
	PitchConditionOverride = (Rating0To200 < 0.0f) ? -1.0f : FMath::Clamp(Rating0To200, 0.0f, 200.0f);
	ApplyPitchSurfaceAndCondition();
	UE_LOG(LogTemp, Log, TEXT("[FM27LiveBridge] SetPitchConditionRating(%.1f) -> effective=%.1f"), Rating0To200, GetEffectivePitchConditionRating());
}

void AFM27LiveBridgeActor::InitializeTurfDebris()
{
	if (TurfDebrisMeshAsset && TurfDebrisBaseMaterial && !IsValid(TurfDebrisISM))
	{
		TurfDebrisISM = NewObject<UInstancedStaticMeshComponent>(this, TEXT("TurfDebris_ISM"), RF_Transient);
		TurfDebrisISM->SetupAttachment(GetRootComponent());
		TurfDebrisISM->SetAbsolute(true, true, true);
		TurfDebrisISM->SetStaticMesh(TurfDebrisMeshAsset);
		TurfDebrisISM->SetMaterial(0, TurfDebrisBaseMaterial);
		TurfDebrisISM->SetNumCustomDataFloats(4);
		TurfDebrisISM->SetMobility(EComponentMobility::Movable);
		TurfDebrisISM->SetCollisionEnabled(ECollisionEnabled::NoCollision);
		TurfDebrisISM->SetGenerateOverlapEvents(false);
		TurfDebrisISM->SetCastShadow(false);
		TurfDebrisISM->bCastDynamicShadow = false;
		TurfDebrisISM->bCastStaticShadow = false;
		TurfDebrisISM->bCastContactShadow = false;
		TurfDebrisISM->bCastFarShadow = false;
		TurfDebrisISM->bAffectDistanceFieldLighting = false;
		TurfDebrisISM->bReceivesDecals = false;
		TurfDebrisISM->bVisibleInRayTracing = false;
		TurfDebrisISM->bAffectDynamicIndirectLighting = false;
		TurfDebrisISM->bUseAttachParentBound = false;
		TurfDebrisISM->SetBoundsScale(80.0f);
		TurfDebrisISM->SetVisibility(false, false);
		TurfDebrisISM->RegisterComponent();
		TurfDebrisParticles.Reset();
		bTurfDebrisHadInstances = false;
	}
	if (WeatherParticleMeshAsset && TurfMistBaseMaterial && !IsValid(TurfMistISM))
	{
		TurfMistISM = NewObject<UInstancedStaticMeshComponent>(this, TEXT("TurfMist_ISM"), RF_Transient);
		TurfMistISM->SetupAttachment(GetRootComponent());
		TurfMistISM->SetAbsolute(true, true, true);
		TurfMistISM->SetStaticMesh(WeatherParticleMeshAsset);
		TurfMistISM->SetMaterial(0, TurfMistBaseMaterial);
		TurfMistISM->SetNumCustomDataFloats(4);
		TurfMistISM->SetMobility(EComponentMobility::Movable);
		TurfMistISM->SetCollisionEnabled(ECollisionEnabled::NoCollision);
		TurfMistISM->SetGenerateOverlapEvents(false);
		TurfMistISM->SetCastShadow(false);
		TurfMistISM->bCastDynamicShadow = false;
		TurfMistISM->bCastStaticShadow = false;
		TurfMistISM->bCastContactShadow = false;
		TurfMistISM->bCastFarShadow = false;
		TurfMistISM->bAffectDistanceFieldLighting = false;
		TurfMistISM->bReceivesDecals = false;
		TurfMistISM->bVisibleInRayTracing = false;
		TurfMistISM->bAffectDynamicIndirectLighting = false;
		TurfMistISM->bUseAttachParentBound = false;
		TurfMistISM->SetBoundsScale(80.0f);
		TurfMistISM->SetVisibility(false, false);
		TurfMistISM->RegisterComponent();
		TurfMistParticles.Reset();
		bTurfMistHadInstances = false;
	}
}

void AFM27LiveBridgeActor::ClearTurfDebris()
{
	TurfDebrisParticles.Reset();
	TurfMistParticles.Reset();
	if (IsValid(TurfDebrisISM))
	{
		if (bTurfDebrisHadInstances || TurfDebrisISM->GetInstanceCount() > 0)
		{
			TurfDebrisISM->ClearInstances();
			TurfDebrisISM->MarkRenderStateDirty();
		}
		TurfDebrisISM->SetVisibility(false, false);
	}
	if (IsValid(TurfMistISM))
	{
		if (bTurfMistHadInstances || TurfMistISM->GetInstanceCount() > 0)
		{
			TurfMistISM->ClearInstances();
			TurfMistISM->MarkRenderStateDirty();
		}
		TurfMistISM->SetVisibility(false, false);
	}
	bTurfDebrisHadInstances = false;
	bTurfMistHadInstances = false;
}

void AFM27LiveBridgeActor::EmitReactiveDebrisBurst(
	const FVector& WorldPosCm,
	const FVector& DirCm,
	int32 BurstKind,
	int32 Count,
	float SpeedScale,
	bool bPreStepForSnapshot,
	bool bStampScar,
	int32* InOutDirtyMinY,
	int32* InOutDirtyMaxY,
	bool bFromBall)
{
	if (!bEnableTurfDebris || Count <= 0)
	{
		return;
	}
	if (!IsValid(TurfDebrisISM) || !IsValid(TurfMistISM))
	{
		InitializeTurfDebris();
		if (!IsValid(TurfDebrisISM))
		{
			return;
		}
	}

	const int32 EffSurface = GetEffectivePitchSurfaceType();
	int32 ResolvedKind = BurstKind;
	if (ResolvedKind <= 0)
	{
		if (EffSurface >= 4 && EffSurface <= 7)
		{
			ResolvedKind = 4;
		}
		else if (EffSurface == 2)
		{
			ResolvedKind = (LastEffectiveWetness > 0.65f) ? 2 : 3;
		}
		else if (LastEffectiveWetness > 0.55f)
		{
			ResolvedKind = 2;
		}
		else
		{
			ResolvedKind = 1;
		}
	}

	FVector2D Fwd2D(DirCm.X, DirCm.Y);
	if (Fwd2D.SizeSquared() < 1e-4)
	{
		Fwd2D = FVector2D(1.0, 0.0);
	}
	else
	{
		Fwd2D.Normalize();
	}
	const FVector2D Right2D(-Fwd2D.Y, Fwd2D.X);

	if (bStampScar && bEnableLiveMatchWear)
	{
		int32 LocalMinY = LiveWearHeight;
		int32 LocalMaxY = -1;
		int32& MinYRef = InOutDirtyMinY ? *InOutDirtyMinY : LocalMinY;
		int32& MaxYRef = InOutDirtyMaxY ? *InOutDirtyMaxY : LocalMaxY;
		const float ScarWear = (ResolvedKind == 1) ? 0.62f : ((ResolvedKind == 4) ? 0.52f : 0.28f);
		for (int32 s = 0; s < 14; ++s)
		{
			const float T = static_cast<float>(s) / 13.0f;
			// Slide scar leads directly INTO WorldPosCm where the rooster-tail erupts
			const float BackDist = (T - 1.0f) * 125.0f;
			const float Arc = FMath::Sin(T * PI) * 9.0f;
			const FVector ScarPos(
				WorldPosCm.X + Fwd2D.X * BackDist + Right2D.X * Arc,
				WorldPosCm.Y + Fwd2D.Y * BackDist + Right2D.Y * Arc,
				0.0);
			const float Env = 0.50f + 0.50f * FMath::Sin(T * PI);
			StampLiveWearDisc(ScarPos, Fwd2D, FMath::Lerp(13.0f, 8.5f, T), 0.94f * Env, ScarWear * Env, MinYRef, MaxYRef);
		}
		if (!InOutDirtyMinY && LocalMaxY >= LocalMinY)
		{
			UploadLiveWearRows(LocalMinY, LocalMaxY);
			BindLiveWearTextureToTurfMids();
		}
	}

	// Earth, grass and rubber crumbs. A bad pitch gives clods in the rain too, together with the water
	const bool bBitsDone = WorldPosCm.Z <= 15.0 && !bPreStepForSnapshot && ResolvedKind != 4
		&& ThrowTurfBits(WorldPosCm, FVector(Fwd2D.X, Fwd2D.Y, 0.0), ResolvedKind, Count, SpeedScale, bFromBall);
	if (bBitsDone && ResolvedKind != 2)
	{
		return;
	}
	// Water from a wet pitch. What drips off post and bar keeps its old look
	if (ResolvedKind == 2 && WorldPosCm.Z <= 15.0 && !bPreStepForSnapshot && SplashWater(WorldPosCm, FVector(Fwd2D.X, Fwd2D.Y, 0.0), Count, SpeedScale, bFromBall))
	{
		return;
	}

	auto PreStepParticle = [this](FFM27DebrisParticle& P, float MinT, float MaxT)
	{
		const float StepT = FMath::Lerp(MinT, MaxT, NextDebrisRand01());
		const int32 SubSteps = 6;
		const float SubDt = StepT / static_cast<float>(SubSteps);
		for (int32 st = 0; st < SubSteps; ++st)
		{
			const float Damp = FMath::Exp(-P.Drag * SubDt);
			P.Vel.X *= Damp;
			P.Vel.Y *= Damp;
			P.Vel.Z += P.GravityZ * SubDt;
			P.Pos += P.Vel * SubDt;
			if (P.Pos.Z < 1.0)
			{
				P.Pos.Z = 1.0;
				P.Vel.Z = FMath::Abs(P.Vel.Z) * P.Bounce;
			}
			P.Rot += FRotator(P.AngVelDeg.X * SubDt, P.AngVelDeg.Y * SubDt, P.AngVelDeg.Z * SubDt);
			P.Life += SubDt;
		}
	};

	const int32 SolidCount = FMath::Clamp(Count, 1, 110);
	const int32 Overflow = (TurfDebrisParticles.Num() + SolidCount) - MaxTurfDebrisParticles;
	if (Overflow > 0)
	{
		TurfDebrisParticles.RemoveAt(0, FMath::Min(Overflow, TurfDebrisParticles.Num()), EAllowShrinking::No);
	}

	// Mineral palette calibrated to Wikimedia Commons real-photo references (Ascheplatz dusty brick-clay, gravel, sand)
	FLinearColor MineralCol(0.245f, 0.115f, 0.082f, 1.0f); // Dusty brick-terracotta Clay default
	if (EffSurface == 5)
	{
		MineralCol = FLinearColor(0.21f, 0.205f, 0.195f, 1.0f); // Gravel stone dust
	}
	else if (EffSurface == 7)
	{
		MineralCol = FLinearColor(0.35f, 0.27f, 0.16f, 1.0f);   // Warm natural sand
	}
	else if (EffSurface == 4)
	{
		MineralCol = FLinearColor(0.24f, 0.165f, 0.105f, 1.0f); // Mixed ochre dirt
	}

	// 1. Spawn realistic real-world scale micro-granules / shredded grass blades in a tight low rooster-tail
	const bool bElevatedSource = (WorldPosCm.Z > 15.0);
	for (int32 k = 0; k < SolidCount; ++k)
	{
		FFM27DebrisParticle P;
		const float R0 = NextDebrisRand01();
		const float R1 = NextDebrisRand01();
		const float R2 = NextDebrisRand01();
		const float R3 = NextDebrisRand01();
		const float R4 = NextDebrisRand01();

		const float AlongSpread = bElevatedSource ? ((R0 - 0.5f) * 24.0f) : FMath::Lerp(-32.0f, 14.0f, R0);
		const float LatSpread = (R1 - 0.5f) * 20.0f;
		const double SpawnZ = bElevatedSource ? (WorldPosCm.Z + (R2 - 0.5) * 10.0) : (1.2 + R2 * 2.5);
		P.Pos = FVector(
			WorldPosCm.X + Fwd2D.X * AlongSpread + Right2D.X * LatSpread,
			WorldPosCm.Y + Fwd2D.Y * AlongSpread + Right2D.Y * LatSpread,
			SpawnZ);

		// Tight directional forward-and-up rooster-tail (or outward-and-down cascade for elevated crossbar/post strikes)
		const float FwdSpd = (bElevatedSource ? FMath::Lerp(35.0f, 145.0f, R2) : FMath::Lerp(145.0f, 320.0f, R2)) * SpeedScale;
		const float LatSpd = (R3 - 0.5f) * 115.0f * SpeedScale;
		float UpSpd = bElevatedSource
			? (static_cast<float>(DirCm.Z) * 120.0f + FMath::Lerp(-75.0f, 95.0f, R4)) * SpeedScale
			: FMath::Lerp(75.0f, 195.0f, R4 * R4) * SpeedScale;

		P.Rot = FRotator(R0 * 360.0, R1 * 360.0, R2 * 360.0);
		P.AngVelDeg = FVector((R1 - 0.5f) * 760.0, (R2 - 0.5f) * 760.0, (R3 - 0.5f) * 760.0);
		P.Life = 0.0f;
		P.GravityZ = -980.0f;
		P.Drag = 1.6f;
		P.Bounce = 0.22f;

		if (ResolvedKind == 1)
		{
			// Grass / Hybrid slide: fine dark soil crumbs (0.5..1.3 cm) + 42% thin shredded grass blades
			const bool bGrassBlade = (R0 > 0.58f);
			if (bGrassBlade)
			{
				const float S = FMath::Lerp(0.32f, 0.62f, R3);
				P.BaseScale = FVector(S * 2.1, S * 0.24, S * 0.14);
				P.CustomData[0] = FMath::Lerp(0.036f, 0.068f, R4);
				P.CustomData[1] = FMath::Lerp(0.085f, 0.138f, R4);
				P.CustomData[2] = FMath::Lerp(0.018f, 0.032f, R4);
				P.CustomData[3] = 0.60f;
				P.Drag = 3.0f;
				P.MaxLife = FMath::Lerp(0.45f, 0.80f, R1);
			}
			else
			{
				const float S = FMath::Lerp(0.20f, 0.48f, R3);
				P.BaseScale = FVector(S * FMath::Lerp(0.85f, 1.28f, R1), S, S * FMath::Lerp(0.65f, 1.05f, R2));
				const float WetDark = FMath::Lerp(1.0f, 0.58f, LastEffectiveWetness);
				P.CustomData[0] = FMath::Lerp(0.036f, 0.064f, R4) * WetDark;
				P.CustomData[1] = FMath::Lerp(0.025f, 0.045f, R4) * WetDark;
				P.CustomData[2] = FMath::Lerp(0.014f, 0.026f, R4) * WetDark;
				P.CustomData[3] = FMath::Lerp(0.88f, 0.28f, LastEffectiveWetness);
				P.MaxLife = FMath::Lerp(0.48f, 0.82f, R1);
			}
		}
		else if (ResolvedKind == 2)
		{
			// Rain / puddle splash: fine glistening droplets (100% pure water drops for elevated crossbar/post shake-off)
			const bool bWaterDrop = bElevatedSource || (R0 < 0.72f);
			if (!bElevatedSource)
			{
				UpSpd = FMath::Lerp(95.0f, 235.0f, R4) * SpeedScale;
			}
			if (bWaterDrop)
			{
				const float S = bElevatedSource ? FMath::Lerp(0.32f, 0.58f, R3) : FMath::Lerp(0.13f, 0.27f, R3);
				P.BaseScale = FVector(S * 1.85, S * 0.65, S * 0.65);
				P.CustomData[0] = FMath::Lerp(0.72f, 0.88f, R4);
				P.CustomData[1] = FMath::Lerp(0.79f, 0.92f, R4);
				P.CustomData[2] = FMath::Lerp(0.84f, 0.96f, R4);
				P.CustomData[3] = 0.04f;
				P.Drag = 1.9f;
				P.Bounce = 0.05f;
				P.MaxLife = FMath::Lerp(0.36f, 0.62f, R1);
			}
			else
			{
				const float S = FMath::Lerp(0.16f, 0.34f, R3);
				P.BaseScale = FVector(S, S * 0.90, S * 0.75);
				P.CustomData[0] = 0.024f;
				P.CustomData[1] = 0.018f;
				P.CustomData[2] = 0.011f;
				P.CustomData[3] = 0.22f;
				P.MaxLife = FMath::Lerp(0.42f, 0.70f, R1);
			}
		}
		else if (ResolvedKind == 3)
		{
			// 3G black SBR rubber-crumb granules (0.4..0.9 cm crisp dark pellets matching real turf reference)
			const bool bCrumb = (R0 < 0.86f);
			UpSpd = FMath::Lerp(80.0f, 185.0f, R4) * SpeedScale;
			if (bCrumb)
			{
				const float S = FMath::Lerp(0.15f, 0.34f, R3);
				P.BaseScale = FVector(S, S * 0.92, S * 0.78);
				P.CustomData[0] = FMath::Lerp(0.012f, 0.022f, R4);
				P.CustomData[1] = FMath::Lerp(0.013f, 0.023f, R4);
				P.CustomData[2] = FMath::Lerp(0.015f, 0.026f, R4);
				P.CustomData[3] = 0.66f;
				P.Bounce = 0.44f;
				P.MaxLife = FMath::Lerp(0.48f, 0.80f, R1);
			}
			else
			{
				const float S = FMath::Lerp(0.24f, 0.45f, R3);
				P.BaseScale = FVector(S * 2.0, S * 0.22, S * 0.14);
				P.CustomData[0] = 0.028f;
				P.CustomData[1] = 0.118f;
				P.CustomData[2] = 0.032f;
				P.CustomData[3] = 0.48f;
				P.MaxLife = FMath::Lerp(0.40f, 0.68f, R1);
			}
		}
		else
		{
			// Non-grass crisp fine mineral grit grains ONLY (0.4..0.85 cm); dust clouds live in TurfMistISM!
			const float WetDark = FMath::Lerp(1.0f, 0.58f, LastEffectiveWetness);
			const float S = FMath::Lerp(0.14f, 0.32f, R3);
			P.BaseScale = FVector(S, S * 0.90, S * 0.75);
			const float Tone = FMath::Lerp(0.78f, 1.18f, R4) * WetDark;
			P.CustomData[0] = FMath::Clamp(MineralCol.R * Tone, 0.01f, 0.95f);
			P.CustomData[1] = FMath::Clamp(MineralCol.G * Tone, 0.01f, 0.95f);
			P.CustomData[2] = FMath::Clamp(MineralCol.B * Tone, 0.01f, 0.95f);
			P.CustomData[3] = FMath::Lerp(0.92f, 0.30f, LastEffectiveWetness);
			P.MaxLife = FMath::Lerp(0.42f, 0.74f, R1);
		}

		P.Vel = FVector(
			Fwd2D.X * FwdSpd + Right2D.X * LatSpd,
			Fwd2D.Y * FwdSpd + Right2D.Y * LatSpd,
			UpSpd);
		if (ResolvedKind == 2)
		{
			P.Rot = P.Vel.Rotation();
			P.AngVelDeg = FVector::ZeroVector;
		}
		if (bPreStepForSnapshot)
		{
			PreStepParticle(P, 0.03f, 0.22f);
		}
		TurfDebrisParticles.Add(P);
	}

	// 2. Spawn soft translucent mist / water-spray / mineral dust puffs in TurfMistISM (zero opaque "rocks")
	if (IsValid(TurfMistISM))
	{
		int32 MistCount = 0;
		if (ResolvedKind == 1)      { MistCount = FMath::Clamp(Count / 4, 6, 18); }
		else if (ResolvedKind == 2) { MistCount = FMath::Clamp(Count / 2, 14, 34); }
		else if (ResolvedKind == 3) { MistCount = FMath::Clamp(Count / 8, 4, 10); }
		else                        { MistCount = FMath::Clamp((Count * 3) / 5, 16, 40); }

		const int32 MistOverflow = (TurfMistParticles.Num() + MistCount) - MaxTurfMistParticles;
		if (MistOverflow > 0)
		{
			TurfMistParticles.RemoveAt(0, FMath::Min(MistOverflow, TurfMistParticles.Num()), EAllowShrinking::No);
		}

		for (int32 m = 0; m < MistCount; ++m)
		{
			FFM27DebrisParticle M;
			const float R0 = NextDebrisRand01();
			const float R1 = NextDebrisRand01();
			const float R2 = NextDebrisRand01();
			const float R3 = NextDebrisRand01();
			const float R4 = NextDebrisRand01();

			const float Along = bElevatedSource ? ((R0 - 0.5f) * 28.0f) : FMath::Lerp(-55.0f, 18.0f, R0);
			const float Lat = (R1 - 0.5f) * 26.0f;
			const double MistSpawnZ = bElevatedSource ? (WorldPosCm.Z + (R2 - 0.5) * 14.0) : (4.0 + R2 * 8.0);
			M.Pos = FVector(
				WorldPosCm.X + Fwd2D.X * Along + Right2D.X * Lat,
				WorldPosCm.Y + Fwd2D.Y * Along + Right2D.Y * Lat,
				MistSpawnZ);
			M.Rot = FRotator((R0 - 0.5f) * 24.0, R1 * 360.0, (R2 - 0.5f) * 24.0);
			M.AngVelDeg = FVector(0.0, (R3 - 0.5f) * 65.0, 0.0);
			M.Life = 0.0f;
			M.Bounce = 0.0f;

			if (ResolvedKind == 2)
			{
				// Translucent misty water spray plume (glinting off wet grass or cascading off struck crossbar/post)
				const float Dia = bElevatedSource ? FMath::Lerp(22.0f, 44.0f, R3) : FMath::Lerp(14.0f, 30.0f, R3);
				M.BaseScale = FVector(Dia * 1.15, Dia * 1.15, Dia * 0.90);
				M.ExpandRate = 0.85f;
				M.GravityZ = bElevatedSource ? -420.0f : -260.0f;
				M.Drag = 2.6f;
				M.MaxLife = FMath::Lerp(0.45f, 0.82f, R1);
				const float Tint = FMath::Lerp(0.80f, 0.96f, R4);
				M.CustomData[0] = Tint * 0.92f;
				M.CustomData[1] = Tint * 0.96f;
				M.CustomData[2] = Tint;
				M.CustomData[3] = bElevatedSource ? FMath::Lerp(0.38f, 0.62f, R2) : FMath::Lerp(0.24f, 0.44f, R2);
				M.Vel = FVector(
					Fwd2D.X * (bElevatedSource ? FMath::Lerp(30.0f, 120.0f, R2) : FMath::Lerp(110.0f, 240.0f, R2)) * SpeedScale + Right2D.X * (R3 - 0.5f) * 110.0f,
					Fwd2D.Y * (bElevatedSource ? FMath::Lerp(30.0f, 120.0f, R2) : FMath::Lerp(110.0f, 240.0f, R2)) * SpeedScale + Right2D.Y * (R3 - 0.5f) * 110.0f,
					(bElevatedSource ? FMath::Lerp(-65.0f, 55.0f, R4) : FMath::Lerp(65.0f, 165.0f, R4)) * SpeedScale);
			}
			else if (ResolvedKind == 4)
			{
				// Billowing terracotta / grey / golden mineral dust cloud (soft translucent smoke, zero rocks!)
				const float Dia = FMath::Lerp(18.0f, 42.0f, R3);
				M.BaseScale = FVector(Dia * 1.25, Dia * 1.25, Dia * 0.82);
				M.ExpandRate = 0.95f;
				M.GravityZ = -95.0f;
				M.Drag = 3.4f;
				M.MaxLife = FMath::Lerp(0.75f, 1.20f, R1);
				const float Lift = FMath::Lerp(1.15f, 1.42f, R4) * FMath::Lerp(1.0f, 0.62f, LastEffectiveWetness);
				M.CustomData[0] = FMath::Clamp(MineralCol.R * Lift, 0.04f, 0.90f);
				M.CustomData[1] = FMath::Clamp(MineralCol.G * Lift, 0.04f, 0.90f);
				M.CustomData[2] = FMath::Clamp(MineralCol.B * Lift, 0.04f, 0.90f);
				M.CustomData[3] = FMath::Lerp(0.26f, 0.50f, R2) * FMath::Lerp(1.0f, 0.35f, LastEffectiveWetness);
				M.Vel = FVector(
					Fwd2D.X * FMath::Lerp(80.0f, 190.0f, R2) * SpeedScale + Right2D.X * (R3 - 0.5f) * 95.0f,
					Fwd2D.Y * FMath::Lerp(80.0f, 190.0f, R2) * SpeedScale + Right2D.Y * (R3 - 0.5f) * 95.0f,
					FMath::Lerp(48.0f, 118.0f, R4) * SpeedScale);
			}
			else if (ResolvedKind == 3)
			{
				// Subtle dark rubber-crumb dust haze near turf roots
				const float Dia = FMath::Lerp(11.0f, 20.0f, R3);
				M.BaseScale = FVector(Dia, Dia, Dia * 0.72);
				M.ExpandRate = 0.55f;
				M.GravityZ = -180.0f;
				M.Drag = 3.2f;
				M.MaxLife = FMath::Lerp(0.45f, 0.75f, R1);
				M.CustomData[0] = 0.055f;
				M.CustomData[1] = 0.058f;
				M.CustomData[2] = 0.062f;
				M.CustomData[3] = FMath::Lerp(0.14f, 0.24f, R2);
				M.Vel = FVector(
					Fwd2D.X * FMath::Lerp(75.0f, 155.0f, R2) * SpeedScale + Right2D.X * (R3 - 0.5f) * 70.0f,
					Fwd2D.Y * FMath::Lerp(75.0f, 155.0f, R2) * SpeedScale + Right2D.Y * (R3 - 0.5f) * 70.0f,
					FMath::Lerp(35.0f, 88.0f, R4) * SpeedScale);
			}
			else
			{
				// Grass slide: subtle low earthy mist / damp soil haze right above the gouged scar
				const float Dia = FMath::Lerp(13.0f, 25.0f, R3);
				M.BaseScale = FVector(Dia * 1.15, Dia * 1.15, Dia * 0.76);
				M.ExpandRate = 0.70f;
				M.GravityZ = -160.0f;
				M.Drag = 3.2f;
				M.MaxLife = FMath::Lerp(0.50f, 0.85f, R1);
				M.CustomData[0] = FMath::Lerp(0.12f, 0.17f, R4);
				M.CustomData[1] = FMath::Lerp(0.095f, 0.135f, R4);
				M.CustomData[2] = FMath::Lerp(0.060f, 0.088f, R4);
				M.CustomData[3] = FMath::Lerp(0.18f, 0.30f, R2);
				M.Vel = FVector(
					Fwd2D.X * FMath::Lerp(80.0f, 175.0f, R2) * SpeedScale + Right2D.X * (R3 - 0.5f) * 80.0f,
					Fwd2D.Y * FMath::Lerp(80.0f, 175.0f, R2) * SpeedScale + Right2D.Y * (R3 - 0.5f) * 80.0f,
					FMath::Lerp(38.0f, 96.0f, R4) * SpeedScale);
			}

			if (bPreStepForSnapshot)
			{
				PreStepParticle(M, 0.06f, 0.30f);
			}
			TurfMistParticles.Add(M);
		}
	}

	if (bPreStepForSnapshot)
	{
		UploadTurfDebrisInstances();
		FlushRenderingCommands();
	}
}

#if WITH_EDITOR
void AFM27LiveBridgeActor::TriggerReactiveDebrisBurstForTest(const FVector& WorldPosCm, const FVector& DirCm, int32 BurstKind, int32 Count)
{
	EmitReactiveDebrisBurst(WorldPosCm, DirCm, BurstKind, Count, 1.0f, true, true);
	UE_LOG(LogTemp, Log, TEXT("[FM27LiveBridge] TriggerReactiveDebrisBurstForTest(kind=%d, count=%d, solid=%d, mist=%d)"),
		BurstKind, Count, TurfDebrisParticles.Num(), TurfMistParticles.Num());
}
#endif // WITH_EDITOR

void AFM27LiveBridgeActor::UpdateTurfDebris(float DeltaTime)
{
	if (!IsValid(TurfDebrisISM) && !IsValid(TurfMistISM))
	{
		return;
	}
	const float Dt = FMath::Clamp(DeltaTime, 0.001f, 0.05f);
	if (TurfDebrisParticles.Num() == 0 && TurfMistParticles.Num() == 0)
	{
		if (bTurfDebrisHadInstances || bTurfMistHadInstances)
		{
			UploadTurfDebrisInstances();
		}
		return;
	}

	auto StepPool = [Dt](TArray<FFM27DebrisParticle>& Pool)
	{
		for (int32 i = Pool.Num() - 1; i >= 0; --i)
		{
			FFM27DebrisParticle& P = Pool[i];
			P.Life += Dt;
			if (P.Life >= P.MaxLife)
			{
				Pool.RemoveAtSwap(i, 1, EAllowShrinking::No);
				continue;
			}
			const float Damp = FMath::Exp(-P.Drag * Dt);
			P.Vel.X *= Damp;
			P.Vel.Y *= Damp;
			P.Vel.Z += P.GravityZ * Dt;
			P.Pos += P.Vel * Dt;
			if (P.Pos.Z < 1.0)
			{
				P.Pos.Z = 1.0;
				if (P.Vel.Z < -35.0 && P.Bounce > 0.01f)
				{
					P.Vel.Z = -P.Vel.Z * P.Bounce;
					P.Vel.X *= 0.62;
					P.Vel.Y *= 0.62;
				}
				else
				{
					P.Vel.Z = 0.0;
					P.Vel.X *= 0.45;
					P.Vel.Y *= 0.45;
				}
			}
			P.Rot += FRotator(P.AngVelDeg.X * Dt, P.AngVelDeg.Y * Dt, P.AngVelDeg.Z * Dt);
		}
	};
	StepPool(TurfDebrisParticles);
	StepPool(TurfMistParticles);
	UploadTurfDebrisInstances();
}

void AFM27LiveBridgeActor::UploadTurfDebrisInstances()
{
	auto UploadPool = [](UInstancedStaticMeshComponent* ISM, const TArray<FFM27DebrisParticle>& Pool, bool& bHadInstances, bool bIsMist)
	{
		if (!IsValid(ISM))
		{
			return;
		}
		const int32 ActiveCount = Pool.Num();
		if (ActiveCount <= 0)
		{
			if (bHadInstances)
			{
				ISM->ClearInstances();
				ISM->SetVisibility(false, false);
				ISM->MarkRenderStateDirty();
				bHadInstances = false;
			}
			return;
		}
		TArray<FTransform> Transforms;
		Transforms.Reserve(ActiveCount);
		for (int32 i = 0; i < ActiveCount; ++i)
		{
			const FFM27DebrisParticle& P = Pool[i];
			const float LifeFrac = FMath::Clamp(P.Life / FMath::Max(P.MaxLife, 0.01f), 0.0f, 1.0f);
			const float Grow = bIsMist ? (1.0f + LifeFrac * P.ExpandRate) : ((LifeFrac > 0.72f) ? FMath::Clamp((1.0f - LifeFrac) / 0.28f, 0.05f, 1.0f) : 1.0f);
			Transforms.Emplace(P.Rot.Quaternion(), P.Pos, P.BaseScale * static_cast<double>(Grow));
		}
		ISM->ClearInstances();
		if (ISM->NumCustomDataFloats != 4)
		{
			ISM->SetNumCustomDataFloats(4);
		}
		ISM->AddInstances(Transforms, false, true);
		for (int32 i = 0; i < ActiveCount; ++i)
		{
			const FFM27DebrisParticle& P = Pool[i];
			float Cd[4] = { P.CustomData[0], P.CustomData[1], P.CustomData[2], P.CustomData[3] };
			if (bIsMist)
			{
				const float LifeFrac = FMath::Clamp(P.Life / FMath::Max(P.MaxLife, 0.01f), 0.0f, 1.0f);
				const float AlphaFade = FMath::Sin(FMath::Clamp(LifeFrac, 0.0f, 1.0f) * PI);
				Cd[3] = P.CustomData[3] * FMath::Clamp(0.25f + 0.75f * AlphaFade, 0.0f, 1.0f);
			}
			ISM->SetCustomData(i, TArrayView<const float>(Cd, 4), (i == ActiveCount - 1));
		}
		ISM->SetVisibility(true, false);
		ISM->MarkRenderStateDirty();
		bHadInstances = true;
	};

	UploadPool(TurfDebrisISM, TurfDebrisParticles, bTurfDebrisHadInstances, false);
	UploadPool(TurfMistISM, TurfMistParticles, bTurfMistHadInstances, true);
}
