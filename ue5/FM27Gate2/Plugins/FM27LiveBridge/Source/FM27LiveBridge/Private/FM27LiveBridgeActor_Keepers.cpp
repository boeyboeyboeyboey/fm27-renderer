#include "FM27LiveBridgeActor.h"

#include "Components/SkeletalMeshComponent.h"
#include "Engine/SkeletalMesh.h"
#include "Materials/MaterialInstanceDynamic.h"
#include "Misc/PackageName.h"

#include "FM27LiveBridgeModule.h"
#include "FM27PoseableMeshComponent.h"

// ============================================================================
// Goalkeepers: gloves and long sleeves, one mesh that follows the bones of the body (prepare_keeper_gloves.py makes it from the body's own
// hands and arms). FM27 does not send the design of the gloves or the length of the sleeves yet, so every keeper gets long sleeves in the
// colours of the kit and a design that stays the same for the same person.
// ============================================================================

static TAutoConsoleVariable<int32> CVarFM27KeeperGloves(
	TEXT("r.FM27.KeeperGloves"), 1,
	TEXT("1 = goalkeepers wear gloves, 0 = bare hands."));

static TAutoConsoleVariable<int32> CVarFM27KeeperSleeves(
	TEXT("r.FM27.KeeperSleeves"), 1,
	TEXT("1 = goalkeepers wear long sleeves, 0 = short ones like the other players."));

static TAutoConsoleVariable<int32> CVarFM27KeeperGloveDesign(
	TEXT("r.FM27.KeeperGloveDesign"), -1,
	TEXT("0 to 7 = every goalkeeper wears this pair, -1 = each has his own."));

namespace
{
	struct FGloveDesign
	{
		FColor Back, Accent, Palm, Strap;
		float Style;	// 0 pads on the fingers, 1 coloured fingers, 2 stripes over the back of the hand
	};

	// In the spirit of the gloves in 12 match photos of 2025 and 2026, no brand's design
	constexpr int32 NumGloveDesigns = 8;
	const FGloveDesign GloveDesigns[NumGloveDesigns] = {
		{ FColor(238, 238, 234), FColor(150, 156, 164), FColor(232, 228, 214), FColor(24, 24, 26), 0.0f },
		{ FColor(22, 22, 24), FColor(236, 92, 58), FColor(30, 30, 32), FColor(22, 22, 24), 0.0f },
		{ FColor(214, 40, 34), FColor(245, 196, 60), FColor(226, 224, 204), FColor(214, 40, 34), 2.0f },
		{ FColor(240, 240, 238), FColor(70, 176, 214), FColor(236, 234, 224), FColor(240, 240, 238), 1.0f },
		{ FColor(244, 104, 62), FColor(250, 236, 226), FColor(236, 232, 220), FColor(34, 72, 170), 0.0f },
		{ FColor(24, 24, 28), FColor(196, 30, 36), FColor(228, 226, 216), FColor(196, 30, 36), 1.0f },
		{ FColor(206, 232, 52), FColor(120, 150, 34), FColor(234, 232, 220), FColor(26, 30, 32), 2.0f },
		{ FColor(238, 238, 236), FColor(206, 34, 40), FColor(236, 232, 222), FColor(206, 34, 40), 1.0f },
	};
}

/** What the switches ask for as one number: 1 gloves + 2 sleeves + 4 x (design + 1) */
static int32 WantedKeeperParts()
{
	return (CVarFM27KeeperGloves.GetValueOnGameThread() != 0 ? 1 : 0) + (CVarFM27KeeperSleeves.GetValueOnGameThread() != 0 ? 2 : 0)
		+ 4 * (FMath::Clamp(CVarFM27KeeperGloveDesign.GetValueOnGameThread(), -1, NumGloveDesigns - 1) + 1);
}

/** Puts gloves and sleeves on the goalkeepers and takes them off everybody else. After every change of players, kits or bodies. */
void AFM27LiveBridgeActor::UpdateKeeperParts()
{
	KeeperPartsShown = WantedKeeperParts();
	const UWorld* World = GetWorld();
	if (!World || !World->IsGameWorld())
	{
		return;
	}
	if (!KeeperGlovesMaterial)
	{
		KeeperGlovesMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/FM27LiveBridge/M_KeeperGloves.M_KeeperGloves"), nullptr, LOAD_Quiet | LOAD_NoWarn);
	}
	const auto WarnOnce = [](const FString& Missing)
	{
		static TSet<FString> Told;
		if (!Told.Contains(Missing))
		{
			Told.Add(Missing);
			UE_LOG(LogFM27LiveBridge, Warning, TEXT("%s is missing (build_keeper_gloves.py makes it), goalkeepers who need it keep bare hands"), *Missing);
		}
	};
	if (!KeeperGlovesMaterial)
	{
		WarnOnce(TEXT("M_KeeperGloves"));
	}
	EntityKeeperParts.SetNum(EntityPoseComps.Num());
	for (int32 i = 0; i < EntityPoseComps.Num(); ++i)
	{
		UFM27PoseableMeshComponent* Body = EntityPoseComps[i];
		USkeletalMeshComponent* Part = EntityKeeperParts[i];
		USkeletalMesh* Mesh = nullptr;
		if (IsValid(Body) && EntityIsGoalkeeper[i] && (KeeperPartsShown & 3) != 0 && KeeperGlovesMaterial)
		{
			const FString File = FString::Printf(TEXT("SKM_FM27_Keeper_%s_BT%d"), EntityIsFemale[i] ? TEXT("Female") : TEXT("Male"), FMath::Clamp(EntityBodyType[i], 0, 4));
			// Keepers2 also has the layout of the kit picture that r.FM27.KitPrint uses
			FString Name = TEXT("/FM27LiveBridge/Keepers2/") + File;
			if (!FPackageName::DoesPackageExist(Name))
			{
				Name = TEXT("/FM27LiveBridge/Keepers/") + File;
			}
			Mesh = FPackageName::DoesPackageExist(Name) ? LoadObject<USkeletalMesh>(nullptr, *Name) : nullptr;
			if (!Mesh)
			{
				WarnOnce(Name);
			}
		}
		if (!Mesh)
		{
			if (IsValid(Part))
			{
				Part->SetVisibility(false);
			}
			continue;
		}
		if (!IsValid(Part))
		{
			Part = NewObject<USkeletalMeshComponent>(Body->GetOwner(), NAME_None, RF_Transient);
			Part->SetupAttachment(Body);
			Part->SetCastShadow(true);
			Part->SetReceivesDecals(false);
			Part->SetCollisionEnabled(ECollisionEnabled::NoCollision);
			Part->PrimaryComponentTick.bCanEverTick = false;
			Part->bUseAttachParentBound = true;
			Part->RegisterComponent();
			EntityKeeperParts[i] = Part;
		}
		Part->SetSkeletalMeshAsset(Mesh);
		Part->SetLeaderPoseComponent(Body, true);

		const uint32 Seed = static_cast<uint32>(EntityLastUniqueIds[i] > 0 ? EntityLastUniqueIds[i] : i + 17) * 2654435761u;
		const int32 Forced = KeeperPartsShown / 4 - 1;
		const FGloveDesign& Design = GloveDesigns[Forced >= 0 ? Forced : (Seed >> 13) % NumGloveDesigns];
		const int32 KitIdx = EntityLastKitPair[i];
		const TArray<FSkeletalMaterial>& Slots = Mesh->GetMaterials();
		for (int32 Slot = 0; Slot < Slots.Num(); ++Slot)
		{
			const bool bGlove = Slots[Slot].MaterialSlotName == FName(TEXT("Glove"));
			if (bGlove)
			{
				UMaterialInstanceDynamic* Mid = Cast<UMaterialInstanceDynamic>(Part->GetMaterial(Slot));
				if (!Mid || Mid->Parent != KeeperGlovesMaterial)
				{
					Mid = UMaterialInstanceDynamic::Create(KeeperGlovesMaterial, this);
					Part->SetMaterial(Slot, Mid);
				}
				Mid->SetVectorParameterValue(TEXT("Back"), FLinearColor::FromSRGBColor(Design.Back));
				Mid->SetVectorParameterValue(TEXT("Accent"), FLinearColor::FromSRGBColor(Design.Accent));
				Mid->SetVectorParameterValue(TEXT("Palm"), FLinearColor::FromSRGBColor(Design.Palm));
				Mid->SetVectorParameterValue(TEXT("Strap"), FLinearColor::FromSRGBColor(Design.Strap));
				Mid->SetScalarParameterValue(TEXT("Style"), Design.Style);
			}
			else if (KitShirtMats.IsValidIndex(KitIdx) && KitShirtMats[KitIdx])
			{
				Part->SetMaterial(Slot, KitShirtMats[KitIdx]);
			}
			Part->ShowMaterialSection(Slot, INDEX_NONE, (KeeperPartsShown & (bGlove ? 1 : 2)) != 0, 0);
		}
		Part->SetVisibility(true);
		PushPlayerSurfaceCustomData(i, false);
	}
}

/** The sleeves are as wet, muddy and windy as the rest of the kit */
void AFM27LiveBridgeActor::CopySurfaceDataToKeeperPart(int32 EntityIdx)
{
	USkeletalMeshComponent* Part = EntityKeeperParts.IsValidIndex(EntityIdx) ? EntityKeeperParts[EntityIdx] : nullptr;
	if (IsValid(Part) && Part->IsVisible())
	{
		const TArray<float>& Data = EntityPoseComps[EntityIdx]->GetCustomPrimitiveData().Data;
		for (int32 k = 0; k < Data.Num(); ++k)
		{
			Part->SetCustomPrimitiveDataFloat(k, Data[k]);
		}
		Part->SetCustomPrimitiveDataFloat(25, 0.0f);	// no name, and a sleeve does not bend around its own arm (whole_elbow.py)
	}
}

/** Once per picture: the switches can change during a match */
void AFM27LiveBridgeActor::CheckKeeperSwitches()
{
	if (WantedKeeperParts() != KeeperPartsShown && EntityKeeperParts.Num() > 0)
	{
		UpdateKeeperParts();
	}
}
