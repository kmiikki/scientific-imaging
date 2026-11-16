#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
video_pts.py

Reusable helpers for video presentation timestamps (PTS).

Responsibilities
----------------
- Read and write mkvtimestamp_v2 / timecode format v2 .pts files.
- Extract frame timestamps directly from a video with ffprobe.
- Generate a standard .pts file from a video with FFmpeg.
- Convert timestamp sequences to integer-microsecond intervals.

The module deliberately does not perform statistical analysis, plotting,
retiming, or absolute start-time resolution. Those belong to higher-level
tools such as video-timing.py and video_time.py.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
import shutil
import subprocess


PTS_HEADER = "# timecode format v2"


class VideoPtsError(RuntimeError):
    pass


def _find_executable(name: str) -> str:
    found = shutil.which(name)
    if not found:
        raise VideoPtsError(f"{name} not found in PATH.")
    return found


def _decimal_to_us(value: Decimal, *, unit: str) -> int:
    if unit == "s":
        factor = Decimal(1_000_000)
    elif unit == "ms":
        factor = Decimal(1_000)
    else:
        raise ValueError(f"Unsupported time unit: {unit}")

    return int((value * factor).to_integral_value(rounding=ROUND_HALF_UP))


def read_pts_file(path: str | Path) -> list[int]:
    """Read a timecode-format-v2 .pts file as integer microseconds."""
    path = Path(path).expanduser()

    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError as exc:
        raise VideoPtsError(f"Unable to read PTS file {path}: {exc}") from exc

    pts_us: list[int] = []
    for line_no, raw in enumerate(lines, start=1):
        value = raw.strip()
        if not value or value.startswith("#"):
            continue
        try:
            ms = Decimal(value)
        except InvalidOperation as exc:
            raise VideoPtsError(
                f"Invalid PTS value on line {line_no}: {value!r}"
            ) from exc
        pts_us.append(_decimal_to_us(ms, unit="ms"))

    if not pts_us:
        raise VideoPtsError(f"PTS file contains no frame timestamps: {path}")

    return pts_us


def _format_ms_from_us(value_us: int) -> str:
    sign = "-" if value_us < 0 else ""
    value_us = abs(int(value_us))
    ms, rem_us = divmod(value_us, 1000)
    if rem_us == 0:
        return f"{sign}{ms}"
    return f"{sign}{ms}.{rem_us:03d}".rstrip("0")


def write_pts_file(
    path: str | Path,
    pts_us: list[int] | tuple[int, ...],
    *,
    overwrite: bool = False,
) -> Path:
    """Write integer-microsecond timestamps as timecode format v2."""
    path = Path(path).expanduser()
    if path.exists() and not overwrite:
        raise VideoPtsError(f"Output file already exists: {path}")
    if not pts_us:
        raise VideoPtsError("Cannot write an empty PTS sequence.")

    lines = [PTS_HEADER]
    lines.extend(_format_ms_from_us(v) for v in pts_us)
    try:
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError as exc:
        raise VideoPtsError(f"Unable to write PTS file {path}: {exc}") from exc
    return path


def probe_video_pts(
    video: str | Path,
    *,
    ffprobe_executable: str = "ffprobe",
) -> list[int]:
    """Read frame timestamps directly from a video with ffprobe.

    best_effort_timestamp_time is preferred for each frame. pts_time is used
    as a fallback. Returned values are integer microseconds and retain the
    video's original timestamp origin; callers can subtract pts_us[0] when a
    relative timeline is required.
    """
    video = Path(video).expanduser()
    ffprobe = _find_executable(ffprobe_executable)

    cmd = [
        ffprobe,
        "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "frame=pts_time,best_effort_timestamp_time",
        "-of", "compact=p=0:nk=0",
        str(video),
    ]

    try:
        result = subprocess.run(
            cmd,
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as exc:
        raise VideoPtsError(f"Unable to run ffprobe: {exc}") from exc

    if result.returncode != 0:
        raise VideoPtsError(result.stderr.strip() or "ffprobe failed")

    pts_us: list[int] = []
    for line_no, raw in enumerate(result.stdout.splitlines(), start=1):
        fields: dict[str, str] = {}
        for item in raw.split("|"):
            if "=" in item:
                key, value = item.split("=", 1)
                fields[key.strip()] = value.strip()

        value = fields.get("best_effort_timestamp_time")
        if not value or value == "N/A":
            value = fields.get("pts_time")
        if not value or value == "N/A":
            raise VideoPtsError(
                f"Frame {line_no} has no usable PTS/best-effort timestamp."
            )

        try:
            seconds = Decimal(value)
        except InvalidOperation as exc:
            raise VideoPtsError(
                f"Invalid frame timestamp at frame {line_no}: {value!r}"
            ) from exc
        pts_us.append(_decimal_to_us(seconds, unit="s"))

    if not pts_us:
        raise VideoPtsError("No video frame timestamps found.")

    return pts_us


def generate_pts_file(
    video: str | Path,
    output: str | Path,
    *,
    ffmpeg_executable: str = "ffmpeg",
    overwrite: bool = False,
) -> Path:
    """Generate a standard mkvtimestamp_v2 .pts file with FFmpeg."""
    video = Path(video).expanduser()
    output = Path(output).expanduser()
    ffmpeg = _find_executable(ffmpeg_executable)

    if output.exists() and not overwrite:
        raise VideoPtsError(f"Output file already exists: {output}")

    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel", "error",
        "-y" if overwrite else "-n",
        "-i", str(video),
        "-map", "0:v:0",
        "-f", "mkvtimestamp_v2",
        str(output),
    ]

    try:
        result = subprocess.run(
            cmd,
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as exc:
        raise VideoPtsError(f"Unable to run ffmpeg: {exc}") from exc

    if result.returncode != 0:
        raise VideoPtsError(result.stderr.strip() or "ffmpeg failed")
    return output


def relative_pts_us(pts_us: list[int] | tuple[int, ...]) -> list[int]:
    """Return timestamps relative to the first frame."""
    if not pts_us:
        return []
    first = int(pts_us[0])
    return [int(v) - first for v in pts_us]


def intervals_us(pts_us: list[int] | tuple[int, ...]) -> list[int]:
    """Return consecutive frame intervals in integer microseconds."""
    return [int(b) - int(a) for a, b in zip(pts_us, pts_us[1:])]
