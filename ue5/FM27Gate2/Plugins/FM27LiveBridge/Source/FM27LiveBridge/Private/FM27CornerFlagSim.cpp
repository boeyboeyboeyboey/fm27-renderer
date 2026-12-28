#include "FM27CornerFlagSim.h"

#include <algorithm>
#include <cmath>

namespace FM27CornerFlag
{
	namespace
	{
		constexpr float Gravity = 981.0f;
		constexpr float PoleStepSec = 1.0f / 240.0f;	// the cloth takes every second one
		constexpr float MaxStepSec = 0.25f;
		constexpr float MinStepSec = 0.002f;
		constexpr int RoundsClose = 6;
		constexpr int RoundsSmall = 3;
		constexpr float SwingsPerSec = 2.6f;			// of a pole that was bent and let go
		constexpr float SwingLoss = 0.11f;
		constexpr float LeanOut = 1.15f;				// radians, further than this pulls it out of the socket
		constexpr float LeanSoft = 0.95f;				// as far as anything goes that is too slow to take it out
		constexpr float LeanVSoft = 14.0f;				// radians per second, swings to just under that
		constexpr float LeanVMax = 45.0f;
		constexpr float BallKnock = 1800.0f;			// cm/s straight at the pole
		constexpr float TopFlies = 450.0f;				// cm/s of the top when it comes out
		constexpr float LimbKnock = 950.0f;
		constexpr float LiesCm = 5.0f;					// middle of a pole that lies on the grass, which is up to 3 cm high around the pitch
		constexpr float Grass = 1.8f;					// how hard it brakes a pole that slides
		constexpr float PushAside = 220.0f;				// cm/s that a pole on the grass gets from the ball or a foot
		constexpr float OutFastest = 520.0f;			// cm/s of either end of a pole that is out
		constexpr float CarryAlong = 600.0f;			// cm/s at most at which the ball pushes it in front of itself
		constexpr float ClothDrag = 0.045f;				// thin cloth, acceleration per (cm/s) squared
		constexpr float TwoPi = 6.2831853f;

		FPoint operator-(const FPoint& A, const FPoint& B) { return { A.X - B.X, A.Y - B.Y, A.Z - B.Z }; }
		FPoint operator+(const FPoint& A, const FPoint& B) { return { A.X + B.X, A.Y + B.Y, A.Z + B.Z }; }
		FPoint operator*(const FPoint& A, float S) { return { A.X * S, A.Y * S, A.Z * S }; }
		float Dot(const FPoint& A, const FPoint& B) { return A.X * B.X + A.Y * B.Y + A.Z * B.Z; }
		float Length(const FPoint& A) { return std::sqrt(Dot(A, A)); }
		FPoint Cross(const FPoint& A, const FPoint& B) { return { A.Y * B.Z - A.Z * B.Y, A.Z * B.X - A.X * B.Z, A.X * B.Y - A.Y * B.X }; }
		FPoint Unit(const FPoint& A, const FPoint& Else) { const float L = Length(A); return L > 1.0e-4f ? A * (1.0f / L) : Else; }

		// How far a point this far up the pole moves per radian of lean
		float Reach(float S) { return S * (0.45f + 0.275f * S / PoleCm); }
	}

	FFlag::FFlag(float InPhase, const FSize& InSize)
		: Size(InSize), AcrossCm(InSize.ClothLong / (ClothCols - 1)), DownCm(InSize.ClothHigh / (ClothRows - 1)), ClothTopCm(InSize.Pole - SleeveCm), Phase(InPhase)
	{
		HangCloth({});
	}

	void FFlag::StandUp(const FPoint& Wind)
	{
		const bool bHang = bOut || !bHung;
		LeanX = LeanY = LeanVX = LeanVY = 0.0f;
		bOut = bLies = bHasBall = false;
		QuietSec = OwedSec = 0.0f;
		LastLimbs.clear();
		if (bHang)
		{
			HangCloth(Wind);
		}
	}

	void FFlag::HangCloth(const FPoint& Wind)
	{
		ClothH = 2.0f * PoleStepSec;
		bHung = Dot(Wind, Wind) > 0.0f;
		const FPoint Away = Unit({ Wind.X, Wind.Y, 0.0f }, { 1.0f, 0.0f, 0.0f });
		for (int r = 0; r < ClothRows; ++r)
		{
			for (int c = 0; c < ClothCols; ++c)
			{
				P[r * ClothCols + c] = Before[r * ClothCols + c] = OnPole(ClothTopCm - r * DownCm) + Away * (c * AcrossCm * 0.9f)
					+ FPoint{ -Away.Y, Away.X, 0.0f } * (2.0f * std::sin(0.9f * c + 0.5f * r + Phase));	// not quite flat, or it could not fold
			}
		}
		for (int i = 0; i < 60; ++i)
		{
			ClothStep(2.0f * PoleStepSec, Wind, nullptr, RoundsClose);
		}
	}

	FPoint FFlag::OnPole(float S) const
	{
		if (bOut)
		{
			return End[0] + (End[1] - End[0]) * (S / Size.Pole);
		}
		const float Lean = std::sqrt(LeanX * LeanX + LeanY * LeanY);
		if (Lean < 1.0e-4f)
		{
			return { 0.0f, 0.0f, S };
		}
		// It gives way at the socket and bends on the way up, and it keeps its length
		const float A0 = 0.45f * Lean;
		const float K = 0.55f * Lean / PoleCm;
		const float Out = (std::cos(A0) - std::cos(A0 + K * S)) / K;
		return { Out * LeanX / Lean, Out * LeanY / Lean, (std::sin(A0 + K * S) - std::sin(A0)) / K };
	}

	float FFlag::LeanCm() const
	{
		const FPoint Top = OnPole(PoleCm);
		return std::sqrt(Top.X * Top.X + Top.Y * Top.Y);
	}

	void FFlag::KnockOut()
	{
		const FPoint Foot = OnPole(0.0f);
		const FPoint Top = OnPole(PoleCm);
		const float R = Reach(PoleCm);
		const FPoint TopSpeed = { std::clamp(LeanVX * R, -TopFlies, TopFlies), std::clamp(LeanVY * R, -TopFlies, TopFlies), 0.0f };
		bOut = true;
		bLies = false;
		QuietSec = 0.0f;
		End[0] = Foot;
		End[1] = Foot + Unit(Top - Foot, { 0.0f, 0.0f, 1.0f }) * PoleCm;
		EndBefore[0] = End[0] - (TopSpeed * 0.35f + FPoint{ 0.0f, 0.0f, 160.0f }) * PoleH;
		EndBefore[1] = End[1] - TopSpeed * PoleH;
	}

	void FFlag::Hit(const FPoint& Velocity, float HeightCm)
	{
		const float R = Reach(std::clamp(HeightCm, 20.0f, PoleCm));
		const float Speed = std::sqrt(Velocity.X * Velocity.X + Velocity.Y * Velocity.Y);
		if (bOut || Speed < 1.0f)
		{
			return;
		}
		LeanVX = Velocity.X / R;
		LeanVY = Velocity.Y / R;
		const float Cut = std::min(1.0f, (Speed > BallKnock ? LeanVMax : LeanVSoft) / std::sqrt(LeanVX * LeanVX + LeanVY * LeanVY));
		LeanVX *= Cut;
		LeanVY *= Cut;
		if (Speed > BallKnock)
		{
			KnockOut();
		}
	}

	void FFlag::PoleStep(float H, const FPoint& Wind)
	{
		const float LastH = PoleH;
		PoleH = H;
		if (!bOut)
		{
			const float W = TwoPi * SwingsPerSec;
			const FPoint Air = AirAt({ 0.0f, 0.0f, PoleCm }, Wind);
			const float Lean = 2.2e-8f * Length(Air);	// the cloth pulls the pole a little: 2 cm at the top in a strong wind
			LeanVX += (-W * W * (LeanX - Lean * Air.X) - 2.0f * SwingLoss * W * LeanVX) * H;
			LeanVY += (-W * W * (LeanY - Lean * Air.Y) - 2.0f * SwingLoss * W * LeanVY) * H;
			LeanX += LeanVX * H;
			LeanY += LeanVY * H;
			if (LeanX * LeanX + LeanY * LeanY > LeanOut * LeanOut)
			{
				KnockOut();
			}
			return;
		}
		if (bLies)
		{
			return;
		}
		FPoint Speed[2];
		for (int i = 0; i < 2; ++i)
		{
			Speed[i] = (End[i] - EndBefore[i]) * (1.0f / LastH);
			const float Fast = Length(Speed[i]);
			Speed[i] = Speed[i] * std::min(1.0f, OutFastest / std::max(Fast, 1.0f));
			Speed[i].Z -= Gravity * H;
			EndBefore[i] = End[i];
			End[i] = End[i] + Speed[i] * H;
		}
		const FPoint Along = End[1] - End[0];
		const float L = std::max(Length(Along), 1.0f);
		const FPoint Fix = Along * (0.5f * (L - PoleCm) / L);
		End[0] = End[0] + Fix;
		End[1] = End[1] - Fix;
		float Fastest = 0.0f;
		for (int i = 0; i < 2; ++i)
		{
			if (End[i].Z < LiesCm)
			{
				const float Down = (End[i].Z - EndBefore[i].Z) / H;
				End[i].Z = LiesCm;
				EndBefore[i].Z = LiesCm + (Down < -60.0f ? 0.22f * Down * H : 0.0f);	// springs up a little from a hard landing
				// Grass brakes it
				const FPoint Slide = { End[i].X - EndBefore[i].X, End[i].Y - EndBefore[i].Y, 0.0f };
				const float Far = Length(Slide);
				const float Keep = Far > 1.0e-5f ? std::max(0.0f, 1.0f - Grass * Gravity * H * H / Far) : 0.0f;
				EndBefore[i].X = End[i].X - Slide.X * Keep;
				EndBefore[i].Y = End[i].Y - Slide.Y * Keep;
			}
			Fastest = std::max(Fastest, Length(End[i] - EndBefore[i]) / H);
		}
		const bool bDown = End[0].Z < LiesCm + 0.5f && End[1].Z < LiesCm + 0.5f;
		QuietSec = bDown && Fastest < 4.0f ? QuietSec + H : 0.0f;
		if (QuietSec > 0.3f)
		{
			bLies = true;
			EndBefore[0] = End[0];
			EndBefore[1] = End[1];
		}
	}

	/** Something round at From that moved by Moved in the last H seconds */
	void FFlag::Push(const FPoint& From, const FPoint& Moved, float H, float RadiusCm, float KnockSpeed)
	{
		const float Touch = RadiusCm + PoleRadiusCm;
		if (!bOut && From.X * From.X + From.Y * From.Y > (PoleCm + Touch) * (PoleCm + Touch))
		{
			return;
		}
		constexpr int Pieces = 8;
		float Nearest = 1.0e9f, S = 0.0f;
		FPoint Where;
		FPoint A = OnPole(0.0f);
		for (int k = 1; k <= Pieces; ++k)
		{
			const FPoint B = OnPole(PoleCm * k / Pieces);
			const FPoint AB = B - A;
			const float T = std::clamp(Dot(From - A, AB) / std::max(Dot(AB, AB), 1.0e-3f), 0.0f, 1.0f);
			const FPoint Q = A + AB * T;
			const float D = Length(Q - From);
			if (D < Nearest)
			{
				Nearest = D;
				Where = Q;
				S = PoleCm * (k - 1 + T) / Pieces;
			}
			A = B;
		}
		if (Nearest >= Touch)
		{
			return;
		}
		const FPoint Speed = Moved * (1.0f / H);
		if (!bOut)
		{
			const FPoint Flat = { Where.X - From.X, Where.Y - From.Y, 0.0f };
			FPoint N = Unit(Flat, Unit({ Moved.X, Moved.Y, 0.0f }, { 1.0f, 0.0f, 0.0f }));
			// How squarely it met the pole. In one small step a fast ball is well past the place where it first touched.
			const FPoint Ahead = Unit({ Moved.X, Moved.Y, 0.0f }, {});
			const float Beside = std::min(std::fabs(Flat.X * Ahead.Y - Flat.Y * Ahead.X) / Touch, 1.0f);
			const bool bHard = std::sqrt(Speed.X * Speed.X + Speed.Y * Speed.Y) * std::sqrt(1.0f - Beside * Beside) > KnockSpeed;
			const float Lean = std::sqrt(LeanX * LeanX + LeanY * LeanY);
			if (!bHard && Lean > 0.5f)
			{
				// Bent this far it slips off to the side it is on already
				const FPoint Aside = { -Moved.Y, Moved.X, 0.0f };
				N = Unit(N + Unit(Aside * (Dot(Aside, Flat) < 0.0f ? -1.0f : 1.0f), {}) * (3.0f * (Lean - 0.5f)), N);
			}
			const float R = std::max(Reach(S), 9.0f);
			const float Toward = Dot(Speed, N);
			const float Over = std::max(0.0f, Touch - Nearest) / R;
			LeanX += N.X * Over;
			LeanY += N.Y * Over;
			const float Now = LeanVX * N.X + LeanVY * N.Y;
			const float Want = std::min(Toward / R, bHard ? LeanVMax : LeanVSoft);
			if (Want > Now)
			{
				LeanVX += N.X * (Want - Now);
				LeanVY += N.Y * (Want - Now);
			}
			const float Far = std::sqrt(LeanX * LeanX + LeanY * LeanY);
			if (bHard)
			{
				KnockOut();
			}
			else
			{
				// No further than LeanSoft, also with the swing it takes along
				const float Keep = std::min(1.0f, LeanSoft / std::max(Far, 1.0e-3f));
				LeanX *= Keep;
				LeanY *= Keep;
				const float Left = std::max(0.0f, LeanSoft * LeanSoft - LeanX * LeanX - LeanY * LeanY);
				const float Swing = std::sqrt(LeanVX * LeanVX + LeanVY * LeanVY);
				const float Slower = std::min(1.0f, TwoPi * SwingsPerSec * std::sqrt(Left) / std::max(Swing, 1.0e-3f));
				LeanVX *= Slower;
				LeanVY *= Slower;
			}
			return;
		}
		// On the grass it can only be pushed aside
		FPoint N = Unit({ Where.X - From.X, Where.Y - From.Y, 0.0f }, { 0.0f, 0.0f, 0.0f });
		if (Where.Z - From.Z < -0.75f * Touch || Dot(Speed, N) <= 0.0f)
		{
			return;
		}
		const float T = S / PoleCm;
		const float Far = std::min(Touch - Nearest, CarryAlong * H) / ((1.0f - T) * (1.0f - T) + T * T);
		// It takes over the speed of what hits it, up to a limit, once
		const FPoint Went = (End[0] - EndBefore[0]) * (1.0f - T) + (End[1] - EndBefore[1]) * T;
		const float Faster = std::max(0.0f, std::min(Dot(Speed, N), PushAside) * H - Dot(Went, N));
		const float Still = Far - std::min(Far, Faster);
		End[0] = End[0] + N * (Far * (1.0f - T));
		End[1] = End[1] + N * (Far * T);
		EndBefore[0] = EndBefore[0] + N * (Still * (1.0f - T));
		EndBefore[1] = EndBefore[1] + N * (Still * T);
		bLies = false;
		QuietSec = 0.0f;
	}

	/** Wind with gusts that travel along with it, and with whirls from side to side that make the cloth flap */
	FPoint FFlag::AirAt(const FPoint& Where, const FPoint& Wind) const
	{
		const float Speed = std::sqrt(Wind.X * Wind.X + Wind.Y * Wind.Y);
		if (Speed < 20.0f)
		{
			return {};
		}
		const FPoint Dir = { Wind.X / Speed, Wind.Y / Speed, 0.0f };
		const float Gust = 0.85f + 0.25f * std::sin(Time * 1.1f + Phase) + 0.15f * std::sin(Time * 2.7f + 2.1f * Phase);
		const float Travel = (Where.X * Dir.X + Where.Y * Dir.Y - Time * Speed * 0.8f) * TwoPi / 75.0f;
		const float Side = 0.30f * std::sin(Travel + Phase + 0.025f * Where.Z) + 0.16f * std::sin(2.3f * Travel + 3.0f * Phase - 0.05f * Where.Z);
		const float Up = 0.10f * std::sin(1.4f * Travel + 5.0f * Phase);
		return { Speed * (Gust * Dir.X - Side * Dir.Y), Speed * (Gust * Dir.Y + Side * Dir.X), Speed * Up };
	}

	void FFlag::ClothStep(float H, const FPoint& Wind, const FPoint* Ball, int Rounds)
	{
		constexpr int Num = ClothCols * ClothRows;
		FPoint Move[Num];
		for (int r = 0; r < ClothRows; ++r)
		{
			for (int c = 1; c < ClothCols; ++c)
			{
				const int I = r * ClothCols + c;
				const FPoint Across = P[r * ClothCols + std::min(c + 1, ClothCols - 1)] - P[I - 1];
				const FPoint Down = P[std::min(r + 1, ClothRows - 1) * ClothCols + c] - P[std::max(r - 1, 0) * ClothCols + c];
				const FPoint N = Unit(Cross(Across, Down), { 0.0f, 0.0f, 0.0f });
				FPoint V = (P[I] - Before[I]) * (1.0f / ClothH);
				const FPoint Rel = AirAt(P[I], Wind) - V;
				const float Through = Dot(Rel, N);
				const float Dv = std::min(ClothDrag * std::fabs(Through) * H, 0.5f);
				V = V + N * (Through * Dv) + (Rel - N * Through) * std::min(0.004f * Length(Rel) * H, 0.2f);
				V = V * (1.0f - 4.0f * H);
				V.Z -= Gravity * H;
				const float Fast = Length(V);
				if (Fast > 2500.0f)
				{
					V = V * (2500.0f / Fast);
				}
				Move[I] = V * H;
			}
		}
		for (int r = 0; r < ClothRows; ++r)
		{
			const int I = r * ClothCols;
			Before[I] = P[I];
			P[I] = OnPole(ClothTopCm - r * DownCm);
			for (int c = 1; c < ClothCols; ++c)
			{
				Before[I + c] = P[I + c];
				P[I + c] = P[I + c] + Move[I + c];
			}
		}
		// Weave: does not get longer, folds easily, keeps its corners a little
		const auto Tie = [this](int A, int B, float Len, float Pull, float Stay)
		{
			const FPoint D = P[B] - P[A];
			const float L = std::max(Length(D), 1.0e-3f);
			const float Wa = A % ClothCols == 0 ? 0.0f : 1.0f;
			const float Wb = B % ClothCols == 0 ? 0.0f : 1.0f;
			if (Wa + Wb == 0.0f)
			{
				return;
			}
			const FPoint Fix = D * ((L - Len) / (L * (Wa + Wb)) * (L > Len ? Pull : Stay));
			P[A] = P[A] + Fix * Wa;
			P[B] = P[B] - Fix * Wb;
		};
		const float Diagonal = std::sqrt(AcrossCm * AcrossCm + DownCm * DownCm);
		ClothH = H;
		for (int Round = 0; Round < Rounds; ++Round)
		{
			const bool bCorners = (Round & 1) == 0;	// keeping its corners and not folding sharply matters less than not getting longer
			for (int k = 0; k < ClothRows; ++k)
			{
				const int r = Round & 1 ? ClothRows - 1 - k : k;	// up and down in turns, or the weight stretches one side
				for (int c = 0; c < ClothCols; ++c)
				{
					const int I = r * ClothCols + c;
					if (c + 1 < ClothCols) { Tie(I, I + 1, AcrossCm, 1.0f, 0.6f); }
					if (r + 1 < ClothRows) { Tie(I, I + ClothCols, DownCm, 1.0f, 0.6f); }
					if (bCorners && c + 1 < ClothCols && r + 1 < ClothRows)
					{
						Tie(I, I + ClothCols + 1, Diagonal, 0.5f * Size.Weave, 0.12f * Size.Weave);
						Tie(I + 1, I + ClothCols, Diagonal, 0.5f * Size.Weave, 0.12f * Size.Weave);
					}
					if (bCorners && c + 2 < ClothCols) { Tie(I, I + 2, 2.0f * AcrossCm, 0.0f, 0.1f); }
					if (bCorners && r + 2 < ClothRows) { Tie(I, I + 2 * ClothCols, 2.0f * DownCm, 0.0f, 0.1f); }
				}
			}
		}
		for (int I = 0; I < Num; ++I)
		{
			if (I % ClothCols == 0)
			{
				continue;
			}
			// No thread gets longer from the pole to here, which the few rounds above cannot promise
			const FPoint Tied = P[I - I % ClothCols];
			const FPoint FromPole = P[I] - Tied;
			const float Longest = (I % ClothCols) * AcrossCm * 1.01f;
			const float FarOff = Length(FromPole);
			if (FarOff > Longest)
			{
				P[I] = Tied + FromPole * (Longest / FarOff);
			}
			if (Ball)
			{
				const FPoint Off = P[I] - *Ball;
				const float D = Length(Off);
				if (D < FM27GoalNet::BallRadiusCm + 0.7f)
				{
					P[I] = *Ball + Unit(Off, { 0.0f, 0.0f, 1.0f }) * (FM27GoalNet::BallRadiusCm + 0.7f);
				}
			}
			if (P[I].Z < LiesCm)
			{
				P[I].Z = LiesCm;
				Before[I].X = P[I].X - (P[I].X - Before[I].X) * 0.5f;
				Before[I].Y = P[I].Y - (P[I].Y - Before[I].Y) * 0.5f;
				Before[I].Z = LiesCm;
			}
		}
	}

	void FFlag::Step(float Dt, ELook Look, const FPoint& Wind, const FPoint* Ball, const FLimb* Limbs, int NumLimbs)
	{
		OwedSec = std::min(OwedSec + Dt, MaxStepSec);
		if (OwedSec < MinStepSec && Dt > 0.0f)
		{
			return;	// a very slow replay: the ball and the limbs wait too, so nothing is skipped
		}
		Dt = Dt > 0.0f ? OwedSec : 0.0f;
		if (Dt > 0.0f)
		{
			OwedSec = 0.0f;
			const int Steps = 2 * std::max(1, static_cast<int>(std::ceil(Dt / (2.0f * PoleStepSec))));
			const float H = Dt / Steps;
			const FPoint From = Ball && bHasBall ? LastBall : Ball ? *Ball : FPoint();
			std::vector<FLimb> LimbFrom(Limbs, Limbs + NumLimbs);	// where each was in the picture before
			for (FLimb& L : LimbFrom)
			{
				for (const FLimb& Was : LastLimbs)
				{
					if (Was.Id == L.Id)
					{
						L = Was;
						break;
					}
				}
			}
			for (int i = 0; i < Steps; ++i)
			{
				Time += H;
				PoleStep(H, Wind);
				FPoint At;
				if (Ball)
				{
					const FPoint Go = (*Ball - From) * (1.0f / Steps);
					At = From + Go * (i + 1.0f);
					Push(At, Go, H, FM27GoalNet::BallRadiusCm, BallKnock);
				}
				for (int k = 0; k < NumLimbs; ++k)
				{
					// The nearest point of the limb to the middle of the pole's lower half is enough: legs are upright, slides are low
					const FLimb& L = Limbs[k];
					const FLimb& Was = LimbFrom[k];
					const float Part = (i + 1.0f) / Steps;
					const FPoint A = Was.A + (L.A - Was.A) * Part;
					const FPoint B = Was.B + (L.B - Was.B) * Part;
					const FPoint AB = B - A;
					const FPoint To = OnPole(std::clamp(0.5f * (A.Z + B.Z), 5.0f, PoleCm));
					const float T = std::clamp(Dot(To - A, AB) / std::max(Dot(AB, AB), 1.0e-3f), 0.0f, 1.0f);
					const FPoint GoA = (L.A - Was.A) * (1.0f / Steps);
					const FPoint GoB = (L.B - Was.B) * (1.0f / Steps);
					Push(A + AB * T, GoA + (GoB - GoA) * T, H, L.RadiusCm, LimbKnock);
				}
				if (Look != ELook::Unseen && (i & 1))
				{
					ClothStep(2.0f * H, Wind, Ball ? &At : nullptr, Look == ELook::Close ? RoundsClose : RoundsSmall);
				}
			}
		}
		LastLimbs.assign(Limbs, Limbs + NumLimbs);
		bHasBall = Ball != nullptr;
		if (Ball)
		{
			LastBall = *Ball;
		}
	}

	/** Cloth of a flag in a hand does not go through the legs beside it. In one step a running leg moves further than it is thick, so each point of the
	 *  cloth stays on the side of the leg where it was. */
	void FFlag::KeepOutside(const FLimb* Limbs, const FLimb* LimbsBefore, int NumLimbs, float Part, float PartBefore)
	{
		for (int k = 0; k < NumLimbs; ++k)
		{
			const FPoint GoA = Limbs[k].A - LimbsBefore[k].A;
			const FPoint GoB = Limbs[k].B - LimbsBefore[k].B;
			const FPoint A = LimbsBefore[k].A + GoA * Part;
			const FPoint B = LimbsBefore[k].B + GoB * Part;
			const FPoint WasA = LimbsBefore[k].A + GoA * PartBefore;
			const FPoint WasB = LimbsBefore[k].B + GoB * PartBefore;
			const auto FromLimb = [](const FPoint& Where, const FPoint& From, const FPoint& To)
			{
				const FPoint Along = To - From;
				return Where - (From + Along * std::clamp(Dot(Where - From, Along) / std::max(Dot(Along, Along), 1.0e-3f), 0.0f, 1.0f));
			};
			const float Clear = Limbs[k].RadiusCm + 0.7f;
			const float Reach = Clear + Length(GoA) + Length(GoB);
			for (int I = 0; I < ClothCols * ClothRows; ++I)
			{
				if (I % ClothCols == 0)
				{
					continue;
				}
				const FPoint Off = FromLimb(P[I], A, B);
				const float D = Length(Off);
				if (D > Reach)
				{
					continue;
				}
				const FPoint Side = Unit(FromLimb(Before[I], WasA, WasB), { 0.0f, 0.0f, 1.0f });
				const float Out = Dot(Off, Side);
				if (Out >= 0.0f && D >= Clear)
				{
					continue;
				}
				const FPoint To = P[I] + (Out < 0.0f ? Side * (Clear - Out) : Unit(Off, Side) * (Clear - D));	// Out < 0: the leg went past it
				// Cloth that would have to get longer slips around the leg instead
				if (Length(To - P[I - I % ClothCols]) < (I % ClothCols) * AcrossCm * 1.12f)
				{
					P[I] = To;
				}
			}
		}
	}

	void FFlag::StepHeld(float Dt, bool bCut, ELook Look, const FPoint& Foot, const FPoint& Top, const FPoint& Wind, const FLimb* Limbs, int NumLimbs)
	{
		const FPoint From[2] = { bCut ? Foot : End[0], bCut ? Top : End[1] };
		bOut = bLies = true;	// the stick is straight between its two ends and nothing else moves it
		const bool bUnseen = Look == ELook::Unseen;
		if (bCut || bUnseen || !bHung)
		{
			End[0] = Foot;
			End[1] = Top;
			OwedSec = 0.0f;
			if (!bUnseen)
			{
				HangCloth(Wind);
			}
			bHung = !bUnseen;		// nobody looks: it hangs afresh when somebody does again
			LastLimbs.assign(Limbs, Limbs + NumLimbs);
			return;
		}
		OwedSec = std::min(OwedSec + Dt, MaxStepSec);
		if (OwedSec < MinStepSec)
		{
			return;
		}
		const int Steps = std::max(1, static_cast<int>(std::ceil(OwedSec / (1.5f * PoleStepSec))));
		const float H = OwedSec / Steps;
		OwedSec = 0.0f;
		std::vector<FLimb> LimbFrom(Limbs, Limbs + NumLimbs);
		for (FLimb& L : LimbFrom)
		{
			for (const FLimb& Was : LastLimbs)
			{
				if (Was.Id == L.Id)
				{
					L = Was;
					break;
				}
			}
		}
		for (int i = 0; i < Steps; ++i)
		{
			const float Part = (i + 1.0f) / Steps;
			Time += H;
			End[0] = From[0] + (Foot - From[0]) * Part;
			End[1] = From[1] + (Top - From[1]) * Part;
			ClothStep(H, Wind, nullptr, Look == ELook::Close ? RoundsClose : RoundsSmall);
			KeepOutside(Limbs, LimbFrom.data(), NumLimbs, Part, Part - 1.0f / Steps);
		}
		LastLimbs.assign(Limbs, Limbs + NumLimbs);
	}

	FPoint FFlag::RestOfMesh(int Index)
	{
		if (Index < NumPolePoints)
		{
			const float A = TwoPi * (Index % PoleSides) / PoleSides;
			return { PoleRadiusCm * std::cos(A), PoleRadiusCm * std::sin(A), PoleCm * (Index / PoleSides) / (PoleRings - 1) };
		}
		Index -= NumPolePoints;
		return { (Index % ClothCols) * ClothLongCm / (ClothCols - 1), 0.0f, PoleCm - SleeveCm - (Index / ClothCols) * ClothHighCm / (ClothRows - 1) };
	}

	void FFlag::WriteShape(float* Offsets, float* Normals, const FPoint& Origin) const
	{
		const auto Put = [&](int I, const FPoint& Where, const FPoint& Faces)
		{
			const FPoint Off = Where - Origin - RestOfMesh(I);
			Offsets[4 * I] = Off.X; Offsets[4 * I + 1] = Off.Y; Offsets[4 * I + 2] = Off.Z; Offsets[4 * I + 3] = 1.0f;
			Normals[4 * I] = Faces.X; Normals[4 * I + 1] = Faces.Y; Normals[4 * I + 2] = Faces.Z; Normals[4 * I + 3] = 0.0f;
		};
		for (int Ring = 0; Ring < PoleRings; ++Ring)
		{
			const float S = Size.Pole * Ring / (PoleRings - 1);
			const FPoint C = OnPole(S);
			const FPoint Axis = Unit(OnPole(std::min(S + 2.0f, Size.Pole)) - OnPole(std::max(S - 2.0f, 0.0f)), { 0.0f, 0.0f, 1.0f });
			const FPoint Side = Unit(Cross({ 0.0f, 1.0f, 0.0f }, Axis), { 1.0f, 0.0f, 0.0f });
			const FPoint Other = Cross(Axis, Side);
			for (int k = 0; k < PoleSides; ++k)
			{
				const float A = TwoPi * k / PoleSides;
				const FPoint Out = Side * std::cos(A) + Other * std::sin(A);
				Put(Ring * PoleSides + k, C + Out * (S < Size.GripLong ? Size.GripRadius : Size.PoleRadius), Out);
			}
		}
		for (int r = 0; r < ClothRows; ++r)
		{
			for (int c = 0; c < ClothCols; ++c)
			{
				const FPoint Across = OnCloth(r, std::min(c + 1, ClothCols - 1)) - OnCloth(r, std::max(c - 1, 0));
				const FPoint Down = OnCloth(std::min(r + 1, ClothRows - 1), c) - OnCloth(std::max(r - 1, 0), c);
				Put(NumPolePoints + r * ClothCols + c, OnCloth(r, c), Unit(Cross(Down, Across), { 0.0f, 1.0f, 0.0f }));
			}
		}
	}
}
