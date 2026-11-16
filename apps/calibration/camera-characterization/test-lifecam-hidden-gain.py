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

EXPOSURES_MS = [
    1.0,
    2.0,
    4.0,
    8.0,
    16.0,
    32.0,
    64.0,
    100.0,
]

ROI_WIDTH = 400
ROI_HEIGHT = 400

SETTLE_SECONDS = 2.0
FLUSH_FRAMES = 5
MEASURE_FRAMES = 30

OUTPUT_DIR = Path("lifecam-hidden-gain-test")


def center_roi(frame):
    h, w = frame.shape[:2]

    x1 = (w - ROI_WIDTH) // 2
    y1 = (h - ROI_HEIGHT) // 2
    x2 = x1 + ROI_WIDTH
    y2 = y1 + ROI_HEIGHT

    return frame[y1:y2, x1:x2]


def channel_means(stack):
    # stack: N x H x W x BGR
    mean_b = float(np.mean(stack[..., 0]))
    mean_g = float(np.mean(stack[..., 1]))
    mean_r = float(np.mean(stack[..., 2]))

    return mean_r, mean_g, mean_b


def temporal_noise(stack):
    """
    Estimate per-frame temporal noise from adjacent-frame differences.

    If two independent frames each have noise sigma,
    std(frame[n+1] - frame[n]) = sqrt(2) * sigma.
    """
    data = stack.astype(np.float32)

    diffs = np.diff(data, axis=0)

    noise_b = float(np.std(diffs[..., 0]) / np.sqrt(2.0))
    noise_g = float(np.std(diffs[..., 1]) / np.sqrt(2.0))
    noise_r = float(np.std(diffs[..., 2]) / np.sqrt(2.0))

    gray = np.mean(data, axis=3)
    gray_diffs = np.diff(gray, axis=0)
    noise_gray = float(np.std(gray_diffs) / np.sqrt(2.0))

    return noise_r, noise_g, noise_b, noise_gray


def mean_frame_variation(stack):
    """
    Variation of whole-ROI mean from frame to frame.
    Useful for detecting slow AGC or LED flicker.
    """
    gray = np.mean(stack.astype(np.float32), axis=3)

    frame_means = np.mean(gray, axis=(1, 2))

    return (
        float(np.mean(frame_means)),
        float(np.std(frame_means)),
        float(np.min(frame_means)),
        float(np.max(frame_means)),
    )


def main():
    OUTPUT_DIR.mkdir(exist_ok=True)

    target = get_capture_target(CAMERA)
    if not target:
        raise RuntimeError("LifeCam DirectShow target not found.")

    capabilities = get_control_capabilities(CAMERA)

    print("Exposure capability:")
    print(capabilities.get("exposure"))
    print()

    cap = cv2.VideoCapture(
        int(target["index"]),
        cv2.CAP_DSHOW,
    )

    if not cap.isOpened():
        raise RuntimeError("Unable to open LifeCam.")

    results = []

    try:
        cap.set(
            cv2.CAP_PROP_FOURCC,
            cv2.VideoWriter_fourcc(*"YUYV"),
        )
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, WIDTH)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, HEIGHT)
        cap.set(cv2.CAP_PROP_FPS, FPS)

        print(
            f"Capture: "
            f"{cap.get(cv2.CAP_PROP_FRAME_WIDTH):g} x "
            f"{cap.get(cv2.CAP_PROP_FRAME_HEIGHT):g}, "
            f"{cap.get(cv2.CAP_PROP_FPS):g} fps"
        )

        print(
            f"ROI: {ROI_WIDTH} x {ROI_HEIGHT}; "
            f"{MEASURE_FRAMES} frames/exposure"
        )
        print()

        # Initial warm-up
        for _ in range(15):
            ok, _ = cap.read()
            if not ok:
                raise RuntimeError("Initial camera read failed.")

        header = (
            f"{'req':>7} "
            f"{'actual':>9} "
            f"{'raw':>5} "
            f"{'mean':>9} "
            f"{'noise':>9} "
            f"{'Rnoise':>9} "
            f"{'Gnoise':>9} "
            f"{'Bnoise':>9} "
            f"{'meanSD':>9} "
            f"{'SNR':>9}"
        )

        print(header)
        print("-" * len(header))

        for requested_ms in EXPOSURES_MS:

            result = set_exposure_ms(
                cap,
                requested_ms,
                capabilities=capabilities,
            )

            native = get_native_exposure(capabilities)

            time.sleep(SETTLE_SECONDS)

            for _ in range(FLUSH_FRAMES):
                ok, _ = cap.read()
                if not ok:
                    raise RuntimeError("Flush frame failed.")

            frames = []

            for _ in range(MEASURE_FRAMES):
                ok, frame = cap.read()

                if not ok:
                    raise RuntimeError(
                        f"Frame read failed at "
                        f"{requested_ms:g} ms"
                    )

                frames.append(center_roi(frame).copy())

            stack = np.stack(frames, axis=0)

            r_mean, g_mean, b_mean = channel_means(stack)

            r_noise, g_noise, b_noise, gray_noise = (
                temporal_noise(stack)
            )

            (
                gray_mean,
                frame_mean_sd,
                frame_mean_min,
                frame_mean_max,
            ) = mean_frame_variation(stack)

            snr = (
                gray_mean / gray_noise
                if gray_noise > 0
                else float("inf")
            )

            row = {
                "requested_ms": requested_ms,
                "actual_ms": result["actual_ms"],
                "raw": result["raw"],
                "native_raw": native["raw"],
                "native_flags": native["flags"],
                "gray_mean": gray_mean,
                "r_mean": r_mean,
                "g_mean": g_mean,
                "b_mean": b_mean,
                "gray_noise": gray_noise,
                "r_noise": r_noise,
                "g_noise": g_noise,
                "b_noise": b_noise,
                "frame_mean_sd": frame_mean_sd,
                "frame_mean_min": frame_mean_min,
                "frame_mean_max": frame_mean_max,
                "snr": snr,
            }

            results.append(row)

            print(
                f"{requested_ms:7.1f} "
                f"{result['actual_ms']:9.3f} "
                f"{result['raw']:5d} "
                f"{gray_mean:9.3f} "
                f"{gray_noise:9.3f} "
                f"{r_noise:9.3f} "
                f"{g_noise:9.3f} "
                f"{b_noise:9.3f} "
                f"{frame_mean_sd:9.3f} "
                f"{snr:9.2f}"
            )

        csv_path = OUTPUT_DIR / "hidden-gain.csv"

        with csv_path.open(
            "w",
            newline="",
            encoding="utf-8",
        ) as handle:

            writer = csv.DictWriter(
                handle,
                fieldnames=list(results[0].keys()),
            )

            writer.writeheader()
            writer.writerows(results)

        print()
        print(f"CSV: {csv_path}")
        print("Test completed.")

    finally:
        cap.release()


if __name__ == "__main__":
    main()