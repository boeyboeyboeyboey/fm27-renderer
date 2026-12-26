// What the TV graphics have in common: fonts, boxes, text and a club's crest on Unreal's canvas. Sizes are for a picture 1080 high.
#pragma once

#include "CoreMinimal.h"
#include "CanvasItem.h"
#include "Engine/Canvas.h"
#include "Engine/Font.h"
#include "Engine/Texture2D.h"
#include "Fonts/FontMeasure.h"
#include "Framework/Application/SlateApplication.h"
#include "Styling/CoreStyle.h"
#include "UObject/StrongObjectPtr.h"

namespace FM27TvGraphic
{
	constexpr double BottomPx = 984.0;		// FM27's own bar begins at 94% of the height
	constexpr double NameHeightPx = 72.0;
	constexpr double DetailHeightPx = 44.0;
	constexpr double CrestWidthPx = 100.0;
	constexpr double PadPx = 26.0;
	inline const FLinearColor PanelColor(0.006f, 0.007f, 0.012f, 0.94f);
	inline const FLinearColor CrestColor(0.85f, 0.86f, 0.88f, 1.0f);

	inline double EaseOut(double T)
	{
		T = 1.0 - FMath::Clamp(T, 0.0, 1.0);
		return 1.0 - T * T * T;
	}

	inline FSlateFontInfo Font(const TCHAR* Face, double Px, double Scale)
	{
		return FCoreStyle::GetDefaultFontStyle(Face, FMath::Max(6, FMath::RoundToInt32(Px * Scale * 0.75)));	// points at 96 dpi
	}

	inline FVector2D SizeOf(const FString& Text, const FSlateFontInfo& Info)
	{
		return FSlateApplication::IsInitialized() ? FVector2D(FSlateApplication::Get().GetRenderer()->GetFontMeasureService()->Measure(Text, Info)) : FVector2D::ZeroVector;
	}

	/** As large as Px, smaller if the text would be wider than MostPx */
	inline FSlateFontInfo FitFont(const TCHAR* Face, const FString& Text, double Px, double MostPx, double Scale)
	{
		FSlateFontInfo Info = Font(Face, Px, Scale);
		while (Info.Size > 6 && SizeOf(Text, Info).X > MostPx * Scale)	// whole points, so step by step
		{
			Info.Size -= 1;
		}
		return Info;
	}

	inline void Box(FCanvas* Canvas, double X, double Y, double W, double H, const FLinearColor& Color)
	{
		FCanvasTileItem Tile(FVector2D(X, Y), FVector2D(W, H), Color);
		Tile.BlendMode = SE_BLEND_Translucent;
		Canvas->DrawItem(Tile);
	}

	/** Asset: without one the canvas draws no text at all, although it then uses Info. Align 0 = begins at X, 0.5 = centred there, 1 = ends there */
	inline void Write(FCanvas* Canvas, const UFont* Asset, const FString& Text, const FSlateFontInfo& Info, double X, double MiddleY, const FLinearColor& Color, double Align = 0.0)
	{
		const FVector2D Size = SizeOf(Text, Info);
		FCanvasTextItem Item(FVector2D(X - Align * Size.X, MiddleY - 0.5 * Size.Y), FText::FromString(Text), Asset, Color);
		Item.SlateFontInfo = Info;
		Item.BlendMode = SE_BLEND_Translucent;
		Canvas->DrawItem(Item);
	}

	/** Black and navy would not stand out from the panel */
	inline FLinearColor Visible(FLinearColor Color)
	{
		Color.A = 1.0f;
		return Color.GetLuminance() < 0.02f ? FMath::Lerp(Color, FLinearColor::White, 0.06f) : Color;
	}

	struct FCrest
	{
		TStrongObjectPtr<UTexture2D> Texture;
		FIntPoint Size = FIntPoint::ZeroValue;

		void Set(const TArray<FColor>& Pixels, const FIntPoint& InSize)
		{
			Texture.Reset();
			Size = InSize;
			if (Size.X <= 0 || Size.Y <= 0 || Pixels.Num() != Size.X * Size.Y)
			{
				return;
			}
			Texture.Reset(UTexture2D::CreateTransient(Size.X, Size.Y, PF_B8G8R8A8));
			if (UTexture2D* New = Texture.Get())
			{
				FTexture2DMipMap& Mip = New->GetPlatformData()->Mips[0];
				FMemory::Memcpy(Mip.BulkData.Lock(LOCK_READ_WRITE), Pixels.GetData(), Pixels.Num() * sizeof(FColor));
				Mip.BulkData.Unlock();
				New->SRGB = true;
				New->NeverStream = true;
				New->UpdateResource();
			}
		}

		void Draw(FCanvas* Canvas, double X, double Y, double W, double H, double Shown, float Alpha) const
		{
			Box(Canvas, X, Y, FMath::Min(W, Shown), H, CrestColor);
			const FTextureResource* Resource = Texture.IsValid() ? Texture->GetResource() : nullptr;
			if (Resource && Alpha > 0.0f)
			{
				const double Fit = FMath::Min(0.80 * W / Size.X, 0.84 * H / Size.Y);
				const FVector2D S(Size.X * Fit, Size.Y * Fit);
				FCanvasTileItem Tile(FVector2D(X + 0.5 * (W - S.X), Y + 0.5 * (H - S.Y)), Resource, S, FLinearColor(1.0f, 1.0f, 1.0f, Alpha));
				Tile.BlendMode = SE_BLEND_Translucent;
				Canvas->DrawItem(Tile);
			}
		}
	};
}
