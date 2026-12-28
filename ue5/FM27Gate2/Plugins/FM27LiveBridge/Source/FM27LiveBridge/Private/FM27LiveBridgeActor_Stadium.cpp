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
#include "Algo/AnyOf.h"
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

static TAutoConsoleVariable<float> CVarFM27SnowAround(
	TEXT("r.FM27.SnowAround"), 1.0f,
	TEXT("Snow on the ground beside the pitch and on low flat tops there, when it snows: 1 = white, lower = thinner, 0 = bare as before 26 Dec 2026. Can be changed during a match."));

using namespace FM27BridgeInternal;

float FM27BridgeInternal::SnowAroundSwitch()
{
	return FMath::Clamp(CVarFM27SnowAround.GetValueOnGameThread(), 0.0f, 1.0f);
}

namespace FM27Bridge_Stadium
{
	constexpr double NativePitchDepthBiasCm = 0.10;

	constexpr double MinNativePitchHalfXcm = 5260.0;

	constexpr double MinNativePitchHalfYcm = 3410.0;

	FTransform GetNativePitchVisualTransform(const UStaticMeshComponent& Pitch, const FVector2D& HalfExtentsCm)
	{
		FTransform Transform = Pitch.GetComponentTransform();
		Transform.AddToTranslation(FVector(0.0, 0.0, -NativePitchDepthBiasCm));
		if (HalfExtentsCm == FVector2D::ZeroVector)
		{
			return Transform;
		}

		// The world-XY marking shader expects the native plane centered on midfield.
		constexpr double CenterToleranceCm = 0.01;
		const FBoxSphereBounds Bounds = Pitch.GetStaticMesh()->GetBounds();
		FVector Scale = Transform.GetScale3D();
		const FVector LocalCenterOffsetCm = Bounds.Origin * Scale;
		const FVector OriginalHalfExtentsCm = Bounds.BoxExtent * Scale.GetAbs();
		if (!Transform.GetRotation().Equals(FQuat::Identity, UE_DOUBLE_SMALL_NUMBER)
			|| !FVector2D(Transform.GetLocation()).IsNearlyZero(CenterToleranceCm)
			|| !FVector2D(LocalCenterOffsetCm).IsNearlyZero(CenterToleranceCm)
			|| OriginalHalfExtentsCm.X < MinNativePitchHalfXcm || OriginalHalfExtentsCm.Y < MinNativePitchHalfYcm)
		{
			return Transform;
		}

		Scale.X *= FMath::Min(1.0, HalfExtentsCm.X / OriginalHalfExtentsCm.X);
		Scale.Y *= FMath::Min(1.0, HalfExtentsCm.Y / OriginalHalfExtentsCm.Y);
		Transform.SetScale3D(Scale);
		return Transform;
	}
} // namespace FM27Bridge_Stadium
using namespace FM27Bridge_Stadium;

void AFM27LiveBridgeActor::DestroyCustomStadium()
{
	RestoreHiddenNearSideStadiumComps();
	if (IsValid(CustomStadiumActor))
	{
		CustomStadiumActor->Destroy();
	}
	CustomStadiumActor = nullptr;
}

void AFM27LiveBridgeActor::RestoreHiddenNearSideStadiumComps()
{
	for (const TWeakObjectPtr<UStaticMeshComponent>& WeakSmc : HiddenNearSideStadiumComps)
	{
		if (UStaticMeshComponent* Smc = WeakSmc.Get())
		{
			Smc->SetHiddenInGame(false, false);
			Smc->bCastHiddenShadow = false;
			Smc->MarkRenderStateDirty();
		}
	}
	HiddenNearSideStadiumComps.Empty();
}

void AFM27LiveBridgeActor::UpdateNearSideStadiumObstruction(
	const FVector& CamPos,
	const FRotator& CamRot,
	const FVector& LookPt,
	float FocalMm,
	bool bAllowHide)
{
	UpdateStadiumRoofCutawayMpc(bAllowHide && bEnableRoofCutaway && IsValid(CustomStadiumActor));
	if (!bAllowHide || !IsValid(CustomStadiumActor))
	{
		if (HiddenNearSideStadiumComps.Num() > 0)
		{
			RestoreHiddenNearSideStadiumComps();
		}
		return;
	}

	TArray<UStaticMeshComponent*> StadiumComps;
	CustomStadiumActor->GetComponents<UStaticMeshComponent>(StadiumComps);

	// Build 9 camera frustum rays (center + 4 corners + 4 edge midpoints) stopping short of the far stand.
	const float SafeFocal = FMath::Max(12.0f, FocalMm);
	const float TanHalfH = 18.0f / SafeFocal;      // 36.0 mm sensor width / 2
	const float TanHalfV = 10.125f / SafeFocal;    // 20.25 mm sensor height / 2
	const FRotationMatrix CamMat(CamRot);
	const FVector Fwd = CamMat.GetScaledAxis(EAxis::X);
	const FVector Right = CamMat.GetScaledAxis(EAxis::Y);
	const FVector Up = CamMat.GetScaledAxis(EAxis::Z);
	const double RayLen = FMath::Clamp(FVector::Dist(CamPos, LookPt) * 0.90, 2500.0, 9000.0);

	static constexpr double RayOffsets[9][2] = {
		{ 0.0,  0.0 },
		{-1.0, -1.0 }, { 0.0, -1.0 }, { 1.0, -1.0 },
		{-1.0,  0.0 },                { 1.0,  0.0 },
		{-1.0,  1.0 }, { 0.0,  1.0 }, { 1.0,  1.0 }
	};
	FVector RayEnds[9];
	for (int32 r = 0; r < 9; ++r)
	{
		const FVector Dir = (Fwd + Right * (RayOffsets[r][0] * TanHalfH) + Up * (RayOffsets[r][1] * TanHalfV)).GetSafeNormal();
		RayEnds[r] = CamPos + Dir * RayLen;
	}
	const FBox CamSafetyBox = FBox::BuildAABB(CamPos, FVector(450.0, 450.0, 350.0));

	TSet<TWeakObjectPtr<UStaticMeshComponent>> NextHidden;
	for (UStaticMeshComponent* Smc : StadiumComps)
	{
		if (!IsValid(Smc) || !Smc->GetStaticMesh())
		{
			continue;
		}
		const FBox WorldBox = Smc->Bounds.GetBox();
		const bool bStrictlySouth = (WorldBox.Max.Y < -2800.0);
		// Allow South+East/West fascia girders (Min.Y < -3500, Max.Y < 4000) only when hit on the South side,
		// while never hiding full-stadium roof rings or North stands (Max.Y >= 4000).
		const bool bSouthSpanning = (!bStrictlySouth && WorldBox.Min.Y < -3500.0 && WorldBox.Max.Y < 4000.0);
		if (!bStrictlySouth && !bSouthSpanning)
		{
			continue;
		}

		const FBox ExpandedBox = WorldBox.ExpandBy(FVector(120.0, 120.0, 120.0));
		bool bBlocks = ExpandedBox.Intersect(CamSafetyBox);
		if (!bBlocks)
		{
			for (int32 r = 0; r < 9; ++r)
			{
				FVector HitLoc = FVector::ZeroVector;
				FVector HitNorm = FVector::ZeroVector;
				float HitTime = 1.0f;
				if (FMath::LineExtentBoxIntersection(ExpandedBox, CamPos, RayEnds[r], FVector::ZeroVector, HitLoc, HitNorm, HitTime))
				{
					if (bStrictlySouth || (HitLoc.Y < -3200.0 && HitTime < 0.45f))
					{
						bBlocks = true;
						break;
					}
				}
			}
		}
		if (bBlocks)
		{
			NextHidden.Add(Smc);
			if (!HiddenNearSideStadiumComps.Contains(Smc))
			{
				Smc->SetHiddenInGame(true, false);
				Smc->bCastHiddenShadow = true;
				Smc->MarkRenderStateDirty();
			}
		}
	}

	for (const TWeakObjectPtr<UStaticMeshComponent>& WeakPrev : HiddenNearSideStadiumComps)
	{
		if (!NextHidden.Contains(WeakPrev))
		{
			if (UStaticMeshComponent* Smc = WeakPrev.Get())
			{
				Smc->SetHiddenInGame(false, false);
				Smc->bCastHiddenShadow = false;
				Smc->MarkRenderStateDirty();
			}
		}
	}
	HiddenNearSideStadiumComps = MoveTemp(NextHidden);
}

void AFM27LiveBridgeActor::SetNativePitchDepthBias(bool bEnable, const FVector2D& HalfExtentsCm)
{
	UStaticMeshComponent* Pitch = bEnable && IsValid(PitchSurfaceActor)
		? PitchSurfaceActor->GetStaticMeshComponent() : nullptr;
	if (!IsValid(Pitch) || Pitch->GetWorld() != GetWorld() || Pitch != PitchSurfaceActor->GetRootComponent()
		|| !Pitch->GetStaticMesh())
	{
		Pitch = nullptr;
	}
	const FTransform Transform = Pitch ? GetNativePitchVisualTransform(*Pitch, HalfExtentsCm) : FTransform::Identity;

	auto SyncTurfShellsTransform = [&](bool bUseNativeTransform)
	{
		if (!IsValid(TurfShellsActor))
		{
			return;
		}
		const float ShellZ = FMath::Max(GetSurfaceShellHeightScale(GetEffectivePitchSurfaceType()), 0.01f);
		if (bUseNativeTransform)
		{
			const FVector PitchScale = Transform.GetScale3D();
			TurfShellsActor->SetActorLocation(FVector(Transform.GetLocation().X, Transform.GetLocation().Y, 0.0));
			TurfShellsActor->SetActorScale3D(FVector(PitchScale.X, PitchScale.Y, ShellZ));
		}
		else
		{
			TurfShellsActor->SetActorLocation(InitialTurfShellsLoc);
			TurfShellsActor->SetActorScale3D(FVector(InitialTurfShellsScale.X, InitialTurfShellsScale.Y, InitialTurfShellsScale.Z * ShellZ));
		}
	};

	if (IsValid(NativePitchVisual))
	{
		if (Pitch && NativePitchVisualSource.Get() == Pitch
			&& NativePitchVisual->GetComponentTransform().Equals(Transform, UE_DOUBLE_SMALL_NUMBER))
		{
			Pitch->SetVisibility(false);
			SyncTurfShellsTransform(true);
			return;
		}
		NativePitchVisual->DestroyComponent();
	}
	NativePitchVisual = nullptr;
	if (UStaticMeshComponent* PreviousPitch = NativePitchVisualSource.Get())
	{
		PreviousPitch->SetVisibility(bNativePitchWasVisible);
	}
	NativePitchVisualSource.Reset();

	if (!Pitch)
	{
		SyncTurfShellsTransform(false);
		return;
	}

	// Separate the visible turf from the fixed collider in the saved map.
	const FName Name = MakeUniqueObjectName(this, UStaticMeshComponent::StaticClass(), TEXT("NativePitchVisual"));
	UStaticMeshComponent* Visual = NewObject<UStaticMeshComponent>(this, Name, RF_Transient | RF_DuplicateTransient);
	Visual->SetMobility(Pitch->GetMobility());
	Visual->SetCollisionEnabled(ECollisionEnabled::NoCollision);
	Visual->SetGenerateOverlapEvents(false);
	Visual->SetCanEverAffectNavigation(false);
	Visual->SetStaticMesh(Pitch->GetStaticMesh());
	Visual->SetCastShadow(Pitch->CastShadow);
	Visual->SetVisibility(Pitch->IsVisible());
	for (int32 Slot = 0; Slot < Pitch->GetNumMaterials(); ++Slot)
	{
		Visual->SetMaterial(Slot, Pitch->GetMaterial(Slot));
	}
	Visual->SetWorldTransform(Transform);
	Visual->RegisterComponent();
	if (!Visual->IsRegistered())
	{
		Visual->DestroyComponent();
		SyncTurfShellsTransform(false);
		return;
	}

	NativePitchVisual = Visual;
	NativePitchVisualSource = Pitch;
	bNativePitchWasVisible = Pitch->GetVisibleFlag();
	Pitch->SetVisibility(false);
	SyncTurfShellsTransform(true);
}

void AFM27LiveBridgeActor::SetActorTreeHidden(AActor* RootActor, bool bHide) const
{
	if (!IsValid(RootActor))
	{
		return;
	}
	RootActor->SetActorHiddenInGame(bHide);
	if (USceneComponent* RootComp = RootActor->GetRootComponent())
	{
		RootComp->SetVisibility(!bHide, true);
	}
	TArray<AActor*> Attached;
	RootActor->GetAttachedActors(Attached, true, true);
	for (AActor* Child : Attached)
	{
		if (IsValid(Child))
		{
			Child->SetActorHiddenInGame(bHide);
			if (USceneComponent* ChildComp = Child->GetRootComponent())
			{
				ChildComp->SetVisibility(!bHide, true);
			}
		}
	}
}

FString AFM27LiveBridgeActor::ResolveEffectiveStadiumsDir() const
{
	if (!StadiumsDirectory.IsEmpty())
	{
		return FPaths::ConvertRelativePathToFull(StadiumsDirectory);
	}
	return FM27BridgeInternal::FindDataFolder(TEXT("stadiums"), TEXT("../../stadiums"));
}

FString AFM27LiveBridgeActor::ResolveEffectiveKitsDir() const
{
	if (!KitsDirectory.IsEmpty())
	{
		return FPaths::ConvertRelativePathToFull(KitsDirectory);
	}
	return FM27BridgeInternal::FindDataFolder(TEXT("kits"), TEXT("../../kits"));
}

FString AFM27LiveBridgeActor::ResolveEffectiveFacesDir() const
{
	if (!FacesDirectory.IsEmpty())
	{
		return FPaths::ConvertRelativePathToFull(FacesDirectory);
	}
	return FM27BridgeInternal::FindDataFolder(TEXT("faces/glb"), TEXT("../../faces/glb"));
}

void AFM27LiveBridgeActor::UpdateStadiumLightingCaptures()
{
	UWorld* World = GetWorld();
	if (!bIsInsideActorTick && World)
	{
		World->SendAllEndOfFrameUpdates();
	}
	RefreshSkyAndReflections();
	bStoredLightDue = true;
	// A capture in the frame of the change still shows the sky from before: in the packaged program a rainy night after a match by day got blue
	// shadows. Three frames later it is right (measured, the reason inside the engine was not found). Without ticks the count never runs out.
	SkyCaptureAgainIn = 3;
}

void AFM27LiveBridgeActor::RefreshSkyAndReflections()
{
	UWorld* World = GetWorld();
	if (SkyLightActor)
	{
		if (USkyLightComponent* SLC = SkyLightActor->GetLightComponent())
		{
			SLC->RecaptureSky();
		}
	}
	if (World)
	{
		USkyLightComponent::UpdateSkyCaptureContents(World);
	}
	if (PitchReflectionCaptureActor)
	{
		if (UReflectionCaptureComponent* CapComp = PitchReflectionCaptureActor->GetCaptureComponent())
		{
			CapComp->bRuntimeCapture = true;
			CapComp->RefreshCapture(true, false);
		}
	}
}

int32 AFM27LiveBridgeActor::CalibrateLoadedStadiumMaterials(UStaticMeshComponent* Smc) const
{
	TSet<UMaterialInstanceDynamic*> VisitedMids;
	return CalibrateStadiumMeshMaterials(Smc, &VisitedMids);
}

void AFM27LiveBridgeActor::ApplyGoalNetAppearance()
{
	const FLinearColor OffWhite(0.93f, 0.93f, 0.92f, 1.0f);
	const FLinearColor HomeCol = (TeamShirtColors[0].A > 0.01f) ? TeamShirtColors[0] : OffWhite;
	const float TintStrength = bUseTeamColoredNets ? 0.72f : 0.0f;
	const float PatternVal = (GoalNetPattern != 0) ? 1.0f : 0.0f;

	for (UMaterialInstanceDynamic* Mid : GoalNetMids)
	{
		if (IsValid(Mid))
		{
			Mid->SetVectorParameterValue(TEXT("NetColor"), OffWhite);
			Mid->SetVectorParameterValue(TEXT("TeamNetColor"), HomeCol);
			Mid->SetScalarParameterValue(TEXT("TeamNetTintStrength"), TintStrength);
			Mid->SetScalarParameterValue(TEXT("NetPattern"), PatternVal);
		}
	}

	// Corner flags in the home club's shirt colour. A white one would vanish on its white pole, so it takes the colour of the numbers, or red
	// when they are pale too.
	const auto PaleBy = [](const FLinearColor& C) { return FMath::Min3(C.R, C.G, C.B); };
	const FLinearColor FlagCol = PaleBy(HomeCol) < 0.55f ? HomeCol : PaleBy(TeamNumberColors[0]) < 0.3f ? TeamNumberColors[0] : FLinearColor(0.62f, 0.03f, 0.03f);
	for (UStaticMeshComponent* Part : CornerFlagComps)
	{
		UMaterialInstanceDynamic* Mid = IsValid(Part) ? Cast<UMaterialInstanceDynamic>(Part->GetMaterial(0)) : nullptr;
		if (Mid)
		{
			Mid->SetVectorParameterValue(TEXT("ClothColor"), FlagCol);
		}
	}
}

void AFM27LiveBridgeActor::ToggleTeamColoredNets()
{
	SetTeamColoredNets(!bUseTeamColoredNets);
}

void AFM27LiveBridgeActor::SetTeamColoredNets(bool bEnable)
{
	bUseTeamColoredNets = bEnable;
	ApplyGoalNetAppearance();
	RefreshHudStatusString((bHasLastSlot && LastAppliedSlot.IsValid()) ? LastAppliedSlot.Get() : nullptr);
}

void AFM27LiveBridgeActor::SetGoalNetPattern(int32 PatternIndex)
{
	GoalNetPattern = (PatternIndex != 0) ? 1 : 0;
	ApplyGoalNetAppearance();
}

void AFM27LiveBridgeActor::UpdateGoalNetImpactMaterial(
	const FVector& PosCm,
	const FVector& DirCm,
	float PhaseRad,
	float StrengthCm)
{
	const FLinearColor PosCol(
		static_cast<float>(PosCm.X),
		static_cast<float>(PosCm.Y),
		static_cast<float>(PosCm.Z),
		0.0f);
	const FLinearColor DirCol(
		static_cast<float>(DirCm.X),
		static_cast<float>(DirCm.Y),
		static_cast<float>(DirCm.Z),
		PhaseRad);
	for (UMaterialInstanceDynamic* Mid : GoalNetMids)
	{
		if (IsValid(Mid))
		{
			Mid->SetVectorParameterValue(TEXT("NetImpactPos"), PosCol);
			Mid->SetVectorParameterValue(TEXT("NetImpactDir"), DirCol);
			Mid->SetScalarParameterValue(TEXT("NetImpactStrength"), StrengthCm);
			Mid->SetScalarParameterValue(TEXT("NetImpactPhase"), PhaseRad);
		}
	}
}

void AFM27LiveBridgeActor::TriggerGoalNetImpactForTest(const FVector& WorldPosCm, const FVector& PushDir)
{
	NetImpactPosCm = WorldPosCm;
	NetImpactDirCm = PushDir.GetSafeNormal();
	if (NetImpactDirCm.IsNearlyZero())
	{
		NetImpactDirCm = FVector((WorldPosCm.X < 0.0) ? -1.0 : 1.0, 0.0, 0.0);
	}
	NetImpactPower = 34.0f;
	NetImpactTimeSec = FPlatformTime::Seconds();
	UpdateGoalNetImpactMaterial(NetImpactPosCm, NetImpactDirCm, 0.0f, NetImpactPower);
}

bool AFM27LiveBridgeActor::LoadGlbStadiumFromSpec(
	const FString& GlbPath,
	const FVector& OffsetCm,
	const FRotator& RotationDeg,
	float Scale,
	bool bHideDefaultStadium,
	bool bHideDefaultPitch,
	bool bHideDefaultGoals,
	bool bReverseTangents,
	const FVector2D& BroadcastCameraOffsetCm,
	const FVector2D& NativePitchHalfExtentsCm,
	const FString& Label)
{
	UWorld* World = GetWorld();
	if (!World || !FPaths::FileExists(GlbPath))
	{
		return false;
	}

	FglTFRuntimeConfig LoaderConfig;
	LoaderConfig.TransformBaseType = EglTFRuntimeTransformBaseType::Default;
	LoaderConfig.SceneScale = 100.0f * FMath::Max(0.01f, Scale);
	LoaderConfig.bAllowExternalFiles = true;

	UglTFRuntimeAsset* Asset = UglTFRuntimeFunctionLibrary::glTFLoadAssetFromFilename(GlbPath, false, LoaderConfig);
	if (!Asset)
	{
		UE_LOG(LogFM27LiveBridge, Warning, TEXT("glTFRuntime failed loading stadium GLB: %s"), *GlbPath);
		return false;
	}

	FActorSpawnParameters SpawnParams;
	SpawnParams.ObjectFlags |= RF_Transient;
	SpawnParams.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
	AActor* Host = World->SpawnActor<AActor>(AActor::StaticClass(), OffsetCm, RotationDeg, SpawnParams);
	if (!Host)
	{
		return false;
	}
	GiveLabel(Host, FString::Printf(TEXT("CustomStadium_%s"), *Label));
	USceneComponent* RootComp = NewObject<USceneComponent>(Host, TEXT("CustomStadiumRoot"));
	Host->SetRootComponent(RootComp);
	RootComp->SetWorldLocationAndRotation(OffsetCm, RotationDeg);
	RootComp->RegisterComponent();

	FglTFRuntimeStaticMeshConfig MeshConfig;
	MeshConfig.bBuildSimpleCollision = false;
	MeshConfig.bBuildComplexCollision = false;
	MeshConfig.bReverseTangents = bReverseTangents;
	MeshConfig.MaterialsConfig.bGeneratesMipMaps = true;
	MeshConfig.MaterialsConfig.SpecularFactor = 0.5f;
	// The same two materials that can also carry snow (build_stadium_snow.py), whatever the switch says now: it can change during the match
	UMaterialInterface* OneSided = LoadObject<UMaterialInterface>(nullptr, TEXT("/FM27LiveBridge/M_StadiumSnow_Masked.M_StadiumSnow_Masked"), nullptr, LOAD_Quiet | LOAD_NoWarn);
	UMaterialInterface* TwoSided = LoadObject<UMaterialInterface>(nullptr, TEXT("/FM27LiveBridge/M_StadiumSnow_TwoSided.M_StadiumSnow_TwoSided"), nullptr, LOAD_Quiet | LOAD_NoWarn);
	if (!OneSided || !TwoSided)
	{
		UE_LOG(LogFM27LiveBridge, Warning, TEXT("[Snow] M_StadiumSnow is missing (build_stadium_snow.py makes it), the ground beside the pitch stays bare"));
		OneSided = StadiumPbrMaskedMaterial;
		TwoSided = StadiumPbrTwoSidedMaskedMaterial;
	}
	if (OneSided)
	{
		MeshConfig.MaterialsConfig.MetallicRoughnessOverrideMap.Add(EglTFRuntimeMaterialType::Opaque, OneSided);
		MeshConfig.MaterialsConfig.MetallicRoughnessOverrideMap.Add(EglTFRuntimeMaterialType::Masked, OneSided);
	}
	if (TwoSided)
	{
		MeshConfig.MaterialsConfig.MetallicRoughnessOverrideMap.Add(EglTFRuntimeMaterialType::TwoSided, TwoSided);
		MeshConfig.MaterialsConfig.MetallicRoughnessOverrideMap.Add(EglTFRuntimeMaterialType::TwoSidedMasked, TwoSided);
	}

	FglTFRuntimeScene DefaultScene;
	TArray<FglTFRuntimeScene> Scenes;
	if (Asset->GetDefaultScene(DefaultScene))
	{
		Scenes.Add(DefaultScene);
	}
	else
	{
		Scenes = Asset->GetScenes();
	}

	TSet<int32> Visited;
	int32 LoadedMeshes = 0;
	TSet<UMaterialInstanceDynamic*> CalibratedMids;
	FFM27StadiumPictures Pictures(*Asset);
	MeshConfig.MaterialsConfig.bLoadMipMaps = Pictures.Prepares();
	for (const FglTFRuntimeScene& Sc : Scenes)
	{
		for (int32 RootIdx : Sc.RootNodesIndices)
		{
			SpawnGltfNodesRecursive(Host, RootComp, Asset, RootIdx, MeshConfig, Visited, LoadedMeshes, &CalibratedMids, &Pictures);
		}
	}
	if (LoadedMeshes == 0)
	{
		Host->Destroy();
		return false;
	}
#if WITH_EDITOR
	if (GShaderCompilingManager)
	{
		GShaderCompilingManager->FinishAllCompilation();
	}
#endif

	DestroyCustomStadium();
	CustomStadiumActor = Host;
	const int32 CalibratedMats = CalibratedMids.Num();
	ForgetSeats();
	LastCalibratedStadiumMaterialCount = CalibratedMats;
	SetActorTreeHidden(DefaultStadiumRoot, bHideDefaultStadium);
	bHideDefaultPitchActive = bHideDefaultPitch;
	if (bHideDefaultStadium && !bHideDefaultPitch)
	{
		SetActorTreeHidden(PitchSurfaceActor, false);
		SetNativePitchDepthBias(true, NativePitchHalfExtentsCm);
	}
	else
	{
		SetNativePitchDepthBias(false);
		SetActorTreeHidden(PitchSurfaceActor, bHideDefaultPitch);
	}
	ApplyPitchSurfaceAndCondition();
	SetActorTreeHidden(GoalsRoot, bHideDefaultGoals);
	ActiveStadiumLabel = Label;
	ActiveStadiumDir = FPaths::GetPath(GlbPath);
	SetStadiumBroadcastCameraOffset(BroadcastCameraOffsetCm);
	if (bEnable3DCrowds)
	{
		RebuildStadiumCrowds(CustomStadiumActor);
	}
	else
	{
		ClearStadiumCrowds();
	}
	SyncStadiumAdboardsAndScreens(CustomStadiumActor);
	RefreshCurrentCamera();
	UpdateStadiumLightingCaptures();
	Pictures.Finish(Label);
	UE_LOG(LogFM27LiveBridge, Log, TEXT("Loaded drop-in stadium GLB '%s' (%s), reverse tangents: %s, calibrated mats: %d (%d of seats), crowds: %d"),
		*Label, *GlbPath, bReverseTangents ? TEXT("yes") : TEXT("no"), CalibratedMats, SeatMids[0].Num() + SeatMids[1].Num(), SpawnedCrowdTotalCount);
	return true;
}

void AFM27LiveBridgeActor::RestoreDefaultStadium()
{
	DestroyCustomStadium();
	ForgetSeats();
	LastCalibratedStadiumMaterialCount = 0;
	bHideDefaultPitchActive = false;
	RoofCutawayYCm = -3350.0f;
	RoofCutawayMinZCm = 1150.0f;
	RoofHighCutawayYCm = -950.0f;
	RoofHighCutawayMinZCm = 4350.0f;
	SetStadiumLightingFacts(0.0f, false, false);
	UpdateStadiumRoofCutawayMpc(false);
	SetNativePitchDepthBias(false);
	SetActorTreeHidden(DefaultStadiumRoot, false);
	SetActorTreeHidden(PitchSurfaceActor, false);
	ApplyPitchSurfaceAndCondition();
	SetActorTreeHidden(GoalsRoot, false);
	ActiveStadiumLabel = TEXT("Default");
	ActiveStadiumDir.Reset();
	SetStadiumBroadcastCameraOffset(FVector2D::ZeroVector);
	if (bEnable3DCrowds && IsValid(DefaultStadiumRoot))
	{
		RebuildStadiumCrowds(DefaultStadiumRoot);
	}
	else
	{
		ClearStadiumCrowds();
	}
	SyncStadiumAdboardsAndScreens(DefaultStadiumRoot);
	UpdateStadiumLightingCaptures();
	RefreshHudStatusString((bHasLastSlot && LastAppliedSlot.IsValid()) ? LastAppliedSlot.Get() : nullptr);
}

bool AFM27LiveBridgeActor::LoadCustomStadiumForTest(const FString& ConfigOrGlbDir)
{
	const FString Dir = FPaths::ConvertRelativePathToFull(ConfigOrGlbDir);
	const FString SpecJsonPath = FPaths::Combine(Dir, TEXT("stadium.json"));
	FString GlbFile = TEXT("stadium.glb");
	FVector OffsetCm = FVector::ZeroVector;
	FRotator RotDeg = FRotator::ZeroRotator;
	float Scale = 1.0f;
	bool bHideDefaultStadium = true;
	bool bHideDefaultPitch = false;
	bool bHideDefaultGoals = false;
	bool bReverseTangents = false;
	FVector2D BroadcastCameraOffsetCm = FVector2D::ZeroVector;
	FVector2D NativePitchHalfExtentsCm = FVector2D::ZeroVector;
	double PitchDayShade = 0.0;
	bool bRoofClosed = false;
	bool bIndoorLighting = false;

	FString JsonStr;
	if (FPaths::FileExists(SpecJsonPath) && FFileHelper::LoadFileToString(JsonStr, *SpecJsonPath))
	{
		TSharedPtr<FJsonObject> Obj;
		const TSharedRef<TJsonReader<>> JsonReader = TJsonReaderFactory<>::Create(JsonStr);
		if (FJsonSerializer::Deserialize(JsonReader, Obj) && Obj.IsValid())
		{
			Obj->TryGetStringField(TEXT("file"), GlbFile);
			const TArray<TSharedPtr<FJsonValue>>* OffArr = nullptr;
			if (Obj->TryGetArrayField(TEXT("offset_cm"), OffArr) && OffArr && OffArr->Num() >= 3)
			{
				OffsetCm = FVector((*OffArr)[0]->AsNumber(), (*OffArr)[1]->AsNumber(), (*OffArr)[2]->AsNumber());
			}
			const TArray<TSharedPtr<FJsonValue>>* RotArr = nullptr;
			if (Obj->TryGetArrayField(TEXT("rotation_deg"), RotArr) && RotArr && RotArr->Num() >= 3)
			{
				RotDeg = FRotator((*RotArr)[1]->AsNumber(), (*RotArr)[2]->AsNumber(), (*RotArr)[0]->AsNumber());
			}
			double ScaleVal = 1.0;
			if (Obj->TryGetNumberField(TEXT("scale"), ScaleVal))
			{
				Scale = static_cast<float>(ScaleVal);
			}
			Obj->TryGetBoolField(TEXT("hide_default_stadium"), bHideDefaultStadium);
			Obj->TryGetBoolField(TEXT("hide_default_pitch"), bHideDefaultPitch);
			Obj->TryGetBoolField(TEXT("hide_default_goals"), bHideDefaultGoals);
			Obj->TryGetBoolField(TEXT("reverse_tangents"), bReverseTangents);
			double DistanceCm = 0.0;
			if (Obj->TryGetNumberField(TEXT("broadcast_distance_offset_cm"), DistanceCm) && FMath::IsFinite(DistanceCm))
			{
				BroadcastCameraOffsetCm.X = FMath::Clamp<double>(DistanceCm, MinBroadcastDistanceOffsetCm, MaxBroadcastDistanceOffsetCm);
			}
			double HeightCm = 0.0;
			if (Obj->TryGetNumberField(TEXT("broadcast_height_offset_cm"), HeightCm) && FMath::IsFinite(HeightCm))
			{
				BroadcastCameraOffsetCm.Y = FMath::Clamp<double>(HeightCm, MinBroadcastHeightOffsetCm, MaxBroadcastHeightOffsetCm);
			}
			const TArray<TSharedPtr<FJsonValue>>* HalfExtents = nullptr;
			if (Obj->TryGetArrayField(TEXT("native_pitch_half_extents_cm"), HalfExtents) && HalfExtents && HalfExtents->Num() == 2
				&& (*HalfExtents)[0]->Type == EJson::Number && (*HalfExtents)[1]->Type == EJson::Number)
			{
				const double X = (*HalfExtents)[0]->AsNumber();
				const double Y = (*HalfExtents)[1]->AsNumber();
				if (FMath::IsFinite(X) && FMath::IsFinite(Y) && X >= MinNativePitchHalfXcm && Y >= MinNativePitchHalfYcm)
				{
					NativePitchHalfExtentsCm = FVector2D(X, Y);
				}
			}
			// Phase 3C-ready optional deterministic roof cutaway overrides from stadium.json
			RoofCutawayYCm = -3350.0f;
			RoofCutawayMinZCm = 1150.0f;
			RoofHighCutawayYCm = -950.0f;
			RoofHighCutawayMinZCm = 4350.0f;
			double CutY = 0.0;
			if (Obj->TryGetNumberField(TEXT("roof_cutaway_y_cm"), CutY) && FMath::IsFinite(CutY))
			{
				RoofCutawayYCm = FMath::Clamp(static_cast<float>(CutY), -6000.0f, -1200.0f);
			}
			double CutMinZ = 0.0;
			if (Obj->TryGetNumberField(TEXT("roof_cutaway_min_z_cm"), CutMinZ) && FMath::IsFinite(CutMinZ))
			{
				RoofCutawayMinZCm = FMath::Clamp(static_cast<float>(CutMinZ), 450.0f, 4500.0f);
			}
			Obj->TryGetNumberField(TEXT("pitch_day_shade"), PitchDayShade);
			Obj->TryGetBoolField(TEXT("roof_closed"), bRoofClosed);
			Obj->TryGetBoolField(TEXT("indoor_lighting"), bIndoorLighting);
		}
	}

	const FString GlbPath = FPaths::IsRelative(GlbFile) ? FPaths::Combine(Dir, GlbFile) : GlbFile;
	const FString Label = FPaths::GetCleanFilename(Dir);
	const bool bLoaded = LoadGlbStadiumFromSpec(
		GlbPath, OffsetCm, RotDeg, Scale, bHideDefaultStadium, bHideDefaultPitch, bHideDefaultGoals,
		bReverseTangents, BroadcastCameraOffsetCm, NativePitchHalfExtentsCm, Label);
	if (bLoaded)
	{
		// Here all eight floodlights throw shadows, unless they shine through the roof (see below). In the pack (386, 23 Dec 2026) the roof takes more than 5% of
		// the floodlights off the pitch at the three below and one closed one. Under the closed roof of 776297 four shadowed
		// lamps came out 6 to 9% brighter than eight.
		static const TCHAR* const RoofBelowLamps[] = { TEXT("70096158"), TEXT("1046"), TEXT("630") };
		const bool bRoofBlocksLamps = bRoofClosed || Algo::AnyOf(RoofBelowLamps, [&Label](const TCHAR* Id) { return Label == Id; });
		// At these three and 107207 the roof took light off the pitch, at all but 1046 with a black shadow across it. In reality the lamps hang below such a roof,
		// so ours shine through it, as at all other grounds.
		const bool bLowRoof = Label == TEXT("107207") || (bRoofBlocksLamps && !bRoofClosed);
		SetStadiumLightingFacts(
			FMath::IsFinite(PitchDayShade) ? FMath::Clamp(static_cast<float>(PitchDayShade), 0.0f, 1.0f) : 0.0f,
			bRoofClosed, bIndoorLighting, bRoofBlocksLamps, bLowRoof);
	}
	RefreshHudStatusString((bHasLastSlot && LastAppliedSlot.IsValid()) ? LastAppliedSlot.Get() : nullptr);
	return bLoaded;
}

void AFM27LiveBridgeActor::ResolveAndLoadStadiumForTeam(int32 HomeTeamId, int32 StadiumId)
{
	const FString BaseDir = ResolveEffectiveStadiumsDir();
	if (!FPaths::DirectoryExists(BaseDir))
	{
		RestoreDefaultStadium();
		return;
	}

	// 1. Optional stadiums/config.json keyed by StadiumId, HomeTeamId, or "default".
	const FString ConfigPath = FPaths::Combine(BaseDir, TEXT("config.json"));
	FString ConfigStr;
	if (FPaths::FileExists(ConfigPath) && FFileHelper::LoadFileToString(ConfigStr, *ConfigPath))
	{
		TSharedPtr<FJsonObject> CfgObj;
		const TSharedRef<TJsonReader<>> JsonReader = TJsonReaderFactory<>::Create(ConfigStr);
		if (FJsonSerializer::Deserialize(JsonReader, CfgObj) && CfgObj.IsValid())
		{
			FString Entry;
			const FString StadiumKey = FString::FromInt(StadiumId);
			const FString TeamKey = FString::FromInt(HomeTeamId);
			if ((StadiumId > 0 && CfgObj->TryGetStringField(StadiumKey, Entry)) ||
				(HomeTeamId > 0 && CfgObj->TryGetStringField(TeamKey, Entry)) ||
				CfgObj->TryGetStringField(TEXT("default"), Entry))
			{
				const FString TargetPath = FPaths::IsRelative(Entry) ? FPaths::Combine(BaseDir, Entry) : Entry;
				if (FPaths::DirectoryExists(TargetPath) && LoadCustomStadiumForTest(TargetPath))
				{
					return;
				}
				if (FPaths::FileExists(TargetPath) && LoadGlbStadiumFromSpec(
					TargetPath, FVector::ZeroVector, FRotator::ZeroRotator, 1.0f, true, false, false,
					false, FVector2D::ZeroVector, FVector2D::ZeroVector, FPaths::GetBaseFilename(TargetPath)))
				{
					SetStadiumLightingFacts(0.0f, false, false);
					return;
				}
			}
		}
	}

	// 2. stadiums/<StadiumId>/stadium.glb (preferred; matches FM Stadium UniqueId)
	if (StadiumId > 0)
	{
		const FString StadiumDir = FPaths::Combine(BaseDir, FString::FromInt(StadiumId));
		if (FPaths::FileExists(FPaths::Combine(StadiumDir, TEXT("stadium.glb"))) && LoadCustomStadiumForTest(StadiumDir))
		{
			return;
		}
	}

	// 3. stadiums/<HomeTeamId>/stadium.glb (fallback when StadiumId == 0 or matches Club ID)
	if (HomeTeamId > 0 && HomeTeamId != StadiumId)
	{
		const FString TeamDir = FPaths::Combine(BaseDir, FString::FromInt(HomeTeamId));
		if (FPaths::FileExists(FPaths::Combine(TeamDir, TEXT("stadium.glb"))) && LoadCustomStadiumForTest(TeamDir))
		{
			return;
		}
	}

	// 4. stadiums/default/stadium.glb
	const FString DefaultDir = FPaths::Combine(BaseDir, TEXT("default"));
	if (FPaths::FileExists(FPaths::Combine(DefaultDir, TEXT("stadium.glb"))) && LoadCustomStadiumForTest(DefaultDir))
	{
		return;
	}

	RestoreDefaultStadium();
}

bool AFM27LiveBridgeActor::ReloadDropInStadium()
{
	const int32 TeamId = Reader.HasValidMeta() ? Reader.GetCachedMeta().HomeTeamId : 0;
	const int32 StadiumId = Reader.HasValidMeta() ? Reader.GetCachedMeta().StadiumId : 0;

	// First press when nothing custom is loaded tries exact match for the current match/clip.
	if (CustomStadiumActor == nullptr && ManualStadiumCycleIndex < 0)
	{
		LastLoadedHomeTeamId = MIN_int32;
		LastLoadedStadiumId = MIN_int32;
		ResolveAndLoadStadiumForTeam(TeamId, StadiumId);
		LastLoadedHomeTeamId = TeamId;
		LastLoadedStadiumId = StadiumId;
		if (CustomStadiumActor != nullptr)
		{
			RefreshHudStatusString((bHasLastSlot && LastAppliedSlot.IsValid()) ? LastAppliedSlot.Get() : nullptr);
			return true;
		}
	}

	const FString BaseDir = ResolveEffectiveStadiumsDir();
	TArray<FString> Candidates;
	if (FPaths::DirectoryExists(BaseDir))
	{
		TArray<FString> SubDirs;
		IFileManager::Get().FindFiles(SubDirs, *FPaths::Combine(BaseDir, TEXT("*")), false, true);
		SubDirs.Sort();
		for (const FString& DirName : SubDirs)
		{
			if (DirName == TEXT("_test_sample"))
			{
				continue;
			}
			const FString FullDir = FPaths::Combine(BaseDir, DirName);
			if (FPaths::FileExists(FPaths::Combine(FullDir, TEXT("stadium.glb"))))
			{
				if (DirName == TEXT("5114336"))
				{
					Candidates.Insert(FullDir, 0);
				}
				else
				{
					Candidates.Add(FullDir);
				}
			}
		}
	}

	if (Candidates.Num() == 0)
	{
		RestoreDefaultStadium();
		ManualStadiumCycleIndex = -1;
		return false;
	}

	ManualStadiumCycleIndex = (ManualStadiumCycleIndex + 1) % (Candidates.Num() + 1);
	if (ManualStadiumCycleIndex == Candidates.Num())
	{
		RestoreDefaultStadium();
		ManualStadiumCycleIndex = -1;
		return false;
	}

	LastLoadedHomeTeamId = TeamId;
	LastLoadedStadiumId = StadiumId;
	const bool bLoaded = LoadCustomStadiumForTest(Candidates[ManualStadiumCycleIndex]);
	RefreshHudStatusString((bHasLastSlot && LastAppliedSlot.IsValid()) ? LastAppliedSlot.Get() : nullptr);
	return bLoaded;
}

void AFM27LiveBridgeActor::ShowSnowAround()
{
	const float Wanted = LastSnowCoverage * SnowAroundSwitch();
	if (!IsValid(CustomStadiumActor) || FMath::IsNearlyEqual(Wanted, SnowAroundShown, 0.002f))
	{
		return;
	}
	if (SnowAroundShown < 0.0f)
	{
		// A new crowd: mark every metre with somebody on it, and a step around them
		constexpr int32 Wide = 192, High = 160;		// 1 m each, as build_stadium_snow.py reads it
		TArray64<uint8> Seats;
		Seats.SetNumZeroed(Wide * High);
		FTransform At;
		for (int32 i = 0; IsValid(CrowdSpectatorISM) && i < CrowdSpectatorISM->GetInstanceCount(); ++i)
		{
			if (!CrowdSpectatorISM->GetInstanceTransform(i, At, true))
			{
				continue;
			}
			const double X = At.GetLocation().X / 100.0 + Wide / 2, Y = At.GetLocation().Y / 100.0 + High / 2;
			for (int32 V = FMath::Max(FMath::FloorToInt32(Y) - 3, 0); V <= FMath::Min(FMath::FloorToInt32(Y) + 3, High - 1); ++V)
			{
				for (int32 U = FMath::Max(FMath::FloorToInt32(X) - 3, 0); U <= FMath::Min(FMath::FloorToInt32(X) + 3, Wide - 1); ++U)
				{
					const double Away = FMath::Sqrt(FMath::Square(U + 0.5 - X) + FMath::Square(V + 0.5 - Y));
					uint8& Texel = Seats[V * Wide + U];
					Texel = FMath::Max(Texel, static_cast<uint8>(255.0 * FMath::Clamp(2.5 - Away, 0.0, 1.0)));
				}
			}
		}
		SnowSeatsTex = UTexture2D::CreateTransient(Wide, High, PF_G8, NAME_None, Seats);
		if (SnowSeatsTex)
		{
			SnowSeatsTex->SRGB = false;
			SnowSeatsTex->AddressX = TA_Clamp;
			SnowSeatsTex->AddressY = TA_Clamp;
			SnowSeatsTex->NeverStream = true;
			SnowSeatsTex->Filter = TF_Bilinear;
			SnowSeatsTex->UpdateResource();
		}
	}
	const bool bNewSeats = SnowAroundShown < 0.0f;
	SnowAroundShown = Wanted;
	int32 Changed = 0;
	CustomStadiumActor->ForEachComponent<UStaticMeshComponent>(false, [&](UStaticMeshComponent* Part)
	{
		for (int32 i = 0; i < Part->GetNumMaterials(); ++i)
		{
			UMaterialInstanceDynamic* Mid = Cast<UMaterialInstanceDynamic>(Part->GetMaterial(i));
			float Now = 0.0f;
			// Only the materials of build_stadium_snow.py know this name
			if (!Mid || !Mid->GetScalarParameterValue(TEXT("SnowAround"), Now))
			{
				continue;
			}
			if (bNewSeats && SnowSeatsTex)
			{
				Mid->SetTextureParameterValue(TEXT("SnowSeats"), SnowSeatsTex);
			}
			if (Now != Wanted)
			{
				Mid->SetScalarParameterValue(TEXT("SnowAround"), Wanted);
				++Changed;
			}
		}
	});
	UpdateTurfClumpGrid(GetTurfClumpFocusPos(), true);
	UE_LOG(LogFM27LiveBridge, Log, TEXT("[Snow] beside the pitch: %.2f on %d materials"), Wanted, Changed);
}

void AFM27LiveBridgeActor::UpdateStadiumRoofCutawayMpc(bool bAllowCutaway)
{
	UpdateStadiumScreenVisibility(bAllowCutaway);
	UWorld* World = GetWorld();
	if (!World || !StadiumMpcAsset)
	{
		return;
	}
	UMaterialParameterCollectionInstance* MpcInst = World->GetParameterCollectionInstance(StadiumMpcAsset);
	if (!MpcInst)
	{
		return;
	}
	MpcInst->SetScalarParameterValue(TEXT("RoofCutawayEnabled"), bAllowCutaway ? 1.0f : 0.0f);
	MpcInst->SetScalarParameterValue(TEXT("RoofCutawayY"), RoofCutawayYCm);
	MpcInst->SetScalarParameterValue(TEXT("RoofCutawayMinZ"), RoofCutawayMinZCm);
	MpcInst->SetScalarParameterValue(TEXT("RoofHighCutawayY"), RoofHighCutawayYCm);
	MpcInst->SetScalarParameterValue(TEXT("RoofHighCutawayMinZ"), RoofHighCutawayMinZCm);
}
