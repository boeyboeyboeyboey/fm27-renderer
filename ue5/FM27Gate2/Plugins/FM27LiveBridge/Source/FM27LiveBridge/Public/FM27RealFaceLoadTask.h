#pragma once

#include "CoreMinimal.h"
#include "UObject/Object.h"
#include "FM27RealFaceLoadTask.generated.h"

class AFM27LiveBridgeActor;
class UglTFRuntimeAsset;
class USkeletalMesh;
class FglTFRuntimeParser;

/**
 * One async RealFaces head load. Receives the two glTFRuntime dynamic-delegate callbacks (asset parsed, skeletal mesh built)
 * and forwards them to the owning bridge actor. Rooted while its glTFRuntime calls run, so GC cannot free it or its asset
 * under the worker threads; Release() un-roots both.
 */
UCLASS()
class FM27LIVEBRIDGE_API UFM27RealFaceLoadTask : public UObject
{
	GENERATED_BODY()

public:
	/** Game thread: the worker finished parsing (Parser may be invalid). Ignored once the task is finished or abandoned. */
	void OnParsed(TSharedPtr<FglTFRuntimeParser> Parser);

	UFUNCTION()
	void OnMeshLoaded(USkeletalMesh* LoadedMesh);

	/** Roots the task (call before the first glTFRuntime async call). */
	void MarkInFlight();
	/** Roots the asset (call once the asset exists, before its async mesh load). */
	void SetAsset(UglTFRuntimeAsset* InAsset);
	/** Un-roots the task, drops the asset reference and returns the still-rooted asset (null if none): the caller un-roots it later,
	 *  not inside the glTFRuntime callback that a worker thread is blocked on. Later callbacks are ignored. */
	UglTFRuntimeAsset* Release();
	/** Watchdog: un-roots the task and ignores later callbacks, but leaves the asset rooted (leaked) because a worker may still use its parser. */
	void Abandon();
	bool IsFinished() const { return bFinished; }

	TWeakObjectPtr<AFM27LiveBridgeActor> Owner;
	int32 UniqueId = 0;
	FString GlbPath;

	double RequestSec = 0.0;   // asset load requested
	double StageStartSec = 0.0; // start of the current stage (parse, then mesh build); the watchdog times each stage
	double AssetSec = 0.0;     // asset callback (game thread)
	double MeshSec = 0.0;      // mesh callback (game thread)

	UPROPERTY(Transient)
	TObjectPtr<UglTFRuntimeAsset> Asset;

private:
	bool bTaskRooted = false;
	bool bAssetRooted = false;
	bool bFinished = false;
};
