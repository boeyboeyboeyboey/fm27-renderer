// Camera shots of our own for moments of a match. After a goal the TV cameras cut to the scorer, to the stadium board and to his
// celebration, then back. Before the kick-off they show the stadium until the ball is played. The shots of the TV director (misses and set
// pieces, chosen in _Director) are filmed here too.
#include "FM27LiveBridgeActor.h"

#include "Camera/PlayerCameraManager.h"
#include "CineCameraActor.h"
#include "CineCameraComponent.h"
#include "Engine/StaticMeshActor.h"
#include "Engine/World.h"
#include "GameFramework/PlayerController.h"
#include "HAL/IConsoleManager.h"

#include "FM27LiveBridgeActorInternal.h"

static TAutoConsoleVariable<int32> CVarFM27MatchShots(
	TEXT("r.FM27.MatchShots"), 1,
	TEXT("1 = the TV cameras cut to the scorer and the stadium board after a goal and show the stadium before the kick-off, 2 = FM27's own camera too, 0 = never."));

namespace FM27Bridge_Shots
{
	// Seconds on the match clock
	constexpr double GoalWaitSec = 1.6;		// the TV camera still shows the ball in the net
	constexpr double RunShortestSec = 2.5;
	constexpr double RunLongestSec = 5.0;	// the board shows the goal for ten seconds
	constexpr double StandSec = 3.2;
	constexpr double BoardSec = 2.6;
	constexpr double OpeningSec = 6.0;
	constexpr double IntroBoardSec = 2.8;
	constexpr double IntroShortestSec = 0.8;	// or it would only flash up when the ball is played
	constexpr double SweepSec = 5.0;
	constexpr double SweepRadiusCm = 480.0;	// inside the centre circle, only the two who kick off are nearer
	constexpr double SweepEyeCm = 45.0;
	constexpr double SweepTurnDeg = 38.0;
	constexpr double BreakShotSec = 9.0;
	constexpr double ReactionShortestSec = 1.2;
	constexpr double ReactionSec = 3.0;
	constexpr double TakerShortestSec = 0.7;	// or it would only flash up
	constexpr double TakerSec = 3.0;

	constexpr double RunHeightCm = 280.0;	// height of the picture at the player
	constexpr double StandHeightCm = 200.0;
	constexpr double ReactionHeightCm = 150.0;	// from the thighs up
	constexpr double TakerHeightCm = 270.0;		// whole, with the ball on the ground
	constexpr double ThrowHeightCm = 185.0;		// from the hips up, with the ball over his head
	constexpr double RunDistanceCm = 850.0;
	constexpr double StandDistanceCm = 650.0;
	constexpr double EyeHeightCm = 100.0;		// the stand is behind the players from the hip up, not the grass
	constexpr double MostExtraHeightCm = 30.0;	// for team mates who come close
	constexpr double BlockedSec = 0.5;

	// Where a camera may stand: the pitch and a little around it, never in the boards, the stands or a goal.
	FVector2D KeepOnPitch(const FVector2D& P)
	{
		FVector2D Q(FMath::Clamp(P.X, -5420.0, 5420.0), FMath::Clamp(P.Y, -3560.0, 3560.0));
		if (FMath::Abs(Q.X) > 5180.0 && FMath::Abs(Q.Y) < 460.0)
		{
			Q.X = FMath::Sign(Q.X) * 5180.0;
		}
		return Q;
	}

	double Ease(double T)
	{
		T = FMath::Clamp(T, 0.0, 1.0);
		return T * T * (3.0 - 2.0 * T);
	}
}
using namespace FM27Bridge_Shots;

double AFM27LiveBridgeActor::GetDrawnMatchSec() const
{
	return FMath::Lerp(static_cast<double>(NetPrevMatchTime), static_cast<double>(NetCurrMatchTime), GetBlendAlpha());
}

// Where a person is in this picture. False if he is not drawn.
bool AFM27LiveBridgeActor::GetDrawnPerson(int32 Index, FVector& OutPosCm, FVector& OutForward) const
{
	if (bReplayOn)
	{
		return GetReplayPerson(Index, OutPosCm, OutForward);
	}
	if (!EntityInterpCurr.IsValidIndex(Index) || !EntityInterpPrev.IsValidIndex(Index) || !EntityInterpCurr[Index].bValid || !EntityInterpPrev[Index].bValid
		|| !EntityActors.IsValidIndex(Index) || !IsValid(EntityActors[Index]) || EntityActors[Index]->IsHidden())
	{
		return false;
	}
	const FFM27InterpPose& P = EntityInterpPrev[Index];
	const FFM27InterpPose& C = EntityInterpCurr[Index];
	OutPosCm = FMath::Lerp(P.RootPosCm, C.RootPosCm, GetBlendAlpha());
	OutForward = C.RootRot.GetForwardVector().GetSafeNormal2D();
	return true;
}

void AFM27LiveBridgeActor::NotifyCameraCut()
{
	const UWorld* World = GetWorld();
	APlayerController* PC = World && World->IsGameWorld() ? World->GetFirstPlayerController() : nullptr;
	if (PC && PC->PlayerCameraManager)
	{
		PC->PlayerCameraManager->SetGameCameraCutThisFrame();	// no motion blur and no smoothing across the cut
	}
}

void AFM27LiveBridgeActor::BeginGoalShots(int32 ScoringSide)
{
	const UWorld* World = GetWorld();
	if (!World || !World->IsGameWorld() || ScoringSide < 0 || ScoringSide > 1)
	{
		return;
	}
	const int32 Person = FindScorer(ScoringSide);
	if (Person == INDEX_NONE)
	{
		return;
	}
	EndMatchShot();	// the shots of the goal before
	MatchShot = FFM27MatchShot();
	MatchShot.Kind = EFM27Shot::Wait;
	MatchShot.Side = ScoringSide;
	MatchShot.Person = Person;
	MatchShot.StartSec = NetCurrMatchTime;
	MatchShot.LastSec = NetCurrMatchTime;
	UE_LOG(LogFM27LiveBridge, Log, TEXT("[Shots] goal, last on the ball for the scoring team: person %d"), Person);
}

void AFM27LiveBridgeActor::EndMatchShot()
{
	if (MatchShot.Kind != EFM27Shot::None && MatchShot.Kind != EFM27Shot::Wait)
	{
		NotifyCameraCut();
		bHasSmoothTarget = false;	// the TV camera starts at the ball
		UE_LOG(LogFM27LiveBridge, Log, TEXT("[Shots] back to the match camera"));
	}
	MatchShot.Kind = EFM27Shot::None;
}

void AFM27LiveBridgeActor::StartMatchShot(EFM27Shot Kind, double NowSec)
{
	FFM27MatchShot& S = MatchShot;
	S.Kind = Kind;
	S.StartSec = NowSec;
	S.bFresh = true;
	S.Recuts = 0;
	S.BlockedSec = 0.0;
	S.Screen = INDEX_NONE;
	if (Kind == EFM27Shot::Board)
	{
		// The largest board that looks at the pitch
		double Best = 0.0;
		for (int32 i = 0; i < StadiumScreenActors.Num(); ++i)
		{
			const AStaticMeshActor* Screen = StadiumScreenActors[i];
			if (!IsValid(Screen))
			{
				continue;
			}
			const FVector ToPitch = (-Screen->GetActorLocation()).GetSafeNormal2D();
			const double Facing = FMath::Abs(FVector::DotProduct(Screen->GetActorUpVector().GetSafeNormal2D(), ToPitch));
			const double Value = Facing * Screen->GetActorScale3D().X;
			if (Facing > 0.5 && Value > Best)
			{
				Best = Value;
				S.Screen = i;
			}
		}
		Kind = S.Screen != INDEX_NONE ? EFM27Shot::Board : S.bIntro ? EFM27Shot::Sweep : EFM27Shot::Stand;
		S.Kind = Kind;
	}
	if (Kind != EFM27Shot::Board && Kind != EFM27Shot::Opening && Kind != EFM27Shot::Sweep && Kind != EFM27Shot::Break)
	{
		ChooseShotSide(Kind == EFM27Shot::Run);
	}
	NotifyCameraCut();
	UE_LOG(LogFM27LiveBridge, Log, TEXT("[Shots] %s"), Kind == EFM27Shot::Run ? TEXT("scorer runs") : Kind == EFM27Shot::Stand ? TEXT("scorer celebrates")
		: Kind == EFM27Shot::Board ? TEXT("stadium board") : Kind == EFM27Shot::Reaction ? TEXT("shooter after a miss")
		: Kind == EFM27Shot::Taker ? TEXT("taker of a set piece") : Kind == EFM27Shot::Sweep ? TEXT("players before the kick-off")
		: Kind == EFM27Shot::Break ? TEXT("stadium in the break") : TEXT("stadium before the kick-off"));
}

// Whether somebody stands between the camera and the player. Whoever embraces him does not count.
bool AFM27LiveBridgeActor::IsInTheWay(int32 Index, const FVector& EyeCm, const FVector& PersonCm, double GapCm) const
{
	FVector Other, OtherForward;
	return Index != MatchShot.Person && GetDrawnPerson(Index, Other, OtherForward) && FVector::Dist2D(Other, PersonCm) > 110.0
		&& FMath::PointDistToSegment(FVector(Other.X, Other.Y, 0.0), FVector(EyeCm.X, EyeCm.Y, 0.0), FVector(PersonCm.X, PersonCm.Y, 0.0)) < GapCm;
}

// From which side the player is seen: his front if possible, with room for the camera and nobody in between.
void AFM27LiveBridgeActor::ChooseShotSide(bool bRuns)
{
	FFM27MatchShot& S = MatchShot;
	const FVector Front = (bRuns && S.VelCm.Size2D() > 100.0) ? S.VelCm.GetSafeNormal2D() : S.Forward;
	const double Distance = (bRuns || S.Kind == EFM27Shot::Taker) ? RunDistanceCm : StandDistanceCm;
	const FVector Later = S.PosCm + (bRuns ? S.VelCm * 3.0 : FVector::ZeroVector);
	double Best = -1.0e9;
	for (const double Angle : { 20.0, -20.0, 40.0, -40.0, 60.0, -60.0, 80.0, -80.0, 105.0, -105.0, 140.0, -140.0 })
	{
		const FVector Dir = Front.RotateAngleAxis(Angle, FVector::UpVector);
		double Score = FMath::Cos(FMath::DegreesToRadians(Angle));
		for (const FVector& At : { S.PosCm, Later })
		{
			const FVector2D Person(At.X, At.Y);
			const FVector2D Cam = KeepOnPitch(Person + FVector2D(Dir.X, Dir.Y) * Distance);
			const double Room = FVector2D::Distance(Cam, Person);
			Score -= 0.35 * FMath::Max(0.0, 0.8 * Distance - Room) / 100.0;
			Score -= 0.5 * (1.0 - FVector2D::DotProduct((Cam - Person).GetSafeNormal(), FVector2D(Dir.X, Dir.Y)));
		}
		const FVector2D Cam = KeepOnPitch(FVector2D(S.PosCm.X, S.PosCm.Y) + FVector2D(Dir.X, Dir.Y) * Distance);
		for (int32 i = 0; i < EntityActors.Num(); ++i)
		{
			Score -= IsInTheWay(i, FVector(Cam, 0.0), S.PosCm, 70.0) ? 0.6 : 0.0;
		}
		if (Score > Best)
		{
			Best = Score;
			S.Dir = Dir;
		}
	}
}

/** An arc around the ball with nobody close to the camera. False if there is none. */
bool AFM27LiveBridgeActor::ChooseSweep()
{
	double Best = 160.0;
	bool bFound = false;
	for (int32 Step = 0; Step < 24; ++Step)
	{
		const FVector From = FVector::ForwardVector.RotateAngleAxis(15.0 * Step, FVector::UpVector);
		double Room = 1.0e9;
		for (int32 i = 0; i < EntityActors.Num(); ++i)
		{
			FVector At, Forward;
			for (int32 Part = 0; GetDrawnPerson(i, At, Forward) && Part <= 4; ++Part)
			{
				const FVector Eye = From.RotateAngleAxis(SweepTurnDeg * 0.25 * Part, FVector::UpVector) * SweepRadiusCm;
				Room = FMath::Min(Room, FMath::PointDistToSegment(FVector(At.X, At.Y, 0.0), Eye, Eye * 0.4));	// nobody between it and the two at the ball either
			}
		}
		if (Room > Best)
		{
			Best = Room;
			MatchShot.Dir = From;
			bFound = true;
		}
	}
	return bFound;
}

/** Places the camera for the running shot. False when the match camera has the picture. */
bool AFM27LiveBridgeActor::UpdateMatchShot(const FFM27FrameSlot& Slot)
{
	FFM27MatchShot& S = MatchShot;
	UCineCameraComponent* CamComp = BroadcastCamera ? BroadcastCamera->GetCineCameraComponent() : nullptr;
	const UWorld* World = GetWorld();
	if (Slot.FrameSeq == 0ULL)
	{
		return false;	// the camera is only refreshed, there is no match
	}
	// The free camera, the player camera and the manager's view are never interrupted.
	const auto MayCut = [&](int32 Allowed)
	{
		return CamComp && World && World->IsGameWorld() && CameraMode != 2 && CameraMode != 7 && CameraMode != 8 && Allowed >= (CameraMode == 1 ? 2 : 1)
			&& (Slot.FrameFlags & EFM27FrameFlags::IsReplay) == 0u;
	};
	const bool bMayCut = MayCut(CVarFM27MatchShots.GetValueOnGameThread());
	const double Now = GetDrawnMatchSec();

	if (S.Kind != EFM27Shot::None && S.Generation >= 0 && S.Generation != Slot.MatchGeneration)
	{
		EndMatchShot();	// a new match has begun
	}
	S.Generation = Slot.MatchGeneration;

	// The stadium, while the ball waits on the spot for the first time
	const bool bBallOnSpot = (Slot.FrameFlags & EFM27FrameFlags::BallValid) != 0u && LatestBallPosCm.Size2D() < 40.0 && LatestBallPosCm.Z < 40.0;
	if (OpeningGeneration != Slot.MatchGeneration)
	{
		const bool bBeforeKickOff = Slot.ClockMinutes == 0 && Slot.ClockSeconds <= 2;
		if (!bBeforeKickOff)
		{
			OpeningGeneration = Slot.MatchGeneration;
		}
		else if (bMayCut && bBallOnSpot && S.Kind == EFM27Shot::None)
		{
			OpeningGeneration = Slot.MatchGeneration;
			S = FFM27MatchShot();
			S.Generation = Slot.MatchGeneration;
			S.LastSec = Now;
			StartMatchShot(EFM27Shot::Opening, Now);
		}
	}
	if (PlaySec - BreakShotWantedSec < 0.5)
	{
		BreakShotWantedSec = -1.0e9;
		if (bMayCut)
		{
			EndMatchShot();
			S = FFM27MatchShot();
			S.Generation = Slot.MatchGeneration;
			S.LastSec = Now;
			S.LastPlaySec = PlaySec;
			StartMatchShot(EFM27Shot::Break, Now);
		}
	}
	if (S.Kind != EFM27Shot::None && (Now < S.LastSec - 0.5 || Now > S.LastSec + 0.6))
	{
		EndMatchShot();	// the match jumped
	}
	const bool bDirectorMayCut = MayCut(GetDirectorLevel());
	UpdateDirector(Slot, Now, S.Kind == EFM27Shot::None && bDirectorMayCut);
	if (S.Kind == EFM27Shot::None)
	{
		return false;
	}
	const bool bDirected = S.Kind == EFM27Shot::Reaction || S.Kind == EFM27Shot::Taker;
	if (!(bDirected ? bDirectorMayCut : bMayCut) || CameraMode != (S.CameraMode < 0 ? CameraMode : S.CameraMode))
	{
		EndMatchShot();
		return false;
	}
	S.CameraMode = CameraMode;
	const double Dt = FMath::Clamp(Now - S.LastSec, 0.0, 0.1);
	S.LastSec = Now;
	const double T = Now - S.StartSec;

	if (S.Kind == EFM27Shot::Opening)
	{
		if (!bBallOnSpot)
		{
			EndMatchShot();
			return false;
		}
		if (T > OpeningSec && !AreMatchTitlesOn())
		{
			EndMatchShot();
			return false;
		}
		if (T > OpeningSec)
		{
			S.bIntro = true;		// still waiting: the board, then the players
			StartMatchShot(EFM27Shot::Board, Now);
			if (S.Kind == EFM27Shot::Sweep && !ChooseSweep())
			{
				EndMatchShot();
			}
			return S.Kind != EFM27Shot::None && UpdateMatchShot(Slot);
		}
		// Above the pitch there is room in every stadium.
		const double A = Ease(T / OpeningSec);
		const FVector Eye = FMath::Lerp(FVector(-4300.0, -2800.0, 2300.0), FVector(-3300.0, -2150.0, 1200.0), A);
		const FVector Look = FMath::Lerp(FVector(4200.0, 3600.0, 1500.0), FVector(0.0, 0.0, 100.0), A);
		PlaceShotCamera(Eye, (Look - Eye).Rotation(), 0.42, 0.0);
		return true;
	}

	if (S.Kind == EFM27Shot::Break)
	{
		// Real time: the match clock may stand still. Back from the pitch up to the stands.
		const double Real = PlaySec - S.LastPlaySec;
		if (Real > BreakShotSec)
		{
			EndMatchShot();
			return false;
		}
		const double A = Ease(Real / BreakShotSec);
		const FVector Eye = FMath::Lerp(FVector(3000.0, -2100.0, 900.0), FVector(4300.0, -2800.0, 2200.0), A);
		const FVector Look = FMath::Lerp(FVector(-600.0, 300.0, 100.0), FVector(-3800.0, 3000.0, 1100.0), A);
		PlaceShotCamera(Eye, (Look - Eye).Rotation(), 0.42, 0.0);
		return true;
	}
	if (S.bIntro && ((!bBallOnSpot && T > IntroShortestSec) || (S.Kind == EFM27Shot::Board && T > IntroBoardSec) || (S.Kind == EFM27Shot::Sweep && T > SweepSec)))
	{
		const bool bNext = bBallOnSpot && S.Kind == EFM27Shot::Board && ChooseSweep();
		if (!bNext)
		{
			EndMatchShot();
			return false;
		}
		StartMatchShot(EFM27Shot::Sweep, Now);
	}
	if (S.Kind == EFM27Shot::Sweep)
	{
		const double Turn = SweepTurnDeg * (Now - S.StartSec) / SweepSec;
		const FVector Eye = S.Dir.RotateAngleAxis(Turn, FVector::UpVector) * SweepRadiusCm + FVector(0.0, 0.0, SweepEyeCm);
		PlaceShotCamera(Eye, (FVector(0.0, 0.0, 84.0) - Eye).Rotation(), 0.21, SweepRadiusCm);
		return true;
	}

	FVector Pos = FVector::ZeroVector, Forward = FVector::ForwardVector;
	if (!S.bIntro && !GetDrawnPerson(S.Person, Pos, Forward))
	{
		EndMatchShot();
		return false;
	}
	if (S.PosCm.IsZero())
	{
		S.PosCm = Pos;
		S.Forward = Forward;
	}
	if (Dt > 1.0e-4)
	{
		S.VelCm += (1.0 - FMath::Exp(-5.0 * Dt)) * ((Pos - S.PosCm) / Dt - S.VelCm);
		S.Forward = (S.Forward + (1.0 - FMath::Exp(-4.0 * Dt)) * (Forward - S.Forward)).GetSafeNormal2D();
		S.PosCm = Pos;
	}
	const double Speed = S.VelCm.Size2D();
	switch (S.Kind)
	{
	case EFM27Shot::Wait:
		if (T < GoalWaitSec)
		{
			return false;
		}
		StartMatchShot(Speed > 150.0 ? EFM27Shot::Run : EFM27Shot::Stand, Now);
		break;
	case EFM27Shot::Run:
		S.AwaySec = FVector::DotProduct(S.Forward, S.Dir) < -0.1 ? S.AwaySec + Dt : 0.0;
		if (T > RunLongestSec || (T > RunShortestSec && Speed < 120.0) || (T > 1.0 && S.AwaySec > 0.25))	// he stops, or turns his back
		{
			// The board celebrates goals of the home team only.
			StartMatchShot((StadiumScreenActors.IsEmpty() || S.Side != 0) ? EFM27Shot::Stand : EFM27Shot::Board, Now);
		}
		break;
	case EFM27Shot::Board:
		if (T > BoardSec && !S.bIntro)
		{
			StartMatchShot(EFM27Shot::Stand, Now);
		}
		break;
	case EFM27Shot::Stand:
		if (T > StandSec)
		{
			EndMatchShot();
		}
		break;
	case EFM27Shot::Reaction:
		S.AwaySec = FVector::DotProduct(S.Forward, S.Dir) < -0.1 ? S.AwaySec + Dt : 0.0;
		if (T > ReactionSec || (T > ReactionShortestSec && S.AwaySec > 0.25) || (FMath::Abs(LatestBallPosCm.X) < 5200.0 && HeadsBallVelCm.Size() > 300.0))	// it is played again
		{
			EndMatchShot();
		}
		break;
	case EFM27Shot::Taker:
		if (T > TakerSec || (T > TakerShortestSec && !IsTakerWaiting()))
		{
			EndMatchShot();
		}
		break;
	default:
		break;
	}
	if (S.Kind == EFM27Shot::None)
	{
		return false;
	}

	const double ShotSec = Now - S.StartSec;
	if (S.Kind == EFM27Shot::Board)
	{
		const AStaticMeshActor* Screen = StadiumScreenActors.IsValidIndex(S.Screen) ? StadiumScreenActors[S.Screen].Get() : nullptr;
		if (!IsValid(Screen))
		{
			EndMatchShot();
			return false;
		}
		// Whole and readable, a third of the picture wide, above the middle, with the stand below it
		const FVector At = Screen->GetActorLocation();
		const double WidthCm = 100.0 * Screen->GetActorScale3D().X;
		FVector Normal = Screen->GetActorUpVector().GetSafeNormal2D();
		Normal *= FVector::DotProduct(Normal, -At) < 0.0 ? -1.0 : 1.0;
		const FVector2D Eye2 = KeepOnPitch(FVector2D(At.X, At.Y) + FVector2D(Normal.X, Normal.Y) * FMath::Clamp(WidthCm * 3.0, 3500.0, 9000.0));
		const FVector Eye(Eye2, 260.0);
		const double Away = FMath::Max(FVector::Dist(Eye, At), 100.0);
		const double Share = S.bIntro ? 0.26 : 0.33;		// before the kick-off with the whole stand and the edge of the pitch
		const double TanHalfV = FMath::Clamp(WidthCm / (Share * 2.0 * Away) * 9.0 / 16.0, 0.12, 0.5) * (1.0 - 0.02 * ShotSec);
		FRotator Rot = (At - Eye).Rotation();
		Rot.Pitch -= FMath::RadiansToDegrees(FMath::Atan((S.bIntro ? 0.60 : 0.42) * TanHalfV));
		PlaceShotCamera(Eye, Rot, TanHalfV, 0.0);
		return true;
	}

	// One person: a camera on the grass that moves along with him
	const bool bRuns = S.Kind == EFM27Shot::Run;
	bool bBlocked = false;
	for (int32 i = 0; i < EntityActors.Num() && !S.bFresh; ++i)
	{
		bBlocked = bBlocked || IsInTheWay(i, S.EyeCm, Pos, 35.0);
	}
	S.BlockedSec = bBlocked ? S.BlockedSec + Dt : 0.0;
	if (S.BlockedSec > BlockedSec && !bDirected && S.Recuts < 2 && ShotSec > 1.0 && ShotSec < (bRuns ? RunLongestSec : StandSec) - 1.0)
	{
		const FVector Before = S.Dir;
		ChooseShotSide(bRuns);
		S.BlockedSec = 0.0;
		if (FVector::DotProduct(Before, S.Dir) < 0.85)	// a cut to nearly the same picture would look like a fault
		{
			++S.Recuts;
			S.bFresh = true;
			NotifyCameraCut();
			UE_LOG(LogFM27LiveBridge, Log, TEXT("[Shots] somebody in the way, another side"));
		}
	}
	const FVector2D Wanted2 = KeepOnPitch(FVector2D(Pos.X, Pos.Y) + FVector2D(S.Dir.X, S.Dir.Y) * ((bRuns || S.Kind == EFM27Shot::Taker) ? RunDistanceCm : StandDistanceCm));
	const FVector WantedEye(Wanted2, EyeHeightCm);
	double Extra = 0.0;
	FVector Middle = Pos;
	double Weight = 1.0;
	for (int32 i = 0; i < EntityActors.Num() && !bDirected; ++i)
	{
		FVector Other, OtherForward;
		if (i != S.Person && EntityKinds[i] == EFM27EntityKindCode::Player && EntityTeams[i] == EntityTeams[S.Person] && GetDrawnPerson(i, Other, OtherForward))
		{
			// Team mates who come close move the picture a little and widen it, without a jump when they arrive.
			const double Near = FMath::Clamp((450.0 - FVector::Dist2D(Other, Pos)) / 250.0, 0.0, 1.0);
			Middle += 0.35 * Near * (Other - Pos);
			Weight += 0.35 * Near;
			Extra += 14.0 * Near;
		}
	}
	double Height = (bRuns ? RunHeightCm : StandHeightCm) + FMath::Min(Extra, MostExtraHeightCm);
	double LookHeightCm = bRuns ? 98.0 : 112.0;
	if (S.Kind == EFM27Shot::Reaction)
	{
		Height = ReactionHeightCm;
		LookHeightCm = 125.0;
	}
	else if (S.Kind == EFM27Shot::Taker)
	{
		const bool bBallUp = LatestBallPosCm.Z > 60.0;
		Height = bBallUp ? ThrowHeightCm : TakerHeightCm;
		LookHeightCm = FMath::GetMappedRangeValueClamped(FVector2D(ThrowHeightCm, TakerHeightCm), FVector2D(145.0, 92.0), S.bFresh ? Height : S.HeightCm);
		Middle += ((bBallUp || !IsTakerWaiting()) ? 0.0 : 0.4) * FVector(LatestBallPosCm.X - Pos.X, LatestBallPosCm.Y - Pos.Y, 0.0);
	}
	const FVector WantedLook(FVector2D(Pos.X, Pos.Y) + FVector2D(Middle.X - Pos.X, Middle.Y - Pos.Y) / Weight, LookHeightCm);
	if (S.bFresh)
	{
		S.EyeCm = WantedEye;
		S.LookCm = WantedLook;
		S.HeightCm = Height;
		S.LastPlaySec = PlaySec;
		S.bFresh = false;
	}
	const double Real = FMath::Clamp(PlaySec - S.LastPlaySec, 0.0, 0.1);
	S.LastPlaySec = PlaySec;
	const FVector2D Lead2 = KeepOnPitch(Wanted2 + FVector2D(S.VelCm.X, S.VelCm.Y) / 3.0);	// keeps up with a runner without falling behind
	S.EyeCm += (1.0 - FMath::Exp(-3.0 * Real)) * (FVector(Lead2, EyeHeightCm) - S.EyeCm);
	S.LookCm += (1.0 - FMath::Exp(-7.0 * Real)) * (WantedLook + FVector(S.VelCm.X, S.VelCm.Y, 0.0) / 7.0 - S.LookCm);
	S.HeightCm += (1.0 - FMath::Exp(-1.5 * Real)) * (Height - S.HeightCm);
	const double Away = FMath::Max(FVector::Dist(S.EyeCm, S.LookCm), 150.0);
	const double TanHalfV = 0.5 * S.HeightCm / Away;
	FRotator Rot = (S.LookCm - S.EyeCm).Rotation();
	// Carried on a shoulder
	const double Sway = FMath::RadiansToDegrees(TanHalfV) * 0.011;
	Rot.Yaw += Sway * (FMath::Sin(4.1 * PlaySec) + 0.6 * FMath::Sin(8.3 * PlaySec + 1.0));
	Rot.Pitch += Sway * (FMath::Sin(4.9 * PlaySec + 2.0) + 0.6 * FMath::Sin(7.1 * PlaySec));
	PlaceShotCamera(S.EyeCm, Rot, TanHalfV, FVector::Dist(S.EyeCm, Pos + FVector(0.0, 0.0, 120.0)));
	return true;
}

// FocusCm 0 = everything sharp
void AFM27LiveBridgeActor::PlaceShotCamera(const FVector& EyeCm, const FRotator& Rot, double TanHalfV, double FocusCm)
{
	UCineCameraComponent* CamComp = BroadcastCamera->GetCineCameraComponent();
	BroadcastCamera->SetActorLocationAndRotation(EyeCm, Rot, false);
	CamComp->SetCurrentFocalLength(static_cast<float>(0.5 * CamComp->Filmback.SensorHeight / FMath::Max(TanHalfV, 0.01)));
	if (FocusCm > 0.0)
	{
		CamComp->FocusSettings.FocusMethod = ECameraFocusMethod::Manual;
		CamComp->FocusSettings.ManualFocusDistance = static_cast<float>(FocusCm);
		CamComp->CurrentAperture = 2.0f;
	}
	LastPrecipCamLoc = EyeCm;
	LastPrecipCamFwd = Rot.Vector();
	RestoreHiddenNearSideStadiumComps();
	UpdateStadiumRoofCutawayMpc(false);
}
