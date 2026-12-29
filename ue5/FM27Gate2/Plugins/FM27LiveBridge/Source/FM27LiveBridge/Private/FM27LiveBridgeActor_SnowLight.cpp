// Light for the people on the pitch in snow, by day and in the evening. Real snow clouds light them from all sides and the camera is set for them.
// Ours is set for the pitch, so shirts were grey and fair faces brown. One light without shadows that reaches only them (lighting channel 1): pitch,
// stands and falling snow stay as they are. It comes over the camera's shoulder, because light from all sides can't come from a single place.
#include "FM27LiveBridgeActor.h"

#include "CineCameraActor.h"
#include "CineCameraComponent.h"
#include "Components/DirectionalLightComponent.h"
#include "Components/SkeletalMeshComponent.h"
#include "HAL/IConsoleManager.h"

#include "FM27LiveBridgeActorInternal.h"
#include "FM27PoseableMeshComponent.h"

static TAutoConsoleVariable<float> CVarFM27SnowLight(
	TEXT("r.FM27.SnowLight"), 1.0f,
	TEXT("Light on players and officials in snow by day and in the evening: 1 = faces as bright as in match photos, white shirts still clearly darker, up to 2 = brighter, 0 = none, as before 30 Dec 2026. Can be changed during a match."));

struct FFM27SnowLight
{
	TWeakObjectPtr<UDirectionalLightComponent> Light;		// belongs to the actor
	bool bOn = false;
	int32 Ticks = 0;
	float Lux = 0.0f;
	FVector Along = FVector::ZeroVector;
};

namespace FM27Bridge_SnowLight
{
	constexpr float LuxAtNoExposure = 3.3f;		// times the exposure, so that evening and day look alike. Set by faces: with 4.8 they are too pale close up.
	constexpr float HeightDeg = 45.0f;
	constexpr int32 TicksBetweenLooks = 5;		// heads and boots arrive one by one
}
using namespace FM27Bridge_SnowLight;

/** Everybody the match data moves, with head, hair, boots and gloves */
static void LightPeople(const TArray<TObjectPtr<UFM27PoseableMeshComponent>>& People, bool bExtra)
{
	TArray<USceneComponent*> Parts;
	for (UFM27PoseableMeshComponent* Person : People)
	{
		if (!IsValid(Person))
		{
			continue;
		}
		Person->GetChildrenComponents(true, Parts);
		Parts.Add(Person);
		for (USceneComponent* Part : Parts)
		{
			if (UPrimitiveComponent* Drawn = Cast<UPrimitiveComponent>(Part))
			{
				Drawn->SetLightingChannels(true, bExtra, false);	// does nothing if they are right already
			}
		}
	}
}

void AFM27LiveBridgeActor::UpdateSnowLight()
{
	const float Wanted = FMath::Clamp(CVarFM27SnowLight.GetValueOnGameThread(), 0.0f, 2.0f);
	const bool bOn = Wanted > 0.0f && EffectiveWeatherMode == 5 && EffectiveLightingMode != 3 && !bStadiumIndoorLighting && !bStadiumRoofClosed && IsValid(BroadcastCamera);
	if (!SnowLight.IsValid())
	{
		if (!bOn)
		{
			return;
		}
		SnowLight = MakeShared<FFM27SnowLight>();
	}
	FFM27SnowLight& S = *SnowLight;
	if (!bOn)
	{
		if (S.bOn)
		{
			LightPeople(EntityPoseComps, false);
			if (UDirectionalLightComponent* Light = S.Light.Get())
			{
				Light->SetVisibility(false);
			}
			S.bOn = false;
		}
		return;
	}
	UDirectionalLightComponent* Light = S.Light.Get();
	if (!Light)
	{
		Light = NewObject<UDirectionalLightComponent>(this, NAME_None, RF_Transient);
		Light->SetMobility(EComponentMobility::Movable);
		Light->SetUsingAbsoluteRotation(true);
		Light->CastShadows = false;
		Light->bAtmosphereSunLight = false;
		Light->bAllowMegaLights = false;
		Light->bAffectTranslucentLighting = false;
		Light->ForwardShadingPriority = -1;			// the sun's light goes first where the engine takes only one, as on glass
		Light->VolumetricScatteringIntensity = 0.0f;
		Light->IndirectLightingIntensity = 0.0f;
		Light->SpecularScale = 0.3f;
		Light->LightSourceAngle = 40.0f;
		Light->LightColor = FColor(236, 244, 255);
		Light->LightingChannels = FLightingChannels();
		Light->LightingChannels.bChannel0 = false;
		Light->LightingChannels.bChannel1 = true;
		Light->SetupAttachment(GetRootComponent());
		Light->RegisterComponent();
		AddInstanceComponent(Light);
		S.Light = Light;
		S.Lux = -1.0f;
		S.Along = FVector::ZeroVector;
	}
	if (!S.bOn)
	{
		Light->SetVisibility(true);
		S.bOn = true;
		S.Ticks = 0;
	}
	if (S.Ticks++ % TicksBetweenLooks == 0)
	{
		LightPeople(EntityPoseComps, true);
	}
	const float Lux = Wanted * LuxAtNoExposure * FMath::Pow(2.0f, -LastAutoExposureBias);
	if (!FMath::IsNearlyEqual(Lux, S.Lux, 1.0f))
	{
		Light->SetIntensity(Lux);
		S.Lux = Lux;
	}
	const FVector Ahead = BroadcastCamera->GetCineCameraComponent()->GetForwardVector().GetSafeNormal2D();
	if (!Ahead.IsNearlyZero() && (Ahead | S.Along) < 0.9998)		// a degree
	{
		const float Height = FMath::DegreesToRadians(HeightDeg);
		Light->SetWorldRotation((Ahead * FMath::Cos(Height) - FVector::UpVector * FMath::Sin(Height)).Rotation());
		S.Along = Ahead;
	}
}
