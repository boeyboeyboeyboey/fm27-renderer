#pragma once

#include "CoreMinimal.h"

class FglTFRuntimeParser;
class USkeletalMesh;
struct FglTFRuntimeMeshLOD;

namespace FM27HairStrands
{
	/** Material slot name endings of the two strand sections. */
	inline const TCHAR* FuzzSlotName = TEXT("HairFuzz");
	inline const TCHAR* StraySlotName = TEXT("HairStray");

	/**
	 * Adds single hairs to a face pack head: short fuzz where hair is painted on the scalp, and loose strands that leave the
	 * outer hair cards. Safe on a worker thread. Does nothing when the head has no painted hair and no hair cards.
	 *
	 * Vertex layout: position = centre line, normal = strand direction, UV0 = colour texel, UV1.x = signed width (-1..1),
	 * UV1.y = random number of the strand. The material turns the width towards the camera.
	 */
	void AddTo(FglTFRuntimeMeshLOD& LOD, FglTFRuntimeParser& Parser, int32 Seed);

	/** Stops the strand sections from casting shadows: one-pixel shadows turned the hair below them black. Call before the mesh is shown. */
	void DisableShadows(USkeletalMesh* Mesh);
}
