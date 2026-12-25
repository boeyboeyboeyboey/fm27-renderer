// How wet players are: skin and shirt separately (wiki/fm-look-diagnosis.md, "Sweat references").
// Skin shines after running in every climate. Shirts soak only where sweat cannot dry: humid air without much wind.

#include "FM27LiveBridgeActor.h"
#include "FM27LiveBridgeModule.h"

#include "FM27DewPointTable.inl"

namespace
{
	constexpr float kSkinTemperatureC = 35.5f;
	// Ground-level wind when the game sends none, which is usual (0 in every match recorded so far).
	constexpr float kUsualWindMs = 2.5f;
	constexpr float kRunningAirMs = 2.0f;

	/** Players without an ID are told apart by their slot. */
	int32 SweatPlayerKey(int32 UniqueId, int32 EntityIndex)
	{
		return UniqueId > 0 ? UniqueId : -1 - EntityIndex;
	}

	float VapourPressureKPa(float TempC)
	{
		return 0.61078f * FMath::Exp(17.27f * TempC / (TempC + 237.3f));
	}

	/** Average dew point of the month at a place, mixed between the four nearest table points. */
	float AverageDewPointC(float Latitude, float Longitude, int32 DayOfYear)
	{
		const int32 Month = FMath::Clamp((DayOfYear - 1) * 12 / 365, 0, 11);
		const int32 Rows = UE_ARRAY_COUNT(GDewPointRows);
		constexpr int32 Cols = 144;
		const float Row = FMath::Clamp((Latitude + 50.0f) / 2.5f, 0.0f, static_cast<float>(Rows - 1));
		const float Col = FMath::Fmod(Longitude + 540.0f, 360.0f) / 2.5f;
		const int32 R0 = FMath::Min(static_cast<int32>(Row), Rows - 2);
		const int32 C0 = static_cast<int32>(Col) % Cols;
		auto At = [Month](int32 R, int32 C) { return static_cast<float>(GDewPointRows[R][(C % Cols) * 12 + Month]) - 80.0f; };
		const float ColMix = Col - FMath::FloorToFloat(Col);
		return FMath::Lerp(FMath::Lerp(At(R0, C0), At(R0, C0 + 1), ColMix), FMath::Lerp(At(R0 + 1, C0), At(R0 + 1, C0 + 1), ColMix), Row - R0);
	}
}

void AFM27LiveBridgeActor::UpdateMinutesPlayed(const FFM27FrameSlot& Slot, const FFM27MatchMetaBlock& Meta, float ClockMinutes)
{
	const int64 Teams = (static_cast<int64>(Meta.HomeTeamId) << 32) | static_cast<uint32>(Meta.AwayTeamId);
	// A new setup block is not always a new match, so a match is told by its teams and by a clock that starts again.
	// A replay within the match also turns the clock back: players then look as they did at that minute, and nobody is forgotten.
	const bool bReplayInMatch = (Slot.FrameFlags & EFM27FrameFlags::IsReplay) != 0u && Meta.MatchGeneration == SweatMatchGeneration;
	if (Teams != SweatMatchTeams || (ClockMinutes < SweatClockMinutes - 10.0f && !bReplayInMatch))
	{
		SweatMatchTeams = Teams;
		CameOnMinute.Reset();
		ResetPlayerMud();
		SweatMatchFrames = 0;
	}
	SweatMatchGeneration = Meta.MatchGeneration;
	SweatClockMinutes = ClockMinutes;
	bool bAnyPlayer = false;
	for (uint32 i = 0; i < FM27_MAX_ENTITIES; ++i)
	{
		const uint32 Flags = Slot.Entities[i].EntityFlags;
		constexpr uint32 Need = EFM27EntityFrameFlags::Valid | EFM27EntityFrameFlags::OnPitch | EFM27EntityFrameFlags::IsPlayer;
		if ((Flags & Need) == Need)
		{
			bAnyPlayer = true;
			// Whoever is there when we first see the match has played from the start; later arrivals are substitutes.
			CameOnMinute.FindOrAdd(SweatPlayerKey(EntityLastUniqueIds[i], i), SweatMatchFrames < 120 ? 0.0f : ClockMinutes);
		}
	}
	SweatMatchFrames += bAnyPlayer ? 1 : 0;
}

float AFM27LiveBridgeActor::GetMinutesPlayed(int32 EntityIndex) const
{
	if (ManualMinutesPlayed >= 0.0f)
	{
		return ManualMinutesPlayed;
	}
	const float* CameOn = CameOnMinute.Find(SweatPlayerKey(EntityLastUniqueIds[EntityIndex], EntityIndex));
	return CameOn ? FMath::Clamp(SweatClockMinutes - *CameOn, 0.0f, 125.0f) : 0.0f;
}

float AFM27LiveBridgeActor::GetDewPointC() const
{
	float DewPointC = 8.0f; // an average day in England, for clips that hold no climate
	if (ManualDewPointC > -90.0f)
	{
		DewPointC = ManualDewPointC;
	}
	else if (bFeedHasClimate)
	{
		DewPointC = AverageDewPointC(FeedLatitude, FeedLongitude, FeedDayOfYear);
	}
	return FMath::Min(DewPointC, GetEffectiveAmbientTemperatureC() - 0.5f);
}

float AFM27LiveBridgeActor::GetSweatDryingPower() const
{
	const float WindMs = FMath::Max(kUsualWindMs, CachedWindStrength * 8.0f);
	return (VapourPressureKPa(kSkinTemperatureC) - VapourPressureKPa(GetDewPointC())) * FMath::Sqrt(WindMs + kRunningAirMs);
}

/** What skin and shirt share: people differ, goalkeepers run less, and warm weather makes everyone sweat more. */
float AFM27LiveBridgeActor::GetSweatRate(int32 EntityIndex) const
{
	const float TempC = GetEffectiveAmbientTemperatureC();
	const float Heat = TempC < 22.0f ? FMath::Lerp(0.6f, 1.0f, FMath::Clamp(TempC / 22.0f, 0.0f, 1.0f)) : FMath::Lerp(1.0f, 1.15f, FMath::Clamp((TempC - 22.0f) / 12.0f, 0.0f, 1.0f));
	const float Person = 0.85f + 0.30f * FMath::Frac(EntityStainSeed[EntityIndex] * 0.37f);
	return Heat * Person * (EntityIsGoalkeeper[EntityIndex] ? 0.65f : 1.0f);
}

float AFM27LiveBridgeActor::GetSkinSweat(int32 EntityIndex) const
{
	if (!bEnablePlayerSweat)
	{
		return 0.0f;
	}
	// The owner picked the look at level 0.9: a mild match gets there after about 75 minutes.
	const float Sweat = ManualSweatLevel >= 0.0f ? ManualSweatLevel
		: FMath::Clamp((0.05f + 0.93f * (1.0f - FMath::Exp(-GetMinutesPlayed(EntityIndex) / 30.0f))) * GetSweatRate(EntityIndex), 0.0f, 1.0f);
	return 1.0f - (1.0f - Sweat) * (1.0f - 0.55f * RainOnPlayers);
}

float AFM27LiveBridgeActor::GetShirtSoak(int32 EntityIndex) const
{
	if (!bEnablePlayerSweat)
	{
		return 0.0f;
	}
	// Drying power in the reference photos: soaked shirts 5.5 to 6.0, crisp ones 8.2 and up.
	const float Trapped = FMath::Lerp(1.0f, 0.18f, FMath::SmoothStep(5.5f, 8.5f, GetSweatDryingPower()));
	const float Soak = ManualSweatLevel >= 0.0f ? ManualSweatLevel
		: FMath::Clamp((1.0f - FMath::Exp(-GetMinutesPlayed(EntityIndex) / 28.0f)) * Trapped * GetSweatRate(EntityIndex), 0.0f, 1.0f);
	return 1.0f - (1.0f - Soak) * (1.0f - 0.9f * RainOnPlayers);
}

#if WITH_EDITOR
void AFM27LiveBridgeActor::SetSweatConditionsForTest(float TempC, float DewPointC, float MinutesPlayed)
{
	SetAmbientTemperatureForTest(TempC);
	ManualDewPointC = DewPointC;
	ManualMinutesPlayed = MinutesPlayed;
	ManualSweatLevel = -1.0f;
	for (int32 i = 0; i < static_cast<int32>(FM27_MAX_ENTITIES); ++i)
	{
		PushPlayerSurfaceCustomData(i, false);
	}
}
#endif // WITH_EDITOR
