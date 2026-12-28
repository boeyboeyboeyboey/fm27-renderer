#include "FM27HairColours.h"

#include "Async/ParallelFor.h"
#include "Dom/JsonObject.h"
#include "HAL/IConsoleManager.h"
#include "HAL/PlatformTime.h"
#include "glTFRuntimeParser.h"

static TAutoConsoleVariable<int32> CVarFM27HairColours(
	TEXT("r.FM27.HairColours"), 1,
	TEXT("Face pack heads whose strands of hair were left in a plain grey: 1 = they get the colour of the painted hair of the same head, 0 = grey as in the pack. ")
	TEXT("Counts for heads that are loaded from then on."));

namespace
{
	// 363 of the 11,492 heads (29 Dec 2026) have a painted cap of hair in the player's colour, but strands on top of it in one plain grey,
	// (65, 65, 57) in most of them. The cover of the strands is right, only their colour is missing.
	constexpr uint8 Covered = 84;			// the hair material shows a pixel from here on
	constexpr int32 Still = 6;				// pixels without any change, across and down, in the half size picture
	constexpr float LeastShare = 0.02f;		// of the covered picture

	struct FGrey { int32 R = 0, G = 0, B = 0; };
	constexpr FGrey Known[] = {{65, 65, 57}, {67, 63, 60}, {50, 52, 49}};		// come back from head to head
	constexpr int32 KnownDark = 2;		// two heads have this one in painted hair, but among many shades like it

	float Light(float R, float G, float B) { return 0.2126f * R + 0.7152f * G + 0.0722f * B; }
	int32 Apart(const FColor& C, const FGrey& Grey) { return FMath::Max3(FMath::Abs(C.R - Grey.R), FMath::Abs(C.G - Grey.G), FMath::Abs(C.B - Grey.B)); }

	/** Is this picture the hair of a face pack head? Its file has the materials FaceSkin, Hair and the necks. */
	bool IsHairPicture(FglTFRuntimeParser& Parser, const FJsonObject& Texture)
	{
		const TSharedPtr<FJsonObject> Root = Parser.GetJsonRoot();
		const TArray<TSharedPtr<FJsonValue>>* Materials = nullptr;
		const TArray<TSharedPtr<FJsonValue>>* Textures = nullptr;
		const TArray<TSharedPtr<FJsonValue>>* Images = nullptr;
		FString Name;
		if (!Root.IsValid() || !Root->TryGetArrayField(TEXT("materials"), Materials) || !Root->TryGetArrayField(TEXT("textures"), Textures) || Materials->Num() < 2
			|| !(*Materials)[0]->AsObject()->TryGetStringField(TEXT("name"), Name) || Name != TEXT("FaceSkin"))
		{
			return false;
		}
		const TSharedPtr<FJsonObject> Hair = (*Materials)[1]->AsObject();
		const TSharedPtr<FJsonObject>* Pbr = nullptr;
		const TSharedPtr<FJsonObject>* Picture = nullptr;
		int32 Index = INDEX_NONE, Source = INDEX_NONE, Mine = INDEX_NONE;
		const bool bHair = Hair->TryGetStringField(TEXT("name"), Name) && Name == TEXT("Hair") && Hair->TryGetObjectField(TEXT("pbrMetallicRoughness"), Pbr)
			&& (*Pbr)->TryGetObjectField(TEXT("baseColorTexture"), Picture) && (*Picture)->TryGetNumberField(TEXT("index"), Index) && Textures->IsValidIndex(Index)
			&& (*Textures)[Index]->AsObject()->TryGetNumberField(TEXT("source"), Source) && Texture.TryGetNumberField(TEXT("source"), Mine) && Source == Mine;
		// Only a PNG surely comes as four bytes a pixel, the loader does not say what it has made of the file
		return bHair && Root->TryGetArrayField(TEXT("images"), Images) && Images->IsValidIndex(Source)
			&& (*Images)[Source]->AsObject()->TryGetStringField(TEXT("mimeType"), Name) && Name == TEXT("image/png");
	}

	/**
	 * Colours that fill whole areas without any change, are nearly neutral and neither black nor white. The known greys also with the noise of the pack's
	 * compression over them. At most three, with their share of the covered picture.
	 */
	TArray<FGrey> FindGreys(const FColor* Pixels, int32 Width, int32 Height, float& OutShare, bool& bOutDarkEven)
	{
		const int32 W = Width / 2, H = Height / 2;
		const auto At = [Pixels, Width](int32 X, int32 Y) -> const FColor& { return Pixels[int64(Y) * 2 * Width + X * 2]; };
		const auto Same = [](const FColor& A, const FColor& B) { return FMath::Abs(A.R - B.R) <= 1 && FMath::Abs(A.G - B.G) <= 1 && FMath::Abs(A.B - B.B) <= 1; };
		// How many pixels in a row, and then how many rows, came without a change up to here
		TArray<uint8> Across, Down;
		Across.SetNumZeroed(W);
		Down.SetNumZeroed(W);
		TMap<uint32, int32> Counts;
		int32 On = 0, Exact[UE_ARRAY_COUNT(Known)] = {}, Near[UE_ARRAY_COUNT(Known)] = {}, NearDark = 0;
		for (int32 Y = 0; Y < H; ++Y)
		{
			int32 Run = 0;
			for (int32 X = 0; X < W; ++X)
			{
				const FColor& C = At(X, Y);
				Run = X > 0 && Same(C, At(X - 1, Y)) ? FMath::Min(Run + 1, Still) : 0;
				Down[X] = Y > 0 && Run >= Still && Same(C, At(X, Y - 1)) ? uint8(FMath::Min(Down[X] + 1, Still)) : 0;
				if (C.A <= Covered)
				{
					continue;
				}
				++On;
				for (int32 One = 0; One < UE_ARRAY_COUNT(Known); ++One)
				{
					const int32 Off = Apart(C, Known[One]);
					Exact[One] += Off <= 1;
					Near[One] += Off <= 4;
					NearDark += One == KnownDark && Off <= 12;
				}
				const int32 Most = FMath::Max3(C.R, C.G, C.B), Least = FMath::Min3(C.R, C.G, C.B);
				if (Down[X] >= Still && Most >= 36 && Most <= 120 && (Most - Least) * 5 <= Most)
				{
					++Counts.FindOrAdd(uint32(C.R) << 16 | uint32(C.G) << 8 | C.B);
				}
			}
		}
		TArray<FGrey> Greys;
		OutShare = 0.0f;
		bOutDarkEven = Near[KnownDark] >= 0.6f * NearDark;
		for (int32 One = 0; One < UE_ARRAY_COUNT(Known) && On > 0; ++One)
		{
			if ((One != KnownDark || bOutDarkEven) && Near[One] >= 0.08f * On && Exact[One] >= 0.03f * On)
			{
				Greys.Add(Known[One]);
				OutShare += float(Near[One]) / On;
			}
		}
		for (auto It = Counts.CreateIterator(); It; ++It)
		{
			const FColor C(uint8(It.Key() >> 16), uint8(It.Key() >> 8 & 255), uint8(It.Key() & 255));
			if (Greys.ContainsByPredicate([&C](const FGrey& Grey) { return Apart(C, Grey) <= 4; }))
			{
				It.RemoveCurrent();
			}
		}
		Counts.ValueSort([](int32 A, int32 B) { return A > B; });
		while (On > 0 && Greys.Num() < 3 && Counts.Num() > 0)
		{
			const uint32 First = Counts.CreateConstIterator().Key();
			const FGrey Grey{int32(First >> 16), int32(First >> 8 & 255), int32(First & 255)};
			int32 Sum = 0;
			for (auto It = Counts.CreateIterator(); It; ++It)
			{
				if (Apart(FColor(uint8(It.Key() >> 16), uint8(It.Key() >> 8 & 255), uint8(It.Key() & 255)), Grey) <= 4)
				{
					Sum += It.Value();
					It.RemoveCurrent();
				}
			}
			if (Sum < LeastShare * On)
			{
				break;
			}
			OutShare += float(Sum) / On;
			Greys.Add(Grey);
		}
		return Greys;
	}

	/** The middle colour of the painted hair and how much it varies. False if there is too little of it. */
	bool FindPainted(const FColor* Pixels, int32 Width, int32 Height, const TArray<FGrey>& Greys, FVector3f& OutColour, float& OutLight, float& OutVaries)
	{
		TArray<FColor> Painted;
		int32 On = 0;
		for (int64 Index = 0; Index < int64(Width) * Height; Index += 7)
		{
			const FColor& C = Pixels[Index];
			if (C.A > Covered)
			{
				++On;
				if (!Greys.ContainsByPredicate([&C](const FGrey& Grey) { return Apart(C, Grey) <= 8; }))
				{
					Painted.Add(C);
				}
			}
		}
		if (Painted.Num() < FMath::Max(200, On / 20))
		{
			return false;
		}
		Painted.Sort([](const FColor& A, const FColor& B) { return Light(A.R, A.G, A.B) < Light(B.R, B.G, B.B); });
		const auto Part = [&Painted](float Share) { return FMath::Clamp(int32(Share * Painted.Num()), 0, Painted.Num() - 1); };
		const auto LightAt = [&Painted, &Part](float Share) { const FColor& C = Painted[Part(Share)]; return Light(C.R, C.G, C.B); };
		OutVaries = FMath::Clamp((LightAt(0.8f) - LightAt(0.2f)) / FMath::Max(LightAt(0.5f), 4.0f), 0.25f, 0.7f);
		// Without the darkest and the lightest: the gaps between hairs, and the rim of the cap, where the skin shows through
		int32 Channel[3][256] = {};
		const int32 From = Part(0.12f), To = Part(0.8f);
		for (int32 Index = From; Index <= To; ++Index)
		{
			++Channel[0][Painted[Index].R];
			++Channel[1][Painted[Index].G];
			++Channel[2][Painted[Index].B];
		}
		for (int32 Axis = 0; Axis < 3; ++Axis)
		{
			int32 Sum = 0, Value = 0;
			while (Value < 255 && (Sum += Channel[Axis][Value]) * 2 < To - From + 1)
			{
				++Value;
			}
			OutColour[Axis] = float(Value);
		}
		OutLight = Light(OutColour.X, OutColour.Y, OutColour.Z);
		return true;
	}

	float Chance(int32 X, int32 Y)
	{
		uint32 H = uint32(X) * 374761393u + uint32(Y) * 668265263u;
		H = (H ^ (H >> 13)) * 1274126177u;
		return float((H ^ (H >> 16)) & 0xffff) / 65535.0f;
	}

	/** One value per hair, 0 to 1: fine across, long along the card, slightly bent. Strands run up and down in these pictures. */
	float Strand(int32 X, int32 Y)
	{
		static constexpr struct { float Step; int32 Long; float Weight; } Layers[] = {{2.0f, 96, 0.5f}, {5.0f, 160, 0.3f}, {13.0f, 256, 0.2f}};
		float Sum = 0.0f;
		for (const auto& Layer : Layers)
		{
			const float U = X / Layer.Step + 0.35f * FMath::Sin(Y * 2.1f / Layer.Long + X / 41.0f);
			const int32 I = FMath::FloorToInt32(U), J = Y / Layer.Long;
			const float F = FMath::SmoothStep(0.0f, 1.0f, U - I), Q = FMath::SmoothStep(0.0f, 1.0f, float(Y % Layer.Long) / Layer.Long);
			Sum += Layer.Weight * FMath::Lerp(FMath::Lerp(Chance(I, J), Chance(I + 1, J), F), FMath::Lerp(Chance(I, J + 1), Chance(I + 1, J + 1), F), Q);
		}
		return Sum;
	}

	void Recolour(TSharedRef<FglTFRuntimeParser> Parser, TSharedRef<FJsonObject> Texture, const int32 Width, const int32 Height, FColor* Pixels)
	{
		if (CVarFM27HairColours.GetValueOnAnyThread() == 0 || !Pixels || Width < 64 || Height < 64 || !IsHairPicture(*Parser, *Texture))
		{
			return;
		}
		const double Start = FPlatformTime::Seconds();
		float Share = 0.0f, PaintedLight = 0.0f, Varies = 0.0f;
		bool bDarkEven = false;
		FVector3f Painted;
		TArray<FGrey> Greys = FindGreys(Pixels, Width, Height, Share, bDarkEven);
		if (Greys.Num() == 0 || !FindPainted(Pixels, Width, Height, Greys, Painted, PaintedLight, Varies))
		{
			return;
		}
		// The known greys are never a player's colour. Any other one only counts if it is much lighter than the painted
		// hair: it could be grey hair, or black hair that shines. In the pack those are 15 to 27 steps lighter, strands without their colour 32 and more.
		Greys.RemoveAll([PaintedLight, bDarkEven](const FGrey& Grey)
		{
			for (int32 One = 0; One < (bDarkEven ? int32(UE_ARRAY_COUNT(Known)) : KnownDark); ++One)
			{
				if (Apart(FColor(uint8(Known[One].R), uint8(Known[One].G), uint8(Known[One].B)), Grey) <= 1)
				{
					return false;
				}
			}
			return Light(Grey.R, Grey.G, Grey.B) < PaintedLight + 30.0f;
		});
		if (Greys.Num() == 0)
		{
			return;
		}
		ParallelFor(TEXT("FM27HairColours"), Height, 32, [&Greys, &Painted, Varies, Width, Pixels](int32 Y)
		{
			for (int32 X = 0; X < Width; ++X)
			{
				FColor& C = Pixels[int64(Y) * Width + X];
				int32 Off = 255;
				for (const FGrey& Grey : Greys)
				{
					Off = FMath::Min(Off, Apart(C, Grey));
				}
				if (Off >= 12)
				{
					continue;
				}
				const float Much = 1.0f - FMath::SmoothStep(5.0f, 12.0f, float(Off));
				const float Bright = 1.0f + Varies * 1.6f * (Strand(X, Y) - 0.5f) + 0.12f * (C.A / 255.0f - 0.7f);
				C.R = uint8(FMath::Clamp(FMath::Lerp(float(C.R), Painted.X * Bright, Much), 0.0f, 255.0f));
				C.G = uint8(FMath::Clamp(FMath::Lerp(float(C.G), Painted.Y * Bright, Much), 0.0f, 255.0f));
				C.B = uint8(FMath::Clamp(FMath::Lerp(float(C.B), Painted.Z * Bright, Much), 0.0f, 255.0f));
			}
		});
		UE_LOG(LogTemp, Display, TEXT("[HairColours] %s: %.0f%% of the hair was plain grey (%d %d %d), now like the painted hair (%.0f %.0f %.0f), %.1f ms"),
			*Parser->GetBaseFilename(), Share * 100.0f, Greys[0].R, Greys[0].G, Greys[0].B, Painted.X, Painted.Y, Painted.Z, (FPlatformTime::Seconds() - Start) * 1000.0);
	}

	FDelegateHandle Listening;
}

void FM27HairColours::Start()
{
	check(IsInGameThread());
	if (!Listening.IsValid())
	{
		Listening = FglTFRuntimeParser::OnLoadedTexturePixels.AddStatic(&Recolour);
	}
}

void FM27HairColours::Stop()
{
	if (Listening.IsValid())
	{
		FglTFRuntimeParser::OnLoadedTexturePixels.Remove(Listening);
		Listening.Reset();
	}
}
