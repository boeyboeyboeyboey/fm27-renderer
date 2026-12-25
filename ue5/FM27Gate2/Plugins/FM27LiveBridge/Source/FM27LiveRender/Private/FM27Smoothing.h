#pragma once

#include "CoreMinimal.h"
#include "SceneViewExtension.h"

/** Puts our own edge smoothing (FM27Smoothing.usf) in the place of the engine's, for game views at 100% resolution, and draws the lamps' contact shadows. */
class FFM27SmoothingExtension : public FSceneViewExtensionBase
{
public:
	FFM27SmoothingExtension(const FAutoRegister& AutoRegister) : FSceneViewExtensionBase(AutoRegister) {}

	virtual void SetupViewFamily(FSceneViewFamily& InViewFamily) override {}
	virtual void SetupView(FSceneViewFamily& InViewFamily, FSceneView& InView) override {}
	virtual void SetupViewPoint(APlayerController* Player, FMinimalViewInfo& InViewInfo) override;
	virtual void BeginRenderViewFamily(FSceneViewFamily& InViewFamily) override;
	/** The lamps' contact shadows, in FM27LampContact.cpp */
	virtual void PrePostProcessPass_RenderThread(FRDGBuilder& GraphBuilder, const FSceneView& View, const FPostProcessingInputs& Inputs) override;
};
