#include "FM27LiveGameMode.h"
#include "FM27LiveBridgeActor.h"

#include "Engine/Engine.h"
#include "EngineUtils.h"
#include "InputCoreTypes.h"

static AFM27LiveBridgeActor* FindBridge(UWorld* World)
{
	for (TActorIterator<AFM27LiveBridgeActor> It(World); It; ++It)
	{
		return *It;
	}
	return nullptr;
}

AFM27LiveGameMode::AFM27LiveGameMode()
{
	HUDClass = AFM27LiveHUD::StaticClass();
	PlayerControllerClass = AFM27LivePlayerController::StaticClass();
	DefaultPawnClass = nullptr;
}

void AFM27LiveHUD::DrawHUD()
{
	Super::DrawHUD();

	UWorld* World = GetWorld();
	if (!World)
	{
		return;
	}

	AFM27LiveBridgeActor* Bridge = FindBridge(World);
	if (Bridge)
	{
		Bridge->DrawDronePicture(Canvas);
	}
	if (Bridge && Bridge->IsReplayOn())
	{
		Bridge->DrawReplayBar(Canvas);
		return;
	}
	if (Bridge)
	{
		Bridge->DrawGoalGraphic(Canvas);
		Bridge->DrawMatchTitle(Canvas);
	}
	if (!Bridge || !Bridge->ShouldDrawHud())
	{
		return;
	}

	const FString StatusText = Bridge->GetHudStatusLine();
	UFont* HudFont = GEngine ? GEngine->GetSmallFont() : nullptr;
	float TextW = 0.0f;
	float TextH = 0.0f;
	GetTextSize(StatusText, TextW, TextH, HudFont, 1.1f);
	const float BoxW = FMath::Max(240.0f, TextW + 20.0f);
	const float BoxH = FMath::Max(28.0f, TextH + 10.0f);
	DrawRect(FLinearColor(0.02f, 0.03f, 0.05f, 0.74f), 16.0f, 16.0f, BoxW, BoxH);
	DrawText(StatusText, FLinearColor(0.95f, 0.97f, 1.0f, 1.0f), 26.0f, 21.0f, HudFont, 1.1f);
}

void AFM27LivePlayerController::PlayerTick(float DeltaTime)
{
	Super::PlayerTick(DeltaTime);

	if (WasInputKeyJustPressed(EKeys::T))
	{
		if (AFM27LiveBridgeActor* Bridge = GetWorld() ? FindBridge(GetWorld()) : nullptr)
		{
			Bridge->CycleTacticLines();
		}
	}
	if (WasInputKeyJustPressed(EKeys::U))
	{
		if (AFM27LiveBridgeActor* Bridge = GetWorld() ? FindBridge(GetWorld()) : nullptr)
		{
			Bridge->CycleDrone();
		}
	}
	if (SteerReplay())
	{
		return;	// the keys mean something else there
	}

	const bool bToggleCam = WasInputKeyJustPressed(EKeys::C);
	const bool bToggleOfficials = WasInputKeyJustPressed(EKeys::O);
	const bool bToggleHud = WasInputKeyJustPressed(EKeys::H);
	const bool bCycleLighting = WasInputKeyJustPressed(EKeys::L);
	const bool bCycleWeather = WasInputKeyJustPressed(EKeys::P);
	const bool bReloadStadium = WasInputKeyJustPressed(EKeys::R);
	const bool bToggleNetTint = WasInputKeyJustPressed(EKeys::N);
	const bool bResetCam = WasInputKeyJustPressed(EKeys::BackSpace);
	const int32 OtherPlayer = (WasInputKeyJustPressed(EKeys::Period) ? 1 : 0) - (WasInputKeyJustPressed(EKeys::Comma) ? 1 : 0);

	float ScrollDelta = 0.0f;
	if (WasInputKeyJustPressed(EKeys::MouseScrollUp) || WasInputKeyJustPressed(EKeys::Equals))
	{
		ScrollDelta += 2.5f;
	}
	if (WasInputKeyJustPressed(EKeys::MouseScrollDown) || WasInputKeyJustPressed(EKeys::Hyphen))
	{
		ScrollDelta -= 2.5f;
	}

	const float FwdAxis = (IsInputKeyDown(EKeys::W) ? 1.0f : 0.0f) - (IsInputKeyDown(EKeys::S) ? 1.0f : 0.0f);
	const float RightAxis = (IsInputKeyDown(EKeys::D) ? 1.0f : 0.0f) - (IsInputKeyDown(EKeys::A) ? 1.0f : 0.0f);
	const float UpAxis = ((IsInputKeyDown(EKeys::E) || IsInputKeyDown(EKeys::PageUp)) ? 1.0f : 0.0f)
		- ((IsInputKeyDown(EKeys::Q) || IsInputKeyDown(EKeys::PageDown)) ? 1.0f : 0.0f);
	const bool bFastBoost = IsInputKeyDown(EKeys::LeftShift) || IsInputKeyDown(EKeys::RightShift);

	float MouseDx = 0.0f;
	float MouseDy = 0.0f;
	if (IsInputKeyDown(EKeys::RightMouseButton))
	{
		GetInputMouseDelta(MouseDx, MouseDy);
	}

	const bool bHasCamAction = bResetCam || (ScrollDelta != 0.0f) || (FwdAxis != 0.0f) || (RightAxis != 0.0f)
		|| (UpAxis != 0.0f) || (MouseDx != 0.0f) || (MouseDy != 0.0f);
	if (!bToggleCam && !bToggleOfficials && !bToggleHud && !bCycleLighting && !bCycleWeather && !bReloadStadium && !bToggleNetTint && !bHasCamAction && OtherPlayer == 0)
	{
		return;
	}

	if (UWorld* World = GetWorld())
	{
		for (TActorIterator<AFM27LiveBridgeActor> It(World); It; ++It)
		{
			if (bToggleCam)
			{
				It->ToggleCameraMode();
			}
			if (bToggleOfficials)
			{
				It->ToggleOfficials();
			}
			if (bToggleHud)
			{
				It->ToggleHud();
			}
			if (bCycleLighting)
			{
				It->CycleLightingPreset();
			}
			if (bCycleWeather)
			{
				It->CycleWeatherPreset();
			}
			if (bReloadStadium)
			{
				It->ReloadDropInStadium();
			}
			if (bToggleNetTint)
			{
				It->ToggleTeamColoredNets();
			}
			It->FollowOtherPlayer(OtherPlayer);

			const int32 CamMode = It->GetCameraMode();
			const float ClampedDt = FMath::Clamp(DeltaTime, 0.001f, 0.1f);
			if (bResetCam && CamMode == 0)
			{
				It->ResetBroadcastCamera();
			}
			else if (CamMode == 0 && ((ScrollDelta != 0.0f) || (UpAxis != 0.0f) || (FwdAxis != 0.0f)))
			{
				It->AdjustBroadcastCamera(
					ScrollDelta,
					UpAxis * 1200.0f * ClampedDt,
					-FwdAxis * 1400.0f * ClampedDt);
			}
			else if (CamMode == 8 && bResetCam)
			{
				It->ResetManagerView();
			}
			else if (CamMode == 8 && bHasCamAction)
			{
				It->SteerManagerView(140.0 * FwdAxis * ClampedDt, 140.0 * RightAxis * ClampedDt, MouseDx * 2.2, MouseDy * 2.2, 0.04 * ScrollDelta);
			}
			else if (CamMode == 2 && bHasCamAction)
			{
				It->ApplyFreeCameraInput(
					FwdAxis,
					RightAxis,
					UpAxis,
					MouseDx * 2.2f,
					MouseDy * 2.2f,
					ScrollDelta,
					bFastBoost,
					DeltaTime);
			}
			break;
		}
	}
}

/** The keys of the replay. False if there is none and the match has the keys. */
bool AFM27LivePlayerController::SteerReplay()
{
	AFM27LiveBridgeActor* Bridge = GetWorld() ? FindBridge(GetWorld()) : nullptr;
	if (!Bridge)
	{
		return false;
	}
	const bool bWasOn = Bridge->IsReplayOn();
	if (WasInputKeyJustPressed(EKeys::I))
	{
		Bridge->ReplayAction(EFM27ReplayAction::Toggle);
		return true;
	}
	if (!bWasOn)
	{
		return false;
	}
	static const TPair<FKey, EFM27ReplayAction> Taps[] = { { EKeys::SpaceBar, EFM27ReplayAction::PlayPause }, { EKeys::C, EFM27ReplayAction::NextCamera }, { EKeys::Comma, EFM27ReplayAction::PreviousTarget },
		{ EKeys::Period, EFM27ReplayAction::NextTarget }, { EKeys::H, EFM27ReplayAction::HideBar }, { EKeys::F, EFM27ReplayAction::Photo },
		{ EKeys::Enter, EFM27ReplayAction::SavePicture }, { EKeys::BackSpace, EFM27ReplayAction::ResetPhoto } };
	static const TPair<FKey, EFM27ReplayAction> ReplayTaps[] = { { EKeys::Down, EFM27ReplayAction::Slower }, { EKeys::Up, EFM27ReplayAction::Faster } };
	static const TPair<FKey, EFM27ReplayAction> PhotoTaps[] = { { EKeys::Left, EFM27ReplayAction::PreviousSetting }, { EKeys::Right, EFM27ReplayAction::NextSetting } };
	const bool bPhoto = Bridge->IsPhotoOn();
	for (const TPair<FKey, EFM27ReplayAction>& Tap : Taps)
	{
		if (WasInputKeyJustPressed(Tap.Key))
		{
			Bridge->ReplayAction(Tap.Value);
		}
	}
	for (const TPair<FKey, EFM27ReplayAction>& Tap : bPhoto ? PhotoTaps : ReplayTaps)
	{
		if (WasInputKeyJustPressed(Tap.Key))
		{
			Bridge->ReplayAction(Tap.Value);
		}
	}
	const auto Axis = [this](const FKey& Plus, const FKey& Minus) { return (IsInputKeyDown(Plus) ? 1.0f : 0.0f) - (IsInputKeyDown(Minus) ? 1.0f : 0.0f); };
	const auto Turned = [this](const FKey& Plus, const FKey& Minus) { return (WasInputKeyJustPressed(Plus) ? 1.0f : 0.0f) - (WasInputKeyJustPressed(Minus) ? 1.0f : 0.0f); };
	float MouseDx = 0.0f;
	float MouseDy = 0.0f;
	if (IsInputKeyDown(EKeys::RightMouseButton))
	{
		GetInputMouseDelta(MouseDx, MouseDy);
	}
	Bridge->SteerReplay(FVector(Axis(EKeys::W, EKeys::S), Axis(EKeys::D, EKeys::A), Axis(EKeys::E, EKeys::Q)), FVector2D(MouseDx, MouseDy) * 2.2,
		Turned(EKeys::MouseScrollUp, EKeys::MouseScrollDown) + Turned(EKeys::Equals, EKeys::Hyphen), bPhoto ? 0.0f : Axis(EKeys::Right, EKeys::Left), bPhoto ? Axis(EKeys::Up, EKeys::Down) : 0.0f,
		IsInputKeyDown(EKeys::LeftShift) || IsInputKeyDown(EKeys::RightShift));
	return true;
}
