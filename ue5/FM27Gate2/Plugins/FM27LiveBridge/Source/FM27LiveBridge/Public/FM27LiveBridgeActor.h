#pragma once

#include "CoreMinimal.h"
#include "HAL/PlatformProcess.h"
#include "GameFramework/Actor.h"
#include "FM27HeadGlance.h"
#include "FM27Retargeter.h"
#include "FM27SharedMemoryReader.h"
#include "FM27SharedVideoExporter.h"
#include "FM27LiveBridgeActor.generated.h"

namespace FM27GoalNet
{
	struct FPoint;
	struct FLimb;
}
class ACineCameraActor;
class ADirectionalLight;
class AExponentialHeightFog;
class APointLight;
class APostProcessVolume;
class ARectLight;
class ASkyLight;
class USkyAtmosphereComponent;
class UVolumetricCloudComponent;
class ASphereReflectionCapture;
class ASpotLight;
class AStaticMeshActor;
class UFM27PoseableMeshComponent;
class UFM27RealFaceLoadTask;
class UInstancedStaticMeshComponent;
class UMaterialInstanceDynamic;
class UMaterialInterface;
class UMaterialParameterCollection;
class USceneComponent;
class USkeletalMesh;
class USkeletalMeshComponent;
class UStaticMesh;
class UStaticMeshComponent;
class UTexture2D;
class UTextureRenderTarget2D;
class USkeleton;
class UglTFRuntimeAsset;
class FglTFRuntimeParser;

enum class EFM27Shot : uint8
{
	None,		// the match camera has the picture
	Wait,		// a goal has just been scored
	Run,		// the scorer runs off
	Board,		// the stadium board
	Stand,		// the scorer and his team mates
	Opening,	// the stadium before the kick-off
	Reaction,	// the shooter after a miss
	Taker,		// the taker of a set piece
	Sweep,		// past the players at the centre before the kick-off
	Break		// the stadium at half-time and at the end
};

/** A camera shot of our own. Times are match time in seconds, places in cm. */
struct FFM27MatchShot
{
	EFM27Shot Kind = EFM27Shot::None;
	int32   Person = INDEX_NONE;
	int32   Side = 0;					// who scored: 0 home, 1 away
	int32   Screen = INDEX_NONE;
	int32   Recuts = 0;
	bool    bIntro = false;				// the board belongs to the shots before the kick-off
	int64   Generation = -1;			// the match it belongs to
	int32   CameraMode = INDEX_NONE;	// the view it interrupts
	bool    bFresh = true;
	double  StartSec = 0.0;
	double  LastSec = 0.0;
	double  LastPlaySec = 0.0;
	FVector PosCm = FVector::ZeroVector;
	FVector VelCm = FVector::ZeroVector;
	FVector Forward = FVector::ForwardVector;
	FVector Dir = FVector::ForwardVector;	// from the person to the camera
	FVector EyeCm = FVector::ZeroVector;
	FVector LookCm = FVector::ZeroVector;
	double  HeightCm = 280.0;
	double  BlockedSec = 0.0;			// how long somebody has been in the way
	double  AwaySec = 0.0;				// how long he has had his back to the camera
};

/** What the keys in the UE5 window and the buttons in FM27's panel ask of the replay. */
enum class EFM27ReplayAction : uint8
{
	Toggle,
	PlayPause,
	StepBack,			// one match frame
	StepForward,
	Slower,
	Faster,
	NextCamera,
	PreviousTarget,
	NextTarget,
	HideBar,
	Photo,
	NextSetting,
	PreviousSetting,
	ResetPhoto,
	SavePicture
};

/** One entity pose as passed to the actor and PoseComp by ApplyFrame (post motion polish); used for render-rate interpolation. */
struct FFM27InterpPose
{
	bool       bValid = false;
	bool       bFemaleRig = false;
	float      UeScale = 1.0f;
	FVector    RootPosCm = FVector::ZeroVector;
	FQuat      RootRot = FQuat::Identity;
	FTransform Local[FM27_MANNY_BODY_BONE_COUNT];
};

/** Ball-contact effect detected on a data frame, fired later so it lines up with the interpolated (delayed) drawn ball. */
struct FFM27DeferredBallEvent
{
	double  FireAtSec = 0.0;
	int32   ContactId = 0; // 0 = goal net impact (Vec = push dir); > 0 = TriggerBallContactForTest id (Vec = ball velocity)
	FVector PosCm = FVector::ZeroVector;
	FVector Vec = FVector::ZeroVector;
};

UCLASS(Blueprintable)
class FM27LIVEBRIDGE_API AFM27LiveBridgeActor : public AActor
{
	GENERATED_BODY()

public:
	AFM27LiveBridgeActor();

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27")
	TObjectPtr<USkeletalMesh> PlayerMeshAsset;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27")
	TObjectPtr<USkeletalMesh> FemalePlayerMeshAsset;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27")
	TArray<TObjectPtr<USkeletalMesh>> MaleBodyTypeMeshes;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27")
	TArray<TObjectPtr<USkeletalMesh>> FemaleBodyTypeMeshes;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27")
	TObjectPtr<UStaticMesh> FallbackHeadMeshAsset;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27")
	TArray<TObjectPtr<UStaticMesh>> FallbackHairMeshes;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27")
	TObjectPtr<UMaterialInterface> KitBaseMaterial;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27")
	TObjectPtr<UMaterialInterface> SkinBaseMaterial;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27")
	TObjectPtr<UMaterialInterface> BootsBaseMaterial;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Faces")
	TObjectPtr<UMaterialInterface> RealFaceSkinBaseMaterial;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Faces")
	TObjectPtr<UMaterialInterface> RealFaceHairBaseMaterial;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Faces")
	TObjectPtr<UMaterialInterface> FallbackHairBaseMaterial;

	/** Epic hair, beards and brows for players without a face-pack head (hair stage 3). Off: the three fallback styles. Read every frame. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Faces")
	bool bEpicHair = true;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27")
	TObjectPtr<AActor> BallActor;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27")
	TObjectPtr<ACineCameraActor> BroadcastCamera;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27")
	TObjectPtr<AActor> DefaultStadiumRoot;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27")
	TObjectPtr<AActor> GoalsRoot;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27")
	TObjectPtr<AStaticMeshActor> PitchSurfaceActor;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Turf")
	TObjectPtr<AStaticMeshActor> TurfShellsActor;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Turf")
	TObjectPtr<UStaticMesh> TurfClumpMeshAsset;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Turf")
	TObjectPtr<UMaterialInterface> TurfClumpBaseMaterial;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Turf")
	TObjectPtr<UStaticMesh> TurfDebrisMeshAsset;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Turf")
	TObjectPtr<UMaterialInterface> TurfDebrisBaseMaterial;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Turf")
	TObjectPtr<UMaterialInterface> TurfMistBaseMaterial;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Stadium")
	TObjectPtr<UMaterialInterface> StadiumPbrMaskedMaterial;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Stadium")
	TObjectPtr<UMaterialInterface> StadiumPbrTwoSidedMaskedMaterial;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Stadium")
	TObjectPtr<UMaterialParameterCollection> StadiumMpcAsset;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Crowd")
	TObjectPtr<UStaticMesh> CrowdSpectatorMeshAsset;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Crowd")
	TObjectPtr<UMaterialInterface> CrowdSpectatorBaseMaterial;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Crowd")
	TObjectPtr<UStaticMesh> CrowdFlagMeshAsset;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Crowd")
	TObjectPtr<UMaterialInterface> CrowdFlagBaseMaterial;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Crowd")
	TObjectPtr<UStaticMesh> CrowdGiantBannerMeshAsset;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Crowd")
	TObjectPtr<UMaterialInterface> CrowdGiantBannerBaseMaterial;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Crowd")
	TObjectPtr<UStaticMesh> CrowdConfettiMeshAsset;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Crowd")
	TObjectPtr<UMaterialInterface> CrowdConfettiBaseMaterial;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Crowd")
	TObjectPtr<UMaterialInterface> CrowdFlareCoreBaseMaterial;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Crowd")
	TObjectPtr<UMaterialInterface> CrowdFlareSmokeBaseMaterial;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Stadium")
	TObjectPtr<UStaticMesh> LedPerimeterMeshAsset;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Stadium")
	TObjectPtr<UMaterialInterface> LedPerimeterBaseMaterial;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Stadium")
	TObjectPtr<UMaterialInterface> JumbotronBaseMaterial;

	/** Enable animated match-reactive pitchside LED adboards, dynamic jumbotrons, and MegaLights bounce. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Stadium")
	bool bEnableReactiveLEDs = true;

	/** FM27 MatchBallData.IsWinterBall: swaps to high-visibility winter match ball texture. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Visuals")
	bool bIsWinterBall = false;

	/** Enable NOAA physical solar elevation/azimuth driven by MatchStadiumLocationSetup. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Visuals")
	bool bUsePhysicalSunPosition = false;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Visuals")
	float StadiumLatitudeDeg = 51.5549f;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Visuals")
	float StadiumLongitudeDeg = -0.1084f;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Visuals")
	float StadiumOrientationDeg = 90.0f;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Visuals")
	float StadiumAltitudeM = 40.0f;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Visuals")
	int32 SolarDayOfYear = 172;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Visuals")
	float SolarTimeZoneHours = 0.0f;

	/** Enable automatic 25k-60k GPU-instanced 3D VAT crowds extracted from stadium seat tiers. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Crowd")
	bool bEnable3DCrowds = true;

	/** Enable shadow-preserving broadcast-camera South roof cutaway via MPC_Gate3_Stadium. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Stadium")
	bool bEnableRoofCutaway = true;

	/** FM27 SI.Match.CrowdMood (0..68) for Home sections. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Crowd", meta = (ClampMin = "0", ClampMax = "68"))
	int32 HomeCrowdMood = 0;

	/** FM27 SI.Match.CrowdMood (0..68) for Away sections. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Crowd", meta = (ClampMin = "0", ClampMax = "68"))
	int32 AwayCrowdMood = 0;

	/** FM27 HomeTargetAttendance (0..1) controlling early departures during late blowouts. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Crowd", meta = (ClampMin = "0.0", ClampMax = "1.0"))
	float HomeTargetAttendance = 0.96f;

	/** Away attendance fraction (0..1). */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Crowd", meta = (ClampMin = "0.0", ClampMax = "1.0"))
	float AwayTargetAttendance = 0.94f;

	/** Share of Home spectators wearing club kit/scarf vs dark casual outerwear. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Crowd", meta = (ClampMin = "0.0", ClampMax = "1.0"))
	float HomeFansKitPercentage = 0.48f;

	/** Share of Away spectators wearing away kit/scarf vs casual outerwear. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Crowd", meta = (ClampMin = "0.0", ClampMax = "1.0"))
	float AwayFansKitPercentage = 0.56f;

	/** FM27 SI.Match.CrowdTendencyFlags bitmask: Flares=1, Confetti=2, Flags=4, GiantFlags=8, Banners=32. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Crowd")
	int32 CrowdTendencyFlagsMask = 4;

	/** Wind direction in UE world yaw degrees (0=+X East, 90=+Y North) for flare smoke and confetti drift. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Visuals")
	float WindDirectionDeg = 28.0f;

	/** Enable real 3D instanced grass blade clumps around active play / close-ups. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Turf")
	bool bEnable3DTurfClumps = true;

	/** Enable live 90-minute player footstep/slide wear and grass-bend texture updates. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Turf")
	bool bEnableLiveMatchWear = true;

	/** Enable reactive 3D surface-aware debris bursts on slide tackles, sharp cuts, and ball ground impacts. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Turf")
	bool bEnableTurfDebris = true;

	/** 0=Auto (Grass=1 until v3 bridge streams FM27 PitchSurface), 1=Grass, 2=3G SyntheticSoft, 3=4G SyntheticHard, 4=GravelClaySand, 5=Gravel, 6=Clay, 7=Sand, 8=Hybrid GrassSyntheticMix. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Turf", meta = (ClampMin = "0", ClampMax = "8"))
	int32 PitchSurfaceOverride = 0;

	/** <0=Auto (the game's rating, 190 without one), 0..200 = FM27 PitchCondition (Terrible=0, VeryPoor=30, Poor=50, Ok=80, Good=130, VeryGood=170, Perfect=200). */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Turf", meta = (ClampMin = "-1.0", ClampMax = "200.0"))
	float PitchConditionOverride = -1.0f;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27")
	bool bUseFM27LiveCamera = false;

	/** true: Mode 0 uses TV Gantry framing (52 mm telephoto from South gantry with shadow-preserving near-roof hide). false: legacy 35 mm wide view with stadium.json camera offsets. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Camera")
	bool bUseTvGantryCamera = true;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27")
	bool bShowOfficials = false;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27")
	bool bShowHud = true;

	/** Additional vertical ball offset in cm (0.0 expects FM27 sphere-center Ball.Pos). */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27")
	float BallZOffsetCm = 0.0f;

	/** 0=Auto (FM27 TimeOfDay), 1=Daylight, 2=Golden Hour, 3=Night Floodlights. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Visuals")
	int32 LightingPreset = 0;

	/** 0=Auto (FM27 Weather), 1=Clear, 2=Overcast, 3=Rain, 4=Heavy Rain, 5=Snow. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Visuals")
	int32 WeatherPreset = 0;

	/** Day overcast scene gloom (exposure, saturation, fill tint): 0 = the old bright exposure, 1 = default, higher = darker. The grey sky is fixed and does not follow this. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Visuals", meta = (ClampMin = "0.0", ClampMax = "2.0"))
	float DayOvercastGloom = 1.0f;

	/** Day overcast haze: 0 = none, 1 = density 0.02 (about 8% on the far stand from the stands camera), 2 = default (user pick), higher = foggier. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Visuals", meta = (ClampMin = "0.0", ClampMax = "8.0"))
	float DayOvercastFog = 2.0f;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Visuals")
	TObjectPtr<UStaticMesh> WeatherParticleMeshAsset;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Visuals")
	TObjectPtr<UMaterialInterface> WeatherParticleBaseMaterial;

	/** Optional home-team colour tinting on goal nets (clean off-white when false). */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Visuals")
	bool bUseTeamColoredNets = false;

	/** 0=Square cord netting (default), 1=Hexagonal cord netting. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Visuals")
	int32 GoalNetPattern = 0;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Stadium")
	FString StadiumsDirectory;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Kits")
	FString KitsDirectory;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Faces")
	FString FacesDirectory;

	/** true: RealFaces heads load on worker threads and mount when ready (the fallback head shows meanwhile). false: blocking load on the game thread (A/B timing). */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Faces")
	bool bAsyncRealFaceLoads = true;

	/** Maximum number of RealFaces GLBs parsed and built at the same time when bAsyncRealFaceLoads is on. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Faces", meta = (ClampMin = "1", ClampMax = "8"))
	int32 MaxConcurrentRealFaceLoads = 2;

	/** RealFaces heads queued or loading, plus 1 while a finished head still waits to be mounted. 0 means every requested head is loaded and mounted. */
	UFUNCTION(BlueprintCallable, Category = "FM27|Faces")
	int32 GetPendingRealFaceLoadCount() const;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27")
	FString SharedMemoryMapName = TEXT("Local\\FM27_LiveBridge_v2");

	UFUNCTION(BlueprintCallable, Category = "FM27")
	bool InitializeLiveRig();

	UFUNCTION(BlueprintCallable, Category = "FM27")
	bool PollAndApplyNow(float DeltaTime = 0.016667f);

	UFUNCTION(BlueprintCallable, Category = "FM27")
	void ToggleCameraMode();

	UFUNCTION(BlueprintCallable, Category = "FM27|Camera")
	void AdjustBroadcastCamera(float DeltaFocalMm, float DeltaHeightCm, float DeltaDistCm);

	UFUNCTION(BlueprintCallable, Category = "FM27|Camera")
	void ResetBroadcastCamera();

	UFUNCTION(BlueprintCallable, Category = "FM27|Camera")
	void SetUseTvGantryCamera(bool bEnable);

	UFUNCTION(BlueprintCallable, Category = "FM27|Camera")
	void ApplyFreeCameraInput(float ForwardAxis, float RightAxis, float UpAxis, float YawDeltaDeg, float PitchDeltaDeg, float ZoomDeltaMm, bool bFastBoost, float DeltaTime);

	UFUNCTION(BlueprintPure, Category = "FM27|Camera")
	int32 GetCameraMode() const { return CameraMode; }
	/** Manager's view: a few steps, a look aside for a moment, zoom */
	void SteerManagerView(double ForwardCm, double RightCm, double RightDeg, double UpDeg, double Zoom);
	void ResetManagerView();

	/** Player camera: the next player (1) or the one before (-1). */
	void FollowOtherPlayer(int32 Step);

	UFUNCTION(BlueprintCallable, Category = "FM27")
	void ToggleOfficials();

	UFUNCTION(BlueprintCallable, Category = "FM27")
	void ToggleHud();

	UFUNCTION(BlueprintCallable, Category = "FM27|Visuals")
	void CycleLightingPreset();

	UFUNCTION(BlueprintCallable, Category = "FM27|Visuals")
	void SetLightingPreset(int32 PresetIndex);

	UFUNCTION(BlueprintCallable, Category = "FM27|Visuals")
	void CycleWeatherPreset();

	UFUNCTION(BlueprintCallable, Category = "FM27|Visuals")
	void SetWeatherPreset(int32 PresetIndex);

	UFUNCTION(BlueprintPure, Category = "FM27|Visuals")
	int32 GetEffectiveWeatherMode() const { return EffectiveWeatherMode; }

	UFUNCTION(BlueprintPure, Category = "FM27|Visuals")
	FString GetWeatherPresetName() const;

	UFUNCTION(BlueprintCallable, Category = "FM27|Visuals")
	void PositionWeatherPrecipAt(const FVector& WorldLocation);

	UFUNCTION(BlueprintCallable, Category = "FM27|Visuals")
	void SetWeatherCameraPose(const FVector& WorldLocation, const FRotator& WorldRotation);

	UFUNCTION(BlueprintCallable, Category = "FM27|Visuals")
	void ToggleTeamColoredNets();

	UFUNCTION(BlueprintCallable, Category = "FM27|Visuals")
	void SetTeamColoredNets(bool bEnable);

	UFUNCTION(BlueprintPure, Category = "FM27|Visuals")
	bool IsTeamColoredNetsEnabled() const { return bUseTeamColoredNets; }

	UFUNCTION(BlueprintCallable, Category = "FM27|Visuals")
	void SetGoalNetPattern(int32 PatternIndex);

	UFUNCTION(BlueprintCallable, Category = "FM27|Visuals")
	void TriggerGoalNetImpactForTest(const FVector& WorldPosCm, const FVector& PushDir);

#if WITH_EDITOR
	UFUNCTION(BlueprintCallable, Category = "FM27|Turf")
	void SeedMatchWearForTest(float MatchMinutes = 70.0f);
#endif // WITH_EDITOR

	UFUNCTION(BlueprintCallable, Category = "FM27|Turf")
	void ResetMatchWear();

	UFUNCTION(BlueprintCallable, Category = "FM27|Turf")
	void FocusTurfClumpsAt(const FVector& WorldPosCm);

	UFUNCTION(BlueprintCallable, Category = "FM27|Turf")
	void SetPitchSurfaceType(int32 SurfaceType);

	UFUNCTION(BlueprintCallable, Category = "FM27|Turf")
	void SetPitchConditionRating(float Rating0To200);

#if WITH_EDITOR
	/** BurstKind: 0=Auto from active surface/wetness, 1=Grass mud/turf clods, 2=Wet water splash, 3=3G black rubber crumb, 4=Clay/Gravel/Sand dust & grit. */
	UFUNCTION(BlueprintCallable, Category = "FM27|Turf")
	void TriggerReactiveDebrisBurstForTest(const FVector& WorldPosCm, const FVector& DirCm, int32 BurstKind = 0, int32 Count = 36);
#endif // WITH_EDITOR

	UFUNCTION(BlueprintCallable, Category = "FM27|Turf")
	void ClearTurfDebris();

	UFUNCTION(BlueprintPure, Category = "FM27|Turf")
	int32 GetEffectivePitchSurfaceType() const;

	UFUNCTION(BlueprintPure, Category = "FM27|Turf")
	float GetEffectivePitchConditionRating() const;

	UFUNCTION(BlueprintPure, Category = "FM27|Turf")
	int32 GetActiveTurfDebrisCount() const { return TurfDebrisParticles.Num() + TurfMistParticles.Num(); }

	UFUNCTION(BlueprintCallable, Category = "FM27|Crowd")
	void SetCrowdMoods(int32 InHomeMood, int32 InAwayMood);

	UFUNCTION(BlueprintCallable, Category = "FM27|Crowd")
	void SetCrowdAttendance(float InHomeAttendance01, float InAwayAttendance01);

	/** Seats with people on them get little light, and white ones would shine through between the fans. Follows the attendance, home and away stands apart. */
	void ShadeOccupiedSeats();

	UFUNCTION(BlueprintCallable, Category = "FM27|Crowd")
	void SetCrowdTendencyFlags(int32 FlagsMask);

	UFUNCTION(BlueprintCallable, Category = "FM27|Crowd")
	void SetCrowdTeamColors(const FLinearColor& HomePrimary, const FLinearColor& HomeSecondary, const FLinearColor& AwayPrimary, const FLinearColor& AwaySecondary);

	UFUNCTION(BlueprintCallable, Category = "FM27|Visuals")
	void SetWindDirectionDeg(float InYawDeg, float InStrength01 = 0.45f);

	UFUNCTION(BlueprintCallable, Category = "FM27|Crowd")
	void TriggerCrowdConfettiBurst(int32 Count = 900);

#if WITH_EDITOR
	UFUNCTION(BlueprintCallable, Category = "FM27|Crowd")
	void AdvanceAtmosphereForTest(float TotalSeconds = 4.0f, int32 Steps = 24);
#endif // WITH_EDITOR

	UFUNCTION(BlueprintCallable, Category = "FM27|Stadium")
	void SetRoofCutawayOverride(bool bEnabled, float CutYCm = -3350.0f, float MinZCm = 1150.0f);

	UFUNCTION(BlueprintPure, Category = "FM27|Crowd")
	int32 GetSpawnedCrowdCount() const { return SpawnedCrowdTotalCount; }

	UFUNCTION(BlueprintPure, Category = "FM27|Crowd")
	FString GetSpawnedCrowdStats() const;

	/** EventMode: 0=Normal, 1=Goal, 2=VAR Check, 3=Yellow Card, 4=Red Card, 5=Substitution. */
	UFUNCTION(BlueprintCallable, Category = "FM27|Stadium")
	void SetMatchBoardEvent(
		int32 EventMode,
		int32 InHomeScore = 0,
		int32 InAwayScore = 0,
		int32 InClockMin = 45,
		int32 InClockSec = 0,
		int32 ScoringSide = 0);

	/** Teams on the stadium board (FM27 team ids). Live play sets them from the stream. */
	UFUNCTION(BlueprintCallable, Category = "FM27|Stadium")
	void SetMatchBoardTeams(int32 HomeTeamId, int32 AwayTeamId);

	/** Feeds one score/clock reading through the live goal detection. Returns GetMatchBoardState(). */
	UFUNCTION(BlueprintCallable, Category = "FM27|Stadium")
	FString ApplyMatchScoreForTest(int32 HomeGoals, int32 AwayGoals, int32 ClockMin, int32 ClockSec, bool bReplay = false, int32 Generation = 1);

	UFUNCTION(BlueprintPure, Category = "FM27|Stadium")
	FString GetMatchBoardState() const;

	/** ContactId matches SI.Match.Anim.BallContactID: 1=Crossbar, 2=Post, 5=AdHoarding, 6=CornerFlag. */
	UFUNCTION(BlueprintCallable, Category = "FM27|Physics")
	void TriggerBallContactForTest(int32 ContactId, const FVector& WorldPosCm, const FVector& BallVelCm);

	UFUNCTION(BlueprintCallable, Category = "FM27|Visuals")
	void SetStadiumLocationAndSolarTime(
		float InLatDeg,
		float InLonDeg,
		float InPitchOrientationDeg,
		float InAltitudeM,
		int32 InDayOfYear,
		float InLocalHour,
		float InTimeZoneHours,
		bool bEnablePhysicalSun = true);

	UFUNCTION(BlueprintCallable, Category = "FM27|Visuals")
	void SetIsWinterBall(bool bWinter);

	UFUNCTION(BlueprintPure, Category = "FM27|Visuals")
	FString GetPhysicalSunSummary() const;

	UFUNCTION(BlueprintPure, Category = "FM27|Stadium")
	FString GetReactiveStadiumStats() const;

#if WITH_EDITOR
	UFUNCTION(BlueprintCallable, Category = "FM27|Visuals")
	bool TestLoadGltfMeshFile(const FString& GlbPath, const FVector& SpawnLocCm, const FRotator& SpawnRotDeg);
#endif // WITH_EDITOR

	UFUNCTION(BlueprintCallable, Category = "FM27|Stadium")
	bool ReloadDropInStadium();

	UFUNCTION(BlueprintCallable, Category = "FM27|Stadium")
	bool LoadCustomStadiumForTest(const FString& ConfigOrGlbDir);

	UFUNCTION(BlueprintCallable, Category = "FM27|Stadium")
	void RestoreDefaultStadium();

	UFUNCTION(BlueprintPure, Category = "FM27")
	bool IsBridgeConnected() const { return Reader.IsConnected(); }

	UFUNCTION(BlueprintPure, Category = "FM27")
	int64 GetFramesReceived() const { return static_cast<int64>(Reader.GetFramesReceived()); }

	UFUNCTION(BlueprintPure, Category = "FM27")
	int64 GetTearFailures() const { return static_cast<int64>(Reader.GetTearFailures()); }

	UFUNCTION(BlueprintPure, Category = "FM27")
	int64 GetSkippedFrames() const { return static_cast<int64>(Reader.GetSkippedFrames()); }

	UFUNCTION(BlueprintPure, Category = "FM27")
	int32 GetVisibleOnPitchCount() const { return VisibleEntityCount; }

	UFUNCTION(BlueprintPure, Category = "FM27")
	float GetMeasuredBridgeHz() const { return static_cast<float>(Reader.GetMeasuredHz()); }

	UFUNCTION(BlueprintPure, Category = "FM27")
	float GetLastTickComputeMs() const { return LastTickComputeMs; }

	UFUNCTION(BlueprintPure, Category = "FM27")
	FQuat GetRetargetBindOffset(int32 OutBoneIndex) const { return Retargeter.GetBindOffset(OutBoneIndex); }

	UFUNCTION(BlueprintPure, Category = "FM27")
	FString GetHudStatusLine() const { return CachedHudStatusLine; }

	UFUNCTION(BlueprintPure, Category = "FM27")
	FVector GetLatestBallLocationCm() const { return LatestBallPosCm; }

	UFUNCTION(BlueprintPure, Category = "FM27|Stadium")
	FString GetActiveStadiumLabel() const { return ActiveStadiumLabel; }

	UFUNCTION(BlueprintPure, Category = "FM27|Visuals")
	int32 GetEffectiveLightingMode() const { return EffectiveLightingMode; }

	UFUNCTION(BlueprintPure, Category = "FM27|Stadium")
	int32 GetLastCalibratedStadiumMaterialCount() const { return LastCalibratedStadiumMaterialCount; }

	// --- Phase 4A: In-motion realism & player physicality controls & telemetry ---
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|MotionPolish")
	bool bEnableMotionPolish = true;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|MotionPolish")
	bool bEnableTemporalPoseSmoothing = true;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|MotionPolish")
	bool bEnableFootLockingIK = true;

	// pre-R3 foot-lock behaviour for A/B tests only (default off)
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|Test")
	bool bLegacyFootLockForTest = false;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|MotionPolish")
	bool bEnableInertialTorsoLean = true;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|MotionPolish")
	bool bEnableHeadBallTracking = true;

	// Render-rate snapshot interpolation between the two latest data frames (one data interval of latency)
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|MotionPolish")
	bool bEnablePoseInterpolation = true;

#if WITH_EDITOR
	// Applies the interpolated pose (the Tick post-pass code path) at the given alpha: 0 = previous data frame, 1 = latest
	UFUNCTION(BlueprintCallable, Category = "FM27|MotionPolish")
	void ApplyPoseInterpolationForTest(float Alpha);

	UFUNCTION(BlueprintCallable, Category = "FM27|MotionPolish")
	void SetMotionPolishOptionsForTest(bool bEnableAll, bool bSmooth, bool bFootIK, bool bTorsoLean, bool bHeadTrack);

	UFUNCTION(BlueprintCallable, Category = "FM27|MotionPolish")
	void ResetMotionPolishTelemetryForTest();

	UFUNCTION(BlueprintCallable, Category = "FM27|MotionPolish")
	bool ReapplyLastFrameForTest(float DeltaTime);

	UFUNCTION(BlueprintCallable, Category = "FM27|MotionPolish")
	void ClearRecordedTestSlots();

	UFUNCTION(BlueprintCallable, Category = "FM27|MotionPolish")
	int32 RecordLastSlotForTest();

	UFUNCTION(BlueprintCallable, Category = "FM27|MotionPolish")
	bool ApplyRecordedTestSlotForTest(int32 Index, float DeltaTime);

	UFUNCTION(BlueprintPure, Category = "FM27|MotionPolish")
	FString GetMotionPolishTelemetrySummary() const;
#endif // WITH_EDITOR

	UFUNCTION(BlueprintPure, Category = "FM27|MotionPolish")
	FVector GetEntityWorldLocationCm(int32 EntityIndex) const;

	UFUNCTION(BlueprintPure, Category = "FM27|MotionPolish")
	FString GetEntityMotionStats(int32 EntityIndex) const;

	// --- Phase 4B: Per-player kit/boot stains, sweat sheen, GPU kit flutter, and cold breath vapor ---
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|PlayerSurface")
	bool bEnablePlayerKitStains = true;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|PlayerSurface")
	bool bEnablePlayerSweat = true;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|PlayerSurface")
	bool bEnableKitFlutter = true;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|PlayerSurface")
	bool bEnableColdBreathVapor = true;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27|PlayerSurface")
	float AmbientTemperatureC = 14.0f;

#if WITH_EDITOR
	UFUNCTION(BlueprintCallable, Category = "FM27|PlayerSurface")
	void SetAmbientTemperatureForTest(float TempC);

	UFUNCTION(BlueprintCallable, Category = "FM27|PlayerSurface")
	void TriggerPlayerSlideStainForTest(int32 EntityIndex, float LowerAmt, float UpperAmt, float SideSign);

	UFUNCTION(BlueprintCallable, Category = "FM27|PlayerSurface")
	void SeedPlayerExertionForTest(float ExertionLevel, float LowerStainLevel, float UpperStainLevel);

	UFUNCTION(BlueprintCallable, Category = "FM27|PlayerSurface")
	void SeedPlayerMudForTest(float Zones, float Legs);

	/** Everybody looks this many degrees to the side of where he faces, for pictures of necks. 0 = off */
	UFUNCTION(BlueprintCallable, Category = "FM27|Players")
	void LookAwayForTest(float YawDeg) { HeadTestYawDeg = YawDeg; }

	UFUNCTION(BlueprintCallable, Category = "FM27|PlayerSurface")
	void SetKitFlutterOverrideForTest(float FlutterAmp, float AirflowX, float AirflowY);

	UFUNCTION(BlueprintCallable, Category = "FM27|PlayerSurface")
	void ClearPlayerSurfaceStateForTest();

	/** Test-only: skin and shirt wetness as after MinutesPlayed (below 0: the real minutes) in this weather. */
	UFUNCTION(BlueprintCallable, Category = "FM27|PlayerSurface")
	void SetSweatConditionsForTest(float TempC, float DewPointC, float MinutesPlayed);
#endif // WITH_EDITOR

	/** Reseed the debris and breath effect RNGs so harness captures are repeatable. */
	UFUNCTION(BlueprintCallable, Category = "FM27|Test")
	void ReseedEffectRngs(int32 Seed);

#if WITH_EDITOR
	/** Test-only: set the crowd, LED and precipitation clocks to ClockSeconds and push them to materials and the precip
	 *  instances now. These clocks advance once per successful poll, and harness wait loops poll a wall-clock-dependent
	 *  number of times, so without this the crowd phase and rain positions in captures vary between runs. */
	UFUNCTION(BlueprintCallable, Category = "FM27|Test")
	void ResetAnimClocksForTest(float ClockSeconds = 30.0f);
#endif // WITH_EDITOR

	UFUNCTION(BlueprintPure, Category = "FM27|PlayerSurface")
	float GetEffectiveAmbientTemperatureC() const;

	UFUNCTION(BlueprintPure, Category = "FM27|PlayerSurface")
	int32 GetActiveBreathParticleCount() const { return BreathParticles.Num(); }

	UFUNCTION(BlueprintPure, Category = "FM27|PlayerSurface")
	FString GetPlayerSurfaceStats(int32 EntityIndex) const;

	/** Read-only access for HUD rendering. */
	/** The TV graphic after a goal, part of the exported picture */
	void DrawGoalGraphic(class UCanvas* Canvas);
	/** The titles before the kick-off, at half-time and at the end */
	void DrawMatchTitle(class UCanvas* Canvas);
	/** The replay of the last half minute: its bar, one key or button, and the keys that are held down */
	void DrawReplayBar(class UCanvas* Canvas);
	bool IsReplayOn() const { return bReplayOn; }
	/** Tactical lines on the grass: the next set of them, or none */
	void CycleTacticLines();
	/** The small picture from high above: follows the ball, whole pitch, or none */
	void CycleDrone();
	void DrawDronePicture(class UCanvas* Canvas);
	void ReplayAction(EFM27ReplayAction Action);
	bool IsPhotoOn() const;
	void SteerReplay(const FVector& Keys, const FVector2D& MouseDeg, float Wheel, float Wind, float Value, bool bFast);
	bool ShouldDrawHud() const { return bShowHud && !SharedVideoExporter.IsActivelyExporting(); }

protected:
	virtual void BeginPlay() override;
	virtual void EndPlay(const EEndPlayReason::Type EndPlayReason) override;

public:
	virtual void Tick(float DeltaTime) override;
#if WITH_EDITOR
	virtual void PreSave(FObjectPreSaveContext SaveContext) override;
#endif

private:
	/** The label an actor has in the editor. A packaged program has none, so cooking writes them into LabelsForPackage. */
	FString LabelOf(const AActor* Actor) const;
	void GiveLabel(AActor* Actor, const FString& Label);

	UPROPERTY()
	TMap<FName, FString> LabelsForPackage;

	void EnsureSceneActorsBound();
	void DestroySpawnedPlayers();
	void DestroyCustomStadium();
	void SetNativePitchDepthBias(bool bEnable, const FVector2D& HalfExtentsCm = FVector2D::ZeroVector);
	void ApplyKitMetadata(const FFM27MatchMetaBlock& Meta);
	void ApplyFrame(const FFM27FrameSlot& Slot, const FFM27MatchMetaBlock& Meta, float DeltaTime);
	void UpdateBroadcastCamera(const FFM27FrameSlot& Slot, const FVector& BallPosCm, float DeltaTime);
	void UpdateTvView(const FVector& BallPosCm, float DeltaTime);
	bool UsesNearSideCutaway() const;
	void RefreshCurrentCamera();
	void ProcessSharedVideoCommands();
	void UpdateFreeCameraFromPanel(float DeltaTime);
	void ResetFreeCamera();
	void PublishSharedVideoCameraState();
	void SetStadiumBroadcastCameraOffset(const FVector2D& OffsetCm);
	void HideAllEntities();
	void StoreInterpSnapshot(int32 EntityIndex, const FVector& RootPosCm, const FQuat& RootRot, float UeScale, const FTransform* LocalTransforms, bool bFemaleRig, bool bTeleport);
	void ApplyInterpolatedPoses(double Alpha);
	void BlendPoses(const TArray<FFM27InterpPose>& Prev, const TArray<FFM27InterpPose>& Curr, double Alpha);
	void TickPoseInterpolation();
	double GetBlendAlpha() const;
	void StoreCameraFrame(const FFM27FrameSlot& Slot, bool bCut);
	FFM27CameraState GetBlendedCamera(const FFM27FrameSlot& Slot) const;
	static void BlendCameras(const FFM27CameraState& From, const FFM27CameraState& To, float Alpha, FFM27CameraState& Out);
	bool GetViewHalfSize(double& OutTanH, double& OutTanV, FVector2D& OutPixels) const;
	/** Whether a ball of this radius may be in the picture, and how many pixels high it would be. True if the view is not known. */
	bool IsInPicture(const FVector& Where, double RadiusCm, double& OutPixels) const;
	void PauseOffscreenPoses();
	void ChoosePlayerLods();
	/** The set of bodies that r.FM27.PlayerBodies names */
	void ChoosePlayerBodies();
	int32 PlayerBodiesShown = 2;
	void UpdateKitPrint();
	float KitPrintShown = -1.0f;
	float KitShadeShown = -1.0f;
	float SockFoldsShown = -1.0f;
	/** Kit cloth drawn from one side or from both, see r.FM27.ShortsInside */
	void ChooseKitSides();
	int32 ShortsInsideShown = -1;
	int32 ArmpitClothShown = 1;
	void UpdateBoots();
	void CheckBootSwitches();
	void CopySurfaceDataToBoots(int32 EntityIdx);
	void SetBootParameter(FName Name, float Value);
	UMaterialInstanceDynamic* GetBootMaterial(int32 Design);
	int32 BootsShown = -1;
	void UpdateBallCarrier(bool bBallValid, float MatchTime);
	void SaveHeadLog();
	void UpdateHeadGlance(int32 i, float Dt, bool bReset, const FVector& RootPosCm, const FQuat& RootRot, bool bBallValid, struct FFM27MotionPolishConfig& OutConfig);
	void LogHead(int32 i, float MatchTime, float GlanceWeight);
	FFM27HeadGlance EntityGlances[FM27_MAX_ENTITIES];
	int32 BallCarrier = INDEX_NONE;		// who has the ball now
	int32 LastBallCarrier = INDEX_NONE;
	int32 LastCarrierOfTeam[2] = { INDEX_NONE, INDEX_NONE };
	float LastCarrierSec[2] = { 0.0f, 0.0f };	// match time
	FFM27MatchShot MatchShot;
	int64 OpeningGeneration = -1;		// the match whose opening shot has been decided
	double GetDrawnMatchSec() const;
	bool GetDrawnPerson(int32 Index, FVector& OutPosCm, FVector& OutForward) const;
	bool IsInTheWay(int32 Index, const FVector& EyeCm, const FVector& PersonCm, double GapCm) const;
	void NotifyCameraCut();
	void BeginGoalShots(int32 ScoringSide);
	void StartMatchShot(EFM27Shot Kind, double NowSec);
	void EndMatchShot();
	void ChooseShotSide(bool bRuns);
	bool UpdateMatchShot(const FFM27FrameSlot& Slot);
	void PlaceShotCamera(const FVector& EyeCm, const FRotator& Rot, double TanHalfV, double FocusCm);
	TSharedPtr<struct FFM27MoreCameras> MoreCameras;		// spidercam, player camera, director
	struct FFM27MoreCameras& GetMoreCameras();
	int32 GetCameraModeCount() const;
	void StartMoreCameras();
	void FollowBall(const FVector& BallPosCm, float DeltaTime, double SoftLagCm);
	double GetOwnGoalSide(int32 Team) const;
	void UpdateSpidercam(const FVector& BallPosCm, float DeltaTime);
	void ChooseFollowedPlayer(int32 Step);
	bool UpdatePlayerCamera(const FVector& BallPosCm);
	void UpdateManagerView(const FVector& BallPosCm);
	double GetManagerEyeCm(int32 Bench) const;
	FString GetFollowedPlayerLabel() const;
	void UpdateDirector(const FFM27FrameSlot& Slot, double NowSec, bool bMayCut);
	bool StartDirectedShot(EFM27Shot Kind, int32 Person, double NowSec);
	bool IsTakerWaiting() const;
	int32 GetDirectorLevel() const;
	int32 NumLooking = 0;				// how many look away right now
	FVector HeadsBallPosCm = FVector::ZeroVector;
	FVector HeadsBallVelCm = FVector::ZeroVector;	// in match time
	float HeadsBallTime = 0.0f;
	FVector SlowBallVelCm = FVector::ZeroVector;	// the ball's speed a moment ago
	int32 BallTeam = INDEX_NONE;		// the last team that had it
	int32 StrikeOf[2] = { INDEX_NONE, INDEX_NONE };	// the last strike: each team's nearest when the ball began to change its way, not the marker it flies past a moment later
	double StrikeGapCm[2] = { 0.0, 0.0 };
	float StrikeStartSec = 0.0f;		// match time
	float StrikeSec = 0.0f;				// the last frame that still belongs to it
	FVector StrikeFromCm = FVector::ZeroVector;
	float StrikePeakCm = 0.0f;			// the ball's highest speed since, cm/s
	float ShotSpeedSec = 0.0f;
	FVector ShotSpeedFromCm = FVector::ZeroVector;
	void WatchShots(int32 Toucher, float MatchTime, double KickCm, const FVector& BallBeforeCm);
	bool IsOwnStrike(int32 Side) const;
	int32 FindScorer(int32 Side) const;
	TSharedPtr<struct FFM27GoalGraphic> GoalGraphic;
	struct FFM27GoalGraphic& GetGoalGraphic();
	void BeginGoalGraphic(int32 Side);
	void EndGoalGraphic();
	void LoadClubNames();
	TSharedPtr<struct FFM27MatchTitles> MatchTitles;
	struct FFM27MatchTitles& GetMatchTitles();
	void NoteGoal(int32 Side, const FString& Name, const FString& Minute);
	void TakeBackGoals();
	FString GetMinuteText();
	void WatchMatchPeriod(const FFM27FrameSlot& Slot, int64 Generation, bool bReplay);
	void WatchBoardBreak(int32 Period, int64 Generation);
	int32 PickBoardState(bool& bOutBlinkOff) const;
	bool AreMatchTitlesOn() const;
	void ShowMatchTitle(const FString& Heading, double WaitSec, double LongestSec);
	void EndMatchTitle();
	double BreakShotWantedSec = -1.0e9;	// real time
	bool ChooseSweep();
	void DrawHeldBall();
	TSharedPtr<struct FFM27Apart> BodiesApart;
	void UpdatePlayersApart(const FFM27FrameSlot& Slot, double Dt, bool bCut);
	FVector PlayerApartShift(int32 Entity) const;
	TSharedPtr<struct FFM27Tactics> Tactics;
	void UpdateTacticLines();
	TSharedPtr<struct FFM27Drone> Drone;
	void UpdateDrone();
	TSharedPtr<struct FFM27LampGlow> LampGlow;
	void UpdateLampGlow();
	void ForgetLampGlow();
	/** A low sun in the lens (r.FM27.SunFlare), see FM27LiveBridgeActor_SunFlare.cpp */
	TSharedPtr<struct FFM27SunFlare> SunFlare;
	void UpdateSunFlare();
	void ForgetSunFlare();
	/** Players and officials in snow (r.FM27.SnowLight), see FM27LiveBridgeActor_SnowLight.cpp */
	TSharedPtr<struct FFM27SnowLight> SnowLight;
	void UpdateSnowLight();
	/** Shadows in the sun (r.FM27.SunShadow): soft and stored for roof and stands, fine for the players, see FM27LiveBridgeActor_SunShadow.cpp */
	TSharedPtr<struct FFM27SunShadow> SunShadow;
	void UpdateSunShadow();
	void UpdateStoredSunShadow(bool bWanted);
	void ForgetSunShadow();
	TSharedPtr<struct FFM27Replay> Replay;
	struct FFM27Replay& GetReplay();
	bool bReplayOn = false;
	bool bReplayCamera = false;			// the replay itself moves the camera right now
	float HoldShown = 0.0f;				// how firmly BallHolder has the ball in this picture
	bool IsReplayWanted() const;
	void RecordReplayFrame(const FFM27FrameSlot& Slot, float MatchDt, bool bCut);
	void RecordReplayPicture();
	void RecordReplayNet(int32 Goal, double Sec);
	void ForgetReplay();
	void StartReplay();
	void EndReplay();
	void TickReplay(float RealDt);
	void SetReplayTime(double Sec);
	void ShowLivePeople();
	void DrawReplayWorld();
	void DrawReplayNets();
	void ReadStands(struct FFM27Stands& Out) const;
	void SetStands(const struct FFM27Stands& In);
	void TickReplayStands(float LiveDt);
	void RestoreLiveNets();
	void UpdateReplayCamera(float RealDt);
	void ChooseReplayTarget(int32 Step);
	bool GetReplayPerson(int32 Index, FVector& OutPosCm, FVector& OutForward) const;
	float GetReplayStep() const;
	FString GetShortName(int32 Person) const;
	void StartPhoto();
	void EndPhoto();
	bool PhotoAction(EFM27ReplayAction Action);
	void ChangePhotoValue(int32 Steps);
	double FindFocusCm(FVector& OutPoint) const;
	void ApplyPhoto(float RealDt);
	void TakePicture();
	void DrawPhotoBar(class UCanvas* Canvas);
	void DrawReplayKeys(class UCanvas* Canvas, double X, double W, double KeysY, double S) const;
	int32 FindBallHolder(const FVector& Ball, double& OutHeight) const;
	bool GetDrawnHands(int32 Index, FVector& OutLeft, FVector& OutRight) const;
	void PutHandsOnBall(int32 Index, double Share);
	int32 BallHolder = INDEX_NONE;		// who has the ball in his hands
	int32 CarryingHand = 0;				// 0 = both, 1 = left, 2 = right
	float InHands = 0.0f;				// 1 = drawn in the hands, 0 = where FM27 reports it
	double HandReachCm = 0.0;			// how far the carrying hand was in front of the body
	double HeldBallSec = -1.0e6;		// match time of the last picture
	double HeldFreshSec = 0.0;
	double HeldSinceSec = 0.0;
	double HeldHeightCm = 0.0;			// the fixed height FM27 reports for this hold
	bool bHeldAtHeight = false;			// it has reported it, before that he is picking the ball up
	FVector HeldBallPosCm = FVector::ZeroVector;
	FVector HeldBallLastCm = FVector::ZeroVector;	// FM27's ball in the last picture
	FVector HeldBallVelCm = FVector::ZeroVector;	// its speed, measured over some pictures
	FVector HeldSpeedFromCm = FVector::ZeroVector;
	double HeldSpeedSec = 0.0;
	FString HeadLogText;
	float HeadTestYawDeg = 0.0f;
	void UpdateKeeperParts();
	void CheckKeeperSwitches();
	void CopySurfaceDataToKeeperPart(int32 EntityIdx);
	int32 KeeperPartsShown = 0;	// see WantedKeeperParts
	void SkipUnseenEffects(bool bKnownView, const FTransform& CamXf, double TanH, double TanV, double TallestPixels);
	void DrawEverything();
	bool bSkipSkinGlow = false;
	FVector GetCameraBallPosCm(bool bFrameJustApplied) const;
	void FlushDeferredBallEvents();
	bool ShouldDeferBallEvents() const;
	void RefreshHudStatusString(const FFM27FrameSlot* LatestSlot);
	void ApplyLightingAndWeather(
		float TimeOfDay,
		float WetnessStrength,
		int32 PitchPattern,
		float FogDensity = 0.0f,
		float WindStrength = 0.0f,
		uint8 PrecipType = 0,
		float PrecipIntensity = 0.0f);
	void UpdateStadiumLightingCaptures();
	void RefreshSkyAndReflections();
	int32 CalibrateLoadedStadiumMaterials(UStaticMeshComponent* Smc) const;
	void ApplyGoalNetAppearance();
	void UpdateGoalNetImpactMaterial(const FVector& PosCm, const FVector& DirCm, float PhaseRad, float StrengthCm);
	// Goal nets that move (FM27LiveBridgeActor_Net.cpp)
	void InitializeGoalNets();
	void DestroyGoalNets();
	void ResetGoalNets();
	void ShowGoalNets(bool bMoving);
	void UpdateGoalNets(float DeltaTime);
	void ShakeGoalNet(const FVector& WorldPosCm, const FVector& BallVelCm);
	void FindGoalFrameHit(const FVector& BallPosCm, double MatchTime);
	void PlaceGoalCords(int32 Goal, const FM27GoalNet::FPoint& Left, const FM27GoalNet::FPoint& Right);
	void UploadGoalNetShape(int32 Goal, bool bCut, const float* Shape = nullptr);
	void SwayGoalNet(int32 Goal, bool bMoves, float DeltaTime);
	void CollectLimbs(const FVector& Centre, const FVector2D& HalfSize, TFunctionRef<FM27GoalNet::FPoint(const FVector&)> ToLocal, TArray<FM27GoalNet::FLimb>& Out) const;
	double GetDrawnMatchTime() const;
	void LogGoalNets(double Ms, double MatchTime, const FVector& Ball) const;
	bool AreGoalNetsMoving() const;
	// Corner flags of cloth (FM27LiveBridgeActor_Flags.cpp)
	void InitializeCornerFlags();
	void DestroyCornerFlags();
	void ResetCornerFlags();
	void UpdateCornerFlags();
	void HitCornerFlag(const FVector& WorldPosCm, const FVector& VelCm);
	void UploadCornerFlagShape(int32 Flag, bool bCut);
	bool AreCornerFlagsMoving() const;
	FVector GetClothWind() const;
	// Referee and assistants (FM27LiveBridgeActor_Officials.cpp)
	void NoteKitForOfficials(int32 Pair, const UTexture2D* Kit, const FLinearColor& Shirt);
	void UpdateOfficialsKit();
	void UpdateOfficialsFlags();
	void ResetOfficialsFlags();
	void DestroyOfficials();
	UStaticMesh* BuildGoalNetMesh();
	void ResolveAndLoadStadiumForTeam(int32 HomeTeamId, int32 StadiumId = 0);
	bool LoadGlbStadiumFromSpec(
		const FString& GlbPath,
		const FVector& OffsetCm,
		const FRotator& RotationDeg,
		float Scale,
		bool bHideDefaultStadium,
		bool bHideDefaultPitch,
		bool bHideDefaultGoals,
		bool bReverseTangents,
		const FVector2D& BroadcastCameraOffsetCm,
		const FVector2D& NativePitchHalfExtentsCm,
		const FString& Label);
	void SetActorTreeHidden(AActor* RootActor, bool bHide) const;
	FString ResolveEffectiveStadiumsDir() const;
	FString ResolveEffectiveKitsDir() const;
	FString ResolveEffectiveFacesDir() const;
	void LoadKitsConfig();
	UTexture2D* LoadKitPngTexture(const FString& PngPath);
	UTexture2D* ResolveKitTextureForTeam(int32 TeamId, int8 KitType, bool bGoalkeeper);
	void ApplyPlayerMaterials(int32 EntityIdx, UFM27PoseableMeshComponent* PoseComp, int32 KitIdx) const;
	void UpdateBodyHeadSections(int32 EntityIdx) const;
	void UpdateRealFaceNeckBands(int32 EntityIdx) const;
	struct FRealFaceEyeSide
	{
		bool bValid = false;
		float RadiusCm = 0.0f;
		TArray<FVector> CentresCm; // UE cm, SK_Mannequin bind-pose component space, file order
	};
	FRealFaceEyeSide& GetRealFaceEyeSide(int32 UniqueId);
	void UpdateRealFaceEyes(int32 EntityIdx, bool bNewMount);
	USkeletalMesh* LoadOrGetRealFaceMesh(int32 UniqueId, UTexture*& OutSkinTex, UTexture*& OutHairTex, UTexture*& OutNeckTex);
	/** Shared tail of the sync and async loads: reads the skin, hair and neck textures, runs the one-time ref check, fills the four caches. */
	void CompleteRealFaceLoad(int32 UniqueId, UglTFRuntimeAsset* Asset, USkeletalMesh* FaceMesh, USkeleton* BodySkeleton,
		UTexture*& OutSkinTex, UTexture*& OutHairTex, UTexture*& OutNeckTex);
	USkeleton* ResolveRealFaceBodySkeleton() const;
	void QueueRealFaceLoad(int32 UniqueId, const FString& GlbPath);
	void PumpRealFaceLoads();
	void HandleRealFaceParsed(UFM27RealFaceLoadTask* Task, TSharedPtr<FglTFRuntimeParser> Parser);
	void HandleRealFaceAssetLoaded(UFM27RealFaceLoadTask* Task, UglTFRuntimeAsset* Asset);
	void HandleRealFaceMeshLoaded(UFM27RealFaceLoadTask* Task, USkeletalMesh* Mesh);
	void FinishRealFaceLoadTask(UFM27RealFaceLoadTask* Task);
	friend class UFM27RealFaceLoadTask;
	void ApplyEntityHeadAndHair(int32 EntityIdx, const FFM27EntityDescriptor& Desc, const FFM27EntityAppearance& App, bool bIsFemale);
	void ApplyBodyNeckMaterial(int32 EntityIdx) const;

	FFM27SharedMemoryReader  Reader;
	FFM27SharedVideoExporter SharedVideoExporter;
	FFM27CameraControls      CameraControls;
	bool                     bAppliedInitialExportCameraMode = false;
	FFM27Retargeter         Retargeter;
	FFM27Retargeter         FemaleRetargeter;
	bool                    bFemaleRigReady = false;
	FTransform              MaleHeadAnchorTransform = FTransform::Identity;
	FTransform              FemaleHeadAnchorTransform = FTransform::Identity;
	TArray<FTransform>      MaleRefCS;
	TArray<FTransform>      FemaleRefCS;

	UPROPERTY(Transient)
	TArray<TObjectPtr<AActor>> EntityActors;

	UPROPERTY(Transient)
	TArray<TObjectPtr<UFM27PoseableMeshComponent>> EntityPoseComps;

	/** Scanned football boots of everybody, both feet in one */
	UPROPERTY(Transient)
	TArray<TObjectPtr<USkeletalMeshComponent>> EntityBootParts;

	UPROPERTY(Transient)
	TArray<TObjectPtr<UMaterialInstanceDynamic>> ScanBootMids;

	UPROPERTY(Transient)
	TObjectPtr<UMaterialInterface> ScanBootsMaterial;

	/** Gloves and long sleeves of the goalkeepers, empty for everybody else */
	UPROPERTY(Transient)
	TArray<TObjectPtr<USkeletalMeshComponent>> EntityKeeperParts;

	UPROPERTY(Transient)
	TObjectPtr<UMaterialInterface> KeeperGlovesMaterial;

	UPROPERTY(Transient)
	TArray<TObjectPtr<USceneComponent>> EntityHeadAnchors;

	UPROPERTY(Transient)
	TArray<TObjectPtr<UStaticMeshComponent>> EntityFallbackHeadComps;

	UPROPERTY(Transient)
	TArray<TObjectPtr<UStaticMeshComponent>> EntityFallbackHairComps;

	// Hair styles of players without a face pack head (FM27LiveBridgeActor_Hair.cpp). Loaded the first time one is worn.
	UPROPERTY(Transient)
	TArray<TObjectPtr<UStaticMeshComponent>> EntityBeardComps;

	UPROPERTY(Transient)
	TArray<TObjectPtr<UMaterialInstanceDynamic>> EntityStyleMats;

	UPROPERTY(Transient)
	TArray<TObjectPtr<UMaterialInstanceDynamic>> EntityBeardMats;

	UPROPERTY(Transient)
	TMap<FName, TObjectPtr<UStaticMesh>> HairStyleMeshes;

	UPROPERTY(Transient)
	TMap<FName, TObjectPtr<UTexture2D>> HairPaintTextures;

	UStaticMesh* LoadHairStyleMesh(const TCHAR* Style);
	UTexture2D* LoadHairPaint(const TCHAR* Name);
	void SetHairPart(UStaticMeshComponent* Comp, TObjectPtr<UMaterialInstanceDynamic>& Mid, UStaticMesh* Mesh, const FVector& Location, double Scale, const FLinearColor& Colour);
	// Returns false when the styles are not imported; the caller then shows one of the three old ones.
	bool ApplyEntityOwnHair(int32 EntityIdx, const FFM27EntityDescriptor& Desc, const FFM27EntityAppearance& App, bool bIsFemale, const FLinearColor& Colour);
	void ClearEntityOwnHair(int32 EntityIdx);

	// Generated faces of players without a face pack head (FM27LiveBridgeActor_Faces.cpp): one skin per player for the
	// body's Head and Neck slots, null while the player has a face pack head or the faces are not imported.
	UPROPERTY(Transient)
	TArray<TObjectPtr<UMaterialInstanceDynamic>> EntityOwnFaceMats;

	UPROPERTY(Transient)
	TMap<FName, TObjectPtr<UMaterialInterface>> OwnFaceSkins;

	UMaterialInterface* LoadOwnFaceSkin(const FString& Name);
	void ApplyEntityOwnFace(int32 EntityIdx, const FFM27EntityDescriptor& Desc, const FFM27EntityAppearance& App, bool bIsFemale);
	void ClearEntityOwnFace(int32 EntityIdx);
	// The skin on the body's own head: the generated face, else the plain body skin.
	UMaterialInstanceDynamic* GetEntityHeadSkin(int32 EntityIdx) const;

	// Skinned RealFaces heads (Stage B3 Option 2): skeletal followers of EntityPoseComps via SetLeaderPoseComponent.
	UPROPERTY(Transient)
	TArray<TObjectPtr<USkeletalMeshComponent>> EntityRealFaceComps;

	// RealFace eyeballs: two per entity, attached to PoseComp socket "head". Shown only while a RealFace is mounted.
	UPROPERTY(Transient)
	TArray<TObjectPtr<UStaticMeshComponent>> EntityRealFaceEye0Comps;

	UPROPERTY(Transient)
	TArray<TObjectPtr<UStaticMeshComponent>> EntityRealFaceEye1Comps;

	UPROPERTY(Transient)
	TObjectPtr<UStaticMesh> RealFaceEyeMeshAsset;

	bool bRealFaceEyeMeshLoadFailed = false;

	// Parsed <UniqueId>.eyes.json per RealFace. bValid false means missing or invalid; tried and logged once.
	TMap<int32, FRealFaceEyeSide> RealFaceEyeSideCache;

	UPROPERTY(Transient)
	TArray<TObjectPtr<UMaterialInstanceDynamic>> EntityHairMats;

	// Per-entity skin MID for the body's Neck slot when a RealFace with a neck texture is mounted.
	UPROPERTY(Transient)
	TArray<TObjectPtr<UMaterialInstanceDynamic>> EntityNeckMats;

	UPROPERTY(Transient)
	TArray<TObjectPtr<UMaterialInstanceDynamic>> KitShortsMats; // 0=HomeOut, 1=HomeGK, 2=AwayOut, 3=AwayGK, 4=Official

	UPROPERTY(Transient)
	TArray<TObjectPtr<UMaterialInstanceDynamic>> KitShirtMats;

	UPROPERTY(Transient)
	TArray<TObjectPtr<UMaterialInstanceDynamic>> EntitySkinMats;

	UPROPERTY(Transient)
	TObjectPtr<UMaterialInstanceDynamic> PlayerBootsMid;

	UPROPERTY(Transient)
	TMap<FString, TObjectPtr<UTexture2D>> LoadedKitTextureCache;

	// Body skin tone of each loaded RealFace (the flat part of its neck picture), so arms and legs match the face.
	TMap<int32, FLinearColor> RealFaceSkinToneCache;

	// Average cloth colour behind the shirt number, per loaded kit texture.
	TMap<const UTexture2D*, FLinearColor> KitBackPanelColors;
	// What the prints of a loaded kit texture lie on: the cloth behind the shorts number, and how much of each brightness is behind name and number.
	struct FKitPrintPlaces
	{
		FLinearColor Shorts;
		float        Tones[16];
		float        NearOfficials[4];		// how much of the shirt could be taken for each colour of the referee's kits
	};
	TMap<const UTexture2D*, FKitPrintPlaces> KitPrintPlaces;

	/** All names of this match for the kit material, one field per player (r.FM27.ShirtNames). */
	UPROPERTY(Transient)
	TObjectPtr<UTextureRenderTarget2D> ShirtNamesPicture;
	TArray<FString>      ShirtNames;
	TArray<float>        ShirtNameSqueeze;		// how much narrower a long name is printed, 1 = as drawn, 0 = no name
	void                 UpdateShirtNames(const FFM27MatchMetaBlock& Meta);
	void                 PushShirtName(int32 EntityIndex, UPrimitiveComponent& Body) const;

	// Shirts that swing (FM27LiveBridgeActor_ShirtSwing.cpp)
	struct FShirtSwing
	{
		FVector Place[4], Off[4], Speed[4];		// front, back, left, right: at the hips, how far the cloth is from there, how fast it moves
		FVector Hips = FVector::ZeroVector;
		double LastSec = 0.0;					// match time
		double Phase = 0.0;						// of the gusts
		bool bValid = false;
	};
	TArray<FShirtSwing>  ShirtSwings;			// one per player slot, on the heap
	bool                 bShirtSwingShown = false;
	void                 UpdateShirtSwing();

	/** The arms of all players for the kit material, whose shirt bends around them (FM27LiveBridgeActor_ShirtArms.cpp) */
	UPROPERTY(Transient)
	TObjectPtr<UTexture2D> ShirtArmsTex;
	TArray<FVector4f>    ShirtArmsDrawn;		// the picture before
	bool                 bShirtArmsShown = false;
	void                 UpdateShirtArms();
	/** Pixels of a loaded kit texture, four bytes each */
	void                 NoteKitPrintPlaces(const UTexture2D* Kit, const TArray<uint8>& Pixels, int32 Width, int32 Height);
	/** The thin line around name and number, alpha 0 where they stand out by themselves */
	FLinearColor         GetPrintLine(const UTexture2D* Kit, const FLinearColor& Print) const;

	UPROPERTY(Transient)
	TMap<int32, TObjectPtr<USkeletalMesh>> RealFaceSkeletalMeshCache;

	UPROPERTY(Transient)
	TMap<int32, TObjectPtr<UTexture>> RealFaceSkinTexCache;

	UPROPERTY(Transient)
	TMap<int32, TObjectPtr<UTexture>> RealFaceHairTexCache;

	// Neck base colour baked into the RealFace GLB as its last image (see LoadOrGetRealFaceMesh). Null when absent.
	UPROPERTY(Transient)
	TMap<int32, TObjectPtr<UTexture>> RealFaceNeckTexCache;

	TSet<int32> MissingRealFaceIds;

	// Async RealFaces loads: FIFO of tasks waiting for a slot, and tasks whose glTFRuntime calls are running.
	UPROPERTY(Transient)
	TArray<TObjectPtr<UFM27RealFaceLoadTask>> RealFaceLoadQueue;

	UPROPERTY(Transient)
	TArray<TObjectPtr<UFM27RealFaceLoadTask>> RealFaceLoadsInFlight;

	// Assets of finished loads, still rooted. Un-rooted on the next pump so the parser's last reference never drops on a glTFRuntime worker.
	UPROPERTY(Transient)
	TArray<TObjectPtr<UglTFRuntimeAsset>> RealFaceAssetsToUnroot;

	bool   bRealFaceReapplyPending = false;
	bool   bRealFaceBatchActive = false;
	double RealFaceBatchStartSec = 0.0;
	double RealFaceLastPumpSec = 0.0;
	double RealFaceBatchLongestFrameMs = 0.0;
	int32  RealFaceBatchFrames = 0;
	int32  RealFaceBatchHeads = 0;

	TMap<FString, FString> KitConfigToRelativePath;
	int32 PlayerSkinSlotIdx = -1;
	int32 PlayerKitSlotIdx = 1;
	int32 PlayerBootsSlotIdx = -1;
	bool bUsingThreeSlotHumanMesh = false;

	UPROPERTY(Transient)
	TObjectPtr<UMaterialInstanceDynamic> PitchSurfaceMid;

	UPROPERTY(Transient)
	TObjectPtr<UMaterialInstanceDynamic> TurfShellsMid;

	/** The material the map gives the 16 grass layers. */
	UPROPERTY(Transient)
	TObjectPtr<UMaterialInterface> TurfLayersMaterial;

	/** Stands in for the 16 grass layers: 8 of them in distant views, or one surface that looks through all of them. */
	UPROPERTY(Transient)
	TObjectPtr<UStaticMeshComponent> FarTurfShellsComp;

	bool bFarTurfShells = false;
	bool bOnePassTurf = false;
	bool bOnePassTurfWanted = false;

	UPROPERTY(Transient)
	TObjectPtr<UInstancedStaticMeshComponent> TurfClumpISM;

	UPROPERTY(Transient)
	TObjectPtr<UMaterialInstanceDynamic> TurfClumpMid;

	UPROPERTY(Transient)
	TObjectPtr<UInstancedStaticMeshComponent> TurfDebrisISM;

	UPROPERTY(Transient)
	TObjectPtr<UInstancedStaticMeshComponent> TurfMistISM;

	UPROPERTY(Transient)
	TObjectPtr<UInstancedStaticMeshComponent> BreathVaporISM;

	UPROPERTY(Transient)
	TObjectPtr<UTexture2D> LiveWearTex;

	// Where slides tore the pitch, kept until the end of the match
	UPROPERTY(Transient)
	TObjectPtr<UTexture2D> SlideMarkTex;

	// Our two pictures behind the wear (prepare_turf_wear.py), for the grass materials
	UPROPERTY(Transient)
	TObjectPtr<UTexture2D> TurfWearMaskTex;

	UPROPERTY(Transient)
	TObjectPtr<UTexture2D> TurfDirtTex;

	bool bTurfWearPicturesLoaded = false;

	struct FFM27DebrisParticle
	{
		FVector Pos = FVector::ZeroVector;
		FVector Vel = FVector::ZeroVector;
		FRotator Rot = FRotator::ZeroRotator;
		FVector AngVelDeg = FVector::ZeroVector;
		FVector BaseScale = FVector(1.0);
		float Life = 0.0f;
		float MaxLife = 0.5f;
		float GravityZ = -980.0f;
		float Drag = 1.4f;
		float Bounce = 0.25f;
		float ExpandRate = 0.0f;
		float CustomData[4] = { 0.05f, 0.04f, 0.02f, 0.82f };
	};
	static constexpr int32 MaxTurfDebrisParticles = 384;
	static constexpr int32 MaxTurfMistParticles = 256;
	static constexpr int32 MaxBreathParticles = 192;
	TArray<FFM27DebrisParticle> TurfDebrisParticles;
	TArray<FFM27DebrisParticle> TurfMistParticles;
	TArray<FFM27DebrisParticle> BreathParticles;
	bool bTurfDebrisHadInstances = false;
	bool bTurfMistHadInstances = false;
	bool bBreathHadInstances = false;
	bool bHasManualTempOverride = false;
	float ManualKitFlutterOverride = -1.0f;
	FVector2D ManualKitAirflowOverride = FVector2D::ZeroVector;
	float EntityLowerStain[FM27_MAX_ENTITIES]{};
	float EntityUpperStain[FM27_MAX_ENTITIES]{};
	float EntityExertion[FM27_MAX_ENTITIES]{};
	float EntityStainSeed[FM27_MAX_ENTITIES]{};
	float EntityShirtNumber[FM27_MAX_ENTITIES]{}; // printed on the back by the kit material; 0 = none
	float EntityBootStyle[FM27_MAX_ENTITIES]{};   // colour set 1-10 in the boots material; 0 = plain black
	float EntityStainSide[FM27_MAX_ENTITIES]{};
	double EntityLastSlideStainSec[FM27_MAX_ENTITIES]{};
	float EntityNextBreathSec[FM27_MAX_ENTITIES]{};

	// Dirt of the ground on kit and skin (FM27LiveBridgeActor_Mud.cpp)
	static constexpr int32 FM27_MUD_ZONES = 15;
	static constexpr int32 FM27_MUD_POINTS = 26;
	struct FFM27PlayerMud
	{
		float Zones[FM27_MUD_ZONES]{};        // 0 clean, 1 as dirty as this part can get
		float Boots = 0.0f;
		int32 GapsDone = 0;                   // how many entries of UnseenMinutes this player has had his falls for
	};
	struct FFM27MudTouch
	{
		FVector At[FM27_MUD_POINTS]{};        // where the points of the body were in the last match frame
		bool bValid = false;
		uint32 Down = 0;                      // one bit per point: lies on the ground, so its landing has been counted
	};
	TMap<int32, FFM27PlayerMud> PlayerMud;    // by player id, so nobody is clean again after a cut
	TArray<FVector2f> UnseenMinutes;          // from, to: match minutes FM27 jumped over
	TArray<FFM27MudTouch> PlayerMudTouch;     // one per player slot, on the heap: Unreal allows 64 KB in front of the last property
	float MudClockMinutes = 0.0f;
	float GetMudStrength() const;
	FFM27PlayerMud& GetPlayerMud(int32 EntityIndex);
	void DrawFall(FFM27PlayerMud& Mud, struct FRandomStream& Luck, float Strength) const;
	void UpdateMudClock(float ClockMinutes, bool bReplay);
	void TrackPlayerMud(int32 EntityIndex, float PelvisZ, float Dt);
	void PushPlayerMud(int32 EntityIndex);
	void ResetPlayerMud();

	void InitializeBreathVapor();
	void UpdateBreathVapor(float DeltaTime);
	TSharedPtr<struct FFM27Breath> Breath;
	bool UpdateColdBreath(float DeltaTime);
	void ForgetBreath();
	TSharedPtr<struct FFM27Spray> Spray;
	bool SplashWater(const FVector& AtCm, const FVector& WayCm, int32 Count, float SpeedScale, bool bFromBall);
	TSharedPtr<struct FFM27Spray> TurfBits;
	bool ThrowTurfBits(const FVector& AtCm, const FVector& WayCm, int32 Kind, int32 Count, float SpeedScale, bool bFromBall);
	void UpdateWaterSpray(float DeltaTime);
	void ForgetWaterSpray();
	void PushPlayerSurfaceCustomData(int32 EntityIndex, bool bTeleportCut);
	void ResetAllPlayerSurfaceState();

	// How wet players are (FM27LiveBridgeActor_Sweat.cpp)
	TMap<int32, float> CameOnMinute;          // by player id: the match minute we first saw them play
	int64 SweatMatchTeams = 0;
	uint32 SweatMatchGeneration = 0;
	int32 SweatMatchFrames = 0;
	float SweatClockMinutes = 0.0f;
	bool bFeedHasClimate = false;             // false: 14 deg C and average English humidity
	float FeedTemperatureC = 14.0f;
	float FeedLatitude = 0.0f;
	float FeedLongitude = 0.0f;
	int32 FeedDayOfYear = 1;
	float RainOnPlayers = 0.0f;               // a pitch wet from sprinklers does not wet the players
	float ManualSweatLevel = -1.0f;           // tests: one level for skin and shirt
	float ManualMinutesPlayed = -1.0f;
	float ManualDewPointC = -100.0f;
	FLinearColor EntitySkinTone[FM27_MAX_ENTITIES]{}; // shows through a soaked shirt
	void UpdateMinutesPlayed(const FFM27FrameSlot& Slot, const FFM27MatchMetaBlock& Meta, float ClockMinutes);
	float GetMinutesPlayed(int32 EntityIndex) const;
	float GetDewPointC() const;
	float GetSweatDryingPower() const;
	float GetSweatRate(int32 EntityIndex) const;
	float GetSkinSweat(int32 EntityIndex) const;
	float GetShirtSoak(int32 EntityIndex) const;
	bool bHideDefaultPitchActive = false;
	float FeedPitchRating = -1.0f;	// 0 terrible .. 200 perfect, below 0: the game sent none
	uint32 TurfWearSeed = 0u;		// where the patches of wear lie, see UpdateTurfWear
	bool bTurfWearPushed = false;
	double LastBallVelZ = 0.0;
	double LastBallImpactDebrisSec = -10.0;
	double EntityLastDebrisSec[FM27_MAX_ENTITIES]{};
	uint32 DebrisRngState = 0x20261214u;
	uint32 BreathRngState = 0x5EED2026u;

	static constexpr int32 LiveWearWidth = 2048;
	static constexpr int32 LiveWearHeight = 1024;
	TArray<FColor> LiveWearPixels;
	int32 LiveWearRelaxCursor = 0;
	// Changed 32x16 px tiles of the wear map, one bit per tile and one word per tile row. Only these go to the GPU.
	static constexpr int32 LiveWearTileWidth = 32;
	static constexpr int32 LiveWearTileHeight = 16;
	static_assert(LiveWearWidth / LiveWearTileWidth == 64, "one uint64 holds a row of tiles");
	uint64 LiveWearDirtyTiles[LiveWearHeight / LiveWearTileHeight]{};
	uint32 LastWearMatchGeneration = 0;

	// 2.6 x 3.9 cm per pixel, two bytes: the direction of the slide, as long as the pitch is torn there (128 = untouched). Only
	// a slide changes it.
	static constexpr int32 SlideMarkWidth = 4096;
	static constexpr int32 SlideMarkHeight = 2048;
	TArray<uint16> SlideMarkPixels;
	// One shin or thigh of a player that lies on the grass
	struct FSlideTrack
	{
		FVector2D StartFront, StartBack, LastFront, LastBack, Dir;
		float DraggedCm = 0.0f;
		float HardCm = 0.0f;	// how much of it was fast enough to tear the pitch
		float PeakSpeedCm = 0.0f;
		float Force = 0.0f;	// 0 just hard enough for a mark, 1 the deepest
		bool bDown = false;
		bool bTorn = false;
	};
	static constexpr int32 SlidePartCount = 4;
	FSlideTrack SlideTracks[FM27_MAX_ENTITIES][SlidePartCount];
	FVector2D LastTurfClumpCenterCm = FVector2D(1e9, 1e9);
	bool bTurfClumpsPopulated = false;
	FVector InitialTurfShellsLoc = FVector::ZeroVector;
	FVector InitialTurfShellsScale = FVector(150.0, 106.0, 1.0);
	bool bInitialTurfShellsCached = false;

	static float GetSurfaceWearDurabilityFactor(int32 SurfaceType);
	void UpdateTurfWear(const FFM27MatchMetaBlock& Meta);
	static float GetSurfaceShellHeightScale(int32 SurfaceType);
	UStaticMesh* BuildTurfLayersMesh(TConstArrayView<float> LayerZCm);
	void ChooseTurfMaterial();
	void UpdateTurfShellLayers();
	/** Tells the pass for the lamps' contact shadows (FM27LampContact.usf) where lamps, players, ball and goals are. */
	void UpdateLampContact();
	/** Tells the pass for the soft shade on the pitch (FM27PlayerShade.usf) where the limbs of all players are. */
	void UpdatePlayerShade() const;
	static bool DoesSurfaceHave3DBlades(int32 SurfaceType);
	float NextDebrisRand01();
	void ApplyPitchSurfaceAndCondition();
	void InitializeTurfDebris();
	void EmitReactiveDebrisBurst(
		const FVector& WorldPosCm,
		const FVector& DirCm,
		int32 BurstKind,
		int32 Count,
		float SpeedScale,
		bool bPreStepForSnapshot,
		bool bStampScar,
		int32* InOutDirtyMinY = nullptr,
		int32* InOutDirtyMaxY = nullptr,
		bool bFromBall = false);
	void UpdateTurfDebris(float DeltaTime);
	void UploadTurfDebrisInstances();

	void InitializeLiveWearTexture();
	void BindLiveWearTextureToTurfMids();
	void StampLiveWearDisc(
		const FVector& WorldPosCm,
		const FVector2D& BendDir,
		float RadiusCm,
		float TrampleStrength,
		float PermanentWearStrength,
		int32& InOutDirtyMinY,
		int32& InOutDirtyMaxY);
	void ResetSlideMarks();
	void EndSlide(int32 EntityIndex, int32 Part);
	void StopPlayerSlides(int32 EntityIndex);
	void TrackPlayerSlides(int32 EntityIndex, const FVector (&Body)[5], float Dt);
	void StampSlideMark(const FSlideTrack& Track, int32 Part, const FVector2D& Front, const FVector2D& Back, float StepCm, float Fade);
	void UploadSlideMarks(int32 MinX, int32 MinY, int32 MaxX, int32 MaxY);
	void MarkLiveWearDirty(int32 MinX, int32 MinY, int32 MaxX, int32 MaxY);
	void UploadLiveWearRows(int32 MinY, int32 MaxY);
	void InitializeTurfClumps();
	FVector GetTurfClumpFocusPos() const;
	void UpdateTurfClumpGrid(const FVector& FocusPosCm, bool bForceRebuild = false);

	UPROPERTY(Transient, DuplicateTransient)
	TObjectPtr<UStaticMeshComponent> NativePitchVisual;

	TWeakObjectPtr<UStaticMeshComponent> NativePitchVisualSource;
	bool bNativePitchWasVisible = false;

	UPROPERTY(Transient)
	TObjectPtr<AActor> CustomStadiumActor;

	UPROPERTY(Transient)
	TObjectPtr<AActor> TestGltfPreviewActor;

	UPROPERTY(Transient)
	TObjectPtr<ADirectionalLight> KeyLightActor;

	UPROPERTY(Transient)
	TObjectPtr<ASkyLight> SkyLightActor;

	UPROPERTY(Transient)
	TObjectPtr<AExponentialHeightFog> HeightFogActor;

	// Env_SkyAtmosphere, greyed for day overcast. Level defaults are cached on first use and restored otherwise.
	UPROPERTY(Transient)
	TObjectPtr<USkyAtmosphereComponent> SkyAtmosphereComp;

	UPROPERTY(Transient)
	TObjectPtr<UVolumetricCloudComponent> VolumetricCloudComp;

	TSet<TWeakObjectPtr<UStaticMeshComponent>> HiddenNearSideStadiumComps;
	void UpdateNearSideStadiumObstruction(const FVector& CamPos, const FRotator& CamRot, const FVector& LookPt, float FocalMm, bool bAllowHide);
	void RestoreHiddenNearSideStadiumComps();

	bool bSkyAtmoDefaultsCached = false;
	float SkyAtmoDefaultRayleighScale = 0.0331f;
	FLinearColor SkyAtmoDefaultRayleighColor = FLinearColor(0.175287f, 0.409607f, 1.0f, 1.0f);
	float SkyAtmoDefaultMieScale = 0.003996f;
	FLinearColor SkyAtmoDefaultLuminance = FLinearColor::White;

	UPROPERTY(Transient)
	TObjectPtr<APostProcessVolume> PostProcessActor;

	UPROPERTY(Transient)
	TArray<TObjectPtr<ASpotLight>> FloodLightActors;

	UPROPERTY(Transient)
	TArray<TObjectPtr<APointLight>> StandCanopyLightActors;

	UPROPERTY(Transient)
	TObjectPtr<ASphereReflectionCapture> PitchReflectionCaptureActor;

	UPROPERTY(Transient)
	TArray<TObjectPtr<UMaterialInstanceDynamic>> GoalNetMids;

	// The moving nets with their poles and cords, and the parts of the map they replace. In twos: goal at -X, goal at +X.
	UPROPERTY(Transient)
	TArray<TObjectPtr<UStaticMeshComponent>> MovingNetParts;

	UPROPERTY(Transient)
	TArray<TObjectPtr<UStaticMeshComponent>> GoalPoleComps;

	UPROPERTY(Transient)
	TArray<TObjectPtr<UStaticMeshComponent>> GoalCordComps;

	UPROPERTY(Transient)
	TArray<TObjectPtr<UStaticMeshComponent>> StiffNetParts;

	UPROPERTY(Transient)
	TArray<TObjectPtr<UMaterialInstanceDynamic>> MovingNetMids;

	UPROPERTY(Transient)
	TArray<TObjectPtr<UTexture2D>> GoalNetShapeTex;

	struct FFM27GoalNets;
	struct FFM27GoalNetsDelete { void operator()(FFM27GoalNets* Nets) const; };
	TUniquePtr<FFM27GoalNets, FFM27GoalNetsDelete> GoalNets;

	// The cloth corner flags and the parts of the map they replace: SW, NW, SE, NE
	UPROPERTY(Transient)
	TArray<TObjectPtr<UStaticMeshComponent>> CornerFlagComps;

	UPROPERTY(Transient)
	TArray<TObjectPtr<UTexture2D>> CornerFlagShapeTex;

	UPROPERTY(Transient)
	TArray<TObjectPtr<UStaticMeshComponent>> StiffFlagParts;

	struct FFM27CornerFlags;
	struct FFM27CornerFlagsDelete { void operator()(FFM27CornerFlags* Flags) const; };
	TUniquePtr<FFM27CornerFlags, FFM27CornerFlagsDelete> CornerFlags;

	// Kit and flags of the referee and his assistants
	struct FFM27Officials;
	struct FFM27OfficialsDelete { void operator()(FFM27Officials* Data) const; };
	TUniquePtr<FFM27Officials, FFM27OfficialsDelete> Officials;
	UPROPERTY(Transient)
	TObjectPtr<UTexture2D> OfficialsKit;
	UPROPERTY(Transient)
	TArray<TObjectPtr<UStaticMeshComponent>> OfficialsParts;		// one flag for each assistant
	UPROPERTY(Transient)
	TArray<TObjectPtr<UTexture2D>> OfficialsFlagShapes;
	float NetPrevMatchTime = 0.0f;	// match times of the two frames the picture lies between
	float NetCurrMatchTime = 0.0f;

	UPROPERTY(Transient)
	TObjectPtr<UInstancedStaticMeshComponent> WeatherPrecipISM;

	UPROPERTY(Transient)
	TObjectPtr<UMaterialInstanceDynamic> WeatherPrecipMid;

	UPROPERTY(Transient)
	TObjectPtr<UInstancedStaticMeshComponent> WeatherSprayISM;

	UPROPERTY(Transient)
	TObjectPtr<UMaterialInstanceDynamic> WeatherSprayMid;

	// --- Phase 3A: Automatic 3D VAT crowds, supporter flags/banners/confetti/flares, and roof cutaway ---
	struct FCrowdFlareEmitter
	{
		FVector PosCm = FVector::ZeroVector;
		FLinearColor Color = FLinearColor(0.95f, 0.12f, 0.08f, 1.0f);
		float Phase = 0.0f;
		float EmitAccum = 0.0f;
	};

	struct FCrowdSmokePuff
	{
		FVector PosCm = FVector::ZeroVector;
		FVector VelCm = FVector::ZeroVector;
		FLinearColor Color = FLinearColor(0.92f, 0.22f, 0.14f, 1.0f);
		float Age = 0.0f;
		float MaxAge = 6.5f;
		float StartScale = 1.6f;
		float EndScale = 7.5f;
		float PeakOpacity = 0.58f;
		float YawDeg = 0.0f;
	};

	struct FCrowdConfettiPiece
	{
		FVector PosCm = FVector::ZeroVector;
		FVector VelCm = FVector::ZeroVector;
		FLinearColor Color = FLinearColor::White;
		float Age = 0.0f;
		float MaxAge = 7.5f;
		float Phase = 0.0f;
		float TumbleRate = 4.0f;
	};

	UPROPERTY(Transient)
	TObjectPtr<UInstancedStaticMeshComponent> CrowdSpectatorISM;

	UPROPERTY(Transient)
	TObjectPtr<UMaterialInstanceDynamic> CrowdSpectatorMid;
	/** Six dressed people in the same seats (r.FM27.FanShapes), FM27LiveBridgeActor_CrowdPeople.cpp */
	UPROPERTY(Transient)
	TArray<TObjectPtr<UInstancedStaticMeshComponent>> CrowdPeopleISMs;
	UPROPERTY(Transient)
	TArray<TObjectPtr<UStaticMesh>> CrowdPeopleMeshes;
	UPROPERTY(Transient)
	TObjectPtr<UMaterialInterface> CrowdPeopleBaseMaterial;
	UPROPERTY(Transient)
	TObjectPtr<UMaterialInstanceDynamic> CrowdPeopleMid;
	bool                 LoadCrowdPeople();
	void                 FillCrowdPeople(const TArray<FTransform>& Seats, const TArray<float>& Data, int32 NumData);
	void                 ClearCrowdPeople();
	void                 UpdateCrowdPeople();
	/** Supporters' flags and who holds them (r.FM27.StandFlags), FM27LiveBridgeActor_SupporterFlags.cpp */
	UPROPERTY(Transient)
	TObjectPtr<UInstancedStaticMeshComponent> SupporterFlagsISM;
	UPROPERTY(Transient)
	TObjectPtr<UMaterialInterface> SupporterFlagsBaseMaterial;
	UPROPERTY(Transient)
	TObjectPtr<UMaterialInstanceDynamic> SupporterFlagsMid;
	UPROPERTY(Transient)
	TObjectPtr<UTexture2D> FlagCrestHome;
	UPROPERTY(Transient)
	TObjectPtr<UTexture2D> FlagCrestAway;
	uint32               FlagLook = 0;		// colours and teams the flags were last made for
	bool                 LoadSupporterFlags();
	void                 PlaceSupporterFlags(const TArray<FTransform>& Seats, TArray<float>& Data, int32 NumData);
	void                 ClearSupporterFlags();
	void                 DrawFlagCrest(int32 Side, int32 TeamId);
	void                 UpdateSupporterFlags(bool bPeople);

	UPROPERTY(Transient)
	TObjectPtr<UInstancedStaticMeshComponent> CrowdFlagISM;

	UPROPERTY(Transient)
	TObjectPtr<UMaterialInstanceDynamic> CrowdFlagMid;

	UPROPERTY(Transient)
	TObjectPtr<UInstancedStaticMeshComponent> CrowdGiantBannerISM;

	UPROPERTY(Transient)
	TObjectPtr<UMaterialInstanceDynamic> CrowdGiantBannerMid;

	UPROPERTY(Transient)
	TObjectPtr<UInstancedStaticMeshComponent> CrowdConfettiISM;

	UPROPERTY(Transient)
	TObjectPtr<UInstancedStaticMeshComponent> CrowdFlareCoreISM;

	UPROPERTY(Transient)
	TObjectPtr<UInstancedStaticMeshComponent> CrowdFlareSmokeISM;

	UPROPERTY(Transient)
	TArray<TObjectPtr<APointLight>> CrowdFlareLights;

	TArray<FCrowdFlareEmitter> CrowdFlareEmitters;
	TArray<FCrowdSmokePuff> CrowdSmokePuffs;
	TArray<FCrowdConfettiPiece> CrowdConfettiPieces;
	TArray<FVector> CachedFlagAnchorPos;
	TArray<float> CachedFlagAnchorYaw;
	TArray<uint8> CachedFlagAnchorIsAway;
	TArray<FTransform> CachedBannerAnchorXforms;
	TArray<FVector> CachedFlareAnchorPos;
	bool bCrowdSmokeHadInstances = false;
	bool bCrowdConfettiHadInstances = false;

	FLinearColor CrowdHomePrimary = FLinearColor(0.76f, 0.06f, 0.08f, 1.0f);
	FLinearColor CrowdHomeSecondary = FLinearColor(0.95f, 0.95f, 0.96f, 1.0f);
	FLinearColor CrowdAwayPrimary = FLinearColor(0.08f, 0.28f, 0.72f, 1.0f);
	FLinearColor CrowdAwaySecondary = FLinearColor(0.96f, 0.88f, 0.18f, 1.0f);
	float CrowdAnimTime = 0.0f;
	float RoofCutawayYCm = -3350.0f;
	float RoofCutawayMinZCm = 1150.0f;
	float RoofHighCutawayYCm = -950.0f;
	float RoofHighCutawayMinZCm = 4350.0f;
	/** Share of the pitch the stadium shades in the Day Clear sun (stadium.json pitch_day_shade, absent below 0.55). */
	float StadiumPitchDayShade = 0.0f;
	/** stadium.json roof_closed: no rain, snow, fog or wet grass reaches the pitch. */
	bool bStadiumRoofClosed = false;
	/** stadium.json indoor_lighting: no useful daylight either, so the floodlit look is used at any hour. */
	bool bStadiumIndoorLighting = false;
	/** Closed roofs and roofs that hang below the floodlights: every lamp keeps its shadow, or the pitch gets too bright, unless bLampsThroughRoof. */
	bool bStadiumRoofBlocksLamps = false;
	/** The floodlights hang above or inside this ground's low roof, and whether they now shine through it (r.FM27.LowRoofLamps). */
	bool bStadiumLowRoof = false;
	bool bLampsThroughRoof = false;
	bool WantsLampsThroughRoof() const;
	void SetStadiumLightingFacts(float PitchDayShade, bool bRoofClosed, bool bIndoorLighting, bool bRoofBlocksLamps = false, bool bLowRoof = false);
	/** Sky and bounce light per place, worked out beforehand (FM27LiveBridgeActor_StoredLight.cpp). */
	TSharedPtr<class FPrecomputedVolumetricLightmap> StoredLight;
	UPROPERTY(Transient)
	TObjectPtr<class UMapBuildDataRegistry> StoredLightRegistry;
	/** The kind of light now set, as in the file names: day, evening, gevening (r.FM27.GreyEvenings) or night and the weather. Empty = no stored light. */
	FString StoredLightKind;
	/** What StoredLight was loaded from, and the direction to the sun it is for. */
	FString StoredLightPath;
	FVector StoredLightToSun = FVector::ZeroVector;
	/** How much of the stored light on the pitch comes straight from lamps, 0 to 1. The blades do not shade each other from that part. */
	float StoredLampShareOnGrass = 0.0f;
	/** The file with the light of the lamps does not exist yet, the one loaded does not have it. */
	bool bStoredLightWithoutLamps = false;
	bool bStoredLightRough = false;	// only until the full one is calculated, like the one above
	int32 StoredLightSetting = 0;
	/** Set by every change of light or stadium; the file is loaded once, after all changes of a frame. */
	bool bStoredLightDue = false;
	int32 SkyCaptureAgainIn = 0;	// frames until the sky is captured once more, see UpdateStadiumLightingCaptures
	void UpdateStoredLight();
	/** The calculation of what is missing here: the running program, what it works on (<stadium>_<kind>), what was tried already. */
	FProcHandle StoredLightCalculation;
	TArray<FString> StoredLightCalculating;
	TSet<FString> StoredLightTried;
	double StoredLightLookedAt = 0.0;
	double StoredLightMissingSince = 0.0;
	void CalculateStoredLight();
	void StopStoredLightCalculation();
	FString DescribeStoredLightLamps() const;
	void WriteStoredLightKind(const FString& Path, const FString& Lights) const;
	void WriteStoredLightCrowd(const FString& Path) const;
	void UpdateStoredLightIfDue();
	void RemoveStoredLight();
	/** Light on the stands from lamps that only the calculation knows, in lux. 0 = none, or indoors, which has its own. */
	float StandLampLux = 0.0f;
	void ShowStandLamps();
	float ManualWindStrengthOverride = -1.0f;
	int32 SpawnedCrowdTotalCount = 0;
	int32 SpawnedCrowdHomeCount = 0;
	int32 SpawnedCrowdAwayCount = 0;
	int32 SpawnedCrowdFlagCount = 0;
	int32 SpawnedCrowdBannerCount = 0;
	bool bCrowdUsedCSectionMeshes = false;

	void InitializeCrowdComponents();
	void RebuildStadiumCrowds(AActor* TargetStadiumActor);
	void ClearStadiumCrowds();
	void RebuildCrowdTendencyProps();
	void UpdateCrowdShaderParams();
	void UpdateCrowdAtmosphere(float DeltaTime);
	void UpdateStadiumRoofCutawayMpc(bool bAllowCutaway);

	// --- Phase 3B: Reactive LED perimeter/jumbotrons, BallContact furniture physics, NOAA sun, IsWinterBall ---
	UPROPERTY(Transient)
	TObjectPtr<UMaterialInstanceDynamic> BallMid;

	UPROPERTY(Transient)
	TArray<TObjectPtr<UMaterialInstanceDynamic>> GoalPostMids;

	UPROPERTY(Transient)
	TObjectPtr<UMaterialInstanceDynamic> CornerFlagPoleMids[4];

	UPROPERTY(Transient)
	TObjectPtr<UMaterialInstanceDynamic> CornerFlagClothMids[4];

	UPROPERTY(Transient)
	TObjectPtr<UMaterialInstanceDynamic> LedPerimeterMid;

	UPROPERTY(Transient)
	TObjectPtr<UMaterialInstanceDynamic> JumbotronMid;

	UPROPERTY(Transient)
	TObjectPtr<UTexture2D> JumbotronTex;

	UPROPERTY(Transient)
	TArray<TObjectPtr<AStaticMeshActor>> LedPerimeterActors;

	UPROPERTY(Transient)
	TArray<TObjectPtr<AStaticMeshActor>> StadiumScreenActors;

	UPROPERTY(Transient)
	TArray<TObjectPtr<ARectLight>> LedBounceLights;

	// Advertising boards between events (FM27LiveBridgeActor_AdBoards.cpp)
	UPROPERTY(Transient)
	TObjectPtr<UTextureRenderTarget2D> AdClubPicture;
	uint32 AdClubKey = 0;
	FName AdBoardsMaterial;
	bool bPrintedAdBoards = false;
	bool bAdClubKnown = false;
	void UpdateAdBoards();
	bool DrawAdClubPicture();
	bool GetAdLight(FLinearColor& OutColor, float& OutBoost) const;

	TArray<TWeakObjectPtr<UStaticMeshComponent>> HiddenGlbAdboardComps;
	float LedAnimTime = 0.0f;
	int32 ActiveBoardEventMode = 0;
	float ActiveBoardEventTimer = 0.0f;
	int32 BoardHomeScore = 0;
	int32 BoardAwayScore = 0;
	int32 BoardClockMin = 0;
	int32 BoardClockSec = 0;
	int32 BoardAddedMin = 0;
	int32 BoardHomeTeamId = 0;
	int32 BoardAwayTeamId = 0;
	int32 BoardEventSide = 0; // side that scored: 0 home, 1 away
	int32 BoardBreak = 0; // EFM27BoardState for half-time or full time, 0 while the match is on
	FIntPoint BreakClock = FIntPoint::ZeroValue;
	int32 BreakPeriod = INDEX_NONE;
	int32 BreakClockSteps = 0;
	int64 BreakGeneration = -1;
	TSharedPtr<struct FFM27StadiumBoard> StadiumBoard;
	TSharedPtr<struct FFM27ClubNames> ClubNames;
	FString ActiveStadiumDir;
	uint32 LastBoardKey = 0;
	float LastBoardRenderMs = 0.0f;
	bool bStadiumCutawayActive = false;
	// Live goal detection
	int64 ScoreGeneration = -1;
	bool bScoreKnown = false;
	bool bGoalReactionActive = false;
	FIntPoint MoodsBeforeGoal = FIntPoint::ZeroValue;
	// Crowd blends from MoodRampFrom to the current moods while CrowdMoodRamp runs 0 -> 1
	FIntPoint MoodRampFrom = FIntPoint::ZeroValue;
	float CrowdMoodRamp = 1.0f;
	float CrowdMoodRampSec = 1.0f;
	int32 HiddenGlbAdboardCount = 0;

	// Pitch-furniture physics state
	FVector PostHitPosCm = FVector(5250.0, 0.0, 244.0);
	FVector PostHitDirCm = FVector(1.0, 0.0, 0.0);
	float PostHitAge = 10.0f;
	float PostHitAmpCm = 0.0f;

	FVector CornerFlagHitDir[4] = { FVector(1,0,0), FVector(1,0,0), FVector(1,0,0), FVector(1,0,0) };
	float CornerFlagHitAge[4] = { 10.0f, 10.0f, 10.0f, 10.0f };
	float CornerFlagHitAmpCm[4] = { 0.0f, 0.0f, 0.0f, 0.0f };

	FVector HoardingHitPosCm = FVector(0.0, 3650.0, 50.0);
	float HoardingHitAge = 10.0f;
	double LastAutoContactSec = -10.0;

	// NOAA physical sun cache
	float LastComputedSunElevationDeg = 46.0f;
	float LastComputedSunAzimuthDeg = 180.0f;
	FRotator LastComputedSunRot = FRotator(-46.0, 32.0, 0.0);
	float LastAutoExposureBias = -13.6f;
	TArray<TWeakObjectPtr<UMaterialInstanceDynamic>> SeatMids[2];	// of the loaded stadium: home and away stands, with their own colours
	TArray<FLinearColor> SeatColors[2];
	float SeatShadeShown[2] = { 1.0f, 1.0f };
	void ForgetSeats();

	void InitializeReactiveStadiumSystems();
	void DestroyReactiveStadiumSystems();
	void SyncStadiumAdboardsAndScreens(AActor* TargetStadiumActor);
	void LoadStadiumBoard();
	void DestroyStadiumScreens();
	void UpdateStadiumScreenVisibility(bool bCutawayActive);
	void UpdateStadiumBoard(float DeltaTime);
	void RenderStadiumBoard();
	void UploadBoardTexture(TArray<FColor>&& Pixels, const FIntPoint& Size);
	const struct FFM27ClubCrest* FindClubCrest(int32 TeamId);
	void UpdateMatchScore(int32 HomeGoals, int32 AwayGoals, int32 ClockMin, int32 ClockSec, int32 AddedMin, int32 HomeTeamId, int32 AwayTeamId, int64 Generation, bool bReplay);
	void StartGoalReaction(int32 ScoringSide);
	void EndGoalReaction();
	void UpdateReactiveStadiumSystems(float DeltaTime);
	void ApplyBallWinterState();
	bool ComputePhysicalSolarState(float LocalHour, FRotator& OutKeyRot, float& OutElevDeg, float& OutAzDeg) const;

	TArray<FFM27EntityPoseState> EntityPoseStates;
	int32                EntityLastUniqueIds[FM27_MAX_ENTITIES]{};
	int32                EntityLastKitPair[FM27_MAX_ENTITIES]{};
	bool                 EntityIsFemale[FM27_MAX_ENTITIES]{};
	int32                EntityBodyType[FM27_MAX_ENTITIES]{};
	int32                EntityMountedRealFaceId[FM27_MAX_ENTITIES]{};
	mutable int32        EntityNeckBandShown[FM27_MAX_ENTITIES]{}; // last RealFace neck band shown (-1 = none); dedupes the log
	int32                EntityNeckMatUniqueId[FM27_MAX_ENTITIES]{}; // RealFace UniqueId whose neck MID is in EntityNeckMats (0 = none)
	FLinearColor         TeamNumberColors[4]{};
	FLinearColor         TeamShirtColors[4]{};

	bool    bRigInitialized = false;
	double  LastConnectAttemptSec = -10.0;

	bool    bHasSmoothTarget = false;
	FVector SmoothTargetCm = FVector::ZeroVector;
	double  SmoothBallHeightCm = 0.0;
	float   CameraNearClipCm = 0.0f;   // nearer things are left out of the picture; 0 = off
	FVector LatestBallPosCm = FVector(0.0, 0.0, 11.0);
	bool    bHasPrevBallPos = false;
	FVector PrevBallPosCm = FVector(0.0, 0.0, 11.0);
	double  NetImpactTimeSec = -10.0;
	FVector NetImpactPosCm = FVector::ZeroVector;
	FVector NetImpactDirCm = FVector(-1.0, 0.0, 0.0);
	float   NetImpactPower = 0.0f;

	bool    bHasLastSlot = false;
	TUniquePtr<FFM27FrameSlot> ScratchSlot;
	TUniquePtr<FFM27FrameSlot> LastAppliedSlot;
	uint32  LastStreamFlags = 0;

	TArray<FTransform>   PrecipTransforms;
	TArray<FTransform>   SprayTransforms;
	FVector              EntityPrevPosCm[FM27_MAX_ENTITIES]{};
	FVector              EntityVelCmPerSec[FM27_MAX_ENTITIES]{};
	bool                 bHasEntityPrevPos[FM27_MAX_ENTITIES]{};
	bool                 EntityIsGoalkeeper[FM27_MAX_ENTITIES]{};
	uint8                EntityKinds[FM27_MAX_ENTITIES]{};		// EFM27EntityKindCode
	int32                EntityTeams[FM27_MAX_ENTITIES]{};
	bool                 bHasLastFrameMatchTime = false;
	float                LastFrameMatchTime = 0.0f;
	bool                 bLastFrameIsReplay = false;
	bool                 bHasLastAppliedFrameSeq = false;
	uint64               LastAppliedFrameSeq = 0;
	TArray<FFM27FrameSlot> RecordedTestSlots;
	int64                MotionPolishSamples = 0;
	int64                MotionPolishStanceSamples = 0;
	int64                MotionPolishLockedSamples = 0;
	int64                MotionPolishRawSubgroundSamples = 0;
	int64                MotionPolishFinalSubgroundSamples = 0;
	int64                MotionPolishTeleportResets = 0;
	double               MotionPolishSumRawAbsSoleZ = 0.0;
	double               MotionPolishSumFinalAbsSoleZ = 0.0;
	double               MotionPolishSumRawStanceSlip = 0.0;
	double               MotionPolishSumFinalStanceSlip = 0.0;
	double               MotionPolishMaxLeanDeg = 0.0;
	double               MotionPolishMaxHeadLookDeg = 0.0;
	int64                MotionPolishKneeOnsetCount = 0;
	double               MotionPolishSumKneeOnsetDeg = 0.0;
	double               MotionPolishMaxKneeOnsetDeg = 0.0;
	int64                MotionPolishReleaseGapSamples = 0;
	double               MotionPolishSumReleaseGapCm = 0.0;
	double               MotionPolishMaxReleaseGapCm = 0.0;
	int64                MotionPolishReleaseStepSamples = 0;
	double               MotionPolishSumReleaseStepExcessCm = 0.0;
	double               MotionPolishMaxReleaseStepExcessCm = 0.0;

	// Render-rate pose interpolation: the two latest data-frame snapshots per entity (and the ball) plus frame timing
	TArray<FFM27InterpPose> EntityInterpPrev;
	TArray<FFM27InterpPose> EntityInterpCurr;
	float                EntityInterpAppliedAlpha[FM27_MAX_ENTITIES]{}; // < 0: actor pose did not come from the interpolation pass
	FVector              InterpBallPrevPos = FVector::ZeroVector;
	FVector              InterpBallCurrPos = FVector::ZeroVector;
	FQuat                InterpBallPrevRot = FQuat::Identity;
	FQuat                InterpBallCurrRot = FQuat::Identity;
	bool                 bInterpBallHasPrev = false;
	bool                 bInterpBallHasCurr = false;
	float                InterpBallAppliedAlpha = -1.0f;
	bool                 bHasInterpArrival = false;
	double               PlaySec = 0.0;			// the time this picture shows
	uint64               InterpFromFrameSeq = 0;	// the picture lies between this frame and LastAppliedFrameSeq
	FFM27CameraState     InterpPrevCamera{};		// FM27's own camera in the same two frames
	FFM27CameraState     InterpCurrCamera{};
	bool                 bInterpHasCamera = false;
	double               InterpLastFrameStartSec = 0.0;
	TArray<FFM27DeferredBallEvent> DeferredBallEvents;
	double               InterpCurrFrameArrivalSec = 0.0;
	double               InterpFrameIntervalSec = 0.05;
	double               InterpArrivalEmaSec = 0.05;
	bool                 bHasInterpPrevTimestamp = false;
	int64                InterpPrevTimestampUs = 0;
	FVector              BallVelCmPerSec = FVector::ZeroVector;
	FVector              LastPrecipCamLoc = FVector::ZeroVector;
	FVector              LastPrecipCamFwd = FVector(0.0, 0.93, -0.36);
	float                WeatherSimTime = 0.0f;
	float                LastEffectiveWetness = 0.0f;
	float                LastRainIntensity = 0.0f;
	float                LastSnowIntensity = 0.0f;
	float                LastSnowCoverage = 0.0f;
	float                SnowAroundShown = 0.0f;		// what the stadium's materials have now, below 0 = not known
	void                 ShowSnowAround();
	/** Where the crowd sits, one byte per metre around the pitch: no snow on the floor there. */
	UPROPERTY(Transient)
	TObjectPtr<UTexture2D> SnowSeatsTex;
	/** The many flakes far away and the grey they make, drawn over the picture (r.FM27.SnowVeil). */
	UPROPERTY(Transient)
	TObjectPtr<UMaterialInstanceDynamic> SnowVeilMid;
	FVector              SnowVeilCamLoc = FVector::ZeroVector;
	double               SnowVeilDriftCm = 0.0;		// how far the camera has moved sideways past them
	void                 UpdateSnowVeil();
	/** The field of fine streaks and the grey air when it rains, drawn over the picture (r.FM27.RainVeil). */
	UPROPERTY(Transient)
	TObjectPtr<UMaterialInstanceDynamic> RainVeilMid;
	void                 UpdateRainVeil();
	float                LastSkinWetRgh = 0.56f;
	void                 UpdateWeatherParticles(float DeltaTime, const FVector& CamLoc);

	int32   EffectiveLightingMode = 1; // 1=Daylight, 2=Golden, 3=Night
	int32   EffectiveWeatherMode = 1;  // 1=Clear, 2=Overcast, 3=Rain, 4=HeavyRain, 5=Snow
	int32   CameraMode = 0;            // 0=Broadcast TV, 1=FM27 Live, 2=Free-Fly, 3=Tele Broadcast, 4=End to End, 5=Full Width, 6=Spidercam, 7=Player Cam, 8=Manager's View
	bool    bPrevUseTvGantryCamera = true;
	float   BroadcastFocalMm = 62.0f; // R5b: was 50; gantry near players 5-6% -> 8-11% of frame height
	float   BroadcastHeightOffsetCm = 0.0f;
	float   BroadcastDistOffsetCm = 0.0f;
	FVector2D StadiumBroadcastCameraOffsetCm = FVector2D::ZeroVector; // distance away from pitch, height
	FVector  FreeCamLoc = FVector(0.0, -5400.0, 2450.0);
	FRotator FreeCamRot = FRotator(-24.0, 90.0, 0.0);
	float    FreeCamFocalMm = 35.0f;
	FVector  FreeCamPanelMove = FVector::ZeroVector; // forward, right, up; eased, -1 to 1
	FVector  FreeCamPanelLook = FVector::ZeroVector; // right, up, zoom in; eased, -1 to 1
	int32    PanelViewMode = -1;       // the view that the two values below belong to
	double   PanelHeightOffsetCm = 0.0;
	double   PanelZoom = 1.0;
	float   CachedTimeOfDay = 15.0f;
	float   CachedWetness = 0.0f;
	float   CachedFogDensity = 0.0f;
	float   CachedWindStrength = 0.0f;
	uint8   CachedPrecipType = 0;
	float   CachedPrecipIntensity = 0.0f;
	int32   CachedPitchPattern = 0;
	int32   LastLoadedHomeTeamId = MIN_int32;
	int32   LastLoadedStadiumId = MIN_int32;
	int32   ManualStadiumCycleIndex = -1;

	int32   VisibleEntityCount = 0;
	int32   LastCalibratedStadiumMaterialCount = 0;
	bool    bIsInsideActorTick = false;
	float   LastTickComputeMs = 0.0f;
	FString ActiveStadiumLabel = TEXT("Default");
	FString HudOverrideState;
	FString CachedHudStatusLine = TEXT("WAITING | Local\\FM27_LiveBridge_v2");
};
