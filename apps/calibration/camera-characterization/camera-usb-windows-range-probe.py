#!/usr/bin/env python3
"""
camera-usb-windows-range-probe.py

Empirical OpenCV/DirectShow control-range probe for Windows USB/UVC cameras.

The default probe targets white-balance temperature. It:
  1. opens one DirectShow camera,
  2. records the original value and automatic white-balance state,
  3. disables AWB while probing CT,
  4. scans a bounded requested range,
  5. records set() acceptance and actual readback,
  6. summarizes observed min/max/distinct step,
  7. restores the original CT and AWB state.

This is intentionally a diagnostic tool. It does not claim to replace native
IAMVideoProcAmp::GetRange metadata, but it can establish the values that the
tested OpenCV/DirectShow path actually accepts.
"""

from __future__ import annotations

import argparse
import math
import sys
import time

import cv2

import camera_usb


PROGRAM_NAME = "camera-usb-windows-range-probe.py"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Empirically probe a DirectShow/OpenCV camera control range."
    )
    parser.add_argument(
        "-i", "--interactive",
        action="store_true",
        help="Choose a DirectShow capture camera interactively.",
    )
    parser.add_argument(
        "--camera",
        metavar="VID:PID",
        help="Select camera hardware key, e.g. 045e:0772.",
    )
    parser.add_argument(
        "--property",
        choices=("wb-temperature",),
        default="wb-temperature",
        help="Control to probe (default: wb-temperature).",
    )
    parser.add_argument(
        "--start",
        type=int,
        default=2000,
        help="First requested CT in K (default: 2000).",
    )
    parser.add_argument(
        "--stop",
        type=int,
        default=8000,
        help="Last requested CT in K (default: 8000).",
    )
    parser.add_argument(
        "--step",
        type=int,
        default=100,
        help="Requested scan step in K (default: 100).",
    )
    parser.add_argument(
        "--settle-frames",
        type=int,
        default=3,
        help="Frames to read after each write before readback (default: 3).",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=0.0,
        help="Optional delay in seconds after each settle frame.",
    )
    parser.add_argument(
        "--show-all",
        action="store_true",
        help="Print every attempted value, not only changes/failures.",
    )
    return parser.parse_args()


def available_cameras() -> list[dict]:
    cameras = []
    for camera in camera_usb.discover_cameras():
        target = camera_usb.get_capture_target(camera)
        if target is None:
            continue
        item = dict(camera)
        item["_capture_target"] = target
        cameras.append(item)
    return cameras


def select_camera(cameras: list[dict], args: argparse.Namespace) -> dict:
    if args.camera:
        key = args.camera.strip().lower()
        cameras = [c for c in cameras if str(c.get("key", "")).lower() == key]

    if not cameras:
        raise RuntimeError("No matching DirectShow capture camera found.")

    if len(cameras) == 1 and not args.interactive:
        return cameras[0]

    if not args.interactive:
        raise RuntimeError(
            "Multiple DirectShow cameras found; use -i or --camera VID:PID."
        )

    print("DirectShow cameras:")
    for index, camera in enumerate(cameras, 1):
        target = camera["_capture_target"]
        print(
            f"  {index}  {camera.get('key')}  {camera.get('name')}  "
            f"[DirectShow {target.get('index')}: {target.get('name')}]"
        )
    while True:
        answer = input("Camera [1]: ").strip()
        try:
            choice = int(answer or "1")
        except ValueError:
            choice = 0
        if 1 <= choice <= len(cameras):
            return cameras[choice - 1]
        print(f"Enter a camera number from 1 to {len(cameras)}.")


def read_frames(cap: cv2.VideoCapture, count: int, delay: float) -> int:
    good = 0
    for _ in range(max(0, count)):
        ok, frame = cap.read()
        if ok and frame is not None:
            good += 1
        if delay > 0:
            time.sleep(delay)
    return good


def integer_gcd(values: list[int]) -> int | None:
    values = [abs(v) for v in values if v]
    if not values:
        return None
    result = values[0]
    for value in values[1:]:
        result = math.gcd(result, value)
    return result


def main() -> int:
    if sys.platform != "win32":
        print("ERROR: this probe is intended for Windows/DirectShow.", file=sys.stderr)
        return 2

    args = parse_args()

    if args.step <= 0:
        print("ERROR: --step must be positive.", file=sys.stderr)
        return 2
    if args.start > args.stop:
        print("ERROR: --start must be <= --stop.", file=sys.stderr)
        return 2
    if args.settle_frames < 0:
        print("ERROR: --settle-frames must be non-negative.", file=sys.stderr)
        return 2
    if args.delay < 0 or not math.isfinite(args.delay):
        print("ERROR: --delay must be a finite non-negative value.", file=sys.stderr)
        return 2

    cap = None
    original_ct = None
    original_awb = None

    try:
        camera = select_camera(available_cameras(), args)
        target = camera["_capture_target"]
        index = target.get("index")
        if index is None:
            raise RuntimeError("DirectShow capture index is unavailable.")

        cap = cv2.VideoCapture(int(index), cv2.CAP_DSHOW)
        if not cap.isOpened():
            raise RuntimeError(
                f"Unable to open DirectShow camera {index}: {target.get('name')}"
            )

        read_frames(cap, 5, 0.0)

        original_ct = float(cap.get(cv2.CAP_PROP_WB_TEMPERATURE))
        original_awb = float(cap.get(cv2.CAP_PROP_AUTO_WB))

        print(PROGRAM_NAME)
        print("-" * len(PROGRAM_NAME))
        print(f"Camera:        {camera.get('name')}")
        print(f"Hardware:      {camera.get('key')}")
        print(f"USB interface: {camera.get('usb_interface')}")
        print(f"DirectShow:    {index}: {target.get('name')}")
        print(f"Original CT:   {original_ct:g}")
        print(f"Original AWB:  {original_awb:g}")
        print(f"Scan:          {args.start}..{args.stop} K, requested step {args.step} K")
        print("")

        awb_disabled = bool(cap.set(cv2.CAP_PROP_AUTO_WB, 0.0))
        awb_readback = float(cap.get(cv2.CAP_PROP_AUTO_WB))
        if not awb_disabled or awb_readback != 0.0:
            raise RuntimeError(
                f"Unable to disable AWB: set()={awb_disabled}, "
                f"readback={awb_readback:g}"
            )

        attempts: list[tuple[int, bool, int]] = []
        last_reported: int | None = None

        for requested in range(args.start, args.stop + 1, args.step):
            accepted = bool(cap.set(cv2.CAP_PROP_WB_TEMPERATURE, float(requested)))
            read_frames(cap, args.settle_frames, args.delay)
            actual = int(round(float(cap.get(cv2.CAP_PROP_WB_TEMPERATURE))))
            attempts.append((requested, accepted, actual))

            if (
                args.show_all
                or not accepted
                or last_reported is None
                or actual != last_reported
                or actual != requested
            ):
                status = "OK" if accepted else "REJECT"
                suffix = "" if actual == requested else f" -> {actual} K"
                print(f"{requested:5d} K  {status:6s}{suffix}")
            last_reported = actual

        distinct = sorted(
            {
                actual
                for _requested, accepted, actual in attempts
                if accepted and actual >= 0
            }
        )
        diffs = [b - a for a, b in zip(distinct, distinct[1:]) if b > a]
        inferred_step = integer_gcd(diffs)

        exact = [
            actual
            for requested, accepted, actual in attempts
            if accepted and actual == requested
        ]

        print("")
        print("Observed range")
        print("--------------")
        if distinct:
            print(f"Accepted/readback min: {distinct[0]} K")
            print(f"Accepted/readback max: {distinct[-1]} K")
            print(f"Distinct readbacks:    {len(distinct)}")
            if inferred_step is not None:
                print(f"Inferred readback step: {inferred_step} K")
            else:
                print("Inferred readback step: n/a")
        else:
            print("No accepted CT readbacks were observed.")

        if exact:
            print(f"Exact requested min:   {min(exact)} K")
            print(f"Exact requested max:   {max(exact)} K")

        print("")
        print(
            "NOTE: this is an empirical OpenCV/DirectShow range, not native "
            "IAMVideoProcAmp::GetRange metadata."
        )

        return 0

    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    finally:
        if cap is not None:
            if original_ct is not None:
                try:
                    cap.set(cv2.CAP_PROP_WB_TEMPERATURE, original_ct)
                    read_frames(cap, 3, 0.0)
                except Exception:
                    pass
            if original_awb is not None:
                try:
                    cap.set(cv2.CAP_PROP_AUTO_WB, original_awb)
                    read_frames(cap, 3, 0.0)
                except Exception:
                    pass
            cap.release()


if __name__ == "__main__":
    raise SystemExit(main())
