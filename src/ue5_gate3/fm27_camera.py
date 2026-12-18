"""FM27 recorded camera -> UE camera for the offline renderer (pure Python, no numpy: it must import inside Unreal's Python).

Input: recordings/clip_<ts>.camera.bin, written by the game plugin per F9 clip (src/FM27Gate1Probe/MatchClipRecorder.cs,
OnCinemachineLateUpdate): one record per rendered FM27 frame (about 60 Hz or more) with the Unity camera pose and vertical FOV.

Unity -> UE conversion mirrors the live bridge ("FM27 Live" camera mode, CameraMode 1) exactly:
  position  UE cm = (Unity z, Unity x, Unity y) * 100        FM27Retargeter.cpp:133-139 (UnityPosToUE5Cm), used for the camera
                                                              at FM27LiveBridgeActor_Camera.cpp:120
  rotation  UE quat (x, y, z, w) = (qz, qx, qy, qw), normalised   FM27Retargeter.cpp:141-148 (UnityQuatToUE5), Camera.cpp:121
  FOV       vertical FOV clamped to 10..100 deg, focal = SensorH / (2 tan(vfov / 2)) clamped to 8..300 mm  Camera.cpp:125-129
            on the CineCamera filmback 36 x 20.25 mm (FM27LiveBridgeActor.cpp:557-561, bConstrainAspectRatio = false), so the UE
            horizontal FOV is 2 atan(36 / (2 focal)). Vertical FOV is exact for a 16:9 render whatever aspect the game ran at.
  Entities (players, ball) use the same two functions (Retargeter.cpp:344-345, Actor.cpp:1512), so camera and players share
  one space. The bridge then smooths and foot-locks the players (Retargeter.cpp:470+), which can lag the raw camera by a frame.

Time mapping (the design decision). The camera file's matchTime is the animation's current data frame time. It steps when a new
data frame arrives (about 22.5 Hz) and is constant in between, so it cannot be used as a continuous clock. The renderer asks for
the camera at clip time t (cuts removed, render_footage.clip_timeline), which is a continuous match time m. We therefore build, per
unbroken stretch of match time, the arrival points (unityTime where matchTime changed, matchTime), smooth the arrival times with a
local linear fit (an arrival is only seen at the next rendered frame, so raw arrival times jitter by up to one frame and would make
the camera speed wobble by +-35%), and read the Unity time u(m) by linear interpolation. The camera pose is then interpolated
between the recorded samples at u(m) + display_delay_s (lerp position and FOV, slerp rotation on the shortest path).
Assumption: FM27 shows the pose of the data frame it has just received at the moment matchTime changes, so display_delay_s = 0.
If FM27 instead interpolates one frame behind, the right value is one data interval (about 0.044 s). That is a free parameter
to calibrate against a real recording (see the module tests' notes); wrong by at most one data interval of camera motion.
Match-time cuts (gap above 0.25 s or a backwards step, e.g. replays) split the arrival points into separate segments; the clip's
own cuts (same rule as render_footage) are paired with camera segments in order, so a replay that repeats earlier match time uses
the later camera segment, not the original. Camera cuts (jump in position, rotation or FOV, or a time hitch) are never blended:
the pose is held up to the cut and then switches, and the frame where it switches reports is_cut = True.
"""

from __future__ import annotations

import bisect
import math
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

MAGIC = b"FM27CAM1"
VERSION = 1
HEADER_FMT = "<8siiii"  # magic, version, screen width, screen height, record size
HEADER_BYTES = struct.calcsize(HEADER_FMT)  # 24
RECORD_FMT = "<ddfiB3x3f4f4f"  # wall s, unity time, match time, frame count, source, pos xyz, rot xyzw, vfov, near, far, aspect
RECORD_BYTES = struct.calcsize(RECORD_FMT)  # 72

# Mirrors of the C++ constants (see module docstring for file:line).
SENSOR_W_MM = 36.0
SENSOR_H_MM = 20.25
VFOV_CLAMP_DEG = (10.0, 100.0)
FOCAL_CLAMP_MM = (8.0, 300.0)

CUT_S = 0.25  # match-time gap above this, or not increasing, is a hard cut (same as render_footage.CUT_S)


# ---------------------------------------------------------------- file parsing

@dataclass(frozen=True)
class CameraSample:
    wall_s: float
    unity_time: float
    match_time: float  # NaN when FM27 had no animation frame
    frame: int
    source: int  # 0 Cinemachine output camera, 1 fallback
    pos: tuple  # Unity world (x, y, z), metres
    rot: tuple  # Unity quaternion (x, y, z, w)
    vfov_deg: float
    near: float
    far: float
    aspect: float


@dataclass(frozen=True)
class CameraFile:
    width: int
    height: int
    samples: list


def parse_camera_bytes(data: bytes) -> CameraFile:
    if len(data) < HEADER_BYTES:
        raise ValueError("camera file shorter than its 24 byte header")
    magic, version, width, height, rec = struct.unpack_from(HEADER_FMT, data, 0)
    if magic != MAGIC:
        raise ValueError(f"bad camera file magic {magic!r}")
    if version != VERSION:
        raise ValueError(f"unsupported camera file version {version}")
    if rec != RECORD_BYTES:
        raise ValueError(f"camera record size {rec}, expected {RECORD_BYTES}")
    n = (len(data) - HEADER_BYTES) // RECORD_BYTES  # a torn last record (game closed mid-write) is dropped
    samples = []
    for off in range(HEADER_BYTES, HEADER_BYTES + n * RECORD_BYTES, RECORD_BYTES):
        r = struct.unpack_from(RECORD_FMT, data, off)
        samples.append(CameraSample(r[0], r[1], r[2], r[3], r[4], tuple(r[5:8]), tuple(r[8:12]),
                                    r[12], r[13], r[14], r[15]))
    return CameraFile(width, height, samples)


def load_camera(path) -> CameraFile:
    return parse_camera_bytes(Path(path).read_bytes())


def pack_camera_bytes(width: int, height: int, samples: Iterable[CameraSample]) -> bytes:
    """Inverse of parse_camera_bytes (used by the tests to build synthetic recordings)."""
    out = [struct.pack(HEADER_FMT, MAGIC, VERSION, width, height, RECORD_BYTES)]
    for s in samples:
        out.append(struct.pack(RECORD_FMT, s.wall_s, s.unity_time, s.match_time, s.frame, s.source,
                               *s.pos, *s.rot, s.vfov_deg, s.near, s.far, s.aspect))
    return b"".join(out)


# ---------------------------------------------------------------- Unity -> UE math

def unity_pos_to_ue_cm(p) -> tuple:
    """FM27Retargeter.cpp:133-139."""
    return (p[2] * 100.0, p[0] * 100.0, p[1] * 100.0)


def unity_quat_to_ue(q) -> tuple:
    """FM27Retargeter.cpp:141-148. Returns (x, y, z, w), normalised. A cyclic axis permutation has determinant +1, so no sign flips."""
    x, y, z, w = q[2], q[0], q[1], q[3]
    n = math.sqrt(x * x + y * y + z * z + w * w)
    if n < 1e-12:
        return (0.0, 0.0, 0.0, 1.0)
    return (x / n, y / n, z / n, w / n)


def vfov_to_ue_camera(vfov_deg: float, sensor_w: float = SENSOR_W_MM, sensor_h: float = SENSOR_H_MM):
    """FM27LiveBridgeActor_Camera.cpp:125-129. Returns (clamped vertical FOV deg, focal mm, UE horizontal FOV deg)."""
    v = min(max(vfov_deg, VFOV_CLAMP_DEG[0]), VFOV_CLAMP_DEG[1])
    focal = sensor_h / (2.0 * math.tan(math.radians(v * 0.5)))
    focal = min(max(focal, FOCAL_CLAMP_MM[0]), FOCAL_CLAMP_MM[1])
    hfov = math.degrees(2.0 * math.atan(sensor_w / (2.0 * focal)))
    return v, focal, hfov


def _norm_axis(a: float) -> float:
    a = math.fmod(a, 360.0)
    if a > 180.0:
        a -= 360.0
    elif a < -180.0:
        a += 360.0
    return a


def ue_quat_to_rotator(q) -> tuple:
    """UE FQuat::Rotator(): returns (pitch, yaw, roll) degrees. Same formula as the engine, so SetActorRotation(FRotator) agrees
    with the bridge's SetActorLocationAndRotation(FQuat)."""
    x, y, z, w = q
    test = z * x - w * y
    yaw_y = 2.0 * (w * z + x * y)
    yaw_x = 1.0 - 2.0 * (y * y + z * z)
    r2d = 180.0 / math.pi
    if test < -0.4999995:
        yaw = math.atan2(yaw_y, yaw_x) * r2d
        return (-90.0, yaw, _norm_axis(-yaw - 2.0 * math.atan2(x, w) * r2d))
    if test > 0.4999995:
        yaw = math.atan2(yaw_y, yaw_x) * r2d
        return (90.0, yaw, _norm_axis(yaw - 2.0 * math.atan2(x, w) * r2d))
    pitch = math.asin(2.0 * test) * r2d
    yaw = math.atan2(yaw_y, yaw_x) * r2d
    roll = math.atan2(-2.0 * (w * x + y * z), 1.0 - 2.0 * (x * x + y * y)) * r2d
    return (pitch, yaw, roll)


def lerp3(a, b, f):
    return tuple(a[i] + (b[i] - a[i]) * f for i in range(3))


def slerp(a, b, f):
    """Quaternion slerp on the shortest path (b is negated when the dot product is negative)."""
    dot = a[0] * b[0] + a[1] * b[1] + a[2] * b[2] + a[3] * b[3]
    if dot < 0.0:
        b = (-b[0], -b[1], -b[2], -b[3])
        dot = -dot
    if dot > 0.9995:
        q = tuple(a[i] + (b[i] - a[i]) * f for i in range(4))
    else:
        th = math.acos(min(1.0, dot))
        s = math.sin(th)
        wa = math.sin((1.0 - f) * th) / s
        wb = math.sin(f * th) / s
        q = tuple(wa * a[i] + wb * b[i] for i in range(4))
    n = math.sqrt(sum(c * c for c in q))
    return tuple(c / n for c in q)


def _quat_angle_deg(a, b) -> float:
    dot = abs(a[0] * b[0] + a[1] * b[1] + a[2] * b[2] + a[3] * b[3])
    return math.degrees(2.0 * math.acos(min(1.0, dot)))


# ---------------------------------------------------------------- clip timeline

def clip_timeline(match_times: Sequence[float]) -> list:
    """Continuous clip time per data frame, cuts taking zero time. Same rule as render_footage.clip_timeline."""
    tp = [0.0]
    for i in range(1, len(match_times)):
        dt = float(match_times[i]) - float(match_times[i - 1])
        tp.append(tp[-1] + (0.0 if (dt > CUT_S or dt <= 0.0) else dt))
    return tp


# ---------------------------------------------------------------- match time -> unity time

class _Segment:
    """One unbroken stretch of match time: arrival points (match time, smoothed unity time)."""

    def __init__(self) -> None:
        self.m: list = []
        self.u_raw: list = []
        self.run: list = []  # run id per point (smoothing never crosses a run break)
        self.u: list = []


def _smooth_segment(seg: _Segment, half_window: int) -> None:
    n = len(seg.m)
    u = list(seg.u_raw)
    if half_window > 0:
        for i in range(n):
            lo, hi = max(0, i - half_window), min(n, i + half_window + 1)
            while lo < hi and seg.run[lo] != seg.run[i]:
                lo += 1
            while hi > lo and seg.run[hi - 1] != seg.run[i]:
                hi -= 1
            if hi - lo < 3:
                continue
            mm = seg.m[lo:hi]
            uu = seg.u_raw[lo:hi]
            mbar = sum(mm) / len(mm)
            ubar = sum(uu) / len(uu)
            sxx = sum((x - mbar) ** 2 for x in mm)
            if sxx <= 0.0:
                continue
            slope = sum((x - mbar) * (y - ubar) for x, y in zip(mm, uu)) / sxx
            u[i] = ubar + slope * (seg.m[i] - mbar)
    for i in range(1, n):  # strictly increasing so u(m) is invertible
        if u[i] <= u[i - 1]:
            u[i] = u[i - 1] + 1e-6
    seg.u = u


def build_match_segments(samples: Sequence[CameraSample], cut_s: float = CUT_S, max_event_gap_s: float = 0.5,
                         smooth_half_window: int = 4) -> list:
    """Arrival points from the samples where matchTime changes. The first valid sample after the start or after a NaN gap is
    not an arrival (its true arrival time is unknown). A match-time step outside (0, cut_s] starts a new segment; a unity-time gap
    above max_event_gap_s between arrivals (pause, hitch) starts a new smoothing run inside the segment."""
    segs: list = []
    prev_m = None
    prev_u = None
    cur = None
    run_id = 0
    for s in samples:
        m = s.match_time
        if not math.isfinite(m):
            prev_m = None
            continue
        if prev_m is None:
            prev_m = m
            continue
        if m == prev_m:
            continue
        dm = m - prev_m
        if cur is None or dm <= 0.0 or dm > cut_s:
            cur = _Segment()
            segs.append(cur)
            run_id += 1
        elif prev_u is not None and s.unity_time - prev_u > max_event_gap_s:
            run_id += 1
        cur.m.append(float(m))
        cur.u_raw.append(float(s.unity_time))
        cur.run.append(run_id)
        prev_m = m
        prev_u = s.unity_time
    for seg in segs:
        _smooth_segment(seg, smooth_half_window)
    return segs


# ---------------------------------------------------------------- the track

@dataclass(frozen=True)
class CameraPose:
    location_cm: tuple  # UE (x, y, z), cm
    quat_xyzw: tuple  # UE quaternion
    rotator_deg: tuple  # UE (pitch, yaw, roll)
    hfov_deg: float  # UE horizontal FOV on the 36 x 20.25 mm filmback
    vfov_deg: float  # clamped vertical FOV (what the game showed)
    focal_mm: float
    is_cut: bool  # a hard cut lies between the previous queried time and this one
    valid: bool  # False when the clip match time has no camera coverage (pose is the nearest sample)
    clip_time: float
    match_time: float
    unity_time: float


class CameraTrack:
    """Camera pose at a render time. clip_match_times: per data frame match time of the clip (frames.bin), as in render_footage."""

    def __init__(self, samples: Sequence[CameraSample], clip_match_times: Sequence[float], display_delay_s: float = 0.0,
                 cut_s: float = CUT_S, max_event_gap_s: float = 0.5, smooth_half_window: int = 4,
                 cam_cut_pos_m: float = 3.0, cam_cut_rot_deg: float = 25.0, cam_cut_fov_deg: float = 15.0,
                 cam_cut_gap_s: float = 0.25, extrapolate_s: float = 0.1) -> None:
        samples = [s for s in samples if all(map(math.isfinite, (s.unity_time, *s.pos, *s.rot, s.vfov_deg)))]
        if len(samples) < 2:
            raise ValueError("need at least two finite camera samples")
        if len(clip_match_times) < 2:
            raise ValueError("need at least two clip data frames")
        self.display_delay_s = display_delay_s
        self.extrapolate_s = extrapolate_s
        self._cut_s = cut_s
        self._ut = [s.unity_time for s in samples]
        if any(self._ut[i + 1] < self._ut[i] for i in range(len(self._ut) - 1)):
            raise ValueError("camera unityTime is not non-decreasing")
        self._pos = [unity_pos_to_ue_cm(s.pos) for s in samples]
        self._quat = [unity_quat_to_ue(s.rot) for s in samples]
        self._vfov = [s.vfov_deg for s in samples]
        # camera cuts: step i -> i+1 is a hard cut
        self.camera_cut_after = []
        for i in range(len(samples) - 1):
            a, b = samples[i], samples[i + 1]
            d = math.dist(self._pos[i], self._pos[i + 1]) / 100.0
            self.camera_cut_after.append(
                d > cam_cut_pos_m
                or _quat_angle_deg(self._quat[i], self._quat[i + 1]) > cam_cut_rot_deg
                or abs(a.vfov_deg - b.vfov_deg) > cam_cut_fov_deg
                or (b.unity_time - a.unity_time) > cam_cut_gap_s
                or a.source != b.source)
        self._shot = [0]
        for c in self.camera_cut_after:
            self._shot.append(self._shot[-1] + (1 if c else 0))

        self.segments = build_match_segments(samples, cut_s, max_event_gap_s, smooth_half_window)
        self._mt = [float(x) for x in clip_match_times]
        self._tp = clip_timeline(self._mt)
        self.total_s = self._tp[-1]
        self._clip_seg = []  # clip segment id per data frame
        sid = 0
        for i in range(len(self._mt)):
            if i > 0 and (self._tp[i] == self._tp[i - 1]):
                sid += 1
            self._clip_seg.append(sid)
        self._assign = self._assign_segments(sid + 1)

    # -- pairing clip segments with camera segments, in order (replays repeat match time)
    def _assign_segments(self, n_clip_segs: int) -> list:
        ranges = []
        for k in range(n_clip_segs):
            idx = [i for i, s in enumerate(self._clip_seg) if s == k]
            ranges.append((min(self._mt[i] for i in idx), max(self._mt[i] for i in idx)))
        tol = self.extrapolate_s

        def overlaps(seg: _Segment, a: float, b: float) -> bool:
            return min(b, seg.m[-1] + tol) - max(a, seg.m[0] - tol) > 0.0

        out = []
        prev_hi = -1
        for a, b in ranges:
            cand = [s for s, seg in enumerate(self.segments) if overlaps(seg, a, b)]
            after = [s for s in cand if s > prev_hi]
            if after:
                chain = [after[0]]
                for s in after[1:]:
                    if s == chain[-1] + 1:
                        chain.append(s)
                    else:
                        break
            else:
                chain = cand[:1]
            out.append(chain)
            if chain:
                prev_hi = chain[-1]
        return out

    # -- match time -> unity time within the assigned segments
    def unity_time_for_match(self, m: float, clip_seg: int):
        """Returns (unity time, camera segment id, covered)."""
        chain = self._assign[clip_seg]
        best = None
        for s in chain:
            seg = self.segments[s]
            if seg.m[0] <= m <= seg.m[-1]:
                j = bisect.bisect_right(seg.m, m) - 1
                j = min(max(j, 0), len(seg.m) - 2) if len(seg.m) > 1 else 0
                if len(seg.m) == 1:
                    return seg.u[0], s, True
                f = (m - seg.m[j]) / (seg.m[j + 1] - seg.m[j])
                return seg.u[j] + f * (seg.u[j + 1] - seg.u[j]), s, True
            d = seg.m[0] - m if m < seg.m[0] else m - seg.m[-1]
            if best is None or d < best[0]:
                best = (d, s)
        if best is None:
            return self._ut[0], -1, False
        d, s = best
        seg = self.segments[s]
        if len(seg.m) < 2:
            return seg.u[0], s, False
        # extrapolate with the end slope, only a short way
        if m < seg.m[0]:
            slope = (seg.u[1] - seg.u[0]) / (seg.m[1] - seg.m[0])
            return seg.u[0] + slope * (m - seg.m[0]), s, d <= self.extrapolate_s
        slope = (seg.u[-1] - seg.u[-2]) / (seg.m[-1] - seg.m[-2])
        return seg.u[-1] + slope * (m - seg.m[-1]), s, d <= self.extrapolate_s

    def _clip_match_time(self, t: float):
        t = min(max(t, 0.0), self.total_s)
        n = len(self._tp)
        i = bisect.bisect_right(self._tp, t) - 1
        i = min(max(i, 0), n - 2)
        span = self._tp[i + 1] - self._tp[i]
        if span <= 1e-9:
            i += 1
            return self._mt[i], self._clip_seg[i], t
        a = min(max((t - self._tp[i]) / span, 0.0), 1.0)
        return self._mt[i] + a * (self._mt[i + 1] - self._mt[i]), self._clip_seg[i], t

    def _pose_at_unity(self, u: float):
        n = len(self._ut)
        i = bisect.bisect_right(self._ut, u) - 1
        if i < 0:
            return 0, 0.0
        if i >= n - 1:
            return n - 1, 0.0
        if self.camera_cut_after[i]:
            return i, 0.0  # hold the shot up to the cut, never blend across it
        dt = self._ut[i + 1] - self._ut[i]
        return i, ((u - self._ut[i]) / dt if dt > 0.0 else 0.0)

    def _locate(self, t: float):
        m, k, tc = self._clip_match_time(t)
        u, cam_seg, covered = self.unity_time_for_match(m, k)
        u += self.display_delay_s
        i, f = self._pose_at_unity(u)
        if f > 0.0:
            j = i + 1
            pos = lerp3(self._pos[i], self._pos[j], f)
            quat = slerp(self._quat[i], self._quat[j], f)
            vfov = self._vfov[i] + (self._vfov[j] - self._vfov[i]) * f
        else:
            pos, quat, vfov = self._pos[i], self._quat[i], self._vfov[i]
        v, focal, hfov = vfov_to_ue_camera(vfov)
        pose = CameraPose(pos, quat, ue_quat_to_rotator(quat), hfov, v, focal, False, covered, tc, m, u)
        return pose, (k, cam_seg, self._shot[i])

    def at(self, t: float, prev_t: float | None = None) -> CameraPose:
        """Camera for clip time t (seconds, cuts removed). is_cut is True when a clip cut, a camera-segment change or a camera cut
        lies between prev_t and t (give the previous output frame's time; without it is_cut is False)."""
        pose, key = self._locate(t)
        if prev_t is None:
            return pose
        prev_key = self._locate(prev_t)[1]
        return _with_cut(pose) if prev_key != key else pose

    def poses(self, times: Iterable[float]) -> list:
        """Poses for consecutive render times; is_cut is set from each frame to the previous one (the first frame is False)."""
        out = []
        prev_key = None
        for t in times:
            pose, key = self._locate(t)
            if prev_key is not None and key != prev_key:
                pose = _with_cut(pose)
            out.append(pose)
            prev_key = key
        return out

    def pose_report(self) -> dict:
        """Small summary for logs: segment counts, assigned chains, camera cuts."""
        return {"camera_samples": len(self._ut), "match_segments": len(self.segments),
                "clip_segments": len(self._assign), "assignment": self._assign,
                "camera_cuts": sum(1 for c in self.camera_cut_after if c)}


def _with_cut(p: CameraPose) -> CameraPose:
    return CameraPose(p.location_cm, p.quat_xyzw, p.rotator_deg, p.hfov_deg, p.vfov_deg, p.focal_mm, True, p.valid,
                      p.clip_time, p.match_time, p.unity_time)
