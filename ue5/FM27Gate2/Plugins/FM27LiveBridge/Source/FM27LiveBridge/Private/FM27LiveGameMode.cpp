#include "FM27LiveGameMode.h"
#include "FM27LiveBridgeActor.h"

#include "Engine/Engine.h"
#include "EngineUtils.h"
#include "InputCoreTypes.h"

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

	AFM27LiveBridgeActor* Bridge = nullptr;
	for (TActorIterator<AFM27LiveBridgeActor> It(World); It; ++It)
	{
		Bridge = *It;
		break;
	}

	if (!Bridge || !Bridge->ShouldDrawHud())
	{
		return;
	}

	const FString StatusText = Bridge->GetHudStatusLine();
	DrawRect(FLinearColor(0.02f, 0.03f, 0.05f, 0.72f), 16.0f, 16.0f, 780.0f, 28.0f);
	DrawText(StatusText, FLinearColor(0.95f, 0.97f, 1.0f, 1.0f), 24.0f, 21.0f, GEngine ? GEngine->GetSmallFont() : nullptr, 1.1f);
}

void AFM27LivePlayerController::PlayerTick(float DeltaTime)
{
	Super::PlayerTick(DeltaTime);

	const bool bToggleCam = WasInputKeyJustPressed(EKeys::C);
	const bool bToggleOfficials = WasInputKeyJustPressed(EKeys::O);
	const bool bToggleHud = WasInputKeyJustPressed(EKeys::H);
	if (!bToggleCam && !bToggleOfficials && !bToggleHud)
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
			break;
		}
	}
}
