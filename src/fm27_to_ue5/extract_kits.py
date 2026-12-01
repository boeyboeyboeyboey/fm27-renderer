"""Extract Sortitoutsi 3D kit config.xml and selected team kit PNGs into local gitignored kits/."""

from __future__ import annotations

import argparse
from pathlib import Path
import xml.etree.ElementTree as ET
import zipfile

DEFAULT_ZIP = Path(r"E:\Projects\fm27-renderer\downloads\sortitoutsi FM27 3D Kits Megapack 2027.02.zip")
DEFAULT_OUT = Path(r"E:\Projects\fm27-renderer\kits")
ZIP_PREFIX = "sortitoutsi FM27 3D Kits Megapack 2027.02/graphics/kits/"


def extract_kits(zip_path: Path, out_dir: Path, team_ids: list[str] | None, extract_all: bool = False) -> dict[str, int]:
    out_dir.mkdir(parents=True, exist_ok=True)
    if not zip_path.exists():
        raise FileNotFoundError(f"Kit archive not found: {zip_path}")

    wanted_prefixes = tuple(f"{tid}_" for tid in (team_ids or []))
    stats = {"xml": 0, "png": 0}

    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.namelist():
            if not member.startswith(ZIP_PREFIX):
                continue
            rel = member[len(ZIP_PREFIX):]
            if not rel or rel.endswith("/"):
                continue

            if rel.lower() == "config.xml":
                (out_dir / "config.xml").write_bytes(zf.read(member))
                stats["xml"] += 1
                continue

            if rel.lower().endswith(".png"):
                if extract_all or any(rel.startswith(p) for p in wanted_prefixes):
                    (out_dir / rel).write_bytes(zf.read(member))
                    stats["png"] += 1

    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="Extract Sortitoutsi 3D kits into local kits/ folder.")
    parser.add_argument("--zip", type=Path, default=DEFAULT_ZIP)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--teams", nargs="*", default=["602", "630", "676", "680", "687597"], help="Team IDs to extract")
    parser.add_argument("--all", action="store_true", help="Extract all 8,018 PNGs (~4.6 GB)")
    args = parser.parse_args()

    stats = extract_kits(args.zip, args.out, args.teams, extract_all=args.all)
    cfg = args.out / "config.xml"
    records = 0
    if cfg.exists():
        root = ET.parse(cfg).getroot()
        records = len(root.findall(".//record[@from][@to]"))
    print(f"Extracted xml={stats['xml']} png={stats['png']} config_records={records} -> {args.out}")


if __name__ == "__main__":
    main()
