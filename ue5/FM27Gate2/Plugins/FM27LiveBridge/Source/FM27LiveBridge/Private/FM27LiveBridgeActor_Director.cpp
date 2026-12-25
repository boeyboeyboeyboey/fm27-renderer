// More cameras for the match. A spidercam that floats behind the attack, over the pitch or a little outside the near touchline, a camera
// behind one player, and a TV director who shows the taker of a set piece and the shooter after a miss. He does not cut in open play.
#include "FM27LiveBridgeActor.h"

#include "CineCameraActor.h"
#include "HAL/IConsoleManager.h"

#include "FM27LiveBridgeActorInternal.h"

static TAutoConsoleVariable<int32> CVarFM27MoreCameras(
	TEXT("r.FM27.MoreCameras"), 1,
	TEXT("1 = the camera key and FM27's camera button also reach the spidercam and the player camera, 0 = they are left out."));

static TAutoConsoleVariable<int32> CVarFM27Director(
	TEXT("r.FM27.Director"), 1,
	TEXT("1 = the TV cameras show the taker of a set piece and the shooter after a miss, 2 = FM27's own camera too, 0 = never."));

/** Everything the two cameras and the director remember. Kept outside the actor, whose size is limited. Places in cm. */
struct FFM27MoreCameras
{
	// Spidercam
	bool    bSpiderFresh = true;
	double  SpiderSec = -1.0;			// play clock of its last picture
	FVector SpiderEye = FVector::ZeroVector;
	FVector SpiderVel = FVector::ZeroVector;
	double  SpiderYaw = 0.0;
	double  Side = 1.0;					// 1 looks towards +X, -1 towards -X, in between across the pitch
	double  SideVel = 0.0;
	double  Attack = 0.0;				// the end that is being attacked, as a sign
	double  AttackWaitSec = 0.0;

	// Player camera
	int32   Person = INDEX_NONE;
	int32   UniqueId = -1;
	bool    bPersonFresh = true;
	double  PersonSec = -1.0;
	FVector RawPos = FVector::ZeroVector;
	FVector Pos = FVector::ZeroVector;
	FVector Vel = FVector::ZeroVector;
	double  Yaw = 0.0;
	double  YawRate = 0.0;

	// Director, on the match clock
	double  LastSec = -1.0e9;
	double  JumpSec = -1.0e9;			// a new highlight began
	double  DeadSec = 0.0;				// how long the ball has been lying or held
	double  LastCutSec = -1.0e9;
	double  MissSec = -1.0e9;
	int32   MissPerson = INDEX_NONE;
	FVector BallCm = FVector::ZeroVector;
};

namespace FM27Bridge_Director
{
	// Spidercam. LaLiga's hangs 21 m high and flies up to 10 m/s. Lower here, so that the goal and the stand behind it are in the picture.
	constexpr double SpiderBackCm = 2400.0;
	constexpr double SpiderHeightCm = 1200.0;
	constexpr double SpiderAngleDeg = 55.0;			// away from looking straight across the pitch
	constexpr double SpiderHalfPictureCm = 720.0;	// half the height of the picture at the ball, a little closer than Broadcast TV
	constexpr double SpiderBallUp = 0.34;
	constexpr double SpiderCmPerSec = 1000.0;

	// Player camera
	constexpr double PersonBackCm = 750.0;
	constexpr double PersonShoulderCm = 130.0;		// to his right, or he would hide the ball he runs towards
	constexpr double PersonHeightCm = 330.0;
	constexpr double PersonTiltDeg = 11.0;
	constexpr double PersonTanHalfV = 0.384;		// 42 degrees
	constexpr double PersonTurnDegPerSec = 60.0;

	// Director
	constexpr double DeadBallSec = 0.8;
	constexpr double FreeKickSec = 2.5;		// away from the places of the other set pieces a ball also rests at somebody's feet in open play
	constexpr double BetweenCutsSec = 8.0;
	constexpr double MissWaitSec = 0.7;
	constexpr float MarkerSec = 0.4f;		// a hard shot counts for a moment as touched by whoever marks the shooter
	constexpr double GoalLineCm = 5250.0;

	/** Touchline, corner and goal line, goal area, penalty spot */
	bool IsSetPiecePlace(const FVector& Ball)
	{
		const double X = FMath::Abs(Ball.X), Y = FMath::Abs(Ball.Y);
		return Y > 3380.0 || X > 5230.0 || (X > 4630.0 && Y < 960.0) || (FMath::Abs(X - 4150.0) < 50.0 && Y < 50.0);
	}

	double DownToDeg(const FVector& Eye, const FVector& At, double HeightCm)
	{
		return FMath::RadiansToDegrees(FMath::Atan2(Eye.Z - HeightCm, FMath::Max(FVector::Dist2D(Eye, At), 100.0)));
	}
}
using namespace FM27BridgeInternal;
using namespace FM27Bridge_Director;

FFM27MoreCameras& AFM27LiveBridgeActor::GetMoreCameras()
{
	if (!MoreCameras.IsValid())
	{
		MoreCameras = MakeShared<FFM27MoreCameras>();
	}
	return *MoreCameras;
}

int32 AFM27LiveBridgeActor::GetCameraModeCount() const
{
	return CVarFM27MoreCameras.GetValueOnGameThread() != 0 ? 8 : 6;
}

/** The camera key has reached one of the two: from a new place, on whoever has the ball now. */
void AFM27LiveBridgeActor::StartMoreCameras()
{
	if (CameraMode == 6)
	{
		GetMoreCameras().bSpiderFresh = true;
	}
	else if (CameraMode == 7)
	{
		ChooseFollowedPlayer(0);
	}
}

void AFM27LiveBridgeActor::FollowOtherPlayer(int32 Step)
{
	if (CameraMode == 7 && Step != 0)
	{
		ChooseFollowedPlayer(Step);
	}
}

FString AFM27LiveBridgeActor::GetFollowedPlayerLabel() const
{
	const int32 Person = MoreCameras.IsValid() ? MoreCameras->Person : INDEX_NONE;
	if (Person != INDEX_NONE && Reader.HasValidMeta())
	{
		const FFM27MatchMetaBlock& Meta = Reader.GetCachedMeta();
		for (uint32 n = 0; n < FMath::Min(Meta.EntityDescriptorCount, FM27_MAX_ENTITIES); ++n)
		{
			if (Meta.Entities[n].EntityIndex == Person)
			{
				return FString::Printf(TEXT("Player Cam, number %d [C], other player [,] [.]"), Meta.Entities[n].ShirtNumber);
			}
		}
	}
	return TEXT("Player Cam [C]");
}

/** Which goal a team defends: -1 or 1 along X, 0 = not known. The goalkeeper stands in front of it. */
double AFM27LiveBridgeActor::GetOwnGoalSide(int32 Team) const
{
	for (int32 i = 0; i < FM27_MAX_ENTITIES; ++i)
	{
		FVector At, Forward;
		if (EntityIsGoalkeeper[i] && EntityTeams[i] == Team && EntityKinds[i] == EFM27EntityKindCode::Player && GetDrawnPerson(i, At, Forward) && FMath::Abs(At.X) > 1500.0)
		{
			return FMath::Sign(At.X);
		}
	}
	return 0.0;
}

void AFM27LiveBridgeActor::UpdateSpidercam(const FVector& BallPosCm, float DeltaTime)
{
	FFM27MoreCameras& C = GetMoreCameras();
	const double Dt = FMath::Clamp(PlaySec - C.SpiderSec, 0.0, 0.1);
	const bool bJump = !bHasSmoothTarget || FVector::Dist2D(BallPosCm, SmoothTargetCm) > TvCutDistanceCm;
	const bool bFresh = C.bSpiderFresh || bJump || PlaySec - C.SpiderSec > 0.5;
	C.SpiderSec = PlaySec;
	FollowBall(BallPosCm, DeltaTime, 950.0);

	// Whoever has the ball for a second attacks. The camera then swings round, past the view across the pitch.
	const double Attack = -GetOwnGoalSide(BallTeam);
	C.AttackWaitSec = (Attack != 0.0 && Attack != C.Attack) ? C.AttackWaitSec + Dt : 0.0;
	if (Attack != 0.0 && (bFresh || C.Attack == 0.0 || C.AttackWaitSec > 1.0))
	{
		C.Attack = Attack;
	}
	const double WantedSide = C.Attack != 0.0 ? C.Attack : 1.0;
	C.SideVel += (1.44 * (WantedSide - C.Side) - 2.4 * C.SideVel) * Dt;
	C.Side = bFresh ? WantedSide : C.Side + C.SideVel * Dt;
	C.SideVel = bFresh ? 0.0 : C.SideVel;

	// Behind the ball and to the side of the main stand. Where the end of the pitch leaves no room behind, more from the side,
	// and closer at the near touchline.
	const FVector2D Ball(FMath::Clamp(SmoothTargetCm.X, -5000.0, 5000.0), FMath::Clamp(SmoothTargetCm.Y, -3400.0, 3400.0));
	const double Angle = FMath::DegreesToRadians(90.0 - C.Side * SpiderAngleDeg);
	const double RoomX = FMath::Max(5900.0 + (C.Side >= 0.0 ? Ball.X : -Ball.X), 0.0);
	const double Along = FMath::Min(FMath::Abs(FMath::Cos(Angle)), RoomX / SpiderBackCm) * (C.Side >= 0.0 ? 1.0 : -1.0);
	const double Across = FMath::Sqrt(FMath::Max(1.0 - Along * Along, 0.0));
	const double Back = FMath::Clamp((Ball.Y + 4600.0) / FMath::Max(Across, 0.05), 1000.0, SpiderBackCm);
	const FVector Wanted(Ball.X - Back * Along, Ball.Y - Back * Across, SpiderHeightCm + 0.3 * (SpiderBackCm - Back));
	const double WantedYaw = FMath::RadiansToDegrees(FMath::Atan2(Across, Along));
	if (bFresh)
	{
		C.SpiderEye = Wanted;
		C.SpiderVel = FVector::ZeroVector;
	}
	C.SpiderVel += (2.56 * (Wanted - C.SpiderEye) - 3.2 * C.SpiderVel) * Dt;
	const double Lag = FVector::Dist(Wanted, C.SpiderEye);
	C.SpiderVel = C.SpiderVel.GetClampedToMaxSize(SpiderCmPerSec + FMath::Clamp(Lag - 800.0, 0.0, 1200.0));	// faster only when it falls behind
	C.SpiderEye += C.SpiderVel * Dt;

	const FVector2D ToBall(SmoothTargetCm.X - C.SpiderEye.X, SmoothTargetCm.Y - C.SpiderEye.Y);
	const double Yaw = WantedYaw + FMath::Clamp(FMath::FindDeltaAngleDegrees(WantedYaw, FMath::RadiansToDegrees(FMath::Atan2(ToBall.Y, ToBall.X))), -60.0, 60.0);
	C.SpiderYaw = bFresh ? Yaw : C.SpiderYaw + (1.0 - FMath::Exp(-6.0 * Dt)) * FMath::FindDeltaAngleDegrees(C.SpiderYaw, Yaw);
	C.bSpiderFresh = false;

	const double TanHalfV = FMath::Min(SpiderHalfPictureCm / FMath::Max(FMath::Sqrt(ToBall.SizeSquared() + FMath::Square(C.SpiderEye.Z)), 100.0), 0.55);
	double Tilt = TiltForScreenHeight(DownToDeg(C.SpiderEye, SmoothTargetCm, 0.0), SpiderBallUp, TanHalfV);
	const double HighBall = TiltForScreenHeight(DownToDeg(C.SpiderEye, SmoothTargetCm, SmoothBallHeightCm), 0.92, TanHalfV);
	Tilt = FMath::Min(Tilt, FMath::Max(HighBall, Tilt - 14.0));
	PlaceShotCamera(C.SpiderEye, FRotator(-Tilt, C.SpiderYaw, 0.0), TanHalfV, 0.0);
	if (bFresh)
	{
		NotifyCameraCut();
	}
}

/** The next player (1), the one before (-1), or whoever has the ball (0) for the player camera. */
void AFM27LiveBridgeActor::ChooseFollowedPlayer(int32 Step)
{
	FFM27MoreCameras& C = GetMoreCameras();
	const auto CanFollow = [this](int32 i)
	{
		FVector At, Forward;
		return GetDrawnPerson(i, At, Forward) && EntityKinds[i] == EFM27EntityKindCode::Player && FMath::Abs(At.X) < 5600.0 && FMath::Abs(At.Y) < 3800.0;
	};
	int32 Chosen = INDEX_NONE;
	if (Step != 0 && C.Person != INDEX_NONE)
	{
		for (int32 n = 1; n <= FM27_MAX_ENTITIES && Chosen == INDEX_NONE; ++n)
		{
			const int32 i = ((C.Person + n * Step) % FM27_MAX_ENTITIES + FM27_MAX_ENTITIES) % FM27_MAX_ENTITIES;
			Chosen = CanFollow(i) ? i : INDEX_NONE;
		}
	}
	else
	{
		// A goalkeeper is only seen through his own net: he can be chosen, but is not the first.
		const auto IsOutfield = [&](int32 i) { return CanFollow(i) && !EntityIsGoalkeeper[i]; };
		Chosen = IsOutfield(BallCarrier) ? BallCarrier : IsOutfield(LastBallCarrier) ? LastBallCarrier : INDEX_NONE;
		double Nearest = 1.0e12;
		for (int32 i = 0; i < FM27_MAX_ENTITIES && !CanFollow(Chosen); ++i)
		{
			FVector At, Forward;
			if (IsOutfield(i) && GetDrawnPerson(i, At, Forward) && FVector::DistSquared2D(At, LatestBallPosCm) < Nearest)
			{
				Nearest = FVector::DistSquared2D(At, LatestBallPosCm);
				C.Person = i;
			}
		}
		Chosen = CanFollow(Chosen) ? Chosen : Nearest < 1.0e12 ? C.Person : INDEX_NONE;
	}
	if (Chosen != INDEX_NONE)
	{
		C.Person = Chosen;
		C.UniqueId = EntityLastUniqueIds[Chosen];
		C.bPersonFresh = true;
		UE_LOG(LogFM27LiveBridge, Log, TEXT("[Camera] follows person %d"), Chosen);
	}
}

/** Behind one player, looking past him at the ball. False if there is nobody to follow. */
bool AFM27LiveBridgeActor::UpdatePlayerCamera(const FVector& BallPosCm)
{
	FFM27MoreCameras& C = GetMoreCameras();
	FVector At, Forward;
	if (C.Person != INDEX_NONE && EntityLastUniqueIds[C.Person] != C.UniqueId)
	{
		// The same man may have another place in a new match
		C.Person = INDEX_NONE;
		for (int32 i = 0; i < FM27_MAX_ENTITIES && C.UniqueId > 0; ++i)
		{
			C.Person = EntityLastUniqueIds[i] == C.UniqueId ? i : C.Person;
		}
	}
	if (C.Person != INDEX_NONE && !GetDrawnPerson(C.Person, At, Forward) && !C.bPersonFresh && PlaySec - C.PersonSec < 0.5)
	{
		return true;	// gone for a moment: the camera waits where it is
	}
	if (C.Person == INDEX_NONE || !GetDrawnPerson(C.Person, At, Forward))
	{
		ChooseFollowedPlayer(0);
		if (C.Person == INDEX_NONE || !GetDrawnPerson(C.Person, At, Forward))
		{
			return false;
		}
	}
	const double Dt = FMath::Clamp(PlaySec - C.PersonSec, 0.0, 0.1);
	const bool bFresh = C.bPersonFresh || PlaySec - C.PersonSec > 0.5 || FVector::Dist2D(At, C.RawPos) > 300.0;
	C.PersonSec = PlaySec;
	if (bFresh)
	{
		C.Pos = At;
		C.Vel = FVector::ZeroVector;
		C.YawRate = 0.0;
	}
	else if (Dt > 1.0e-4)
	{
		C.Vel += (1.0 - FMath::Exp(-5.0 * Dt)) * ((At - C.RawPos) / Dt - C.Vel);
		C.Pos += (1.0 - FMath::Exp(-6.0 * Dt)) * (At + C.Vel / 6.0 - C.Pos);
	}
	C.RawPos = At;

	// Far from the ball he is seen against the ball, with the ball at his feet against the goal he attacks and where he runs.
	const FVector2D ToBall(BallPosCm.X - At.X, BallPosCm.Y - At.Y);
	const double OwnGoal = GetOwnGoalSide(EntityTeams[C.Person]);
	const FVector2D Goal = (FVector2D((OwnGoal != 0.0 ? -OwnGoal : 1.0) * GoalLineCm, 0.0) - FVector2D(At.X, At.Y)).GetSafeNormal();
	const double Speed = C.Vel.Size2D();
	const FVector2D Run = FVector2D(C.Vel.X, C.Vel.Y) / FMath::Max(Speed, 1.0) * FMath::Min(Speed / 400.0, 1.0);
	const double Far = FMath::SmoothStep(200.0, 800.0, ToBall.Size());
	const FVector2D Way = FMath::Lerp((Goal + 0.4 * Run).GetSafeNormal(), ToBall.GetSafeNormal(), Far);
	const double WantedYaw = Way.Size() > 0.05 ? FMath::RadiansToDegrees(FMath::Atan2(Way.Y, Way.X)) : C.Yaw;
	if (bFresh)
	{
		C.Yaw = WantedYaw;
	}
	double Turn = FMath::FindDeltaAngleDegrees(C.Yaw, WantedYaw);
	if (C.YawRate * Turn < 0.0 && FMath::Abs(Turn) > 170.0)
	{
		Turn -= FMath::Sign(Turn) * 360.0;	// goes on turning the way it already turns
	}
	C.YawRate += (1.0 - FMath::Exp(-6.0 * Dt)) * (FMath::Clamp(1.3 * Turn, -PersonTurnDegPerSec, PersonTurnDegPerSec) - C.YawRate);
	C.Yaw = FRotator::NormalizeAxis(C.Yaw + C.YawRate * Dt);
	C.bPersonFresh = false;

	const FVector Look = FRotator(0.0, C.Yaw, 0.0).Vector();
	const FVector Behind = C.Pos - Look * PersonBackCm + FVector(-Look.Y, Look.X, 0.0) * PersonShoulderCm;
	FVector Eye(FMath::Clamp(Behind.X, -5700.0, 5700.0), FMath::Clamp(Behind.Y, -3900.0, 3900.0), 0.0);
	const double Missing = FMath::Max(PersonBackCm - FVector::Dist2D(Eye, C.Pos), 0.0);		// no room behind him: from higher up
	Eye.Z = PersonHeightCm + 0.5 * Missing;
	const double HighBall = TiltForScreenHeight(DownToDeg(Eye, BallPosCm, BallPosCm.Z), 0.92, PersonTanHalfV);
	const double Tilt = FMath::Max(FMath::Min(PersonTiltDeg + 0.04 * Missing, HighBall), 1.0);
	PlaceShotCamera(Eye, FRotator(-Tilt, C.Yaw, 0.0), PersonTanHalfV, 0.0);
	SmoothTargetCm = FVector(At.X, At.Y, 100.0);		// the grass blades grow around him
	bHasSmoothTarget = true;
	if (bFresh)
	{
		NotifyCameraCut();
	}
	return true;
}

/** Watches the ball, once per picture on the match clock, and cuts if the match camera has the picture (bMayCut). */
void AFM27LiveBridgeActor::UpdateDirector(const FFM27FrameSlot& Slot, double NowSec, bool bMayCut)
{
	FFM27MoreCameras& C = GetMoreCameras();
	const double Dt = NowSec - C.LastSec;
	const bool bJump = Dt < -0.05 || Dt > 0.6;
	C.LastSec = NowSec;
	const FVector Ball = LatestBallPosCm;
	const FVector Before = C.BallCm;
	C.BallCm = Ball;
	if ((Slot.FrameFlags & EFM27FrameFlags::BallValid) == 0u || (Slot.FrameFlags & EFM27FrameFlags::IsPaused) != 0u)
	{
		C.DeadSec = 0.0;
		C.MissPerson = INDEX_NONE;
		return;
	}
	if (bJump)
	{
		C.JumpSec = NowSec;
		C.DeadSec = 0.0;
		C.MissPerson = INDEX_NONE;
		C.LastCutSec = -1.0e9;
	}
	const bool bStill = !bJump && HeadsBallVelCm.Size() < 30.0;
	C.DeadSec = bStill ? C.DeadSec + FMath::Clamp(Dt, 0.0, 0.1) : 0.0;
	if (!bMayCut)
	{
		C.MissPerson = INDEX_NONE;
		return;
	}
	const bool bAtLine = FMath::Abs(Ball.Y) > 3380.0 || FMath::Abs(Ball.X) > 5230.0;

	// A miss: a hard ball over the goal line beside or above the goal. An attacker had it last, or only the goalkeeper touched it after him.
	if (!bJump && FMath::Abs(Before.X) <= GoalLineCm && FMath::Abs(Ball.X) > GoalLineCm && FMath::Abs(Ball.Y) < 2000.0
		&& (FMath::Abs(Ball.Y) > 377.0 || Ball.Z > 250.0) && HeadsBallVelCm.Size() > 800.0)
	{
		for (int32 Team = 0; Team < 2; ++Team)
		{
			const int32 Other = LastCarrierOfTeam[1 - Team];
			const bool bLast = LastCarrierSec[Team] >= LastCarrierSec[1 - Team] - MarkerSec || (Other != INDEX_NONE && EntityIsGoalkeeper[Other]);
			if (bLast && GetOwnGoalSide(Team) == -FMath::Sign(Ball.X) && NowSec - LastCarrierSec[Team] < 3.0 && LastCarrierSec[Team] <= NowSec + 0.2)
			{
				C.MissPerson = LastCarrierOfTeam[Team];
				C.MissSec = NowSec;
			}
		}
	}
	if (C.MissPerson != INDEX_NONE && NowSec - C.MissSec > MissWaitSec)
	{
		if (FMath::Abs(Ball.X) > GoalLineCm && StartDirectedShot(EFM27Shot::Reaction, C.MissPerson, NowSec))
		{
			C.LastCutSec = NowSec;
		}
		C.MissPerson = INDEX_NONE;
		return;
	}

	// A set piece: the ball lies still or is held, and somebody stands ready beside it.
	const bool bHighlightBegins = NowSec - C.JumpSec < 0.05 && bAtLine && Ball.Z < 40.0;	// no wide picture first that would only flash up
	if (!bHighlightBegins && (C.DeadSec < (IsSetPiecePlace(Ball) ? DeadBallSec : FreeKickSec) || NowSec - C.LastCutSec < BetweenCutsSec))
	{
		return;
	}
	if ((!bAtLine && Ball.Z > 40.0) || Ball.Size2D() < 60.0)
	{
		return;		// the goalkeeper holds it, or it is the kick-off
	}
	int32 Taker = INDEX_NONE;
	double Nearest = 260.0;
	for (int32 i = 0; i < FM27_MAX_ENTITIES; ++i)
	{
		FVector At, Forward;
		if (EntityKinds[i] == EFM27EntityKindCode::Player && GetDrawnPerson(i, At, Forward) && FVector::Dist2D(At, Ball) < Nearest)
		{
			Nearest = FVector::Dist2D(At, Ball);
			Taker = i;
		}
	}
	if (Taker != INDEX_NONE && StartDirectedShot(EFM27Shot::Taker, Taker, NowSec))
	{
		C.LastCutSec = NowSec;
	}
}

bool AFM27LiveBridgeActor::StartDirectedShot(EFM27Shot Kind, int32 Person, double NowSec)
{
	FVector At, Forward;
	if (!GetDrawnPerson(Person, At, Forward))
	{
		return false;
	}
	const int64 Generation = MatchShot.Generation;
	MatchShot = FFM27MatchShot();
	MatchShot.Generation = Generation;
	MatchShot.Person = Person;
	MatchShot.Side = EntityTeams[Person];
	MatchShot.LastSec = NowSec;
	MatchShot.PosCm = At;
	MatchShot.Forward = Forward;
	MatchShot.HeightCm = 0.0;
	StartMatchShot(Kind, NowSec);
	return true;
}

/** Whether the set piece is still waiting: the ball has not moved and its taker has not begun his run. */
bool AFM27LiveBridgeActor::IsTakerWaiting() const
{
	const FFM27MatchShot& S = MatchShot;
	const FVector ToBall = LatestBallPosCm - S.PosCm;
	const bool bInHands = ToBall.Size2D() < 60.0 && FMath::Abs(LatestBallPosCm.Y) > 3380.0;	// a throw-in: the ball is picked up and lifted
	const bool bRunsUp = ToBall.Size2D() > 60.0 && FVector::DotProduct(S.VelCm, ToBall.GetSafeNormal2D()) > 100.0;
	return !bRunsUp && (bInHands || HeadsBallVelCm.Size() < 100.0);
}

int32 AFM27LiveBridgeActor::GetDirectorLevel() const
{
	return CVarFM27Director.GetValueOnGameThread();
}
