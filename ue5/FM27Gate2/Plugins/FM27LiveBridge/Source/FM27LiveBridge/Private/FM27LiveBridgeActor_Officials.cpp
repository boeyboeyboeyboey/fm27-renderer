// Referee and assistants. FM27 sends neither their kit nor the flags, so both are ours: a kit without any brand in one of four colours, the one
// that is farthest from what both teams wear, and a cloth flag in the assistant's hand. FM27's own skeleton has a bone for things in the hand. It
// points halfway between the fingers and the thumb, and in all recordings the assistant on the near side signals with his left hand, the other one
// with his right.
#include "FM27LiveBridgeActor.h"

#include "Components/StaticMeshComponent.h"
#include "Engine/SkeletalMesh.h"
#include "Engine/StaticMesh.h"
#include "Engine/Texture2D.h"
#include "Engine/World.h"
#include "HAL/IConsoleManager.h"
#include "Materials/MaterialInstanceDynamic.h"
#include "ReferenceSkeleton.h"

#include "FM27ClothFlag.h"
#include "FM27LiveBridgeActorInternal.h"
#include "FM27Officials.h"

using FM27CornerFlag::FFlag;
using FM27CornerFlag::FPoint;

static TAutoConsoleVariable<int32> CVarFM27OfficialsKit(
	TEXT("r.FM27.OfficialsKit"), 1,
	TEXT("Kit of the referee and his assistants: 1 = the colour that is farthest from both teams, 2 = black, 3 = yellow, 4 = cyan, 5 = purple, 0 = plain grey, as before 29 Dec 2026. Can be changed during a match."));

static TAutoConsoleVariable<int32> CVarFM27OfficialsFlags(
	TEXT("r.FM27.OfficialsFlags"), 1,
	TEXT("1 = the assistant referees carry a flag, 0 = empty hands. Can be changed during a match."));

namespace FM27Officials
{
#include "FM27FingerJoints.inl"

	static const FColor Shirts[NumColours] = { FColor(30, 30, 34), FColor(226, 232, 52), FColor(62, 184, 214), FColor(176, 88, 200) };
	static const TCHAR* const Names[NumColours] = { TEXT("black"), TEXT("yellow"), TEXT("cyan"), TEXT("purple") };
	// Tried on 300 random matches with the kits of the pack: black 36%, yellow 37%, cyan 9%, purple 18%. Purple only when the others are taken.
	static constexpr float Rarer[NumColours] = { 0.0f, 0.05f, 0.02f, 0.25f };
	static constexpr float KeeperCounts = 0.3f;		// against an outfield player

	/** Oklab: distances in it are about as large as they look */
	static FVector3f ToLab(const FLinearColor& C)
	{
		const float L = FMath::Pow(FMath::Max(0.0f, 0.4122214708f * C.R + 0.5363325363f * C.G + 0.0514459929f * C.B), 1.0f / 3.0f);
		const float M = FMath::Pow(FMath::Max(0.0f, 0.2119034982f * C.R + 0.6806995451f * C.G + 0.1073969566f * C.B), 1.0f / 3.0f);
		const float S = FMath::Pow(FMath::Max(0.0f, 0.0883024619f * C.R + 0.2817188376f * C.G + 0.6299787005f * C.B), 1.0f / 3.0f);
		return FVector3f(0.2104542553f * L + 0.7936177850f * M - 0.0040720468f * S,
			1.9779984951f * L - 2.4285922050f * M + 0.4505937099f * S,
			0.0259040371f * L + 0.7827717662f * M - 0.8086757660f * S);
	}

	void AddNear(const FLinearColor& Cloth, float* Sum)
	{
		const FVector3f Lab = ToLab(Cloth);
		for (int32 k = 0; k < NumColours; ++k)
		{
			const FVector3f Off = (Lab - ToLab(FLinearColor::FromSRGBColor(Shirts[k]))) * FVector3f(1.0f, 2.0f, 2.0f);	// hue counts more than brightness
			Sum[k] += FMath::Clamp((0.42f - Off.Size()) / 0.17f, 0.0f, 1.0f);
		}
	}

	void MeasureKit(const FColor* Pixels, int32 Width, int32 Height, float* OutNear)
	{
		FMemory::Memzero(OutNear, NumColours * sizeof(float));
		const int32 Step = FMath::Max(1, Width / 100);
		int32 Count = 0;
		for (int32 Y = Height * 15 / 100; Y < Height * 97 / 100; Y += Step)
		{
			for (int32 X = Width * 36 / 100; X < Width * 64 / 100 && (Y < Height * 51 / 100 || Y > Height * 64 / 100); X += Step)
			{
				AddNear(FLinearColor::FromSRGBColor(Pixels[Y * Width + X]), OutNear);
				++Count;
			}
		}
		for (int32 k = 0; k < NumColours; ++k)
		{
			OutNear[k] /= FMath::Max(1, Count);
		}
	}

	/** In the layout of the kit textures, 1024 x 1024 with the origin at the top left (stage-b3-player-assets.md in the wiki) */
	static TArray<uint8> DrawKit(int32 Colour)
	{
		constexpr int32 Size = 1024;
		const auto ToVector = [](const FColor& C) { return FVector3f(C.R, C.G, C.B); };
		const FVector3f Shirt = ToVector(Shirts[Colour]);
		const FVector3f Black(24.0f, 24.0f, 27.0f);
		const FVector3f Trim = Colour == 0 ? FVector3f(50.0f, 50.0f, 56.0f) : FVector3f(20.0f, 20.0f, 23.0f);
		const FVector3f Pale(178.0f, 178.0f, 184.0f);
		// 1 inside, 0 outside, soft over one pixel
		const auto Inside = [](float Distance) { return FMath::Clamp(0.5f - Distance, 0.0f, 1.0f); };
		TArray<uint8> Out;
		Out.SetNumUninitialized(Size * Size * 4);
		for (int32 Row = 0; Row < Size; ++Row)
		{
			for (int32 Col = 0; Col < Size; ++Col)
			{
				const float X = Col + 0.5f - 512.0f;
				const float Y = Row + 0.5f;
				const float Aside = FMath::Abs(X);
				FVector3f C;
				if ((Y > 780.0f && Aside > 176.0f) || (Y > 430.0f && Y < 700.0f && Aside > 270.0f))		// shorts, socks
				{
					C = Black;
				}
				else
				{
					C = Shirt * (1.0f + 0.015f * FMath::Sin((X + Y) * 0.45f) * FMath::Sin((X - Y) * 0.07f));	// a pattern in the cloth, seen from close by
					const bool bFront = Y > 640.0f;
					const float Collar = Inside(FMath::Sqrt(X * X + FMath::Square(Y - 595.0f)) - 58.0f);
					const float Cuffs = Y > 400.0f && Y < 730.0f ? Inside(240.0f - Aside) : 0.0f;
					float Lines = 0.0f;
					if (Aside < 154.0f && (bFront ? Y > 716.0f : Y < 480.0f))		// down both sides
					{
						Lines = Inside(FMath::Abs(Aside - 143.0f) - 2.0f);
					}
					else if (bFront)		// and up to the shoulders. Above row 656 the bodies repeat that row, so the line arrives there upright.
					{
						const float Up = FMath::Clamp((716.0f - Y) / 62.0f, 0.0f, 1.0f);
						const float Place = 143.0f - 55.0f * Up * (2.0f - Up);
						const float Slope = 110.0f * (1.0f - Up) / 62.0f;
						Lines = Inside(FMath::Abs(Aside - Place) / FMath::Sqrt(1.0f + Slope * Slope) - 2.0f);
					}
					C = FMath::Lerp(C, Pale, Lines);
					C = FMath::Lerp(C, Trim, FMath::Max(Collar, Cuffs));
					// A badge on his left chest: a shield with a ball, 5.5 cm wide. Invented.
					const FVector2f B(X - 62.0f, Y - 692.0f);
					if (FMath::Abs(B.X) < 24.0f && FMath::Abs(B.Y) < 28.0f)
					{
						const auto Shield = [&B](float Half)
						{
							const float Low = B.Y > 2.0f ? FVector2f(B.X, (B.Y - 2.0f) * 0.8f).Size() - Half : FMath::Abs(B.X) - Half;
							return FMath::Max(Low, -B.Y - Half - 1.0f);
						};
						C = FMath::Lerp(C, FVector3f(236.0f, 236.0f, 238.0f), Inside(Shield(17.0f)));
						C = FMath::Lerp(C, FVector3f(24.0f, 34.0f, 78.0f), Inside(Shield(14.0f)));
						const float FromBall = (B - FVector2f(0.0f, -1.0f)).Size();
						C = FMath::Lerp(C, FVector3f(236.0f, 236.0f, 238.0f), Inside(FMath::Max(FromBall - 8.0f, 3.2f - FromBall)));
					}
				}
				uint8* Pixel = &Out[4 * (Row * Size + Col)];
				Pixel[0] = static_cast<uint8>(FMath::Clamp(C.Z + 0.5f, 0.0f, 255.0f));
				Pixel[1] = static_cast<uint8>(FMath::Clamp(C.Y + 0.5f, 0.0f, 255.0f));
				Pixel[2] = static_cast<uint8>(FMath::Clamp(C.X + 0.5f, 0.0f, 255.0f));
				Pixel[3] = 255;
			}
		}
		return Out;
	}

	// Distances in cm. 45 to 55 cm of stick with a cloth of about 40 x 38, as in the match photos
	static FFlag::FSize HandFlag()
	{
		FFlag::FSize Size;
		Size.Pole = 52.0f;
		Size.PoleRadius = 0.8f;
		Size.ClothLong = 40.0f;
		Size.ClothHigh = 38.0f;
		return Size;
	}
	constexpr double BehindHandCm = 5.0;		// of the stick
	constexpr double FlagRadius = 75.0;			// around the middle of the stick, with the cloth and one picture of camera movement
	constexpr double ClosePixels = 200.0;		// smaller flags get coarser cloth

	/** One hand closed around a stick */
	struct FGrip
	{
		TArray<int32> Bones;
		TArray<FTransform> Closed, Open;		// seen from the parent bone
		int32 Hand = INDEX_NONE;
		FVector At = FVector::ZeroVector;		// middle of the fist and the way of the stick, seen from the hand bone
		FVector Along = FVector::ForwardVector;
	};

	static FTransform AtRest(const FReferenceSkeleton& Rig, int32 Bone)
	{
		FTransform T = FTransform::Identity;
		for (; Bone != INDEX_NONE; Bone = Rig.GetParentIndex(Bone))
		{
			T = T * Rig.GetRefBonePose()[Bone];
		}
		return T;
	}

	static bool MakeGrip(const USkinnedAsset& Body, bool bLeft, FGrip& Out)
	{
		const FReferenceSkeleton& Rig = Body.GetRefSkeleton();
		const auto Find = [&Rig, bLeft](const FString& Name) { return Rig.FindBoneIndex(FName(Name + (bLeft ? TEXT("_l") : TEXT("_r")))); };
		Out = FGrip();
		const int32 Hand = Find(TEXT("hand"));
		static const TCHAR* const Fingers[5] = { TEXT("index"), TEXT("middle"), TEXT("ring"), TEXT("pinky"), TEXT("thumb") };
		enum { Index = 0, Middle = 3, Pinky = 9, Thumb = 12 };		// first joints
		int32 Bones[15];
		FVector Joint[15];
		for (int32 k = 0; k < 15; ++k)
		{
			Bones[k] = Find(FString::Printf(TEXT("%s_0%d"), Fingers[k / 3], k % 3 + 1));
			if (Hand == INDEX_NONE || Bones[k] == INDEX_NONE)
			{
				return false;
			}
			Joint[k] = AtRest(Rig, Bones[k]).GetLocation();
		}
		const FTransform HandAtRest = AtRest(Rig, Hand);
		FVector Along = (Joint[Middle] - HandAtRest.GetLocation()).GetSafeNormal();
		FVector ToThumb = FVector::VectorPlaneProject(Joint[Index] - Joint[Pinky], Along).GetSafeNormal();
		FVector Palm = FVector::CrossProduct(Along, ToThumb);
		Palm *= FVector::DotProduct(Palm, Joint[Thumb + 2] - Joint[Index]) < 0.0 ? -1.0 : 1.0;		// at rest the thumb is on the side of the palm

		// From the bones to the joints of the skin, and the hand as the skin has it
		const FString Name = Body.GetName();
		const int32 Type = Name.Find(TEXT("_BT"));
		if (Type != INDEX_NONE && Type + 3 < Name.Len() && Name[Type + 3] >= TEXT('0') && Name[Type + 3] <= TEXT('4'))
		{
			const auto& Off = FingerJointsMm[Name[Type + 3] - TEXT('0') + (Name.Contains(TEXT("Female")) ? 5 : 0)];
			for (int32 k = 0; k < 15; ++k)
			{
				Joint[k] += 0.1 * (Off[k][0] * Along + Off[k][1] * ToThumb + Off[k][2] * Palm);
			}
			ToThumb = (Joint[Index] - Joint[Pinky]).GetSafeNormal();
			Along = FVector::VectorPlaneProject(Joint[Middle] - HandAtRest.GetLocation(), ToThumb).GetSafeNormal();
			const FVector Across = FVector::CrossProduct(Along, ToThumb);
			Palm = FVector::DotProduct(Across, Palm) < 0.0 ? -Across : Across;
		}

		const auto Turn = [&](int32 k, const FQuat& By)
		{
			const FTransform Around(By, Joint[k] - By.RotateVector(Joint[k]));
			Out.Bones.Add(Bones[k]);
			Out.Open.Add(Rig.GetRefBonePose()[Bones[k]]);
			Out.Closed.Add(AtRest(Rig, Bones[k]) * Around * AtRest(Rig, Rig.GetParentIndex(Bones[k])).Inverse());
		};
		const auto Angle = [](const FVector& From, const FVector& To, const FVector& Axis)		// degrees around Axis
		{
			return FMath::RadiansToDegrees(FMath::Atan2(FVector::DotProduct(FVector::CrossProduct(From, To), Axis), FVector::DotProduct(From, To)));
		};
		// How far each joint of a closed hand is bent. The hand at rest is bent already, by 0 to 30 degrees.
		constexpr double Knuckle = 68.0, SecondJoint = 92.0, LastJoint = 35.0;
		for (int32 f = 0; f < Thumb; f += 3)
		{
			const FVector First = (Joint[f + 1] - Joint[f]).GetSafeNormal();
			const FVector Second = (Joint[f + 2] - Joint[f + 1]).GetSafeNormal();
			const FVector Axis = FVector::CrossProduct(First, Palm).GetSafeNormal();
			Turn(f, FQuat(Axis, FMath::DegreesToRadians(Knuckle - Angle(FVector::VectorPlaneProject(Along, Axis), First, Axis))));
			Turn(f + 1, FQuat(Axis, FMath::DegreesToRadians(SecondJoint - Angle(First, Second, Axis))));
			Turn(f + 2, FQuat(Axis, FMath::DegreesToRadians(LastJoint)));
		}
		// The thumb goes across the bent forefinger, and its last joints bend around it
		const FVector Way = Joint[Thumb + 2] - Joint[Thumb];
		const FVector Over = 0.5 * (Joint[Index] + Joint[Middle]) + 5.0 * Palm;
		FQuat Aim = FQuat::FindBetweenVectors(Way, Over - Joint[Thumb]);
		if (Aim.GetAngle() > FMath::DegreesToRadians(60.0))
		{
			Aim = FQuat(Aim.GetRotationAxis(), FMath::DegreesToRadians(60.0));
		}
		const FVector ThumbAxis = Aim.UnrotateVector(FVector::CrossProduct(Aim.RotateVector(Way), -0.4 * Palm - Along).GetSafeNormal());
		Turn(Thumb, Aim);
		Turn(Thumb + 1, FQuat(ThumbAxis, FMath::DegreesToRadians(15.0)));
		Turn(Thumb + 2, FQuat(ThumbAxis, FMath::DegreesToRadians(25.0)));

		Out.Hand = Hand;
		Out.At = HandAtRest.InverseTransformPosition(0.5 * (Joint[Index] + Joint[Pinky]) + 0.2 * Along + 3.3 * Palm);
		Out.Along = HandAtRest.InverseTransformVectorNoScale((0.71 * Along + 0.69 * ToThumb + 0.14 * Palm).GetSafeNormal());	// as FM27's own bone for things in the hand
		return true;
	}
}

struct AFM27LiveBridgeActor::FFM27Officials
{
	// Kit
	float Near[4][FM27Officials::NumColours] = {};		// of the teams' kits: home, home goalkeeper, away, away goalkeeper
	bool bKitsKnown = false;
	int32 Colour = INDEX_NONE;
	TWeakObjectPtr<UMaterialInstanceDynamic> Dressed;	// the material that has the kit

	// Flags
	struct FInHand
	{
		FFlag Flag;
		TArray<float> Drawn;
		TArray<FM27GoalNet::FLimb> Limbs;
		FM27Officials::FGrip Grip;
		TWeakObjectPtr<UFM27PoseableMeshComponent> Person;
		const void* Rig = nullptr;		// the mesh the grip was made for, only compared
		bool bLeft = true;
		bool bDrawnLast = false;
		explicit FInHand(float Phase) : Flag(Phase, FM27Officials::HandFlag()) {}
	};
	FInHand Hands[2] = { FInHand(0.4f), FInHand(2.3f) };
	double LastMatchTime = -1.0;
	bool bNoFlags = false;				// the material is missing
};

void AFM27LiveBridgeActor::FFM27OfficialsDelete::operator()(FFM27Officials* Data) const
{
	delete Data;
}

/** For each kit of the match, 0 to 3 as in KitShirtMats */
void AFM27LiveBridgeActor::NoteKitForOfficials(int32 Pair, const UTexture2D* Kit, const FLinearColor& Shirt)
{
	if (!Officials)
	{
		Officials = TUniquePtr<FFM27Officials, FFM27OfficialsDelete>(new FFM27Officials());
	}
	float* Near = Officials->Near[Pair];
	if (const FKitPrintPlaces* Places = Kit ? KitPrintPlaces.Find(Kit) : nullptr)
	{
		FMemory::Memcpy(Near, Places->NearOfficials, sizeof(Officials->Near[Pair]));
	}
	else
	{
		FMemory::Memzero(Near, sizeof(Officials->Near[Pair]));
		FM27Officials::AddNear(Shirt, Near);
	}
	Officials->bKitsKnown = true;
}

/** Once per picture. Draws a kit only when the colour changes. */
void AFM27LiveBridgeActor::UpdateOfficialsKit()
{
	using namespace FM27Officials;
	UMaterialInstanceDynamic* Kit = KitShirtMats.IsValidIndex(4) ? KitShirtMats[4].Get() : nullptr;
	if (!Officials || !Officials->bKitsKnown || !Kit)
	{
		return;
	}
	const int32 Wanted = CVarFM27OfficialsKit.GetValueOnGameThread();
	int32 Colour = Wanted <= 0 ? INDEX_NONE : FMath::Min(Wanted - 2, NumColours - 1);
	if (Wanted == 1)
	{
		float Least = TNumericLimits<float>::Max();
		for (int32 k = 0; k < NumColours; ++k)
		{
			const auto& Near = Officials->Near;
			const float Taken = Near[0][k] + Near[2][k] + KeeperCounts * (Near[1][k] + Near[3][k]) + Rarer[k];
			if (Taken < Least)
			{
				Least = Taken;
				Colour = k;
			}
		}
	}
	if (Colour == Officials->Colour && Officials->Dressed == Kit)
	{
		return;
	}
	if (Colour != INDEX_NONE && (Colour != Officials->Colour || !OfficialsKit))
	{
		OfficialsKit = FM27MakeKitTexture(DrawKit(Colour), 1024, 1024);
	}
	Officials->Colour = Colour;
	Officials->Dressed = Kit;
	for (UMaterialInstanceDynamic* Part : { Kit, KitShortsMats.IsValidIndex(4) ? KitShortsMats[4].Get() : nullptr })
	{
		if (Part)
		{
			if (Colour != INDEX_NONE && OfficialsKit)
			{
				Part->SetTextureParameterValue(TEXT("KitTexture"), OfficialsKit);
			}
			Part->SetScalarParameterValue(TEXT("UseKitTexture"), Colour != INDEX_NONE && OfficialsKit ? 1.0f : 0.0f);
		}
	}
	UE_LOG(LogFM27LiveBridge, Log, TEXT("[Officials] kit: %s"), Colour == INDEX_NONE ? TEXT("plain") : Names[Colour]);
}

/** Once per picture, after everybody has his pose */
void AFM27LiveBridgeActor::UpdateOfficialsFlags()
{
	using namespace FM27Officials;
	if (!Officials || Officials->bNoFlags)
	{
		return;
	}
	FFM27Officials& O = *Officials;
	const bool bWanted = CVarFM27OfficialsFlags.GetValueOnGameThread() != 0;
	if (bWanted && OfficialsParts.Num() == 0)
	{
		UMaterialInterface* Base = LoadObject<UMaterialInterface>(nullptr, TEXT("/FM27LiveBridge/M_CornerFlag.M_CornerFlag"));
		UStaticMesh* Mesh = Base ? FM27ClothFlag::BuildMesh(this, HandFlag(), FVector(130.0, 130.0, 60.0)) : nullptr;
		if (!Mesh)
		{
			O.bNoFlags = true;		// InitializeCornerFlags has said so already
			return;
		}
		for (int32 f = 0; f < 2; ++f)
		{
			UMaterialInstanceDynamic* Mid = UMaterialInstanceDynamic::Create(Base, this);
			Mid->SetVectorParameterValue(TEXT("ClothColor"), FLinearColor(0.92f, 0.15f, 0.012f, 1.0f));
			Mid->SetVectorParameterValue(TEXT("SecondColor"), FLinearColor(0.80f, 0.78f, 0.03f, 2.0f));		// in quarters
			Mid->SetVectorParameterValue(TEXT("PoleColor"), FLinearColor(0.02f, 0.02f, 0.022f, 1.0f));
			OfficialsFlagShapes.Add(FM27ClothFlag::MakeShape(FString::Printf(TEXT("T_FM27_HandFlagShape%d"), f), Mid));
			UStaticMeshComponent* Part = NewObject<UStaticMeshComponent>(this, NAME_None, RF_Transient);
			Part->SetMobility(EComponentMobility::Movable);
			Part->SetStaticMesh(Mesh);
			Part->bIgnoreInstanceForTextureStreaming = true;	// made at run time, the texture streaming of a packaged program has no numbers for it
			Part->SetMaterial(0, Mid);
			Part->SetCollisionEnabled(ECollisionEnabled::NoCollision);
			Part->SetHiddenInGame(true);
			Part->bVisibleInRayTracing = false;		// rays would hit the flat flag of the mesh
			Part->RegisterComponent();
			OfficialsParts.Add(Part);
		}
	}
	const double MatchTime = GetDrawnMatchTime();
	const double Dt = MatchTime - O.LastMatchTime;
	const bool bJump = Dt < -0.02 || Dt > 0.6;
	O.LastMatchTime = bJump || Dt > 0.0 ? MatchTime : O.LastMatchTime;
	const FVector Air = GetClothWind();
	const FPoint Wind = { static_cast<float>(Air.X), static_cast<float>(Air.Y), 0.0f };
	const auto ToPoint = [](const FVector& P) { return FPoint{ static_cast<float>(P.X), static_cast<float>(P.Y), static_cast<float>(P.Z) }; };

	int32 From = 0;
	for (int32 f = 0; f < OfficialsParts.Num(); ++f)
	{
		FFM27Officials::FInHand& H = O.Hands[f];
		UStaticMeshComponent* Part = OfficialsParts[f];
		UFM27PoseableMeshComponent* Person = nullptr;
		int32 Who = INDEX_NONE;
		for (; bWanted && !Person && From < EntityPoseComps.Num(); ++From)
		{
			if (EntityKinds[From] == EFM27EntityKindCode::AssistantReferee && EntityActors.IsValidIndex(From) && IsValid(EntityActors[From]) && !EntityActors[From]->IsHidden()
				&& IsValid(EntityPoseComps[From]) && EntityPoseComps[From]->GetSkinnedAsset())
			{
				Person = EntityPoseComps[From];
				Who = From;
			}
		}
		const FVector Feet = Person ? EntityActors[Who]->GetActorLocation() : FVector::ZeroVector;
		const bool bLeft = FMath::Abs(Feet.Y) > 500.0 ? Feet.Y < 0.0 : H.bLeft;
		const bool bOther = H.Person != Person || H.Rig != (Person ? Person->GetSkinnedAsset() : nullptr) || H.bLeft != bLeft;
		if (bOther)
		{
			UFM27PoseableMeshComponent* Before = H.Person.Get();
			if (Before && Before->GetSkinnedAsset() == H.Rig && H.Grip.Bones.Num() > 0)
			{
				Before->ApplyMappedLocalTransforms(H.Grip.Bones.GetData(), H.Grip.Open.GetData(), H.Grip.Bones.Num());
			}
			H.Person = Person;
			H.Rig = Person ? Person->GetSkinnedAsset() : nullptr;
			H.bLeft = bLeft;
			H.bDrawnLast = false;
			if (!Person || !MakeGrip(*Person->GetSkinnedAsset(), bLeft, H.Grip))
			{
				H.Grip = FGrip();
			}
		}
		if (!Person || H.Grip.Hand == INDEX_NONE)
		{
			if (!Part->bHiddenInGame)
			{
				Part->SetHiddenInGame(true);
			}
			continue;
		}
		// The match data has no fingers, so they stay closed until the body gets its rest pose again
		const TArray<FTransform>& Now = Person->GetBoneSpaceTransforms();
		if (Now.IsValidIndex(H.Grip.Bones[0]) && !Now[H.Grip.Bones[0]].Equals(H.Grip.Closed[0], 1.0e-4))
		{
			Person->ApplyMappedLocalTransforms(H.Grip.Bones.GetData(), H.Grip.Closed.GetData(), H.Grip.Bones.Num());
		}
		const FTransform Hand = Person->GetBoneTransform(H.Grip.Hand);
		const FVector Way = Hand.TransformVectorNoScale(H.Grip.Along);
		const FVector Fist = Hand.TransformPosition(H.Grip.At);
		const FVector Foot = Fist - Way * BehindHandCm;
		const FVector Top = Foot + Way * static_cast<double>(HandFlag().Pole);
		const FVector Middle = 0.5 * (Foot + Top);
		double Pixels = 0.0;
		const bool bSeen = IsInPicture(Middle, FlagRadius, Pixels);

		// His own trunk and legs, and the arm without the flag
		CollectLimbs(Feet, FVector2D(1.0, 1.0), ToPoint, H.Limbs);
		H.Limbs.RemoveAllSwap([Who, bLeft](const FM27GoalNet::FLimb& L)
		{
			const int32 k = L.Id - Who * 32;
			return k < 0 || k >= 32 || (bLeft ? k == 2 || k == 3 : k == 4 || k == 5);
		});
		const bool bCut = bOther || bJump || (bSeen && !H.bDrawnLast);
		H.Flag.StepHeld(static_cast<float>(FMath::Clamp(bJump ? 0.0 : Dt, 0.0, 0.25)), bCut, !bSeen ? FFlag::ELook::Unseen : Pixels < ClosePixels ? FFlag::ELook::Small : FFlag::ELook::Close,
			ToPoint(Foot), ToPoint(Top), Wind, H.Limbs.GetData(), H.Limbs.Num());
		if (Part->bHiddenInGame == bSeen)
		{
			Part->SetHiddenInGame(!bSeen);		// outside the picture it keeps an old shape
		}
		if (bSeen)
		{
			const FVector Origin = Middle - FVector(0.0, 0.0, 0.5 * FM27CornerFlag::PoleCm);
			Part->SetWorldLocation(Origin);
			FM27ClothFlag::UploadShape(OfficialsFlagShapes[f], H.Flag, H.Drawn, ToPoint(Origin), bCut);
		}
		H.bDrawnLast = bSeen;
	}
}

void AFM27LiveBridgeActor::DestroyOfficials()
{
	for (UStaticMeshComponent* Part : OfficialsParts)
	{
		if (IsValid(Part))
		{
			Part->DestroyComponent();
		}
	}
	OfficialsParts.Empty();
	OfficialsFlagShapes.Empty();
	OfficialsKit = nullptr;
	Officials.Reset();
}
