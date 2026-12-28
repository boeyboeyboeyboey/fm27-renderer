// Supporters' flags: a block of large and small ones low behind one goal, a few with the away fans and single small ones elsewhere. They have
// many designs in the club's colours, neighbours hardly ever the same, cloth that was calculated (crowd_flag_moves.py), and somebody who stands there and holds it: the fan on that
// seat gets a mark in his numbers (FillCrowdPeople), and his material moves him along with the pole.
#include "FM27LiveBridgeActor.h"

#include "Components/InstancedStaticMeshComponent.h"
#include "Engine/StaticMesh.h"
#include "Engine/Texture2D.h"
#include "HAL/IConsoleManager.h"
#include "Materials/MaterialInstanceDynamic.h"
#include "StaticMeshResources.h"
#include "TextureResource.h"

#include "FM27LiveBridgeActorInternal.h"
#include "FM27StadiumBoard.h"

static TAutoConsoleVariable<int32> CVarFM27StandFlags(
	TEXT("r.FM27.StandFlags"), 1,
	TEXT("Supporters' flags: 1 = many designs with moving cloth, held by fans, in a block behind one goal, 0 = the plain ones of before 28 Dec 2026. Can be changed during a match."));

namespace FM27SupporterFlags
{
	constexpr int32 NumData = 6;		// phase, speed, clips, design, side, how early he starts to wave
	constexpr int32 CrestSize = 256;
	constexpr float Screen[] = { 1.0f, 0.22f };		// size on the picture from which the simpler version is enough

	// Designs of build_crowd_flags.py. 16 more = with the club's crest, 32 more = the two colours change places. The two crosses (7 and 9) are left out: in many clubs' colours they are
	// the flag of a country
	constexpr int32 Designs[] = { 0, 26, 3, 34, 36, 27, 6, 50, 5, 26, 19, 20, 38, 27, 8, 2, 12, 21, 35, 4, 48, 22, 18, 37, 26, 51, 52, 33, 54, 44 };

	struct FPick
	{
		int32 Seat;
		bool bLarge;
		bool bAway;
		int32 Design;
		FVector At;
	};

	/** Halves upright, lying and slanting look the same from afar, so they count as one pattern. So do the same patterns in other colours */
	uint32 Pattern(int32 Design)
	{
		const int32 Kind = Design % 16;
		return 1u << (Kind == 1 || Kind == 8 ? 0 : Kind);
	}

	float Brightness(const FLinearColor& C)
	{
		return FMath::Sqrt(FMath::Max(0.0f, C.GetLuminance()));
	}

	/** The club's second colour, unless both are nearly the same: then white or black, or no pattern would show */
	FLinearColor Second(const FLinearColor& First, const FLinearColor& Other)
	{
		const float Apart = FMath::Abs(First.R - Other.R) + FMath::Abs(First.G - Other.G) + FMath::Abs(First.B - Other.B);
		return Apart > 0.18f ? Other : (Brightness(First) > 0.5f ? FLinearColor(0.02f, 0.02f, 0.025f) : FLinearColor(0.80f, 0.80f, 0.80f));
	}
}

bool AFM27LiveBridgeActor::LoadSupporterFlags()
{
	if (!IsValid(SupporterFlagsISM))
	{
		UStaticMesh* Mesh = LoadObject<UStaticMesh>(nullptr, TEXT("/FM27LiveBridge/Crowd/SM_CrowdFlags.SM_CrowdFlags"), nullptr, LOAD_Quiet | LOAD_NoWarn);
		SupporterFlagsBaseMaterial = LoadObject<UMaterialInterface>(nullptr, TEXT("/FM27LiveBridge/M_CrowdFlags.M_CrowdFlags"), nullptr, LOAD_Quiet | LOAD_NoWarn);
		if (!Mesh || !SupporterFlagsBaseMaterial)
		{
			UE_LOG(LogFM27LiveBridge, Warning, TEXT("[Flags] the supporters' flags are missing (build_crowd_flags.py makes them), the stands show the plain ones"));
			return false;
		}
		if (FStaticMeshRenderData* Data = Mesh->GetRenderData())
		{
			for (int32 Lod = 0; Lod < FMath::Min<int32>(Data->LODResources.Num(), UE_ARRAY_COUNT(FM27SupporterFlags::Screen)); ++Lod)
			{
				Data->ScreenSize[Lod].Default = FM27SupporterFlags::Screen[Lod];
			}
		}
		SupporterFlagsMid = UMaterialInstanceDynamic::Create(SupporterFlagsBaseMaterial, this);
		UInstancedStaticMeshComponent* Flags = NewObject<UInstancedStaticMeshComponent>(this, TEXT("SupporterFlags_ISM"), RF_Transient);
		Flags->SetupAttachment(GetRootComponent());
		Flags->SetAbsolute(true, true, true);
		Flags->SetStaticMesh(Mesh);
		Flags->SetMaterial(0, SupporterFlagsMid);
		Flags->SetNumCustomDataFloats(FM27SupporterFlags::NumData);
		Flags->SetMobility(EComponentMobility::Movable);
		Flags->SetCollisionEnabled(ECollisionEnabled::NoCollision);
		Flags->SetGenerateOverlapEvents(false);
		Flags->SetCastShadow(false);
		Flags->bAffectDistanceFieldLighting = false;
		Flags->bReceivesDecals = false;
		Flags->bVisibleInRayTracing = false;
		Flags->bAffectDynamicIndirectLighting = false;
		Flags->SetVisibility(false, false);
		Flags->RegisterComponent();
		SupporterFlagsISM = Flags;
	}
	return true;
}

/** Chooses the seats and marks the people on them. Data is that of RebuildStadiumCrowds, NumData numbers per seat. */
void AFM27LiveBridgeActor::PlaceSupporterFlags(const TArray<FTransform>& Seats, TArray<float>& Data, int32 NumData)
{
	using namespace FM27SupporterFlags;
	if (Seats.IsEmpty() || !LoadSupporterFlags())
	{
		return;
	}
	const double Start = FPlatformTime::Seconds();
	FRandomStream Rng(static_cast<int32>(FCrc::StrCrc32(*ActiveStadiumLabel) ^ 0x51A6u));
	auto TeamOf = [&](int32 Seat) { return Data[Seat * NumData + 5]; };		// below 0 = away, its size how keen the block is

	TArray<int32> Mixed;
	Mixed.SetNumUninitialized(Seats.Num());
	for (int32 i = 0; i < Mixed.Num(); ++i)
	{
		Mixed[i] = i;
	}
	for (int32 i = Mixed.Num() - 1; i > 0; --i)
	{
		Mixed.Swap(i, Rng.RandRange(0, i));
	}

	TArray<FPick> Picks;
	auto Choose = [&](TFunctionRef<bool(int32, const FVector&)> Fits, bool bLarge, int32 Wanted, double Apart)
	{
		int32 Got = 0;
		for (int32 n = 0; n < Mixed.Num() && Got < Wanted; ++n)
		{
			const int32 Seat = Mixed[n];
			const FVector At = Seats[Seat].GetLocation();
			if (!Fits(Seat, At))
			{
				continue;
			}
			bool bFree = true;
			uint32 Near = 0;		// designs that hang close by
			for (const FPick& P : Picks)
			{
				const double Gap = FVector::DistSquared(P.At, At);
				bFree &= Gap > FMath::Square(bLarge && P.bLarge ? Apart : FMath::Min(Apart, 110.0));
				Near |= Gap < FMath::Square(650.0) ? Pattern(P.Design) : 0u;
			}
			if (!bFree)
			{
				continue;
			}
			const int32 First = Rng.RandRange(0, UE_ARRAY_COUNT(Designs) - 1);
			int32 Design = Designs[First];
			for (int32 k = 0; k < UE_ARRAY_COUNT(Designs) && (Near & Pattern(Design)) != 0; ++k)
			{
				Design = Designs[(First + k) % UE_ARRAY_COUNT(Designs)];
			}
			Picks.Add({ Seat, bLarge, TeamOf(Seat) < 0.0f, Design, At });
			++Got;
		}
		return Got;
	};

	// The home block: low behind the goal whose end is keener, and not the one with the away fans. Grounds without a stand there have it at a corner of the far side
	auto Behind = [&](const FVector& At, int32 End) { return At.X * End > 5300.0 && FMath::Abs(At.Y) < 1800.0; };
	auto BesidePitch = [&](const FVector& At, int32 End) { return At.Y > 3500.0 && At.X * End > 1500.0 && At.X * End < 5000.0; };
	double AwayX = 0.0;
	for (int32 i = 0; i < Seats.Num(); ++i)
	{
		AwayX += TeamOf(i) < 0.0f ? Seats[i].GetLocation().X : 0.0;
	}
	int32 HomeEnd = 0;
	bool bBehind = false;
	double Lowest = 0.0, Nearest = 0.0;
	for (int32 Try = 0; Try < 2 && HomeEnd == 0; ++Try)
	{
		double Best = 60.0;		// fewer keen seats are no block
		for (const int32 End : { -1, 1 })
		{
			double Keen = 0.0;
			TArray<double> High, Deep;
			for (int32 i = 0; i < Seats.Num(); ++i)
			{
				const FVector At = Seats[i].GetLocation();
				if (TeamOf(i) > 0.0f && (Try == 0 ? Behind(At, End) : BesidePitch(At, End)))
				{
					Keen += 0.3 + TeamOf(i);
					High.Add(At.Z);
					Deep.Add(Try == 0 ? At.X * End : At.Y);
				}
			}
			Keen *= AwayX * End > 0.0 ? 0.6 : 1.0;		// the loudest home fans rarely stand next to the away fans
			if (Keen > Best)
			{
				Best = Keen;
				HomeEnd = End;
				bBehind = Try == 0;
				// Where the stand begins. A few seats in front of it, at a tunnel or on a platform, do not count
				High.Sort();
				Deep.Sort();
				Lowest = High[High.Num() / 33];
				Nearest = Deep[Deep.Num() / 33];
			}
		}
	}
	int32 Block = 0, Guests = 0, Single = 0;
	FVector Middle = FVector::ZeroVector;
	if (HomeEnd != 0)
	{
		auto InBlock = [&](int32 Seat, const FVector& At)
		{
			const double Back = (bBehind ? At.X * HomeEnd : At.Y) - Nearest, Up = At.Z - Lowest;
			return TeamOf(Seat) > 0.0f && Back < 1500.0 && Back > -100.0 && Up > 40.0 && Up < 150.0 + 0.7 * FMath::Max(Back, 0.0) &&		// not the tier above
				 (bBehind ? Behind(At, HomeEnd) : BesidePitch(At, HomeEnd));
		};
		Block = Choose(InBlock, true, 24, 230.0);		// the large ones first, they need more room
		Block += Choose(InBlock, false, 12, 110.0);
	}

	// The away fans: around the middle of the lower half of their seats
	TArray<double> Heights;
	for (int32 i = 0; i < Seats.Num(); ++i)
	{
		if (TeamOf(i) < 0.0f)
		{
			Heights.Add(Seats[i].GetLocation().Z);
		}
	}
	if (Heights.Num() > 60)
	{
		Heights.Sort();
		const double Half = Heights[Heights.Num() / 2];
		int32 Count = 0;
		for (int32 i = 0; i < Seats.Num(); ++i)
		{
			const FVector At = Seats[i].GetLocation();
			if (TeamOf(i) < 0.0f && At.Z <= Half)
			{
				Middle += At;
				++Count;
			}
		}
		Middle /= FMath::Max(Count, 1);
		auto WithGuests = [&](int32 Seat, const FVector& At) { return TeamOf(Seat) < 0.0f && At.Z <= Half && FVector::DistSquared2D(At, Middle) < FMath::Square(950.0); };
		Guests = Choose(WithGuests, true, 6, 230.0);
		Guests += Choose(WithGuests, false, 5, 110.0);
	}
	// Single small ones, far apart, but none in the near stand: it lies before the match camera
	Single = Choose([&](int32 Seat, const FVector& At)
	{
		return TeamOf(Seat) > 0.0f && At.Y > -2800.0 && At.Z < Lowest + 1100.0
			&& !Picks.ContainsByPredicate([&](const FPick& P) { return FVector::DistSquared(P.At, At) < FMath::Square(1400.0); });
	}, false, 14, 1400.0);

	TArray<FTransform> Places;
	TArray<float> Numbers;
	for (const FPick& P : Picks)
	{
		float* Own = &Data[P.Seat * NumData];
		const int32 Side = Rng.RandRange(0, 2), Waving = P.bLarge ? Rng.RandRange(0, 2) : Rng.RandRange(5, 6), Still = P.bLarge ? (Side == 2 ? 8 : 3 + Side) : 7;		// places in CLIPS of crowd_flag_moves.py
		const int32 Clips = Waving * 16 + Still;
		Own[4] = -1.0f - Clips;		// he stays when others go home, and his material knows what he holds
		Places.Add(Seats[P.Seat]);
		for (const float Value : { Own[0], Own[1], static_cast<float>(Clips), P.Design + 0.02f + 0.96f * Rng.FRand(), P.bAway ? -1.0f : 1.0f, Own[2] })
		{
			Numbers.Add(Value);
		}
	}
	SupporterFlagsISM->ClearInstances();
	SupporterFlagsISM->AddInstances(Places, false, true);
	for (int32 i = 0; i < Places.Num(); ++i)
	{
		SupporterFlagsISM->SetCustomData(i, TArrayView<const float>(&Numbers[i * FM27SupporterFlags::NumData], FM27SupporterFlags::NumData), i == Places.Num() - 1);
	}
	SupporterFlagsISM->MarkRenderStateDirty();
	UE_LOG(LogFM27LiveBridge, Log, TEXT("[Flags] %d supporters' flags: %d in the home block %s, %d with the away fans near (%.0f, %.0f) m, %d single ones (%.0f ms)"), Places.Num(), Block,
		HomeEnd == 0 ? TEXT("(no place for one)") : (bBehind ? (HomeEnd < 0 ? TEXT("behind the goal at -X") : TEXT("behind the goal at +X")) : TEXT("beside the pitch")),
		Guests, Middle.X * 0.01, Middle.Y * 0.01, Single, 1000.0 * (FPlatformTime::Seconds() - Start));
}

void AFM27LiveBridgeActor::ClearSupporterFlags()
{
	if (IsValid(SupporterFlagsISM))
	{
		SupporterFlagsISM->ClearInstances();
		SupporterFlagsISM->SetVisibility(false, false);
		SupporterFlagsISM->MarkRenderStateDirty();
	}
}

/** The crest of one team as a picture with all its sizes, and on which of the two colours it can be seen better */
void AFM27LiveBridgeActor::DrawFlagCrest(int32 Side, int32 TeamId)
{
	using namespace FM27SupporterFlags;
	LoadClubNames();
	const FFM27ClubCrest* Crest = FindClubCrest(TeamId);
	const FLinearColor One = Side == 0 ? CrowdHomePrimary : CrowdAwayPrimary, Two = Second(One, Side == 0 ? CrowdHomeSecondary : CrowdAwaySecondary);
	FLinearColor Is(0.0f, 0.0f, 0.0f, 0.0f);
	if (Crest && Crest->Size.X > 0 && Crest->Size.Y > 0)
	{
		// Colours are weighed by how solid they are, or dark edges grow around the crest in the small sizes
		TArray<TArray<FLinearColor>> Sizes;
		Sizes.AddDefaulted_GetRef().Init(FLinearColor(0, 0, 0, 0), CrestSize * CrestSize);
		const double Step = static_cast<double>(FMath::Max(Crest->Size.X, Crest->Size.Y)) / (CrestSize - 8);
		double OnOne = 0.0, OnTwo = 0.0, Solid = 0.0;
		for (int32 y = 0; y < CrestSize; ++y)
		{
			for (int32 x = 0; x < CrestSize; ++x)
			{
				const double Px = (x + 0.5 - CrestSize * 0.5) * Step + Crest->Size.X * 0.5, Py = (y + 0.5 - CrestSize * 0.5) * Step + Crest->Size.Y * 0.5;
				FLinearColor Sum(0, 0, 0, 0);
				const int32 Fine = FMath::Clamp(FMath::CeilToInt32(Step), 1, 6);
				for (int32 k = 0; k < Fine * Fine; ++k)
				{
					const int32 Sx = FMath::FloorToInt32(Px + ((k % Fine + 0.5) / Fine - 0.5) * Step), Sy = FMath::FloorToInt32(Py + ((k / Fine + 0.5) / Fine - 0.5) * Step);
					if (Sx >= 0 && Sy >= 0 && Sx < Crest->Size.X && Sy < Crest->Size.Y)
					{
						const FLinearColor C(Crest->Pixels[Sy * Crest->Size.X + Sx]);
						Sum += FLinearColor(C.R * C.A, C.G * C.A, C.B * C.A, C.A);
					}
				}
				Sum = Sum * (1.0f / (Fine * Fine));
				Sizes[0][y * CrestSize + x] = Sum;
				if (Sum.A > 0.5f)
				{
					const FLinearColor C = Sum * (1.0f / Sum.A);
					auto Apart = [&C](const FLinearColor& F) { return FMath::Abs(Brightness(C) - Brightness(F)) + 0.35f * (FMath::Abs(C.R - F.R) + FMath::Abs(C.G - F.G) + FMath::Abs(C.B - F.B)); };
					OnOne += Apart(One);
					OnTwo += Apart(Two);
					Solid += 1.0;
				}
			}
		}
		if (Solid > 200.0)
		{
			Is = FLinearColor(1.0f, OnTwo > OnOne ? 1.0f : 0.0f, 0.0f, 0.0f);
			UTexture2D* Picture = UTexture2D::CreateTransient(CrestSize, CrestSize, PF_B8G8R8A8);
			Picture->SRGB = true;
			Picture->Filter = TF_Trilinear;
			Picture->AddressX = Picture->AddressY = TA_Clamp;
			Picture->NeverStream = true;
			FTexturePlatformData* Data = Picture->GetPlatformData();
			for (int32 Size = CrestSize, m = 0; Size >= 4; Size /= 2, ++m)
			{
				if (m > 0)
				{
					Data->Mips.Add(new FTexture2DMipMap(Size, Size, 1));
					TArray<FLinearColor> Next;
					Next.SetNumUninitialized(Size * Size);
					const TArray<FLinearColor>& Last = Sizes.Last();
					for (int32 i = 0; i < Next.Num(); ++i)
					{
						const int32 a = (i / Size) * 2 * Size * 2 + (i % Size) * 2;
						Next[i] = (Last[a] + Last[a + 1] + Last[a + 2 * Size] + Last[a + 2 * Size + 1]) * 0.25f;
					}
					Sizes.Add(MoveTemp(Next));
				}
				TArray<FColor> Bytes;
				Bytes.SetNumUninitialized(Size * Size);
				for (int32 i = 0; i < Bytes.Num(); ++i)
				{
					const FLinearColor& C = Sizes.Last()[i];
					Bytes[i] = (C.A > 0.004f ? FLinearColor(C.R / C.A, C.G / C.A, C.B / C.A, C.A) : FLinearColor(0, 0, 0, 0)).ToFColor(true);
				}
				FTexture2DMipMap& Mip = Data->Mips[m];
				Mip.BulkData.Lock(LOCK_READ_WRITE);
				FMemory::Memcpy(Mip.BulkData.Realloc(Bytes.Num() * sizeof(FColor)), Bytes.GetData(), Bytes.Num() * sizeof(FColor));
				Mip.BulkData.Unlock();
			}
			Picture->UpdateResource();
			TObjectPtr<UTexture2D>& Known = Side == 0 ? FlagCrestHome : FlagCrestAway;
			if (IsValid(Known))
			{
				Known->ReleaseResource();
			}
			Known = Picture;
			SupporterFlagsMid->SetTextureParameterValue(Side == 0 ? TEXT("HomeCrest") : TEXT("AwayCrest"), Picture);
		}
	}
	SupporterFlagsMid->SetVectorParameterValue(Side == 0 ? TEXT("HomeCrestIs") : TEXT("AwayCrestIs"), Is);
	UE_LOG(LogFM27LiveBridge, Log, TEXT("[Flags] crest of team %d: %s"), TeamId, Is.R > 0.5f ? (Is.G > 0.5f ? TEXT("on the second colour") : TEXT("on the first colour")) : TEXT("none, patterns only"));
}

/** With every picture: which flags are shown, and the numbers of the fans for them. The plain fans (bPeople false) cannot hold any, they keep the plain flags. */
void AFM27LiveBridgeActor::UpdateSupporterFlags(bool bPeople)
{
	const bool bPlaced = (CrowdTendencyFlagsMask & (4 | 128 | 256)) != 0 && IsValid(SupporterFlagsISM) && IsValid(SupporterFlagsMid) && IsValid(CrowdSpectatorMid) && SupporterFlagsISM->GetInstanceCount() > 0;
	// Until their shaders are there Unreal would draw grey dummies. The plain flags stay that long
	static TWeakObjectPtr<UMaterialInterface> Asked, Ready;
	if (bPlaced && Ready != SupporterFlagsBaseMaterial)
	{
		if (SupporterFlagsBaseMaterial->IsComplete())
		{
			Ready = SupporterFlagsBaseMaterial;
		}
		else if (Asked != SupporterFlagsBaseMaterial)
		{
			SupporterFlagsBaseMaterial->CacheShaders(EMaterialShaderPrecompileMode::Background);
			Asked = SupporterFlagsBaseMaterial;
		}
	}
	const bool bShow = bPlaced && bPeople && Ready == SupporterFlagsBaseMaterial && CVarFM27StandFlags.GetValueOnGameThread() != 0;
	if (IsValid(CrowdPeopleMid))
	{
		CrowdPeopleMid->SetScalarParameterValue(TEXT("HoldFlags"), bShow ? 1.0f : 0.0f);
	}
	if (IsValid(CrowdFlagISM) && CrowdFlagISM->IsVisible() != (SpawnedCrowdFlagCount > 0 && !bShow))
	{
		CrowdFlagISM->SetVisibility(SpawnedCrowdFlagCount > 0 && !bShow, false);
	}
	if (IsValid(SupporterFlagsISM) && SupporterFlagsISM->IsVisible() != bShow)
	{
		SupporterFlagsISM->SetVisibility(bShow, false);
	}
	if (!bShow)
	{
		return;
	}
	const FLinearColor Colors[] = { CrowdHomePrimary, FM27SupporterFlags::Second(CrowdHomePrimary, CrowdHomeSecondary), CrowdAwayPrimary, FM27SupporterFlags::Second(CrowdAwayPrimary, CrowdAwaySecondary) };
	const FIntPoint Teams(BoardHomeTeamId, BoardAwayTeamId);
	const uint32 Look = HashCombine(HashCombine(GetTypeHash(Colors[0]), GetTypeHash(Colors[1])), HashCombine(HashCombine(GetTypeHash(Colors[2]), GetTypeHash(Colors[3])), GetTypeHash(Teams)));
	if (Look != FlagLook)
	{
		FlagLook = Look;
		static const FName Names[] = { TEXT("HomePrimaryColor"), TEXT("HomeSecondaryColor"), TEXT("AwayPrimaryColor"), TEXT("AwaySecondaryColor") };
		for (int32 i = 0; i < 4; ++i)
		{
			SupporterFlagsMid->SetVectorParameterValue(Names[i], Colors[i]);
		}
		DrawFlagCrest(0, Teams.X);
		DrawFlagCrest(1, Teams.Y);
	}
	float Last = 0.0f, Now = 0.0f;
	SupporterFlagsMid->GetScalarParameterValue(TEXT("CrowdTime"), Last);
	CrowdSpectatorMid->GetScalarParameterValue(TEXT("CrowdTime"), Now);
	SupporterFlagsMid->SetScalarParameterValue(TEXT("CrowdTimeLast"), FMath::Abs(Now - Last) < 0.2f ? Last : Now);
	for (const TCHAR* Name : { TEXT("CrowdTime"), TEXT("HomeEnergy"), TEXT("AwayEnergy") })
	{
		float Value = 0.0f;
		if (CrowdSpectatorMid->GetScalarParameterValue(Name, Value))
		{
			SupporterFlagsMid->SetScalarParameterValue(Name, Value);
		}
	}
}
