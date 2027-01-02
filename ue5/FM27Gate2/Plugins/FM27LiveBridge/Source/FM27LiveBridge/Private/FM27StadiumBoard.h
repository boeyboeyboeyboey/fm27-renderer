#pragma once

#include "CoreMinimal.h"

struct FFM27BoardGlyph
{
	int32 X = 0, Y = 0, W = 0, H = 0; // rectangle in the atlas
	int32 OffX = 0, OffY = 0;         // from the pen position and the baseline
	float Advance = 0.0f;
};

/** One live element of a board: a club crest (CrestSide 0 home, 1 away) or a line of text with {tokens}. */
struct FFM27BoardItem
{
	FVector4d Box = FVector4d(0, 0, 0, 0); // x, y, width, height in board pixels
	int32 CrestSide = -1;
	bool bMono = false;
	FString Text;
	TCHAR Align = TEXT('c');
	bool bUpper = true;
	int32 GlyphSet = 0;
	FColor Color = FColor::White;
};

/** The pictures of a board. Every board has the first two. */
enum EFM27BoardState : int32 { BoardNormal = 0, BoardGoal, BoardGoalAway, BoardHalfTime, BoardFullTime, BoardStateCount };

/** A club's board design, loaded from stadiums/<id>/board. A picture the club's design does not have is empty. */
struct FFM27StadiumBoard
{
	FIntPoint Size = FIntPoint::ZeroValue;
	int32 DotCellPx = 0; // above 0: each board pixel is one round LED of this many texture pixels
	FString HomeName, HomeCode, AwayWord, AwayCodeWord;
	int32 ClubId = 0;
	TArray<uint8> Atlas;
	FIntPoint AtlasSize = FIntPoint::ZeroValue;
	TArray<TMap<int32, FFM27BoardGlyph>> GlyphSets;
	TArray<FColor> Background[BoardStateCount];
	TArray<FFM27BoardItem> Items[BoardStateCount];
	bool bShowsSeconds = false; // no {SS} anywhere: one redraw a minute is enough
};

struct FFM27ClubCrest
{
	TArray<FColor> Pixels;
	FIntPoint Size = FIntPoint::ZeroValue;
};

/** Club names and crest folders shared by all boards, from stadiums/board_clubs.json. */
struct FFM27ClubNames
{
	TMap<int32, TPair<FString, FString>> Names; // team id -> full name, short code
	TArray<FString> CrestDirs;
	TMap<int32, TSharedPtr<FFM27ClubCrest>> Crests;
};
