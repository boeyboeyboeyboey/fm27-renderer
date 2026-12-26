// Water, earth, grass and rubber crumbs thrown up by ball and boots. One hit is one to three cards that stand on the grass and face the camera.
// The material draws the drops or clods on them, each on its own flight, so a hit costs a few cards and still shows hundreds of drops.
#include "FM27LiveBridgeActor.h"

#include "CineCameraActor.h"
#include "CineCameraComponent.h"
#include "Components/InstancedStaticMeshComponent.h"
#include "Engine/StaticMesh.h"
#include "HAL/IConsoleManager.h"
#include "Materials/MaterialInterface.h"
#include "UObject/StrongObjectPtr.h"

#include "FM27LiveBridgeActorInternal.h"

static TAutoConsoleVariable<int32> CVarFM27WaterDrops(
	TEXT("r.FM27.WaterDrops"), 1,
	TEXT("Water thrown up by ball and boots: 1 = single drops that fly out and fall back, 0 = the soft white puffs of before."));

static TAutoConsoleVariable<int32> CVarFM27TurfBits(
	TEXT("r.FM27.TurfBits"), 1,
	TEXT("Earth, grass and rubber crumbs thrown up by boots, slides and the ball: 1 = clods, blades and crumbs that fall back, 0 = the specks and soft puffs of before."));

static bool bSprayMaterialMissing = false;
static bool bBitsMaterialMissing = false;

static bool AreWaterDropsOn()
{
	return CVarFM27WaterDrops.GetValueOnGameThread() != 0 && !bSprayMaterialMissing;
}

/** What the material and the code have to agree on: build_water_spray.py and build_turf_bits.py */
struct FFM27SprayKind
{
	const TCHAR* Material;
	double Wide, High;		// cm of a card at power 1
	float LastsSec;
};

/** Kept outside the actor, whose size is limited */
struct FFM27Spray
{
	struct FHit
	{
		FVector At;
		FVector Way;		// where the water goes, longer = more to one side
		float Sec, Seed, Power, Amount, Side, Length;	// Length: cm of the way on which it was thrown up, 0 = one place
		float What;			// only for earth: 0 pieces of a good pitch, 1 clods of a muddy one, 2 rubber crumbs, 3 a step on a good pitch, 4 snow
	};
	FFM27SprayKind Kind;
	TStrongObjectPtr<UInstancedStaticMeshComponent> Cards;
	TArray<FHit> Hits;
	TArray<FTransform> Where;
	FRandomStream Rng{ 20261227 };
	float TrailSec = 0.0f;
	float WarmSec = 2.0f;		// drawn without a hit, all cards of size 0, until Unreal has the material ready
	bool bVisible = true;

	/** Power sets how fast the drops fly (their height grows with its square), Amount how many there are */
	void Add(const FVector& AtCm, const FVector& Way, float Power, float Amount, float Length, int32 NumCards, int32 MostCards, float What = 0.0f)
	{
		if (Hits.Num() + NumCards > MostCards)
		{
			Hits.RemoveAt(0, Hits.Num() + NumCards - MostCards, EAllowShrinking::No);
		}
		for (int32 i = 0; i < NumCards; ++i)
		{
			FHit& H = Hits.AddDefaulted_GetRef();
			H.At = FVector(AtCm.X, AtCm.Y, 0.5);
			H.Way = Way;
			H.Sec = 0.0f;
			H.Seed = Rng.FRand();
			H.Power = Power * Rng.FRandRange(0.88f, 1.10f);
			H.Amount = Amount;
			H.Length = Length;
			H.What = What;
			H.Side = (i - 0.5f * (NumCards - 1)) * 9.0f;	// one behind the other
		}
	}
};

namespace FM27Bridge_Spray
{
	constexpr int32 MostCards = 128;
	constexpr int32 NumData = 7;		// seed, seconds since the hit, how far it leans across the card, power, amount, length across the card, what
	const FFM27SprayKind WaterKind{ TEXT("/FM27LiveBridge/M_WaterSpray.M_WaterSpray"), 260.0, 75.0, 0.60f };
	const FFM27SprayKind EarthKind{ TEXT("/FM27LiveBridge/M_TurfBits.M_TurfBits"), 340.0, 130.0, 0.95f };

	/** Damp grass gives less than standing water */
	float GetWaterOnGrass(float Wetness)
	{
		return FMath::GetMappedRangeValueClamped(FVector2f(0.55f, 1.0f), FVector2f(0.55f, 1.0f), Wetness);
	}

}
using namespace FM27Bridge_Spray;

/** The same rule for the trail of the ball and for hiding the old blobs. Rubber crumbs take in more water; clay, gravel and sand keep their old look */
bool DoDropsReplaceBlobs(int32 Surface, float Wetness)
{
	return AreWaterDropsOn() && (Surface < 4 || Surface > 7) && Wetness >= (Surface == 2 ? 0.65f : 0.45f);
}

void AFM27LiveBridgeActor::ForgetWaterSpray()
{
	for (const TSharedPtr<FFM27Spray>& One : { Spray, TurfBits })
	{
		if (One.IsValid())
		{
			One->Hits.Reset();
			One->bVisible = false;
			if (One->Cards.IsValid())
			{
				One->Cards->SetVisibility(false);
			}
		}
	}
}

/** The cards, made when they are first needed. Null if the material is missing */
static TSharedPtr<FFM27Spray> MakeSpray(AActor* Owner, const FFM27SprayKind& Kind, bool& bMissing)
{
	if (bMissing)
	{
		return nullptr;
	}
	UStaticMesh* Plane = LoadObject<UStaticMesh>(nullptr, TEXT("/Engine/BasicShapes/Plane.Plane"));
	UMaterialInterface* Material = LoadObject<UMaterialInterface>(nullptr, Kind.Material);
	if (!Plane || !Material)
	{
		UE_LOG(LogFM27LiveBridge, Warning, TEXT("[Spray] %s is missing (build_water_spray.py and build_turf_bits.py make them), it keeps its old look"), Kind.Material);
		bMissing = true;		// looked for once only, the switch counts as off from now on
		return nullptr;
	}
	UInstancedStaticMeshComponent* New = NewObject<UInstancedStaticMeshComponent>(Owner, NAME_None, RF_Transient);
	New->SetMobility(EComponentMobility::Movable);
	New->SetStaticMesh(Plane);
	New->SetMaterial(0, Material);
	New->SetNumCustomDataFloats(NumData);
	New->SetCollisionEnabled(ECollisionEnabled::NoCollision);
	New->SetCastShadow(false);
	New->bReceivesDecals = false;
	New->bVisibleInRayTracing = false;
	New->bAffectDynamicIndirectLighting = false;
	New->SetupAttachment(Owner->GetRootComponent());
	New->SetAbsolute(true, true, true);
	New->RegisterComponent();
	New->SetWorldTransform(FTransform::Identity);
	TArray<FTransform> None;
	None.Init(FTransform(FQuat::Identity, FVector::ZeroVector, FVector::ZeroVector), MostCards);
	New->AddInstances(None, false, true);
	TSharedPtr<FFM27Spray> Made = MakeShared<FFM27Spray>();
	Made->Kind = Kind;
	Made->Cards.Reset(New);
	return Made;
}

/** False if the puffs of before are wanted. Count and SpeedScale as in EmitReactiveDebrisBurst: up to 6 is a running step, more a slide */
bool AFM27LiveBridgeActor::SplashWater(const FVector& AtCm, const FVector& WayCm, int32 Count, float SpeedScale, bool bFromBall)
{
	if (!AreWaterDropsOn())
	{
		return false;
	}
	if (!Spray.IsValid() && !(Spray = MakeSpray(this, WaterKind, bSprayMaterialMissing)).IsValid())
	{
		return false;
	}
	float Power = 0.88f, Amount = 1.0f, Along = -0.6f, Length = 0.0f;		// a runner's step kicks a little water back
	int32 NumCards = 1;
	if (bFromBall)
	{
		const float Hard = FMath::Clamp((SpeedScale - 0.55f) / 0.80f, 0.0f, 1.0f);
		Power = FMath::Lerp(1.05f, 1.40f, Hard);
		Amount = FMath::Lerp(1.4f, 1.8f, Hard);
		Along = 0.6f;
		NumCards = 3;
	}
	else if (Count > 6)		// a slide throws up water every 0.14 s
	{
		Power = FMath::Clamp(1.05f * SpeedScale, 0.95f, 1.55f);		// up to the knee, single drops up to the hip
		Amount = 2.4f;
		Along = 0.9f;
		Length = 53.0f * SpeedScale;
		NumCards = 3;
	}
	Spray->Add(AtCm, Along * FVector(WayCm.X, WayCm.Y, 0.0).GetSafeNormal(), Power, Amount * GetWaterOnGrass(LastEffectiveWetness), Length, NumCards, MostCards);
	return true;
}

/** Lets them fly on and puts the cards in front of the camera */
static void StepSpray(FFM27Spray& S, const FVector& Eye, float DeltaTime)
{
	const float Dt = FMath::Clamp(DeltaTime, 0.0f, 0.05f);
	for (int32 i = S.Hits.Num() - 1; i >= 0; --i)
	{
		S.Hits[i].Sec += Dt;
		if (S.Hits[i].Sec >= S.Kind.LastsSec)
		{
			S.Hits.RemoveAt(i, 1, EAllowShrinking::No);
		}
	}
	S.WarmSec -= Dt;
	const bool bAny = S.Hits.Num() > 0 || S.WarmSec > 0.0f;
	if (bAny != S.bVisible)
	{
		S.bVisible = bAny;
		S.Cards->SetVisibility(bAny);
	}
	if (!bAny)
	{
		return;
	}
	S.Where.Init(FTransform(FQuat::Identity, FVector::ZeroVector, FVector::ZeroVector), MostCards);
	for (int32 i = 0; i < S.Hits.Num(); ++i)
	{
		const FFM27Spray::FHit& H = S.Hits[i];
		const FVector ToEye = (Eye - H.At).GetSafeNormal(UE_SMALL_NUMBER, FVector::ForwardVector);
		// Upright, and leaning back a little when the camera looks down from above. The foot of the card stays on the grass.
		const FVector Up = (FVector::UpVector - 0.6 * ToEye.Z * ToEye).GetSafeNormal();
		const FVector Across = (Up ^ ToEye).GetSafeNormal(UE_SMALL_NUMBER, FVector::RightVector);
		const FVector Face = (Across ^ Up).GetSafeNormal();
		const FVector Middle = H.At + 0.5 * S.Kind.High * H.Power * Up + H.Side * Face;
		const double Length = H.Length * FMath::Abs(H.Way.GetSafeNormal() | Across);
		S.Where[i] = FTransform(FRotationMatrix::MakeFromXY(Up, Across).ToQuat(), Middle, FVector(S.Kind.High * H.Power / 100.0, (S.Kind.Wide * H.Power + Length) / 100.0, 1.0));
		const float Data[NumData] = { H.Seed, H.Sec, static_cast<float>(H.Way | Across), H.Power, H.Amount, static_cast<float>(Length), H.What };
		S.Cards->SetCustomData(i, MakeArrayView(Data, NumData), false);
	}
	S.Cards->BatchUpdateInstancesTransforms(0, S.Where, true, true, true);
}

/** Earth, grass and rubber crumbs. Kind as in EmitReactiveDebrisBurst: 1 grass, 2 wet, 3 artificial. False if the specks of before are wanted.
	A good pitch gives a few blades and crumbs, a bad one clods up to the size of a fist (Grimsby v Wolves, FA Cup 2026). */
bool AFM27LiveBridgeActor::ThrowTurfBits(const FVector& AtCm, const FVector& WayCm, int32 Kind, int32 Count, float SpeedScale, bool bFromBall)
{
	if (CVarFM27TurfBits.GetValueOnGameThread() == 0 || (!TurfBits.IsValid() && !(TurfBits = MakeSpray(this, EarthKind, bBitsMaterialMissing)).IsValid()))
	{
		return false;
	}
	const float Bad = 1.0f - FMath::Clamp(GetEffectivePitchConditionRating() / 200.0f, 0.0f, 1.0f);		// 0.05 without a rating from the game, 0.6 for "Ok"
	const int32 Surface = GetEffectivePitchSurfaceType();
	const bool bSnow = LastSnowCoverage > 0.4f, bRubber = !bSnow && (Kind == 3 || Surface == 2 || Surface == 3);		// 3G and 4G
	const bool bMud = !bSnow && !bRubber && Bad > 0.62f, bSlide = !bFromBall && Count > 6;		// "Poor" and worse
	if (Kind == 2 && (!AreWaterDropsOn() || (!bMud && !bSnow)))
	{
		return true;		// only water, or the puffs of before if they are wanted
	}
	// A step kicks a little back. Rubber stands up behind the boot as a narrow column
	float Power = bRubber ? 0.75f : 0.70f, Amount = bRubber ? 0.8f : 0.70f + 0.15f * Bad, Along = bRubber ? -0.25f : -0.5f, Length = 0.0f;
	if (bFromBall)
	{
		Power = FMath::Lerp(0.55f, 0.95f, FMath::Clamp((SpeedScale - 0.55f) / 0.80f, 0.0f, 1.0f));
		Along = bRubber ? 0.2f : 0.5f;
	}
	else if (bSlide)		// every 0.14 s
	{
		Power = FMath::Clamp(0.85f * SpeedScale, 0.80f, 1.25f);
		Amount = bRubber ? 1.0f : (bMud ? 0.55f + 0.45f * Bad : 1.0f);
		Along = 1.0f;
		Length = 53.0f * SpeedScale;
	}
	TurfBits->Add(AtCm, Along * FVector(WayCm.X, WayCm.Y, 0.0).GetSafeNormal(), Power, Amount, Length, bSlide ? 2 : 1, MostCards,
		bSnow ? 4.0f : (bRubber ? 2.0f : (bMud ? 1.0f : (bSlide ? 0.0f : 3.0f))));
	return true;
}

/** Takes the cards away when a switch is turned off */
static void DropSpray(TSharedPtr<FFM27Spray>& One)
{
	if (One.IsValid() && One->Cards.IsValid())
	{
		One->Cards->DestroyComponent();
	}
	One.Reset();
}

void AFM27LiveBridgeActor::UpdateWaterSpray(float DeltaTime)
{
	const bool bCamera = IsValid(BroadcastCamera);
	const FVector Eye = bCamera ? BroadcastCamera->GetCineCameraComponent()->GetComponentLocation() : FVector::ZeroVector;
	if (!bCamera || CVarFM27TurfBits.GetValueOnGameThread() == 0)
	{
		DropSpray(TurfBits);
	}
	else if (TurfBits.IsValid() || (bEnableTurfDebris && (TurfBits = MakeSpray(this, EarthKind, bBitsMaterialMissing)).IsValid()))
	{
		StepSpray(*TurfBits, Eye, DeltaTime);
	}
	if (!bCamera || !AreWaterDropsOn())
	{
		DropSpray(Spray);
		return;
	}
	// Made before the first hit: Unreal prepares a material when it is first drawn, and the first splash would be missing
	const bool bWet = bEnableTurfDebris && DoDropsReplaceBlobs(GetEffectivePitchSurfaceType(), LastEffectiveWetness);
	if (bWet && !Spray.IsValid())
	{
		Spray = MakeSpray(this, WaterKind, bSprayMaterialMissing);
	}
	if (!Spray.IsValid())
	{
		return;
	}
	// A ball that rolls or skids through the wet grass throws water up behind it. Without new frames (match paused) its last speed is stale.
	const float BallSpeed = static_cast<float>(BallVelCmPerSec.Size2D());
	const bool bMatchMoving = !bHasInterpArrival || (FPlatformTime::Seconds() - InterpCurrFrameArrivalSec) < 0.25;
	FFM27Spray& S = *Spray;
	if (bWet && bMatchMoving && BallSpeed > 280.0f && IsValid(BallActor) && !BallActor->IsHidden() && BallActor->GetActorLocation().Z < 14.0)
	{
		S.TrailSec += DeltaTime;
		if (S.TrailSec > 0.04f)
		{
			const float Hard = FMath::Clamp((BallSpeed - 280.0f) / 1200.0f, 0.0f, 1.0f);
			// One piece of the trail begins where the last one ended. A ball that is put somewhere else has an impossible speed.
			const float Length = FMath::Min(BallSpeed, 3500.0f) * FMath::Min(S.TrailSec, 0.1f);
			const FVector Ahead = BallVelCmPerSec.GetSafeNormal2D();
			S.Add(BallActor->GetActorLocation() - 0.5 * Length * Ahead, -0.8 * Ahead, FMath::Lerp(0.60f, 1.05f, Hard),
				FMath::Lerp(0.60f, 1.5f, Hard) * GetWaterOnGrass(LastEffectiveWetness), Length, 1, MostCards);
			S.TrailSec = 0.0f;
		}
	}
	StepSpray(S, Eye, DeltaTime);
}
