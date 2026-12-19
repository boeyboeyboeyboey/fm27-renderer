"""Build what changed, render the look picture set, and make contact sheets (wiki/fm-look-diagnosis.md).

  python src/ue5_gate3/run_look.py --tag s1a --cpp --materials kit_cloth,boots --before s0
  python src/ue5_gate3/run_look.py --tag s1b --only teleA,A_day_wide

--materials rebuilds only the named materials, by build_gate3_live_scene.py function name without "build_" and
"_material" ("turf_shells", "kit_cloth", "skin", ...). --players imports the player meshes again, --hair the hair
styles (prepare_hair_styles.py). --faces makes the generated faces of players without a face pack head again
(own_faces.py; needs Epic's "MetaHuman Creator Core Data"). --scene rebuilds the whole scene.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import own_faces

ROOT = Path(__file__).resolve().parents[2]
UE_ROOT = Path("E:/Epic Games/UE_5.8/Engine")
UE = UE_ROOT / "Binaries" / "Win64" / "UnrealEditor-Cmd.exe"
UPROJECT = ROOT / "ue5" / "FM27Gate2" / "FM27Gate2.uproject"
LOOK = ROOT / "recordings" / "ue5" / "look"
FACE_PROJECT = ROOT / "downloads" / "stage_b_assets" / "faces" / "mh_project" / "MHFace.uproject"
ERROR_RE = re.compile(r"Traceback|Failed to compile Material|error X\d+|: error:|LogPython: Error")


def ue_python(script: str, log: Path, env: dict[str, str] | None = None, timeout_s: int = 2400,
              project: Path = UPROJECT) -> list[str]:
    """Run a Python script in a headless editor. Returns the error lines of its log."""
    cmd = [str(UE), str(project), f"-ExecutePythonScript={script}", "-dx12", "-unattended", "-nosplash", "-nopause",
           "-NoSound", f"-abslog={log}"]
    t0 = time.time()
    proc = subprocess.run(cmd, env={**os.environ, **(env or {})}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          timeout=timeout_s)
    text = log.read_text(encoding="utf-8", errors="replace") if log.exists() else "Traceback: no log"
    errors = [line for line in text.splitlines() if ERROR_RE.search(line)]
    print(f"{Path(script.split(' ')[0]).name}: exit {proc.returncode}, {time.time() - t0:.0f} s, {len(errors)} error lines")
    return errors


def stop_on(errors: list[str], what: str) -> None:
    if errors:
        print(f"{what} FAILED")
        for line in errors[:14]:
            print("  " + line[:300])
        sys.exit(1)


def sheets(tag: str, before: str | None) -> None:
    from PIL import Image, ImageDraw

    out = LOOK / tag
    shots = sorted(out.glob("[AB]_*.png"))

    def tile(path: Path, w: int, h: int) -> Image.Image:
        img = Image.open(path).convert("RGB").resize((w, h), Image.LANCZOS)
        ImageDraw.Draw(img).text((6, 4), f"{path.parent.name} {path.stem}", fill=(255, 255, 0), stroke_width=2, stroke_fill=(0, 0, 0))
        return img

    def grid(paths: list[Path], cols: int, w: int, name: str) -> None:
        if not paths:
            return
        h = w * 9 // 16
        sheet = Image.new("RGB", (cols * w, -(-len(paths) // cols) * h))
        for i, path in enumerate(paths):
            sheet.paste(tile(path, w, h), ((i % cols) * w, (i // cols) * h))
        sheet.save(out / name, quality=90)

    grid([p for p in shots if "wide" in p.stem], 3, 800, "sheet_wide.jpg")
    grid([p for p in shots if "tele" in p.stem], 3, 800, "sheet_tele.jpg")
    grid([p for p in shots if "close" in p.stem], 2, 800, "sheet_close.jpg")
    grid(sorted(out.glob("H_*.png")), 6, 480, "sheet_hair.jpg")
    if before:
        pairs: list[Path] = []
        for path in shots:
            old = LOOK / before / path.name
            if old.exists():
                pairs += [old, path]
        grid(pairs, 2, 800, "sheet_before_after.jpg")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", required=True)
    ap.add_argument("--cpp", action="store_true")
    ap.add_argument("--scene", action="store_true")
    ap.add_argument("--players", action="store_true", help="import the player meshes again")
    ap.add_argument("--materials", default="")
    ap.add_argument("--hair", action="store_true", help="import the hair styles of players without a face pack head again")
    ap.add_argument("--faces", action="store_true", help="make and import the generated faces of players without a face pack head again")
    ap.add_argument("--only", default="", help="comma separated parts of shot names")
    ap.add_argument("--sets", default="A,B")
    ap.add_argument("--before", default="", help="tag to pair with in sheet_before_after.jpg")
    ap.add_argument("--no-render", action="store_true")
    ap.add_argument("--streamer-args", default="")
    ap.add_argument("--h-conditions", default="", help="comma separated condition names for set H, e.g. day,rain,nightsnow (default day,night)")
    args = ap.parse_args()
    if args.h_conditions:
        os.environ["FM27_H_CONDITIONS"] = args.h_conditions  # inherited by the UE process through ue_python
    out = LOOK / args.tag
    out.mkdir(parents=True, exist_ok=True)

    if args.cpp:
        t0 = time.time()
        log = out / "build_cpp.log"
        with log.open("w", encoding="utf-8") as f:
            rc = subprocess.run([str(UE_ROOT / "Build" / "BatchFiles" / "Build.bat"), "FM27Gate2Editor", "Win64", "Development",
                                 f"-project={UPROJECT.as_posix()}", "-waitmutex"], stdout=f, stderr=f).returncode
        print(f"cpp: exit {rc}, {time.time() - t0:.0f} s")
        if rc:
            stop_on([ln for ln in log.read_text(encoding="utf-8", errors="replace").splitlines() if "error" in ln.lower()] or ["no error line"], "cpp")
    here = ROOT / "src" / "ue5_gate3"
    if args.scene:
        stop_on(ue_python((here / "build_gate3_live_scene.py").as_posix(), out / "build_scene.log"), "scene")
    elif args.materials:
        stop_on(ue_python((here / "rebuild_materials.py").as_posix(), out / "build_materials.log", {"FM27_MATERIALS": args.materials}), "materials")
    if args.hair:
        stop_on(ue_python((here / "import_hair_styles.py").as_posix(), out / "import_hair.log"), "hair")
    if args.faces:
        # The face generator needs a plugin the game project does not use, so it runs in a throwaway project.
        FACE_PROJECT.parent.mkdir(parents=True, exist_ok=True)
        plugins = ("PythonScriptPlugin", "EditorScriptingUtilities", "MetaHumanCharacter")
        FACE_PROJECT.write_text(json.dumps({"FileVersion": 3, "EngineAssociation": "5.8",
                                            "Plugins": [{"Name": p, "Enabled": True} for p in plugins]}), encoding="utf-8")
        stop_on(ue_python((here / "generate_own_faces.py").as_posix(), out / "generate_faces.log", project=FACE_PROJECT), "face generator")
        own_faces.pack()
        stop_on(ue_python((here / "import_own_faces.py").as_posix(), out / "import_faces.log"), "face import")
    if args.players:
        stop_on(ue_python((here / "build_gate3_live_scene.py").as_posix(), out / "import_players.log", {"FM27_PLAYERS_ONLY": "1"}), "players")
    if args.no_render:
        return 0
    errors = ue_python((here / "verify_look.py").as_posix(), out / "verify.log", {
        "FM27_LOOK_TAG": args.tag, "FM27_LOOK_SETS": args.sets, "FM27_LOOK_ONLY": args.only, "FM27_PY": sys.executable,
        "FM27_LOOK_STREAMER_ARGS": args.streamer_args})
    sheets(args.tag, args.before or None)
    stop_on(errors, "render")
    return 0


if __name__ == "__main__":
    sys.exit(main())
