// A low sun in the lens: white glow, pale veil and a few faint spots when a camera looks towards it. One pass over the picture (M_SunFlare,
// build_sun_flare.py), in the list only while the sun is in the picture or just outside. Whether a roof hides the sun the material asks the depth.
#include "FM27LiveBridgeActor.h"

#include "CineCameraActor.h"
#include "CineCameraComponent.h"
#include "Engine/DirectionalLight.h"
#include "Engine/PostProcessVolume.h"
#include "HAL/IConsoleManager.h"
#include "Materials/MaterialInstanceDynamic.h"
#include "UObject/StrongObjectPtr.h"

#include "FM27LiveBridgeActorInternal.h"

static TAutoConsoleVariable<float> CVarFM27SunFlare(
	TEXT("r.FM27.SunFlare"), 1.0f,
	TEXT("Glow, veil and faint spots in the lens when a camera looks towards a low sun: 1 = as in match photos, lower = less, 0 = none, as before 28 Dec 2026. Can be changed during a match."));

using namespace FM27BridgeInternal;

/** Kept outside the actor, whose size is limited */
struct FFM27SunFlare
{
	TStrongObjectPtr<UMaterialInstanceDynamic> Mid;
	TWeakObjectPtr<UMaterialInterface> Asked;		// whose shaders are being made
	bool bShown = false;
	float FadeIn = 1.0f;							// below 1 while it comes in late, because its shaders had to be made first
	double LastSec = 0.0;
};

namespace FM27Bridge_SunFlare
{
	constexpr float HighestSunDeg = 35.0f;		// higher up no camera of a match looks at it
	constexpr double Reach = 0.72;				// picture heights outside the picture, a little more than the material needs
}
using namespace FM27Bridge_SunFlare;

/** At the end of the match. The material belongs to this actor: held any longer it would keep the whole level in memory. */
void AFM27LiveBridgeActor::ForgetSunFlare()
{
	if (SunFlare.IsValid() && SunFlare->Mid.IsValid() && IsValid(PostProcessActor))
	{
		PostProcessActor->Settings.RemoveBlendable(SunFlare->Mid.Get());
	}
	SunFlare.Reset();
}

void AFM27LiveBridgeActor::UpdateSunFlare()
{
	if (!SunFlare.IsValid())
	{
		SunFlare = MakeShared<FFM27SunFlare>();
	}
	FFM27SunFlare& F = *SunFlare;
	const float Wanted = FMath::Clamp(CVarFM27SunFlare.GetValueOnGameThread(), 0.0f, 2.0f);
	const FVector ToSun = IsValid(KeyLightActor) ? -KeyLightActor->GetActorForwardVector() : FVector::UpVector;
	const bool bLowSun = EffectiveLightingMode != 3 && EffectiveWeatherMode == 1 && !bStadiumIndoorLighting && !bStadiumRoofClosed
		&& ToSun.Z < FMath::Sin(FMath::DegreesToRadians(HighestSunDeg));
	double TanH = 0.0;
	double TanV = 0.0;
	FVector2D Pixels;
	bool bShow = Wanted > 0.0f && bLowSun && IsValid(PostProcessActor) && GetViewHalfSize(TanH, TanV, Pixels);
	if (bShow)
	{
		// In the picture or just outside?
		const FVector Seen = BroadcastCamera->GetCineCameraComponent()->GetComponentTransform().InverseTransformVectorNoScale(ToSun);		// x ahead, y right, z up
		bShow = Seen.X > 0.1 && FMath::Abs(Seen.Y / Seen.X) < TanH + 2.0 * Reach * TanV && FMath::Abs(Seen.Z / Seen.X) < TanV * (1.0 + 2.0 * Reach);
	}
	if (!bShow)
	{
		if (F.bShown && F.Mid.IsValid() && IsValid(PostProcessActor))
		{
			PostProcessActor->Settings.RemoveBlendable(F.Mid.Get());		// out of the list: with weight 0 it would still be looked at
		}
		F.bShown = false;
		return;
	}
	if (!F.Mid.IsValid())
	{
		UMaterialInterface* Base = LoadObject<UMaterialInterface>(nullptr, TEXT("/FM27LiveBridge/M_SunFlare.M_SunFlare"), nullptr, LOAD_Quiet | LOAD_NoWarn);
		if (!Base)
		{
			static bool bSaid = false;
			UE_CLOG(!bSaid, LogFM27LiveBridge, Warning, TEXT("[Sun] M_SunFlare is missing (build_sun_flare.py makes it), the lens stays clean"));
			bSaid = true;
			return;
		}
		// Until its shaders are there Unreal draws a stand-in with a sandy frame over the whole picture, see UpdateRainVeil
		if (!Base->IsComplete())
		{
			if (F.Asked != Base)
			{
				Base->CacheShaders(EMaterialShaderPrecompileMode::Background);
				F.Asked = Base;
			}
			return;
		}
		F.FadeIn = F.Asked == Base ? 0.0f : 1.0f;
		F.Mid.Reset(UMaterialInstanceDynamic::Create(Base, this));
	}
	const double Now = FPlatformTime::Seconds();
	F.FadeIn = FMath::Min(F.FadeIn + static_cast<float>(FMath::Clamp(Now - F.LastSec, 0.0, 0.1)) / 1.5f, 1.0f);
	F.LastSec = Now;
	F.Mid->SetScalarParameterValue(TEXT("Amount"), Wanted * F.FadeIn);
	F.Mid->SetScalarParameterValue(TEXT("Brightness"), FMath::Pow(2.0f, -LastAutoExposureBias));
	F.Mid->SetVectorParameterValue(TEXT("SunDir"), FLinearColor(static_cast<float>(ToSun.X), static_cast<float>(ToSun.Y), static_cast<float>(ToSun.Z), 0.0f));
	if (!F.bShown)
	{
		PostProcessActor->Settings.AddBlendable(F.Mid.Get(), 1.0f);
		F.bShown = true;
	}
}
