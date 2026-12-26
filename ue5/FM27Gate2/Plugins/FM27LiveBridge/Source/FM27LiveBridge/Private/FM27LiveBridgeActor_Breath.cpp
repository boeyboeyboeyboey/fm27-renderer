// Breath in the cold. A player breathes out over half a second or more, so the cloud is a row of small puffs that leave the mouth one after the
// other, slow down in the air, spread, tear into wisps and stay behind when he runs on. Every puff is one card that faces the camera.
#include "FM27LiveBridgeActor.h"

#include "CineCameraActor.h"
#include "CineCameraComponent.h"
#include "Components/InstancedStaticMeshComponent.h"
#include "Engine/StaticMesh.h"
#include "Engine/World.h"
#include "HAL/IConsoleManager.h"
#include "Materials/MaterialInterface.h"
#include "UObject/StrongObjectPtr.h"

#include "FM27LiveBridgeActorInternal.h"
#include "FM27PoseableMeshComponent.h"

static TAutoConsoleVariable<int32> CVarFM27Breath(
	TEXT("r.FM27.Breath"), 1,
	TEXT("Breath in the cold: 1 = a row of puffs that tear into wisps, 0 = the crossed cards of before."));

static TAutoConsoleVariable<float> CVarFM27BreathAmount(
	TEXT("r.FM27.BreathAmount"), 1.0f,
	TEXT("How dense the breath in the cold is, 1 = normal."));

/** Kept outside the actor, whose size is limited */
struct FFM27Breath
{
	struct FPuff
	{
		FVector Pos;
		FVector Vel;
		FVector Way;			// where he breathes to
		float Age, Life, Wide, Solid, Seed, Roll, Spin;
	};
	TStrongObjectPtr<UInstancedStaticMeshComponent> Cards;
	TArray<FPuff> Puffs;
	float OutSec[FM27_MAX_ENTITIES] = {};		// this breath still goes out for so long
	float OutLong[FM27_MAX_ENTITIES] = {};
	float NextPuff[FM27_MAX_ENTITIES] = {};
	float NextBreath[FM27_MAX_ENTITIES] = {};
	FVector LastPlace[FM27_MAX_ENTITIES];		// for his real speed: the one of the match data stays as it was while the match stands still
	FVector Moves[FM27_MAX_ENTITIES];
	TArray<FTransform> Where;
	FRandomStream Rng{ 20261226 };
	bool bVisible = false;
};

namespace FM27Bridge_Breath
{
	constexpr int32 MostPuffs = 360;
	constexpr int32 NumData = 3;				// seed, age 0 to 1, how solid
	constexpr float PuffEverySec = 0.055f;
	constexpr float Drag = 2.5f;				// per second, against the air around
}
using namespace FM27Bridge_Breath;

void AFM27LiveBridgeActor::ForgetBreath()
{
	if (Breath.IsValid())
	{
		// Hidden here, because nothing else does it in a replay or once the players are gone. The next update shows them again.
		Breath->Puffs.Reset();
		FMemory::Memzero(Breath->OutSec);
		Breath->bVisible = false;
		if (Breath->Cards.IsValid())
		{
			Breath->Cards->SetVisibility(false);
		}
	}
}

/** False if the breath of before is wanted */
bool AFM27LiveBridgeActor::UpdateColdBreath(float DeltaTime)
{
	const bool bWanted = CVarFM27Breath.GetValueOnGameThread() != 0;
	const float TempC = GetEffectiveAmbientTemperatureC();
	if (!bWanted || !bEnableColdBreathVapor || TempC >= 5.0f || !IsValid(BroadcastCamera))
	{
		if (Breath.IsValid())
		{
			if (Breath->Cards.IsValid())
			{
				Breath->Cards->DestroyComponent();
			}
			Breath.Reset();
		}
		return bWanted;
	}
	if (!Breath.IsValid())
	{
		UStaticMesh* Plane = LoadObject<UStaticMesh>(nullptr, TEXT("/Engine/BasicShapes/Plane.Plane"));
		UMaterialInterface* Material = LoadObject<UMaterialInterface>(nullptr, TEXT("/FM27LiveBridge/M_ColdBreath.M_ColdBreath"));
		if (!Plane || !Material)
		{
			return false;
		}
		Breath = MakeShared<FFM27Breath>();
		UInstancedStaticMeshComponent* New = NewObject<UInstancedStaticMeshComponent>(this, NAME_None, RF_Transient);
		New->SetMobility(EComponentMobility::Movable);
		New->SetStaticMesh(Plane);
		New->SetMaterial(0, Material);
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
		TArray<FTransform> None;
		None.Init(FTransform(FQuat::Identity, FVector::ZeroVector, FVector::ZeroVector), MostPuffs);
		New->AddInstances(None, false, true);
		Breath->Cards.Reset(New);
		Breath->bVisible = true;
		for (int32 i = 0; i < static_cast<int32>(FM27_MAX_ENTITIES); ++i)
		{
			Breath->NextBreath[i] = Breath->Rng.FRandRange(0.0f, 2.5f);
			Breath->LastPlace[i] = Breath->Moves[i] = FVector::ZeroVector;
		}
	}
	FFM27Breath& B = *Breath;
	const float Dt = FMath::Clamp(DeltaTime, 0.0f, 0.08f);
	const float Cold = FMath::Clamp((5.0f - TempC) / 7.5f, 0.25f, 1.0f);
	const float WindRad = FMath::DegreesToRadians(WindDirectionDeg);
	const float WindCm = 60.0f * FMath::Clamp(ManualWindStrengthOverride >= 0.0f ? ManualWindStrengthOverride : CachedWindStrength, 0.05f, 1.0f);
	const FVector Air(FMath::Cos(WindRad) * WindCm, FMath::Sin(WindRad) * WindCm, 6.0);

	for (int32 i = B.Puffs.Num() - 1; i >= 0; --i)
	{
		FFM27Breath::FPuff& P = B.Puffs[i];
		P.Age += Dt;
		if (P.Age >= P.Life)
		{
			B.Puffs.RemoveAtSwap(i, EAllowShrinking::No);
			continue;
		}
		P.Vel = Air + (P.Vel - Air) * FMath::Exp(-Drag * Dt);
		P.Pos += P.Vel * Dt;
		P.Roll += P.Spin * Dt;
	}

	for (int32 i = 0; i < EntityActors.Num() && i < static_cast<int32>(FM27_MAX_ENTITIES); ++i)
	{
		const AActor* Man = EntityActors[i];
		const UFM27PoseableMeshComponent* Pose = EntityPoseComps.IsValidIndex(i) ? EntityPoseComps[i] : nullptr;
		if (!IsValid(Man) || Man->IsHidden() || !IsValid(Pose))
		{
			B.OutSec[i] = 0.0f;
			continue;
		}
		const FVector Place = Man->GetActorLocation();
		if (Dt > UE_KINDA_SMALL_NUMBER)
		{
			const FVector Speed = (Place - B.LastPlace[i]) / Dt;
			B.Moves[i] = Speed.SizeSquared() < FMath::Square(1300.0) ? FMath::Lerp(B.Moves[i], Speed, 1.0 - FMath::Exp(-14.0 * Dt)) : FVector::ZeroVector;		// faster is a jump, not a run
			B.LastPlace[i] = Place;
		}
		const float Effort = FMath::Max(EntityExertion[i], FMath::Clamp(static_cast<float>(EntityVelCmPerSec[i].Size2D()) / 650.0f, 0.0f, 1.0f));
		if (B.OutSec[i] <= 0.0f)
		{
			B.NextBreath[i] -= Dt;
			if (B.NextBreath[i] > 0.0f)
			{
				continue;
			}
			const float Whole = FMath::Lerp(3.6f, 1.5f, Effort) * B.Rng.FRandRange(0.85f, 1.15f);	// 17 to 40 breaths a minute
			B.OutLong[i] = B.OutSec[i] = 0.42f * Whole;
			B.NextBreath[i] = 0.58f * Whole;
			B.NextPuff[i] = 0.0f;
		}
		const float Gone = 1.0f - B.OutSec[i] / B.OutLong[i];
		B.OutSec[i] -= Dt;
		B.NextPuff[i] -= Dt;
		if (B.NextPuff[i] > 0.0f || B.Puffs.Num() >= MostPuffs)
		{
			continue;
		}
		B.NextPuff[i] = FMath::Max(B.NextPuff[i] + PuffEverySec, 0.0f);
		const FTransform Head = Pose->GetSocketTransform(TEXT("head"), RTS_World);
		const FFM27Retargeter& Rig = (EntityIsFemale[i] && bFemaleRigReady) ? FemaleRetargeter : Retargeter;
		FVector Ahead = Head.GetRotation().RotateVector(Rig.GetHeadForwardLocal());
		if (!Ahead.Normalize())
		{
			Ahead = Man->GetActorForwardVector();
		}
		const float Push = FMath::Sin(PI * FMath::Sqrt(Gone));		// strongest early on
		FFM27Breath::FPuff& P = B.Puffs.AddDefaulted_GetRef();
		P.Pos = Head.GetLocation() + 13.0 * Ahead - FVector(0.0, 0.0, 5.0) + 0.8 * B.Rng.GetUnitVector();
		P.Vel = 0.9 * B.Moves[i] + (FMath::Lerp(90.0f, 190.0f, Effort) * (0.35f + 0.65f * Push)) * (Ahead + FVector(0.0, 0.0, -0.12) + 0.13 * B.Rng.GetUnitVector());
		P.Way = Ahead;
		P.Age = 0.0f;
		P.Life = B.Rng.FRandRange(0.7f, 1.35f) * FMath::Lerp(0.6f, 1.0f, Cold);
		P.Wide = B.Rng.FRandRange(24.0f, 40.0f);
		P.Solid = Cold * (0.25f + 0.75f * Push) * FMath::Lerp(0.7f, 1.0f, Effort);
		P.Seed = B.Rng.FRand();
		P.Roll = B.Rng.FRandRange(-PI, PI);
		P.Spin = B.Rng.FRandRange(-0.5f, 0.5f);
	}

	const bool bAny = B.Puffs.Num() > 0;
	if (bAny != B.bVisible)
	{
		B.bVisible = bAny;
		B.Cards->SetVisibility(bAny);
	}
	if (!bAny)
	{
		return true;
	}
	// By day it is only faint, before a dark stand under floodlights it stands out.
	const float Amount = FMath::Clamp(CVarFM27BreathAmount.GetValueOnGameThread(), 0.0f, 3.0f) * (EffectiveLightingMode == 1 ? 0.5f : (EffectiveLightingMode == 2 ? 0.75f : 1.0f));
	const FVector Eye = BroadcastCamera->GetCineCameraComponent()->GetComponentLocation();
	TArray<FTransform>& Where = B.Where;
	Where.Init(FTransform(FQuat::Identity, FVector::ZeroVector, FVector::ZeroVector), MostPuffs);
	for (int32 i = 0; i < B.Puffs.Num(); ++i)
	{
		const FFM27Breath::FPuff& P = B.Puffs[i];
		const FVector ToEye = (Eye - P.Pos).GetSafeNormal(UE_SMALL_NUMBER, FVector::UpVector);
		const FQuat Facing = FQuat(ToEye, P.Roll) * FRotationMatrix::MakeFromZX(ToEye, FMath::Abs(ToEye.Z) > 0.95 ? FVector::ForwardVector : FVector::UpVector).ToQuat();
		const double Size = 5.0 + (P.Wide - 5.0) * (1.0 - FMath::Exp(-2.6 * P.Age));
		Where[i] = FTransform(Facing, P.Pos, FVector(Size / 100.0, Size / 100.0, 1.0));
		// Seen from the front all puffs of a breath lie behind each other and would hide the face.
		const double EndOn = FMath::Abs(P.Way | ToEye);
		const float Data[NumData] = { P.Seed, P.Age / P.Life, P.Solid * Amount * static_cast<float>(FMath::Lerp(1.0, 0.35, EndOn * EndOn)) };
		B.Cards->SetCustomData(i, MakeArrayView(Data, NumData), false);
	}
	B.Cards->BatchUpdateInstancesTransforms(0, Where, true, true, true);
	return true;
}
