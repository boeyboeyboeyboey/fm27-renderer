"""Run the broadcast verify suite phase by phase, grade each phase, and write a summary.

Runs under system Python (stdlib, plus broadcast_checks for image grading). UE's embedded
Python has no numpy or PIL. Contract: src/ue5_gate3/SUITE_API.md, section "Runner".

Windows only. Outputs:
  recordings/ue5/qa_broadcast_<phase>/<tag>/  (harness output, streamer.log, verify.log, suite_checks.json)
  recordings/ue5/suite/<tag>/summary.json and summary.md
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = Path(__file__).resolve().parents[2]
UE = Path("E:/Epic Games/UE_5.8/Engine/Binaries/Win64/UnrealEditor-Cmd.exe")
UPROJECT = ROOT / "ue5" / "FM27Gate2" / "FM27Gate2.uproject"
STREAMER = ROOT / "src" / "fm27_to_ue5" / "replay_streamer.py"
RECORDINGS = ROOT / "recordings" / "ue5"

PHASES = ["phase1", "phase2", "phase2b", "phase3a", "phase3b", "phase3c", "phase4a", "phase4b"]
STREAMER_ARGS = [
    "--fps", "16.5",
    "--loops", "0",
    "--duration", "0",
    "--override-unique-ids", "0=14060325,1=14124634,12=14136117,13=14148163",
]
STREAMER_START_WAIT_S = 2.0
STREAMER_STOP_WAIT_S = 5.0
TAG_RE = re.compile(r"^[A-Za-z0-9._-]+$")
# Memory guard: on 14 Dec 2026 a phase3a run pushed Windows to its commit limit and the Claude desktop app died
# (its log stops 8 s before Windows logged resource exhaustion naming UnrealEditor-Cmd at 35 GB). The runner kills
# its own UE process when either rule holds for MEM_GUARD_POLLS polls in a row:
# 1. UE's own private commit exceeds UE_COMMIT_CAP_GB. Healthy peaks: phase1 ~20.7 GB (15 Dec samples), the incident
#    run reached 35 GB. This is the main rule because system free commit is a poor signal here: Windows grows the
#    system-managed page file on demand, so a healthy phase1 dipped to 0.27 GB free commit and finished fine.
# 2. Last resort: system free commit < FREE_COMMIT_FLOOR_GB while the page-file drive has too little space left to grow.
UE_COMMIT_CAP_GB = 28.0
FREE_COMMIT_FLOOR_GB = 0.3
PAGEFILE_DRIVE = os.environ.get("FM27_PAGEFILE_DRIVE", "E:\\")
PAGEFILE_MIN_GROWTH_GB = 6.5
MEM_GUARD_POLLS = 2
MEM_GUARD_POLL_S = 2.0
# Phases whose stadium loads would push one UE process over the memory cap run as several UE processes ("parts") in one
# run directory. Each stadium load keeps ~4 GB of commit that GC cannot free (a fresh process sits at ~8 GB after its
# first load), so one process cannot make 5-6 loads under UE_COMMIT_CAP_GB. Each entry is the FM27_BLOCKS value of one
# part (verify_common.run_block); the harness numbers one stadium load plus its captures as one block. phase3a: blocks
# 1-6 are 5114336, 676, 5110660, 1040, 102443, 8700726. phase3b: blocks 1-5 are 5114336, 676, 5114336, 102443, 5114336.
PHASE_PARTS = {
    "phase3a": ["1,2", "3,4", "5,6"],  # 2 loads per UE process: 3 loads peaked at 24.5 GB with 0.37 GB free commit
    "phase3b": ["1,2", "3,4,5"],
}


# ---------- paths and commands ----------

def harness_path(phase: str) -> Path:
    return ROOT / "src" / "ue5_gate3" / f"verify_broadcast_{phase}.py"


def out_dir(phase: str, tag: str) -> Path:
    return RECORDINGS / f"qa_broadcast_{phase}" / tag


def golden_dir(phase: str, golden_name: str) -> Path:
    return RECORDINGS / "golden" / golden_name / phase


def suite_dir(tag: str) -> Path:
    return RECORDINGS / "suite" / tag


def tag_env_name(phase: str) -> str:
    return f"FM27_{phase.upper()}_TAG"


def streamer_command(phase: str, hold_frame: int, live_phases: set[str]) -> list[str]:
    cmd = [sys.executable, str(STREAMER), *STREAMER_ARGS]
    if phase not in live_phases:
        cmd += ["--hold-frame", str(hold_frame)]
    return cmd


def part_suffix(part: int | None) -> str:
    """File-name suffix of one part's logs and report: "" for an unsplit phase, "_part1", "_part2", ..."""
    return "" if part is None else f"_part{part}"


def ue_command(phase: str, out: Path, part: int | None = None) -> list[str]:
    return [
        str(UE),
        str(UPROJECT),
        f"-ExecutePythonScript={harness_path(phase).as_posix()}",
        "-dx12",
        "-unattended",
        "-nosplash",
        "-nopause",
        "-NoSound",
        f"-abslog={out / f'verify{part_suffix(part)}.log'}",
    ]


def phase_env(phase: str, tag: str, disable_features: str | None, part: int | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env[tag_env_name(phase)] = tag
    if disable_features:
        env["FM27_DISABLE_FEATURES"] = disable_features
    # A stale FM27_BLOCKS / FM27_REPORT_NAME from the caller's shell must not leak into an unsplit phase.
    env.pop("FM27_BLOCKS", None)
    env.pop("FM27_REPORT_NAME", None)
    if part is not None:
        env["FM27_BLOCKS"] = PHASE_PARTS[phase][part - 1]
        env["FM27_REPORT_NAME"] = f"report{part_suffix(part)}.json"
    return env


def format_cmd(cmd: list[str]) -> str:
    return subprocess.list2cmdline(cmd)


# ---------- process handling ----------

def start_streamer(cmd: list[str], out: Path, suffix: str = ""):
    log = open(out / f"streamer{suffix}.log", "wb")
    proc = subprocess.Popen(cmd, cwd=str(ROOT), stdout=log, stderr=subprocess.STDOUT)
    return proc, log


def stop_process(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=STREAMER_STOP_WAIT_S)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def kill_tree(proc: subprocess.Popen) -> None:
    subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    try:
        proc.wait(timeout=STREAMER_STOP_WAIT_S)
    except subprocess.TimeoutExpired:
        proc.kill()


def free_commit_gb() -> float | None:
    """Available commit (commit limit minus committed bytes) in GB, or None when it cannot be read."""
    if os.name != "nt":
        return None
    import ctypes

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    st = MEMORYSTATUSEX()
    st.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
        return None
    return st.ullAvailPageFile / 1e9


def process_commit_gb(pid: int) -> float | None:
    """Private commit (PROCESS_MEMORY_COUNTERS_EX.PrivateUsage) of one process in GB, or None when unreadable."""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    class PMC(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
            ("PrivateUsage", ctypes.c_size_t),
        ]

    k32 = ctypes.windll.kernel32
    k32.OpenProcess.restype = wintypes.HANDLE
    handle = k32.OpenProcess(0x1000 | 0x0010, False, pid)  # QUERY_LIMITED_INFORMATION | VM_READ
    if not handle:
        return None
    try:
        pmc = PMC()
        pmc.cb = ctypes.sizeof(PMC)
        if not ctypes.windll.psapi.GetProcessMemoryInfo(handle, ctypes.byref(pmc), pmc.cb):
            return None
        return pmc.PrivateUsage / 1e9
    finally:
        k32.CloseHandle(handle)


def memory_guard_reason(pid: int) -> tuple[str | None, float | None, float | None, float | None]:
    """(kill reason or None, UE private commit GB, system free commit GB, page-file drive free GB)."""
    ue = process_commit_gb(pid)
    free = free_commit_gb()
    try:
        import shutil
        disk = shutil.disk_usage(PAGEFILE_DRIVE).free / 1e9
    except OSError:
        disk = None
    if ue is not None and ue > UE_COMMIT_CAP_GB:
        return f"UE private commit {ue:.1f} GB > {UE_COMMIT_CAP_GB} GB", ue, free, disk
    if free is not None and free < FREE_COMMIT_FLOOR_GB and (disk is None or disk < PAGEFILE_MIN_GROWTH_GB):
        return f"free commit {free:.2f} GB with page-file drive at {disk} GB free", ue, free, disk
    return None, ue, free, disk


def run_ue(cmd: list[str], env: dict[str, str], out: Path, timeout_s: float, suffix: str = ""):
    """Returns (exit_code or None, stop_reason): stop_reason is None, "timeout" or "memory".
    suffix ("_part1", ...) is added to the ue_stdout, ue_memory and ue_memory_timeline file names."""
    mem_file = out / f"ue_memory{suffix}.txt"
    mem_file.unlink(missing_ok=True)
    log = open(out / f"ue_stdout{suffix}.log", "wb")
    # One row per guard poll (UTC wall clock, to line up with UE log timestamps): shows where commit climbs
    timeline = open(out / f"ue_memory_timeline{suffix}.csv", "w", encoding="utf-8")
    timeline.write("utc,elapsed_s,ue_commit_gb,free_commit_gb,pagefile_drive_free_gb" + "\n")
    t0 = time.monotonic()
    proc = None
    try:
        proc = subprocess.Popen(cmd, cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT)
        deadline = time.monotonic() + timeout_s
        bad_polls = 0
        peak_ue = 0.0
        min_free = None
        while True:
            try:
                rc = proc.wait(timeout=MEM_GUARD_POLL_S)
                mem_file.write_text(f"peak_ue_commit_gb={peak_ue:.2f} min_free_commit_gb={min_free}\n", encoding="utf-8")
                return rc, None
            except subprocess.TimeoutExpired:
                pass
            if time.monotonic() >= deadline:
                kill_tree(proc)
                return None, "timeout"
            reason, ue, free, disk = memory_guard_reason(proc.pid)
            timeline.write(
                f"{time.strftime('%H:%M:%S', time.gmtime())},{time.monotonic() - t0:.0f},"
                f"{'' if ue is None else f'{ue:.2f}'},{'' if free is None else f'{free:.2f}'},"
                f"{'' if disk is None else f'{disk:.1f}'}" + "\n"
            )
            timeline.flush()
            if ue is not None:
                peak_ue = max(peak_ue, ue)
            if free is not None:
                min_free = free if min_free is None else min(min_free, free)
            bad_polls = bad_polls + 1 if reason else 0
            if bad_polls >= MEM_GUARD_POLLS:
                kill_tree(proc)
                mem_file.write_text(f"killed: {reason} (page-file drive free {disk} GB)\n", encoding="utf-8")
                return None, "memory"
    except BaseException:
        # Any error or Ctrl-C in the runner must not leave UE running.
        if proc is not None and proc.poll() is None:
            kill_tree(proc)
        raise
    finally:
        log.close()
        timeline.close()


def tail(path: Path, n: int = 5) -> str:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        return f"(no log: {exc})"
    return " | ".join(lines[-n:]) or "(empty log)"


# ---------- grading ----------

def check(name: str, ok: bool, value=None, expect: str = "") -> dict:
    return {"name": name, "ok": bool(ok), "value": value, "expect": expect}


def grade_log(out: Path, checks: list[dict]) -> None:
    log = out / "verify.log"
    if not log.exists():
        checks.append(check("log-exists", False, str(log)))
        return
    checks.append(check("log-exists", True, str(log)))
    text = log.read_text(encoding="utf-8", errors="replace")
    checks.append(check("log-no-traceback", "Traceback" not in text))
    checks.append(check("log-no-checks-failed", "CHECKS FAILED" not in text))


def grade_report(out: Path, checks: list[dict]) -> None:
    rp = out / "report.json"
    if not rp.exists():
        checks.append(check("report-exists", False, str(rp)))
        return
    checks.append(check("report-exists", True, str(rp)))
    try:
        report = json.loads(rp.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        checks.append(check("report-readable", False, str(exc)))
        return
    n_failed = int(report.get("checks_failed", 0) or 0)
    checks.append(check("report-checks-failed-0", n_failed == 0, n_failed, "0"))
    for item in report.get("checks", []):
        checks.append(check(
            f"report:{item.get('name')}",
            item.get("ok", False),
            item.get("value"),
            item.get("expect", ""),
        ))


def grade_images(phase: str, out: Path, checks: list[dict]) -> None:
    try:
        import broadcast_checks  # system Python; numpy + PIL live here, not in UE
        results = broadcast_checks.run_phase_checks(phase, str(out))
    except Exception as exc:  # missing numpy/PIL or a broken phase module
        checks.append(check("image-checks-error", False, f"{type(exc).__name__}: {exc}"))
        return
    checks.extend(results or [])


def grade_golden(mode: str, phase: str, out: Path, args, checks: list[dict]) -> None:
    if mode == "off":
        return
    if phase in set(args.live_phases):
        # Live phases capture whichever streamed frame arrives, so pixels differ run to run (r2noise phase4a: MAD
        # 36-62 on every shot). Their per-feature telemetry checks still run; goldens are skipped.
        checks.append(check("golden-skipped-live", True, "live phase: frames are timing-dependent"))
        return
    gdir = golden_dir(phase, args.golden_name)
    try:
        import broadcast_checks
        if mode == "record":
            if any(not c["ok"] for c in checks):
                checks.append(check("golden-record", False, "skipped: phase failed, golden not written"))
                return
            gdir.mkdir(parents=True, exist_ok=True)
            broadcast_checks.golden_record(str(out), str(gdir))
            checks.append(check("golden-record", True, str(gdir)))
            return
        if not gdir.is_dir():
            checks.append(check("golden-dir-missing", False, str(gdir)))
            return
        checks.extend(broadcast_checks.golden_compare(str(out), str(gdir), args.mad_max, args.frac_max))
    except Exception as exc:
        checks.append(check("golden-error", False, f"{type(exc).__name__}: {exc}"))


# ---------- parts ----------

def merge_reports(reports: list[dict], part_info: list[dict]) -> dict:
    """Merge the report dicts of the parts of one phase, in part order.

    "checks" lists are concatenated; numeric "checks_*" counters (checks_failed) are summed; dict values are merged key
    by key, a later part winning a duplicate key (captures, stadium_stats); anything else (tag, resolution) is taken
    from the last part that has it. "parts" records which part ran which blocks and what it reported."""
    merged: dict = {}
    for report in reports:
        for key, value in report.items():
            if key == "checks":
                merged.setdefault("checks", []).extend(value)
            elif key.startswith("checks_") and isinstance(value, (int, float)) and not isinstance(value, bool):
                merged[key] = merged.get(key, 0) + value
            elif isinstance(value, dict):
                merged.setdefault(key, {}).update(value)
            else:
                merged[key] = value
    merged["parts"] = part_info
    return merged


def combine_part_files(out: Path, base: str, ext: str, n_parts: int) -> None:
    """Write out/<base>.<ext> as the part files <base>_part<i>.<ext> one after another, each under a header line."""
    chunks = []
    for i in range(1, n_parts + 1):
        path = out / f"{base}{part_suffix(i)}.{ext}"
        body = path.read_text(encoding="utf-8", errors="replace") if path.exists() else "(missing)\n"
        chunks.append(f"=== part {i}: {path.name} ===\n{body}" + ("" if body.endswith("\n") else "\n"))
    (out / f"{base}.{ext}").write_text("".join(chunks), encoding="utf-8")


def run_phase_parts(phase: str, args, out: Path, checks: list[dict], exit_codes: list) -> bool:
    """Run every part of a phase as its own UE process (own streamer, memory guard and logs), then write the combined
    verify.log, ue_memory.txt and report.json that grading reads. Returns True when every part ran to the end (a
    timeout, memory kill or dead streamer adds a failed check and stops the phase before grading). The UE exit code of
    each part is appended to exit_codes."""
    blocks = PHASE_PARTS[phase]
    live = set(args.live_phases)
    part_info: list[dict] = []
    all_ran = True
    for part in range(1, len(blocks) + 1):
        suffix = part_suffix(part)
        for stale in (f"report{suffix}.json", f"verify{suffix}.log"):
            (out / stale).unlink(missing_ok=True)
        streamer_proc = None
        streamer_log = None
        try:
            streamer_proc, streamer_log = start_streamer(streamer_command(phase, args.hold_frame, live), out, suffix)
            time.sleep(STREAMER_START_WAIT_S)
            if streamer_proc.poll() is not None:
                checks.append(check(
                    f"streamer-running-part{part}", False,
                    f"exit {streamer_proc.returncode}: {tail(out / f'streamer{suffix}.log')}",
                ))
                all_ran = False
                break
            checks.append(check(f"streamer-running-part{part}", True))
            rc, stop_reason = run_ue(
                ue_command(phase, out, part),
                phase_env(phase, args.tag, args.disable_features, part),
                out,
                args.timeout_min * 60.0,
                suffix,
            )
            exit_codes.append(rc)
            part_info.append({"part": part, "blocks": blocks[part - 1], "report": f"report{suffix}.json", "ue_exit_code": rc})
            if stop_reason == "timeout":
                checks.append(check(f"ue-finished-part{part}", False, f"timeout after {args.timeout_min} min"))
                all_ran = False
                break
            if stop_reason == "memory":
                checks.append(check(f"ue-finished-part{part}", False,
                                    f"killed by memory guard: {tail(out / f'ue_memory{suffix}.txt', 1)}"))
                all_ran = False
                break
        finally:
            if streamer_proc is not None:
                stop_process(streamer_proc)
            if streamer_log is not None:
                streamer_log.close()

    n_ran = len(part_info)
    combine_part_files(out, "verify", "log", len(blocks))
    combine_part_files(out, "ue_memory", "txt", len(blocks))
    reports, infos = [], []
    for info in part_info:
        if not (out / f"verify{part_suffix(info['part'])}.log").exists():
            checks.append(check(f"log-exists-part{info['part']}", False, f"verify{part_suffix(info['part'])}.log"))
        rp = out / info["report"]
        report = None
        if rp.exists():
            try:
                report = json.loads(rp.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                checks.append(check(f"report-readable-part{info['part']}", False, str(exc)))
        elif all_ran:
            checks.append(check(f"report-exists-part{info['part']}", False, str(rp)))
        if report is not None:
            reports.append(report)
            infos.append({**info, "checks_failed": report.get("checks_failed")})
        else:
            infos.append(info)
    if reports:
        (out / "report.json").write_text(json.dumps(merge_reports(reports, infos), indent=2, default=str), encoding="utf-8")
    return all_ran and n_ran == len(blocks)


# ---------- per phase ----------

def reason_text(c: dict) -> str:
    if c.get("value") in (None, ""):
        return c["name"]
    return f"{c['name']} ({str(c['value'])[:200]})"


def run_phase(phase: str, args) -> dict:
    out = out_dir(phase, args.tag)
    out.mkdir(parents=True, exist_ok=True)
    for stale in ("report.json", "verify.log", "ue_memory.txt"):  # a stale report must not pass a new run
        (out / stale).unlink(missing_ok=True)

    checks: list[dict] = []
    ue_rc = None
    started = time.time()
    streamer_proc = None
    streamer_log = None
    live = set(args.live_phases)
    try:
        if phase in PHASE_PARTS:
            ue_rc = []
            if run_phase_parts(phase, args, out, checks, ue_rc):
                grade_log(out, checks)
                grade_report(out, checks)
                grade_images(phase, out, checks)
                grade_golden(args.golden, phase, out, args, checks)
        else:
            streamer_proc, streamer_log = start_streamer(streamer_command(phase, args.hold_frame, live), out)
            time.sleep(STREAMER_START_WAIT_S)
            if streamer_proc.poll() is not None:
                checks.append(check(
                    "streamer-running", False,
                    f"exit {streamer_proc.returncode}: {tail(out / 'streamer.log')}",
                ))
            else:
                checks.append(check("streamer-running", True))
                ue_rc, stop_reason = run_ue(
                    ue_command(phase, out),
                    phase_env(phase, args.tag, args.disable_features),
                    out,
                    args.timeout_min * 60.0,
                )
                if stop_reason == "timeout":
                    checks.append(check("ue-finished", False, f"timeout after {args.timeout_min} min"))
                elif stop_reason == "memory":
                    checks.append(check("ue-finished", False, f"killed by memory guard: {tail(out / 'ue_memory.txt', 1)}"))
                else:
                    grade_log(out, checks)
                    grade_report(out, checks)
                    grade_images(phase, out, checks)
                    grade_golden(args.golden, phase, out, args, checks)
    except Exception as exc:
        checks.append(check("runner-error", False, f"{type(exc).__name__}: {exc}"))
    finally:
        if streamer_proc is not None:
            stop_process(streamer_proc)
        if streamer_log is not None:
            streamer_log.close()

    (out / "suite_checks.json").write_text(json.dumps(checks, indent=2), encoding="utf-8")
    failed = [c for c in checks if not c["ok"]]
    return {
        "phase": phase,
        "status": "FAIL" if failed else "PASS",
        "duration_s": round(time.time() - started, 1),
        "reasons": [reason_text(c) for c in failed],
        "counts": {"checks": len(checks), "failed": len(failed)},
        "ue_exit_code": ue_rc,
        "out_dir": str(out),
    }


# ---------- dry run, summary, main ----------

def print_dry_run(args) -> None:
    for phase in args.phases:
        out = out_dir(phase, args.tag)
        print(f"== {phase}")
        print(f"  env: {tag_env_name(phase)}={args.tag}"
              + (f" FM27_DISABLE_FEATURES={args.disable_features}" if args.disable_features else ""))
        if phase in PHASE_PARTS:
            for part, blocks in enumerate(PHASE_PARTS[phase], start=1):
                print(f"  part {part}: FM27_BLOCKS={blocks} FM27_REPORT_NAME=report{part_suffix(part)}.json"
                      f" (logs verify{part_suffix(part)}.log, ue_stdout{part_suffix(part)}.log,"
                      f" ue_memory{part_suffix(part)}.txt, ue_memory_timeline{part_suffix(part)}.csv)")
                print(f"    streamer: {format_cmd(streamer_command(phase, args.hold_frame, set(args.live_phases)))}")
                print(f"    ue: {format_cmd(ue_command(phase, out, part))}")
            print("  then: merge part reports into report.json, concatenate part logs into verify.log and ue_memory.txt")
        else:
            print(f"  streamer: {format_cmd(streamer_command(phase, args.hold_frame, set(args.live_phases)))}")
            print(f"  ue: {format_cmd(ue_command(phase, out))}")
        print(f"  harness output: {out}")
        print(f"  golden: {args.golden} {golden_dir(phase, args.golden_name) if args.golden != 'off' else '-'}")
    print(f"suite output: {suite_dir(args.tag)}")


def write_summary(args, results: list[dict]) -> Path:
    sdir = suite_dir(args.tag)
    sdir.mkdir(parents=True, exist_ok=True)
    payload = {"tag": args.tag, "golden": args.golden, "golden_name": args.golden_name, "phases": results}
    (sdir / "summary.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")

    lines = [
        f"# Broadcast suite {args.tag}",
        "",
        "| Phase | Status | Duration (s) | Failed checks |",
        "|---|---|---|---|",
    ]
    for r in results:
        failed = "; ".join(r["reasons"]).replace("|", "/") or "-"
        lines.append(f"| {r['phase']} | {r['status']} | {r['duration_s']} | {failed} |")
    (sdir / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return sdir


def tag_arg(value: str) -> str:
    if not TAG_RE.match(value):
        raise argparse.ArgumentTypeError("tag may only use letters, digits, '.', '_' and '-'")
    return value


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Run and grade the broadcast verify suite.")
    p.add_argument("--tag", required=True, type=tag_arg)
    p.add_argument("--phases", default=",".join(PHASES), help="comma separated, default all")
    p.add_argument("--golden", choices=["record", "compare", "off"], default="off")
    p.add_argument("--golden-name", default="baseline")
    p.add_argument("--hold-frame", type=int, default=496)
    p.add_argument("--live-phases", default="", help="comma separated phases that stream live (no hold frame)")
    p.add_argument("--disable-features", default=None, help="comma separated, passed as FM27_DISABLE_FEATURES")
    # Calibrated on r2noise (held frame, same build, goldens from r2base3): worst MAD 2.05 (phase3a crowd
    # celebration close-up, time-driven crowd animation), worst changed-pixel fraction 0.020 (phase2b rain shots,
    # random rain particles); every other image well inside. Defaults sit just above that noise.
    p.add_argument("--mad-max", type=float, default=2.6)
    p.add_argument("--frac-max", type=float, default=0.03)
    p.add_argument("--timeout-min", type=float, default=25.0)
    p.add_argument("--dry-run", action="store_true", help="print the commands per phase and exit 0")
    args = p.parse_args(argv)

    args.phases = [s.strip() for s in args.phases.split(",") if s.strip()]
    args.live_phases = [s.strip() for s in args.live_phases.split(",") if s.strip()]
    for name in args.phases + args.live_phases:
        if name not in PHASES:
            p.error(f"unknown phase: {name} (valid: {', '.join(PHASES)})")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.dry_run:
        print_dry_run(args)
        return 0

    missing = [str(x) for x in (UE, UPROJECT, STREAMER) if not Path(x).exists()]
    if missing:
        print(f"missing paths: {', '.join(missing)}", file=sys.stderr)
        return 2

    results = []
    for phase in args.phases:
        print(f"[{phase}] running", flush=True)
        result = run_phase(phase, args)
        print(f"[{phase}] {result['status']} ({result['duration_s']} s)", flush=True)
        results.append(result)

    write_summary(args, results)
    return 1 if any(r["status"] == "FAIL" for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
