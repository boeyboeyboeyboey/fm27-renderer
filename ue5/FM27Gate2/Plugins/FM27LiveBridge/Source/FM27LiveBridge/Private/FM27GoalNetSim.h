#pragma once

#include <vector>

// One goal net as knots joined by cords. Every square of the netting has its own four knots. A cord can hang loose but not get longer.
// No engine types in here, so the net can be tested without the engine (net_test.cpp in the harness folder).
// Centimetres and seconds. X goes from the goal line out of the pitch, Y along the goal line, Z up.
namespace FM27GoalNet
{
	constexpr int CellsAcross = 61;
	constexpr int CellsDeep = 17;
	constexpr int CellsHigh = 20;
	constexpr float FrontCm = 5.0f;			// back of the posts and the bar
	constexpr float BackCm = 200.0f;		// FM27's own net is 2.0 m deep, 7.44 m wide
	constexpr float HalfWidthCm = 372.0f;
	constexpr float TopCm = 246.0f;
	constexpr float BallRadiusCm = 11.0f;

	// The shape goes to the material as a picture with one pixel per knot: the sheet over the top and down the back, below it the two sides.
	constexpr int SheetCols = CellsAcross + 1;
	constexpr int SheetRows = CellsDeep + CellsHigh + 1;
	constexpr int SideCols = CellsDeep + 1;
	constexpr int SideRows = CellsHigh + 1;
	constexpr int PictureWidth = 64;
	constexpr int PictureHeight = SheetRows + SideRows;

	struct FPoint
	{
		float X = 0.0f;
		float Y = 0.0f;
		float Z = 0.0f;
	};

	// A part of a player's body between two joints
	struct FLimb
	{
		FPoint A;
		FPoint B;
		float RadiusCm = 10.0f;
		int Id = 0;		// the same from frame to frame
	};

	// Three places of the ball, Before and After seconds apart. True if it would have flown on past a post or the bar but came back from it.
	// When: seconds after the second place.
	bool FindFrameHit(const FPoint& A, const FPoint& B, const FPoint& C, float Before, float After, FPoint& Where, float& When, bool& bBar);

	class FNet
	{
	public:
		FNet();

		// Hangs the net from the goal and from its two upper back corners, which the cords of the poles hold. Takes about 60 ms.
		void Hang();
		// Hanging still, with the ball where it is now
		void Reset();
		// Moves on by Dt seconds of match time, in which the ball goes in a straight line to Ball. False when nothing moved.
		bool Step(float Dt, const FPoint& Ball, const FLimb* Limbs, int NumLimbs);
		// The ball hit the post or the bar at Where
		void Shake(const FPoint& Where, const FPoint& BallVelocity);

		// Four numbers per pixel: how far each knot is from RestOfMesh, and how much the wind can move it (0 to 1)
		void WriteOffsets(float* Out) const;
		// Where the mesh has the knot of a pixel, the net as a plain box. False for pixels without a knot.
		static bool RestOfMesh(int PixelX, int PixelY, FPoint& Out);
		FPoint Corner(bool bLeft) const;	// upper back corner, where the cord of the pole pulls

		bool IsMoving() const { return State != EState::Still; }
		// For tests: smallest distance from the centre of the ball to the net, and whether the ball is behind the netting
		float BallGapCm() const;
		bool IsBallInside() const { return bBallInside; }
		bool IsBallLetThrough() const { return bLetThrough; }
		float LargestOffsetCm() const;	// from hanging still

	private:
		// Knots of one piece of netting. Even columns of a row come first, then the odd ones, so neighbours can be worked on four at a time.
		struct FSheet
		{
			void Make(int InRows, int InCols);
			int At(int Row, int Col) const { return Row * Stride + ((Col & 1) ? Half : 0) + (Col >> 1); }
			FPoint Get(int I) const { return { X[I], Y[I], Z[I] }; }

			int Rows = 0;
			int Cols = 0;
			int Half = 0;
			int Stride = 0;
			std::vector<float> X, Y, Z;				// now
			std::vector<float> PX, PY, PZ;			// one small step ago
			std::vector<float> VX, VY, VZ;			// speed
			std::vector<float> HX, HY, HZ;			// hanging still
			std::vector<float> Free;				// 1 = can move, 0 = fixed to the goal
			std::vector<FPoint> Out;				// direction out of the goal
			std::vector<float> LenDown, LenAcross;	// cord to the next row, to the next column
		};

		static FPoint BoxPoint(int Sheet, int Row, int Col);
		bool IsTouched(const FPoint& From, const FPoint& To, const FLimb* Limbs, int NumLimbs) const;
		void Swing(float Dt, const FPoint& From, const FPoint& Ball, const FLimb* Limbs, int NumLimbs);
		void GoHome(float Dt);
		void ComeToRest();
		void SmallStep(float H, const FPoint& BallFrom, const FPoint& BallTo, const FLimb* Limbs, int NumLimbs, float LimbT, float Drag);
		void PullCords(FSheet& S);
		void JoinSheets();
		void TightenRopes();
		bool PushByBall(const FPoint& C, const FPoint& Moved);
		void PushByLimbs(const FLimb* Limbs, int NumLimbs, float T);
		void FollowBall(const FPoint& From, const FPoint& To);
		static bool InBox(const FPoint& P, float Margin);
		void MeasureParts();
		void SeatBall(const FPoint& Ball);

		FSheet Sheets[3];	// top and back, side at -Y, side at +Y

		// Top, back and the two sides with the box around each, so that players who are not at the netting cost nothing
		struct FPart
		{
			int Sheet, First, Last;
			FPoint Min, Max;
			bool Meets(const FPoint& A, const FPoint& B, float R) const;
		};
		FPart Parts[4];
		FPoint LastBall;
		bool bHasBall = false;
		bool bBallInside = false;
		FPoint CameFrom{ 0.0f, 0.0f, 1.0f };	// for a ball outside: the side of the net it is on
		bool bLetThrough = false;	// the ball went further than any net gives way
		enum class EState { Still, Moving, Homing };
		EState State = EState::Still;
		std::vector<FLimb> LastLimbs;
		std::vector<FLimb> NearLimbs;
		bool bPlayerPushes = false;
		float BallRestsSec = 0.0f;
		bool bBackwards = false;
		float QuietSec = 0.0f;
		float SinceTouchSec = 0.0f;
	};
}
