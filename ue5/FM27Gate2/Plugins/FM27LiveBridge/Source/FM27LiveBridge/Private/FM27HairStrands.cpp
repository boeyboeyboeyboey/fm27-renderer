#include "FM27HairStrands.h"
#include "FM27LiveBridgeModule.h"
#include "glTFRuntimeParser.h"
#include "Engine/SkeletalMesh.h"
#include "Math/RandomStream.h"
#include "Rendering/SkeletalMeshLODRenderData.h"
#include "Rendering/SkeletalMeshRenderData.h"

namespace
{
	constexpr float FuzzPerCm2 = 45.0f;
	constexpr int32 MaxFuzz = 5000;
	constexpr int32 NumStrays = 700;
	constexpr int32 StraySteps = 5;

	/** Box-shrunk copy of a head texture, linear colour, alpha kept. */
	struct FPicture
	{
		int32 W = 0;
		int32 H = 0;
		TArray<FVector4f> Px;

		bool Load(FglTFRuntimeParser& Parser, int32 Image, int32 Shrink)
		{
			TArray64<uint8> Raw;
			int32 SrcW = 0;
			int32 SrcH = 0;
			EPixelFormat Format = PF_Unknown;
			FglTFRuntimeImagesConfig Config;
			Config.bSRGB = true;
			if (!Parser.LoadImage(Image, Raw, SrcW, SrcH, Format, Config) || Format != PF_B8G8R8A8 || SrcW < Shrink || SrcH < Shrink
				|| Raw.Num() < static_cast<int64>(SrcW) * SrcH * 4)
			{
				return false;
			}
			W = SrcW / Shrink;
			H = SrcH / Shrink;
			Px.SetNumZeroed(W * H);
			for (int32 Y = 0; Y < H; ++Y)
			{
				for (int32 X = 0; X < W; ++X)
				{
					FVector4f Sum(0, 0, 0, 0);
					for (int32 J = 0; J < Shrink; ++J)
					{
						for (int32 I = 0; I < Shrink; ++I)
						{
							const uint8* P = &Raw[(static_cast<int64>(Y * Shrink + J) * SrcW + X * Shrink + I) * 4];
							const FLinearColor C = FLinearColor::FromSRGBColor(FColor(P[2], P[1], P[0]));
							Sum += FVector4f(C.R, C.G, C.B, P[3] / 255.0f);
						}
					}
					Px[Y * W + X] = Sum / static_cast<float>(Shrink * Shrink);
				}
			}
			return true;
		}

		const FVector4f& At(int32 X, int32 Y) const
		{
			return Px[((Y % H) + H) % H * W + ((X % W) + W) % W];
		}

		const FVector4f& At(const FVector2D& UV) const
		{
			return At(FMath::FloorToInt32(UV.X * W), FMath::FloorToInt32(UV.Y * H));
		}

		static float Luma(const FVector4f& C)
		{
			return 0.2126f * C.X + 0.7152f * C.Y + 0.0722f * C.Z;
		}

		/** Strand direction in texels at UV (structure tensor over 7x7 texels). False where the picture shows none. */
		bool StrandAt(const FVector2D& UV, FVector2D& OutTexels) const
		{
			const int32 X0 = FMath::FloorToInt32(UV.X * W);
			const int32 Y0 = FMath::FloorToInt32(UV.Y * H);
			auto F = [this](int32 X, int32 Y)
			{
				const FVector4f& C = At(X, Y);
				return static_cast<double>(C.W * (0.35f + 2.0f * Luma(C)));
			};
			double XX = 0.0;
			double YY = 0.0;
			double XY = 0.0;
			for (int32 J = -3; J <= 3; ++J)
			{
				for (int32 I = -3; I <= 3; ++I)
				{
					const double Gx = F(X0 + I + 1, Y0 + J) - F(X0 + I - 1, Y0 + J);
					const double Gy = F(X0 + I, Y0 + J + 1) - F(X0 + I, Y0 + J - 1);
					XX += Gx * Gx;
					YY += Gy * Gy;
					XY += Gx * Gy;
				}
			}
			const double Energy = XX + YY;
			if (Energy < 1e-6 || FMath::Sqrt(FMath::Square(XX - YY) + 4.0 * XY * XY) < 0.25 * Energy)
			{
				return false;
			}
			const double Angle = 0.5 * FMath::Atan2(2.0 * XY, XX - YY);
			OutTexels = FVector2D(-FMath::Sin(Angle), FMath::Cos(Angle));
			return true;
		}
	};

	FglTFRuntimePrimitive MakeSection(const FglTFRuntimePrimitive& Like, const TCHAR* Name)
	{
		FglTFRuntimePrimitive Section;
		Section.Material = Like.Material;
		Section.MaterialName = Name;
		Section.bHasMaterial = Like.bHasMaterial;
		Section.OverrideBoneMap = Like.OverrideBoneMap;
		Section.Joints.SetNum(Like.Joints.Num());
		Section.Weights.SetNum(Like.Weights.Num());
		Section.UVs.SetNum(2);
		Section.bHighPrecisionUVs = Like.bHighPrecisionUVs;
		Section.bHighPrecisionWeights = Like.bHighPrecisionWeights;
		Section.bHasIndices = true;
		return Section;
	}

	uint32 AddVertex(FglTFRuntimePrimitive& To, const FglTFRuntimePrimitive& From, uint32 SkinLike, const FVector& Position, const FVector& Along,
		const FVector2D& UV, double Width, double Id)
	{
		To.Positions.Add(Position);
		To.Normals.Add(Along);
		To.UVs[0].Add(UV);
		To.UVs[1].Add(FVector2D(Width, Id));
		for (int32 Set = 0; Set < From.Joints.Num(); ++Set)
		{
			To.Joints[Set].Add(From.Joints[Set].IsValidIndex(SkinLike) ? From.Joints[Set][SkinLike] : FglTFRuntimeUInt16Vector4());
		}
		for (int32 Set = 0; Set < From.Weights.Num(); ++Set)
		{
			To.Weights[Set].Add(From.Weights[Set].IsValidIndex(SkinLike) ? From.Weights[Set][SkinLike] : FVector4(0, 0, 0, 0));
		}
		return static_cast<uint32>(To.Positions.Num() - 1);
	}

	/** A point on a triangle. */
	struct FSpot
	{
		uint32 V[3];
		FVector P;
		FVector N;
		FVector2D UV;
	};

	/** Area weighted random points on a mesh section. */
	struct FSpots
	{
		const FglTFRuntimePrimitive& Mesh;
		TArray<double> Sum;

		explicit FSpots(const FglTFRuntimePrimitive& InMesh) : Mesh(InMesh)
		{
			double Total = 0.0;
			Sum.Reserve(Mesh.Indices.Num() / 3);
			for (int32 T = 0; T + 2 < Mesh.Indices.Num(); T += 3)
			{
				const FVector& A = Mesh.Positions[Mesh.Indices[T]];
				Total += 0.5 * FVector::CrossProduct(Mesh.Positions[Mesh.Indices[T + 1]] - A, Mesh.Positions[Mesh.Indices[T + 2]] - A).Size();
				Sum.Add(Total);
			}
		}

		double Area() const { return Sum.Num() > 0 ? Sum.Last() : 0.0; }

		FSpot Pick(FRandomStream& Rand) const
		{
			const int32 Tri = FMath::Min(Algo::LowerBound(Sum, Rand.FRand() * Area()), Sum.Num() - 1);
			double B = Rand.FRand();
			double C = Rand.FRand();
			if (B + C > 1.0)
			{
				B = 1.0 - B;
				C = 1.0 - C;
			}
			const double A = 1.0 - B - C;
			FSpot S;
			for (int32 K = 0; K < 3; ++K)
			{
				S.V[K] = Mesh.Indices[Tri * 3 + K];
			}
			S.P = Mesh.Positions[S.V[0]] * A + Mesh.Positions[S.V[1]] * B + Mesh.Positions[S.V[2]] * C;
			S.N = (Mesh.Normals[S.V[0]] * A + Mesh.Normals[S.V[1]] * B + Mesh.Normals[S.V[2]] * C).GetSafeNormal();
			S.UV = Mesh.UVs[0][S.V[0]] * A + Mesh.UVs[0][S.V[1]] * B + Mesh.UVs[0][S.V[2]] * C;
			return S;
		}
	};

	/** Turns a direction in texture texels into one along the triangle. */
	struct FTexelToWorld
	{
		FVector PerU = FVector::ZeroVector;
		FVector PerV = FVector::ZeroVector;
		bool bValid = false;

		FTexelToWorld(const FglTFRuntimePrimitive& Mesh, const FSpot& S, const FPicture& Picture)
		{
			const FVector E1 = Mesh.Positions[S.V[1]] - Mesh.Positions[S.V[0]];
			const FVector E2 = Mesh.Positions[S.V[2]] - Mesh.Positions[S.V[0]];
			const FVector2D U1 = Mesh.UVs[0][S.V[1]] - Mesh.UVs[0][S.V[0]];
			const FVector2D U2 = Mesh.UVs[0][S.V[2]] - Mesh.UVs[0][S.V[0]];
			const double Det = U1.X * U2.Y - U1.Y * U2.X;
			if (FMath::Abs(Det) > 1e-9)
			{
				PerU = (E1 * U2.Y - E2 * U1.Y) / (Det * Picture.W);
				PerV = (E2 * U1.X - E1 * U2.X) / (Det * Picture.H);
				bValid = true;
			}
		}

		FVector operator()(const FVector2D& Texels) const { return PerU * Texels.X + PerV * Texels.Y; }
	};

	/** Coarse map of where hair cards are, to keep fuzz off scalp that nobody can see. */
	struct FCardCover
	{
		static constexpr double Cell = 0.4;
		TSet<FIntVector> Cells;

		static FIntVector Key(const FVector& P)
		{
			return FIntVector(FMath::FloorToInt32(P.X / Cell), FMath::FloorToInt32(P.Y / Cell), FMath::FloorToInt32(P.Z / Cell));
		}

		void Add(const FglTFRuntimePrimitive& Hair, const FPicture& Cards, FRandomStream& Rand)
		{
			const FSpots Spots(Hair);
			const int32 Count = FMath::Clamp(FMath::RoundToInt32(Spots.Area() * 20.0), 0, 60000);
			for (int32 I = 0; I < Count; ++I)
			{
				const FSpot S = Spots.Pick(Rand);
				if (Cards.At(S.UV).W > 0.5f)
				{
					Cells.Add(Key(S.P));
				}
			}
		}

		bool Hides(const FVector& P, const FVector& N) const
		{
			int32 Hits = 0;
			for (double Out = 0.2; Out < 2.0; Out += 0.35)
			{
				Hits += Cells.Contains(Key(P + N * Out)) ? 1 : 0;
			}
			return Hits > 0;
		}
	};

	bool IsUsable(const FglTFRuntimePrimitive& P)
	{
		return P.Positions.Num() > 0 && P.Normals.Num() == P.Positions.Num() && P.UVs.Num() > 0 && P.UVs[0].Num() == P.Positions.Num()
			&& P.Indices.Num() >= 3;
	}

	/** Upper, back part of the head: the landmarks every face pack head shares. */
	struct FHead
	{
		FVector Nose = FVector::ZeroVector;
		FVector Forward = FVector::ForwardVector;
		FVector Centre = FVector::ZeroVector;
		FVector Crown = FVector::ZeroVector;

		explicit FHead(const FglTFRuntimePrimitive& Skin)
		{
			double Best = TNumericLimits<double>::Max();
			FBox Box(ForceInit);
			for (int32 I = 0; I < Skin.Positions.Num(); ++I)
			{
				Box += Skin.Positions[I];
				const double D = FVector2D::DistSquared(Skin.UVs[0][I], FVector2D(0.5, 0.435));
				if (D < Best)
				{
					Best = D;
					Nose = Skin.Positions[I];
				}
			}
			Forward = (Nose - Box.GetCenter()) * FVector(1, 1, 0);
			Forward = Forward.GetSafeNormal(UE_SMALL_NUMBER, FVector::YAxisVector);
			Centre = Nose - Forward * 11.5 + FVector(0, 0, 4.0);
			Crown = Centre - Forward * 5.0 + FVector(0, 0, 8.5);
		}

		bool IsScalp(const FVector& P) const
		{
			const double Up = P.Z - Nose.Z;
			const double Back = FVector::DotProduct(Nose - P, Forward);
			return Up > 4.8 || (Back > 15.5 && Up > -2.0);
		}

		/** Hair grows away from the crown, along the surface. */
		FVector Flow(const FVector& P, const FVector& N) const
		{
			const FVector Away = P - Crown;
			return (Away - N * FVector::DotProduct(Away, N)).GetSafeNormal(UE_SMALL_NUMBER, Forward);
		}
	};

	FglTFRuntimePrimitive MakeFuzz(const FglTFRuntimePrimitive& Skin, const FPicture& Face, const FCardCover& Cover, const FHead& Head, FRandomStream& Rand)
	{
		FglTFRuntimePrimitive Out = MakeSection(Skin, FM27HairStrands::FuzzSlotName);
		const FSpots Spots(Skin);
		const float Nose = FMath::Max(FPicture::Luma(Face.At(FVector2D(0.5, 0.435))), 0.01f);
		// Same test as the PaintedHair node of the face material.
		auto PaintedAt = [&Face, Nose](const FVector2D& UV)
		{
			return 1.0f - FMath::SmoothStep(0.30f, 0.62f, FPicture::Luma(Face.At(UV)) / Nose);
		};

		// In a fade the picture is hair and skin mixed, and hairs of that colour look like crumbs. So every hair takes its
		// colour from a spot that is all hair.
		TArray<FVector2D> HairColours;
		for (int32 I = 0; I < 20000 && HairColours.Num() < 64; ++I)
		{
			const FSpot S = Spots.Pick(Rand);
			if (Head.IsScalp(S.P) && PaintedAt(S.UV) > 0.95f)
			{
				HairColours.Add(S.UV);
			}
		}
		if (HairColours.Num() < 16)
		{
			return Out;
		}

		const int32 Tries = FMath::RoundToInt32(Spots.Area() * FuzzPerCm2);
		int32 Made = 0;
		for (int32 I = 0; I < Tries && Made < MaxFuzz; ++I)
		{
			const FSpot S = Spots.Pick(Rand);
			const double Id = Rand.FRand();
			if (!Head.IsScalp(S.P))
			{
				continue;
			}
			const float Painted = PaintedAt(S.UV);
			if (Painted < 0.10f || Rand.FRand() > Painted || Cover.Hides(S.P, S.N))
			{
				continue;
			}
			// Lie the way the painted hair runs. The picture has no root and tip, so the crown decides which end is which.
			FVector Lie = Head.Flow(S.P, S.N);
			FVector2D Texels;
			const FTexelToWorld ToWorld(Skin, S, Face);
			if (ToWorld.bValid && Face.StrandAt(S.UV, Texels))
			{
				const FVector Run = ToWorld(Texels).GetSafeNormal(UE_SMALL_NUMBER, Lie);
				Lie = FVector::DotProduct(Run, Lie) < 0.0 ? -Run : Run;
			}
			const FVector Dir = (S.N * 0.5 + Lie * 0.8 + Rand.GetUnitVector() * 0.3).GetSafeNormal();
			const double Length = 0.42 * FMath::Sqrt(Painted) * Rand.FRandRange(0.5f, 1.25f);
			const FVector Root = S.P - S.N * 0.05;
			const FVector2D& Colour = HairColours[Rand.RandHelper(HairColours.Num())];
			const uint32 L = AddVertex(Out, Skin, S.V[0], Root, Dir, Colour, -1.0, Id);
			const uint32 R = AddVertex(Out, Skin, S.V[0], Root, Dir, Colour, 1.0, Id);
			const uint32 T = AddVertex(Out, Skin, S.V[0], Root + Dir * Length, Dir, Colour, 0.0, Id);
			Out.Indices.Append({ L, R, T });
			++Made;
		}
		return Out;
	}

	FglTFRuntimePrimitive MakeStrays(const FglTFRuntimePrimitive& Skin, const FglTFRuntimePrimitive& Hair, const FPicture& Cards, const FHead& Head, FRandomStream& Rand)
	{
		FglTFRuntimePrimitive Out = MakeSection(Skin, FM27HairStrands::StraySlotName);
		const FSpots Spots(Hair);

		// How far the hair reaches in each direction from the middle of the head. Loose strands start on this outer layer only.
		constexpr int32 Turns = 24;
		constexpr int32 Tilts = 12;
		auto Bin = [&Head](const FVector& P)
		{
			const FVector D = (P - Head.Centre).GetSafeNormal();
			const int32 Turn = FMath::Clamp(FMath::FloorToInt32((FMath::Atan2(D.Y, D.X) / UE_DOUBLE_TWO_PI + 0.5) * Turns), 0, Turns - 1);
			const int32 Tilt = FMath::Clamp(FMath::FloorToInt32((D.Z * 0.5 + 0.5) * Tilts), 0, Tilts - 1);
			return Tilt * Turns + Turn;
		};
		TArray<double> Reach;
		Reach.SetNumZeroed(Turns * Tilts);
		for (const FVector& P : Hair.Positions)
		{
			double& R = Reach[Bin(P)];
			R = FMath::Max(R, FVector::Dist(P, Head.Centre));
		}

		int32 Made = 0;
		for (int32 I = 0; I < NumStrays * 12 && Made < NumStrays; ++I)
		{
			const FSpot S = Spots.Pick(Rand);
			const double Id = Rand.FRand();
			const FVector OutDir = (S.P - Head.Centre).GetSafeNormal();
			if (FVector::Dist(S.P, Head.Centre) < 0.95 * Reach[Bin(S.P)] || Cards.At(S.UV).W < 0.55f)
			{
				continue;
			}
			// Beards and brows are hair cards too. They get no loose strands.
			if (S.P.Z - Head.Nose.Z < 3.0 && FVector::DotProduct(Head.Nose - S.P, Head.Forward) < 9.0)
			{
				continue;
			}

			const FTexelToWorld ToWorld(Hair, S, Cards);
			FVector2D Texels;
			if (!ToWorld.bValid || !Cards.StrandAt(S.UV, Texels))
			{
				continue;
			}

			// Longer where the hair stands further off the head.
			double Height = TNumericLimits<double>::Max();
			uint32 Nearest = 0;
			for (int32 V = 0; V < Skin.Positions.Num(); ++V)
			{
				const double D = FVector::DistSquared(Skin.Positions[V], S.P);
				if (D < Height)
				{
					Height = D;
					Nearest = static_cast<uint32>(V);
				}
			}
			Height = FMath::Sqrt(Height);
			const double Length = FMath::Clamp(0.4 + 0.9 * Height, 0.4, 3.0) * Rand.FRandRange(0.6f, 1.2f);
			const double Step = Length / StraySteps;

			const FVector Flow = Head.Flow(S.P, OutDir);
			if (FVector::DotProduct(ToWorld(Texels), Flow) < 0.0)
			{
				Texels = -Texels;
			}
			// Most strands only leave the surface a little and fall back. One in four stands off.
			const double Lift = Rand.FRand() < 0.25f ? Rand.FRandRange(0.35f, 0.75f) : Rand.FRandRange(0.1f, 0.35f);
			const FVector Sway = Rand.GetUnitVector() * 0.3;

			FVector Point = S.P;
			FVector2D UV = S.UV;
			FVector Along = ToWorld(Texels).GetSafeNormal(UE_SMALL_NUMBER, Flow);
			uint32 PrevL = 0;
			uint32 PrevR = 0;
			for (int32 K = 0; K <= StraySteps; ++K)
			{
				const double Share = static_cast<double>(K) / StraySteps;
				const FVector Dir = (Along + OutDir * Lift * (1.0 - 1.5 * Share) + Sway * Share).GetSafeNormal();
				const double Width = 1.0 - 0.7 * K / StraySteps;
				if (K == StraySteps)
				{
					const uint32 T = AddVertex(Out, Skin, Nearest, Point, Dir, S.UV, 0.0, Id);
					Out.Indices.Append({ PrevL, PrevR, T });
					break;
				}
				const uint32 L = AddVertex(Out, Skin, Nearest, Point, Dir, S.UV, -Width, Id);
				const uint32 R = AddVertex(Out, Skin, Nearest, Point, Dir, S.UV, Width, Id);
				if (K > 0)
				{
					Out.Indices.Append({ PrevL, PrevR, L, L, PrevR, R });
				}
				PrevL = L;
				PrevR = R;
				Point += Dir * Step;

				// Follow the painted strand, so curls stay curls. Past its end the strand goes straight on.
				const double TexelCm = ToWorld(Texels).Size();
				if (TexelCm > 1e-5)
				{
					UV += FVector2D(Texels.X / Cards.W, Texels.Y / Cards.H) * (Step / TexelCm);
					FVector2D Next;
					if (Cards.At(UV).W > 0.35f && Cards.StrandAt(UV, Next))
					{
						Texels = FVector2D::DotProduct(Next, Texels) < 0.0 ? -Next : Next;
						Along = ToWorld(Texels).GetSafeNormal(UE_SMALL_NUMBER, Along);
					}
				}
			}
			++Made;
		}
		return Out;
	}
}

void FM27HairStrands::AddTo(FglTFRuntimeMeshLOD& LOD, FglTFRuntimeParser& Parser, int32 Seed)
{
	const double T0 = FPlatformTime::Seconds();
	if (LOD.Primitives.Num() == 0 || !IsUsable(LOD.Primitives[0]))
	{
		return;
	}
	const int32 HairIndex = LOD.Primitives.IndexOfByPredicate([](const FglTFRuntimePrimitive& P) { return P.MaterialName.EndsWith(TEXT("Hair")); });
	FRandomStream Rand(Seed);
	const FHead Head(LOD.Primitives[0]);
	TArray<FglTFRuntimePrimitive> Added;

	FPicture Face;
	FPicture Cards;
	FCardCover Cover;
	const bool bCards = HairIndex != INDEX_NONE && IsUsable(LOD.Primitives[HairIndex]) && Cards.Load(Parser, 1, 2);
	if (bCards)
	{
		Cover.Add(LOD.Primitives[HairIndex], Cards, Rand);
	}
	if (Face.Load(Parser, 0, 4))
	{
		Added.Add(MakeFuzz(LOD.Primitives[0], Face, Cover, Head, Rand));
	}
	if (bCards)
	{
		Added.Add(MakeStrays(LOD.Primitives[0], LOD.Primitives[HairIndex], Cards, Head, Rand));
	}
	FString Counts;
	for (FglTFRuntimePrimitive& Section : Added)
	{
		Counts += FString::Printf(TEXT(" %s %d triangles"), *Section.MaterialName, Section.Indices.Num() / 3);
		if (Section.Indices.Num() > 0)
		{
			LOD.Primitives.Add(MoveTemp(Section));
		}
	}
	UE_LOG(LogFM27LiveBridge, Display, TEXT("[RealFace] %d hair strands:%s, %.0f ms"), Seed, *Counts, (FPlatformTime::Seconds() - T0) * 1000.0);
}

void FM27HairStrands::DisableShadows(USkeletalMesh* Mesh)
{
	FSkeletalMeshRenderData* Data = Mesh ? Mesh->GetResourceForRendering() : nullptr;
	if (!Data)
	{
		return;
	}
	const TArray<FSkeletalMaterial>& Materials = Mesh->GetMaterials();
	for (FSkeletalMeshLODRenderData& LOD : Data->LODRenderData)
	{
		for (FSkelMeshRenderSection& Section : LOD.RenderSections)
		{
			const FString Slot = Materials.IsValidIndex(Section.MaterialIndex) ? Materials[Section.MaterialIndex].MaterialSlotName.ToString() : FString();
			if (Slot.EndsWith(FuzzSlotName) || Slot.EndsWith(StraySlotName))
			{
				Section.bCastShadow = false;
			}
		}
	}
}
