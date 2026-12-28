#pragma once

#include "CoreMinimal.h"

/** Who and what takes soft light from the pitch, for one picture (FM27PlayerShade.usf). Without things nothing is drawn. */
struct FFM27PlayerShade
{
	/** A limb: a round bar between two places, in cm. Both ends the same for a ball. */
	struct FBar
	{
		FVector From = FVector::ZeroVector, To = FVector::ZeroVector;
		float Radius = 1.0f;
		/** How much of it no other bar hides, on average */
		float Alone = 1.0f;
	};
	struct FThing
	{
		FVector2D Middle = FVector2D::ZeroVector;
		int32 First = 0, Bars = 0;		// 15 bars at most
		/** cm on the pitch from the middle, beyond it hardly any light is missing */
		float Reach = 100.0f;
	};
	TArray<FThing> Things;
	TArray<FBar> Bars;
	/** Light without shadows that stands for bright clouds, in lux, and where it comes from */
	FLinearColor CloudLux = FLinearColor::Black;
	FVector3f ToCloud = FVector3f::UpVector;
	/** 1 = as calculated */
	float Strength = 1.0f;
};

/** From the game thread, every frame. */
FM27LIVERENDER_API void FM27SetPlayerShade(FFM27PlayerShade&& What);
