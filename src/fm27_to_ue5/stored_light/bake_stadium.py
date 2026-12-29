"""Set up and run the stored light calculator (bake.cpp) by hand. The plugin runs the same program by itself during a match.

    python bake_stadium.py setup              build bake.exe, copy the kinds of light, list the parts of every stadium
    python bake_stadium.py setup 728          the same for one stadium
    python bake_stadium.py 728 day1,day2 night1    calculate; kinds in one group must share the sun's direction

A kind is day, evening, gevening (grey light under cloud and in rain, r.FM27.GreyEvenings) or night plus the weather number, with an l in front if the file also holds the direct light of the lamps
that throw no shadows, an e or w before that if the floodlights are aimed for even light (r.FM27.EvenLamps 1 or 2), and an r before that at the four grounds whose low roof the lamps shine through. Its sun, lamps and sky are in kinds/, written by the plugin. When the
light in FM27LiveBridgeActor_Atmosphere.cpp changes, delete Saved/StoredLight and write kinds/ anew (r.FM27.StoredLight 2, with r.FM27.StoredLamps 1 and 0, r.FM27.EvenLamps 2, 1 and 0 and r.FM27.GreyEvenings 1 and 0).
Needs the MSVC compiler of the UE AutoSDK once, to build the program.
"""
import io, json, mmap, os, shutil, struct, subprocess, sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
DATA = HERE.parents[2] / "ue5/FM27Gate2/Saved/StoredLight"
STADIUMS = Path(os.environ.get("FM27_STADIUMS", r"E:\Projects\fm27-renderer\stadiums"))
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


def list_parts(stadium: str) -> int:
    """Where the solid parts' triangles are in stadium.glb, their mean colour and place: all bake.exe needs besides the file itself."""
    import stadium_pack_checks as checks
    from PIL import Image

    folder = STADIUMS / stadium
    yaw, offset = checks._spec_transform(json.loads((folder / "stadium.json").read_text("utf-8")))
    parts, means = [], {}
    with (folder / "stadium.glb").open("rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
        glb = checks._GlbGeometry(data, len(data), folder / "stadium.glb")
        doc = glb.doc

        def place(accessor: int) -> int:
            found = doc["accessors"][accessor]
            return glb.start + doc["bufferViews"][found["bufferView"]].get("byteOffset", 0) + found.get("byteOffset", 0)

        def colour(material: dict) -> np.ndarray:
            look = material.get("pbrMetallicRoughness", {})
            result = np.array(look.get("baseColorFactor", [1, 1, 1, 1])[:3], float)
            if "baseColorTexture" in look:
                image = doc["textures"][look["baseColorTexture"]["index"]]["source"]
                if image not in means:
                    view = doc["bufferViews"][doc["images"][image]["bufferView"]]
                    start = glb.start + view.get("byteOffset", 0)
                    picture = Image.open(io.BytesIO(data[start:start + view["byteLength"]])).convert("RGBA")
                    picture.thumbnail((128, 128), Image.BOX)
                    srgb = np.asarray(picture, float)[..., :3] / 255
                    means[image] = np.where(srgb <= 0.04045, srgb / 12.92, ((srgb + 0.055) / 1.055) ** 2.4).reshape(-1, 3).mean(0)
                result = result * means[image]
            return np.clip(result, 0.01, 0.85)

        for mesh in glb.transforms:
            basis, position = glb._ue_transform(mesh, yaw, offset)
            for primitive, (_, _, triangles) in zip(doc["meshes"][mesh]["primitives"], glb._primitives(mesh)):
                material = doc["materials"][primitive["material"]]
                if material.get("alphaMode", "OPAQUE") == "OPAQUE":
                    parts.append(struct.pack("<QQII15f", place(primitive["attributes"]["POSITION"]), place(primitive["indices"]),
                                             triangles.dtype.itemsize, len(triangles), *colour(material), *basis.ravel(), *position))
        size = len(data)
    (DATA / "Parts").mkdir(parents=True, exist_ok=True)
    target, content = DATA / "Parts" / f"{stadium}.parts", struct.pack("<QI", size, len(parts)) + b"".join(parts)
    if target.exists() and target.read_bytes() != content:
        for old in [*DATA.glob(f"{stadium}_*.bin"), *DATA.glob(f"{stadium}_*.rough")]:       # calculated for another version of the stadium
            old.unlink()
    target.write_bytes(content)
    return len(parts)


def setup(stadiums: list[str]) -> int:
    DATA.mkdir(parents=True, exist_ok=True)
    build()
    shutil.copytree(HERE / "kinds", DATA / "Kinds", dirs_exist_ok=True)
    failed = 0
    for stadium in stadiums or sorted(p.parent.name for p in STADIUMS.glob("*/stadium.glb")):
        try:
            print(stadium, list_parts(stadium), "parts", flush=True)
        except Exception as error:
            failed += 1
            print(stadium, "FAILED:", error, flush=True)
    print(failed, "failed")
    return 1 if failed else 0


def main(stadium: str, groups: list[str]) -> int:
    if not EXE.exists() or EXE.stat().st_mtime < (HERE / "bake.cpp").stat().st_mtime or not (DATA / "Parts" / f"{stadium}.parts").exists():
        setup([stadium])
    threads = os.environ.get("THREADS", str(os.cpu_count()))
    return subprocess.run([str(EXE), str(DATA), stadium, str(STADIUMS / stadium / "stadium.glb"), threads, *groups]).returncode


if __name__ == "__main__":
    sys.exit(setup(sys.argv[2:]) if sys.argv[1] == "setup" else main(sys.argv[1], sys.argv[2:]))
