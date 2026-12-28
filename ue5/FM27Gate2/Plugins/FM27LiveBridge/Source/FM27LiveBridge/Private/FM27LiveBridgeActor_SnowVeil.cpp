// Falling snow far away: many small flakes and the grey they make, so that the far stand looks veiled as on TV. One pass over the finished
// picture (M_SnowVeil, build_snow_veil.py), after the edge smoothing, which would wipe out flakes of one pixel. The few large flakes near
// the camera are the instances of UpdateWeatherParticles.
#include "FM27LiveBridgeActor.h"

#include "Engine/PostProcessVolume.h"
#include "HAL/IConsoleManager.h"
#include "Materials/MaterialInstanceDynamic.h"

#include "FM27LiveBridgeActorInternal.h"

static TAutoConsoleVariable<float> CVarFM27SnowVeil(
	TEXT("r.FM27.SnowVeil"), 1.0f,
	TEXT("Many small flakes and grey air in front of the far stand when it snows: 1 = as on TV, lower = less, 0 = none, as before 26 Dec 2026. Can be changed during a match."));

using namespace FM27BridgeInternal;

void AFM27LiveBridgeActor::UpdateSnowVeil()
{
	const float Wanted = LastSnowIntensity > 0.01f ? LastSnowIntensity * FMath::Clamp(CVarFM27SnowVeil.GetValueOnGameThread(), 0.0f, 1.0f) : 0.0f;
	if (Wanted <= 0.0f || !IsValid(PostProcessActor) || !IsValid(WeatherPrecipMid))
	{
		if (SnowVeilMid && IsValid(PostProcessActor))
		{
			PostProcessActor->Settings.RemoveBlendable(SnowVeilMid.Get());		// out of the list: with weight 0 it would still be looked at
		}
		SnowVeilMid = nullptr;
		return;
	}
	if (!SnowVeilMid)
	{
		UMaterialInterface* Base = LoadObject<UMaterialInterface>(nullptr, TEXT("/FM27LiveBridge/M_SnowVeil.M_SnowVeil"), nullptr, LOAD_Quiet | LOAD_NoWarn);
		if (!Base)
		{
			static bool bSaid = false;
			UE_CLOG(!bSaid, LogFM27LiveBridge, Warning, TEXT("[Snow] M_SnowVeil is missing (build_snow_veil.py makes it), the far stand stays clear"));
			bSaid = true;
			return;
		}
		// Until its shaders are there Unreal draws a stand-in with a sandy frame over the whole picture. The snow of before stays that long.
		static TWeakObjectPtr<UMaterialInterface> Asked;		// nothing holds it yet: after a garbage collection it is another object
		if (!Base->IsComplete())
		{
			if (Asked != Base)
			{
				Base->CacheShaders(EMaterialShaderPrecompileMode::Background);
				Asked = Base;
			}
			return;
		}
		SnowVeilMid = UMaterialInstanceDynamic::Create(Base, this);
		SnowVeilMid->SetScalarParameterValue(TEXT("Amount"), Asked == Base ? 0.0f : Wanted);		// late: fades in below, grey air all at once was a jump
		PostProcessActor->Settings.AddBlendable(SnowVeilMid.Get(), 1.0f);
		Asked = nullptr;
		SnowVeilCamLoc = LastPrecipCamLoc;
	}
	// Flakes stay where they are when the camera moves sideways. A cut to another camera is no movement.
	const FVector Moved = LastPrecipCamLoc - SnowVeilCamLoc;
	const FVector2D Ahead = FVector2D(LastPrecipCamFwd.X, LastPrecipCamFwd.Y).GetSafeNormal();
	if (Moved.SizeSquared() < 300.0 * 300.0)
	{
		SnowVeilDriftCm = FMath::Fmod(SnowVeilDriftCm - Moved.X * Ahead.Y + Moved.Y * Ahead.X, 100000.0);
	}
	SnowVeilCamLoc = LastPrecipCamLoc;
	float ShownTime = WeatherSimTime;
	SnowVeilMid->GetScalarParameterValue(TEXT("Time"), ShownTime);
	// The wind of the near flakes (UpdateWeatherParticles), as this camera sees it: from the other side of the pitch it blows the other way
	const FVector2D Wind = FVector2D(94.5, 47.25) * (0.25 * FMath::Clamp(CachedWindStrength, 0.0f, 2.0f) + 0.14);
	const double ToRight = Wind.Y * Ahead.X - Wind.X * Ahead.Y;		// cm/s
	SnowVeilDriftCm -= ToRight * FMath::Clamp(WeatherSimTime - ShownTime, 0.0f, 0.1f);
	SnowVeilMid->SetScalarParameterValue(TEXT("Slant"), static_cast<float>(ToRight / 125.0));		// 125 cm/s down
	FLinearColor Flake = FLinearColor::White;
	WeatherPrecipMid->GetVectorParameterValue(TEXT("ParticleColor"), Flake);	// lit for the hour and the exposure already
	SnowVeilMid->SetVectorParameterValue(TEXT("FlakeColor"), Flake * 0.62f);
	// The air between them, lit by the sky. At night the lamps reach only the lower part of the stands
	SnowVeilMid->SetVectorParameterValue(TEXT("HazeColor"), Flake * (EffectiveLightingMode == 3 ? 0.13f : 0.24f));
	float Shown = Wanted;
	SnowVeilMid->GetScalarParameterValue(TEXT("Amount"), Shown);
	SnowVeilMid->SetScalarParameterValue(TEXT("Amount"), FMath::Min(Wanted, Shown + FMath::Clamp(WeatherSimTime - ShownTime, 0.0f, 0.1f) / 3.0f));
	SnowVeilMid->SetScalarParameterValue(TEXT("Time"), WeatherSimTime);
	SnowVeilMid->SetScalarParameterValue(TEXT("Drift"), static_cast<float>(SnowVeilDriftCm));
}
