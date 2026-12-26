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
	/** The engine's own version forgets to tell the meshes that follow this one, such as a goalkeeper's gloves. */
	virtual void RefreshBoneTransforms(FActorComponentTickFunction* TickFunction = nullptr) override;

	/** Reset all BoneSpaceTransforms back to the skeletal mesh reference pose. */
	void ResetToReferencePose();

	/** Apply precomputed parent-local transforms to specific reference-skeleton bone indices. */
	void ApplyMappedLocalTransforms(const int32* MannyBoneIndices, const FTransform* LocalTransforms, int32 Count, bool bRefreshNow = true);

	/**
	 * Box around the posed bones. The player bodies have no physics asset, so the engine would use the mesh's upright
	 * standing box and stop drawing a leaning or lying player once that box is off screen.
	 */
	virtual FBoxSphereBounds CalcBounds(const FTransform& LocalToWorld) const override;

	/** While paused, new poses stay on the CPU and the renderer keeps the last one. Switching it off sends the current pose. */
	void SetRenderPosePaused(bool bPaused);

protected:
	virtual void SendRenderDynamicData_Concurrent() override;

private:
	bool bRenderPosePaused = false;
	int32 NumHeldPoses = 0;
	TArray<FTransform> LastPicturePose;	// how the bones were in the last picture
	uint64 PoseFrame = 0;
};
