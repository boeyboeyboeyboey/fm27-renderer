#pragma once

#include "CoreMinimal.h"

/** One person's short looks away from the ball, and over his shoulder at it. AFM27LiveBridgeActor::UpdateHeadGlance plans them,
 *  FFM27Retargeter::ApplyMotionPolish turns the neck. */
struct FFM27HeadGlance
{
	float   Wait = -1.0f;			// drawn waiting time that is left, runs down faster when there is more to look for. Below 0: not drawn yet
	float   TimeSec = 0.0f;			// since this look began
	float   TurnSec = 0.0f;			// how long the head takes there, and back
	float   HoldSec = 0.0f;			// how long it stays. 0 = nobody is being looked at
	int32   Person = INDEX_NONE;	// who is looked at
	bool    bBall = false;			// or the ball
	float   Side = 1.0f;			// over which shoulder, 1 = positive angle
	FVector Direction = FVector::ZeroVector;	// or free space this way
	uint32  Random = 0;

	/** 0 to 1 */
	float Draw()
	{
		Random = Random * 1664525u + 1013904223u;
		return static_cast<float>(Random >> 8) / 16777216.0f;
	}
};
