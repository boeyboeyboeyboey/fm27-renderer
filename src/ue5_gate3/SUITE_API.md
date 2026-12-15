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
  bridge property to False and reads it back; records `check("disable:<name>", ok=<read back False>)`.
- `FEATURE_PROPS`: feature name -> C++ UPROPERTY name on AFM27LiveBridgeActor: wear `bEnableLiveMatchWear`, clumps
  `bEnable3DTurfClumps`, debris `bEnableTurfDebris`, crowds `bEnable3DCrowds`, cutaway `bEnableRoofCutaway`, leds
  `bEnableReactiveLEDs`, sun `bUsePhysicalSunPosition` (default false, so disabling it only matters in phase3b, which
  turns it on), polish `bEnableMotionPolish`, smoothing `bEnableTemporalPoseSmoothing`, footik `bEnableFootLockingIK`,
  lean `bEnableInertialTorsoLean`, headlook `bEnableHeadBallTracking`, stains `bEnablePlayerKitStains`, sweat
  `bEnablePlayerSweat`, flutter `bEnableKitFlutter`, breath `bEnableColdBreathVapor`.
- `_resolve_prop(obj, cpp_name)`: the UE Python attribute name for a C++ property (exact match after dropping the bool
  `b` prefix, underscores and case), used because UE renames bools.
- `reseed(bridge, seed=1234)`: calls `bridge.reseed_effect_rngs(seed)` when the bridge has it.
- `run_block(n)`: True when stadium block `n` should run. Reads env `FM27_BLOCKS` (comma separated ints); unset or empty
  runs every block. `report_name()`: env `FM27_REPORT_NAME`, default `report.json`. See "Parts" below.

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
- Memory guard: while UE runs, the runner polls every 2 s and kills its own UE process tree when, for two polls in a
  row, UE's private commit exceeds 28 GB (healthy phase1 peak ~21 GB; the 14 Dec incident reached 35 GB), or system
  free commit is under 0.3 GB while the page-file drive (C:) has under 6.5 GB free. `ue-finished` then fails with the
  reason. `ue_memory.txt` records the peak UE commit and minimum free commit (or the kill reason). UE is also killed
  if the runner itself raises or is interrupted.
- Parts: each stadium load keeps about 4 GB of process commit that garbage collection cannot free (render/RHI data that
  seems to need engine ticks, and the harnesses never tick). A fresh UE process sits at ~8 GB after its first load, so
  phase3a (6 loads, ~28-32 GB) and phase3b (5 loads) would hit the 28 GB cap. `PHASE_PARTS` in the runner splits them:
  phase3a `["1,2,3", "4,5,6"]`, phase3b `["1,2", "3,4,5"]`. The harness numbers each stadium block (one `load_stadium`
  plus the captures after it) and wraps it in `if run_block(k):`. For each part the runner restarts the streamer and runs
  UE with `FM27_BLOCKS=<part>` and `FM27_REPORT_NAME=report_part<i>.json`; per-part files are `verify_part<i>.log`,
  `ue_stdout_part<i>.log`, `ue_memory_part<i>.txt`, `ue_memory_timeline_part<i>.csv`, `streamer_part<i>.log`. Then it
  writes `verify.log` and `ue_memory.txt` (part files one after another under `=== part i ===` headers) and
  `report.json`: `checks` concatenated, `checks_*` counters summed, dict keys (`captures`, `stadium_stats`) merged with
  later parts winning, other keys from the last part, plus `parts` (blocks, report file, exit code, `checks_failed`).
  Grading, pixel checks and golden compare then run once on the run directory, so a Traceback, `CHECKS FAILED`, memory
  kill or timeout in any part fails the phase. A block must not rely on state from an earlier block: whatever it
  inherits in a full run (wind, colours, moods, board event, ...) is set again at its start, and `reseed()` runs once
  its state is set. In-UE checks that read another block's capture must sit inside that block's `run_block`.
- Harnesses call `verify_common.free_memory()` (UE garbage collection) before every stadium load, and multi-stadium
  harnesses (phase1, 2, 3a, 3b, 3c) also call it right after each switch so the old stadium is collected.

## Advisory checks and A/B gates

Some image checks report `ok=True` with the real verdict in `value["would_pass"]`, because their pictures cannot
isolate the feature. Set the env var to make them gate:

- `FM27_ENFORCE_WEAR_VISIBLE=1`: phase2 `wear-worn-vs-fresh` (75-minute wear is not yet visible from the gantry).
- `FM27_ENFORCE_NIGHT_DARK=1`: phase4b `night:darker_than_day`.
- `FM27_ENFORCE_HEAD_LEAN_PIXELS=1`: phase4a `ab:head_lean_raw_vs_polish` at MAD 18.1. Raw and polish captures are
  different live frames, so the MAD tracks motion, not polish (polish-off control r3polishoff 40.71, polish-on r3ab3
  5.07). The telemetry gates catch polish off instead.
- `FM27_ENFORCE_BOOTS_PIXELS=1`: phase4a `ab:boots_raw_vs_polish` at MAD 13.5. Polish-off control r3polishoff still
  scored 27.34 (healthy 25.2-41.5; r3full 9.45), so the pair is not one pose with polish toggled.

Phase4a section 4b replays the same 150 recorded live slots with `bLegacyFootLockForTest` false (R3) and true
(pre-R3 foot-lock) and stores `report["motion_ab"]`. Gates: R3 no worse on knee-onset mean, release gap mean and max,
stance sole error (<= 1.0 cm and <= legacy + 0.75 cm), slip reduction (>= legacy - 3 %) and locked % (within 0.5).
Release-step excess (rendered minus raw foot step after a release) is reported only; read its max.
