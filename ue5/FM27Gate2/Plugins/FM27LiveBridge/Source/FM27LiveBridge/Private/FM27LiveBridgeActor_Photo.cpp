// The photo mode of the replay: a moment stands still, and lens, focus and look of the picture can be set as in EA FC's photo mode. The
// pictures go to Saved/Photos of the project, as large as the window.
#include "FM27LiveBridgeActor.h"

#include "CineCameraActor.h"
#include "CineCameraComponent.h"
#include "Engine/PostProcessVolume.h"
#include "HAL/FileManager.h"
#include "Misc/DateTime.h"
#include "Misc/Paths.h"
#include "UnrealClient.h"

#include "FM27LiveBridgeActorInternal.h"
#include "FM27Replay.h"
#include "FM27TvGraphic.h"

using namespace FM27TvGraphic;

namespace FM27Bridge_Photo
{
	enum ESetting { Zoom, Focus, Aperture, Roll, Filter, Vignette, Contrast, Highlights, Exposure, NumSettings };
	const TCHAR* const Names[NumSettings] = { TEXT("Zoom"), TEXT("Focus"), TEXT("Aperture"), TEXT("Roll"), TEXT("Filter"), TEXT("Vignette"), TEXT("Contrast"), TEXT("Highlights"), TEXT("Exposure") };
	constexpr float Stops[] = { 1.4f, 2.0f, 2.8f, 4.0f, 5.6f, 8.0f, 11.0f, 16.0f, 22.0f, 32.0f };
	const TCHAR* const Filters[] = { TEXT("None"), TEXT("Mono"), TEXT("Cool"), TEXT("Warm"), TEXT("Alive") };
	constexpr int32 FilterMono = 1;
	constexpr int32 FilterCool = 2;
	constexpr int32 FilterWarm = 3;
	constexpr int32 FilterAlive = 4;

	constexpr double NearestFocusCm = 50.0;
	constexpr double FarthestFocusCm = 4000.0;		// EA FC's 40 m, behind that everything is far away
	constexpr double FirstRepeatSec = 0.35;
	constexpr double RepeatSec = 0.07;
	constexpr double FullExposureStops = 2.0;		// 100% = four times as bright
	constexpr double MessageSec = 4.0;
	constexpr int32  PicturesWithoutBar = 3;		// before the picture is taken, and after it

	constexpr double TopPx = 36.0;
	constexpr double RowPx = 78.0;
	constexpr double CellPx = 152.0;
}
using namespace FM27Bridge_Photo;

bool AFM27LiveBridgeActor::IsPhotoOn() const
{
	return bReplayOn && Replay->Photo.bOn;
}

void AFM27LiveBridgeActor::StartPhoto()
{
	FFM27Replay& R = *Replay;
	UCineCameraComponent* Lens = BroadcastCamera->GetCineCameraComponent();
	if (!Lens)
	{
		return;
	}
	if (R.Cam == FFM27Replay::ECam::Match)
	{
		// From where the match camera is now
		R.Cam = FFM27Replay::ECam::Free;
		CameraMode = 2;
		FreeCamLoc = BroadcastCamera->GetActorLocation();
		FreeCamRot = BroadcastCamera->GetActorRotation();
		R.FocalMm = Lens->CurrentFocalLength;
	}
	FFM27Photo& P = R.Photo;
	P = FFM27Photo();
	P.bOn = true;
	P.LivePost = Lens->PostProcessSettings;
	P.LiveMaxStop = Lens->LensSettings.MaxFStop;
	P.LiveStop = Lens->CurrentAperture;
	Lens->LensSettings.MaxFStop = FMath::Max(P.LiveMaxStop, Stops[UE_ARRAY_COUNT(Stops) - 1]);
	R.bPlays = false;
	R.bBar = true;
	UE_LOG(LogFM27LiveBridge, Log, TEXT("[Replay] photo mode"));
}

void AFM27LiveBridgeActor::EndPhoto()
{
	if (!Replay.IsValid() || !Replay->Photo.bOn)
	{
		return;
	}
	Replay->Photo.bOn = false;
	if (UCineCameraComponent* Lens = IsValid(BroadcastCamera) ? BroadcastCamera->GetCineCameraComponent() : nullptr)
	{
		Lens->PostProcessSettings = Replay->Photo.LivePost;
		Lens->LensSettings.MaxFStop = Replay->Photo.LiveMaxStop;
		Lens->CurrentAperture = Replay->Photo.LiveStop;
		Lens->FocusSettings.FocusMethod = ECameraFocusMethod::Disable;
	}
}

void AFM27LiveBridgeActor::ChangePhotoValue(int32 Steps)
{
	FFM27Replay& R = *Replay;
	FFM27Photo& P = R.Photo;
	const auto Percent = [Steps](float& Value, float Least) { Value = FMath::Clamp(Value + 5.0f * Steps, Least, 100.0f); };
	switch (P.Setting)
	{
	case Zoom:
		R.FocalMm = FMath::Clamp(R.FocalMm * FMath::Pow(1.04f, Steps), 10.0f, 180.0f);
		break;
	case Focus:
		// Down to the nearest and once more: by itself again
		if (P.FocusCm <= 0.0)
		{
			P.FocusCm = Steps > 0 ? FMath::Clamp(P.ShownFocusCm, NearestFocusCm, FarthestFocusCm) : 0.0;
		}
		else
		{
			const double Next = P.FocusCm * FMath::Pow(1.05, Steps);
			P.FocusCm = Next < NearestFocusCm ? 0.0 : FMath::Min(Next, FarthestFocusCm);
		}
		break;
	case Aperture:
		P.Stop = FMath::Clamp(P.Stop + Steps, 0, static_cast<int32>(UE_ARRAY_COUNT(Stops)) - 1);
		break;
	case Roll:
		P.RollDeg = FMath::Clamp(P.RollDeg + Steps, -45.0f, 45.0f);
		break;
	case Filter:
		P.Filter = (P.Filter + Steps + static_cast<int32>(UE_ARRAY_COUNT(Filters))) % static_cast<int32>(UE_ARRAY_COUNT(Filters));
		break;
	case Vignette:
		Percent(P.Vignette, 0.0f);
		break;
	case Contrast:
		Percent(P.Contrast, -100.0f);
		break;
	case Highlights:
		Percent(P.Highlights, -100.0f);
		break;
	case Exposure:
		Percent(P.Exposure, -100.0f);
		break;
	default:
		break;
	}
}

/** One key or button. False if it means the same as in the replay. */
bool AFM27LiveBridgeActor::PhotoAction(EFM27ReplayAction Action)
{
	FFM27Replay& R = *Replay;
	FFM27Photo& P = R.Photo;
	switch (Action)
	{
	case EFM27ReplayAction::SavePicture:	// also without the photo mode
		if (P.SaveIn <= 0)
		{
			P.SaveIn = 2 * PicturesWithoutBar;
			P.Message.Empty();
		}
		return true;
	case EFM27ReplayAction::Photo:
		if (P.bOn)
		{
			EndPhoto();
		}
		else
		{
			StartPhoto();
		}
		return true;
	default:
		break;
	}
	if (!P.bOn)
	{
		return false;
	}
	switch (Action)
	{
	case EFM27ReplayAction::PreviousSetting:
	case EFM27ReplayAction::NextSetting:
		P.Setting = (P.Setting + (Action == EFM27ReplayAction::NextSetting ? 1 : NumSettings - 1)) % NumSettings;
		return true;
	case EFM27ReplayAction::ResetPhoto:
	{
		const FFM27Photo Old = P;
		P = FFM27Photo();
		P.bOn = true;
		P.Setting = Old.Setting;
		P.LivePost = Old.LivePost;
		P.LiveMaxStop = Old.LiveMaxStop;
		P.LiveStop = Old.LiveStop;
		P.ShownFocusCm = Old.ShownFocusCm;
		R.FocalMm = 50.0f;
		return true;
	}
	case EFM27ReplayAction::NextCamera:
		R.bCamFresh = R.Cam != FFM27Replay::ECam::Orbit;
		R.Cam = R.Cam == FFM27Replay::ECam::Orbit ? FFM27Replay::ECam::Free : FFM27Replay::ECam::Orbit;
		return true;
	case EFM27ReplayAction::PlayPause:		// the moment stands still
	case EFM27ReplayAction::StepBack:
	case EFM27ReplayAction::StepForward:
	case EFM27ReplayAction::Slower:
	case EFM27ReplayAction::Faster:
		return true;
	default:
		return false;
	}
}

/** How far away the sharp part is: whoever is nearest to the middle of the picture, else the grass there */
double AFM27LiveBridgeActor::FindFocusCm(FVector& OutPoint) const
{
	const FFM27Replay& R = *Replay;
	const FVector Eye = BroadcastCamera->GetActorLocation();
	const FVector Ahead = BroadcastCamera->GetActorForwardVector();
	const double TanHalfV = 0.5 * 20.25 / FMath::Max(R.FocalMm, 1.0f);
	double Best = 0.45 * TanHalfV;		// farther from the middle does not count
	double Depth = 0.0;
	const auto Try = [&](const FVector& Point, const FVector& SharpAt)
	{
		const double Along = (Point - Eye) | Ahead;
		if (Along > 30.0)
		{
			const double Beside = (Point - Eye - Ahead * Along).Size() / Along;
			if (Beside < Best)
			{
				Best = Beside;
				OutPoint = SharpAt;
				Depth = (SharpAt - Eye) | Ahead;
			}
		}
	};
	for (int32 i = 0; i < FM27_MAX_ENTITIES; ++i)
	{
		FVector At, Forward;
		if (GetReplayPerson(i, At, Forward))
		{
			for (const double Height : { 25.0, 60.0, 95.0, 130.0, 165.0 })
			{
				Try(At + FVector(0.0, 0.0, Height), At + FVector(0.0, 0.0, 120.0));
			}
		}
	}
	Try(R.BallPosCm, R.BallPosCm);
	if (Depth <= 0.0)
	{
		const double ToGround = Ahead.Z < -0.01 ? -Eye.Z / Ahead.Z : FarthestFocusCm;
		Depth = FMath::Clamp(ToGround, NearestFocusCm, FarthestFocusCm);
		OutPoint = Eye + Ahead * Depth;
	}
	return Depth;
}

/** After the camera has its place */
void AFM27LiveBridgeActor::ApplyPhoto(float RealDt)
{
	FFM27Replay& R = *Replay;
	FFM27Photo& P = R.Photo;
	UCineCameraComponent* Lens = BroadcastCamera->GetCineCameraComponent();
	const uint32 Held = CameraControls.FreeCamButtons;
	const float Value = P.Value != 0.0f ? P.Value : ((Held & EFM27FreeCamButton::ValueUp) ? 1.0f : 0.0f) - ((Held & EFM27FreeCamButton::ValueDown) ? 1.0f : 0.0f);
	if (Value == 0.0f)
	{
		P.NextStepSec = 0.0;
		P.HeldSec = 0.0;
	}
	else
	{
		if (P.HeldSec >= P.NextStepSec)
		{
			ChangePhotoValue(Value > 0.0f ? 1 : -1);
			P.NextStepSec = P.NextStepSec <= 0.0 ? FirstRepeatSec : P.HeldSec + RepeatSec;
		}
		P.HeldSec += RealDt;
	}

	Lens->SetCurrentFocalLength(R.FocalMm);
	const double Sharp = P.FocusCm > 0.0 ? P.FocusCm : FindFocusCm(P.FocusPoint);
	P.ShownFocusCm = P.ShownFocusCm <= 0.0 || R.bJump || R.bCamFresh ? Sharp : FMath::Lerp(Sharp, P.ShownFocusCm, FMath::Exp(-10.0 * static_cast<double>(RealDt)));
	Lens->FocusSettings.FocusMethod = ECameraFocusMethod::Manual;
	Lens->FocusSettings.ManualFocusDistance = static_cast<float>(P.ShownFocusCm);
	Lens->CurrentAperture = Stops[P.Stop];
	FRotator Rot = BroadcastCamera->GetActorRotation();
	Rot.Roll = P.RollDeg;
	BroadcastCamera->SetActorRotation(Rot);

	// On top of what light and weather ask for
	FPostProcessSettings& S = Lens->PostProcessSettings;
	S = P.LivePost;
	if (!IsValid(PostProcessActor))
	{
		return;
	}
	const FPostProcessSettings& Base = PostProcessActor->Settings;
	const double Colour = P.Filter == FilterMono ? 0.0 : P.Filter == FilterAlive ? 1.28 : 1.0;
	const double Hard = (1.0 + 0.0035 * P.Contrast) * (P.Filter == FilterMono ? 1.06 : P.Filter == FilterAlive ? 1.05 : 1.0);
	const double Bright = 1.0 + 0.005 * P.Highlights;
	S.bOverride_ColorSaturation = true;
	S.ColorSaturation = FVector4(Base.ColorSaturation.X * Colour, Base.ColorSaturation.Y * Colour, Base.ColorSaturation.Z * Colour, Base.ColorSaturation.W);
	S.bOverride_ColorContrast = true;
	S.ColorContrast = FVector4(Base.ColorContrast.X * Hard, Base.ColorContrast.Y * Hard, Base.ColorContrast.Z * Hard, Base.ColorContrast.W);
	S.bOverride_ColorGainHighlights = true;
	S.ColorGainHighlights = FVector4(Base.ColorGainHighlights.X * Bright, Base.ColorGainHighlights.Y * Bright, Base.ColorGainHighlights.Z * Bright, Base.ColorGainHighlights.W);
	S.bOverride_VignetteIntensity = true;
	S.VignetteIntensity = FMath::Lerp(Base.bOverride_VignetteIntensity ? Base.VignetteIntensity : FPostProcessSettings().VignetteIntensity, 1.6f, 0.01f * P.Vignette);	// the match has one too
	S.bOverride_AutoExposureBias = true;
	S.AutoExposureBias = Base.AutoExposureBias + static_cast<float>(0.01 * P.Exposure * FullExposureStops);
	if (P.Filter == FilterCool || P.Filter == FilterWarm)
	{
		S.bOverride_WhiteTemp = true;
		S.WhiteTemp = (Base.bOverride_WhiteTemp ? Base.WhiteTemp : 6500.0f) + (P.Filter == FilterWarm ? 1500.0f : -1100.0f);
	}
}

/** Once per picture: the bar goes, the picture is taken, the bar comes back */
void AFM27LiveBridgeActor::TakePicture()
{
	FFM27Photo& P = Replay->Photo;
	if (P.SaveIn <= 0)
	{
		return;
	}
	--P.SaveIn;
	if (P.SaveIn == PicturesWithoutBar)
	{
		P.File = FPaths::ConvertRelativePathToFull(FPaths::Combine(FPaths::ProjectSavedDir(), TEXT("Photos"), FDateTime::Now().ToString(TEXT("FM27_%Y-%m-%d_%H-%M-%S.png"))));
		IFileManager::Get().MakeDirectory(*FPaths::GetPath(P.File), true);
		FScreenshotRequest::RequestScreenshot(P.File, false, false);
	}
	else if (P.SaveIn == 0)
	{
		P.MessageUntilSec = PlaySec + MessageSec;
		P.Message = TEXT("Saved in Saved/Photos: ") + FPaths::GetCleanFilename(P.File);
		UE_LOG(LogFM27LiveBridge, Log, TEXT("[Replay] picture %s"), *P.File);
	}
}

void AFM27LiveBridgeActor::DrawPhotoBar(UCanvas* Canvas)
{
	const FFM27Replay& R = *Replay;
	const FFM27Photo& P = R.Photo;
	FCanvas* C = Canvas->Canvas;
	const UFont* Asset = R.Font.Get();
	const double S = Canvas->ClipY / 1080.0;
	const double Cell = FMath::Min(CellPx * S, (Canvas->ClipX - 40.0 * S) / NumSettings);
	const double X = 0.5 * (Canvas->ClipX - Cell * NumSettings);
	const double Y = TopPx * S;
	const double Row = RowPx * S;
	const FLinearColor Dark(0.01f, 0.01f, 0.015f, 1.0f);
	const FLinearColor White(1.0f, 1.0f, 1.0f, 1.0f);
	const FLinearColor Grey(0.62f, 0.64f, 0.68f, 1.0f);
	const FSlateFontInfo Small = Font(TEXT("Regular"), 18.0, S);
	Box(C, X, Y, Cell * NumSettings, Row, PanelColor);
	const auto Percent = [](float Value) { return FString::Printf(TEXT("%s%d%%"), Value > 0.0f ? TEXT("+") : TEXT(""), FMath::RoundToInt32(Value)); };
	for (int32 k = 0; k < NumSettings; ++k)
	{
		FString Value;
		switch (k)
		{
		case Zoom: Value = FString::Printf(TEXT("%d mm"), FMath::RoundToInt32(R.FocalMm)); break;
		case Focus: Value = FString::Printf(TEXT("%s%.1f m"), P.FocusCm > 0.0 ? TEXT("") : TEXT("Auto "), P.ShownFocusCm / 100.0); break;
		case Aperture: Value = TEXT("f/") + FString::SanitizeFloat(FMath::RoundToDouble(Stops[P.Stop] * 10.0) / 10.0, 0); break;
		case Roll: Value = FString::Printf(TEXT("%d deg"), FMath::RoundToInt32(P.RollDeg)); break;
		case Filter: Value = Filters[P.Filter]; break;
		case Vignette: Value = Percent(P.Vignette); break;
		case Contrast: Value = Percent(P.Contrast); break;
		case Highlights: Value = Percent(P.Highlights); break;
		default: Value = Percent(P.Exposure); break;
		}
		const bool bChosen = k == P.Setting;
		const double Left = X + k * Cell;
		if (bChosen)
		{
			Box(C, Left, Y, Cell, Row, CrestColor);
		}
		Write(C, Asset, Names[k], Small, Left + 0.5 * Cell, Y + 0.30 * Row, bChosen ? Dark : Grey, 0.5);
		Write(C, Asset, Value, FitFont(TEXT("BoldCondensed"), Value, 29.0, Cell / S - 12.0, S), Left + 0.5 * Cell, Y + 0.67 * Row, bChosen ? Dark : White, 0.5);
	}

	// Where it is sharp, while that is being set
	if (P.Setting == Focus && P.FocusCm <= 0.0)
	{
		const FVector At = Canvas->Project(P.FocusPoint, false);
		const double Half = 34.0 * S;
		const double Long = 16.0 * S;
		const double Thick = 3.0 * S;
		if (At.Z > 0.0)
		{
			for (int32 k = 0; k < 4; ++k)
			{
				const double Px = At.X + ((k & 1) ? Half : -Half);
				const double Py = At.Y + ((k & 2) ? Half : -Half);
				Box(C, (k & 1) ? Px - Long : Px, (k & 2) ? Py - Thick : Py, Long, Thick, White);
				Box(C, (k & 1) ? Px - Thick : Px, (k & 2) ? Py - Long : Py, Thick, Long, White);
			}
		}
	}
}
