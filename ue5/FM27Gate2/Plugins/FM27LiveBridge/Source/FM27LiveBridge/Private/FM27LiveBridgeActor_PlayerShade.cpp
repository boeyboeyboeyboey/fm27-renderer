// The soft shade under players, officials, ball and goal posts where no sun and no drawn lamp throws a shadow: under clouds, in the shade of a stand,
// and beside the sharp shadows by day and at night. This file says where the limbs are, FM27PlayerShade.usf works out how much light they hide.
#include "FM27LiveBridgeActor.h"
#include "FM27LiveBridgeActorInternal.h"
#include "FM27PlayerShade.h"

#include "Components/DirectionalLightComponent.h"
#include "Components/SkyAtmosphereComponent.h"
#include "Engine/DirectionalLight.h"
#include "Engine/SkeletalMesh.h"
#include "HAL/IConsoleManager.h"

#include "FM27PoseableMeshComponent.h"

static TAutoConsoleVariable<float> CVarFM27PlayerShade(
	TEXT("r.FM27.PlayerShade"), 1.0f,
	TEXT("1 = players, ball and goal posts take soft light from the grass around them, as much as their limbs hide of the stored light, 0 = no soft shade, as before 28 Dec 2026. ")
	TEXT("Values between and up to 2 make it weaker or stronger. Can be changed during a match. Needs stored light (r.FM27.StoredLight 1)."));

namespace FM27PlayerShadeLimbs	// named: the build puts several files together
{
	enum EBone { Hips, Chest, Neck, Head, ThighL, KneeL, FootL, ToeL, ThighR, KneeR, FootR, ToeR, ArmL, ElbowL, HandL, ArmR, ElbowR, HandR, BoneCount };
	static const FName BoneNames[BoneCount] = { TEXT("pelvis"), TEXT("spine_05"), TEXT("neck_01"), TEXT("head"), TEXT("thigh_l"), TEXT("calf_l"), TEXT("foot_l"), TEXT("ball_l"),
		TEXT("thigh_r"), TEXT("calf_r"), TEXT("foot_r"), TEXT("ball_r"), TEXT("upperarm_l"), TEXT("lowerarm_l"), TEXT("hand_l"), TEXT("upperarm_r"), TEXT("lowerarm_r"), TEXT("hand_r") };

	/** A bar from one bone to another, longer than that by a share of the way. Radius in cm. Alone: how much of it no other limb hides, fitted to ray casting on recorded poses. */
	struct FLimb { EBone From, To; double Longer; float Radius, Alone; };
	static constexpr FLimb Limbs[] = {
		{ ThighL, KneeL, 0.0, 8.5f, 0.85f }, { KneeL, FootL, 0.0, 5.2f, 0.85f }, { ThighR, KneeR, 0.0, 8.5f, 0.85f }, { KneeR, FootR, 0.0, 5.2f, 0.85f },
		{ ArmL, ElbowL, 0.0, 5.0f, 0.5f }, { ElbowL, HandL, 0.35, 3.8f, 0.5f },
		{ ArmR, ElbowR, 0.0, 5.0f, 0.5f }, { ElbowR, HandR, 0.35, 3.8f, 0.5f },
		{ Hips, Chest, 0.0, 14.0f, 0.85f }, { Neck, Head, 0.8, 10.0f, 0.5f } };
	// A boot reaches further than its bones: from behind the ankle to in front of the ball of the foot. cm, in the pose the body was modelled in
	constexpr double HeelBehindAnkle = 2.0, TipBeforeBall = 4.0, BootMiddle = 4.6;
	constexpr float BootRadius = 4.6f, BootAlone = 0.9f;
	constexpr double HighestHips = 400.0;		// cm, nobody jumps that high: a body that is not in its place yet
}

/** Heel and tip of a boot in the space of the body, moved from the modelled pose by the same bones as the mesh. The ends of the bar, so half a boot's width inside. */
static void FindBoot(const TArray<FMatrix44f>& FromModelled, const TArray<FTransform>& Bones, int32 Foot, int32 Ball, FVector& OutHeel, FVector& OutTip)
{
	const FVector Ankle(FromModelled[Foot].Inverse().GetOrigin()), Toes(FromModelled[Ball].Inverse().GetOrigin());
	const FVector Ahead = (Toes - Ankle).GetSafeNormal2D();
	const FVector Heel = FVector(Ankle.X, Ankle.Y, FM27PlayerShadeLimbs::BootMiddle) - Ahead * FM27PlayerShadeLimbs::HeelBehindAnkle;
	const FVector Tip = FVector(Toes.X, Toes.Y, FM27PlayerShadeLimbs::BootMiddle) + Ahead * FM27PlayerShadeLimbs::TipBeforeBall;
	OutHeel = Bones[Foot].TransformPosition(FVector(FromModelled[Foot].TransformPosition(FVector3f(Heel))));
	OutTip = Bones[Ball].TransformPosition(FVector(FromModelled[Ball].TransformPosition(FVector3f(Tip))));
}

/** Once per drawn picture, after the poses are blended. */
void AFM27LiveBridgeActor::UpdatePlayerShade() const
{
	using namespace FM27PlayerShadeLimbs;
	FFM27PlayerShade What;
	What.Strength = StoredLight ? FMath::Clamp(CVarFM27PlayerShade.GetValueOnGameThread(), 0.0f, 2.0f) : 0.0f;
	if (What.Strength > 0.0f)
	{
		// Under clouds, in rain and in snow the key light has no shadows and stands for the bright cloud cover: up to three quarters of the light on the grass
		const UDirectionalLightComponent* Key = IsValid(KeyLightActor) ? Cast<UDirectionalLightComponent>(KeyLightActor->GetLightComponent()) : nullptr;
		if (Key && Key->IsVisible() && !Key->CastShadows && Key->Intensity > 0.0f)
		{
			What.CloudLux = FM27KeyLightOnGround(*Key, SkyAtmosphereComp);
			What.ToCloud = FVector3f(-Key->GetDirection());
		}
		for (int32 i = 0; i < EntityPoseComps.Num(); ++i)
		{
			const UFM27PoseableMeshComponent* Body = EntityPoseComps[i];
			if (!IsValid(Body) || !Body->IsVisible() || !EntityActors.IsValidIndex(i) || !IsValid(EntityActors[i]) || EntityActors[i]->IsHidden())
			{
				continue;
			}
			const TArray<FTransform>& Bones = Body->GetComponentSpaceTransforms();
			const FTransform& ToWorld = Body->GetComponentTransform();
			const USkeletalMesh* Mesh = Cast<USkeletalMesh>(Body->GetSkinnedAsset());
			FVector At[BoneCount];
			int32 Indices[BoneCount];
			bool bAll = Mesh && Mesh->GetRefBasesInvMatrix().Num() == Bones.Num();
			for (int32 k = 0; k < BoneCount && bAll; ++k)
			{
				Indices[k] = Body->GetBoneIndex(BoneNames[k]);
				bAll = Bones.IsValidIndex(Indices[k]);
				At[k] = bAll ? ToWorld.TransformPosition(Bones[Indices[k]].GetLocation()) : FVector::ZeroVector;
			}
			if (!bAll || At[Hips].Z > HighestHips)
			{
				continue;
			}
			FFM27PlayerShade::FThing& Thing = What.Things.AddDefaulted_GetRef();
			const FBox Whole(At, BoneCount);		// all of the body: a goalkeeper stretched out on the grass keeps the shade under his hands
			Thing.Middle = FVector2D(Whole.GetCenter());
			Thing.Reach = static_cast<float>(FVector2D(Whole.GetExtent()).Size() + 100.0);
			Thing.First = What.Bars.Num();
			Thing.Bars = UE_ARRAY_COUNT(Limbs) + 2;
			for (const FLimb& Limb : Limbs)
			{
				FFM27PlayerShade::FBar& Bar = What.Bars.AddDefaulted_GetRef();
				Bar.From = At[Limb.From];
				Bar.To = At[Limb.To] + (At[Limb.To] - At[Limb.From]) * Limb.Longer;
				Bar.Radius = Limb.Radius;
				Bar.Alone = Limb.Alone;
			}
			for (const EBone Foot : { FootL, FootR })
			{
				FFM27PlayerShade::FBar& Bar = What.Bars.AddDefaulted_GetRef();
				FindBoot(Mesh->GetRefBasesInvMatrix(), Bones, Indices[Foot], Indices[Foot == FootL ? ToeL : ToeR], Bar.From, Bar.To);
				Bar.From = ToWorld.TransformPosition(Bar.From);
				Bar.To = ToWorld.TransformPosition(Bar.To);
				Bar.Radius = BootRadius;
				Bar.Alone = BootAlone;
			}
		}
		auto AddBar = [&What](const FVector& From, const FVector& To, float Radius, float Reach)
		{
			FFM27PlayerShade::FThing& Thing = What.Things.AddDefaulted_GetRef();
			Thing.Middle = FVector2D(From);
			Thing.Reach = Reach;
			Thing.First = What.Bars.Num();
			Thing.Bars = 1;
			FFM27PlayerShade::FBar& Bar = What.Bars.AddDefaulted_GetRef();
			Bar.From = From;
			Bar.To = To;
			Bar.Radius = Radius;
		};
		if (IsValid(BallActor) && !BallActor->IsHidden() && BallActor->GetActorLocation().Z < 150.0)
		{
			AddBar(BallActor->GetActorLocation(), BallActor->GetActorLocation(), 11.0f, 60.0f + static_cast<float>(FMath::Max(BallActor->GetActorLocation().Z, 0.0)));
		}
		for (const double Side : { -1.0, 1.0 })
		{
			for (const double Post : { -372.0, 372.0 })
			{
				AddBar(FVector(Side * 5250.0, Post, 0.0), FVector(Side * 5250.0, Post, 244.0), 6.0f, 100.0f);
			}
		}
	}
	FM27SetPlayerShade(MoveTemp(What));
}
