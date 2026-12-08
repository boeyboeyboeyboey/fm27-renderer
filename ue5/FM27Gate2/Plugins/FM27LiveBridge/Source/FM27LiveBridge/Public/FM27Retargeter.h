#pragma once

#include "CoreMinimal.h"
#include "FM27LiveBridgeSchema.h"

class USkeletalMesh;

inline constexpr int32 FM27_MANNY_BODY_BONE_COUNT = 36;

struct FFM27MappedBoneDesc
{
	const TCHAR* MannyName;
	int32        ParentOutIndex; // -1 for root
	int32        LiveSlotIndex;  // 0..34 inside FFM27EntityFrame, or -1 for synthetic spine_04
};

struct FFM27EntityPoseState
{
	bool  bHasPrevFrame = false;
	FQuat PrevCsRot[FM27_MANNY_BODY_BONE_COUNT];
	FQuat PrevLocalRot[FM27_MANNY_BODY_BONE_COUNT];
	FQuat PrevRootRot = FQuat::Identity;

	void Reset()
	{
		bHasPrevFrame = false;
		PrevRootRot = FQuat::Identity;
		for (int32 i = 0; i < FM27_MANNY_BODY_BONE_COUNT; ++i)
		{
			PrevCsRot[i] = FQuat::Identity;
			PrevLocalRot[i] = FQuat::Identity;
		}
	}
};

/**
 * Exact C++ port of Stage 2A/2B Unity->UE5 coordinate transform and SKM_Manny_Simple
 * A-pose bind-offset calibration (src/fm27_to_ue5/{bone_map.py, converter.py} & prepare_ue5_bake.py).
 */
class FM27LIVEBRIDGE_API FFM27Retargeter
{
public:
	bool InitializeFromSkeletalMesh(USkeletalMesh* MannyMesh);
	bool IsInitialized() const { return bInitialized; }

	const int32* GetMannyBoneIndices() const { return MannyBoneIndices; }
	double GetMannyPelvisZCm() const { return MannyPelvisZCm; }
	double GetMannyEstimatedHeightM() const { return MannyEstHeightM; }
	FQuat  GetBindOffset(int32 OutIndex) const { return (OutIndex >= 0 && OutIndex < FM27_MANNY_BODY_BONE_COUNT) ? BindOffsets[OutIndex] : FQuat::Identity; }

	static FVector UnityPosToUE5Cm(const float PosU[3]);
	static FQuat   UnityQuatToUE5(const float QuatU[4]);

	void ConvertEntityFrame(
		const FFM27EntityFrame& InFrame,
		float HeightScale,
		float HeightMetres,
		FFM27EntityPoseState& InOutState,
		FVector& OutRootPosCm,
		FQuat& OutRootRot,
		float& OutUeScale,
		FTransform OutLocalTransforms[FM27_MANNY_BODY_BONE_COUNT]) const;

	static const FFM27MappedBoneDesc MappedBones[FM27_MANNY_BODY_BONE_COUNT];

private:
	bool    bInitialized = false;
	int32   MannyBoneIndices[FM27_MANNY_BODY_BONE_COUNT]{};
	FVector MannyNativeLocalPos[FM27_MANNY_BODY_BONE_COUNT]{};
	FQuat   BindOffsets[FM27_MANNY_BODY_BONE_COUNT]{};
	// Bone-space unit directions (Manny rest) of spine_05 -> neck_01, neck_01 -> neck_02 and neck_02 -> head,
	// for the neck lean limit in ConvertEntityFrame.
	FVector ChestNeckDirLocal[3]{};
	double  MannyPelvisZCm = 95.89678;
	double  MannyEstHeightM = 1.77575;
};
