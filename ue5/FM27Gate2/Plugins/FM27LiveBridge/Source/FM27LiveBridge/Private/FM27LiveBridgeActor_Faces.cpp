// Faces of players without a face pack head. The choice of face is in FM27FaceLooks.h.
#include "FM27LiveBridgeActorInternal.h"
#include "FM27FaceLooks.h"
#include "FM27Officials.h"

using namespace FM27BridgeInternal;

UMaterialInterface* AFM27LiveBridgeActor::LoadOwnFaceSkin(const FString& Name)
{
	const FName Key(*Name);
	if (const TObjectPtr<UMaterialInterface>* Found = OwnFaceSkins.Find(Key))
	{
		return *Found;
	}
	UMaterialInterface* Skin = LoadObject<UMaterialInterface>(nullptr, *FString::Printf(TEXT("/Game/Gate3/Faces/MI_Face_%s.MI_Face_%s"), *Name, *Name));
	if (!Skin)
	{
		UE_LOG(LogTemp, Warning, TEXT("FM27LiveBridge: face %s is missing (run run_look.py --faces); the plain skin is used."), *Name);
	}
	OwnFaceSkins.Add(Key, Skin);
	return Skin;
}

UMaterialInstanceDynamic* AFM27LiveBridgeActor::GetEntityHeadSkin(int32 EntityIdx) const
{
	if (EntityOwnFaceMats.IsValidIndex(EntityIdx) && EntityOwnFaceMats[EntityIdx])
	{
		return EntityOwnFaceMats[EntityIdx];
	}
	return EntitySkinMats.IsValidIndex(EntityIdx) ? EntitySkinMats[EntityIdx].Get() : nullptr;
}

void AFM27LiveBridgeActor::ClearEntityOwnFace(int32 EntityIdx)
{
	if (EntityOwnFaceMats.IsValidIndex(EntityIdx))
	{
		EntityOwnFaceMats[EntityIdx] = nullptr;
	}
}

void AFM27LiveBridgeActor::ApplyEntityOwnFace(int32 EntityIdx, const FFM27EntityDescriptor& Desc, const FFM27EntityAppearance& App, bool bIsFemale)
{
	UMaterialInstanceDynamic* BodyMid = EntitySkinMats.IsValidIndex(EntityIdx) ? EntitySkinMats[EntityIdx] : nullptr;
	UMaterialInterface* Skin = BodyMid ? LoadOwnFaceSkin(FM27Face::PickFace(App, bIsFemale, FM27Officials::LooksId(Desc.UniqueId, EntityIdx, EntityLastUniqueIds[0]))) : nullptr;
	if (!Skin)
	{
		ClearEntityOwnFace(EntityIdx);	// not imported: the head keeps the plain body skin
	}
	else
	{
		EntityOwnFaceMats.SetNum(FM27_MAX_ENTITIES);
		TObjectPtr<UMaterialInstanceDynamic>& Mid = EntityOwnFaceMats[EntityIdx];
		if (!Mid || Mid->Parent != Skin)
		{
			Mid = UMaterialInstanceDynamic::Create(Skin, this);
			// Wetness and sweat are pushed while the match runs; start from what the body has now.
			for (const TCHAR* Name : { TEXT("Roughness"), TEXT("Specular"), TEXT("SweatLevel") })
			{
				float Value = 0.0f;
				if (BodyMid->GetScalarParameterValue(FMaterialParameterInfo(Name), Value))
				{
					Mid->SetScalarParameterValue(Name, Value);
				}
			}
		}
		FLinearColor Tone;
		if (BodyMid->GetVectorParameterValue(FMaterialParameterInfo(TEXT("SkinColor")), Tone))
		{
			Mid->SetVectorParameterValue(TEXT("SkinColor"), Tone);
		}
	}
	// The Neck slot follows in ApplyBodyNeckMaterial.
	UFM27PoseableMeshComponent* PoseComp = EntityPoseComps.IsValidIndex(EntityIdx) ? EntityPoseComps[EntityIdx] : nullptr;
	const int32 HeadSlot = FindBodySlotExact(PoseComp, TEXT("Head"));
	UMaterialInstanceDynamic* HeadMid = GetEntityHeadSkin(EntityIdx);
	if (HeadSlot != INDEX_NONE && HeadMid)
	{
		PoseComp->SetMaterial(HeadSlot, HeadMid);
	}
}
