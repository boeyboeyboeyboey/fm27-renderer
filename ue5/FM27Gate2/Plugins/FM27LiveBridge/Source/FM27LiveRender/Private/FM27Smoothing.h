#pragma once

#include "CoreMinimal.h"
#include "SceneViewExtension.h"

/** Puts our own edge smoothing (FM27Smoothing.usf) in the place of the engine's, for game views at 100% resolution. */
class FFM27SmoothingExtension : public FSceneViewExtensionBase
{
public:
	FFM27SmoothingExtension(const FAutoRegister& AutoRegister) : FSceneViewExtensionBase(AutoRegister) {}

	virtual void SetupViewFamily(FSceneViewFamily& InViewFamily) override {}
	virtual void SetupView(FSceneViewFamily& InViewFamily, FSceneView& InView) override {}
	virtual void SetupViewPoint(APlayerController* Player, FMinimalViewInfo& InViewInfo) override;
	virtual void BeginRenderViewFamily(FSceneViewFamily& InViewFamily) override;
};
