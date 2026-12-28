#include "FM27LiveBridgeActor.h"

#include "Components/StaticMeshComponent.h"
#include "Engine/StaticMesh.h"
#include "Engine/StaticMeshActor.h"
#include "Engine/Texture2D.h"
#include "Engine/World.h"
#include "Materials/MaterialInstanceDynamic.h"
#include "MeshDescription.h"
#include "Misc/App.h"
#include "RHITypes.h"
#include "StaticMeshAttributes.h"
#include "TextureResource.h"

#include "FM27ClothFlag.h"
#include "FM27LiveBridgeModule.h"

// ============================================================================
// Corner flags of real cloth on a springy pole. The ball and players bend them, a hard hit takes them out of the ground. FM27 sends nothing
// about its own flags, so ours follow the ball and the bodies as we draw them (FM27CornerFlagSim.cpp), in match time.
// ============================================================================

using FM27CornerFlag::FFlag;
using FM27CornerFlag::FPoint;

static TAutoConsoleVariable<int32> CVarFM27FlagPhysics(
	TEXT("r.FM27.FlagPhysics"), 1,
	TEXT("1 = corner flags of cloth that can be bent and knocked out, 0 = the stiff ones of the map."));

static const FVector FlagCorners[4] = {	// SW, NW, SE, NE
	FVector(-5250.0, -3400.0, 0.0), FVector(-5250.0, 3400.0, 0.0), FVector(5250.0, -3400.0, 0.0), FVector(5250.0, 3400.0, 0.0) };
static constexpr double FlagRadiusCm = 110.0;	// around the middle of the pole, with the cloth and one picture of camera movement
static constexpr double FlagClosePixels = 200.0;	// smaller flags get coarser cloth
static constexpr int32 FlagShapeRows = 3;	// the shape now, that of the picture before, the direction it faces

static FPoint ToFlag(int32 Flag, const FVector& P)
{
	return { static_cast<float>(P.X - FlagCorners[Flag].X), static_cast<float>(P.Y - FlagCorners[Flag].Y), static_cast<float>(P.Z) };
}

struct AFM27LiveBridgeActor::FFM27CornerFlags
{
	FFlag Flag[4] = { FFlag(0.0f), FFlag(1.7f), FFlag(3.1f), FFlag(4.6f) };
	TArray<float> Drawn[4];			// the shape in the last picture, for the motion of the cloth
	double LastMatchTime = -1.0;
	double LastSeen[4] = { 0.0, 0.0, 0.0, 0.0 };
	bool bDrawnLast[4] = { false, false, false, false };	// in the last picture
	float BallWaitsSec[4] = { 0.0f, 0.0f, 0.0f, 0.0f };
	TArray<FM27GoalNet::FLimb> Limbs;
	bool bShown = false;
	bool bReset = true;
};

void AFM27LiveBridgeActor::FFM27CornerFlagsDelete::operator()(FFM27CornerFlags* Flags) const
{
	delete Flags;
}

/** The flag upright with its cloth flat. UV0 runs over the cloth. On the pole it is -1 and how far up the sleeve of the cloth the point is,
 *  below 0 on the bare pole. UV1 is the pixel of the point in the shape. */
UStaticMesh* FM27ClothFlag::BuildMesh(UObject* Outer, const FFlag::FSize& Size, const FVector& Around)
{
	using namespace FM27CornerFlag;
	FMeshDescription Desc;
	FStaticMeshAttributes Attr(Desc);
	Attr.Register();
	const FPolygonGroupID Group = Desc.CreatePolygonGroup();
	TVertexAttributesRef<FVector3f> Positions = Attr.GetVertexPositions();
	TVertexInstanceAttributesRef<FVector3f> Normals = Attr.GetVertexInstanceNormals();
	TVertexInstanceAttributesRef<FVector3f> Tangents = Attr.GetVertexInstanceTangents();
	TVertexInstanceAttributesRef<float> BinormalSigns = Attr.GetVertexInstanceBinormalSigns();
	TVertexInstanceAttributesRef<FVector2f> UVs = Attr.GetVertexInstanceUVs();
	UVs.SetNumChannels(2);
	TArray<FVertexInstanceID> Points;
	const float SleeveFromCm = Size.Pole - SleeveCm - Size.ClothHigh;
	for (int32 i = 0; i < NumPoints; ++i)
	{
		const FPoint P = FFlag::RestOfMesh(i);
		const FVertexID Vert = Desc.CreateVertex();
		Positions[Vert] = FVector3f(P.X, P.Y, P.Z);
		const FVertexInstanceID V = Desc.CreateVertexInstance(Vert);
		Points.Add(V);
		Normals[V] = FVector3f::YAxisVector;
		Tangents[V] = FVector3f::XAxisVector;
		BinormalSigns[V] = 1.0f;
		const int32 Cloth = i - NumPolePoints;
		UVs.Set(V, 0, Cloth < 0 ? FVector2f(-1.0f, (Size.Pole * (i / PoleSides) / (PoleRings - 1) - SleeveFromCm) / Size.ClothHigh)
			: FVector2f(static_cast<float>(Cloth % ClothCols) / (ClothCols - 1), static_cast<float>(Cloth / ClothCols) / (ClothRows - 1)));
		UVs.Set(V, 1, FVector2f(i + 0.5f, 0.5f));
	}
	const auto AddSquare = [&](int32 A, int32 B, int32 C, int32 D)
	{
		Desc.CreateTriangle(Group, { Points[A], Points[B], Points[D] });
		Desc.CreateTriangle(Group, { Points[B], Points[C], Points[D] });
	};
	for (int32 Ring = 0; Ring + 1 < PoleRings; ++Ring)
	{
		for (int32 k = 0; k < PoleSides; ++k)
		{
			const int32 Next = (k + 1) % PoleSides;
			AddSquare(Ring * PoleSides + k, Ring * PoleSides + Next, (Ring + 1) * PoleSides + Next, (Ring + 1) * PoleSides + k);
		}
	}
	for (int32 k = 1; k + 1 < PoleSides; ++k)
	{
		const int32 Top = (PoleRings - 1) * PoleSides;
		Desc.CreateTriangle(Group, { Points[Top], Points[Top + k], Points[Top + k + 1] });
	}
	for (int32 r = 0; r + 1 < ClothRows; ++r)
	{
		for (int32 c = 0; c + 1 < ClothCols; ++c)
		{
			const int32 At = NumPolePoints + r * ClothCols + c;
			AddSquare(At, At + 1, At + ClothCols + 1, At + ClothCols);
		}
	}
	UStaticMesh* Mesh = NewObject<UStaticMesh>(Outer, NAME_None, RF_Transient);
	Mesh->GetStaticMaterials().Add(FStaticMaterial());
	UStaticMesh::FBuildMeshDescriptionsParams Params;
	Params.bMarkPackageDirty = false;
	Params.bCommitMeshDescription = false;
	Params.bFastBuild = true;
	Params.PerLODOverrides.AddDefaulted_GetRef().bUseFullPrecisionUVs = true;
	if (!Mesh->BuildFromMeshDescriptions({ &Desc }, Params))
	{
		return nullptr;
	}
	// The material moves the points
	Mesh->SetPositiveBoundsExtension(Around);
	Mesh->SetNegativeBoundsExtension(Around);
	Mesh->CalculateExtendedBounds();
	return Mesh;
}

UTexture2D* FM27ClothFlag::MakeShape(const FString& Name, UMaterialInstanceDynamic* Mid)
{
	UTexture2D* Shape = UTexture2D::CreateTransient(FM27CornerFlag::NumPoints, FlagShapeRows, PF_A32B32G32R32F, *Name);
	Shape->SRGB = false;
	Shape->Filter = TF_Nearest;
	Shape->NeverStream = true;
	Shape->UpdateResource();
	Mid->SetTextureParameterValue(TEXT("FlagShape"), Shape);
	return Shape;
}

/** Makes the cloth flags, hidden until UpdateCornerFlags shows them. Without their material the flags of the map stay. */
void AFM27LiveBridgeActor::InitializeCornerFlags()
{
	const UWorld* World = GetWorld();
	if (CornerFlags || !World || !World->IsGameWorld() || !IsValid(GoalsRoot))
	{
		return;
	}
	UMaterialInterface* Base = LoadObject<UMaterialInterface>(nullptr, TEXT("/FM27LiveBridge/M_CornerFlag.M_CornerFlag"));
	UStaticMesh* Mesh = Base ? FM27ClothFlag::BuildMesh(this, FFlag::FSize(), FVector(620.0, 620.0, 150.0)) : nullptr;	// a pole that is out can lie a few metres away, to any side
	if (!Mesh)
	{
		UE_LOG(LogFM27LiveBridge, Warning, TEXT("[Flag] M_CornerFlag is missing (build_corner_flag.py makes it), keeping the stiff corner flags"));
		return;
	}
	for (int32 f = 0; f < 4; ++f)
	{
		UMaterialInstanceDynamic* Mid = UMaterialInstanceDynamic::Create(Base, this);
		UTexture2D* Shape = FM27ClothFlag::MakeShape(FString::Printf(TEXT("T_FM27_FlagShape%d"), f), Mid);
		UStaticMeshComponent* Part = NewObject<UStaticMeshComponent>(GoalsRoot, NAME_None, RF_Transient);
		Part->SetMobility(EComponentMobility::Movable);
		Part->SetStaticMesh(Mesh);
		Part->bIgnoreInstanceForTextureStreaming = true;	// made at run time, the texture streaming of a packaged program has no numbers for it
		Part->SetMaterial(0, Mid);
		Part->SetCollisionEnabled(ECollisionEnabled::NoCollision);
		Part->SetHiddenInGame(true);
		Part->bVisibleInRayTracing = false;	// rays would hit the flat, upright flag of the mesh
		Part->SetupAttachment(GoalsRoot->GetRootComponent());
		Part->RegisterComponent();
		Part->SetWorldLocationAndRotation(FlagCorners[f], FRotator::ZeroRotator);
		CornerFlagShapeTex.Add(Shape);
		CornerFlagComps.Add(Part);
	}
	CornerFlags = TUniquePtr<FFM27CornerFlags, FFM27CornerFlagsDelete>(new FFM27CornerFlags());
}

void AFM27LiveBridgeActor::DestroyCornerFlags()
{
	for (UStaticMeshComponent* Part : CornerFlagComps)
	{
		if (IsValid(Part))
		{
			Part->DestroyComponent();
		}
	}
	CornerFlagComps.Empty();
	CornerFlagShapeTex.Empty();
	StiffFlagParts.Empty();
	CornerFlags.Reset();
}

bool AFM27LiveBridgeActor::AreCornerFlagsMoving() const
{
	return CornerFlags && CornerFlags->bShown;
}

/** All flags back in their sockets, for a cut in the match, a replay or a new match */
void AFM27LiveBridgeActor::ResetCornerFlags()
{
	if (CornerFlags)
	{
		CornerFlags->bReset = true;
	}
	ResetOfficialsFlags();
}

void AFM27LiveBridgeActor::HitCornerFlag(const FVector& WorldPosCm, const FVector& VelCm)
{
	if (AreCornerFlagsMoving())
	{
		const int32 Flag = (WorldPosCm.X > 0.0 ? 2 : 0) + (WorldPosCm.Y > 0.0 ? 1 : 0);
		CornerFlags->Flag[Flag].Hit({ static_cast<float>(VelCm.X), static_cast<float>(VelCm.Y), 0.0f }, static_cast<float>(WorldPosCm.Z));
	}
}

void AFM27LiveBridgeActor::UploadCornerFlagShape(int32 Flag, bool bCut)
{
	FM27ClothFlag::UploadShape(CornerFlagShapeTex[Flag], CornerFlags->Flag[Flag], CornerFlags->Drawn[Flag], FPoint(), bCut);
}

void FM27ClothFlag::UploadShape(UTexture2D* Tex, const FFlag& Flag, TArray<float>& Drawn, const FPoint& Origin, bool bCut)
{
	if (!IsValid(Tex) || !Tex->GetResource() || !FApp::CanEverRender())
	{
		return;
	}
	constexpr int32 Width = FM27CornerFlag::NumPoints;
	constexpr int32 RowFloats = 4 * Width;
	float* Pixels = new float[FlagShapeRows * RowFloats];
	Flag.WriteShape(Pixels, Pixels + 2 * RowFloats, Origin);
	const bool bMoves = !bCut && Drawn.Num() == RowFloats;
	FMemory::Memcpy(Pixels + RowFloats, bMoves ? Drawn.GetData() : Pixels, RowFloats * sizeof(float));
	Drawn.SetNumUninitialized(RowFloats);
	FMemory::Memcpy(Drawn.GetData(), Pixels, RowFloats * sizeof(float));
	Tex->UpdateTextureRegions(0, 1, new FUpdateTextureRegion2D(0, 0, 0, 0, Width, FlagShapeRows), RowFloats * sizeof(float), 4 * sizeof(float),
		reinterpret_cast<uint8*>(Pixels),
		[](uint8* SrcData, const FUpdateTextureRegion2D* Region)
		{
			delete[] reinterpret_cast<float*>(SrcData);
			delete Region;
		});
}

/** cm/s */
FVector AFM27LiveBridgeActor::GetClothWind() const
{
	const float WindRad = FMath::DegreesToRadians(WindDirectionDeg);
	const float WindCm = 1000.0f * (ManualWindStrengthOverride >= 0.0f ? ManualWindStrengthOverride : FMath::Clamp(CachedWindStrength, 0.15f, 1.0f));
	return FVector(WindCm * FMath::Cos(WindRad), WindCm * FMath::Sin(WindRad), 0.0);
}

/** Once per picture, after the ball and the players are in their place */
void AFM27LiveBridgeActor::UpdateCornerFlags()
{
	if (!CornerFlags)
	{
		return;
	}
	FFM27CornerFlags& F = *CornerFlags;
	const bool bWanted = CVarFM27FlagPhysics.GetValueOnGameThread() != 0;
	if (bWanted != F.bShown)
	{
		F.bShown = bWanted;
		F.bReset = true;
		// With the hidden-in-game mark, because a change of stadium sets the visibility of the whole goal and its flags
		for (UStaticMeshComponent* Part : CornerFlagComps)
		{
			Part->SetHiddenInGame(!bWanted);
		}
		for (UStaticMeshComponent* Part : StiffFlagParts)
		{
			if (IsValid(Part))
			{
				Part->SetHiddenInGame(bWanted);
			}
		}
	}
	if (!bWanted)
	{
		return;
	}
	const double MatchTime = GetDrawnMatchTime();
	const double Dt = MatchTime - F.LastMatchTime;
	const bool bReset = F.bReset || Dt < -0.02 || Dt > 0.6;
	F.bReset = false;
	F.LastMatchTime = bReset || Dt > 0.0 ? MatchTime : F.LastMatchTime;
	const float Step = static_cast<float>(FMath::Clamp(bReset ? 0.0 : Dt, 0.0, 0.25));

	const bool bBall = IsValid(BallActor) && !BallActor->IsHidden() && Reader.IsConnected();
	const FVector BallPos = bBall ? BallActor->GetActorLocation() : FVector::ZeroVector;
	const FVector Air = GetClothWind();
	const FPoint Wind = { static_cast<float>(Air.X), static_cast<float>(Air.Y), 0.0f };
	const double NowSec = FPlatformTime::Seconds();
	for (int32 f = 0; f < 4; ++f)
	{
		FFlag& Flag = F.Flag[f];
		// Not WasRecentlyRendered: that is also true for flags outside the picture that only cast a shadow
		const FPoint Middle = Flag.OnPole(0.5f * FM27CornerFlag::PoleCm);
		double Pixels = 0.0;
		const bool bSeen = IsInPicture(FlagCorners[f] + FVector(Middle.X, Middle.Y, Middle.Z), FlagRadiusCm, Pixels);
		F.LastSeen[f] = bSeen ? NowSec : F.LastSeen[f];
		const FPoint Ball = ToFlag(f, BallPos);

		// A flag that lies on the grass is put back while nobody looks, at the latest for the next corner from there
		const bool bBallWaits = bBall && FMath::Square(Ball.X) + FMath::Square(Ball.Y) < FMath::Square(130.0f) && BallVelCmPerSec.Size() < 10.0;
		F.BallWaitsSec[f] = bBallWaits ? F.BallWaitsSec[f] + Step : 0.0f;
		const bool bPutBack = Flag.IsOut() && (NowSec - F.LastSeen[f] > 1.0 || F.BallWaitsSec[f] > 1.5f);
		if (bReset || bPutBack)
		{
			Flag.StandUp(Wind);
			UploadCornerFlagShape(f, true);
			F.bDrawnLast[f] = true;
			continue;
		}
		CollectLimbs(FlagCorners[f], FVector2D(230.0, 230.0), [f](const FVector& P) { return ToFlag(f, P); }, F.Limbs);
		const bool bWasOut = Flag.IsOut();
		Flag.Step(Step, !bSeen ? FFlag::ELook::Unseen : Pixels < FlagClosePixels ? FFlag::ELook::Small : FFlag::ELook::Close, Wind, bBall ? &Ball : nullptr, F.Limbs.GetData(), F.Limbs.Num());
		if (Flag.IsOut() && !bWasOut)
		{
			UE_LOG(LogFM27LiveBridge, Log, TEXT("[Flag] %d knocked out at %.2f by %s"), f, MatchTime, F.Limbs.Num() > 0 ? TEXT("the ball or a player") : TEXT("the ball"));
		}
		if (bSeen)
		{
			UploadCornerFlagShape(f, !F.bDrawnLast[f]);
		}
		F.bDrawnLast[f] = bSeen;
	}
}
