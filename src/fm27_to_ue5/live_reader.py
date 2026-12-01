"""Standalone Python live shared-memory reader and verifier for FM27 Stage 3A."""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
import sys
import time
from typing import Dict, List, Optional, Tuple
import numpy as np

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from fm27_to_ue5.converter import quat_normalize, unity_pos_to_ue5_cm, unity_quat_to_ue5  # noqa: E402
from fm27_to_ue5.live_bridge_schema import (  # noqa: E402
    BONE_COUNT,
    BONE_INDICES_35,
    DEFAULT_MAP_NAME,
    MAGIC_U64,
    MAX_ENTITIES,
    META_BYTES,
    META_OFFSET,
    RING_OFFSET,
    RING_SLOT_COUNT,
    SCHEMA_VERSION,
    SLOT_BYTES,
    TOTAL_BYTES,
    FrameSlot,
    GlobalHeader,
    LiveEntityFrameFlags,
    LiveFrameFlags,
    LiveStreamFlags,
    MatchMetaBlock,
)

FILE_MAP_READ = 0x0004
_KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)

_KERNEL32.OpenFileMappingW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
_KERNEL32.OpenFileMappingW.restype = wintypes.HANDLE

_KERNEL32.MapViewOfFile.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.c_size_t,
]
_KERNEL32.MapViewOfFile.restype = ctypes.c_void_p

_KERNEL32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
_KERNEL32.UnmapViewOfFile.restype = wintypes.BOOL

_KERNEL32.CloseHandle.argtypes = [wintypes.HANDLE]
_KERNEL32.CloseHandle.restype = wintypes.BOOL


class ReadOnlySharedMemory:
    """Read-only Windows file mapping wrapper using OpenFileMappingW (never creates zombie mappings)."""

    def __init__(self, map_name: str, total_bytes: int = TOTAL_BYTES) -> None:
        self.map_name = map_name
        self.total_bytes = total_bytes
        self._handle: Optional[int] = None
        self._view_ptr: Optional[int] = None

    @classmethod
    def try_open(cls, map_name: str, total_bytes: int = TOTAL_BYTES) -> Optional["ReadOnlySharedMemory"]:
        handle = _KERNEL32.OpenFileMappingW(FILE_MAP_READ, False, map_name)
        if not handle:
            return None
        view_ptr = _KERNEL32.MapViewOfFile(handle, FILE_MAP_READ, 0, 0, total_bytes)
        if not view_ptr:
            err = ctypes.get_last_error()
            _KERNEL32.CloseHandle(handle)
            raise OSError(err, f"MapViewOfFile failed for {map_name!r}")
        obj = cls(map_name, total_bytes)
        obj._handle = int(handle)
        obj._view_ptr = int(view_ptr)
        return obj

    @property
    def base_address(self) -> int:
        if self._view_ptr is None:
            raise RuntimeError("Shared memory mapping is closed")
        return self._view_ptr

    def read_bytes(self, offset: int, size: int) -> bytes:
        if self._view_ptr is None:
            raise RuntimeError("Shared memory mapping is closed")
        if offset < 0 or size < 0 or offset + size > self.total_bytes:
            raise ValueError(f"Out-of-bounds read offset={offset} size={size} total={self.total_bytes}")
        return ctypes.string_at(self._view_ptr + offset, size)

    def close(self) -> None:
        if self._view_ptr is not None:
            _KERNEL32.UnmapViewOfFile(ctypes.c_void_p(self._view_ptr))
            self._view_ptr = None
        if self._handle is not None:
            _KERNEL32.CloseHandle(wintypes.HANDLE(self._handle))
            self._handle = None

    def __enter__(self) -> "ReadOnlySharedMemory":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


@dataclass
class FrameValidationResult:
    ok: bool
    nan_count: int
    bad_quat_count: int
    active_entities: int
    on_pitch_entities: int
    error: Optional[str] = None


def decode_c_utf8(raw_bytes) -> str:
    data = bytes(raw_bytes)
    nul = data.find(0)
    if nul >= 0:
        data = data[:nul]
    return data.decode("utf-8", errors="replace")


def validate_frame_slot(
    slot: FrameSlot,
    verify_ue5: bool = False,
    quat_tol: float = 1e-3,
) -> FrameValidationResult:
    """Validate finite floats and unit quaternions across ball, camera, and active entities."""
    nan_count = 0
    bad_quat_count = 0

    def check_finite(arr: np.ndarray) -> int:
        return int(np.count_nonzero(~np.isfinite(arr)))

    def check_quat_norms(quats: np.ndarray) -> int:
        norms = np.linalg.norm(quats, axis=-1)
        bad = (~np.isfinite(norms)) | (np.abs(norms - 1.0) > quat_tol)
        return int(np.count_nonzero(bad))

    flags = LiveFrameFlags(slot.frame_flags)
    if flags & LiveFrameFlags.BALL_VALID:
        b_pos = np.ctypeslib.as_array(slot.ball.pos).astype(np.float64)
        b_rot = np.ctypeslib.as_array(slot.ball.rot).astype(np.float64)
        nan_count += check_finite(b_pos) + check_finite(b_rot)
        bad_quat_count += check_quat_norms(b_rot[None, :])
        if flags & LiveFrameFlags.BALL_VEL_VALID:
            b_vel = np.ctypeslib.as_array(slot.ball.vel).astype(np.float64)
            nan_count += check_finite(b_vel)
        if verify_ue5:
            ue_b_pos = unity_pos_to_ue5_cm(b_pos)
            ue_b_rot = unity_quat_to_ue5(b_rot)
            nan_count += check_finite(ue_b_pos) + check_finite(ue_b_rot)

    if flags & LiveFrameFlags.CAMERA_VALID:
        c_pos = np.ctypeslib.as_array(slot.camera.pos).astype(np.float64)
        c_rot = np.ctypeslib.as_array(slot.camera.rot).astype(np.float64)
        c_scalar = np.array(
            [slot.camera.vert_fov_deg, slot.camera.near_clip, slot.camera.far_clip, slot.camera.aspect],
            dtype=np.float64,
        )
        nan_count += check_finite(c_pos) + check_finite(c_rot) + check_finite(c_scalar)
        bad_quat_count += check_quat_norms(c_rot[None, :])

    active_count = 0
    on_pitch_count = 0
    mask = int(slot.active_entity_mask)
    for idx in range(MAX_ENTITIES):
        if not (mask & (1 << idx)):
            continue
        ent = slot.entities[idx]
        eflags = LiveEntityFrameFlags(ent.entity_flags)
        if not (eflags & LiveEntityFrameFlags.VALID):
            return FrameValidationResult(
                ok=False,
                nan_count=nan_count,
                bad_quat_count=bad_quat_count,
                active_entities=active_count,
                on_pitch_entities=on_pitch_count,
                error=f"Entity {idx} bit set in ActiveEntityMask without Valid flag",
            )
        active_count += 1
        if eflags & LiveEntityFrameFlags.ON_PITCH:
            on_pitch_count += 1

        r_pos = np.ctypeslib.as_array(ent.root_pos).astype(np.float64)
        r_rot = np.ctypeslib.as_array(ent.root_rot).astype(np.float64)
        b_pos = np.ctypeslib.as_array(ent.bone_pos).reshape(BONE_COUNT, 3).astype(np.float64)
        b_rot = np.ctypeslib.as_array(ent.bone_rot).reshape(BONE_COUNT, 4).astype(np.float64)

        nan_count += check_finite(r_pos) + check_finite(r_rot) + check_finite(b_pos) + check_finite(b_rot)
        bad_quat_count += check_quat_norms(r_rot[None, :]) + check_quat_norms(b_rot)

        if verify_ue5:
            ue_r_pos = unity_pos_to_ue5_cm(r_pos)
            ue_r_rot = unity_quat_to_ue5(r_rot)
            ue_b_pos = unity_pos_to_ue5_cm(b_pos)
            ue_b_rot = unity_quat_to_ue5(b_rot)
            nan_count += (
                check_finite(ue_r_pos)
                + check_finite(ue_r_rot)
                + check_finite(ue_b_pos)
                + check_finite(ue_b_rot)
            )

    if active_count != int(slot.active_entity_count):
        return FrameValidationResult(
            ok=False,
            nan_count=nan_count,
            bad_quat_count=bad_quat_count,
            active_entities=active_count,
            on_pitch_entities=on_pitch_count,
            error=f"ActiveEntityCount={slot.active_entity_count} != mask popcount={active_count}",
        )

    ok = nan_count == 0 and bad_quat_count == 0
    err = None if ok else f"nan_count={nan_count}, bad_quat_count={bad_quat_count}"
    return FrameValidationResult(
        ok=ok,
        nan_count=nan_count,
        bad_quat_count=bad_quat_count,
        active_entities=active_count,
        on_pitch_entities=on_pitch_count,
        error=err,
    )


class LiveBridgeReader:
    """Lock-free seqlock reader for Local\\FM27_LiveBridge_v2."""

    def __init__(self, map_name: str = DEFAULT_MAP_NAME, max_retries: int = 3) -> None:
        self.map_name = map_name
        self.max_retries = max_retries
        self._shm: Optional[ReadOnlySharedMemory] = None
        self.session_id: Optional[int] = None
        self.match_generation: Optional[int] = None
        self.last_meta_seq: int = 0
        self.last_frame_seq: int = 0
        self.tear_retries: int = 0
        self.tear_failures: int = 0
        self.skipped_frames: int = 0
        self.session_restarts: int = 0

    def connect(self, timeout_s: float = 0.0, poll_interval_s: float = 0.05) -> bool:
        deadline = time.perf_counter() + timeout_s
        while True:
            if self._shm is not None:
                return True
            shm = ReadOnlySharedMemory.try_open(self.map_name, TOTAL_BYTES)
            if shm is not None:
                hdr = GlobalHeader.from_buffer_copy(shm.read_bytes(0, ctypes.sizeof(GlobalHeader)))
                if hdr.magic == MAGIC_U64 and hdr.version == SCHEMA_VERSION and hdr.total_bytes == TOTAL_BYTES:
                    self._shm = shm
                    return True
                shm.close()
            if time.perf_counter() >= deadline:
                return False
            time.sleep(poll_interval_s)

    def close(self) -> None:
        if self._shm is not None:
            self._shm.close()
            self._shm = None

    def __enter__(self) -> "LiveBridgeReader":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def read_header(self) -> GlobalHeader:
        if self._shm is None:
            raise RuntimeError("Not connected")
        hdr = GlobalHeader.from_buffer_copy(self._shm.read_bytes(0, ctypes.sizeof(GlobalHeader)))
        if hdr.magic != MAGIC_U64:
            raise ValueError(f"Invalid header magic: 0x{hdr.magic:016X}")
        if hdr.version != SCHEMA_VERSION:
            raise ValueError(f"Unsupported schema version: {hdr.version}")
        if hdr.total_bytes != TOTAL_BYTES:
            raise ValueError(f"Unexpected total_bytes: {hdr.total_bytes} != {TOTAL_BYTES}")
        return hdr

    def read_metadata(self) -> Optional[MatchMetaBlock]:
        if self._shm is None:
            raise RuntimeError("Not connected")
        base = self._shm.base_address
        for _ in range(self.max_retries):
            seq1 = ctypes.c_uint64.from_address(base + META_OFFSET).value
            if seq1 == 0 or (seq1 & 1) != 0:
                self.tear_retries += 1
                continue
            buf = self._shm.read_bytes(META_OFFSET, META_BYTES)
            seq2 = ctypes.c_uint64.from_address(base + META_OFFSET).value
            if seq1 == seq2:
                meta = MatchMetaBlock.from_buffer_copy(buf)
                if tuple(meta.bone_indices) != BONE_INDICES_35:
                    raise ValueError(f"Bone index table mismatch: {tuple(meta.bone_indices)}")
                self.last_meta_seq = int(seq2)
                self.match_generation = int(meta.match_generation)
                return meta
            self.tear_retries += 1
        self.tear_failures += 1
        return None

    def _read_slot_seqlock(self, slot_index: int) -> Optional[FrameSlot]:
        if self._shm is None:
            raise RuntimeError("Not connected")
        slot_offset = RING_OFFSET + (slot_index % RING_SLOT_COUNT) * SLOT_BYTES
        base = self._shm.base_address
        for _ in range(self.max_retries):
            seq1 = ctypes.c_uint64.from_address(base + slot_offset).value
            if seq1 == 0 or (seq1 & 1) != 0:
                self.tear_retries += 1
                continue
            buf = self._shm.read_bytes(slot_offset, SLOT_BYTES)
            seq2 = ctypes.c_uint64.from_address(base + slot_offset).value
            if seq1 == seq2:
                slot = FrameSlot.from_buffer_copy(buf)
                if slot.slot_seq != seq2:
                    self.tear_retries += 1
                    continue
                return slot
            self.tear_retries += 1
        self.tear_failures += 1
        return None

    def poll_latest(self) -> Tuple[GlobalHeader, Optional[MatchMetaBlock], Optional[FrameSlot], bool]:
        """Poll header, reload metadata if needed, and read latest frame if new.

        Returns (header, metadata_if_reloaded, frame_slot_if_new, session_restarted).
        """
        hdr = self.read_header()
        restarted = False
        if self.session_id is not None and hdr.session_id != self.session_id:
            restarted = True
            self.session_restarts += 1
            self.last_frame_seq = 0
            self.last_meta_seq = 0
            self.match_generation = None
        self.session_id = int(hdr.session_id)

        meta_reloaded: Optional[MatchMetaBlock] = None
        if hdr.match_generation > 0 and (
            self.match_generation is None or hdr.match_generation != self.match_generation
        ):
            meta_reloaded = self.read_metadata()

        write_seq = int(hdr.write_seq)
        if write_seq == 0 or write_seq == self.last_frame_seq:
            return hdr, meta_reloaded, None, restarted

        slot = self._read_slot_seqlock(int(hdr.latest_slot_index))
        if slot is None:
            return hdr, meta_reloaded, None, restarted

        fseq = int(slot.frame_seq)
        if fseq <= self.last_frame_seq:
            return hdr, meta_reloaded, None, restarted
        if self.last_frame_seq > 0 and fseq > self.last_frame_seq + 1:
            self.skipped_frames += fseq - self.last_frame_seq - 1
        self.last_frame_seq = fseq
        return hdr, meta_reloaded, slot, restarted


def run_cli(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Live reader & verifier for FM27 shared-memory bridge.")
    parser.add_argument("--map-name", default=DEFAULT_MAP_NAME)
    parser.add_argument("--duration", type=float, default=30.0, help="Seconds to monitor after first frame.")
    parser.add_argument("--connect-timeout", type=float, default=30.0, help="Seconds to wait for mapping.")
    parser.add_argument("--verify-ue5", action="store_true", help="Also verify FM27->UE5 coordinate conversion.")
    parser.add_argument("--quiet", action="store_true", help="Suppress 1-second periodic summaries.")
    args = parser.parse_args(argv)

    with LiveBridgeReader(args.map_name) as reader:
        print(f"Waiting for shared memory {args.map_name!r} (timeout {args.connect_timeout:.1f}s)...")
        if not reader.connect(timeout_s=args.connect_timeout):
            print("FAIL: shared memory mapping not found (is FM27 running with Stage 3A plugin?)")
            return 2

        print("Connected to mapping. Waiting for live match frames...")
        start_wall: Optional[float] = None
        last_report = time.perf_counter()
        prev_arrival: Optional[float] = None
        intervals_ms: List[float] = []

        received_frames = 0
        nan_total = 0
        bad_quat_total = 0
        validation_errors = 0
        latest_meta: Optional[MatchMetaBlock] = None
        latest_slot: Optional[FrameSlot] = None
        latest_val: Optional[FrameValidationResult] = None

        while True:
            now = time.perf_counter()
            if start_wall is not None and (now - start_wall) >= args.duration:
                break
            if start_wall is None and (now - last_report) >= args.connect_timeout:
                print("FAIL: connected to mapping, but no live frames arrived before timeout.")
                return 3

            hdr, meta, slot, restarted = reader.poll_latest()
            if restarted and not args.quiet:
                print(f"[INFO] Writer session restarted (sessionId=0x{hdr.session_id:016X})")
            if meta is not None:
                latest_meta = meta
                if not args.quiet:
                    print(
                        f"[META] gen={meta.match_generation} pitch={meta.pitch_length:.1f}x{meta.pitch_width:.1f}m "
                        f"entities={meta.entity_descriptor_count}"
                    )

            if slot is not None:
                if start_wall is None:
                    start_wall = now
                    last_report = now
                if prev_arrival is not None:
                    intervals_ms.append((now - prev_arrival) * 1000.0)
                prev_arrival = now

                res = validate_frame_slot(slot, verify_ue5=args.verify_ue5)
                received_frames += 1
                nan_total += res.nan_count
                bad_quat_total += res.bad_quat_count
                if not res.ok:
                    validation_errors += 1
                latest_slot = slot
                latest_val = res

                if not args.quiet and (now - last_report) >= 1.0:
                    elapsed = max(1e-6, now - start_wall)
                    hz = received_frames / elapsed
                    bpos = tuple(round(float(v), 2) for v in slot.ball.pos)
                    fov = float(slot.camera.vert_fov_deg)
                    print(
                        f"[{elapsed:5.1f}s] frames={received_frames} ({hz:5.1f} Hz) "
                        f"seq={slot.frame_seq} clock={slot.clock_minutes}:{slot.clock_seconds:02d} "
                        f"score={slot.home_goals}-{slot.away_goals} active={res.active_entities} "
                        f"onPitch={res.on_pitch_entities} ball={bpos} fov={fov:.1f} "
                        f"tears={reader.tear_retries} skip={reader.skipped_frames}"
                    )
                    last_report = now
            else:
                time.sleep(0.001)

        elapsed = max(1e-6, (time.perf_counter() - start_wall) if start_wall is not None else 0.0)
        avg_hz = received_frames / elapsed if received_frames else 0.0
        p50 = float(np.percentile(intervals_ms, 50)) if intervals_ms else 0.0
        p95 = float(np.percentile(intervals_ms, 95)) if intervals_ms else 0.0

        print("\n=== Stage 3A Live Reader Summary ===")
        print(f"Map: {args.map_name}")
        print(f"Frames received: {received_frames} over {elapsed:.2f}s ({avg_hz:.2f} Hz)")
        print(f"Inter-frame ms: p50={p50:.2f} ms, p95={p95:.2f} ms")
        print(
            f"Seqlock retries={reader.tear_retries}, tear_failures={reader.tear_failures}, "
            f"skipped_frames={reader.skipped_frames}, restarts={reader.session_restarts}"
        )
        print(f"Validation: nan_total={nan_total}, bad_quat_total={bad_quat_total}, errors={validation_errors}")
        if latest_meta is not None and latest_slot is not None and latest_val is not None:
            print(
                f"Latest state: clock={latest_slot.clock_minutes}:{latest_slot.clock_seconds:02d} "
                f"score={latest_slot.home_goals}-{latest_slot.away_goals} "
                f"active={latest_val.active_entities} onPitch={latest_val.on_pitch_entities} "
                f"fov={latest_slot.camera.vert_fov_deg:.2f}"
            )

        passed = received_frames > 0 and nan_total == 0 and bad_quat_total == 0 and validation_errors == 0
        print("VERDICT:", "PASS" if passed else "FAIL")
        return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(run_cli())
