// Rain that shows from the match camera: a field of fine streaks and the grey air they make in front of the far stand. One pass over the
// picture (M_RainVeil, build_rain_veil.py) between the edge smoothing, which would wipe out streaks of one pixel, and the bloom. The few streaks
// near the camera are the instances of UpdateWeatherParticles.
#include "FM27LiveBridgeActor.h"

#include "Engine/PostProcessVolume.h"
#include "HAL/IConsoleManager.h"
#include "Materials/MaterialInstanceDynamic.h"

#include "FM27LiveBridgeActorInternal.h"

static TAutoConsoleVariable<float> CVarFM27RainVeil(
	TEXT("r.FM27.RainVeil"), 1.0f,
	TEXT("Fine rain streaks and grey air up to the far stand when it rains: 1 = as on TV, lower = less, 0 = none, as before 27 Dec 2026. Can be changed during a match."));

using namespace FM27BridgeInternal;

void AFM27LiveBridgeActor::UpdateRainVeil()
{
	const bool bRain = LastRainIntensity > 0.01f && LastSnowIntensity <= 0.01f;
	const float Wanted = bRain ? FMath::Clamp(LastRainIntensity, 0.0f, 1.0f) * FMath::Clamp(CVarFM27RainVeil.GetValueOnGameThread(), 0.0f, 1.0f) : 0.0f;
	if (Wanted <= 0.0f || !IsValid(PostProcessActor) || !IsValid(WeatherPrecipMid))
	{
		if (RainVeilMid && IsValid(PostProcessActor))
		{
			PostProcessActor->Settings.RemoveBlendable(RainVeilMid.Get());		// out of the list: with weight 0 it would still be looked at
		}
		RainVeilMid = nullptr;
		return;
	}
	if (!RainVeilMid)
	{
		UMaterialInterface* Base = LoadObject<UMaterialInterface>(nullptr, TEXT("/FM27LiveBridge/M_RainVeil.M_RainVeil"), nullptr, LOAD_Quiet | LOAD_NoWarn);
		if (!Base)
		{
			static bool bSaid = false;
			UE_CLOG(!bSaid, LogFM27LiveBridge, Warning, TEXT("[Rain] M_RainVeil is missing (build_rain_veil.py makes it), the air stays clear"));
			bSaid = true;
			return;
		}
		// Until its shaders are there Unreal draws a stand-in with a sandy frame over the whole picture. The rain of before stays that long.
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
		RainVeilMid = UMaterialInstanceDynamic::Create(Base, this);
		RainVeilMid->SetScalarParameterValue(TEXT("Amount"), Asked == Base ? 0.0f : Wanted);		// late: fades in below, grey air all at once was a jump
		PostProcessActor->Settings.AddBlendable(RainVeilMid.Get(), 1.0f);
		Asked = nullptr;
	}
	// The wind of the near streaks (UpdateWeatherParticles), as this camera sees it: from the other side of the pitch it blows the other way
	const FVector2D Ahead = FVector2D(LastPrecipCamFwd.X, LastPrecipCamFwd.Y).GetSafeNormal();
	const FVector2D Wind = 2.2 * FVector2D(210.0, 105.0) * (0.25 * FMath::Clamp(CachedWindStrength, 0.0f, 2.0f) + 0.14);
	const double ToRight = Wind.Y * Ahead.X - Wind.X * Ahead.Y;		// cm/s
	RainVeilMid->SetScalarParameterValue(TEXT("Slant"), static_cast<float>(ToRight / 1420.0));		// falls 1420 cm/s
	// The near streaks are lit for the hour and the exposure already
	FLinearColor Streak = FLinearColor::White;
	WeatherPrecipMid->GetVectorParameterValue(TEXT("ParticleColor"), Streak);
	RainVeilMid->SetVectorParameterValue(TEXT("StreakColor"), Streak);
	RainVeilMid->SetVectorParameterValue(TEXT("HazeColor"), Streak * 0.22f);
	const float Time = FMath::Fmod(WeatherSimTime, 600.0f);		// a large number would make the streaks jump
	float Shown = Wanted;
	float ShownTime = Time;
	RainVeilMid->GetScalarParameterValue(TEXT("Amount"), Shown);
	RainVeilMid->GetScalarParameterValue(TEXT("Time"), ShownTime);
	RainVeilMid->SetScalarParameterValue(TEXT("Amount"), FMath::Min(Wanted, Shown + FMath::Clamp(Time - ShownTime, 0.0f, 0.1f) / 3.0f));
	RainVeilMid->SetScalarParameterValue(TEXT("Time"), Time);
}
