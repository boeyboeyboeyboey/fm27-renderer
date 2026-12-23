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

namespace FM27Bridge_Camera
{
	float AdjustBroadcastOffset(float UserOffset, float Delta, double StadiumOffset, float Minimum, float Maximum)
	{
		if (Delta == 0.0f)
		{
			return UserOffset;
		}
		const double Current = FMath::Clamp<double>(StadiumOffset + UserOffset, Minimum, Maximum);
		const double EffectiveMin = FMath::Max<double>(Minimum, StadiumOffset + Minimum);
		const double EffectiveMax = FMath::Min<double>(Maximum, StadiumOffset + Maximum);
		return static_cast<float>(FMath::Clamp(Current + Delta, EffectiveMin, EffectiveMax) - StadiumOffset);
	}
} // namespace FM27Bridge_Camera
using namespace FM27Bridge_Camera;

void AFM27LiveBridgeActor::UpdateBroadcastCamera(const FFM27FrameSlot& Slot, const FVector& BallPosCm, float DeltaTime)
{
	if (!BroadcastCamera)
	{
		return;
	}

	UCineCameraComponent* CamComp = BroadcastCamera->GetCineCameraComponent();
	if (CamComp)
	{
		CamComp->bConstrainAspectRatio = false;
		// The camera was never focused: at the default 1 km it only softened the players and the pitch.
		CamComp->FocusSettings.FocusMethod = ECameraFocusMethod::Disable;
	}

	if (CameraMode == 2)
	{
		BroadcastCamera->SetActorLocationAndRotation(FreeCamLoc, FreeCamRot, false);
		if (CamComp)
		{
			CamComp->SetCurrentFocalLength(FMath::Clamp(FreeCamFocalMm, 12.0f, 150.0f));
		}
		LastPrecipCamLoc = FreeCamLoc;
		LastPrecipCamFwd = FreeCamRot.Vector().GetSafeNormal();
		RestoreHiddenNearSideStadiumComps();
		UpdateStadiumRoofCutawayMpc(false);
		return;
	}

	if (CameraMode == 1 && (Slot.FrameFlags & EFM27FrameFlags::CameraValid) != 0u)
	{
		const FVector CamLoc = FFM27Retargeter::UnityPosToUE5Cm(Slot.Camera.Pos);
		const FQuat CamQuat = FFM27Retargeter::UnityQuatToUE5(Slot.Camera.Rot);
		BroadcastCamera->SetActorLocationAndRotation(CamLoc, CamQuat, false);
		if (CamComp)
		{
			const float ClampedFovDeg = FMath::Clamp(Slot.Camera.VertFovDeg, 10.0f, 100.0f);
			const float HalfRad = FMath::DegreesToRadians(ClampedFovDeg * 0.5f);
			const float SensorW = FMath::Max(1.0f, CamComp->Filmback.SensorWidth);
			const float SensorH = FMath::Max(1.0f, CamComp->Filmback.SensorHeight);
			const float TargetAspect = (Slot.Camera.Aspect > 0.2f && Slot.Camera.Aspect < 5.0f)
				? Slot.Camera.Aspect
				: (SensorW / SensorH);
			// UE5 defaults to AspectRatio_MaintainXFOV; solve FocalMm so rendered vertical FOV matches
			// FM27's VertFovDeg at FM27's actual viewport aspect ratio (identical to SensorH/(2*tan) on 16:9).
			const float FocalMm = SensorW / (2.0f * FMath::Tan(HalfRad) * TargetAspect);
			CamComp->SetCurrentFocalLength(FMath::Clamp(FocalMm, 8.0f, 300.0f));
		}
		LastPrecipCamLoc = CamLoc;
		LastPrecipCamFwd = CamQuat.GetAxisX().GetSafeNormal();
		RestoreHiddenNearSideStadiumComps();
		UpdateStadiumRoofCutawayMpc(false);
		return;
	}

	// Mode 0: Broadcast TV Camera (TV Gantry default or legacy wide view)
	// Also used as fallback when CameraMode == 1 has no valid FM27 live camera frame.
	if (bPrevUseTvGantryCamera != bUseTvGantryCamera)
	{
		bPrevUseTvGantryCamera = bUseTvGantryCamera;
		BroadcastFocalMm = bUseTvGantryCamera ? 62.0f : 35.0f;
	}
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

	const bool bTelePreset = (CameraMode == 3);
	const double PresetDistCm = bTelePreset ? 1200.0 : 0.0;
	const double PresetHeightCm = bTelePreset ? 200.0 : 0.0;
	const float EffectiveFocalMm = FMath::Clamp(BroadcastFocalMm + (bTelePreset ? -14.0f : 0.0f), 16.0f, 110.0f);

	const FVector2D StadiumOffset = (!bUseTvGantryCamera) ? StadiumBroadcastCameraOffsetCm : FVector2D::ZeroVector;
	const double BaseDistY = bUseTvGantryCamera ? -5850.0 : -5400.0;
	const double BaseHeightZ = bUseTvGantryCamera ? 2250.0 : 2450.0;
	const double DistanceOffsetCm = FMath::Clamp<double>(StadiumOffset.X + BroadcastDistOffsetCm + PresetDistCm,
		MinBroadcastDistanceOffsetCm, MaxBroadcastDistanceOffsetCm);
	const double YFollow = bUseTvGantryCamera
		? FMath::Clamp(SmoothTargetCm.Y * 0.15, -350.0, 500.0)
		: FMath::Clamp(SmoothTargetCm.Y * 0.25, -700.0, 700.0);
	const FVector CamPos(
		FMath::Clamp(SmoothTargetCm.X * 0.78, -3600.0, 3600.0),
		BaseDistY + YFollow - DistanceOffsetCm,
		FMath::Clamp(BaseHeightZ + StadiumOffset.Y + BroadcastHeightOffsetCm + PresetHeightCm, 600.0, 5200.0));
	const FVector LookPt(
		FMath::Clamp(SmoothTargetCm.X * 0.92, -4600.0, 4600.0),
		bUseTvGantryCamera
			// R5b: 62 mm lens (half vertical FOV 7.4 deg) needs the look point close to the ball in depth,
			// or the ball leaves the frame near the touchlines (old 0.72/+450 followed the ball too weakly).
			? FMath::Clamp(SmoothTargetCm.Y * 0.90 + 350.0, -2900.0, 3300.0)
			: FMath::Clamp(SmoothTargetCm.Y * 0.75, -2600.0, 2600.0),
		bUseTvGantryCamera ? 140.0 : 100.0);

	const FRotator CamRot = (LookPt - CamPos).Rotation();
	BroadcastCamera->SetActorLocationAndRotation(CamPos, CamRot, false);
	if (CamComp && FMath::Abs(CamComp->CurrentFocalLength - EffectiveFocalMm) > 0.05f)
	{
		CamComp->SetCurrentFocalLength(EffectiveFocalMm);
	}
	LastPrecipCamLoc = CamPos;
	LastPrecipCamFwd = CamRot.Vector().GetSafeNormal();
	UpdateNearSideStadiumObstruction(CamPos, CamRot, LookPt, EffectiveFocalMm, bUseTvGantryCamera);
}

void AFM27LiveBridgeActor::SetStadiumBroadcastCameraOffset(const FVector2D& OffsetCm)
{
	if (StadiumBroadcastCameraOffsetCm == OffsetCm)
	{
		return;
	}
	StadiumBroadcastCameraOffsetCm = OffsetCm;
	if (CameraMode == 0)
	{
		RefreshCurrentCamera();
	}
}

void AFM27LiveBridgeActor::RefreshCurrentCamera()
{
	if (bHasLastSlot && LastAppliedSlot.IsValid())
	{
		UpdateBroadcastCamera(*LastAppliedSlot, LatestBallPosCm, 0.016667f);
	}
	else if (BroadcastCamera)
	{
		FFM27FrameSlot Dummy{};
		UpdateBroadcastCamera(Dummy, LatestBallPosCm, 0.016667f);
	}
}

void AFM27LiveBridgeActor::AdjustBroadcastCamera(float DeltaFocalMm, float DeltaHeightCm, float DeltaDistCm)
{
	BroadcastFocalMm = FMath::Clamp(BroadcastFocalMm + DeltaFocalMm, 16.0f, 110.0f);
	const FVector2D StadiumOffset = (CameraMode == 0 && !bUseTvGantryCamera) ? StadiumBroadcastCameraOffsetCm : FVector2D::ZeroVector;
	BroadcastHeightOffsetCm = AdjustBroadcastOffset(BroadcastHeightOffsetCm, DeltaHeightCm, StadiumOffset.Y,
		MinBroadcastHeightOffsetCm, MaxBroadcastHeightOffsetCm);
	BroadcastDistOffsetCm = AdjustBroadcastOffset(BroadcastDistOffsetCm, DeltaDistCm, StadiumOffset.X,
		MinBroadcastDistanceOffsetCm, MaxBroadcastDistanceOffsetCm);
	RefreshCurrentCamera();
}

void AFM27LiveBridgeActor::ResetBroadcastCamera()
{
	bPrevUseTvGantryCamera = bUseTvGantryCamera;
	BroadcastFocalMm = bUseTvGantryCamera ? 62.0f : 35.0f;
	BroadcastHeightOffsetCm = 0.0f;
	BroadcastDistOffsetCm = 0.0f;
	RefreshCurrentCamera();
}

void AFM27LiveBridgeActor::SetUseTvGantryCamera(bool bEnable)
{
	if (bUseTvGantryCamera == bEnable)
	{
		return;
	}
	bUseTvGantryCamera = bEnable;
	ResetBroadcastCamera();
}
