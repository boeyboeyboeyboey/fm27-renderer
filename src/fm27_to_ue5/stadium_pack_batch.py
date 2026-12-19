"""Safely catalog and resume the FM27 stadium pack conversion rollout."""

from __future__ import annotations

import argparse
import ctypes
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import uuid
from zipfile import ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ARCHIVE = ROOT / "downloads" / "FM27 3D Stadium and Environment Megapack V4.0 - Public.zip"
MAP_MEMBER = "BepInEx/plugins/StadiumInjection/team_mappings.txt"
BUNDLE_PREFIX = "BepInEx/plugins/CustomStadium/"
CONVERTER = ROOT / "src" / "fm27_to_ue5" / "stadium_to_glb.py"
UNITYPY_PYTHON = ROOT / "downloads" / ".unitypy" / "Scripts" / "python.exe"
STADIUMS = ROOT / "stadiums"
RUN_ROOT = ROOT / "recordings" / "ue5" / "stadium_rollout"
PROGRESS_FILE = RUN_ROOT / "progress.json"
EVENTS_FILE = RUN_ROOT / "events.jsonl"
MAX_TEAM_ID = 2_147_483_647
MIN_FREE_RESERVE = 4 * 1024**3
MIN_OUTPUT_ESTIMATE = 128 * 1024**2
SCHEMA_VERSION = 1
# Exact empty-stderr exits observed when Windows interrupted the converter process.
WINDOWS_CONVERTER_INTERRUPTION_CODES = frozenset((0xC000026B, 0x40010004))
WINDOWS_CONVERTER_INTERRUPTION_VALUES = frozenset((
    0xC000026B,
    0xC000026B - (1 << 32),
    0x40010004,
))
WINDOWS_CONVERTER_INTERRUPTION_RETRY_REASON = (
    "retry pending after a recognized Windows converter process interruption"
)
PRESERVED_STATES = ("preserved_existing_complete_pair", "preserved_existing_incomplete_pair")
TERMINAL_TEAM_STATES = ("success", *PRESERVED_STATES)
MEMBER_TERMINAL_STATES = (
    "complete", "complete_with_existing_incomplete", "preserved_existing",
    "preserved_existing_incomplete", "unassigned",
)
JUNCTION_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$id = $env:FM27_TEAM_ID
if ($id -notmatch '^[1-9][0-9]{0,9}$' -or [long]$id -gt 2147483647) { throw 'Invalid numeric team ID.' }
$trimChars = [char[]]@([IO.Path]::DirectorySeparatorChar, [IO.Path]::AltDirectorySeparatorChar)
$logicalRoot = [IO.Path]::GetFullPath($env:FM27_LOGICAL_ROOT).TrimEnd($trimChars)
$physicalRoot = [IO.Path]::GetFullPath($env:FM27_PHYSICAL_ROOT).TrimEnd($trimChars)
$link = [IO.Path]::GetFullPath($env:FM27_LINK)
$target = [IO.Path]::GetFullPath($env:FM27_TARGET)
if ([IO.Path]::GetDirectoryName($link) -ne $logicalRoot -or [IO.Path]::GetFileName($link) -ne $id) { throw 'Logical link is outside its approved numeric root.' }
if ([IO.Path]::GetDirectoryName($target) -ne $physicalRoot -or [IO.Path]::GetFileName($target) -ne $id) { throw 'Physical target is outside its approved numeric root.' }
if (-not (Test-Path -LiteralPath $target -PathType Container)) { throw 'Physical target does not exist.' }
if (Test-Path -LiteralPath $link) { throw 'Logical link path already exists.' }
New-Item -ItemType Junction -Path $link -Target $target | Out-Null
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalize_name(value: str) -> str:
    """Use only the pack's documented trim + Unicode casefold match."""
    return value.strip().casefold()


def canonical_team_id(raw: str) -> str | None:
    token = raw.strip()
    if not token.isascii() or not token.isdecimal():
        return None
    value = int(token)
    if not 0 < value <= MAX_TEAM_ID:
        return None
    return str(value)


def team_id_arg(raw: str) -> str:
    value = canonical_team_id(raw)
    if value is None:
        raise argparse.ArgumentTypeError("team IDs must be positive decimal int32 values")
    return value


def _bundle_infos(archive: ZipFile) -> list[ZipInfo]:
    prefix = BUNDLE_PREFIX.casefold()
    found = []
    for info in archive.infolist():
        name = info.filename.replace("\\", "/")
        if info.is_dir() or not name.casefold().startswith(prefix):
            continue
        if name.rsplit("/", 1)[-1].casefold().endswith(".bundle"):
            found.append(info)
    return sorted(found, key=lambda item: (item.filename.casefold(), item.filename, item.CRC))


def _row_team_prefix(parts: list[str]) -> tuple[str | None, str]:
    """Classify map-key syntax without interpreting multi-key rows as aliases."""
    if len(parts) != 1:
        bare_numeric = [part.strip().isascii() and part.strip().isdecimal() for part in parts]
        if len(parts) > 1 and all(bare_numeric):
            return None, "ignored_multi_key"
        return None, "ignored_non_numeric_key"
    token = parts[0].strip()
    if not token.isascii() or not token.isdecimal():
        return None, "ignored_non_numeric_key"
    team_id = canonical_team_id(token)
    if team_id is None:
        return None, "invalid_team_id"
    return team_id, "candidate"


def _mapping_outcomes(text: str, bundle_infos: list[ZipInfo]) -> tuple[list[dict], dict[str, dict]]:
    by_basename: dict[str, list[ZipInfo]] = {}
    for info in bundle_infos:
        basename = info.filename.replace("\\", "/").rsplit("/", 1)[-1]
        by_basename.setdefault(normalize_name(basename), []).append(info)

    rows: list[dict] = []
    candidates: dict[str, list[dict]] = {}
    for line_number, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if ":" not in line:
            rows.append({"line": line_number, "raw": raw_line, "status": "malformed", "reason": "missing colon"})
            continue
        fields = line.split(":")
        key_parts, basename = fields[:-1], fields[-1].strip()
        team_id, key_status = _row_team_prefix(key_parts)
        row = {"line": line_number, "raw": raw_line, "basename": basename, "status": key_status}
        if team_id is not None:
            row["team_id"] = team_id
            if not basename:
                row["status"] = "default_mapping"
                row["reason"] = "empty bundle name selects the default stadium"
            else:
                row["normalized_basename"] = normalize_name(basename)
                row["status"] = "pending_match"
                candidates.setdefault(team_id, []).append(row)
        elif key_status == "ignored_multi_key":
            row["reason"] = "row contains multiple numeric team IDs"
        elif key_status == "ignored_non_numeric_key":
            row["reason"] = "map label or non-numeric team key"
        elif key_status == "invalid_team_id":
            row["reason"] = "team ID is not a positive signed int32 value"
        rows.append(row)

    assignments: dict[str, dict] = {}
    for team_id, team_rows in candidates.items():
        targets = {row["normalized_basename"] for row in team_rows}
        if len(targets) > 1:
            status, reason = "conflict", "team ID maps to more than one exact basename"
            matches = []
        else:
            target = next(iter(targets))
            matches = by_basename.get(target, [])
            if not matches:
                status, reason = "missing", "mapped basename is absent from the ZIP inventory"
            elif len(matches) != 1:
                status, reason = "ambiguous", "mapped basename matches multiple ZIP members"
            else:
                status, reason = "matched", "one exact casefolded basename match"
        for row in team_rows:
            row["status"] = status
            row["reason"] = reason
        if status == "matched":
            assignments[team_id] = {
                "member": matches[0].filename,
                "mapping_lines": [row["line"] for row in team_rows],
            }

    return rows, assignments


def build_catalog(archive_path: Path, map_member: str = MAP_MEMBER) -> dict:
    archive_path = archive_path.resolve()
    stat = archive_path.stat()
    with ZipFile(archive_path) as archive:
        infos = _bundle_infos(archive)
        mapping_info = [info for info in archive.infolist() if info.filename == map_member]
        if len(mapping_info) != 1:
            raise ValueError(f"expected one exact mapping member {map_member!r}, found {len(mapping_info)}")
        mapping_bytes = archive.read(mapping_info[0])
        mapping_text = mapping_bytes.decode("utf-8-sig")
        mapping_rows, assignments = _mapping_outcomes(mapping_text, infos)

    teams_by_member: dict[str, list[str]] = {}
    for team_id, assignment in assignments.items():
        teams_by_member.setdefault(assignment["member"], []).append(team_id)

    members = []
    inventory_digest_data = []
    for info in infos:
        team_ids = sorted(teams_by_member.get(info.filename, []), key=lambda value: (int(value), value))
        member = {
            "member": info.filename,
            "crc32": info.CRC,
            "file_size": info.file_size,
            "compressed_size": info.compress_size,
            "team_ids": team_ids,
            "status": "pending" if team_ids else "unassigned",
            "team_statuses": {team_id: {"status": "pending"} for team_id in team_ids},
            "reason": None if team_ids else "no safe single-ID mapping resolves to this bundle",
            "attempts": 0,
        }
        members.append(member)
        inventory_digest_data.append([info.filename, info.CRC, info.file_size, info.compress_size])

    digest_input = {
        "archive_members": inventory_digest_data,
        "mapping_sha256": hashlib.sha256(mapping_bytes).hexdigest(),
        "mapping_member": map_member,
    }
    catalog_digest = hashlib.sha256(json.dumps(digest_input, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
    counts: dict[str, int] = {}
    for row in mapping_rows:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    assigned_team_count = sum(len(member["team_ids"]) for member in members)
    assigned_member_count = sum(bool(member["team_ids"]) for member in members)
    return {
        "archive": {
            "path": str(archive_path),
            "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
            "member": map_member,
            "catalog_sha256": catalog_digest,
        },
        "mapping_outcomes": mapping_rows,
        "mapping_counts": counts,
        "members": members,
        "summary": {
            "bundle_count": len(members),
            "assigned_bundle_count": assigned_member_count,
            "unassigned_bundle_count": len(members) - assigned_member_count,
            "safe_team_id_count": assigned_team_count,
            "alias_team_id_count": assigned_team_count - assigned_member_count,
        },
    }


def _json_bytes(value: object, *, pretty: bool = True) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2 if pretty else None, sort_keys=True) + "\n").encode("utf-8")


def atomic_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temp_path.write_bytes(_json_bytes(value))
        for attempt in range(6):
            try:
                os.replace(temp_path, path)
                break
            except PermissionError:
                if attempt == 5:
                    raise
                time.sleep(0.05 * (attempt + 1))
    finally:
        if temp_path.exists():
            temp_path.unlink()


def append_event(path: Path, event: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab") as stream:
        stream.write(_json_bytes(event, pretty=False))


def _event(kind: str, **fields) -> dict:
    return {"at": utc_now(), "kind": kind, **fields}


def _merge_progress(catalog: dict, existing: dict | None) -> dict:
    if existing is None:
        return {
            "schema_version": SCHEMA_VERSION,
            "created_at": utc_now(),
            "updated_at": utc_now(),
            "archive": catalog["archive"],
            "catalog_summary": catalog["summary"],
            "mapping_outcomes": catalog["mapping_outcomes"],
            "mapping_counts": catalog["mapping_counts"],
            "members": {item["member"]: item for item in catalog["members"]},
        }
    if existing.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("progress schema differs; preserve the existing file and use a fresh rollout root")
    old_archive = existing.get("archive", {})
    if old_archive.get("catalog_sha256") != catalog["archive"]["catalog_sha256"]:
        raise ValueError("archive inventory or team map differs from saved progress; refusing to reuse it")
    old_members = existing.get("members", {})
    merged = {}
    for fresh in catalog["members"]:
        old = old_members.get(fresh["member"])
        if old is not None:
            for field in ("crc32", "file_size", "team_ids"):
                if old.get(field) != fresh.get(field):
                    raise ValueError(f"saved progress metadata changed for {fresh['member']!r}")
            fresh.update(old)
            reclassified_legacy_team = False
            for team_id in fresh.get("team_ids", []):
                state = fresh.setdefault("team_statuses", {}).setdefault(team_id, {"status": "pending"})
                if state.get("status") == "preserved_existing":
                    state.update({"status": "pending", "reason": "reclassifying untyped preserved output from an older ledger"})
                    reclassified_legacy_team = True
            if reclassified_legacy_team:
                fresh.update({"status": "pending", "reason": "reclassifying legacy preserved output from an older ledger"})
            elif fresh.get("status") in ("preserved_existing", "preserved_existing_incomplete"):
                states = [fresh["team_statuses"][team_id].get("status", "pending") for team_id in fresh.get("team_ids", [])]
                if states and all(state in TERMINAL_TEAM_STATES for state in states):
                    fresh["status"] = _completed_member_status(fresh)
                    fresh.pop("reason", None)
                else:
                    fresh.update({"status": "pending", "reason": "reclassifying legacy preserved output from an older ledger"})
        merged[fresh["member"]] = fresh
    existing.update({
        "updated_at": utc_now(),
        "archive": catalog["archive"],
        "catalog_summary": catalog["summary"],
        "mapping_outcomes": catalog["mapping_outcomes"],
        "mapping_counts": catalog["mapping_counts"],
        "members": merged,
    })
    return existing


def load_or_create_progress(catalog: dict, progress_path: Path) -> dict:
    existing = json.loads(progress_path.read_text(encoding="utf-8")) if progress_path.exists() else None
    return _merge_progress(catalog, existing)


def stable_member_order(member: dict, seed: int) -> tuple:
    digest = hashlib.sha256(f"{seed}\0{member['member']}".encode("utf-8")).digest()
    return (member["file_size"], digest, member["member"].casefold(), member["member"])


def selectable_members(progress: dict, seed: int, retry_failed: bool, selected_teams: set[str] | None = None) -> list[dict]:
    selected = []
    for member in progress["members"].values():
        if not member.get("team_ids"):
            continue
        if selected_teams and not selected_teams.intersection(member["team_ids"]):
            continue
        status = member.get("status", "pending")
        if status in MEMBER_TERMINAL_STATES:
            continue
        if status in ("failed", "partial_failed") and not retry_failed:
            continue
        target_states = [member.get("team_statuses", {}).get(team_id, {}).get("status", "pending") for team_id in member["team_ids"]]
        if all(state in TERMINAL_TEAM_STATES for state in target_states):
            continue
        if not retry_failed and any(state == "failed" for state in target_states):
            continue
        selected.append(member)
    return sorted(selected, key=lambda item: stable_member_order(item, seed))


def _is_reparse_point(path: Path) -> bool:
    if os.name != "nt":
        return path.is_symlink()
    get_attributes = ctypes.windll.kernel32.GetFileAttributesW
    get_attributes.argtypes = (ctypes.c_wchar_p,)
    get_attributes.restype = ctypes.c_uint32
    attributes = get_attributes(str(path))
    return attributes != 0xFFFFFFFF and bool(attributes & 0x400)


def cleanup_owned_temp(path_value: str | None, temp_root: Path, owner_root: Path, expected_key: str | None = None) -> None:
    if not path_value:
        return
    path = Path(path_value).absolute()
    lexical_root = temp_root.absolute()
    if os.path.normcase(str(path.parent)) != os.path.normcase(str(lexical_root)):
        return
    try:
        resolved_owner = owner_root.resolve(strict=True)
        resolved_root = temp_root.resolve(strict=True)
        resolved_path = path.resolve(strict=True)
    except OSError:
        return
    if resolved_root.parent != resolved_owner or resolved_path.parent != resolved_root or resolved_path == resolved_root:
        return
    if expected_key is None or not path.name.startswith(expected_key + "-"):
        return
    if _is_reparse_point(owner_root) or _is_reparse_point(temp_root) or _is_reparse_point(path) or not path.exists():
        return
    shutil.rmtree(path)


@contextmanager
def exclusive_run_lock(path: Path):
    """Hold one OS lock so recovery cannot remove a live attempt's temp tree."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        stream.seek(0, os.SEEK_END)
        if stream.tell() == 0:
            stream.write(b"\0")
            stream.flush()
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError(f"another stadium batch process holds {path.name}") from exc
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _existing_pair_state(directory: Path) -> tuple[str, str]:
    if not directory.is_dir():
        return "preserved_existing_incomplete_pair", "existing target is not a stadium directory"
    try:
        glb_header(directory / "stadium.glb")
        spec = json.loads((directory / "stadium.json").read_text(encoding="utf-8"))
        if not isinstance(spec, dict):
            raise ValueError("stadium.json is not an object")
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        return "preserved_existing_incomplete_pair", f"existing pair is incomplete or structurally invalid: {exc}"
    return "preserved_existing_complete_pair", "existing GLB/spec pair is structurally complete but not proven by this run"


def _completed_member_status(member: dict) -> str:
    states = [member["team_statuses"][team_id]["status"] for team_id in member.get("team_ids", [])]
    if any(state == "preserved_existing_incomplete_pair" for state in states):
        if any(state == "success" for state in states):
            return "complete_with_existing_incomplete"
        return "preserved_existing_incomplete"
    if any(state == "success" for state in states):
        return "complete"
    return "preserved_existing"


def _known_converter_interruption_code(error_marker: str | None) -> int | None:
    """Return the normalized code for an exact, empty-stderr interruption marker."""
    prefix = "RuntimeError: converter exited with status "
    suffix = "; stderr excerpt: (empty)"
    if not isinstance(error_marker, str) or not error_marker.startswith(prefix) or not error_marker.endswith(suffix):
        return None
    raw_code = error_marker[len(prefix):-len(suffix)]
    try:
        parsed_code = int(raw_code, 10)
    except ValueError:
        return None
    if str(parsed_code) != raw_code or parsed_code not in WINDOWS_CONVERTER_INTERRUPTION_VALUES:
        return None
    normalized = parsed_code & 0xFFFFFFFF
    return normalized if normalized in WINDOWS_CONVERTER_INTERRUPTION_CODES else None


def _recover_known_converter_interruption(member: dict) -> dict | None:
    """Release only team failures carrying one of the exact known process-exit markers."""
    if member.get("status") not in ("failed", "partial_failed"):
        return None

    member_marker = None
    member_code = None
    for field in ("last_error", "reason"):
        candidate = member.get(field)
        code = _known_converter_interruption_code(candidate)
        if code is not None:
            member_marker = candidate
            member_code = code
            break

    recovered_team_ids = []
    recovered_codes = set()
    for team_id in member.get("team_ids", []):
        state = member.get("team_statuses", {}).get(team_id, {})
        if state.get("status") != "failed":
            continue
        state_marker = state.get("reason")
        state_code = _known_converter_interruption_code(state_marker)
        if state_code is None:
            if state_marker not in (None, ""):
                continue
            state_marker = member_marker
            state_code = member_code
        if state_code is None:
            continue

        if not state.get("last_error"):
            state["last_error"] = state_marker
        state.update({"status": "pending", "reason": WINDOWS_CONVERTER_INTERRUPTION_RETRY_REASON})
        recovered_team_ids.append(team_id)
        recovered_codes.add(state_code)

    if not recovered_team_ids:
        return None

    if not member.get("last_error"):
        member["last_error"] = member_marker or next(
            member["team_statuses"][team_id]["last_error"] for team_id in recovered_team_ids
        )
    remaining_failures = [
        state for state in member.get("team_statuses", {}).values()
        if state.get("status") == "failed"
    ]
    if remaining_failures:
        terminal_states = [
            state.get("status") for state in member.get("team_statuses", {}).values()
            if state.get("status") in TERMINAL_TEAM_STATES
        ]
        member["status"] = "partial_failed" if terminal_states else "failed"
    else:
        member.update({
            "status": "pending",
            "reason": WINDOWS_CONVERTER_INTERRUPTION_RETRY_REASON,
        })
    return {"team_ids": recovered_team_ids, "exit_codes": sorted(recovered_codes)}


def recover_known_converter_interruptions(progress: dict, progress_path: Path, events_path: Path) -> int:
    """Persist replay of exact known process interruptions before selecting new work.

    The caller holds the batch lock so a second controller cannot race this recovery.
    """
    recovered = []
    for member in progress["members"].values():
        result = _recover_known_converter_interruption(member)
        if result is not None:
            recovered.append({"member": member["member"], **result})
    if not recovered:
        return 0

    progress["updated_at"] = utc_now()
    atomic_json(progress_path, progress)
    for item in recovered:
        append_event(events_path, _event(
            "known_converter_interruption_recovered",
            member=item["member"], team_ids=item["team_ids"], exit_codes=item["exit_codes"],
        ))
    return len(recovered)


def recover_interrupted(progress: dict, run_root: Path, events_path: Path, spill_root: Path | None = None) -> None:
    for member in progress["members"].values():
        if member.get("status") != "processing":
            continue
        temp_dir = member.pop("active_temp_dir", None)
        key = hashlib.sha256(member["member"].encode("utf-8")).hexdigest()[:16]
        active_root = Path(member.pop("active_temp_root", str(run_root / "tmp")))
        allowed = [(run_root / "tmp", run_root)]
        if spill_root is not None:
            allowed.append((spill_root / "tmp", spill_root))
        for temp_root, owner_root in allowed:
            if active_root.absolute() == temp_root.absolute():
                cleanup_owned_temp(temp_dir, temp_root, owner_root, key)
                break
        for team_id in member.get("team_ids", []):
            team_status = member.get("team_statuses", {}).get(team_id, {})
            if team_status.get("status") == "processing":
                team_status.update({"status": "pending", "reason": "previous process ended before result was saved"})
        member.update({"status": "pending", "reason": "resuming an interrupted attempt"})
        append_event(events_path, _event("interrupted_attempt_recovered", member=member["member"]))


def reconcile_spill_publish_intents(progress: dict, spill_root: Path | None, progress_path: Path,
                                    events_path: Path) -> None:
    """Recover spill renames recorded before publication, or release intents whose rename never happened."""
    if spill_root is None:
        return
    spill_root = spill_root.resolve()
    changed = False
    intent_fields = (
        "spill_publish_target", "spill_publish_stage_dir", "spill_publish_glb_sha256",
        "spill_publish_spec_sha256",
    )
    for member in progress["members"].values():
        if Path(member.get("storage_root", "")).resolve() != spill_root:
            continue
        for team_id, state in member.get("team_statuses", {}).items():
            if state.get("status") == "success" or not state.get("spill_publish_target"):
                continue
            expected_target = spill_root / team_id
            recorded_target = Path(state["spill_publish_target"])
            if recorded_target.resolve() != expected_target.resolve():
                state.update({"status": "failed", "reason": "spill publish intent escapes the configured physical root"})
                changed = True
                continue
            if expected_target.exists() or _is_reparse_point(expected_target):
                state.update({
                    "status": "spill_staged",
                    "spill_staged_dir": str(expected_target),
                    "spill_staged_glb_sha256": state.get("spill_publish_glb_sha256"),
                    "spill_staged_spec_sha256": state.get("spill_publish_spec_sha256"),
                    "physical_output_dir": str(expected_target),
                    "reason": "recovering a validated spill publish intent",
                })
                member.setdefault("physical_output_dirs", {})[team_id] = str(expected_target)
                append_event(events_path, _event("spill_publish_intent_recovered", member=member["member"], team_id=team_id,
                                                 physical_output_dir=str(expected_target)))
            else:
                prior_status = state.get("status")
                state.update({"status": "pending" if prior_status != "failed" else "failed",
                              "reason": "spill publish stopped before the physical rename; safe to retry"})
                for field in intent_fields:
                    state.pop(field, None)
                append_event(events_path, _event("spill_publish_intent_released", member=member["member"], team_id=team_id))
            changed = True
    if changed:
        progress["updated_at"] = utc_now()
        atomic_json(progress_path, progress)


def glb_header(path: Path) -> dict:
    size = path.stat().st_size
    if size < 12:
        raise ValueError("GLB is shorter than its 12-byte header")
    with path.open("rb") as stream:
        header = stream.read(12)
    magic, version, declared_length = struct.unpack("<4sII", header)
    if magic != b"glTF" or version != 2:
        raise ValueError(f"invalid GLB header (magic={magic!r}, version={version})")
    if declared_length != size:
        raise ValueError(f"GLB length mismatch (header={declared_length}, file={size})")
    return {"bytes": size, "version": version, "declared_bytes": declared_length}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _persist_spill_publish_intent(member: dict, team_id: str, stage_dir: Path, physical_dir: Path,
                                  progress: dict, progress_path: Path, events_path: Path | None = None) -> None:
    state = member["team_statuses"][team_id]
    state.update({
        "status": "spill_publish_intent",
        "spill_publish_target": str(physical_dir),
        "spill_publish_stage_dir": str(stage_dir),
        "spill_publish_glb_sha256": member.get("glb_sha256"),
        "spill_publish_spec_sha256": sha256_file(stage_dir / "stadium.json"),
    })
    atomic_json(progress_path, progress)
    if events_path is not None:
        append_event(events_path, _event("spill_publish_intent_saved", member=member["member"], team_id=team_id,
                                         physical_target=str(physical_dir), stage_dir=str(stage_dir)))


def allocated_bytes(path: Path) -> int | None:
    if os.name != "nt":
        return None
    function = ctypes.WinDLL("kernel32", use_last_error=True).GetCompressedFileSizeW
    function.argtypes = (ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_uint32))
    function.restype = ctypes.c_uint32
    high = ctypes.c_uint32()
    ctypes.set_last_error(0)
    low = function(str(path), ctypes.byref(high))
    error = ctypes.get_last_error()
    if low == 0xFFFFFFFF and error:
        return None
    return (high.value << 32) | low


def create_junction(logical_dir: Path, physical_dir: Path, logical_root: Path, physical_root: Path, team_id: str) -> None:
    if canonical_team_id(team_id) != team_id:
        raise ValueError("junction team folder must be a canonical positive int32 ID")
    logical_root = logical_root.resolve(strict=True)
    physical_root = physical_root.resolve(strict=True)
    if _is_reparse_point(logical_root) or _is_reparse_point(physical_root):
        raise ValueError("junction roots cannot be junctions or other reparse points")
    if logical_dir.parent.resolve() != logical_root or logical_dir.name != team_id:
        raise ValueError("logical junction path is outside the stadiums root")
    if physical_dir.parent.resolve() != physical_root or physical_dir.name != team_id:
        raise ValueError("physical junction target is outside the spill root")
    if not physical_dir.is_dir() or _is_reparse_point(physical_dir) or logical_dir.exists() or _is_reparse_point(logical_dir):
        raise FileExistsError("junction target must exist and logical destination must not exist")
    powershell = shutil.which("powershell.exe") or shutil.which("powershell")
    if not powershell:
        raise FileNotFoundError("powershell.exe is required to create a stadium spill junction")
    env = os.environ.copy()
    env.update({
        "FM27_TEAM_ID": team_id,
        "FM27_LOGICAL_ROOT": str(logical_root),
        "FM27_PHYSICAL_ROOT": str(physical_root),
        "FM27_LINK": str(logical_dir),
        "FM27_TARGET": str(physical_dir),
    })
    result = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-Command", JUNCTION_SCRIPT],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", env=env, check=False,
    )
    if result.returncode != 0:
        excerpt = "\n".join(result.stderr.splitlines()[-10:])[-1200:]
        raise RuntimeError(f"New-Item Junction failed with status {result.returncode}; stderr excerpt: {excerpt or '(empty)'}")
    if not logical_dir.exists() or not _is_reparse_point(logical_dir) or not os.path.samefile(logical_dir, physical_dir):
        raise RuntimeError("created junction failed path and same-file verification")


def compress_glb(path: Path) -> dict:
    before_sha = sha256_file(path)
    before_logical = path.stat().st_size
    before_allocated = allocated_bytes(path)
    compact = shutil.which("compact.exe") or shutil.which("compact")
    if compact is None:
        return {"status": "unavailable", "reason": "compact.exe was not found", "sha256_before": before_sha,
                "sha256_after": before_sha, "logical_bytes_before": before_logical,
                "logical_bytes_after": path.stat().st_size, "allocated_bytes_before": before_allocated,
                "allocated_bytes_after": before_allocated}
    try:
        result = subprocess.run(
            [compact, "/C", "/A", "/EXE:LZX", str(path)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", check=False,
        )
    except OSError as exc:
        after_sha = sha256_file(path)
        if before_sha != after_sha:
            raise ValueError("compact.exe failed after changing the GLB SHA-256") from exc
        return {"status": "failed", "reason": f"{type(exc).__name__}: {exc}",
                "sha256_before": before_sha, "sha256_after": after_sha,
                "logical_bytes_before": before_logical, "logical_bytes_after": path.stat().st_size,
                "allocated_bytes_before": before_allocated, "allocated_bytes_after": allocated_bytes(path)}
    after_sha = sha256_file(path)
    record = {
        "status": "compressed" if result.returncode == 0 else "failed",
        "returncode": result.returncode,
        "sha256_before": before_sha,
        "sha256_after": after_sha,
        "logical_bytes_before": before_logical,
        "logical_bytes_after": path.stat().st_size,
        "allocated_bytes_before": before_allocated,
        "allocated_bytes_after": allocated_bytes(path),
        "stdout": result.stdout,
        "stderr": result.stderr,
    }
    if before_sha != after_sha:
        raise ValueError("compact.exe changed the GLB SHA-256; refusing to publish")
    glb_header(path)
    return record


def _assessor():
    if __package__:
        from .stadium_pack_checks import assess_stadium
    else:
        from stadium_pack_checks import assess_stadium
    return assess_stadium


def _attempt_log_path(run_root: Path, key: str, attempt: int, stream: str) -> Path:
    return run_root / "logs" / f"{key}.attempt-{attempt:03d}.{stream}.txt"


def _safe_publish(stage_dir: Path, final_dir: Path) -> None:
    if final_dir.exists():
        raise FileExistsError(f"destination already exists and will not be overwritten: {final_dir.name}")
    final_dir.parent.mkdir(parents=True, exist_ok=True)
    os.rename(stage_dir, final_dir)


def publish_outputs(stage_dir: Path, member: dict, stadiums_dir: Path, attempt_dir: Path, *,
                    physical_root: Path | None = None, progress: dict | None = None,
                    progress_path: Path | None = None, events_path: Path | None = None) -> dict:
    physical_root = physical_root or stadiums_dir
    is_spill = physical_root.resolve() != stadiums_dir.resolve()
    if is_spill and (progress is None or progress_path is None):
        raise ValueError("spill publication requires its persistent progress ledger")

    def save_progress() -> None:
        if progress is not None and progress_path is not None:
            atomic_json(progress_path, progress)

    def classify_existing(team_id: str) -> None:
        logical_dir = stadiums_dir / team_id
        physical_dir = physical_root / team_id
        state = member["team_statuses"][team_id]
        if logical_dir.exists():
            status, reason = _existing_pair_state(logical_dir)
            state.update({"status": status, "reason": reason})
        else:
            state.update({
                "status": "preserved_existing_incomplete_pair",
                "reason": "physical output directory exists without controller proof or a logical junction",
                "physical_target": str(physical_dir),
            })

    def save_spill_stage(team_id: str, physical_dir: Path) -> None:
        state = member["team_statuses"][team_id]
        state.update({
            "status": "spill_staged",
            "spill_staged_dir": str(physical_dir),
            "physical_output_dir": str(physical_dir),
            "spill_staged_glb_sha256": state.get("spill_publish_glb_sha256", member.get("glb_sha256")),
            "spill_staged_spec_sha256": state.get("spill_publish_spec_sha256", sha256_file(physical_dir / "stadium.json")),
        })
        member.setdefault("physical_output_dirs", {})[team_id] = str(physical_dir)
        save_progress()

    def publish_logical(team_id: str, physical_dir: Path, primary_id: str | None = None) -> None:
        logical_dir = stadiums_dir / team_id
        if is_spill:
            save_spill_stage(team_id, physical_dir)
            create_junction(logical_dir, physical_dir, stadiums_dir, physical_root, team_id)
        member["team_statuses"][team_id].update({
            "status": "success",
            "output_dir": str(logical_dir),
            "physical_output_dir": str(physical_dir),
            **({"alias_of": primary_id} if primary_id else {}),
        })
        member.setdefault("published_ids", []).append(team_id)
        member.setdefault("physical_output_dirs", {})[team_id] = str(physical_dir)
        save_progress()

    team_ids = member["team_ids"]
    newly_generated = []
    preserved = []
    for team_id in team_ids:
        state = member.setdefault("team_statuses", {}).setdefault(team_id, {"status": "pending"})
        if state.get("status") in TERMINAL_TEAM_STATES:
            continue
        logical_dir = stadiums_dir / team_id
        physical_dir = physical_root / team_id
        if logical_dir.exists() or (is_spill and physical_dir.exists()):
            classify_existing(team_id)
            preserved.append(team_id)
            continue
        newly_generated.append(team_id)

    if not newly_generated:
        return {"published_ids": [], "preserved_ids": preserved}

    primary_id = newly_generated[0]
    primary_dir = physical_root / primary_id
    if is_spill:
        _persist_spill_publish_intent(member, primary_id, stage_dir, primary_dir, progress,
                                      progress_path, events_path)
    _safe_publish(stage_dir, primary_dir)
    publish_logical(primary_id, primary_dir)
    source_glb = primary_dir / "stadium.glb"
    source_spec = primary_dir / "stadium.json"

    published = [primary_id]
    alias_root = attempt_dir / "aliases"
    for team_id in newly_generated[1:]:
        target = stadiums_dir / team_id
        physical_target = physical_root / team_id
        alias_stage = alias_root / team_id
        if target.exists() or (is_spill and physical_target.exists()):
            classify_existing(team_id)
            preserved.append(team_id)
            continue
        alias_stage.mkdir(parents=True, exist_ok=False)
        try:
            os.link(source_glb, alias_stage / "stadium.glb")
            shutil.copyfile(source_spec, alias_stage / "stadium.json")
            if not os.path.samefile(source_glb, alias_stage / "stadium.glb"):
                raise OSError("alias GLB is not a same-volume hardlink")
            if is_spill:
                _persist_spill_publish_intent(member, team_id, alias_stage, physical_target, progress,
                                              progress_path, events_path)
            _safe_publish(alias_stage, physical_target)
        except Exception:
            if alias_stage.exists():
                shutil.rmtree(alias_stage)
            raise
        publish_logical(team_id, physical_target, primary_id)
        published.append(team_id)
    return {"published_ids": published, "preserved_ids": preserved}


def _verified_successful_source(member: dict, stadiums_dir: Path, physical_root: Path, run_root: Path) -> tuple[str, Path, Path]:
    key = hashlib.sha256(member["member"].encode("utf-8")).hexdigest()[:16]
    attempts = int(member.get("attempts", 0))
    expected_report = run_root / "reports" / f"{key}.attempt-{attempts:03d}.json"
    recorded_report = member.get("conversion_report")
    if attempts < 1 or not recorded_report or Path(recorded_report).resolve() != expected_report.resolve():
        raise ValueError("successful primary has no matching attempt report for alias reuse")
    if _is_reparse_point(run_root) or _is_reparse_point(expected_report) or _is_reparse_point(physical_root):
        raise ValueError("alias reuse report resolves through a junction or reparse point")
    if not expected_report.is_file():
        raise ValueError("successful primary conversion report is missing")
    report = json.loads(expected_report.read_text(encoding="utf-8"))
    converter_sha = member.get("converter_sha256")
    if not converter_sha or report.get("provenance", {}).get("converter_sha256") != converter_sha:
        raise ValueError("successful primary report provenance does not match progress")
    if physical_root.resolve() != stadiums_dir.resolve():
        storage = report.get("storage", {})
        if storage.get("mode") != "spill" or Path(storage.get("physical_root", "")).resolve() != physical_root.resolve():
            raise ValueError("successful primary report does not prove this spill root")
    for team_id in member.get("team_ids", []):
        state = member.get("team_statuses", {}).get(team_id, {})
        if state.get("status") != "success":
            continue
        source_dir = physical_root / team_id
        logical_dir = stadiums_dir / team_id
        if _is_reparse_point(source_dir) or source_dir.resolve().parent != physical_root.resolve():
            raise ValueError(f"successful stadium {team_id} physical output resolves through a junction or reparse point")
        if physical_root.resolve() != stadiums_dir.resolve():
            if not logical_dir.exists() or not _is_reparse_point(logical_dir) or not os.path.samefile(logical_dir, source_dir):
                raise ValueError(f"successful stadium {team_id} logical junction does not resolve to its physical output")
        recorded_dir = state.get("output_dir")
        recorded_physical = state.get("physical_output_dir", recorded_dir)
        if not recorded_physical or Path(recorded_physical).resolve() != source_dir.resolve():
            raise ValueError(f"successful stadium {team_id} physical output path does not match the team folder")
        if not recorded_dir or Path(recorded_dir).resolve() != logical_dir.resolve():
            raise ValueError(f"successful stadium {team_id} logical output path does not match the team folder")
        glb_path = source_dir / "stadium.glb"
        spec_path = source_dir / "stadium.json"
        if _is_reparse_point(glb_path) or _is_reparse_point(spec_path):
            raise ValueError(f"successful stadium {team_id} contains a reparse-point output")
        header = glb_header(glb_path)
        if sha256_file(glb_path) != member.get("glb_sha256"):
            raise ValueError(f"successful stadium {team_id} GLB no longer matches its recorded SHA-256")
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        if spec != report.get("spec") or report.get("checks") != member.get("checks") or report.get("glb_header") != header:
            raise ValueError(f"successful stadium {team_id} spec or checks do not match its conversion report")
        return team_id, glb_path, spec_path
    raise ValueError("no successful team output is available as a proven alias source")


def resume_published_aliases(member: dict, *, stadiums_dir: Path, physical_root: Path | None = None,
                             temp_root: Path | None = None, temp_owner_root: Path | None = None,
                             run_root: Path, progress: dict, progress_path: Path, events_path: Path) -> dict:
    """Finish a partial alias group from its previously assessed, hash-checked primary."""
    key = hashlib.sha256(member["member"].encode("utf-8")).hexdigest()[:16]
    physical_root = physical_root or stadiums_dir
    temp_root = temp_root or run_root / "tmp"
    temp_owner_root = temp_owner_root or run_root
    temp_root.mkdir(parents=True, exist_ok=True)
    attempt_dir = Path(tempfile.mkdtemp(prefix=f"{key}-alias-", dir=temp_root))
    member.update({"status": "processing", "active_temp_dir": str(attempt_dir), "active_temp_root": str(temp_root),
                   "alias_resume_attempts": int(member.get("alias_resume_attempts", 0)) + 1})
    for state in member.get("team_statuses", {}).values():
        if state.get("status") not in TERMINAL_TEAM_STATES:
            state.update({"status": "processing"})
    atomic_json(progress_path, progress)
    append_event(events_path, _event("alias_resume_started", member=member["member"], attempt=member["alias_resume_attempts"]))
    published = []
    preserved = []
    try:
        primary_id, source_glb, source_spec = _verified_successful_source(member, stadiums_dir, physical_root, run_root)
        alias_root = attempt_dir / "aliases"
        alias_root.mkdir()
        for team_id in member["team_ids"]:
            state = member["team_statuses"][team_id]
            if state.get("status") in TERMINAL_TEAM_STATES:
                continue
            target = stadiums_dir / team_id
            physical_target = physical_root / team_id
            if target.exists():
                staged_dir = state.get("spill_staged_dir")
                if (physical_root.resolve() != stadiums_dir.resolve() and staged_dir
                        and Path(staged_dir).resolve() == physical_target.resolve()
                        and _is_reparse_point(target) and os.path.samefile(target, physical_target)
                        and sha256_file(physical_target / "stadium.glb") == member.get("glb_sha256")
                        and json.loads((physical_target / "stadium.json").read_text(encoding="utf-8"))
                        == json.loads(source_spec.read_text(encoding="utf-8"))):
                    state.update({"status": "success", "output_dir": str(target),
                                  "physical_output_dir": str(physical_target), "alias_of": primary_id})
                    member.setdefault("published_ids", []).append(team_id)
                    published.append(team_id)
                    continue
                status, reason = _existing_pair_state(target)
                state.update({"status": status, "reason": reason})
                preserved.append(team_id)
                continue
            staged_dir = state.get("spill_staged_dir")
            if physical_target.exists():
                if (staged_dir and Path(staged_dir).resolve() == physical_target.resolve()
                        and sha256_file(physical_target / "stadium.glb") == member.get("glb_sha256")
                        and json.loads((physical_target / "stadium.json").read_text(encoding="utf-8"))
                        == json.loads(source_spec.read_text(encoding="utf-8"))):
                    pass
                else:
                    state.update({"status": "preserved_existing_incomplete_pair",
                                  "reason": "physical output exists without matching spill ledger proof"})
                    preserved.append(team_id)
                    continue
            alias_stage = alias_root / team_id
            if not physical_target.exists():
                alias_stage.mkdir(parents=True, exist_ok=False)
                try:
                    os.link(source_glb, alias_stage / "stadium.glb")
                    shutil.copyfile(source_spec, alias_stage / "stadium.json")
                    if not os.path.samefile(source_glb, alias_stage / "stadium.glb"):
                        raise OSError("alias GLB is not a same-volume hardlink")
                    if physical_root.resolve() != stadiums_dir.resolve():
                        _persist_spill_publish_intent(member, team_id, alias_stage, physical_target,
                                                      progress, progress_path, events_path)
                    _safe_publish(alias_stage, physical_target)
                except Exception:
                    if alias_stage.exists():
                        shutil.rmtree(alias_stage)
                    raise
            if physical_root.resolve() != stadiums_dir.resolve():
                state.update({"spill_staged_dir": str(physical_target), "physical_output_dir": str(physical_target),
                              "spill_staged_glb_sha256": member.get("glb_sha256")})
                atomic_json(progress_path, progress)
                create_junction(target, physical_target, stadiums_dir, physical_root, team_id)
            state.update({"status": "success", "output_dir": str(target), "physical_output_dir": str(physical_target), "alias_of": primary_id})
            member.setdefault("published_ids", []).append(team_id)
            published.append(team_id)
        member.update({"status": _completed_member_status(member), "last_error": None})
        append_event(events_path, _event("alias_resume_finished", member=member["member"], status=member["status"],
                                         published_ids=published, preserved_ids=preserved, source_team_id=primary_id))
    except Exception as exc:
        message = f"{type(exc).__name__}: {exc}"
        member["last_error"] = message
        _mark_failed(member, message)
        append_event(events_path, _event("alias_resume_failed", member=member["member"], reason=message,
                                         published_ids=published, preserved_ids=preserved))
    finally:
        member.pop("active_temp_dir", None)
        member.pop("active_temp_root", None)
        cleanup_owned_temp(str(attempt_dir), temp_root, temp_owner_root, key)
        progress["updated_at"] = utc_now()
        atomic_json(progress_path, progress)
    return member


def _can_resume_spill_staged(member: dict) -> bool:
    return bool(member.get("storage_mode") == "spill" and member.get("conversion_report")
                and any(state.get("spill_staged_dir") or state.get("spill_publish_target")
                        for state in member.get("team_statuses", {}).values()))


def resume_spill_staged(member: dict, *, stadiums_dir: Path, spill_root: Path, run_root: Path,
                        progress: dict, progress_path: Path, events_path: Path) -> dict:
    """Restore a failed logical junction from a fully checked C-volume output pair."""
    key = hashlib.sha256(member["member"].encode("utf-8")).hexdigest()[:16]
    if Path(member.get("storage_root", "")).resolve() != spill_root.resolve():
        raise ValueError("resume with the same --spill-dir used by the recorded attempt")
    temp_root = spill_root / "tmp"
    temp_owner = spill_root
    temp_root.mkdir(parents=True, exist_ok=True)
    attempt_dir = Path(tempfile.mkdtemp(prefix=f"{key}-junction-", dir=temp_root))
    member.update({"status": "processing", "active_temp_dir": str(attempt_dir), "active_temp_root": str(temp_root),
                   "spill_resume_attempts": int(member.get("spill_resume_attempts", 0)) + 1})
    atomic_json(progress_path, progress)
    append_event(events_path, _event("spill_junction_resume_started", member=member["member"]))
    try:
        attempt = int(member.get("attempts", 0))
        report_key = hashlib.sha256(member["member"].encode("utf-8")).hexdigest()[:16]
        report_path = run_root / "reports" / f"{report_key}.attempt-{attempt:03d}.json"
        if attempt < 1 or Path(member.get("conversion_report", "")).resolve() != report_path.resolve() or not report_path.is_file():
            raise ValueError("staged spill output has no matching conversion report")
        report = json.loads(report_path.read_text(encoding="utf-8"))
        if report.get("provenance", {}).get("converter_sha256") != member.get("converter_sha256"):
            raise ValueError("staged spill output report provenance does not match progress")
        storage_report = report.get("storage", {})
        if (storage_report.get("mode") != "spill"
                or Path(storage_report.get("physical_root", "")).resolve() != spill_root.resolve()
                or Path(storage_report.get("logical_root", "")).resolve() != stadiums_dir.resolve()):
            raise ValueError("staged spill output report does not prove this physical/logical root pair")
        staged_id = None
        for team_id in member["team_ids"]:
            state = member["team_statuses"][team_id]
            if state.get("status") == "success":
                continue
            staged_value = state.get("spill_staged_dir")
            if not staged_value:
                continue
            physical_dir = spill_root / team_id
            if Path(staged_value).resolve() != physical_dir.resolve():
                continue
            if _is_reparse_point(physical_dir) or physical_dir.resolve().parent != spill_root.resolve():
                raise ValueError(f"staged spill target for team {team_id} escapes the explicit spill root")
            glb_path = physical_dir / "stadium.glb"
            spec_path = physical_dir / "stadium.json"
            header = glb_header(glb_path)
            if sha256_file(glb_path) != member.get("glb_sha256") or sha256_file(spec_path) != state.get("spill_staged_spec_sha256"):
                raise ValueError(f"staged spill pair for team {team_id} no longer matches its recorded hashes")
            spec = json.loads(spec_path.read_text(encoding="utf-8"))
            if (spec != report.get("spec") or report.get("checks") != member.get("checks")
                    or report.get("glb_header") != header):
                raise ValueError(f"staged spill pair for team {team_id} does not match its assessor report")
            logical_dir = stadiums_dir / team_id
            if logical_dir.exists():
                if _is_reparse_point(logical_dir) and os.path.samefile(logical_dir, physical_dir):
                    pass
                else:
                    status, reason = _existing_pair_state(logical_dir)
                    state.update({"status": status, "reason": reason})
                    continue
            else:
                create_junction(logical_dir, physical_dir, stadiums_dir, spill_root, team_id)
            state.update({"status": "success", "output_dir": str(logical_dir), "physical_output_dir": str(physical_dir)})
            member.setdefault("published_ids", []).append(team_id)
            member.setdefault("physical_output_dirs", {})[team_id] = str(physical_dir)
            staged_id = team_id
            atomic_json(progress_path, progress)
            break
        if staged_id is None:
            raise ValueError("no verified spill output is available to restore its logical junction")
        member["status"] = "pending"
        resume_published_aliases(member, stadiums_dir=stadiums_dir, physical_root=spill_root,
                                 temp_root=temp_root, temp_owner_root=temp_owner, run_root=run_root,
                                 progress=progress, progress_path=progress_path, events_path=events_path)
        append_event(events_path, _event("spill_junction_resume_finished", member=member["member"],
                                         status=member["status"], source_team_id=staged_id))
    except Exception as exc:
        message = f"{type(exc).__name__}: {exc}"
        member["last_error"] = message
        _mark_failed(member, message)
        append_event(events_path, _event("spill_junction_resume_failed", member=member["member"], reason=message))
    finally:
        member.pop("active_temp_dir", None)
        member.pop("active_temp_root", None)
        cleanup_owned_temp(str(attempt_dir), temp_root, temp_owner, key)
        progress["updated_at"] = utc_now()
        atomic_json(progress_path, progress)
    return member


def _estimated_output_bytes(member: dict) -> int:
    return max(MIN_OUTPUT_ESTIMATE, int(member["file_size"] * 1.5))


def _can_resume_aliases(member: dict) -> bool:
    return bool(
        member.get("conversion_report") and member.get("converter_sha256") and member.get("glb_sha256")
        and any(state.get("status") == "success" for state in member.get("team_statuses", {}).values())
    )


def _member_storage(member: dict, *, stadiums_dir: Path, run_root: Path, spill_root: Path | None) -> dict:
    alias_resume = _can_resume_aliases(member) or _can_resume_spill_staged(member)
    estimate = MIN_OUTPUT_ESTIMATE if alias_resume else _estimated_output_bytes(member)
    required = MIN_FREE_RESERVE + estimate
    if alias_resume:
        mode = member.get("storage_mode", "local")
        if mode == "spill":
            if spill_root is None or not spill_root.is_dir() or Path(member.get("storage_root", "")).resolve() != spill_root.resolve():
                return {"error": "resuming this member requires the same explicit --spill-dir as its saved attempt"}
            physical_root = spill_root
            temp_root = spill_root / "tmp"
            temp_owner = spill_root
        else:
            physical_root = stadiums_dir
            temp_root = run_root / "tmp"
            temp_owner = run_root
        free = shutil.disk_usage(physical_root).free
        if free < required:
            return {"pause": True, "required_free_bytes": required, "estimated_output_bytes": estimate,
                    "reserve_bytes": MIN_FREE_RESERVE, "free_bytes": free, "mode": mode,
                    "physical_root": str(physical_root)}
        return {"mode": mode, "physical_root": physical_root, "temp_root": temp_root,
                "temp_owner_root": temp_owner, "estimated_output_bytes": estimate,
                "reserve_bytes": MIN_FREE_RESERVE, "required_free_bytes": required,
                "free_bytes_before": free, "logical_root": str(stadiums_dir)}

    local_free = shutil.disk_usage(stadiums_dir).free
    if local_free >= required:
        return {"mode": "local", "physical_root": stadiums_dir, "temp_root": run_root / "tmp",
                "temp_owner_root": run_root, "estimated_output_bytes": estimate,
                "reserve_bytes": MIN_FREE_RESERVE, "required_free_bytes": required,
                "free_bytes_before": local_free, "logical_root": str(stadiums_dir)}
    spill_free = None
    if spill_root is not None:
        spill_root.mkdir(parents=True, exist_ok=True)
        if _is_reparse_point(spill_root):
            return {"error": "--spill-dir must be a physical directory, not a junction or reparse point"}
        if os.stat(spill_root).st_dev == os.stat(stadiums_dir).st_dev:
            return {"error": "--spill-dir must be on a different filesystem volume from --stadiums-dir"}
        spill_free = shutil.disk_usage(spill_root).free
        if spill_free >= required:
            return {"mode": "spill", "physical_root": spill_root, "temp_root": spill_root / "tmp",
                    "temp_owner_root": spill_root, "estimated_output_bytes": estimate,
                    "reserve_bytes": MIN_FREE_RESERVE, "required_free_bytes": required,
                    "free_bytes_before": spill_free, "local_free_bytes_before": local_free,
                    "spill_free_bytes_before": spill_free, "logical_root": str(stadiums_dir)}
    return {"pause": True, "required_free_bytes": required, "estimated_output_bytes": estimate,
            "reserve_bytes": MIN_FREE_RESERVE, "free_bytes": local_free,
            "spill_free_bytes": spill_free, "local_free_bytes": local_free}


def _storage_record(storage: dict | None) -> dict:
    return {key: str(value) if isinstance(value, Path) else value for key, value in (storage or {}).items()}


def _mark_failed(member: dict, reason: str) -> None:
    for team_id in member.get("team_ids", []):
        state = member.setdefault("team_statuses", {}).setdefault(team_id, {"status": "pending"})
        if state.get("status") not in TERMINAL_TEAM_STATES:
            state.update({"status": "failed", "reason": reason})
    states = [member["team_statuses"][team_id]["status"] for team_id in member.get("team_ids", [])]
    member.update({"status": "partial_failed" if any(s in TERMINAL_TEAM_STATES for s in states) else "failed",
                   "reason": reason})


def convert_member(member: dict, *, archive: Path, converter_python: Path, stadiums_dir: Path,
                   run_root: Path, progress: dict, progress_path: Path, events_path: Path,
                   compress: bool, physical_root: Path | None = None,
                   temp_root: Path | None = None, temp_owner_root: Path | None = None,
                   storage_mode: str = "local", storage_evidence: dict | None = None) -> dict:
    key = hashlib.sha256(member["member"].encode("utf-8")).hexdigest()[:16]
    attempt = int(member.get("attempts", 0)) + 1
    physical_root = physical_root or stadiums_dir
    temp_root = temp_root or run_root / "tmp"
    temp_owner_root = temp_owner_root or run_root
    storage_record = _storage_record(storage_evidence)
    temp_root.mkdir(parents=True, exist_ok=True)
    attempt_dir = Path(tempfile.mkdtemp(prefix=f"{key}-", dir=temp_root))
    output_dir = attempt_dir / "converted"
    report_path = run_root / "reports" / f"{key}.attempt-{attempt:03d}.json"
    member.update({"status": "processing", "attempts": attempt, "active_temp_dir": str(attempt_dir),
                   "active_temp_root": str(temp_root), "storage_mode": storage_mode,
                   "storage_root": str(physical_root), "logical_root": str(stadiums_dir),
                   "storage_evidence": storage_record,
                   "last_attempt_at": utc_now(), "last_error": None})
    for team_id in member["team_ids"]:
        state = member["team_statuses"].setdefault(team_id, {"status": "pending"})
        if state.get("status") not in TERMINAL_TEAM_STATES:
            state.update({"status": "processing"})
    atomic_json(progress_path, progress)
    append_event(events_path, _event("conversion_started", member=member["member"], team_ids=member["team_ids"], attempt=attempt))

    stdout_path = _attempt_log_path(run_root, key, attempt, "stdout")
    stderr_path = _attempt_log_path(run_root, key, attempt, "stderr")
    command = [
        str(converter_python), str(CONVERTER), str(archive),
        "--member", member["member"], "--output-dir", str(output_dir),
        "--center-on", "st081_pitch_0",
        "--exclude-mesh", "st081_pitch_0", "--exclude-mesh", "st081_pitch_1",
        "--report", str(report_path),
        # The UnityPy Python has no NumPy; assess_stadium below writes the geometry settings, after any field rotation.
        "--no-phase3-hints",
    ]
    try:
        converter_sha256 = sha256_file(CONVERTER)
        env = os.environ.copy()
        env.update({"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                encoding="utf-8", errors="replace", env=env, check=False)
        stdout_path.parent.mkdir(parents=True, exist_ok=True)
        stdout_path.write_text(result.stdout, encoding="utf-8")
        stderr_path.write_text(result.stderr, encoding="utf-8")
        member["last_logs"] = {"stdout": str(stdout_path), "stderr": str(stderr_path)}
        if result.returncode != 0:
            excerpt = "\n".join(result.stderr.splitlines()[-12:])[-1600:]
            raise RuntimeError(f"converter exited with status {result.returncode}; stderr excerpt: {excerpt or '(empty)'}")
        glb_path = output_dir / "stadium.glb"
        spec_path = output_dir / "stadium.json"
        glb_check = glb_header(glb_path)
        conversion = json.loads(report_path.read_text(encoding="utf-8"))
        final_spec, checks = _assessor()(glb_path, conversion, allow_best_effort_camera=True)
        if not isinstance(final_spec, dict) or not isinstance(checks, dict):
            raise ValueError("assessor must return (spec dict, checks dict)")
        conversion["spec"] = final_spec
        conversion["checks"] = checks
        conversion["glb_header"] = glb_check
        conversion["provenance"] = {"converter": str(CONVERTER), "converter_sha256": converter_sha256}
        conversion["storage"] = {"mode": storage_mode, "physical_root": str(physical_root),
                                  "logical_root": str(stadiums_dir), "reservation": storage_record}
        spec_path.write_text(json.dumps(final_spec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        atomic_json(report_path, conversion)
        member.update({
            "conversion_report": str(report_path),
            "converter_sha256": converter_sha256,
            "checks": checks,
            "glb_sha256": sha256_file(glb_path),
            "glb_header": glb_check,
        })
        compress_result = compress_glb(glb_path) if compress else {"status": "not_requested"}
        if compress_result.get("status") == "compressed" and compress_result.get("sha256_before") != compress_result.get("sha256_after"):
            raise ValueError("compressed GLB hash changed")
        publish = publish_outputs(output_dir, member, stadiums_dir, attempt_dir,
                                  physical_root=physical_root, progress=progress, progress_path=progress_path,
                                  events_path=events_path)
        member.update({
            "status": _completed_member_status(member) if all(member["team_statuses"][team_id]["status"] in TERMINAL_TEAM_STATES for team_id in member["team_ids"]) else "partial_failed",
            "conversion_report": str(report_path),
            "converter_sha256": converter_sha256,
            "checks": checks,
            "glb_sha256": member.get("glb_sha256"),
            "glb_header": glb_check,
            "compression": compress_result,
            "storage_mode": storage_mode,
            "storage_root": str(physical_root),
            "logical_root": str(stadiums_dir),
            "storage_evidence": storage_record,
            **publish,
        })
        if member["status"] == "partial_failed":
            member["reason"] = "one or more aliases could not be atomically published"
        append_event(events_path, _event("conversion_finished", member=member["member"], status=member["status"],
                                         published_ids=member.get("published_ids", []), preserved_ids=member.get("preserved_ids", []),
                                         report=str(report_path)))
        return member
    except Exception as exc:
        message = f"{type(exc).__name__}: {exc}"
        member["last_error"] = message
        _mark_failed(member, message)
        append_event(events_path, _event("conversion_failed", member=member["member"], reason=message,
                                         stdout=str(stdout_path), stderr=str(stderr_path)))
        return member
    finally:
        member.pop("active_temp_dir", None)
        member.pop("active_temp_root", None)
        cleanup_owned_temp(str(attempt_dir), temp_root, temp_owner_root, key)
        progress["updated_at"] = utc_now()
        atomic_json(progress_path, progress)


def _catalog_counts(progress: dict) -> dict[str, int]:
    counts: dict[str, int] = {}
    for member in progress["members"].values():
        status = member.get("status", "pending")
        counts[status] = counts.get(status, 0) + 1
    return counts


def _run_locked(args: argparse.Namespace) -> dict:
    catalog = build_catalog(args.archive)
    args.run_root.mkdir(parents=True, exist_ok=True)
    progress_path = args.run_root / "progress.json"
    events_path = args.run_root / "events.jsonl"
    temp_root = args.run_root / "tmp"
    progress = load_or_create_progress(catalog, progress_path)
    progress["updated_at"] = utc_now()
    if args.catalog_only:
        atomic_json(progress_path, progress)
        summary = {**catalog["summary"], "mapping_counts": catalog["mapping_counts"],
                   "member_status_counts": _catalog_counts(progress), "run_status": "catalog_only"}
        atomic_json(args.run_root / "last_run.json", {"finished_at": utc_now(), **summary})
        append_event(events_path, _event("catalog_written", summary=summary))
        return summary
    if args.limit is None or args.limit <= 0:
        raise ValueError("actual conversions require a positive --limit")
    args.stadiums_dir.mkdir(parents=True, exist_ok=True)
    if args.spill_dir is not None and args.spill_dir.exists():
        if not args.spill_dir.is_dir():
            raise ValueError("--spill-dir exists but is not a directory")
        if _is_reparse_point(args.spill_dir):
            raise ValueError("--spill-dir must be a physical directory, not a junction or reparse point")
        if os.stat(args.spill_dir).st_dev == os.stat(args.stadiums_dir).st_dev:
            raise ValueError("--spill-dir must be on a different filesystem volume from --stadiums-dir")
    if not args.converter_python.is_file():
        raise FileNotFoundError(f"UnityPy Python executable does not exist: {args.converter_python}")
    if not CONVERTER.is_file():
        raise FileNotFoundError(f"stadium converter script does not exist: {CONVERTER}")
    if os.stat(args.run_root).st_dev != os.stat(args.stadiums_dir).st_dev:
        raise ValueError("--run-dir and --stadiums-dir must be on the same filesystem volume for atomic publication")
    recover_interrupted(progress, args.run_root, events_path, spill_root=args.spill_dir)
    reconcile_spill_publish_intents(progress, args.spill_dir, progress_path, events_path)
    recover_known_converter_interruptions(progress, progress_path, events_path)
    if args.retry_failed:
        selected_teams = set(args.team or [])
        for member in progress["members"].values():
            if member.get("status") in ("failed", "partial_failed") and (not selected_teams or selected_teams.intersection(member.get("team_ids", []))):
                for state in member.get("team_statuses", {}).values():
                    if state.get("status") == "failed":
                        state.update({"status": "pending", "reason": "explicit --retry-failed"})
                member.update({"status": "pending", "reason": "explicit --retry-failed"})

    selected_teams = set(args.team or [])
    candidates = selectable_members(progress, args.seed, args.retry_failed, selected_teams or None)
    started_at = utc_now()
    attempted = []
    converted_members = []
    alias_resumed_members = []
    spill_members = []
    paused_member = None
    stop_reason = None
    for member in candidates:
        if len(attempted) >= args.limit:
            stop_reason = "limit_reached"
            break
        # Preserve any existing user-owned directory before estimating or converting.
        for team_id in member["team_ids"]:
            state = member["team_statuses"][team_id]
            if state.get("status") not in TERMINAL_TEAM_STATES and (args.stadiums_dir / team_id).exists():
                status, reason = _existing_pair_state(args.stadiums_dir / team_id)
                state.update({"status": status, "reason": reason})
        if all(member["team_statuses"][tid].get("status") in TERMINAL_TEAM_STATES for tid in member["team_ids"]):
            member["status"] = _completed_member_status(member)
            atomic_json(progress_path, progress)
            append_event(events_path, _event("member_preserved", member=member["member"], team_ids=member["team_ids"]))
            continue
        storage = _member_storage(member, stadiums_dir=args.stadiums_dir, run_root=args.run_root, spill_root=args.spill_dir)
        if storage.get("error"):
            member["last_error"] = storage["error"]
            _mark_failed(member, storage["error"])
            atomic_json(progress_path, progress)
            append_event(events_path, _event("storage_resume_failed", member=member["member"], reason=storage["error"]))
            continue
        if storage.get("pause"):
            paused_member = member["member"]
            stop_reason = "paused_low_space"
            member["storage_pause"] = storage
            mode = storage.get("mode")
            if mode in ("local", "spill"):
                member["reason"] = (f"low disk space: {mode} volume has {storage.get('free_bytes')} bytes free; "
                                     f"{storage['required_free_bytes']} required")
            else:
                spill_free = storage.get("spill_free_bytes")
                member["reason"] = (f"low disk space: local={storage.get('local_free_bytes')} bytes, "
                                     f"spill={spill_free if spill_free is not None else 'not configured'}, "
                                     f"{storage['required_free_bytes']} required")
            append_event(events_path, _event("conversion_paused_low_space", member=member["member"], **storage))
            break

        physical_root = storage["physical_root"]
        if storage["mode"] == "spill":
            for team_id in member["team_ids"]:
                state = member["team_statuses"][team_id]
                if state.get("status") in TERMINAL_TEAM_STATES:
                    continue
                physical_target = physical_root / team_id
                staged = state.get("spill_staged_dir")
                if physical_target.exists() and (not staged or Path(staged).resolve() != physical_target.resolve()):
                    state.update({"status": "preserved_existing_incomplete_pair",
                                  "reason": "physical spill target exists without matching controller proof",
                                  "physical_target": str(physical_target)})
            if all(member["team_statuses"][tid].get("status") in TERMINAL_TEAM_STATES for tid in member["team_ids"]):
                member["status"] = _completed_member_status(member)
                atomic_json(progress_path, progress)
                continue

        attempted.append(member["member"])
        if storage["mode"] == "spill":
            spill_members.append(member["member"])
        if _can_resume_aliases(member):
            alias_resumed_members.append(member["member"])
            resume_published_aliases(member, stadiums_dir=args.stadiums_dir, physical_root=physical_root,
                                     temp_root=storage["temp_root"], temp_owner_root=storage["temp_owner_root"],
                                     run_root=args.run_root, progress=progress, progress_path=progress_path,
                                     events_path=events_path)
        elif _can_resume_spill_staged(member):
            alias_resumed_members.append(member["member"])
            resume_spill_staged(member, stadiums_dir=args.stadiums_dir, spill_root=physical_root,
                                run_root=args.run_root, progress=progress, progress_path=progress_path,
                                events_path=events_path)
        else:
            converted_members.append(member["member"])
            convert_member(member, archive=args.archive, converter_python=args.converter_python,
                           stadiums_dir=args.stadiums_dir, run_root=args.run_root, progress=progress,
                           progress_path=progress_path, events_path=events_path, compress=args.compress,
                           physical_root=physical_root, temp_root=storage["temp_root"],
                           temp_owner_root=storage["temp_owner_root"], storage_mode=storage["mode"],
                           storage_evidence=storage)
            interruption = _recover_known_converter_interruption(member)
            if interruption is not None:
                paused_member = member["member"]
                stop_reason = "paused_converter_interruption"
                atomic_json(progress_path, progress)
                append_event(events_path, _event(
                    "conversion_paused_known_interruption",
                    member=member["member"], team_ids=interruption["team_ids"],
                    exit_codes=interruption["exit_codes"], reason=member.get("last_error"),
                ))
                break

    remaining = selectable_members(progress, args.seed, False, selected_teams or None)
    if stop_reason == "paused_low_space":
        run_status = "paused_low_space"
    elif stop_reason == "paused_converter_interruption":
        run_status = "paused_converter_interruption"
    elif remaining and (stop_reason == "limit_reached" or len(attempted) >= args.limit):
        run_status = "limit_reached"
    elif any(m.get("status") in ("failed", "partial_failed") for m in progress["members"].values()):
        run_status = "completed_with_failures"
    elif any(m.get("status") in ("preserved_existing_incomplete", "complete_with_existing_incomplete") for m in progress["members"].values()):
        run_status = "completed_with_existing_incomplete"
    elif remaining:
        run_status = "incomplete"
    else:
        run_status = "completed"
    summary = {
        "run_status": run_status,
        "started_at": started_at,
        "finished_at": utc_now(),
        "attempted_count": len(attempted),
        "attempted_members": attempted,
        "converted_count": len(converted_members),
        "converted_members": converted_members,
        "alias_resume_count": len(alias_resumed_members),
        "alias_resumed_members": alias_resumed_members,
        "spill_count": len(spill_members),
        "spill_members": spill_members,
        "paused_member": paused_member,
        "remaining_selected_count": len(remaining),
        "member_status_counts": _catalog_counts(progress),
        "preserved_incomplete_team_count": sum(
            state.get("status") == "preserved_existing_incomplete_pair"
            for member in progress["members"].values()
            for state in member.get("team_statuses", {}).values()
        ),
        "mapping_counts": catalog["mapping_counts"],
        "catalog_summary": catalog["summary"],
        "seed": args.seed,
        "limit": args.limit,
        "retry_failed": args.retry_failed,
        "compress": args.compress,
    }
    progress["last_run"] = summary
    progress["updated_at"] = utc_now()
    atomic_json(progress_path, progress)
    atomic_json(args.run_root / "last_run.json", summary)
    append_event(events_path, _event("run_finished", summary=summary))
    return summary


def plan_unassigned_targets(mapping_text: str, unassigned_members: list[str], existing_ids: set[str]) -> list[tuple[str, str]]:
    """Deterministically assign each unassigned bundle to an unoccupied team ID or _extras/<stem>."""
    by_base: dict[str, list[list[str]]] = {}
    for raw_line in mapping_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        fields = line.split(":")
        key_parts, basename = fields[:-1], fields[-1].strip()
        if not basename or not key_parts or not all(part.strip().isdigit() and int(part.strip()) > 0 for part in key_parts):
            continue
        by_base.setdefault(normalize_name(basename), []).append([p.strip() for p in key_parts])

    taken_ids = set(existing_ids)
    taken_extras: set[str] = set()
    planned: list[tuple[str, str]] = []
    # Prefer Uruguayan folder for Estadio Centenario if two ZIP members share centenario_copalibertadores.bundle.
    ordered = sorted(unassigned_members, key=lambda m: ("URUGUAYAN" not in m.upper(), m.casefold()))
    for member in ordered:
        norm_base = normalize_name(member.rsplit("/", 1)[-1])
        candidate_id = None
        for keys in by_base.get(norm_base, ()):
            tid = keys[-1]
            if tid not in taken_ids:
                candidate_id = tid
                break
        if candidate_id is not None:
            taken_ids.add(candidate_id)
            planned.append((member, candidate_id))
        else:
            stem = Path(member).stem
            if stem in taken_extras:
                league = member.split("/")[-2].lower().replace(" ", "_")
                stem = f"{league}_{stem}"
            taken_extras.add(stem)
            planned.append((member, f"_extras/{stem}"))
    return planned


def _run_unassigned_locked(args: argparse.Namespace) -> dict:
    progress_path = args.run_root / "progress.json"
    if not progress_path.exists():
        raise ValueError("progress.json not found; run catalog/mapped batch first")
    progress = json.loads(progress_path.read_text(encoding="utf-8"))
    unassigned_members = [m["member"] for m in progress["members"].values() if m.get("status") == "unassigned"]
    existing_ids = {d.name for d in args.stadiums_dir.iterdir() if d.is_dir() and d.name.isdigit() and (d / "stadium.glb").exists()}
    with ZipFile(args.archive) as archive:
        mapping_text = archive.read(MAP_MEMBER).decode("utf-8-sig")
    planned = plan_unassigned_targets(mapping_text, unassigned_members, existing_ids)
    u_path = args.run_root / "unassigned_progress.json"
    u_data = json.loads(u_path.read_text(encoding="utf-8")) if u_path.exists() else {"members": {}}
    limit = args.limit if args.limit is not None else len(planned)
    converted, failed, skipped = 0, 0, 0
    for member, target_rel in planned:
        prev = u_data["members"].get(member, {})
        target_dir = args.stadiums_dir / target_rel
        if prev.get("status") == "complete" and (target_dir / "stadium.glb").exists() and (target_dir / "stadium.json").exists():
            skipped += 1
            continue
        if converted + failed >= limit:
            break
        temp_dir = args.run_root / "_tmp_unassigned" / Path(member).stem
        if temp_dir.exists():
            shutil.rmtree(temp_dir, ignore_errors=True)
        temp_dir.mkdir(parents=True, exist_ok=True)
        report_path = args.run_root / "reports" / f"unassigned_{Path(member).stem}.json"
        cmd = [
            str(args.converter_python), str(CONVERTER), str(args.archive),
            "--member", member, "--output-dir", str(temp_dir),
            "--center-on", "st081_pitch_0",
            "--exclude-mesh", "st081_pitch_0", "--exclude-mesh", "st081_pitch_1",
            "--report", str(report_path),
        ]
        try:
            env = os.environ.copy()
            env.update({"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", env=env, check=False)
            if res.returncode != 0:
                raise RuntimeError((res.stderr or res.stdout)[-1000:])
            glb_path = temp_dir / "stadium.glb"
            spec_path = temp_dir / "stadium.json"
            conversion = json.loads(report_path.read_text(encoding="utf-8"))
            final_spec, checks = _assessor()(glb_path, conversion, allow_best_effort_camera=True)
            spec_path.write_text(json.dumps(final_spec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            if args.compress:
                compress_glb(glb_path)
            target_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(glb_path), str(target_dir / "stadium.glb"))
            shutil.move(str(spec_path), str(target_dir / "stadium.json"))
            u_data["members"][member] = {"status": "complete", "target": target_rel, "updated_at": utc_now()}
            converted += 1
        except Exception as exc:
            u_data["members"][member] = {"status": "failed", "target": target_rel, "error": f"{type(exc).__name__}: {exc}", "updated_at": utc_now()}
            failed += 1
        finally:
            if temp_dir.exists():
                shutil.rmtree(temp_dir, ignore_errors=True)
            atomic_json(u_path, u_data)
    return {"run_status": "completed" if failed == 0 else "completed_with_failures", "total_unassigned": len(planned), "skipped": skipped, "converted": converted, "failed": failed}


def run(args: argparse.Namespace) -> dict:
    args.run_root.mkdir(parents=True, exist_ok=True)
    with exclusive_run_lock(args.run_root / ".batch.lock"):
        if getattr(args, "include_unassigned", False):
            return _run_unassigned_locked(args)
        return _run_locked(args)


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=DEFAULT_ARCHIVE, help="The BassyBoy pack ZIP")
    parser.add_argument("--catalog-only", action="store_true", help="Write complete mapping and bundle inventory without converting")
    parser.add_argument("--limit", type=int, help="Maximum new member conversions for this invocation")
    parser.add_argument("--retry-failed", action="store_true", help="Include failed entries along with pending work")
    parser.add_argument("--team", action="append", type=team_id_arg, help="Restrict conversions to this mapped team ID; repeatable")
    parser.add_argument("--seed", type=int, default=0, help="Stable per-member ordering seed (default: 0)")
    parser.add_argument("--converter-python", type=Path, default=UNITYPY_PYTHON, help="UnityPy Python executable used for each converter subprocess")
    parser.add_argument("--stadiums-dir", type=Path, default=STADIUMS, help="Drop-in directory (default: repo stadiums/)")
    parser.add_argument("--run-dir", type=Path, default=RUN_ROOT, help="Ignored progress and report directory")
    parser.add_argument("--spill-dir", type=Path, help="Optional physical output root on another volume; used only when stadiums/ reaches its reserve")
    parser.add_argument("--compress", action="store_true", help="Try compact.exe /C /A /EXE:LZX on each new GLB")
    parser.add_argument("--include-unassigned", action="store_true", help="Convert unassigned ZIP bundles into unoccupied team IDs or _extras/")
    return parser


def _bake_boards() -> str:
    """Scoreboard art for every converted ground with a screen. A failure here must not fail the stadiums."""
    sys.path.insert(0, str(ROOT / "src"))
    try:
        from fm27_to_ue5 import stadium_boards
        return stadium_boards.bake_all()
    except Exception as exc:
        return f"failed: {type(exc).__name__}: {exc}"


def main() -> int:
    parser = make_parser()
    args = parser.parse_args()
    args.archive = args.archive.resolve()
    args.converter_python = args.converter_python.resolve()
    args.run_root = args.run_dir.resolve()
    args.stadiums_dir = args.stadiums_dir.resolve()
    args.spill_dir = args.spill_dir.resolve() if args.spill_dir is not None else None
    if args.catalog_only and args.limit is not None:
        parser.error("--limit applies only to actual conversions")
    try:
        summary = run(args)
    except Exception as exc:
        print(json.dumps({"run_status": "error", "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=True))
        return 2
    if not args.catalog_only and args.stadiums_dir == STADIUMS:
        summary["boards"] = _bake_boards()
    print(json.dumps(summary, ensure_ascii=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
