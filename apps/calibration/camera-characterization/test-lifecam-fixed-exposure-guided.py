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

OUTPUT = Path("lifecam-fixed-exposure-guided.csv")


def center_roi(frame):
    h, w = frame.shape[:2]

    x1 = (w - ROI_WIDTH) // 2
    y1 = (h - ROI_HEIGHT) // 2

    return frame[
        y1:y1 + ROI_HEIGHT,
        x1:x1 + ROI_WIDTH,
    ]


def show_instruction(index, level):
    print()
    print("=" * 60)
    print(
        f"STEP {index + 1}/{len(LAMP_SEQUENCE)}"
    )
    print(f"SET LAMP TO: {level}")
    print("=" * 60)


def main():
    target = get_capture_target(CAMERA)
    if not target:
        raise RuntimeError("LifeCam not found.")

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

        result = set_exposure_ms(
            cap,
            EXPOSURE_MS,
            capabilities=caps,
        )

        native = get_native_exposure(caps)

        print("Microsoft LifeCam fixed-exposure test")
        print("=" * 60)
        print(
            f"Exposure locked: "
            f"requested={EXPOSURE_MS:g} ms, "
            f"actual={result['actual_ms']:.6f} ms, "
            f"raw={result['raw']}, "
            f"native={native['raw']}, "
            f"flags=0x{native['flags']:X}"
        )
        print()
        print(
            f"Lamp step duration: {STEP_SECONDS:g} s"
        )
        print(
            "Sequence: "
            + " -> ".join(LAMP_SEQUENCE)
        )
        print()
        print(
            "The script will tell you exactly when "
            "to change the lamp level."
        )
        print()

        input(
            "Set lamp to OFF, then press Enter to start..."
        )

        # Warmup / queue flush after setup.
        for _ in range(10):
            ok, _ = cap.read()
            if not ok:
                raise RuntimeError("Initial camera read failed.")

        test_start = time.perf_counter()

        previous_gray = None
        frame_number = 0

        for step_index, lamp_level in enumerate(LAMP_SEQUENCE):

            show_instruction(
                step_index,
                lamp_level,
            )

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
                        f"\r"
                        f"Lamp {lamp_level:>3} | "
                        f"next change in "
                        f"{countdown:2d} s",
                        end="",
                        flush=True,
                    )
                    last_countdown = countdown

                ok, frame = cap.read()

                if not ok:
                    continue

                elapsed = time.perf_counter() - test_start
                step_elapsed = time.perf_counter() - step_start

                frame_number += 1

                roi = center_roi(frame)

                gray = cv2.cvtColor(
                    roi,
                    cv2.COLOR_BGR2GRAY,
                ).astype(np.float32)

                mean = float(np.mean(gray))
                std = float(np.std(gray))

                b_mean = float(
                    np.mean(roi[..., 0])
                )
                g_mean = float(
                    np.mean(roi[..., 1])
                )
                r_mean = float(
                    np.mean(roi[..., 2])
                )

                temporal_noise = None

                if previous_gray is not None:
                    diff = (
                        gray - previous_gray
                    )
                    temporal_noise = float(
                        np.std(diff)
                        / np.sqrt(2.0)
                    )

                previous_gray = gray.copy()

                native_now = get_native_exposure(
                    caps
                )

                rows.append(
                    {
                        "time_s": elapsed,
                        "step": step_index + 1,
                        "step_time_s": step_elapsed,
                        "lamp_level": lamp_level,
                        "frame": frame_number,
                        "mean": mean,
                        "std": std,
                        "r_mean": r_mean,
                        "g_mean": g_mean,
                        "b_mean": b_mean,
                        "temporal_noise":
                            temporal_noise,
                        "exposure_raw":
                            native_now["raw"],
                        "exposure_flags":
                            native_now["flags"],
                    }
                )

            print()

        print()
        print("TEST COMPLETE")

    finally:
        cap.release()

    if not rows:
        raise RuntimeError("No frames captured.")

    with OUTPUT.open(
        "w",
        newline="",
        encoding="utf-8",
    ) as handle:

        writer = csv.DictWriter(
            handle,
            fieldnames=rows[0].keys(),
        )

        writer.writeheader()
        writer.writerows(rows)

    print(f"Saved: {OUTPUT}")


if __name__ == "__main__":
    main()