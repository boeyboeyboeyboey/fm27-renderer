"""Unit and end-to-end tests for fm27_to_ue5.facepack."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

from fm27_to_ue5 import facepack, rf_eyes, rfh_to_glb

REPO_ROOT = Path(__file__).resolve().parents[2]
PATCH_ZIP = REPO_ROOT / "downloads" / "RealFaces-v1.0.2-Faces-Patch.zip"
GOLDEN_GLB_DIR = REPO_ROOT / "faces" / "glb"
SMOKE_IDS = ("14060325", "14124634")


def _make_zip(path: Path, entries: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return path


def _fake_analyse(glb_path: str, radius_m: float = 0.012, want_texture: bool = False) -> dict:
    uid = Path(glb_path).stem
    return {"uid": uid, "eyes": [{"side": "x_neg"}, {"side": "x_pos"}]}


def _fake_side_file(res: dict, radius_m: float) -> dict:
    return {
        "version": 1,
        "uid": res["uid"],
        "radius_cm": round(radius_m * 100.0, 4),
        "eyes": res["eyes"],
    }


class TestFacepackDiscovery(unittest.TestCase):
    def test_archive_sort_key_precedence(self) -> None:
        names = [
            "RealFaces-v1.1.1-Faces-Patch.zip",
            "RealFaces-v1.0.2-Faces-Patch.zip",
            "RealFaces-v1.0-Faces-Part4of4.zip",
            "RealFaces-v1.0-Faces-Part2of4.zip",
            "RealFaces-v1.0-Faces-Part1of4.zip",
            "RealFaces-v1.0-Faces-Part3of4.zip",
            "RealFaces-v1.10.0-Faces-Patch.zip",
        ]
        ordered = sorted(names, key=facepack.archive_sort_key)
        self.assertEqual(
            ordered,
            [
                "RealFaces-v1.0-Faces-Part1of4.zip",
                "RealFaces-v1.0-Faces-Part2of4.zip",
                "RealFaces-v1.0-Faces-Part3of4.zip",
                "RealFaces-v1.0-Faces-Part4of4.zip",
                "RealFaces-v1.0.2-Faces-Patch.zip",
                "RealFaces-v1.1.1-Faces-Patch.zip",
                "RealFaces-v1.10.0-Faces-Patch.zip",
            ],
        )

    def test_directory_of_zips_precedence_managers_and_empty_zip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            z_part1 = _make_zip(
                root / "RealFaces-v1.0-Faces-Part1of4.zip",
                {"faces/100.rfh": b"v100-p1", "faces/200.rfh": b"v200-p1"},
            )
            z_part2 = _make_zip(
                root / "RealFaces-v1.0-Faces-Part2of4.zip",
                {"faces/300.rfh": b"v300-p2"},
            )
            z_patch1 = _make_zip(
                root / "RealFaces-v1.0.2-Faces-Patch.zip",
                {"faces/100.rfh": b"v100-102", "faces/400.rfh": b"v400-102"},
            )
            z_patch2 = _make_zip(
                root / "RealFaces-v1.1.1-Faces-Patch.zip",
                {"faces/100.rfh": b"v100-111"},
            )
            z_mgr = _make_zip(
                root / "RealFaces-v2.0-Managers-Patch.zip",
                {"managers/900.rfh": b"mgr-900"},
            )
            _make_zip(
                root / "RealFaces-v2.0-Plugin-only.zip",
                {"readme.txt": b"no rfh here"},
            )

            # Default: managers excluded, 0-rfh plugin zip skipped.
            idx, sources = facepack.discover_heads(root)
            self.assertEqual(
                sources,
                [str(z_part1), str(z_part2), str(z_patch1), str(z_patch2)],
            )
            self.assertEqual(sorted(idx.keys()), ["100", "200", "300", "400"])
            self.assertEqual(idx["100"][1], str(z_patch2))
            self.assertEqual(idx["200"][1], str(z_part1))
            self.assertEqual(idx["400"][1], str(z_patch1))

            # With include_managers=True: managers zip included last (v2.0).
            idx_mgr, sources_mgr = facepack.discover_heads(root, include_managers=True)
            self.assertIn("900", idx_mgr)
            self.assertEqual(idx_mgr["900"][1], str(z_mgr))
            self.assertEqual(sources_mgr[-1], str(z_mgr))

    def test_discovery_single_zip_dir_of_rfh_and_extra_pack(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            z_single = _make_zip(root / "base.zip", {"a/10.rfh": b"zip10", "a/20.rfh": b"zip20"})

            idx, sources = facepack.discover_heads(z_single)
            self.assertEqual(sorted(idx.keys()), ["10", "20"])
            self.assertEqual(sources, [str(z_single)])

            rfh_dir = root / "loose"
            (rfh_dir / "nested").mkdir(parents=True)
            (rfh_dir / "20.rfh").write_bytes(b"loose20")
            (rfh_dir / "nested" / "30.rfh").write_bytes(b"loose30")

            idx_dir, sources_dir = facepack.discover_heads(rfh_dir)
            self.assertEqual(sorted(idx_dir.keys()), ["20", "30"])
            self.assertEqual(idx_dir["20"][0], "file")
            self.assertEqual(sources_dir, [str(rfh_dir)])

            # Layering --extra-pack overrides base zip uid 20.
            idx_layered, sources_layered = facepack.discover_heads(z_single, extra_packs=[rfh_dir])
            self.assertEqual(sorted(idx_layered.keys()), ["10", "20", "30"])
            self.assertEqual(idx_layered["10"][0], "zip")
            self.assertEqual(idx_layered["20"][0], "file")
            self.assertEqual(sources_layered, [str(z_single), str(rfh_dir)])


class TestFacepackPipeline(unittest.TestCase):
    def test_resume_skip_force_and_error_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pack_dir = root / "rfh"
            pack_dir.mkdir()
            (pack_dir / "101.rfh").write_bytes(b"GOOD_101")
            (pack_dir / "102.rfh").write_bytes(b"GOOD_102")
            out_dir = root / "out"

            def fake_convert(raw: bytes) -> bytes:
                if raw == b"BAD":
                    raise RuntimeError("corrupt rfh")
                return b"GLB:" + raw

            with (
                mock.patch.object(rfh_to_glb, "convert_rfh_bytes_to_glb", side_effect=fake_convert) as m_conv,
                mock.patch.object(rf_eyes, "analyse", side_effect=_fake_analyse) as m_eyes,
                mock.patch.object(rf_eyes, "side_file", side_effect=_fake_side_file),
            ):
                # First run: converts both heads.
                rc, rep = facepack.run_facepack(pack_dir, out_dir, workers=1, quiet=True)
                self.assertEqual(rc, 0)
                self.assertEqual(rep["total_discovered"], 2)
                self.assertEqual(rep["converted_glb"], 2)
                self.assertEqual(rep["skipped_glb"], 0)
                self.assertEqual(rep["computed_eyes"], 2)
                self.assertEqual(rep["skipped_eyes"], 0)
                self.assertEqual(rep["with_eyes"], 2)
                self.assertEqual(rep["eyeless"], 0)
                self.assertEqual(rep["failed"], 0)
                self.assertEqual(m_conv.call_count, 2)
                self.assertEqual(m_eyes.call_count, 2)
                self.assertTrue((out_dir / "facepack_report.json").is_file())

                # Second run without --force: skips both GLBs and eyes.
                m_conv.reset_mock()
                m_eyes.reset_mock()
                rc2, rep2 = facepack.run_facepack(pack_dir, out_dir, workers=1, quiet=True)
                self.assertEqual(rc2, 0)
                self.assertEqual(rep2["converted_glb"], 0)
                self.assertEqual(rep2["skipped_glb"], 2)
                self.assertEqual(rep2["computed_eyes"], 0)
                self.assertEqual(rep2["skipped_eyes"], 2)
                self.assertEqual(rep2["with_eyes"], 2)
                self.assertEqual(m_conv.call_count, 0)
                self.assertEqual(m_eyes.call_count, 0)

                # Third run with --force: re-converts everything.
                rc3, rep3 = facepack.run_facepack(pack_dir, out_dir, workers=1, force=True, quiet=True)
                self.assertEqual(rc3, 0)
                self.assertEqual(rep3["converted_glb"], 2)
                self.assertEqual(rep3["computed_eyes"], 2)
                self.assertEqual(m_conv.call_count, 2)
                self.assertEqual(m_eyes.call_count, 2)

                # Add a bad head: good heads still succeed, bad head is isolated and exit code is non-zero.
                (pack_dir / "103.rfh").write_bytes(b"BAD")
                rc4, rep4 = facepack.run_facepack(pack_dir, out_dir, workers=1, quiet=True)
                self.assertNotEqual(rc4, 0)
                self.assertEqual(rep4["total_discovered"], 3)
                self.assertEqual(rep4["skipped_glb"], 2)
                self.assertEqual(rep4["skipped_eyes"], 2)
                self.assertEqual(rep4["failed"], 1)
                self.assertEqual(len(rep4["failures"]), 1)
                self.assertEqual(rep4["failures"][0]["uid"], "103")
                self.assertEqual(rep4["failures"][0]["stage"], "glb")
                self.assertIn("corrupt rfh", rep4["failures"][0]["error"])
                self.assertFalse((out_dir / "103.glb.tmp").exists())
                self.assertFalse((out_dir / "103.eyes.json.tmp").exists())

    def test_zero_discovered_returns_nonzero(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            empty_dir = root / "empty"
            empty_dir.mkdir()
            out_dir = root / "out"
            rc, rep = facepack.run_facepack(empty_dir, out_dir, workers=1, quiet=True)
            self.assertNotEqual(rc, 0)
            self.assertEqual(rep["total_discovered"], 0)
            self.assertEqual(rep["failed"], 0)


@unittest.skipUnless(
    PATCH_ZIP.is_file()
    and all((GOLDEN_GLB_DIR / f"{uid}.glb").is_file() and (GOLDEN_GLB_DIR / f"{uid}.eyes.json").is_file() for uid in SMOKE_IDS),
    "RealFaces patch zip or golden faces/glb outputs not present",
)
class TestFacepackEndToEnd(unittest.TestCase):
    def test_real_patch_two_heads_byte_identical_and_resumable(self) -> None:
        env = os.environ.copy()
        src_dir = str(REPO_ROOT / "src")
        env["PYTHONPATH"] = src_dir if not env.get("PYTHONPATH") else f"{src_dir}{os.pathsep}{env['PYTHONPATH']}"

        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "out"
            cmd = [
                sys.executable,
                "-m",
                "fm27_to_ue5.facepack",
                str(PATCH_ZIP),
                str(out_dir),
                "--ids",
                ",".join(SMOKE_IDS),
                "--workers",
                "2",
            ]

            proc1 = subprocess.run(cmd, cwd=str(REPO_ROOT), env=env, capture_output=True, text=True)
            self.assertEqual(proc1.returncode, 0, msg=f"stdout:\n{proc1.stdout}\nstderr:\n{proc1.stderr}")

            report1 = json.loads((out_dir / "facepack_report.json").read_text(encoding="utf-8"))
            self.assertEqual(report1["total_discovered"], 2)
            self.assertEqual(report1["converted_glb"], 2)
            self.assertEqual(report1["skipped_glb"], 0)
            self.assertEqual(report1["computed_eyes"], 2)
            self.assertEqual(report1["skipped_eyes"], 0)
            self.assertEqual(report1["with_eyes"], 2)
            self.assertEqual(report1["eyeless"], 0)
            self.assertEqual(report1["failed"], 0)

            for uid in SMOKE_IDS:
                got_glb = (out_dir / f"{uid}.glb").read_bytes()
                exp_glb = (GOLDEN_GLB_DIR / f"{uid}.glb").read_bytes()
                self.assertEqual(got_glb, exp_glb, msg=f"{uid}.glb differs from golden")

                got_eyes = (out_dir / f"{uid}.eyes.json").read_bytes()
                exp_eyes = (GOLDEN_GLB_DIR / f"{uid}.eyes.json").read_bytes()
                self.assertEqual(got_eyes, exp_eyes, msg=f"{uid}.eyes.json differs from golden")

            # Second run without --force must skip everything.
            proc2 = subprocess.run(cmd, cwd=str(REPO_ROOT), env=env, capture_output=True, text=True)
            self.assertEqual(proc2.returncode, 0, msg=f"stdout:\n{proc2.stdout}\nstderr:\n{proc2.stderr}")

            report2 = json.loads((out_dir / "facepack_report.json").read_text(encoding="utf-8"))
            self.assertEqual(report2["total_discovered"], 2)
            self.assertEqual(report2["converted_glb"], 0)
            self.assertEqual(report2["skipped_glb"], 2)
            self.assertEqual(report2["computed_eyes"], 0)
            self.assertEqual(report2["skipped_eyes"], 2)
            self.assertEqual(report2["with_eyes"], 2)
            self.assertEqual(report2["failed"], 0)


if __name__ == "__main__":
    unittest.main()
