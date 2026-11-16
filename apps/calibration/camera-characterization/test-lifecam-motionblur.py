#!/usr/bin/env python3

from pathlib import Path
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

EXPOSURES = [
    1.0,
    8.0,
    32.0,
    100.0,
]

FRAMES_PER_EXPOSURE = 12


def main():
    outdir = Path("lifecam-motionblur-test")
    outdir.mkdir(exist_ok=True)

    target = get_capture_target(CAMERA)
    if not target:
        raise RuntimeError("LifeCam DirectShow target not found")

    caps = get_control_capabilities(CAMERA)

    print("Exposure capability:")
    print(caps.get("exposure"))
    print()

    cap = cv2.VideoCapture(
        int(target["index"]),
        cv2.CAP_DSHOW,
    )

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
            "Capture: "
            f"{cap.get(cv2.CAP_PROP_FRAME_WIDTH):g} x "
            f"{cap.get(cv2.CAP_PROP_FRAME_HEIGHT):g}, "
            f"{cap.get(cv2.CAP_PROP_FPS):g} fps"
        )

        # Initial warm-up.
        for _ in range(15):
            ok, _ = cap.read()
            if not ok:
                raise RuntimeError("Initial camera read failed")

        for exposure_ms in EXPOSURES:

            result = set_exposure_ms(
                cap,
                exposure_ms,
                capabilities=caps,
            )

            native = get_native_exposure(caps)

            print()
            print("=" * 60)
            print(
                f"Exposure request: {exposure_ms:g} ms"
            )
            print(
                f"raw={result['raw']}, "
                f"actual={result['actual_ms']:.6f} ms, "
                f"native={native['raw']}, "
                f"flags=0x{native['flags']:X}"
            )

            # We deliberately do NOT wait several seconds here.
            # Capture successive frames so hidden camera automation
            # cannot be mistaken for the exposure response.
            for number in range(1, FRAMES_PER_EXPOSURE + 1):

                ok, frame = cap.read()

                if not ok:
                    print(f"frame {number}: READ FAILED")
                    continue

                mean = float(np.mean(frame))

                filename = outdir / (
                    f"exp-{exposure_ms:g}ms-"
                    f"raw-{result['raw']}-"
                    f"frame-{number:02d}.png"
                )

                cv2.imwrite(str(filename), frame)

                print(
                    f"frame {number:02d}: "
                    f"mean={mean:8.3f}  "
                    f"{filename.name}"
                )

    finally:
        cap.release()

    print()
    print("Test completed.")


if __name__ == "__main__":
    main()