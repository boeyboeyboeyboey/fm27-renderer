#pragma once

#include <cstdint>

// Packs pictures into the blocks of 4 x 4 pixels that a graphics card reads directly, a quarter of the size. No engine types in here, so it can
// be tested without the engine (pack_test.cpp in the harness folder, decoded there by another program).
namespace FM27BlockPack
{
	constexpr int BlockBytes = 16;	// in both formats

	inline int BlocksAcross(int Pixels) { return Pixels < 4 ? 1 : (Pixels + 3) / 4; }

	// 16 pixels, 4 bytes each in the order blue, green, red, alpha
	void PackColour(const uint8_t* Bgra, uint8_t* Out);	// BC7, only its mode 6: one line of 16 colours, alpha on the same line
	void PackNormal(const uint8_t* Bgra, uint8_t* Out);	// BC5: red and green on their own, 8 steps each. The shader works out the third axis

	// One row of blocks. Pixels beyond the edge repeat the last one, for the smallest copies.
	void PackRow(const uint8_t* Bgra, int Width, int Height, int BlockY, bool bNormal, uint8_t* OutRow);
}
