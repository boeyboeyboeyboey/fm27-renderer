#include "FM27LiveBridgeActor.h"

#include "FM27HeadGlance.h"
#include "FM27Retargeter.h"
#include "HAL/FileManager.h"
#include "Misc/FileHelper.h"
#include "Misc/Paths.h"

// ============================================================================
// Head movement on top of FM27's own: players look around for others and for free space, most of all before a pass reaches them, and over
// their shoulder at a ball behind them. A look lasts about 0.4 s (Aksum et al. 2021: mean 0.40 s, median 0.34 s). Whoever has the ball
// keeps his eyes on it.
// ============================================================================

static TAutoConsoleVariable<int32> CVarFM27HeadScans(
	TEXT("r.FM27.HeadScans"), 1,
	TEXT("1 = players look around and over their shoulder, 0 = heads only follow the ball. Can be changed during a match."));

static TAutoConsoleVariable<int32> CVarFM27HeadLog(
	TEXT("r.FM27.HeadLog"), 0,
	TEXT("1 = writes where every head points to Saved/head_log.csv, for measuring."));

/** Who has the ball and how fast it rolls, once per match frame */
void AFM27LiveBridgeActor::UpdateBallCarrier(bool bBallValid, float MatchTime)
{
	const float Dt = MatchTime - HeadsBallTime;
	const FVector VelBefore = HeadsBallVelCm;
	const FVector PosBefore = HeadsBallPosCm;
	if (FMath::Abs(Dt) > 0.002f)
	{
		HeadsBallVelCm = (bBallValid && Dt > 0.0f && Dt < 0.25f) ? (LatestBallPosCm - HeadsBallPosCm) / Dt : FVector::ZeroVector;
		HeadsBallPosCm = LatestBallPosCm;
		HeadsBallTime = MatchTime;
	}
	BallCarrier = INDEX_NONE;
	NumLooking = 0;
	for (const FFM27HeadGlance& Look : EntityGlances)
	{
		NumLooking += Look.HoldSec > 0.0f ? 1 : 0;
	}
	double Nearest = FMath::Square(160.0);
	double NearestTouch = Nearest;
	int32 Toucher = INDEX_NONE;		// headers too
	for (int32 i = 0; bBallValid && i < FM27_MAX_ENTITIES; ++i)
	{
		if (bHasEntityPrevPos[i] && EntityKinds[i] == EFM27EntityKindCode::Player)
		{
			const double DistSq = FVector::DistSquared2D(EntityPrevPosCm[i], LatestBallPosCm);
			if (DistSq < NearestTouch && LatestBallPosCm.Z < 270.0)
			{
				NearestTouch = DistSq;
				Toucher = i;
			}
			if (DistSq < Nearest && LatestBallPosCm.Z < 200.0)
			{
				Nearest = DistSq;
				BallCarrier = i;
				BallTeam = EntityTeams[i];
				LastBallCarrier = i;
			}
		}
	}
	// Who touched the ball last: it changes its way beside him. A ball that only flies past somebody keeps its speed.
	SlowBallVelCm += FMath::Clamp(Dt / 0.08f, 0.0f, 1.0f) * (VelBefore - SlowBallVelCm);
	const bool bTouched = Dt > 0.002f && Dt < 0.25f && FVector::Dist2D(HeadsBallVelCm, SlowBallVelCm) > 200.0;
	if (bTouched && Toucher != INDEX_NONE && (EntityTeams[Toucher] == 0 || EntityTeams[Toucher] == 1))
	{
		LastCarrierOfTeam[EntityTeams[Toucher]] = Toucher;
		LastCarrierSec[EntityTeams[Toucher]] = MatchTime;
		WatchShots(Toucher, MatchTime, FVector::Dist2D(HeadsBallVelCm, VelBefore), PosBefore);
	}
	else
	{
		WatchShots(INDEX_NONE, MatchTime, 0.0, PosBefore);
	}
}

/** Plans the looks of one person and tells the pose code where his head turns now. Dt 0 = the same match frame once more. */
void AFM27LiveBridgeActor::UpdateHeadGlance(int32 i, float Dt, bool bReset, const FVector& RootPosCm, const FQuat& RootRot, bool bBallValid, FFM27MotionPolishConfig& OutConfig)
{
	OutConfig.GlanceWeight = 0.0f;
	if (HeadTestYawDeg != 0.0f)
	{
		OutConfig.GlanceWeight = 1.0f;
		OutConfig.GlanceSide = HeadTestYawDeg < 0.0f ? -1.0f : 1.0f;
		OutConfig.GlancePointCm = RootPosCm + RootRot.GetForwardVector().GetSafeNormal2D().RotateAngleAxis(HeadTestYawDeg, FVector::UpVector) * 1500.0 + FVector(0.0, 0.0, 150.0);
		return;
	}
	FFM27HeadGlance& Look = EntityGlances[i];
	const uint8 Kind = EntityKinds[i];
	if (bReset || CVarFM27HeadScans.GetValueOnGameThread() == 0 || !bBallValid || (Kind != EFM27EntityKindCode::Player && Kind != EFM27EntityKindCode::Referee))
	{
		Look = FFM27HeadGlance();
		return;
	}
	if (Look.Random == 0)
	{
		// From the person and the moment, so that the same passage always shows the same looks
		Look.Random = (static_cast<uint32>(EntityLastUniqueIds[i]) + 7919u * static_cast<uint32>(i + 1) + 104729u * static_cast<uint32>(FMath::Max(HeadsBallTime, 0.0f) * 4.0f)) * 2654435761u + 1u;
	}

	const FVector Forward = RootRot.GetForwardVector().GetSafeNormal2D();
	const auto YawTo = [&Forward](const FVector& Way)
	{
		return static_cast<float>(FMath::RadiansToDegrees(FMath::Atan2(Forward.X * Way.Y - Forward.Y * Way.X, Forward.X * Way.X + Forward.Y * Way.Y)));
	};
	const FVector ToBall = LatestBallPosCm - RootPosCm;
	const double BallDist = ToBall.Size2D();
	const float BallYaw = YawTo(ToBall);
	const bool bHasBall = BallCarrier == i || BallDist < 250.0 || (LastBallCarrier == i && BallDist < 500.0);	// also after a long touch

	if (Look.HoldSec <= 0.0f)
	{
		if (Look.Wait < 0.0f)
		{
			Look.Wait = FMath::Clamp(-FMath::Loge(FMath::Max(Look.Draw(), 0.02f)), 0.15f, 2.5f);
		}
		// How often, in looks per second
		const bool bBallBehind = FMath::Abs(BallYaw) > 80.0f;
		float Rate = Kind == EFM27EntityKindCode::Referee ? 0.15f : EntityIsGoalkeeper[i] ? 0.10f : BallDist > 4500.0 ? 0.10f : EntityTeams[i] == BallTeam && BallDist < 3500.0 ? 0.40f : 0.25f;
		if (bBallBehind)
		{
			Rate = 0.55f;
		}
		const FVector BallWay = HeadsBallVelCm.GetSafeNormal2D();
		const bool bPassComes = HeadsBallVelCm.Size2D() > 600.0 && BallDist > 700.0 && BallDist < 4500.0 && FVector::DotProduct(BallWay, -ToBall.GetSafeNormal2D()) > 0.978;	// within 12 degrees of him
		if (bPassComes && !EntityIsGoalkeeper[i])
		{
			Rate = 1.5f;
		}
		if (EntityPoseStates[i].SmoothedVelCmPerSec.Size2D() > 650.0)
		{
			Rate *= 0.5f;
		}
		Look.Wait -= Dt * Rate;
		if (bHasBall)
		{
			Look.Wait = FMath::Max(Look.Wait, 0.1f);	// not the moment the ball leaves his foot
		}
		if (Look.Wait > 0.0f || NumLooking >= 6)		// never everybody at the same time
		{
			return;
		}
		++NumLooking;

		// Where to. Over the shoulder at the ball, else somebody 4 to 28 m away who is not where the ball is, else the free side.
		Look.Wait = -1.0f;
		Look.TimeSec = 0.0f;
		Look.Person = INDEX_NONE;
		Look.bBall = bBallBehind && Look.Draw() < 0.75f;
		float Yaw = BallYaw;
		if (!Look.bBall)
		{
			int32 NumFound = 0;
			for (int32 k = 0; k < FM27_MAX_ENTITIES; ++k)
			{
				if (k == i || !bHasEntityPrevPos[k] || EntityKinds[k] != EFM27EntityKindCode::Player)
				{
					continue;
				}
				const FVector Way = EntityPrevPosCm[k] - RootPosCm;
				const double Dist = Way.Size2D();
				const float WayYaw = YawTo(Way);
				if (Dist > 400.0 && Dist < 2800.0 && FMath::Abs(WayYaw) < 85.0f && FMath::Abs(FMath::FindDeltaAngleDegrees(WayYaw, BallYaw)) > 35.0f
					&& Look.Draw() * static_cast<float>(++NumFound) < 1.0f)		// everybody has the same chance
				{
					Look.Person = k;
					Yaw = WayYaw;
				}
			}
			if (Look.Person == INDEX_NONE)
			{
				Yaw = (BallYaw > 0.0f ? -1.0f : 1.0f) * FMath::Lerp(30.0f, 60.0f, Look.Draw());
				Look.Direction = Forward.RotateAngleAxis(Yaw, FVector::UpVector);
			}
		}
		Look.Side = Yaw < 0.0f ? -1.0f : 1.0f;
		// Fastest in the middle of the turn, about 270 degrees a second
		const float Turn = FMath::Abs(FMath::Clamp(Yaw, -OutConfig.MaxGlanceYawDeg, OutConfig.MaxGlanceYawDeg) - EntityPoseStates[i].LastHeadYawDeg);
		Look.TurnSec = FMath::Clamp(Turn / 180.0f, 0.18f, 0.60f);
		Look.HoldSec = Look.bBall ? FMath::Lerp(0.30f, 0.80f, Look.Draw()) : FMath::Lerp(0.02f, 0.20f, Look.Draw());
	}

	Look.TimeSec += Dt;
	const float Whole = 2.0f * Look.TurnSec + Look.HoldSec;
	if (bHasBall && Look.TimeSec < Look.TurnSec + Look.HoldSec)
	{
		Look.TimeSec = Whole - FMath::Min(Look.TimeSec, Look.TurnSec);		// the ball is here: back to it, from where the head is now
	}
	const float Left = Whole - Look.TimeSec;
	if (Left <= 0.0f)
	{
		Look.HoldSec = 0.0f;
		return;
	}
	OutConfig.GlanceWeight = FMath::SmoothStep(0.0f, 1.0f, FMath::Min(Look.TimeSec, Left) / Look.TurnSec);
	OutConfig.GlanceSide = Look.Side;
	OutConfig.GlancePointCm = Look.bBall ? LatestBallPosCm
		: Look.Person != INDEX_NONE && bHasEntityPrevPos[Look.Person] ? EntityPrevPosCm[Look.Person] + FVector(0.0, 0.0, 150.0)
		: RootPosCm + Look.Direction * 1500.0 + FVector(0.0, 0.0, 150.0);
}

/** Writes what has been logged so far */
void AFM27LiveBridgeActor::SaveHeadLog()
{
	if (!HeadLogText.IsEmpty())
	{
		FFileHelper::SaveStringToFile(HeadLogText, *FPaths::Combine(FPaths::ProjectDir(), TEXT("Saved/head_log.csv")), FFileHelper::EEncodingOptions::ForceAnsi, &IFileManager::Get(), FILEWRITE_Append);
		HeadLogText.Reset();
	}
}

/** One line per person and match frame: time, person, head against chest, turned to the ball by us, weight of the look, metres to the ball */
void AFM27LiveBridgeActor::LogHead(int32 i, float MatchTime, float GlanceWeight)
{
	if (CVarFM27HeadLog.GetValueOnGameThread() == 0)
	{
		SaveHeadLog();
	}
	else
	{
		const FFM27EntityPoseState& State = EntityPoseStates[i];
		HeadLogText += FString::Printf(TEXT("%.3f,%d,%.1f,%.1f,%.2f,%.1f\n"), MatchTime, i, State.LastHeadYawDeg, State.LastHeadLookYawDeg, GlanceWeight, FVector::Dist2D(EntityPrevPosCm[i], LatestBallPosCm) / 100.0);
		if (HeadLogText.Len() > 65536)
		{
			SaveHeadLog();
		}
	}
}
