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

namespace FM27Bridge_Reactive
{
// ============================================================================
// Phase 3B: Match-Reactive Emissive LED Perimeter & Dynamic Jumbotrons,
// MegaLights Colored Bounce, BallContact Pitch-Furniture Physics,
// NOAA Physical Sun Position, and IsWinterBall Swap
// ============================================================================
	// Compact 5x7 uppercase/digit/symbol bitmap font (each row is 5 LSB bits, MSB=leftmost pixel)
	static void GetGlyph5x7(TCHAR Ch, uint8 OutRows[7])
	{
		for (int32 r = 0; r < 7; ++r) { OutRows[r] = 0; }
		const TCHAR U = FChar::ToUpper(Ch);
		static const struct { TCHAR C; uint8 R[7]; } Table[] = {
			{ '0', {0x0E,0x11,0x13,0x15,0x19,0x11,0x0E} },
			{ '1', {0x04,0x0C,0x04,0x04,0x04,0x04,0x0E} },
			{ '2', {0x0E,0x11,0x01,0x06,0x08,0x10,0x1F} },
			{ '3', {0x1F,0x02,0x04,0x06,0x01,0x11,0x0E} },
			{ '4', {0x02,0x06,0x0A,0x12,0x1F,0x02,0x02} },
			{ '5', {0x1F,0x10,0x1E,0x01,0x01,0x11,0x0E} },
			{ '6', {0x06,0x08,0x10,0x1E,0x11,0x11,0x0E} },
			{ '7', {0x1F,0x01,0x02,0x04,0x08,0x08,0x08} },
			{ '8', {0x0E,0x11,0x11,0x0E,0x11,0x11,0x0E} },
			{ '9', {0x0E,0x11,0x11,0x0F,0x01,0x02,0x0C} },
			{ 'A', {0x0E,0x11,0x11,0x1F,0x11,0x11,0x11} },
			{ 'B', {0x1E,0x11,0x11,0x1E,0x11,0x11,0x1E} },
			{ 'C', {0x0E,0x11,0x10,0x10,0x10,0x11,0x0E} },
			{ 'D', {0x1C,0x12,0x11,0x11,0x11,0x12,0x1C} },
			{ 'E', {0x1F,0x10,0x10,0x1E,0x10,0x10,0x1F} },
			{ 'F', {0x1F,0x10,0x10,0x1E,0x10,0x10,0x10} },
			{ 'G', {0x0E,0x11,0x10,0x17,0x11,0x11,0x0F} },
			{ 'H', {0x11,0x11,0x11,0x1F,0x11,0x11,0x11} },
			{ 'I', {0x0E,0x04,0x04,0x04,0x04,0x04,0x0E} },
			{ 'J', {0x07,0x02,0x02,0x02,0x02,0x12,0x0C} },
			{ 'K', {0x11,0x12,0x14,0x18,0x14,0x12,0x11} },
			{ 'L', {0x10,0x10,0x10,0x10,0x10,0x10,0x1F} },
			{ 'M', {0x11,0x1B,0x15,0x15,0x11,0x11,0x11} },
			{ 'N', {0x11,0x19,0x15,0x13,0x11,0x11,0x11} },
			{ 'O', {0x0E,0x11,0x11,0x11,0x11,0x11,0x0E} },
			{ 'P', {0x1E,0x11,0x11,0x1E,0x10,0x10,0x10} },
			{ 'Q', {0x0E,0x11,0x11,0x11,0x15,0x12,0x0D} },
			{ 'R', {0x1E,0x11,0x11,0x1E,0x14,0x12,0x11} },
			{ 'S', {0x0F,0x10,0x10,0x0E,0x01,0x01,0x1E} },
			{ 'T', {0x1F,0x04,0x04,0x04,0x04,0x04,0x04} },
			{ 'U', {0x11,0x11,0x11,0x11,0x11,0x11,0x0E} },
			{ 'V', {0x11,0x11,0x11,0x11,0x11,0x0A,0x04} },
			{ 'W', {0x11,0x11,0x11,0x15,0x15,0x1B,0x11} },
			{ 'X', {0x11,0x11,0x0A,0x04,0x0A,0x11,0x11} },
			{ 'Y', {0x11,0x11,0x0A,0x04,0x04,0x04,0x04} },
			{ 'Z', {0x1F,0x01,0x02,0x04,0x08,0x10,0x1F} },
			{ ':', {0x00,0x04,0x04,0x00,0x04,0x04,0x00} },
			{ '-', {0x00,0x00,0x00,0x1F,0x00,0x00,0x00} },
			{ '!', {0x04,0x04,0x04,0x04,0x04,0x00,0x04} },
			{ '+', {0x00,0x04,0x04,0x1F,0x04,0x04,0x00} },
		};
		for (const auto& Entry : Table)
		{
			if (Entry.C == U)
			{
				FMemory::Memcpy(OutRows, Entry.R, 7);
				return;
			}
		}
	}

	static FColor LinearToSrgbColor8(const FLinearColor& C)
	{
		return C.ToFColor(true);
	}
} // namespace FM27Bridge_Reactive
using namespace FM27Bridge_Reactive;

void AFM27LiveBridgeActor::InitializeReactiveStadiumSystems()
{
	UWorld* World = GetWorld();
	if (!World)
	{
		return;
	}

	// 1. Dynamic 512x256 Jumbotron / Scoreboard texture + MID
	static constexpr int32 JumboW = 512;
	static constexpr int32 JumboH = 256;
	if (!IsValid(JumbotronTex))
	{
		JumbotronTex = UTexture2D::CreateTransient(JumboW, JumboH, PF_B8G8R8A8);
		if (JumbotronTex)
		{
			JumbotronTex->SRGB = true;
			JumbotronTex->Filter = TF_Bilinear;
			JumbotronTex->AddressX = TA_Clamp;
			JumbotronTex->AddressY = TA_Clamp;
			JumbotronTex->NeverStream = true;
			JumbotronTex->UpdateResource();
		}
		JumbotronPixels.SetNumZeroed(JumboW * JumboH);
	}
	if (!IsValid(JumbotronMid) && JumbotronBaseMaterial)
	{
		JumbotronMid = UMaterialInstanceDynamic::Create(JumbotronBaseMaterial, this);
		if (JumbotronMid && JumbotronTex)
		{
			JumbotronMid->SetTextureParameterValue(TEXT("ScoreboardTex"), JumbotronTex);
		}
	}
	if (!IsValid(LedPerimeterMid) && LedPerimeterBaseMaterial)
	{
		LedPerimeterMid = UMaterialInstanceDynamic::Create(LedPerimeterBaseMaterial, this);
	}

	// 2. Spawn pitchside reactive LED perimeter panels (North, West, East — open corners for corner flags!)
	if (bEnableReactiveLEDs && LedPerimeterActors.Num() == 0 && LedPerimeterMeshAsset && IsValid(LedPerimeterMid))
	{
		auto SpawnLedSeg = [&](const FVector& Loc, const FRotator& Rot, const FVector& Scale)
		{
			FActorSpawnParameters Sp;
			Sp.ObjectFlags |= RF_Transient;
			Sp.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
			if (AStaticMeshActor* Panel = World->SpawnActor<AStaticMeshActor>(AStaticMeshActor::StaticClass(), Loc, Rot, Sp))
			{
				if (UStaticMeshComponent* Smc = Panel->GetStaticMeshComponent())
				{
					Smc->SetMobility(EComponentMobility::Movable);
					Smc->SetStaticMesh(LedPerimeterMeshAsset);
					Smc->SetMaterial(0, LedPerimeterMid);
					Smc->SetCastShadow(true);
					Smc->SetCollisionEnabled(ECollisionEnabled::NoCollision);
				}
				Panel->SetActorScale3D(Scale);
				LedPerimeterActors.Add(Panel);
			}
		};

		// North touchline (Y = +3650 cm, facing -Y toward pitch/camera, 10 segments x 10.2 m = 102 m)
		for (int32 i = 0; i < 10; ++i)
		{
			const double X = -4590.0 + static_cast<double>(i) * 1020.0;
			SpawnLedSeg(FVector(X, 3650.0, 1.0), FRotator(0.0, 0.0, 0.0), FVector(10.16, 1.0, 1.0));
		}
		// West & East goal-ends (X = ±5560 cm, facing inward toward pitch, 6 segments x 10.6 m = 63.6 m)
		for (int32 i = 0; i < 6; ++i)
		{
			const double Y = -2650.0 + static_cast<double>(i) * 1060.0;
			SpawnLedSeg(FVector(-5560.0, Y, 1.0), FRotator(0.0, 90.0, 0.0), FVector(10.56, 1.0, 1.0));
			SpawnLedSeg(FVector(5560.0, Y, 1.0), FRotator(0.0, -90.0, 0.0), FVector(10.56, 1.0, 1.0));
		}
	}

	// 3. Spawn 7 uniform, non-overlapping MegaLights ARectLight colored bounce strips along North/West/East LEDs
	if (bEnableReactiveLEDs && LedBounceLights.Num() == 0)
	{
		struct FBounceSpec { FVector Pos; FRotator Rot; float Width; };
		static const FBounceSpec Specs[7] = {
			{ FVector(-3900.0, 3620.0, 48.0), FRotator(-14.0, -90.0, 0.0), 1960.0f },
			{ FVector(-1950.0, 3620.0, 48.0), FRotator(-14.0, -90.0, 0.0), 1960.0f },
			{ FVector(    0.0, 3620.0, 48.0), FRotator(-14.0, -90.0, 0.0), 1960.0f },
			{ FVector( 1950.0, 3620.0, 48.0), FRotator(-14.0, -90.0, 0.0), 1960.0f },
			{ FVector( 3900.0, 3620.0, 48.0), FRotator(-14.0, -90.0, 0.0), 1960.0f },
			{ FVector(-5530.0,    0.0, 48.0), FRotator(-14.0,   0.0, 0.0), 3200.0f },
			{ FVector( 5530.0,    0.0, 48.0), FRotator(-14.0, 180.0, 0.0), 3200.0f },
		};
		for (int32 i = 0; i < 7; ++i)
		{
			FActorSpawnParameters Sp;
			Sp.ObjectFlags |= RF_Transient;
			Sp.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
			if (ARectLight* RL = World->SpawnActor<ARectLight>(ARectLight::StaticClass(), Specs[i].Pos, Specs[i].Rot, Sp))
			{
				if (URectLightComponent* Comp = Cast<URectLightComponent>(RL->GetLightComponent()))
				{
					Comp->SetMobility(EComponentMobility::Movable);
					Comp->SetIntensityUnits(ELightUnits::Lumens);
					Comp->SetIntensity(36000.0f);
					Comp->SetSourceWidth(Specs[i].Width);
					Comp->SetSourceHeight(80.0f);
					Comp->SetAttenuationRadius(240.0f); // R5h: was 1120; real board spill is a faint 1-2 m gradient, not a band
					Comp->SetBarnDoorAngle(88.0f); // R5h: was 72; the barn-door cut drew a hard edge on the turf
					Comp->SetBarnDoorLength(18.0f);
					Comp->SetLightColor(CrowdHomePrimary);
					Comp->SetCastShadows(false);
					Comp->bAllowMegaLights = true;
					Comp->MegaLightsShadowMethod = EMegaLightsShadowMethod::RayTracing;
				}
				LedBounceLights.Add(RL);
			}
		}
	}

	RenderJumbotronTexture();
	UpdateReactiveStadiumSystems(0.016f);
}

void AFM27LiveBridgeActor::DestroyReactiveStadiumSystems()
{
	for (const TWeakObjectPtr<UStaticMeshComponent>& WeakSmc : HiddenGlbAdboardComps)
	{
		if (UStaticMeshComponent* Smc = WeakSmc.Get())
		{
			Smc->SetHiddenInGame(false, false);
		}
	}
	HiddenGlbAdboardComps.Empty();

	for (AStaticMeshActor* Act : LedPerimeterActors)
	{
		if (IsValid(Act))
		{
			Act->Destroy();
		}
	}
	LedPerimeterActors.Empty();

	if (IsValid(FasciaScoreboardActor))
	{
		FasciaScoreboardActor->Destroy();
		FasciaScoreboardActor = nullptr;
	}

	for (ARectLight* RL : LedBounceLights)
	{
		if (IsValid(RL))
		{
			RL->Destroy();
		}
	}
	LedBounceLights.Empty();
	JumbotronTex = nullptr;
	JumbotronPixels.Empty();
	LedPerimeterMid = nullptr;
	JumbotronMid = nullptr;
	BallMid = nullptr;
	GoalPostMids.Empty();
	for (int32 i = 0; i < 4; ++i)
	{
		CornerFlagPoleMids[i] = nullptr;
		CornerFlagClothMids[i] = nullptr;
	}
}

void AFM27LiveBridgeActor::SyncStadiumAdboardsAndScreens(AActor* TargetStadiumActor)
{
	for (const TWeakObjectPtr<UStaticMeshComponent>& WeakSmc : HiddenGlbAdboardComps)
	{
		if (UStaticMeshComponent* Smc = WeakSmc.Get())
		{
			Smc->SetHiddenInGame(false, false);
		}
	}
	HiddenGlbAdboardComps.Empty();
	if (IsValid(FasciaScoreboardActor))
	{
		FasciaScoreboardActor->Destroy();
		FasciaScoreboardActor = nullptr;
	}
	SkinnedGlbJumbotronCount = 0;
	HiddenGlbAdboardCount = 0;

	if (!bEnableReactiveLEDs)
	{
		for (AStaticMeshActor* Act : LedPerimeterActors)
		{
			if (IsValid(Act)) { Act->SetActorHiddenInGame(true); }
		}
		for (ARectLight* RL : LedBounceLights)
		{
			if (IsValid(RL))
			{
				if (URectLightComponent* Comp = Cast<URectLightComponent>(RL->GetLightComponent())) { Comp->SetIntensity(0.0f); }
			}
		}
		return;
	}
	InitializeReactiveStadiumSystems();
	for (AStaticMeshActor* Act : LedPerimeterActors)
	{
		if (IsValid(Act)) { Act->SetActorHiddenInGame(false); }
	}

	// Hide static pitchside adboards on DefaultStadiumRoot if active, or overlapping low-Z GLB pitchside adboards
	if (IsValid(TargetStadiumActor))
	{
		TArray<AActor*> Actors;
		Actors.Add(TargetStadiumActor);
		TargetStadiumActor->GetAttachedActors(Actors, false, true);
		for (AActor* A : Actors)
		{
			if (!IsValid(A))
			{
				continue;
			}
			FString Label;
#if WITH_EDITOR
			Label = A->GetActorNameOrLabel();
#else
			Label = A->GetName();
#endif
			TArray<UStaticMeshComponent*> Smcs;
			A->GetComponents<UStaticMeshComponent>(Smcs);
			for (UStaticMeshComponent* Smc : Smcs)
			{
				if (!IsValid(Smc) || !Smc->GetStaticMesh())
				{
					continue;
				}
				const FString Tag = (Smc->ComponentTags.Num() > 0) ? Smc->ComponentTags[0].ToString() : Label;
				const FString LowerTag = Tag.ToLower();
				const FBox Box = Smc->Bounds.GetBox();

				bool bIsScreenSlot = LowerTag.Contains(TEXT("scoreboard")) || LowerTag.Contains(TEXT("jumbotron")) || LowerTag.Contains(TEXT("elbd"));
				bool bSkinnedThisComp = false;
				bool bIsPitchsideAdSlot = LowerTag.StartsWith(TEXT("adboard_")) || LowerTag.Contains(TEXT("ad_st")) || LowerTag.Contains(TEXT("ad_banner"));
				const TArray<FStaticMaterial>& StaticMats = Smc->GetStaticMesh()->GetStaticMaterials();
				for (int32 m = 0; m < StaticMats.Num(); ++m)
				{
					const FString ML = StaticMats[m].MaterialSlotName.ToString().ToLower();
					if (ML.Contains(TEXT("elbd")) || ML.Contains(TEXT("scoreboard")) || ML.Contains(TEXT("jumbotron")))
					{
						bIsScreenSlot = true;
						if (IsValid(JumbotronMid) && Box.Max.Z > 450.0)
						{
							Smc->SetMaterial(m, JumbotronMid);
							bSkinnedThisComp = true;
							++SkinnedGlbJumbotronCount;
						}
					}
					if (ML.Contains(TEXT("sgbd")) || ML.Contains(TEXT("adboar")) || ML.StartsWith(TEXT("ads")))
					{
						bIsPitchsideAdSlot = true;
					}
				}
				if (bIsScreenSlot && !bSkinnedThisComp && IsValid(JumbotronMid) && Box.Max.Z > 450.0)
				{
					Smc->SetMaterial(0, JumbotronMid);
					++SkinnedGlbJumbotronCount;
				}

				// Hide only low pitchside static adboards (Z < 190 cm) near our LED ring so zero Z-fighting
				const bool bNearPitchPerimeter = (Box.Min.Z < 150.0 && Box.Max.Z < 210.0)
					&& (Box.Max.X > -6050.0 && Box.Min.X < 6050.0)
					&& (Box.Max.Y > -4250.0 && Box.Min.Y < 4250.0);
				if (bIsPitchsideAdSlot && bNearPitchPerimeter)
				{
					Smc->SetHiddenInGame(true, false);
					HiddenGlbAdboardComps.Add(Smc);
					++HiddenGlbAdboardCount;
				}
			}
		}
	}

	// Mount a sleek North-stand fascia live scoreboard ribbon (visible in every TV gantry broadcast frame,
	// giving Anfield, Leicester, Emirates, etc. a crisp live clock/score/event display even when GLB screens sit off-frame!)
	if (UWorld* World = GetWorld(); World && LedPerimeterMeshAsset && IsValid(JumbotronMid))
	{
		FActorSpawnParameters Sp;
		Sp.ObjectFlags |= RF_Transient;
		Sp.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
		// Placed cleanly above the North lower touchline wall (Y=+3920, Z=860 cm? Wait: check clearance across stadiums:
		// North stands start around Y=4000..4500 cm and rise to Z=1200..3200 cm, so a sleek mid-tier fascia scoreboard
		// mounted at Y=+4020, Z=890 cm or corner scoreboard at X=+5560, Y=+3480, Z=420 cm never clips spectators!
		// Even better: place a crisp broadcast corner LED scoreboard pylon right behind the North-East corner at (4350, 3820, 120) or North center fascia at (0, 3720, 102)!)
		// Let's place a sleek 820 x 210 cm live stadium scoreboard right above the North-East corner tunnel (X=3400, Y=3740, Z=102 cm — sits flush atop the LED perimeter!).
		if (AStaticMeshActor* Sb = World->SpawnActor<AStaticMeshActor>(AStaticMeshActor::StaticClass(), FVector(0.0, 3710.0, 102.0), FRotator(0.0, 0.0, 0.0), Sp))
		{
			if (UStaticMeshComponent* Smc = Sb->GetStaticMeshComponent())
			{
				Smc->SetMobility(EComponentMobility::Movable);
				Smc->SetStaticMesh(LedPerimeterMeshAsset);
				Smc->SetMaterial(0, JumbotronMid);
				Smc->SetCastShadow(false);
				Smc->SetCollisionEnabled(ECollisionEnabled::NoCollision);
			}
			// 7.2 m wide x 2.1 m tall sleek live broadcast scoreboard sitting cleanly above center North perimeter
			Sb->SetActorScale3D(FVector(7.2, 1.1, 2.2));
			FasciaScoreboardActor = Sb;
		}
	}

	UE_LOG(LogFM27LiveBridge, Log, TEXT("SyncStadiumAdboardsAndScreens(%s): led_panels=%d, bounce_lights=%d, skinned_glb_screens=%d, hidden_glb_ads=%d"),
		*ActiveStadiumLabel, LedPerimeterActors.Num(), LedBounceLights.Num(), SkinnedGlbJumbotronCount, HiddenGlbAdboardCount);
}

void AFM27LiveBridgeActor::RenderJumbotronTexture()
{
	if (!IsValid(JumbotronTex))
	{
		return;
	}
	static constexpr int32 W = 512;
	static constexpr int32 H = 256;
	if (JumbotronPixels.Num() != W * H)
	{
		JumbotronPixels.SetNumZeroed(W * H);
	}

	auto FillRect = [&](int32 X0, int32 Y0, int32 X1, int32 Y1, const FColor& Col)
	{
		X0 = FMath::Clamp(X0, 0, W);
		Y0 = FMath::Clamp(Y0, 0, H);
		X1 = FMath::Clamp(X1, 0, W);
		Y1 = FMath::Clamp(Y1, 0, H);
		for (int32 y = Y0; y < Y1; ++y)
		{
			FColor* Row = &JumbotronPixels[y * W];
			for (int32 x = X0; x < X1; ++x)
			{
				Row[x] = Col;
			}
		}
	};
	auto DrawText = [&](const FString& Str, int32 StartX, int32 StartY, int32 Scale, const FColor& Col)
	{
		int32 CurX = StartX;
		for (int32 i = 0; i < Str.Len(); ++i)
		{
			uint8 Rows[7];
			GetGlyph5x7(Str[i], Rows);
			for (int32 r = 0; r < 7; ++r)
			{
				for (int32 c = 0; c < 5; ++c)
				{
					if ((Rows[r] & (1 << (4 - c))) != 0)
					{
						FillRect(CurX + c * Scale, StartY + r * Scale, CurX + (c + 1) * Scale, StartY + (r + 1) * Scale, Col);
					}
				}
			}
			CurX += 6 * Scale;
		}
	};

	const FColor BgDark(10, 14, 24, 255);
	const FColor HomeCol = LinearToSrgbColor8(CrowdHomePrimary);
	const FColor AwayCol = LinearToSrgbColor8(CrowdAwayPrimary);
	const FColor White(246, 248, 252, 255);
	const FColor Gold(252, 210, 32, 255);
	const FColor Amber(248, 178, 24, 255);
	const FColor Crimson(235, 26, 36, 255);
	const FColor Emerald(28, 206, 92, 255);

	FillRect(0, 0, W, H, BgDark);

	const FString ScoreLine = FString::Printf(TEXT("%s %d - %d %s"), *BoardHomeCode.Left(3).ToUpper(), BoardHomeScore, BoardAwayScore, *BoardAwayCode.Left(3).ToUpper());
	const FString ClockLine = FString::Printf(TEXT("%02d:%02d"), FMath::Clamp(BoardClockMin, 0, 130), FMath::Clamp(BoardClockSec, 0, 59));

	if (ActiveBoardEventMode == 0)
	{
		// Classic live TV stadium scoreboard: club color accents, big crisp score & match clock
		FillRect(0, 0, W / 2, 18, HomeCol);
		FillRect(W / 2, 0, W, 18, AwayCol);
		FillRect(0, H - 14, W, H, FColor(22, 30, 48, 255));
		FillRect(16, 48, 34, 152, HomeCol);
		FillRect(W - 34, 48, W - 16, 152, AwayCol);

		const int32 ScoreScale = 6;
		const int32 ScoreW = ScoreLine.Len() * 6 * ScoreScale;
		DrawText(ScoreLine, (W - ScoreW) / 2, 54, ScoreScale, White);

		FillRect(168, 156, 344, 224, FColor(20, 32, 54, 255));
		const int32 ClockScale = 6;
		const int32 ClockW = ClockLine.Len() * 6 * ClockScale;
		DrawText(ClockLine, (W - ClockW) / 2, 168, ClockScale, Gold);
	}
	else
	{
		FColor BannerBg = HomeCol;
		FColor Accent = Gold;
		FString Headline = TEXT("GOAL!");
		if (ActiveBoardEventMode == 2)
		{
			BannerBg = FColor(44, 18, 86, 255);
			Accent = Amber;
			Headline = TEXT("VAR CHECK");
		}
		else if (ActiveBoardEventMode == 3)
		{
			BannerBg = FColor(56, 44, 8, 255);
			Accent = Gold;
			Headline = TEXT("YELLOW CARD");
		}
		else if (ActiveBoardEventMode == 4)
		{
			BannerBg = FColor(115, 10, 14, 255);
			Accent = Crimson;
			Headline = TEXT("RED CARD");
		}
		else if (ActiveBoardEventMode == 5)
		{
			BannerBg = FColor(12, 62, 34, 255);
			Accent = Emerald;
			Headline = TEXT("SUBSTITUTION");
		}

		FillRect(0, 0, W, H, BannerBg);
		FillRect(0, 0, W, 16, Accent);
		FillRect(0, H - 16, W, H, Accent);
		FillRect(0, 16, 16, H - 16, Accent);
		FillRect(W - 16, 16, W, H - 16, Accent);

		const int32 HeadScale = (Headline.Len() <= 6) ? 10 : ((Headline.Len() <= 10) ? 7 : 6);
		const int32 HeadW = Headline.Len() * 6 * HeadScale;
		DrawText(Headline, FMath::Max(20, (W - HeadW) / 2), 44, HeadScale, White);

		// Bottom score + clock bar
		FillRect(24, 164, W - 24, 226, FColor(12, 16, 26, 255));
		const FString SubLine = FString::Printf(TEXT("%s  %s"), *ScoreLine, *ClockLine);
		const int32 SubScale = 4;
		const int32 SubW = SubLine.Len() * 6 * SubScale;
		DrawText(SubLine, FMath::Max(28, (W - SubW) / 2), 180, SubScale, Accent);
	}

	// Upload pixel buffer cleanly to GPU
	TArray<FColor>* PixelCopy = new TArray<FColor>(JumbotronPixels);
	FUpdateTextureRegion2D* Region = new FUpdateTextureRegion2D(0, 0, 0, 0, W, H);
	JumbotronTex->UpdateTextureRegions(
		0, 1, Region, W * sizeof(FColor), sizeof(FColor),
		reinterpret_cast<uint8*>(PixelCopy->GetData()),
		[PixelCopy](uint8* /*SrcData*/, const FUpdateTextureRegion2D* Regions)
		{
			delete Regions;
			delete PixelCopy;
		});
}

void AFM27LiveBridgeActor::UpdateReactiveStadiumSystems(float DeltaTime)
{
	const float Dt = FMath::Clamp(DeltaTime, 0.001f, 0.08f);
	LedAnimTime += Dt;
	if (LedAnimTime > 3600.0f)
	{
		LedAnimTime = FMath::Fmod(LedAnimTime, 3600.0f);
	}
	if (ActiveBoardEventMode != 0)
	{
		ActiveBoardEventTimer += Dt;
	}
	PostHitAge += Dt;
	HoardingHitAge += Dt;
	for (int32 i = 0; i < 4; ++i)
	{
		CornerFlagHitAge[i] += Dt;
	}

	// Exposure-compensated LED & Jumbotron emissive scale so boards stay crisp and readable across
	// Daylight (-13.6 EV), Golden Hour (-12.4 EV), Overcast, AND Night Floodlights (-8.25 EV)!
	const float EvScale = FMath::Pow(2.0f, -LastAutoExposureBias);
	const float LedEmissive = EvScale * ((EffectiveLightingMode == 3) ? 0.54f : ((EffectiveLightingMode == 2) ? 0.48f : 0.44f));
	const float JumboEmissive = EvScale * ((EffectiveLightingMode == 3) ? 0.48f : ((EffectiveLightingMode == 2) ? 0.46f : 0.42f));

	// 1. Update pitchside LED perimeter shader
	if (IsValid(LedPerimeterMid))
	{
		LedPerimeterMid->SetScalarParameterValue(TEXT("LedTime"), LedAnimTime);
		LedPerimeterMid->SetScalarParameterValue(TEXT("LedEventMode"), static_cast<float>(ActiveBoardEventMode));
		LedPerimeterMid->SetScalarParameterValue(TEXT("LedEventTimer"), ActiveBoardEventTimer);
		LedPerimeterMid->SetScalarParameterValue(TEXT("LedIntensity"), LedEmissive);
		LedPerimeterMid->SetVectorParameterValue(TEXT("HomeColor"), CrowdHomePrimary);
		LedPerimeterMid->SetVectorParameterValue(TEXT("HomeSecColor"), CrowdHomeSecondary);
		LedPerimeterMid->SetVectorParameterValue(TEXT("AwayColor"), CrowdAwayPrimary);
		LedPerimeterMid->SetVectorParameterValue(TEXT("HoardingHitPos"), FLinearColor(HoardingHitPosCm.X, HoardingHitPosCm.Y, HoardingHitPosCm.Z, 1.0f));
		LedPerimeterMid->SetScalarParameterValue(TEXT("HoardingHitAge"), HoardingHitAge);
	}
	if (IsValid(JumbotronMid))
	{
		JumbotronMid->SetScalarParameterValue(TEXT("ScreenEmissiveScale"), JumboEmissive);
	}

	// 2. Update colored MegaLights ARectLight perimeter bounce (vivid colored wet-turf & player reflections!)
	FLinearColor BounceColor = CrowdHomePrimary;
	float BounceBoost = 1.0f;
	if (ActiveBoardEventMode == 1)
	{
		const float Pulse = 0.65f + 0.35f * FMath::Sin(LedAnimTime * 14.0f);
		BounceColor = FLinearColor::LerpUsingHSV(CrowdHomePrimary, FLinearColor(1.0f, 0.85f, 0.18f, 1.0f), 0.35f * Pulse);
		BounceBoost = 2.4f;
	}
	else if (ActiveBoardEventMode == 2)
	{
		BounceColor = FLinearColor(0.95f, 0.62f, 0.12f, 1.0f);
		BounceBoost = 1.85f;
	}
	else if (ActiveBoardEventMode == 3)
	{
		BounceColor = FLinearColor(1.0f, 0.86f, 0.08f, 1.0f);
		BounceBoost = 1.95f;
	}
	else if (ActiveBoardEventMode == 4)
	{
		BounceColor = FLinearColor(0.98f, 0.05f, 0.08f, 1.0f);
		BounceBoost = 2.35f;
	}
	else if (ActiveBoardEventMode == 5)
	{
		BounceColor = FLinearColor(0.10f, 0.92f, 0.36f, 1.0f);
		BounceBoost = 1.75f;
	}
	else
	{
		const float Sweep = 0.5f + 0.5f * FMath::Sin(LedAnimTime * 0.8f);
		BounceColor = FLinearColor::LerpUsingHSV(CrowdHomePrimary, CrowdAwayPrimary, Sweep * 0.45f);
	}
	const float BaseBounceLumens = (EffectiveLightingMode == 3) ? 68000.0f : ((EffectiveLightingMode == 2) ? 38000.0f : 16000.0f);
	for (ARectLight* RL : LedBounceLights)
	{
		if (IsValid(RL))
		{
			if (URectLightComponent* Comp = Cast<URectLightComponent>(RL->GetLightComponent()))
			{
				Comp->SetLightColor(BounceColor);
				Comp->SetIntensity(bEnableReactiveLEDs ? (BaseBounceLumens * BounceBoost) : 0.0f);
			}
		}
	}

	// 3. Goal Post / Crossbar damped 22 Hz structural vibration
	const float PostStrength = (PostHitAge < 1.6f)
		? (PostHitAmpCm * FMath::Exp(-3.4f * PostHitAge))
		: 0.0f;
	const float PostPhase = PostHitAge * 22.0f * PI * 2.0f;
	for (UMaterialInstanceDynamic* PostMid : GoalPostMids)
	{
		if (IsValid(PostMid))
		{
			PostMid->SetVectorParameterValue(TEXT("PostHitPos"), FLinearColor(PostHitPosCm.X, PostHitPosCm.Y, PostHitPosCm.Z, 1.0f));
			PostMid->SetVectorParameterValue(TEXT("PostHitDir"), FLinearColor(PostHitDirCm.X, PostHitDirCm.Y, PostHitDirCm.Z, 0.0f));
			PostMid->SetScalarParameterValue(TEXT("PostHitStrength"), PostStrength);
			PostMid->SetScalarParameterValue(TEXT("PostHitPhase"), PostPhase);
		}
	}

	// 4. Corner Flags wind flutter + damped elastic cantilever bend/rebound
	const float WindRad = FMath::DegreesToRadians(WindDirectionDeg);
	const FLinearColor WindDirVec(FMath::Cos(WindRad), FMath::Sin(WindRad), 0.0f, 0.0f);
	const float EffWind = (ManualWindStrengthOverride >= 0.0f) ? ManualWindStrengthOverride : FMath::Clamp(CachedWindStrength, 0.20f, 1.0f);
	for (int32 i = 0; i < 4; ++i)
	{
		const float Age = CornerFlagHitAge[i];
		const float BendCm = (Age < 2.4f)
			? (CornerFlagHitAmpCm[i] * FMath::Exp(-2.2f * Age) * FMath::Cos(Age * 6.2f * PI * 2.0f))
			: 0.0f;
		auto PushFlagParams = [&](UMaterialInstanceDynamic* Mid)
		{
			if (!IsValid(Mid)) return;
			Mid->SetScalarParameterValue(TEXT("FlagTime"), LedAnimTime + i * 1.13f);
			Mid->SetScalarParameterValue(TEXT("WindStrength"), EffWind);
			Mid->SetVectorParameterValue(TEXT("WindDir"), WindDirVec);
			Mid->SetVectorParameterValue(TEXT("FlagHitDir"), FLinearColor(CornerFlagHitDir[i].X, CornerFlagHitDir[i].Y, 0.0f, 0.0f));
			Mid->SetScalarParameterValue(TEXT("FlagHitBendCm"), BendCm);
		};
		PushFlagParams(CornerFlagPoleMids[i]);
		PushFlagParams(CornerFlagClothMids[i]);
	}
}

void AFM27LiveBridgeActor::SetMatchBoardEvent(
	int32 EventMode,
	int32 InHomeScore,
	int32 InAwayScore,
	int32 InClockMin,
	int32 InClockSec,
	const FString& InHomeCode,
	const FString& InAwayCode)
{
	ActiveBoardEventMode = FMath::Clamp(EventMode, 0, 5);
	ActiveBoardEventTimer = 0.0f;
	BoardHomeScore = FMath::Max(0, InHomeScore);
	BoardAwayScore = FMath::Max(0, InAwayScore);
	BoardClockMin = FMath::Max(0, InClockMin);
	BoardClockSec = FMath::Clamp(InClockSec, 0, 59);
	BoardHomeCode = InHomeCode.IsEmpty() ? TEXT("HOM") : InHomeCode;
	BoardAwayCode = InAwayCode.IsEmpty() ? TEXT("AWY") : InAwayCode;
	InitializeReactiveStadiumSystems();
	RenderJumbotronTexture();
	UpdateReactiveStadiumSystems(0.016f);
}

void AFM27LiveBridgeActor::TriggerBallContactForTest(int32 ContactId, const FVector& WorldPosCm, const FVector& BallVelCm)
{
	const float Speed = static_cast<float>(BallVelCm.Size());
	FVector ImpactDir = BallVelCm.GetSafeNormal();
	if (ImpactDir.IsNearlyZero())
	{
		ImpactDir = FVector((WorldPosCm.X >= 0.0) ? 1.0 : -1.0, 0.0, 0.0);
	}

	if (ContactId == 1 || ContactId == 2) // Crossbar=1, Post=2
	{
		PostHitPosCm = WorldPosCm;
		PostHitDirCm = ImpactDir;
		PostHitAge = 0.0f;
		PostHitAmpCm = FMath::Clamp(1.4f + Speed / 1400.0f, 1.4f, 3.2f);
		// Shaken-off rainwater droplet mist along the struck crossbar / post when wet or raining!
		if (bEnableTurfDebris && (LastEffectiveWetness > 0.12f || LastRainIntensity > 0.05f))
		{
			const double GoalX = (WorldPosCm.X >= 0.0) ? 5250.0 : -5250.0;
			const int32 SpraySites = (ContactId == 1) ? 7 : 4;
			for (int32 s = 0; s < SpraySites; ++s)
			{
				const float Frac = (SpraySites > 1) ? (static_cast<float>(s) / static_cast<float>(SpraySites - 1)) : 0.5f;
				const FVector SitePos = (ContactId == 1)
					? FVector(GoalX, FMath::Lerp(-320.0, 320.0, static_cast<double>(Frac)), 244.0)
					: FVector(GoalX, (WorldPosCm.Y >= 0.0) ? 366.0 : -366.0, FMath::Lerp(60.0, 238.0, static_cast<double>(Frac)));
				EmitReactiveDebrisBurst(SitePos, FVector(ImpactDir.X * 0.4, ImpactDir.Y * 0.4, -0.35), 2, 16, 1.15f, false, false);
			}
			UpdateTurfDebris(0.016f);
		}
		UpdateReactiveStadiumSystems(0.008f);
		UE_LOG(LogFM27LiveBridge, Log, TEXT("BallContact(%s) at (%.0f, %.0f, %.0f), amp=%.2f cm"),
			(ContactId == 1) ? TEXT("Crossbar") : TEXT("Post"), WorldPosCm.X, WorldPosCm.Y, WorldPosCm.Z, PostHitAmpCm);
	}
	else if (ContactId == 5) // AdHoarding=5
	{
		HoardingHitPosCm = WorldPosCm;
		HoardingHitAge = 0.0f;
		UpdateReactiveStadiumSystems(0.008f);
		UE_LOG(LogFM27LiveBridge, Log, TEXT("BallContact(AdHoarding) LED glitch at (%.0f, %.0f, %.0f)"),
			WorldPosCm.X, WorldPosCm.Y, WorldPosCm.Z);
	}
	else if (ContactId == 6) // CornerFlag=6
	{
		static const FVector Corners[4] = {
			FVector(-5250.0, -3400.0, 0.0), // SW
			FVector(-5250.0,  3400.0, 0.0), // NW
			FVector( 5250.0, -3400.0, 0.0), // SE
			FVector( 5250.0,  3400.0, 0.0), // NE
		};
		int32 BestIdx = 0;
		double BestD2 = DBL_MAX;
		for (int32 i = 0; i < 4; ++i)
		{
			const double D2 = FVector::DistSquared2D(WorldPosCm, Corners[i]);
			if (D2 < BestD2)
			{
				BestD2 = D2;
				BestIdx = i;
			}
		}
		FVector Hit2D(ImpactDir.X, ImpactDir.Y, 0.0);
		if (Hit2D.IsNearlyZero())
		{
			Hit2D = FVector((BestIdx >= 2) ? 1.0 : -1.0, (BestIdx == 1 || BestIdx == 3) ? 1.0 : -1.0, 0.0).GetSafeNormal();
		}
		else
		{
			Hit2D.Normalize();
		}
		CornerFlagHitDir[BestIdx] = Hit2D;
		CornerFlagHitAge[BestIdx] = 0.0f;
		CornerFlagHitAmpCm[BestIdx] = FMath::Clamp(46.0f + Speed / 42.0f, 46.0f, 78.0f);
		UpdateReactiveStadiumSystems(0.008f);
		UE_LOG(LogFM27LiveBridge, Log, TEXT("BallContact(CornerFlag #%d) bend=%.1f cm"), BestIdx, CornerFlagHitAmpCm[BestIdx]);
	}
}

FString AFM27LiveBridgeActor::GetReactiveStadiumStats() const
{
	return FString::Printf(
		TEXT("led_panels=%d bounce_lights=%d glb_screens=%d hidden_glb_ads=%d event=%d winter_ball=%s"),
		LedPerimeterActors.Num(), LedBounceLights.Num(), SkinnedGlbJumbotronCount, HiddenGlbAdboardCount,
		ActiveBoardEventMode, bIsWinterBall ? TEXT("yes") : TEXT("no"));
}
