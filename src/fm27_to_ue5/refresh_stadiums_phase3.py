"""Deterministic offline Phase 3 stadium geometry auditor and stadium.json refresher.

Scans one stadium folder or an entire converted stadiums/ library (100% offline,
zero human or LLM input) using stadium_pack_checks.analyze_stadium_phase3:
- Measures South TV-gantry overhead sightline blockers and computes per-stadium
  roof_cutaway_y_cm / roof_cutaway_min_z_cm overrides when defaults (-3350 / 1150)
  would leave low or deep-overhang South roofs in frame.
- Measures the share of the pitch in shade under the Day Clear sun and computes
  pitch_day_shade where it is large enough to change the exposure.
- Measures how much sky the centre spot sees and sets roof_closed (no rain or snow)
  and indoor_lighting (floodlit at any time of day) where the roof is shut.
- Validates automatic crowd seat-tier coverage (C_* / audi_seat_mat or sloped
  stand fallback) and estimated spectator counts.
- Flags broken or outlier world bounds (e.g. >5 km stray coordinates like 838).
- Counts GLB giant screens (*elbd* / *scoreboard*) and pitchside static adboards.

With --write-hints, updates stadium.json in place ONLY when one of these hints
changes, preserving hardlinks/aliases safely by writing atomically per folder
without touching .glb files or stadium_pack_batch.py progress ledgers.
"""

from __future__ import annotations

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import sys
import time

try:
    from .stadium_pack_checks import (
        PHASE3_DEFAULT_ROOF_CUTAWAY_MIN_Z_CM,
        PHASE3_DEFAULT_ROOF_CUTAWAY_Y_CM,
        PHASE3_HINT_KEYS,
        analyze_stadium_phase3,
    )
    from .stadium_lamps import write_lamps
except ImportError:
    from stadium_pack_checks import (
        PHASE3_DEFAULT_ROOF_CUTAWAY_MIN_Z_CM,
        PHASE3_DEFAULT_ROOF_CUTAWAY_Y_CM,
        PHASE3_HINT_KEYS,
        analyze_stadium_phase3,
    )
    from stadium_lamps import write_lamps


def discover_stadium_dirs(stadiums_root: Path) -> list[Path]:
    """Return sorted stadium directories containing both stadium.glb and stadium.json."""
    found: list[Path] = []
    if (stadiums_root / "stadium.glb").is_file() and (stadiums_root / "stadium.json").is_file():
        return [stadiums_root]

    for child in sorted(stadiums_root.iterdir(), key=lambda p: p.name.lower()):
        if not child.is_dir():
            continue
        if (child / "stadium.glb").is_file() and (child / "stadium.json").is_file():
            found.append(child)
        elif child.name == "_extras":
            for extra in sorted(child.iterdir(), key=lambda p: p.name.lower()):
                if extra.is_dir() and (extra / "stadium.glb").is_file() and (extra / "stadium.json").is_file():
                    found.append(extra)
    return found


def _file_identity(path: Path) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
        if st.st_ino:
            return (st.st_dev, st.st_ino)
    except OSError:
        return None
    return None


def _spec_transform_key(spec: dict) -> tuple:
    rot = spec.get("rotation_deg", [0, 0, 0])
    off = spec.get("offset_cm", [0, 0, 0])
    scale = float(spec.get("scale", 1.0))
    return (
        tuple(round(float(x), 4) for x in rot) if isinstance(rot, list) else (0.0, 0.0, 0.0),
        tuple(round(float(x), 4) for x in off) if isinstance(off, list) else (0.0, 0.0, 0.0),
        round(scale, 6),
    )


def _apply_hints_to_spec(spec: dict, hints: dict) -> tuple[dict, bool]:
    """Return (updated_spec, changed) applying the deterministic geometry hints."""
    updated = dict(spec)
    changed = False
    for key in PHASE3_HINT_KEYS:
        if key in hints:
            if updated.get(key) != hints[key]:
                updated[key] = hints[key]
                changed = True
        elif key in updated:
            del updated[key]
            changed = True
    return updated, changed


def _atomic_write_json(path: Path, data: dict) -> None:
    payload = json.dumps(data, indent=2) + "\n"
    tmp = path.with_name(f".{path.name}.phase3.tmp")
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, path)


def run_audit(
    stadium_dirs: list[Path],
    *,
    root_for_rel: Path,
    write_hints: bool = False,
) -> dict:
    t0 = time.perf_counter()
    cache: dict[tuple, tuple[dict, dict]] = {}
    records: list[dict] = []
    updated_specs: list[str] = []
    updated_resolved_paths: set[Path] = set()
    error_count = 0

    for idx, folder in enumerate(stadium_dirs, 1):
        try:
            rel_id = str(folder.relative_to(root_for_rel)).replace("\\", "/")
        except ValueError:
            rel_id = folder.name
        glb_path = folder / "stadium.glb"
        json_path = folder / "stadium.json"

        try:
            spec = json.loads(json_path.read_text(encoding="utf-8"))
        except Exception as exc:
            error_count += 1
            records.append({"stadium": rel_id, "status": "error", "error": f"Bad stadium.json: {exc}"})
            continue

        glb_id = _file_identity(glb_path)
        cache_key = (glb_id, _spec_transform_key(spec)) if glb_id is not None else None
        cached_hit = cache_key is not None and cache_key in cache

        try:
            if cached_hit:
                hints, report = cache[cache_key]
            else:
                hints, report = analyze_stadium_phase3(glb_path, spec)
                if cache_key is not None:
                    cache[cache_key] = (hints, report)
        except Exception as exc:
            error_count += 1
            records.append({"stadium": rel_id, "status": "error", "error": str(exc)})
            continue

        updated_spec, changed = _apply_hints_to_spec(spec, hints)
        wrote_file = False
        if write_hints and changed:
            resolved_json = json_path.resolve()
            if resolved_json not in updated_resolved_paths:
                _atomic_write_json(json_path, updated_spec)
                updated_resolved_paths.add(resolved_json)
                wrote_file = True
                updated_specs.append(rel_id)
        if write_hints and not (folder / "lamps.json").exists():
            write_lamps(folder)     # where the floodlights hang (r.FM27.LampGlow)

        records.append({
            "stadium": rel_id,
            "status": "ok",
            "cached_alias": cached_hit,
            "hints": hints,
            "spec_would_change": changed,
            "spec_written": wrote_file,
            "phase3": report,
        })

        if idx % 50 == 0 or idx == len(stadium_dirs):
            elapsed = time.perf_counter() - t0
            print(f"[{idx}/{len(stadium_dirs)}] scanned ({len(cache)} unique GLBs) in {elapsed:.1f}s", flush=True)

    ok_records = [r for r in records if r["status"] == "ok"]
    seat_modes = Counter(r["phase3"]["seat_mode"] for r in ok_records)
    bounds_failures = [r["stadium"] for r in ok_records if not r["phase3"]["bounds_ok"]]
    seat_failures = [r["stadium"] for r in ok_records if not r["phase3"]["seat_coverage_ok"]]
    custom_cutaways = [
        {
            "stadium": r["stadium"],
            "hints": r["hints"],
            "south_overhang_area_m2": r["phase3"]["south_overhang_area_m2"],
            "south_low_roof_area_m2": r["phase3"]["south_low_roof_area_m2"],
        }
        for r in ok_records
        if r["phase3"]["uses_custom_roof_cutaway"]
    ]
    total_mats = sum(r["phase3"]["material_count"] for r in ok_records)
    mats_with_nrm = sum(r["phase3"]["materials_with_normal_map"] for r in ok_records)
    mats_with_mr = sum(r["phase3"]["materials_with_mr_map"] for r in ok_records)
    with_screens = sum(1 for r in ok_records if r["phase3"]["glb_screen_meshes"] > 0)
    with_adboards = sum(1 for r in ok_records if r["phase3"]["glb_pitchside_adboard_meshes"] > 0)
    est_specs = [r["phase3"]["estimated_spectators"] for r in ok_records]

    summary = {
        "total_stadiums": len(records),
        "unique_glbs_analyzed": len(cache),
        "ok_count": len(ok_records),
        "error_count": error_count,
        "elapsed_seconds": round(time.perf_counter() - t0, 2),
        "write_hints": write_hints,
        "specs_changed_count": sum(1 for r in ok_records if r["spec_would_change"]),
        "specs_written_count": len(updated_specs),
        "default_roof_cutaway_y_cm": PHASE3_DEFAULT_ROOF_CUTAWAY_Y_CM,
        "default_roof_cutaway_min_z_cm": PHASE3_DEFAULT_ROOF_CUTAWAY_MIN_Z_CM,
        "custom_roof_cutaway_count": len(custom_cutaways),
        "bounds_ok_count": len(ok_records) - len(bounds_failures),
        "bounds_failure_stadiums": bounds_failures,
        "seat_coverage_ok_count": len(ok_records) - len(seat_failures),
        "seat_coverage_failure_stadiums": seat_failures,
        "seat_modes": dict(seat_modes),
        "estimated_spectators_min": min(est_specs) if est_specs else 0,
        "estimated_spectators_median": int(sorted(est_specs)[len(est_specs) // 2]) if est_specs else 0,
        "estimated_spectators_max": max(est_specs) if est_specs else 0,
        "stadiums_with_glb_screens": with_screens,
        "stadiums_using_fascia_scoreboard": len(ok_records) - with_screens,
        "stadiums_with_pitchside_adboards": with_adboards,
        "total_materials": total_mats,
        "materials_with_normal_map": mats_with_nrm,
        "materials_with_mr_map": mats_with_mr,
        "custom_roof_cutaway_stadiums": custom_cutaways,
    }
    return {"summary": summary, "stadiums": records}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--stadiums-dir",
        type=Path,
        default=Path(r"E:\Projects\fm27-renderer\stadiums"),
        help="Single stadium directory or root stadiums/ library directory",
    )
    parser.add_argument(
        "--only",
        action="append",
        default=[],
        help="Optional stadium folder name(s) to restrict the scan to (repeatable)",
    )
    parser.add_argument(
        "--write-hints",
        action="store_true",
        help="Write the geometry hints (roof cutaway, pitch shade, closed roof, indoor lighting) into stadium.json in place",
    )
    parser.add_argument(
        "--report",
        type=Path,
        help="Optional output JSON path for the full machine-readable audit report",
    )
    args = parser.parse_args(argv)

    if not args.stadiums_dir.exists():
        print(f"ERROR: directory not found: {args.stadiums_dir}", file=sys.stderr)
        return 2

    stadium_dirs = discover_stadium_dirs(args.stadiums_dir)
    if args.only:
        wanted = {s.lower() for s in args.only}
        stadium_dirs = [
            d for d in stadium_dirs
            if d.name.lower() in wanted
            or str(d.relative_to(args.stadiums_dir)).replace("\\", "/").lower() in wanted
        ]
    if not stadium_dirs:
        print(f"ERROR: no stadium.glb + stadium.json pairs found under {args.stadiums_dir}", file=sys.stderr)
        return 2

    result = run_audit(
        stadium_dirs,
        root_for_rel=args.stadiums_dir,
        write_hints=args.write_hints,
    )
    summary = result["summary"]
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")

    print("\n=== Phase 3C Offline Stadium Audit Summary ===")
    print(f"Total stadiums: {summary['total_stadiums']} ({summary['unique_glbs_analyzed']} unique GLBs) in {summary['elapsed_seconds']}s")
    print(f"OK: {summary['ok_count']} | Errors: {summary['error_count']}")
    print(f"Bounds OK: {summary['bounds_ok_count']}/{summary['ok_count']} | Outliers: {summary['bounds_failure_stadiums']}")
    print(f"Seat coverage OK: {summary['seat_coverage_ok_count']}/{summary['ok_count']} | Modes: {summary['seat_modes']} | Est. spectators min/med/max: {summary['estimated_spectators_min']}/{summary['estimated_spectators_median']}/{summary['estimated_spectators_max']}")
    print(f"Custom South roof cutaway hints needed: {summary['custom_roof_cutaway_count']}/{summary['ok_count']} (written: {summary['specs_written_count']})")
    print(f"GLB giant screens: {summary['stadiums_with_glb_screens']}/{summary['ok_count']} | Fascia fallback: {summary['stadiums_using_fascia_scoreboard']}")
    print(f"Materials: {summary['total_materials']} total, {summary['materials_with_normal_map']} normal maps, {summary['materials_with_mr_map']} MR maps")
    return 0 if summary["error_count"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
