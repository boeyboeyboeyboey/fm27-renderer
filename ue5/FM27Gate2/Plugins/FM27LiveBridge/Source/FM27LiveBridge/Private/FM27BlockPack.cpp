#include "FM27BlockPack.h"

#include <algorithm>
#include <cmath>
#include <cstring>
#include <smmintrin.h>

namespace FM27BlockPack
{
	namespace
	{
		constexpr int Weights[16] = {0, 4, 9, 13, 17, 21, 26, 30, 34, 38, 43, 47, 51, 55, 60, 64};	// of 64, from the BC7 format

		struct FEnds
		{
			int Colour[2][4];	// 7 bits each
			int Low[2];		// the lowest bit, shared by the four channels of an end
		};

		int Full(const FEnds& E, int End, int Channel) { return (E.Colour[End][Channel] << 1) | E.Low[End]; }

		// The nearest 7 + 1 bits for both ends. An opaque block keeps alpha at exactly 255, which needs the lowest bit set.
		FEnds Quantise(const float Ends[2][4], bool bOpaque)
		{
			FEnds E;
			for (int End = 0; End < 2; ++End)
			{
				float BestError = 1e30f;
				for (int Low = bOpaque ? 1 : 0; Low < 2; ++Low)
				{
					int Try[4];
					float Error = 0.0f;
					for (int C = 0; C < 4; ++C)
					{
						Try[C] = std::clamp(static_cast<int>(std::floor((Ends[End][C] - Low) * 0.5f + 0.5f)), 0, 127);
						const float D = static_cast<float>((Try[C] << 1) | Low) - Ends[End][C];
						Error += D * D;
					}
					if (Error < BestError)
					{
						BestError = Error;
						E.Low[End] = Low;
						std::memcpy(E.Colour[End], Try, sizeof(Try));
					}
				}
			}
			return E;
		}

		inline int Sum(__m128i V)
		{
			V = _mm_add_epi32(V, _mm_shuffle_epi32(V, _MM_SHUFFLE(1, 0, 3, 2)));
			return _mm_cvtsi128_si32(_mm_add_epi32(V, _mm_shuffle_epi32(V, _MM_SHUFFLE(2, 3, 0, 1))));
		}

		// The nearest of the 16 colours for every pixel, and how far off they are together
		int Choose(const FEnds& E, const int (&P)[16][4], int (&Index)[16])
		{
			const __m128i From = _mm_setr_epi32(Full(E, 0, 0), Full(E, 0, 1), Full(E, 0, 2), Full(E, 0, 3));
			const __m128i Axis = _mm_sub_epi32(_mm_setr_epi32(Full(E, 1, 0), Full(E, 1, 1), Full(E, 1, 2), Full(E, 1, 3)), From);
			const int Length = Sum(_mm_mullo_epi32(Axis, Axis));
			const float Scale = Length > 0 ? 15.0f / Length : 0.0f;
			const __m128i Half = _mm_set1_epi32(32);
			int Total = 0;
			for (int N = 0; N < 16; ++N)
			{
				const __m128i Off = _mm_sub_epi32(_mm_loadu_si128(reinterpret_cast<const __m128i*>(P[N])), From);
				const int Step = std::clamp(static_cast<int>(Scale * Sum(_mm_mullo_epi32(Off, Axis)) + 0.5f), 0, 15);
				const __m128i Error = _mm_sub_epi32(_mm_srai_epi32(_mm_add_epi32(_mm_mullo_epi32(Axis, _mm_set1_epi32(Weights[Step])), Half), 6), Off);
				Total += Sum(_mm_mullo_epi32(Error, Error));
				Index[N] = Step;
			}
			return Total;
		}

		struct FBits
		{
			uint64_t Half[2] = {0, 0};
			int At = 0;
			void Put(uint64_t Value, int Count)
			{
				const int Shift = At & 63;
				Half[At >> 6] |= Value << Shift;
				if (Shift + Count > 64)
				{
					Half[1] |= Value >> (64 - Shift);
				}
				At += Count;
			}
		};

		// One channel on 8 steps between its largest and its smallest value (BC4)
		void PackChannel(const uint8_t* Bgra, int Channel, uint8_t* Out)
		{
			int High = 0, Low = 255;
			for (int N = 0; N < 16; ++N)
			{
				High = std::max<int>(High, Bgra[N * 4 + Channel]);
				Low = std::min<int>(Low, Bgra[N * 4 + Channel]);
			}
			Out[0] = static_cast<uint8_t>(High);
			Out[1] = static_cast<uint8_t>(Low);
			uint64_t Bits = 0;
			if (High > Low)
			{
				for (int N = 0; N < 16; ++N)
				{
					const int Step = ((High - Bgra[N * 4 + Channel]) * 14 + (High - Low)) / (2 * (High - Low));	// 0 = largest, 7 = smallest
					const uint64_t Code = Step == 0 ? 0 : Step == 7 ? 1 : Step + 1;
					Bits |= Code << (3 * N);
				}
			}
			for (int B = 0; B < 6; ++B)
			{
				Out[2 + B] = static_cast<uint8_t>(Bits >> (8 * B));
			}
		}
	}

	void PackColour(const uint8_t* Bgra, uint8_t* Out)
	{
		int P[16][4];
		float Mean[4] = {0, 0, 0, 0};
		bool bOpaque = true;
		for (int N = 0; N < 16; ++N)
		{
			P[N][0] = Bgra[N * 4 + 2];
			P[N][1] = Bgra[N * 4 + 1];
			P[N][2] = Bgra[N * 4 + 0];
			P[N][3] = Bgra[N * 4 + 3];
			bOpaque &= P[N][3] == 255;
			for (int C = 0; C < 4; ++C)
			{
				Mean[C] += P[N][C] / 16.0f;
			}
		}
		// The direction in which the 16 colours differ most, and how far they reach along it. A block of one colour has none
		float Axis[4] = {0, 0, 0, 0}, From = 0.0f, To = 0.0f;
		bool bOneColour = true;
		for (int N = 4; N < 64; N += 4)
		{
			bOneColour &= std::memcmp(Bgra, Bgra + N, 4) == 0;
		}
		if (!bOneColour)
		{
			float Cov[4][4] = {};
			for (int N = 0; N < 16; ++N)
			{
				for (int A = 0; A < 4; ++A)
				{
					for (int B = 0; B < 4; ++B)
					{
						Cov[A][B] += (P[N][A] - Mean[A]) * (P[N][B] - Mean[B]);
					}
				}
			}
			int Widest = 0;
			for (int C = 1; C < 4; ++C)
			{
				Widest = Cov[C][C] > Cov[Widest][Widest] ? C : Widest;
			}
			std::memcpy(Axis, Cov[Widest], sizeof(Axis));
			for (int Round = 0; Round < 6; ++Round)
			{
				float Next[4], Largest = 0.0f;
				for (int A = 0; A < 4; ++A)
				{
					Next[A] = Cov[A][0] * Axis[0] + Cov[A][1] * Axis[1] + Cov[A][2] * Axis[2] + Cov[A][3] * Axis[3];
					Largest = std::max(Largest, std::fabs(Next[A]));
				}
				if (Largest <= 0.0f)
				{
					break;
				}
				for (int A = 0; A < 4; ++A)
				{
					Axis[A] = Next[A] / Largest;
				}
			}
			const float Length = Axis[0] * Axis[0] + Axis[1] * Axis[1] + Axis[2] * Axis[2] + Axis[3] * Axis[3];
			if (Length > 1e-6f)
			{
				for (int N = 0; N < 16; ++N)
				{
					float Along = 0.0f;
					for (int C = 0; C < 4; ++C)
					{
						Along += (P[N][C] - Mean[C]) * Axis[C];
					}
					From = std::min(From, Along / Length);
					To = std::max(To, Along / Length);
				}
			}
		}
		float Ends[2][4];
		for (int C = 0; C < 4; ++C)
		{
			Ends[0][C] = std::clamp(Mean[C] + From * Axis[C], 0.0f, 255.0f);
			Ends[1][C] = std::clamp(Mean[C] + To * Axis[C], 0.0f, 255.0f);
		}

		FEnds Best = Quantise(Ends, bOpaque);
		int BestIndex[16] = {};
		int BestError = bOneColour ? 0 : Choose(Best, P, BestIndex);
		// Move both ends to where they fit the chosen steps best, twice
		for (int Round = 0; Round < 2 && BestError > 0; ++Round)
		{
			float AA = 0.0f, AB = 0.0f, BB = 0.0f, XA[4] = {}, XB[4] = {};
			for (int N = 0; N < 16; ++N)
			{
				const float B = Weights[BestIndex[N]] / 64.0f, A = 1.0f - B;
				AA += A * A;
				AB += A * B;
				BB += B * B;
				for (int C = 0; C < 4; ++C)
				{
					XA[C] += A * P[N][C];
					XB[C] += B * P[N][C];
				}
			}
			const float Det = AA * BB - AB * AB;
			if (Det < 1e-4f)
			{
				break;
			}
			for (int C = 0; C < 4; ++C)
			{
				Ends[0][C] = std::clamp((XA[C] * BB - XB[C] * AB) / Det, 0.0f, 255.0f);
				Ends[1][C] = std::clamp((XB[C] * AA - XA[C] * AB) / Det, 0.0f, 255.0f);
			}
			const FEnds Try = Quantise(Ends, bOpaque);
			int Index[16];
			const int Error = Choose(Try, P, Index);
			if (Error >= BestError)
			{
				break;
			}
			BestError = Error;
			Best = Try;
			std::memcpy(BestIndex, Index, sizeof(Index));
		}

		// The first pixel has one bit less, so its step has to be in the first half: otherwise the ends change places
		if (BestIndex[0] > 7)
		{
			std::swap(Best.Low[0], Best.Low[1]);
			for (int C = 0; C < 4; ++C)
			{
				std::swap(Best.Colour[0][C], Best.Colour[1][C]);
			}
			for (int& I : BestIndex)
			{
				I = 15 - I;
			}
		}
		FBits Bits;
		Bits.Put(1ull << 6, 7);	// mode 6
		for (int C = 0; C < 4; ++C)
		{
			Bits.Put(static_cast<uint64_t>(Best.Colour[0][C]), 7);
			Bits.Put(static_cast<uint64_t>(Best.Colour[1][C]), 7);
		}
		Bits.Put(static_cast<uint64_t>(Best.Low[0]), 1);
		Bits.Put(static_cast<uint64_t>(Best.Low[1]), 1);
		for (int N = 0; N < 16; ++N)
		{
			Bits.Put(static_cast<uint64_t>(BestIndex[N]), N == 0 ? 3 : 4);
		}
		std::memcpy(Out, Bits.Half, 16);	// little endian, as on every PC
	}

	void PackNormal(const uint8_t* Bgra, uint8_t* Out)
	{
		PackChannel(Bgra, 2, Out);
		PackChannel(Bgra, 1, Out + 8);
	}

	void PackRow(const uint8_t* Bgra, int Width, int Height, int BlockY, bool bNormal, uint8_t* OutRow)
	{
		uint8_t Block[64];
		for (int BlockX = 0; BlockX < BlocksAcross(Width); ++BlockX)
		{
			for (int Y = 0; Y < 4; ++Y)
			{
				const int FromY = std::min(BlockY * 4 + Y, Height - 1);
				for (int X = 0; X < 4; ++X)
				{
					const int FromX = std::min(BlockX * 4 + X, Width - 1);
					std::memcpy(Block + (Y * 4 + X) * 4, Bgra + (static_cast<int64_t>(FromY) * Width + FromX) * 4, 4);
				}
			}
			(bNormal ? PackNormal : PackColour)(Block, OutRow + BlockX * BlockBytes);
		}
	}
}
