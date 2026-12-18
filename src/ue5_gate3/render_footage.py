"""Render real-speed, judder-free footage from a recorded FM27 clip: UE capture + encode in one command.

Why this exists: capture_motion_clip.py runs inside UnrealEditor-Cmd and cannot see the clip's slot times, and the free-running
replay_streamer.py cannot start mid-clip. This launcher reads the clip, picks the output frames by time, feeds the bridge
exactly the clip slots it needs (lock-step over a local socket, so nothing depends on timing and any range starts at once)
and then calls make_motion_video.py.

Time model: the clip has 16.5 Hz data frames. Output frame j shows clip time t_j = start + j / fps. The two data frames
around t_j are blended with alpha = (t_j - T_i) / (T_i+1 - T_i) by the bridge's own pose interpolation
(apply_pose_interpolation_for_test: bone slerp, root and ball lerp). One second of footage is one second of clip, at any fps.
Clip time has the clip's time cuts removed (a gap of more than 0.25 s in match_time, e.g. the 16 s jump at clip second 7.2 of
clip_20261128_010945 is a hard cut, not slow motion).

Usage (system Python 3.10 with numpy and Pillow):
  python render_footage.py --name test5 --start 18 --end 23
  python render_footage.py --name goal_run --start 10 --end 40 --views broadcast
  python render_footage.py --clip recordings/clip_xxx --info          # clip length and cuts, no render
Output: recordings/ue5/footage/<name>/<view>/frame_%06d.png + meta.json, and <name>_<view>.mp4 + _contact.jpg next to them.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from fm27_to_ue5.converter import read_fm27_clip  # noqa: E402
from fm27_to_ue5 import replay_streamer as rs  # noqa: E402
import run_broadcast_suite as suite  # noqa: E402  (same folder: memory guard and kill_tree)
import fm27_camera as fc  # noqa: E402  (same folder: recorded FM27 camera -> UE camera)
from fm27_to_ue5.live_bridge_schema import (  # noqa: E402
    HEADER_BYTES, MAGIC_U64, META_BYTES, META_OFFSET, RING_OFFSET, RING_SLOT_COUNT, SCHEMA_VERSION, SLOT_BYTES,
    TOTAL_BYTES, GlobalHeader, LiveStreamFlags, MatchMetaBlock,
)
import ctypes  # noqa: E402
import mmap  # noqa: E402

UE = Path("E:/Epic Games/UE_5.8/Engine/Binaries/Win64/UnrealEditor-Cmd.exe")
UPROJECT = ROOT / "ue5" / "FM27Gate2" / "FM27Gate2.uproject"
CAPTURE = ROOT / "src" / "ue5_gate3" / "capture_motion_clip.py"
VIDEO = ROOT / "src" / "ue5_gate3" / "make_motion_video.py"
DEFAULT_CLIP = ROOT / "recordings" / "clip_20261128_010945"
DEFAULT_UIDS = "0=14060325,1=14124634,12=14136117,13=14148163"  # same face-pack slots as run_broadcast_suite.py
CUT_S = 0.25  # match_time gap above this (or not increasing) is a hard cut
END_OVERSHOOT_S = 0.01  # --end above the clip total by at most this is clamped silently; beyond it is an error
UE_POLL_S = 5.0  # how often the memory guard and exit check run while UE renders
UE_BASE_TIMEOUT_S = 600.0  # UE wall-clock limit = base + UE_S_PER_FRAME_VIEW * steps * views
UE_S_PER_FRAME_VIEW = 3.0


def clip_timeline(match_times: np.ndarray) -> np.ndarray:
    """Continuous clip time per data frame, with cuts (gaps) taking zero time."""
    dt = np.diff(match_times.astype(np.float64))
    dt = np.where((dt > CUT_S) | (dt <= 0.0), 0.0, dt)
    return np.concatenate([[0.0], np.cumsum(dt)])


def floor_ms(seconds: float) -> float:
    """Floor to the millisecond; the 1e-6 ms term stops float noise (44.00599999) dropping a whole millisecond."""
    return math.floor(seconds * 1000.0 + 1e-6) / 1000.0


def blocking_processes() -> list[str]:
    """Running UnrealEditor*.exe or fm.exe processes. The Feeder zeroes Local\\FM27_LiveBridge_v2, so these must not run."""
    res = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True)
    if res.returncode != 0:
        raise SystemExit(f"cannot list processes (tasklist exit {res.returncode}); refusing to launch UnrealEditor-Cmd")
    names = set()
    for row in csv.reader(res.stdout.splitlines()):
        if row:
            low = row[0].lower()
            if low.startswith("unrealeditor") or low == "fm.exe":
                names.add(row[0])
    return sorted(names)


def ue_timeout_s(steps: int, views: int) -> float:
    return UE_BASE_TIMEOUT_S + UE_S_PER_FRAME_VIEW * steps * views


def run_ue_guarded(cmd: str | list[str], env: dict[str, str], timeout_s: float) -> tuple[int | None, str | None, float]:
    """Run UE, polling every UE_POLL_S. Returns (exit code, None, peak commit GB) on a normal exit, or (None, reason, peak)
    after killing the tree on timeout or when suite.memory_guard_reason trips for suite.MEM_GUARD_POLLS polls in a row.
    Any exception kills it too. The peak is the highest UE private commit seen at the polls."""
    proc = subprocess.Popen(cmd, cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + timeout_s
        bad_polls = 0
        peak = 0.0
        while True:
            try:
                return proc.wait(timeout=UE_POLL_S), None, peak
            except subprocess.TimeoutExpired:
                pass
            if time.monotonic() >= deadline:
                suite.kill_tree(proc)
                return None, f"timeout after {timeout_s:.0f} s", peak
            reason, ue, free, disk = suite.memory_guard_reason(proc.pid)
            peak = max(peak, ue or 0.0)
            bad_polls = bad_polls + 1 if reason else 0
            if bad_polls >= suite.MEM_GUARD_POLLS:
                suite.kill_tree(proc)
                return None, f"memory guard: {reason} (page-file drive free {disk} GB)", peak
    finally:
        if proc.poll() is None:
            suite.kill_tree(proc)


def build_plan(clip, start: float, end: float, fps: float, warmup_s: float, ball_advance_s: float = 0.0) -> dict:
    tp = clip_timeline(clip.match_times)
    n_slots = len(tp)
    total = float(tp[-1])
    if not (0.0 <= start < end <= total + 1e-9):
        raise SystemExit(f"range {start}..{end} s is outside the clip (0..{total:.3f} s of continuous clip time)")
    n_frames = int(round((end - start) * fps))
    n_warm = int(math.ceil(min(warmup_s, start) * fps))  # warm-up steps are simulated, not saved
    frames = []
    for j in range(-n_warm, n_frames):
        t = start + j / fps
        i = int(np.searchsorted(tp, t, side="right")) - 1
        i = min(max(i, 0), n_slots - 2)
        span = float(tp[i + 1] - tp[i])
        alpha = (t - float(tp[i])) / span if span > 1e-9 else 1.0
        frames.append({"j": j, "t": round(t, 6), "slot": i + 1, "alpha": round(min(max(alpha, 0.0), 1.0), 6)})
    first_slot = max(0, frames[0]["slot"] - 1 - int(math.ceil(0.6 * 16.5)))  # extra slots so foot lock starts settled
    return {
        "start_s": start, "end_s": end, "fps": fps, "frame_count": n_frames, "warm_frames": n_warm,
        "first_slot": first_slot, "last_slot": frames[-1]["slot"], "frames": frames,
        "slot_match_time": [round(float(x), 6) for x in clip.match_times[first_slot:frames[-1]["slot"] + 1]],
        "clip_total_s": total,
        "ball_advance_s": ball_advance_s,
    }


def add_fm27_cameras(plan: dict, clip, cam: fc.CameraFile, delay_s: float) -> None:
    """One recorded FM27 camera pose per plan frame, index-aligned with plan["frames"], in plan["cameras"]["fm27"].
    capture_motion_clip.footage_main applies each pose as is (location, rotator, horizontal FOV)."""
    track = fc.CameraTrack(cam.samples, [float(x) for x in clip.match_times], display_delay_s=delay_s)
    poses = track.poses([f["t"] for f in plan["frames"]])
    rows = [{"loc": [round(v, 4) for v in p.location_cm], "quat": [round(v, 8) for v in p.quat_xyzw],
             "rot": [round(v, 5) for v in p.rotator_deg], "hfov": round(p.hfov_deg, 5), "focal": round(p.focal_mm, 4),
             "is_cut": p.is_cut, "valid": p.valid} for p in poses]
    plan["cameras"] = {"fm27": rows}
    plan["camera_delay_s"] = delay_s
    saved = [(f, r) for f, r in zip(plan["frames"], rows) if f["j"] >= 0]
    invalid = [f["t"] for f, r in saved if not r["valid"]]
    cuts = [f["t"] for f, r in saved if r["is_cut"]]
    print(f"fm27 camera: {len(saved)} frames, {len(invalid)} without camera coverage (nearest pose held), "
          f"{len(cuts)} camera cut(s) at clip time {', '.join(f'{t:.3f} s' for t in cuts[:10]) or 'none'}")


class Feeder:
    """Writes clip slots into the bridge's shared-memory ring on request (same layout as replay_streamer.stream_clip)."""

    def __init__(self, clip, uids: dict[int, int] | None, stadium_id: int) -> None:
        self.clip = clip
        self.mm = mmap.mmap(-1, TOTAL_BYTES, tagname="Local\\FM27_LiveBridge_v2", access=mmap.ACCESS_WRITE)
        self.mm[:] = b"\x00" * TOTAL_BYTES
        self.lock = threading.Lock()
        self.hdr = GlobalHeader()
        h = self.hdr
        h.magic, h.version, h.header_bytes = MAGIC_U64, SCHEMA_VERSION, HEADER_BYTES
        h.meta_offset, h.meta_bytes, h.ring_offset, h.slot_bytes = META_OFFSET, META_BYTES, RING_OFFSET, SLOT_BYTES
        h.ring_slot_count, h.max_entities, h.bone_count = RING_SLOT_COUNT, rs.MAX_ENTITIES, rs.BONE_COUNT
        h.writer_pid, h.session_id, h.match_generation = 99999, int(time.time_ns()), 1
        h.stream_flags = int(LiveStreamFlags.MATCH_ACTIVE | LiveStreamFlags.STREAMING_ENABLED)
        h.total_bytes = TOTAL_BYTES
        self.mm[0:ctypes.sizeof(GlobalHeader)] = bytes(h)
        meta = rs.build_meta_block(clip, match_generation=1, meta_seq=2, override_unique_ids=uids, stadium_id=stadium_id)
        self.mm[META_OFFSET:META_OFFSET + ctypes.sizeof(MatchMetaBlock)] = bytes(meta)
        self.seq = 0
        self._hb = GlobalHeader.last_heartbeat_ms
        self._stop = False
        threading.Thread(target=self._heartbeat, daemon=True).start()

    def _heartbeat(self) -> None:
        while not self._stop:
            with self.lock:
                self.hdr.last_heartbeat_ms = int(time.monotonic() * 1000)
                off = self._hb.offset
                self.mm[off:off + self._hb.size] = bytes(self.hdr)[off:off + self._hb.size]
            time.sleep(0.1)

    def feed(self, idx: int) -> None:
        with self.lock:
            self.seq += 1
            seq = self.seq
            slot = rs.build_frame_slot(self.clip, idx, seq, match_generation=1)
            slot_idx = (seq - 1) % RING_SLOT_COUNT
            off = RING_OFFSET + slot_idx * SLOT_BYTES
            raw = bytearray(bytes(slot))
            self.mm[off:off + 8] = int(2 * seq - 1).to_bytes(8, "little")
            self.mm[off + 8:off + SLOT_BYTES] = raw[8:]
            self.mm[off:off + 8] = int(2 * seq).to_bytes(8, "little")
            self.hdr.write_seq = seq
            self.hdr.latest_slot_index = slot_idx
            self.hdr.last_heartbeat_ms = int(time.monotonic() * 1000)
            self.mm[0:ctypes.sizeof(GlobalHeader)] = bytes(self.hdr)

    def close(self) -> None:
        self._stop = True
        try:
            sf = GlobalHeader.stream_flags.offset
            self.mm[sf:sf + 4] = (0).to_bytes(4, "little")
        except Exception:
            pass
        self.mm.close()


def serve(feeder: Feeder, srv: socket.socket, stop: threading.Event) -> None:
    srv.settimeout(0.5)
    conn = None
    while conn is None and not stop.is_set():
        try:
            conn, _ = srv.accept()
        except socket.timeout:
            continue
    if conn is None:
        return
    conn.settimeout(0.5)
    buf = b""
    while not stop.is_set():
        try:
            data = conn.recv(256)
        except socket.timeout:
            continue
        except OSError:
            return
        if not data:
            return
        buf += data
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            if line.strip():
                feeder.feed(int(line))
                conn.sendall(b"ok\n")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--clip", type=Path, default=DEFAULT_CLIP, help="clip base path without .meta.json / .frames.bin")
    ap.add_argument("--name", help="output folder name under recordings/ue5/footage")
    ap.add_argument("--start", type=float, default=0.0, help="clip seconds (cuts removed); see --info")
    ap.add_argument("--end", type=float, help="clip seconds; default start + 5")
    ap.add_argument("--fps", type=float, default=60.0)
    ap.add_argument("--width", type=int, default=None, help="default 1920, or the camera file's size when fm27 is the only view")
    ap.add_argument("--height", type=int, default=None, help="default 1080, or the camera file's size when fm27 is the only view")
    ap.add_argument("--views", default="broadcast,side", help="comma list of broadcast, side, fm27")
    ap.add_argument("--camera", type=Path, default=None, help="FM27 camera file for view fm27; default <clip>.camera.bin")
    ap.add_argument("--cam-delay", type=float, default=0.0,
                    help="fm27 camera display delay in seconds (0, or one data interval 0.044 if FM27 shows one frame late)")
    ap.add_argument("--plan-only", action="store_true", help="write plan.json (with fm27 cameras) and exit; no UE launch")
    ap.add_argument("--ball-advance-s", type=float, default=0.0,
                    help="legacy clips only (refused when meta BallCentre is true): show the playback ball this many seconds "
                         "earlier to undo its lag; applied to clip ball arrays before any slot is built")
    ap.add_argument("--lighting", type=int, default=1, help="bridge SetLightingPreset index (1 = Day Clear)")
    ap.add_argument("--weather", type=int, default=1, help="bridge SetWeatherPreset index (1 = Clear)")
    ap.add_argument("--stadium", default="E:/Projects/fm27-renderer/stadiums/5114336")
    ap.add_argument("--stadium-id", type=int, default=5114336)
    ap.add_argument("--warmup", type=float, default=1.0, help="seconds of simulated (not saved) run-in before --start")
    ap.add_argument("--override-unique-ids", default=DEFAULT_UIDS)
    ap.add_argument("--out-root", type=Path, default=ROOT / "recordings" / "ue5" / "footage")
    ap.add_argument("--no-encode", action="store_true")
    ap.add_argument("--no-render", action="store_true", help="encode existing frames only")
    ap.add_argument("--info", action="store_true", help="print clip length and cuts, then exit")
    ap.add_argument("--mem-cap-gb", type=float, default=None,
                    help="override the UE private-commit kill cap (default suite.UE_COMMIT_CAP_GB); for testing the guard")
    ap.add_argument("--timeout", type=int, default=None,
                    help="UE wall-clock limit in seconds; default 600 + 3 s per frame step per view")
    args = ap.parse_args()

    if args.mem_cap_gb is not None:
        suite.UE_COMMIT_CAP_GB = args.mem_cap_gb
    clip = read_fm27_clip(args.clip.with_suffix(".meta.json"), args.clip.with_suffix(".frames.bin"))
    tp = clip_timeline(clip.match_times)
    if args.info:
        cuts = np.where(np.diff(clip.match_times.astype(np.float64)) > CUT_S)[0]
        print(f"{len(tp)} data frames, {floor_ms(float(tp[-1])):.3f} s of continuous clip time")
        for c in cuts:
            print(f"cut after data frame {c} at clip time {tp[c]:.3f} s: match_time jumps {np.diff(clip.match_times)[c]:.2f} s")
        return 0
    if not args.name:
        ap.error("--name is required")
    if args.ball_advance_s != 0.0:
        if clip.meta.get("BallCentre") is True:
            raise SystemExit(f"--ball-advance-s {args.ball_advance_s} refused: {args.clip.name} records the ball centre "
                             "(BallCentre true), so it needs no shift")
        rs.advance_ball(clip, args.ball_advance_s, tp)  # tp = clip_timeline(match_times), the renderer's time axis
        print(f"ball advanced by {args.ball_advance_s} s (legacy playback ball)")
    end = args.end if args.end is not None else args.start + 5.0
    total = float(tp[-1])
    if end > total + END_OVERSHOOT_S:
        raise SystemExit(f"--end {end} s is beyond the clip's {floor_ms(total):.3f} s of continuous clip time (see --info)")
    end = min(end, total)  # up to END_OVERSHOOT_S above the total is clamped silently
    views = [v.strip() for v in args.views.split(",") if v.strip()]
    cam_path = args.camera if args.camera is not None else args.clip.with_suffix(".camera.bin")
    cam = None
    if "fm27" in views:
        if not cam_path.exists():
            raise SystemExit(f"view fm27 needs the recorded camera file {cam_path} (written by the F9 clip recorder). "
                             "Pass --camera to point at another file, or drop fm27 from --views.")
        cam = fc.load_camera(cam_path)
        if not cam.samples:
            raise SystemExit(f"{cam_path} has no camera samples")
        if abs(cam.width / cam.height - 16 / 9) > 0.005:
            print(f"warning: camera file screen is {cam.width}x{cam.height}, not 16:9; the fm27 filmback is 16:9 "
                  "(vertical FOV is still exact, horizontal is not)")
    if args.width is None:
        args.width = cam.width if (cam is not None and views == ["fm27"]) else 1920
    if args.height is None:
        args.height = cam.height if (cam is not None and views == ["fm27"]) else 1080
    if abs(args.width / args.height - 16 / 9) > 0.005:
        print(f"warning: render size {args.width}x{args.height} is not 16:9")
    out = args.out_root / args.name
    out.mkdir(parents=True, exist_ok=True)
    plan_path = out / "plan.json"
    expected_frames = None  # per-view frame_*.png count to check after render
    if args.no_render and plan_path.exists():
        expected_frames = json.loads(plan_path.read_text(encoding="utf-8")).get("frame_count")

    if args.plan_only:
        plan = build_plan(clip, args.start, end, args.fps, args.warmup, args.ball_advance_s)
        if cam is not None:
            add_fm27_cameras(plan, clip, cam, args.cam_delay)
        plan_path.write_text(json.dumps(plan), encoding="utf-8")
        print(f"{plan['frame_count']} frames ({args.start}..{end} s at {args.fps} fps) planned in {plan_path}; UE not launched")
        return 0

    if not args.no_render:
        blockers = blocking_processes()
        if blockers:
            raise SystemExit(f"refusing to render: {', '.join(blockers)} running. The Feeder would overwrite the live shared memory "
                             "Local\\FM27_LiveBridge_v2. Close them and retry.")
        plan = build_plan(clip, args.start, end, args.fps, args.warmup, args.ball_advance_s)
        if cam is not None:
            add_fm27_cameras(plan, clip, cam, args.cam_delay)
        expected_frames = plan["frame_count"]
        plan_path.write_text(json.dumps(plan), encoding="utf-8")
        uids = {int(k): int(v) for k, v in (p.split("=") for p in args.override_unique_ids.split(",") if p.strip())}
        feeder = Feeder(clip, uids or None, args.stadium_id)
        feeder.feed(plan["first_slot"])
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        stop = threading.Event()
        th = threading.Thread(target=serve, args=(feeder, srv, stop), daemon=True)
        th.start()
        env = {**os.environ, "FM27_FOOTAGE_PLAN": str(plan_path), "FM27_FEED_PORT": str(port), "FM27_CLIP_TAG": args.name,
               "FM27_CLIP_OUT_ROOT": str(args.out_root), "FM27_CLIP_W": str(args.width), "FM27_CLIP_H": str(args.height),
               "FM27_CLIP_VIEWS": ",".join(views), "FM27_CLIP_LIGHT": str(args.lighting),
               "FM27_CLIP_WEATHER": str(args.weather), "FM27_CLIP_STADIUM": args.stadium}
        log = out / "ue.log"
        # -ExecCmds="py <file>" (not -ExecutePythonScript): the engine keeps ticking after the script returns, which
        # capture_motion_clip.run_footage needs to release per-frame render memory; the script quits the editor itself.
        cmd = (subprocess.list2cmdline([str(UE), str(UPROJECT)]) + f' -ExecCmds="py {CAPTURE.as_posix()}" '
               + subprocess.list2cmdline(["-dx12", "-unattended", "-nosplash", "-nopause", "-NoSound", f"-abslog={log}"]))
        print(f"{plan['frame_count']} frames ({args.start}..{end} s at {args.fps} fps), slots {plan['first_slot']}..{plan['last_slot']}, "
              f"views {views}; UE log {log}")
        t0 = time.time()
        timeout_s = args.timeout if args.timeout is not None else ue_timeout_s(len(plan["frames"]), len(views))
        try:
            rc, stop_reason, peak_gb = run_ue_guarded(cmd, env, timeout_s)  # kills the UE tree on timeout, memory guard or exception
        finally:
            stop.set()
            th.join(timeout=2)
            feeder.close()
        (out / "peak_commit_gb.txt").write_text(f"{peak_gb:.2f}\n", encoding="utf-8")
        if stop_reason:
            print(f"UE killed after {time.time() - t0:.0f} s (peak UE commit {peak_gb:.1f} GB): {stop_reason}", flush=True)
            return 1
        print(f"UE exit {rc} after {time.time() - t0:.0f} s, peak UE commit {peak_gb:.1f} GB (polled every {UE_POLL_S:.0f} s)", flush=True)
        text = log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""
        bad = [ln for ln in text.splitlines() if "Traceback" in ln or "LogPython: Error" in ln]
        if rc != 0 or bad:
            print("UE run failed:")
            for ln in bad[:12]:
                print("  " + ln[:300])
            return 1

    bad_views = []
    for v in views:
        d = out / v
        if expected_frames is not None:
            n = len(list(d.glob("frame_*.png")))
            if n != expected_frames:
                print(f"{v}: {n} frame_*.png in {d} but the plan has {expected_frames}; not encoding this view")
                bad_views.append(v)
                continue
        if not args.no_encode:
            subprocess.run([sys.executable, str(VIDEO), "--single", str(d), "--out", str(out / f"{args.name}_{v}.mp4"),
                            "--footage"], check=True)
    if bad_views:
        print(f"frame count mismatch in view(s): {', '.join(bad_views)}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
