// Fans with human shapes: six dressed people (build_crowd_people.py) instead of one plain figure, each in three levels of detail, which Unreal picks
// for every single fan. They sit where the plain fans sit and take their mood, clothes and colours from the same numbers. The plain ones stay
// loaded, hidden: seats, stored light and the switch use them.
#include "FM27LiveBridgeActor.h"

#include "Components/InstancedStaticMeshComponent.h"
#include "Engine/StaticMesh.h"
#include "Engine/Texture2D.h"
#include "HAL/IConsoleManager.h"
#include "Materials/MaterialInstanceDynamic.h"
#include "StaticMeshResources.h"

#include "FM27LiveBridgeActorInternal.h"

static TAutoConsoleVariable<int32> CVarFM27FanShapes(
	TEXT("r.FM27.FanShapes"), 1,
	TEXT("Fans in the stands: 1 = six different people in clothes, with about thirty ways to sit, clap and cheer, 0 = one plain figure, as before 28 Dec 2026. Can be changed during a match."));

namespace FM27CrowdPeople
{
	// Share of each person, in the order of prepare_crowd_people.py: a young man, a heavy one in a jacket, an old one, one in a shirt, two women
	constexpr float UpTo[] = { 0.22f, 0.41f, 0.53f, 0.75f, 0.88f, 1.0f };
	constexpr int32 Num = UE_ARRAY_COUNT(UpTo);
	// Size of a fan on the picture, as a share of its height, from which he gets his next simpler version. It counts the room for raised arms
	// (bounds in build_crowd_people.py), so a sitting fan is about 40% of it: from the match camera everybody is the simplest one.
	constexpr float Screen[] = { 1.0f, 0.250f, 0.165f };
}

bool AFM27LiveBridgeActor::LoadCrowdPeople()
{
	if (CrowdPeopleMeshes.IsEmpty())
	{
		// Their material also moves those who hold a flag. Without these pictures Unreal could not draw any of them
		if (!LoadObject<UTexture2D>(nullptr, TEXT("/FM27LiveBridge/Crowd/T_CrowdHolders_Moves.T_CrowdHolders_Moves"), nullptr, LOAD_Quiet | LOAD_NoWarn))
		{
			UE_LOG(LogFM27LiveBridge, Warning, TEXT("[Crowd] the flag holders' movements are missing (build_crowd_flags.py makes them), the stands show plain figures"));
			return false;
		}
		CrowdPeopleBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/FM27LiveBridge/M_CrowdPeople.M_CrowdPeople"), nullptr, LOAD_Quiet | LOAD_NoWarn);
		for (int32 i = 0; i < FM27CrowdPeople::Num; ++i)
		{
			UStaticMesh* Mesh = LoadObject<UStaticMesh>(nullptr, *FString::Printf(TEXT("/FM27LiveBridge/Crowd/SM_CrowdPeople_%d.SM_CrowdPeople_%d"), i, i), nullptr, LOAD_Quiet | LOAD_NoWarn);
			if (!Mesh || !CrowdPeopleBaseMaterial)
			{
				UE_LOG(LogFM27LiveBridge, Warning, TEXT("[Crowd] the people are missing (build_crowd_people.py makes them), the stands show plain figures"));
				CrowdPeopleMeshes.Reset();
				return false;
			}
			if (FStaticMeshRenderData* Data = Mesh->GetRenderData())
			{
				for (int32 Lod = 0; Lod < FMath::Min<int32>(Data->LODResources.Num(), UE_ARRAY_COUNT(FM27CrowdPeople::Screen)); ++Lod)
				{
					Data->ScreenSize[Lod].Default = FM27CrowdPeople::Screen[Lod];
				}
			}
			CrowdPeopleMeshes.Add(Mesh);
		}
	}
	return true;
}

void AFM27LiveBridgeActor::FillCrowdPeople(const TArray<FTransform>& Seats, const TArray<float>& Data, int32 NumData)
{
	using namespace FM27CrowdPeople;
	if (CrowdPeopleISMs.Num() != Num)
	{
		return;
	}
	TArray<FTransform> Places[Num];
	TArray<float> Numbers[Num];
	for (int32 i = 0; i < Seats.Num(); ++i)
	{
		const float* Own = &Data[i * NumData];
		const float Pick = FMath::Frac(Own[2] * 91.7f + Own[3] * 37.3f);
		int32 Who = 0;
		while (Who < Num - 1 && Pick >= UpTo[Who])
		{
			++Who;
		}
		Places[Who].Add(Seats[i]);
		Numbers[Who].Append(Own, NumData);
	}
	for (int32 Who = 0; Who < Num; ++Who)
	{
		if (UInstancedStaticMeshComponent* People = CrowdPeopleISMs[Who])
		{
			People->SetNumCustomDataFloats(NumData);
			People->AddInstances(Places[Who], false, true);
			for (int32 i = 0; i < Places[Who].Num(); ++i)
			{
				People->SetCustomData(i, TArrayView<const float>(&Numbers[Who][i * NumData], NumData), i == Places[Who].Num() - 1);
			}
			People->MarkRenderStateDirty();
		}
	}
	UpdateCrowdPeople();
	UE_LOG(LogFM27LiveBridge, Log, TEXT("[Crowd] %d people: %d, %d, %d, %d, %d, %d of each kind"), Seats.Num(), Places[0].Num(), Places[1].Num(), Places[2].Num(), Places[3].Num(), Places[4].Num(), Places[5].Num());
}

void AFM27LiveBridgeActor::ClearCrowdPeople()
{
	for (UInstancedStaticMeshComponent* People : CrowdPeopleISMs)
	{
		if (IsValid(People))
		{
			People->ClearInstances();
			People->SetVisibility(false, false);
			People->MarkRenderStateDirty();
		}
	}
}

/** With every picture: which of the two crowds is shown, and the numbers of the plain fans for the people */
void AFM27LiveBridgeActor::UpdateCrowdPeople()
{
	if (CrowdPeopleISMs.IsEmpty() || !IsValid(CrowdSpectatorISM) || !IsValid(CrowdPeopleMid) || !IsValid(CrowdSpectatorMid))
	{
		return;
	}
	const bool bFull = SpawnedCrowdTotalCount > 0;
	// Until their shaders are there Unreal would draw grey dummies. The plain fans stay that long.
	static TWeakObjectPtr<UMaterialInterface> Asked, Ready;
	if (Ready != CrowdPeopleBaseMaterial && CrowdPeopleBaseMaterial->IsComplete())
	{
		Ready = CrowdPeopleBaseMaterial;
	}
	const bool bReady = Ready == CrowdPeopleBaseMaterial;
	if (!bReady && Asked != CrowdPeopleBaseMaterial)
	{
		CrowdPeopleBaseMaterial->CacheShaders(EMaterialShaderPrecompileMode::Background);
		Asked = CrowdPeopleBaseMaterial;
	}
	const bool bPeople = bFull && bReady && CVarFM27FanShapes.GetValueOnGameThread() != 0;
	if (bPeople)
	{
		static const FName Scalars[] = { TEXT("CrowdTime"), TEXT("HomeClipA"), TEXT("HomeClipB"), TEXT("HomeStandProb"), TEXT("HomeEnergy"), TEXT("AwayClipA"), TEXT("AwayClipB"),
			TEXT("AwayStandProb"), TEXT("AwayEnergy"), TEXT("HomeAttendanceFrac"), TEXT("AwayAttendanceFrac"), TEXT("HomeKitPct"), TEXT("AwayKitPct"), TEXT("Cold"), TEXT("Warm"), TEXT("Wet"), TEXT("Everyday"), TEXT("FansLight") };
		static const FName Colors[] = { TEXT("HomePrimaryColor"), TEXT("HomeSecondaryColor"), TEXT("AwayPrimaryColor"), TEXT("AwaySecondaryColor") };
		// The time of the last picture, unless a replay has jumped
		float Last = 0.0f, Now = 0.0f;
		CrowdPeopleMid->GetScalarParameterValue(Scalars[0], Last);
		CrowdSpectatorMid->GetScalarParameterValue(Scalars[0], Now);
		CrowdPeopleMid->SetScalarParameterValue(TEXT("CrowdTimeLast"), FMath::Abs(Now - Last) < 0.2f ? Last : Now);
		for (const FName& Name : Scalars)
		{
			float Value = 0.0f;
			if (CrowdSpectatorMid->GetScalarParameterValue(Name, Value))
			{
				CrowdPeopleMid->SetScalarParameterValue(Name, Value);
			}
		}
		for (const FName& Name : Colors)
		{
			FLinearColor Value;
			if (CrowdSpectatorMid->GetVectorParameterValue(Name, Value))
			{
				CrowdPeopleMid->SetVectorParameterValue(Name, Value);
			}
		}
	}
	if (CrowdSpectatorISM->IsVisible() != (bFull && !bPeople))
	{
		CrowdSpectatorISM->SetVisibility(bFull && !bPeople, false);
	}
	for (UInstancedStaticMeshComponent* People : CrowdPeopleISMs)
	{
		if (IsValid(People) && People->IsVisible() != bPeople)
		{
			People->SetVisibility(bPeople, false);
		}
	}
	UpdateSupporterFlags(bPeople);
}
