#include "FM27LiveBridgeActor.h"
#include "FM27HairColours.h"
#include "FM27LiveBridgeModule.h"
#include "FM27PoseableMeshComponent.h"
#include "FM27RealFaceLoadTask.h"
#include "Rendering/SkeletalMeshRenderData.h"

#include "Animation/Skeleton.h"
#include "CineCameraActor.h"
#include "CineCameraComponent.h"
#include "Components/DirectionalLightComponent.h"
#include "Components/ExponentialHeightFogComponent.h"
#include "Components/InstancedStaticMeshComponent.h"
#include "Components/PointLightComponent.h"
#include "Components/RectLightComponent.h"
#include "Components/SkeletalMeshComponent.h"
#include "Components/ReflectionCaptureComponent.h"
#include "Components/SkyAtmosphereComponent.h"
#include "Components/SkyLightComponent.h"
#include "Components/SpotLightComponent.h"
#include "Components/StaticMeshComponent.h"
#include "Components/VolumetricCloudComponent.h"
#include "Dom/JsonObject.h"
#include "Dom/JsonValue.h"
#include "Engine/DirectionalLight.h"
#include "Engine/ExponentialHeightFog.h"
#include "Engine/PointLight.h"
#include "Engine/PostProcessVolume.h"
#include "Engine/RectLight.h"
#include "Engine/SkeletalMesh.h"
#include "Engine/SkyLight.h"
#include "Engine/SphereReflectionCapture.h"
#include "Engine/SpotLight.h"
#include "Engine/StaticMesh.h"
#include "Engine/StaticMeshActor.h"
#include "Engine/Texture2D.h"
#include "Engine/TextureLightProfile.h"
#include "Engine/World.h"
#include "EngineUtils.h"
#include "GameFramework/PlayerController.h"
#include "HAL/FileManager.h"
#include "HAL/PlatformTime.h"
#include "Async/Async.h"
#include "Async/TaskGraphInterfaces.h"
#include "IImageWrapper.h"
#include "IImageWrapperModule.h"
#include "Materials/Material.h"
#include "Engine/TextureCube.h"
#include "Materials/MaterialInstanceDynamic.h"
#include "Materials/MaterialInterface.h"
#include "Materials/MaterialParameterCollection.h"
#include "Materials/MaterialParameterCollectionInstance.h"
#include "Misc/App.h"
#include "Misc/FileHelper.h"
#include "Misc/Paths.h"
#include "Modules/ModuleManager.h"
#include "ReferenceSkeleton.h"
#include "RenderingThread.h"
#include "RHITypes.h"
#include "Serialization/JsonReader.h"
#include "Serialization/JsonSerializer.h"
#include "StaticMeshResources.h"
#include "TextureResource.h"
#include "XmlFile.h"

#include "glTFRuntimeAsset.h"
#include "glTFRuntimeFunctionLibrary.h"

#if WITH_EDITOR
#include "AssetCompilingManager.h"
#include "ShaderCompiler.h"
#endif
#include "FM27LiveBridgeActorInternal.h"
#include "FM27Officials.h"

using namespace FM27BridgeInternal;

namespace FM27Bridge_Players
{
	FLinearColor SrgbFloatsToLinearColor(const float Rgba[4])
	{
		auto ToLin = [](float C) -> float
		{
			const float Clamped = FMath::Clamp(C, 0.0f, 1.0f);
			return FMath::Pow(Clamped, 2.2f);
		};
		return FLinearColor(ToLin(Rgba[0]), ToLin(Rgba[1]), ToLin(Rgba[2]), 1.0f);
	}

	double LinearLuminance(const FLinearColor& C)
	{
		return 0.2126 * C.R + 0.7152 * C.G + 0.0722 * C.B;
	}

	FLinearColor PickContrastingNumberColor(const float NumRgba[4], const FLinearColor& ShirtBg)
	{
		const FLinearColor Raw = SrgbFloatsToLinearColor(NumRgba);
		const double NumLum = LinearLuminance(Raw);
		const double BgLum = LinearLuminance(ShirtBg);
		// If streamed number color has zero/missing alpha or poor contrast against shirt, choose crisp off-white or charcoal.
		if (NumRgba[3] < 0.05f || FMath::Abs(NumLum - BgLum) < 0.14)
		{
			return (BgLum > 0.35) ? FLinearColor(0.03f, 0.03f, 0.04f, 1.0f) : FLinearColor(0.92f, 0.93f, 0.94f, 1.0f);
		}
		return Raw;
	}

	// Native radius of SM_FM27_RealFaceEye in cm. Eye scale is the side-file radius divided by this.
	constexpr float RealFaceEyeNativeRadiusCm = 1.3684f;

	// Same bone frame as ComputeHeadAnchorTransform, for an arbitrary component-space point with a uniform scale.
	bool ComputeBoneRelativePointTransform(USkeletalMesh* Mesh, FName AttachBoneName, const FVector& CentreCsCm, float UniformScale, FTransform& OutTransform)
	{
		OutTransform = FTransform::Identity;
		if (!Mesh)
		{
			return false;
		}
		const FReferenceSkeleton& RefSkel = Mesh->GetRefSkeleton();
		const int32 NumBones = RefSkel.GetNum();
		const int32 BoneIdx = RefSkel.FindBoneIndex(AttachBoneName);
		if (BoneIdx == INDEX_NONE)
		{
			return false;
		}

		const TArray<FTransform>& RefPose = RefSkel.GetRefBonePose();
		TArray<FVector> CsPos;
		TArray<FQuat> CsRot;
		CsPos.SetNum(NumBones);
		CsRot.SetNum(NumBones);
		for (int32 i = 0; i < NumBones; ++i)
		{
			const int32 P = RefSkel.GetParentIndex(i);
			const FVector LP = RefPose[i].GetLocation();
			const FQuat LR = RefPose[i].GetRotation().GetNormalized();
			if (P < 0)
			{
				CsPos[i] = LP;
				CsRot[i] = LR;
			}
			else
			{
				CsRot[i] = (CsRot[P] * LR).GetNormalized();
				CsPos[i] = CsPos[P] + CsRot[P].RotateVector(LP);
			}
		}

		const FQuat BoneRot = CsRot[BoneIdx];
		const FVector RelLoc = BoneRot.UnrotateVector(CentreCsCm - CsPos[BoneIdx]);
		const FQuat RelRot = BoneRot.Inverse().GetNormalized();
		OutTransform = FTransform(RelRot, RelLoc, FVector(UniformScale));
		return true;
	}

	// Reads the RealFace eyes side file. Returns false on any missing or malformed field.
	bool ParseRealFaceEyeSideFile(const FString& Path, float& OutRadiusCm, TArray<FVector>& OutCentresCm)
	{
		FString Text;
		if (!FFileHelper::LoadFileToString(Text, *Path))
		{
			return false;
		}
		TSharedPtr<FJsonObject> Root;
		const TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(Text);
		if (!FJsonSerializer::Deserialize(Reader, Root) || !Root.IsValid())
		{
			return false;
		}
		double Radius = 0.0;
		if (!Root->TryGetNumberField(TEXT("radius_cm"), Radius) || Radius <= 0.0)
		{
			return false;
		}
		const TArray<TSharedPtr<FJsonValue>>* Eyes = nullptr;
		if (!Root->TryGetArrayField(TEXT("eyes"), Eyes) || !Eyes)
		{
			return false;
		}
		OutCentresCm.Reset();
		for (int32 e = 0; e < Eyes->Num() && OutCentresCm.Num() < 2; ++e)
		{
			const TSharedPtr<FJsonObject>* EyeObj = nullptr;
			if (!(*Eyes)[e].IsValid() || !(*Eyes)[e]->TryGetObject(EyeObj) || !EyeObj || !EyeObj->IsValid())
			{
				return false;
			}
			const TArray<TSharedPtr<FJsonValue>>* Centre = nullptr;
			if (!(*EyeObj)->TryGetArrayField(TEXT("centre_cm"), Centre) || !Centre || Centre->Num() != 3)
			{
				return false;
			}
			FVector C = FVector::ZeroVector;
			for (int32 k = 0; k < 3; ++k)
			{
				double V = 0.0;
				if (!(*Centre)[k].IsValid() || !(*Centre)[k]->TryGetNumber(V))
				{
					return false;
				}
				C[k] = V;
			}
			OutCentresCm.Add(C);
		}
		OutRadiusCm = static_cast<float>(Radius);
		return true;
	}

	int32 ResolveBodyTypeIndex(uint8 BodyType, float HeightMetres, float WeightKg)
	{
		if (BodyType >= 1 && BodyType <= 5)
		{
			return static_cast<int32>(BodyType) - 1;
		}
		if (HeightMetres > 1.20f && HeightMetres < 2.30f && WeightKg > 40.0f && WeightKg < 150.0f)
		{
			const float Bmi = WeightKg / (HeightMetres * HeightMetres);
			if (Bmi < 20.4f) { return 0; }
			if (Bmi < 21.8f) { return 1; }
			if (Bmi < 23.3f) { return 2; }
			if (Bmi < 24.5f) { return 3; }
			return 4;
		}
		return 2;
	}

	FLinearColor ResolveSkinToneLinearColor(const FFM27EntityAppearance& App)
	{
		// 20-entry linear-RGB LUT matching SI.Match.SkinTone (White1..5, Latin1..7, African1..8).
		static constexpr FLinearColor kSkinToneLut[20] = {
			FLinearColor(0.832f, 0.579f, 0.456f, 1.0f), // 0: White1
			FLinearColor(0.755f, 0.500f, 0.362f, 1.0f), // 1: White2
			FLinearColor(0.681f, 0.415f, 0.290f, 1.0f), // 2: White3
			FLinearColor(0.612f, 0.350f, 0.227f, 1.0f), // 3: White4
			FLinearColor(0.531f, 0.290f, 0.181f, 1.0f), // 4: White5
			FLinearColor(0.563f, 0.337f, 0.199f, 1.0f), // 5: Latin1
			FLinearColor(0.500f, 0.279f, 0.156f, 1.0f), // 6: Latin2
			FLinearColor(0.442f, 0.227f, 0.119f, 1.0f), // 7: Latin3
			FLinearColor(0.388f, 0.190f, 0.093f, 1.0f), // 8: Latin4
			FLinearColor(0.325f, 0.148f, 0.071f, 1.0f), // 9: Latin5
			FLinearColor(0.268f, 0.119f, 0.056f, 1.0f), // 10: Latin6
			FLinearColor(0.218f, 0.093f, 0.043f, 1.0f), // 11: Latin7
			FLinearColor(0.190f, 0.078f, 0.038f, 1.0f), // 12: African1
			FLinearColor(0.158f, 0.064f, 0.031f, 1.0f), // 13: African2
			FLinearColor(0.130f, 0.052f, 0.025f, 1.0f), // 14: African3
			FLinearColor(0.106f, 0.042f, 0.021f, 1.0f), // 15: African4
			FLinearColor(0.088f, 0.035f, 0.018f, 1.0f), // 16: African5
			FLinearColor(0.072f, 0.030f, 0.016f, 1.0f), // 17: African6
			FLinearColor(0.058f, 0.024f, 0.013f, 1.0f), // 18: African7
			FLinearColor(0.048f, 0.020f, 0.011f, 1.0f), // 19: African8
		};
		if ((App.AppearanceFlags & EFM27EntityAppearanceFlags::HasAppearanceData) != 0u && App.SkinTone < 20u)
		{
			// Skin beside grass and shirts on TV is darker than the table's fair tones, which came out near white under
			// floodlights, with no room left for the face. Tones from African1 down stay.
			const FLinearColor Tone = kSkinToneLut[App.SkinTone];
			const float Lum = Tone.GetLuminance();
			return Lum > 0.16f ? Tone * FMath::Pow(Lum / 0.16f, -0.38f) : Tone;
		}
		return FLinearColor(0.54f, 0.32f, 0.23f, 1.0f);
	}

	bool ResolveEntityIsFemale(const FFM27EntityDescriptor& Desc, const FFM27EntityAppearance& App)
	{
		if ((App.AppearanceFlags & EFM27EntityAppearanceFlags::HasAppearanceData) != 0u && App.GenderIndex >= 0)
		{
			return App.GenderIndex == 1;
		}
		return (Desc.Flags & EFM27EntityDescFlags::IsMale) == 0u;
	}

	FLinearColor ResolveHairLinearColor(const FFM27EntityAppearance& App)
	{
		if ((App.AppearanceFlags & EFM27EntityAppearanceFlags::HasAppearanceData) != 0u)
		{
			if (App.HairColorRgb[0] > 0 || App.HairColorRgb[1] > 0 || App.HairColorRgb[2] > 0)
			{
				auto ToLin = [](uint8 V) -> float
				{
					return FMath::Pow(FMath::Clamp(static_cast<float>(V) / 255.0f, 0.0f, 1.0f), 2.2f);
				};
				return FLinearColor(ToLin(App.HairColorRgb[0]), ToLin(App.HairColorRgb[1]), ToLin(App.HairColorRgb[2]), 1.0f);
			}
			if (App.HairColorHsb[2] > 0)
			{
				const float H = (static_cast<float>(App.HairColorHsb[0]) / 255.0f) * 360.0f;
				const float S = static_cast<float>(App.HairColorHsb[1]) / 255.0f;
				const float V = static_cast<float>(App.HairColorHsb[2]) / 255.0f;
				return FLinearColor::MakeFromHSV8(
					static_cast<uint8>(FMath::Clamp(H * (255.0f / 360.0f), 0.0f, 255.0f)),
					static_cast<uint8>(FMath::Clamp(S * 255.0f, 0.0f, 255.0f)),
					static_cast<uint8>(FMath::Clamp(V * 255.0f, 0.0f, 255.0f)));
			}
		}
		return FLinearColor(0.055f, 0.038f, 0.025f, 1.0f);
	}

	int32 ResolveHairMeshIndex(const FFM27EntityAppearance& App, bool bIsFemale)
	{
		if ((App.AppearanceFlags & EFM27EntityAppearanceFlags::HasAppearanceData) == 0u || App.HairLength == 255u)
		{
			return bIsFemale ? 2 : 0;
		}
		if (App.HairLength == 0u)
		{
			return -1; // Bald
		}
		if (App.HairLength == 1u)
		{
			return 0; // Short
		}
		if (App.HairLength == 2u)
		{
			return 1; // Medium
		}
		return 2; // Long
	}

// RealFace hair slot: the slot named "..._Hair", else slot 1 for old two-slot GLBs (face, hair). INDEX_NONE if no hair.
static int32 FindRealFaceHairSlot(const USkeletalMesh* Mesh)
{
	if (!Mesh)
	{
		return INDEX_NONE;
	}
	const TArray<FSkeletalMaterial>& Mats = Mesh->GetMaterials();
	for (int32 SlotIdx = 0; SlotIdx < Mats.Num(); ++SlotIdx)
	{
		if (Mats[SlotIdx].MaterialSlotName.ToString().EndsWith(TEXT("_Hair"), ESearchCase::IgnoreCase))
		{
			return SlotIdx;
		}
	}
	if (Mats.Num() == 2 && !Mats[1].MaterialSlotName.ToString().Contains(TEXT("FaceSkinNeckBT")))
	{
		return 1;
	}
	return INDEX_NONE;
}

// RealFace lowest-neck band slot for one male body type (0..4), or INDEX_NONE.
static int32 FindRealFaceNeckBandSlot(const USkeletalMesh* Mesh, int32 BodyType)
{
	if (!Mesh)
	{
		return INDEX_NONE;
	}
	const FString Suffix = FString::Printf(TEXT("_FaceSkinNeckBT%d"), BodyType);
	const TArray<FSkeletalMaterial>& Mats = Mesh->GetMaterials();
	for (int32 SlotIdx = 0; SlotIdx < Mats.Num(); ++SlotIdx)
	{
		if (Mats[SlotIdx].MaterialSlotName.ToString().EndsWith(Suffix, ESearchCase::IgnoreCase))
		{
			return SlotIdx;
		}
	}
	return INDEX_NONE;
}

// Number of RealFace neck band slots (0 for older GLBs).
static int32 CountRealFaceNeckBandSlots(const USkeletalMesh* Mesh)
{
	if (!Mesh)
	{
		return 0;
	}
	int32 Count = 0;
	for (const FSkeletalMaterial& Mat : Mesh->GetMaterials())
	{
		if (Mat.MaterialSlotName.ToString().Contains(TEXT("_FaceSkinNeckBT"), ESearchCase::IgnoreCase))
		{
			++Count;
		}
	}
	return Count;
}

void FillRealFaceLoaderConfig(FglTFRuntimeConfig& LoaderConfig)
{
	FM27HairColours::Start();
	LoaderConfig.TransformBaseType = EglTFRuntimeTransformBaseType::YForward;
	LoaderConfig.SceneScale = 100.0f;
	LoaderConfig.bAllowExternalFiles = true;
}

// Option 2 skinned head: the GLB carries a 7-joint skin (spine_04, spine_05, neck_01, neck_02, head and both
// clavicles, with the body's own neck weights) bound in SK_Mannequin's reference pose. bOverwriteRefSkeleton swaps in the body skeleton's full reference
// skeleton, so the head follows the body's leader pose bone-for-bone with no runtime neck maths.
void FillRealFaceMeshConfig(FglTFRuntimeSkeletalMeshConfig& MeshConfig, UObject* Outer, USkeleton* BodySkeleton)
{
	MeshConfig.Outer = Outer;
	MeshConfig.Skeleton = BodySkeleton;
	MeshConfig.bOverwriteRefSkeleton = true;
	MeshConfig.bMergeAllBonesToBoneTree = false;
	MeshConfig.MaterialsConfig.bGeneratesMipMaps = true;
	MeshConfig.MaterialsConfig.SpecularFactor = 0.36f;
}

// The loader gives each of a head's 7 parts its own list of all 161 bones, but the file is weighted to a handful near the
// neck. One shared list, cut after the last bone in use, sends that data once per head instead of 7 times.
// Call it before a component uses the mesh: the renderer copies the lists then.
void ShareRealFaceBoneMap(USkeletalMesh* FaceMesh, UglTFRuntimeAsset* Asset)
{
	FSkeletalMeshRenderData* RenderData = FaceMesh->GetResourceForRendering();
	const TSharedPtr<FglTFRuntimeParser> Parser = Asset->GetParser();
	const TSharedPtr<FJsonObject> Skin = Parser ? Parser->GetJsonObjectFromRootIndex(TEXT("skins"), 0) : nullptr;
	const TArray<TSharedPtr<FJsonValue>>* Joints = nullptr;
	if (!RenderData || RenderData->LODRenderData.Num() != 1 || !Skin || !Skin->TryGetArrayField(TEXT("joints"), Joints))
	{
		return;
	}
	int32 NumBones = 0;
	for (const TSharedPtr<FJsonValue>& Joint : *Joints)
	{
		const TSharedPtr<FJsonObject> Node = Parser->GetJsonObjectFromRootIndex(TEXT("nodes"), static_cast<int32>(Joint->AsNumber()));
		FString BoneName;
		const int32 BoneIdx = Node && Node->TryGetStringField(TEXT("name"), BoneName) ? FaceMesh->GetRefSkeleton().FindBoneIndex(FName(*BoneName)) : INDEX_NONE;
		if (BoneIdx == INDEX_NONE)
		{
			return;
		}
		NumBones = FMath::Max(NumBones, BoneIdx + 1);
	}
	FSkeletalMeshLODRenderData& Lod = RenderData->LODRenderData[0];
	for (const FSkelMeshRenderSection& Section : Lod.RenderSections)
	{
		// The vertices index into the list, so it may only be cut while entry i is bone i.
		for (int32 b = 0; b < NumBones; ++b)
		{
			if (!Section.BoneMap.IsValidIndex(b) || Section.BoneMap[b] != b)
			{
				return;
			}
		}
	}
	if (NumBones == 0 || Lod.RenderSections.IsEmpty())
	{
		return;
	}
	for (FSkelMeshRenderSection& Section : Lod.RenderSections)
	{
		Section.BoneMap.SetNum(NumBones);
		Section.bUnifiedBoneMap = true;
	}
	Lod.UnifiedBoneMap = Lod.RenderSections[0].BoneMap;
	RenderData->InitUnifiedBoneMapFromLODs();
}
} // namespace FM27Bridge_Players
using namespace FM27Bridge_Players;

void AFM27LiveBridgeActor::LoadKitsConfig()
{
	KitConfigToRelativePath.Empty();
	const FString KitsDir = ResolveEffectiveKitsDir();
	const FString ConfigPath = FPaths::Combine(KitsDir, TEXT("config.xml"));
	if (!FPaths::FileExists(ConfigPath))
	{
		return;
	}

	FXmlFile Xml(ConfigPath);
	if (!Xml.IsValid())
	{
		UE_LOG(LogFM27LiveBridge, Warning, TEXT("Failed parsing kits/config.xml: %s"), *ConfigPath);
		return;
	}

	auto VisitNode = [this](auto& Self, const FXmlNode* Node) -> void
	{
		if (!Node)
		{
			return;
		}
		if (Node->GetTag().Equals(TEXT("record"), ESearchCase::IgnoreCase))
		{
			const FString FromAttr = Node->GetAttribute(TEXT("from"));
			const FString ToAttr = Node->GetAttribute(TEXT("to"));
			if (!FromAttr.IsEmpty() && !ToAttr.IsEmpty())
			{
				const FString RelPng = FromAttr.EndsWith(TEXT(".png"), ESearchCase::IgnoreCase)
					? FromAttr
					: (FromAttr + TEXT(".png"));
				KitConfigToRelativePath.Add(ToAttr.ToLower(), RelPng);
			}
		}
		for (const FXmlNode* Child : Node->GetChildrenNodes())
		{
			Self(Self, Child);
		}
	};
	VisitNode(VisitNode, Xml.GetRootNode());
	UE_LOG(LogFM27LiveBridge, Log, TEXT("Loaded %d kit mappings from %s"), KitConfigToRelativePath.Num(), *ConfigPath);
}

// Fills every mip of a kit PNG. A player is 30-90 px tall on the TV camera, so a 1024 px kit without mips shimmers and
// its stripes break up. Colours are averaged in linear light and weighted by alpha, and the empty parts of the template
// take the colour of their neighbours, so nothing outside the print bleeds into the small mips.
static void FillKitMipChain(FTexturePlatformData& PlatformData, const TArray<uint8>& RawBGRA, int32 Width, int32 Height)
{
	struct FKitMip
	{
		int32 W = 0;
		int32 H = 0;
		TArray<FLinearColor> Px;
	};

	TArray<FKitMip> Chain;
	FKitMip& Top = Chain.AddDefaulted_GetRef();
	Top.W = Width;
	Top.H = Height;
	Top.Px.SetNumUninitialized(Width * Height);
	const FColor* Src = reinterpret_cast<const FColor*>(RawBGRA.GetData());
	for (int32 i = 0; i < Width * Height; ++i)
	{
		Top.Px[i] = FLinearColor::FromSRGBColor(Src[i]);
	}

	while (Chain.Last().W > 1 || Chain.Last().H > 1)
	{
		FKitMip Next;
		const FKitMip& Prev = Chain.Last();
		Next.W = FMath::Max(1, Prev.W / 2);
		Next.H = FMath::Max(1, Prev.H / 2);
		Next.Px.SetNumUninitialized(Next.W * Next.H);
		for (int32 y = 0; y < Next.H; ++y)
		{
			for (int32 x = 0; x < Next.W; ++x)
			{
				FLinearColor Weighted(0.0f, 0.0f, 0.0f, 0.0f);
				FLinearColor Plain(0.0f, 0.0f, 0.0f, 0.0f);
				for (int32 k = 0; k < 4; ++k)
				{
					const int32 Sx = FMath::Min(x * 2 + (k & 1), Prev.W - 1);
					const int32 Sy = FMath::Min(y * 2 + (k >> 1), Prev.H - 1);
					const FLinearColor C = Prev.Px[Sy * Prev.W + Sx];
					Plain += C * 0.25f;
					Weighted += FLinearColor(C.R * C.A, C.G * C.A, C.B * C.A, C.A);
				}
				FLinearColor Out = Plain;
				if (Weighted.A > 0.0f)
				{
					Out = FLinearColor(Weighted.R / Weighted.A, Weighted.G / Weighted.A, Weighted.B / Weighted.A, Weighted.A * 0.25f);
				}
				Next.Px[y * Next.W + x] = Out;
			}
		}
		Chain.Add(MoveTemp(Next));
	}

	for (int32 m = Chain.Num() - 2; m >= 0; --m)
	{
		const FKitMip& Small = Chain[m + 1];
		FKitMip& Big = Chain[m];
		for (int32 y = 0; y < Big.H; ++y)
		{
			for (int32 x = 0; x < Big.W; ++x)
			{
				FLinearColor& C = Big.Px[y * Big.W + x];
				const FLinearColor& S = Small.Px[FMath::Min(y / 2, Small.H - 1) * Small.W + FMath::Min(x / 2, Small.W - 1)];
				if (C.A <= 0.0f && S.A > 0.0f)
				{
					C = FLinearColor(S.R, S.G, S.B, C.A);
				}
			}
		}
	}

	for (int32 m = 0; m < Chain.Num(); ++m)
	{
		const FKitMip& Mip = Chain[m];
		if (m > 0)
		{
			PlatformData.Mips.Add(new FTexture2DMipMap(Mip.W, Mip.H));
		}
		FByteBulkData& Bulk = PlatformData.Mips[m].BulkData;
		Bulk.Lock(LOCK_READ_WRITE);
		FColor* Dst = reinterpret_cast<FColor*>(Bulk.Realloc(static_cast<int64>(Mip.W) * Mip.H * sizeof(FColor)));
		for (int32 i = 0; i < Mip.W * Mip.H; ++i)
		{
			Dst[i] = Mip.Px[i].ToFColorSRGB();
		}
		Bulk.Unlock();
	}
}

UTexture2D* FM27MakeKitTexture(const TArray<uint8>& RawBGRA, int32 Width, int32 Height)
{
	UTexture2D* Tex = UTexture2D::CreateTransient(Width, Height, PF_B8G8R8A8);
	if (!Tex)
	{
		return nullptr;
	}
	Tex->SRGB = true;
	Tex->AddressX = TA_Clamp;
	Tex->AddressY = TA_Clamp;
	Tex->Filter = TF_Default; // the texture group's anisotropic filter
	Tex->NeverStream = true;
	if (FTexturePlatformData* PlatformData = Tex->GetPlatformData(); PlatformData && PlatformData->Mips.Num() > 0)
	{
		FillKitMipChain(*PlatformData, RawBGRA, Width, Height);
	}
	Tex->UpdateResource();
	return Tex;
}

UTexture2D* AFM27LiveBridgeActor::LoadKitPngTexture(const FString& PngPath)
{
	if (TObjectPtr<UTexture2D>* Existing = LoadedKitTextureCache.Find(PngPath))
	{
		return Existing->Get();
	}
	if (!FPaths::FileExists(PngPath))
	{
		return nullptr;
	}

	TArray<uint8> FileBytes;
	if (!FFileHelper::LoadFileToArray(FileBytes, *PngPath) || FileBytes.Num() == 0)
	{
		return nullptr;
	}

	IImageWrapperModule& ImgMod = FModuleManager::LoadModuleChecked<IImageWrapperModule>(TEXT("ImageWrapper"));
	TSharedPtr<IImageWrapper> Wrapper = ImgMod.CreateImageWrapper(EImageFormat::PNG);
	if (!Wrapper.IsValid() || !Wrapper->SetCompressed(FileBytes.GetData(), FileBytes.Num()))
	{
		return nullptr;
	}

	TArray<uint8> RawBGRA;
	if (!Wrapper->GetRaw(ERGBFormat::BGRA, 8, RawBGRA))
	{
		return nullptr;
	}

	const int32 Width = Wrapper->GetWidth();
	const int32 Height = Wrapper->GetHeight();
	if (Width <= 0 || Height <= 0 || RawBGRA.Num() != Width * Height * 4)
	{
		return nullptr;
	}

	UTexture2D* Tex = FM27MakeKitTexture(RawBGRA, Width, Height);
	if (!Tex)
	{
		return nullptr;
	}

	// Back panel between the shoulder blades, where KitPrint puts the number.
	FLinearColor BackSum(0.0f, 0.0f, 0.0f, 0.0f);
	int32 BackCount = 0;
	const FColor* KitPx = reinterpret_cast<const FColor*>(RawBGRA.GetData());
	for (int32 y = Height * 27 / 100; y < Height * 39 / 100; y += 2)
	{
		for (int32 x = Width * 42 / 100; x < Width * 58 / 100; x += 2)
		{
			BackSum += FLinearColor::FromSRGBColor(KitPx[y * Width + x]);
			++BackCount;
		}
	}
	KitBackPanelColors.Add(Tex, BackSum * (1.0f / FMath::Max(1, BackCount)));
	NoteKitPrintPlaces(Tex, RawBGRA, Width, Height);

	LoadedKitTextureCache.Add(PngPath, Tex);
	UE_LOG(LogFM27LiveBridge, Log, TEXT("Loaded Sortitoutsi kit PNG %s (%dx%d)"), *PngPath, Width, Height);
	return Tex;
}

UTexture2D* AFM27LiveBridgeActor::ResolveKitTextureForTeam(int32 TeamId, int8 KitType, bool bGoalkeeper)
{
	if (TeamId <= 0)
	{
		return nullptr;
	}
	const FString KitsDir = ResolveEffectiveKitsDir();
	if (!FPaths::DirectoryExists(KitsDir))
	{
		return nullptr;
	}

	auto VariantName = [bGoalkeeper](int8 Kt) -> FString
	{
		const FString Prefix = bGoalkeeper ? TEXT("gk_") : TEXT("");
		if (Kt == 1)
		{
			return Prefix + TEXT("away");
		}
		if (Kt == 2)
		{
			return Prefix + TEXT("third");
		}
		return Prefix + TEXT("home");
	};

	TArray<FString> Candidates;
	Candidates.Add(VariantName(KitType));
	if (KitType != 0)
	{
		Candidates.Add(VariantName(0));
	}
	if (KitType != 1)
	{
		Candidates.Add(VariantName(1));
	}

	for (const FString& Var : Candidates)
	{
		const FString ConfigKey = FString::Printf(TEXT("graphics/pictures/team/%d/kit_textures/%s"), TeamId, *Var).ToLower();
		if (const FString* RelFile = KitConfigToRelativePath.Find(ConfigKey))
		{
			const FString CandidatePath = FPaths::Combine(KitsDir, *RelFile);
			if (UTexture2D* Loaded = LoadKitPngTexture(CandidatePath))
			{
				return Loaded;
			}
		}
		const FString DirectPath = FPaths::Combine(KitsDir, FString::Printf(TEXT("%d_%s_3d.png"), TeamId, *Var));
		if (UTexture2D* Loaded = LoadKitPngTexture(DirectPath))
		{
			return Loaded;
		}
	}
	return nullptr;
}

void AFM27LiveBridgeActor::ApplyPlayerMaterials(int32 EntityIdx, UFM27PoseableMeshComponent* PoseComp, int32 KitIdx) const
{
	if (!PoseComp)
	{
		return;
	}
	if (bUsingThreeSlotHumanMesh)
	{
		int32 SkinSlot = PlayerSkinSlotIdx;
		int32 KitSlot = PlayerKitSlotIdx;
		int32 BootsSlot = PlayerBootsSlotIdx;
		if (USkeletalMesh* SkMesh = Cast<USkeletalMesh>(PoseComp->GetSkinnedAsset()))
		{
			const TArray<FSkeletalMaterial>& Mats = SkMesh->GetMaterials();
			if (Mats.Num() >= 3)
			{
				for (int32 SlotIdx = 0; SlotIdx < Mats.Num(); ++SlotIdx)
				{
					const FString SlotStr = Mats[SlotIdx].MaterialSlotName.ToString();
					if (SlotStr.Contains(TEXT("Skin"), ESearchCase::IgnoreCase)) { SkinSlot = SlotIdx; }
					else if (SlotStr.Contains(TEXT("Kit"), ESearchCase::IgnoreCase)) { KitSlot = SlotIdx; }
					else if (SlotStr.Contains(TEXT("Boot"), ESearchCase::IgnoreCase)) { BootsSlot = SlotIdx; }
				}
			}
		}
		if (SkinSlot >= 0 && EntitySkinMats.IsValidIndex(EntityIdx) && EntitySkinMats[EntityIdx])
		{
			PoseComp->SetMaterial(SkinSlot, EntitySkinMats[EntityIdx]);
		}
		if (KitSlot >= 0 && KitShirtMats.IsValidIndex(KitIdx) && KitShirtMats[KitIdx])
		{
			PoseComp->SetMaterial(KitSlot, KitShirtMats[KitIdx]);
		}
		if (BootsSlot >= 0 && PlayerBootsMid)
		{
			PoseComp->SetMaterial(BootsSlot, PlayerBootsMid);
		}
		const int32 HeadSlot = FindBodySlotExact(PoseComp, TEXT("Head"));
		UMaterialInstanceDynamic* HeadMid = GetEntityHeadSkin(EntityIdx);
		if (HeadSlot != INDEX_NONE && HeadMid)
		{
			PoseComp->SetMaterial(HeadSlot, HeadMid);
		}
		// Neck slot: the RealFace neck MID when one is mounted, else the head's skin (see ApplyBodyNeckMaterial).
		// UpdateBodyHeadSections runs right after this and calls the same helper, so the order is safe.
		ApplyBodyNeckMaterial(EntityIdx);
	}
	else if (KitShortsMats.IsValidIndex(KitIdx) && KitShortsMats[KitIdx] && KitShirtMats.IsValidIndex(KitIdx) && KitShirtMats[KitIdx])
	{
		PoseComp->SetMaterial(0, KitShortsMats[KitIdx]);
		PoseComp->SetMaterial(1, KitShirtMats[KitIdx]);
	}
	UpdateBodyHeadSections(EntityIdx);
}

// Body Neck slot material. A mounted RealFace with its own neck texture gets its neck MID; anything else gets the skin
// of the body's own head (GetEntityHeadSkin). Called from the body-material pass (replaces the old direct neck assignment) and from
// UpdateBodyHeadSections, so the slot is correct after every mount, unmount or body rebuild.
void AFM27LiveBridgeActor::ApplyBodyNeckMaterial(int32 EntityIdx) const
{
	if (!EntityPoseComps.IsValidIndex(EntityIdx) || !EntityPoseComps[EntityIdx])
	{
		return;
	}
	UFM27PoseableMeshComponent* PoseComp = EntityPoseComps[EntityIdx];
	const int32 NeckSlot = FindBodySlotExact(PoseComp, TEXT("Neck"));
	if (NeckSlot == INDEX_NONE)
	{
		return;
	}
	const int32 MountedId = EntityMountedRealFaceId[EntityIdx];
	UMaterialInstanceDynamic* NeckMid = EntityNeckMats.IsValidIndex(EntityIdx) ? EntityNeckMats[EntityIdx].Get() : nullptr;
	if (MountedId > 0 && NeckMid && EntityNeckMatUniqueId[EntityIdx] == MountedId)
	{
		PoseComp->SetMaterial(NeckSlot, NeckMid);
	}
	else if (UMaterialInstanceDynamic* HeadMid = GetEntityHeadSkin(EntityIdx))
	{
		PoseComp->SetMaterial(NeckSlot, HeadMid);
	}
}

void AFM27LiveBridgeActor::UpdateBodyHeadSections(int32 EntityIdx) const
{
	if (!EntityPoseComps.IsValidIndex(EntityIdx) || !EntityPoseComps[EntityIdx])
	{
		return;
	}
	UFM27PoseableMeshComponent* PoseComp = EntityPoseComps[EntityIdx];
	// Sets the Neck slot material from the current mount, so every caller ends with the right neck MID.
	ApplyBodyNeckMaterial(EntityIdx);
	// The RealFace's own neck bands do not depend on the body's head slots, so they are set before any early return.
	UpdateRealFaceNeckBands(EntityIdx);
	const int32 HeadSlot = FindBodySlotExact(PoseComp, TEXT("Head"));
	const int32 NeckSlot = FindBodySlotExact(PoseComp, TEXT("Neck"));
	const int32 Slots[4] = {
		HeadSlot,
		FindBodySlotExact(PoseComp, TEXT("Eyes")),
		FindBodySlotExact(PoseComp, TEXT("LashLine")),
		NeckSlot
	};
	if (Slots[0] == INDEX_NONE && Slots[1] == INDEX_NONE && Slots[2] == INDEX_NONE && Slots[3] == INDEX_NONE)
	{
		return;
	}

	// RealFace mounted: the body's own head sections are hidden. Otherwise they are shown.
	// The body Neck is the exception: it stays shown under a RealFace that has its own neck texture.
	const bool bRealFace = EntityMountedRealFaceId[EntityIdx] > 0;
	const bool bRealFaceNeck = bRealFace && EntityNeckMatUniqueId[EntityIdx] == EntityMountedRealFaceId[EntityIdx];
	const bool bNeckShown = !bRealFace || bRealFaceNeck;
	const USkinnedAsset* SkinnedAsset = PoseComp->GetSkinnedAsset();
	const int32 NumLODs = SkinnedAsset ? SkinnedAsset->GetLODNum() : 0;
	for (int32 Slot : Slots)
	{
		if (Slot == INDEX_NONE)
		{
			continue;
		}
		const bool bShow = (Slot == NeckSlot) ? bNeckShown : !bRealFace;
		for (int32 LodIdx = 0; LodIdx < NumLODs; ++LodIdx)
		{
			// SectionIndex -1 skips the LODMaterialMap remap, so MaterialID selects every section using that material.
			PoseComp->ShowMaterialSection(Slot, -1, bShow, LodIdx);
		}
	}

	if (HeadSlot != INDEX_NONE)
	{
		if (EntityFallbackHeadComps.IsValidIndex(EntityIdx) && EntityFallbackHeadComps[EntityIdx])
		{
			EntityFallbackHeadComps[EntityIdx]->SetVisibility(false, false);
		}
	}
}

// Shows only the RealFace neck band slot that matches the player's body (female uses BT2). Older GLBs have no bands: no-op.
void AFM27LiveBridgeActor::UpdateRealFaceNeckBands(int32 EntityIdx) const
{
	if (EntityIdx < 0 || EntityIdx >= FM27_MAX_ENTITIES || EntityMountedRealFaceId[EntityIdx] <= 0)
	{
		return;
	}
	USkeletalMeshComponent* RealFaceComp = EntityRealFaceComps.IsValidIndex(EntityIdx) ? EntityRealFaceComps[EntityIdx] : nullptr;
	USkeletalMesh* RealFaceMesh = RealFaceComp ? Cast<USkeletalMesh>(RealFaceComp->GetSkinnedAsset()) : nullptr;
	const int32 Count = CountRealFaceNeckBandSlots(RealFaceMesh);
	if (!RealFaceMesh || Count <= 0)
	{
		return;
	}

	int32 BandSlots[5];
	for (int32 k = 0; k < 5; ++k)
	{
		BandSlots[k] = FindRealFaceNeckBandSlot(RealFaceMesh, k);
	}
	int32 Wanted = EntityIsFemale[EntityIdx] ? 2 : FMath::Clamp(EntityBodyType[EntityIdx], 0, 4);
	if (BandSlots[Wanted] == INDEX_NONE)
	{
		Wanted = 2;
	}

	const USkinnedAsset* SkinnedAsset = RealFaceComp->GetSkinnedAsset();
	const int32 NumLODs = SkinnedAsset ? SkinnedAsset->GetLODNum() : 0;
	for (int32 k = 0; k < 5; ++k)
	{
		if (BandSlots[k] == INDEX_NONE)
		{
			continue;
		}
		for (int32 LodIdx = 0; LodIdx < NumLODs; ++LodIdx)
		{
			// SectionIndex -1 skips the LODMaterialMap remap, matching UpdateBodyHeadSections.
			RealFaceComp->ShowMaterialSection(BandSlots[k], -1, k == Wanted, LodIdx);
		}
	}

	if (EntityNeckBandShown[EntityIdx] != Wanted)
	{
		UE_LOG(LogTemp, Display, TEXT("[RealFace] %d entity %d neck band BT%d of %d"), EntityMountedRealFaceId[EntityIdx], EntityIdx, Wanted, Count);
		EntityNeckBandShown[EntityIdx] = Wanted;
	}
}

AFM27LiveBridgeActor::FRealFaceEyeSide& AFM27LiveBridgeActor::GetRealFaceEyeSide(int32 UniqueId)
{
	if (FRealFaceEyeSide* Found = RealFaceEyeSideCache.Find(UniqueId))
	{
		return *Found;
	}
	FRealFaceEyeSide Side;
	const FString Path = FPaths::Combine(ResolveEffectiveFacesDir(), FString::Printf(TEXT("%d.eyes.json"), UniqueId));
	float RadiusCm = 0.0f;
	if (FPaths::FileExists(Path) && ParseRealFaceEyeSideFile(Path, RadiusCm, Side.CentresCm))
	{
		Side.bValid = true;
		Side.RadiusCm = RadiusCm;
	}
	else
	{
		Side.CentresCm.Reset();
		UE_LOG(LogTemp, Display, TEXT("[RealFace] %d no valid eyes side file, no eyes (%s)"), UniqueId, *Path);
	}
	return RealFaceEyeSideCache.Add(UniqueId, Side);
}

// Shows the two RealFace eyes for the mounted head. bNewMount re-places them (new id or new mesh); otherwise only visibility is checked.
void AFM27LiveBridgeActor::UpdateRealFaceEyes(int32 EntityIdx, bool bNewMount)
{
	if (EntityIdx < 0 || EntityIdx >= FM27_MAX_ENTITIES
		|| !EntityRealFaceEye0Comps.IsValidIndex(EntityIdx) || !EntityRealFaceEye1Comps.IsValidIndex(EntityIdx))
	{
		return;
	}
	UStaticMeshComponent* EyeComps[2] = { EntityRealFaceEye0Comps[EntityIdx], EntityRealFaceEye1Comps[EntityIdx] };
	const int32 MountedId = EntityMountedRealFaceId[EntityIdx];
	USkeletalMeshComponent* RealFaceComp = EntityRealFaceComps.IsValidIndex(EntityIdx) ? EntityRealFaceComps[EntityIdx] : nullptr;
	USkeletalMesh* FaceMesh = RealFaceComp ? Cast<USkeletalMesh>(RealFaceComp->GetSkinnedAsset()) : nullptr;

	if (!RealFaceEyeMeshAsset && !bRealFaceEyeMeshLoadFailed)
	{
		RealFaceEyeMeshAsset = LoadObject<UStaticMesh>(nullptr, TEXT("/Game/Gate3/Characters/SM_FM27_RealFaceEye.SM_FM27_RealFaceEye"));
		if (!RealFaceEyeMeshAsset)
		{
			bRealFaceEyeMeshLoadFailed = true;
			UE_LOG(LogTemp, Error, TEXT("[RealFace] SM_FM27_RealFaceEye failed to load; RealFace eyes disabled"));
		}
	}

	const bool bFaceShown = MountedId > 0 && FaceMesh && RealFaceComp->GetVisibleFlag();
	FRealFaceEyeSide* Side = bFaceShown ? &GetRealFaceEyeSide(MountedId) : nullptr;
	int32 NumEyes = (Side && Side->bValid && RealFaceEyeMeshAsset) ? FMath::Min(2, Side->CentresCm.Num()) : 0;

	if (NumEyes > 0 && bNewMount)
	{
		const float UniformScale = Side->RadiusCm / RealFaceEyeNativeRadiusCm;
		for (int32 i = 0; i < NumEyes; ++i)
		{
			FTransform EyeXf;
			if (!ComputeBoneRelativePointTransform(FaceMesh, TEXT("head"), Side->CentresCm[i], UniformScale, EyeXf))
			{
				NumEyes = 0;
				break;
			}
			EyeComps[i]->SetStaticMesh(RealFaceEyeMeshAsset);
			EyeComps[i]->SetRelativeTransform(EyeXf);
		}
		if (NumEyes > 0)
		{
			UE_LOG(LogTemp, Display, TEXT("[RealFace] %d eyes %d from side file, radius %.3f cm"), MountedId, NumEyes, static_cast<double>(Side->RadiusCm));
		}
	}

	for (int32 i = 0; i < 2; ++i)
	{
		const bool bWantVisible = i < NumEyes;
		if (EyeComps[i] && EyeComps[i]->GetVisibleFlag() != bWantVisible)
		{
			EyeComps[i]->SetVisibility(bWantVisible, false);
		}
	}
}

USkeleton* AFM27LiveBridgeActor::ResolveRealFaceBodySkeleton() const
{
	USkeleton* BodySkeleton = PlayerMeshAsset ? PlayerMeshAsset->GetSkeleton() : nullptr;
	if (!BodySkeleton && FemalePlayerMeshAsset)
	{
		BodySkeleton = FemalePlayerMeshAsset->GetSkeleton();
	}
	return BodySkeleton;
}

void AFM27LiveBridgeActor::CompleteRealFaceLoad(int32 UniqueId, UglTFRuntimeAsset* Asset, USkeletalMesh* FaceMesh, USkeleton* BodySkeleton,
	UTexture*& OutSkinTex, UTexture*& OutHairTex, UTexture*& OutNeckTex)
{
	OutSkinTex = nullptr;
	OutHairTex = nullptr;
	OutNeckTex = nullptr;

	ShareRealFaceBoneMap(FaceMesh, Asset);

	const TArray<FSkeletalMaterial>& FaceMats = FaceMesh->GetMaterials();
	if (FaceMats.IsValidIndex(0) && FaceMats[0].MaterialInterface)
	{
		FaceMats[0].MaterialInterface->GetTextureParameterValue(FMaterialParameterInfo(TEXT("baseColorTexture")), OutSkinTex);
	}
	const int32 HairSlot = FindRealFaceHairSlot(FaceMesh);
	if (HairSlot != INDEX_NONE && FaceMats.IsValidIndex(HairSlot) && FaceMats[HairSlot].MaterialInterface)
	{
		FaceMats[HairSlot].MaterialInterface->GetTextureParameterValue(FMaterialParameterInfo(TEXT("baseColorTexture")), OutHairTex);
	}

	// Neck convention (converter): the LAST image is the neck base colour, baked in the body's UV0 space.
	// Images are [face, hair (if a hair slot exists), neck], so the neck exists iff there is an image after the base ones.
	const int32 NumBaseImages = (HairSlot != INDEX_NONE) ? 2 : 1;
	int32 NeckImageIndex = INDEX_NONE;
	if (Asset->GetNumImages() > NumBaseImages)
	{
		NeckImageIndex = Asset->GetNumImages() - 1;
		FglTFRuntimeImagesConfig NeckImagesConfig;
		NeckImagesConfig.bSRGB = true;
		// Asset->LoadImage, with a look at the pixels: the top of the neck picture is the player's flat skin tone.
		TSharedPtr<FglTFRuntimeParser> Parser = Asset->GetParser();
		FglTFRuntimeMipMap Mip(-1);
		if (Parser && Parser->LoadImage(NeckImageIndex, Mip.Pixels, Mip.Width, Mip.Height, Mip.PixelFormat, NeckImagesConfig) && Mip.Width > 0 && Mip.Height > 0)
		{
			if (Mip.PixelFormat == PF_B8G8R8A8 && Mip.Pixels.Num() >= 4)
			{
				RealFaceSkinToneCache.Add(UniqueId, FLinearColor::FromSRGBColor(FColor(Mip.Pixels[2], Mip.Pixels[1], Mip.Pixels[0])));
			}
			// Not as part of the asset: that kept the whole loaded file in memory as long as the picture lived
			OutNeckTex = Parser->BuildTexture(this, { Mip }, NeckImagesConfig, FglTFRuntimeTextureSampler());
		}
	}
	if (OutNeckTex)
	{
		UE_LOG(LogTemp, Display, TEXT("[RealFace] %d neck texture loaded (image %d, neck bands %d)"), UniqueId, NeckImageIndex, CountRealFaceNeckBandSlots(FaceMesh));
	}
	else
	{
		UE_LOG(LogTemp, Display, TEXT("[RealFace] %d no neck texture (GLB images %d, face materials %d)"), UniqueId, Asset->GetNumImages(), FaceMats.Num());
	}

	// One-time sanity log: the head's (overwritten) reference skeleton must match the body skeleton,
	// otherwise the leader-pose skinning (LeaderCS * Inv(HeadRef)) would shift the head.
	static bool bLoggedRealFaceRefCheck = false;
	if (!bLoggedRealFaceRefCheck)
	{
		bLoggedRealFaceRefCheck = true;
		auto RefBoneCS = [](const FReferenceSkeleton& Ref, int32 BoneIdx) -> FTransform
		{
			FTransform Cs = FTransform::Identity;
			while (BoneIdx != INDEX_NONE)
			{
				Cs = Cs * Ref.GetRefBonePose()[BoneIdx];
				BoneIdx = Ref.GetParentIndex(BoneIdx);
			}
			return Cs;
		};
		const FReferenceSkeleton& HeadRef = FaceMesh->GetRefSkeleton();
		const FReferenceSkeleton& SkelRef = BodySkeleton->GetReferenceSkeleton();
		for (const TCHAR* BoneName : { TEXT("spine_05"), TEXT("neck_01"), TEXT("neck_02"), TEXT("head") })
		{
			const int32 HeadIdx = HeadRef.FindBoneIndex(FName(BoneName));
			const int32 SkelIdx = SkelRef.FindBoneIndex(FName(BoneName));
			if (HeadIdx == INDEX_NONE || SkelIdx == INDEX_NONE)
			{
				UE_LOG(LogTemp, Warning, TEXT("FM27LiveBridge: RealFaces ref check %s missing (head idx %d, skeleton idx %d)."), BoneName, HeadIdx, SkelIdx);
				continue;
			}
			const FVector HeadPos = RefBoneCS(HeadRef, HeadIdx).GetLocation();
			const FVector SkelPos = RefBoneCS(SkelRef, SkelIdx).GetLocation();
			UE_LOG(LogTemp, Display, TEXT("FM27LiveBridge: RealFaces ref check %s head-mesh CS %s, skeleton CS %s, delta %.4f cm (head bones %d, skeleton bones %d)."),
				BoneName, *HeadPos.ToString(), *SkelPos.ToString(), FVector::Dist(HeadPos, SkelPos), HeadRef.GetNum(), SkelRef.GetNum());
		}
	}

	RealFaceSkeletalMeshCache.Add(UniqueId, FaceMesh);
	RealFaceSkinTexCache.Add(UniqueId, OutSkinTex);
	RealFaceHairTexCache.Add(UniqueId, OutHairTex);
	RealFaceNeckTexCache.Add(UniqueId, OutNeckTex);
}

int32 AFM27LiveBridgeActor::GetPendingRealFaceLoadCount() const
{
	return RealFaceLoadQueue.Num() + RealFaceLoadsInFlight.Num() + (bRealFaceReapplyPending ? 1 : 0);
}

void AFM27LiveBridgeActor::QueueRealFaceLoad(int32 UniqueId, const FString& GlbPath)
{
	for (const TObjectPtr<UFM27RealFaceLoadTask>& Existing : RealFaceLoadQueue)
	{
		if (Existing && Existing->UniqueId == UniqueId)
		{
			return;
		}
	}
	for (const TObjectPtr<UFM27RealFaceLoadTask>& Existing : RealFaceLoadsInFlight)
	{
		if (Existing && Existing->UniqueId == UniqueId)
		{
			return;
		}
	}
	if (!ResolveRealFaceBodySkeleton())
	{
		UE_LOG(LogTemp, Warning, TEXT("FM27LiveBridge: no body skeleton for RealFaces head %d."), UniqueId);
		return;
	}
	UFM27RealFaceLoadTask* Task = NewObject<UFM27RealFaceLoadTask>(GetTransientPackage());
	Task->Owner = this;
	Task->UniqueId = UniqueId;
	Task->GlbPath = GlbPath;
	RealFaceLoadQueue.Add(Task);
	if (!bRealFaceBatchActive)
	{
		bRealFaceBatchActive = true;
		RealFaceBatchStartSec = FPlatformTime::Seconds();
		RealFaceBatchLongestFrameMs = 0.0;
		RealFaceBatchFrames = 0;
		RealFaceBatchHeads = 0;
	}
}

static TAutoConsoleVariable<int32> CVarFM27HeadsKept(
	TEXT("r.FM27.HeadsKept"), 45,
	TEXT("How many players' heads stay in memory. Above that, heads of players who are not on the pitch are let go. 0: keep all, as before."));

void AFM27LiveBridgeActor::PumpRealFaceLoads()
{
	const double Now = FPlatformTime::Seconds();
	if (bRealFaceBatchActive && RealFaceLastPumpSec > 0.0)
	{
		RealFaceBatchLongestFrameMs = FMath::Max(RealFaceBatchLongestFrameMs, (Now - RealFaceLastPumpSec) * 1000.0);
		++RealFaceBatchFrames;
	}
	RealFaceLastPumpSec = Now;

	for (UglTFRuntimeAsset* Done : RealFaceAssetsToUnroot)
	{
		if (Done)
		{
			Done->RemoveFromRoot();
		}
	}
	RealFaceAssetsToUnroot.Reset();

	if (!bRealFaceBatchActive && RealFaceLoadQueue.Num() == 0 && RealFaceLoadsInFlight.Num() == 0 && !bRealFaceReapplyPending)
	{
		return;
	}

	// The glTFRuntime callbacks are game-thread tasks. A normal engine tick runs them before Tick. Callers that poll in their
	// own loop (the editor Python scripts) never return to the engine, so run them here, but only when not nested in a task.
	if (!bIsInsideActorTick && RealFaceLoadsInFlight.Num() > 0 && !FTaskGraphInterface::Get().IsThreadProcessingTasks(ENamedThreads::GameThread))
	{
		FTaskGraphInterface::Get().ProcessThreadUntilIdle(ENamedThreads::GameThread);
	}

	if (RealFaceLoadQueue.Num() == 0 && RealFaceLoadsInFlight.Num() == 0 && !bRealFaceReapplyPending)
	{
		// The frame that mounted the last head has been counted above (this pump is the next one).
		bRealFaceBatchActive = false;
		UE_LOG(LogTemp, Display, TEXT("[RealFace] async loads done: %d heads in %.2f s, longest frame %.1f ms over %d frames"),
			RealFaceBatchHeads, Now - RealFaceBatchStartSec, RealFaceBatchLongestFrameMs, RealFaceBatchFrames);

		// Before, every head of every match stayed until UE5 was closed. Unreal frees what is let go with its next clean-up.
		const int32 HeadsKept = CVarFM27HeadsKept.GetValueOnGameThread();
		if (HeadsKept > 0 && RealFaceSkeletalMeshCache.Num() > HeadsKept)
		{
			TSet<int32> OnPitch;
			for (const int32 Id : EntityLastUniqueIds)
			{
				OnPitch.Add(Id);
			}
			for (const int32 Id : EntityMountedRealFaceId)
			{
				OnPitch.Add(Id);
			}
			TArray<int32> Heads;
			RealFaceSkeletalMeshCache.GenerateKeyArray(Heads);
			int32 LetGo = 0;
			for (const int32 Id : Heads)
			{
				if (RealFaceSkeletalMeshCache.Num() <= HeadsKept)
				{
					break;
				}
				if (!OnPitch.Contains(Id))
				{
					RealFaceSkeletalMeshCache.Remove(Id);
					RealFaceSkinTexCache.Remove(Id);
					RealFaceHairTexCache.Remove(Id);
					RealFaceNeckTexCache.Remove(Id);
					++LetGo;
				}
			}
			UE_LOG(LogTemp, Display, TEXT("[RealFace] %d heads of earlier matches let go, %d kept"), LetGo, RealFaceSkeletalMeshCache.Num());
		}
		return;
	}

	// Watchdog: a load that never calls back must not hold a slot (or GetPendingRealFaceLoadCount) forever.
	constexpr double RealFaceLoadTimeoutSec = 30.0;
	for (int32 k = RealFaceLoadsInFlight.Num() - 1; k >= 0; --k)
	{
		UFM27RealFaceLoadTask* Stuck = RealFaceLoadsInFlight[k];
		if (!Stuck)
		{
			RealFaceLoadsInFlight.RemoveAt(k);
		}
		else if (Now - Stuck->StageStartSec > RealFaceLoadTimeoutSec)
		{
			UE_LOG(LogTemp, Warning, TEXT("[RealFace] %d load timed out after %.0f s, using the fallback head (%s)"), Stuck->UniqueId, RealFaceLoadTimeoutSec, *Stuck->GlbPath);
			MissingRealFaceIds.Add(Stuck->UniqueId);
			RealFaceLoadsInFlight.RemoveAt(k);
			++RealFaceBatchHeads;
			Stuck->Abandon();
		}
	}

	const int32 MaxConcurrent = FMath::Max(1, MaxConcurrentRealFaceLoads);
	while (RealFaceLoadQueue.Num() > 0 && RealFaceLoadsInFlight.Num() < MaxConcurrent)
	{
		UFM27RealFaceLoadTask* Task = RealFaceLoadQueue[0];
		RealFaceLoadQueue.RemoveAt(0);
		if (!Task)
		{
			continue;
		}
		RealFaceLoadsInFlight.Add(Task);
		Task->MarkInFlight();
		Task->RequestSec = FPlatformTime::Seconds();
		Task->StageStartSec = Task->RequestSec;
		FglTFRuntimeConfig LoaderConfig;
		FillRealFaceLoaderConfig(LoaderConfig);
		// Not glTFLoadAssetFromFilenameAsync: it holds an unrooted asset pointer during the parse. The asset is created here and
		// rooted through the task; the worker captures only values and a weak task pointer.
		Task->SetAsset(NewObject<UglTFRuntimeAsset>());
		Async(EAsyncExecution::Thread, [Filename = Task->GlbPath, LoaderConfig, WeakTask = TWeakObjectPtr<UFM27RealFaceLoadTask>(Task)]()
		{
			TSharedPtr<FglTFRuntimeParser> Parser = FglTFRuntimeParser::FromFilename(Filename, LoaderConfig);
			AsyncTask(ENamedThreads::GameThread, [Parser, WeakTask]()
			{
				if (UFM27RealFaceLoadTask* LiveTask = WeakTask.Get())
				{
					LiveTask->OnParsed(Parser);
				}
			});
		});
	}

	// Mount heads that finished loading, for entities whose current uid is that head and that do not show it yet.
	// A bounded number per pump keeps a burst of finished heads from landing in one frame.
	if (bRealFaceReapplyPending)
	{
		bRealFaceReapplyPending = false;
		if (Reader.HasValidMeta())
		{
			constexpr int32 MaxMountsPerPump = 2;
			const FFM27MatchMetaBlock& Meta = Reader.GetCachedMeta();
			int32 Mounted = 0;
			for (int32 i = 0; i < static_cast<int32>(FM27_MAX_ENTITIES); ++i)
			{
				if (i >= static_cast<int32>(Meta.EntityDescriptorCount) || !bUsingThreeSlotHumanMesh
					|| !EntityPoseComps.IsValidIndex(i) || !EntityPoseComps[i]
					|| !EntityRealFaceComps.IsValidIndex(i) || !EntityRealFaceComps[i])
				{
					continue;
				}
				const int32 WantId = EntityLastUniqueIds[i];
				if (WantId <= 0 || EntityMountedRealFaceId[i] == WantId || Meta.Entities[i].UniqueId != WantId
					|| !RealFaceSkeletalMeshCache.Contains(WantId))
				{
					continue;
				}
				if (Mounted >= MaxMountsPerPump)
				{
					bRealFaceReapplyPending = true;
					break;
				}
				ApplyEntityHeadAndHair(i, Meta.Entities[i], Meta.EntityAppearances[i], EntityIsFemale[i]);
				++Mounted;
			}
		}
	}
}

void AFM27LiveBridgeActor::FinishRealFaceLoadTask(UFM27RealFaceLoadTask* Task)
{
	RealFaceLoadsInFlight.Remove(Task);
	++RealFaceBatchHeads;
	if (UglTFRuntimeAsset* StillRooted = Task->Release())
	{
		RealFaceAssetsToUnroot.Add(StillRooted);
	}
}

void AFM27LiveBridgeActor::HandleRealFaceParsed(UFM27RealFaceLoadTask* Task, TSharedPtr<FglTFRuntimeParser> Parser)
{
	UglTFRuntimeAsset* Asset = Task->Asset;
	if (Asset && Parser.IsValid() && Asset->SetParser(Parser.ToSharedRef()))
	{
		HandleRealFaceAssetLoaded(Task, Asset);
	}
	else
	{
		HandleRealFaceAssetLoaded(Task, nullptr);
	}
}

void AFM27LiveBridgeActor::HandleRealFaceAssetLoaded(UFM27RealFaceLoadTask* Task, UglTFRuntimeAsset* Asset)
{
	Task->AssetSec = FPlatformTime::Seconds();
	Task->StageStartSec = Task->AssetSec;
	USkeleton* BodySkeleton = ResolveRealFaceBodySkeleton();
	if (!Asset || !BodySkeleton)
	{
		UE_LOG(LogTemp, Warning, TEXT("FM27LiveBridge: RealFaces head %d failed to parse (%s)."), Task->UniqueId, *Task->GlbPath);
		MissingRealFaceIds.Add(Task->UniqueId);
		FinishRealFaceLoadTask(Task);
		return;
	}
	Task->SetAsset(Asset);
	FglTFRuntimeSkeletalMeshConfig MeshConfig;
	FillRealFaceMeshConfig(MeshConfig, this, BodySkeleton);
	FglTFRuntimeSkeletalMeshAsync OnMesh;
	OnMesh.BindUFunction(Task, GET_FUNCTION_NAME_CHECKED(UFM27RealFaceLoadTask, OnMeshLoaded));
	Asset->LoadSkeletalMeshAsync(0, 0, OnMesh, MeshConfig);
}

void AFM27LiveBridgeActor::HandleRealFaceMeshLoaded(UFM27RealFaceLoadTask* Task, USkeletalMesh* Mesh)
{
	const double T0 = FPlatformTime::Seconds();
	Task->MeshSec = T0;
	const int32 UniqueId = Task->UniqueId;
	USkeleton* BodySkeleton = ResolveRealFaceBodySkeleton();
	if (!Mesh || !Task->Asset || !BodySkeleton)
	{
		UE_LOG(LogTemp, Warning, TEXT("FM27LiveBridge: RealFaces head %d failed to load as a skeletal mesh (%s)."), UniqueId, *Task->GlbPath);
		MissingRealFaceIds.Add(UniqueId);
		FinishRealFaceLoadTask(Task);
		return;
	}

	UTexture* SkinTex = nullptr;
	UTexture* HairTex = nullptr;
	UTexture* NeckTex = nullptr;
	CompleteRealFaceLoad(UniqueId, Task->Asset, Mesh, BodySkeleton, SkinTex, HairTex, NeckTex);
	const double T1 = FPlatformTime::Seconds();
	UE_LOG(LogTemp, Display, TEXT("[RealFace] %d async load ms: parse %.1f, skeletal mesh %.1f, game-thread tail (textures, neck, caches) %.1f, total %.1f"),
		UniqueId, (Task->AssetSec - Task->RequestSec) * 1000.0, (Task->MeshSec - Task->AssetSec) * 1000.0, (T1 - T0) * 1000.0, (T1 - Task->RequestSec) * 1000.0);
	FinishRealFaceLoadTask(Task);
	bRealFaceReapplyPending = true;
}

USkeletalMesh* AFM27LiveBridgeActor::LoadOrGetRealFaceMesh(int32 UniqueId, UTexture*& OutSkinTex, UTexture*& OutHairTex, UTexture*& OutNeckTex)
{
	OutSkinTex = nullptr;
	OutHairTex = nullptr;
	OutNeckTex = nullptr;
	if (UniqueId <= 0)
	{
		return nullptr;
	}
	if (TObjectPtr<USkeletalMesh>* Found = RealFaceSkeletalMeshCache.Find(UniqueId))
	{
		if (TObjectPtr<UTexture>* SkinFound = RealFaceSkinTexCache.Find(UniqueId))
		{
			OutSkinTex = SkinFound->Get();
		}
		if (TObjectPtr<UTexture>* HairFound = RealFaceHairTexCache.Find(UniqueId))
		{
			OutHairTex = HairFound->Get();
		}
		if (TObjectPtr<UTexture>* NeckFound = RealFaceNeckTexCache.Find(UniqueId))
		{
			OutNeckTex = NeckFound->Get();
		}
		return Found->Get();
	}
	if (MissingRealFaceIds.Contains(UniqueId))
	{
		return nullptr;
	}

	const FString FacesDir = ResolveEffectiveFacesDir();
	const FString GlbPath = FPaths::Combine(FacesDir, FString::Printf(TEXT("%d.glb"), UniqueId));
	if (!FPaths::FileExists(GlbPath))
	{
		MissingRealFaceIds.Add(UniqueId);
		return nullptr;
	}

	if (bAsyncRealFaceLoads)
	{
		// Queued; PumpRealFaceLoads loads it and mounts it later. The caller shows the fallback head meanwhile.
		QueueRealFaceLoad(UniqueId, GlbPath);
		return nullptr;
	}

	FglTFRuntimeConfig LoaderConfig;
	FillRealFaceLoaderConfig(LoaderConfig);
	const double LoadT0 = FPlatformTime::Seconds();
	UglTFRuntimeAsset* Asset = UglTFRuntimeFunctionLibrary::glTFLoadAssetFromFilename(GlbPath, false, LoaderConfig);
	const double LoadT1 = FPlatformTime::Seconds();
	if (!Asset)
	{
		MissingRealFaceIds.Add(UniqueId);
		return nullptr;
	}

	USkeleton* BodySkeleton = ResolveRealFaceBodySkeleton();
	if (!BodySkeleton)
	{
		UE_LOG(LogTemp, Warning, TEXT("FM27LiveBridge: no body skeleton for RealFaces head %d."), UniqueId);
		return nullptr;
	}

	FglTFRuntimeSkeletalMeshConfig MeshConfig;
	FillRealFaceMeshConfig(MeshConfig, this, BodySkeleton);

	USkeletalMesh* FaceMesh = Asset->LoadSkeletalMesh(0, 0, MeshConfig);
	const double LoadT2 = FPlatformTime::Seconds();
	if (!FaceMesh)
	{
		UE_LOG(LogTemp, Warning, TEXT("FM27LiveBridge: RealFaces head %d failed to load as a skeletal mesh (%s)."), UniqueId, *GlbPath);
		MissingRealFaceIds.Add(UniqueId);
		return nullptr;
	}

	CompleteRealFaceLoad(UniqueId, Asset, FaceMesh, BodySkeleton, OutSkinTex, OutHairTex, OutNeckTex);
	const double LoadT3 = FPlatformTime::Seconds();
	UE_LOG(LogTemp, Display, TEXT("[RealFace] %d load ms: parse %.1f, skeletal mesh %.1f, neck texture %.1f, total %.1f"),
		UniqueId, (LoadT1 - LoadT0) * 1000.0, (LoadT2 - LoadT1) * 1000.0, (LoadT3 - LoadT2) * 1000.0, (LoadT3 - LoadT0) * 1000.0);
	return FaceMesh;
}

void AFM27LiveBridgeActor::ApplyEntityHeadAndHair(
	int32 EntityIdx,
	const FFM27EntityDescriptor& Desc,
	const FFM27EntityAppearance& App,
	bool bIsFemale)
{
	if (!EntityActors.IsValidIndex(EntityIdx))
	{
		return;
	}
	UStaticMeshComponent* FallbackHeadComp = EntityFallbackHeadComps.IsValidIndex(EntityIdx) ? EntityFallbackHeadComps[EntityIdx] : nullptr;
	UStaticMeshComponent* FallbackHairComp = EntityFallbackHairComps.IsValidIndex(EntityIdx) ? EntityFallbackHairComps[EntityIdx] : nullptr;
	USkeletalMeshComponent* RealFaceComp = EntityRealFaceComps.IsValidIndex(EntityIdx) ? EntityRealFaceComps[EntityIdx] : nullptr;
	UFM27PoseableMeshComponent* LeaderComp = EntityPoseComps.IsValidIndex(EntityIdx) ? EntityPoseComps[EntityIdx] : nullptr;

	UTexture* SkinTex = nullptr;
	UTexture* HairTex = nullptr;
	UTexture* NeckTex = nullptr;
	USkeletalMesh* RealFaceMesh = (bUsingThreeSlotHumanMesh && LeaderComp) ? LoadOrGetRealFaceMesh(Desc.UniqueId, SkinTex, HairTex, NeckTex) : nullptr;

	if (RealFaceMesh && RealFaceComp)
	{
		const bool bNewMount = EntityMountedRealFaceId[EntityIdx] != Desc.UniqueId || RealFaceComp->GetSkeletalMeshAsset() != RealFaceMesh;
		if (bNewMount)
		{
			RealFaceComp->EmptyOverrideMaterials();
			RealFaceComp->SetSkinnedAssetAndUpdate(RealFaceMesh, true);
			// Hidden sections live in the component's LODInfo, which survives a mesh swap with the same LOD count:
			// show every slot of the new head first (a previous head's hidden band index may be this head's hair).
			for (int32 LodIdx = 0; LodIdx < RealFaceMesh->GetLODNum(); ++LodIdx)
			{
				RealFaceComp->ShowAllMaterialSections(LodIdx);
			}
			if (RealFaceSkinBaseMaterial && SkinTex)
			{
				UMaterialInstanceDynamic* SkinMid = UMaterialInstanceDynamic::Create(RealFaceSkinBaseMaterial, RealFaceComp);
				if (SkinMid)
				{
					SkinMid->SetTextureParameterValue(TEXT("FaceTexture"), SkinTex);
					SkinMid->SetScalarParameterValue(TEXT("Roughness"), LastSkinWetRgh);
					RealFaceComp->SetMaterial(0, SkinMid);
				}
			}
			else if (RealFaceMesh->GetMaterials().IsValidIndex(0) && RealFaceMesh->GetMaterials()[0].MaterialInterface)
			{
				RealFaceComp->SetMaterial(0, RealFaceMesh->GetMaterials()[0].MaterialInterface);
			}
			// Neck bands use the face material; UpdateRealFaceNeckBands picks the visible one.
			if (UMaterialInterface* FaceSlotMat = RealFaceComp->GetMaterial(0))
			{
				for (int32 BandBodyType = 0; BandBodyType < 5; ++BandBodyType)
				{
					const int32 BandSlot = FindRealFaceNeckBandSlot(RealFaceMesh, BandBodyType);
					if (BandSlot != INDEX_NONE)
					{
						RealFaceComp->SetMaterial(BandSlot, FaceSlotMat);
					}
				}
			}
			const int32 HairSlot = FindRealFaceHairSlot(RealFaceMesh);
			if (HairSlot != INDEX_NONE)
			{
				if (RealFaceHairBaseMaterial && HairTex)
				{
					UMaterialInstanceDynamic* HairMid = UMaterialInstanceDynamic::Create(RealFaceHairBaseMaterial, RealFaceComp);
					if (HairMid)
					{
						HairMid->SetTextureParameterValue(TEXT("HairTexture"), HairTex);
						RealFaceComp->SetMaterial(HairSlot, HairMid);
					}
				}
				else if (RealFaceMesh->GetMaterials()[HairSlot].MaterialInterface)
				{
					RealFaceComp->SetMaterial(HairSlot, RealFaceMesh->GetMaterials()[HairSlot].MaterialInterface);
				}
			}
#if WITH_EDITOR
			for (int32 MatIdx = 0; MatIdx < RealFaceComp->GetNumMaterials(); ++MatIdx)
			{
				if (UMaterialInterface* Mat = RealFaceComp->GetMaterial(MatIdx))
				{
					Mat->CacheShaders(EMaterialShaderPrecompileMode::Default);
					Mat->EnsureIsComplete();
				}
			}
#endif
			EntityMountedRealFaceId[EntityIdx] = Desc.UniqueId;
			EntityNeckBandShown[EntityIdx] = -1;
		}
		// Neck: a RealFace with a neck texture gets one skin MID (per entity), which ApplyBodyNeckMaterial puts on the
		// body's Neck slot. Without a neck texture the id is cleared so the body skin is used again.
		if (NeckTex && RealFaceSkinBaseMaterial && EntityNeckMats.IsValidIndex(EntityIdx))
		{
			if (!EntityNeckMats[EntityIdx])
			{
				EntityNeckMats[EntityIdx] = UMaterialInstanceDynamic::Create(RealFaceSkinBaseMaterial, this);
			}
			if (UMaterialInstanceDynamic* NeckMid = EntityNeckMats[EntityIdx])
			{
				NeckMid->SetTextureParameterValue(TEXT("FaceTexture"), NeckTex);
				// Copy SkinTint and Roughness from the face MID so the neck matches the face. Skipped if the face has no such parameter.
				if (UMaterialInstanceDynamic* FaceMid = Cast<UMaterialInstanceDynamic>(RealFaceComp->GetMaterial(0)))
				{
					FLinearColor SkinTint;
					if (FaceMid->GetVectorParameterValue(FMaterialParameterInfo(TEXT("SkinTint")), SkinTint))
					{
						NeckMid->SetVectorParameterValue(TEXT("SkinTint"), SkinTint);
					}
					float FaceRoughness = 0.0f;
					if (FaceMid->GetScalarParameterValue(FMaterialParameterInfo(TEXT("Roughness")), FaceRoughness))
					{
						NeckMid->SetScalarParameterValue(TEXT("Roughness"), FaceRoughness);
					}
				}
				EntityNeckMatUniqueId[EntityIdx] = Desc.UniqueId;
				const FLinearColor* FaceTone = RealFaceSkinToneCache.Find(Desc.UniqueId);
				if (FaceTone && EntitySkinMats.IsValidIndex(EntityIdx) && EntitySkinMats[EntityIdx])
				{
					EntitySkinMats[EntityIdx]->SetVectorParameterValue(TEXT("SkinColor"), *FaceTone);
					EntitySkinTone[EntityIdx] = *FaceTone;
				}
			}
			else
			{
				EntityNeckMatUniqueId[EntityIdx] = 0;
			}
		}
		else
		{
			EntityNeckMatUniqueId[EntityIdx] = 0;
		}
		// Re-link every call: a head swap or a body-type swap on the leader both invalidate the bone map.
		RealFaceComp->SetLeaderPoseComponent(LeaderComp, true);
		RealFaceComp->SetVisibility(true, false);
		UpdateRealFaceEyes(EntityIdx, bNewMount);
		if (FallbackHeadComp)
		{
			FallbackHeadComp->SetVisibility(false, false);
		}
		if (FallbackHairComp)
		{
			FallbackHairComp->SetVisibility(false, false);
		}
		ClearEntityOwnFace(EntityIdx);
		ClearEntityOwnHair(EntityIdx);
		UpdateBodyHeadSections(EntityIdx);
		return;
	}

	EntityMountedRealFaceId[EntityIdx] = -1;
	EntityNeckBandShown[EntityIdx] = -1;
	if (RealFaceComp)
	{
		RealFaceComp->SetVisibility(false, false);
	}
	UpdateRealFaceEyes(EntityIdx, false);
	const bool bBodyHasOwnHead = EntityPoseComps.IsValidIndex(EntityIdx) && BodyHasHeadSlot(EntityPoseComps[EntityIdx]);
	const bool bShowFallbackHead = bUsingThreeSlotHumanMesh && (FallbackHeadMeshAsset != nullptr) && !bBodyHasOwnHead;
	if (FallbackHeadComp)
	{
		FallbackHeadComp->SetVisibility(bShowFallbackHead, false);
		if (bShowFallbackHead && EntitySkinMats.IsValidIndex(EntityIdx) && EntitySkinMats[EntityIdx])
		{
			FallbackHeadComp->SetMaterial(0, EntitySkinMats[EntityIdx]);
		}
	}
	if (bBodyHasOwnHead)
	{
		ApplyEntityOwnFace(EntityIdx, Desc, App, bIsFemale);	// before the hair, which is painted on this skin
	}
	else
	{
		ClearEntityOwnFace(EntityIdx);
	}
	const bool bOwnHair = bEpicHair && bBodyHasOwnHead && ApplyEntityOwnHair(EntityIdx, Desc, App, bIsFemale, ResolveHairLinearColor(App));
	if (!bOwnHair)
	{
		ClearEntityOwnHair(EntityIdx);	// no beard or painted hair left over from an earlier look
	}
	if (!bOwnHair && FallbackHairComp)
	{
		const int32 HairIdx = ResolveHairMeshIndex(App, bIsFemale);
		const bool bAllowFallbackHair = bUsingThreeSlotHumanMesh && (bBodyHasOwnHead || FallbackHeadMeshAsset != nullptr);
		UStaticMesh* HairMesh = (bAllowFallbackHair && HairIdx >= 0 && FallbackHairMeshes.IsValidIndex(HairIdx))
			? FallbackHairMeshes[HairIdx].Get()
			: nullptr;
		if (HairMesh)
		{
			if (bBodyHasOwnHead)
			{
				const int32 BtIdx = (EntityIdx >= 0 && EntityIdx < static_cast<int32>(FM27_MAX_ENTITIES)) ? EntityBodyType[EntityIdx] : 2;
				FVector HairLoc;
				FVector HairScale;
				GetBodyHeadHairTransform(bIsFemale, BtIdx, HairLoc, HairScale);
				FallbackHairComp->SetRelativeLocation(HairLoc);
				FallbackHairComp->SetRelativeScale3D(HairScale);
			}
			else
			{
				FallbackHairComp->SetRelativeLocation(FVector(0.0, -5.0, FallbackHeadOffsetZCm));
				FallbackHairComp->SetRelativeScale3D(FVector::OneVector);
			}
			FallbackHairComp->SetStaticMesh(HairMesh);
			if (EntityHairMats.IsValidIndex(EntityIdx) && EntityHairMats[EntityIdx])
			{
				EntityHairMats[EntityIdx]->SetVectorParameterValue(TEXT("HairColor"), ResolveHairLinearColor(App));
				FallbackHairComp->SetMaterial(0, EntityHairMats[EntityIdx]);
			}
			FallbackHairComp->SetVisibility(true, false);
		}
		else
		{
			FallbackHairComp->SetVisibility(false, false);
		}
	}
	UpdateBodyHeadSections(EntityIdx);
}

void AFM27LiveBridgeActor::ApplyKitMetadata(const FFM27MatchMetaBlock& Meta)
{
	auto ApplyBlock = [this](int32 PairIdx, const FFM27KitColorsBlock& Kit, int32 TeamId, int8 KitType, bool bGK)
	{
		const FLinearColor ShortsCol = SrgbFloatsToLinearColor(Kit.ShortsBg);
		const FLinearColor ShirtCol = SrgbFloatsToLinearColor(Kit.ShirtBg);
		TeamShirtColors[PairIdx] = ShirtCol;
		TeamNumberColors[PairIdx] = PickContrastingNumberColor(Kit.ShirtNumber, ShirtCol);

		UTexture2D* KitTex = ResolveKitTextureForTeam(TeamId, KitType, bGK);
		NoteKitForOfficials(PairIdx, KitTex, ShirtCol);
		const float UseTex = (KitTex != nullptr) ? 1.0f : 0.0f;

		if (KitShortsMats.IsValidIndex(PairIdx) && KitShortsMats[PairIdx])
		{
			KitShortsMats[PairIdx]->SetVectorParameterValue(TEXT("BaseColor"), ShortsCol);
			if (KitTex)
			{
				KitShortsMats[PairIdx]->SetTextureParameterValue(TEXT("KitTexture"), KitTex);
			}
			KitShortsMats[PairIdx]->SetScalarParameterValue(TEXT("UseKitTexture"), UseTex);
		}
		if (KitShirtMats.IsValidIndex(PairIdx) && KitShirtMats[PairIdx])
		{
			KitShirtMats[PairIdx]->SetVectorParameterValue(TEXT("BaseColor"), ShirtCol);
			if (KitTex)
			{
				KitShirtMats[PairIdx]->SetTextureParameterValue(TEXT("KitTexture"), KitTex);
			}
			KitShirtMats[PairIdx]->SetScalarParameterValue(TEXT("UseKitTexture"), UseTex);
			// FM27's number colour belongs to its own kit; the loaded kit art can have another back colour.
			const FLinearColor* BackCol = KitTex ? KitBackPanelColors.Find(KitTex) : nullptr;
			const FLinearColor PrintCol = PickContrastingNumberColor(Kit.ShirtNumber, BackCol ? *BackCol : ShirtCol);
			KitShirtMats[PairIdx]->SetVectorParameterValue(TEXT("NumberColor"), PrintCol);
			const FKitPrintPlaces* Places = KitTex ? KitPrintPlaces.Find(KitTex) : nullptr;
			KitShirtMats[PairIdx]->SetVectorParameterValue(TEXT("ShortsNumberColor"), PickContrastingNumberColor(Kit.ShirtNumber, Places ? Places->Shorts : ShortsCol));
			KitShirtMats[PairIdx]->SetVectorParameterValue(TEXT("PrintLine"), GetPrintLine(KitTex, PrintCol));
		}
	};

	ApplyBlock(0, Meta.HomeOutfield, Meta.HomeTeamId, Meta.HomeOutfieldKitType, false);
	ApplyBlock(1, Meta.HomeGoalkeeper, Meta.HomeTeamId, Meta.HomeGoalkeeperKitType, true);
	ApplyBlock(2, Meta.AwayOutfield, Meta.AwayTeamId, Meta.AwayOutfieldKitType, false);
	ApplyBlock(3, Meta.AwayGoalkeeper, Meta.AwayTeamId, Meta.AwayGoalkeeperKitType, true);

	for (uint32 i = 0; i < FM27_MAX_ENTITIES; ++i)
	{
		if (i >= Meta.EntityDescriptorCount || i >= static_cast<uint32>(EntityPoseComps.Num()))
		{
			continue;
		}

		const FFM27EntityDescriptor& Desc = Meta.Entities[i];
		if (Desc.UniqueId != EntityLastUniqueIds[i])
		{
			EntityPoseStates[i].Reset();
			bHasEntityPrevPos[i] = false;
			EntityVelCmPerSec[i] = FVector::ZeroVector;
			EntityLowerStain[i] = 0.0f;
			EntityUpperStain[i] = 0.0f;
			EntityExertion[i] = 0.0f;
			EntityStainSide[i] = 0.0f;
			EntityLastSlideStainSec[i] = -10.0;
			EntityLastUniqueIds[i] = Desc.UniqueId;
			PushPlayerSurfaceCustomData(static_cast<int32>(i), true);
		}

		const bool bWantFemale = ResolveEntityIsFemale(Desc, Meta.EntityAppearances[i]) && bFemaleRigReady;
		const int32 WantBodyType = ResolveBodyTypeIndex(Meta.EntityAppearances[i].BodyType, Desc.HeightMetres, Desc.WeightKilograms);
		bool bMeshSwapped = false;
		if (EntityIsFemale[i] != bWantFemale || EntityBodyType[i] != WantBodyType)
		{
			const bool bGenderChanged = (EntityIsFemale[i] != bWantFemale);
			EntityIsFemale[i] = bWantFemale;
			EntityBodyType[i] = WantBodyType;
			if (UFM27PoseableMeshComponent* PoseComp = EntityPoseComps[i])
			{
				USkeletalMesh* TargetMesh = nullptr;
				if (bWantFemale && FemaleBodyTypeMeshes.IsValidIndex(WantBodyType) && FemaleBodyTypeMeshes[WantBodyType])
				{
					TargetMesh = FemaleBodyTypeMeshes[WantBodyType].Get();
				}
				else if (!bWantFemale && MaleBodyTypeMeshes.IsValidIndex(WantBodyType) && MaleBodyTypeMeshes[WantBodyType])
				{
					TargetMesh = MaleBodyTypeMeshes[WantBodyType].Get();
				}
				if (!TargetMesh)
				{
					TargetMesh = bWantFemale ? FemalePlayerMeshAsset.Get() : PlayerMeshAsset.Get();
				}
				if (TargetMesh)
				{
					PoseComp->SetSkinnedAssetAndUpdate(TargetMesh, false);
					bMeshSwapped = true;
				}
			}
			if (bGenderChanged)
			{
				if (EntityHeadAnchors.IsValidIndex(i) && EntityHeadAnchors[i])
				{
					EntityHeadAnchors[i]->SetRelativeTransform(bWantFemale ? FemaleHeadAnchorTransform : MaleHeadAnchorTransform);
				}
				EntityPoseStates[i].Reset();
			}
		}

		int32 KitIdx = 4; // Official fallback
		EntityIsGoalkeeper[i] = false;
		EntityKinds[i] = Desc.Kind;
		EntityTeams[i] = Desc.TeamIndex;
		const uint32 SeedHash = static_cast<uint32>(Desc.UniqueId > 0 ? Desc.UniqueId : (static_cast<int32>(i) + 17)) * 2654435761u;
		EntityStainSeed[i] = static_cast<float>(SeedHash % 10000u) * 0.01f;
		if (Desc.Kind == EFM27EntityKindCode::Player)
		{
			const bool bGK = (Desc.Flags & EFM27EntityDescFlags::IsGoalkeeper) != 0;
			EntityIsGoalkeeper[i] = bGK;
			if (Desc.TeamIndex == 0)
			{
				KitIdx = bGK ? 1 : 0;
			}
			else if (Desc.TeamIndex == 1)
			{
				KitIdx = bGK ? 3 : 2;
			}
		}

		if (EntityLastKitPair[i] != KitIdx || bMeshSwapped)
		{
			if (UFM27PoseableMeshComponent* PoseComp = EntityPoseComps[i])
			{
				ApplyPlayerMaterials(static_cast<int32>(i), PoseComp, KitIdx);
				PoseComp->MarkRenderStateDirty();
			}
			EntityLastKitPair[i] = KitIdx;
		}

		if (EntitySkinMats.IsValidIndex(i) && EntitySkinMats[i])
		{
			const FLinearColor SkinLin = ResolveSkinToneLinearColor(Meta.EntityAppearances[i]);
			EntitySkinMats[i]->SetVectorParameterValue(TEXT("SkinColor"), SkinLin);
			EntitySkinTone[i] = SkinLin;
		}
		ApplyEntityHeadAndHair(static_cast<int32>(i), Desc, Meta.EntityAppearances[i], bWantFemale);

		const bool bShowNum = (Desc.Kind == EFM27EntityKindCode::Player) && (Desc.ShirtNumber > 0) && (Desc.ShirtNumber < 100) && (KitIdx < 4);
		EntityShirtNumber[i] = bShowNum ? static_cast<float>(Desc.ShirtNumber) : 0.0f;
		// Boot sets in the rough mix of a professional match: white, black and the bright launch colours.
		static constexpr uint8 kBootStyleMix[16] = { 1, 2, 2, 3, 4, 4, 5, 5, 6, 6, 7, 8, 8, 9, 10, 2 };
		EntityBootStyle[i] = (Desc.Kind == EFM27EntityKindCode::Player) ? static_cast<float>(kBootStyleMix[(SeedHash >> 9) & 15u]) : 0.0f;
	}

	UpdateShirtNames(Meta);
	UpdateKeeperParts();
	UpdateBoots();

	// 0, 0 is open sea: a ground without a place in the game.
	bFeedHasClimate = Meta.ClimateValid == 1u && (Meta.StadiumLatitude != 0.0f || Meta.StadiumLongitude != 0.0f) && FMath::Abs(Meta.TemperatureC) < 55.0f && FMath::Abs(Meta.StadiumLatitude) <= 90.0f && FMath::Abs(Meta.StadiumLongitude) <= 180.0f;
	FeedTemperatureC = Meta.TemperatureC;
	FeedLatitude = Meta.StadiumLatitude;
	FeedLongitude = Meta.StadiumLongitude;
	FeedDayOfYear = Meta.WeatherDay;
	ApplyLightingAndWeather(
		Meta.TimeOfDay,
		Meta.WetnessStrength,
		Meta.PitchPattern,
		Meta.FogDensity,
		Meta.WindStrength,
		Meta.PrecipitationType,
		Meta.PrecipitationIntensity);
	ApplyGoalNetAppearance();
	CrowdHomePrimary = TeamShirtColors[0];
	CrowdHomeSecondary = TeamNumberColors[0];
	CrowdAwayPrimary = TeamShirtColors[2];
	CrowdAwaySecondary = TeamNumberColors[2];
	RebuildCrowdTendencyProps();
	UpdateCrowdShaderParams();
	if (Meta.HomeTeamId != LastLoadedHomeTeamId || Meta.StadiumId != LastLoadedStadiumId)
	{
		LastLoadedHomeTeamId = Meta.HomeTeamId;
		LastLoadedStadiumId = Meta.StadiumId;
		ResolveAndLoadStadiumForTeam(Meta.HomeTeamId, Meta.StadiumId);
	}

#if WITH_EDITOR
	if (UWorld* World = GetWorld(); World && !World->IsGameWorld())
	{
		FAssetCompilingManager::Get().FinishAllCompilation();	// face and hair pictures first used by this match
		if (GShaderCompilingManager)
		{
			GShaderCompilingManager->FinishAllCompilation();
		}
		World->SendAllEndOfFrameUpdates();
		FlushRenderingCommands();
	}
#endif
}

#if WITH_EDITOR
bool AFM27LiveBridgeActor::TestLoadGltfMeshFile(const FString& GlbPath, const FVector& SpawnLocCm, const FRotator& SpawnRotDeg)
{
	if (IsValid(TestGltfPreviewActor))
	{
		TestGltfPreviewActor->Destroy();
		TestGltfPreviewActor = nullptr;
	}
	if (GlbPath.IsEmpty())
	{
		return true;
	}
	UWorld* World = GetWorld();
	if (!World || !FPaths::FileExists(GlbPath))
	{
		return false;
	}

	FglTFRuntimeConfig LoaderConfig;
	LoaderConfig.TransformBaseType = EglTFRuntimeTransformBaseType::Default;
	LoaderConfig.SceneScale = 100.0f;
	LoaderConfig.bAllowExternalFiles = true;

	UglTFRuntimeAsset* Asset = UglTFRuntimeFunctionLibrary::glTFLoadAssetFromFilename(GlbPath, false, LoaderConfig);
	if (!Asset)
	{
		return false;
	}

	FActorSpawnParameters SpawnParams;
	SpawnParams.ObjectFlags |= RF_Transient;
	SpawnParams.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
	AActor* Host = World->SpawnActor<AActor>(AActor::StaticClass(), SpawnLocCm, SpawnRotDeg, SpawnParams);
	if (!Host)
	{
		return false;
	}
#if WITH_EDITOR
	Host->SetActorLabel(TEXT("TestGltfPreviewHead"));
#endif
	USceneComponent* RootComp = NewObject<USceneComponent>(Host, TEXT("TestGltfRoot"));
	Host->SetRootComponent(RootComp);
	RootComp->SetWorldLocationAndRotation(SpawnLocCm, SpawnRotDeg);
	RootComp->RegisterComponent();

	FglTFRuntimeStaticMeshConfig MeshConfig;
	MeshConfig.bBuildSimpleCollision = false;
	MeshConfig.bBuildComplexCollision = false;
	MeshConfig.MaterialsConfig.bGeneratesMipMaps = true;
	MeshConfig.MaterialsConfig.SpecularFactor = 0.5f;

	FglTFRuntimeScene DefaultScene;
	TArray<FglTFRuntimeScene> Scenes;
	if (Asset->GetDefaultScene(DefaultScene))
	{
		Scenes.Add(DefaultScene);
	}
	else
	{
		Scenes = Asset->GetScenes();
	}

	TSet<int32> Visited;
	int32 LoadedMeshes = 0;
	for (const FglTFRuntimeScene& Sc : Scenes)
	{
		for (int32 RootIdx : Sc.RootNodesIndices)
		{
			SpawnGltfNodesRecursive(Host, RootComp, Asset, RootIdx, MeshConfig, Visited, LoadedMeshes);
		}
	}
	if (LoadedMeshes == 0)
	{
		Host->Destroy();
		return false;
	}
#if WITH_EDITOR
	if (GShaderCompilingManager)
	{
		GShaderCompilingManager->FinishAllCompilation();
	}
#endif

	TestGltfPreviewActor = Host;
	return true;
}
#endif // WITH_EDITOR
