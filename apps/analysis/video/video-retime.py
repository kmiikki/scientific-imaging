#!/usr/bin/env python3
"""
video-retime.py - video timing analysis, retiming and deterministic frame operations

Version 1.0

Production release highlights:
- write retimed MKV/MP4 video with stream-copy when frame operation is none
- deterministic drop/keep/add frame operations using decoded frame index
- lossless libx264 QP 0 for frame-operation re-encoding
- uniform and scaled-PTS timing modes
- automatic recording correction from vrecorder JSON + capture .pts
- legacy automatic recording correction from .log + .pts remains supported
- atomic video replacement: an existing output is not removed before a new
  candidate has been written and verified
- artifact-bound video-retime provenance JSON (<video filename>.json) is written
  with every video output
- each video + its own provenance JSON are treated as one output group
- audio and other non-video streams are intentionally excluded
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import shutil
from datetime import datetime, timezone
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Optional

PROGRAM = "video-retime.py"
VERSION = "1.0"

STANDARD_FPS = [
    ("23.976", Fraction(24000, 1001)),
    ("24", Fraction(24, 1)),
    ("25", Fraction(25, 1)),
    ("29.97", Fraction(30000, 1001)),
    ("30", Fraction(30, 1)),
    ("48", Fraction(48, 1)),
    ("50", Fraction(50, 1)),
    ("59.94", Fraction(60000, 1001)),
    ("60", Fraction(60, 1)),
    ("100", Fraction(100, 1)),
    ("120", Fraction(120, 1)),
]

@dataclass
class SourceTiming:
    path: Path
    source_type: str
    frames: int
    duration_s: float
    measured_fps: float
    metadata_fps: Optional[float] = None
    pts_s: Optional[list[float]] = None

    @property
    def has_pts(self) -> bool:
        return bool(self.pts_s and len(self.pts_s) >= 2)

@dataclass
class FrameOperation:
    mode: str = "none"
    n: Optional[int] = None

    def nominal_frame_ratio(self) -> float:
        if self.mode == "none":
            return 1.0
        if not self.n or self.n < 2:
            raise ValueError("N must be >= 2")
        if self.mode == "drop":
            return (self.n - 1) / self.n
        if self.mode == "keep":
            return 1.0 / self.n
        if self.mode == "add":
            return (self.n + 1) / self.n
        raise ValueError(f"Unknown frame operation: {self.mode}")

    def label(self) -> str:
        if self.mode == "none":
            return "none"
        names = {"drop": "drop every", "keep": "keep every", "add": "add every"}
        return f"{names[self.mode]} {self.n}"

@dataclass
class Plan:
    source: SourceTiming
    output_fps: float
    output_fps_label: str
    timing_mode: str = "uniform"
    frame_op: FrameOperation = field(default_factory=FrameOperation)

    mode: str = "normal"
    requested_capture_fps: Optional[float] = None
    measured_capture_fps: Optional[float] = None
    target_playback_fps: Optional[float] = None
    recording_correction_source: Optional[str] = None
    timing_pts_override: Optional[list[float]] = None
    timing_source_label: Optional[str] = None

    def estimated_frames_out(self) -> int:
        n = self.source.frames
        op = self.frame_op
        if op.mode == "none":
            return n
        if not op.n or op.n < 2:
            raise ValueError("N must be >= 2")
        if op.mode == "drop":
            return n - (n // op.n)
        if op.mode == "keep":
            return 1 + ((n - 1) // op.n) if n > 0 else 0
        if op.mode == "add":
            return n + (n // op.n)
        raise ValueError(op.mode)

    def nominal_speed_factor(self) -> float:
        ratio = self.frame_op.nominal_frame_ratio()
        return (self.output_fps / self.source.measured_fps) / ratio

    def exact_speed_factor(self) -> float:
        n_out = self.estimated_frames_out()
        if n_out < 2 or self.source.duration_s <= 0 or self.output_fps <= 0:
            return float("nan")
        out_duration = (n_out - 1) / self.output_fps
        return self.source.duration_s / out_duration

    def estimated_duration_s(self) -> float:
        n_out = self.estimated_frames_out()
        if n_out < 2 or self.output_fps <= 0:
            return float("nan")
        return (n_out - 1) / self.output_fps

    def set_recording_correction(self, requested: float, measured_capture: float, target: float) -> None:
        if requested <= 0 or measured_capture <= 0 or target <= 0:
            raise ValueError("FPS values must be positive")
        self.mode = "recording-correction"
        self.requested_capture_fps = requested
        self.measured_capture_fps = measured_capture
        self.target_playback_fps = target
        self.output_fps = measured_capture * target / requested
        self.output_fps_label = "recording correction"

    def clear_recording_correction(self) -> None:
        self.mode = "normal"
        self.requested_capture_fps = None
        self.measured_capture_fps = None
        self.target_playback_fps = None
        self.recording_correction_source = None
        self.timing_pts_override = None
        self.timing_source_label = None

def parse_fraction_or_float(text: str) -> tuple[float, str]:
    s = text.strip()
    if "/" in s:
        f = Fraction(s)
        if f <= 0:
            raise ValueError("FPS must be > 0")
        return float(f), f"{f.numerator}/{f.denominator}"
    value = float(s)
    if not math.isfinite(value) or value <= 0:
        raise ValueError("FPS must be > 0")
    return value, s

def parse_pts_file(path: Path) -> list[float]:
    pts_ms = []
    with path.open("r", encoding="utf-8", errors="replace") as f:
        for line in f:
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            try:
                pts_ms.append(float(s))
            except ValueError:
                pass
    if len(pts_ms) < 2:
        raise ValueError("PTS file contains fewer than two timestamps")
    base = pts_ms[0]
    return [(x - base) / 1000.0 for x in pts_ms]

def detect_delimiter(sample: str) -> str:
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t").delimiter
    except csv.Error:
        return ","

def parse_canonical_csv(path: Path) -> list[float]:
    text = path.read_text(encoding="utf-8", errors="replace")
    delim = detect_delimiter(text[:8192])
    rows = list(csv.DictReader(text.splitlines(), delimiter=delim))
    if len(rows) < 2:
        raise ValueError("CSV contains fewer than two data rows")
    if "time" not in (rows[0].keys() or []):
        raise ValueError("Canonical CSV must contain a 'time' column")
    times = [float((r.get("time") or "").strip()) for r in rows if (r.get("time") or "").strip()]
    if len(times) < 2:
        raise ValueError("CSV contains fewer than two valid time values")
    base = times[0]
    return [x - base for x in times]

def ffprobe_metadata(path: Path, exe: str = "ffprobe"):
    cmd = [exe, "-v", "error", "-select_streams", "v:0",
           "-show_entries", "stream=avg_frame_rate,nb_frames,duration",
           "-of", "default=noprint_wrappers=1:nokey=0", str(path)]
    p = subprocess.run(cmd, text=True, capture_output=True)
    if p.returncode != 0:
        return None, None, None
    data = {}
    for line in p.stdout.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            data[k.strip()] = v.strip()
    fps = None
    raw = data.get("avg_frame_rate")
    if raw and raw not in {"0/0", "N/A"}:
        try: fps = float(Fraction(raw))
        except Exception: pass
    frames = None
    raw = data.get("nb_frames")
    if raw and raw != "N/A":
        try: frames = int(raw)
        except Exception: pass
    duration = None
    raw = data.get("duration")
    if raw and raw != "N/A":
        try: duration = float(raw)
        except Exception: pass
    return fps, frames, duration

def ffprobe_frame_pts(path: Path, exe: str = "ffprobe") -> list[float]:
    cmd = [exe, "-v", "error", "-select_streams", "v:0",
           "-show_entries", "frame=best_effort_timestamp_time",
           "-of", "csv=p=0", str(path)]
    p = subprocess.run(cmd, text=True, capture_output=True)
    if p.returncode != 0:
        raise RuntimeError(p.stderr.strip() or "ffprobe frame timestamp extraction failed")
    pts = []
    for line in p.stdout.splitlines():
        s = line.strip().split(",", 1)[0].strip()
        if not s or s == "N/A":
            continue
        try: pts.append(float(s))
        except ValueError: pass
    if len(pts) < 2:
        raise ValueError("ffprobe returned fewer than two frame timestamps")
    base = pts[0]
    return [x - base for x in pts]

def timing_from_pts(path: Path, pts_s: list[float], source_type: str, metadata_fps=None):
    frames = len(pts_s)
    duration = pts_s[-1] - pts_s[0]
    if duration <= 0:
        raise ValueError("Timing duration must be > 0")
    measured = (frames - 1) / duration
    return SourceTiming(path, source_type, frames, duration, measured, metadata_fps, pts_s)

def load_source(path: Path, ffprobe_exe: str = "ffprobe") -> SourceTiming:
    suffix = path.suffix.lower()
    if suffix == ".pts":
        return timing_from_pts(path, parse_pts_file(path), "pts")
    if suffix == ".csv":
        return timing_from_pts(path, parse_canonical_csv(path), "csv")

    metadata_fps, _, _ = ffprobe_metadata(path, ffprobe_exe)

    # Raw H.264 commonly lacks usable per-frame playback timestamps.
    # If a same-stem capture .pts sidecar exists, use it as the authoritative
    # source timing instead of inventing timing from ffprobe heuristics.
    if suffix in {".h264", ".264", ".avc"}:
        pts_path = path.parent / f"{path.stem}.pts"
        if pts_path.is_file():
            return timing_from_pts(
                path,
                parse_pts_file(pts_path),
                "raw-h264+sidecar-pts",
                metadata_fps=metadata_fps,
            )

    return timing_from_pts(path, ffprobe_frame_pts(path, ffprobe_exe), "video", metadata_fps)


def ffprobe_format_info(path: Path, exe: str = "ffprobe") -> dict:
    """Return container-level duration/format information when available."""
    cmd = [
        exe, "-v", "error",
        "-show_entries", "format=format_name,duration,size,bit_rate",
        "-of", "json",
        str(path),
    ]
    p = subprocess.run(cmd, text=True, capture_output=True)
    if p.returncode != 0:
        return {}
    try:
        obj = json.loads(p.stdout)
    except Exception:
        return {}
    fmt = obj.get("format") or {}
    result = {}
    if fmt.get("format_name"):
        result["format_name"] = fmt["format_name"]
    for key in ("duration", "size", "bit_rate"):
        value = fmt.get(key)
        if value not in (None, "N/A"):
            try:
                result[key] = float(value) if key == "duration" else int(value)
            except Exception:
                result[key] = value
    return result


def parse_capture_log(path: Path) -> dict:
    """
    Parse the legacy vrecorder log fields needed for timing provenance.

    Supported fields:
      FPS
      FPS reference
      Duration
    """
    if not path.is_file():
        return {}

    result = {}
    patterns = {
        "requested_fps": re.compile(r"^\s*FPS:\s*([0-9]+(?:\.[0-9]+)?)\s*$", re.I),
        "reference_fps": re.compile(r"^\s*FPS reference:\s*([0-9]+(?:\.[0-9]+)?)\s*$", re.I),
        "requested_duration_s": re.compile(r"^\s*Duration:\s*([0-9]+(?:\.[0-9]+)?)\s*s\s*$", re.I),
    }

    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        for key, rx in patterns.items():
            m = rx.match(line)
            if m:
                result[key] = float(m.group(1))

    return result


def matching_sidecar_paths(input_path: Path) -> tuple[Path, Path, Path]:
    """Return matching .pts, .log and .rec paths using the exact input stem."""
    stem = input_path.stem
    parent = input_path.parent
    return (
        parent / f"{stem}.pts",
        parent / f"{stem}.log",
        parent / f"{stem}.rec",
    )


def matching_json_path(input_path: Path) -> Path:
    """Return same-stem JSON sidecar path."""
    return input_path.parent / f"{input_path.stem}.json"


def _positive_number(value, label: str) -> float:
    try:
        x = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be a positive number") from exc
    if not math.isfinite(x) or x <= 0:
        raise ValueError(f"{label} must be a positive number")
    return x


def load_vrecorder_json_correction(json_path: Path, input_path: Path, expected_frames: int) -> Optional[dict]:
    """
    Read the locked vrecorder JSON core needed for recording correction.

    Required for automatic correction:
      schema = "vrecorder"
      config.fps_mode = "fixed"
      config.fps_capture > 0
      config.playback_fps > 0
      capture PTS from result.pts_file or same-stem <video>.pts

    Schedule/ramp recordings are intentionally not collapsed into one
    requested capture FPS. Their actual frame timing remains in PTS, but a
    later schedule-aware correction model is required.
    """
    if not json_path.is_file():
        return None

    try:
        obj = json.loads(json_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ValueError(f"unable to parse {json_path.name}: {exc}") from exc

    if obj.get("schema") != "vrecorder":
        return None

    config = obj.get("config")
    if not isinstance(config, dict):
        raise ValueError(f"{json_path.name}: missing object config")

    fps_mode = config.get("fps_mode")
    if fps_mode != "fixed":
        if fps_mode == "schedule":
            raise ValueError(
                f"{json_path.name}: automatic recording correction currently "
                "supports vrecorder fps_mode=fixed only; schedule/ramp input "
                "must not be reduced to one fps_capture value"
            )
        raise ValueError(f"{json_path.name}: config.fps_mode must be 'fixed' for automatic correction")

    requested = _positive_number(config.get("fps_capture"), f"{json_path.name}: config.fps_capture")
    target = _positive_number(config.get("playback_fps"), f"{json_path.name}: config.playback_fps")

    result = obj.get("result") if isinstance(obj.get("result"), dict) else {}
    pts_value = result.get("pts_file")
    if pts_value:
        pts_path = Path(str(pts_value))
        if not pts_path.is_absolute():
            pts_path = json_path.parent / pts_path
    else:
        pts_path = input_path.parent / f"{input_path.stem}.pts"

    if not pts_path.is_file():
        raise ValueError(
            f"{json_path.name}: capture PTS not found: {pts_path.name}; "
            "result.pts_file may name it explicitly"
        )

    capture_pts = parse_pts_file(pts_path)
    if len(capture_pts) != expected_frames:
        raise ValueError(
            f"capture PTS frame count mismatch: {len(capture_pts)} in "
            f"{pts_path.name}, video has {expected_frames}"
        )

    measured = fps_from_pts(capture_pts)
    return {
        "requested_fps": requested,
        "measured_capture_fps": measured,
        "target_fps": target,
        "capture_pts": capture_pts,
        "pts_path": pts_path,
        "json_path": json_path,
        "metadata_kind": "vrecorder-json",
    }


def fps_from_pts(pts_s: list[float]) -> float:
    if len(pts_s) < 2:
        raise ValueError("capture PTS contains fewer than two timestamps")
    span = pts_s[-1] - pts_s[0]
    if span <= 0:
        raise ValueError("capture PTS span must be > 0")
    return (len(pts_s) - 1) / span


def load_auto_recording_correction(input_path: Path, expected_frames: int) -> dict:
    """
    Resolve recording-correction values.

    Priority:
      1. same-stem vrecorder JSON + capture PTS
      2. legacy same-stem .log + .pts

    PTS is always authoritative for measured capture timing. The value
    frame_count/requested_duration is never used as measured capture FPS.
    """
    json_path = matching_json_path(input_path)
    json_corr = load_vrecorder_json_correction(json_path, input_path, expected_frames)
    if json_corr is not None:
        return json_corr

    pts_path, log_path, _ = matching_sidecar_paths(input_path)

    missing = []
    if not log_path.is_file():
        missing.append(log_path.name)
    if not pts_path.is_file():
        missing.append(pts_path.name)
    if missing:
        raise ValueError(
            "automatic recording correction requires either a matching "
            "vrecorder JSON + capture PTS, or legacy sidecars: "
            + ", ".join(missing)
        )

    meta = parse_capture_log(log_path)
    requested = meta.get("requested_fps")
    target = meta.get("reference_fps")
    if requested is None:
        raise ValueError(f"requested capture FPS not found in {log_path.name}")
    if target is None:
        raise ValueError(f"reference playback FPS not found in {log_path.name}")

    capture_pts = parse_pts_file(pts_path)
    if len(capture_pts) != expected_frames:
        raise ValueError(
            f"capture PTS frame count mismatch: {len(capture_pts)} in "
            f"{pts_path.name}, video has {expected_frames}"
        )

    measured = fps_from_pts(capture_pts)
    return {
        "requested_fps": requested,
        "measured_capture_fps": measured,
        "target_fps": target,
        "capture_pts": capture_pts,
        "pts_path": pts_path,
        "log_path": log_path,
        "metadata_kind": "legacy-log",
    }


def analyze_timing_sources(input_path: Path, src: SourceTiming, ffprobe_exe: str = "ffprobe") -> None:
    """
    Analyze timing provenance using the current input plus same-stem sidecars.

    This is diagnostic only; it does not alter the retime plan.
    """
    # Build sidecar names from the exact filename stem. Do not use
    # Path.with_suffix() on the stem itself because camera filenames can
    # contain dots such as "..._10.0fps_...".
    pts_path, log_path, rec_path = matching_sidecar_paths(input_path)
    json_path = matching_json_path(input_path)

    fmt = ffprobe_format_info(input_path, ffprobe_exe) if input_path.suffix.lower() not in {".pts", ".csv"} else {}
    caplog = parse_capture_log(log_path)
    vrec_config = None
    if json_path.is_file():
        try:
            obj = json.loads(json_path.read_text(encoding="utf-8"))
            if obj.get("schema") == "vrecorder" and isinstance(obj.get("config"), dict):
                vrec_config = obj["config"]
        except Exception as exc:
            print(f"\nJSON sidecar error: {exc}")

    sidecar_pts = None
    if pts_path.is_file():
        try:
            sidecar_pts = parse_pts_file(pts_path)
        except Exception as exc:
            print(f"\nCapture PTS sidecar error: {exc}")

    print("\nTiming source analysis")
    print("======================")

    print("\nCurrent input timing")
    print("--------------------")
    print(f"Input:                       {input_path}")
    print(f"Input type:                  {src.source_type}")
    if input_path.suffix.lower() in {".h264", ".264", ".avc"}:
        print("Timing reliability:          raw H.264; ffprobe playback timing may be heuristic")
    else:
        print("Timing reliability:          container/PTS-derived")
    print(f"Frames from current timing:  {src.frames}")
    print(f"PTS span first-to-last:      {src.duration_s:.6f} s")
    if input_path.suffix.lower() in {".h264", ".264", ".avc"}:
        print(f"PTS-derived source rate:     {src.measured_fps:.9f} fps")
    elif input_path.suffix.lower() in {".pts", ".csv"}:
        print(f"PTS-derived rate:            {src.measured_fps:.9f} fps")
    else:
        print(f"PTS-derived playback FPS:    {src.measured_fps:.9f}")
    if src.metadata_fps is not None:
        if input_path.suffix.lower() in {".h264", ".264", ".avc"}:
            print(f"ffprobe-reported FPS:        {src.metadata_fps:.9f} (heuristic)")
        else:
            print(f"Metadata playback FPS:       {src.metadata_fps:.9f}")
    if "duration" in fmt:
        print(f"Container duration:          {fmt['duration']:.6f} s")
    if "format_name" in fmt:
        print(f"Container/format:            {fmt['format_name']}")

    print("\nCapture setup metadata")
    print("----------------------")
    if vrec_config is not None:
        print(f"vrecorder JSON:              {json_path.name}")
        print(f"FPS mode:                    {vrec_config.get('fps_mode', 'not available')}")
        if vrec_config.get("fps_capture") is not None:
            print(f"Requested capture FPS:       {float(vrec_config['fps_capture']):.9f}")
        else:
            print("Requested capture FPS:       not available")
        if vrec_config.get("duration_s") is not None:
            print(f"Requested duration:          {float(vrec_config['duration_s']):.6f} s")
        else:
            print("Requested duration:          not available")
        if vrec_config.get("playback_fps") is not None:
            print(f"Reference playback FPS:      {float(vrec_config['playback_fps']):.9f}")
        else:
            print("Reference playback FPS:      not available")
    else:
        if log_path.is_file():
            print(f"Log sidecar:                 {log_path.name}")
        else:
            print("Log sidecar:                 not found")
        if caplog.get("requested_fps") is not None:
            print(f"Requested capture FPS:       {caplog['requested_fps']:.9f}")
        else:
            print("Requested capture FPS:       not available")
        if caplog.get("requested_duration_s") is not None:
            print(f"Requested duration:          {caplog['requested_duration_s']:.6f} s")
        else:
            print("Requested duration:          not available")
        if caplog.get("reference_fps") is not None:
            print(f"Reference playback FPS:      {caplog['reference_fps']:.9f}")
        else:
            print("Reference playback FPS:      not available")

    print("\nCapture timing from PTS sidecar")
    print("-------------------------------")
    if sidecar_pts is None:
        print("PTS sidecar:                 not found / unavailable")
    else:
        n = len(sidecar_pts)
        first_last = sidecar_pts[-1] - sidecar_pts[0]
        intervals = [b - a for a, b in zip(sidecar_pts[:-1], sidecar_pts[1:])]
        mean_delta = sum(intervals) / len(intervals)
        measured_capture = 1.0 / mean_delta
        record_estimate = first_last + mean_delta

        print(f"PTS sidecar:                 {pts_path.name}")
        print(f"Frames:                      {n}")
        print(f"Intervals:                   {len(intervals)}")
        print(f"PTS span first-to-last:      {first_last:.6f} s")
        print(f"Mean capture interval:       {mean_delta * 1000.0:.9f} ms")
        print(f"Measured capture FPS:        {measured_capture:.9f}")
        print(f"Record time incl. last interval: {record_estimate:.6f} s")

    if vrec_config is not None and vrec_config.get("fps_mode") == "fixed":
        requested = vrec_config.get("fps_capture")
        requested_duration = vrec_config.get("duration_s")
        reference = vrec_config.get("playback_fps")
    else:
        requested = caplog.get("requested_fps")
        requested_duration = caplog.get("requested_duration_s")
        reference = caplog.get("reference_fps")

    print("\nDerived comparison")
    print("------------------")
    have_any = False

    if sidecar_pts is not None and requested and reference:
        intervals = [b - a for a, b in zip(sidecar_pts[:-1], sidecar_pts[1:])]
        measured_capture = 1.0 / (sum(intervals) / len(intervals))
        pts_based_output = measured_capture * reference / requested
        print(f"PTS-based corrected output:  {pts_based_output:.9f} fps")
        have_any = True

    if sidecar_pts is not None and requested_duration and requested and reference:
        frame_count = len(sidecar_pts)
        frame_count_rate = frame_count / requested_duration
        fixed_output = frame_count_rate * reference / requested
        print(f"Frames/requested duration:   {frame_count_rate:.9f} fps")
        print(f"Old fixed-duration output:   {fixed_output:.9f} fps")
        have_any = True

    if src.metadata_fps is not None:
        print(f"Current metadata playback:   {src.metadata_fps:.9f} fps")
        have_any = True

    if sidecar_pts is not None and requested and reference and src.metadata_fps is not None:
        intervals = [b - a for a, b in zip(sidecar_pts[:-1], sidecar_pts[1:])]
        measured_capture = 1.0 / (sum(intervals) / len(intervals))
        pts_based_output = measured_capture * reference / requested
        print(f"Metadata - PTS method diff:  {src.metadata_fps - pts_based_output:+.9f} fps")

    if sidecar_pts is not None and requested_duration and requested and reference and src.metadata_fps is not None:
        fixed_output = (len(sidecar_pts) / requested_duration) * reference / requested
        print(f"Metadata - fixed method diff:{src.metadata_fps - fixed_output:+.9f} fps")

    if not have_any:
        print("Not enough timing provenance data for comparison.")

    print("\nSidecars")
    print("--------")
    print(f"PTS:                         {'yes' if pts_path.is_file() else 'no'}")
    print(f"JSON:                        {'yes' if json_path.is_file() else 'no'}")
    print(f"LOG:                         {'yes' if log_path.is_file() else 'no'}")
    print(f"REC:                         {'yes' if rec_path.is_file() else 'no'}")



def generate_uniform_timeline(plan: Plan) -> list[float]:
    """Generate output timestamps in seconds with a constant frame interval."""
    n = plan.estimated_frames_out()
    if n < 1:
        raise ValueError("Output frame count must be >= 1")
    if plan.output_fps <= 0:
        raise ValueError("Output FPS must be > 0")
    step = 1.0 / plan.output_fps
    return [i * step for i in range(n)]


def scaled_pts_source(plan: Plan) -> tuple[list[float], float, str]:
    """Return timestamps, effective FPS and provenance for scaled-PTS timing."""
    if plan.timing_pts_override is not None:
        pts = plan.timing_pts_override
        return pts, fps_from_pts(pts), plan.timing_source_label or "PTS override"
    if not plan.source.has_pts:
        raise ValueError("scaled-pts timeline requires source PTS")
    return plan.source.pts_s, plan.source.measured_fps, "input PTS"


def generate_scaled_pts_timeline(plan: Plan) -> list[float]:
    """
    Scale source PTS while preserving every relative interval.

    The output average FPS is the plan output FPS:
        scale = source_measured_fps / output_fps
        new_pts = old_pts * scale

    Frame add/drop/keep is intentionally not supported here yet because those
    operations require separate timestamp-selection/duplication semantics.
    """
    if plan.frame_op.mode != "none":
        raise ValueError(
            "scaled-pts timeline currently requires frame operation 'none'"
        )
    if plan.output_fps <= 0:
        raise ValueError("Output FPS must be > 0")

    source_pts, source_fps, _ = scaled_pts_source(plan)
    scale = source_fps / plan.output_fps
    base = source_pts[0]
    return [(t - base) * scale for t in source_pts]


def generate_output_timeline(plan: Plan) -> list[float]:
    if plan.timing_mode == "uniform":
        return generate_uniform_timeline(plan)
    if plan.timing_mode == "scaled-pts":
        return generate_scaled_pts_timeline(plan)
    raise ValueError(f"Unknown timing mode: {plan.timing_mode}")


def timeline_stats(pts_s: list[float]) -> dict:
    if not pts_s:
        raise ValueError("Timeline is empty")

    result = {
        "frames": len(pts_s),
        "first_s": pts_s[0],
        "last_s": pts_s[-1],
        "span_s": pts_s[-1] - pts_s[0],
    }

    if len(pts_s) >= 2:
        deltas = [b - a for a, b in zip(pts_s[:-1], pts_s[1:])]
        mean_delta = sum(deltas) / len(deltas)
        result.update({
            "intervals": len(deltas),
            "mean_delta_s": mean_delta,
            "min_delta_s": min(deltas),
            "max_delta_s": max(deltas),
            "effective_fps": 1.0 / mean_delta if mean_delta > 0 else float("nan"),
        })
    else:
        result.update({
            "intervals": 0,
            "mean_delta_s": float("nan"),
            "min_delta_s": float("nan"),
            "max_delta_s": float("nan"),
            "effective_fps": float("nan"),
        })

    return result


def print_timeline_summary(plan: Plan, pts_s: list[float]) -> None:
    st = timeline_stats(pts_s)

    print("\nGenerated output timeline")
    print("=========================")
    print(f"Timing mode:              {plan.timing_mode}")
    print(f"Frames:                   {st['frames']}")
    print(f"Intervals:                {st['intervals']}")
    print(f"First PTS:                {st['first_s']:.9f} s")
    print(f"Last PTS:                 {st['last_s']:.9f} s")
    print(f"PTS span first-to-last:   {st['span_s']:.9f} s")

    if st["intervals"] > 0:
        print(f"Mean interval:            {st['mean_delta_s'] * 1000.0:.9f} ms")
        print(f"Min interval:             {st['min_delta_s'] * 1000.0:.9f} ms")
        print(f"Max interval:             {st['max_delta_s'] * 1000.0:.9f} ms")
        print(f"Effective output FPS:     {st['effective_fps']:.9f}")

    if plan.timing_mode == "scaled-pts":
        _, source_fps, source_label = scaled_pts_source(plan)
        scale = source_fps / plan.output_fps
        print(f"PTS scale factor:         {scale:.12f}")
        print(f"PTS timing source:        {source_label}")
        print("Relative source timing:   preserved")
    else:
        print("Relative source timing:   replaced by uniform intervals")


def frame_operation_slug(op: FrameOperation) -> str:
    if op.mode == "none":
        return ""
    return f"-{op.mode}{op.n}"


def default_pts_output_path(
    input_path: Path,
    timing_mode: str,
    frame_op: Optional[FrameOperation] = None,
) -> Path:
    suffix = frame_operation_slug(frame_op or FrameOperation())
    return input_path.with_name(
        f"{input_path.stem}-retime-{timing_mode}{suffix}.pts"
    )


def write_mkvtimestamp_v2(path: Path, pts_s: list[float], force: bool = False) -> None:
    if path.exists() and not force:
        raise FileExistsError(
            f"output exists: {path} (use --force to overwrite)"
        )

    with path.open("w", encoding="utf-8", newline="\n") as f:
        f.write("# timecode format v2\n")
        for t in pts_s:
            f.write(f"{t * 1000.0:.6f}\n")


def preview_timeline_edges(pts_s: list[float], count: int = 5) -> None:
    n = len(pts_s)
    count = max(1, min(count, n))

    print("\nTimeline preview")
    print("----------------")
    print("First timestamps:")
    for i in range(count):
        print(f"  {i + 1:6d}: {pts_s[i] * 1000.0:15.6f} ms")

    if n > count * 2:
        print("  ...")

    start = max(count, n - count)
    if start < n:
        print("Last timestamps:")
        for i in range(start, n):
            print(f"  {i + 1:6d}: {pts_s[i] * 1000.0:15.6f} ms")



def default_video_output_path(
    input_path: Path,
    timing_mode: str,
    fmt: str,
    frame_op: Optional[FrameOperation] = None,
) -> Path:
    suffix = frame_operation_slug(frame_op or FrameOperation())
    return input_path.with_name(
        f"{input_path.stem}-retime-{timing_mode}{suffix}.{fmt}"
    )


def resolve_video_output(args, parser) -> tuple[Path, str]:
    """Resolve output path and format for --write-video."""
    fmt = args.output_format

    if args.output is not None:
        suffix = args.output.suffix.lower()
        if suffix not in {".mkv", ".mp4"}:
            parser.error("--output must end in .mkv or .mp4")
        suffix_fmt = suffix[1:]
        if fmt is not None and fmt != suffix_fmt:
            parser.error("--format conflicts with --output filename extension")
        fmt = suffix_fmt
        out = args.output
    else:
        fmt = fmt or "mkv"
        out = default_video_output_path(args.input, args.timing, fmt)

    return out, fmt


def output_json_path(video_path: Path) -> Path:
    """Return artifact-bound provenance path, e.g. foo.mkv -> foo.mkv.json."""
    return video_path.with_name(video_path.name + ".json")


def ensure_output_group_available(video_path: Path, force: bool) -> Path:
    """Check video + artifact-bound provenance JSON without deleting either."""
    video_path.parent.mkdir(parents=True, exist_ok=True)
    json_path = output_json_path(video_path)

    for path in (video_path, json_path):
        if path.exists() and path.is_dir():
            raise IsADirectoryError(f"output path is a directory: {path}")

    existing = [p for p in (video_path, json_path) if p.exists()]
    if existing and not force:
        names = ", ".join(p.name for p in existing)
        raise FileExistsError(
            f"output group already exists: {names} (use --force to replace after successful verification)"
        )
    return json_path


def mkvmerge_first_video_track(input_path: Path, exe: str = "mkvmerge") -> int:
    """Return the first video track ID reported by mkvmerge -J."""
    cmd = [exe, "-J", str(input_path)]
    p = subprocess.run(cmd, text=True, capture_output=True)
    if p.returncode != 0:
        raise RuntimeError(
            p.stderr.strip() or p.stdout.strip() or "mkvmerge identification failed"
        )
    try:
        obj = json.loads(p.stdout)
    except Exception as exc:
        raise RuntimeError(f"unable to parse mkvmerge JSON identification: {exc}") from exc

    for track in obj.get("tracks", []):
        if track.get("type") == "video":
            return int(track["id"])
    raise RuntimeError("no video track found by mkvmerge")


def require_executable(exe: str, purpose: str) -> None:
    if shutil.which(exe) is None:
        hint = ""
        if Path(exe).name == "mkvmerge":
            hint = " Install on Ubuntu/Debian with: sudo apt install mkvtoolnix"
        elif Path(exe).name in {"ffmpeg", "ffprobe"}:
            hint = " Install on Ubuntu/Debian with: sudo apt install ffmpeg"
        raise FileNotFoundError(f"{exe} not found; required for {purpose}.{hint}")


def ffmpeg_has_encoder(ffmpeg_exe: str, encoder: str) -> bool:
    cmd = [ffmpeg_exe, "-hide_banner", "-loglevel", "error", "-encoders"]
    p = subprocess.run(cmd, text=True, capture_output=True)
    if p.returncode != 0:
        return False
    return re.search(rf"\b{re.escape(encoder)}\b", p.stdout) is not None


def ffprobe_count_video_frames(path: Path, exe: str = "ffprobe") -> int:
    cmd = [
        exe, "-v", "error",
        "-select_streams", "v:0",
        "-count_frames",
        "-show_entries", "stream=nb_read_frames",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(path),
    ]
    p = subprocess.run(cmd, text=True, capture_output=True)
    if p.returncode == 0:
        for line in p.stdout.splitlines():
            s = line.strip()
            if s and s != "N/A":
                try:
                    return int(s)
                except ValueError:
                    pass

    # Reliable but slower fallback.
    return len(ffprobe_frame_pts(path, exe))


def frame_select_expression(op: FrameOperation) -> str:
    """
    Return an ffmpeg select expression for deterministic decoded-frame indexing.

    ffmpeg's n is zero-based:
      drop N: remove 1-based N, 2N, 3N, ...
      keep N: keep zero-based 0, N, 2N, ...
    """
    if not op.n or op.n < 2:
        raise ValueError("frame-operation N must be >= 2")
    if op.mode == "drop":
        return f"mod(n+1\\,{op.n})"
    if op.mode == "keep":
        return f"not(mod(n\\,{op.n}))"
    raise ValueError(f"frame selection not implemented for operation: {op.mode}")


def frame_duplicate_filter(op: FrameOperation, fps: float) -> str:
    """
    Return an ffmpeg filter chain that duplicates each Nth frame once.

    For zero-based input frame index n, shifting source frame n to output slot
      n + floor(n / N)
    leaves one empty slot after source frames N, 2N, 3N, ... in 1-based
    numbering. The fps filter fills each gap by repeating the preceding frame.
    """
    if op.mode != "add" or not op.n or op.n < 2:
        raise ValueError("duplicate filter requires add operation with N >= 2")
    if not math.isfinite(fps) or fps <= 0:
        raise ValueError("output FPS must be > 0")
    rate = f"{fps:.12f}".rstrip("0").rstrip(".")
    return f"setpts=(N+floor(N/{op.n}))/{rate}/TB,fps={rate}"


def encode_frame_operation(
    input_path: Path,
    output_path: Path,
    plan: Plan,
    ffmpeg_exe: str = "ffmpeg",
    ffprobe_exe: str = "ffprobe",
) -> None:
    """
    Decode, apply one deterministic frame operation, and re-encode losslessly.

    drop/keep:
        select frames by decoded zero-based frame index.

    add:
        duplicate every Nth 1-based frame once, immediately after itself.

    Stream-copy cannot safely implement arbitrary frame operations on
    inter-dependent H.264 frames, therefore QP 0 libx264 is used here.
    """
    if plan.frame_op.mode not in {"drop", "keep", "add"}:
        raise ValueError("frame-operation encoding supports drop/keep/add only")

    if not ffmpeg_has_encoder(ffmpeg_exe, "libx264"):
        raise RuntimeError(
            "ffmpeg does not provide the libx264 encoder required for "
            "lossless frame-operation output"
        )

    if plan.frame_op.mode in {"drop", "keep"}:
        vf = f"select={frame_select_expression(plan.frame_op)}"
        label = "ffmpeg frame selection"
    else:
        vf = frame_duplicate_filter(plan.frame_op, plan.output_fps)
        label = "ffmpeg frame duplication"

    cmd = [
        ffmpeg_exe,
        "-hide_banner",
        "-loglevel", "warning",
        "-i", str(input_path),
        "-map", "0:v:0",
        "-vf", vf,
        "-fps_mode", "passthrough",
        "-an", "-sn", "-dn",
        "-map_metadata", "-1",
        "-c:v", "libx264",
        "-qp", "0",
        "-preset", "medium",
        "-y",
        str(output_path),
    ]
    run_command(cmd, label)

    actual = ffprobe_count_video_frames(output_path, ffprobe_exe)
    expected = plan.estimated_frames_out()

    print("\nFrame-operation verification")
    print("----------------------------")
    print(f"Frame operation:           {plan.frame_op.label()}")
    print(f"Output frames:             {actual}")
    print(f"Expected frames:           {expected}")
    print(f"Frame count check:         {'OK' if actual == expected else 'MISMATCH'}")

    if actual != expected:
        raise RuntimeError(
            f"frame-operation count mismatch: got {actual}, expected {expected}"
        )


def run_command(cmd: list[str], label: str) -> None:
    print(f"\n{label}")
    print("-" * len(label))
    print(" ".join(str(x) for x in cmd))
    p = subprocess.run(cmd)
    if p.returncode != 0:
        raise RuntimeError(f"{label} failed with exit code {p.returncode}")


def mux_retimed_mkv(
    input_path: Path,
    output_path: Path,
    pts_path: Path,
    mkvmerge_exe: str = "mkvmerge",
) -> None:
    """
    Mux only the first video track and replace its timestamps.

    Matroska timestamp scale is forced to 1000 ns (1 us) so scaled-PTS jitter
    is not rounded to mkvmerge's usual 1 ms video timestamp precision.
    Audio, subtitles, buttons, attachments, chapters and tags are not copied.
    """
    tid = mkvmerge_first_video_track(input_path, mkvmerge_exe)
    cmd = [
        mkvmerge_exe,
        "--timestamp-scale", "1000",
        "-o", str(output_path),
        "--video-tracks", str(tid),
        "--no-audio",
        "--no-subtitles",
        "--no-buttons",
        "--no-attachments",
        "--no-chapters",
        "--no-track-tags",
        "--no-global-tags",
        "--timestamps", f"{tid}:{pts_path}",
        str(input_path),
    ]
    run_command(cmd, "mkvmerge")


def remux_mkv_to_mp4(
    input_mkv: Path,
    output_mp4: Path,
    ffmpeg_exe: str = "ffmpeg",
) -> None:
    """Stream-copy the retimed first video stream to MP4; no audio is copied."""
    cmd = [
        ffmpeg_exe,
        "-hide_banner",
        "-loglevel", "warning",
        "-i", str(input_mkv),
        "-map", "0:v:0",
        "-c:v", "copy",
        "-an", "-sn", "-dn",
        "-movflags", "+faststart",
        str(output_mp4),
    ]
    run_command(cmd, "ffmpeg MP4 remux")


def verify_written_video(
    output_path: Path,
    expected_pts: list[float],
    ffprobe_exe: str = "ffprobe",
) -> dict:
    """Verify frame count strictly and record timing differences."""
    print("\nOutput verification")
    print("-------------------")
    try:
        out = load_source(output_path, ffprobe_exe)
    except Exception as exc:
        raise RuntimeError(f"unable to read output timing: {exc}") from exc

    expected = timeline_stats(expected_pts)
    frame_ok = out.frames == expected["frames"]
    span_diff = out.duration_s - expected["span_s"]
    fps_diff = out.measured_fps - expected["effective_fps"]

    print(f"Output:                    {output_path}")
    print(f"Frames:                    {out.frames} (expected {expected['frames']})")
    print(f"PTS span:                  {out.duration_s:.9f} s")
    print(f"Expected PTS span:         {expected['span_s']:.9f} s")
    print(f"PTS span difference:       {span_diff:+.9f} s")
    print(f"Effective FPS:             {out.measured_fps:.9f}")
    print(f"Expected effective FPS:    {expected['effective_fps']:.9f}")
    print(f"FPS difference:            {fps_diff:+.9f}")
    print(f"Frame count check:         {'OK' if frame_ok else 'MISMATCH'}")

    if not frame_ok:
        raise RuntimeError(
            f"output frame count mismatch: got {out.frames}, expected {expected['frames']}"
        )

    return {
        "ok": True,
        "frame_count": out.frames,
        "expected_frame_count": expected["frames"],
        "pts_span_s": out.duration_s,
        "expected_pts_span_s": expected["span_s"],
        "pts_span_difference_s": span_diff,
        "effective_fps": out.measured_fps,
        "expected_effective_fps": expected["effective_fps"],
        "fps_difference": fps_diff,
    }


def build_retime_provenance(
    plan: Plan,
    output_path: Path,
    fmt: str,
    expected_pts: list[float],
    verification: dict,
) -> dict:
    expected = timeline_stats(expected_pts)
    frame_op = {
        "mode": plan.frame_op.mode,
        "n": plan.frame_op.n,
    }
    recording_correction = None
    if plan.mode == "recording-correction":
        recording_correction = {
            "requested_capture_fps": plan.requested_capture_fps,
            "measured_capture_fps": plan.measured_capture_fps,
            "target_playback_fps": plan.target_playback_fps,
            "corrected_output_fps": plan.output_fps,
            "source": plan.recording_correction_source,
            "capture_timing_source": plan.timing_source_label,
        }

    return {
        "schema": "video-retime",
        "schema_version": 1,
        "program": PROGRAM,
        "program_version": VERSION,
        "created_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "input": {
            "file": plan.source.path.name,
            "source_type": plan.source.source_type,
            "frame_count": plan.source.frames,
            "pts_span_s": plan.source.duration_s,
            "measured_fps": plan.source.measured_fps,
            "metadata_fps": plan.source.metadata_fps,
        },
        "operation": {
            "mode": plan.mode,
            "timing_mode": plan.timing_mode,
            "output_fps": plan.output_fps,
            "output_fps_label": plan.output_fps_label,
            "frame_operation": frame_op,
            "recording_correction": recording_correction,
        },
        "output": {
            "file": output_path.name,
            "format": fmt,
            "frame_count": expected["frames"],
            "pts_span_s": expected["span_s"],
            "effective_fps": expected["effective_fps"],
            "codec_handling": (
                "stream-copy" if plan.frame_op.mode == "none" else "libx264-qp0"
            ),
            "audio": "excluded",
            "other_non_video_streams": "excluded",
            "mkv_timestamp_precision_us": 1,
        },
        "verification": verification,
    }


def write_retimed_video(
    plan: Plan,
    output_path: Path,
    fmt: str,
    force: bool = False,
    mkvmerge_exe: str = "mkvmerge",
    ffmpeg_exe: str = "ffmpeg",
    ffprobe_exe: str = "ffprobe",
) -> None:
    """
    Write a retimed video atomically.

    The final output path is not touched until a candidate file has been
    written and verified. With --force, an existing output is replaced only
    after successful verification.

    frame_op none:
        stream-copy the original video frames; no re-encoding.

    frame_op drop/keep/add:
        decode -> deterministic frame operation -> lossless libx264 QP 0,
        then apply the generated output timestamps.

    Audio and all other non-video streams are excluded.
    """
    if plan.source.path.suffix.lower() in {".pts", ".csv"}:
        raise ValueError("--write-video requires a video input, not .pts/.csv")
    if plan.frame_op.mode not in {"none", "drop", "keep", "add"}:
        raise ValueError(f"unsupported frame operation: {plan.frame_op.mode}")
    if plan.frame_op.mode != "none" and plan.timing_mode != "uniform":
        raise ValueError(
            "frame-operation video writing requires --timing uniform"
        )
    if fmt not in {"mkv", "mp4"}:
        raise ValueError("video output format must be mkv or mp4")

    try:
        input_resolved = plan.source.path.resolve()
        output_resolved = output_path.resolve()
        if output_resolved == input_resolved:
            raise ValueError("output video must not be the same path as the input video")
    except FileNotFoundError:
        pass

    require_executable(mkvmerge_exe, "MKV timestamp muxing")
    require_executable(ffprobe_exe, "output verification")
    if fmt == "mp4" or plan.frame_op.mode != "none":
        require_executable(ffmpeg_exe, "video processing")

    provenance_path = ensure_output_group_available(output_path, force)
    pts_out = generate_output_timeline(plan)

    print_timeline_summary(plan, pts_out)
    print("\nVideo output")
    print("------------")
    print(f"Format:                    {fmt.upper()}")
    print(f"Output:                    {output_path}")
    print(f"Provenance JSON:           {provenance_path}")
    if plan.frame_op.mode == "none":
        print("Video codec:               stream copy (no re-encoding)")
    else:
        print("Video codec:               libx264 lossless (QP 0)")
        print("Frame processing:          decoded frame index")
        print(f"Frame operation:           {plan.frame_op.label()}")
        if plan.frame_op.mode == "add":
            print("Duplicate placement:       immediately after each Nth frame")
    print("Audio:                     excluded")
    print("Other non-video streams:   excluded")
    print("MKV timestamp precision:   1 us")
    print("Output replacement:        atomic after successful verification")

    # Keep candidate video in the same directory/filesystem as the final
    # output so os.replace() is atomic.
    with tempfile.TemporaryDirectory(
        prefix=f".{output_path.stem}-retime-",
        dir=output_path.parent,
    ) as td:
        td_path = Path(td)
        pts_path = td_path / "retime.pts"
        write_mkvtimestamp_v2(pts_path, pts_out, force=True)

        mux_input = plan.source.path
        if plan.frame_op.mode in {"drop", "keep", "add"}:
            processed_mkv = td_path / "processed-frames.mkv"
            encode_frame_operation(
                plan.source.path,
                processed_mkv,
                plan,
                ffmpeg_exe=ffmpeg_exe,
                ffprobe_exe=ffprobe_exe,
            )
            mux_input = processed_mkv

        candidate = td_path / output_path.name
        if fmt == "mkv":
            mux_retimed_mkv(mux_input, candidate, pts_path, mkvmerge_exe)
        else:
            temp_mkv = td_path / "retimed.mkv"
            mux_retimed_mkv(mux_input, temp_mkv, pts_path, mkvmerge_exe)
            remux_mkv_to_mp4(temp_mkv, candidate, ffmpeg_exe)

        verification = verify_written_video(candidate, pts_out, ffprobe_exe)
        provenance = build_retime_provenance(
            plan, output_path, fmt, pts_out, verification
        )
        candidate_json = td_path / provenance_path.name
        candidate_json.write_text(
            json.dumps(provenance, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

        # Primary artifact first, then metadata. Existing files remain intact
        # until these replacements occur.
        os.replace(candidate, output_path)
        os.replace(candidate_json, provenance_path)

    print(f"\nVideo written: {output_path}")
    print(f"JSON written:  {provenance_path}")


def fmt_duration(seconds: float) -> str:
    if not math.isfinite(seconds):
        return "n/a"
    if seconds < 60:
        return f"{seconds:.3f} s"
    minutes, s = divmod(seconds, 60)
    if minutes < 60:
        return f"{int(minutes)} min {s:.3f} s"
    hours = int(minutes // 60)
    minutes = int(minutes % 60)
    return f"{hours} h {minutes} min {s:.3f} s"

def print_source(src: SourceTiming) -> None:
    print("\nSource")
    print("------")
    print(f"Input:            {src.path}")
    print(f"Type:             {src.source_type}")
    print(f"Frames:           {src.frames}")
    print(f"Duration:         {src.duration_s:.6f} s")
    print(f"Measured FPS:     {src.measured_fps:.9f}")
    if src.metadata_fps is not None:
        print(f"Metadata FPS:     {src.metadata_fps:.9f}")
    print(f"PTS available:    {'yes' if src.has_pts else 'no'}")

def print_plan(plan: Plan) -> None:
    print("\nCurrent plan")
    print("------------")
    print(f"Mode:             {plan.mode}")
    print(f"Timing mode:      {plan.timing_mode}")
    print(f"Output FPS:       {plan.output_fps:.9f}  ({plan.output_fps_label})")
    print(f"Frame operation:  {plan.frame_op.label()}")
    print(f"Frames:           {plan.source.frames} -> {plan.estimated_frames_out()}")

    if plan.mode == "recording-correction":
        correction_factor = plan.measured_capture_fps / plan.requested_capture_fps
        timeline_scale = plan.requested_capture_fps / plan.target_playback_fps
        requested_speed = plan.target_playback_fps / plan.requested_capture_fps
        input_to_output_speed = plan.exact_speed_factor()

        print()
        print("Recording correction")
        print("--------------------")
        print(f"Requested capture FPS:       {plan.requested_capture_fps:.6f}")
        print(f"Measured capture FPS:        {plan.measured_capture_fps:.6f}")
        print(f"Target playback FPS:         {plan.target_playback_fps:.6f}")
        print(f"Capture correction factor:   {correction_factor:.9f}")
        if requested_speed > 1:
            print(f"Requested playback change:   {requested_speed:.6f} x speedup")
        elif requested_speed < 1:
            print(f"Requested playback change:   {1/requested_speed:.6f} x slowdown")
        else:
            print("Requested playback change:   unchanged speed")
        print(f"Timeline scale factor:       {timeline_scale:.9f}")
        print(f"Corrected output FPS:        {plan.output_fps:.9f}")
        if plan.recording_correction_source:
            print(f"Correction source:           {plan.recording_correction_source}")
        if plan.timing_source_label:
            print(f"Capture timing source:       {plan.timing_source_label}")

        print()
        print("Input timing")
        print("------------")
        print(f"Current input FPS:           {plan.source.measured_fps:.9f}")
        print(f"Output playback FPS:         {plan.output_fps:.9f}")
        print(f"Input-to-output speed:       {input_to_output_speed:.9f} x")
        if input_to_output_speed < 1:
            print(f"Input-to-output change:      {1/input_to_output_speed:.6f} x slowdown")
        elif input_to_output_speed > 1:
            print(f"Input-to-output change:      {input_to_output_speed:.6f} x speedup")
        else:
            print("Input-to-output change:      unchanged speed")
        print(f"Input duration:              {fmt_duration(plan.source.duration_s)}")
        print(f"Output duration:             {fmt_duration(plan.estimated_duration_s())}")
        return

    print(f"Nominal speed:    {plan.nominal_speed_factor():.9f} x")
    print(f"Exact speed:      {plan.exact_speed_factor():.9f} x")
    exact = plan.exact_speed_factor()
    if exact < 1:
        print(f"Equivalent:       {1/exact:.6f} x slowdown")
    elif exact > 1:
        print(f"Equivalent:       {exact:.6f} x speedup")
    else:
        print("Equivalent:       unchanged speed")
    print(f"Duration:         {fmt_duration(plan.source.duration_s)} -> {fmt_duration(plan.estimated_duration_s())}")

def speed_table(plan: Plan, max_n: int = 12) -> None:
    print("\nPossible frame operations with current output FPS")
    print("-------------------------------------------------")
    print(f"Source measured FPS: {plan.source.measured_fps:.9f}")
    print(f"Output FPS:          {plan.output_fps:.9f}\n")
    print(f"{'Operation':<20} {'Frames out':>10} {'Nominal':>14} {'Exact':>14}")
    print("-" * 64)
    ops = [FrameOperation("none")]
    for mode in ("drop", "keep", "add"):
        for n in range(2, max_n + 1):
            ops.append(FrameOperation(mode, n))
    old = plan.frame_op
    try:
        for op in ops:
            plan.frame_op = op
            print(f"{op.label():<20} {plan.estimated_frames_out():10d} "
                  f"{plan.nominal_speed_factor():14.9f} {plan.exact_speed_factor():14.9f}")
    finally:
        plan.frame_op = old

def choose_fps(plan: Plan) -> None:
    print("\nOutput FPS")
    print("----------")
    print("  s  source measured FPS")
    for i, (label, frac) in enumerate(STANDARD_FPS, 1):
        print(f" {i:2d}  {label:<8} ({frac.numerator}/{frac.denominator})")
    print("  c  custom decimal or rational (e.g. 12.5 or 30000/1001)")
    print("  b  back")
    while True:
        choice = input("Choice: ").strip().lower()
        if choice == "b": return
        if choice == "s":
            plan.clear_recording_correction()
            plan.output_fps = plan.source.measured_fps
            plan.output_fps_label = "source measured"
            return
        if choice == "c":
            try:
                fps, label = parse_fraction_or_float(input("Custom FPS: "))
            except Exception as exc:
                print(f"Error: {exc}")
                continue
            plan.clear_recording_correction()
            plan.output_fps, plan.output_fps_label = fps, label
            return
        try:
            idx = int(choice)
            if 1 <= idx <= len(STANDARD_FPS):
                label, frac = STANDARD_FPS[idx-1]
                plan.clear_recording_correction()
                plan.output_fps = float(frac)
                plan.output_fps_label = f"{label} preset"
                return
        except ValueError:
            pass
        print("Invalid choice.")

def choose_frame_operation(plan: Plan) -> None:
    print("\nFrame operation\n---------------")
    print("  0  none\n  1  drop every N\n  2  keep every N\n  3  add/duplicate every N\n  b  back")
    mapping = {"0":"none","1":"drop","2":"keep","3":"add"}
    while True:
        choice = input("Choice: ").strip().lower()
        if choice == "b": return
        if choice not in mapping:
            print("Invalid choice."); continue
        mode = mapping[choice]
        if mode == "none":
            plan.frame_op = FrameOperation(); return
        try:
            n = int(input("N (>=2): ").strip())
            if n < 2: raise ValueError
        except ValueError:
            print("N must be an integer >= 2."); continue
        plan.frame_op = FrameOperation(mode, n)
        return

def choose_timing_mode(plan: Plan) -> None:
    print("\nTiming mode\n-----------")
    print("  1  uniform intervals\n  2  scale source PTS\n  b  back")
    while True:
        choice = input("Choice: ").strip().lower()
        if choice == "b": return
        if choice == "1":
            plan.timing_mode = "uniform"; return
        if choice == "2":
            if plan.frame_op.mode != "none":
                print("scaled-PTS + frame operations is not implemented yet."); continue
            if not plan.source.has_pts:
                print("Source PTS is not available."); continue
            plan.timing_mode = "scaled-pts"; return
        print("Invalid choice.")

def choose_recording_correction(plan: Plan) -> None:
    print("\nRecording correction\n--------------------")
    print("These are capture-side values, not the current playback FPS.")
    try:
        requested, _ = parse_fraction_or_float(input("Requested capture FPS: "))
        measured, _ = parse_fraction_or_float(input("Measured capture FPS:  "))
        target, _ = parse_fraction_or_float(input("Target playback FPS:   "))
    except Exception as exc:
        print(f"Error: {exc}"); return
    plan.set_recording_correction(requested, measured, target)
    print(f"\nCorrected output FPS: {plan.output_fps:.9f}")
    speed = target / requested
    if speed > 1:
        print(f"Requested playback:   {speed:.9f} x speedup")
    elif speed < 1:
        print(f"Requested playback:   {1/speed:.9f} x slowdown")
    else:
        print("Requested playback:   unchanged speed")

def choose_target_speed(plan: Plan) -> None:
    try:
        target = float(input("Target speed factor (e.g. 0.5, 1, 2): ").strip())
        if not math.isfinite(target) or target <= 0: raise ValueError
    except ValueError:
        print("Speed must be a positive number."); return
    ratio = plan.frame_op.nominal_frame_ratio()
    plan.clear_recording_correction()
    plan.output_fps = target * plan.source.measured_fps * ratio
    plan.output_fps_label = f"target speed {target:g}x"

def interactive(plan: Plan) -> int:
    print(f"{PROGRAM} v{VERSION}")
    print("Timing/retime planner and video writer.")
    print_source(plan.source)
    while True:
        print_plan(plan)
        print("\nActions\n-------")
        print("  1  change output FPS")
        print("  2  change frame operation")
        print("  3  set target speed")
        print("  4  change timing mode")
        print("  5  recording correction")
        print("  6  show speed table")
        print("  7  reset plan")
        print("  8  analyze timing sources")
        print("  9  preview output timeline")
        print("  w  write output PTS")
        print("  v  write retimed video (MKV/MP4)")
        print("  x  finalize / print plan and exit")
        print("  q  quit")
        choice = input("Choice: ").strip().lower()
        if choice == "1": choose_fps(plan)
        elif choice == "2": choose_frame_operation(plan)
        elif choice == "3": choose_target_speed(plan)
        elif choice == "4": choose_timing_mode(plan)
        elif choice == "5": choose_recording_correction(plan)
        elif choice == "6": speed_table(plan)
        elif choice == "7":
            plan.clear_recording_correction()
            plan.output_fps = plan.source.measured_fps
            plan.output_fps_label = "source measured"
            plan.timing_mode = "uniform"
            plan.frame_op = FrameOperation()
        elif choice == "8":
            analyze_timing_sources(plan.source.path, plan.source)
        elif choice == "9":
            try:
                pts_out = generate_output_timeline(plan)
                print_timeline_summary(plan, pts_out)
                preview_timeline_edges(pts_out)
            except Exception as exc:
                print(f"Timeline error: {exc}")
        elif choice == "w":
            try:
                pts_out = generate_output_timeline(plan)
                print_timeline_summary(plan, pts_out)
                default_path = default_pts_output_path(
                    plan.source.path, plan.timing_mode, plan.frame_op
                )
                raw = input(f"PTS output [{default_path.name}]: ").strip()
                outpath = default_path if raw == "" else Path(raw)
                if not outpath.is_absolute():
                    outpath = Path.cwd() / outpath
                write_mkvtimestamp_v2(outpath, pts_out, force=False)
                print(f"PTS written: {outpath}")
            except FileExistsError as exc:
                print(f"Error: {exc}")
            except Exception as exc:
                print(f"Timeline error: {exc}")
        elif choice == "v":
            try:
                if plan.source.path.suffix.lower() in {".pts", ".csv"}:
                    print("Video writing requires a video input.")
                    continue
                if plan.frame_op.mode != "none" and plan.timing_mode != "uniform":
                    print("Frame-operation video writing requires uniform timing.")
                    continue
                fmt = input("Output format [mkv/mp4, default mkv]: ").strip().lower() or "mkv"
                if fmt not in {"mkv", "mp4"}:
                    print("Invalid format.")
                    continue
                default_path = default_video_output_path(
                    plan.source.path, plan.timing_mode, fmt, plan.frame_op
                )
                raw = input(f"Video output [{default_path.name}]: ").strip()
                outpath = default_path if raw == "" else Path(raw)
                if not outpath.is_absolute():
                    outpath = Path.cwd() / outpath
                write_retimed_video(plan, outpath, fmt, force=False)
            except FileExistsError as exc:
                print(f"Error: {exc}")
            except Exception as exc:
                print(f"Video output error: {exc}")
        elif choice == "x":
            print_plan(plan)
            print("\nPlan finalized.")
            return 0
        elif choice == "q":
            print("No changes made.")
            return 0
        else:
            print("Invalid choice.")

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Calculate and interactively plan video retiming. Version 1.0 writes MKV/MP4 and provenance JSON.")
    p.add_argument("input", type=Path, help="video, .pts, or canonical .csv")
    p.add_argument("--ffprobe", default="ffprobe")
    p.add_argument("--ffmpeg", default="ffmpeg")
    p.add_argument("--mkvmerge", default="mkvmerge")
    p.add_argument("--fps", help="output FPS: decimal, rational, or 'source'")
    p.add_argument("--drop-every", type=int, metavar="N")
    p.add_argument("--keep-every", type=int, metavar="N")
    p.add_argument("--add-every", type=int, metavar="N")
    p.add_argument("--speed", type=float)
    p.add_argument("--slowdown", type=float)
    p.add_argument("--speedup", type=float)
    p.add_argument("--timing", choices=["uniform","scaled-pts"], default=None,
                   help="timing mode; default uniform, or scaled-pts for --recording-correction auto")
    p.add_argument("--recording-correction", choices=["auto"],
                   help="derive recording correction from matching vrecorder JSON + .pts; legacy .log + .pts fallback")
    p.add_argument("--requested-fps")
    p.add_argument("--measured-capture-fps")
    p.add_argument("--target-fps")
    p.add_argument("--list-speeds", action="store_true")
    p.add_argument("--analyze-sources", action="store_true",
                   help="analyze current playback timing and matching .pts/.log sidecars, then exit")
    p.add_argument("--generate-pts", action="store_true",
                   help="generate output timeline and write mkvtimestamp_v2 .pts, then exit")
    p.add_argument("--pts-output", type=Path,
                   help="output .pts path (default: <stem>-retime-<timing>.pts)")
    p.add_argument("--force", action="store_true",
                   help="replace an existing output only after successful generation/verification")
    p.add_argument("--preview-timeline", action="store_true",
                   help="print generated timeline summary/edge timestamps and exit")
    p.add_argument("--write-video", action="store_true",
                   help="write retimed video; supports none/drop/keep/add")
    p.add_argument("-o", "--output", type=Path,
                   help="video output path (.mkv or .mp4)")
    p.add_argument("--format", dest="output_format", choices=["mkv", "mp4"],
                   help="video output format when --output is omitted")
    p.add_argument("--non-interactive", action="store_true")
    p.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    return p

def apply_cli(plan: Plan, args, parser) -> None:
    ops = [("drop",args.drop_every),("keep",args.keep_every),("add",args.add_every)]
    chosen = [(m,n) for m,n in ops if n is not None]
    if len(chosen) > 1:
        parser.error("--drop-every, --keep-every and --add-every are mutually exclusive")
    if chosen:
        mode,n = chosen[0]
        if n < 2: parser.error("frame-operation N must be >= 2")
        plan.frame_op = FrameOperation(mode,n)

    if (args.output is not None or args.output_format is not None) and not args.write_video:
        parser.error("--output/--format require --write-video")

    auto_corr = args.recording_correction == "auto"

    corr = (args.requested_fps,args.measured_capture_fps,args.target_fps)
    supplied = sum(x is not None for x in corr)
    if auto_corr and supplied:
        parser.error("--recording-correction auto cannot be combined with explicit recording-correction FPS values")
    if supplied not in (0,3):
        parser.error("--requested-fps, --measured-capture-fps and --target-fps must be used together")

    # Auto correction is capture-side by definition, therefore scaled-PTS is
    # the safe default. Other workflows retain the historical uniform default.
    if args.timing is None:
        plan.timing_mode = "scaled-pts" if auto_corr else "uniform"
    else:
        plan.timing_mode = args.timing

    if plan.timing_mode == "scaled-pts" and not plan.source.has_pts and not auto_corr:
        parser.error("--timing scaled-pts requires source PTS")
    if plan.timing_mode == "scaled-pts" and chosen:
        parser.error("--timing scaled-pts currently cannot be combined with frame add/drop/keep")

    if auto_corr:
        if chosen:
            parser.error("--recording-correction auto cannot be combined with frame add/drop/keep")
        try:
            auto = load_auto_recording_correction(plan.source.path, plan.source.frames)
            plan.set_recording_correction(
                auto["requested_fps"],
                auto["measured_capture_fps"],
                auto["target_fps"],
            )
            kind = auto.get("metadata_kind")
            if kind == "vrecorder-json":
                plan.recording_correction_source = f"vrecorder JSON ({auto['json_path'].name})"
            else:
                plan.recording_correction_source = f"legacy log ({auto['log_path'].name})"
            plan.timing_pts_override = auto["capture_pts"]
            plan.timing_source_label = auto["pts_path"].name
        except Exception as exc:
            parser.error(str(exc))
    elif supplied == 3:
        try:
            requested,_ = parse_fraction_or_float(args.requested_fps)
            measured,_ = parse_fraction_or_float(args.measured_capture_fps)
            target,_ = parse_fraction_or_float(args.target_fps)
        except Exception as exc:
            parser.error(str(exc))
        plan.set_recording_correction(requested,measured,target)
        plan.recording_correction_source = "explicit CLI values"

    explicit_speed = sum(x is not None for x in (args.speed,args.slowdown,args.speedup))
    if explicit_speed > 1:
        parser.error("--speed, --slowdown and --speedup are mutually exclusive")
    if explicit_speed and (supplied == 3 or auto_corr):
        parser.error("speed controls cannot be combined with recording correction")

    if args.fps is not None:
        if supplied == 3 or auto_corr:
            parser.error("--fps cannot be combined with recording correction")
        if args.fps.lower() == "source":
            plan.output_fps = plan.source.measured_fps
            plan.output_fps_label = "source measured"
        else:
            try:
                fps,label = parse_fraction_or_float(args.fps)
            except Exception as exc:
                parser.error(str(exc))
            plan.output_fps,plan.output_fps_label = fps,label

    target_speed = None
    if args.speed is not None: target_speed = args.speed
    elif args.slowdown is not None:
        if args.slowdown <= 0: parser.error("--slowdown must be > 0")
        target_speed = 1/args.slowdown
    elif args.speedup is not None:
        target_speed = args.speedup

    if target_speed is not None:
        if not math.isfinite(target_speed) or target_speed <= 0:
            parser.error("target speed must be > 0")
        ratio = plan.frame_op.nominal_frame_ratio()
        plan.output_fps = target_speed * plan.source.measured_fps * ratio
        plan.output_fps_label = f"target speed {target_speed:g}x"

def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if not args.input.exists():
        parser.error(f"input does not exist: {args.input}")
    try:
        src = load_source(args.input,args.ffprobe)
    except Exception as exc:
        print(f"Error reading timing: {exc}", file=sys.stderr)
        return 2

    plan = Plan(src,src.measured_fps,"source measured")
    apply_cli(plan,args,parser)

    if args.write_video:
        if args.input.suffix.lower() in {".pts", ".csv"}:
            parser.error("--write-video requires a video input, not .pts/.csv")
        # Output naming follows the resolved plan timing mode, including
        # scaled-PTS selected automatically by recording-correction auto.
        if args.output is None:
            fmt = args.output_format or "mkv"
            outpath = default_video_output_path(
                args.input, plan.timing_mode, fmt, plan.frame_op
            )
        else:
            outpath, fmt = resolve_video_output(args, parser)
        print(f"{PROGRAM} v{VERSION}")
        print_source(src)
        print_plan(plan)
        try:
            write_retimed_video(
                plan,
                outpath,
                fmt,
                force=args.force,
                mkvmerge_exe=args.mkvmerge,
                ffmpeg_exe=args.ffmpeg,
                ffprobe_exe=args.ffprobe,
            )
        except Exception as exc:
            print(f"Video output error: {exc}", file=sys.stderr)
            return 2
        return 0

    if args.preview_timeline:
        print(f"{PROGRAM} v{VERSION}")
        print_source(src)
        print_plan(plan)
        try:
            pts_out = generate_output_timeline(plan)
        except Exception as exc:
            print(f"Timeline error: {exc}", file=sys.stderr)
            return 2
        print_timeline_summary(plan, pts_out)
        preview_timeline_edges(pts_out)
        return 0

    if args.generate_pts:
        print(f"{PROGRAM} v{VERSION}")
        print_source(src)
        print_plan(plan)
        try:
            pts_out = generate_output_timeline(plan)
            print_timeline_summary(plan, pts_out)
            outpath = args.pts_output or default_pts_output_path(
                args.input, plan.timing_mode, plan.frame_op
            )
            write_mkvtimestamp_v2(outpath, pts_out, force=args.force)
        except Exception as exc:
            print(f"Timeline error: {exc}", file=sys.stderr)
            return 2
        print(f"PTS written: {outpath}")
        return 0

    if args.analyze_sources:
        print(f"{PROGRAM} v{VERSION}")
        print_source(src)
        analyze_timing_sources(args.input, src, args.ffprobe)
        return 0

    if args.list_speeds:
        print(f"{PROGRAM} v{VERSION}")
        print_source(src)
        print_plan(plan)
        speed_table(plan)
        return 0

    if args.non_interactive or any([
        args.fps is not None,args.drop_every is not None,args.keep_every is not None,
        args.add_every is not None,args.speed is not None,args.slowdown is not None,
        args.speedup is not None,args.requested_fps is not None,
        args.recording_correction is not None
    ]):
        print(f"{PROGRAM} v{VERSION}")
        print_source(src)
        print_plan(plan)
        print("\nNo video was written.")
        return 0

    return interactive(plan)

if __name__ == "__main__":
    raise SystemExit(main())
