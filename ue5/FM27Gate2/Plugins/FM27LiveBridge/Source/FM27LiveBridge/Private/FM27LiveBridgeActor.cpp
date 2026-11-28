#include "FM27LiveBridgeActor.h"
#include "FM27LiveBridgeModule.h"
#include "FM27PoseableMeshComponent.h"

#include "CineCameraActor.h"
#include "CineCameraComponent.h"
#include "Engine/SkeletalMesh.h"
#include "Engine/World.h"
#include "EngineUtils.h"
#include "GameFramework/PlayerController.h"
#include "HAL/PlatformTime.h"
#include "Materials/Material.h"
#include "Materials/MaterialInstanceDynamic.h"
#include "Materials/MaterialInterface.h"
#include "RenderingThread.h"
#if WITH_EDITOR
#include "AssetCompilingManager.h"
#include "ShaderCompiler.h"
#endif

namespace
{
	FLinearColor SrgbFloatsToLinearColor(const float Rgba[4])
	{
		auto ToLin = [](float C) -> float
		{
			const float Clamped = FMath::Clamp(C, 0.0f, 1.0f);
			return FMath::Pow(Clamped, 2.2f);
		};
		return FLinearColor(ToLin(Rgba[0]), ToLin(Rgba[1]), ToLin(Rgba[2]), 1.0f);
	}
}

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
	}
}

void AFM27LiveBridgeActor::BeginPlay()
{
	Super::BeginPlay();
	InitializeLiveRig();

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

void AFM27LiveBridgeActor::EndPlay(const EEndPlayReason::Type EndPlayReason)
{
	Reader.Disconnect();
	DestroySpawnedPlayers();
	Super::EndPlay(EndPlayReason);
}

void AFM27LiveBridgeActor::DestroySpawnedPlayers()
{
	for (AActor* Act : EntityActors)
	{
		if (IsValid(Act))
		{
			Act->Destroy();
		}
	}
	EntityActors.Empty();
	EntityPoseComps.Empty();
	bRigInitialized = false;
}

void AFM27LiveBridgeActor::EnsureSceneActorsBound()
{
	UWorld* World = GetWorld();
	if (!World)
	{
		return;
	}

	if (!BallActor)
	{
		for (TActorIterator<AActor> It(World); It; ++It)
		{
			if (It->GetActorLabel() == TEXT("MatchBall") || It->GetName().StartsWith(TEXT("MatchBall")))
			{
				BallActor = *It;
				break;
			}
		}
	}
	if (BallActor && BallActor->GetRootComponent())
	{
		BallActor->GetRootComponent()->SetMobility(EComponentMobility::Movable);
	}

	if (!BroadcastCamera)
	{
		for (TActorIterator<ACineCameraActor> It(World); It; ++It)
		{
			if (It->GetActorLabel() == TEXT("BroadcastCamera") || It->GetName().StartsWith(TEXT("BroadcastCamera")))
			{
				BroadcastCamera = *It;
				break;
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
	}

	if (BroadcastCamera)
	{
		if (UCineCameraComponent* CamComp = BroadcastCamera->GetCineCameraComponent())
		{
			FCameraFilmbackSettings Filmback = CamComp->Filmback;
			Filmback.SensorWidth = 36.0f;
			Filmback.SensorHeight = 20.25f;
			CamComp->SetFilmback(Filmback);
			CamComp->SetCurrentFocalLength(48.0f);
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

	if (!PlayerMeshAsset)
	{
		PlayerMeshAsset = LoadObject<USkeletalMesh>(nullptr, TEXT("/Game/Characters/Mannequins/Meshes/SKM_Manny_Simple.SKM_Manny_Simple"));
	}
	if (!KitBaseMaterial)
	{
		KitBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate2/Materials/M_Gate2_Solid.M_Gate2_Solid"));
	}
	if (UMaterial* BaseMat = KitBaseMaterial ? KitBaseMaterial->GetMaterial() : nullptr)
	{
		BaseMat->CheckMaterialUsage(MATUSAGE_SkeletalMesh);
#if WITH_EDITOR
		BaseMat->ForceRecompileForRendering(EMaterialShaderPrecompileMode::Default);
		FAssetCompilingManager::Get().FinishAllCompilation();
		if (GShaderCompilingManager)
		{
			GShaderCompilingManager->FinishAllCompilation();
		}
		FlushRenderingCommands();
#endif
	}
	if (!PlayerMeshAsset)
	{
		UE_LOG(LogFM27LiveBridge, Error, TEXT("Failed to load SKM_Manny_Simple"));
		return false;
	}
	if (!Retargeter.InitializeFromSkeletalMesh(PlayerMeshAsset))
	{
		UE_LOG(LogFM27LiveBridge, Error, TEXT("FFM27Retargeter initialization failed"));
		return false;
	}

	EnsureSceneActorsBound();

	// Create 5 dynamic material pairs (HomeOut, HomeGK, AwayOut, AwayGK, Official).
	KitShortsMats.SetNum(5);
	KitShirtMats.SetNum(5);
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
				KitShortsMats[k]->SetScalarParameterValue(TEXT("Roughness"), 0.68f);
			}
			if (KitShirtMats[k])
			{
				KitShirtMats[k]->SetVectorParameterValue(TEXT("BaseColor"), Defaults[k][1]);
				KitShirtMats[k]->SetScalarParameterValue(TEXT("Roughness"), 0.62f);
			}
		}
	}

	if (EntityActors.Num() != static_cast<int32>(FM27_MAX_ENTITIES))
	{
		DestroySpawnedPlayers();
		EntityActors.Reserve(FM27_MAX_ENTITIES);
		EntityPoseComps.Reserve(FM27_MAX_ENTITIES);

		FActorSpawnParameters SpawnParams;
		SpawnParams.ObjectFlags |= RF_Transient;
		SpawnParams.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;

		for (uint32 i = 0; i < FM27_MAX_ENTITIES; ++i)
		{
			AActor* Act = World->SpawnActor<AActor>(AActor::StaticClass(), FVector::ZeroVector, FRotator::ZeroRotator, SpawnParams);
			USceneComponent* RootComp = NewObject<USceneComponent>(Act, TEXT("RootScene"));
			Act->SetRootComponent(RootComp);
			RootComp->RegisterComponent();

			UFM27PoseableMeshComponent* PoseComp = NewObject<UFM27PoseableMeshComponent>(Act, TEXT("LivePoseMesh"));
			PoseComp->SetupAttachment(RootComp);
			PoseComp->SetSkinnedAssetAndUpdate(PlayerMeshAsset, true);
			PoseComp->SetRelativeRotation(FRotator(0.0, -90.0, 0.0));
			PoseComp->SetCastShadow(true);
			PoseComp->SetCollisionEnabled(ECollisionEnabled::NoCollision);
			PoseComp->PrimaryComponentTick.bCanEverTick = false;
			if (KitShortsMats.Num() > 0 && KitShortsMats[0] && KitShirtMats[0])
			{
				PoseComp->SetMaterial(0, KitShortsMats[0]);
				PoseComp->SetMaterial(1, KitShirtMats[0]);
			}
			PoseComp->RegisterComponent();

			Act->SetActorHiddenInGame(true);
			EntityActors.Add(Act);
			EntityPoseComps.Add(PoseComp);
			EntityPoseStates[i].Reset();
			EntityLastUniqueIds[i] = -1;
			EntityLastKitPair[i] = -1;
		}
	}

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
	RefreshHudStatusString(nullptr);
	return true;
}

void AFM27LiveBridgeActor::HideAllEntities()
{
	for (int32 i = 0; i < EntityActors.Num(); ++i)
	{
		if (IsValid(EntityActors[i]))
		{
			EntityActors[i]->SetActorHiddenInGame(true);
		}
		EntityPoseStates[i].Reset();
	}
	VisibleEntityCount = 0;
}

void AFM27LiveBridgeActor::ApplyKitMetadata(const FFM27MatchMetaBlock& Meta)
{
	auto ApplyBlock = [this](int32 PairIdx, const FFM27KitColorsBlock& Kit)
	{
		if (KitShortsMats.IsValidIndex(PairIdx) && KitShortsMats[PairIdx])
		{
			KitShortsMats[PairIdx]->SetVectorParameterValue(TEXT("BaseColor"), SrgbFloatsToLinearColor(Kit.ShortsBg));
		}
		if (KitShirtMats.IsValidIndex(PairIdx) && KitShirtMats[PairIdx])
		{
			KitShirtMats[PairIdx]->SetVectorParameterValue(TEXT("BaseColor"), SrgbFloatsToLinearColor(Kit.ShirtBg));
		}
	};

	ApplyBlock(0, Meta.HomeOutfield);
	ApplyBlock(1, Meta.HomeGoalkeeper);
	ApplyBlock(2, Meta.AwayOutfield);
	ApplyBlock(3, Meta.AwayGoalkeeper);

	for (uint32 i = 0; i < FM27_MAX_ENTITIES; ++i)
	{
		if (i >= Meta.EntityDescriptorCount || i >= static_cast<uint32>(EntityPoseComps.Num()))
		{
			continue;
		}

		const FFM27EntityDescriptor& Desc = Meta.Entities[i];
		if (Desc.UniqueId != EntityLastUniqueIds[i])
		{
			EntityPoseStates[i].Reset();
			EntityLastUniqueIds[i] = Desc.UniqueId;
		}

		int32 KitIdx = 4; // Official fallback
		if (Desc.Kind == EFM27EntityKindCode::Player)
		{
			const bool bGK = (Desc.Flags & EFM27EntityDescFlags::IsGoalkeeper) != 0;
			if (Desc.TeamIndex == 0)
			{
				KitIdx = bGK ? 1 : 0;
			}
			else if (Desc.TeamIndex == 1)
			{
				KitIdx = bGK ? 3 : 2;
			}
		}

		if (EntityLastKitPair[i] != KitIdx)
		{
			if (UFM27PoseableMeshComponent* PoseComp = EntityPoseComps[i])
			{
				if (KitShortsMats.IsValidIndex(KitIdx) && KitShortsMats[KitIdx] && KitShirtMats[KitIdx])
				{
					PoseComp->SetMaterial(0, KitShortsMats[KitIdx]);
					PoseComp->SetMaterial(1, KitShirtMats[KitIdx]);
					PoseComp->MarkRenderStateDirty();
				}
			}
			EntityLastKitPair[i] = KitIdx;
		}
	}

#if WITH_EDITOR
	if (UWorld* World = GetWorld(); World && !World->IsGameWorld())
	{
		if (GShaderCompilingManager)
		{
			GShaderCompilingManager->FinishAllCompilation();
		}
		World->SendAllEndOfFrameUpdates();
		FlushRenderingCommands();
	}
#endif
}

void AFM27LiveBridgeActor::UpdateBroadcastCamera(const FFM27FrameSlot& Slot, const FVector& BallPosCm, float DeltaTime)
{
	if (!BroadcastCamera)
	{
		return;
	}

	UCineCameraComponent* CamComp = BroadcastCamera->GetCineCameraComponent();

	if (bUseFM27LiveCamera && (Slot.FrameFlags & EFM27FrameFlags::CameraValid) != 0u)
	{
		const FVector CamLoc = FFM27Retargeter::UnityPosToUE5Cm(Slot.Camera.Pos);
		const FQuat CamQuat = FFM27Retargeter::UnityQuatToUE5(Slot.Camera.Rot);
		BroadcastCamera->SetActorLocationAndRotation(CamLoc, CamQuat, false);
		if (CamComp)
		{
			const float ClampedFovDeg = FMath::Clamp(Slot.Camera.VertFovDeg, 10.0f, 100.0f);
			const float HalfRad = FMath::DegreesToRadians(ClampedFovDeg * 0.5f);
			const float SensorH = FMath::Max(1.0f, CamComp->Filmback.SensorHeight);
			const float FocalMm = SensorH / (2.0f * FMath::Tan(HalfRad));
			CamComp->SetCurrentFocalLength(FMath::Clamp(FocalMm, 8.0f, 300.0f));
		}
		return;
	}

	// Mode 0: Smooth Broadcast TV Camera matching prepare_ue5_bake.py
	const FVector TargetGoal(BallPosCm.X, BallPosCm.Y, 100.0);
	if (!bHasSmoothTarget || FVector::Dist(TargetGoal, SmoothTargetCm) > 800.0)
	{
		SmoothTargetCm = TargetGoal;
		bHasSmoothTarget = true;
	}
	else
	{
		const double SafeDt = FMath::Clamp(static_cast<double>(DeltaTime), 0.001, 0.1);
		const double Alpha = 1.0 - FMath::Exp(-2.2 * SafeDt);
		SmoothTargetCm = SmoothTargetCm + Alpha * (TargetGoal - SmoothTargetCm);
	}

	const FVector CamPos(
		FMath::Clamp(SmoothTargetCm.X * 0.72, -2900.0, 2900.0),
		-4700.0 + FMath::Clamp(SmoothTargetCm.Y * 0.18, -500.0, 500.0),
		2150.0);
	const FVector LookPt(
		FMath::Clamp(SmoothTargetCm.X * 0.85, -3600.0, 3600.0),
		FMath::Clamp(SmoothTargetCm.Y * 0.45, -1600.0, 1600.0),
		110.0);

	const FRotator CamRot = (LookPt - CamPos).Rotation();
	BroadcastCamera->SetActorLocationAndRotation(CamPos, CamRot, false);
	if (CamComp && FMath::Abs(CamComp->CurrentFocalLength - 48.0f) > 0.05f)
	{
		CamComp->SetCurrentFocalLength(48.0f);
	}
}

void AFM27LiveBridgeActor::ApplyFrame(const FFM27FrameSlot& Slot, const FFM27MatchMetaBlock& Meta, float DeltaTime)
{
	if ((Slot.FrameFlags & EFM27FrameFlags::BallValid) != 0u)
	{
		LatestBallPosCm = FFM27Retargeter::UnityPosToUE5Cm(Slot.Ball.Pos) + FVector(0.0, 0.0, 11.0);
		if (BallActor)
		{
			const FQuat BallQuat = FFM27Retargeter::UnityQuatToUE5(Slot.Ball.Rot);
			BallActor->SetActorLocationAndRotation(LatestBallPosCm, BallQuat, false);
			BallActor->SetActorScale3D(FVector(0.22, 0.22, 0.22));
		}
	}

	const int32* MannyIndices = Retargeter.GetMannyBoneIndices();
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
			if (!Act->IsHidden())
			{
				Act->SetActorHiddenInGame(true);
				EntityPoseStates[i].Reset();
			}
			continue;
		}

		const float HeightScale = (i < Meta.EntityDescriptorCount) ? Meta.Entities[i].HeightScale : 1.0f;
		const float HeightMetres = (i < Meta.EntityDescriptorCount) ? Meta.Entities[i].HeightMetres : 1.8f;

		FVector RootPosCm = FVector::ZeroVector;
		FQuat RootRot = FQuat::Identity;
		float UeScale = 1.0f;
		Retargeter.ConvertEntityFrame(
			EntFrame,
			HeightScale,
			HeightMetres,
			EntityPoseStates[i],
			RootPosCm,
			RootRot,
			UeScale,
			LocalTransforms);

		if (Act->IsHidden())
		{
			Act->SetActorHiddenInGame(false);
		}
		Act->SetActorLocationAndRotation(RootPosCm, RootRot, false);
		Act->SetActorScale3D(FVector(UeScale, UeScale, UeScale));
		PoseComp->ApplyMappedLocalTransforms(MannyIndices, LocalTransforms, FM27_MANNY_BODY_BONE_COUNT, true);
		++NewVisibleCount;
	}

	VisibleEntityCount = NewVisibleCount;
	UpdateBroadcastCamera(Slot, LatestBallPosCm, DeltaTime);
	if (LastAppliedSlot.IsValid())
	{
		FMemory::Memcpy(LastAppliedSlot.Get(), &Slot, sizeof(FFM27FrameSlot));
		bHasLastSlot = true;
	}
}

void AFM27LiveBridgeActor::RefreshHudStatusString(const FFM27FrameSlot* LatestSlot)
{
	if (!Reader.IsConnected())
	{
		CachedHudStatusLine = FString::Printf(TEXT("WAITING | %s"), *SharedMemoryMapName);
		return;
	}

	const TCHAR* CamLabel = bUseFM27LiveCamera ? TEXT("FM27 Live [C]") : TEXT("Broadcast TV [C]");
	if (LatestSlot != nullptr)
	{
		const bool bPaused = (LatestSlot->FrameFlags & EFM27FrameFlags::IsPaused) != 0u;
		const TCHAR* StateTag = bPaused ? TEXT("PAUSED") : TEXT("LIVE");
		CachedHudStatusLine = FString::Printf(
			TEXT("%s | %02d:%02d | %d - %d | %.1f Hz | %d on pitch | %.2f ms | Cam: %s | Officials[O]:%s"),
			StateTag,
			LatestSlot->ClockMinutes,
			LatestSlot->ClockSeconds,
			static_cast<int32>(LatestSlot->HomeGoals),
			static_cast<int32>(LatestSlot->AwayGoals),
			Reader.GetMeasuredHz(),
			VisibleEntityCount,
			LastTickComputeMs,
			CamLabel,
			bShowOfficials ? TEXT("ON") : TEXT("OFF"));
	}
	else
	{
		CachedHudStatusLine = FString::Printf(TEXT("CONNECTED | Awaiting frame | Cam: %s"), CamLabel);
	}
}

bool AFM27LiveBridgeActor::PollAndApplyNow(float DeltaTime)
{
	if (!bRigInitialized && !InitializeLiveRig())
	{
		return false;
	}

	const double StartSec = FPlatformTime::Seconds();

	if (!Reader.IsConnected())
	{
		if (!Reader.TryConnect(*SharedMemoryMapName))
		{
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
	if (!Reader.PollLatest(Header, Slot, bNewFrame, bMetaChanged, bSessionRestarted))
	{
		HideAllEntities();
		bHasLastSlot = false;
		RefreshHudStatusString(nullptr);
		return false;
	}

	LastStreamFlags = Header.StreamFlags;
	if (bSessionRestarted)
	{
		HideAllEntities();
		bHasSmoothTarget = false;
		bHasLastSlot = false;
	}

	if (bMetaChanged && Reader.HasValidMeta())
	{
		ApplyKitMetadata(Reader.GetCachedMeta());
	}

	if (bNewFrame && Reader.HasValidMeta())
	{
		ApplyFrame(Slot, Reader.GetCachedMeta(), DeltaTime);
		if (UWorld* World = GetWorld(); World && !World->IsGameWorld())
		{
			World->SendAllEndOfFrameUpdates();
		}
	}
	else if (bHasLastSlot && LastAppliedSlot.IsValid() && BroadcastCamera && !bUseFM27LiveCamera)
	{
		// Keep camera smoothing continuous during FM27 UI pauses or sub-60Hz periods.
		UpdateBroadcastCamera(*LastAppliedSlot, LatestBallPosCm, DeltaTime);
	}

	LastTickComputeMs = static_cast<float>((FPlatformTime::Seconds() - StartSec) * 1000.0);
	RefreshHudStatusString(bNewFrame ? &Slot : ((bHasLastSlot && LastAppliedSlot.IsValid()) ? LastAppliedSlot.Get() : nullptr));
	return bNewFrame;
}

void AFM27LiveBridgeActor::Tick(float DeltaTime)
{
	Super::Tick(DeltaTime);
	if (!bRigInitialized)
	{
		return;
	}

	const double NowSec = FPlatformTime::Seconds();
	if (!Reader.IsConnected())
	{
		if ((NowSec - LastConnectAttemptSec) < 0.5)
		{
			return;
		}
		LastConnectAttemptSec = NowSec;
	}

	PollAndApplyNow(DeltaTime);
}

void AFM27LiveBridgeActor::ToggleCameraMode()
{
	bUseFM27LiveCamera = !bUseFM27LiveCamera;
	if (!bUseFM27LiveCamera && BroadcastCamera)
	{
		if (UCineCameraComponent* CamComp = BroadcastCamera->GetCineCameraComponent())
		{
			CamComp->SetCurrentFocalLength(48.0f);
		}
	}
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
