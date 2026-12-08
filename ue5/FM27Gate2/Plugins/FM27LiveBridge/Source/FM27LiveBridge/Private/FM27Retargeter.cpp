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
