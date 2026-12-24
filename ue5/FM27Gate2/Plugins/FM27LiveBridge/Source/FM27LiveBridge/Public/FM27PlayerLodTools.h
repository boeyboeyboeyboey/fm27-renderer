#pragma once

#include "CoreMinimal.h"
#include "Kismet/BlueprintFunctionLibrary.h"
#include "FM27PlayerLodTools.generated.h"

class USkeletalMesh;

/** Editor helpers for build_player_lods.py. They do nothing in a game without the editor. */
UCLASS()
class FM27LIVEBRIDGE_API UFM27PlayerLodTools : public UBlueprintFunctionLibrary
{
	GENERATED_BODY()

public:
	/**
	 * Pulls the part of the shorts that the shirt covers inwards, by up to 1.2 cm. The two cloths lie a few millimetres apart, so
	 * with fewer triangles the shorts came through the shirt above its hem. Returns the number of points moved.
	 */
	UFUNCTION(BlueprintCallable, Category = "FM27")
	static int32 TuckShortsUnderShirt(USkeletalMesh* Body);
};
