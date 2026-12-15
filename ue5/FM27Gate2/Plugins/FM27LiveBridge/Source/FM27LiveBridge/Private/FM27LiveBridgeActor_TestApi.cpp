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

#if WITH_EDITOR
void AFM27LiveBridgeActor::ApplyPoseInterpolationForTest(float Alpha)
{
	ApplyInterpolatedPoses(static_cast<double>(Alpha));
	if (UWorld* World = GetWorld(); World && !World->IsGameWorld())
	{
		World->SendAllEndOfFrameUpdates();
	}
}

void AFM27LiveBridgeActor::SetMotionPolishOptionsForTest(bool bEnableAll, bool bSmooth, bool bFootIK, bool bTorsoLean, bool bHeadTrack)
{
	bEnableMotionPolish = bEnableAll;
	bEnableTemporalPoseSmoothing = bSmooth;
	bEnableFootLockingIK = bFootIK;
	bEnableInertialTorsoLean = bTorsoLean;
	bEnableHeadBallTracking = bHeadTrack;
}

void AFM27LiveBridgeActor::ResetMotionPolishTelemetryForTest()
{
	MotionPolishSamples = 0;
	MotionPolishStanceSamples = 0;
	MotionPolishLockedSamples = 0;
	MotionPolishRawSubgroundSamples = 0;
	MotionPolishFinalSubgroundSamples = 0;
	MotionPolishTeleportResets = 0;
	MotionPolishSumRawAbsSoleZ = 0.0;
	MotionPolishSumFinalAbsSoleZ = 0.0;
	MotionPolishSumRawStanceSlip = 0.0;
	MotionPolishSumFinalStanceSlip = 0.0;
	MotionPolishMaxLeanDeg = 0.0;
	MotionPolishMaxHeadLookDeg = 0.0;
	MotionPolishKneeOnsetCount = 0;
	MotionPolishSumKneeOnsetDeg = 0.0;
	MotionPolishMaxKneeOnsetDeg = 0.0;
	MotionPolishReleaseGapSamples = 0;
	MotionPolishSumReleaseGapCm = 0.0;
	MotionPolishMaxReleaseGapCm = 0.0;
	MotionPolishReleaseStepSamples = 0;
	MotionPolishSumReleaseStepExcessCm = 0.0;
	MotionPolishMaxReleaseStepExcessCm = 0.0;
}

bool AFM27LiveBridgeActor::ReapplyLastFrameForTest(float DeltaTime)
{
	if (!bHasLastSlot || !LastAppliedSlot.IsValid() || !Reader.HasValidMeta())
	{
		return false;
	}
	ApplyFrame(*LastAppliedSlot, Reader.GetCachedMeta(), FMath::Clamp(DeltaTime, 0.004f, 0.1f));
	if (UWorld* World = GetWorld(); World && !World->IsGameWorld())
	{
		World->SendAllEndOfFrameUpdates();
	}
	return true;
}

void AFM27LiveBridgeActor::ClearRecordedTestSlots()
{
	RecordedTestSlots.Reset();
}

int32 AFM27LiveBridgeActor::RecordLastSlotForTest()
{
	if (!bHasLastSlot || !LastAppliedSlot.IsValid())
	{
		return RecordedTestSlots.Num();
	}
	RecordedTestSlots.Add(*LastAppliedSlot);
	return RecordedTestSlots.Num();
}

bool AFM27LiveBridgeActor::ApplyRecordedTestSlotForTest(int32 Index, float DeltaTime)
{
	if (!RecordedTestSlots.IsValidIndex(Index) || !Reader.HasValidMeta())
	{
		return false;
	}
	if (!LastAppliedSlot.IsValid())
	{
		LastAppliedSlot = MakeUnique<FFM27FrameSlot>();
	}
	*LastAppliedSlot = RecordedTestSlots[Index];
	bHasLastSlot = true;
	ApplyFrame(*LastAppliedSlot, Reader.GetCachedMeta(), FMath::Clamp(DeltaTime, 0.004f, 0.1f));
	if (UWorld* World = GetWorld(); World && !World->IsGameWorld())
	{
		World->SendAllEndOfFrameUpdates();
	}
	return true;
}

FString AFM27LiveBridgeActor::GetMotionPolishTelemetrySummary() const
{
	const double DenStance = FMath::Max(1.0, static_cast<double>(MotionPolishStanceSamples));
	const double RawSoleErr = MotionPolishSumRawAbsSoleZ / DenStance;
	const double FinalSoleErr = MotionPolishSumFinalAbsSoleZ / DenStance;
	const double RawSlip = MotionPolishSumRawStanceSlip / DenStance;
	const double FinalSlip = MotionPolishSumFinalStanceSlip / DenStance;
	const double SlipRedPct = (RawSlip > 1e-4) ? ((RawSlip - FinalSlip) / RawSlip * 100.0) : 0.0;
	const double LockedPct = (MotionPolishStanceSamples > 0)
		? (100.0 * static_cast<double>(MotionPolishLockedSamples) / static_cast<double>(MotionPolishStanceSamples))
		: 0.0;
	return FString::Printf(
		TEXT("samples=%lld stance=%lld locked_pct=%.1f raw_subground=%lld final_subground=%lld raw_sole_err_cm=%.2f final_sole_err_cm=%.2f raw_slip_cm=%.2f final_slip_cm=%.2f slip_reduction_pct=%.1f max_lean_deg=%.2f max_head_look_deg=%.2f teleport_resets=%lld knee_onsets=%lld max_knee_onset_deg=%.2f mean_knee_onset_deg=%.2f release_gap_samples=%lld max_release_gap_cm=%.2f mean_release_gap_cm=%.2f release_step_samples=%lld max_release_step_excess_cm=%.2f mean_release_step_excess_cm=%.2f"),
		MotionPolishSamples,
		MotionPolishStanceSamples,
		LockedPct,
		MotionPolishRawSubgroundSamples,
		MotionPolishFinalSubgroundSamples,
		RawSoleErr,
		FinalSoleErr,
		RawSlip,
		FinalSlip,
		SlipRedPct,
		MotionPolishMaxLeanDeg,
		MotionPolishMaxHeadLookDeg,
		MotionPolishTeleportResets,
		MotionPolishKneeOnsetCount,
		MotionPolishMaxKneeOnsetDeg,
		MotionPolishSumKneeOnsetDeg / FMath::Max(1.0, static_cast<double>(MotionPolishKneeOnsetCount)),
		MotionPolishReleaseGapSamples,
		MotionPolishMaxReleaseGapCm,
		MotionPolishSumReleaseGapCm / FMath::Max(1.0, static_cast<double>(MotionPolishReleaseGapSamples)),
		MotionPolishReleaseStepSamples,
		MotionPolishMaxReleaseStepExcessCm,
		MotionPolishSumReleaseStepExcessCm / FMath::Max(1.0, static_cast<double>(MotionPolishReleaseStepSamples)));
}
#endif // WITH_EDITOR

FVector AFM27LiveBridgeActor::GetEntityWorldLocationCm(int32 EntityIndex) const
{
	if (EntityActors.IsValidIndex(EntityIndex) && IsValid(EntityActors[EntityIndex]) && !EntityActors[EntityIndex]->IsHidden())
	{
		return EntityActors[EntityIndex]->GetActorLocation();
	}
	return FVector::ZeroVector;
}

FString AFM27LiveBridgeActor::GetEntityMotionStats(int32 EntityIndex) const
{
	if (!EntityActors.IsValidIndex(EntityIndex) || !IsValid(EntityActors[EntityIndex]) || EntityActors[EntityIndex]->IsHidden())
	{
		return TEXT("hidden=1");
	}
	const FFM27EntityPoseState& S = EntityPoseStates[EntityIndex];
	const FVector Pos = EntityActors[EntityIndex]->GetActorLocation();
	const double Speed = EntityVelCmPerSec[EntityIndex].Size2D();
	return FString::Printf(
		TEXT("hidden=0 idx=%d pos=(%.1f,%.1f,%.1f) spd=%.1f rawSole=(%.2f,%.2f) finalSole=(%.2f,%.2f) locked=(%d,%d) lean=(%.2f,%.2f) look=(%.2f,%.2f) rf=%d"),
		EntityIndex,
		Pos.X, Pos.Y, Pos.Z,
		Speed,
		S.LastFootRawSoleZCm[0], S.LastFootRawSoleZCm[1],
		S.LastFootFinalSoleZCm[0], S.LastFootFinalSoleZCm[1],
		S.bFootLocked[0] ? 1 : 0, S.bFootLocked[1] ? 1 : 0,
		S.LastLeanPitchDeg, S.LastLeanRollDeg,
		S.LastHeadLookYawDeg, S.LastHeadLookPitchDeg,
		(EntityIndex < static_cast<int32>(UE_ARRAY_COUNT(EntityMountedRealFaceId)) && EntityMountedRealFaceId[EntityIndex] > 0) ? 1 : 0);
}

#if WITH_EDITOR
void AFM27LiveBridgeActor::ResetAnimClocksForTest(float ClockSeconds)
{
	const float T = FMath::Clamp(ClockSeconds, 0.0f, 3600.0f);
	CrowdAnimTime = T;
	LedAnimTime = T;
	WeatherSimTime = T;
	UpdateCrowdShaderParams();
	// Pushes LedTime (its 1 ms minimum step lands every run on T + 0.001) and the event/hit ages, deterministically
	UpdateReactiveStadiumSystems(0.0f);
	// Rebuilds precipitation instance positions from the reset clock (a zero step does not advance it)
	UpdateWeatherParticles(0.0f, LastPrecipCamLoc);
}
#endif // WITH_EDITOR
