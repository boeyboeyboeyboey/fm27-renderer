#include "FM27LiveBridgeActor.h"

#include "Components/SkeletalMeshComponent.h"
#include "Engine/SkeletalMesh.h"
#include "Engine/Texture2D.h"
#include "Materials/MaterialInstanceDynamic.h"
#include "Misc/PackageName.h"

#include "FM27LiveBridgeActorInternal.h"
#include "FM27LiveBridgeModule.h"
#include "FM27PoseableMeshComponent.h"

using namespace FM27BridgeInternal;

// ============================================================================
// Football boots: scans of six real pairs (prepare_boots.py, build_boots.py) in several colours, instead of the plain hull that is part of the
// body. One mesh for both feet that follows the bones of the body and always has the same level of detail. A short piece of sock in the kit's
// colours closes the gap between the low collar of a real boot and the end of our socks.
// ============================================================================

static TAutoConsoleVariable<int32> CVarFM27ScanBoots(
	TEXT("r.FM27.ScanBoots"), 1,
	TEXT("1 = scanned football boots, 0 = the plain ones that are part of the body. Can be changed during a match."));

static TAutoConsoleVariable<int32> CVarFM27BootDesign(
	TEXT("r.FM27.BootDesign"), -1,
	TEXT("0 to 22 = everybody wears this pair, -1 = each player has his own."));

namespace
{
	struct FBootDesign
	{
		const TCHAR* Scan;
		float Hue;			// turns the colours, 1 = once around
		float Saturation;
		float Brightness;
		FLinearColor Tint = FLinearColor::White;	// colours white leather, for boots in one bold colour
	};

	// The first is for referees and everybody else who is not a player
	const FBootDesign BootDesigns[] = {
		{ TEXT("Pro11"), 0.0f, 0.0f, 0.55f },
		{ TEXT("F50"), 0.0f, 1.0f, 1.0f },
		{ TEXT("F50"), 0.55f, 1.0f, 1.0f },
		{ TEXT("F50"), 0.0f, 0.0f, 0.03f },
		{ TEXT("Predator"), 0.0f, 1.0f, 1.0f },
		{ TEXT("Predator"), 0.36f, 1.0f, 1.0f },
		{ TEXT("Predator"), 0.60f, 1.0f, 1.0f },
		{ TEXT("Predito"), 0.0f, 1.0f, 1.0f },
		{ TEXT("Predito"), 0.45f, 1.0f, 1.0f },
		{ TEXT("F10"), 0.0f, 1.0f, 1.0f },
		{ TEXT("F10"), 0.68f, 1.0f, 1.0f },
		{ TEXT("F5"), 0.0f, 1.0f, 1.0f },
		{ TEXT("F5"), 0.88f, 1.0f, 1.0f },
		{ TEXT("F5"), 0.32f, 1.0f, 1.0f },
		{ TEXT("Pro11"), 0.0f, 1.0f, 1.0f },
		{ TEXT("Pro11"), 0.72f, 1.0f, 1.0f },
		{ TEXT("Pro11"), 0.0f, 0.0f, 1.0f },
		{ TEXT("F50"), 0.0f, 1.0f, 1.0f, FLinearColor(0.90f, 0.06f, 0.30f) },
		{ TEXT("F50"), 0.0f, 1.0f, 1.0f, FLinearColor(0.85f, 0.07f, 0.03f) },
		{ TEXT("F50"), 0.55f, 1.0f, 1.0f, FLinearColor(0.05f, 0.32f, 0.80f) },
		{ TEXT("Predito"), 0.0f, 0.0f, 1.0f, FLinearColor(0.62f, 0.85f, 0.06f) },
		{ TEXT("Predito"), 0.0f, 0.0f, 1.0f, FLinearColor(0.90f, 0.10f, 0.42f) },
		{ TEXT("Predator"), 0.0f, 0.0f, 1.0f, FLinearColor(0.95f, 0.22f, 0.04f) },
	};
	constexpr int32 NumBootDesigns = UE_ARRAY_COUNT(BootDesigns);

	int32 WantedBoots()
	{
		return CVarFM27ScanBoots.GetValueOnGameThread() == 0 ? 0 : 2 + FMath::Clamp(CVarFM27BootDesign.GetValueOnGameThread(), -1, NumBootDesigns - 1);
	}
}

/** The colours of one design. All players with this pair share it, dirt and wetness of each player come from the body (CopySurfaceDataToBoots). */
UMaterialInstanceDynamic* AFM27LiveBridgeActor::GetBootMaterial(int32 Design)
{
	ScanBootMids.SetNum(NumBootDesigns);
	if (!ScanBootMids[Design] && ScanBootsMaterial)
	{
		const FString Name = FString::Printf(TEXT("T_Boots_%s"), BootDesigns[Design].Scan);
		UTexture2D* Picture = LoadObject<UTexture2D>(nullptr, *FString::Printf(TEXT("/FM27LiveBridge/Boots/%s.%s"), *Name, *Name), nullptr, LOAD_Quiet | LOAD_NoWarn);
		if (!Picture)
		{
			return nullptr;
		}
		UMaterialInstanceDynamic* Mid = UMaterialInstanceDynamic::Create(ScanBootsMaterial, this);
		Mid->SetTextureParameterValue(TEXT("BootPicture"), Picture);
		Mid->SetScalarParameterValue(TEXT("Hue"), BootDesigns[Design].Hue);
		Mid->SetScalarParameterValue(TEXT("Saturation"), BootDesigns[Design].Saturation);
		Mid->SetScalarParameterValue(TEXT("Brightness"), BootDesigns[Design].Brightness);
		Mid->SetVectorParameterValue(TEXT("Tint"), BootDesigns[Design].Tint);
		for (const TCHAR* Same : { TEXT("Roughness"), TEXT("WeatherWetness"), TEXT("PitchSurfaceType") })
		{
			float Value = 0.0f;
			if (PlayerBootsMid && PlayerBootsMid->GetScalarParameterValue(FMaterialParameterInfo(Same), Value))
			{
				Mid->SetScalarParameterValue(Same, Value);
			}
		}
		ScanBootMids[Design] = Mid;
	}
	return ScanBootMids[Design];
}

/** Weather and pitch for all boots, the plain ones and the scans */
void AFM27LiveBridgeActor::SetBootParameter(FName Name, float Value)
{
	if (IsValid(PlayerBootsMid))
	{
		PlayerBootsMid->SetScalarParameterValue(Name, Value);
	}
	for (UMaterialInstanceDynamic* Mid : ScanBootMids)
	{
		if (IsValid(Mid))
		{
			Mid->SetScalarParameterValue(Name, Value);
		}
	}
}

/** Puts the scanned boots on everybody, or shows the plain ones again. After every change of players, kits or bodies. */
void AFM27LiveBridgeActor::UpdateBoots()
{
	BootsShown = WantedBoots();
	const UWorld* World = GetWorld();
	if (!World || !World->IsGameWorld())
	{
		return;
	}
	if (!ScanBootsMaterial && BootsShown > 0)
	{
		ScanBootsMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/FM27LiveBridge/M_Boots.M_Boots"), nullptr, LOAD_Quiet | LOAD_NoWarn);
	}
	EntityBootParts.SetNum(EntityPoseComps.Num());
	for (int32 i = 0; i < EntityPoseComps.Num(); ++i)
	{
		UFM27PoseableMeshComponent* Body = EntityPoseComps[i];
		if (!IsValid(Body))
		{
			continue;
		}
		const int32 PlainSlot = FindBodySlotExact(Body, TEXT("Boots"));
		USkeletalMesh* Mesh = nullptr;
		UMaterialInstanceDynamic* Colours = nullptr;
		if (BootsShown > 0 && PlainSlot != INDEX_NONE)
		{
			const uint32 Seed = static_cast<uint32>(EntityLastUniqueIds[i] > 0 ? EntityLastUniqueIds[i] : i + 17) * 2654435761u;
			const int32 Design = BootsShown > 1 ? BootsShown - 2 : EntityBootStyle[i] > 0.0f ? 1 + static_cast<int32>((Seed >> 11) % (NumBootDesigns - 1)) : 0;
			const FString Name = FString::Printf(TEXT("/FM27LiveBridge/Boots/SKM_FM27_Boots_%s_%s"), BootDesigns[Design].Scan, EntityIsFemale[i] ? TEXT("Female") : TEXT("Male"));
			Colours = GetBootMaterial(Design);
			Mesh = Colours && FPackageName::DoesPackageExist(Name) ? LoadObject<USkeletalMesh>(nullptr, *Name) : nullptr;
			if (!Mesh)
			{
				static bool bTold = false;
				if (!bTold)
				{
					bTold = true;
					UE_LOG(LogFM27LiveBridge, Warning, TEXT("%s or its colours are missing (build_boots.py makes them), players keep the plain boots"), *Name);
				}
			}
		}

		const int32 NumLods = PlainSlot != INDEX_NONE && Body->GetSkinnedAsset() ? Body->GetSkinnedAsset()->GetLODNum() : 0;
		for (int32 Lod = 0; Lod < NumLods; ++Lod)
		{
			Body->ShowMaterialSection(PlainSlot, INDEX_NONE, Mesh == nullptr, Lod);
		}

		USkeletalMeshComponent* Part = EntityBootParts[i];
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
			EntityBootParts[i] = Part;
		}
		Part->SetSkeletalMeshAsset(Mesh);
		Part->SetLeaderPoseComponent(Body, true);		// the leader also passes on its level of detail
		const int32 KitIdx = EntityLastKitPair[i];
		const TArray<FSkeletalMaterial>& Slots = Mesh->GetMaterials();
		for (int32 Slot = 0; Slot < Slots.Num(); ++Slot)
		{
			if (Slots[Slot].MaterialSlotName == FName(TEXT("Boot")))
			{
				Part->SetMaterial(Slot, Colours);
			}
			else if (KitShirtMats.IsValidIndex(KitIdx) && KitShirtMats[KitIdx])
			{
				Part->SetMaterial(Slot, KitShirtMats[KitIdx]);
			}
		}
		Part->SetVisibility(true);
		PushPlayerSurfaceCustomData(i, false);
	}
}

/** The boots are as wet and muddy as the player, the piece of sock as well */
void AFM27LiveBridgeActor::CopySurfaceDataToBoots(int32 EntityIdx)
{
	USkeletalMeshComponent* Part = EntityBootParts.IsValidIndex(EntityIdx) ? EntityBootParts[EntityIdx] : nullptr;
	if (IsValid(Part) && Part->IsVisible())
	{
		const TArray<float>& Data = EntityPoseComps[EntityIdx]->GetCustomPrimitiveData().Data;
		for (int32 k = 0; k < Data.Num(); ++k)
		{
			Part->SetCustomPrimitiveDataFloat(k, Data[k]);
		}
	}
}

/** Once per picture: the switches can change during a match */
void AFM27LiveBridgeActor::CheckBootSwitches()
{
	if (WantedBoots() != BootsShown && EntityBootParts.Num() > 0)
	{
		UpdateBoots();
	}
}
