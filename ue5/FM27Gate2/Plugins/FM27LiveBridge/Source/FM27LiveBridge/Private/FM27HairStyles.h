#pragma once

#include "CoreMinimal.h"
#include "FM27LiveBridgeSchema.h"

// Which hair, beard and eyebrows a player without a face pack head wears (assets in /Game/Gate3/Hair, made by
// prepare_hair_styles.py from Epic's MetaHuman cards).
//
// FM27 sends a hair length and a number. The number is a place in one of its own style lists (the *_HairRegistry assets in
// its aa folder, read 16 Dec 2026): one list for players the game made up, one for real people, one for managers. The
// lists below hold those places as length * 20 + the number in FM27's file name (Short_07 = 27).
namespace FM27Hair
{
	struct FLook
	{
		const TCHAR* Hair = nullptr;        // SM_Hair_<name>, nullptr = none
		const TCHAR* HairPaint = nullptr;   // T_Paint_<name> on the scalp
		const TCHAR* Beard = nullptr;
		const TCHAR* FacialPaint = nullptr;
		const TCHAR* BrowPaint = nullptr;
	};

	// Offset in cm and scale of each body's head against the one the hair was placed on (male body type 2). From fit.json.
	struct FPlace { double Y; double Z; double Scale; };
	inline constexpr FPlace GPlace[2][5] = {
		{ { -0.113, 0.054, 0.99588 }, { -0.076, 0.047, 0.99663 }, { 0.0, 0.0, 1.0 }, { 0.057, -0.051, 1.00357 }, { 0.134, -0.039, 1.00326 } },
		{ { -1.077, 0.290, 0.98974 }, { -1.039, 0.300, 0.98884 }, { -0.983, 0.270, 0.99073 }, { -0.927, 0.229, 0.99362 }, { -0.881, 0.220, 0.99429 } },
	};

	inline constexpr uint8 GMenNewgen[] = { 0, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34,
		41, 42, 43, 44, 45, 46, 47, 61, 62, 63, 64, 65, 66, 67, 68, 69, 70, 71 };
	inline constexpr uint8 GMenReal[] = { 61, 62, 63, 64, 65, 66, 67, 42, 43, 44, 45, 46, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34,
		68, 69, 70, 71, 47, 22, 72 };
	inline constexpr uint8 GMenManager[] = { 0, 27, 23, 32, 22, 24, 25, 28, 30, 43, 42, 44, 34, 26, 29, 63, 31, 33, 64, 66, 62, 61,
		46, 45, 67, 65, 47, 68, 69, 70, 71, 41 };
	inline constexpr uint8 GWomenNewgen[] = { 22, 23, 24, 25, 41, 42, 43, 44, 45, 46, 47, 48, 49, 50,
		61, 62, 63, 64, 65, 66, 67, 68, 69, 70, 71, 72, 73, 74, 75, 76 };
	inline constexpr uint8 GWomenReal[] = { 61, 62, 63, 64, 65, 66, 67, 68, 69, 70, 71, 72, 41, 42, 43, 44, 45, 46, 47, 48, 49,
		22, 23, 24, 25, 50, 73, 74, 75, 76 };
	inline constexpr uint8 GWomenManager[] = { 22, 25, 24, 23, 43, 72, 45, 47, 42, 46, 41, 49, 44, 65, 67, 64, 66, 62, 48, 69, 63,
		71, 70, 68, 61, 50, 73, 74, 75, 76, 0 };

	// FM27 style -> nearest Epic style, matched by eye on renders of FM27's own hair. "Buzz" has no cards, only paint.
	inline const TCHAR* ManStyle(uint8 Code)
	{
		static const TCHAR* const Short[] = { TEXT("AfroFade"), TEXT("Messy"), TEXT("CurlyFade"), TEXT("BrushCut"), TEXT("Coil"), TEXT("Buzz"),
			TEXT("AfroFade"), TEXT("SideSweep"), TEXT("SlickBack"), TEXT("SweptUp"), TEXT("Clean"), TEXT("Casual"), TEXT("Pixie") };
		static const TCHAR* const Medium[] = { TEXT("AfroSmall"), TEXT("BobLayered"), TEXT("SlickBack"), TEXT("Coil"), TEXT("Afro"), TEXT("Layered"), TEXT("Braids") };
		static const TCHAR* const Long[] = { TEXT("Ponytail"), TEXT("Braids"), TEXT("PulledBack"), TEXT("Layered"), TEXT("Cornrows"), TEXT("Layered"),
			TEXT("BobCurly"), TEXT("Braids"), TEXT("UpdoBuns"), TEXT("Braids"), TEXT("Cornrows"), TEXT("Layered") };
		const int32 No = Code % 20;
		if (Code > 60 && No >= 1 && No <= UE_ARRAY_COUNT(Long)) { return Long[No - 1]; }
		if (Code > 40 && Code < 60 && No <= UE_ARRAY_COUNT(Medium)) { return Medium[No - 1]; }
		if (Code > 21 && Code < 40 && No - 2 < UE_ARRAY_COUNT(Short)) { return Short[No - 2]; }
		return nullptr;
	}

	inline const TCHAR* WomanStyle(uint8 Code)
	{
		static const TCHAR* const Short[] = { TEXT("AfroFade"), TEXT("SideSweep"), TEXT("Pixie"), TEXT("Cornrows") };
		static const TCHAR* const Medium[] = { TEXT("UpdoBuns"), TEXT("UpdoBraids"), TEXT("UpdoBuns"), TEXT("Updo"), TEXT("HalfUp"), TEXT("BobBangs"),
			TEXT("AfroSmall"), TEXT("UpdoBuns"), TEXT("BobStraight"), TEXT("Cornrows") };
		static const TCHAR* const Long[] = { TEXT("Cornrows"), TEXT("Ponytail"), TEXT("Ponytail"), TEXT("UpdoBraids"), TEXT("BobMessy"), TEXT("Ponytail"),
			TEXT("HalfUp"), TEXT("Afro"), TEXT("Ponytail"), TEXT("UpdoBraids"), TEXT("Ponytail"), TEXT("Ponytail"), TEXT("Updo"), TEXT("HalfUp"),
			TEXT("Ponytail"), TEXT("UpdoBraids") };
		const int32 No = Code % 20;
		if (Code > 60 && No >= 1 && No <= UE_ARRAY_COUNT(Long)) { return Long[No - 1]; }
		if (Code > 40 && Code < 60 && No <= UE_ARRAY_COUNT(Medium)) { return Medium[No - 1]; }
		if (Code > 21 && Code < 40 && No - 2 < UE_ARRAY_COUNT(Short)) { return Short[No - 2]; }
		return nullptr;
	}

	// The place in FM27's list, if that entry has the length FM27 sent; otherwise the other lists are tried.
	inline int32 FindStyleCode(const FFM27EntityAppearance& App, bool bFemale, bool bManager)
	{
		const bool bMadeUp = (App.AppearanceFlags & EFM27EntityAppearanceFlags::IsRegenerated) != 0u;
		const TConstArrayView<uint8> Newgen = bFemale ? TConstArrayView<uint8>(GWomenNewgen) : TConstArrayView<uint8>(GMenNewgen);
		const TConstArrayView<uint8> Real = bFemale ? TConstArrayView<uint8>(GWomenReal) : TConstArrayView<uint8>(GMenReal);
		const TConstArrayView<uint8> Manager = bFemale ? TConstArrayView<uint8>(GWomenManager) : TConstArrayView<uint8>(GMenManager);
		const TConstArrayView<uint8> Order[3] = { bManager ? Manager : (bMadeUp ? Newgen : Real), bMadeUp ? Real : Newgen, Manager };
		for (const TConstArrayView<uint8>& List : Order)
		{
			if (List.IsValidIndex(App.HairIndex) && List[App.HairIndex] / 20 == App.HairLength)
			{
				return List[App.HairIndex];
			}
		}
		return INDEX_NONE;
	}

	inline FLook PickLook(const FFM27EntityAppearance& App, bool bFemale, bool bManager, int32 UniqueId)
	{
		FLook Look;
		const bool bHasData = (App.AppearanceFlags & EFM27EntityAppearanceFlags::HasAppearanceData) != 0u;
		const bool bAfrican = bHasData && App.SkinTone >= 12u && App.SkinTone < 20u;
		const uint32 Seed = (static_cast<uint32>(UniqueId) * 2654435761u) >> 12;

		const TCHAR* Style = nullptr;
		if (!bHasData || App.HairLength != 0u)
		{
			const int32 Code = (bHasData && App.HairLength <= 3u) ? FindStyleCode(App, bFemale, bManager) : INDEX_NONE;
			Style = Code > 0 ? (bFemale ? WomanStyle(static_cast<uint8>(Code)) : ManStyle(static_cast<uint8>(Code))) : nullptr;
			if (!Style)
			{
				// No usable number: a style of the right length, always the same one for the same person.
				static const TCHAR* const Men[2][3][4] = {
					{ { TEXT("Messy"), TEXT("Clean"), TEXT("SweptUp"), TEXT("Casual") }, { TEXT("SlickBack"), TEXT("BobLayered"), TEXT("SideSweep"), TEXT("Layered") },
						{ TEXT("Layered"), TEXT("Ponytail"), TEXT("BobCurly"), TEXT("Layered") } },
					{ { TEXT("AfroFade"), TEXT("CurlyFade"), TEXT("Buzz"), TEXT("Coil") }, { TEXT("AfroSmall"), TEXT("Coil"), TEXT("Cornrows"), TEXT("Braids") },
						{ TEXT("Braids"), TEXT("Cornrows"), TEXT("Afro"), TEXT("Braids") } },
				};
				static const TCHAR* const Women[2][3][4] = {
					{ { TEXT("Pixie"), TEXT("SideSweep"), TEXT("Pixie"), TEXT("SideSweep") }, { TEXT("BobStraight"), TEXT("UpdoBuns"), TEXT("BobMessy"), TEXT("Updo") },
						{ TEXT("Ponytail"), TEXT("UpdoBraids"), TEXT("Ponytail"), TEXT("HalfUp") } },
					{ { TEXT("AfroFade"), TEXT("Cornrows"), TEXT("Coil"), TEXT("Cornrows") }, { TEXT("UpdoBraids"), TEXT("AfroSmall"), TEXT("Cornrows"), TEXT("UpdoBuns") },
						{ TEXT("Ponytail"), TEXT("Cornrows"), TEXT("Afro"), TEXT("UpdoBraids") } },
				};
				const int32 Len = (bHasData && App.HairLength >= 1u && App.HairLength <= 3u) ? App.HairLength - 1 : (bFemale ? 2 : 0);
				Style = bFemale ? Women[bAfrican][Len][Seed % 4u] : Men[bAfrican][Len][Seed % 4u];
			}
			if (FCString::Strcmp(Style, TEXT("Buzz")) == 0)
			{
				Look.HairPaint = bAfrican ? TEXT("CoilBuzz") : TEXT("Buzz");
			}
			else
			{
				Look.Hair = Look.HairPaint = Style;
			}
		}

		static const TCHAR* const MenBrows[] = { TEXT("Brow1"), TEXT("Brow2"), TEXT("Brow3"), TEXT("Brow4"), TEXT("Brow5") };
		static const TCHAR* const WomenBrows[] = { TEXT("BrowF1"), TEXT("BrowF2"), TEXT("BrowF3") };
		Look.BrowPaint = bFemale ? WomenBrows[(Seed >> 4) % 3u] : MenBrows[(Seed >> 4) % 5u];

		if (!bFemale && bHasData && App.FacialHairLength >= 1u && App.FacialHairLength <= 3u)
		{
			// One order in all of FM27's lists: none, Stubble 3 2 1, goatee, beard, moustache, beards 2 to 7.
			static constexpr uint8 Lengths[] = { 0, 1, 1, 1, 2, 3, 2, 3, 3, 3, 3, 3, 3 };
			static const TCHAR* const Names[] = { nullptr, TEXT("Stubble3"), TEXT("Stubble2"), TEXT("Stubble1"), TEXT("Goatee"), TEXT("Beard1"), TEXT("Moustache"),
				TEXT("Beard2"), TEXT("Beard3"), TEXT("Beard4"), TEXT("Beard1"), TEXT("Beard2"), TEXT("Beard3") };
			static constexpr int32 ByLength[4] = { 0, 2, 4, 5 };
			const int32 Idx = (App.FacialHairIndex > 0 && App.FacialHairIndex < UE_ARRAY_COUNT(Names) && Lengths[App.FacialHairIndex] == App.FacialHairLength)
				? App.FacialHairIndex : ByLength[App.FacialHairLength];
			Look.FacialPaint = Names[Idx];
			Look.Beard = App.FacialHairLength >= 2u ? Names[Idx] : nullptr;
		}
		return Look;
	}
}
