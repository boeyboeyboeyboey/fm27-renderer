#include "FM27PlayerLodTools.h"
#include "FM27LiveBridgeModule.h"

#include "Engine/SkeletalMesh.h"
#include "Engine/StaticMesh.h"
#include "SkeletalMeshAttributes.h"

int32 UFM27PlayerLodTools::TuckShortsUnderShirt(USkeletalMesh* Body, float FrontCm, float SideCm)
{
	int32 NumMoved = 0;
#if WITH_EDITOR
	FMeshDescription* Desc = Body ? Body->GetMeshDescription(0) : nullptr;
	if (!Desc)
	{
		return 0;
	}
	FSkeletalMeshAttributes Attributes(*Desc);
	const TVertexAttributesRef<FVector3f> Positions = Attributes.GetVertexPositions();
	const TPolygonGroupAttributesRef<FName> SlotNames = Attributes.GetPolygonGroupMaterialSlotNames();

	// Loose pieces of the kit: every point leads to the lowest point of its piece.
	TArray<int32> Piece;
	Piece.Init(INDEX_NONE, Desc->Vertices().GetArraySize());
	auto Root = [&Piece](int32 V)
	{
		while (Piece[V] != V)
		{
			V = Piece[V] = Piece[Piece[V]];
		}
		return V;
	};
	for (const FTriangleID Triangle : Desc->Triangles().GetElementIDs())
	{
		if (SlotNames[Desc->GetTrianglePolygonGroup(Triangle)] != FName(TEXT("KitCloth")))
		{
			continue;
		}
		const TArrayView<const FVertexID> Corners = Desc->GetTriangleVertices(Triangle);
		for (const FVertexID Corner : Corners)
		{
			if (Piece[Corner] == INDEX_NONE)
			{
				Piece[Corner] = Corner;
			}
		}
		for (int32 k = 1; k < 3; ++k)
		{
			const int32 A = Root(Corners[0]);
			const int32 B = Root(Corners[k]);
			Piece[FMath::Max(A, B)] = FMath::Min(A, B);
		}
	}
	TMap<int32, FBox3f> Boxes;
	for (int32 V = 0; V < Piece.Num(); ++V)
	{
		if (Piece[V] != INDEX_NONE)
		{
			Boxes.FindOrAdd(Root(V), FBox3f(ForceInit)) += Positions[FVertexID(V)];
		}
	}

	// Standing pose, centimetres: the shirt reaches the shoulders, the shorts lie between knee and waist. The hem is not level, so its
	// height is taken for every 10 degrees around the body.
	constexpr int32 NumSectors = 36;
	float HemZ[NumSectors];
	for (float& Z : HemZ)
	{
		Z = UE_BIG_NUMBER;
	}
	auto Sector = [](const FVector3f& P)
	{
		return FMath::Clamp(FMath::FloorToInt32((FMath::Atan2(P.Y, P.X) / UE_TWO_PI + 0.5f) * NumSectors), 0, NumSectors - 1);
	};
	TArray<FVertexID> Shorts;
	for (int32 V = 0; V < Piece.Num(); ++V)
	{
		if (Piece[V] == INDEX_NONE)
		{
			continue;
		}
		const FVertexID Vertex(V);
		const FBox3f& Box = Boxes.FindChecked(Root(V));
		if (Box.Max.Z > 125.0f && Box.Min.Z > 80.0f)
		{
			float& Z = HemZ[Sector(Positions[Vertex])];
			Z = FMath::Min(Z, Positions[Vertex].Z);
		}
		else if (Box.Max.Z < 115.0f && Box.Min.Z > 50.0f && Box.Min.Z < 80.0f)
		{
			Shorts.Add(Vertex);
		}
	}
	for (const FVertexID Vertex : Shorts)
	{
		FVector3f& P = Positions[Vertex];
		const int32 S = Sector(P);
		const float Hem = FMath::Max3(HemZ[(S + NumSectors - 1) % NumSectors], HemZ[S], HemZ[(S + 1) % NumSectors]);
		const float InwardCm = 1.2f * FMath::SmoothStep(Hem + 0.4f, Hem + 2.5f, P.Z);
		const float RadiusCm = FVector2f(P.X, P.Y).Size();
		if (FrontCm > 0.0f)
		{
			// Towards the thigh bone where the legs are apart, towards the middle of the hips above 80 to 90 cm. All bodies share one skeleton.
			const float BoneX = FMath::Clamp(P.X / 4.0f, -1.0f, 1.0f) * FMath::Lerp(9.97f, 12.33f, (93.5f - P.Z) / 43.3f) * (1.0f - FMath::SmoothStep(80.0f, 90.0f, P.Z));
			const FVector2f Out(P.X - BoneX, P.Y - 2.4f);
			const float Away = FMath::Max(Out.Size(), 0.001f);
			const float Narrower = FMath::Lerp(SideCm, FrontCm, FMath::SmoothStep(0.2f, 0.75f, Out.Y / Away)) * FMath::SmoothStep(78.0f, 86.0f, P.Z);
			const float Share = FMath::Min(FMath::Max(Narrower, InwardCm) / Away, 0.45f);
			P.X -= Out.X * Share;
			P.Y -= Out.Y * Share;
			NumMoved += Share > 0.0f;
		}
		else if (InwardCm > 0.0f && RadiusCm > 5.0f)
		{
			P.X *= 1.0f - InwardCm / RadiusCm;
			P.Y *= 1.0f - InwardCm / RadiusCm;
			++NumMoved;
		}
	}
	if (NumMoved > 0)
	{
		Body->ModifyMeshDescription(0);
		Body->CommitMeshDescription(0);
		Body->Build();
	}
	UE_LOG(LogFM27LiveBridge, Log, TEXT("[PlayerLods] %s: %d kit pieces, shirt hem %.1f cm high in front and %.1f cm behind, %d of %d points of the shorts moved"),
		*Body->GetName(), Boxes.Num(), HemZ[NumSectors * 3 / 4], HemZ[NumSectors / 4], NumMoved, Shorts.Num());
#endif
	return NumMoved;
}

void UFM27PlayerLodTools::KeepOwnVersions(UStaticMesh* Mesh)
{
#if WITH_EDITOR
	for (int32 Version = 0; Mesh && Version < Mesh->GetNumSourceModels(); ++Version)
	{
		FMeshReductionSettings& Reduction = Mesh->GetSourceModel(Version).ReductionSettings;
		Reduction.PercentTriangles = 1.0f;
		Reduction.PercentVertices = 1.0f;
		Reduction.BaseLODModel = Version;
	}
	if (Mesh)
	{
		Mesh->Build(true);
	}
#endif
}
