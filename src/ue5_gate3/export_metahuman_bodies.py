"""Export UE 5.8 MetaHuman base/male/female body FBXs for Stage B3 Blender kit sculpting.

Run via UnrealEditor-Cmd.exe against a temporary project with MetaHumanCharacter enabled:
  UnrealEditor-Cmd.exe "<scratch>/MHExport.uproject" -ExecutePythonScript="E:/Projects/fm27-renderer/src/ue5_gate3/export_metahuman_bodies.py" -unattended -nop4 -nosplash -dx11
(-run=pythonscript does not run this script; see wiki/log.md 2026-12-02 update.
-NullRHI asserts MeshObject in SkinnedMeshComponent.cpp:4987, so a real RHI such as -dx11 is required.)
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import unreal

OUT_DIR = Path(r"E:\Projects\fm27-renderer\downloads\stage_b_assets")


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
                # label, sex_dir, height_cm, shoulder_cm, chest_cm, waist_cm, hip_cm, musc_frac, fat_dir
                ("male_bt0", -0.80, 180.0, 41.0, 91.0, 72.0, 90.0, 0.48, -0.45),
                ("male_bt1", -0.80, 180.0, 43.0, 96.0, 75.5, 93.5, 0.62, -0.25),
                ("male_bt2", -0.80, 180.0, 45.0, 101.0, 79.0, 97.0, 0.72, -0.05),
                ("male_bt3", -0.80, 180.0, 48.0, 108.0, 84.0, 102.0, 0.88, 0.10),
                ("male_bt4", -0.80, 180.0, 50.0, 115.0, 92.0, 108.0, 0.78, 0.45),
                ("female_bt0", 0.80, 168.0, 35.5, 81.0, 61.0, 88.0, 0.42, -0.40),
                ("female_bt1", 0.80, 168.0, 37.2, 84.0, 63.5, 92.0, 0.52, -0.20),
                ("female_bt2", 0.80, 168.0, 39.0, 87.5, 66.5, 96.0, 0.60, 0.00),
                ("female_bt3", 0.80, 168.0, 41.2, 92.0, 70.5, 101.0, 0.74, 0.15),
                ("female_bt4", 0.80, 168.0, 43.0, 98.0, 77.0, 108.0, 0.64, 0.45),
            )
            for label, sex_dir, height_cm, shoulder_cm, chest_cm, waist_cm, hip_cm, musc_frac, fat_dir in presets:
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
                        constraints = sub.get_body_constraints(mh, scale_measurement_ranges_with_height=False)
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
                        for k, val in (
                            ("height", height_cm),
                            ("across_shoulder", shoulder_cm),
                            ("chest", chest_cm),
                            ("waist", waist_cm),
                            ("hip", hip_cm),
                        ):
                            if k in cmap:
                                cmap[k].is_active = True
                                cmap[k].target_measurement = max(
                                    float(cmap[k].min_measurement),
                                    min(float(cmap[k].max_measurement), float(val)),
                                )
                        sub.set_body_constraints(mh, list(cmap.values()))
                        sub.commit_body_state(mh)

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
