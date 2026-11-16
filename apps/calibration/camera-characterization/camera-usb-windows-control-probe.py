#!/usr/bin/env python3
"""
camera-usb-windows-control-probe.py

Controlled DirectShow/OpenCV property write probe for Windows USB/UVC cameras.

This tool is intentionally separate from the normal camera applications.
It changes only the explicitly requested OpenCV property, reports set()
acceptance and readback, then attempts to restore the original value.

No Linux/V4L2 unit mapping is assumed.
"""

from __future__ import annotations

import argparse
import math
import sys
import time

import cv2

import camera_usb


PROGRAM_NAME = "camera-usb-windows-control-probe.py"

PROPERTY_MAP = {
    "exposure": "CAP_PROP_EXPOSURE",
    "gain": "CAP_PROP_GAIN",
    "auto-wb": "CAP_PROP_AUTO_WB",
    "wb-temperature": "CAP_PROP_WB_TEMPERATURE",
    "auto-exposure": "CAP_PROP_AUTO_EXPOSURE",
    "brightness": "CAP_PROP_BRIGHTNESS",
    "contrast": "CAP_PROP_CONTRAST",
    "saturation": "CAP_PROP_SATURATION",
    "hue": "CAP_PROP_HUE",
    "sharpness": "CAP_PROP_SHARPNESS",
    "gamma": "CAP_PROP_GAMMA",
    "focus": "CAP_PROP_FOCUS",
    "autofocus": "CAP_PROP_AUTOFOCUS",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Probe one OpenCV/DirectShow camera property on Windows. "
            "The original value is restored before exit when possible."
        )
    )
    parser.add_argument(
        "-i",
        "--interactive",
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
        choices=tuple(PROPERTY_MAP),
        required=True,
        help="OpenCV property to test.",
    )
    parser.add_argument(
        "--value",
        type=float,
        required=True,
        help="Raw OpenCV/DirectShow value to write.",
    )
    parser.add_argument(
        "--warmup",
        type=int,
        default=5,
        help="Frames to read before the write (default: 5).",
    )
    parser.add_argument(
        "--settle-frames",
        type=int,
        default=10,
        help="Frames to read before settled readback (default: 10).",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=0.0,
        help="Optional delay in seconds between settle frames.",
    )
    parser.add_argument(
        "--no-restore",
        action="store_true",
        help="Do not restore the original property value before exit.",
    )
    return parser.parse_args()


def _available_cameras() -> list[dict]:
    cameras = []
    for camera in camera_usb.discover_cameras():
        target = camera_usb.get_capture_target(camera)
        if target is None:
            continue
        item = dict(camera)
        item["_capture_target"] = target
        cameras.append(item)
    return cameras


def _select_camera(cameras: list[dict], args: argparse.Namespace) -> dict:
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
    for index, camera in enumerate(cameras, start=1):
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


def _property_id(name: str) -> tuple[int, str]:
    symbol = PROPERTY_MAP[name]
    if not hasattr(cv2, symbol):
        raise RuntimeError(f"OpenCV does not provide {symbol}.")
    return int(getattr(cv2, symbol)), symbol


def _read_frames(cap: cv2.VideoCapture, count: int, delay: float) -> int:
    good = 0
    for _ in range(max(0, count)):
        ok, frame = cap.read()
        if ok and frame is not None:
            good += 1
        if delay > 0:
            time.sleep(delay)
    return good


def _fmt(value: float) -> str:
    if not math.isfinite(value):
        return str(value)
    if value.is_integer():
        return str(int(value))
    return f"{value:.9g}"


def main() -> int:
    if sys.platform != "win32":
        print("ERROR: this probe is intended for Windows/DirectShow.", file=sys.stderr)
        return 2

    args = parse_args()
    if args.warmup < 0 or args.settle_frames < 0:
        print("ERROR: frame counts must be non-negative.", file=sys.stderr)
        return 2
    if args.delay < 0 or not math.isfinite(args.delay):
        print("ERROR: --delay must be a finite non-negative value.", file=sys.stderr)
        return 2
    if not math.isfinite(args.value):
        print("ERROR: --value must be finite.", file=sys.stderr)
        return 2

    cap: cv2.VideoCapture | None = None
    original: float | None = None
    restored = False

    try:
        cameras = _available_cameras()
        camera = _select_camera(cameras, args)
        target = camera["_capture_target"]

        prop_id, prop_symbol = _property_id(args.property)

        index = target.get("index")
        if index is None:
            raise RuntimeError("DirectShow capture index is unavailable.")

        cap = cv2.VideoCapture(int(index), cv2.CAP_DSHOW)
        if not cap.isOpened():
            raise RuntimeError(
                f"Unable to open DirectShow camera {index}: {target.get('name')}"
            )

        warmup_good = _read_frames(cap, args.warmup, 0.0)
        original = float(cap.get(prop_id))

        print(PROGRAM_NAME)
        print("-" * len(PROGRAM_NAME))
        print(f"Camera:        {camera.get('name')}")
        print(f"Hardware:      {camera.get('key')}")
        print(f"USB interface: {camera.get('usb_interface')}")
        print(f"DirectShow:    {index}: {target.get('name')}")
        print(f"Property:      {args.property} ({prop_symbol})")
        print(f"Original:      {_fmt(original)}")
        print(f"Requested:     {_fmt(float(args.value))}")
        print(f"Warmup frames: {warmup_good}/{args.warmup}")
        print("")

        accepted = bool(cap.set(prop_id, float(args.value)))
        immediate = float(cap.get(prop_id))

        print(f"set() return:  {accepted}")
        print(f"Immediate:     {_fmt(immediate)}")

        settled_good = _read_frames(cap, args.settle_frames, args.delay)
        settled = float(cap.get(prop_id))
        print(
            f"Settled:       {_fmt(settled)} "
            f"(after {settled_good}/{args.settle_frames} frames)"
        )

        if args.no_restore:
            print("Restore:       skipped (--no-restore)")
        else:
            restore_set = bool(cap.set(prop_id, original))
            restore_immediate = float(cap.get(prop_id))
            _read_frames(cap, max(3, args.settle_frames), args.delay)
            restore_settled = float(cap.get(prop_id))
            restored = True
            print("")
            print(f"Restore set(): {restore_set}")
            print(f"Restore now:   {_fmt(restore_immediate)}")
            print(f"Restore final: {_fmt(restore_settled)}")

        print("")
        print("NOTE: values are raw OpenCV/DirectShow values.")
        print("NOTE: set() returning True does not guarantee exact device acceptance.")
        return 0

    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    finally:
        if cap is not None:
            if original is not None and not args.no_restore and not restored:
                try:
                    prop_id, _ = _property_id(args.property)
                    cap.set(prop_id, original)
                    _read_frames(cap, 3, 0.0)
                except Exception:
                    pass
            cap.release()


if __name__ == "__main__":
    raise SystemExit(main())
