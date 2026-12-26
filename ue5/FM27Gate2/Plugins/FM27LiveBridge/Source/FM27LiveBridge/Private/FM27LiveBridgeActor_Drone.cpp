// A drone's picture in the corner: the pitch from high above, with both teams, beside the match camera's own picture. Off until somebody
// switches it on, because the world is drawn a second time for it, small and without what nobody sees from up there.
#include "FM27LiveBridgeActor.h"

#include "CineCameraActor.h"
#include "CineCameraComponent.h"
#include "Components/InstancedStaticMeshComponent.h"
#include "Components/SceneCaptureComponent2D.h"
#include "Engine/PostProcessVolume.h"
#include "Engine/TextureRenderTarget2D.h"
#include "Engine/World.h"
#include "HAL/IConsoleManager.h"
#include "TextureResource.h"

#include "FM27LiveBridgeActorInternal.h"
#include "FM27TvGraphic.h"

static TAutoConsoleVariable<int32> CVarFM27Drone(
	TEXT("r.FM27.Drone"), 0,
	TEXT("A small picture from high above in the corner (key U): 1 = follows the ball, 2 = the whole pitch, 0 = none."));

static TAutoConsoleVariable<int32> CVarFM27DroneEvery(
	TEXT("r.FM27.DroneEvery"), 2,
	TEXT("The drone's picture is drawn anew every n-th picture, 1 = always."));

/** Kept outside the actor, whose size is limited */
struct FFM27Drone
{
	TStrongObjectPtr<USceneCaptureComponent2D> Eye;
	TStrongObjectPtr<UTextureRenderTarget2D> Picture;
	FVector LookCm = FVector::ZeroVector;
	double  LastSec = -1.0;
	int32   Since = 0;			// pictures since the drone's last one
	bool    bHasPicture = false;
	double  Shown = 0.0;		// 0 to 1, slides in
};

namespace FM27Bridge_Drone
{
	constexpr int32  PictureW = 768;
	constexpr int32  PictureH = 432;
	constexpr double Share = 0.29;			// of the width of the picture
	constexpr double HeightCm = 4800.0;
	constexpr double BackCm = 1500.0;		// a little from the side of the main stand, so that people are more than dots
	constexpr double FollowDeg = 62.0;
	constexpr double WholeHeightCm = 6800.0;
	constexpr double WholeDeg = 88.0;		// 74 m across, so 3 m beside each touchline
	constexpr double DrawnUpToCm = 2400.0;	// nothing above it: no closed roof, no screen that hangs over the pitch
	constexpr double Saturation = 0.88;		// measured by day, at night and in rain, both cameras in the same place
	constexpr double ShadeSaturation = 0.75;
	constexpr double ShadeGain = 1.25;
	constexpr float  ShadeMax = 0.2f;
}
using namespace FM27Bridge_Drone;
using namespace FM27TvGraphic;

void AFM27LiveBridgeActor::CycleDrone()
{
	CVarFM27Drone->Set((CVarFM27Drone.GetValueOnGameThread() + 1) % 3, ECVF_SetByConsole);
}

/** Once per picture, after everybody and the match camera are in their places */
void AFM27LiveBridgeActor::UpdateDrone()
{
	const UWorld* World = GetWorld();
	const int32 Kind = bHasLastSlot && World && World->IsGameWorld() && IsValid(BroadcastCamera) && IsValid(BallActor) ? CVarFM27Drone.GetValueOnGameThread() : 0;
	if (Kind == 0)
	{
		if (Drone.IsValid())
		{
			Drone->Eye->DestroyComponent();		// its shadow maps and textures go with it
			Drone->Picture->ReleaseResource();	// at once, the object itself waits for the next garbage collection
			Drone.Reset();
		}
		return;
	}
	const double Now = FPlatformTime::Seconds();
	if (!Drone.IsValid())
	{
		Drone = MakeShared<FFM27Drone>();
		UTextureRenderTarget2D* Picture = NewObject<UTextureRenderTarget2D>(this, NAME_None, RF_Transient);
		Picture->RenderTargetFormat = RTF_RGBA8;
		Picture->ClearColor = FLinearColor::Black;
		Picture->InitAutoFormat(PictureW, PictureH);
		Picture->UpdateResourceImmediate(true);
		Drone->Picture.Reset(Picture);

		USceneCaptureComponent2D* Eye = NewObject<USceneCaptureComponent2D>(this, NAME_None, RF_Transient);
		Eye->bCaptureEveryFrame = false;
		Eye->bCaptureOnMovement = false;
		Eye->bAlwaysPersistRenderingState = true;
		Eye->TextureTarget = Picture;
		Eye->CaptureSource = ESceneCaptureSource::SCS_FinalColorLDR;
		FEngineShowFlags& Flags = Eye->ShowFlags;
		Flags.SetMotionBlur(false);
		Flags.SetDepthOfField(false);
		Flags.SetBloom(false);
		Flags.SetLensFlares(false);
		Flags.SetAmbientOcclusion(false);
		Flags.SetContactShadows(false);
		Flags.SetScreenSpaceReflections(false);
		Flags.SetVolumetricFog(false);
		Flags.SetTemporalAA(false);
		Flags.SetAntiAliasing(true);
		Eye->SetupAttachment(GetRootComponent());
		Eye->RegisterComponent();
		// Rain falls around the match camera only, from up here it would be a small cloud
		for (UInstancedStaticMeshComponent* Weather : { WeatherPrecipISM.Get(), WeatherSprayISM.Get() })
		{
			if (Weather)
			{
				Eye->HideComponent(Weather);
			}
		}
		Drone->Eye.Reset(Eye);
		Drone->LookCm = FVector(BallActor->GetActorLocation().X, BallActor->GetActorLocation().Y, 0.0);
		Drone->Since = 1000;
	}
	FFM27Drone& D = *Drone;
	const double Dt = D.LastSec > 0.0 ? FMath::Clamp(Now - D.LastSec, 0.0, 0.1) : 0.0;
	D.LastSec = Now;
	D.Shown = D.bHasPicture ? FMath::Min(D.Shown + 3.0 * Dt, 1.0) : 0.0;
	if (bReplayOn && IsPhotoOn())
	{
		return;		// not in the photo, so not drawn either
	}

	// It floats: slowly after the ball, and never so far that a stand fills the picture
	const FVector Ball = BallActor->GetActorLocation();
	const FVector Wanted = Kind == 2 ? FVector::ZeroVector : FVector(FMath::Clamp(Ball.X, -3400.0, 3400.0), FMath::Clamp(Ball.Y, -1600.0, 1600.0), 0.0);
	D.LookCm = FVector::Dist2D(Wanted, D.LookCm) > 3500.0 ? Wanted : D.LookCm + (1.0 - FMath::Exp(-1.6 * Dt)) * (Wanted - D.LookCm);
	if (++D.Since < FMath::Max(CVarFM27DroneEvery.GetValueOnGameThread(), 1))
	{
		return;
	}
	D.Since = 0;
	const FVector Eye = D.LookCm + FVector(0.0, -(Kind == 2 ? 0.0 : BackCm), Kind == 2 ? WholeHeightCm : HeightCm);
	const double Tilt = FMath::RadiansToDegrees(FMath::Atan2(Eye.Z, FMath::Max(D.LookCm.Y - Eye.Y, 1.0)));
	D.Eye->SetWorldLocationAndRotation(Eye, FRotator(-Tilt, 90.0, 0.0));
	D.Eye->FOVAngle = static_cast<float>(Kind == 2 ? WholeDeg : FollowDeg);
	D.Eye->bOverride_CustomNearClippingPlane = true;
	D.Eye->CustomNearClippingPlane = static_cast<float>(Eye.Z - DrawnUpToCm);
	D.Eye->PostProcessSettings = BroadcastCamera->GetCineCameraComponent()->PostProcessSettings;	// as bright as the picture around it
	if (IsValid(PostProcessActor))
	{
		// Seen so small, the grass comes out more colourful and its shade darker than in the match picture. The dark corners of the match camera
		// would look like shade on the pitch here.
		const FPostProcessSettings& Match = PostProcessActor->Settings;
		FPostProcessSettings& Own = D.Eye->PostProcessSettings;
		auto Times = [](bool bSet, const FVector4& Value, double Factor) { return FVector4(bSet ? Value.X : 1.0, bSet ? Value.Y : 1.0, bSet ? Value.Z : 1.0, (bSet ? Value.W : 1.0) * Factor); };
		Own.VignetteIntensity = 0.0f;
		Own.ColorSaturation = Times(Match.bOverride_ColorSaturation, Match.ColorSaturation, Saturation);
		Own.ColorSaturationShadows = Times(Match.bOverride_ColorSaturationShadows, Match.ColorSaturationShadows, ShadeSaturation);
		Own.ColorGainShadows = Times(Match.bOverride_ColorGainShadows, Match.ColorGainShadows, ShadeGain);
		Own.ColorCorrectionShadowsMax = ShadeMax;
		Own.bOverride_VignetteIntensity = Own.bOverride_ColorSaturation = Own.bOverride_ColorSaturationShadows = Own.bOverride_ColorGainShadows = Own.bOverride_ColorCorrectionShadowsMax = true;
	}
	D.Eye->PostProcessBlendWeight = 1.0f;
	D.Eye->CaptureSceneDeferred();
	D.bHasPicture = true;
}

void AFM27LiveBridgeActor::DrawDronePicture(UCanvas* Canvas)
{
	const FTextureResource* Resource = Drone.IsValid() && Drone->bHasPicture && Drone->Picture.IsValid() ? Drone->Picture->GetResource() : nullptr;
	if (!Resource || !Canvas || !Canvas->Canvas || (bReplayOn && IsPhotoOn()))
	{
		return;
	}
	const double S = Canvas->ClipY / 1080.0;
	const double W = Share * Canvas->ClipX;
	const double H = W * PictureH / PictureW;
	const double Edge = FMath::Max(2.0 * S, 1.0);
	const double X = Canvas->ClipX - (W + 32.0 * S) * EaseOut(Drone->Shown);
	const double Y = 96.0 * S;
	Box(Canvas->Canvas, X - Edge, Y - Edge, W + 2.0 * Edge, H + 2.0 * Edge, FLinearColor(0.85f, 0.86f, 0.88f, 1.0f));
	FCanvasTileItem Tile(FVector2D(X, Y), Resource, FVector2D(W, H), FLinearColor::White);
	Tile.BlendMode = SE_BLEND_Opaque;
	Canvas->Canvas->DrawItem(Tile);
}
