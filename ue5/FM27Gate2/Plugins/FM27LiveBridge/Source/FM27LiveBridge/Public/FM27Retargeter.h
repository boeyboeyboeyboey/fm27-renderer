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

struct FFM27MotionPolishConfig
{
	bool  bEnableTemporalSmoothing = true;
	bool  bEnableFootLockingIK = true;
	// pre-R3 foot-lock behaviour (reach clamp, release, Z blend) for A/B tests only
	bool  bLegacyFootLockForTest = false;
	bool  bEnableInertialTorsoLean = true;
	bool  bEnableHeadBallTracking = true;
	float MaxFootLockDriftCm = 28.0f;
	float MaxPelvisDropCm = 8.0f;
	float MaxLeanPitchDeg = 6.0f;
	float MaxLeanRollDeg = 7.0f;
	float MaxHeadLookYawDeg = 22.0f;
	float MaxHeadLookPitchUpDeg = 18.0f;
	float MaxHeadLookPitchDownDeg = 12.0f;
	float MaxHeadLookDistCm = 3800.0f;
	// A short look somewhere else (UpdateHeadGlance): 1 = the head points there, 0 = no look
	float   GlanceWeight = 0.0f;
	FVector GlancePointCm = FVector::ZeroVector;
	float   GlanceSide = 1.0f;				// the shoulder it goes over, kept when the point passes behind the back
	float   MaxGlanceYawDeg = 65.0f;		// against the chest
	FVector RootShiftCm = FVector::ZeroVector;	// he is drawn this far from where FM27 has him (UpdatePlayersApart). Not part of his speed, or he would lean into it
};

struct FFM27EntityPoseState
{
	bool  bHasPrevFrame = false;
	FQuat PrevCsRot[FM27_MANNY_BODY_BONE_COUNT];
	FQuat PrevLocalRot[FM27_MANNY_BODY_BONE_COUNT];
	FQuat PrevRootRot = FQuat::Identity;

	// Phase 4A: temporal smoothing, inertial lean, foot-locking IK, and head ball-tracking state
	bool    bHasFilteredPose = false;
	FVector FilteredRootPosCm = FVector::ZeroVector;
	FQuat   FilteredRootRot = FQuat::Identity;
	FVector FilteredPelvisPos = FVector::ZeroVector;
	FQuat   FilteredLocalRot[FM27_MANNY_BODY_BONE_COUNT];

	FVector PrevRawRootPosCm = FVector::ZeroVector;
	FVector SmoothedVelCmPerSec = FVector::ZeroVector;
	FVector SmoothedAccelCmPerSec2 = FVector::ZeroVector;

	bool    bFootLocked[2] = { false, false };
	FVector LockedFootWorldCm[2] = { FVector::ZeroVector, FVector::ZeroVector };
	FVector PrevRawFootWorldCm[2] = { FVector::ZeroVector, FVector::ZeroVector };
	FVector PrevFinalFootWorldCm[2] = { FVector::ZeroVector, FVector::ZeroVector };
	bool    bHasPrevFootWorld[2] = { false, false };
	float   FootLockBlend[2] = { 0.0f, 0.0f };
	float   FootLockCooldownSec[2] = { 0.0f, 0.0f };
	float   FilteredPelvisDropCm = 0.0f;
	// Offset (anchor - raw foot, world cm) captured when a foot lock releases; it decays with the release blend
	FVector ReleaseOffsetCm[2] = { FVector::ZeroVector, FVector::ZeroVector };
	// Slower blend (tau 0.08 s rise) for pulling a newly locked foot's Z down to the ground; avoids a pelvis dip at lock onset
	float   LockZBlend[2] = { 0.0f, 0.0f };

	float   FilteredLookYawRad = 0.0f;
	float   FilteredLookPitchRad = 0.0f;

	// Per-frame telemetry for QA verification
	float   LastFootRawSoleZCm[2] = { 0.0f, 0.0f };
	float   LastFootFinalSoleZCm[2] = { 0.0f, 0.0f };
	float   LastFootSlipRawCm[2] = { 0.0f, 0.0f };
	float   LastFootSlipFinalCm[2] = { 0.0f, 0.0f };
	bool    bLastFootInStance[2] = { false, false };
	float   LastLeanPitchDeg = 0.0f;
	float   LastLeanRollDeg = 0.0f;
	float   LastHeadLookYawDeg = 0.0f;
	float   LastHeadLookPitchDeg = 0.0f;
	float   LastHeadYawDeg = 0.0f;		// the finished head against the chest
	float   GlanceYawRad = 0.0f;			// what a look adds now
	float   GlancePitchRad = 0.0f;
	bool    bWasTeleportReset = false;

	// R3 motion telemetry, refreshed every non-duplicate frame (the bridge actor accumulates it).
	// Knee flex = angle between thigh (hip->knee) and calf (knee->ankle) in component space.
	bool    bLastKneeOnsetValid[2] = { false, false };
	float   LastKneeOnsetChangeDeg[2] = { 0.0f, 0.0f };
	int32   ReleaseGapFramesLeft[2] = { 0, 0 };
	bool    bLastReleaseGapValid[2] = { false, false };
	float   LastReleaseGapCm[2] = { 0.0f, 0.0f };
	bool    bLastReleaseStepValid[2] = { false, false };
	float   LastReleaseStepExcessCm[2] = { 0.0f, 0.0f };

	void Reset()
	{
		bHasPrevFrame = false;
		PrevRootRot = FQuat::Identity;
		bHasFilteredPose = false;
		FilteredRootPosCm = FVector::ZeroVector;
		FilteredRootRot = FQuat::Identity;
		FilteredPelvisPos = FVector::ZeroVector;
		PrevRawRootPosCm = FVector::ZeroVector;
		SmoothedVelCmPerSec = FVector::ZeroVector;
		SmoothedAccelCmPerSec2 = FVector::ZeroVector;
		FilteredPelvisDropCm = 0.0f;
		FilteredLookYawRad = 0.0f;
		FilteredLookPitchRad = 0.0f;
		LastLeanPitchDeg = 0.0f;
		LastLeanRollDeg = 0.0f;
		LastHeadLookYawDeg = 0.0f;
		LastHeadLookPitchDeg = 0.0f;
		LastHeadYawDeg = 0.0f;
		GlanceYawRad = 0.0f;
		GlancePitchRad = 0.0f;
		bWasTeleportReset = false;
		for (int32 f = 0; f < 2; ++f)
		{
			bFootLocked[f] = false;
			LockedFootWorldCm[f] = FVector::ZeroVector;
			PrevRawFootWorldCm[f] = FVector::ZeroVector;
			PrevFinalFootWorldCm[f] = FVector::ZeroVector;
			bHasPrevFootWorld[f] = false;
			FootLockBlend[f] = 0.0f;
			FootLockCooldownSec[f] = 0.0f;
			ReleaseOffsetCm[f] = FVector::ZeroVector;
			LockZBlend[f] = 0.0f;
			bLastKneeOnsetValid[f] = false;
			LastKneeOnsetChangeDeg[f] = 0.0f;
			ReleaseGapFramesLeft[f] = 0;
			bLastReleaseGapValid[f] = false;
			LastReleaseGapCm[f] = 0.0f;
			bLastReleaseStepValid[f] = false;
			LastReleaseStepExcessCm[f] = 0.0f;
			LastFootRawSoleZCm[f] = 0.0f;
			LastFootFinalSoleZCm[f] = 0.0f;
			LastFootSlipRawCm[f] = 0.0f;
			LastFootSlipFinalCm[f] = 0.0f;
			bLastFootInStance[f] = false;
		}
		for (int32 i = 0; i < FM27_MANNY_BODY_BONE_COUNT; ++i)
		{
			PrevCsRot[i] = FQuat::Identity;
			PrevLocalRot[i] = FQuat::Identity;
			FilteredLocalRot[i] = FQuat::Identity;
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
	double GetMannyRestFootZCm() const { return MannyRestFootZCm; }
	double GetMannyRestBallZCm() const { return MannyRestBallZCm; }
	FVector GetHeadForwardLocal() const { return HeadForwardLocal; }
	double GetMannyEstimatedHeightM() const { return MannyEstHeightM; }
	FQuat  GetBindOffset(int32 OutIndex) const { return (OutIndex >= 0 && OutIndex < FM27_MANNY_BODY_BONE_COUNT) ? BindOffsets[OutIndex] : FQuat::Identity; }

	static FVector UnityPosToUE5Cm(const float PosU[3]);
	static FQuat   UnityQuatToUE5(const float QuatU[4]);
	static void    UE5CmToUnityPos(const FVector& PosCm, float OutPosU[3]);
	static void    UE5QuatToUnity(const FQuat& QuatUe, float OutQuatU[4]);

	void ConvertEntityFrame(
		const FFM27EntityFrame& InFrame,
		float HeightScale,
		float HeightMetres,
		FFM27EntityPoseState& InOutState,
		FVector& OutRootPosCm,
		FQuat& OutRootRot,
		float& OutUeScale,
		FTransform OutLocalTransforms[FM27_MANNY_BODY_BONE_COUNT]) const;

	void ApplyMotionPolish(
		const FFM27MotionPolishConfig& Config,
		float DeltaTime,
		bool bForceTeleportSnap,
		bool bBallValid,
		const FVector& BallWorldPosCm,
		float UeScale,
		FFM27EntityPoseState& InOutState,
		FVector& InOutRootPosCm,
		FQuat& InOutRootRot,
		FTransform InOutLocalTransforms[FM27_MANNY_BODY_BONE_COUNT]) const;

	static const FFM27MappedBoneDesc MappedBones[FM27_MANNY_BODY_BONE_COUNT];

private:
	bool    bInitialized = false;
	int32   MannyBoneIndices[FM27_MANNY_BODY_BONE_COUNT]{};
	FVector MannyNativeLocalPos[FM27_MANNY_BODY_BONE_COUNT]{};
	FQuat   BindOffsets[FM27_MANNY_BODY_BONE_COUNT]{};
	// Bone-space unit directions (Manny rest) of spine_05 -> neck_01, neck_01 -> neck_02 and neck_02 -> head,
	// for the neck lean limit in ConvertEntityFrame.
	FVector ChestNeckDirLocal[3]{};
	FVector ChestForwardLocal = FVector(0.0, 1.0, 0.0);
	FVector HeadForwardLocal = FVector(0.0, 1.0, 0.0);
	double  MannyPelvisZCm = 95.89678;
	double  MannyRestFootZCm = 11.2;
	double  MannyRestBallZCm = 2.6;
	double  MannyEstHeightM = 1.77575;
};
