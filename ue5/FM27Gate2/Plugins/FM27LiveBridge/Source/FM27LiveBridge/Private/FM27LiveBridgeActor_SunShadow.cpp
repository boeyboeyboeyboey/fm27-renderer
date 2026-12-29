// Shadows in the sun. The sun and the stadium stand still, so the shadow of roof and stands is worked out once per stadium and light, with edges
// as soft as the sun makes them from that height, and laid over the sun as a light function (M_SunShadow, build_sun_shadow.py). Players, ball and
// goals are left alone in the shadow maps, which makes those cheap enough to be fine.
#include "FM27LiveBridgeActor.h"

#include "CineCameraActor.h"
#include "CineCameraComponent.h"
#include "Components/DirectionalLightComponent.h"
#include "Components/SceneCaptureComponent2D.h"
#include "Components/SpotLightComponent.h"
#include "Components/StaticMeshComponent.h"
#include "Engine/DirectionalLight.h"
#include "Engine/SpotLight.h"
#include "Engine/StaticMesh.h"
#include "Engine/TextureRenderTarget2D.h"
#include "Engine/World.h"
#include "HAL/IConsoleManager.h"
#include "Kismet/KismetRenderingLibrary.h"
#include "Materials/MaterialInstanceDynamic.h"
#include "Materials/MaterialParameterCollection.h"
#include "Materials/MaterialParameterCollectionInstance.h"
#include "UObject/StrongObjectPtr.h"

#include "FM27LiveBridgeActorInternal.h"

using namespace FM27BridgeInternal;

static TAutoConsoleVariable<int32> CVarFM27SunShadow(
	TEXT("r.FM27.SunShadow"),
	1,
	TEXT("Shadows in the sun. 1 = players' shadows fine enough from the match camera to show arms and legs, roof and stands with soft edges, 0 = as before 29 Dec 2026: ")
	TEXT("blurred, with combed edges near the body and a dark block beside raised feet, 2 = as 1, but roof and stands are drawn with every picture and have hard edges ")
	TEXT("(for comparison). Can be changed during a match."));

/** Kept outside the actor, whose size is limited */
struct FFM27SunShadow
{
	TWeakObjectPtr<AActor> Stadium;							// whose shadow is stored
	FVector ToGround = FVector::ZeroVector;					// and under which sun
	TArray<TWeakObjectPtr<UStaticMeshComponent>> Parts;		// throw no shadow of their own meanwhile
	TStrongObjectPtr<UTextureRenderTarget2D> Depth;
	TStrongObjectPtr<UTextureRenderTarget2D> Areas;
	TStrongObjectPtr<UTextureRenderTarget2D> Pitch;
	TStrongObjectPtr<UMaterialInstanceDynamic> Mid;
	TStrongObjectPtr<UMaterialInterface> Bases[3];			// areas, pitch, light function. Held while their shaders are being made, or the garbage collection takes them
	bool bMissing = false;									// a material is not there, nothing to wait for
	bool bFromFar = false;									// no grass near the camera
	int32 MapSize = 0;										// of the engine's shadow maps, as they were found
};

namespace FM27Bridge_SunShadow
{
	// How far the short shadow beside the shadow map reaches. It only has to close the gap between boot and shadow. Before it was 6% of the picture,
	// over a metre from the match camera.
	constexpr float ContactCm = 8.0f;
	// The shadow map has four steps over 150 m. Cameras near the players need the first ones small. The match camera has nothing in its first 40 m,
	// and all players fell into the last step, with 6 cm a pixel: there the steps are the same size.
	constexpr float StepsNear = 2.8f;
	constexpr float StepsFar = 1.0f;

	const FVector2D PitchSize(12400.0, 8400.0);		// cm, the finished shadow: pitch and the ground around it, 3 cm a pixel
	const FVector2D Inside(5550.0, 3700.0);			// within the boards

	/** Steps and boards beside the pitch keep their live shadow: it falls so short that the sun leaves it sharp, and a low step is lost in the stored picture.
	 *  Not all low things, 400 parts more in the shadow maps cost 0.3 ms. */
	bool KeepsLiveShadow(const FBox& Part)
	{
		return Part.Max.Z < 125.0 && Part.Min.X < 6200.0 && Part.Max.X > -6200.0 && Part.Min.Y < 4600.0 && Part.Max.Y > -4600.0;
	}

	UTextureRenderTarget2D* Picture(UObject* Owner, ETextureRenderTargetFormat Format, int32 Width, int32 Height)
	{
		UTextureRenderTarget2D* New = NewObject<UTextureRenderTarget2D>(Owner, NAME_None, RF_Transient);
		New->RenderTargetFormat = Format;
		New->ClearColor = FLinearColor(1.0e6f, 0.0f, 0.0f, 0.0f);
		New->InitAutoFormat(Width, Height);
		New->UpdateResourceImmediate(true);
		return New;
	}

	/** Without roof and stands maps of twice the size cost 0.04 ms, with them 0.6 (measured by day from the match camera). */
	void SetMapSize(FFM27SunShadow& S, bool bLarge)
	{
		static IConsoleVariable* const Var = IConsoleManager::Get().FindConsoleVariable(TEXT("r.Shadow.MaxCSMResolution"));
		if (Var && (bLarge || S.MapSize > 0))
		{
			S.MapSize = S.MapSize > 0 ? S.MapSize : Var->GetInt();
			const int32 Size = bLarge ? FMath::Max(4096, S.MapSize) : S.MapSize;
			if (Var->GetInt() != Size)
			{
				Var->Set(Size, ECVF_SetByCode);
			}
		}
	}

	/** Roof and stands throw live shadows again. */
	void Drop(FFM27SunShadow& S, UDirectionalLightComponent* Sun)
	{
		for (const TWeakObjectPtr<UStaticMeshComponent>& Part : S.Parts)
		{
			if (Part.IsValid())
			{
				Part->SetCastShadow(true);
			}
		}
		S.Parts.Reset();
		if (Sun && S.Mid.IsValid())
		{
			Sun->SetLightFunctionMaterial(nullptr);
		}
		for (TStrongObjectPtr<UTextureRenderTarget2D>* Target : { &S.Depth, &S.Areas, &S.Pitch })
		{
			if (Target->IsValid())
			{
				(*Target)->ReleaseResource();		// else it stays in graphics memory until the next garbage collection
			}
			Target->Reset();
		}
		S.Mid.Reset();
		S.Stadium.Reset();
		SetMapSize(S, false);
	}
}
using namespace FM27Bridge_SunShadow;

/** At the end of the match. What belongs to this actor would keep the whole level in memory. */
void AFM27LiveBridgeActor::ForgetSunShadow()
{
	if (SunShadow.IsValid())
	{
		Drop(*SunShadow, IsValid(KeyLightActor) ? Cast<UDirectionalLightComponent>(KeyLightActor->GetLightComponent()) : nullptr);
	}
	SunShadow.Reset();
}

void AFM27LiveBridgeActor::UpdateSunShadow()
{
	UDirectionalLightComponent* Sun = IsValid(KeyLightActor) ? Cast<UDirectionalLightComponent>(KeyLightActor->GetLightComponent()) : nullptr;
	if (!Sun || !GetWorld() || !GetWorld()->IsGameWorld())
	{
		return;
	}
	if (!SunShadow.IsValid())
	{
		SunShadow = MakeShared<FFM27SunShadow>();
	}
	FFM27SunShadow& S = *SunShadow;
	const int32 Setting = CVarFM27SunShadow.GetValueOnGameThread();
	UpdateStoredSunShadow(Setting == 1);

	// How far away is the nearest grass, at the lower edge of the picture?
	double TanH = 0.0;
	double TanV = 0.0;
	FVector2D Pixels;
	if (GetViewHalfSize(TanH, TanV, Pixels))
	{
		const FTransform Camera = BroadcastCamera->GetCineCameraComponent()->GetComponentTransform();
		const FVector Lowest = Camera.TransformVectorNoScale(FVector(1.0, 0.0, -TanV).GetSafeNormal());
		const double Nearest = Lowest.Z < -0.02 ? Camera.GetLocation().Z / -Lowest.Z : 0.0;
		S.bFromFar = Nearest > (S.bFromFar ? 2200.0 : 2600.0);		// cm, two limits so that a camera in between does not switch to and fro
	}
	const bool bFine = Setting != 0;
	const float Length = bFine ? ContactCm : 0.06f;
	const float Steps = bFine && S.bFromFar ? StepsFar : StepsNear;
	if (Sun->ContactShadowLength != Length || bool(Sun->ContactShadowLengthInWS) != bFine || Sun->CascadeDistributionExponent != Steps)
	{
		Sun->ContactShadowLength = Length;
		Sun->ContactShadowLengthInWS = bFine;
		Sun->CascadeDistributionExponent = Steps;
		Sun->MarkRenderStateDirty();
	}
}

void AFM27LiveBridgeActor::UpdateStoredSunShadow(bool bWanted)
{
	FFM27SunShadow& S = *SunShadow;
	UDirectionalLightComponent* Sun = Cast<UDirectionalLightComponent>(KeyLightActor->GetLightComponent());
	// Lamps with shadow maps need the stadium in them. That is so under low roofs only.
	bWanted = bWanted && IsValid(CustomStadiumActor) && Sun->CastShadows && Sun->Intensity > 0.0f && !FloodLightActors.ContainsByPredicate([](const ASpotLight* Lamp)
	{
		const ULightComponent* Light = IsValid(Lamp) ? Lamp->GetLightComponent() : nullptr;
		return Light && Light->CastShadows && !Light->bCastShadowsFromCinematicObjectsOnly && Light->Intensity > 0.0f;
	});
	const FVector ToGround = Sun->GetDirection();
	if (bWanted && S.Mid.IsValid() && Sun->LightFunctionMaterial == S.Mid.Get() && S.Stadium == CustomStadiumActor && FVector::DotProduct(ToGround, S.ToGround) > 0.999999)
	{
		return;
	}
	if (S.Mid.IsValid() || !S.Parts.IsEmpty())
	{
		Drop(S, Sun);
	}
	if (!bWanted || S.bMissing)
	{
		return;
	}

	static const TCHAR* const Names[] = { TEXT("M_SunShadowAreas"), TEXT("M_SunShadowPitch"), TEXT("M_SunShadow") };
	bool bReady = true;
	for (int32 i = 0; i < UE_ARRAY_COUNT(Names); ++i)
	{
		const bool bNew = !S.Bases[i].IsValid();
		if (bNew)
		{
			S.Bases[i].Reset(LoadObject<UMaterialInterface>(nullptr, *FString::Printf(TEXT("/FM27LiveBridge/%s.%s"), Names[i], Names[i]), nullptr, LOAD_Quiet | LOAD_NoWarn));
		}
		if (!S.Bases[i].IsValid())
		{
			UE_LOG(LogFM27LiveBridge, Warning, TEXT("[SunShadow] %s is missing (build_sun_shadow.py makes it), roof and stands keep their hard shadow"), Names[i]);
			S.bMissing = true;
			return;
		}
		if (!S.Bases[i]->IsComplete())		// until then Unreal would draw a stand-in, and the stadium would throw no shadow at all
		{
			bReady = false;
			if (bNew)
			{
				S.Bases[i]->CacheShaders(EMaterialShaderPrecompileMode::Background);
			}
		}
	}
	if (!bReady)
	{
		return;
	}

	// All of the stadium, also what is hidden from the camera
	TArray<AActor*> Actors = { CustomStadiumActor.Get() };
	CustomStadiumActor->GetAttachedActors(Actors, false, true);
	FBox Bounds(ForceInit);
	TArray<UStaticMeshComponent*> Parts;
	for (const AActor* Actor : Actors)
	{
		TArray<UStaticMeshComponent*> Here;
		Actor->GetComponents<UStaticMeshComponent>(Here);
		for (UStaticMeshComponent* Part : Here)
		{
			if (Part->CastShadow && (Part->IsVisible() || HiddenNearSideStadiumComps.Contains(Part)) && Part->GetStaticMesh() && !KeepsLiveShadow(Part->Bounds.GetBox()))
			{
				Parts.Add(Part);
				Bounds += Part->Bounds.GetBox();
			}
		}
	}
	if (Parts.IsEmpty())
	{
		return;
	}
	const double Started = FPlatformTime::Seconds();
	const TSet<TWeakObjectPtr<UStaticMeshComponent>> HiddenFromCamera = HiddenNearSideStadiumComps;
	float Cutaway = 0.0f;
	if (UMaterialParameterCollectionInstance* Mpc = StadiumMpcAsset ? GetWorld()->GetParameterCollectionInstance(StadiumMpcAsset) : nullptr)
	{
		Mpc->GetScalarParameterValue(TEXT("RoofCutawayEnabled"), Cutaway);
	}
	RestoreHiddenNearSideStadiumComps();
	UpdateStadiumRoofCutawayMpc(false);
	const FRotator Look = ToGround.Rotation();
	const FRotationMatrix Axes(Look);
	const FVector Right = Axes.GetScaledAxis(EAxis::Y);
	const FVector Up = Axes.GetScaledAxis(EAxis::Z);
	auto Half = [](const FBox& Box, const FVector& Axis)
	{
		const FVector Extent = Box.GetExtent();
		return FMath::Abs(Axis.X) * Extent.X + FMath::Abs(Axis.Y) * Extent.Y + FMath::Abs(Axis.Z) * Extent.Z;
	};
	// One picture of the depths has to hold what is looked at. Some models bring half a town along: whatever of it throws a shadow on this place lies on
	// the same ray of the sun and so in the same spot of the picture, it only has to be in front of where the picture is taken.
	FVector From;
	double Size = 0.0;
	auto TakePicture = [&](const FBox& Seen)
	{
		Size = FMath::Max(2.0 * Half(Seen, Right), 2.0 * Half(Seen, Up)) + 400.0;
		From = Seen.GetCenter() - ToGround * (FVector::DotProduct(Seen.GetCenter() - Bounds.GetCenter(), ToGround) + Half(Bounds, ToGround) + 500.0);
		USceneCaptureComponent2D* Capture = NewObject<USceneCaptureComponent2D>(this, NAME_None, RF_Transient);
		Capture->bCaptureEveryFrame = false;
		Capture->bCaptureOnMovement = false;
		Capture->bAlwaysPersistRenderingState = false;
		Capture->ProjectionType = ECameraProjectionMode::Orthographic;
		Capture->OrthoWidth = Size;
		Capture->bAutoCalculateOrthoPlanes = false;
		Capture->CaptureSource = ESceneCaptureSource::SCS_SceneDepth;
		Capture->PrimitiveRenderMode = ESceneCapturePrimitiveRenderMode::PRM_UseShowOnlyList;
		for (UStaticMeshComponent* Part : Parts)
		{
			Capture->ShowOnlyComponents.Add(Part);
		}
		Capture->TextureTarget = S.Depth.Get();
		Capture->RegisterComponentWithWorld(GetWorld());
		Capture->SetWorldLocationAndRotation(From, Look);
		GetWorld()->SendAllEndOfFrameUpdates();
		Capture->CaptureScene();
		Capture->DestroyComponent();
	};
	auto Make = [&](int32 Base)
	{
		UMaterialInstanceDynamic* Mid = UMaterialInstanceDynamic::Create(S.Bases[Base].Get(), this);
		Mid->SetTextureParameterValue(TEXT("ShadowDepth"), S.Depth.Get());
		Mid->SetVectorParameterValue(TEXT("Origin"), FLinearColor(From));
		Mid->SetVectorParameterValue(TEXT("AxisX"), FLinearColor(Right));
		Mid->SetVectorParameterValue(TEXT("AxisY"), FLinearColor(Up));
		Mid->SetVectorParameterValue(TEXT("ToGround"), FLinearColor(ToGround));
		Mid->SetVectorParameterValue(TEXT("PitchSize"), FLinearColor(PitchSize.X, PitchSize.Y, 0.0f));
		Mid->SetVectorParameterValue(TEXT("Inside"), FLinearColor(Inside.X, Inside.Y, 0.0f));
		Mid->SetScalarParameterValue(TEXT("SizeCm"), Size);
		if (Base > 0)
		{
			Mid->SetTextureParameterValue(TEXT("ShadowAreas"), S.Areas.Get());
		}
		return Mid;
	};
	S.Depth.Reset(Picture(this, RTF_R32f, 4096, 4096));
	S.Areas.Reset(Picture(this, RTF_RG32f, 512, 512));
	S.Pitch.Reset(Picture(this, RTF_R8, 4096, 2776));
	// First the pitch alone, about 3 cm a point, for clean shadows of thin bars. Then the whole bowl into the same picture, which stays for the stands.
	TakePicture(FBox(FVector(-0.5 * PitchSize.X, -0.5 * PitchSize.Y, -20.0), FVector(0.5 * PitchSize.X, 0.5 * PitchSize.Y, 20.0)));
	UKismetRenderingLibrary::DrawMaterialToRenderTarget(GetWorld(), S.Areas.Get(), Make(0));
	UKismetRenderingLibrary::DrawMaterialToRenderTarget(GetWorld(), S.Pitch.Get(), Make(1));
	const double PitchPoint = Size / 4096.0;
	const FBox Bowl = Bounds.Overlap(FBox(FVector(-14000.0, -12000.0, -1000.0), FVector(14000.0, 12000.0, 7000.0)));
	TakePicture(Bowl.IsValid ? Bowl : Bounds);
	UKismetRenderingLibrary::DrawMaterialToRenderTarget(GetWorld(), S.Areas.Get(), Make(0));
	S.Mid.Reset(Make(2));
	S.Mid->SetTextureParameterValue(TEXT("PitchShade"), S.Pitch.Get());
	Sun->SetLightFunctionMaterial(S.Mid.Get());
	Sun->SetLightFunctionFadeDistance(1.0e6f);
	for (UStaticMeshComponent* Part : Parts)
	{
		Part->SetCastShadow(false);
		S.Parts.Add(Part);
	}
	S.Stadium = CustomStadiumActor;
	S.ToGround = ToGround;
	SetMapSize(S, true);

	// The camera has already chosen what it does not want to see in this frame
	for (const TWeakObjectPtr<UStaticMeshComponent>& Part : HiddenFromCamera)
	{
		if (Part.IsValid())
		{
			Part->SetHiddenInGame(true, false);
			Part->bCastHiddenShadow = true;
			Part->MarkRenderStateDirty();
		}
	}
	HiddenNearSideStadiumComps = HiddenFromCamera;
	UpdateStadiumRoofCutawayMpc(Cutaway > 0.5f);
	UE_LOG(LogFM27LiveBridge, Log, TEXT("[SunShadow] %d parts of '%s', %.1f cm a point on the pitch, %.1f on the stands, %.0f ms on the processor"), Parts.Num(), *ActiveStadiumLabel, PitchPoint, Size / 4096.0,
		(FPlatformTime::Seconds() - Started) * 1000.0);
}
