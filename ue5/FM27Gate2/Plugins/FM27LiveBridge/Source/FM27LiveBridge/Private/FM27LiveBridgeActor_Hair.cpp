// Hair, beards and eyebrows of players without a face pack head. The choice of style is in FM27HairStyles.h.
#include "FM27LiveBridgeActorInternal.h"
#include "FM27HairStyles.h"
#include "FM27Officials.h"
#include "Misc/PackageName.h"

UStaticMesh* AFM27LiveBridgeActor::LoadHairStyleMesh(const TCHAR* Style)
{
	const FName Key(Style);
	if (const TObjectPtr<UStaticMesh>* Found = HairStyleMeshes.Find(Key))
	{
		return *Found;
	}
	UStaticMesh* Mesh = LoadObject<UStaticMesh>(nullptr, *FString::Printf(TEXT("/Game/Gate3/Hair/SM_Hair_%s.SM_Hair_%s"), Style, Style));
	if (!Mesh)
	{
		UE_LOG(LogTemp, Warning, TEXT("FM27LiveBridge: hair style %s is missing (run prepare_hair_styles.py, then run_look.py --hair)."), Style);
	}
	HairStyleMeshes.Add(Key, Mesh);
	return Mesh;
}

UTexture2D* AFM27LiveBridgeActor::LoadHairPaint(const TCHAR* Name)
{
	const TCHAR* Wanted = Name ? Name : TEXT("None");
	const FName Key(Wanted);
	if (const TObjectPtr<UTexture2D>* Found = HairPaintTextures.Find(Key))
	{
		return *Found;
	}
	UTexture2D* Tex = LoadObject<UTexture2D>(nullptr, *FString::Printf(TEXT("/Game/Gate3/Hair/T_Paint_%s.T_Paint_%s"), Wanted, Wanted));
	HairPaintTextures.Add(Key, Tex);
	return Tex;
}

void AFM27LiveBridgeActor::SetHairPart(UStaticMeshComponent* Comp, TObjectPtr<UMaterialInstanceDynamic>& Mid, UStaticMesh* Mesh, const FVector& Location, double Scale, const FLinearColor& Colour)
{
	if (!Comp)
	{
		return;
	}
	if (!Mesh)
	{
		Comp->SetVisibility(false, false);
		return;
	}
	UMaterialInterface* Parent = Mesh->GetMaterial(0);
	if (!Parent)
	{
		Comp->SetVisibility(false, false);	// an imported mesh without its hair material
		return;
	}
	if (Comp->GetStaticMesh() != Mesh)
	{
		Comp->SetStaticMesh(Mesh);
	}
	if (!Mid || Mid->Parent != Parent)
	{
		Mid = UMaterialInstanceDynamic::Create(Parent, this);
	}
	// The card pictures are grey, about half bright on average, so the tint is twice the colour.
	Mid->SetVectorParameterValue(TEXT("HairTint"), Colour * 2.0f);
	Comp->SetMaterial(0, Mid);
	Comp->SetRelativeLocation(Location);
	Comp->SetRelativeScale3D(FVector(Scale));
	Comp->SetVisibility(true, false);
}

void AFM27LiveBridgeActor::ClearEntityOwnHair(int32 EntityIdx)
{
	if (EntityBeardComps.IsValidIndex(EntityIdx) && EntityBeardComps[EntityIdx])
	{
		EntityBeardComps[EntityIdx]->SetVisibility(false, false);
	}
	// The body's neck shares the head's material and layout: without this a face pack head gets stubble on the neck.
	if (UMaterialInstanceDynamic* SkinMid = GetEntityHeadSkin(EntityIdx))
	{
		if (UTexture2D* None = LoadHairPaint(nullptr))
		{
			for (const TCHAR* Slot : { TEXT("HairPaint"), TEXT("FacialPaint"), TEXT("BrowPaint") })
			{
				SkinMid->SetTextureParameterValue(Slot, None);
			}
		}
	}
}

bool AFM27LiveBridgeActor::ApplyEntityOwnHair(int32 EntityIdx, const FFM27EntityDescriptor& Desc, const FFM27EntityAppearance& App, bool bIsFemale, const FLinearColor& Colour)
{
	UStaticMeshComponent* HairComp = EntityFallbackHairComps.IsValidIndex(EntityIdx) ? EntityFallbackHairComps[EntityIdx] : nullptr;
	UMaterialInstanceDynamic* SkinMid = GetEntityHeadSkin(EntityIdx);
	const FM27Hair::FLook Look = FM27Hair::PickLook(App, bIsFemale, Desc.Kind == EFM27EntityKindCode::Manager, FM27Officials::LooksId(Desc.UniqueId, EntityIdx, EntityLastUniqueIds[0]));
	UStaticMesh* HairMesh = Look.Hair ? LoadHairStyleMesh(Look.Hair) : nullptr;
	if (!HairComp || !SkinMid || (Look.Hair && !HairMesh) || !LoadHairPaint(Look.BrowPaint))
	{
		return false;	// the pack is not imported: the three old styles still work
	}

	EntityStyleMats.SetNum(FM27_MAX_ENTITIES);
	EntityBeardMats.SetNum(FM27_MAX_ENTITIES);
	EntityBeardComps.SetNum(FM27_MAX_ENTITIES);
	const int32 BodyType = EntityIdx < static_cast<int32>(FM27_MAX_ENTITIES) ? FMath::Clamp(static_cast<int32>(EntityBodyType[EntityIdx]), 0, 4) : 2;
	const FM27Hair::FPlace& Place = FM27Hair::GPlace[bIsFemale ? 1 : 0][BodyType];
	const FVector Location(0.0, Place.Y, Place.Z);
	SetHairPart(HairComp, EntityStyleMats[EntityIdx], HairMesh, Location, Place.Scale, Colour);

	UStaticMesh* BeardMesh = Look.Beard ? LoadHairStyleMesh(Look.Beard) : nullptr;
	if (BeardMesh && !EntityBeardComps[EntityIdx])
	{
		UStaticMeshComponent* Comp = NewObject<UStaticMeshComponent>(HairComp->GetOwner(), TEXT("FallbackBeard"));
		Comp->SetupAttachment(HairComp->GetAttachParent());
		Comp->SetCollisionEnabled(ECollisionEnabled::NoCollision);
		Comp->SetCastShadow(false);	// it lies on the skin, and the paint below it already darkens the skin
		Comp->bVisibleInRayTracing = false;
		Comp->RegisterComponent();
		EntityBeardComps[EntityIdx] = Comp;
	}
	SetHairPart(EntityBeardComps[EntityIdx], EntityBeardMats[EntityIdx], BeardMesh, Location, Place.Scale, Colour);

	// A paint missing from a half-imported pack falls back to no paint, not to the material's default texture.
	const auto Paint = [this](const TCHAR* Name) { UTexture2D* Tex = LoadHairPaint(Name); return Tex ? Tex : LoadHairPaint(nullptr); };
	SkinMid->SetTextureParameterValue(TEXT("HairPaint"), Paint(Look.HairPaint));
	SkinMid->SetTextureParameterValue(TEXT("FacialPaint"), Paint(Look.FacialPaint));
	SkinMid->SetTextureParameterValue(TEXT("BrowPaint"), Paint(Look.BrowPaint));
	SkinMid->SetVectorParameterValue(TEXT("HairPaintColor"), Colour);
	return true;
}
