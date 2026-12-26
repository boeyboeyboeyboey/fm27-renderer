# Drop-In 3D Stadiums (`stadiums/`)

Place custom `.glb` or `.gltf` stadiums here for automatic runtime loading in Unreal Engine (`Map_Gate3_Live`). Keep local Unity `.bundle` inputs in `stadiums/bundles/` or select the original member in the pack ZIP.

## Lookup order in UE5 (`FM27LiveBridge`)

1. `stadiums/config.json` (optional map of FM27 `HomeTeamId` string or `"default"` -> relative folder or `.glb` path).
2. `stadiums/<StadiumId>/stadium.glb` (plus optional `stadiums/<StadiumId>/stadium.json`).
3. `stadiums/<HomeTeamId>/stadium.glb` (plus optional `stadiums/<HomeTeamId>/stadium.json`).
4. `stadiums/default/stadium.glb` (plus optional `stadiums/default/stadium.json`).
5. Built-in default UE5 modular stadium bowl (`DefaultStadiumRoot`).

## Optional `stadium.json` schema

```json
{
  "file": "stadium.glb",
  "offset_cm": [0.0, 0.0, 0.0],
  "rotation_deg": [0.0, 0.0, 0.0],
  "scale": 1.0,
  "hide_default_stadium": true,
  "hide_default_pitch": false,
  "hide_default_goals": false,
  "reverse_tangents": false,
  "broadcast_distance_offset_cm": 0,
  "broadcast_height_offset_cm": 0,
  "roof_cutaway_y_cm": -3350,
  "roof_cutaway_min_z_cm": 1150
}
```

`roof_cutaway_y_cm` and `roof_cutaway_min_z_cm` are optional Phase 3C South TV-gantry roof cutaway hints emitted automatically by `stadium_pack_checks.py` and `stadium_to_glb.py` when a low or overhanging South roof blocks the broadcast sightline (omitted when the UE defaults `-3350` / `1150` suffice). Pass `--no-phase3-hints` to `stadium_to_glb.py` to skip hint analysis. To audit or refresh `roof_cutaway_*` hints across an existing converted library offline, run `python src/fm27_to_ue5/refresh_stadiums_phase3.py --write-hints`.

`pitch_day_shade` is optional: the share of the pitch (0 to 1) that the stadium shades under the Day Clear sun. The same two scripts write it when it is at least 0.55, and the bridge then brightens clear-day exposure by up to 0.75 stop (full at 0.8). Evening, night and other weathers ignore it.

`roof_closed` and `indoor_lighting` are optional and written by the same scripts from how much sky the centre spot sees. `roof_closed` (at most 5% open sky) keeps rain, snow, fog and wet grass out. `indoor_lighting` (also at most 20% counting glass as open) uses the floodlit look at any hour and in any weather. A ground whose roof is modelled open gets neither.

`native_pitch_half_extents_cm` can shrink the visible native turf for a stadium that supplies opaque surrounding ground. It takes two numbers in `[X, Y]` order, measured in centimetres from midfield. Volos uses `[5720, 3790]`. An omitted or invalid setting keeps the full native footprint. The collider and goals stay in place.

## Convert OFI Crete from the BassyBoy pack

Run from the project root with UnityPy installed in `downloads/.unitypy/`.

```powershell
& '.\downloads\.unitypy\Scripts\python.exe' src/fm27_to_ue5/stadium_to_glb.py `
  'downloads/FM27 3D Stadium and Environment Megapack V4.0 - Public.zip' `
  --member 'BepInEx/plugins/CustomStadium/GREEK LEAGUES/oficrete.bundle' `
  --output-dir stadiums/687597 --center-on st081_pitch_0 `
  --exclude-mesh st081_pitch_0 --exclude-mesh st081_pitch_1 `
  --broadcast-distance-offset-cm -1500 --broadcast-height-offset-cm 950 --no-phase3-hints
python src/fm27_to_ue5/refresh_stadiums_phase3.py --only 687597 --write-hints
```

The second command measures the roof, shade and daylight settings, finds the floodlights and needs the system Python with NumPy. The batch converter below does both steps itself, except for the floodlights.

Floodlights shine only at grounds with a `lamps.json`. After a batch conversion, or to search again, run:

```powershell
$env:PYTHONPATH = 'src'; python -m fm27_to_ue5.stadium_lamps <StadiumId>
```

It finds lamps by their shape, so look at a new ground at night once. Materials that only look like lamps go into `NOT_LAMPS` in `src/fm27_to_ue5/stadium_lamps.py`.

The command reads the selected archive member. It centers the stands on the bundled field and keeps the UE pitch and goals. The converter sets `reverse_tangents` for OFI Crete so Unreal lights its authored normal maps in the correct direction. Team ID `687597` comes from `BepInEx/plugins/StadiumInjection/team_mappings.txt:420` in the pack.

The camera offsets move Broadcast TV 15 m closer to the field and 9.5 m higher at OFI Crete to clear the near stand. They apply on top of the player's camera adjustments.

Press `R` in UE5 PIE to reload the current home team's stadium. Converted team folders are local and gitignored.

## Scoreboards (`<StadiumId>/board/`)

Stadiums whose model has its own screen show the live score and clock on it, in that club's layout. The batch converter writes the art at the end of each run. To write it by hand, or after editing a layout, run from the project root:

```powershell
$env:PYTHONPATH = 'src'; python -m fm27_to_ue5.stadium_boards bake
```

Layouts are in `src/fm27_to_ue5/board_specs/` (one JSON file per ground, format in `FORMAT.md`). `screens.json` there holds each screen's measured position; after converting a new stadium, measure again with `python -m fm27_to_ue5.stadium_screens <StadiumId>`. Club crests are read from your own FM logo pack and are not part of this repository. Without a crest, a plain shield in the club's colour is drawn.

## Convert the stadium pack in batches

Run from the project root with the system Python that has NumPy. The batch command uses `downloads/.unitypy/Scripts/python.exe` for each Unity bundle export.

```powershell
python src/fm27_to_ue5/stadium_pack_batch.py --catalog-only
python src/fm27_to_ue5/stadium_pack_batch.py --limit 8 --compress
```

The catalog records unambiguous home-team mappings and the reasons other entries could not be assigned. Each batch checks the native pitch alignment and broadcast sightlines before installing a GLB and spec in `stadiums/<HomeTeamId>/`. `--compress` applies lossless NTFS compression to newly generated GLBs.

Run the same command again to continue with the next pending stadiums. Use `--team <id>` to restrict the run to a mapped team. Add `--retry-failed` to include previous failures after a converter fix. The batch preserves existing team directories.

When the project volume reaches its free-space reserve, `--spill-dir <path>` lets the batch store new pairs on a second Windows volume. The UE team paths stay under `stadiums/` through directory junctions. Keep the second folder in place and pass the same path when resuming. The batch records its physical and logical output paths.

`recordings/ue5/stadium_rollout/progress.json` records the member and team status. Check `reports/` and `logs/` in that directory for the geometry checks and exact failure details.
