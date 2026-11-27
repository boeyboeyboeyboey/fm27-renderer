#pragma once

#include "CoreMinimal.h"
#include "GameFramework/Actor.h"
#include "FM27Retargeter.h"
#include "FM27SharedMemoryReader.h"
#include "FM27LiveBridgeActor.generated.h"

class ACineCameraActor;
class UMaterialInstanceDynamic;
class UMaterialInterface;
class USkeletalMesh;
class UFM27PoseableMeshComponent;

UCLASS(Blueprintable)
class FM27LIVEBRIDGE_API AFM27LiveBridgeActor : public AActor
{
	GENERATED_BODY()

public:
	AFM27LiveBridgeActor();

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27")
	TObjectPtr<USkeletalMesh> PlayerMeshAsset;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27")
	TObjectPtr<UMaterialInterface> KitBaseMaterial;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27")
	TObjectPtr<AActor> BallActor;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27")
	TObjectPtr<ACineCameraActor> BroadcastCamera;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27")
	bool bUseFM27LiveCamera = false;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27")
	bool bShowOfficials = false;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27")
	bool bShowHud = true;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "FM27")
	FString SharedMemoryMapName = TEXT("Local\\FM27_LiveBridge_v1");

	UFUNCTION(BlueprintCallable, Category = "FM27")
	bool InitializeLiveRig();

	UFUNCTION(BlueprintCallable, Category = "FM27")
	bool PollAndApplyNow(float DeltaTime = 0.016667f);

	UFUNCTION(BlueprintCallable, Category = "FM27")
	void ToggleCameraMode();

	UFUNCTION(BlueprintCallable, Category = "FM27")
	void ToggleOfficials();

	UFUNCTION(BlueprintCallable, Category = "FM27")
	void ToggleHud();

	UFUNCTION(BlueprintPure, Category = "FM27")
	bool IsBridgeConnected() const { return Reader.IsConnected(); }

	UFUNCTION(BlueprintPure, Category = "FM27")
	int64 GetFramesReceived() const { return static_cast<int64>(Reader.GetFramesReceived()); }

	UFUNCTION(BlueprintPure, Category = "FM27")
	int64 GetTearFailures() const { return static_cast<int64>(Reader.GetTearFailures()); }

	UFUNCTION(BlueprintPure, Category = "FM27")
	int64 GetSkippedFrames() const { return static_cast<int64>(Reader.GetSkippedFrames()); }

	UFUNCTION(BlueprintPure, Category = "FM27")
	int32 GetVisibleOnPitchCount() const { return VisibleEntityCount; }

	UFUNCTION(BlueprintPure, Category = "FM27")
	float GetMeasuredBridgeHz() const { return static_cast<float>(Reader.GetMeasuredHz()); }

	UFUNCTION(BlueprintPure, Category = "FM27")
	float GetLastTickComputeMs() const { return LastTickComputeMs; }

	UFUNCTION(BlueprintPure, Category = "FM27")
	FQuat GetRetargetBindOffset(int32 OutBoneIndex) const { return Retargeter.GetBindOffset(OutBoneIndex); }

	UFUNCTION(BlueprintPure, Category = "FM27")
	FString GetHudStatusLine() const { return CachedHudStatusLine; }

	UFUNCTION(BlueprintPure, Category = "FM27")
	FVector GetLatestBallLocationCm() const { return LatestBallPosCm; }

	/** Read-only access for HUD rendering. */
	bool ShouldDrawHud() const { return bShowHud; }

protected:
	virtual void BeginPlay() override;
	virtual void EndPlay(const EEndPlayReason::Type EndPlayReason) override;

public:
	virtual void Tick(float DeltaTime) override;

private:
	void EnsureSceneActorsBound();
	void DestroySpawnedPlayers();
	void ApplyKitMetadata(const FFM27MatchMetaBlock& Meta);
	void ApplyFrame(const FFM27FrameSlot& Slot, const FFM27MatchMetaBlock& Meta, float DeltaTime);
	void UpdateBroadcastCamera(const FFM27FrameSlot& Slot, const FVector& BallPosCm, float DeltaTime);
	void HideAllEntities();
	void RefreshHudStatusString(const FFM27FrameSlot* LatestSlot);

	FFM27SharedMemoryReader Reader;
	FFM27Retargeter         Retargeter;

	UPROPERTY(Transient)
	TArray<TObjectPtr<AActor>> EntityActors;

	UPROPERTY(Transient)
	TArray<TObjectPtr<UFM27PoseableMeshComponent>> EntityPoseComps;

	UPROPERTY(Transient)
	TArray<TObjectPtr<UMaterialInstanceDynamic>> KitShortsMats; // 0=HomeOut, 1=HomeGK, 2=AwayOut, 3=AwayGK, 4=Official

	UPROPERTY(Transient)
	TArray<TObjectPtr<UMaterialInstanceDynamic>> KitShirtMats;

	TArray<FFM27EntityPoseState> EntityPoseStates;
	int32                EntityLastUniqueIds[FM27_MAX_ENTITIES]{};
	int32                EntityLastKitPair[FM27_MAX_ENTITIES]{};

	bool    bRigInitialized = false;
	double  LastConnectAttemptSec = -10.0;
	double  LastMetaHeartbeatCheckSec = 0.0;

	bool    bHasSmoothTarget = false;
	FVector SmoothTargetCm = FVector::ZeroVector;
	FVector LatestBallPosCm = FVector(0.0, 0.0, 11.0);

	bool    bHasLastSlot = false;
	TUniquePtr<FFM27FrameSlot> ScratchSlot;
	TUniquePtr<FFM27FrameSlot> LastAppliedSlot;
	uint32  LastStreamFlags = 0;

	int32   VisibleEntityCount = 0;
	float   LastTickComputeMs = 0.0f;
	FString CachedHudStatusLine = TEXT("WAITING | Local\\FM27_LiveBridge_v1");
};
