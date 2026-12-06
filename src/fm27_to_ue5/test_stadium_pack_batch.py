"""Focused tests for stadium pack mapping, resume selection, and safe publication."""

import json
import hashlib
from argparse import Namespace
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

try:
    from . import stadium_pack_batch as batch
    from .stadium_pack_batch import (
        _existing_pair_state,
        CONVERTER,
        atomic_json,
        build_catalog,
        glb_header,
        load_or_create_progress,
        publish_outputs,
        run,
        sha256_file,
        _mark_failed,
        recover_interrupted,
        selectable_members,
    )
except ImportError:
    import stadium_pack_batch as batch
    from stadium_pack_batch import (
        _existing_pair_state,
        CONVERTER,
        atomic_json,
        build_catalog,
        glb_header,
        load_or_create_progress,
        publish_outputs,
        run,
        sha256_file,
        _mark_failed,
        recover_interrupted,
        selectable_members,
    )


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.archive_path = Path(self.temp.name) / "pack.zip"
        with ZipFile(self.archive_path, "w") as archive:
            archive.writestr("BepInEx/plugins/StadiumInjection/team_mappings.txt", "\n".join((
                "# Format: TeamID:bundlename.bundle",
                "123: STRASSE.BUNDLE ",
                "123:strasse.bundle",
                "124:Straße.bundle",
                "125:shared.bundle",
                "126:missing.bundle",
                "127:conflict_a.bundle",
                "127:conflict_b.bundle",
                "128:129:multi.bundle",
                "WC26:",
                "130:",
                "2147483648:overflow.bundle",
            )))
            for member in (
                "BepInEx/plugins/CustomStadium/Test/Straße.bundle",
                "BepInEx/plugins/CustomStadium/A/shared.bundle",
                "BepInEx/plugins/CustomStadium/B/SHARED.BUNDLE",
                "BepInEx/plugins/CustomStadium/Test/conflict_a.bundle",
                "BepInEx/plugins/CustomStadium/Test/conflict_b.bundle",
                "BepInEx/plugins/CustomStadium/Test/multi.bundle",
                "BepInEx/plugins/CustomStadium/Test/unassigned.bundle",
            ):
                archive.writestr(member, b"bundle stub")

    def tearDown(self):
        self.temp.cleanup()

    def test_mapping_requires_one_numeric_id_and_exact_casefolded_basename(self):
        catalog = build_catalog(self.archive_path)
        statuses = {row["line"]: row["status"] for row in catalog["mapping_outcomes"]}
        self.assertEqual(catalog["summary"], {
            "bundle_count": 7,
            "assigned_bundle_count": 1,
            "unassigned_bundle_count": 6,
            "safe_team_id_count": 2,
            "alias_team_id_count": 1,
        })
        self.assertEqual(statuses[2], "matched")
        self.assertEqual(statuses[3], "matched")
        self.assertEqual(statuses[4], "matched")
        self.assertEqual(statuses[5], "ambiguous")
        self.assertEqual(statuses[6], "missing")
        self.assertEqual(statuses[7], "conflict")
        self.assertEqual(statuses[8], "conflict")
        self.assertEqual(statuses[9], "ignored_multi_key")
        self.assertEqual(statuses[10], "ignored_non_numeric_key")
        self.assertEqual(statuses[11], "default_mapping")
        self.assertEqual(statuses[12], "invalid_team_id")
        unassigned = next(item for item in catalog["members"] if item["member"].endswith("unassigned.bundle"))
        self.assertEqual(unassigned["status"], "unassigned")
        assigned = next(item for item in catalog["members"] if item["member"].endswith("Straße.bundle"))
        self.assertEqual(assigned["team_ids"], ["123", "124"])

    def test_progress_merge_keeps_success_and_rejects_changed_inventory(self):
        catalog = build_catalog(self.archive_path)
        progress_path = Path(self.temp.name) / "progress.json"
        progress = load_or_create_progress(catalog, progress_path)
        member = next(item for item in progress["members"].values() if item["team_ids"])
        member["status"] = "complete"
        for state in member["team_statuses"].values():
            state["status"] = "success"
        progress_path.write_text(json.dumps(progress), encoding="utf-8")
        resumed = load_or_create_progress(build_catalog(self.archive_path), progress_path)
        resumed_member = resumed["members"][member["member"]]
        self.assertEqual(resumed_member["status"], "complete")
        self.assertTrue(all(s["status"] == "success" for s in resumed_member["team_statuses"].values()))

        with ZipFile(self.archive_path, "a") as archive:
            archive.writestr("BepInEx/plugins/CustomStadium/Test/new.bundle", b"new")
        with self.assertRaisesRegex(ValueError, "inventory or team map differs"):
            load_or_create_progress(build_catalog(self.archive_path), progress_path)


class ResumeAndPublishTests(unittest.TestCase):
    def test_selection_skips_success_and_requires_retry_for_failure(self):
        def member(name, team_id, status, team_status):
            return {
                "member": name,
                "file_size": 10,
                "team_ids": [team_id],
                "status": status,
                "team_statuses": {team_id: {"status": team_status}},
            }

        progress = {"members": {
            "done": member("done.bundle", "10", "complete", "success"),
            "failed": member("failed.bundle", "20", "failed", "failed"),
            "pending": member("pending.bundle", "30", "pending", "pending"),
        }}
        self.assertEqual([m["member"] for m in selectable_members(progress, 4, False)], ["pending.bundle"])
        self.assertEqual({m["member"] for m in selectable_members(progress, 4, True)}, {"failed.bundle", "pending.bundle"})
        filtered = selectable_members(progress, 4, True, {"30"})
        self.assertEqual([m["member"] for m in filtered], ["pending.bundle"])

    def test_live_windows_process_interruption_pauses_and_leaves_work_pending(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive_path = root / "pack.zip"
            with ZipFile(archive_path, "w") as archive:
                archive.writestr("BepInEx/plugins/StadiumInjection/team_mappings.txt", "101:first.bundle\n202:second.bundle")
                archive.writestr("BepInEx/plugins/CustomStadium/Test/first.bundle", b"first")
                archive.writestr("BepInEx/plugins/CustomStadium/Test/second.bundle", b"other")

            run_root = root / "run"
            stadiums = root / "stadiums"
            progress = load_or_create_progress(build_catalog(archive_path), run_root / "progress.json")
            ordered = selectable_members(progress, 0, False)
            interrupted_name = ordered[0]["member"]
            unattempted_name = ordered[1]["member"]
            team_id = ordered[0]["team_ids"][0]
            args = Namespace(
                archive=archive_path,
                run_root=run_root,
                stadiums_dir=stadiums,
                catalog_only=False,
                limit=2,
                converter_python=Path(__file__).resolve(),
                retry_failed=False,
                team=None,
                seed=0,
                compress=False,
                spill_dir=None,
            )
            storage = {
                "mode": "local",
                "physical_root": stadiums,
                "temp_root": run_root / "tmp",
                "temp_owner_root": run_root,
            }
            process_results = []

            def interrupted_process(*_command, **_kwargs):
                process_results.append(True)
                return type("Result", (), {
                    "returncode": -1073741205,
                    "stdout": "",
                    "stderr": "",
                })()

            with patch.object(batch, "_member_storage", return_value=storage):
                with patch.object(batch.subprocess, "run", side_effect=interrupted_process):
                    summary = run(args)

            self.assertEqual(process_results, [True])
            self.assertEqual(summary["run_status"], "paused_converter_interruption")
            self.assertEqual(summary["paused_member"], interrupted_name)
            self.assertEqual(summary["attempted_members"], [interrupted_name])
            saved = json.loads((run_root / "progress.json").read_text(encoding="utf-8"))
            interrupted = saved["members"][interrupted_name]
            self.assertEqual(interrupted["status"], "pending")
            self.assertEqual(interrupted["team_statuses"][team_id]["status"], "pending")
            self.assertEqual(interrupted["last_error"],
                             "RuntimeError: converter exited with status -1073741205; stderr excerpt: (empty)")
            self.assertTrue(Path(interrupted["last_logs"]["stdout"]).is_file())
            self.assertTrue(Path(interrupted["last_logs"]["stderr"]).is_file())
            self.assertEqual(saved["members"][unattempted_name]["status"], "pending")
            self.assertEqual(saved["members"][unattempted_name].get("attempts", 0), 0)

    def test_ledger_replay_releases_only_exact_known_interruption_markers_before_selection(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive_path = root / "pack.zip"
            mapping = "\n".join((
                "101:ntstatus.bundle",
                "202:debugger.bundle",
                "303:real-failure.bundle",
                "404:stderr-failure.bundle",
            ))
            with ZipFile(archive_path, "w") as archive:
                archive.writestr("BepInEx/plugins/StadiumInjection/team_mappings.txt", mapping)
                for name in ("ntstatus", "debugger", "real-failure", "stderr-failure"):
                    archive.writestr(f"BepInEx/plugins/CustomStadium/Test/{name}.bundle", name.encode())

            run_root = root / "run"
            progress_path = run_root / "progress.json"
            progress = load_or_create_progress(build_catalog(archive_path), progress_path)
            markers = {
                "ntstatus.bundle": "RuntimeError: converter exited with status 3221226091; stderr excerpt: (empty)",
                "debugger.bundle": "RuntimeError: converter exited with status 1073807364; stderr excerpt: (empty)",
                "real-failure.bundle": "ValueError: unsupported material setting",
                "stderr-failure.bundle": "RuntimeError: converter exited with status 3221226091; stderr excerpt: bundle parse failed",
            }
            for member in progress["members"].values():
                marker = markers[Path(member["member"]).name]
                _mark_failed(member, marker)
                member["last_error"] = marker
                member["last_logs"] = {"stdout": "kept-stdout.log", "stderr": "kept-stderr.log"}
            atomic_json(progress_path, progress)

            stadiums = root / "stadiums"
            args = Namespace(
                archive=archive_path,
                run_root=run_root,
                stadiums_dir=stadiums,
                catalog_only=False,
                limit=1,
                converter_python=Path(__file__).resolve(),
                retry_failed=False,
                team=None,
                seed=0,
                compress=False,
                spill_dir=None,
            )
            checked_selection = []

            def pause_after_replay(member, **_kwargs):
                on_disk = json.loads(progress_path.read_text(encoding="utf-8"))["members"]
                for name in ("ntstatus.bundle", "debugger.bundle"):
                    replayed = next(item for item in on_disk.values() if Path(item["member"]).name == name)
                    self.assertEqual(replayed["status"], "pending")
                    self.assertEqual(replayed["team_statuses"][replayed["team_ids"][0]]["status"], "pending")
                    self.assertEqual(replayed["last_error"], markers[name])
                    self.assertEqual(replayed["last_logs"], {"stdout": "kept-stdout.log", "stderr": "kept-stderr.log"})
                for name in ("real-failure.bundle", "stderr-failure.bundle"):
                    held = next(item for item in on_disk.values() if Path(item["member"]).name == name)
                    self.assertEqual(held["status"], "failed")
                    self.assertEqual(held["team_statuses"][held["team_ids"][0]]["status"], "failed")
                checked_selection.append(member["member"])
                return {
                    "pause": True,
                    "required_free_bytes": 100,
                    "estimated_output_bytes": 10,
                    "reserve_bytes": 90,
                    "free_bytes": 0,
                    "spill_free_bytes": None,
                    "local_free_bytes": 0,
                }

            with patch.object(batch, "_member_storage", side_effect=pause_after_replay):
                with patch.object(batch.subprocess, "run", side_effect=AssertionError("converter must not run")):
                    summary = run(args)

            self.assertEqual(summary["run_status"], "paused_low_space")
            self.assertEqual(len(checked_selection), 1)
            events = (run_root / "events.jsonl").read_text(encoding="utf-8")
            self.assertEqual(events.count('"kind": "known_converter_interruption_recovered"'), 2)

    def test_spill_is_selected_only_when_local_reserve_is_short(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            stadiums = root / "stadiums"
            stadiums.mkdir()
            spill = root / "spill"
            member = {"member": "small.bundle", "file_size": 1024, "team_ids": ["10"], "team_statuses": {"10": {"status": "pending"}}}

            def usage(path):
                free = 1024**3 if Path(path) == stadiums else 20 * 1024**3
                return type("Usage", (), {"free": free})()

            def stat(path, *args, **kwargs):
                return type("Stat", (), {"st_dev": 1 if Path(path) == stadiums else 2})()

            with patch.object(batch.shutil, "disk_usage", side_effect=usage):
                with patch.object(batch.os, "stat", side_effect=stat):
                    storage = batch._member_storage(member, stadiums_dir=stadiums, run_root=root / "run", spill_root=spill)
            self.assertEqual(storage["mode"], "spill")
            self.assertEqual(storage["physical_root"], spill)
            self.assertEqual(storage["temp_root"], spill / "tmp")
            self.assertEqual(storage["local_free_bytes_before"], 1024**3)
            self.assertTrue(spill.is_dir())

    def test_junction_launcher_uses_fixed_script_and_environment_paths(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            logical_root = root / "stadiums"
            physical_root = root / "spill"
            physical_dir = physical_root / "837"
            logical_dir = logical_root / "837"
            logical_root.mkdir()
            physical_dir.mkdir(parents=True)
            call = {}

            def fake_run(command, **kwargs):
                call.update({"command": command, "env": kwargs["env"]})
                logical_dir.mkdir()
                return type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()

            with patch.object(batch.shutil, "which", return_value="powershell.exe"):
                with patch.object(batch.subprocess, "run", side_effect=fake_run):
                    with patch.object(batch, "_is_reparse_point", side_effect=lambda path: Path(path) == logical_dir and logical_dir.exists()):
                        with patch.object(batch.os.path, "samefile", return_value=True):
                            batch.create_junction(logical_dir, physical_dir, logical_root, physical_root, "837")
            self.assertEqual(call["command"][-1], batch.JUNCTION_SCRIPT)
            self.assertIn("New-Item -ItemType Junction", call["command"][-1])
            self.assertEqual(call["env"]["FM27_TEAM_ID"], "837")
            self.assertEqual(Path(call["env"]["FM27_LINK"]), logical_dir)
            self.assertEqual(Path(call["env"]["FM27_TARGET"]), physical_dir)

    def test_failed_spill_junction_leaves_hash_checked_pair_for_resume(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            run_root = root / "run"
            progress_path = run_root / "progress.json"
            events_path = run_root / "events.jsonl"
            stadiums = root / "stadiums"
            spill = root / "spill"
            stadiums.mkdir()
            spill.mkdir()
            attempt_dir = spill / "tmp" / "0123456789abcdef-attempt"
            stage_dir = attempt_dir / "converted"
            stage_dir.mkdir(parents=True)
            glb = struct.pack("<4sII", b"glTF", 2, 12)
            (stage_dir / "stadium.glb").write_bytes(glb)
            spec = {"file": "stadium.glb", "offset_cm": [0.0, 0.0, 0.0]}
            (stage_dir / "stadium.json").write_text(json.dumps(spec), encoding="utf-8")
            member = {
                "member": "BepInEx/plugins/CustomStadium/Test/test.bundle",
                "team_ids": ["837"],
                "team_statuses": {"837": {"status": "pending"}},
                "attempts": 1,
                "storage_mode": "spill",
                "storage_root": str(spill),
                "logical_root": str(stadiums),
                "glb_sha256": hashlib.sha256(glb).hexdigest(),
                "converter_sha256": "converter-hash",
                "checks": {"pitch": {"status": "pass"}},
            }
            key = hashlib.sha256(member["member"].encode("utf-8")).hexdigest()[:16]
            report_path = run_root / "reports" / f"{key}.attempt-001.json"
            member["conversion_report"] = str(report_path)
            header = {"bytes": 12, "version": 2, "declared_bytes": 12}
            report_path.parent.mkdir(parents=True)
            report_path.write_text(json.dumps({
                "spec": spec,
                "checks": member["checks"],
                "glb_header": header,
                "provenance": {"converter_sha256": member["converter_sha256"]},
                "storage": {"mode": "spill", "physical_root": str(spill), "logical_root": str(stadiums)},
            }), encoding="utf-8")
            progress = {"members": {member["member"]: member}}
            with patch.object(batch, "create_junction", side_effect=OSError("simulated junction failure")):
                with self.assertRaisesRegex(OSError, "simulated junction failure"):
                    publish_outputs(stage_dir, member, stadiums, attempt_dir, physical_root=spill,
                                    progress=progress, progress_path=progress_path)
            _mark_failed(member, "OSError: simulated junction failure")
            atomic_json(progress_path, progress)
            physical_output = spill / "837"
            self.assertTrue((physical_output / "stadium.glb").is_file())
            saved = json.loads(progress_path.read_text(encoding="utf-8"))["members"][member["member"]]
            self.assertEqual(saved["team_statuses"]["837"]["spill_staged_dir"], str(physical_output))

            args = {}
            def fake_junction(logical_dir, physical_dir, logical_root, physical_root, team_id):
                args["logical"] = logical_dir
                logical_dir.mkdir()

            def finish_aliases(member, **kwargs):
                member["status"] = "complete"
                return member

            with patch.object(batch, "create_junction", side_effect=fake_junction):
                with patch.object(batch, "resume_published_aliases", side_effect=finish_aliases):
                    resumed = batch.resume_spill_staged(member, stadiums_dir=stadiums, spill_root=spill, run_root=run_root,
                                                        progress=progress, progress_path=progress_path, events_path=events_path)
            self.assertEqual(resumed["status"], "complete")
            self.assertTrue(args["logical"].is_dir())
            self.assertTrue((physical_output / "stadium.glb").is_file())

    def test_spill_rename_survives_ledger_write_failure_and_reconciles_after_restart(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            run_root = root / "run"
            progress_path = run_root / "progress.json"
            events_path = run_root / "events.jsonl"
            stadiums = root / "stadiums"
            spill = root / "spill"
            temp_root = spill / "tmp"
            stadiums.mkdir()
            temp_root.mkdir(parents=True)
            member_name = "BepInEx/plugins/CustomStadium/Test/test.bundle"
            key = hashlib.sha256(member_name.encode("utf-8")).hexdigest()[:16]
            attempt_dir = temp_root / f"{key}-attempt"
            stage_dir = attempt_dir / "converted"
            stage_dir.mkdir(parents=True)
            glb = struct.pack("<4sII", b"glTF", 2, 12)
            (stage_dir / "stadium.glb").write_bytes(glb)
            spec = {"file": "stadium.glb", "offset_cm": [0.0, 0.0, 0.0]}
            (stage_dir / "stadium.json").write_text(json.dumps(spec), encoding="utf-8")
            checks = {"pitch": {"status": "pass"}}
            member = {
                "member": member_name,
                "team_ids": ["837"],
                "team_statuses": {"837": {"status": "pending"}},
                "status": "processing",
                "attempts": 1,
                "active_temp_dir": str(attempt_dir),
                "active_temp_root": str(temp_root),
                "storage_mode": "spill",
                "storage_root": str(spill),
                "logical_root": str(stadiums),
                "glb_sha256": hashlib.sha256(glb).hexdigest(),
                "converter_sha256": "converter-hash",
                "checks": checks,
            }
            report_path = run_root / "reports" / f"{key}.attempt-001.json"
            member["conversion_report"] = str(report_path)
            header = {"bytes": 12, "version": 2, "declared_bytes": 12}
            report_path.parent.mkdir(parents=True)
            report_path.write_text(json.dumps({
                "spec": spec,
                "checks": checks,
                "glb_header": header,
                "provenance": {"converter_sha256": member["converter_sha256"]},
                "storage": {"mode": "spill", "physical_root": str(spill), "logical_root": str(stadiums)},
            }), encoding="utf-8")
            progress = {"updated_at": "test", "members": {member_name: member}}
            real_atomic_json = atomic_json
            writes = 0

            def fail_post_rename_save(path, value):
                nonlocal writes
                writes += 1
                if writes == 2:
                    raise OSError("simulated ledger failure after physical rename")
                real_atomic_json(path, value)

            with patch.object(batch, "atomic_json", side_effect=fail_post_rename_save):
                with self.assertRaisesRegex(OSError, "after physical rename"):
                    publish_outputs(stage_dir, member, stadiums, attempt_dir, physical_root=spill,
                                    progress=progress, progress_path=progress_path, events_path=events_path)

            physical_output = spill / "837"
            self.assertTrue((physical_output / "stadium.glb").is_file())
            saved = json.loads(progress_path.read_text(encoding="utf-8"))
            saved_member = saved["members"][member_name]
            self.assertEqual(saved_member["team_statuses"]["837"]["status"], "spill_publish_intent")
            self.assertEqual(saved_member["team_statuses"]["837"]["spill_publish_target"], str(physical_output))

            recovered = saved
            recover_interrupted(recovered, run_root, events_path, spill_root=spill)
            batch.reconcile_spill_publish_intents(recovered, spill, progress_path, events_path)
            staged = recovered["members"][member_name]
            self.assertEqual(staged["team_statuses"]["837"]["status"], "spill_staged")
            self.assertFalse(attempt_dir.exists())

            def fake_junction(logical_dir, physical_dir, logical_root, physical_root, team_id):
                logical_dir.mkdir()

            def finish_aliases(resuming_member, **kwargs):
                resuming_member["status"] = "complete"
                return resuming_member

            with patch.object(batch, "create_junction", side_effect=fake_junction):
                with patch.object(batch, "resume_published_aliases", side_effect=finish_aliases):
                    resumed = batch.resume_spill_staged(staged, stadiums_dir=stadiums, spill_root=spill,
                                                        run_root=run_root, progress=recovered,
                                                        progress_path=progress_path, events_path=events_path)
            self.assertEqual(resumed["status"], "complete")
            self.assertTrue((stadiums / "837").is_dir())
            self.assertTrue((physical_output / "stadium.glb").is_file())

            other_name = "BepInEx/plugins/CustomStadium/Test/other.bundle"
            other_key = hashlib.sha256(other_name.encode("utf-8")).hexdigest()[:16]
            other_attempt = temp_root / f"{other_key}-attempt"
            other_stage = other_attempt / "converted"
            other_stage.mkdir(parents=True)
            (other_stage / "stadium.glb").write_bytes(glb)
            (other_stage / "stadium.json").write_text(json.dumps(spec), encoding="utf-8")
            other_report = run_root / "reports" / f"{other_key}.attempt-001.json"
            other_report.write_text(json.dumps({
                "spec": spec,
                "checks": checks,
                "glb_header": header,
                "provenance": {"converter_sha256": "converter-hash"},
                "storage": {"mode": "spill", "physical_root": str(spill), "logical_root": str(stadiums)},
            }), encoding="utf-8")
            other_member = {
                "member": other_name,
                "team_ids": ["838"],
                "team_statuses": {"838": {"status": "pending"}},
                "status": "processing",
                "attempts": 1,
                "active_temp_dir": str(other_attempt),
                "active_temp_root": str(temp_root),
                "storage_mode": "spill",
                "storage_root": str(spill),
                "logical_root": str(stadiums),
                "conversion_report": str(other_report),
                "glb_sha256": hashlib.sha256(glb).hexdigest(),
                "converter_sha256": "converter-hash",
                "checks": checks,
            }
            recovered["members"][other_name] = other_member
            real_atomic_json(progress_path, recovered)
            with patch.object(batch, "_safe_publish", side_effect=OSError("simulated stop before rename")):
                with self.assertRaisesRegex(OSError, "before rename"):
                    publish_outputs(other_stage, other_member, stadiums, other_attempt, physical_root=spill,
                                    progress=recovered, progress_path=progress_path, events_path=events_path)
            before_rename = json.loads(progress_path.read_text(encoding="utf-8"))
            recover_interrupted(before_rename, run_root, events_path, spill_root=spill)
            batch.reconcile_spill_publish_intents(before_rename, spill, progress_path, events_path)
            pending = before_rename["members"][other_name]
            self.assertFalse((spill / "838").exists())
            self.assertFalse(other_attempt.exists())
            self.assertEqual(pending["status"], "pending")
            self.assertEqual(pending["team_statuses"]["838"]["status"], "pending")
            self.assertNotIn("spill_publish_target", pending["team_statuses"]["838"])

    def test_interrupted_attempt_is_cleaned_only_inside_the_owned_temp_root(self):
        with tempfile.TemporaryDirectory() as temp:
            run_root = Path(temp) / "run"
            temp_root = run_root / "tmp"
            attempt_key = hashlib.sha256(b"member.bundle").hexdigest()[:16]
            attempt = temp_root / f"{attempt_key}-test"
            attempt.mkdir(parents=True)
            (attempt / "owned.tmp").write_text("owned", encoding="utf-8")
            outside = Path(temp) / "outside"
            outside.mkdir()
            (outside / "keep.txt").write_text("keep", encoding="utf-8")
            progress = {"members": {"member.bundle": {
                "member": "member.bundle",
                "status": "processing",
                "active_temp_dir": str(attempt),
                "team_ids": ["10"],
                "team_statuses": {"10": {"status": "processing"}},
            }}}
            events = run_root / "events.jsonl"
            recover_interrupted(progress, run_root, events)
            self.assertFalse(attempt.exists())
            self.assertEqual((outside / "keep.txt").read_text(encoding="utf-8"), "keep")
            self.assertEqual(progress["members"]["member.bundle"]["status"], "pending")
            self.assertEqual(progress["members"]["member.bundle"]["team_statuses"]["10"]["status"], "pending")

    def test_failed_alias_resume_reuses_verified_primary_and_preserves_incomplete_target(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive_path = root / "pack.zip"
            with ZipFile(archive_path, "w") as archive:
                archive.writestr("BepInEx/plugins/StadiumInjection/team_mappings.txt", "\n".join((
                    "837:test.bundle", "741568:test.bundle", "999999:test.bundle",
                )))
                archive.writestr("BepInEx/plugins/CustomStadium/Test/test.bundle", b"stub")

            run_root = root / "run"
            stadiums = root / "stadiums"
            stadiums.mkdir()
            progress_path = run_root / "progress.json"
            catalog = build_catalog(archive_path)
            progress = load_or_create_progress(catalog, progress_path)
            member = next(item for item in progress["members"].values() if item["team_ids"])
            member["attempts"] = 1
            member["status"] = "processing"
            member["team_statuses"] = {team_id: {"status": "processing"} for team_id in member["team_ids"]}

            stage_dir = root / "initial-stage"
            stage_dir.mkdir()
            glb = struct.pack("<4sII", b"glTF", 2, 12)
            (stage_dir / "stadium.glb").write_bytes(glb)
            spec = {"file": "stadium.glb", "offset_cm": [0.0, 0.0, 0.0]}
            (stage_dir / "stadium.json").write_text(json.dumps(spec), encoding="utf-8")
            outsider = stadiums / "999999"
            outsider.mkdir()
            sentinel = outsider / "user.txt"
            sentinel.write_text("preserve", encoding="utf-8")

            attempt_dir = root / "attempt"
            attempt_dir.mkdir()
            with patch.object(batch.os, "link", side_effect=OSError("simulated alias failure")):
                with self.assertRaisesRegex(OSError, "simulated alias failure"):
                    publish_outputs(stage_dir, member, stadiums, attempt_dir)
            _mark_failed(member, "OSError: simulated alias failure")

            report_key = hashlib.sha256(member["member"].encode("utf-8")).hexdigest()[:16]
            report_path = run_root / "reports" / f"{report_key}.attempt-001.json"
            converter_hash = sha256_file(CONVERTER)
            checks = {"pitch": {"status": "pass"}}
            member.update({
                "conversion_report": str(report_path),
                "converter_sha256": converter_hash,
                "checks": checks,
                "glb_sha256": sha256_file(stadiums / "837" / "stadium.glb"),
                "glb_header": glb_header(stadiums / "837" / "stadium.glb"),
            })
            report_path.parent.mkdir(parents=True)
            report_path.write_text(json.dumps({
                "spec": spec,
                "checks": checks,
                "glb_header": member["glb_header"],
                "provenance": {"converter_sha256": converter_hash},
            }), encoding="utf-8")
            atomic_json(progress_path, progress)

            args = Namespace(
                archive=archive_path,
                run_root=run_root,
                stadiums_dir=stadiums,
                catalog_only=False,
                limit=1,
                converter_python=Path(__file__).resolve(),
                retry_failed=True,
                team=["741568"],
                seed=0,
                compress=False,
                spill_dir=None,
            )
            with patch.object(batch.subprocess, "run", side_effect=AssertionError("converter reran")):
                with patch.object(batch.shutil, "disk_usage", return_value=type("Usage", (), {"free": 20 * 1024**3})()):
                    summary = run(args)

            self.assertEqual(summary["run_status"], "completed_with_existing_incomplete")
            self.assertEqual(summary["converted_count"], 0)
            self.assertEqual(summary["alias_resume_count"], 1)
            self.assertTrue((stadiums / "837" / "stadium.glb").samefile(stadiums / "741568" / "stadium.glb"))
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "preserve")
            self.assertFalse((outsider / "stadium.glb").exists())
            resumed = json.loads(progress_path.read_text(encoding="utf-8"))["members"][member["member"]]
            self.assertEqual(resumed["attempts"], 1)
            self.assertEqual(resumed["status"], "complete_with_existing_incomplete")

    def test_existing_pair_is_classified_without_being_overwritten_and_alias_is_hardlinked(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            stadiums = root / "stadiums"
            stadiums.mkdir()
            attempt = root / "attempt"
            stage = attempt / "converted"
            stage.mkdir(parents=True)
            glb = struct.pack("<4sII", b"glTF", 2, 12)
            (stage / "stadium.glb").write_bytes(glb)
            (stage / "stadium.json").write_text('{"file":"stadium.glb"}\n', encoding="utf-8")
            existing = stadiums / "102"
            existing.mkdir()
            sentinel = existing / "user-data.txt"
            sentinel.write_text("keep", encoding="utf-8")
            member = {
                "team_ids": ["100", "101", "102"],
                "team_statuses": {str(i): {"status": "pending"} for i in (100, 101, 102)},
            }
            result = publish_outputs(stage, member, stadiums, attempt)
            self.assertEqual(result["published_ids"], ["100", "101"])
            self.assertTrue((stadiums / "100" / "stadium.glb").samefile(stadiums / "101" / "stadium.glb"))
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep")
            self.assertEqual(member["team_statuses"]["102"]["status"], "preserved_existing_incomplete_pair")
            self.assertEqual(_existing_pair_state(stadiums / "100")[0], "preserved_existing_complete_pair")

    def test_old_preserved_ledger_is_reclassified_and_incomplete_pair_is_not_reported_complete(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive_path = root / "pack.zip"
            with ZipFile(archive_path, "w") as archive:
                archive.writestr("BepInEx/plugins/StadiumInjection/team_mappings.txt", "837:test.bundle")
                archive.writestr("BepInEx/plugins/CustomStadium/Test/test.bundle", b"stub")
            run_root = root / "run"
            stadiums = root / "stadiums"
            (stadiums / "837").mkdir(parents=True)
            sentinel = stadiums / "837" / "user.txt"
            sentinel.write_text("preserve", encoding="utf-8")
            progress_path = run_root / "progress.json"
            progress = load_or_create_progress(build_catalog(archive_path), progress_path)
            member = next(item for item in progress["members"].values() if item["team_ids"])
            member["status"] = "preserved_existing"
            # Previous controller builds could leave a terminal team state even
            # when the member-level legacy status only said preserved_existing.
            member["team_statuses"]["837"] = {"status": "preserved_existing_incomplete_pair"}
            atomic_json(progress_path, progress)

            args = Namespace(
                archive=archive_path,
                run_root=run_root,
                stadiums_dir=stadiums,
                catalog_only=False,
                limit=1,
                converter_python=Path(__file__).resolve(),
                retry_failed=False,
                team=None,
                seed=0,
                compress=False,
                spill_dir=None,
            )
            with patch.object(batch.subprocess, "run", side_effect=AssertionError("converter reran")):
                summary = run(args)
            self.assertEqual(summary["run_status"], "completed_with_existing_incomplete")
            self.assertEqual(summary["preserved_incomplete_team_count"], 1)
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "preserve")
            resumed = json.loads(progress_path.read_text(encoding="utf-8"))["members"][member["member"]]
            self.assertEqual(resumed["status"], "preserved_existing_incomplete")

    def test_repeated_targeted_run_preserves_typed_and_published_statuses(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive_path = root / "pack.zip"
            with ZipFile(archive_path, "w") as archive:
                archive.writestr(
                    "BepInEx/plugins/StadiumInjection/team_mappings.txt",
                    "\n".join((
                        "900:target.bundle", "901:complete.bundle", "902:incomplete.bundle",
                        "903:alias.bundle", "904:alias.bundle", "905:legacy.bundle",
                    )),
                )
                for name in ("target.bundle", "complete.bundle", "incomplete.bundle", "alias.bundle", "legacy.bundle"):
                    archive.writestr(f"BepInEx/plugins/CustomStadium/Test/{name}", b"stub")

            run_root = root / "run"
            stadiums = root / "stadiums"
            existing_glb = struct.pack("<4sII", b"glTF", 2, 12)
            for team_id in (900, 901, 903, 904):
                directory = stadiums / str(team_id)
                directory.mkdir(parents=True)
                (directory / "stadium.glb").write_bytes(existing_glb)
                (directory / "stadium.json").write_text('{"file":"stadium.glb"}\n', encoding="utf-8")
            for team_id in (902, 905):
                directory = stadiums / str(team_id)
                directory.mkdir(parents=True)
                (directory / "user-data.txt").write_text("preserve", encoding="utf-8")

            progress_path = run_root / "progress.json"
            progress = load_or_create_progress(build_catalog(archive_path), progress_path)
            members = {Path(member["member"]).name: member for member in progress["members"].values()}
            members["complete.bundle"].update({
                "status": "preserved_existing",
                "team_statuses": {"901": {"status": "preserved_existing_complete_pair", "reason": "prior typed result"}},
            })
            members["incomplete.bundle"].update({
                "status": "preserved_existing_incomplete",
                "team_statuses": {"902": {"status": "preserved_existing_incomplete_pair", "reason": "prior typed result"}},
            })
            members["alias.bundle"].update({
                "status": "preserved_existing",
                "team_statuses": {
                    "903": {"status": "success", "output_dir": str(stadiums / "903")},
                    "904": {"status": "success", "output_dir": str(stadiums / "904"), "alias_of": "903"},
                },
                "published_ids": ["903", "904"],
            })
            members["legacy.bundle"].update({
                "status": "preserved_existing",
                "team_statuses": {"905": {"status": "preserved_existing", "reason": "legacy generic result"}},
            })
            atomic_json(progress_path, progress)

            args = Namespace(
                archive=archive_path,
                run_root=run_root,
                stadiums_dir=stadiums,
                catalog_only=False,
                limit=1,
                converter_python=Path(__file__).resolve(),
                retry_failed=False,
                team=["900"],
                seed=0,
                compress=False,
                spill_dir=None,
            )
            with patch.object(batch.subprocess, "run", side_effect=AssertionError("converter reran")):
                with patch.object(batch.shutil, "disk_usage", return_value=type("Usage", (), {"free": 20 * 1024**3})()):
                    for _ in range(2):
                        summary = run(args)
                        self.assertEqual(summary["attempted_count"], 0)
                        self.assertEqual(summary["converted_count"], 0)
                        ledger = json.loads(progress_path.read_text(encoding="utf-8"))["members"]
                        self.assertEqual(ledger[members["target.bundle"]["member"]]["team_statuses"]["900"]["status"], "preserved_existing_complete_pair")
                        self.assertEqual(ledger[members["complete.bundle"]["member"]]["status"], "preserved_existing")
                        self.assertEqual(ledger[members["complete.bundle"]["member"]]["team_statuses"]["901"]["status"], "preserved_existing_complete_pair")
                        self.assertEqual(ledger[members["incomplete.bundle"]["member"]]["status"], "preserved_existing_incomplete")
                        self.assertEqual(ledger[members["incomplete.bundle"]["member"]]["team_statuses"]["902"]["status"], "preserved_existing_incomplete_pair")
                        alias = ledger[members["alias.bundle"]["member"]]
                        self.assertEqual(alias["status"], "complete")
                        self.assertEqual(alias["team_statuses"]["903"]["status"], "success")
                        self.assertEqual(alias["team_statuses"]["904"]["status"], "success")
                        self.assertEqual(alias["team_statuses"]["904"]["alias_of"], "903")
                        self.assertEqual(ledger[members["legacy.bundle"]["member"]]["team_statuses"]["905"]["status"], "pending")
                        self.assertEqual((stadiums / "902" / "user-data.txt").read_text(encoding="utf-8"), "preserve")
                        self.assertEqual((stadiums / "905" / "user-data.txt").read_text(encoding="utf-8"), "preserve")
                        for team_id in ("901", "903", "904"):
                            self.assertEqual((stadiums / team_id / "stadium.glb").read_bytes(), existing_glb)

                    args.team = ["905"]
                    summary = run(args)
                    self.assertEqual(summary["converted_count"], 0)
                    ledger = json.loads(progress_path.read_text(encoding="utf-8"))["members"]
                    legacy = ledger[members["legacy.bundle"]["member"]]
                    self.assertEqual(legacy["status"], "preserved_existing_incomplete")
                    self.assertEqual(legacy["team_statuses"]["905"]["status"], "preserved_existing_incomplete_pair")
                    self.assertEqual((stadiums / "905" / "user-data.txt").read_text(encoding="utf-8"), "preserve")

    def test_plan_unassigned_targets_routes_context_rows_and_extras(self):
        from fm27_to_ue5.stadium_pack_batch import plan_unassigned_targets
        mapping = "\n".join([
            "1211:1100:asroma.bundle",
            "1211:1301412:olimpico_neutral.bundle",
            "303794:centenario_copalibertadores.bundle",
        ])
        unassigned = [
            "BepInEx/plugins/CustomStadium/ITALIAN LEAGUES/asroma.bundle",
            "BepInEx/plugins/CustomStadium/ITALIAN LEAGUES/olimpico_neutral.bundle",
            "BepInEx/plugins/CustomStadium/COLOMBIAN LEAGUES/centenario_copalibertadores.bundle",
            "BepInEx/plugins/CustomStadium/URUGUAYAN LEAGUES/centenario_copalibertadores.bundle",
            "BepInEx/plugins/CustomStadium/FRENCH LEAGUES/parisfc.bundle",
        ]
        planned = dict(plan_unassigned_targets(mapping, unassigned, {"1301412"}))
        self.assertEqual(planned["BepInEx/plugins/CustomStadium/ITALIAN LEAGUES/asroma.bundle"], "1100")
        self.assertEqual(planned["BepInEx/plugins/CustomStadium/ITALIAN LEAGUES/olimpico_neutral.bundle"], "_extras/olimpico_neutral")
        self.assertEqual(planned["BepInEx/plugins/CustomStadium/URUGUAYAN LEAGUES/centenario_copalibertadores.bundle"], "303794")
        self.assertEqual(planned["BepInEx/plugins/CustomStadium/COLOMBIAN LEAGUES/centenario_copalibertadores.bundle"], "_extras/centenario_copalibertadores")
        self.assertEqual(planned["BepInEx/plugins/CustomStadium/FRENCH LEAGUES/parisfc.bundle"], "_extras/parisfc")


if __name__ == "__main__":
    unittest.main()
