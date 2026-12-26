// The TV graphic after a goal: crest, scorer, minute, the shot's speed and distance, and the score, at the bottom of the picture above
// FM27's own bar. Drawn on the canvas, so FM27 shows it as part of the picture.
#include "FM27LiveBridgeActor.h"

#include "HAL/IConsoleManager.h"

#include "FM27LiveBridgeActorInternal.h"
#include "FM27StadiumBoard.h"
#include "FM27TvGraphic.h"

using namespace FM27TvGraphic;

static TAutoConsoleVariable<int32> CVarFM27GoalGraphic(
	TEXT("r.FM27.GoalGraphic"), 1,
	TEXT("1 = a TV graphic with scorer, minute and score after a goal, 0 = never. Can be changed during a match."));

struct FFM27GoalGraphic
{
	bool    bOn = false;
	double  StartSec = 0.0;			// match time of the goal
	double  LastSec = 0.0;
	int32   Side = 0;
	FString Name;					// empty if it is not sure who scored
	FString Detail;
	FString Score;
	FLinearColor Color = FLinearColor::White;
	FCrest Crest;
	TStrongObjectPtr<UFont> Font;
};

namespace FM27Bridge_GoalGraphic
{
	constexpr double AppearsSec = 2.0;	// with the first close shot of the scorer
	constexpr double StaysSec = 6.5;
	constexpr double InSec = 0.45;
	constexpr double OutSec = 0.30;

	constexpr double LongestNamePx = 720.0;	// longer names are written smaller
}
using namespace FM27Bridge_GoalGraphic;

FFM27GoalGraphic& AFM27LiveBridgeActor::GetGoalGraphic()
{
	if (!GoalGraphic.IsValid())
	{
		GoalGraphic = MakeShared<FFM27GoalGraphic>();
	}
	return *GoalGraphic;
}

/** Once per match frame: who struck the ball last, from where, and how fast it became. KickCm: how much its speed along the ground changed since the
    frame before. In free flight that is below 100 in 99 of 100 frames (six of seven recordings), bounces only show in its height. */
void AFM27LiveBridgeActor::WatchShots(int32 Toucher, float MatchTime, double KickCm, const FVector& BallBeforeCm)
{
	// From one match frame to the next the speed is too rough, it can come out twice as high. A tenth of a second is steady.
	const float Since = MatchTime - ShotSpeedSec;
	if (Since < 0.0f || Since >= 0.09f)
	{
		if (Since > 0.0f && Since < 0.4f)
		{
			StrikePeakCm = FMath::Max(StrikePeakCm, FMath::Min(static_cast<float>(FVector::Dist(LatestBallPosCm, ShotSpeedFromCm)) / Since, 5000.0f));
		}
		ShotSpeedSec = MatchTime;
		ShotSpeedFromCm = LatestBallPosCm;
	}
	// What a goalkeeper, a post or the net does to a shot is not a strike.
	const bool bAtLine = FMath::Abs(LatestBallPosCm.X) > 5235.0;
	const bool bFrame = bAtLine && FMath::Abs(LatestBallPosCm.Y) < 391.0 && (FMath::Abs(FMath::Abs(LatestBallPosCm.Y) - 366.0) < 25.0 || FMath::Abs(LatestBallPosCm.Z - 244.0) < 25.0);
	if (Toucher == INDEX_NONE || EntityTeams[Toucher] < 0 || EntityTeams[Toucher] > 1 || EntityIsGoalkeeper[Toucher] || bFrame || (bAtLine && FMath::Abs(BallBeforeCm.X) > 5235.0))
	{
		return;
	}
	const int32 Team = EntityTeams[Toucher];
	const bool bTeamMate = MatchTime - StrikeStartSec > 0.12f && KickCm > 300.0 && IsOwnStrike(Team) && StrikeOf[Team] != Toucher;	// tapped on at once
	if (MatchTime - StrikeSec > 0.25f || MatchTime < StrikeSec || bTeamMate)
	{
		for (int32 Side = 0; Side < 2; ++Side)
		{
			StrikeOf[Side] = INDEX_NONE;
			StrikeGapCm[Side] = 160.0;
		}
		for (int32 i = 0; i < FM27_MAX_ENTITIES; ++i)
		{
			if (bHasEntityPrevPos[i] && EntityKinds[i] == EFM27EntityKindCode::Player && !EntityIsGoalkeeper[i] && (EntityTeams[i] == 0 || EntityTeams[i] == 1))
			{
				const double Gap = FVector::Dist2D(EntityPrevPosCm[i], LatestBallPosCm);
				if (Gap < StrikeGapCm[EntityTeams[i]])
				{
					StrikeGapCm[EntityTeams[i]] = Gap;
					StrikeOf[EntityTeams[i]] = i;
				}
			}
		}
		StrikeStartSec = MatchTime;
		StrikeFromCm = LatestBallPosCm;
		StrikePeakCm = 0.0f;			// not the speed of the cross he heads in
		ShotSpeedSec = MatchTime;
		ShotSpeedFromCm = LatestBallPosCm;
	}
	StrikeSec = MatchTime;
}

/** With both teams beside the ball it is the attacker's: in one of the two recorded goals the header and his marker were 1 cm apart. */
bool AFM27LiveBridgeActor::IsOwnStrike(int32 Side) const
{
	return StrikeOf[Side] != INDEX_NONE && (StrikeOf[1 - Side] == INDEX_NONE || StrikeGapCm[Side] < StrikeGapCm[1 - Side] + 60.0);
}

/** For the graphic and for the camera. After an own goal it is the last attacker who had the ball. */
int32 AFM27LiveBridgeActor::FindScorer(int32 Side) const
{
	const float Now = NetCurrMatchTime;
	if (IsOwnStrike(Side) && Now >= StrikeStartSec && Now - StrikeSec < 8.0f)
	{
		return StrikeOf[Side];
	}
	return Now >= LastCarrierSec[Side] && Now - LastCarrierSec[Side] < 8.0f ? LastCarrierOfTeam[Side] : INDEX_NONE;	// longer ago: somebody else
}

void AFM27LiveBridgeActor::BeginGoalGraphic(int32 Side)
{
	const UWorld* World = GetWorld();
	if (!World || !World->IsGameWorld() || Side < 0 || Side > 1 || !Reader.HasValidMeta())
	{
		return;
	}
	FFM27GoalGraphic& G = GetGoalGraphic();
	G = FFM27GoalGraphic();
	G.bOn = true;
	G.Side = Side;
	G.StartSec = NetCurrMatchTime;
	G.LastSec = NetCurrMatchTime;
	G.Font.Reset(LoadObject<UFont>(nullptr, TEXT("/Engine/EngineFonts/Roboto.Roboto")));
	LoadClubNames();

	// Not sure who scored if a defender struck it last (an own goal, or a shot he turned aside): then no name.
	const int32 Person = FindScorer(Side);
	const bool bStrike = IsOwnStrike(Side) && Person == StrikeOf[Side];
	const bool bKnown = Person != INDEX_NONE && (bStrike || StrikeOf[1 - Side] == INDEX_NONE);
	const FFM27MatchMetaBlock& Meta = Reader.GetCachedMeta();
	for (uint32 n = 0; bKnown && n < FMath::Min(Meta.EntityDescriptorCount, FM27_MAX_ENTITIES); ++n)
	{
		if (Meta.Entities[n].EntityIndex == Person)
		{
			const ANSICHAR* Utf8 = reinterpret_cast<const ANSICHAR*>(Meta.Entities[n].ShirtNameUtf8);
			const int32 Length = FCStringAnsi::Strnlen(Utf8, sizeof(Meta.Entities[n].ShirtNameUtf8));
			const FUTF8ToTCHAR Wide(Utf8, Length);
			G.Name = FText::FromString(FString(Wide.Length(), Wide.Get()).TrimStartAndEnd()).ToUpper().ToString();
		}
	}

	const auto Club = [this](int32 TeamId, bool bCode, const TCHAR* Fallback)
	{
		const TPair<FString, FString>* Found = ClubNames.IsValid() ? ClubNames->Names.Find(TeamId) : nullptr;
		return FText::FromString(Found ? (bCode ? Found->Value : Found->Key) : FString(Fallback)).ToUpper().ToString();
	};
	const int32 TeamId = Side == 0 ? BoardHomeTeamId : BoardAwayTeamId;
	const FString Scorer = G.Name;
	if (G.Name.IsEmpty())
	{
		G.Name = Club(TeamId, false, TEXT("GOAL"));
	}
	const FString Minute = FString::Printf(TEXT("%d'"), BoardClockMin + 1);	// no 45+2: how FM27 counts stoppage time is not known
	NoteGoal(Side, Scorer, Minute);
	G.Detail = TEXT("GOAL   ") + Minute;
	if (bStrike)
	{
		const double OwnGoal = GetOwnGoalSide(Side);
		const FVector2D Goal((OwnGoal != 0.0 ? -FMath::Sign(OwnGoal) : FMath::Sign(LatestBallPosCm.X)) * 5250.0, 0.0);
		const double Metres = FVector2D::Distance(FVector2D(StrikeFromCm), Goal) / 100.0;
		const double KmPerHour = 0.036 * StrikePeakCm;
		if (KmPerHour > 30.0)
		{
			G.Detail += FString::Printf(TEXT("   %d KM/H"), FMath::RoundToInt32(KmPerHour));
		}
		if (Metres >= 3.0 && Metres < 70.0)
		{
			G.Detail += FString::Printf(TEXT("   FROM %d M"), FMath::RoundToInt32(Metres));
		}
	}
	G.Score = FString::Printf(TEXT("%s  %d - %d  %s"), *Club(BoardHomeTeamId, true, TEXT("HOM")), BoardHomeScore, BoardAwayScore, *Club(BoardAwayTeamId, true, TEXT("AWY")));

	G.Color = Visible(Side == 0 ? CrowdHomePrimary : CrowdAwayPrimary);
	if (const FFM27ClubCrest* Crest = FindClubCrest(TeamId))
	{
		G.Crest.Set(Crest->Pixels, Crest->Size);
	}
	UE_LOG(LogFM27LiveBridge, Log, TEXT("[Graphic] %s | %s | %s (struck %.2f s before, %d at %.0f cm, %d at %.0f cm)"), *G.Name, *G.Detail, *G.Score,
		G.StartSec - StrikeSec, StrikeOf[0], StrikeGapCm[0], StrikeOf[1], StrikeGapCm[1]);
}

void AFM27LiveBridgeActor::EndGoalGraphic()
{
	if (GoalGraphic.IsValid())
	{
		GoalGraphic->bOn = false;
	}
}

/** Called by the HUD, once per picture */
void AFM27LiveBridgeActor::DrawGoalGraphic(UCanvas* Canvas)
{
	if (!Canvas || !Canvas->Canvas || !GoalGraphic.IsValid() || !GoalGraphic->bOn)
	{
		return;
	}
	FFM27GoalGraphic& G = *GoalGraphic;
	const double Now = GetDrawnMatchSec();
	const bool bReplay = LastAppliedSlot.IsValid() && (LastAppliedSlot->FrameFlags & EFM27FrameFlags::IsReplay) != 0u;
	const double T = Now - G.StartSec - AppearsSec;
	if (CVarFM27GoalGraphic.GetValueOnGameThread() == 0 || bReplay || !bHasLastSlot || Now < G.LastSec - 0.5 || Now > G.LastSec + 0.6 || T > StaysSec)
	{
		G.bOn = false;		// over, or another highlight has begun
		return;
	}
	G.LastSec = Now;
	if (T <= 0.0)
	{
		return;
	}
	const double Open = FMath::Min(EaseOut(T / InSec), EaseOut((StaysSec - T) / OutSec));
	const float TextAlpha = static_cast<float>(FMath::Clamp((Open - 0.6) / 0.4, 0.0, 1.0));

	const double S = Canvas->ClipY / 1080.0;
	const FSlateFontInfo NameFont = FitFont(TEXT("BoldCondensed"), G.Name, 50.0, LongestNamePx, S);
	const FSlateFontInfo ScoreFont = Font(TEXT("BoldCondensed"), 40.0, S);
	const FSlateFontInfo DetailFont = Font(TEXT("Bold"), 27.0, S);
	const double Pad = PadPx * S;
	const double CrestW = G.Crest.Texture.IsValid() ? CrestWidthPx * S : 0.0;
	const double ScoreW = SizeOf(G.Score, ScoreFont).X + 2.0 * Pad;
	const double Whole = CrestW + ScoreW + FMath::Max3(SizeOf(G.Name, NameFont).X + 2.0 * Pad, SizeOf(G.Detail, DetailFont).X + 2.0 * Pad - ScoreW, 300.0 * S);
	const double X = 0.5 * (Canvas->ClipX - Whole);
	const double Bottom = BottomPx * S;
	const double DetailY = Bottom - DetailHeightPx * S;
	const double NameY = DetailY - NameHeightPx * S;
	const double Shown = Whole * Open;		// opens from the left

	FCanvas* C = Canvas->Canvas;
	const FLinearColor OnColor = G.Color.GetLuminance() > 0.35f ? FLinearColor(0.01f, 0.01f, 0.015f, TextAlpha) : FLinearColor(1.0f, 1.0f, 1.0f, TextAlpha);
	const FLinearColor White(1.0f, 1.0f, 1.0f, TextAlpha);
	Box(C, X, NameY, Shown, NameHeightPx * S, PanelColor);
	Box(C, X + CrestW, DetailY, FMath::Max(Shown - CrestW, 0.0), DetailHeightPx * S, G.Color);
	if (CrestW > 0.0)
	{
		G.Crest.Draw(C, X, NameY, CrestW, (NameHeightPx + DetailHeightPx) * S, Shown, TextAlpha);
	}
	if (TextAlpha > 0.0f)
	{
		Write(C, G.Font.Get(), G.Name, NameFont, X + CrestW + Pad, NameY + 0.5 * NameHeightPx * S, White);
		Write(C, G.Font.Get(), G.Score, ScoreFont, X + Whole - ScoreW + Pad, NameY + 0.5 * NameHeightPx * S, White);
		Write(C, G.Font.Get(), G.Detail, DetailFont, X + CrestW + Pad, DetailY + 0.5 * DetailHeightPx * S, OnColor);
	}
}
