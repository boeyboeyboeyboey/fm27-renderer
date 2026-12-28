// What the advertising boards show between events. Large grounds have boards of light: one message over many metres, another one every 30
// seconds, the club's own among them (M_AdBoards). Small grounds have printed boards that never change (M_AdPrinted). build_ad_boards.py makes
// both materials, all advertisers are invented. Goals, cards and the rest are in FM27LiveBridgeActor_Reactive.cpp.
#include "FM27LiveBridgeActor.h"

#include "CanvasItem.h"
#include "CanvasTypes.h"
#include "Components/StaticMeshComponent.h"
#include "Engine/Font.h"
#include "Engine/StaticMeshActor.h"
#include "Engine/TextureRenderTarget2D.h"
#include "HAL/IConsoleManager.h"
#include "Materials/MaterialInstanceDynamic.h"
#include "Misc/App.h"
#include "TextureResource.h"

#include "FM27LiveBridgeActorInternal.h"
#include "FM27StadiumBoard.h"
#include "FM27TvGraphic.h"

static TAutoConsoleVariable<int32> CVarFM27AdBoards(
	TEXT("r.FM27.AdBoards"), 1,
	TEXT("Advertising boards: 1 = long messages that change, printed boards at small grounds, 2 = boards of light everywhere, 3 = printed boards everywhere, 0 = the short tiles that creep along, as before 28 Dec 2026. Can be changed during a match."));

namespace FM27AdBoards	// named: the build puts several files together
{
	// As ad_boards_hlsl.py reads them
	constexpr int32 Width = 2048;
	constexpr int32 RowHeight = 128;
	constexpr int32 Advertisers = 12;
	constexpr float HoldSec = 30.0f;
	constexpr int32 SmallGroundSeats = 12000;		// my own limit, FM27 does not send what boards a ground has

	bool IsBright(const FLinearColor& C) { return C.GetLuminance() > 0.30f; }

	/** Ground of the club's second message: its second colour, or dark or white if that is too close to the first */
	FLinearColor SecondGround(const FLinearColor& First, const FLinearColor& Second)
	{
		const bool bAlike = FMath::Max3(FMath::Abs(First.R - Second.R), FMath::Abs(First.G - Second.G), FMath::Abs(First.B - Second.B)) < 0.15f;
		return !bAlike ? Second : IsBright(First) ? FLinearColor(0.012f, 0.013f, 0.016f) : FLinearColor(0.85f, 0.86f, 0.87f);
	}

	/** A crest made smaller in one go, without the holes that thin lines get when only every fourth pixel is read */
	void Shrink(const FFM27ClubCrest& From, int32 Longest, TArray<FColor>& Out, FIntPoint& OutSize)
	{
		const double Step = FMath::Max(1.0, static_cast<double>(FMath::Max(From.Size.X, From.Size.Y)) / Longest);
		OutSize = FIntPoint(FMath::Max(1, FMath::RoundToInt32(From.Size.X / Step)), FMath::Max(1, FMath::RoundToInt32(From.Size.Y / Step)));
		Out.SetNumUninitialized(OutSize.X * OutSize.Y);
		for (int32 y = 0; y < OutSize.Y; ++y)
		{
			for (int32 x = 0; x < OutSize.X; ++x)
			{
				FLinearColor Sum(0.0f, 0.0f, 0.0f, 0.0f);
				int32 Count = 0;
				for (int32 Sy = static_cast<int32>(y * Step); Sy < FMath::Min(From.Size.Y, static_cast<int32>((y + 1) * Step) + 1); ++Sy)
				{
					for (int32 Sx = static_cast<int32>(x * Step); Sx < FMath::Min(From.Size.X, static_cast<int32>((x + 1) * Step) + 1); ++Sx, ++Count)
					{
						const FLinearColor C(From.Pixels[Sy * From.Size.X + Sx]);
						Sum += FLinearColor(C.R * C.A, C.G * C.A, C.B * C.A, C.A);
					}
				}
				const float A = Count > 0 ? Sum.A / Count : 0.0f;
				Out[y * OutSize.X + x] = (Sum.A > 0.0f ? FLinearColor(Sum.R / Sum.A, Sum.G / Sum.A, Sum.B / Sum.A, A) : FLinearColor(0.0f, 0.0f, 0.0f, 0.0f)).ToFColorSRGB();
			}
		}
	}
}

/** The club's two messages: crest and name on its first colour, and the same on its second one. False if neither is known: then an advertiser takes the place. */
bool AFM27LiveBridgeActor::DrawAdClubPicture()
{
	using namespace FM27AdBoards;
	const UFont* Asset = LoadObject<UFont>(nullptr, TEXT("/Engine/EngineFonts/Roboto.Roboto"));
	if (!FSlateApplication::IsInitialized() || !FApp::CanEverRender() || !Asset || !GetWorld())
	{
		return false;
	}
	if (!AdClubPicture)
	{
		AdClubPicture = NewObject<UTextureRenderTarget2D>(this, NAME_None, RF_Transient);
		AdClubPicture->RenderTargetFormat = RTF_RGBA8_SRGB;
		AdClubPicture->ClearColor = FLinearColor::Black;
		AdClubPicture->bAutoGenerateMips = true;
		AdClubPicture->MipsSamplerFilter = TF_Bilinear;
		AdClubPicture->Filter = TF_Trilinear;
		AdClubPicture->AddressX = TA_Wrap;
		AdClubPicture->AddressY = TA_Clamp;
		AdClubPicture->InitAutoFormat(Width, 2 * RowHeight);
		AdClubPicture->UpdateResourceImmediate(true);
	}
	FTextureRenderTargetResource* Target = AdClubPicture->GameThread_GetRenderTargetResource();
	if (!Target)
	{
		return false;
	}
	LoadClubNames();
	const TPair<FString, FString>* Club = ClubNames.IsValid() ? ClubNames->Names.Find(BoardHomeTeamId) : nullptr;
	const FString Name = FText::FromString(Club ? Club->Key : FString()).ToUpper().ToString();
	FM27TvGraphic::FCrest Crest;
	if (const FFM27ClubCrest* Known = FindClubCrest(BoardHomeTeamId); Known && Known->Size.X > 0 && Known->Size.Y > 0)
	{
		TArray<FColor> Small;
		FIntPoint Size;
		Shrink(*Known, 104, Small, Size);
		Crest.Set(Small, Size);
		FlushRenderingCommands();		// the crest has to be on the card before it is drawn
	}
	FLinearColor First = CrowdHomePrimary, Second = SecondGround(CrowdHomePrimary, CrowdHomeSecondary);
	First.A = Second.A = 1.0f;
	const double CrestW = Crest.Texture.IsValid() ? Crest.Size.X + 34.0 : 0.0;
	const FSlateFontInfo Font = FM27TvGraphic::FitFont(TEXT("Black"), Name, 86.0, Width - CrestW - 160.0, 1.0);
	const double Long = CrestW + FM27TvGraphic::SizeOf(Name, Font).X;
	const int32 Times = Long < Width / 2 - 120 ? 2 : 1;
	FCanvas Canvas(Target, nullptr, GetWorld(), GetWorld()->GetFeatureLevel());
	Canvas.Clear(First);
	for (int32 Row = 0; Row < 2; ++Row)
	{
		const FLinearColor& Ground = Row == 0 ? First : Second;
		const FLinearColor& Other = Row == 0 ? Second : First;
		const FLinearColor Letters = FMath::Abs(Ground.GetLuminance() - Other.GetLuminance()) > 0.22f ? Other : IsBright(Ground) ? FLinearColor(0.012f, 0.013f, 0.016f) : FLinearColor(0.92f, 0.93f, 0.94f);
		FM27TvGraphic::Box(&Canvas, 0.0, Row * RowHeight, Width, RowHeight, Ground);
		for (int32 i = 0; i < Times; ++i)
		{
			const double X = (i + 0.5) * Width / Times - 0.5 * Long, Middle = (Row + 0.5) * RowHeight;
			if (const FTextureResource* Resource = Crest.Texture.IsValid() ? Crest.Texture->GetResource() : nullptr)
			{
				FCanvasTileItem Tile(FVector2D(X, Middle - 0.5 * Crest.Size.Y), Resource, FVector2D(Crest.Size), FLinearColor::White);
				Tile.BlendMode = SE_BLEND_Translucent;
				Canvas.DrawItem(Tile);
			}
			FM27TvGraphic::Write(&Canvas, Asset, Name, Font, X + CrestW, Middle, Letters);
		}
	}
	Canvas.Flush_GameThread(true);
	AdClubPicture->UpdateResourceImmediate(false);		// makes the smaller copies for the match camera
	FlushRenderingCommands();							// Crest is let go now
	UE_LOG(LogFM27LiveBridge, Log, TEXT("[Boards] own message of the club: %s, crest %s"), *Name, CrestW > 0.0 ? TEXT("yes") : TEXT("no"));
	return !Name.IsEmpty() || CrestW > 0.0;
}

void AFM27LiveBridgeActor::UpdateAdBoards()
{
	using namespace FM27AdBoards;
	if (!bEnableReactiveLEDs || !IsValid(LedPerimeterMid))
	{
		return;
	}
	const int32 Shown = CVarFM27AdBoards.GetValueOnGameThread();
	bPrintedAdBoards = Shown == 3 || (Shown == 1 && SpawnedCrowdTotalCount > 0 && SpawnedCrowdTotalCount < SmallGroundSeats);
	const FName Wanted = bPrintedAdBoards ? FName(TEXT("M_AdPrinted")) : FName(TEXT("M_AdBoards"));
	if (AdBoardsMaterial != Wanted)
	{
		AdBoardsMaterial = Wanted;		// asked for once, also if it is missing
		if (UMaterialInterface* Base = LoadObject<UMaterialInterface>(nullptr, *FString::Printf(TEXT("/FM27LiveBridge/%s.%s"), *Wanted.ToString(), *Wanted.ToString()), nullptr, LOAD_Quiet | LOAD_NoWarn))
		{
			LedPerimeterMid = UMaterialInstanceDynamic::Create(Base, this);
			for (AStaticMeshActor* Panel : LedPerimeterActors)
			{
				if (IsValid(Panel) && Panel->GetStaticMeshComponent())
				{
					Panel->GetStaticMeshComponent()->SetMaterial(0, LedPerimeterMid);
				}
			}
			AdClubKey = 0;
			UE_LOG(LogFM27LiveBridge, Log, TEXT("[Boards] %s, %d seats"), *Wanted.ToString(), SpawnedCrowdTotalCount);
		}
		else
		{
			UE_LOG(LogFM27LiveBridge, Warning, TEXT("[Boards] %s is missing (build_ad_boards.py makes it), the boards stay as they were"), *Wanted.ToString());
		}
	}
	bPrintedAdBoards = bPrintedAdBoards && LedPerimeterMid->Parent && LedPerimeterMid->Parent->GetFName() == Wanted;		// without its material the boards still shine
	const uint32 Key = FMath::Max(1u, HashCombine(HashCombine(GetTypeHash(BoardHomeTeamId), GetTypeHash(CrowdHomePrimary)), GetTypeHash(CrowdHomeSecondary)));
	if (Key != AdClubKey)
	{
		AdClubKey = Key;
		bAdClubKnown = DrawAdClubPicture();
		if (bAdClubKnown)
		{
			LedPerimeterMid->SetTextureParameterValue(TEXT("ClubTex"), AdClubPicture);
		}
		LedPerimeterMid->SetScalarParameterValue(TEXT("ClubKnown"), bAdClubKnown ? 1.0f : 0.0f);
	}
	LedPerimeterMid->SetScalarParameterValue(TEXT("AdBoards"), Shown > 0 ? 1.0f : 0.0f);
	// The panels stand 4 cm apart. A message that runs over them must not be cut by a dark slit.
	for (AStaticMeshActor* Panel : LedPerimeterActors)
	{
		if (IsValid(Panel))
		{
			const double Metres = FMath::Abs(Panel->GetActorLocation().X) > 5450.0 ? 10.60 : 10.20;
			const double ScaleX = Metres - (Shown > 0 ? 0.0 : 0.04);
			if (!FMath::IsNearlyEqual(Panel->GetActorScale3D().X, ScaleX, 0.001))
			{
				Panel->SetActorScale3D(FVector(ScaleX, 1.0, 1.0));
			}
		}
	}
	LedPerimeterMid->SetScalarParameterValue(TEXT("BoardSeed"), static_cast<float>(FMath::Max(0, BoardHomeTeamId) % Advertisers));
}

/** The light in front of the boards takes the colour of the message. Plans as in ad_boards_hlsl.py. */
bool AFM27LiveBridgeActor::GetAdLight(FLinearColor& OutColor, float& OutBoost) const
{
	using namespace FM27AdBoards;
	if (CVarFM27AdBoards.GetValueOnGameThread() <= 0 || AdClubKey == 0)
	{
		return false;
	}
	static const FLinearColor Mean[Advertisers] = {		// draw_ad_boards.py prints them
		FLinearColor(0.112f, 0.132f, 0.182f), FLinearColor(0.745f, 0.774f, 0.751f), FLinearColor(0.783f, 0.181f, 0.119f), FLinearColor(0.173f, 0.092f, 0.275f),
		FLinearColor(0.052f, 0.055f, 0.060f), FLinearColor(0.814f, 0.694f, 0.485f), FLinearColor(0.791f, 0.799f, 0.799f), FLinearColor(0.688f, 0.377f, 0.005f),
		FLinearColor(0.052f, 0.118f, 0.137f), FLinearColor(0.647f, 0.731f, 0.797f), FLinearColor(0.111f, 0.210f, 0.501f), FLinearColor(0.118f, 0.082f, 0.026f) };
	const uint32 N = static_cast<uint32>(LedAnimTime / HoldSec) + static_cast<uint32>(FMath::Max(0, BoardHomeTeamId) % Advertisers);
	const uint32 Plan = N % 5;
	const FLinearColor Club = N / 5 % 2 == 0 ? CrowdHomePrimary : SecondGround(CrowdHomePrimary, CrowdHomeSecondary);
	const FLinearColor Is = Plan == 0 && bAdClubKnown ? Club : Plan == 3 ? FLinearColor(0.25f, 0.25f, 0.25f) : Mean[N * 5 % Advertisers];
	const float Bright = FMath::Max(0.02f, Is.GetLuminance());
	const float Most = FMath::Max3(Is.R, Is.G, Is.B);
	OutColor = Most > 0.01f ? Is * (1.0f / Most) : FLinearColor::White;
	OutColor.A = 1.0f;
	OutBoost = 0.12f * FMath::Clamp(Bright / 0.30f, 0.1f, 1.6f);		// at 1.0 five pools of light lie on the grass at night, match photos show none
	return true;
}
