#!/usr/bin/env python3
"""Build portfolio comparison videos from two clips of the same moment.

Inputs:
  --fm27  FM27 screen capture (2560x1440, ~60 fps, may be variable frame rate).
  --ours  Our UE5 render of the same camera and moment (60 fps).

--offset is the time in the FM27 video where frame 0 of --ours happens.
--start and --duration select the part of --ours to use. FM27 is read from
offset + start, so both clips stay in sync.

Layouts (give --layout several times to write several files):
  split  one 16:9 frame, FM27 on the left half, ours on the right half.
  wipe   like split, but the divider sweeps left to right and back.
  sbs    both full frames side by side, letterboxed, labels under each.
  sbs-full  both frames at full height side by side with a divider gap and a
         label band below (the comparison layout for portfolio videos).
  stack-full  FM27 on top, ours below, each with its own label band under it.
  stack  FM27 on top, ours below, 9:16 canvas (centre crop of each panel).

Both inputs are normalised to the output size at a constant 60 fps before
the layout is applied. Output is h264, no audio.

Usage:
  python compose_comparison.py --fm27 A.mp4 --ours B.mp4 --offset 1.0 \
      --duration 4 --layout split --layout wipe --out clip.mp4

With several layouts the output name gets the layout appended, for example
clip_split.mp4 and clip_wipe.mp4.

Environment: FFMPEG_EXE overrides the ffmpeg path.
"""
from __future__ import annotations

import argparse
import bisect
import json
import math
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))  # fm27_camera.py lives next to this file

DEFAULT_FFMPEG = r"E:\ffmpeg\ffmpeg-master-latest-win64-gpl\bin\ffmpeg.exe"
FONT_CANDIDATES = ("C:/Windows/Fonts/segoeui.ttf", "C:/Windows/Fonts/arial.ttf")
SEMIBOLD_FONT = "C:/Windows/Fonts/seguisb.ttf"  # preferred for sbs-full labels when present
BOLD_FONT = "C:/Windows/Fonts/segoeuib.ttf"  # chip text for sbs-full / stack-full bands
LAYOUTS = ("split", "wipe", "sbs", "sbs-full", "stack", "stack-full")
BAND_LAYOUTS = ("sbs-full", "stack-full")  # these take a Pillow-drawn label band as a third input
BAND_BG = (14, 14, 14)  # #0e0e0e, same as the ffmpeg gap colour 0x0e0e0e
STOCK_GREY = "#8f8f8f"
CHIP_TEXT = "#111111"
ACCENT_DEFAULT = "#FFC23D"
TAG_LEFT_DEFAULT = ""
TAG_RIGHT_DEFAULT = ""
# Band input conditioning: 60 fps, timestamps from 0, RGB to bt709 limited-range YUV.
BAND_INPUT_FMT = "fps=60,setsar=1,setpts=PTS-STARTPTS,scale=out_color_matrix=bt709:out_range=tv,format=yuv420p"
MIN_OVERLAP_S = 0.5
CRF_DEFAULT = 18
PRESET_DEFAULT = "slow"
LABEL_LEFT_DEFAULT = "Stock FM27 (Unity)"
LABEL_RIGHT_DEFAULT = "Unreal Engine 5"
FPS = 60


def find_tools() -> tuple[str, str]:
    ffmpeg = os.environ.get("FFMPEG_EXE") or DEFAULT_FFMPEG
    if not Path(ffmpeg).is_file():
        found = shutil.which("ffmpeg")
        if not found:
            sys.exit(f"ffmpeg not found at {ffmpeg} and not on PATH (set FFMPEG_EXE)")
        ffmpeg = found
    ffmpeg_path = Path(ffmpeg)
    ffprobe = ffmpeg_path.with_name("ffprobe" + ffmpeg_path.suffix)
    if not ffprobe.is_file():
        found = shutil.which("ffprobe")
        if not found:
            sys.exit("ffprobe not found next to ffmpeg or on PATH")
        ffprobe = Path(found)
    return str(ffmpeg_path), str(ffprobe)


def probe(ffprobe: str, path: Path) -> tuple[int, int, float]:
    cmd = [
        ffprobe, "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=width,height,duration:format=duration",
        "-of", "json", str(path),
    ]
    data = json.loads(subprocess.run(cmd, capture_output=True, text=True, check=True).stdout)
    stream = data["streams"][0]
    duration = data.get("format", {}).get("duration") or stream.get("duration")
    if duration is None:
        sys.exit(f"could not read duration of {path}")
    return int(stream["width"]), int(stream["height"]), float(duration)


def font_file() -> str:
    for candidate in FONT_CANDIDATES:
        if Path(candidate).is_file():
            return candidate
    sys.exit("no font found (checked: " + ", ".join(FONT_CANDIDATES) + ")")


def ff_font_arg(path: str) -> str:
    # Quoted, with the drive-letter colon escaped for drawtext's option parser.
    if "'" in path:
        sys.exit("font path may not contain single quotes")
    return "'" + path.replace(":", r"\:") + "'"


def ff_text(text: str) -> str:
    if "'" in text:
        sys.exit("label text may not contain single quotes")
    return text.replace("\\", "\\\\").replace(":", r"\:").replace("%", r"\%")


def drawtext(text: str, x: str, y: str, fontsize: int, font: str,
             color: str = "white", box: bool = True) -> str:
    style = f":box=1:boxcolor=black@0.45:boxborderw={max(4, fontsize // 3)}" if box else ""
    return (
        f"drawtext=fontfile={ff_font_arg(font)}:text='{ff_text(text)}'"
        f":fontsize={fontsize}:fontcolor={color}{style}:x={x}:y={y}"
    )


def even(n: float) -> int:
    return int(n) // 2 * 2


def band_metrics(H: int) -> tuple[int, int, int]:
    """(picture width, divider gap, label band height) in px for an even output height H."""
    cw = even(H * 16 / 9)
    gap = even(max(4, H / 135))
    band = int(round(H * 0.085 / 2)) * 2  # nearest even: 92 at 1080
    return cw, gap, band


def _ink_group(draw, x0: float, x1: float, y0: float, y1: float, s: float, font_label, label: str,
               label_fill: str, chip, font_chip) -> None:
    """Draw an optional chip plus a label, centred in [x0, x1] x [y0, y1] on the text's ink centre.

    chip is None or (text, fill, text_fill). Empty chip text means no chip.
    """
    pad_x = round(12 * s)
    pad_v = round(5 * s)
    gap = round(14 * s)
    radius = round(6 * s)
    l_l, l_t, l_r, l_b = font_label.getbbox(label, anchor="ls")
    label_w = (l_r - l_l) if label else 0
    chip_text = chip[0] if chip else ""
    if chip_text:
        c_fill, c_fg = chip[1], chip[2]
        k_l, k_t, k_r, k_b = font_chip.getbbox(chip_text, anchor="ls")
        chip_w = (k_r - k_l) + 2 * pad_x
        chip_h = (k_b - k_t) + 2 * pad_v
        group_w = chip_w + gap + label_w
    else:
        group_w = label_w
    cx = (x0 + x1) / 2
    cy = (y0 + y1) / 2
    left = cx - group_w / 2
    lx = left
    if chip_text:
        top = cy - chip_h / 2
        draw.rounded_rectangle([round(left), round(top), round(left + chip_w), round(top + chip_h)],
                               radius=radius, fill=c_fill)
        base = cy - (k_t + k_b) / 2
        draw.text((left + pad_x - k_l, base), chip_text, font=font_chip, fill=c_fg, anchor="ls")
        lx = left + chip_w + gap
    if label:
        base = cy - (l_t + l_b) / 2
        draw.text((lx - l_l, base), label, font=font_label, fill=label_fill, anchor="ls")


def _draw_stock_band(draw, x0: float, x1: float, y0: float, y1: float, s: float,
                     font_label, font_chip, tag: str, label: str) -> None:
    _ink_group(draw, x0, x1, y0, y1, s, font_label, label, STOCK_GREY,
               (tag, STOCK_GREY, CHIP_TEXT) if tag else None, font_chip)


def _draw_mine_band(draw, x0: float, x1: float, y0: float, y1: float, s: float, accent: str,
                    font_label, font_chip, tag: str, label: str) -> None:
    line = max(1, round(3 * s))
    draw.rectangle([round(x0), round(y0), round(x1) - 1, round(y0) + line - 1], fill=accent)
    _ink_group(draw, x0, x1, y0 + line, y1, s, font_label, label, "#ffffff",
               (tag, accent, CHIP_TEXT) if tag else None, font_chip)


def make_band_png(path: Path, layout: str, H: int, accent: str, tag_left: str, label_left: str,
                  tag_right: str, label_right: str, font: str) -> None:
    """Draw the label band(s) for sbs-full (one band, two halves) or stack-full (two bands, stock over mine)."""
    from PIL import Image, ImageDraw, ImageFont

    cw, gap, band = band_metrics(H)
    s = H / 1080
    semi = SEMIBOLD_FONT if Path(SEMIBOLD_FONT).is_file() else font
    bold = BOLD_FONT if Path(BOLD_FONT).is_file() else font
    f_label = ImageFont.truetype(semi, round(H / 30))
    f_chip = ImageFont.truetype(bold, round(H / 45))
    if layout == "sbs-full":
        w = 2 * cw + gap
        img = Image.new("RGB", (w, band), BAND_BG)
        d = ImageDraw.Draw(img)
        half = w / 2
        _draw_stock_band(d, 0, half, 0, band, s, f_label, f_chip, tag_left, label_left)
        _draw_mine_band(d, half, w, 0, band, s, accent, f_label, f_chip, tag_right, label_right)
    elif layout == "stack-full":
        img = Image.new("RGB", (cw, 2 * band), BAND_BG)
        d = ImageDraw.Draw(img)
        _draw_stock_band(d, 0, cw, 0, band, s, f_label, f_chip, tag_left, label_left)
        _draw_mine_band(d, 0, cw, band, 2 * band, s, accent, f_label, f_chip, tag_right, label_right)
    else:
        sys.exit(f"no label band for layout: {layout}")
    img.save(path)


def build_filter(layout: str, height: int, label_left: str, label_right: str,
                 wipe_period: float, font: str, duration: float) -> str:
    H = even(height)
    W = even(H * 16 / 9)
    fs = max(18, H // 36)
    margin = fs

    norm = f"fps={FPS},setsar=1,setpts=PTS-STARTPTS"

    if layout in ("split", "wipe"):
        pre = (
            f"[0:v]{norm},scale={W}:{H}:force_original_aspect_ratio=increase,"
            f"crop={W}:{H}[a];"
            f"[1:v]{norm},scale={W}:{H}:force_original_aspect_ratio=increase,"
            f"crop={W}:{H}[b]"
        )
        labels = (
            drawtext(label_left, margin, margin, fs, font) + ","
            + drawtext(label_right, f"w-text_w-{margin}", margin, fs, font)
        )
        if layout == "split":
            half = W // 2
            return (
                f"{pre};[a]crop={half}:{H}:0:0[al];"
                f"[b][al]overlay=0:0,"
                f"drawbox=x={half - 1}:y=0:w=2:h={H}:color=white:t=fill,"
                f"{labels}[v]"
            )
        # wipe: divider position F (fraction of width) follows a smooth
        # cosine from the left edge to the right edge and back, kept inside
        # 2%..98% of the width.
        # crop and drawbox evaluate their sizes once, not per frame. Only
        # overlay x re-evaluates per frame, so the sweep is built from overlays:
        # a white canvas with a black block overlaid at x = X(t) gives a mask
        # (white left of X), alphamerge turns it into FM27's alpha, and a
        # 2 px white bar overlaid at X(t) is the divider.
        F = f"(0.02+0.96*0.5*(1-cos(2*PI*t/{wipe_period:.6f})))"
        X = f"2*trunc({W}*{F}/2)"
        dur = f"{duration:.4f}"
        return (
            f"{pre};"
            f"color=c=white:s={W}x{H}:r={FPS}:d={dur}[m0];"
            f"color=c=black:s={W}x{H}:r={FPS}:d={dur}[m1];"
            f"[m0][m1]overlay=x='{X}':y=0,format=gray[m];"
            f"[a]format=yuva420p[aa];"
            f"[aa][m]alphamerge[fg];"
            f"[b][fg]overlay=0:0[c];"
            f"color=c=white:s=2x{H}:r={FPS}:d={dur}[div];"
            f"[c][div]overlay=x='{X}-1':y=0,"
            f"{labels}[v]"
        )

    if layout == "sbs-full":
        # Pictures at cw x H (letterboxed, black), a divider gap of gap px in #0e0e0e, and the
        # Pillow-drawn label band (input 2, width 2*cw+gap) stacked under them.
        cw, gap, _band = band_metrics(H)
        pic = f"scale={cw}:{H}:flags=lanczos:force_original_aspect_ratio=decrease,pad={cw}:{H}:(ow-iw)/2:(oh-ih)/2:black"
        return (
            f"[0:v]{norm},{pic},pad={cw + gap}:{H}:0:0:0x0e0e0e[al];"
            f"[1:v]{norm},{pic}[bl];"
            f"[al][bl]hstack=inputs=2[pics];"
            f"[2:v]{BAND_INPUT_FMT}[bn];"
            f"[pics][bn]vstack=inputs=2[v]"
        )

    if layout == "stack-full":
        # FM27 picture, its band, a gap, then our picture and its band. The band input (2) is
        # cw x 2*band: stock band on top, mine band below. The gap is added above our picture.
        cw, gap, band = band_metrics(H)
        pic = f"scale={cw}:{H}:flags=lanczos:force_original_aspect_ratio=decrease,pad={cw}:{H}:(ow-iw)/2:(oh-ih)/2:black"
        return (
            f"[0:v]{norm},{pic}[al];"
            f"[1:v]{norm},{pic},pad={cw}:{H + gap}:0:{gap}:0x0e0e0e[bl];"
            f"[2:v]{BAND_INPUT_FMT},split=2[p1][p2];"
            f"[p1]crop={cw}:{band}:0:0[pa];"
            f"[p2]crop={cw}:{band}:0:{band}[pb];"
            f"[al][pa][bl][pb]vstack=inputs=4[v]"
        )

    if layout == "sbs":
        cw = W // 2
        fh = even(H // 2)
        band = fs * 2
        y0 = even((H - fh - band) / 2)
        return (
            f"[0:v]{norm},scale={cw}:{fh}:force_original_aspect_ratio=decrease,"
            f"pad={cw}:{fh}:(ow-iw)/2:(oh-ih)/2:black[al];"
            f"[1:v]{norm},scale={cw}:{fh}:force_original_aspect_ratio=decrease,"
            f"pad={cw}:{fh}:(ow-iw)/2:(oh-ih)/2:black[bl];"
            f"[al][bl]hstack=inputs=2,pad={W}:{H}:0:{y0}:black,"
            + drawtext(label_left, f"{cw // 2}-text_w/2", y0 + fh + fs // 3, fs, font) + ","
            + drawtext(label_right, f"{cw + cw // 2}-text_w/2", y0 + fh + fs // 3, fs, font)
            + "[v]"
        )

    if layout == "stack":
        pw = even(H * 9 / 16)
        ph = even(H / 2)
        return (
            f"[0:v]{norm},scale={pw}:{ph}:force_original_aspect_ratio=increase,"
            f"crop={pw}:{ph}[a];"
            f"[1:v]{norm},scale={pw}:{ph}:force_original_aspect_ratio=increase,"
            f"crop={pw}:{ph}[b];"
            f"[a][b]vstack=inputs=2,"
            f"drawbox=x=0:y={ph - 1}:w={pw}:h=2:color=white:t=fill,"
            + drawtext(label_left, margin, margin, fs, font) + ","
            + drawtext(label_right, margin, ph + margin, fs, font)
            + "[v]"
        )

    sys.exit(f"unknown layout: {layout}")


def output_name(out: Path, layout: str, multi: bool) -> Path:
    if not multi:
        return out
    return out.with_name(f"{out.stem}_{layout}{out.suffix}")


def _wall_at_unity(samples, u: float) -> tuple[float, bool]:
    """Wall seconds (since clip start) of camera record with unityTime u, linear between records.

    Returns (wall, extrapolated). Records are sorted by unityTime (checked by CameraTrack too).
    """
    pts = [(s.unity_time, s.wall_s) for s in samples if math.isfinite(s.unity_time) and math.isfinite(s.wall_s)]
    if len(pts) < 2:
        raise ValueError("camera.bin has fewer than two finite records")
    ut = [p[0] for p in pts]
    if any(ut[i + 1] < ut[i] for i in range(len(ut) - 1)):
        raise ValueError("camera unityTime is not non-decreasing")
    extrapolated = u < ut[0] or u > ut[-1]
    i = min(max(bisect.bisect_right(ut, u) - 1, 0), len(ut) - 2)
    (u0, w0), (u1, w1) = pts[i], pts[i + 1]
    if u1 <= u0:
        return w0, extrapolated
    return w0 + (w1 - w0) * (u - u0) / (u1 - u0), extrapolated


def offset_from_metadata(fm27_json, plan_json, camera_bin, clip_base, clip_match_times=None):
    """Sync offset (seconds into the FM27 video where our frame 0 happens) from recorded metadata.

    our frame 0 is plan frame j == 0, clip time t0. CameraTrack maps t0 to a Unity time u, and camera.bin
    maps u to wall seconds since the clip started. Wall time of our frame 0 = frames_bin_ctime + that.
    offset = wall(our frame 0) - first_frame_wall (both epoch seconds).
    clip_match_times (per data frame match time) is read from clip_base + .meta.json/.frames.bin unless given.
    Returns (offset_s, inputs), where inputs is a dict of the values used, for printing.
    """
    import fm27_camera as fc  # same folder; imported here so the CLI works without it for --offset

    fm = json.loads(Path(fm27_json).read_text(encoding="utf-8"))
    plan = json.loads(Path(plan_json).read_text(encoding="utf-8"))
    ctime = float(fm["frames_bin_ctime"])
    first_wall = float(fm["first_frame_wall"])
    frame0 = next((f for f in plan["frames"] if f["j"] == 0), None)
    if frame0 is None:
        raise ValueError(f"{plan_json} has no frame with j == 0")
    t0 = float(frame0["t"])

    cam = fc.load_camera(camera_bin)
    if clip_match_times is None:
        if clip_base is None:
            raise ValueError("need clip_base or clip_match_times")
        if str(REPO_ROOT / "src") not in sys.path:
            sys.path.insert(0, str(REPO_ROOT / "src"))
        from fm27_to_ue5.converter import read_fm27_clip
        clip = read_fm27_clip(Path(str(clip_base) + ".meta.json"), Path(str(clip_base) + ".frames.bin"))
        clip_match_times = clip.match_times
    track = fc.CameraTrack(cam.samples, clip_match_times)
    pose = track.poses([t0])[0]
    wall_rel, extrapolated = _wall_at_unity(cam.samples, pose.unity_time)
    our0_wall = ctime + wall_rel
    offset = our0_wall - first_wall
    inputs = {
        "frames_bin_ctime": ctime, "first_frame_wall": first_wall, "plan_t0": t0,
        "unity_time": pose.unity_time, "camera_wall_rel": wall_rel, "our0_wall": our0_wall,
        "camera_records": len(cam.samples), "camera_extrapolated": extrapolated,
        "offset": offset,
    }
    return offset, inputs


# ------------------------------------------------------------------ refinement by image motion
REFINE_FPS = 60
REFINE_W, REFINE_H = 160, 90
REFINE_EXCLUDE_FRAMES = 3  # lags within 3 frames of the best one are not "second best"
# Confidence gate: a peak correlation below this means the motion curves do not match, so the initial offset is kept.
# The gap to the second-best lag is reported but not gated: motion curves are smooth, so lags a few frames away
# still correlate highly (test5 check: exact peak r 0.9999, second-best 0.996 at 3 frames, 0.951 at 15 frames).
REFINE_MIN_PEAK_CORR = 0.5

# ------------------------------------------------------------------ refinement by picture edges (default)
EDGE_W, EDGE_H = 320, 180
EDGE_TOP, EDGE_BOTTOM, EDGE_BORDER = 0.06, 0.24, 0.04  # masked: top 6%, bottom 24%, 4% side border
EDGE_CAMERA_SPAN = 60.0  # seconds of ours scanned to place the window where the picture changes most
# Gate on the peak r. Measured on cmp_023131 (detrended): peak 0.342 at -0.4196 s, and the whole +-0.8 s curve
# lies in 0.305..0.342, so this gate only rejects pairs with no shared structure at all. It does not separate
# a right peak from a wrong one: the gap (0.007) is too small to gate on, so it is reported, not used.
EDGE_MIN_PEAK_CORR = 0.2

try:
    import numpy as np
except ImportError:  # pure Python fallback is slower but gives the same result
    np = None


def _decode_gray(ffmpeg: str, path, start: float, duration: float, w: int = REFINE_W,
                 h: int = REFINE_H) -> tuple[bytes, int]:
    """Decode duration seconds from start as w x h grey frames at 60 fps (default 160x90). Returns (raw bytes, count)."""
    px = w * h
    cmd = [
        ffmpeg, "-v", "error", "-ss", f"{max(0.0, start):.4f}", "-i", str(path),
        "-t", f"{duration:.4f}", "-an",
        "-vf", f"fps={REFINE_FPS},scale={w}:{h},format=gray",
        "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1",
    ]
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode != 0:
        sys.exit(f"ffmpeg decode failed for {path}:\n{r.stderr.decode(errors='replace').strip()}")
    n = len(r.stdout) // px
    return r.stdout[: n * px], n


def _motion(buf: bytes, n: int, use_np: bool):
    """Per-frame motion: mean absolute difference to the previous frame (n - 1 values)."""
    px = REFINE_W * REFINE_H
    if use_np:
        a = np.frombuffer(buf, dtype=np.uint8).reshape(n, px).astype(np.int16)
        return np.abs(np.diff(a, axis=0)).mean(axis=1)
    frames = [buf[i * px:(i + 1) * px] for i in range(n)]
    return [sum(abs(x - y) for x, y in zip(cur, prev)) / px for prev, cur in zip(frames, frames[1:])]


def _pearson_scan(a, b, lags, use_np: bool) -> dict:
    """Pearson r between a and b[L:L+len(a)] for each lag L."""
    N = len(a)
    if use_np:
        if float(a.std()) < 1e-9:
            raise ValueError("ours window has no motion, nothing to match")
        az = (a - a.mean()) / a.std()
        out = {}
        for L in lags:
            w = b[L:L + N]
            sd = float(w.std())
            out[L] = float(np.mean(az * (w - w.mean()))) / sd if sd > 1e-9 else 0.0
        return out
    ma = sum(a) / N
    sa = math.sqrt(sum((x - ma) ** 2 for x in a) / N)
    if sa < 1e-9:
        raise ValueError("ours window has no motion, nothing to match")
    out = {}
    for L in lags:
        w = b[L:L + N]
        mw = sum(w) / N
        sw = math.sqrt(sum((x - mw) ** 2 for x in w) / N)
        cov = sum((x - ma) * (y - mw) for x, y in zip(a, w)) / N
        out[L] = cov / (sa * sw) if sw > 1e-9 else 0.0
    return out


def _edge_mask_bounds() -> tuple[int, int, int, int]:
    """Kept rows [r0, r1) and columns [c0, c1) of an EDGE_W x EDGE_H frame (HUD bars and border masked out)."""
    r0 = math.ceil(EDGE_TOP * EDGE_H)
    r1 = math.ceil((1 - EDGE_BOTTOM) * EDGE_H)
    c0 = math.ceil(EDGE_BORDER * EDGE_W)
    return r0, r1, c0, EDGE_W - c0


def _edge_frames(buf: bytes, n: int):
    """Masked gradient maps of n grey EDGE_W x EDGE_H frames, as (n, P) rows with zero mean and unit norm.

    Gradient = |dx| + |dy| per pixel, smoothed with a 3x3 box so a 1 px misalignment still scores. The per-pixel mean
    over the window is removed first: on the real pair, raw gradients scored about 0.64 at every lag (static stands
    and boards match whatever the lag), and the detrended version separates the peak. Each row is then normalised,
    so the dot product of two rows is the Pearson r of their masked areas.
    """
    h, w = EDGE_H, EDGE_W
    g = np.frombuffer(buf, dtype=np.uint8).reshape(n, h, w).astype(np.float32)
    m = np.zeros((n, h, w), dtype=np.float32)
    m[:, :, :-1] += np.abs(np.diff(g, axis=2))
    m[:, :-1, :] += np.abs(np.diff(g, axis=1))
    p = np.pad(m, ((0, 0), (1, 1), (1, 1)))
    box = sum(p[:, dy:dy + h, dx:dx + w] for dy in range(3) for dx in range(3)) / 9.0
    r0, r1, c0, c1 = _edge_mask_bounds()
    x = box[:, r0:r1, c0:c1].reshape(n, -1)
    x = x - x.mean(axis=0, keepdims=True)  # drop static structure (stands, boards) shared by every lag
    x = x - x.mean(axis=1, keepdims=True)
    norm = np.sqrt((x * x).sum(axis=1, keepdims=True))
    return x / np.maximum(norm, 1e-6)


def _edge_scan(a, b, lags) -> dict:
    """Mean Pearson r over frames: ours frame k (row a[k]) against FM27 frame k + L (row b[k + L]), per lag L."""
    N = a.shape[0]
    return {L: float(np.einsum("ij,ij->i", a, b[L:L + N]).mean()) for L in lags}


def _change_profile(ffmpeg: str, path, start: float, span: float):
    """Per-frame change of path (mean abs difference to the previous frame, 160x90 grey), for window placement.

    Phase correlation for the camera shift was tried first and returned zero for every frame of the cmp_023131
    render: its camera pan is under one 160x90 pixel per frame, so change is the usable signal here.
    """
    buf, n = _decode_gray(ffmpeg, path, start, span)
    if n < 2:
        return np.zeros(0)
    return _motion(buf, n, use_np=True)


def _pick_window_start(shifts, n_frames: int) -> int:
    """Index of the n_frames window with the largest total camera shift (0 when the clip is shorter)."""
    if len(shifts) <= n_frames:
        return 0
    c = np.concatenate([[0.0], np.cumsum(shifts)])
    return int(np.argmax(c[n_frames:] - c[:-n_frames]))


def _refine_edges(fm27_mp4, ours_mp4, initial: float, search: float, start: float, window: float,
                  ffmpeg: str, verbose: bool) -> dict:
    """Edge-structure refine: Pearson r of masked gradient maps, see refine_offset."""
    start_min = max(start, search - initial)  # every candidate lag must map ours frames to FM27 time >= 0
    n_win = int(round(window * REFINE_FPS))
    change = _change_profile(ffmpeg, ours_mp4, start_min, max(window, EDGE_CAMERA_SPAN))
    a_start = start_min + _pick_window_start(change, n_win) / REFINE_FPS
    buf_o, n_o = _decode_gray(ffmpeg, ours_mp4, a_start, window, EDGE_W, EDGE_H)
    if n_o < 2 * REFINE_FPS:
        raise ValueError(f"ours has only {n_o} frames in the refine window")
    a = _edge_frames(buf_o, n_o)
    N = a.shape[0]

    ss = initial - search + a_start  # FM27 time for the first candidate lag
    buf_f, n_f = _decode_gray(ffmpeg, fm27_mp4, ss, 2 * search + window + 0.2, EDGE_W, EDGE_H)
    b = _edge_frames(buf_f, n_f)
    M = b.shape[0]
    L_hi = min(M - N, round(2 * search * REFINE_FPS))
    if L_hi < 0:
        raise ValueError(f"FM27 video too short for the search window (need {N} motion frames, have {M})")
    lags = list(range(0, L_hi + 1))
    scores = _edge_scan(a, b, lags)
    best = max(scores, key=scores.get)
    rest = [v for L, v in scores.items() if abs(L - best) > REFINE_EXCLUDE_FRAMES]
    second = max(rest) if rest else float("-inf")
    peak = scores[best]
    gap = peak - second if rest else float("inf")
    confident = peak >= EDGE_MIN_PEAK_CORR
    refined = ss + best / REFINE_FPS - a_start
    curve = [(L, initial - search + L / REFINE_FPS, scores[L]) for L in range(best - 10, best + 11) if L in scores]
    result = {
        "refine_method": "edges", "initial": initial, "refined": refined, "corr": peak, "second_corr": second,
        "gap": gap, "confident": confident, "offset": refined if confident else initial, "frames_used": N,
        "lags_tested": len(lags), "method": "numpy", "window_start": a_start, "curve": curve,
    }
    if verbose:
        status = "used" if confident else f"weak (needs corr >= {EDGE_MIN_PEAK_CORR}), kept initial"
        print(f"refine (edges): initial {initial:.4f} s, refined {refined:.4f} s, corr {peak:.3f}, "
              f"second {second:.3f}, gap {gap:.3f}, {len(lags)} lags, {N} frames from {a_start:.2f} s: {status}")
    return result


def refine_offset(fm27_mp4, ours_mp4, initial: float, search: float = 0.8, start: float = 0.0,
                  window: float = 10.0, ffmpeg: str | None = None, verbose: bool = True,
                  method: str = "edges") -> dict:
    """Refine the sync offset by matching the two videos' picture structure (default) or their motion.

    "edges": masked gradient maps (see _edge_frames) of ours and FM27 are correlated per lag. The window of ours is
    up to window seconds, placed where the camera moves most. "motion": Pearson r of per-frame motion curves (below).
    Candidate offsets are initial +- search on a 1/60 s grid. Returns a dict; "offset" is the refined value when
    "confident" is True, otherwise the initial value.
    """
    if method not in ("edges", "motion"):
        raise ValueError(f"unknown refine method {method!r}")
    if ffmpeg is None:
        ffmpeg, _ = find_tools()
    if method == "edges" and np is None:
        if verbose:
            print("refine: numpy not importable, using the motion method")
        method = "motion"
    if method == "edges":
        return _refine_edges(fm27_mp4, ours_mp4, initial, search, start, window, ffmpeg, verbose)
    return _refine_motion(fm27_mp4, ours_mp4, initial, search, start, window, ffmpeg, verbose)


def _refine_motion(fm27_mp4, ours_mp4, initial: float, search: float, start: float, window: float,
                   ffmpeg: str, verbose: bool) -> dict:
    """Motion method: Pearson r of the two per-frame motion curves (160x90 grey mean abs difference).

    Our frames from start for window seconds are compared with FM27 at offset + start + k/60.
    """
    use_np = np is not None
    # A negative offset (FM27 capture began after our frame 0) leaves our first frames with no FM27 frame to
    # compare: start the window late enough that every candidate lag maps to FM27 time >= 0.
    start = max(start, search - initial)
    buf_o, n_o = _decode_gray(ffmpeg, ours_mp4, start, window)
    if n_o < 2 * REFINE_FPS:
        raise ValueError(f"ours has only {n_o} frames in the refine window")
    a = _motion(buf_o, n_o, use_np)
    N = len(a)

    ss = max(0.0, initial - search + start)
    buf_f, n_f = _decode_gray(ffmpeg, fm27_mp4, ss, 2 * search + window + 0.2)
    b = _motion(buf_f, n_f, use_np)
    M = len(b)
    # ours frame k sits at FM27 motion index L + k, with L the lag in frames from ss
    L_lo = max(0, math.ceil((initial - search + start - ss) * REFINE_FPS - 1e-6))
    L_hi = min(M - N, math.floor((initial + search + start - ss) * REFINE_FPS + 1e-6))
    if L_hi < L_lo:
        raise ValueError(f"FM27 video too short for the search window (need {N + L_lo} motion frames, have {M})")
    lags = list(range(L_lo, L_hi + 1))
    scores = _pearson_scan(a, b, lags, use_np)
    best = max(scores, key=scores.get)
    rest = [v for L, v in scores.items() if abs(L - best) > REFINE_EXCLUDE_FRAMES]
    second = max(rest) if rest else float("-inf")
    peak = scores[best]
    gap = peak - second if rest else float("inf")
    confident = peak >= REFINE_MIN_PEAK_CORR
    refined = ss + best / REFINE_FPS - start
    result = {
        "initial": initial, "refined": refined, "corr": peak, "second_corr": second, "gap": gap,
        "confident": confident, "offset": refined if confident else initial, "frames_used": N,
        "lags_tested": len(lags), "method": "numpy" if use_np else "pure Python", "refine_method": "motion",
    }
    if verbose:
        status = "used" if confident else f"weak (needs corr >= {REFINE_MIN_PEAK_CORR}), kept initial"
        print(f"refine: initial {initial:.4f} s, refined {refined:.4f} s, corr {peak:.3f}, "
              f"second {second:.3f}, gap {gap:.3f}, {len(lags)} lags, {N} frames ({result['method']}): {status}")
    return result


def auto_window(offset: float, start: float, ours_dur: float, fm27_dur: float,
                duration: float | None) -> tuple[float, float, float, float, bool]:
    """Window to encode, limited to where both videos overlap.

    offset is the FM27 time of our frame 0 (negative when the FM27 capture starts after our frame 0).
    Returns (ours_start, fm27_start, overlap, used_duration, cut), where cut is True when --duration
    was longer than the overlap.
    """
    ours_start = max(start, -offset)
    fm27_start = offset + ours_start
    overlap = min(ours_dur - ours_start, fm27_dur - fm27_start)
    if duration is None:
        return ours_start, fm27_start, overlap, overlap, False
    return ours_start, fm27_start, overlap, min(duration, overlap), duration > overlap


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--fm27", required=True, type=Path, help="FM27 screen capture mp4")
    p.add_argument("--ours", required=True, type=Path, help="UE5 render mp4")
    p.add_argument("--offset", type=float, help="seconds in --fm27 where --ours frame 0 happens (wins over metadata)")
    p.add_argument("--fm27-json", type=Path, help="FM27 screen recorder JSON (metadata offset source)")
    p.add_argument("--ours-plan", type=Path, help="our render plan.json (metadata offset source)")
    p.add_argument("--clip", type=Path, help="FM27 clip base, e.g. recordings/clip_20261128_012703 (reads .meta.json, .frames.bin)")
    p.add_argument("--camera", type=Path, help="camera.bin (default: <clip>.camera.bin)")
    p.add_argument("--refine", dest="refine", action="store_true", default=None,
                   help="refine by image motion (default: on for metadata offsets, off for --offset)")
    p.add_argument("--no-refine", dest="refine", action="store_false")
    p.add_argument("--refine-method", choices=("edges", "motion"), default="edges",
                   help="edges: picture structure (pitch lines), default; motion: per-frame motion curves")
    p.add_argument("--refine-search", type=float, default=0.8, help="refine search, +- seconds around the initial offset")
    p.add_argument("--refine-window", type=float, default=10.0, help="seconds of --ours used for refining (edges: placed on the most camera motion)")
    p.add_argument("--start", type=float, default=0.0, help="start within --ours, seconds")
    p.add_argument("--duration", type=float, help="length in seconds (default: rest of --ours)")
    p.add_argument("--out", required=True, type=Path, help="output mp4 (layout is appended when several)")
    p.add_argument("--height", type=int, default=1080, help="output height (default 1080)")
    p.add_argument("--layout", action="append", choices=LAYOUTS, help="repeatable; default split")
    p.add_argument("--wipe-period", type=float, default=8.0, help="wipe sweep period, seconds")
    p.add_argument("--crf", type=int, default=CRF_DEFAULT, help="x264 CRF (lower is better, default 18)")
    p.add_argument("--preset", default=PRESET_DEFAULT, help="x264 preset (default slow)")
    p.add_argument("--label-left", default=LABEL_LEFT_DEFAULT)
    p.add_argument("--label-right", default=LABEL_RIGHT_DEFAULT)
    p.add_argument("--tag-left", default=TAG_LEFT_DEFAULT, help="chip before the left label (sbs-full, stack-full); empty for none")
    p.add_argument("--tag-right", default=TAG_RIGHT_DEFAULT, help="chip before the right label (sbs-full, stack-full); empty for none")
    p.add_argument("--accent", default=ACCENT_DEFAULT, help="accent colour of the right band's top line and chip")
    p.add_argument("--dry-run", action="store_true", help="print the ffmpeg commands and exit")
    args = p.parse_args()

    ffmpeg, ffprobe = find_tools()
    font = font_file()

    if not args.fm27.is_file() or not args.ours.is_file():
        sys.exit("--fm27 and --ours must both exist")

    offset = args.offset
    from_metadata = False
    if offset is None:
        if not (args.fm27_json and args.ours_plan and args.clip):
            sys.exit("--offset, or all of --fm27-json, --ours-plan and --clip, is required")
        camera = args.camera or Path(str(args.clip) + ".camera.bin")
        offset, inputs = offset_from_metadata(args.fm27_json, args.ours_plan, camera, args.clip)
        from_metadata = True
        print("metadata offset inputs:")
        for k, v in inputs.items():
            print(f"  {k}: {v}")
        print(f"metadata offset: {offset:.4f} s (camera {camera})")
    refine = args.refine if args.refine is not None else from_metadata
    if refine:
        result = refine_offset(args.fm27, args.ours, offset, search=args.refine_search, start=args.start,
                               window=args.refine_window, ffmpeg=ffmpeg, method=args.refine_method)
        offset = result["offset"]
    print(f"using offset {offset:.4f} s")

    _, _, ours_dur = probe(ffprobe, args.ours)
    _, _, fm27_dur = probe(ffprobe, args.fm27)
    ours_start, fm27_start, overlap, duration, cut = auto_window(
        offset, args.start, ours_dur, fm27_dur, args.duration)
    if overlap < MIN_OVERLAP_S:
        sys.exit(
            f"the two videos overlap for only {overlap:.3f} s (ours {ours_dur:.3f} s, FM27 {fm27_dur:.3f} s, "
            f"offset {offset:.3f} s, --start {args.start}); need at least {MIN_OVERLAP_S} s"
        )
    if cut:
        print(f"warning: --duration {args.duration} cut to the overlap {overlap:.3f} s")
    print(f"window: ours start {ours_start:.3f} s, FM27 start {fm27_start:.3f} s, duration {duration:.3f} s")

    layouts = args.layout or ["split"]
    multi = len(layouts) > 1
    height = even(args.height)

    for layout in layouts:
        fg = build_filter(layout, height, args.label_left, args.label_right,
                          args.wipe_period, font, duration)
        out = output_name(args.out, layout, multi)
        out.parent.mkdir(parents=True, exist_ok=True)
        band_inputs: list[str] = []
        if layout in BAND_LAYOUTS:
            band_png = out.with_name(out.stem + ".band.png")
            make_band_png(band_png, layout, height, args.accent, args.tag_left, args.label_left,
                          args.tag_right, args.label_right, font)
            print(f"band image -> {band_png}")
            band_inputs = ["-loop", "1", "-framerate", str(FPS), "-t", f"{duration:.4f}", "-i", str(band_png)]
        cmd = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-ss", f"{fm27_start:.4f}", "-t", f"{duration:.4f}", "-i", str(args.fm27),
            "-ss", f"{ours_start:.4f}", "-t", f"{duration:.4f}", "-i", str(args.ours),
            *band_inputs,
            "-filter_complex", fg, "-map", "[v]", "-an",
            "-c:v", "libx264", "-crf", str(args.crf), "-preset", args.preset,
            "-profile:v", "high", "-pix_fmt", "yuv420p",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
            "-x264-params", "colorprim=bt709:transfer=bt709:colormatrix=bt709",
            "-movflags", "+faststart", "-r", str(FPS), "-shortest", str(out),
        ]
        if args.dry_run:
            print(" ".join(f'"{c}"' if " " in c else c for c in cmd))
            continue
        print(f"[{layout}] -> {out}")
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            sys.exit(f"ffmpeg failed for {layout}:\n{result.stderr.strip()}")


if __name__ == "__main__":
    main()
