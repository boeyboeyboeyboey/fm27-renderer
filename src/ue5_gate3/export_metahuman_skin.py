"""Export the MetaHuman body skin maps that fit our bodies' UVs (the B3 bodies keep the MetaHuman UV layout).

The "Optional" pictures need Epic's free "MetaHuman Creator Core Data". Needs the plugin, which the project itself does
not enable:
  UnrealEditor-Cmd.exe FM27Gate2.uproject -EnablePlugins=MetaHumanCharacter
      -ExecutePythonScript=src/ue5_gate3/export_metahuman_skin.py
Writes to downloads/stage_b_assets/mh_skin/ (gitignored, Epic content, for use in Unreal only). Then run
prepare_body_skin.py with system Python.
"""

from pathlib import Path

import unreal

OUT = Path("E:/Projects/fm27-renderer/downloads/stage_b_assets/mh_skin")
ROOT = "/MetaHumanCharacter/"
TEXTURES = [
    "Lookdev_UHM/Skin/Textures/T_SkinMicroNormal",
    "Lookdev_UHM/Skin/Textures/Skin_Regions/T_region_body_C",  # nails, for prepare_limb_shape.py
    "Optional/BodyTextures/T_Skin_V1_Body_BC",
    "Optional/BodyTextures/T_Skin_V2_Body_BC",
    "Optional/BodyTextures/SurfaceDetail/T_Chr0015_Body_N",
    "Optional/BodyTextures/SurfaceDetail/T_Chr0015_Body_Ca",
    "Optional/BodyTextures/SurfaceDetail/T_Chr0005_Body_Ca",
]

OUT.mkdir(parents=True, exist_ok=True)
for path in TEXTURES:
    texture = unreal.load_asset(ROOT + path)
    if texture is None:
        raise RuntimeError(f"{path} not found; run with -EnablePlugins=MetaHumanCharacter")
    name = path.rsplit("/", 1)[-1]
    written = False
    for ext, exporter in (("png", unreal.TextureExporterPNG), ("tga", unreal.TextureExporterTGA)):
        task = unreal.AssetExportTask()
        task.object = texture
        task.filename = str(OUT / f"{name}.{ext}")
        task.exporter = exporter()
        task.automated = True
        task.prompt = False
        task.replace_identical = True
        written = unreal.Exporter.run_asset_export_task(task) and any(OUT.glob(f"{name}*.{ext}"))
        if written:
            break
    unreal.log(f"[MH skin] {name}: {written}")
