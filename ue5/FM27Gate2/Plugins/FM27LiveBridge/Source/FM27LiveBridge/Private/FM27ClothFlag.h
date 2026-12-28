#pragma once

#include "FM27CornerFlagSim.h"

class UMaterialInstanceDynamic;
class UObject;
class UStaticMesh;
class UTexture2D;

// What the corner flags and the assistants' flags share: one mesh, one material (M_CornerFlag) and for each flag a small texture with the place of
// every point. FM27LiveBridgeActor_Flags.cpp
namespace FM27ClothFlag
{
	/** Size only says which part of the pole is under the sleeve of the cloth. Around: how far the material may move a point of the mesh */
	UStaticMesh* BuildMesh(UObject* Outer, const FM27CornerFlag::FFlag::FSize& Size, const FVector& Around);
	/** An empty texture for the points, already in the material as FlagShape */
	UTexture2D* MakeShape(const FString& Name, UMaterialInstanceDynamic* Mid);
	/** Origin: where the mesh component is, in the space of the flag. Drawn: the shape of the last picture. bCut: the flag was put there, it did not move there */
	void UploadShape(UTexture2D* Tex, const FM27CornerFlag::FFlag& Flag, TArray<float>& Drawn, const FM27CornerFlag::FPoint& Origin, bool bCut);
}
