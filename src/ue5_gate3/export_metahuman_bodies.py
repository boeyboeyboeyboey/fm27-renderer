"""Export UE 5.8 MetaHuman base/male/female body FBXs for Stage B3 Blender kit sculpting.

Run via UnrealEditor-Cmd.exe against a temporary project with MetaHumanCharacter enabled:
  UnrealEditor-Cmd.exe "<scratch>/MHExport.uproject" -ExecutePythonScript="E:/Projects/fm27-renderer/src/ue5_gate3/export_metahuman_bodies.py" -unattended -nop4 -nosplash -dx11
Env: FM27_BODY_LABELS (comma list such as male_bt4, default all), FM27_BODY_OUT (other output folder).
(-run=pythonscript does not run this script; see wiki/log.md 2026-12-02 update.
-NullRHI asserts MeshObject in SkinnedMeshComponent.cpp:4987, so a real RHI such as -dx11 is required.)
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import unreal

OUT_DIR = Path(os.environ.get("FM27_BODY_OUT") or r"E:\Projects\fm27-renderer\downloads\stage_b_assets")
# Tape measurements in cm. The muscle/fat presets alone gave waists of 88 to 119 cm on a 180 cm man; these are
# footballer sizes, with types 3 and 4 big and strong instead of fat.
# label: (masculine/feminine, muscularity, chest, waist, hip, thigh, calf, bicep)
FOOTBALLER_CM = {
    "male_bt0":   (-1.3, -0.10,  94.0, 76.0,  93.0, 54.0, 37.0, 30.0),
    "male_bt1":   (-1.3,  0.15,  97.0, 79.0,  95.0, 56.0, 38.0, 32.0),
    "male_bt2":   (-1.4,  0.45, 100.0, 82.0,  98.0, 58.0, 39.0, 34.0),
    "male_bt3":   (-1.5,  0.90, 106.0, 86.0, 101.0, 61.0, 40.5, 37.0),
    "male_bt4":   (-1.5,  1.40, 114.0, 93.0, 106.0, 65.0, 42.0, 41.0),
    "female_bt0": ( 1.2, -0.20,  83.0, 65.0,  89.0, 51.0, 34.0, 25.0),
    "female_bt1": ( 1.2,  0.00,  85.0, 67.0,  91.0, 53.0, 35.0, 26.0),
    "female_bt2": ( 1.2,  0.30,  88.0, 70.0,  94.0, 55.0, 36.0, 27.5),
    "female_bt3": ( 1.2,  0.60,  91.0, 73.0,  97.0, 57.0, 37.0, 29.0),
    "female_bt4": ( 1.2,  0.80,  94.0, 76.0, 100.0, 59.0, 38.0, 30.0),
    # Not player bodies: lean, very muscular ones whose surface prepare_limb_normals.py bakes into a normal map.
    "male_muscle":   (-1.5, 2.30, 103.0, 80.0,  97.0, 58.5, 39.5, 35.5),
    "female_muscle": ( 1.2, 1.90,  89.0, 69.0,  93.0, 55.5, 36.5, 28.5),
}
LEAN = {"male_muscle": -2.4, "female_muscle": -1.8}  # the fat slider, left free on the player bodies
# Kept from the preset body, so the RealFaces neck and the collar still meet the body where they did.
KEEP_FROM_PRESET = ("neck", "neck_base", "neck_length", "shoulder_height")
LABELS = [s.strip() for s in os.environ.get("FM27_BODY_LABELS", "").split(",") if s.strip()]


def export_skel_mesh_fbx(asset_path: str, out_fbx: Path) -> bool:
    mesh = unreal.load_object(None, asset_path)
    if not mesh:
        mesh = unreal.EditorAssetLibrary.load_asset(asset_path)
    if not mesh:
        unreal.log_warning(f"Could not load {asset_path}")
        return False
    task = unreal.AssetExportTask()
    task.object = mesh
    task.filename = str(out_fbx)
    task.automated = True
    task.replace_identical = True
    task.prompt = False
    opts = unreal.FbxExportOption()
    opts.fbx_export_compatibility = unreal.FbxExportCompatibility.FBX_2020
    opts.ascii = False
    opts.vertex_color = False
    opts.level_of_detail = False
    opts.collision = False
    opts.export_morph_targets = False
    task.options = opts
    ok = bool(unreal.Exporter.run_asset_export_task(task))
    unreal.log(f"Exported {asset_path} -> {out_fbx} (ok={ok}, exists={out_fbx.exists()})")
    return ok and out_fbx.exists()


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    report: dict = {}
    try:
        # 1. Export base template body SKM_Body directly via load_object
        raw_fbx = OUT_DIR / "mh_body_template_raw.fbx"
        report["template_exported"] = export_skel_mesh_fbx(
            "/MetaHumanCharacter/Body/IdentityTemplate/SKM_Body.SKM_Body", raw_fbx
        )

        # 2. Try MetaHumanCharacterEditorSubsystem parametric male/female body export
        sub = unreal.get_editor_subsystem(unreal.MetaHumanCharacterEditorSubsystem)
        tools = unreal.AssetToolsHelpers.get_asset_tools()
        report["subsystem_present"] = sub is not None

        if sub is not None:
            presets = (
                # label, sex_dir, height_cm, musc_frac, fat_dir
                ("male_bt0",   -0.65, 180.0, 0.45, -0.35),
                ("male_bt1",   -0.65, 180.0, 0.52, -0.25),
                ("male_bt2",   -0.70, 180.0, 0.58, -0.15),
                ("male_bt3",   -0.75, 180.0, 0.75, -0.05),
                ("male_bt4",   -0.70, 180.0, 0.60,  0.25),
                ("female_bt0",  0.65, 168.0, 0.40, -0.30),
                ("female_bt1",  0.65, 168.0, 0.48, -0.20),
                ("female_bt2",  0.70, 168.0, 0.54, -0.10),
                ("female_bt3",  0.70, 168.0, 0.66,  0.00),
                ("female_bt4",  0.70, 168.0, 0.55,  0.25),
                ("male_muscle",  -0.70, 180.0, 0.58, -0.15),
                ("female_muscle", 0.70, 168.0, 0.54, -0.10),
            )
            for label, sex_dir, height_cm, musc_frac, fat_dir in presets:
                if LABELS and label not in LABELS:
                    continue
                pkg = "/Game/MHExportTmp"
                name = f"MH_{label}"
                asset_path = f"{pkg}/{name}.{name}"
                mh = unreal.EditorAssetLibrary.load_asset(asset_path)
                if mh is None:
                    mh = tools.create_asset(
                        asset_name=name,
                        package_path=pkg,
                        asset_class=unreal.MetaHumanCharacter,
                        factory=unreal.new_object(type=unreal.MetaHumanCharacterFactoryNew),
                    )
                if mh is not None and sub.try_add_object_to_edit(mh):
                    try:
                        constraints = sub.get_body_constraints(mh, scale_measurement_ranges_with_height=True)
                        cmap = {str(c.name).lower().replace(" ", "_"): c for c in constraints}
                        if label == "male_bt0":
                            report["constraint_ranges"] = {
                                k: [float(v.min_measurement), float(v.max_measurement), float(v.target_measurement)]
                                for k, v in sorted(cmap.items())
                            }
                        if "masculine/feminine" in cmap:
                            c_mf = cmap["masculine/feminine"]
                            c_mf.is_active = True
                            mid = 0.5 * (c_mf.min_measurement + c_mf.max_measurement)
                            span = 0.5 * (c_mf.max_measurement - c_mf.min_measurement)
                            c_mf.target_measurement = mid + sex_dir * span
                        if "muscularity" in cmap:
                            c_mu = cmap["muscularity"]
                            c_mu.is_active = True
                            c_mu.target_measurement = c_mu.min_measurement + musc_frac * (c_mu.max_measurement - c_mu.min_measurement)
                        if "fat" in cmap:
                            c_fat = cmap["fat"]
                            c_fat.is_active = True
                            f_mid = 0.5 * (c_fat.min_measurement + c_fat.max_measurement)
                            f_span = 0.5 * (c_fat.max_measurement - c_fat.min_measurement)
                            c_fat.target_measurement = f_mid + fat_dir * f_span
                        if "height" in cmap:
                            cmap["height"].is_active = True
                            cmap["height"].target_measurement = max(
                                float(cmap["height"].min_measurement),
                                min(float(cmap["height"].max_measurement), float(height_cm)),
                            )
                        sub.set_body_constraints(mh, list(cmap.values()))
                        sub.commit_body_state(mh)

                        fitted = {
                            str(c.name).lower().replace(" ", "_"): c
                            for c in sub.get_body_constraints(mh, scale_measurement_ranges_with_height=True)
                        }
                        targets = dict(zip(
                            ("masculine/feminine", "muscularity", "chest", "waist", "hip", "thigh", "calf", "bicep"),
                            FOOTBALLER_CM[label],
                        ))
                        targets["height"] = height_cm
                        if label in LEAN:
                            targets["fat"] = LEAN[label]
                        for key in KEEP_FROM_PRESET:
                            targets[key] = float(fitted[key].target_measurement)
                        for key, constraint in fitted.items():
                            constraint.is_active = key in targets
                            if key in targets:
                                constraint.target_measurement = max(
                                    float(constraint.min_measurement),
                                    min(float(constraint.max_measurement), float(targets[key])),
                                )
                        sub.set_body_constraints(mh, list(fitted.values()))
                        sub.commit_body_state(mh)
                        report[f"{label}_cm"] = {
                            str(c.name).lower().replace(" ", "_"): round(float(c.target_measurement), 1)
                            for c in sub.get_body_constraints(mh, scale_measurement_ranges_with_height=True)
                        }

                        geo_params = unreal.MetaHumanGeometryExportParams()
                        geo_params.project_path = f"{pkg}/{label}_Geo"
                        geo_params.head_skeletal_mesh = False
                        geo_params.body_skeletal_mesh = True
                        geo_params.full_body_skeletal_mesh = True
                        geo_params.overwrite_existing_assets = True
                        unreal.MetaHumanCharacterExportBlueprintLibrary.export_geometry(mh, geo_params)

                        body_asset = f"{geo_params.project_path}/{name}_Body.{name}_Body"
                        out_fbx = OUT_DIR / f"mh_body_{label}_raw.fbx"
                        report[f"{label}_exported"] = export_skel_mesh_fbx(body_asset, out_fbx)

                        fullbody_asset = f"{geo_params.project_path}/{name}_FullBody.{name}_FullBody"
                        fullbody_path = fullbody_asset
                        if unreal.EditorAssetLibrary.load_asset(fullbody_asset) is None:
                            # Fallback: take the FullBody asset from the listing, normalised to /Game/...Name.Name form.
                            listed = [
                                str(a) for a in unreal.EditorAssetLibrary.list_assets(geo_params.project_path, recursive=True)
                                if str(a).split(".")[0].endswith("_FullBody")
                            ]
                            if listed:
                                base = listed[0].split(".")[0]
                                fullbody_path = base if base.startswith("/") else f"/Game/{base}"
                                if "." not in fullbody_path.rsplit("/", 1)[-1]:
                                    fullbody_path = f"{fullbody_path}.{fullbody_path.rsplit('/', 1)[-1]}"
                            report[f"{label}_fullbody_listed_path"] = fullbody_path
                        fullbody_fbx = OUT_DIR / f"mh_fullbody_{label}_raw.fbx"
                        report[f"{label}_fullbody_exported"] = export_skel_mesh_fbx(fullbody_path, fullbody_fbx)
                    except Exception as exc:
                        report[f"{label}_error"] = str(exc)
                    finally:
                        if sub.is_object_added_for_editing(mh):
                            sub.remove_object_to_edit(mh)

            for base_gender in ("male", "female"):
                bt2_fbx = OUT_DIR / f"mh_body_{base_gender}_bt2_raw.fbx"
                compat_fbx = OUT_DIR / f"mh_body_{base_gender}_raw.fbx"
                if bt2_fbx.exists():
                    shutil.copy2(bt2_fbx, compat_fbx)
                    report[f"{base_gender}_compat_copied"] = True

        report_path = OUT_DIR / "mh_export_report.json"
        report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        unreal.log("MH_EXPORT_REPORT: " + json.dumps(report))
    finally:
        try:
            unreal.SystemLibrary.execute_console_command(None, "QUIT_EDITOR")
        except Exception:
            pass


if __name__ == "__main__":
    main()
