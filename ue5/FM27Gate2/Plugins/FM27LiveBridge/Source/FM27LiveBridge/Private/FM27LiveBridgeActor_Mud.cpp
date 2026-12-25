#include "FM27LiveBridgeActor.h"

#include "Engine/SkeletalMesh.h"
#include "FM27LiveBridgeModule.h"
#include "FM27PoseableMeshComponent.h"
#include "Math/RandomStream.h"
#include "ReferenceSkeleton.h"

// ============================================================================
// Dirt of the ground on kit and skin. Whatever part of a player touches the grass takes dirt, more while it slides, in rain and on a bad
// pitch. Falls that FM27 did not show, because it jumps from highlight to highlight, are drawn by lot from the minutes in between. Socks and
// boots get dirty with the minutes played. The materials draw it (GROUND_HLSL in build_gate3_live_scene.py).
// ============================================================================

static TAutoConsoleVariable<int32> CVarFM27KitMud(
	TEXT("r.FM27.KitMud"), 1,
	TEXT("1 = kits and skin get dirty where the body touches the ground, more in rain and on bad pitches, 0 = the faint stains from before 26 Dec 2026. Can be changed during a match."));

static TAutoConsoleVariable<float> CVarFM27KitMudAmount(
	TEXT("r.FM27.KitMudAmount"), 1.0f,
	TEXT("How dirty players get: 0.5 = half as much, 2 = twice as much. Counts for new dirt."));

static TAutoConsoleVariable<int32> CVarFM27KitMudLog(
	TEXT("r.FM27.KitMudLog"), 0,
	TEXT("1 = writes to the log which parts of whom touch the ground and every fall drawn by lot."));

namespace
{
	/** In the order in which the materials unpack them, three to a number */
	enum EMudZone : int32 { HipL, HipR, ThighL, ThighR, BackL, BackR, Chest, ArmL, ArmR, KneeL, KneeR, CalfL, CalfR, LegL, LegR, MudZoneCount };

	/** A point on the surface of the body at rest (cm: x to the left, y forward, z up), the bone it moves with, the part it dirties, and how
	 *  close to the ground counts as touching it: in FM27's falls hip and back lie up to 12 cm above the grass, knees and elbows on it. The
	 *  right side is mirrored. The skeleton at rest is the same for all ten bodies. */
	struct FMudPoint
	{
		EMudZone Zone;
		const TCHAR* Bone;
		FVector At;
		double TouchZCm;
	};
	const FMudPoint MudPoints[] = {
		{ HipL, TEXT("thigh"), FVector(18.0, -5.0, 88.0), 13.0 },
		{ HipL, TEXT("pelvis"), FVector(9.0, -13.0, 88.0), 13.0 },
		{ HipL, TEXT("thigh"), FVector(19.0, -3.0, 71.0), 13.0 },
		{ ThighL, TEXT("thigh"), FVector(12.0, 7.0, 70.0), 9.0 },
		{ BackL, TEXT("spine_05"), FVector(12.0, -12.0, 133.0), 12.0 },
		{ BackL, TEXT("spine_02"), FVector(8.0, -11.0, 109.0), 12.0 },
		{ Chest, TEXT("spine_05"), FVector(7.0, 12.0, 128.0), 10.0 },
		{ Chest, TEXT("spine_02"), FVector(6.0, 11.0, 108.0), 10.0 },
		{ ArmL, TEXT("lowerarm"), FVector(37.0, -6.0, 120.0), 8.0 },
		{ ArmL, TEXT("lowerarm"), FVector(44.0, 3.0, 111.0), 8.0 },
		{ ArmL, TEXT("upperarm"), FVector(29.0, -4.0, 137.0), 8.0 },
		{ KneeL, TEXT("calf"), FVector(12.5, 7.0, 49.0), 8.0 },
		{ CalfL, TEXT("calf"), FVector(18.0, -2.0, 30.0), 8.0 },
	};
	constexpr int32 MudPointCount = UE_ARRAY_COUNT(MudPoints);

	EMudZone OtherSide(EMudZone Zone)
	{
		return Zone == Chest ? Chest : static_cast<EMudZone>(Zone + 1);
	}

	int32 PlayerKey(int32 UniqueId, int32 EntityIndex)
	{
		return UniqueId > 0 ? UniqueId : -1 - EntityIndex;
	}

	void AddMud(float& Amount, float More)
	{
		Amount += (1.0f - Amount) * FMath::Clamp(More, 0.0f, 1.0f);
	}
}

/** How much a pitch dirties whoever falls on it: 0.45 dry and in good order, 1 in rain, more on mud. Artificial grass has little to give. */
float AFM27LiveBridgeActor::GetMudStrength() const
{
	float Surface = 1.0f;
	switch (GetEffectivePitchSurfaceType())
	{
	case 8: Surface = 0.8f; break;		// hybrid
	case 2: Surface = 0.6f; break;		// 3G
	case 3: Surface = 0.25f; break;		// 4G
	case 6: Surface = 1.2f; break;		// clay
	default: break;
	}
	const float Bad = 1.0f - FMath::Clamp(GetEffectivePitchConditionRating() / 200.0f, 0.0f, 1.0f);
	return (0.45f + 0.55f * LastEffectiveWetness + 0.40f * Bad) * Surface * FMath::Max(CVarFM27KitMudAmount.GetValueOnGameThread(), 0.0f);
}

void AFM27LiveBridgeActor::ResetPlayerMud()
{
	PlayerMud.Reset();
	UnseenMinutes.Reset();
	PlayerMudTouch.Reset();
	MudClockMinutes = 0.0f;
}

/** Once per match frame, after UpdateMinutesPlayed: a clock that jumps ahead has left out minutes in which players fell as well. */
void AFM27LiveBridgeActor::UpdateMudClock(float ClockMinutes, bool bReplay)
{
	if (bReplay || ClockMinutes <= MudClockMinutes)
	{
		return;
	}
	if (ClockMinutes - MudClockMinutes > 0.15f)
	{
		UnseenMinutes.Add(FVector2f(MudClockMinutes, ClockMinutes));
	}
	MudClockMinutes = ClockMinutes;
}

/** One fall the viewer did not see. Which parts it dirties: a slide on one side is the most frequent, then the knees and the back. */
void AFM27LiveBridgeActor::DrawFall(FFM27PlayerMud& Mud, FRandomStream& Luck, float Strength) const
{
	const int32 Side = Luck.FRand() < 0.5f ? 0 : 1;
	const float Hard = Strength * Luck.FRandRange(0.6f, 1.05f);
	const float Kind = Luck.FRand();
	auto Add = [&Mud, &Luck, Hard](int32 Zone, float Share) { AddMud(Mud.Zones[Zone], Hard * Share * Luck.FRandRange(0.7f, 1.1f)); };
	if (Kind < 0.45f)
	{
		Add(HipL + Side, 1.0f);
		Add(CalfL + Side, 0.7f);
		if (Luck.FRand() < 0.5f) { Add(ArmL + Side, 0.7f); }
	}
	else if (Kind < 0.65f)
	{
		Add(KneeL + Side, 0.9f);
		Add(KneeL + 1 - Side, 0.35f);
		if (Luck.FRand() < 0.4f) { Add(ThighL + Side, 0.7f); }
	}
	else if (Kind < 0.82f)
	{
		Add(BackL + Side, 0.95f);
		Add(HipL + Side, 0.5f);
		Add(ArmL + Side, 0.55f);
	}
	else if (Kind < 0.92f)
	{
		Add(Chest, 0.75f);
		Add(ThighL + Side, 0.6f);
		Add(ArmL + Side, 0.5f);
	}
	else
	{
		Add(ArmL + Side, 0.8f);
	}
}

AFM27LiveBridgeActor::FFM27PlayerMud& AFM27LiveBridgeActor::GetPlayerMud(int32 EntityIndex)
{
	const int32 Key = PlayerKey(EntityLastUniqueIds[EntityIndex], EntityIndex);
	FFM27PlayerMud& Mud = PlayerMud.FindOrAdd(Key);
	if (Mud.GapsDone < UnseenMinutes.Num())
	{
		// The same player falls in the same minutes whenever the match is watched; the weather decides how many of these falls count.
		const float Strength = GetMudStrength();
		const float FallsPer90 = FMath::Min((0.9f + 1.9f * LastEffectiveWetness + 1.1f * FMath::Clamp(1.0f - GetEffectivePitchConditionRating() / 200.0f, 0.0f, 1.0f))
			* (EntityIsGoalkeeper[EntityIndex] ? 1.6f : 1.0f), 6.0f);
		const float CameOn = MudClockMinutes - GetMinutesPlayed(EntityIndex);
		const uint32 Seed = HashCombine(HashCombine(GetTypeHash(Key), GetTypeHash(SweatMatchTeams)), GetTypeHash(FeedDayOfYear));
		FRandomStream Luck(static_cast<int32>(Seed));
		float Minute = 0.0f;
		for (uint32 Chance = 0; ; ++Chance)
		{
			Minute -= FMath::Loge(FMath::Max(Luck.FRand(), 0.0001f)) * 15.0f;	// six chances in 90 minutes
			// Its own seed: taken from Luck, its first number would be the one the next minute is made of
			FRandomStream Fall(static_cast<int32>(HashCombine(Seed, GetTypeHash(Chance * 7919u + 101u))));
			if (Minute > MudClockMinutes)
			{
				break;
			}
			bool bUnseen = false;
			for (int32 g = Mud.GapsDone; g < UnseenMinutes.Num(); ++g)
			{
				bUnseen |= Minute > UnseenMinutes[g].X && Minute <= UnseenMinutes[g].Y;
			}
			if (bUnseen && Minute > CameOn && Fall.FRand() * 6.0f < FallsPer90)
			{
				DrawFall(Mud, Fall, Strength);
				if (CVarFM27KitMudLog.GetValueOnGameThread() != 0)
				{
					UE_LOG(LogFM27LiveBridge, Log, TEXT("Kit mud: player %d fell unseen in minute %.0f, strength %.2f"), EntityIndex, Minute, Strength);
				}
			}
		}
		Mud.GapsDone = UnseenMinutes.Num();
	}
	return Mud;
}

/** Follows the parts of a player that can touch the ground, once per match frame. Nothing to do for whoever is on his feet. */
void AFM27LiveBridgeActor::TrackPlayerMud(int32 EntityIndex, float PelvisZ, float Dt)
{
	if (PlayerMudTouch.Num() == 0)
	{
		PlayerMudTouch.SetNum(FM27_MAX_ENTITIES);
	}
	const UFM27PoseableMeshComponent* PoseComp = EntityPoseComps[EntityIndex];
	const USkeletalMesh* Mesh = PoseComp ? Cast<USkeletalMesh>(PoseComp->GetSkinnedAsset()) : nullptr;
	// A knee on the ground needs the hip below 75 cm, everything else lies lower still
	if (!Mesh || PelvisZ > 75.0f || Dt <= 0.0f)
	{
		PlayerMudTouch[EntityIndex].bValid = false;
		if (PelvisZ > 88.0f)
		{
			PlayerMudTouch[EntityIndex].Down = 0;		// on his feet again: whatever touches the ground next is a new fall
		}
		return;
	}
	const TArray<FTransform>& Bones = PoseComp->GetComponentSpaceTransforms();
	const TArray<FMatrix44f>& ToBone = Mesh->GetRefBasesInvMatrix();
	const FTransform ToWorld = PoseComp->GetComponentTransform();
	const float Strength = GetMudStrength();
	FFM27PlayerMud& Mud = GetPlayerMud(EntityIndex);
	FFM27MudTouch& Before = PlayerMudTouch[EntityIndex];
	static_assert(MudPointCount * 2 <= FM27_MUD_POINTS && MudZoneCount == FM27_MUD_ZONES, "the header reserves the room");
	static TArray<FName> Names;		// left, right, left, ...
	if (Names.IsEmpty())
	{
		for (int32 k = 0; k < MudPointCount * 2; ++k)
		{
			const FString Bone(MudPoints[k / 2].Bone);
			const bool bMiddle = Bone.StartsWith(TEXT("spine")) || Bone == TEXT("pelvis");
			Names.Add(FName(*(bMiddle ? Bone : Bone + ((k & 1) != 0 ? TEXT("_r") : TEXT("_l")))));
		}
	}
	float More[MudZoneCount] = {};		// a part with several points on the ground gets no dirtier than its fastest one
	for (int32 k = 0; k < MudPointCount * 2; ++k)
	{
		const FMudPoint& Point = MudPoints[k / 2];
		const bool bRight = (k & 1) != 0;
		const int32 Bone = PoseComp->GetBoneIndex(Names[k]);
		if (!Bones.IsValidIndex(Bone) || !ToBone.IsValidIndex(Bone))
		{
			continue;
		}
		const FVector AtRest(bRight ? -Point.At.X : Point.At.X, Point.At.Y, Point.At.Z);
		const FVector Now = ToWorld.TransformPosition(Bones[Bone].TransformPosition(FVector(ToBone[Bone].TransformPosition(FVector3f(AtRest)))));
		const float SpeedM = Before.bValid ? static_cast<float>(FVector::Dist2D(Now, Before.At[k])) * 0.01f / Dt : 0.0f;
		Before.At[k] = Now;
		if (Now.Z > Point.TouchZCm + 8.0)
		{
			Before.Down &= ~(1u << k);
		}
		if (Now.Z > Point.TouchZCm || SpeedM > 14.0f)		// faster is a jump in the data
		{
			continue;
		}
		const EMudZone Zone = bRight ? OtherSide(Point.Zone) : Point.Zone;
		// The landing leaves a print and sliding makes it bigger, lying still adds hardly anything
		const bool bLands = (Before.Down & (1u << k)) == 0;
		Before.Down |= 1u << k;
		More[Zone] = FMath::Max(More[Zone], Strength * ((bLands ? 0.20f : 0.0f) + (0.01f + 0.50f * FMath::Min(SpeedM, 5.0f)) * Dt));
		if (CVarFM27KitMudLog.GetValueOnGameThread() != 0)
		{
			UE_LOG(LogFM27LiveBridge, Log, TEXT("Kit mud: player %d zone %d point %d, %.1f cm high, %.1f m/s, now %.2f"), EntityIndex, static_cast<int32>(Zone), k, Now.Z, SpeedM, Mud.Zones[Zone]);
		}
	}
	for (int32 z = 0; z < MudZoneCount; ++z)
	{
		AddMud(Mud.Zones[z], More[z]);
	}
	Before.bValid = true;
}

/** Sends a player's dirt to his materials. Slot 0 is the dirt of the boots, slot 1 belongs to the old look. */
void AFM27LiveBridgeActor::PushPlayerMud(int32 EntityIndex)
{
	UFM27PoseableMeshComponent* PoseComp = EntityPoseComps[EntityIndex];
	const bool bOn = CVarFM27KitMud.GetValueOnGameThread() != 0 && bEnablePlayerKitStains;
	float Packed[5] = {};
	if (bOn)
	{
		FFM27PlayerMud& Mud = GetPlayerMud(EntityIndex);
		const float Minutes = GetMinutesPlayed(EntityIndex);
		const float Strength = GetMudStrength();
		// A dry pitch hardly dirties socks, a wet one does it to the knee. No two legs are alike.
		const float Run = FMath::Cube(FMath::Clamp(Strength, 0.0f, 1.25f)) * 0.72f * FMath::Pow(FMath::Clamp(Minutes / 90.0f, 0.0f, 1.2f), 0.6f) * (EntityIsGoalkeeper[EntityIndex] ? 0.75f : 1.0f);
		const float Luck = FMath::Frac(EntityStainSeed[EntityIndex] * 0.53f);
		Mud.Zones[LegL] = FMath::Max(Mud.Zones[LegL], FMath::Clamp(Run * FMath::Lerp(0.55f, 1.35f, Luck), 0.0f, 1.0f));
		Mud.Zones[LegR] = FMath::Max(Mud.Zones[LegR], FMath::Clamp(Run * FMath::Lerp(1.35f, 0.55f, Luck), 0.0f, 1.0f));
		Mud.Boots = FMath::Max(Mud.Boots, FMath::Clamp((1.0f - FMath::Exp(-Minutes / 22.0f)) * (0.02f + 0.85f * Strength), 0.0f, 1.0f));
		for (int32 z = 0; z < MudZoneCount; ++z)
		{
			Packed[z / 3] += static_cast<float>(FMath::RoundToInt32(FMath::Clamp(Mud.Zones[z], 0.0f, 1.0f) * 255.0f) << (8 * (z % 3)));
		}
		PoseComp->SetCustomPrimitiveDataFloat(0, Mud.Boots);
		PoseComp->SetCustomPrimitiveDataFloat(1, 0.0f);
		PoseComp->SetCustomPrimitiveDataFloat(23, static_cast<float>(GetEffectivePitchSurfaceType()));
		PoseComp->SetCustomPrimitiveDataFloat(24, LastEffectiveWetness);
	}
	for (int32 k = 0; k < 5; ++k)
	{
		PoseComp->SetCustomPrimitiveDataFloat(17 + k, Packed[k]);
	}
	PoseComp->SetCustomPrimitiveDataFloat(22, bOn ? 1.0f : 0.0f);
}

#if WITH_EDITOR
/** ke * SeedPlayerMudForTest <zones> <legs>: every part of everybody this dirty. zones below 0: this many falls by lot instead */
void AFM27LiveBridgeActor::SeedPlayerMudForTest(float Zones, float Legs)
{
	for (int32 i = 0; i < static_cast<int32>(FM27_MAX_ENTITIES); ++i)
	{
		if (!EntityPoseComps.IsValidIndex(i) || !IsValid(EntityPoseComps[i]))
		{
			continue;
		}
		FFM27PlayerMud& Mud = GetPlayerMud(i);
		const int32 GapsDone = Mud.GapsDone;
		Mud = FFM27PlayerMud();
		Mud.GapsDone = GapsDone;
		FRandomStream Luck(i * 7919 + 17);
		for (int32 z = 0; z < LegL && Zones > 0.0f; ++z)
		{
			Mud.Zones[z] = FMath::Min(Zones, 1.0f);
		}
		for (int32 k = 0; k < FMath::RoundToInt32(-Zones); ++k)
		{
			DrawFall(Mud, Luck, GetMudStrength());
		}
		Mud.Zones[LegL] = Mud.Zones[LegR] = Mud.Boots = Legs;
		PushPlayerSurfaceCustomData(i, false);
	}
}
#endif // WITH_EDITOR
