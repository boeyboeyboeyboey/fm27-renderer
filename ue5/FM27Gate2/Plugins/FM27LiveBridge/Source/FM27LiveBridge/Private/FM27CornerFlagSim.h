#pragma once

#include "FM27GoalNetSim.h"

// One corner flag: a springy pole in a socket with a piece of cloth on it. The ball and players bend it, a hard hit takes it out of the
// socket and it lies on the grass. The same cloth also hangs on the stick in an assistant referee's hand. No engine types in here, so it can be tested without the engine (flag_test.cpp in the harness folder).
// Centimetres and seconds, seen from the socket in the grass (a flag in a hand: from the centre spot), Z up.
namespace FM27CornerFlag
{
	using FM27GoalNet::FLimb;
	using FM27GoalNet::FPoint;

	constexpr float PoleCm = 151.0f;		// FM27's own flag is 1.51 m high, its cloth 48 cm long
	constexpr float PoleRadiusCm = 2.2f;		// middle of eight measured match photos: 4.4 cm thick
	constexpr float ClothLongCm = 48.0f;
	constexpr float ClothHighCm = 42.0f;		// the same photos: along the pole
	constexpr float SleeveCm = 1.5f;			// of the pole above the cloth
	constexpr int PoleRings = 12;
	constexpr int PoleSides = 6;
	constexpr int ClothCols = 11;
	constexpr int ClothRows = 8;
	constexpr int NumPolePoints = PoleRings * PoleSides;
	constexpr int NumPoints = NumPolePoints + ClothCols * ClothRows;	// the points of the mesh, first the pole ring by ring, then the cloth row by row

	class FFlag
	{
	public:
		struct FSize
		{
			float Pole = PoleCm;
			float PoleRadius = PoleRadiusCm;
			float ClothLong = ClothLongCm;
			float ClothHigh = ClothHighCm;
			float Weave = 1.0f;				// how much the cloth keeps its corners, less = it hangs in folds from a slanted stick
			float GripLong = 0.0f;			// the lowest part of the pole is thicker
			float GripRadius = 0.0f;
		};
		explicit FFlag(float InPhase = 0.0f, const FSize& InSize = FSize());

		// How much the cloth is worth: nobody sees it, it is small in the picture, it is close
		enum class ELook { Unseen, Small, Close };

		// Upright in the socket. The first time and after a pole was out, the cloth starts afresh as this wind (cm/s) holds it, about 2 ms.
		void StandUp(const FPoint& Wind);
		// Moves on by Dt seconds of match time, in which the ball goes in a straight line to Ball. Cloth nobody sees waits.
		void Step(float Dt, ELook Look, const FPoint& Wind, const FPoint* Ball, const FLimb* Limbs, int NumLimbs);
		// Instead of StandUp and Step, for a flag in somebody's hand: Dt seconds later the stick goes from Foot to Top. Its cloth stays outside the limbs.
		// bCut: it was not moved there, it is there now.
		void StepHeld(float Dt, bool bCut, ELook Look, const FPoint& Foot, const FPoint& Top, const FPoint& Wind, const FLimb* Limbs, int NumLimbs);
		// A push at this height with this speed
		void Hit(const FPoint& Velocity, float HeightCm);

		bool IsOut() const { return bOut; }		// out of the socket
		float LeanCm() const;					// how far the top of the pole is from its place over the socket
		FPoint OnPole(float AlongCm) const;		// from the foot
		FPoint OnCloth(int Row, int Col) const { return P[Row * ClothCols + Col]; }

		// Where the mesh has a point: upright, the cloth flat along X
		static FPoint RestOfMesh(int Index);
		// Four numbers per point: how far it is from RestOfMesh, seen from Origin, and the direction it faces
		void WriteShape(float* Offsets, float* Normals, const FPoint& Origin = FPoint()) const;

	private:
		void PoleStep(float H, const FPoint& Wind);
		void Push(const FPoint& From, const FPoint& Moved, float H, float RadiusCm, float KnockSpeed);
		void HangCloth(const FPoint& Wind);
		void ClothStep(float H, const FPoint& Wind, const FPoint* Ball, int Rounds);
		void KnockOut();
		void KeepOutside(const FLimb* Limbs, const FLimb* LimbsBefore, int NumLimbs, float Part, float PartBefore);
		FPoint AirAt(const FPoint& Where, const FPoint& Wind) const;

		FSize Size;
		float AcrossCm;								// from thread to thread away from the pole
		float DownCm;								// and along it
		float ClothTopCm;
		float LeanX = 0.0f, LeanY = 0.0f;			// radians at the top
		float LeanVX = 0.0f, LeanVY = 0.0f;
		float OwedSec = 0.0f;						// match time too short for a step of its own
		float PoleH = 1.0f / 240.0f;				// seconds between EndBefore and End
		float ClothH = 1.0f / 120.0f;				// seconds between Before and P
		bool bHung = false;
		bool bOut = false;
		bool bLies = false;
		float QuietSec = 0.0f;
		FPoint End[2], EndBefore[2];				// foot and top of a pole that is out
		FPoint P[ClothCols * ClothRows], Before[ClothCols * ClothRows];
		std::vector<FLimb> LastLimbs;
		FPoint LastBall;
		bool bHasBall = false;
		float Time = 0.0f;
		float Phase = 0.0f;
	};
}
