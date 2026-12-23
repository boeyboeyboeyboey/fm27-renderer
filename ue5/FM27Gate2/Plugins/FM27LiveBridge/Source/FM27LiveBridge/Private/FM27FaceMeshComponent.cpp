#include "FM27FaceMeshComponent.h"
#include "AnimationRuntime.h"
#include "Engine/SkinnedAsset.h"
#include "ReferenceSkeleton.h"
#include "SkeletalRenderPublic.h"

namespace
{
	// The lower neck follows the neck bones, so it can move a little away from the head bone.
	constexpr double NeckBendPaddingCm = 5.0;
}

FBoxSphereBounds UFM27FaceMeshComponent::CalcBounds(const FTransform& LocalToWorld) const
{
	static const FName HeadBoneName(TEXT("head"));
	const USkinnedMeshComponent* Body = LeaderPoseComponent.Get();
	const USkinnedAsset* Face = GetSkinnedAsset();
	const int32 BodyHeadIndex = Body ? Body->GetBoneIndex(HeadBoneName) : INDEX_NONE;
	const int32 FaceHeadIndex = Face ? Face->GetRefSkeleton().FindBoneIndex(HeadBoneName) : INDEX_NONE;
	if (FaceHeadIndex == INDEX_NONE || BodyHeadIndex == INDEX_NONE || !Body->GetComponentSpaceTransforms().IsValidIndex(BodyHeadIndex))
	{
		return Super::CalcBounds(LocalToWorld);
	}
	// Farthest corner of the standing box from the head bone, so the result holds for any turn of the head.
	const FBoxSphereBounds RestBounds = Face->GetBounds();
	const FVector RestHead = FAnimationRuntime::GetComponentSpaceTransformRefPose(Face->GetRefSkeleton(), FaceHeadIndex).GetTranslation();
	const FTransform& PosedHead = Body->GetComponentSpaceTransforms()[BodyHeadIndex];
	const double Reach = ((RestBounds.Origin - RestHead).GetAbs() + RestBounds.BoxExtent).Size() * PosedHead.GetMaximumAxisScale() + NeckBendPaddingCm;
	const double ScaledReach = Reach * BoundsScale;
	return FBoxSphereBounds(PosedHead.GetTranslation(), FVector(ScaledReach), ScaledReach).TransformBy(LocalToWorld);
}

void UFM27FaceMeshComponent::SetRenderPosePaused(bool bPaused)
{
	if (bRenderPosePaused != bPaused)
	{
		bRenderPosePaused = bPaused;
		if (!bPaused)
		{
			MarkRenderDynamicDataDirty();
		}
	}
}

void UFM27FaceMeshComponent::SendRenderDynamicData_Concurrent()
{
	// One pose in 256 still goes out: the engine queues a small entry per pose and only empties the queue when it sends one.
	if (bRenderPosePaused && MeshObject && MeshObject->bHasBeenUpdatedAtLeastOnce && ++NumHeldPoses < 256)
	{
		// Past the skinned mesh's own version on purpose: this only clears the dirty flag.
		UMeshComponent::SendRenderDynamicData_Concurrent();
		return;
	}
	NumHeldPoses = 0;
	Super::SendRenderDynamicData_Concurrent();
}
