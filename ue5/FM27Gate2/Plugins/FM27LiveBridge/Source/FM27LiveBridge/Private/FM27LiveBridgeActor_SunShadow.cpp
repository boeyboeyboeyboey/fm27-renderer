#include "FM27LiveBridgeActor.h"
#include "FM27LiveBridgeModule.h"

#include "Components/DirectionalLightComponent.h"
#include "Components/SceneCaptureComponent2D.h"
#include "Components/StaticMeshComponent.h"
#include "Engine/DirectionalLight.h"
#include "Engine/SpotLight.h"
#include "Components/SpotLightComponent.h"
#include "Engine/TextureRenderTarget2D.h"
#include "Engine/World.h"
#include "Kismet/KismetRenderingLibrary.h"
#include "Materials/MaterialInstanceDynamic.h"

static TAutoConsoleVariable<int32> CVarFM27StoredSunShadow(
	TEXT("r.FM27.StoredSunShadow"),
	1,
	TEXT("1 = the stadium's shadow under the sun is worked out once per stadium and light, only players, ball and goals are drawn into the shadow maps, 0 = everything is drawn into them in every frame."),
	ECVF_Default);

/** The sun stands still during a match and so does the stadium. Its depths are drawn once as seen from the sun, and M_SunShadow, the
 *  light function of the sun, looks up what lies in front of a place. */
void AFM27LiveBridgeActor::UpdateSunShadow()
{
	UWorld* World = GetWorld();
	UDirectionalLightComponent* Sun = IsValid(KeyLightActor) ? Cast<UDirectionalLightComponent>(KeyLightActor->GetLightComponent()) : nullptr;
	if (!World || !Sun || World->WorldType != EWorldType::Game)
	{
		return;
	}
	// Lamps with shadows need the stadium in their shadow maps. That is so under low roofs only, elsewhere there are none while the sun has shadows.
	const bool bLampShadows = FloodLightActors.ContainsByPredicate([](const ASpotLight* Lamp) { return IsValid(Lamp) && Lamp->GetLightComponent()->CastShadows && Lamp->GetLightComponent()->Intensity > 0.0f; });
	const bool bWanted = CVarFM27StoredSunShadow.GetValueOnGameThread() != 0 && !StoredLightKind.IsEmpty() && IsValid(CustomStadiumActor) && Sun->CastShadows && Sun->Intensity > 0.0f && !bLampShadows;
	AActor* Stadium = bWanted ? CustomStadiumActor.Get() : nullptr;
	const FVector ToGround = Sun->GetDirection();
	if (Stadium == SunShadowStadium.Get() && (!Stadium || FVector::DotProduct(ToGround, SunShadowDirection) > 0.999999))
	{
		return;
	}
	for (const TWeakObjectPtr<UStaticMeshComponent>& Part : SunShadowParts)
	{
		if (Part.IsValid())
		{
			Part->SetCastShadow(true);
		}
	}
	SunShadowParts.Reset();
	SunShadowStadium = Stadium;
	SunShadowDirection = ToGround;
	if (!Stadium)
	{
		Sun->SetLightFunctionMaterial(nullptr);
		SunShadowDepth = nullptr;
		SunShadowAreas = nullptr;
		return;
	}
	UMaterialInterface* Base = LoadObject<UMaterialInterface>(nullptr, TEXT("/FM27LiveBridge/M_SunShadow.M_SunShadow"));
	UMaterialInterface* AreasBase = LoadObject<UMaterialInterface>(nullptr, TEXT("/FM27LiveBridge/M_SunShadowAreas.M_SunShadowAreas"));
	if (!Base || !AreasBase)
	{
		UE_LOG(LogFM27LiveBridge, Warning, TEXT("Sun shadow: M_SunShadow is missing (build_sun_shadow.py makes it)"));
		return;
	}

	// All of the stadium, also what is hidden for the camera.
	RestoreHiddenNearSideStadiumComps();
	UpdateStadiumRoofCutawayMpc(false);
	TArray<AActor*> Actors = { Stadium };
	Stadium->GetAttachedActors(Actors, false, true);
	FBox Bounds(ForceInit);
	TArray<UStaticMeshComponent*> Parts;
	for (AActor* Actor : Actors)
	{
		TArray<UStaticMeshComponent*> Here;
		Actor->GetComponents<UStaticMeshComponent>(Here);
		for (UStaticMeshComponent* Part : Here)
		{
			if (Part->CastShadow && Part->IsVisible() && Part->GetStaticMesh())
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
	const FRotator Look = ToGround.Rotation();
	const FRotationMatrix Axes(Look);
	const FVector Right = Axes.GetScaledAxis(EAxis::Y), Up = Axes.GetScaledAxis(EAxis::Z), Extent = Bounds.GetExtent();
	auto Half = [&Extent](const FVector& Axis) { return FMath::Abs(Axis.X) * Extent.X + FMath::Abs(Axis.Y) * Extent.Y + FMath::Abs(Axis.Z) * Extent.Z; };
	const double Size = FMath::Clamp(2.0 * FMath::Max(Half(Right), Half(Up)), 10000.0, 32000.0);
	const FVector From = Bounds.GetCenter() - ToGround * (Half(ToGround) + 500.0);

	SunShadowDepth = NewObject<UTextureRenderTarget2D>(this, NAME_None, RF_Transient);
	SunShadowDepth->RenderTargetFormat = RTF_R32f;
	SunShadowDepth->ClearColor = FLinearColor(1.0e6f, 0.0f, 0.0f, 0.0f);
	SunShadowDepth->InitAutoFormat(4096, 4096);
	SunShadowDepth->UpdateResourceImmediate(true);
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
	Capture->TextureTarget = SunShadowDepth;
	Capture->RegisterComponentWithWorld(World);
	Capture->SetWorldLocationAndRotation(From, Look);
	World->SendAllEndOfFrameUpdates();
	Capture->CaptureScene();
	Capture->DestroyComponent();

	auto Make = [&](UMaterialInterface* Material)
	{
		UMaterialInstanceDynamic* Mid = UMaterialInstanceDynamic::Create(Material, this);
		Mid->SetTextureParameterValue(TEXT("ShadowDepth"), SunShadowDepth);
		Mid->SetVectorParameterValue(TEXT("Origin"), FLinearColor(From));
		Mid->SetVectorParameterValue(TEXT("AxisX"), FLinearColor(Right));
		Mid->SetVectorParameterValue(TEXT("AxisY"), FLinearColor(Up));
		Mid->SetVectorParameterValue(TEXT("ToGround"), FLinearColor(ToGround));
		Mid->SetScalarParameterValue(TEXT("SizeCm"), Size);
		return Mid;
	};
	SunShadowAreas = NewObject<UTextureRenderTarget2D>(this, NAME_None, RF_Transient);
	SunShadowAreas->RenderTargetFormat = RTF_RG32f;
	SunShadowAreas->InitAutoFormat(512, 512);
	SunShadowAreas->UpdateResourceImmediate(true);
	UKismetRenderingLibrary::DrawMaterialToRenderTarget(World, SunShadowAreas, Make(AreasBase));
	SunShadowMid = Make(Base);
	SunShadowMid->SetTextureParameterValue(TEXT("ShadowAreas"), SunShadowAreas);
	Sun->SetLightFunctionMaterial(SunShadowMid);
	Sun->SetLightFunctionFadeDistance(1.0e6f);
	for (UStaticMeshComponent* Part : Parts)
	{
		Part->SetCastShadow(false);
		SunShadowParts.Add(Part);
	}
	UE_LOG(LogFM27LiveBridge, Log, TEXT("Sun shadow: %d parts of '%s', %.0f m wide, %.1f cm per point"), Parts.Num(), *ActiveStadiumLabel, Size * 0.01, Size / 4096.0);
}
