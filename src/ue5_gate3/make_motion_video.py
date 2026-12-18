"""Encode before/after motion clip PNG sequences (from capture_motion_clip.py) into one H.264 mp4.

Runs in system Python (3.10) with Pillow. Encoding uses ffmpeg, located via FFMPEG_EXE or the default path.

Usage:
  python make_motion_video.py --before <dir> --after <dir> --out <mp4> \
      [--label-before "Before (data rate)"] [--label-after "After (interpolated + IK fixes)"]
  python make_motion_video.py --single <dir> --out <mp4> [--label "..."]
  python make_motion_video.py --single <dir> --out <mp4> --footage     # CRF 18, preset slow, BT.709, no label, no re-save

Each <dir> holds frame_%04d.png files and a meta.json whose "fps" sets the output rate.
Writes <mp4> plus a 4-frame contact sheet JPG next to it (frames at 0%, 33%, 66%, 100%).
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from PIL import Image, ImageDraw, ImageFont

FFMPEG = os.environ.get("FFMPEG_EXE", r"E:\ffmpeg\ffmpeg-master-latest-win64-gpl\bin\ffmpeg.exe")
FFPROBE = os.environ.get("FFPROBE_EXE", str(Path(FFMPEG).with_name("ffprobe.exe")))
MAX_TOTAL_WIDTH = 1920
DEFAULT_FPS = 16.5 * 4


def load_sequence(seq_dir: Path) -> tuple[list[Path], float]:
    if not seq_dir.is_dir():
        raise SystemExit(f"Not a directory: {seq_dir}")
    frames = sorted(seq_dir.glob("frame_*.png"))
    if not frames:
        raise SystemExit(f"No frame_*.png files in {seq_dir}")
    meta_path = seq_dir / "meta.json"
    fps = DEFAULT_FPS
    if meta_path.is_file():
        fps = float(json.loads(meta_path.read_text(encoding="utf-8"))["fps"])
    else:
        print(f"warning: no meta.json in {seq_dir}, using fps {fps}", file=sys.stderr)
    return frames, fps


def load_font(size: int) -> ImageFont.ImageFont:
    for name in ("arial.ttf", "segoeui.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def burn_label(img: Image.Image, text: str, font: ImageFont.ImageFont) -> Image.Image:
    if not text:
        return img
    out = img.copy()
    draw = ImageDraw.Draw(out)
    pad = 10
    left, top, right, bottom = draw.textbbox((0, 0), text, font=font)
    box = (14, 14, 14 + (right - left) + 2 * pad, 14 + (bottom - top) + 2 * pad)
    draw.rectangle(box, fill=(0, 0, 0))
    draw.text((box[0] + pad, box[1] + pad - top), text, font=font, fill=(255, 255, 255))
    return out


def even(n: int) -> int:
    return n - (n % 2)


def compose(
    before_path: Path | None,
    after_path: Path | None,
    labels: tuple[str, str],
    font: ImageFont.ImageFont,
    panel_size: tuple[int, int] | None = None,
) -> Image.Image:
    panels: list[Image.Image] = []
    for path, label in ((before_path, labels[0]), (after_path, labels[1])):
        if path is None:
            continue
        img = Image.open(path).convert("RGB")
        if panel_size is not None and img.size != panel_size:
            img = img.resize(panel_size, Image.LANCZOS)
        panels.append(burn_label(img, label, font))
    total_w = sum(p.width for p in panels)
    height = panels[0].height
    if total_w > MAX_TOTAL_WIDTH:
        scale = MAX_TOTAL_WIDTH / total_w
        new_w = even(int(panels[0].width * scale))
        new_h = even(int(height * scale))
        panels = [p.resize((new_w, new_h), Image.LANCZOS) for p in panels]
        total_w = new_w * len(panels)
        height = new_h
    canvas = Image.new("RGB", (total_w, height), (0, 0, 0))
    x = 0
    for p in panels:
        canvas.paste(p, (x, 0))
        x += p.width
    return canvas


def encode(frame_dir: Path, fps: float, out_mp4: Path, pattern: str = "frame_%06d.png", crf: int = 20,
           preset: str = "medium", bt709: bool = False) -> None:
    cmd = [
        FFMPEG, "-y", "-loglevel", "error",
        "-framerate", f"{fps:.4f}",
        "-i", str(frame_dir / pattern),
        "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
    ]
    if bt709:
        # RGB frames: say which matrix was used so players decode HD colours correctly
        cmd += ["-vf", "scale=out_color_matrix=bt709:out_range=tv", "-colorspace", "bt709", "-color_primaries", "bt709",
                "-color_trc", "bt709", "-color_range", "tv"]
    cmd += [
        "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        "-r", f"{fps:.4f}",
        str(out_mp4),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise SystemExit(f"ffmpeg failed ({res.returncode}): {res.stderr.strip()}")


def write_contact_sheet(frames: list[Image.Image], out_jpg: Path) -> None:
    n = len(frames)
    picks = [frames[round(p * (n - 1))] for p in (0.0, 0.33, 0.66, 1.0)]
    cell_w, cell_h = picks[0].width // 2, picks[0].height // 2
    sheet = Image.new("RGB", (cell_w * 2, cell_h * 2), (0, 0, 0))
    for i, img in enumerate(picks):
        sheet.paste(img.resize((cell_w, cell_h), Image.LANCZOS), ((i % 2) * cell_w, (i // 2) * cell_h))
    sheet.save(out_jpg, "JPEG", quality=92)


def run_footage(frames: list[Path], fps: float, out_mp4: Path) -> None:
    """Clean footage: the PNGs go to ffmpeg as they are (no label, no re-save). CRF 18, preset slow, yuv420p, +faststart."""
    first = Image.open(frames[0])
    if first.width % 2 or first.height % 2:
        raise SystemExit(f"yuv420p needs even dimensions, got {first.size}")
    digits = len(frames[0].stem.split("_")[-1])
    expected = [frames[0].with_name(f"frame_{i:0{digits}d}.png") for i in range(len(frames))]
    if frames != expected:
        raise SystemExit("frames are not a gap-free frame_<n>.png sequence starting at 0; ffmpeg would drop frames")
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    encode(frames[0].parent, fps, out_mp4, pattern=f"frame_%0{digits}d.png", crf=18, preset="slow", bt709=True)
    picks = [Image.open(frames[round(p * (len(frames) - 1))]).convert("RGB") for p in (0.0, 0.33, 0.66, 1.0)]
    sheet_path = out_mp4.with_name(out_mp4.stem + "_contact.jpg")
    write_contact_sheet(picks, sheet_path)
    print(f"wrote {out_mp4} ({len(frames)} frames at {fps:.3f} fps, CRF 18 slow)")
    print(f"wrote {sheet_path}")


def run(frame_paths_a: list[Path], frame_paths_b: list[Path] | None, fps: float, out_mp4: Path,
        labels: tuple[str, str]) -> None:
    font = load_font(28)
    tmp = Path(tempfile.mkdtemp(prefix="fm27_motion_"))
    try:
        first_a = Image.open(frame_paths_a[0])
        panel_size = first_a.size
        composed_for_sheet: list[Image.Image] = []
        for i in range(len(frame_paths_a)):
            b_path = frame_paths_b[i] if frame_paths_b is not None else None
            canvas = compose(frame_paths_a[i], b_path, labels, font, panel_size)
            # yuv420p needs even dimensions
            w, h = even(canvas.width), even(canvas.height)
            if (w, h) != canvas.size:
                canvas = canvas.crop((0, 0, w, h))
            canvas.save(tmp / f"frame_{i:06d}.png")
            if i in _sheet_indices(len(frame_paths_a)):
                composed_for_sheet.append(canvas)
        out_mp4.parent.mkdir(parents=True, exist_ok=True)
        encode(tmp, fps, out_mp4)
        sheet_path = out_mp4.with_name(out_mp4.stem + "_contact.jpg")
        write_contact_sheet(composed_for_sheet, sheet_path)
        print(f"wrote {out_mp4} ({len(frame_paths_a)} frames at {fps:.3f} fps)")
        print(f"wrote {sheet_path}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _sheet_indices(n: int) -> set[int]:
    return {round(p * (n - 1)) for p in (0.0, 0.33, 0.66, 1.0)}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--before", type=Path)
    ap.add_argument("--after", type=Path)
    ap.add_argument("--single", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--label-before", default="Before (data rate)")
    ap.add_argument("--label-after", default="After (interpolated + IK fixes)")
    ap.add_argument("--label", default="")
    ap.add_argument("--footage", action="store_true", help="with --single: clean footage encode (CRF 18, slow, no label)")
    args = ap.parse_args()

    if args.footage and not args.single:
        ap.error("--footage needs --single")
    if args.single:
        if args.before or args.after:
            ap.error("--single cannot be combined with --before/--after")
        frames, fps = load_sequence(args.single)
        if args.footage:
            if args.label:
                ap.error("--footage writes no on-screen text; drop --label")
            run_footage(frames, fps, args.out)
        else:
            run(frames, None, fps, args.out, (args.label, ""))
        return

    if not (args.before and args.after):
        ap.error("need --before and --after, or --single")
    frames_b, fps_b = load_sequence(args.before)
    frames_a, fps_a = load_sequence(args.after)
    if len(frames_b) != len(frames_a):
        raise SystemExit(f"Frame count mismatch: before {len(frames_b)}, after {len(frames_a)}")
    if abs(fps_b - fps_a) > 1e-6:
        raise SystemExit(f"fps mismatch: before {fps_b}, after {fps_a}")
    run(frames_b, frames_a, fps_b, args.out, (args.label_before, args.label_after))


if __name__ == "__main__":
    main()
