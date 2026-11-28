# Drop-In 3D Stadiums (`stadiums/`)

Place custom `.glb` / `.gltf` 3D stadiums here for automatic runtime loading in Unreal Engine (`Map_Gate3_Live`), or drop Unity `.bundle` stadium files into `stadiums/bundles/` for future conversion.

## Lookup order in UE5 (`FM27LiveBridge`)

1. `stadiums/config.json` (optional map of FM27 `HomeTeamId` string or `"default"` -> relative folder or `.glb` path).
2. `stadiums/<HomeTeamId>/stadium.glb` (plus optional `stadiums/<HomeTeamId>/stadium.json`).
3. `stadiums/default/stadium.glb` (plus optional `stadiums/default/stadium.json`).
4. Built-in default UE5 modular stadium bowl (`DefaultStadiumRoot`).

## Optional `stadium.json` schema

```json
{
  "file": "stadium.glb",
  "offset_cm": [0.0, 0.0, 0.0],
  "rotation_deg": [0.0, 0.0, 0.0],
  "scale": 1.0,
  "hide_default_stadium": true,
  "hide_default_pitch": false,
  "hide_default_goals": false
}
```

## Notes for BassyBoy FM27/FM26 `.bundle` stadium packs

- BassyBoy's stadium megapacks ship as Unity AssetBundles (`.bundle`) managed with tools like `BassyStadiumTools`.
- UE5 cannot load `.bundle` files directly; place any standalone `.bundle` stadium file you want to convert inside `stadiums/bundles/`.
- Press `R` in UE5 PIE to hot-reload drop-in `.glb` stadiums without restarting.
