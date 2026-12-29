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

	/**
	 * Counts the points of a body whose tangent or normal has no length, or that both point the same way. The graphics card divides by that length, and every triangle at such a
	 * point is drawn black, whatever light falls on it. All versions of the body are looked at, the first few points are written to the log.
	 */
	UFUNCTION(BlueprintCallable, Category = "FM27")
	static int32 CountBrokenNormals(USkeletalMesh* Body);

	/**
	 * Moves the points that CountBrokenNormals finds in the full version by up to 0.3 mm on the body and a third of a pixel in the kit picture and
	 * builds the body again, up to 8 times, until none is left. Crumbs of cloth under one square millimetre don't count. All other points stay as they are. Returns how many are left. Call it before the simpler versions are made.
	 */
	UFUNCTION(BlueprintCallable, Category = "FM27")
	static int32 RepairBrokenNormals(USkeletalMesh* Body);

	/** Shows the simpler versions of a mesh as they were made. Unreal otherwise thins the first one out by itself (build_crowd_people.py). */
	UFUNCTION(BlueprintCallable, Category = "FM27")
	static void KeepOwnVersions(UStaticMesh* Mesh);
};
