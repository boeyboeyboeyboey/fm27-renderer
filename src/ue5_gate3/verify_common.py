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


FEATURE_PROPS = {
    "wear": "b_enable_live_match_wear",
    "clumps": "b_enable3d_turf_clumps",
    "debris": "b_enable_turf_debris",
    "crowds": "b_enable3d_crowds",
    "cutaway": "b_enable_roof_cutaway",
    "leds": "b_enable_reactive_le_ds",
    "sun": "b_use_physical_sun_position",
    "polish": "b_enable_motion_polish",
    "smoothing": "b_enable_temporal_pose_smoothing",
    "footik": "b_enable_foot_locking_ik",
    "lean": "b_enable_inertial_torso_lean",
    "headlook": "b_enable_head_ball_tracking",
    "stains": "b_enable_player_kit_stains",
    "sweat": "b_enable_player_sweat",
    "flutter": "b_enable_kit_flutter",
    "breath": "b_enable_cold_breath_vapor",
}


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
        try:
            setter = getattr(bridge, "set_editor_property", None)
            if callable(setter):
                setter(prop, False)
            else:
                setattr(bridge, prop, False)
        except Exception as exc:  # a wrong property name must show as a failed check
            ok = False
            _log(f"disable:{name} error={exc}")
        checks.check(f"disable:{name}", ok=ok, value=prop, expect="False")


def reseed(bridge, seed=1234):
    """Call bridge.reseed_effect_rngs(seed) when the bridge has it. Returns True if called."""
    fn = getattr(bridge, "reseed_effect_rngs", None)
    if callable(fn):
        fn(seed)
        return True
    return False


def free_memory():
    """Run UE garbage collection. Harnesses run inside one script call, so the world never ticks and GC never
    runs on its own: every stadium a harness loads stays resident until this is called (R2 OOM fix)."""
    if unreal is not None:
        unreal.SystemLibrary.collect_garbage()
