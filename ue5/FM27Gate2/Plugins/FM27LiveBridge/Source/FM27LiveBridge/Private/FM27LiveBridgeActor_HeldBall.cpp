// The ball in somebody's hands. FM27 reports a held ball at a fixed height, 2.00 m at a throw-in and 0.70 m with a goalkeeper, whatever the
// hands do: it floated over the thrower's hands and hung beside the goalkeeper's hip. While the hands hold it, it is drawn between them.
// The numbers were tried on the recordings first (held_sim.py): they fit one throw-in and two goalkeeper kicks out of the hand.
#include "FM27LiveBridgeActor.h"

#include "Engine/StaticMeshActor.h"
#include "FM27PoseableMeshComponent.h"
#include "HAL/IConsoleManager.h"

#include "FM27LiveBridgeActorInternal.h"

static TAutoConsoleVariable<int32> CVarFM27BallInHands(
	TEXT("r.FM27.BallInHands"), 1,
	TEXT("1 = a held ball is drawn between the hands, 0 = where FM27 reports it. Can be changed during a match."));

namespace FM27Bridge_HeldBall
{
	// distances in cm, speeds in cm/s of match time
	constexpr double ThrowInHeight = 200.0;
	constexpr double KeeperHeight = 70.0;
	constexpr double BallRadius = 11.0;			// old recordings hold the ball's lowest point, FM27 reports its middle
	constexpr double SameHeight = 0.4;
	constexpr double CutDistance = 300.0;
	constexpr double HandsClosed = 45.0;		// hands this close together can hold a ball
	constexpr double HandsOpen = 60.0;			// and this far apart no longer
	constexpr double OneHandFrom = 35.0;		// a goalkeeper's hands start to part: the ball goes to one of them
	constexpr double ReachForBall = 45.0;		// both hands at a ball on the ground
	constexpr double TouchedSpeed = 20.0;		// it begins to move under them: he takes it. A ball he has put down lies still.
	constexpr double LiftReach = 110.0;			// FM27 lifts it later than the hands
	constexpr double LiftSec = 1.0;
	constexpr double HeldHeightBand = 30.0;		// outside of it FM27 no longer reports a held ball
	constexpr double ThrowerReach = 60.0;
	constexpr double KeeperReach = 120.0;		// FM27's ball is up to a metre beside a goalkeeper who holds it
	constexpr double CarriedSpeed = 250.0;		// faster than the player: thrown or kicked
	constexpr double KickedSpeed = 400.0;
	constexpr double HandGoesBack = 8.0;		// the arm that carried the ball swings back: he has let it fall
	constexpr double OnOpenHand = 10.0;
	constexpr double BallBetweenHands = 24.0;	// the ball and the flesh between the knuckles and the palms
	constexpr double GloveBetweenHands = 26.0;
	constexpr double ArmReach = 13.0;			// how far a hand is moved to the ball at most
	constexpr double IntoHandsSec = 0.12;
	constexpr double FallSec = 0.32;
	constexpr double ThrownSec = 0.08;
	constexpr double SpeedOverSec = 0.045;		// from one match frame to the next the speed is too rough
}
using namespace FM27Bridge_HeldBall;

bool AFM27LiveBridgeActor::GetDrawnHands(int32 Index, FVector& OutLeft, FVector& OutRight) const
{
	const UFM27PoseableMeshComponent* Body = EntityPoseComps.IsValidIndex(Index) ? EntityPoseComps[Index].Get() : nullptr;
	if (!IsValid(Body) || !EntityActors.IsValidIndex(Index) || !IsValid(EntityActors[Index]) || EntityActors[Index]->IsHidden())
	{
		return false;
	}
	static const FName LeftName(TEXT("middle_01_l"));
	static const FName RightName(TEXT("middle_01_r"));
	if (Body->GetBoneIndex(LeftName) == INDEX_NONE || Body->GetBoneIndex(RightName) == INDEX_NONE)
	{
		return false;
	}
	OutLeft = Body->GetSocketLocation(LeftName);
	OutRight = Body->GetSocketLocation(RightName);
	return true;
}

/** Does somebody take the ball now? FM27 has to report one of its two fixed heights, or a ball on the touchline moves under both his hands. */
int32 AFM27LiveBridgeActor::FindBallHolder(const FVector& Ball, double& OutHeight) const
{
	const double Height = InterpBallCurrPos.Z - static_cast<double>(BallZOffsetCm);
	const auto IsAt = [Height](double Fixed) { return FMath::Abs(Height - Fixed - BallRadius) < SameHeight || FMath::Abs(Height - Fixed) < SameHeight; };
	const bool bSameHeight = FMath::Abs(InterpBallCurrPos.Z - InterpBallPrevPos.Z) < 0.2;	// a flying ball has another height in every frame
	const bool bTouchline = FMath::Abs(Ball.Y) > 3380.0 && FMath::Abs(Ball.Y) < 3480.0 && FMath::Abs(Ball.X) < 5100.0;	// not at a corner
	const bool bThrowIn = bSameHeight && bTouchline && IsAt(ThrowInHeight);
	const bool bKeeper = bSameHeight && IsAt(KeeperHeight);
	const bool bPicksUp = bTouchline && Ball.Z < 16.0 && HeldBallVelCm.Size2D() > TouchedSpeed;
	if (!bThrowIn && !bKeeper && !bPicksUp)
	{
		return INDEX_NONE;
	}
	OutHeight = bKeeper ? KeeperHeight : ThrowInHeight;
	int32 Holder = INDEX_NONE;
	double Nearest = bKeeper ? KeeperReach : ThrowerReach;
	for (int32 i = 0; i < static_cast<int32>(FM27_MAX_ENTITIES); ++i)
	{
		FVector Left, Right;
		if (!bHasEntityPrevPos[i] || EntityKinds[i] != EFM27EntityKindCode::Player || (bKeeper && !EntityIsGoalkeeper[i])
			|| FVector::DistSquared2D(EntityPrevPosCm[i], Ball) > FMath::Square(200.0) || !GetDrawnHands(i, Left, Right) || FVector::Dist(Left, Right) > HandsClosed
			|| (HeldBallVelCm - EntityVelCmPerSec[i]).Size2D() > CarriedSpeed
			|| (bPicksUp && FMath::Max(FVector::Dist(Left, Ball), FVector::Dist(Right, Ball)) > ReachForBall))
		{
			continue;
		}
		const double Away = FVector::Dist2D(0.5 * (Left + Right), Ball);
		if (Away < Nearest)
		{
			Nearest = Away;
			Holder = i;
		}
	}
	return Holder;
}

/** Both hands on the ball: on our bodies the hands of FM27's pose come too close together, or stay too far apart while he picks it up */
void AFM27LiveBridgeActor::PutHandsOnBall(int32 Index, double Share)
{
	FVector Hands[2];
	UFM27PoseableMeshComponent* Body = EntityPoseComps[Index];
	if (Share <= 0.0 || !GetDrawnHands(Index, Hands[0], Hands[1]))
	{
		return;
	}
	const FVector Across = (Hands[0] - Hands[1]).GetSafeNormal();
	const double Wanted = EntityIsGoalkeeper[Index] ? GloveBetweenHands : BallBetweenHands;
	const double Move = Share * FMath::Clamp(0.5 * (Wanted - FVector::Dist(Hands[0], Hands[1])), -ArmReach, ArmReach);
	if (Across.IsZero() || FMath::Abs(Move) < 0.1)
	{
		return;
	}
	static const FName UpperArms[2] = { TEXT("upperarm_l"), TEXT("upperarm_r") };
	for (int32 k = 0; k < 2; ++k)
	{
		const FTransform Arm = Body->GetSocketTransform(UpperArms[k], RTS_World);
		const FVector Old = Hands[k] - Arm.GetLocation();
		const FVector New = Old + Across * (k == 0 ? Move : -Move);
		Body->SetBoneRotationByName(UpperArms[k], (FQuat::FindBetweenVectors(Old, New) * Arm.GetRotation()).Rotator(), EBoneSpaces::WorldSpace);
	}
	Body->RefreshBoneTransforms(nullptr);
	EntityInterpAppliedAlpha[Index] = -1.0f;	// FM27's own pose first in the next picture, also while the match stands still
}

/** Once per picture, after everybody has his pose and the ball lies where FM27 reports it */
void AFM27LiveBridgeActor::DrawHeldBall()
{
	HoldShown = 0.0f;
	const double Now = GetDrawnMatchTime();
	const double Step = Now - HeldBallSec;
	HeldBallSec = Now;
	const double Dt = FMath::Clamp(Step, 0.0, 0.1);
	const bool bBall = IsValid(BallActor) && !BallActor->IsHidden() && bInterpBallHasPrev && bInterpBallHasCurr;
	const FVector Ball = bBall ? GetCameraBallPosCm(false) : HeldBallLastCm;
	const bool bJump = !bBall || Step < -0.05 || Step > 0.6 || FVector::Dist(Ball, HeldBallLastCm) > CutDistance;
	const bool bOff = CVarFM27BallInHands.GetValueOnGameThread() == 0;
	const FVector LastBall = HeldBallLastCm;
	HeldBallLastCm = Ball;
	if (bJump || bOff)
	{
		if (bBall && InHands > 0.0f)
		{
			BallActor->SetActorLocation(Ball, false);
		}
		BallHolder = INDEX_NONE;
		InHands = 0.0f;
		HeldFreshSec = 0.15;	// after a cut he has it from the first picture on
		HeldSpeedSec = Now;
		HeldSpeedFromCm = Ball;
		HeldBallVelCm = FVector::ZeroVector;
		if (!bBall || bOff)
		{
			return;
		}
	}
	HeldFreshSec = FMath::Max(0.0, HeldFreshSec - Dt);
	if (Now - HeldSpeedSec >= SpeedOverSec)
	{
		HeldBallVelCm = (Ball - HeldSpeedFromCm) / (Now - HeldSpeedSec);
		HeldSpeedSec = Now;
		HeldSpeedFromCm = Ball;
	}
	FVector Left = Ball, Right = Ball;
	if (BallHolder == INDEX_NONE)
	{
		BallHolder = FindBallHolder(Ball, HeldHeightCm);
		CarryingHand = 0;
		HeldSinceSec = Now;
		bHeldAtHeight = false;
		if (BallHolder != INDEX_NONE)
		{
			UE_LOG(LogFM27LiveBridge, Log, TEXT("[Held] %.2f person %d takes the ball at %.0f cm"), Now, BallHolder, Ball.Z);
		}
	}
	double BothHands = 0.0;		// how firmly he has it between both hands
	if (BallHolder != INDEX_NONE)
	{
		const int32 i = BallHolder;
		bool bHolds = GetDrawnHands(i, Left, Right) && FVector::Dist2D(0.5 * (Left + Right), Ball) < KeeperReach && Ball.Z < 230.0
			&& (HeldBallVelCm - EntityVelCmPerSec[i]).Size2D() < CarriedSpeed;
		// Does FM27 still report a held ball? Its middle or its lowest point, so half a radius up is right for both.
		const bool bAtHeight = FMath::Abs(InterpBallCurrPos.Z - static_cast<double>(BallZOffsetCm) - HeldHeightCm - 0.5 * BallRadius) < HeldHeightBand;
		bHeldAtHeight |= bAtHeight;
		if (bHeldAtHeight)
		{
			bHolds &= bAtHeight;
		}
		else	// he is still picking it up
		{
			const double Reach = FMath::Max(FVector::Dist(Left, Ball), FVector::Dist(Right, Ball));
			bHolds &= Now - HeldSinceSec < LiftSec && Reach < (HeldBallVelCm.Size() < TouchedSpeed ? ReachForBall : LiftReach);
		}
		if (bHolds)
		{
			const double Apart = FVector::Dist(Left, Right);
			HeldBallPosCm = 0.5 * (Left + Right);
			BothHands = 1.0;
			if (!EntityIsGoalkeeper[i])
			{
				bHolds = Apart < HandsOpen;
			}
			else if (Apart < OneHandFrom)
			{
				CarryingHand = 0;
			}
			else
			{
				// Before a kick out of the hand he carries the ball on the hand that is nearer to FM27's ball
				if (CarryingHand == 0)
				{
					CarryingHand = FVector::Dist2D(Left, Ball) < FVector::Dist2D(Right, Ball) ? 1 : 2;
					HandReachCm = -1.0e6;
				}
				const FVector Hand = CarryingHand == 1 ? Left : Right;
				BothHands = 1.0 - FMath::SmoothStep(OneHandFrom, HandsOpen, Apart);
				HeldBallPosCm = FMath::Lerp(Hand + FVector(0.0, 0.0, OnOpenHand), HeldBallPosCm, BothHands);
				const double Reach = (Hand - EntityActors[i]->GetActorLocation()) | EntityActors[i]->GetActorForwardVector();
				HandReachCm = FMath::Max(HandReachCm, Reach);
				bHolds = Apart < HandsOpen || Reach > HandReachCm - HandGoesBack;
			}
		}
		if (bHolds)
		{
			InHands = HeldFreshSec > 0.0 ? 1.0f : FMath::Min(1.0f, InHands + static_cast<float>(Dt / IntoHandsSec));
		}
		else
		{
			UE_LOG(LogFM27LiveBridge, Log, TEXT("[Held] %.2f person %d lets go: hands %.0f cm apart, %.0f cm beside FM27's ball, ball %.1f m/s, person %.1f m/s"), Now, i,
				FVector::Dist(Left, Right), FVector::Dist2D(0.5 * (Left + Right), Ball), HeldBallVelCm.Size2D() / 100.0, EntityVelCmPerSec[i].Size2D() / 100.0);
			BallHolder = INDEX_NONE;
		}
	}
	if (BallHolder == INDEX_NONE && InHands > 0.0f)
	{
		HeldBallPosCm += FVector(Ball.X - LastBall.X, Ball.Y - LastBall.Y, 0.0);
		InHands = FMath::Max(0.0f, InHands - static_cast<float>(Dt / (HeldBallVelCm.Size() < KickedSpeed ? FallSec : ThrownSec)));
	}
	if (InHands > 0.0f)
	{
		// Falls faster and faster on the way out, starts and stops softly on the way in
		const float Share = BallHolder != INDEX_NONE ? FMath::SmoothStep(0.0f, 1.0f, InHands) : 1.0f - FMath::Square(1.0f - InHands);
		BallActor->SetActorLocation(FMath::Lerp(Ball, HeldBallPosCm, static_cast<double>(Share)), false);
		if (BallHolder != INDEX_NONE)
		{
			HoldShown = static_cast<float>(static_cast<double>(Share) * BothHands);
			PutHandsOnBall(BallHolder, HoldShown);
		}
	}
	else if (InterpBallAppliedAlpha >= 1.0f)
	{
		BallActor->SetActorLocation(Ball, false);	// a ball that lies still is not moved by the interpolation again
	}
}
