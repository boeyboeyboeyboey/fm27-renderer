#include "FM27LiveBridgeActor.h"
#include "FM27LiveBridgeModule.h"
#include "FM27PoseableMeshComponent.h"
#include "FM27RealFaceLoadTask.h"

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

namespace
{
	constexpr float MinBroadcastDistanceOffsetCm = -2200.0f;
	constexpr float MaxBroadcastDistanceOffsetCm = 3500.0f;
	constexpr float MinBroadcastHeightOffsetCm = -1850.0f;
	constexpr float MaxBroadcastHeightOffsetCm = 2750.0f;
	constexpr double NativePitchDepthBiasCm = 0.10;
	constexpr double MinNativePitchHalfXcm = 5260.0;
	constexpr double MinNativePitchHalfYcm = 3410.0;

	FTransform GetNativePitchVisualTransform(const UStaticMeshComponent& Pitch, const FVector2D& HalfExtentsCm)
	{
		FTransform Transform = Pitch.GetComponentTransform();
		Transform.AddToTranslation(FVector(0.0, 0.0, -NativePitchDepthBiasCm));
		if (HalfExtentsCm == FVector2D::ZeroVector)
		{
			return Transform;
		}

		// The world-XY marking shader expects the native plane centered on midfield.
		constexpr double CenterToleranceCm = 0.01;
		const FBoxSphereBounds Bounds = Pitch.GetStaticMesh()->GetBounds();
		FVector Scale = Transform.GetScale3D();
		const FVector LocalCenterOffsetCm = Bounds.Origin * Scale;
		const FVector OriginalHalfExtentsCm = Bounds.BoxExtent * Scale.GetAbs();
		if (!Transform.GetRotation().Equals(FQuat::Identity, UE_DOUBLE_SMALL_NUMBER)
			|| !FVector2D(Transform.GetLocation()).IsNearlyZero(CenterToleranceCm)
			|| !FVector2D(LocalCenterOffsetCm).IsNearlyZero(CenterToleranceCm)
			|| OriginalHalfExtentsCm.X < MinNativePitchHalfXcm || OriginalHalfExtentsCm.Y < MinNativePitchHalfYcm)
		{
			return Transform;
		}

		Scale.X *= FMath::Min(1.0, HalfExtentsCm.X / OriginalHalfExtentsCm.X);
		Scale.Y *= FMath::Min(1.0, HalfExtentsCm.Y / OriginalHalfExtentsCm.Y);
		Transform.SetScale3D(Scale);
		return Transform;
	}

	float AdjustBroadcastOffset(float UserOffset, float Delta, double StadiumOffset, float Minimum, float Maximum)
	{
		if (Delta == 0.0f)
		{
			return UserOffset;
		}
		const double Current = FMath::Clamp<double>(StadiumOffset + UserOffset, Minimum, Maximum);
		const double EffectiveMin = FMath::Max<double>(Minimum, StadiumOffset + Minimum);
		const double EffectiveMax = FMath::Min<double>(Maximum, StadiumOffset + Maximum);
		return static_cast<float>(FMath::Clamp(Current + Delta, EffectiveMin, EffectiveMax) - StadiumOffset);
	}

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

	const TCHAR* LightingModeLabel(int32 EffectiveMode)
	{
		if (EffectiveMode == 2)
		{
			return TEXT("Golden");
		}
		if (EffectiveMode == 3)
		{
			return TEXT("Night");
		}
		return TEXT("Day");
	}

	const TCHAR* WeatherModeLabel(int32 Mode)
	{
		switch (Mode)
		{
		case 2: return TEXT("Overcast");
		case 3: return TEXT("Rain");
		case 4: return TEXT("HeavyRain");
		case 5: return TEXT("Snow");
		default: return TEXT("Clear");
		}
	}

	FTransform ComputeSpine03BackNumberTransform(USkeletalMesh* MannyMesh)
	{
		if (!MannyMesh)
		{
			return FTransform::Identity;
		}
		const FReferenceSkeleton& RefSkel = MannyMesh->GetRefSkeleton();
		const int32 NumBones = RefSkel.GetNum();
		const int32 SpineIdx = RefSkel.FindBoneIndex(TEXT("spine_03"));
		if (SpineIdx == INDEX_NONE)
		{
			return FTransform::Identity;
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

		const FQuat QSpineCs = CsRot[SpineIdx];
		// Manny mesh space: +Y is front/chest, -Y is back, +Z is up, +X is mesh-left.
		// /Engine/BasicShapes/Plane: XY quad with +Z normal. Use right-handed (det=+1) basis:
		// Plane +X -> -X_mesh, Plane +Y -> -Z_mesh (V=0 at top of back), Plane +Z -> -Y_mesh (outward normal).
		const FMatrix PlaneBasis(
			FVector(-1.0, 0.0, 0.0),  // Plane +X -> -X_mesh (right-handed det=+1)
			FVector(0.0, 0.0, -1.0),  // Plane +Y -> -Z_mesh (V=0 at top of back, V=1 at bottom)
			FVector(0.0, -1.0, 0.0),  // Plane +Z -> -Y_mesh (outward normal behind back)
			FVector::ZeroVector);
		const FQuat QPlaneMesh = PlaneBasis.ToQuat().GetNormalized();

		const bool bHumanThreeSlot = MannyMesh->GetMaterials().Num() >= 3;
		const FVector BackOffsetCm = bHumanThreeSlot ? FVector(0.0, -13.8, 5.5) : FVector(0.0, -16.8, 5.5);
		const FVector NumScale = bHumanThreeSlot ? FVector(0.34, 0.31, 0.31) : FVector(0.24, 0.24, 0.24);
		const FVector RelLoc = QSpineCs.UnrotateVector(BackOffsetCm);
		const FQuat RelRot = (QSpineCs.Inverse() * QPlaneMesh).GetNormalized();
		return FTransform(RelRot, RelLoc, NumScale);
	}

	// Head offsets above HeadAnchor (Z = 148 cm) that put the top of each head at the body's real height (~181 cm).
	constexpr double FallbackHeadOffsetZCm = 8.7;  // fallback head mesh is 24.4 cm tall

	// Per-variant HeadAnchor-local transforms fitting SM_FM27_Hair_{Short,Medium,Long} (authored on Male_BT2)
	// onto each MetaHuman full-body skull (generated by src/ue5_gate3/fit_fallback_hair.py).
	void GetBodyHeadHairTransform(bool bIsFemale, int32 BodyTypeIdx, FVector& OutRelLoc, FVector& OutScale)
	{
		struct FHairFitEntry
		{
			double Off[3];
			double Scale[3];
		};
		static constexpr FHairFitEntry MaleTable[5] = {
			{ { 0.0, -0.0844, 0.0 }, { 0.97453, 0.97451, 0.98494 } },
			{ { 0.0, -0.0497, 0.0 }, { 0.98981, 0.98978, 0.99395 } },
			{ { 0.0,  0.0000, 0.0 }, { 1.00000, 1.00000, 1.00000 } },
			{ { 0.0,  0.0602, 0.0 }, { 1.01269, 1.01269, 1.00772 } },
			{ { 0.0,  0.2297, 0.0 }, { 1.02347, 1.02347, 1.01401 } },
		};
		static constexpr FHairFitEntry FemaleTable[5] = {
			{ { 0.0, -1.2594, 0.0 }, { 0.93191, 0.93186, 0.96706 } },
			{ { 0.0, -1.1795, 0.0 }, { 0.94123, 0.94124, 0.97112 } },
			{ { 0.0, -1.1029, 0.0 }, { 0.95542, 0.95541, 0.97882 } },
			{ { 0.0, -1.0250, 0.0 }, { 0.96898, 0.96896, 0.98628 } },
			{ { 0.0, -0.8080, 0.0 }, { 0.97810, 0.97810, 0.99097 } },
		};
		const int32 Bt = FMath::Clamp(BodyTypeIdx, 0, 4);
		const FHairFitEntry& Entry = bIsFemale ? FemaleTable[Bt] : MaleTable[Bt];
		OutRelLoc = FVector(Entry.Off[0], Entry.Off[1], Entry.Off[2]);
		OutScale = FVector(Entry.Scale[0], Entry.Scale[1], Entry.Scale[2]);
	}

	FTransform ComputeHeadAnchorTransform(USkeletalMesh* Mesh, FName AttachBoneName)
	{
		if (!Mesh)
		{
			return FTransform::Identity;
		}
		const FReferenceSkeleton& RefSkel = Mesh->GetRefSkeleton();
		const int32 NumBones = RefSkel.GetNum();
		const int32 BoneIdx = RefSkel.FindBoneIndex(AttachBoneName);
		if (BoneIdx == INDEX_NONE)
		{
			return FTransform::Identity;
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

		// Seat HeadAnchor at Z=148.0 cm on the head bone so heads follow head look/tilt
		// counter-rotation while sitting cleanly inside the 146.6-149.8 cm jersey crew collar.
		const FVector DesiredCsPos(0.0, 0.0, 148.0);
		const FQuat BoneRot = CsRot[BoneIdx];
		const FVector RelLoc = BoneRot.UnrotateVector(DesiredCsPos - CsPos[BoneIdx]);
		const FQuat RelRot = BoneRot.Inverse().GetNormalized();
		return FTransform(RelRot, RelLoc, FVector::OneVector);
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
			return kSkinToneLut[App.SkinTone];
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

	bool IsExcludedFallbackStandNodeName(const FString& NodeName)
	{
		const FString Lower = NodeName.ToLower();
		return Lower.Contains(TEXT("roof")) || Lower.Contains(TEXT("wall"))
			|| Lower.Contains(TEXT("fascia")) || Lower.Contains(TEXT("tower"))
			|| Lower.Contains(TEXT("dugout")) || Lower.Contains(TEXT("apron"))
			|| Lower.Contains(TEXT("flood")) || Lower.Contains(TEXT("pylon"))
			|| Lower.Contains(TEXT("bank")) || Lower.Contains(TEXT("adboard"))
			|| Lower.Contains(TEXT("pitch")) || Lower.Contains(TEXT("glass"))
			|| Lower.Contains(TEXT("truss")) || Lower.Contains(TEXT("light"));
	}

	bool IsCrowdSeatNodeName(const FString& NodeName)
	{
		const FString Lower = NodeName.ToLower();
		if (Lower.StartsWith(TEXT("c_front")) || Lower.StartsWith(TEXT("c_back"))
			|| Lower.StartsWith(TEXT("c_left")) || Lower.StartsWith(TEXT("c_right")))
		{
			return true;
		}
		if (Lower.StartsWith(TEXT("c_")) && (Lower.Contains(TEXT("home")) || Lower.Contains(TEXT("away")) || Lower.Contains(TEXT("_c"))))
		{
			return true;
		}
		return false;
	}

	int32 CalibrateStadiumMeshMaterials(UStaticMeshComponent* Smc, TSet<UMaterialInstanceDynamic*>* OutCalibratedMids = nullptr)
	{
		if (!Smc)
		{
			return 0;
		}
		UStaticMesh* Mesh = Smc->GetStaticMesh();
		const TArray<FStaticMaterial>* StaticMats = Mesh ? &Mesh->GetStaticMaterials() : nullptr;
		int32 CalibratedCount = 0;

		for (int32 MatIdx = 0; MatIdx < Smc->GetNumMaterials(); ++MatIdx)
		{
			UMaterialInstanceDynamic* Mid = Cast<UMaterialInstanceDynamic>(Smc->GetMaterial(MatIdx));
			if (!Mid || Mid->GetBlendMode() == EBlendMode::BLEND_Translucent)
			{
				continue;
			}
			if (OutCalibratedMids && OutCalibratedMids->Contains(Mid))
			{
				continue;
			}

			const FString SlotName = (StaticMats && StaticMats->IsValidIndex(MatIdx))
				? (*StaticMats)[MatIdx].MaterialSlotName.ToString()
				: Mid->GetName();
			const FString Lower = SlotName.ToLower();

			const bool bSkipAll = Lower.Contains(TEXT("glas")) || Lower.Contains(TEXT("wind")) || Lower.Contains(TEXT("water"))
				|| Lower.Contains(TEXT("adboard")) || Lower.Contains(TEXT("led")) || Lower.Contains(TEXT("emissive"))
				|| Lower.Contains(TEXT("lght")) || Lower.Contains(TEXT("light")) || Lower.Contains(TEXT("pitch"))
				|| Lower.Contains(TEXT("grass")) || Lower.Contains(TEXT("turf")) || Lower.Contains(TEXT("elbd"))
				|| Lower.Contains(TEXT("sgbd")) || Lower.Contains(TEXT("glow")) || Lower.Contains(TEXT("lamp"));

			if (bSkipAll)
			{
				Mid->SetScalarParameterValue(TEXT("MicroDetailStrength"), 0.0f);
				continue;
			}

			FLinearColor EmCol = FLinearColor::Black;
			if (Mid->GetVectorParameterValue(TEXT("emissiveFactor"), EmCol)
				&& (EmCol.R > 0.1f || EmCol.G > 0.1f || EmCol.B > 0.1f))
			{
				Mid->SetScalarParameterValue(TEXT("MicroDetailStrength"), 0.0f);
				continue;
			}

			UTexture* MrTex = nullptr;
			Mid->GetTextureParameterValue(TEXT("metallicRoughnessTexture"), MrTex);
			const bool bHasRealMr = (MrTex != nullptr) && !MrTex->GetName().Contains(TEXT("DefaultWhite"));

			UTexture* NrmTex = nullptr;
			Mid->GetTextureParameterValue(TEXT("normalTexture"), NrmTex);
			const bool bHasRealNrm = (NrmTex != nullptr) && !NrmTex->GetName().Contains(TEXT("DefaultFlatNormal"));

			const bool bIsMetal = Lower.Contains(TEXT("metal")) || Lower.Contains(TEXT("chrome"))
				|| Lower.Contains(TEXT("steel")) || Lower.Contains(TEXT("iron"))
				|| Lower.Contains(TEXT("hndr")) || Lower.Contains(TEXT("fence"))
				|| Lower.Contains(TEXT("stfr")) || Lower.Contains(TEXT("roof"));
			const bool bIsSeat = Lower.Contains(TEXT("audi_seat")) || Lower.Contains(TEXT("seat"));

			// Phase 3A: Inject triplanar procedural PBR micro-detail (stronger on BaseColor-only GLBs like Leicester/Allianz)
			const float MicroType = bIsSeat ? 2.0f : (bIsMetal ? 1.0f : 0.0f);
			const float MicroStrength = bIsSeat
				? (bHasRealNrm ? 0.20f : 0.48f)
				: (bHasRealNrm ? 0.22f : 0.72f);
			Mid->SetScalarParameterValue(TEXT("MicroDetailType"), MicroType);
			Mid->SetScalarParameterValue(TEXT("MicroDetailStrength"), MicroStrength);

			if (!bIsMetal)
			{
				float Rough = 1.0f;
				Mid->GetScalarParameterValue(TEXT("roughnessFactor"), Rough);
				// Textured glTF materials encode roughness in green channel * roughnessFactor; never lower below 1.0f.
				const float ClampedRough = bHasRealMr
					? FMath::Max(Rough, 1.0f)
					: FMath::Clamp(Rough, 0.75f, 0.92f);
				if (!FMath::IsNearlyEqual(ClampedRough, Rough, 1e-4f))
				{
					Mid->SetScalarParameterValue(TEXT("roughnessFactor"), ClampedRough);
				}

				float Met = 0.0f;
				if (Mid->GetScalarParameterValue(TEXT("metallicFactor"), Met) && Met > 0.12f)
				{
					Mid->SetScalarParameterValue(TEXT("metallicFactor"), 0.05f);
				}
			}

			if (OutCalibratedMids)
			{
				OutCalibratedMids->Add(Mid);
			}
			++CalibratedCount;
		}
		return CalibratedCount;
	}

	void SpawnGltfNodesRecursive(
		AActor* OwnerActor,
		USceneComponent* ParentComp,
		UglTFRuntimeAsset* Asset,
		int32 NodeIndex,
		const FglTFRuntimeStaticMeshConfig& MeshConfig,
		TSet<int32>& Visited,
		int32& OutLoadedMeshCount,
		TSet<UMaterialInstanceDynamic*>* OutCalibratedMids = nullptr)
	{
		if (!OwnerActor || !ParentComp || !Asset || Visited.Contains(NodeIndex))
		{
			return;
		}
		Visited.Add(NodeIndex);

		FglTFRuntimeNode Node;
		if (!Asset->GetNode(NodeIndex, Node))
		{
			return;
		}

		USceneComponent* NodeComp = nullptr;
		if (Node.MeshIndex >= 0)
		{
			UStaticMeshComponent* Smc = NewObject<UStaticMeshComponent>(OwnerActor);
			Smc->SetupAttachment(ParentComp);
			Smc->SetRelativeTransform(Node.Transform);
			Smc->SetCastShadow(true);
			Smc->SetCollisionEnabled(ECollisionEnabled::NoCollision);
			if (!Node.Name.IsEmpty())
			{
				Smc->ComponentTags.Add(FName(*Node.Name));
			}

			FglTFRuntimeStaticMeshConfig LocalCfg = MeshConfig;
			LocalCfg.Outer = Smc;
			// Allow CPU mesh access for both PES C_* seating bowls and potential fallback stand meshes in packaged builds.
			if (IsCrowdSeatNodeName(Node.Name) || !IsExcludedFallbackStandNodeName(Node.Name))
			{
				LocalCfg.bAllowCPUAccess = true;
			}
			if (UStaticMesh* Mesh = Asset->LoadStaticMesh(Node.MeshIndex, LocalCfg))
			{
				Smc->SetStaticMesh(Mesh);
				++OutLoadedMeshCount;
				if (OutCalibratedMids)
				{
					CalibrateStadiumMeshMaterials(Smc, OutCalibratedMids);
				}
#if WITH_EDITOR
				for (int32 MatIdx = 0; MatIdx < Smc->GetNumMaterials(); ++MatIdx)
				{
					if (UMaterialInterface* Mat = Smc->GetMaterial(MatIdx))
					{
						Mat->CacheShaders(EMaterialShaderPrecompileMode::Default);
						Mat->EnsureIsComplete();
					}
				}
#endif
			}
			Smc->RegisterComponent();
			NodeComp = Smc;
		}
		else
		{
			USceneComponent* SceneComp = NewObject<USceneComponent>(OwnerActor);
			SceneComp->SetupAttachment(ParentComp);
			SceneComp->SetRelativeTransform(Node.Transform);
			SceneComp->RegisterComponent();
			NodeComp = SceneComp;
		}

		for (int32 ChildIdx : Node.ChildrenIndices)
		{
			SpawnGltfNodesRecursive(OwnerActor, NodeComp, Asset, ChildIdx, MeshConfig, Visited, OutLoadedMeshCount, OutCalibratedMids);
		}
	}
}

AFM27LiveBridgeActor::AFM27LiveBridgeActor()
{
	PrimaryActorTick.bCanEverTick = true;
	PrimaryActorTick.TickGroup = TG_PrePhysics;
	PrimaryActorTick.bTickEvenWhenPaused = true;

	EntityPoseStates.SetNum(FM27_MAX_ENTITIES);
	ScratchSlot = MakeUnique<FFM27FrameSlot>();
	LastAppliedSlot = MakeUnique<FFM27FrameSlot>();
	FMemory::Memzero(ScratchSlot.Get(), sizeof(FFM27FrameSlot));
	FMemory::Memzero(LastAppliedSlot.Get(), sizeof(FFM27FrameSlot));

	for (int32 i = 0; i < static_cast<int32>(FM27_MAX_ENTITIES); ++i)
	{
		EntityLastUniqueIds[i] = -1;
		EntityLastKitPair[i] = -1;
		EntityIsFemale[i] = false;
		EntityMountedRealFaceId[i] = -1;
		EntityNeckBandShown[i] = -1;
	}
	for (int32 k = 0; k < 4; ++k)
	{
		TeamNumberColors[k] = FLinearColor(0.92f, 0.93f, 0.94f, 1.0f);
		TeamShirtColors[k] = FLinearColor(0.15f, 0.25f, 0.55f, 1.0f);
	}
}

void AFM27LiveBridgeActor::BeginPlay()
{
	Super::BeginPlay();
	InitializeLiveRig();

	if (UWorld* World = GetWorld())
	{
		if (BroadcastCamera)
		{
			if (APlayerController* PC = World->GetFirstPlayerController())
			{
				PC->SetViewTarget(BroadcastCamera);
			}
		}
	}
}

void AFM27LiveBridgeActor::EndPlay(const EEndPlayReason::Type EndPlayReason)
{
	Reader.Disconnect();
	if (IsValid(TestGltfPreviewActor))
	{
		TestGltfPreviewActor->Destroy();
		TestGltfPreviewActor = nullptr;
	}
	// Tasks not yet started are dropped. Running ones are abandoned (their callbacks become no-ops); an abandoned task leaves its
	// asset rooted because a worker may still be using its parser.
	RealFaceLoadQueue.Empty();
	for (UFM27RealFaceLoadTask* Running : RealFaceLoadsInFlight)
	{
		if (Running)
		{
			Running->Abandon();
		}
	}
	RealFaceLoadsInFlight.Empty();
	for (UglTFRuntimeAsset* Done : RealFaceAssetsToUnroot)
	{
		if (Done)
		{
			Done->RemoveFromRoot();
		}
	}
	RealFaceAssetsToUnroot.Empty();
	bRealFaceReapplyPending = false;
	bRealFaceBatchActive = false;
	DestroyCustomStadium();
	SetNativePitchDepthBias(false);
	if (IsValid(TurfClumpISM))
	{
		TurfClumpISM->DestroyComponent();
		TurfClumpISM = nullptr;
	}
	if (IsValid(TurfDebrisISM))
	{
		TurfDebrisISM->DestroyComponent();
		TurfDebrisISM = nullptr;
	}
	if (IsValid(TurfMistISM))
	{
		TurfMistISM->DestroyComponent();
		TurfMistISM = nullptr;
	}
	if (IsValid(BreathVaporISM))
	{
		BreathVaporISM->DestroyComponent();
		BreathVaporISM = nullptr;
	}
	TurfDebrisParticles.Empty();
	TurfMistParticles.Empty();
	BreathParticles.Empty();
	bTurfDebrisHadInstances = false;
	bTurfMistHadInstances = false;
	bBreathHadInstances = false;
	bHideDefaultPitchActive = false;
	LastBallVelZ = 0.0;
	TurfClumpMid = nullptr;
	TurfShellsMid = nullptr;
	LiveWearTex = nullptr;
	LiveWearPixels.Empty();
	bTurfClumpsPopulated = false;
	ClearStadiumCrowds();
	DestroyReactiveStadiumSystems();
	UpdateStadiumRoofCutawayMpc(false);
	DestroySpawnedPlayers();
	Super::EndPlay(EndPlayReason);
}

void AFM27LiveBridgeActor::DestroySpawnedPlayers()
{
	for (AActor* Act : EntityActors)
	{
		if (IsValid(Act))
		{
			Act->Destroy();
		}
	}
	EntityActors.Empty();
	EntityPoseComps.Empty();
	EntityNumberComps.Empty();
	EntityNumberMats.Empty();
	EntityHeadAnchors.Empty();
	EntityFallbackHeadComps.Empty();
	EntityFallbackHairComps.Empty();
	EntityRealFaceComps.Empty();
	EntityRealFaceEye0Comps.Empty();
	EntityRealFaceEye1Comps.Empty();
	EntityHairMats.Empty();
	EntitySkinMats.Empty();
	EntityNeckMats.Empty();
	bRigInitialized = false;
}

void AFM27LiveBridgeActor::DestroyCustomStadium()
{
	RestoreHiddenNearSideStadiumComps();
	if (IsValid(CustomStadiumActor))
	{
		CustomStadiumActor->Destroy();
	}
	CustomStadiumActor = nullptr;
}

void AFM27LiveBridgeActor::RestoreHiddenNearSideStadiumComps()
{
	for (const TWeakObjectPtr<UStaticMeshComponent>& WeakSmc : HiddenNearSideStadiumComps)
	{
		if (UStaticMeshComponent* Smc = WeakSmc.Get())
		{
			Smc->SetHiddenInGame(false, false);
			Smc->bCastHiddenShadow = false;
			Smc->MarkRenderStateDirty();
		}
	}
	HiddenNearSideStadiumComps.Empty();
}

void AFM27LiveBridgeActor::UpdateNearSideStadiumObstruction(
	const FVector& CamPos,
	const FRotator& CamRot,
	const FVector& LookPt,
	float FocalMm,
	bool bAllowHide)
{
	UpdateStadiumRoofCutawayMpc(bAllowHide && bEnableRoofCutaway && IsValid(CustomStadiumActor));
	if (!bAllowHide || !IsValid(CustomStadiumActor))
	{
		if (HiddenNearSideStadiumComps.Num() > 0)
		{
			RestoreHiddenNearSideStadiumComps();
		}
		return;
	}

	TArray<UStaticMeshComponent*> StadiumComps;
	CustomStadiumActor->GetComponents<UStaticMeshComponent>(StadiumComps);

	// Build 9 camera frustum rays (center + 4 corners + 4 edge midpoints) stopping short of the far stand.
	const float SafeFocal = FMath::Max(12.0f, FocalMm);
	const float TanHalfH = 18.0f / SafeFocal;      // 36.0 mm sensor width / 2
	const float TanHalfV = 10.125f / SafeFocal;    // 20.25 mm sensor height / 2
	const FRotationMatrix CamMat(CamRot);
	const FVector Fwd = CamMat.GetScaledAxis(EAxis::X);
	const FVector Right = CamMat.GetScaledAxis(EAxis::Y);
	const FVector Up = CamMat.GetScaledAxis(EAxis::Z);
	const double RayLen = FMath::Clamp(FVector::Dist(CamPos, LookPt) * 0.90, 2500.0, 9000.0);

	static constexpr double RayOffsets[9][2] = {
		{ 0.0,  0.0 },
		{-1.0, -1.0 }, { 0.0, -1.0 }, { 1.0, -1.0 },
		{-1.0,  0.0 },                { 1.0,  0.0 },
		{-1.0,  1.0 }, { 0.0,  1.0 }, { 1.0,  1.0 }
	};
	FVector RayEnds[9];
	for (int32 r = 0; r < 9; ++r)
	{
		const FVector Dir = (Fwd + Right * (RayOffsets[r][0] * TanHalfH) + Up * (RayOffsets[r][1] * TanHalfV)).GetSafeNormal();
		RayEnds[r] = CamPos + Dir * RayLen;
	}
	const FBox CamSafetyBox = FBox::BuildAABB(CamPos, FVector(450.0, 450.0, 350.0));

	TSet<TWeakObjectPtr<UStaticMeshComponent>> NextHidden;
	for (UStaticMeshComponent* Smc : StadiumComps)
	{
		if (!IsValid(Smc) || !Smc->GetStaticMesh())
		{
			continue;
		}
		const FBox WorldBox = Smc->Bounds.GetBox();
		const bool bStrictlySouth = (WorldBox.Max.Y < -2800.0);
		// Allow South+East/West fascia girders (Min.Y < -3500, Max.Y < 4000) only when hit on the South side,
		// while never hiding full-stadium roof rings or North stands (Max.Y >= 4000).
		const bool bSouthSpanning = (!bStrictlySouth && WorldBox.Min.Y < -3500.0 && WorldBox.Max.Y < 4000.0);
		if (!bStrictlySouth && !bSouthSpanning)
		{
			continue;
		}

		const FBox ExpandedBox = WorldBox.ExpandBy(FVector(120.0, 120.0, 120.0));
		bool bBlocks = ExpandedBox.Intersect(CamSafetyBox);
		if (!bBlocks)
		{
			for (int32 r = 0; r < 9; ++r)
			{
				FVector HitLoc = FVector::ZeroVector;
				FVector HitNorm = FVector::ZeroVector;
				float HitTime = 1.0f;
				if (FMath::LineExtentBoxIntersection(ExpandedBox, CamPos, RayEnds[r], FVector::ZeroVector, HitLoc, HitNorm, HitTime))
				{
					if (bStrictlySouth || (HitLoc.Y < -3200.0 && HitTime < 0.45f))
					{
						bBlocks = true;
						break;
					}
				}
			}
		}
		if (bBlocks)
		{
			NextHidden.Add(Smc);
			if (!HiddenNearSideStadiumComps.Contains(Smc))
			{
				Smc->SetHiddenInGame(true, false);
				Smc->bCastHiddenShadow = true;
				Smc->MarkRenderStateDirty();
			}
		}
	}

	for (const TWeakObjectPtr<UStaticMeshComponent>& WeakPrev : HiddenNearSideStadiumComps)
	{
		if (!NextHidden.Contains(WeakPrev))
		{
			if (UStaticMeshComponent* Smc = WeakPrev.Get())
			{
				Smc->SetHiddenInGame(false, false);
				Smc->bCastHiddenShadow = false;
				Smc->MarkRenderStateDirty();
			}
		}
	}
	HiddenNearSideStadiumComps = MoveTemp(NextHidden);
}

void AFM27LiveBridgeActor::SetNativePitchDepthBias(bool bEnable, const FVector2D& HalfExtentsCm)
{
	UStaticMeshComponent* Pitch = bEnable && IsValid(PitchSurfaceActor)
		? PitchSurfaceActor->GetStaticMeshComponent() : nullptr;
	if (!IsValid(Pitch) || Pitch->GetWorld() != GetWorld() || Pitch != PitchSurfaceActor->GetRootComponent()
		|| !Pitch->GetStaticMesh())
	{
		Pitch = nullptr;
	}
	const FTransform Transform = Pitch ? GetNativePitchVisualTransform(*Pitch, HalfExtentsCm) : FTransform::Identity;

	auto SyncTurfShellsTransform = [&](bool bUseNativeTransform)
	{
		if (!IsValid(TurfShellsActor))
		{
			return;
		}
		const float ShellZ = FMath::Max(GetSurfaceShellHeightScale(GetEffectivePitchSurfaceType()), 0.01f);
		if (bUseNativeTransform)
		{
			const FVector PitchScale = Transform.GetScale3D();
			TurfShellsActor->SetActorLocation(FVector(Transform.GetLocation().X, Transform.GetLocation().Y, 0.0));
			TurfShellsActor->SetActorScale3D(FVector(PitchScale.X, PitchScale.Y, ShellZ));
		}
		else
		{
			TurfShellsActor->SetActorLocation(InitialTurfShellsLoc);
			TurfShellsActor->SetActorScale3D(FVector(InitialTurfShellsScale.X, InitialTurfShellsScale.Y, InitialTurfShellsScale.Z * ShellZ));
		}
	};

	if (IsValid(NativePitchVisual))
	{
		if (Pitch && NativePitchVisualSource.Get() == Pitch
			&& NativePitchVisual->GetComponentTransform().Equals(Transform, UE_DOUBLE_SMALL_NUMBER))
		{
			Pitch->SetVisibility(false);
			SyncTurfShellsTransform(true);
			return;
		}
		NativePitchVisual->DestroyComponent();
	}
	NativePitchVisual = nullptr;
	if (UStaticMeshComponent* PreviousPitch = NativePitchVisualSource.Get())
	{
		PreviousPitch->SetVisibility(bNativePitchWasVisible);
	}
	NativePitchVisualSource.Reset();

	if (!Pitch)
	{
		SyncTurfShellsTransform(false);
		return;
	}

	// Separate the visible turf from the fixed collider in the saved map.
	const FName Name = MakeUniqueObjectName(this, UStaticMeshComponent::StaticClass(), TEXT("NativePitchVisual"));
	UStaticMeshComponent* Visual = NewObject<UStaticMeshComponent>(this, Name, RF_Transient | RF_DuplicateTransient);
	Visual->SetMobility(Pitch->GetMobility());
	Visual->SetCollisionEnabled(ECollisionEnabled::NoCollision);
	Visual->SetGenerateOverlapEvents(false);
	Visual->SetCanEverAffectNavigation(false);
	Visual->SetStaticMesh(Pitch->GetStaticMesh());
	Visual->SetCastShadow(Pitch->CastShadow);
	Visual->SetVisibility(Pitch->IsVisible());
	for (int32 Slot = 0; Slot < Pitch->GetNumMaterials(); ++Slot)
	{
		Visual->SetMaterial(Slot, Pitch->GetMaterial(Slot));
	}
	Visual->SetWorldTransform(Transform);
	Visual->RegisterComponent();
	if (!Visual->IsRegistered())
	{
		Visual->DestroyComponent();
		SyncTurfShellsTransform(false);
		return;
	}

	NativePitchVisual = Visual;
	NativePitchVisualSource = Pitch;
	bNativePitchWasVisible = Pitch->GetVisibleFlag();
	Pitch->SetVisibility(false);
	SyncTurfShellsTransform(true);
}

void AFM27LiveBridgeActor::SetActorTreeHidden(AActor* RootActor, bool bHide) const
{
	if (!IsValid(RootActor))
	{
		return;
	}
	RootActor->SetActorHiddenInGame(bHide);
	if (USceneComponent* RootComp = RootActor->GetRootComponent())
	{
		RootComp->SetVisibility(!bHide, true);
	}
	TArray<AActor*> Attached;
	RootActor->GetAttachedActors(Attached, true, true);
	for (AActor* Child : Attached)
	{
		if (IsValid(Child))
		{
			Child->SetActorHiddenInGame(bHide);
			if (USceneComponent* ChildComp = Child->GetRootComponent())
			{
				ChildComp->SetVisibility(!bHide, true);
			}
		}
	}
}

FString AFM27LiveBridgeActor::ResolveEffectiveStadiumsDir() const
{
	if (!StadiumsDirectory.IsEmpty())
	{
		return FPaths::ConvertRelativePathToFull(StadiumsDirectory);
	}
	return FPaths::ConvertRelativePathToFull(FPaths::Combine(FPaths::ProjectDir(), TEXT("../../stadiums")));
}

FString AFM27LiveBridgeActor::ResolveEffectiveKitsDir() const
{
	if (!KitsDirectory.IsEmpty())
	{
		return FPaths::ConvertRelativePathToFull(KitsDirectory);
	}
	return FPaths::ConvertRelativePathToFull(FPaths::Combine(FPaths::ProjectDir(), TEXT("../../kits")));
}

FString AFM27LiveBridgeActor::ResolveEffectiveFacesDir() const
{
	if (!FacesDirectory.IsEmpty())
	{
		return FPaths::ConvertRelativePathToFull(FacesDirectory);
	}
	return FPaths::ConvertRelativePathToFull(FPaths::Combine(FPaths::ProjectDir(), TEXT("../../faces/glb")));
}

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

	UTexture2D* Tex = UTexture2D::CreateTransient(Width, Height, PF_B8G8R8A8);
	if (!Tex)
	{
		return nullptr;
	}
	Tex->SRGB = true;
	Tex->AddressX = TA_Clamp;
	Tex->AddressY = TA_Clamp;
	Tex->Filter = TF_Trilinear;
	if (FTexturePlatformData* PlatformData = Tex->GetPlatformData(); PlatformData && PlatformData->Mips.Num() > 0)
	{
		void* MipData = PlatformData->Mips[0].BulkData.Lock(LOCK_READ_WRITE);
		FMemory::Memcpy(MipData, RawBGRA.GetData(), RawBGRA.Num());
		PlatformData->Mips[0].BulkData.Unlock();
	}
	Tex->UpdateResource();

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

// Returns the material index whose slot name equals Name (case-insensitive, exact), or INDEX_NONE.
static int32 FindBodySlotExact(const UFM27PoseableMeshComponent* PoseComp, const TCHAR* Name)
{
	if (!PoseComp)
	{
		return INDEX_NONE;
	}
	if (USkeletalMesh* SkMesh = Cast<USkeletalMesh>(PoseComp->GetSkinnedAsset()))
	{
		const TArray<FSkeletalMaterial>& Mats = SkMesh->GetMaterials();
		for (int32 SlotIdx = 0; SlotIdx < Mats.Num(); ++SlotIdx)
		{
			if (Mats[SlotIdx].MaterialSlotName.ToString().Equals(Name, ESearchCase::IgnoreCase))
			{
				return SlotIdx;
			}
		}
	}
	return INDEX_NONE;
}

static bool BodyHasHeadSlot(const UFM27PoseableMeshComponent* PoseComp)
{
	return FindBodySlotExact(PoseComp, TEXT("Head")) != INDEX_NONE;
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
		if (HeadSlot != INDEX_NONE && EntitySkinMats.IsValidIndex(EntityIdx) && EntitySkinMats[EntityIdx])
		{
			PoseComp->SetMaterial(HeadSlot, EntitySkinMats[EntityIdx]);
		}
		// Neck slot: the RealFace neck MID when one is mounted, else the body skin (see ApplyBodyNeckMaterial).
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

// Body Neck slot material. A mounted RealFace with its own neck texture gets its neck MID; anything else gets the
// per-player body skin MID. Called from the body-material pass (replaces the old direct neck assignment) and from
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
	else if (EntitySkinMats.IsValidIndex(EntityIdx) && EntitySkinMats[EntityIdx])
	{
		PoseComp->SetMaterial(NeckSlot, EntitySkinMats[EntityIdx]);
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

namespace
{
void FillRealFaceLoaderConfig(FglTFRuntimeConfig& LoaderConfig)
{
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
		OutNeckTex = Asset->LoadImage(NeckImageIndex, NeckImagesConfig);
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
	if (FallbackHairComp)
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

void AFM27LiveBridgeActor::EnsureSceneActorsBound()
{
	UWorld* World = GetWorld();
	if (!World)
	{
		return;
	}

	FloodLightActors.Empty();
	StandCanopyLightActors.Empty();
	PitchReflectionCaptureActor = nullptr;
	GoalNetMids.Empty();
	for (TActorIterator<AActor> It(World); It; ++It)
	{
		AActor* Act = *It;
		if (!IsValid(Act))
		{
			continue;
		}
		const FString Label = Act->GetActorLabel();
		const FString Name = Act->GetName();

		if (!BallActor && (Label == TEXT("MatchBall") || Name.StartsWith(TEXT("MatchBall"))))
		{
			BallActor = Act;
		}
		else if (!BroadcastCamera && (Label == TEXT("BroadcastCamera") || Name.StartsWith(TEXT("BroadcastCamera"))))
		{
			BroadcastCamera = Cast<ACineCameraActor>(Act);
		}
		else if (!DefaultStadiumRoot && (Label == TEXT("DefaultStadiumRoot") || Name.StartsWith(TEXT("DefaultStadiumRoot"))))
		{
			DefaultStadiumRoot = Act;
		}
		else if (!GoalsRoot && (Label == TEXT("GoalsRoot") || Name.StartsWith(TEXT("GoalsRoot"))))
		{
			GoalsRoot = Act;
		}
		else if (!PitchSurfaceActor && (Label == TEXT("Pitch_Surface") || Name.StartsWith(TEXT("Pitch_Surface"))))
		{
			PitchSurfaceActor = Cast<AStaticMeshActor>(Act);
		}
		else if (!TurfShellsActor && (Label == TEXT("Pitch_TurfShells") || Name.StartsWith(TEXT("Pitch_TurfShells"))))
		{
			TurfShellsActor = Cast<AStaticMeshActor>(Act);
		}
		else if (!KeyLightActor && (Label == TEXT("Light_StadiumKey") || Act->IsA<ADirectionalLight>()))
		{
			KeyLightActor = Cast<ADirectionalLight>(Act);
		}
		else if (!SkyLightActor && (Label == TEXT("Light_StadiumSkyFill") || Act->IsA<ASkyLight>()))
		{
			SkyLightActor = Cast<ASkyLight>(Act);
		}
		else if (!HeightFogActor && (Label == TEXT("Env_HeightFog") || Act->IsA<AExponentialHeightFog>()))
		{
			HeightFogActor = Cast<AExponentialHeightFog>(Act);
		}
		else if (!SkyAtmosphereComp && (Label == TEXT("Env_SkyAtmosphere") || Act->FindComponentByClass<USkyAtmosphereComponent>()))
		{
			SkyAtmosphereComp = Act->FindComponentByClass<USkyAtmosphereComponent>();
			bSkyAtmoDefaultsCached = false; // a new binding caches its own level defaults
		}
		else if (!VolumetricCloudComp && (Label == TEXT("Env_VolumetricCloud") || Act->FindComponentByClass<UVolumetricCloudComponent>()))
		{
			VolumetricCloudComp = Act->FindComponentByClass<UVolumetricCloudComponent>();
		}
		else if (!PostProcessActor && (Label == TEXT("PostProcess_BroadcastTV") || Act->IsA<APostProcessVolume>()))
		{
			PostProcessActor = Cast<APostProcessVolume>(Act);
		}
		else if (Label.StartsWith(TEXT("Light_FloodTower_")))
		{
			if (ASpotLight* SL = Cast<ASpotLight>(Act))
			{
				FloodLightActors.Add(SL);
			}
		}
		else if (Label.StartsWith(TEXT("Light_StandCanopy_")))
		{
			if (APointLight* PL = Cast<APointLight>(Act))
			{
				StandCanopyLightActors.Add(PL);
			}
		}
		else if (!PitchReflectionCaptureActor && (Label == TEXT("Env_PitchReflectionCapture") || Act->IsA<ASphereReflectionCapture>()))
		{
			PitchReflectionCaptureActor = Cast<ASphereReflectionCapture>(Act);
		}
		else if (Label.StartsWith(TEXT("Goal_Net")))
		{
			if (AStaticMeshActor* NetAct = Cast<AStaticMeshActor>(Act))
			{
				if (UStaticMeshComponent* NetSmc = NetAct->GetStaticMeshComponent())
				{
					if (UMaterialInterface* BaseNetMat = NetSmc->GetMaterial(0))
					{
						UMaterialInstanceDynamic* NetMid = Cast<UMaterialInstanceDynamic>(BaseNetMat);
						if (!NetMid)
						{
							NetMid = UMaterialInstanceDynamic::Create(BaseNetMat, this);
							if (NetMid)
							{
								NetSmc->SetMaterial(0, NetMid);
							}
						}
						if (NetMid)
						{
							GoalNetMids.Add(NetMid);
						}
					}
				}
			}
		}
	}

	// Map_Gate3_Live holds 62 copies each of the sky light, sky atmosphere and height fog (left by repeated
	// scene builds). The renderer uses only one of each, which need not be the one bound above, so the
	// bridge's fog settings had no effect. Hide every copy except the bound one, and make sure the bound
	// ones are visible (the hidden flag is serialized if an editor session saves the map).
	if (SkyLightActor && SkyLightActor->GetLightComponent())
	{
		SkyLightActor->GetLightComponent()->SetVisibility(true);
	}
	if (HeightFogActor && HeightFogActor->GetComponent())
	{
		HeightFogActor->GetComponent()->SetVisibility(true);
	}
	if (SkyAtmosphereComp)
	{
		SkyAtmosphereComp->SetVisibility(true);
	}
	if (VolumetricCloudComp)
	{
		VolumetricCloudComp->SetVisibility(true);
	}
	for (TActorIterator<AActor> It(World); It; ++It)
	{
		AActor* Act = *It;
		if (!IsValid(Act))
		{
			continue;
		}
		if (ASkyLight* OtherSkyLight = Cast<ASkyLight>(Act))
		{
			if (SkyLightActor && OtherSkyLight != SkyLightActor.Get() && OtherSkyLight->GetLightComponent())
			{
				OtherSkyLight->GetLightComponent()->SetVisibility(false);
			}
		}
		else if (AExponentialHeightFog* OtherFog = Cast<AExponentialHeightFog>(Act))
		{
			if (HeightFogActor && OtherFog != HeightFogActor.Get() && OtherFog->GetComponent())
			{
				OtherFog->GetComponent()->SetVisibility(false);
			}
		}
		else if (USkyAtmosphereComponent* OtherAtmo = Act->FindComponentByClass<USkyAtmosphereComponent>())
		{
			if (SkyAtmosphereComp && OtherAtmo != SkyAtmosphereComp.Get())
			{
				OtherAtmo->SetVisibility(false);
			}
		}
		else if (UVolumetricCloudComponent* OtherCloud = Act->FindComponentByClass<UVolumetricCloudComponent>())
		{
			if (VolumetricCloudComp && OtherCloud != VolumetricCloudComp.Get())
			{
				OtherCloud->SetVisibility(false);
			}
		}
	}

	if (BallActor && BallActor->GetRootComponent())
	{
		BallActor->GetRootComponent()->SetMobility(EComponentMobility::Movable);
		if (!IsValid(BallMid))
		{
			if (AStaticMeshActor* BallSma = Cast<AStaticMeshActor>(BallActor))
			{
				if (UStaticMeshComponent* BallSmc = BallSma->GetStaticMeshComponent())
				{
					if (UMaterialInterface* BaseBallMat = BallSmc->GetMaterial(0))
					{
						BallMid = UMaterialInstanceDynamic::Create(BaseBallMat, this);
						if (BallMid)
						{
							BallSmc->SetMaterial(0, BallMid);
						}
					}
				}
			}
		}
	}

	// Bind Goal Posts / Crossbars & 4 Corner Flags for Phase 3B BallContact physics
	if (IsValid(GoalsRoot) && GoalPostMids.Num() == 0)
	{
		TArray<AActor*> GoalChildren;
		GoalsRoot->GetAttachedActors(GoalChildren, false, true);
		auto CornerTagToIdx = [](const FString& L) -> int32
		{
			if (L.EndsWith(TEXT("_SW"))) return 0;
			if (L.EndsWith(TEXT("_NW"))) return 1;
			if (L.EndsWith(TEXT("_SE"))) return 2;
			if (L.EndsWith(TEXT("_NE"))) return 3;
			return -1;
		};
		for (AActor* Child : GoalChildren)
		{
			AStaticMeshActor* Sma = Cast<AStaticMeshActor>(Child);
			if (!Sma || !Sma->GetStaticMeshComponent())
			{
				continue;
			}
			FString Label;
#if WITH_EDITOR
			Label = Sma->GetActorLabel();
#else
			Label = Sma->GetName();
#endif
			UStaticMeshComponent* Smc = Sma->GetStaticMeshComponent();
			if (Label.StartsWith(TEXT("Goal_Post")) || Label.StartsWith(TEXT("Goal_Crossbar")))
			{
				if (UMaterialInterface* BaseMat = Smc->GetMaterial(0))
				{
					if (UMaterialInstanceDynamic* Mid = UMaterialInstanceDynamic::Create(BaseMat, this))
					{
						Smc->SetMaterial(0, Mid);
						GoalPostMids.Add(Mid);
					}
				}
			}
			else if (Label.StartsWith(TEXT("CornerFlag_Pole_")))
			{
				const int32 Idx = CornerTagToIdx(Label);
				if (Idx >= 0 && Idx < 4)
				{
					if (UMaterialInterface* BaseMat = Smc->GetMaterial(0))
					{
						if (UMaterialInstanceDynamic* Mid = UMaterialInstanceDynamic::Create(BaseMat, this))
						{
							Smc->SetMaterial(0, Mid);
							CornerFlagPoleMids[Idx] = Mid;
						}
					}
				}
			}
			else if (Label.StartsWith(TEXT("CornerFlag_Cloth_")))
			{
				const int32 Idx = CornerTagToIdx(Label);
				if (Idx >= 0 && Idx < 4)
				{
					if (UMaterialInterface* BaseMat = Smc->GetMaterial(0))
					{
						if (UMaterialInstanceDynamic* Mid = UMaterialInstanceDynamic::Create(BaseMat, this))
						{
							Smc->SetMaterial(0, Mid);
							CornerFlagClothMids[Idx] = Mid;
						}
					}
				}
			}
		}
	}

	if (!BroadcastCamera)
	{
		for (TActorIterator<ACineCameraActor> It(World); It; ++It)
		{
			BroadcastCamera = *It;
			break;
		}
	}

	if (BroadcastCamera)
	{
		if (UCineCameraComponent* CamComp = BroadcastCamera->GetCineCameraComponent())
		{
			FCameraFilmbackSettings Filmback = CamComp->Filmback;
			Filmback.SensorWidth = 36.0f;
			Filmback.SensorHeight = 20.25f;
			CamComp->SetFilmback(Filmback);
			CamComp->bConstrainAspectRatio = false;
			CamComp->SetCurrentFocalLength(BroadcastFocalMm);
		}
	}

	if (PitchSurfaceActor && !PitchSurfaceMid)
	{
		if (UStaticMeshComponent* Smc = PitchSurfaceActor->GetStaticMeshComponent())
		{
			if (UMaterialInterface* BasePitchMat = Smc->GetMaterial(0))
			{
				PitchSurfaceMid = UMaterialInstanceDynamic::Create(BasePitchMat, this);
				if (PitchSurfaceMid)
				{
					Smc->SetMaterial(0, PitchSurfaceMid);
					if (NativePitchVisualSource.Get() == Smc && IsValid(NativePitchVisual))
					{
						NativePitchVisual->SetMaterial(0, PitchSurfaceMid);
					}
				}
			}
		}
	}

	if (TurfShellsActor)
	{
		if (!bInitialTurfShellsCached)
		{
			InitialTurfShellsLoc = TurfShellsActor->GetActorLocation();
			InitialTurfShellsScale = TurfShellsActor->GetActorScale3D();
			bInitialTurfShellsCached = true;
		}
		if (UStaticMeshComponent* ShellSmc = TurfShellsActor->GetStaticMeshComponent())
		{
			ShellSmc->SetCastShadow(false);
			ShellSmc->bCastDynamicShadow = false;
			ShellSmc->bCastStaticShadow = false;
			ShellSmc->bCastContactShadow = false;
			ShellSmc->bAffectDistanceFieldLighting = false;
			ShellSmc->bVisibleInRayTracing = false;
			ShellSmc->bAffectDynamicIndirectLighting = false;
			ShellSmc->SetCollisionEnabled(ECollisionEnabled::NoCollision);
			if (!TurfShellsMid)
			{
				if (UMaterialInterface* BaseShellMat = ShellSmc->GetMaterial(0))
				{
					TurfShellsMid = UMaterialInstanceDynamic::Create(BaseShellMat, this);
					if (TurfShellsMid)
					{
						ShellSmc->SetMaterial(0, TurfShellsMid);
					}
				}
			}
		}
	}
	BindLiveWearTextureToTurfMids();

	ApplyGoalNetAppearance();
}

bool AFM27LiveBridgeActor::InitializeLiveRig()
{
	UWorld* World = GetWorld();
	if (!World)
	{
		return false;
	}

	if (!PlayerMeshAsset)
	{
		PlayerMeshAsset = LoadObject<USkeletalMesh>(nullptr, TEXT("/Game/Gate3/Characters/SKM_FM27_Player_Male.SKM_FM27_Player_Male"));
		if (!PlayerMeshAsset)
		{
			PlayerMeshAsset = LoadObject<USkeletalMesh>(nullptr, TEXT("/Game/Gate3/Characters/SKM_FM27_Player_Headless.SKM_FM27_Player_Headless"));
		}
		if (!PlayerMeshAsset)
		{
			PlayerMeshAsset = LoadObject<USkeletalMesh>(nullptr, TEXT("/Game/Characters/Mannequins/Meshes/SKM_Manny_Simple.SKM_Manny_Simple"));
		}
	}
	if (!FemalePlayerMeshAsset)
	{
		FemalePlayerMeshAsset = LoadObject<USkeletalMesh>(nullptr, TEXT("/Game/Gate3/Characters/SKM_FM27_Player_Female.SKM_FM27_Player_Female"));
	}
	if (MaleBodyTypeMeshes.Num() < 5)
	{
		MaleBodyTypeMeshes.SetNum(5);
		for (int32 Bt = 0; Bt < 5; ++Bt)
		{
			if (!MaleBodyTypeMeshes[Bt])
			{
				const FString AssetPath = FString::Printf(TEXT("/Game/Gate3/Characters/SKM_FM27_Player_Male_BT%d.SKM_FM27_Player_Male_BT%d"), Bt, Bt);
				MaleBodyTypeMeshes[Bt] = LoadObject<USkeletalMesh>(nullptr, *AssetPath);
				if (!MaleBodyTypeMeshes[Bt])
				{
					MaleBodyTypeMeshes[Bt] = PlayerMeshAsset;
				}
			}
		}
	}
	if (FemaleBodyTypeMeshes.Num() < 5)
	{
		FemaleBodyTypeMeshes.SetNum(5);
		for (int32 Bt = 0; Bt < 5; ++Bt)
		{
			if (!FemaleBodyTypeMeshes[Bt])
			{
				const FString AssetPath = FString::Printf(TEXT("/Game/Gate3/Characters/SKM_FM27_Player_Female_BT%d.SKM_FM27_Player_Female_BT%d"), Bt, Bt);
				FemaleBodyTypeMeshes[Bt] = LoadObject<USkeletalMesh>(nullptr, *AssetPath);
				if (!FemaleBodyTypeMeshes[Bt])
				{
					FemaleBodyTypeMeshes[Bt] = FemalePlayerMeshAsset;
				}
			}
		}
	}
	if (!FallbackHeadMeshAsset)
	{
		FallbackHeadMeshAsset = LoadObject<UStaticMesh>(nullptr, TEXT("/Game/Gate3/Characters/SM_FM27_FallbackHead.SM_FM27_FallbackHead"));
	}
	if (FallbackHairMeshes.Num() == 0)
	{
		const TCHAR* HairPaths[3] = {
			TEXT("/Game/Gate3/Characters/SM_FM27_Hair_Short.SM_FM27_Hair_Short"),
			TEXT("/Game/Gate3/Characters/SM_FM27_Hair_Medium.SM_FM27_Hair_Medium"),
			TEXT("/Game/Gate3/Characters/SM_FM27_Hair_Long.SM_FM27_Hair_Long"),
		};
		for (const TCHAR* HP : HairPaths)
		{
			if (UStaticMesh* HM = LoadObject<UStaticMesh>(nullptr, HP))
			{
				FallbackHairMeshes.Add(HM);
			}
		}
	}
	if (!KitBaseMaterial)
	{
		KitBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_KitCloth.M_Gate3_KitCloth"));
		if (!KitBaseMaterial)
		{
			KitBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_Kit.M_Gate3_Kit"));
		}
		if (!KitBaseMaterial)
		{
			KitBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate2/Materials/M_Gate2_Solid.M_Gate2_Solid"));
		}
	}
	if (!SkinBaseMaterial)
	{
		SkinBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_Skin.M_Gate3_Skin"));
	}
	if (!BootsBaseMaterial)
	{
		BootsBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_Boots.M_Gate3_Boots"));
	}
	if (!ShirtNumberBaseMaterial)
	{
		ShirtNumberBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_ShirtNumber.M_Gate3_ShirtNumber"));
	}
	if (!RealFaceSkinBaseMaterial)
	{
		RealFaceSkinBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_RealFaceSkin.M_Gate3_RealFaceSkin"));
	}
	if (!RealFaceHairBaseMaterial)
	{
		RealFaceHairBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_RealFaceHair.M_Gate3_RealFaceHair"));
	}
	if (!FallbackHairBaseMaterial)
	{
		FallbackHairBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_FallbackHair.M_Gate3_FallbackHair"));
	}
	if (!WeatherParticleMeshAsset)
	{
		WeatherParticleMeshAsset = LoadObject<UStaticMesh>(nullptr, TEXT("/Game/Gate3/Meshes/SM_WeatherParticleQuad.SM_WeatherParticleQuad"));
	}
	if (!WeatherParticleBaseMaterial)
	{
		WeatherParticleBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_WeatherParticle.M_Gate3_WeatherParticle"));
	}
	if (!TurfClumpMeshAsset)
	{
		TurfClumpMeshAsset = LoadObject<UStaticMesh>(nullptr, TEXT("/Game/Gate3/Meshes/SM_TurfClump3D.SM_TurfClump3D"));
	}
	if (!TurfClumpBaseMaterial)
	{
		TurfClumpBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_TurfClump3D.M_Gate3_TurfClump3D"));
	}
	if (!TurfDebrisMeshAsset)
	{
		TurfDebrisMeshAsset = LoadObject<UStaticMesh>(nullptr, TEXT("/Game/Gate3/Meshes/SM_TurfDebrisClod.SM_TurfDebrisClod"));
	}
	if (!TurfDebrisBaseMaterial)
	{
		TurfDebrisBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_TurfDebris.M_Gate3_TurfDebris"));
	}
	if (!TurfMistBaseMaterial)
	{
		TurfMistBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_TurfMist.M_Gate3_TurfMist"));
	}
	if (!StadiumPbrMaskedMaterial)
	{
		StadiumPbrMaskedMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_StadiumPBR_Masked.M_Gate3_StadiumPBR_Masked"));
	}
	if (!StadiumPbrTwoSidedMaskedMaterial)
	{
		StadiumPbrTwoSidedMaskedMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_StadiumPBR_TwoSidedMasked.M_Gate3_StadiumPBR_TwoSidedMasked"));
	}
	if (!StadiumMpcAsset)
	{
		StadiumMpcAsset = LoadObject<UMaterialParameterCollection>(nullptr, TEXT("/Game/Gate3/Materials/MPC_Gate3_Stadium.MPC_Gate3_Stadium"));
	}
	if (!CrowdSpectatorMeshAsset)
	{
		CrowdSpectatorMeshAsset = LoadObject<UStaticMesh>(nullptr, TEXT("/Game/Gate3/Meshes/SM_CrowdSpectator.SM_CrowdSpectator"));
	}
	if (!CrowdSpectatorBaseMaterial)
	{
		CrowdSpectatorBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_CrowdVAT.M_Gate3_CrowdVAT"));
	}
	if (!CrowdFlagMeshAsset)
	{
		CrowdFlagMeshAsset = LoadObject<UStaticMesh>(nullptr, TEXT("/Game/Gate3/Meshes/SM_CrowdFlag.SM_CrowdFlag"));
	}
	if (!CrowdFlagBaseMaterial)
	{
		CrowdFlagBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_CrowdFlag.M_Gate3_CrowdFlag"));
	}
	if (!CrowdGiantBannerMeshAsset)
	{
		CrowdGiantBannerMeshAsset = LoadObject<UStaticMesh>(nullptr, TEXT("/Game/Gate3/Meshes/SM_CrowdGiantBanner.SM_CrowdGiantBanner"));
	}
	if (!CrowdGiantBannerBaseMaterial)
	{
		CrowdGiantBannerBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_CrowdGiantBanner.M_Gate3_CrowdGiantBanner"));
	}
	if (!CrowdConfettiMeshAsset)
	{
		CrowdConfettiMeshAsset = LoadObject<UStaticMesh>(nullptr, TEXT("/Game/Gate3/Meshes/SM_CrowdConfetti.SM_CrowdConfetti"));
	}
	if (!CrowdConfettiBaseMaterial)
	{
		CrowdConfettiBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_CrowdConfetti.M_Gate3_CrowdConfetti"));
	}
	if (!CrowdFlareCoreBaseMaterial)
	{
		CrowdFlareCoreBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_CrowdFlareCore.M_Gate3_CrowdFlareCore"));
	}
	if (!CrowdFlareSmokeBaseMaterial)
	{
		CrowdFlareSmokeBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_CrowdFlareSmoke.M_Gate3_CrowdFlareSmoke"));
	}
	if (!LedPerimeterMeshAsset)
	{
		LedPerimeterMeshAsset = LoadObject<UStaticMesh>(nullptr, TEXT("/Game/Gate3/Meshes/SM_LEDPerimeterPanel.SM_LEDPerimeterPanel"));
	}
	if (!LedPerimeterBaseMaterial)
	{
		LedPerimeterBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_LEDPerimeter.M_Gate3_LEDPerimeter"));
	}
	if (!JumbotronBaseMaterial)
	{
		JumbotronBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_Jumbotron.M_Gate3_Jumbotron"));
	}

	EnsureSceneActorsBound();

	auto PrepareBaseMaterial = [](UMaterialInterface* MatIface, bool bSkeletal, bool bInstanced = false)
	{
		if (UMaterial* BaseMat = MatIface ? MatIface->GetMaterial() : nullptr)
		{
			if (bSkeletal)
			{
				BaseMat->CheckMaterialUsage(MATUSAGE_SkeletalMesh);
			}
			if (bInstanced)
			{
				BaseMat->CheckMaterialUsage(MATUSAGE_InstancedStaticMeshes);
			}
#if WITH_EDITOR
			BaseMat->ForceRecompileForRendering(EMaterialShaderPrecompileMode::Default);
#endif
		}
	};
	PrepareBaseMaterial(KitBaseMaterial, true);
	PrepareBaseMaterial(SkinBaseMaterial, true);
	PrepareBaseMaterial(BootsBaseMaterial, true);
	PrepareBaseMaterial(ShirtNumberBaseMaterial, false);
	PrepareBaseMaterial(RealFaceSkinBaseMaterial, true);
	PrepareBaseMaterial(RealFaceHairBaseMaterial, true);
	PrepareBaseMaterial(FallbackHairBaseMaterial, false);
	PrepareBaseMaterial(WeatherParticleBaseMaterial, false, true);
	PrepareBaseMaterial(PitchSurfaceMid, false);
	PrepareBaseMaterial(TurfShellsMid, false);
	PrepareBaseMaterial(TurfClumpBaseMaterial, false, true);
	PrepareBaseMaterial(TurfDebrisBaseMaterial, false, true);
	PrepareBaseMaterial(TurfMistBaseMaterial, false, true);
	PrepareBaseMaterial(StadiumPbrMaskedMaterial, false);
	PrepareBaseMaterial(StadiumPbrTwoSidedMaskedMaterial, false);
	PrepareBaseMaterial(CrowdSpectatorBaseMaterial, false, true);
	PrepareBaseMaterial(CrowdFlagBaseMaterial, false, true);
	PrepareBaseMaterial(CrowdGiantBannerBaseMaterial, false, true);
	PrepareBaseMaterial(CrowdConfettiBaseMaterial, false, true);
	PrepareBaseMaterial(CrowdFlareCoreBaseMaterial, false, true);
	PrepareBaseMaterial(CrowdFlareSmokeBaseMaterial, false, true);
	PrepareBaseMaterial(LedPerimeterBaseMaterial, false);
	PrepareBaseMaterial(JumbotronBaseMaterial, false);
	for (UMaterialInstanceDynamic* NetMid : GoalNetMids)
	{
		PrepareBaseMaterial(NetMid, false);
	}
	auto WarmActorTreeMaterials = [&PrepareBaseMaterial](AActor* RootAct)
	{
		if (!IsValid(RootAct))
		{
			return;
		}
		TArray<AActor*> Actors;
		Actors.Add(RootAct);
		RootAct->GetAttachedActors(Actors, false, true);
		TSet<UMaterial*> Seen;
		for (AActor* A : Actors)
		{
			if (!IsValid(A))
			{
				continue;
			}
			TArray<UMeshComponent*> Comps;
			A->GetComponents<UMeshComponent>(Comps);
			for (UMeshComponent* MC : Comps)
			{
				if (!IsValid(MC))
				{
					continue;
				}
				const int32 NumMats = MC->GetNumMaterials();
				for (int32 i = 0; i < NumMats; ++i)
				{
					UMaterialInterface* MI = MC->GetMaterial(i);
					UMaterial* BaseMat = MI ? MI->GetMaterial() : nullptr;
					if (BaseMat && !Seen.Contains(BaseMat))
					{
						Seen.Add(BaseMat);
						PrepareBaseMaterial(BaseMat, false);
					}
				}
			}
		}
	};
	WarmActorTreeMaterials(GoalsRoot);
	WarmActorTreeMaterials(DefaultStadiumRoot);

#if WITH_EDITOR
	FAssetCompilingManager::Get().FinishAllCompilation();
	if (GShaderCompilingManager)
	{
		GShaderCompilingManager->FinishAllCompilation();
	}
	FlushRenderingCommands();
#endif

	if (!PlayerMeshAsset)
	{
		UE_LOG(LogFM27LiveBridge, Error, TEXT("Failed to load PlayerMeshAsset"));
		return false;
	}
	if (!Retargeter.InitializeFromSkeletalMesh(PlayerMeshAsset))
	{
		UE_LOG(LogFM27LiveBridge, Error, TEXT("FFM27Retargeter initialization failed"));
		return false;
	}
	bFemaleRigReady = (FemalePlayerMeshAsset != nullptr) && FemaleRetargeter.InitializeFromSkeletalMesh(FemalePlayerMeshAsset);
	InitializeLiveWearTexture();
	InitializeTurfClumps();
	InitializeTurfDebris();
	InitializeCrowdComponents();
	InitializeReactiveStadiumSystems();
	ApplyBallWinterState();
	ApplyPitchSurfaceAndCondition();
	if (bEnable3DCrowds && !IsValid(CustomStadiumActor) && IsValid(DefaultStadiumRoot))
	{
		RebuildStadiumCrowds(DefaultStadiumRoot);
	}
	if (!IsValid(CustomStadiumActor) && IsValid(DefaultStadiumRoot))
	{
		SyncStadiumAdboardsAndScreens(DefaultStadiumRoot);
	}
	static constexpr int32 MaxPrecipInstances = 4200;
	static constexpr int32 MaxSprayInstances = 280;
	if (!WeatherPrecipISM && WeatherParticleMeshAsset)
	{
		auto SetupWeatherISM = [this](const TCHAR* CompName, int32 InstanceCap, TObjectPtr<UMaterialInstanceDynamic>& OutMid) -> UInstancedStaticMeshComponent*
		{
			UInstancedStaticMeshComponent* ISM = NewObject<UInstancedStaticMeshComponent>(this, CompName);
			ISM->SetupAttachment(GetRootComponent());
			ISM->SetAbsolute(true, true, true);
			ISM->SetStaticMesh(WeatherParticleMeshAsset);
			ISM->SetCastShadow(false);
			ISM->SetCollisionEnabled(ECollisionEnabled::NoCollision);
			ISM->bReceivesDecals = false;
			ISM->bUseAttachParentBound = false;
			ISM->SetBoundsScale(80.0f);
			ISM->SetVisibility(false, false);
			if (WeatherParticleBaseMaterial)
			{
				OutMid = UMaterialInstanceDynamic::Create(WeatherParticleBaseMaterial, this);
				if (OutMid)
				{
					ISM->SetMaterial(0, OutMid);
				}
			}
			ISM->RegisterComponent();
			TArray<FTransform> InitXforms;
			InitXforms.Init(FTransform(FQuat::Identity, FVector::ZeroVector, FVector::ZeroVector), InstanceCap);
			ISM->AddInstances(InitXforms, false, true);
			return ISM;
		};
		WeatherPrecipISM = SetupWeatherISM(TEXT("WeatherPrecipISM"), MaxPrecipInstances, WeatherPrecipMid);
		WeatherSprayISM = SetupWeatherISM(TEXT("WeatherSprayISM"), MaxSprayInstances, WeatherSprayMid);
		PrecipTransforms.Init(FTransform(FQuat::Identity, FVector::ZeroVector, FVector::ZeroVector), MaxPrecipInstances);
		SprayTransforms.Init(FTransform(FQuat::Identity, FVector::ZeroVector, FVector::ZeroVector), MaxSprayInstances);
	}
	LoadKitsConfig();

	// Detect 3-slot human mesh ("Skin", "KitCloth", "Boots") vs 2-slot Manny fallback.
	PlayerSkinSlotIdx = -1;
	PlayerKitSlotIdx = 1;
	PlayerBootsSlotIdx = -1;
	const TArray<FSkeletalMaterial>& MeshMats = PlayerMeshAsset->GetMaterials();
	bUsingThreeSlotHumanMesh = (MeshMats.Num() >= 3);
	if (bUsingThreeSlotHumanMesh)
	{
		for (int32 SlotIdx = 0; SlotIdx < MeshMats.Num(); ++SlotIdx)
		{
			const FString SlotStr = MeshMats[SlotIdx].MaterialSlotName.ToString();
			if (SlotStr.Contains(TEXT("Skin"), ESearchCase::IgnoreCase))
			{
				PlayerSkinSlotIdx = SlotIdx;
			}
			else if (SlotStr.Contains(TEXT("Kit"), ESearchCase::IgnoreCase))
			{
				PlayerKitSlotIdx = SlotIdx;
			}
			else if (SlotStr.Contains(TEXT("Boot"), ESearchCase::IgnoreCase))
			{
				PlayerBootsSlotIdx = SlotIdx;
			}
		}
		if (PlayerSkinSlotIdx < 0) { PlayerSkinSlotIdx = 0; }
		if (PlayerBootsSlotIdx < 0) { PlayerBootsSlotIdx = 2; }
	}

	if (EntityActors.Num() != static_cast<int32>(FM27_MAX_ENTITIES))
	{
		DestroySpawnedPlayers();
	}

	EntitySkinMats.SetNum(FM27_MAX_ENTITIES);
	EntityHairMats.SetNum(FM27_MAX_ENTITIES);
	EntityNeckMats.SetNum(FM27_MAX_ENTITIES);
	for (uint32 i = 0; i < FM27_MAX_ENTITIES; ++i)
	{
		EntitySkinMats[i] = SkinBaseMaterial ? UMaterialInstanceDynamic::Create(SkinBaseMaterial, this) : nullptr;
		if (EntitySkinMats[i])
		{
			EntitySkinMats[i]->SetVectorParameterValue(TEXT("SkinColor"), FLinearColor(0.54f, 0.32f, 0.23f, 1.0f));
			EntitySkinMats[i]->SetScalarParameterValue(TEXT("Roughness"), 0.56f);
		}
		EntityHairMats[i] = FallbackHairBaseMaterial ? UMaterialInstanceDynamic::Create(FallbackHairBaseMaterial, this) : nullptr;
		if (EntityHairMats[i])
		{
			EntityHairMats[i]->SetVectorParameterValue(TEXT("HairColor"), FLinearColor(0.055f, 0.038f, 0.025f, 1.0f));
		}
	}
	PlayerBootsMid = BootsBaseMaterial ? UMaterialInstanceDynamic::Create(BootsBaseMaterial, this) : nullptr;
	if (PlayerBootsMid)
	{
		PlayerBootsMid->SetVectorParameterValue(TEXT("BootColor"), FLinearColor(0.035f, 0.035f, 0.045f, 1.0f));
		PlayerBootsMid->SetScalarParameterValue(TEXT("Roughness"), 0.36f);
	}

	// Create 5 dynamic material pairs (HomeOut, HomeGK, AwayOut, AwayGK, Official).
	KitShortsMats.SetNum(5);
	KitShirtMats.SetNum(5);
	if (KitBaseMaterial)
	{
		const FLinearColor Defaults[5][2] = {
			{ FLinearColor(0.05f, 0.12f, 0.45f, 1.0f), FLinearColor(0.10f, 0.25f, 0.75f, 1.0f) },
			{ FLinearColor(0.05f, 0.30f, 0.10f, 1.0f), FLinearColor(0.10f, 0.55f, 0.18f, 1.0f) },
			{ FLinearColor(0.55f, 0.08f, 0.08f, 1.0f), FLinearColor(0.75f, 0.15f, 0.15f, 1.0f) },
			{ FLinearColor(0.55f, 0.45f, 0.05f, 1.0f), FLinearColor(0.75f, 0.65f, 0.10f, 1.0f) },
			{ FLinearColor(0.04f, 0.04f, 0.05f, 1.0f), FLinearColor(0.14f, 0.14f, 0.16f, 1.0f) },
		};
		for (int32 k = 0; k < 5; ++k)
		{
			KitShortsMats[k] = UMaterialInstanceDynamic::Create(KitBaseMaterial, this);
			KitShirtMats[k]  = UMaterialInstanceDynamic::Create(KitBaseMaterial, this);
			if (KitShortsMats[k])
			{
				KitShortsMats[k]->SetVectorParameterValue(TEXT("BaseColor"), Defaults[k][0]);
				KitShortsMats[k]->SetScalarParameterValue(TEXT("Roughness"), 0.74f);
				KitShortsMats[k]->SetScalarParameterValue(TEXT("UseKitTexture"), 0.0f);
			}
			if (KitShirtMats[k])
			{
				KitShirtMats[k]->SetVectorParameterValue(TEXT("BaseColor"), Defaults[k][1]);
				KitShirtMats[k]->SetScalarParameterValue(TEXT("Roughness"), 0.72f);
				KitShirtMats[k]->SetScalarParameterValue(TEXT("UseKitTexture"), 0.0f);
			}
		}
	}

	UStaticMesh* PlaneMesh = LoadObject<UStaticMesh>(nullptr, TEXT("/Engine/BasicShapes/Plane.Plane"));
	MaleBackNumTransform = ComputeSpine03BackNumberTransform(PlayerMeshAsset);
	FemaleBackNumTransform = bFemaleRigReady ? ComputeSpine03BackNumberTransform(FemalePlayerMeshAsset) : MaleBackNumTransform;
	MaleHeadAnchorTransform = ComputeHeadAnchorTransform(PlayerMeshAsset, TEXT("head"));
	FemaleHeadAnchorTransform = bFemaleRigReady ? ComputeHeadAnchorTransform(FemalePlayerMeshAsset, TEXT("head")) : MaleHeadAnchorTransform;
	auto BuildRefCS = [](const USkeletalMesh* SkMesh, TArray<FTransform>& OutCS)
	{
		OutCS.Reset();
		if (!SkMesh)
		{
			return;
		}
		const FReferenceSkeleton& RefSkel = SkMesh->GetRefSkeleton();
		const int32 NumBones = RefSkel.GetNum();
		const TArray<FTransform>& RefPose = RefSkel.GetRefBonePose();
		OutCS.SetNum(NumBones);
		for (int32 b = 0; b < NumBones; ++b)
		{
			const int32 ParentIdx = RefSkel.GetParentIndex(b);
			OutCS[b] = (ParentIdx >= 0) ? (RefPose[b] * OutCS[ParentIdx]) : RefPose[b];
		}
	};
	BuildRefCS(PlayerMeshAsset, MaleRefCS);
	if (bFemaleRigReady)
	{
		BuildRefCS(FemalePlayerMeshAsset, FemaleRefCS);
	}
	else
	{
		FemaleRefCS = MaleRefCS;
	}
	const bool bShowFallbackHead = bUsingThreeSlotHumanMesh && (FallbackHeadMeshAsset != nullptr);
	UStaticMesh* DefaultHairMesh = (bUsingThreeSlotHumanMesh && FallbackHairMeshes.IsValidIndex(0)) ? FallbackHairMeshes[0].Get() : nullptr;

	if (EntityActors.Num() != static_cast<int32>(FM27_MAX_ENTITIES))
	{
		EntityActors.Reserve(FM27_MAX_ENTITIES);
		EntityPoseComps.Reserve(FM27_MAX_ENTITIES);
		EntityNumberComps.Reserve(FM27_MAX_ENTITIES);
		EntityNumberMats.Reserve(FM27_MAX_ENTITIES);
		EntityHeadAnchors.Reserve(FM27_MAX_ENTITIES);
		EntityFallbackHeadComps.Reserve(FM27_MAX_ENTITIES);
		EntityFallbackHairComps.Reserve(FM27_MAX_ENTITIES);
		EntityRealFaceComps.Reserve(FM27_MAX_ENTITIES);

		FActorSpawnParameters SpawnParams;
		SpawnParams.ObjectFlags |= RF_Transient;
		SpawnParams.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;

		for (uint32 i = 0; i < FM27_MAX_ENTITIES; ++i)
		{
			AActor* Act = World->SpawnActor<AActor>(AActor::StaticClass(), FVector::ZeroVector, FRotator::ZeroRotator, SpawnParams);
#if WITH_EDITOR
			Act->SetActorLabel(FString::Printf(TEXT("FM27_Entity_%02u"), i));
#endif
			USceneComponent* RootComp = NewObject<USceneComponent>(Act, TEXT("RootScene"));
			Act->SetRootComponent(RootComp);
			RootComp->RegisterComponent();

			UFM27PoseableMeshComponent* PoseComp = NewObject<UFM27PoseableMeshComponent>(Act, TEXT("LivePoseMesh"));
			PoseComp->SetupAttachment(RootComp);
			PoseComp->SetSkinnedAssetAndUpdate(PlayerMeshAsset, true);
			PoseComp->SetRelativeRotation(FRotator(0.0, -90.0, 0.0));
			PoseComp->SetCastShadow(true);
			PoseComp->SetCollisionEnabled(ECollisionEnabled::NoCollision);
			PoseComp->PrimaryComponentTick.bCanEverTick = false;
			ApplyPlayerMaterials(static_cast<int32>(i), PoseComp, 0);
			PoseComp->RegisterComponent();

			UStaticMeshComponent* NumComp = NewObject<UStaticMeshComponent>(Act, TEXT("BackShirtNumber"));
			UMaterialInstanceDynamic* NumMid = nullptr;
			NumComp->SetupAttachment(PoseComp, TEXT("spine_03"));
			if (PlaneMesh)
			{
				NumComp->SetStaticMesh(PlaneMesh);
			}
			NumComp->SetRelativeTransform(MaleBackNumTransform);
			NumComp->SetCastShadow(false);
			NumComp->SetCollisionEnabled(ECollisionEnabled::NoCollision);
			NumComp->SetVisibility(false, false);
			if (ShirtNumberBaseMaterial)
			{
				NumMid = UMaterialInstanceDynamic::Create(ShirtNumberBaseMaterial, Act);
				if (NumMid)
				{
					NumComp->SetMaterial(0, NumMid);
				}
			}
			NumComp->RegisterComponent();

			USceneComponent* HeadAnchor = NewObject<USceneComponent>(Act, TEXT("HeadAnchor"));
			HeadAnchor->SetupAttachment(PoseComp, TEXT("head"));
			HeadAnchor->SetRelativeTransform(MaleHeadAnchorTransform);
			HeadAnchor->RegisterComponent();

			UStaticMeshComponent* FallbackHeadComp = NewObject<UStaticMeshComponent>(Act, TEXT("FallbackHead"));
			FallbackHeadComp->SetupAttachment(HeadAnchor);
			FallbackHeadComp->SetRelativeLocation(FVector(0.0, -5.0, FallbackHeadOffsetZCm));
			if (FallbackHeadMeshAsset)
			{
				FallbackHeadComp->SetStaticMesh(FallbackHeadMeshAsset);
			}
			FallbackHeadComp->SetCastShadow(true);
			FallbackHeadComp->SetCollisionEnabled(ECollisionEnabled::NoCollision);
			// PoseComp already has its body mesh assigned at this point (SetSkinnedAssetAndUpdate above).
			FallbackHeadComp->SetVisibility(bShowFallbackHead && !BodyHasHeadSlot(PoseComp), false);
			if (EntitySkinMats.IsValidIndex(i) && EntitySkinMats[i])
			{
				FallbackHeadComp->SetMaterial(0, EntitySkinMats[i]);
			}
			FallbackHeadComp->RegisterComponent();

			UStaticMeshComponent* FallbackHairComp = NewObject<UStaticMeshComponent>(Act, TEXT("FallbackHair"));
			FallbackHairComp->SetupAttachment(HeadAnchor);
			if (BodyHasHeadSlot(PoseComp))
			{
				FVector HairLoc;
				FVector HairScale;
				GetBodyHeadHairTransform(false, 2, HairLoc, HairScale);
				FallbackHairComp->SetRelativeLocation(HairLoc);
				FallbackHairComp->SetRelativeScale3D(HairScale);
			}
			else
			{
				FallbackHairComp->SetRelativeLocation(FVector(0.0, -5.0, FallbackHeadOffsetZCm));
				FallbackHairComp->SetRelativeScale3D(FVector::OneVector);
			}
			if (DefaultHairMesh)
			{
				FallbackHairComp->SetStaticMesh(DefaultHairMesh);
			}
			FallbackHairComp->SetCastShadow(true);
			FallbackHairComp->SetCollisionEnabled(ECollisionEnabled::NoCollision);
			FallbackHairComp->SetVisibility(DefaultHairMesh != nullptr && (BodyHasHeadSlot(PoseComp) || bShowFallbackHead), false);
			if (EntityHairMats.IsValidIndex(i) && EntityHairMats[i])
			{
				FallbackHairComp->SetMaterial(0, EntityHairMats[i]);
			}
			FallbackHairComp->RegisterComponent();

			// Skinned RealFaces head: follows the body's bones through the leader pose, so it sits at
			// identity under the body component (its vertices are bound in the body's component space).
			USkeletalMeshComponent* RealFaceComp = NewObject<USkeletalMeshComponent>(Act, TEXT("RealFaceHead"));
			RealFaceComp->SetupAttachment(PoseComp);
			RealFaceComp->SetRelativeTransform(FTransform::Identity);
			RealFaceComp->bUseBoundsFromLeaderPoseComponent = true;
			RealFaceComp->PrimaryComponentTick.AddPrerequisite(this, PrimaryActorTick);
			RealFaceComp->SetCastShadow(true);
			RealFaceComp->bCastDynamicShadow = true;
			RealFaceComp->SetCollisionEnabled(ECollisionEnabled::NoCollision);
			RealFaceComp->SetVisibility(false, false);
			RealFaceComp->RegisterComponent();

			// RealFace eyeballs: placed by UpdateRealFaceEyes, hidden until a RealFace with a side file is mounted.
			UStaticMeshComponent* RealFaceEye0 = NewObject<UStaticMeshComponent>(Act, TEXT("RealFaceEye0"));
			RealFaceEye0->SetupAttachment(PoseComp, TEXT("head"));
			RealFaceEye0->SetCastShadow(false);
			RealFaceEye0->SetCollisionEnabled(ECollisionEnabled::NoCollision);
			RealFaceEye0->SetVisibility(false, false);
			RealFaceEye0->RegisterComponent();
			UStaticMeshComponent* RealFaceEye1 = NewObject<UStaticMeshComponent>(Act, TEXT("RealFaceEye1"));
			RealFaceEye1->SetupAttachment(PoseComp, TEXT("head"));
			RealFaceEye1->SetCastShadow(false);
			RealFaceEye1->SetCollisionEnabled(ECollisionEnabled::NoCollision);
			RealFaceEye1->SetVisibility(false, false);
			RealFaceEye1->RegisterComponent();

			Act->SetActorHiddenInGame(true);
			EntityActors.Add(Act);
			EntityPoseComps.Add(PoseComp);
			EntityNumberComps.Add(NumComp);
			EntityNumberMats.Add(NumMid);
			EntityHeadAnchors.Add(HeadAnchor);
			EntityFallbackHeadComps.Add(FallbackHeadComp);
			EntityFallbackHairComps.Add(FallbackHairComp);
			EntityRealFaceComps.Add(RealFaceComp);
			EntityRealFaceEye0Comps.Add(RealFaceEye0);
			EntityRealFaceEye1Comps.Add(RealFaceEye1);
			EntityPoseStates[i].Reset();
			EntityLastUniqueIds[i] = -1;
			EntityLastKitPair[i] = -1;
			EntityIsFemale[i] = false;
			EntityBodyType[i] = 2;
			EntityMountedRealFaceId[i] = -1;
			EntityNeckBandShown[i] = -1;
			UpdateBodyHeadSections(static_cast<int32>(i));
		}
	}
	else
	{
		for (int32 i = 0; i < EntityPoseComps.Num(); ++i)
		{
			EntityLastUniqueIds[i] = -1;
			EntityLastKitPair[i] = -1;
			EntityIsFemale[i] = false;
			EntityBodyType[i] = 2;
			EntityMountedRealFaceId[i] = -1;
			EntityNeckBandShown[i] = -1;
			const bool bIsFem = EntityIsFemale[i] && bFemaleRigReady;
			if (EntityPoseComps[i])
			{
				const int32 BtIdx = FMath::Clamp(EntityBodyType[i], 0, 4);
				USkeletalMesh* InitMesh = bIsFem
					? (FemaleBodyTypeMeshes.IsValidIndex(BtIdx) && FemaleBodyTypeMeshes[BtIdx] ? FemaleBodyTypeMeshes[BtIdx].Get() : FemalePlayerMeshAsset.Get())
					: (MaleBodyTypeMeshes.IsValidIndex(BtIdx) && MaleBodyTypeMeshes[BtIdx] ? MaleBodyTypeMeshes[BtIdx].Get() : PlayerMeshAsset.Get());
				EntityPoseComps[i]->SetSkinnedAssetAndUpdate(InitMesh, true);
				ApplyPlayerMaterials(i, EntityPoseComps[i], FMath::Max(0, EntityLastKitPair[i]));
			}
			if (EntityNumberComps.IsValidIndex(i) && EntityNumberComps[i])
			{
				EntityNumberComps[i]->SetRelativeTransform(bIsFem ? FemaleBackNumTransform : MaleBackNumTransform);
			}
			if (EntityHeadAnchors.IsValidIndex(i) && EntityHeadAnchors[i])
			{
				EntityHeadAnchors[i]->SetRelativeTransform(bIsFem ? FemaleHeadAnchorTransform : MaleHeadAnchorTransform);
			}
			if (EntityFallbackHeadComps.IsValidIndex(i) && EntityFallbackHeadComps[i])
			{
				EntityFallbackHeadComps[i]->SetRelativeLocation(FVector(0.0, -5.0, FallbackHeadOffsetZCm));
				if (FallbackHeadMeshAsset)
				{
					EntityFallbackHeadComps[i]->SetStaticMesh(FallbackHeadMeshAsset);
				}
				if (EntitySkinMats.IsValidIndex(i) && EntitySkinMats[i])
				{
					EntityFallbackHeadComps[i]->SetMaterial(0, EntitySkinMats[i]);
				}
				EntityFallbackHeadComps[i]->SetVisibility(bShowFallbackHead && EntityMountedRealFaceId[i] <= 0 && !BodyHasHeadSlot(EntityPoseComps[i]), false);
			}
			if (EntityFallbackHairComps.IsValidIndex(i) && EntityFallbackHairComps[i])
			{
				if (EntityPoseComps[i] && BodyHasHeadSlot(EntityPoseComps[i]))
				{
					FVector HairLoc;
					FVector HairScale;
					GetBodyHeadHairTransform(bIsFem, EntityBodyType[i], HairLoc, HairScale);
					EntityFallbackHairComps[i]->SetRelativeLocation(HairLoc);
					EntityFallbackHairComps[i]->SetRelativeScale3D(HairScale);
				}
				else
				{
					EntityFallbackHairComps[i]->SetRelativeLocation(FVector(0.0, -5.0, FallbackHeadOffsetZCm));
					EntityFallbackHairComps[i]->SetRelativeScale3D(FVector::OneVector);
				}
				if (DefaultHairMesh && EntityFallbackHairComps[i]->GetStaticMesh() == nullptr)
				{
					EntityFallbackHairComps[i]->SetStaticMesh(DefaultHairMesh);
				}
				if (EntityHairMats.IsValidIndex(i) && EntityHairMats[i])
				{
					EntityFallbackHairComps[i]->SetMaterial(0, EntityHairMats[i]);
				}
				EntityFallbackHairComps[i]->SetVisibility(
					DefaultHairMesh != nullptr && ((EntityPoseComps[i] && BodyHasHeadSlot(EntityPoseComps[i])) || bShowFallbackHead),
					false);
			}
			if (EntityRealFaceComps.IsValidIndex(i) && EntityRealFaceComps[i])
			{
				EntityRealFaceComps[i]->SetVisibility(false, false);
			}
		}
	}

	ApplyLightingAndWeather(
		CachedTimeOfDay,
		CachedWetness,
		CachedPitchPattern,
		CachedFogDensity,
		CachedWindStrength,
		CachedPrecipType,
		CachedPrecipIntensity);

#if WITH_EDITOR
	if (!World->IsGameWorld())
	{
		FAssetCompilingManager::Get().FinishAllCompilation();
		if (GShaderCompilingManager)
		{
			GShaderCompilingManager->FinishAllCompilation();
		}
		World->SendAllEndOfFrameUpdates();
		FlushRenderingCommands();
	}
#endif

	bRigInitialized = true;
	ReseedEffectRngs(0);
	RefreshHudStatusString(nullptr);
	return true;
}

void AFM27LiveBridgeActor::HideAllEntities()
{
	for (int32 i = 0; i < EntityActors.Num(); ++i)
	{
		if (IsValid(EntityActors[i]))
		{
			EntityActors[i]->SetActorHiddenInGame(true);
		}
		if (EntityPoseStates.IsValidIndex(i))
		{
			EntityPoseStates[i].Reset();
		}
		if (EntityInterpCurr.IsValidIndex(i) && EntityInterpPrev.IsValidIndex(i))
		{
			EntityInterpCurr[i].bValid = false;
			EntityInterpPrev[i].bValid = false;
		}
		bInterpBallHasPrev = false;
		bInterpBallHasCurr = false;
		DeferredBallEvents.Reset();
		if (EntityRealFaceComps.IsValidIndex(i) && EntityRealFaceComps[i])
		{
			EntityRealFaceComps[i]->SetVisibility(false, false);
		}
		if (EntityFallbackHairComps.IsValidIndex(i) && EntityFallbackHairComps[i])
		{
			EntityFallbackHairComps[i]->SetVisibility(false, false);
		}
		EntityLastUniqueIds[i] = -1;
		EntityLastKitPair[i] = -1;
		EntityMountedRealFaceId[i] = -1;
		EntityNeckBandShown[i] = -1;
		EntityIsGoalkeeper[i] = false;
		bHasEntityPrevPos[i] = false;
		EntityVelCmPerSec[i] = FVector::ZeroVector;
		EntityLowerStain[i] = 0.0f;
		EntityUpperStain[i] = 0.0f;
		EntityExertion[i] = 0.0f;
		EntityStainSide[i] = 0.0f;
		EntityLastSlideStainSec[i] = -10.0;
		EntityNextBreathSec[i] = 0.20f + static_cast<float>(i % 7) * 0.22f;
		UpdateRealFaceEyes(i, false);
	}
	BreathParticles.Reset();
	if (IsValid(BreathVaporISM) && bBreathHadInstances)
	{
		BreathVaporISM->ClearInstances();
		bBreathHadInstances = false;
	}
	if (BallActor)
	{
		BallActor->SetActorHiddenInGame(true);
	}
	bHasPrevBallPos = false;
	bHasLastFrameMatchTime = false;
	bLastFrameIsReplay = false;
	bHasLastAppliedFrameSeq = false;
	LastAppliedFrameSeq = 0;
	VisibleEntityCount = 0;
}

void AFM27LiveBridgeActor::ApplyLightingAndWeather(
	float TimeOfDay,
	float WetnessStrength,
	int32 PitchPattern,
	float InFogDensity,
	float InWindStrength,
	uint8 InPrecipType,
	float InPrecipIntensity)
{
	CachedTimeOfDay = TimeOfDay;
	CachedWetness = FMath::Clamp(WetnessStrength, 0.0f, 1.0f);
	CachedPitchPattern = PitchPattern;
	CachedFogDensity = FMath::Max(0.0f, InFogDensity);
	CachedWindStrength = FMath::Max(0.0f, InWindStrength);
	CachedPrecipType = InPrecipType;
	CachedPrecipIntensity = FMath::Clamp(InPrecipIntensity, 0.0f, 1.0f);

	int32 Mode = LightingPreset;
	if (Mode <= 0 || Mode > 3)
	{
		const float Hour = (TimeOfDay >= 0.0f && TimeOfDay <= 1.5f) ? (TimeOfDay * 24.0f) : TimeOfDay;
		if (Hour >= 16.5f && Hour < 18.75f)
		{
			Mode = 2; // Golden Hour
		}
		else if (Hour >= 18.75f || Hour < 6.0f)
		{
			Mode = 3; // Night Floodlights
		}
		else
		{
			Mode = 1; // Daylight
		}
	}
	EffectiveLightingMode = Mode;

	int32 WMode = WeatherPreset;
	if (WMode <= 0 || WMode > 5)
	{
		if (CachedPrecipType == EFM27PrecipitationType::Snow)
		{
			WMode = 5;
		}
		else if (CachedPrecipType == EFM27PrecipitationType::HeavyRain
			|| (CachedPrecipType == EFM27PrecipitationType::Rain && CachedPrecipIntensity >= 0.8f))
		{
			WMode = 4;
		}
		else if (CachedPrecipType == EFM27PrecipitationType::Drizzle || CachedPrecipType == EFM27PrecipitationType::Rain)
		{
			WMode = 3;
		}
		else if (CachedFogDensity >= 0.25f || CachedWetness >= 0.45f)
		{
			WMode = 2;
		}
		else
		{
			WMode = 1;
		}
	}
	EffectiveWeatherMode = WMode;

	// C++ FRotator is (Pitch, Yaw, Roll). Negative Pitch aims downward onto the pitch.
	// Phase 1 Broadcast Overhaul: Hardware Ray-Traced Lumen GI + Reflections + VSM + MegaLights.
	FRotator KeyRot(-46.0, 32.0, 0.0);
	float KeyIntensity = 95000.0f;
	float KeyTemp = 5750.0f;
	float KeySourceAngle = 0.85f;
	bool bUseSunAtmosphere = true;
	bool bKeyCastShadows = true;
	float SkyIntensity = 1.75f;
	FLinearColor SkyTint(0.92f, 0.95f, 1.0f, 1.0f);
	FLinearColor LowerHemiColor(0.14f, 0.19f, 0.12f, 1.0f);
	// UE divides ExponentialHeightFog FogDensity by 1000 (SceneCore.cpp:404); values below are in real UE units.
	float FogDensity = 0.0020f;
	float FogStartDist = 4500.0f;
	FLinearColor FogInscatter(0.58f, 0.70f, 0.86f, 1.0f);
	float AutoExposureBias = -13.6f;
	float FloodIntensityCd = 0.0f;
	bool bFloodCastShadows = false;
	FLinearColor FloodColor(0.96f, 0.98f, 1.0f, 1.0f);
	float FloodSpecScale = 0.55f;
	float StandCanopyCd = 0.0f;
	float TurfDesat = 0.06f;
	float TurfBright = 1.0f;

	if (bUsePhysicalSunPosition)
	{
		const float LocalHour = (TimeOfDay >= 0.0f && TimeOfDay <= 1.5f) ? (TimeOfDay * 24.0f) : FMath::Clamp(TimeOfDay, 0.0f, 24.0f);
		FRotator PhysRot = KeyRot;
		float ElevDeg = 45.0f;
		float AzDeg = 180.0f;
		if (ComputePhysicalSolarState(LocalHour, PhysRot, ElevDeg, AzDeg))
		{
			LastComputedSunRot = PhysRot;
			LastComputedSunElevationDeg = ElevDeg;
			LastComputedSunAzimuthDeg = AzDeg;
			if (LightingPreset <= 0 || LightingPreset > 3)
			{
				if (ElevDeg < -2.0f)
				{
					Mode = 3;
					EffectiveLightingMode = 3;
				}
				else if (ElevDeg < 14.0f)
				{
					Mode = 2;
					EffectiveLightingMode = 2;
				}
				else
				{
					Mode = 1;
					EffectiveLightingMode = 1;
				}
			}
		}
	}
	else
	{
		LastComputedSunRot = KeyRot;
		LastComputedSunElevationDeg = static_cast<float>(-KeyRot.Pitch);
		LastComputedSunAzimuthDeg = 180.0f;
	}

	if (Mode == 2) // Golden Hour (late afternoon sun + warm evening stadium floodlights)
	{
		KeyRot = FRotator(-24.0, 26.0, 0.0);
		KeyIntensity = 62000.0f;
		KeyTemp = 4050.0f;
		KeySourceAngle = 1.15f;
		SkyIntensity = 2.15f;
		SkyTint = FLinearColor(1.0f, 0.87f, 0.74f, 1.0f);
		LowerHemiColor = FLinearColor(0.18f, 0.15f, 0.11f, 1.0f);
		FogDensity = 0.0045f;
		FogStartDist = 4000.0f;
		FogInscatter = FLinearColor(0.84f, 0.66f, 0.48f, 1.0f);
		AutoExposureBias = -12.4f;
		FloodIntensityCd = 1800000.0f;
		bFloodCastShadows = true;
		StandCanopyCd = 320000.0f;
		TurfDesat = 0.06f;
	}
	else if (Mode == 3) // Night Floodlights (4-corner MegaLights IES spotlights + canopy fill)
	{
		KeyRot = FRotator(-75.0, 25.0, 0.0);
		KeyIntensity = 0.0f;
		KeyTemp = 6200.0f;
		bUseSunAtmosphere = false;
		bKeyCastShadows = false;
		SkyIntensity = 0.40f;
		SkyTint = FLinearColor(0.15f, 0.21f, 0.34f, 1.0f);
		LowerHemiColor = FLinearColor(0.05f, 0.07f, 0.09f, 1.0f);
		FogDensity = 0.0025f;
		FogStartDist = 4200.0f;
		FogInscatter = FLinearColor(0.10f, 0.14f, 0.21f, 1.0f);
		AutoExposureBias = -8.25f;
		FloodIntensityCd = 2800000.0f;
		bFloodCastShadows = true;
		FloodColor = FLinearColor(0.96f, 0.98f, 1.0f, 1.0f);
		FloodSpecScale = 0.72f;
		StandCanopyCd = 340000.0f;
		TurfDesat = 0.06f;
	}

	// Override sun direction & atmospheric color temperature with physical NOAA solar solver when active.
	if (bUsePhysicalSunPosition && Mode != 3)
	{
		KeyRot = LastComputedSunRot;
		const float ElevClamped = FMath::Clamp(LastComputedSunElevationDeg, 2.0f, 80.0f);
		const float LowT = FMath::Clamp((ElevClamped - 3.0f) / 22.0f, 0.0f, 1.0f);
		KeyTemp = FMath::Lerp(3450.0f, 5850.0f, LowT);
		KeyIntensity = FMath::Lerp(48000.0f, 98000.0f, FMath::Pow(LowT, 0.7f));
	}

	float EffectiveWetness = (WeatherPreset == 0) ? CachedWetness : 0.0f;
	float SnowCoverage = 0.0f;
	float RainIntensity = 0.0f;
	float SnowIntensity = 0.0f;
	float RainRipples = 0.0f;
	float VolExtinction = (Mode == 3) ? 0.14f : ((Mode == 2) ? 0.10f : 0.0f);
	float VolDist = (Mode == 3) ? 0.65f : 0.45f;
	float FloodVolScatter = (Mode == 3) ? 1.0f : ((Mode == 2) ? 0.8f : 0.0f);
	float ColorContrastVal = (Mode == 3) ? 1.08f : ((Mode == 2) ? 1.06f : 1.04f);
	float ColorSaturationVal = (Mode == 2) ? 1.03f : 0.98f;
	FLinearColor ColorGainVal = (Mode == 2) ? FLinearColor(1.03f, 0.99f, 0.93f, 1.0f) : FLinearColor(1.0f, 1.0f, 1.0f, 1.0f);
	float BloomIntensityVal = (Mode == 3) ? 0.24f : ((Mode == 2) ? 0.22f : 0.16f);
	float BloomThresholdVal = (Mode == 3) ? 1.8f : ((Mode == 2) ? 2.0f : 2.4f);
	FLinearColor PrecipTint(0.86f, 0.91f, 0.98f, 1.0f);

	if (WMode == 2) // Overcast
	{
		if (Mode != 3) { bKeyCastShadows = false; }
		KeyIntensity *= (Mode == 2) ? 0.20f : 0.22f;
		KeyTemp = (Mode == 2) ? 4400.0f : 6350.0f;
		KeySourceAngle = 14.0f;
		SkyIntensity *= (Mode == 2) ? 1.45f : 1.85f;
		SkyTint = (Mode == 3)
			? FLinearColor(0.18f, 0.23f, 0.32f, 1.0f)
			: ((Mode == 2) ? FLinearColor(0.92f, 0.72f, 0.58f, 1.0f) : FLinearColor(0.78f, 0.83f, 0.90f, 1.0f));
		FogDensity = FMath::Max(FogDensity, (Mode == 3) ? 0.0045f : 0.014f);
		FogStartDist = 2200.0f;
		FogInscatter = (Mode == 3)
			? FLinearColor(0.13f, 0.16f, 0.22f, 1.0f)
			: ((Mode == 2) ? FLinearColor(0.74f, 0.56f, 0.50f, 1.0f) : FLinearColor(0.55f, 0.60f, 0.67f, 1.0f));
		AutoExposureBias += (Mode == 3) ? 0.10f : ((Mode == 2) ? 1.45f : 1.75f);
		TurfDesat = 0.14f;
		EffectiveWetness = (WeatherPreset == 0) ? CachedWetness : 0.15f;
		if (Mode == 2)
		{
			FloodIntensityCd = 5500000.0f;
			bFloodCastShadows = true;
			FloodSpecScale = 0.52f;
			StandCanopyCd = 900000.0f;
			VolExtinction = 0.22f;
			FloodVolScatter = 1.6f;
			ColorGainVal = FLinearColor(1.02f, 0.96f, 0.95f, 1.0f);
			BloomIntensityVal = 0.26f;
			BloomThresholdVal = 1.9f;
		}
		else
		{
			VolExtinction = (Mode == 3) ? 0.25f : 0.12f;
			FloodVolScatter = (Mode == 3) ? 1.4f : 0.0f;
			ColorGainVal = FLinearColor(0.96f, 0.98f, 1.02f, 1.0f);
		}
		ColorContrastVal = 1.06f;
		ColorSaturationVal = (Mode == 2) ? 1.00f : 0.94f;
	}
	else if (WMode == 3) // Rain
	{
		if (Mode != 3) { bKeyCastShadows = false; }
		KeyIntensity *= (Mode == 2) ? 0.14f : 0.20f;
		KeyTemp = (Mode == 2) ? 4800.0f : 6500.0f;
		KeySourceAngle = 16.0f;
		SkyIntensity *= (Mode == 2) ? 1.35f : 1.95f;
		SkyTint = (Mode == 3)
			? FLinearColor(0.15f, 0.21f, 0.32f, 1.0f)
			: ((Mode == 2) ? FLinearColor(0.74f, 0.62f, 0.66f, 1.0f) : FLinearColor(0.70f, 0.78f, 0.88f, 1.0f));
		FogDensity = FMath::Max(FogDensity, (Mode == 3) ? 0.0055f : 0.014f);
		FogStartDist = 2000.0f;
		FogInscatter = (Mode == 3)
			? FLinearColor(0.10f, 0.14f, 0.22f, 1.0f)
			: ((Mode == 2) ? FLinearColor(0.62f, 0.50f, 0.52f, 1.0f) : FLinearColor(0.46f, 0.54f, 0.64f, 1.0f));
		AutoExposureBias += (Mode == 3) ? 0.05f : ((Mode == 2) ? 2.05f : 2.10f);
		if (Mode == 2)
		{
			FloodIntensityCd = 7000000.0f;
			bFloodCastShadows = true;
			FloodSpecScale = 0.68f;
			StandCanopyCd = 1100000.0f;
		}
		else
		{
			FloodIntensityCd *= 1.10f;
			FloodSpecScale = 0.74f;
			StandCanopyCd = (Mode == 3) ? 260000.0f : 0.0f;
		}
		TurfDesat = 0.10f;
		TurfBright = 0.98f;
		EffectiveWetness = (WeatherPreset == 0) ? FMath::Max(CachedWetness, 0.60f) : 0.72f;
		RainIntensity = (WeatherPreset == 0) ? FMath::Clamp(CachedPrecipIntensity, 0.35f, 0.85f) : 0.68f;
		RainRipples = 0.68f;
		VolExtinction = (Mode == 3) ? 0.35f : ((Mode == 2) ? 0.40f : 0.20f);
		FloodVolScatter = (Mode == 3) ? 2.0f : ((Mode == 2) ? 2.2f : 0.0f);
		ColorContrastVal = 1.08f;
		ColorSaturationVal = 1.04f;
		ColorGainVal = (Mode == 2) ? FLinearColor(1.01f, 0.96f, 0.98f, 1.0f) : FLinearColor(0.95f, 0.98f, 1.04f, 1.0f);
		BloomIntensityVal = (Mode == 3) ? 0.34f : ((Mode == 2) ? 0.32f : 0.20f);
		BloomThresholdVal = (Mode == 3) ? 1.6f : ((Mode == 2) ? 1.7f : 2.2f);
		PrecipTint = (Mode == 3)
			? FLinearColor(0.90f, 0.94f, 1.0f, 1.0f)
			: ((Mode == 2) ? FLinearColor(0.95f, 0.90f, 0.92f, 1.0f) : FLinearColor(0.84f, 0.90f, 0.96f, 1.0f));
	}
	else if (WMode == 4) // Heavy Rain
	{
		if (Mode != 3) { bKeyCastShadows = false; }
		KeyIntensity *= (Mode == 2) ? 0.10f : 0.14f;
		KeyTemp = (Mode == 2) ? 5000.0f : 6700.0f;
		KeySourceAngle = 18.0f;
		SkyIntensity *= (Mode == 2) ? 1.65f : 1.90f;
		SkyTint = (Mode == 3)
			? FLinearColor(0.12f, 0.18f, 0.29f, 1.0f)
			: ((Mode == 2) ? FLinearColor(0.52f, 0.50f, 0.60f, 1.0f) : FLinearColor(0.60f, 0.69f, 0.82f, 1.0f));
		FogDensity = FMath::Max(FogDensity, (Mode == 3) ? 0.0085f : 0.022f);
		FogStartDist = 1600.0f;
		FogInscatter = (Mode == 3)
			? FLinearColor(0.09f, 0.13f, 0.20f, 1.0f)
			: ((Mode == 2) ? FLinearColor(0.46f, 0.42f, 0.48f, 1.0f) : FLinearColor(0.42f, 0.50f, 0.60f, 1.0f));
		AutoExposureBias += (Mode == 3) ? 0.08f : ((Mode == 2) ? 2.35f : 2.25f);
		if (Mode == 2)
		{
			FloodIntensityCd = 8500000.0f;
			bFloodCastShadows = true;
			FloodSpecScale = 0.74f;
			StandCanopyCd = 1100000.0f;
		}
		else
		{
			FloodIntensityCd *= 1.15f;
			FloodSpecScale = 0.78f;
			StandCanopyCd = (Mode == 3) ? 240000.0f : 0.0f;
		}
		TurfDesat = 0.12f;
		TurfBright = 0.94f;
		EffectiveWetness = 1.0f;
		RainIntensity = 1.0f;
		RainRipples = 1.0f;
		VolExtinction = (Mode == 3) ? 0.55f : ((Mode == 2) ? 0.55f : 0.30f);
		FloodVolScatter = (Mode == 3) ? 2.8f : ((Mode == 2) ? 3.0f : 0.0f);
		ColorContrastVal = 1.10f;
		ColorSaturationVal = 1.06f;
		ColorGainVal = (Mode == 2) ? FLinearColor(1.00f, 0.96f, 0.99f, 1.0f) : FLinearColor(0.94f, 0.97f, 1.05f, 1.0f);
		BloomIntensityVal = (Mode == 3) ? 0.38f : ((Mode == 2) ? 0.36f : 0.24f);
		BloomThresholdVal = (Mode == 3) ? 1.5f : ((Mode == 2) ? 1.6f : 2.1f);
		PrecipTint = (Mode == 3)
			? FLinearColor(0.93f, 0.96f, 1.0f, 1.0f)
			: ((Mode == 2) ? FLinearColor(0.96f, 0.91f, 0.94f, 1.0f) : FLinearColor(0.86f, 0.92f, 0.98f, 1.0f));
	}
	else if (WMode == 5) // Snow
	{
		if (Mode != 3) { bKeyCastShadows = false; }
		KeyIntensity *= (Mode == 2) ? 0.18f : 0.20f;
		KeyTemp = (Mode == 2) ? 5200.0f : 6600.0f;
		KeySourceAngle = 18.0f;
		SkyIntensity *= (Mode == 2) ? 1.95f : 1.90f;
		SkyTint = (Mode == 3)
			? FLinearColor(0.22f, 0.28f, 0.38f, 1.0f)
			: ((Mode == 2) ? FLinearColor(0.86f, 0.78f, 0.80f, 1.0f) : FLinearColor(0.84f, 0.90f, 0.98f, 1.0f));
		FogDensity = FMath::Max(FogDensity, (Mode == 3) ? 0.008f : 0.016f);
		FogStartDist = 1600.0f;
		FogInscatter = (Mode == 3)
			? FLinearColor(0.14f, 0.18f, 0.25f, 1.0f)
			: ((Mode == 2) ? FLinearColor(0.72f, 0.64f, 0.68f, 1.0f) : FLinearColor(0.68f, 0.75f, 0.85f, 1.0f));
		AutoExposureBias += (Mode == 3) ? -0.20f : ((Mode == 2) ? 0.55f : 0.42f);
		if (Mode == 2)
		{
			FloodIntensityCd = 5500000.0f;
			bFloodCastShadows = true;
			StandCanopyCd = 900000.0f;
		}
		else
		{
			StandCanopyCd = (Mode == 3) ? 260000.0f : 0.0f;
		}
		TurfDesat = 0.16f;
		TurfBright = 0.98f;
		EffectiveWetness = 0.20f;
		SnowCoverage = 0.62f;
		SnowIntensity = (WeatherPreset == 0) ? FMath::Clamp(CachedPrecipIntensity, 0.45f, 1.0f) : 0.88f;
		VolExtinction = (Mode == 3) ? 0.45f : ((Mode == 2) ? 0.45f : 0.25f);
		FloodVolScatter = (Mode == 3) ? 2.2f : ((Mode == 2) ? 2.0f : 0.0f);
		ColorContrastVal = 1.06f;
		ColorSaturationVal = 0.94f;
		ColorGainVal = (Mode == 2) ? FLinearColor(1.01f, 0.98f, 0.98f, 1.0f) : FLinearColor(0.97f, 0.99f, 1.03f, 1.0f);
		BloomIntensityVal = (Mode == 3) ? 0.34f : ((Mode == 2) ? 0.32f : 0.26f);
		BloomThresholdVal = (Mode == 3) ? 1.6f : ((Mode == 2) ? 1.8f : 2.1f);
		PrecipTint = FLinearColor(0.95f, 0.97f, 1.0f, 1.0f);
	}

	if (WeatherPreset == 0 && CachedFogDensity > 0.01f)
	{
		FogDensity = FMath::Max(FogDensity, 0.0020f + CachedFogDensity * 0.025f);
	}

	// With HWRT Lumen GI enabled, sunlit turf naturally bounces green/warm fill into shaded stands
	// and players, so Day/Golden Clear no longer need the artificial solid-lower-hemisphere boost.
	const bool bClearWeather = (WMode == 1);
	bool bSolidLowerHemi = false;
	float AOIntensityVal = (WMode >= 2 && Mode != 3) ? 0.35f : 0.24f;
	float LocalExpShadow = (Mode == 1 && bClearWeather) ? 0.62f : 0.70f;
	float LocalExpHighlight = 0.86f;
	float StandCanopyRadius = 11000.0f;
	if (Mode == 3)
	{
		bSolidLowerHemi = true;
		LowerHemiColor = FLinearColor(20.0f, 24.0f, 20.0f, 1.0f);
		AOIntensityVal = 0.28f;
		LocalExpShadow = 0.74f;
		LocalExpHighlight = 0.92f;
		StandCanopyCd *= (WMode >= 3) ? 1.35f : 1.05f;
		if (bClearWeather)
		{
			TurfBright *= 0.82f;
		}
	}

	// Day overcast read brighter and bluer than a sunny day: its key light is unshadowed (so it reaches
	// seats under the roofs) and exposure is lifted 1.75 stops. Make it greyer and gloomier: cut exposure,
	// give most of it back to the turf, desaturate, neutral grey fill and fog, and a grey sky (applied to
	// SkyAtmosphere below, before the sky light recapture, so the stand fill picks up the grey sky).
	const bool bDayOvercast = (Mode == 1 && WMode == 2);
	const float Gloom = bDayOvercast ? FMath::Clamp(DayOvercastGloom, 0.0f, 2.0f) : 0.0f;
	const float GloomTint = FMath::Min(Gloom, 1.0f);
	// The sky keeps the look it has at gloom 0.6 whatever the scene gloom: its luminance factor below
	// undoes the extra exposure cut.
	const float SkyGloom = bDayOvercast ? 0.6f : 0.0f;
	if (bDayOvercast)
	{
		AutoExposureBias -= 0.55f * Gloom;
		TurfBright *= FMath::Pow(2.0f, 0.40f * Gloom);
		ColorSaturationVal -= 0.10f * Gloom;
		SkyTint = FMath::Lerp(SkyTint, FLinearColor(0.80f, 0.82f, 0.85f, 1.0f), GloomTint);
		FogInscatter = FMath::Lerp(FogInscatter, FLinearColor(0.60f, 0.62f, 0.65f, 1.0f), GloomTint);
		// Light haze in the air. UE divides FogDensity by 1000 (SceneCore.cpp), so the presets' 0.00002-0.0001
		// is invisible; 0.02 (UE's default, fog 1) gives about 8% haze on the far stand from the stands camera.
		FogDensity = FMath::Max(FogDensity, 0.02f * FMath::Clamp(DayOvercastFog, 0.0f, 8.0f));
		FogStartDist = 1500.0f;
	}
	LastAutoExposureBias = AutoExposureBias;

	if (SkyAtmosphereComp)
	{
		if (!bSkyAtmoDefaultsCached)
		{
			SkyAtmoDefaultRayleighScale = SkyAtmosphereComp->RayleighScatteringScale;
			SkyAtmoDefaultRayleighColor = SkyAtmosphereComp->RayleighScattering;
			SkyAtmoDefaultMieScale = SkyAtmosphereComp->MieScatteringScale;
			SkyAtmoDefaultLuminance = SkyAtmosphereComp->SkyLuminanceFactor;
			bSkyAtmoDefaultsCached = true;
		}
		// Grey overcast sky: wavelength-neutral Rayleigh (white, not blue), more Mie haze, slightly dimmed.
		// Gloom is 0 outside day overcast, which restores the level defaults.
		SkyAtmosphereComp->SetRayleighScatteringScale(SkyAtmoDefaultRayleighScale);
		SkyAtmosphereComp->SetRayleighScattering(FMath::Lerp(SkyAtmoDefaultRayleighColor, FLinearColor(0.55f, 0.55f, 0.55f, 1.0f), SkyGloom));
		SkyAtmosphereComp->SetMieScatteringScale(SkyAtmoDefaultMieScale * (1.0f + 2.0f * SkyGloom));
		SkyAtmosphereComp->SetSkyLuminanceFactor(SkyAtmoDefaultLuminance * ((1.0f - 0.15f * SkyGloom) * FMath::Pow(2.0f, 0.55f * (Gloom - SkyGloom))));
	}

	if (KeyLightActor)
	{
		KeyLightActor->SetActorRotation(KeyRot);
		if (UDirectionalLightComponent* DLC = Cast<UDirectionalLightComponent>(KeyLightActor->GetLightComponent()))
		{
			DLC->SetAtmosphereSunLight(bUseSunAtmosphere);
			DLC->SetAtmosphereSunLightIndex(0);
			DLC->SetCastShadows(bKeyCastShadows);
			DLC->SetIntensity(KeyIntensity);
			DLC->bUseTemperature = true;
			DLC->SetTemperature(KeyTemp);
			DLC->LightSourceAngle = KeySourceAngle;
			DLC->SetDynamicShadowDistanceMovableLight(15000.0f);
			DLC->SetDynamicShadowCascades(4);
			DLC->SetCascadeDistributionExponent(2.8f);
			DLC->SetShadowBias(0.22f);
			DLC->SetShadowSlopeBias(0.32f);
			DLC->ContactShadowLength = 0.025f;
			DLC->MarkRenderStateDirty();
		}
	}
	if (SkyLightActor)
	{
		if (USkyLightComponent* SLC = SkyLightActor->GetLightComponent())
		{
			SLC->SetCastShadows(false);
			if (SLC->bLowerHemisphereIsBlack != bSolidLowerHemi)
			{
				// The scene proxy reads this flag at creation, so a flip needs a render state rebuild.
				SLC->bLowerHemisphereIsBlack = bSolidLowerHemi;
				SLC->MarkRenderStateDirty();
			}
			SLC->SetLowerHemisphereColor(LowerHemiColor);
			if (SLC->SourceType != SLS_CapturedScene || SLC->bRealTimeCapture)
			{
				SLC->SourceType = SLS_CapturedScene;
				SLC->SetRealTimeCapture(false);
				SLC->MarkRenderStateDirty();
			}
			SLC->SetIntensity(SkyIntensity);
			SLC->SetLightColor(SkyTint);
		}
	}
	if (HeightFogActor)
	{
		if (UExponentialHeightFogComponent* HFC = HeightFogActor->GetComponent())
		{
			HFC->SetFogDensity(FogDensity);
			HFC->SetStartDistance(FogStartDist);
			HFC->SetFogInscatteringColor(FogInscatter);
			const bool bEnableVolFog = (Mode == 3) || (Mode == 2 && WMode >= 2) || (WMode >= 3);
			HFC->SetVolumetricFog(bEnableVolFog);
			HFC->SetVolumetricFogScatteringDistribution(VolDist);
			HFC->SetVolumetricFogAlbedo(FColor(214, 230, 248, 255));
			HFC->SetVolumetricFogExtinctionScale(VolExtinction);
			HFC->SetVolumetricFogDistance(16000.0f);
			HFC->MarkRenderStateDirty();
		}
	}
	if (PostProcessActor)
	{
		PostProcessActor->Settings.bOverride_DynamicGlobalIlluminationMethod = true;
		PostProcessActor->Settings.DynamicGlobalIlluminationMethod = EDynamicGlobalIlluminationMethod::Lumen;
		PostProcessActor->Settings.bOverride_ReflectionMethod = true;
		PostProcessActor->Settings.ReflectionMethod = EReflectionMethod::Lumen;
		PostProcessActor->Settings.bOverride_LumenSceneLightingQuality = true;
		PostProcessActor->Settings.LumenSceneLightingQuality = 2.0f;
		PostProcessActor->Settings.bOverride_LumenFinalGatherQuality = true;
		PostProcessActor->Settings.LumenFinalGatherQuality = 2.0f;
		PostProcessActor->Settings.bOverride_LumenReflectionQuality = true;
		PostProcessActor->Settings.LumenReflectionQuality = 2.0f;
		PostProcessActor->Settings.bOverride_LumenRayLightingMode = true;
		PostProcessActor->Settings.LumenRayLightingMode = ELumenRayLightingModeOverride::HitLighting;
		PostProcessActor->Settings.bOverride_bMegaLights = true;
		PostProcessActor->Settings.bMegaLights = true;
		PostProcessActor->Settings.bOverride_AutoExposureMethod = true;
		PostProcessActor->Settings.AutoExposureMethod = EAutoExposureMethod::AEM_Manual;
		PostProcessActor->Settings.bOverride_AutoExposureApplyPhysicalCameraExposure = true;
		PostProcessActor->Settings.AutoExposureApplyPhysicalCameraExposure = false;
		PostProcessActor->Settings.bOverride_AutoExposureBias = true;
		PostProcessActor->Settings.AutoExposureBias = AutoExposureBias;
		PostProcessActor->Settings.bOverride_FilmSlope = true;
		PostProcessActor->Settings.FilmSlope = 0.86f;
		PostProcessActor->Settings.bOverride_FilmToe = true;
		PostProcessActor->Settings.FilmToe = 0.52f;
		PostProcessActor->Settings.bOverride_FilmShoulder = true;
		PostProcessActor->Settings.FilmShoulder = 0.34f;
		PostProcessActor->Settings.bOverride_ColorSaturation = true;
		PostProcessActor->Settings.ColorSaturation = FVector4(ColorSaturationVal, ColorSaturationVal, ColorSaturationVal, 1.0f);
		PostProcessActor->Settings.bOverride_ColorContrast = true;
		PostProcessActor->Settings.ColorContrast = FVector4(ColorContrastVal, ColorContrastVal, ColorContrastVal, 1.0f);
		PostProcessActor->Settings.bOverride_ColorGain = true;
		PostProcessActor->Settings.ColorGain = FVector4(ColorGainVal.R, ColorGainVal.G, ColorGainVal.B, 1.0f);
		PostProcessActor->Settings.bOverride_BloomIntensity = true;
		PostProcessActor->Settings.BloomIntensity = BloomIntensityVal;
		PostProcessActor->Settings.bOverride_BloomThreshold = true;
		PostProcessActor->Settings.BloomThreshold = BloomThresholdVal;
		PostProcessActor->Settings.bOverride_AmbientOcclusionIntensity = true;
		PostProcessActor->Settings.AmbientOcclusionIntensity = AOIntensityVal;
		PostProcessActor->Settings.bOverride_MotionBlurAmount = true;
		PostProcessActor->Settings.MotionBlurAmount = 0.20f;
		PostProcessActor->Settings.bOverride_MotionBlurMax = true;
		PostProcessActor->Settings.MotionBlurMax = 1.5f;
		PostProcessActor->Settings.bOverride_LocalExposureMethod = true;
		PostProcessActor->Settings.LocalExposureMethod = ELocalExposureMethod::Bilateral;
		PostProcessActor->Settings.bOverride_LocalExposureHighlightContrastScale = true;
		PostProcessActor->Settings.LocalExposureHighlightContrastScale = LocalExpHighlight;
		PostProcessActor->Settings.bOverride_LocalExposureShadowContrastScale = true;
		PostProcessActor->Settings.LocalExposureShadowContrastScale = LocalExpShadow;
	}
	UTextureLightProfile* FloodIes = LoadObject<UTextureLightProfile>(nullptr, TEXT("/Game/Gate3/Lighting/IES_StadiumFloodlight.IES_StadiumFloodlight"));
	const FVector MidfieldTarget(0.0, 0.0, 0.0);
	static const FVector FloodTowerPositions[4] = {
		FVector(-5000.0, -3500.0, 2950.0),
		FVector(5000.0, -3500.0, 2950.0),
		FVector(-5000.0, 3500.0, 2950.0),
		FVector(5000.0, 3500.0, 2950.0)
	};
	for (ASpotLight* SL : FloodLightActors)
	{
		if (!IsValid(SL))
		{
			continue;
		}
#if WITH_EDITOR
		const FString Label = SL->GetActorLabel();
		for (int32 TowerIdx = 0; TowerIdx < 4; ++TowerIdx)
		{
			if (Label == FString::Printf(TEXT("Light_FloodTower_%d"), TowerIdx))
			{
				SL->SetActorLocation(FloodTowerPositions[TowerIdx]);
				break;
			}
		}
#endif
		if (USpotLightComponent* SLC = Cast<USpotLightComponent>(SL->GetLightComponent()))
		{
			const FRotator AimRot = (MidfieldTarget - SL->GetActorLocation()).Rotation();
			SL->SetActorRotation(AimRot);
			SLC->SetIntensityUnits(ELightUnits::Candelas);
			SLC->SetInnerConeAngle(20.0f);
			SLC->SetOuterConeAngle(58.0f);
			SLC->SetAttenuationRadius(18500.0f);
			SLC->SetSourceRadius(250.0f);
			SLC->bAllowMegaLights = true;
			SLC->MegaLightsShadowMethod = EMegaLightsShadowMethod::RayTracing;
			if (FloodIes)
			{
				SLC->SetIESTexture(FloodIes);
				SLC->SetUseIESBrightness(false);
			}
			SLC->SetCastShadows(bFloodCastShadows);
			SLC->ShadowResolutionScale = 1.0f;
			SLC->SetShadowBias(0.08f);
			SLC->SetShadowSlopeBias(0.16f);
			SLC->ContactShadowLength = 0.025f;
			SLC->SetLightColor(FloodColor);
			SLC->SetSpecularScale(FloodSpecScale);
			SLC->SetVolumetricScatteringIntensity(FloodVolScatter);
			SLC->SetIntensity(FloodIntensityCd);
			SLC->MarkRenderStateDirty();
		}
	}
	for (APointLight* PL : StandCanopyLightActors)
	{
		if (!IsValid(PL))
		{
			continue;
		}
		if (UPointLightComponent* PLC = Cast<UPointLightComponent>(PL->GetLightComponent()))
		{
			PLC->SetIntensityUnits(ELightUnits::Candelas);
			PLC->SetAttenuationRadius(StandCanopyRadius);
			PLC->SetSourceRadius(150.0f);
			PLC->bAllowMegaLights = true;
			PLC->SetCastShadows(false);
			PLC->SetSpecularScale(0.20f);
			PLC->SetLightColor(FLinearColor(0.95f, 0.97f, 1.0f, 1.0f));
			PLC->SetIntensity(StandCanopyCd);
			PLC->MarkRenderStateDirty();
		}
	}
	const int32 EffSurface = GetEffectivePitchSurfaceType();
	const float EffCondNorm = FMath::Clamp(GetEffectivePitchConditionRating() / 200.0f, 0.0f, 1.0f);
	auto PushTurfParams = [&](UMaterialInstanceDynamic* Mid)
	{
		if (!IsValid(Mid))
		{
			return;
		}
		Mid->SetScalarParameterValue(TEXT("WetnessStrength"), EffectiveWetness);
		Mid->SetScalarParameterValue(TEXT("PitchPattern"), static_cast<float>(CachedPitchPattern));
		Mid->SetScalarParameterValue(TEXT("TurfDesaturation"), TurfDesat);
		Mid->SetScalarParameterValue(TEXT("TurfBrightness"), TurfBright);
		Mid->SetScalarParameterValue(TEXT("SnowCoverage"), SnowCoverage);
		Mid->SetScalarParameterValue(TEXT("RainRipples"), RainRipples);
		Mid->SetScalarParameterValue(TEXT("WindStrength"), FMath::Clamp(CachedWindStrength, 0.15f, 1.0f));
		Mid->SetScalarParameterValue(TEXT("PitchSurfaceType"), static_cast<float>(EffSurface));
		Mid->SetScalarParameterValue(TEXT("PitchCondition"), EffCondNorm);
	};
	LastEffectiveWetness = EffectiveWetness;
	PushTurfParams(PitchSurfaceMid);
	PushTurfParams(TurfShellsMid);
	PushTurfParams(TurfClumpMid);
	ApplyPitchSurfaceAndCondition();

	// Dynamic wet kit/skin/boot specular response
	const float KitWetRgh = FMath::Lerp(0.76f, 0.36f, EffectiveWetness);
	const float SkinWetRgh = FMath::Lerp(0.58f, 0.24f, EffectiveWetness);
	const float BootWetRgh = FMath::Lerp(0.36f, 0.12f, EffectiveWetness);
	LastSkinWetRgh = SkinWetRgh;
	for (UMaterialInstanceDynamic* KitMid : KitShirtMats)
	{
		if (IsValid(KitMid))
		{
			KitMid->SetScalarParameterValue(TEXT("Roughness"), KitWetRgh);
			KitMid->SetScalarParameterValue(TEXT("WeatherWetness"), EffectiveWetness);
			KitMid->SetScalarParameterValue(TEXT("PitchSurfaceType"), static_cast<float>(EffSurface));
		}
	}
	for (UMaterialInstanceDynamic* KitMid : KitShortsMats)
	{
		if (IsValid(KitMid))
		{
			KitMid->SetScalarParameterValue(TEXT("Roughness"), KitWetRgh + 0.02f);
			KitMid->SetScalarParameterValue(TEXT("WeatherWetness"), EffectiveWetness);
			KitMid->SetScalarParameterValue(TEXT("PitchSurfaceType"), static_cast<float>(EffSurface));
		}
	}
	for (int32 sIdx = 0; sIdx < EntitySkinMats.Num(); ++sIdx)
	{
		if (UMaterialInstanceDynamic* SkinMid = EntitySkinMats[sIdx])
		{
			const float Swt = (bEnablePlayerSweat && sIdx < static_cast<int32>(UE_ARRAY_COUNT(EntityExertion)))
				? FMath::Clamp(FMath::Max(EntityExertion[sIdx], EffectiveWetness * 0.55f), 0.0f, 1.0f)
				: 0.0f;
			const float EffRgh = FMath::Min(SkinWetRgh, FMath::Lerp(0.60f, 0.34f, Swt));
			SkinMid->SetScalarParameterValue(TEXT("Roughness"), EffRgh);
			SkinMid->SetScalarParameterValue(TEXT("Specular"), FMath::Lerp(0.36f, 0.52f, FMath::Max(EffectiveWetness * 0.5f, Swt)));
			if (EntityPoseComps.IsValidIndex(sIdx) && IsValid(EntityPoseComps[sIdx]))
			{
				EntityPoseComps[sIdx]->SetCustomPrimitiveDataFloat(2, Swt);
			}
		}
	}
	for (int32 rIdx = 0; rIdx < EntityRealFaceComps.Num(); ++rIdx)
	{
		if (USkeletalMeshComponent* RFComp = EntityRealFaceComps[rIdx]; IsValid(RFComp))
		{
			if (UMaterialInstanceDynamic* RFMid = Cast<UMaterialInstanceDynamic>(RFComp->GetMaterial(0)))
			{
				const float Swt = (bEnablePlayerSweat && rIdx < static_cast<int32>(UE_ARRAY_COUNT(EntityExertion)))
					? FMath::Clamp(FMath::Max(EntityExertion[rIdx], EffectiveWetness * 0.55f), 0.0f, 1.0f)
					: 0.0f;
				RFMid->SetScalarParameterValue(TEXT("Roughness"), FMath::Min(SkinWetRgh, FMath::Lerp(0.60f, 0.45f, Swt)));
				RFMid->SetScalarParameterValue(TEXT("Specular"), FMath::Lerp(0.36f, 0.44f, FMath::Max(EffectiveWetness * 0.4f, Swt)));
			}
		}
	}
	// RealFace neck MIDs on the body Neck slot follow the same wetness & sweat, so face and neck keep one sheen.
	for (int32 nIdx = 0; nIdx < EntityNeckMats.Num(); ++nIdx)
	{
		if (UMaterialInstanceDynamic* NeckMid = EntityNeckMats[nIdx])
		{
			const float Swt = (bEnablePlayerSweat && nIdx < static_cast<int32>(UE_ARRAY_COUNT(EntityExertion)))
				? FMath::Clamp(FMath::Max(EntityExertion[nIdx], EffectiveWetness * 0.55f), 0.0f, 1.0f)
				: 0.0f;
			NeckMid->SetScalarParameterValue(TEXT("Roughness"), FMath::Min(SkinWetRgh, FMath::Lerp(0.60f, 0.45f, Swt)));
			NeckMid->SetScalarParameterValue(TEXT("Specular"), FMath::Lerp(0.36f, 0.44f, FMath::Max(EffectiveWetness * 0.4f, Swt)));
		}
	}
	if (IsValid(PlayerBootsMid))
	{
		PlayerBootsMid->SetScalarParameterValue(TEXT("Roughness"), BootWetRgh);
		PlayerBootsMid->SetScalarParameterValue(TEXT("WeatherWetness"), EffectiveWetness);
		PlayerBootsMid->SetScalarParameterValue(TEXT("PitchSurfaceType"), static_cast<float>(EffSurface));
	}
	LastRainIntensity = RainIntensity;
	LastSnowIntensity = SnowIntensity;

	const float ExposureScale = FMath::Pow(2.0f, -AutoExposureBias);
	const bool bShowSnow = (SnowIntensity > 0.01f);
	const bool bShowRain = (RainIntensity > 0.01f) && !bShowSnow;
	const bool bShowPrecip = bShowRain || bShowSnow;
	const bool bShowSpray = bShowRain && (EffectiveWetness >= 0.45f);
	const float PrecipGain = bShowSnow ? 0.82f : ((Mode == 3) ? 0.72f : ((Mode == 2) ? 0.68f : 0.62f));
	const float PrecipOp = bShowSnow ? FMath::Lerp(0.56f, 0.78f, SnowIntensity) : FMath::Lerp(0.24f, 0.34f, RainIntensity);
	const FLinearColor ExposedPrecipTint = PrecipTint * (ExposureScale * PrecipGain);
	if (IsValid(WeatherPrecipMid))
	{
		WeatherPrecipMid->SetVectorParameterValue(TEXT("ParticleColor"), ExposedPrecipTint);
		WeatherPrecipMid->SetScalarParameterValue(TEXT("ParticleOpacity"), PrecipOp);
		WeatherPrecipMid->SetScalarParameterValue(TEXT("Softness"), bShowSnow ? 1.45f : 1.70f);
	}
	if (IsValid(WeatherSprayMid))
	{
		const FLinearColor SprayColor = FLinearColor(0.88f, 0.93f, 1.0f, 1.0f) * (ExposureScale * 0.78f);
		WeatherSprayMid->SetVectorParameterValue(TEXT("ParticleColor"), SprayColor);
		WeatherSprayMid->SetScalarParameterValue(TEXT("ParticleOpacity"), FMath::Lerp(0.30f, 0.46f, EffectiveWetness));
		WeatherSprayMid->SetScalarParameterValue(TEXT("Softness"), 1.45f);
	}
	if (IsValid(WeatherPrecipISM))
	{
		WeatherPrecipISM->SetVisibility(bShowPrecip, false);
	}
	if (IsValid(WeatherSprayISM))
	{
		WeatherSprayISM->SetVisibility(bShowSpray, false);
	}
	FVector CamLoc = LastPrecipCamLoc;
	if (IsValid(BroadcastCamera))
	{
		CamLoc = BroadcastCamera->GetActorLocation();
		LastPrecipCamFwd = BroadcastCamera->GetActorForwardVector().GetSafeNormal();
	}
	UpdateWeatherParticles(0.0f, CamLoc);
	UpdateStadiumLightingCaptures();
}

void AFM27LiveBridgeActor::UpdateStadiumLightingCaptures()
{
	UWorld* World = GetWorld();
	if (!bIsInsideActorTick && World)
	{
		World->SendAllEndOfFrameUpdates();
	}
	if (SkyLightActor)
	{
		if (USkyLightComponent* SLC = SkyLightActor->GetLightComponent())
		{
			SLC->RecaptureSky();
		}
	}
	if (World)
	{
		USkyLightComponent::UpdateSkyCaptureContents(World);
	}
	if (PitchReflectionCaptureActor)
	{
		if (UReflectionCaptureComponent* CapComp = PitchReflectionCaptureActor->GetCaptureComponent())
		{
			CapComp->bRuntimeCapture = true;
			CapComp->RefreshCapture(true, false);
		}
	}
}

int32 AFM27LiveBridgeActor::CalibrateLoadedStadiumMaterials(UStaticMeshComponent* Smc) const
{
	TSet<UMaterialInstanceDynamic*> VisitedMids;
	return CalibrateStadiumMeshMaterials(Smc, &VisitedMids);
}

void AFM27LiveBridgeActor::CycleLightingPreset()
{
	SetLightingPreset((LightingPreset + 1) % 4);
}

void AFM27LiveBridgeActor::SetLightingPreset(int32 PresetIndex)
{
	LightingPreset = FMath::Clamp(PresetIndex, 0, 3);
	ApplyLightingAndWeather(
		CachedTimeOfDay,
		CachedWetness,
		CachedPitchPattern,
		CachedFogDensity,
		CachedWindStrength,
		CachedPrecipType,
		CachedPrecipIntensity);
	RefreshHudStatusString((bHasLastSlot && LastAppliedSlot.IsValid()) ? LastAppliedSlot.Get() : nullptr);
}

void AFM27LiveBridgeActor::CycleWeatherPreset()
{
	SetWeatherPreset((WeatherPreset + 1) % 6);
}

void AFM27LiveBridgeActor::SetWeatherPreset(int32 PresetIndex)
{
	WeatherPreset = FMath::Clamp(PresetIndex, 0, 5);
	ApplyLightingAndWeather(
		CachedTimeOfDay,
		CachedWetness,
		CachedPitchPattern,
		CachedFogDensity,
		CachedWindStrength,
		CachedPrecipType,
		CachedPrecipIntensity);
	RefreshHudStatusString((bHasLastSlot && LastAppliedSlot.IsValid()) ? LastAppliedSlot.Get() : nullptr);
}

FString AFM27LiveBridgeActor::GetWeatherPresetName() const
{
	return FString(WeatherModeLabel(EffectiveWeatherMode));
}

void AFM27LiveBridgeActor::PositionWeatherPrecipAt(const FVector& WorldLocation)
{
	UpdateWeatherParticles(0.0f, WorldLocation);
}

void AFM27LiveBridgeActor::SetWeatherCameraPose(const FVector& WorldLocation, const FRotator& WorldRotation)
{
	const FVector Fwd = WorldRotation.Vector().GetSafeNormal();
	if (!Fwd.IsNearlyZero())
	{
		LastPrecipCamFwd = Fwd;
	}
	UpdateWeatherParticles(0.0f, WorldLocation);
}

void AFM27LiveBridgeActor::UpdateWeatherParticles(float DeltaTime, const FVector& CamLoc)
{
	LastPrecipCamLoc = CamLoc;
	WeatherSimTime += FMath::Clamp(DeltaTime, 0.0f, 0.05f);

	auto Hash01 = [](uint32 Seed) -> float
	{
		uint32 X = Seed * 747796405u + 2891336453u;
		X = ((X >> ((X >> 28u) + 4u)) ^ X) * 277803737u;
		X = (X >> 22u) ^ X;
		return static_cast<float>(X & 0x00FFFFFFu) / 16777215.0f;
	};
	auto WrapCoord = [](double Val, double MinB, double Extent) -> double
	{
		double R = FMath::Fmod(Val - MinB, Extent);
		if (R < 0.0) { R += Extent; }
		return MinB + R;
	};

	const bool bShowSnow = (LastSnowIntensity > 0.01f);
	const bool bShowRain = (LastRainIntensity > 0.01f) && !bShowSnow;
	if (IsValid(WeatherPrecipISM) && PrecipTransforms.Num() > 0 && (bShowRain || bShowSnow))
	{
		const int32 MaxCount = PrecipTransforms.Num();
		const int32 ActiveCount = bShowSnow
			? FMath::RoundToInt(FMath::Lerp(1600.0f, 3200.0f, LastSnowIntensity))
			: FMath::RoundToInt(FMath::Lerp(2400.0f, static_cast<float>(MaxCount), LastRainIntensity));
		const double ForwardDist = FMath::Clamp(CamLoc.Z * 1.15, 550.0, 2400.0);
		const FVector FwdSafe = LastPrecipCamFwd.IsNearlyZero() ? FVector(0.0, 0.93, -0.36) : LastPrecipCamFwd;
		const FVector BoxCenter = CamLoc + FwdSafe * ForwardDist;
		const double HeightBlend = FMath::Clamp((CamLoc.Z - 200.0) / 1800.0, 0.0, 1.0);
		const double HalfXY = FMath::Lerp(1100.0, 2400.0, HeightBlend);
		const double SpanXY = HalfXY * 2.0;
		const double MinX = BoxCenter.X - HalfXY;
		const double MinY = BoxCenter.Y - HalfXY;
		const double MinZ = 15.0;
		const double MaxZ = FMath::Max(750.0, CamLoc.Z + 380.0);
		const double SpanZ = MaxZ - MinZ;
		const double MinCamDistSq = bShowSnow ? (420.0 * 420.0) : (360.0 * 360.0);
		const double WindAngle = 0.25 * FMath::Clamp(CachedWindStrength, 0.0f, 2.0f) + 0.14;
		const FVector WindVec(210.0 * WindAngle, 105.0 * WindAngle, 0.0);

		for (int32 i = 0; i < MaxCount; ++i)
		{
			if (i >= ActiveCount)
			{
				PrecipTransforms[i] = FTransform(FQuat::Identity, FVector::ZeroVector, FVector::ZeroVector);
				continue;
			}
			const float hx = Hash01(static_cast<uint32>(i) * 3u + 1u);
			const float hy = Hash01(static_cast<uint32>(i) * 3u + 2u);
			const float hz = Hash01(static_cast<uint32>(i) * 3u + 3u);
			const float hs = Hash01(static_cast<uint32>(i) * 5u + 7u);

			FVector Vel = FVector::ZeroVector;
			FVector Pos = FVector::ZeroVector;
			FQuat Rot = FQuat::Identity;
			FVector Scale = FVector::ZeroVector;

			if (bShowRain)
			{
				Vel = FVector(WindVec.X * (0.8 + 0.4 * hs), WindVec.Y * (0.8 + 0.4 * hs), -1350.0 - 420.0 * hs);
				Pos.X = WrapCoord(hx * SpanXY + Vel.X * WeatherSimTime, MinX, SpanXY);
				Pos.Y = WrapCoord(hy * SpanXY + Vel.Y * WeatherSimTime, MinY, SpanXY);
				Pos.Z = WrapCoord(hz * SpanZ + Vel.Z * WeatherSimTime, MinZ, SpanZ);
				if (FVector::DistSquared(Pos, CamLoc) < MinCamDistSq)
				{
					PrecipTransforms[i] = FTransform(FQuat::Identity, Pos, FVector::ZeroVector);
					continue;
				}
				const FVector Dir = Vel.GetSafeNormal();
				Rot = FQuat::FindBetweenNormals(FVector::UpVector, Dir);
				const float W = 0.95f + 0.50f * hs;
				const float L = 28.0f + 24.0f * hs;
				Scale = FVector(W, W, L);
			}
			else
			{
				Vel = FVector(WindVec.X * 0.45, WindVec.Y * 0.45, -90.0 - 50.0 * hs);
				const double FlutterX = 28.0 * FMath::Sin(WeatherSimTime * (1.2 + hs) + hx * 6.283);
				const double FlutterY = 28.0 * FMath::Cos(WeatherSimTime * (1.0 + hs) + hy * 6.283);
				Pos.X = WrapCoord(hx * SpanXY + Vel.X * WeatherSimTime + FlutterX, MinX, SpanXY);
				Pos.Y = WrapCoord(hy * SpanXY + Vel.Y * WeatherSimTime + FlutterY, MinY, SpanXY);
				Pos.Z = WrapCoord(hz * SpanZ + Vel.Z * WeatherSimTime, MinZ, SpanZ);
				if (FVector::DistSquared(Pos, CamLoc) < MinCamDistSq)
				{
					PrecipTransforms[i] = FTransform(FQuat::Identity, Pos, FVector::ZeroVector);
					continue;
				}
				Rot = FRotator(hs * 180.0f, hx * 360.0f + WeatherSimTime * 25.0f, hy * 90.0f).Quaternion();
				const float S = 3.2f + 2.6f * hs;
				Scale = FVector(S, S, S * 1.15f);
			}
			PrecipTransforms[i] = FTransform(Rot, Pos, Scale);
		}
		WeatherPrecipISM->BatchUpdateInstancesTransforms(0, PrecipTransforms, true, true, true);
	}

	const bool bShowSpray = bShowRain && (LastEffectiveWetness >= 0.45f);
	if (IsValid(WeatherSprayISM) && SprayTransforms.Num() > 0 && bShowSpray)
	{
		const int32 MaxSpray = SprayTransforms.Num();
		int32 OutIdx = 0;
		auto EmitArc = [&](const FVector& Origin, const FVector& MoveDir, int32 Count, uint32 SeedBase, float BaseSize)
		{
			const FVector BackDir = MoveDir.IsNearlyZero() ? FVector(-1.0, 0.0, 0.0) : (-MoveDir.GetSafeNormal2D());
			const FVector SideDir(-BackDir.Y, BackDir.X, 0.0);
			for (int32 k = 0; k < Count && OutIdx < MaxSpray; ++k)
			{
				const float a = Hash01(SeedBase + static_cast<uint32>(k) * 3u);
				const float b = Hash01(SeedBase + static_cast<uint32>(k) * 3u + 1u);
				const float c = Hash01(SeedBase + static_cast<uint32>(k) * 3u + 2u);
				const double Phase = FMath::Fmod(static_cast<double>(WeatherSimTime * 2.4f + a), 1.0);
				const FVector Pos = Origin
					+ BackDir * (14.0 + 48.0 * Phase)
					+ SideDir * ((b - 0.5) * 26.0 * (0.4 + Phase))
					+ FVector(0.0, 0.0, 5.0 + 34.0 * FMath::Sin(Phase * PI) + 6.0 * c);
				const float Sz = BaseSize * static_cast<float>(0.75 + 0.85 * Phase);
				SprayTransforms[OutIdx++] = FTransform(FRotator(a * 45.0f, b * 360.0f, 0.0f).Quaternion(), Pos, FVector(Sz, Sz, Sz));
			}
		};

		if (IsValid(BallActor) && !BallActor->IsHidden())
		{
			const FVector BallDir = (BallVelCmPerSec.SizeSquared2D() > 400.0) ? BallVelCmPerSec : FVector(1.0, 0.0, 0.0);
			EmitArc(FVector(LatestBallPosCm.X, LatestBallPosCm.Y, 0.0), BallDir, 22, 9001u, 4.4f);
		}
		for (int32 ei = 0; ei < EntityActors.Num() && OutIdx < MaxSpray; ++ei)
		{
			AActor* Act = EntityActors[ei];
			if (!IsValid(Act) || Act->IsHidden()) { continue; }
			const FVector EntPos = Act->GetActorLocation();
			if (FVector::DistSquared(EntPos, CamLoc) > (5800.0 * 5800.0)) { continue; }
			const FVector MoveDir = (EntityVelCmPerSec[ei].SizeSquared2D() > 1600.0)
				? EntityVelCmPerSec[ei]
				: Act->GetActorForwardVector();
			EmitArc(FVector(EntPos.X, EntPos.Y, 0.0), MoveDir, 10, static_cast<uint32>(ei) * 41u + 101u, 5.2f);
		}
		while (OutIdx < MaxSpray)
		{
			SprayTransforms[OutIdx++] = FTransform(FQuat::Identity, FVector::ZeroVector, FVector::ZeroVector);
		}
		WeatherSprayISM->BatchUpdateInstancesTransforms(0, SprayTransforms, true, true, true);
	}
}

void AFM27LiveBridgeActor::ApplyGoalNetAppearance()
{
	const FLinearColor OffWhite(0.93f, 0.93f, 0.92f, 1.0f);
	const FLinearColor HomeCol = (TeamShirtColors[0].A > 0.01f) ? TeamShirtColors[0] : OffWhite;
	const float TintStrength = bUseTeamColoredNets ? 0.72f : 0.0f;
	const float PatternVal = (GoalNetPattern != 0) ? 1.0f : 0.0f;

	for (UMaterialInstanceDynamic* Mid : GoalNetMids)
	{
		if (IsValid(Mid))
		{
			Mid->SetVectorParameterValue(TEXT("NetColor"), OffWhite);
			Mid->SetVectorParameterValue(TEXT("TeamNetColor"), HomeCol);
			Mid->SetScalarParameterValue(TEXT("TeamNetTintStrength"), TintStrength);
			Mid->SetScalarParameterValue(TEXT("NetPattern"), PatternVal);
		}
	}
}

void AFM27LiveBridgeActor::ToggleTeamColoredNets()
{
	SetTeamColoredNets(!bUseTeamColoredNets);
}

void AFM27LiveBridgeActor::SetTeamColoredNets(bool bEnable)
{
	bUseTeamColoredNets = bEnable;
	ApplyGoalNetAppearance();
	RefreshHudStatusString((bHasLastSlot && LastAppliedSlot.IsValid()) ? LastAppliedSlot.Get() : nullptr);
}

void AFM27LiveBridgeActor::SetGoalNetPattern(int32 PatternIndex)
{
	GoalNetPattern = (PatternIndex != 0) ? 1 : 0;
	ApplyGoalNetAppearance();
}

void AFM27LiveBridgeActor::UpdateGoalNetImpactMaterial(
	const FVector& PosCm,
	const FVector& DirCm,
	float PhaseRad,
	float StrengthCm)
{
	const FLinearColor PosCol(
		static_cast<float>(PosCm.X),
		static_cast<float>(PosCm.Y),
		static_cast<float>(PosCm.Z),
		0.0f);
	const FLinearColor DirCol(
		static_cast<float>(DirCm.X),
		static_cast<float>(DirCm.Y),
		static_cast<float>(DirCm.Z),
		PhaseRad);
	for (UMaterialInstanceDynamic* Mid : GoalNetMids)
	{
		if (IsValid(Mid))
		{
			Mid->SetVectorParameterValue(TEXT("NetImpactPos"), PosCol);
			Mid->SetVectorParameterValue(TEXT("NetImpactDir"), DirCol);
			Mid->SetScalarParameterValue(TEXT("NetImpactStrength"), StrengthCm);
			Mid->SetScalarParameterValue(TEXT("NetImpactPhase"), PhaseRad);
		}
	}
}

void AFM27LiveBridgeActor::TriggerGoalNetImpactForTest(const FVector& WorldPosCm, const FVector& PushDir)
{
	NetImpactPosCm = WorldPosCm;
	NetImpactDirCm = PushDir.GetSafeNormal();
	if (NetImpactDirCm.IsNearlyZero())
	{
		NetImpactDirCm = FVector((WorldPosCm.X < 0.0) ? -1.0 : 1.0, 0.0, 0.0);
	}
	NetImpactPower = 34.0f;
	NetImpactTimeSec = FPlatformTime::Seconds();
	UpdateGoalNetImpactMaterial(NetImpactPosCm, NetImpactDirCm, 0.0f, NetImpactPower);
}

bool AFM27LiveBridgeActor::LoadGlbStadiumFromSpec(
	const FString& GlbPath,
	const FVector& OffsetCm,
	const FRotator& RotationDeg,
	float Scale,
	bool bHideDefaultStadium,
	bool bHideDefaultPitch,
	bool bHideDefaultGoals,
	bool bReverseTangents,
	const FVector2D& BroadcastCameraOffsetCm,
	const FVector2D& NativePitchHalfExtentsCm,
	const FString& Label)
{
	UWorld* World = GetWorld();
	if (!World || !FPaths::FileExists(GlbPath))
	{
		return false;
	}

	FglTFRuntimeConfig LoaderConfig;
	LoaderConfig.TransformBaseType = EglTFRuntimeTransformBaseType::Default;
	LoaderConfig.SceneScale = 100.0f * FMath::Max(0.01f, Scale);
	LoaderConfig.bAllowExternalFiles = true;

	UglTFRuntimeAsset* Asset = UglTFRuntimeFunctionLibrary::glTFLoadAssetFromFilename(GlbPath, false, LoaderConfig);
	if (!Asset)
	{
		UE_LOG(LogFM27LiveBridge, Warning, TEXT("glTFRuntime failed loading stadium GLB: %s"), *GlbPath);
		return false;
	}

	FActorSpawnParameters SpawnParams;
	SpawnParams.ObjectFlags |= RF_Transient;
	SpawnParams.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
	AActor* Host = World->SpawnActor<AActor>(AActor::StaticClass(), OffsetCm, RotationDeg, SpawnParams);
	if (!Host)
	{
		return false;
	}
#if WITH_EDITOR
	Host->SetActorLabel(FString::Printf(TEXT("CustomStadium_%s"), *Label));
#endif
	USceneComponent* RootComp = NewObject<USceneComponent>(Host, TEXT("CustomStadiumRoot"));
	Host->SetRootComponent(RootComp);
	RootComp->SetWorldLocationAndRotation(OffsetCm, RotationDeg);
	RootComp->RegisterComponent();

	FglTFRuntimeStaticMeshConfig MeshConfig;
	MeshConfig.bBuildSimpleCollision = false;
	MeshConfig.bBuildComplexCollision = false;
	MeshConfig.bReverseTangents = bReverseTangents;
	MeshConfig.MaterialsConfig.bGeneratesMipMaps = true;
	MeshConfig.MaterialsConfig.SpecularFactor = 0.5f;
	if (StadiumPbrMaskedMaterial)
	{
		MeshConfig.MaterialsConfig.MetallicRoughnessOverrideMap.Add(EglTFRuntimeMaterialType::Opaque, StadiumPbrMaskedMaterial);
		MeshConfig.MaterialsConfig.MetallicRoughnessOverrideMap.Add(EglTFRuntimeMaterialType::Masked, StadiumPbrMaskedMaterial);
	}
	if (StadiumPbrTwoSidedMaskedMaterial)
	{
		MeshConfig.MaterialsConfig.MetallicRoughnessOverrideMap.Add(EglTFRuntimeMaterialType::TwoSided, StadiumPbrTwoSidedMaskedMaterial);
		MeshConfig.MaterialsConfig.MetallicRoughnessOverrideMap.Add(EglTFRuntimeMaterialType::TwoSidedMasked, StadiumPbrTwoSidedMaskedMaterial);
	}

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
	TSet<UMaterialInstanceDynamic*> CalibratedMids;
	for (const FglTFRuntimeScene& Sc : Scenes)
	{
		for (int32 RootIdx : Sc.RootNodesIndices)
		{
			SpawnGltfNodesRecursive(Host, RootComp, Asset, RootIdx, MeshConfig, Visited, LoadedMeshes, &CalibratedMids);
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

	DestroyCustomStadium();
	CustomStadiumActor = Host;
	const int32 CalibratedMats = CalibratedMids.Num();
	LastCalibratedStadiumMaterialCount = CalibratedMats;
	SetActorTreeHidden(DefaultStadiumRoot, bHideDefaultStadium);
	bHideDefaultPitchActive = bHideDefaultPitch;
	if (bHideDefaultStadium && !bHideDefaultPitch)
	{
		SetActorTreeHidden(PitchSurfaceActor, false);
		SetNativePitchDepthBias(true, NativePitchHalfExtentsCm);
	}
	else
	{
		SetNativePitchDepthBias(false);
		SetActorTreeHidden(PitchSurfaceActor, bHideDefaultPitch);
	}
	ApplyPitchSurfaceAndCondition();
	SetActorTreeHidden(GoalsRoot, bHideDefaultGoals);
	ActiveStadiumLabel = Label;
	SetStadiumBroadcastCameraOffset(BroadcastCameraOffsetCm);
	if (bEnable3DCrowds)
	{
		RebuildStadiumCrowds(CustomStadiumActor);
	}
	else
	{
		ClearStadiumCrowds();
	}
	SyncStadiumAdboardsAndScreens(CustomStadiumActor);
	RefreshCurrentCamera();
	UpdateStadiumLightingCaptures();
	UE_LOG(LogFM27LiveBridge, Log, TEXT("Loaded drop-in stadium GLB '%s' (%s), reverse tangents: %s, calibrated mats: %d, crowds: %d"),
		*Label, *GlbPath, bReverseTangents ? TEXT("yes") : TEXT("no"), CalibratedMats, SpawnedCrowdTotalCount);
	return true;
}

void AFM27LiveBridgeActor::RestoreDefaultStadium()
{
	DestroyCustomStadium();
	LastCalibratedStadiumMaterialCount = 0;
	bHideDefaultPitchActive = false;
	RoofCutawayYCm = -3350.0f;
	RoofCutawayMinZCm = 1150.0f;
	RoofHighCutawayYCm = -950.0f;
	RoofHighCutawayMinZCm = 4350.0f;
	UpdateStadiumRoofCutawayMpc(false);
	SetNativePitchDepthBias(false);
	SetActorTreeHidden(DefaultStadiumRoot, false);
	SetActorTreeHidden(PitchSurfaceActor, false);
	ApplyPitchSurfaceAndCondition();
	SetActorTreeHidden(GoalsRoot, false);
	ActiveStadiumLabel = TEXT("Default");
	SetStadiumBroadcastCameraOffset(FVector2D::ZeroVector);
	if (bEnable3DCrowds && IsValid(DefaultStadiumRoot))
	{
		RebuildStadiumCrowds(DefaultStadiumRoot);
	}
	else
	{
		ClearStadiumCrowds();
	}
	SyncStadiumAdboardsAndScreens(DefaultStadiumRoot);
	UpdateStadiumLightingCaptures();
	RefreshHudStatusString((bHasLastSlot && LastAppliedSlot.IsValid()) ? LastAppliedSlot.Get() : nullptr);
}

bool AFM27LiveBridgeActor::LoadCustomStadiumForTest(const FString& ConfigOrGlbDir)
{
	const FString Dir = FPaths::ConvertRelativePathToFull(ConfigOrGlbDir);
	const FString SpecJsonPath = FPaths::Combine(Dir, TEXT("stadium.json"));
	FString GlbFile = TEXT("stadium.glb");
	FVector OffsetCm = FVector::ZeroVector;
	FRotator RotDeg = FRotator::ZeroRotator;
	float Scale = 1.0f;
	bool bHideDefaultStadium = true;
	bool bHideDefaultPitch = false;
	bool bHideDefaultGoals = false;
	bool bReverseTangents = false;
	FVector2D BroadcastCameraOffsetCm = FVector2D::ZeroVector;
	FVector2D NativePitchHalfExtentsCm = FVector2D::ZeroVector;

	FString JsonStr;
	if (FPaths::FileExists(SpecJsonPath) && FFileHelper::LoadFileToString(JsonStr, *SpecJsonPath))
	{
		TSharedPtr<FJsonObject> Obj;
		const TSharedRef<TJsonReader<>> JsonReader = TJsonReaderFactory<>::Create(JsonStr);
		if (FJsonSerializer::Deserialize(JsonReader, Obj) && Obj.IsValid())
		{
			Obj->TryGetStringField(TEXT("file"), GlbFile);
			const TArray<TSharedPtr<FJsonValue>>* OffArr = nullptr;
			if (Obj->TryGetArrayField(TEXT("offset_cm"), OffArr) && OffArr && OffArr->Num() >= 3)
			{
				OffsetCm = FVector((*OffArr)[0]->AsNumber(), (*OffArr)[1]->AsNumber(), (*OffArr)[2]->AsNumber());
			}
			const TArray<TSharedPtr<FJsonValue>>* RotArr = nullptr;
			if (Obj->TryGetArrayField(TEXT("rotation_deg"), RotArr) && RotArr && RotArr->Num() >= 3)
			{
				RotDeg = FRotator((*RotArr)[1]->AsNumber(), (*RotArr)[2]->AsNumber(), (*RotArr)[0]->AsNumber());
			}
			double ScaleVal = 1.0;
			if (Obj->TryGetNumberField(TEXT("scale"), ScaleVal))
			{
				Scale = static_cast<float>(ScaleVal);
			}
			Obj->TryGetBoolField(TEXT("hide_default_stadium"), bHideDefaultStadium);
			Obj->TryGetBoolField(TEXT("hide_default_pitch"), bHideDefaultPitch);
			Obj->TryGetBoolField(TEXT("hide_default_goals"), bHideDefaultGoals);
			Obj->TryGetBoolField(TEXT("reverse_tangents"), bReverseTangents);
			double DistanceCm = 0.0;
			if (Obj->TryGetNumberField(TEXT("broadcast_distance_offset_cm"), DistanceCm) && FMath::IsFinite(DistanceCm))
			{
				BroadcastCameraOffsetCm.X = FMath::Clamp<double>(DistanceCm, MinBroadcastDistanceOffsetCm, MaxBroadcastDistanceOffsetCm);
			}
			double HeightCm = 0.0;
			if (Obj->TryGetNumberField(TEXT("broadcast_height_offset_cm"), HeightCm) && FMath::IsFinite(HeightCm))
			{
				BroadcastCameraOffsetCm.Y = FMath::Clamp<double>(HeightCm, MinBroadcastHeightOffsetCm, MaxBroadcastHeightOffsetCm);
			}
			const TArray<TSharedPtr<FJsonValue>>* HalfExtents = nullptr;
			if (Obj->TryGetArrayField(TEXT("native_pitch_half_extents_cm"), HalfExtents) && HalfExtents && HalfExtents->Num() == 2
				&& (*HalfExtents)[0]->Type == EJson::Number && (*HalfExtents)[1]->Type == EJson::Number)
			{
				const double X = (*HalfExtents)[0]->AsNumber();
				const double Y = (*HalfExtents)[1]->AsNumber();
				if (FMath::IsFinite(X) && FMath::IsFinite(Y) && X >= MinNativePitchHalfXcm && Y >= MinNativePitchHalfYcm)
				{
					NativePitchHalfExtentsCm = FVector2D(X, Y);
				}
			}
			// Phase 3C-ready optional deterministic roof cutaway overrides from stadium.json
			RoofCutawayYCm = -3350.0f;
			RoofCutawayMinZCm = 1150.0f;
			RoofHighCutawayYCm = -950.0f;
			RoofHighCutawayMinZCm = 4350.0f;
			double CutY = 0.0;
			if (Obj->TryGetNumberField(TEXT("roof_cutaway_y_cm"), CutY) && FMath::IsFinite(CutY))
			{
				RoofCutawayYCm = FMath::Clamp(static_cast<float>(CutY), -6000.0f, -1200.0f);
			}
			double CutMinZ = 0.0;
			if (Obj->TryGetNumberField(TEXT("roof_cutaway_min_z_cm"), CutMinZ) && FMath::IsFinite(CutMinZ))
			{
				RoofCutawayMinZCm = FMath::Clamp(static_cast<float>(CutMinZ), 450.0f, 4500.0f);
			}
		}
	}

	const FString GlbPath = FPaths::IsRelative(GlbFile) ? FPaths::Combine(Dir, GlbFile) : GlbFile;
	const FString Label = FPaths::GetCleanFilename(Dir);
	const bool bLoaded = LoadGlbStadiumFromSpec(
		GlbPath, OffsetCm, RotDeg, Scale, bHideDefaultStadium, bHideDefaultPitch, bHideDefaultGoals,
		bReverseTangents, BroadcastCameraOffsetCm, NativePitchHalfExtentsCm, Label);
	RefreshHudStatusString((bHasLastSlot && LastAppliedSlot.IsValid()) ? LastAppliedSlot.Get() : nullptr);
	return bLoaded;
}

void AFM27LiveBridgeActor::ResolveAndLoadStadiumForTeam(int32 HomeTeamId, int32 StadiumId)
{
	const FString BaseDir = ResolveEffectiveStadiumsDir();
	if (!FPaths::DirectoryExists(BaseDir))
	{
		RestoreDefaultStadium();
		return;
	}

	// 1. Optional stadiums/config.json keyed by StadiumId, HomeTeamId, or "default".
	const FString ConfigPath = FPaths::Combine(BaseDir, TEXT("config.json"));
	FString ConfigStr;
	if (FPaths::FileExists(ConfigPath) && FFileHelper::LoadFileToString(ConfigStr, *ConfigPath))
	{
		TSharedPtr<FJsonObject> CfgObj;
		const TSharedRef<TJsonReader<>> JsonReader = TJsonReaderFactory<>::Create(ConfigStr);
		if (FJsonSerializer::Deserialize(JsonReader, CfgObj) && CfgObj.IsValid())
		{
			FString Entry;
			const FString StadiumKey = FString::FromInt(StadiumId);
			const FString TeamKey = FString::FromInt(HomeTeamId);
			if ((StadiumId > 0 && CfgObj->TryGetStringField(StadiumKey, Entry)) ||
				(HomeTeamId > 0 && CfgObj->TryGetStringField(TeamKey, Entry)) ||
				CfgObj->TryGetStringField(TEXT("default"), Entry))
			{
				const FString TargetPath = FPaths::IsRelative(Entry) ? FPaths::Combine(BaseDir, Entry) : Entry;
				if (FPaths::DirectoryExists(TargetPath) && LoadCustomStadiumForTest(TargetPath))
				{
					return;
				}
				if (FPaths::FileExists(TargetPath) && LoadGlbStadiumFromSpec(
					TargetPath, FVector::ZeroVector, FRotator::ZeroRotator, 1.0f, true, false, false,
					false, FVector2D::ZeroVector, FVector2D::ZeroVector, FPaths::GetBaseFilename(TargetPath)))
				{
					return;
				}
			}
		}
	}

	// 2. stadiums/<StadiumId>/stadium.glb (preferred; matches FM Stadium UniqueId)
	if (StadiumId > 0)
	{
		const FString StadiumDir = FPaths::Combine(BaseDir, FString::FromInt(StadiumId));
		if (FPaths::FileExists(FPaths::Combine(StadiumDir, TEXT("stadium.glb"))) && LoadCustomStadiumForTest(StadiumDir))
		{
			return;
		}
	}

	// 3. stadiums/<HomeTeamId>/stadium.glb (fallback when StadiumId == 0 or matches Club ID)
	if (HomeTeamId > 0 && HomeTeamId != StadiumId)
	{
		const FString TeamDir = FPaths::Combine(BaseDir, FString::FromInt(HomeTeamId));
		if (FPaths::FileExists(FPaths::Combine(TeamDir, TEXT("stadium.glb"))) && LoadCustomStadiumForTest(TeamDir))
		{
			return;
		}
	}

	// 4. stadiums/default/stadium.glb
	const FString DefaultDir = FPaths::Combine(BaseDir, TEXT("default"));
	if (FPaths::FileExists(FPaths::Combine(DefaultDir, TEXT("stadium.glb"))) && LoadCustomStadiumForTest(DefaultDir))
	{
		return;
	}

	RestoreDefaultStadium();
}

bool AFM27LiveBridgeActor::ReloadDropInStadium()
{
	const int32 TeamId = Reader.HasValidMeta() ? Reader.GetCachedMeta().HomeTeamId : 0;
	const int32 StadiumId = Reader.HasValidMeta() ? Reader.GetCachedMeta().StadiumId : 0;

	// First press when nothing custom is loaded tries exact match for the current match/clip.
	if (CustomStadiumActor == nullptr && ManualStadiumCycleIndex < 0)
	{
		LastLoadedHomeTeamId = MIN_int32;
		LastLoadedStadiumId = MIN_int32;
		ResolveAndLoadStadiumForTeam(TeamId, StadiumId);
		LastLoadedHomeTeamId = TeamId;
		LastLoadedStadiumId = StadiumId;
		if (CustomStadiumActor != nullptr)
		{
			RefreshHudStatusString((bHasLastSlot && LastAppliedSlot.IsValid()) ? LastAppliedSlot.Get() : nullptr);
			return true;
		}
	}

	const FString BaseDir = ResolveEffectiveStadiumsDir();
	TArray<FString> Candidates;
	if (FPaths::DirectoryExists(BaseDir))
	{
		TArray<FString> SubDirs;
		IFileManager::Get().FindFiles(SubDirs, *FPaths::Combine(BaseDir, TEXT("*")), false, true);
		SubDirs.Sort();
		for (const FString& DirName : SubDirs)
		{
			if (DirName == TEXT("_test_sample"))
			{
				continue;
			}
			const FString FullDir = FPaths::Combine(BaseDir, DirName);
			if (FPaths::FileExists(FPaths::Combine(FullDir, TEXT("stadium.glb"))))
			{
				if (DirName == TEXT("5114336"))
				{
					Candidates.Insert(FullDir, 0);
				}
				else
				{
					Candidates.Add(FullDir);
				}
			}
		}
	}

	if (Candidates.Num() == 0)
	{
		RestoreDefaultStadium();
		ManualStadiumCycleIndex = -1;
		return false;
	}

	ManualStadiumCycleIndex = (ManualStadiumCycleIndex + 1) % (Candidates.Num() + 1);
	if (ManualStadiumCycleIndex == Candidates.Num())
	{
		RestoreDefaultStadium();
		ManualStadiumCycleIndex = -1;
		return false;
	}

	LastLoadedHomeTeamId = TeamId;
	LastLoadedStadiumId = StadiumId;
	const bool bLoaded = LoadCustomStadiumForTest(Candidates[ManualStadiumCycleIndex]);
	RefreshHudStatusString((bHasLastSlot && LastAppliedSlot.IsValid()) ? LastAppliedSlot.Get() : nullptr);
	return bLoaded;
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
				if (EntityNumberComps.IsValidIndex(i) && EntityNumberComps[i])
				{
					EntityNumberComps[i]->SetRelativeTransform(bWantFemale ? FemaleBackNumTransform : MaleBackNumTransform);
				}
				EntityPoseStates[i].Reset();
			}
		}

		int32 KitIdx = 4; // Official fallback
		EntityIsGoalkeeper[i] = false;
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
		}
		ApplyEntityHeadAndHair(static_cast<int32>(i), Desc, Meta.EntityAppearances[i], bWantFemale);

		if (EntityNumberComps.IsValidIndex(i) && EntityNumberComps[i])
		{
			const bool bShowNum = (Desc.Kind == EFM27EntityKindCode::Player) && (Desc.ShirtNumber > 0) && (Desc.ShirtNumber < 100) && (KitIdx < 4);
			EntityNumberComps[i]->SetVisibility(bShowNum, false);
			if (bShowNum && EntityNumberMats.IsValidIndex(i) && EntityNumberMats[i])
			{
				const int32 Tens = Desc.ShirtNumber / 10;
				const int32 Ones = Desc.ShirtNumber % 10;
				EntityNumberMats[i]->SetScalarParameterValue(TEXT("TensDigit"), static_cast<float>(Tens));
				EntityNumberMats[i]->SetScalarParameterValue(TEXT("OnesDigit"), static_cast<float>(Ones));
				EntityNumberMats[i]->SetScalarParameterValue(TEXT("IsTwoDigit"), (Desc.ShirtNumber >= 10) ? 1.0f : 0.0f);
				EntityNumberMats[i]->SetVectorParameterValue(TEXT("NumberColor"), TeamNumberColors[KitIdx]);
			}
		}
	}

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
		if (GShaderCompilingManager)
		{
			GShaderCompilingManager->FinishAllCompilation();
		}
		World->SendAllEndOfFrameUpdates();
		FlushRenderingCommands();
	}
#endif
}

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

void AFM27LiveBridgeActor::UpdateBroadcastCamera(const FFM27FrameSlot& Slot, const FVector& BallPosCm, float DeltaTime)
{
	if (!BroadcastCamera)
	{
		return;
	}

	UCineCameraComponent* CamComp = BroadcastCamera->GetCineCameraComponent();
	if (CamComp)
	{
		CamComp->bConstrainAspectRatio = false;
	}

	if (CameraMode == 2)
	{
		BroadcastCamera->SetActorLocationAndRotation(FreeCamLoc, FreeCamRot, false);
		if (CamComp)
		{
			CamComp->SetCurrentFocalLength(FMath::Clamp(FreeCamFocalMm, 12.0f, 150.0f));
		}
		LastPrecipCamLoc = FreeCamLoc;
		LastPrecipCamFwd = FreeCamRot.Vector().GetSafeNormal();
		RestoreHiddenNearSideStadiumComps();
		UpdateStadiumRoofCutawayMpc(false);
		return;
	}

	if (CameraMode == 1 && (Slot.FrameFlags & EFM27FrameFlags::CameraValid) != 0u)
	{
		const FVector CamLoc = FFM27Retargeter::UnityPosToUE5Cm(Slot.Camera.Pos);
		const FQuat CamQuat = FFM27Retargeter::UnityQuatToUE5(Slot.Camera.Rot);
		BroadcastCamera->SetActorLocationAndRotation(CamLoc, CamQuat, false);
		if (CamComp)
		{
			const float ClampedFovDeg = FMath::Clamp(Slot.Camera.VertFovDeg, 10.0f, 100.0f);
			const float HalfRad = FMath::DegreesToRadians(ClampedFovDeg * 0.5f);
			const float SensorH = FMath::Max(1.0f, CamComp->Filmback.SensorHeight);
			const float FocalMm = SensorH / (2.0f * FMath::Tan(HalfRad));
			CamComp->SetCurrentFocalLength(FMath::Clamp(FocalMm, 8.0f, 300.0f));
		}
		LastPrecipCamLoc = CamLoc;
		LastPrecipCamFwd = CamQuat.GetAxisX().GetSafeNormal();
		RestoreHiddenNearSideStadiumComps();
		UpdateStadiumRoofCutawayMpc(false);
		return;
	}

	// Mode 0: Broadcast TV Camera (TV Gantry default or legacy wide view)
	// Also used as fallback when CameraMode == 1 has no valid FM27 live camera frame.
	if (bPrevUseTvGantryCamera != bUseTvGantryCamera)
	{
		bPrevUseTvGantryCamera = bUseTvGantryCamera;
		BroadcastFocalMm = bUseTvGantryCamera ? 50.0f : 35.0f;
	}
	const FVector TargetGoal(BallPosCm.X, BallPosCm.Y, 100.0);
	if (!bHasSmoothTarget || FVector::Dist(TargetGoal, SmoothTargetCm) > 800.0)
	{
		SmoothTargetCm = TargetGoal;
		bHasSmoothTarget = true;
	}
	else
	{
		const double SafeDt = FMath::Clamp(static_cast<double>(DeltaTime), 0.001, 0.1);
		const double Alpha = 1.0 - FMath::Exp(-2.2 * SafeDt);
		SmoothTargetCm = SmoothTargetCm + Alpha * (TargetGoal - SmoothTargetCm);
	}

	const FVector2D StadiumOffset = (!bUseTvGantryCamera) ? StadiumBroadcastCameraOffsetCm : FVector2D::ZeroVector;
	const double BaseDistY = bUseTvGantryCamera ? -5850.0 : -5400.0;
	const double BaseHeightZ = bUseTvGantryCamera ? 2250.0 : 2450.0;
	const double DistanceOffsetCm = FMath::Clamp<double>(StadiumOffset.X + BroadcastDistOffsetCm,
		MinBroadcastDistanceOffsetCm, MaxBroadcastDistanceOffsetCm);
	const double YFollow = bUseTvGantryCamera
		? FMath::Clamp(SmoothTargetCm.Y * 0.15, -350.0, 500.0)
		: FMath::Clamp(SmoothTargetCm.Y * 0.25, -700.0, 700.0);
	const FVector CamPos(
		FMath::Clamp(SmoothTargetCm.X * 0.78, -3600.0, 3600.0),
		BaseDistY + YFollow - DistanceOffsetCm,
		FMath::Clamp(BaseHeightZ + StadiumOffset.Y + BroadcastHeightOffsetCm, 600.0, 5200.0));
	const FVector LookPt(
		FMath::Clamp(SmoothTargetCm.X * 0.92, -4600.0, 4600.0),
		bUseTvGantryCamera
			? FMath::Clamp(SmoothTargetCm.Y * 0.72 + 450.0, -2000.0, 2800.0)
			: FMath::Clamp(SmoothTargetCm.Y * 0.75, -2600.0, 2600.0),
		bUseTvGantryCamera ? 140.0 : 100.0);

	const FRotator CamRot = (LookPt - CamPos).Rotation();
	BroadcastCamera->SetActorLocationAndRotation(CamPos, CamRot, false);
	if (CamComp && FMath::Abs(CamComp->CurrentFocalLength - BroadcastFocalMm) > 0.05f)
	{
		CamComp->SetCurrentFocalLength(BroadcastFocalMm);
	}
	LastPrecipCamLoc = CamPos;
	LastPrecipCamFwd = CamRot.Vector().GetSafeNormal();
	UpdateNearSideStadiumObstruction(CamPos, CamRot, LookPt, BroadcastFocalMm, bUseTvGantryCamera);
}

void AFM27LiveBridgeActor::SetStadiumBroadcastCameraOffset(const FVector2D& OffsetCm)
{
	if (StadiumBroadcastCameraOffsetCm == OffsetCm)
	{
		return;
	}
	StadiumBroadcastCameraOffsetCm = OffsetCm;
	if (CameraMode == 0)
	{
		RefreshCurrentCamera();
	}
}

void AFM27LiveBridgeActor::RefreshCurrentCamera()
{
	if (bHasLastSlot && LastAppliedSlot.IsValid())
	{
		UpdateBroadcastCamera(*LastAppliedSlot, LatestBallPosCm, 0.016667f);
	}
	else if (BroadcastCamera)
	{
		FFM27FrameSlot Dummy{};
		UpdateBroadcastCamera(Dummy, LatestBallPosCm, 0.016667f);
	}
}

void AFM27LiveBridgeActor::AdjustBroadcastCamera(float DeltaFocalMm, float DeltaHeightCm, float DeltaDistCm)
{
	BroadcastFocalMm = FMath::Clamp(BroadcastFocalMm + DeltaFocalMm, 16.0f, 110.0f);
	const FVector2D StadiumOffset = (CameraMode == 0 && !bUseTvGantryCamera) ? StadiumBroadcastCameraOffsetCm : FVector2D::ZeroVector;
	BroadcastHeightOffsetCm = AdjustBroadcastOffset(BroadcastHeightOffsetCm, DeltaHeightCm, StadiumOffset.Y,
		MinBroadcastHeightOffsetCm, MaxBroadcastHeightOffsetCm);
	BroadcastDistOffsetCm = AdjustBroadcastOffset(BroadcastDistOffsetCm, DeltaDistCm, StadiumOffset.X,
		MinBroadcastDistanceOffsetCm, MaxBroadcastDistanceOffsetCm);
	RefreshCurrentCamera();
}

void AFM27LiveBridgeActor::ResetBroadcastCamera()
{
	bPrevUseTvGantryCamera = bUseTvGantryCamera;
	BroadcastFocalMm = bUseTvGantryCamera ? 50.0f : 35.0f;
	BroadcastHeightOffsetCm = 0.0f;
	BroadcastDistOffsetCm = 0.0f;
	RefreshCurrentCamera();
}

void AFM27LiveBridgeActor::SetUseTvGantryCamera(bool bEnable)
{
	if (bUseTvGantryCamera == bEnable)
	{
		return;
	}
	bUseTvGantryCamera = bEnable;
	ResetBroadcastCamera();
}

void AFM27LiveBridgeActor::ApplyFreeCameraInput(
	float ForwardAxis,
	float RightAxis,
	float UpAxis,
	float YawDeltaDeg,
	float PitchDeltaDeg,
	float ZoomDeltaMm,
	bool bFastBoost,
	float DeltaTime)
{
	if (CameraMode != 2)
	{
		return;
	}
	FreeCamRot.Yaw = FRotator::NormalizeAxis(FreeCamRot.Yaw + YawDeltaDeg);
	FreeCamRot.Pitch = FMath::Clamp(FreeCamRot.Pitch + PitchDeltaDeg, -85.0, 85.0);
	FreeCamRot.Roll = 0.0;
	FreeCamFocalMm = FMath::Clamp(FreeCamFocalMm + ZoomDeltaMm, 12.0f, 150.0f);

	const float SpeedCmPerSec = bFastBoost ? 3800.0f : 1600.0f;
	const FRotationMatrix RotMat(FreeCamRot);
	const FVector FwdDir = RotMat.GetScaledAxis(EAxis::X);
	const FVector RightDir = RotMat.GetScaledAxis(EAxis::Y);
	const FVector MoveDelta = (FwdDir * ForwardAxis + RightDir * RightAxis + FVector::UpVector * UpAxis) * (SpeedCmPerSec * FMath::Clamp(DeltaTime, 0.001f, 0.1f));
	FreeCamLoc += MoveDelta;
	FreeCamLoc.Z = FMath::Clamp(FreeCamLoc.Z, 40.0, 12000.0);

	if (IsValid(BroadcastCamera))
	{
		BroadcastCamera->SetActorLocationAndRotation(FreeCamLoc, FreeCamRot, false);
		LastPrecipCamFwd = FreeCamRot.Vector().GetSafeNormal();
		UpdateWeatherParticles(DeltaTime, FreeCamLoc);
		if (UCineCameraComponent* CamComp = BroadcastCamera->GetCineCameraComponent())
		{
			CamComp->bConstrainAspectRatio = false;
			CamComp->SetCurrentFocalLength(FreeCamFocalMm);
		}
	}
	UpdateTurfClumpGrid(GetTurfClumpFocusPos(), false);
}

void AFM27LiveBridgeActor::ApplyFrame(const FFM27FrameSlot& Slot, const FFM27MatchMetaBlock& Meta, float DeltaTime)
{
	if (Meta.MatchGeneration > 0u && Meta.MatchGeneration != LastWearMatchGeneration)
	{
		if (LastWearMatchGeneration > 0u)
		{
			ResetMatchWear();
			ClearTurfDebris();
		}
		LastWearMatchGeneration = Meta.MatchGeneration;
		ReseedEffectRngs(static_cast<int32>(Meta.MatchGeneration));
	}
	const int32 EffectiveSurface = GetEffectivePitchSurfaceType();
	const float SurfaceWearFactor = GetSurfaceWearDurabilityFactor(EffectiveSurface);
	const float NewClockMinutes = static_cast<float>(Slot.ClockMinutes) + static_cast<float>(Slot.ClockSeconds) / 60.0f;
	if (FMath::Abs(NewClockMinutes - LastMatchClockMinutes) >= 0.25f)
	{
		LastMatchClockMinutes = NewClockMinutes;
		if (PitchConditionOverride < 0.0f)
		{
			const float EffCondNorm = FMath::Clamp(GetEffectivePitchConditionRating() / 200.0f, 0.0f, 1.0f);
			if (IsValid(PitchSurfaceMid)) { PitchSurfaceMid->SetScalarParameterValue(TEXT("PitchCondition"), EffCondNorm); }
			if (IsValid(TurfShellsMid)) { TurfShellsMid->SetScalarParameterValue(TEXT("PitchCondition"), EffCondNorm); }
			if (IsValid(TurfClumpMid)) { TurfClumpMid->SetScalarParameterValue(TEXT("PitchCondition"), EffCondNorm); }
		}
	}
	const double FrameNowSec = FPlatformTime::Seconds();
	const bool bDuplicateFrameSeq = bHasLastAppliedFrameSeq && (Slot.FrameSeq == LastAppliedFrameSeq);
	const bool bCurrentIsReplay = (Slot.FrameFlags & EFM27FrameFlags::IsReplay) != 0u;
	const float MatchDt = bHasLastFrameMatchTime ? (Slot.MatchTime - LastFrameMatchTime) : 0.0f;
	const bool bGlobalTimeCut = !bDuplicateFrameSeq && bHasLastFrameMatchTime && (
		(MatchDt < -0.05f)
		|| (MatchDt > 0.60f)
		|| (bCurrentIsReplay != bLastFrameIsReplay));
	const float PoseDt = (!bGlobalTimeCut && !bDuplicateFrameSeq && bHasLastFrameMatchTime && MatchDt > 0.002f && MatchDt < 0.25f)
		? MatchDt
		: FMath::Clamp(DeltaTime, 0.004f, 0.25f);
	if (bGlobalTimeCut)
	{
		bHasPrevBallPos = false;
	}
	if (!bDuplicateFrameSeq)
	{
		LastFrameMatchTime = Slot.MatchTime;
		bLastFrameIsReplay = bCurrentIsReplay;
		bHasLastFrameMatchTime = true;
		LastAppliedFrameSeq = Slot.FrameSeq;
		bHasLastAppliedFrameSeq = true;

		// Render-rate interpolation timing: data-frame interval from the writer timestamps (fallback: EMA of arrival deltas)
		static constexpr double InterpMinIntervalSec = 1.0 / 120.0;
		static constexpr double InterpMaxIntervalSec = 0.25;
		if (bHasInterpArrival)
		{
			const double ArrivalDelta = FMath::Clamp(FrameNowSec - InterpLastFrameStartSec, InterpMinIntervalSec, InterpMaxIntervalSec);
			InterpArrivalEmaSec = FMath::Lerp(InterpArrivalEmaSec, ArrivalDelta, 0.2);
		}
		double NewIntervalSec = InterpArrivalEmaSec;
		if (bHasInterpPrevTimestamp)
		{
			const double TimestampDeltaSec = static_cast<double>(Slot.TimestampUs - InterpPrevTimestampUs) * 1.0e-6;
			if (TimestampDeltaSec > 0.0)
			{
				NewIntervalSec = TimestampDeltaSec;
			}
		}
		InterpFrameIntervalSec = FMath::Clamp(NewIntervalSec, InterpMinIntervalSec, InterpMaxIntervalSec);
		InterpPrevTimestampUs = Slot.TimestampUs;
		bHasInterpPrevTimestamp = true;
		InterpLastFrameStartSec = FrameNowSec;
		// InterpCurrFrameArrivalSec / bHasInterpArrival are stamped at the end of ApplyFrame, after the per-entity work
	}

	int32 WearDirtyMinY = LiveWearHeight;
	int32 WearDirtyMaxY = -1;

	if ((Slot.FrameFlags & EFM27FrameFlags::BallValid) != 0u)
	{
		LatestBallPosCm = FFM27Retargeter::UnityPosToUE5Cm(Slot.Ball.Pos);
		LatestBallPosCm.Z = FMath::Max(11.0, LatestBallPosCm.Z + static_cast<double>(BallZOffsetCm));
		if (bHasPrevBallPos)
		{
			const bool bInsideGoalFrame = FMath::Abs(LatestBallPosCm.X) >= 5235.0
				&& FMath::Abs(LatestBallPosCm.X) <= 5490.0
				&& FMath::Abs(LatestBallPosCm.Y) <= 385.0
				&& LatestBallPosCm.Z <= 255.0;
			const FVector DeltaBall = LatestBallPosCm - PrevBallPosCm;
			const double SafeBallDt = FMath::Max(static_cast<double>(DeltaTime), 0.004);
			BallVelCmPerSec = DeltaBall / SafeBallDt;
			if (bInsideGoalFrame && (DeltaBall.SizeSquared() > 25.0 && (FrameNowSec - NetImpactTimeSec) > 0.25))
			{
				FVector PushDir = DeltaBall.GetSafeNormal();
				if (PushDir.IsNearlyZero())
				{
					PushDir = FVector((LatestBallPosCm.X < 0.0) ? -1.0 : 1.0, 0.0, 0.0);
				}
				bool bNetAlreadyPending = false;
				for (const FFM27DeferredBallEvent& Pending : DeferredBallEvents)
				{
					bNetAlreadyPending = bNetAlreadyPending || (Pending.ContactId == 0);
				}
				if (ShouldDeferBallEvents())
				{
					if (!bNetAlreadyPending)
					{
						FFM27DeferredBallEvent& Ev = DeferredBallEvents.AddDefaulted_GetRef();
						Ev.FireAtSec = FrameNowSec + InterpFrameIntervalSec;
						Ev.ContactId = 0;
						Ev.PosCm = LatestBallPosCm;
						Ev.Vec = PushDir;
					}
				}
				else
				{
					TriggerGoalNetImpactForTest(LatestBallPosCm, PushDir);
				}
			}
			// Reactive ball-ground bounce impact burst (splash/clods/rubber crumb/dust depending on surface & rain)
			if (bEnableTurfDebris
				&& LastBallVelZ < -180.0
				&& LatestBallPosCm.Z < 22.0
				&& BallVelCmPerSec.Z > -40.0
				&& (FrameNowSec - LastBallImpactDebrisSec) > 0.30)
			{
				LastBallImpactDebrisSec = FrameNowSec;
				const FVector ImpactPos(LatestBallPosCm.X, LatestBallPosCm.Y, 2.0);
				const FVector HorizDir(BallVelCmPerSec.X, BallVelCmPerSec.Y, 0.0);
				const float ImpactPower = FMath::Clamp(static_cast<float>(-LastBallVelZ) / 600.0f, 0.55f, 1.35f);
				const int32 BallBurstCount = FMath::Clamp(FMath::RoundToInt(10.0f * ImpactPower), 6, 18);
				EmitReactiveDebrisBurst(ImpactPos, HorizDir.GetSafeNormal(), 0, BallBurstCount, ImpactPower, false, false);
			}
			// Kinematic fallback for Phase 3B BallContact pitch-furniture physics (v2 replays before v3 GetBallContacts)
			const float BallSpd = static_cast<float>(BallVelCmPerSec.Size());
			if (BallSpd > 380.0f && (FrameNowSec - LastAutoContactSec) > 0.35)
			{
				const double AbsX = FMath::Abs(LatestBallPosCm.X);
				const double AbsY = FMath::Abs(LatestBallPosCm.Y);
				// Crossbar / Post impact check
				if (FMath::Abs(AbsX - 5250.0) < 30.0 && AbsY <= 385.0 && FMath::Abs(LatestBallPosCm.Z - 244.0) < 30.0)
				{
					LastAutoContactSec = FrameNowSec;
					if (ShouldDeferBallEvents())
					{
						FFM27DeferredBallEvent& Ev = DeferredBallEvents.AddDefaulted_GetRef();
						Ev.FireAtSec = FrameNowSec + InterpFrameIntervalSec;
						Ev.ContactId = 1;
						Ev.PosCm = LatestBallPosCm;
						Ev.Vec = BallVelCmPerSec;
					}
					else
					{
						TriggerBallContactForTest(1, LatestBallPosCm, BallVelCmPerSec);
					}
				}
				else if (FMath::Abs(AbsX - 5250.0) < 30.0 && FMath::Abs(AbsY - 366.0) < 30.0 && LatestBallPosCm.Z <= 255.0)
				{
					LastAutoContactSec = FrameNowSec;
					if (ShouldDeferBallEvents())
					{
						FFM27DeferredBallEvent& Ev = DeferredBallEvents.AddDefaulted_GetRef();
						Ev.FireAtSec = FrameNowSec + InterpFrameIntervalSec;
						Ev.ContactId = 2;
						Ev.PosCm = LatestBallPosCm;
						Ev.Vec = BallVelCmPerSec;
					}
					else
					{
						TriggerBallContactForTest(2, LatestBallPosCm, BallVelCmPerSec);
					}
				}
				// Corner flag impact check
				else if (FMath::Abs(AbsX - 5250.0) < 42.0 && FMath::Abs(AbsY - 3400.0) < 42.0 && LatestBallPosCm.Z <= 168.0)
				{
					LastAutoContactSec = FrameNowSec;
					if (ShouldDeferBallEvents())
					{
						FFM27DeferredBallEvent& Ev = DeferredBallEvents.AddDefaulted_GetRef();
						Ev.FireAtSec = FrameNowSec + InterpFrameIntervalSec;
						Ev.ContactId = 6;
						Ev.PosCm = LatestBallPosCm;
						Ev.Vec = BallVelCmPerSec;
					}
					else
					{
						TriggerBallContactForTest(6, LatestBallPosCm, BallVelCmPerSec);
					}
				}
				// Perimeter adboard impact check (North/East/West only — South side has no LED panels)
				else if ((LatestBallPosCm.Y > 3610.0 && LatestBallPosCm.Y < 3720.0 && AbsX < 5550.0 && LatestBallPosCm.Z < 110.0)
					|| (AbsX > 5510.0 && AbsX < 5640.0 && AbsY < 3620.0 && LatestBallPosCm.Z < 110.0))
				{
					LastAutoContactSec = FrameNowSec;
					if (ShouldDeferBallEvents())
					{
						FFM27DeferredBallEvent& Ev = DeferredBallEvents.AddDefaulted_GetRef();
						Ev.FireAtSec = FrameNowSec + InterpFrameIntervalSec;
						Ev.ContactId = 5;
						Ev.PosCm = LatestBallPosCm;
						Ev.Vec = BallVelCmPerSec;
					}
					else
					{
						TriggerBallContactForTest(5, LatestBallPosCm, BallVelCmPerSec);
					}
				}
			}
			LastBallVelZ = BallVelCmPerSec.Z;
		}
		PrevBallPosCm = LatestBallPosCm;
		bHasPrevBallPos = true;

		if (bEnableLiveMatchWear && LatestBallPosCm.Z < 16.0)
		{
			const FVector2D BallDir = FVector2D(BallVelCmPerSec.X, BallVelCmPerSec.Y).GetSafeNormal();
			StampLiveWearDisc(LatestBallPosCm, BallDir, 15.0f, 0.22f, 0.01f * SurfaceWearFactor, WearDirtyMinY, WearDirtyMaxY);
		}

		if (BallActor)
		{
			if (BallActor->IsHidden())
			{
				BallActor->SetActorHiddenInGame(false);
			}
			const FQuat BallQuat = FFM27Retargeter::UnityQuatToUE5(Slot.Ball.Rot);
			BallActor->SetActorLocationAndRotation(LatestBallPosCm, BallQuat, false);
			BallActor->SetActorScale3D(FVector(0.22, 0.22, 0.22));
			if (!bDuplicateFrameSeq)
			{
				if (bInterpBallHasCurr)
				{
					InterpBallPrevPos = InterpBallCurrPos;
					InterpBallPrevRot = InterpBallCurrRot;
					bInterpBallHasPrev = true;
				}
				InterpBallCurrPos = LatestBallPosCm;
				InterpBallCurrRot = BallQuat;
				bInterpBallHasCurr = true;
				if (!bInterpBallHasPrev || bGlobalTimeCut || FVector::Dist(InterpBallPrevPos, InterpBallCurrPos) > 300.0)
				{
					InterpBallPrevPos = InterpBallCurrPos;
					InterpBallPrevRot = InterpBallCurrRot;
					bInterpBallHasPrev = true;
				}
			}
			InterpBallAppliedAlpha = -1.0f;
		}
	}
	else if (!bDuplicateFrameSeq)
	{
		bInterpBallHasPrev = false;
		bInterpBallHasCurr = false;
	}

	FTransform LocalTransforms[FM27_MANNY_BODY_BONE_COUNT];
	int32 NewVisibleCount = 0;

	for (uint32 i = 0; i < FM27_MAX_ENTITIES; ++i)
	{
		AActor* Act = EntityActors[i];
		UFM27PoseableMeshComponent* PoseComp = EntityPoseComps[i];
		if (!IsValid(Act) || !IsValid(PoseComp))
		{
			continue;
		}

		const FFM27EntityFrame& EntFrame = Slot.Entities[i];
		const uint32 Flags = EntFrame.EntityFlags;
		const bool bValid = (Slot.ActiveEntityMask & (1ULL << i)) != 0ULL && (Flags & EFM27EntityFrameFlags::Valid) != 0u;
		const bool bOnPitch = (Flags & EFM27EntityFrameFlags::OnPitch) != 0u;
		const bool bPlayer = (Flags & EFM27EntityFrameFlags::IsPlayer) != 0u;
		const bool bOfficial = (Flags & EFM27EntityFrameFlags::IsOfficial) != 0u;
		const bool bShouldShow = bValid && bOnPitch && (bPlayer || (bShowOfficials && bOfficial));

		if (!bShouldShow)
		{
			if (EntityInterpCurr.IsValidIndex(i) && EntityInterpPrev.IsValidIndex(i))
			{
				EntityInterpCurr[i].bValid = false;
				EntityInterpPrev[i].bValid = false;
			}
			if (!Act->IsHidden())
			{
				Act->SetActorHiddenInGame(true);
				EntityPoseStates[i].Reset();
				bHasEntityPrevPos[i] = false;
				EntityVelCmPerSec[i] = FVector::ZeroVector;
				EntityLowerStain[i] = 0.0f;
				EntityUpperStain[i] = 0.0f;
				EntityExertion[i] = 0.0f;
				EntityStainSide[i] = 0.0f;
				EntityLastSlideStainSec[i] = -10.0;
				PushPlayerSurfaceCustomData(static_cast<int32>(i), true);
			}
			continue;
		}

		const float HeightScale = (i < Meta.EntityDescriptorCount) ? Meta.Entities[i].HeightScale : 1.0f;
		const float HeightMetres = (i < Meta.EntityDescriptorCount) ? Meta.Entities[i].HeightMetres : 1.8f;

		const FFM27Retargeter& ActiveRetargeter = (EntityIsFemale[i] && bFemaleRigReady) ? FemaleRetargeter : Retargeter;
		FVector RootPosCm = FVector::ZeroVector;
		FQuat RootRot = FQuat::Identity;
		float UeScale = 1.0f;
		ActiveRetargeter.ConvertEntityFrame(
			EntFrame,
			HeightScale,
			HeightMetres,
			EntityPoseStates[i],
			RootPosCm,
			RootRot,
			UeScale,
			LocalTransforms);

		const bool bWasHidden = Act->IsHidden();
		const FVector RawRootPosBeforePolish = RootPosCm;
		const bool bBallValidNow = (Slot.FrameFlags & EFM27FrameFlags::BallValid) != 0u;
		const bool bForceSnap = bGlobalTimeCut || bWasHidden || !bHasEntityPrevPos[i];

		FFM27MotionPolishConfig PolishCfg;
		PolishCfg.bEnableTemporalSmoothing = bEnableMotionPolish && bEnableTemporalPoseSmoothing && !bDuplicateFrameSeq;
		PolishCfg.bEnableFootLockingIK = bEnableMotionPolish && bEnableFootLockingIK;
		PolishCfg.bLegacyFootLockForTest = bLegacyFootLockForTest;
		PolishCfg.bEnableInertialTorsoLean = bEnableMotionPolish && bEnableInertialTorsoLean;
		PolishCfg.bEnableHeadBallTracking = bEnableMotionPolish && bEnableHeadBallTracking;
		// Goalkeepers track long plays across the half (55 m vs 38 m for outfielders)
		PolishCfg.MaxHeadLookDistCm = EntityIsGoalkeeper[i] ? 5500.0f : 3800.0f;

		FFM27EntityPoseState WorkingState = EntityPoseStates[i];
		FFM27EntityPoseState& TargetPoseState = bDuplicateFrameSeq ? WorkingState : EntityPoseStates[i];

		ActiveRetargeter.ApplyMotionPolish(
			PolishCfg,
			PoseDt,
			bForceSnap,
			bBallValidNow,
			LatestBallPosCm,
			UeScale,
			TargetPoseState,
			RootPosCm,
			RootRot,
			LocalTransforms);

		if (bDuplicateFrameSeq && !bEnableMotionPolish)
		{
			// Allow read-back of RAW pose stats during A/B re-apply without mutating live smoothing/velocity/telemetry
			EntityPoseStates[i].LastFootRawSoleZCm[0] = TargetPoseState.LastFootRawSoleZCm[0];
			EntityPoseStates[i].LastFootRawSoleZCm[1] = TargetPoseState.LastFootRawSoleZCm[1];
			EntityPoseStates[i].LastFootFinalSoleZCm[0] = TargetPoseState.LastFootFinalSoleZCm[0];
			EntityPoseStates[i].LastFootFinalSoleZCm[1] = TargetPoseState.LastFootFinalSoleZCm[1];
			EntityPoseStates[i].bFootLocked[0] = false;
			EntityPoseStates[i].bFootLocked[1] = false;
			EntityPoseStates[i].LastLeanPitchDeg = 0.0f;
			EntityPoseStates[i].LastLeanRollDeg = 0.0f;
			EntityPoseStates[i].LastHeadLookYawDeg = 0.0f;
			EntityPoseStates[i].LastHeadLookPitchDeg = 0.0f;
		}

		const FFM27EntityPoseState& PostState = TargetPoseState;
		if (!bDuplicateFrameSeq)
		{
			if (PostState.bWasTeleportReset)
			{
				++MotionPolishTeleportResets;
			}
			else
			{
				++MotionPolishSamples;
				MotionPolishMaxLeanDeg = FMath::Max(
					MotionPolishMaxLeanDeg,
					FMath::Sqrt(static_cast<double>(PostState.LastLeanPitchDeg * PostState.LastLeanPitchDeg + PostState.LastLeanRollDeg * PostState.LastLeanRollDeg)));
				MotionPolishMaxHeadLookDeg = FMath::Max(
					MotionPolishMaxHeadLookDeg,
					static_cast<double>(FMath::Abs(PostState.LastHeadLookYawDeg)));
				for (int32 f = 0; f < 2; ++f)
				{
					if (PostState.LastFootRawSoleZCm[f] < -0.25f)
					{
						++MotionPolishRawSubgroundSamples;
					}
					if (PostState.LastFootFinalSoleZCm[f] < -0.25f)
					{
						++MotionPolishFinalSubgroundSamples;
					}
					if (PostState.bLastFootInStance[f])
					{
						++MotionPolishStanceSamples;
						if (PostState.bFootLocked[f])
						{
							++MotionPolishLockedSamples;
						}
						MotionPolishSumRawAbsSoleZ += FMath::Abs(static_cast<double>(PostState.LastFootRawSoleZCm[f]));
						MotionPolishSumFinalAbsSoleZ += FMath::Abs(static_cast<double>(PostState.LastFootFinalSoleZCm[f]));
						MotionPolishSumRawStanceSlip += static_cast<double>(PostState.LastFootSlipRawCm[f]);
						MotionPolishSumFinalStanceSlip += static_cast<double>(PostState.LastFootSlipFinalCm[f]);
					}
					if (PostState.bLastKneeOnsetValid[f])
					{
						const double OnsetDeg = static_cast<double>(PostState.LastKneeOnsetChangeDeg[f]);
						++MotionPolishKneeOnsetCount;
						MotionPolishSumKneeOnsetDeg += OnsetDeg;
						MotionPolishMaxKneeOnsetDeg = FMath::Max(MotionPolishMaxKneeOnsetDeg, OnsetDeg);
					}
					if (PostState.bLastReleaseGapValid[f])
					{
						const double GapCm = static_cast<double>(PostState.LastReleaseGapCm[f]);
						++MotionPolishReleaseGapSamples;
						MotionPolishSumReleaseGapCm += GapCm;
						MotionPolishMaxReleaseGapCm = FMath::Max(MotionPolishMaxReleaseGapCm, GapCm);
					}
					if (PostState.bLastReleaseStepValid[f])
					{
						const double StepCm = static_cast<double>(PostState.LastReleaseStepExcessCm[f]);
						++MotionPolishReleaseStepSamples;
						MotionPolishSumReleaseStepExcessCm += StepCm;
						MotionPolishMaxReleaseStepExcessCm = FMath::Max(MotionPolishMaxReleaseStepExcessCm, StepCm);
					}
				}
			}
		}

		if (bWasHidden)
		{
			Act->SetActorHiddenInGame(false);
		}
		if (!bDuplicateFrameSeq)
		{
			if (bHasEntityPrevPos[i] && !PostState.bWasTeleportReset)
			{
				const double SafeEntDt = FMath::Max(static_cast<double>(PoseDt), 0.004);
				FVector ComputedVel = (RawRootPosBeforePolish - EntityPrevPosCm[i]) / SafeEntDt;
				const double MaxPlausibleSpeed = 1250.0;
				if (ComputedVel.Size() > MaxPlausibleSpeed)
				{
					ComputedVel = ComputedVel.GetSafeNormal() * MaxPlausibleSpeed;
				}
				EntityVelCmPerSec[i] = ComputedVel;
			}
			else
			{
				EntityVelCmPerSec[i] = FVector::ZeroVector;
			}
			EntityPrevPosCm[i] = RawRootPosBeforePolish;
			bHasEntityPrevPos[i] = true;
		}
		Act->SetActorLocationAndRotation(RootPosCm, RootRot, false);
		Act->SetActorScale3D(FVector(UeScale, UeScale, UeScale));
		PoseComp->ApplyMappedLocalTransforms(ActiveRetargeter.GetMannyBoneIndices(), LocalTransforms, FM27_MANNY_BODY_BONE_COUNT, true);
		if (!bDuplicateFrameSeq)
		{
			StoreInterpSnapshot(static_cast<int32>(i), RootPosCm, RootRot, UeScale, LocalTransforms, EntityIsFemale[i] && bFemaleRigReady, PostState.bWasTeleportReset);
		}
		EntityInterpAppliedAlpha[i] = -1.0f;
		if (bEnableLiveMatchWear || bEnableTurfDebris || bEnablePlayerKitStains || bEnablePlayerSweat)
		{
			const TArray<FTransform>& CsTransforms = PoseComp->GetComponentSpaceTransforms();
			const FTransform CompToWorld = PoseComp->GetComponentTransform();
			const int32* MannyMap = ActiveRetargeter.GetMannyBoneIndices();
			const FVector2D VelXY(EntityVelCmPerSec[i].X, EntityVelCmPerSec[i].Y);
			const float SpeedCm = static_cast<float>(VelXY.Size());
			const FVector2D MoveDir = (SpeedCm > 15.0f) ? (VelXY / SpeedCm) : FVector2D(RootRot.GetAxisX().X, RootRot.GetAxisX().Y).GetSafeNormal();
			// Check actual pelvis bone Z (slot 1), NOT floor RootPosCm.Z (which is always ~0 cm)!
			double PelvisZ = 95.0;
			const int32 PelvisIdx = MannyMap[1];
			if (PelvisIdx >= 0 && CsTransforms.IsValidIndex(PelvisIdx))
			{
				PelvisZ = CompToWorld.TransformPosition(CsTransforms[PelvisIdx].GetLocation()).Z;
			}
			const bool bSliding = (PelvisZ < 52.0 && SpeedCm > 240.0f);
			const float TrampleAmt = bSliding ? 0.85f : FMath::Clamp(0.24f + SpeedCm / 950.0f, 0.24f, 0.65f);
			const float WearAmt = (bSliding ? 0.14f : FMath::Clamp(0.0012f + SpeedCm / 220000.0f, 0.0012f, 0.0045f)) * SurfaceWearFactor;
			const float FootRadius = bSliding ? 18.0f : 15.0f;
			static constexpr int32 FootSlots[2] = { 20, 24 }; // foot_l, foot_r
			bool bPlantedFoot = false;
			FVector DebrisFootPos = RootPosCm;
			for (int32 f = 0; f < 2; ++f)
			{
				const int32 BoneIdx = MannyMap[FootSlots[f]];
				if (BoneIdx >= 0 && CsTransforms.IsValidIndex(BoneIdx))
				{
					const FVector FootWorld = CompToWorld.TransformPosition(CsTransforms[BoneIdx].GetLocation());
					if (FootWorld.Z < 24.0)
					{
						if (bEnableLiveMatchWear)
						{
							StampLiveWearDisc(FootWorld, MoveDir, FootRadius, TrampleAmt, WearAmt, WearDirtyMinY, WearDirtyMaxY);
						}
						bPlantedFoot = true;
						DebrisFootPos = FootWorld;
					}
				}
			}
			if (bEnableTurfDebris && bPlantedFoot && i < UE_ARRAY_COUNT(EntityLastDebrisSec))
			{
				const double Cooldown = bSliding ? 0.14 : 0.34;
				if ((bSliding || SpeedCm > 520.0f) && (FrameNowSec - EntityLastDebrisSec[i]) > Cooldown)
				{
					EntityLastDebrisSec[i] = FrameNowSec;
					const int32 Count = bSliding ? 16 : 6;
					const float SpdScale = bSliding ? FMath::Clamp(SpeedCm / 420.0f, 0.85f, 1.45f) : 0.72f;
					EmitReactiveDebrisBurst(
						FVector(DebrisFootPos.X, DebrisFootPos.Y, 2.0),
						FVector(MoveDir.X, MoveDir.Y, 0.0),
						0,
						Count,
						SpdScale,
						false,
						false);
				}
			}

			// Phase 4B: Live progressive per-player kit/boot stains & exertion accumulation
			if (!bDuplicateFrameSeq && !PostState.bWasTeleportReset)
			{
				const float DistM = static_cast<float>((static_cast<double>(SpeedCm) * static_cast<double>(PoseDt)) / 100.0);
				EntityExertion[i] = FMath::Clamp(EntityExertion[i] + DistM * 0.00032f + PoseDt * 0.00045f, 0.0f, 1.0f);
				const float CondNorm = FMath::Clamp(GetEffectivePitchConditionRating() / 200.0f, 0.0f, 1.0f);
				float SurfStainScale = 1.0f;
				switch (EffectiveSurface)
				{
				case 8: SurfStainScale = 0.68f; break;
				case 2: SurfStainScale = 0.55f; break;
				case 3: SurfStainScale = 0.22f; break;
				case 6: SurfStainScale = 1.15f; break;
				case 5: SurfStainScale = 0.95f; break;
				case 7: SurfStainScale = 0.92f; break;
				case 4: SurfStainScale = 1.00f; break;
				default: SurfStainScale = 1.00f; break;
				}
				const float StainMult = (0.35f + 0.85f * LastEffectiveWetness + 0.55f * (1.0f - CondNorm)) * SurfStainScale;
				if (bEnablePlayerKitStains)
				{
					EntityLowerStain[i] = FMath::Clamp(EntityLowerStain[i] + DistM * 0.00058f * StainMult, 0.0f, 1.0f);
					const bool bGkDive = EntityIsGoalkeeper[i] && (PelvisZ < 58.0);
					if ((bSliding || bGkDive) && (FrameNowSec - EntityLastSlideStainSec[i]) > 0.65)
					{
						EntityLastSlideStainSec[i] = FrameNowSec;
						EntityUpperStain[i] = FMath::Clamp(EntityUpperStain[i] + 0.44f * StainMult, 0.0f, 1.0f);
						EntityLowerStain[i] = FMath::Clamp(EntityLowerStain[i] + 0.28f * StainMult, 0.0f, 1.0f);
						const FVector RightDir = RootRot.GetAxisY();
						const float LatDot = static_cast<float>(FVector::DotProduct(EntityVelCmPerSec[i].GetSafeNormal(), RightDir));
						EntityStainSide[i] = (FMath::Abs(LatDot) > 0.15f) ? FMath::Sign(LatDot) : ((i & 1u) ? 1.0f : -1.0f);
					}
				}
			}
		}
		PushPlayerSurfaceCustomData(static_cast<int32>(i), PostState.bWasTeleportReset);
		if (i < UE_ARRAY_COUNT(EntityMountedRealFaceId) && EntityMountedRealFaceId[i] > 0 && EntityRealFaceComps.IsValidIndex(i))
		{
			// UPoseableMeshComponent::RefreshBoneTransforms does not refresh its followers; push the new leader pose here.
			if (USkeletalMeshComponent* RealFaceComp = EntityRealFaceComps[i])
			{
				RealFaceComp->UpdateComponentToWorld();
				RealFaceComp->UpdateBounds();
				RealFaceComp->MarkRenderTransformDirty();
				RealFaceComp->MarkRenderDynamicDataDirty();
			}
		}
		++NewVisibleCount;
	}

	VisibleEntityCount = NewVisibleCount;
	if (bEnableLiveMatchWear && LiveWearPixels.Num() == LiveWearWidth * LiveWearHeight)
	{
		static constexpr int32 RelaxRowsPerFrame = 16;
		const int32 StartY = LiveWearRelaxCursor % LiveWearHeight;
		const int32 EndY = FMath::Min(LiveWearHeight - 1, StartY + RelaxRowsPerFrame - 1);
		LiveWearRelaxCursor = (EndY + 1) % LiveWearHeight;
		bool bAnyRelaxed = false;
		for (int32 y = StartY; y <= EndY; ++y)
		{
			FColor* RowPtr = LiveWearPixels.GetData() + y * LiveWearWidth;
			for (int32 x = 0; x < LiveWearWidth; ++x)
			{
				FColor& Px = RowPtr[x];
				if (Px.R != 128 || Px.G != 128 || Px.B > 0)
				{
					Px.R = (Px.R > 128) ? (Px.R - 1) : ((Px.R < 128) ? (Px.R + 1) : 128);
					Px.G = (Px.G > 128) ? (Px.G - 1) : ((Px.G < 128) ? (Px.G + 1) : 128);
					if (Px.B > 0) { Px.B = static_cast<uint8>(FMath::Max(0, static_cast<int32>(Px.B) - 2)); }
					bAnyRelaxed = true;
				}
			}
		}
		if (bAnyRelaxed)
		{
			WearDirtyMinY = FMath::Min(WearDirtyMinY, StartY);
			WearDirtyMaxY = FMath::Max(WearDirtyMaxY, EndY);
		}
		if (WearDirtyMaxY >= WearDirtyMinY)
		{
			UploadLiveWearRows(WearDirtyMinY, WearDirtyMaxY);
		}
	}
	UpdateBroadcastCamera(Slot, GetCameraBallPosCm(!bDuplicateFrameSeq), DeltaTime);
	UpdateTurfClumpGrid(GetTurfClumpFocusPos(), false);
	if (LastAppliedSlot.IsValid())
	{
		FMemory::Memcpy(LastAppliedSlot.Get(), &Slot, sizeof(FFM27FrameSlot));
		bHasLastSlot = true;
	}
	if (!bDuplicateFrameSeq)
	{
		// Interpolation alpha is measured from here: the per-entity work above can take a visible fraction of a data interval
		InterpCurrFrameArrivalSec = FPlatformTime::Seconds();
		bHasInterpArrival = true;
	}
}

void AFM27LiveBridgeActor::RefreshHudStatusString(const FFM27FrameSlot* LatestSlot)
{
	if (!HudOverrideState.IsEmpty())
	{
		CachedHudStatusLine = HudOverrideState;
		return;
	}
	if (!Reader.IsConnected())
	{
		CachedHudStatusLine = FString::Printf(TEXT("WAITING | %s"), *SharedMemoryMapName);
		return;
	}

	const TCHAR* CamLabel = TEXT("Broadcast TV [C]");
	if (CameraMode == 1)
	{
		CamLabel = TEXT("FM27 Live [C]");
	}
	else if (CameraMode == 2)
	{
		CamLabel = TEXT("Free-Fly [C]");
	}
	const TCHAR* LightLabel = LightingModeLabel(EffectiveLightingMode);
	const TCHAR* WeatherLabel = WeatherModeLabel(EffectiveWeatherMode);
	if (LatestSlot != nullptr)
	{
		const bool bPaused = (LatestSlot->FrameFlags & EFM27FrameFlags::IsPaused) != 0u;
		const TCHAR* StateTag = bPaused ? TEXT("PAUSED") : TEXT("LIVE");
		CachedHudStatusLine = FString::Printf(
			TEXT("%s | %02d:%02d | %d - %d | %.1f Hz | %d on pitch | %.2f ms | Cam: %s | Light[L]:%s | Wx[P]:%s | Stadium[R]:%s | Off[O]:%s | Net[N]:%s"),
			StateTag,
			LatestSlot->ClockMinutes,
			LatestSlot->ClockSeconds,
			static_cast<int32>(LatestSlot->HomeGoals),
			static_cast<int32>(LatestSlot->AwayGoals),
			Reader.GetMeasuredHz(),
			VisibleEntityCount,
			LastTickComputeMs,
			CamLabel,
			LightLabel,
			WeatherLabel,
			*ActiveStadiumLabel,
			bShowOfficials ? TEXT("ON") : TEXT("OFF"),
			bUseTeamColoredNets ? TEXT("Team") : TEXT("White"));
	}
	else
	{
		CachedHudStatusLine = FString::Printf(
			TEXT("CONNECTED | Awaiting frame | Cam: %s | Light[L]:%s | Wx[P]:%s | Stadium[R]:%s"),
			CamLabel,
			LightLabel,
			WeatherLabel,
			*ActiveStadiumLabel);
	}
}

bool AFM27LiveBridgeActor::PollAndApplyNow(float DeltaTime)
{
	if (!bRigInitialized && !InitializeLiveRig())
	{
		return false;
	}

	if (!bIsInsideActorTick)
	{
		PumpRealFaceLoads(); // direct callers (editor scripts); Tick pumps before its connection throttle
	}

	const double StartSec = FPlatformTime::Seconds();

	if (!Reader.IsConnected())
	{
		if (!Reader.TryConnect(*SharedMemoryMapName))
		{
			HudOverrideState = FString::Printf(TEXT("WAITING | %s"), *SharedMemoryMapName);
			RefreshHudStatusString(nullptr);
			return false;
		}
		bHasLastSlot = false;
	}

	if (!ScratchSlot.IsValid())
	{
		ScratchSlot = MakeUnique<FFM27FrameSlot>();
	}
	FFM27GlobalHeader Header{};
	FFM27FrameSlot& Slot = *ScratchSlot;
	bool bNewFrame = false;
	bool bMetaChanged = false;
	bool bSessionRestarted = false;
	if (!Reader.PollLatest(Header, Slot, bNewFrame, bMetaChanged, bSessionRestarted))
	{
		HideAllEntities();
		bHasLastSlot = false;
		bHasSmoothTarget = false;
		HudOverrideState = FString::Printf(TEXT("WAITING | %s"), *SharedMemoryMapName);
		RefreshHudStatusString(nullptr);
		return false;
	}

	LastStreamFlags = Header.StreamFlags;
	if (Header.StreamFlags == 0u || Reader.IsWriterHeartbeatTimedOut())
	{
		Reader.Disconnect();
		HideAllEntities();
		bHasLastSlot = false;
		bHasSmoothTarget = false;
		HudOverrideState = TEXT("WAITING | FM27 closed");
		RefreshHudStatusString(nullptr);
		return false;
	}

	if ((Header.StreamFlags & EFM27StreamFlags::MatchActive) == 0u)
	{
		HideAllEntities();
		bHasLastSlot = false;
		HudOverrideState = TEXT("MATCH ENDED | Waiting for next match");
		RefreshHudStatusString(nullptr);
		return false;
	}

	HudOverrideState.Empty();

	if (bSessionRestarted)
	{
		HideAllEntities();
		bHasSmoothTarget = false;
		bHasLastSlot = false;
	}

	if (bMetaChanged && Reader.HasValidMeta())
	{
		const double MetaT0 = FPlatformTime::Seconds();
		ApplyKitMetadata(Reader.GetCachedMeta());
		UE_LOG(LogTemp, Display, TEXT("[RealFace] ApplyKitMetadata took %.1f ms on the game thread"), (FPlatformTime::Seconds() - MetaT0) * 1000.0);
	}

	if (bNewFrame && Reader.HasValidMeta())
	{
		ApplyFrame(Slot, Reader.GetCachedMeta(), DeltaTime);
		if (UWorld* World = GetWorld(); World && !World->IsGameWorld())
		{
			World->SendAllEndOfFrameUpdates();
		}
	}
	else if (bHasLastSlot && LastAppliedSlot.IsValid() && BroadcastCamera && CameraMode != 1)
	{
		// Keep Broadcast TV smoothing or Free-Fly active during FM27 UI pauses or sub-60Hz periods.
		UpdateBroadcastCamera(*LastAppliedSlot, GetCameraBallPosCm(false), DeltaTime);
		UpdateTurfClumpGrid(GetTurfClumpFocusPos(), false);
	}
	else if (CameraMode == 2)
	{
		UpdateTurfClumpGrid(GetTurfClumpFocusPos(), false);
	}
	UpdateWeatherParticles(DeltaTime, LastPrecipCamLoc);
	UpdateTurfDebris(DeltaTime);
	UpdateBreathVapor(DeltaTime);
	UpdateCrowdAtmosphere(DeltaTime);
	UpdateReactiveStadiumSystems(DeltaTime);

	if (NetImpactPower > 0.0f)
	{
		const double Elapsed = FPlatformTime::Seconds() - NetImpactTimeSec;
		if (Elapsed > 1.8)
		{
			NetImpactPower = 0.0f;
			UpdateGoalNetImpactMaterial(NetImpactPosCm, NetImpactDirCm, 0.0f, 0.0f);
		}
		else if (Elapsed >= 0.0)
		{
			const float Decay = static_cast<float>(FMath::Exp(-3.5 * Elapsed));
			const float Phase = static_cast<float>(18.0 * Elapsed);
			const float Strength = NetImpactPower * Decay * (0.65f + 0.35f * FMath::Cos(Phase));
			UpdateGoalNetImpactMaterial(NetImpactPosCm, NetImpactDirCm, Phase, Strength);
		}
	}

	LastTickComputeMs = static_cast<float>((FPlatformTime::Seconds() - StartSec) * 1000.0);
	RefreshHudStatusString(bNewFrame ? &Slot : ((bHasLastSlot && LastAppliedSlot.IsValid()) ? LastAppliedSlot.Get() : nullptr));
	return bNewFrame;
}

void AFM27LiveBridgeActor::Tick(float DeltaTime)
{
	Super::Tick(DeltaTime);
	if (!bRigInitialized)
	{
		return;
	}

	bIsInsideActorTick = true;
	PumpRealFaceLoads();
	bIsInsideActorTick = false;

	const double NowSec = FPlatformTime::Seconds();
	if (!Reader.IsConnected())
	{
		UpdateCrowdAtmosphere(DeltaTime);
		UpdateReactiveStadiumSystems(DeltaTime);
		if (NetImpactPower > 0.0f)
		{
			const double Elapsed = NowSec - NetImpactTimeSec;
			if (Elapsed > 1.8)
			{
				NetImpactPower = 0.0f;
				UpdateGoalNetImpactMaterial(NetImpactPosCm, NetImpactDirCm, 0.0f, 0.0f);
			}
			else if (Elapsed >= 0.0)
			{
				const float Decay = static_cast<float>(FMath::Exp(-3.5 * Elapsed));
				const float Phase = static_cast<float>(18.0 * Elapsed);
				const float Strength = NetImpactPower * Decay * (0.65f + 0.35f * FMath::Cos(Phase));
				UpdateGoalNetImpactMaterial(NetImpactPosCm, NetImpactDirCm, Phase, Strength);
			}
		}
		if ((NowSec - LastConnectAttemptSec) < 0.5)
		{
			return;
		}
		LastConnectAttemptSec = NowSec;
	}

	bIsInsideActorTick = true;
	PollAndApplyNow(DeltaTime);
	bIsInsideActorTick = false;

	// Render-rate post-pass: blend the two latest data-frame snapshots (runs after any ApplyFrame above)
	TickPoseInterpolation();
	FlushDeferredBallEvents();
}

bool AFM27LiveBridgeActor::ShouldDeferBallEvents() const
{
	const UWorld* World = GetWorld();
	return bEnablePoseInterpolation && World && World->IsGameWorld();
}

FVector AFM27LiveBridgeActor::GetCameraBallPosCm(bool bFrameJustApplied) const
{
	// Camera tracks the drawn (interpolated) ball in game worlds; editor/harness runs keep the raw data-frame ball
	if (!ShouldDeferBallEvents() || !bInterpBallHasPrev || !bInterpBallHasCurr)
	{
		return LatestBallPosCm;
	}
	double Alpha = 0.0;
	if (!bFrameJustApplied)
	{
		Alpha = FMath::Clamp((FPlatformTime::Seconds() - InterpCurrFrameArrivalSec) / FMath::Max(InterpFrameIntervalSec, 1.0e-3), 0.0, 1.0);
	}
	return FMath::Lerp(InterpBallPrevPos, InterpBallCurrPos, Alpha);
}

void AFM27LiveBridgeActor::FlushDeferredBallEvents()
{
	if (DeferredBallEvents.IsEmpty())
	{
		return;
	}
	const bool bFlushAll = !ShouldDeferBallEvents();
	const double NowSec = FPlatformTime::Seconds();
	TArray<FFM27DeferredBallEvent> Due;
	for (int32 k = DeferredBallEvents.Num() - 1; k >= 0; --k)
	{
		if (bFlushAll || DeferredBallEvents[k].FireAtSec <= NowSec)
		{
			Due.Insert(DeferredBallEvents[k], 0);
			DeferredBallEvents.RemoveAt(k);
		}
	}
	for (const FFM27DeferredBallEvent& Ev : Due)
	{
		if (Ev.ContactId == 0)
		{
			TriggerGoalNetImpactForTest(Ev.PosCm, Ev.Vec);
		}
		else
		{
			TriggerBallContactForTest(Ev.ContactId, Ev.PosCm, Ev.Vec);
		}
	}
}

void AFM27LiveBridgeActor::StoreInterpSnapshot(
	int32 EntityIndex,
	const FVector& RootPosCm,
	const FQuat& RootRot,
	float UeScale,
	const FTransform* LocalTransforms,
	bool bFemaleRig,
	bool bTeleport)
{
	if (EntityInterpCurr.Num() != static_cast<int32>(FM27_MAX_ENTITIES) || EntityInterpPrev.Num() != static_cast<int32>(FM27_MAX_ENTITIES))
	{
		EntityInterpCurr.SetNum(static_cast<int32>(FM27_MAX_ENTITIES));
		EntityInterpPrev.SetNum(static_cast<int32>(FM27_MAX_ENTITIES));
	}
	if (!EntityInterpCurr.IsValidIndex(EntityIndex) || !LocalTransforms)
	{
		return;
	}
	FFM27InterpPose& Curr = EntityInterpCurr[EntityIndex];
	FFM27InterpPose& Prev = EntityInterpPrev[EntityIndex];
	if (Curr.bValid)
	{
		Prev = Curr;
	}
	Curr.bValid = true;
	Curr.bFemaleRig = bFemaleRig;
	Curr.UeScale = UeScale;
	Curr.RootPosCm = RootPosCm;
	Curr.RootRot = RootRot;
	for (int32 b = 0; b < FM27_MANNY_BODY_BONE_COUNT; ++b)
	{
		Curr.Local[b] = LocalTransforms[b];
	}
	// Teleports, first frames and jumps over 3 m must not be blended across: hold the new pose in both slots
	if (!Prev.bValid || bTeleport || FVector::Dist(Prev.RootPosCm, Curr.RootPosCm) > 300.0)
	{
		Prev = Curr;
	}
}

void AFM27LiveBridgeActor::ApplyInterpolatedPoses(double Alpha)
{
	const double A = FMath::Clamp(Alpha, 0.0, 1.0);
	auto SlerpShortest = [](const FQuat& Q0, const FQuat& Q1, double T) -> FQuat
	{
		const FQuat Q1Near = ((Q0 | Q1) < 0.0) ? FQuat(-Q1.X, -Q1.Y, -Q1.Z, -Q1.W) : Q1;
		return FQuat::Slerp(Q0, Q1Near, T).GetNormalized();
	};

	if (EntityInterpCurr.Num() == static_cast<int32>(FM27_MAX_ENTITIES) && EntityInterpPrev.Num() == static_cast<int32>(FM27_MAX_ENTITIES))
	{
		FTransform Blend[FM27_MANNY_BODY_BONE_COUNT];
		for (int32 i = 0; i < static_cast<int32>(FM27_MAX_ENTITIES); ++i)
		{
			const FFM27InterpPose& P = EntityInterpPrev[i];
			const FFM27InterpPose& C = EntityInterpCurr[i];
			if (!P.bValid || !C.bValid || !EntityActors.IsValidIndex(i) || !EntityPoseComps.IsValidIndex(i))
			{
				continue;
			}
			AActor* Act = EntityActors[i];
			UFM27PoseableMeshComponent* PoseComp = EntityPoseComps[i];
			if (!IsValid(Act) || !IsValid(PoseComp) || Act->IsHidden())
			{
				continue;
			}
			if (A >= 1.0 && EntityInterpAppliedAlpha[i] >= 1.0f)
			{
				continue; // already showing the latest data frame
			}

			FVector Loc;
			FQuat Rot;
			double Scale;
			if (A <= 0.0)
			{
				Loc = P.RootPosCm; Rot = P.RootRot; Scale = P.UeScale;
				for (int32 b = 0; b < FM27_MANNY_BODY_BONE_COUNT; ++b) { Blend[b] = P.Local[b]; }
			}
			else if (A >= 1.0)
			{
				Loc = C.RootPosCm; Rot = C.RootRot; Scale = C.UeScale;
				for (int32 b = 0; b < FM27_MANNY_BODY_BONE_COUNT; ++b) { Blend[b] = C.Local[b]; }
			}
			else
			{
				Loc = FMath::Lerp(P.RootPosCm, C.RootPosCm, A);
				Rot = SlerpShortest(P.RootRot, C.RootRot, A);
				Scale = FMath::Lerp(static_cast<double>(P.UeScale), static_cast<double>(C.UeScale), A);
				for (int32 b = 0; b < FM27_MANNY_BODY_BONE_COUNT; ++b)
				{
					Blend[b] = FTransform(
						SlerpShortest(P.Local[b].GetRotation(), C.Local[b].GetRotation(), A),
						FMath::Lerp(P.Local[b].GetTranslation(), C.Local[b].GetTranslation(), A),
						FMath::Lerp(P.Local[b].GetScale3D(), C.Local[b].GetScale3D(), A));
				}
			}

			const FFM27Retargeter& ActiveRetargeter = C.bFemaleRig ? FemaleRetargeter : Retargeter;
			Act->SetActorLocationAndRotation(Loc, Rot, false);
			const FVector NewScale(Scale, Scale, Scale);
			if (!Act->GetActorScale3D().Equals(NewScale, 1.0e-5))
			{
				Act->SetActorScale3D(NewScale);
			}
			PoseComp->ApplyMappedLocalTransforms(ActiveRetargeter.GetMannyBoneIndices(), Blend, FM27_MANNY_BODY_BONE_COUNT, true);
			if (EntityMountedRealFaceId[i] > 0 && EntityRealFaceComps.IsValidIndex(i))
			{
				// Same follower refresh as ApplyFrame: UPoseableMeshComponent does not refresh its followers
				if (USkeletalMeshComponent* RealFaceComp = EntityRealFaceComps[i])
				{
					RealFaceComp->UpdateComponentToWorld();
					RealFaceComp->UpdateBounds();
					RealFaceComp->MarkRenderTransformDirty();
					RealFaceComp->MarkRenderDynamicDataDirty();
				}
			}
			EntityInterpAppliedAlpha[i] = static_cast<float>(A);
		}
	}

	if (IsValid(BallActor) && !BallActor->IsHidden() && bInterpBallHasPrev && bInterpBallHasCurr
		&& !(A >= 1.0 && InterpBallAppliedAlpha >= 1.0f))
	{
		const FVector BallLoc = FMath::Lerp(InterpBallPrevPos, InterpBallCurrPos, A);
		const FQuat BallRot = (A <= 0.0) ? InterpBallPrevRot : ((A >= 1.0) ? InterpBallCurrRot : SlerpShortest(InterpBallPrevRot, InterpBallCurrRot, A));
		BallActor->SetActorLocationAndRotation(BallLoc, BallRot, false);
		InterpBallAppliedAlpha = static_cast<float>(A);
	}
}

void AFM27LiveBridgeActor::TickPoseInterpolation()
{
	if (!bEnablePoseInterpolation || !bHasInterpArrival)
	{
		return;
	}
	const double IntervalSec = FMath::Max(InterpFrameIntervalSec, 1.0e-3);
	ApplyInterpolatedPoses((FPlatformTime::Seconds() - InterpCurrFrameArrivalSec) / IntervalSec);
}

void AFM27LiveBridgeActor::ApplyPoseInterpolationForTest(float Alpha)
{
	ApplyInterpolatedPoses(static_cast<double>(Alpha));
	if (UWorld* World = GetWorld(); World && !World->IsGameWorld())
	{
		World->SendAllEndOfFrameUpdates();
	}
}

void AFM27LiveBridgeActor::ToggleCameraMode()
{
	CameraMode = (CameraMode + 1) % 3;
	bUseFM27LiveCamera = (CameraMode == 1);
	if (CameraMode == 2 && BroadcastCamera)
	{
		UpdateStadiumRoofCutawayMpc(false);
		FreeCamLoc = BroadcastCamera->GetActorLocation();
		FreeCamRot = BroadcastCamera->GetActorRotation();
		FreeCamRot.Roll = 0.0;
		if (UCineCameraComponent* CamComp = BroadcastCamera->GetCineCameraComponent())
		{
			FreeCamFocalMm = FMath::Clamp(CamComp->CurrentFocalLength, 12.0f, 150.0f);
		}
	}
	else if (CameraMode == 0 && BroadcastCamera)
	{
		if (UCineCameraComponent* CamComp = BroadcastCamera->GetCineCameraComponent())
		{
			CamComp->SetCurrentFocalLength(BroadcastFocalMm);
		}
	}
	if (bHasLastSlot && LastAppliedSlot.IsValid())
	{
		UpdateBroadcastCamera(*LastAppliedSlot, LatestBallPosCm, 0.016667f);
	}
	else if (BroadcastCamera)
	{
		FFM27FrameSlot Dummy{};
		UpdateBroadcastCamera(Dummy, LatestBallPosCm, 0.016667f);
	}
	UpdateTurfClumpGrid(GetTurfClumpFocusPos(), false);
	RefreshHudStatusString((bHasLastSlot && LastAppliedSlot.IsValid()) ? LastAppliedSlot.Get() : nullptr);
}

void AFM27LiveBridgeActor::ToggleOfficials()
{
	bShowOfficials = !bShowOfficials;
	if (bHasLastSlot && LastAppliedSlot.IsValid() && Reader.HasValidMeta())
	{
		ApplyFrame(*LastAppliedSlot, Reader.GetCachedMeta(), 0.016667f);
	}
	RefreshHudStatusString((bHasLastSlot && LastAppliedSlot.IsValid()) ? LastAppliedSlot.Get() : nullptr);
}

void AFM27LiveBridgeActor::ToggleHud()
{
	bShowHud = !bShowHud;
}

void AFM27LiveBridgeActor::InitializeLiveWearTexture()
{
	if (!LiveWearTex)
	{
		LiveWearTex = UTexture2D::CreateTransient(LiveWearWidth, LiveWearHeight, PF_B8G8R8A8, TEXT("T_FM27_LiveMatchWear"));
		if (LiveWearTex)
		{
			LiveWearTex->SRGB = false;
			LiveWearTex->CompressionSettings = TC_Default;
			LiveWearTex->AddressX = TA_Clamp;
			LiveWearTex->AddressY = TA_Clamp;
			LiveWearTex->NeverStream = true;
			LiveWearTex->Filter = TF_Bilinear;
			LiveWearTex->UpdateResource();
		}
	}
	LiveWearPixels.SetNumUninitialized(LiveWearWidth * LiveWearHeight);
	ResetMatchWear();
	BindLiveWearTextureToTurfMids();
}

void AFM27LiveBridgeActor::BindLiveWearTextureToTurfMids()
{
	if (!IsValid(LiveWearTex))
	{
		return;
	}
	if (IsValid(PitchSurfaceMid))
	{
		PitchSurfaceMid->SetTextureParameterValue(TEXT("LiveWearTex"), LiveWearTex);
	}
	if (IsValid(TurfShellsMid))
	{
		TurfShellsMid->SetTextureParameterValue(TEXT("LiveWearTex"), LiveWearTex);
	}
	if (IsValid(TurfClumpMid))
	{
		TurfClumpMid->SetTextureParameterValue(TEXT("LiveWearTex"), LiveWearTex);
	}
}

void AFM27LiveBridgeActor::ResetMatchWear()
{
	if (LiveWearPixels.Num() != LiveWearWidth * LiveWearHeight)
	{
		LiveWearPixels.SetNumUninitialized(LiveWearWidth * LiveWearHeight);
	}
	const FColor Neutral(128, 128, 0, 0);
	for (FColor& Px : LiveWearPixels)
	{
		Px = Neutral;
	}
	LiveWearRelaxCursor = 0;
	UploadLiveWearRows(0, LiveWearHeight - 1);
	BindLiveWearTextureToTurfMids();
	ResetAllPlayerSurfaceState();
	FlushRenderingCommands();
}

void AFM27LiveBridgeActor::FocusTurfClumpsAt(const FVector& WorldPosCm)
{
	UpdateTurfClumpGrid(WorldPosCm, true);
}

void AFM27LiveBridgeActor::StampLiveWearDisc(
	const FVector& WorldPosCm,
	const FVector2D& BendDir,
	float RadiusCm,
	float TrampleStrength,
	float PermanentWearStrength,
	int32& InOutDirtyMinY,
	int32& InOutDirtyMaxY)
{
	if (LiveWearPixels.Num() != LiveWearWidth * LiveWearHeight || RadiusCm <= 0.1f)
	{
		return;
	}
	const double U = (WorldPosCm.X + 5300.0) / 10600.0;
	const double V = (WorldPosCm.Y + 3950.0) / 7900.0;
	if (U < 0.0 || U > 1.0 || V < 0.0 || V > 1.0)
	{
		return;
	}
	const float Cx = static_cast<float>(U * (LiveWearWidth - 1));
	const float Cy = static_cast<float>(V * (LiveWearHeight - 1));
	const float RadX = FMath::Max(1.0f, RadiusCm * (static_cast<float>(LiveWearWidth) / 10600.0f));
	const float RadY = FMath::Max(1.0f, RadiusCm * (static_cast<float>(LiveWearHeight) / 7900.0f));

	const int32 MinX = FMath::Clamp(FMath::FloorToInt(Cx - RadX), 0, LiveWearWidth - 1);
	const int32 MaxX = FMath::Clamp(FMath::CeilToInt(Cx + RadX), 0, LiveWearWidth - 1);
	const int32 MinY = FMath::Clamp(FMath::FloorToInt(Cy - RadY), 0, LiveWearHeight - 1);
	const int32 MaxY = FMath::Clamp(FMath::CeilToInt(Cy + RadY), 0, LiveWearHeight - 1);
	if (MinX > MaxX || MinY > MaxY)
	{
		return;
	}

	const float TargetR = FMath::Clamp(128.0f + BendDir.X * 124.0f, 0.0f, 255.0f);
	const float TargetG = FMath::Clamp(128.0f + BendDir.Y * 124.0f, 0.0f, 255.0f);
	const float InvRadX = 1.0f / RadX;
	const float InvRadY = 1.0f / RadY;

	for (int32 y = MinY; y <= MaxY; ++y)
	{
		const float Dy = (static_cast<float>(y) - Cy) * InvRadY;
		FColor* RowPtr = LiveWearPixels.GetData() + y * LiveWearWidth;
		for (int32 x = MinX; x <= MaxX; ++x)
		{
			const float Dx = (static_cast<float>(x) - Cx) * InvRadX;
			const float D2 = Dx * Dx + Dy * Dy;
			if (D2 >= 1.0f)
			{
				continue;
			}
			const float Falloff = (1.0f - D2) * (1.0f - D2);
			FColor& Px = RowPtr[x];
			const float Blend = FMath::Clamp(Falloff * FMath::Max(TrampleStrength, 0.35f), 0.0f, 0.85f);
			Px.R = static_cast<uint8>(FMath::Clamp(FMath::RoundToInt(FMath::Lerp(static_cast<float>(Px.R), TargetR, Blend)), 0, 255));
			Px.G = static_cast<uint8>(FMath::Clamp(FMath::RoundToInt(FMath::Lerp(static_cast<float>(Px.G), TargetG, Blend)), 0, 255));
			const int32 NewB = FMath::Max(static_cast<int32>(Px.B), FMath::RoundToInt(Falloff * TrampleStrength * 255.0f));
			Px.B = static_cast<uint8>(FMath::Clamp(NewB, 0, 255));
			const int32 NewA = static_cast<int32>(Px.A) + FMath::RoundToInt(Falloff * PermanentWearStrength * 255.0f);
			Px.A = static_cast<uint8>(FMath::Clamp(NewA, 0, 255));
		}
	}
	InOutDirtyMinY = FMath::Min(InOutDirtyMinY, MinY);
	InOutDirtyMaxY = FMath::Max(InOutDirtyMaxY, MaxY);
}

void AFM27LiveBridgeActor::UploadLiveWearRows(int32 MinY, int32 MaxY)
{
	if (!IsValid(LiveWearTex) || LiveWearPixels.Num() != LiveWearWidth * LiveWearHeight)
	{
		return;
	}
	if (!LiveWearTex->GetResource() || !FApp::CanEverRender())
	{
		return;
	}
	MinY = FMath::Clamp(MinY, 0, LiveWearHeight - 1);
	MaxY = FMath::Clamp(MaxY, MinY, LiveWearHeight - 1);
	const int32 RowCount = MaxY - MinY + 1;
	const uint32 RowPitch = static_cast<uint32>(LiveWearWidth * sizeof(FColor));
	const SIZE_T NumBytes = static_cast<SIZE_T>(RowCount) * static_cast<SIZE_T>(RowPitch);
	uint8* CopyBuf = new uint8[NumBytes];
	FMemory::Memcpy(CopyBuf, LiveWearPixels.GetData() + MinY * LiveWearWidth, NumBytes);
	FUpdateTextureRegion2D* Region = new FUpdateTextureRegion2D(0, MinY, 0, 0, LiveWearWidth, RowCount);
	LiveWearTex->UpdateTextureRegions(
		0,
		1,
		Region,
		RowPitch,
		sizeof(FColor),
		CopyBuf,
		[](uint8* SrcData, const FUpdateTextureRegion2D* Regions)
		{
			delete[] SrcData;
			delete Regions;
		});
}

void AFM27LiveBridgeActor::SeedMatchWearForTest(float MatchMinutes)
{
	if (!IsValid(LiveWearTex))
	{
		InitializeLiveWearTexture();
	}
	ResetMatchWear();
	const float Scale = FMath::Clamp(MatchMinutes / 90.0f, 0.0f, 1.25f);
	if (Scale <= 0.001f)
	{
		return;
	}
	const float WearScale = Scale * GetSurfaceWearDurabilityFactor(GetEffectivePitchSurfaceType());
	int32 MinY = LiveWearHeight;
	int32 MaxY = -1;
	FRandomStream Rng(20261213);

	for (int32 Side = -1; Side <= 1; Side += 2)
	{
		const double XSign = static_cast<double>(Side);
		// Heavily chewed 6-yard goalkeeper zone (especially right in front of the goal line)
		for (int32 k = 0; k < 64; ++k)
		{
			const FVector Pos(XSign * (5220.0 - Rng.FRandRange(15.0f, 520.0f)), Rng.FRandRange(-480.0f, 480.0f), 0.0);
			const FVector2D Dir = FVector2D(Rng.FRandRange(-1.0f, 1.0f), Rng.FRandRange(-1.0f, 1.0f)).GetSafeNormal();
			StampLiveWearDisc(Pos, Dir, Rng.FRandRange(24.0f, 54.0f), 0.72f * Scale, 0.28f * WearScale, MinY, MaxY);
		}
		// Scuffed penalty spot and run-up mark
		StampLiveWearDisc(FVector(XSign * 4150.0, 0.0, 0.0), FVector2D(-XSign, 0.0), 48.0f, 0.80f * Scale, 0.75f * WearScale, MinY, MaxY);
	}

	// Midfield & penalty-box boot tracks / running lanes
	for (int32 k = 0; k < 260; ++k)
	{
		const double Px = Rng.FRandRange(-4800.0f, 4800.0f);
		const double Py = Rng.FRandRange(-2800.0f, 2800.0f);
		const FVector2D Dir = FVector2D(Rng.FRandRange(-1.0f, 1.0f), Rng.FRandRange(-0.7f, 0.7f)).GetSafeNormal();
		for (int32 step = 0; step < 5; ++step)
		{
			const FVector P(Px + Dir.X * step * 68.0, Py + Dir.Y * step * 68.0, 0.0);
			StampLiveWearDisc(P, Dir, 24.0f, 0.56f * Scale, 0.11f * WearScale, MinY, MaxY);
		}
	}

	// Organic, slightly curved and patchy slide-tackle skid marks (not straight ruler lines)
	struct FSlideSpec { FVector Start; FVector2D Dir; float Length; float CurveCm; };
	const FSlideSpec Slides[5] = {
		{ FVector(-3685.0, -510.0, 0.0), FVector2D(0.74f, 0.67f), 175.0f,  18.0f },  // crosses (-3600, -430) penalty box line
		{ FVector(-4440.0, -420.0, 0.0), FVector2D(0.84f, 0.54f), 165.0f, -16.0f },  // visible inside Emirates broadcast penalty box
		{ FVector(-3350.0,  280.0, 0.0), FVector2D(-0.75f, 0.66f), 150.0f,  14.0f },
		{ FVector( 3850.0,  420.0, 0.0), FVector2D(-0.84f, -0.54f), 160.0f, -15.0f },
		{ FVector( -420.0, -240.0, 0.0), FVector2D(0.92f, 0.39f), 170.0f,  20.0f }
	};
	for (const FSlideSpec& Sl : Slides)
	{
		const FVector2D Dir = Sl.Dir.GetSafeNormal();
		const FVector2D Perp(-Dir.Y, Dir.X);
		const int32 Steps = 18;
		for (int32 s = 0; s <= Steps; ++s)
		{
			const float T = static_cast<float>(s) / static_cast<float>(Steps);
			// Natural arc + subtle random lateral wobble and patchy intensity breaks
			const float Arc = Sl.CurveCm * 4.0f * T * (1.0f - T) + Rng.FRandRange(-4.5f, 4.5f);
			const float Env = FMath::Sin(T * PI);
			const float Patch = 0.45f + 0.55f * Rng.FRandRange(0.2f, 1.0f);
			const FVector Center(
				Sl.Start.X + Dir.X * Sl.Length * T + Perp.X * Arc,
				Sl.Start.Y + Dir.Y * Sl.Length * T + Perp.Y * Arc,
				0.0);
			const float Sep = Rng.FRandRange(5.0f, 8.0f);
			const FVector G1(Center.X + Perp.X * Sep, Center.Y + Perp.Y * Sep, 0.0);
			const FVector G2(Center.X - Perp.X * Sep, Center.Y - Perp.Y * Sep, 0.0);
			const float Rad = FMath::Lerp(13.0f, 8.5f, T) * Rng.FRandRange(0.85f, 1.18f);
			StampLiveWearDisc(G1, Dir, Rad, 0.92f * Scale * Env, 0.36f * WearScale * Env * Patch, MinY, MaxY);
			if (s > 2 && s < Steps - 1)
			{
				StampLiveWearDisc(G2, Dir, Rad * 0.80f, 0.80f * Scale * Env, 0.24f * WearScale * Env * Patch, MinY, MaxY);
			}
		}
	}

	int32 NonZeroA = 0;
	for (const FColor& Px : LiveWearPixels)
	{
		if (Px.A >= 32)
		{
			++NonZeroA;
		}
	}
	if (MaxY >= MinY)
	{
		UploadLiveWearRows(MinY, MaxY);
		BindLiveWearTextureToTurfMids();
		FlushRenderingCommands();
	}
	UE_LOG(LogTemp, Log, TEXT("[FM27LiveBridge] SeedMatchWearForTest(%.1f min): rows %d..%d, wornPx(A>=32)=%d"), MatchMinutes, MinY, MaxY, NonZeroA);
}

void AFM27LiveBridgeActor::InitializeTurfClumps()
{
	if (!TurfClumpMeshAsset || !TurfClumpBaseMaterial)
	{
		return;
	}
	if (!IsValid(TurfClumpMid))
	{
		TurfClumpMid = UMaterialInstanceDynamic::Create(TurfClumpBaseMaterial, this);
	}
	if (!IsValid(TurfClumpISM))
	{
		TurfClumpISM = NewObject<UInstancedStaticMeshComponent>(this, TEXT("TurfClump3D_ISM"), RF_Transient);
		TurfClumpISM->SetupAttachment(GetRootComponent());
		TurfClumpISM->SetAbsolute(true, true, true);
		TurfClumpISM->SetStaticMesh(TurfClumpMeshAsset);
		if (IsValid(TurfClumpMid))
		{
			TurfClumpISM->SetMaterial(0, TurfClumpMid);
		}
		TurfClumpISM->SetMobility(EComponentMobility::Movable);
		TurfClumpISM->SetCollisionEnabled(ECollisionEnabled::NoCollision);
		TurfClumpISM->SetGenerateOverlapEvents(false);
		TurfClumpISM->SetCastShadow(false);
		TurfClumpISM->bCastDynamicShadow = false;
		TurfClumpISM->bCastStaticShadow = false;
		TurfClumpISM->bCastContactShadow = false;
		TurfClumpISM->bCastFarShadow = false;
		TurfClumpISM->bAffectDistanceFieldLighting = false;
		TurfClumpISM->bReceivesDecals = false;
		TurfClumpISM->bVisibleInRayTracing = false;
		TurfClumpISM->bAffectDynamicIndirectLighting = false;
		TurfClumpISM->bUseAttachParentBound = false;
		TurfClumpISM->bEvaluateWorldPositionOffset = true;
		TurfClumpISM->SetWorldPositionOffsetDisableDistance(3200.0f);
		TurfClumpISM->SetCullDistances(3000, 3500);
		TurfClumpISM->SetVisibility(bEnable3DTurfClumps, false);
		TurfClumpISM->RegisterComponent();
	}
	BindLiveWearTextureToTurfMids();
	UpdateTurfClumpGrid(FVector::ZeroVector, true);
}

FVector AFM27LiveBridgeActor::GetTurfClumpFocusPos() const
{
	if (CameraMode == 2)
	{
		return FreeCamLoc + FreeCamRot.Vector() * 1200.0;
	}
	if (CameraMode == 1 && IsValid(BroadcastCamera))
	{
		return BroadcastCamera->GetActorLocation() + BroadcastCamera->GetActorForwardVector() * 1400.0;
	}
	return bHasSmoothTarget ? SmoothTargetCm : LatestBallPosCm;
}

void AFM27LiveBridgeActor::UpdateTurfClumpGrid(const FVector& FocusPosCm, bool bForceRebuild)
{
	if (!IsValid(TurfClumpISM))
	{
		return;
	}
	const bool bShouldShowClumps = bEnable3DTurfClumps
		&& !bHideDefaultPitchActive
		&& DoesSurfaceHave3DBlades(GetEffectivePitchSurfaceType());
	TurfClumpISM->SetVisibility(bShouldShowClumps, false);
	if (!bShouldShowClumps)
	{
		return;
	}
	static constexpr double CellStepCm = 20.0;
	static constexpr double SnapStepCm = CellStepCm * 8.0; // 160 cm world snap prevents blade swimming
	static constexpr int32 HalfCells = 70;                 // 141 x 141 = ~19,881 clumps (~1.43M 3D blades, ~28m x 28m zone)

	const FVector2D ClampedFocus(
		FMath::Clamp(FocusPosCm.X, -5250.0, 5250.0),
		FMath::Clamp(FocusPosCm.Y, -3400.0, 3400.0));
	const FVector2D SnappedCenter(
		FMath::RoundToDouble(ClampedFocus.X / SnapStepCm) * SnapStepCm,
		FMath::RoundToDouble(ClampedFocus.Y / SnapStepCm) * SnapStepCm);

	if (!bForceRebuild && bTurfClumpsPopulated && FVector2D::DistSquared(SnappedCenter, LastTurfClumpCenterCm) < (640.0 * 640.0))
	{
		return;
	}

	const int32 BaseCellX = FMath::RoundToInt(SnappedCenter.X / CellStepCm);
	const int32 BaseCellY = FMath::RoundToInt(SnappedCenter.Y / CellStepCm);

	TArray<FTransform> Transforms;
	Transforms.Reserve((HalfCells * 2 + 1) * (HalfCells * 2 + 1));

	auto HashCell = [](int32 X, int32 Y, uint32 Salt) -> float
	{
		uint32 H = static_cast<uint32>(X * 374761393) ^ static_cast<uint32>(Y * 668265263) ^ Salt;
		H = (H ^ (H >> 13)) * 1274126177u;
		H ^= (H >> 16);
		return static_cast<float>(H & 0x00FFFFFFu) / 16777216.0f;
	};

	for (int32 dy = -HalfCells; dy <= HalfCells; ++dy)
	{
		const int32 Gy = BaseCellY + dy;
		const double BaseY = static_cast<double>(Gy) * CellStepCm;
		if (BaseY < -3580.0 || BaseY > 3580.0)
		{
			continue;
		}
		for (int32 dx = -HalfCells; dx <= HalfCells; ++dx)
		{
			const int32 Gx = BaseCellX + dx;
			const double BaseX = static_cast<double>(Gx) * CellStepCm;
			if (BaseX < -5420.0 || BaseX > 5420.0)
			{
				continue;
			}
			const double Jx = (HashCell(Gx, Gy, 0x9E3779B9u) - 0.5) * 12.0;
			const double Jy = (HashCell(Gx, Gy, 0x85EBCA6Bu) - 0.5) * 12.0;
			const double YawDeg = HashCell(Gx, Gy, 0xC2B2AE35u) * 360.0;
			const double ScaleXY = 0.92 + HashCell(Gx, Gy, 0x27D4EB2Fu) * 0.28;
			const double ScaleZ = 0.86 + HashCell(Gx, Gy, 0x165667B1u) * 0.34;
			Transforms.Emplace(
				FRotator(0.0, YawDeg, 0.0),
				FVector(BaseX + Jx, BaseY + Jy, 0.0),
				FVector(ScaleXY, ScaleXY, ScaleZ));
		}
	}

	TurfClumpISM->ClearInstances();
	if (Transforms.Num() > 0)
	{
		TurfClumpISM->AddInstances(Transforms, false, true);
	}
	LastTurfClumpCenterCm = SnappedCenter;
	bTurfClumpsPopulated = true;
}

int32 AFM27LiveBridgeActor::GetEffectivePitchSurfaceType() const
{
	if (PitchSurfaceOverride >= 1 && PitchSurfaceOverride <= 8)
	{
		return PitchSurfaceOverride;
	}
	return 1; // Grass default until LiveBridge v3 streams SI.Match.PitchSetupInfo.pitchType
}

float AFM27LiveBridgeActor::GetEffectivePitchConditionRating() const
{
	if (PitchConditionOverride >= 0.0f)
	{
		return FMath::Clamp(PitchConditionOverride, 0.0f, 200.0f);
	}
	const float Durability = GetSurfaceWearDurabilityFactor(GetEffectivePitchSurfaceType());
	const float MatchDeg = FMath::Clamp(LastMatchClockMinutes, 0.0f, 120.0f) * 0.22f * Durability;
	return FMath::Clamp(190.0f - MatchDeg, 0.0f, 200.0f);
}

float AFM27LiveBridgeActor::GetSurfaceWearDurabilityFactor(int32 SurfaceType)
{
	switch (SurfaceType)
	{
	case 2: return 0.22f; // 3G SyntheticSoftType
	case 3: return 0.18f; // 4G SyntheticHardType
	case 4: return 0.88f; // GravelClaySand
	case 5: return 0.80f; // Gravel
	case 6: return 0.90f; // Clay
	case 7: return 1.00f; // Sand
	case 8: return 0.34f; // Hybrid GrassSyntheticMix
	case 1:
	default: return 1.00f; // Natural Grass
	}
}

float AFM27LiveBridgeActor::GetSurfaceShellHeightScale(int32 SurfaceType)
{
	if (SurfaceType >= 4 && SurfaceType <= 7)
	{
		return 0.0f; // Non-grass mineral surfaces have no grass shells
	}
	if (SurfaceType == 3)
	{
		return 0.45f; // 4G SyntheticHardType short flat carpet
	}
	return 1.0f; // Grass, 3G, Hybrid
}

bool AFM27LiveBridgeActor::DoesSurfaceHave3DBlades(int32 SurfaceType)
{
	return SurfaceType == 1 || SurfaceType == 2 || SurfaceType == 8;
}

float AFM27LiveBridgeActor::NextDebrisRand01()
{
	uint32 X = DebrisRngState;
	X ^= X << 13;
	X ^= X >> 17;
	X ^= X << 5;
	DebrisRngState = (X == 0u) ? 0x20261214u : X;
	return static_cast<float>(DebrisRngState & 0x00FFFFFFu) / 16777216.0f;
}

void AFM27LiveBridgeActor::ApplyPitchSurfaceAndCondition()
{
	const int32 EffSurface = GetEffectivePitchSurfaceType();
	const float EffCondNorm = FMath::Clamp(GetEffectivePitchConditionRating() / 200.0f, 0.0f, 1.0f);
	auto PushOne = [&](UMaterialInstanceDynamic* Mid)
	{
		if (!IsValid(Mid))
		{
			return;
		}
		Mid->SetScalarParameterValue(TEXT("PitchSurfaceType"), static_cast<float>(EffSurface));
		Mid->SetScalarParameterValue(TEXT("PitchCondition"), EffCondNorm);
	};
	PushOne(PitchSurfaceMid);
	PushOne(TurfShellsMid);
	PushOne(TurfClumpMid);
	for (UMaterialInstanceDynamic* KitMid : KitShirtMats)
	{
		if (IsValid(KitMid))
		{
			KitMid->SetScalarParameterValue(TEXT("PitchSurfaceType"), static_cast<float>(EffSurface));
			KitMid->SetScalarParameterValue(TEXT("WeatherWetness"), LastEffectiveWetness);
		}
	}
	for (UMaterialInstanceDynamic* KitMid : KitShortsMats)
	{
		if (IsValid(KitMid))
		{
			KitMid->SetScalarParameterValue(TEXT("PitchSurfaceType"), static_cast<float>(EffSurface));
			KitMid->SetScalarParameterValue(TEXT("WeatherWetness"), LastEffectiveWetness);
		}
	}
	if (IsValid(PlayerBootsMid))
	{
		PlayerBootsMid->SetScalarParameterValue(TEXT("PitchSurfaceType"), static_cast<float>(EffSurface));
		PlayerBootsMid->SetScalarParameterValue(TEXT("WeatherWetness"), LastEffectiveWetness);
	}

	const float ShellZ = GetSurfaceShellHeightScale(EffSurface);
	const bool bShowShells = !bHideDefaultPitchActive && (ShellZ > 0.01f);
	if (IsValid(TurfShellsActor))
	{
		SetActorTreeHidden(TurfShellsActor, !bShowShells);
		if (bShowShells)
		{
			FVector CurScale = TurfShellsActor->GetActorScale3D();
			const float BaseZ = bInitialTurfShellsCached ? FMath::Max(static_cast<float>(InitialTurfShellsScale.Z), 0.1f) : 1.0f;
			CurScale.Z = static_cast<double>(BaseZ * ShellZ);
			TurfShellsActor->SetActorScale3D(CurScale);
		}
	}
	const bool bShowClumps = bEnable3DTurfClumps && !bHideDefaultPitchActive && DoesSurfaceHave3DBlades(EffSurface);
	if (IsValid(TurfClumpISM))
	{
		TurfClumpISM->SetVisibility(bShowClumps, false);
		if (bShowClumps && !bTurfClumpsPopulated)
		{
			UpdateTurfClumpGrid(GetTurfClumpFocusPos(), true);
		}
	}
}

void AFM27LiveBridgeActor::SetPitchSurfaceType(int32 SurfaceType)
{
	PitchSurfaceOverride = FMath::Clamp(SurfaceType, 0, 8);
	ApplyPitchSurfaceAndCondition();
	if (DoesSurfaceHave3DBlades(GetEffectivePitchSurfaceType()))
	{
		UpdateTurfClumpGrid(GetTurfClumpFocusPos(), false);
	}
	UE_LOG(LogTemp, Log, TEXT("[FM27LiveBridge] SetPitchSurfaceType(%d) -> effective=%d"), SurfaceType, GetEffectivePitchSurfaceType());
}

void AFM27LiveBridgeActor::SetPitchConditionRating(float Rating0To200)
{
	PitchConditionOverride = (Rating0To200 < 0.0f) ? -1.0f : FMath::Clamp(Rating0To200, 0.0f, 200.0f);
	ApplyPitchSurfaceAndCondition();
	UE_LOG(LogTemp, Log, TEXT("[FM27LiveBridge] SetPitchConditionRating(%.1f) -> effective=%.1f"), Rating0To200, GetEffectivePitchConditionRating());
}

void AFM27LiveBridgeActor::InitializeTurfDebris()
{
	if (TurfDebrisMeshAsset && TurfDebrisBaseMaterial && !IsValid(TurfDebrisISM))
	{
		TurfDebrisISM = NewObject<UInstancedStaticMeshComponent>(this, TEXT("TurfDebris_ISM"), RF_Transient);
		TurfDebrisISM->SetupAttachment(GetRootComponent());
		TurfDebrisISM->SetAbsolute(true, true, true);
		TurfDebrisISM->SetStaticMesh(TurfDebrisMeshAsset);
		TurfDebrisISM->SetMaterial(0, TurfDebrisBaseMaterial);
		TurfDebrisISM->SetNumCustomDataFloats(4);
		TurfDebrisISM->SetMobility(EComponentMobility::Movable);
		TurfDebrisISM->SetCollisionEnabled(ECollisionEnabled::NoCollision);
		TurfDebrisISM->SetGenerateOverlapEvents(false);
		TurfDebrisISM->SetCastShadow(false);
		TurfDebrisISM->bCastDynamicShadow = false;
		TurfDebrisISM->bCastStaticShadow = false;
		TurfDebrisISM->bCastContactShadow = false;
		TurfDebrisISM->bCastFarShadow = false;
		TurfDebrisISM->bAffectDistanceFieldLighting = false;
		TurfDebrisISM->bReceivesDecals = false;
		TurfDebrisISM->bVisibleInRayTracing = false;
		TurfDebrisISM->bAffectDynamicIndirectLighting = false;
		TurfDebrisISM->bUseAttachParentBound = false;
		TurfDebrisISM->SetBoundsScale(80.0f);
		TurfDebrisISM->SetVisibility(false, false);
		TurfDebrisISM->RegisterComponent();
		TurfDebrisParticles.Reset();
		bTurfDebrisHadInstances = false;
	}
	if (WeatherParticleMeshAsset && TurfMistBaseMaterial && !IsValid(TurfMistISM))
	{
		TurfMistISM = NewObject<UInstancedStaticMeshComponent>(this, TEXT("TurfMist_ISM"), RF_Transient);
		TurfMistISM->SetupAttachment(GetRootComponent());
		TurfMistISM->SetAbsolute(true, true, true);
		TurfMistISM->SetStaticMesh(WeatherParticleMeshAsset);
		TurfMistISM->SetMaterial(0, TurfMistBaseMaterial);
		TurfMistISM->SetNumCustomDataFloats(4);
		TurfMistISM->SetMobility(EComponentMobility::Movable);
		TurfMistISM->SetCollisionEnabled(ECollisionEnabled::NoCollision);
		TurfMistISM->SetGenerateOverlapEvents(false);
		TurfMistISM->SetCastShadow(false);
		TurfMistISM->bCastDynamicShadow = false;
		TurfMistISM->bCastStaticShadow = false;
		TurfMistISM->bCastContactShadow = false;
		TurfMistISM->bCastFarShadow = false;
		TurfMistISM->bAffectDistanceFieldLighting = false;
		TurfMistISM->bReceivesDecals = false;
		TurfMistISM->bVisibleInRayTracing = false;
		TurfMistISM->bAffectDynamicIndirectLighting = false;
		TurfMistISM->bUseAttachParentBound = false;
		TurfMistISM->SetBoundsScale(80.0f);
		TurfMistISM->SetVisibility(false, false);
		TurfMistISM->RegisterComponent();
		TurfMistParticles.Reset();
		bTurfMistHadInstances = false;
	}
}

void AFM27LiveBridgeActor::ClearTurfDebris()
{
	TurfDebrisParticles.Reset();
	TurfMistParticles.Reset();
	if (IsValid(TurfDebrisISM))
	{
		if (bTurfDebrisHadInstances || TurfDebrisISM->GetInstanceCount() > 0)
		{
			TurfDebrisISM->ClearInstances();
			TurfDebrisISM->MarkRenderStateDirty();
		}
		TurfDebrisISM->SetVisibility(false, false);
	}
	if (IsValid(TurfMistISM))
	{
		if (bTurfMistHadInstances || TurfMistISM->GetInstanceCount() > 0)
		{
			TurfMistISM->ClearInstances();
			TurfMistISM->MarkRenderStateDirty();
		}
		TurfMistISM->SetVisibility(false, false);
	}
	bTurfDebrisHadInstances = false;
	bTurfMistHadInstances = false;
}

void AFM27LiveBridgeActor::EmitReactiveDebrisBurst(
	const FVector& WorldPosCm,
	const FVector& DirCm,
	int32 BurstKind,
	int32 Count,
	float SpeedScale,
	bool bPreStepForSnapshot,
	bool bStampScar,
	int32* InOutDirtyMinY,
	int32* InOutDirtyMaxY)
{
	if (!bEnableTurfDebris || Count <= 0)
	{
		return;
	}
	if (!IsValid(TurfDebrisISM) || !IsValid(TurfMistISM))
	{
		InitializeTurfDebris();
		if (!IsValid(TurfDebrisISM))
		{
			return;
		}
	}

	const int32 EffSurface = GetEffectivePitchSurfaceType();
	int32 ResolvedKind = BurstKind;
	if (ResolvedKind <= 0)
	{
		if (EffSurface >= 4 && EffSurface <= 7)
		{
			ResolvedKind = 4;
		}
		else if (EffSurface == 2)
		{
			ResolvedKind = (LastEffectiveWetness > 0.65f) ? 2 : 3;
		}
		else if (LastEffectiveWetness > 0.55f)
		{
			ResolvedKind = 2;
		}
		else
		{
			ResolvedKind = 1;
		}
	}

	FVector2D Fwd2D(DirCm.X, DirCm.Y);
	if (Fwd2D.SizeSquared() < 1e-4)
	{
		Fwd2D = FVector2D(1.0, 0.0);
	}
	else
	{
		Fwd2D.Normalize();
	}
	const FVector2D Right2D(-Fwd2D.Y, Fwd2D.X);

	if (bStampScar && bEnableLiveMatchWear)
	{
		int32 LocalMinY = LiveWearHeight;
		int32 LocalMaxY = -1;
		int32& MinYRef = InOutDirtyMinY ? *InOutDirtyMinY : LocalMinY;
		int32& MaxYRef = InOutDirtyMaxY ? *InOutDirtyMaxY : LocalMaxY;
		const float ScarWear = (ResolvedKind == 1) ? 0.62f : ((ResolvedKind == 4) ? 0.52f : 0.28f);
		for (int32 s = 0; s < 14; ++s)
		{
			const float T = static_cast<float>(s) / 13.0f;
			// Slide scar leads directly INTO WorldPosCm where the rooster-tail erupts
			const float BackDist = (T - 1.0f) * 125.0f;
			const float Arc = FMath::Sin(T * PI) * 9.0f;
			const FVector ScarPos(
				WorldPosCm.X + Fwd2D.X * BackDist + Right2D.X * Arc,
				WorldPosCm.Y + Fwd2D.Y * BackDist + Right2D.Y * Arc,
				0.0);
			const float Env = 0.50f + 0.50f * FMath::Sin(T * PI);
			StampLiveWearDisc(ScarPos, Fwd2D, FMath::Lerp(13.0f, 8.5f, T), 0.94f * Env, ScarWear * Env, MinYRef, MaxYRef);
		}
		if (!InOutDirtyMinY && LocalMaxY >= LocalMinY)
		{
			UploadLiveWearRows(LocalMinY, LocalMaxY);
			BindLiveWearTextureToTurfMids();
		}
	}

	auto PreStepParticle = [this](FFM27DebrisParticle& P, float MinT, float MaxT)
	{
		const float StepT = FMath::Lerp(MinT, MaxT, NextDebrisRand01());
		const int32 SubSteps = 6;
		const float SubDt = StepT / static_cast<float>(SubSteps);
		for (int32 st = 0; st < SubSteps; ++st)
		{
			const float Damp = FMath::Exp(-P.Drag * SubDt);
			P.Vel.X *= Damp;
			P.Vel.Y *= Damp;
			P.Vel.Z += P.GravityZ * SubDt;
			P.Pos += P.Vel * SubDt;
			if (P.Pos.Z < 1.0)
			{
				P.Pos.Z = 1.0;
				P.Vel.Z = FMath::Abs(P.Vel.Z) * P.Bounce;
			}
			P.Rot += FRotator(P.AngVelDeg.X * SubDt, P.AngVelDeg.Y * SubDt, P.AngVelDeg.Z * SubDt);
			P.Life += SubDt;
		}
	};

	const int32 SolidCount = FMath::Clamp(Count, 1, 110);
	const int32 Overflow = (TurfDebrisParticles.Num() + SolidCount) - MaxTurfDebrisParticles;
	if (Overflow > 0)
	{
		TurfDebrisParticles.RemoveAt(0, FMath::Min(Overflow, TurfDebrisParticles.Num()), EAllowShrinking::No);
	}

	// Mineral palette calibrated to Wikimedia Commons real-photo references (Ascheplatz dusty brick-clay, gravel, sand)
	FLinearColor MineralCol(0.245f, 0.115f, 0.082f, 1.0f); // Dusty brick-terracotta Clay default
	if (EffSurface == 5)
	{
		MineralCol = FLinearColor(0.21f, 0.205f, 0.195f, 1.0f); // Gravel stone dust
	}
	else if (EffSurface == 7)
	{
		MineralCol = FLinearColor(0.35f, 0.27f, 0.16f, 1.0f);   // Warm natural sand
	}
	else if (EffSurface == 4)
	{
		MineralCol = FLinearColor(0.24f, 0.165f, 0.105f, 1.0f); // Mixed ochre dirt
	}

	// 1. Spawn realistic real-world scale micro-granules / shredded grass blades in a tight low rooster-tail
	const bool bElevatedSource = (WorldPosCm.Z > 15.0);
	for (int32 k = 0; k < SolidCount; ++k)
	{
		FFM27DebrisParticle P;
		const float R0 = NextDebrisRand01();
		const float R1 = NextDebrisRand01();
		const float R2 = NextDebrisRand01();
		const float R3 = NextDebrisRand01();
		const float R4 = NextDebrisRand01();

		const float AlongSpread = bElevatedSource ? ((R0 - 0.5f) * 24.0f) : FMath::Lerp(-32.0f, 14.0f, R0);
		const float LatSpread = (R1 - 0.5f) * 20.0f;
		const double SpawnZ = bElevatedSource ? (WorldPosCm.Z + (R2 - 0.5) * 10.0) : (1.2 + R2 * 2.5);
		P.Pos = FVector(
			WorldPosCm.X + Fwd2D.X * AlongSpread + Right2D.X * LatSpread,
			WorldPosCm.Y + Fwd2D.Y * AlongSpread + Right2D.Y * LatSpread,
			SpawnZ);

		// Tight directional forward-and-up rooster-tail (or outward-and-down cascade for elevated crossbar/post strikes)
		const float FwdSpd = (bElevatedSource ? FMath::Lerp(35.0f, 145.0f, R2) : FMath::Lerp(145.0f, 320.0f, R2)) * SpeedScale;
		const float LatSpd = (R3 - 0.5f) * 115.0f * SpeedScale;
		float UpSpd = bElevatedSource
			? (static_cast<float>(DirCm.Z) * 120.0f + FMath::Lerp(-75.0f, 95.0f, R4)) * SpeedScale
			: FMath::Lerp(75.0f, 195.0f, R4 * R4) * SpeedScale;

		P.Rot = FRotator(R0 * 360.0, R1 * 360.0, R2 * 360.0);
		P.AngVelDeg = FVector((R1 - 0.5f) * 760.0, (R2 - 0.5f) * 760.0, (R3 - 0.5f) * 760.0);
		P.Life = 0.0f;
		P.GravityZ = -980.0f;
		P.Drag = 1.6f;
		P.Bounce = 0.22f;

		if (ResolvedKind == 1)
		{
			// Grass / Hybrid slide: fine dark soil crumbs (0.5..1.3 cm) + 42% thin shredded grass blades
			const bool bGrassBlade = (R0 > 0.58f);
			if (bGrassBlade)
			{
				const float S = FMath::Lerp(0.32f, 0.62f, R3);
				P.BaseScale = FVector(S * 2.1, S * 0.24, S * 0.14);
				P.CustomData[0] = FMath::Lerp(0.036f, 0.068f, R4);
				P.CustomData[1] = FMath::Lerp(0.085f, 0.138f, R4);
				P.CustomData[2] = FMath::Lerp(0.018f, 0.032f, R4);
				P.CustomData[3] = 0.60f;
				P.Drag = 3.0f;
				P.MaxLife = FMath::Lerp(0.45f, 0.80f, R1);
			}
			else
			{
				const float S = FMath::Lerp(0.20f, 0.48f, R3);
				P.BaseScale = FVector(S * FMath::Lerp(0.85f, 1.28f, R1), S, S * FMath::Lerp(0.65f, 1.05f, R2));
				const float WetDark = FMath::Lerp(1.0f, 0.58f, LastEffectiveWetness);
				P.CustomData[0] = FMath::Lerp(0.036f, 0.064f, R4) * WetDark;
				P.CustomData[1] = FMath::Lerp(0.025f, 0.045f, R4) * WetDark;
				P.CustomData[2] = FMath::Lerp(0.014f, 0.026f, R4) * WetDark;
				P.CustomData[3] = FMath::Lerp(0.88f, 0.28f, LastEffectiveWetness);
				P.MaxLife = FMath::Lerp(0.48f, 0.82f, R1);
			}
		}
		else if (ResolvedKind == 2)
		{
			// Rain / puddle splash: fine glistening droplets (100% pure water drops for elevated crossbar/post shake-off)
			const bool bWaterDrop = bElevatedSource || (R0 < 0.72f);
			if (!bElevatedSource)
			{
				UpSpd = FMath::Lerp(95.0f, 235.0f, R4) * SpeedScale;
			}
			if (bWaterDrop)
			{
				const float S = bElevatedSource ? FMath::Lerp(0.32f, 0.58f, R3) : FMath::Lerp(0.13f, 0.27f, R3);
				P.BaseScale = FVector(S * 1.85, S * 0.65, S * 0.65);
				P.CustomData[0] = FMath::Lerp(0.72f, 0.88f, R4);
				P.CustomData[1] = FMath::Lerp(0.79f, 0.92f, R4);
				P.CustomData[2] = FMath::Lerp(0.84f, 0.96f, R4);
				P.CustomData[3] = 0.04f;
				P.Drag = 1.9f;
				P.Bounce = 0.05f;
				P.MaxLife = FMath::Lerp(0.36f, 0.62f, R1);
			}
			else
			{
				const float S = FMath::Lerp(0.16f, 0.34f, R3);
				P.BaseScale = FVector(S, S * 0.90, S * 0.75);
				P.CustomData[0] = 0.024f;
				P.CustomData[1] = 0.018f;
				P.CustomData[2] = 0.011f;
				P.CustomData[3] = 0.22f;
				P.MaxLife = FMath::Lerp(0.42f, 0.70f, R1);
			}
		}
		else if (ResolvedKind == 3)
		{
			// 3G black SBR rubber-crumb granules (0.4..0.9 cm crisp dark pellets matching real turf reference)
			const bool bCrumb = (R0 < 0.86f);
			UpSpd = FMath::Lerp(80.0f, 185.0f, R4) * SpeedScale;
			if (bCrumb)
			{
				const float S = FMath::Lerp(0.15f, 0.34f, R3);
				P.BaseScale = FVector(S, S * 0.92, S * 0.78);
				P.CustomData[0] = FMath::Lerp(0.012f, 0.022f, R4);
				P.CustomData[1] = FMath::Lerp(0.013f, 0.023f, R4);
				P.CustomData[2] = FMath::Lerp(0.015f, 0.026f, R4);
				P.CustomData[3] = 0.66f;
				P.Bounce = 0.44f;
				P.MaxLife = FMath::Lerp(0.48f, 0.80f, R1);
			}
			else
			{
				const float S = FMath::Lerp(0.24f, 0.45f, R3);
				P.BaseScale = FVector(S * 2.0, S * 0.22, S * 0.14);
				P.CustomData[0] = 0.028f;
				P.CustomData[1] = 0.118f;
				P.CustomData[2] = 0.032f;
				P.CustomData[3] = 0.48f;
				P.MaxLife = FMath::Lerp(0.40f, 0.68f, R1);
			}
		}
		else
		{
			// Non-grass crisp fine mineral grit grains ONLY (0.4..0.85 cm); dust clouds live in TurfMistISM!
			const float WetDark = FMath::Lerp(1.0f, 0.58f, LastEffectiveWetness);
			const float S = FMath::Lerp(0.14f, 0.32f, R3);
			P.BaseScale = FVector(S, S * 0.90, S * 0.75);
			const float Tone = FMath::Lerp(0.78f, 1.18f, R4) * WetDark;
			P.CustomData[0] = FMath::Clamp(MineralCol.R * Tone, 0.01f, 0.95f);
			P.CustomData[1] = FMath::Clamp(MineralCol.G * Tone, 0.01f, 0.95f);
			P.CustomData[2] = FMath::Clamp(MineralCol.B * Tone, 0.01f, 0.95f);
			P.CustomData[3] = FMath::Lerp(0.92f, 0.30f, LastEffectiveWetness);
			P.MaxLife = FMath::Lerp(0.42f, 0.74f, R1);
		}

		P.Vel = FVector(
			Fwd2D.X * FwdSpd + Right2D.X * LatSpd,
			Fwd2D.Y * FwdSpd + Right2D.Y * LatSpd,
			UpSpd);
		if (ResolvedKind == 2)
		{
			P.Rot = P.Vel.Rotation();
			P.AngVelDeg = FVector::ZeroVector;
		}
		if (bPreStepForSnapshot)
		{
			PreStepParticle(P, 0.03f, 0.22f);
		}
		TurfDebrisParticles.Add(P);
	}

	// 2. Spawn soft translucent mist / water-spray / mineral dust puffs in TurfMistISM (zero opaque "rocks")
	if (IsValid(TurfMistISM))
	{
		int32 MistCount = 0;
		if (ResolvedKind == 1)      { MistCount = FMath::Clamp(Count / 4, 6, 18); }
		else if (ResolvedKind == 2) { MistCount = FMath::Clamp(Count / 2, 14, 34); }
		else if (ResolvedKind == 3) { MistCount = FMath::Clamp(Count / 8, 4, 10); }
		else                        { MistCount = FMath::Clamp((Count * 3) / 5, 16, 40); }

		const int32 MistOverflow = (TurfMistParticles.Num() + MistCount) - MaxTurfMistParticles;
		if (MistOverflow > 0)
		{
			TurfMistParticles.RemoveAt(0, FMath::Min(MistOverflow, TurfMistParticles.Num()), EAllowShrinking::No);
		}

		for (int32 m = 0; m < MistCount; ++m)
		{
			FFM27DebrisParticle M;
			const float R0 = NextDebrisRand01();
			const float R1 = NextDebrisRand01();
			const float R2 = NextDebrisRand01();
			const float R3 = NextDebrisRand01();
			const float R4 = NextDebrisRand01();

			const float Along = bElevatedSource ? ((R0 - 0.5f) * 28.0f) : FMath::Lerp(-55.0f, 18.0f, R0);
			const float Lat = (R1 - 0.5f) * 26.0f;
			const double MistSpawnZ = bElevatedSource ? (WorldPosCm.Z + (R2 - 0.5) * 14.0) : (4.0 + R2 * 8.0);
			M.Pos = FVector(
				WorldPosCm.X + Fwd2D.X * Along + Right2D.X * Lat,
				WorldPosCm.Y + Fwd2D.Y * Along + Right2D.Y * Lat,
				MistSpawnZ);
			M.Rot = FRotator((R0 - 0.5f) * 24.0, R1 * 360.0, (R2 - 0.5f) * 24.0);
			M.AngVelDeg = FVector(0.0, (R3 - 0.5f) * 65.0, 0.0);
			M.Life = 0.0f;
			M.Bounce = 0.0f;

			if (ResolvedKind == 2)
			{
				// Translucent misty water spray plume (glinting off wet grass or cascading off struck crossbar/post)
				const float Dia = bElevatedSource ? FMath::Lerp(22.0f, 44.0f, R3) : FMath::Lerp(14.0f, 30.0f, R3);
				M.BaseScale = FVector(Dia * 1.15, Dia * 1.15, Dia * 0.90);
				M.ExpandRate = 0.85f;
				M.GravityZ = bElevatedSource ? -420.0f : -260.0f;
				M.Drag = 2.6f;
				M.MaxLife = FMath::Lerp(0.45f, 0.82f, R1);
				const float Tint = FMath::Lerp(0.80f, 0.96f, R4);
				M.CustomData[0] = Tint * 0.92f;
				M.CustomData[1] = Tint * 0.96f;
				M.CustomData[2] = Tint;
				M.CustomData[3] = bElevatedSource ? FMath::Lerp(0.38f, 0.62f, R2) : FMath::Lerp(0.24f, 0.44f, R2);
				M.Vel = FVector(
					Fwd2D.X * (bElevatedSource ? FMath::Lerp(30.0f, 120.0f, R2) : FMath::Lerp(110.0f, 240.0f, R2)) * SpeedScale + Right2D.X * (R3 - 0.5f) * 110.0f,
					Fwd2D.Y * (bElevatedSource ? FMath::Lerp(30.0f, 120.0f, R2) : FMath::Lerp(110.0f, 240.0f, R2)) * SpeedScale + Right2D.Y * (R3 - 0.5f) * 110.0f,
					(bElevatedSource ? FMath::Lerp(-65.0f, 55.0f, R4) : FMath::Lerp(65.0f, 165.0f, R4)) * SpeedScale);
			}
			else if (ResolvedKind == 4)
			{
				// Billowing terracotta / grey / golden mineral dust cloud (soft translucent smoke, zero rocks!)
				const float Dia = FMath::Lerp(18.0f, 42.0f, R3);
				M.BaseScale = FVector(Dia * 1.25, Dia * 1.25, Dia * 0.82);
				M.ExpandRate = 0.95f;
				M.GravityZ = -95.0f;
				M.Drag = 3.4f;
				M.MaxLife = FMath::Lerp(0.75f, 1.20f, R1);
				const float Lift = FMath::Lerp(1.15f, 1.42f, R4) * FMath::Lerp(1.0f, 0.62f, LastEffectiveWetness);
				M.CustomData[0] = FMath::Clamp(MineralCol.R * Lift, 0.04f, 0.90f);
				M.CustomData[1] = FMath::Clamp(MineralCol.G * Lift, 0.04f, 0.90f);
				M.CustomData[2] = FMath::Clamp(MineralCol.B * Lift, 0.04f, 0.90f);
				M.CustomData[3] = FMath::Lerp(0.26f, 0.50f, R2) * FMath::Lerp(1.0f, 0.35f, LastEffectiveWetness);
				M.Vel = FVector(
					Fwd2D.X * FMath::Lerp(80.0f, 190.0f, R2) * SpeedScale + Right2D.X * (R3 - 0.5f) * 95.0f,
					Fwd2D.Y * FMath::Lerp(80.0f, 190.0f, R2) * SpeedScale + Right2D.Y * (R3 - 0.5f) * 95.0f,
					FMath::Lerp(48.0f, 118.0f, R4) * SpeedScale);
			}
			else if (ResolvedKind == 3)
			{
				// Subtle dark rubber-crumb dust haze near turf roots
				const float Dia = FMath::Lerp(11.0f, 20.0f, R3);
				M.BaseScale = FVector(Dia, Dia, Dia * 0.72);
				M.ExpandRate = 0.55f;
				M.GravityZ = -180.0f;
				M.Drag = 3.2f;
				M.MaxLife = FMath::Lerp(0.45f, 0.75f, R1);
				M.CustomData[0] = 0.055f;
				M.CustomData[1] = 0.058f;
				M.CustomData[2] = 0.062f;
				M.CustomData[3] = FMath::Lerp(0.14f, 0.24f, R2);
				M.Vel = FVector(
					Fwd2D.X * FMath::Lerp(75.0f, 155.0f, R2) * SpeedScale + Right2D.X * (R3 - 0.5f) * 70.0f,
					Fwd2D.Y * FMath::Lerp(75.0f, 155.0f, R2) * SpeedScale + Right2D.Y * (R3 - 0.5f) * 70.0f,
					FMath::Lerp(35.0f, 88.0f, R4) * SpeedScale);
			}
			else
			{
				// Grass slide: subtle low earthy mist / damp soil haze right above the gouged scar
				const float Dia = FMath::Lerp(13.0f, 25.0f, R3);
				M.BaseScale = FVector(Dia * 1.15, Dia * 1.15, Dia * 0.76);
				M.ExpandRate = 0.70f;
				M.GravityZ = -160.0f;
				M.Drag = 3.2f;
				M.MaxLife = FMath::Lerp(0.50f, 0.85f, R1);
				M.CustomData[0] = FMath::Lerp(0.12f, 0.17f, R4);
				M.CustomData[1] = FMath::Lerp(0.095f, 0.135f, R4);
				M.CustomData[2] = FMath::Lerp(0.060f, 0.088f, R4);
				M.CustomData[3] = FMath::Lerp(0.18f, 0.30f, R2);
				M.Vel = FVector(
					Fwd2D.X * FMath::Lerp(80.0f, 175.0f, R2) * SpeedScale + Right2D.X * (R3 - 0.5f) * 80.0f,
					Fwd2D.Y * FMath::Lerp(80.0f, 175.0f, R2) * SpeedScale + Right2D.Y * (R3 - 0.5f) * 80.0f,
					FMath::Lerp(38.0f, 96.0f, R4) * SpeedScale);
			}

			if (bPreStepForSnapshot)
			{
				PreStepParticle(M, 0.06f, 0.30f);
			}
			TurfMistParticles.Add(M);
		}
	}

	if (bPreStepForSnapshot)
	{
		UploadTurfDebrisInstances();
		FlushRenderingCommands();
	}
}

void AFM27LiveBridgeActor::TriggerReactiveDebrisBurstForTest(const FVector& WorldPosCm, const FVector& DirCm, int32 BurstKind, int32 Count)
{
	EmitReactiveDebrisBurst(WorldPosCm, DirCm, BurstKind, Count, 1.0f, true, true);
	UE_LOG(LogTemp, Log, TEXT("[FM27LiveBridge] TriggerReactiveDebrisBurstForTest(kind=%d, count=%d, solid=%d, mist=%d)"),
		BurstKind, Count, TurfDebrisParticles.Num(), TurfMistParticles.Num());
}

void AFM27LiveBridgeActor::UpdateTurfDebris(float DeltaTime)
{
	if (!IsValid(TurfDebrisISM) && !IsValid(TurfMistISM))
	{
		return;
	}
	const float Dt = FMath::Clamp(DeltaTime, 0.001f, 0.05f);
	if (TurfDebrisParticles.Num() == 0 && TurfMistParticles.Num() == 0)
	{
		if (bTurfDebrisHadInstances || bTurfMistHadInstances)
		{
			UploadTurfDebrisInstances();
		}
		return;
	}

	auto StepPool = [Dt](TArray<FFM27DebrisParticle>& Pool)
	{
		for (int32 i = Pool.Num() - 1; i >= 0; --i)
		{
			FFM27DebrisParticle& P = Pool[i];
			P.Life += Dt;
			if (P.Life >= P.MaxLife)
			{
				Pool.RemoveAtSwap(i, 1, EAllowShrinking::No);
				continue;
			}
			const float Damp = FMath::Exp(-P.Drag * Dt);
			P.Vel.X *= Damp;
			P.Vel.Y *= Damp;
			P.Vel.Z += P.GravityZ * Dt;
			P.Pos += P.Vel * Dt;
			if (P.Pos.Z < 1.0)
			{
				P.Pos.Z = 1.0;
				if (P.Vel.Z < -35.0 && P.Bounce > 0.01f)
				{
					P.Vel.Z = -P.Vel.Z * P.Bounce;
					P.Vel.X *= 0.62;
					P.Vel.Y *= 0.62;
				}
				else
				{
					P.Vel.Z = 0.0;
					P.Vel.X *= 0.45;
					P.Vel.Y *= 0.45;
				}
			}
			P.Rot += FRotator(P.AngVelDeg.X * Dt, P.AngVelDeg.Y * Dt, P.AngVelDeg.Z * Dt);
		}
	};
	StepPool(TurfDebrisParticles);
	StepPool(TurfMistParticles);
	UploadTurfDebrisInstances();
}

void AFM27LiveBridgeActor::UploadTurfDebrisInstances()
{
	auto UploadPool = [](UInstancedStaticMeshComponent* ISM, const TArray<FFM27DebrisParticle>& Pool, bool& bHadInstances, bool bIsMist)
	{
		if (!IsValid(ISM))
		{
			return;
		}
		const int32 ActiveCount = Pool.Num();
		if (ActiveCount <= 0)
		{
			if (bHadInstances)
			{
				ISM->ClearInstances();
				ISM->SetVisibility(false, false);
				ISM->MarkRenderStateDirty();
				bHadInstances = false;
			}
			return;
		}
		TArray<FTransform> Transforms;
		Transforms.Reserve(ActiveCount);
		for (int32 i = 0; i < ActiveCount; ++i)
		{
			const FFM27DebrisParticle& P = Pool[i];
			const float LifeFrac = FMath::Clamp(P.Life / FMath::Max(P.MaxLife, 0.01f), 0.0f, 1.0f);
			const float Grow = bIsMist ? (1.0f + LifeFrac * P.ExpandRate) : ((LifeFrac > 0.72f) ? FMath::Clamp((1.0f - LifeFrac) / 0.28f, 0.05f, 1.0f) : 1.0f);
			Transforms.Emplace(P.Rot.Quaternion(), P.Pos, P.BaseScale * static_cast<double>(Grow));
		}
		ISM->ClearInstances();
		if (ISM->NumCustomDataFloats != 4)
		{
			ISM->SetNumCustomDataFloats(4);
		}
		ISM->AddInstances(Transforms, false, true);
		for (int32 i = 0; i < ActiveCount; ++i)
		{
			const FFM27DebrisParticle& P = Pool[i];
			float Cd[4] = { P.CustomData[0], P.CustomData[1], P.CustomData[2], P.CustomData[3] };
			if (bIsMist)
			{
				const float LifeFrac = FMath::Clamp(P.Life / FMath::Max(P.MaxLife, 0.01f), 0.0f, 1.0f);
				const float AlphaFade = FMath::Sin(FMath::Clamp(LifeFrac, 0.0f, 1.0f) * PI);
				Cd[3] = P.CustomData[3] * FMath::Clamp(0.25f + 0.75f * AlphaFade, 0.0f, 1.0f);
			}
			ISM->SetCustomData(i, TArrayView<const float>(Cd, 4), (i == ActiveCount - 1));
		}
		ISM->SetVisibility(true, false);
		ISM->MarkRenderStateDirty();
		bHadInstances = true;
	};

	UploadPool(TurfDebrisISM, TurfDebrisParticles, bTurfDebrisHadInstances, false);
	UploadPool(TurfMistISM, TurfMistParticles, bTurfMistHadInstances, true);
}

// ============================================================================
// Phase 3A: Automatic 3D VAT crowds, supporter flags/banners/confetti/flares,
// and shadow-preserving South roof cutaway via MPC_Gate3_Stadium
// ============================================================================

namespace
{
	struct FMoodShaderTarget
	{
		float ClipA = 0.0f;
		float ClipB = 1.0f;
		float StandProb = 0.08f;
		float Energy = 0.30f;
	};

	// Maps all 69 SI.Match.CrowdMood values (0..68) into VAT clip selection, standing fraction, and energy.
	// VAT clips: 0=SeatedIdle, 1=SeatedClap, 2=TenseEdgeOfSeat, 3=StandingCheer, 4=WildGoalJump, 5=AngryProtest.
	FMoodShaderTarget MapCrowdMoodToShaderParams(int32 MoodId)
	{
		FMoodShaderTarget Out{};
		const int32 M = FMath::Clamp(MoodId, 0, 68);
		if (M <= 7)
		{
			// IdleNeutral=0, IdleMuted=1, IdleUnhappy=2, IdleHappy=3, IdleVeryHappy=4, IdleDisappointed=5, IdleExcited=6, IdleFrustrated=7
			switch (M)
			{
			case 1: Out = { 0.0f, 0.0f, 0.03f, 0.18f }; break;
			case 2:
			case 5:
			case 7: Out = { 0.0f, 5.0f, 0.06f, 0.28f }; break;
			case 3: Out = { 0.0f, 1.0f, 0.12f, 0.50f }; break;
			case 4: Out = { 1.0f, 3.0f, 0.24f, 0.68f }; break;
			case 6: Out = { 2.0f, 3.0f, 0.32f, 0.78f }; break;
			default: Out = { 0.0f, 1.0f, 0.08f, 0.36f }; break;
			}
			return Out;
		}
		if (M <= 20)
		{
			// Missed chances / relief / fumble / appreciation / KickOffCheer=20
			switch (M)
			{
			case 8:
			case 9:
			case 10:
			case 13: Out = { 5.0f, 2.0f, 0.58f, 0.85f }; break; // Missed chance / woodwork
			case 11:
			case 12:
			case 16:
			case 17: Out = { 5.0f, 0.0f, 0.30f, 0.58f }; break; // Disappointed / fumble
			case 14:
			case 15: Out = { 1.0f, 2.0f, 0.28f, 0.62f }; break; // Relief
			case 18:
			case 19: Out = { 1.0f, 3.0f, 0.45f, 0.74f }; break; // Appreciation
			case 20: Out = { 3.0f, 1.0f, 0.76f, 0.88f }; break; // KickOffCheer
			default: Out = { 1.0f, 0.0f, 0.22f, 0.50f }; break;
			}
			return Out;
		}
		if (M <= 33)
		{
			// Anger / booing / whistling / decision protests; OppositionSentOffCheer=29
			if (M == 29)
			{
				return { 4.0f, 3.0f, 0.86f, 0.94f };
			}
			if (M == 21 || M == 22 || M == 24 || M == 30 || M == 32)
			{
				return { 5.0f, 3.0f, 0.72f, 0.92f };
			}
			return { 5.0f, 2.0f, 0.48f, 0.72f };
		}
		if (M <= 52)
		{
			// Buildup / anticipation / ShotHoldBreath=38 / SavePenalty=43 / GreatSave=44 / praise
			if (M == 36 || M == 37 || M == 38 || M == 40)
			{
				return { 2.0f, 3.0f, 0.62f, 0.88f };
			}
			if (M == 43 || M == 44 || M == 34 || M == 35)
			{
				return { 3.0f, 1.0f, 0.70f, 0.86f };
			}
			if (M == 41 || M == 52)
			{
				return { 5.0f, 0.0f, 0.25f, 0.48f };
			}
			return { 1.0f, 3.0f, 0.36f, 0.68f };
		}
		if (M <= 58)
		{
			// Goals: ExtraBigCelebration=53, Big=54, Celebration=55, Mild=56, ConcededMajor=57, ConcededMinor=58
			switch (M)
			{
			case 53: return { 4.0f, 4.0f, 0.98f, 1.00f };
			case 54: return { 4.0f, 3.0f, 0.94f, 0.98f };
			case 55: return { 4.0f, 3.0f, 0.88f, 0.92f };
			case 56: return { 3.0f, 1.0f, 0.68f, 0.82f };
			case 57: return { 5.0f, 0.0f, 0.16f, 0.32f };
			case 58: return { 5.0f, 0.0f, 0.12f, 0.28f };
			default: break;
			}
		}
		// Half-time / Full-time whistles (59..68)
		if (M == 62 || M == 63)
		{
			return { 4.0f, 3.0f, 0.96f, 1.00f };
		}
		if (M == 59 || M == 64)
		{
			return { 3.0f, 1.0f, 0.80f, 0.88f };
		}
		if (M == 61 || M == 66 || M == 67 || M == 68)
		{
			return { 5.0f, 0.0f, 0.24f, 0.42f };
		}
		return { 1.0f, 0.0f, 0.20f, 0.45f };
	}

	int64 PackCrowdCellKey(int32 A, int32 B, int32 C)
	{
		const uint64 UA = static_cast<uint64>(static_cast<uint32>(A + 32768) & 0x1FFFFFu);
		const uint64 UB = static_cast<uint64>(static_cast<uint32>(B + 32768) & 0x1FFFFFu);
		const uint64 UC = static_cast<uint64>(static_cast<uint32>(C + 32768) & 0x1FFFFFu);
		return static_cast<int64>((UA << 42) | (UB << 21) | UC);
	}
}

void AFM27LiveBridgeActor::UpdateStadiumRoofCutawayMpc(bool bAllowCutaway)
{
	UWorld* World = GetWorld();
	if (!World || !StadiumMpcAsset)
	{
		return;
	}
	UMaterialParameterCollectionInstance* MpcInst = World->GetParameterCollectionInstance(StadiumMpcAsset);
	if (!MpcInst)
	{
		return;
	}
	MpcInst->SetScalarParameterValue(TEXT("RoofCutawayEnabled"), bAllowCutaway ? 1.0f : 0.0f);
	MpcInst->SetScalarParameterValue(TEXT("RoofCutawayY"), RoofCutawayYCm);
	MpcInst->SetScalarParameterValue(TEXT("RoofCutawayMinZ"), RoofCutawayMinZCm);
	MpcInst->SetScalarParameterValue(TEXT("RoofHighCutawayY"), RoofHighCutawayYCm);
	MpcInst->SetScalarParameterValue(TEXT("RoofHighCutawayMinZ"), RoofHighCutawayMinZCm);
}

void AFM27LiveBridgeActor::InitializeCrowdComponents()
{
	auto CreateCrowdISM = [this](const TCHAR* CompName, UStaticMesh* Mesh, UMaterialInterface* Mat, int32 CustomFloats, TObjectPtr<UMaterialInstanceDynamic>& OutMid, bool bUseMid) -> UInstancedStaticMeshComponent*
	{
		UInstancedStaticMeshComponent* ISM = NewObject<UInstancedStaticMeshComponent>(this, CompName, RF_Transient);
		ISM->SetupAttachment(GetRootComponent());
		ISM->SetAbsolute(true, true, true);
		if (Mesh)
		{
			ISM->SetStaticMesh(Mesh);
		}
		if (Mat)
		{
			if (bUseMid)
			{
				OutMid = UMaterialInstanceDynamic::Create(Mat, this);
				ISM->SetMaterial(0, OutMid ? static_cast<UMaterialInterface*>(OutMid.Get()) : Mat);
			}
			else
			{
				ISM->SetMaterial(0, Mat);
			}
		}
		if (CustomFloats > 0)
		{
			ISM->SetNumCustomDataFloats(CustomFloats);
		}
		ISM->SetMobility(EComponentMobility::Movable);
		ISM->SetCollisionEnabled(ECollisionEnabled::NoCollision);
		ISM->SetGenerateOverlapEvents(false);
		ISM->SetCastShadow(false);
		ISM->bCastDynamicShadow = false;
		ISM->bCastStaticShadow = false;
		ISM->bCastContactShadow = false;
		ISM->bCastFarShadow = false;
		ISM->bAffectDistanceFieldLighting = false;
		ISM->bReceivesDecals = false;
		ISM->bVisibleInRayTracing = false;
		ISM->bAffectDynamicIndirectLighting = false;
		ISM->bUseAttachParentBound = false;
		ISM->SetBoundsScale(120.0f);
		ISM->SetVisibility(false, false);
		ISM->RegisterComponent();
		return ISM;
	};

	if (!IsValid(CrowdSpectatorISM) && CrowdSpectatorMeshAsset && CrowdSpectatorBaseMaterial)
	{
		CrowdSpectatorISM = CreateCrowdISM(TEXT("CrowdSpectator_ISM"), CrowdSpectatorMeshAsset, CrowdSpectatorBaseMaterial, 6, CrowdSpectatorMid, true);
	}
	if (!IsValid(CrowdFlagISM) && CrowdFlagMeshAsset && CrowdFlagBaseMaterial)
	{
		CrowdFlagISM = CreateCrowdISM(TEXT("CrowdFlag_ISM"), CrowdFlagMeshAsset, CrowdFlagBaseMaterial, 4, CrowdFlagMid, true);
	}
	if (!IsValid(CrowdGiantBannerISM) && CrowdGiantBannerMeshAsset && CrowdGiantBannerBaseMaterial)
	{
		CrowdGiantBannerISM = CreateCrowdISM(TEXT("CrowdGiantBanner_ISM"), CrowdGiantBannerMeshAsset, CrowdGiantBannerBaseMaterial, 4, CrowdGiantBannerMid, true);
	}
	if (!IsValid(CrowdConfettiISM) && CrowdConfettiMeshAsset && CrowdConfettiBaseMaterial)
	{
		TObjectPtr<UMaterialInstanceDynamic> DummyMid;
		CrowdConfettiISM = CreateCrowdISM(TEXT("CrowdConfetti_ISM"), CrowdConfettiMeshAsset, CrowdConfettiBaseMaterial, 4, DummyMid, false);
	}
	if (!IsValid(CrowdFlareCoreISM) && TurfDebrisMeshAsset && CrowdFlareCoreBaseMaterial)
	{
		TObjectPtr<UMaterialInstanceDynamic> DummyMid;
		CrowdFlareCoreISM = CreateCrowdISM(TEXT("CrowdFlareCore_ISM"), TurfDebrisMeshAsset, CrowdFlareCoreBaseMaterial, 4, DummyMid, false);
	}
	if (!IsValid(CrowdFlareSmokeISM) && WeatherParticleMeshAsset && CrowdFlareSmokeBaseMaterial)
	{
		TObjectPtr<UMaterialInstanceDynamic> DummyMid;
		CrowdFlareSmokeISM = CreateCrowdISM(TEXT("CrowdFlareSmoke_ISM"), WeatherParticleMeshAsset, CrowdFlareSmokeBaseMaterial, 4, DummyMid, false);
	}
}

void AFM27LiveBridgeActor::ClearStadiumCrowds()
{
	auto ClearOne = [](UInstancedStaticMeshComponent* ISM)
	{
		if (IsValid(ISM))
		{
			ISM->ClearInstances();
			ISM->SetVisibility(false, false);
			ISM->MarkRenderStateDirty();
		}
	};
	ClearOne(CrowdSpectatorISM);
	ClearOne(CrowdFlagISM);
	ClearOne(CrowdGiantBannerISM);
	ClearOne(CrowdConfettiISM);
	ClearOne(CrowdFlareCoreISM);
	ClearOne(CrowdFlareSmokeISM);

	for (APointLight* PL : CrowdFlareLights)
	{
		if (IsValid(PL))
		{
			PL->Destroy();
		}
	}
	CrowdFlareLights.Empty();
	CrowdFlareEmitters.Empty();
	CrowdSmokePuffs.Empty();
	CrowdConfettiPieces.Empty();
	CachedFlagAnchorPos.Empty();
	CachedFlagAnchorYaw.Empty();
	CachedFlagAnchorIsAway.Empty();
	CachedBannerAnchorXforms.Empty();
	CachedFlareAnchorPos.Empty();
	bCrowdSmokeHadInstances = false;
	bCrowdConfettiHadInstances = false;
	SpawnedCrowdTotalCount = 0;
	SpawnedCrowdHomeCount = 0;
	SpawnedCrowdAwayCount = 0;
	SpawnedCrowdFlagCount = 0;
	SpawnedCrowdBannerCount = 0;
	bCrowdUsedCSectionMeshes = false;
}

void AFM27LiveBridgeActor::RebuildStadiumCrowds(AActor* TargetStadiumActor)
{
	InitializeCrowdComponents();
	ClearStadiumCrowds();
	if (!bEnable3DCrowds || !IsValid(TargetStadiumActor) || !IsValid(CrowdSpectatorISM))
	{
		return;
	}

	// Gather all StaticMeshComponents under TargetStadiumActor and its attached actors.
	TArray<AActor*> Actors;
	Actors.Add(TargetStadiumActor);
	TargetStadiumActor->GetAttachedActors(Actors, false, true);

	struct FSeatSourceMesh
	{
		UStaticMeshComponent* Smc = nullptr;
		FString Name;
		bool bIsAway = false;
		float Intensity = 0.35f;
		bool bIsCSection = false;
	};
	TArray<FSeatSourceMesh> PriorityCSections;
	TArray<FSeatSourceMesh> FallbackStandMeshes;

	for (AActor* A : Actors)
	{
		if (!IsValid(A))
		{
			continue;
		}
		FString TargetActorLabel;
#if WITH_EDITOR
		TargetActorLabel = A->GetActorLabel();
#else
		TargetActorLabel = A->GetName();
#endif
		TArray<UStaticMeshComponent*> Smcs;
		A->GetComponents<UStaticMeshComponent>(Smcs);
		for (UStaticMeshComponent* Smc : Smcs)
		{
			if (!IsValid(Smc))
			{
				continue;
			}
			UStaticMesh* Mesh = Smc->GetStaticMesh();
			if (!Mesh || !Mesh->GetRenderData() || Mesh->GetRenderData()->LODResources.Num() == 0)
			{
				continue;
			}

			FString TagName = (Smc->ComponentTags.Num() > 0) ? Smc->ComponentTags[0].ToString() : TargetActorLabel;
			const FString LowerTag = TagName.ToLower();
			bool bHasAudiSeatMat = false;
			bool bExcludedMat = false;
			const TArray<FStaticMaterial>& StaticMats = Mesh->GetStaticMaterials();
			for (const FStaticMaterial& SM : StaticMats)
			{
				const FString ML = SM.MaterialSlotName.ToString().ToLower();
				if (ML.Contains(TEXT("audi_seat")))
				{
					bHasAudiSeatMat = true;
				}
				if (ML.Contains(TEXT("roof")) || ML.Contains(TEXT("clng")) || ML.Contains(TEXT("cover"))
					|| ML.Contains(TEXT("stfr")) || ML.Contains(TEXT("iron")) || ML.Contains(TEXT("glas"))
					|| ML.Contains(TEXT("sgbd")) || ML.Contains(TEXT("elbd")) || ML.Contains(TEXT("bandera"))
					|| ML.Contains(TEXT("ad_")) || ML.Contains(TEXT("bill_")))
				{
					bExcludedMat = true;
				}
			}

			if (IsCrowdSeatNodeName(TagName) || bHasAudiSeatMat)
			{
				FSeatSourceMesh Src;
				Src.Smc = Smc;
				Src.Name = TagName;
				Src.bIsAway = LowerTag.Contains(TEXT("away"));
				if (LowerTag.Contains(TEXT("ultra")) || LowerTag.Contains(TEXT("hardcore")))
				{
					Src.Intensity = 1.0f;
				}
				else if (LowerTag.Contains(TEXT("heavy")))
				{
					Src.Intensity = 0.65f;
				}
				else
				{
					Src.Intensity = 0.25f;
				}
				Src.bIsCSection = true;
				PriorityCSections.Add(Src);
			}
			else if (!bExcludedMat)
			{
				const bool bExcludedName = LowerTag.Contains(TEXT("roof")) || LowerTag.Contains(TEXT("wall"))
					|| LowerTag.Contains(TEXT("fascia")) || LowerTag.Contains(TEXT("tower"))
					|| LowerTag.Contains(TEXT("dugout")) || LowerTag.Contains(TEXT("apron"))
					|| LowerTag.Contains(TEXT("flood")) || LowerTag.Contains(TEXT("pylon"))
					|| LowerTag.Contains(TEXT("bank")) || LowerTag.Contains(TEXT("adboard"))
					|| LowerTag.Contains(TEXT("pitch")) || LowerTag.Contains(TEXT("glass"))
					|| LowerTag.Contains(TEXT("truss")) || LowerTag.Contains(TEXT("light"));
				if (!bExcludedName)
				{
					FSeatSourceMesh Src;
					Src.Smc = Smc;
					Src.Name = TagName;
					Src.bIsAway = LowerTag.Contains(TEXT("stande"));
					Src.Intensity = LowerTag.Contains(TEXT("lower")) ? 0.75f : 0.35f;
					Src.bIsCSection = false;
					FallbackStandMeshes.Add(Src);
				}
			}
		}
	}

	bCrowdUsedCSectionMeshes = (PriorityCSections.Num() > 0);
	const TArray<FSeatSourceMesh>& Sources = bCrowdUsedCSectionMeshes ? PriorityCSections : FallbackStandMeshes;

	struct FSeatTri
	{
		FVector V0, V1, V2;
		FVector Normal;
		float AreaCm2 = 0.0f;
		float CumArea = 0.0f;
		bool bIsAway = false;
		float Intensity = 0.35f;
	};
	TArray<FSeatTri> SeatTris;
	double TotalAreaCm2 = 0.0;
	TArray<FSeatTri> VerticalRibbonTris;
	double VerticalRibbonAreaCm2 = 0.0;

	for (const FSeatSourceMesh& Src : Sources)
	{
		UStaticMesh* Mesh = Src.Smc->GetStaticMesh();
		if (!Mesh || (!Mesh->bAllowCPUAccess && !GIsEditor))
		{
			continue;
		}
		const FStaticMeshLODResources& LOD = Mesh->GetRenderData()->LODResources[0];
		const FPositionVertexBuffer& PosBuf = LOD.VertexBuffers.PositionVertexBuffer;
		if (!PosBuf.GetAllowCPUAccess() && !GIsEditor)
		{
			continue;
		}
		const uint32 NumVerts = PosBuf.GetNumVertices();
		if (NumVerts < 3)
		{
			continue;
		}
		const FIndexArrayView Indices = LOD.IndexBuffer.GetArrayView();
		const int32 NumTris = Indices.Num() / 3;
		if (NumTris <= 0)
		{
			continue;
		}
		const FTransform CompToWorld = Src.Smc->GetComponentTransform();
		SeatTris.Reserve(SeatTris.Num() + FMath::Min(NumTris, 65536));

		for (int32 t = 0; t < NumTris; ++t)
		{
			const uint32 I0 = Indices[t * 3 + 0];
			const uint32 I1 = Indices[t * 3 + 1];
			const uint32 I2 = Indices[t * 3 + 2];
			if (I0 >= NumVerts || I1 >= NumVerts || I2 >= NumVerts)
			{
				continue;
			}
			const FVector W0 = CompToWorld.TransformPosition(FVector(PosBuf.VertexPosition(I0)));
			const FVector W1 = CompToWorld.TransformPosition(FVector(PosBuf.VertexPosition(I1)));
			const FVector W2 = CompToWorld.TransformPosition(FVector(PosBuf.VertexPosition(I2)));
			const FVector C = (W0 + W1 + W2) * (1.0 / 3.0);

			if (!FMath::IsFinite(C.X) || !FMath::IsFinite(C.Y) || !FMath::IsFinite(C.Z))
			{
				continue;
			}
			// Keep inside stadium bowl and strictly outside the playable pitch.
			if (FMath::Abs(C.X) > 15200.0 || FMath::Abs(C.Y) > 13200.0 || C.Z < 8.0 || C.Z > 5400.0)
			{
				continue;
			}
			if (FMath::Abs(C.X) <= 5320.0 && FMath::Abs(C.Y) <= 3520.0)
			{
				continue;
			}

			FVector Cross = FVector::CrossProduct(W1 - W0, W2 - W0);
			const double DoubleArea = Cross.Size();
			if (DoubleArea < 40.0)
			{
				continue;
			}
			FVector N = Cross / DoubleArea;
			if (N.Z < 0.0)
			{
				N = -N;
			}
			// Reject steep walls/risers; capture vertical PES C_* crowd ribbon quads as fallback (e.g. 450553, 70061165).
			if (N.Z < 0.55)
			{
				if (Src.bIsCSection && N.Z < 0.25)
				{
					const double MinZ = FMath::Min3(W0.Z, W1.Z, W2.Z);
					const double SpanCm = FMath::Max3((W1 - W0).Size2D(), (W2 - W1).Size2D(), (W0 - W2).Size2D());
					if (SpanCm >= 25.0)
					{
						const float RibbonAreaCm2 = static_cast<float>(SpanCm * 42.5);
						VerticalRibbonAreaCm2 += static_cast<double>(RibbonAreaCm2);
						FSeatTri RTri;
						RTri.V0 = FVector(W0.X, W0.Y, MinZ);
						RTri.V1 = FVector(W1.X, W1.Y, MinZ);
						RTri.V2 = FVector(W2.X, W2.Y, MinZ);
						RTri.Normal = FVector::UpVector;
						RTri.AreaCm2 = RibbonAreaCm2;
						RTri.CumArea = static_cast<float>(VerticalRibbonAreaCm2);
						RTri.bIsAway = Src.bIsAway;
						RTri.Intensity = Src.Intensity;
						VerticalRibbonTris.Add(RTri);
					}
				}
				continue;
			}
			if (!Src.bIsCSection)
			{
				if (N.Z > 0.985)
				{
					continue;
				}
				const FVector2D ToPitch = FVector2D(FMath::Clamp(C.X, -3200.0, 3200.0) - C.X, -C.Y).GetSafeNormal();
				const FVector2D HorizN = FVector2D(N.X, N.Y).GetSafeNormal();
				if (FVector2D::DotProduct(HorizN, ToPitch) < 0.45)
				{
					continue;
				}
			}

			const float AreaCm2 = static_cast<float>(0.5 * DoubleArea);
			TotalAreaCm2 += static_cast<double>(AreaCm2);
			FSeatTri Tri;
			Tri.V0 = W0;
			Tri.V1 = W1;
			Tri.V2 = W2;
			Tri.Normal = N;
			Tri.AreaCm2 = AreaCm2;
			Tri.CumArea = static_cast<float>(TotalAreaCm2);
			Tri.bIsAway = Src.bIsAway;
			Tri.Intensity = Src.Intensity;
			SeatTris.Add(Tri);
		}
	}

	if ((SeatTris.Num() == 0 || TotalAreaCm2 < 10000.0) && VerticalRibbonTris.Num() > 0 && VerticalRibbonAreaCm2 >= 10000.0)
	{
		SeatTris = MoveTemp(VerticalRibbonTris);
		TotalAreaCm2 = VerticalRibbonAreaCm2;
	}

	if (SeatTris.Num() == 0 || TotalAreaCm2 < 10000.0)
	{
		UE_LOG(LogFM27LiveBridge, Warning, TEXT("RebuildStadiumCrowds(%s): found 0 usable seating triangles (C-sections=%d, fallback=%d)"),
			*ActiveStadiumLabel, PriorityCSections.Num(), FallbackStandMeshes.Num());
		return;
	}

	const double TotalAreaM2 = TotalAreaCm2 * 1e-4;
	const int32 TargetSeats = FMath::Clamp(FMath::RoundToInt(static_cast<float>(TotalAreaM2 / 0.43)), 1200, 60000);

	TArray<FTransform> SeatTransforms;
	TArray<float> SeatCustomData; // 6 floats per instance
	SeatTransforms.Reserve(TargetSeats);
	SeatCustomData.Reserve(TargetSeats * 6);

	TSet<int64> OccupiedCells;
	OccupiedCells.Reserve(TargetSeats * 2);

	const uint32 Seed = FCrc::StrCrc32(*ActiveStadiumLabel) ^ 0x3A2026u;
	FRandomStream Rng(static_cast<int32>(Seed));

	// Track whether explicit Away tags exist; if not, assign North-East block as Away.
	int32 TaggedAwayTris = 0;
	for (const FSeatTri& T : SeatTris)
	{
		if (T.bIsAway)
		{
			++TaggedAwayTris;
		}
	}
	const bool bSynthesizeAwayBlock = (TaggedAwayTris == 0);

	struct FCandidatePropSpot
	{
		FVector Pos;
		FVector Normal;
		float YawDeg;
		bool bIsAway;
		float Intensity;
	};
	TArray<FCandidatePropSpot> FlagCandidates;
	TArray<FCandidatePropSpot> BannerCandidates;
	TArray<FCandidatePropSpot> FlareCandidates;

	const int32 MaxAttempts = TargetSeats * 5;
	for (int32 Attempt = 0; Attempt < MaxAttempts && SeatTransforms.Num() < TargetSeats; ++Attempt)
	{
		const float PickArea = Rng.FRandRange(0.0f, static_cast<float>(TotalAreaCm2));
		// Binary search CDF
		int32 Lo = 0;
		int32 Hi = SeatTris.Num() - 1;
		while (Lo < Hi)
		{
			const int32 Mid = (Lo + Hi) >> 1;
			if (SeatTris[Mid].CumArea < PickArea)
			{
				Lo = Mid + 1;
			}
			else
			{
				Hi = Mid;
			}
		}
		const FSeatTri& Tri = SeatTris[Lo];
		float U = Rng.FRand();
		float V = Rng.FRand();
		if (U + V > 1.0f)
		{
			U = 1.0f - U;
			V = 1.0f - V;
		}
		const FVector P = Tri.V0 + (Tri.V1 - Tri.V0) * static_cast<double>(U) + (Tri.V2 - Tri.V0) * static_cast<double>(V);

		// Pitch-centerline radial & tangential coordinates for uniform row spacing + periodic stair aisles.
		const FVector2D Cl(FMath::Clamp(P.X, -3200.0, 3200.0), 0.0);
		const FVector2D Rel = FVector2D(P.X, P.Y) - Cl;
		const double RadialCm = Rel.Size();
		const double AngleRad = FMath::Atan2(P.Y, P.X);
		const double ArcCm = AngleRad * FMath::Max(RadialCm, 3800.0);

		const float AislePhase = static_cast<float>(FMath::Fmod(FMath::Abs(ArcCm), 1650.0));
		if (AislePhase < 82.0f)
		{
			continue; // Natural ~0.82 m radial stair aisle between seating blocks
		}

		const int32 RowIdx = FMath::FloorToInt(static_cast<float>(RadialCm / 82.0));
		const int32 SeatIdx = FMath::FloorToInt(static_cast<float>(ArcCm / 52.0));
		const int32 ZIdx = FMath::FloorToInt(static_cast<float>(P.Z / 75.0));
		const int64 CellKey = PackCrowdCellKey(RowIdx, SeatIdx, ZIdx);
		if (OccupiedCells.Contains(CellKey))
		{
			continue;
		}
		OccupiedCells.Add(CellKey);

		const FVector2D Look2D = (Cl - FVector2D(P.X, P.Y)).GetSafeNormal();
		const float BaseYaw = FMath::RadiansToDegrees(FMath::Atan2(Look2D.Y, Look2D.X));
		const float YawDeg = BaseYaw + Rng.FRandRange(-9.0f, 9.0f);
		const float HScale = Rng.FRandRange(0.92f, 1.09f);
		const float WScale = Rng.FRandRange(0.92f, 1.10f);

		const bool bIsAway = bSynthesizeAwayBlock ? (P.X > 3200.0 && P.Y > 1200.0) : Tri.bIsAway;
		const float Intensity = Tri.Intensity;

		// Raw departure priority score (sorted into exact [0..1] quantile ranks per team after spawning so
		// HomeTargetAttendance = 0.52 retains exactly 52% of home seats and opens visible empty pockets across ALL tiers).
		const float HeightNorm = FMath::Clamp(static_cast<float>((P.Z - 120.0) / 3600.0), 0.0f, 1.0f);
		const float AisleProximity = 1.0f - FMath::Clamp((AislePhase - 82.0f) / 360.0f, 0.0f, 1.0f);
		const float RawDepartureScore = 0.14f * HeightNorm + 0.24f * AisleProximity + 0.62f * Rng.FRand() - 0.10f * Intensity;

		const FVector SeatPos(P.X, P.Y, P.Z + 1.5);
		SeatTransforms.Emplace(FRotator(0.0, YawDeg, 0.0).Quaternion(), SeatPos, FVector(WScale, WScale, HScale));

		const float TeamIntEncoded = bIsAway ? -(0.05f + 0.95f * Intensity) : (0.05f + 0.95f * Intensity);
		SeatCustomData.Add(Rng.FRand());                         // CD[0]: PhaseOffset
		SeatCustomData.Add(Rng.FRandRange(0.84f, 1.18f));        // CD[1]: AnimSpeed
		SeatCustomData.Add(Rng.FRand());                         // CD[2]: PaletteSeed
		SeatCustomData.Add(Rng.FRand());                         // CD[3]: SkinHairSeed
		SeatCustomData.Add(RawDepartureScore);                   // CD[4]: Raw score -> replaced by [0..1] quantile rank below
		SeatCustomData.Add(TeamIntEncoded);                      // CD[5]: Team & Intensity

		if (bIsAway)
		{
			++SpawnedCrowdAwayCount;
		}
		else
		{
			++SpawnedCrowdHomeCount;
		}

		// Harvest atmosphere prop anchors from camera-visible stands (Y > -2800 cm)
		if (P.Y > -2800.0)
		{
			if ((Intensity >= 0.6f || P.Z < 900.0) && FlagCandidates.Num() < 2400 && Rng.FRand() < 0.08f)
			{
				FlagCandidates.Add({ SeatPos, Tri.Normal, BaseYaw, bIsAway, Intensity });
			}
			if (Tri.Normal.Z < 0.96 && P.Z > 420.0 && P.Z < 1600.0 && !bIsAway && BannerCandidates.Num() < 400 && Rng.FRand() < 0.015f)
			{
				BannerCandidates.Add({ SeatPos, Tri.Normal, BaseYaw, bIsAway, Intensity });
			}
			if (Tri.Normal.Z < 0.96 && P.Z > 110.0 && P.Z < 1050.0 && (P.Y > 1200.0 || (FMath::Abs(P.X) > 4200.0 && P.Y > -1600.0)) && (Intensity >= 0.5f || FlareCandidates.Num() < 120) && FlareCandidates.Num() < 360 && Rng.FRand() < 0.025f)
			{
				FlareCandidates.Add({ SeatPos, Tri.Normal, BaseYaw, bIsAway, Intensity });
			}
		}
	}

	SpawnedCrowdTotalCount = SeatTransforms.Num();
	if (SpawnedCrowdTotalCount > 0)
	{
		// Calibrate CD[4] DepartureRank into exact [0..1] quantiles separately for Home and Away fans.
		TArray<int32> HomeIndices;
		TArray<int32> AwayIndices;
		HomeIndices.Reserve(SpawnedCrowdHomeCount);
		AwayIndices.Reserve(SpawnedCrowdAwayCount);
		for (int32 i = 0; i < SpawnedCrowdTotalCount; ++i)
		{
			if (SeatCustomData[i * 6 + 5] < 0.0f)
			{
				AwayIndices.Add(i);
			}
			else
			{
				HomeIndices.Add(i);
			}
		}
		auto AssignQuantileRanks = [&SeatCustomData](TArray<int32>& Group)
		{
			Group.Sort([&SeatCustomData](int32 A, int32 B)
			{
				return SeatCustomData[A * 6 + 4] < SeatCustomData[B * 6 + 4];
			});
			const float InvN = 1.0f / static_cast<float>(FMath::Max(Group.Num(), 1));
			for (int32 r = 0; r < Group.Num(); ++r)
			{
				SeatCustomData[Group[r] * 6 + 4] = (static_cast<float>(r) + 0.5f) * InvN;
			}
		};
		AssignQuantileRanks(HomeIndices);
		AssignQuantileRanks(AwayIndices);

		CrowdSpectatorISM->SetNumCustomDataFloats(6);
		CrowdSpectatorISM->AddInstances(SeatTransforms, false, true);
		for (int32 i = 0; i < SpawnedCrowdTotalCount; ++i)
		{
			CrowdSpectatorISM->SetCustomData(i, TArrayView<const float>(&SeatCustomData[i * 6], 6), (i == SpawnedCrowdTotalCount - 1));
		}
		CrowdSpectatorISM->SetVisibility(true, false);
		CrowdSpectatorISM->MarkRenderStateDirty();
	}

	// Select well-spaced Flag, GiantBanner, and Flare anchors
	for (const FCandidatePropSpot& Cand : FlagCandidates)
	{
		if (CachedFlagAnchorPos.Num() >= 110)
		{
			break;
		}
		bool bTooClose = false;
		for (const FVector& Existing : CachedFlagAnchorPos)
		{
			if (FVector::DistSquared(Existing, Cand.Pos) < 220.0 * 220.0)
			{
				bTooClose = true;
				break;
			}
		}
		if (!bTooClose)
		{
			CachedFlagAnchorPos.Add(Cand.Pos + FVector(0.0, 0.0, 12.0));
			CachedFlagAnchorYaw.Add(Cand.YawDeg);
			CachedFlagAnchorIsAway.Add(Cand.bIsAway ? 1 : 0);
		}
	}

	for (const FCandidatePropSpot& Cand : BannerCandidates)
	{
		if (CachedBannerAnchorXforms.Num() >= 3)
		{
			break;
		}
		bool bTooClose = false;
		for (const FTransform& Existing : CachedBannerAnchorXforms)
		{
			if (FVector::DistSquared(Existing.GetLocation(), Cand.Pos) < 2600.0 * 2600.0)
			{
				bTooClose = true;
				break;
			}
		}
		if (!bTooClose)
		{
			// Orient giant surfer banner cleanly along the stand's surface slope, hovering 185 cm above spectators
			const FVector UpN = Cand.Normal.GetSafeNormal();
			const FVector Fwd2D = FRotator(0.0, Cand.YawDeg, 0.0).Vector();
			const FVector SlopeFwd = (Fwd2D - UpN * FVector::DotProduct(Fwd2D, UpN)).GetSafeNormal();
			const FQuat BannerQuat = FRotationMatrix::MakeFromXZ(SlopeFwd, UpN).ToQuat();
			CachedBannerAnchorXforms.Emplace(BannerQuat, Cand.Pos + UpN * 185.0, FVector(0.82, 0.82, 0.82));
		}
	}

	// Prefer Hardcore/Ultra front-tier flare spots spaced along North/East/West stands
	FlareCandidates.Sort([](const FCandidatePropSpot& A, const FCandidatePropSpot& B)
	{
		return (A.Intensity - A.Pos.Z * 0.0004f) > (B.Intensity - B.Pos.Z * 0.0004f);
	});
	for (const FCandidatePropSpot& Cand : FlareCandidates)
	{
		if (CachedFlareAnchorPos.Num() >= 6)
		{
			break;
		}
		bool bTooClose = false;
		for (const FVector& Existing : CachedFlareAnchorPos)
		{
			if (FVector::DistSquared(Existing, Cand.Pos) < 650.0 * 650.0)
			{
				bTooClose = true;
				break;
			}
		}
		if (!bTooClose)
		{
			CachedFlareAnchorPos.Add(Cand.Pos + FVector(0.0, 0.0, 155.0));
		}
	}

	RebuildCrowdTendencyProps();
	UpdateCrowdShaderParams();

	UE_LOG(LogFM27LiveBridge, Log, TEXT("RebuildStadiumCrowds(%s): area=%.1f m2, spawned=%d (home=%d, away=%d), C-sections=%s, flags=%d, banners=%d, flares=%d"),
		*ActiveStadiumLabel, TotalAreaM2, SpawnedCrowdTotalCount, SpawnedCrowdHomeCount, SpawnedCrowdAwayCount,
		bCrowdUsedCSectionMeshes ? TEXT("yes") : TEXT("fallback"),
		CachedFlagAnchorPos.Num(), CachedBannerAnchorXforms.Num(), CachedFlareAnchorPos.Num());
}

void AFM27LiveBridgeActor::RebuildCrowdTendencyProps()
{
	const bool bFlags = (CrowdTendencyFlagsMask & (4 | 128 | 256)) != 0;
	const bool bGiantFlags = (CrowdTendencyFlagsMask & 8) != 0;
	const bool bFlares = (CrowdTendencyFlagsMask & 1) != 0;

	// 1. Waving supporter flags
	if (IsValid(CrowdFlagISM))
	{
		CrowdFlagISM->ClearInstances();
		SpawnedCrowdFlagCount = 0;
		if (bFlags && CachedFlagAnchorPos.Num() > 0)
		{
			TArray<FTransform> Xforms;
			Xforms.Reserve(CachedFlagAnchorPos.Num());
			for (int32 i = 0; i < CachedFlagAnchorPos.Num(); ++i)
			{
				const float Scale = 0.85f + 0.35f * FMath::Frac(static_cast<float>(i) * 0.6180339f);
				Xforms.Emplace(FRotator(0.0, CachedFlagAnchorYaw[i] + 25.0f, 0.0).Quaternion(), CachedFlagAnchorPos[i], FVector(Scale));
			}
			CrowdFlagISM->SetNumCustomDataFloats(4);
			CrowdFlagISM->AddInstances(Xforms, false, true);
			for (int32 i = 0; i < CachedFlagAnchorPos.Num(); ++i)
			{
				const bool bAway = CachedFlagAnchorIsAway.IsValidIndex(i) && CachedFlagAnchorIsAway[i] != 0;
				const FLinearColor& Col = bAway ? CrowdAwayPrimary : CrowdHomePrimary;
				const float SignedSeed = (static_cast<float>(i) + 1.0f) * 0.37f * (bAway ? -1.0f : 1.0f);
				float Cd[4] = { Col.R, Col.G, Col.B, SignedSeed };
				CrowdFlagISM->SetCustomData(i, TArrayView<const float>(Cd, 4), (i == CachedFlagAnchorPos.Num() - 1));
			}
			SpawnedCrowdFlagCount = CachedFlagAnchorPos.Num();
			CrowdFlagISM->SetVisibility(true, false);
		}
		else
		{
			CrowdFlagISM->SetVisibility(false, false);
		}
		CrowdFlagISM->MarkRenderStateDirty();
	}

	// 2. Giant surfer tifo banners
	if (IsValid(CrowdGiantBannerISM))
	{
		CrowdGiantBannerISM->ClearInstances();
		SpawnedCrowdBannerCount = 0;
		if (bGiantFlags && CachedBannerAnchorXforms.Num() > 0)
		{
			CrowdGiantBannerISM->SetNumCustomDataFloats(4);
			CrowdGiantBannerISM->AddInstances(CachedBannerAnchorXforms, false, true);
			for (int32 i = 0; i < CachedBannerAnchorXforms.Num(); ++i)
			{
				float Cd[4] = { CrowdHomePrimary.R, CrowdHomePrimary.G, CrowdHomePrimary.B, static_cast<float>(i) * 0.5f };
				CrowdGiantBannerISM->SetCustomData(i, TArrayView<const float>(Cd, 4), (i == CachedBannerAnchorXforms.Num() - 1));
			}
			SpawnedCrowdBannerCount = CachedBannerAnchorXforms.Num();
			CrowdGiantBannerISM->SetVisibility(true, false);
		}
		else
		{
			CrowdGiantBannerISM->SetVisibility(false, false);
		}
		CrowdGiantBannerISM->MarkRenderStateDirty();
	}

	// 3. Pyro flare cores + MegaLights point lights
	for (APointLight* PL : CrowdFlareLights)
	{
		if (IsValid(PL))
		{
			PL->Destroy();
		}
	}
	CrowdFlareLights.Empty();
	CrowdFlareEmitters.Empty();
	if (IsValid(CrowdFlareCoreISM))
	{
		CrowdFlareCoreISM->ClearInstances();
		CrowdFlareCoreISM->SetVisibility(false, false);
		CrowdFlareCoreISM->MarkRenderStateDirty();
	}

	if (bFlares && CachedFlareAnchorPos.Num() > 0)
	{
		TArray<FTransform> CoreXforms;
		for (int32 i = 0; i < CachedFlareAnchorPos.Num(); ++i)
		{
			// Blend vivid pyro flame hue toward home club color (rich red/orange/amber or club tint)
			const FLinearColor PyroColor = (i % 2 == 0)
				? FLinearColor(FMath::Clamp(CrowdHomePrimary.R * 1.15f + 0.15f, 0.25f, 1.0f),
					FMath::Clamp(CrowdHomePrimary.G * 0.95f + 0.08f, 0.08f, 0.92f),
					FMath::Clamp(CrowdHomePrimary.B * 0.90f + 0.04f, 0.04f, 0.85f), 1.0f)
				: FLinearColor(1.0f, 0.34f, 0.08f, 1.0f);

			FCrowdFlareEmitter Em;
			Em.PosCm = CachedFlareAnchorPos[i];
			Em.Color = PyroColor;
			Em.Phase = static_cast<float>(i) * 1.31f;
			Em.EmitAccum = 0.0f;
			CrowdFlareEmitters.Add(Em);
			CoreXforms.Emplace(FQuat::Identity, Em.PosCm, FVector(16.0, 16.0, 16.0));
		}

		if (IsValid(CrowdFlareCoreISM) && CoreXforms.Num() > 0)
		{
			CrowdFlareCoreISM->SetNumCustomDataFloats(4);
			CrowdFlareCoreISM->AddInstances(CoreXforms, false, true);
			for (int32 i = 0; i < CrowdFlareEmitters.Num(); ++i)
			{
				const FLinearColor& C = CrowdFlareEmitters[i].Color;
				float Cd[4] = { C.R, C.G, C.B, 1.0f };
				CrowdFlareCoreISM->SetCustomData(i, TArrayView<const float>(Cd, 4), (i == CrowdFlareEmitters.Num() - 1));
			}
			CrowdFlareCoreISM->SetVisibility(true, false);
			CrowdFlareCoreISM->MarkRenderStateDirty();
		}

		// Spawn up to 3 MegaLights-enabled pyro point lights to illuminate surrounding spectators and drifting smoke!
		if (UWorld* World = GetWorld())
		{
			const int32 LightCount = FMath::Min(3, CrowdFlareEmitters.Num());
			for (int32 i = 0; i < LightCount; ++i)
			{
				const int32 SrcIdx = (i * CrowdFlareEmitters.Num()) / LightCount;
				const FCrowdFlareEmitter& Em = CrowdFlareEmitters[SrcIdx];
				FActorSpawnParameters Sp;
				Sp.ObjectFlags |= RF_Transient;
				Sp.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
				if (APointLight* PL = World->SpawnActor<APointLight>(APointLight::StaticClass(), Em.PosCm + FVector(0.0, 0.0, 110.0), FRotator::ZeroRotator, Sp))
				{
					if (UPointLightComponent* Comp = Cast<UPointLightComponent>(PL->GetLightComponent()))
					{
						Comp->SetMobility(EComponentMobility::Movable);
						Comp->SetIntensityUnits(ELightUnits::Lumens);
						Comp->SetIntensity(220000.0f);
						Comp->SetAttenuationRadius(2400.0f);
						Comp->SetSourceRadius(65.0f);
						Comp->SetLightColor(Em.Color);
						Comp->SetCastShadows(true);
						Comp->bAllowMegaLights = true;
						Comp->MegaLightsShadowMethod = EMegaLightsShadowMethod::RayTracing;
					}
					CrowdFlareLights.Add(PL);
				}
			}
		}
	}
	else
	{
		CrowdSmokePuffs.Reset();
		if (IsValid(CrowdFlareSmokeISM) && bCrowdSmokeHadInstances)
		{
			CrowdFlareSmokeISM->ClearInstances();
			CrowdFlareSmokeISM->SetVisibility(false, false);
			CrowdFlareSmokeISM->MarkRenderStateDirty();
			bCrowdSmokeHadInstances = false;
		}
	}
}

void AFM27LiveBridgeActor::UpdateCrowdShaderParams()
{
	const FMoodShaderTarget HomeT = MapCrowdMoodToShaderParams(HomeCrowdMood);
	const FMoodShaderTarget AwayT = MapCrowdMoodToShaderParams(AwayCrowdMood);
	const float EffWind = (ManualWindStrengthOverride >= 0.0f) ? ManualWindStrengthOverride : FMath::Clamp(CachedWindStrength, 0.15f, 1.0f);

	if (IsValid(CrowdSpectatorMid))
	{
		CrowdSpectatorMid->SetScalarParameterValue(TEXT("CrowdTime"), CrowdAnimTime);
		CrowdSpectatorMid->SetScalarParameterValue(TEXT("HomeClipA"), HomeT.ClipA);
		CrowdSpectatorMid->SetScalarParameterValue(TEXT("HomeClipB"), HomeT.ClipB);
		CrowdSpectatorMid->SetScalarParameterValue(TEXT("HomeStandProb"), HomeT.StandProb);
		CrowdSpectatorMid->SetScalarParameterValue(TEXT("HomeEnergy"), HomeT.Energy);
		CrowdSpectatorMid->SetScalarParameterValue(TEXT("AwayClipA"), AwayT.ClipA);
		CrowdSpectatorMid->SetScalarParameterValue(TEXT("AwayClipB"), AwayT.ClipB);
		CrowdSpectatorMid->SetScalarParameterValue(TEXT("AwayStandProb"), AwayT.StandProb);
		CrowdSpectatorMid->SetScalarParameterValue(TEXT("AwayEnergy"), AwayT.Energy);
		CrowdSpectatorMid->SetScalarParameterValue(TEXT("HomeAttendanceFrac"), FMath::Clamp(HomeTargetAttendance, 0.0f, 1.0f));
		CrowdSpectatorMid->SetScalarParameterValue(TEXT("AwayAttendanceFrac"), FMath::Clamp(AwayTargetAttendance, 0.0f, 1.0f));
		CrowdSpectatorMid->SetScalarParameterValue(TEXT("HomeKitPct"), FMath::Clamp(HomeFansKitPercentage, 0.0f, 1.0f));
		CrowdSpectatorMid->SetScalarParameterValue(TEXT("AwayKitPct"), FMath::Clamp(AwayFansKitPercentage, 0.0f, 1.0f));
		CrowdSpectatorMid->SetVectorParameterValue(TEXT("HomePrimaryColor"), CrowdHomePrimary);
		CrowdSpectatorMid->SetVectorParameterValue(TEXT("HomeSecondaryColor"), CrowdHomeSecondary);
		CrowdSpectatorMid->SetVectorParameterValue(TEXT("AwayPrimaryColor"), CrowdAwayPrimary);
		CrowdSpectatorMid->SetVectorParameterValue(TEXT("AwaySecondaryColor"), CrowdAwaySecondary);
	}
	if (IsValid(CrowdFlagMid))
	{
		CrowdFlagMid->SetScalarParameterValue(TEXT("CrowdTime"), CrowdAnimTime);
		CrowdFlagMid->SetScalarParameterValue(TEXT("WindStrength"), EffWind);
		CrowdFlagMid->SetScalarParameterValue(TEXT("CrowdEnergy"), FMath::Max(HomeT.Energy, AwayT.Energy));
		CrowdFlagMid->SetVectorParameterValue(TEXT("HomeSecondaryColor"), CrowdHomeSecondary);
		CrowdFlagMid->SetVectorParameterValue(TEXT("AwaySecondaryColor"), CrowdAwaySecondary);
	}
	if (IsValid(CrowdGiantBannerMid))
	{
		CrowdGiantBannerMid->SetScalarParameterValue(TEXT("CrowdTime"), CrowdAnimTime);
		CrowdGiantBannerMid->SetVectorParameterValue(TEXT("HomePrimaryColor"), CrowdHomePrimary);
		CrowdGiantBannerMid->SetVectorParameterValue(TEXT("HomeSecondaryColor"), CrowdHomeSecondary);
	}
}

void AFM27LiveBridgeActor::UpdateCrowdAtmosphere(float DeltaTime)
{
	const float Dt = FMath::Clamp(DeltaTime, 0.001f, 0.08f);
	CrowdAnimTime += Dt;
	if (CrowdAnimTime > 3600.0f)
	{
		CrowdAnimTime = FMath::Fmod(CrowdAnimTime, 3600.0f);
	}
	if (IsValid(CrowdSpectatorMid))
	{
		CrowdSpectatorMid->SetScalarParameterValue(TEXT("CrowdTime"), CrowdAnimTime);
	}
	if (IsValid(CrowdFlagMid))
	{
		CrowdFlagMid->SetScalarParameterValue(TEXT("CrowdTime"), CrowdAnimTime);
	}
	if (IsValid(CrowdGiantBannerMid))
	{
		CrowdGiantBannerMid->SetScalarParameterValue(TEXT("CrowdTime"), CrowdAnimTime);
	}

	const float WindYawRad = FMath::DegreesToRadians(WindDirectionDeg);
	const float WindStrength = (ManualWindStrengthOverride >= 0.0f)
		? FMath::Clamp(ManualWindStrengthOverride, 0.05f, 1.0f)
		: FMath::Clamp(CachedWindStrength, 0.22f, 1.0f);
	const FVector WindVecCm(FMath::Cos(WindYawRad) * (160.0 + 360.0 * WindStrength),
		FMath::Sin(WindYawRad) * (160.0 + 360.0 * WindStrength),
		0.0);

	// 1. Emit & advance volumetric flare smoke plumes
	if (CrowdFlareEmitters.Num() > 0 && IsValid(CrowdFlareSmokeISM))
	{
		static constexpr int32 MaxSmokePuffs = 384;
		for (int32 i = 0; i < CrowdFlareEmitters.Num(); ++i)
		{
			FCrowdFlareEmitter& Em = CrowdFlareEmitters[i];
			Em.EmitAccum += Dt * 8.5f; // ~8.5 puffs/sec per flare -> rich continuous drifting plume
			while (Em.EmitAccum >= 1.0f)
			{
				Em.EmitAccum -= 1.0f;
				if (CrowdSmokePuffs.Num() >= MaxSmokePuffs)
				{
					CrowdSmokePuffs.RemoveAtSwap(0, 1, EAllowShrinking::No);
				}
				const float J1 = FMath::FRandRange(-45.0f, 45.0f);
				const float J2 = FMath::FRandRange(-45.0f, 45.0f);
				FCrowdSmokePuff Puff;
				Puff.PosCm = Em.PosCm + FVector(J1, J2, FMath::FRandRange(15.0f, 55.0f));
				Puff.VelCm = WindVecCm * FMath::FRandRange(0.75f, 1.25f) + FVector(FMath::FRandRange(-40.0f, 40.0f), FMath::FRandRange(-40.0f, 40.0f), FMath::FRandRange(155.0f, 245.0f));
				// Mix flare pyro color toward warm smoky haze as it rises
				Puff.Color = FLinearColor::LerpUsingHSV(Em.Color, FLinearColor(0.88f, 0.86f, 0.82f, 1.0f), FMath::FRandRange(0.18f, 0.42f));
				Puff.Age = 0.0f;
				Puff.MaxAge = FMath::FRandRange(4.8f, 7.6f);
				// SM_WeatherParticleQuad is a 1 cm crossed-quad: scale 230..340 -> 2.3..3.4 m initial puff, expanding to 9..15 m billowing stadium haze
				Puff.StartScale = FMath::FRandRange(230.0f, 350.0f);
				Puff.EndScale = FMath::FRandRange(920.0f, 1520.0f);
				Puff.PeakOpacity = FMath::FRandRange(0.56f, 0.78f);
				Puff.YawDeg = FMath::FRandRange(0.0f, 360.0f);
				CrowdSmokePuffs.Add(Puff);
			}
		}

		// Subtle pyro flicker on MegaLights point lights
		for (int32 i = 0; i < CrowdFlareLights.Num(); ++i)
		{
			if (APointLight* PL = CrowdFlareLights[i]; IsValid(PL))
			{
				if (UPointLightComponent* Comp = Cast<UPointLightComponent>(PL->GetLightComponent()))
				{
					const float Flicker = 0.82f + 0.18f * FMath::Sin(CrowdAnimTime * 19.0f + i * 2.1f) * FMath::Cos(CrowdAnimTime * 11.3f);
					Comp->SetIntensity(220000.0f * Flicker);
				}
			}
		}
	}

	// Update smoke puff simulation & upload to ISM
	if (IsValid(CrowdFlareSmokeISM))
	{
		for (int32 i = CrowdSmokePuffs.Num() - 1; i >= 0; --i)
		{
			FCrowdSmokePuff& P = CrowdSmokePuffs[i];
			P.Age += Dt;
			if (P.Age >= P.MaxAge)
			{
				CrowdSmokePuffs.RemoveAtSwap(i, 1, EAllowShrinking::No);
				continue;
			}
			// Buoyancy decays smoothly while wind carries plume horizontally across stands/pitch
			P.VelCm.Z = FMath::Lerp(P.VelCm.Z, 42.0, static_cast<double>(Dt * 0.45f));
			P.VelCm.X = FMath::Lerp(P.VelCm.X, WindVecCm.X, static_cast<double>(Dt * 0.65f));
			P.VelCm.Y = FMath::Lerp(P.VelCm.Y, WindVecCm.Y, static_cast<double>(Dt * 0.65f));
			P.PosCm += P.VelCm * static_cast<double>(Dt);
			P.YawDeg += 14.0f * Dt;
		}

		const int32 ActiveSmoke = CrowdSmokePuffs.Num();
		if (ActiveSmoke > 0)
		{
			TArray<FTransform> Xforms;
			Xforms.Reserve(ActiveSmoke);
			for (const FCrowdSmokePuff& P : CrowdSmokePuffs)
			{
				const float Frac = FMath::Clamp(P.Age / FMath::Max(P.MaxAge, 0.01f), 0.0f, 1.0f);
				const float S = FMath::Lerp(P.StartScale, P.EndScale, FMath::Pow(Frac, 0.72f));
				Xforms.Emplace(FRotator(0.0, P.YawDeg, 0.0).Quaternion(), P.PosCm, FVector(S, S, S * 0.85f));
			}
			CrowdFlareSmokeISM->ClearInstances();
			CrowdFlareSmokeISM->SetNumCustomDataFloats(4);
			CrowdFlareSmokeISM->AddInstances(Xforms, false, true);
			for (int32 i = 0; i < ActiveSmoke; ++i)
			{
				const FCrowdSmokePuff& P = CrowdSmokePuffs[i];
				const float Frac = FMath::Clamp(P.Age / FMath::Max(P.MaxAge, 0.01f), 0.0f, 1.0f);
				const float FadeIn = FMath::Clamp(Frac / 0.14f, 0.0f, 1.0f);
				const float FadeOut = FMath::Pow(1.0f - Frac, 1.35f);
				float Cd[4] = { P.Color.R, P.Color.G, P.Color.B, P.PeakOpacity * FadeIn * FadeOut };
				CrowdFlareSmokeISM->SetCustomData(i, TArrayView<const float>(Cd, 4), (i == ActiveSmoke - 1));
			}
			CrowdFlareSmokeISM->SetVisibility(true, false);
			CrowdFlareSmokeISM->MarkRenderStateDirty();
			bCrowdSmokeHadInstances = true;
		}
		else if (bCrowdSmokeHadInstances)
		{
			CrowdFlareSmokeISM->ClearInstances();
			CrowdFlareSmokeISM->SetVisibility(false, false);
			CrowdFlareSmokeISM->MarkRenderStateDirty();
			bCrowdSmokeHadInstances = false;
		}
	}

	// 2. Update confetti celebration burst
	if (IsValid(CrowdConfettiISM))
	{
		for (int32 i = CrowdConfettiPieces.Num() - 1; i >= 0; --i)
		{
			FCrowdConfettiPiece& C = CrowdConfettiPieces[i];
			C.Age += Dt;
			if (C.Age >= C.MaxAge || C.PosCm.Z < 3.0)
			{
				CrowdConfettiPieces.RemoveAtSwap(i, 1, EAllowShrinking::No);
				continue;
			}
			C.VelCm.X = FMath::Lerp(C.VelCm.X, WindVecCm.X * 0.85, static_cast<double>(Dt * 1.1f));
			C.VelCm.Y = FMath::Lerp(C.VelCm.Y, WindVecCm.Y * 0.85, static_cast<double>(Dt * 1.1f));
			C.VelCm.Z = FMath::Lerp(C.VelCm.Z, -135.0, static_cast<double>(Dt * 1.6f));
			const float Flutter = FMath::Sin(C.Age * C.TumbleRate + C.Phase) * 45.0f;
			C.PosCm += (C.VelCm + FVector(Flutter, -Flutter * 0.7f, 0.0)) * static_cast<double>(Dt);
		}
		const int32 ActiveConf = CrowdConfettiPieces.Num();
		if (ActiveConf > 0)
		{
			TArray<FTransform> Xforms;
			Xforms.Reserve(ActiveConf);
			for (const FCrowdConfettiPiece& C : CrowdConfettiPieces)
			{
				const FRotator Rot(C.Age * 140.0f * C.TumbleRate, C.Phase * 57.3f + C.Age * 90.0f, C.Age * 110.0f);
				Xforms.Emplace(Rot.Quaternion(), C.PosCm, FVector(2.6, 2.6, 2.6));
			}
			CrowdConfettiISM->ClearInstances();
			CrowdConfettiISM->SetNumCustomDataFloats(4);
			CrowdConfettiISM->AddInstances(Xforms, false, true);
			for (int32 i = 0; i < ActiveConf; ++i)
			{
				const FCrowdConfettiPiece& C = CrowdConfettiPieces[i];
				float Cd[4] = { C.Color.R, C.Color.G, C.Color.B, 1.0f };
				CrowdConfettiISM->SetCustomData(i, TArrayView<const float>(Cd, 4), (i == ActiveConf - 1));
			}
			CrowdConfettiISM->SetVisibility(true, false);
			CrowdConfettiISM->MarkRenderStateDirty();
			bCrowdConfettiHadInstances = true;
		}
		else if (bCrowdConfettiHadInstances)
		{
			CrowdConfettiISM->ClearInstances();
			CrowdConfettiISM->SetVisibility(false, false);
			CrowdConfettiISM->MarkRenderStateDirty();
			bCrowdConfettiHadInstances = false;
		}
	}
}

void AFM27LiveBridgeActor::SetCrowdMoods(int32 InHomeMood, int32 InAwayMood)
{
	HomeCrowdMood = FMath::Clamp(InHomeMood, 0, 68);
	AwayCrowdMood = FMath::Clamp(InAwayMood, 0, 68);
	UpdateCrowdShaderParams();
}

void AFM27LiveBridgeActor::SetCrowdAttendance(float InHomeAttendance01, float InAwayAttendance01)
{
	HomeTargetAttendance = FMath::Clamp(InHomeAttendance01, 0.0f, 1.0f);
	AwayTargetAttendance = FMath::Clamp(InAwayAttendance01, 0.0f, 1.0f);
	UpdateCrowdShaderParams();
}

void AFM27LiveBridgeActor::SetCrowdTendencyFlags(int32 FlagsMask)
{
	CrowdTendencyFlagsMask = FlagsMask;
	RebuildCrowdTendencyProps();
	if ((FlagsMask & 2) != 0)
	{
		TriggerCrowdConfettiBurst(900);
	}
	UpdateCrowdShaderParams();
}

void AFM27LiveBridgeActor::SetCrowdTeamColors(
	const FLinearColor& HomePrimary,
	const FLinearColor& HomeSecondary,
	const FLinearColor& AwayPrimary,
	const FLinearColor& AwaySecondary)
{
	CrowdHomePrimary = HomePrimary;
	CrowdHomeSecondary = HomeSecondary;
	CrowdAwayPrimary = AwayPrimary;
	CrowdAwaySecondary = AwaySecondary;
	RebuildCrowdTendencyProps();
	UpdateCrowdShaderParams();
}

void AFM27LiveBridgeActor::SetWindDirectionDeg(float InYawDeg, float InStrength01)
{
	WindDirectionDeg = InYawDeg;
	ManualWindStrengthOverride = FMath::Clamp(InStrength01, 0.0f, 1.0f);
	UpdateCrowdShaderParams();
}

void AFM27LiveBridgeActor::TriggerCrowdConfettiBurst(int32 Count)
{
	InitializeCrowdComponents();
	if (!IsValid(CrowdConfettiISM))
	{
		return;
	}
	static constexpr int32 MaxConfetti = 1500;
	const int32 SpawnNum = FMath::Clamp(Count, 10, MaxConfetti);
	for (int32 i = 0; i < SpawnNum; ++i)
	{
		if (CrowdConfettiPieces.Num() >= MaxConfetti)
		{
			CrowdConfettiPieces.RemoveAtSwap(0, 1, EAllowShrinking::No);
		}
		// Spawn confetti along North, West, and East lower-tier rims drifting over the touchlines
		FVector Origin;
		if (CachedFlareAnchorPos.Num() > 0 && (i % 2 == 0))
		{
			const FVector& A = CachedFlareAnchorPos[i % CachedFlareAnchorPos.Num()];
			Origin = A + FVector(FMath::FRandRange(-900.0f, 900.0f), FMath::FRandRange(-400.0f, 400.0f), FMath::FRandRange(220.0f, 950.0f));
		}
		else
		{
			const float X = FMath::FRandRange(-5200.0f, 5200.0f);
			const float Y = FMath::FRandRange(2800.0f, 5200.0f);
			Origin = FVector(X, Y, FMath::FRandRange(550.0f, 1650.0f));
		}
		FCrowdConfettiPiece C;
		C.PosCm = Origin;
		C.VelCm = FVector(FMath::FRandRange(-120.0f, 120.0f), FMath::FRandRange(-240.0f, 60.0f), FMath::FRandRange(40.0f, 220.0f));
		const int32 Pal = i % 4;
		C.Color = (Pal == 0) ? CrowdHomePrimary : ((Pal == 1) ? CrowdHomeSecondary : ((Pal == 2) ? FLinearColor(0.98f, 0.96f, 0.90f, 1.0f) : FLinearColor(0.96f, 0.80f, 0.22f, 1.0f)));
		C.Age = 0.0f;
		C.MaxAge = FMath::FRandRange(5.5f, 9.0f);
		C.Phase = FMath::FRandRange(0.0f, 6.28f);
		C.TumbleRate = FMath::FRandRange(2.2f, 5.2f);
		CrowdConfettiPieces.Add(C);
	}
}

void AFM27LiveBridgeActor::AdvanceAtmosphereForTest(float TotalSeconds, int32 Steps)
{
	const int32 N = FMath::Clamp(Steps, 1, 240);
	const float Dt = FMath::Clamp(TotalSeconds / static_cast<float>(N), 0.005f, 0.08f);
	for (int32 i = 0; i < N; ++i)
	{
		UpdateCrowdAtmosphere(Dt);
		UpdateReactiveStadiumSystems(Dt);
		UpdateTurfDebris(Dt);
		UpdateBreathVapor(Dt);
	}
}

void AFM27LiveBridgeActor::SetRoofCutawayOverride(bool bEnabled, float CutYCm, float MinZCm)
{
	bEnableRoofCutaway = bEnabled;
	RoofCutawayYCm = CutYCm;
	RoofCutawayMinZCm = MinZCm;
	UpdateStadiumRoofCutawayMpc(bEnableRoofCutaway && CameraMode == 0 && bUseTvGantryCamera && IsValid(CustomStadiumActor));
}

FString AFM27LiveBridgeActor::GetSpawnedCrowdStats() const
{
	return FString::Printf(
		TEXT("stadium=%s total=%d home=%d away=%d mode=%s flags=%d banners=%d flares=%d smoke=%d confetti=%d"),
		*ActiveStadiumLabel,
		SpawnedCrowdTotalCount,
		SpawnedCrowdHomeCount,
		SpawnedCrowdAwayCount,
		bCrowdUsedCSectionMeshes ? TEXT("C_section") : TEXT("geometry_fallback"),
		SpawnedCrowdFlagCount,
		SpawnedCrowdBannerCount,
		CrowdFlareEmitters.Num(),
		CrowdSmokePuffs.Num(),
		CrowdConfettiPieces.Num());
}

// ============================================================================
// Phase 3B: Match-Reactive Emissive LED Perimeter & Dynamic Jumbotrons,
// MegaLights Colored Bounce, BallContact Pitch-Furniture Physics,
// NOAA Physical Sun Position, and IsWinterBall Swap
// ============================================================================

namespace
{
	// Compact 5x7 uppercase/digit/symbol bitmap font (each row is 5 LSB bits, MSB=leftmost pixel)
	static void GetGlyph5x7(TCHAR Ch, uint8 OutRows[7])
	{
		for (int32 r = 0; r < 7; ++r) { OutRows[r] = 0; }
		const TCHAR U = FChar::ToUpper(Ch);
		static const struct { TCHAR C; uint8 R[7]; } Table[] = {
			{ '0', {0x0E,0x11,0x13,0x15,0x19,0x11,0x0E} },
			{ '1', {0x04,0x0C,0x04,0x04,0x04,0x04,0x0E} },
			{ '2', {0x0E,0x11,0x01,0x06,0x08,0x10,0x1F} },
			{ '3', {0x1F,0x02,0x04,0x06,0x01,0x11,0x0E} },
			{ '4', {0x02,0x06,0x0A,0x12,0x1F,0x02,0x02} },
			{ '5', {0x1F,0x10,0x1E,0x01,0x01,0x11,0x0E} },
			{ '6', {0x06,0x08,0x10,0x1E,0x11,0x11,0x0E} },
			{ '7', {0x1F,0x01,0x02,0x04,0x08,0x08,0x08} },
			{ '8', {0x0E,0x11,0x11,0x0E,0x11,0x11,0x0E} },
			{ '9', {0x0E,0x11,0x11,0x0F,0x01,0x02,0x0C} },
			{ 'A', {0x0E,0x11,0x11,0x1F,0x11,0x11,0x11} },
			{ 'B', {0x1E,0x11,0x11,0x1E,0x11,0x11,0x1E} },
			{ 'C', {0x0E,0x11,0x10,0x10,0x10,0x11,0x0E} },
			{ 'D', {0x1C,0x12,0x11,0x11,0x11,0x12,0x1C} },
			{ 'E', {0x1F,0x10,0x10,0x1E,0x10,0x10,0x1F} },
			{ 'F', {0x1F,0x10,0x10,0x1E,0x10,0x10,0x10} },
			{ 'G', {0x0E,0x11,0x10,0x17,0x11,0x11,0x0F} },
			{ 'H', {0x11,0x11,0x11,0x1F,0x11,0x11,0x11} },
			{ 'I', {0x0E,0x04,0x04,0x04,0x04,0x04,0x0E} },
			{ 'J', {0x07,0x02,0x02,0x02,0x02,0x12,0x0C} },
			{ 'K', {0x11,0x12,0x14,0x18,0x14,0x12,0x11} },
			{ 'L', {0x10,0x10,0x10,0x10,0x10,0x10,0x1F} },
			{ 'M', {0x11,0x1B,0x15,0x15,0x11,0x11,0x11} },
			{ 'N', {0x11,0x19,0x15,0x13,0x11,0x11,0x11} },
			{ 'O', {0x0E,0x11,0x11,0x11,0x11,0x11,0x0E} },
			{ 'P', {0x1E,0x11,0x11,0x1E,0x10,0x10,0x10} },
			{ 'Q', {0x0E,0x11,0x11,0x11,0x15,0x12,0x0D} },
			{ 'R', {0x1E,0x11,0x11,0x1E,0x14,0x12,0x11} },
			{ 'S', {0x0F,0x10,0x10,0x0E,0x01,0x01,0x1E} },
			{ 'T', {0x1F,0x04,0x04,0x04,0x04,0x04,0x04} },
			{ 'U', {0x11,0x11,0x11,0x11,0x11,0x11,0x0E} },
			{ 'V', {0x11,0x11,0x11,0x11,0x11,0x0A,0x04} },
			{ 'W', {0x11,0x11,0x11,0x15,0x15,0x1B,0x11} },
			{ 'X', {0x11,0x11,0x0A,0x04,0x0A,0x11,0x11} },
			{ 'Y', {0x11,0x11,0x0A,0x04,0x04,0x04,0x04} },
			{ 'Z', {0x1F,0x01,0x02,0x04,0x08,0x10,0x1F} },
			{ ':', {0x00,0x04,0x04,0x00,0x04,0x04,0x00} },
			{ '-', {0x00,0x00,0x00,0x1F,0x00,0x00,0x00} },
			{ '!', {0x04,0x04,0x04,0x04,0x04,0x00,0x04} },
			{ '+', {0x00,0x04,0x04,0x1F,0x04,0x04,0x00} },
		};
		for (const auto& Entry : Table)
		{
			if (Entry.C == U)
			{
				FMemory::Memcpy(OutRows, Entry.R, 7);
				return;
			}
		}
	}

	static FColor LinearToSrgbColor8(const FLinearColor& C)
	{
		return C.ToFColor(true);
	}
}

void AFM27LiveBridgeActor::InitializeReactiveStadiumSystems()
{
	UWorld* World = GetWorld();
	if (!World)
	{
		return;
	}

	// 1. Dynamic 512x256 Jumbotron / Scoreboard texture + MID
	static constexpr int32 JumboW = 512;
	static constexpr int32 JumboH = 256;
	if (!IsValid(JumbotronTex))
	{
		JumbotronTex = UTexture2D::CreateTransient(JumboW, JumboH, PF_B8G8R8A8);
		if (JumbotronTex)
		{
			JumbotronTex->SRGB = true;
			JumbotronTex->Filter = TF_Bilinear;
			JumbotronTex->AddressX = TA_Clamp;
			JumbotronTex->AddressY = TA_Clamp;
			JumbotronTex->NeverStream = true;
			JumbotronTex->UpdateResource();
		}
		JumbotronPixels.SetNumZeroed(JumboW * JumboH);
	}
	if (!IsValid(JumbotronMid) && JumbotronBaseMaterial)
	{
		JumbotronMid = UMaterialInstanceDynamic::Create(JumbotronBaseMaterial, this);
		if (JumbotronMid && JumbotronTex)
		{
			JumbotronMid->SetTextureParameterValue(TEXT("ScoreboardTex"), JumbotronTex);
		}
	}
	if (!IsValid(LedPerimeterMid) && LedPerimeterBaseMaterial)
	{
		LedPerimeterMid = UMaterialInstanceDynamic::Create(LedPerimeterBaseMaterial, this);
	}

	// 2. Spawn pitchside reactive LED perimeter panels (North, West, East — open corners for corner flags!)
	if (bEnableReactiveLEDs && LedPerimeterActors.Num() == 0 && LedPerimeterMeshAsset && IsValid(LedPerimeterMid))
	{
		auto SpawnLedSeg = [&](const FVector& Loc, const FRotator& Rot, const FVector& Scale)
		{
			FActorSpawnParameters Sp;
			Sp.ObjectFlags |= RF_Transient;
			Sp.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
			if (AStaticMeshActor* Panel = World->SpawnActor<AStaticMeshActor>(AStaticMeshActor::StaticClass(), Loc, Rot, Sp))
			{
				if (UStaticMeshComponent* Smc = Panel->GetStaticMeshComponent())
				{
					Smc->SetMobility(EComponentMobility::Movable);
					Smc->SetStaticMesh(LedPerimeterMeshAsset);
					Smc->SetMaterial(0, LedPerimeterMid);
					Smc->SetCastShadow(true);
					Smc->SetCollisionEnabled(ECollisionEnabled::NoCollision);
				}
				Panel->SetActorScale3D(Scale);
				LedPerimeterActors.Add(Panel);
			}
		};

		// North touchline (Y = +3650 cm, facing -Y toward pitch/camera, 10 segments x 10.2 m = 102 m)
		for (int32 i = 0; i < 10; ++i)
		{
			const double X = -4590.0 + static_cast<double>(i) * 1020.0;
			SpawnLedSeg(FVector(X, 3650.0, 1.0), FRotator(0.0, 0.0, 0.0), FVector(10.16, 1.0, 1.0));
		}
		// West & East goal-ends (X = ±5560 cm, facing inward toward pitch, 6 segments x 10.6 m = 63.6 m)
		for (int32 i = 0; i < 6; ++i)
		{
			const double Y = -2650.0 + static_cast<double>(i) * 1060.0;
			SpawnLedSeg(FVector(-5560.0, Y, 1.0), FRotator(0.0, 90.0, 0.0), FVector(10.56, 1.0, 1.0));
			SpawnLedSeg(FVector(5560.0, Y, 1.0), FRotator(0.0, -90.0, 0.0), FVector(10.56, 1.0, 1.0));
		}
	}

	// 3. Spawn 7 uniform, non-overlapping MegaLights ARectLight colored bounce strips along North/West/East LEDs
	if (bEnableReactiveLEDs && LedBounceLights.Num() == 0)
	{
		struct FBounceSpec { FVector Pos; FRotator Rot; float Width; };
		static const FBounceSpec Specs[7] = {
			{ FVector(-3900.0, 3620.0, 48.0), FRotator(-14.0, -90.0, 0.0), 1960.0f },
			{ FVector(-1950.0, 3620.0, 48.0), FRotator(-14.0, -90.0, 0.0), 1960.0f },
			{ FVector(    0.0, 3620.0, 48.0), FRotator(-14.0, -90.0, 0.0), 1960.0f },
			{ FVector( 1950.0, 3620.0, 48.0), FRotator(-14.0, -90.0, 0.0), 1960.0f },
			{ FVector( 3900.0, 3620.0, 48.0), FRotator(-14.0, -90.0, 0.0), 1960.0f },
			{ FVector(-5530.0,    0.0, 48.0), FRotator(-14.0,   0.0, 0.0), 3200.0f },
			{ FVector( 5530.0,    0.0, 48.0), FRotator(-14.0, 180.0, 0.0), 3200.0f },
		};
		for (int32 i = 0; i < 7; ++i)
		{
			FActorSpawnParameters Sp;
			Sp.ObjectFlags |= RF_Transient;
			Sp.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
			if (ARectLight* RL = World->SpawnActor<ARectLight>(ARectLight::StaticClass(), Specs[i].Pos, Specs[i].Rot, Sp))
			{
				if (URectLightComponent* Comp = Cast<URectLightComponent>(RL->GetLightComponent()))
				{
					Comp->SetMobility(EComponentMobility::Movable);
					Comp->SetIntensityUnits(ELightUnits::Lumens);
					Comp->SetIntensity(36000.0f);
					Comp->SetSourceWidth(Specs[i].Width);
					Comp->SetSourceHeight(80.0f);
					Comp->SetAttenuationRadius(1120.0f);
					Comp->SetBarnDoorAngle(72.0f);
					Comp->SetBarnDoorLength(18.0f);
					Comp->SetLightColor(CrowdHomePrimary);
					Comp->SetCastShadows(false);
					Comp->bAllowMegaLights = true;
					Comp->MegaLightsShadowMethod = EMegaLightsShadowMethod::RayTracing;
				}
				LedBounceLights.Add(RL);
			}
		}
	}

	RenderJumbotronTexture();
	UpdateReactiveStadiumSystems(0.016f);
}

void AFM27LiveBridgeActor::DestroyReactiveStadiumSystems()
{
	for (const TWeakObjectPtr<UStaticMeshComponent>& WeakSmc : HiddenGlbAdboardComps)
	{
		if (UStaticMeshComponent* Smc = WeakSmc.Get())
		{
			Smc->SetHiddenInGame(false, false);
		}
	}
	HiddenGlbAdboardComps.Empty();

	for (AStaticMeshActor* Act : LedPerimeterActors)
	{
		if (IsValid(Act))
		{
			Act->Destroy();
		}
	}
	LedPerimeterActors.Empty();

	if (IsValid(FasciaScoreboardActor))
	{
		FasciaScoreboardActor->Destroy();
		FasciaScoreboardActor = nullptr;
	}

	for (ARectLight* RL : LedBounceLights)
	{
		if (IsValid(RL))
		{
			RL->Destroy();
		}
	}
	LedBounceLights.Empty();
	JumbotronTex = nullptr;
	JumbotronPixels.Empty();
	LedPerimeterMid = nullptr;
	JumbotronMid = nullptr;
	BallMid = nullptr;
	GoalPostMids.Empty();
	for (int32 i = 0; i < 4; ++i)
	{
		CornerFlagPoleMids[i] = nullptr;
		CornerFlagClothMids[i] = nullptr;
	}
}

void AFM27LiveBridgeActor::SyncStadiumAdboardsAndScreens(AActor* TargetStadiumActor)
{
	for (const TWeakObjectPtr<UStaticMeshComponent>& WeakSmc : HiddenGlbAdboardComps)
	{
		if (UStaticMeshComponent* Smc = WeakSmc.Get())
		{
			Smc->SetHiddenInGame(false, false);
		}
	}
	HiddenGlbAdboardComps.Empty();
	if (IsValid(FasciaScoreboardActor))
	{
		FasciaScoreboardActor->Destroy();
		FasciaScoreboardActor = nullptr;
	}
	SkinnedGlbJumbotronCount = 0;
	HiddenGlbAdboardCount = 0;

	if (!bEnableReactiveLEDs)
	{
		for (AStaticMeshActor* Act : LedPerimeterActors)
		{
			if (IsValid(Act)) { Act->SetActorHiddenInGame(true); }
		}
		for (ARectLight* RL : LedBounceLights)
		{
			if (IsValid(RL))
			{
				if (URectLightComponent* Comp = Cast<URectLightComponent>(RL->GetLightComponent())) { Comp->SetIntensity(0.0f); }
			}
		}
		return;
	}
	InitializeReactiveStadiumSystems();
	for (AStaticMeshActor* Act : LedPerimeterActors)
	{
		if (IsValid(Act)) { Act->SetActorHiddenInGame(false); }
	}

	// Hide static pitchside adboards on DefaultStadiumRoot if active, or overlapping low-Z GLB pitchside adboards
	if (IsValid(TargetStadiumActor))
	{
		TArray<AActor*> Actors;
		Actors.Add(TargetStadiumActor);
		TargetStadiumActor->GetAttachedActors(Actors, false, true);
		for (AActor* A : Actors)
		{
			if (!IsValid(A))
			{
				continue;
			}
			FString Label;
#if WITH_EDITOR
			Label = A->GetActorLabel();
#else
			Label = A->GetName();
#endif
			TArray<UStaticMeshComponent*> Smcs;
			A->GetComponents<UStaticMeshComponent>(Smcs);
			for (UStaticMeshComponent* Smc : Smcs)
			{
				if (!IsValid(Smc) || !Smc->GetStaticMesh())
				{
					continue;
				}
				const FString Tag = (Smc->ComponentTags.Num() > 0) ? Smc->ComponentTags[0].ToString() : Label;
				const FString LowerTag = Tag.ToLower();
				const FBox Box = Smc->Bounds.GetBox();

				bool bIsScreenSlot = LowerTag.Contains(TEXT("scoreboard")) || LowerTag.Contains(TEXT("jumbotron")) || LowerTag.Contains(TEXT("elbd"));
				bool bSkinnedThisComp = false;
				bool bIsPitchsideAdSlot = LowerTag.StartsWith(TEXT("adboard_")) || LowerTag.Contains(TEXT("ad_st")) || LowerTag.Contains(TEXT("ad_banner"));
				const TArray<FStaticMaterial>& StaticMats = Smc->GetStaticMesh()->GetStaticMaterials();
				for (int32 m = 0; m < StaticMats.Num(); ++m)
				{
					const FString ML = StaticMats[m].MaterialSlotName.ToString().ToLower();
					if (ML.Contains(TEXT("elbd")) || ML.Contains(TEXT("scoreboard")) || ML.Contains(TEXT("jumbotron")))
					{
						bIsScreenSlot = true;
						if (IsValid(JumbotronMid) && Box.Max.Z > 450.0)
						{
							Smc->SetMaterial(m, JumbotronMid);
							bSkinnedThisComp = true;
							++SkinnedGlbJumbotronCount;
						}
					}
					if (ML.Contains(TEXT("sgbd")) || ML.Contains(TEXT("adboar")) || ML.StartsWith(TEXT("ads")))
					{
						bIsPitchsideAdSlot = true;
					}
				}
				if (bIsScreenSlot && !bSkinnedThisComp && IsValid(JumbotronMid) && Box.Max.Z > 450.0)
				{
					Smc->SetMaterial(0, JumbotronMid);
					++SkinnedGlbJumbotronCount;
				}

				// Hide only low pitchside static adboards (Z < 190 cm) near our LED ring so zero Z-fighting
				const bool bNearPitchPerimeter = (Box.Min.Z < 150.0 && Box.Max.Z < 210.0)
					&& (Box.Max.X > -6050.0 && Box.Min.X < 6050.0)
					&& (Box.Max.Y > -4250.0 && Box.Min.Y < 4250.0);
				if (bIsPitchsideAdSlot && bNearPitchPerimeter)
				{
					Smc->SetHiddenInGame(true, false);
					HiddenGlbAdboardComps.Add(Smc);
					++HiddenGlbAdboardCount;
				}
			}
		}
	}

	// Mount a sleek North-stand fascia live scoreboard ribbon (visible in every TV gantry broadcast frame,
	// giving Anfield, Leicester, Emirates, etc. a crisp live clock/score/event display even when GLB screens sit off-frame!)
	if (UWorld* World = GetWorld(); World && LedPerimeterMeshAsset && IsValid(JumbotronMid))
	{
		FActorSpawnParameters Sp;
		Sp.ObjectFlags |= RF_Transient;
		Sp.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
		// Placed cleanly above the North lower touchline wall (Y=+3920, Z=860 cm? Wait: check clearance across stadiums:
		// North stands start around Y=4000..4500 cm and rise to Z=1200..3200 cm, so a sleek mid-tier fascia scoreboard
		// mounted at Y=+4020, Z=890 cm or corner scoreboard at X=+5560, Y=+3480, Z=420 cm never clips spectators!
		// Even better: place a crisp broadcast corner LED scoreboard pylon right behind the North-East corner at (4350, 3820, 120) or North center fascia at (0, 3720, 102)!)
		// Let's place a sleek 820 x 210 cm live stadium scoreboard right above the North-East corner tunnel (X=3400, Y=3740, Z=102 cm — sits flush atop the LED perimeter!).
		if (AStaticMeshActor* Sb = World->SpawnActor<AStaticMeshActor>(AStaticMeshActor::StaticClass(), FVector(0.0, 3710.0, 102.0), FRotator(0.0, 0.0, 0.0), Sp))
		{
			if (UStaticMeshComponent* Smc = Sb->GetStaticMeshComponent())
			{
				Smc->SetMobility(EComponentMobility::Movable);
				Smc->SetStaticMesh(LedPerimeterMeshAsset);
				Smc->SetMaterial(0, JumbotronMid);
				Smc->SetCastShadow(false);
				Smc->SetCollisionEnabled(ECollisionEnabled::NoCollision);
			}
			// 7.2 m wide x 2.1 m tall sleek live broadcast scoreboard sitting cleanly above center North perimeter
			Sb->SetActorScale3D(FVector(7.2, 1.1, 2.2));
			FasciaScoreboardActor = Sb;
		}
	}

	UE_LOG(LogFM27LiveBridge, Log, TEXT("SyncStadiumAdboardsAndScreens(%s): led_panels=%d, bounce_lights=%d, skinned_glb_screens=%d, hidden_glb_ads=%d"),
		*ActiveStadiumLabel, LedPerimeterActors.Num(), LedBounceLights.Num(), SkinnedGlbJumbotronCount, HiddenGlbAdboardCount);
}

void AFM27LiveBridgeActor::RenderJumbotronTexture()
{
	if (!IsValid(JumbotronTex))
	{
		return;
	}
	static constexpr int32 W = 512;
	static constexpr int32 H = 256;
	if (JumbotronPixels.Num() != W * H)
	{
		JumbotronPixels.SetNumZeroed(W * H);
	}

	auto FillRect = [&](int32 X0, int32 Y0, int32 X1, int32 Y1, const FColor& Col)
	{
		X0 = FMath::Clamp(X0, 0, W);
		Y0 = FMath::Clamp(Y0, 0, H);
		X1 = FMath::Clamp(X1, 0, W);
		Y1 = FMath::Clamp(Y1, 0, H);
		for (int32 y = Y0; y < Y1; ++y)
		{
			FColor* Row = &JumbotronPixels[y * W];
			for (int32 x = X0; x < X1; ++x)
			{
				Row[x] = Col;
			}
		}
	};
	auto DrawText = [&](const FString& Str, int32 StartX, int32 StartY, int32 Scale, const FColor& Col)
	{
		int32 CurX = StartX;
		for (int32 i = 0; i < Str.Len(); ++i)
		{
			uint8 Rows[7];
			GetGlyph5x7(Str[i], Rows);
			for (int32 r = 0; r < 7; ++r)
			{
				for (int32 c = 0; c < 5; ++c)
				{
					if ((Rows[r] & (1 << (4 - c))) != 0)
					{
						FillRect(CurX + c * Scale, StartY + r * Scale, CurX + (c + 1) * Scale, StartY + (r + 1) * Scale, Col);
					}
				}
			}
			CurX += 6 * Scale;
		}
	};

	const FColor BgDark(10, 14, 24, 255);
	const FColor HomeCol = LinearToSrgbColor8(CrowdHomePrimary);
	const FColor AwayCol = LinearToSrgbColor8(CrowdAwayPrimary);
	const FColor White(246, 248, 252, 255);
	const FColor Gold(252, 210, 32, 255);
	const FColor Amber(248, 178, 24, 255);
	const FColor Crimson(235, 26, 36, 255);
	const FColor Emerald(28, 206, 92, 255);

	FillRect(0, 0, W, H, BgDark);

	const FString ScoreLine = FString::Printf(TEXT("%s %d - %d %s"), *BoardHomeCode.Left(3).ToUpper(), BoardHomeScore, BoardAwayScore, *BoardAwayCode.Left(3).ToUpper());
	const FString ClockLine = FString::Printf(TEXT("%02d:%02d"), FMath::Clamp(BoardClockMin, 0, 130), FMath::Clamp(BoardClockSec, 0, 59));

	if (ActiveBoardEventMode == 0)
	{
		// Classic live TV stadium scoreboard: club color accents, big crisp score & match clock
		FillRect(0, 0, W / 2, 18, HomeCol);
		FillRect(W / 2, 0, W, 18, AwayCol);
		FillRect(0, H - 14, W, H, FColor(22, 30, 48, 255));
		FillRect(16, 48, 34, 152, HomeCol);
		FillRect(W - 34, 48, W - 16, 152, AwayCol);

		const int32 ScoreScale = 6;
		const int32 ScoreW = ScoreLine.Len() * 6 * ScoreScale;
		DrawText(ScoreLine, (W - ScoreW) / 2, 54, ScoreScale, White);

		FillRect(168, 156, 344, 224, FColor(20, 32, 54, 255));
		const int32 ClockScale = 6;
		const int32 ClockW = ClockLine.Len() * 6 * ClockScale;
		DrawText(ClockLine, (W - ClockW) / 2, 168, ClockScale, Gold);
	}
	else
	{
		FColor BannerBg = HomeCol;
		FColor Accent = Gold;
		FString Headline = TEXT("GOAL!");
		if (ActiveBoardEventMode == 2)
		{
			BannerBg = FColor(44, 18, 86, 255);
			Accent = Amber;
			Headline = TEXT("VAR CHECK");
		}
		else if (ActiveBoardEventMode == 3)
		{
			BannerBg = FColor(56, 44, 8, 255);
			Accent = Gold;
			Headline = TEXT("YELLOW CARD");
		}
		else if (ActiveBoardEventMode == 4)
		{
			BannerBg = FColor(115, 10, 14, 255);
			Accent = Crimson;
			Headline = TEXT("RED CARD");
		}
		else if (ActiveBoardEventMode == 5)
		{
			BannerBg = FColor(12, 62, 34, 255);
			Accent = Emerald;
			Headline = TEXT("SUBSTITUTION");
		}

		FillRect(0, 0, W, H, BannerBg);
		FillRect(0, 0, W, 16, Accent);
		FillRect(0, H - 16, W, H, Accent);
		FillRect(0, 16, 16, H - 16, Accent);
		FillRect(W - 16, 16, W, H - 16, Accent);

		const int32 HeadScale = (Headline.Len() <= 6) ? 10 : ((Headline.Len() <= 10) ? 7 : 6);
		const int32 HeadW = Headline.Len() * 6 * HeadScale;
		DrawText(Headline, FMath::Max(20, (W - HeadW) / 2), 44, HeadScale, White);

		// Bottom score + clock bar
		FillRect(24, 164, W - 24, 226, FColor(12, 16, 26, 255));
		const FString SubLine = FString::Printf(TEXT("%s  %s"), *ScoreLine, *ClockLine);
		const int32 SubScale = 4;
		const int32 SubW = SubLine.Len() * 6 * SubScale;
		DrawText(SubLine, FMath::Max(28, (W - SubW) / 2), 180, SubScale, Accent);
	}

	// Upload pixel buffer cleanly to GPU
	TArray<FColor>* PixelCopy = new TArray<FColor>(JumbotronPixels);
	FUpdateTextureRegion2D* Region = new FUpdateTextureRegion2D(0, 0, 0, 0, W, H);
	JumbotronTex->UpdateTextureRegions(
		0, 1, Region, W * sizeof(FColor), sizeof(FColor),
		reinterpret_cast<uint8*>(PixelCopy->GetData()),
		[PixelCopy](uint8* /*SrcData*/, const FUpdateTextureRegion2D* Regions)
		{
			delete Regions;
			delete PixelCopy;
		});
}

void AFM27LiveBridgeActor::UpdateReactiveStadiumSystems(float DeltaTime)
{
	const float Dt = FMath::Clamp(DeltaTime, 0.001f, 0.08f);
	LedAnimTime += Dt;
	if (LedAnimTime > 3600.0f)
	{
		LedAnimTime = FMath::Fmod(LedAnimTime, 3600.0f);
	}
	if (ActiveBoardEventMode != 0)
	{
		ActiveBoardEventTimer += Dt;
	}
	PostHitAge += Dt;
	HoardingHitAge += Dt;
	for (int32 i = 0; i < 4; ++i)
	{
		CornerFlagHitAge[i] += Dt;
	}

	// Exposure-compensated LED & Jumbotron emissive scale so boards stay crisp and readable across
	// Daylight (-13.6 EV), Golden Hour (-12.4 EV), Overcast, AND Night Floodlights (-8.25 EV)!
	const float EvScale = FMath::Pow(2.0f, -LastAutoExposureBias);
	const float LedEmissive = EvScale * ((EffectiveLightingMode == 3) ? 0.54f : ((EffectiveLightingMode == 2) ? 0.48f : 0.44f));
	const float JumboEmissive = EvScale * ((EffectiveLightingMode == 3) ? 0.48f : ((EffectiveLightingMode == 2) ? 0.46f : 0.42f));

	// 1. Update pitchside LED perimeter shader
	if (IsValid(LedPerimeterMid))
	{
		LedPerimeterMid->SetScalarParameterValue(TEXT("LedTime"), LedAnimTime);
		LedPerimeterMid->SetScalarParameterValue(TEXT("LedEventMode"), static_cast<float>(ActiveBoardEventMode));
		LedPerimeterMid->SetScalarParameterValue(TEXT("LedEventTimer"), ActiveBoardEventTimer);
		LedPerimeterMid->SetScalarParameterValue(TEXT("LedIntensity"), LedEmissive);
		LedPerimeterMid->SetVectorParameterValue(TEXT("HomeColor"), CrowdHomePrimary);
		LedPerimeterMid->SetVectorParameterValue(TEXT("HomeSecColor"), CrowdHomeSecondary);
		LedPerimeterMid->SetVectorParameterValue(TEXT("AwayColor"), CrowdAwayPrimary);
		LedPerimeterMid->SetVectorParameterValue(TEXT("HoardingHitPos"), FLinearColor(HoardingHitPosCm.X, HoardingHitPosCm.Y, HoardingHitPosCm.Z, 1.0f));
		LedPerimeterMid->SetScalarParameterValue(TEXT("HoardingHitAge"), HoardingHitAge);
	}
	if (IsValid(JumbotronMid))
	{
		JumbotronMid->SetScalarParameterValue(TEXT("ScreenEmissiveScale"), JumboEmissive);
	}

	// 2. Update colored MegaLights ARectLight perimeter bounce (vivid colored wet-turf & player reflections!)
	FLinearColor BounceColor = CrowdHomePrimary;
	float BounceBoost = 1.0f;
	if (ActiveBoardEventMode == 1)
	{
		const float Pulse = 0.65f + 0.35f * FMath::Sin(LedAnimTime * 14.0f);
		BounceColor = FLinearColor::LerpUsingHSV(CrowdHomePrimary, FLinearColor(1.0f, 0.85f, 0.18f, 1.0f), 0.35f * Pulse);
		BounceBoost = 2.4f;
	}
	else if (ActiveBoardEventMode == 2)
	{
		BounceColor = FLinearColor(0.95f, 0.62f, 0.12f, 1.0f);
		BounceBoost = 1.85f;
	}
	else if (ActiveBoardEventMode == 3)
	{
		BounceColor = FLinearColor(1.0f, 0.86f, 0.08f, 1.0f);
		BounceBoost = 1.95f;
	}
	else if (ActiveBoardEventMode == 4)
	{
		BounceColor = FLinearColor(0.98f, 0.05f, 0.08f, 1.0f);
		BounceBoost = 2.35f;
	}
	else if (ActiveBoardEventMode == 5)
	{
		BounceColor = FLinearColor(0.10f, 0.92f, 0.36f, 1.0f);
		BounceBoost = 1.75f;
	}
	else
	{
		const float Sweep = 0.5f + 0.5f * FMath::Sin(LedAnimTime * 0.8f);
		BounceColor = FLinearColor::LerpUsingHSV(CrowdHomePrimary, CrowdAwayPrimary, Sweep * 0.45f);
	}
	const float BaseBounceLumens = (EffectiveLightingMode == 3) ? 68000.0f : ((EffectiveLightingMode == 2) ? 38000.0f : 16000.0f);
	for (ARectLight* RL : LedBounceLights)
	{
		if (IsValid(RL))
		{
			if (URectLightComponent* Comp = Cast<URectLightComponent>(RL->GetLightComponent()))
			{
				Comp->SetLightColor(BounceColor);
				Comp->SetIntensity(bEnableReactiveLEDs ? (BaseBounceLumens * BounceBoost) : 0.0f);
			}
		}
	}

	// 3. Goal Post / Crossbar damped 22 Hz structural vibration
	const float PostStrength = (PostHitAge < 1.6f)
		? (PostHitAmpCm * FMath::Exp(-3.4f * PostHitAge))
		: 0.0f;
	const float PostPhase = PostHitAge * 22.0f * PI * 2.0f;
	for (UMaterialInstanceDynamic* PostMid : GoalPostMids)
	{
		if (IsValid(PostMid))
		{
			PostMid->SetVectorParameterValue(TEXT("PostHitPos"), FLinearColor(PostHitPosCm.X, PostHitPosCm.Y, PostHitPosCm.Z, 1.0f));
			PostMid->SetVectorParameterValue(TEXT("PostHitDir"), FLinearColor(PostHitDirCm.X, PostHitDirCm.Y, PostHitDirCm.Z, 0.0f));
			PostMid->SetScalarParameterValue(TEXT("PostHitStrength"), PostStrength);
			PostMid->SetScalarParameterValue(TEXT("PostHitPhase"), PostPhase);
		}
	}

	// 4. Corner Flags wind flutter + damped elastic cantilever bend/rebound
	const float WindRad = FMath::DegreesToRadians(WindDirectionDeg);
	const FLinearColor WindDirVec(FMath::Cos(WindRad), FMath::Sin(WindRad), 0.0f, 0.0f);
	const float EffWind = (ManualWindStrengthOverride >= 0.0f) ? ManualWindStrengthOverride : FMath::Clamp(CachedWindStrength, 0.20f, 1.0f);
	for (int32 i = 0; i < 4; ++i)
	{
		const float Age = CornerFlagHitAge[i];
		const float BendCm = (Age < 2.4f)
			? (CornerFlagHitAmpCm[i] * FMath::Exp(-2.2f * Age) * FMath::Cos(Age * 6.2f * PI * 2.0f))
			: 0.0f;
		auto PushFlagParams = [&](UMaterialInstanceDynamic* Mid)
		{
			if (!IsValid(Mid)) return;
			Mid->SetScalarParameterValue(TEXT("FlagTime"), LedAnimTime + i * 1.13f);
			Mid->SetScalarParameterValue(TEXT("WindStrength"), EffWind);
			Mid->SetVectorParameterValue(TEXT("WindDir"), WindDirVec);
			Mid->SetVectorParameterValue(TEXT("FlagHitDir"), FLinearColor(CornerFlagHitDir[i].X, CornerFlagHitDir[i].Y, 0.0f, 0.0f));
			Mid->SetScalarParameterValue(TEXT("FlagHitBendCm"), BendCm);
		};
		PushFlagParams(CornerFlagPoleMids[i]);
		PushFlagParams(CornerFlagClothMids[i]);
	}
}

void AFM27LiveBridgeActor::SetMatchBoardEvent(
	int32 EventMode,
	int32 InHomeScore,
	int32 InAwayScore,
	int32 InClockMin,
	int32 InClockSec,
	const FString& InHomeCode,
	const FString& InAwayCode)
{
	ActiveBoardEventMode = FMath::Clamp(EventMode, 0, 5);
	ActiveBoardEventTimer = 0.0f;
	BoardHomeScore = FMath::Max(0, InHomeScore);
	BoardAwayScore = FMath::Max(0, InAwayScore);
	BoardClockMin = FMath::Max(0, InClockMin);
	BoardClockSec = FMath::Clamp(InClockSec, 0, 59);
	BoardHomeCode = InHomeCode.IsEmpty() ? TEXT("HOM") : InHomeCode;
	BoardAwayCode = InAwayCode.IsEmpty() ? TEXT("AWY") : InAwayCode;
	InitializeReactiveStadiumSystems();
	RenderJumbotronTexture();
	UpdateReactiveStadiumSystems(0.016f);
}

void AFM27LiveBridgeActor::TriggerBallContactForTest(int32 ContactId, const FVector& WorldPosCm, const FVector& BallVelCm)
{
	const float Speed = static_cast<float>(BallVelCm.Size());
	FVector ImpactDir = BallVelCm.GetSafeNormal();
	if (ImpactDir.IsNearlyZero())
	{
		ImpactDir = FVector((WorldPosCm.X >= 0.0) ? 1.0 : -1.0, 0.0, 0.0);
	}

	if (ContactId == 1 || ContactId == 2) // Crossbar=1, Post=2
	{
		PostHitPosCm = WorldPosCm;
		PostHitDirCm = ImpactDir;
		PostHitAge = 0.0f;
		PostHitAmpCm = FMath::Clamp(1.4f + Speed / 1400.0f, 1.4f, 3.2f);
		// Shaken-off rainwater droplet mist along the struck crossbar / post when wet or raining!
		if (bEnableTurfDebris && (LastEffectiveWetness > 0.12f || LastRainIntensity > 0.05f))
		{
			const double GoalX = (WorldPosCm.X >= 0.0) ? 5250.0 : -5250.0;
			const int32 SpraySites = (ContactId == 1) ? 7 : 4;
			for (int32 s = 0; s < SpraySites; ++s)
			{
				const float Frac = (SpraySites > 1) ? (static_cast<float>(s) / static_cast<float>(SpraySites - 1)) : 0.5f;
				const FVector SitePos = (ContactId == 1)
					? FVector(GoalX, FMath::Lerp(-320.0, 320.0, static_cast<double>(Frac)), 244.0)
					: FVector(GoalX, (WorldPosCm.Y >= 0.0) ? 366.0 : -366.0, FMath::Lerp(60.0, 238.0, static_cast<double>(Frac)));
				EmitReactiveDebrisBurst(SitePos, FVector(ImpactDir.X * 0.4, ImpactDir.Y * 0.4, -0.35), 2, 16, 1.15f, false, false);
			}
			UpdateTurfDebris(0.016f);
		}
		UpdateReactiveStadiumSystems(0.008f);
		UE_LOG(LogFM27LiveBridge, Log, TEXT("BallContact(%s) at (%.0f, %.0f, %.0f), amp=%.2f cm"),
			(ContactId == 1) ? TEXT("Crossbar") : TEXT("Post"), WorldPosCm.X, WorldPosCm.Y, WorldPosCm.Z, PostHitAmpCm);
	}
	else if (ContactId == 5) // AdHoarding=5
	{
		HoardingHitPosCm = WorldPosCm;
		HoardingHitAge = 0.0f;
		UpdateReactiveStadiumSystems(0.008f);
		UE_LOG(LogFM27LiveBridge, Log, TEXT("BallContact(AdHoarding) LED glitch at (%.0f, %.0f, %.0f)"),
			WorldPosCm.X, WorldPosCm.Y, WorldPosCm.Z);
	}
	else if (ContactId == 6) // CornerFlag=6
	{
		static const FVector Corners[4] = {
			FVector(-5250.0, -3400.0, 0.0), // SW
			FVector(-5250.0,  3400.0, 0.0), // NW
			FVector( 5250.0, -3400.0, 0.0), // SE
			FVector( 5250.0,  3400.0, 0.0), // NE
		};
		int32 BestIdx = 0;
		double BestD2 = DBL_MAX;
		for (int32 i = 0; i < 4; ++i)
		{
			const double D2 = FVector::DistSquared2D(WorldPosCm, Corners[i]);
			if (D2 < BestD2)
			{
				BestD2 = D2;
				BestIdx = i;
			}
		}
		FVector Hit2D(ImpactDir.X, ImpactDir.Y, 0.0);
		if (Hit2D.IsNearlyZero())
		{
			Hit2D = FVector((BestIdx >= 2) ? 1.0 : -1.0, (BestIdx == 1 || BestIdx == 3) ? 1.0 : -1.0, 0.0).GetSafeNormal();
		}
		else
		{
			Hit2D.Normalize();
		}
		CornerFlagHitDir[BestIdx] = Hit2D;
		CornerFlagHitAge[BestIdx] = 0.0f;
		CornerFlagHitAmpCm[BestIdx] = FMath::Clamp(46.0f + Speed / 42.0f, 46.0f, 78.0f);
		UpdateReactiveStadiumSystems(0.008f);
		UE_LOG(LogFM27LiveBridge, Log, TEXT("BallContact(CornerFlag #%d) bend=%.1f cm"), BestIdx, CornerFlagHitAmpCm[BestIdx]);
	}
}

bool AFM27LiveBridgeActor::ComputePhysicalSolarState(float LocalHour, FRotator& OutKeyRot, float& OutElevDeg, float& OutAzDeg) const
{
	// NOAA astronomical solar position equations
	const int32 Day = FMath::Clamp(SolarDayOfYear, 1, 366);
	const double Gamma = (2.0 * PI / 365.0) * (static_cast<double>(Day) - 1.0 + (static_cast<double>(LocalHour) - 12.0) / 24.0);
	const double EoT = 229.18 * (0.000075
		+ 0.001868 * FMath::Cos(Gamma) - 0.032077 * FMath::Sin(Gamma)
		- 0.014615 * FMath::Cos(2.0 * Gamma) - 0.040849 * FMath::Sin(2.0 * Gamma));
	const double DeclRad = 0.006918
		- 0.399912 * FMath::Cos(Gamma) + 0.070257 * FMath::Sin(Gamma)
		- 0.006758 * FMath::Cos(2.0 * Gamma) + 0.000907 * FMath::Sin(2.0 * Gamma)
		- 0.002697 * FMath::Cos(3.0 * Gamma) + 0.001480 * FMath::Sin(3.0 * Gamma);

	const double TimeOffsetMin = EoT + 4.0 * static_cast<double>(StadiumLongitudeDeg) - 60.0 * static_cast<double>(SolarTimeZoneHours);
	const double TrueSolarTimeMin = static_cast<double>(LocalHour) * 60.0 + TimeOffsetMin;
	const double HourAngleDeg = TrueSolarTimeMin / 4.0 - 180.0;
	const double HourAngleRad = FMath::DegreesToRadians(HourAngleDeg);
	const double LatRad = FMath::DegreesToRadians(static_cast<double>(FMath::Clamp(StadiumLatitudeDeg, -89.0f, 89.0f)));

	const double CosZenith = FMath::Clamp(
		FMath::Sin(LatRad) * FMath::Sin(DeclRad) + FMath::Cos(LatRad) * FMath::Cos(DeclRad) * FMath::Cos(HourAngleRad),
		-1.0, 1.0);
	const double ZenithRad = FMath::Acos(CosZenith);
	// Account for geometric horizon dip at stadium altitude (e.g., La Paz / altitude grounds: +0.0347 * sqrt(alt_m) deg)
	const double AltDipDeg = 0.0347 * FMath::Sqrt(static_cast<double>(FMath::Max(0.0f, StadiumAltitudeM)));
	const double ElevDeg = 90.0 - FMath::RadiansToDegrees(ZenithRad) + AltDipDeg;

	// Azimuth clockwise from True North (0=N, 90=E, 180=S, 270=W)
	const double SinAz = -FMath::Cos(DeclRad) * FMath::Sin(HourAngleRad) / FMath::Max(FMath::Sin(ZenithRad), 1e-6);
	const double CosAz = (FMath::Sin(DeclRad) - FMath::Sin(LatRad) * CosZenith) / FMath::Max(FMath::Cos(LatRad) * FMath::Sin(ZenithRad), 1e-6);
	double AzFromNorthDeg = FMath::RadiansToDegrees(FMath::Atan2(SinAz, CosAz));
	if (AzFromNorthDeg < 0.0)
	{
		AzFromNorthDeg += 360.0;
	}

	// Map compass azimuth into stadium UE pitch coordinates:
	// StadiumOrientationDeg = compass bearing of pitch +X axis (default 90 = +X points East, +Y points North).
	// DirectionalLight shines AWAY from the sun (+180 deg opposite sun position), and UE Yaw rotates CCW from +X toward +Y.
	const double SunRelClockwiseDeg = AzFromNorthDeg - static_cast<double>(StadiumOrientationDeg);
	const double LightDirRelClockwiseDeg = SunRelClockwiseDeg + 180.0;
	// Compass clockwise -> UE CCW yaw (with +Y = North when +X = East, bearing 90 -> UE +X, bearing 0 -> UE +Y => UE_Yaw = -RelClockwise)
	const double UeYawDeg = FRotator::NormalizeAxis(-LightDirRelClockwiseDeg);
	const double UePitchDeg = -FMath::Clamp(ElevDeg, 3.0, 85.0);

	OutKeyRot = FRotator(UePitchDeg, UeYawDeg, 0.0);
	OutElevDeg = static_cast<float>(ElevDeg);
	OutAzDeg = static_cast<float>(AzFromNorthDeg);
	return true;
}

void AFM27LiveBridgeActor::SetStadiumLocationAndSolarTime(
	float InLatDeg,
	float InLonDeg,
	float InPitchOrientationDeg,
	float InAltitudeM,
	int32 InDayOfYear,
	float InLocalHour,
	float InTimeZoneHours,
	bool bEnablePhysicalSun)
{
	StadiumLatitudeDeg = FMath::Clamp(InLatDeg, -89.0f, 89.0f);
	StadiumLongitudeDeg = FMath::Clamp(InLonDeg, -180.0f, 180.0f);
	StadiumOrientationDeg = InPitchOrientationDeg;
	StadiumAltitudeM = FMath::Clamp(InAltitudeM, -100.0f, 5500.0f);
	SolarDayOfYear = FMath::Clamp(InDayOfYear, 1, 366);
	SolarTimeZoneHours = FMath::Clamp(InTimeZoneHours, -12.0f, 14.0f);
	bUsePhysicalSunPosition = bEnablePhysicalSun;
	LightingPreset = 0; // Auto so physical solar elevation chooses Day / Golden / Night
	ApplyLightingAndWeather(
		InLocalHour,
		CachedWetness,
		CachedPitchPattern,
		CachedFogDensity,
		CachedWindStrength,
		CachedPrecipType,
		CachedPrecipIntensity);
}

void AFM27LiveBridgeActor::ApplyBallWinterState()
{
	if (IsValid(BallMid))
	{
		BallMid->SetScalarParameterValue(TEXT("IsWinterBall"), bIsWinterBall ? 1.0f : 0.0f);
	}
}

void AFM27LiveBridgeActor::SetIsWinterBall(bool bWinter)
{
	bIsWinterBall = bWinter;
	ApplyBallWinterState();
}

FString AFM27LiveBridgeActor::GetPhysicalSunSummary() const
{
	return FString::Printf(
		TEXT("enabled=%s lat=%.2f lon=%.2f orient=%.1f day=%d elev=%.1fdeg az=%.1fdeg keyRot=(P=%.1f,Y=%.1f)"),
		bUsePhysicalSunPosition ? TEXT("yes") : TEXT("no"),
		StadiumLatitudeDeg, StadiumLongitudeDeg, StadiumOrientationDeg, SolarDayOfYear,
		LastComputedSunElevationDeg, LastComputedSunAzimuthDeg,
		LastComputedSunRot.Pitch, LastComputedSunRot.Yaw);
}

FString AFM27LiveBridgeActor::GetReactiveStadiumStats() const
{
	return FString::Printf(
		TEXT("led_panels=%d bounce_lights=%d glb_screens=%d hidden_glb_ads=%d event=%d winter_ball=%s"),
		LedPerimeterActors.Num(), LedBounceLights.Num(), SkinnedGlbJumbotronCount, HiddenGlbAdboardCount,
		ActiveBoardEventMode, bIsWinterBall ? TEXT("yes") : TEXT("no"));
}

void AFM27LiveBridgeActor::SetMotionPolishOptionsForTest(bool bEnableAll, bool bSmooth, bool bFootIK, bool bTorsoLean, bool bHeadTrack)
{
	bEnableMotionPolish = bEnableAll;
	bEnableTemporalPoseSmoothing = bSmooth;
	bEnableFootLockingIK = bFootIK;
	bEnableInertialTorsoLean = bTorsoLean;
	bEnableHeadBallTracking = bHeadTrack;
}

void AFM27LiveBridgeActor::ResetMotionPolishTelemetryForTest()
{
	MotionPolishSamples = 0;
	MotionPolishStanceSamples = 0;
	MotionPolishLockedSamples = 0;
	MotionPolishRawSubgroundSamples = 0;
	MotionPolishFinalSubgroundSamples = 0;
	MotionPolishTeleportResets = 0;
	MotionPolishSumRawAbsSoleZ = 0.0;
	MotionPolishSumFinalAbsSoleZ = 0.0;
	MotionPolishSumRawStanceSlip = 0.0;
	MotionPolishSumFinalStanceSlip = 0.0;
	MotionPolishMaxLeanDeg = 0.0;
	MotionPolishMaxHeadLookDeg = 0.0;
	MotionPolishKneeOnsetCount = 0;
	MotionPolishSumKneeOnsetDeg = 0.0;
	MotionPolishMaxKneeOnsetDeg = 0.0;
	MotionPolishReleaseGapSamples = 0;
	MotionPolishSumReleaseGapCm = 0.0;
	MotionPolishMaxReleaseGapCm = 0.0;
	MotionPolishReleaseStepSamples = 0;
	MotionPolishSumReleaseStepExcessCm = 0.0;
	MotionPolishMaxReleaseStepExcessCm = 0.0;
}

bool AFM27LiveBridgeActor::ReapplyLastFrameForTest(float DeltaTime)
{
	if (!bHasLastSlot || !LastAppliedSlot.IsValid() || !Reader.HasValidMeta())
	{
		return false;
	}
	ApplyFrame(*LastAppliedSlot, Reader.GetCachedMeta(), FMath::Clamp(DeltaTime, 0.004f, 0.1f));
	if (UWorld* World = GetWorld(); World && !World->IsGameWorld())
	{
		World->SendAllEndOfFrameUpdates();
	}
	return true;
}

void AFM27LiveBridgeActor::ClearRecordedTestSlots()
{
	RecordedTestSlots.Reset();
}

int32 AFM27LiveBridgeActor::RecordLastSlotForTest()
{
	if (!bHasLastSlot || !LastAppliedSlot.IsValid())
	{
		return RecordedTestSlots.Num();
	}
	RecordedTestSlots.Add(*LastAppliedSlot);
	return RecordedTestSlots.Num();
}

bool AFM27LiveBridgeActor::ApplyRecordedTestSlotForTest(int32 Index, float DeltaTime)
{
	if (!RecordedTestSlots.IsValidIndex(Index) || !Reader.HasValidMeta())
	{
		return false;
	}
	if (!LastAppliedSlot.IsValid())
	{
		LastAppliedSlot = MakeUnique<FFM27FrameSlot>();
	}
	*LastAppliedSlot = RecordedTestSlots[Index];
	bHasLastSlot = true;
	ApplyFrame(*LastAppliedSlot, Reader.GetCachedMeta(), FMath::Clamp(DeltaTime, 0.004f, 0.1f));
	if (UWorld* World = GetWorld(); World && !World->IsGameWorld())
	{
		World->SendAllEndOfFrameUpdates();
	}
	return true;
}

FString AFM27LiveBridgeActor::GetMotionPolishTelemetrySummary() const
{
	const double DenStance = FMath::Max(1.0, static_cast<double>(MotionPolishStanceSamples));
	const double RawSoleErr = MotionPolishSumRawAbsSoleZ / DenStance;
	const double FinalSoleErr = MotionPolishSumFinalAbsSoleZ / DenStance;
	const double RawSlip = MotionPolishSumRawStanceSlip / DenStance;
	const double FinalSlip = MotionPolishSumFinalStanceSlip / DenStance;
	const double SlipRedPct = (RawSlip > 1e-4) ? ((RawSlip - FinalSlip) / RawSlip * 100.0) : 0.0;
	const double LockedPct = (MotionPolishStanceSamples > 0)
		? (100.0 * static_cast<double>(MotionPolishLockedSamples) / static_cast<double>(MotionPolishStanceSamples))
		: 0.0;
	return FString::Printf(
		TEXT("samples=%lld stance=%lld locked_pct=%.1f raw_subground=%lld final_subground=%lld raw_sole_err_cm=%.2f final_sole_err_cm=%.2f raw_slip_cm=%.2f final_slip_cm=%.2f slip_reduction_pct=%.1f max_lean_deg=%.2f max_head_look_deg=%.2f teleport_resets=%lld knee_onsets=%lld max_knee_onset_deg=%.2f mean_knee_onset_deg=%.2f release_gap_samples=%lld max_release_gap_cm=%.2f mean_release_gap_cm=%.2f release_step_samples=%lld max_release_step_excess_cm=%.2f mean_release_step_excess_cm=%.2f"),
		MotionPolishSamples,
		MotionPolishStanceSamples,
		LockedPct,
		MotionPolishRawSubgroundSamples,
		MotionPolishFinalSubgroundSamples,
		RawSoleErr,
		FinalSoleErr,
		RawSlip,
		FinalSlip,
		SlipRedPct,
		MotionPolishMaxLeanDeg,
		MotionPolishMaxHeadLookDeg,
		MotionPolishTeleportResets,
		MotionPolishKneeOnsetCount,
		MotionPolishMaxKneeOnsetDeg,
		MotionPolishSumKneeOnsetDeg / FMath::Max(1.0, static_cast<double>(MotionPolishKneeOnsetCount)),
		MotionPolishReleaseGapSamples,
		MotionPolishMaxReleaseGapCm,
		MotionPolishSumReleaseGapCm / FMath::Max(1.0, static_cast<double>(MotionPolishReleaseGapSamples)),
		MotionPolishReleaseStepSamples,
		MotionPolishMaxReleaseStepExcessCm,
		MotionPolishSumReleaseStepExcessCm / FMath::Max(1.0, static_cast<double>(MotionPolishReleaseStepSamples)));
}

FVector AFM27LiveBridgeActor::GetEntityWorldLocationCm(int32 EntityIndex) const
{
	if (EntityActors.IsValidIndex(EntityIndex) && IsValid(EntityActors[EntityIndex]) && !EntityActors[EntityIndex]->IsHidden())
	{
		return EntityActors[EntityIndex]->GetActorLocation();
	}
	return FVector::ZeroVector;
}

FString AFM27LiveBridgeActor::GetEntityMotionStats(int32 EntityIndex) const
{
	if (!EntityActors.IsValidIndex(EntityIndex) || !IsValid(EntityActors[EntityIndex]) || EntityActors[EntityIndex]->IsHidden())
	{
		return TEXT("hidden=1");
	}
	const FFM27EntityPoseState& S = EntityPoseStates[EntityIndex];
	const FVector Pos = EntityActors[EntityIndex]->GetActorLocation();
	const double Speed = EntityVelCmPerSec[EntityIndex].Size2D();
	return FString::Printf(
		TEXT("hidden=0 idx=%d pos=(%.1f,%.1f,%.1f) spd=%.1f rawSole=(%.2f,%.2f) finalSole=(%.2f,%.2f) locked=(%d,%d) lean=(%.2f,%.2f) look=(%.2f,%.2f) rf=%d"),
		EntityIndex,
		Pos.X, Pos.Y, Pos.Z,
		Speed,
		S.LastFootRawSoleZCm[0], S.LastFootRawSoleZCm[1],
		S.LastFootFinalSoleZCm[0], S.LastFootFinalSoleZCm[1],
		S.bFootLocked[0] ? 1 : 0, S.bFootLocked[1] ? 1 : 0,
		S.LastLeanPitchDeg, S.LastLeanRollDeg,
		S.LastHeadLookYawDeg, S.LastHeadLookPitchDeg,
		(EntityIndex < static_cast<int32>(UE_ARRAY_COUNT(EntityMountedRealFaceId)) && EntityMountedRealFaceId[EntityIndex] > 0) ? 1 : 0);
}

// ============================================================================
// Phase 4B: Per-Player Kit/Boot Stains, Sweat Sheen, GPU Kit Flutter & Cold Breath
// ============================================================================

float AFM27LiveBridgeActor::GetEffectiveAmbientTemperatureC() const
{
	if (bHasManualTempOverride)
	{
		return AmbientTemperatureC;
	}
	if (EffectiveWeatherMode == 5) // Snow preset defaults cold
	{
		return FMath::Min(AmbientTemperatureC, 0.5f);
	}
	return AmbientTemperatureC;
}

void AFM27LiveBridgeActor::InitializeBreathVapor()
{
	if (IsValid(BreathVaporISM))
	{
		return;
	}
	if (!WeatherParticleMeshAsset)
	{
		WeatherParticleMeshAsset = LoadObject<UStaticMesh>(nullptr, TEXT("/Game/Gate3/Meshes/SM_WeatherParticleQuad.SM_WeatherParticleQuad"));
	}
	if (!TurfMistBaseMaterial)
	{
		TurfMistBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/Game/Gate3/Materials/M_Gate3_TurfMist.M_Gate3_TurfMist"));
	}
	if (!WeatherParticleMeshAsset || !TurfMistBaseMaterial)
	{
		return;
	}
	BreathVaporISM = NewObject<UInstancedStaticMeshComponent>(this, TEXT("BreathVaporISM"));
	if (!BreathVaporISM)
	{
		return;
	}
	BreathVaporISM->SetupAttachment(GetRootComponent());
	BreathVaporISM->SetAbsolute(true, true, true);
	BreathVaporISM->SetStaticMesh(WeatherParticleMeshAsset);
	BreathVaporISM->SetMaterial(0, TurfMistBaseMaterial);
	BreathVaporISM->SetNumCustomDataFloats(4);
	BreathVaporISM->SetCollisionEnabled(ECollisionEnabled::NoCollision);
	BreathVaporISM->SetCastShadow(false);
	BreathVaporISM->bReceivesDecals = false;
	BreathVaporISM->bAffectDynamicIndirectLighting = false;
	BreathVaporISM->bVisibleInRayTracing = false;
	BreathVaporISM->SetMobility(EComponentMobility::Movable);
	BreathVaporISM->RegisterComponent();
	BreathParticles.Reserve(MaxBreathParticles);
	bBreathHadInstances = false;
}

void AFM27LiveBridgeActor::PushPlayerSurfaceCustomData(int32 EntityIndex, bool bTeleportCut)
{
	if (EntityIndex < 0 || EntityIndex >= static_cast<int32>(FM27_MAX_ENTITIES))
	{
		return;
	}
	UFM27PoseableMeshComponent* PoseComp = EntityPoseComps.IsValidIndex(EntityIndex) ? EntityPoseComps[EntityIndex] : nullptr;
	if (!IsValid(PoseComp))
	{
		return;
	}

	const float LowStain = bEnablePlayerKitStains ? FMath::Clamp(EntityLowerStain[EntityIndex], 0.0f, 1.0f) : 0.0f;
	const float UppStain = bEnablePlayerKitStains ? FMath::Clamp(EntityUpperStain[EntityIndex], 0.0f, 1.0f) : 0.0f;
	const float Sweat = bEnablePlayerSweat ? FMath::Clamp(FMath::Max(EntityExertion[EntityIndex], LastEffectiveWetness * 0.55f), 0.0f, 1.0f) : 0.0f;

	float AirX = 0.0f;
	float AirY = 0.0f;
	float FlutterAmp = 0.0f;
	if (bEnableKitFlutter && !bTeleportCut)
	{
		if (ManualKitFlutterOverride >= 0.0f)
		{
			FlutterAmp = FMath::Clamp(ManualKitFlutterOverride, 0.0f, 1.0f);
			AirX = static_cast<float>(ManualKitAirflowOverride.X);
			AirY = static_cast<float>(ManualKitAirflowOverride.Y);
		}
		else
		{
			const float WindRad = FMath::DegreesToRadians(WindDirectionDeg);
			const float WindSpdCm = FMath::Clamp((ManualWindStrengthOverride >= 0.0f ? ManualWindStrengthOverride : CachedWindStrength), 0.1f, 1.0f) * 320.0f;
			const float WindX = FMath::Cos(WindRad) * WindSpdCm;
			const float WindY = FMath::Sin(WindRad) * WindSpdCm;
			AirX = FMath::Clamp(WindX - static_cast<float>(EntityVelCmPerSec[EntityIndex].X), -900.0f, 900.0f);
			AirY = FMath::Clamp(WindY - static_cast<float>(EntityVelCmPerSec[EntityIndex].Y), -900.0f, 900.0f);
			const float RelAirSpeed = FMath::Sqrt(AirX * AirX + AirY * AirY);
			FlutterAmp = FMath::Clamp((RelAirSpeed - 85.0f) / 620.0f, 0.0f, 1.0f);
		}
	}

	PoseComp->SetCustomPrimitiveDataFloat(0, LowStain);
	PoseComp->SetCustomPrimitiveDataFloat(1, UppStain);
	PoseComp->SetCustomPrimitiveDataFloat(2, Sweat);
	PoseComp->SetCustomPrimitiveDataFloat(3, AirX);
	PoseComp->SetCustomPrimitiveDataFloat(4, AirY);
	PoseComp->SetCustomPrimitiveDataFloat(5, EntityStainSeed[EntityIndex]);
	PoseComp->SetCustomPrimitiveDataFloat(6, EntityStainSide[EntityIndex]);
	PoseComp->SetCustomPrimitiveDataFloat(7, FlutterAmp);

	// Sync per-player athletic sweat sheen onto body skin, neck, and RealFaces head MIDs
	if (EntitySkinMats.IsValidIndex(EntityIndex) && IsValid(EntitySkinMats[EntityIndex]))
	{
		const float EffRgh = FMath::Min(LastSkinWetRgh, FMath::Lerp(0.60f, 0.34f, Sweat));
		EntitySkinMats[EntityIndex]->SetScalarParameterValue(TEXT("Roughness"), EffRgh);
		EntitySkinMats[EntityIndex]->SetScalarParameterValue(TEXT("Specular"), FMath::Lerp(0.36f, 0.52f, FMath::Max(LastEffectiveWetness * 0.5f, Sweat)));
	}
	if (EntityNeckMats.IsValidIndex(EntityIndex) && IsValid(EntityNeckMats[EntityIndex]))
	{
		EntityNeckMats[EntityIndex]->SetScalarParameterValue(TEXT("Roughness"), FMath::Min(LastSkinWetRgh, FMath::Lerp(0.60f, 0.45f, Sweat)));
		EntityNeckMats[EntityIndex]->SetScalarParameterValue(TEXT("Specular"), FMath::Lerp(0.36f, 0.44f, FMath::Max(LastEffectiveWetness * 0.4f, Sweat)));
	}
	if (EntityRealFaceComps.IsValidIndex(EntityIndex) && IsValid(EntityRealFaceComps[EntityIndex]))
	{
		if (UMaterialInstanceDynamic* RFMid = Cast<UMaterialInstanceDynamic>(EntityRealFaceComps[EntityIndex]->GetMaterial(0)))
		{
			RFMid->SetScalarParameterValue(TEXT("Roughness"), FMath::Min(LastSkinWetRgh, FMath::Lerp(0.60f, 0.45f, Sweat)));
			RFMid->SetScalarParameterValue(TEXT("Specular"), FMath::Lerp(0.36f, 0.44f, FMath::Max(LastEffectiveWetness * 0.4f, Sweat)));
		}
	}
}

void AFM27LiveBridgeActor::ResetAllPlayerSurfaceState()
{
	for (int32 i = 0; i < static_cast<int32>(FM27_MAX_ENTITIES); ++i)
	{
		EntityLowerStain[i] = 0.0f;
		EntityUpperStain[i] = 0.0f;
		EntityExertion[i] = 0.0f;
		EntityStainSide[i] = 0.0f;
		EntityLastSlideStainSec[i] = -10.0;
		EntityNextBreathSec[i] = 0.15f + static_cast<float>(i % 7) * 0.22f;
		PushPlayerSurfaceCustomData(i, true);
	}
	BreathParticles.Reset();
	if (IsValid(BreathVaporISM) && bBreathHadInstances)
	{
		BreathVaporISM->ClearInstances();
		bBreathHadInstances = false;
	}
}

void AFM27LiveBridgeActor::UpdateBreathVapor(float DeltaTime)
{
	const float Dt = FMath::Clamp(DeltaTime, 0.001f, 0.08f);
	const float TempC = GetEffectiveAmbientTemperatureC();
	const bool bColdEnough = bEnableColdBreathVapor && (TempC < 5.0f);

	if (bColdEnough && !IsValid(BreathVaporISM))
	{
		InitializeBreathVapor();
	}

	auto NextRng01 = [&]() -> float
	{
		BreathRngState = BreathRngState * 1664525u + 1013904223u;
		return static_cast<float>((BreathRngState >> 8) & 0x00FFFFFFu) / 16777215.0f;
	};

	const float WindRad = FMath::DegreesToRadians(WindDirectionDeg);
	const float WindSpd = FMath::Clamp((ManualWindStrengthOverride >= 0.0f ? ManualWindStrengthOverride : CachedWindStrength), 0.15f, 1.0f) * 85.0f;
	const FVector WindDrift(FMath::Cos(WindRad) * WindSpd, FMath::Sin(WindRad) * WindSpd, 0.0);

	// 1. Emit breath puffs from visible on-pitch players' mouths when cold (< 5 C)
	if (bColdEnough && IsValid(BreathVaporISM))
	{
		const float ColdFactor = FMath::Clamp((5.0f - TempC) / 7.5f, 0.25f, 1.0f);
		for (int32 i = 0; i < EntityActors.Num() && i < static_cast<int32>(FM27_MAX_ENTITIES); ++i)
		{
			AActor* Act = EntityActors[i];
			UFM27PoseableMeshComponent* PoseComp = EntityPoseComps.IsValidIndex(i) ? EntityPoseComps[i] : nullptr;
			if (!IsValid(Act) || Act->IsHidden() || !IsValid(PoseComp))
			{
				continue;
			}
			EntityNextBreathSec[i] -= Dt;
			if (EntityNextBreathSec[i] > 0.0f)
			{
				continue;
			}
			const float SpdNorm = FMath::Clamp(static_cast<float>(EntityVelCmPerSec[i].Size2D()) / 650.0f, 0.0f, 1.0f);
			const float Exert = FMath::Max(EntityExertion[i], SpdNorm);
			EntityNextBreathSec[i] = FMath::Lerp(2.35f, 1.05f, Exert) * (0.82f + 0.36f * NextRng01());

			const FFM27Retargeter& ActiveRet = (EntityIsFemale[i] && bFemaleRigReady) ? FemaleRetargeter : Retargeter;
			const FTransform HeadWorldXform = PoseComp->GetSocketTransform(TEXT("head"), RTS_World);
			FVector HeadFwdWorld = HeadWorldXform.GetRotation().RotateVector(ActiveRet.GetHeadForwardLocal());
			if (!HeadFwdWorld.Normalize())
			{
				HeadFwdWorld = Act->GetActorForwardVector();
			}
			const FVector MouthPos = HeadWorldXform.GetLocation() + HeadFwdWorld * 12.5 - FVector(0.0, 0.0, 5.5);

			for (int32 p = 0; p < 3; ++p)
			{
				if (BreathParticles.Num() >= MaxBreathParticles)
				{
					BreathParticles.RemoveAtSwap(0, EAllowShrinking::No);
				}
				FFM27DebrisParticle Puff;
				const float Jitter = 2.5f;
				Puff.Pos = MouthPos
					+ HeadFwdWorld * (2.0 + static_cast<double>(p) * 3.2)
					+ FVector((NextRng01() - 0.5f) * Jitter, (NextRng01() - 0.5f) * Jitter, (NextRng01() - 0.5f) * 1.8f);
				Puff.Vel = HeadFwdWorld * (38.0 + 24.0 * NextRng01())
					+ EntityVelCmPerSec[i] * 0.25
					+ WindDrift * 0.45
					+ FVector((NextRng01() - 0.5f) * 14.0, (NextRng01() - 0.5f) * 14.0, 22.0 + 18.0 * NextRng01());
				Puff.Rot = FRotator((NextRng01() - 0.5f) * 30.0f, NextRng01() * 360.0f, (NextRng01() - 0.5f) * 20.0f);
				Puff.AngVelDeg = FVector((NextRng01() - 0.5f) * 25.0, (NextRng01() - 0.5f) * 25.0, (NextRng01() - 0.5f) * 45.0);
				// SM_WeatherParticleQuad is 1 cm -> scale 9..14 cm expanding to ~32 cm wispy vapor cloud
				const float BaseSz = 9.0f + 5.0f * NextRng01() + 3.0f * ColdFactor;
				Puff.BaseScale = FVector(BaseSz);
				Puff.Life = static_cast<float>(p) * 0.06f;
				Puff.MaxLife = 0.85f + 0.45f * NextRng01();
				Puff.GravityZ = 18.0f; // Gentle warm breath buoyancy
				Puff.Drag = 2.6f;
				Puff.Bounce = 0.0f;
				Puff.ExpandRate = 2.4f;
				Puff.CustomData[0] = 0.86f;
				Puff.CustomData[1] = 0.90f;
				Puff.CustomData[2] = 0.96f;
				Puff.CustomData[3] = FMath::Lerp(0.28f, 0.58f, ColdFactor);
				BreathParticles.Add(Puff);
			}
		}
	}

	if (!IsValid(BreathVaporISM))
	{
		return;
	}
	if (BreathParticles.Num() == 0)
	{
		if (bBreathHadInstances)
		{
			BreathVaporISM->ClearInstances();
			bBreathHadInstances = false;
		}
		return;
	}

	// 2. Integrate active breath puffs & upload transforms + custom data
	const float DragMul = FMath::Exp(-2.6f * Dt);
	for (int32 i = BreathParticles.Num() - 1; i >= 0; --i)
	{
		FFM27DebrisParticle& P = BreathParticles[i];
		P.Life += Dt;
		if (P.Life >= P.MaxLife)
		{
			BreathParticles.RemoveAtSwap(i, EAllowShrinking::No);
			continue;
		}
		P.Vel = P.Vel * DragMul + (WindDrift * 0.7 + FVector(0.0, 0.0, P.GravityZ)) * Dt;
		P.Pos += P.Vel * Dt;
		P.Rot.Pitch += P.AngVelDeg.X * Dt;
		P.Rot.Yaw += P.AngVelDeg.Z * Dt;
		P.Rot.Roll += P.AngVelDeg.Y * Dt;
	}

	BreathVaporISM->ClearInstances();
	if (BreathParticles.Num() == 0)
	{
		bBreathHadInstances = false;
		return;
	}

	TArray<FTransform> Xforms;
	Xforms.Reserve(BreathParticles.Num());
	for (const FFM27DebrisParticle& P : BreathParticles)
	{
		const float LifeFrac = FMath::Clamp(P.Life / FMath::Max(P.MaxLife, 0.05f), 0.0f, 1.0f);
		const float ScaleGrow = 1.0f + LifeFrac * P.ExpandRate;
		Xforms.Emplace(P.Rot.Quaternion(), P.Pos, P.BaseScale * ScaleGrow);
	}
	BreathVaporISM->AddInstances(Xforms, false, true);
	for (int32 i = 0; i < BreathParticles.Num(); ++i)
	{
		const FFM27DebrisParticle& P = BreathParticles[i];
		const float LifeFrac = FMath::Clamp(P.Life / FMath::Max(P.MaxLife, 0.05f), 0.0f, 1.0f);
		const float Fade = FMath::Sin(LifeFrac * PI) * (1.0f - 0.35f * LifeFrac);
		BreathVaporISM->SetCustomDataValue(i, 0, P.CustomData[0], false);
		BreathVaporISM->SetCustomDataValue(i, 1, P.CustomData[1], false);
		BreathVaporISM->SetCustomDataValue(i, 2, P.CustomData[2], false);
		BreathVaporISM->SetCustomDataValue(i, 3, P.CustomData[3] * Fade, false);
	}
	BreathVaporISM->MarkRenderStateDirty();
	bBreathHadInstances = true;
}

void AFM27LiveBridgeActor::SetAmbientTemperatureForTest(float TempC)
{
	AmbientTemperatureC = FMath::Clamp(TempC, -30.0f, 45.0f);
	bHasManualTempOverride = true;
	if (AmbientTemperatureC < 5.0f)
	{
		for (int32 i = 0; i < static_cast<int32>(FM27_MAX_ENTITIES); ++i)
		{
			EntityNextBreathSec[i] = 0.02f * static_cast<float>(i % 5);
		}
	}
	else
	{
		BreathParticles.Reset();
		if (IsValid(BreathVaporISM) && bBreathHadInstances)
		{
			BreathVaporISM->ClearInstances();
			bBreathHadInstances = false;
		}
	}
}

void AFM27LiveBridgeActor::TriggerPlayerSlideStainForTest(int32 EntityIndex, float LowerAmt, float UpperAmt, float SideSign)
{
	if (EntityIndex < 0 || EntityIndex >= static_cast<int32>(FM27_MAX_ENTITIES))
	{
		return;
	}
	EntityLowerStain[EntityIndex] = FMath::Clamp(LowerAmt, 0.0f, 1.0f);
	EntityUpperStain[EntityIndex] = FMath::Clamp(UpperAmt, 0.0f, 1.0f);
	EntityStainSide[EntityIndex] = FMath::Clamp(SideSign, -1.0f, 1.0f);
	PushPlayerSurfaceCustomData(EntityIndex, false);
	if (UWorld* World = GetWorld(); World && !World->IsGameWorld())
	{
		World->SendAllEndOfFrameUpdates();
	}
}

void AFM27LiveBridgeActor::SeedPlayerExertionForTest(float ExertionLevel, float LowerStainLevel, float UpperStainLevel)
{
	for (int32 i = 0; i < static_cast<int32>(FM27_MAX_ENTITIES); ++i)
	{
		const float Var = 0.72f + 0.56f * FMath::Frac(EntityStainSeed[i] * 0.37f + static_cast<float>(i) * 0.19f);
		EntityExertion[i] = FMath::Clamp(ExertionLevel, 0.0f, 1.0f);
		EntityLowerStain[i] = FMath::Clamp(LowerStainLevel * Var, 0.0f, 1.0f);
		EntityUpperStain[i] = FMath::Clamp(UpperStainLevel * Var, 0.0f, 1.0f);
		EntityStainSide[i] = (i & 1) ? 0.85f : -0.85f;
		PushPlayerSurfaceCustomData(i, false);
	}
	if (UWorld* World = GetWorld(); World && !World->IsGameWorld())
	{
		World->SendAllEndOfFrameUpdates();
	}
}

void AFM27LiveBridgeActor::SetKitFlutterOverrideForTest(float FlutterAmp, float AirflowX, float AirflowY)
{
	ManualKitFlutterOverride = FlutterAmp;
	ManualKitAirflowOverride = FVector2D(AirflowX, AirflowY);
	for (int32 i = 0; i < static_cast<int32>(FM27_MAX_ENTITIES); ++i)
	{
		PushPlayerSurfaceCustomData(i, false);
	}
	if (UWorld* World = GetWorld(); World && !World->IsGameWorld())
	{
		World->SendAllEndOfFrameUpdates();
	}
}

void AFM27LiveBridgeActor::ReseedEffectRngs(int32 Seed)
{
	DebrisRngState = HashCombine(GetTypeHash(Seed), 0x20261214u) | 1u;
	BreathRngState = HashCombine(GetTypeHash(Seed), 0x5EED2026u) | 1u;
}

void AFM27LiveBridgeActor::ResetAnimClocksForTest(float ClockSeconds)
{
	const float T = FMath::Clamp(ClockSeconds, 0.0f, 3600.0f);
	CrowdAnimTime = T;
	LedAnimTime = T;
	WeatherSimTime = T;
	UpdateCrowdShaderParams();
	// Pushes LedTime (its 1 ms minimum step lands every run on T + 0.001) and the event/hit ages, deterministically
	UpdateReactiveStadiumSystems(0.0f);
	// Rebuilds precipitation instance positions from the reset clock (a zero step does not advance it)
	UpdateWeatherParticles(0.0f, LastPrecipCamLoc);
}

void AFM27LiveBridgeActor::ClearPlayerSurfaceStateForTest()
{
	ManualKitFlutterOverride = -1.0f;
	bHasManualTempOverride = false;
	AmbientTemperatureC = 14.0f;
	ResetAllPlayerSurfaceState();
	if (UWorld* World = GetWorld(); World && !World->IsGameWorld())
	{
		World->SendAllEndOfFrameUpdates();
	}
}

FString AFM27LiveBridgeActor::GetPlayerSurfaceStats(int32 EntityIndex) const
{
	if (EntityIndex < 0 || EntityIndex >= static_cast<int32>(FM27_MAX_ENTITIES))
	{
		return TEXT("invalid=1");
	}
	return FString::Printf(
		TEXT("idx=%d low_stain=%.2f upp_stain=%.2f exert=%.2f seed=%.2f side=%.2f temp_c=%.1f breath_puffs=%d"),
		EntityIndex,
		EntityLowerStain[EntityIndex],
		EntityUpperStain[EntityIndex],
		EntityExertion[EntityIndex],
		EntityStainSeed[EntityIndex],
		EntityStainSide[EntityIndex],
		GetEffectiveAmbientTemperatureC(),
		BreathParticles.Num());
}
