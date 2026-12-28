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

// ============================================================================
// Phase 4B: Per-Player Kit/Boot Stains, Sweat Sheen, GPU Kit Flutter & Cold Breath
// ============================================================================

float AFM27LiveBridgeActor::GetEffectiveAmbientTemperatureC() const
{
	if (bHasManualTempOverride)
	{
		return AmbientTemperatureC;
	}
	const float TempC = bFeedHasClimate ? FeedTemperatureC : AmbientTemperatureC;
	if (EffectiveWeatherMode == 5) // Snow preset defaults cold
	{
		return FMath::Min(TempC, 0.5f);
	}
	return TempC;
}

void AFM27LiveBridgeActor::InitializeBreathVapor()
{
	if (IsValid(BreathVaporISM))
	{
		return;
	}
	if (!WeatherParticleMeshAsset)
	{
		WeatherParticleMeshAsset = LoadObject<UStaticMesh>(nullptr, TEXT("/Game/Gate3/Meshes/SM_WeatherParticleQuad.SM_WeatherParticleQuad"));
	}
	if (!TurfMistBaseMaterial)
	{
		TurfMistBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_TurfMist.M_Gate3_TurfMist"));
	}
	if (!WeatherParticleMeshAsset || !TurfMistBaseMaterial)
	{
		return;
	}
	BreathVaporISM = NewObject<UInstancedStaticMeshComponent>(this, TEXT("BreathVaporISM"));
	if (!BreathVaporISM)
	{
		return;
	}
	BreathVaporISM->SetupAttachment(GetRootComponent());
	BreathVaporISM->SetAbsolute(true, true, true);
	BreathVaporISM->SetStaticMesh(WeatherParticleMeshAsset);
	BreathVaporISM->SetMaterial(0, TurfMistBaseMaterial);
	BreathVaporISM->SetNumCustomDataFloats(4);
	BreathVaporISM->SetCollisionEnabled(ECollisionEnabled::NoCollision);
	BreathVaporISM->SetCastShadow(false);
	BreathVaporISM->bReceivesDecals = false;
	BreathVaporISM->bAffectDynamicIndirectLighting = false;
	BreathVaporISM->bVisibleInRayTracing = false;
	BreathVaporISM->SetMobility(EComponentMobility::Movable);
	BreathVaporISM->RegisterComponent();
	BreathParticles.Reserve(MaxBreathParticles);
	bBreathHadInstances = false;
}

namespace
{
	/** How much of each simulated shirt crease set shows: left arm up, right arm up, back bent (0..1 each). */
	FVector3f ShirtFoldWeights(const UFM27PoseableMeshComponent& PoseComp)
	{
		const TArray<FTransform>& Bones = PoseComp.GetComponentSpaceTransforms();
		const auto BonePos = [&PoseComp, &Bones](const FName Name, FVector& Out)
		{
			const int32 Index = PoseComp.GetBoneIndex(Name);
			if (!Bones.IsValidIndex(Index))
			{
				return false;
			}
			Out = Bones[Index].GetLocation();
			return true;
		};
		static const FName Pelvis(TEXT("pelvis")), Neck(TEXT("neck_01"));
		static const FName UpperL(TEXT("upperarm_l")), LowerL(TEXT("lowerarm_l")), UpperR(TEXT("upperarm_r")), LowerR(TEXT("lowerarm_r"));
		FVector P, N, UL, LL, UR, LR;
		if (!BonePos(Pelvis, P) || !BonePos(Neck, N) || !BonePos(UpperL, UL) || !BonePos(LowerL, LL) || !BonePos(UpperR, UR) || !BonePos(LowerR, LR))
		{
			return FVector3f::ZeroVector;
		}
		const FVector Up = (N - P).GetSafeNormal();
		// Arm angle from hanging straight down: about 20 degrees in the neutral crease set, 108 in the raised one.
		const auto Raise = [&Up](const FVector& Shoulder, const FVector& Elbow)
		{
			const float Deg = FMath::RadiansToDegrees(FMath::Acos(FMath::Clamp(FVector::DotProduct((Elbow - Shoulder).GetSafeNormal(), -Up), -1.0, 1.0)));
			return FMath::SmoothStep(30.0f, 95.0f, Deg);
		};
		const float LeanDeg = FMath::RadiansToDegrees(FMath::Acos(FMath::Clamp(Up.Z, -1.0, 1.0)));
		return FVector3f(Raise(UL, LL), Raise(UR, LR), FMath::SmoothStep(12.0f, 42.0f, LeanDeg));
	}

	/** 0 = thighs side by side, as in the body the shade between the legs was measured on, 1 = wide apart */
	float LegsApart(const UFM27PoseableMeshComponent& PoseComp)
	{
		static const FName Names[4] = { TEXT("thigh_l"), TEXT("calf_l"), TEXT("thigh_r"), TEXT("calf_r") };
		const TArray<FTransform>& Bones = PoseComp.GetComponentSpaceTransforms();
		FVector At[4];
		for (int32 k = 0; k < 4; ++k)
		{
			const int32 Index = PoseComp.GetBoneIndex(Names[k]);
			if (!Bones.IsValidIndex(Index))
			{
				return 0.0f;
			}
			At[k] = Bones[Index].GetLocation();
		}
		const double Cos = FVector::DotProduct((At[1] - At[0]).GetSafeNormal(), (At[3] - At[2]).GetSafeNormal());
		return FMath::SmoothStep(20.0f, 80.0f, static_cast<float>(FMath::RadiansToDegrees(FMath::Acos(FMath::Clamp(Cos, -1.0, 1.0)))));
	}
}

void AFM27LiveBridgeActor::PushPlayerSurfaceCustomData(int32 EntityIndex, bool bTeleportCut)
{
	if (EntityIndex < 0 || EntityIndex >= static_cast<int32>(FM27_MAX_ENTITIES))
	{
		return;
	}
	UFM27PoseableMeshComponent* PoseComp = EntityPoseComps.IsValidIndex(EntityIndex) ? EntityPoseComps[EntityIndex] : nullptr;
	if (!IsValid(PoseComp))
	{
		return;
	}

	const float LowStain = bEnablePlayerKitStains ? FMath::Clamp(EntityLowerStain[EntityIndex], 0.0f, 1.0f) : 0.0f;
	const float UppStain = bEnablePlayerKitStains ? FMath::Clamp(EntityUpperStain[EntityIndex], 0.0f, 1.0f) : 0.0f;
	const float Sweat = GetSkinSweat(EntityIndex);
	const float Soak = GetShirtSoak(EntityIndex);

	float AirX = 0.0f;
	float AirY = 0.0f;
	float FlutterAmp = 0.0f;
	if (bEnableKitFlutter && !bTeleportCut)
	{
		if (ManualKitFlutterOverride >= 0.0f)
		{
			FlutterAmp = FMath::Clamp(ManualKitFlutterOverride, 0.0f, 1.0f);
			AirX = static_cast<float>(ManualKitAirflowOverride.X);
			AirY = static_cast<float>(ManualKitAirflowOverride.Y);
		}
		else
		{
			const float WindRad = FMath::DegreesToRadians(WindDirectionDeg);
			const float WindSpdCm = FMath::Clamp((ManualWindStrengthOverride >= 0.0f ? ManualWindStrengthOverride : CachedWindStrength), 0.1f, 1.0f) * 320.0f;
			const float WindX = FMath::Cos(WindRad) * WindSpdCm;
			const float WindY = FMath::Sin(WindRad) * WindSpdCm;
			AirX = FMath::Clamp(WindX - static_cast<float>(EntityVelCmPerSec[EntityIndex].X), -900.0f, 900.0f);
			AirY = FMath::Clamp(WindY - static_cast<float>(EntityVelCmPerSec[EntityIndex].Y), -900.0f, 900.0f);
			const float RelAirSpeed = FMath::Sqrt(AirX * AirX + AirY * AirY);
			FlutterAmp = FMath::Clamp((RelAirSpeed - 85.0f) / 620.0f, 0.0f, 1.0f);
		}
	}

	PoseComp->SetCustomPrimitiveDataFloat(0, LowStain);
	PoseComp->SetCustomPrimitiveDataFloat(1, UppStain);
	PoseComp->SetCustomPrimitiveDataFloat(2, Soak);
	PoseComp->SetCustomPrimitiveDataFloat(3, AirX);
	PoseComp->SetCustomPrimitiveDataFloat(4, AirY);
	PoseComp->SetCustomPrimitiveDataFloat(5, EntityStainSeed[EntityIndex]);
	PoseComp->SetCustomPrimitiveDataFloat(6, EntityStainSide[EntityIndex]);
	PoseComp->SetCustomPrimitiveDataFloat(7, FlutterAmp * (1.0f - 0.6f * Soak)); // wet cloth is heavy and clings
	PoseComp->SetCustomPrimitiveDataFloat(8, EntityShirtNumber[EntityIndex]);
	PoseComp->SetCustomPrimitiveDataFloat(9, EntityBootStyle[EntityIndex]);
	const FVector3f Folds = ShirtFoldWeights(*PoseComp);
	PoseComp->SetCustomPrimitiveDataFloat(10, Folds.X);
	PoseComp->SetCustomPrimitiveDataFloat(11, Folds.Y);
	PoseComp->SetCustomPrimitiveDataFloat(12, Folds.Z);
	PoseComp->SetCustomPrimitiveDataFloat(13, EntitySkinTone[EntityIndex].R);
	PoseComp->SetCustomPrimitiveDataFloat(14, EntitySkinTone[EntityIndex].G);
	PoseComp->SetCustomPrimitiveDataFloat(15, EntitySkinTone[EntityIndex].B);
	PoseComp->SetCustomPrimitiveDataFloat(16, LegsApart(*PoseComp));
	PushPlayerMud(EntityIndex);
	PushShirtName(EntityIndex, *PoseComp);

	// Sync per-player athletic sweat sheen onto body skin, neck, and RealFaces head MIDs
	if (EntitySkinMats.IsValidIndex(EntityIndex) && IsValid(EntitySkinMats[EntityIndex]))
	{
		EntitySkinMats[EntityIndex]->SetScalarParameterValue(TEXT("Roughness"), FMath::Min(LastSkinWetRgh, FMath::Lerp(0.56f, 0.48f, Sweat)));
		EntitySkinMats[EntityIndex]->SetScalarParameterValue(TEXT("SweatLevel"), Sweat); // broken film and beads
		EntitySkinMats[EntityIndex]->SetScalarParameterValue(TEXT("Specular"), FMath::Lerp(0.36f, 0.42f, FMath::Max(RainOnPlayers * 0.4f, Sweat)));
		EntitySkinMats[EntityIndex]->SetScalarParameterValue(TEXT("FemaleShape"), EntityIsFemale[EntityIndex] ? 1.0f : 0.0f);
	}
	if (EntityOwnFaceMats.IsValidIndex(EntityIndex) && IsValid(EntityOwnFaceMats[EntityIndex]))
	{
		EntityOwnFaceMats[EntityIndex]->SetScalarParameterValue(TEXT("Roughness"), FMath::Min(LastSkinWetRgh, FMath::Lerp(0.56f, 0.48f, Sweat)));
		EntityOwnFaceMats[EntityIndex]->SetScalarParameterValue(TEXT("SweatLevel"), Sweat);
		EntityOwnFaceMats[EntityIndex]->SetScalarParameterValue(TEXT("Specular"), FMath::Lerp(0.36f, 0.42f, FMath::Max(RainOnPlayers * 0.4f, Sweat)));
	}
	if (EntityNeckMats.IsValidIndex(EntityIndex) && IsValid(EntityNeckMats[EntityIndex]))
	{
		EntityNeckMats[EntityIndex]->SetScalarParameterValue(TEXT("Roughness"), FMath::Min(LastSkinWetRgh, FMath::Lerp(0.56f, 0.48f, Sweat)));
		EntityNeckMats[EntityIndex]->SetScalarParameterValue(TEXT("SweatLevel"), Sweat);
		EntityNeckMats[EntityIndex]->SetScalarParameterValue(TEXT("Specular"), FMath::Lerp(0.36f, 0.42f, FMath::Max(RainOnPlayers * 0.4f, Sweat)));
	}
	if (EntityRealFaceComps.IsValidIndex(EntityIndex) && IsValid(EntityRealFaceComps[EntityIndex]))
	{
		if (UMaterialInstanceDynamic* RFMid = Cast<UMaterialInstanceDynamic>(EntityRealFaceComps[EntityIndex]->GetMaterial(0)))
		{
			RFMid->SetScalarParameterValue(TEXT("Roughness"), FMath::Min(LastSkinWetRgh, FMath::Lerp(0.56f, 0.48f, Sweat)));
			RFMid->SetScalarParameterValue(TEXT("SweatLevel"), Sweat);
			RFMid->SetScalarParameterValue(TEXT("Specular"), FMath::Lerp(0.36f, 0.42f, FMath::Max(RainOnPlayers * 0.4f, Sweat)));
		}
	}
	CopySurfaceDataToKeeperPart(EntityIndex);
	CopySurfaceDataToBoots(EntityIndex);
}

void AFM27LiveBridgeActor::ResetAllPlayerSurfaceState()
{
	ManualSweatLevel = -1.0f;
	ManualMinutesPlayed = -1.0f;
	ManualDewPointC = -100.0f;
	for (int32 i = 0; i < static_cast<int32>(FM27_MAX_ENTITIES); ++i)
	{
		EntityLowerStain[i] = 0.0f;
		EntityUpperStain[i] = 0.0f;
		EntityExertion[i] = 0.0f;
		EntityStainSide[i] = 0.0f;
		EntityLastSlideStainSec[i] = -10.0;
		EntityNextBreathSec[i] = 0.15f + static_cast<float>(i % 7) * 0.22f;
		PushPlayerSurfaceCustomData(i, true);
	}
	BreathParticles.Reset();
	ForgetBreath();
	if (IsValid(BreathVaporISM) && bBreathHadInstances)
	{
		BreathVaporISM->ClearInstances();
		bBreathHadInstances = false;
	}
}

void AFM27LiveBridgeActor::UpdateBreathVapor(float DeltaTime)
{
	if (UpdateColdBreath(DeltaTime))
	{
		BreathParticles.Reset();
		if (IsValid(BreathVaporISM) && bBreathHadInstances)
		{
			BreathVaporISM->ClearInstances();
			bBreathHadInstances = false;
		}
		return;
	}
	const float Dt = FMath::Clamp(DeltaTime, 0.001f, 0.08f);
	const float TempC = GetEffectiveAmbientTemperatureC();
	const bool bColdEnough = bEnableColdBreathVapor && (TempC < 5.0f);

	if (bColdEnough && !IsValid(BreathVaporISM))
	{
		InitializeBreathVapor();
	}

	auto NextRng01 = [&]() -> float
	{
		BreathRngState = BreathRngState * 1664525u + 1013904223u;
		return static_cast<float>((BreathRngState >> 8) & 0x00FFFFFFu) / 16777215.0f;
	};

	const float WindRad = FMath::DegreesToRadians(WindDirectionDeg);
	const float WindSpd = FMath::Clamp((ManualWindStrengthOverride >= 0.0f ? ManualWindStrengthOverride : CachedWindStrength), 0.15f, 1.0f) * 85.0f;
	const FVector WindDrift(FMath::Cos(WindRad) * WindSpd, FMath::Sin(WindRad) * WindSpd, 0.0);

	// 1. Emit breath puffs from visible on-pitch players' mouths when cold (< 5 C)
	if (bColdEnough && IsValid(BreathVaporISM))
	{
		const float ColdFactor = FMath::Clamp((5.0f - TempC) / 7.5f, 0.25f, 1.0f);
		for (int32 i = 0; i < EntityActors.Num() && i < static_cast<int32>(FM27_MAX_ENTITIES); ++i)
		{
			AActor* Act = EntityActors[i];
			UFM27PoseableMeshComponent* PoseComp = EntityPoseComps.IsValidIndex(i) ? EntityPoseComps[i] : nullptr;
			if (!IsValid(Act) || Act->IsHidden() || !IsValid(PoseComp))
			{
				continue;
			}
			EntityNextBreathSec[i] -= Dt;
			if (EntityNextBreathSec[i] > 0.0f)
			{
				continue;
			}
			const float SpdNorm = FMath::Clamp(static_cast<float>(EntityVelCmPerSec[i].Size2D()) / 650.0f, 0.0f, 1.0f);
			const float Exert = FMath::Max(EntityExertion[i], SpdNorm);
			EntityNextBreathSec[i] = FMath::Lerp(2.35f, 1.05f, Exert) * (0.82f + 0.36f * NextRng01());

			const FFM27Retargeter& ActiveRet = (EntityIsFemale[i] && bFemaleRigReady) ? FemaleRetargeter : Retargeter;
			const FTransform HeadWorldXform = PoseComp->GetSocketTransform(TEXT("head"), RTS_World);
			FVector HeadFwdWorld = HeadWorldXform.GetRotation().RotateVector(ActiveRet.GetHeadForwardLocal());
			if (!HeadFwdWorld.Normalize())
			{
				HeadFwdWorld = Act->GetActorForwardVector();
			}
			const FVector MouthPos = HeadWorldXform.GetLocation() + HeadFwdWorld * 12.5 - FVector(0.0, 0.0, 5.5);

			for (int32 p = 0; p < 3; ++p)
			{
				if (BreathParticles.Num() >= MaxBreathParticles)
				{
					BreathParticles.RemoveAtSwap(0, EAllowShrinking::No);
				}
				FFM27DebrisParticle Puff;
				const float Jitter = 2.5f;
				Puff.Pos = MouthPos
					+ HeadFwdWorld * (2.0 + static_cast<double>(p) * 3.2)
					+ FVector((NextRng01() - 0.5f) * Jitter, (NextRng01() - 0.5f) * Jitter, (NextRng01() - 0.5f) * 1.8f);
				Puff.Vel = HeadFwdWorld * (38.0 + 24.0 * NextRng01())
					+ EntityVelCmPerSec[i] * 0.25
					+ WindDrift * 0.45
					+ FVector((NextRng01() - 0.5f) * 14.0, (NextRng01() - 0.5f) * 14.0, 22.0 + 18.0 * NextRng01());
				Puff.Rot = FRotator((NextRng01() - 0.5f) * 30.0f, NextRng01() * 360.0f, (NextRng01() - 0.5f) * 20.0f);
				Puff.AngVelDeg = FVector((NextRng01() - 0.5f) * 25.0, (NextRng01() - 0.5f) * 25.0, (NextRng01() - 0.5f) * 45.0);
				// SM_WeatherParticleQuad is 1 cm -> scale 9..14 cm expanding to ~32 cm wispy vapor cloud
				const float BaseSz = 9.0f + 5.0f * NextRng01() + 3.0f * ColdFactor;
				Puff.BaseScale = FVector(BaseSz);
				Puff.Life = static_cast<float>(p) * 0.06f;
				Puff.MaxLife = 0.85f + 0.45f * NextRng01();
				Puff.GravityZ = 18.0f; // Gentle warm breath buoyancy
				Puff.Drag = 2.6f;
				Puff.Bounce = 0.0f;
				Puff.ExpandRate = 2.4f;
				Puff.CustomData[0] = 0.86f;
				Puff.CustomData[1] = 0.90f;
				Puff.CustomData[2] = 0.96f;
				Puff.CustomData[3] = FMath::Lerp(0.28f, 0.58f, ColdFactor);
				BreathParticles.Add(Puff);
			}
		}
	}

	if (!IsValid(BreathVaporISM))
	{
		return;
	}
	if (BreathParticles.Num() == 0)
	{
		if (bBreathHadInstances)
		{
			BreathVaporISM->ClearInstances();
			bBreathHadInstances = false;
		}
		return;
	}

	// 2. Integrate active breath puffs & upload transforms + custom data
	const float DragMul = FMath::Exp(-2.6f * Dt);
	for (int32 i = BreathParticles.Num() - 1; i >= 0; --i)
	{
		FFM27DebrisParticle& P = BreathParticles[i];
		P.Life += Dt;
		if (P.Life >= P.MaxLife)
		{
			BreathParticles.RemoveAtSwap(i, EAllowShrinking::No);
			continue;
		}
		P.Vel = P.Vel * DragMul + (WindDrift * 0.7 + FVector(0.0, 0.0, P.GravityZ)) * Dt;
		P.Pos += P.Vel * Dt;
		P.Rot.Pitch += P.AngVelDeg.X * Dt;
		P.Rot.Yaw += P.AngVelDeg.Z * Dt;
		P.Rot.Roll += P.AngVelDeg.Y * Dt;
	}

	BreathVaporISM->ClearInstances();
	if (BreathParticles.Num() == 0)
	{
		bBreathHadInstances = false;
		return;
	}

	TArray<FTransform> Xforms;
	Xforms.Reserve(BreathParticles.Num());
	for (const FFM27DebrisParticle& P : BreathParticles)
	{
		const float LifeFrac = FMath::Clamp(P.Life / FMath::Max(P.MaxLife, 0.05f), 0.0f, 1.0f);
		const float ScaleGrow = 1.0f + LifeFrac * P.ExpandRate;
		Xforms.Emplace(P.Rot.Quaternion(), P.Pos, P.BaseScale * ScaleGrow);
	}
	BreathVaporISM->AddInstances(Xforms, false, true);
	for (int32 i = 0; i < BreathParticles.Num(); ++i)
	{
		const FFM27DebrisParticle& P = BreathParticles[i];
		const float LifeFrac = FMath::Clamp(P.Life / FMath::Max(P.MaxLife, 0.05f), 0.0f, 1.0f);
		const float Fade = FMath::Sin(LifeFrac * PI) * (1.0f - 0.35f * LifeFrac);
		BreathVaporISM->SetCustomDataValue(i, 0, P.CustomData[0], false);
		BreathVaporISM->SetCustomDataValue(i, 1, P.CustomData[1], false);
		BreathVaporISM->SetCustomDataValue(i, 2, P.CustomData[2], false);
		BreathVaporISM->SetCustomDataValue(i, 3, P.CustomData[3] * Fade, false);
	}
	BreathVaporISM->MarkRenderStateDirty();
	bBreathHadInstances = true;
}

#if WITH_EDITOR
void AFM27LiveBridgeActor::SetAmbientTemperatureForTest(float TempC)
{
	AmbientTemperatureC = FMath::Clamp(TempC, -30.0f, 45.0f);
	bHasManualTempOverride = true;
	if (AmbientTemperatureC < 5.0f)
	{
		for (int32 i = 0; i < static_cast<int32>(FM27_MAX_ENTITIES); ++i)
		{
			EntityNextBreathSec[i] = 0.02f * static_cast<float>(i % 5);
		}
	}
	else
	{
		BreathParticles.Reset();
		ForgetBreath();
		if (IsValid(BreathVaporISM) && bBreathHadInstances)
		{
			BreathVaporISM->ClearInstances();
			bBreathHadInstances = false;
		}
	}
}

void AFM27LiveBridgeActor::TriggerPlayerSlideStainForTest(int32 EntityIndex, float LowerAmt, float UpperAmt, float SideSign)
{
	if (EntityIndex < 0 || EntityIndex >= static_cast<int32>(FM27_MAX_ENTITIES))
	{
		return;
	}
	EntityLowerStain[EntityIndex] = FMath::Clamp(LowerAmt, 0.0f, 1.0f);
	EntityUpperStain[EntityIndex] = FMath::Clamp(UpperAmt, 0.0f, 1.0f);
	EntityStainSide[EntityIndex] = FMath::Clamp(SideSign, -1.0f, 1.0f);
	PushPlayerSurfaceCustomData(EntityIndex, false);
	if (UWorld* World = GetWorld(); World && !World->IsGameWorld())
	{
		World->SendAllEndOfFrameUpdates();
	}
}

void AFM27LiveBridgeActor::SeedPlayerExertionForTest(float ExertionLevel, float LowerStainLevel, float UpperStainLevel)
{
	ManualSweatLevel = FMath::Clamp(ExertionLevel, 0.0f, 1.0f);
	for (int32 i = 0; i < static_cast<int32>(FM27_MAX_ENTITIES); ++i)
	{
		const float Var = 0.72f + 0.56f * FMath::Frac(EntityStainSeed[i] * 0.37f + static_cast<float>(i) * 0.19f);
		EntityExertion[i] = FMath::Clamp(ExertionLevel, 0.0f, 1.0f);
		EntityLowerStain[i] = FMath::Clamp(LowerStainLevel * Var, 0.0f, 1.0f);
		EntityUpperStain[i] = FMath::Clamp(UpperStainLevel * Var, 0.0f, 1.0f);
		EntityStainSide[i] = (i & 1) ? 0.85f : -0.85f;
		PushPlayerSurfaceCustomData(i, false);
	}
	if (UWorld* World = GetWorld(); World && !World->IsGameWorld())
	{
		World->SendAllEndOfFrameUpdates();
	}
}

void AFM27LiveBridgeActor::SetKitFlutterOverrideForTest(float FlutterAmp, float AirflowX, float AirflowY)
{
	ManualKitFlutterOverride = FlutterAmp;
	ManualKitAirflowOverride = FVector2D(AirflowX, AirflowY);
	for (int32 i = 0; i < static_cast<int32>(FM27_MAX_ENTITIES); ++i)
	{
		PushPlayerSurfaceCustomData(i, false);
	}
	if (UWorld* World = GetWorld(); World && !World->IsGameWorld())
	{
		World->SendAllEndOfFrameUpdates();
	}
}
#endif // WITH_EDITOR

void AFM27LiveBridgeActor::ReseedEffectRngs(int32 Seed)
{
	DebrisRngState = HashCombine(GetTypeHash(Seed), 0x20261214u) | 1u;
	BreathRngState = HashCombine(GetTypeHash(Seed), 0x5EED2026u) | 1u;
}

#if WITH_EDITOR
void AFM27LiveBridgeActor::ClearPlayerSurfaceStateForTest()
{
	ManualKitFlutterOverride = -1.0f;
	bHasManualTempOverride = false;
	AmbientTemperatureC = 14.0f;
	ResetAllPlayerSurfaceState();
	if (UWorld* World = GetWorld(); World && !World->IsGameWorld())
	{
		World->SendAllEndOfFrameUpdates();
	}
}
#endif // WITH_EDITOR

FString AFM27LiveBridgeActor::GetPlayerSurfaceStats(int32 EntityIndex) const
{
	if (EntityIndex < 0 || EntityIndex >= static_cast<int32>(FM27_MAX_ENTITIES))
	{
		return TEXT("invalid=1");
	}
	return FString::Printf(
		TEXT("idx=%d low_stain=%.2f upp_stain=%.2f exert=%.2f seed=%.2f side=%.2f temp_c=%.1f breath_puffs=%d minutes=%.1f dew_c=%.1f drying=%.1f skin_sweat=%.2f shirt_soak=%.2f"),
		EntityIndex,
		EntityLowerStain[EntityIndex],
		EntityUpperStain[EntityIndex],
		EntityExertion[EntityIndex],
		EntityStainSeed[EntityIndex],
		EntityStainSide[EntityIndex],
		GetEffectiveAmbientTemperatureC(),
		BreathParticles.Num(),
		GetMinutesPlayed(EntityIndex),
		GetDewPointC(),
		GetSweatDryingPower(),
		GetSkinSweat(EntityIndex),
		GetShirtSoak(EntityIndex));
}
