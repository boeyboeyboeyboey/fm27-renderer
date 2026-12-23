#pragma once

#include "CoreMinimal.h"
#include "Components/SkeletalMeshComponent.h"
#include "FM27FaceMeshComponent.generated.h"

/**
 * Face-pack head that follows the player's body through the leader pose. Its bounds follow the posed head bone: the
 * engine would use the head's upright standing box, because the bodies have no physics asset, and stop drawing the
 * head and its shadow once the player leans out of that box.
 */
UCLASS(ClassGroup = (FM27))
class FM27LIVEBRIDGE_API UFM27FaceMeshComponent : public USkeletalMeshComponent
{
	GENERATED_BODY()

public:
	virtual FBoxSphereBounds CalcBounds(const FTransform& LocalToWorld) const override;

	/** Same as UFM27PoseableMeshComponent::SetRenderPosePaused. */
	void SetRenderPosePaused(bool bPaused);

protected:
	virtual void SendRenderDynamicData_Concurrent() override;

private:
	bool bRenderPosePaused = false;
	int32 NumHeldPoses = 0;
};
