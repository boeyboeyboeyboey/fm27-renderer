#pragma once

#include "CoreMinimal.h"
#include "Kismet/BlueprintFunctionLibrary.h"
#include "FM27PlayerLodTools.generated.h"

class USkeletalMesh;
class UStaticMesh;

/** Editor helpers for build_player_lods.py and build_crowd_people.py. They do nothing in a game without the editor. */
UCLASS()
class FM27LIVEBRIDGE_API UFM27PlayerLodTools : public UBlueprintFunctionLibrary
{
	GENERATED_BODY()

public:
	/**
	 * Pulls the part of the shorts that the shirt covers inwards, by up to 1.2 cm. The two cloths lie a few millimetres apart, so
	 * with fewer triangles the shorts came through the shirt above its hem. Returns the number of points moved.
	 * With FrontCm above 0 the shorts get narrower by that much in front and by SideCm elsewhere, from 10 cm below the hem upwards: a raised
	 * thigh or a bent back pushes them out by up to 3 cm, and they tore the hem of the shirt.
	 */
	UFUNCTION(BlueprintCallable, Category = "FM27")
	static int32 TuckShortsUnderShirt(USkeletalMesh* Body, float FrontCm = 0.0f, float SideCm = 0.0f);

	/** Shows the simpler versions of a mesh as they were made. Unreal otherwise thins the first one out by itself (build_crowd_people.py). */
	UFUNCTION(BlueprintCallable, Category = "FM27")
	static void KeepOwnVersions(UStaticMesh* Mesh);
};
