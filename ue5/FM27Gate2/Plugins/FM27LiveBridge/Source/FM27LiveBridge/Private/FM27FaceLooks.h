#pragma once

#include "CoreMinimal.h"
#include "FM27LiveBridgeSchema.h"

// Which generated face a player without a face pack head wears: MI_Face_<name> in /Game/Gate3/Faces, made from Epic's
// MetaHuman face generator by own_faces.py (the names and counts there must match the table below).
namespace FM27Face
{
	struct FGroup
	{
		const TCHAR* Name;
		uint32 Count;
	};

	// [woman][fair, mid, dark]
	inline constexpr FGroup GGroups[2][3] = {
		{ { TEXT("M_Fair"), 5u }, { TEXT("M_Mid"), 3u }, { TEXT("M_Dark"), 4u } },
		{ { TEXT("F_Fair"), 2u }, { TEXT("F_Mid"), 1u }, { TEXT("F_Dark"), 1u } },
	};

	// The same person always gets the same face. FM27's tones: White1..5 = 0..4, Latin1..7 = 5..11, African1..8 = 12..19.
	inline FString PickFace(const FFM27EntityAppearance& App, bool bFemale, int32 UniqueId)
	{
		const bool bHasTone = (App.AppearanceFlags & EFM27EntityAppearanceFlags::HasAppearanceData) != 0u && App.SkinTone < 20u;
		const uint8 Tone = bHasTone ? App.SkinTone : 3u;
		const FGroup& Group = GGroups[bFemale ? 1 : 0][Tone < 5u ? 0 : (Tone < 12u ? 1 : 2)];
		const uint32 Seed = (static_cast<uint32>(UniqueId) * 2654435761u) >> 12;	// as in FM27Hair::PickLook
		return FString::Printf(TEXT("%s%u"), Group.Name, (Seed >> 8) % Group.Count + 1u);
	}
}
