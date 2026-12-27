#pragma once

#include "CoreMinimal.h"

class UStaticMeshComponent;
class UglTFRuntimeAsset;

// The pictures of a ground: kept on the graphics card only, and packed there where a ground has very many of them (switch r.FM27.GroundMemory).
// Lives as long as one ground is loaded, on the game thread.
class FFM27StadiumPictures
{
public:
	explicit FFM27StadiumPictures(UglTFRuntimeAsset& Asset);
	~FFM27StadiumPictures();
	FFM27StadiumPictures(const FFM27StadiumPictures&) = delete;
	FFM27StadiumPictures& operator=(const FFM27StadiumPictures&) = delete;

	/** The loader has to ask for the smaller copies too (bLoadMipMaps), or it never gets to the pictures prepared here. */
	bool Prepares() const { return bPrepares; }

	/** After each piece of the ground: lets go of the copies of its pictures in main memory. */
	void Release(const UStaticMeshComponent& Smc);

	/** After the last piece: frees what the file reader still holds, at the end of this frame. */
	void Finish(const FString& Label);

private:
	int32 Mode = 0;
	bool bPrepares = false;
	double Started = 0.0;
	int64 ReleasedBytes = 0;
	int64 QueuedBytes = 0;
};
