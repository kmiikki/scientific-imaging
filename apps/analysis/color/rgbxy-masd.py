#!/usr/bin/env python3
"""Calculate successive-frame RGB/BW mean absolute and squared differences.

Author: Kim Miikki
Initial implementation: 2024-10-22

Reads x-*.csv (or y-*.csv with -y) in the input directory. The first CSV
column is the coordinate and the next four columns are R, G, B and BW.
Corresponding rows must represent the same spatial samples in each file.

MAD here means *mean absolute difference*, not deviation from a mean.
Original CSV column names, output filenames, and ordering are retained.
"""

from __future__ import annotations

if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--version"]:
        print("rgbxy-masd.py 1.0.0")
        raise SystemExit(0)

import argparse
import logging
import math
import sys
from pathlib import Path
from typing import Sequence

import matplotlib
matplotlib.use("Agg")  # Generate figures without a desktop or GUI.
import matplotlib.pyplot as plt
import numpy as np
import numpy.typing as npt
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "shared/usb-tools/camera_tests_10"))
from rgbxy_profile import read_profile
from frame_times import read_frame_times
import csv

LOGGER = logging.getLogger("rgbxy-masd")
CHANNELS = ("R", "G", "B", "BW")
COLUMNS = ("Time", "R_MAD", "G_MAD", "B_MAD", "BW_MAD",
           "R_MSD", "G_MSD", "B_MSD", "BW_MSD")
FloatArray = npt.NDArray[np.float64]


def calculate_differences(data1: FloatArray, data2: FloatArray) -> list[float]:
    """Compute per-channel MAD and MSD for aligned, consecutive CSV arrays."""
    if data1.shape != data2.shape or data1.ndim != 2 or data1.shape[1] != 4:
        raise ValueError("Data arrays must have the same (N, 4) shape")
    if data1.shape[0] == 0 or not np.isfinite(data1).all() or not np.isfinite(data2).all():
        raise ValueError("Input arrays must contain finite values and at least one row")
    delta = data2 - data1
    mad = np.mean(np.abs(delta), axis=0)
    msd = np.mean(delta ** 2, axis=0)
    if not np.isfinite(mad).all() or not np.isfinite(msd).all():
        raise ValueError("Difference calculations overflowed; check input values")
    return [float(x) for x in np.concatenate((mad, msd))]


def read_csv_data(path: Path, axis=None) -> tuple[FloatArray, FloatArray]:
    """Read all four channels from an RGBXY profile."""
    _, _, values = read_profile(path, axis=axis, layouts={CHANNELS})
    return values[:, 0], values[:, 1:]


def plot_series(time: FloatArray, data: FloatArray, indices: Sequence[int],
                colors: Sequence[str], labels: Sequence[str], ylabel: str,
                time_unit: str, dest: Path, dpi: int) -> None:
    """Write one of the four legacy-style plots without interactive display."""
    fig, ax = plt.subplots()
    try:
        ax.grid(True)
        # Legacy plots used zero as the x-axis origin. Only set explicit bounds
        # when the data permit valid increasing limits.
        if time[-1] > 0:
            ax.set_xlim(0, float(time[-1]))
        elif np.ptp(time) > 0:
            ax.set_xlim(float(time.min()), float(time.max()))
        maximum = float(np.max(data[:, list(indices)]))
        if maximum > 0:
            ax.set_ylim(0, maximum)
        for idx, color, label in zip(indices, colors, labels):
            ax.plot(time, data[:, idx], color=color, label=label)
        ax.set_xlabel(f"Time ({time_unit})")
        ax.set_ylabel(ylabel)
        ax.legend()
        fig.savefig(dest, dpi=dpi)
    finally:
        plt.close(fig)


def analyze(files: Sequence[Path], start: float, interval: float,
            time_unit: str, output_dir: Path, prefix: str, dpi: int, recorded_times=None) -> Path:
    """Analyze successive files, write the legacy CSV and optionally four plots."""
    if len(files) < 2:
        raise ValueError(f"At least two {prefix}*.csv files are required; found {len(files)}")
    results: list[list[float]] = []
    first_coordinates, previous = read_csv_data(files[0], prefix[0])
    show_interval = 1 if len(files) < 100 else 10
    for i, current_path in enumerate(files[1:]):
        coordinates, current = read_csv_data(current_path, prefix[0])
        if coordinates.shape != first_coordinates.shape or not np.array_equal(coordinates, first_coordinates):
            raise ValueError(f"{current_path}: coordinate column does not match {files[0]}")
        diffs = calculate_differences(previous, current)
        time = recorded_times[i + 1] if recorded_times is not None else start + (i + 1) * interval
        if not math.isfinite(time):
            raise ValueError("Computed time is not finite")
        results.append([time, *diffs])
        if i % show_interval == 0:
            LOGGER.info("Pair %d/%d: %.2f %s, BW_MSD = %.3f",
                        i + 1, len(files) - 1, time, time_unit, diffs[-1])
        previous = current

    values = np.asarray(results, dtype=np.float64)
    output_dir.mkdir(parents=True, exist_ok=True)
    csv_path = output_dir / f"rgb{prefix}mad-msd.csv"
    table = pd.DataFrame(values, columns=COLUMNS)
    if recorded_times is not None:
        table["Time"] = recorded_times[1:]
    table.to_csv(csv_path, index=False)
    LOGGER.info("Saved %s", csv_path)

    # A single difference interval is valid CSV output, but is not enough for
    # the original time-series plots (which expected at least two intervals).
    if len(values) < 2:
        LOGGER.warning("Only one interval: CSV saved; four plots skipped")
        return csv_path

    t, d = values[:, 0], values[:, 1:]
    plot_series(t, d, (0, 1, 2), ("r", "g", "b"),
                ("R_MAD", "G_MAD", "B_MAD"), "Mean Absolute Difference",
                time_unit, output_dir / "rgb-mad.png", dpi)
    plot_series(t, d, (4, 5, 6), ("r", "g", "b"),
                ("R_MSD", "G_MSD", "B_MSD"), "Mean Squared Difference",
                time_unit, output_dir / "rgb-msd.png", dpi)
    plot_series(t, d, (3,), ("k",), ("BW_MAD",),
                "Mean Absolute Difference - BW", time_unit,
                output_dir / "bw-mad.png", dpi)
    plot_series(t, d, (7,), ("k",), ("BW_MSD",),
                "Mean Squared Difference - BW", time_unit,
                output_dir / "bw-msd.png", dpi)
    return csv_path


def main(argv: Sequence[str] | None = None) -> int:
    """Parse CLI options and report expected input errors without tracebacks."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-s", type=float, metavar="START", help="Nominal start (default: 0)")
    parser.add_argument("-i", type=float, metavar="INTERVAL", help="Explicit nominal interval")
    parser.add_argument("-u", metavar="UNIT", help="Nominal time unit (default: s with -i)")
    parser.add_argument("-y", action="store_true", help="Analyze y-*.csv instead of x-*.csv")
    parser.add_argument("--input-dir", type=Path, default=Path("."), help="Source directory (default: current directory)")
    parser.add_argument("--output-dir", type=Path, default=Path("rgbxy-masd"), help="Output directory")
    parser.add_argument("--dpi", type=int, default=300, help="Plot DPI (default: 300)")
    parser.add_argument("--timestamps", type=Path, help="Join recorded relative seconds from Timelapse or Vid2pic CSV by image stem")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    if args.timestamps and any(value is not None for value in (args.s, args.i, args.u)):
        parser.error("--timestamps is exclusive with nominal time options")
    if args.i is None and (args.s is not None or args.u is not None):
        parser.error("select -i explicitly to use nominal time")
    start = 0.0 if args.s is None else args.s
    interval = 1.0 if args.i is None else args.i
    unit = "s" if args.timestamps or args.i is not None else "frame"
    unit = unit if args.u is None else args.u
    if not math.isfinite(start) or not math.isfinite(interval) or interval <= 0:
        parser.error("start must be finite and interval must be positive and finite")
    if not unit.strip():
        parser.error("time unit must be nonempty")
    if args.dpi <= 0:
        parser.error("DPI must be positive")
    prefix = "y-" if args.y else "x-"
    try:
        files = sorted(args.input_dir.glob(f"{prefix}*.csv"))
        LOGGER.info("Found %d input CSV files", len(files))
        times = None
        if args.timestamps:
            keys = [p.stem[2:] for p in files]
            lookup = read_frame_times(args.timestamps, keys, profiles=True)
            times = [lookup[key] for key in keys]
        analyze(files, start, interval, unit, args.output_dir, prefix, args.dpi, times)
    except (OSError, ValueError, OverflowError, csv.Error) as exc:
        LOGGER.error("%s", exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
