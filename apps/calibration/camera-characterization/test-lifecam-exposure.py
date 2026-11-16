#!/usr/bin/env python3

from pathlib import Path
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

EXPOSURES_MS = [
    1.0,
    8.0,
    32.0,
    100.0,
]

WIDTH = 1920
HEIGHT = 1080
FPS = 7.5
SETTLE_SECONDS = 2.0
FLUSH_FRAMES = 8
MEASURE_FRAMES = 5


def frame_mean(frame):
    # Mean of all BGR channels/pixels.
    return float(np.mean(frame))


def main():
    outdir = Path("lifecam-exposure-test")
    outdir.mkdir(exist_ok=True)

    print("Resolving Microsoft LifeCam Studio...")

    target = get_capture_target(CAMERA)
    if not target:
        raise RuntimeError("Could not resolve LifeCam DirectShow target.")

    capabilities = get_control_capabilities(CAMERA)
    exposure_caps = capabilities.get("exposure")

    print(f"Target:       {target}")
    print(f"Exposure cap: {exposure_caps}")

    index = int(target["index"])

    cap = cv2.VideoCapture(index, cv2.CAP_DSHOW)
    if not cap.isOpened():
        raise RuntimeError(f"Could not open DirectShow camera index {index}.")

    try:
        cap.set(
            cv2.CAP_PROP_FOURCC,
            cv2.VideoWriter_fourcc(*"YUYV"),
        )
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, WIDTH)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, HEIGHT)
        cap.set(cv2.CAP_PROP_FPS, FPS)

        print()
        print(
            "Capture: "
            f"{cap.get(cv2.CAP_PROP_FRAME_WIDTH):g} x "
            f"{cap.get(cv2.CAP_PROP_FRAME_HEIGHT):g}, "
            f"{cap.get(cv2.CAP_PROP_FPS):g} fps"
        )

        # Initial frames.
        for _ in range(10):
            ok, _ = cap.read()
            if not ok:
                raise RuntimeError("Initial camera read failed.")

        print()
        print(
            f"{'request':>10} "
            f"{'raw':>6} "
            f"{'actual':>10} "
            f"{'native':>8} "
            f"{'flags':>8} "
            f"{'mean':>10}"
        )
        print("-" * 60)

        for requested_ms in EXPOSURES_MS:
            result = set_exposure_ms(
                cap,
                requested_ms,
                capabilities=capabilities,
            )

            # Give camera time to reach new physical state.
            time.sleep(SETTLE_SECONDS)

            # Throw away some frames that may have been queued before/while
            # the exposure setting changed.
            for _ in range(FLUSH_FRAMES):
                ok, _ = cap.read()
                if not ok:
                    raise RuntimeError(
                        f"Frame flush failed after exp {requested_ms:g}"
                    )

            means = []
            last_frame = None

            for _ in range(MEASURE_FRAMES):
                ok, frame = cap.read()
                if not ok:
                    raise RuntimeError(
                        f"Frame read failed after exp {requested_ms:g}"
                    )

                last_frame = frame
                means.append(frame_mean(frame))

            controls = read_runtime_controls(
                cap,
                capabilities=capabilities,
            )

            native = get_native_exposure(capabilities)

            mean_value = float(np.mean(means))

            filename = (
                outdir
                / f"exp-{requested_ms:g}ms-raw-{result['raw']}.png"
            )
            cv2.imwrite(str(filename), last_frame)

            print(
                f"{requested_ms:10.3f} "
                f"{result['raw']:6d} "
                f"{result['actual_ms']:10.3f} "
                f"{native['raw']:8d} "
                f"0x{native['flags']:06X} "
                f"{mean_value:10.3f}"
            )

            print(
                f"             OpenCV readback: "
                f"raw={controls['exposure_raw']}, "
                f"ms={controls['exposure_ms']}"
            )
            print(f"             saved: {filename}")

        print()
        print("Test completed.")

    finally:
        cap.release()


if __name__ == "__main__":
    main()