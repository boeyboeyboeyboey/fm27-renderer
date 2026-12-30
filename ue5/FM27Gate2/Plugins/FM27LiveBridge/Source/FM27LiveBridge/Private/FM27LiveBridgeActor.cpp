#include "FM27LiveBridgeActor.h"
#include "FM27LampContact.h"
#include "FM27PlayerShade.h"
#include "FM27LiveBridgeModule.h"
#include "FM27PoseableMeshComponent.h"
#include "FM27FaceMeshComponent.h"
#include "FM27RealFaceLoadTask.h"
#include "FM27SharedVideoSchema.h"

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
#include "Engine/GameViewportClient.h"
#include "Engine/LocalPlayer.h"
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
#include "Misc/PackageName.h"
#include "Misc/Paths.h"
#include "Modules/ModuleManager.h"
#include "ReferenceSkeleton.h"
#include "RenderingThread.h"
#include "RenderUtils.h"
#include "RHITypes.h"
#include "Serialization/JsonReader.h"
#include "Serialization/JsonSerializer.h"
#include "UObject/ObjectSaveContext.h"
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

namespace FM27Bridge_Core
{
	const TCHAR* LightingModeLabel(int32 EffectiveMode)
	{
		if (EffectiveMode == 2)
		{
			return TEXT("Golden");
		}
		if (EffectiveMode == 3)
		{
			return TEXT("Night");
		}
		return TEXT("Day");
	}

	FTransform ComputeHeadAnchorTransform(USkeletalMesh* Mesh, FName AttachBoneName)
	{
		if (!Mesh)
		{
			return FTransform::Identity;
		}
		const FReferenceSkeleton& RefSkel = Mesh->GetRefSkeleton();
		const int32 NumBones = RefSkel.GetNum();
		const int32 BoneIdx = RefSkel.FindBoneIndex(AttachBoneName);
		if (BoneIdx == INDEX_NONE)
		{
			return FTransform::Identity;
		}

		const TArray<FTransform>& RefPose = RefSkel.GetRefBonePose();
		TArray<FVector> CsPos;
		TArray<FQuat> CsRot;
		CsPos.SetNum(NumBones);
		CsRot.SetNum(NumBones);
		for (int32 i = 0; i < NumBones; ++i)
		{
			const int32 P = RefSkel.GetParentIndex(i);
			const FVector LP = RefPose[i].GetLocation();
			const FQuat LR = RefPose[i].GetRotation().GetNormalized();
			if (P < 0)
			{
				CsPos[i] = LP;
				CsRot[i] = LR;
			}
			else
			{
				CsRot[i] = (CsRot[P] * LR).GetNormalized();
				CsPos[i] = CsPos[P] + CsRot[P].RotateVector(LP);
			}
		}

		// Seat HeadAnchor at Z=148.0 cm on the head bone so heads follow head look/tilt
		// counter-rotation while sitting cleanly inside the 146.6-149.8 cm jersey crew collar.
		const FVector DesiredCsPos(0.0, 0.0, 148.0);
		const FQuat BoneRot = CsRot[BoneIdx];
		const FVector RelLoc = BoneRot.UnrotateVector(DesiredCsPos - CsPos[BoneIdx]);
		const FQuat RelRot = BoneRot.Inverse().GetNormalized();
		return FTransform(RelRot, RelLoc, FVector::OneVector);
	}
} // namespace FM27Bridge_Core
using namespace FM27Bridge_Core;

AFM27LiveBridgeActor::AFM27LiveBridgeActor()
{
	PrimaryActorTick.bCanEverTick = true;
	PrimaryActorTick.TickGroup = TG_PrePhysics;
	PrimaryActorTick.bTickEvenWhenPaused = true;

	EntityPoseStates.SetNum(FM27_MAX_ENTITIES);
	ScratchSlot = MakeUnique<FFM27FrameSlot>();
	LastAppliedSlot = MakeUnique<FFM27FrameSlot>();
	FMemory::Memzero(ScratchSlot.Get(), sizeof(FFM27FrameSlot));
	FMemory::Memzero(LastAppliedSlot.Get(), sizeof(FFM27FrameSlot));

	for (int32 i = 0; i < static_cast<int32>(FM27_MAX_ENTITIES); ++i)
	{
		EntityLastUniqueIds[i] = -1;
		EntityLastKitPair[i] = -1;
		EntityIsFemale[i] = false;
		EntityMountedRealFaceId[i] = -1;
		EntityNeckBandShown[i] = -1;
	}
	for (int32 k = 0; k < 4; ++k)
	{
		TeamNumberColors[k] = FLinearColor(0.92f, 0.93f, 0.94f, 1.0f);
		TeamShirtColors[k] = FLinearColor(0.15f, 0.25f, 0.55f, 1.0f);
	}
}

void AFM27LiveBridgeActor::BeginPlay()
{
	Super::BeginPlay();
	// Live matches show the referee and assistants. Offline captures never reach BeginPlay and keep the class default.
	bShowOfficials = true;
	InitializeLiveRig();
	SharedVideoExporter.Start();

	if (UWorld* World = GetWorld())
	{
		if (BroadcastCamera)
		{
			if (APlayerController* PC = World->GetFirstPlayerController())
			{
				PC->SetViewTarget(BroadcastCamera);
			}
		}
	}
}

// With the show flag alone the engine still takes the picture apart and puts it together again, so this is its own switch.
static void SetSkinGlow(bool bOn)
{
	static IConsoleVariable* const Var = IConsoleManager::Get().FindConsoleVariable(TEXT("r.SSS.Scale"));
	if (Var && (Var->GetFloat() > 0.0f) != bOn)
	{
		Var->Set(bOn ? 1.0f : 0.0f, ECVF_SetByCode);
	}
}

void AFM27LiveBridgeActor::EndPlay(const EEndPlayReason::Type EndPlayReason)
{
	SharedVideoExporter.Shutdown();
	Tactics.Reset();
	Breath.Reset();
	Spray.Reset();
	TurfBits.Reset();
	Drone.Reset();
	LampGlow.Reset();
	ForgetSunFlare();
	ForgetSunShadow();
	Reader.Disconnect();
	DrawEverything();
	FM27SetLampContact(FFM27LampContact());
	StopStoredLightCalculation();
	RemoveStoredLight();
	if (IsValid(TestGltfPreviewActor))
	{
		TestGltfPreviewActor->Destroy();
		TestGltfPreviewActor = nullptr;
	}
	// Tasks not yet started are dropped. Running ones are abandoned (their callbacks become no-ops); an abandoned task leaves its
	// asset rooted because a worker may still be using its parser.
	RealFaceLoadQueue.Empty();
	for (UFM27RealFaceLoadTask* Running : RealFaceLoadsInFlight)
	{
		if (Running)
		{
			Running->Abandon();
		}
	}
	RealFaceLoadsInFlight.Empty();
	for (UglTFRuntimeAsset* Done : RealFaceAssetsToUnroot)
	{
		if (Done)
		{
			Done->RemoveFromRoot();
		}
	}
	RealFaceAssetsToUnroot.Empty();
	bRealFaceReapplyPending = false;
	bRealFaceBatchActive = false;
	DestroyCustomStadium();
	SetNativePitchDepthBias(false);
	if (IsValid(TurfClumpISM))
	{
		TurfClumpISM->DestroyComponent();
		TurfClumpISM = nullptr;
	}
	if (IsValid(TurfDebrisISM))
	{
		TurfDebrisISM->DestroyComponent();
		TurfDebrisISM = nullptr;
	}
	if (IsValid(TurfMistISM))
	{
		TurfMistISM->DestroyComponent();
		TurfMistISM = nullptr;
	}
	if (IsValid(BreathVaporISM))
	{
		BreathVaporISM->DestroyComponent();
		BreathVaporISM = nullptr;
	}
	TurfDebrisParticles.Empty();
	TurfMistParticles.Empty();
	BreathParticles.Empty();
	bTurfDebrisHadInstances = false;
	bTurfMistHadInstances = false;
	bBreathHadInstances = false;
	bHideDefaultPitchActive = false;
	LastBallVelZ = 0.0;
	TurfClumpMid = nullptr;
	TurfShellsMid = nullptr;
	LiveWearTex = nullptr;
	LiveWearPixels.Empty();
	SlideMarkTex = nullptr;
	SlideMarkPixels.Empty();
	DestroyGoalNets();
	DestroyCornerFlags();
	DestroyOfficials();
	bTurfClumpsPopulated = false;
	ClearStadiumCrowds();
	DestroyReactiveStadiumSystems();
	UpdateStadiumRoofCutawayMpc(false);
	DestroySpawnedPlayers();
	SaveHeadLog();
	Super::EndPlay(EndPlayReason);
}

void AFM27LiveBridgeActor::DestroySpawnedPlayers()
{
	FM27SetPlayerShade(FFM27PlayerShade());
	for (AActor* Act : EntityActors)
	{
		if (IsValid(Act))
		{
			Act->Destroy();
		}
	}
	EntityActors.Empty();
	EntityPoseComps.Empty();
	EntityKeeperParts.Empty();
	EntityBootParts.Empty();
	EntityHeadAnchors.Empty();
	EntityFallbackHeadComps.Empty();
	EntityFallbackHairComps.Empty();
	EntityBeardComps.Empty();
	EntityStyleMats.Empty();
	EntityBeardMats.Empty();
	EntityRealFaceComps.Empty();
	EntityRealFaceEye0Comps.Empty();
	EntityRealFaceEye1Comps.Empty();
	EntityHairMats.Empty();
	EntitySkinMats.Empty();
	EntityOwnFaceMats.Empty();
	EntityNeckMats.Empty();
	bRigInitialized = false;
}

FString AFM27LiveBridgeActor::LabelOf(const AActor* Actor) const
{
	const FString* Kept = LabelsForPackage.Find(Actor->GetFName());
	return Kept ? *Kept : Actor->GetActorNameOrLabel();
}

void AFM27LiveBridgeActor::GiveLabel(AActor* Actor, const FString& Label)
{
#if WITH_EDITOR
	Actor->SetActorLabel(Label, false);
#else
	LabelsForPackage.Add(Actor->GetFName(), Label);
#endif
}

#if WITH_EDITOR
void AFM27LiveBridgeActor::PreSave(FObjectPreSaveContext SaveContext)
{
	Super::PreSave(SaveContext);
	LabelsForPackage.Reset();
	if (SaveContext.IsCooking() && GetLevel())
	{
		for (const AActor* Actor : GetLevel()->Actors)
		{
			if (Actor)
			{
				LabelsForPackage.Add(Actor->GetFName(), Actor->GetActorNameOrLabel());
			}
		}
		LabelsForPackage.KeySort(FNameLexicalLess());
	}
}
#endif

void AFM27LiveBridgeActor::EnsureSceneActorsBound()
{
	UWorld* World = GetWorld();
	if (!World)
	{
		return;
	}

	FloodLightActors.Empty();
	StandCanopyLightActors.Empty();
	PitchReflectionCaptureActor = nullptr;
	GoalNetMids.Empty();
	StiffNetParts.Empty();
	StiffFlagParts.Empty();
	for (TActorIterator<AActor> It(World); It; ++It)
	{
		AActor* Act = *It;
		if (!IsValid(Act))
		{
			continue;
		}
		const FString Label = LabelOf(Act);
		const FString Name = Act->GetName();

		// The net of the map with its bars, which the moving nets replace. Posts and bars of the goal stay.
		if (Label.StartsWith(TEXT("Goal_Net")) || Label.StartsWith(TEXT("Goal_Back")) || Label.StartsWith(TEXT("Goal_Side")) || Label.StartsWith(TEXT("Goal_Rear")))
		{
			if (const AStaticMeshActor* Part = Cast<AStaticMeshActor>(Act))
			{
				StiffNetParts.Add(Part->GetStaticMeshComponent());
			}
		}
		else if (Label.StartsWith(TEXT("CornerFlag_")))
		{
			if (const AStaticMeshActor* Part = Cast<AStaticMeshActor>(Act))
			{
				StiffFlagParts.Add(Part->GetStaticMeshComponent());
			}
		}

		if (!BallActor && (Label == TEXT("MatchBall") || Name.StartsWith(TEXT("MatchBall"))))
		{
			BallActor = Act;
		}
		else if (!BroadcastCamera && (Label == TEXT("BroadcastCamera") || Name.StartsWith(TEXT("BroadcastCamera"))))
		{
			BroadcastCamera = Cast<ACineCameraActor>(Act);
		}
		else if (!DefaultStadiumRoot && (Label == TEXT("DefaultStadiumRoot") || Name.StartsWith(TEXT("DefaultStadiumRoot"))))
		{
			DefaultStadiumRoot = Act;
		}
		else if (!GoalsRoot && (Label == TEXT("GoalsRoot") || Name.StartsWith(TEXT("GoalsRoot"))))
		{
			GoalsRoot = Act;
		}
		else if (!PitchSurfaceActor && (Label == TEXT("Pitch_Surface") || Name.StartsWith(TEXT("Pitch_Surface"))))
		{
			PitchSurfaceActor = Cast<AStaticMeshActor>(Act);
		}
		else if (!TurfShellsActor && (Label == TEXT("Pitch_TurfShells") || Name.StartsWith(TEXT("Pitch_TurfShells"))))
		{
			TurfShellsActor = Cast<AStaticMeshActor>(Act);
		}
		else if (!KeyLightActor && (Label == TEXT("Light_StadiumKey") || Act->IsA<ADirectionalLight>()))
		{
			KeyLightActor = Cast<ADirectionalLight>(Act);
		}
		else if (!SkyLightActor && (Label == TEXT("Light_StadiumSkyFill") || Act->IsA<ASkyLight>()))
		{
			SkyLightActor = Cast<ASkyLight>(Act);
		}
		else if (!HeightFogActor && (Label == TEXT("Env_HeightFog") || Act->IsA<AExponentialHeightFog>()))
		{
			HeightFogActor = Cast<AExponentialHeightFog>(Act);
		}
		else if (!SkyAtmosphereComp && (Label == TEXT("Env_SkyAtmosphere") || Act->FindComponentByClass<USkyAtmosphereComponent>()))
		{
			SkyAtmosphereComp = Act->FindComponentByClass<USkyAtmosphereComponent>();
			bSkyAtmoDefaultsCached = false; // a new binding caches its own level defaults
		}
		else if (!VolumetricCloudComp && (Label == TEXT("Env_VolumetricCloud") || Act->FindComponentByClass<UVolumetricCloudComponent>()))
		{
			VolumetricCloudComp = Act->FindComponentByClass<UVolumetricCloudComponent>();
		}
		else if (!PostProcessActor && (Label == TEXT("PostProcess_BroadcastTV") || Act->IsA<APostProcessVolume>()))
		{
			PostProcessActor = Cast<APostProcessVolume>(Act);
		}
		else if (Label.StartsWith(TEXT("Light_FloodTower_")))
		{
			if (ASpotLight* SL = Cast<ASpotLight>(Act))
			{
				FloodLightActors.Add(SL);
			}
		}
		else if (Label.StartsWith(TEXT("Light_StandCanopy_")))
		{
			if (APointLight* PL = Cast<APointLight>(Act))
			{
				StandCanopyLightActors.Add(PL);
			}
		}
		else if (!PitchReflectionCaptureActor && (Label == TEXT("Env_PitchReflectionCapture") || Act->IsA<ASphereReflectionCapture>()))
		{
			PitchReflectionCaptureActor = Cast<ASphereReflectionCapture>(Act);
			if (PitchReflectionCaptureActor)
			{
				// Never drawn. The engine measures the average brightness of baked captures only and takes 0 for one made while running, so with it
				// reflections get up to 10,000 times too strong (ComputeMixingWeight) and the whole picture turns white. In tests that began only
				// after several changes of bodies in one start (30 Dec 2026). Until then the picture was the same as without the capture.
				PitchReflectionCaptureActor->GetCaptureComponent()->SetVisibility(false);
			}
		}
		else if (Label.StartsWith(TEXT("Goal_Net")))
		{
			if (AStaticMeshActor* NetAct = Cast<AStaticMeshActor>(Act))
			{
				if (UStaticMeshComponent* NetSmc = NetAct->GetStaticMeshComponent())
				{
					if (UMaterialInterface* BaseNetMat = NetSmc->GetMaterial(0))
					{
						UMaterialInstanceDynamic* NetMid = Cast<UMaterialInstanceDynamic>(BaseNetMat);
						if (!NetMid)
						{
							NetMid = UMaterialInstanceDynamic::Create(BaseNetMat, this);
							if (NetMid)
							{
								NetSmc->SetMaterial(0, NetMid);
							}
						}
						if (NetMid)
						{
							GoalNetMids.Add(NetMid);
						}
					}
				}
			}
		}
	}

	// Map_Gate3_Live holds 62 copies each of the sky light, sky atmosphere and height fog (left by repeated
	// scene builds). The renderer uses only one of each, which need not be the one bound above, so the
	// bridge's fog settings had no effect. Hide every copy except the bound one, and make sure the bound
	// ones are visible (the hidden flag is serialized if an editor session saves the map).
	if (SkyLightActor && SkyLightActor->GetLightComponent())
	{
		SkyLightActor->GetLightComponent()->SetVisibility(true);
	}
	if (HeightFogActor && HeightFogActor->GetComponent())
	{
		HeightFogActor->GetComponent()->SetVisibility(true);
	}
	if (SkyAtmosphereComp)
	{
		SkyAtmosphereComp->SetVisibility(true);
	}
	if (VolumetricCloudComp)
	{
		VolumetricCloudComp->SetVisibility(true);
	}
	for (TActorIterator<AActor> It(World); It; ++It)
	{
		AActor* Act = *It;
		if (!IsValid(Act))
		{
			continue;
		}
		if (ASkyLight* OtherSkyLight = Cast<ASkyLight>(Act))
		{
			if (SkyLightActor && OtherSkyLight != SkyLightActor.Get() && OtherSkyLight->GetLightComponent())
			{
				OtherSkyLight->GetLightComponent()->SetVisibility(false);
			}
		}
		else if (AExponentialHeightFog* OtherFog = Cast<AExponentialHeightFog>(Act))
		{
			if (HeightFogActor && OtherFog != HeightFogActor.Get() && OtherFog->GetComponent())
			{
				OtherFog->GetComponent()->SetVisibility(false);
			}
		}
		else if (USkyAtmosphereComponent* OtherAtmo = Act->FindComponentByClass<USkyAtmosphereComponent>())
		{
			if (SkyAtmosphereComp && OtherAtmo != SkyAtmosphereComp.Get())
			{
				OtherAtmo->SetVisibility(false);
			}
		}
		else if (UVolumetricCloudComponent* OtherCloud = Act->FindComponentByClass<UVolumetricCloudComponent>())
		{
			if (VolumetricCloudComp && OtherCloud != VolumetricCloudComp.Get())
			{
				OtherCloud->SetVisibility(false);
			}
		}
	}

	if (BallActor && BallActor->GetRootComponent())
	{
		BallActor->GetRootComponent()->SetMobility(EComponentMobility::Movable);
		if (!IsValid(BallMid))
		{
			if (AStaticMeshActor* BallSma = Cast<AStaticMeshActor>(BallActor))
			{
				if (UStaticMeshComponent* BallSmc = BallSma->GetStaticMeshComponent())
				{
					if (UMaterialInterface* BaseBallMat = BallSmc->GetMaterial(0))
					{
						BallMid = UMaterialInstanceDynamic::Create(BaseBallMat, this);
						if (BallMid)
						{
							BallSmc->SetMaterial(0, BallMid);
						}
					}
				}
			}
		}
	}

	// Bind Goal Posts / Crossbars & 4 Corner Flags for Phase 3B BallContact physics
	if (IsValid(GoalsRoot) && GoalPostMids.Num() == 0)
	{
		TArray<AActor*> GoalChildren;
		GoalsRoot->GetAttachedActors(GoalChildren, false, true);
		auto CornerTagToIdx = [](const FString& L) -> int32
		{
			if (L.EndsWith(TEXT("_SW"))) return 0;
			if (L.EndsWith(TEXT("_NW"))) return 1;
			if (L.EndsWith(TEXT("_SE"))) return 2;
			if (L.EndsWith(TEXT("_NE"))) return 3;
			return -1;
		};
		for (AActor* Child : GoalChildren)
		{
			AStaticMeshActor* Sma = Cast<AStaticMeshActor>(Child);
			if (!Sma || !Sma->GetStaticMeshComponent())
			{
				continue;
			}
			const FString Label = LabelOf(Sma);
			UStaticMeshComponent* Smc = Sma->GetStaticMeshComponent();
			if (Label.StartsWith(TEXT("Goal_Post")) || Label.StartsWith(TEXT("Goal_Crossbar")))
			{
				if (UMaterialInterface* BaseMat = Smc->GetMaterial(0))
				{
					if (UMaterialInstanceDynamic* Mid = UMaterialInstanceDynamic::Create(BaseMat, this))
					{
						Smc->SetMaterial(0, Mid);
						GoalPostMids.Add(Mid);
					}
				}
			}
			else if (Label.StartsWith(TEXT("CornerFlag_Pole_")))
			{
				const int32 Idx = CornerTagToIdx(Label);
				if (Idx >= 0 && Idx < 4)
				{
					if (UMaterialInterface* BaseMat = Smc->GetMaterial(0))
					{
						if (UMaterialInstanceDynamic* Mid = UMaterialInstanceDynamic::Create(BaseMat, this))
						{
							Smc->SetMaterial(0, Mid);
							CornerFlagPoleMids[Idx] = Mid;
						}
					}
				}
			}
			else if (Label.StartsWith(TEXT("CornerFlag_Cloth_")))
			{
				const int32 Idx = CornerTagToIdx(Label);
				if (Idx >= 0 && Idx < 4)
				{
					if (UMaterialInterface* BaseMat = Smc->GetMaterial(0))
					{
						if (UMaterialInstanceDynamic* Mid = UMaterialInstanceDynamic::Create(BaseMat, this))
						{
							Smc->SetMaterial(0, Mid);
							CornerFlagClothMids[Idx] = Mid;
						}
					}
				}
			}
		}
	}

	if (!BroadcastCamera)
	{
		for (TActorIterator<ACineCameraActor> It(World); It; ++It)
		{
			BroadcastCamera = *It;
			break;
		}
	}

	if (BroadcastCamera)
	{
		if (UCineCameraComponent* CamComp = BroadcastCamera->GetCineCameraComponent())
		{
			FCameraFilmbackSettings Filmback = CamComp->Filmback;
			Filmback.SensorWidth = 36.0f;
			Filmback.SensorHeight = 20.25f;
			CamComp->SetFilmback(Filmback);
			CamComp->bConstrainAspectRatio = false;
			CamComp->SetCurrentFocalLength(BroadcastFocalMm);
		}
	}

	if (PitchSurfaceActor && !PitchSurfaceMid)
	{
		if (UStaticMeshComponent* Smc = PitchSurfaceActor->GetStaticMeshComponent())
		{
			if (UMaterialInterface* BasePitchMat = Smc->GetMaterial(0))
			{
				// The map names the ground of build_gate3_live_scene.py. The plugin's own copy (build_pitch_ground.py) has the water of r.FM27.RainWater.
				if (BasePitchMat->GetFName() == FName(TEXT("M_Gate3_BroadcastTurf")))
				{
					if (UMaterialInterface* Own = LoadObject<UMaterialInterface>(nullptr, TEXT("/FM27LiveBridge/M_PitchGround.M_PitchGround"), nullptr, LOAD_Quiet | LOAD_NoWarn))
					{
						BasePitchMat = Own;
					}
					else
					{
						UE_LOG(LogTemp, Warning, TEXT("[Turf] M_PitchGround is missing (build_pitch_ground.py makes it), rain water stays a mirror"));
					}
				}
				PitchSurfaceMid = UMaterialInstanceDynamic::Create(BasePitchMat, this);
				if (PitchSurfaceMid)
				{
					Smc->SetMaterial(0, PitchSurfaceMid);
					if (NativePitchVisualSource.Get() == Smc && IsValid(NativePitchVisual))
					{
						NativePitchVisual->SetMaterial(0, PitchSurfaceMid);
					}
				}
			}
		}
	}

	if (TurfShellsActor)
	{
		if (!bInitialTurfShellsCached)
		{
			InitialTurfShellsLoc = TurfShellsActor->GetActorLocation();
			InitialTurfShellsScale = TurfShellsActor->GetActorScale3D();
			bInitialTurfShellsCached = true;
		}
		if (UStaticMeshComponent* ShellSmc = TurfShellsActor->GetStaticMeshComponent())
		{
			ShellSmc->SetCastShadow(false);
			ShellSmc->bCastDynamicShadow = false;
			ShellSmc->bCastStaticShadow = false;
			ShellSmc->bCastContactShadow = false;
			ShellSmc->bAffectDistanceFieldLighting = false;
			ShellSmc->bVisibleInRayTracing = false;
			ShellSmc->bAffectDynamicIndirectLighting = false;
			ShellSmc->SetCollisionEnabled(ECollisionEnabled::NoCollision);
			UpdateTurfShellLayers();
		}
	}
	BindLiveWearTextureToTurfMids();

	InitializeGoalNets();
	InitializeCornerFlags();
	ApplyGoalNetAppearance();
}

static TAutoConsoleVariable<int32> CVarFM27PlayerBodies(
	TEXT("r.FM27.PlayerBodies"), 7,
	TEXT("7 = everything repaired, 6 = the back of the shirt follows the groove of the spine, as before 29 Dec 2026, 5 = arms end just inside the sleeves, 4 = with black triangles in some creases, 3 = and the picture of the kit is smeared over the shoulders, 2 = and the shorts come through the shirt when a leg is raised, ")
	TEXT("1 = shorts with two separate legs only, 0 = the bodies before 25 Dec 2026. Can be changed during a match."));

static TAutoConsoleVariable<int32> CVarFM27EvenMotion(
	TEXT("r.FM27.EvenMotion"), 1,
	TEXT("1 = draw the match by a steady clock, 0 = as the frames arrive from FM27."));

static TAutoConsoleVariable<int32> CVarFM27BallFxMatchTime(
	TEXT("r.FM27.BallFxMatchTime"), 1,
	TEXT("Speed of the ball for clods, spray and hits. 1: by match time, the same at every frame rate. 0: by the time of a drawn picture, right at 60 pictures a second only."));

static TAutoConsoleVariable<int32> CVarFM27MotionLog(
	TEXT("r.FM27.MotionLog"), 0,
	TEXT("1 = write to the log which moment of the match every picture shows."));

static TAutoConsoleVariable<int32> CVarFM27KitPrint(
	TEXT("r.FM27.KitPrint"), 1,
	TEXT("1 = the kit picture goes around the shirt, 0 = it is projected from the front and the back as before 25 Dec 2026."));

static TAutoConsoleVariable<int32> CVarFM27KitShade(
	TEXT("r.FM27.KitShade"), 1,
	TEXT("1 = kits are darker where little light gets, between the legs, under the arms and under the shirt, 0 = without. Can be changed during a match."));

static TAutoConsoleVariable<int32> CVarFM27SockFolds(
	TEXT("r.FM27.SockFolds"), 1,
	TEXT("1 = socks bunch up at the ankle, 0 = smooth. Can be changed during a match."));

static TAutoConsoleVariable<int32> CVarFM27ShortsInside(
	TEXT("r.FM27.ShortsInside"), 1,
	TEXT("1 = the inside of the shorts is drawn, dark, when one looks into them, 0 = one looks through them, as before 29 Dec 2026. Can be changed during a match."));

static TAutoConsoleVariable<int32> CVarFM27ArmpitCloth(
	TEXT("r.FM27.ArmpitCloth"), 1,
	TEXT("1 = cloth that folds over in the armpit of a raised arm looks like the rest of the shirt, 0 = like its dark inside. Can be changed during a match."));

static TAutoConsoleVariable<int32> CVarFM27ShoulderCloth(
	TEXT("r.FM27.ShoulderCloth"), 1,
	TEXT("1 = the shirt is smooth on top of the shoulder, 0 = crumpled there when an arm is raised, as before 29 Dec 2026. Can be changed during a match."));
static int32 ShoulderClothShown = 1;	// what the kits were told last (ChooseKitSides)

static TAutoConsoleVariable<float> CVarFM27KitLight(
	TEXT("r.FM27.KitLight"), 1.0f,
	TEXT("How much light kits throw back. 0 = as before 29 Dec 2026, coloured shirts darker than on TV, 1 = a quarter brighter, up to 2 = brighter still, blue gets paler. Can be changed during a match."));
static float KitLightShown = 1.0f;		// what the kits were told last (ChooseKitSides)

/** Swaps a player body for the one build_player_lods.py made on this PC after the body last changed, with simpler versions for distant views. */
static void UseBodyWithLods(TObjectPtr<USkeletalMesh>& Body)
{
	const FString Name = Body ? FPackageName::GetShortName(Body->GetOutermost()->GetName()) : FString();
	const FString Original = TEXT("/Game/Gate3/Characters/") + Name;
	FString OriginalFile;
	if (!Body || !FPackageName::DoesPackageExist(Original, &OriginalFile))
	{
		return;
	}
	const TPair<const TCHAR*, int32> Folders[] = { { TEXT("/FM27LiveBridge/Players9/"), 7 }, { TEXT("/FM27LiveBridge/Players8/"), 6 }, { TEXT("/FM27LiveBridge/Players7/"), 5 }, { TEXT("/FM27LiveBridge/Players6/"), 4 }, { TEXT("/FM27LiveBridge/Players5/"), 3 }, { TEXT("/FM27LiveBridge/Players4/"), 2 }, { TEXT("/FM27LiveBridge/Players3/"), 1 }, { TEXT("/FM27LiveBridge/Players2/"), 1 }, { TEXT("/FM27LiveBridge/Players/"), 0 } };
	for (const TPair<const TCHAR*, int32>& Folder : Folders)
	{
		const FString Copy = Folder.Key + Name;
		FString CopyFile;
		if (CVarFM27PlayerBodies.GetValueOnGameThread() < Folder.Value || !FPackageName::DoesPackageExist(Copy, &CopyFile))
		{
			continue;
		}
		if (IFileManager::Get().GetTimeStamp(*OriginalFile) > IFileManager::Get().GetTimeStamp(*CopyFile))
		{
			UE_LOG(LogFM27LiveBridge, Warning, TEXT("%s is older than the body it was made from, run build_player_lods.py again"), *Copy);
			continue;
		}
		if (USkeletalMesh* WithLods = LoadObject<USkeletalMesh>(nullptr, *Copy))
		{
			Body = WithLods;
			return;
		}
	}
	if (USkeletalMesh* Plain = LoadObject<USkeletalMesh>(nullptr, *Original))
	{
		Body = Plain;
	}
}

/** Tells the kits which layout of the picture to use. Only the bodies in Players3 to Players9 and the sleeves in Keepers2 have the one that goes around the
 *  shirt. All players share the kit materials, so one part without it keeps everybody on the old layout. */
void AFM27LiveBridgeActor::UpdateKitPrint()
{
	const auto HasIt = [](const USkeletalMesh* Body)
	{
		const FString Package = Body ? Body->GetOutermost()->GetName() : FString();
		return !Body || Package.StartsWith(TEXT("/FM27LiveBridge/Players3/")) || Package.StartsWith(TEXT("/FM27LiveBridge/Players4/")) || Package.StartsWith(TEXT("/FM27LiveBridge/Players5/"))
			|| Package.StartsWith(TEXT("/FM27LiveBridge/Players6/")) || Package.StartsWith(TEXT("/FM27LiveBridge/Players7/")) || Package.StartsWith(TEXT("/FM27LiveBridge/Players8/")) || Package.StartsWith(TEXT("/FM27LiveBridge/Players9/"));
	};
	bool bBodiesHaveIt = PlayerMeshAsset && HasIt(PlayerMeshAsset) && HasIt(FemalePlayerMeshAsset);
	const auto HasRoom = [](const USkeletalMesh* Body)
	{
		const FString Package = Body ? Body->GetOutermost()->GetName() : FString();
		return !Body || Package.StartsWith(TEXT("/FM27LiveBridge/Players5/")) || Package.StartsWith(TEXT("/FM27LiveBridge/Players6/"))
			|| Package.StartsWith(TEXT("/FM27LiveBridge/Players7/")) || Package.StartsWith(TEXT("/FM27LiveBridge/Players8/")) || Package.StartsWith(TEXT("/FM27LiveBridge/Players9/"));
	};
	bool bRoomUnderShirt = PlayerMeshAsset && HasRoom(PlayerMeshAsset) && HasRoom(FemalePlayerMeshAsset);
	const auto HasLongSkin = [](const USkeletalMesh* Body)
	{
		const FString Package = Body ? Body->GetOutermost()->GetName() : FString();
		return Package.StartsWith(TEXT("/FM27LiveBridge/Players8/")) || Package.StartsWith(TEXT("/FM27LiveBridge/Players9/"));
	};
	bool bLongSkin = HasLongSkin(PlayerMeshAsset) || HasLongSkin(FemalePlayerMeshAsset);	// one is enough: on the short arms of older bodies it does next to nothing
	for (const TArray<TObjectPtr<USkeletalMesh>>* Bodies : { &MaleBodyTypeMeshes, &FemaleBodyTypeMeshes })
	{
		for (const USkeletalMesh* Body : *Bodies)
		{
			bBodiesHaveIt &= HasIt(Body);
			bRoomUnderShirt &= HasRoom(Body);
			bLongSkin |= HasLongSkin(Body);
		}
	}
	for (UMaterialInstanceDynamic* Skin : EntitySkinMats)
	{
		if (Skin)
		{
			Skin->SetScalarParameterValue(TEXT("HiddenSkin"), bLongSkin ? 6.0f : 0.0f);	// cm away from the camera inside the sleeves, so that cloth wins
		}
	}
	for (int32 i = 0; i < 10 && bBodiesHaveIt; ++i)
	{
		const FString Sleeves = FString::Printf(TEXT("SKM_FM27_Keeper_%s_BT%d"), i < 5 ? TEXT("Male") : TEXT("Female"), i % 5);
		bBodiesHaveIt = FPackageName::DoesPackageExist(TEXT("/FM27LiveBridge/Keepers2/") + Sleeves) || !FPackageName::DoesPackageExist(TEXT("/FM27LiveBridge/Keepers/") + Sleeves);
	}
	KitPrintShown = CVarFM27KitPrint.GetValueOnGameThread() != 0 ? 1.0f : 0.0f;
	KitShadeShown = CVarFM27KitShade.GetValueOnGameThread() != 0 ? 1.0f : 0.0f;
	SockFoldsShown = CVarFM27SockFolds.GetValueOnGameThread() != 0 ? 1.0f : 0.0f;
	for (const TArray<TObjectPtr<UMaterialInstanceDynamic>>* Kits : { &KitShirtMats, &KitShortsMats })
	{
		for (UMaterialInstanceDynamic* Kit : *Kits)
		{
			if (Kit)
			{
				Kit->SetScalarParameterValue(TEXT("PrintLayout"), bBodiesHaveIt ? KitPrintShown : 0.0f);
				Kit->SetScalarParameterValue(TEXT("ShadeAmount"), KitShadeShown);
				Kit->SetScalarParameterValue(TEXT("SockFolds"), SockFoldsShown);
				Kit->SetScalarParameterValue(TEXT("FrontDrop"), bRoomUnderShirt ? 2.75f : 5.5f);      // cm that the front of the shirt sinks when somebody bends
			}
		}
	}
}

void AFM27LiveBridgeActor::ChooseKitSides()
{
	ShortsInsideShown = CVarFM27ShortsInside.GetValueOnGameThread() != 0 ? 1 : 0;
	ArmpitClothShown = CVarFM27ArmpitCloth.GetValueOnGameThread() != 0 ? 1 : 0;
	ShoulderClothShown = CVarFM27ShoulderCloth.GetValueOnGameThread() != 0 ? 1 : 0;
	KitLightShown = FMath::Clamp(CVarFM27KitLight.GetValueOnGameThread(), 0.0f, 2.0f);
	UMaterialInterface* Parent = KitBaseMaterial;
	if (ShortsInsideShown > 0 && Parent && Parent->GetFName() == FName(TEXT("M_KitCloth")))
	{
		if (UMaterialInterface* Inside = LoadObject<UMaterialInterface>(nullptr, TEXT("/FM27LiveBridge/M_KitCloth_Inside.M_KitCloth_Inside"), nullptr, LOAD_Quiet | LOAD_NoWarn))
		{
			Parent = Inside;
		}
	}
	const auto Replace = [](const auto& Parts, const UMaterialInterface* Old, UMaterialInterface* New)
	{
		for (const auto& Part : Parts)
		{
			for (int32 Slot = 0; IsValid(Part) && Slot < Part->GetNumMaterials(); ++Slot)
			{
				if (Part->GetMaterial(Slot) == Old)
				{
					Part->SetMaterial(Slot, New);
				}
			}
		}
	};
	for (TArray<TObjectPtr<UMaterialInstanceDynamic>>* Kits : { &KitShirtMats, &KitShortsMats })
	{
		for (TObjectPtr<UMaterialInstanceDynamic>& Kit : *Kits)
		{
			if (Kit && Parent && Kit->Parent != Parent)
			{
				UMaterialInstanceDynamic* Same = UMaterialInstanceDynamic::Create(Parent, this);
				Same->CopyParameterOverrides(Kit);
				Replace(EntityPoseComps, Kit, Same);
				Replace(EntityBootParts, Kit, Same);
				Replace(EntityKeeperParts, Kit, Same);
				Kit = Same;
			}
			if (Kit)
			{
				Kit->SetScalarParameterValue(TEXT("PitOut"), ArmpitClothShown);
				Kit->SetScalarParameterValue(TEXT("ShoulderCalm"), ShoulderClothShown);
				Kit->SetScalarParameterValue(TEXT("KitLight"), KitLightShown);
			}
		}
	}
	for (UMaterialInstanceDynamic* Skin : EntitySkinMats)
	{
		if (Skin)
		{
			Skin->SetScalarParameterValue(TEXT("InsideShorts"), Parent != KitBaseMaterial ? 1.0f : 0.0f);
		}
	}
}

void AFM27LiveBridgeActor::ChoosePlayerBodies()
{
	PlayerBodiesShown = CVarFM27PlayerBodies.GetValueOnGameThread();
	UseBodyWithLods(PlayerMeshAsset);
	UseBodyWithLods(FemalePlayerMeshAsset);
	for (TArray<TObjectPtr<USkeletalMesh>>* Bodies : { &MaleBodyTypeMeshes, &FemaleBodyTypeMeshes })
	{
		for (TObjectPtr<USkeletalMesh>& Body : *Bodies)
		{
			UseBodyWithLods(Body);
		}
	}
}

bool AFM27LiveBridgeActor::InitializeLiveRig()
{
	UWorld* World = GetWorld();
	if (!World)
	{
		return false;
	}

	// Cheaper ways to draw the same picture, only for the look without ray tracing. The console can still override them.
	if (World->WorldType == EWorldType::Game && !IsRayTracingEnabled())
	{
		static constexpr struct { const TCHAR* Name; int32 Value; } LiveLookSettings[] = {
			// Bend the players while they are drawn: about 300 separate skinning jobs a frame cost more on the GPU than the
			// repeated vertex work. Ray tracing needs the skinned copies.
			{ TEXT("r.SkinCache.Mode"), 0 },
			// Contact shading in one full-size pass instead of a half-size and a full-size one (about 1 ms). Not 2: on cards with
			// fast async compute that shades before the surface normals exist, which looks different and is untested.
			{ TEXT("r.AmbientOcclusion.Compute"), 1 },
			// Edge smoothing keeps its history at screen size instead of twice that, and without the flicker protection, which
			// smeared the scrolling boards and the crowd's arms (about 3 ms).
			{ TEXT("r.TSR.History.ScreenPercentage"), 100 },
			{ TEXT("r.TSR.ShadingRejection.Flickering"), 0 },
			// Haze in blocks of 16 pixels and 64 steps of depth instead of 8 and 128 (about 2 ms at night and in rain).
			{ TEXT("r.VolumetricFog.GridPixelSize"), 16 },
			{ TEXT("r.VolumetricFog.GridSizeZ"), 64 },
			// Nothing here is a Nanite mesh, and nothing big hides behind something else, so asking the card what is hidden costs
			// more than it saves (together about 0.6 ms).
			{ TEXT("r.Nanite"), 0 },
			{ TEXT("r.AllowOcclusionQueries"), 0 },
			// The card sends 4 KB of status messages back per frame instead of 256 KB, nearly all of it empty.
			{ TEXT("r.GPUMessage.MaxBufferSize"), 1 },
			// The light for nets, glass and rain in blocks twice as large (0.2 ms).
			{ TEXT("r.TranslucencyLightingVolume.Dim"), 32 },
			// Scratch memory from the ordinary pools. The shared kind saved no graphics memory here and cost 0.3 ms.
			{ TEXT("r.RDG.TransientAllocator"), 0 },
		};
		for (const auto& Setting : LiveLookSettings)
		{
			if (IConsoleVariable* Var = IConsoleManager::Get().FindConsoleVariable(Setting.Name))
			{
				Var->Set(Setting.Value, ECVF_SetByCode);
			}
		}
	}

	if (!PlayerMeshAsset)
	{
		PlayerMeshAsset = LoadObject<USkeletalMesh>(nullptr, TEXT("/Game/Gate3/Characters/SKM_FM27_Player_Male.SKM_FM27_Player_Male"));
		if (!PlayerMeshAsset)
		{
			PlayerMeshAsset = LoadObject<USkeletalMesh>(nullptr, TEXT("/Game/Gate3/Characters/SKM_FM27_Player_Headless.SKM_FM27_Player_Headless"));
		}
		if (!PlayerMeshAsset)
		{
			PlayerMeshAsset = LoadObject<USkeletalMesh>(nullptr, TEXT("/Game/Characters/Mannequins/Meshes/SKM_Manny_Simple.SKM_Manny_Simple"));
		}
	}
	if (!FemalePlayerMeshAsset)
	{
		FemalePlayerMeshAsset = LoadObject<USkeletalMesh>(nullptr, TEXT("/Game/Gate3/Characters/SKM_FM27_Player_Female.SKM_FM27_Player_Female"));
	}
	if (MaleBodyTypeMeshes.Num() < 5)
	{
		MaleBodyTypeMeshes.SetNum(5);
		for (int32 Bt = 0; Bt < 5; ++Bt)
		{
			if (!MaleBodyTypeMeshes[Bt])
			{
				const FString AssetPath = FString::Printf(TEXT("/Game/Gate3/Characters/SKM_FM27_Player_Male_BT%d.SKM_FM27_Player_Male_BT%d"), Bt, Bt);
				MaleBodyTypeMeshes[Bt] = LoadObject<USkeletalMesh>(nullptr, *AssetPath);
				if (!MaleBodyTypeMeshes[Bt])
				{
					MaleBodyTypeMeshes[Bt] = PlayerMeshAsset;
				}
			}
		}
	}
	if (FemaleBodyTypeMeshes.Num() < 5)
	{
		FemaleBodyTypeMeshes.SetNum(5);
		for (int32 Bt = 0; Bt < 5; ++Bt)
		{
			if (!FemaleBodyTypeMeshes[Bt])
			{
				const FString AssetPath = FString::Printf(TEXT("/Game/Gate3/Characters/SKM_FM27_Player_Female_BT%d.SKM_FM27_Player_Female_BT%d"), Bt, Bt);
				FemaleBodyTypeMeshes[Bt] = LoadObject<USkeletalMesh>(nullptr, *AssetPath);
				if (!FemaleBodyTypeMeshes[Bt])
				{
					FemaleBodyTypeMeshes[Bt] = FemalePlayerMeshAsset;
				}
			}
		}
	}
	if (World->IsGameWorld())	// the editor would save the copies into the map
	{
		ChoosePlayerBodies();
	}
	if (!FallbackHeadMeshAsset)
	{
		FallbackHeadMeshAsset = LoadObject<UStaticMesh>(nullptr, TEXT("/Game/Gate3/Characters/SM_FM27_FallbackHead.SM_FM27_FallbackHead"));
	}
	if (FallbackHairMeshes.Num() == 0)
	{
		const TCHAR* HairPaths[3] = {
			TEXT("/Game/Gate3/Characters/SM_FM27_Hair_Short.SM_FM27_Hair_Short"),
			TEXT("/Game/Gate3/Characters/SM_FM27_Hair_Medium.SM_FM27_Hair_Medium"),
			TEXT("/Game/Gate3/Characters/SM_FM27_Hair_Long.SM_FM27_Hair_Long"),
		};
		for (const TCHAR* HP : HairPaths)
		{
			if (UStaticMesh* HM = LoadObject<UStaticMesh>(nullptr, HP))
			{
				FallbackHairMeshes.Add(HM);
			}
		}
	}
	// The map names the kit material of build_gate3_live_scene.py. The plugin's own copy (build_kit_cloth.py) does the same and also the print around the shirt.
	if (!KitBaseMaterial || KitBaseMaterial->GetFName() == FName(TEXT("M_Gate3_KitCloth")))
	{
		if (UMaterialInterface* Own = LoadObject<UMaterialInterface>(nullptr, TEXT("/FM27LiveBridge/M_KitCloth.M_KitCloth"), nullptr, LOAD_Quiet | LOAD_NoWarn))
		{
			KitBaseMaterial = Own;
		}
	}
	if (!KitBaseMaterial)
	{
		KitBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_KitCloth.M_Gate3_KitCloth"));
		if (!KitBaseMaterial)
		{
			KitBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_Kit.M_Gate3_Kit"));
		}
		if (!KitBaseMaterial)
		{
			KitBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate2/Materials/M_Gate2_Solid.M_Gate2_Solid"));
		}
	}
	// The same for the skin: the plugin's own copy also gets dirty
	if (!SkinBaseMaterial || SkinBaseMaterial->GetFName() == FName(TEXT("M_Gate3_Skin")))
	{
		if (UMaterialInterface* Own = LoadObject<UMaterialInterface>(nullptr, TEXT("/FM27LiveBridge/M_PlayerSkin.M_PlayerSkin"), nullptr, LOAD_Quiet | LOAD_NoWarn))
		{
			SkinBaseMaterial = Own;
		}
	}
	if (!SkinBaseMaterial)
	{
		SkinBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_Skin.M_Gate3_Skin"));
	}
	if (!BootsBaseMaterial)
	{
		BootsBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_Boots.M_Gate3_Boots"));
	}
	if (!RealFaceSkinBaseMaterial)
	{
		RealFaceSkinBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_RealFaceSkin.M_Gate3_RealFaceSkin"));
	}
	if (!RealFaceHairBaseMaterial)
	{
		RealFaceHairBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_RealFaceHair.M_Gate3_RealFaceHair"));
	}
	if (!FallbackHairBaseMaterial)
	{
		FallbackHairBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_FallbackHair.M_Gate3_FallbackHair"));
	}
	if (!WeatherParticleMeshAsset)
	{
		WeatherParticleMeshAsset = LoadObject<UStaticMesh>(nullptr, TEXT("/Game/Gate3/Meshes/SM_WeatherParticleQuad.SM_WeatherParticleQuad"));
	}
	if (!WeatherParticleBaseMaterial)
	{
		WeatherParticleBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_WeatherParticle.M_Gate3_WeatherParticle"));
	}
	if (!TurfClumpMeshAsset)
	{
		TurfClumpMeshAsset = LoadObject<UStaticMesh>(nullptr, TEXT("/Game/Gate3/Meshes/SM_TurfClump3D.SM_TurfClump3D"));
	}
	if (!TurfClumpBaseMaterial)
	{
		TurfClumpBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_TurfClump3D.M_Gate3_TurfClump3D"));
	}
	// The plugin's own copy stays green against a low sun (r.FM27.GrassLowSun)
	if (UMaterialInterface* Own = LoadObject<UMaterialInterface>(nullptr, TEXT("/FM27LiveBridge/M_TurfTufts.M_TurfTufts"), nullptr, LOAD_Quiet | LOAD_NoWarn))
	{
		TurfClumpBaseMaterial = Own;
	}
	else
	{
		UE_LOG(LogFM27LiveBridge, Warning, TEXT("[Turf] M_TurfTufts is missing (build_turf_tufts.py makes it), the blades near the ball look like straw against a low sun"));
	}
	if (!TurfDebrisMeshAsset)
	{
		TurfDebrisMeshAsset = LoadObject<UStaticMesh>(nullptr, TEXT("/Game/Gate3/Meshes/SM_TurfDebrisClod.SM_TurfDebrisClod"));
	}
	if (!TurfDebrisBaseMaterial)
	{
		TurfDebrisBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_TurfDebris.M_Gate3_TurfDebris"));
	}
	if (!TurfMistBaseMaterial)
	{
		TurfMistBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_TurfMist.M_Gate3_TurfMist"));
	}
	if (!StadiumPbrMaskedMaterial)
	{
		StadiumPbrMaskedMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_StadiumPBR_Masked.M_Gate3_StadiumPBR_Masked"));
	}
	if (!StadiumPbrTwoSidedMaskedMaterial)
	{
		StadiumPbrTwoSidedMaskedMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_StadiumPBR_TwoSidedMasked.M_Gate3_StadiumPBR_TwoSidedMasked"));
	}
	if (!StadiumMpcAsset)
	{
		StadiumMpcAsset = LoadObject<UMaterialParameterCollection>(nullptr, TEXT("/Game/Gate3/Materials/MPC_Gate3_Stadium.MPC_Gate3_Stadium"));
	}
	if (!CrowdSpectatorMeshAsset)
	{
		CrowdSpectatorMeshAsset = LoadObject<UStaticMesh>(nullptr, TEXT("/Game/Gate3/Meshes/SM_CrowdSpectator.SM_CrowdSpectator"));
	}
	if (!CrowdSpectatorBaseMaterial)
	{
		CrowdSpectatorBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_CrowdVAT.M_Gate3_CrowdVAT"));
	}
	// The same material with clothes for the weather (build_crowd_fans.py), whatever the switch says now: it can change during the match
	if (UMaterialInterface* Own = LoadObject<UMaterialInterface>(nullptr, TEXT("/FM27LiveBridge/M_CrowdFans.M_CrowdFans"), nullptr, LOAD_Quiet | LOAD_NoWarn))
	{
		CrowdSpectatorBaseMaterial = Own;
	}
	else
	{
		UE_LOG(LogFM27LiveBridge, Warning, TEXT("[Crowd] M_CrowdFans is missing (build_crowd_fans.py makes it), the fans wear the same all year"));
	}
	if (!CrowdFlagMeshAsset)
	{
		CrowdFlagMeshAsset = LoadObject<UStaticMesh>(nullptr, TEXT("/Game/Gate3/Meshes/SM_CrowdFlag.SM_CrowdFlag"));
	}
	if (!CrowdFlagBaseMaterial)
	{
		CrowdFlagBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_CrowdFlag.M_Gate3_CrowdFlag"));
	}
	if (!CrowdGiantBannerMeshAsset)
	{
		CrowdGiantBannerMeshAsset = LoadObject<UStaticMesh>(nullptr, TEXT("/Game/Gate3/Meshes/SM_CrowdGiantBanner.SM_CrowdGiantBanner"));
	}
	if (!CrowdGiantBannerBaseMaterial)
	{
		CrowdGiantBannerBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_CrowdGiantBanner.M_Gate3_CrowdGiantBanner"));
	}
	if (!CrowdConfettiMeshAsset)
	{
		CrowdConfettiMeshAsset = LoadObject<UStaticMesh>(nullptr, TEXT("/Game/Gate3/Meshes/SM_CrowdConfetti.SM_CrowdConfetti"));
	}
	if (!CrowdConfettiBaseMaterial)
	{
		CrowdConfettiBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_CrowdConfetti.M_Gate3_CrowdConfetti"));
	}
	if (!CrowdFlareCoreBaseMaterial)
	{
		CrowdFlareCoreBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_CrowdFlareCore.M_Gate3_CrowdFlareCore"));
	}
	if (!CrowdFlareSmokeBaseMaterial)
	{
		CrowdFlareSmokeBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_CrowdFlareSmoke.M_Gate3_CrowdFlareSmoke"));
	}
	if (!LedPerimeterMeshAsset)
	{
		LedPerimeterMeshAsset = LoadObject<UStaticMesh>(nullptr, TEXT("/Game/Gate3/Meshes/SM_LEDPerimeterPanel.SM_LEDPerimeterPanel"));
	}
	if (!LedPerimeterBaseMaterial)
	{
		LedPerimeterBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_LEDPerimeter.M_Gate3_LEDPerimeter"));
	}
	if (!JumbotronBaseMaterial)
	{
		JumbotronBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_Jumbotron.M_Gate3_Jumbotron"));
	}

	EnsureSceneActorsBound();

	auto PrepareBaseMaterial = [](UMaterialInterface* MatIface, bool bSkeletal, bool bInstanced = false)
	{
		if (UMaterial* BaseMat = MatIface ? MatIface->GetMaterial() : nullptr)
		{
			if (bSkeletal)
			{
				BaseMat->CheckMaterialUsage(MATUSAGE_SkeletalMesh);
			}
			if (bInstanced)
			{
				BaseMat->CheckMaterialUsage(MATUSAGE_InstancedStaticMeshes);
			}
#if WITH_EDITOR
			BaseMat->ForceRecompileForRendering(EMaterialShaderPrecompileMode::Default);
#endif
		}
	};
	PrepareBaseMaterial(KitBaseMaterial, true);
	PrepareBaseMaterial(SkinBaseMaterial, true);
	PrepareBaseMaterial(BootsBaseMaterial, true);
	PrepareBaseMaterial(RealFaceSkinBaseMaterial, true);
	PrepareBaseMaterial(RealFaceHairBaseMaterial, true);
	PrepareBaseMaterial(FallbackHairBaseMaterial, false);
	PrepareBaseMaterial(WeatherParticleBaseMaterial, false, true);
	PrepareBaseMaterial(PitchSurfaceMid, false);
	PrepareBaseMaterial(TurfShellsMid, false);
	PrepareBaseMaterial(TurfClumpBaseMaterial, false, true);
	PrepareBaseMaterial(TurfDebrisBaseMaterial, false, true);
	PrepareBaseMaterial(TurfMistBaseMaterial, false, true);
	PrepareBaseMaterial(StadiumPbrMaskedMaterial, false);
	PrepareBaseMaterial(StadiumPbrTwoSidedMaskedMaterial, false);
	PrepareBaseMaterial(CrowdSpectatorBaseMaterial, false, true);
	PrepareBaseMaterial(CrowdFlagBaseMaterial, false, true);
	PrepareBaseMaterial(CrowdGiantBannerBaseMaterial, false, true);
	PrepareBaseMaterial(CrowdConfettiBaseMaterial, false, true);
	PrepareBaseMaterial(CrowdFlareCoreBaseMaterial, false, true);
	PrepareBaseMaterial(CrowdFlareSmokeBaseMaterial, false, true);
	PrepareBaseMaterial(LedPerimeterBaseMaterial, false);
	PrepareBaseMaterial(JumbotronBaseMaterial, false);
	for (UMaterialInstanceDynamic* NetMid : GoalNetMids)
	{
		PrepareBaseMaterial(NetMid, false);
	}
	auto WarmActorTreeMaterials = [&PrepareBaseMaterial](AActor* RootAct)
	{
		if (!IsValid(RootAct))
		{
			return;
		}
		TArray<AActor*> Actors;
		Actors.Add(RootAct);
		RootAct->GetAttachedActors(Actors, false, true);
		TSet<UMaterial*> Seen;
		for (AActor* A : Actors)
		{
			if (!IsValid(A))
			{
				continue;
			}
			TArray<UMeshComponent*> Comps;
			A->GetComponents<UMeshComponent>(Comps);
			for (UMeshComponent* MC : Comps)
			{
				if (!IsValid(MC))
				{
					continue;
				}
				const int32 NumMats = MC->GetNumMaterials();
				for (int32 i = 0; i < NumMats; ++i)
				{
					UMaterialInterface* MI = MC->GetMaterial(i);
					UMaterial* BaseMat = MI ? MI->GetMaterial() : nullptr;
					if (BaseMat && !Seen.Contains(BaseMat))
					{
						Seen.Add(BaseMat);
						PrepareBaseMaterial(BaseMat, false);
					}
				}
			}
		}
	};
	WarmActorTreeMaterials(GoalsRoot);
	WarmActorTreeMaterials(DefaultStadiumRoot);

#if WITH_EDITOR
	FAssetCompilingManager::Get().FinishAllCompilation();
	if (GShaderCompilingManager)
	{
		GShaderCompilingManager->FinishAllCompilation();
	}
	FlushRenderingCommands();
#endif

	if (!PlayerMeshAsset)
	{
		UE_LOG(LogFM27LiveBridge, Error, TEXT("Failed to load PlayerMeshAsset"));
		return false;
	}
	if (!Retargeter.InitializeFromSkeletalMesh(PlayerMeshAsset))
	{
		UE_LOG(LogFM27LiveBridge, Error, TEXT("FFM27Retargeter initialization failed"));
		return false;
	}
	bFemaleRigReady = (FemalePlayerMeshAsset != nullptr) && FemaleRetargeter.InitializeFromSkeletalMesh(FemalePlayerMeshAsset);
	InitializeLiveWearTexture();
	InitializeTurfClumps();
	InitializeTurfDebris();
	InitializeCrowdComponents();
	InitializeReactiveStadiumSystems();
	ApplyBallWinterState();
	ApplyPitchSurfaceAndCondition();
	if (bEnable3DCrowds && !IsValid(CustomStadiumActor) && IsValid(DefaultStadiumRoot))
	{
		RebuildStadiumCrowds(DefaultStadiumRoot);
	}
	if (!IsValid(CustomStadiumActor) && IsValid(DefaultStadiumRoot))
	{
		SyncStadiumAdboardsAndScreens(DefaultStadiumRoot);
	}
	static constexpr int32 MaxPrecipInstances = 4200;
	static constexpr int32 MaxSprayInstances = 280;
	if (!WeatherPrecipISM && WeatherParticleMeshAsset)
	{
		auto SetupWeatherISM = [this](const TCHAR* CompName, int32 InstanceCap, TObjectPtr<UMaterialInstanceDynamic>& OutMid) -> UInstancedStaticMeshComponent*
		{
			UInstancedStaticMeshComponent* ISM = NewObject<UInstancedStaticMeshComponent>(this, CompName);
			ISM->SetupAttachment(GetRootComponent());
			ISM->SetAbsolute(true, true, true);
			ISM->SetStaticMesh(WeatherParticleMeshAsset);
			ISM->SetCastShadow(false);
			ISM->SetCollisionEnabled(ECollisionEnabled::NoCollision);
			ISM->bReceivesDecals = false;
			ISM->bUseAttachParentBound = false;
			ISM->SetBoundsScale(80.0f);
			ISM->SetVisibility(false, false);
			if (WeatherParticleBaseMaterial)
			{
				OutMid = UMaterialInstanceDynamic::Create(WeatherParticleBaseMaterial, this);
				if (OutMid)
				{
					ISM->SetMaterial(0, OutMid);
				}
			}
			ISM->RegisterComponent();
			TArray<FTransform> InitXforms;
			InitXforms.Init(FTransform(FQuat::Identity, FVector::ZeroVector, FVector::ZeroVector), InstanceCap);
			ISM->AddInstances(InitXforms, false, true);
			return ISM;
		};
		WeatherPrecipISM = SetupWeatherISM(TEXT("WeatherPrecipISM"), MaxPrecipInstances, WeatherPrecipMid);
		WeatherSprayISM = SetupWeatherISM(TEXT("WeatherSprayISM"), MaxSprayInstances, WeatherSprayMid);
		PrecipTransforms.Init(FTransform(FQuat::Identity, FVector::ZeroVector, FVector::ZeroVector), MaxPrecipInstances);
		SprayTransforms.Init(FTransform(FQuat::Identity, FVector::ZeroVector, FVector::ZeroVector), MaxSprayInstances);
	}
	LoadKitsConfig();

	// Detect 3-slot human mesh ("Skin", "KitCloth", "Boots") vs 2-slot Manny fallback.
	PlayerSkinSlotIdx = -1;
	PlayerKitSlotIdx = 1;
	PlayerBootsSlotIdx = -1;
	const TArray<FSkeletalMaterial>& MeshMats = PlayerMeshAsset->GetMaterials();
	bUsingThreeSlotHumanMesh = (MeshMats.Num() >= 3);
	if (bUsingThreeSlotHumanMesh)
	{
		for (int32 SlotIdx = 0; SlotIdx < MeshMats.Num(); ++SlotIdx)
		{
			const FString SlotStr = MeshMats[SlotIdx].MaterialSlotName.ToString();
			if (SlotStr.Contains(TEXT("Skin"), ESearchCase::IgnoreCase))
			{
				PlayerSkinSlotIdx = SlotIdx;
			}
			else if (SlotStr.Contains(TEXT("Kit"), ESearchCase::IgnoreCase))
			{
				PlayerKitSlotIdx = SlotIdx;
			}
			else if (SlotStr.Contains(TEXT("Boot"), ESearchCase::IgnoreCase))
			{
				PlayerBootsSlotIdx = SlotIdx;
			}
		}
		if (PlayerSkinSlotIdx < 0) { PlayerSkinSlotIdx = 0; }
		if (PlayerBootsSlotIdx < 0) { PlayerBootsSlotIdx = 2; }
	}

	if (EntityActors.Num() != static_cast<int32>(FM27_MAX_ENTITIES))
	{
		DestroySpawnedPlayers();
	}

	EntitySkinMats.SetNum(FM27_MAX_ENTITIES);
	EntityHairMats.SetNum(FM27_MAX_ENTITIES);
	EntityNeckMats.SetNum(FM27_MAX_ENTITIES);
	for (uint32 i = 0; i < FM27_MAX_ENTITIES; ++i)
	{
		EntitySkinMats[i] = SkinBaseMaterial ? UMaterialInstanceDynamic::Create(SkinBaseMaterial, this) : nullptr;
		if (EntitySkinMats[i])
		{
			EntitySkinMats[i]->SetVectorParameterValue(TEXT("SkinColor"), FLinearColor(0.54f, 0.32f, 0.23f, 1.0f));
			EntitySkinMats[i]->SetScalarParameterValue(TEXT("Roughness"), 0.56f);
		}
		EntityHairMats[i] = FallbackHairBaseMaterial ? UMaterialInstanceDynamic::Create(FallbackHairBaseMaterial, this) : nullptr;
		if (EntityHairMats[i])
		{
			EntityHairMats[i]->SetVectorParameterValue(TEXT("HairColor"), FLinearColor(0.055f, 0.038f, 0.025f, 1.0f));
		}
	}
	PlayerBootsMid = BootsBaseMaterial ? UMaterialInstanceDynamic::Create(BootsBaseMaterial, this) : nullptr;
	if (PlayerBootsMid)
	{
		PlayerBootsMid->SetVectorParameterValue(TEXT("BootColor"), FLinearColor(0.035f, 0.035f, 0.045f, 1.0f));
		PlayerBootsMid->SetScalarParameterValue(TEXT("Roughness"), 0.36f);
	}

	// Create 5 dynamic material pairs (HomeOut, HomeGK, AwayOut, AwayGK, Official).
	KitShortsMats.SetNum(5);
	KitShirtMats.SetNum(5);
	ShortsInsideShown = -1;      // new kits, see ChooseKitSides
	if (KitBaseMaterial)
	{
		const FLinearColor Defaults[5][2] = {
			{ FLinearColor(0.05f, 0.12f, 0.45f, 1.0f), FLinearColor(0.10f, 0.25f, 0.75f, 1.0f) },
			{ FLinearColor(0.05f, 0.30f, 0.10f, 1.0f), FLinearColor(0.10f, 0.55f, 0.18f, 1.0f) },
			{ FLinearColor(0.55f, 0.08f, 0.08f, 1.0f), FLinearColor(0.75f, 0.15f, 0.15f, 1.0f) },
			{ FLinearColor(0.55f, 0.45f, 0.05f, 1.0f), FLinearColor(0.75f, 0.65f, 0.10f, 1.0f) },
			{ FLinearColor(0.04f, 0.04f, 0.05f, 1.0f), FLinearColor(0.14f, 0.14f, 0.16f, 1.0f) },
		};
		for (int32 k = 0; k < 5; ++k)
		{
			KitShortsMats[k] = UMaterialInstanceDynamic::Create(KitBaseMaterial, this);
			KitShirtMats[k]  = UMaterialInstanceDynamic::Create(KitBaseMaterial, this);
			if (KitShortsMats[k])
			{
				KitShortsMats[k]->SetVectorParameterValue(TEXT("BaseColor"), Defaults[k][0]);
				KitShortsMats[k]->SetScalarParameterValue(TEXT("Roughness"), 0.74f);
				KitShortsMats[k]->SetScalarParameterValue(TEXT("UseKitTexture"), 0.0f);
			}
			if (KitShirtMats[k])
			{
				KitShirtMats[k]->SetVectorParameterValue(TEXT("BaseColor"), Defaults[k][1]);
				KitShirtMats[k]->SetScalarParameterValue(TEXT("Roughness"), 0.72f);
				KitShirtMats[k]->SetScalarParameterValue(TEXT("UseKitTexture"), 0.0f);
			}
		}
	}

	UpdateKitPrint();
	UE_LOG(LogFM27LiveBridge, Log, TEXT("Kit material %s, body %s"), *GetNameSafe(KitBaseMaterial), PlayerMeshAsset ? *PlayerMeshAsset->GetOutermost()->GetName() : TEXT("none"));
	MaleHeadAnchorTransform = ComputeHeadAnchorTransform(PlayerMeshAsset, TEXT("head"));
	FemaleHeadAnchorTransform = bFemaleRigReady ? ComputeHeadAnchorTransform(FemalePlayerMeshAsset, TEXT("head")) : MaleHeadAnchorTransform;
	auto BuildRefCS = [](const USkeletalMesh* SkMesh, TArray<FTransform>& OutCS)
	{
		OutCS.Reset();
		if (!SkMesh)
		{
			return;
		}
		const FReferenceSkeleton& RefSkel = SkMesh->GetRefSkeleton();
		const int32 NumBones = RefSkel.GetNum();
		const TArray<FTransform>& RefPose = RefSkel.GetRefBonePose();
		OutCS.SetNum(NumBones);
		for (int32 b = 0; b < NumBones; ++b)
		{
			const int32 ParentIdx = RefSkel.GetParentIndex(b);
			OutCS[b] = (ParentIdx >= 0) ? (RefPose[b] * OutCS[ParentIdx]) : RefPose[b];
		}
	};
	BuildRefCS(PlayerMeshAsset, MaleRefCS);
	if (bFemaleRigReady)
	{
		BuildRefCS(FemalePlayerMeshAsset, FemaleRefCS);
	}
	else
	{
		FemaleRefCS = MaleRefCS;
	}
	const bool bShowFallbackHead = bUsingThreeSlotHumanMesh && (FallbackHeadMeshAsset != nullptr);
	UStaticMesh* DefaultHairMesh = (bUsingThreeSlotHumanMesh && FallbackHairMeshes.IsValidIndex(0)) ? FallbackHairMeshes[0].Get() : nullptr;

	if (EntityActors.Num() != static_cast<int32>(FM27_MAX_ENTITIES))
	{
		EntityActors.Reserve(FM27_MAX_ENTITIES);
		EntityPoseComps.Reserve(FM27_MAX_ENTITIES);
		EntityHeadAnchors.Reserve(FM27_MAX_ENTITIES);
		EntityFallbackHeadComps.Reserve(FM27_MAX_ENTITIES);
		EntityFallbackHairComps.Reserve(FM27_MAX_ENTITIES);
		EntityRealFaceComps.Reserve(FM27_MAX_ENTITIES);

		FActorSpawnParameters SpawnParams;
		SpawnParams.ObjectFlags |= RF_Transient;
		SpawnParams.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
		UMaterialInterface* ContactAOMat = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_ContactAO.M_Gate3_ContactAO"));
		UStaticMesh* ContactPlaneMesh = LoadObject<UStaticMesh>(nullptr, TEXT("/Engine/BasicShapes/Plane.Plane"));

		for (uint32 i = 0; i < FM27_MAX_ENTITIES; ++i)
		{
			AActor* Act = World->SpawnActor<AActor>(AActor::StaticClass(), FVector::ZeroVector, FRotator::ZeroRotator, SpawnParams);
#if WITH_EDITOR
			Act->SetActorLabel(FString::Printf(TEXT("FM27_Entity_%02u"), i));
#endif
			USceneComponent* RootComp = NewObject<USceneComponent>(Act, TEXT("RootScene"));
			Act->SetRootComponent(RootComp);
			RootComp->RegisterComponent();

			UFM27PoseableMeshComponent* PoseComp = NewObject<UFM27PoseableMeshComponent>(Act, TEXT("LivePoseMesh"));
			PoseComp->SetupAttachment(RootComp);
			PoseComp->SetSkinnedAssetAndUpdate(PlayerMeshAsset, true);
			PoseComp->SetForcedLOD(1);	// ChoosePlayerLods picks it, never the engine
			PoseComp->SetRelativeRotation(FRotator(0.0, -90.0, 0.0));
			PoseComp->SetCastShadow(true);
			PoseComp->SetReceivesDecals(false);
			PoseComp->SetCollisionEnabled(ECollisionEnabled::NoCollision);
			PoseComp->PrimaryComponentTick.bCanEverTick = false;
			ApplyPlayerMaterials(static_cast<int32>(i), PoseComp, 0);
			PoseComp->RegisterComponent();

			USceneComponent* HeadAnchor = NewObject<USceneComponent>(Act, TEXT("HeadAnchor"));
			HeadAnchor->SetupAttachment(PoseComp, TEXT("head"));
			HeadAnchor->SetRelativeTransform(MaleHeadAnchorTransform);
			HeadAnchor->RegisterComponent();

			UStaticMeshComponent* FallbackHeadComp = NewObject<UStaticMeshComponent>(Act, TEXT("FallbackHead"));
			FallbackHeadComp->SetupAttachment(HeadAnchor);
			FallbackHeadComp->SetRelativeLocation(FVector(0.0, -5.0, FallbackHeadOffsetZCm));
			if (FallbackHeadMeshAsset)
			{
				FallbackHeadComp->SetStaticMesh(FallbackHeadMeshAsset);
			}
			FallbackHeadComp->SetCastShadow(true);
			FallbackHeadComp->SetReceivesDecals(false);
			FallbackHeadComp->SetCollisionEnabled(ECollisionEnabled::NoCollision);
			// PoseComp already has its body mesh assigned at this point (SetSkinnedAssetAndUpdate above).
			FallbackHeadComp->SetVisibility(bShowFallbackHead && !BodyHasHeadSlot(PoseComp), false);
			if (EntitySkinMats.IsValidIndex(i) && EntitySkinMats[i])
			{
				FallbackHeadComp->SetMaterial(0, EntitySkinMats[i]);
			}
			FallbackHeadComp->RegisterComponent();

			UStaticMeshComponent* FallbackHairComp = NewObject<UStaticMeshComponent>(Act, TEXT("FallbackHair"));
			FallbackHairComp->SetupAttachment(HeadAnchor);
			if (BodyHasHeadSlot(PoseComp))
			{
				FVector HairLoc;
				FVector HairScale;
				GetBodyHeadHairTransform(false, 2, HairLoc, HairScale);
				FallbackHairComp->SetRelativeLocation(HairLoc);
				FallbackHairComp->SetRelativeScale3D(HairScale);
			}
			else
			{
				FallbackHairComp->SetRelativeLocation(FVector(0.0, -5.0, FallbackHeadOffsetZCm));
				FallbackHairComp->SetRelativeScale3D(FVector::OneVector);
			}
			if (DefaultHairMesh)
			{
				FallbackHairComp->SetStaticMesh(DefaultHairMesh);
			}
			FallbackHairComp->SetCastShadow(true);
			FallbackHairComp->SetReceivesDecals(false);
			FallbackHairComp->SetCollisionEnabled(ECollisionEnabled::NoCollision);
			FallbackHairComp->SetVisibility(DefaultHairMesh != nullptr && (BodyHasHeadSlot(PoseComp) || bShowFallbackHead), false);
			if (EntityHairMats.IsValidIndex(i) && EntityHairMats[i])
			{
				FallbackHairComp->SetMaterial(0, EntityHairMats[i]);
			}
			FallbackHairComp->RegisterComponent();

			// Skinned RealFaces head: follows the body's bones through the leader pose, so it sits at
			// identity under the body component (its vertices are bound in the body's component space).
			UFM27FaceMeshComponent* RealFaceComp = NewObject<UFM27FaceMeshComponent>(Act, TEXT("RealFaceHead"));
			RealFaceComp->SetupAttachment(PoseComp);
			RealFaceComp->SetRelativeTransform(FTransform::Identity);
			RealFaceComp->PrimaryComponentTick.AddPrerequisite(this, PrimaryActorTick);
			RealFaceComp->SetCastShadow(true);
			RealFaceComp->SetReceivesDecals(false);
			RealFaceComp->bCastDynamicShadow = true;
			RealFaceComp->SetCollisionEnabled(ECollisionEnabled::NoCollision);
			RealFaceComp->SetVisibility(false, false);
			RealFaceComp->RegisterComponent();

			// RealFace eyeballs: placed by UpdateRealFaceEyes, hidden until a RealFace with a side file is mounted.
			UStaticMeshComponent* RealFaceEye0 = NewObject<UStaticMeshComponent>(Act, TEXT("RealFaceEye0"));
			RealFaceEye0->SetupAttachment(PoseComp, TEXT("head"));
			RealFaceEye0->SetCastShadow(false);
			RealFaceEye0->SetCollisionEnabled(ECollisionEnabled::NoCollision);
			RealFaceEye0->SetVisibility(false, false);
			RealFaceEye0->RegisterComponent();
			UStaticMeshComponent* RealFaceEye1 = NewObject<UStaticMeshComponent>(Act, TEXT("RealFaceEye1"));
			RealFaceEye1->SetupAttachment(PoseComp, TEXT("head"));
			RealFaceEye1->SetCastShadow(false);
			RealFaceEye1->SetCollisionEnabled(ECollisionEnabled::NoCollision);
			RealFaceEye1->SetVisibility(false, false);
			RealFaceEye1->RegisterComponent();

			if (ContactAOMat && ContactPlaneMesh)
			{
				UStaticMeshComponent* ContactAO = NewObject<UStaticMeshComponent>(Act, TEXT("ContactAO"));
				ContactAO->SetupAttachment(RootComp);
				ContactAO->SetStaticMesh(ContactPlaneMesh);
				ContactAO->SetRelativeLocation(FVector(0.0, 0.0, 2.6));
				ContactAO->SetRelativeScale3D(FVector(0.95, 0.95, 1.0));
				ContactAO->SetCastShadow(false);
				ContactAO->bCastDynamicShadow = false;
				ContactAO->SetReceivesDecals(false);
				ContactAO->SetCollisionEnabled(ECollisionEnabled::NoCollision);
				ContactAO->SetMaterial(0, ContactAOMat);
				ContactAO->RegisterComponent();
			}

			Act->SetActorHiddenInGame(true);
			EntityActors.Add(Act);
			EntityPoseComps.Add(PoseComp);
			EntityHeadAnchors.Add(HeadAnchor);
			EntityFallbackHeadComps.Add(FallbackHeadComp);
			EntityFallbackHairComps.Add(FallbackHairComp);
			EntityRealFaceComps.Add(RealFaceComp);
			EntityRealFaceEye0Comps.Add(RealFaceEye0);
			EntityRealFaceEye1Comps.Add(RealFaceEye1);
			EntityPoseStates[i].Reset();
			EntityLastUniqueIds[i] = -1;
			EntityLastKitPair[i] = -1;
			EntityIsFemale[i] = false;
			EntityBodyType[i] = 2;
			EntityMountedRealFaceId[i] = -1;
			EntityNeckBandShown[i] = -1;
			UpdateBodyHeadSections(static_cast<int32>(i));
		}
	}
	else
	{
		for (int32 i = 0; i < EntityPoseComps.Num(); ++i)
		{
			EntityLastUniqueIds[i] = -1;
			EntityLastKitPair[i] = -1;
			EntityIsFemale[i] = false;
			EntityBodyType[i] = 2;
			EntityMountedRealFaceId[i] = -1;
			EntityNeckBandShown[i] = -1;
			const bool bIsFem = EntityIsFemale[i] && bFemaleRigReady;
			if (EntityPoseComps[i])
			{
				const int32 BtIdx = FMath::Clamp(EntityBodyType[i], 0, 4);
				USkeletalMesh* InitMesh = bIsFem
					? (FemaleBodyTypeMeshes.IsValidIndex(BtIdx) && FemaleBodyTypeMeshes[BtIdx] ? FemaleBodyTypeMeshes[BtIdx].Get() : FemalePlayerMeshAsset.Get())
					: (MaleBodyTypeMeshes.IsValidIndex(BtIdx) && MaleBodyTypeMeshes[BtIdx] ? MaleBodyTypeMeshes[BtIdx].Get() : PlayerMeshAsset.Get());
				EntityPoseComps[i]->SetSkinnedAssetAndUpdate(InitMesh, true);
				ApplyPlayerMaterials(i, EntityPoseComps[i], FMath::Max(0, EntityLastKitPair[i]));
			}
			if (EntityHeadAnchors.IsValidIndex(i) && EntityHeadAnchors[i])
			{
				EntityHeadAnchors[i]->SetRelativeTransform(bIsFem ? FemaleHeadAnchorTransform : MaleHeadAnchorTransform);
			}
			if (EntityFallbackHeadComps.IsValidIndex(i) && EntityFallbackHeadComps[i])
			{
				EntityFallbackHeadComps[i]->SetRelativeLocation(FVector(0.0, -5.0, FallbackHeadOffsetZCm));
				if (FallbackHeadMeshAsset)
				{
					EntityFallbackHeadComps[i]->SetStaticMesh(FallbackHeadMeshAsset);
				}
				if (EntitySkinMats.IsValidIndex(i) && EntitySkinMats[i])
				{
					EntityFallbackHeadComps[i]->SetMaterial(0, EntitySkinMats[i]);
				}
				EntityFallbackHeadComps[i]->SetVisibility(bShowFallbackHead && EntityMountedRealFaceId[i] <= 0 && !BodyHasHeadSlot(EntityPoseComps[i]), false);
			}
			if (EntityFallbackHairComps.IsValidIndex(i) && EntityFallbackHairComps[i])
			{
				if (EntityPoseComps[i] && BodyHasHeadSlot(EntityPoseComps[i]))
				{
					FVector HairLoc;
					FVector HairScale;
					GetBodyHeadHairTransform(bIsFem, EntityBodyType[i], HairLoc, HairScale);
					EntityFallbackHairComps[i]->SetRelativeLocation(HairLoc);
					EntityFallbackHairComps[i]->SetRelativeScale3D(HairScale);
				}
				else
				{
					EntityFallbackHairComps[i]->SetRelativeLocation(FVector(0.0, -5.0, FallbackHeadOffsetZCm));
					EntityFallbackHairComps[i]->SetRelativeScale3D(FVector::OneVector);
				}
				if (DefaultHairMesh && EntityFallbackHairComps[i]->GetStaticMesh() == nullptr)
				{
					EntityFallbackHairComps[i]->SetStaticMesh(DefaultHairMesh);
				}
				if (EntityHairMats.IsValidIndex(i) && EntityHairMats[i])
				{
					EntityFallbackHairComps[i]->SetMaterial(0, EntityHairMats[i]);
				}
				EntityFallbackHairComps[i]->SetVisibility(
					DefaultHairMesh != nullptr && ((EntityPoseComps[i] && BodyHasHeadSlot(EntityPoseComps[i])) || bShowFallbackHead),
					false);
			}
			if (EntityRealFaceComps.IsValidIndex(i) && EntityRealFaceComps[i])
			{
				EntityRealFaceComps[i]->SetVisibility(false, false);
			}
		}
	}

	ApplyLightingAndWeather(
		CachedTimeOfDay,
		CachedWetness,
		CachedPitchPattern,
		CachedFogDensity,
		CachedWindStrength,
		CachedPrecipType,
		CachedPrecipIntensity);

#if WITH_EDITOR
	if (!World->IsGameWorld())
	{
		FAssetCompilingManager::Get().FinishAllCompilation();
		if (GShaderCompilingManager)
		{
			GShaderCompilingManager->FinishAllCompilation();
		}
		World->SendAllEndOfFrameUpdates();
		FlushRenderingCommands();
	}
#endif

	bRigInitialized = true;
	ReseedEffectRngs(0);
	RefreshHudStatusString(nullptr);
	return true;
}

void AFM27LiveBridgeActor::HideAllEntities()
{
	ForgetReplay();
	if (bHasLastSlot)
	{
		ResetGoalNets();
		ResetCornerFlags();
	}
	for (int32 i = 0; i < EntityActors.Num(); ++i)
	{
		if (IsValid(EntityActors[i]))
		{
			EntityActors[i]->SetActorHiddenInGame(true);
		}
		if (EntityPoseStates.IsValidIndex(i))
		{
			EntityPoseStates[i].Reset();
		}
		if (EntityInterpCurr.IsValidIndex(i) && EntityInterpPrev.IsValidIndex(i))
		{
			EntityInterpCurr[i].bValid = false;
			EntityInterpPrev[i].bValid = false;
		}
		bInterpBallHasPrev = false;
		bInterpBallHasCurr = false;
		DeferredBallEvents.Reset();
		if (EntityRealFaceComps.IsValidIndex(i) && EntityRealFaceComps[i])
		{
			EntityRealFaceComps[i]->SetVisibility(false, false);
		}
		if (EntityFallbackHairComps.IsValidIndex(i) && EntityFallbackHairComps[i])
		{
			EntityFallbackHairComps[i]->SetVisibility(false, false);
		}
		if (EntityBeardComps.IsValidIndex(i) && EntityBeardComps[i])
		{
			EntityBeardComps[i]->SetVisibility(false, false);
		}
		EntityLastUniqueIds[i] = -1;
		EntityLastKitPair[i] = -1;
		EntityMountedRealFaceId[i] = -1;
		EntityNeckBandShown[i] = -1;
		EntityIsGoalkeeper[i] = false;
		bHasEntityPrevPos[i] = false;
		EntityVelCmPerSec[i] = FVector::ZeroVector;
		EntityLowerStain[i] = 0.0f;
		EntityUpperStain[i] = 0.0f;
		EntityExertion[i] = 0.0f;
		EntityStainSide[i] = 0.0f;
		EntityLastSlideStainSec[i] = -10.0;
		EntityNextBreathSec[i] = 0.20f + static_cast<float>(i % 7) * 0.22f;
		UpdateRealFaceEyes(i, false);
	}
	BreathParticles.Reset();
	ForgetBreath();
	ForgetWaterSpray();
	if (IsValid(BreathVaporISM) && bBreathHadInstances)
	{
		BreathVaporISM->ClearInstances();
		bBreathHadInstances = false;
	}
	if (BallActor)
	{
		BallActor->SetActorHiddenInGame(true);
	}
	bHasPrevBallPos = false;
	bHasLastFrameMatchTime = false;
	bLastFrameIsReplay = false;
	bHasLastAppliedFrameSeq = false;
	LastAppliedFrameSeq = 0;
	VisibleEntityCount = 0;
}

void AFM27LiveBridgeActor::ApplyFreeCameraInput(
	float ForwardAxis,
	float RightAxis,
	float UpAxis,
	float YawDeltaDeg,
	float PitchDeltaDeg,
	float ZoomDeltaMm,
	bool bFastBoost,
	float DeltaTime)
{
	if (CameraMode != 2)
	{
		return;
	}
	FreeCamRot.Yaw = FRotator::NormalizeAxis(FreeCamRot.Yaw + YawDeltaDeg);
	FreeCamRot.Pitch = FMath::Clamp(FreeCamRot.Pitch + PitchDeltaDeg, -85.0, 85.0);
	FreeCamRot.Roll = 0.0;
	FreeCamFocalMm = FMath::Clamp(FreeCamFocalMm + ZoomDeltaMm, 12.0f, 150.0f);

	const float SpeedCmPerSec = bFastBoost ? 3800.0f : 1600.0f;
	const FRotationMatrix RotMat(FreeCamRot);
	const FVector FwdDir = RotMat.GetScaledAxis(EAxis::X);
	const FVector RightDir = RotMat.GetScaledAxis(EAxis::Y);
	const FVector MoveDelta = (FwdDir * ForwardAxis + RightDir * RightAxis + FVector::UpVector * UpAxis) * (SpeedCmPerSec * FMath::Clamp(DeltaTime, 0.001f, 0.1f));
	FreeCamLoc += MoveDelta;
	FreeCamLoc.Z = FMath::Clamp(FreeCamLoc.Z, 40.0, 12000.0);

	if (IsValid(BroadcastCamera))
	{
		BroadcastCamera->SetActorLocationAndRotation(FreeCamLoc, FreeCamRot, false);
		LastPrecipCamFwd = FreeCamRot.Vector().GetSafeNormal();
		UpdateWeatherParticles(DeltaTime, FreeCamLoc);
		if (UCineCameraComponent* CamComp = BroadcastCamera->GetCineCameraComponent())
		{
			CamComp->bConstrainAspectRatio = false;
			CamComp->SetCurrentFocalLength(FreeCamFocalMm);
		}
	}
	UpdateTurfClumpGrid(GetTurfClumpFocusPos(), false);
}

void AFM27LiveBridgeActor::ApplyFrame(const FFM27FrameSlot& Slot, const FFM27MatchMetaBlock& Meta, float DeltaTime)
{
	if (Meta.MatchGeneration > 0u && Meta.MatchGeneration != LastWearMatchGeneration)
	{
		if (LastWearMatchGeneration > 0u)
		{
			ResetMatchWear();
			ClearTurfDebris();
			ResetGoalNets();
			ResetCornerFlags();
			ForgetReplay();
		}
		LastWearMatchGeneration = Meta.MatchGeneration;
		ReseedEffectRngs(static_cast<int32>(Meta.MatchGeneration));
	}
	const int32 EffectiveSurface = GetEffectivePitchSurfaceType();
	const float NewClockMinutes = static_cast<float>(Slot.ClockMinutes) + static_cast<float>(Slot.ClockSeconds) / 60.0f;
	UpdateMinutesPlayed(Slot, Meta, NewClockMinutes);
	UpdateMudClock(NewClockMinutes, (Slot.FrameFlags & EFM27FrameFlags::IsReplay) != 0u);
	UpdateTurfWear(Meta);
	const double FrameNowSec = FPlatformTime::Seconds();
	const bool bDuplicateFrameSeq = bHasLastAppliedFrameSeq && (Slot.FrameSeq == LastAppliedFrameSeq);
	const bool bCurrentIsReplay = (Slot.FrameFlags & EFM27FrameFlags::IsReplay) != 0u;
	UpdateMatchScore(Slot.HomeGoals, Slot.AwayGoals, Slot.ClockMinutes, Slot.ClockSeconds, Slot.InjuryTime,
		Meta.HomeTeamId, Meta.AwayTeamId, static_cast<int64>(Meta.MatchGeneration), bCurrentIsReplay);
	WatchMatchPeriod(Slot, static_cast<int64>(Meta.MatchGeneration), bCurrentIsReplay);
	const float MatchDt = bHasLastFrameMatchTime ? (Slot.MatchTime - LastFrameMatchTime) : 0.0f;
	const bool bGlobalTimeCut = !bDuplicateFrameSeq && bHasLastFrameMatchTime && (
		(MatchDt < -0.05f)
		|| (MatchDt > 0.60f)
		|| (bCurrentIsReplay != bLastFrameIsReplay));
	const float PoseDt = (!bGlobalTimeCut && !bDuplicateFrameSeq && bHasLastFrameMatchTime && MatchDt > 0.002f && MatchDt < 0.25f)
		? MatchDt
		: FMath::Clamp(DeltaTime, 0.004f, 0.25f);
	if (bGlobalTimeCut)
	{
		bHasPrevBallPos = false;
		if (CVarFM27BallFxMatchTime.GetValueOnGameThread() != 0)
		{
			BallVelCmPerSec = FVector::ZeroVector;
			LastBallVelZ = 0.0;
		}
		ResetGoalNets();
		ResetCornerFlags();
	}
	if (!bDuplicateFrameSeq)
	{
		NetPrevMatchTime = (bGlobalTimeCut || !bHasLastFrameMatchTime) ? Slot.MatchTime : LastFrameMatchTime;
		NetCurrMatchTime = Slot.MatchTime;
		LastFrameMatchTime = Slot.MatchTime;
		bLastFrameIsReplay = bCurrentIsReplay;
		bHasLastFrameMatchTime = true;
		InterpFromFrameSeq = bHasLastAppliedFrameSeq ? LastAppliedFrameSeq : 0;
		LastAppliedFrameSeq = Slot.FrameSeq;
		bHasLastAppliedFrameSeq = true;

		// Render-rate interpolation timing: data-frame interval from the writer timestamps (fallback: EMA of arrival deltas)
		static constexpr double InterpMinIntervalSec = 1.0 / 120.0;
		static constexpr double InterpMaxIntervalSec = 0.25;
		if (bHasInterpArrival)
		{
			const double ArrivalDelta = FMath::Clamp(FrameNowSec - InterpLastFrameStartSec, InterpMinIntervalSec, InterpMaxIntervalSec);
			InterpArrivalEmaSec = FMath::Lerp(InterpArrivalEmaSec, ArrivalDelta, 0.2);
		}
		double NewIntervalSec = InterpArrivalEmaSec;
		if (bHasInterpPrevTimestamp)
		{
			const double TimestampDeltaSec = static_cast<double>(Slot.TimestampUs - InterpPrevTimestampUs) * 1.0e-6;
			if (TimestampDeltaSec > 0.0)
			{
				NewIntervalSec = TimestampDeltaSec;
			}
		}
		InterpFrameIntervalSec = FMath::Clamp(NewIntervalSec, InterpMinIntervalSec, InterpMaxIntervalSec);
		InterpPrevTimestampUs = Slot.TimestampUs;
		bHasInterpPrevTimestamp = true;
		InterpLastFrameStartSec = FrameNowSec;
		// InterpCurrFrameArrivalSec / bHasInterpArrival are stamped at the end of ApplyFrame, after the per-entity work
		StoreCameraFrame(Slot, bGlobalTimeCut);
	}
	// When the picture reaches this frame
	const double FrameDrawnAtSec = Reader.IsEvenMotion() ? Reader.GetPacer().DrawnAtSec(Slot.FrameSeq, FrameNowSec) : FrameNowSec + InterpFrameIntervalSec;

	int32 WearDirtyMinY = LiveWearHeight;
	int32 WearDirtyMaxY = -1;

	if ((Slot.FrameFlags & EFM27FrameFlags::BallValid) != 0u)
	{
		LatestBallPosCm = FFM27Retargeter::UnityPosToUE5Cm(Slot.Ball.Pos);
		LatestBallPosCm.Z = FMath::Max(11.0, LatestBallPosCm.Z + static_cast<double>(BallZOffsetCm));
		if (bHasPrevBallPos)
		{
			const bool bInsideGoalFrame = FMath::Abs(LatestBallPosCm.X) >= 5235.0
				&& FMath::Abs(LatestBallPosCm.X) <= 5490.0
				&& FMath::Abs(LatestBallPosCm.Y) <= 385.0
				&& LatestBallPosCm.Z <= 255.0;
			const FVector DeltaBall = LatestBallPosCm - PrevBallPosCm;
			// The way between two match frames belongs to match time. Divided by the time of a drawn picture the ball was too fast above
			// 60 pictures a second, too slow below. Without a new match frame the last speed stays.
			const bool bBallByMatchTime = CVarFM27BallFxMatchTime.GetValueOnGameThread() != 0;
			const bool bNewBallSpeed = !bBallByMatchTime || !bDuplicateFrameSeq;
			// A bounce between two match frames mixes falling and rising into one middle speed: the fall and the lowest place are taken
			// from the last two frames, otherwise every second bounce was missed (LastBallVelZ is then the speed of the frame before last).
			const double SpeedBeforeZ = BallVelCmPerSec.Z;
			const double BallFallZ = bBallByMatchTime ? FMath::Min(SpeedBeforeZ, LastBallVelZ) : LastBallVelZ;
			const double BallLowestZ = bBallByMatchTime ? FMath::Min(LatestBallPosCm.Z, PrevBallPosCm.Z) : LatestBallPosCm.Z;
			bool bBallJustBounced = false;
			if (bNewBallSpeed)
			{
				const float BallDt = !bBallByMatchTime ? DeltaTime : (!bDuplicateFrameSeq && MatchDt > 0.002f ? MatchDt : PoseDt);
				BallVelCmPerSec = DeltaBall / FMath::Max(static_cast<double>(BallDt), 0.004);
			}
			if (bInsideGoalFrame && !AreGoalNetsMoving() && (DeltaBall.SizeSquared() > 25.0 && (FrameNowSec - NetImpactTimeSec) > 0.25))
			{
				FVector PushDir = DeltaBall.GetSafeNormal();
				if (PushDir.IsNearlyZero())
				{
					PushDir = FVector((LatestBallPosCm.X < 0.0) ? -1.0 : 1.0, 0.0, 0.0);
				}
				bool bNetAlreadyPending = false;
				for (const FFM27DeferredBallEvent& Pending : DeferredBallEvents)
				{
					bNetAlreadyPending = bNetAlreadyPending || (Pending.ContactId == 0);
				}
				if (ShouldDeferBallEvents())
				{
					if (!bNetAlreadyPending)
					{
						FFM27DeferredBallEvent& Ev = DeferredBallEvents.AddDefaulted_GetRef();
						Ev.FireAtSec = FrameDrawnAtSec;
						Ev.ContactId = 0;
						Ev.PosCm = LatestBallPosCm;
						Ev.Vec = PushDir;
					}
				}
				else
				{
					TriggerGoalNetImpactForTest(LatestBallPosCm, PushDir);
				}
			}
			// Reactive ball-ground bounce impact burst (splash/clods/rubber crumb/dust depending on surface & rain)
			if (bNewBallSpeed && bEnableTurfDebris
				&& BallFallZ < -180.0
				&& BallLowestZ < 22.0
				&& BallVelCmPerSec.Z > -40.0
				&& (FrameNowSec - LastBallImpactDebrisSec) > 0.30)
			{
				LastBallImpactDebrisSec = FrameNowSec;
				const FVector ImpactPos(LatestBallPosCm.X, LatestBallPosCm.Y, 2.0);
				const FVector HorizDir(BallVelCmPerSec.X, BallVelCmPerSec.Y, 0.0);
				const float ImpactPower = FMath::Clamp(static_cast<float>(-BallFallZ) / 600.0f, 0.55f, 1.35f);
				const int32 BallBurstCount = FMath::Clamp(FMath::RoundToInt(10.0f * ImpactPower), 6, 18);
				EmitReactiveDebrisBurst(ImpactPos, HorizDir.GetSafeNormal(), 0, BallBurstCount, ImpactPower, false, false, nullptr, nullptr, true);
				UE_LOG(LogFM27LiveBridge, Verbose, TEXT("[Ball] bounce at (%.0f, %.0f) cm, falling %.0f cm/s, match %.2f s"), ImpactPos.X, ImpactPos.Y, -BallFallZ, Slot.MatchTime);
				bBallJustBounced = true;
			}
			// Kinematic fallback for Phase 3B BallContact pitch-furniture physics (v2 replays before v3 GetBallContacts)
			const float BallSpd = static_cast<float>(BallVelCmPerSec.Size());
			if (bNewBallSpeed && BallSpd > 380.0f && (FrameNowSec - LastAutoContactSec) > 0.35)
			{
				const double AbsX = FMath::Abs(LatestBallPosCm.X);
				const double AbsY = FMath::Abs(LatestBallPosCm.Y);
				// Crossbar / Post impact check
				if (!AreGoalNetsMoving() && FMath::Abs(AbsX - 5250.0) < 30.0 && AbsY <= 385.0 && FMath::Abs(LatestBallPosCm.Z - 244.0) < 30.0)
				{
					LastAutoContactSec = FrameNowSec;
					if (ShouldDeferBallEvents())
					{
						FFM27DeferredBallEvent& Ev = DeferredBallEvents.AddDefaulted_GetRef();
						Ev.FireAtSec = FrameDrawnAtSec;
						Ev.ContactId = 1;
						Ev.PosCm = LatestBallPosCm;
						Ev.Vec = BallVelCmPerSec;
					}
					else
					{
						TriggerBallContactForTest(1, LatestBallPosCm, BallVelCmPerSec);
					}
				}
				else if (!AreGoalNetsMoving() && FMath::Abs(AbsX - 5250.0) < 30.0 && FMath::Abs(AbsY - 366.0) < 30.0 && LatestBallPosCm.Z <= 255.0)
				{
					LastAutoContactSec = FrameNowSec;
					if (ShouldDeferBallEvents())
					{
						FFM27DeferredBallEvent& Ev = DeferredBallEvents.AddDefaulted_GetRef();
						Ev.FireAtSec = FrameDrawnAtSec;
						Ev.ContactId = 2;
						Ev.PosCm = LatestBallPosCm;
						Ev.Vec = BallVelCmPerSec;
					}
					else
					{
						TriggerBallContactForTest(2, LatestBallPosCm, BallVelCmPerSec);
					}
				}
				// Corner flag impact check
				else if (!AreCornerFlagsMoving() && FMath::Abs(AbsX - 5250.0) < 42.0 && FMath::Abs(AbsY - 3400.0) < 42.0 && LatestBallPosCm.Z <= 168.0)
				{
					LastAutoContactSec = FrameNowSec;
					if (ShouldDeferBallEvents())
					{
						FFM27DeferredBallEvent& Ev = DeferredBallEvents.AddDefaulted_GetRef();
						Ev.FireAtSec = FrameDrawnAtSec;
						Ev.ContactId = 6;
						Ev.PosCm = LatestBallPosCm;
						Ev.Vec = BallVelCmPerSec;
					}
					else
					{
						TriggerBallContactForTest(6, LatestBallPosCm, BallVelCmPerSec);
					}
				}
				// Perimeter adboard impact check (North/East/West only — South side has no LED panels)
				else if ((LatestBallPosCm.Y > 3610.0 && LatestBallPosCm.Y < 3720.0 && AbsX < 5550.0 && LatestBallPosCm.Z < 110.0)
					|| (AbsX > 5510.0 && AbsX < 5640.0 && AbsY < 3620.0 && LatestBallPosCm.Z < 110.0))
				{
					LastAutoContactSec = FrameNowSec;
					if (ShouldDeferBallEvents())
					{
						FFM27DeferredBallEvent& Ev = DeferredBallEvents.AddDefaulted_GetRef();
						Ev.FireAtSec = FrameDrawnAtSec;
						Ev.ContactId = 5;
						Ev.PosCm = LatestBallPosCm;
						Ev.Vec = BallVelCmPerSec;
					}
					else
					{
						TriggerBallContactForTest(5, LatestBallPosCm, BallVelCmPerSec);
					}
				}
			}
			if (bNewBallSpeed)
			{
				// One fall gives one bounce, also if the next match frame comes late
				LastBallVelZ = !bBallByMatchTime ? BallVelCmPerSec.Z : (bBallJustBounced ? 0.0 : SpeedBeforeZ);
			}
		}
		if (!bDuplicateFrameSeq)
		{
			FindGoalFrameHit(LatestBallPosCm, Slot.MatchTime);
		}
		PrevBallPosCm = LatestBallPosCm;
		bHasPrevBallPos = true;

		if (bEnableLiveMatchWear && LatestBallPosCm.Z < 16.0)
		{
			const FVector2D BallDir = FVector2D(BallVelCmPerSec.X, BallVelCmPerSec.Y).GetSafeNormal();
			StampLiveWearDisc(LatestBallPosCm, BallDir, 15.0f, 0.22f, 0.0f, WearDirtyMinY, WearDirtyMaxY);
		}

		if (BallActor)
		{
			if (BallActor->IsHidden())
			{
				BallActor->SetActorHiddenInGame(false);
			}
			const FQuat BallQuat = FFM27Retargeter::UnityQuatToUE5(Slot.Ball.Rot);
			BallActor->SetActorLocationAndRotation(LatestBallPosCm, BallQuat, false);
			BallActor->SetActorScale3D(FVector(0.22, 0.22, 0.22));
			if (!bDuplicateFrameSeq)
			{
				if (bInterpBallHasCurr)
				{
					InterpBallPrevPos = InterpBallCurrPos;
					InterpBallPrevRot = InterpBallCurrRot;
					bInterpBallHasPrev = true;
				}
				InterpBallCurrPos = LatestBallPosCm;
				InterpBallCurrRot = BallQuat;
				bInterpBallHasCurr = true;
				if (!bInterpBallHasPrev || bGlobalTimeCut || FVector::Dist(InterpBallPrevPos, InterpBallCurrPos) > 300.0)
				{
					InterpBallPrevPos = InterpBallCurrPos;
					InterpBallPrevRot = InterpBallCurrRot;
					bInterpBallHasPrev = true;
				}
			}
			InterpBallAppliedAlpha = -1.0f;
		}
	}
	else if (!bDuplicateFrameSeq)
	{
		bInterpBallHasPrev = false;
		bInterpBallHasCurr = false;
	}

	UpdateBallCarrier((Slot.FrameFlags & EFM27FrameFlags::BallValid) != 0u, Slot.MatchTime);
	const bool bMatchStands = bDuplicateFrameSeq || (Slot.FrameFlags & EFM27FrameFlags::IsPaused) != 0u;
	UpdatePlayersApart(Slot, bMatchStands ? 0.0 : FMath::Clamp(static_cast<double>(MatchDt), 0.0, 0.1), bGlobalTimeCut);
	FTransform LocalTransforms[FM27_MANNY_BODY_BONE_COUNT];
	int32 NewVisibleCount = 0;

	for (uint32 i = 0; i < FM27_MAX_ENTITIES; ++i)
	{
		AActor* Act = EntityActors[i];
		UFM27PoseableMeshComponent* PoseComp = EntityPoseComps[i];
		if (!IsValid(Act) || !IsValid(PoseComp))
		{
			continue;
		}

		const FFM27EntityFrame& EntFrame = Slot.Entities[i];
		const uint32 Flags = EntFrame.EntityFlags;
		const bool bValid = (Slot.ActiveEntityMask & (1ULL << i)) != 0ULL && (Flags & EFM27EntityFrameFlags::Valid) != 0u;
		const bool bOnPitch = (Flags & EFM27EntityFrameFlags::OnPitch) != 0u;
		const bool bPlayer = (Flags & EFM27EntityFrameFlags::IsPlayer) != 0u;
		const bool bOfficial = (Flags & EFM27EntityFrameFlags::IsOfficial) != 0u;
		const bool bShouldShow = bValid && bOnPitch && (bPlayer || (bShowOfficials && bOfficial));

		if (!bShouldShow)
		{
			if (EntityInterpCurr.IsValidIndex(i) && EntityInterpPrev.IsValidIndex(i))
			{
				EntityInterpCurr[i].bValid = false;
				EntityInterpPrev[i].bValid = false;
			}
			if (!Act->IsHidden())
			{
				Act->SetActorHiddenInGame(true);
				EntityPoseStates[i].Reset();
				EntityGlances[i].HoldSec = 0.0f;
				bHasEntityPrevPos[i] = false;
				EntityVelCmPerSec[i] = FVector::ZeroVector;
				EntityLowerStain[i] = 0.0f;
				EntityUpperStain[i] = 0.0f;
				EntityExertion[i] = 0.0f;
				EntityStainSide[i] = 0.0f;
				EntityLastSlideStainSec[i] = -10.0;
				StopPlayerSlides(static_cast<int32>(i));
				PushPlayerSurfaceCustomData(static_cast<int32>(i), true);
			}
			continue;
		}

		const float HeightScale = (i < Meta.EntityDescriptorCount) ? Meta.Entities[i].HeightScale : 1.0f;
		const float HeightMetres = (i < Meta.EntityDescriptorCount) ? Meta.Entities[i].HeightMetres : 1.8f;

		const FFM27Retargeter& ActiveRetargeter = (EntityIsFemale[i] && bFemaleRigReady) ? FemaleRetargeter : Retargeter;
		FVector RootPosCm = FVector::ZeroVector;
		FQuat RootRot = FQuat::Identity;
		float UeScale = 1.0f;
		ActiveRetargeter.ConvertEntityFrame(
			EntFrame,
			HeightScale,
			HeightMetres,
			EntityPoseStates[i],
			RootPosCm,
			RootRot,
			UeScale,
			LocalTransforms);

		const bool bWasHidden = Act->IsHidden();
		const FVector RawRootPosBeforePolish = RootPosCm;
		RootPosCm += PlayerApartShift(static_cast<int32>(i));	// everything from here on follows, his measured speed does not
		const bool bBallValidNow = (Slot.FrameFlags & EFM27FrameFlags::BallValid) != 0u;
		const bool bForceSnap = bGlobalTimeCut || bWasHidden || !bHasEntityPrevPos[i];

		FFM27MotionPolishConfig PolishCfg;
		PolishCfg.bEnableTemporalSmoothing = bEnableMotionPolish && bEnableTemporalPoseSmoothing && !bDuplicateFrameSeq;
		PolishCfg.bEnableFootLockingIK = bEnableMotionPolish && bEnableFootLockingIK;
		PolishCfg.bLegacyFootLockForTest = bLegacyFootLockForTest;
		PolishCfg.bEnableInertialTorsoLean = bEnableMotionPolish && bEnableInertialTorsoLean;
		PolishCfg.bEnableHeadBallTracking = bEnableMotionPolish && bEnableHeadBallTracking;
		// Goalkeepers track long plays across the half (55 m vs 38 m for outfielders)
		PolishCfg.MaxHeadLookDistCm = EntityIsGoalkeeper[i] ? 5500.0f : 3800.0f;
		PolishCfg.RootShiftCm = PlayerApartShift(static_cast<int32>(i));

		UpdateHeadGlance(static_cast<int32>(i), bMatchStands ? 0.0f : PoseDt, bForceSnap, RootPosCm, RootRot, bBallValidNow, PolishCfg);

		FFM27EntityPoseState WorkingState = EntityPoseStates[i];
		FFM27EntityPoseState& TargetPoseState = bDuplicateFrameSeq ? WorkingState : EntityPoseStates[i];

		ActiveRetargeter.ApplyMotionPolish(
			PolishCfg,
			PoseDt,
			bForceSnap,
			bBallValidNow && static_cast<int32>(i) != BallHolder,	// he does not look at the place FM27 reports for a ball in his hands
			LatestBallPosCm,
			UeScale,
			TargetPoseState,
			RootPosCm,
			RootRot,
			LocalTransforms);

		if (bDuplicateFrameSeq && !bEnableMotionPolish)
		{
			// Allow read-back of RAW pose stats during A/B re-apply without mutating live smoothing/velocity/telemetry
			EntityPoseStates[i].LastFootRawSoleZCm[0] = TargetPoseState.LastFootRawSoleZCm[0];
			EntityPoseStates[i].LastFootRawSoleZCm[1] = TargetPoseState.LastFootRawSoleZCm[1];
			EntityPoseStates[i].LastFootFinalSoleZCm[0] = TargetPoseState.LastFootFinalSoleZCm[0];
			EntityPoseStates[i].LastFootFinalSoleZCm[1] = TargetPoseState.LastFootFinalSoleZCm[1];
			EntityPoseStates[i].bFootLocked[0] = false;
			EntityPoseStates[i].bFootLocked[1] = false;
			EntityPoseStates[i].LastLeanPitchDeg = 0.0f;
			EntityPoseStates[i].LastLeanRollDeg = 0.0f;
			EntityPoseStates[i].LastHeadLookYawDeg = 0.0f;
			EntityPoseStates[i].LastHeadLookPitchDeg = 0.0f;
		}

		const FFM27EntityPoseState& PostState = TargetPoseState;
		if (!bDuplicateFrameSeq)
		{
			LogHead(static_cast<int32>(i), Slot.MatchTime, PolishCfg.GlanceWeight);
			if (PostState.bWasTeleportReset)
			{
				++MotionPolishTeleportResets;
			}
			else
			{
				++MotionPolishSamples;
				MotionPolishMaxLeanDeg = FMath::Max(
					MotionPolishMaxLeanDeg,
					FMath::Sqrt(static_cast<double>(PostState.LastLeanPitchDeg * PostState.LastLeanPitchDeg + PostState.LastLeanRollDeg * PostState.LastLeanRollDeg)));
				MotionPolishMaxHeadLookDeg = FMath::Max(
					MotionPolishMaxHeadLookDeg,
					static_cast<double>(FMath::Abs(PostState.LastHeadLookYawDeg)));
				for (int32 f = 0; f < 2; ++f)
				{
					if (PostState.LastFootRawSoleZCm[f] < -0.25f)
					{
						++MotionPolishRawSubgroundSamples;
					}
					if (PostState.LastFootFinalSoleZCm[f] < -0.25f)
					{
						++MotionPolishFinalSubgroundSamples;
					}
					if (PostState.bLastFootInStance[f])
					{
						++MotionPolishStanceSamples;
						if (PostState.bFootLocked[f])
						{
							++MotionPolishLockedSamples;
						}
						MotionPolishSumRawAbsSoleZ += FMath::Abs(static_cast<double>(PostState.LastFootRawSoleZCm[f]));
						MotionPolishSumFinalAbsSoleZ += FMath::Abs(static_cast<double>(PostState.LastFootFinalSoleZCm[f]));
						MotionPolishSumRawStanceSlip += static_cast<double>(PostState.LastFootSlipRawCm[f]);
						MotionPolishSumFinalStanceSlip += static_cast<double>(PostState.LastFootSlipFinalCm[f]);
					}
					if (PostState.bLastKneeOnsetValid[f])
					{
						const double OnsetDeg = static_cast<double>(PostState.LastKneeOnsetChangeDeg[f]);
						++MotionPolishKneeOnsetCount;
						MotionPolishSumKneeOnsetDeg += OnsetDeg;
						MotionPolishMaxKneeOnsetDeg = FMath::Max(MotionPolishMaxKneeOnsetDeg, OnsetDeg);
					}
					if (PostState.bLastReleaseGapValid[f])
					{
						const double GapCm = static_cast<double>(PostState.LastReleaseGapCm[f]);
						++MotionPolishReleaseGapSamples;
						MotionPolishSumReleaseGapCm += GapCm;
						MotionPolishMaxReleaseGapCm = FMath::Max(MotionPolishMaxReleaseGapCm, GapCm);
					}
					if (PostState.bLastReleaseStepValid[f])
					{
						const double StepCm = static_cast<double>(PostState.LastReleaseStepExcessCm[f]);
						++MotionPolishReleaseStepSamples;
						MotionPolishSumReleaseStepExcessCm += StepCm;
						MotionPolishMaxReleaseStepExcessCm = FMath::Max(MotionPolishMaxReleaseStepExcessCm, StepCm);
					}
				}
			}
		}

		if (bWasHidden)
		{
			Act->SetActorHiddenInGame(false);
		}
		if (!bDuplicateFrameSeq)
		{
			if (bHasEntityPrevPos[i] && !PostState.bWasTeleportReset)
			{
				const double SafeEntDt = FMath::Max(static_cast<double>(PoseDt), 0.004);
				FVector ComputedVel = (RawRootPosBeforePolish - EntityPrevPosCm[i]) / SafeEntDt;
				const double MaxPlausibleSpeed = 1250.0;
				if (ComputedVel.Size() > MaxPlausibleSpeed)
				{
					ComputedVel = ComputedVel.GetSafeNormal() * MaxPlausibleSpeed;
				}
				EntityVelCmPerSec[i] = ComputedVel;
			}
			else
			{
				EntityVelCmPerSec[i] = FVector::ZeroVector;
			}
			EntityPrevPosCm[i] = RawRootPosBeforePolish;
			bHasEntityPrevPos[i] = true;
		}
		Act->SetActorLocationAndRotation(RootPosCm, RootRot, false);
		Act->SetActorScale3D(FVector(UeScale, UeScale, UeScale));
		PoseComp->ApplyMappedLocalTransforms(ActiveRetargeter.GetMannyBoneIndices(), LocalTransforms, FM27_MANNY_BODY_BONE_COUNT, true);
		if (!bDuplicateFrameSeq)
		{
			StoreInterpSnapshot(static_cast<int32>(i), RootPosCm, RootRot, UeScale, LocalTransforms, EntityIsFemale[i] && bFemaleRigReady, PostState.bWasTeleportReset);
		}
		EntityInterpAppliedAlpha[i] = -1.0f;
		if (bEnableLiveMatchWear || bEnableTurfDebris || bEnablePlayerKitStains || bEnablePlayerSweat)
		{
			const TArray<FTransform>& CsTransforms = PoseComp->GetComponentSpaceTransforms();
			const FTransform CompToWorld = PoseComp->GetComponentTransform();
			const int32* MannyMap = ActiveRetargeter.GetMannyBoneIndices();
			const FVector2D VelXY(EntityVelCmPerSec[i].X, EntityVelCmPerSec[i].Y);
			const float SpeedCm = static_cast<float>(VelXY.Size());
			const FVector2D MoveDir = (SpeedCm > 15.0f) ? (VelXY / SpeedCm) : FVector2D(RootRot.GetAxisX().X, RootRot.GetAxisX().Y).GetSafeNormal();
			// Check actual pelvis bone Z (slot 1), NOT floor RootPosCm.Z (which is always ~0 cm)!
			double PelvisZ = 95.0;
			const int32 PelvisIdx = MannyMap[1];
			if (PelvisIdx >= 0 && CsTransforms.IsValidIndex(PelvisIdx))
			{
				PelvisZ = CompToWorld.TransformPosition(CsTransforms[PelvisIdx].GetLocation()).Z;
			}
			const bool bSliding = (PelvisZ < 52.0 && SpeedCm > 240.0f);
			const float TrampleAmt = bSliding ? 0.85f : FMath::Clamp(0.24f + SpeedCm / 950.0f, 0.24f, 0.65f);
			const float FootRadius = bSliding ? 18.0f : 15.0f;
			static constexpr int32 FootSlots[2] = { 20, 24 }; // foot_l, foot_r
			bool bPlantedFoot = false;
			FVector DebrisFootPos = RootPosCm;
			for (int32 f = 0; f < 2; ++f)
			{
				const int32 BoneIdx = MannyMap[FootSlots[f]];
				if (BoneIdx >= 0 && CsTransforms.IsValidIndex(BoneIdx))
				{
					const FVector FootWorld = CompToWorld.TransformPosition(CsTransforms[BoneIdx].GetLocation());
					if (FootWorld.Z < 24.0)
					{
						if (bEnableLiveMatchWear)
						{
							StampLiveWearDisc(FootWorld, MoveDir, FootRadius, TrampleAmt, 0.0f, WearDirtyMinY, WearDirtyMaxY);
						}
						bPlantedFoot = true;
						DebrisFootPos = FootWorld;
					}
				}
			}
			// Hard slides damage the pitch until the end of the match, running does not. Keepers dive too softly for that, artificial grass
			// does not tear, and a replay shows a slide that has left its mark already. While the match time stands still, a slide waits.
			if (bEnableLiveMatchWear && !bDuplicateFrameSeq && (bGlobalTimeCut || FMath::Abs(MatchDt) > 0.002f))
			{
				static constexpr int32 BodySlots[5] = { 1, 19, 20, 23, 24 }; // pelvis, calf_l, foot_l, calf_r, foot_r
				FVector Body[5];
				bool bTrack = bPlayer && !EntityIsGoalkeeper[i] && !bCurrentIsReplay && !bGlobalTimeCut && !PostState.bWasTeleportReset
					&& MatchDt > 0.002f && MatchDt < 0.25f && EffectiveSurface != 2 && EffectiveSurface != 3;
				for (int32 b = 0; b < 5 && bTrack; ++b)
				{
					const int32 BoneIdx = MannyMap[BodySlots[b]];
					bTrack = BoneIdx >= 0 && CsTransforms.IsValidIndex(BoneIdx);
					if (bTrack)
					{
						Body[b] = CompToWorld.TransformPosition(CsTransforms[BoneIdx].GetLocation());
					}
				}
				if (bTrack)
				{
					TrackPlayerSlides(static_cast<int32>(i), Body, MatchDt);
				}
				else
				{
					StopPlayerSlides(static_cast<int32>(i));
				}
			}
			if (bEnableTurfDebris && bPlantedFoot && i < UE_ARRAY_COUNT(EntityLastDebrisSec))
			{
				const double Cooldown = bSliding ? 0.14 : 0.34;
				if ((bSliding || SpeedCm > 520.0f) && (FrameNowSec - EntityLastDebrisSec[i]) > Cooldown)
				{
					EntityLastDebrisSec[i] = FrameNowSec;
					const int32 Count = bSliding ? 16 : 6;
					const float SpdScale = bSliding ? FMath::Clamp(SpeedCm / 420.0f, 0.85f, 1.45f) : 0.72f;
					EmitReactiveDebrisBurst(
						FVector(DebrisFootPos.X, DebrisFootPos.Y, 2.0),
						FVector(MoveDir.X, MoveDir.Y, 0.0),
						0,
						Count,
						SpdScale,
						false,
						false);
				}
			}

			if (bPlayer && !bDuplicateFrameSeq && !bCurrentIsReplay && !bGlobalTimeCut && !PostState.bWasTeleportReset && MatchDt > 0.002f && MatchDt < 0.25f)
			{
				TrackPlayerMud(static_cast<int32>(i), static_cast<float>(PelvisZ), MatchDt);
			}
			else if (!bDuplicateFrameSeq && PlayerMudTouch.IsValidIndex(i))
			{
				PlayerMudTouch[i].bValid = false;		// after a cut or a replay he is somewhere else
			}

			// Phase 4B: Live progressive per-player kit/boot stains & exertion accumulation
			if (!bDuplicateFrameSeq && !PostState.bWasTeleportReset)
			{
				const float DistM = static_cast<float>((static_cast<double>(SpeedCm) * static_cast<double>(PoseDt)) / 100.0);
				EntityExertion[i] = FMath::Clamp(EntityExertion[i] + DistM * 0.00032f + PoseDt * 0.00045f, 0.0f, 1.0f);
				const float CondNorm = FMath::Clamp(GetEffectivePitchConditionRating() / 200.0f, 0.0f, 1.0f);
				float SurfStainScale = 1.0f;
				switch (EffectiveSurface)
				{
				case 8: SurfStainScale = 0.68f; break;
				case 2: SurfStainScale = 0.55f; break;
				case 3: SurfStainScale = 0.22f; break;
				case 6: SurfStainScale = 1.15f; break;
				case 5: SurfStainScale = 0.95f; break;
				case 7: SurfStainScale = 0.92f; break;
				case 4: SurfStainScale = 1.00f; break;
				default: SurfStainScale = 1.00f; break;
				}
				const float StainMult = (0.35f + 0.85f * LastEffectiveWetness + 0.55f * (1.0f - CondNorm)) * SurfStainScale;
				if (bEnablePlayerKitStains)
				{
					EntityLowerStain[i] = FMath::Clamp(EntityLowerStain[i] + DistM * 0.00058f * StainMult, 0.0f, 1.0f);
					const bool bGkDive = EntityIsGoalkeeper[i] && (PelvisZ < 58.0);
					if ((bSliding || bGkDive) && (FrameNowSec - EntityLastSlideStainSec[i]) > 0.65)
					{
						EntityLastSlideStainSec[i] = FrameNowSec;
						EntityUpperStain[i] = FMath::Clamp(EntityUpperStain[i] + 0.44f * StainMult, 0.0f, 1.0f);
						EntityLowerStain[i] = FMath::Clamp(EntityLowerStain[i] + 0.28f * StainMult, 0.0f, 1.0f);
						const FVector RightDir = RootRot.GetAxisY();
						const float LatDot = static_cast<float>(FVector::DotProduct(EntityVelCmPerSec[i].GetSafeNormal(), RightDir));
						EntityStainSide[i] = (FMath::Abs(LatDot) > 0.15f) ? FMath::Sign(LatDot) : ((i & 1u) ? 1.0f : -1.0f);
					}
				}
			}
		}
		PushPlayerSurfaceCustomData(static_cast<int32>(i), PostState.bWasTeleportReset);
		if (i < UE_ARRAY_COUNT(EntityMountedRealFaceId) && EntityMountedRealFaceId[i] > 0 && EntityRealFaceComps.IsValidIndex(i))
		{
			// UPoseableMeshComponent::RefreshBoneTransforms does not refresh its followers; push the new leader pose here.
			if (USkeletalMeshComponent* RealFaceComp = EntityRealFaceComps[i])
			{
				RealFaceComp->UpdateComponentToWorld();
				RealFaceComp->UpdateBounds();
				RealFaceComp->MarkRenderTransformDirty();
				RealFaceComp->MarkRenderDynamicDataDirty();
			}
		}
		++NewVisibleCount;
	}

	VisibleEntityCount = NewVisibleCount;
	if (bEnableLiveMatchWear && LiveWearPixels.Num() == LiveWearWidth * LiveWearHeight)
	{
		static constexpr int32 RelaxRowsPerFrame = 16;
		const int32 StartY = LiveWearRelaxCursor % LiveWearHeight;
		const int32 EndY = FMath::Min(LiveWearHeight - 1, StartY + RelaxRowsPerFrame - 1);
		LiveWearRelaxCursor = (EndY + 1) % LiveWearHeight;
		bool bAnyRelaxed = false;
		for (int32 y = StartY; y <= EndY; ++y)
		{
			FColor* RowPtr = LiveWearPixels.GetData() + y * LiveWearWidth;
			for (int32 x = 0; x < LiveWearWidth; ++x)
			{
				FColor& Px = RowPtr[x];
				if (Px.R != 128 || Px.G != 128 || Px.B > 0)
				{
					Px.R = (Px.R > 128) ? (Px.R - 1) : ((Px.R < 128) ? (Px.R + 1) : 128);
					Px.G = (Px.G > 128) ? (Px.G - 1) : ((Px.G < 128) ? (Px.G + 1) : 128);
					if (Px.B > 0) { Px.B = static_cast<uint8>(FMath::Max(0, static_cast<int32>(Px.B) - 2)); }
					LiveWearDirtyTiles[y / LiveWearTileHeight] |= 1ull << (x / LiveWearTileWidth);
					bAnyRelaxed = true;
				}
			}
		}
		if (bAnyRelaxed)
		{
			WearDirtyMinY = FMath::Min(WearDirtyMinY, StartY);
			WearDirtyMaxY = FMath::Max(WearDirtyMaxY, EndY);
		}
		if (WearDirtyMaxY >= WearDirtyMinY)
		{
			UploadLiveWearRows(WearDirtyMinY, WearDirtyMaxY);
		}
	}
	UpdateBroadcastCamera(Slot, GetCameraBallPosCm(!bDuplicateFrameSeq), DeltaTime);
	UpdateTurfClumpGrid(GetTurfClumpFocusPos(), false);
	if (LastAppliedSlot.IsValid())
	{
		FMemory::Memcpy(LastAppliedSlot.Get(), &Slot, sizeof(FFM27FrameSlot));
		bHasLastSlot = true;
	}
	if (!bDuplicateFrameSeq)
	{
		RecordReplayFrame(Slot, MatchDt, bGlobalTimeCut);
		// Interpolation alpha is measured from here: the per-entity work above can take a visible fraction of a data interval
		InterpCurrFrameArrivalSec = FPlatformTime::Seconds();
		bHasInterpArrival = true;
	}
}

void AFM27LiveBridgeActor::RefreshHudStatusString(const FFM27FrameSlot* LatestSlot)
{
	if (!HudOverrideState.IsEmpty())
	{
		CachedHudStatusLine = HudOverrideState;
		return;
	}
	if (!Reader.IsConnected())
	{
		CachedHudStatusLine = FString::Printf(TEXT("WAITING | %s"), *SharedMemoryMapName);
		return;
	}

	FString PlayerCamLabel;
	const TCHAR* CamLabel = TEXT("Broadcast TV [C]");
	if (CameraMode == 1)
	{
		CamLabel = TEXT("FM27 Live [C]");
	}
	else if (CameraMode == 2)
	{
		CamLabel = TEXT("Free-Fly [C]");
	}
	else if (CameraMode == 3)
	{
		CamLabel = TEXT("Tele Broadcast [C]");
	}
	else if (CameraMode == 4)
	{
		CamLabel = TEXT("End to End [C]");
	}
	else if (CameraMode == 5)
	{
		CamLabel = TEXT("Full Width [C]");
	}
	else if (CameraMode == 6)
	{
		CamLabel = TEXT("Spidercam [C]");
	}
	else if (CameraMode == 7)
	{
		PlayerCamLabel = GetFollowedPlayerLabel();
		CamLabel = *PlayerCamLabel;
	}
	else if (CameraMode == 8)
	{
		CamLabel = TEXT("Manager's View [C], left and right bench [,] [.]");
	}
	const TCHAR* LightLabel = bStadiumIndoorLighting ? TEXT("Indoor") : LightingModeLabel(EffectiveLightingMode);
	const TCHAR* WeatherLabel = WeatherModeLabel(EffectiveWeatherMode);
	if (LatestSlot != nullptr)
	{
		const bool bPaused = (LatestSlot->FrameFlags & EFM27FrameFlags::IsPaused) != 0u;
		const TCHAR* StateTag = bPaused ? TEXT("PAUSED") : TEXT("LIVE");
		CachedHudStatusLine = FString::Printf(
			TEXT("%s | %02d:%02d | %d - %d | %.1f Hz | %d on pitch | %.2f ms | Cam: %s | Light[L]:%s | Wx[P]:%s | Stadium[R]:%s | Off[O]:%s | Net[N]:%s"),
			StateTag,
			LatestSlot->ClockMinutes,
			LatestSlot->ClockSeconds,
			static_cast<int32>(LatestSlot->HomeGoals),
			static_cast<int32>(LatestSlot->AwayGoals),
			Reader.GetMeasuredHz(),
			VisibleEntityCount,
			LastTickComputeMs,
			CamLabel,
			LightLabel,
			WeatherLabel,
			*ActiveStadiumLabel,
			bShowOfficials ? TEXT("ON") : TEXT("OFF"),
			bUseTeamColoredNets ? TEXT("Team") : TEXT("White"));
	}
	else
	{
		CachedHudStatusLine = FString::Printf(
			TEXT("CONNECTED | Awaiting frame | Cam: %s | Light[L]:%s | Wx[P]:%s | Stadium[R]:%s"),
			CamLabel,
			LightLabel,
			WeatherLabel,
			*ActiveStadiumLabel);
	}
}

bool AFM27LiveBridgeActor::PollAndApplyNow(float DeltaTime)
{
	if (!bRigInitialized && !InitializeLiveRig())
	{
		return false;
	}

	if (!bIsInsideActorTick)
	{
		PumpRealFaceLoads(); // direct callers (editor scripts); Tick pumps before its connection throttle
	}

	const double StartSec = FPlatformTime::Seconds();
	PlaySec = StartSec;
	Reader.SetEvenMotion(ShouldDeferBallEvents() && CVarFM27EvenMotion.GetValueOnGameThread() != 0);

	if (!Reader.IsConnected())
	{
		if (!Reader.TryConnect(*SharedMemoryMapName))
		{
			HudOverrideState = FString::Printf(TEXT("WAITING | %s"), *SharedMemoryMapName);
			RefreshHudStatusString(nullptr);
			return false;
		}
		bHasLastSlot = false;
	}

	if (!ScratchSlot.IsValid())
	{
		ScratchSlot = MakeUnique<FFM27FrameSlot>();
	}
	FFM27GlobalHeader Header{};
	FFM27FrameSlot& Slot = *ScratchSlot;
	bool bNewFrame = false;
	bool bMetaChanged = false;
	bool bSessionRestarted = false;
	if (!Reader.PollLatest(Header, Slot, bNewFrame, bMetaChanged, bSessionRestarted, PlaySec))
	{
		HideAllEntities();
		bHasLastSlot = false;
		bHasSmoothTarget = false;
		HudOverrideState = FString::Printf(TEXT("WAITING | %s"), *SharedMemoryMapName);
		RefreshHudStatusString(nullptr);
		return false;
	}

	LastStreamFlags = Header.StreamFlags;
	if (Header.StreamFlags == 0u || Reader.IsWriterHeartbeatTimedOut())
	{
		Reader.Disconnect();
		HideAllEntities();
		bHasLastSlot = false;
		bHasSmoothTarget = false;
		HudOverrideState = TEXT("WAITING | FM27 closed");
		RefreshHudStatusString(nullptr);
		return false;
	}

	if ((Header.StreamFlags & EFM27StreamFlags::MatchActive) == 0u)
	{
		HideAllEntities();
		bHasLastSlot = false;
		HudOverrideState = TEXT("MATCH ENDED | Waiting for next match");
		RefreshHudStatusString(nullptr);
		return false;
	}

	HudOverrideState.Empty();

	if (bSessionRestarted)
	{
		HideAllEntities();
		bHasSmoothTarget = false;
		bHasLastSlot = false;
	}

	CheckKeeperSwitches();
	CheckBootSwitches();
	if (ShortsInsideShown != (CVarFM27ShortsInside.GetValueOnGameThread() != 0 ? 1 : 0) || ArmpitClothShown != (CVarFM27ArmpitCloth.GetValueOnGameThread() != 0 ? 1 : 0)
		|| ShoulderClothShown != (CVarFM27ShoulderCloth.GetValueOnGameThread() != 0 ? 1 : 0) || KitLightShown != FMath::Clamp(CVarFM27KitLight.GetValueOnGameThread(), 0.0f, 2.0f))
	{
		ChooseKitSides();
	}
	if (KitPrintShown != (CVarFM27KitPrint.GetValueOnGameThread() != 0 ? 1.0f : 0.0f) || KitShadeShown != (CVarFM27KitShade.GetValueOnGameThread() != 0 ? 1.0f : 0.0f)
		|| SockFoldsShown != (CVarFM27SockFolds.GetValueOnGameThread() != 0 ? 1.0f : 0.0f))
	{
		UpdateKitPrint();
	}
	if (PlayerBodiesShown != CVarFM27PlayerBodies.GetValueOnGameThread() && Reader.HasValidMeta() && GetWorld()->IsGameWorld())
	{
		ChoosePlayerBodies();
		for (int32& BodyType : EntityBodyType)
		{
			BodyType = INDEX_NONE;	// the match data below then gives everybody a body again
		}
		UpdateKitPrint();
		bMetaChanged = true;
	}
	if (bMetaChanged && Reader.HasValidMeta())
	{
		const double MetaT0 = FPlatformTime::Seconds();
		ApplyKitMetadata(Reader.GetCachedMeta());
		UE_LOG(LogTemp, Display, TEXT("[RealFace] ApplyKitMetadata took %.1f ms on the game thread"), (FPlatformTime::Seconds() - MetaT0) * 1000.0);
	}

	if (bNewFrame && Reader.HasValidMeta())
	{
		ApplyFrame(Slot, Reader.GetCachedMeta(), DeltaTime);
		if (UWorld* World = GetWorld(); World && !World->IsGameWorld())
		{
			World->SendAllEndOfFrameUpdates();
		}
	}
	else if (bHasLastSlot && LastAppliedSlot.IsValid() && BroadcastCamera && (CameraMode != 1 || Reader.IsEvenMotion()))
	{
		// Keep Broadcast TV smoothing or Free-Fly active during FM27 UI pauses or sub-60Hz periods.
		UpdateBroadcastCamera(*LastAppliedSlot, GetCameraBallPosCm(false), DeltaTime);
		UpdateTurfClumpGrid(GetTurfClumpFocusPos(), false);
	}
	else if (CameraMode == 2)
	{
		UpdateTurfClumpGrid(GetTurfClumpFocusPos(), false);
	}
	if (bReplayOn)
	{
		TickReplayStands(DeltaTime);
	}
	else
	{
		UpdateWeatherParticles(DeltaTime, LastPrecipCamLoc);
		UpdateTurfDebris(DeltaTime);
		UpdateWaterSpray(DeltaTime);
		UpdateCrowdAtmosphere(DeltaTime);
		UpdateReactiveStadiumSystems(DeltaTime);
	}

	if (NetImpactPower > 0.0f)
	{
		const double Elapsed = FPlatformTime::Seconds() - NetImpactTimeSec;
		if (Elapsed > 1.8)
		{
			NetImpactPower = 0.0f;
			UpdateGoalNetImpactMaterial(NetImpactPosCm, NetImpactDirCm, 0.0f, 0.0f);
		}
		else if (Elapsed >= 0.0)
		{
			const float Decay = static_cast<float>(FMath::Exp(-3.5 * Elapsed));
			const float Phase = static_cast<float>(18.0 * Elapsed);
			const float Strength = NetImpactPower * Decay * (0.65f + 0.35f * FMath::Cos(Phase));
			UpdateGoalNetImpactMaterial(NetImpactPosCm, NetImpactDirCm, Phase, Strength);
		}
	}

	LastTickComputeMs = static_cast<float>((FPlatformTime::Seconds() - StartSec) * 1000.0);
	RefreshHudStatusString(bNewFrame ? &Slot : ((bHasLastSlot && LastAppliedSlot.IsValid()) ? LastAppliedSlot.Get() : nullptr));
	return bNewFrame;
}

void AFM27LiveBridgeActor::ProcessSharedVideoCommands()
{
	uint32 CmdId = EFM27SharedVideoCommand::None;
	while (SharedVideoExporter.ConsumePendingCommand(CmdId))
	{
		switch (CmdId)
		{
		case EFM27SharedVideoCommand::CycleCameraMode:
			bAppliedInitialExportCameraMode = true;
			if (bReplayOn)
			{
				ReplayAction(EFM27ReplayAction::NextCamera);
				break;
			}
			ToggleCameraMode();
			if (CameraMode == 2 && !CameraControls.bAvailable)
			{
				// Without the buttons in FM27's panel, Free-Fly only reads keys in the UE5 window.
				ToggleCameraMode();
			}
			UE_LOG(LogFM27LiveBridge, Log, TEXT("[SharedVideo] Command CycleCameraMode -> CameraMode=%d"), CameraMode);
			break;
		case EFM27SharedVideoCommand::ToggleOfficials:
			ToggleOfficials();
			UE_LOG(LogFM27LiveBridge, Log, TEXT("[SharedVideo] Command ToggleOfficials -> bShowOfficials=%d"), bShowOfficials ? 1 : 0);
			break;
		case EFM27SharedVideoCommand::CycleLighting:
			CycleLightingPreset();
			UE_LOG(LogFM27LiveBridge, Log, TEXT("[SharedVideo] Command CycleLighting -> LightingPreset=%d"), LightingPreset);
			break;
		case EFM27SharedVideoCommand::CycleWeather:
			CycleWeatherPreset();
			UE_LOG(LogFM27LiveBridge, Log, TEXT("[SharedVideo] Command CycleWeather -> WeatherPreset=%d"), WeatherPreset);
			break;
		case EFM27SharedVideoCommand::ResetFreeCamera:
			if (bReplayOn)
			{
				ReplayAction(EFM27ReplayAction::ResetPhoto);
			}
			else if (CameraMode == 2)
			{
				ResetFreeCamera();
			}
			else if (CameraMode == 8)
			{
				ResetManagerView();
			}
			break;
		case EFM27SharedVideoCommand::PreviousPlayer:
		case EFM27SharedVideoCommand::NextPlayer:
			FollowOtherPlayer(CmdId == EFM27SharedVideoCommand::NextPlayer ? 1 : -1);
			ReplayAction(CmdId == EFM27SharedVideoCommand::NextPlayer ? EFM27ReplayAction::NextTarget : EFM27ReplayAction::PreviousTarget);
			break;
		case EFM27SharedVideoCommand::Replay:
			ReplayAction(EFM27ReplayAction::Toggle);
			break;
		case EFM27SharedVideoCommand::ReplayPlayPause:
			ReplayAction(EFM27ReplayAction::PlayPause);
			break;
		case EFM27SharedVideoCommand::ReplayStepBack:
			ReplayAction(EFM27ReplayAction::StepBack);
			break;
		case EFM27SharedVideoCommand::ReplayStepForward:
			ReplayAction(EFM27ReplayAction::StepForward);
			break;
		case EFM27SharedVideoCommand::ReplaySlower:
			ReplayAction(EFM27ReplayAction::Slower);
			break;
		case EFM27SharedVideoCommand::ReplayFaster:
			ReplayAction(EFM27ReplayAction::Faster);
			break;
		case EFM27SharedVideoCommand::ReplayHideBar:
			ReplayAction(EFM27ReplayAction::HideBar);
			break;
		case EFM27SharedVideoCommand::TacticLines:
			CycleTacticLines();
			break;
		case EFM27SharedVideoCommand::DronePicture:
			CycleDrone();
			break;
		case EFM27SharedVideoCommand::ReplayPhoto:
			ReplayAction(EFM27ReplayAction::Photo);
			break;
		case EFM27SharedVideoCommand::ReplayNextSetting:
			ReplayAction(EFM27ReplayAction::NextSetting);
			break;
		case EFM27SharedVideoCommand::ReplayPreviousSetting:
			ReplayAction(EFM27ReplayAction::PreviousSetting);
			break;
		case EFM27SharedVideoCommand::ReplaySavePicture:
			ReplayAction(EFM27ReplayAction::SavePicture);
			break;
		case EFM27SharedVideoCommand::ReplayResetPhoto:
			ReplayAction(EFM27ReplayAction::ResetPhoto);
			break;
		default:
			break;
		}
	}
}

void AFM27LiveBridgeActor::PublishSharedVideoCameraState()
{
	uint32 StatusFlags = 0u;
	if (bShowOfficials)
	{
		StatusFlags |= EFM27SharedVideoUe5Flags::OfficialsOn;
	}
	if (SharedVideoExporter.IsActivelyExporting())
	{
		StatusFlags |= EFM27SharedVideoUe5Flags::Exporting;
	}
	if (SharedVideoExporter.IsIdling())
	{
		StatusFlags |= EFM27SharedVideoUe5Flags::Idling;
	}
	if (bReplayOn)
	{
		StatusFlags |= EFM27SharedVideoUe5Flags::Replaying;
	}

	const uint8 LightPresetByte = static_cast<uint8>(FMath::Clamp(LightingPreset, 0, 255));
	const uint8 WxPresetByte = static_cast<uint8>(FMath::Clamp(WeatherPreset, 0, 255));
	const uint8 EffLightByte = static_cast<uint8>(FMath::Clamp(EffectiveLightingMode, 0, 255));
	const uint8 EffWxByte = static_cast<uint8>(FMath::Clamp(EffectiveWeatherMode, 0, 255));

	// Only push reverse camera override when UE5 is driving a non-FM27 camera (Broadcast TV / Free-Fly / Tele).
	const bool bEnableOverride = SharedVideoExporter.IsActivelyExporting() && (CameraMode != 1) && IsValid(BroadcastCamera);
	if (!bEnableOverride)
	{
		SharedVideoExporter.PublishCameraOverride(
			false, FVector::ZeroVector, FQuat::Identity, 0.0f, CameraMode, StatusFlags,
			LightPresetByte, WxPresetByte, EffLightByte, EffWxByte);
		return;
	}

	UCineCameraComponent* CamComp = BroadcastCamera->GetCineCameraComponent();
	if (!CamComp)
	{
		SharedVideoExporter.PublishCameraOverride(
			false, FVector::ZeroVector, FQuat::Identity, 0.0f, CameraMode, StatusFlags,
			LightPresetByte, WxPresetByte, EffLightByte, EffWxByte);
		return;
	}

	float VertFovDeg = CamComp->GetVerticalFieldOfView();
	const float ViewportAspect = SharedVideoExporter.GetActiveViewportAspect();
	if (ViewportAspect > 0.1f && !CamComp->bConstrainAspectRatio)
	{
		EAspectRatioAxisConstraint Constraint = AspectRatio_MaintainXFOV;
		if (const UWorld* World = GetWorld())
		{
			if (const ULocalPlayer* LP = World->GetFirstLocalPlayerFromController())
			{
				Constraint = LP->AspectRatioAxisConstraint;
			}
		}
		const bool bMaintainXFOV =
			((ViewportAspect > 1.0f) && (Constraint == AspectRatio_MajorAxisFOV)) ||
			(Constraint == AspectRatio_MaintainXFOV);
		if (bMaintainXFOV)
		{
			const float HorizFovDeg = CamComp->GetHorizontalFieldOfView();
			const double HalfXRad = FMath::DegreesToRadians(static_cast<double>(HorizFovDeg) * 0.5);
			const double HalfYRad = FMath::Atan(FMath::Tan(HalfXRad) / static_cast<double>(ViewportAspect));
			VertFovDeg = static_cast<float>(FMath::RadiansToDegrees(2.0 * HalfYRad));
		}
	}

	SharedVideoExporter.PublishCameraOverride(
		true,
		BroadcastCamera->GetActorLocation(),
		BroadcastCamera->GetActorQuat(),
		VertFovDeg,
		CameraMode,
		StatusFlags,
		LightPresetByte,
		WxPresetByte,
		EffLightByte,
		EffWxByte);
}

void AFM27LiveBridgeActor::Tick(float DeltaTime)
{
	Super::Tick(DeltaTime);
	if (!bRigInitialized)
	{
		return;
	}

	const bool bNowExporting = SharedVideoExporter.IsActivelyExporting();
	if (bNowExporting && !bAppliedInitialExportCameraMode && !bReplayOn)
	{
		bAppliedInitialExportCameraMode = true;
		CameraMode = 1;
		bUseFM27LiveCamera = true;
	}
	CameraControls = SharedVideoExporter.ReadCameraControls();
	ProcessSharedVideoCommands();
	UpdateStoredLightIfDue();
	if (bReplayOn)
	{
		ShowLivePeople();
	}
	else
	{
		UpdateFreeCameraFromPanel(DeltaTime);
	}

	if (SkyCaptureAgainIn > 0 && --SkyCaptureAgainIn == 0)
	{
		RefreshSkyAndReflections();
	}

	bIsInsideActorTick = true;
	PumpRealFaceLoads();
	bIsInsideActorTick = false;

	const double NowSec = FPlatformTime::Seconds();
	if (!Reader.IsConnected())
	{
		DrawEverything();	// the free camera still moves
		UpdateGoalNets(DeltaTime);
		UpdateCornerFlags();
		UpdateCrowdAtmosphere(DeltaTime);
		UpdateReactiveStadiumSystems(DeltaTime);
		if (NetImpactPower > 0.0f)
		{
			const double Elapsed = NowSec - NetImpactTimeSec;
			if (Elapsed > 1.8)
			{
				NetImpactPower = 0.0f;
				UpdateGoalNetImpactMaterial(NetImpactPosCm, NetImpactDirCm, 0.0f, 0.0f);
			}
			else if (Elapsed >= 0.0)
			{
				const float Decay = static_cast<float>(FMath::Exp(-3.5 * Elapsed));
				const float Phase = static_cast<float>(18.0 * Elapsed);
				const float Strength = NetImpactPower * Decay * (0.65f + 0.35f * FMath::Cos(Phase));
				UpdateGoalNetImpactMaterial(NetImpactPosCm, NetImpactDirCm, Phase, Strength);
			}
		}
		if ((NowSec - LastConnectAttemptSec) < 0.5)
		{
			PublishSharedVideoCameraState();
			return;
		}
		LastConnectAttemptSec = NowSec;
	}

	bIsInsideActorTick = true;
	PollAndApplyNow(DeltaTime);
	bIsInsideActorTick = false;
	UpdateStoredLightIfDue();

	if (bReplayOn)
	{
		TickReplay(DeltaTime);
	}
	else
	{
		// Render-rate post-pass: blend the two latest data-frame snapshots (runs after any ApplyFrame above)
		TickPoseInterpolation();
		if (bHasLastSlot)
		{
			UpdateBreathVapor(DeltaTime);	// after it, so that the breath leaves the mouth that is drawn
		}
	}
	UpdateShirtSwing();		// after the poses, in the match and in its replay
	UpdateShirtArms();
	UpdateGoalNets(DeltaTime);
	UpdateCornerFlags();
	UpdateOfficialsKit();
	UpdateOfficialsFlags();
	UpdateTacticLines();
	UpdateDrone();
	UpdateLampGlow();
	UpdateSunFlare();
	UpdateSnowLight();
	RecordReplayPicture();
	PauseOffscreenPoses();
	ChoosePlayerLods();
	UpdateTurfShellLayers();
	UpdateLampContact();
	UpdateSunShadow();
	UpdatePlayerShade();
	FlushDeferredBallEvents();
	PublishSharedVideoCameraState();
}

// Half the picture's width and height at distance 1. The engine keeps the camera's vertical angle and lets the width follow the
// window. False when the picture doesn't come from our camera, or in the editor.
bool AFM27LiveBridgeActor::GetViewHalfSize(double& OutTanH, double& OutTanV, FVector2D& OutPixels) const
{
	const UWorld* World = GetWorld();
	const APlayerController* PC = World && World->IsGameWorld() ? World->GetFirstPlayerController() : nullptr;
	const UCineCameraComponent* Cam = IsValid(BroadcastCamera) ? BroadcastCamera->GetCineCameraComponent() : nullptr;
	if (!Cam || !PC || PC->GetViewTarget() != BroadcastCamera || !World->GetGameViewport())
	{
		return false;
	}
	World->GetGameViewport()->GetViewportSize(OutPixels);
	if (OutPixels.X < 1.0 || OutPixels.Y < 1.0)
	{
		return false;
	}
	OutTanV = FMath::Tan(FMath::DegreesToRadians(0.5 * Cam->FieldOfView)) / FMath::Max(Cam->AspectRatio, 0.1f);
	OutTanH = OutTanV * OutPixels.X / OutPixels.Y;
	return true;
}

// False when a ball of radius R around P, seen from the camera, is outside the picture.
static bool MayBeInPicture(const FVector& P, double R, double TanH, double TanV)
{
	return P.X >= -R
		&& FMath::Abs(P.Y) <= FMath::Max(P.X, 0.0) * TanH + R * FMath::Sqrt(1.0 + TanH * TanH)
		&& FMath::Abs(P.Z) <= FMath::Max(P.X, 0.0) * TanV + R * FMath::Sqrt(1.0 + TanV * TanV);
}

bool AFM27LiveBridgeActor::IsInPicture(const FVector& Where, double RadiusCm, double& OutPixels) const
{
	double TanH = 1.0;
	double TanV = 1.0;
	FVector2D Pixels(1.0, 1.0);
	OutPixels = UE_BIG_NUMBER;
	if (!GetViewHalfSize(TanH, TanV, Pixels))
	{
		return true;
	}
	const FVector P = BroadcastCamera->GetCineCameraComponent()->GetComponentTransform().InverseTransformPositionNoScale(Where);
	OutPixels = RadiusCm * Pixels.Y / (TanV * FMath::Max(P.X, 1.0));
	return MayBeInPicture(P, RadiusCm, TanH, TanV);
}

static TAutoConsoleVariable<int32> CVarFM27PlayerLods(
	TEXT("r.FM27.PlayerLods"), 1,
	TEXT("1 = draw players with fewer triangles the smaller they are in the picture, 0 = always all triangles."));

// A body has 46,000 points, about ten for each pixel it covers from the TV camera. Versions 1 to 3 have 20,000, 11,000 and 6,000 and are
// used while the player is lower than this many pixels (screenshots compared on 24 Dec 2026).
static constexpr double PlayerLodPixels[] = { 420.0, 230.0, 120.0 };

static TAutoConsoleVariable<int32> CVarFM27SkipUnseen(
	TEXT("r.FM27.SkipUnseen"), 1,
	TEXT("1 = leave out what cannot be seen: the soft glow of skin while all players are small, mirror images while they are small and the ")
	TEXT("pitch has no puddles, and the clouds while no sky can be in the picture, 0 = always draw them."));

// The glow of skin reaches about 1 cm. While the tallest player is lower than this many pixels, that is less than two pixels and nobody
// sees it (players of up to 300 pixels compared at four times the size, 24 Dec 2026).
static constexpr double SkinGlowPixels = 320.0;

void AFM27LiveBridgeActor::ChoosePlayerLods()
{
	double TanH = 1.0;
	double TanV = 1.0;
	FVector2D Pixels(1.0, 1.0);
	const bool bChoose = CVarFM27PlayerLods.GetValueOnGameThread() != 0;
	const bool bKnownView = GetViewHalfSize(TanH, TanV, Pixels);
	const FTransform CamXf = bKnownView ? BroadcastCamera->GetCineCameraComponent()->GetComponentTransform() : FTransform::Identity;
	double TallestPixels = 0.0;
	for (UFM27PoseableMeshComponent* PoseComp : EntityPoseComps)
	{
		if (!PoseComp)
		{
			continue;
		}
		const int32 Current = PoseComp->GetPredictedLODLevel();
		int32 Wanted = 0;
		if (bKnownView)
		{
			const FVector P = CamXf.InverseTransformPositionNoScale(PoseComp->Bounds.Origin);
			const double HeightPixels = 185.0 * 0.5 * Pixels.Y / (TanV * FMath::Max(P.X, 1.0));
			const AActor* Person = PoseComp->GetOwner();
			if (Person && !Person->IsHidden() && MayBeInPicture(P, PoseComp->Bounds.SphereRadius, TanH, TanV))
			{
				TallestPixels = FMath::Max(TallestPixels, HeightPixels);
			}
			while (bChoose && Wanted < UE_ARRAY_COUNT(PlayerLodPixels) && HeightPixels < PlayerLodPixels[Wanted] * (Current > Wanted ? 1.0 : 0.92))
			{
				++Wanted;
			}
		}
		// The engine counts forced versions from 1 and limits them to those the body has.
		PoseComp->SetForcedLOD(Wanted + 1);
		if (PoseComp->UpdateLODStatus())
		{
			PoseComp->MarkRenderDynamicDataDirty();
		}
	}
	SkipUnseenEffects(bKnownView && Reader.IsConnected(), CamXf, TanH, TanV, TallestPixels);
}

void AFM27LiveBridgeActor::SkipUnseenEffects(bool bKnownView, const FTransform& CamXf, double TanH, double TanV, double TallestPixels)
{
	if (!bKnownView || CVarFM27SkipUnseen.GetValueOnGameThread() == 0)
	{
		DrawEverything();
		return;
	}
	const bool bSkipGlow = TallestPixels < SkinGlowPixels * (bSkipSkinGlow ? 1.0 : 0.92);
	if (bSkipGlow != bSkipSkinGlow)
	{
		bSkipSkinGlow = bSkipGlow;
		SetSkinGlow(!bSkipGlow);
	}
	// Clouds are above the horizon. They come back while the highest corner of the picture is still about 5 degrees below it, because
	// they need a few frames to build up.
	const double TopZ = CamXf.GetUnitAxis(EAxis::X).Z + TanV * FMath::Abs(CamXf.GetUnitAxis(EAxis::Z).Z) + TanH * FMath::Abs(CamXf.GetUnitAxis(EAxis::Y).Z);
	FEngineShowFlags& Show = GetWorld()->GetGameViewport()->EngineShowFlags;
	Show.SetCloud(TopZ > -0.1);
	// The pitch material starts its puddles at a wetness of 0.3. Boards, boots and eyes mirror a little too, but only up close.
	Show.SetScreenSpaceReflections(!bSkipSkinGlow || LastEffectiveWetness > 0.3f);
}

void AFM27LiveBridgeActor::DrawEverything()
{
	if (bSkipSkinGlow)
	{
		bSkipSkinGlow = false;
		SetSkinGlow(true);
	}
	const UWorld* World = GetWorld();
	if (UGameViewportClient* Viewport = World && World->IsGameWorld() ? World->GetGameViewport() : nullptr)
	{
		Viewport->EngineShowFlags.SetCloud(true);
		Viewport->EngineShowFlags.SetScreenSpaceReflections(true);
	}
}

// Players outside the picture keep their last pose on the GPU. The bone data of all 35 people and their heads is more than a
// slow PCIe slot carries in time.
void AFM27LiveBridgeActor::PauseOffscreenPoses()
{
	// Room for a shadow that reaches into the picture: 8.5 m for a player in the corner farthest from a floodlight.
	static constexpr double MarginCm = 1200.0;
	double TanH = 1.0;
	double TanV = 1.0;
	FVector2D Pixels;
	const bool bCanPause = !Drone.IsValid() && GetViewHalfSize(TanH, TanV, Pixels);	// the drone sees them all
	const FTransform CamXf = bCanPause ? BroadcastCamera->GetCineCameraComponent()->GetComponentTransform() : FTransform::Identity;
	for (int32 i = 0; i < EntityPoseComps.Num(); ++i)
	{
		UFM27PoseableMeshComponent* PoseComp = EntityPoseComps[i];
		if (!PoseComp)
		{
			continue;
		}
		bool bPause = false;
		if (bCanPause)
		{
			const FVector P = CamXf.InverseTransformPositionNoScale(PoseComp->Bounds.Origin);
			const double R = PoseComp->Bounds.SphereRadius + MarginCm;
			bPause = !MayBeInPicture(P, R, TanH, TanV);
		}
		PoseComp->SetRenderPosePaused(bPause);
		if (UFM27FaceMeshComponent* FaceComp = EntityRealFaceComps.IsValidIndex(i) ? Cast<UFM27FaceMeshComponent>(EntityRealFaceComps[i]) : nullptr)
		{
			FaceComp->SetRenderPosePaused(bPause);
		}
	}
}

bool AFM27LiveBridgeActor::ShouldDeferBallEvents() const
{
	const UWorld* World = GetWorld();
	return bEnablePoseInterpolation && World && World->IsGameWorld();
}

FVector AFM27LiveBridgeActor::GetCameraBallPosCm(bool bFrameJustApplied) const
{
	// Camera tracks the drawn (interpolated) ball in game worlds; editor/harness runs keep the raw data-frame ball
	if (!ShouldDeferBallEvents() || !bInterpBallHasPrev || !bInterpBallHasCurr)
	{
		return LatestBallPosCm;
	}
	const double Alpha = (bFrameJustApplied && !Reader.IsEvenMotion()) ? 0.0 : GetBlendAlpha();
	return FMath::Lerp(InterpBallPrevPos, InterpBallCurrPos, Alpha);
}

void AFM27LiveBridgeActor::FlushDeferredBallEvents()
{
	if (DeferredBallEvents.IsEmpty())
	{
		return;
	}
	const bool bFlushAll = !ShouldDeferBallEvents();
	const double NowSec = Reader.IsEvenMotion() ? PlaySec : FPlatformTime::Seconds();
	TArray<FFM27DeferredBallEvent> Due;
	for (int32 k = DeferredBallEvents.Num() - 1; k >= 0; --k)
	{
		if (bFlushAll || DeferredBallEvents[k].FireAtSec <= NowSec)
		{
			Due.Insert(DeferredBallEvents[k], 0);
			DeferredBallEvents.RemoveAt(k);
		}
	}
	for (const FFM27DeferredBallEvent& Ev : Due)
	{
		if (Ev.ContactId == 0)
		{
			TriggerGoalNetImpactForTest(Ev.PosCm, Ev.Vec);
		}
		else
		{
			TriggerBallContactForTest(Ev.ContactId, Ev.PosCm, Ev.Vec);
		}
	}
}

void AFM27LiveBridgeActor::StoreInterpSnapshot(
	int32 EntityIndex,
	const FVector& RootPosCm,
	const FQuat& RootRot,
	float UeScale,
	const FTransform* LocalTransforms,
	bool bFemaleRig,
	bool bTeleport)
{
	if (EntityInterpCurr.Num() != static_cast<int32>(FM27_MAX_ENTITIES) || EntityInterpPrev.Num() != static_cast<int32>(FM27_MAX_ENTITIES))
	{
		EntityInterpCurr.SetNum(static_cast<int32>(FM27_MAX_ENTITIES));
		EntityInterpPrev.SetNum(static_cast<int32>(FM27_MAX_ENTITIES));
	}
	if (!EntityInterpCurr.IsValidIndex(EntityIndex) || !LocalTransforms)
	{
		return;
	}
	FFM27InterpPose& Curr = EntityInterpCurr[EntityIndex];
	FFM27InterpPose& Prev = EntityInterpPrev[EntityIndex];
	if (Curr.bValid)
	{
		Prev = Curr;
	}
	Curr.bValid = true;
	Curr.bFemaleRig = bFemaleRig;
	Curr.UeScale = UeScale;
	Curr.RootPosCm = RootPosCm;
	Curr.RootRot = RootRot;
	for (int32 b = 0; b < FM27_MANNY_BODY_BONE_COUNT; ++b)
	{
		Curr.Local[b] = LocalTransforms[b];
	}
	// Teleports, first frames and jumps over 3 m must not be blended across: hold the new pose in both slots
	if (!Prev.bValid || bTeleport || FVector::Dist(Prev.RootPosCm, Curr.RootPosCm) > 300.0)
	{
		Prev = Curr;
	}
}

static FQuat SlerpShortest(const FQuat& Q0, const FQuat& Q1, double T)
{
	const FQuat Q1Near = ((Q0 | Q1) < 0.0) ? FQuat(-Q1.X, -Q1.Y, -Q1.Z, -Q1.W) : Q1;
	return FQuat::Slerp(Q0, Q1Near, T).GetNormalized();
}

/** Everybody between two poses, for the match and for its replay */
void AFM27LiveBridgeActor::BlendPoses(const TArray<FFM27InterpPose>& Prev, const TArray<FFM27InterpPose>& Curr, double Alpha)
{
	const double A = FMath::Clamp(Alpha, 0.0, 1.0);
	if (Curr.Num() == static_cast<int32>(FM27_MAX_ENTITIES) && Prev.Num() == static_cast<int32>(FM27_MAX_ENTITIES))
	{
		FTransform Blend[FM27_MANNY_BODY_BONE_COUNT];
		for (int32 i = 0; i < static_cast<int32>(FM27_MAX_ENTITIES); ++i)
		{
			const FFM27InterpPose& P = Prev[i];
			const FFM27InterpPose& C = Curr[i];
			if (!P.bValid || !C.bValid || !EntityActors.IsValidIndex(i) || !EntityPoseComps.IsValidIndex(i))
			{
				continue;
			}
			AActor* Act = EntityActors[i];
			UFM27PoseableMeshComponent* PoseComp = EntityPoseComps[i];
			if (!IsValid(Act) || !IsValid(PoseComp) || Act->IsHidden())
			{
				continue;
			}
			if (A >= 1.0 && EntityInterpAppliedAlpha[i] >= 1.0f)
			{
				continue; // already showing the latest data frame
			}

			FVector Loc;
			FQuat Rot;
			double Scale;
			if (A <= 0.0)
			{
				Loc = P.RootPosCm; Rot = P.RootRot; Scale = P.UeScale;
				for (int32 b = 0; b < FM27_MANNY_BODY_BONE_COUNT; ++b) { Blend[b] = P.Local[b]; }
			}
			else if (A >= 1.0)
			{
				Loc = C.RootPosCm; Rot = C.RootRot; Scale = C.UeScale;
				for (int32 b = 0; b < FM27_MANNY_BODY_BONE_COUNT; ++b) { Blend[b] = C.Local[b]; }
			}
			else
			{
				Loc = FMath::Lerp(P.RootPosCm, C.RootPosCm, A);
				Rot = SlerpShortest(P.RootRot, C.RootRot, A);
				Scale = FMath::Lerp(static_cast<double>(P.UeScale), static_cast<double>(C.UeScale), A);
				for (int32 b = 0; b < FM27_MANNY_BODY_BONE_COUNT; ++b)
				{
					Blend[b] = FTransform(
						SlerpShortest(P.Local[b].GetRotation(), C.Local[b].GetRotation(), A),
						FMath::Lerp(P.Local[b].GetTranslation(), C.Local[b].GetTranslation(), A),
						FMath::Lerp(P.Local[b].GetScale3D(), C.Local[b].GetScale3D(), A));
				}
			}

			const FFM27Retargeter& ActiveRetargeter = C.bFemaleRig ? FemaleRetargeter : Retargeter;
			Act->SetActorLocationAndRotation(Loc, Rot, false);
			const FVector NewScale(Scale, Scale, Scale);
			if (!Act->GetActorScale3D().Equals(NewScale, 1.0e-5))
			{
				Act->SetActorScale3D(NewScale);
			}
			PoseComp->ApplyMappedLocalTransforms(ActiveRetargeter.GetMannyBoneIndices(), Blend, FM27_MANNY_BODY_BONE_COUNT, true);
			if (EntityMountedRealFaceId[i] > 0 && EntityRealFaceComps.IsValidIndex(i))
			{
				// Same follower refresh as ApplyFrame: UPoseableMeshComponent does not refresh its followers
				if (USkeletalMeshComponent* RealFaceComp = EntityRealFaceComps[i])
				{
					RealFaceComp->UpdateComponentToWorld();
					RealFaceComp->UpdateBounds();
					RealFaceComp->MarkRenderTransformDirty();
					RealFaceComp->MarkRenderDynamicDataDirty();
				}
			}
			EntityInterpAppliedAlpha[i] = static_cast<float>(A);
		}
	}
}

void AFM27LiveBridgeActor::ApplyInterpolatedPoses(double Alpha)
{
	const double A = FMath::Clamp(Alpha, 0.0, 1.0);
	BlendPoses(EntityInterpPrev, EntityInterpCurr, A);
	if (IsValid(BallActor) && !BallActor->IsHidden() && bInterpBallHasPrev && bInterpBallHasCurr
		&& !(A >= 1.0 && InterpBallAppliedAlpha >= 1.0f))
	{
		const FVector BallLoc = FMath::Lerp(InterpBallPrevPos, InterpBallCurrPos, A);
		const FQuat BallRot = (A <= 0.0) ? InterpBallPrevRot : ((A >= 1.0) ? InterpBallCurrRot : SlerpShortest(InterpBallPrevRot, InterpBallCurrRot, A));
		BallActor->SetActorLocationAndRotation(BallLoc, BallRot, false);
		InterpBallAppliedAlpha = static_cast<float>(A);
	}
	DrawHeldBall();
}

void AFM27LiveBridgeActor::TickPoseInterpolation()
{
	if (!bEnablePoseInterpolation || !bHasInterpArrival)
	{
		return;
	}
	const double Alpha = GetBlendAlpha();
	ApplyInterpolatedPoses(Alpha);
	if (CVarFM27MotionLog.GetValueOnGameThread() != 0)
	{
		const FVector Ball = IsValid(BallActor) ? BallActor->GetActorLocation() : FVector::ZeroVector;
		const FVector Cam = IsValid(BroadcastCamera) ? BroadcastCamera->GetActorLocation() : FVector::ZeroVector;
		UE_LOG(LogFM27LiveBridge, Display, TEXT("[Motion] %.6f %.6f %llu %.3f ball %.2f %.2f %.2f cam %.2f %.2f %.2f delay %.1f"), PlaySec,
			FMath::Lerp(static_cast<double>(NetPrevMatchTime), static_cast<double>(NetCurrMatchTime), Alpha), LastAppliedFrameSeq, Alpha,
			Ball.X, Ball.Y, Ball.Z, Cam.X, Cam.Y, Cam.Z, Reader.GetPacer().GetDelaySec() * 1000.0);
	}
}

// How far the picture has come from the frame before to the latest applied one, 0 to 1.
double AFM27LiveBridgeActor::GetBlendAlpha() const
{
	if (Reader.IsEvenMotion())
	{
		return Reader.GetPacer().Blend(InterpFromFrameSeq, LastAppliedFrameSeq, PlaySec);
	}
	return FMath::Clamp((FPlatformTime::Seconds() - InterpCurrFrameArrivalSec) / FMath::Max(InterpFrameIntervalSec, 1.0e-3), 0.0, 1.0);
}

void AFM27LiveBridgeActor::StoreCameraFrame(const FFM27FrameSlot& Slot, bool bCut)
{
	if ((Slot.FrameFlags & EFM27FrameFlags::CameraValid) == 0u)
	{
		bInterpHasCamera = false;
		return;
	}
	const FFM27CameraState& New = Slot.Camera;
	const FFM27CameraState& Old = InterpCurrCamera;
	// More than this in one frame is a cut to another view, which must not be blended (same limits as fm27_camera.py).
	bCut = bCut || !bInterpHasCamera
		|| FVector::Dist(FFM27Retargeter::UnityPosToUE5Cm(New.Pos), FFM27Retargeter::UnityPosToUE5Cm(Old.Pos)) > 300.0
		|| FMath::RadiansToDegrees(FFM27Retargeter::UnityQuatToUE5(New.Rot).AngularDistance(FFM27Retargeter::UnityQuatToUE5(Old.Rot))) > 25.0
		|| FMath::Abs(New.VertFovDeg - Old.VertFovDeg) > 15.0f;
	InterpPrevCamera = bCut ? New : Old;
	InterpCurrCamera = New;
	bInterpHasCamera = true;
}

void AFM27LiveBridgeActor::BlendCameras(const FFM27CameraState& From, const FFM27CameraState& To, float Alpha, FFM27CameraState& Out)
{
	float Dot = 0.0f;
	for (int32 k = 0; k < 4; ++k)
	{
		Dot += From.Rot[k] * To.Rot[k];
	}
	for (int32 k = 0; k < 3; ++k)
	{
		Out.Pos[k] = FMath::Lerp(From.Pos[k], To.Pos[k], Alpha);
	}
	for (int32 k = 0; k < 4; ++k)
	{
		Out.Rot[k] = FMath::Lerp(Dot < 0.0f ? -From.Rot[k] : From.Rot[k], To.Rot[k], Alpha);
	}
	Out.VertFovDeg = FMath::Lerp(From.VertFovDeg, To.VertFovDeg, Alpha);
}

// FM27's own camera at the moment the picture shows, so that it moves along with the players.
FFM27CameraState AFM27LiveBridgeActor::GetBlendedCamera(const FFM27FrameSlot& Slot) const
{
	FFM27CameraState Camera = Slot.Camera;
	if (Reader.IsEvenMotion() && bInterpHasCamera && Slot.FrameSeq == LastAppliedFrameSeq)
	{
		BlendCameras(InterpPrevCamera, InterpCurrCamera, static_cast<float>(GetBlendAlpha()), Camera);
	}
	return Camera;
}

void AFM27LiveBridgeActor::ToggleCameraMode()
{
	if (bReplayOn)
	{
		return;	// it has its own cameras
	}
	CameraMode = (CameraMode + 1 < GetCameraModeCount()) ? CameraMode + 1 : 0;
	StartMoreCameras();
	bUseFM27LiveCamera = (CameraMode == 1);
	if (CameraMode == 2 && BroadcastCamera)
	{
		UpdateStadiumRoofCutawayMpc(false);
		FreeCamLoc = BroadcastCamera->GetActorLocation();
		FreeCamRot = BroadcastCamera->GetActorRotation();
		FreeCamRot.Roll = 0.0;
		if (UCineCameraComponent* CamComp = BroadcastCamera->GetCineCameraComponent())
		{
			FreeCamFocalMm = FMath::Clamp(CamComp->CurrentFocalLength, 12.0f, 150.0f);
		}
	}
	else if (CameraMode != 1 && BroadcastCamera)
	{
		if (UCineCameraComponent* CamComp = BroadcastCamera->GetCineCameraComponent())
		{
			CamComp->SetCurrentFocalLength(BroadcastFocalMm);
		}
	}
	if (bHasLastSlot && LastAppliedSlot.IsValid())
	{
		UpdateBroadcastCamera(*LastAppliedSlot, LatestBallPosCm, 0.016667f);
	}
	else if (BroadcastCamera)
	{
		FFM27FrameSlot Dummy{};
		UpdateBroadcastCamera(Dummy, LatestBallPosCm, 0.016667f);
	}
	UpdateTurfClumpGrid(GetTurfClumpFocusPos(), false);
	RefreshHudStatusString((bHasLastSlot && LastAppliedSlot.IsValid()) ? LastAppliedSlot.Get() : nullptr);
}

void AFM27LiveBridgeActor::ToggleOfficials()
{
	bShowOfficials = !bShowOfficials;
	if (bHasLastSlot && LastAppliedSlot.IsValid() && Reader.HasValidMeta())
	{
		ApplyFrame(*LastAppliedSlot, Reader.GetCachedMeta(), 0.016667f);
	}
	RefreshHudStatusString((bHasLastSlot && LastAppliedSlot.IsValid()) ? LastAppliedSlot.Get() : nullptr);
}

void AFM27LiveBridgeActor::ToggleHud()
{
	bShowHud = !bShowHud;
}
