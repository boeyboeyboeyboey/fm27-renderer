"""Single-command offline RealFaces facepack porter (.rfh / .zip -> GLB + .eyes.json).

Usage:
  python -m fm27_to_ue5.facepack PACK OUT [options]

Accepts a single .zip archive, a directory of .zip archives, or a directory of
loose .rfh files (recursive). Additional patch archives or directories can be
layered on top with repeatable --extra-pack PATH.

Outputs <uid>.glb and <uid>.eyes.json directly in OUT (drop-in for faces/glb/),
plus a JSON summary report (default: OUT/facepack_report.json).
"""
from __future__ import annotations

import os

_THREAD_ENV_VARS = (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
)


def _set_thread_guard() -> None:
    for var in _THREAD_ENV_VARS:
        os.environ.setdefault(var, "1")


_set_thread_guard()

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import json
from pathlib import Path, PurePosixPath
import re
import sys
import time
import traceback
from typing import Any
import zipfile

EYE_RADIUS_M = 0.012

_VERSION_V_RE = re.compile(r"(?:^|[^0-9a-zA-Z])v(\d+(?:\.\d+)*)", re.IGNORECASE)
_VERSION_DOT_RE = re.compile(r"(?:^|[^0-9.])(\d+\.\d+(?:\.\d+)*)")
_NAT_SPLIT_RE = re.compile(r"(\d+)")

# Per-process ZipFile cache for worker processes.
_zips: dict[str, zipfile.ZipFile] = {}


def _natural_tokens(text: str) -> tuple[tuple[int, Any], ...]:
    parts = _NAT_SPLIT_RE.split(text.lower())
    out: list[tuple[int, Any]] = []
    for part in parts:
        if not part:
            continue
        if part.isdigit():
            out.append((1, int(part)))
        else:
            out.append((0, part))
    return tuple(out)


def archive_sort_key(path: Path | str) -> tuple[Any, ...]:
    """Deterministic natural/semver sort key for RealFaces .zip archives.

    Orders lower versions before higher versions (e.g. v1.0 Part1..4 < v1.0.2 <
    v1.1.1 < v1.10.0), base/part archives before patch archives at the same
    version, and naturally by filename as tie-breaker.
    """
    name = Path(path).name
    stem = Path(path).stem
    lower = name.lower()

    m = _VERSION_V_RE.search(stem)
    if m is None:
        m = _VERSION_DOT_RE.search(stem)

    if m is not None:
        raw_ver = tuple(int(p) for p in m.group(1).split("."))
        ver = raw_ver + (0,) * max(0, 4 - len(raw_ver))
        has_ver_rank = 0
    else:
        ver = ()
        has_ver_rank = 1

    is_patch = 1 if "patch" in lower else 0
    return (has_ver_rank, ver, is_patch, _natural_tokens(lower))


def _is_manager_archive(path: Path) -> bool:
    return "manager" in path.name.lower()


def _index_zip(
    zip_path: Path,
    index: dict[str, tuple[str, str, str]],
    sources: list[str],
    include_managers: bool,
) -> None:
    if not include_managers and _is_manager_archive(zip_path):
        return
    zip_str = str(zip_path)
    rfh_members: list[str] = []
    with zipfile.ZipFile(zip_path, "r") as zf:
        for name in sorted(zf.namelist()):
            if name.endswith("/"):
                continue
            if name.lower().endswith(".rfh"):
                rfh_members.append(name)
    if not rfh_members:
        return
    sources.append(zip_str)
    for member in rfh_members:
        uid = PurePosixPath(member.replace("\\", "/")).stem
        if uid:
            index[uid] = ("zip", zip_str, member)


def _index_pack_path(
    pack_path: Path,
    index: dict[str, tuple[str, str, str]],
    sources: list[str],
    include_managers: bool,
) -> None:
    if not pack_path.exists():
        raise FileNotFoundError(f"Pack path does not exist: {pack_path}")

    if pack_path.is_file():
        if pack_path.suffix.lower() == ".zip":
            _index_zip(pack_path, index, sources, include_managers)
            return
        if pack_path.suffix.lower() == ".rfh":
            uid = pack_path.stem
            if uid:
                sources.append(str(pack_path))
                index[uid] = ("file", str(pack_path), "")
            return
        raise ValueError(f"Unsupported pack file (expected .zip or .rfh): {pack_path}")

    # Directory: index .zip archives first (in precedence order), then loose .rfh files.
    zip_files = [
        p for p in pack_path.iterdir()
        if p.is_file() and p.suffix.lower() == ".zip"
    ]
    zip_files.sort(key=archive_sort_key)
    for zp in zip_files:
        _index_zip(zp, index, sources, include_managers)

    rfh_files = [
        p for p in pack_path.rglob("*")
        if p.is_file() and p.suffix.lower() == ".rfh"
    ]
    rfh_files.sort(key=lambda p: p.relative_to(pack_path).as_posix().lower())
    if rfh_files:
        sources.append(str(pack_path))
        for rp in rfh_files:
            uid = rp.stem
            if uid:
                index[uid] = ("file", str(rp), "")


def discover_heads(
    pack: Path | str,
    extra_packs: list[Path | str] | None = None,
    include_managers: bool = False,
) -> tuple[dict[str, tuple[str, str, str]], list[str]]:
    """Discover all .rfh heads across pack and extra_packs.

    Returns (index, sources) where index maps uid -> (kind, path, member) and
    sources is the ordered list of archives/dirs that contributed at least one head.
    Later sources overwrite earlier ones for duplicate uid stems.
    """
    index: dict[str, tuple[str, str, str]] = {}
    sources: list[str] = []
    all_packs = [Path(pack)] + [Path(p) for p in (extra_packs or [])]
    for p in all_packs:
        _index_pack_path(p, index, sources, include_managers)
    return index, sources


def _worker_init() -> None:
    _set_thread_guard()


def _read_rfh_bytes(kind: str, src_path: str, member: str) -> bytes:
    if kind == "zip":
        zf = _zips.get(src_path)
        if zf is None:
            zf = zipfile.ZipFile(src_path, "r")
            _zips[src_path] = zf
        return zf.read(member)
    with open(src_path, "rb") as f:
        return f.read()


def _read_valid_eyes_json(path: str) -> dict[str, Any] | None:
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("eyes"), list):
        return None
    return data


def _cleanup_tmp(*paths: str) -> None:
    for path in paths:
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            pass


def process_head(
    uid: str,
    source: tuple[str, str, str],
    out_dir: str,
    force: bool = False,
) -> dict[str, Any]:
    """Convert one head to <uid>.glb and <uid>.eyes.json atomically."""
    from . import rf_eyes, rfh_to_glb

    glb_path = os.path.join(out_dir, f"{uid}.glb")
    glb_tmp = glb_path + ".tmp"
    eyes_path = os.path.join(out_dir, f"{uid}.eyes.json")
    eyes_tmp = eyes_path + ".tmp"

    stage = "glb"
    glb_written = False
    glb_status = "skipped"
    eyes_status = "skipped"

    try:
        need_glb = force or (not os.path.exists(glb_path)) or (os.path.getsize(glb_path) == 0)
        if need_glb:
            kind, src_path, member = source
            raw = _read_rfh_bytes(kind, src_path, member)
            glb_bytes = rfh_to_glb.convert_rfh_bytes_to_glb(raw)
            with open(glb_tmp, "wb") as f:
                f.write(glb_bytes)
            os.replace(glb_tmp, glb_path)
            glb_written = True
            glb_status = "converted"

        stage = "eyes"
        existing_eyes = None if (force or glb_written) else _read_valid_eyes_json(eyes_path)
        if existing_eyes is None:
            res = rf_eyes.analyse(glb_path, radius_m=EYE_RADIUS_M, want_texture=False)
            sf = rf_eyes.side_file(res, EYE_RADIUS_M)
            payload = json.dumps(sf, indent=1) + "\n"
            with open(eyes_tmp, "w", encoding="utf-8", newline="\n") as f:
                f.write(payload)
            os.replace(eyes_tmp, eyes_path)
            eyes_status = "computed"
            has_eyes = len(sf.get("eyes", [])) > 0
        else:
            has_eyes = len(existing_eyes.get("eyes", [])) > 0

        return {
            "uid": uid,
            "ok": True,
            "glb_status": glb_status,
            "eyes_status": eyes_status,
            "has_eyes": has_eyes,
        }
    except Exception as exc:
        _cleanup_tmp(glb_tmp, eyes_tmp)
        return {
            "uid": uid,
            "ok": False,
            "glb_status": glb_status if stage == "eyes" else "failed",
            "eyes_status": "failed",
            "has_eyes": False,
            "failure": {
                "uid": uid,
                "stage": stage,
                "error": f"{type(exc).__name__}: {exc}",
                "traceback": traceback.format_exc(),
            },
        }


def run_facepack(
    pack: Path | str,
    out: Path | str,
    *,
    extra_packs: list[Path | str] | None = None,
    workers: int | None = None,
    ids: list[str] | None = None,
    force: bool = False,
    include_managers: bool = False,
    report_path: Path | str | None = None,
    quiet: bool = False,
) -> tuple[int, dict[str, Any]]:
    t0 = time.monotonic()
    out_dir = Path(out)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_dir_str = str(out_dir)

    if workers is None:
        workers = min(os.cpu_count() or 4, 5)
    workers = max(1, int(workers))

    index, sources = discover_heads(
        pack,
        extra_packs=extra_packs,
        include_managers=include_managers,
    )

    selected_uids = sorted(index.keys())
    if ids is not None:
        want = {u.strip() for u in ids if u.strip()}
        selected_uids = [u for u in selected_uids if u in want]

    total = len(selected_uids)
    if not quiet:
        print(
            f"facepack: discovered={total} sources={len(sources)} workers={workers} out={out_dir_str}",
            flush=True,
        )

    converted_glb = 0
    skipped_glb = 0
    computed_eyes = 0
    skipped_eyes = 0
    with_eyes = 0
    eyeless = 0
    failures: list[dict[str, Any]] = []

    def _accumulate(result: dict[str, Any], done_count: int) -> None:
        nonlocal converted_glb, skipped_glb, computed_eyes, skipped_eyes, with_eyes, eyeless
        if result["glb_status"] == "converted":
            converted_glb += 1
        elif result["glb_status"] == "skipped":
            skipped_glb += 1

        if result["ok"]:
            if result["eyes_status"] == "computed":
                computed_eyes += 1
            elif result["eyes_status"] == "skipped":
                skipped_eyes += 1
            if result["has_eyes"]:
                with_eyes += 1
            else:
                eyeless += 1
        else:
            failures.append(result["failure"])

        if not quiet and (done_count % 50 == 0 or done_count == total):
            elapsed = time.monotonic() - t0
            print(
                f"facepack: {done_count}/{total} glb={converted_glb}(+{skipped_glb} skip) "
                f"eyes={computed_eyes}(+{skipped_eyes} skip) failed={len(failures)} "
                f"elapsed={elapsed:.1f}s",
                flush=True,
            )

    if total > 0:
        if workers == 1:
            try:
                for i, uid in enumerate(selected_uids, 1):
                    res = process_head(uid, index[uid], out_dir_str, force=force)
                    _accumulate(res, i)
            finally:
                for zf in _zips.values():
                    try:
                        zf.close()
                    except OSError:
                        pass
                _zips.clear()
        else:
            with ProcessPoolExecutor(max_workers=workers, initializer=_worker_init) as ex:
                futs = [
                    ex.submit(process_head, uid, index[uid], out_dir_str, force)
                    for uid in selected_uids
                ]
                for i, fut in enumerate(as_completed(futs), 1):
                    _accumulate(fut.result(), i)

    failures.sort(key=lambda item: item["uid"])
    elapsed_s = round(time.monotonic() - t0, 3)

    report: dict[str, Any] = {
        "pack": str(pack),
        "out": out_dir_str,
        "sources": sources,
        "total_discovered": total,
        "converted_glb": converted_glb,
        "skipped_glb": skipped_glb,
        "computed_eyes": computed_eyes,
        "skipped_eyes": skipped_eyes,
        "with_eyes": with_eyes,
        "eyeless": eyeless,
        "failed": len(failures),
        "elapsed_s": elapsed_s,
        "failures": failures,
    }

    rep_path = Path(report_path) if report_path else (out_dir / "facepack_report.json")
    rep_path.parent.mkdir(parents=True, exist_ok=True)
    rep_tmp = str(rep_path) + ".tmp"
    with open(rep_tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(report, f, indent=2)
        f.write("\n")
    os.replace(rep_tmp, rep_path)

    exit_code = 0 if (len(failures) == 0 and total > 0) else 1
    return exit_code, report


def build_parser() -> argparse.ArgumentParser:
    default_workers = min(os.cpu_count() or 4, 5)
    ap = argparse.ArgumentParser(
        prog="python -m fm27_to_ue5.facepack",
        description="Convert RealFaces .rfh/.zip packs to skinned GLBs and .eyes.json side files.",
    )
    ap.add_argument("pack", help="Single .zip archive, directory of .zip archives, or directory of .rfh files.")
    ap.add_argument("out", help="Output directory for <uid>.glb and <uid>.eyes.json files.")
    ap.add_argument(
        "--extra-pack",
        action="append",
        default=[],
        metavar="PATH",
        help="Additional patch .zip or directory layered on top of PACK (repeatable).",
    )
    ap.add_argument(
        "--workers",
        type=int,
        default=default_workers,
        help=f"Worker process count (default: {default_workers}).",
    )
    ap.add_argument(
        "--ids",
        default="",
        help="Optional comma-separated list of UIDs to process.",
    )
    ap.add_argument(
        "--force",
        action="store_true",
        help="Re-convert GLB and recompute eyes even if output files already exist.",
    )
    ap.add_argument(
        "--include-managers",
        action="store_true",
        help="Include archives whose filename contains 'manager' (skipped by default).",
    )
    ap.add_argument(
        "--report",
        default="",
        metavar="PATH",
        help="Path to write JSON summary report (default: OUT/facepack_report.json).",
    )
    ap.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress progress output.",
    )
    return ap


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    ids = [s.strip() for s in args.ids.split(",") if s.strip()] if args.ids else None
    exit_code, _ = run_facepack(
        args.pack,
        args.out,
        extra_packs=args.extra_pack,
        workers=args.workers,
        ids=ids,
        force=args.force,
        include_managers=args.include_managers,
        report_path=args.report or None,
        quiet=args.quiet,
    )
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
