#include "FM27LiveBridgeActor.h"
#include "FM27LampContact.h"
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

static TAutoConsoleVariable<int32> CVarFM27EvenLamps(
	TEXT("r.FM27.EvenLamps"),
	2,
	TEXT("Aim of the eight floodlights. 2 = even light on the whole pitch, as UEFA asks for (the darkest spot has 0.73 of the average), and on the grass around it, ")
	TEXT("1 = the same without the grass around it, which had half as much light 3 m outside the line, as before 30 Dec 2026, 0 = bright touchlines and dark penalty areas, 0.30 of the average, as before 29 Dec 2026. ")
	TEXT("Can be changed during a match. Each has its own stored light, which is calculated the first time."),
	ECVF_Default);

static int32 GEvenLampsShown = 2;		// how the lamps are aimed now, 0 to 2

/** Also asked for the names of the stored light files (FM27LiveBridgeActor_StoredLight.cpp) */
int32 FM27EvenLamps()
{
	return GEvenLampsShown;
}

static TAutoConsoleVariable<int32> CVarFM27GreyEvenings(
	TEXT("r.FM27.GreyEvenings"),
	1,
	TEXT("Evenings under thick cloud and in rain. 1 = grey light: green grass, white shirts and grey stands, as in match photos, 0 = the colours of a sunset, olive and brown, as before 30 Dec 2026. ")
	TEXT("Can be changed during a match. Each has its own stored light, which is calculated the first time."),
	ECVF_Default);

static bool GGreyEveningsShown = true;		// which of the two is set now

/** Also asked for the names of the stored light files (FM27LiveBridgeActor_StoredLight.cpp) */
bool FM27GreyEvenings()
{
	return GGreyEveningsShown;
}

namespace FM27Lamps		// named: the build puts several files together
{
	/** Where a lamp points, as a share of the way from the centre spot to the ground below it (below 0 it points at the other half), its share of the
	 *  preset's strength and its cone. Found by a search over all six numbers (parts of the light on the pitch, the players' sides and the stands),
	 *  with the cone and the light profile as the engine works them out. Eight lamps in the same places as before. */
	struct FAim { double X, Y; float Power, InnerDeg, OuterDeg; };
	constexpr FAim Even[2] = { { 0.62, 0.47, 1.43f, 36.0f, 74.0f }, { 0.60, -0.07, 0.67f, 47.5f, 68.0f } };	// the outer lamps, the middle ones
	/** The same search with the strip 1 to 6 m outside the lines: 0.88 of the pitch's average there instead of 0.68, at the darkest spot 0.64 instead of 0.35.
	 *  Every row of the stands counts too, or the upper ones pay for it: they keep at least 0.92 of their light, the front rows get up to 1.4 times as much. */
	constexpr FAim Wide[2] = { { 0.646, 0.545, 1.433f, 40.3f, 79.9f }, { 0.526, 0.178, 0.619f, 49.3f, 67.7f } };
	constexpr FAim Before = { 0.5, 0.5, 1.0f, 40.0f, 62.0f };
}

static TAutoConsoleVariable<int32> CVarFM27DayFloodlights(
	TEXT("r.FM27.DayFloodlights"),
	0,
	TEXT("Clear days and evenings: 0 = four cheap lamps without shadows give the same fill light, 1 = the eight floodlights with shadows. Evenings with ray tracing always use the eight."),
	ECVF_Default);

static TAutoConsoleVariable<int32> CVarFM27LampContact(
	TEXT("r.FM27.LampContact"),
	2,
	TEXT("The floodlights' short shadows at the feet. 2 = our own pass, only around players, ball and goal posts. ")
	TEXT("1 = the engine's, for every pixel of the picture and lamp by lamp. 0 = none. Can be changed during a match. Changes nothing under roofs where every lamp has real shadows."));

static TAutoConsoleVariable<float> CVarFM27GreyClouds(
	TEXT("r.FM27.GreyClouds"),
	1.0f,
	TEXT("Clouded afternoons: 1 = the camera is white-balanced for the light under clouds, concrete and roofs are grey. 0 = as before 28 Dec 2026, with a pink cast. Values between mix the two. Can be changed during a match."),
	ECVF_Default);

static constexpr float LampContactLength = 0.06f;
// In our own pass twice the number gives shadows of the same length and shape. Found by comparing pictures from the TV camera and close up, cause not known.
static constexpr float OwnLampContactLength = 0.12f;

/** Sets who works out the short shadows of a lamp that throws them. */
static void ApplyLampContact(ULightComponent* Lamp)
{
	Lamp->ContactShadowLength = CVarFM27LampContact.GetValueOnGameThread() == 1 ? LampContactLength : 0.0f;
	Lamp->MarkRenderStateDirty();
}

void AFM27LiveBridgeActor::UpdateLampContact()
{
	if (bLampsThroughRoof != WantsLampsThroughRoof() || GEvenLampsShown != FMath::Clamp(CVarFM27EvenLamps.GetValueOnGameThread(), 0, 2)
		|| GGreyEveningsShown != (CVarFM27GreyEvenings.GetValueOnGameThread() != 0))
	{
		SetLightingPreset(LightingPreset);	// r.FM27.LowRoofLamps, r.FM27.EvenLamps or r.FM27.GreyEvenings was changed: sets the same light again
	}
	static float GreyClouds = CVarFM27GreyClouds.GetValueOnGameThread();
	if (GreyClouds != CVarFM27GreyClouds.GetValueOnGameThread())
	{
		GreyClouds = CVarFM27GreyClouds.GetValueOnGameThread();
		SetLightingPreset(LightingPreset);
	}
	const int32 How = CVarFM27LampContact.GetValueOnGameThread();
	FFM27LampContact What;
	for (const ASpotLight* Actor : FloodLightActors)
	{
		USpotLightComponent* Lamp = IsValid(Actor) ? Cast<USpotLightComponent>(Actor->GetLightComponent()) : nullptr;
		if (!Lamp || Lamp->Intensity <= 0.0f || !Lamp->IsVisible() || !Lamp->CastShadows || !Lamp->bCastShadowsFromCinematicObjectsOnly)
		{
			continue;
		}
		if ((How == 1) != (Lamp->ContactShadowLength > 0.0f))
		{
			ApplyLampContact(Lamp);
		}
		if (How == 2)
		{
			FFM27LampContact::FLamp& Out = What.Lamps.AddDefaulted_GetRef();
			Out.Place = Lamp->GetComponentLocation();
			Out.Toward = FVector3f(Lamp->GetForwardVector());
			Out.Power = Lamp->GetColoredLightBrightness();
			Out.CosInner = FMath::Cos(FMath::DegreesToRadians(Lamp->InnerConeAngle));
			Out.CosOuter = FMath::Cos(FMath::DegreesToRadians(Lamp->OuterConeAngle));
			Out.ReachCm = Lamp->AttenuationRadius;
			What.Gloss = Lamp->SpecularScale;
		}
	}
	if (!What.Lamps.IsEmpty())
	{
		What.RayLength = OwnLampContactLength;
		for (const UFM27PoseableMeshComponent* Body : EntityPoseComps)
		{
			if (IsValid(Body) && Body->IsVisible())
			{
				const FVector At = Body->Bounds.Origin;
				const FVector Half = Body->Bounds.BoxExtent.BoundToBox(FVector(40.0, 40.0, 60.0), FVector(110.0, 110.0, 130.0));
				What.Around.Emplace(FVector(At.X - Half.X, At.Y - Half.Y, -5.0), At + Half);
			}
		}
		if (IsValid(BallActor) && BallActor->GetActorLocation().Z < 150.0)
		{
			const FVector At = BallActor->GetActorLocation();
			What.Around.Emplace(FVector(At.X - 15.0, At.Y - 15.0, -5.0), At + FVector(15.0));
		}
		for (const double Side : { -1.0, 1.0 })
		{
			for (const double Post : { -372.0, 372.0 })
			{
				What.Around.Emplace(FVector(Side * 5250.0 - 10.0, Post - 10.0, -5.0), FVector(Side * 5250.0 + 10.0, Post + 10.0, 250.0));
			}
		}
	}
	FM27SetLampContact(MoveTemp(What));
}

static TAutoConsoleVariable<int32> CVarFM27LampShadows(
	TEXT("r.FM27.LampShadows"),
	4,
	TEXT("Nights, rain and clouded evenings: how many of the eight floodlights cast shadows, 4 or 8. With ray tracing always 8."),
	ECVF_Default);

static TAutoConsoleVariable<int32> CVarFM27LowRoofLamps(
	TEXT("r.FM27.LowRoofLamps"),
	1,
	TEXT("Grounds whose roof hangs below the floodlights (107207, 70096158, 1046, 630): 1 = the floodlights shine through the roof and are drawn as at all other grounds. ")
	TEXT("0 = the roof shades the pitch, with a black strip across it. Can be changed during a match. Changes nothing with ray tracing or r.FM27.LampShadows 8."),
	ECVF_Default);

bool AFM27LiveBridgeActor::WantsLampsThroughRoof() const
{
	return bStadiumLowRoof && CVarFM27LowRoofLamps.GetValueOnGameThread() != 0 && CVarFM27LampShadows.GetValueOnGameThread() < 8 && !IsRayTracingEnabled();
}

void AFM27LiveBridgeActor::ApplyLightingAndWeather(
	float TimeOfDay,
	float WetnessStrength,
	int32 PitchPattern,
	float InFogDensity,
	float InWindStrength,
	uint8 InPrecipType,
	float InPrecipIntensity)
{
	CachedTimeOfDay = TimeOfDay;
	CachedWetness = FMath::Clamp(WetnessStrength, 0.0f, 1.0f);
	CachedPitchPattern = PitchPattern;
	CachedFogDensity = FMath::Max(0.0f, InFogDensity);
	CachedWindStrength = FMath::Max(0.0f, InWindStrength);
	CachedPrecipType = InPrecipType;
	CachedPrecipIntensity = FMath::Clamp(InPrecipIntensity, 0.0f, 1.0f);

	int32 Mode = LightingPreset;
	if (Mode <= 0 || Mode > 3)
	{
		const float Hour = (TimeOfDay >= 0.0f && TimeOfDay <= 1.5f) ? (TimeOfDay * 24.0f) : TimeOfDay;
		if (Hour >= 16.5f && Hour < 18.75f)
		{
			Mode = 2; // Golden Hour
		}
		else if (Hour >= 18.75f || Hour < 6.0f)
		{
			Mode = 3; // Night Floodlights
		}
		else
		{
			Mode = 1; // Daylight
		}
	}
	EffectiveLightingMode = Mode;

	int32 WMode = WeatherPreset;
	if (WMode <= 0 || WMode > 5)
	{
		if (CachedPrecipType == EFM27PrecipitationType::Snow)
		{
			WMode = 5;
		}
		else if (CachedPrecipType == EFM27PrecipitationType::HeavyRain
			|| (CachedPrecipType == EFM27PrecipitationType::Rain && CachedPrecipIntensity >= 0.8f))
		{
			WMode = 4;
		}
		else if (CachedPrecipType == EFM27PrecipitationType::Drizzle || CachedPrecipType == EFM27PrecipitationType::Rain)
		{
			WMode = 3;
		}
		else if (CachedFogDensity >= 0.25f || CachedWetness >= 0.45f)
		{
			WMode = 2;
		}
		else
		{
			WMode = 1;
		}
	}
	EffectiveWeatherMode = WMode;

	// C++ FRotator is (Pitch, Yaw, Roll). Negative Pitch aims downward onto the pitch.
	// Phase 1 Broadcast Overhaul: Hardware Ray-Traced Lumen GI + Reflections + VSM + MegaLights.
	FRotator KeyRot(-46.0, 32.0, 0.0);
	float KeyIntensity = 95000.0f;
	float KeyTemp = 5750.0f;
	FLinearColor KeyTint = FLinearColor::White;
	float KeySourceAngle = 4.5f;
	bool bUseSunAtmosphere = true;
	bool bKeyCastShadows = true;
	float SkyIntensity = 1.75f;
	FLinearColor SkyTint(0.92f, 0.95f, 1.0f, 1.0f);
	FLinearColor LowerHemiColor(0.14f, 0.19f, 0.12f, 1.0f);
	// UE divides ExponentialHeightFog FogDensity by 1000 (SceneCore.cpp:404); values below are in real UE units.
	float FogDensity = 0.0020f;
	float FogStartDist = 4500.0f;
	FLinearColor FogInscatter(0.58f, 0.70f, 0.86f, 1.0f);
	float AutoExposureBias = -13.5f;
	float FloodIntensityCd = 0.0f;
	bool bFloodCastShadows = false;
	FLinearColor FloodColor(0.96f, 0.98f, 1.0f, 1.0f);
	float FloodSpecScale = 0.55f;
	float TurfDesat = 0.12f;
	float TurfBright = 1.0f;

	if (bUsePhysicalSunPosition)
	{
		const float LocalHour = (TimeOfDay >= 0.0f && TimeOfDay <= 1.5f) ? (TimeOfDay * 24.0f) : FMath::Clamp(TimeOfDay, 0.0f, 24.0f);
		FRotator PhysRot = KeyRot;
		float ElevDeg = 45.0f;
		float AzDeg = 180.0f;
		if (ComputePhysicalSolarState(LocalHour, PhysRot, ElevDeg, AzDeg))
		{
			LastComputedSunRot = PhysRot;
			LastComputedSunElevationDeg = ElevDeg;
			LastComputedSunAzimuthDeg = AzDeg;
			if (LightingPreset <= 0 || LightingPreset > 3)
			{
				if (ElevDeg < -2.0f)
				{
					Mode = 3;
					EffectiveLightingMode = 3;
				}
				else if (ElevDeg < 14.0f)
				{
					Mode = 2;
					EffectiveLightingMode = 2;
				}
				else
				{
					Mode = 1;
					EffectiveLightingMode = 1;
				}
			}
		}
	}
	else
	{
		LastComputedSunRot = KeyRot;
		LastComputedSunElevationDeg = static_cast<float>(-KeyRot.Pitch);
		LastComputedSunAzimuthDeg = 180.0f;
	}

	// Under a closed roof the weather stays outside: rain and snow only leave the grey daylight that comes through glass.
	if (bStadiumRoofClosed)
	{
		WMode = FMath::Min(WMode, 2);
	}
	// No daylight either: the stadium's own lamps light the match whatever the hour, weather or chosen preset.
	if (bStadiumIndoorLighting)
	{
		Mode = 3;
		WMode = 1;
	}
	EffectiveLightingMode = Mode;
	EffectiveWeatherMode = WMode;

	if (Mode == 2) // Golden Hour (late afternoon sun + warm evening stadium floodlights)
	{
		KeyRot = FRotator(-24.0, 26.0, 0.0);
		KeyIntensity = 62000.0f;
		KeyTemp = 4050.0f;
		KeySourceAngle = 1.15f;
		SkyIntensity = 2.15f;
		SkyTint = FLinearColor(1.0f, 0.87f, 0.74f, 1.0f);
		LowerHemiColor = FLinearColor(0.18f, 0.15f, 0.11f, 1.0f);
		FogDensity = 0.0045f;
		FogStartDist = 4000.0f;
		FogInscatter = FLinearColor(0.84f, 0.66f, 0.48f, 1.0f);
		AutoExposureBias = -12.0f;
		FloodIntensityCd = 1800000.0f;
		bFloodCastShadows = true;
		TurfDesat = 0.06f;
	}
	else if (Mode == 3) // Night Floodlights (floodlights; the stands have their own lamps, see StandLux below)
	{
		KeyRot = FRotator(-75.0, 25.0, 0.0);
		KeyIntensity = 0.0f;
		KeyTemp = 6200.0f;
		bUseSunAtmosphere = false;
		bKeyCastShadows = false;
		SkyIntensity = 0.40f;
		SkyTint = FLinearColor(0.15f, 0.21f, 0.34f, 1.0f);
		LowerHemiColor = FLinearColor(0.05f, 0.07f, 0.09f, 1.0f);
		FogDensity = 0.0025f;
		FogStartDist = 4200.0f;
		FogInscatter = FLinearColor(0.10f, 0.14f, 0.21f, 1.0f);
		// Rain and snow stay a little darker: the wet pitch mirrors the floodlights and turns white first.
		AutoExposureBias = (WMode >= 3) ? -8.25f : -8.05f;
		FloodIntensityCd = 3300000.0f;
		bFloodCastShadows = true;
		FloodColor = FLinearColor(0.96f, 0.98f, 1.0f, 1.0f);
		FloodSpecScale = 0.72f;
		TurfDesat = 0.06f;
	}

	// Override sun direction & atmospheric color temperature with physical NOAA solar solver when active.
	if (bUsePhysicalSunPosition && Mode != 3)
	{
		KeyRot = LastComputedSunRot;
		const float ElevClamped = FMath::Clamp(LastComputedSunElevationDeg, 2.0f, 80.0f);
		const float LowT = FMath::Clamp((ElevClamped - 3.0f) / 22.0f, 0.0f, 1.0f);
		KeyTemp = FMath::Lerp(3450.0f, 5850.0f, LowT);
		KeyIntensity = FMath::Lerp(48000.0f, 98000.0f, FMath::Pow(LowT, 0.7f));
	}

	float EffectiveWetness = (WeatherPreset == 0) ? CachedWetness : 0.0f;
	float SnowCoverage = 0.0f;
	float RainIntensity = 0.0f;
	float SnowIntensity = 0.0f;
	float RainRipples = 0.0f;
	float VolExtinction = (Mode == 3) ? 0.14f : ((Mode == 2) ? 0.10f : 0.0f);
	float VolDist = (Mode == 3) ? 0.65f : 0.45f;
	float FloodVolScatter = (Mode == 3) ? 1.0f : ((Mode == 2) ? 0.8f : 0.0f);
	const bool bDayClear = (Mode == 1 && WMode == 1);
	static const TCHAR* LightNames[] = { TEXT("day"), TEXT("evening"), TEXT("night") };
	GGreyEveningsShown = CVarFM27GreyEvenings.GetValueOnGameThread() != 0;
	const FLinearColor GreyKeyTint(0.955f, 1.0f, 0.82f, 1.0f);
	const bool bGreyEvening = Mode == 2 && WMode >= 2 && WMode <= 4 && GGreyEveningsShown;	// snow has its own light
	StoredLightKind = IsRayTracingEnabled() ? FString() : FString::Printf(TEXT("%s%s%d"), bGreyEvening ? TEXT("g") : TEXT(""), LightNames[FMath::Clamp(Mode, 1, 3) - 1], WMode);
	float ColorContrastVal = (Mode == 3) ? 1.08f : ((Mode == 2) ? 1.06f : (bDayClear ? 1.04f : 1.09f));
	float ColorSaturationVal = (Mode == 2) ? 1.03f : ((Mode == 3) ? 0.98f : 1.08f);
	FLinearColor ColorGainVal = (Mode == 2) ? FLinearColor(1.03f, 0.99f, 0.93f, 1.0f) : FLinearColor(1.0f, 1.0f, 1.0f, 1.0f);
	float BloomIntensityVal = (Mode == 3) ? 0.34f : ((Mode == 2) ? 0.22f : 0.16f);
	float BloomThresholdVal = (Mode == 3) ? 1.4f : ((Mode == 2) ? 2.0f : 2.4f);
	// Broadcast cameras are white-balanced for the match light, so golden hour reads warm, not orange, and white lines and
	// shirts in the sun read white, not cream.
	float WhiteTempVal = (Mode == 2) ? 5150.0f : (bDayClear ? 6000.0f : 6500.0f);
	// Beside FM27 at the same moment, night players looked washed out: darkest parts 0.17 against 0.11, whites 0.78 against
	// 0.87 (screen values). Daylight already has enough contrast, and a steeper curve turns dark shirts into black shapes.
	const float FilmSlopeVal = (Mode == 3) ? 0.98f : (bDayClear ? 0.92f : 0.86f);
	// Softer toe than the film default by day and at golden hour: TV pictures keep detail in shade.
	const float FilmToeVal = (Mode == 3) ? 0.50f : (bDayClear ? 0.44f : 0.42f);
	FLinearColor PrecipTint(0.86f, 0.91f, 0.98f, 1.0f);

	if (WMode == 1 && Mode == 1) // Clear day
	{
		// Shade on grass measured 11-13% of sunlit grass; real matches measure 25-34%, with nearly the same hue as the
		// sunlit grass. A TV camera's white balance takes most of the blue out of the sky light, so the fill is warmer. The
		// white balance for the sun (WhiteTempVal) cools the shade too, and the rest of the warmth here takes that back.
		SkyIntensity = 4.2f;
		SkyTint = FLinearColor(1.0f, 0.89f, 0.78f, 1.0f);
		FloodIntensityCd = 32000000.0f; // 8 lamps -> 16M cd per lamp for broadcast roof-shadow fill
		bFloodCastShadows = true;
		FloodColor = FLinearColor(1.0f, 0.98f, 0.94f, 1.0f);
		// TV cameras open up when most of the view is in shade: over 21 real matches shaded grass is 0.07 (linear) at
		// about half shade, 0.09 near 70% and 0.12 near 81%, and ours was the same throughout. The share of the pitch stands in
		// for the view so the picture does not pump as the camera pans. It is measured for the preset sun only.
		if (!bUsePhysicalSunPosition)
		{
			AutoExposureBias += 0.45f * FMath::Clamp((StadiumPitchDayShade - 0.55f) / 0.25f, 0.0f, 1.0f);
		}
	}
	else if (WMode == 2) // Overcast
	{
		if (Mode != 3) { bKeyCastShadows = false; }
		KeyIntensity *= (Mode == 2) ? 0.20f : 0.22f;
		KeyTemp = (Mode == 2) ? 4400.0f : 6350.0f;
		KeySourceAngle = 14.0f;
		SkyIntensity *= (Mode == 2) ? 1.45f : 1.85f;
		SkyTint = (Mode == 3)
			? FLinearColor(0.18f, 0.23f, 0.32f, 1.0f)
			: ((Mode == 2) ? FLinearColor(0.92f, 0.72f, 0.58f, 1.0f) : FLinearColor(0.78f, 0.83f, 0.90f, 1.0f));
		FogDensity = FMath::Max(FogDensity, (Mode == 3) ? 0.0045f : 0.014f);
		FogStartDist = 2200.0f;
		FogInscatter = (Mode == 3)
			? FLinearColor(0.13f, 0.16f, 0.22f, 1.0f)
			: ((Mode == 2) ? FLinearColor(0.74f, 0.56f, 0.50f, 1.0f) : FLinearColor(0.55f, 0.60f, 0.67f, 1.0f));
		AutoExposureBias += (Mode == 3) ? 0.10f : ((Mode == 2) ? 1.45f : 1.75f);
		TurfDesat = 0.02f;
		EffectiveWetness = (WeatherPreset == 0) ? CachedWetness : 0.15f;
		if (Mode == 2)
		{
			FloodIntensityCd = 5750000.0f;
			bFloodCastShadows = true;
			FloodSpecScale = 0.52f;
			VolExtinction = 0.22f;
			FloodVolScatter = 1.6f;
			ColorGainVal = FLinearColor(1.02f, 0.96f, 0.95f, 1.0f);
			BloomIntensityVal = 0.26f;
			BloomThresholdVal = 1.9f;
			if (bGreyEvening)
			{
				// Thick cloud lets no colour of the sunset through, and the camera is balanced for the floodlights. Measured on match photos at
				// dusk: roofs neutral, red against green of the grass 0.42 to 0.62 (0.73 before). As bright as before.
				KeyTemp = 8000.0f;		// the long way through the air at this height of the sun still takes some blue out
				KeyTint = GreyKeyTint;	// the air also takes some green, which left roofs and fans violet
				KeyIntensity *= 1.18f;	// what the greyer air below takes
				SkyTint = FLinearColor(0.565f, 0.600f, 0.606f, 1.0f);
				FogInscatter = FLinearColor(0.575f, 0.595f, 0.64f, 1.0f);
				ColorGainVal = FLinearColor(0.975f, 0.975f, 0.96f, 1.0f);
				WhiteTempVal = 6500.0f;
			}
		}
		else
		{
			VolExtinction = (Mode == 3) ? 0.25f : 0.12f;
			FloodVolScatter = (Mode == 3) ? 1.4f : 0.0f;
			ColorGainVal = FLinearColor(1.0f, 0.985f, 0.985f, 1.0f);
			if (Mode == 1)
			{
				// The light under our clouds has 15% more red than green, and the neutral sky does not make up for it as the blue one
				// does in rain. Concrete came out at 1.12, in match photos it is 1.00. The brightness stays.
				const FLinearColor Balanced(0.945f, 1.000f, 0.984f, 1.0f);
				ColorGainVal += (Balanced - ColorGainVal) * FMath::Clamp(CVarFM27GreyClouds.GetValueOnGameThread(), 0.0f, 1.5f);
			}
		}
		ColorContrastVal = 1.06f;
		ColorSaturationVal = (Mode == 2) ? 1.00f : 1.06f;
	}
	else if (WMode == 3) // Rain
	{
		if (Mode != 3) { bKeyCastShadows = false; }
		KeyIntensity *= (Mode == 2) ? 0.14f : 0.20f;
		KeyTemp = (Mode == 2) ? 4800.0f : 6500.0f;
		KeySourceAngle = 16.0f;
		SkyIntensity *= (Mode == 2) ? 1.35f : 1.95f;
		SkyTint = (Mode == 3)
			? FLinearColor(0.15f, 0.21f, 0.32f, 1.0f)
			: ((Mode == 2) ? FLinearColor(0.74f, 0.62f, 0.66f, 1.0f) : FLinearColor(0.70f, 0.78f, 0.88f, 1.0f));
		FogDensity = FMath::Max(FogDensity, (Mode == 3) ? 0.0055f : 0.014f);
		FogStartDist = 2000.0f;
		FogInscatter = (Mode == 3)
			? FLinearColor(0.10f, 0.14f, 0.22f, 1.0f)
			: ((Mode == 2) ? FLinearColor(0.62f, 0.50f, 0.52f, 1.0f) : FLinearColor(0.46f, 0.54f, 0.64f, 1.0f));
		AutoExposureBias += (Mode == 3) ? 0.05f : ((Mode == 2) ? 2.05f : 2.10f);
		if (Mode == 2)
		{
			FloodIntensityCd = 7300000.0f;
			bFloodCastShadows = true;
			FloodSpecScale = 0.68f;
		}
		else
		{
			FloodIntensityCd *= 1.10f;
			FloodSpecScale = 0.74f;
		}
		TurfDesat = 0.10f;
		TurfBright = 0.98f;
		EffectiveWetness = (WeatherPreset == 0) ? FMath::Max(CachedWetness, 0.60f) : 0.72f;
		RainIntensity = (WeatherPreset == 0) ? FMath::Clamp(CachedPrecipIntensity, 0.35f, 0.85f) : 0.68f;
		RainRipples = 0.68f;
		VolExtinction = (Mode == 3) ? 0.35f : ((Mode == 2) ? 0.40f : 0.20f);
		FloodVolScatter = (Mode == 3) ? 2.0f : ((Mode == 2) ? 2.2f : 0.0f);
		ColorContrastVal = 1.08f;
		ColorSaturationVal = 1.04f;
		ColorGainVal = (Mode == 2) ? FLinearColor(1.01f, 0.96f, 0.98f, 1.0f) : FLinearColor(1.0f, 0.985f, 0.99f, 1.0f);
		BloomIntensityVal = (Mode == 3) ? 0.34f : ((Mode == 2) ? 0.32f : 0.20f);
		BloomThresholdVal = (Mode == 3) ? 1.6f : ((Mode == 2) ? 1.7f : 2.2f);
		PrecipTint = (Mode == 3)
			? FLinearColor(0.90f, 0.94f, 1.0f, 1.0f)
			: ((Mode == 2) ? (bGreyEvening ? FLinearColor(0.88f, 0.92f, 0.97f, 1.0f) : FLinearColor(0.95f, 0.90f, 0.92f, 1.0f)) : FLinearColor(0.84f, 0.90f, 0.96f, 1.0f));
		if (bGreyEvening)		// as on clouded evenings above
		{
			KeyTemp = 8000.0f;
			KeyTint = GreyKeyTint;
			KeyIntensity *= 1.18f;
			SkyTint = FLinearColor(0.484f, 0.514f, 0.519f, 1.0f);
			FogInscatter = FLinearColor(0.510f, 0.528f, 0.568f, 1.0f);
			ColorGainVal = FLinearColor(0.950f, 0.978f, 0.955f, 1.0f);
			WhiteTempVal = 6500.0f;
		}
	}
	else if (WMode == 4) // Heavy Rain
	{
		if (Mode != 3) { bKeyCastShadows = false; }
		KeyIntensity *= (Mode == 2) ? 0.10f : 0.14f;
		KeyTemp = (Mode == 2) ? 5000.0f : 6700.0f;
		KeySourceAngle = 18.0f;
		SkyIntensity *= (Mode == 2) ? 1.65f : 1.90f;
		SkyTint = (Mode == 3)
			? FLinearColor(0.12f, 0.18f, 0.29f, 1.0f)
			: ((Mode == 2) ? FLinearColor(0.52f, 0.50f, 0.60f, 1.0f) : FLinearColor(0.60f, 0.69f, 0.82f, 1.0f));
		FogDensity = FMath::Max(FogDensity, (Mode == 3) ? 0.0085f : 0.022f);
		FogStartDist = 1600.0f;
		FogInscatter = (Mode == 3)
			? FLinearColor(0.09f, 0.13f, 0.20f, 1.0f)
			: ((Mode == 2) ? FLinearColor(0.46f, 0.42f, 0.48f, 1.0f) : FLinearColor(0.42f, 0.50f, 0.60f, 1.0f));
		AutoExposureBias += (Mode == 3) ? 0.08f : ((Mode == 2) ? 2.35f : 2.25f);
		if (Mode == 2)
		{
			FloodIntensityCd = 8900000.0f;
			bFloodCastShadows = true;
			FloodSpecScale = 0.74f;
		}
		else
		{
			FloodIntensityCd *= 1.15f;
			FloodSpecScale = 0.78f;
		}
		TurfDesat = 0.12f;
		TurfBright = 0.94f;
		EffectiveWetness = 1.0f;
		RainIntensity = 1.0f;
		RainRipples = 1.0f;
		VolExtinction = (Mode == 3) ? 0.55f : ((Mode == 2) ? 0.55f : 0.30f);
		FloodVolScatter = (Mode == 3) ? 2.8f : ((Mode == 2) ? 3.0f : 0.0f);
		ColorContrastVal = 1.10f;
		ColorSaturationVal = 1.06f;
		ColorGainVal = (Mode == 2) ? FLinearColor(1.00f, 0.96f, 0.99f, 1.0f) : FLinearColor(0.94f, 0.97f, 1.05f, 1.0f);
		BloomIntensityVal = (Mode == 3) ? 0.38f : ((Mode == 2) ? 0.36f : 0.24f);
		BloomThresholdVal = (Mode == 3) ? 1.5f : ((Mode == 2) ? 1.6f : 2.1f);
		PrecipTint = (Mode == 3)
			? FLinearColor(0.93f, 0.96f, 1.0f, 1.0f)
			: ((Mode == 2) ? (bGreyEvening ? FLinearColor(0.88f, 0.92f, 0.97f, 1.0f) : FLinearColor(0.96f, 0.91f, 0.94f, 1.0f)) : FLinearColor(0.86f, 0.92f, 0.98f, 1.0f));
		if (bGreyEvening)		// as on clouded evenings above
		{
			KeyTemp = 8000.0f;
			KeyTint = GreyKeyTint;
			KeyIntensity *= 1.18f;
			SkyTint = FLinearColor(0.382f, 0.406f, 0.410f, 1.0f);
			FogInscatter = FLinearColor(0.419f, 0.434f, 0.467f, 1.0f);
			ColorGainVal = FLinearColor(0.950f, 0.978f, 0.955f, 1.0f);	// less red than under dry cloud: the lamps give most of the light and wet grass was olive
			WhiteTempVal = 6500.0f;
		}
	}
	else if (WMode == 5) // Snow
	{
		if (Mode != 3) { bKeyCastShadows = false; }
		KeyIntensity *= (Mode == 2) ? 0.18f : 0.20f;
		KeyTemp = (Mode == 2) ? 5200.0f : 6600.0f;
		KeySourceAngle = 18.0f;
		SkyIntensity *= (Mode == 2) ? 1.95f : 1.90f;
		SkyTint = (Mode == 3)
			? FLinearColor(0.22f, 0.28f, 0.38f, 1.0f)
			: ((Mode == 2) ? FLinearColor(0.86f, 0.78f, 0.80f, 1.0f) : FLinearColor(0.84f, 0.90f, 0.98f, 1.0f));
		FogDensity = FMath::Max(FogDensity, (Mode == 3) ? 0.008f : 0.016f);
		FogStartDist = 1600.0f;
		FogInscatter = (Mode == 3)
			? FLinearColor(0.14f, 0.18f, 0.25f, 1.0f)
			: ((Mode == 2) ? FLinearColor(0.72f, 0.64f, 0.68f, 1.0f) : FLinearColor(0.68f, 0.75f, 0.85f, 1.0f));
		AutoExposureBias += (Mode == 3) ? -0.20f : ((Mode == 2) ? 0.55f : 1.55f);
		if (Mode == 2)
		{
			FloodIntensityCd = 5750000.0f;
			bFloodCastShadows = true;
		}
		TurfDesat = 0.16f;
		TurfBright = 0.72f;	// the grass between the snow is dark in FC 27 too, and the snow stands out against it
		EffectiveWetness = 0.20f;
		// 0.4 is a light dusting. 1 is heavy snow as in FC 27, about a quarter of the pitch white, so that players in white stay easy to see.
		SnowCoverage = (WeatherPreset == 0) ? FMath::Lerp(0.4f, 1.0f, FMath::SmoothStep(0.1f, 0.85f, CachedPrecipIntensity)) : 1.0f;
		SnowIntensity = (WeatherPreset == 0) ? FMath::Clamp(CachedPrecipIntensity, 0.45f, 1.0f) : 0.88f;
		VolExtinction = (Mode == 3) ? 0.45f : ((Mode == 2) ? 0.45f : 0.25f);
		FloodVolScatter = (Mode == 3) ? 2.2f : ((Mode == 2) ? 2.0f : 0.0f);
		ColorContrastVal = 1.06f;
		ColorSaturationVal = 0.94f;
		ColorGainVal = (Mode == 2) ? FLinearColor(1.01f, 0.98f, 0.98f, 1.0f) : FLinearColor(0.97f, 0.99f, 1.03f, 1.0f);
		BloomIntensityVal = (Mode == 3) ? 0.34f : ((Mode == 2) ? 0.32f : 0.26f);
		BloomThresholdVal = (Mode == 3) ? 1.6f : ((Mode == 2) ? 1.8f : 2.1f);
		PrecipTint = FLinearColor(0.95f, 0.97f, 1.0f, 1.0f);
	}

	if (bStadiumRoofClosed)
	{
		EffectiveWetness = 0.0f;
	}
	else if (WeatherPreset == 0 && CachedFogDensity > 0.01f)
	{
		FogDensity = FMath::Max(FogDensity, 0.0020f + CachedFogDensity * 0.025f);
	}

	// With HWRT Lumen GI enabled, sunlit turf naturally bounces green/warm fill into shaded stands
	// and players, so Day/Golden Clear no longer need the artificial solid-lower-hemisphere boost.
	const bool bClearWeather = (WMode == 1);
	bool bSolidLowerHemi = false;
	float AOIntensityVal = 0.65f;
	float LocalExpShadow = (Mode == 1 && bClearWeather) ? 0.78f : 0.70f;
	float LocalExpHighlight = 0.86f;
	// Light on the stands: rows of lamps that exist only in the stored light (standLamps in bake.cpp), which costs nothing per frame.
	// Set against real matches, where the lower tiers are 0 to 3 stops darker than the lit pitch and the upper ones 2 to 4.
	// Until a stadium's file is there, four lamps without shadows give the stands about the same, and the pitch a little.
	static constexpr float StandLux[3][5] = {	// day, evening, night; clear, overcast, rain, heavy rain, snow
		{ 20000.0f, 0.0f, 0.0f, 0.0f, 0.0f },
		{ 5000.0f, 2200.0f, 2200.0f, 2200.0f, 2200.0f },
		{ 750.0f, 750.0f, 750.0f, 750.0f, 750.0f } };
	StandLampLux = bStadiumIndoorLighting ? 0.0f : StandLux[FMath::Clamp(Mode, 1, 3) - 1][FMath::Clamp(WMode, 1, 5) - 1];
	float StandCanopyLux = StandLampLux * 0.2f;
	float StandCanopyHeight = 2200.0f;
	if (Mode == 3)
	{
		bSolidLowerHemi = true;
		LowerHemiColor = FLinearColor(1.5f, 2.0f, 1.5f, 1.0f);
		AOIntensityVal = 0.65f;
		LocalExpShadow = (WMode >= 3) ? 0.74f : 0.90f;	// dry nights: no lift of the dark parts, black hair and boots stay black
		LocalExpHighlight = 0.92f;
		if (bClearWeather)
		{
			TurfBright *= 0.92f;
		}
		if (WMode <= 2)
		{
			TurfDesat = FMath::Max(TurfDesat, 0.18f);	// floodlit grass in FC 27 and on TV is greyer than ours was
		}
		if (bStadiumIndoorLighting)
		{
			// A hall keeps its house lights on and its roof throws light back, so every tier is lit. These lamps fade slowly
			// instead of with the square of the distance, which left the upper tiers black. The pitch lamps give back what
			// the house lights add to the grass.
			StandCanopyLux = 200.0f;
			StandCanopyHeight = 3500.0f;
			FloodIntensityCd *= 0.86f;
		}
	}

	// Day overcast read brighter and bluer than a sunny day: its key light is unshadowed (so it reaches
	// seats under the roofs) and exposure is lifted 1.75 stops. Make it greyer and gloomier: cut exposure,
	// give most of it back to the turf, desaturate, neutral grey fill and fog, and a grey sky (applied to
	// SkyAtmosphere below, before the sky light recapture, so the stand fill picks up the grey sky).
	const bool bDayOvercast = (Mode == 1 && WMode == 2);
	const float Gloom = bDayOvercast ? FMath::Clamp(DayOvercastGloom, 0.0f, 2.0f) : 0.0f;
	const float GloomTint = FMath::Min(Gloom, 1.0f);
	// The sky keeps the look it has at gloom 0.6 whatever the scene gloom: its luminance factor below
	// undoes the extra exposure cut.
	const float SkyGloom = bDayOvercast ? 0.6f : 0.0f;
	const float SkyGrey = bGreyEvening ? 0.85f : SkyGloom;		// clouded evenings: greyer than by day, a low sun leaves more blue in the sky
	if (bDayOvercast)
	{
		AutoExposureBias -= 0.55f * Gloom;
		TurfBright *= FMath::Pow(2.0f, 0.40f * Gloom);
		ColorSaturationVal -= 0.10f * Gloom;
		SkyTint = FMath::Lerp(SkyTint, FLinearColor(0.80f, 0.82f, 0.85f, 1.0f), GloomTint);
		FogInscatter = FMath::Lerp(FogInscatter, FLinearColor(0.60f, 0.62f, 0.65f, 1.0f), GloomTint);
		// Light haze in the air. UE divides FogDensity by 1000 (SceneCore.cpp), so the presets' 0.00002-0.0001
		// is invisible; 0.02 (UE's default, fog 1) gives about 8% haze on the far stand from the stands camera.
		FogDensity = FMath::Max(FogDensity, 0.02f * FMath::Clamp(DayOvercastFog, 0.0f, 8.0f));
		FogStartDist = 1500.0f;
	}
	LastAutoExposureBias = AutoExposureBias;

	if (SkyAtmosphereComp)
	{
		if (!bSkyAtmoDefaultsCached)
		{
			SkyAtmoDefaultRayleighScale = SkyAtmosphereComp->RayleighScatteringScale;
			SkyAtmoDefaultRayleighColor = SkyAtmosphereComp->RayleighScattering;
			SkyAtmoDefaultMieScale = SkyAtmosphereComp->MieScatteringScale;
			SkyAtmoDefaultLuminance = SkyAtmosphereComp->SkyLuminanceFactor;
			bSkyAtmoDefaultsCached = true;
		}
		// Grey overcast sky: wavelength-neutral Rayleigh (white, not blue), more Mie haze, slightly dimmed.
		// Both are 0 outside overcast days and grey evenings, which restores the level defaults.
		SkyAtmosphereComp->SetRayleighScatteringScale(SkyAtmoDefaultRayleighScale);
		SkyAtmosphereComp->SetRayleighScattering(FMath::Lerp(SkyAtmoDefaultRayleighColor, FLinearColor(0.55f, 0.55f, 0.55f, 1.0f), SkyGrey));
		SkyAtmosphereComp->SetMieScatteringScale(SkyAtmoDefaultMieScale * (1.0f + 2.0f * SkyGrey));
		SkyAtmosphereComp->SetSkyLuminanceFactor(SkyAtmoDefaultLuminance * ((1.0f - 0.15f * SkyGloom) * FMath::Pow(2.0f, 0.55f * (Gloom - SkyGloom))));
	}

	if (KeyLightActor)
	{
		KeyLightActor->SetActorRotation(KeyRot);
		if (UDirectionalLightComponent* DLC = Cast<UDirectionalLightComponent>(KeyLightActor->GetLightComponent()))
		{
			DLC->SetAtmosphereSunLight(bUseSunAtmosphere);
			DLC->SetAtmosphereSunLightIndex(0);
			DLC->SetCastShadows(bKeyCastShadows);
			DLC->SetIntensity(KeyIntensity);
			DLC->bUseTemperature = true;
			DLC->SetTemperature(KeyTemp);
			DLC->SetLightColor(KeyTint);
			DLC->LightSourceAngle = KeySourceAngle;
			DLC->SetDynamicShadowDistanceMovableLight(15000.0f);
			DLC->SetDynamicShadowCascades(4);
			DLC->SetShadowBias(0.22f);
			DLC->SetShadowSlopeBias(0.32f);
			if (!GetWorld() || !GetWorld()->IsGameWorld())		// in a match UpdateSunShadow sets these
			{
				DLC->SetCascadeDistributionExponent(2.8f);
				DLC->ContactShadowLength = 0.06f;
			}
			DLC->MarkRenderStateDirty();
		}
	}
	if (SkyLightActor)
	{
		if (USkyLightComponent* SLC = SkyLightActor->GetLightComponent())
		{
			SLC->SetCastShadows(StoredLight.IsValid());
			if (SLC->bLowerHemisphereIsBlack != bSolidLowerHemi)
			{
				// The scene proxy reads this flag at creation, so a flip needs a render state rebuild.
				SLC->bLowerHemisphereIsBlack = bSolidLowerHemi;
				SLC->MarkRenderStateDirty();
			}
			SLC->SetLowerHemisphereColor(LowerHemiColor);
			if (SLC->SourceType != SLS_CapturedScene || SLC->bRealTimeCapture)
			{
				SLC->SourceType = SLS_CapturedScene;
				SLC->SetRealTimeCapture(false);
				SLC->MarkRenderStateDirty();
			}
			// SetLightColor stores 8 bits per channel and cuts anything above 1, so the part above 1 goes into the intensity.
			const float TintPeak = FMath::Max3(1.0f, SkyTint.R, FMath::Max(SkyTint.G, SkyTint.B));
			SLC->SetIntensity(SkyIntensity * TintPeak);
			SLC->SetLightColor(FLinearColor(SkyTint.R / TintPeak, SkyTint.G / TintPeak, SkyTint.B / TintPeak, 1.0f));
		}
	}
	if (HeightFogActor)
	{
		if (UExponentialHeightFogComponent* HFC = HeightFogActor->GetComponent())
		{
			HFC->SetFogDensity(FogDensity);
			HFC->SetStartDistance(FogStartDist);
			HFC->SetFogInscatteringColor(FogInscatter);
			const bool bEnableVolFog = (Mode == 3) || (Mode == 2 && WMode >= 2) || (WMode >= 3);
			HFC->SetVolumetricFog(bEnableVolFog);
			HFC->SetVolumetricFogScatteringDistribution(VolDist);
			HFC->SetVolumetricFogAlbedo(FColor(214, 230, 248, 255));
			HFC->SetVolumetricFogExtinctionScale(VolExtinction);
			HFC->SetVolumetricFogDistance(16000.0f);
			HFC->MarkRenderStateDirty();
		}
	}
	if (PostProcessActor)
	{
		PostProcessActor->Settings.bOverride_DynamicGlobalIlluminationMethod = true;
		PostProcessActor->Settings.DynamicGlobalIlluminationMethod = EDynamicGlobalIlluminationMethod::Lumen;
		PostProcessActor->Settings.bOverride_ReflectionMethod = true;
		PostProcessActor->Settings.ReflectionMethod = EReflectionMethod::Lumen;
		PostProcessActor->Settings.bOverride_LumenSceneLightingQuality = true;
		PostProcessActor->Settings.LumenSceneLightingQuality = 2.0f;
		PostProcessActor->Settings.bOverride_LumenFinalGatherQuality = true;
		PostProcessActor->Settings.LumenFinalGatherQuality = 2.0f;
		PostProcessActor->Settings.bOverride_LumenReflectionQuality = true;
		PostProcessActor->Settings.LumenReflectionQuality = 2.0f;
		PostProcessActor->Settings.bOverride_LumenRayLightingMode = true;
		PostProcessActor->Settings.LumenRayLightingMode = ELumenRayLightingModeOverride::HitLighting;
		PostProcessActor->Settings.bOverride_bMegaLights = true;
		PostProcessActor->Settings.bMegaLights = true;
		PostProcessActor->Settings.bOverride_AutoExposureMethod = true;
		PostProcessActor->Settings.AutoExposureMethod = EAutoExposureMethod::AEM_Manual;
		PostProcessActor->Settings.bOverride_AutoExposureApplyPhysicalCameraExposure = true;
		PostProcessActor->Settings.AutoExposureApplyPhysicalCameraExposure = false;
		PostProcessActor->Settings.bOverride_AutoExposureBias = true;
		PostProcessActor->Settings.AutoExposureBias = AutoExposureBias;
		PostProcessActor->Settings.bOverride_FilmSlope = true;
		PostProcessActor->Settings.FilmSlope = FilmSlopeVal;
		PostProcessActor->Settings.bOverride_FilmToe = true;
		PostProcessActor->Settings.FilmToe = FilmToeVal;
		PostProcessActor->Settings.bOverride_WhiteTemp = true;
		PostProcessActor->Settings.WhiteTemp = WhiteTempVal;
		PostProcessActor->Settings.bOverride_FilmShoulder = true;
		PostProcessActor->Settings.FilmShoulder = 0.34f;
		PostProcessActor->Settings.bOverride_ColorSaturation = true;
		PostProcessActor->Settings.ColorSaturation = FVector4(ColorSaturationVal, ColorSaturationVal, ColorSaturationVal, 1.0f);
		// Night: mute the dark end so the stands (and their red) sit well below the lit, saturated pitch.
		PostProcessActor->Settings.bOverride_ColorSaturationShadows = (Mode == 3);
		PostProcessActor->Settings.ColorSaturationShadows = FVector4(0.45f, 0.45f, 0.45f, 1.0f);
		PostProcessActor->Settings.bOverride_ColorCorrectionShadowsMax = (Mode == 3);
		PostProcessActor->Settings.ColorCorrectionShadowsMax = 0.12f;
		PostProcessActor->Settings.bOverride_ColorContrast = true;
		PostProcessActor->Settings.ColorContrast = FVector4(ColorContrastVal, ColorContrastVal, ColorContrastVal, 1.0f);
		PostProcessActor->Settings.bOverride_ColorGain = true;
		PostProcessActor->Settings.ColorGain = FVector4(ColorGainVal.R, ColorGainVal.G, ColorGainVal.B, 1.0f);
		// Broadcast cameras sharpen edges in the camera; without it players are softer than FM27's at the same size.
		PostProcessActor->Settings.bOverride_Sharpen = true;
		PostProcessActor->Settings.Sharpen = 0.0f;
		PostProcessActor->Settings.bOverride_BloomIntensity = true;
		PostProcessActor->Settings.BloomIntensity = BloomIntensityVal;
		PostProcessActor->Settings.bOverride_BloomThreshold = true;
		PostProcessActor->Settings.BloomThreshold = BloomThresholdVal;
		PostProcessActor->Settings.bOverride_AmbientOcclusionIntensity = true;
		PostProcessActor->Settings.AmbientOcclusionIntensity = AOIntensityVal;
		PostProcessActor->Settings.bOverride_MotionBlurAmount = true;
		// Half-open shutter of a 50 Hz broadcast camera (10 ms), whatever our own frame rate is. Provisional until motion is checked.
		PostProcessActor->Settings.MotionBlurAmount = 0.5f;
		PostProcessActor->Settings.bOverride_MotionBlurMax = true;
		PostProcessActor->Settings.MotionBlurMax = 3.0f;
		PostProcessActor->Settings.bOverride_MotionBlurTargetFPS = true;
		PostProcessActor->Settings.MotionBlurTargetFPS = 50;
		PostProcessActor->Settings.bOverride_LocalExposureMethod = true;
		PostProcessActor->Settings.LocalExposureMethod = ELocalExposureMethod::Bilateral;
		PostProcessActor->Settings.bOverride_LocalExposureHighlightContrastScale = true;
		PostProcessActor->Settings.LocalExposureHighlightContrastScale = LocalExpHighlight;
		PostProcessActor->Settings.bOverride_LocalExposureShadowContrastScale = true;
		PostProcessActor->Settings.LocalExposureShadowContrastScale = LocalExpShadow;
	}
	UTextureLightProfile* FloodIes = LoadObject<UTextureLightProfile>(nullptr, TEXT("/Game/Gate3/Lighting/IES_StadiumFloodlight.IES_StadiumFloodlight"));
	const FVector MidfieldTarget(0.0, 0.0, 0.0);
	// Four lamps along each long side, as under a stand roof. Four lamps in the corners gave every player one long, heavy
	// shadow; with eight the shadows are half as deep. The level holds four lamps, the others are made here.
	static constexpr double FloodLampX[4] = { -5000.0, -1700.0, 1700.0, 5000.0 };
	static constexpr int32 FloodLampCount = 8;
	FloodLightActors.RemoveAll([](const TObjectPtr<ASpotLight>& SL) { return !IsValid(SL); });
	const int32 LevelLampCount = FloodLightActors.Num();
	for (int32 LampIdx = LevelLampCount; LevelLampCount > 0 && LampIdx < FloodLampCount; ++LampIdx)
	{
		FActorSpawnParameters Params;
		Params.ObjectFlags |= RF_Transient;
		Params.Name = MakeUniqueObjectName(GetLevel(), ASpotLight::StaticClass(), *FString::Printf(TEXT("Light_FloodTower_%d"), LampIdx));
		Params.OverrideLevel = GetLevel();
		ASpotLight* Lamp = GetWorld()->SpawnActor<ASpotLight>(FVector(0.0, 0.0, 2950.0), FRotator::ZeroRotator, Params);
		if (!Lamp)
		{
			break;
		}
		GiveLabel(Lamp, FString::Printf(TEXT("Light_FloodTower_%d"), LampIdx));
		Lamp->SetMobility(EComponentMobility::Movable);
		FloodLightActors.Add(Lamp);
	}
	// The presets give the strength of one of four lamps. Dry nights get less light in all: the grass was brighter than on TV.
	const bool bEveningClear = Mode == 2 && WMode == 1 && !IsRayTracingEnabled();
	bLampsThroughRoof = WantsLampsThroughRoof();
	GEvenLampsShown = FMath::Clamp(CVarFM27EvenLamps.GetValueOnGameThread(), 0, 2);
	const bool bRoofNeedsAllLamps = bStadiumRoofBlocksLamps && !bLampsThroughRoof && !IsRayTracingEnabled();
	const bool bCheapDayLamps = (bDayClear || bEveningClear) && !bRoofNeedsAllLamps && CVarFM27DayFloodlights.GetValueOnGameThread() == 0;
	const bool bHalfLampShadows = CVarFM27LampShadows.GetValueOnGameThread() < 8 && !bRoofNeedsAllLamps && !IsRayTracingEnabled();
	const float LampIntensityCd = FloodIntensityCd * 4.0f / FMath::Max(FloodLightActors.Num(), 1) * ((Mode == 3 && (WMode <= 2 || WMode == 5)) ? 0.72f : 1.0f);
	for (int32 LampIdx = 0; LampIdx < FloodLightActors.Num(); ++LampIdx)
	{
		ASpotLight* SL = FloodLightActors[LampIdx];
		if (bCheapDayLamps)
		{
			// Same light at the centre spot as the eight floodlights of a clear day (32M cd): 22,300 lux on the grass, 13,200 on
			// a player's side facing a touchline, 9,800 facing a goal. Evenings use the same lamps, dimmed to their preset. Four
			// far lamps, one per side of the pitch. Their reach ends at the far stand and their cones at the other two, which
			// keeps the stands as bright as before. No shadows: eight faint ones under the sun do not show.
			struct FDayLamp { double Yaw; float Lux, InnerDeg, OuterDeg, ReachCm; };
			static constexpr FDayLamp DayLamps[4] = {
				{ 90.0, 14700.0f, 9.5f, 12.0f, 3800.0f }, { -90.0, 14700.0f, 9.5f, 12.0f, 3800.0f },
				{ 0.0, 10900.0f, 6.2f, 8.6f, 5600.0f }, { 180.0, 10900.0f, 6.2f, 8.6f, 5600.0f } };
			static constexpr float DistCm = 30000.0f, FadePower = 0.3f;
			if (USpotLightComponent* SLC = Cast<USpotLightComponent>(SL->GetLightComponent()))
			{
				const FDayLamp& Lamp = DayLamps[LampIdx % 4];
				const FRotator Aim(-26.0, Lamp.Yaw, 0.0);
				const float RadiusCm = DistCm + Lamp.ReachCm;
				const float CentreFade = FMath::Pow(1.0f - FMath::Square(DistCm / RadiusCm), FadePower);
				SL->SetActorLocationAndRotation(Aim.Vector() * -DistCm, Aim);
				SLC->SetUseInverseSquaredFalloff(false);	// the intensity is then in lux
				SLC->SetLightFalloffExponent(FadePower);
				SLC->SetAttenuationRadius(RadiusCm);
				SLC->SetInnerConeAngle(Lamp.InnerDeg);
				SLC->SetOuterConeAngle(Lamp.OuterDeg);
				SLC->SetSourceRadius(0.0f);
				SLC->SetIESTexture(nullptr);
				SLC->SetCastShadows(false);
				SLC->ContactShadowLength = 0.0f;
				SLC->SetLightColor(FloodColor);
				SLC->SetSpecularScale(FloodSpecScale);
				SLC->SetVolumetricScatteringIntensity(0.0f);
				SLC->SetIndirectLightingIntensity(1.2f);	// as the floodlights on a clear day
				SLC->SetIntensity(LampIdx < 4 ? Lamp.Lux * (FloodIntensityCd / 32000000.0f) / CentreFade : 0.0f);
				SLC->MarkRenderStateDirty();
			}
			continue;
		}
		SL->SetActorLocation(FVector(FloodLampX[LampIdx % 4], (LampIdx / 4) % 2 ? 3500.0 : -3500.0, 2950.0));
		if (USpotLightComponent* SLC = Cast<USpotLightComponent>(SL->GetLightComponent()))
		{
			SLC->SetUseInverseSquaredFalloff(true);
			const int32 Place = FMath::Abs(FloodLampX[LampIdx % 4]) > 3000.0 ? 0 : 1;
			const FM27Lamps::FAim& Aim = GEvenLampsShown == 0 ? FM27Lamps::Before : (GEvenLampsShown == 1 ? FM27Lamps::Even : FM27Lamps::Wide)[Place];
			const FVector TowerPos = SL->GetActorLocation();
			const FRotator AimRot = (MidfieldTarget + FVector(TowerPos.X * Aim.X, TowerPos.Y * Aim.Y, 0.0) - TowerPos).Rotation();
			SL->SetActorRotation(AimRot);
			SLC->SetIntensityUnits(ELightUnits::Candelas);
			SLC->SetInnerConeAngle(Aim.InnerDeg);
			SLC->SetOuterConeAngle(Aim.OuterDeg);
			SLC->SetAttenuationRadius(18500.0f);
			// 2.4 m wide: at 10 m the shadows were smears without a player's shape. Haze and lit stands also send light back
			// from every side, which the lamps and one bounce do not: without the extra bounce the shade under an arm was black.
			SLC->SetSourceRadius(350.0f);
			SLC->SetIndirectLightingIntensity(Mode == 3 ? 1.5f : (bDayClear ? 1.2f : 1.0f));
			SLC->bAllowMegaLights = true;
			SLC->MegaLightsShadowMethod = EMegaLightsShadowMethod::RayTracing;
			if (FloodIes)
			{
				SLC->SetIESTexture(FloodIes);
				SLC->SetUseIESBrightness(false);
			}
			// Every second lamp, crosswise, so that a player's faint shadows still point in four directions. Each shadowed
			// lamp costs about 0.55 ms at 2560x1369.
			const bool bLampShadows = bFloodCastShadows && (!bHalfLampShadows || (LampIdx + LampIdx / 4) % 2 == 0);
			SLC->SetCastShadows(bLampShadows);
			// The lamps draw no shadow maps, only the short contact shadows at the feet. The engine left the maps out by itself, but only until the
			// lamps entered the scene again: after a change of light all of the stadium was drawn into them (2.7 ms). Nothing here counts as cinematic.
			SLC->bCastShadowsFromCinematicObjectsOnly = bHalfLampShadows;
			SLC->ShadowResolutionScale = 1.0f;
			SLC->SetShadowBias(0.08f);
			SLC->SetShadowSlopeBias(0.16f);
			SLC->ContactShadowLength = (bLampShadows || !bHalfLampShadows) ? LampContactLength : 0.0f;
			if (bLampShadows && bHalfLampShadows)		// under roofs where every lamp has real shadows nothing changes
			{
				ApplyLampContact(SLC);
			}
			SLC->SetLightColor(FloodColor);
			SLC->SetSpecularScale(FloodSpecScale);
			SLC->SetVolumetricScatteringIntensity(FloodVolScatter);
			SLC->SetIntensity(LampIntensityCd * Aim.Power);
			SLC->MarkRenderStateDirty();
		}
	}
	for (APointLight* PL : StandCanopyLightActors)
	{
		if (!IsValid(PL))
		{
			continue;
		}
		if (UPointLightComponent* PLC = Cast<UPointLightComponent>(PL->GetLightComponent()))
		{
			const FVector LampPos = PL->GetActorLocation();
			PL->SetActorLocation(FVector(LampPos.X, LampPos.Y, StandCanopyHeight));
			PLC->SetUseInverseSquaredFalloff(false);	// the intensity is then in lux
			PLC->SetLightFalloffExponent(1.0f);
			PLC->SetIntensityUnits(ELightUnits::Candelas);
			PLC->SetAttenuationRadius(26000.0f);
			PLC->SetSourceRadius(150.0f);
			PLC->bAllowMegaLights = true;
			PLC->SetCastShadows(false);
			PLC->SetSpecularScale(0.20f);
			PLC->SetLightColor(FLinearColor(0.95f, 0.97f, 1.0f, 1.0f));
			PLC->SetIntensity(StandCanopyLux);
			PLC->MarkRenderStateDirty();
		}
	}
	ShowStandLamps();
	const int32 EffSurface = GetEffectivePitchSurfaceType();
	const float EffCondNorm = FMath::Clamp(GetEffectivePitchConditionRating() / 200.0f, 0.0f, 1.0f);
	// Clear days only: on TV sunlit grass has more red in it than ours. One colour cannot match sun and shade (red/green 0.88
	// and 0.77 on TV); this matches the sun and closes about half the gap in the shade. Golden hour and night turn yellow with it.
	const float GrassWarmth = (Mode == 1 && WMode == 1) ? -0.05f : 0.0f;
	auto PushTurfParams = [&](UMaterialInstanceDynamic* Mid)
	{
		if (!IsValid(Mid))
		{
			return;
		}
		Mid->SetScalarParameterValue(TEXT("WetnessStrength"), EffectiveWetness);
		Mid->SetScalarParameterValue(TEXT("PitchPattern"), static_cast<float>(CachedPitchPattern));
		Mid->SetScalarParameterValue(TEXT("TurfDesaturation"), TurfDesat);
		Mid->SetScalarParameterValue(TEXT("TurfBrightness"), TurfBright);
		Mid->SetScalarParameterValue(TEXT("GrassWarmth"), GrassWarmth);
		Mid->SetScalarParameterValue(TEXT("SnowCoverage"), SnowCoverage);
		Mid->SetScalarParameterValue(TEXT("RainRipples"), RainRipples);
		Mid->SetScalarParameterValue(TEXT("WindStrength"), FMath::Clamp(CachedWindStrength, 0.15f, 1.0f));
		Mid->SetScalarParameterValue(TEXT("PitchSurfaceType"), static_cast<float>(EffSurface));
		Mid->SetScalarParameterValue(TEXT("PitchCondition"), EffCondNorm);
	};
	LastEffectiveWetness = EffectiveWetness;
	PushTurfParams(PitchSurfaceMid);
	PushTurfParams(TurfShellsMid);
	PushTurfParams(TurfClumpMid);
	ApplyPitchSurfaceAndCondition();

	// Dynamic wet kit/skin/boot specular response
	const float KitWetRgh = FMath::Lerp(0.76f, 0.36f, EffectiveWetness);
	const float BootWetRgh = FMath::Lerp(0.36f, 0.12f, EffectiveWetness);
	for (UMaterialInstanceDynamic* KitMid : KitShirtMats)
	{
		if (IsValid(KitMid))
		{
			KitMid->SetScalarParameterValue(TEXT("Roughness"), KitWetRgh);
			KitMid->SetScalarParameterValue(TEXT("WeatherWetness"), EffectiveWetness);
			KitMid->SetScalarParameterValue(TEXT("PitchSurfaceType"), static_cast<float>(EffSurface));
		}
	}
	for (UMaterialInstanceDynamic* KitMid : KitShortsMats)
	{
		if (IsValid(KitMid))
		{
			KitMid->SetScalarParameterValue(TEXT("Roughness"), KitWetRgh + 0.02f);
			KitMid->SetScalarParameterValue(TEXT("WeatherWetness"), EffectiveWetness);
			KitMid->SetScalarParameterValue(TEXT("PitchSurfaceType"), static_cast<float>(EffSurface));
		}
	}
	SetBootParameter(TEXT("Roughness"), BootWetRgh);
	SetBootParameter(TEXT("WeatherWetness"), EffectiveWetness);
	SetBootParameter(TEXT("PitchSurfaceType"), static_cast<float>(EffSurface));
	LastRainIntensity = RainIntensity;
	RainOnPlayers = RainIntensity > 0.02f ? EffectiveWetness : 0.0f;
	LastSkinWetRgh = FMath::Lerp(0.56f, 0.44f, RainOnPlayers); // the sweat film adds the rest; an even gloss looks like plastic
	for (int32 i = 0; i < static_cast<int32>(FM27_MAX_ENTITIES); ++i)
	{
		PushPlayerSurfaceCustomData(i, false);
	}
	LastSnowIntensity = SnowIntensity;
	LastSnowCoverage = SnowCoverage;

	const float ExposureScale = FMath::Pow(2.0f, -AutoExposureBias);
	const bool bShowSnow = (SnowIntensity > 0.01f);
	const bool bShowRain = (RainIntensity > 0.01f) && !bShowSnow;
	const bool bShowPrecip = bShowRain || bShowSnow;
	const bool bShowSpray = bShowRain && (EffectiveWetness >= 0.45f) && !DoDropsReplaceBlobs(GetEffectivePitchSurfaceType(), EffectiveWetness);
	const float PrecipGain = bShowSnow ? 1.55f : ((Mode == 3) ? 0.72f : ((Mode == 2) ? 0.68f : 0.62f));
	const float PrecipOp = bShowSnow ? FMath::Lerp(0.86f, 0.98f, SnowIntensity) : FMath::Lerp(0.24f, 0.34f, RainIntensity);
	const FLinearColor ExposedPrecipTint = PrecipTint * (ExposureScale * PrecipGain);
	if (IsValid(WeatherPrecipMid))
	{
		WeatherPrecipMid->SetVectorParameterValue(TEXT("ParticleColor"), ExposedPrecipTint);
		WeatherPrecipMid->SetScalarParameterValue(TEXT("ParticleOpacity"), PrecipOp);
		WeatherPrecipMid->SetScalarParameterValue(TEXT("Softness"), bShowSnow ? 0.65f : 1.70f);
	}
	if (IsValid(WeatherSprayMid))
	{
		const FLinearColor SprayColor = FLinearColor(0.88f, 0.93f, 1.0f, 1.0f) * (ExposureScale * 0.78f);
		WeatherSprayMid->SetVectorParameterValue(TEXT("ParticleColor"), SprayColor);
		WeatherSprayMid->SetScalarParameterValue(TEXT("ParticleOpacity"), FMath::Lerp(0.30f, 0.46f, EffectiveWetness));
		WeatherSprayMid->SetScalarParameterValue(TEXT("Softness"), 1.45f);
	}
	if (IsValid(WeatherPrecipISM))
	{
		WeatherPrecipISM->SetVisibility(bShowPrecip, false);
	}
	if (IsValid(WeatherSprayISM))
	{
		WeatherSprayISM->SetVisibility(bShowSpray, false);
	}
	FVector CamLoc = LastPrecipCamLoc;
	if (IsValid(BroadcastCamera))
	{
		CamLoc = BroadcastCamera->GetActorLocation();
		LastPrecipCamFwd = BroadcastCamera->GetActorForwardVector().GetSafeNormal();
	}
	UpdateWeatherParticles(0.0f, CamLoc);
	UpdateStadiumLightingCaptures();
}

void AFM27LiveBridgeActor::CycleLightingPreset()
{
	SetLightingPreset((LightingPreset + 1) % 4);
}

void AFM27LiveBridgeActor::SetLightingPreset(int32 PresetIndex)
{
	LightingPreset = FMath::Clamp(PresetIndex, 0, 3);
	ApplyLightingAndWeather(
		CachedTimeOfDay,
		CachedWetness,
		CachedPitchPattern,
		CachedFogDensity,
		CachedWindStrength,
		CachedPrecipType,
		CachedPrecipIntensity);
	RefreshHudStatusString((bHasLastSlot && LastAppliedSlot.IsValid()) ? LastAppliedSlot.Get() : nullptr);
}

void AFM27LiveBridgeActor::SetStadiumLightingFacts(float PitchDayShade, bool bRoofClosed, bool bIndoorLighting, bool bRoofBlocksLamps, bool bLowRoof)
{
	if (FMath::IsNearlyEqual(PitchDayShade, StadiumPitchDayShade)
		&& bRoofClosed == bStadiumRoofClosed && bIndoorLighting == bStadiumIndoorLighting && bRoofBlocksLamps == bStadiumRoofBlocksLamps && bLowRoof == bStadiumLowRoof)
	{
		return;
	}
	StadiumPitchDayShade = PitchDayShade;
	bStadiumRoofClosed = bRoofClosed;
	bStadiumIndoorLighting = bIndoorLighting;
	bStadiumRoofBlocksLamps = bRoofBlocksLamps;
	bStadiumLowRoof = bLowRoof;
	// The stadium loads after the match lighting is applied, so the lighting has to be set again.
	ApplyLightingAndWeather(
		CachedTimeOfDay,
		CachedWetness,
		CachedPitchPattern,
		CachedFogDensity,
		CachedWindStrength,
		CachedPrecipType,
		CachedPrecipIntensity);
}

void AFM27LiveBridgeActor::CycleWeatherPreset()
{
	SetWeatherPreset((WeatherPreset + 1) % 6);
}

void AFM27LiveBridgeActor::SetWeatherPreset(int32 PresetIndex)
{
	WeatherPreset = FMath::Clamp(PresetIndex, 0, 5);
	ApplyLightingAndWeather(
		CachedTimeOfDay,
		CachedWetness,
		CachedPitchPattern,
		CachedFogDensity,
		CachedWindStrength,
		CachedPrecipType,
		CachedPrecipIntensity);
	RefreshHudStatusString((bHasLastSlot && LastAppliedSlot.IsValid()) ? LastAppliedSlot.Get() : nullptr);
}

FString AFM27LiveBridgeActor::GetWeatherPresetName() const
{
	return FString(WeatherModeLabel(EffectiveWeatherMode));
}

void AFM27LiveBridgeActor::PositionWeatherPrecipAt(const FVector& WorldLocation)
{
	UpdateWeatherParticles(0.0f, WorldLocation);
}

void AFM27LiveBridgeActor::SetWeatherCameraPose(const FVector& WorldLocation, const FRotator& WorldRotation)
{
	const FVector Fwd = WorldRotation.Vector().GetSafeNormal();
	if (!Fwd.IsNearlyZero())
	{
		LastPrecipCamFwd = Fwd;
	}
	UpdateWeatherParticles(0.0f, WorldLocation);
}

void AFM27LiveBridgeActor::UpdateWeatherParticles(float DeltaTime, const FVector& CamLoc)
{
	LastPrecipCamLoc = CamLoc;
	WeatherSimTime += FMath::Clamp(DeltaTime, 0.0f, 0.05f);

	auto Hash01 = [](uint32 Seed) -> float
	{
		uint32 X = Seed * 747796405u + 2891336453u;
		X = ((X >> ((X >> 28u) + 4u)) ^ X) * 277803737u;
		X = (X >> 22u) ^ X;
		return static_cast<float>(X & 0x00FFFFFFu) / 16777215.0f;
	};
	auto WrapCoord = [](double Val, double MinB, double Extent) -> double
	{
		double R = FMath::Fmod(Val - MinB, Extent);
		if (R < 0.0) { R += Extent; }
		return MinB + R;
	};

	const bool bShowSnow = (LastSnowIntensity > 0.01f);
	const bool bShowRain = (LastRainIntensity > 0.01f) && !bShowSnow;
	if (IsValid(WeatherPrecipISM) && PrecipTransforms.Num() > 0 && (bShowRain || bShowSnow))
	{
		const int32 MaxCount = PrecipTransforms.Num();
		// How much of the rain is drawn by the rain veil (its switch): the streaks here get fewer, finer and shorter by as much
		float VeilShare = 0.0f;
		if (bShowRain && RainVeilMid && RainVeilMid->GetScalarParameterValue(TEXT("Amount"), VeilShare))
		{
			VeilShare = FMath::Clamp(VeilShare / LastRainIntensity, 0.0f, 1.0f);
		}
		const int32 ActiveCount = bShowSnow
			? FMath::RoundToInt(FMath::Lerp(2800.0f, 4200.0f, LastSnowIntensity))
			: FMath::RoundToInt(FMath::Lerp(1.0f, 0.4f, VeilShare) * FMath::Lerp(2400.0f, static_cast<float>(MaxCount), LastRainIntensity));
		const FVector FwdSafe = LastPrecipCamFwd.IsNearlyZero() ? FVector(0.0, 0.93, -0.36) : LastPrecipCamFwd;
		const double HeightBlend = FMath::Clamp((CamLoc.Z - 200.0) / 1800.0, 0.0, 1.0);
		const double HalfXY = FMath::Lerp(1100.0, 2400.0, HeightBlend);
		// Rain nearer than the near clip would be left out of the picture.
		const double ForwardDist = FMath::Max(FMath::Clamp(CamLoc.Z * 1.15, 550.0, 2400.0),
			(CameraNearClipCm > 0.0f) ? CameraNearClipCm + 0.8 * HalfXY : 0.0);
		const FVector BoxCenter = CamLoc + FwdSafe * ForwardDist;
		const double SpanXY = HalfXY * 2.0;
		const double MinX = BoxCenter.X - HalfXY;
		const double MinY = BoxCenter.Y - HalfXY;
		const double MinZ = 15.0;
		const double MaxZ = FMath::Max(750.0, CamLoc.Z + 380.0);
		const double SpanZ = MaxZ - MinZ;
		const double MinCamDistSq = bShowSnow ? (420.0 * 420.0) : (360.0 * 360.0);
		const double WindAngle = 0.25 * FMath::Clamp(CachedWindStrength, 0.0f, 2.0f) + 0.14;
		const FVector WindVec(210.0 * WindAngle, 105.0 * WindAngle, 0.0);

		for (int32 i = 0; i < MaxCount; ++i)
		{
			if (i >= ActiveCount)
			{
				PrecipTransforms[i] = FTransform(FQuat::Identity, FVector::ZeroVector, FVector::ZeroVector);
				continue;
			}
			const float hx = Hash01(static_cast<uint32>(i) * 3u + 1u);
			const float hy = Hash01(static_cast<uint32>(i) * 3u + 2u);
			const float hz = Hash01(static_cast<uint32>(i) * 3u + 3u);
			const float hs = Hash01(static_cast<uint32>(i) * 5u + 7u);

			FVector Vel = FVector::ZeroVector;
			FVector Pos = FVector::ZeroVector;
			FQuat Rot = FQuat::Identity;
			FVector Scale = FVector::ZeroVector;

			if (bShowRain)
			{
				const double Blown = (0.8 + 0.4 * hs) * (1.0 + 1.2 * VeilShare);		// slanted as much as the fine ones
				Vel = FVector(WindVec.X * Blown, WindVec.Y * Blown, -1350.0 - 420.0 * hs);
				Pos.X = WrapCoord(hx * SpanXY + Vel.X * WeatherSimTime, MinX, SpanXY);
				Pos.Y = WrapCoord(hy * SpanXY + Vel.Y * WeatherSimTime, MinY, SpanXY);
				Pos.Z = WrapCoord(hz * SpanZ + Vel.Z * WeatherSimTime, MinZ, SpanZ);
				if (FVector::DistSquared(Pos, CamLoc) < MinCamDistSq)
				{
					PrecipTransforms[i] = FTransform(FQuat::Identity, Pos, FVector::ZeroVector);
					continue;
				}
				const FVector Dir = Vel.GetSafeNormal();
				Rot = FQuat::FindBetweenNormals(FVector::UpVector, Dir);
				// Beside the fine streaks of the rain veil they looked like long lines, most of all through the long lens high up
				const float Near = FMath::Min(1.0f, static_cast<float>(FVector::Dist(Pos, CamLoc) / FMath::Lerp(420.0, 3500.0, HeightBlend)));
				const float W = FMath::Lerp(1.0f, 0.6f * Near, VeilShare) * (0.95f + 0.50f * hs);
				const float L = FMath::Lerp(1.0f, 0.5f * Near, VeilShare) * (28.0f + 24.0f * hs);
				Scale = FVector(W, W, L);
			}
			else
			{
				Vel = FVector(WindVec.X * 0.45, WindVec.Y * 0.45, -70.0 - 40.0 * hs);
				const double FlutterX = 28.0 * FMath::Sin(WeatherSimTime * (1.2 + hs) + hx * 6.283);
				const double FlutterY = 28.0 * FMath::Cos(WeatherSimTime * (1.0 + hs) + hy * 6.283);
				Pos.X = WrapCoord(hx * SpanXY + Vel.X * WeatherSimTime + FlutterX, MinX, SpanXY);
				Pos.Y = WrapCoord(hy * SpanXY + Vel.Y * WeatherSimTime + FlutterY, MinY, SpanXY);
				Pos.Z = WrapCoord(hz * SpanZ + Vel.Z * WeatherSimTime, MinZ, SpanZ);
				if (FVector::DistSquared(Pos, CamLoc) < MinCamDistSq)
				{
					PrecipTransforms[i] = FTransform(FQuat::Identity, Pos, FVector::ZeroVector);
					continue;
				}
				Rot = FRotator(hs * 180.0f, hx * 360.0f + WeatherSimTime * 25.0f, hy * 90.0f).Quaternion();
				// From high up the lens is long: a flake nearer than 18 m looked like a balloon in front of the players.
				// The small ones far away are drawn by the snow veil: beside those the near ones looked like balls
				const float S = (SnowVeilMid ? 2.4f + 2.2f * hs * hs : 4.2f + 3.6f * hs) * FMath::Min(1.0f, static_cast<float>(FVector::Dist(Pos, CamLoc) / FMath::Lerp(420.0, 1800.0, HeightBlend)));
				Scale = FVector(S, S, S * 1.15f);
			}
			PrecipTransforms[i] = FTransform(Rot, Pos, Scale);
		}
		WeatherPrecipISM->BatchUpdateInstancesTransforms(0, PrecipTransforms, true, true, true);
	}

	const bool bShowSpray = bShowRain && (LastEffectiveWetness >= 0.45f) && !DoDropsReplaceBlobs(GetEffectivePitchSurfaceType(), LastEffectiveWetness);
	if (IsValid(WeatherSprayISM))
	{
		WeatherSprayISM->SetVisibility(bShowSpray, false);		// the switch can change during a match
	}
	if (IsValid(WeatherSprayISM) && SprayTransforms.Num() > 0 && bShowSpray)
	{
		const int32 MaxSpray = SprayTransforms.Num();
		int32 OutIdx = 0;
		// Strength 0..1 grows with speed: nothing at rest, then more drops that fly higher and further.
		auto EmitArc = [&](const FVector& Origin, const FVector& Velocity, double MinSpeed, double FullSpeed, int32 Count, uint32 SeedBase, float BaseSize)
		{
			const double Strength = FMath::Clamp((Velocity.Size2D() - MinSpeed) / (FullSpeed - MinSpeed), 0.0, 1.0);
			const double Reach = 0.4 + 0.6 * Strength;
			const FVector BackDir = -Velocity.GetSafeNormal2D();
			const FVector SideDir(-BackDir.Y, BackDir.X, 0.0);
			for (int32 k = 0; k < Count && OutIdx < MaxSpray; ++k)
			{
				const float Grow = static_cast<float>(FMath::Min(Strength * Count - k, 1.0));
				if (Grow <= 0.0f)
				{
					break;
				}
				const float a = Hash01(SeedBase + static_cast<uint32>(k) * 3u);
				const float b = Hash01(SeedBase + static_cast<uint32>(k) * 3u + 1u);
				const float c = Hash01(SeedBase + static_cast<uint32>(k) * 3u + 2u);
				const double Phase = FMath::Fmod(static_cast<double>(WeatherSimTime * 2.4f + a), 1.0);
				const FVector Pos = Origin
					+ BackDir * (14.0 + 48.0 * Reach * Phase)
					+ SideDir * ((b - 0.5) * 26.0 * (0.4 + Phase))
					+ FVector(0.0, 0.0, 5.0 + 34.0 * Reach * FMath::Sin(Phase * PI) + 6.0 * c);
				const float Sz = BaseSize * Grow * static_cast<float>(0.75 + 0.85 * Phase);
				SprayTransforms[OutIdx++] = FTransform(FRotator(a * 45.0f, b * 360.0f, 0.0f).Quaternion(), Pos, FVector(Sz, Sz, Sz));
			}
		};

		// Without new frames (match paused) the last speeds are stale: everything stands still.
		const bool bMatchMoving = !bHasInterpArrival || (FPlatformTime::Seconds() - InterpCurrFrameArrivalSec) < 0.25;
		// A ball in the air picks up no water.
		if (bMatchMoving && IsValid(BallActor) && !BallActor->IsHidden() && LatestBallPosCm.Z < 30.0)
		{
			EmitArc(FVector(LatestBallPosCm.X, LatestBallPosCm.Y, 0.0), BallVelCmPerSec, 150.0, 1200.0, 22, 9001u, 4.4f);
		}
		for (int32 ei = 0; bMatchMoving && ei < EntityActors.Num() && OutIdx < MaxSpray; ++ei)
		{
			AActor* Act = EntityActors[ei];
			if (!IsValid(Act) || Act->IsHidden()) { continue; }
			const FVector EntPos = Act->GetActorLocation();
			EmitArc(FVector(EntPos.X, EntPos.Y, 0.0), EntityVelCmPerSec[ei], 250.0, 750.0, 10, static_cast<uint32>(ei) * 41u + 101u, 5.2f);
		}
		while (OutIdx < MaxSpray)
		{
			SprayTransforms[OutIdx++] = FTransform(FQuat::Identity, FVector::ZeroVector, FVector::ZeroVector);
		}
		WeatherSprayISM->BatchUpdateInstancesTransforms(0, SprayTransforms, true, true, true);
	}
}

void AFM27LiveBridgeActor::SetWindDirectionDeg(float InYawDeg, float InStrength01)
{
	WindDirectionDeg = InYawDeg;
	ManualWindStrengthOverride = FMath::Clamp(InStrength01, 0.0f, 1.0f);
	UpdateCrowdShaderParams();
}

#if WITH_EDITOR
void AFM27LiveBridgeActor::AdvanceAtmosphereForTest(float TotalSeconds, int32 Steps)
{
	const int32 N = FMath::Clamp(Steps, 1, 240);
	const float Dt = FMath::Clamp(TotalSeconds / static_cast<float>(N), 0.005f, 0.08f);
	for (int32 i = 0; i < N; ++i)
	{
		UpdateCrowdAtmosphere(Dt);
		UpdateReactiveStadiumSystems(Dt);
		UpdateTurfDebris(Dt);
		UpdateBreathVapor(Dt);
	}
}
#endif // WITH_EDITOR

bool AFM27LiveBridgeActor::ComputePhysicalSolarState(float LocalHour, FRotator& OutKeyRot, float& OutElevDeg, float& OutAzDeg) const
{
	// NOAA astronomical solar position equations
	const int32 Day = FMath::Clamp(SolarDayOfYear, 1, 366);
	const double Gamma = (2.0 * PI / 365.0) * (static_cast<double>(Day) - 1.0 + (static_cast<double>(LocalHour) - 12.0) / 24.0);
	const double EoT = 229.18 * (0.000075
		+ 0.001868 * FMath::Cos(Gamma) - 0.032077 * FMath::Sin(Gamma)
		- 0.014615 * FMath::Cos(2.0 * Gamma) - 0.040849 * FMath::Sin(2.0 * Gamma));
	const double DeclRad = 0.006918
		- 0.399912 * FMath::Cos(Gamma) + 0.070257 * FMath::Sin(Gamma)
		- 0.006758 * FMath::Cos(2.0 * Gamma) + 0.000907 * FMath::Sin(2.0 * Gamma)
		- 0.002697 * FMath::Cos(3.0 * Gamma) + 0.001480 * FMath::Sin(3.0 * Gamma);

	const double TimeOffsetMin = EoT + 4.0 * static_cast<double>(StadiumLongitudeDeg) - 60.0 * static_cast<double>(SolarTimeZoneHours);
	const double TrueSolarTimeMin = static_cast<double>(LocalHour) * 60.0 + TimeOffsetMin;
	const double HourAngleDeg = TrueSolarTimeMin / 4.0 - 180.0;
	const double HourAngleRad = FMath::DegreesToRadians(HourAngleDeg);
	const double LatRad = FMath::DegreesToRadians(static_cast<double>(FMath::Clamp(StadiumLatitudeDeg, -89.0f, 89.0f)));

	const double CosZenith = FMath::Clamp(
		FMath::Sin(LatRad) * FMath::Sin(DeclRad) + FMath::Cos(LatRad) * FMath::Cos(DeclRad) * FMath::Cos(HourAngleRad),
		-1.0, 1.0);
	const double ZenithRad = FMath::Acos(CosZenith);
	// Account for geometric horizon dip at stadium altitude (e.g., La Paz / altitude grounds: +0.0347 * sqrt(alt_m) deg)
	const double AltDipDeg = 0.0347 * FMath::Sqrt(static_cast<double>(FMath::Max(0.0f, StadiumAltitudeM)));
	const double ElevDeg = 90.0 - FMath::RadiansToDegrees(ZenithRad) + AltDipDeg;

	// Azimuth clockwise from True North (0=N, 90=E, 180=S, 270=W)
	const double SinAz = -FMath::Cos(DeclRad) * FMath::Sin(HourAngleRad) / FMath::Max(FMath::Sin(ZenithRad), 1e-6);
	const double CosAz = (FMath::Sin(DeclRad) - FMath::Sin(LatRad) * CosZenith) / FMath::Max(FMath::Cos(LatRad) * FMath::Sin(ZenithRad), 1e-6);
	double AzFromNorthDeg = FMath::RadiansToDegrees(FMath::Atan2(SinAz, CosAz));
	if (AzFromNorthDeg < 0.0)
	{
		AzFromNorthDeg += 360.0;
	}

	// Map compass azimuth into stadium UE pitch coordinates:
	// StadiumOrientationDeg = compass bearing of pitch +X axis (default 90 = +X points East, +Y points North).
	// DirectionalLight shines AWAY from the sun (+180 deg opposite sun position), and UE Yaw rotates CCW from +X toward +Y.
	const double SunRelClockwiseDeg = AzFromNorthDeg - static_cast<double>(StadiumOrientationDeg);
	const double LightDirRelClockwiseDeg = SunRelClockwiseDeg + 180.0;
	// Compass clockwise -> UE CCW yaw (with +Y = North when +X = East, bearing 90 -> UE +X, bearing 0 -> UE +Y => UE_Yaw = -RelClockwise)
	const double UeYawDeg = FRotator::NormalizeAxis(-LightDirRelClockwiseDeg);
	const double UePitchDeg = -FMath::Clamp(ElevDeg, 3.0, 85.0);

	OutKeyRot = FRotator(UePitchDeg, UeYawDeg, 0.0);
	OutElevDeg = static_cast<float>(ElevDeg);
	OutAzDeg = static_cast<float>(AzFromNorthDeg);
	return true;
}

void AFM27LiveBridgeActor::SetStadiumLocationAndSolarTime(
	float InLatDeg,
	float InLonDeg,
	float InPitchOrientationDeg,
	float InAltitudeM,
	int32 InDayOfYear,
	float InLocalHour,
	float InTimeZoneHours,
	bool bEnablePhysicalSun)
{
	StadiumLatitudeDeg = FMath::Clamp(InLatDeg, -89.0f, 89.0f);
	StadiumLongitudeDeg = FMath::Clamp(InLonDeg, -180.0f, 180.0f);
	StadiumOrientationDeg = InPitchOrientationDeg;
	StadiumAltitudeM = FMath::Clamp(InAltitudeM, -100.0f, 5500.0f);
	SolarDayOfYear = FMath::Clamp(InDayOfYear, 1, 366);
	SolarTimeZoneHours = FMath::Clamp(InTimeZoneHours, -12.0f, 14.0f);
	bUsePhysicalSunPosition = bEnablePhysicalSun;
	LightingPreset = 0; // Auto so physical solar elevation chooses Day / Golden / Night
	ApplyLightingAndWeather(
		InLocalHour,
		CachedWetness,
		CachedPitchPattern,
		CachedFogDensity,
		CachedWindStrength,
		CachedPrecipType,
		CachedPrecipIntensity);
}

void AFM27LiveBridgeActor::ApplyBallWinterState()
{
	if (IsValid(BallMid))
	{
		BallMid->SetScalarParameterValue(TEXT("IsWinterBall"), bIsWinterBall ? 1.0f : 0.0f);
	}
}

void AFM27LiveBridgeActor::SetIsWinterBall(bool bWinter)
{
	bIsWinterBall = bWinter;
	ApplyBallWinterState();
}

FString AFM27LiveBridgeActor::GetPhysicalSunSummary() const
{
	return FString::Printf(
		TEXT("enabled=%s lat=%.2f lon=%.2f orient=%.1f day=%d elev=%.1fdeg az=%.1fdeg keyRot=(P=%.1f,Y=%.1f)"),
		bUsePhysicalSunPosition ? TEXT("yes") : TEXT("no"),
		StadiumLatitudeDeg, StadiumLongitudeDeg, StadiumOrientationDeg, SolarDayOfYear,
		LastComputedSunElevationDeg, LastComputedSunAzimuthDeg,
		LastComputedSunRot.Pitch, LastComputedSunRot.Yaw);
}
