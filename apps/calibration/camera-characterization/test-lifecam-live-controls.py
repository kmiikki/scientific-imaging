#!/usr/bin/env python3

from pathlib import Path
import csv
import time

import cv2
import numpy as np

from camera_shared.backends.usb.camera_usb_windows import (
    get_capture_target,
    get_control_capabilities,
    get_native_exposure,
    set_exposure_ms,
)

CAMERA = {
    "key": "045e:0772",
    "name": "Microsoft LifeCam Studio",
    "usb_interface": "00",
}

WIDTH = 1920
HEIGHT = 1080
FPS = 7.5

EXPOSURE_MS = 8.0

ROI_WIDTH = 400
ROI_HEIGHT = 400

STEP_SECONDS = 15.0

LAMP_SEQUENCE = [
    "OFF",
    "1",
    "2",
    "3",
    "4",
    "OFF",
    "1",
    "2",
    "3",
    "4",
]

OUTPUT = Path("lifecam-live-controls.csv")


def center_roi(frame):
    h, w = frame.shape[:2]

    x1 = (w - ROI_WIDTH) // 2
    y1 = (h - ROI_HEIGHT) // 2

    return frame[
        y1:y1 + ROI_HEIGHT,
        x1:x1 + ROI_WIDTH,
    ]


def safe_get(cap, prop_name):
    prop = getattr(cv2, prop_name, None)

    if prop is None:
        return None

    try:
        value = float(cap.get(prop))
    except Exception:
        return None

    if not np.isfinite(value):
        return None

    return value


def read_controls(cap):
    names = {
        "brightness": "CAP_PROP_BRIGHTNESS",
        "contrast": "CAP_PROP_CONTRAST",
        "saturation": "CAP_PROP_SATURATION",
        "sharpness": "CAP_PROP_SHARPNESS",
        "gamma": "CAP_PROP_GAMMA",
        "gain": "CAP_PROP_GAIN",
        "exposure_raw": "CAP_PROP_EXPOSURE",
        "auto_exposure": "CAP_PROP_AUTO_EXPOSURE",
        "auto_wb": "CAP_PROP_AUTO_WB",
        "wb_temperature": "CAP_PROP_WB_TEMPERATURE",
        "backlight": "CAP_PROP_BACKLIGHT",
        "focus": "CAP_PROP_FOCUS",
        "autofocus": "CAP_PROP_AUTOFOCUS",
        "zoom": "CAP_PROP_ZOOM",
    }

    return {
        name: safe_get(cap, cv_name)
        for name, cv_name in names.items()
    }


def show_step(index, level):
    print()
    print("=" * 72)
    print(
        f"STEP {index + 1}/{len(LAMP_SEQUENCE)}"
        f"   SET LAMP TO: {level}"
    )
    print("=" * 72)


def main():
    target = get_capture_target(CAMERA)

    if not target:
        raise RuntimeError(
            "Microsoft LifeCam Studio DirectShow target not found."
        )

    caps = get_control_capabilities(CAMERA)

    cap = cv2.VideoCapture(
        int(target["index"]),
        cv2.CAP_DSHOW,
    )

    if not cap.isOpened():
        raise RuntimeError("Unable to open LifeCam.")

    rows = []

    try:
        cap.set(
            cv2.CAP_PROP_FOURCC,
            cv2.VideoWriter_fourcc(*"YUYV"),
        )
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, WIDTH)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, HEIGHT)
        cap.set(cv2.CAP_PROP_FPS, FPS)

        print("Microsoft LifeCam live-control test")
        print("=" * 72)

        print(
            "Capture: "
            f"{cap.get(cv2.CAP_PROP_FRAME_WIDTH):g} x "
            f"{cap.get(cv2.CAP_PROP_FRAME_HEIGHT):g}, "
            f"{cap.get(cv2.CAP_PROP_FPS):g} fps"
        )

        # Warmup.
        for _ in range(15):
            ok, _ = cap.read()
            if not ok:
                raise RuntimeError("Initial camera read failed.")

        result = set_exposure_ms(
            cap,
            EXPOSURE_MS,
            capabilities=caps,
        )

        native = get_native_exposure(caps)

        print(
            f"Exposure locked: "
            f"requested={EXPOSURE_MS:g} ms, "
            f"actual={result['actual_ms']:.6f} ms, "
            f"raw={result['raw']}, "
            f"native={native['raw']}, "
            f"flags=0x{native['flags']:X}"
        )

        initial_controls = read_controls(cap)

        print()
        print("Initial DirectShow/OpenCV controls:")

        for name, value in initial_controls.items():
            print(f"  {name:18s}: {value}")

        print()
        print(
            "Lamp sequence: "
            + " -> ".join(LAMP_SEQUENCE)
        )
        print(
            f"Each step lasts {STEP_SECONDS:g} seconds."
        )
        print()

        input(
            "Set the lamp to OFF and press Enter to start..."
        )

        # Flush after user setup.
        for _ in range(8):
            ok, _ = cap.read()
            if not ok:
                raise RuntimeError("Camera flush failed.")

        test_start = time.perf_counter()
        frame_number = 0
        previous_gray = None

        for step_index, lamp_level in enumerate(LAMP_SEQUENCE):

            show_step(step_index, lamp_level)

            step_start = time.perf_counter()
            step_end = step_start + STEP_SECONDS
            last_countdown = None

            while True:
                now = time.perf_counter()

                if now >= step_end:
                    break

                remaining = step_end - now
                countdown = int(np.ceil(remaining))

                if countdown != last_countdown:
                    print(
                        f"\rLamp {lamp_level:>3} | "
                        f"next change in {countdown:2d} s",
                        end="",
                        flush=True,
                    )
                    last_countdown = countdown

                ok, frame = cap.read()

                if not ok:
                    continue

                now = time.perf_counter()

                elapsed = now - test_start
                step_elapsed = now - step_start

                frame_number += 1

                roi = center_roi(frame)

                gray = cv2.cvtColor(
                    roi,
                    cv2.COLOR_BGR2GRAY,
                ).astype(np.float32)

                mean = float(np.mean(gray))
                median = float(np.median(gray))

                b_mean = float(np.mean(roi[..., 0]))
                g_mean = float(np.mean(roi[..., 1]))
                r_mean = float(np.mean(roi[..., 2]))

                temporal_noise = None

                if previous_gray is not None:
                    diff = gray - previous_gray
                    temporal_noise = float(
                        np.std(diff) / np.sqrt(2.0)
                    )

                previous_gray = gray.copy()

                controls = read_controls(cap)

                row = {
                    "time_s": elapsed,
                    "step": step_index + 1,
                    "step_time_s": step_elapsed,
                    "lamp_level": lamp_level,
                    "frame": frame_number,

                    "mean": mean,
                    "median": median,
                    "r_mean": r_mean,
                    "g_mean": g_mean,
                    "b_mean": b_mean,
                    "temporal_noise": temporal_noise,

                    **controls,
                }

                rows.append(row)

            print()

            # Native exposure check only once per step.
            # This avoids launching PowerShell on every frame.
            native_now = get_native_exposure(caps)

            print(
                f"Native exposure after step: "
                f"raw={native_now['raw']}, "
                f"flags=0x{native_now['flags']:X}"
            )

            current = read_controls(cap)

            print(
                "Controls: "
                f"brightness={current['brightness']}, "
                f"contrast={current['contrast']}, "
                f"gain={current['gain']}, "
                f"WB={current['wb_temperature']}, "
                f"backlight={current['backlight']}"
            )

        print()
        print("TEST COMPLETE")

    finally:
        cap.release()

    if not rows:
        raise RuntimeError("No frames captured.")

    fieldnames = list(rows[0].keys())

    with OUTPUT.open(
        "w",
        newline="",
        encoding="utf-8",
    ) as handle:

        writer = csv.DictWriter(
            handle,
            fieldnames=fieldnames,
        )

        writer.writeheader()
        writer.writerows(rows)

    print(f"Saved: {OUTPUT}")


if __name__ == "__main__":
    main()