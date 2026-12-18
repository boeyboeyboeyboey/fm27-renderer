#!/usr/bin/env python3
"""Screen recorder for FM27 comparison footage (stdlib only, ffmpeg via subprocess).

Watch mode (default): waits for a new clip_*.frames.bin in the recordings folder
(written by the FM27 plugin on F9). On a new clip it starts ffmpeg (ddagrab +
h264_nvenc) on the monitor. It stops when clip_*.meta.json appears, when fm.exe has
been gone for 5 s, or after a 20 min safety cap. Pauses in the match do not stop it.
MKV to MP4 remux and ffprobe run on a background thread, so the next clip starts at once.

Manual mode: --now NAME records immediately until Ctrl+C or --seconds N.

Outputs go to <dir>/screen/<clipbase>.mp4 (MKV kept only if remux fails),
<clipbase>.json (timing, ffmpeg command, ffprobe summary) and
<clipbase>.ffmpeg.log (ffmpeg stderr).

Usage:
  python screen_recorder.py
  python screen_recorder.py --dir "E:\\Projects\\fm27-renderer\\recordings" --monitor 0
  python screen_recorder.py --now test10 --seconds 10
  python screen_recorder.py --dir <scratch>  --now test   (no --seconds: Ctrl+C to stop)

ffmpeg: FFMPEG_EXE env var, else E:\\ffmpeg\\ffmpeg-master-latest-win64-gpl\\bin\\ffmpeg.exe.
Test hook: FM27_REC_FAKE_FM_RUNNING=1 or 0 replaces the fm.exe process check.
"""
import argparse
import contextlib
import csv
import glob
import io
import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time

DEFAULT_FFMPEG = r"E:\ffmpeg\ffmpeg-master-latest-win64-gpl\bin\ffmpeg.exe"
DEFAULT_DIR = r"E:\Projects\fm27-renderer\recordings"
POLL_S = 0.25
FM_IMAGE = "fm.exe"
FM_CHECK_S = 2.0
FM_GONE_S = 5.0
SAFETY_CAP_S = 20 * 60.0
STOP_WAIT_S = 15.0
LOCK_NAME = ".capture.lock"
CLIP_SUFFIX = ".frames.bin"
PYTHON_IMAGES = ("python.exe", "py.exe")
FAKE_FM_ENV = "FM27_REC_FAKE_FM_RUNNING"
CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
_remux_q = queue.Queue()


def ffmpeg_path():
    return os.environ.get("FFMPEG_EXE") or DEFAULT_FFMPEG


def ffprobe_path():
    cand = os.path.join(os.path.dirname(ffmpeg_path()), "ffprobe.exe")
    return cand if os.path.exists(cand) else "ffprobe"


def build_cmd(monitor, mkv_path):
    return [
        ffmpeg_path(), "-hide_banner", "-y",
        "-f", "lavfi",
        "-i", f"ddagrab=output_idx={monitor}:framerate=60:draw_mouse=0",
        "-c:v", "h264_nvenc", "-preset", "p1", "-tune", "hq",
        "-rc", "vbr", "-cq", "19", "-b:v", "0", "-g", "120",
        "-progress", "pipe:1", "-stats_period", "0.1",
        mkv_path,
    ]


def probe(path):
    cmd = [ffprobe_path(), "-v", "error", "-select_streams", "v:0",
           "-show_entries", "stream=width,height,avg_frame_rate,pix_fmt,color_transfer",
           "-show_entries", "format=duration,size",
           "-of", "json", path]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True)
        data = json.loads(r.stdout or "{}")
    except (OSError, ValueError) as e:
        return {"probe_error": str(e)}
    streams = data.get("streams") or [{}]
    s = streams[0]
    fmt = data.get("format") or {}
    fps = None
    afr = s.get("avg_frame_rate")
    if afr and "/" in afr:
        num, den = afr.split("/")
        if float(den) != 0:
            fps = round(float(num) / float(den), 3)
    return {
        "width": s.get("width"), "height": s.get("height"), "fps": fps,
        "pix_fmt": s.get("pix_fmt"), "color_transfer": s.get("color_transfer"),
        "duration_s": float(fmt["duration"]) if fmt.get("duration") else None,
        "size_bytes": int(fmt["size"]) if fmt.get("size") else None,
        "returncode": r.returncode, "stderr": (r.stderr or "")[-300:],
    }


def tasklist_rows(filt):
    r = subprocess.run(["tasklist", "/FI", filt, "/FO", "CSV", "/NH"],
                       capture_output=True, text=True)
    return [row for row in csv.reader(io.StringIO(r.stdout or "")) if row]


def game_running():
    """True while fm.exe runs (exact image name). A failed check counts as running."""
    fake = os.environ.get(FAKE_FM_ENV)
    if fake in ("0", "1"):
        return fake == "1"
    try:
        return any(row[0].lower() == FM_IMAGE for row in tasklist_rows(f"IMAGENAME eq {FM_IMAGE}"))
    except OSError:
        return True


def lock_owner_live(pid):
    """True only if pid is alive and its image is exactly python.exe or py.exe."""
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    return any(row[0].lower() in PYTHON_IMAGES for row in tasklist_rows(f"PID eq {pid}"))


@contextlib.contextmanager
def sigint_ignored():
    """Ignore Ctrl+C while the block runs, so a stop or remux cannot be cut short."""
    prev = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, prev)


class Capture:
    """One ffmpeg screen capture plus its output files. Lock held only while recording."""

    def __init__(self, clipbase, screen_dir, monitor, mode):
        self.clipbase = clipbase
        self.screen_dir = screen_dir
        self.monitor = monitor
        self.mkv = os.path.join(screen_dir, clipbase + ".mkv")
        self.mp4 = os.path.join(screen_dir, clipbase + ".mp4")
        self.json_path = os.path.join(screen_dir, clipbase + ".json")
        self.log_path = os.path.join(screen_dir, clipbase + ".ffmpeg.log")
        self.lock_path = os.path.join(screen_dir, LOCK_NAME)
        self.proc = None
        self.log_f = None
        self.reader = None
        self.first_frame_perf = None
        self.info = {"clip": clipbase, "mode": mode, "monitor": monitor,
                     "ffmpeg": ffmpeg_path(), "mkv": self.mkv,
                     "first_frame_perf_counter": None, "first_frame_wall": None,
                     "first_frame_method": "ffmpeg -progress frame>0 line read by the watcher "
                                           "(stats_period 0.1 s, so it may lag the capture by up to ~0.1 s + pipe)"}

    def acquire_lock(self):
        if os.path.exists(self.lock_path):
            try:
                with open(self.lock_path) as f:
                    pid = int(f.read().strip())
            except (OSError, ValueError):
                pid = None
            if pid and pid != os.getpid() and lock_owner_live(pid):
                raise RuntimeError(f"another capture is running (pid {pid}, lock {self.lock_path})")
            if pid != os.getpid():
                log(f"Removing stale lock {self.lock_path} (pid {pid})")
        with open(self.lock_path, "w") as f:
            f.write(str(os.getpid()))

    def release_lock(self):
        try:
            with open(self.lock_path) as f:
                owned = f.read().strip() == str(os.getpid())
            if owned:  # remove only after closing: Windows cannot delete an open file
                os.remove(self.lock_path)
        except OSError:
            pass

    def start(self, extra):
        self.acquire_lock()
        try:
            self.info.update(extra)
            cmd = build_cmd(self.monitor, self.mkv)
            self.info["ffmpeg_cmd"] = cmd
            self.log_f = open(self.log_path, "wb")
            self.info["launch_time_wall"] = time.time()
            self.info["launch_perf_counter"] = time.perf_counter()
            self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=self.log_f, creationflags=CREATE_NEW_PROCESS_GROUP)
            self.reader = threading.Thread(target=self._read_progress, daemon=True)
            self.reader.start()
            self.write_json()
        except BaseException:
            self.close_all()
            raise

    def _read_progress(self):
        """Stamps the first captured frame with perf_counter, the same clock as launch_perf_counter."""
        try:
            for raw in iter(self.proc.stdout.readline, b""):
                if self.first_frame_perf is None and raw.startswith(b"frame="):
                    try:
                        frames = int(raw.split(b"=", 1)[1].decode().strip())
                    except ValueError:
                        continue
                    if frames > 0:
                        now = time.perf_counter()
                        self.first_frame_perf = now
                        self.info["first_frame_perf_counter"] = now
                        self.info["first_frame_wall"] = (self.info["launch_time_wall"]
                                                         + (now - self.info["launch_perf_counter"]))
        except (OSError, ValueError):
            pass

    def stop_recording(self, reason):
        """Ends ffmpeg with 'q' (kill after STOP_WAIT_S) and releases the lock. Remux is separate."""
        try:
            self.info["stop_reason"] = reason
            self.info["stop_time_wall"] = time.time()
            self.info["stop_perf_counter"] = time.perf_counter()
            if self.proc and self.proc.poll() is None:
                try:
                    self.proc.stdin.write(b"q")
                    self.proc.stdin.flush()
                    self.proc.stdin.close()
                except OSError:
                    pass
                try:
                    self.proc.wait(timeout=STOP_WAIT_S)
                    self.info["stop_method"] = "q"
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait()
                    self.info["stop_method"] = "kill"
            self.info["ffmpeg_exit_code"] = self.proc.returncode if self.proc else None
            self.info["mkv_size_bytes"] = os.path.getsize(self.mkv) if os.path.exists(self.mkv) else 0
            self.write_json()
        finally:
            self.close_all()

    def close_all(self):
        """Kill ffmpeg if still running, close its log, release the lock. Safe to call twice."""
        try:
            if self.proc and self.proc.poll() is None:
                self.proc.kill()
                self.proc.wait()
        finally:
            if self.log_f and not self.log_f.closed:
                self.log_f.close()
            self.release_lock()

    def finalize(self):
        """Joins the progress reader, remuxes and probes, writes the JSON. Never raises."""
        try:
            if self.reader:
                self.reader.join(timeout=5)
            self.remux()
        except Exception as e:
            self.info["finalize_error"] = repr(e)
            log(f"Remux error for {self.clipbase}: {e}")
        try:
            self.write_json()
        except OSError as e:
            log(f"Could not write {self.json_path}: {e}")

    def remux(self):
        if self.info.get("mkv_size_bytes") == 0:
            self.info["remux"] = "skipped: no MKV written"
            return
        cmd = [ffmpeg_path(), "-hide_banner", "-y", "-v", "error", "-i", self.mkv,
               "-c", "copy", "-movflags", "+faststart", self.mp4]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode == 0 and os.path.exists(self.mp4) and os.path.getsize(self.mp4) > 0:
            os.remove(self.mkv)
            self.info["mkv"] = None
            self.info["mp4"] = self.mp4
            self.info["remux"] = "ok"
            self.info["probe"] = probe(self.mp4)
        else:
            self.info["remux"] = "failed, MKV kept"
            self.info["remux_error"] = (r.stderr or "")[-500:]
            if os.path.exists(self.mp4):
                os.remove(self.mp4)
            self.info["probe"] = probe(self.mkv)

    def write_json(self):
        with open(self.json_path, "w", encoding="utf-8") as f:
            json.dump(self.info, f, indent=2)


def log(msg):
    print(time.strftime("%H:%M:%S") + "  " + msg, flush=True)


def remux_worker():
    """One remux at a time, in arrival order. Stops on a None item."""
    while True:
        cap = _remux_q.get()
        try:
            if cap is None:
                return
            cap.finalize()
            log(f"Result {cap.clipbase}: {cap.info.get('mp4') or cap.mkv}")
        finally:
            _remux_q.task_done()


def drain_remux(worker):
    """Waits for queued remuxes to finish. Ctrl+C is ignored until they are done."""
    _remux_q.put(None)
    while worker.is_alive():
        try:
            worker.join(0.5)
        except KeyboardInterrupt:
            log("Still remuxing; Ctrl+C is ignored until the MP4 is written.")


def manual(args, screen_dir):
    cap = Capture(args.now, screen_dir, args.monitor, "manual")
    try:
        cap.start({"seconds_requested": args.seconds})
        log(f"Recording screen as {args.now} (Ctrl+C to stop)" + (f", {args.seconds}s" if args.seconds else ""))
        reason = "ctrl+c"
        try:
            end = time.time() + args.seconds if args.seconds else None
            while cap.proc.poll() is None:
                if end and time.time() >= end:
                    reason = "seconds reached"
                    break
                time.sleep(POLL_S)
            else:
                reason = "ffmpeg exited"
        except KeyboardInterrupt:
            pass
        with sigint_ignored():
            cap.stop_recording(reason)
        cap.finalize()
    finally:
        cap.close_all()
    first = cap.info.get("first_frame_perf_counter")
    gap = f", first frame {first - cap.info['launch_perf_counter']:.2f}s after launch" if first else ""
    log(f"Done: {cap.info.get('mp4') or cap.mkv} ({reason}{gap})")


def next_new_clip(clip_dir, seen, start_wall):
    """Returns (path, ctime) for the next unseen clip, or None. A clip joins `seen` only after its stat succeeds."""
    for p in sorted(glob.glob(os.path.join(clip_dir, "clip_*" + CLIP_SUFFIX))):
        name = os.path.basename(p)
        if name in seen:
            continue
        try:
            ctime = os.stat(p).st_ctime
        except OSError:
            continue
        seen.add(name)
        if ctime < start_wall:
            continue
        return p, ctime
    return None


def watch(args, screen_dir):
    clip_dir = args.dir
    start_wall = time.time()
    seen = set(os.path.basename(p) for p in glob.glob(os.path.join(clip_dir, "clip_*" + CLIP_SUFFIX)))
    log(f"Watching {clip_dir} for new clip_*{CLIP_SUFFIX} (Ctrl+C to quit)")
    worker = threading.Thread(target=remux_worker, daemon=True)
    worker.start()
    cap = None
    meta_path = None
    cap_start = 0.0
    last_fm_check = 0.0
    fm_gone_since = None
    try:
        while True:
            time.sleep(POLL_S)
            try:
                if cap is None:
                    found = next_new_clip(clip_dir, seen, start_wall)
                    if found is None:
                        continue
                    p, ctime = found
                    clipbase = os.path.basename(p)[:-len(CLIP_SUFFIX)]
                    cap = Capture(clipbase, screen_dir, args.monitor, "watch")
                    meta_path = os.path.join(clip_dir, clipbase + ".meta.json")
                    cap.start({"frames_bin": p, "frames_bin_ctime": ctime,
                               "detected_wall_time": time.time(),
                               "detected_perf_counter": time.perf_counter()})
                    cap_start = last_fm_check = time.time()
                    fm_gone_since = None
                    log(f"Recording screen for {clipbase} (stops at meta.json, or when {FM_IMAGE} is gone)")
                    continue

                reason = None
                if cap.proc.poll() is not None:
                    reason = "ffmpeg exited"
                elif os.path.exists(meta_path):
                    reason = "meta.json appeared"
                else:
                    now = time.time()
                    if now - cap_start >= SAFETY_CAP_S:
                        reason = f"safety cap of {SAFETY_CAP_S / 60:.0f} min reached"
                    elif now - last_fm_check >= FM_CHECK_S:
                        last_fm_check = now
                        if game_running():
                            fm_gone_since = None
                        elif fm_gone_since is None:
                            fm_gone_since = now
                        elif now - fm_gone_since >= FM_GONE_S:
                            reason = f"{FM_IMAGE} not running for {FM_GONE_S:.0f}s (game closed or crashed)"
                if reason is None:
                    continue
                clipbase = cap.clipbase
                with sigint_ignored():
                    cap.stop_recording(reason)
                _remux_q.put(cap)
                log(f"Stopped {clipbase}: {reason}. Remuxing in background.")
                cap = None
            except Exception as e:
                name = cap.clipbase if cap is not None else "(start)"
                log(f"ERROR in capture {name}: {e}. Cleaned up; watcher keeps running.")
                if cap is not None:
                    cap.info["error"] = repr(e)
                    cap.close_all()
                    _remux_q.put(cap)
                    cap = None
    except KeyboardInterrupt:
        if cap is not None:
            log(f"Ctrl+C: stopping {cap.clipbase}")
            with sigint_ignored():
                try:
                    cap.stop_recording("ctrl+c")
                finally:
                    _remux_q.put(cap)
        log("Exiting")
    finally:
        drain_remux(worker)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", default=DEFAULT_DIR, help="recordings folder (watch target and output parent)")
    ap.add_argument("--monitor", type=int, default=0, help="ddagrab output index (default 0)")
    ap.add_argument("--now", metavar="NAME", help="manual mode: record now into screen/NAME.mkv/.mp4")
    ap.add_argument("--seconds", type=float, default=None, help="manual mode: stop after N seconds")
    args = ap.parse_args()
    if args.seconds is not None and not args.now:
        ap.error("--seconds needs --now")

    screen_dir = os.path.join(args.dir, "screen")
    os.makedirs(screen_dir, exist_ok=True)
    if not os.path.exists(ffmpeg_path()):
        sys.exit(f"ffmpeg not found: {ffmpeg_path()} (set FFMPEG_EXE)")
    if args.now:
        manual(args, screen_dir)
    else:
        watch(args, screen_dir)


if __name__ == "__main__":
    main()
