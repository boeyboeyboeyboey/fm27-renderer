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

#include "FM27GoalNetSim.h"
#include "FM27LiveBridgeActorInternal.h"
#include "FM27LiveBridgeModule.h"
#include "FM27PoseableMeshComponent.h"
#include "FM27Replay.h"

// ============================================================================
// Goal nets that move. FM27 sends the ball but nothing about its nets, so ours follow the ball as we draw it (FM27GoalNetSim.cpp), in match
// time. They hang between the goal of the map and two free poles behind it and replace the netting and the rear bars of the map.
// ============================================================================

using FM27GoalNet::FPoint;

static TAutoConsoleVariable<int32> CVarFM27NetPhysics(
	TEXT("r.FM27.NetPhysics"), 1,
	TEXT("1 = goal nets that hang loose and give way to the ball and to players, 0 = the stiff net of the map."));

static constexpr double GoalLineCm = 5250.0;
static constexpr double PoleAcrossCm = 424.0;	// FM27's own goal is 8.49 m wide with its poles
static constexpr double PoleHighCm = 286.0;
static constexpr double PoleWidthCm = 7.0;
static constexpr double PoleBehindCm = 300.0;
static constexpr double PoleBehindBuiltInCm = 246.0;	// the boards of the built-in ground start at 2.6 m

// Seen from the goal: X out of the pitch. Goal 0 is at -X, turned by half a circle.
static FPoint ToGoal(int32 Goal, const FVector& P)
{
	const double Side = Goal == 0 ? -1.0 : 1.0;
	return { static_cast<float>(Side * P.X - GoalLineCm), static_cast<float>(Side * P.Y), static_cast<float>(P.Z) };
}

static FVector FromGoal(int32 Goal, const FPoint& P)
{
	const double Side = Goal == 0 ? -1.0 : 1.0;
	return FVector(Side * (P.X + GoalLineCm), Side * P.Y, P.Z);
}

struct AFM27LiveBridgeActor::FFM27GoalNets
{
	FM27GoalNet::FNet Net[2];
	double LastMatchTime = -1.0;
	double PoleBehind = 0.0;
	TArray<FM27GoalNet::FLimb> Limbs;
	float Sway[2] = { 1.0f, 1.0f };
	TArray<float> Drawn[2];		// the shape in the last picture, for the motion of the cords
	bool bDrawnMoves[2] = { false, false };
	bool bShown = false;
	bool bReset = true;

	// The last two places of the ball, to find out whether it came back from a post or the bar, and the hit the picture has yet to reach
	FVector BallAt[2] = { FVector::ZeroVector, FVector::ZeroVector };
	double BallTime[2] = { 0.0, 0.0 };
	int32 NumBallAt = 0;
	FVector HitPos = FVector::ZeroVector;
	FVector HitVel = FVector::ZeroVector;
	double HitTime = -10.0;
	int32 HitContactId = 0;	// 1 = bar, 2 = post, 0 = none waiting
};

void AFM27LiveBridgeActor::FFM27GoalNetsDelete::operator()(FFM27GoalNets* Nets) const
{
	delete Nets;
}

UStaticMesh* AFM27LiveBridgeActor::BuildGoalNetMesh()
{
	using namespace FM27GoalNet;
	FMeshDescription Desc;
	FStaticMeshAttributes Attr(Desc);
	Attr.Register();
	const FPolygonGroupID Group = Desc.CreatePolygonGroup();
	TVertexAttributesRef<FVector3f> Positions = Attr.GetVertexPositions();
	TVertexInstanceAttributesRef<FVector3f> Normals = Attr.GetVertexInstanceNormals();
	TVertexInstanceAttributesRef<FVector3f> Tangents = Attr.GetVertexInstanceTangents();
	TVertexInstanceAttributesRef<float> BinormalSigns = Attr.GetVertexInstanceBinormalSigns();
	TVertexInstanceAttributesRef<FVector2f> UVs = Attr.GetVertexInstanceUVs();
	UVs.SetNumChannels(3);

	TArray<FVertexInstanceID> Knots;
	Knots.Init(INDEX_NONE, PictureWidth * PictureHeight);
	for (int32 y = 0; y < PictureHeight; ++y)
	{
		for (int32 x = 0; x < PictureWidth; ++x)
		{
			FPoint P;
			if (!FNet::RestOfMesh(x, y, P))
			{
				continue;
			}
			const FVertexID Vert = Desc.CreateVertex();
			Positions[Vert] = FVector3f(P.X, P.Y, P.Z);
			const FVertexInstanceID V = Desc.CreateVertexInstance(Vert);
			Knots[y * PictureWidth + x] = V;
			Normals[V] = FVector3f::ZAxisVector;
			Tangents[V] = FVector3f::XAxisVector;
			BinormalSigns[V] = 1.0f;
			const bool bSheet = y < SheetRows;
			const int32 Col = bSheet ? x : x % SideCols;
			const int32 Row = bSheet ? y : y - SheetRows;
			const int32 FromRope = bSheet ? FMath::Min(FMath::Abs(Row - CellsDeep), Row < CellsDeep ? FMath::Min(Col, CellsAcross - Col) : 1) : Row;
			UVs.Set(V, 0, FVector2f(Col, Row));
			UVs.Set(V, 1, FVector2f(x + 0.5f, y + 0.5f));
			UVs.Set(V, 2, FVector2f(FMath::Min(FromRope, 1), 0.0f));
		}
	}
	const auto AddSquares = [&](int32 X0, int32 Y0, int32 Cols, int32 Rows)
	{
		for (int32 y = Y0; y + 1 < Y0 + Rows; ++y)
		{
			for (int32 x = X0; x + 1 < X0 + Cols; ++x)
			{
				const FVertexInstanceID* K = &Knots[y * PictureWidth + x];
				Desc.CreateTriangle(Group, { K[0], K[1], K[PictureWidth] });
				Desc.CreateTriangle(Group, { K[1], K[PictureWidth + 1], K[PictureWidth] });
			}
		}
	};
	AddSquares(0, 0, SheetCols, SheetRows);
	AddSquares(0, SheetRows, SideCols, SideRows);
	AddSquares(SideCols, SheetRows, SideCols, SideRows);

	UStaticMesh* Mesh = NewObject<UStaticMesh>(this, NAME_None, RF_Transient);
	Mesh->GetStaticMaterials().Add(FStaticMaterial());
	UStaticMesh::FBuildMeshDescriptionsParams Params;
	Params.bMarkPackageDirty = false;
	Params.bCommitMeshDescription = false;
	Params.bFastBuild = true;
	Params.PerLODOverrides.AddDefaulted_GetRef().bUseFullPrecisionUVs = true;
	return Mesh->BuildFromMeshDescriptions({ &Desc }, Params) ? Mesh : nullptr;
}

/** Makes the moving nets, hidden until UpdateGoalNets shows them. Without their materials the net of the map stays. */
void AFM27LiveBridgeActor::InitializeGoalNets()
{
	const UWorld* World = GetWorld();
	if (GoalNets)
	{
		GoalNetMids.Append(MovingNetMids);
		return;
	}
	if (!World || !World->IsGameWorld() || !IsValid(GoalsRoot))
	{
		return;
	}
	UMaterialInterface* NetBase = LoadObject<UMaterialInterface>(nullptr, TEXT("/FM27LiveBridge/M_GoalNet.M_GoalNet"));
	UMaterialInterface* RigBase = LoadObject<UMaterialInterface>(nullptr, TEXT("/FM27LiveBridge/M_GoalRig.M_GoalRig"));
	UStaticMesh* Pole = LoadObject<UStaticMesh>(nullptr, TEXT("/Engine/BasicShapes/Cylinder.Cylinder"));
	UStaticMesh* Mesh = NetBase && RigBase && Pole ? BuildGoalNetMesh() : nullptr;
	if (!Mesh)
	{
		UE_LOG(LogFM27LiveBridge, Warning, TEXT("[Net] M_GoalNet or M_GoalRig is missing (build_goal_net.py makes them), keeping the stiff net"));
		return;
	}
	const auto AddPart = [this](UStaticMesh* PartMesh, UMaterialInterface* Material, bool bShadow)
	{
		UStaticMeshComponent* Part = NewObject<UStaticMeshComponent>(GoalsRoot, NAME_None, RF_Transient);
		Part->SetMobility(EComponentMobility::Movable);
		Part->SetStaticMesh(PartMesh);
		Part->bIgnoreInstanceForTextureStreaming = true;	// made at run time, the texture streaming of a packaged program has no numbers for it
		Part->SetMaterial(0, Material);
		Part->SetCollisionEnabled(ECollisionEnabled::NoCollision);
		Part->SetCastShadow(bShadow);
		Part->SetHiddenInGame(true);
		Part->SetupAttachment(GoalsRoot->GetRootComponent());
		Part->RegisterComponent();
		return Part;
	};
	UMaterialInstanceDynamic* CordMid = UMaterialInstanceDynamic::Create(RigBase, this);
	CordMid->SetVectorParameterValue(TEXT("RigColor"), FLinearColor(0.70f, 0.70f, 0.68f));
	for (int32 g = 0; g < 2; ++g)
	{
		UTexture2D* Shape = UTexture2D::CreateTransient(FM27GoalNet::PictureWidth, 2 * FM27GoalNet::PictureHeight, PF_A32B32G32R32F, *FString::Printf(TEXT("T_FM27_NetShape%d"), g));
		Shape->SRGB = false;
		Shape->Filter = TF_Nearest;
		Shape->NeverStream = true;
		Shape->UpdateResource();
		UMaterialInstanceDynamic* Mid = UMaterialInstanceDynamic::Create(NetBase, this);
		Mid->SetTextureParameterValue(TEXT("NetShape"), Shape);
		GoalNetShapeTex.Add(Shape);
		GoalNetMids.Add(Mid);
		MovingNetMids.Add(Mid);
		UStaticMeshComponent* Net = AddPart(Mesh, Mid, false);
		Net->SetWorldLocationAndRotation(FVector(g == 0 ? -GoalLineCm : GoalLineCm, 0.0, 0.0), FRotator(0.0, g == 0 ? 180.0 : 0.0, 0.0));
		Net->SetTranslucentSortPriority(5);
		Net->SetBoundsScale(1.6f);	// the material moves the knots, the engine only knows the box
		MovingNetParts.Add(Net);
		for (int32 k = 0; k < 2; ++k)
		{
			GoalPoleComps.Add(AddPart(Pole, RigBase, true));
			GoalCordComps.Add(AddPart(Pole, CordMid, false));
		}
	}
	MovingNetParts.Append(GoalPoleComps);
	MovingNetParts.Append(GoalCordComps);
	const double Start = FPlatformTime::Seconds();
	GoalNets = TUniquePtr<FFM27GoalNets, FFM27GoalNetsDelete>(new FFM27GoalNets());
	GoalNets->Net[0].Hang();
	GoalNets->Net[1] = GoalNets->Net[0];
	UE_LOG(LogFM27LiveBridge, Log, TEXT("[Net] Moving goal nets ready, hung in %.0f ms"), (FPlatformTime::Seconds() - Start) * 1000.0);
}

void AFM27LiveBridgeActor::DestroyGoalNets()
{
	for (UStaticMeshComponent* Part : MovingNetParts)
	{
		if (IsValid(Part))
		{
			Part->DestroyComponent();
		}
	}
	MovingNetParts.Empty();
	GoalPoleComps.Empty();
	GoalCordComps.Empty();
	MovingNetMids.Empty();
	GoalNetShapeTex.Empty();
	StiffNetParts.Empty();
	GoalNets.Reset();
}

/** Both nets hanging still, for a cut in the match, a replay or a new match */
void AFM27LiveBridgeActor::ResetGoalNets()
{
	if (GoalNets)
	{
		GoalNets->bReset = true;
		GoalNets->NumBallAt = 0;
		GoalNets->HitContactId = 0;
		GoalNets->HitTime = -10.0;
	}
}

bool AFM27LiveBridgeActor::AreGoalNetsMoving() const
{
	return GoalNets && GoalNets->bShown;
}

void AFM27LiveBridgeActor::ShakeGoalNet(const FVector& WorldPosCm, const FVector& BallVelCm)
{
	if (AreGoalNetsMoving())
	{
		const int32 Goal = WorldPosCm.X < 0.0 ? 0 : 1;
		const double Side = Goal == 0 ? -1.0 : 1.0;
		GoalNets->Net[Goal].Shake(ToGoal(Goal, WorldPosCm),
			{ static_cast<float>(Side * BallVelCm.X), static_cast<float>(Side * BallVelCm.Y), static_cast<float>(BallVelCm.Z) });
	}
}

/** FM27 sends the ball about 20 times a second, so it is hardly ever seen at the post. Where it would have flown on past a post or the bar
	but went elsewhere, it hit it. */
void AFM27LiveBridgeActor::FindGoalFrameHit(const FVector& BallPosCm, double MatchTime)
{
	if (!AreGoalNetsMoving())
	{
		return;
	}
	FFM27GoalNets& G = *GoalNets;
	const FVector A = G.BallAt[0];
	const FVector B = G.BallAt[1];
	const double Before = G.BallTime[1] - G.BallTime[0];
	const double After = MatchTime - G.BallTime[1];
	const bool bTwoPlaces = G.NumBallAt >= 2;
	G.BallAt[0] = B;
	G.BallTime[0] = G.BallTime[1];
	G.BallAt[1] = BallPosCm;
	G.BallTime[1] = MatchTime;
	G.NumBallAt = FMath::Min(G.NumBallAt + 1, 2);
	if (!bTwoPlaces || MatchTime - G.HitTime < 0.3)
	{
		return;
	}
	const int32 Goal = B.X < 0.0 ? 0 : 1;
	FPoint Where;
	float When = 0.0f;
	bool bBar = false;
	if (FM27GoalNet::FindFrameHit(ToGoal(Goal, A), ToGoal(Goal, B), ToGoal(Goal, BallPosCm), static_cast<float>(Before), static_cast<float>(After), Where, When, bBar))
	{
		G.HitPos = FromGoal(Goal, Where);
		G.HitVel = (B - A) / Before;
		G.HitTime = G.BallTime[0] + When;
		G.HitContactId = bBar ? 1 : 2;
	}
}

/** With the hidden-in-game mark of each part, because a change of stadium sets the visibility of the whole goal */
void AFM27LiveBridgeActor::ShowGoalNets(bool bMoving)
{
	GoalNets->bShown = bMoving;
	GoalNets->bReset = true;
	for (UStaticMeshComponent* Part : MovingNetParts)
	{
		Part->SetHiddenInGame(!bMoving);
	}
	for (UStaticMeshComponent* Part : StiffNetParts)
	{
		if (IsValid(Part))
		{
			Part->SetHiddenInGame(bMoving);
		}
	}
}

/** Puts a cord or pole between two points */
static void PlaceRod(UStaticMeshComponent* Rod, const FVector& A, const FVector& B, double WidthCm)
{
	const FVector Along = B - A;
	Rod->SetWorldTransform(FTransform(FRotationMatrix::MakeFromZ(Along).ToQuat(), (A + B) * 0.5, FVector(WidthCm / 100.0, WidthCm / 100.0, Along.Size() / 100.0)));
}

void AFM27LiveBridgeActor::PlaceGoalCords(int32 Goal, const FPoint& Left, const FPoint& Right)
{
	const double Side = Goal == 0 ? -1.0 : 1.0;
	for (int32 k = 0; k < 2; ++k)
	{
		const FPoint& C = k == 0 ? Left : Right;
		const FVector Top(Side * (GoalLineCm + GoalNets->PoleBehind), Side * (k == 0 ? -PoleAcrossCm : PoleAcrossCm), PoleHighCm - 4.0);
		PlaceRod(GoalCordComps[Goal * 2 + k], Top, FVector(Side * (GoalLineCm + C.X), Side * C.Y, C.Z), 1.1);
	}
}

/** The shape now in the upper half of the texture, that of the last picture in the lower half. bCut: the net was put there, it did not
	move there. Shape: another one than the net has now, for the replay. */
void AFM27LiveBridgeActor::UploadGoalNetShape(int32 Goal, bool bCut, const float* Shape)
{
	UTexture2D* Tex = GoalNetShapeTex[Goal];
	if (!IsValid(Tex) || !Tex->GetResource() || !FApp::CanEverRender())
	{
		return;
	}
	using namespace FM27GoalNet;
	constexpr int32 NumFloats = 4 * PictureWidth * PictureHeight;
	TArray<float>& Drawn = GoalNets->Drawn[Goal];
	float* Pixels = new float[2 * NumFloats];
	if (Shape)
	{
		FMemory::Memcpy(Pixels, Shape, NumFloats * sizeof(float));
	}
	else
	{
		GoalNets->Net[Goal].WriteOffsets(Pixels);
	}
	const bool bMoves = !bCut && Drawn.Num() == NumFloats;
	FMemory::Memcpy(Pixels + NumFloats, bMoves ? Drawn.GetData() : Pixels, NumFloats * sizeof(float));
	Drawn.SetNumUninitialized(NumFloats);
	FMemory::Memcpy(Drawn.GetData(), Pixels, NumFloats * sizeof(float));
	GoalNets->bDrawnMoves[Goal] = bMoves;
	Tex->UpdateTextureRegions(0, 1, new FUpdateTextureRegion2D(0, 0, 0, 0, PictureWidth, 2 * PictureHeight), PictureWidth * 4 * sizeof(float), 4 * sizeof(float),
		reinterpret_cast<uint8*>(Pixels),
		[](uint8* SrcData, const FUpdateTextureRegion2D* Region)
		{
			delete[] reinterpret_cast<float*>(SrcData);
			delete Region;
		});
}

/** The bodies of the players around a place on the pitch, as drawn, seen from where ToLocal says */
void AFM27LiveBridgeActor::CollectLimbs(const FVector& Centre, const FVector2D& HalfSize, TFunctionRef<FM27GoalNet::FPoint(const FVector&)> ToLocal,
	TArray<FM27GoalNet::FLimb>& Out) const
{
	struct FLimbSpec { int32 From; int32 To; float RadiusCm; };
	static constexpr FLimbSpec Specs[] = {	// slots of FFM27Retargeter
		{ 1, 6, 15.0f }, { 6, 9, 11.0f },
		{ 11, 12, 6.0f }, { 12, 13, 5.0f }, { 15, 16, 6.0f }, { 16, 17, 5.0f },
		{ 18, 19, 9.0f }, { 19, 20, 7.0f }, { 20, 21, 5.0f }, { 22, 23, 9.0f }, { 23, 24, 7.0f }, { 24, 25, 5.0f } };
	Out.Reset();
	for (int32 i = 0; i < EntityPoseComps.Num(); ++i)
	{
		const UFM27PoseableMeshComponent* Comp = EntityPoseComps[i];
		const AActor* Person = EntityActors.IsValidIndex(i) ? EntityActors[i].Get() : nullptr;
		if (!IsValid(Comp) || !IsValid(Person) || Person->IsHidden())
		{
			continue;
		}
		const FVector At = Person->GetActorLocation() - Centre;
		if (FMath::Abs(At.X) > HalfSize.X || FMath::Abs(At.Y) > HalfSize.Y)
		{
			continue;
		}
		const TArray<FTransform>& Bones = Comp->GetComponentSpaceTransforms();
		const FTransform ToWorld = Comp->GetComponentTransform();
		const int32* Slots = ((EntityIsFemale[i] && bFemaleRigReady) ? FemaleRetargeter : Retargeter).GetMannyBoneIndices();
		for (int32 k = 0; k < UE_ARRAY_COUNT(Specs); ++k)
		{
			const int32 A = Slots[Specs[k].From];
			const int32 B = Slots[Specs[k].To];
			if (Bones.IsValidIndex(A) && Bones.IsValidIndex(B))
			{
				FM27GoalNet::FLimb& L = Out.AddDefaulted_GetRef();
				L.A = ToLocal(ToWorld.TransformPosition(Bones[A].GetLocation()));
				L.B = ToLocal(ToWorld.TransformPosition(Bones[B].GetLocation()));
				L.RadiusCm = Specs[k].RadiusCm;
				L.Id = i * 32 + k;
			}
		}
	}
}

/** The match time of the picture. It runs with the ball, so in a slow replay cloth moves slowly and in a stopped match it stands still. */
double AFM27LiveBridgeActor::GetDrawnMatchTime() const
{
	if (bReplayOn)
	{
		return Replay->ClothSec;
	}
	const bool bBlend = InterpBallAppliedAlpha >= 0.0f && bEnablePoseInterpolation;
	return FMath::Lerp(static_cast<double>(NetPrevMatchTime), static_cast<double>(NetCurrMatchTime), bBlend ? static_cast<double>(InterpBallAppliedAlpha) : 1.0);
}

/** Once per picture, after the ball and the players are in their place */
void AFM27LiveBridgeActor::UpdateGoalNets(float DeltaTime)
{
	if (!GoalNets)
	{
		return;
	}
	FFM27GoalNets& G = *GoalNets;
	const bool bWanted = CVarFM27NetPhysics.GetValueOnGameThread() != 0;
	if (bWanted != G.bShown)
	{
		ShowGoalNets(bWanted);
	}
	if (!bWanted)
	{
		return;
	}
	const double Behind = IsValid(CustomStadiumActor) ? PoleBehindCm : PoleBehindBuiltInCm;
	const bool bPlacePoles = Behind != G.PoleBehind;
	if (bPlacePoles)
	{
		G.PoleBehind = Behind;
		for (int32 k = 0; k < 4; ++k)
		{
			const FVector Foot((k < 2 ? -1.0 : 1.0) * (GoalLineCm + Behind), (k & 1) ? PoleAcrossCm : -PoleAcrossCm, 0.0);
			PlaceRod(GoalPoleComps[k], Foot, Foot + FVector(0.0, 0.0, PoleHighCm), PoleWidthCm);
		}
	}

	if (bReplayOn)
	{
		DrawReplayNets();
		return;
	}
	const double MatchTime = GetDrawnMatchTime();
	const double Dt = MatchTime - G.LastMatchTime;
	const bool bReset = G.bReset || Dt < -0.02 || Dt > 0.6;
	G.bReset = false;
	G.LastMatchTime = bReset || Dt > 0.0 ? MatchTime : G.LastMatchTime;

	if (G.HitContactId != 0 && MatchTime >= G.HitTime)
	{
		const int32 ContactId = G.HitContactId;
		G.HitContactId = 0;
		TriggerBallContactForTest(ContactId, G.HitPos, G.HitVel);
	}

	const bool bBall = IsValid(BallActor) && !BallActor->IsHidden() && Reader.IsConnected();
	const FVector Ball = bBall ? BallActor->GetActorLocation() : FVector::ZeroVector;
	const double Start = FPlatformTime::Seconds();
	bool bWorked = false;
	for (int32 g = 0; g < 2; ++g)
	{
		FM27GoalNet::FNet& Net = G.Net[g];
		bool bChanged = bReset || bPlacePoles;
		if (bReset)
		{
			Net.Reset();
		}
		// From 1.3 m in front of the goal line to 4.2 m behind it
		CollectLimbs(FVector((g == 0 ? -1.0 : 1.0) * (GoalLineCm + 145.0), 0.0, 0.0), FVector2D(275.0, 560.0), [g](const FVector& P) { return ToGoal(g, P); }, G.Limbs);
		if (Net.Step(static_cast<float>(FMath::Clamp(bReset ? 0.0 : Dt, 0.0, 0.25)), ToGoal(g, Ball), G.Limbs.GetData(), G.Limbs.Num()))
		{
			bChanged = true;
			bWorked = true;
		}
		if (bChanged)
		{
			UploadGoalNetShape(g, bReset || bPlacePoles);
			PlaceGoalCords(g, Net.Corner(true), Net.Corner(false));
		}
		else if (G.bDrawnMoves[g])
		{
			UploadGoalNetShape(g, true);	// stands still in this picture
		}
		// A net at rest sways in the wind, which only the material does. A moving one has enough to do.
		SwayGoalNet(g, Net.IsMoving(), DeltaTime);
	}
	if (bWorked)
	{
		LogGoalNets((FPlatformTime::Seconds() - Start) * 1000.0, MatchTime, Ball);
	}
}

void AFM27LiveBridgeActor::SwayGoalNet(int32 Goal, bool bMoves, float DeltaTime)
{
	float& Sway = GoalNets->Sway[Goal];
	Sway = FMath::FInterpConstantTo(Sway, bMoves ? 0.0f : 1.0f, DeltaTime, bMoves ? 5.0f : 0.5f);
	const float WindRad = FMath::DegreesToRadians(WindDirectionDeg);
	const float Wind = ManualWindStrengthOverride >= 0.0f ? ManualWindStrengthOverride : FMath::Clamp(CachedWindStrength, 0.15f, 1.0f);
	const float Side = Goal == 0 ? -1.0f : 1.0f;
	MovingNetMids[Goal]->SetVectorParameterValue(TEXT("SwayWind"), FLinearColor(Side * FMath::Cos(WindRad), Side * FMath::Sin(WindRad), 0.0f, Sway * Wind * 6.0f));
	MovingNetMids[Goal]->SetScalarParameterValue(TEXT("SwayTime"), LedAnimTime);
}

/** The shape of a net in this picture goes on the tape. One that hangs still only once. */
void AFM27LiveBridgeActor::RecordReplayNet(int32 Goal, double Sec)
{
	FFM27Replay& R = *Replay;
	if (!AreGoalNetsMoving())
	{
		return;
	}
	const FM27GoalNet::FNet& Net = GoalNets->Net[Goal];
	const bool bMoves = Net.IsMoving();
	TFM27Ring<FFM27Replay::FNet>& Tape = R.Nets[Goal];
	if ((!bMoves && R.bNetRests[Goal]) || (bMoves && Tape.Count > 0 && FMath::Abs(Sec - Tape.Last().Sec) < 0.021))
	{
		return;
	}
	R.bNetRests[Goal] = !bMoves;
	constexpr int32 NumFloats = 4 * FM27GoalNet::PictureWidth * FM27GoalNet::PictureHeight;
	static TArray<float> Shape;
	Shape.SetNumUninitialized(NumFloats);
	Net.WriteOffsets(Shape.GetData());
	FFM27Replay::FNet& New = Tape.Push();
	New.Sec = Sec;
	New.bMoves = bMoves;
	New.Corner[0] = Net.Corner(true);
	New.Corner[1] = Net.Corner(false);
	New.Shape.SetNumUninitialized(NumFloats);
	for (int32 k = 0; k < NumFloats; k += 4)
	{
		FPlatformMath::VectorStoreHalf(&New.Shape[k], &Shape[k]);
	}
}

/** The nets of the match have waited during the replay */
void AFM27LiveBridgeActor::RestoreLiveNets()
{
	if (GoalNets)
	{
		GoalNets->HitContactId = 0;		// a shot at the post that nobody saw
	}
	for (int32 g = 0; g < 2 && AreGoalNetsMoving(); ++g)
	{
		UploadGoalNetShape(g, true);
		PlaceGoalCords(g, GoalNets->Net[g].Corner(true), GoalNets->Net[g].Corner(false));
	}
}

void AFM27LiveBridgeActor::DrawReplayNets()
{
	FFM27Replay& R = *Replay;
	constexpr int32 NumFloats = 4 * FM27GoalNet::PictureWidth * FM27GoalNet::PictureHeight;
	static TArray<float> Shape;
	Shape.SetNumUninitialized(NumFloats);
	for (int32 g = 0; g < 2; ++g)
	{
		const TFM27Ring<FFM27Replay::FNet>& Tape = R.Nets[g];
		const int32 k = Tape.Find(R.Sec);
		if (k == INDEX_NONE)
		{
			continue;
		}
		const FFM27Replay::FNet& A = Tape[k];
		const FFM27Replay::FNet& B = A.bMoves && k + 1 < Tape.Count && Tape[k + 1].Sec - A.Sec < 0.2 ? Tape[k + 1] : A;
		const float T = B.Sec > A.Sec ? static_cast<float>(FMath::Clamp((R.Sec - A.Sec) / (B.Sec - A.Sec), 0.0, 1.0)) : 0.0f;
		if (A.bMoves || R.ShownNet[g] != k)
		{
			for (int32 n = 0; n < NumFloats; n += 4)
			{
				float From[4];
				float To[4];
				FPlatformMath::VectorLoadHalf(From, &A.Shape[n]);
				FPlatformMath::VectorLoadHalf(To, &B.Shape[n]);
				for (int32 c = 0; c < 4; ++c)
				{
					Shape[n + c] = From[c] + T * (To[c] - From[c]);
				}
			}
			UploadGoalNetShape(g, R.bJump, Shape.GetData());
			const auto Between = [T](const FPoint& P, const FPoint& Q) { return FPoint{ P.X + T * (Q.X - P.X), P.Y + T * (Q.Y - P.Y), P.Z + T * (Q.Z - P.Z) }; };
			PlaceGoalCords(g, Between(A.Corner[0], B.Corner[0]), Between(A.Corner[1], B.Corner[1]));
			R.ShownNet[g] = k;
		}
		else if (GoalNets->bDrawnMoves[g])
		{
			UploadGoalNetShape(g, true, GoalNets->Drawn[g].GetData());	// stands still in this picture
		}
		SwayGoalNet(g, A.bMoves, GetReplayStep());
	}
}

static TAutoConsoleVariable<int32> CVarFM27NetLog(
	TEXT("r.FM27.NetLog"), 0,
	TEXT("1 = writes the ball, its distance to the netting and the time the net took to the log for every picture in which a net moves."));

void AFM27LiveBridgeActor::LogGoalNets(double Ms, double MatchTime, const FVector& Ball) const
{
	if (CVarFM27NetLog.GetValueOnGameThread() == 0)
	{
		return;
	}
	const FM27GoalNet::FNet& Net = GoalNets->Net[Ball.X < 0.0 ? 0 : 1];
	UE_LOG(LogFM27LiveBridge, Log, TEXT("[Net] t %.3f ball %.0f %.0f %.0f gap %.1f %s%s off %.1f took %.3f ms"), MatchTime, Ball.X, Ball.Y, Ball.Z, Net.BallGapCm(),
		Net.IsBallInside() ? TEXT("inside") : TEXT("outside"), Net.IsBallLetThrough() ? TEXT(" let-through") : TEXT(""), Net.LargestOffsetCm(), Ms);
}
