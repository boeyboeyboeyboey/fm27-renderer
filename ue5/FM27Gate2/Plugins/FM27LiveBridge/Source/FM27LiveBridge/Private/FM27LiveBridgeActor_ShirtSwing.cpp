// Shirts that swing with the player: four points at the hem on springs, pushed by turns, steps and the air. A side is loose while its leg swings
// and lies tight on the leg he stands on, so the hem goes in and out once per step, as on films. The kit material moves the lower part of the
// shirt with the points (shirt_swing.py). Runs in match time, so slow replays swing slowly and a pause holds still.
#include "FM27LiveBridgeActor.h"

#include "HAL/IConsoleManager.h"

#include "FM27PoseableMeshComponent.h"
#include "FM27Replay.h"

static TAutoConsoleVariable<float> CVarFM27ShirtSwing(
	TEXT("r.FM27.ShirtSwing"), 1.0f,
	TEXT("1 = the lower part of the shirts swings with steps and turns and blows out behind a running player, 0 = it only ripples at the hem, as before 28 Dec 2026. Values between and up to 2 make it weaker or stronger. Can be changed during a match."));

namespace FM27ShirtSwing	// named: the build puts several files together
{
	// Tried on two recorded matches against films of real players (try_real2.py): one side 3 to 7 cm out at a sprint, below 1 cm for who stands
	constexpr double Standing = 20.0, FrontBack = 14.0, Sides = 20.0, UpDown = 22.0;	// rad/s, how fast the cloth swings back, the first for everybody who is slow
	constexpr double StandingDamping = 0.5, Damping = 0.3;
	constexpr double AirPush = 0.0016;					// 1/cm: 4 cm at the back at 7 m/s
	constexpr double SidePush = 0.0045;					// 1/cm: 5.5 cm at 7 m/s on the side whose leg swings
	constexpr double FootLow = 8.0, FootHigh = 32.0;	// cm above the other foot: the leg stands, the leg swings
	constexpr double FastestHips = 2000.0;				// cm/s, more is a cut
	constexpr double Inwards = 1.0, Outwards = 7.0, Downwards = 0.5, Upwards = 4.0, Across = 4.0;	// cm, how far the cloth can go
	constexpr double StepSec = 1.0 / 240.0;
	constexpr double LongestGapSec = 0.25;
	constexpr int32 FirstSlot = 28;						// four numbers for the points, then the strength and the place of the hips

	/** Three times 8 bits in one number that a float holds exactly, 0.1 cm each, unpacked in the material */
	float Pack(const FVector& Cm)
	{
		const auto Part = [](double V) { return static_cast<uint32>(FMath::Clamp(FMath::RoundToInt32((V + 12.7) * 10.0), 0, 254)); };
		return static_cast<float>(Part(Cm.X) | (Part(Cm.Y) << 8) | (Part(Cm.Z) << 16));
	}

	/** Holds one direction of the swing between two limits and stops it there */
	void Limit(FVector& Off, FVector& Speed, const FVector& Along, double Least, double Most)
	{
		const double Now = FVector::DotProduct(Off, Along), Held = FMath::Clamp(Now, Least, Most);
		if (Now != Held)
		{
			Off += Along * (Held - Now);
			const double Moving = FVector::DotProduct(Speed, Along);
			if ((Moving > 0.0) == (Now > Held))
			{
				Speed -= Along * Moving;
			}
		}
	}

	/** Places of the hips, the neck and the feet in the world, false if the body has no such bones */
	bool Find(const UFM27PoseableMeshComponent& Body, FVector (&At)[6])
	{
		static const FName Names[6] = { TEXT("pelvis"), TEXT("neck_01"), TEXT("thigh_l"), TEXT("thigh_r"), TEXT("foot_l"), TEXT("foot_r") };
		const TArray<FTransform>& Bones = Body.GetComponentSpaceTransforms();
		for (int32 k = 0; k < 6; ++k)
		{
			const int32 Index = Body.GetBoneIndex(Names[k]);
			if (!Bones.IsValidIndex(Index))
			{
				return false;
			}
			At[k] = Body.GetComponentTransform().TransformPosition(Bones[Index].GetLocation());
		}
		return true;
	}
}

/** Once per drawn picture, after the poses are blended. */
void AFM27LiveBridgeActor::UpdateShirtSwing()
{
	using namespace FM27ShirtSwing;
	const float Strength = FMath::Clamp(CVarFM27ShirtSwing.GetValueOnGameThread(), 0.0f, 2.0f);
	if (Strength <= 0.0f && !bShirtSwingShown)
	{
		return;
	}
	bShirtSwingShown = Strength > 0.0f;
	if (ShirtSwings.Num() != FM27_MAX_ENTITIES)
	{
		ShirtSwings.SetNum(FM27_MAX_ENTITIES);
	}
	const double MatchSec = bReplayOn && Replay ? Replay->Sec : FMath::Lerp(static_cast<double>(NetPrevMatchTime), static_cast<double>(NetCurrMatchTime), GetBlendAlpha());
	const double WindRad = FMath::DegreesToRadians(static_cast<double>(WindDirectionDeg));
	const FVector Wind = FVector(FMath::Cos(WindRad), FMath::Sin(WindRad), 0.0)
		* (FMath::Clamp(ManualWindStrengthOverride >= 0.0f ? ManualWindStrengthOverride : CachedWindStrength, 0.1f, 1.0f) * 320.0);
	for (int32 i = 0; i < FM27_MAX_ENTITIES; ++i)
	{
		FShirtSwing& Swing = ShirtSwings[i];
		UFM27PoseableMeshComponent* Body = EntityPoseComps.IsValidIndex(i) ? EntityPoseComps[i] : nullptr;
		const bool bShown = IsValid(Body) && EntityActors.IsValidIndex(i) && IsValid(EntityActors[i]) && !EntityActors[i]->IsHidden();
		FVector At[6];
		if (!bShown || Strength <= 0.0f || !Find(*Body, At))
		{
			Swing.bValid = false;
			if (IsValid(Body) && (bShown || Strength <= 0.0f))	// switched off: also for those who are hidden now and come back later
			{
				Body->SetCustomPrimitiveDataFloat(FirstSlot + 4, 0.0f);
			}
			continue;
		}
		const FVector Up = (At[1] - At[0]).GetSafeNormal(), Right = (At[3] - At[2]).GetSafeNormal(), Ahead = FVector::CrossProduct(Right, Up).GetSafeNormal();
		const FVector Out[4] = { Ahead, -Ahead, -Right, Right };
		static constexpr double FromHips[4] = { 13.0, 12.0, 17.0, 17.0 };
		const double Gap = MatchSec - Swing.LastSec;
		const double Moved = FVector::Dist(Swing.Hips, At[0]);
		const bool bFresh = !Swing.bValid || FMath::Abs(Gap) > LongestGapSec || Moved > FastestHips * FMath::Abs(Gap) + 5.0;	// a cut, also a short one on the tape
		const double HipSpeed = Gap > 1.0e-5 ? Moved / Gap : 0.0;
		const double Running = FMath::SmoothStep(50.0, 300.0, HipSpeed);
		const double Beat = 2.0 * UE_DOUBLE_PI * (3.5 + FMath::Min(HipSpeed, 1000.0) / 250.0);
		const double FootLift = At[4].Z - At[5].Z;		// of the left one above the right one
		const double Loose[4] = { 0.0, 0.0, FMath::SmoothStep(FootLow, FootHigh, FootLift), FMath::SmoothStep(FootLow, FootHigh, -FootLift) };
		if (bFresh)
		{
			Swing.Phase = 0.7 * i;
		}
		const double Looseness = 1.0 - 0.6 * FMath::Clamp(GetShirtSoak(i), 0.0f, 1.0f);		// wet cloth is heavy and clings
		FVector4f Packed;
		for (int32 k = 0; k < 4; ++k)
		{
			const FVector Place = At[0] + Out[k] * FromHips[k];
			FVector& Off = Swing.Off[k];			// from its place at the hips
			FVector& Speed = Swing.Speed[k];		// of the cloth itself
			if (bFresh)
			{
				Off = Speed = FVector::ZeroVector;
			}
			else if (Gap > 1.0e-5)					// a replay that is wound back keeps its last shape
			{
				const int32 Steps = FMath::Clamp(FMath::CeilToInt32(Gap / StepSec), 1, 64);
				const double H = Gap / Steps;
				const FVector Carried = (Place - Swing.Place[k]) / Gap;				// how fast the hips take this point along
				const FVector Air = Wind - Carried;
				const double Fast = Air.Size();
				const double Spring = FMath::Lerp(Standing, k < 2 ? FrontBack : Sides, Running), Damp = FMath::Lerp(StandingDamping, Damping, Running);
				const double Side = SidePush * FMath::Square(FMath::Min(HipSpeed, 900.0)) * Loose[k];
				for (int32 s = 0; s < Steps; ++s)
				{
					const double Phase = Swing.Phase + Beat * H * (s + 1);		// adds up, so that another speed only changes the pace
					const double Gusts = 1.0 + 0.35 * FMath::Sin(Phase + 1.9 * k) + 0.2 * FMath::Sin(Phase * 1.73 + 4.1 * k);
					const double Lift = FVector::DotProduct(Off, Up), Rise = FVector::DotProduct(Speed - Carried, Up);
					const FVector Flat = Off - Up * Lift, Drift = Speed - Carried - Up * Rise;
					Speed += (Up * (-UpDown * UpDown * Lift - 2.0 * Damping * UpDown * Rise) + Flat * (-Spring * Spring) - Drift * (2.0 * Damp * Spring)
						+ Air * (AirPush * Fast * Gusts) + Out[k] * Side) * H;
					FVector Moving = Speed - Carried;
					Off += Moving * H;
					Limit(Off, Moving, Out[k], -Inwards, Outwards * Looseness);
					Limit(Off, Moving, Up, -Downwards, Upwards * Looseness);
					Limit(Off, Moving, FVector::CrossProduct(Up, Out[k]), -Across * Looseness, Across * Looseness);
					Speed = Carried + Moving;
				}
			}
			Swing.Place[k] = Place;
			Packed[k] = Pack(Off);
		}
		Swing.Hips = At[0];
		Swing.Phase += Beat * FMath::Max(bFresh ? 0.0 : Gap, 0.0);
		Swing.LastSec = MatchSec;
		Swing.bValid = true;
		Body->SetCustomPrimitiveDataVector4(FirstSlot, FVector4(Packed));
		Body->SetCustomPrimitiveDataVector4(FirstSlot + 4, FVector4(Strength, At[0].X, At[0].Y, At[0].Z));
	}
}
