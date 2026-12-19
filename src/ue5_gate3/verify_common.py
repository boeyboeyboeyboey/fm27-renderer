"""Shared helpers for the UE-side broadcast verify harnesses.

Stdlib only. Runs inside UE's embedded Python (where `unreal` exists) and in
system Python (where `unreal` is missing and log lines go to print).
Contract: src/ue5_gate3/SUITE_API.md, section "Inside UE".
"""

import json
import os

try:
    import unreal

    def _log(msg):
        unreal.log(msg)
except ImportError:
    unreal = None

    def _log(msg):
        print(msg)


# C++ UPROPERTY names on AFM27LiveBridgeActor. UE Python renames bools (drops the b prefix, splits words), and the
# first R2 map used guessed snake_case names that did not exist, so nothing was disabled (r2mut, 15 Dec 2026).
# _resolve_prop() now finds the real Python name on the live object and the check reads the value back.
FEATURE_PROPS = {
    "wear": "bEnableLiveMatchWear",
    "clumps": "bEnable3DTurfClumps",
    "debris": "bEnableTurfDebris",
    "crowds": "bEnable3DCrowds",
    "cutaway": "bEnableRoofCutaway",
    "leds": "bEnableReactiveLEDs",
    "sun": "bUsePhysicalSunPosition",
    "polish": "bEnableMotionPolish",
    "smoothing": "bEnableTemporalPoseSmoothing",
    "footik": "bEnableFootLockingIK",
    "lean": "bEnableInertialTorsoLean",
    "headlook": "bEnableHeadBallTracking",
    "stains": "bEnablePlayerKitStains",
    "sweat": "bEnablePlayerSweat",
    "flutter": "bEnableKitFlutter",
    "breath": "bEnableColdBreathVapor",
}


def _norm(name):
    return name.replace("_", "").lower()


def _resolve_prop(obj, cpp_name):
    """Python attribute name on obj for a C++ UPROPERTY name, or the C++ name when no attribute matches."""
    key = cpp_name[1:] if len(cpp_name) > 1 and cpp_name[0] == "b" and cpp_name[1].isupper() else cpp_name
    wanted = {_norm(key), _norm(cpp_name)}
    for attr in dir(obj):
        if not attr.startswith("__") and _norm(attr) in wanted:
            return attr
    return cpp_name


class Checks:
    """Collects named pass/fail checks for one harness run."""

    def __init__(self):
        self._items = []

    def check(self, name, ok, value=None, expect=""):
        ok = bool(ok)
        self._items.append({"name": name, "ok": ok, "value": value, "expect": expect})
        status = "PASS" if ok else "FAIL"
        _log(f"CHECK {status} {name} value={value} expect={expect}")
        return ok

    def failed(self):
        return [c for c in self._items if not c["ok"]]

    def finish(self, report, report_path):
        """Write the report JSON, then raise if any check failed.

        The file is written before the raise so a failing run still leaves a report.
        """
        failed = self.failed()
        report["checks"] = list(self._items)
        report["checks_failed"] = len(failed)
        parent = os.path.dirname(report_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, default=str)
        if failed:
            names = ", ".join(c["name"] for c in failed)
            raise RuntimeError(f"CHECKS FAILED: {names}")


def require(cond, msg):
    """Raise RuntimeError(msg) when a setup precondition is false."""
    if not cond:
        raise RuntimeError(msg)


def disabled_features():
    """Feature names from env FM27_DISABLE_FEATURES (comma separated)."""
    raw = os.environ.get("FM27_DISABLE_FEATURES", "")
    return {part.strip() for part in raw.split(",") if part.strip()}


def apply_disabled_features(bridge, checks):
    """Turn off each disabled feature's bridge property and record one check per feature."""
    for name in sorted(disabled_features()):
        prop = FEATURE_PROPS.get(name)
        if prop is None:
            continue
        ok = True
        attr = _resolve_prop(bridge, prop)
        try:
            bridge.set_editor_property(attr, False)
            ok = bridge.get_editor_property(attr) is False
        except Exception as exc:  # a wrong property name must show as a failed check
            ok = False
            _log(f"disable:{name} error={exc}")
        checks.check(f"disable:{name}", ok=ok, value=f"{prop} -> {attr}", expect="property read back False")


def reseed(bridge, seed=1234):
    """Call bridge.reseed_effect_rngs(seed) when the bridge has it, then reset the crowd, LED and precipitation clocks
    (reset_anim_clocks_for_test): they advance once per poll and wait loops poll a wall-clock-dependent number of
    times. Returns True if the RNG reseed was called."""
    clocks = getattr(bridge, "reset_anim_clocks_for_test", None)
    if callable(clocks):
        clocks(30.0)
    fn = getattr(bridge, "reseed_effect_rngs", None)
    if callable(fn):
        fn(seed)
        return True
    return False


def free_memory():
    """Run a full UE garbage collection now. Harnesses run inside one script call, so the world never ticks and GC
    never runs on its own. SystemLibrary.collect_garbage() only requests a GC for the next tick, so it freed nothing
    here (R3 memory probes: Texture2D 182 -> 534 -> 863 over two stadium loads). The `obj gc` console command collects
    synchronously and returned object counts to baseline after a stadium unload."""
    if unreal is not None:
        world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
        unreal.SystemLibrary.execute_console_command(world, "obj gc")


def finish_realface_eyes(checks):
    """Wait until the face-pack eyeball can be drawn; call once, before the first capture. UE finishes a mesh and a
    material over later engine frames, and a harness that runs inside one script call never reaches one, so face-pack
    players were captured with empty eye sockets (look/h0 to hs4, 16 and 17 Dec 2026). Reading the bounds finishes the
    mesh and get_statistics() compiles the material; both block until done."""
    mesh = unreal.EditorAssetLibrary.load_asset("/Game/Gate3/Characters/SM_FM27_RealFaceEye")
    radius = mesh.get_bounds().sphere_radius if mesh else 0.0
    checks.check("eyes:mesh", radius > 0.0, value=round(radius, 3), expect="bounds radius > 0")
    material = unreal.EditorAssetLibrary.load_asset("/Game/Gate3/Materials/M_Gate3_RealFaceEye")
    count = unreal.MaterialEditingLibrary.get_statistics(material).num_pixel_shader_instructions if material else 0
    checks.check("eyes:material", count > 0, value=count, expect="compiled, pixel instructions > 0")


def run_block(n):
    """True when stadium block n should run. Env FM27_BLOCKS is a comma separated list of block numbers; unset or empty
    runs every block. The runner uses it to split a multi-stadium phase over several UE processes (SUITE_API.md,
    "Parts"): each stadium load keeps about 4 GB of commit that GC cannot free, so one process cannot load them all."""
    raw = os.environ.get("FM27_BLOCKS", "").strip()
    if not raw:
        return True
    wanted = {int(part) for part in raw.split(",") if part.strip()}
    return int(n) in wanted


def report_name():
    """File name for the harness report: env FM27_REPORT_NAME, default report.json (parts write report_part<i>.json)."""
    return os.environ.get("FM27_REPORT_NAME", "").strip() or "report.json"
