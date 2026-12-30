#include "FM27Retargeter.h"
#include "Engine/SkeletalMesh.h"
#include "ReferenceSkeleton.h"

#include <cmath>

const FFM27MappedBoneDesc FFM27Retargeter::MappedBones[FM27_MANNY_BODY_BONE_COUNT] = {
	// Core (25 direct FM27 bones + 1 synthetic spine_04 at index 5)
	{ TEXT("root"),       -1,  0 }, // 0  <- FM27 0  Character_Root
	{ TEXT("pelvis"),      0,  1 }, // 1  <- FM27 1  Character_Hips
	{ TEXT("spine_01"),    1,  2 }, // 2  <- FM27 2  Character_Spine
	{ TEXT("spine_02"),    2,  3 }, // 3  <- FM27 3  Character_Spine1
	{ TEXT("spine_03"),    3,  4 }, // 4  <- FM27 4  Character_Spine2
	{ TEXT("spine_04"),    4, -1 }, // 5  <- synthetic 50% between Spine2(slot 4) and Spine3(slot 5)
	{ TEXT("spine_05"),    5,  5 }, // 6  <- FM27 5  Character_Spine3
	{ TEXT("neck_01"),     6,  6 }, // 7  <- FM27 6  Character_Neck
	{ TEXT("neck_02"),     7,  7 }, // 8  <- FM27 7  Character_Neck1
	{ TEXT("head"),        8,  8 }, // 9  <- FM27 8  Character_Head
	{ TEXT("clavicle_l"),  6,  9 }, // 10 <- FM27 16 Character_LeftShoulder
	{ TEXT("upperarm_l"), 10, 10 }, // 11 <- FM27 17 Character_LeftArm
	{ TEXT("lowerarm_l"), 11, 11 }, // 12 <- FM27 18 Character_LeftForeArm
	{ TEXT("hand_l"),     12, 12 }, // 13 <- FM27 19 Character_LeftHand
	{ TEXT("clavicle_r"),  6, 13 }, // 14 <- FM27 45 Character_RightShoulder
	{ TEXT("upperarm_r"), 14, 14 }, // 15 <- FM27 46 Character_RightArm
	{ TEXT("lowerarm_r"), 15, 15 }, // 16 <- FM27 47 Character_RightForeArm
	{ TEXT("hand_r"),     16, 16 }, // 17 <- FM27 48 Character_RightHand
	{ TEXT("thigh_l"),     1, 17 }, // 18 <- FM27 74 Character_LeftUpLeg
	{ TEXT("calf_l"),     18, 18 }, // 19 <- FM27 75 Character_LeftLeg
	{ TEXT("foot_l"),     19, 19 }, // 20 <- FM27 76 Character_LeftFoot
	{ TEXT("ball_l"),     20, 20 }, // 21 <- FM27 77 Character_LeftToeBase
	{ TEXT("thigh_r"),     1, 21 }, // 22 <- FM27 80 Character_RightUpLeg
	{ TEXT("calf_r"),     22, 22 }, // 23 <- FM27 81 Character_RightLeg
	{ TEXT("foot_r"),     23, 23 }, // 24 <- FM27 82 Character_RightFoot
	{ TEXT("ball_r"),     24, 24 }, // 25 <- FM27 83 Character_RightToeBase
	// Twist bones (10)
	{ TEXT("upperarm_twist_01_l"), 11, 25 }, // 26 <- FM27 43
	{ TEXT("upperarm_twist_02_l"), 11, 26 }, // 27 <- FM27 44
	{ TEXT("lowerarm_twist_01_l"), 12, 27 }, // 28 <- FM27 41
	{ TEXT("lowerarm_twist_02_l"), 12, 28 }, // 29 <- FM27 42
	{ TEXT("upperarm_twist_01_r"), 15, 29 }, // 30 <- FM27 72
	{ TEXT("upperarm_twist_02_r"), 15, 30 }, // 31 <- FM27 73
	{ TEXT("lowerarm_twist_01_r"), 16, 31 }, // 32 <- FM27 70
	{ TEXT("lowerarm_twist_02_r"), 16, 32 }, // 33 <- FM27 71
	{ TEXT("thigh_twist_01_l"),    18, 33 }, // 34 <- FM27 79
	{ TEXT("thigh_twist_01_r"),    22, 34 }, // 35 <- FM27 85
};

namespace
{
	constexpr double FM27_NEUTRAL_HIPS_Z_CM = 87.0;
	inline const FQuat Q_UE5_YAW_POS90(0.0, 0.0, 0.7071067811865475244, 0.7071067811865475244);

	struct FMat3
	{
		double M[3][3];
	};

	FQuat UnityBasisToUE5Quat(const FMat3& Mu)
	{
		// P = [[0,0,1],[1,0,0],[0,1,0]] -> Mue = P * Mu * P^T
		constexpr int32 Perm[3] = { 2, 0, 1 };
		double Mue[3][3];
		for (int32 r = 0; r < 3; ++r)
		{
			for (int32 c = 0; c < 3; ++c)
			{
				Mue[r][c] = Mu.M[Perm[r]][Perm[c]];
			}
		}

		const double Tr = Mue[0][0] + Mue[1][1] + Mue[2][2];
		double x, y, z, w;
		if (Tr > 0.0)
		{
			const double s = FMath::Sqrt(Tr + 1.0) * 2.0;
			w = 0.25 * s;
			x = (Mue[2][1] - Mue[1][2]) / s;
			y = (Mue[0][2] - Mue[2][0]) / s;
			z = (Mue[1][0] - Mue[0][1]) / s;
		}
		else if (Mue[0][0] > Mue[1][1] && Mue[0][0] > Mue[2][2])
		{
			const double s = FMath::Sqrt(1.0 + Mue[0][0] - Mue[1][1] - Mue[2][2]) * 2.0;
			w = (Mue[2][1] - Mue[1][2]) / s;
			x = 0.25 * s;
			y = (Mue[0][1] + Mue[1][0]) / s;
			z = (Mue[0][2] + Mue[2][0]) / s;
		}
		else if (Mue[1][1] > Mue[2][2])
		{
			const double s = FMath::Sqrt(1.0 + Mue[1][1] - Mue[0][0] - Mue[2][2]) * 2.0;
			w = (Mue[0][2] - Mue[2][0]) / s;
			x = (Mue[0][1] + Mue[1][0]) / s;
			y = 0.25 * s;
			z = (Mue[1][2] + Mue[2][1]) / s;
		}
		else
		{
			const double s = FMath::Sqrt(1.0 + Mue[2][2] - Mue[0][0] - Mue[1][1]) * 2.0;
			w = (Mue[1][0] - Mue[0][1]) / s;
			x = (Mue[0][2] + Mue[2][0]) / s;
			y = (Mue[1][2] + Mue[2][1]) / s;
			z = 0.25 * s;
		}
		return FQuat(x, y, z, w).GetNormalized();
	}

	FQuat QuatFromTwoVecs(const FVector& VFrom, const FVector& VTo)
	{
		const FVector A = VFrom.GetSafeNormal();
		const FVector B = VTo.GetSafeNormal();
		const double D = FMath::Clamp(static_cast<double>(FVector::DotProduct(A, B)), -1.0, 1.0);
		if (D > 1.0 - 1e-8)
		{
			return FQuat::Identity;
		}
		if (D < -1.0 + 1e-8)
		{
			const FVector Ortho = (FMath::Abs(A.Z) < 0.9) ? FVector(0.0, 0.0, 1.0) : FVector(1.0, 0.0, 0.0);
			const FVector Axis = FVector::CrossProduct(A, Ortho).GetSafeNormal();
			return FQuat(Axis.X, Axis.Y, Axis.Z, 0.0).GetNormalized();
		}
		const FVector C = FVector::CrossProduct(A, B);
		return FQuat(C.X, C.Y, C.Z, 1.0 + D).GetNormalized();
	}

	inline FQuat HemisphereMatch(const FQuat& Q, const FQuat& Ref)
	{
		return ((Q | Ref) < 0.0) ? FQuat(-Q.X, -Q.Y, -Q.Z, -Q.W) : Q;
	}
}

FVector FFM27Retargeter::UnityPosToUE5Cm(const float PosU[3])
{
	return FVector(
		static_cast<double>(PosU[2]) * 100.0,
		static_cast<double>(PosU[0]) * 100.0,
		static_cast<double>(PosU[1]) * 100.0);
}

FQuat FFM27Retargeter::UnityQuatToUE5(const float QuatU[4])
{
	return FQuat(
		static_cast<double>(QuatU[2]),
		static_cast<double>(QuatU[0]),
		static_cast<double>(QuatU[1]),
		static_cast<double>(QuatU[3])).GetNormalized();
}

void FFM27Retargeter::UE5CmToUnityPos(const FVector& PosCm, float OutPosU[3])
{
	OutPosU[0] = static_cast<float>(PosCm.Y * 0.01);
	OutPosU[1] = static_cast<float>(PosCm.Z * 0.01);
	OutPosU[2] = static_cast<float>(PosCm.X * 0.01);
}

void FFM27Retargeter::UE5QuatToUnity(const FQuat& QuatUe, float OutQuatU[4])
{
	const FQuat Q = QuatUe.GetNormalized();
	OutQuatU[0] = static_cast<float>(Q.Y);
	OutQuatU[1] = static_cast<float>(Q.Z);
	OutQuatU[2] = static_cast<float>(Q.X);
	OutQuatU[3] = static_cast<float>(Q.W);
}

bool FFM27Retargeter::InitializeFromSkeletalMesh(USkeletalMesh* MannyMesh)
{
	bInitialized = false;
	if (!MannyMesh)
	{
		return false;
	}

	const FReferenceSkeleton& RefSkel = MannyMesh->GetRefSkeleton();
	const int32 NumRefBones = RefSkel.GetNum();
	const TArray<FTransform>& RefPose = RefSkel.GetRefBonePose();
	if (NumRefBones <= 0 || RefPose.Num() != NumRefBones)
	{
		return false;
	}

	// Compute Manny component-space rest pose across all reference skeleton bones.
	TArray<FVector> MannyCsPos;
	TArray<FQuat> MannyCsRot;
	MannyCsPos.SetNum(NumRefBones);
	MannyCsRot.SetNum(NumRefBones);
	for (int32 i = 0; i < NumRefBones; ++i)
	{
		const int32 ParentIdx = RefSkel.GetParentIndex(i);
		const FVector LocalPos = RefPose[i].GetLocation();
		const FQuat LocalRot = RefPose[i].GetRotation().GetNormalized();
		if (ParentIdx < 0)
		{
			MannyCsPos[i] = LocalPos;
			MannyCsRot[i] = LocalRot;
		}
		else
		{
			MannyCsRot[i] = (MannyCsRot[ParentIdx] * LocalRot).GetNormalized();
			MannyCsPos[i] = MannyCsPos[ParentIdx] + MannyCsRot[ParentIdx].RotateVector(LocalPos);
		}
	}

	for (int32 b = 0; b < FM27_MANNY_BODY_BONE_COUNT; ++b)
	{
		const int32 Idx = RefSkel.FindBoneIndex(FName(MappedBones[b].MannyName));
		if (Idx == INDEX_NONE)
		{
			return false;
		}
		MannyBoneIndices[b] = Idx;
		MannyNativeLocalPos[b] = RefPose[Idx].GetLocation();
	}

	for (int32 k = 0; k < 3; ++k) // spine_05, neck_01, neck_02 -> their child
	{
		const int32 B = MannyBoneIndices[6 + k];
		const int32 C = MannyBoneIndices[7 + k];
		ChestNeckDirLocal[k] = MannyCsRot[B].Inverse().RotateVector((MannyCsPos[C] - MannyCsPos[B]).GetSafeNormal());
	}

	MannyPelvisZCm = MannyCsPos[MannyBoneIndices[1]].Z; // pelvis
	MannyRestFootZCm = 0.5 * (MannyCsPos[MannyBoneIndices[20]].Z + MannyCsPos[MannyBoneIndices[24]].Z);
	MannyRestBallZCm = 0.5 * (MannyCsPos[MannyBoneIndices[21]].Z + MannyCsPos[MannyBoneIndices[25]].Z);
	ChestForwardLocal = MannyCsRot[MannyBoneIndices[6]].Inverse().RotateVector(FVector(0.0, 1.0, 0.0)).GetSafeNormal();
	HeadForwardLocal = MannyCsRot[MannyBoneIndices[9]].Inverse().RotateVector(FVector(0.0, 1.0, 0.0)).GetSafeNormal();
	const double HeadZCm = MannyCsPos[MannyBoneIndices[9]].Z; // head
	MannyEstHeightM = (HeadZCm + 15.0) / 100.0;

	// Canonical FM27 T-pose basis matrices in Unity space (exact match to bone_map.py).
	constexpr FMat3 BasisIdentity  { { { 1,  0,  0 }, {  0,  1,  0 }, {  0,  0,  1 } } };
	constexpr FMat3 BasisSpine     { { { 0, -1,  0 }, { -1,  0,  0 }, {  0,  0, -1 } } };
	constexpr FMat3 BasisLeftArm   { { { 1,  0,  0 }, {  0, -1,  0 }, {  0,  0, -1 } } };
	constexpr FMat3 BasisLeftHand  { { { 1,  0,  0 }, {  0,  0,  1 }, {  0, -1,  0 } } };
	constexpr FMat3 BasisRightHand { { { 1,  0,  0 }, {  0,  0, -1 }, {  0,  1,  0 } } };
	constexpr FMat3 BasisLeftLeg   { { { 0,  1,  0 }, {  1,  0,  0 }, {  0,  0, -1 } } };
	constexpr FMat3 BasisRightLeg  { { { 0,  1,  0 }, { -1,  0,  0 }, {  0,  0,  1 } } };
	constexpr FMat3 BasisLeftFoot  { { { 0,  1,  0 }, {  0,  0, -1 }, { -1,  0,  0 } } };
	constexpr FMat3 BasisRightFoot { { { 0,  1,  0 }, {  0,  0,  1 }, {  1,  0,  0 } } };

	const FQuat qId   = UnityBasisToUE5Quat(BasisIdentity);
	const FQuat qSp   = UnityBasisToUE5Quat(BasisSpine);
	const FQuat qLA   = UnityBasisToUE5Quat(BasisLeftArm);
	const FQuat qLH   = UnityBasisToUE5Quat(BasisLeftHand);
	const FQuat qRH   = UnityBasisToUE5Quat(BasisRightHand);
	const FQuat qLL   = UnityBasisToUE5Quat(BasisLeftLeg);
	const FQuat qRL   = UnityBasisToUE5Quat(BasisRightLeg);
	const FQuat qLF   = UnityBasisToUE5Quat(BasisLeftFoot);
	const FQuat qRF   = UnityBasisToUE5Quat(BasisRightFoot);

	FQuat TposeRef[FM27_MANNY_BODY_BONE_COUNT] = {
		qId, qId, qSp, qSp, qSp, qSp, qSp, qSp, qSp, qId, // 0..9: root..head
		qLA, qLA, qLA, qLH,                               // 10..13: clavicle_l..hand_l
		qId, qId, qId, qRH,                               // 14..17: clavicle_r..hand_r
		qLL, qLL, qLF, qLF,                               // 18..21: thigh_l..ball_l
		qRL, qRL, qRF, qRF,                               // 22..25: thigh_r..ball_r
		qLA, qLA, qLA, qLA,                               // 26..29: twists_l
		qId, qId, qId, qId,                               // 30..33: twists_r
		qLL, qRL                                          // 34..35: thigh twists
	};

	FQuat AlignedRef[FM27_MANNY_BODY_BONE_COUNT];
	for (int32 b = 0; b < FM27_MANNY_BODY_BONE_COUNT; ++b)
	{
		AlignedRef[b] = TposeRef[b];
	}

	// Port of _align_fm27_ref_to_manny_rest_pose in converter.py, plus the two neck segments (live bridge only)
	struct FSegSwing { int32 AOut; int32 BOut; FVector LocalDirU; };
	const FSegSwing Segments[] = {
		{  1,  2, FVector( 0, 1, 0) }, // pelvis -> spine_01
		{  6,  7, FVector(-1, 0, 0) }, // spine_05 -> neck_01
		// Neck bones get their own segment directions: with spine_05's swing they took on Manny's rest neck curve
		// (neck_01 13.8 deg forward against spine_05's 10.1 deg back) on top of FM27's own neck, leaning every
		// neck about 23 deg further forward than FM27 animates it.
		{  7,  8, FVector(-1, 0, 0) }, // neck_01 -> neck_02
		{  8,  9, FVector(-1, 0, 0) }, // neck_02 -> head
		{ 10, 11, FVector(-1, 0, 0) }, // clavicle_l -> upperarm_l
		{ 11, 12, FVector(-1, 0, 0) }, // upperarm_l -> lowerarm_l
		{ 12, 13, FVector(-1, 0, 0) }, // lowerarm_l -> hand_l
		{ 14, 15, FVector( 1, 0, 0) }, // clavicle_r -> upperarm_r
		{ 15, 16, FVector( 1, 0, 0) }, // upperarm_r -> lowerarm_r
		{ 16, 17, FVector( 1, 0, 0) }, // lowerarm_r -> hand_r
		{ 18, 19, FVector(-1, 0, 0) }, // thigh_l -> calf_l
		{ 19, 20, FVector(-1, 0, 0) }, // calf_l -> foot_l
		{ 20, 21, FVector(-1, 0, 0) }, // foot_l -> ball_l
		{ 22, 23, FVector( 1, 0, 0) }, // thigh_r -> calf_r
		{ 23, 24, FVector( 1, 0, 0) }, // calf_r -> foot_r
		{ 24, 25, FVector( 1, 0, 0) }, // foot_r -> ball_r
	};

	const FQuat InvYaw90 = Q_UE5_YAW_POS90.Inverse();
	for (const FSegSwing& Seg : Segments)
	{
		const FVector Diff = MannyCsPos[MannyBoneIndices[Seg.BOut]] - MannyCsPos[MannyBoneIndices[Seg.AOut]];
		const double Norm = Diff.Size();
		if (Norm < 1e-6)
		{
			continue;
		}
		const FVector VMannyActor = InvYaw90.RotateVector(Diff / Norm);
		const FVector LocalDirUE(Seg.LocalDirU.Z, Seg.LocalDirU.X, Seg.LocalDirU.Y);
		const FVector VFmActor = TposeRef[Seg.AOut].RotateVector(LocalDirUE);
		const FQuat QSwing = QuatFromTwoVecs(VFmActor, VMannyActor);
		AlignedRef[Seg.AOut] = (QSwing * TposeRef[Seg.AOut]).GetNormalized();
	}

	// Propagate spine/limb rest-pose swings to intermediate and distal child bones.
	AlignedRef[2] = AlignedRef[6]; // spine_01
	AlignedRef[3] = AlignedRef[6]; // spine_02
	AlignedRef[4] = AlignedRef[6]; // spine_03
	AlignedRef[5] = AlignedRef[6]; // spine_04

	// Left distal + twists
	{
		const FQuat DeltaLA = (AlignedRef[12] * TposeRef[12].Inverse()).GetNormalized();
		AlignedRef[13] = (DeltaLA * TposeRef[13]).GetNormalized(); // hand_l
		const FQuat DeltaFootL = (AlignedRef[20] * TposeRef[20].Inverse()).GetNormalized();
		AlignedRef[21] = (DeltaFootL * TposeRef[21]).GetNormalized(); // ball_l
		AlignedRef[26] = AlignedRef[11]; // upperarm_twist_01_l
		AlignedRef[27] = AlignedRef[11]; // upperarm_twist_02_l
		AlignedRef[28] = AlignedRef[12]; // lowerarm_twist_01_l
		AlignedRef[29] = AlignedRef[12]; // lowerarm_twist_02_l
		AlignedRef[34] = AlignedRef[18]; // thigh_twist_01_l
	}
	// Right distal + twists
	{
		const FQuat DeltaLA = (AlignedRef[16] * TposeRef[16].Inverse()).GetNormalized();
		AlignedRef[17] = (DeltaLA * TposeRef[17]).GetNormalized(); // hand_r
		const FQuat DeltaFootR = (AlignedRef[24] * TposeRef[24].Inverse()).GetNormalized();
		AlignedRef[25] = (DeltaFootR * TposeRef[25]).GetNormalized(); // ball_r
		AlignedRef[30] = AlignedRef[15]; // upperarm_twist_01_r
		AlignedRef[31] = AlignedRef[15]; // upperarm_twist_02_r
		AlignedRef[32] = AlignedRef[16]; // lowerarm_twist_01_r
		AlignedRef[33] = AlignedRef[16]; // lowerarm_twist_02_r
		AlignedRef[35] = AlignedRef[22]; // thigh_twist_01_r
	}

	for (int32 b = 0; b < FM27_MANNY_BODY_BONE_COUNT; ++b)
	{
		const FQuat QMRef = MannyCsRot[MannyBoneIndices[b]];
		const FQuat QFRef = AlignedRef[b];
		BindOffsets[b] = (QFRef.Inverse() * (InvYaw90 * QMRef)).GetNormalized();
	}

	bInitialized = true;
	return true;
}

void FFM27Retargeter::ConvertEntityFrame(
	const FFM27EntityFrame& InFrame,
	float HeightScale,
	float HeightMetres,
	FFM27EntityPoseState& InOutState,
	FVector& OutRootPosCm,
	FQuat& OutRootRot,
	float& OutUeScale,
	FTransform OutLocalTransforms[FM27_MANNY_BODY_BONE_COUNT]) const
{
	OutRootPosCm = UnityPosToUE5Cm(InFrame.RootPos);
	OutRootRot = UnityQuatToUE5(InFrame.RootRot);
	if (InOutState.bHasPrevFrame)
	{
		OutRootRot = HemisphereMatch(OutRootRot, InOutState.PrevRootRot);
	}
	InOutState.PrevRootRot = OutRootRot;

	FVector CsPos[FM27_MANNY_BODY_BONE_COUNT];
	FQuat   CsRot[FM27_MANNY_BODY_BONE_COUNT];

	for (int32 b = 0; b < FM27_MANNY_BODY_BONE_COUNT; ++b)
	{
		const int32 Slot = MappedBones[b].LiveSlotIndex;
		if (Slot >= 0)
		{
			CsPos[b] = UnityPosToUE5Cm(&InFrame.BonePos[Slot * 3]);
			CsRot[b] = UnityQuatToUE5(&InFrame.BoneRot[Slot * 4]);
		}
	}

	// Synthesize spine_04 (index 5) halfway between spine_03 (index 4, slot 4) and spine_05 (index 6, slot 5).
	{
		const FQuat QS2 = CsRot[4];
		const FQuat QS3 = CsRot[6];
		const FQuat QRel = (QS2.Inverse() * QS3).GetNormalized();
		const FQuat QHalf = FQuat::Slerp(FQuat::Identity, QRel, 0.5);
		CsRot[5] = (QS2 * QHalf).GetNormalized();
		CsPos[5] = 0.5 * (CsPos[4] + CsPos[6]);
	}

	// Rotate into SKM_Manny +Y_E mesh frame and apply calibrated bind-pose offsets.
	for (int32 b = 0; b < FM27_MANNY_BODY_BONE_COUNT; ++b)
	{
		CsPos[b] = Q_UE5_YAW_POS90.RotateVector(CsPos[b]);
		CsRot[b] = (Q_UE5_YAW_POS90 * CsRot[b] * BindOffsets[b]).GetNormalized();
		if (InOutState.bHasPrevFrame)
		{
			CsRot[b] = HemisphereMatch(CsRot[b], InOutState.PrevCsRot[b]);
		}
		InOutState.PrevCsRot[b] = CsRot[b];
	}

	// Neck lean limit. FM27 carries the head well forward of the chest (neck_01 -> head 21-31 deg off vertical in
	// the Stage 2 close-up frames), which reads as a forward-leaning neck. Tilt neck_01 and neck_02 back toward
	// vertical with a soft clamp, lean' = L tanh(lean / L), L = max(NeckLeanSoftMaxDeg, chest lean - allowance) so a
	// running chest still gets a neck that follows it. The head (CsRot[9]) takes HeadCarry of neck_02's correction,
	// so the chin does not stay tucked down on a straightened neck. Faded out as the chest leans past 35-50 deg
	// (dives, slides, falls), where a vertical neck would snap against the torso. Values tuned offline on the
	// round 7 Stage 2 frames: neck 9.6-9.9 deg, face pitch -4.8 to +0.5 deg, head-neck bend 2-7.5 deg.
	{
		constexpr double NeckLeanSoftMaxDeg = 10.0;
		constexpr double ChestLeanAllowanceDeg = 15.0;
		constexpr double HeadCarry = 0.5;
		constexpr double ChestLeanFadeDeg[2] = { 35.0, 50.0 };
		const FVector ChestDir = CsRot[6].RotateVector(ChestNeckDirLocal[0]);
		const double ChestLeanDeg = FMath::RadiansToDegrees(FMath::Acos(FMath::Clamp(ChestDir.Z, -1.0, 1.0)));
		const double Fade = FMath::Clamp((ChestLeanDeg - ChestLeanFadeDeg[0]) / (ChestLeanFadeDeg[1] - ChestLeanFadeDeg[0]), 0.0, 1.0);
		const double Weight = 1.0 - Fade * Fade * (3.0 - 2.0 * Fade);
		const double Limit = FMath::DegreesToRadians(FMath::Max(NeckLeanSoftMaxDeg, ChestLeanDeg - ChestLeanAllowanceDeg));
		for (int32 k = 0; Weight > 0.0 && k < 2; ++k)
		{
			FQuat& Q = CsRot[7 + k];
			const FVector Dir = Q.RotateVector(ChestNeckDirLocal[1 + k]);
			const double Lean = FMath::Acos(FMath::Clamp(Dir.Z, -1.0, 1.0));
			const FVector Axis = FVector::CrossProduct(Dir, FVector::UpVector); // rotating Dir about it moves Dir up
			const double AxisLen = Axis.Size();
			if (AxisLen < 1e-6)
			{
				continue;
			}
			const double Target = Limit * std::tanh(Lean / Limit);
			const FQuat Correction(Axis / AxisLen, Weight * (Lean - Target));
			Q = (Correction * Q).GetNormalized();
			if (k == 1)
			{
				CsRot[9] = (FQuat(Axis / AxisLen, HeadCarry * Weight * (Lean - Target)) * CsRot[9]).GetNormalized();
			}
		}
	}

	// Compute parent-local transforms (root locked to Identity matching prepare_ue5_bake / build_gate2_scene).
	const double SafeHeightScale = (HeightScale > 0.25f && HeightScale < 3.0f) ? static_cast<double>(HeightScale) : 1.0;
	const FVector PelvisPosManny = (CsPos[1] / SafeHeightScale) * (MannyPelvisZCm / FM27_NEUTRAL_HIPS_Z_CM);

	for (int32 b = 0; b < FM27_MANNY_BODY_BONE_COUNT; ++b)
	{
		const int32 ParentIdx = MappedBones[b].ParentOutIndex;
		FQuat LocalRot = (ParentIdx < 0)
			? CsRot[b]
			: (CsRot[ParentIdx].Inverse() * CsRot[b]).GetNormalized();

		if (InOutState.bHasPrevFrame)
		{
			LocalRot = HemisphereMatch(LocalRot, InOutState.PrevLocalRot[b]);
		}
		InOutState.PrevLocalRot[b] = LocalRot;

		if (b == 0)
		{
			OutLocalTransforms[0] = FTransform::Identity;
		}
		else if (b == 1)
		{
			OutLocalTransforms[1] = FTransform(LocalRot, PelvisPosManny, FVector::OneVector);
		}
		else
		{
			OutLocalTransforms[b] = FTransform(LocalRot, MannyNativeLocalPos[b], FVector::OneVector);
		}
	}

	InOutState.bHasPrevFrame = true;
	OutUeScale = (HeightMetres > 0.5f && HeightMetres < 2.5f)
		? static_cast<float>(static_cast<double>(HeightMetres) / MannyEstHeightM)
		: 1.0f;
}

void FFM27Retargeter::ApplyMotionPolish(
	const FFM27MotionPolishConfig& Config,
	float DeltaTime,
	bool bForceTeleportSnap,
	bool bBallValid,
	const FVector& BallWorldPosCm,
	float UeScale,
	FFM27EntityPoseState& InOutState,
	FVector& InOutRootPosCm,
	FQuat& InOutRootRot,
	FTransform InOutLocalTransforms[FM27_MANNY_BODY_BONE_COUNT]) const
{
	const double SafeScale = FMath::Clamp(static_cast<double>(UeScale), 0.5, 2.0);
	const double SafeDt = FMath::Clamp(static_cast<double>(DeltaTime), 0.001, 0.25);

	const FVector RawRootPosCm = InOutRootPosCm;
	const FVector OwnRootPosCm = RawRootPosCm - Config.RootShiftCm;		// where FM27 has him, for speed and lean
	const FQuat RawRootRot = InOutRootRot.GetNormalized();

	// 1. Teleport / cut / first-frame detection
	const double RawDispCm = InOutState.bHasFilteredPose ? FVector::Dist(OwnRootPosCm, InOutState.PrevRawRootPosCm) : 0.0;
	const bool bTeleportReset = bForceTeleportSnap || !InOutState.bHasFilteredPose || (RawDispCm > 180.0);
	InOutState.bWasTeleportReset = bTeleportReset;

	if (bTeleportReset)
	{
		InOutState.FilteredRootPosCm = RawRootPosCm;
		InOutState.FilteredRootRot = RawRootRot;
		InOutState.FilteredPelvisPos = InOutLocalTransforms[1].GetLocation();
		for (int32 b = 0; b < FM27_MANNY_BODY_BONE_COUNT; ++b)
		{
			InOutState.FilteredLocalRot[b] = InOutLocalTransforms[b].GetRotation().GetNormalized();
		}
		InOutState.PrevRawRootPosCm = OwnRootPosCm;
		InOutState.SmoothedVelCmPerSec = FVector::ZeroVector;
		InOutState.SmoothedAccelCmPerSec2 = FVector::ZeroVector;
		InOutState.FilteredPelvisDropCm = 0.0f;
		InOutState.FilteredLookYawRad = 0.0f;
		InOutState.FilteredLookPitchRad = 0.0f;
		InOutState.LastLeanPitchDeg = 0.0f;
		InOutState.LastLeanRollDeg = 0.0f;
		InOutState.LastHeadLookYawDeg = 0.0f;
		InOutState.LastHeadLookPitchDeg = 0.0f;
		for (int32 f = 0; f < 2; ++f)
		{
			InOutState.bFootLocked[f] = false;
			InOutState.FootLockBlend[f] = 0.0f;
			InOutState.FootLockCooldownSec[f] = 0.0f;
			InOutState.bHasPrevFootWorld[f] = false;
			InOutState.ReleaseOffsetCm[f] = FVector::ZeroVector;
			InOutState.LockZBlend[f] = 0.0f;
			InOutState.ReleaseGapFramesLeft[f] = 0;
			InOutState.LastFootSlipRawCm[f] = 0.0f;
			InOutState.LastFootSlipFinalCm[f] = 0.0f;
		}
		InOutState.bHasFilteredPose = true;
	}
	else
	{
		// 2. Smooth velocity & horizontal acceleration (clamped to physically plausible athletics bounds)
		FVector RawVel = (OwnRootPosCm - InOutState.PrevRawRootPosCm) / SafeDt;
		const double RawSpeed = RawVel.Size();
		if (RawSpeed > 1250.0)
		{
			RawVel *= (1250.0 / RawSpeed);
		}
		const FVector PrevSmoothedVel = InOutState.SmoothedVelCmPerSec;
		const double VelAlpha = 1.0 - FMath::Exp(-SafeDt / 0.055);
		InOutState.SmoothedVelCmPerSec = FMath::Lerp(PrevSmoothedVel, RawVel, VelAlpha);

		FVector RawAccel = (InOutState.SmoothedVelCmPerSec - PrevSmoothedVel) / SafeDt;
		RawAccel.Z = 0.0;
		const double AccelMag = RawAccel.Size();
		if (AccelMag > 850.0)
		{
			RawAccel *= (850.0 / AccelMag);
		}
		const double AccelAlpha = 1.0 - FMath::Exp(-SafeDt / 0.085);
		InOutState.SmoothedAccelCmPerSec2 = FMath::Lerp(InOutState.SmoothedAccelCmPerSec2, RawAccel, AccelAlpha);
		InOutState.PrevRawRootPosCm = OwnRootPosCm;

		// 3. Velocity-aware temporal pose smoothing (smooths 22-27 Hz tick jitter; tightens on kicks/turns)
		if (Config.bEnableTemporalSmoothing)
		{
			const double SpeedCm = InOutState.SmoothedVelCmPerSec.Size2D();
			const double TauPos = FMath::Lerp(0.024, 0.006, FMath::Clamp(SpeedCm / 650.0, 0.0, 1.0));
			const double AlphaPos = 1.0 - FMath::Exp(-SafeDt / TauPos);
			InOutState.FilteredRootPosCm = FMath::Lerp(InOutState.FilteredRootPosCm, RawRootPosCm, AlphaPos);

			const FQuat MatchedRoot = HemisphereMatch(RawRootRot, InOutState.FilteredRootRot);
			const double RootAngSpeed = MatchedRoot.AngularDistance(InOutState.FilteredRootRot) / SafeDt;
			const double TauRootRot = FMath::Lerp(0.032, 0.008, FMath::Clamp((RootAngSpeed - 1.5) / 5.0, 0.0, 1.0));
			InOutState.FilteredRootRot = FQuat::Slerp(
				InOutState.FilteredRootRot,
				MatchedRoot,
				static_cast<float>(1.0 - FMath::Exp(-SafeDt / TauRootRot))).GetNormalized();

			InOutState.FilteredPelvisPos = FMath::Lerp(
				InOutState.FilteredPelvisPos,
				InOutLocalTransforms[1].GetLocation(),
				AlphaPos);
			InOutLocalTransforms[1].SetLocation(InOutState.FilteredPelvisPos);

			for (int32 b = 1; b < FM27_MANNY_BODY_BONE_COUNT; ++b)
			{
				const FQuat TargetQ = HemisphereMatch(InOutLocalTransforms[b].GetRotation().GetNormalized(), InOutState.FilteredLocalRot[b]);
				const double AngRate = TargetQ.AngularDistance(InOutState.FilteredLocalRot[b]) / SafeDt;
				const double TauBone = FMath::Lerp(0.036, 0.008, FMath::Clamp((AngRate - 2.5) / 6.0, 0.0, 1.0));
				const float AlphaBone = static_cast<float>(1.0 - FMath::Exp(-SafeDt / TauBone));
				InOutState.FilteredLocalRot[b] = FQuat::Slerp(InOutState.FilteredLocalRot[b], TargetQ, AlphaBone).GetNormalized();
				InOutLocalTransforms[b].SetRotation(InOutState.FilteredLocalRot[b]);
			}

			InOutRootPosCm = InOutState.FilteredRootPosCm;
			InOutRootRot = InOutState.FilteredRootRot;
		}
		else
		{
			InOutState.FilteredRootPosCm = RawRootPosCm;
			InOutState.FilteredRootRot = RawRootRot;
			InOutState.FilteredPelvisPos = InOutLocalTransforms[1].GetLocation();
			for (int32 b = 0; b < FM27_MANNY_BODY_BONE_COUNT; ++b)
			{
				InOutState.FilteredLocalRot[b] = InOutLocalTransforms[b].GetRotation().GetNormalized();
			}
		}
	}

	// Helper: Forward Kinematics in Manny component space (matches UPoseableMeshComponent::FillComponentSpaceTransforms)
	FTransform Cs[FM27_MANNY_BODY_BONE_COUNT];
	auto ComputeFK = [&](int32 StartIdx, int32 EndIdx)
	{
		for (int32 b = StartIdx; b <= EndIdx; ++b)
		{
			const int32 ParentIdx = MappedBones[b].ParentOutIndex;
			if (ParentIdx < 0)
			{
				Cs[b] = InOutLocalTransforms[b];
			}
			else
			{
				Cs[b] = InOutLocalTransforms[b] * Cs[ParentIdx];
			}
		}
	};
	ComputeFK(0, FM27_MANNY_BODY_BONE_COUNT - 1);

	// Exact PoseComp->GetComponentTransform() equivalent: RelRot(0, -90, 0) * ActorTransform(RootRot, RootPos, UeScale)
	const FQuat QCompRel = Q_UE5_YAW_POS90.Inverse();
	const FTransform CompToWorld = FTransform(QCompRel) * FTransform(InOutRootRot, InOutRootPosCm, FVector(SafeScale));

	const double PelvisWorldZ = CompToWorld.TransformPosition(Cs[1].GetLocation()).Z;
	const double RestAnkleWorldZ = MannyRestFootZCm * SafeScale + 0.4; // +0.4 cm turf stud clearance
	const double RestBallWorldZ = MannyRestBallZCm * SafeScale + 0.2;

	// Measure raw foot world positions before IK (used for stance detection + telemetry)
	static constexpr int32 FootBoneIdx[2] = { 20, 24 };
	static constexpr int32 BallBoneIdx[2] = { 21, 25 };
	FVector RawFootWorld[2];
	FVector RawBallWorld[2];
	double RawSoleZ[2];
	for (int32 f = 0; f < 2; ++f)
	{
		RawFootWorld[f] = CompToWorld.TransformPosition(Cs[FootBoneIdx[f]].GetLocation());
		RawBallWorld[f] = CompToWorld.TransformPosition(Cs[BallBoneIdx[f]].GetLocation());
		RawSoleZ[f] = FMath::Min(RawFootWorld[f].Z - RestAnkleWorldZ, RawBallWorld[f].Z - RestBallWorldZ);
		InOutState.LastFootRawSoleZCm[f] = static_cast<float>(RawSoleZ[f]);
		InOutState.LastFootSlipRawCm[f] = InOutState.bHasPrevFootWorld[f]
			? static_cast<float>(FVector::Dist2D(RawFootWorld[f], InOutState.PrevRawFootWorldCm[f]))
			: 0.0f;
	}

	// 4. Inertial torso lean & cornering bank (spine_01..03)
	if (Config.bEnableInertialTorsoLean && !bTeleportReset)
	{
		const double Speed2D = InOutState.SmoothedVelCmPerSec.Size2D();
		const double UprightFade = FMath::Clamp((PelvisWorldZ - 60.0) / 14.0, 0.0, 1.0);
		const double SpeedFade = FMath::Clamp((Speed2D - 90.0) / 130.0, 0.0, 1.0);
		const double LeanWeight = UprightFade * SpeedFade;

		if (LeanWeight > 0.01)
		{
			const FVector AccelCs = CompToWorld.InverseTransformVectorNoScale(InOutState.SmoothedAccelCmPerSec2);
			const FVector VelCs = CompToWorld.InverseTransformVectorNoScale(InOutState.SmoothedVelCmPerSec);
			const double MaxPitchRad = FMath::DegreesToRadians(static_cast<double>(Config.MaxLeanPitchDeg));
			const double MaxRollRad = FMath::DegreesToRadians(static_cast<double>(Config.MaxLeanRollDeg));

			// Manny +Y is forward; +X/-X is lateral. Steady forward sprint lean + acceleration tilt + turn bank.
			const double SteadySprintRad = FMath::Clamp((VelCs.Y - 340.0) / 560.0, 0.0, 1.0) * FMath::DegreesToRadians(3.0);
			const double PitchRad = FMath::Clamp((AccelCs.Y / 650.0) * MaxPitchRad + SteadySprintRad, -MaxPitchRad * 0.75, MaxPitchRad) * LeanWeight;
			const double RollRad = FMath::Clamp((AccelCs.X / 550.0) * MaxRollRad, -MaxRollRad, MaxRollRad) * LeanWeight;

			const FVector TiltTarget(RollRad, PitchRad, 0.0);
			const double TiltMag = TiltTarget.Size();
			if (TiltMag > 1e-4)
			{
				const FVector LeanAxis = FVector::CrossProduct(FVector::UpVector, TiltTarget / TiltMag).GetSafeNormal();
				static constexpr double SpineWeights[3] = { 0.40, 0.35, 0.25 };
				for (int32 s = 0; s < 3; ++s)
				{
					const int32 BoneIdx = 2 + s; // spine_01, spine_02, spine_03
					const int32 ParentIdx = MappedBones[BoneIdx].ParentOutIndex;
					ComputeFK(BoneIdx, BoneIdx);
					const FQuat DeltaQ(LeanAxis, TiltMag * SpineWeights[s]);
					const FQuat NewCsRot = (DeltaQ * Cs[BoneIdx].GetRotation()).GetNormalized();
					const FQuat NewLocalRot = (Cs[ParentIdx].GetRotation().Inverse() * NewCsRot).GetNormalized();
					InOutLocalTransforms[BoneIdx].SetRotation(NewLocalRot);
				}
				// Recompute upper spine, neck, head, and arms inheriting the lean cleanly
				ComputeFK(2, 17);
				InOutState.LastLeanPitchDeg = static_cast<float>(FMath::RadiansToDegrees(PitchRad));
				InOutState.LastLeanRollDeg = static_cast<float>(FMath::RadiansToDegrees(RollRad));
			}
			else
			{
				InOutState.LastLeanPitchDeg = 0.0f;
				InOutState.LastLeanRollDeg = 0.0f;
			}
		}
		else
		{
			InOutState.LastLeanPitchDeg = 0.0f;
			InOutState.LastLeanRollDeg = 0.0f;
		}
	}
	else
	{
		InOutState.LastLeanPitchDeg = 0.0f;
		InOutState.LastLeanRollDeg = 0.0f;
	}

	// 5. Subtle head & neck ball-tracking (neck_01, neck_02, head — safe for RealFaces 7-joint neck skin)
	if (Config.bEnableHeadBallTracking)
	{
		double TargetYawRad = 0.0;
		double TargetPitchRad = 0.0;

		if (bBallValid && PelvisWorldZ >= 66.0)
		{
			const FVector ChestUpCs = Cs[6].GetRotation().RotateVector(ChestNeckDirLocal[0]);
			const double ChestLeanDeg = FMath::RadiansToDegrees(FMath::Acos(FMath::Clamp(ChestUpCs.Z, -1.0, 1.0)));
			const FVector HeadWorld = CompToWorld.TransformPosition(Cs[9].GetLocation());
			const FVector ToBallWorld = BallWorldPosCm - HeadWorld;
			const double BallDistCm = ToBallWorld.Size();

			const double MaxLookDist = FMath::Max(1000.0, static_cast<double>(Config.MaxHeadLookDistCm));
			if (ChestLeanDeg < 30.0 && BallDistCm >= 80.0 && BallDistCm <= MaxLookDist)
			{
				const FVector ChestFwdRaw = Cs[6].GetRotation().RotateVector(ChestForwardLocal);
				FVector ChestFwd2D(ChestFwdRaw.X, ChestFwdRaw.Y, 0.0);
				if (!ChestFwd2D.Normalize())
				{
					ChestFwd2D = FVector(0.0, 1.0, 0.0);
				}
				const FVector ToBallCs = CompToWorld.InverseTransformVectorNoScale(ToBallWorld);
				FVector BallDir2D(ToBallCs.X, ToBallCs.Y, 0.0);
				const double BallHoriz = BallDir2D.Size();
				if (BallHoriz > 1e-3)
				{
					BallDir2D /= BallHoriz;
					const double SinYaw = FVector::CrossProduct(ChestFwd2D, BallDir2D).Z;
					const double CosYaw = FVector::DotProduct(ChestFwd2D, BallDir2D);
					const double RelYawRad = FMath::Atan2(SinYaw, CosYaw);
					const double AbsYawDeg = FMath::RadiansToDegrees(FMath::Abs(RelYawRad));
					if (AbsYawDeg <= 75.0)
					{
						const double YawConeFade = 1.0 - FMath::Clamp((AbsYawDeg - 58.0) / 17.0, 0.0, 1.0);
						const double LeanFade = 1.0 - FMath::Clamp((ChestLeanDeg - 20.0) / 10.0, 0.0, 1.0);
						const double DistFade = 1.0 - FMath::Clamp((BallDistCm - (MaxLookDist - 600.0)) / 600.0, 0.0, 1.0);
						const double LookWeight = YawConeFade * LeanFade * DistFade;

						const double MaxYawRad = FMath::DegreesToRadians(static_cast<double>(Config.MaxHeadLookYawDeg));
						const double MaxUpRad = FMath::DegreesToRadians(static_cast<double>(Config.MaxHeadLookPitchUpDeg));
						const double MaxDownRad = FMath::DegreesToRadians(static_cast<double>(Config.MaxHeadLookPitchDownDeg));
						const double RelPitchRad = FMath::Atan2(ToBallCs.Z, BallHoriz);

						TargetYawRad = FMath::Clamp(RelYawRad * 0.55, -MaxYawRad, MaxYawRad) * LookWeight;
						TargetPitchRad = FMath::Clamp(RelPitchRad * 0.45, -MaxDownRad, MaxUpRad) * LookWeight;
					}
				}
			}
		}

		const double LookAlpha = bTeleportReset ? 1.0 : (1.0 - FMath::Exp(-SafeDt / 0.14));
		InOutState.FilteredLookYawRad = static_cast<float>(FMath::Lerp(static_cast<double>(InOutState.FilteredLookYawRad), TargetYawRad, LookAlpha));
		InOutState.FilteredLookPitchRad = static_cast<float>(FMath::Lerp(static_cast<double>(InOutState.FilteredLookPitchRad), TargetPitchRad, LookAlpha));

		double GlanceYaw = 0.0, GlancePitch = 0.0;		// on top of the look at the ball
		const FVector ChestFwdNow = Cs[6].GetRotation().RotateVector(ChestForwardLocal).GetSafeNormal2D(UE_SMALL_NUMBER, FVector(0.0, 1.0, 0.0));
		const auto YawFromChest = [&ChestFwdNow](const FVector& Way)
		{
			return FMath::Atan2(ChestFwdNow.X * Way.Y - ChestFwdNow.Y * Way.X, ChestFwdNow.X * Way.X + ChestFwdNow.Y * Way.Y);
		};
		const FVector OwnHeadFwd = Cs[9].GetRotation().RotateVector(HeadForwardLocal);
		if (Config.GlanceWeight > 0.0f && PelvisWorldZ >= 66.0)
		{
			// A look somewhere else: the whole way from where FM27's own head points, not just a part of it as for the ball
			const FVector ChestUpCs = Cs[6].GetRotation().RotateVector(ChestNeckDirLocal[0]);
			const double ChestLeanDeg = FMath::RadiansToDegrees(FMath::Acos(FMath::Clamp(ChestUpCs.Z, -1.0, 1.0)));
			const FVector Way = CompToWorld.InverseTransformVectorNoScale(Config.GlancePointCm - CompToWorld.TransformPosition(Cs[9].GetLocation()));
			const double MaxYaw = FMath::DegreesToRadians(static_cast<double>(Config.MaxGlanceYawDeg));
			double WayYaw = YawFromChest(Way);
			if (WayYaw * Config.GlanceSide < 0.0 && FMath::Abs(WayYaw) > UE_HALF_PI)
			{
				WayYaw = Config.GlanceSide * UE_PI;	// it passed behind his back: still over the same shoulder
			}
			const double WantedYaw = FMath::Clamp(WayYaw, -MaxYaw, MaxYaw);
			const double WantedPitch = FMath::Clamp(FMath::Atan2(Way.Z, FMath::Max(Way.Size2D(), 1.0)), FMath::DegreesToRadians(-12.0), FMath::DegreesToRadians(10.0));
			const double OwnPitch = FMath::Asin(FMath::Clamp(OwnHeadFwd.Z, -1.0, 1.0));
			const double Weight = static_cast<double>(Config.GlanceWeight) * (1.0 - FMath::Clamp((ChestLeanDeg - 25.0) / 15.0, 0.0, 1.0));
			GlanceYaw = Weight * (WantedYaw - YawFromChest(OwnHeadFwd) - InOutState.FilteredLookYawRad);
			GlancePitch = Weight * (FMath::Clamp(WantedPitch - OwnPitch, -0.3, 0.3) - InOutState.FilteredLookPitchRad);
		}
		// A look that is cut off (a fall, the ball gone) takes the head back in a quarter of a second
		const double GlanceAlpha = bTeleportReset ? 1.0 : (1.0 - FMath::Exp(-SafeDt / (GlanceYaw == 0.0 && GlancePitch == 0.0 ? 0.12 : 0.04)));
		InOutState.GlanceYawRad = static_cast<float>(FMath::Lerp(static_cast<double>(InOutState.GlanceYawRad), GlanceYaw, GlanceAlpha));
		InOutState.GlancePitchRad = static_cast<float>(FMath::Lerp(static_cast<double>(InOutState.GlancePitchRad), GlancePitch, GlanceAlpha));
		const double LookYawRad = InOutState.FilteredLookYawRad + InOutState.GlanceYawRad;
		const double LookPitchRad = InOutState.FilteredLookPitchRad + InOutState.GlancePitchRad;

		if (FMath::Abs(LookYawRad) > 1e-4 || FMath::Abs(LookPitchRad) > 1e-4)
		{
			const FVector ChestFwdRaw = Cs[6].GetRotation().RotateVector(ChestForwardLocal);
			FVector LookFwd2D(ChestFwdRaw.X, ChestFwdRaw.Y, 0.0);
			if (!LookFwd2D.Normalize())
			{
				LookFwd2D = FVector(0.0, 1.0, 0.0);
			}
			// Cross(Fwd, Up) rotates +Fwd toward +Up for positive pitch angle
			const FVector PitchAxis = FVector::CrossProduct(LookFwd2D, FVector::UpVector).GetSafeNormal();
			static constexpr double NeckWeights[3] = { 0.30, 0.30, 0.40 };
			for (int32 k = 0; k < 3; ++k)
			{
				const int32 BoneIdx = 7 + k; // neck_01, neck_02, head
				const int32 ParentIdx = MappedBones[BoneIdx].ParentOutIndex;
				ComputeFK(BoneIdx, BoneIdx);
				const FQuat QYaw(FVector::UpVector, LookYawRad * NeckWeights[k]);
				const FQuat QPitch(PitchAxis, LookPitchRad * NeckWeights[k]);
				const FQuat NewCsRot = (QYaw * QPitch * Cs[BoneIdx].GetRotation()).GetNormalized();
				const FQuat NewLocalRot = (Cs[ParentIdx].GetRotation().Inverse() * NewCsRot).GetNormalized();
				InOutLocalTransforms[BoneIdx].SetRotation(NewLocalRot);
			}
			ComputeFK(7, 9);
		}
		InOutState.LastHeadYawDeg = static_cast<float>(FMath::RadiansToDegrees(YawFromChest(Cs[9].GetRotation().RotateVector(HeadForwardLocal))));

		InOutState.LastHeadLookYawDeg = static_cast<float>(FMath::RadiansToDegrees(static_cast<double>(InOutState.FilteredLookYawRad)));
		InOutState.LastHeadLookPitchDeg = static_cast<float>(FMath::RadiansToDegrees(static_cast<double>(InOutState.FilteredLookPitchRad)));
	}
	else
	{
		InOutState.LastHeadLookYawDeg = 0.0f;
		InOutState.LastHeadLookPitchDeg = 0.0f;
	}

	// 6. Ground-contact foot-locking + analytic 2-bone leg IK (thigh -> calf -> foot)
	bool bLockOnsetThisFrame[2] = { false, false };
	// Knee flex = angle between thigh (hip->knee) and calf (knee->ankle) in component space, from the current Cs
	auto KneeFlexDegOf = [&](int32 f) -> float
	{
		static constexpr int32 HipIdx[2] = { 18, 22 };
		static constexpr int32 KneeIdx[2] = { 19, 23 };
		static constexpr int32 AnkleIdx[2] = { 20, 24 };
		const FVector ThighDir = (Cs[KneeIdx[f]].GetLocation() - Cs[HipIdx[f]].GetLocation()).GetSafeNormal();
		const FVector CalfDir = (Cs[AnkleIdx[f]].GetLocation() - Cs[KneeIdx[f]].GetLocation()).GetSafeNormal();
		return static_cast<float>(FMath::RadiansToDegrees(FMath::Acos(FMath::Clamp(FVector::DotProduct(ThighDir, CalfDir), -1.0, 1.0))));
	};
	// Incoming (pre-foot-lock) flex, so the onset metric measures only what the foot-lock IK changed, not natural gait motion
	const float RawKneeFlexDeg[2] = { KneeFlexDegOf(0), KneeFlexDegOf(1) };
	if (!Config.bEnableFootLockingIK)
	{
		InOutState.FilteredPelvisDropCm = 0.0f;
		for (int32 f = 0; f < 2; ++f)
		{
			InOutState.bFootLocked[f] = false;
			InOutState.FootLockBlend[f] = 0.0f;
			InOutState.FootLockCooldownSec[f] = 0.0f;
			InOutState.bLastFootInStance[f] = false;
			InOutState.ReleaseGapFramesLeft[f] = 0;
			InOutState.LockZBlend[f] = 0.0f;
		}
	}
	else
	{
		static constexpr int32 HipIdxArr[2] = { 18, 22 };
		static constexpr int32 KneeIdxArr[2] = { 19, 23 };
		static constexpr int32 AnkleIdxArr[2] = { 20, 24 };

		const bool bUpright = (PelvisWorldZ >= 58.0);
		FVector TargetFootWorld[2] = { RawFootWorld[0], RawFootWorld[1] };
		bool bNeedIK[2] = { false, false };

		// Drift-clamped anchor minus raw foot (world cm), Z at the safe ankle ground height: the offset a releasing foot decays from
		auto ComputeReleaseOffset = [&](int32 f, double SafeAnkleGroundZ) -> FVector
		{
			// Seed from the previously rendered foot so the release starts where the foot was drawn, with the XY part
			// capped at MaxFootLockDriftCm like the pre-R3 anchor: on a fast take-off the raw foot can move ~30 cm in one
			// data frame, and an uncapped seed doubled the worst release gap in the r3ab A/B (29.4 vs 15.1 cm).
			if (InOutState.bHasPrevFootWorld[f])
			{
				FVector Seed = InOutState.PrevFinalFootWorldCm[f] - RawFootWorld[f];
				const double SeedXY = FVector(Seed.X, Seed.Y, 0.0).Size();
				const double MaxSeedXY = static_cast<double>(Config.MaxFootLockDriftCm);
				if (SeedXY > MaxSeedXY)
				{
					Seed.X *= MaxSeedXY / SeedXY;
					Seed.Y *= MaxSeedXY / SeedXY;
				}
				return Seed;
			}
			FVector DeltaXY = InOutState.LockedFootWorldCm[f] - RawFootWorld[f];
			DeltaXY.Z = 0.0;
			const double DeltaLen = DeltaXY.Size();
			const double MaxDrift = static_cast<double>(Config.MaxFootLockDriftCm);
			if (DeltaLen > MaxDrift)
			{
				DeltaXY *= (MaxDrift / DeltaLen);
			}
			return FVector(DeltaXY.X, DeltaXY.Y, SafeAnkleGroundZ - RawFootWorld[f].Z);
		};

		for (int32 f = 0; f < 2; ++f)
		{
			InOutState.FootLockCooldownSec[f] = FMath::Max(0.0f, InOutState.FootLockCooldownSec[f] - static_cast<float>(SafeDt));

			// Preserve toe clearance on toe-down push-offs so clamping the ankle never plunges ball_l/r underground
			const double AnkleAboveBallCm = FMath::Max(
				0.0,
				(RawFootWorld[f].Z - RestAnkleWorldZ) - (RawBallWorld[f].Z - RestBallWorldZ));
			const double SafeAnkleGroundZ = RestAnkleWorldZ + AnkleAboveBallCm;

			const double FootVz = InOutState.bHasPrevFootWorld[f]
				? (RawFootWorld[f].Z - InOutState.PrevRawFootWorldCm[f].Z) / SafeDt
				: 0.0;
			const double FootSpeedXY = InOutState.bHasPrevFootWorld[f]
				? (FVector::Dist2D(RawFootWorld[f], InOutState.PrevRawFootWorldCm[f]) / SafeDt)
				: 0.0;
			// Require low vertical AND low horizontal foot speed so low-skimming swing feet never false-lock
			const bool bInStanceWindow = bUpright && (RawSoleZ[f] <= 6.5) && (FootVz < 55.0) && (FootSpeedXY <= 165.0);
			InOutState.bLastFootInStance[f] = bInStanceWindow;

			if (!InOutState.bFootLocked[f])
			{
				if (bInStanceWindow && InOutState.FootLockCooldownSec[f] <= 0.0f)
				{
					InOutState.bFootLocked[f] = true;
					InOutState.LockedFootWorldCm[f] = FVector(RawFootWorld[f].X, RawFootWorld[f].Y, SafeAnkleGroundZ);
					InOutState.ReleaseOffsetCm[f] = FVector::ZeroVector;
					InOutState.ReleaseGapFramesLeft[f] = 0;
					bLockOnsetThisFrame[f] = true;
				}
			}
			else
			{
				const double DriftCm = FVector::Dist2D(InOutState.LockedFootWorldCm[f], RawFootWorld[f]);
				if (!bUpright || RawSoleZ[f] > 10.0 || FootVz > 110.0)
				{
					InOutState.ReleaseOffsetCm[f] = ComputeReleaseOffset(f, SafeAnkleGroundZ);
					InOutState.ReleaseGapFramesLeft[f] = 3;
					InOutState.bFootLocked[f] = false;
				}
				else if (DriftCm > static_cast<double>(Config.MaxFootLockDriftCm))
				{
					// Release hysteresis prevents immediate next-frame snap re-lock on fast mismatches
					InOutState.ReleaseOffsetCm[f] = ComputeReleaseOffset(f, SafeAnkleGroundZ);
					InOutState.ReleaseGapFramesLeft[f] = 3;
					InOutState.bFootLocked[f] = false;
					InOutState.FootLockCooldownSec[f] = 0.14f;
				}
				else
				{
					InOutState.LockedFootWorldCm[f].Z = SafeAnkleGroundZ;
				}
			}

			const double TargetBlend = InOutState.bFootLocked[f] ? 1.0 : 0.0;
			// R3: releases ease out over 40 ms (pre-R3 65 ms): less lag after take-off, larger catch-up steps (r3ab3
			// release-step excess mean 2.9 vs 2.0 cm, max 18.9 vs 13.9 cm). By design (not measured in the A/B), render-rate
			// interpolation spreads each step over the data interval.
			const double ReleaseTau = Config.bLegacyFootLockForTest ? 0.065 : 0.040;
			const double BlendTau = InOutState.bFootLocked[f] ? 0.022 : ReleaseTau;
			const double BlendAlpha = bTeleportReset ? 1.0 : (1.0 - FMath::Exp(-SafeDt / BlendTau));
			InOutState.FootLockBlend[f] = static_cast<float>(FMath::Lerp(static_cast<double>(InOutState.FootLockBlend[f]), TargetBlend, BlendAlpha));

			const double ZBlendTau = InOutState.bFootLocked[f] ? 0.08 : 0.065;
			const double ZBlendAlpha = bTeleportReset ? 1.0 : (1.0 - FMath::Exp(-SafeDt / ZBlendTau));
			InOutState.LockZBlend[f] = static_cast<float>(FMath::Lerp(static_cast<double>(InOutState.LockZBlend[f]), TargetBlend, ZBlendAlpha));

			const double W = static_cast<double>(InOutState.FootLockBlend[f]);
			if (W > 0.01)
			{
				if (Config.bLegacyFootLockForTest)
				{
					// pre-R3 path for A/B tests only (ad97985): the target trails the lock anchor with W, Z eases with W
					FVector AnchorXY = InOutState.LockedFootWorldCm[f];
					FVector DeltaXY = AnchorXY - RawFootWorld[f];
					DeltaXY.Z = 0.0;
					const double DeltaLen = DeltaXY.Size();
					if (DeltaLen > static_cast<double>(Config.MaxFootLockDriftCm))
					{
						AnchorXY = RawFootWorld[f] + DeltaXY * (static_cast<double>(Config.MaxFootLockDriftCm) / DeltaLen);
					}
					TargetFootWorld[f].X = FMath::Lerp(RawFootWorld[f].X, AnchorXY.X, W);
					TargetFootWorld[f].Y = FMath::Lerp(RawFootWorld[f].Y, AnchorXY.Y, W);
					TargetFootWorld[f].Z = FMath::Max(SafeAnkleGroundZ, FMath::Lerp(RawFootWorld[f].Z, SafeAnkleGroundZ, W));
				}
				else if (InOutState.bFootLocked[f])
				{
					FVector AnchorXY = InOutState.LockedFootWorldCm[f];
					FVector DeltaXY = AnchorXY - RawFootWorld[f];
					DeltaXY.Z = 0.0;
					const double DeltaLen = DeltaXY.Size();
					if (DeltaLen > static_cast<double>(Config.MaxFootLockDriftCm))
					{
						AnchorXY = RawFootWorld[f] + DeltaXY * (static_cast<double>(Config.MaxFootLockDriftCm) / DeltaLen);
					}
					TargetFootWorld[f].X = FMath::Lerp(RawFootWorld[f].X, AnchorXY.X, W);
					TargetFootWorld[f].Y = FMath::Lerp(RawFootWorld[f].Y, AnchorXY.Y, W);
					TargetFootWorld[f].Z = FMath::Max(SafeAnkleGroundZ, FMath::Lerp(RawFootWorld[f].Z, SafeAnkleGroundZ, static_cast<double>(InOutState.LockZBlend[f])));
				}
				else
				{
					// Releasing: the raw foot leads and the captured release offset decays with W (no growing trailing gap)
					const FVector& ReleaseOff = InOutState.ReleaseOffsetCm[f];
					TargetFootWorld[f].X = RawFootWorld[f].X + ReleaseOff.X * W;
					TargetFootWorld[f].Y = RawFootWorld[f].Y + ReleaseOff.Y * W;
					const double ReleaseZ = RawFootWorld[f].Z + ReleaseOff.Z * W;
					TargetFootWorld[f].Z = bUpright ? FMath::Max(SafeAnkleGroundZ, ReleaseZ) : ReleaseZ;
				}
				bNeedIK[f] = true;
			}
			else if (bUpright && RawSoleZ[f] < 0.0)
			{
				// Never allow upright boots to sink below the grass plane even outside full XY lock
				TargetFootWorld[f].Z = RawFootWorld[f].Z - RawSoleZ[f];
				bNeedIK[f] = true;
			}
		}

		// Optional pelvis drop (0..-MaxPelvisDropCm) when a locked stance foot would otherwise over-extend the leg
		double DesiredPelvisDropCm = 0.0;
		for (int32 f = 0; f < 2; ++f)
		{
			if (!bNeedIK[f])
			{
				continue;
			}
			const FVector HipPosCs = Cs[HipIdxArr[f]].GetLocation();
			const FVector KneePosCs = Cs[KneeIdxArr[f]].GetLocation();
			const FVector AnklePosCs = Cs[AnkleIdxArr[f]].GetLocation();
			const double L1 = FVector::Dist(HipPosCs, KneePosCs);
			const double L2 = FVector::Dist(KneePosCs, AnklePosCs);
			// A leg that arrives (nearly) straight keeps its incoming extension so IK engagement does not drop the pelvis
			const double RawDistCs = FVector::Dist(HipPosCs, AnklePosCs);
			// pre-R3 path for A/B tests only (ad97985): fixed 0.982 reach
			const double MaxSafeReachCs = Config.bLegacyFootLockForTest
				? (L1 + L2) * 0.982
				: FMath::Max((L1 + L2) * 0.982, FMath::Min(RawDistCs, (L1 + L2) * 0.9995));
			const FVector TargetCs = CompToWorld.InverseTransformPosition(TargetFootWorld[f]);
			const double ReqDistCs = FVector::Dist(HipPosCs, TargetCs);
			if (ReqDistCs > MaxSafeReachCs)
			{
				const double ExcessWorldCm = (ReqDistCs - MaxSafeReachCs) * SafeScale;
				DesiredPelvisDropCm = FMath::Max(DesiredPelvisDropCm, ExcessWorldCm);
			}
		}
		DesiredPelvisDropCm = FMath::Clamp(DesiredPelvisDropCm, 0.0, static_cast<double>(Config.MaxPelvisDropCm));
		const double DropAlpha = bTeleportReset ? 1.0 : (1.0 - FMath::Exp(-SafeDt / 0.045));
		InOutState.FilteredPelvisDropCm = static_cast<float>(FMath::Lerp(static_cast<double>(InOutState.FilteredPelvisDropCm), DesiredPelvisDropCm, DropAlpha));
		if (InOutState.FilteredPelvisDropCm > 0.05f)
		{
			FVector PelvisLoc = InOutLocalTransforms[1].GetLocation();
			PelvisLoc.Z -= static_cast<double>(InOutState.FilteredPelvisDropCm) / SafeScale;
			InOutLocalTransforms[1].SetLocation(PelvisLoc);
			ComputeFK(1, FM27_MANNY_BODY_BONE_COUNT - 1);

			// Re-check any unlocked upright leg so pelvis drop never pushes a low swing foot below Z=0
			if (bUpright)
			{
				for (int32 f = 0; f < 2; ++f)
				{
					if (!bNeedIK[f])
					{
						const FVector PostFootW = CompToWorld.TransformPosition(Cs[FootBoneIdx[f]].GetLocation());
						const FVector PostBallW = CompToWorld.TransformPosition(Cs[BallBoneIdx[f]].GetLocation());
						const double PostSoleZ = FMath::Min(PostFootW.Z - RestAnkleWorldZ, PostBallW.Z - RestBallWorldZ);
						if (PostSoleZ < 0.0)
						{
							TargetFootWorld[f] = FVector(PostFootW.X, PostFootW.Y, PostFootW.Z - PostSoleZ);
							bNeedIK[f] = true;
						}
					}
				}
			}
		}

		// Solve analytic 2-bone IK per leg in Manny component space
		for (int32 f = 0; f < 2; ++f)
		{
			if (!bNeedIK[f])
			{
				continue;
			}
			const int32 HipIdx = HipIdxArr[f];
			const int32 KneeIdx = KneeIdxArr[f];
			const int32 AnkleIdx = AnkleIdxArr[f];

			const FVector HipPos = Cs[HipIdx].GetLocation();
			const FVector KneePos = Cs[KneeIdx].GetLocation();
			const FVector AnklePos = Cs[AnkleIdx].GetLocation();
			const double L1 = FVector::Dist(HipPos, KneePos);
			const double L2 = FVector::Dist(KneePos, AnklePos);
			if (L1 < 5.0 || L2 < 5.0)
			{
				continue;
			}

			const double MinReach = FMath::Abs(L1 - L2) + 2.0;
			// Never pull in a leg that arrives straighter than 0.992: at engagement target == raw ankle, Dist == RawDist, so the knee holds
			const double RawDist = FVector::Dist(HipPos, AnklePos);
			// pre-R3 path for A/B tests only (ad97985): fixed 0.992 reach
			const double MaxReach = Config.bLegacyFootLockForTest
				? (L1 + L2) * 0.992
				: FMath::Max((L1 + L2) * 0.992, FMath::Min(RawDist, (L1 + L2) * 0.9995));

			// Clamp XY target horizontally on the ground plane inside leg reach so a lagging XY anchor
			// slides horizontally on turf rather than lifting the boot upward into the air!
			FVector TargetCs = CompToWorld.InverseTransformPosition(TargetFootWorld[f]);
			const double Dz = TargetCs.Z - HipPos.Z;
			const double MaxHorizSq = MaxReach * MaxReach - Dz * Dz;
			if (MaxHorizSq > 4.0)
			{
				FVector Horiz(TargetCs.X - HipPos.X, TargetCs.Y - HipPos.Y, 0.0);
				const double HorizLenSq = Horiz.SizeSquared();
				if (HorizLenSq > MaxHorizSq)
				{
					Horiz *= FMath::Sqrt(MaxHorizSq / HorizLenSq);
					TargetCs.X = HipPos.X + Horiz.X;
					TargetCs.Y = HipPos.Y + Horiz.Y;
				}
			}

			FVector ToTarget = TargetCs - HipPos;
			double Dist = ToTarget.Size();
			if (Dist < 1e-3)
			{
				continue;
			}
			const FVector TargetDir = ToTarget / Dist;
			Dist = FMath::Clamp(Dist, MinReach, MaxReach);
			const FVector ClampedTargetCs = HipPos + TargetDir * Dist;

			// Forward knee fallback direction (player's Manny +Y projected orthogonal to TargetDir)
			FVector FwdFallback = Cs[1].GetRotation().RotateVector(FVector(0.0, 1.0, 0.0));
			FwdFallback = FwdFallback - FVector::DotProduct(FwdFallback, TargetDir) * TargetDir;
			const bool bHasFwdFallback = FwdFallback.Normalize(1e-3);

			// Pole vector from incoming FM27 knee bend direction, guarded against near-straight-leg backward jitter
			const FVector OrigUpper = KneePos - HipPos;
			const FVector OrigChain = (AnklePos - HipPos).GetSafeNormal();
			FVector Pole = OrigUpper - FVector::DotProduct(OrigUpper, OrigChain) * OrigChain;
			Pole = Pole - FVector::DotProduct(Pole, TargetDir) * TargetDir;
			const double PoleLen = Pole.Size();
			if (PoleLen < 1.5 || (bHasFwdFallback && PoleLen < 4.5 && FVector::DotProduct(Pole, FwdFallback) < 0.0))
			{
				if (!bHasFwdFallback)
				{
					continue;
				}
				Pole = FwdFallback;
			}
			else
			{
				Pole /= PoleLen;
			}

			const double CosAlpha = FMath::Clamp((L1 * L1 + Dist * Dist - L2 * L2) / (2.0 * L1 * Dist), -1.0, 1.0);
			const double SinAlpha = FMath::Sqrt(FMath::Max(0.0, 1.0 - CosAlpha * CosAlpha));
			const FVector NewKneePos = HipPos + TargetDir * (L1 * CosAlpha) + Pole * (L1 * SinAlpha);

			const FVector OldUpperDir = OrigUpper.GetSafeNormal();
			const FVector NewUpperDir = (NewKneePos - HipPos).GetSafeNormal();
			const FQuat QHipDelta = FQuat::FindBetweenNormals(OldUpperDir, NewUpperDir);

			const FQuat NewHipCsRot = (QHipDelta * Cs[HipIdx].GetRotation()).GetNormalized();
			const FVector OldLowerDirAfterHip = QHipDelta.RotateVector((AnklePos - KneePos).GetSafeNormal());
			const FVector NewLowerDir = (ClampedTargetCs - NewKneePos).GetSafeNormal();
			const FQuat QKneeDelta = FQuat::FindBetweenNormals(OldLowerDirAfterHip, NewLowerDir);
			const FQuat NewKneeCsRot = (QKneeDelta * QHipDelta * Cs[KneeIdx].GetRotation()).GetNormalized();

			// Keep original ankle orientation in component space during stance so foot stays flat on grass
			const FQuat NewAnkleCsRot = Cs[AnkleIdx].GetRotation();

			InOutLocalTransforms[HipIdx].SetRotation((Cs[1].GetRotation().Inverse() * NewHipCsRot).GetNormalized());
			InOutLocalTransforms[KneeIdx].SetRotation((NewHipCsRot.Inverse() * NewKneeCsRot).GetNormalized());
			InOutLocalTransforms[AnkleIdx].SetRotation((NewKneeCsRot.Inverse() * NewAnkleCsRot).GetNormalized());
		}
		ComputeFK(18, 25);
	}

	// Record final foot grounding & slip telemetry
	for (int32 f = 0; f < 2; ++f)
	{
		InOutState.bLastKneeOnsetValid[f] = false;
		InOutState.bLastReleaseGapValid[f] = false;
		InOutState.bLastReleaseStepValid[f] = false;
		const FVector FinalFootWorld = CompToWorld.TransformPosition(Cs[FootBoneIdx[f]].GetLocation());
		const FVector FinalBallWorld = CompToWorld.TransformPosition(Cs[BallBoneIdx[f]].GetLocation());
		const double FinalSoleZ = FMath::Min(FinalFootWorld.Z - RestAnkleWorldZ, FinalBallWorld.Z - RestBallWorldZ);
		InOutState.LastFootFinalSoleZCm[f] = static_cast<float>(FinalSoleZ);
		InOutState.LastFootSlipFinalCm[f] = InOutState.bHasPrevFootWorld[f]
			? static_cast<float>(FVector::Dist2D(FinalFootWorld, InOutState.PrevFinalFootWorldCm[f]))
			: 0.0f;
		const bool bHadPrevFoot = InOutState.bHasPrevFootWorld[f];
		const double FinalStepCm = bHadPrevFoot ? FVector::Dist2D(FinalFootWorld, InOutState.PrevFinalFootWorldCm[f]) : 0.0;
		const double RawStepCm = bHadPrevFoot ? FVector::Dist2D(RawFootWorld[f], InOutState.PrevRawFootWorldCm[f]) : 0.0;
		InOutState.PrevRawFootWorldCm[f] = RawFootWorld[f];
		InOutState.PrevFinalFootWorldCm[f] = FinalFootWorld;
		InOutState.bHasPrevFootWorld[f] = true;

		// Knee flex step at lock onset, and rendered-vs-raw horizontal gap in the first frames after a release
		if (bLockOnsetThisFrame[f])
		{
			InOutState.bLastKneeOnsetValid[f] = true;
			InOutState.LastKneeOnsetChangeDeg[f] = FMath::Abs(KneeFlexDegOf(f) - RawKneeFlexDeg[f]);
		}

		if (InOutState.bFootLocked[f])
		{
			InOutState.ReleaseGapFramesLeft[f] = 0;
		}
		else if (InOutState.ReleaseGapFramesLeft[f] > 0)
		{
			InOutState.bLastReleaseGapValid[f] = true;
			InOutState.LastReleaseGapCm[f] = static_cast<float>(FVector::Dist2D(FinalFootWorld, RawFootWorld[f]));
			// Release continuity: rendered-foot step minus raw-foot step this frame (positive = the drawn foot jumps)
			InOutState.bLastReleaseStepValid[f] = bHadPrevFoot;
			InOutState.LastReleaseStepExcessCm[f] = static_cast<float>(FinalStepCm - RawStepCm);
			--InOutState.ReleaseGapFramesLeft[f];
		}
	}
}
