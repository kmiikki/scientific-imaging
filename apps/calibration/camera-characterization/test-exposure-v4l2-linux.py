#!/usr/bin/env python3
"""
Linux V4L2 exposure diagnostic for direct Windows/Linux comparison.

Purpose:
- Test the same LifeCam, same seed list, same ROI/MGI measurement and same
  ascending/descending order strategy as the Windows diagnostic.
- V4L2 controls:
    auto_exposure=1 -> Manual Mode
    auto_exposure=3 -> Aperture Priority / automatic exposure
    exposure_time_absolute unit = 100 us = 0.1 ms
- Log readback, ROI MGI, saturated pixel percentage and settle diagnostics.

This script DOES NOT modify tlcam production source code.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime
from pathlib import Path
import csv
import subprocess
import time

import cv2
import numpy as np


PLATFORM = "linux"
OUTPUT_STEM = "exposure-diagnostic-linux"
OUTPUT_CSV = Path(
    f"{OUTPUT_STEM}-{datetime.now().strftime('%Y%m%d-%H%M%S')}.csv"
)

DEVICE = "/dev/video0"
DEVICE_INDEX = 0

'''
WIDTH = 1920
HEIGHT = 1080
FPS = 30.0
FOURCC = "MJPG"
'''

WIDTH = 1920
HEIGHT = 1200
FPS = 30.0
FOURCC = "YUYV"

AUTO_EXPOSURE_CTRL = "auto_exposure"
EXPOSURE_CTRL = "exposure_time_absolute"

V4L2_MANUAL = 1
V4L2_AUTO = 3

EXPOSURE_UNIT_MS = 0.1

'''
SEEDS_MS = [
    0.5,
    1,
    2,
    3,
    4,
    5,
    10,
    20,
    50,
    100,
    200,
]
'''


SEEDS_MS = [
    0.1,
    0.2,
    0.3,
    0.4,
    0.5,
    0.6,
    0.8,
    1.0,
    1.2,
    1.5,
    1.8,
    2.0,
    2.2,
    2.4,
    2.6,
    2.8,
    3.0,
]


'''
SEEDS_MS = [
    0.1,
    0.2,
    0.5,
    1,
    2,
    3,
    5,
    10,
    20,
    30,
    50,
    75,
    100,
    150,
    200,
    300,
    500,
    750,
    1000,
]
'''

RUN_DESCENDING_PASS = True

USE_ROI = True
ROI_WIDTH = 400
ROI_HEIGHT = 400

MANUAL_MIN_SETTLE_S = 0.5
MANUAL_STABLE_WINDOW_S = 1.0
MANUAL_MAX_SETTLE_S = 5.0

AUTO_MIN_SETTLE_S = 2.0
AUTO_STABLE_WINDOW_S = 2.0
AUTO_MAX_SETTLE_S = 15.0

MGI_STABLE_SPAN = 2.0
MEASURE_FRAMES = 10
SATURATION_THRESHOLD = 250


def run_v4l2(*args):
    cmd = ["v4l2-ctl", "-d", DEVICE, *args]

    started = time.monotonic()

    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        check=False,
    )

    elapsed = time.monotonic() - started

    if result.returncode != 0:
        raise RuntimeError(
            "Command failed:\n"
            + " ".join(cmd)
            + "\n\n"
            + (result.stderr or result.stdout)
        )

    return result.stdout.strip(), elapsed


def list_ctrls():
    output, _ = run_v4l2("--list-ctrls")
    return output


def get_ctrl(name):
    output, elapsed = run_v4l2("-C", name)

    if ":" not in output:
        raise RuntimeError(
            f"Unexpected v4l2-ctl output for {name}:\n{output}"
        )

    token = output.split(":", 1)[1].strip().split()[0]

    return int(token), elapsed


def set_ctrl(name, value):
    _, elapsed = run_v4l2("-c", f"{name}={value}")
    return elapsed


def parse_control_capabilities(controls_text, control_name):
    lines = controls_text.splitlines()

    target_index = None
    for i, line in enumerate(lines):
        if control_name in line:
            target_index = i
            break

    if target_index is None:
        raise RuntimeError(f"{control_name} not found.")

    combined = lines[target_index].strip()

    if target_index + 1 < len(lines):
        next_line = lines[target_index + 1].strip()
        if next_line.startswith(":"):
            combined += " " + next_line

    values = {}

    for key in ("min", "max", "step", "default", "value"):
        marker = f"{key}="
        if marker not in combined:
            continue

        tail = combined.split(marker, 1)[1]
        token = tail.split()[0]

        try:
            values[key] = int(token)
        except ValueError:
            pass

    for key in ("min", "max", "step"):
        if key not in values:
            raise RuntimeError(
                f"Could not parse {control_name} capabilities from:\n{combined}"
            )

    return values


def quantize_exposure(seed_ms, caps):
    raw_min = int(caps["min"])
    raw_max = int(caps["max"])
    raw_step = int(caps["step"])

    requested_raw = round(seed_ms / EXPOSURE_UNIT_MS)
    raw = max(raw_min, min(requested_raw, raw_max))

    raw = (
        raw_min
        + round((raw - raw_min) / raw_step) * raw_step
    )

    raw = max(raw_min, min(raw, raw_max))
    return int(raw)


def crop_roi(frame):
    if not USE_ROI:
        return frame

    h, w = frame.shape[:2]
    x0 = max(0, (w - ROI_WIDTH) // 2)
    y0 = max(0, (h - ROI_HEIGHT) // 2)
    x1 = min(w, x0 + ROI_WIDTH)
    y1 = min(h, y0 + ROI_HEIGHT)
    return frame[y0:y1, x0:x1]


def read_frame(cap):
    ok, frame = cap.read()
    if not ok or frame is None:
        raise RuntimeError("Camera frame read failed.")
    return frame


def frame_stats(frame):
    roi = crop_roi(frame)
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)

    return {
        "mgi": float(np.mean(gray)),
        "sat_pct": float(
            np.count_nonzero(gray >= SATURATION_THRESHOLD)
            / gray.size
            * 100.0
        ),
    }


def measure_stats(cap, frames=MEASURE_FRAMES):
    mgis = []
    sats = []

    for _ in range(frames):
        stats = frame_stats(read_frame(cap))
        mgis.append(stats["mgi"])
        sats.append(stats["sat_pct"])

    return {
        "mgi": float(np.mean(mgis)),
        "mgi_sd": float(np.std(mgis)),
        "mgi_min": float(np.min(mgis)),
        "mgi_max": float(np.max(mgis)),
        "sat_pct": float(np.mean(sats)),
    }


def settle_mgi(
    cap,
    *,
    label,
    min_settle_s,
    stable_window_s,
    max_settle_s,
    tolerance,
):
    start = time.monotonic()
    history = deque()
    last_bucket = None
    last_mgi = None
    last_span = None

    while True:
        stats = frame_stats(read_frame(cap))
        mgi = stats["mgi"]

        now = time.monotonic()
        elapsed = now - start
        last_mgi = mgi

        history.append((now, mgi))
        cutoff = now - stable_window_s

        while history and history[0][0] < cutoff:
            history.popleft()

        if len(history) >= 2:
            window_duration = history[-1][0] - history[0][0]
        else:
            window_duration = 0.0

        values = [value for _, value in history]
        span = max(values) - min(values) if values else float("inf")
        last_span = span

        bucket = int(elapsed * 2)
        if bucket != last_bucket:
            print(
                f"\r{label}: {elapsed:5.1f} s  "
                f"MGI={mgi:7.2f}  span={span:6.2f}",
                end="",
                flush=True,
            )
            last_bucket = bucket

        stable = (
            elapsed >= min_settle_s
            and window_duration >= stable_window_s * 0.90
            and span <= tolerance
        )

        if stable:
            print("  -> stable")
            return {
                "settled": True,
                "settle_time_s": elapsed,
                "last_mgi": last_mgi,
                "window_span": last_span,
            }

        if elapsed >= max_settle_s:
            print("  -> timeout")
            return {
                "settled": False,
                "settle_time_s": elapsed,
                "last_mgi": last_mgi,
                "window_span": last_span,
            }


def run_seed(cap, exposure_caps, seed_ms, pass_name, order_index):
    raw = quantize_exposure(seed_ms, exposure_caps)
    quantized_ms = raw * EXPOSURE_UNIT_MS

    print()
    print("=" * 78)
    print(
        f"{pass_name} #{order_index}: requested {seed_ms:g} ms "
        f"-> raw {raw} -> {quantized_ms:.3f} ms"
    )
    print("=" * 78)

    before_mode, _ = get_ctrl(AUTO_EXPOSURE_CTRL)
    before_raw, _ = get_ctrl(EXPOSURE_CTRL)

    manual_set_call_s = set_ctrl(AUTO_EXPOSURE_CTRL, V4L2_MANUAL)
    manual_mode, manual_mode_read_s = get_ctrl(AUTO_EXPOSURE_CTRL)

    if manual_mode != V4L2_MANUAL:
        raise RuntimeError(
            f"Manual mode did not stick: readback={manual_mode}"
        )

    exposure_set_call_s = set_ctrl(EXPOSURE_CTRL, raw)
    manual_raw, manual_raw_read_s = get_ctrl(EXPOSURE_CTRL)

    if manual_raw != raw:
        raise RuntimeError(
            f"Manual exposure did not stick: requested {raw}, readback {manual_raw}"
        )

    manual_settle = settle_mgi(
        cap,
        label="Manual settle",
        min_settle_s=MANUAL_MIN_SETTLE_S,
        stable_window_s=MANUAL_STABLE_WINDOW_S,
        max_settle_s=MANUAL_MAX_SETTLE_S,
        tolerance=MGI_STABLE_SPAN,
    )

    manual_stats = measure_stats(cap)

    auto_pre_mode, _ = get_ctrl(AUTO_EXPOSURE_CTRL)
    auto_pre_raw, _ = get_ctrl(EXPOSURE_CTRL)

    auto_set_call_s = set_ctrl(AUTO_EXPOSURE_CTRL, V4L2_AUTO)
    auto_mode_immediate, auto_mode_read_s = get_ctrl(AUTO_EXPOSURE_CTRL)
    auto_raw_immediate, auto_raw_read_s = get_ctrl(EXPOSURE_CTRL)

    if auto_mode_immediate != V4L2_AUTO:
        raise RuntimeError(
            f"AUTO mode did not stick: readback={auto_mode_immediate}"
        )

    auto_settle = settle_mgi(
        cap,
        label="Auto settle  ",
        min_settle_s=AUTO_MIN_SETTLE_S,
        stable_window_s=AUTO_STABLE_WINDOW_S,
        max_settle_s=AUTO_MAX_SETTLE_S,
        tolerance=MGI_STABLE_SPAN,
    )

    auto_stats = measure_stats(cap)

    auto_mode_final, _ = get_ctrl(AUTO_EXPOSURE_CTRL)
    auto_raw_final, _ = get_ctrl(EXPOSURE_CTRL)

    print(
        f"Manual: raw={manual_raw} ({manual_raw * EXPOSURE_UNIT_MS:.3f} ms), "
        f"mode={manual_mode}, "
        f"MGI={manual_stats['mgi']:.2f}, "
        f"sat={manual_stats['sat_pct']:.2f} %, "
        f"settled={'yes' if manual_settle['settled'] else 'no'}"
    )

    print(
        f"Auto:   raw={auto_raw_final} "
        f"({auto_raw_final * EXPOSURE_UNIT_MS:.3f} ms), "
        f"mode={auto_mode_final}, "
        f"MGI={auto_stats['mgi']:.2f}, "
        f"sat={auto_stats['sat_pct']:.2f} %, "
        f"settled={'yes' if auto_settle['settled'] else 'no'}"
    )

    return {
        "platform": PLATFORM,
        "pass": pass_name,
        "order_index": order_index,
        "timestamp": datetime.now().isoformat(timespec="milliseconds"),
        "requested_seed_ms": seed_ms,
        "requested_raw": raw,
        "quantized_seed_ms": quantized_ms,

        "before_raw": before_raw,
        "before_mode": before_mode,

        "manual_requested_mode": V4L2_MANUAL,
        "manual_mode_readback": manual_mode,
        "manual_raw_readback": manual_raw,
        "manual_mode_set_call_s": manual_set_call_s,
        "manual_exposure_set_call_s": exposure_set_call_s,
        "manual_mode_read_s": manual_mode_read_s,
        "manual_raw_read_s": manual_raw_read_s,
        "manual_mgi": manual_stats["mgi"],
        "manual_mgi_sd": manual_stats["mgi_sd"],
        "manual_mgi_min": manual_stats["mgi_min"],
        "manual_mgi_max": manual_stats["mgi_max"],
        "manual_sat_pct": manual_stats["sat_pct"],
        "manual_settled": manual_settle["settled"],
        "manual_settle_s": manual_settle["settle_time_s"],
        "manual_window_span": manual_settle["window_span"],

        "auto_pre_mode": auto_pre_mode,
        "auto_pre_raw": auto_pre_raw,
        "auto_requested_mode": V4L2_AUTO,
        "auto_immediate_mode_readback": auto_mode_immediate,
        "auto_immediate_raw_readback": auto_raw_immediate,
        "auto_mode_set_call_s": auto_set_call_s,
        "auto_mode_read_s": auto_mode_read_s,
        "auto_raw_read_s": auto_raw_read_s,
        "auto_final_mode_readback": auto_mode_final,
        "auto_final_raw_readback": auto_raw_final,
        "auto_final_ms_readback": auto_raw_final * EXPOSURE_UNIT_MS,
        "auto_mgi": auto_stats["mgi"],
        "auto_mgi_sd": auto_stats["mgi_sd"],
        "auto_mgi_min": auto_stats["mgi_min"],
        "auto_mgi_max": auto_stats["mgi_max"],
        "auto_sat_pct": auto_stats["sat_pct"],
        "auto_settled": auto_settle["settled"],
        "auto_settle_s": auto_settle["settle_time_s"],
        "auto_window_span": auto_settle["window_span"],
    }


def save_csv(results):
    if not results:
        return

    with OUTPUT_CSV.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(results[0].keys()))
        writer.writeheader()
        writer.writerows(results)


def main():
    print("Linux V4L2 exposure diagnostic")
    print("=" * 78)
    print(f"DEVICE: {DEVICE}")
    print(f"OpenCV index: {DEVICE_INDEX}")
    print(f"Manual mode: {V4L2_MANUAL}")
    print(f"AUTO mode:   {V4L2_AUTO}")

    controls = list_ctrls()

    print()
    print("Exposure controls:")
    for line in controls.splitlines():
        if "exposure" in line.lower():
            print(" ", line.strip())

    exposure_caps = parse_control_capabilities(
        controls,
        EXPOSURE_CTRL,
    )

    print()
    print(
        f"{EXPOSURE_CTRL}:"
        f" min={exposure_caps['min']},"
        f" max={exposure_caps['max']},"
        f" step={exposure_caps['step']},"
        f" default={exposure_caps.get('default')}"
    )

    cap = cv2.VideoCapture(
        DEVICE_INDEX,
        cv2.CAP_V4L2,
    )

    if not cap.isOpened():
        raise RuntimeError(
            f"Unable to open {DEVICE}. "
            "Check that Cheese or another camera application is not using it."
        )

    results = []

    try:
        cap.set(
            cv2.CAP_PROP_FOURCC,
            cv2.VideoWriter_fourcc(*FOURCC),
        )
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, WIDTH)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, HEIGHT)
        cap.set(cv2.CAP_PROP_FPS, FPS)

        actual_fourcc = int(cap.get(cv2.CAP_PROP_FOURCC))
        fourcc_text = "".join(
            chr((actual_fourcc >> (8 * i)) & 0xFF)
            for i in range(4)
        )

        print()
        print(
            "Capture:"
            f" {cap.get(cv2.CAP_PROP_FRAME_WIDTH):g}"
            f" x {cap.get(cv2.CAP_PROP_FRAME_HEIGHT):g},"
            f" {cap.get(cv2.CAP_PROP_FPS):g} fps,"
            f" {fourcc_text}"
        )
        print(
            "MGI source:",
            f"center ROI {ROI_WIDTH}x{ROI_HEIGHT}" if USE_ROI else "full frame",
        )
        print(f"Output: {OUTPUT_CSV}")

        print()
        print("Camera warm-up...")
        warmup_start = time.monotonic()
        while time.monotonic() - warmup_start < 2.0:
            read_frame(cap)

        passes = [("ascending", SEEDS_MS)]
        if RUN_DESCENDING_PASS:
            passes.append(("descending", list(reversed(SEEDS_MS))))

        for pass_name, seeds in passes:
            print()
            print("#" * 78)
            print(f"PASS: {pass_name}")
            print("#" * 78)

            for index, seed_ms in enumerate(seeds, start=1):
                row = run_seed(
                    cap,
                    exposure_caps,
                    seed_ms,
                    pass_name,
                    index,
                )
                results.append(row)

                # Persist after every seed.
                save_csv(results)

        print()
        print("=" * 78)
        print("SUMMARY")
        print("=" * 78)

        for row in results:
            print(
                f"{row['pass']:10s} "
                f"{row['requested_seed_ms']:7g} ms -> "
                f"manual MGI {row['manual_mgi']:7.2f}, "
                f"AUTO MGI {row['auto_mgi']:7.2f}, "
                f"manual mode {row['manual_mode_readback']}, "
                f"AUTO mode {row['auto_final_mode_readback']}, "
                f"AUTO raw {row['auto_final_raw_readback']}"
            )

        print()
        print(f"Results saved: {OUTPUT_CSV}")

    finally:
        cap.release()


if __name__ == "__main__":
    main()
