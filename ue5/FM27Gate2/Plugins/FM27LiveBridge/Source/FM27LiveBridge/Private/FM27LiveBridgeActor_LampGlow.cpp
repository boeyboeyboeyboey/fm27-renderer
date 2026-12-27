// The floodlights of the ground as one sees them: a white point with a soft glow on every lamp of the model, as long as they are on. Our spot
// lights light the pitch from places of their own, the lamps in the model stayed dark. Where they hang is in lamps.json beside the ground's
// model (stadium_lamps.py). Without that file nothing is drawn.
#include "FM27LiveBridgeActor.h"

#include "Components/InstancedStaticMeshComponent.h"
#include "Components/StaticMeshComponent.h"
#include "Dom/JsonObject.h"
#include "Engine/StaticMesh.h"
#include "HAL/IConsoleManager.h"
#include "Materials/MaterialInstanceDynamic.h"
#include "Misc/FileHelper.h"
#include "Misc/Paths.h"
#include "Serialization/JsonReader.h"
#include "Serialization/JsonSerializer.h"
#include "UObject/StrongObjectPtr.h"

#include "FM27LiveBridgeActorInternal.h"

static TAutoConsoleVariable<float> CVarFM27LampGlow(
	TEXT("r.FM27.LampGlow"), 1.0f,
	TEXT("The floodlights of the ground shine: 1 = as on TV, lower = less glow, 0 = dark lamps, as before 27 Dec 2026. Can be changed during a match."));

static TAutoConsoleVariable<float> CVarFM27RoofNight(
	TEXT("r.FM27.RoofNight"), 0.85f,
	TEXT("How much darker the underside of the roof is under floodlights: 0.85 = nearly black, as in match photos, 0 = light grey, as before 27 Dec 2026. Can be changed during a match."));

static TAutoConsoleVariable<int32> CVarFM27MattWalls(
	TEXT("r.FM27.MattWalls"), 1,
	TEXT("No white dots where floodlights shine on walls and low roofs: 1 = on, 0 = as before 27 Dec 2026. For tests: 2 = only walls without a real roughness picture become matt, 3 = only fewer bumps on glossy parts. Can be changed during a match."));

using namespace FM27BridgeInternal;

/** Kept outside the actor, whose size is limited */
struct FFM27LampGlow
{
	TStrongObjectPtr<UInstancedStaticMeshComponent> Cards;
	TStrongObjectPtr<UMaterialInstanceDynamic> Mid;
	TArray<FVector4> Lamps;				// x, y, z and size in cm
	FString Ground;
	uint32 HiddenParts = 0;				// which parts of the near stand were hidden when the lamps were last checked, 0 = none
	TWeakObjectPtr<AActor> RoofOf;		// the ground whose roof was set, and to what: the same ground loaded again is a new actor
	float RoofShown = 0.0f;
	float RoofSides = 1.0e6f;			// from this height up walls and steel get darker too
	TWeakObjectPtr<AActor> WallsOf;		// the same for the shine of the walls
	int32 WallsShown = 0;
};

namespace FM27Bridge_LampGlow
{
	constexpr int32 NumData = 7;		// where the lamp is, how wide, where it points: all in the numbers of the card, which turns by itself
	constexpr int32 MostLamps = 2000;

	/** x, y, z and size in cm, 4 numbers per lamp */
	bool ReadLamps(const FString& Path, TArray<FVector4>& Out)
	{
		FString Text;
		TSharedPtr<FJsonObject> Root;
		const TArray<TSharedPtr<FJsonValue>>* List = nullptr;
		if (!FPaths::FileExists(Path) || !FFileHelper::LoadFileToString(Text, *Path) || !FJsonSerializer::Deserialize(TJsonReaderFactory<>::Create(Text), Root)
			|| !Root.IsValid() || !Root->TryGetArrayField(TEXT("lamps"), List))
		{
			return false;
		}
		for (const TSharedPtr<FJsonValue>& One : *List)
		{
			const TArray<TSharedPtr<FJsonValue>>* N = nullptr;
			if (One.IsValid() && One->TryGetArray(N) && N->Num() >= 4 && Out.Num() < MostLamps)
			{
				Out.Emplace((*N)[0]->AsNumber(), (*N)[1]->AsNumber(), (*N)[2]->AsNumber(), FMath::Clamp((*N)[3]->AsNumber(), 15.0, 300.0));
			}
		}
		return Out.Num() > 0;
	}

	/** Only the materials of build_stadium_snow.py know the name */
	void DarkenRoof(FFM27LampGlow& G, AActor* Stadium, float Wanted)
	{
		if (G.RoofOf != Stadium)
		{
			G.RoofOf = Stadium;
			G.RoofShown = 0.0f;
		}
		if (!IsValid(Stadium) || FMath::IsNearlyEqual(Wanted, G.RoofShown, 0.002f))
		{
			return;
		}
		G.RoofShown = Wanted;
		Stadium->ForEachComponent<UStaticMeshComponent>(false, [Wanted, Sides = G.RoofSides](UStaticMeshComponent* Part)
		{
			for (int32 i = 0; i < Part->GetNumMaterials(); ++i)
			{
				UMaterialInstanceDynamic* Mid = Cast<UMaterialInstanceDynamic>(Part->GetMaterial(i));
				float Now = 0.0f;
				if (Mid && Mid->GetScalarParameterValue(TEXT("RoofNight"), Now))
				{
					Mid->SetScalarParameterValue(TEXT("RoofNight"), Wanted);
					Mid->SetScalarParameterValue(TEXT("RoofSides"), Sides);
				}
			}
		});
	}

	/** Takes the dots out of the lamps' mirror image, see calm_walls in build_stadium_snow.py */
	void CalmWalls(FFM27LampGlow& G, AActor* Stadium, int32 Wanted)
	{
		if (G.WallsOf != Stadium)
		{
			G.WallsOf = Stadium;
			G.WallsShown = 0;		// what a new material starts with
		}
		if (!IsValid(Stadium) || Wanted == G.WallsShown)
		{
			return;
		}
		G.WallsShown = Wanted;
		Stadium->ForEachComponent<UStaticMeshComponent>(false, [Wanted](UStaticMeshComponent* Part)
		{
			for (int32 i = 0; i < Part->GetNumMaterials(); ++i)
			{
				UMaterialInstanceDynamic* Mid = Cast<UMaterialInstanceDynamic>(Part->GetMaterial(i));
				float Now = 0.0f;
				if (Mid && Mid->GetScalarParameterValue(TEXT("WallsFlat"), Now))
				{
					Mid->SetScalarParameterValue(TEXT("WallsFlat"), Wanted == 1 || Wanted == 2 ? 1.0f : 0.0f);
					Mid->SetScalarParameterValue(TEXT("WallsCalm"), Wanted == 1 || Wanted == 3 ? 1.0f : 0.0f);
				}
			}
		});
	}
}
using namespace FM27Bridge_LampGlow;

void AFM27LiveBridgeActor::ForgetLampGlow()
{
	if (LampGlow->Cards.IsValid())
	{
		LampGlow->Cards->DestroyComponent();
	}
	LampGlow->Cards.Reset();
	LampGlow->Mid.Reset();
	LampGlow->HiddenParts = 0;
}

void AFM27LiveBridgeActor::UpdateLampGlow()
{
	if (!LampGlow.IsValid())
	{
		LampGlow = MakeShared<FFM27LampGlow>();
	}
	FFM27LampGlow& G = *LampGlow;
	const FString Ground = IsValid(CustomStadiumActor) ? ActiveStadiumDir : FString();
	if (G.Ground != Ground)
	{
		ForgetLampGlow();
		G.Ground = Ground;
		G.Lamps.Reset();
		G.RoofSides = 1.0e6f;
		G.RoofShown = 0.0f;
		if (!Ground.IsEmpty() && ReadLamps(FPaths::Combine(Ground, TEXT("lamps.json")), G.Lamps))
		{
			// From 6 m below the lowest lamps, never lower than 16 m, where the stands are
			TArray<double> Heights;
			for (const FVector4& L : G.Lamps)
			{
				Heights.Add(L.Z);
			}
			Heights.Sort();
			G.RoofSides = FMath::Max(static_cast<float>(Heights[Heights.Num() / 10]) - 600.0f, 1600.0f);
		}
		UE_CLOG(!Ground.IsEmpty(), LogFM27LiveBridge, Log, TEXT("[Lamps] %d lamps at '%s'%s"), G.Lamps.Num(), *ActiveStadiumLabel,
			G.Lamps.Num() > 0 ? TEXT("") : TEXT(" (stadium_lamps.py looks for them)"));
	}
	// A hall has house lights that reach its roof, and at dusk the sky still does
	const float RoofNight = FMath::Clamp(CVarFM27RoofNight.GetValueOnGameThread(), 0.0f, 1.0f);
	DarkenRoof(G, CustomStadiumActor, bStadiumIndoorLighting || EffectiveLightingMode == 1 ? 0.0f : EffectiveLightingMode == 2 ? 0.6f * RoofNight : RoofNight);
	CalmWalls(G, CustomStadiumActor, FMath::Clamp(CVarFM27MattWalls.GetValueOnGameThread(), 0, 3));

	const float Wanted = FMath::Clamp(CVarFM27LampGlow.GetValueOnGameThread(), 0.0f, 2.0f);
	const bool bOn = EffectiveLightingMode != 1 || EffectiveWeatherMode != 1 || bStadiumIndoorLighting;		// off on a clear day in the open only
	if (Wanted <= 0.0f || !bOn || G.Lamps.Num() == 0)
	{
		if (G.Cards.IsValid())
		{
			ForgetLampGlow();
		}
		return;
	}
	if (!G.Cards.IsValid())
	{
		UStaticMesh* Plane = LoadObject<UStaticMesh>(nullptr, TEXT("/Engine/BasicShapes/Plane.Plane"));
		UMaterialInterface* Material = LoadObject<UMaterialInterface>(nullptr, TEXT("/FM27LiveBridge/M_LampGlow.M_LampGlow"), nullptr, LOAD_Quiet | LOAD_NoWarn);
		if (!Plane || !Material)
		{
			UE_LOG(LogFM27LiveBridge, Warning, TEXT("[Lamps] M_LampGlow is missing (build_lamp_glow.py makes it), the lamps stay dark"));
			G.Lamps.Reset();		// said once per ground
			return;
		}
		G.Mid.Reset(UMaterialInstanceDynamic::Create(Material, this));
		UInstancedStaticMeshComponent* New = NewObject<UInstancedStaticMeshComponent>(this, NAME_None, RF_Transient);
		New->SetMobility(EComponentMobility::Movable);
		New->SetStaticMesh(Plane);
		New->SetMaterial(0, G.Mid.Get());
		New->SetNumCustomDataFloats(NumData);
		New->SetCollisionEnabled(ECollisionEnabled::NoCollision);
		New->SetCastShadow(false);
		New->bReceivesDecals = false;
		New->bVisibleInRayTracing = false;
		New->bAffectDynamicIndirectLighting = false;
		New->SetupAttachment(GetRootComponent());
		New->SetAbsolute(true, true, true);
		New->RegisterComponent();
		New->SetWorldTransform(FTransform::Identity);
		// The material puts the corners where they belong. The place of the card itself only tells Unreal when it can be left out: as wide as
		// the glow and tilted, so that it has a height too.
		const FQuat Tilted = FQuat::FindBetweenNormals(FVector::UpVector, FVector(1.0, 1.0, 1.0).GetSafeNormal());
		TArray<FTransform> Where;
		Where.Reserve(G.Lamps.Num());
		for (const FVector4& L : G.Lamps)
		{
			Where.Emplace(Tilted, FVector(L.X, L.Y, L.Z), FVector(FMath::Max(L.W * 0.12, 8.0)));		// the plane is 1 m wide
		}
		New->AddInstances(Where, false, true);
		FRandomStream Rng(G.Lamps.Num());
		for (int32 i = 0; i < G.Lamps.Num(); ++i)
		{
			// Every lamp lights a spot of its own on the pitch, more often beyond the middle. So a few of them look right at a camera.
			const FVector At(G.Lamps[i].X, G.Lamps[i].Y, G.Lamps[i].Z);
			const double SpotX = Rng.FRandRange(-2600.0f, 2600.0f), SpotY = Rng.FRandRange(-1500.0f, 3400.0f);
			const FVector Aim = (FVector(FMath::Clamp(At.X, -5250.0, 5250.0) * 0.5 + SpotX, -FMath::Sign(At.Y) * SpotY, 0.0) - At).GetSafeNormal();
			const float Own[NumData] = { static_cast<float>(At.X), static_cast<float>(At.Y), static_cast<float>(At.Z), static_cast<float>(G.Lamps[i].W),
				static_cast<float>(Aim.X), static_cast<float>(Aim.Y), static_cast<float>(Aim.Z) };
			New->SetCustomData(i, MakeArrayView(Own, NumData), i == G.Lamps.Num() - 1);
		}
		G.Cards.Reset(New);
	}
	// Parts of the near stand that are hidden for a camera take their lamps with them
	uint32 Hidden = 0;
	for (const TWeakObjectPtr<UStaticMeshComponent>& Part : HiddenNearSideStadiumComps)
	{
		Hidden += GetTypeHash(Part) | 1u;		// a sum, the order in the set does not count
	}
	if (Hidden != G.HiddenParts)
	{
		G.HiddenParts = Hidden;
		for (int32 i = 0; i < G.Lamps.Num(); ++i)
		{
			const FVector At(G.Lamps[i].X, G.Lamps[i].Y, G.Lamps[i].Z);
			bool bGone = false;
			for (const TWeakObjectPtr<UStaticMeshComponent>& Part : HiddenNearSideStadiumComps)
			{
				bGone = bGone || (Part.IsValid() && Part->Bounds.GetBox().ExpandBy(20.0).IsInsideOrOn(At));
			}
			G.Cards->SetCustomDataValue(i, 3, bGone ? 0.0f : static_cast<float>(G.Lamps[i].W), i == G.Lamps.Num() - 1);
		}
	}
	const float Wet = FMath::Clamp(FMath::Max(LastRainIntensity, LastSnowIntensity), 0.0f, 1.0f);
	const bool bDay = EffectiveLightingMode == 1 && !bStadiumIndoorLighting;
	G.Mid->SetScalarParameterValue(TEXT("Brightness"), FMath::Pow(2.0f, -LastAutoExposureBias));
	G.Mid->SetScalarParameterValue(TEXT("Glow"), Wanted * (bDay ? 0.5f : 1.0f));
	G.Mid->SetScalarParameterValue(TEXT("Wet"), Wet);
	// Where the roof is cut away for a camera its lamps are gone too (StadiumCamCutawayMask in build_gate3_live_scene.py)
	G.Mid->SetVectorParameterValue(TEXT("RoofCut"), bStadiumCutawayActive
		? FLinearColor(RoofCutawayYCm, RoofCutawayMinZCm, RoofHighCutawayYCm, RoofHighCutawayMinZCm) : FLinearColor(-1.0e6f, 0.0f, -1.0e6f, 0.0f));
}
