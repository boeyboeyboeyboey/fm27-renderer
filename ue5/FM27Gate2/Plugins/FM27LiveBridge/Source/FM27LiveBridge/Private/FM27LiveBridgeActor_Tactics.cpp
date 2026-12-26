// Tactical lines on the grass, as in a TV analysis: rings under the players, the back line, the offside line and the passes that are on. Off
// until somebody switches them on. They follow the picture, so they are right in slow motion and in the replay too.
#include "FM27LiveBridgeActor.h"

#include "Components/InstancedStaticMeshComponent.h"
#include "Engine/StaticMesh.h"
#include "Engine/World.h"
#include "HAL/IConsoleManager.h"
#include "Materials/MaterialInstanceDynamic.h"
#include "UObject/StrongObjectPtr.h"

#include "FM27LiveBridgeActorInternal.h"

static TAutoConsoleVariable<int32> CVarFM27TacticLines(
	TEXT("r.FM27.TacticLines"), 0,
	TEXT("Lines on the grass (key T), added up: 1 = rings under the players, 2 = the back line, 4 = the offside line, 8 = passes that are on. 0 = none."));

/** What is drawn and what is remembered about the match. Kept outside the actor, whose size is limited. Places in cm. */
struct FFM27Tactics
{
	TStrongObjectPtr<UInstancedStaticMeshComponent> Lines;
	TStrongObjectPtr<UMaterialInstanceDynamic> Mid;
	int32  Made = 0;				// instances there are. They are kept: Unreal's ClearInstances leaves the old places of the last picture behind
	bool   bVisible = false;
	TMap<int32, FTransform> Last;	// where each line was in the last picture, or moving ones would leave a trail in the edge smoothing
	double LastSec = -1.0;

	double SideOf[2] = {};			// a team's goal is at SideOf * X, 0 = not known yet
	FVector2D LastBall = FVector2D::ZeroVector;
	bool   bInReplay = false;
	int32  Carrier = INDEX_NONE;	// who had the ball last in the picture, in a replay that is not the match's own BallCarrier
	int32  CarrierTeam = INDEX_NONE;
	int32  Attacks = INDEX_NONE;	// the team that has had the ball for a moment
	double WaitSec = 0.0;			// for how long the other team has had it
	double Fade = 0.0;				// 0 to 1, after the teams have changed over

	// How deep everybody plays on average, compared with his team: that tells defenders from a midfielder who is back for a moment
	double Depth[FM27_MAX_ENTITIES] = {};
	int32  DepthOf[FM27_MAX_ENTITIES] = {};		// whose it is, a substitute starts afresh. 0 = nobody's
	uint32 Generation = 0;
	double LastSum = 0.0;			// of all places, stays the same while the match is paused
	TArray<int32> Back;				// who belongs to the back line
	int32  BackTeam = INDEX_NONE;
	double BackSec = -1.0;

	int32  PassFrom = INDEX_NONE;
	float  PassShown[FM27_MAX_ENTITIES] = {};	// eased, so no pass line comes or goes at once
	float  PassFree[FM27_MAX_ENTITIES] = {};
};

namespace FM27Bridge_Tactics
{
	enum ELayer { Rings = 1, BackLine = 2, Offside = 4, Passes = 8 };
	enum EKind { Ring = 0, Line = 1, Area = 2 };
	constexpr int32  Presets[] = { 0, Rings | BackLine, Offside, Rings | Passes, Rings | BackLine | Offside | Passes };
	constexpr int32  NumData = 8;
	constexpr int32  BackKey = 1000, PassKey = 2000, OffsideKey = 3000;		// rings have the number of the person
	constexpr double HeightCm = 3.5;		// on the tips of the grass, under the boots
	constexpr double RingCm = 150.0;
	constexpr double RingLineCm = 15.0;	// the coloured band, a thin white edge around it
	constexpr double BackLineCm = 13.0;
	constexpr double OffsideLineCm = 12.0;
	constexpr double OffsideAreaCm = 900.0;
	constexpr double PassLineCm = 9.0;
	constexpr double HalfWidthCm = 3400.0;
	constexpr double GoalLineCm = 5250.0;
	constexpr double DepthSec = 60.0;		// average depth: how long a player has to stay elsewhere until it follows
	constexpr double BackOfFourCm = 100.0;	// how much a back line of four is preferred to three or five
	constexpr double KeepsBackSec = 3.0;	// nobody joins or leaves it more often
	constexpr double TakeOverSec = 0.8;		// a team has the ball only after this long, duels would turn everything round
	constexpr double InTheWayCm = 90.0;
	constexpr double LongestPassCm = 3800.0;
	constexpr double ShortestPassCm = 350.0;
	constexpr int32  MostPasses = 5;
	constexpr double AtBallCm = 150.0;
	constexpr double CloserCm = 30.0;		// that much closer to the ball than whoever has it, or a duel goes back and forth
	constexpr double CutCm = 1000.0;		// the ball never flies that far in one picture
	constexpr double OwnBallCm = 350.0;		// also when he has pushed it ahead of him
}
using namespace FM27Bridge_Tactics;

/** A team's colour as light on the grass: navy or dark red would look black there */
static FLinearColor OnGrass(const FLinearColor& Color)
{
	const float Strongest = FMath::Max3(Color.R, Color.G, Color.B);
	return Strongest < 0.005f ? FLinearColor(0.03f, 0.03f, 0.03f)
		: Strongest < 0.45f ? FMath::Lerp(Color * (0.45f / Strongest), FLinearColor(0.45f, 0.45f, 0.45f), 0.12f) : Color;
}

/** The key T and the button in FM27's panel: from one set of lines to the next */
void AFM27LiveBridgeActor::CycleTacticLines()
{
	const int32 Now = CVarFM27TacticLines.GetValueOnGameThread();
	int32 k = 0;
	while (k < UE_ARRAY_COUNT(Presets) && Presets[k] != Now)
	{
		++k;
	}
	CVarFM27TacticLines->Set(Presets[(k + 1) % UE_ARRAY_COUNT(Presets)], ECVF_SetByConsole);
}

/** Once per picture, after everybody is in his place, in the match and in the replay */
void AFM27LiveBridgeActor::UpdateTacticLines()
{
	const UWorld* World = GetWorld();
	if (!World || !World->IsGameWorld())
	{
		return;
	}
	if (!Tactics.IsValid())
	{
		Tactics = MakeShared<FFM27Tactics>();
	}
	FFM27Tactics& T = *Tactics;
	const int32 Wanted = bHasLastSlot ? CVarFM27TacticLines.GetValueOnGameThread() : 0;
	const double Now = FPlatformTime::Seconds();
	const double Dt = T.LastSec > 0.0 ? FMath::Clamp(Now - T.LastSec, 0.0, 0.1) : 0.0;
	T.LastSec = Now;
	if (T.Generation != LastWearMatchGeneration)
	{
		T.Generation = LastWearMatchGeneration;
		FMemory::Memzero(T.DepthOf);
		FMemory::Memzero(T.SideOf);
		T.BackTeam = T.Attacks = T.Carrier = T.CarrierTeam = INDEX_NONE;
	}

	// What follows up to the drawing also runs while no line is shown, so that all is right as soon as one is.
	// Who plays, and where
	struct FMan { int32 Index; int32 Team; bool bKeeper; FVector2D At; };
	TArray<FMan, TInlineAllocator<32>> Men;
	double Sum = 0.0;
	for (int32 i = 0; bHasLastSlot && i < FM27_MAX_ENTITIES; ++i)
	{
		FVector At, Forward;
		if (EntityKinds[i] == EFM27EntityKindCode::Player && (EntityTeams[i] == 0 || EntityTeams[i] == 1) && GetDrawnPerson(i, At, Forward) && FMath::Abs(At.X) < 5700.0 && FMath::Abs(At.Y) < 3700.0)
		{
			Men.Add({ i, EntityTeams[i], EntityIsGoalkeeper[i], FVector2D(At) });
			Sum += At.X + At.Y;
		}
	}

	// Both goalkeepers have to agree: one who is up for a corner does not turn the pitch round
	const double Seen[2] = { GetOwnGoalSide(0), GetOwnGoalSide(1) };
	if (Seen[0] * Seen[1] < 0.0 || (T.SideOf[0] == 0.0 && Seen[0] + Seen[1] != 0.0 && Seen[0] * Seen[1] == 0.0))
	{
		T.SideOf[0] = Seen[0] != 0.0 ? Seen[0] : -Seen[1];
		T.SideOf[1] = -T.SideOf[0];
	}

	// The average depth. Not from a replay and not while the match is paused.
	if (!bReplayOn && Sum != T.LastSum && T.SideOf[0] != 0.0)
	{
		T.LastSum = Sum;
		for (int32 Team = 0; Team < 2; ++Team)
		{
			double Mean = 0.0;
			int32 Count = 0;
			for (const FMan& M : Men)
			{
				if (M.Team == Team && !M.bKeeper)
				{
					Mean += M.At.X;
					++Count;
				}
			}
			for (const FMan& M : Men)
			{
				if (M.Team == Team && !M.bKeeper)
				{
					const double Deeper = T.SideOf[Team] * (M.At.X - Mean / Count);
					const int32 Who = FMath::Max(EntityLastUniqueIds[M.Index], 1);
					T.Depth[M.Index] = T.DepthOf[M.Index] == Who ? FMath::Lerp(T.Depth[M.Index], Deeper, 1.0 - FMath::Exp(-Dt / DepthSec)) : Deeper;
					T.DepthOf[M.Index] = Who;
				}
			}
		}
	}

	// Whoever stands nearest to a low ball has it, until somebody else does. After a cut, and when a replay begins or ends: the nearest of all.
	const FVector BallCm = IsValid(BallActor) ? BallActor->GetActorLocation() : FVector::ZeroVector;
	const FVector2D Ball(BallCm);
	if (T.bInReplay != bReplayOn || FVector2D::Distance(Ball, T.LastBall) > CutCm)
	{
		T.bInReplay = bReplayOn;
		T.Carrier = T.CarrierTeam = T.Attacks = INDEX_NONE;
	}
	T.LastBall = Ball;
	const auto Find = [&Men](int32 Index) { return Men.FindByPredicate([Index](const FMan& M) { return M.Index == Index; }); };
	const FMan* Had = Find(T.Carrier);
	double Nearest = T.Carrier == INDEX_NONE ? 1.0e6 : Had ? FMath::Min(AtBallCm, FVector2D::Distance(Had->At, Ball) - CloserCm) : AtBallCm;
	if (T.Carrier == INDEX_NONE || BallCm.Z < 130.0)
	{
		for (const FMan& M : Men)
		{
			if (FVector2D::Distance(M.At, Ball) < Nearest)
			{
				Nearest = FVector2D::Distance(M.At, Ball);
				T.Carrier = M.Index;
				T.CarrierTeam = M.Team;
			}
		}
	}

	// The team without the ball defends. In slow motion a duel lasts longer too, in a held picture it is over.
	const double Step = GetReplayStep() > 0.0f ? GetReplayStep() : Dt;
	T.WaitSec = T.CarrierTeam != T.Attacks ? T.WaitSec + Step : 0.0;
	if (T.CarrierTeam != T.Attacks && (T.Attacks == INDEX_NONE || T.WaitSec > TakeOverSec))
	{
		T.Attacks = T.CarrierTeam;
		T.WaitSec = T.Fade = 0.0;
	}
	T.Fade = FMath::Min(T.Fade + 4.0 * Dt, 1.0);

	if (Wanted == 0)
	{
		if (T.bVisible)
		{
			T.bVisible = false;
			T.Lines->SetVisibility(false);
			T.Last.Reset();
			FMemory::Memzero(T.PassShown);
		}
		return;
	}
	if (!T.Lines.IsValid())
	{
		UStaticMesh* Plane = LoadObject<UStaticMesh>(nullptr, TEXT("/Engine/BasicShapes/Plane.Plane"));
		UMaterialInterface* Material = LoadObject<UMaterialInterface>(nullptr, TEXT("/FM27LiveBridge/M_TacticLines.M_TacticLines"));
		if (!Plane || !Material)
		{
			return;
		}
		T.Mid.Reset(UMaterialInstanceDynamic::Create(Material, this));
		UInstancedStaticMeshComponent* New = NewObject<UInstancedStaticMeshComponent>(this, NAME_None, RF_Transient);
		New->SetMobility(EComponentMobility::Movable);
		New->SetStaticMesh(Plane);
		New->SetMaterial(0, T.Mid.Get());
		New->SetNumCustomDataFloats(NumData);
		New->SetHasPerInstancePrevTransforms(true);
		New->SetCollisionEnabled(ECollisionEnabled::NoCollision);
		New->SetCastShadow(false);
		New->bVisibleInRayTracing = false;
		New->SetupAttachment(GetRootComponent());
		New->RegisterComponent();
		New->SetWorldTransform(FTransform::Identity);
		T.Lines.Reset(New);
		T.bVisible = true;
	}
	if (!T.bVisible)
	{
		T.bVisible = true;
		T.Lines->SetVisibility(true);
	}
	T.Mid->SetScalarParameterValue(TEXT("Brightness"), 1.6f * FMath::Pow(2.0f, -LastAutoExposureBias));

	TArray<FTransform> Where;
	TArray<FTransform> Before;
	TMap<int32, FTransform> Places;
	TArray<float> Data;
	const auto Add = [&](int32 Key, EKind Kind, const FVector2D& Middle, double YawDeg, double LongCm, double WideCm, double LineCm, const FLinearColor& Color, double Solid)
	{
		const FTransform& Place = Where.Emplace_GetRef(FRotator(0.0, YawDeg, 0.0), FVector(Middle, HeightCm + 0.2 * static_cast<int32>(Kind)), FVector(LongCm / 100.0, WideCm / 100.0, 1.0));
		const FTransform* Was = T.Last.Find(Key);
		Before.Add(Was ? *Was : Place);
		Places.Add(Key, Place);
		Data.Append({ static_cast<float>(Kind), Color.R, Color.G, Color.B, static_cast<float>(Solid), static_cast<float>(LongCm), static_cast<float>(WideCm), static_cast<float>(LineCm) });
	};
	/** From ring to ring, not from foot to foot */
	const auto Join = [&](int32 Key, const FVector2D& A, const FVector2D& B, double LineCm, const FLinearColor& Color, double Solid)
	{
		const double Long = FVector2D::Distance(A, B) - 1.06 * RingCm;
		if (Long > 20.0)
		{
			Add(Key, Line, 0.5 * (A + B), FMath::RadiansToDegrees(FMath::Atan2(B.Y - A.Y, B.X - A.X)), Long, 6.0 * LineCm, LineCm, Color, Solid);
		}
	};
	/** How far towards the goal of a team the others may go: to its last man but one (the goalkeeper counts), to the ball or to the halfway line */
	const auto OffsideDepth = [&](int32 Team)
	{
		TArray<double, TInlineAllocator<16>> Depths;
		for (const FMan& M : Men)
		{
			if (M.Team == Team)
			{
				Depths.Add(T.SideOf[Team] * M.At.X);
			}
		}
		Depths.Sort([](double A, double B) { return A > B; });
		return Depths.Num() < 2 || T.SideOf[Team] == 0.0 ? GoalLineCm : FMath::Min(FMath::Max3(Depths[1], T.SideOf[Team] * Ball.X, 0.0), GoalLineCm);
	};

	const int32 Defends = T.Attacks != INDEX_NONE ? 1 - T.Attacks : INDEX_NONE;
	const double Side = Defends != INDEX_NONE ? T.SideOf[Defends] : 0.0;
	if (Wanted & Rings)
	{
		const FLinearColor TeamColor[2] = { OnGrass(CrowdHomePrimary), OnGrass(CrowdAwayPrimary) };
		for (const FMan& M : Men)
		{
			Add(M.Index, Ring, M.At, 0.0, RingCm, RingCm, RingLineCm, TeamColor[M.Team], 0.9);
		}
	}

	if ((Wanted & BackLine) && Side != 0.0)
	{
		TArray<FMan> Own = Men.FilterByPredicate([Defends](const FMan& M) { return M.Team == Defends && !M.bKeeper; });
		if (T.BackTeam != Defends || Now - T.BackSec > KeepsBackSec)
		{
			// Three, four or five, wherever the largest gap to the next man is
			Own.Sort([&T](const FMan& A, const FMan& B) { return T.Depth[A.Index] > T.Depth[B.Index]; });
			int32 Count = FMath::Min(Own.Num(), 4);
			double Widest = -1.0;
			for (int32 k = 3; k <= 5 && k < Own.Num(); ++k)
			{
				const double Gap = T.Depth[Own[k - 1].Index] - T.Depth[Own[k].Index] + (k == 4 ? BackOfFourCm : 0.0);
				if (Gap > Widest)
				{
					Widest = Gap;
					Count = k;
				}
			}
			T.Back.Reset();
			for (int32 k = 0; k < Count; ++k)
			{
				T.Back.Add(Own[k].Index);
			}
			T.BackTeam = Defends;
			T.BackSec = Now;
		}
		Own.RemoveAll([&T](const FMan& M) { return !T.Back.Contains(M.Index); });
		Own.Sort([](const FMan& A, const FMan& B) { return A.At.Y < B.At.Y; });
		for (int32 k = 1; k < Own.Num(); ++k)
		{
			Join(BackKey + Own[k].Index, Own[k - 1].At, Own[k].At, BackLineCm, FLinearColor(0.06f, 0.36f, 1.0f), 0.95 * T.Fade);
		}
	}

	if ((Wanted & Offside) && Side != 0.0)
	{
		// On snow the pitch lines are orange, yellow would look like one of them
		const FLinearColor LineColor = EffectiveWeatherMode == 5 ? FLinearColor(1.0f, 0.04f, 0.50f) : FLinearColor(1.0f, 0.86f, 0.10f);
		const double Far = OffsideDepth(Defends);
		const double Room = FMath::Min(OffsideAreaCm, GoalLineCm - Far);
		Add(OffsideKey, Line, FVector2D(Side * Far, 0.0), 90.0, 2.0 * HalfWidthCm, 6.0 * OffsideLineCm, OffsideLineCm, LineColor, 0.95 * T.Fade);
		if (Room > 50.0)
		{
			Add(OffsideKey + 1, Area, FVector2D(Side * (Far + 0.5 * Room), 0.0), Side > 0.0 ? 0.0 : 180.0, Room, 2.0 * HalfWidthCm, 0.0, FLinearColor(1.0f, 0.95f, 0.75f), 0.11 * T.Fade);
		}
	}

	if (Wanted & Passes)
	{
		// Somebody else has the ball: the lines of the last one go first, quickly
		const bool bOther = T.PassFrom != T.Carrier;
		const float Ease = static_cast<float>(1.0 - FMath::Exp((bOther ? -20.0 : -8.0) * Dt));
		const FMan* Has = Find(T.PassFrom);
		struct FPass { int32 Index; double Value; bool bFree; };
		TArray<FPass, TInlineAllocator<16>> Options;
		if (Has && !bOther && FVector2D::Distance(Has->At, Ball) < OwnBallCm)
		{
			const int32 Others = 1 - Has->Team;
			const double Attack = T.SideOf[Others];
			const double Allowed = FMath::Abs(Ball.Y) < 3380.0 ? OffsideDepth(Others) : 1.0e6;		// nobody is offside at a throw-in
			for (const FMan& M : Men)
			{
				const FVector2D Way = M.At - Has->At;
				const double Long = Way.Size();
				if (M.Team != Has->Team || M.Index == Has->Index || Long > LongestPassCm || Long < ShortestPassCm || (Attack != 0.0 && Attack * M.At.X > Allowed))
				{
					continue;
				}
				// Whoever stands behind the passer is not in the way. An opponent reaches a longer pass from farther away.
				bool bFree = true;
				for (const FMan& O : Men)
				{
					const double Share = FMath::Min(FVector2D::DotProduct(O.At - Has->At, Way) / Way.SizeSquared(), 1.0);
					bFree &= O.Team == Has->Team || Share <= 0.0 || FVector2D::Distance(O.At, Has->At + Share * Way) > InTheWayCm + 0.06 * Share * Long;
				}
				Options.Add({ M.Index, Attack * Way.X - 0.35 * Long + (bFree ? 1500.0 : 0.0) + 400.0 * T.PassShown[M.Index], bFree });
			}
			Options.Sort([](const FPass& A, const FPass& B) { return A.Value > B.Value; });
			Options.SetNum(FMath::Min(Options.Num(), MostPasses));
		}
		float Most = 0.0f;
		for (const FMan& M : Men)
		{
			const FPass* Pass = Options.FindByPredicate([&M](const FPass& P) { return P.Index == M.Index; });
			float& Strength = T.PassShown[M.Index];
			float& Free = T.PassFree[M.Index];
			Free = !Pass ? Free : FMath::Lerp(Strength < 0.02f ? (Pass->bFree ? 1.0f : 0.0f) : Free, Pass->bFree ? 1.0f : 0.0f, Ease);
			Strength = FMath::Lerp(Strength, Pass ? 1.0f : 0.0f, Ease);
			Most = FMath::Max(Most, Strength);
			if (Has && Strength > 0.02f && M.Index != Has->Index)
			{
				Join(PassKey + M.Index, Has->At, M.At, PassLineCm, FMath::Lerp(FLinearColor(1.0f, 0.16f, 0.12f), FLinearColor(0.30f, 1.0f, 0.42f), Free), Strength * FMath::Lerp(0.55f, 0.95f, Free));
			}
		}
		if (bOther && (!Has || Most < 0.05f))
		{
			T.PassFrom = T.Carrier;
			FMemory::Memzero(T.PassShown);
		}
	}

	T.Last = MoveTemp(Places);

	// The number changes all the time: the spare ones wait below the pitch, so nothing is made anew
	const int32 Count = Where.Num();
	while (Where.Num() < T.Made)
	{
		Before.Add(Where.Emplace_GetRef(FRotator::ZeroRotator, FVector(0.0, 0.0, -5000.0), FVector(0.01)));
	}
	if (Where.Num() > T.Made)
	{
		TArray<FTransform> More(Where.GetData() + T.Made, Where.Num() - T.Made);
		T.Lines->AddInstances(More, false, true);
		T.Made = Where.Num();
	}
	if (Where.Num() > 0)
	{
		// Unreal sends changed numbers by itself, making everything anew each picture is not needed
		T.Lines->BatchUpdateInstancesTransforms(0, Where, Before, true, false, true);
		for (int32 k = 0; k < Count; ++k)
		{
			T.Lines->SetCustomData(k, TArrayView<const float>(Data.GetData() + k * NumData, NumData), false);
		}
	}
}
