// The replay of the last half minute: pause, slow motion, back and forth, and a camera that goes anywhere. It plays the tape (FM27Replay.h)
// over the match. The match goes on underneath, unseen, so score, mud and marks in the grass are right when the replay ends.
#include "FM27LiveBridgeActor.h"

#include "CineCameraActor.h"
#include "CineCameraComponent.h"
#include "Components/InstancedStaticMeshComponent.h"
#include "Engine/StaticMeshActor.h"
#include "Engine/World.h"
#include "HAL/IConsoleManager.h"

#include "FM27LiveBridgeActorInternal.h"
#include "FM27Replay.h"
#include "FM27TvGraphic.h"

using namespace FM27TvGraphic;

static TAutoConsoleVariable<int32> CVarFM27Replay(
	TEXT("r.FM27.Replay"), 1,
	TEXT("1 = the last 30 seconds can be played again (key I), 0 = no replay and no memory for it. Can be changed during a match."));

static TAutoConsoleVariable<int32> CVarFM27ReplayLog(
	TEXT("r.FM27.ReplayLog"), 0,
	TEXT("1 = writes the time on the tape and the place of the ball to the log for every picture, in the match and in the replay."));

namespace FM27Bridge_Replay
{
	constexpr double CutSec = 1.0 / 60.0;			// how much tape a cut takes
	constexpr double ShortestStepSec = 0.011;		// FM27 can send more frames than anybody sees
	constexpr double ShortestBallStepSec = 0.007;
	constexpr int32  MostFrames = 2760;				// 30 s at the shortest step
	constexpr int32  MostBalls = 4400;
	constexpr int32  MostNets = 1000;				// each, 30 kB: 20 s of a net that never stops moving
	constexpr double JumpCm = 120.0;				// from one frame to the next: he was put there
	constexpr double FirstViewSec = 10.0;
	constexpr double ShortestTapeSec = 1.0;
	constexpr double HoldsKeySec = 0.25;

	constexpr double NearestCm = 120.0;
	constexpr double FarthestCm = 4500.0;
	constexpr double BallAwayCm = 1000.0;
	constexpr double PersonAwayCm = 820.0;
	constexpr double StartUpDeg = 9.0;
	constexpr float  StartFocalMm = 50.0f;
	constexpr double LowestEyeCm = 25.0;
	constexpr double PersonLookCm = 78.0;			// a little low, the bar covers the bottom of the picture
	constexpr double RoomX = 5420.0;				// between the goals' nets and the boards
	constexpr double RoomY = 3560.0;
}
using namespace FM27Bridge_Replay;

FFM27Replay& AFM27LiveBridgeActor::GetReplay()
{
	if (!Replay.IsValid())
	{
		Replay = MakeShared<FFM27Replay>();
	}
	return *Replay;
}

bool AFM27LiveBridgeActor::IsReplayWanted() const
{
	const UWorld* World = GetWorld();
	return World && World->IsGameWorld() && CVarFM27Replay.GetValueOnGameThread() != 0;
}

float AFM27LiveBridgeActor::GetReplayStep() const
{
	return bReplayOn ? static_cast<float>(FMath::Min(FMath::Abs(Replay->StepSec), 0.1)) : 0.0f;
}

// ---------------------------------------------------------------------------- the tape

/** Every new match frame, after everybody has his pose. */
void AFM27LiveBridgeActor::RecordReplayFrame(const FFM27FrameSlot& Slot, float MatchDt, bool bCut)
{
	if (!IsReplayWanted())
	{
		return;
	}
	FFM27Replay& R = GetReplay();
	if (bReplayOn)
	{
		R.bGap = true;		// the tape waits: what happens during a replay is not on it
		return;
	}
	if (R.Frames.Items.Num() == 0)
	{
		R.Frames.Init(MostFrames);
		R.Balls.Init(MostBalls);
		R.Nets[0].Init(MostNets);
		R.Nets[1].Init(MostNets);
	}
	const bool bJumped = bCut || R.bGap;
	R.bGap = false;
	R.FromSec = R.ToSec;
	R.ToSec += bJumped ? CutSec : FMath::Clamp(static_cast<double>(MatchDt), 0.0, 0.6);
	R.bToCut = bJumped;
	bool bGoal = false;
	if ((Slot.FrameFlags & EFM27FrameFlags::IsReplay) == 0u)
	{
		const int32 Goals = FMath::Max<int32>(Slot.HomeGoals, 0) + FMath::Max<int32>(Slot.AwayGoals, 0);
		bGoal = R.Goals >= 0 && Goals == R.Goals + 1;
		R.Goals = Goals;
	}
	if (bJumped)
	{
		R.bBallCut = true;
		R.bNetRests[0] = false;
		R.bNetRests[1] = false;
	}
	else if (!bGoal && R.Frames.Count > 0 && R.ToSec - R.Frames.Last().Sec < ShortestStepSec)
	{
		return;
	}

	FFM27Replay::FFrame& F = R.Frames.Push();
	F.Sec = R.ToSec;
	F.bCut = bJumped;
	F.bGoal = bGoal;
	F.Minute = Slot.ClockMinutes;
	F.Second = Slot.ClockSeconds;
	F.bCamera = (Slot.FrameFlags & EFM27FrameFlags::CameraValid) != 0u;
	F.Camera = Slot.Camera;
	ReadStands(F.Stands);
	F.People.Reset();
	for (int32 i = 0; i < EntityInterpCurr.Num(); ++i)
	{
		const FFM27InterpPose& Pose = EntityInterpCurr[i];
		if (!Pose.bValid || !EntityActors.IsValidIndex(i) || !IsValid(EntityActors[i]) || EntityActors[i]->IsHidden())
		{
			continue;
		}
		FFM27Replay::FPerson& P = F.People.AddDefaulted_GetRef();
		P.Index = static_cast<uint8>(i);
		P.bFemale = Pose.bFemaleRig;
		P.Scale = Pose.UeScale;
		P.Root = FVector3f(Pose.RootPosCm);
		P.Rot = FQuat4f(Pose.RootRot);
		P.Pelvis = FVector3f(Pose.Local[1].GetTranslation());
		for (int32 b = 0; b < FM27_MANNY_BODY_BONE_COUNT; ++b)
		{
			P.Local[b] = FQuat4f(Pose.Local[b].GetRotation());
			R.LocalPos[i][b] = FVector3f(Pose.Local[b].GetTranslation());
		}
	}
	R.Frames.DropBefore(R.ToSec - TapeSec);
}

/** Every picture of the match, after ball, hands and nets are in their place. */
void AFM27LiveBridgeActor::RecordReplayPicture()
{
	if (Replay.IsValid() && !IsReplayWanted())
	{
		EndReplay();	// switched off, perhaps in the middle of it
		Replay.Reset();
	}
	if (bReplayOn || !Replay.IsValid() || Replay->Frames.Count == 0 || !bHasLastSlot)
	{
		return;
	}
	FFM27Replay& R = *Replay;
	const double Sec = R.bToCut ? R.ToSec : FMath::Lerp(R.FromSec, R.ToSec, GetBlendAlpha());
	const bool bBall = IsValid(BallActor);
	if (R.bBallCut || R.Balls.Count == 0 || Sec - R.Balls.Last().Sec > ShortestBallStepSec)
	{
		FFM27Replay::FBall& B = R.Balls.Push();
		B.Sec = Sec;
		B.bCut = R.bBallCut;
		B.bShown = bBall && !BallActor->IsHidden();
		B.Pos = bBall ? FVector3f(BallActor->GetActorLocation()) : FVector3f::ZeroVector;
		B.Rot = bBall ? FQuat4f(BallActor->GetActorQuat()) : FQuat4f::Identity;
		B.Hold = HoldShown;
		B.Holder = BallHolder;
		R.bBallCut = false;
		R.Balls.DropBefore(R.ToSec - TapeSec);
	}
	for (int32 g = 0; g < 2; ++g)
	{
		RecordReplayNet(g, Sec);
		if (R.Nets[g].Count > 0)
		{
			R.Nets[g].DropBefore(R.ToSec - TapeSec);
		}
	}
	if (CVarFM27ReplayLog.GetValueOnGameThread() != 0 && bBall)
	{
		const FVector P = BallActor->GetActorLocation();
		UE_LOG(LogFM27LiveBridge, Log, TEXT("[Tape] live %.4f ball %.1f %.1f %.1f"), Sec, P.X, P.Y, P.Z);
	}
}

/** Another match, or none: what is on the tape no longer belongs to the people on the pitch. */
void AFM27LiveBridgeActor::ForgetReplay()
{
	if (Replay.IsValid())
	{
		EndReplay();
		FFM27Replay& R = *Replay;
		R.Frames.Count = 0;
		R.Balls.Count = 0;
		R.Nets[0].Count = 0;
		R.Nets[1].Count = 0;
		R.bGap = true;
		R.Goals = -1;
	}
}

// ---------------------------------------------------------------------------- playing it

void AFM27LiveBridgeActor::StartReplay()
{
	if (bReplayOn || !IsReplayWanted() || !Replay.IsValid() || Replay->Frames.Count < 2 || !IsValid(BroadcastCamera)
		|| Replay->Frames.Last().Sec - Replay->Frames[0].Sec < ShortestTapeSec)
	{
		return;
	}
	EndMatchShot();
	FFM27Replay& R = *Replay;
	R.LiveCameraMode = CameraMode;
	R.LiveFreeLoc = FreeCamLoc;
	R.LiveFreeRot = FreeCamRot;
	R.LiveFreeFocal = FreeCamFocalMm;
	for (int32 i = 0; i < FM27_MAX_ENTITIES; ++i)
	{
		R.bLiveHidden[i] = !EntityActors.IsValidIndex(i) || !IsValid(EntityActors[i]) || EntityActors[i]->IsHidden();
	}
	R.bLiveBallHidden = !IsValid(BallActor) || BallActor->IsHidden();
	R.Prev.SetNum(FM27_MAX_ENTITIES);
	R.Curr.SetNum(FM27_MAX_ENTITIES);
	if (!R.Slot.IsValid())
	{
		R.Slot = MakeUnique<FFM27FrameSlot>();
		FMemory::Memzero(R.Slot.Get(), sizeof(FFM27FrameSlot));
	}
	if (!R.Font.IsValid())
	{
		R.Font.Reset(LoadObject<UFont>(nullptr, TEXT("/Engine/EngineFonts/Roboto.Roboto")));
	}
	R.StartSec = FMath::Max(R.Frames.Last().Sec - FirstViewSec, R.Frames[0].Sec);
	R.Sec = R.StartSec;
	R.StepSec = 0.0;
	R.NextStepSec = 0.0;
	R.bPlays = true;
	R.Speed = NormalSpeed;
	R.Wind = 0.0f;
	R.WindSec = 0.0;
	R.bBar = true;
	R.bNextJump = true;
	R.FrameA = INDEX_NONE;
	R.FrameB = INDEX_NONE;
	R.ShownNet[0] = INDEX_NONE;
	R.ShownNet[1] = INDEX_NONE;

	// Around the ball, from the side the picture is seen from now
	const FVector FromBall = BroadcastCamera->GetActorLocation() - LatestBallPosCm;
	R.Cam = FFM27Replay::ECam::Orbit;
	R.Target = INDEX_NONE;
	R.YawDeg = FMath::RadiansToDegrees(FMath::Atan2(FromBall.Y, FromBall.X));
	R.UpDeg = StartUpDeg;
	R.AwayCm = BallAwayCm;
	R.FocalMm = StartFocalMm;
	R.Move = FVector::ZeroVector;
	R.Keys = FVector::ZeroVector;
	R.Mouse = FVector2D::ZeroVector;
	R.Wheel = 0.0f;
	R.bCamFresh = true;
	bReplayOn = true;
	ClearTurfDebris();
	BreathParticles.Reset();
	ForgetBreath();
	ForgetWaterSpray();
	if (IsValid(BreathVaporISM) && bBreathHadInstances)
	{
		BreathVaporISM->ClearInstances();
		bBreathHadInstances = false;
	}
	UE_LOG(LogFM27LiveBridge, Log, TEXT("[Replay] on, %.1f s and %d frames on the tape"), R.Frames.Last().Sec - R.Frames[0].Sec, R.Frames.Count);
}

void AFM27LiveBridgeActor::EndReplay()
{
	if (!bReplayOn)
	{
		return;
	}
	ShowLivePeople();
	EndPhoto();
	bReplayOn = false;
	FFM27Replay& R = *Replay;
	R.Photo.SaveIn = 0;
	R.bGap = true;
	CameraMode = R.LiveCameraMode;
	bUseFM27LiveCamera = (CameraMode == 1);
	FreeCamLoc = R.LiveFreeLoc;
	FreeCamRot = R.LiveFreeRot;
	FreeCamFocalMm = R.LiveFreeFocal;
	bHasSmoothTarget = false;
	for (float& Applied : EntityInterpAppliedAlpha)
	{
		Applied = -1.0f;	// the poses of the match again
	}
	InterpBallAppliedAlpha = -1.0f;
	RestoreLiveNets();
	ResetCornerFlags();
	UpdateCrowdShaderParams();
	LastBoardKey = 0;
	NotifyCameraCut();
	RefreshCurrentCamera();
	UE_LOG(LogFM27LiveBridge, Log, TEXT("[Replay] off"));
}

void AFM27LiveBridgeActor::ReadStands(FFM27Stands& Out) const
{
	Out.bGoal = bGoalReactionActive;
	Out.Event = ActiveBoardEventMode;
	Out.Side = BoardEventSide;
	Out.EventSec = ActiveBoardEventTimer;
	Out.Moods = FIntPoint(HomeCrowdMood, AwayCrowdMood);
	Out.MoodsFrom = MoodRampFrom;
	Out.Ramp = CrowdMoodRamp;
	Out.RampSec = CrowdMoodRampSec;
	Out.Home = BoardHomeScore;
	Out.Away = BoardAwayScore;
	Out.Minute = BoardClockMin;
	Out.Second = BoardClockSec;
	Out.Added = BoardAddedMin;
	Out.Break = BoardBreak;
}

void AFM27LiveBridgeActor::SetStands(const FFM27Stands& In)
{
	bGoalReactionActive = In.bGoal;
	ActiveBoardEventMode = In.Event;
	BoardEventSide = In.Side;
	ActiveBoardEventTimer = In.EventSec;
	HomeCrowdMood = In.Moods.X;
	AwayCrowdMood = In.Moods.Y;
	MoodRampFrom = In.MoodsFrom;
	CrowdMoodRamp = In.Ramp;
	CrowdMoodRampSec = In.RampSec;
	BoardHomeScore = In.Home;
	BoardAwayScore = In.Away;
	BoardClockMin = In.Minute;
	BoardClockSec = In.Second;
	BoardAddedMin = In.Added;
	BoardBreak = In.Break;
}

/** Rain, fans and boards go as slowly as the replay and show its moment. Those of the match are put back afterwards and go on unseen.
	Clods of grass and breath of the match are not drawn. */
void AFM27LiveBridgeActor::TickReplayStands(float LiveDt)
{
	const FFM27Replay& R = *Replay;
	const float ReplayDt = GetReplayStep();
	TurfDebrisParticles.Reset();
	TurfMistParticles.Reset();
	ForgetWaterSpray();
	UpdateWeatherParticles(ReplayDt, LastPrecipCamLoc);
	if (ReplayDt > 0.0f && R.FrameA != INDEX_NONE)
	{
		FFM27Stands Live;
		ReadStands(Live);
		SetStands(R.Frames[R.FrameA].Stands);
		UpdateCrowdAtmosphere(ReplayDt);
		UpdateReactiveStadiumSystems(ReplayDt);
		UpdateCrowdShaderParams();
		SetStands(Live);
	}
	else
	{
		UpdateCrowdPeople();		// the picture stands still: no motion blur on the fans' hands
	}
	if (ActiveBoardEventMode != 0)
	{
		ActiveBoardEventTimer += LiveDt;
	}
	CrowdMoodRamp = FMath::Min(1.0f, CrowdMoodRamp + LiveDt / FMath::Max(CrowdMoodRampSec, 0.1f));
}

/** Who is on the pitch in the match, not in the replay. Before the match goes on by a frame. */
void AFM27LiveBridgeActor::ShowLivePeople()
{
	const FFM27Replay& R = *Replay;
	for (int32 i = 0; i < EntityActors.Num() && i < FM27_MAX_ENTITIES; ++i)
	{
		if (IsValid(EntityActors[i]) && EntityActors[i]->IsHidden() != R.bLiveHidden[i])
		{
			EntityActors[i]->SetActorHiddenInGame(R.bLiveHidden[i]);
		}
	}
	if (IsValid(BallActor) && BallActor->IsHidden() != R.bLiveBallHidden)
	{
		BallActor->SetActorHiddenInGame(R.bLiveBallHidden);
	}
}

void AFM27LiveBridgeActor::SetReplayTime(double Sec)
{
	FFM27Replay& R = *Replay;
	const double Old = R.Sec;
	R.Sec = FMath::Clamp(Sec, R.Frames[0].Sec, R.Frames.Last().Sec);
	R.NextStepSec += R.Sec - Old;
	const int32 A = R.Frames.Find(FMath::Min(Old, R.Sec));
	const int32 B = R.Frames.Find(FMath::Max(Old, R.Sec));
	for (int32 k = A + 1; k <= B; ++k)
	{
		R.bNextJump |= R.Frames[k].bCut;
	}
	R.bNextJump |= FMath::Abs(R.Sec - Old) > 0.5;
}

void AFM27LiveBridgeActor::ReplayAction(EFM27ReplayAction Action)
{
	if (Action == EFM27ReplayAction::Toggle)
	{
		if (bReplayOn)
		{
			EndReplay();
		}
		else
		{
			StartReplay();
		}
		return;
	}
	if (!bReplayOn || PhotoAction(Action))
	{
		return;
	}
	FFM27Replay& R = *Replay;
	switch (Action)
	{
	case EFM27ReplayAction::PlayPause:
		R.bPlays = !R.bPlays;
		if (R.bPlays && R.Sec >= R.Frames.Last().Sec - 0.02)
		{
			SetReplayTime(R.StartSec);	// at the end: once more
		}
		break;
	case EFM27ReplayAction::StepBack:
	case EFM27ReplayAction::StepForward:
	{
		R.bPlays = false;
		const int32 k = R.Frames.Find(R.Sec);
		const bool bBack = Action == EFM27ReplayAction::StepBack;
		const int32 To = bBack ? (R.Sec > R.Frames[k].Sec + 1.0e-4 ? k : k - 1) : k + 1;
		SetReplayTime(R.Frames[FMath::Clamp(To, 0, R.Frames.Count - 1)].Sec);
		break;
	}
	case EFM27ReplayAction::Slower:
	case EFM27ReplayAction::Faster:
		R.Speed = FMath::Clamp(R.Speed + (Action == EFM27ReplayAction::Faster ? 1 : -1), 0, static_cast<int32>(UE_ARRAY_COUNT(Speeds)) - 1);
		break;
	case EFM27ReplayAction::NextCamera:
		if (R.Cam == FFM27Replay::ECam::Orbit)
		{
			R.Cam = FFM27Replay::ECam::Free;	// from where it is
		}
		else
		{
			R.Cam = R.Cam == FFM27Replay::ECam::Free ? FFM27Replay::ECam::Match : FFM27Replay::ECam::Orbit;
			R.bCamFresh = true;
		}
		break;
	case EFM27ReplayAction::PreviousTarget:
	case EFM27ReplayAction::NextTarget:
		ChooseReplayTarget(Action == EFM27ReplayAction::NextTarget ? 1 : -1);
		break;
	case EFM27ReplayAction::HideBar:
		R.bBar = !R.bBar;
		break;
	case EFM27ReplayAction::ResetPhoto:		// outside the photo mode: the camera
		R.Cam = FFM27Replay::ECam::Orbit;
		R.UpDeg = StartUpDeg;
		R.AwayCm = R.Target == INDEX_NONE ? BallAwayCm : PersonAwayCm;
		R.FocalMm = StartFocalMm;
		R.bCamFresh = true;
		break;
	default:
		break;
	}
}

void AFM27LiveBridgeActor::SteerReplay(const FVector& Keys, const FVector2D& MouseDeg, float Wheel, float Wind, float Value, bool bFast)
{
	if (bReplayOn)
	{
		FFM27Replay& R = *Replay;
		R.Keys = Keys;
		R.Mouse += MouseDeg;
		R.Wheel += Wheel;
		R.Wind = Wind;
		R.Photo.Value = Value;
		R.bFast = bFast;
	}
}

/** Once per picture, instead of the poses of the match */
void AFM27LiveBridgeActor::TickReplay(float RealDt)
{
	FFM27Replay& R = *Replay;
	const double Dt = FMath::Clamp(static_cast<double>(RealDt), 0.0, 0.1);
	for (int32 i = 0; i < EntityActors.Num() && i < FM27_MAX_ENTITIES; ++i)
	{
		R.bLiveHidden[i] = !IsValid(EntityActors[i]) || EntityActors[i]->IsHidden();
	}
	R.bLiveBallHidden = !IsValid(BallActor) || BallActor->IsHidden();

	// Keys of the UE5 window or buttons in FM27's panel. A tap goes one frame on, holding it winds.
	const uint32 Held = CameraControls.FreeCamButtons;
	const float Wind = R.Photo.bOn ? 0.0f : R.Wind != 0.0f ? R.Wind : ((Held & EFM27FreeCamButton::WindForward) ? 1.0f : 0.0f) - ((Held & EFM27FreeCamButton::WindBack) ? 1.0f : 0.0f);
	if (Wind == 0.0f)
	{
		R.WindSec = 0.0;
	}
	else if (R.WindSec == 0.0)
	{
		ReplayAction(Wind > 0.0f ? EFM27ReplayAction::StepForward : EFM27ReplayAction::StepBack);
		R.WindSec = 1.0e-6;
	}
	else
	{
		R.WindSec += Dt;
		if (R.WindSec > HoldsKeySec)
		{
			SetReplayTime(R.Sec + Wind * (R.bFast ? 4.0 : 1.0) * Dt);
		}
	}
	if (R.bPlays && Wind == 0.0f)
	{
		SetReplayTime(R.Sec + Speeds[R.Speed] * Dt);
		R.bPlays = R.Sec < R.Frames.Last().Sec;
	}
	R.StepSec = R.NextStepSec;
	R.NextStepSec = 0.0;
	R.bJump = R.bNextJump;
	R.bNextJump = false;
	R.ClothSec += FMath::Min(FMath::Abs(R.StepSec), 0.1);
	if (R.bJump)
	{
		ResetCornerFlags();
		NotifyCameraCut();
	}
	DrawReplayWorld();
	UpdateReplayCamera(static_cast<float>(Dt));
	if (CVarFM27ReplayLog.GetValueOnGameThread() != 0)
	{
		const FVector E = BroadcastCamera->GetActorLocation();
		UE_LOG(LogFM27LiveBridge, Log, TEXT("[Tape] replay %.4f ball %.1f %.1f %.1f eye %.1f %.1f %.1f"), R.Sec, R.BallPosCm.X, R.BallPosCm.Y, R.BallPosCm.Z, E.X, E.Y, E.Z);
	}
}

static void Unpack(const FFM27Replay& R, const FFM27Replay::FFrame& Frame, TArray<FFM27InterpPose>& Out)
{
	for (FFM27InterpPose& Pose : Out)
	{
		Pose.bValid = false;
	}
	for (const FFM27Replay::FPerson& P : Frame.People)
	{
		FFM27InterpPose& Pose = Out[P.Index];
		Pose.bValid = true;
		Pose.bFemaleRig = P.bFemale;
		Pose.UeScale = P.Scale;
		Pose.RootPosCm = FVector(P.Root);
		Pose.RootRot = FQuat(P.Rot);
		for (int32 b = 0; b < FM27_MANNY_BODY_BONE_COUNT; ++b)
		{
			Pose.Local[b] = FTransform(FQuat(P.Local[b]), FVector(b == 1 ? P.Pelvis : R.LocalPos[P.Index][b]));
		}
	}
}

void AFM27LiveBridgeActor::DrawReplayWorld()
{
	FFM27Replay& R = *Replay;
	const int32 A = R.Frames.Find(R.Sec);
	const bool bHold = A + 1 >= R.Frames.Count || R.Frames[A + 1].bCut;
	const int32 B = bHold ? A : A + 1;
	R.Alpha = bHold ? 0.0 : FMath::Clamp((R.Sec - R.Frames[A].Sec) / FMath::Max(R.Frames[B].Sec - R.Frames[A].Sec, 1.0e-4), 0.0, 1.0);
	if (A != R.FrameA || B != R.FrameB)
	{
		Unpack(R, R.Frames[A], R.Prev);
		Unpack(R, R.Frames[B], R.Curr);
		for (int32 i = 0; i < FM27_MAX_ENTITIES; ++i)
		{
			if (R.Prev[i].bValid && (!R.Curr[i].bValid || FVector::Dist(R.Prev[i].RootPosCm, R.Curr[i].RootPosCm) > JumpCm))
			{
				R.Curr[i] = R.Prev[i];
			}
		}
		R.FrameA = A;
		R.FrameB = B;
	}
	for (int32 i = 0; i < EntityActors.Num() && i < FM27_MAX_ENTITIES; ++i)
	{
		if (IsValid(EntityActors[i]) && EntityActors[i]->IsHidden() == R.Prev[i].bValid)
		{
			EntityActors[i]->SetActorHiddenInGame(!R.Prev[i].bValid);
		}
		EntityInterpAppliedAlpha[i] = -1.0f;	// the match has just put him somewhere else
	}
	BlendPoses(R.Prev, R.Curr, R.Alpha);

	const int32 k = R.Balls.Find(R.Sec);
	if (k == INDEX_NONE || !IsValid(BallActor))
	{
		return;
	}
	const FFM27Replay::FBall& From = R.Balls[k];
	const FFM27Replay::FBall& To = k + 1 < R.Balls.Count && !R.Balls[k + 1].bCut ? R.Balls[k + 1] : From;
	const float T = To.Sec > From.Sec ? static_cast<float>(FMath::Clamp((R.Sec - From.Sec) / (To.Sec - From.Sec), 0.0, 1.0)) : 0.0f;
	R.BallPosCm = FVector(FMath::Lerp(From.Pos, To.Pos, T));
	if (BallActor->IsHidden() == From.bShown)
	{
		BallActor->SetActorHiddenInGame(!From.bShown);
	}
	BallActor->SetActorLocationAndRotation(R.BallPosCm, FQuat(FQuat4f::Slerp(From.Rot, To.Rot, T)), false);
	if (From.Holder != INDEX_NONE && EntityActors.IsValidIndex(From.Holder))
	{
		PutHandsOnBall(From.Holder, From.Holder == To.Holder ? FMath::Lerp(From.Hold, To.Hold, T) : From.Hold);
	}
}

bool AFM27LiveBridgeActor::GetReplayPerson(int32 Index, FVector& OutPosCm, FVector& OutForward) const
{
	const FFM27Replay& R = *Replay;
	if (!R.Prev.IsValidIndex(Index) || !R.Prev[Index].bValid)
	{
		return false;
	}
	OutPosCm = FMath::Lerp(R.Prev[Index].RootPosCm, R.Curr[Index].RootPosCm, R.Alpha);
	OutForward = R.Curr[Index].RootRot.GetForwardVector().GetSafeNormal2D();
	return true;
}

// ---------------------------------------------------------------------------- its camera

/** From the ball to whoever is nearest to it, then on through the players, and back to the ball. */
void AFM27LiveBridgeActor::ChooseReplayTarget(int32 Step)
{
	FFM27Replay& R = *Replay;
	FVector At, Forward;
	const auto CanFollow = [&](int32 i)
	{
		return EntityKinds[i] != EFM27EntityKindCode::Manager && GetReplayPerson(i, At, Forward) && FMath::Abs(At.X) < 5600.0 && FMath::Abs(At.Y) < 3800.0;
	};
	int32 Chosen = INDEX_NONE;
	if (R.Target == INDEX_NONE)
	{
		double Nearest = 1.0e12;
		for (int32 i = 0; i < FM27_MAX_ENTITIES; ++i)
		{
			if (CanFollow(i) && FVector::DistSquared2D(At, R.BallPosCm) < Nearest)
			{
				Nearest = FVector::DistSquared2D(At, R.BallPosCm);
				Chosen = i;
			}
		}
	}
	else
	{
		for (int32 i = R.Target + Step; i >= 0 && i < FM27_MAX_ENTITIES && Chosen == INDEX_NONE; i += Step)
		{
			Chosen = CanFollow(i) ? i : INDEX_NONE;
		}
	}
	if ((Chosen == INDEX_NONE) != (R.Target == INDEX_NONE))
	{
		R.AwayCm = Chosen == INDEX_NONE ? BallAwayCm : PersonAwayCm;
	}
	R.Target = Chosen;
	R.Cam = FFM27Replay::ECam::Orbit;
	R.bCamFresh = true;
}

void AFM27LiveBridgeActor::UpdateReplayCamera(float RealDt)
{
	using ECam = FFM27Replay::ECam;
	FFM27Replay& R = *Replay;
	const uint32 Held = CameraControls.FreeCamButtons;
	const auto Axis = [Held](uint32 Plus, uint32 Minus) { return ((Held & Plus) ? 1.0 : 0.0) - ((Held & Minus) ? 1.0 : 0.0); };
	const double Dt = RealDt;
	const FVector Keys = R.Keys + FVector(Axis(EFM27FreeCamButton::Forward, EFM27FreeCamButton::Back), Axis(EFM27FreeCamButton::Right, EFM27FreeCamButton::Left),
		Axis(EFM27FreeCamButton::Up, EFM27FreeCamButton::Down));
	R.Move += (1.0 - FMath::Exp(-8.0 * Dt)) * (Keys - R.Move);
	R.FocalMm = FMath::Clamp(R.FocalMm * FMath::Exp(0.06f * R.Wheel + static_cast<float>(0.9 * Axis(EFM27FreeCamButton::ZoomIn, EFM27FreeCamButton::ZoomOut) * Dt)), 10.0f, 180.0f);
	const double LookDegPerSec = 55.0 * FMath::Clamp(50.0 / R.FocalMm, 0.25, 1.5);
	const FVector2D Look = R.Mouse * FMath::Clamp(50.0 / R.FocalMm, 0.2, 1.5)
		+ FVector2D(Axis(EFM27FreeCamButton::LookRight, EFM27FreeCamButton::LookLeft), Axis(EFM27FreeCamButton::LookUp, EFM27FreeCamButton::LookDown)) * LookDegPerSec * Dt;
	R.Mouse = FVector2D::ZeroVector;
	R.Wheel = 0.0f;

	FVector Forward;
	FVector Target = R.BallPosCm;
	if (R.Target != INDEX_NONE && !GetReplayPerson(R.Target, Target, Forward))
	{
		R.Target = INDEX_NONE;		// not yet on the pitch, or no longer
		R.bCamFresh = true;
		Target = R.BallPosCm;
	}
	const bool bFresh = R.bCamFresh || R.bJump;
	bReplayCamera = true;
	if (R.Cam == ECam::Match)
	{
		if (bFresh)
		{
			bHasSmoothTarget = false;
		}
		// The free camera and the player camera are what the other two are for, and the manager's place is not on the tape
		CameraMode = R.LiveCameraMode == 2 || R.LiveCameraMode == 7 || R.LiveCameraMode == 8 ? 0 : R.LiveCameraMode;
		const FFM27Replay::FFrame& A = R.Frames[R.FrameA];
		const FFM27Replay::FFrame& B = R.Frames[R.FrameB];
		R.Slot->Camera = A.Camera;
		R.Slot->FrameFlags = A.bCamera ? EFM27FrameFlags::CameraValid : 0u;
		const FVector EyeA = FFM27Retargeter::UnityPosToUE5Cm(A.Camera.Pos);
		if (A.bCamera && B.bCamera && FVector::Dist(EyeA, FFM27Retargeter::UnityPosToUE5Cm(B.Camera.Pos)) < 300.0)
		{
			BlendCameras(A.Camera, B.Camera, static_cast<float>(R.Alpha), R.Slot->Camera);
		}
	}
	else
	{
		CameraMode = 2;
		if (R.Cam == ECam::Orbit)
		{
			// Right goes round to the right, up goes higher, forwards goes closer
			R.YawDeg = FRotator::NormalizeAxis(R.YawDeg + 70.0 * R.Move.Y * Dt - Look.X);
			R.UpDeg = FMath::Clamp(R.UpDeg + 45.0 * R.Move.Z * Dt - Look.Y, -4.0, 85.0);
			R.AwayCm = FMath::Clamp(R.AwayCm * FMath::Exp(-1.1 * R.Move.X * (R.bFast ? 2.5 : 1.0) * Dt), NearestCm, FarthestCm);
			const FVector Wanted(Target.X, Target.Y, R.Target == INDEX_NONE ? FMath::Max(70.0, Target.Z) : Target.Z + PersonLookCm);
			const bool bSnap = bFresh || FVector::Dist2D(Wanted, R.LookCm) > 900.0;
			R.LookCm = bSnap ? Wanted : R.LookCm + (1.0 - FMath::Exp(-(R.Target == INDEX_NONE ? 9.0 : 14.0) * Dt)) * (Wanted - R.LookCm);

			const double Yaw = FMath::DegreesToRadians(R.YawDeg);
			const double Up = FMath::DegreesToRadians(R.UpDeg);
			const FVector2D Eye2(FMath::Clamp(R.LookCm.X + R.AwayCm * FMath::Cos(Up) * FMath::Cos(Yaw), -RoomX, RoomX),
				FMath::Clamp(R.LookCm.Y + R.AwayCm * FMath::Cos(Up) * FMath::Sin(Yaw), -RoomY, RoomY));
			// No room behind him, because of boards and stands: from higher up instead
			const double Beside = FVector2D::DistSquared(Eye2, FVector2D(R.LookCm));
			const bool bRoom = Beside > FMath::Square(R.AwayCm * FMath::Cos(Up)) - 1.0;
			const double Higher = bRoom ? R.AwayCm * FMath::Sin(Up) : FMath::Sqrt(FMath::Max(FMath::Square(R.AwayCm) - Beside, 0.0));
			FreeCamLoc = FVector(Eye2, FMath::Max(R.LookCm.Z + Higher, LowestEyeCm));
			FreeCamRot = (R.LookCm - FreeCamLoc).Rotation();
		}
		else
		{
			const double CmPerSec = CameraControls.FreeCamSpeed == 1 && !R.bFast ? 150.0 : R.bFast || CameraControls.FreeCamSpeed == 3 ? 1800.0 : 450.0;
			FreeCamRot.Yaw = FRotator::NormalizeAxis(FreeCamRot.Yaw + Look.X);
			FreeCamRot.Pitch = FMath::Clamp(FreeCamRot.Pitch + Look.Y, -85.0, 85.0);
			FreeCamRot.Roll = 0.0;
			FreeCamLoc += FRotator(0.0, FreeCamRot.Yaw, 0.0).RotateVector(R.Move) * (CmPerSec * Dt);
			FreeCamLoc.X = FMath::Clamp(FreeCamLoc.X, -20000.0, 20000.0);
			FreeCamLoc.Y = FMath::Clamp(FreeCamLoc.Y, -20000.0, 20000.0);
			FreeCamLoc.Z = FMath::Clamp(FreeCamLoc.Z, LowestEyeCm, 12000.0);
		}
		FreeCamFocalMm = R.FocalMm;
	}
	bUseFM27LiveCamera = (CameraMode == 1);
	UpdateBroadcastCamera(*R.Slot, R.BallPosCm, RealDt);
	if (R.Photo.bOn)
	{
		ApplyPhoto(RealDt);
	}
	else if (UCineCameraComponent* Lens = R.Cam == ECam::Match ? nullptr : BroadcastCamera->GetCineCameraComponent())
	{
		Lens->SetCurrentFocalLength(R.FocalMm);
	}
	TakePicture();
	UpdateTurfClumpGrid(GetTurfClumpFocusPos(), false);
	bReplayCamera = false;
	if (R.bCamFresh && !R.bJump)
	{
		NotifyCameraCut();
	}
	R.bCamFresh = false;
}

// ---------------------------------------------------------------------------- the bar

/** Number and name on the shirt */
FString AFM27LiveBridgeActor::GetShortName(int32 Person) const
{
	if (Person != INDEX_NONE && Reader.HasValidMeta())
	{
		const FFM27MatchMetaBlock& Meta = Reader.GetCachedMeta();
		for (uint32 n = 0; n < FMath::Min(Meta.EntityDescriptorCount, FM27_MAX_ENTITIES); ++n)
		{
			const FFM27EntityDescriptor& Who = Meta.Entities[n];
			if (Who.EntityIndex != Person)
			{
				continue;
			}
			if (Who.Kind != EFM27EntityKindCode::Player)
			{
				return Who.Kind == EFM27EntityKindCode::Referee ? TEXT("referee") : TEXT("assistant");
			}
			const ANSICHAR* Utf8 = reinterpret_cast<const ANSICHAR*>(Who.ShirtNameUtf8);
			const FUTF8ToTCHAR Wide(Utf8, FCStringAnsi::Strnlen(Utf8, sizeof(Who.ShirtNameUtf8)));
			return FString::Printf(TEXT("%d %s"), Who.ShirtNumber, *FString(Wide.Length(), Wide.Get()).TrimStartAndEnd());
		}
	}
	return TEXT("player");
}

/** Called by the HUD, once per picture */
void AFM27LiveBridgeActor::DrawReplayBar(UCanvas* Canvas)
{
	if (!bReplayOn || (!Replay->bBar && Replay->Photo.Message.IsEmpty()) || Replay->Photo.SaveIn > 0 || !Canvas || !Canvas->Canvas || Replay->Frames.Count < 2)
	{
		return;
	}
	const FFM27Replay& R = *Replay;
	FCanvas* C = Canvas->Canvas;
	const UFont* Asset = R.Font.Get();
	const double S = Canvas->ClipY / 1080.0;
	const double W = FMath::Min(1360.0 * S, Canvas->ClipX - 40.0 * S);
	const double X = 0.5 * (Canvas->ClipX - W);
	const double RowPx = 60.0 * S;
	const double KeysPx = 42.0 * S;
	const double Y = BottomPx * S - RowPx - KeysPx;
	const double Middle = Y + 0.5 * RowPx;
	const double KeysY = Y + RowPx + 0.5 * KeysPx;
	const double Pad = 18.0 * S;
	const FLinearColor White(1.0f, 1.0f, 1.0f, 1.0f);
	const FSlateFontInfo Big = Font(TEXT("BoldCondensed"), 32.0, S);
	const FSlateFontInfo Small = Font(TEXT("Bold"), 19.0, S);
	const bool bMessage = !R.Photo.Message.IsEmpty() && PlaySec < R.Photo.MessageUntilSec;
	if (!R.bBar && !bMessage)
	{
		return;
	}
	const bool bKeys = !(SharedVideoExporter.IsActivelyExporting() && CameraControls.bAvailable);	// in FM27's window its panel has buttons instead
	if (R.bBar && !R.Photo.bOn)
	{
		Box(C, X, Y, W, RowPx + KeysPx, PanelColor);
	}
	else if (bMessage || bKeys)
	{
		Box(C, X, Y + RowPx, W, KeysPx, PanelColor);
	}
	if (bMessage)
	{
		Write(C, Asset, R.Photo.Message, Small, X + Pad, KeysY, White);
	}
	if (!R.bBar)
	{
		return;
	}
	if (R.Photo.bOn)
	{
		DrawPhotoBar(Canvas);
		if (!bMessage && bKeys)
		{
			DrawReplayKeys(Canvas, X, W, KeysY, S);
		}
		return;
	}

	// What it is, whether it runs, the match clock of this picture
	const double NameW = 126.0 * S;
	Box(C, X, Y, NameW, RowPx, CrestColor);
	Write(C, Asset, TEXT("REPLAY"), Big, X + 0.5 * NameW, Middle, FLinearColor(0.01f, 0.01f, 0.015f, 1.0f), 0.5);
	const double IconX = X + NameW + Pad;
	if (R.bPlays)
	{
		Box(C, IconX, Middle - 11.0 * S, 7.0 * S, 22.0 * S, White);
		Box(C, IconX + 12.0 * S, Middle - 11.0 * S, 7.0 * S, 22.0 * S, White);
	}
	else
	{
		FCanvasTriangleItem Play(FVector2D(IconX, Middle - 12.0 * S), FVector2D(IconX + 20.0 * S, Middle), FVector2D(IconX, Middle + 12.0 * S), GWhiteTexture);
		Play.SetColor(White);
		C->DrawItem(Play);
	}
	const FFM27Replay::FFrame& Now = R.Frames[FMath::Max(R.FrameA, 0)];
	Write(C, Asset, FString::Printf(TEXT("%02d:%02d"), Now.Minute, Now.Second), Big, IconX + 36.0 * S, Middle, White);

	// The tape
	const double First = R.Frames[0].Sec;
	const double Length = FMath::Max(R.Frames.Last().Sec - First, 0.01);
	const double TrackX = X + 292.0 * S;
	const double TrackW = X + W - 232.0 * S - TrackX;
	const auto At = [&](double Sec) { return TrackX + TrackW * FMath::Clamp((Sec - First) / Length, 0.0, 1.0); };
	Box(C, TrackX, Middle - 4.0 * S, TrackW, 8.0 * S, FLinearColor(1.0f, 1.0f, 1.0f, 0.18f));
	Box(C, TrackX, Middle - 4.0 * S, At(R.Sec) - TrackX, 8.0 * S, FLinearColor(1.0f, 1.0f, 1.0f, 0.75f));
	for (int32 k = 1; k < R.Frames.Count; ++k)
	{
		const FFM27Replay::FFrame& F = R.Frames[k];
		if (F.bCut)
		{
			Box(C, At(F.Sec) - 1.5 * S, Middle - 7.0 * S, 3.0 * S, 14.0 * S, FLinearColor(0.02f, 0.02f, 0.03f, 1.0f));
		}
		if (F.bGoal)
		{
			Box(C, At(F.Sec) - 2.0 * S, Middle - 12.0 * S, 4.0 * S, 24.0 * S, FLinearColor(1.0f, 0.62f, 0.05f, 1.0f));
		}
	}
	Box(C, At(R.Sec) - 2.5 * S, Middle - 16.0 * S, 5.0 * S, 32.0 * S, White);
	Write(C, Asset, FString::Printf(TEXT("-%.1f s"), FMath::Max(R.Frames.Last().Sec - R.Sec, 0.0)), Big, X + W - 212.0 * S, Middle, White);
	const double Rate = Speeds[R.Speed];
	Write(C, Asset, FString::Printf(TEXT("%sx"), *FString::SanitizeFloat(Rate, 0)), Big, X + W - Pad, Middle, White, 1.0);

	if (!bMessage)
	{
		DrawReplayKeys(Canvas, X, W, KeysY, S);
	}
}

/** The camera, and the keys of the UE5 window. In FM27's window its panel has buttons instead. */
void AFM27LiveBridgeActor::DrawReplayKeys(UCanvas* Canvas, double X, double W, double KeysY, double S) const
{
	const FFM27Replay& R = *Replay;
	FCanvas* C = Canvas->Canvas;
	const UFont* Asset = R.Font.Get();
	const double Pad = 18.0 * S;
	const FLinearColor White(1.0f, 1.0f, 1.0f, 1.0f);
	const FLinearColor Grey(0.62f, 0.64f, 0.68f, 1.0f);
	const FString Camera = R.Cam == FFM27Replay::ECam::Match ? TEXT("Match camera") : R.Cam == FFM27Replay::ECam::Free ? TEXT("Free camera")
		: TEXT("Around: ") + (R.Target == INDEX_NONE ? FString(TEXT("ball")) : GetShortName(R.Target));
	Write(C, Asset, Camera, Font(TEXT("Bold"), 19.0, S), X + Pad, KeysY, White);
	if (SharedVideoExporter.IsActivelyExporting() && CameraControls.bAvailable)
	{
		return;
	}
	using FHint = const TCHAR*[2];
	static const FHint PhotoHints[] = { { TEXT("Left Right"), TEXT("setting") }, { TEXT("Up Down"), TEXT("value") }, { TEXT("C"), TEXT("camera") }, { TEXT(", ."), TEXT("player") },
		{ TEXT("WASD QE"), TEXT("move") }, { TEXT("Enter"), TEXT("save") }, { TEXT("Backspace"), TEXT("reset") }, { TEXT("H"), TEXT("hide") }, { TEXT("F"), TEXT("back") } };
	static const FHint ReplayHints[] = { { TEXT("Space"), TEXT("play") }, { TEXT("Left Right"), TEXT("wind") }, { TEXT("Up Down"), TEXT("speed") }, { TEXT("C"), TEXT("camera") },
		{ TEXT(", ."), TEXT("player") }, { TEXT("WASD QE"), TEXT("move") }, { TEXT("F"), TEXT("photo") }, { TEXT("H"), TEXT("hide") }, { TEXT("I"), TEXT("end") } };
	const TArrayView<const FHint> Hints = R.Photo.bOn ? MakeArrayView(PhotoHints) : MakeArrayView(ReplayHints);
	const FSlateFontInfo Tiny = Font(TEXT("Regular"), 17.0, S);
	double Right = X + W - Pad;
	for (int32 k = Hints.Num() - 1; k >= 0; --k)
	{
		const double TextW = SizeOf(Hints[k][1], Tiny).X;
		Write(C, Asset, Hints[k][1], Tiny, Right - TextW, KeysY, Grey);
		const double KeyW = SizeOf(Hints[k][0], Tiny).X + 12.0 * S;
		const double KeyX = Right - TextW - 7.0 * S - KeyW;
		Box(C, KeyX, KeysY - 13.0 * S, KeyW, 26.0 * S, FLinearColor(1.0f, 1.0f, 1.0f, 0.14f));
		Write(C, Asset, Hints[k][0], Tiny, KeyX + 6.0 * S, KeysY, White);
		Right = KeyX - 16.0 * S;
	}
}
