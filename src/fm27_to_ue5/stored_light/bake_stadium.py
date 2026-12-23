"""Calculate the stored light of one stadium: python bake_stadium.py 728 day1 night1

First let the plugin write what the calculation needs: play the stadium in each light with r.FM27.StoredLight 2. That gives
Saved/StoredLight/<stadium>_<kind>.light and .sky and <stadium>.crowd. A kind is day, evening or night plus the weather number.
The result <stadium>_<kind>.bin is used with r.FM27.StoredLight 1. Needs the MSVC compiler of the UE AutoSDK once, to build bake.cpp.
"""
import os, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE.parents[2] / "ue5/FM27Gate2/Saved/StoredLight"
SDK = Path(r"E:\Tools\UE_AutoSDK\HostWin64\Win64")
EXE = DATA / "bake.exe"


def build() -> None:
    msvc = sorted((SDK / "VS2022").glob("14.*"))[-1]
    kit = SDK / "Windows Kits/10"
    ver = sorted((kit / "Include").iterdir())[-1].name
    cl = msvc / "bin/Hostx64/x64"
    env = dict(os.environ, PATH=f"{cl};{os.environ['PATH']}")
    env["INCLUDE"] = ";".join(map(str, [msvc / "include", *(kit / "Include" / ver / p for p in ("ucrt", "um", "shared"))]))
    env["LIB"] = ";".join(map(str, [msvc / "lib/x64", *(kit / "Lib" / ver / p / "x64" for p in ("ucrt", "um"))]))
    flags = ["/nologo", "/O2", "/arch:AVX2", "/openmp", "/EHsc", "/std:c++17", "/D_CRT_SECURE_NO_WARNINGS"]
    subprocess.run([str(cl / "cl.exe"), *flags, str(HERE / "bake.cpp"), f"/Fe{EXE}", f"/Fo{DATA / 'bake.obj'}"], env=env, check=True)


def main(stadium: str, kinds: list[str]) -> None:
    if not EXE.exists() or EXE.stat().st_mtime < (HERE / "bake.cpp").stat().st_mtime:
        build()
    soup = DATA / f"{stadium}.soup"
    if not soup.exists():
        subprocess.run([sys.executable, str(HERE / "export_soup.py"), stadium], check=True)
    for kind in kinds:
        name = DATA / f"{stadium}_{kind}"
        subprocess.run([str(EXE), str(soup), f"{name}.light", f"{name}.bin", "144", f"{name}.sky", str(DATA / f"{stadium}.crowd")], check=True)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
