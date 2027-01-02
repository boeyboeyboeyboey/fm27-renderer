// The tape of the last half minute, and the state of the replay that plays it. The tape holds what was drawn: the finished poses, the ball
// and the shape of the goal nets. So a replay cannot change the match, and it can run backwards and slowly.
#pragma once

#include "CoreMinimal.h"
#include "Engine/Font.h"
#include "Engine/Scene.h"
#include "FM27GoalNetSim.h"
#include "FM27LiveBridgeActor.h"
#include "UObject/StrongObjectPtr.h"

/** The latest things of a kind, each with a time (Sec). The oldest make room, their memory is used again. */
template <typename T>
struct TFM27Ring
{
	TArray<T> Items;
	int32 First = 0;
	int32 Count = 0;

	void Init(int32 Capacity)
	{
		Items.SetNum(Capacity);
		First = 0;
		Count = 0;
	}
	const T& operator[](int32 i) const { return Items[(First + i) % Items.Num()]; }
	const T& Last() const { return (*this)[Count - 1]; }
	T& Push()
	{
		if (Count == Items.Num())
		{
			First = (First + 1) % Items.Num();
		}
		else
		{
			++Count;
		}
		return Items[(First + Count - 1) % Items.Num()];
	}
	/** Keeps the last one before Sec: it still counts at Sec */
	void DropBefore(double Sec)
	{
		while (Count > 2 && (*this)[1].Sec < Sec)
		{
			First = (First + 1) % Items.Num();
			--Count;
		}
	}
	/** The last one at or before Sec, the first one if all are later, INDEX_NONE without any */
	int32 Find(double Sec) const
	{
		int32 Low = 0;
		int32 High = Count - 1;
		while (Low < High)
		{
			const int32 Middle = (Low + High + 1) / 2;
			if ((*this)[Middle].Sec <= Sec)
			{
				Low = Middle;
			}
			else
			{
				High = Middle - 1;
			}
		}
		return Count > 0 ? Low : INDEX_NONE;
	}
};

/** What stands and board show: without it the fans would cheer before the goal falls in the replay */
struct FFM27Stands
{
	bool      bGoal = false;
	int32     Event = 0;
	int32     Side = 0;
	float     EventSec = 0.0f;
	FIntPoint Moods = FIntPoint::ZeroValue;
	FIntPoint MoodsFrom = FIntPoint::ZeroValue;
	float     Ramp = 1.0f;
	float     RampSec = 1.0f;
	int32     Home = 0;
	int32     Away = 0;
	int32     Minute = 0;
	int32     Second = 0;
	int32     Added = 0;
	int32     Break = 0;			// the board's picture for half-time or full time
};

/** What the photo mode has been set to */
struct FFM27Photo
{
	bool   bOn = false;
	int32  Setting = 0;
	int32  Stop = 2;				// f/2.8
	int32  Filter = 0;
	double FocusCm = 0.0;			// 0 = by itself
	double ShownFocusCm = 0.0;
	FVector FocusPoint = FVector::ZeroVector;
	float  RollDeg = 0.0f;
	float  Vignette = 0.0f;			// percent
	float  Contrast = 0.0f;
	float  Highlights = 0.0f;
	float  Exposure = 0.0f;
	float  Value = 0.0f;			// the key for more (1) or less (-1) is held
	double HeldSec = 0.0;
	double NextStepSec = 0.0;
	int32  SaveIn = 0;				// pictures until the bar is back
	FString File;
	FString Message;
	double MessageUntilSec = 0.0;
	FPostProcessSettings LivePost;	// the camera's own
	float  LiveMaxStop = 22.0f;
	float  LiveStop = 2.8f;
};

struct FFM27Replay
{
	enum class ECam : uint8 { Orbit, Free, Match };

	struct FPerson
	{
		FQuat4f   Local[FM27_MANNY_BODY_BONE_COUNT];
		FQuat4f   Rot;
		FVector3f Pelvis;	// the only bone that also moves, the others only turn
		FVector3f Root;
		float     Scale;
		uint8     Index;
		bool      bFemale;
	};
	struct FFrame
	{
		double Sec = 0.0;		// on the tape: match time without the parts nobody saw
		bool   bCut = false;	// the match jumped to here
		bool   bGoal = false;
		bool   bCamera = false;
		int32  Minute = 0;
		int32  Second = 0;
		FFM27Stands Stands;
		TArray<FPerson> People;
		FFM27CameraState Camera{};	// FM27's own
	};
	struct FBall
	{
		double    Sec = 0.0;
		FQuat4f   Rot = FQuat4f::Identity;
		FVector3f Pos = FVector3f::ZeroVector;
		float     Hold = 0.0f;	// how firmly Holder has it in both hands
		int32     Holder = INDEX_NONE;
		bool      bShown = false;
		bool      bCut = false;
	};
	struct FNet
	{
		double Sec = 0.0;
		bool   bMoves = false;	// if not, this shape lasts until the next one
		FM27GoalNet::FPoint Corner[2];
		TArray<uint16> Shape;	// half floats
	};

	// The tape
	TFM27Ring<FFrame> Frames;
	TFM27Ring<FBall>  Balls;
	TFM27Ring<FNet>   Nets[2];
	FVector3f LocalPos[FM27_MAX_ENTITIES][FM27_MANNY_BODY_BONE_COUNT];
	double FromSec = 0.0;		// tape time of the two match frames the picture lies between
	double ToSec = 0.0;
	bool   bToCut = true;
	bool   bGap = true;			// something is missing before the next frame
	bool   bBallCut = true;
	bool   bNetRests[2] = { false, false };
	int32  Goals = -1;

	// Playing it
	double Sec = 0.0;
	double StartSec = 0.0;		// where this replay began
	double StepSec = 0.0;		// how far this picture goes on, or back
	double NextStepSec = 0.0;	// what keys and clock have asked for since the last picture
	bool   bNextJump = false;
	double ClothSec = 0.0;		// only ever forwards, for the corner flags
	bool   bJump = false;		// this picture does not go on from the last one
	bool   bPlays = false;
	int32  Speed = 3;
	float  Wind = 0.0f;			// the key for back (-1) or forwards (1) is held
	double WindSec = 0.0;		// for how long
	bool   bWindFast = false;
	bool   bBar = true;
	int32  FrameA = INDEX_NONE;	// the two frames in Prev and Curr
	int32  FrameB = INDEX_NONE;
	TArray<FFM27InterpPose> Prev;
	TArray<FFM27InterpPose> Curr;
	double Alpha = 0.0;
	int32  ShownNet[2] = { INDEX_NONE, INDEX_NONE };
	FVector BallPosCm = FVector::ZeroVector;
	bool   bLiveHidden[FM27_MAX_ENTITIES] = {};
	bool   bLiveBallHidden = false;
	TUniquePtr<FFM27FrameSlot> Slot;	// no match in it, only FM27's camera

	// Its camera
	ECam   Cam = ECam::Orbit;
	bool   bCamFresh = true;	// starts from a new place
	int32  Target = INDEX_NONE;	// INDEX_NONE = the ball
	double YawDeg = 0.0;		// from the target to the camera
	double UpDeg = 8.0;
	double AwayCm = 900.0;
	FVector LookCm = FVector::ZeroVector;
	float  FocalMm = 50.0f;
	FVector Move = FVector::ZeroVector;		// forwards, right, up: keys, eased
	FVector Keys = FVector::ZeroVector;
	FVector2D Mouse = FVector2D::ZeroVector;	// degrees since the last picture
	float  Wheel = 0.0f;
	bool   bFast = false;

	// The match camera waits here
	int32    LiveCameraMode = 0;
	FVector  LiveFreeLoc = FVector::ZeroVector;
	FRotator LiveFreeRot = FRotator::ZeroRotator;
	float    LiveFreeFocal = 35.0f;

	FFM27Photo Photo;
	TStrongObjectPtr<UFont> Font;
};

namespace FM27Bridge_Replay
{
	constexpr double TapeSec = 30.0;
	constexpr double Speeds[] = { 0.1, 0.25, 0.5, 1.0, 2.0 };
	constexpr int32  NormalSpeed = 3;
}
