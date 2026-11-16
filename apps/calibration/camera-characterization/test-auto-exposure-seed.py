#!/usr/bin/env python3

from collections import deque
from pathlib import Path
import csv
import time

import cv2
import numpy as np

from camera_shared.backends.usb.camera_usb_windows import (
    exposure_raw_to_ms,
    get_capture_target,
    get_control_capabilities,
    get_native_exposure,
    set_auto_exposure,
    set_exposure_ms,
)


CAMERA = {
    "key": "045e:0772",
    "name": "Microsoft LifeCam Studio",
    "usb_interface": "00",
}

WIDTH = 1920
HEIGHT = 1080
FPS = 30.0

TARGET_MGI = 127.0

USE_ROI = True
ROI_WIDTH = 400
ROI_HEIGHT = 400

# Dynamic settling.
MANUAL_MIN_SETTLE_S = 0.5
MANUAL_STABLE_WINDOW_S = 1.0
MANUAL_MAX_SETTLE_S = 5.0

AUTO_MIN_SETTLE_S = 2.0
AUTO_STABLE_WINDOW_S = 2.0
AUTO_MAX_SETTLE_S = 15.0

# Previous test showed 1.0 to be unnecessarily strict in dark states.
MGI_STABLE_SPAN = 2.0

MEASURE_FRAMES = 10

OUTPUT_CSV = Path("auto-exposure-native-seed-results.csv")


# ----------------------------------------------------------------------
# Image helpers
# ----------------------------------------------------------------------

def center_roi(frame):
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
        raise RuntimeError(
            "Camera frame read failed."
        )

    return frame


def frame_mgi(frame):
    roi = center_roi(frame)

    gray = cv2.cvtColor(
        roi,
        cv2.COLOR_BGR2GRAY,
    )

    return float(np.mean(gray))


def measure_mgi(cap, frames=MEASURE_FRAMES):
    values = []

    for _ in range(frames):
        values.append(
            frame_mgi(read_frame(cap))
        )

    return {
        "mgi": float(np.mean(values)),
        "sd": float(np.std(values)),
        "min": float(np.min(values)),
        "max": float(np.max(values)),
    }


# ----------------------------------------------------------------------
# Dynamic settle
# ----------------------------------------------------------------------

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
        frame = read_frame(cap)

        now = time.monotonic()
        elapsed = now - start

        mgi = frame_mgi(frame)
        last_mgi = mgi

        history.append(
            (now, mgi)
        )

        cutoff = now - stable_window_s

        while (
            history
            and history[0][0] < cutoff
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
            for _, value in history
        ]

        if values:
            span = max(values) - min(values)
        else:
            span = float("inf")

        last_span = span

        bucket = int(elapsed * 2)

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


# ----------------------------------------------------------------------
# Native exposure steps
# ----------------------------------------------------------------------

def get_native_exposure_steps(capabilities):
    exposure = capabilities.get("exposure")

    if not exposure:
        raise RuntimeError(
            "Camera exposes no native exposure capability."
        )

    raw_min = int(exposure["min"])
    raw_max = int(exposure["max"])
    raw_step = int(exposure["step"])

    if raw_step <= 0:
        raise RuntimeError(
            f"Invalid native exposure step: {raw_step}"
        )

    raw_values = list(
        range(
            raw_min,
            raw_max + 1,
            raw_step,
        )
    )

    steps = []

    for raw in raw_values:
        ms = float(
            exposure_raw_to_ms(raw)
        )

        steps.append(
            {
                "raw": raw,
                "ms": ms,
            }
        )

    # Search by real exposure time, not by assumptions
    # about raw-value direction.
    steps.sort(
        key=lambda item: item["ms"]
    )

    return steps


# ----------------------------------------------------------------------
# Camera operations
# ----------------------------------------------------------------------

def apply_manual(cap, caps, step):
    result = set_exposure_ms(
        cap,
        step["ms"],
        capabilities=caps,
    )

    settle = settle_mgi(
        cap,
        label="Manual settle",
        min_settle_s=MANUAL_MIN_SETTLE_S,
        stable_window_s=MANUAL_STABLE_WINDOW_S,
        max_settle_s=MANUAL_MAX_SETTLE_S,
        tolerance=MGI_STABLE_SPAN,
    )

    measurement = measure_mgi(cap)

    return result, settle, measurement


def apply_auto(camera, cap):
    result = set_auto_exposure(
        camera,
        True,
    )

    settle = settle_mgi(
        cap,
        label="Auto settle  ",
        min_settle_s=AUTO_MIN_SETTLE_S,
        stable_window_s=AUTO_STABLE_WINDOW_S,
        max_settle_s=AUTO_MAX_SETTLE_S,
        tolerance=MGI_STABLE_SPAN,
    )

    measurement = measure_mgi(cap)

    return result, settle, measurement


def run_seed(camera, cap, caps, step):
    print()
    print("=" * 72)

    print(
        f"Native seed: raw={step['raw']}, "
        f"{step['ms']:.6f} ms"
    )

    print("=" * 72)

    manual_result, manual_settle, manual_mgi = (
        apply_manual(
            cap,
            caps,
            step,
        )
    )

    print(
        "Manual:"
        f" requested={step['ms']:.6f} ms,"
        f" actual={manual_result.get('actual_ms')},"
        f" raw={manual_result.get('raw')},"
        f" MGI={manual_mgi['mgi']:.2f},"
        f" settled="
        f"{'yes' if manual_settle['settled'] else 'no'},"
        f" settle={manual_settle['settle_time_s']:.2f} s"
    )

    _, auto_settle, auto_mgi = (
        apply_auto(
            camera,
            cap,
        )
    )

    native = get_native_exposure(caps)

    print(
        "Auto:"
        f" MGI={auto_mgi['mgi']:.2f},"
        f" sd={auto_mgi['sd']:.2f},"
        f" range="
        f"{auto_mgi['min']:.2f}..{auto_mgi['max']:.2f},"
        f" settled="
        f"{'yes' if auto_settle['settled'] else 'no'},"
        f" settle={auto_settle['settle_time_s']:.2f} s"
    )

    print(
        "Native exposure after auto:"
        f" raw={native.get('raw')}"
        f" flags=0x{native.get('flags', 0):X}"
    )

    return {
        "seed_raw":
            step["raw"],

        "seed_ms":
            step["ms"],

        "actual_manual_ms":
            manual_result.get("actual_ms"),

        "actual_manual_raw":
            manual_result.get("raw"),

        "manual_mgi":
            manual_mgi["mgi"],

        "manual_mgi_sd":
            manual_mgi["sd"],

        "manual_settled":
            manual_settle["settled"],

        "manual_settle_s":
            manual_settle["settle_time_s"],

        "manual_window_span":
            manual_settle["window_span"],

        "auto_mgi":
            auto_mgi["mgi"],

        "auto_mgi_sd":
            auto_mgi["sd"],

        "auto_mgi_min":
            auto_mgi["min"],

        "auto_mgi_max":
            auto_mgi["max"],

        "auto_settled":
            auto_settle["settled"],

        "auto_settle_s":
            auto_settle["settle_time_s"],

        "auto_window_span":
            auto_settle["window_span"],

        "native_auto_raw":
            native.get("raw"),

        "native_auto_flags":
            native.get("flags"),
    }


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
        writer.writerows(results)


# ----------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------

def main():
    target = get_capture_target(CAMERA)

    if not target:
        raise RuntimeError(
            "Selected camera was not found."
        )

    caps = get_control_capabilities(
        CAMERA
    )

    steps = get_native_exposure_steps(
        caps
    )

    print(
        "Native exposure seed search"
    )

    print("=" * 72)

    print(
        "Native exposure steps:"
    )

    for index, step in enumerate(
        steps,
        start=1,
    ):
        print(
            f"  {index:2d}: "
            f"raw={step['raw']:4d}  "
            f"{step['ms']:10.6f} ms"
        )

    cap = cv2.VideoCapture(
        int(target["index"]),
        cv2.CAP_DSHOW,
    )

    if not cap.isOpened():
        raise RuntimeError(
            "Unable to open camera."
        )

    results = []

    try:
        cap.set(
            cv2.CAP_PROP_FOURCC,
            cv2.VideoWriter_fourcc(
                *"YUYV"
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

        print()
        print(
            "Capture:"
            f" {cap.get(cv2.CAP_PROP_FRAME_WIDTH):g}"
            " x"
            f" {cap.get(cv2.CAP_PROP_FRAME_HEIGHT):g},"
            f" {cap.get(cv2.CAP_PROP_FPS):g} fps"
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
            f"Target MGI: {TARGET_MGI:g}"
        )

        print(
            "Auto settle:"
            f" min={AUTO_MIN_SETTLE_S:g} s,"
            f" window={AUTO_STABLE_WINDOW_S:g} s,"
            f" tolerance={MGI_STABLE_SPAN:g},"
            f" max={AUTO_MAX_SETTLE_S:g} s"
        )

        print()
        print(
            "Search stops at the first settled "
            "AUTO MGI >= target."
        )

        # Initial warm-up.
        warmup_start = time.monotonic()

        while (
            time.monotonic()
            - warmup_start
            < 2.0
        ):
            read_frame(cap)

        previous = None
        crossing = None
        selected = None

        # ----------------------------------------------------------
        # Search native exposure ladder
        # ----------------------------------------------------------

        for step in steps:

            result = run_seed(
                CAMERA,
                cap,
                caps,
                step,
            )

            results.append(result)

            if (
                result["auto_settled"]
                and result["auto_mgi"]
                >= TARGET_MGI
            ):
                crossing = result

                if previous is not None:
                    selected = previous
                else:
                    selected = result

                break

            previous = result

        # Target was never crossed.
        if selected is None:

            if not results:
                raise RuntimeError(
                    "No exposure steps tested."
                )

            selected = results[-1]

        save_csv(results)

        # ----------------------------------------------------------
        # Search summary
        # ----------------------------------------------------------

        print()
        print("=" * 72)
        print("SEARCH CURVE")
        print("=" * 72)

        print(
            " raw | seed ms    | manual MGI |"
            " auto MGI | settle | status"
        )

        print(
            "-----+------------+------------+"
            "----------+--------+--------"
        )

        for result in results:

            status = (
                "stable"
                if result["auto_settled"]
                else "TIMEOUT"
            )

            print(
                f"{result['seed_raw']:4d} |"
                f" {result['seed_ms']:10.6f} |"
                f" {result['manual_mgi']:10.2f} |"
                f" {result['auto_mgi']:8.2f} |"
                f" {result['auto_settle_s']:5.1f}s |"
                f" {status}"
            )

        print()
        print("=" * 72)
        print("SELECTION")
        print("=" * 72)

        if crossing is not None:

            print(
                "First settled crossing:"
            )

            print(
                f"  raw={crossing['seed_raw']}"
                f"  seed={crossing['seed_ms']:.6f} ms"
                f"  auto MGI={crossing['auto_mgi']:.2f}"
            )

            if (
                selected["seed_raw"]
                != crossing["seed_raw"]
            ):
                print(
                    "Selecting previous native step:"
                )

                print(
                    f"  raw={selected['seed_raw']}"
                    f"  seed={selected['seed_ms']:.6f} ms"
                    f"  auto MGI={selected['auto_mgi']:.2f}"
                )
            else:
                print(
                    "No lower tested native step exists;"
                    " selecting crossing step."
                )

        else:
            print(
                f"Target MGI {TARGET_MGI:g}"
                " was not reached by a settled state."
            )

            print(
                "Selecting highest tested native step:"
            )

            print(
                f"  raw={selected['seed_raw']}"
                f"  seed={selected['seed_ms']:.6f} ms"
            )

        # ----------------------------------------------------------
        # Final reapply
        # ----------------------------------------------------------

        print()
        print("=" * 72)
        print("FINAL REAPPLY")
        print("=" * 72)

        final_step = {
            "raw":
                selected["seed_raw"],

            "ms":
                selected["seed_ms"],
        }

        final = run_seed(
            CAMERA,
            cap,
            caps,
            final_step,
        )

        difference = (
            final["auto_mgi"]
            - selected["auto_mgi"]
        )

        print()
        print("=" * 72)
        print("FINAL RESULT")
        print("=" * 72)

        print(
            f"Native seed raw:"
            f" {final['seed_raw']}"
        )

        print(
            f"Native seed:"
            f" {final['seed_ms']:.6f} ms"
        )

        print(
            f"Final AUTO MGI:"
            f" {final['auto_mgi']:.2f}"
        )

        print(
            f"Settled:"
            f" {'yes' if final['auto_settled'] else 'no'}"
        )

        print(
            f"Settle time:"
            f" {final['auto_settle_s']:.2f} s"
        )

        print(
            f"Repeatability difference:"
            f" {difference:+.2f} MGI"
        )

        print()
        print(
            "Camera is intentionally left"
            " in the selected AUTO state."
        )

        print(
            f"Search results saved:"
            f" {OUTPUT_CSV}"
        )

    finally:
        cap.release()


if __name__ == "__main__":
    main()