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
#include "FM27LiveBridgeActorInternal.h"

static TAutoConsoleVariable<float> CVarFM27SeatShade(
	TEXT("r.FM27.SeatShade"), 0.12f,
	TEXT("How much of its own brightness a seat keeps in a full stand, where people cover and shade it. 1 = like an empty one."));

static TAutoConsoleVariable<int32> CVarFM27FansColours(
	TEXT("r.FM27.FansColours"), 1,
	TEXT("Plain clothes of the fans: 1 = mostly black, navy and grey with white and light blue spots, as in real stands, 0 = twelve equal colours as before 27 Dec 2026. Can be changed during a match."));

static TAutoConsoleVariable<float> CVarFM27FansLight(
	TEXT("r.FM27.FansLight"), 1.3f,
	TEXT("How much light the clothes of the fans throw back: 1.3 = like real cloth, crowd against grass as in match videos, up to 2 = brighter still, 0 = about half, as before 29 Dec 2026. Can be changed during a match."));

static TAutoConsoleVariable<int32> CVarFM27FansClothes(
	TEXT("r.FM27.FansClothes"), 1,
	TEXT("Fans dress for the weather: 1 = coats, hats and scarves in the cold, light shirts when it is warm, 0 = the same clothes all year. Can be changed during a match."));

using namespace FM27BridgeInternal;

namespace FM27Bridge_Crowd
{
// ============================================================================
// Phase 3A: Automatic 3D VAT crowds, supporter flags/banners/confetti/flares,
// and shadow-preserving South roof cutaway via MPC_Gate3_Stadium
// ============================================================================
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

	constexpr int32 FanData = 7;		// numbers of its own per fan: phase, speed, clothes, skin, when he leaves, team, open sky

	/** The highest surface over every square metre of the ground: what lies well below it stays dry in the rain */
	struct FRoofMap
	{
		static constexpr int32 HalfX = 152, HalfY = 132;		// metres, the bowl RebuildStadiumCrowds looks at
		TArray<float> Top;

		FRoofMap() { Top.Init(-1.0f, 4 * HalfX * HalfY); }

		void Add(const FVector& A, const FVector& B, const FVector& C)
		{
			const double Area = (B.X - A.X) * (C.Y - A.Y) - (C.X - A.X) * (B.Y - A.Y);
			if (FMath::Max3(A.Z, B.Z, C.Z) < 250.0 || FMath::Abs(Area) < 1.0)
			{
				return;		// too low for a roof, or upright
			}
			const int32 X0 = FMath::Max(FMath::CeilToInt32(FMath::Min3(A.X, B.X, C.X) / 100.0 - 0.5), -HalfX), X1 = FMath::Min(FMath::FloorToInt32(FMath::Max3(A.X, B.X, C.X) / 100.0 - 0.5), HalfX - 1);
			const int32 Y0 = FMath::Max(FMath::CeilToInt32(FMath::Min3(A.Y, B.Y, C.Y) / 100.0 - 0.5), -HalfY), Y1 = FMath::Min(FMath::FloorToInt32(FMath::Max3(A.Y, B.Y, C.Y) / 100.0 - 0.5), HalfY - 1);
			for (int32 Y = Y0; Y <= Y1; ++Y)
			{
				for (int32 X = X0; X <= X1; ++X)
				{
					const double Px = (X + 0.5) * 100.0, Py = (Y + 0.5) * 100.0;
					const double U = ((Px - A.X) * (C.Y - A.Y) - (C.X - A.X) * (Py - A.Y)) / Area;
					const double V = ((B.X - A.X) * (Py - A.Y) - (Px - A.X) * (B.Y - A.Y)) / Area;
					if (U >= 0.0 && V >= 0.0 && U + V <= 1.0)
					{
						float& Cell = Top[(Y + HalfY) * 2 * HalfX + X + HalfX];
						Cell = FMath::Max(Cell, static_cast<float>(A.Z + U * (B.Z - A.Z) + V * (C.Z - A.Z)));
					}
				}
			}
		}

		/** 0 = dry, 1 = in the rain. Rain comes in at a slant, so the front rows under a roof's edge get some of it. */
		float OpenAt(const FVector& Seat, const FVector2D& ToPitch) const
		{
			float Open = 0.0f;
			for (int32 Step = 0; Step < 4; ++Step)
			{
				const int32 X = FMath::FloorToInt32((Seat.X + ToPitch.X * 200.0 * Step) / 100.0), Y = FMath::FloorToInt32((Seat.Y + ToPitch.Y * 200.0 * Step) / 100.0);
				const bool bInside = X >= -HalfX && X < HalfX && Y >= -HalfY && Y < HalfY;
				Open += (!bInside || Top[(Y + HalfY) * 2 * HalfX + X + HalfX] < Seat.Z + 250.0) ? 0.25f : 0.0f;
			}
			return Open;
		}
	};

	int64 PackCrowdCellKey(int32 A, int32 B, int32 C)
	{
		const uint64 UA = static_cast<uint64>(static_cast<uint32>(A + 32768) & 0x1FFFFFu);
		const uint64 UB = static_cast<uint64>(static_cast<uint32>(B + 32768) & 0x1FFFFFu);
		const uint64 UC = static_cast<uint64>(static_cast<uint32>(C + 32768) & 0x1FFFFFu);
		return static_cast<int64>((UA << 42) | (UB << 21) | UC);
	}
} // namespace FM27Bridge_Crowd
using namespace FM27Bridge_Crowd;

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
		CrowdSpectatorISM = CreateCrowdISM(TEXT("CrowdSpectator_ISM"), CrowdSpectatorMeshAsset, CrowdSpectatorBaseMaterial, FanData, CrowdSpectatorMid, true);
	}
	if (CrowdPeopleISMs.IsEmpty() && LoadCrowdPeople())
	{
		for (int32 i = 0; i < CrowdPeopleMeshes.Num(); ++i)		// one material for all
		{
			CrowdPeopleISMs.Add(CreateCrowdISM(*FString::Printf(TEXT("CrowdPeople_ISM_%d"), i), CrowdPeopleMeshes[i], i == 0 ? CrowdPeopleBaseMaterial.Get() : CrowdPeopleMid.Get(), FanData, CrowdPeopleMid, i == 0));
		}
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
	ClearCrowdPeople();
	ClearSupporterFlags();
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
	SnowAroundShown = -1.0f;		// the floor under the crowd has no snow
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
	FRoofMap Roof;
	double RoofSec = 0.0;

	for (AActor* A : Actors)
	{
		if (!IsValid(A))
		{
			continue;
		}
		const FString TargetActorLabel = LabelOf(A);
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

			if (Mesh->bAllowCPUAccess || GIsEditor)
			{
				const double Start = FPlatformTime::Seconds();
				const FStaticMeshLODResources& LOD = Mesh->GetRenderData()->LODResources[0];
				const FPositionVertexBuffer& Points = LOD.VertexBuffers.PositionVertexBuffer;
				const FBox Box = Smc->Bounds.GetBox();
				if (Points.GetNumVertices() > 2 && (Points.GetAllowCPUAccess() || GIsEditor) && Box.Max.Z > 250.0)
				{
					const FTransform ToWorld = Smc->GetComponentTransform();
					TArray<FVector> World;
					World.SetNumUninitialized(Points.GetNumVertices());
					for (int32 i = 0; i < World.Num(); ++i)
					{
						World[i] = ToWorld.TransformPosition(FVector(Points.VertexPosition(i)));
					}
					const FIndexArrayView Corners = LOD.IndexBuffer.GetArrayView();
					for (int32 i = 0; i + 2 < Corners.Num(); i += 3)
					{
						if (World.IsValidIndex(Corners[i]) && World.IsValidIndex(Corners[i + 1]) && World.IsValidIndex(Corners[i + 2]))
						{
							Roof.Add(World[Corners[i]], World[Corners[i + 1]], World[Corners[i + 2]]);
						}
					}
				}
				RoofSec += FPlatformTime::Seconds() - Start;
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

	// The seats these people sit on, for ShadeOccupiedSeats. Both teams' stands often share one material, so the away stands get a copy.
	// Benches and dugouts are not among these meshes, except where a ground has no marked stands: the packs name those nodes "center".
	TMap<UMaterialInstanceDynamic*, UMaterialInstanceDynamic*> AwayCopies;
	for (const FSeatSourceMesh& Src : Sources)
	{
		const TArray<FStaticMaterial>& Slots = Src.Smc->GetStaticMesh()->GetStaticMaterials();
		for (int32 Slot = 0; Slot < Slots.Num(); ++Slot)
		{
			const FString SlotName = Slots[Slot].MaterialSlotName.ToString();
			UMaterialInstanceDynamic* Mid = Cast<UMaterialInstanceDynamic>(Src.Smc->GetMaterial(Slot));
			if (!Mid || !SlotName.Contains(TEXT("seat")) || SlotName.Contains(TEXT("underseat")) || (!Src.bIsCSection && Src.Name.StartsWith(TEXT("center"))))
			{
				continue;
			}
			const int32 Known = SeatMids[0].IndexOfByKey(Mid);
			FLinearColor Color = FLinearColor::White;
			Mid->GetVectorParameterValue(TEXT("baseColorFactor"), Color);
			if (Src.bIsAway && !SeatMids[1].Contains(Mid))
			{
				UMaterialInstanceDynamic*& Copy = AwayCopies.FindOrAdd(Mid);
				if (!Copy)
				{
					Copy = UMaterialInstanceDynamic::Create(Mid->Parent, Src.Smc);
					Copy->K2_CopyMaterialInstanceParameters(Mid);
					SeatMids[1].Add(Copy);
					SeatColors[1].Add(Known == INDEX_NONE ? Color : SeatColors[0][Known]);
				}
				Src.Smc->SetMaterial(Slot, Copy);
			}
			else if (!Src.bIsAway && Known == INDEX_NONE)
			{
				SeatMids[0].Add(Mid);
				SeatColors[0].Add(Color);
			}
		}
	}
	SeatShadeShown[0] = SeatShadeShown[1] = -1.0f;		// whoever is new gets it too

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
	TArray<float> SeatCustomData; // FanData floats per instance
	SeatTransforms.Reserve(TargetSeats);
	SeatCustomData.Reserve(TargetSeats * FanData);
	double OpenSeats = 0.0;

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
		SeatCustomData.Add(Roof.OpenAt(SeatPos, Look2D));        // CD[6]: open sky, for ponchos in the rain
		OpenSeats += SeatCustomData.Last();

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
			if (SeatCustomData[i * FanData + 5] < 0.0f)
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
				return SeatCustomData[A * FanData + 4] < SeatCustomData[B * FanData + 4];
			});
			const float InvN = 1.0f / static_cast<float>(FMath::Max(Group.Num(), 1));
			for (int32 r = 0; r < Group.Num(); ++r)
			{
				SeatCustomData[Group[r] * FanData + 4] = (static_cast<float>(r) + 0.5f) * InvN;
			}
		};
		AssignQuantileRanks(HomeIndices);
		AssignQuantileRanks(AwayIndices);

		PlaceSupporterFlags(SeatTransforms, SeatCustomData, FanData);		// marks the fans who hold one
		CrowdSpectatorISM->SetNumCustomDataFloats(FanData);
		CrowdSpectatorISM->AddInstances(SeatTransforms, false, true);
		for (int32 i = 0; i < SpawnedCrowdTotalCount; ++i)
		{
			CrowdSpectatorISM->SetCustomData(i, TArrayView<const float>(&SeatCustomData[i * FanData], FanData), (i == SpawnedCrowdTotalCount - 1));
		}
		CrowdSpectatorISM->SetVisibility(true, false);
		CrowdSpectatorISM->MarkRenderStateDirty();
		FillCrowdPeople(SeatTransforms, SeatCustomData, FanData);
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

	UE_LOG(LogFM27LiveBridge, Log, TEXT("RebuildStadiumCrowds(%s): area=%.1f m2, spawned=%d (home=%d, away=%d), C-sections=%s, flags=%d, banners=%d, flares=%d, open sky %.0f%% (%.0f ms)"),
		*ActiveStadiumLabel, TotalAreaM2, SpawnedCrowdTotalCount, SpawnedCrowdHomeCount, SpawnedCrowdAwayCount,
		bCrowdUsedCSectionMeshes ? TEXT("yes") : TEXT("fallback"),
		CachedFlagAnchorPos.Num(), CachedBannerAnchorXforms.Num(), CachedFlareAnchorPos.Num(),
		100.0 * OpenSeats / FMath::Max(SpawnedCrowdTotalCount, 1), 1000.0 * RoofSec);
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
	FMoodShaderTarget HomeT = MapCrowdMoodToShaderParams(HomeCrowdMood);
	FMoodShaderTarget AwayT = MapCrowdMoodToShaderParams(AwayCrowdMood);
	if (CrowdMoodRamp < 1.0f)
	{
		// After a goal the fans get up over about a second, and settle over a few, instead of in one frame
		auto Ramp = [this](FMoodShaderTarget& To, int32 FromMood)
		{
			const FMoodShaderTarget From = MapCrowdMoodToShaderParams(FromMood);
			To.StandProb = FMath::Lerp(From.StandProb, To.StandProb, CrowdMoodRamp);
			To.Energy = FMath::Lerp(From.Energy, To.Energy, CrowdMoodRamp);
		};
		Ramp(HomeT, MoodRampFrom.X);
		Ramp(AwayT, MoodRampFrom.Y);
	}
	const float EffWind = (ManualWindStrengthOverride >= 0.0f) ? ManualWindStrengthOverride : FMath::Clamp(CachedWindStrength, 0.15f, 1.0f);

	// Our edge smoothing cannot see the crowd move (CrowdTime is a parameter, so its velocity is zero), so it is told when it does
	static IConsoleVariable* CrowdMoves = IConsoleManager::Get().FindConsoleVariable(TEXT("r.FM27.Smoothing.CrowdMoves"));
	const float Moves = FMath::Clamp((FMath::Max(HomeT.Energy, AwayT.Energy) - 0.45f) / 0.25f, 0.0f, 1.0f);
	if (CrowdMoves && (CrowdMoves->GetFlags() & ECVF_SetByMask) <= ECVF_SetByCode && !FMath::IsNearlyEqual(CrowdMoves->GetFloat(), Moves, 0.02f))
	{
		CrowdMoves->Set(Moves, ECVF_SetByCode);
	}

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
	ShadeOccupiedSeats();
	const float Dt = FMath::Clamp(DeltaTime, 0.001f, 0.08f);
	CrowdAnimTime += Dt;
	if (CrowdAnimTime > 3600.0f)
	{
		CrowdAnimTime = FMath::Fmod(CrowdAnimTime, 3600.0f);
	}
	if (IsValid(CrowdSpectatorMid))
	{
		CrowdSpectatorMid->SetScalarParameterValue(TEXT("CrowdTime"), CrowdAnimTime);
		// What the fans wear, for M_CrowdFans. From 14 to 18 degrees they look as ever.
		const float Dress = CVarFM27FansClothes.GetValueOnGameThread() != 0 ? 1.0f : 0.0f;
		const float TempC = GetEffectiveAmbientTemperatureC();
		const float Rain = LastSnowIntensity <= 0.01f ? FMath::Clamp(LastRainIntensity * 1.4f, 0.0f, 1.0f) : 0.0f;
		CrowdSpectatorMid->SetScalarParameterValue(TEXT("Cold"), Dress * FMath::Clamp((14.0f - TempC) / 12.0f, 0.0f, 1.0f));
		CrowdSpectatorMid->SetScalarParameterValue(TEXT("Warm"), Dress * (1.0f - Rain) * FMath::Clamp((TempC - 18.0f) / 8.0f, 0.0f, 1.0f));
		CrowdSpectatorMid->SetScalarParameterValue(TEXT("Wet"), Dress * Rain);
		CrowdSpectatorMid->SetScalarParameterValue(TEXT("Everyday"), CVarFM27FansColours.GetValueOnGameThread() != 0 ? 1.0f : 0.0f);
		CrowdSpectatorMid->SetScalarParameterValue(TEXT("FansLight"), FMath::Clamp(CVarFM27FansLight.GetValueOnGameThread(), 0.0f, 2.0f));
	}
	UpdateCrowdPeople();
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

void AFM27LiveBridgeActor::ForgetSeats()
{
	for (int32 Team = 0; Team < 2; ++Team)
	{
		SeatMids[Team].Reset();
		SeatColors[Team].Reset();
		SeatShadeShown[Team] = 1.0f;
	}
}

void AFM27LiveBridgeActor::ShadeOccupiedSeats()
{
	for (int32 Team = 0; Team < 2; ++Team)
	{
		// Up to half full the free seats set the look of a stand, from about 95% on nobody sees one
		const float Full = bEnable3DCrowds && SpawnedCrowdTotalCount > 0 ? (Team == 0 ? HomeTargetAttendance : AwayTargetAttendance) : 0.0f;
		const float Shade = FMath::Lerp(1.0f, FMath::Clamp(CVarFM27SeatShade.GetValueOnGameThread(), 0.0f, 1.0f), FMath::Clamp((Full - 0.5f) / 0.45f, 0.0f, 1.0f));
		if (FMath::IsNearlyEqual(Shade, SeatShadeShown[Team], 0.002f))
		{
			continue;
		}
		SeatShadeShown[Team] = Shade;
		for (int32 i = 0; i < SeatMids[Team].Num(); ++i)
		{
			if (UMaterialInstanceDynamic* Mid = SeatMids[Team][i].Get())
			{
				const FLinearColor& Own = SeatColors[Team][i];
				Mid->SetVectorParameterValue(TEXT("baseColorFactor"), FLinearColor(Own.R * Shade, Own.G * Shade, Own.B * Shade, Own.A));
			}
		}
	}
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

void AFM27LiveBridgeActor::SetRoofCutawayOverride(bool bEnabled, float CutYCm, float MinZCm)
{
	bEnableRoofCutaway = bEnabled;
	RoofCutawayYCm = CutYCm;
	RoofCutawayMinZCm = MinZCm;
	UpdateStadiumRoofCutawayMpc(bEnableRoofCutaway && UsesNearSideCutaway() && IsValid(CustomStadiumActor));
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
