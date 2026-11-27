#!/usr/bin/env python3
"""
wb-format-compare.py

Compare Logitech C920 white-balance measurements using FHD YUYV and MJPG
capture modes with the same centered ROI and the same white-balance
temperature values.

Metric:
    d = (|R-G| + |R-B| + |G-B|) / 3

Default test:
    - Capture resolution: 1920x1080
    - YUYV @ 5 fps, MJPG @ 30 fps
    - ROI mode 0: centered 320x240 pixels
    - CT range: 2000...6500 K divided into 10 intervals = 11 points
    - 5 discarded frames after each CT change
    - 3 measured frames per CT

ROI modes (absolute pixels from the FHD frame):
    0 =  320x240   (default)
    1 =  640x480
    2 =  800x600
    3 = 1024x768
    4 = 1280x1024
    5 = 1920x1080  (full FHD)
"""

from __future__ import annotations

if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--version"]:
        print("wb-format-compare.py 1.0.0")
        raise SystemExit(0)

import argparse
import csv
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

CAPTURE_WIDTH = 1920
CAPTURE_HEIGHT = 1080
ROI_MODES = [
    (320, 240),
    (640, 480),
    (800, 600),
    (1024, 768),
    (1280, 1024),
    (1920, 1080),
]


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Compare FHD YUYV and MJPG for RGB/d white-balance measurements."
    )
    p.add_argument("--device", default="/dev/video0")
    p.add_argument("-m", "--mode", type=int, default=0,
                   help=f"Centered ROI mode 0-{len(ROI_MODES)-1} (default: 0)")
    p.add_argument("--start", type=int, default=2000)
    p.add_argument("--end", type=int, default=6500)
    p.add_argument("--intervals", type=int, default=10,
                   help="CT intervals; number of points = intervals+1 (default: 10)")
    p.add_argument("--discard", type=int, default=5)
    p.add_argument("--measure", type=int, default=3)
    p.add_argument("--warmup", type=int, default=10)
    p.add_argument("--reverse-second", action="store_true",
                   help="Measure MJPG CT points in reverse order to expose slow illumination drift")
    p.add_argument("--prefix", default="wb-format-compare")
    return p.parse_args()


def run_v4l2(device: str, extra: list[str]) -> str:
    cmd = ["v4l2-ctl", "-d", device] + extra
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if r.returncode != 0:
        msg = r.stderr.strip() or r.stdout.strip()
        raise RuntimeError(f"{' '.join(cmd)} failed: {msg}")
    return r.stdout.strip()


def set_control(device: str, name: str, value: int) -> float:
    t0 = time.perf_counter()
    run_v4l2(device, ["-c", f"{name}={value}"])
    return time.perf_counter() - t0


def get_control(device: str, name: str) -> int | None:
    try:
        text = run_v4l2(device, ["-C", name])
    except Exception:
        return None
    if ":" not in text:
        return None
    try:
        return int(text.rsplit(":", 1)[1].strip())
    except ValueError:
        return None


def generate_ct_points(start: int, end: int, intervals: int) -> list[int]:
    if intervals < 1:
        raise ValueError("--intervals must be >= 1")
    if end <= start:
        raise ValueError("--end must be greater than --start")
    pts = [int(round(v)) for v in np.linspace(start, end, intervals + 1)]
    out: list[int] = []
    for v in pts:
        if not out or v != out[-1]:
            out.append(v)
    return out


def fourcc_to_string(value: float) -> str:
    n = int(value)
    return "".join(chr((n >> (8 * i)) & 0xFF) for i in range(4))


def open_capture(device: str, fourcc: str, fps: float) -> tuple[cv2.VideoCapture, dict]:
    cap = cv2.VideoCapture(device, cv2.CAP_V4L2)
    if not cap.isOpened():
        raise RuntimeError(f"Cannot open {device}")

    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*fourcc))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, CAPTURE_WIDTH)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, CAPTURE_HEIGHT)
    cap.set(cv2.CAP_PROP_FPS, fps)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

    width = int(round(cap.get(cv2.CAP_PROP_FRAME_WIDTH)))
    height = int(round(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)))
    actual_fps = float(cap.get(cv2.CAP_PROP_FPS))
    actual_fourcc = fourcc_to_string(cap.get(cv2.CAP_PROP_FOURCC))

    if (width, height) != (CAPTURE_WIDTH, CAPTURE_HEIGHT):
        cap.release()
        raise RuntimeError(
            f"Requested {CAPTURE_WIDTH}x{CAPTURE_HEIGHT}, actual {width}x{height}"
        )
    if actual_fourcc.strip("\x00") != fourcc:
        cap.release()
        raise RuntimeError(f"Requested FOURCC {fourcc}, actual {actual_fourcc!r}")

    return cap, {
        "width": width,
        "height": height,
        "fps": actual_fps,
        "fourcc": actual_fourcc,
    }


def read_frame(cap: cv2.VideoCapture) -> np.ndarray:
    ok, frame = cap.read()
    if not ok or frame is None:
        raise RuntimeError("Camera frame read failed")
    return frame


def discard_frames(cap: cv2.VideoCapture, count: int) -> None:
    for _ in range(count):
        read_frame(cap)


def centered_roi(frame: np.ndarray, rw: int, rh: int) -> np.ndarray:
    h, w = frame.shape[:2]
    if rw > w or rh > h:
        raise RuntimeError(f"ROI {rw}x{rh} does not fit frame {w}x{h}")
    x0 = (w - rw) // 2
    y0 = (h - rh) // 2
    return frame[y0:y0 + rh, x0:x0 + rw]


def frame_metrics(frame: np.ndarray, rw: int, rh: int) -> tuple[float, float, float, float]:
    roi = centered_roi(frame, rw, rh)
    b, g, r = np.mean(roi, axis=(0, 1), dtype=np.float64)
    d = (abs(r - g) + abs(r - b) + abs(g - b)) / 3.0
    return float(r), float(g), float(b), float(d)


def measure_ct(cap: cv2.VideoCapture, device: str, ct: int,
               discard: int, measure: int, rw: int, rh: int) -> dict:
    control_time = set_control(device, "white_balance_temperature", ct)
    discard_frames(cap, discard)

    vals = []
    t0 = time.perf_counter()
    for _ in range(measure):
        vals.append(frame_metrics(read_frame(cap), rw, rh))
    measure_time = time.perf_counter() - t0

    a = np.asarray(vals, dtype=np.float64)
    r_mean = float(np.mean(a[:, 0]))
    g_mean = float(np.mean(a[:, 1]))
    b_mean = float(np.mean(a[:, 2]))
    d = (abs(r_mean - g_mean) + abs(r_mean - b_mean) + abs(g_mean - b_mean)) / 3.0

    return {
        "ct_K": ct,
        "R_mean": r_mean,
        "G_mean": g_mean,
        "B_mean": b_mean,
        "R_std": float(np.std(a[:, 0], ddof=1)) if measure > 1 else 0.0,
        "G_std": float(np.std(a[:, 1], ddof=1)) if measure > 1 else 0.0,
        "B_std": float(np.std(a[:, 2], ddof=1)) if measure > 1 else 0.0,
        "d": float(d),
        "d_frame_mean": float(np.mean(a[:, 3])),
        "d_frame_std": float(np.std(a[:, 3], ddof=1)) if measure > 1 else 0.0,
        "control_time_s": control_time,
        "measure_time_s": measure_time,
        "exposure_time_absolute": get_control(device, "exposure_time_absolute"),
        "gain": get_control(device, "gain"),
    }


def run_format(device: str, fourcc: str, fps: float, points: list[int],
               args: argparse.Namespace, rw: int, rh: int) -> tuple[list[dict], dict]:
    cap, info = open_capture(device, fourcc, fps)
    try:
        print()
        print(f"{fourcc}")
        print("-" * len(fourcc))
        print(f"Capture: {info['width']}x{info['height']} {info['fourcc']} @ {info['fps']:.3f} fps")
        print(f"ROI:     {rw}x{rh} centered ({rw*rh} pixels)")
        discard_frames(cap, args.warmup)

        rows = []
        for i, ct in enumerate(points, 1):
            row = measure_ct(cap, device, ct, args.discard, args.measure, rw, rh)
            row["format"] = fourcc
            row["actual_fps"] = info["fps"]
            rows.append(row)
            print(
                f"{i:2d}/{len(points):2d}  CT={ct:4d} K  "
                f"R={row['R_mean']:8.3f}  G={row['G_mean']:8.3f}  "
                f"B={row['B_mean']:8.3f}  d={row['d']:8.3f}"
            )
        return rows, info
    finally:
        cap.release()


def write_csv(path: Path, yrows: list[dict], mrows: list[dict]) -> None:
    y = {int(r["ct_K"]): r for r in yrows}
    m = {int(r["ct_K"]): r for r in mrows}
    fields = [
        "ct_K",
        "YUYV_R_mean", "YUYV_G_mean", "YUYV_B_mean", "YUYV_d", "YUYV_d_frame_std",
        "YUYV_exposure_time_absolute", "YUYV_gain",
        "MJPG_R_mean", "MJPG_G_mean", "MJPG_B_mean", "MJPG_d", "MJPG_d_frame_std",
        "MJPG_exposure_time_absolute", "MJPG_gain",
        "delta_R_MJPG_minus_YUYV", "delta_G_MJPG_minus_YUYV",
        "delta_B_MJPG_minus_YUYV", "delta_d_MJPG_minus_YUYV", "abs_delta_d",
    ]
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for ct in sorted(set(y) & set(m)):
            yr, mr = y[ct], m[ct]
            dr = float(mr["R_mean"]) - float(yr["R_mean"])
            dg = float(mr["G_mean"]) - float(yr["G_mean"])
            db = float(mr["B_mean"]) - float(yr["B_mean"])
            dd = float(mr["d"]) - float(yr["d"])
            w.writerow({
                "ct_K": ct,
                "YUYV_R_mean": yr["R_mean"], "YUYV_G_mean": yr["G_mean"],
                "YUYV_B_mean": yr["B_mean"], "YUYV_d": yr["d"],
                "YUYV_d_frame_std": yr["d_frame_std"],
                "YUYV_exposure_time_absolute": yr["exposure_time_absolute"],
                "YUYV_gain": yr["gain"],
                "MJPG_R_mean": mr["R_mean"], "MJPG_G_mean": mr["G_mean"],
                "MJPG_B_mean": mr["B_mean"], "MJPG_d": mr["d"],
                "MJPG_d_frame_std": mr["d_frame_std"],
                "MJPG_exposure_time_absolute": mr["exposure_time_absolute"],
                "MJPG_gain": mr["gain"],
                "delta_R_MJPG_minus_YUYV": dr,
                "delta_G_MJPG_minus_YUYV": dg,
                "delta_B_MJPG_minus_YUYV": db,
                "delta_d_MJPG_minus_YUYV": dd,
                "abs_delta_d": abs(dd),
            })


def summary_lines(yrows: list[dict], mrows: list[dict]) -> list[str]:
    ybest = min(yrows, key=lambda r: float(r["d"]))
    mbest = min(mrows, key=lambda r: float(r["d"]))
    y = {int(r["ct_K"]): r for r in yrows}
    m = {int(r["ct_K"]): r for r in mrows}
    common = sorted(set(y) & set(m))
    abs_dd = [abs(float(m[ct]["d"]) - float(y[ct]["d"])) for ct in common]
    return [
        "Comparison summary",
        "------------------",
        f"YUYV minimum: CT={int(ybest['ct_K'])} K, d={float(ybest['d']):.6f}",
        f"MJPG minimum: CT={int(mbest['ct_K'])} K, d={float(mbest['d']):.6f}",
        f"Minimum CT difference: {int(mbest['ct_K']) - int(ybest['ct_K'])} K",
        f"Mean |delta d|: {float(np.mean(abs_dd)):.6f}",
        f"Max  |delta d|: {float(np.max(abs_dd)):.6f}",
    ]


def main() -> int:
    args = parse_args()
    if not (0 <= args.mode < len(ROI_MODES)):
        print(f"ERROR: mode must be 0-{len(ROI_MODES)-1}", file=sys.stderr)
        return 2
    if args.discard < 0 or args.measure < 1 or args.warmup < 0:
        print("ERROR: invalid discard/measure/warmup value", file=sys.stderr)
        return 2

    rw, rh = ROI_MODES[args.mode]
    try:
        points = generate_ct_points(args.start, args.end, args.intervals)
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    csv_path = Path(f"{args.prefix}-{stamp}.csv")
    log_path = Path(f"{args.prefix}-{stamp}.log")

    print("WB format comparison")
    print("====================")
    print(f"Device:      {args.device}")
    print(f"Capture:     {CAPTURE_WIDTH}x{CAPTURE_HEIGHT}")
    print(f"ROI mode:    {args.mode} ({rw}x{rh}, {rw*rh} pixels)")
    print(f"CT points:   {', '.join(map(str, points))}")
    print(f"Discard:     {args.discard} frames/CT")
    print(f"Measure:     {args.measure} frames/CT")
    print("Metric:      d = (|R-G| + |R-B| + |G-B|) / 3")

    try:
        set_control(args.device, "white_balance_automatic", 0)

        yrows, yinfo = run_format(args.device, "YUYV", 5.0, points, args, rw, rh)

        mpoints = list(points)
        if args.reverse_second:
            mpoints.reverse()
        mrows, minfo = run_format(args.device, "MJPG", 30.0, mpoints, args, rw, rh)

        write_csv(csv_path, yrows, mrows)

        y = {int(r["ct_K"]): r for r in yrows}
        m = {int(r["ct_K"]): r for r in mrows}
        print()
        print("CT comparison")
        print("-------------")
        print(" CT(K)      d YUYV      d MJPG     MJPG-YUYV")
        for ct in sorted(set(y) & set(m)):
            dy = float(y[ct]["d"])
            dm = float(m[ct]["d"])
            print(f"{ct:6d}  {dy:11.6f}  {dm:11.6f}  {dm-dy:+12.6f}")

        lines = summary_lines(yrows, mrows)
        print()
        for line in lines:
            print(line)

        log = [
            "WB format comparison",
            "====================",
            f"Date/time: {datetime.now().isoformat(timespec='seconds')}",
            f"Device: {args.device}",
            f"Capture: {CAPTURE_WIDTH}x{CAPTURE_HEIGHT}",
            f"ROI mode: {args.mode}",
            f"ROI: {rw}x{rh}",
            f"ROI pixels: {rw*rh}",
            f"CT points: {points}",
            f"Discard frames: {args.discard}",
            f"Measure frames: {args.measure}",
            f"Warmup frames: {args.warmup}",
            f"YUYV actual: {yinfo['width']}x{yinfo['height']} {yinfo['fourcc']} @ {yinfo['fps']:.3f} fps",
            f"MJPG actual: {minfo['width']}x{minfo['height']} {minfo['fourcc']} @ {minfo['fps']:.3f} fps",
            "",
            "Metric:",
            "d = (|R-G| + |R-B| + |G-B|) / 3",
            "",
        ] + lines + ["", f"CSV: {csv_path}"]
        log_path.write_text("\n".join(log) + "\n", encoding="utf-8")

        print()
        print(f"CSV: {csv_path}")
        print(f"Log: {log_path}")
        return 0

    except KeyboardInterrupt:
        print("\nInterrupted.")
        return 130
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    finally:
        cv2.destroyAllWindows()


if __name__ == "__main__":
    raise SystemExit(main())
