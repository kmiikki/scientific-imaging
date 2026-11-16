#!/usr/bin/env python3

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

# Large jumps deliberately.
SEQUENCE = [
    1.0,
    100.0,
    1.0,
    100.0,
]

FRAMES_AFTER_CHANGE = 30


def main():
    target = get_capture_target(CAMERA)
    if not target:
        raise RuntimeError("LifeCam DirectShow target not found")

    caps = get_control_capabilities(CAMERA)

    cap = cv2.VideoCapture(int(target["index"]), cv2.CAP_DSHOW)
    if not cap.isOpened():
        raise RuntimeError("Unable to open LifeCam")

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

        # Initial warmup only.
        for _ in range(10):
            ok, _ = cap.read()
            if not ok:
                raise RuntimeError("Initial read failed")

        for requested_ms in SEQUENCE:
            print()
            print("=" * 60)
            print(f"SET EXPOSURE: {requested_ms:g} ms")

            result = set_exposure_ms(
                cap,
                requested_ms,
                capabilities=caps,
            )

            native = get_native_exposure(caps)

            print(
                f"raw={result['raw']}, "
                f"actual={result['actual_ms']:.6f} ms, "
                f"native={native['raw']}, "
                f"flags=0x{native['flags']:X}"
            )

            print()
            print(f"{'frame':>6} {'time_s':>10} {'mean':>10}")
            print("-" * 30)

            t0 = time.perf_counter()

            for i in range(1, FRAMES_AFTER_CHANGE + 1):
                ok, frame = cap.read()
                if not ok:
                    print(f"{i:6d} READ FAILED")
                    continue

                elapsed = time.perf_counter() - t0
                mean = float(np.mean(frame))

                print(
                    f"{i:6d} "
                    f"{elapsed:10.4f} "
                    f"{mean:10.3f}"
                )

    finally:
        cap.release()


if __name__ == "__main__":
    main()