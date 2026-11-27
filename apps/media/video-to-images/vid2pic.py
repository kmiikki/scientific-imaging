#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
vid2pic.py

Extract video frames and timing data.

Default:
    images + PTS + canonical CSV + log

-a / --extract-all:
    images + PTS + canonical CSV + log

-p / --pts-only:
    PTS + canonical CSV + log
    no images

PTS is always generated because it is fundamental video timing data.

Requires:
    ffmpeg
    ffprobe

Shared helpers:
    video_time.py  (absolute epoch start time)
"""

from __future__ import annotations

# Resolve shared helpers relative to the source/payload, including symlinked commands.
if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--version"]:
        print("vid2pic.py 1.2.1")
        raise SystemExit(0)

from pathlib import Path as _ModulePath
import sys as _module_sys
_shared_modules = _ModulePath(__file__).resolve().parents[3] / "shared" / "usb-tools" / "camera_tests_10"
if _shared_modules.is_dir():
    _module_sys.path.insert(0, str(_shared_modules))

import argparse
import csv
from datetime import datetime, timezone
from decimal import Decimal, localcontext
from fractions import Fraction
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time


PROGRAM = "vid2pic.py"
VERSION = "1.2.1"

FRAMES_DIR = "img"
DEFAULT_EXT = ".jpg"


class Vid2PicError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Utility / external programs
# ---------------------------------------------------------------------------

def find_executable(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise Vid2PicError(f"{name} not found in PATH.")
    return path


def run_command(cmd, *, capture=False):
    try:
        result = subprocess.run(
            cmd,
            check=False,
            stdout=subprocess.PIPE if capture else None,
            stderr=subprocess.PIPE if capture else None,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as exc:
        raise Vid2PicError(f"Unable to run {cmd[0]}: {exc}") from exc

    if result.returncode != 0:
        message = ""
        if capture and result.stderr:
            message = result.stderr.strip()
        if not message:
            message = f"{cmd[0]} exited with code {result.returncode}"
        raise Vid2PicError(message)

    return result


def get_program_version(executable: str) -> str:
    try:
        result = run_command([executable, "-version"], capture=True)
        first = result.stdout.splitlines()[0].strip() if result.stdout else ""
        return first
    except Exception:
        return "unknown"


# ---------------------------------------------------------------------------
# Video metadata
# ---------------------------------------------------------------------------

def ffprobe_metadata(video: Path, ffprobe: str) -> dict:
    cmd = [
        ffprobe,
        "-v", "error",
        "-select_streams", "v:0",
        "-count_frames",
        "-show_entries",
        (
            "stream=index,codec_name,codec_long_name,width,height,pix_fmt,"
            "avg_frame_rate,r_frame_rate,nb_frames,nb_read_frames,duration:"
            "format=format_name,duration,size,bit_rate"
        ),
        "-of", "json",
        str(video),
    ]

    result = run_command(cmd, capture=True)

    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise Vid2PicError("ffprobe returned invalid JSON.") from exc

    streams = data.get("streams") or []
    if not streams:
        raise Vid2PicError("No video stream found.")

    stream = streams[0]
    fmt = data.get("format") or {}

    count = stream.get("nb_read_frames") or stream.get("nb_frames")
    try:
        frame_count = int(count) if count not in (None, "N/A") else None
    except (TypeError, ValueError):
        frame_count = None

    return {
        "codec_name": stream.get("codec_name"),
        "codec_long_name": stream.get("codec_long_name"),
        "width": stream.get("width"),
        "height": stream.get("height"),
        "pix_fmt": stream.get("pix_fmt"),
        "avg_frame_rate": stream.get("avg_frame_rate"),
        "r_frame_rate": stream.get("r_frame_rate"),
        "frame_count": frame_count,
        "stream_duration": stream.get("duration"),
        "format_name": fmt.get("format_name"),
        "format_duration": fmt.get("duration"),
        "size": fmt.get("size"),
        "bit_rate": fmt.get("bit_rate"),
    }


# ---------------------------------------------------------------------------
# Exact presentation timestamps
# ---------------------------------------------------------------------------

def source_timestamps(video: Path, ffprobe: str) -> tuple[list[int], Fraction]:
    result = run_command([
        ffprobe, "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=time_base:frame=pts", "-of", "json", str(video),
    ], capture=True)
    data = json.loads(result.stdout)
    try:
        base = Fraction(data["streams"][0]["time_base"])
        if base <= 0:
            raise ValueError
    except (IndexError, KeyError, ValueError, ZeroDivisionError) as exc:
        raise Vid2PicError("No valid time base for video stream v:0.") from exc
    ticks = []
    for number, frame in enumerate(data.get("frames", []), start=1):
        value = frame.get("pts")
        if type(value) is not int:
            raise Vid2PicError(f"Video stream v:0, frame {number}: missing original integer PTS.")
        ticks.append(value)
    if not ticks:
        raise Vid2PicError("No decoded frames with original PTS in video stream v:0.")
    return ticks, base


def write_source_pts(path: Path, ticks: list[int], base: Fraction, *, force: bool) -> None:
    overwrite = force
    if path.exists() and not force:
        answer = input(f"{path.name} exists. Overwrite? [y/N]: ").strip().lower()
        if answer not in {"y", "yes"}:
            raise Vid2PicError("PTS overwrite cancelled.")
        overwrite = True
    # Timecode v2 stores decimal milliseconds. Exact rational values are also
    # published as integer source_pts and time_base in every companion CSV.
    with path.open("w" if overwrite else "x", encoding="utf-8") as file, localcontext() as ctx:
        ctx.prec = 50
        file.write("# timecode format v2\n")
        for tick in ticks:
            ms = Decimal(tick * 1000 * base.numerator) / base.denominator
            value = format(ms, "f")
            file.write((value.rstrip("0").rstrip(".") if "." in value else value) + "\n")


# ---------------------------------------------------------------------------
# Start time resolver
# ---------------------------------------------------------------------------

def resolve_start_time(video: Path, offset_s: float):
    """Use video_time.py if available.

    Returns:
        (resolution_object_or_None, warning_or_None)
    """
    try:
        from video_time import resolve_video_start_time
    except Exception as exc:
        return None, f"video_time.py unavailable: {exc}"

    try:
        result = resolve_video_start_time(
            video,
            offset_s=offset_s,
        )
    except Exception as exc:
        return None, f"video start-time resolution failed: {exc}"

    if result.selected is None or result.adjusted_epoch_us is None:
        return result, "No trusted epoch-safe video start time found."

    return result, None


# ---------------------------------------------------------------------------
# Canonical CSV
# ---------------------------------------------------------------------------

def format_seconds_from_us(value_us: int) -> str:
    sign = "-" if value_us < 0 else ""
    value_us = abs(int(value_us))
    sec, usec = divmod(value_us, 1_000_000)
    return f"{sign}{sec}.{usec:06d}"


def iso_from_epoch_us(epoch_us: int) -> str:
    local_tz = datetime.now().astimezone().tzinfo
    sec, usec = divmod(int(epoch_us), 1_000_000)
    dt = datetime.fromtimestamp(sec, tz=timezone.utc).replace(
        microsecond=usec
    )
    return dt.astimezone(local_tz).isoformat(timespec="microseconds")


def write_canonical_csv(
    csv_path: Path,
    ticks: list[int],
    time_base: Fraction,
    image_ext: str,
    start_epoch_us: int | None,
    *,
    force: bool,
) -> None:
    if csv_path.exists() and not force:
        answer = input(
            f"{csv_path.name} exists. Overwrite? [y/N]: "
        ).strip().lower()
        if answer not in {"y", "yes"}:
            raise Vid2PicError("CSV overwrite cancelled.")

    digits = len(str(len(ticks)))
    base_text = f"{time_base.numerator}/{time_base.denominator}"

    try:
        with csv_path.open("w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            writer.writerow([
                "ts_iso",
                "timestamp",
                "time",
                "cycle",
                "delta_s",
                "frame_file",
                "source_pts",
                "time_base",
            ])

            previous_rel_us = None

            for index, tick in enumerate(ticks, start=1):
                rel_us = round((tick - ticks[0]) * time_base * 1_000_000)

                if start_epoch_us is not None:
                    epoch_us = start_epoch_us + rel_us
                    ts_iso = iso_from_epoch_us(epoch_us)
                    timestamp = format_seconds_from_us(epoch_us)
                else:
                    ts_iso = ""
                    timestamp = ""

                time_s = format_seconds_from_us(rel_us)

                if previous_rel_us is None:
                    delta_s = ""
                else:
                    delta_s = format_seconds_from_us(
                        rel_us - previous_rel_us
                    )

                writer.writerow([
                    ts_iso,
                    timestamp,
                    time_s,
                    index,
                    delta_s,
                    f"{FRAMES_DIR}/frame{index:0{digits}d}{image_ext}" if image_ext else "",
                    tick,
                    base_text,
                ])

                previous_rel_us = rel_us

    except OSError as exc:
        raise Vid2PicError(f"Unable to write CSV: {exc}") from exc


# ---------------------------------------------------------------------------
# Frame extraction
# ---------------------------------------------------------------------------

def prepare_frame_output(
    frames_dir: Path,
    ext: str,
    *,
    force: bool,
) -> None:
    frames_dir.mkdir(parents=True, exist_ok=True)

    existing = sorted(frames_dir.glob(f"frame*{ext}"))
    if not existing:
        return

    if force:
        for path in existing:
            path.unlink()
        return

    answer = input(
        f"{len(existing)} existing frame files found in {frames_dir}. "
        "Delete them before extraction? [y/N]: "
    ).strip().lower()

    if answer not in {"y", "yes"}:
        raise Vid2PicError("Frame extraction cancelled.")

    for path in existing:
        path.unlink()


def extract_frames(
    video: Path,
    frames_dir: Path,
    ext: str,
    digits: int,
    ffmpeg: str,
    *,
    force: bool,
) -> None:
    prepare_frame_output(frames_dir, ext, force=force)

    pattern = frames_dir / f"frame%0{digits}d{ext}"

    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel", "error",
        "-i", str(video),
        "-map", "0:v:0",
    ]

    if ext == ".jpg":
        cmd += ["-q:v", "2"]

    cmd += [
        "-fps_mode", "passthrough",
        "-start_number", "1",
        str(pattern),
    ]

    result = subprocess.run(
        cmd,
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        message = result.stderr.strip() or (
            f"{ffmpeg} exited with code {result.returncode}"
        )
        raise Vid2PicError(message)


# ---------------------------------------------------------------------------
# Log
# ---------------------------------------------------------------------------

class RunLog:
    def __init__(self, path: Path):
        self.path = path
        self.lines = []

    def add(self, key="", value=None):
        if value is None:
            self.lines.append(str(key))
        else:
            self.lines.append(f"{key}: {value}")

    def write(self):
        self.path.write_text(
            "\n".join(self.lines) + "\n",
            encoding="utf-8",
        )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser():
    parser = argparse.ArgumentParser(
        description="Extract video frames and timing data."
    )

    parser.add_argument(
        "file",
        type=Path,
        help="video file",
    )

    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "-a",
        "--extract-all",
        action="store_true",
        help="extract images and write PTS + canonical CSV (default, retained for compatibility)",
    )
    mode.add_argument(
        "-p",
        "--pts-only",
        action="store_true",
        help="write PTS + canonical CSV without extracting images",
    )

    parser.add_argument(
        "-png",
        "--png",
        action="store_true",
        help="extract frames as PNG instead of JPEG",
    )

    parser.add_argument(
        "--start-offset",
        type=float,
        default=0.0,
        metavar="SECONDS",
        help="signed offset added to resolved video start time",
    )

    parser.add_argument(
        "-f",
        "--force",
        action="store_true",
        help="overwrite output files and existing extracted frames",
    )

    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)

    video = args.file.expanduser()
    if not video.is_file():
        print(f"Error: file not found: {video}", file=sys.stderr)
        return 1

    try:
        ffmpeg = find_executable("ffmpeg")
        ffprobe = find_executable("ffprobe")
    except Vid2PicError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    ext = ".png" if args.png else DEFAULT_EXT
    make_images = not args.pts_only

    cwd = Path.cwd()
    frames_dir = cwd / FRAMES_DIR
    pts_path = cwd / f"{video.stem}.pts"
    csv_path = cwd / f"{video.stem}.csv"

    run_stamp = datetime.now().astimezone()
    log_path = cwd / f"vid2pic-{run_stamp:%Y%m%d-%H%M%S}.log"
    log = RunLog(log_path)

    start_perf = time.perf_counter()

    mode_name = (
        "extract-all"
        if args.extract_all
        else "pts-only"
        if args.pts_only
        else "default"
    )

    print("vid2pic")
    print("")
    print(f"Video:   {video}")
    print(f"Mode:    {mode_name}")
    print(f"PTS:     {pts_path}")
    print(f"CSV:     {csv_path}")
    if make_images:
        print(f"Images:  {frames_dir} ({ext})")
    print(f"Log:     {log_path}")
    print("")

    log.add("program", PROGRAM)
    log.add("version", VERSION)
    log.add("run_time", run_stamp.isoformat(timespec="microseconds"))
    log.add("working_directory", cwd)
    log.add("input_video", video.resolve())
    log.add("mode", mode_name)
    log.add("image_format", ext if make_images else "none")
    log.add("pts_file", pts_path.name)
    log.add("csv_file", csv_path.name)
    log.add("frames_directory", FRAMES_DIR if make_images else "none")
    log.add("start_offset_s", f"{args.start_offset:+.6f}")
    log.add("ffmpeg", get_program_version(ffmpeg))
    log.add("ffprobe", get_program_version(ffprobe))
    log.add("")

    try:
        meta = ffprobe_metadata(video, ffprobe)

        print("Video metadata")
        print("--------------")
        print(f"Codec:       {meta['codec_name']}")
        print(f"Resolution:  {meta['width']}x{meta['height']}")
        print(f"Pixel fmt:   {meta['pix_fmt']}")
        print(f"Frame rate:  {meta['avg_frame_rate']}")
        print(f"Frames:      {meta['frame_count']}")
        print("")

        log.add("video_codec", meta["codec_name"])
        log.add("video_codec_long", meta["codec_long_name"])
        log.add("video_width", meta["width"])
        log.add("video_height", meta["height"])
        log.add("video_pix_fmt", meta["pix_fmt"])
        log.add("video_avg_frame_rate", meta["avg_frame_rate"])
        log.add("video_r_frame_rate", meta["r_frame_rate"])
        log.add("video_frame_count_probe", meta["frame_count"])
        log.add("video_stream_duration", meta["stream_duration"])
        log.add("video_format_name", meta["format_name"])
        log.add("video_format_duration", meta["format_duration"])
        log.add("video_size", meta["size"])
        log.add("video_bit_rate", meta["bit_rate"])
        log.add("")

        print("Generating PTS...")
        ticks, time_base = source_timestamps(video, ffprobe)
        print(f"PTS frames: {len(ticks)}")
        log.add("pts_frame_count", len(ticks))
        log.add("source_time_base", time_base)
        log.add("source_first_pts", ticks[0])
        log.add("source_last_pts", ticks[-1])
        log.add("pts_first_us", round(ticks[0] * time_base * 1_000_000))
        log.add("pts_last_us", round(ticks[-1] * time_base * 1_000_000))
        if meta["frame_count"] is not None and meta["frame_count"] != len(ticks):
            raise Vid2PicError(f"Frame-count mismatch: ffprobe={meta['frame_count']}, PTS={len(ticks)}")
        write_source_pts(pts_path, ticks, time_base, force=args.force)

        print("")
        print("Resolving video start time...")
        start_result, start_warning = resolve_start_time(
            video,
            args.start_offset,
        )

        start_epoch_us = None

        if start_result is not None:
            selected = getattr(start_result, "selected", None)
            if selected is not None:
                log.add("start_time_source", selected.source)
                log.add("start_time_raw", selected.iso8601)
                log.add("start_time_raw_epoch_us", selected.epoch_us)

            log.add(
                "start_time_adjusted",
                getattr(start_result, "adjusted_iso8601", None),
            )
            log.add(
                "start_time_adjusted_epoch_us",
                getattr(start_result, "adjusted_epoch_us", None),
            )

            candidates = getattr(start_result, "candidates", ())
            for i, candidate in enumerate(candidates, start=1):
                log.add(
                    f"start_candidate_{i}",
                    (
                        f"{candidate.source} | "
                        f"trusted={candidate.trusted_for_epoch} | "
                        f"priority={candidate.priority} | "
                        f"{candidate.iso8601 or candidate.raw_value}"
                    ),
                )

            start_epoch_us = getattr(
                start_result,
                "adjusted_epoch_us",
                None,
            )

        if start_warning:
            print(f"Warning: {start_warning}")
            log.add("warning", start_warning)

        if start_epoch_us is not None:
            print(f"Start epoch us: {start_epoch_us}")
        else:
            print("Start epoch us: unavailable")
            print(
                "CSV will contain relative time/cycle/delta_s, "
                "but ts_iso and timestamp will be empty."
            )

        print("Writing canonical CSV...")
        write_canonical_csv(
            csv_path,
            ticks,
            time_base,
            ext if make_images else "",
            start_epoch_us,
            force=args.force,
        )

        if make_images:
            frame_count = len(ticks)
            digits = max(1, len(str(frame_count)))

            print("")
            print("Extracting frames...")
            extract_frames(
                video,
                frames_dir,
                ext,
                digits,
                ffmpeg,
                force=args.force,
            )

            extracted = len(list(frames_dir.glob(f"frame*{ext}")))
            print(f"Pictures extracted: {extracted}")
            log.add("image_count", extracted)
            log.add("image_digits", digits)

            if extracted != len(ticks):
                raise Vid2PicError(f"Image/PTS count mismatch: images={extracted}, PTS={len(ticks)}")

        elapsed = time.perf_counter() - start_perf
        log.add("")
        log.add("status", "OK")
        log.add("elapsed_s", f"{elapsed:.6f}")
        log.write()

        print("")
        print(f"Elapsed: {elapsed:.3f} s")
        print(f"Log:     {log_path}")
        return 0

    except Exception as exc:
        elapsed = time.perf_counter() - start_perf
        log.add("")
        log.add("status", "ERROR")
        log.add("error", str(exc))
        log.add("elapsed_s", f"{elapsed:.6f}")

        try:
            log.write()
        except Exception:
            pass

        print(f"Error: {exc}", file=sys.stderr)
        print(f"Log:   {log_path}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
