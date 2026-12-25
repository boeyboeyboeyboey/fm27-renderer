#pragma once

#include "CoreMinimal.h"

/** What the lamps' contact shadows need for one picture (FM27LampContact.usf). Without lamps nothing is drawn. */
struct FFM27LampContact
{
	struct FLamp
	{
		FVector Place = FVector::ZeroVector;
		FVector3f Toward = FVector3f::ForwardVector;
		/** As the engine's lamp shader gets it: candela times 10,000, with the lamp's colour */
		FLinearColor Power = FLinearColor::Black;
		float CosInner = 1.0f, CosOuter = 0.0f, ReachCm = 1.0f;
	};
	TArray<FLamp> Lamps;
	/** What throws the shadows: players, officials, ball and goal posts */
	TArray<FBox> Around;
	/** How far a pixel looks towards a lamp, as a share of the picture's height */
	float RayLength = 0.12f;
	/** The lamps' scale for shine, the same for all */
	float Gloss = 1.0f;
};

/** From the game thread, every frame. */
FM27LIVERENDER_API void FM27SetLampContact(FFM27LampContact&& What);
