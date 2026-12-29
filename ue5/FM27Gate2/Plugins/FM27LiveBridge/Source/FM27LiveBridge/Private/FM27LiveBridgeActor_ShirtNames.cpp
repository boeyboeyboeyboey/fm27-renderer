// The players' names on their shirts. Every match gets one texture with all names (UTextureRenderTarget2D, drawn once by the canvas), one field
// per player, and the kit material (kit_print.py) shows the field of its player above his number. The small number on the shorts hangs on the
// same switch.
#include "FM27LiveBridgeActor.h"

#include "CanvasItem.h"
#include "CanvasTypes.h"
#include "Engine/Font.h"
#include "Engine/TextureRenderTarget2D.h"
#include "HAL/IConsoleManager.h"
#include "Materials/MaterialInstanceDynamic.h"
#include "Misc/App.h"
#include "TextureResource.h"

#include "FM27LiveBridgeActorInternal.h"
#include "FM27Officials.h"
#include "FM27TvGraphic.h"

static TAutoConsoleVariable<int32> CVarFM27ShirtNames(
	TEXT("r.FM27.ShirtNames"), 1,
	TEXT("Names above the numbers on the shirts and small numbers on the shorts: 1 = both, 2 = only names, 3 = only shorts, 0 = neither, as before 28 Dec 2026. Can be changed during a match."));

namespace FM27ShirtNames	// named: the build puts several files together
{
	// As kit_print.py reads them
	constexpr int32 Columns = 2;
	constexpr int32 FieldWidth = 1024;
	constexpr int32 FieldHeight = 104;
	constexpr double CapitalPx = 60.0;				// leaves room for the ring of an A and the comma below an S
	constexpr int32 Rows = (FM27_MAX_ENTITIES + Columns - 1) / Columns;
	static_assert(Rows == 25, "kit_print.py counts on 25 rows");
	constexpr double WidestInCapitals = 5.6;		// 30 cm, from armhole to armhole. A longer name gets narrower letters, as on real shirts,
	constexpr double MostSqueeze = 1.7;				// and beyond this smaller ones
}

void AFM27LiveBridgeActor::UpdateShirtNames(const FFM27MatchMetaBlock& Meta)
{
	using namespace FM27ShirtNames;
	if (!FSlateApplication::IsInitialized() || !FApp::CanEverRender())
	{
		return;
	}
	TArray<FString> Names;
	Names.SetNum(FM27_MAX_ENTITIES);
	for (uint32 i = 0; i < FMath::Min(Meta.EntityDescriptorCount, FM27_MAX_ENTITIES); ++i)
	{
		const FFM27EntityDescriptor& Desc = Meta.Entities[i];
		if (Desc.Kind == EFM27EntityKindCode::Player)
		{
			const ANSICHAR* Utf8 = reinterpret_cast<const ANSICHAR*>(Desc.ShirtNameUtf8);
			const FUTF8ToTCHAR Wide(Utf8, FCStringAnsi::Strnlen(Utf8, sizeof(Desc.ShirtNameUtf8)));
			FString Name = FString(Wide.Length(), Wide.Get()).TrimStartAndEnd();
			FString Last, First;
			if (Name.Split(TEXT(","), &Last, &First))		// FM27 has "Miley, L" where two players share a name
			{
				First.TrimStartAndEndInline();
				Name = First.IsEmpty() ? Last : First + (First.Len() == 1 ? TEXT(". ") : TEXT(" ")) + Last;
			}
			Names[i] = FText::FromString(Name).ToUpper().ToString();
		}
	}
	if (Names != ShirtNames || !ShirtNamesPicture)
	{
		if (!ShirtNamesPicture)
		{
			ShirtNamesPicture = NewObject<UTextureRenderTarget2D>(this, NAME_None, RF_Transient);
			ShirtNamesPicture->RenderTargetFormat = RTF_R8;
			ShirtNamesPicture->ClearColor = FLinearColor::Black;
			ShirtNamesPicture->bAutoGenerateMips = true;
			ShirtNamesPicture->MipsSamplerFilter = TF_Bilinear;
			ShirtNamesPicture->Filter = TF_Trilinear;
			ShirtNamesPicture->AddressX = TA_Clamp;
			ShirtNamesPicture->AddressY = TA_Clamp;
			ShirtNamesPicture->InitAutoFormat(Columns * FieldWidth, Rows * FieldHeight);
			ShirtNamesPicture->UpdateResourceImmediate(true);
		}
		FTextureRenderTargetResource* Target = ShirtNamesPicture->GameThread_GetRenderTargetResource();
		const UFont* Asset = LoadObject<UFont>(nullptr, TEXT("/Engine/EngineFonts/Roboto.Roboto"));
		if (!Target || !Asset || !GetWorld())
		{
			return;
		}
		const TSharedRef<FSlateFontMeasure> Measure = FSlateApplication::Get().GetRenderer()->GetFontMeasureService();
		constexpr double CapitalShare = 0.711;		// height of Roboto's capitals in its size
		FCanvas Canvas(Target, nullptr, GetWorld(), GetWorld()->GetFeatureLevel());
		Canvas.Clear(FLinearColor::Black);
		ShirtNameSqueeze.Init(0.0f, FM27_MAX_ENTITIES);
		int32 Drawn = 0;
		for (int32 i = 0; i < Names.Num(); ++i)
		{
			if (Names[i].IsEmpty())
			{
				continue;
			}
			const FSlateFontInfo Info = FM27TvGraphic::FitFont(TEXT("BoldCondensed"), Names[i], CapitalPx / CapitalShare, CapitalPx * WidestInCapitals * MostSqueeze, 1.0);
			const double Capital = Info.Size * CapitalShare * 96.0 / 72.0;
			const double Width = FM27TvGraphic::SizeOf(Names[i], Info).X;
			const double Baseline = (i / Columns + 0.5) * FieldHeight + 0.5 * Capital;
			// Baseline: from the bottom of the line, as a negative number
			FCanvasTextItem Item(FVector2D((i % Columns + 0.5) * FieldWidth - 0.5 * Width, Baseline - Measure->GetMaxCharacterHeight(Info) - Measure->GetBaseline(Info)),
				FText::FromString(Names[i]), Asset, FLinearColor::White);
			Item.SlateFontInfo = Info;
			Item.BlendMode = SE_BLEND_Translucent;
			Canvas.DrawItem(Item);
			ShirtNameSqueeze[i] = static_cast<float>(FMath::Max(1.0, Width / (CapitalPx * WidestInCapitals)));
			++Drawn;
		}
		Canvas.Flush_GameThread(true);
		ShirtNamesPicture->UpdateResourceImmediate(false);		// makes the smaller copies for the match camera
		ShirtNames = MoveTemp(Names);
		UE_LOG(LogFM27LiveBridge, Log, TEXT("[Names] %d names for the shirts"), Drawn);
	}
	for (UMaterialInstanceDynamic* Kit : KitShirtMats)
	{
		if (Kit)
		{
			Kit->SetTextureParameterValue(TEXT("ShirtNames"), ShirtNamesPicture);
		}
	}
}

void AFM27LiveBridgeActor::NoteKitPrintPlaces(const UTexture2D* Kit, const TArray<uint8>& Pixels, int32 Width, int32 Height)
{
	const FColor* Px = reinterpret_cast<const FColor*>(Pixels.GetData());
	const auto Visit = [Px, Width, Height](int32 Left, int32 Right, int32 Top, int32 Bottom, auto&& Take)		// percent of the picture
	{
		int32 Count = 0;
		for (int32 Y = Height * Top / 100; Y < Height * Bottom / 100; Y += 2)
		{
			for (int32 X = Width * Left / 100; X < Width * Right / 100; X += 2)
			{
				Take(FLinearColor::FromSRGBColor(Px[Y * Width + X]));
				++Count;
			}
		}
		return FMath::Max(1, Count);
	};
	FKitPrintPlaces& Places = KitPrintPlaces.Add(Kit);
	FM27Officials::MeasureKit(Px, Width, Height, Places.NearOfficials);
	Places.Shorts = FLinearColor(0.0f, 0.0f, 0.0f, 0.0f);
	FMemory::Memzero(Places.Tones);
	const int32 OnShorts = Visit(72, 79, 87, 92, [&Places](const FLinearColor& C) { Places.Shorts += C; });
	Places.Shorts *= 1.0f / OnShorts;
	const int32 OnBack = Visit(40, 60, 27, 45, [&Places](const FLinearColor& C) { Places.Tones[FMath::Clamp(FMath::FloorToInt32(16.0f * FMath::Pow(C.GetLuminance(), 1.0f / 2.2f)), 0, 15)] += 1.0f; });
	for (float& Tone : Places.Tones)
	{
		Tone /= OnBack;
	}
}

FLinearColor AFM27LiveBridgeActor::GetPrintLine(const UTexture2D* Kit, const FLinearColor& Print) const
{
	const FKitPrintPlaces* Places = Kit ? KitPrintPlaces.Find(Kit) : nullptr;
	const float Own = FMath::Pow(FMath::Clamp(Print.GetLuminance(), 0.0f, 1.0f), 1.0f / 2.2f);
	float Lost = 0.0f;		// share of the cloth on which the print is hard to see
	for (int32 i = 0; Places && i < 16; ++i)
	{
		Lost += FMath::Abs((i + 0.5f) / 16.0f - Own) < 0.22f ? Places->Tones[i] : 0.0f;
	}
	const float Line = Own < 0.55f ? 0.92f : 0.03f;
	return FLinearColor(Line, Line, Line, Lost > 0.12f ? 1.0f : 0.0f);
}

/** Data slots 25 to 27 of the kit material. The first is the player, below 0 if no name is printed */
void AFM27LiveBridgeActor::PushShirtName(int32 EntityIndex, UPrimitiveComponent& Body) const
{
	const int32 Shown = CVarFM27ShirtNames.GetValueOnGameThread();
	const float Squeeze = ShirtNameSqueeze.IsValidIndex(EntityIndex) ? ShirtNameSqueeze[EntityIndex] : 0.0f;
	const bool bName = (Shown == 1 || Shown == 2) && EntityShirtNumber[EntityIndex] > 0.0f && Squeeze > 0.0f;
	Body.SetCustomPrimitiveDataFloat(25, static_cast<float>(bName ? EntityIndex + 1 : -EntityIndex - 1));
	Body.SetCustomPrimitiveDataFloat(26, Squeeze);
	Body.SetCustomPrimitiveDataFloat(27, Shown == 1 || Shown == 3 ? 1.0f : 0.0f);
}
