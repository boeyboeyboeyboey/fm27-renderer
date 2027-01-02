// Stadium scoreboards: the club's own board design (stadiums/<id>/board, baked by
// src/fm27_to_ue5/stadium_boards.py), mounted on the stadium's real screens and redrawn when the
// live score or clock changes. Also owns the reaction to a goal.

#include "FM27LiveBridgeActor.h"
#include "FM27LiveBridgeModule.h"
#include "FM27PoseableMeshComponent.h"
#include "FM27RealFaceLoadTask.h"
#include "FM27StadiumBoard.h"

#include "Components/StaticMeshComponent.h"
#include "Dom/JsonObject.h"
#include "Dom/JsonValue.h"
#include "Engine/StaticMesh.h"
#include "Engine/StaticMeshActor.h"
#include "Engine/Texture2D.h"
#include "Engine/World.h"
#include "IImageWrapper.h"
#include "IImageWrapperModule.h"
#include "Materials/MaterialInstanceDynamic.h"
#include "Misc/FileHelper.h"
#include "Misc/Paths.h"
#include "Modules/ModuleManager.h"
#include "RHITypes.h"
#include "Serialization/JsonReader.h"
#include "Serialization/JsonSerializer.h"
#include "TextureResource.h"

static TAutoConsoleVariable<int32> CVarFM27BoardStates(
	TEXT("r.FM27.BoardStates"), 1,
	TEXT("1 = stadium boards have their own pictures for an away goal, half-time and full time where the club's design has them, 0 = only normal play and a home goal. Can be changed during a match."));

namespace FM27Bridge_Boards
{
	// A goal reaction lasts GoalReactionSec. The board shows the goal graphic for the first part of a home goal.
	// Real home boards do not celebrate an away goal: a sober picture if the design has one, otherwise only the new score blinks.
	static constexpr float GoalReactionSec = 15.0f;
	static constexpr float GoalGraphicSec = 10.0f;
	static constexpr float AwayScoreBlinkSec = 6.0f;
	static constexpr float CrowdRiseSec = 0.9f;
	static constexpr float CrowdSettleSec = 4.0f;
	static constexpr int32 MaxLiveClockJumpMin = 3;
	// InjuryTime is an int from FM27 whose unit we have not seen in a live match. Anything that cannot be
	// added minutes is left off the board rather than shown as "+300".
	static constexpr int32 MaxAddedMin = 20;
	static constexpr int32 RestartClockSteps = 3;	// so often the clock has to move until a break is over
	static constexpr float MinCondense = 0.6f; // same value as MIN_CONDENSE in stadium_boards.py

	static bool DecodePng(const FString& Path, TArray<FColor>& OutPixels, FIntPoint& OutSize)
	{
		TArray<uint8> Bytes;
		if (!FPaths::FileExists(Path) || !FFileHelper::LoadFileToArray(Bytes, *Path) || Bytes.Num() == 0)
		{
			return false;
		}
		IImageWrapperModule& Module = FModuleManager::LoadModuleChecked<IImageWrapperModule>(TEXT("ImageWrapper"));
		const TSharedPtr<IImageWrapper> Wrapper = Module.CreateImageWrapper(EImageFormat::PNG);
		TArray<uint8> Raw;
		if (!Wrapper.IsValid() || !Wrapper->SetCompressed(Bytes.GetData(), Bytes.Num()) || !Wrapper->GetRaw(ERGBFormat::BGRA, 8, Raw))
		{
			return false;
		}
		OutSize = FIntPoint(Wrapper->GetWidth(), Wrapper->GetHeight());
		if (OutSize.X <= 0 || OutSize.Y <= 0 || Raw.Num() != OutSize.X * OutSize.Y * 4)
		{
			return false;
		}
		OutPixels.SetNumUninitialized(OutSize.X * OutSize.Y);
		FMemory::Memcpy(OutPixels.GetData(), Raw.GetData(), Raw.Num());
		return true;
	}

	static TSharedPtr<FJsonObject> LoadJson(const FString& Path)
	{
		FString Text;
		TSharedPtr<FJsonObject> Root;
		if (FPaths::FileExists(Path) && FFileHelper::LoadFileToString(Text, *Path))
		{
			FJsonSerializer::Deserialize(TJsonReaderFactory<>::Create(Text), Root);
		}
		return Root;
	}

	static bool ReadNumbers(const TSharedPtr<FJsonObject>& Obj, const TCHAR* Field, int32 Count, double* Out)
	{
		const TArray<TSharedPtr<FJsonValue>>* Values = nullptr;
		if (!Obj.IsValid() || !Obj->TryGetArrayField(Field, Values) || Values->Num() != Count)
		{
			return false;
		}
		for (int32 i = 0; i < Count; ++i)
		{
			if (!(*Values)[i]->TryGetNumber(Out[i]) || !FMath::IsFinite(Out[i]))
			{
				return false;
			}
		}
		return true;
	}

	static void Blend(FColor& Dst, const FColor& Src, int32 Alpha)
	{
		Dst.R = static_cast<uint8>((Dst.R * (255 - Alpha) + Src.R * Alpha + 127) / 255);
		Dst.G = static_cast<uint8>((Dst.G * (255 - Alpha) + Src.G * Alpha + 127) / 255);
		Dst.B = static_cast<uint8>((Dst.B * (255 - Alpha) + Src.B * Alpha + 127) / 255);
	}

	/** Draw one line of text. Placed, condensed and shrunk as draw_run in stadium_boards.py does: change both together. */
	static void DrawRun(TArray<FColor>& Canvas, const FIntPoint& Size, const FFM27StadiumBoard& Board, const FFM27BoardItem& Item, const FString& Text)
	{
		if (!Board.GlyphSets.IsValidIndex(Item.GlyphSet))
		{
			return;
		}
		const TMap<int32, FFM27BoardGlyph>& Set = Board.GlyphSets[Item.GlyphSet];
		TArray<const FFM27BoardGlyph*, TInlineAllocator<64>> Run;
		float Width = 0.0f;
		for (const TCHAR Ch : Text)
		{
			const FFM27BoardGlyph* Glyph = Set.Find(static_cast<int32>(Ch));
			if (!Glyph)
			{
				Glyph = Set.Find(static_cast<int32>(TEXT(' ')));
			}
			if (Glyph)
			{
				Run.Add(Glyph);
				Width += Glyph->Advance;
			}
		}
		if (Width <= 0.0f)
		{
			return;
		}
		const float Sx = FMath::Min(1.0f, static_cast<float>(Item.Box.Z) / Width);
		const float Sy = (Sx >= MinCondense) ? 1.0f : (Sx / MinCondense);
		const float Slack = static_cast<float>(Item.Box.Z) - Width * Sx;
		float Pen = static_cast<float>(Item.Box.X) + ((Item.Align == TEXT('l')) ? 0.0f : ((Item.Align == TEXT('r')) ? Slack : Slack * 0.5f));
		const float Base = static_cast<float>(Item.Box.Y + Item.Box.W - (Item.Box.W - Item.Box.W * Sy) * 0.5);
		for (const FFM27BoardGlyph* Glyph : Run)
		{
			if (Glyph->W > 0 && Glyph->H > 0)
			{
				const int32 Gw = FMath::Max(1, FMath::RoundToInt(Glyph->W * Sx));
				const int32 Gh = FMath::Max(1, FMath::RoundToInt(Glyph->H * Sy));
				const int32 X0 = FMath::RoundToInt(Pen + Glyph->OffX * Sx);
				const int32 Y0 = FMath::RoundToInt(Base + Glyph->OffY * Sy);
				for (int32 y = FMath::Max(0, -Y0); y < Gh && Y0 + y < Size.Y; ++y)
				{
					const int32 Sy0 = Glyph->Y + (y * Glyph->H) / Gh;
					const int32 Sy1 = FMath::Max(Sy0 + 1, Glyph->Y + ((y + 1) * Glyph->H) / Gh);
					for (int32 x = FMath::Max(0, -X0); x < Gw && X0 + x < Size.X; ++x)
					{
						const int32 Sx0 = Glyph->X + (x * Glyph->W) / Gw;
						const int32 Sx1 = FMath::Max(Sx0 + 1, Glyph->X + ((x + 1) * Glyph->W) / Gw);
						int32 Sum = 0;
						for (int32 v = Sy0; v < Sy1; ++v)
						{
							for (int32 u = Sx0; u < Sx1; ++u)
							{
								Sum += Board.Atlas[v * Board.AtlasSize.X + u];
							}
						}
						const int32 Coverage = Sum / ((Sy1 - Sy0) * (Sx1 - Sx0));
						if (Coverage > 0)
						{
							Blend(Canvas[(Y0 + y) * Size.X + X0 + x], Item.Color, Coverage * Item.Color.A / 255);
						}
					}
				}
			}
			Pen += Glyph->Advance * Sx;
		}
	}

	/** Convert a club crest to crisp white knockout line-art (mirrors to_mono_white in stadium_boards.py). */
	static void MakeMonoWhite(const TArray<FColor>& Src, const FIntPoint& Size, TArray<FColor>& Out)
	{
		const int32 W = Size.X, H = Size.Y;
		TArray<float> Lum;
		Lum.SetNumUninitialized(W * H);
		for (int32 i = 0; i < W * H; ++i)
		{
			const FColor& P = Src[i];
			Lum[i] = (0.299f * P.R + 0.587f * P.G + 0.114f * P.B) / 255.0f;
		}
		// Simple box blur (radius 2) approximating Gaussian blur for high-pass detail extraction
		TArray<float> Blur;
		Blur.SetNumUninitialized(W * H);
		for (int32 y = 0; y < H; ++y)
		{
			const int32 y0 = FMath::Max(0, y - 2), y1 = FMath::Min(H - 1, y + 2);
			for (int32 x = 0; x < W; ++x)
			{
				const int32 x0 = FMath::Max(0, x - 2), x1 = FMath::Min(W - 1, x + 2);
				float Sum = 0.0f;
				int32 Count = 0;
				for (int32 v = y0; v <= y1; ++v)
				{
					for (int32 u = x0; u <= x1; ++u)
					{
						Sum += Lum[v * W + u];
						++Count;
					}
				}
				Blur[y * W + x] = Sum / FMath::Max(1, Count);
			}
		}
		Out.SetNumUninitialized(W * H);
		for (int32 i = 0; i < W * H; ++i)
		{
			const float Detail = (Lum[i] - Blur[i]) * 3.0f + 0.5f;
			const bool bOn = (Lum[i] > 0.72f) || (Detail > 0.56f);
			Out[i] = FColor(255, 255, 255, bOn ? Src[i].A : 0);
		}
	}

	/** Fit an RGBA image into a box, averaging source pixels with premultiplied alpha so edges stay clean. */
	static void DrawImageFit(TArray<FColor>& Canvas, const FIntPoint& Size, const FVector4d& Box, const TArray<FColor>& Pixels, const FIntPoint& ImageSize, bool bMonoWhite = false)
	{
		const double Scale = FMath::Min(Box.Z / ImageSize.X, Box.W / ImageSize.Y);
		const int32 W = FMath::Max(1, FMath::RoundToInt32(ImageSize.X * Scale));
		const int32 H = FMath::Max(1, FMath::RoundToInt32(ImageSize.Y * Scale));
		const int32 X0 = FMath::RoundToInt32(Box.X + (Box.Z - W) * 0.5);
		const int32 Y0 = FMath::RoundToInt32(Box.Y + (Box.W - H) * 0.5);
		TArray<FColor> Scaled;
		Scaled.SetNumZeroed(W * H);
		for (int32 y = 0; y < H; ++y)
		{
			const int32 V0 = (y * ImageSize.Y) / H;
			const int32 V1 = FMath::Max(V0 + 1, ((y + 1) * ImageSize.Y) / H);
			for (int32 x = 0; x < W; ++x)
			{
				const int32 U0 = (x * ImageSize.X) / W;
				const int32 U1 = FMath::Max(U0 + 1, ((x + 1) * ImageSize.X) / W);
				int64 R = 0, G = 0, B = 0, A = 0;
				for (int32 v = V0; v < V1; ++v)
				{
					for (int32 u = U0; u < U1; ++u)
					{
						const FColor& P = Pixels[v * ImageSize.X + u];
						R += P.R * P.A; G += P.G * P.A; B += P.B * P.A; A += P.A;
					}
				}
				if (A > 0)
				{
					Scaled[y * W + x] = FColor(
						static_cast<uint8>(R / A),
						static_cast<uint8>(G / A),
						static_cast<uint8>(B / A),
						static_cast<uint8>(A / ((V1 - V0) * (U1 - U0))));
				}
			}
		}
		TArray<FColor> Mono;
		const TArray<FColor>* DrawSrc = &Scaled;
		if (bMonoWhite)
		{
			MakeMonoWhite(Scaled, FIntPoint(W, H), Mono);
			DrawSrc = &Mono;
		}
		for (int32 y = FMath::Max(0, -Y0); y < H && Y0 + y < Size.Y; ++y)
		{
			for (int32 x = FMath::Max(0, -X0); x < W && X0 + x < Size.X; ++x)
			{
				const FColor& P = (*DrawSrc)[y * W + x];
				if (P.A > 0)
				{
					Blend(Canvas[(Y0 + y) * Size.X + X0 + x], FColor(P.R, P.G, P.B, 255), P.A);
				}
			}
		}
	}

	/** Crop to the visible part, so every crest fills its box the same way. */
	static void CropToAlpha(TArray<FColor>& Pixels, FIntPoint& Size)
	{
		FIntPoint Lo = Size, Hi(-1, -1);
		for (int32 y = 0; y < Size.Y; ++y)
		{
			for (int32 x = 0; x < Size.X; ++x)
			{
				if (Pixels[y * Size.X + x].A > 8)
				{
					Lo = FIntPoint(FMath::Min(Lo.X, x), FMath::Min(Lo.Y, y));
					Hi = FIntPoint(FMath::Max(Hi.X, x), FMath::Max(Hi.Y, y));
				}
			}
		}
		if (Hi.X < Lo.X)
		{
			return;
		}
		const FIntPoint NewSize(Hi.X - Lo.X + 1, Hi.Y - Lo.Y + 1);
		TArray<FColor> Out;
		Out.SetNumUninitialized(NewSize.X * NewSize.Y);
		for (int32 y = 0; y < NewSize.Y; ++y)
		{
			FMemory::Memcpy(&Out[y * NewSize.X], &Pixels[(Lo.Y + y) * Size.X + Lo.X], NewSize.X * sizeof(FColor));
		}
		Pixels = MoveTemp(Out);
		Size = NewSize;
	}
} // namespace FM27Bridge_Boards
using namespace FM27Bridge_Boards;

void AFM27LiveBridgeActor::DestroyStadiumScreens()
{
	for (AStaticMeshActor* Act : StadiumScreenActors)
	{
		if (IsValid(Act))
		{
			Act->Destroy();
		}
	}
	StadiumScreenActors.Empty();
}

void AFM27LiveBridgeActor::LoadStadiumBoard()
{
	DestroyStadiumScreens();
	StadiumBoard.Reset();
	LastBoardKey = 0;
	BoardBreak = 0;				// not the full time of the match before, the next match frame decides
	BreakPeriod = INDEX_NONE;
	UWorld* World = GetWorld();
	if (!World || ActiveStadiumDir.IsEmpty())
	{
		return;
	}
	const FString BoardDir = FPaths::Combine(ActiveStadiumDir, TEXT("board"));
	const TSharedPtr<FJsonObject> Doc = LoadJson(FPaths::Combine(BoardDir, TEXT("board.json")));
	double Num[8];
	if (!Doc.IsValid() || !ReadNumbers(Doc, TEXT("size"), 2, Num))
	{
		return;
	}

	TSharedPtr<FFM27StadiumBoard> Board = MakeShared<FFM27StadiumBoard>();
	Board->Size = FIntPoint(static_cast<int32>(Num[0]), static_cast<int32>(Num[1]));
	Board->DotCellPx = FMath::Clamp(static_cast<int32>(Doc->GetNumberField(TEXT("dot_cell_px"))), 0, 16);
	Doc->TryGetStringField(TEXT("home_name"), Board->HomeName);
	Doc->TryGetStringField(TEXT("home_code"), Board->HomeCode);
	Doc->TryGetStringField(TEXT("away_word"), Board->AwayWord);
	Doc->TryGetStringField(TEXT("away_code_word"), Board->AwayCodeWord);
	Doc->TryGetNumberField(TEXT("club_id"), Board->ClubId);

	TArray<FColor> AtlasPixels;
	if (!DecodePng(FPaths::Combine(BoardDir, TEXT("glyphs.png")), AtlasPixels, Board->AtlasSize))
	{
		UE_LOG(LogFM27LiveBridge, Warning, TEXT("Stadium board %s: glyphs.png is missing or unreadable"), *BoardDir);
		return;
	}
	Board->Atlas.SetNumUninitialized(AtlasPixels.Num());
	for (int32 i = 0; i < AtlasPixels.Num(); ++i)
	{
		Board->Atlas[i] = AtlasPixels[i].R;
	}
	for (const TSharedPtr<FJsonValue>& SetValue : Doc->GetArrayField(TEXT("glyph_sets")))
	{
		TMap<int32, FFM27BoardGlyph>& Set = Board->GlyphSets.AddDefaulted_GetRef();
		for (const TSharedPtr<FJsonValue>& RowValue : SetValue->AsArray())
		{
			const TArray<TSharedPtr<FJsonValue>>& Row = RowValue->AsArray();
			if (Row.Num() != 8)
			{
				continue;
			}
			FFM27BoardGlyph Glyph;
			Glyph.X = static_cast<int32>(Row[1]->AsNumber());
			Glyph.Y = static_cast<int32>(Row[2]->AsNumber());
			Glyph.W = static_cast<int32>(Row[3]->AsNumber());
			Glyph.H = static_cast<int32>(Row[4]->AsNumber());
			Glyph.OffX = static_cast<int32>(Row[5]->AsNumber());
			Glyph.OffY = static_cast<int32>(Row[6]->AsNumber());
			Glyph.Advance = static_cast<float>(Row[7]->AsNumber());
			if (Glyph.X < 0 || Glyph.Y < 0 || Glyph.X + Glyph.W > Board->AtlasSize.X || Glyph.Y + Glyph.H > Board->AtlasSize.Y)
			{
				continue;
			}
			Set.Add(static_cast<int32>(Row[0]->AsNumber()), Glyph);
		}
	}

	const TSharedPtr<FJsonObject> States = Doc->GetObjectField(TEXT("states"));
	static const TCHAR* const StateNames[BoardStateCount] = { TEXT("normal"), TEXT("goal"), TEXT("goal_away"), TEXT("half_time"), TEXT("full_time") };
	for (int32 s = 0; s < BoardStateCount; ++s)
	{
		const TSharedPtr<FJsonObject>* Found = nullptr;
		const TSharedPtr<FJsonObject> State = States.IsValid() && States->TryGetObjectField(StateNames[s], Found) ? *Found : nullptr;
		if (!State.IsValid() && s > BoardGoal)
		{
			continue; // the design does not have this picture
		}
		FIntPoint BgSize;
		if (!State.IsValid() || !DecodePng(FPaths::Combine(BoardDir, State->GetStringField(TEXT("bg"))), Board->Background[s], BgSize) || BgSize != Board->Size)
		{
			UE_LOG(LogFM27LiveBridge, Warning, TEXT("Stadium board %s: background %s is missing or has the wrong size"), *BoardDir, StateNames[s]);
			if (s > BoardGoal)
			{
				Board->Background[s].Reset();
				continue;
			}
			return;
		}
		for (const TSharedPtr<FJsonValue>& Value : State->GetArrayField(TEXT("dynamic")))
		{
			const TSharedPtr<FJsonObject> Obj = Value->AsObject();
			if (!ReadNumbers(Obj, TEXT("box"), 4, Num))
			{
				continue;
			}
			FFM27BoardItem Item;
			Item.Box = FVector4d(Num[0], Num[1], Num[2], Num[3]);
			if (Obj->GetStringField(TEXT("t")) == TEXT("crest"))
			{
				Item.CrestSide = (Obj->GetStringField(TEXT("side")) == TEXT("away")) ? 1 : 0;
				Item.bMono = Obj->HasField(TEXT("mono")) && Obj->GetBoolField(TEXT("mono"));
			}
			else
			{
				Item.Text = Obj->GetStringField(TEXT("s"));
				const FString Align = Obj->GetStringField(TEXT("align"));
				Item.Align = Align.IsEmpty() ? TEXT('c') : Align[0];
				Board->bShowsSeconds |= Item.Text.Contains(TEXT("{SS}"));
				Item.bUpper = Obj->GetBoolField(TEXT("upper"));
				Item.GlyphSet = static_cast<int32>(Obj->GetNumberField(TEXT("glyphs")));
				if (ReadNumbers(Obj, TEXT("color"), 4, Num))
				{
					Item.Color = FColor(static_cast<uint8>(Num[0]), static_cast<uint8>(Num[1]), static_cast<uint8>(Num[2]), static_cast<uint8>(Num[3]));
				}
			}
			Board->Items[s].Add(Item);
		}
	}

	LoadClubNames();

	StadiumBoard = Board;
	RenderStadiumBoard();

	// Mount the board on each screen. /Engine/BasicShapes/Plane: 100 cm quad, normal +Z, U along +X, V along +Y.
	UStaticMesh* Plane = LoadObject<UStaticMesh>(nullptr, TEXT("/Engine/BasicShapes/Plane.Plane"));
	if (!Plane || !IsValid(JumbotronMid))
	{
		return;
	}
	for (const TSharedPtr<FJsonValue>& Value : Doc->GetArrayField(TEXT("screens")))
	{
		const TSharedPtr<FJsonObject> Obj = Value->AsObject();
		double C[3], N[3], W = 0.0, H = 0.0;
		if (!ReadNumbers(Obj, TEXT("c"), 3, C) || !ReadNumbers(Obj, TEXT("n"), 3, N)
			|| !Obj->TryGetNumberField(TEXT("w"), W) || !Obj->TryGetNumberField(TEXT("h"), H) || W < 50.0 || H < 50.0)
		{
			continue;
		}
		const FVector Normal = FVector(N[0], N[1], N[2]).GetSafeNormal();
		const FVector ViewerRight = FVector::CrossProduct(FVector::UpVector, -Normal).GetSafeNormal();
		if (Normal.IsNearlyZero() || ViewerRight.IsNearlyZero())
		{
			continue;
		}
		const FVector Down = -FVector::CrossProduct(-Normal, ViewerRight).GetSafeNormal();
		FActorSpawnParameters Sp;
		Sp.ObjectFlags |= RF_Transient;
		Sp.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
		AStaticMeshActor* Act = World->SpawnActor<AStaticMeshActor>(AStaticMeshActor::StaticClass(),
			FVector(C[0], C[1], C[2]), FRotationMatrix::MakeFromXY(ViewerRight, Down).Rotator(), Sp);
		UStaticMeshComponent* Smc = Act ? Act->GetStaticMeshComponent() : nullptr;
		if (!Smc)
		{
			continue;
		}
		Smc->SetMobility(EComponentMobility::Movable);
		Smc->SetStaticMesh(Plane);
		Smc->SetMaterial(0, JumbotronMid);
		Smc->SetCastShadow(false);
		Smc->SetCollisionEnabled(ECollisionEnabled::NoCollision);
		Act->SetActorScale3D(FVector(W / 100.0, H / 100.0, 1.0));
		StadiumScreenActors.Add(Act);
	}
	UpdateStadiumScreenVisibility(bStadiumCutawayActive);
	UE_LOG(LogFM27LiveBridge, Log, TEXT("Stadium board %s: %dx%d, %d screens, %d club names"),
		*BoardDir, Board->Size.X, Board->Size.Y, StadiumScreenActors.Num(), ClubNames->Names.Num());
}

void AFM27LiveBridgeActor::UpdateStadiumScreenVisibility(bool bCutawayActive)
{
	// The stadium materials cut the near roof away for the TV gantry camera (same test as in M_Gate3 stadium
	// materials). A board mounted up there would be left hanging in the air.
	bStadiumCutawayActive = bCutawayActive;
	for (AStaticMeshActor* Act : StadiumScreenActors)
	{
		if (IsValid(Act))
		{
			const FVector P = Act->GetActorLocation();
			const bool bCutAway = bCutawayActive
				&& ((P.Y < RoofCutawayYCm && P.Z > RoofCutawayMinZCm) || (P.Y < RoofHighCutawayYCm && P.Z > RoofHighCutawayMinZCm));
			Act->SetActorHiddenInGame(bCutAway);
		}
	}
}

/** Names, codes and crests are the same for all boards and for the TV graphic: read once */
void AFM27LiveBridgeActor::LoadClubNames()
{
	if (!ClubNames.IsValid())
	{
		ClubNames = MakeShared<FFM27ClubNames>();
		if (const TSharedPtr<FJsonObject> Clubs = LoadJson(FPaths::Combine(ResolveEffectiveStadiumsDir(), TEXT("board_clubs.json"))); Clubs.IsValid())
		{
			Clubs->TryGetStringArrayField(TEXT("crest_dirs"), ClubNames->CrestDirs);
			for (const TSharedPtr<FJsonValue>& Value : Clubs->GetArrayField(TEXT("clubs")))
			{
				const TSharedPtr<FJsonObject> Club = Value->AsObject();
				if (!Club.IsValid())
				{
					continue;
				}
				ClubNames->Names.Add(static_cast<int32>(Club->GetNumberField(TEXT("id"))),
					TPair<FString, FString>(Club->GetStringField(TEXT("name")), Club->GetStringField(TEXT("code"))));
			}
		}
	}
}

const FFM27ClubCrest* AFM27LiveBridgeActor::FindClubCrest(int32 TeamId)
{
	if (TeamId <= 0 || !ClubNames.IsValid())
	{
		return nullptr;
	}
	if (const TSharedPtr<FFM27ClubCrest>* Found = ClubNames->Crests.Find(TeamId))
	{
		return Found->Get();
	}
	TSharedPtr<FFM27ClubCrest> Crest;
	for (const FString& Dir : ClubNames->CrestDirs)
	{
		const FString Path = FPaths::Combine(Dir, FString::Printf(TEXT("%d.png"), TeamId));
		if (FPaths::FileExists(Path))
		{
			Crest = MakeShared<FFM27ClubCrest>();
			if (DecodePng(Path, Crest->Pixels, Crest->Size))
			{
				CropToAlpha(Crest->Pixels, Crest->Size);
			}
			else
			{
				Crest.Reset();
			}
			break;
		}
	}
	ClubNames->Crests.Add(TeamId, Crest);
	return Crest.Get();
}

int32 AFM27LiveBridgeActor::PickBoardState(bool& bOutBlinkOff) const
{
	const FFM27StadiumBoard& Board = *StadiumBoard;
	const bool bAllStates = CVarFM27BoardStates.GetValueOnGameThread() != 0;
	const auto Has = [&Board, bAllStates](int32 State) { return bAllStates && Board.Background[State].Num() > 0; };
	bOutBlinkOff = false;
	if (ActiveBoardEventMode == 1)
	{
		const bool bGraphic = !bGoalReactionActive || ActiveBoardEventTimer < GoalGraphicSec;
		if (bGraphic && (BoardEventSide == 0 || Has(BoardGoalAway)))
		{
			return BoardEventSide == 0 ? BoardGoal : BoardGoalAway;
		}
		bOutBlinkOff = BoardEventSide == 1 && !Has(BoardGoalAway) && ActiveBoardEventTimer < AwayScoreBlinkSec && FMath::Frac(ActiveBoardEventTimer) >= 0.5f;
	}
	return BoardBreak > 0 && Has(BoardBreak) ? BoardBreak : BoardNormal;
}

/** Once per match frame of live play. Nobody has seen yet whether FM27 keeps sending "half-time" after the restart, so a running clock ends the break as well. */
void AFM27LiveBridgeActor::WatchBoardBreak(int32 Period, int64 Generation)
{
	constexpr int32 HalfTime = 1, ExtraTimeHalfTime = 3, FullTime = 5;	// SI.Match.MatchPeriod
	if (Period < 0)
	{
		return;		// FM27 had no match at hand for this frame
	}
	const FIntPoint Clock(BoardClockMin, BoardClockSec);
	if (Period != BreakPeriod || Generation != BreakGeneration)
	{
		BreakPeriod = Period;
		BreakGeneration = Generation;
		BreakClockSteps = 0;
	}
	else if (Clock != BreakClock)
	{
		++BreakClockSteps;
	}
	BreakClock = Clock;
	const int32 Before = BoardBreak;
	BoardBreak = Period == FullTime ? BoardFullTime
		: (Period == HalfTime || Period == ExtraTimeHalfTime) && BreakClockSteps < RestartClockSteps ? BoardHalfTime : 0;
	if (BoardBreak != Before)
	{
		UE_LOG(LogFM27LiveBridge, Log, TEXT("Stadium board: %s at %d:%02d, period %d"),
			BoardBreak == BoardFullTime ? TEXT("full time") : BoardBreak == BoardHalfTime ? TEXT("half-time") : TEXT("match on"), BoardClockMin, BoardClockSec, Period);
	}
}

void AFM27LiveBridgeActor::RenderStadiumBoard()
{
	if (!StadiumBoard.IsValid() || !IsValid(JumbotronMid))
	{
		return;
	}
	const FFM27StadiumBoard& Board = *StadiumBoard;
	const double StartSec = FPlatformTime::Seconds();

	const int32 HomeId = (BoardHomeTeamId > 0) ? BoardHomeTeamId : Board.ClubId;
	const TPair<FString, FString>* Home = ClubNames.IsValid() ? ClubNames->Names.Find(HomeId) : nullptr;
	const TPair<FString, FString>* Away = ClubNames.IsValid() ? ClubNames->Names.Find(BoardAwayTeamId) : nullptr;
	const bool bUsualHomeClub = !Board.HomeName.IsEmpty() && ((Board.ClubId <= 0) || (HomeId == Board.ClubId)); // no name: shared ground
	bool bBlinkOff = false;
	const int32 State = PickBoardState(bBlinkOff);

	TArray<TPair<FString, FString>, TInlineAllocator<11>> Tokens;
	Tokens.Emplace(TEXT("{HN}"), bUsualHomeClub ? Board.HomeName : (Home ? Home->Key : FString(TEXT("HOME"))));
	Tokens.Emplace(TEXT("{HC}"), bUsualHomeClub ? Board.HomeCode : (Home ? Home->Value : FString(TEXT("HOM"))));
	Tokens.Emplace(TEXT("{AN}"), Away ? Away->Key : Board.AwayWord);
	Tokens.Emplace(TEXT("{AC}"), Away ? Away->Value : Board.AwayCodeWord);
	Tokens.Emplace(TEXT("{HS}"), FString::FromInt(BoardHomeScore));
	Tokens.Emplace(TEXT("{AS}"), FString::FromInt(BoardAwayScore));
	Tokens.Emplace(TEXT("{MM2}"), FString::Printf(TEXT("%02d"), BoardClockMin));
	Tokens.Emplace(TEXT("{MM}"), FString::FromInt(BoardClockMin));
	Tokens.Emplace(TEXT("{SS}"), FString::Printf(TEXT("%02d"), BoardClockSec));
	Tokens.Emplace(TEXT("{ADD}"), (BoardAddedMin > 0) ? FString::Printf(TEXT("+%d"), BoardAddedMin) : FString());
	Tokens.Emplace(TEXT("{P}"), FString::FromInt(BoardClockMin < 45 ? 1 : 2));

	TArray<FColor> Canvas = Board.Background[State];
	for (const FFM27BoardItem& Item : Board.Items[State])
	{
		if (Item.CrestSide >= 0)
		{
			const FFM27ClubCrest* Crest = FindClubCrest(Item.CrestSide == 0 ? HomeId : BoardAwayTeamId);
			if (Crest)
			{
				DrawImageFit(Canvas, Board.Size, Item.Box, Crest->Pixels, Crest->Size, Item.bMono);
			}
			else
			{
				// No crest for this club: a plain shield in its shirt colour
				const FColor Fill = ((Item.CrestSide == 0) ? CrowdHomePrimary : CrowdAwayPrimary).ToFColorSRGB();
				FIntPoint ShieldSize(64, 72);
				TArray<FColor> Shield;
				Shield.SetNumZeroed(ShieldSize.X * ShieldSize.Y);
				for (int32 y = 0; y < ShieldSize.Y; ++y)
				{
					const float Half = (y < 40) ? 32.0f : 32.0f * (1.0f - FMath::Square((y - 40) / 32.0f));
					for (int32 x = 0; x < ShieldSize.X; ++x)
					{
						const float Edge = Half - FMath::Abs(x - 31.5f);
						if (Edge > 0.0f)
						{
							Shield[y * ShieldSize.X + x] = (Edge < 4.0f || y < 4) ? FColor::White : FColor(Fill.R, Fill.G, Fill.B, 255);
							Shield[y * ShieldSize.X + x].A = static_cast<uint8>(255.0f * FMath::Min(1.0f, Edge));
						}
					}
				}
				DrawImageFit(Canvas, Board.Size, Item.Box, Shield, ShieldSize);
			}
			continue;
		}
		if (bBlinkOff && Item.Text.Contains(TEXT("{AS}")))
		{
			continue;
		}
		FString Text = Item.Text;
		for (const TPair<FString, FString>& Token : Tokens)
		{
			Text.ReplaceInline(*Token.Key, *Token.Value, ESearchCase::CaseSensitive);
		}
		DrawRun(Canvas, Board.Size, Board, Item, Item.bUpper ? FText::FromString(Text).ToUpper().ToString() : Text); // FText: FString leaves accented letters small
	}

	FIntPoint Size = Board.Size;
	if (Board.DotCellPx > 1)
	{
		// One round LED per pixel, same falloff as _expand_dots in stadium_boards.py
		const int32 Cell = Board.DotCellPx;
		TArray<int32> Mask;
		Mask.SetNumUninitialized(Cell * Cell);
		const float Centre = (Cell - 1) * 0.5f;
		for (int32 y = 0; y < Cell; ++y)
		{
			for (int32 x = 0; x < Cell; ++x)
			{
				const float R = FMath::Sqrt(FMath::Square(x - Centre) + FMath::Square(y - Centre));
				Mask[y * Cell + x] = FMath::RoundToInt(255.0f * FMath::Clamp(1.0f + Cell * 0.42f - R, 0.10f, 1.0f));
			}
		}
		Size = FIntPoint(Board.Size.X * Cell, Board.Size.Y * Cell);
		TArray<FColor> Big;
		Big.SetNumUninitialized(Size.X * Size.Y);
		for (int32 y = 0; y < Size.Y; ++y)
		{
			const FColor* Src = &Canvas[(y / Cell) * Board.Size.X];
			const int32* Row = &Mask[(y % Cell) * Cell];
			for (int32 x = 0; x < Size.X; ++x)
			{
				const FColor& P = Src[x / Cell];
				const int32 M = Row[x % Cell];
				Big[y * Size.X + x] = FColor(static_cast<uint8>(P.R * M / 255), static_cast<uint8>(P.G * M / 255), static_cast<uint8>(P.B * M / 255), 255);
			}
		}
		Canvas = MoveTemp(Big);
	}
	UploadBoardTexture(MoveTemp(Canvas), Size);
	LastBoardRenderMs = static_cast<float>((FPlatformTime::Seconds() - StartSec) * 1000.0);
}

void AFM27LiveBridgeActor::UploadBoardTexture(TArray<FColor>&& Pixels, const FIntPoint& Size)
{
	// Screens are 100 m away and more, so the board needs mips or its text crawls.
	TArray<TArray<FColor>> Mips;
	TArray<FIntPoint> Sizes;
	Mips.Add(MoveTemp(Pixels));
	Sizes.Add(Size);
	while (Mips.Num() < 6 && Sizes.Last().X >= 32 && Sizes.Last().Y >= 32)
	{
		const FIntPoint S = Sizes.Last();
		const FIntPoint D(S.X / 2, S.Y / 2);
		TArray<FColor> Next;
		Next.SetNumUninitialized(D.X * D.Y);
		const TArray<FColor>& Src = Mips.Last();
		for (int32 y = 0; y < D.Y; ++y)
		{
			for (int32 x = 0; x < D.X; ++x)
			{
				const FColor& A = Src[(y * 2) * S.X + x * 2];
				const FColor& B = Src[(y * 2) * S.X + x * 2 + 1];
				const FColor& C = Src[(y * 2 + 1) * S.X + x * 2];
				const FColor& E = Src[(y * 2 + 1) * S.X + x * 2 + 1];
				Next[y * D.X + x] = FColor(static_cast<uint8>((A.R + B.R + C.R + E.R + 2) / 4), static_cast<uint8>((A.G + B.G + C.G + E.G + 2) / 4),
					static_cast<uint8>((A.B + B.B + C.B + E.B + 2) / 4), 255);
			}
		}
		Mips.Add(MoveTemp(Next));
		Sizes.Add(D);
	}

	if (!IsValid(JumbotronTex) || JumbotronTex->GetSizeX() != Size.X || JumbotronTex->GetSizeY() != Size.Y)
	{
		JumbotronTex = UTexture2D::CreateTransient(Size.X, Size.Y, PF_B8G8R8A8);
		if (!JumbotronTex)
		{
			return;
		}
		JumbotronTex->SRGB = true;
		JumbotronTex->Filter = TF_Trilinear;
		JumbotronTex->AddressX = TA_Clamp;
		JumbotronTex->AddressY = TA_Clamp;
		JumbotronTex->NeverStream = true;
		FTexturePlatformData* Data = JumbotronTex->GetPlatformData();
		for (int32 m = 0; m < Mips.Num(); ++m)
		{
			if (m > 0)
			{
				Data->Mips.Add(new FTexture2DMipMap(Sizes[m].X, Sizes[m].Y, 1));
			}
			FTexture2DMipMap& Mip = Data->Mips[m];
			Mip.BulkData.Lock(LOCK_READ_WRITE);
			void* Dst = Mip.BulkData.Realloc(Mips[m].Num() * sizeof(FColor));
			FMemory::Memcpy(Dst, Mips[m].GetData(), Mips[m].Num() * sizeof(FColor));
			Mip.BulkData.Unlock();
		}
		JumbotronTex->UpdateResource();
		JumbotronMid->SetTextureParameterValue(TEXT("ScoreboardTex"), JumbotronTex);
		return;
	}
	for (int32 m = 0; m < Mips.Num(); ++m)
	{
		TArray<FColor>* Copy = new TArray<FColor>(MoveTemp(Mips[m]));
		FUpdateTextureRegion2D* Region = new FUpdateTextureRegion2D(0, 0, 0, 0, Sizes[m].X, Sizes[m].Y);
		JumbotronTex->UpdateTextureRegions(m, 1, Region, Sizes[m].X * sizeof(FColor), sizeof(FColor), reinterpret_cast<uint8*>(Copy->GetData()),
			[Copy](uint8*, const FUpdateTextureRegion2D* Regions)
			{
				delete Regions;
				delete Copy;
			});
	}
}

void AFM27LiveBridgeActor::UpdateStadiumBoard(float DeltaTime)
{
	if (CrowdMoodRamp < 1.0f)
	{
		CrowdMoodRamp = FMath::Min(1.0f, CrowdMoodRamp + DeltaTime / CrowdMoodRampSec);
		UpdateCrowdShaderParams();
	}
	if (bGoalReactionActive && ActiveBoardEventTimer >= GoalReactionSec)
	{
		EndGoalReaction();
	}
	if (!StadiumBoard.IsValid())
	{
		return;
	}
	bool bBlinkOff = false;
	const int32 State = PickBoardState(bBlinkOff);
	uint32 Key = GetTypeHash(State * 2 + (bBlinkOff ? 1 : 0) + 1);
	for (const int32 V : { BoardHomeScore, BoardAwayScore, BoardClockMin, StadiumBoard->bShowsSeconds ? BoardClockSec : 0, BoardAddedMin, BoardHomeTeamId, BoardAwayTeamId })
	{
		Key = HashCombine(Key, GetTypeHash(V));
	}
	if (Key != LastBoardKey)
	{
		LastBoardKey = Key;
		RenderStadiumBoard();
	}
}

void AFM27LiveBridgeActor::StartGoalReaction(int32 ScoringSide)
{
	if (!bGoalReactionActive)
	{
		MoodsBeforeGoal = FIntPoint(HomeCrowdMood, AwayCrowdMood);
	}
	bGoalReactionActive = true;
	ActiveBoardEventMode = 1;
	ActiveBoardEventTimer = 0.0f;
	BoardEventSide = ScoringSide;
	MoodRampFrom = FIntPoint(HomeCrowdMood, AwayCrowdMood);
	CrowdMoodRamp = 0.0f;
	CrowdMoodRampSec = CrowdRiseSec;
	// 53 = big celebration, 57 = conceded (crowd mood ids, MapCrowdMoodToShaderParams)
	SetCrowdMoods(ScoringSide == 0 ? 53 : 57, ScoringSide == 0 ? 57 : 53);
	BeginGoalShots(ScoringSide);
	BeginGoalGraphic(ScoringSide);
	UE_LOG(LogFM27LiveBridge, Log, TEXT("Goal reaction: %s scored, now %d-%d at %d:%02d"),
		ScoringSide == 0 ? TEXT("home") : TEXT("away"), BoardHomeScore, BoardAwayScore, BoardClockMin, BoardClockSec);
}

void AFM27LiveBridgeActor::EndGoalReaction()
{
	if (!bGoalReactionActive)
	{
		return;
	}
	bGoalReactionActive = false;
	ActiveBoardEventMode = 0;
	ActiveBoardEventTimer = 0.0f;
	BoardEventSide = 0;
	MoodRampFrom = FIntPoint(HomeCrowdMood, AwayCrowdMood);
	CrowdMoodRamp = 0.0f;
	CrowdMoodRampSec = CrowdSettleSec;
	SetCrowdMoods(MoodsBeforeGoal.X, MoodsBeforeGoal.Y);
}

void AFM27LiveBridgeActor::UpdateMatchScore(
	int32 HomeGoals, int32 AwayGoals, int32 ClockMin, int32 ClockSec, int32 AddedMin, int32 HomeTeamId, int32 AwayTeamId, int64 Generation, bool bReplay)
{
	if (Generation != ScoreGeneration)
	{
		ScoreGeneration = Generation;
		bScoreKnown = false;
		EndGoalReaction();
		EndGoalGraphic();
		for (int32 Side = 0; Side < 2; ++Side)
		{
			StrikeOf[Side] = INDEX_NONE;			// the players of the last match
			LastCarrierOfTeam[Side] = INDEX_NONE;
		}
	}
	BoardHomeTeamId = HomeTeamId;
	BoardAwayTeamId = AwayTeamId;
	if (bReplay || HomeGoals < 0 || AwayGoals < 0)
	{
		return; // a replay shows the past: keep the score and clock of live play on the board
	}
	const int32 ClockJump = ClockMin - BoardClockMin;
	BoardClockMin = FMath::Max(0, ClockMin);
	BoardClockSec = FMath::Clamp(ClockSec, 0, 59);
	BoardAddedMin = (AddedMin > 0 && AddedMin <= MaxAddedMin) ? AddedMin : 0;
	const int32 HomeGain = HomeGoals - BoardHomeScore;
	const int32 AwayGain = AwayGoals - BoardAwayScore;
	BoardHomeScore = HomeGoals;
	BoardAwayScore = AwayGoals;
	if (!bScoreKnown)
	{
		bScoreKnown = true; // joined the match: whatever the score is, nobody just scored
		return;
	}
	if (HomeGain == 0 && AwayGain == 0)
	{
		return;
	}
	const bool bOneNewGoal = (HomeGain == 1 && AwayGain == 0) || (HomeGain == 0 && AwayGain == 1);
	if (bOneNewGoal && ClockJump >= 0 && ClockJump <= MaxLiveClockJumpMin)
	{
		StartGoalReaction(HomeGain == 1 ? 0 : 1);
	}
	else
	{
		EndGoalReaction(); // goal ruled out, or the match was skipped forward
		TakeBackGoals();
		EndGoalGraphic();
		EndMatchShot();
	}
}

void AFM27LiveBridgeActor::SetMatchBoardTeams(int32 HomeTeamId, int32 AwayTeamId)
{
	BoardHomeTeamId = HomeTeamId;
	BoardAwayTeamId = AwayTeamId;
	UpdateStadiumBoard(0.0f);
}

FString AFM27LiveBridgeActor::ApplyMatchScoreForTest(int32 HomeGoals, int32 AwayGoals, int32 ClockMin, int32 ClockSec, bool bReplay, int32 Generation)
{
	UpdateMatchScore(HomeGoals, AwayGoals, ClockMin, ClockSec, 0, BoardHomeTeamId, BoardAwayTeamId, Generation, bReplay);
	UpdateReactiveStadiumSystems(0.016f);
	return GetMatchBoardState();
}

FString AFM27LiveBridgeActor::GetMatchBoardState() const
{
	return FString::Printf(TEXT("score=%d-%d clock=%d:%02d event=%d side=%d reaction=%d timer=%.1f moods=%d,%d screens=%d board_ms=%.1f"),
		BoardHomeScore, BoardAwayScore, BoardClockMin, BoardClockSec, ActiveBoardEventMode, BoardEventSide, bGoalReactionActive ? 1 : 0,
		ActiveBoardEventTimer, HomeCrowdMood, AwayCrowdMood, StadiumScreenActors.Num(), LastBoardRenderMs);
}
