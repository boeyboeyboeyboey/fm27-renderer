#include "FM27PoseableMeshComponent.h"
#include "Engine/SkinnedAsset.h"
#include "ReferenceSkeleton.h"
#include "SkeletalRenderPublic.h"

namespace
{
	// Distance from a bone to the farthest skin or cloth around it, in mesh units (cm before the player's scale). The
	// top of the head is the farthest, about 20 cm. Hair and face-pack heads have bounds of their own.
	constexpr double PoseBoundsPaddingCm = 25.0;
}

FBoxSphereBounds UFM27PoseableMeshComponent::CalcBounds(const FTransform& LocalToWorld) const
{
	const USkinnedAsset* Skinned = GetSkinnedAsset();
	const TArray<FTransform>& PoseTransforms = GetComponentSpaceTransforms();
	if (!Skinned || !bHasValidBoneTransform || PoseTransforms.Num() == 0 || PoseTransforms.Num() != Skinned->GetRefSkeleton().GetNum())
	{
		return Super::CalcBounds(LocalToWorld);
	}
	FBox PoseBox(ForceInit);
	for (const FTransform& BoneTransform : PoseTransforms)
	{
		PoseBox += BoneTransform.GetTranslation();
	}
	FBoxSphereBounds PoseBounds(PoseBox.ExpandBy(PoseBoundsPaddingCm));
	// The engine ray traces a player only while this sphere looks bigger than 1 degree, so a loose one costs frame time.
	double MaxBoneDistSq = 0.0;
	for (const FTransform& BoneTransform : PoseTransforms)
	{
		MaxBoneDistSq = FMath::Max(MaxBoneDistSq, FVector::DistSquared(BoneTransform.GetTranslation(), PoseBounds.Origin));
	}
	PoseBounds.SphereRadius = FMath::Min(PoseBounds.SphereRadius, FMath::Sqrt(MaxBoneDistSq) + PoseBoundsPaddingCm);
	PoseBounds.BoxExtent *= BoundsScale;
	PoseBounds.SphereRadius *= BoundsScale;
	return PoseBounds.TransformBy(LocalToWorld);
}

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

void UFM27PoseableMeshComponent::RefreshBoneTransforms(FActorComponentTickFunction* TickFunction)
{
	const bool bAgain = PoseFrame == GFrameCounter;
	if (!bAgain)
	{
		PoseFrame = GFrameCounter;
		LastPicturePose = GetComponentSpaceTransforms();
		if (!bHasValidBoneTransform)
		{
			LastPicturePose.Reset();
		}
	}
	Super::RefreshBoneTransforms(TickFunction);
	// The engine takes the pose before this one for that of the last picture. With several poses for one picture, limbs were blurred
	// towards a pose nobody saw: towards the match during a replay, and towards the next match frame in the match itself.
	TArray<FTransform>& Before = GetEditableComponentSpaceTransforms();
	if (bAgain && LastPicturePose.Num() == Before.Num())
	{
		FMemory::Memcpy(Before.GetData(), LastPicturePose.GetData(), Before.Num() * sizeof(FTransform));
	}
	if (!bRenderPosePaused)
	{
		RefreshFollowerComponents();
	}
}

void UFM27PoseableMeshComponent::SetRenderPosePaused(bool bPaused)
{
	if (bRenderPosePaused != bPaused)
	{
		bRenderPosePaused = bPaused;
		if (!bPaused)
		{
			MarkRenderDynamicDataDirty();
			RefreshFollowerComponents();	// they were not told about the poses in between
		}
	}
}

void UFM27PoseableMeshComponent::SendRenderDynamicData_Concurrent()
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
