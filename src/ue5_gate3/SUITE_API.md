# Broadcast verify suite: API contract

Shared contract for the UE-side harness helpers, the outside-UE image checks, and the suite runner.
UE's embedded Python has no numpy or PIL, so pixel checks and golden diffs run outside UE in system Python.

## Inside UE: `src/ue5_gate3/verify_common.py` (stdlib only)

- `Checks()`: collects named pass/fail checks.
  - `check(name, ok, value=None, expect="")` appends `{"name", "ok", "value", "expect"}` and logs one line
    `CHECK PASS|FAIL <name> value=<value> expect=<expect>` via `unreal.log` (or `print` outside UE).
  - `failed()` returns the failed items.
  - `finish(report, report_path)`: writes `report["checks"]`, `report["checks_failed"]`, saves the JSON, then raises
    `RuntimeError("CHECKS FAILED: <names>")` if any check failed.
- `require(cond, msg)`: raises `RuntimeError(msg)` when `cond` is false (setup preconditions such as frames applied).
- `disabled_features()`: set of names from env `FM27_DISABLE_FEATURES` (comma separated).
- `apply_disabled_features(bridge, checks)`: for each name in `disabled_features()` that is in `FEATURE_PROPS`, sets the
  bridge property to False; records `check("disable:<name>", ok=<set succeeded>)`.
- `FEATURE_PROPS`: feature name -> bridge editor-property name (snake_case of the C++ UPROPERTY):
  wear `b_enable_live_match_wear`, clumps `b_enable3d_turf_clumps`, debris `b_enable_turf_debris`,
  crowds `b_enable3d_crowds`, cutaway `b_enable_roof_cutaway`, leds `b_enable_reactive_le_ds`,
  sun `b_use_physical_sun_position`, polish `b_enable_motion_polish`, smoothing `b_enable_temporal_pose_smoothing`,
  footik `b_enable_foot_locking_ik`, lean `b_enable_inertial_torso_lean`, headlook `b_enable_head_ball_tracking`,
  stains `b_enable_player_kit_stains`, sweat `b_enable_player_sweat`, flutter `b_enable_kit_flutter`,
  breath `b_enable_cold_breath_vapor`.
  (Names are best guesses at UE's conversion; a wrong name shows up as a failed `disable:<name>` check.)
- `reseed(bridge, seed=1234)`: calls `bridge.reseed_effect_rngs(seed)` when the bridge has it.

## Outside UE: `src/ue5_gate3/broadcast_checks/` (numpy + PIL)

`__init__.py` helpers (all images float32 RGB 0..255, shape HxWx3; rects are fractions `(x0, y0, x1, y1)` in 0..1):
- `load_png(path)`, `crop(img, rect)`, `luma(img)` (Rec.709), `mean_rgb(img, rect=None)`,
  `mean_hsv(img, rect=None)` (h in degrees 0..360, s and v 0..1),
  `mad(a, b, rect=None)` mean absolute difference over RGB,
  `frac_changed(a, b, thresh=24, rect=None)` fraction of pixels whose max channel diff > thresh.
- `check(name, ok, value=None, expect="")` -> dict, same shape as the UE side.
- `golden_record(run_dir, golden_dir)`: copies every `*.png` in run_dir to golden_dir.
- `golden_compare(run_dir, golden_dir, mad_max, frac_max, frac_thresh=24)`: one check per png present in both
  (`golden:<file>`), ok when `mad <= mad_max and frac_changed <= frac_max`; value `{"mad", "frac"}`; pngs missing on
  either side become failed checks `golden-missing:<file>`.
- `run_phase_checks(phase, run_dir)`: imports `broadcast_checks.<phase>` if that module exists and returns
  `module.run(run_dir, report_dict)` (a list of check dicts); returns `[]` when there is no module.

Per-phase modules `broadcast_checks/phase1.py` ... `phase4b.py` each define `run(run_dir, report) -> list[dict]`.

## Runner: `src/ue5_gate3/run_broadcast_suite.py` (system Python)

`python src/ue5_gate3/run_broadcast_suite.py --tag <tag> [--phases phase1,phase2,...] [--golden record|compare|off]
[--golden-name baseline] [--hold-frame 496] [--live-phases phase4a] [--disable-features a,b] [--mad-max 2.6]
[--frac-max 0.03] [--timeout-min 25]`

Per phase: start `replay_streamer.py` (held frame unless the phase is in `--live-phases`), run the harness in
`UnrealEditor-Cmd.exe ... -ExecutePythonScript=<harness> -dx12 -unattended -nosplash -nopause -NoSound -abslog=<log>`
with env `FM27_<PHASE>_TAG=<tag>`, stop the streamer, then grade:
log has no `Traceback` and no `CHECKS FAILED`; `report.json` exists with `checks_failed == 0`; image checks pass;
golden compare passes (or golden recorded). Writes `recordings/ue5/suite/<tag>/summary.json` and `summary.md`;
exit code 1 when any phase fails.

- Goldens are skipped for `--live-phases` (live frames are timing-dependent); their telemetry checks still gate.
- Default `--mad-max 2.6` / `--frac-max 0.03` sit just above the measured run-to-run noise (r2noise: worst MAD 2.05 on
  the phase3a crowd celebration close-up, worst changed fraction 0.020 on phase2b rain shots).
- Memory guard: while UE runs, the runner polls commit headroom (free commit plus page-file drive free space minus
  5 GB) every 2 s and kills its own UE process when it stays below 1.5 GB for two polls (`ue-finished` fails with
  "killed by memory guard"). `ue_memory.txt` in the phase output records the minimum free commit and headroom.
- Harnesses call `verify_common.free_memory()` (UE garbage collection) before and after every stadium switch.
