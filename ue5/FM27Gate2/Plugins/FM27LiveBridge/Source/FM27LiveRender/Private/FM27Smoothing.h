#pragma once

#include "CoreMinimal.h"
#include "RenderGraphFwd.h"
#include "SceneViewExtension.h"

/** The part of the picture a box can lie in, in pixels from its corner. Everything if the box reaches behind the camera. */
FIntRect FM27PartOfPicture(const FBox& Box, const FMatrix& WorldToClip, const FIntPoint& Size);

/** The soft shade of players on the pitch, in FM27PlayerShade.cpp. Without a colour nothing is drawn. Gives back how the light of each pixel has changed since the last picture, or nothing. */
FRDGTextureRef FM27DrawPlayerShade(FRDGBuilder& GraphBuilder, const FSceneView& View, const FPostProcessingInputs& Inputs, FRDGTextureRef Color);

/** What the pass above gave back for the picture that is being drawn. Render thread, set anew before every use. */
extern FRDGTextureRef FM27ShadeChange;

/** Puts our own edge smoothing (FM27Smoothing.usf) in the place of the engine's, for game views at 100% resolution, and draws the soft shade of players and the lamps' contact shadows. */
class FFM27SmoothingExtension : public FSceneViewExtensionBase
{
public:
	FFM27SmoothingExtension(const FAutoRegister& AutoRegister) : FSceneViewExtensionBase(AutoRegister) {}

	virtual void SetupViewFamily(FSceneViewFamily& InViewFamily) override {}
	virtual void SetupView(FSceneViewFamily& InViewFamily, FSceneView& InView) override {}
	virtual void SetupViewPoint(APlayerController* Player, FMinimalViewInfo& InViewInfo) override;
	virtual void BeginRenderViewFamily(FSceneViewFamily& InViewFamily) override;
	/** The soft shade of players and the lamps' contact shadows, in FM27LampContact.cpp */
	virtual void PrePostProcessPass_RenderThread(FRDGBuilder& GraphBuilder, const FSceneView& View, const FPostProcessingInputs& Inputs) override;
};
