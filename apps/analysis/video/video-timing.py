#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
video-timing.py

Analyze video frame timing from one of three sources:
    - video file (PTS read directly with ffprobe)
    - timecode format v2 .pts file
    - canonical CSV with time/cycle/delta_s columns

Outputs are written by default to:
    WD/<stem>_<ext>_timing/

Use -o/--output-dir to override the output directory, e.g. -o . for WD.

Default graphs:
    histogram
    ECDF
    frame interval vs cycle
    frame interval vs elapsed time
    cumulative timing offset vs cycle
    cumulative timing residual vs cycle

Requires for graphs:
    matplotlib

Shared helper:
    video_pts.py
"""

from __future__ import annotations

# Resolve shared helpers relative to the source/payload, including symlinked commands.
if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--version"]:
        print("video-timing.py 1.2")
        raise SystemExit(0)

from pathlib import Path as _ModulePath
import sys as _module_sys
_shared_modules = _ModulePath(__file__).resolve().parents[3] / "shared" / "usb-tools" / "camera_tests_10"
if _shared_modules.is_dir():
    _module_sys.path.insert(0, str(_shared_modules))

import argparse
import csv
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from fractions import Fraction
from pathlib import Path
import json
import math
import shutil
import statistics
import subprocess
import sys
import time


PROGRAM = "video-timing.py"
VERSION = "1.2"


class VideoTimingError(RuntimeError):
    pass


@dataclass
class TimingData:
    source_type: str
    source_path: Path
    cycles: list[int]
    time_us: list[int]
    delta_us: list[int]
    pts_us: list[int] | None = None
    csv_delta_mismatch_count: int = 0
    csv_delta_max_error_us: int = 0


@dataclass
class TimingStats:
    frames: int
    intervals: int
    duration_us: int
    mean_us: float
    median_us: float
    min_us: int
    max_us: int
    stddev_us: float
    variance_us2: float
    effective_fps: float
    nonpositive_intervals: int


class RunLog:
    def __init__(self, path: Path):
        self.path = path
        self.lines: list[str] = []

    def add(self, key="", value=None):
        if value is None:
            self.lines.append(str(key))
        else:
            self.lines.append(f"{key}: {value}")

    def write(self):
        self.path.write_text("\n".join(self.lines) + "\n", encoding="utf-8")


def decimal_seconds_to_us(value: str, *, field: str, line_no: int) -> int:
    try:
        dec = Decimal(value)
    except InvalidOperation as exc:
        raise VideoTimingError(
            f"Invalid {field} value on CSV line {line_no}: {value!r}"
        ) from exc
    return int(
        (dec * Decimal(1_000_000)).to_integral_value(rounding=ROUND_HALF_UP)
    )


def load_video_pts_module():
    try:
        import video_pts
    except Exception as exc:
        raise VideoTimingError(f"video_pts.py unavailable: {exc}") from exc
    return video_pts


def load_pts(path: Path) -> TimingData:
    video_pts = load_video_pts_module()
    try:
        pts_us = video_pts.read_pts_file(path)
    except Exception as exc:
        raise VideoTimingError(str(exc)) from exc

    rel_us = video_pts.relative_pts_us(pts_us)
    delta_us = video_pts.intervals_us(pts_us)
    cycles = list(range(1, len(pts_us) + 1))
    return TimingData("pts", path, cycles, rel_us, delta_us, pts_us=pts_us)


def load_video(path: Path, ffprobe: str) -> TimingData:
    video_pts = load_video_pts_module()
    try:
        pts_us = video_pts.probe_video_pts(path, ffprobe_executable=ffprobe)
    except Exception as exc:
        raise VideoTimingError(str(exc)) from exc

    rel_us = video_pts.relative_pts_us(pts_us)
    delta_us = video_pts.intervals_us(pts_us)
    cycles = list(range(1, len(pts_us) + 1))
    return TimingData("video", path, cycles, rel_us, delta_us, pts_us=pts_us)


def load_csv(path: Path) -> TimingData:
    try:
        f = path.open("r", encoding="utf-8-sig", newline="")
    except OSError as exc:
        raise VideoTimingError(f"Unable to open CSV file: {exc}") from exc

    with f:
        reader = csv.DictReader(f)
        if reader.fieldnames is None:
            raise VideoTimingError("CSV has no header.")

        required = {"time", "cycle", "delta_s"}
        missing = required - set(reader.fieldnames)
        if missing:
            raise VideoTimingError(
                "CSV is not canonical timing data; missing column(s): "
                + ", ".join(sorted(missing))
            )

        cycles: list[int] = []
        time_us: list[int] = []
        delta_us: list[int] = []

        for line_no, row in enumerate(reader, start=2):
            try:
                cycle = int((row.get("cycle") or "").strip())
            except ValueError as exc:
                raise VideoTimingError(
                    f"Invalid cycle value on CSV line {line_no}: {row.get('cycle')!r}"
                ) from exc

            t_raw = (row.get("time") or "").strip()
            if not t_raw:
                raise VideoTimingError(f"Missing time value on CSV line {line_no}.")
            t_us = decimal_seconds_to_us(t_raw, field="time", line_no=line_no)

            d_raw = (row.get("delta_s") or "").strip()
            if cycles:
                if not d_raw:
                    raise VideoTimingError(
                        f"Missing delta_s value on CSV line {line_no}."
                    )
                delta_us.append(
                    decimal_seconds_to_us(d_raw, field="delta_s", line_no=line_no)
                )
            elif d_raw:
                # Canonical first row should be empty. Preserve canonical semantics:
                # do not treat a first-row delta as an interval.
                pass

            cycles.append(cycle)
            time_us.append(t_us)

    if not cycles:
        raise VideoTimingError("CSV contains no data rows.")
    if len(cycles) > 1 and len(delta_us) != len(cycles) - 1:
        raise VideoTimingError("CSV delta_s count does not match frame count.")

    mismatch_count = 0
    max_error = 0
    for i, d_us in enumerate(delta_us, start=1):
        derived = time_us[i] - time_us[i - 1]
        err = abs(d_us - derived)
        if err > 1:
            mismatch_count += 1
            max_error = max(max_error, err)

    return TimingData(
        "csv",
        path,
        cycles,
        time_us,
        delta_us,
        pts_us=None,
        csv_delta_mismatch_count=mismatch_count,
        csv_delta_max_error_us=max_error,
    )


def analyze(data: TimingData) -> TimingStats:
    if len(data.cycles) < 2 or not data.delta_us:
        raise VideoTimingError("At least two frames are required for timing analysis.")

    deltas = data.delta_us
    mean_us = statistics.fmean(deltas)
    median_us = statistics.median(deltas)
    variance = statistics.pvariance(deltas)
    stddev = math.sqrt(variance)
    effective_fps = 1_000_000.0 / mean_us if mean_us > 0 else math.nan

    return TimingStats(
        frames=len(data.cycles),
        intervals=len(deltas),
        duration_us=data.time_us[-1] - data.time_us[0],
        mean_us=mean_us,
        median_us=median_us,
        min_us=min(deltas),
        max_us=max(deltas),
        stddev_us=stddev,
        variance_us2=variance,
        effective_fps=effective_fps,
        nonpositive_intervals=sum(1 for v in deltas if v <= 0),
    )


def find_executable(name: str) -> str:
    found = shutil.which(name)
    if not found:
        raise VideoTimingError(f"{name} not found in PATH.")
    return found


def probe_video_rates(video: Path, ffprobe: str) -> dict:
    cmd = [
        ffprobe,
        "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=avg_frame_rate,r_frame_rate,nb_frames,duration",
        "-of", "json",
        str(video),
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
        raise VideoTimingError(result.stderr.strip() or "ffprobe failed")
    try:
        obj = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise VideoTimingError("ffprobe returned invalid JSON.") from exc
    streams = obj.get("streams") or []
    return streams[0] if streams else {}


def rate_to_float(value: str | None) -> float | None:
    if not value or value in {"N/A", "0/0"}:
        return None
    try:
        return float(Fraction(value))
    except (ValueError, ZeroDivisionError):
        return None


def choose_time_unit(duration_us: int, requested: str) -> tuple[str, float]:
    if requested == "s":
        return "s", 1_000_000.0

    duration_s = duration_us / 1_000_000.0
    if duration_s <= 5 * 60:
        return "s", 1_000_000.0
    if duration_s <= 5 * 3600:
        return "min", 60_000_000.0
    if duration_s <= 5 * 86400:
        return "h", 3_600_000_000.0
    return "d", 86_400_000_000.0


def prepare_outputs(paths: list[Path], force: bool) -> None:
    existing = [p for p in paths if p.exists()]
    if not existing:
        return
    if force:
        return
    print("Existing output files:")
    for p in existing:
        print(f"  {p.name}")
    answer = input(f"Overwrite {len(existing)} file(s)? [y/N]: ").strip().lower()
    if answer not in {"y", "yes"}:
        raise VideoTimingError("Output overwrite cancelled.")


def make_graphs(
    data: TimingData,
    stats: TimingStats,
    outputs: dict[str, Path],
    *,
    time_unit_request: str,
) -> tuple[str, int]:
    try:
        import matplotlib.pyplot as plt
    except Exception as exc:
        raise VideoTimingError(f"matplotlib unavailable: {exc}") from exc

    delta_ms = [v / 1000.0 for v in data.delta_us]
    interval_cycles = data.cycles[1:]

    # Histogram
    n = len(delta_ms)
    bins = max(1, min(128, int(math.sqrt(n)) if n > 1 else 1))
    if min(delta_ms) == max(delta_ms):
        bins = 1
    fig = plt.figure(figsize=(8, 5))
    plt.hist(delta_ms, bins=bins)
    plt.xlabel("Frame interval (ms)")
    plt.ylabel("Count")
    plt.title("Frame interval histogram")
    plt.grid(True)
    plt.tight_layout()
    fig.savefig(outputs["histogram"], dpi=180)
    plt.close(fig)

    # ECDF
    x = sorted(delta_ms)
    y = [(i + 1) / len(x) for i in range(len(x))]
    fig = plt.figure(figsize=(8, 5))
    plt.step(x, y, where="post")
    plt.xlabel("Frame interval (ms)")
    plt.ylabel("ECDF")
    plt.title("Frame interval ECDF")
    plt.grid(True)
    plt.tight_layout()
    fig.savefig(outputs["ecdf"], dpi=180)
    plt.close(fig)

    # Timeline vs cycle
    fig = plt.figure(figsize=(9, 5))
    plt.plot(interval_cycles, delta_ms, linewidth=1.0)
    plt.xlabel("Cycle")
    plt.ylabel("Frame interval (ms)")
    plt.title("Frame interval vs. cycle")
    plt.grid(True)
    plt.tight_layout()
    fig.savefig(outputs["timeline_cycle"], dpi=180)
    plt.close(fig)

    # Timeline vs elapsed time
    unit, scale_us = choose_time_unit(stats.duration_us, time_unit_request)
    elapsed = [v / scale_us for v in data.time_us[1:]]
    fig = plt.figure(figsize=(9, 5))
    plt.plot(elapsed, delta_ms, linewidth=1.0)
    plt.xlabel(f"Elapsed time ({unit})")
    plt.ylabel("Frame interval (ms)")
    plt.title("Frame interval vs. elapsed time")
    plt.grid(True)
    plt.tight_layout()
    fig.savefig(outputs["timeline_time"], dpi=180)
    plt.close(fig)

    # Cumulative timing offset relative to the median frame interval.
    # This intentionally preserves the long-term rate difference between the
    # actual timeline and the nominal/typical frame interval.
    offset_reference_us = stats.median_us
    t0 = data.time_us[0]
    offset_ms = [
        ((t - t0) - i * offset_reference_us) / 1000.0
        for i, t in enumerate(data.time_us)
    ]
    fig = plt.figure(figsize=(9, 5))
    plt.plot(data.cycles, offset_ms, linewidth=1.0)
    plt.axhline(0.0, linewidth=0.8)
    plt.xlabel("Cycle")
    plt.ylabel("Cumulative timing offset (ms)")
    plt.title("Cumulative timing offset vs. cycle")
    plt.grid(True)
    plt.tight_layout()
    fig.savefig(outputs["offset"], dpi=180)
    plt.close(fig)

    # Detrended cumulative timing residual relative to the measured mean
    # interval. This removes the linear rate offset and exposes timestamp
    # quantization, jitter and local timing disturbances.
    residual_reference_us = stats.mean_us
    residual_ms = [
        ((t - t0) - i * residual_reference_us) / 1000.0
        for i, t in enumerate(data.time_us)
    ]
    fig = plt.figure(figsize=(9, 5))
    plt.plot(data.cycles, residual_ms, linewidth=1.0)
    plt.axhline(0.0, linewidth=0.8)
    plt.xlabel("Cycle")
    plt.ylabel("Cumulative timing residual (ms)")
    plt.title("Cumulative timing residual vs. cycle")
    plt.grid(True)
    plt.tight_layout()
    fig.savefig(outputs["residual"], dpi=180)
    plt.close(fig)

    return unit, bins


def fmt_ms(us: float) -> str:
    return f"{us / 1000.0:.6f}"


def fmt_s(us: int) -> str:
    return f"{us / 1_000_000.0:.6f}"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Analyze video frame timing.")
    parser.add_argument("file", type=Path, help="video, .pts, or canonical CSV file")
    parser.add_argument(
        "--time-unit",
        choices=("auto", "s"),
        default="auto",
        help="x-axis unit for elapsed-time graph (default: auto)",
    )
    parser.add_argument(
        "-o", "--output-dir",
        type=Path,
        default=None,
        help=(
            "output directory; default is WD/<stem>_<ext>_timing; "
            "use -o . to write directly to WD"
        ),
    )
    parser.add_argument(
        "--save-pts",
        action="store_true",
        help="when input is video, save probed timestamps as <stem>.pts",
    )
    parser.add_argument(
        "-n", "--no-graphs",
        action="store_true",
        help="do not create graphs",
    )
    parser.add_argument(
        "-f", "--force",
        action="store_true",
        help="overwrite existing output files without asking",
    )
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    source = args.file.expanduser()
    if not source.is_file():
        print(f"Error: file not found: {source}", file=sys.stderr)
        return 1

    cwd = Path.cwd()
    stem = source.stem
    ext = source.suffix.lower().lstrip(".") or "file"
    if args.output_dir is None:
        output_dir = cwd / f"{stem}_{ext}_timing"
    else:
        output_dir = args.output_dir.expanduser()
        if not output_dir.is_absolute():
            output_dir = cwd / output_dir
    output_dir.mkdir(parents=True, exist_ok=True)

    stamp = datetime.now().astimezone()
    log_path = output_dir / f"video-timing-{stamp:%Y%m%d-%H%M%S}.log"
    log = RunLog(log_path)
    started = time.perf_counter()

    graph_outputs = {
        "histogram": output_dir / f"{stem}-timing-histogram.png",
        "ecdf": output_dir / f"{stem}-timing-ecdf.png",
        "timeline_cycle": output_dir / f"{stem}-timing-timeline-cycle.png",
        "timeline_time": output_dir / f"{stem}-timing-timeline-time.png",
        "offset": output_dir / f"{stem}-timing-offset.png",
        "residual": output_dir / f"{stem}-timing-residual.png",
    }

    try:
        suffix = source.suffix.lower()
        ffprobe = None
        video_meta = {}

        if suffix == ".pts":
            data = load_pts(source)
        elif suffix == ".csv":
            data = load_csv(source)
        else:
            ffprobe = find_executable("ffprobe")
            data = load_video(source, ffprobe)
            video_meta = probe_video_rates(source, ffprobe)

        if args.save_pts and data.source_type != "video":
            raise VideoTimingError("--save-pts is only valid for video input.")

        save_pts_path = output_dir / f"{stem}.pts" if args.save_pts else None
        output_paths = [] if args.no_graphs else list(graph_outputs.values())
        if save_pts_path is not None:
            output_paths.append(save_pts_path)
        prepare_outputs(output_paths, args.force)

        stats = analyze(data)

        reference_interval_us = stats.median_us
        reference_fps = (
            1_000_000.0 / reference_interval_us
            if reference_interval_us > 0
            else math.nan
        )
        interval_difference_pct = (
            100.0 * (stats.mean_us - reference_interval_us) / reference_interval_us
            if reference_interval_us > 0
            else math.nan
        )
        fps_difference_pct = (
            100.0 * (stats.effective_fps - reference_fps) / reference_fps
            if reference_fps > 0 and math.isfinite(reference_fps)
            else math.nan
        )

        print("Video timing analysis")
        print("---------------------")
        print(f"Source:        {source}")
        print(f"Source type:   {data.source_type}")
        print(f"Frames:        {stats.frames}")
        print(f"Intervals:     {stats.intervals}")
        print(f"Duration:      {fmt_s(stats.duration_us)} s")
        print(f"Mean:          {fmt_ms(stats.mean_us)} ms")
        print(f"Median:        {fmt_ms(stats.median_us)} ms")
        print(f"Min:           {fmt_ms(stats.min_us)} ms")
        print(f"Max:           {fmt_ms(stats.max_us)} ms")
        print(f"Std dev:       {fmt_ms(stats.stddev_us)} ms")
        print(f"Variance:      {stats.variance_us2 / 1_000_000.0:.9f} ms^2")
        print(f"Effective FPS: {stats.effective_fps:.9f}")
        print("")
        print("Timing reference")
        print("----------------")
        print(f"Reference interval:  {fmt_ms(reference_interval_us)} ms")
        print(f"Measured mean:       {fmt_ms(stats.mean_us)} ms")
        print(f"Interval difference: {interval_difference_pct:+.6f} %")
        print(f"Reference FPS:       {reference_fps:.9f}")
        print(f"Effective FPS:       {stats.effective_fps:.9f}")
        print(f"FPS difference:      {fps_difference_pct:+.6f} %")

        avg_rate = rate_to_float(video_meta.get("avg_frame_rate")) if video_meta else None
        r_rate = rate_to_float(video_meta.get("r_frame_rate")) if video_meta else None
        if avg_rate is not None:
            print(f"avg_frame_rate metadata: {avg_rate:.9f}")
        if r_rate is not None:
            print(f"r_frame_rate metadata:   {r_rate:.9f}")

        if stats.nonpositive_intervals:
            print(f"Warning: {stats.nonpositive_intervals} non-positive interval(s).")

        if data.source_type == "csv" and data.csv_delta_mismatch_count:
            print(
                "Warning: CSV delta_s differs from time-derived intervals in "
                f"{data.csv_delta_mismatch_count} row(s); max difference "
                f"{data.csv_delta_max_error_us} us. delta_s is used for analysis."
            )

        time_unit = "none"
        histogram_bins = 0
        if not args.no_graphs:
            time_unit, histogram_bins = make_graphs(
                data,
                stats,
                graph_outputs,
                time_unit_request=args.time_unit,
            )
            print("")
            print("Graphs:")
            for path in graph_outputs.values():
                print(f"  {path}")

        if save_pts_path is not None:
            video_pts = load_video_pts_module()
            video_pts.write_pts_file(save_pts_path, data.pts_us, overwrite=True)
            print(f"PTS saved:     {save_pts_path}")

        elapsed = time.perf_counter() - started

        log.add("program", PROGRAM)
        log.add("version", VERSION)
        log.add("run_time", stamp.isoformat(timespec="microseconds"))
        log.add("working_directory", cwd)
        log.add("output_directory", output_dir)
        log.add("input", source.resolve())
        log.add("source_type", data.source_type)
        log.add("time_unit_request", args.time_unit)
        log.add("graphs", not args.no_graphs)
        log.add("save_pts", bool(args.save_pts))
        log.add("")
        log.add("frames", stats.frames)
        log.add("intervals", stats.intervals)
        log.add("duration_us", stats.duration_us)
        log.add("duration_s", fmt_s(stats.duration_us))
        log.add("mean_interval_us", f"{stats.mean_us:.6f}")
        log.add("median_interval_us", f"{stats.median_us:.6f}")
        log.add("min_interval_us", stats.min_us)
        log.add("max_interval_us", stats.max_us)
        log.add("stddev_interval_us", f"{stats.stddev_us:.6f}")
        log.add("variance_interval_us2", f"{stats.variance_us2:.6f}")
        log.add("effective_fps", f"{stats.effective_fps:.12f}")
        log.add("reference_interval_us", f"{reference_interval_us:.6f}")
        log.add("reference_fps", f"{reference_fps:.12f}")
        log.add("interval_difference_percent", f"{interval_difference_pct:+.9f}")
        log.add("fps_difference_percent", f"{fps_difference_pct:+.9f}")
        log.add("nonpositive_intervals", stats.nonpositive_intervals)
        if video_meta:
            log.add("video_avg_frame_rate", video_meta.get("avg_frame_rate"))
            log.add("video_r_frame_rate", video_meta.get("r_frame_rate"))
            log.add("video_nb_frames", video_meta.get("nb_frames"))
            log.add("video_stream_duration", video_meta.get("duration"))
        if data.source_type == "csv":
            log.add("csv_delta_mismatch_count", data.csv_delta_mismatch_count)
            log.add("csv_delta_max_error_us", data.csv_delta_max_error_us)
        if not args.no_graphs:
            log.add("time_axis_unit", time_unit)
            log.add("histogram_bins", histogram_bins)
            for key, path in graph_outputs.items():
                log.add(f"graph_{key}", path.name)
        if save_pts_path is not None:
            log.add("saved_pts", save_pts_path.name)
        log.add("")
        log.add("status", "OK")
        log.add("elapsed_s", f"{elapsed:.6f}")
        log.write()

        print("")
        print(f"Log:           {log_path}")
        print(f"Elapsed:       {elapsed:.3f} s")
        return 0

    except Exception as exc:
        elapsed = time.perf_counter() - started
        log.add("program", PROGRAM)
        log.add("version", VERSION)
        log.add("run_time", stamp.isoformat(timespec="microseconds"))
        log.add("working_directory", cwd)
        log.add("output_directory", output_dir)
        log.add("input", source)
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
