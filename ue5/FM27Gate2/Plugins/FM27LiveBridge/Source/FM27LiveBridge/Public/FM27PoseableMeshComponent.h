#pragma once

#include "CoreMinimal.h"
#include "Components/PoseableMeshComponent.h"
#include "FM27PoseableMeshComponent.generated.h"

/**
 * Lightweight PoseableMeshComponent subclass that writes all mapped bone transforms directly into
 * BoneSpaceTransforms and triggers a single synchronous RefreshBoneTransforms() per frame.
 */
UCLASS(ClassGroup = (FM27), meta = (BlueprintSpawnableComponent))
class FM27LIVEBRIDGE_API UFM27PoseableMeshComponent : public UPoseableMeshComponent
{
	GENERATED_BODY()

public:
	/** Reset all BoneSpaceTransforms back to the skeletal mesh reference pose. */
	void ResetToReferencePose();

	/** Apply precomputed parent-local transforms to specific reference-skeleton bone indices. */
	void ApplyMappedLocalTransforms(const int32* MannyBoneIndices, const FTransform* LocalTransforms, int32 Count, bool bRefreshNow = true);
};
