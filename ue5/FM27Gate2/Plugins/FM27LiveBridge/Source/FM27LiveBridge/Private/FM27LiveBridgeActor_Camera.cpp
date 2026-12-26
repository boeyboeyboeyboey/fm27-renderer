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

	// Height and zoom in FM27's panel go from 0 to 20 like in EA FC. 10 leaves the view as it is.
	double PanelHeightLevelToCm(int32 Level)
	{
		const double Steps = Level - 10;
		return Steps * ((Steps < 0.0) ? 80.0 : 200.0);
	}

	double PanelZoomLevelToFactor(int32 Level)
	{
		return FMath::Pow(1.6, (Level - 10) / 10.0);
	}

	struct FTvView
	{
		FVector PosM = FVector::ZeroVector;
		double  YawDeg = 90.0;       // 90 looks straight across the pitch, 0 along it
		double  TiltDownDeg = 20.0;
		double  TanHalfV = 0.2;      // half the picture height at 1 m
	};

	// The four TV views copy EA FC's. Position, height, tilt and zoom are measured from the pitch lines in screenshots of
	// EA FC 24 to 26 (wiki: match-ui.md). In all of them the picture stays low on the pitch when the ball is far away, so
	// the ball moves up in the picture instead of staying in the middle. Metres, ball on the ground.
	FTvView ComputeTvView(int32 Mode, double BallX, double BallY)
	{
		// Follows the ball along the pitch and slows down towards the goal lines.
		const double FollowX = 46.0 * FMath::Tanh(BallX / 46.0);
		FTvView V;
		if (Mode == 4) // End to End: 60 m behind the ball, looking along the pitch
		{
			// Stops where the near goal line reaches the bottom of the picture, then tilts down to the ball.
			const double Behind = BallX - 59.8;
			const double Stop = -88.0;
			const double CamX = 0.5 * (Behind + Stop + FMath::Sqrt(FMath::Square(Behind - Stop) + 64.0));
			V.PosM = FVector(CamX, 0.8 * BallY, 24.5);
			V.YawDeg = 0.0;
			V.TanHalfV = FMath::Tan(FMath::DegreesToRadians(20.1 * 0.5));
			V.TiltDownDeg = 26.0 + 0.125 * (CamX - Behind);
			return V;
		}
		if (Mode == 5) // Full Width: both touchlines always in the picture
		{
			V.PosM = FVector(60.0 * FMath::Tanh(BallX / 60.0), -90.3, 28.0);
			V.TanHalfV = FMath::Tan(FMath::DegreesToRadians(18.9 * 0.5));
			V.TiltDownDeg = 18.4;
			return V;
		}
		if (Mode == 3) // Tele Broadcast: moves along with the ball, and in when it is far away
		{
			V.PosM = FVector(FollowX, -48.3 + 0.389 * BallY - 0.00327 * BallY * BallY, 20.7);
			V.TanHalfV = FMath::Tan(FMath::DegreesToRadians(23.0 * 0.5));
			const FVector2D ToBall(BallX - V.PosM.X, BallY - V.PosM.Y);
			V.YawDeg = 90.0 - 0.47 * FMath::RadiansToDegrees(FMath::Atan2(ToBall.X, ToBall.Y));
			V.TiltDownDeg = TiltForScreenHeight(FMath::RadiansToDegrees(FMath::Atan2(V.PosM.Z, ToBall.Size())), 0.53 + 0.0092 * BallY, V.TanHalfV);
			return V;
		}
		// Broadcast TV: stands at the halfway line and turns. Zooms like a camera operator: 16.8 m of picture height at the ball.
		V.PosM = FVector(0.0, -62.8, 17.4);
		const FVector2D ToBall(BallX - V.PosM.X, BallY - V.PosM.Y);
		V.TanHalfV = 8.4 / FMath::Sqrt(ToBall.SizeSquared() + FMath::Square(V.PosM.Z));
		V.YawDeg = 90.0 - 0.9 * FMath::RadiansToDegrees(FMath::Atan2(ToBall.X, ToBall.Y));
		V.TiltDownDeg = TiltForScreenHeight(FMath::RadiansToDegrees(FMath::Atan2(V.PosM.Z, ToBall.Size())), 0.55 + 0.0075 * BallY, V.TanHalfV);
		return V;
	}
} // namespace FM27Bridge_Camera
using namespace FM27Bridge_Camera;

void AFM27LiveBridgeActor::UpdateBroadcastCamera(const FFM27FrameSlot& Slot, const FVector& BallPosCm, float DeltaTime)
{
	if (!BroadcastCamera || (bReplayOn && !bReplayCamera))
	{
		return;	// during a replay the match goes on unseen
	}

	UCineCameraComponent* CamComp = BroadcastCamera->GetCineCameraComponent();
	if (CamComp)
	{
		CamComp->bConstrainAspectRatio = false;
		// The camera was never focused: at the default 1 km it only softened the players and the pitch.
		CamComp->FocusSettings.FocusMethod = ECameraFocusMethod::Disable;
		CamComp->bOverride_CustomNearClippingPlane = false;
	}
	CameraNearClipCm = 0.0f;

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
		if (Slot.FrameSeq != 0ULL)
		{
			UpdateDirector(Slot, GetDrawnMatchSec(), false);	// he keeps watching, or the time away would look like a new highlight
		}
		return;
	}

	if (UpdateMatchShot(Slot))
	{
		return;
	}
	if (CameraMode == 6)
	{
		UpdateSpidercam(BallPosCm, DeltaTime);
		return;
	}
	if (CameraMode == 7 && UpdatePlayerCamera(BallPosCm))
	{
		return;
	}
	if (CameraMode == 8)
	{
		UpdateManagerView(BallPosCm);
		return;
	}

	if (CameraMode == 1 && (Slot.FrameFlags & EFM27FrameFlags::CameraValid) != 0u)
	{
		const FFM27CameraState Camera = GetBlendedCamera(Slot);
		const FVector CamLoc = FFM27Retargeter::UnityPosToUE5Cm(Camera.Pos);
		const FQuat CamQuat = FFM27Retargeter::UnityQuatToUE5(Camera.Rot);
		BroadcastCamera->SetActorLocationAndRotation(CamLoc, CamQuat, false);
		if (CamComp)
		{
			const float ClampedFovDeg = FMath::Clamp(Camera.VertFovDeg, 10.0f, 100.0f);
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

	// The TV views. Broadcast TV is also the fallback when CameraMode == 1 has no valid FM27 live camera frame.
	if (bPrevUseTvGantryCamera != bUseTvGantryCamera)
	{
		bPrevUseTvGantryCamera = bUseTvGantryCamera;
		BroadcastFocalMm = bUseTvGantryCamera ? 62.0f : 35.0f;
	}
	if (bUseTvGantryCamera || CameraMode >= 4)
	{
		UpdateTvView(BallPosCm, DeltaTime);
		return;
	}

	// Legacy wide view, used by the offline picture scripts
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

	const FVector2D StadiumOffset = StadiumBroadcastCameraOffsetCm;
	const double DistanceOffsetCm = FMath::Clamp<double>(StadiumOffset.X + BroadcastDistOffsetCm + PresetDistCm,
		MinBroadcastDistanceOffsetCm, MaxBroadcastDistanceOffsetCm);
	const double YFollow = FMath::Clamp(SmoothTargetCm.Y * 0.25, -700.0, 700.0);
	const FVector CamPos(
		FMath::Clamp(SmoothTargetCm.X * 0.78, -3600.0, 3600.0),
		-5400.0 + YFollow - DistanceOffsetCm,
		FMath::Clamp(2450.0 + StadiumOffset.Y + BroadcastHeightOffsetCm + PresetHeightCm, 600.0, 5200.0));
	const FVector LookPt(
		FMath::Clamp(SmoothTargetCm.X * 0.92, -4600.0, 4600.0),
		FMath::Clamp(SmoothTargetCm.Y * 0.75, -2600.0, 2600.0),
		100.0);

	const FRotator CamRot = (LookPt - CamPos).Rotation();
	BroadcastCamera->SetActorLocationAndRotation(CamPos, CamRot, false);
	if (CamComp && FMath::Abs(CamComp->CurrentFocalLength - EffectiveFocalMm) > 0.05f)
	{
		CamComp->SetCurrentFocalLength(EffectiveFocalMm);
	}
	LastPrecipCamLoc = CamPos;
	LastPrecipCamFwd = CamRot.Vector().GetSafeNormal();
	UpdateNearSideStadiumObstruction(CamPos, CamRot, LookPt, EffectiveFocalMm, false);
}

// Calm around a slow ball, quicker the further the ball gets away, so that a hard pass stays in the picture.
void AFM27LiveBridgeActor::FollowBall(const FVector& BallPosCm, float DeltaTime, double SoftLagCm)
{
	const FVector TargetGoal(BallPosCm.X, BallPosCm.Y, 100.0);
	const double LagCm = FVector::Dist2D(TargetGoal, SmoothTargetCm);
	if (!bHasSmoothTarget || LagCm > TvCutDistanceCm)
	{
		SmoothTargetCm = TargetGoal;
		SmoothBallHeightCm = BallPosCm.Z;
		bHasSmoothTarget = true;
	}
	else
	{
		const double SafeDt = FMath::Clamp(static_cast<double>(DeltaTime), 0.001, 0.1);
		const double Rate = 1.8 * (1.0 + FMath::Square(LagCm / SoftLagCm));
		SmoothTargetCm += (1.0 - FMath::Exp(-Rate * SafeDt)) * (TargetGoal - SmoothTargetCm);
		SmoothBallHeightCm += (1.0 - FMath::Exp(-5.0 * SafeDt)) * (BallPosCm.Z - SmoothBallHeightCm);
	}
}

void AFM27LiveBridgeActor::UpdateTvView(const FVector& BallPosCm, float DeltaTime)
{
	const int32 ViewMode = (CameraMode == 1 || CameraMode > 5) ? 0 : CameraMode;
	FollowBall(BallPosCm, DeltaTime, (ViewMode == 0) ? 750.0 : ((ViewMode == 5) ? 1200.0 : 950.0));

	const FVector BallM = SmoothTargetCm * 0.01;
	const FTvView View = ComputeTvView(ViewMode, BallM.X, BallM.Y);
	// A view has its own picture size at the default BroadcastFocalMm. Scrolling zooms relative to that.
	const double DefaultFocalMm = bUseTvGantryCamera ? 62.0 : 35.0;
	const double PanelHeightGoalCm = PanelHeightLevelToCm(CameraControls.HeightLevel[ViewMode]);
	const double PanelZoomGoal = PanelZoomLevelToFactor(CameraControls.ZoomLevel[ViewMode]);
	const double PanelAlpha = (PanelViewMode == ViewMode) ? 1.0 - FMath::Exp(-10.0 * FMath::Clamp<double>(DeltaTime, 0.001, 0.1)) : 1.0;
	PanelViewMode = ViewMode;
	PanelHeightOffsetCm += PanelAlpha * (PanelHeightGoalCm - PanelHeightOffsetCm);
	PanelZoom += PanelAlpha * (PanelZoomGoal - PanelZoom);
	const double TanHalfV = View.TanHalfV * DefaultFocalMm / (FMath::Max(BroadcastFocalMm, 1.0f) * PanelZoom);
	const double HalfVDeg = FMath::RadiansToDegrees(FMath::Atan(TanHalfV));
	const auto DistToBall = [&BallM](const FVector& From) { return FMath::Max(FVector::Dist2D(BallM, From), 1.0); };
	const auto DepressionDeg = [&](const FVector& From, double HeightM)
	{
		return FMath::RadiansToDegrees(FMath::Atan2(From.Z - HeightM, DistToBall(From)));
	};
	const auto YawToBallDeg = [&BallM](const FVector& From)
	{
		return FMath::RadiansToDegrees(FMath::Atan2(BallM.Y - From.Y, BallM.X - From.X));
	};

	// The user's own height and distance keep the ball where it was in the picture.
	const FVector FlatForward = FRotator(0.0, (ViewMode == 4) ? 0.0 : 90.0, 0.0).Vector();
	FVector PosM = View.PosM - FlatForward * (0.01 * FMath::Clamp(BroadcastDistOffsetCm, MinBroadcastDistanceOffsetCm, MaxBroadcastDistanceOffsetCm));
	PosM.Z = FMath::Clamp(PosM.Z + 0.01 * (BroadcastHeightOffsetCm + PanelHeightOffsetCm), 6.0, 52.0);
	double TiltDownDeg = View.TiltDownDeg + DepressionDeg(PosM, 0.0) - DepressionDeg(View.PosM, 0.0);
	const double YawDeg = View.YawDeg + ((ViewMode < 4) ? FMath::FindDeltaAngleDegrees(YawToBallDeg(View.PosM), YawToBallDeg(PosM)) : 0.0);

	// Look down for a ball near the bottom edge, and up for a high ball before it leaves the top of the picture.
	const double HighestTiltDeg = TiltForScreenHeight(DepressionDeg(PosM, 0.01 * SmoothBallHeightCm), 0.92, TanHalfV);
	const double LowestTiltDeg = TiltForScreenHeight(DepressionDeg(PosM, 0.0), 0.12, TanHalfV);
	TiltDownDeg = FMath::Min(FMath::Max(TiltDownDeg, LowestTiltDeg), FMath::Max(HighestTiltDeg, TiltDownDeg - 12.0));

	const FVector CamPos = PosM * 100.0;
	const FRotator CamRot(-TiltDownDeg, YawDeg, 0.0);
	BroadcastCamera->SetActorLocationAndRotation(CamPos, CamRot, false);
	float FocalMm = static_cast<float>(DefaultFocalMm);
	if (UCineCameraComponent* CamComp = BroadcastCamera->GetCineCameraComponent())
	{
		FocalMm = static_cast<float>(0.5 * CamComp->Filmback.SensorHeight / TanHalfV);
		CamComp->SetCurrentFocalLength(FocalMm);
		if (ViewMode >= 4)
		{
			// These two stand inside or behind a stand. Leave out everything nearer than the pitch at the bottom edge of
			// the picture: within the picture that is only what hangs more than 2.5 m above the ground. Never the ball itself.
			const double BottomRad = FMath::DegreesToRadians(FMath::Max(TiltDownDeg + HalfVDeg, 5.0));
			const double PitchDistM = (PosM.Z - 2.5) / FMath::Sin(BottomRad) * FMath::Cos(FMath::DegreesToRadians(HalfVDeg));
			const double BallDistM = FVector::DotProduct(BallPosCm * 0.01 - PosM, CamRot.Vector());
			CameraNearClipCm = static_cast<float>(100.0 * FMath::Max(FMath::Min(0.9 * PitchDistM, BallDistM - 1.0), 0.1));
			CamComp->SetCustomNearClippingPlane(CameraNearClipCm);
			CamComp->bOverride_CustomNearClippingPlane = true;
		}
	}
	LastPrecipCamLoc = CamPos;
	LastPrecipCamFwd = CamRot.Vector();
	UpdateNearSideStadiumObstruction(CamPos, CamRot, FVector(SmoothTargetCm.X, SmoothTargetCm.Y, 0.0), FocalMm, ViewMode == 0 || UsesNearSideCutaway());
}

bool AFM27LiveBridgeActor::UsesNearSideCutaway() const
{
	return CameraMode == 5 || (bUseTvGantryCamera && (CameraMode == 0 || CameraMode == 3));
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

// The free camera's buttons in FM27's panel. Unlike the keys in the UE5 window, forward stays level: up and down have their own buttons.
void AFM27LiveBridgeActor::UpdateFreeCameraFromPanel(float DeltaTime)
{
	const uint32 Held = CameraControls.FreeCamButtons;
	if (CameraMode == 8 && Held != 0u)
	{
		const double Dt = FMath::Clamp<double>(DeltaTime, 0.001, 0.1);
		const auto Pressed = [Held, Dt](uint32 Plus, uint32 Minus) { return (((Held & Plus) ? 1.0 : 0.0) - ((Held & Minus) ? 1.0 : 0.0)) * Dt; };
		SteerManagerView(140.0 * Pressed(EFM27FreeCamButton::Forward, EFM27FreeCamButton::Back), 140.0 * Pressed(EFM27FreeCamButton::Right, EFM27FreeCamButton::Left),
			70.0 * Pressed(EFM27FreeCamButton::LookRight, EFM27FreeCamButton::LookLeft), 45.0 * Pressed(EFM27FreeCamButton::LookUp, EFM27FreeCamButton::LookDown),
			0.8 * Pressed(EFM27FreeCamButton::ZoomIn, EFM27FreeCamButton::ZoomOut));
	}
	if (CameraMode != 2 || (Held == 0u && FreeCamPanelMove.IsNearlyZero(0.001) && FreeCamPanelLook.IsNearlyZero(0.001)))
	{
		FreeCamPanelMove = FVector::ZeroVector;
		FreeCamPanelLook = FVector::ZeroVector;
		return;
	}

	const auto Axis = [Held](uint32 Plus, uint32 Minus)
	{
		return ((Held & Plus) ? 1.0 : 0.0) - ((Held & Minus) ? 1.0 : 0.0);
	};
	const double SafeDt = FMath::Clamp<double>(DeltaTime, 0.001, 0.1);
	const double Ease = 1.0 - FMath::Exp(-8.0 * SafeDt);
	FreeCamPanelMove += Ease * (FVector(
		Axis(EFM27FreeCamButton::Forward, EFM27FreeCamButton::Back),
		Axis(EFM27FreeCamButton::Right, EFM27FreeCamButton::Left),
		Axis(EFM27FreeCamButton::Up, EFM27FreeCamButton::Down)) - FreeCamPanelMove);
	FreeCamPanelLook += Ease * (FVector(
		Axis(EFM27FreeCamButton::LookRight, EFM27FreeCamButton::LookLeft),
		Axis(EFM27FreeCamButton::LookUp, EFM27FreeCamButton::LookDown),
		Axis(EFM27FreeCamButton::ZoomIn, EFM27FreeCamButton::ZoomOut)) - FreeCamPanelLook);

	const int32 Speed = CameraControls.FreeCamSpeed;
	const double MoveCmPerSec = (Speed == 1) ? 300.0 : ((Speed == 3) ? 3000.0 : 1000.0);
	const double SpeedFactor = (Speed == 1) ? 0.5 : ((Speed == 3) ? 1.6 : 1.0);
	// Turns slower when zoomed in, so the picture moves at the same pace.
	const double LookDegPerSec = 40.0 * SpeedFactor * FMath::Clamp(35.0 / FreeCamFocalMm, 0.25, 1.5);
	FreeCamFocalMm = FMath::Clamp(static_cast<float>(FreeCamFocalMm * FMath::Exp(0.9 * SpeedFactor * FreeCamPanelLook.Z * SafeDt)), 12.0f, 150.0f);
	FreeCamRot.Yaw = FRotator::NormalizeAxis(FreeCamRot.Yaw + FreeCamPanelLook.X * LookDegPerSec * SafeDt);
	FreeCamRot.Pitch = FMath::Clamp(FreeCamRot.Pitch + FreeCamPanelLook.Y * LookDegPerSec * SafeDt, -85.0, 85.0);
	FreeCamRot.Roll = 0.0;

	FreeCamLoc += FRotator(0.0, FreeCamRot.Yaw, 0.0).RotateVector(FreeCamPanelMove) * (MoveCmPerSec * SafeDt);
	FreeCamLoc.X = FMath::Clamp(FreeCamLoc.X, -20000.0, 20000.0);
	FreeCamLoc.Y = FMath::Clamp(FreeCamLoc.Y, -20000.0, 20000.0);
	FreeCamLoc.Z = FMath::Clamp(FreeCamLoc.Z, 40.0, 12000.0);
}

// Above the near touchline, looking at the centre spot: free of stands and roofs in every stadium.
void AFM27LiveBridgeActor::ResetFreeCamera()
{
	FreeCamLoc = FVector(0.0, -3400.0, 1800.0);
	FreeCamRot = FRotator(-27.0, 90.0, 0.0);
	FreeCamFocalMm = 35.0f;
	FreeCamPanelMove = FVector::ZeroVector;
	FreeCamPanelLook = FVector::ZeroVector;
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
