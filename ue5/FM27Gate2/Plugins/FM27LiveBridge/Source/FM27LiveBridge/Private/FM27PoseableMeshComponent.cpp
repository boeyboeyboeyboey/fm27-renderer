#include "FM27PoseableMeshComponent.h"
#include "Engine/SkinnedAsset.h"
#include "ReferenceSkeleton.h"

void UFM27PoseableMeshComponent::ResetToReferencePose()
{
	USkinnedAsset* Skinned = GetSkinnedAsset();
	if (!Skinned)
	{
		return;
	}
	const FReferenceSkeleton& RefSkel = Skinned->GetRefSkeleton();
	if (BoneSpaceTransforms.Num() != RefSkel.GetNum() || GetNumComponentSpaceTransforms() != RefSkel.GetNum())
	{
		AllocateTransformData();
	}
	if (BoneSpaceTransforms.Num() == RefSkel.GetNum())
	{
		BoneSpaceTransforms = RefSkel.GetRefBonePose();
		RefreshBoneTransforms(nullptr);
	}
}

void UFM27PoseableMeshComponent::ApplyMappedLocalTransforms(
	const int32* MannyBoneIndices,
	const FTransform* LocalTransforms,
	int32 Count,
	bool bRefreshNow)
{
	USkinnedAsset* Skinned = GetSkinnedAsset();
	if (!Skinned || !MannyBoneIndices || !LocalTransforms || Count <= 0)
	{
		return;
	}

	const int32 RefBoneCount = Skinned->GetRefSkeleton().GetNum();
	if (BoneSpaceTransforms.Num() != RefBoneCount || GetNumComponentSpaceTransforms() != RefBoneCount)
	{
		AllocateTransformData();
	}

	const int32 DestCount = BoneSpaceTransforms.Num();
	if (DestCount <= 0)
	{
		return;
	}

	FTransform* DestPtr = BoneSpaceTransforms.GetData();
	for (int32 i = 0; i < Count; ++i)
	{
		const int32 BoneIdx = MannyBoneIndices[i];
		if (BoneIdx >= 0 && BoneIdx < DestCount)
		{
			DestPtr[BoneIdx] = LocalTransforms[i];
		}
	}

	if (bRefreshNow)
	{
		RefreshBoneTransforms(nullptr);
	}
	else
	{
		MarkRefreshTransformDirty();
	}
}
