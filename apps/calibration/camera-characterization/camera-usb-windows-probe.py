#!/usr/bin/env python3
"""Read-only OpenCV/DirectShow control probe for Windows USB/UVC cameras.

This diagnostic does not change camera controls.  It reports the raw values
returned by OpenCV's DirectShow backend so they can be compared with Linux/V4L2
before a Windows control mapping is designed.
"""

from __future__ import annotations

import argparse
import math
import sys

import camera_usb


PROGRAM = "camera-usb-windows-probe.py"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Read OpenCV/DirectShow USB camera controls without changing them."
    )
    parser.add_argument("-i", "--interactive", action="store_true", help="choose a DirectShow camera interactively")
    parser.add_argument("--camera", metavar="VID:PID", help="select by USB hardware key")
    parser.add_argument("--warmup-frames", type=int, default=5, help="frames to read before probing (default: 5)")
    return parser.parse_args()


def usable_cameras() -> list[dict]:
    cameras: list[dict] = []
    for camera in camera_usb.discover_cameras():
        target = camera_usb.get_capture_target(camera)
        if target is None or target.get("backend") != "dshow":
            continue
        item = dict(camera)
        item["_capture_target"] = target
        cameras.append(item)
    return cameras


def select_camera(cameras: list[dict], args: argparse.Namespace) -> dict:
    if args.camera:
        wanted = args.camera.strip().lower()
        cameras = [camera for camera in cameras if str(camera.get("key") or "").lower() == wanted]

    if not cameras:
        raise RuntimeError("No matching DirectShow USB camera detected.")

    if len(cameras) == 1 and not args.interactive:
        return cameras[0]

    if not args.interactive:
        raise RuntimeError("Multiple DirectShow cameras detected; use -i or --camera VID:PID.")
    if not sys.stdin.isatty():
        raise RuntimeError("-i requires an interactive terminal.")

    print("DirectShow cameras:")
    for number, camera in enumerate(cameras, 1):
        target = camera["_capture_target"]
        print(
            f"  {number}  {camera.get('key', '?')}  {camera.get('name', '?')}  "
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


def format_value(value) -> str:
    if value is None:
        return "n/a"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if not math.isfinite(number):
        return str(number)
    if number.is_integer():
        return str(int(number))
    return f"{number:.9g}"


def main() -> int:
    args = parse_args()
    if sys.platform != "win32":
        print("ERROR: this diagnostic is intended for Windows/DirectShow.")
        return 2
    if args.warmup_frames < 0:
        print("ERROR: --warmup-frames must be >= 0.")
        return 2

    try:
        camera = select_camera(usable_cameras(), args)
        from camera_usb_windows import probe_opencv_controls
        report = probe_opencv_controls(camera, warmup_frames=args.warmup_frames)
    except (RuntimeError, ValueError) as exc:
        print(f"ERROR: {exc}")
        return 1

    print(PROGRAM)
    print("-" * len(PROGRAM))
    print(f"Camera:        {camera.get('name')}")
    print(f"Hardware:      {camera.get('key')}")
    print(f"USB interface: {camera.get('usb_interface') or 'n/a'}")

    if not report.get("available"):
        print(f"ERROR: {report.get('reason', 'probe unavailable')}")
        return 1

    target = report["target"]
    capture = report["capture"]
    print(f"DirectShow:    {target.get('index')}: {target.get('name')}")
    print(f"Backend:       {report.get('backend_name') or report.get('backend_id') or 'n/a'}")
    print(
        "Capture:       "
        f"{capture.get('width')}x{capture.get('height')} @ {format_value(capture.get('fps'))} fps"
    )
    print(f"Warmup frames: {report.get('frames_read', 0)}")
    print()
    print("Raw OpenCV/DirectShow properties")
    print("--------------------------------")
    for name, info in report["properties"].items():
        prop = info.get("opencv_property", "?")
        if not info.get("supported_by_opencv", False):
            value_text = "OpenCV constant unavailable"
        elif info.get("error"):
            value_text = f"ERROR: {info['error']}"
        else:
            value_text = format_value(info.get("value"))
        print(f"{name:16s} {value_text:>12s}   ({prop})")

    print()
    print("NOTE: values are backend/device-specific raw values; no Linux/V4L2 unit mapping is assumed.")
    print("NOTE: this probe is read-only and does not call VideoCapture.set().")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
