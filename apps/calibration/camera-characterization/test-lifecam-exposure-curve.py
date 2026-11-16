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
    read_runtime_controls,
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

# User-requested exposure values. DirectShow will quantize these
# to its logarithmic raw exposure steps.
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

FRAMES_PER_EXPOSURE = 10
FLUSH_FRAMES = 5
SETTLE_SECONDS = 0.5

OUTPUT_DIR = Path("lifecam-exposure-curve")


def center_roi(frame):
    height, width = frame.shape[:2]

    x1 = max(0, (width - ROI_WIDTH) // 2)
    y1 = max(0, (height - ROI_HEIGHT) // 2)
    x2 = min(width, x1 + ROI_WIDTH)
    y2 = min(height, y1 + ROI_HEIGHT)

    return frame[y1:y2, x1:x2], (x1, y1, x2, y2)


def frame_stats(frame):
    roi, coords = center_roi(frame)

    # OpenCV image order is BGR.
    b, g, r = cv2.split(roi)

    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)

    return {
        "mean": float(np.mean(gray)),
        "median": float(np.median(gray)),
        "r_mean": float(np.mean(r)),
        "g_mean": float(np.mean(g)),
        "b_mean": float(np.mean(b)),
        "min": int(np.min(gray)),
        "max": int(np.max(gray)),
        "sat_low_pct": float(np.mean(gray <= 1) * 100.0),
        "sat_high_pct": float(np.mean(gray >= 254) * 100.0),
        "roi": coords,
    }


def main():
    OUTPUT_DIR.mkdir(exist_ok=True)

    target = get_capture_target(CAMERA)
    if not target:
        raise RuntimeError("LifeCam DirectShow target not found.")

    capabilities = get_control_capabilities(CAMERA)

    exposure_caps = capabilities.get("exposure")

    print("Microsoft LifeCam Studio exposure-curve test")
    print("=" * 60)
    print(f"Target: {target}")
    print(f"Exposure capability: {exposure_caps}")
    print()

    cap = cv2.VideoCapture(
        int(target["index"]),
        cv2.CAP_DSHOW,
    )

    if not cap.isOpened():
        raise RuntimeError("Unable to open LifeCam.")

    csv_path = OUTPUT_DIR / "exposure-curve.csv"

    rows = []

    try:
        cap.set(
            cv2.CAP_PROP_FOURCC,
            cv2.VideoWriter_fourcc(*"YUYV"),
        )
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, WIDTH)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, HEIGHT)
        cap.set(cv2.CAP_PROP_FPS, FPS)

        actual_width = int(round(cap.get(cv2.CAP_PROP_FRAME_WIDTH)))
        actual_height = int(round(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)))
        actual_fps = float(cap.get(cv2.CAP_PROP_FPS))

        print(
            f"Capture: {actual_width} x {actual_height}, "
            f"{actual_fps:g} fps"
        )
        print(
            f"ROI: {ROI_WIDTH} x {ROI_HEIGHT}, centered"
        )
        print()

        # Initial warm-up.
        for _ in range(15):
            ok, _ = cap.read()
            if not ok:
                raise RuntimeError("Initial camera read failed.")

        print(
            f"{'request':>9} "
            f"{'actual':>9} "
            f"{'raw':>5} "
            f"{'mean':>9} "
            f"{'median':>9} "
            f"{'R':>9} "
            f"{'G':>9} "
            f"{'B':>9} "
            f"{'low%':>8} "
            f"{'high%':>8}"
        )
        print("-" * 100)

        for requested_ms in EXPOSURES_MS:

            result = set_exposure_ms(
                cap,
                requested_ms,
                capabilities=capabilities,
            )

            native = get_native_exposure(capabilities)

            # Short stabilization only.
            time.sleep(SETTLE_SECONDS)

            # Discard frames that may belong to the previous setting.
            for _ in range(FLUSH_FRAMES):
                ok, _ = cap.read()
                if not ok:
                    raise RuntimeError(
                        f"Flush failed after exposure "
                        f"{requested_ms:g} ms"
                    )

            stats_list = []
            last_frame = None
            last_roi = None
            roi_coords = None

            for frame_number in range(1, FRAMES_PER_EXPOSURE + 1):
                ok, frame = cap.read()

                if not ok:
                    raise RuntimeError(
                        f"Frame read failed after exposure "
                        f"{requested_ms:g} ms"
                    )

                stats = frame_stats(frame)
                stats_list.append(stats)

                last_frame = frame
                last_roi, roi_coords = center_roi(frame)

                rows.append(
                    {
                        "requested_ms": requested_ms,
                        "actual_ms": result["actual_ms"],
                        "raw": result["raw"],
                        "native_raw": native["raw"],
                        "native_flags": native["flags"],
                        "frame": frame_number,
                        "mean": stats["mean"],
                        "median": stats["median"],
                        "r_mean": stats["r_mean"],
                        "g_mean": stats["g_mean"],
                        "b_mean": stats["b_mean"],
                        "min": stats["min"],
                        "max": stats["max"],
                        "sat_low_pct": stats["sat_low_pct"],
                        "sat_high_pct": stats["sat_high_pct"],
                    }
                )

            def avg(name):
                return float(
                    np.mean([item[name] for item in stats_list])
                )

            actual_ms = float(result["actual_ms"])

            print(
                f"{requested_ms:9.3f} "
                f"{actual_ms:9.3f} "
                f"{result['raw']:5d} "
                f"{avg('mean'):9.3f} "
                f"{avg('median'):9.3f} "
                f"{avg('r_mean'):9.3f} "
                f"{avg('g_mean'):9.3f} "
                f"{avg('b_mean'):9.3f} "
                f"{avg('sat_low_pct'):8.3f} "
                f"{avg('sat_high_pct'):8.3f}"
            )

            # Verify runtime readback once more.
            controls = read_runtime_controls(
                cap,
                capabilities=capabilities,
            )

            print(
                f"          readback: "
                f"raw={controls['exposure_raw']}, "
                f"ms={controls['exposure_ms']}, "
                f"native={native['raw']}, "
                f"flags=0x{native['flags']:X}"
            )

            # Save representative full frame and ROI.
            if last_frame is not None:
                full_name = OUTPUT_DIR / (
                    f"exp-{requested_ms:g}ms-"
                    f"actual-{actual_ms:g}ms-"
                    f"raw-{result['raw']}.png"
                )

                cv2.imwrite(str(full_name), last_frame)

            if last_roi is not None:
                roi_name = OUTPUT_DIR / (
                    f"exp-{requested_ms:g}ms-"
                    f"actual-{actual_ms:g}ms-"
                    f"raw-{result['raw']}-roi.png"
                )

                cv2.imwrite(str(roi_name), last_roi)

            if roi_coords is not None:
                x1, y1, x2, y2 = roi_coords
                print(
                    f"          ROI: "
                    f"x={x1}..{x2 - 1}, "
                    f"y={y1}..{y2 - 1}"
                )

        with csv_path.open(
            "w",
            newline="",
            encoding="utf-8",
        ) as handle:

            fieldnames = [
                "requested_ms",
                "actual_ms",
                "raw",
                "native_raw",
                "native_flags",
                "frame",
                "mean",
                "median",
                "r_mean",
                "g_mean",
                "b_mean",
                "min",
                "max",
                "sat_low_pct",
                "sat_high_pct",
            ]

            writer = csv.DictWriter(
                handle,
                fieldnames=fieldnames,
            )

            writer.writeheader()
            writer.writerows(rows)

        print()
        print(f"CSV: {csv_path}")
        print(f"Images: {OUTPUT_DIR}")
        print("Test completed.")

    finally:
        cap.release()


if __name__ == "__main__":
    main()