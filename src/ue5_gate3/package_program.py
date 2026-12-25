"""Makes the program of its own that shows the match without the Unreal editor: python package_program.py [--shipping]

Builds the game target, cooks the content (about 4 minutes the first time, 30 seconds later) and puts everything into
ue5/FM27Gate2/Saved/Packaged/Windows. Start FM27Gate2/Binaries/Win64/FM27Gate2.exe in there with the settings of a live match.
Stadiums, kits, faces and stored light are not part of it: the program looks for the folders stadiums, kits, faces/glb and
Saved/StoredLight beside itself and in all folders above, so it finds those of this checkout.
Settings that only the package has: ue5/FM27Gate2/Config/Custom/Packaged. The cook runs under the memory guard of
run_broadcast_suite.py. Player bodies made from MetaHuman are inside, so the result must not be passed on as it is."""
import argparse
import os
import subprocess
import sys
from pathlib import Path

from run_broadcast_suite import run_ue

ROOT = Path(__file__).resolve().parents[2]
PROJECT = ROOT / "ue5" / "FM27Gate2" / "FM27Gate2.uproject"
ENGINE = Path(os.environ.get("UE_ROOT", "E:/Epic Games/UE_5.8")) / "Engine"
OUT = PROJECT.parent / "Saved" / "Packaged"
MAP = "/Game/Gate3/Maps/Map_Gate3_Live"


def stop(step: str, log: Path) -> int:
    print(f"{step} failed, see {log}")
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--shipping", action="store_true", help="no console, no log, no measuring")
    config = "Shipping" if parser.parse_args().shipping else "Development"
    logs = OUT / "logs"
    logs.mkdir(parents=True, exist_ok=True)

    log = logs / "build.log"
    # The cook needs the editor version of the plugin, so both are built, in one run.
    targets = [f"-Target={name} Win64 {kind} -Project={PROJECT}" for name, kind in (("FM27Gate2Editor", "Development"), ("FM27Gate2", config))]
    with open(log, "wb") as f:
        if subprocess.run([str(ENGINE / "Build/BatchFiles/Build.bat"), *targets, "-WaitMutex", "-NoHotReload", "-MaxParallelActions=3"], stdout=f, stderr=subprocess.STDOUT).returncode:
            return stop("build", log)

    code, reason = run_ue([str(ENGINE / "Binaries/Win64/UnrealEditor-Cmd.exe"), str(PROJECT), "-run=Cook", "-TargetPlatform=Windows", "-CustomConfig=Packaged",
                           "-unversioned", "-skipeditorcontent", f"-Map={MAP}", "-unattended", "-nosplash"], dict(os.environ), logs, 3600, "_cook")
    if code != 0:
        return stop(f"cook ({reason or code})", logs / "ue_stdout_cook.log")

    log = logs / "stage.log"
    with open(log, "wb") as f:
        if subprocess.run([str(ENGINE / "Build/BatchFiles/RunUAT.bat"), "BuildCookRun", f"-project={PROJECT}", "-noP4", "-platform=Win64", f"-clientconfig={config}",
                           "-skipbuild", "-skipcook", "-stage", "-pak", "-iostore", f"-stagingdirectory={OUT}"], stdout=f, stderr=subprocess.STDOUT).returncode:
            return stop("packing", log)
    print("done:", OUT / "Windows" / "FM27Gate2" / "Binaries" / "Win64")
    return 0


if __name__ == "__main__":
    sys.exit(main())
