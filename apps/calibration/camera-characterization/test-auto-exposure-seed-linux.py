#!/usr/bin/env python3

from collections import deque
from pathlib import Path
import csv
import subprocess
import time

import cv2
import numpy as np


DEVICE = "/dev/video0"

'''
WIDTH = 1920
HEIGHT = 1200
FPS = 30.0
FOURCC = "YUYV"
'''

DEVICE = "/dev/video0"
DEVICE_INDEX = 0

WIDTH = 1280
HEIGHT = 1024
FPS = 15.0
FOURCC = "MJPG"

AUTO_EXPOSURE_CTRL = "auto_exposure"
EXPOSURE_CTRL = "exposure_time_absolute"

# V4L2 UVC exposure_time_absolute unit = 100 us = 0.1 ms
EXPOSURE_UNIT_MS = 0.1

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

TARGET_MGI = 127.0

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

OUTPUT_CSV = Path(
    "auto-exposure-seed-linux-results.csv"
)


# ============================================================
# v4l2 helpers
# ============================================================

def run_v4l2(*args):
    cmd = [
        "v4l2-ctl",
        "-d",
        DEVICE,
        *args,
    ]

    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        check=False,
    )

    if result.returncode != 0:
        raise RuntimeError(
            "Command failed:\n"
            + " ".join(cmd)
            + "\n\n"
            + result.stderr
        )

    return result.stdout.strip()


def list_ctrls():
    return run_v4l2(
        "--list-ctrls"
    )


def get_ctrl(name):
    output = run_v4l2(
        "-C",
        name,
    )

    if ":" not in output:
        raise RuntimeError(
            f"Unexpected v4l2-ctl output for {name}:\n"
            f"{output}"
        )

    value = output.split(
        ":",
        1,
    )[1].strip()

    # Some menu controls may append descriptive text.
    token = value.split()[0]

    return int(token)


def set_ctrl(name, value):
    run_v4l2(
        "-c",
        f"{name}={value}",
    )


def parse_control_capabilities(
    controls_text,
    control_name,
):
    lines = controls_text.splitlines()

    target_index = None

    for i, line in enumerate(lines):
        if control_name in line:
            target_index = i
            break

    if target_index is None:
        raise RuntimeError(
            f"{control_name} not found."
        )

    combined = lines[target_index].strip()

    # Usually all range information is on the same line,
    # but support continuation lines as well.
    if target_index + 1 < len(lines):
        next_line = lines[
            target_index + 1
        ].strip()

        if next_line.startswith(":"):
            combined += " " + next_line

    values = {}

    for key in (
        "min",
        "max",
        "step",
        "default",
        "value",
    ):
        marker = f"{key}="

        if marker not in combined:
            continue

        tail = combined.split(
            marker,
            1,
        )[1]

        token = tail.split()[0]

        try:
            values[key] = int(token)
        except ValueError:
            pass

    required = (
        "min",
        "max",
        "step",
    )

    if not all(
        key in values
        for key in required
    ):
        raise RuntimeError(
            f"Could not parse {control_name} "
            f"capabilities from:\n{combined}"
        )

    return values


# ============================================================
# Exposure helpers
# ============================================================

def set_manual_mode():
    set_ctrl(
        AUTO_EXPOSURE_CTRL,
        1,
    )

    value = get_ctrl(
        AUTO_EXPOSURE_CTRL
    )

    if value != 1:
        raise RuntimeError(
            "Failed to enter manual exposure mode; "
            f"readback={value}"
        )


def set_auto_mode():
    set_ctrl(
        AUTO_EXPOSURE_CTRL,
        3,
    )

    value = get_ctrl(
        AUTO_EXPOSURE_CTRL
    )

    if value != 3:
        raise RuntimeError(
            "Failed to enter auto exposure mode; "
            f"readback={value}"
        )


def set_manual_exposure_raw(raw):
    set_manual_mode()

    set_ctrl(
        EXPOSURE_CTRL,
        raw,
    )

    actual = get_ctrl(
        EXPOSURE_CTRL
    )

    return actual


def build_exposure_steps(caps):
    raw_min = caps["min"]
    raw_max = caps["max"]
    raw_step = caps["step"]

    if raw_step <= 0:
        raise RuntimeError(
            f"Invalid exposure step: {raw_step}"
        )

    steps = []
    seen = set()

    for requested_ms in SEEDS_MS:

        raw = round(
            requested_ms
            / EXPOSURE_UNIT_MS
        )

        raw = max(
            raw_min,
            min(
                raw,
                raw_max,
            ),
        )

        raw = (
            raw_min
            + round(
                (raw - raw_min)
                / raw_step
            )
            * raw_step
        )

        raw = max(
            raw_min,
            min(
                raw,
                raw_max,
            ),
        )

        if raw in seen:
            continue

        seen.add(raw)

        steps.append(
            {
                "requested_ms":
                    requested_ms,

                "raw":
                    raw,

                "ms":
                    raw
                    * EXPOSURE_UNIT_MS,
            }
        )

    steps.sort(
        key=lambda item:
            item["raw"]
    )

    return steps


# ============================================================
# Image helpers
# ============================================================

def crop_roi(frame):
    if not USE_ROI:
        return frame

    h, w = frame.shape[:2]

    x0 = max(
        0,
        (w - ROI_WIDTH) // 2,
    )

    y0 = max(
        0,
        (h - ROI_HEIGHT) // 2,
    )

    x1 = min(
        w,
        x0 + ROI_WIDTH,
    )

    y1 = min(
        h,
        y0 + ROI_HEIGHT,
    )

    return frame[
        y0:y1,
        x0:x1,
    ]


def read_frame(cap):
    ok, frame = cap.read()

    if not ok or frame is None:
        raise RuntimeError(
            "Camera frame read failed."
        )

    return frame


def frame_mgi(frame):
    roi = crop_roi(
        frame
    )

    gray = cv2.cvtColor(
        roi,
        cv2.COLOR_BGR2GRAY,
    )

    return float(
        np.mean(gray)
    )


def measure_mgi(
    cap,
    frames=MEASURE_FRAMES,
):
    values = []

    for _ in range(frames):
        frame = read_frame(
            cap
        )

        values.append(
            frame_mgi(frame)
        )

    return {
        "mgi":
            float(np.mean(values)),

        "sd":
            float(np.std(values)),

        "min":
            float(np.min(values)),

        "max":
            float(np.max(values)),
    }


# ============================================================
# Dynamic settle
# ============================================================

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
        frame = read_frame(
            cap
        )

        now = time.monotonic()
        elapsed = now - start

        mgi = frame_mgi(
            frame
        )

        last_mgi = mgi

        history.append(
            (
                now,
                mgi,
            )
        )

        cutoff = (
            now
            - stable_window_s
        )

        while (
            history
            and history[0][0]
            < cutoff
        ):
            history.popleft()

        if len(history) >= 2:
            window_duration = (
                history[-1][0]
                - history[0][0]
            )
        else:
            window_duration = 0.0

        values = [
            value
            for _, value
            in history
        ]

        if values:
            span = (
                max(values)
                - min(values)
            )
        else:
            span = float(
                "inf"
            )

        last_span = span

        bucket = int(
            elapsed * 2
        )

        if bucket != last_bucket:
            print(
                f"\r{label}: "
                f"{elapsed:5.1f} s  "
                f"MGI={mgi:7.2f}  "
                f"span={span:6.2f}",
                end="",
                flush=True,
            )

            last_bucket = bucket

        stable = (
            elapsed >= min_settle_s
            and window_duration
            >= stable_window_s * 0.90
            and span <= tolerance
        )

        if stable:
            print(
                "  -> stable"
            )

            return {
                "settled":
                    True,

                "settle_time_s":
                    elapsed,

                "last_mgi":
                    last_mgi,

                "window_span":
                    last_span,
            }

        if elapsed >= max_settle_s:
            print(
                "  -> timeout"
            )

            return {
                "settled":
                    False,

                "settle_time_s":
                    elapsed,

                "last_mgi":
                    last_mgi,

                "window_span":
                    last_span,
            }


# ============================================================
# One seed
# ============================================================

def run_seed(
    cap,
    step,
):
    print()
    print(
        "=" * 72
    )

    print(
        f"Seed: "
        f"{step['requested_ms']:g} ms "
        f"-> raw={step['raw']} "
        f"-> {step['ms']:.3f} ms"
    )

    print(
        "=" * 72
    )

    actual_raw = (
        set_manual_exposure_raw(
            step["raw"]
        )
    )

    actual_ms = (
        actual_raw
        * EXPOSURE_UNIT_MS
    )

    manual_settle = settle_mgi(
        cap,
        label="Manual settle",
        min_settle_s=
            MANUAL_MIN_SETTLE_S,
        stable_window_s=
            MANUAL_STABLE_WINDOW_S,
        max_settle_s=
            MANUAL_MAX_SETTLE_S,
        tolerance=
            MGI_STABLE_SPAN,
    )

    manual = measure_mgi(
        cap
    )

    print(
        "Manual:"
        f" requested={step['requested_ms']:g} ms,"
        f" raw={step['raw']},"
        f" actual={actual_raw}"
        f" ({actual_ms:.3f} ms),"
        f" MGI={manual['mgi']:.2f},"
        f" settled="
        f"{'yes' if manual_settle['settled'] else 'no'},"
        f" settle="
        f"{manual_settle['settle_time_s']:.2f} s"
    )

    set_auto_mode()

    auto_settle = settle_mgi(
        cap,
        label="Auto settle  ",
        min_settle_s=
            AUTO_MIN_SETTLE_S,
        stable_window_s=
            AUTO_STABLE_WINDOW_S,
        max_settle_s=
            AUTO_MAX_SETTLE_S,
        tolerance=
            MGI_STABLE_SPAN,
    )

    auto = measure_mgi(
        cap
    )

    auto_mode = get_ctrl(
        AUTO_EXPOSURE_CTRL
    )

    exposure_after_auto = (
        get_ctrl(
            EXPOSURE_CTRL
        )
    )

    exposure_after_auto_ms = (
        exposure_after_auto
        * EXPOSURE_UNIT_MS
    )

    print(
        "Auto:"
        f" MGI={auto['mgi']:.2f},"
        f" sd={auto['sd']:.2f},"
        f" range="
        f"{auto['min']:.2f}.."
        f"{auto['max']:.2f},"
        f" settled="
        f"{'yes' if auto_settle['settled'] else 'no'},"
        f" settle="
        f"{auto_settle['settle_time_s']:.2f} s"
    )

    print(
        "V4L2 after auto:"
        f" {AUTO_EXPOSURE_CTRL}="
        f"{auto_mode},"
        f" {EXPOSURE_CTRL}="
        f"{exposure_after_auto}"
        f" ({exposure_after_auto_ms:.3f} ms)"
    )

    return {
        "requested_seed_ms":
            step["requested_ms"],

        "seed_raw":
            step["raw"],

        "seed_ms":
            step["ms"],

        "actual_manual_raw":
            actual_raw,

        "actual_manual_ms":
            actual_ms,

        "manual_mgi":
            manual["mgi"],

        "manual_mgi_sd":
            manual["sd"],

        "manual_settled":
            manual_settle[
                "settled"
            ],

        "manual_settle_s":
            manual_settle[
                "settle_time_s"
            ],

        "manual_window_span":
            manual_settle[
                "window_span"
            ],

        "auto_mgi":
            auto["mgi"],

        "auto_mgi_sd":
            auto["sd"],

        "auto_mgi_min":
            auto["min"],

        "auto_mgi_max":
            auto["max"],

        "auto_settled":
            auto_settle[
                "settled"
            ],

        "auto_settle_s":
            auto_settle[
                "settle_time_s"
            ],

        "auto_window_span":
            auto_settle[
                "window_span"
            ],

        "auto_exposure_mode":
            auto_mode,

        "auto_exposure_raw":
            exposure_after_auto,

        "auto_exposure_ms":
            exposure_after_auto_ms,
    }


# ============================================================
# CSV
# ============================================================

def save_csv(results):
    if not results:
        return

    with OUTPUT_CSV.open(
        "w",
        newline="",
        encoding="utf-8",
    ) as handle:

        writer = csv.DictWriter(
            handle,
            fieldnames=list(
                results[0].keys()
            ),
        )

        writer.writeheader()

        writer.writerows(
            results
        )


# ============================================================
# Main
# ============================================================

def main():
    print(
        "Linux V4L2 auto-exposure seed test"
    )

    print(
        "=" * 72
    )

    controls = list_ctrls()

    print()
    print(
        "Exposure controls:"
    )

    for line in controls.splitlines():
        if "exposure" in line.lower():
            print(
                " ",
                line.strip(),
            )

    caps = (
        parse_control_capabilities(
            controls,
            EXPOSURE_CTRL,
        )
    )

    print()
    print(
        f"{EXPOSURE_CTRL}:"
        f" min={caps['min']},"
        f" max={caps['max']},"
        f" step={caps['step']},"
        f" default="
        f"{caps.get('default')}"
    )

    print(
        "Exposure range:"
        f" {caps['min'] * EXPOSURE_UNIT_MS:.1f}"
        " .. "
        f"{caps['max'] * EXPOSURE_UNIT_MS:.1f}"
        " ms"
    )

    steps = build_exposure_steps(
        caps
    )

    print()
    print(
        "Test exposure seeds:"
    )

    for index, step in enumerate(
        steps,
        start=1,
    ):
        print(
            f"  {index:2d}: "
            f"requested "
            f"{step['requested_ms']:7g} ms"
            f" -> raw "
            f"{step['raw']:5d}"
            f" -> "
            f"{step['ms']:8.3f} ms"
        )

    cap = cv2.VideoCapture(
        DEVICE_INDEX,
        cv2.CAP_V4L2,
    )

    if not cap.isOpened():
        raise RuntimeError(
            f"Unable to open {DEVICE}"
        )

    results = []

    try:
        cap.set(
            cv2.CAP_PROP_FOURCC,
            cv2.VideoWriter_fourcc(
                *FOURCC
            ),
        )

        cap.set(
            cv2.CAP_PROP_FRAME_WIDTH,
            WIDTH,
        )

        cap.set(
            cv2.CAP_PROP_FRAME_HEIGHT,
            HEIGHT,
        )

        cap.set(
            cv2.CAP_PROP_FPS,
            FPS,
        )

        actual_fourcc = int(
            cap.get(
                cv2.CAP_PROP_FOURCC
            )
        )

        fourcc_text = "".join(
            chr(
                (actual_fourcc >> (8 * i))
                & 0xFF
            )
            for i in range(4)
        )

        print()
        print(
            "Capture:"
            f" {cap.get(cv2.CAP_PROP_FRAME_WIDTH):g}"
            " x "
            f"{cap.get(cv2.CAP_PROP_FRAME_HEIGHT):g},"
            f" {cap.get(cv2.CAP_PROP_FPS):g} fps,"
            f" {fourcc_text}"
        )

        if USE_ROI:
            print(
                "MGI source:"
                f" center ROI "
                f"{ROI_WIDTH}x{ROI_HEIGHT}"
            )
        else:
            print(
                "MGI source: full frame"
            )

        print(
            f"Target MGI:"
            f" {TARGET_MGI:g}"
        )

        print(
            "Settle:"
            f" span <= "
            f"{MGI_STABLE_SPAN:g},"
            f" AUTO max "
            f"{AUTO_MAX_SETTLE_S:g} s"
        )

        print()
        print(
            "Camera warm-up..."
        )

        warmup_start = (
            time.monotonic()
        )

        while (
            time.monotonic()
            - warmup_start
            < 2.0
        ):
            read_frame(
                cap
            )

        for step in steps:
            result = run_seed(
                cap,
                step,
            )

            results.append(
                result
            )

        save_csv(
            results
        )

        print()
        print(
            "=" * 72
        )

        print(
            "FULL SEED CURVE"
        )

        print(
            "=" * 72
        )

        print(
            " seed ms | raw  | manual MGI |"
            " auto MGI | AE raw | AE ms"
        )

        print(
            "---------+------+------------+"
            "----------+--------+--------"
        )

        for result in results:
            print(
                f"{result['seed_ms']:8.1f} |"
                f" {result['seed_raw']:4d} |"
                f" {result['manual_mgi']:10.2f} |"
                f" {result['auto_mgi']:8.2f} |"
                f" {result['auto_exposure_raw']:6d} |"
                f" {result['auto_exposure_ms']:6.1f}"
            )

        print()
        print(
            "=" * 72
        )

        print(
            "AUTO-SEED DEPENDENCE"
        )

        print(
            "=" * 72
        )

        auto_values = [
            result["auto_mgi"]
            for result in results
        ]

        if auto_values:
            auto_span = (
                max(auto_values)
                - min(auto_values)
            )

            print(
                f"AUTO MGI span over all seeds:"
                f" {auto_span:.2f}"
            )

            print(
                f"AUTO MGI minimum:"
                f" {min(auto_values):.2f}"
            )

            print(
                f"AUTO MGI maximum:"
                f" {max(auto_values):.2f}"
            )

        print()
        print(
            "Interpretation:"
        )

        print(
            "- If AUTO MGI converges to approximately"
            " the same value for all seeds, Linux AE"
            " is largely seed-independent."
        )

        print(
            "- If AUTO MGI remains strongly dependent"
            " on the manual seed, the same stateful"
            " behavior exists on Linux too."
        )

        print(
            "- AE raw after AUTO shows whether"
            " exposure_time_absolute itself changes"
            " while the camera is in AUTO mode."
        )

        print()
        print(
            f"Results saved:"
            f" {OUTPUT_CSV}"
        )

        print()
        print(
            "Camera is intentionally left in the"
            " AUTO state produced by the final seed."
        )

    finally:
        cap.release()


if __name__ == "__main__":
    main()
