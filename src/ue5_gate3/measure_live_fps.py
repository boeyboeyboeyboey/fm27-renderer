"""Frame rate and graphics memory of the live window (UE -game) fed by the replay streamer. FM27 itself is not running.

  python src/ue5_gate3/measure_live_fps.py --tag s0 [--res 1920x1080] [--exec "r.ScreenPercentage 67"]

Writes recordings/ue5/look/<tag>/{name}.json and a screenshot of the live window. The first frames (stadium and
face loading) are left out: only the last --window frames count.
"""

from __future__ import annotations

import argparse
import csv
import ctypes
import json
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import time

csv.field_size_limit(10**9)  # the CSV ends in one very long metadata row
ROOT = Path(__file__).resolve().parents[2]
UE = Path("E:/Epic Games/UE_5.8/Engine/Binaries/Win64/UnrealEditor.exe")
UPROJECT = ROOT / "ue5" / "FM27Gate2" / "FM27Gate2.uproject"
# -game without a packaged build writes its CSV to the engine's user folder, not to the project.
CSV_DIR = Path(os.environ["LOCALAPPDATA"]) / "UnrealEngine" / "5.8" / "Saved" / "Profiling" / "CSV"


def vram_mb() -> int:
    out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"], capture_output=True, text=True)
    return int(out.stdout.strip().splitlines()[0])


def grab_window(pid: int, target: Path) -> bool:
    """Save the client area of the process's own window (PrintWindow, so nothing else on the desktop is captured)."""
    from ctypes import wintypes
    from PIL import Image

    user, gdi = ctypes.windll.user32, ctypes.windll.gdi32
    user.SetProcessDPIAware()
    for fn in (user.GetDC, user.GetWindowDC, gdi.CreateCompatibleDC, gdi.CreateCompatibleBitmap, gdi.SelectObject):
        fn.restype = ctypes.c_void_p
    found: list[int] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _):
        owner = wintypes.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user.IsWindowVisible(hwnd):
            found.append(hwnd)
        return True

    user.EnumWindows(visit, 0)
    best, size = None, (0, 0)
    for hwnd in found:
        r = wintypes.RECT()
        user.GetClientRect(hwnd, ctypes.byref(r))
        if r.right * r.bottom > size[0] * size[1]:
            best, size = hwnd, (r.right, r.bottom)
    if best is None or not size[0]:
        return False
    w, h = size
    hdc = ctypes.c_void_p(user.GetDC(wintypes.HWND(best)))
    mem = ctypes.c_void_p(gdi.CreateCompatibleDC(hdc))
    bmp = ctypes.c_void_p(gdi.CreateCompatibleBitmap(hdc, w, h))
    gdi.SelectObject(mem, bmp)
    ok = bool(user.PrintWindow(wintypes.HWND(best), mem, 3))  # client area only + full content
    header = (ctypes.c_uint32 * 10)(40, w, ctypes.c_uint32(-h & 0xFFFFFFFF).value, 1 | (32 << 16), 0, 0, 0, 0, 0, 0)
    buf = ctypes.create_string_buffer(w * h * 4)
    gdi.GetDIBits(mem, bmp, 0, h, buf, header, 0)
    Image.frombuffer("RGB", (w, h), buf, "raw", "BGRX", 0, 1).save(target)
    gdi.DeleteObject(bmp)
    gdi.DeleteDC(mem)
    user.ReleaseDC(wintypes.HWND(best), hdc)
    return ok


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", required=True)
    ap.add_argument("--name", default="live_day", help="file name of the results")
    ap.add_argument("--res", default="1920x1080")
    ap.add_argument("--frames", type=int, default=2200)
    ap.add_argument("--window", type=int, default=900)
    ap.add_argument("--stadium-id", default="5114336", help="stadiums/<id> folder (5114336 = Emirates)")
    ap.add_argument("--weather", default="clear")
    ap.add_argument("--time-of-day", default="15.0")
    ap.add_argument("--exec", default="", help="extra console commands, comma separated")
    ap.add_argument("--shot-at", type=float, default=75.0, help="seconds after launch to save the window picture")
    ap.add_argument("--timeout", type=int, default=420)
    args = ap.parse_args()
    out = ROOT / "recordings" / "ue5" / "look" / args.tag
    out.mkdir(parents=True, exist_ok=True)
    w, h = args.res.split("x")
    name = args.name
    idle = vram_mb()
    log = out / f"{name}.log"
    csv_dir = CSV_DIR
    before = set(csv_dir.glob("*.csv")) if csv_dir.exists() else set()
    streamer = subprocess.Popen([sys.executable, str(ROOT / "src" / "fm27_to_ue5" / "replay_streamer.py"), "--fps", "16.5",
                                 "--loops", "0", "--duration", "0", "--stadium-id", args.stadium_id, "--weather", args.weather,
                                 "--time-of-day", args.time_of_day,
                                 "--override-unique-ids", "0=14060325,1=14124634,12=14136117,13=14148163"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    cmds = ["r.VSync 0", "t.MaxFPS 0", "r.GPUCsvStatsEnabled 1"] + [c.strip() for c in args.exec.split(",") if c.strip()]
    ue = subprocess.Popen([str(UE), str(UPROJECT), "/Game/Gate3/Maps/Map_Gate3_Live", "-game", "-windowed", f"-ResX={w}", f"-ResY={h}",
                           "-dx12", "-NoSound", "-nosplash", "-unattended", f"-csvCaptureFrames={args.frames}", "-ExitAfterCsvProfiling",
                           f"-ExecCmds={','.join(cmds)}", f"-abslog={log}"])
    peak, samples, shot, t0 = 0, [], False, time.time()
    try:
        while ue.poll() is None and time.time() - t0 < args.timeout:
            time.sleep(2.0)
            samples.append(vram_mb())
            peak = max(peak, samples[-1])
            if not shot and time.time() - t0 > args.shot_at:
                shot = grab_window(ue.pid, out / f"{name}.png")
    finally:
        if ue.poll() is None:
            ue.terminate()
            print("timed out, window closed")
        streamer.terminate()
    new = sorted(set(csv_dir.glob("*.csv")) - before, key=lambda p: p.stat().st_mtime)
    if not new:
        print("no CSV written; see", log)
        return 1
    shutil.copy(new[-1], out / f"{name}.csv")
    with (out / f"{name}.csv").open(encoding="utf-8", errors="replace") as f:
        rows = [r for r in csv.reader(f)]
    head = rows[0]

    def column(stat: str) -> list[float]:
        i = head.index(stat)
        vals = []
        for r in rows[1:]:
            try:
                vals.append(float(r[i]))
            except (ValueError, IndexError):
                pass
        return vals[-args.window:]

    result: dict[str, object] = {"res": args.res, "stadium": args.stadium_id, "weather": args.weather, "time": args.time_of_day, "exec": args.exec, "seconds": round(time.time() - t0), "frames_used": args.window,
                                 "vram_idle_mb": idle, "vram_peak_mb": peak, "vram_end_mb": samples[-4] if len(samples) > 4 else None}
    for stat in ("FrameTime", "GPUTime", "GameThreadTime", "RenderThreadTime", "RHIThreadTime"):
        if stat in head:
            v = sorted(column(stat))
            result[stat] = {"median_ms": round(statistics.median(v), 2), "p95_ms": round(v[int(len(v) * 0.95)], 2)}
    if "FrameTime" in result:
        result["median_fps"] = round(1000.0 / result["FrameTime"]["median_ms"], 1)
    gpu = {n: round(statistics.median(column(n)), 2) for n in head if n.startswith("GPU/")}
    result["gpu_passes_ms"] = dict(sorted(gpu.items(), key=lambda kv: -kv[1])[:24])
    (out / f"{name}.json").write_text(json.dumps(result, indent=1))
    print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
