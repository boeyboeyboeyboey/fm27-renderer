#include "FM27PlayerLodTools.h"
#include "FM27LiveBridgeModule.h"

#include "Engine/SkeletalMesh.h"
#include "Engine/StaticMesh.h"
#include "Rendering/SkeletalMeshLODModel.h"
#include "Rendering/SkeletalMeshModel.h"
#include "SkeletalMeshAttributes.h"
#if WITH_EDITOR
#include "SkinnedAssetCompiler.h"
#endif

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

#if WITH_EDITOR
/** The points of one version whose tangent or normal has no length, or that point the same way ("not a number" counts too). */
static TArray<FSoftSkinVertex> FindBrokenPoints(USkeletalMesh* Body, int32 Version, int32& OutAll)
{
	TArray<FSoftSkinVertex> Broken;
	OutAll = 0;
	for (const FSkelMeshSection& Section : Body->GetImportedModel()->LODModels[Version].Sections)
	{
		for (const FSoftSkinVertex& Vertex : Section.SoftVertices)
		{
			++OutAll;
			const FVector3f Normal(Vertex.TangentZ.X, Vertex.TangentZ.Y, Vertex.TangentZ.Z);
			if (!(Vertex.TangentX.SizeSquared() > 0.25f && Normal.SizeSquared() > 0.25f && FVector3f::CrossProduct(Normal, Vertex.TangentX).SizeSquared() > 0.0001f))
			{
				Broken.Add(Vertex);
			}
		}
	}
	return Broken;
}

static bool HasPoints(USkeletalMesh* Body)
{
	if (Body)
	{
		FSkinnedAssetCompilingManager::Get().FinishCompilation({ Body });      // a mesh that was just loaded has no points yet
	}
	return Body && Body->GetImportedModel() && Body->GetImportedModel()->LODModels.Num() > 0;
}
#endif

int32 UFM27PlayerLodTools::CountBrokenNormals(USkeletalMesh* Body)
{
	int32 NumBroken = 0;
#if WITH_EDITOR
	if (!HasPoints(Body))
	{
		return INDEX_NONE;
	}
	for (int32 Version = 0; Version < Body->GetImportedModel()->LODModels.Num(); ++Version)
	{
		int32 All = 0;
		const TArray<FSoftSkinVertex> Broken = FindBrokenPoints(Body, Version, All);
		for (int32 i = 0; i < FMath::Min(Broken.Num(), 6); ++i)
		{
			UE_LOG(LogFM27LiveBridge, Log, TEXT("[PlayerLods] %s version %d: broken point at %s, tangent %s, normal %s, picture %.4f %.4f"), *Body->GetName(), Version,
				*Broken[i].Position.ToString(), *Broken[i].TangentX.ToString(), *Broken[i].TangentZ.ToString(), Broken[i].UVs[0].X, Broken[i].UVs[0].Y);
		}
		UE_LOG(LogFM27LiveBridge, Log, TEXT("[PlayerLods] %s version %d: %d of %d points have a broken tangent or normal"), *Body->GetName(), Version, Broken.Num(), All);
		NumBroken += Broken.Num();
	}
#endif
	return NumBroken;
}

int32 UFM27PlayerLodTools::RepairBrokenNormals(USkeletalMesh* Body)
{
	int32 NumLeft = INDEX_NONE;
#if WITH_EDITOR
	FMeshDescription* Desc = Body ? Body->GetMeshDescription(0) : nullptr;
	if (!Desc || !HasPoints(Body))
	{
		return NumLeft;
	}
	FSkeletalMeshAttributes Attributes(*Desc);
	const TVertexAttributesRef<FVector3f> Positions = Attributes.GetVertexPositions();
	const TVertexInstanceAttributesRef<FVector2f> Pictures = Attributes.GetVertexInstanceUVs();
	FRandomStream Random(2912);
	constexpr int32 MaxPasses = 8;
	for (int32 Pass = 0; Pass <= MaxPasses; ++Pass)
	{
		int32 All = 0;
		TArray<FSoftSkinVertex> Broken = FindBrokenPoints(Body, 0, All);
		const int32 NumFound = Broken.Num();
		// Loose crumbs of cloth far below a square millimetre never get a normal. Nobody can see them, they stay as they are.
		Broken.RemoveAll([Desc, &Positions](const FSoftSkinVertex& Point)
		{
			float AreaCm2 = 0.0f;
			bool bFound = false;
			for (const FVertexID Vertex : Desc->Vertices().GetElementIDs())
			{
				if (Positions[Vertex].Equals(Point.Position, 0.0005f))
				{
					bFound = true;
					for (const FTriangleID Triangle : Desc->GetVertexConnectedTriangles(Vertex))
					{
						const TArrayView<const FVertexID> Corners = Desc->GetTriangleVertices(Triangle);
						AreaCm2 += 0.5f * FVector3f::CrossProduct(Positions[Corners[1]] - Positions[Corners[0]], Positions[Corners[2]] - Positions[Corners[0]]).Size();
					}
				}
			}
			return bFound && AreaCm2 < 0.01f;
		});
		NumLeft = Broken.Num();
		UE_LOG(LogFM27LiveBridge, Log, TEXT("[PlayerLods] %s: %d of %d points have a broken tangent or normal after %d repairs, and %d on crumbs"), *Body->GetName(), NumLeft, All, Pass, NumFound - NumLeft);
		if (NumLeft == 0 || Pass == MaxPasses)
		{
			break;
		}
		for (const FSoftSkinVertex& Point : Broken)
		{
			// All corners at this place move together, or a seam would open there.
			const FVector3f Moved = Point.Position + FVector3f(Random.VRand()) * 0.03f;
			const FVector2f PictureMoved = FVector2f(Random.FRandRange(-1.0f, 1.0f), Random.FRandRange(-1.0f, 1.0f)) / 3072.0f;
			for (const FVertexID Vertex : Desc->Vertices().GetElementIDs())
			{
				if (!Positions[Vertex].Equals(Point.Position, 0.0005f))
				{
					continue;
				}
				for (const FVertexInstanceID Corner : Desc->GetVertexVertexInstanceIDs(Vertex))
				{
					if (Pictures.Get(Corner, 0).Equals(Point.UVs[0], 0.00002f))
					{
						Pictures.Set(Corner, 0, Point.UVs[0] + PictureMoved);
					}
				}
				Positions[Vertex] = Moved;
			}
		}
		Body->ModifyMeshDescription(0);
		Body->CommitMeshDescription(0);
		Body->Build();
		if (!HasPoints(Body))
		{
			return INDEX_NONE;
		}
	}
#endif
	return NumLeft;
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
