#include "FM27SharedMemoryReader.h"
#include "HAL/PlatformMisc.h"
#include "HAL/PlatformTime.h"

#include "Windows/AllowWindowsPlatformTypes.h"
#include <windows.h>
#include "Windows/HideWindowsPlatformTypes.h"

#include <cmath>

namespace
{
	inline bool IsFiniteFloat(float V)
	{
		return std::isfinite(V) != 0;
	}

	inline bool IsFiniteVec3(const float V[3])
	{
		return IsFiniteFloat(V[0]) && IsFiniteFloat(V[1]) && IsFiniteFloat(V[2]);
	}

	inline bool IsValidUnitQuat(const float Q[4], float Tol = 1e-3f)
	{
		if (!IsFiniteFloat(Q[0]) || !IsFiniteFloat(Q[1]) || !IsFiniteFloat(Q[2]) || !IsFiniteFloat(Q[3]))
		{
			return false;
		}
		const float Sq = Q[0] * Q[0] + Q[1] * Q[1] + Q[2] * Q[2] + Q[3] * Q[3];
		return FMath::Abs(FMath::Sqrt(Sq) - 1.0f) <= Tol;
	}
}

FFM27SharedMemoryReader::~FFM27SharedMemoryReader()
{
	Disconnect();
}

bool FFM27SharedMemoryReader::TryConnect(const TCHAR* MapName)
{
	if (ViewPtr != nullptr)
	{
		return true;
	}

	HANDLE Handle = ::OpenFileMappingW(FILE_MAP_READ, 0, MapName);
	if (Handle == nullptr)
	{
		return false;
	}

	void* Mapped = ::MapViewOfFile(Handle, FILE_MAP_READ, 0, 0, static_cast<SIZE_T>(FM27_TOTAL_BYTES));
	if (Mapped == nullptr)
	{
		::CloseHandle(Handle);
		return false;
	}

	MappingHandle = Handle;
	ViewPtr = static_cast<const uint8*>(Mapped);

	FFM27GlobalHeader Header{};
	if (!ReadHeaderSnapshot(Header) || !ValidateHeader(Header))
	{
		Disconnect();
		return false;
	}

	ResetSessionState(false);
	bHasSessionId = true;
	CurrentSessionId = Header.SessionId;
	LastHeartbeatMs = Header.LastHeartbeatMs;
	LastHeartbeatChangeSec = FPlatformTime::Seconds();
	bWriterHeartbeatTimedOut = false;
	LastStreamFlags = Header.StreamFlags;
	HzWindowStartSec = FPlatformTime::Seconds();
	HzWindowFrames = 0;
	MeasuredHz = 0.0;
	return true;
}

void FFM27SharedMemoryReader::Disconnect()
{
	if (ViewPtr != nullptr)
	{
		::UnmapViewOfFile(const_cast<uint8*>(ViewPtr));
		ViewPtr = nullptr;
	}
	if (MappingHandle != nullptr)
	{
		::CloseHandle(static_cast<HANDLE>(MappingHandle));
		MappingHandle = nullptr;
	}
	ResetSessionState(false);
	bHasSessionId = false;
	CurrentSessionId = 0;
}

void FFM27SharedMemoryReader::ResetSessionState(bool bCountRestart)
{
	if (bCountRestart)
	{
		++SessionRestarts;
	}
	bHasMeta = false;
	CurrentMatchGeneration = 0;
	LastMetaSeq = 0;
	LastFrameSeq = 0;
	FramesReceived = 0;
	SkippedFrames = 0;
	SeqlockRetries = 0;
	TearFailures = 0;
	LastHeartbeatMs = 0;
	LastHeartbeatChangeSec = FPlatformTime::Seconds();
	bWriterHeartbeatTimedOut = false;
	LastStreamFlags = 0;
	HzWindowStartSec = FPlatformTime::Seconds();
	HzWindowFrames = 0;
	MeasuredHz = 0.0;
	FMemory::Memzero(&CachedMeta, sizeof(CachedMeta));
}

bool FFM27SharedMemoryReader::ReadHeaderSnapshot(FFM27GlobalHeader& OutHeader) const
{
	if (ViewPtr == nullptr)
	{
		return false;
	}
	FPlatformMisc::MemoryBarrier();
	FMemory::Memcpy(&OutHeader, ViewPtr, sizeof(FFM27GlobalHeader));
	FPlatformMisc::MemoryBarrier();
	return true;
}

bool FFM27SharedMemoryReader::ReadMetaSeqSnapshot(uint64& OutMetaSeq) const
{
	if (ViewPtr == nullptr)
	{
		return false;
	}
	const volatile uint64* SeqPtr = reinterpret_cast<const volatile uint64*>(ViewPtr + FM27_META_OFFSET);
	FPlatformMisc::MemoryBarrier();
	OutMetaSeq = *SeqPtr;
	FPlatformMisc::MemoryBarrier();
	return true;
}

bool FFM27SharedMemoryReader::ValidateHeader(const FFM27GlobalHeader& H)
{
	return H.Magic == FM27_MAGIC_U64
		&& H.Version == FM27_SCHEMA_VERSION
		&& H.HeaderBytes == FM27_HEADER_BYTES
		&& H.MetaOffset == FM27_META_OFFSET
		&& H.MetaBytes == FM27_META_BYTES
		&& H.RingOffset == FM27_RING_OFFSET
		&& H.SlotBytes == FM27_SLOT_BYTES
		&& H.RingSlotCount == FM27_RING_SLOT_COUNT
		&& H.MaxEntities == FM27_MAX_ENTITIES
		&& H.BoneCount == FM27_BONE_COUNT
		&& H.TotalBytes == FM27_TOTAL_BYTES;
}

bool FFM27SharedMemoryReader::ReadMetaWithSeqlock(FFM27MatchMetaBlock& OutMeta, uint64& OutRetries)
{
	if (ViewPtr == nullptr)
	{
		return false;
	}

	const uint8* MetaAddr = ViewPtr + FM27_META_OFFSET;
	const volatile uint64* SeqPtr = reinterpret_cast<const volatile uint64*>(MetaAddr);

	constexpr int32 MaxRetries = 4;
	for (int32 Attempt = 0; Attempt < MaxRetries; ++Attempt)
	{
		const uint64 Seq1 = *SeqPtr;
		if (Seq1 == 0ULL || (Seq1 & 1ULL) != 0ULL)
		{
			++OutRetries;
			continue;
		}
		FPlatformMisc::MemoryBarrier();
		FMemory::Memcpy(&OutMeta, MetaAddr, sizeof(FFM27MatchMetaBlock));
		FPlatformMisc::MemoryBarrier();
		const uint64 Seq2 = *SeqPtr;
		if (Seq1 == Seq2 && OutMeta.MetaSeq == Seq2)
		{
			for (uint32 i = 0; i < FM27_BONE_COUNT; ++i)
			{
				if (OutMeta.BoneIndices[i] != FM27_EXPECTED_BONE_INDICES_35[i])
				{
					return false;
				}
			}
			if (OutMeta.EntityDescriptorCount > FM27_MAX_ENTITIES)
			{
				OutMeta.EntityDescriptorCount = FM27_MAX_ENTITIES;
			}
			return true;
		}
		++OutRetries;
	}

	++TearFailures;
	return false;
}

bool FFM27SharedMemoryReader::ReadSlotWithSeqlock(uint32 SlotIdx, FFM27FrameSlot& OutSlot, uint64& OutRetries)
{
	if (ViewPtr == nullptr)
	{
		return false;
	}

	const uint32 SafeIdx = SlotIdx % FM27_RING_SLOT_COUNT;
	const uint8* SlotAddr = ViewPtr + FM27_RING_OFFSET + static_cast<SIZE_T>(SafeIdx) * FM27_SLOT_BYTES;
	const volatile uint64* SeqPtr = reinterpret_cast<const volatile uint64*>(SlotAddr);

	constexpr int32 MaxRetries = 4;
	for (int32 Attempt = 0; Attempt < MaxRetries; ++Attempt)
	{
		const uint64 Seq1 = *SeqPtr;
		if (Seq1 == 0ULL || (Seq1 & 1ULL) != 0ULL)
		{
			++OutRetries;
			continue;
		}
		FPlatformMisc::MemoryBarrier();
		FMemory::Memcpy(&OutSlot, SlotAddr, sizeof(FFM27FrameSlot));
		FPlatformMisc::MemoryBarrier();
		const uint64 Seq2 = *SeqPtr;
		if (Seq1 == Seq2 && OutSlot.SlotSeq == Seq2)
		{
			return true;
		}
		++OutRetries;
	}

	++TearFailures;
	return false;
}

bool FFM27SharedMemoryReader::ValidateSlot(const FFM27FrameSlot& Slot)
{
	if ((Slot.FrameFlags & EFM27FrameFlags::BallValid) != 0u)
	{
		if (!IsFiniteVec3(Slot.Ball.Pos) || !IsValidUnitQuat(Slot.Ball.Rot))
		{
			return false;
		}
		if ((Slot.FrameFlags & EFM27FrameFlags::BallVelValid) != 0u && !IsFiniteVec3(Slot.Ball.Vel))
		{
			return false;
		}
	}

	if ((Slot.FrameFlags & EFM27FrameFlags::CameraValid) != 0u)
	{
		if (!IsFiniteVec3(Slot.Camera.Pos) || !IsValidUnitQuat(Slot.Camera.Rot)
			|| !IsFiniteFloat(Slot.Camera.VertFovDeg)
			|| !IsFiniteFloat(Slot.Camera.NearClip)
			|| !IsFiniteFloat(Slot.Camera.FarClip)
			|| !IsFiniteFloat(Slot.Camera.Aspect))
		{
			return false;
		}
	}

	uint16 PopCount = 0;
	for (uint32 i = 0; i < FM27_MAX_ENTITIES; ++i)
	{
		const uint64 Bit = 1ULL << i;
		if ((Slot.ActiveEntityMask & Bit) == 0ULL)
		{
			continue;
		}
		++PopCount;
		const FFM27EntityFrame& Ent = Slot.Entities[i];
		if ((Ent.EntityFlags & EFM27EntityFrameFlags::Valid) == 0u)
		{
			return false;
		}
		if (!IsFiniteVec3(Ent.RootPos) || !IsValidUnitQuat(Ent.RootRot))
		{
			return false;
		}
		for (uint32 b = 0; b < FM27_BONE_COUNT; ++b)
		{
			if (!IsFiniteVec3(&Ent.BonePos[b * 3]) || !IsValidUnitQuat(&Ent.BoneRot[b * 4]))
			{
				return false;
			}
		}
	}

	return PopCount == Slot.ActiveEntityCount;
}

void FFM27SharedMemoryReader::UpdateHzTracker(uint64 NewlyAcceptedFrames)
{
	HzWindowFrames += NewlyAcceptedFrames;
	const double NowSec = FPlatformTime::Seconds();
	const double Elapsed = NowSec - HzWindowStartSec;
	if (Elapsed >= 0.5)
	{
		MeasuredHz = static_cast<double>(HzWindowFrames) / Elapsed;
		HzWindowStartSec = NowSec;
		HzWindowFrames = 0;
	}
}

bool FFM27SharedMemoryReader::PollLatest(
	FFM27GlobalHeader& OutHeader,
	FFM27FrameSlot& OutSlot,
	bool& bOutNewFrame,
	bool& bOutMetaChanged,
	bool& bOutSessionRestarted)
{
	bOutNewFrame = false;
	bOutMetaChanged = false;
	bOutSessionRestarted = false;

	if (ViewPtr == nullptr)
	{
		return false;
	}

	if (!ReadHeaderSnapshot(OutHeader) || !ValidateHeader(OutHeader))
	{
		Disconnect();
		return false;
	}

	const double NowSec = FPlatformTime::Seconds();
	const bool bMatchActive = (OutHeader.StreamFlags & static_cast<uint32>(EFM27StreamFlags::MatchActive)) != 0u;
	if (OutHeader.LastHeartbeatMs != LastHeartbeatMs || !bMatchActive)
	{
		LastHeartbeatMs = OutHeader.LastHeartbeatMs;
		LastHeartbeatChangeSec = NowSec;
		bWriterHeartbeatTimedOut = false;
	}
	else if ((FramesReceived > 0ULL || bHasMeta) && (NowSec - LastHeartbeatChangeSec) > 3.5)
	{
		bWriterHeartbeatTimedOut = true;
	}
	LastStreamFlags = OutHeader.StreamFlags;

	if (bHasSessionId && OutHeader.SessionId != CurrentSessionId)
	{
		bOutSessionRestarted = true;
		ResetSessionState(true);
		CurrentSessionId = OutHeader.SessionId;
		LastHeartbeatMs = OutHeader.LastHeartbeatMs;
		LastHeartbeatChangeSec = NowSec;
		LastStreamFlags = OutHeader.StreamFlags;
	}
	else if (!bHasSessionId)
	{
		bHasSessionId = true;
		CurrentSessionId = OutHeader.SessionId;
	}

	uint64 LiveMetaSeq = 0;
	const bool bHaveMetaSeq = ReadMetaSeqSnapshot(LiveMetaSeq);
	const bool bMetaSeqChanged = bHaveMetaSeq && bHasMeta && (LiveMetaSeq != LastMetaSeq) && ((LiveMetaSeq & 1ULL) == 0ULL) && LiveMetaSeq > 0ULL;

	if (OutHeader.MatchGeneration > 0 && (!bHasMeta || OutHeader.MatchGeneration != CurrentMatchGeneration || bMetaSeqChanged))
	{
		FFM27MatchMetaBlock NewMeta{};
		uint64 Retries = 0;
		if (ReadMetaWithSeqlock(NewMeta, Retries))
		{
			SeqlockRetries += Retries;
			CachedMeta = NewMeta;
			bHasMeta = true;
			CurrentMatchGeneration = NewMeta.MatchGeneration;
			LastMetaSeq = NewMeta.MetaSeq;
			bOutMetaChanged = true;
		}
		else
		{
			SeqlockRetries += Retries;
		}
	}

	UpdateHzTracker(0);

	if (OutHeader.WriteSeq == 0ULL || OutHeader.WriteSeq == LastFrameSeq)
	{
		return true;
	}

	uint64 SlotRetries = 0;
	if (!ReadSlotWithSeqlock(OutHeader.LatestSlotIndex, OutSlot, SlotRetries))
	{
		SeqlockRetries += SlotRetries;
		return true;
	}
	SeqlockRetries += SlotRetries;

	if (OutSlot.MatchGeneration != CurrentMatchGeneration || OutSlot.FrameSeq == 0ULL || OutSlot.FrameSeq <= LastFrameSeq)
	{
		return true;
	}

	if (!ValidateSlot(OutSlot))
	{
		return true;
	}

	if (LastFrameSeq > 0ULL && OutSlot.FrameSeq > LastFrameSeq + 1ULL)
	{
		SkippedFrames += (OutSlot.FrameSeq - LastFrameSeq - 1ULL);
	}
	LastFrameSeq = OutSlot.FrameSeq;
	++FramesReceived;
	UpdateHzTracker(1);
	bOutNewFrame = true;
	return true;
}
