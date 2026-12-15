"""Rebuild only the materials named in env FM27_MATERIALS (comma separated), without touching the level.

Names are build_gate3_live_scene.py function names without "build_" and "_material". Textures are imported again only
for builders that take the texture dictionary.
"""

from __future__ import annotations

import inspect
import os
import sys

import unreal

sys.path.insert(0, "E:/Projects/fm27-renderer/src/ue5_gate3")
import build_gate3_live_scene as scene


def main() -> None:
    names = [n.strip() for n in os.environ.get("FM27_MATERIALS", "").split(",") if n.strip()]
    textures = None
    for name in names:
        builder = getattr(scene, f"build_{name}_material")
        if "tex" in inspect.signature(builder).parameters:
            if textures is None:
                textures = scene.import_all_textures()
            builder(textures)
        else:
            builder()
        unreal.log(f"[Materials] rebuilt {name}")


main()
