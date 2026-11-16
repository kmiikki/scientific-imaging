#!/usr/bin/env python3
"""
video-rescale.py - ROI-aware video crop/rescale tool

Version 0.1

Design:
- --ar-crop TARGET
    Crop to the target aspect ratio. No resize.
- --ar-rescale SIZE
    Crop to the target aspect ratio, then resize to the target size only
    when the crop dimensions do not already equal the target size.
- --absolute-crop
    Crop exactly to roi.json. No aspect-ratio adjustment and no resize.

ROI rules:
- video-rescale.py never chooses crop position.
- If source AR differs from target AR, roi.json is required for AR modes.
- roi.json source dimensions must exactly match the input video dimensions.
- In AR modes, the ROI aspect ratio must match the requested target AR.
- An explicitly supplied --roi FILE is also honored when source AR already
  matches the target AR; an auto-detected roi.json is used only when a crop
  is required.
- --no-roi disables auto-detection.

Output:
- MKV or MP4
- audio and non-video streams are excluded
- spatial processing is done in one FFmpeg run
- source frame timing is preserved with -fps_mode passthrough
- libx264 QP 0 is used after spatial filtering
- output + <video filename>.json are one atomic output group
"""

from __future__ import annotations

# Resolve shared helpers relative to the source/payload, including symlinked commands.
from pathlib import Path as _ModulePath
import sys as _module_sys
_shared_modules = _ModulePath(__file__).resolve().parents[3] / "shared" / "usb-tools" / "camera_tests_10"
if _shared_modules.is_dir():
    _module_sys.path.insert(0, str(_shared_modules))

import argparse
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from fractions import Fraction
from typing import Optional

PROGRAM = "video-rescale.py"
VERSION = "0.1"

VIDEO_EXTENSIONS = {".mkv", ".mp4", ".avi", ".mov", ".m4v", ".webm"}

RESOLUTION_PRESETS = {
    "8k":        (7680, 4320),
    "4k-dci":    (4096, 2160),
    "4k":        (3840, 2160),
    "1440p":     (2560, 1440),
    "1080p":     (1920, 1080),
    "1200p":     (1920, 1200),
    "1600x1200": (1600, 1200),
    "720p":      (1280, 720),
    "1024x768":  (1024, 768),
    "800x600":   (800, 600),
    "640x480":   (640, 480),
}

# Match roi-select-ar.py's user-facing standard AR tolerance.
ASPECT_RATIO_TOLERANCE = 0.005  # 0.5 % relative


class RescaleError(RuntimeError):
    pass


def require_executable(exe: str, purpose: str) -> None:
    if shutil.which(exe) is None:
        hint = ""
        if Path(exe).name in {"ffmpeg", "ffprobe"}:
            hint = " Install on Ubuntu/Debian with: sudo apt install ffmpeg"
        raise FileNotFoundError(f"{exe} not found; required for {purpose}.{hint}")


def run_checked(cmd: list[str], title: str) -> subprocess.CompletedProcess:
    print(f"\n{title}")
    print("-" * len(title))
    print(" ".join(cmd))
    p = subprocess.run(cmd, text=True)
    if p.returncode != 0:
        raise RescaleError(f"{title} failed with exit code {p.returncode}")
    return p


def parse_positive_even(value: str, label: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"{label} must be an integer") from exc
    if number <= 0 or number % 2:
        raise argparse.ArgumentTypeError(f"{label} must be a positive even integer")
    return number


def parse_size(spec: str) -> tuple[int, int, str]:
    raw = spec.strip().lower()
    if raw in RESOLUTION_PRESETS:
        w, h = RESOLUTION_PRESETS[raw]
        return w, h, f"{w}x{h}"

    if "x" not in raw:
        raise argparse.ArgumentTypeError(
            f"invalid size {spec!r}; use WIDTHxHEIGHT or a preset such as 1080p"
        )
    left, right = raw.split("x", 1)
    w = parse_positive_even(left, "width")
    h = parse_positive_even(right, "height")
    return w, h, f"{w}x{h}"


def parse_aspect(spec: str) -> tuple[int, int, str]:
    raw = spec.strip().lower()

    if raw in RESOLUTION_PRESETS:
        w, h = RESOLUTION_PRESETS[raw]
    elif ":" in raw:
        left, right = raw.split(":", 1)
        try:
            w = int(left)
            h = int(right)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(
                f"invalid aspect ratio {spec!r}; use W:H"
            ) from exc
        if w <= 0 or h <= 0:
            raise argparse.ArgumentTypeError("aspect-ratio terms must be positive")
    elif "x" in raw:
        left, right = raw.split("x", 1)
        try:
            w = int(left)
            h = int(right)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(
                f"invalid aspect ratio {spec!r}; use W:H or WIDTHxHEIGHT"
            ) from exc
        if w <= 0 or h <= 0:
            raise argparse.ArgumentTypeError("aspect-ratio terms must be positive")
    else:
        raise argparse.ArgumentTypeError(
            f"invalid aspect ratio {spec!r}; use W:H, WIDTHxHEIGHT, or a preset"
        )

    g = math.gcd(w, h)
    aw, ah = w // g, h // g
    return aw, ah, f"{aw}:{ah}"


def aspect_matches(width: int, height: int, ar_w: int, ar_h: int) -> bool:
    """Return True for exact or <=0.5% relative aspect match."""
    actual = width / height
    target = ar_w / ar_h
    return abs(actual - target) / target <= ASPECT_RATIO_TOLERANCE


def exact_aspect_matches(width: int, height: int, ar_w: int, ar_h: int) -> bool:
    return width * ar_h == height * ar_w


def probe_video_basic(path: Path, ffprobe: str) -> dict:
    cmd = [
        ffprobe, "-v", "error",
        "-select_streams", "v:0",
        "-show_entries",
        "stream=width,height,codec_name,pix_fmt,avg_frame_rate,r_frame_rate",
        "-show_entries", "format=format_name",
        "-of", "json",
        str(path),
    ]
    p = subprocess.run(cmd, text=True, capture_output=True)
    if p.returncode != 0:
        raise RescaleError(p.stderr.strip() or "ffprobe failed")
    try:
        obj = json.loads(p.stdout)
        stream = obj["streams"][0]
    except Exception as exc:
        raise RescaleError(f"unable to parse ffprobe output: {exc}") from exc

    return {
        "width": int(stream["width"]),
        "height": int(stream["height"]),
        "codec_name": stream.get("codec_name"),
        "pix_fmt": stream.get("pix_fmt"),
        "avg_frame_rate": stream.get("avg_frame_rate"),
        "r_frame_rate": stream.get("r_frame_rate"),
        "format_name": obj.get("format", {}).get("format_name"),
    }


def probe_frame_pts(path: Path, ffprobe: str) -> list[float]:
    cmd = [
        ffprobe, "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "frame=best_effort_timestamp_time",
        "-of", "csv=p=0",
        str(path),
    ]
    p = subprocess.run(cmd, text=True, capture_output=True)
    if p.returncode != 0:
        raise RescaleError(p.stderr.strip() or "ffprobe frame timestamp probe failed")

    pts = []
    for line in p.stdout.splitlines():
        token = line.strip().split(",", 1)[0].strip()
        if not token or token == "N/A":
            continue
        try:
            pts.append(float(token))
        except ValueError:
            continue
    if not pts:
        raise RescaleError("no video frame timestamps found")
    return pts


def timing_summary(pts: list[float]) -> dict:
    span = 0.0 if len(pts) < 2 else pts[-1] - pts[0]
    fps = None
    if len(pts) >= 2 and span > 0:
        fps = (len(pts) - 1) / span
    return {
        "frame_count": len(pts),
        "first_pts_s": pts[0],
        "last_pts_s": pts[-1],
        "pts_span_s": span,
        "effective_fps": fps,
    }


def load_roi_data(path: Path) -> dict:
    try:
        import roi_common
    except ImportError as exc:
        raise RescaleError(
            "roi.json requires roi_common.py in the same directory or PYTHONPATH"
        ) from exc
    try:
        return roi_common.load_roi(path)
    except Exception as exc:
        raise RescaleError(f"unable to load {path}: {exc}") from exc


def validate_roi_for_source(data: dict, source_w: int, source_h: int) -> tuple[int, int, int, int]:
    image = data["image"]
    ref_w = int(image["width"])
    ref_h = int(image["height"])
    if (ref_w, ref_h) != (source_w, source_h):
        raise RescaleError(
            f"roi.json source dimensions {ref_w}x{ref_h} do not match "
            f"video dimensions {source_w}x{source_h}"
        )

    absolute = data["roi"]["absolute"]
    x = int(absolute["x0"])
    y = int(absolute["y0"])
    w = int(absolute["width"])
    h = int(absolute["height"])

    if x < 0 or y < 0 or w <= 0 or h <= 0:
        raise RescaleError("roi.json contains invalid absolute ROI geometry")
    if x + w > source_w or y + h > source_h:
        raise RescaleError("roi.json ROI exceeds source video bounds")
    return x, y, w, h


def resolve_roi_path(args, need_roi: bool) -> tuple[Optional[Path], bool]:
    """
    Return (path, explicit).

    Auto roi.json is used only when a crop is required.  Explicit --roi is
    always honored by AR modes and is mandatory for --absolute-crop.
    """
    if args.no_roi:
        if need_roi:
            raise RescaleError(
                "source and target aspect ratios differ, but --no-roi disables "
                "the required crop definition"
            )
        return None, False

    if args.roi is not None:
        path = args.roi.expanduser()
        if not path.is_file():
            raise RescaleError(f"ROI file not found: {path}")
        return path, True

    if need_roi or args.absolute_crop:
        path = Path.cwd() / "roi.json"
        if not path.is_file():
            if args.absolute_crop:
                raise RescaleError(
                    "absolute crop requires roi.json; use --roi FILE or place "
                    "roi.json in the working directory"
                )
            raise RescaleError(
                "source and target aspect ratios differ; roi.json is required "
                "to define crop position"
            )
        return path, False

    return None, False


def output_group_paths(output: Path) -> tuple[Path, Path]:
    return output, Path(str(output) + ".json")


def ensure_output_group_available(output: Path, force: bool) -> Path:
    _, provenance = output_group_paths(output)
    existing = [p for p in (output, provenance) if p.exists() or p.is_symlink()]
    if existing and not force:
        names = ", ".join(str(p) for p in existing)
        raise FileExistsError(
            f"output group already exists: {names} "
            "(use --force to replace after successful verification)"
        )
    return provenance


def default_output_path(
    input_path: Path,
    mode: str,
    fmt: str,
    *,
    target_size: Optional[tuple[int, int]] = None,
    target_ar: Optional[tuple[int, int]] = None,
) -> Path:
    stem = input_path.stem
    if mode == "ar-rescale":
        assert target_size is not None
        w, h = target_size
        suffix = f"-rescale-{w}x{h}"
    elif mode == "ar-crop":
        assert target_ar is not None
        aw, ah = target_ar
        suffix = f"-ar-crop-{aw}x{ah}"
    elif mode == "absolute-crop":
        suffix = "-crop"
    else:
        raise ValueError(mode)
    return input_path.with_name(f"{stem}{suffix}.{fmt}")


def determine_format(input_path: Path, output: Optional[Path], requested: Optional[str]) -> str:
    if output is not None:
        ext = output.suffix.lower()
        if ext not in {".mkv", ".mp4"}:
            raise RescaleError("-o/--output must end in .mkv or .mp4")
        fmt = ext[1:]
        if requested is not None and requested != fmt:
            raise RescaleError(
                f"--format {requested} conflicts with output extension {ext}"
            )
        return fmt

    if requested is not None:
        return requested

    ext = input_path.suffix.lower()
    if ext in {".mkv", ".mp4"}:
        return ext[1:]
    return "mkv"


def build_plan(args, source: dict) -> dict:
    sw = source["width"]
    sh = source["height"]

    if args.ar_crop is not None:
        aw, ah, ar_label = parse_aspect(args.ar_crop)
        source_matches = aspect_matches(sw, sh, aw, ah)
        need_roi = not source_matches
        roi_path, roi_explicit = resolve_roi_path(args, need_roi)

        crop = None
        roi_meta = None
        if roi_path is not None:
            data = load_roi_data(roi_path)
            x, y, w, h = validate_roi_for_source(data, sw, sh)
            if not aspect_matches(w, h, aw, ah):
                raise RescaleError(
                    f"ROI dimensions {w}x{h} do not match target AR {ar_label} "
                    f"within {ASPECT_RATIO_TOLERANCE * 100:.1f}%"
                )
            crop = (x, y, w, h)
            roi_meta = {
                "used": True,
                "file": str(roi_path),
                "explicit": roi_explicit,
                "x": x, "y": y, "width": w, "height": h,
            }

        if crop is None and not source_matches:
            raise RescaleError("AR crop requires ROI when source AR differs from target AR")

        # Same-AR source and no explicit ROI: no crop is necessary.
        filters = []
        out_w, out_h = sw, sh
        if crop is not None:
            x, y, w, h = crop
            if (x, y, w, h) != (0, 0, sw, sh):
                filters.append(f"crop={w}:{h}:{x}:{y}")
            out_w, out_h = w, h

        return {
            "mode": "ar-crop",
            "target_ar": (aw, ah),
            "target_ar_label": ar_label,
            "target_size": None,
            "crop": crop,
            "roi": roi_meta,
            "filters": filters,
            "output_width": out_w,
            "output_height": out_h,
        }

    if args.ar_rescale is not None:
        tw, th, size_label = parse_size(args.ar_rescale)
        aw, ah = tw, th
        g = math.gcd(aw, ah)
        aw, ah = aw // g, ah // g
        ar_label = f"{aw}:{ah}"

        source_matches = aspect_matches(sw, sh, aw, ah)
        need_roi = not source_matches
        roi_path, roi_explicit = resolve_roi_path(args, need_roi)

        crop = None
        roi_meta = None
        crop_w, crop_h = sw, sh

        if roi_path is not None:
            data = load_roi_data(roi_path)
            x, y, w, h = validate_roi_for_source(data, sw, sh)
            if not aspect_matches(w, h, aw, ah):
                raise RescaleError(
                    f"ROI dimensions {w}x{h} do not match target AR {ar_label} "
                    f"within {ASPECT_RATIO_TOLERANCE * 100:.1f}%"
                )
            crop = (x, y, w, h)
            crop_w, crop_h = w, h
            roi_meta = {
                "used": True,
                "file": str(roi_path),
                "explicit": roi_explicit,
                "x": x, "y": y, "width": w, "height": h,
            }

        if crop is None and not source_matches:
            raise RescaleError("AR rescale requires ROI when source AR differs from target AR")

        filters = []
        if crop is not None:
            x, y, w, h = crop
            if (x, y, w, h) != (0, 0, sw, sh):
                filters.append(f"crop={w}:{h}:{x}:{y}")

        # Locked behavior: scale only if crop/source dimensions do not already
        # equal the target size.
        if (crop_w, crop_h) != (tw, th):
            filters.append(f"scale={tw}:{th}:flags=lanczos")

        return {
            "mode": "ar-rescale",
            "target_ar": (aw, ah),
            "target_ar_label": ar_label,
            "target_size": (tw, th),
            "target_size_label": size_label,
            "crop": crop,
            "roi": roi_meta,
            "filters": filters,
            "output_width": tw,
            "output_height": th,
        }

    if args.absolute_crop:
        roi_path, roi_explicit = resolve_roi_path(args, True)
        assert roi_path is not None
        data = load_roi_data(roi_path)
        x, y, w, h = validate_roi_for_source(data, sw, sh)
        filters = []
        if (x, y, w, h) != (0, 0, sw, sh):
            filters.append(f"crop={w}:{h}:{x}:{y}")

        return {
            "mode": "absolute-crop",
            "target_ar": None,
            "target_ar_label": None,
            "target_size": None,
            "crop": (x, y, w, h),
            "roi": {
                "used": True,
                "file": str(roi_path),
                "explicit": roi_explicit,
                "x": x, "y": y, "width": w, "height": h,
            },
            "filters": filters,
            "output_width": w,
            "output_height": h,
        }

    raise RescaleError("no operation selected")


def build_ffmpeg_command(
    input_path: Path,
    candidate: Path,
    fmt: str,
    plan: dict,
    ffmpeg: str,
) -> tuple[list[str], str]:
    filters = plan["filters"]

    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel", "warning",
        "-i", str(input_path),
        "-map", "0:v:0",
    ]

    if filters:
        cmd += ["-vf", ",".join(filters)]
        cmd += [
            "-fps_mode", "passthrough",
            "-an", "-sn", "-dn",
            "-map_metadata", "-1",
            "-c:v", "libx264",
            "-qp", "0",
            "-preset", "medium",
        ]
        codec_handling = "libx264-qp0"
    else:
        # No spatial transform is needed. Preserve the compressed video
        # bitstream rather than doing a pointless decode/re-encode.
        cmd += [
            "-c:v", "copy",
            "-an", "-sn", "-dn",
            "-map_metadata", "-1",
        ]
        codec_handling = "stream-copy"

    if fmt == "mp4":
        cmd += ["-movflags", "+faststart"]

    cmd += ["-y", str(candidate)]
    return cmd, codec_handling


def verify_output(
    input_timing: dict,
    output_path: Path,
    expected_w: int,
    expected_h: int,
    ffprobe: str,
) -> tuple[dict, dict]:
    out_basic = probe_video_basic(output_path, ffprobe)
    out_pts = probe_frame_pts(output_path, ffprobe)
    out_timing = timing_summary(out_pts)

    dimensions_ok = (
        out_basic["width"] == expected_w and out_basic["height"] == expected_h
    )
    frame_count_ok = out_timing["frame_count"] == input_timing["frame_count"]

    span_diff = out_timing["pts_span_s"] - input_timing["pts_span_s"]
    # FFmpeg/container timestamp time bases can quantize timestamps.  Permit
    # 1 ms absolute difference or one part per million of source span.
    span_tolerance = max(0.001, abs(input_timing["pts_span_s"]) * 1e-6)
    timing_ok = abs(span_diff) <= span_tolerance

    print("\nOutput verification")
    print("-------------------")
    print(
        f"Dimensions:                "
        f"{out_basic['width']}x{out_basic['height']} "
        f"(expected {expected_w}x{expected_h})"
    )
    print(
        f"Frames:                    {out_timing['frame_count']} "
        f"(expected {input_timing['frame_count']})"
    )
    print(f"Input PTS span:             {input_timing['pts_span_s']:.9f} s")
    print(f"Output PTS span:            {out_timing['pts_span_s']:.9f} s")
    print(f"PTS span difference:        {span_diff:+.9f} s")
    print(f"Dimensions check:           {'OK' if dimensions_ok else 'FAIL'}")
    print(f"Frame count check:          {'OK' if frame_count_ok else 'FAIL'}")
    print(f"Timing check:               {'OK' if timing_ok else 'FAIL'}")

    if not dimensions_ok:
        raise RescaleError("output dimensions do not match the plan")
    if not frame_count_ok:
        raise RescaleError("output frame count changed")
    if not timing_ok:
        raise RescaleError(
            f"output timing changed by {span_diff:+.9f} s "
            f"(tolerance {span_tolerance:.9f} s)"
        )

    verification = {
        "ok": True,
        "dimensions_ok": dimensions_ok,
        "frame_count_ok": frame_count_ok,
        "timing_ok": timing_ok,
        "pts_span_difference_s": span_diff,
        "pts_span_tolerance_s": span_tolerance,
    }
    return verification, {
        "basic": out_basic,
        "timing": out_timing,
    }


def build_provenance(
    input_path: Path,
    output_path: Path,
    fmt: str,
    source: dict,
    input_timing: dict,
    plan: dict,
    codec_handling: str,
    verification: dict,
    output_probe: dict,
) -> dict:
    crop = None
    if plan["crop"] is not None:
        x, y, w, h = plan["crop"]
        crop = {"x": x, "y": y, "width": w, "height": h}

    target_ar = None
    if plan["target_ar"] is not None:
        aw, ah = plan["target_ar"]
        target_ar = {"width": aw, "height": ah, "label": f"{aw}:{ah}"}

    target_size = None
    if plan["target_size"] is not None:
        tw, th = plan["target_size"]
        target_size = {"width": tw, "height": th}

    return {
        "schema": "video-rescale",
        "schema_version": 1,
        "program": PROGRAM,
        "program_version": VERSION,
        "created_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "input": {
            "file": input_path.name,
            "width": source["width"],
            "height": source["height"],
            "codec": source["codec_name"],
            "pixel_format": source["pix_fmt"],
            "frame_count": input_timing["frame_count"],
            "pts_span_s": input_timing["pts_span_s"],
            "effective_fps": input_timing["effective_fps"],
        },
        "operation": {
            "mode": plan["mode"],
            "target_aspect_ratio": target_ar,
            "target_size": target_size,
            "crop": crop,
            "roi": plan["roi"] or {"used": False},
            "filters": plan["filters"],
            "scale_filter": "lanczos" if any(f.startswith("scale=") for f in plan["filters"]) else None,
        },
        "output": {
            "file": output_path.name,
            "format": fmt,
            "width": output_probe["basic"]["width"],
            "height": output_probe["basic"]["height"],
            "frame_count": output_probe["timing"]["frame_count"],
            "pts_span_s": output_probe["timing"]["pts_span_s"],
            "effective_fps": output_probe["timing"]["effective_fps"],
            "codec_handling": codec_handling,
            "audio": "excluded",
            "other_non_video_streams": "excluded",
        },
        "verification": verification,
    }


def print_plan(input_path: Path, source: dict, plan: dict, output: Path) -> None:
    print(f"{PROGRAM} v{VERSION}")
    print("\nSource")
    print("------")
    print(f"Input:            {input_path}")
    print(f"Dimensions:       {source['width']}x{source['height']}")
    print(f"Codec:            {source['codec_name']}")
    print(f"Pixel format:     {source['pix_fmt']}")

    print("\nOperation")
    print("---------")
    print(f"Mode:             {plan['mode']}")
    if plan["target_ar_label"] is not None:
        print(f"Target AR:        {plan['target_ar_label']}")
    if plan["target_size"] is not None:
        tw, th = plan["target_size"]
        print(f"Target size:      {tw}x{th}")
    if plan["crop"] is None:
        print("Crop:             none")
    else:
        x, y, w, h = plan["crop"]
        print(f"Crop:             {w}x{h} at x={x}, y={y}")
    if plan["roi"] is None:
        print("ROI:              not used")
    else:
        print(f"ROI:              {plan['roi']['file']}")
    if plan["filters"]:
        print(f"FFmpeg filters:   {','.join(plan['filters'])}")
    else:
        print("FFmpeg filters:   none (stream copy)")
    print(
        f"Output geometry:  {plan['output_width']}x{plan['output_height']}"
    )
    print(f"Output:           {output}")
    print(f"Provenance JSON:  {output}.json")


def write_video(
    input_path: Path,
    output_path: Path,
    fmt: str,
    source: dict,
    plan: dict,
    *,
    force: bool,
    ffmpeg: str,
    ffprobe: str,
    dry_run: bool,
) -> None:
    provenance_path = ensure_output_group_available(output_path, force)

    input_pts = probe_frame_pts(input_path, ffprobe)
    input_timing = timing_summary(input_pts)

    print("\nInput timing")
    print("------------")
    print(f"Frames:           {input_timing['frame_count']}")
    print(f"PTS span:         {input_timing['pts_span_s']:.9f} s")
    if input_timing["effective_fps"] is not None:
        print(f"Effective FPS:    {input_timing['effective_fps']:.9f}")

    output_path.parent.mkdir(parents=False, exist_ok=True)

    if dry_run:
        candidate = output_path.parent / f".{output_path.name}.candidate"
        cmd, codec_handling = build_ffmpeg_command(
            input_path, candidate, fmt, plan, ffmpeg
        )
        print("\nDry run")
        print("-------")
        print(" ".join(cmd))
        print(f"Codec handling:   {codec_handling}")
        print("No files written.")
        return

    with tempfile.TemporaryDirectory(
        prefix=f".{output_path.stem}-rescale-",
        dir=output_path.parent,
    ) as td:
        td_path = Path(td)
        candidate = td_path / output_path.name

        cmd, codec_handling = build_ffmpeg_command(
            input_path, candidate, fmt, plan, ffmpeg
        )
        run_checked(cmd, "ffmpeg")

        verification, output_probe = verify_output(
            input_timing,
            candidate,
            plan["output_width"],
            plan["output_height"],
            ffprobe,
        )

        provenance = build_provenance(
            input_path,
            output_path,
            fmt,
            source,
            input_timing,
            plan,
            codec_handling,
            verification,
            output_probe,
        )
        candidate_json = td_path / provenance_path.name
        candidate_json.write_text(
            json.dumps(provenance, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

        os.replace(candidate, output_path)
        os.replace(candidate_json, provenance_path)

    print(f"\nVideo written: {output_path}")
    print(f"JSON written:  {provenance_path}")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=(
            "ROI-aware video crop/rescale tool. "
            "The program never chooses crop position."
        )
    )
    p.add_argument("input", type=Path, help="input video")

    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--ar-crop",
        metavar="AR",
        help="crop to target aspect ratio (e.g. 16:9); no resize",
    )
    group.add_argument(
        "--ar-rescale",
        metavar="SIZE",
        help=(
            "crop to target AR then resize if needed "
            "(e.g. 1280x720 or 720p)"
        ),
    )
    group.add_argument(
        "--absolute-crop",
        action="store_true",
        help="crop exactly to roi.json; no AR adjustment and no resize",
    )

    roi_group = p.add_mutually_exclusive_group()
    roi_group.add_argument(
        "--roi",
        type=Path,
        help=(
            "explicit ROI file; honored even when source AR already matches "
            "the target AR"
        ),
    )
    roi_group.add_argument(
        "--no-roi",
        action="store_true",
        help="disable automatic working-directory roi.json lookup",
    )

    p.add_argument(
        "--format",
        choices=["mkv", "mp4"],
        help="output format (default: input format for MKV/MP4, otherwise MKV)",
    )
    p.add_argument("-o", "--output", type=Path, help="explicit output .mkv/.mp4 path")
    p.add_argument(
        "--force",
        action="store_true",
        help="replace existing video + provenance JSON only after successful verification",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="show resolved plan and FFmpeg command without writing output",
    )
    p.add_argument("--ffmpeg", default="ffmpeg")
    p.add_argument("--ffprobe", default="ffprobe")
    p.add_argument(
        "--list-presets",
        action="store_true",
        help="list resolution presets and exit",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    return p


def list_presets() -> None:
    print("Resolution presets")
    print("------------------")
    for name, (w, h) in RESOLUTION_PRESETS.items():
        g = math.gcd(w, h)
        print(f"{name:<12} {w:>5}x{h:<5}  {w//g}:{h//g}")


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    if args.list_presets:
        list_presets()
        return 0

    input_path = args.input.expanduser()
    if not input_path.is_file():
        parser.error(f"input video not found: {input_path}")
    if input_path.suffix.lower() not in VIDEO_EXTENSIONS:
        print(
            f"Warning: unrecognized video extension {input_path.suffix!r}; "
            "continuing with ffprobe.",
            file=sys.stderr,
        )

    try:
        require_executable(args.ffprobe, "video probing")
        require_executable(args.ffmpeg, "video processing")

        source = probe_video_basic(input_path, args.ffprobe)
        plan = build_plan(args, source)
        fmt = determine_format(input_path, args.output, args.format)

        if args.output is None:
            output_path = default_output_path(
                input_path,
                plan["mode"],
                fmt,
                target_size=plan["target_size"],
                target_ar=plan["target_ar"],
            )
        else:
            output_path = args.output.expanduser()
            if not output_path.is_absolute():
                output_path = Path.cwd() / output_path

        try:
            if output_path.resolve() == input_path.resolve():
                raise RescaleError("output video must not be the same path as input")
        except FileNotFoundError:
            pass

        print_plan(input_path, source, plan, output_path)

        write_video(
            input_path,
            output_path,
            fmt,
            source,
            plan,
            force=args.force,
            ffmpeg=args.ffmpeg,
            ffprobe=args.ffprobe,
            dry_run=args.dry_run,
        )
        return 0

    except FileExistsError as exc:
        print(f"Video output error: {exc}", file=sys.stderr)
        return 2
    except (RescaleError, FileNotFoundError) as exc:
        print(f"Video output error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
