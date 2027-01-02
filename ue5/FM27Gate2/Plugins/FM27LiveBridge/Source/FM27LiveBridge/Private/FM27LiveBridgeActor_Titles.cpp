// The TV titles around the match: who plays, before the kick-off, and the score with its scorers at half-time and at the end.
#include "FM27LiveBridgeActor.h"

#include "HAL/IConsoleManager.h"

#include "FM27LiveBridgeActorInternal.h"
#include "FM27Retargeter.h"
#include "FM27StadiumBoard.h"
#include "FM27TvGraphic.h"

using namespace FM27TvGraphic;

static TAutoConsoleVariable<int32> CVarFM27MatchTitles(
	TEXT("r.FM27.MatchTitles"), 1,
	TEXT("1 = TV titles before the kick-off, at half-time and at the end of the match, 0 = never. Can be changed during a match."));

struct FFM27MatchTitles
{
	// SI.Match.MatchPeriod, as FM27 sends it
	enum EPeriod { KickOff = 0, HalfTime = 1, ExtraTimeKickOff = 2, ExtraTimeHalfTime = 3, Penalties = 4, FullTime = 5,
		FirstHalf = 6, SecondHalf = 7, ExtraTimeFirstHalf = 8, ExtraTimeSecondHalf = 9 };

	struct FGoalNote
	{
		int32 Side = 0;
		int32 Number = 0;	// the side's first, second ... goal
		FString Name;		// empty if it is not sure who scored
		FString Minute;
	};
	TArray<FGoalNote> Goals;
	int32 Period = INDEX_NONE;
	int64 Generation = -1;
	int64 OpeningGeneration = -1;	// the match whose title before the kick-off has been decided
	uint32 Announced = 0;			// one bit for each period, so that nothing is announced twice

	bool bOn = false;
	bool bOpening = false;
	double StartSec = 0.0;		// real time, the match clock stands still in a break
	double LongestSec = 0.0;
	FString Middle;				// v, or the score
	FString Heading;			// HALF-TIME, or nothing
	FString Names[2];
	TArray<FString> Scorers[2];	// lines
	FLinearColor Colors[2] = { FLinearColor::White, FLinearColor::White };
	FCrest Crests[2];
	TStrongObjectPtr<UFont> Font;
};

namespace FM27Bridge_Titles
{
	constexpr double TitleWaitSec = 0.8;
	constexpr double TitleSec = 5.0;
	constexpr double BreakSec = 9.0;
	constexpr double TitleInSec = 0.5;
	constexpr double TitleOutSec = 0.3;
	constexpr double ScorerWidthPx = 395.0;	// from the club's name to the crest
	constexpr int32 MostLines = 3;
	constexpr double HalfWidthPx = 640.0;	// from the middle of the picture to the end of the panel
	constexpr double MiddleWidthPx = 170.0;
	constexpr double NameWidthPx = 400.0;
}
using namespace FM27Bridge_Titles;

FFM27MatchTitles& AFM27LiveBridgeActor::GetMatchTitles()
{
	if (!MatchTitles.IsValid())
	{
		MatchTitles = MakeShared<FFM27MatchTitles>();
	}
	return *MatchTitles;
}

void AFM27LiveBridgeActor::NoteGoal(int32 Side, const FString& Name, const FString& Minute)
{
	GetMatchTitles().Goals.Add({ Side, Side == 0 ? BoardHomeScore : BoardAwayScore, Name, Minute });
}

/** The minute as TV writes it: 13', in stoppage time 45+2' or 90+3'. FM27's clock runs on there (92:38 with (+8) beside it, clip_20261218_023131),
    and 46:10 can be both halves, so the match period decides. */
FString AFM27LiveBridgeActor::GetMinuteText()
{
	const int32 Minute = BoardClockMin + 1;		// 12:22 is the 13th
	int32 Last = Minute > 120 ? 120 : 90;		// period not sent, or the goal came with the whistle
	bool bSure = false;
	switch (GetMatchTitles().Period)
	{
	case FFM27MatchTitles::FirstHalf: Last = 45; bSure = true; break;
	case FFM27MatchTitles::SecondHalf: Last = 90; bSure = true; break;
	case FFM27MatchTitles::ExtraTimeFirstHalf: Last = 105; bSure = true; break;
	case FFM27MatchTitles::ExtraTimeSecondHalf: Last = 120; bSure = true; break;
	// Not seen in a running match yet whether these stay on after the restart. Then the added time has to be announced as well,
	// and a clock far past the half belongs to the next one.
	case FFM27MatchTitles::KickOff: Last = Minute > 65 ? 90 : 45; break;
	case FFM27MatchTitles::HalfTime: Last = 90; break;
	case FFM27MatchTitles::ExtraTimeKickOff: Last = Minute > 115 ? 120 : 105; break;
	case FFM27MatchTitles::ExtraTimeHalfTime: Last = 120; break;
	case FFM27MatchTitles::Penalties: Last = Minute; break;
	default: bSure = true; break;
	}
	const FString Text = Minute > Last && (bSure || BoardAddedMin > 0) ? FString::Printf(TEXT("%d+%d'"), Last, Minute - Last) : FString::Printf(TEXT("%d'"), Minute);
	UE_LOG(LogFM27LiveBridge, Log, TEXT("[Graphic] minute %s: clock %d:%02d, period %d, added time %d"), *Text, BoardClockMin, BoardClockSec, static_cast<int32>(GetMatchTitles().Period), BoardAddedMin);
	return Text;
}

void AFM27LiveBridgeActor::TakeBackGoals()
{
	// Ruled out, or the match went back
	GetMatchTitles().Goals.RemoveAll([this](const FFM27MatchTitles::FGoalNote& Goal) { return Goal.Number > (Goal.Side == 0 ? BoardHomeScore : BoardAwayScore); });
}

bool AFM27LiveBridgeActor::AreMatchTitlesOn() const
{
	return CVarFM27MatchTitles.GetValueOnGameThread() != 0;
}

/** Once per match frame, after the score */
void AFM27LiveBridgeActor::WatchMatchPeriod(const FFM27FrameSlot& Slot, int64 Generation, bool bReplay)
{
	FFM27MatchTitles& M = GetMatchTitles();
	const int32 Period = Slot.MatchPeriod;
	if (!bReplay)
	{
		WatchBoardBreak(Period, Generation);
	}
	if (M.Generation != Generation)
	{
		M.Generation = Generation;
		M.Goals.Reset();
		M.bOn = false;
		M.Announced = 0;
		M.Period = Period;		// joined in a break: nothing to announce
		BreakShotWantedSec = -1.0e9;
	}
	// Who plays, while the ball waits on the spot for the first time. In every camera.
	const bool bBeforeKickOff = Slot.ClockMinutes == 0 && Slot.ClockSeconds <= 2;
	const FVector Ball = FFM27Retargeter::UnityPosToUE5Cm(Slot.Ball.Pos);	// this frame's, LatestBallPosCm is still the one before
	const bool bWaits = bBeforeKickOff && !bReplay && (Slot.FrameFlags & EFM27FrameFlags::BallValid) != 0u && Ball.Size2D() < 40.0 && Ball.Z < 40.0;
	if (M.OpeningGeneration != Generation && (bWaits || !bBeforeKickOff))
	{
		M.OpeningGeneration = Generation;
		if (bWaits && AreMatchTitlesOn())
		{
			ShowMatchTitle(FString(), TitleWaitSec, TitleSec);
		}
	}
	if (M.bOn && (bReplay || (M.bOpening && !bWaits)))
	{
		EndMatchTitle();
	}
	if (bReplay || Period < 0 || Period == M.Period)
	{
		return;
	}
	M.Period = Period;
	BreakShotWantedSec = -1.0e9;
	if (M.bOn && !M.bOpening)
	{
		EndMatchTitle();
	}
	if (MatchShot.Kind == EFM27Shot::Break)
	{
		EndMatchShot();
	}
	const TCHAR* Heading = Period == FFM27MatchTitles::HalfTime ? TEXT("HALF-TIME") : Period == FFM27MatchTitles::ExtraTimeHalfTime ? TEXT("EXTRA TIME, HALF-TIME")
		: Period == FFM27MatchTitles::FullTime ? TEXT("FULL-TIME") : nullptr;
	const uint32 Bit = 1u << (Period & 31);
	if (Period == FFM27MatchTitles::ExtraTimeKickOff)
	{
		M.Announced &= ~(1u << FFM27MatchTitles::FullTime);		// the end comes once more
	}
	if (Heading && (M.Announced & Bit) == 0u && AreMatchTitlesOn())
	{
		M.Announced |= Bit;
		EndGoalGraphic();		// a goal just before the whistle
		ShowMatchTitle(Heading, 0.0, BreakSec);
		BreakShotWantedSec = PlaySec;
	}
}

/** Heading empty = the title before the kick-off, without a score */
void AFM27LiveBridgeActor::ShowMatchTitle(const FString& Heading, double WaitSec, double LongestSec)
{
	const UWorld* World = GetWorld();
	if (!World || !World->IsGameWorld())
	{
		return;
	}
	FFM27MatchTitles& M = GetMatchTitles();
	LoadClubNames();
	M.bOn = true;
	M.bOpening = Heading.IsEmpty();
	M.StartSec = PlaySec + WaitSec;
	M.LongestSec = LongestSec;
	M.Heading = Heading;
	M.Middle = Heading.IsEmpty() ? FString(TEXT("V")) : FString::Printf(TEXT("%d - %d"), BoardHomeScore, BoardAwayScore);
	M.Font.Reset(LoadObject<UFont>(nullptr, TEXT("/Engine/EngineFonts/Roboto.Roboto")));
	for (int32 Side = 0; Side < 2; ++Side)
	{
		const int32 TeamId = Side == 0 ? BoardHomeTeamId : BoardAwayTeamId;
		const TPair<FString, FString>* Club = ClubNames.IsValid() ? ClubNames->Names.Find(TeamId) : nullptr;
		M.Names[Side] = FText::FromString(Club ? Club->Key : FString(Side == 0 ? TEXT("Home") : TEXT("Away"))).ToUpper().ToString();
		M.Colors[Side] = Visible(Side == 0 ? CrowdHomePrimary : CrowdAwayPrimary);
		const FFM27ClubCrest* Crest = FindClubCrest(TeamId);
		M.Crests[Side].Set(Crest ? Crest->Pixels : TArray<FColor>(), Crest ? Crest->Size : FIntPoint::ZeroValue);
		// Only if all of them are known: a match that was joined late would show half of the truth.
		TArray<FString> Texts;
		int32 Known = 0;
		for (int32 i = 0; i < M.Goals.Num(); ++i)
		{
			const FFM27MatchTitles::FGoalNote& Goal = M.Goals[i];
			const auto SamePlayer = [&Goal](const FFM27MatchTitles::FGoalNote& Other) { return Other.Side == Goal.Side && Other.Name == Goal.Name; };
			if (Goal.Side != Side)
			{
				continue;
			}
			++Known;
			if (M.Goals.IndexOfByPredicate(SamePlayer) == i)	// TONALI 13', 50'. Without a name (own goals) only the minute
			{
				TArray<FString> Minutes;
				for (const FFM27MatchTitles::FGoalNote& Other : M.Goals)
				{
					if (SamePlayer(Other))
					{
						Minutes.Add(Other.Minute);
					}
				}
				Texts.Add((Goal.Name + TEXT(" ") + FString::Join(Minutes, TEXT(", "))).TrimStart());
			}
		}
		M.Scorers[Side].Reset();
		if (!Heading.IsEmpty() && Known > 0 && Known == (Side == 0 ? BoardHomeScore : BoardAwayScore))
		{
			const int32 InALine = FMath::Max(2, FMath::DivideAndRoundUp(Texts.Num(), MostLines));
			for (int32 i = 0; i < Texts.Num(); i += InALine)
			{
				M.Scorers[Side].Add(FString::Join(TArrayView<const FString>(Texts).Mid(i, InALine), TEXT("   ")));
			}
		}
	}
	UE_LOG(LogFM27LiveBridge, Log, TEXT("[Title] %s %s %s | %s | %s | %s"), *M.Names[0], *M.Middle, *M.Names[1], *M.Heading,
		*FString::Join(M.Scorers[0], TEXT(" / ")), *FString::Join(M.Scorers[1], TEXT(" / ")));
}

void AFM27LiveBridgeActor::EndMatchTitle()
{
	if (MatchTitles.IsValid())
	{
		MatchTitles->bOn = MatchTitles->bOn && PlaySec >= MatchTitles->StartSec;
		MatchTitles->LongestSec = FMath::Min(MatchTitles->LongestSec, FMath::Max(PlaySec - MatchTitles->StartSec, 0.0) + TitleOutSec);
	}
}

/** Called by the HUD, once per picture */
void AFM27LiveBridgeActor::DrawMatchTitle(UCanvas* Canvas)
{
	if (!Canvas || !Canvas->Canvas || !MatchTitles.IsValid() || !MatchTitles->bOn)
	{
		return;
	}
	FFM27MatchTitles& M = *MatchTitles;
	const double T = PlaySec - M.StartSec;
	if (CVarFM27MatchTitles.GetValueOnGameThread() == 0 || !bHasLastSlot || T > M.LongestSec)
	{
		M.bOn = false;
		return;
	}
	if (T <= 0.0)
	{
		return;
	}
	const double Open = FMath::Min(EaseOut(T / TitleInSec), EaseOut((M.LongestSec - T) / TitleOutSec));
	const float Alpha = static_cast<float>(FMath::Clamp((Open - 0.85) / 0.15, 0.0, 1.0));	// not before the panel is wide enough
	const double S = Canvas->ClipY / 1080.0;
	const double Mid = 0.5 * Canvas->ClipX;
	const bool bSecond = !M.Heading.IsEmpty();
	const double RowH = NameHeightPx * S;
	const double BarH = 6.0 * S;
	const int32 Lines = FMath::Max3(1, M.Scorers[0].Num(), M.Scorers[1].Num());
	const double LineH = 34.0 * S;
	const double SecondH = bSecond ? DetailHeightPx * S + (Lines - 1) * LineH : 0.0;
	const double Y = BottomPx * S - SecondH - BarH - RowH;
	const double Half = HalfWidthPx * S * Open;		// opens from the middle
	const double MiddleW = MiddleWidthPx * S;
	const double CrestW = CrestWidthPx * S;
	const double PanelH = RowH + BarH + SecondH;
	FCanvas* C = Canvas->Canvas;
	const FLinearColor White(1.0f, 1.0f, 1.0f, Alpha);

	Box(C, Mid - Half, Y, 2.0 * Half, PanelH, PanelColor);
	for (int32 Side = 0; Side < 2; ++Side)
	{
		const double Sign = Side == 0 ? -1.0 : 1.0;
		Box(C, Side == 0 ? Mid - Half : Mid, Y + RowH, Half, BarH, M.Colors[Side]);
		const double CrestX = Mid + Sign * Half - (Side == 0 ? 0.0 : CrestW);
		if (M.Crests[Side].Texture.IsValid() && Alpha > 0.0f)
		{
			M.Crests[Side].Draw(C, CrestX, Y, CrestW, PanelH, CrestW, Alpha);
		}
		const double NameX = Mid + Sign * (0.5 * MiddleW + PadPx * S);
		Write(C, M.Font.Get(), M.Names[Side], FitFont(TEXT("BoldCondensed"), M.Names[Side], 44.0, NameWidthPx, S), NameX, Y + 0.5 * RowH, White, Side == 0 ? 1.0 : 0.0);
		for (int32 Line = 0; bSecond && Line < M.Scorers[Side].Num(); ++Line)
		{
			const double LineY = Y + RowH + BarH + 0.5 * SecondH + (Line - 0.5 * (M.Scorers[Side].Num() - 1)) * LineH;
			Write(C, M.Font.Get(), M.Scorers[Side][Line], FitFont(TEXT("Bold"), M.Scorers[Side][Line], 26.0, ScorerWidthPx, S), NameX, LineY, White, Side == 0 ? 1.0 : 0.0);
		}
	}
	const double BoxHalf = FMath::Min(0.5 * MiddleW, Half);
	Box(C, Mid - BoxHalf, Y, 2.0 * BoxHalf, RowH + BarH, CrestColor);
	Write(C, M.Font.Get(), M.Middle, Font(TEXT("BoldCondensed"), 50.0, S), Mid, Y + 0.5 * RowH, FLinearColor(0.01f, 0.01f, 0.015f, Alpha), 0.5);
	if (bSecond)
	{
		Write(C, M.Font.Get(), M.Heading, FitFont(TEXT("Bold"), M.Heading, 26.0, MiddleWidthPx + 10.0, S), Mid, Y + RowH + BarH + 0.5 * SecondH, White, 0.5);
	}
}
