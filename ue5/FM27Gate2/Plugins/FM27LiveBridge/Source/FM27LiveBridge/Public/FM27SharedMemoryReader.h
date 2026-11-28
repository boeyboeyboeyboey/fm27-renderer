#pragma once

#include "CoreMinimal.h"
#include "FM27LiveBridgeSchema.h"

/**
 * Lock-free Win32 read-only reader for the FM27 Stage 3A shared-memory ring buffer
 * (Local\FM27_LiveBridge_v1). Never creates a zombie file mapping when FM27 is closed.
 */
class FM27LIVEBRIDGE_API FFM27SharedMemoryReader
{
public:
	FFM27SharedMemoryReader() = default;
	~FFM27SharedMemoryReader();

	FFM27SharedMemoryReader(const FFM27SharedMemoryReader&) = delete;
	FFM27SharedMemoryReader& operator=(const FFM27SharedMemoryReader&) = delete;

	bool TryConnect(const TCHAR* MapName = FM27_LIVE_MAP_NAME);
	void Disconnect();
	bool IsConnected() const { return ViewPtr != nullptr; }

	/**
	 * Poll GlobalHeader and seqlock-read metadata/latest ring slot if new.
	 * Returns false only if disconnected (not an error if simply no new frame yet).
	 */
	bool PollLatest(
		FFM27GlobalHeader& OutHeader,
		FFM27FrameSlot& OutSlot,
		bool& bOutNewFrame,
		bool& bOutMetaChanged,
		bool& bOutSessionRestarted);

	const FFM27MatchMetaBlock& GetCachedMeta() const { return CachedMeta; }
	bool HasValidMeta() const { return bHasMeta; }

	uint64 GetFramesReceived() const { return FramesReceived; }
	uint64 GetSkippedFrames() const { return SkippedFrames; }
	uint64 GetSeqlockRetries() const { return SeqlockRetries; }
	uint64 GetTearFailures() const { return TearFailures; }
	uint64 GetSessionRestarts() const { return SessionRestarts; }
	double GetMeasuredHz() const { return MeasuredHz; }
	int64  GetLastHeartbeatMs() const { return LastHeartbeatMs; }
	uint64 GetLastFrameSeq() const { return LastFrameSeq; }
	uint32 GetLastStreamFlags() const { return LastStreamFlags; }
	bool   IsWriterHeartbeatTimedOut() const { return bWriterHeartbeatTimedOut; }

private:
	bool ReadHeaderSnapshot(FFM27GlobalHeader& OutHeader) const;
	bool ReadMetaSeqSnapshot(uint64& OutMetaSeq) const;
	bool ReadMetaWithSeqlock(FFM27MatchMetaBlock& OutMeta, uint64& OutRetries);
	bool ReadSlotWithSeqlock(uint32 SlotIdx, FFM27FrameSlot& OutSlot, uint64& OutRetries);

	static bool ValidateHeader(const FFM27GlobalHeader& Header);
	static bool ValidateSlot(const FFM27FrameSlot& Slot);

	void ResetSessionState(bool bCountRestart);
	void UpdateHzTracker(uint64 NewlyAcceptedFrames);

	void*        MappingHandle = nullptr;
	const uint8* ViewPtr = nullptr;

	FFM27MatchMetaBlock CachedMeta{};
	bool   bHasMeta = false;
	bool   bHasSessionId = false;
	uint64 CurrentSessionId = 0;
	uint32 CurrentMatchGeneration = 0;
	uint64 LastMetaSeq = 0;
	uint64 LastFrameSeq = 0;

	uint64 FramesReceived = 0;
	uint64 SkippedFrames = 0;
	uint64 SeqlockRetries = 0;
	uint64 TearFailures = 0;
	uint64 SessionRestarts = 0;
	int64  LastHeartbeatMs = 0;
	double LastHeartbeatChangeSec = 0.0;
	bool   bWriterHeartbeatTimedOut = false;
	uint32 LastStreamFlags = 0;

	double HzWindowStartSec = 0.0;
	uint64 HzWindowFrames = 0;
	double MeasuredHz = 0.0;
};
