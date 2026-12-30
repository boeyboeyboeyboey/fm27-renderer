// Keeps two players from standing inside each other. FM27's own animation lets them, in duels and when runners cross, about 2% of the time (measured on
// 11 recordings). Whoever overlaps is moved aside a little, before anything else is worked out from his place: feet, shadow, cloth and replay follow.
#include "FM27LiveBridgeActor.h"

#include "HAL/IConsoleManager.h"

#include "FM27LiveBridgeActorInternal.h"

static TAutoConsoleVariable<int32> CVarFM27PlayersApart(
	TEXT("r.FM27.PlayersApart"),
	1,
	TEXT("1 = two players who stand inside each other are moved apart, at most 20 cm each, 0 = exactly where FM27 has them, as before 30 Dec 2026. Can be changed during a match."),
	ECVF_Default);

/** What is remembered from picture to picture. Kept outside the actor, whose size is limited. Seen from above, in cm. */
struct FFM27Apart
{
	struct FPair
	{
		FVector2D Way = FVector2D::ZeroVector;		// the way the first one is moved, the second goes the other way
		FVector2D Speed = FVector2D::ZeroVector;	// of the first one seen from the second, smoothed
	};
	TMap<int32, FPair> Pairs;
	FVector2D Shift[FM27_MAX_ENTITIES] = {};
	FVector2D ShiftSpeed[FM27_MAX_ENTITIES] = {};
	FVector2D Last[FM27_MAX_ENTITIES] = {};			// the trunk in the last picture
	bool      bShown[FM27_MAX_ENTITIES] = {};
	bool      bWanted = true;
};

namespace FM27Bridge_Apart		// named: the build puts several files together
{
	// Tried on five recorded matches first: trunks deeper than 10 cm in each other fall from 1.2 to 11.4% of the pictures to none
	constexpr double SideCm = 20.0, FrontCm = 13.0;	// half a trunk seen from above, an ellipse
	constexpr double MostCm = 20.0;					// nobody is moved further
	constexpr double MostWithBallCm = 10.0;			// the ball stays at the foot of the man who has it
	constexpr double Early = 2.0;					// it begins at this many times the distance at which they touch, along the way they pass each other
	constexpr double EaseSec = 0.025;
	constexpr double InLineCm = 5.0;				// nearer than this to the line on which two meet, the side of before counts, or they would be thrown from side to side
	constexpr double NearCm = 2.0 * SideCm * Early + 5.0;	// further apart there is nothing to do
	constexpr double StandingCm = 50.0, PassingCm = 150.0;	// per second, seen from each other: below they are moved straight apart, above across their way

	/** How far a trunk reaches in a direction */
	double Reach(const FVector2D& Facing, const FVector2D& Way)
	{
		const double Along = FMath::Square(FVector2D::DotProduct(Facing, Way));
		return FMath::Sqrt(FrontCm * FrontCm * Along + SideCm * SideCm * FMath::Max(1.0 - Along, 0.0));
	}
}

/** Once per frame from FM27, before the players are set. Dt = 0 while the match stands. */
void AFM27LiveBridgeActor::UpdatePlayersApart(const FFM27FrameSlot& Slot, double Dt, bool bCut)
{
	using namespace FM27Bridge_Apart;
	if (!BodiesApart.IsValid())
	{
		BodiesApart = MakeShared<FFM27Apart>();
	}
	FFM27Apart& S = *BodiesApart;
	const bool bWanted = CVarFM27PlayersApart.GetValueOnGameThread() != 0;
	bCut = bCut || bWanted != S.bWanted;		// shows at once, also while the match stands
	S.bWanted = bWanted;

	FVector2D Trunk[FM27_MAX_ENTITIES], Facing[FM27_MAX_ENTITIES], Goal[FM27_MAX_ENTITIES];
	double Upright[FM27_MAX_ENTITIES];
	bool bFresh[FM27_MAX_ENTITIES];
	bool bOthers = false;		// somebody came or went
	for (int32 i = 0; i < FM27_MAX_ENTITIES; ++i)
	{
		const FFM27EntityFrame& E = Slot.Entities[i];
		const bool bThere = (Slot.ActiveEntityMask & (1ULL << i)) != 0ULL && (E.EntityFlags & EFM27EntityFrameFlags::Valid) != 0u && (E.EntityFlags & EFM27EntityFrameFlags::OnPitch) != 0u
			&& ((E.EntityFlags & EFM27EntityFrameFlags::IsPlayer) != 0u || (bShowOfficials && (E.EntityFlags & EFM27EntityFrameFlags::IsOfficial) != 0u));
		Goal[i] = FVector2D::ZeroVector;
		Upright[i] = 0.0;
		bFresh[i] = bThere && !S.bShown[i];
		if (bThere)
		{
			const FQuat Turn = FFM27Retargeter::UnityQuatToUE5(E.RootRot);
			const FVector Root = FFM27Retargeter::UnityPosToUE5Cm(E.RootPos);
			const FVector Hips = Root + Turn.RotateVector(FFM27Retargeter::UnityPosToUE5Cm(&E.BonePos[1 * 3]));		// the places in the frame are those of FM27Retargeter.cpp
			const FVector Chest = Root + Turn.RotateVector(FFM27Retargeter::UnityPosToUE5Cm(&E.BonePos[4 * 3]));
			const float AheadU[3] = { 0.0f, 0.0f, 1.0f };
			Trunk[i] = FVector2D(Hips + Chest) * 0.5;
			Facing[i] = FVector2D(Turn.RotateVector(FFM27Retargeter::UnityPosToUE5Cm(AheadU))).GetSafeNormal();
			Upright[i] = Chest.Z < 200.0 ? FMath::Clamp((Chest.Z - 85.0) / 25.0, 0.0, 1.0) : 0.0;		// nobody who slides, lies or dives
		}
		bOthers |= S.bShown[i] != bThere;
		S.bShown[i] = bThere;
	}
	bCut |= bOthers && Dt <= 0.0;		// officials switched off while the match stands: nothing would ease back

	TMap<int32, FFM27Apart::FPair> Near;
	for (int32 i = 0; i < FM27_MAX_ENTITIES && bWanted; ++i)
	{
		for (int32 j = i + 1; j < FM27_MAX_ENTITIES && Upright[i] > 0.0; ++j)
		{
			if (Upright[j] <= 0.0)
			{
				continue;
			}
			const FVector2D Between = Trunk[i] - Trunk[j];
			const double Distance = Between.Size();
			if (Distance >= NearCm)
			{
				continue;
			}
			const FVector2D Straight = Distance > 0.1 ? Between / Distance : FVector2D(1.0, 0.0);
			const int32 Key = i * FM27_MAX_ENTITIES + j;
			const FFM27Apart::FPair* Before = (bCut || bFresh[i] || bFresh[j]) ? nullptr : S.Pairs.Find(Key);
			FFM27Apart::FPair Pair;
			FVector2D Way = Straight;
			if (Before)
			{
				Pair = *Before;
				if (Dt > 0.0)
				{
					const FVector2D Now = ((Trunk[i] - S.Last[i]) - (Trunk[j] - S.Last[j])) / Dt;
					Pair.Speed += (Now - Pair.Speed) * FMath::Min(1.0, Dt / 0.1);
				}
				const double Speed = Pair.Speed.Size(), Passing = FMath::Clamp((Speed - StandingCm) / (PassingCm - StandingCm), 0.0, 1.0);
				if (Passing > 0.0)
				{
					FVector2D Across = FVector2D(-Pair.Speed.Y, Pair.Speed.X) / Speed;
					const double Beside = FVector2D::DotProduct(Between, Across);		// the side he passes on
					Across = (FMath::Abs(Beside) > InLineCm ? Beside : FVector2D::DotProduct(Across, Pair.Way)) >= 0.0 ? Across : -Across;
					const FVector2D Kept = Distance > InLineCm || FVector2D::DotProduct(Straight, Pair.Way) > 0.0 ? Straight : -Straight;
					Way = (Kept * (1.0 - Passing) + Across * Passing).GetSafeNormal();
				}
				Way = (Pair.Way + (Way - Pair.Way) * FMath::Min(1.0, Dt / 0.08)).GetSafeNormal();
			}
			Pair.Way = Way.IsNearlyZero() ? Straight : Way;
			Near.Add(Key, Pair);

			const double Touch = Reach(Facing[i], Pair.Way) + Reach(Facing[j], Pair.Way);
			const double Sideways = FVector2D::DotProduct(Between, Pair.Way);
			const double Along = FMath::Sqrt(FMath::Max(Distance * Distance - Sideways * Sideways, 0.0));
			const double Push = Upright[i] * Upright[j] * FMath::Max(Touch * FMath::Sqrt(FMath::Max(1.0 - FMath::Square(Along / (Early * Touch)), 0.0)) - Sideways, 0.0);
			const double Share = i == BallCarrier ? 0.25 : (j == BallCarrier ? 0.75 : 0.5);
			Goal[i] += Pair.Way * (Push * Share);
			Goal[j] -= Pair.Way * (Push * (1.0 - Share));
		}
	}
	S.Pairs = MoveTemp(Near);

	for (int32 i = 0; i < FM27_MAX_ENTITIES; ++i)
	{
		const double Far = Goal[i].Size(), Most = i == BallCarrier ? MostWithBallCm : MostCm;
		if (Far > Most)
		{
			Goal[i] *= Most / Far;
		}
		if (bCut || bFresh[i] || !S.bShown[i])
		{
			S.Shift[i] = Goal[i];
			S.ShiftSpeed[i] = FVector2D::ZeroVector;
		}
		else if (Dt > 0.0)
		{
			const double Rate = 1.0 / EaseSec, Rest = FMath::Exp(-Rate * Dt);		// a damped spring without overshoot, right for any step
			const FVector2D Gap = S.Shift[i] - Goal[i], Pull = (S.ShiftSpeed[i] + Gap * Rate) * Dt;
			S.Shift[i] = Goal[i] + (Gap + Pull) * Rest;
			S.ShiftSpeed[i] = (S.ShiftSpeed[i] - Pull * Rate) * Rest;
		}
		if (S.bShown[i] && (Dt > 0.0 || bCut || bFresh[i]))
		{
			S.Last[i] = Trunk[i];
		}
	}
}

/** How far this one is moved aside now, in cm */
FVector AFM27LiveBridgeActor::PlayerApartShift(int32 Entity) const
{
	return BodiesApart.IsValid() ? FVector(BodiesApart->Shift[Entity], 0.0) : FVector::ZeroVector;
}
