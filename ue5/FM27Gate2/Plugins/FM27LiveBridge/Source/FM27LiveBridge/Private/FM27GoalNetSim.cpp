#include "FM27GoalNetSim.h"

#include <algorithm>
#include <cmath>
#include <cstring>
#include <xmmintrin.h>

namespace FM27GoalNet
{
	namespace
	{
		constexpr float Gravity = 981.0f;
		constexpr float StepSec = 1.0f / 240.0f;
		constexpr int MaxSteps = 128;
		constexpr float BallStepCm = 4.0f;		// the ball never moves further than this in one small step
		constexpr float CordCm = 0.6f;			// the net lies this far off the ball
		constexpr float BallGrip = 0.25f;		// how much of the ball's movement along the net takes the net with it
		constexpr float LooseAcross = 1.025f;	// longer than the straight way, so it hangs loose
		constexpr float LooseDeep = 1.022f;
		constexpr float LooseDown = 1.045f;
		constexpr float RopeLoose = 1.0008f;	// ropes along the upper edges
		constexpr float RopeFree = 0.25f;		// they are heavier than the netting
		constexpr float TopSpeed = 2500.0f;
		constexpr float Never = 1.0e9f;
		constexpr int ClipEvery = 3;			// knots from one clip on the goal to the next
		constexpr int PegEvery = 4;

		// Shortens every cord from A[i] to B[i] that is longer than Len[i]
		void PullPairs(float* AX, float* AY, float* AZ, float* BX, float* BY, float* BZ, const float* FreeA, const float* FreeB, const float* Len, int Num)
		{
			const __m128 Tiny = _mm_set1_ps(1.0e-6f);
			for (int i = 0; i < Num; i += 4)
			{
				__m128 ax = _mm_loadu_ps(AX + i), ay = _mm_loadu_ps(AY + i), az = _mm_loadu_ps(AZ + i);
				__m128 bx = _mm_loadu_ps(BX + i), by = _mm_loadu_ps(BY + i), bz = _mm_loadu_ps(BZ + i);
				const __m128 fa = _mm_loadu_ps(FreeA + i), fb = _mm_loadu_ps(FreeB + i);
				const __m128 dx = _mm_sub_ps(bx, ax), dy = _mm_sub_ps(by, ay), dz = _mm_sub_ps(bz, az);
				const __m128 d = _mm_sqrt_ps(_mm_add_ps(_mm_add_ps(_mm_mul_ps(dx, dx), _mm_mul_ps(dy, dy)), _mm_add_ps(_mm_mul_ps(dz, dz), Tiny)));
				const __m128 Over = _mm_max_ps(_mm_sub_ps(d, _mm_loadu_ps(Len + i)), _mm_setzero_ps());
				const __m128 s = _mm_div_ps(Over, _mm_mul_ps(d, _mm_add_ps(_mm_add_ps(fa, fb), Tiny)));
				const __m128 sa = _mm_mul_ps(s, fa), sb = _mm_mul_ps(s, fb);
				_mm_storeu_ps(AX + i, _mm_add_ps(ax, _mm_mul_ps(dx, sa)));
				_mm_storeu_ps(AY + i, _mm_add_ps(ay, _mm_mul_ps(dy, sa)));
				_mm_storeu_ps(AZ + i, _mm_add_ps(az, _mm_mul_ps(dz, sa)));
				_mm_storeu_ps(BX + i, _mm_sub_ps(bx, _mm_mul_ps(dx, sb)));
				_mm_storeu_ps(BY + i, _mm_sub_ps(by, _mm_mul_ps(dy, sb)));
				_mm_storeu_ps(BZ + i, _mm_sub_ps(bz, _mm_mul_ps(dz, sb)));
			}
		}

		FPoint operator-(const FPoint& A, const FPoint& B) { return { A.X - B.X, A.Y - B.Y, A.Z - B.Z }; }
		FPoint operator+(const FPoint& A, const FPoint& B) { return { A.X + B.X, A.Y + B.Y, A.Z + B.Z }; }
		FPoint operator*(const FPoint& A, float S) { return { A.X * S, A.Y * S, A.Z * S }; }
		float Dot(const FPoint& A, const FPoint& B) { return A.X * B.X + A.Y * B.Y + A.Z * B.Z; }
		float Length(const FPoint& A) { return std::sqrt(Dot(A, A)); }
		FPoint Mix(const FPoint& A, const FPoint& B, float T) { return A + (B - A) * T; }

		// Shares of A, B and C in the point of the triangle nearest to P (Ericson, Real-Time Collision Detection)
		void NearestOnTriangle(const FPoint& P, const FPoint& A, const FPoint& B, const FPoint& C, float (&Out)[3])
		{
			const FPoint AB = B - A, AC = C - A, AP = P - A;
			const float D1 = Dot(AB, AP), D2 = Dot(AC, AP);
			if (D1 <= 0.0f && D2 <= 0.0f) { Out[0] = 1.0f; Out[1] = 0.0f; Out[2] = 0.0f; return; }
			const FPoint BP = P - B;
			const float D3 = Dot(AB, BP), D4 = Dot(AC, BP);
			if (D3 >= 0.0f && D4 <= D3) { Out[0] = 0.0f; Out[1] = 1.0f; Out[2] = 0.0f; return; }
			const float VC = D1 * D4 - D3 * D2;
			if (VC <= 0.0f && D1 >= 0.0f && D3 <= 0.0f) { const float V = D1 / (D1 - D3); Out[0] = 1.0f - V; Out[1] = V; Out[2] = 0.0f; return; }
			const FPoint CP = P - C;
			const float D5 = Dot(AB, CP), D6 = Dot(AC, CP);
			if (D6 >= 0.0f && D5 <= D6) { Out[0] = 0.0f; Out[1] = 0.0f; Out[2] = 1.0f; return; }
			const float VB = D5 * D2 - D1 * D6;
			if (VB <= 0.0f && D2 >= 0.0f && D6 <= 0.0f) { const float W = D2 / (D2 - D6); Out[0] = 1.0f - W; Out[1] = 0.0f; Out[2] = W; return; }
			const float VA = D3 * D6 - D5 * D4;
			if (VA <= 0.0f && (D4 - D3) >= 0.0f && (D5 - D6) >= 0.0f)
			{
				const float W = (D4 - D3) / ((D4 - D3) + (D5 - D6));
				Out[0] = 0.0f; Out[1] = 1.0f - W; Out[2] = W;
				return;
			}
			const float Sum = VA + VB + VC;
			if (Sum <= 1.0e-12f) { Out[0] = 1.0f; Out[1] = 0.0f; Out[2] = 0.0f; return; }
			Out[1] = VB / Sum; Out[2] = VC / Sum; Out[0] = 1.0f - Out[1] - Out[2];
		}
	}

	void FNet::FSheet::Make(int InRows, int InCols)
	{
		Rows = InRows;
		Cols = InCols;
		Half = ((InCols + 1) / 2 + 3) & ~3;
		Stride = Half * 2;
		for (std::vector<float>* V : { &X, &Y, &Z, &PX, &PY, &PZ, &VX, &VY, &VZ, &HX, &HY, &HZ, &Free })
		{
			V->assign(Rows * Stride + 4, 0.0f);
		}
		Out.assign(Rows * Stride + 4, FPoint{});
		LenDown.assign(Rows * Stride + 4, Never);
		LenAcross.assign(Rows * Stride + 4, Never);
	}

	bool FindFrameHit(const FPoint& A, const FPoint& B, const FPoint& C, float Before, float After, FPoint& Where, float& When, bool& bBar)
	{
		if (Before < 0.005f || Before > 0.2f || After < 0.005f || After > 0.2f)
		{
			return false;
		}
		const FPoint Vel = (B - A) * (1.0f / Before);
		const float Speed = Length(Vel);
		const FPoint FlownOn = B + Vel * After - FPoint{ 0.0f, 0.0f, 0.5f * Gravity * After * (After + Before) };
		if (Speed < 380.0f || Length(FlownOn - C) < 12.0f + 0.1f * Speed * After)
		{
			return false;
		}
		const FPoint Bars[3][2] = { { { 0.0f, -HalfWidthCm, TopCm }, { 0.0f, HalfWidthCm, TopCm } }, { { 0.0f, -HalfWidthCm, 0.0f }, { 0.0f, -HalfWidthCm, TopCm } },
			{ { 0.0f, HalfWidthCm, 0.0f }, { 0.0f, HalfWidthCm, TopCm } } };
		constexpr float TouchCm = 17.0f;	// ball and post
		constexpr float NearCm = 30.0f;		// the rest is for the bend of the flight
		const FPoint Change = C - FlownOn;
		bool bHit = false;
		constexpr int Looks = 64;
		for (int b = 0; b < 3; ++b)
		{
			const FPoint Along = Bars[b][1] - Bars[b][0];
			float Nearest = NearCm;
			FPoint On, Off;
			float T = 0.0f;
			for (int k = 0; k <= Looks && Nearest > TouchCm; ++k)
			{
				const FPoint P = Mix(B, FlownOn, static_cast<float>(k) / Looks);
				const FPoint AtBar = Bars[b][0] + Along * std::min(1.0f, std::max(0.0f, Dot(P - Bars[b][0], Along) / Dot(Along, Along)));
				const float D = Length(P - AtBar);
				if (D < Nearest)
				{
					Nearest = D;
					On = AtBar;
					Off = P - AtBar;
					T = static_cast<float>(k) / Looks;
				}
			}
			// It has to have had the time to get there and on to where it is now, which a ball caught in front of the goal has not. And it has
			// to have been thrown off the bar, not just slowed down beside it by the net.
			if (Nearest < NearCm && (!bHit || T * After < When) && Length(On - B) + Length(C - On) < 1.1f * Speed * After + 20.0f
				&& Dot(Change, Off) > 0.3f * Length(Change) * Length(Off))
			{
				Where = On;
				When = T * After;
				bBar = b == 0;
				bHit = true;
			}
		}
		return bHit;
	}

	FNet::FNet()
	{
		Sheets[0].Make(SheetRows, SheetCols);
		Sheets[1].Make(SideRows, SideCols);
		Sheets[2].Make(SideRows, SideCols);
		const int Main = Sheets[0].Stride, Side = SideRows * Sheets[1].Stride;
		Parts[0] = { 0, 0, (CellsDeep + 1) * Main };
		Parts[1] = { 0, CellsDeep * Main, SheetRows * Main };
		Parts[2] = { 1, 0, Side };
		Parts[3] = { 2, 0, Side };
	}

	void FNet::MeasureParts()
	{
		for (FPart& Part : Parts)
		{
			const FSheet& S = Sheets[Part.Sheet];
			const auto Range = [&Part](const std::vector<float>& V, const std::vector<float>& Free, float& Min, float& Max)
			{
				Min = Never;
				Max = -Never;
				for (int i = Part.First; i < Part.Last; ++i)
				{
					// Places without a knot lie at 0 and do not move
					Min = Free[i] > 0.0f ? std::min(Min, V[i]) : Min;
					Max = Free[i] > 0.0f ? std::max(Max, V[i]) : Max;
				}
			};
			Range(S.X, S.Free, Part.Min.X, Part.Max.X);
			Range(S.Y, S.Free, Part.Min.Y, Part.Max.Y);
			Range(S.Z, S.Free, Part.Min.Z, Part.Max.Z);
		}
	}

	bool FNet::FPart::Meets(const FPoint& A, const FPoint& B, float R) const
	{
		return std::max(A.X, B.X) + R > Min.X && std::min(A.X, B.X) - R < Max.X && std::max(A.Y, B.Y) + R > Min.Y && std::min(A.Y, B.Y) - R < Max.Y
			&& std::max(A.Z, B.Z) + R > Min.Z && std::min(A.Z, B.Z) - R < Max.Z;
	}

	FPoint FNet::BoxPoint(int Sheet, int Row, int Col)
	{
		const float CellDeep = (BackCm - FrontCm) / CellsDeep;
		const float CellHigh = TopCm / CellsHigh;
		if (Sheet == 0)
		{
			const float Across = -HalfWidthCm + 2.0f * HalfWidthCm * Col / CellsAcross;
			return Row <= CellsDeep ? FPoint{ FrontCm + CellDeep * Row, Across, TopCm } : FPoint{ BackCm, Across, TopCm - CellHigh * (Row - CellsDeep) };
		}
		return { FrontCm + CellDeep * Col, Sheet == 1 ? -HalfWidthCm : HalfWidthCm, TopCm - CellHigh * Row };
	}

	bool FNet::RestOfMesh(int PixelX, int PixelY, FPoint& Out)
	{
		if (PixelY < SheetRows)
		{
			if (PixelX >= SheetCols)
			{
				return false;
			}
			Out = BoxPoint(0, PixelY, PixelX);
			return true;
		}
		if (PixelX >= 2 * SideCols)
		{
			return false;
		}
		Out = BoxPoint(1 + PixelX / SideCols, PixelY - SheetRows, PixelX % SideCols);
		return true;
	}

	void FNet::Hang()
	{
		const float CellAcross = 2.0f * HalfWidthCm / CellsAcross;
		const float CellDeep = (BackCm - FrontCm) / CellsDeep;
		const float CellHigh = TopCm / CellsHigh;
		unsigned Seed = 27u;
		for (int s = 0; s < 3; ++s)
		{
			FSheet& S = Sheets[s];
			for (int r = 0; r < S.Rows; ++r)
			{
				for (int c = 0; c < S.Cols; ++c)
				{
					const int i = S.At(r, c);
					const FPoint P = BoxPoint(s, r, c);
					S.X[i] = P.X;
					S.Y[i] = P.Y;
					S.Z[i] = P.Z;
					// Away from the inside of the goal, turning round the edges over the last 60 cm
					constexpr float Edge = 60.0f;
					const FPoint In{ std::min(P.X, BackCm - Edge), std::min(HalfWidthCm - Edge, std::max(Edge - HalfWidthCm, P.Y)), std::min(P.Z, TopCm - Edge) };
					S.Out[i] = (P - In) * (1.0f / Length(P - In));
					const bool bFront = s == 0 ? r == 0 : c == 0;
					const bool bClip = (s == 0 ? (c % ClipEvery == 0 || c == S.Cols - 1) : r % ClipEvery == 0);
					const bool bOnRope = s == 0 ? (r == CellsDeep || (r < CellsDeep && (c == 0 || c == S.Cols - 1))) : (r == 0 || (c == CellsDeep && r == 0));
					S.Free[i] = bFront && bClip ? 0.0f : bOnRope ? RopeFree : 1.0f;
					if (S.Free[i] > 0.0f)
					{
						// Uneven by a few millimetres, so the loose netting falls into folds that are not all alike
						Seed = Seed * 1664525u + 1013904223u;
						const float Uneven = static_cast<float>(Seed >> 16) / 65535.0f - 0.5f;
						S.X[i] += Uneven;
						S.Y[i] -= Uneven;
					}
					if (r + 1 < S.Rows)
					{
						const bool bRope = s == 0 && r < CellsDeep && (c == 0 || c == S.Cols - 1);
						S.LenDown[i] = (s == 0 && r < CellsDeep) ? CellDeep * (bRope ? RopeLoose : LooseDeep) : CellHigh * LooseDown;
					}
					if (c + 1 < S.Cols)
					{
						S.LenAcross[i] = s == 0 ? CellAcross * (r == CellsDeep ? RopeLoose : LooseAcross) : CellDeep * (r == 0 ? RopeLoose : LooseDeep);
					}
				}
			}
			std::fill(S.VX.begin(), S.VX.end(), 0.0f);
			std::fill(S.VY.begin(), S.VY.end(), 0.0f);
			std::fill(S.VZ.begin(), S.VZ.end(), 0.0f);
		}
		bHasBall = false;
		const FPoint Nowhere{ -1.0e6f, 0.0f, 0.0f };
		for (int i = 0; i < 1900; ++i)
		{
			SmallStep(StepSec, Nowhere, Nowhere, nullptr, 0, 1.0f, i < 700 ? 1.0f : 6.0f);
		}
		for (FSheet& S : Sheets)
		{
			S.HX = S.X;
			S.HY = S.Y;
			S.HZ = S.Z;
		}
		Reset();
	}

	void FNet::Reset()
	{
		ComeToRest();
		LastLimbs.clear();
		bHasBall = false;
	}

	void FNet::ComeToRest()
	{
		for (FSheet& S : Sheets)
		{
			S.X = S.HX;
			S.Y = S.HY;
			S.Z = S.HZ;
			std::fill(S.VX.begin(), S.VX.end(), 0.0f);
			std::fill(S.VY.begin(), S.VY.end(), 0.0f);
			std::fill(S.VZ.begin(), S.VZ.end(), 0.0f);
		}
		State = EState::Still;
		QuietSec = 0.0f;
		SinceTouchSec = 0.0f;
		MeasureParts();
	}

	// The ball is seen for the first time, after a cut perhaps in the middle of the netting. The nearest knot tells which side it is on.
	void FNet::SeatBall(const FPoint& Ball)
	{
		LastBall = Ball;
		bLetThrough = false;
		bBallInside = InBox(Ball, 0.0f) && Ball.X > 0.0f;
		float Nearest = 60.0f * 60.0f;
		for (const FSheet& S : Sheets)
		{
			for (int r = 0; r < S.Rows; ++r)
			{
				for (int c = 0; c < S.Cols; ++c)
				{
					const int i = S.At(r, c);
					const FPoint D = Ball - S.Get(i);
					if (Dot(D, D) < Nearest)
					{
						Nearest = Dot(D, D);
						const FPoint Out = S.Out[i];
						bBallInside = Ball.X > 0.0f && Dot(D, Out) < 0.0f;
						CameFrom = std::fabs(Out.Y) > std::max(Out.X, Out.Z) ? FPoint{ 0.0f, Out.Y < 0.0f ? -1.0f : 1.0f, 0.0f }
							: Out.X > Out.Z ? FPoint{ 1.0f, 0.0f, 0.0f } : FPoint{ 0.0f, 0.0f, 1.0f };
					}
				}
			}
		}
	}

	bool FNet::InBox(const FPoint& P, float Margin)
	{
		return P.X > -Margin && P.X < BackCm + Margin && std::fabs(P.Y) < HalfWidthCm + Margin && P.Z < TopCm + Margin;
	}

	// The ball only gets into the net through the mouth of the goal, whatever the netting looks like at that moment.
	void FNet::FollowBall(const FPoint& From, const FPoint& To)
	{
		if (From.X < 0.0f && To.X >= 0.0f)
		{
			const FPoint At = Mix(From, To, From.X / (From.X - To.X));
			bBallInside = std::fabs(At.Y) < HalfWidthCm - 6.0f && At.Z < TopCm - 2.0f;
			bLetThrough = false;
		}
		else if (To.X < 0.0f)
		{
			bBallInside = false;
			bLetThrough = false;
		}
		if (bLetThrough || To.X < 0.0f)
		{
			return;
		}
		if (!bBallInside && !InBox(To, 0.0f))
		{
			const float Back = To.X - BackCm, Side = std::fabs(To.Y) - HalfWidthCm, Top = To.Z - TopCm;
			CameFrom = (Top >= Back && Top >= Side) ? FPoint{ 0.0f, 0.0f, 1.0f } : Back >= Side ? FPoint{ 1.0f, 0.0f, 0.0f } : FPoint{ 0.0f, To.Y < 0.0f ? -1.0f : 1.0f, 0.0f };
		}
		// FM27 moves the ball, not we. Once it is further through than any net gives way, the net lets it go.
		const float Beyond = std::max({ To.X - BackCm, std::fabs(To.Y) - HalfWidthCm, To.Z - TopCm });
		bLetThrough = bBallInside ? Beyond > 95.0f : (Beyond < -65.0f && To.X > 65.0f);
	}

	void FNet::PullCords(FSheet& S)
	{
		for (int k = 0; k + 1 < S.Rows; ++k)
		{
			const int A = (bBackwards ? S.Rows - 2 - k : k) * S.Stride;
			const int B = A + S.Stride;
			PullPairs(&S.X[A], &S.Y[A], &S.Z[A], &S.X[B], &S.Y[B], &S.Z[B], &S.Free[A], &S.Free[B], &S.LenDown[A], S.Stride);
		}
		for (int r = 0; r < S.Rows; ++r)
		{
			const int E = r * S.Stride;
			const int O = E + S.Half;
			PullPairs(&S.X[E], &S.Y[E], &S.Z[E], &S.X[O], &S.Y[O], &S.Z[O], &S.Free[E], &S.Free[O], &S.LenAcross[E], S.Half);
			PullPairs(&S.X[O], &S.Y[O], &S.Z[O], &S.X[E + 1], &S.Y[E + 1], &S.Z[E + 1], &S.Free[O], &S.Free[E + 1], &S.LenAcross[O], S.Half);
		}
	}

	// The sides share their upper and back edge with the sheet over the top. Both have these knots, here they meet again.
	void FNet::JoinSheets()
	{
		FSheet& Main = Sheets[0];
		for (int s = 1; s <= 2; ++s)
		{
			FSheet& Side = Sheets[s];
			const int Col = s == 1 ? 0 : Main.Cols - 1;
			for (int r = 0; r < Main.Rows; ++r)
			{
				const int a = Main.At(r, Col);
				const int b = r <= CellsDeep ? Side.At(0, r) : Side.At(r - CellsDeep, CellsDeep);
				Main.X[a] = Side.X[b] = 0.5f * (Main.X[a] + Side.X[b]);
				Main.Y[a] = Side.Y[b] = 0.5f * (Main.Y[a] + Side.Y[b]);
				Main.Z[a] = Side.Z[b] = 0.5f * (Main.Z[a] + Side.Z[b]);
			}
		}
	}

	// The cords from the poles hold the upper back corners, the rope between the corners carries the netting. The cords above only pass a
	// pull on from knot to knot, too slowly for the rope, so here every knot of it also keeps its distance from both ends.
	void FNet::TightenRopes()
	{
		FSheet& Main = Sheets[0];
		FPoint Ends[2];
		for (int e = 0; e < 2; ++e)
		{
			const int i = Main.At(CellsDeep, e == 0 ? 0 : Main.Cols - 1);
			const FPoint Home = BoxPoint(0, CellsDeep, e == 0 ? 0 : Main.Cols - 1);
			Ends[e] = Mix(Main.Get(i), Home, 0.3f);
			FSheet& Side = Sheets[1 + e];
			const int j = Side.At(0, CellsDeep);
			Main.X[i] = Side.X[j] = Ends[e].X;
			Main.Y[i] = Side.Y[j] = Ends[e].Y;
			Main.Z[i] = Side.Z[j] = Ends[e].Z;
		}
		constexpr float Cell = 2.0f * HalfWidthCm / CellsAcross * RopeLoose;
		for (int c = 1; c < CellsAcross; ++c)
		{
			const int i = Main.At(CellsDeep, c);
			FPoint P = Main.Get(i);
			for (int e = 0; e < 2; ++e)
			{
				const FPoint D = P - Ends[e];
				const float Len = Length(D);
				const float Most = Cell * (e == 0 ? c : CellsAcross - c);
				if (Len > Most)
				{
					P = Ends[e] + D * (Most / Len);
				}
			}
			Main.X[i] = P.X;
			Main.Y[i] = P.Y;
			Main.Z[i] = P.Z;
		}
	}

	// The ball in the net counts as a post that reaches back into the goal, so a fold ahead of it slides over the ball and never behind
	// it, however fast FM27 moves the ball along the netting. From outside the same, for the side of the net the ball came from.
	bool FNet::PushByBall(const FPoint& C, const FPoint& Moved)
	{
		constexpr float Reach = BallRadiusCm + CordCm;
		constexpr float Near = 34.0f;	// a stretched square is up to 30 cm wide
		constexpr float PostCm = 90.0f;
		struct FSquare { int Sheet, A, B, C, D; FPoint Out; bool bPost; };
		static thread_local std::vector<FSquare> Squares;
		Squares.clear();
		for (int s = 0; s < 3; ++s)
		{
			const FSheet& S = Sheets[s];
			for (int r = 0; r + 1 < S.Rows; ++r)
			{
				for (int c = 0; c + 1 < S.Cols; ++c)
				{
					const int a = S.At(r, c);
					const FPoint D = S.Get(a) - C;
					const float Dist2 = Dot(D, D);
					if (Dist2 > (Near + PostCm) * (Near + PostCm))
					{
						continue;
					}
					FPoint Out = S.Out[a];
					bool bPost = true;
					if (!bBallInside)
					{
						bPost = Dot(Out, CameFrom) > 0.7f;
						Out = CameFrom * -1.0f;
					}
					const float Along = Dot(D, Out);
					const bool bBehind = bPost && Along < 0.0f && Along > -PostCm;
					if (Dist2 - (bBehind ? Along * Along : 0.0f) < Near * Near)
					{
						Squares.push_back({ s, a, S.At(r, c + 1), S.At(r + 1, c), S.At(r + 1, c + 1), Out, bPost });
					}
				}
			}
		}
		if (Squares.empty())
		{
			if (bLetThrough)
			{
				bLetThrough = false;
				bBallInside = InBox(C, 0.0f) && C.X > 0.0f;
			}
			return false;
		}
		if (bLetThrough)
		{
			return false;
		}
		bool bTouched = false;
		for (int Pass = 0; Pass < 4; ++Pass)
		{
			for (const FSquare& Q : Squares)
			{
				FSheet& S = Sheets[Q.Sheet];
				const int Tris[2][3] = { { Q.A, Q.B, Q.C }, { Q.B, Q.D, Q.C } };
				for (const int (&T)[3] : Tris)
				{
					FPoint P[3] = { S.Get(T[0]) - C, S.Get(T[1]) - C, S.Get(T[2]) - C };	// seen from the ball
					FPoint Flat[3] = { P[0], P[1], P[2] };
					if (Q.bPost)
					{
						for (FPoint& F : Flat)
						{
							const float Along = Dot(F, Q.Out);
							F = (Along < 0.0f && Along > -PostCm) ? F - Q.Out * Along : F;
						}
					}
					float Share[3];
					NearestOnTriangle({}, Flat[0], Flat[1], Flat[2], Share);
					const FPoint At = P[0] * Share[0] + P[1] * Share[1] + P[2] * Share[2];
					const float Along = Dot(At, Q.Out);
					const float D = Length(At);
					FPoint Push;
					if (Q.bPost && Along < 0.3f * Reach && Along > -PostCm)
					{
						const float Beside2 = D * D - Along * Along;
						if (Beside2 >= Reach * Reach)
						{
							continue;
						}
						Push = Q.Out * (std::sqrt(Reach * Reach - Beside2) - Along);
					}
					else
					{
						if (D >= Reach || D < 1.0e-4f)
						{
							continue;
						}
						Push = At * ((Reach - D) / D);
					}
					float Sum = 0.0f;
					for (int k = 0; k < 3; ++k)
					{
						Sum += S.Free[T[k]] * Share[k] * Share[k];
					}
					if (Sum < 0.02f)
					{
						continue;	// next to a clip on the goal
					}
					bTouched = true;
					if (Pass == 0 && D < 1.5f * Reach)
					{
						const FPoint Before = FPoint{ S.PX[T[0]], S.PY[T[0]], S.PZ[T[0]] } * Share[0] + FPoint{ S.PX[T[1]], S.PY[T[1]], S.PZ[T[1]] } * Share[1]
							+ FPoint{ S.PX[T[2]], S.PY[T[2]], S.PZ[T[2]] } * Share[2];
						const FPoint N = At * (1.0f / std::max(D, 0.1f));
						const FPoint Slip = Moved - (At + C - Before);
						Push = Push + (Slip - N * Dot(Slip, N)) * BallGrip;
					}
					for (int k = 0; k < 3; ++k)
					{
						const float F = S.Free[T[k]] * Share[k] / Sum;
						S.X[T[k]] += Push.X * F;
						S.Y[T[k]] += Push.Y * F;
						S.Z[T[k]] += Push.Z * F;
					}
				}
			}
			JoinSheets();
		}
		return bTouched;
	}

	void FNet::PushByLimbs(const FLimb* Limbs, int NumLimbs, float T)
	{
		constexpr float GivesWayCm = 90.0f;		// a player further through than this has walked through the net
		for (int l = 0; l < NumLimbs; ++l)
		{
			const FLimb& Now = Limbs[l];
			const auto Old = std::find_if(LastLimbs.begin(), LastLimbs.end(), [&Now](const FLimb& L) { return L.Id == Now.Id; });
			const FPoint A = Old != LastLimbs.end() ? Mix(Old->A, Now.A, T) : Now.A;
			const FPoint B = Old != LastLimbs.end() ? Mix(Old->B, Now.B, T) : Now.B;
			const float R = Now.RadiusCm + 2.0f;
			const FPoint Along = B - A;
			const float InvLen2 = 1.0f / std::max(Dot(Along, Along), 1.0e-3f);
			const float MinX = std::min(A.X, B.X) - R, MaxX = std::max(A.X, B.X) + R;
			const float MinY = std::min(A.Y, B.Y) - R, MaxY = std::max(A.Y, B.Y) + R;
			const float MinZ = std::min(A.Z, B.Z) - R, MaxZ = std::max(A.Z, B.Z) + R;
			for (const FPart& Part : Parts)
			{
				if (!Part.Meets(A, B, R))
				{
					continue;
				}
				FSheet& S = Sheets[Part.Sheet];
				for (int i = Part.First; i < Part.Last; ++i)
				{
					if (S.X[i] < MinX || S.X[i] > MaxX || S.Y[i] < MinY || S.Y[i] > MaxY || S.Z[i] < MinZ || S.Z[i] > MaxZ || S.Free[i] <= 0.0f)
					{
						continue;
					}
					const FPoint P = S.Get(i);
					const FPoint Axis = A + Along * std::min(1.0f, std::max(0.0f, Dot(P - A, Along) * InvLen2));
					const float D = Length(P - Axis);
					if (D >= R || D < 1.0e-4f)
					{
						continue;
					}
					const FPoint To = Axis + (P - Axis) * (R / D);
					if (Length(To - FPoint{ S.HX[i], S.HY[i], S.HZ[i] }) < GivesWayCm)
					{
						S.X[i] = To.X;
						S.Y[i] = To.Y;
						S.Z[i] = To.Z;
						SinceTouchSec = 0.0f;
						bPlayerPushes = true;
						BallRestsSec = 0.0f;	// swings on for a while after the player has gone
					}
				}
			}
		}
	}

	void FNet::SmallStep(float H, const FPoint& BallFrom, const FPoint& BallTo, const FLimb* Limbs, int NumLimbs, float LimbT, float Drag)
	{
		for (FSheet& S : Sheets)
		{
			const int Num = S.Rows * S.Stride;
			float* X = S.X.data(); float* Y = S.Y.data(); float* Z = S.Z.data();
			float* PX = S.PX.data(); float* PY = S.PY.data(); float* PZ = S.PZ.data();
			const float* VX = S.VX.data(); const float* VY = S.VY.data(); const float* VZ = S.VZ.data();
			const float* Free = S.Free.data();
			for (int i = 0; i < Num; ++i) { PX[i] = X[i]; X[i] += Free[i] * VX[i] * H; }
			for (int i = 0; i < Num; ++i) { PY[i] = Y[i]; Y[i] += Free[i] * VY[i] * H; }
			for (int i = 0; i < Num; ++i) { PZ[i] = Z[i]; Z[i] += Free[i] * (VZ[i] - Gravity * H) * H; }
		}
		for (int Pass = 0; Pass < 2; ++Pass)
		{
			for (FSheet& S : Sheets)
			{
				PullCords(S);
			}
			JoinSheets();
			bBackwards = !bBackwards;
			TightenRopes();
		}
		// Pegs in the ground hold the lower edge
		for (int s = 0; s < 3; ++s)
		{
			FSheet& S = Sheets[s];
			for (int c = 0; c < S.Cols; c += (s == 0 && c == CellsAcross / PegEvery * PegEvery) ? 1 : PegEvery)
			{
				const int i = S.At(S.Rows - 1, c);
				const FPoint Peg = BoxPoint(s, S.Rows - 1, c);
				S.X[i] += (Peg.X - S.X[i]) * 0.5f;
				S.Y[i] += (Peg.Y - S.Y[i]) * 0.5f;
				S.Z[i] += (Peg.Z - S.Z[i]) * 0.5f;
			}
		}
		if (bHasBall && InBox(BallTo, 120.0f) && PushByBall(BallTo, BallTo - BallFrom))
		{
			SinceTouchSec = 0.0f;
		}
		if (NumLimbs > 0)
		{
			MeasureParts();
			PushByLimbs(Limbs, NumLimbs, LimbT);
			JoinSheets();
		}
		const float InvH = 1.0f / H;
		const float Keep = std::exp(-Drag * H);
		for (FSheet& S : Sheets)
		{
			const int Num = S.Rows * S.Stride;
			float* X = S.X.data(); float* Y = S.Y.data(); float* Z = S.Z.data();
			const float* PX = S.PX.data(); const float* PY = S.PY.data(); const float* PZ = S.PZ.data();
			float* VX = S.VX.data(); float* VY = S.VY.data(); float* VZ = S.VZ.data();
			for (int i = 0; i < Num; ++i)
			{
				if (Z[i] < CordCm)
				{
					// Lies on the grass, which holds it
					Z[i] = CordCm;
					X[i] = PX[i] + (X[i] - PX[i]) * 0.5f;
					Y[i] = PY[i] + (Y[i] - PY[i]) * 0.5f;
				}
			}
			const float Top = TopSpeed;
			for (int i = 0; i < Num; ++i) { VX[i] = std::min(Top, std::max(-Top, (X[i] - PX[i]) * InvH * Keep)); }
			for (int i = 0; i < Num; ++i) { VY[i] = std::min(Top, std::max(-Top, (Y[i] - PY[i]) * InvH * Keep)); }
			for (int i = 0; i < Num; ++i) { VZ[i] = std::min(Top, std::max(-Top, (Z[i] - PZ[i]) * InvH * Keep)); }
		}
	}

	// Does the ball on its way from From to To, or a player, come close to the netting itself?
	bool FNet::IsTouched(const FPoint& From, const FPoint& To, const FLimb* Limbs, int NumLimbs) const
	{
		constexpr float Close = 32.0f;
		const float Travel = Length(To - From);
		const bool bBall = Travel > 0.02f && (InBox(To, Close) || InBox(From, Close) || InBox(Mix(From, To, 0.5f), Close));
		const int Looks = bBall ? std::min(64, 1 + static_cast<int>(Travel / 20.0f)) : 0;
		for (const FPart& Part : Parts)
		{
			const FSheet& S = Sheets[Part.Sheet];
			if (Looks > 0 && Part.Meets(From, To, Close))
			{
				for (int i = Part.First; i < Part.Last; ++i)
				{
					for (int k = 1; k <= Looks && S.Free[i] > 0.0f; ++k)
					{
						const FPoint D = S.Get(i) - Mix(From, To, static_cast<float>(k) / Looks);
						if (Dot(D, D) < Close * Close)
						{
							return true;
						}
					}
				}
			}
			for (int l = 0; l < NumLimbs; ++l)
			{
				const FPoint A = Limbs[l].A;
				const FPoint Along = Limbs[l].B - A;
				const float R = Limbs[l].RadiusCm + 2.0f;
				if (!Part.Meets(A, Limbs[l].B, R))
				{
					continue;
				}
				const float InvLen2 = 1.0f / std::max(Dot(Along, Along), 1.0e-3f);
				for (int i = Part.First; i < Part.Last; ++i)
				{
					const FPoint P = S.Get(i) - A;
					const FPoint D = P - Along * std::min(1.0f, std::max(0.0f, Dot(P, Along) * InvLen2));
					if (Dot(D, D) < R * R && S.Free[i] > 0.0f)
					{
						return true;
					}
				}
			}
		}
		return false;
	}

	bool FNet::Step(float Dt, const FPoint& Ball, const FLimb* Limbs, int NumLimbs)
	{
		if (bHasBall && Length(Ball - LastBall) > 300.0f)
		{
			bHasBall = false;	// put somewhere else, not moved there
		}
		if (!bHasBall)
		{
			bHasBall = true;
			SeatBall(Ball);
		}
		if (Dt <= 0.0f)
		{
			return false;
		}
		const FPoint From = LastBall;
		LastBall = Ball;
		BallRestsSec = Length(Ball - From) < 0.02f ? BallRestsSec + Dt : 0.0f;
		NearLimbs.clear();
		for (int l = 0; l < NumLimbs; ++l)
		{
			for (const FPart& Part : Parts)
			{
				if (Part.Meets(Limbs[l].A, Limbs[l].B, Limbs[l].RadiusCm + 40.0f))	// 40: the net may swing towards the player meanwhile
				{
					NearLimbs.push_back(Limbs[l]);
					break;
				}
			}
		}
		if ((State == EState::Still || State == EState::Homing) && IsTouched(From, Ball, NearLimbs.data(), static_cast<int>(NearLimbs.size())))
		{
			State = EState::Moving;
			QuietSec = 0.0f;
			SinceTouchSec = 0.0f;
		}
		const bool bWasMoving = State != EState::Still;
		if (State == EState::Moving)
		{
			Swing(Dt, From, Ball, NearLimbs.data(), static_cast<int>(NearLimbs.size()));
			MeasureParts();
		}
		else
		{
			FollowBall(From, Ball);
			if (State == EState::Homing)
			{
				GoHome(Dt);
			}
		}
		LastLimbs.assign(Limbs, Limbs + NumLimbs);
		return bWasMoving;
	}

	void FNet::Swing(float Dt, const FPoint& From, const FPoint& Ball, const FLimb* Limbs, int NumLimbs)
	{
		const float Travel = Length(Ball - From);
		int Steps = static_cast<int>(std::ceil(Dt / StepSec));
		if (InBox(Ball, 60.0f) || InBox(From, 60.0f) || InBox(Mix(From, Ball, 0.5f), 60.0f))
		{
			Steps = std::max(Steps, static_cast<int>(std::ceil(Travel / BallStepCm)));
		}
		Steps = std::min(std::max(Steps, 1), MaxSteps);
		SinceTouchSec += Dt;
		// Swings freely at first, then slower and slower, also around a ball that stays in the net
		const float Drag = 1.4f + 3.0f * std::min(1.0f, std::max(0.0f, SinceTouchSec - 0.8f) / 1.5f) + 12.0f * std::min(1.0f, std::max(0.0f, BallRestsSec - 1.0f) / 2.0f);
		bPlayerPushes = false;
		for (int k = 0; k < Steps; ++k)
		{
			const FPoint A = Mix(From, Ball, static_cast<float>(k) / Steps);
			const FPoint B = Mix(From, Ball, static_cast<float>(k + 1) / Steps);
			FollowBall(A, B);
			SmallStep(Dt / Steps, A, B, Limbs, NumLimbs, static_cast<float>(k + 1) / Steps, Drag);
		}
		if (SinceTouchSec > 2.2f)
		{
			State = EState::Homing;
			return;
		}
		// The ball or a player leans on the net and nothing moves any more
		float Fastest = 0.0f;
		for (const FSheet& S : Sheets)
		{
			for (int i = 0; i < S.Rows * S.Stride; ++i)
			{
				Fastest = std::max(Fastest, S.VX[i] * S.VX[i] + S.VY[i] * S.VY[i] + S.VZ[i] * S.VZ[i]);
			}
		}
		QuietSec = (Fastest < 4.0f && Travel < 0.02f && !bPlayerPushes) ? QuietSec + Dt : 0.0f;
		if (QuietSec > 0.5f || (BallRestsSec > 5.0f && !bPlayerPushes))
		{
			State = EState::Still;
		}
	}

	// The last centimetres, back to exactly where it hung before. Loose netting could come to rest in many ways, and every hit would leave
	// the goal a little different.
	void FNet::GoHome(float Dt)
	{
		constexpr float Pace = 2.4f;
		const float Fade = std::exp(-Pace * Dt);
		float Furthest = 0.0f;
		for (FSheet& S : Sheets)
		{
			const auto Glide = [&](std::vector<float>& X, std::vector<float>& V, const std::vector<float>& Home)
			{
				for (int i = 0; i < S.Rows * S.Stride; ++i)
				{
					const float D = X[i] - Home[i];
					const float C = (V[i] + Pace * D) * Dt;
					X[i] = Home[i] + (D + C) * Fade;
					V[i] = (V[i] - Pace * C) * Fade;
					Furthest = std::max(Furthest, std::fabs(X[i] - Home[i]));
				}
			};
			Glide(S.X, S.VX, S.HX);
			Glide(S.Y, S.VY, S.HY);
			Glide(S.Z, S.VZ, S.HZ);
		}
		MeasureParts();
		if (Furthest < 0.12f)
		{
			ComeToRest();
		}
	}

	void FNet::Shake(const FPoint& Where, const FPoint& BallVelocity)
	{
		const float Speed = Length(BallVelocity);
		if (Speed < 1.0f)
		{
			return;
		}
		// The frame gives a small part of the ball's speed to the netting, most of it close to the hit
		const FPoint Kick = BallVelocity * (std::min(Speed * 0.10f, 260.0f) / Speed);
		for (FSheet& S : Sheets)
		{
			for (int i = 0; i < S.Rows * S.Stride; ++i)
			{
				const float Share = S.Free[i] * std::exp(-Length(S.Get(i) - Where) / 160.0f);
				S.VX[i] += Kick.X * Share;
				S.VY[i] += Kick.Y * Share;
				S.VZ[i] += Kick.Z * Share;
			}
		}
		State = EState::Moving;
		QuietSec = 0.0f;
		SinceTouchSec = 0.0f;
	}

	void FNet::WriteOffsets(float* Out) const
	{
		std::memset(Out, 0, sizeof(float) * 4 * PictureWidth * PictureHeight);
		for (int s = 0; s < 3; ++s)
		{
			const FSheet& S = Sheets[s];
			for (int r = 0; r < S.Rows; ++r)
			{
				float* Row = Out + 4 * ((s == 0 ? r : SheetRows + r) * PictureWidth + (s == 2 ? SideCols : 0));
				for (int c = 0; c < S.Cols; ++c)
				{
					const FPoint Box = BoxPoint(s, r, c);
					const FPoint D = S.Get(S.At(r, c)) - Box;
					Row[4 * c] = D.X;
					Row[4 * c + 1] = D.Y;
					Row[4 * c + 2] = D.Z;
					// Wind moves the netting where it is not held: away from the goal frame, the ropes and the ground
					const float Held = std::min({ Box.X - FrontCm, Box.Z, std::fabs(Box.X - BackCm) + std::fabs(TopCm - Box.Z), std::fabs(HalfWidthCm - std::fabs(Box.Y)) + std::fabs(TopCm - Box.Z) });
					Row[4 * c + 3] = std::min(1.0f, Held / 70.0f);
				}
			}
		}
	}

	FPoint FNet::Corner(bool bLeft) const
	{
		return Sheets[0].Get(Sheets[0].At(CellsDeep, bLeft ? 0 : Sheets[0].Cols - 1));
	}

	float FNet::BallGapCm() const
	{
		float Best = 1.0e9f;
		for (const FSheet& S : Sheets)
		{
			for (int r = 0; r + 1 < S.Rows; ++r)
			{
				for (int c = 0; c + 1 < S.Cols; ++c)
				{
					const FPoint A = S.Get(S.At(r, c)), B = S.Get(S.At(r, c + 1)), C = S.Get(S.At(r + 1, c)), D = S.Get(S.At(r + 1, c + 1));
					float K[3];
					NearestOnTriangle(LastBall, A, B, C, K);
					Best = std::min(Best, Length(A * K[0] + B * K[1] + C * K[2] - LastBall));
					NearestOnTriangle(LastBall, B, D, C, K);
					Best = std::min(Best, Length(B * K[0] + D * K[1] + C * K[2] - LastBall));
				}
			}
		}
		return Best;
	}

	float FNet::LargestOffsetCm() const
	{
		float Most = 0.0f;
		for (const FSheet& S : Sheets)
		{
			for (int i = 0; i < S.Rows * S.Stride; ++i)
			{
				const float DX = S.X[i] - S.HX[i], DY = S.Y[i] - S.HY[i], DZ = S.Z[i] - S.HZ[i];
				Most = std::max(Most, DX * DX + DY * DY + DZ * DZ);
			}
		}
		return std::sqrt(Most);
	}
}
