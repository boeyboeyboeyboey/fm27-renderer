// Shirts that bend around hanging arms: the middle line of both arms and their thickness, for every player and every picture, in a small texture
// the kit material reads (whole_elbow.py). Without it the loose side of the shirt cut a round piece out of the elbow.
#include "FM27LiveBridgeActor.h"

#include "AnimationRuntime.h"
#include "Engine/SkeletalMesh.h"
#include "Engine/Texture2D.h"
#include "HAL/IConsoleManager.h"
#include "Materials/MaterialInstanceDynamic.h"
#include "Misc/App.h"
#include "TextureResource.h"
#include "UObject/ObjectKey.h"

#include "FM27PoseableMeshComponent.h"

static TAutoConsoleVariable<int32> CVarFM27WholeElbows(
	TEXT("r.FM27.WholeElbows"), 1,
	TEXT("1 = the shirt bends around a hanging arm, 0 = its loose side cuts a piece out of the elbow, as before 29 Dec 2026. Can be changed during a match."));

namespace FM27ShirtArms		// named: the build puts several files together
{
	constexpr int32 ArmPoints = 5, HipsPixel = 10, UpPixel = 11, WidePixel = 12, HangsPixel = 22, Width = 23;
	constexpr float Counts = 1000.0f;			// in the hips' w: this player's arms are known
	constexpr float Air = 0.3f;					// cm between skin and cloth, the triangles of the shirt are up to 2 cm long
	constexpr float LongSleeve = 1.1f;			// cm, a goalkeeper's sleeve around the arm
	constexpr double Hangs = 45.0, Bent = 62.0;	// degrees at the elbow: up to the first the shirt gives way fully, from the second on not at all, there it is right as it is
	constexpr float Cut = 100.0f;				// cm the hips can move from one picture to the next, more is a cut

	/** The flesh of the arm at rest, measured on our bodies (oval.py): how far its middle lies beside the bone for an arm on the +X side, how thick it is on its
	flat side, which way it is widest and how much thicker it is there. In cm. The upper arm has up to 0.9 more, because it twists with the arm */
	struct FPlace { FVector3f Beside; float Thin; FVector3f Wide; float More; };
	constexpr float Along[ArmPoints] = { 10.0f, 24.5f, 4.0f, 12.0f, 21.0f };		// from the joint, the first two on the upper arm, the others on the forearm
	const FPlace Places[6][ArmPoints] = {		// body types 0 to 4 of the men, then the women, who are nearly alike
		{ { { -2.38f, 0.05f, -1.68f }, 5.36f, { 0.26f, 0.94f, 0.21f }, 0.54f },
			{ { -2.23f, 0.07f, -1.57f }, 5.2f, { 0.64f, 0.61f, 0.47f }, 0.61f },
			{ { -1.61f, -0.25f, -1.51f }, 4.52f, { 0.51f, 0.36f, 0.78f }, 1.18f },
			{ { -1.44f, -0.69f, -1.86f }, 4.11f, { 0.57f, 0.3f, 0.77f }, 0.72f },
			{ { -1.21f, -0.52f, -1.5f }, 3.07f, { 0.11f, 0.63f, 0.77f }, 0.5f } },
		{ { { -2.38f, 0.04f, -1.68f }, 5.58f, { 0.25f, 0.95f, 0.2f }, 0.64f },
			{ { -2.17f, 0.1f, -1.53f }, 5.32f, { 0.64f, 0.61f, 0.47f }, 0.62f },
			{ { -1.54f, -0.26f, -1.47f }, 4.62f, { 0.53f, 0.34f, 0.78f }, 1.17f },
			{ { -1.35f, -0.7f, -1.8f }, 4.2f, { 0.56f, 0.31f, 0.77f }, 0.76f },
			{ { -1.12f, -0.58f, -1.5f }, 3.1f, { 0.05f, 0.66f, 0.75f }, 0.55f } },
		{ { { -2.32f, 0.02f, -1.64f }, 5.78f, { 0.19f, 0.97f, 0.16f }, 0.75f },
			{ { -2.05f, 0.18f, -1.44f }, 5.45f, { 0.67f, 0.57f, 0.49f }, 0.64f },
			{ { -1.38f, -0.29f, -1.38f }, 4.71f, { 0.52f, 0.35f, 0.78f }, 1.23f },
			{ { -1.21f, -0.75f, -1.75f }, 4.3f, { 0.57f, 0.3f, 0.76f }, 0.82f },
			{ { -0.99f, -0.65f, -1.47f }, 3.24f, { 0.12f, 0.63f, 0.77f }, 0.46f } },
		{ { { -2.25f, -0.23f, -1.59f }, 6.19f, { 0.3f, 0.92f, 0.24f }, 1.03f },
			{ { -1.73f, 0.19f, -1.21f }, 5.79f, { 0.65f, 0.6f, 0.47f }, 0.56f },
			{ { -0.92f, -0.46f, -1.21f }, 4.78f, { 0.49f, 0.38f, 0.79f }, 1.33f },
			{ { -0.76f, -0.95f, -1.61f }, 4.5f, { 0.56f, 0.31f, 0.77f }, 0.9f },
			{ { -0.62f, -0.88f, -1.42f }, 3.33f, { 0.27f, 0.54f, 0.79f }, 0.54f } },
		{ { { -1.76f, -0.53f, -1.26f }, 6.7f, { 0.25f, 0.95f, 0.21f }, 1.23f },
			{ { -1.23f, 0.02f, -0.87f }, 6.18f, { 0.52f, 0.76f, 0.39f }, 0.63f },
			{ { -0.12f, -0.74f, -0.89f }, 4.95f, { 0.52f, 0.35f, 0.78f }, 1.31f },
			{ { 0.03f, -1.28f, -1.34f }, 4.67f, { 0.59f, 0.28f, 0.76f }, 0.94f },
			{ { 0.18f, -1.22f, -1.16f }, 3.46f, { 0.42f, 0.44f, 0.8f }, 0.51f } },
		{ { { -2.63f, -0.42f, -1.87f }, 4.58f, { 0.45f, 0.83f, 0.34f }, 0.26f },
			{ { -2.58f, -0.24f, -1.82f }, 4.21f, { 0.79f, 0.24f, 0.56f }, 0.73f },
			{ { -2.24f, 0.17f, -1.56f }, 3.92f, { 0.6f, 0.26f, 0.75f }, 1.07f },
			{ { -1.96f, -0.21f, -1.75f }, 3.59f, { 0.47f, 0.39f, 0.79f }, 0.68f },
			{ { -1.93f, 0.17f, -1.31f }, 2.57f, { -0.05f, 0.7f, 0.71f }, 0.68f } } };

	/** From the name of the body, SKM_FM27_Player_Male_BT3. Without a number it is the middle one */
	int32 KindOf(const USkeletalMesh& Mesh)
	{
		const FString Name = Mesh.GetName();
		const int32 At = Name.Find(TEXT("_BT"));
		return Name.Contains(TEXT("Female")) ? 5 : At != INDEX_NONE && At + 3 < Name.Len() ? FMath::Clamp(Name[At + 3] - TEXT('0'), 0, 4) : 2;
	}

	/** Where those places are for the bones of one body, worked out once */
	struct FArms
	{
		int32 Bone[2 * ArmPoints];
		FVector Local[2 * ArmPoints];
		FVector Wide[2 * ArmPoints];
		float Thin[2 * ArmPoints], More[2 * ArmPoints];
		int32 Joint[2][3];		// shoulder, elbow, wrist
		int32 Hips = INDEX_NONE, Neck = INDEX_NONE;
		bool bKnown = false;
	};

	FArms Measure(const USkeletalMesh& Mesh)
	{
		FArms Arms;
		const FReferenceSkeleton& Skeleton = Mesh.GetRefSkeleton();
		TArray<FTransform> Rest;
		FAnimationRuntime::FillUpComponentSpaceTransforms(Skeleton, Skeleton.GetRefBonePose(), Rest);
		static const FName Names[2][3] = { { TEXT("upperarm_l"), TEXT("lowerarm_l"), TEXT("hand_l") }, { TEXT("upperarm_r"), TEXT("lowerarm_r"), TEXT("hand_r") } };
		Arms.Hips = Skeleton.FindBoneIndex(TEXT("pelvis"));
		Arms.Neck = Skeleton.FindBoneIndex(TEXT("neck_01"));
		bool bAll = Rest.IsValidIndex(Arms.Hips) && Rest.IsValidIndex(Arms.Neck);
		for (int32 Side = 0; Side < 2 && bAll; ++Side)
		{
			int32 (&Joint)[3] = Arms.Joint[Side];
			for (int32 j = 0; j < 3; ++j)
			{
				Joint[j] = Skeleton.FindBoneIndex(Names[Side][j]);
				bAll &= Rest.IsValidIndex(Joint[j]);
			}
			for (int32 k = 0; k < ArmPoints && bAll; ++k)
			{
				const FPlace& Place = Places[KindOf(Mesh)][k];
				const int32 Part = k < 2 ? 0 : 1;		// upper arm, forearm
				const FTransform& Bone = Rest[Joint[Part]];
				const FVector Next = Rest[Joint[Part + 1]].GetLocation();
				const double Mirror = Rest[Joint[0]].GetLocation().X > 0.0 ? 1.0 : -1.0;
				const FVector Beside(Place.Beside.X * Mirror, Place.Beside.Y, Place.Beside.Z), Wide(Place.Wide.X * Mirror, Place.Wide.Y, Place.Wide.Z);
				Arms.Bone[Side * ArmPoints + k] = Joint[Part];
				Arms.Local[Side * ArmPoints + k] = Bone.InverseTransformPosition(Bone.GetLocation() + (Next - Bone.GetLocation()).GetSafeNormal() * Along[k] + Beside);
				Arms.Wide[Side * ArmPoints + k] = Bone.InverseTransformVectorNoScale(Wide.GetSafeNormal());
				Arms.Thin[Side * ArmPoints + k] = Place.Thin;
				Arms.More[Side * ArmPoints + k] = Place.More;
			}
		}
		Arms.bKnown = bAll;
		return Arms;
	}
}

/** Once per drawn picture, after the poses are blended. */
void AFM27LiveBridgeActor::UpdateShirtArms()
{
	using namespace FM27ShirtArms;
	const bool bOn = CVarFM27WholeElbows.GetValueOnGameThread() != 0;
	if ((!bOn && !bShirtArmsShown) || !FApp::CanEverRender())
	{
		return;
	}
	constexpr int32 Rows = 2 * FM27_MAX_ENTITIES;		// now, and the picture before
	if (!ShirtArmsTex)
	{
		ShirtArmsTex = UTexture2D::CreateTransient(Width, Rows, PF_A32B32G32R32F, TEXT("T_FM27_ShirtArms"));
		ShirtArmsTex->SRGB = false;
		ShirtArmsTex->Filter = TF_Nearest;
		ShirtArmsTex->NeverStream = true;
		ShirtArmsTex->UpdateResource();
	}
	if (!ShirtArmsTex->GetResource())
	{
		return;
	}
	for (const TArray<TObjectPtr<UMaterialInstanceDynamic>>* Kits : { &KitShirtMats, &KitShortsMats })
	{
		for (UMaterialInstanceDynamic* Kit : *Kits)
		{
			if (Kit)
			{
				Kit->SetTextureParameterValue(TEXT("ShirtArms"), ShirtArmsTex);	// does nothing if it has it already
			}
		}
	}
	bShirtArmsShown = bOn;

	static TMap<FObjectKey, FArms> Known;		// by body, about twenty
	constexpr int32 HalfPixels = Width * FM27_MAX_ENTITIES;
	FVector4f* Pixels = new FVector4f[2 * HalfPixels];
	FMemory::Memzero(Pixels, 2 * HalfPixels * sizeof(FVector4f));
	for (int32 i = 0; i < FM27_MAX_ENTITIES && bOn; ++i)
	{
		const UFM27PoseableMeshComponent* Body = EntityPoseComps.IsValidIndex(i) ? EntityPoseComps[i] : nullptr;
		const USkeletalMesh* Mesh = IsValid(Body) ? Cast<USkeletalMesh>(Body->GetSkinnedAsset()) : nullptr;
		if (!Mesh || !EntityActors.IsValidIndex(i) || !IsValid(EntityActors[i]) || EntityActors[i]->IsHidden())
		{
			continue;
		}
		const FArms* Arms = Known.Find(Mesh);
		if (!Arms)
		{
			Arms = &Known.Add(Mesh, Measure(*Mesh));
		}
		const TArray<FTransform>& Bones = Body->GetComponentSpaceTransforms();
		if (!Arms->bKnown || Bones.Num() != Mesh->GetRefSkeleton().GetNum())
		{
			continue;
		}
		const FTransform& ToWorld = Body->GetComponentTransform();
		const float Size = static_cast<float>(ToWorld.GetScale3D().X);
		const bool bLongSleeves = (KeeperPartsShown & 2) != 0 && EntityKeeperParts.IsValidIndex(i) && IsValid(EntityKeeperParts[i]) && EntityKeeperParts[i]->IsVisible();
		FVector4f* Row = Pixels + i * Width;
		for (int32 k = 0; k < 2 * ArmPoints; ++k)
		{
			const FVector At = ToWorld.TransformPosition(Bones[Arms->Bone[k]].TransformPosition(Arms->Local[k]));
			Row[k] = FVector4f(FVector3f(At), Size * (Arms->Thin[k] + Air + (bLongSleeves ? LongSleeve : 0.0f)));
			Row[WidePixel + k] = FVector4f(FVector3f(ToWorld.TransformVectorNoScale(Bones[Arms->Bone[k]].TransformVectorNoScale(Arms->Wide[k]))), Size * Arms->More[k]);
		}
		const FVector Hips = ToWorld.TransformPosition(Bones[Arms->Hips].GetLocation()), Neck = ToWorld.TransformPosition(Bones[Arms->Neck].GetLocation());
		const auto Hanging = [&Bones](const int32 (&Joint)[3])
		{
			const FVector Elbow = Bones[Joint[1]].GetLocation();
			const double Cos = FVector::DotProduct((Elbow - Bones[Joint[0]].GetLocation()).GetSafeNormal(), (Bones[Joint[2]].GetLocation() - Elbow).GetSafeNormal());
			return static_cast<float>(1.0 - FMath::SmoothStep(Hangs, Bent, FMath::RadiansToDegrees(FMath::Acos(FMath::Clamp(Cos, -1.0, 1.0)))));
		};
		Row[HangsPixel] = FVector4f(Hanging(Arms->Joint[0]), Hanging(Arms->Joint[1]), 0.0f, 0.0f);
		Row[HipsPixel] = FVector4f(FVector3f(Hips), Counts);
		Row[UpPixel] = FVector4f(FVector3f((Neck - Hips).GetSafeNormal()), 0.0f);
		const FVector4f* Last = ShirtArmsDrawn.Num() == HalfPixels ? ShirtArmsDrawn.GetData() + i * Width : nullptr;
		const bool bGoesOn = Last && Last[HipsPixel].W == Counts && FVector3f::Dist(FVector3f(Last[HipsPixel]), FVector3f(Hips)) < Cut;
		FMemory::Memcpy(Row + HalfPixels, bGoesOn ? Last : Row, Width * sizeof(FVector4f));
	}
	ShirtArmsDrawn.SetNumUninitialized(HalfPixels);
	FMemory::Memcpy(ShirtArmsDrawn.GetData(), Pixels, HalfPixels * sizeof(FVector4f));
	ShirtArmsTex->UpdateTextureRegions(0, 1, new FUpdateTextureRegion2D(0, 0, 0, 0, Width, Rows), Width * sizeof(FVector4f), sizeof(FVector4f),
		reinterpret_cast<uint8*>(Pixels),
		[](uint8* SrcData, const FUpdateTextureRegion2D* Region)
		{
			delete[] reinterpret_cast<FVector4f*>(SrcData);
			delete Region;
		});
}
