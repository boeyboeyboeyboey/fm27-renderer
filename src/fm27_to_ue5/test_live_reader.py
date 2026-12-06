"""Automated tests for Stage 3A shared-memory schema, live reader, and replay streamer."""

from __future__ import annotations

import ctypes
import mmap
from pathlib import Path
import re
import sys
import unittest
import numpy as np

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from fm27_to_ue5.converter import read_fm27_clip  # noqa: E402
from fm27_to_ue5.live_bridge_schema import (  # noqa: E402
    BONE_COUNT,
    BONE_INDICES_35,
    ENTITY_APPEARANCE_BYTES,
    HEADER_BYTES,
    MAGIC_U64,
    MAX_ENTITIES,
    META_BYTES,
    META_OFFSET,
    RING_OFFSET,
    RING_SLOT_COUNT,
    SCHEMA_VERSION,
    SLOT_BYTES,
    TOTAL_BYTES,
    EntityAppearance,
    EntityDescriptor,
    EntityFrame,
    FrameSlot,
    GlobalHeader,
    KitColorsBlock,
    LiveEntityAppearanceFlags,
    LiveEntityFrameFlags,
    LiveEntityKindCode,
    LiveFrameFlags,
    LiveStreamFlags,
    MatchMetaBlock,
)
from fm27_to_ue5.live_reader import (  # noqa: E402
    LiveBridgeReader,
    ReadOnlySharedMemory,
    decode_c_utf8,
    validate_frame_slot,
)
from fm27_to_ue5.replay_streamer import build_frame_slot, build_meta_block  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
CLIP_010945 = REPO_ROOT / "recordings" / "clip_20261128_010945"
CS_SCHEMA_PATH = REPO_ROOT / "src" / "FM27Gate1Probe" / "LiveBridgeSchema.cs"


class LiveBridgeTests(unittest.TestCase):
    def test_schema_parity_with_csharp(self) -> None:
        self.assertEqual(ctypes.sizeof(GlobalHeader), 256)
        self.assertEqual(ctypes.sizeof(KitColorsBlock), 80)
        self.assertEqual(ctypes.sizeof(EntityDescriptor), 72)
        self.assertEqual(ctypes.sizeof(EntityAppearance), 64)
        self.assertEqual(ENTITY_APPEARANCE_BYTES, 64)
        self.assertEqual(ctypes.sizeof(MatchMetaBlock), 8192)
        self.assertEqual(MatchMetaBlock.stadium_id.offset, 4048)
        self.assertEqual(MatchMetaBlock.home_outfield_kit_type.offset, 4052)
        self.assertEqual(MatchMetaBlock.away_goalkeeper_kit_type.offset, 4055)
        self.assertEqual(MatchMetaBlock.precipitation_type.offset, 4056)
        self.assertEqual(MatchMetaBlock.precipitation_intensity.offset, 4060)
        self.assertEqual(MatchMetaBlock.entity_appearances.offset, 4096)
        self.assertEqual(ctypes.sizeof(EntityFrame), 1024)
        self.assertEqual(ctypes.sizeof(FrameSlot), 51456)
        self.assertEqual(TOTAL_BYTES, 420096)
        self.assertEqual(SCHEMA_VERSION, 2)
        self.assertEqual(len(BONE_INDICES_35), 35)

        cs_text = CS_SCHEMA_PATH.read_text(encoding="utf-8")
        self.assertIn("TotalBytes = HeaderBytes + MetaBytes + (RingSlotCount * SlotBytes); // 420096", cs_text)
        self.assertIn("SchemaVersion = 2;", cs_text)
        self.assertIn("EntityAppearanceBytes = 64;", cs_text)
        cpp_text = (
            REPO_ROOT
            / "ue5"
            / "FM27Gate2"
            / "Plugins"
            / "FM27LiveBridge"
            / "Source"
            / "FM27LiveBridge"
            / "Public"
            / "FM27LiveBridgeSchema.h"
        ).read_text(encoding="utf-8")
        self.assertIn("FM27_SCHEMA_VERSION = 2u;", cpp_text)
        self.assertIn("FM27_TOTAL_BYTES = 420096LL;", cpp_text)
        self.assertIn("FM27_ENTITY_APPEARANCE_BYTES = 64u;", cpp_text)
        m = re.search(r"BoneIndices35\s*=\s*\{([^}]+)\}", cs_text, re.DOTALL)
        self.assertIsNotNone(m)
        cs_bones = tuple(int(tok) for tok in re.findall(r"\d+", m.group(1)))
        self.assertEqual(cs_bones, BONE_INDICES_35)

    def test_nonexistent_mapping_does_not_create_zombie(self) -> None:
        map_name = r"Local\FM27_LiveBridge_DoesNotExist_Test"
        self.assertIsNone(ReadOnlySharedMemory.try_open(map_name))
        with LiveBridgeReader(map_name) as reader:
            self.assertFalse(reader.connect(timeout_s=0.05, poll_interval_s=0.01))
        self.assertIsNone(ReadOnlySharedMemory.try_open(map_name))

    def test_real_clip_roundtrip_and_ue5_validation(self) -> None:
        if not CLIP_010945.with_suffix(".frames.bin").exists():
            self.skipTest("Gate 1 clip not found locally")

        clip = read_fm27_clip(
            CLIP_010945.with_suffix(".meta.json"),
            CLIP_010945.with_suffix(".frames.bin"),
        )
        map_name = r"Local\FM27_LiveBridge_UnitRoundtrip"
        mm = mmap.mmap(-1, TOTAL_BYTES, tagname=map_name, access=mmap.ACCESS_WRITE)
        try:
            mm[:] = b"\x00" * TOTAL_BYTES
            hdr = GlobalHeader(
                magic=MAGIC_U64,
                version=SCHEMA_VERSION,
                header_bytes=HEADER_BYTES,
                meta_offset=META_OFFSET,
                meta_bytes=META_BYTES,
                ring_offset=RING_OFFSET,
                slot_bytes=SLOT_BYTES,
                ring_slot_count=RING_SLOT_COUNT,
                max_entities=MAX_ENTITIES,
                bone_count=BONE_COUNT,
                writer_pid=1234,
                session_id=0xABCDEF01,
                match_generation=1,
                stream_flags=int(LiveStreamFlags.MATCH_ACTIVE | LiveStreamFlags.STREAMING_ENABLED),
                total_bytes=TOTAL_BYTES,
            )
            mm[0 : ctypes.sizeof(GlobalHeader)] = bytes(hdr)
            meta = build_meta_block(clip, match_generation=1, meta_seq=2)
            mm[META_OFFSET : META_OFFSET + META_BYTES] = bytes(meta)

            with LiveBridgeReader(map_name) as reader:
                self.assertTrue(reader.connect(timeout_s=0.5))
                for f_idx in range(10):
                    seq = f_idx + 1
                    slot_idx = (seq - 1) % RING_SLOT_COUNT
                    slot_off = RING_OFFSET + slot_idx * SLOT_BYTES
                    slot = build_frame_slot(clip, f_idx, seq, match_generation=1)
                    raw_slot = bytes(slot)
                    mm[slot_off : slot_off + 8] = int(2 * seq - 1).to_bytes(8, "little")
                    mm[slot_off + 8 : slot_off + SLOT_BYTES] = raw_slot[8:]
                    mm[slot_off : slot_off + 8] = int(2 * seq).to_bytes(8, "little")
                    hdr.write_seq = seq
                    hdr.latest_slot_index = slot_idx
                    mm[0 : ctypes.sizeof(GlobalHeader)] = bytes(hdr)

                    _, reloaded_meta, read_slot, restarted = reader.poll_latest()
                    self.assertFalse(restarted)
                    if f_idx == 0:
                        self.assertIsNotNone(reloaded_meta)
                        self.assertAlmostEqual(reloaded_meta.pitch_length, 105.0, places=3)
                        self.assertAlmostEqual(reloaded_meta.pitch_width, 68.0, places=3)
                        players = [
                            decode_c_utf8(reloaded_meta.entities[i].shirt_name_utf8)
                            for i in range(reloaded_meta.entity_descriptor_count)
                            if reloaded_meta.entities[i].kind == LiveEntityKindCode.PLAYER
                        ]
                        self.assertGreaterEqual(len(players), 22)
                        player_skins = {
                            int(reloaded_meta.entity_appearances[i].skin_tone)
                            for i in range(reloaded_meta.entity_descriptor_count)
                            if reloaded_meta.entities[i].kind == LiveEntityKindCode.PLAYER
                            and (reloaded_meta.entity_appearances[i].appearance_flags & LiveEntityAppearanceFlags.HAS_APPEARANCE_DATA)
                        }
                        self.assertGreater(len(player_skins), 1)
                        self.assertTrue(all(0 <= s < 20 for s in player_skins))
                    else:
                        self.assertIsNone(reloaded_meta)

                    self.assertIsNotNone(read_slot)
                    self.assertEqual(read_slot.frame_seq, seq)
                    res = validate_frame_slot(read_slot, verify_ue5=True)
                    self.assertTrue(res.ok, res.error)
                    self.assertEqual(res.nan_count, 0)
                    self.assertEqual(res.bad_quat_count, 0)
                    on_pitch_players = sum(
                        1
                        for i in range(MAX_ENTITIES)
                        if (read_slot.entities[i].entity_flags & LiveEntityFrameFlags.IS_PLAYER)
                        and (read_slot.entities[i].entity_flags & LiveEntityFrameFlags.ON_PITCH)
                    )
                    self.assertEqual(on_pitch_players, 22)
                    self.assertGreaterEqual(res.on_pitch_entities, 22)
        finally:
            mm.close()

    def test_seqlock_tear_and_session_restart_and_bad_float_detection(self) -> None:
        map_name = r"Local\FM27_LiveBridge_UnitSeqlock"
        mm = mmap.mmap(-1, TOTAL_BYTES, tagname=map_name, access=mmap.ACCESS_WRITE)
        try:
            mm[:] = b"\x00" * TOTAL_BYTES
            hdr = GlobalHeader(
                magic=MAGIC_U64,
                version=SCHEMA_VERSION,
                header_bytes=HEADER_BYTES,
                meta_offset=META_OFFSET,
                meta_bytes=META_BYTES,
                ring_offset=RING_OFFSET,
                slot_bytes=SLOT_BYTES,
                ring_slot_count=RING_SLOT_COUNT,
                max_entities=MAX_ENTITIES,
                bone_count=BONE_COUNT,
                writer_pid=100,
                session_id=111,
                match_generation=1,
                stream_flags=int(LiveStreamFlags.MATCH_ACTIVE | LiveStreamFlags.STREAMING_ENABLED),
                write_seq=1,
                latest_slot_index=0,
                total_bytes=TOTAL_BYTES,
            )
            mm[0 : ctypes.sizeof(GlobalHeader)] = bytes(hdr)

            meta = MatchMetaBlock(meta_seq=2, match_generation=1, entity_descriptor_count=1, pitch_length=105.0, pitch_width=68.0)
            for i, b in enumerate(BONE_INDICES_35):
                meta.bone_indices[i] = b
            mm[META_OFFSET : META_OFFSET + META_BYTES] = bytes(meta)

            # Write slot 0 with odd (in-flight) seqlock
            slot = FrameSlot()
            slot.slot_seq = 1  # odd!
            slot.frame_seq = 1
            slot.frame_flags = int(LiveFrameFlags.BALL_VALID)
            slot.ball.rot[3] = 1.0
            mm[RING_OFFSET : RING_OFFSET + SLOT_BYTES] = bytes(slot)

            with LiveBridgeReader(map_name, max_retries=2) as reader:
                self.assertTrue(reader.connect(timeout_s=0.5))
                _, loaded_meta, read_slot, _ = reader.poll_latest()
                self.assertIsNotNone(loaded_meta)
                self.assertIsNone(read_slot)
                self.assertEqual(reader.tear_failures, 1)

                # Now complete slot 0 with even seqlock and verify read succeeds
                slot.slot_seq = 2
                mm[RING_OFFSET : RING_OFFSET + 8] = (2).to_bytes(8, "little")
                _, _, read_slot, restarted = reader.poll_latest()
                self.assertFalse(restarted)
                self.assertIsNotNone(read_slot)
                self.assertTrue(validate_frame_slot(read_slot).ok)

                # Simulate session restart with lower frame_seq=1 and new generation=2
                hdr.session_id = 222
                hdr.match_generation = 2
                hdr.write_seq = 1
                hdr.latest_slot_index = 0
                meta.meta_seq = 4
                meta.match_generation = 2
                mm[META_OFFSET : META_OFFSET + META_BYTES] = bytes(meta)
                mm[0 : ctypes.sizeof(GlobalHeader)] = bytes(hdr)
                _, meta2, read_slot2, restarted2 = reader.poll_latest()
                self.assertTrue(restarted2)
                self.assertIsNotNone(meta2)
                self.assertEqual(meta2.match_generation, 2)
                self.assertIsNotNone(read_slot2)

            # Validator must reject NaNs and non-unit quaternions
            bad_slot = FrameSlot()
            bad_slot.frame_flags = int(LiveFrameFlags.BALL_VALID)
            bad_slot.ball.pos[0] = float("nan")
            bad_slot.ball.rot[3] = 0.2
            bad_res = validate_frame_slot(bad_slot)
            self.assertFalse(bad_res.ok)
            self.assertEqual(bad_res.nan_count, 1)
            self.assertEqual(bad_res.bad_quat_count, 1)
        finally:
            mm.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
