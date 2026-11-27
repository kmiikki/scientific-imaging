#!/usr/bin/env python3
"""
wb-step-response.py

Measure the frame-by-frame response of a V4L2 camera to manual
white-balance temperature changes.

Primary metric:
    d = (|R-G| + |R-B| + |G-B|) / 3

Requirements:
    - Python 3
    - numpy
    - opencv-python / OpenCV Python bindings
    - v4l2-ctl (v4l-utils)

Example:
    python wb-step-response.py --device /dev/video0

Controls:
    - Select a neutral gray/white ROI when prompted.
    - ENTER/SPACE accepts the ROI.
    - ESC/cancel exits.

The script:
    1. Opens the camera with OpenCV/V4L2.
    2. Disables automatic white balance.
    3. Lets the user select a neutral ROI.
    4. Alternates between two WB temperatures.
    5. Logs every frame after each WB change to CSV.
"""

from __future__ import annotations

if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--version"]:
        print("wb-step-response.py 1.0.0")
        raise SystemExit(0)

import argparse
import csv
import subprocess
import sys
import time
from pathlib import Path

import cv2
import numpy as np


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Measure V4L2 white-balance step response frame by frame."
    )
    p.add_argument("--device", default="/dev/video0",
                   help="V4L2 device (default: /dev/video0)")
    p.add_argument("--low", type=int, default=2000,
                   help="Low WB temperature in K (default: 2000)")
    p.add_argument("--high", type=int, default=6500,
                   help="High WB temperature in K (default: 6500)")
    p.add_argument("--cycles", type=int, default=3,
                   help="Number of low<->high cycles (default: 3)")
    p.add_argument("--frames", type=int, default=30,
                   help="Frames recorded after each WB change (default: 30)")
    p.add_argument("--stabilize-frames", type=int, default=30,
                   help="Frames discarded before the first measured step (default: 30)")
    p.add_argument("--width", type=int, default=0,
                   help="Requested capture width; 0 = leave unchanged")
    p.add_argument("--height", type=int, default=0,
                   help="Requested capture height; 0 = leave unchanged")
    p.add_argument("--fps", type=float, default=0.0,
                   help="Requested FPS; 0 = leave unchanged")
    p.add_argument("--output", default="wb-step-response.csv",
                   help="CSV output path (default: wb-step-response.csv)")
    return p.parse_args()


def run_v4l2(device: str, control: str, value: int) -> float:
    """
    Set one V4L2 control.
    Returns elapsed command time in seconds.
    """
    cmd = [
        "v4l2-ctl",
        "-d", device,
        "-c", f"{control}={value}",
    ]

    t0 = time.perf_counter()
    result = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    dt = time.perf_counter() - t0

    if result.returncode != 0:
        msg = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(
            f"v4l2-ctl failed while setting {control}={value}: {msg}"
        )

    return dt


def read_frame(cap: cv2.VideoCapture) -> tuple[np.ndarray, float]:
    """
    Read one frame and return (frame, timestamp_perf_counter).
    Timestamp is taken immediately after VideoCapture.read() returns.
    """
    ok, frame = cap.read()
    t = time.perf_counter()

    if not ok or frame is None:
        raise RuntimeError("Camera frame read failed.")

    return frame, t


def roi_means_and_distance(
    frame: np.ndarray,
    roi: tuple[int, int, int, int],
) -> tuple[float, float, float, float]:
    """
    Return R_avg, G_avg, B_avg and Kim's d metric for the selected ROI.
    """
    x, y, w, h = roi
    crop = frame[y:y + h, x:x + w]

    if crop.size == 0:
        raise RuntimeError("Selected ROI is empty.")

    # OpenCV frames are BGR.
    b_avg, g_avg, r_avg = np.mean(crop, axis=(0, 1), dtype=np.float64)

    d = (
        abs(r_avg - g_avg)
        + abs(r_avg - b_avg)
        + abs(g_avg - b_avg)
    ) / 3.0

    return float(r_avg), float(g_avg), float(b_avg), float(d)


def main() -> int:
    args = parse_args()

    if args.low == args.high:
        print("ERROR: --low and --high must be different.", file=sys.stderr)
        return 2

    if args.cycles < 1 or args.frames < 1 or args.stabilize_frames < 0:
        print("ERROR: cycles/frames must be positive and stabilize-frames >= 0.",
              file=sys.stderr)
        return 2

    output_path = Path(args.output)

    cap = cv2.VideoCapture(args.device, cv2.CAP_V4L2)
    if not cap.isOpened():
        print(f"ERROR: Cannot open {args.device}", file=sys.stderr)
        return 1

    try:
        # Request minimal buffering if the backend supports it.
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

        if args.width > 0:
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, args.width)
        if args.height > 0:
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, args.height)
        if args.fps > 0:
            cap.set(cv2.CAP_PROP_FPS, args.fps)

        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        fps = cap.get(cv2.CAP_PROP_FPS)

        print(f"Device:     {args.device}")
        print(f"Capture:    {width} x {height}")
        print(f"FPS:        {fps:.3f}")
        print(f"WB range:   {args.low} K <-> {args.high} K")
        print(f"Cycles:     {args.cycles}")
        print(f"Frames/step:{args.frames}")
        print()

        # Turn off automatic white balance.
        dt_auto = run_v4l2(args.device, "white_balance_automatic", 0)
        print(f"Automatic WB disabled ({dt_auto * 1000:.1f} ms).")

        # Put camera at the low value first and let it settle.
        dt_low = run_v4l2(args.device, "white_balance_temperature", args.low)
        print(f"Initial WB set to {args.low} K ({dt_low * 1000:.1f} ms).")

        for _ in range(args.stabilize_frames):
            read_frame(cap)

        # Select ROI from a current stable frame.
        frame, _ = read_frame(cap)
        print()
        print("Select a neutral gray/white ROI.")
        print("Press ENTER or SPACE to accept; ESC/cancel to abort.")

        roi_cv = cv2.selectROI(
            "WB step response - select neutral ROI",
            frame,
            showCrosshair=True,
            fromCenter=False,
        )
        cv2.destroyWindow("WB step response - select neutral ROI")

        roi = tuple(int(v) for v in roi_cv)
        x, y, w, h = roi

        if w <= 0 or h <= 0:
            print("ROI selection cancelled.")
            return 0

        print(f"ROI:        x={x}, y={y}, w={w}, h={h}")
        print()

        fieldnames = [
            "step",
            "direction",
            "target_temperature_K",
            "frame_after_change",
            "time_after_control_s",
            "v4l2_control_time_s",
            "R_avg",
            "G_avg",
            "B_avg",
            "distance_d",
        ]

        rows: list[dict[str, object]] = []

        current = args.low
        total_steps = args.cycles * 2

        print("Recording step response...")
        print()

        for step in range(1, total_steps + 1):
            target = args.high if current == args.low else args.low
            direction = f"{current}->{target}"

            control_start = time.perf_counter()
            control_dt = run_v4l2(
                args.device,
                "white_balance_temperature",
                target,
            )
            control_return = time.perf_counter()

            print(
                f"Step {step:02d}/{total_steps:02d}: "
                f"{direction} K, control={control_dt * 1000:.1f} ms"
            )

            for frame_no in range(1, args.frames + 1):
                frame, frame_time = read_frame(cap)

                r_avg, g_avg, b_avg, d = roi_means_and_distance(frame, roi)
                elapsed = frame_time - control_return

                row = {
                    "step": step,
                    "direction": direction,
                    "target_temperature_K": target,
                    "frame_after_change": frame_no,
                    "time_after_control_s": elapsed,
                    "v4l2_control_time_s": control_dt,
                    "R_avg": r_avg,
                    "G_avg": g_avg,
                    "B_avg": b_avg,
                    "distance_d": d,
                }
                rows.append(row)

                print(
                    f"  frame {frame_no:02d}  "
                    f"t={elapsed:7.4f} s  "
                    f"R={r_avg:8.3f}  "
                    f"G={g_avg:8.3f}  "
                    f"B={b_avg:8.3f}  "
                    f"d={d:8.3f}"
                )

            current = target
            print()

        with output_path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)

        print(f"CSV written: {output_path}")
        print()
        print("Primary metric:")
        print("  d = (|R-G| + |R-B| + |G-B|) / 3")
        print()
        print(
            "Inspect distance_d versus frame_after_change/time_after_control_s "
            "to determine how many frames should be discarded after a WB change."
        )

    except KeyboardInterrupt:
        print("\nInterrupted.")
        return 130
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    finally:
        cap.release()
        cv2.destroyAllWindows()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
