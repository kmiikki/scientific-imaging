#!/usr/bin/env python3
"""
wb-settling-scan.py

Generic OpenCV/V4L2 white-balance settling test.

Purpose
-------
Find the shortest reliable number of frames to discard after changing
white_balance_temperature. The test compares several discard counts against
a longer reference scan.

The camera is not assumed to be a Logitech C920. V4L2 controls and capture
modes are queried from the selected device.

Primary metric
--------------
    d = (|R-G| + |R-B| + |G-B|) / 3

Default workflow
----------------
1. Discover white_balance_temperature min/max/step.
2. Disable automatic white balance when a supported auto-WB control exists.
3. Auto-select the largest OpenCV-friendly capture mode that can provide
   at least 30 fps (MJPG or YUYV by default).
4. Use a centered 320x240 pixel ROI.
5. Generate 11 CT points across the camera's full CT range.
6. Run a 10-frame reference scan.
7. Run discard scans 6, 7, 8, 9 frames.
8. Run a second 10-frame reference scan.
9. Compare each scan against the mean of the two reference scans.

The default 6..10 frame set is only a test set. The final calibration program
should use a time-based settling rule derived from this measurement.

Requirements
------------
- Python 3
- numpy
- OpenCV Python bindings
- v4l2-ctl (v4l-utils)

Example
-------
    python wb-settling-scan.py --device /dev/video0

Verbose per-CT output:
    python wb-settling-scan.py -v
"""

from __future__ import annotations

if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--version"]:
        print("wb-settling-scan.py 1.0.0")
        raise SystemExit(0)

import argparse
import csv
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np


ROI_MODES = [
    (320, 240),
    (640, 480),
    (800, 600),
    (1024, 768),
    (1280, 1024),
    (1920, 1080),
]

AUTO_WB_CANDIDATES = (
    "white_balance_automatic",
    "white_balance_temperature_auto",
    "auto_white_balance",
)

DEFAULT_ALLOWED_FOURCC = ("MJPG", "YUYV")


@dataclass(frozen=True)
class CaptureMode:
    fourcc: str
    width: int
    height: int
    fps: float
    compressed: bool

    @property
    def pixels(self) -> int:
        return self.width * self.height


@dataclass
class ControlInfo:
    name: str
    control_type: str
    minimum: int | None = None
    maximum: int | None = None
    step: int | None = None
    default: int | None = None
    value: int | None = None
    inactive: bool = False


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Measure V4L2 white-balance settling time using OpenCV."
    )
    p.add_argument(
        "--device", default="/dev/video0",
        help="V4L2 device (default: /dev/video0)",
    )
    p.add_argument(
        "-m", "--mode", type=int, default=0,
        help=f"Centered ROI mode 0-{len(ROI_MODES)-1} (default: 0)",
    )
    p.add_argument(
        "--roi-width", type=int,
        help="Override ROI width in pixels",
    )
    p.add_argument(
        "--roi-height", type=int,
        help="Override ROI height in pixels",
    )
    p.add_argument(
        "--min-fps", type=float, default=30.0,
        help="Minimum FPS for automatic capture selection (default: 30)",
    )
    p.add_argument(
        "--fourcc",
        help="Force FOURCC, e.g. MJPG or YUYV",
    )
    p.add_argument(
        "--width", type=int,
        help="Force capture width; use together with --height",
    )
    p.add_argument(
        "--height", type=int,
        help="Force capture height; use together with --width",
    )
    p.add_argument(
        "--fps", type=float,
        help="Force/request capture FPS",
    )
    p.add_argument(
        "--discard-values", default="6,7,8,9,10",
        help="Comma-separated discard-frame values (default: 6,7,8,9,10)",
    )
    p.add_argument(
        "--reference", type=int, default=10,
        help="Reference discard count, measured before and after tests (default: 10)",
    )
    p.add_argument(
        "--measure", type=int, default=3,
        help="Frames averaged per CT point (default: 3)",
    )
    p.add_argument(
        "--intervals", type=int, default=10,
        help="CT intervals across hardware range; points=intervals+1 (default: 10)",
    )
    p.add_argument(
        "--pre-scan-settle", type=float, default=0.5,
        help="Seconds to settle at scan start CT before each scan (default: 0.5)",
    )
    p.add_argument(
        "--prefix", default="wb-settling-scan",
        help="Output filename prefix",
    )
    p.add_argument(
        "-v", "--verbose", action="store_true",
        help="Print every CT measurement",
    )
    return p.parse_args()


def run_v4l2(device: str, extra: list[str]) -> str:
    cmd = ["v4l2-ctl", "-d", device] + extra
    result = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if result.returncode != 0:
        msg = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(f"{' '.join(cmd)} failed: {msg}")
    return result.stdout


def set_control(device: str, name: str, value: int) -> float:
    t0 = time.perf_counter()
    run_v4l2(device, ["-c", f"{name}={value}"])
    return time.perf_counter() - t0


def parse_controls(device: str) -> dict[str, ControlInfo]:
    text = run_v4l2(device, ["--list-ctrls"])
    controls: dict[str, ControlInfo] = {}

    line_re = re.compile(
        r"^\s*([A-Za-z0-9_]+)\s+0x[0-9A-Fa-f]+\s+\(([^)]+)\)\s*:\s*(.*)$"
    )
    number_re = re.compile(r"\b(min|max|step|default|value)=(-?\d+)\b")

    for line in text.splitlines():
        m = line_re.match(line)
        if not m:
            continue

        name, control_type, rest = m.groups()
        values = {k: int(v) for k, v in number_re.findall(rest)}

        controls[name] = ControlInfo(
            name=name,
            control_type=control_type,
            minimum=values.get("min"),
            maximum=values.get("max"),
            step=values.get("step"),
            default=values.get("default"),
            value=values.get("value"),
            inactive=("inactive" in rest),
        )

    return controls


def disable_auto_wb(device: str, controls: dict[str, ControlInfo]) -> str | None:
    for name in AUTO_WB_CANDIDATES:
        if name in controls:
            set_control(device, name, 0)
            return name
    return None


def parse_capture_modes(device: str) -> list[CaptureMode]:
    text = run_v4l2(device, ["--list-formats-ext"])
    modes: list[CaptureMode] = []

    current_fourcc: str | None = None
    current_compressed = False
    current_size: tuple[int, int] | None = None

    fmt_re = re.compile(r"^\s*\[\d+\]:\s+'([^']+)'\s+\((.*)\)$")
    size_re = re.compile(r"^\s*Size:\s+Discrete\s+(\d+)x(\d+)")
    fps_re = re.compile(r"\(([\d.]+)\s+fps\)")

    for line in text.splitlines():
        m = fmt_re.match(line)
        if m:
            current_fourcc = m.group(1)
            current_compressed = "compressed" in m.group(2).lower()
            current_size = None
            continue

        m = size_re.match(line)
        if m:
            current_size = (int(m.group(1)), int(m.group(2)))
            continue

        m = fps_re.search(line)
        if m and current_fourcc and current_size:
            modes.append(
                CaptureMode(
                    fourcc=current_fourcc,
                    width=current_size[0],
                    height=current_size[1],
                    fps=float(m.group(1)),
                    compressed=current_compressed,
                )
            )

    if not modes:
        raise RuntimeError("No discrete V4L2 capture modes could be parsed.")

    return modes


def choose_capture_mode(
    modes: list[CaptureMode],
    args: argparse.Namespace,
    roi_width: int,
    roi_height: int,
) -> CaptureMode:
    allowed = list(modes)

    if args.fourcc:
        requested = args.fourcc.upper()
        allowed = [m for m in allowed if m.fourcc == requested]
    else:
        allowed = [m for m in allowed if m.fourcc in DEFAULT_ALLOWED_FOURCC]

    if args.width is not None or args.height is not None:
        if args.width is None or args.height is None:
            raise ValueError("--width and --height must be used together.")
        allowed = [
            m for m in allowed
            if m.width == args.width and m.height == args.height
        ]

    if args.fps is not None:
        # Exact-ish match because v4l2 reports decimal FPS values.
        allowed = [m for m in allowed if abs(m.fps - args.fps) < 0.01]
    else:
        allowed = [m for m in allowed if m.fps >= args.min_fps]

    allowed = [
        m for m in allowed
        if m.width >= roi_width and m.height >= roi_height
    ]

    if not allowed:
        raise RuntimeError(
            "No capture mode matches the requested format/resolution/FPS "
            "and contains the selected ROI. Lower --min-fps or specify "
            "--fourcc/--width/--height/--fps explicitly."
        )

    # Largest image first. At equal size prefer uncompressed, then higher FPS.
    allowed.sort(
        key=lambda m: (m.pixels, not m.compressed, m.fps),
        reverse=True,
    )
    return allowed[0]


def open_capture(device: str, mode: CaptureMode) -> cv2.VideoCapture:
    cap = cv2.VideoCapture(device, cv2.CAP_V4L2)
    if not cap.isOpened():
        raise RuntimeError(f"Cannot open {device}")

    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*mode.fourcc))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, mode.width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, mode.height)
    cap.set(cv2.CAP_PROP_FPS, mode.fps)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

    return cap


def fourcc_to_string(value: float) -> str:
    n = int(value)
    return "".join(chr((n >> (8 * i)) & 0xFF) for i in range(4)).strip("\x00")


def actual_capture_info(cap: cv2.VideoCapture) -> tuple[int, int, float, str]:
    return (
        int(round(cap.get(cv2.CAP_PROP_FRAME_WIDTH))),
        int(round(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))),
        float(cap.get(cv2.CAP_PROP_FPS)),
        fourcc_to_string(cap.get(cv2.CAP_PROP_FOURCC)),
    )


def read_frame(cap: cv2.VideoCapture) -> np.ndarray:
    ok, frame = cap.read()
    if not ok or frame is None:
        raise RuntimeError("Camera frame read failed.")
    return frame


def discard_frames(cap: cv2.VideoCapture, count: int) -> None:
    for _ in range(count):
        if not cap.grab():
            raise RuntimeError("Camera frame grab failed.")


def centered_roi(
    frame: np.ndarray,
    roi_width: int,
    roi_height: int,
) -> np.ndarray:
    h, w = frame.shape[:2]
    if roi_width > w or roi_height > h:
        raise RuntimeError(
            f"ROI {roi_width}x{roi_height} does not fit frame {w}x{h}."
        )
    x0 = (w - roi_width) // 2
    y0 = (h - roi_height) // 2
    return frame[y0:y0 + roi_height, x0:x0 + roi_width]


def rgb_and_d(
    frame: np.ndarray,
    roi_width: int,
    roi_height: int,
) -> tuple[float, float, float, float]:
    roi = centered_roi(frame, roi_width, roi_height)

    # OpenCV images are BGR.
    b, g, r = np.mean(roi, axis=(0, 1), dtype=np.float64)

    d = (
        abs(r - g)
        + abs(r - b)
        + abs(g - b)
    ) / 3.0

    return float(r), float(g), float(b), float(d)


def generate_ct_points(
    minimum: int,
    maximum: int,
    step: int,
    intervals: int,
) -> list[int]:
    if intervals < 1:
        raise ValueError("--intervals must be >= 1")
    if step < 1:
        raise ValueError("Invalid V4L2 CT step.")

    # Work in discrete hardware control indices.
    n_steps = (maximum - minimum) // step
    if n_steps < 1:
        return [minimum]

    if n_steps <= intervals:
        return [minimum + i * step for i in range(n_steps + 1)]

    indices = np.linspace(0, n_steps, intervals + 1)
    indices = np.rint(indices).astype(int)

    points: list[int] = []
    for idx in indices:
        value = minimum + int(idx) * step
        if not points or value != points[-1]:
            points.append(value)

    return points


def settle_at_start(
    cap: cv2.VideoCapture,
    device: str,
    ct: int,
    seconds: float,
) -> None:
    set_control(device, "white_balance_temperature", ct)
    deadline = time.perf_counter() + max(0.0, seconds)
    while time.perf_counter() < deadline:
        if not cap.grab():
            raise RuntimeError("Camera frame grab failed during pre-scan settle.")


def measure_ct(
    cap: cv2.VideoCapture,
    device: str,
    ct: int,
    discard: int,
    measure: int,
    roi_width: int,
    roi_height: int,
) -> dict[str, float | int]:
    control_time = set_control(device, "white_balance_temperature", ct)

    t0 = time.perf_counter()
    discard_frames(cap, discard)
    settle_elapsed = time.perf_counter() - t0

    values = []
    for _ in range(measure):
        frame = read_frame(cap)
        values.append(rgb_and_d(frame, roi_width, roi_height))

    arr = np.asarray(values, dtype=np.float64)

    r = float(np.mean(arr[:, 0]))
    g = float(np.mean(arr[:, 1]))
    b = float(np.mean(arr[:, 2]))

    # Primary metric is calculated from mean RGB values.
    d = (
        abs(r - g)
        + abs(r - b)
        + abs(g - b)
    ) / 3.0

    return {
        "ct_K": ct,
        "R_mean": r,
        "G_mean": g,
        "B_mean": b,
        "d": float(d),
        "d_frame_std": float(np.std(arr[:, 3], ddof=1)) if measure > 1 else 0.0,
        "control_time_s": float(control_time),
        "discard_time_s": float(settle_elapsed),
    }


def run_scan(
    cap: cv2.VideoCapture,
    device: str,
    ct_points: list[int],
    discard: int,
    measure: int,
    roi_width: int,
    roi_height: int,
    pre_scan_settle: float,
    label: str,
    verbose: bool,
) -> list[dict[str, float | int | str]]:
    settle_at_start(
        cap, device, ct_points[0], pre_scan_settle
    )

    rows: list[dict[str, float | int | str]] = []

    print(
        f"{label}: discard={discard} frames"
    )

    for i, ct in enumerate(ct_points, start=1):
        row = measure_ct(
            cap=cap,
            device=device,
            ct=ct,
            discard=discard,
            measure=measure,
            roi_width=roi_width,
            roi_height=roi_height,
        )
        row["scan"] = label
        row["discard_frames"] = discard
        rows.append(row)

        if verbose:
            print(
                f"  {i:2d}/{len(ct_points):2d} "
                f"CT={ct:5d} K  "
                f"R={float(row['R_mean']):8.3f}  "
                f"G={float(row['G_mean']):8.3f}  "
                f"B={float(row['B_mean']):8.3f}  "
                f"d={float(row['d']):8.3f}  "
                f"discard_time={float(row['discard_time_s']):.3f}s"
            )

    best = min(rows, key=lambda x: float(x["d"]))
    mean_discard_time = float(
        np.mean([float(r["discard_time_s"]) for r in rows])
    )
    print(
        f"  minimum CT={int(best['ct_K'])} K, "
        f"d={float(best['d']):.6f}, "
        f"mean discard time={mean_discard_time:.3f} s"
    )

    return rows


def rows_by_ct(rows: list[dict[str, float | int | str]]) -> dict[int, dict]:
    return {int(r["ct_K"]): r for r in rows}


def reference_mean(
    ref_a: list[dict[str, float | int | str]],
    ref_b: list[dict[str, float | int | str]],
) -> dict[int, float]:
    a = rows_by_ct(ref_a)
    b = rows_by_ct(ref_b)
    common = sorted(set(a) & set(b))
    return {
        ct: (float(a[ct]["d"]) + float(b[ct]["d"])) / 2.0
        for ct in common
    }


def write_raw_csv(path: Path, all_rows: list[dict]) -> None:
    fields = [
        "scan",
        "discard_frames",
        "ct_K",
        "R_mean",
        "G_mean",
        "B_mean",
        "d",
        "d_frame_std",
        "control_time_s",
        "discard_time_s",
    ]
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for row in all_rows:
            writer.writerow({k: row.get(k) for k in fields})


def write_summary_csv(
    path: Path,
    candidates: list[tuple[int, list[dict]]],
    ref_mean: dict[int, float],
    actual_fps: float,
) -> list[dict[str, float | int]]:
    summary: list[dict[str, float | int]] = []

    for discard, rows in candidates:
        by_ct = rows_by_ct(rows)
        common = sorted(set(by_ct) & set(ref_mean))

        diffs = np.asarray(
            [float(by_ct[ct]["d"]) - ref_mean[ct] for ct in common],
            dtype=np.float64,
        )

        best = min(rows, key=lambda x: float(x["d"]))
        mean_discard_time = float(
            np.mean([float(r["discard_time_s"]) for r in rows])
        )

        summary.append({
            "discard_frames": discard,
            "nominal_discard_time_s":
                (discard / actual_fps) if actual_fps > 0 else float("nan"),
            "measured_mean_discard_time_s": mean_discard_time,
            "minimum_ct_K": int(best["ct_K"]),
            "minimum_d": float(best["d"]),
            "mean_abs_delta_d_vs_reference": float(np.mean(np.abs(diffs))),
            "max_abs_delta_d_vs_reference": float(np.max(np.abs(diffs))),
        })

    fields = [
        "discard_frames",
        "nominal_discard_time_s",
        "measured_mean_discard_time_s",
        "minimum_ct_K",
        "minimum_d",
        "mean_abs_delta_d_vs_reference",
        "max_abs_delta_d_vs_reference",
    ]

    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(summary)

    return summary


def parse_discard_values(text: str) -> list[int]:
    values: list[int] = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        value = int(part)
        if value < 0:
            raise ValueError("Discard frame counts must be >= 0.")
        if value not in values:
            values.append(value)

    if not values:
        raise ValueError("At least one discard value is required.")

    return values


def main() -> int:
    args = parse_args()

    try:
        if args.mode < 0 or args.mode >= len(ROI_MODES):
            raise ValueError(
                f"ROI mode must be 0-{len(ROI_MODES)-1}."
            )

        if (args.roi_width is None) != (args.roi_height is None):
            raise ValueError(
                "--roi-width and --roi-height must be used together."
            )

        if args.measure < 1:
            raise ValueError("--measure must be >= 1.")

        if args.reference < 0:
            raise ValueError("--reference must be >= 0.")

        discard_values = parse_discard_values(args.discard_values)

        if args.roi_width is not None:
            roi_width = args.roi_width
            roi_height = args.roi_height
        else:
            roi_width, roi_height = ROI_MODES[args.mode]

        controls = parse_controls(args.device)

        ct_control = controls.get("white_balance_temperature")
        if ct_control is None:
            raise RuntimeError(
                "Camera does not expose V4L2 white_balance_temperature."
            )

        if (
            ct_control.minimum is None
            or ct_control.maximum is None
            or ct_control.step is None
        ):
            raise RuntimeError(
                "Could not read white_balance_temperature min/max/step."
            )

        auto_name = disable_auto_wb(args.device, controls)

        # Re-read controls after disabling auto WB.
        controls = parse_controls(args.device)
        ct_control = controls["white_balance_temperature"]

        ct_points = generate_ct_points(
            ct_control.minimum,
            ct_control.maximum,
            ct_control.step,
            args.intervals,
        )

        modes = parse_capture_modes(args.device)
        selected = choose_capture_mode(
            modes, args, roi_width, roi_height
        )

        cap = open_capture(args.device, selected)
        if not cap.isOpened():
            raise RuntimeError(f"Cannot open {args.device}")

        try:
            # Read a few frames so OpenCV/V4L2 settles after opening.
            for _ in range(3):
                read_frame(cap)

            width, height, actual_fps, actual_fourcc = actual_capture_info(cap)

            if roi_width > width or roi_height > height:
                raise RuntimeError(
                    f"ROI {roi_width}x{roi_height} does not fit actual "
                    f"capture {width}x{height}."
                )

            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            raw_path = Path(f"{args.prefix}-{stamp}.csv")
            summary_path = Path(f"{args.prefix}-{stamp}-summary.csv")
            log_path = Path(f"{args.prefix}-{stamp}.log")

            print("WB settling scan")
            print("================")
            print(f"Device:        {args.device}")
            print(
                f"Capture:       {width}x{height} "
                f"{actual_fourcc} @ {actual_fps:.3f} fps"
            )
            print(
                f"ROI:           {roi_width}x{roi_height} "
                f"({roi_width * roi_height} pixels)"
            )
            print(
                f"CT control:    {ct_control.minimum}..."
                f"{ct_control.maximum}, step={ct_control.step}"
            )
            print(
                f"CT points:     {', '.join(str(x) for x in ct_points)}"
            )
            print(
                f"Auto WB:       "
                f"{'disabled via ' + auto_name if auto_name else 'no known auto-WB control found'}"
            )
            print(
                f"Discard tests: {', '.join(str(x) for x in discard_values)} frames"
            )
            if actual_fps > 0:
                sec_text = ", ".join(
                    f"{n}={n/actual_fps:.3f}s"
                    for n in discard_values
                )
                print(f"Nominal times: {sec_text}")
            print(f"Measure:       {args.measure} frames/CT")
            print("Metric:        d = (|R-G| + |R-B| + |G-B|) / 3")
            print()

            all_rows: list[dict] = []

            ref_a = run_scan(
                cap, args.device, ct_points,
                args.reference, args.measure,
                roi_width, roi_height,
                args.pre_scan_settle,
                "reference-A",
                args.verbose,
            )
            all_rows.extend(ref_a)

            candidates: list[tuple[int, list[dict]]] = []
            for discard in discard_values:
                if discard == args.reference:
                    # The bracketing reference already tests this value.
                    continue

                rows = run_scan(
                    cap, args.device, ct_points,
                    discard, args.measure,
                    roi_width, roi_height,
                    args.pre_scan_settle,
                    f"discard-{discard}",
                    args.verbose,
                )
                all_rows.extend(rows)
                candidates.append((discard, rows))

            ref_b = run_scan(
                cap, args.device, ct_points,
                args.reference, args.measure,
                roi_width, roi_height,
                args.pre_scan_settle,
                "reference-B",
                args.verbose,
            )
            all_rows.extend(ref_b)

            # Include the reference value itself in the summary as a zero-baseline
            # candidate using the mean of A and B only for its reported minimum.
            ref_avg_rows: list[dict] = []
            a_by = rows_by_ct(ref_a)
            b_by = rows_by_ct(ref_b)
            for ct in sorted(set(a_by) & set(b_by)):
                row = dict(a_by[ct])
                row["scan"] = f"discard-{args.reference}-reference-mean"
                row["discard_frames"] = args.reference
                for key in ("R_mean", "G_mean", "B_mean", "d",
                            "d_frame_std", "control_time_s", "discard_time_s"):
                    row[key] = (float(a_by[ct][key]) + float(b_by[ct][key])) / 2.0
                ref_avg_rows.append(row)

            candidates.append((args.reference, ref_avg_rows))
            candidates.sort(key=lambda x: x[0])

            ref_mean = reference_mean(ref_a, ref_b)

            write_raw_csv(raw_path, all_rows)
            summary = write_summary_csv(
                summary_path, candidates, ref_mean, actual_fps
            )

            print()
            print("Comparison against bracketing reference")
            print("----------------------------------------")
            print(
                "discard   nominal(s)   measured(s)   min CT   "
                "mean |Δd|   max |Δd|"
            )
            for row in summary:
                nominal = float(row["nominal_discard_time_s"])
                measured = float(row["measured_mean_discard_time_s"])
                print(
                    f"{int(row['discard_frames']):7d}   "
                    f"{nominal:10.3f}   "
                    f"{measured:11.3f}   "
                    f"{int(row['minimum_ct_K']):6d}   "
                    f"{float(row['mean_abs_delta_d_vs_reference']):9.6f}   "
                    f"{float(row['max_abs_delta_d_vs_reference']):8.6f}"
                )

            log_lines = [
                "WB settling scan",
                "================",
                f"Date/time: {datetime.now().isoformat(timespec='seconds')}",
                f"Device: {args.device}",
                (
                    f"Capture: {width}x{height} "
                    f"{actual_fourcc} @ {actual_fps:.3f} fps"
                ),
                f"ROI: {roi_width}x{roi_height}",
                f"ROI pixels: {roi_width * roi_height}",
                (
                    f"CT: min={ct_control.minimum}, "
                    f"max={ct_control.maximum}, step={ct_control.step}"
                ),
                f"CT points: {ct_points}",
                f"Auto WB control: {auto_name}",
                f"Discard values: {discard_values}",
                f"Reference discard: {args.reference}",
                f"Measure frames: {args.measure}",
                f"Pre-scan settle: {args.pre_scan_settle} s",
                "",
                "Metric:",
                "d = (|R-G| + |R-B| + |G-B|) / 3",
                "",
                "Summary:",
            ]

            for row in summary:
                log_lines.append(
                    (
                        f"discard={int(row['discard_frames'])}: "
                        f"nominal={float(row['nominal_discard_time_s']):.6f}s, "
                        f"measured={float(row['measured_mean_discard_time_s']):.6f}s, "
                        f"min_ct={int(row['minimum_ct_K'])}, "
                        f"min_d={float(row['minimum_d']):.6f}, "
                        f"mean_abs_delta_d={float(row['mean_abs_delta_d_vs_reference']):.6f}, "
                        f"max_abs_delta_d={float(row['max_abs_delta_d_vs_reference']):.6f}"
                    )
                )

            log_lines += [
                "",
                f"Raw CSV: {raw_path}",
                f"Summary CSV: {summary_path}",
            ]
            log_path.write_text(
                "\n".join(log_lines) + "\n",
                encoding="utf-8",
            )

            print()
            print(f"Raw CSV:     {raw_path}")
            print(f"Summary CSV: {summary_path}")
            print(f"Log:         {log_path}")

            return 0

        finally:
            cap.release()
            cv2.destroyAllWindows()

    except KeyboardInterrupt:
        print("\nInterrupted.")
        return 130
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
