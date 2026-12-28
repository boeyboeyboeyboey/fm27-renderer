#pragma once

#include "CoreMinimal.h"

// The kit of the referee and his assistants, FM27LiveBridgeActor_Officials.cpp
namespace FM27Officials
{
	constexpr int32 NumColours = 4;
	/** How much of a shirt with this colour could be taken for each of our four, 0 to 1 */
	void AddNear(const FLinearColor& Cloth, float* Sum);
	/** The same for front and back of a kit texture */
	void MeasureKit(const FColor* Pixels, int32 Width, int32 Height, float* OutNear);
	/** What face and hair are picked by. FM27 gives assistants the number -1, so without this both would be the same man, in every match. */
	inline int32 LooksId(int32 UniqueId, int32 Slot, int32 RefereeId)
	{
		return UniqueId > 0 ? UniqueId : 7919 * (Slot + 1) + RefereeId;
	}
}

/** A kit texture with all its smaller copies, four bytes per pixel. FM27LiveBridgeActor_Players.cpp */
UTexture2D* FM27MakeKitTexture(const TArray<uint8>& RawBGRA, int32 Width, int32 Height);
