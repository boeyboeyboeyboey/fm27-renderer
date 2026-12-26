#pragma once

#include "CoreMinimal.h"
#include "GameFramework/GameModeBase.h"
#include "GameFramework/HUD.h"
#include "GameFramework/PlayerController.h"
#include "FM27LiveGameMode.generated.h"

UCLASS()
class FM27LIVEBRIDGE_API AFM27LiveHUD : public AHUD
{
	GENERATED_BODY()

public:
	virtual void DrawHUD() override;
};

UCLASS()
class FM27LIVEBRIDGE_API AFM27LivePlayerController : public APlayerController
{
	GENERATED_BODY()

public:
	virtual void PlayerTick(float DeltaTime) override;

private:
	bool SteerReplay();
};

UCLASS()
class FM27LIVEBRIDGE_API AFM27LiveGameMode : public AGameModeBase
{
	GENERATED_BODY()

public:
	AFM27LiveGameMode();
};
