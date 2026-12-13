#include "FM27RealFaceLoadTask.h"
#include "FM27LiveBridgeActor.h"
#include "Engine/SkeletalMesh.h"
#include "glTFRuntimeAsset.h"
#include "glTFRuntimeParser.h"

void UFM27RealFaceLoadTask::OnParsed(TSharedPtr<FglTFRuntimeParser> Parser)
{
	if (bFinished)
	{
		return;
	}
	if (AFM27LiveBridgeActor* Bridge = Owner.Get())
	{
		Bridge->HandleRealFaceParsed(this, Parser);
	}
	else
	{
		Abandon();
	}
}

void UFM27RealFaceLoadTask::OnMeshLoaded(USkeletalMesh* LoadedMesh)
{
	if (bFinished)
	{
		return;
	}
	if (AFM27LiveBridgeActor* Bridge = Owner.Get())
	{
		Bridge->HandleRealFaceMeshLoaded(this, LoadedMesh);
	}
	else
	{
		Abandon();
	}
}

void UFM27RealFaceLoadTask::MarkInFlight()
{
	if (!bTaskRooted)
	{
		AddToRoot();
		bTaskRooted = true;
	}
}

void UFM27RealFaceLoadTask::SetAsset(UglTFRuntimeAsset* InAsset)
{
	Asset = InAsset;
	if (InAsset && !bAssetRooted)
	{
		InAsset->AddToRoot();
		bAssetRooted = true;
	}
}

UglTFRuntimeAsset* UFM27RealFaceLoadTask::Release()
{
	bFinished = true;
	UglTFRuntimeAsset* StillRooted = (bAssetRooted && Asset) ? Asset.Get() : nullptr;
	bAssetRooted = false;
	Asset = nullptr;
	if (bTaskRooted)
	{
		bTaskRooted = false;
		RemoveFromRoot();
	}
	return StillRooted;
}

void UFM27RealFaceLoadTask::Abandon()
{
	bFinished = true;
	bAssetRooted = false; // stays rooted on purpose
	Asset = nullptr;
	if (bTaskRooted)
	{
		bTaskRooted = false;
		RemoveFromRoot();
	}
}
