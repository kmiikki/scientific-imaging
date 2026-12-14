#!/usr/bin/env python3
"""
autoexp-usb.py

Generic OpenCV/V4L2 exposure calibration for USB/UVC cameras.

The program searches the camera's native V4L2 exposure range while keeping
white balance and gain fixed. Two target strategies are supported:

1) Numeric target, for example ``-t 127.5`` or ``-t 192``
   The program finds a safe exposure whose ROI RGB mean

       (R_mean + G_mean + B_mean) / 3

   is as close as possible to the requested target.

2) Maximum safe exposure, ``-t max``
   The program finds the longest exposure that satisfies the active low/high
   acceptance conditions.

Low/high threshold statistics and exact endpoint statistics are ALWAYS
calculated and reported, even when the corresponding acceptance condition is
ignored. Threshold conditions can be defined globally or overridden for the
R, G and B channels separately.

Exposure seed
-------------
By default the camera's own auto exposure is allowed to settle first and its
resulting exposure is used only as the search seed. The search itself runs in
manual exposure mode. ``-e / --exposure`` supplies an explicit seed in ms and
skips the camera-AE seed stage; it does not lock the final exposure.

For a numeric target the search is directional from the seed: it proceeds only
upward when the seed RGB mean is below the target and only downward when the
seed RGB mean is above the target. A proportional first estimate is used, then
the target or the first active safety boundary is bracketed and refined to the
camera's native exposure step. ``-t max`` searches upward for the longest safe
exposure. This avoids scanning the full exposure range before every normal
calibration. When a rejected seed or estimate first reaches a safe exposure,
the search now heads directly toward the RGB target instead of pre-emptively
refining the safety boundary. A safety boundary is refined only if it is
actually encountered before the target.


Version 0.12 semantics
---------------------
Raw low/high threshold exceedance is reported independently of ignore flags.
Ignored exceedances remain visible in terminal output, CSV and log, while only
non-ignored (blocking) exceedances affect acceptance. If a numeric target lies
beyond an active safety boundary, that boundary is refined to the camera's
native exposure step and the nearest safe exposure is returned. A low safety
boundary that forces the image brighter than the requested target reports
TARGET BELOW SAFE RANGE; a high safety boundary that forces the image darker
than the requested target reports TARGET ABOVE SAFE RANGE. Once either case is
established, the search stops at that safety boundary instead of scanning the
opposite side of the safe interval.

Final verification is authoritative. If the selected exposure fails because of
a blocking high condition, verification backs off one native exposure step at
a time; if it fails because of a blocking low condition, verification advances
one native step at a time. The final returned exposure is the first newly
verified safe value. If no safe value exists before the hardware endpoint, the
result remains rejected and reports NO SAFE EXPOSURE.

Diagnostic search figures keep the actual evaluation numbering. Search points
remain connected by the normal search lines, while ``verify``, ``verify-high``
and ``verify-low`` measurements are shown as separate verification markers and
are not connected into the search trajectory. This makes the authoritative
final verification visible without implying that it was another optimizer step.

An explicit ``-e / --exposure`` user seed is checked against the active safety
rules after its first measurement. A blocking low condition reports
``WARNING: USER SEED BELOW SAFE RANGE`` and a blocking high condition reports
``WARNING: USER SEED ABOVE SAFE RANGE``. If both block, the warning reports both
sides. Camera-AE seeds never produce a seed warning, and ignored threshold
exceedances do not produce one because they are non-blocking.

The final authoritative verification is always reported as ``Decision eval``.
This gives one unambiguous reference to the measurement actually selected as
the result, including its evaluation number, verification phase, exposure and
RGB mean. If verification moves by native steps (``verify-high`` or
``verify-low``), the last verification attempt is the decision evaluation.
Non-OK end warnings also reference that same decision evaluation number.

Warnings emitted inside the evaluation table are indented by two spaces so the
leading ``W`` aligns with the evaluation-number column. Summary warnings printed
after the table remain left-aligned. Numeric-target safe-range summary warnings
include the requested target value explicitly, for example
``WARNING: TARGET 127.5 ABOVE SAFE RANGE (decision eval 13)``.

Run naming
----------
``--name NAME`` appends ``-NAME`` to the existing timestamped run-directory
stem. It does not add a directory level.

Naming policy
-------------
- autoexp.py      : Raspberry Pi camera, native Picamera2 path
- autoexp-cv.py   : Raspberry Pi camera, OpenCV/GStreamer/libcamera path
- autoexp-usb.py  : USB/UVC camera, OpenCV/V4L2 path (this program)

ROI modes
---------
0  320x240      centered crop
1  640x480      centered crop
2  800x600      centered crop
3  1024x768     centered crop
4  1280x1024    centered crop
5  1920x1080    centered FHD crop
6  MAX          full frame at the camera's maximum selectable resolution

Examples
--------
    autoexp-usb.py
    autoexp-usb.py -c 5500 -g 0 -t 127.5
    autoexp-usb.py -c 5500 -g 0 -e 20 -t 127.5
    autoexp-usb.py -c 5500 -g 0 -t 192
    autoexp-usb.py -t max
    autoexp-usb.py -t max --high 250
    autoexp-usb.py -t 192 --high 250 --high-r 245
    autoexp-usb.py -t 192 --ignore-low
    autoexp-usb.py -p
    autoexp-usb.py --name manfrotto-gray

Requirements
------------
- Python 3
- numpy
- opencv-python / OpenCV Python bindings
- matplotlib
- v4l2-ctl from v4l-utils
"""

from __future__ import annotations

import argparse
import csv
import math
import os
import re
import subprocess
import sys
import time
import traceback
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_SHARED_ROOT = (_HERE if (_HERE / 'camera_shared' / '__init__.py').is_file()
                else _HERE.parents[1] / 'capture' / 'usb')
if str(_SHARED_ROOT) not in sys.path:
    sys.path.insert(0, str(_SHARED_ROOT))
from camera_shared.camera_session import encode_image
from camera_shared.image_metadata import capture_metadata, resolve_attribution
from capture_common.files import atomic_bytes
from camera_shared.terminal_output import resolve_output_level

# Suppress a harmless GTK/ATK accessibility bridge warning that can appear
# when OpenCV HighGUI creates the preview window on some Linux desktops.
os.environ.setdefault("NO_AT_BRIDGE", "1")

import cv2
import matplotlib.pyplot as plt
import numpy as np


VERSION = "0.13.2"
PROGRAM_NAME = "autoexp-usb.py"
DEFAULT_PREFIX = "autoexp-usb"
PREVIEW_WINDOW_NAME = "Auto exposure - ROI preview"
ROI_JSON_NAME = "roi.json"

ROI_MODES: list[tuple[int, int] | None] = [
    (320, 240),
    (640, 480),
    (800, 600),
    (1024, 768),
    (1280, 1024),
    (1920, 1080),
    None,  # MAX = full maximum capture frame
]

ROI_MODE_NAMES = [
    "320x240",
    "640x480",
    "800x600",
    "1024x768",
    "1280x1024",
    "1920x1080 (FHD)",
    "MAX",
]

DEFAULT_ALLOWED_FOURCC = ("MJPG", "YUYV")
AUTO_WB_CANDIDATES = (
    "white_balance_automatic",
    "white_balance_temperature_auto",
    "auto_white_balance",
)
CT_CONTROL_CANDIDATES = (
    "white_balance_temperature",
)
GAIN_CONTROL_CANDIDATES = ("gain",)
AUTO_EXPOSURE_CANDIDATES = (
    "auto_exposure",
    "exposure_auto",
)
EXPOSURE_CONTROL_CANDIDATES = (
    "exposure_time_absolute",
)
DYNAMIC_FRAMERATE_CANDIDATES = (
    "exposure_dynamic_framerate",
)

# V4L2_CID_EXPOSURE_ABSOLUTE / exposure_time_absolute uses units of 100 us.
EXPOSURE_ABSOLUTE_MS = 0.1


@dataclass(frozen=True)
class CaptureMode:
    fourcc: str
    width: int
    height: int
    fps: float
    compressed: bool

    @property
    def pixels(self) -> int:
        return self.width * self.height

    @property
    def label(self) -> str:
        suffix = " compressed" if self.compressed else ""
        return (
            f"{self.width}x{self.height} {self.fourcc} "
            f"@ {self.fps:.3f} fps{suffix}"
        )


@dataclass
class ControlInfo:
    name: str
    control_type: str
    minimum: int | None = None
    maximum: int | None = None
    step: int | None = None
    default: int | None = None
    value: int | None = None
    inactive: bool = False
    menu: dict[int, str] | None = None


@dataclass(frozen=True)
class ChannelRule:
    low: int
    high: int
    low_max: int
    high_max: int
    ignore_low: bool
    ignore_high: bool


@dataclass
class ChannelStats:
    mean: float
    low_count: int
    low_pct: float
    high_count: int
    high_pct: float
    zero_count: int
    zero_pct: float
    full_count: int
    full_pct: float
    low_exceeded: bool
    high_exceeded: bool


@dataclass
class Measurement:
    evaluation: int
    phase: str
    control_value: int
    exposure_ms: float
    r: ChannelStats
    g: ChannelStats
    b: ChannelStats
    rgb_mean: float
    low_any_count: int
    low_any_pct: float
    high_any_count: int
    high_any_pct: float
    exact_black_count: int
    exact_black_pct: float
    exact_white_count: int
    exact_white_pct: float
    low_exceeded: bool
    high_exceeded: bool
    low_blocking: bool
    high_blocking: bool
    low_ignored: bool
    high_ignored: bool
    accepted: bool
    settle_time_s: float
    settle_frames: int
    measure_time_s: float
    control_time_s: float
    frame: np.ndarray | None = None
    frame_received_at: str | None = None


@dataclass(frozen=True)
class SearchResult:
    selected: Measurement
    verification: Measurement
    status: str
    safe_min_control: int | None
    safe_max_control: int | None


def parse_target(value: str) -> str | float:
    text = value.strip().lower()
    if text == "max":
        return "max"

    try:
        number = float(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            "target must be a number in 0...255 or 'max'"
        ) from exc

    if not math.isfinite(number) or number < 0.0 or number > 255.0:
        raise argparse.ArgumentTypeError(
            "numeric target must be in 0...255"
        )

    return number


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Calibrate exposure for a USB/UVC camera using OpenCV/V4L2."
        )
    )

    parser.add_argument(
        "--device",
        default="/dev/video0",
        help="V4L2 device (default: /dev/video0)",
    )
    parser.add_argument(
        "-m",
        "--mode",
        type=int,
        default=0,
        help=f"ROI mode 0-{len(ROI_MODES)-1} (default: 0)",
    )
    parser.add_argument(
        "-t",
        "--target",
        type=parse_target,
        default=127.5,
        help="RGB mean target 0...255 or 'max' (default: 127.5)",
    )
    parser.add_argument(
        "-c",
        "--ct",
        type=int,
        help="Fixed color temperature in K",
    )
    parser.add_argument(
        "-g",
        "--gain",
        type=int,
        help="Fixed V4L2 gain value",
    )
    parser.add_argument(
        "-e",
        "--exposure",
        type=float,
        help=(
            "Exposure seed in ms. Overrides the camera auto-exposure seed; "
            "the search may still change exposure afterwards."
        ),
    )

    # Global threshold and count limits.
    parser.add_argument(
        "--low",
        type=int,
        default=0,
        help="Low pixel-value threshold for all channels (default: 0)",
    )
    parser.add_argument(
        "--high",
        type=int,
        default=255,
        help="High pixel-value threshold for all channels (default: 255)",
    )
    parser.add_argument(
        "--low-max",
        type=int,
        default=0,
        help="Maximum accepted low-pixel count per channel (default: 0)",
    )
    parser.add_argument(
        "--high-max",
        type=int,
        default=0,
        help="Maximum accepted high-pixel count per channel (default: 0)",
    )

    # Per-channel threshold overrides.
    parser.add_argument("--low-r", type=int)
    parser.add_argument("--low-g", type=int)
    parser.add_argument("--low-b", type=int)
    parser.add_argument("--high-r", type=int)
    parser.add_argument("--high-g", type=int)
    parser.add_argument("--high-b", type=int)

    # Per-channel maximum accepted count overrides.
    parser.add_argument("--low-max-r", type=int)
    parser.add_argument("--low-max-g", type=int)
    parser.add_argument("--low-max-b", type=int)
    parser.add_argument("--high-max-r", type=int)
    parser.add_argument("--high-max-g", type=int)
    parser.add_argument("--high-max-b", type=int)

    # Ignore affects acceptance only. Statistics are always calculated.
    parser.add_argument(
        "--ignore-low",
        action="store_true",
        help="Ignore low conditions for all channels during acceptance",
    )
    parser.add_argument(
        "--ignore-high",
        action="store_true",
        help="Ignore high conditions for all channels during acceptance",
    )
    parser.add_argument("--ignore-low-r", action="store_true")
    parser.add_argument("--ignore-low-g", action="store_true")
    parser.add_argument("--ignore-low-b", action="store_true")
    parser.add_argument("--ignore-high-r", action="store_true")
    parser.add_argument("--ignore-high-g", action="store_true")
    parser.add_argument("--ignore-high-b", action="store_true")

    parser.add_argument(
        "-p",
        "--preview",
        action="store_true",
        help=(
            "Show a live OpenCV ROI preview; press q or Esc to stop"
        ),
    )

    # Same capture/ROI policy as awbcal-usb.py.
    parser.add_argument("--roi-width", type=int)
    parser.add_argument("--roi-height", type=int)
    parser.add_argument(
        "--min-fps",
        type=float,
        default=30.0,
        help="Preferred minimum FPS for capture selection (default: 30)",
    )
    parser.add_argument("--fourcc", help="Force FOURCC, e.g. MJPG or YUYV")
    parser.add_argument("--width", type=int, help="Force capture width")
    parser.add_argument("--height", type=int, help="Force capture height")
    parser.add_argument("--fps", type=float, help="Force/request capture FPS")
    parser.add_argument(
        "--strict-min-fps",
        action="store_true",
        help="Fail instead of falling back when --min-fps cannot be met",
    )
    parser.add_argument(
        "--list-capture-modes",
        action="store_true",
        help="List discovered capture modes and exit",
    )

    parser.add_argument(
        "--settle",
        type=float,
        default=0.30,
        help="Minimum settling time after exposure change (default: 0.30 s)",
    )
    parser.add_argument(
        "--settle-min-frames",
        type=int,
        default=3,
        help="Minimum drained frames during settling (default: 3)",
    )

    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("."),
        help="Parent directory for timestamped run directory",
    )
    parser.add_argument(
        "--name",
        help=(
            "Append NAME to the timestamped run directory: "
            "YYYYMMDD-HHMMSS-NAME"
        ),
    )
    parser.add_argument(
        "--prefix",
        default=DEFAULT_PREFIX,
        help=f"Output filename prefix (default: {DEFAULT_PREFIX})",
    )
    parser.add_argument(
        "--no-figures",
        action="store_true",
        help="Do not create Matplotlib figures",
    )
    parser.add_argument(
        "--show",
        action="store_true",
        help="Show figures interactively after saving",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Print detailed per-channel statistics for every evaluation",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {VERSION}",
    )

    parser.add_argument('--artist', help='image author (otherwise read local artist.txt)')
    parser.add_argument('--copyright', help='optional independent copyright notice')
    parser.add_argument('--legacy-copyright', action='store_true',
                        help='use Artist as Copyright when no independent notice is supplied')
    parser.add_argument("--debug", action="store_true", help="include verbose output, backend information and tracebacks")
    return resolve_output_level(parser.parse_args())


def run_v4l2(device: str, extra: list[str]) -> str:
    cmd = ["v4l2-ctl", "-d", device] + extra
    result = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if result.returncode != 0:
        msg = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(f"{' '.join(cmd)} failed: {msg}")
    return result.stdout


def parse_controls(device: str) -> dict[str, ControlInfo]:
    text = run_v4l2(device, ["--list-ctrls-menus"])
    controls: dict[str, ControlInfo] = {}

    line_re = re.compile(
        r"^\s*([A-Za-z0-9_]+)\s+0x[0-9A-Fa-f]+\s+\(([^)]+)\)\s*:\s*(.*)$"
    )
    number_re = re.compile(r"\b(min|max|step|default|value)=(-?\d+)\b")
    menu_re = re.compile(r"^\s*(-?\d+)\s*:\s*(.+?)\s*$")

    current: ControlInfo | None = None

    for line in text.splitlines():
        match = line_re.match(line)
        if match:
            name, control_type, rest = match.groups()
            values = {key: int(value) for key, value in number_re.findall(rest)}
            current = ControlInfo(
                name=name,
                control_type=control_type,
                minimum=values.get("min"),
                maximum=values.get("max"),
                step=values.get("step"),
                default=values.get("default"),
                value=values.get("value"),
                inactive=("inactive" in rest),
                menu={},
            )
            controls[name] = current
            continue

        menu_match = menu_re.match(line)
        if menu_match and current is not None and current.control_type == "menu":
            assert current.menu is not None
            current.menu[int(menu_match.group(1))] = menu_match.group(2)

    return controls


def find_control(
    controls: dict[str, ControlInfo],
    candidates: tuple[str, ...],
) -> ControlInfo | None:
    for name in candidates:
        if name in controls:
            return controls[name]
    return None


def get_control(device: str, name: str) -> int | None:
    try:
        text = run_v4l2(device, ["--get-ctrl", name]).strip()
    except Exception:
        return None

    if ":" not in text:
        return None

    value_text = text.rsplit(":", 1)[1].strip()
    match = re.search(r"-?\d+", value_text)
    if not match:
        return None
    return int(match.group(0))


def set_control(device: str, name: str, value: int) -> float:
    # Some UVC cameras occasionally time out a control transfer while streaming.
    # Retry only that transient error; all other v4l2-ctl failures remain fatal.
    start = time.perf_counter()
    delays = (0.10, 0.20)

    for attempt in range(len(delays) + 1):
        try:
            run_v4l2(device, ["--set-ctrl", f"{name}={value}"])
            return time.perf_counter() - start
        except RuntimeError as exc:
            if "Connection timed out" not in str(exc) or attempt >= len(delays):
                raise
            time.sleep(delays[attempt])

    raise RuntimeError("Unreachable control-write retry state")


def validate_control_value(info: ControlInfo, value: int, label: str) -> None:
    if info.minimum is not None and value < info.minimum:
        raise ValueError(f"{label} {value} is below camera minimum {info.minimum}.")
    if info.maximum is not None and value > info.maximum:
        raise ValueError(f"{label} {value} is above camera maximum {info.maximum}.")
    if (
        info.minimum is not None
        and info.step is not None
        and info.step > 0
        and (value - info.minimum) % info.step != 0
    ):
        raise ValueError(
            f"{label} {value} is not aligned to camera step {info.step} "
            f"from minimum {info.minimum}."
        )


def manual_exposure_value(info: ControlInfo) -> int:
    # Prefer a menu entry explicitly named Manual Mode. This avoids assuming
    # that every camera exposes all generic V4L2 menu values.
    if info.menu:
        for value, label in info.menu.items():
            if "manual" in label.lower():
                return value

    # V4L2 standard value for manual exposure. Use only if the camera's
    # advertised numeric range includes it.
    if (
        (info.minimum is None or 1 >= info.minimum)
        and (info.maximum is None or 1 <= info.maximum)
    ):
        return 1

    raise RuntimeError(
        f"Could not determine Manual Mode value for {info.name}."
    )


def automatic_exposure_value(info: ControlInfo) -> int | None:
    """Return a camera-advertised mode that automatically controls exposure time.

    Prefer Aperture Priority Mode because V4L2 defines it as automatic exposure
    time with a fixed aperture. Fall back to an explicitly named Auto Mode, then
    to standard numeric values only when the advertised range permits them.
    """
    if info.menu:
        preferences = ("aperture priority", "auto mode", "auto")
        for wanted in preferences:
            for value, label in info.menu.items():
                text = label.lower()
                if wanted in text and "manual" not in text:
                    return value

    # V4L2 standard: 3 = Aperture Priority Mode, 0 = Auto Mode.
    for value in (3, 0):
        if (
            (info.minimum is None or value >= info.minimum)
            and (info.maximum is None or value <= info.maximum)
        ):
            return value
    return None


def exposure_ms_to_control(info: ControlInfo, exposure_ms: float) -> int:
    if not math.isfinite(exposure_ms) or exposure_ms <= 0:
        raise ValueError("--exposure must be a finite positive value in ms.")
    assert info.minimum is not None
    assert info.maximum is not None
    minimum_ms = info.minimum * EXPOSURE_ABSOLUTE_MS
    maximum_ms = info.maximum * EXPOSURE_ABSOLUTE_MS
    raw_control = exposure_ms / EXPOSURE_ABSOLUTE_MS
    # Compare in native control units to avoid binary floating-point edge
    # artifacts for exact limits such as 0.3 ms and 204.7 ms.
    eps = 1e-9
    if raw_control < info.minimum - eps or raw_control > info.maximum + eps:
        raise ValueError(
            f"Exposure seed {exposure_ms:g} ms is outside camera range "
            f"{minimum_ms:g}...{maximum_ms:g} ms."
        )
    return round_to_control(info, raw_control)


def validate_run_name(name: str | None) -> None:
    if name is None:
        return
    if name == "":
        raise ValueError("--name must not be empty.")
    if "/" in name:
        raise ValueError("--name must not contain '/'.")
    if "\x00" in name:
        raise ValueError("--name must not contain NUL.")


def parse_capture_modes(device: str) -> list[CaptureMode]:
    text = run_v4l2(device, ["--list-formats-ext"])
    modes: list[CaptureMode] = []

    current_fourcc: str | None = None
    current_compressed = False
    current_size: tuple[int, int] | None = None

    fmt_re = re.compile(r"^\s*\[\d+\]:\s+'([^']+)'\s+\((.*)\)$")
    size_re = re.compile(r"^\s*Size:\s+Discrete\s+(\d+)x(\d+)")
    fps_re = re.compile(r"\(([\d.]+)\s+fps\)")

    for line in text.splitlines():
        fmt_match = fmt_re.match(line)
        if fmt_match:
            current_fourcc = fmt_match.group(1)
            current_compressed = "compressed" in fmt_match.group(2).lower()
            current_size = None
            continue

        size_match = size_re.match(line)
        if size_match:
            current_size = (
                int(size_match.group(1)),
                int(size_match.group(2)),
            )
            continue

        fps_match = fps_re.search(line)
        if fps_match and current_fourcc and current_size:
            modes.append(
                CaptureMode(
                    fourcc=current_fourcc,
                    width=current_size[0],
                    height=current_size[1],
                    fps=float(fps_match.group(1)),
                    compressed=current_compressed,
                )
            )

    if not modes:
        raise RuntimeError("No discrete V4L2 capture modes could be parsed.")
    return modes


def print_capture_modes(modes: list[CaptureMode]) -> None:
    print("Capture modes")
    print("=============")
    for mode in sorted(modes, key=lambda m: (m.fourcc, m.width, m.height, -m.fps)):
        print(mode.label)


def filter_requested_capture_modes(
    modes: list[CaptureMode],
    args: argparse.Namespace,
    roi_width: int | None,
    roi_height: int | None,
) -> list[CaptureMode]:
    allowed = list(modes)

    if args.fourcc:
        requested_fourcc = args.fourcc.upper()
        allowed = [m for m in allowed if m.fourcc == requested_fourcc]
    else:
        allowed = [m for m in allowed if m.fourcc in DEFAULT_ALLOWED_FOURCC]

    if args.width is not None or args.height is not None:
        if args.width is None or args.height is None:
            raise ValueError("--width and --height must be used together.")
        allowed = [
            m for m in allowed
            if m.width == args.width and m.height == args.height
        ]

    if args.fps is not None:
        allowed = [m for m in allowed if abs(m.fps - args.fps) < 0.01]

    if roi_width is not None and roi_height is not None:
        allowed = [
            m for m in allowed
            if m.width >= roi_width and m.height >= roi_height
        ]

    return allowed


def choose_capture_mode(
    modes: list[CaptureMode],
    args: argparse.Namespace,
    roi_width: int | None,
    roi_height: int | None,
    *,
    max_mode: bool,
) -> tuple[CaptureMode, str | None]:
    allowed = filter_requested_capture_modes(modes, args, roi_width, roi_height)
    if not allowed:
        raise RuntimeError(
            "No capture mode matches the requested format/resolution/FPS and ROI."
        )

    if max_mode:
        max_pixels = max(mode.pixels for mode in allowed)
        largest = [mode for mode in allowed if mode.pixels == max_pixels]
        largest.sort(key=lambda m: (m.fps, not m.compressed), reverse=True)
        return largest[0], None

    if args.fps is not None:
        allowed.sort(
            key=lambda m: (m.pixels, not m.compressed, m.fps),
            reverse=True,
        )
        return allowed[0], None

    fast_enough = [m for m in allowed if m.fps >= args.min_fps]
    if fast_enough:
        fast_enough.sort(
            key=lambda m: (m.pixels, not m.compressed, m.fps),
            reverse=True,
        )
        return fast_enough[0], None

    if args.strict_min_fps:
        raise RuntimeError(
            f"No capture mode can provide >= {args.min_fps:g} fps while containing the ROI."
        )

    best_fps = max(mode.fps for mode in allowed)
    fastest = [m for m in allowed if abs(m.fps - best_fps) < 0.01]
    fastest.sort(key=lambda m: (m.pixels, not m.compressed), reverse=True)
    warning = (
        f"No mode can provide >= {args.min_fps:g} fps; "
        f"falling back to {fastest[0].label}."
    )
    return fastest[0], warning


def open_capture(device: str, mode: CaptureMode) -> cv2.VideoCapture:
    cap = cv2.VideoCapture(device, cv2.CAP_V4L2)
    if not cap.isOpened():
        raise RuntimeError(f"Cannot open {device}")

    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*mode.fourcc))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, mode.width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, mode.height)
    cap.set(cv2.CAP_PROP_FPS, mode.fps)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    return cap


def fourcc_to_string(value: float) -> str:
    number = int(value)
    return "".join(
        chr((number >> (8 * index)) & 0xFF)
        for index in range(4)
    ).strip("\x00")


def actual_capture_mode(cap: cv2.VideoCapture) -> CaptureMode:
    width = int(round(cap.get(cv2.CAP_PROP_FRAME_WIDTH)))
    height = int(round(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)))
    fps = float(cap.get(cv2.CAP_PROP_FPS))
    fourcc = fourcc_to_string(cap.get(cv2.CAP_PROP_FOURCC))
    return CaptureMode(
        fourcc=fourcc,
        width=width,
        height=height,
        fps=fps,
        compressed=(fourcc in {"MJPG", "H264"}),
    )


def read_frame(cap: cv2.VideoCapture) -> np.ndarray:
    ok, frame = cap.read()
    if not ok or frame is None:
        raise RuntimeError("Camera frame read failed.")
    return frame


def centered_roi_bounds(
    frame_width: int,
    frame_height: int,
    roi_width: int,
    roi_height: int,
) -> tuple[int, int, int, int]:
    if roi_width > frame_width or roi_height > frame_height:
        raise RuntimeError(
            f"ROI {roi_width}x{roi_height} does not fit "
            f"capture {frame_width}x{frame_height}."
        )
    x0 = (frame_width - roi_width) // 2
    y0 = (frame_height - roi_height) // 2
    return x0, y0, roi_width, roi_height


def extract_roi(
    frame: np.ndarray,
    bounds: tuple[int, int, int, int],
) -> np.ndarray:
    x0, y0, width, height = bounds
    roi = frame[y0:y0 + height, x0:x0 + width]
    if roi.size == 0:
        raise RuntimeError("ROI is empty.")
    return roi


def init_preview_window(roi_width: int, roi_height: int) -> None:
    cv2.namedWindow(PREVIEW_WINDOW_NAME, cv2.WINDOW_NORMAL)
    target_width = min(1200, max(640, roi_width))
    target_height = int(round(target_width * roi_height / roi_width))
    if target_height > 900:
        scale = 900 / target_height
        target_width = int(round(target_width * scale))
        target_height = 900
    cv2.resizeWindow(PREVIEW_WINDOW_NAME, target_width, target_height)


def preview_text_color(image: np.ndarray) -> tuple[int, int, int]:
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    median_luma = float(np.median(gray))
    return (255, 255, 255) if median_luma < 128.0 else (0, 0, 0)


def draw_preview_text(image: np.ndarray, lines: list[str]) -> None:
    color = preview_text_color(image)
    y = 18
    for line in lines:
        cv2.putText(
            image,
            line,
            (8, y),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.42,
            color,
            1,
            cv2.LINE_AA,
        )
        y += 18


def show_preview(
    frame: np.ndarray,
    bounds: tuple[int, int, int, int],
    *,
    exposure_ms: float,
    status: str,
    target: str | float,
    rgb_mean: float | None = None,
    r_mean: float | None = None,
    g_mean: float | None = None,
    b_mean: float | None = None,
    low_exceeded: bool | None = None,
    high_exceeded: bool | None = None,
) -> None:
    roi = extract_roi(frame, bounds)
    display = roi.copy()

    target_text = "max" if target == "max" else f"{float(target):.1f}"
    lines = [
        f"Exposure {exposure_ms:.1f} ms | target {target_text} | {status}",
    ]
    if rgb_mean is not None:
        lines.append(
            f"R {r_mean:.1f}  G {g_mean:.1f}  B {b_mean:.1f}  RGB {rgb_mean:.1f}"
        )
    if low_exceeded is not None and high_exceeded is not None:
        lines.append(
            f"Low {'YES' if low_exceeded else 'NO'}  "
            f"High {'YES' if high_exceeded else 'NO'}"
        )
    lines.append("q / Esc: stop")

    draw_preview_text(display, lines)
    cv2.imshow(PREVIEW_WINDOW_NAME, display)
    key = cv2.waitKey(1) & 0xFF
    if key in (ord("q"), 27):
        raise KeyboardInterrupt


def settle_camera(
    cap: cv2.VideoCapture,
    seconds: float,
    minimum_frames: int,
    *,
    preview: bool,
    bounds: tuple[int, int, int, int],
    exposure_ms: float,
    target: str | float,
) -> tuple[float, int]:
    start = time.perf_counter()
    frames = 0

    while True:
        if preview:
            frame = read_frame(cap)
            show_preview(
                frame,
                bounds,
                exposure_ms=exposure_ms,
                status="settling",
                target=target,
            )
        else:
            if not cap.grab():
                raise RuntimeError("Camera frame grab failed during settling.")

        frames += 1
        elapsed = time.perf_counter() - start
        if elapsed >= seconds and frames >= minimum_frames:
            return elapsed, frames


def pct(count: int, total: int) -> float:
    return 100.0 * count / total if total else 0.0


def build_rules(args: argparse.Namespace) -> dict[str, ChannelRule]:
    def pick(name: str, channel: str, default: int) -> int:
        value = getattr(args, f"{name}_{channel}")
        return default if value is None else value

    rules: dict[str, ChannelRule] = {}
    for channel in ("r", "g", "b"):
        low = pick("low", channel, args.low)
        high = pick("high", channel, args.high)
        low_max = pick("low_max", channel, args.low_max)
        high_max = pick("high_max", channel, args.high_max)
        ignore_low = args.ignore_low or getattr(args, f"ignore_low_{channel}")
        ignore_high = args.ignore_high or getattr(args, f"ignore_high_{channel}")

        if low < 0 or low > 255:
            raise ValueError(f"--low-{channel} / --low must be in 0...255.")
        if high < 0 or high > 255:
            raise ValueError(f"--high-{channel} / --high must be in 0...255.")
        if low >= high:
            raise ValueError(
                f"Channel {channel.upper()}: low ({low}) must be < high ({high})."
            )
        if low_max < 0:
            raise ValueError(f"Channel {channel.upper()}: low-max must be >= 0.")
        if high_max < 0:
            raise ValueError(f"Channel {channel.upper()}: high-max must be >= 0.")

        rules[channel] = ChannelRule(
            low=low,
            high=high,
            low_max=low_max,
            high_max=high_max,
            ignore_low=ignore_low,
            ignore_high=ignore_high,
        )

    return rules


def channel_stats(values: np.ndarray, rule: ChannelRule) -> ChannelStats:
    total = int(values.size)
    low_count = int(np.count_nonzero(values <= rule.low))
    high_count = int(np.count_nonzero(values >= rule.high))
    zero_count = int(np.count_nonzero(values == 0))
    full_count = int(np.count_nonzero(values == 255))

    return ChannelStats(
        mean=float(np.mean(values, dtype=np.float64)),
        low_count=low_count,
        low_pct=pct(low_count, total),
        high_count=high_count,
        high_pct=pct(high_count, total),
        zero_count=zero_count,
        zero_pct=pct(zero_count, total),
        full_count=full_count,
        full_pct=pct(full_count, total),
        low_exceeded=(low_count > rule.low_max),
        high_exceeded=(high_count > rule.high_max),
    )


def analyze_roi(
    roi: np.ndarray,
    rules: dict[str, ChannelRule],
) -> tuple[
    ChannelStats,
    ChannelStats,
    ChannelStats,
    float,
    int,
    float,
    int,
    float,
    int,
    float,
    int,
    float,
    bool,
    bool,
    bool,
    bool,
    bool,
    bool,
    bool,
]:
    if roi.dtype != np.uint8:
        raise RuntimeError(f"Expected 8-bit ROI, got dtype {roi.dtype}.")
    if roi.ndim != 3 or roi.shape[2] != 3:
        raise RuntimeError("Expected a 3-channel BGR image.")

    b_values = roi[:, :, 0]
    g_values = roi[:, :, 1]
    r_values = roi[:, :, 2]
    total = int(roi.shape[0] * roi.shape[1])

    r = channel_stats(r_values, rules["r"])
    g = channel_stats(g_values, rules["g"])
    b = channel_stats(b_values, rules["b"])
    rgb_mean = (r.mean + g.mean + b.mean) / 3.0

    low_any_mask = (
        (r_values <= rules["r"].low)
        | (g_values <= rules["g"].low)
        | (b_values <= rules["b"].low)
    )
    high_any_mask = (
        (r_values >= rules["r"].high)
        | (g_values >= rules["g"].high)
        | (b_values >= rules["b"].high)
    )
    exact_black_mask = (
        (r_values == 0) & (g_values == 0) & (b_values == 0)
    )
    exact_white_mask = (
        (r_values == 255) & (g_values == 255) & (b_values == 255)
    )

    low_any_count = int(np.count_nonzero(low_any_mask))
    high_any_count = int(np.count_nonzero(high_any_mask))
    exact_black_count = int(np.count_nonzero(exact_black_mask))
    exact_white_count = int(np.count_nonzero(exact_white_mask))

    # Raw threshold exceedance is ALWAYS reported, regardless of ignore flags.
    # Ignore flags affect only whether an exceedance blocks acceptance/search.
    low_exceeded = any(
        stats.low_exceeded
        for stats in (r, g, b)
    )
    high_exceeded = any(
        stats.high_exceeded
        for stats in (r, g, b)
    )
    low_blocking = any(
        stats.low_exceeded and not rules[name].ignore_low
        for name, stats in (("r", r), ("g", g), ("b", b))
    )
    high_blocking = any(
        stats.high_exceeded and not rules[name].ignore_high
        for name, stats in (("r", r), ("g", g), ("b", b))
    )
    low_ignored = any(
        stats.low_exceeded and rules[name].ignore_low
        for name, stats in (("r", r), ("g", g), ("b", b))
    )
    high_ignored = any(
        stats.high_exceeded and rules[name].ignore_high
        for name, stats in (("r", r), ("g", g), ("b", b))
    )
    accepted = not low_blocking and not high_blocking

    return (
        r,
        g,
        b,
        rgb_mean,
        low_any_count,
        pct(low_any_count, total),
        high_any_count,
        pct(high_any_count, total),
        exact_black_count,
        pct(exact_black_count, total),
        exact_white_count,
        pct(exact_white_count, total),
        low_exceeded,
        high_exceeded,
        low_blocking,
        high_blocking,
        low_ignored,
        high_ignored,
        accepted,
    )


def resolve_requested_roi(
    args: argparse.Namespace,
) -> tuple[int | None, int | None, str, bool]:
    if args.mode < 0 or args.mode >= len(ROI_MODES):
        raise ValueError(f"ROI mode must be 0-{len(ROI_MODES)-1}.")

    if (args.roi_width is None) != (args.roi_height is None):
        raise ValueError("--roi-width and --roi-height must be used together.")

    if args.roi_width is not None:
        if args.roi_width <= 0 or args.roi_height <= 0:
            raise ValueError("ROI dimensions must be positive.")
        return (
            args.roi_width,
            args.roi_height,
            f"custom {args.roi_width}x{args.roi_height}",
            False,
        )

    roi = ROI_MODES[args.mode]
    if roi is None:
        return None, None, "MAX full frame", True
    return roi[0], roi[1], f"mode {args.mode}: {ROI_MODE_NAMES[args.mode]}", False


def control_index(info: ControlInfo, value: int) -> int:
    assert info.minimum is not None
    assert info.step is not None
    return (value - info.minimum) // info.step


def control_value(info: ControlInfo, index: int) -> int:
    assert info.minimum is not None
    assert info.step is not None
    return info.minimum + index * info.step


def max_control_index(info: ControlInfo) -> int:
    assert info.minimum is not None
    assert info.maximum is not None
    assert info.step is not None
    return (info.maximum - info.minimum) // info.step


def round_to_control(info: ControlInfo, raw_value: float) -> int:
    assert info.minimum is not None
    assert info.maximum is not None
    assert info.step is not None
    idx = int(math.floor((raw_value - info.minimum) / info.step + 0.5))
    idx = max(0, min(max_control_index(info), idx))
    return control_value(info, idx)


def create_run_directory(parent: Path, stamp: str) -> Path:
    candidate = parent / stamp
    counter = 1
    while candidate.exists():
        candidate = parent / f"{stamp}-{counter:02d}"
        counter += 1
    candidate.mkdir(parents=True)
    return candidate


def print_measurement(measurement: Measurement, verbose: bool) -> None:
    if not measurement.accepted:
        display_status = "REJECT"
    elif measurement.phase.startswith("verify"):
        display_status = "ACCEPTED"
    else:
        display_status = "CANDIDATE"

    print(
        f"{measurement.evaluation:3d}  "
        f"{measurement.phase:<12s} "
        f"{measurement.exposure_ms:8.1f} ms  "
        f"RGB={measurement.rgb_mean:7.2f}  "
        f"R={measurement.r.mean:7.2f} "
        f"G={measurement.g.mean:7.2f} "
        f"B={measurement.b.mean:7.2f}  "
        f"Low={'YES' if measurement.low_exceeded else 'no ':>3s}  "
        f"High={'YES' if measurement.high_exceeded else 'no ':>3s}  "
        f"{display_status}"
    )

    if verbose:
        for label, ch in (("R", measurement.r), ("G", measurement.g), ("B", measurement.b)):
            print(
                f"     {label}: low {ch.low_count} ({ch.low_pct:.4f} %)  "
                f"high {ch.high_count} ({ch.high_pct:.4f} %)  "
                f"=0 {ch.zero_count} ({ch.zero_pct:.4f} %)  "
                f"=255 {ch.full_count} ({ch.full_pct:.4f} %)"
            )
        print(
            f"     RGB black {measurement.exact_black_count} "
            f"({measurement.exact_black_pct:.4f} %)  "
            f"RGB white {measurement.exact_white_count} "
            f"({measurement.exact_white_pct:.4f} %)"
        )


def save_measurements_csv(path: Path, measurements: list[Measurement]) -> None:
    fieldnames = [
        "evaluation",
        "phase",
        "control_value",
        "exposure_ms",
        "r_mean",
        "g_mean",
        "b_mean",
        "rgb_mean",
        "r_low_count",
        "r_low_pct",
        "g_low_count",
        "g_low_pct",
        "b_low_count",
        "b_low_pct",
        "r_high_count",
        "r_high_pct",
        "g_high_count",
        "g_high_pct",
        "b_high_count",
        "b_high_pct",
        "r_zero_count",
        "r_zero_pct",
        "g_zero_count",
        "g_zero_pct",
        "b_zero_count",
        "b_zero_pct",
        "r_255_count",
        "r_255_pct",
        "g_255_count",
        "g_255_pct",
        "b_255_count",
        "b_255_pct",
        "low_any_count",
        "low_any_pct",
        "high_any_count",
        "high_any_pct",
        "rgb_black_count",
        "rgb_black_pct",
        "rgb_white_count",
        "rgb_white_pct",
        "low_exceeded",
        "high_exceeded",
        "low_blocking",
        "high_blocking",
        "low_ignored",
        "high_ignored",
        "accepted",
        "settle_time_s",
        "settle_frames",
        "measure_time_s",
        "control_time_s",
    ]

    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for m in measurements:
            writer.writerow({
                "evaluation": m.evaluation,
                "phase": m.phase,
                "control_value": m.control_value,
                "exposure_ms": f"{m.exposure_ms:.6f}",
                "r_mean": f"{m.r.mean:.10f}",
                "g_mean": f"{m.g.mean:.10f}",
                "b_mean": f"{m.b.mean:.10f}",
                "rgb_mean": f"{m.rgb_mean:.10f}",
                "r_low_count": m.r.low_count,
                "r_low_pct": f"{m.r.low_pct:.10f}",
                "g_low_count": m.g.low_count,
                "g_low_pct": f"{m.g.low_pct:.10f}",
                "b_low_count": m.b.low_count,
                "b_low_pct": f"{m.b.low_pct:.10f}",
                "r_high_count": m.r.high_count,
                "r_high_pct": f"{m.r.high_pct:.10f}",
                "g_high_count": m.g.high_count,
                "g_high_pct": f"{m.g.high_pct:.10f}",
                "b_high_count": m.b.high_count,
                "b_high_pct": f"{m.b.high_pct:.10f}",
                "r_zero_count": m.r.zero_count,
                "r_zero_pct": f"{m.r.zero_pct:.10f}",
                "g_zero_count": m.g.zero_count,
                "g_zero_pct": f"{m.g.zero_pct:.10f}",
                "b_zero_count": m.b.zero_count,
                "b_zero_pct": f"{m.b.zero_pct:.10f}",
                "r_255_count": m.r.full_count,
                "r_255_pct": f"{m.r.full_pct:.10f}",
                "g_255_count": m.g.full_count,
                "g_255_pct": f"{m.g.full_pct:.10f}",
                "b_255_count": m.b.full_count,
                "b_255_pct": f"{m.b.full_pct:.10f}",
                "low_any_count": m.low_any_count,
                "low_any_pct": f"{m.low_any_pct:.10f}",
                "high_any_count": m.high_any_count,
                "high_any_pct": f"{m.high_any_pct:.10f}",
                "rgb_black_count": m.exact_black_count,
                "rgb_black_pct": f"{m.exact_black_pct:.10f}",
                "rgb_white_count": m.exact_white_count,
                "rgb_white_pct": f"{m.exact_white_pct:.10f}",
                "low_exceeded": int(m.low_exceeded),
                "high_exceeded": int(m.high_exceeded),
                "low_blocking": int(m.low_blocking),
                "high_blocking": int(m.high_blocking),
                "low_ignored": int(m.low_ignored),
                "high_ignored": int(m.high_ignored),
                "accepted": int(m.accepted),
                "settle_time_s": f"{m.settle_time_s:.10f}",
                "settle_frames": m.settle_frames,
                "measure_time_s": f"{m.measure_time_s:.10f}",
                "control_time_s": f"{m.control_time_s:.10f}",
            })


def is_verification_phase(phase: str) -> bool:
    """Return True for authoritative final-verification measurements."""
    return phase.startswith("verify")


def format_decision_eval(measurement: Measurement) -> str:
    """Format the authoritative final verification as a compact reference."""
    return (
        f"{measurement.evaluation} "
        f"({measurement.phase}, {measurement.exposure_ms:.1f} ms, "
        f"RGB={measurement.rgb_mean:.2f})"
    )


def user_seed_safety_warning(
    measurement: Measurement,
    explicit_user_seed: bool,
) -> str | None:
    """Return a warning only for an explicit user seed that blocks safety.

    Camera-AE seeds intentionally never generate this warning. Ignored raw
    threshold exceedances are also silent because ``*_blocking`` already
    excludes ignored conditions.
    """
    if not explicit_user_seed:
        return None

    if measurement.low_blocking and measurement.high_blocking:
        return "WARNING: USER SEED OUTSIDE SAFE RANGE (LOW AND HIGH)"
    if measurement.low_blocking:
        return "WARNING: USER SEED BELOW SAFE RANGE"
    if measurement.high_blocking:
        return "WARNING: USER SEED ABOVE SAFE RANGE"
    return None


def save_iteration_figure(
    path: Path,
    measurements: list[Measurement],
    selected: Measurement,
    show: bool,
) -> None:
    search = [m for m in measurements if not is_verification_phase(m.phase)]
    verification = [m for m in measurements if is_verification_phase(m.phase)]
    if not search and not verification:
        return

    fig, ax = plt.subplots()

    if search:
        x_search = np.asarray([m.evaluation for m in search], dtype=np.int64)
        y_search = np.asarray([m.exposure_ms for m in search], dtype=np.float64)
        ax.plot(x_search, y_search, marker="s", label="Search")

    if verification:
        x_verify = np.asarray([m.evaluation for m in verification], dtype=np.int64)
        y_verify = np.asarray(
            [m.exposure_ms for m in verification], dtype=np.float64
        )
        ax.scatter(x_verify, y_verify, marker="X", s=72, label="Verification", zorder=3)

    ax.axhline(selected.exposure_ms, linestyle="--", label="Final exposure")
    ax.set_xlabel("Evaluation")
    ax.set_ylabel("Exposure time (ms)")
    ax.set_title("Exposure search")
    ax.grid(True)
    ax.legend()
    fig.tight_layout()
    fig.savefig(path, dpi=300)
    if show:
        plt.show()
    plt.close(fig)


def save_rgb_figure(
    path: Path,
    measurements: list[Measurement],
    target: str | float,
    show: bool,
) -> None:
    search = [m for m in measurements if not is_verification_phase(m.phase)]
    verification = [m for m in measurements if is_verification_phase(m.phase)]
    if not search and not verification:
        return

    fig, ax = plt.subplots()
    search_lines: dict[str, object] = {}

    if search:
        x_search = np.asarray([m.evaluation for m in search], dtype=np.int64)
        r = [m.r.mean for m in search]
        g = [m.g.mean for m in search]
        b = [m.b.mean for m in search]
        rgb = [m.rgb_mean for m in search]

        search_lines["r"], = ax.plot(x_search, r, marker="o", label="R")
        search_lines["g"], = ax.plot(x_search, g, marker="o", label="G")
        search_lines["b"], = ax.plot(x_search, b, marker="o", label="B")
        search_lines["rgb"], = ax.plot(
            x_search, rgb, marker="s", label="RGB mean"
        )

    if verification:
        x_verify = np.asarray(
            [m.evaluation for m in verification], dtype=np.int64
        )
        verify_series = {
            "r": [m.r.mean for m in verification],
            "g": [m.g.mean for m in verification],
            "b": [m.b.mean for m in verification],
            "rgb": [m.rgb_mean for m in verification],
        }

        # Match each verification marker to its corresponding search-series
        # color when that series exists. If a figure ever contains only
        # verification measurements, let Matplotlib choose the colors.
        for key in ("r", "g", "b", "rgb"):
            kwargs = {
                "marker": "X",
                "s": 72,
                "zorder": 3,
            }
            if key in search_lines:
                kwargs["color"] = search_lines[key].get_color()
            ax.scatter(x_verify, verify_series[key], **kwargs)

        # One legend entry is enough: marker shape, not color, denotes the
        # verification phase for every RGB series.
        ax.scatter([], [], marker="X", s=72, label="Verification")

    if target != "max":
        ax.axhline(float(target), linestyle="--", label="Target")
    ax.set_xlabel("Evaluation")
    ax.set_ylabel("8-bit code value")
    ax.set_ylim(0, 255)
    ax.set_title("RGB means during exposure search")
    ax.grid(True)
    ax.legend()
    fig.tight_layout()
    fig.savefig(path, dpi=300)
    if show:
        plt.show()
    plt.close(fig)

def save_histogram_figure(
    path: Path,
    roi: np.ndarray,
    rules: dict[str, ChannelRule],
    show: bool,
) -> None:
    b_values = roi[:, :, 0].ravel()
    g_values = roi[:, :, 1].ravel()
    r_values = roi[:, :, 2].ravel()

    bins = np.arange(257) - 0.5
    fig, ax = plt.subplots()
    ax.hist(r_values, bins=bins, histtype="step", label="R")
    ax.hist(g_values, bins=bins, histtype="step", label="G")
    ax.hist(b_values, bins=bins, histtype="step", label="B")

    # Draw global/common thresholds only once when identical across channels;
    # otherwise annotate channel-specific thresholds in the legend text.
    lows = {rules[c].low for c in ("r", "g", "b")}
    highs = {rules[c].high for c in ("r", "g", "b")}
    if len(lows) == 1:
        ax.axvline(next(iter(lows)), linestyle="--", label="Low")
    if len(highs) == 1:
        ax.axvline(next(iter(highs)), linestyle="--", label="High")

    ax.set_xlim(-0.5, 255.5)
    ax.set_xlabel("8-bit code value")
    ax.set_ylabel("Pixel count")
    ax.set_title("Final ROI RGB histograms")
    ax.legend()
    fig.tight_layout()
    fig.savefig(path, dpi=300)
    if show:
        plt.show()
    plt.close(fig)


def format_rule_line(name: str, rule: ChannelRule) -> str:
    return (
        f"{name}: low<={rule.low}, low-max={rule.low_max}, "
        f"ignore-low={rule.ignore_low}; "
        f"high>={rule.high}, high-max={rule.high_max}, "
        f"ignore-high={rule.ignore_high}"
    )


def write_log(
    path: Path,
    *,
    args: argparse.Namespace,
    device: str,
    selected_capture: CaptureMode,
    actual_mode: CaptureMode,
    capture_warning: str | None,
    roi_description: str,
    bounds: tuple[int, int, int, int],
    rules: dict[str, ChannelRule],
    exposure_info: ControlInfo,
    auto_exposure_name: str | None,
    auto_exposure_manual_value: int | None,
    auto_exposure_seed_value: int | None,
    exposure_seed_source: str,
    exposure_seed_requested_ms: float | None,
    exposure_seed_control: int,
    exposure_seed_settle_time_s: float,
    exposure_seed_settle_frames: int,
    dynamic_name: str | None,
    ct_name: str | None,
    ct_value: int | None,
    gain_name: str | None,
    gain_value: int | None,
    result: SearchResult,
    measurements: list[Measurement],
    run_dir: Path,
    roi_json_present: bool,
) -> None:
    target_text = "max" if args.target == "max" else f"{float(args.target):.6f}"
    lines = [
        "USB/UVC auto exposure calibration",
        "=================================",
        f"Version: {VERSION}",
        f"Date/time: {datetime.now().isoformat(timespec='seconds')}",
        f"Device: {device}",
        f"Run directory: {run_dir}",
        *(
            [f"Name: {args.name}"]
            if args.name is not None
            else []
        ),
        f"Capture requested: {selected_capture.label}",
        f"Capture actual: {actual_mode.label}",
        f"Capture warning: {capture_warning}",
        f"ROI: {roi_description}",
        f"ROI bounds: x={bounds[0]}, y={bounds[1]}, w={bounds[2]}, h={bounds[3]}",
        f"ROI pixels: {bounds[2] * bounds[3]}",
        f"roi.json present: {roi_json_present}",
        "roi.json support: placeholder; centered ROI used",
        f"Target: {target_text}",
        f"Exposure control: {exposure_info.name}",
        (
            f"Exposure control range: min={exposure_info.minimum}, "
            f"max={exposure_info.maximum}, step={exposure_info.step}, "
            f"default={exposure_info.default}"
        ),
        f"Exposure unit: {EXPOSURE_ABSOLUTE_MS} ms/control unit",
        f"Auto exposure control: {auto_exposure_name}",
        f"Manual exposure menu value: {auto_exposure_manual_value}",
        f"AE seed menu value: {auto_exposure_seed_value}",
        f"Exposure seed source: {exposure_seed_source}",
        f"Exposure seed requested: {exposure_seed_requested_ms} ms",
        f"Exposure seed control: {exposure_seed_control}",
        f"Exposure seed actual: {exposure_seed_control * EXPOSURE_ABSOLUTE_MS:.6f} ms",
        (
            "User seed safety warning: "
            + str(
                user_seed_safety_warning(
                    next(m for m in measurements if m.phase == "start"),
                    exposure_seed_requested_ms is not None,
                )
            )
        ),
        f"Exposure seed settling time: {exposure_seed_settle_time_s:.6f} s",
        f"Exposure seed settling frames: {exposure_seed_settle_frames}",
        f"Dynamic framerate control enabled: {dynamic_name}",
        f"CT control: {ct_name}",
        f"Fixed CT: {ct_value}",
        f"Gain control: {gain_name}",
        f"Fixed gain: {gain_value}",
        f"Settling minimum time: {args.settle} s",
        f"Settling minimum frames: {args.settle_min_frames}",
        f"Preview: {args.preview}",
        format_rule_line("R", rules["r"]),
        format_rule_line("G", rules["g"]),
        format_rule_line("B", rules["b"]),
        "",
        f"Status: {result.status}",
        f"Decision eval: {format_decision_eval(result.verification)}",
        f"Known safe minimum control: {result.safe_min_control}",
        f"Known safe maximum control: {result.safe_max_control}",
        f"Selected exposure: {result.selected.exposure_ms:.6f} ms",
        f"Selected control value: {result.selected.control_value}",
        f"Verification RGB mean: {result.verification.rgb_mean:.10f}",
        f"Verification low exceeded: {result.verification.low_exceeded}",
        f"Verification high exceeded: {result.verification.high_exceeded}",
        f"Verification low ignored: {result.verification.low_ignored}",
        f"Verification high ignored: {result.verification.high_ignored}",
        f"Verification low blocking: {result.verification.low_blocking}",
        f"Verification high blocking: {result.verification.high_blocking}",
        f"Verification accepted: {result.verification.accepted}",
        "",
        "Verification channel statistics",
        "-------------------------------",
    ]

    for name, ch in (("R", result.verification.r), ("G", result.verification.g), ("B", result.verification.b)):
        lines.extend([
            f"{name} mean: {ch.mean:.10f}",
            f"{name} low: {ch.low_count} px ({ch.low_pct:.10f} %)",
            f"{name} high: {ch.high_count} px ({ch.high_pct:.10f} %)",
            f"{name}=0: {ch.zero_count} px ({ch.zero_pct:.10f} %)",
            f"{name}=255: {ch.full_count} px ({ch.full_pct:.10f} %)",
        ])

    lines.extend([
        f"RGB=(0,0,0): {result.verification.exact_black_count} px "
        f"({result.verification.exact_black_pct:.10f} %)",
        f"RGB=(255,255,255): {result.verification.exact_white_count} px "
        f"({result.verification.exact_white_pct:.10f} %)",
        "",
        f"Evaluations including verification: {len(measurements)}",
    ])

    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def save_result_images(image_path, roi_path, frame, roi, args, measurement):
    """Export the final verified pixels with only supported USB camera metadata."""
    node = Path(args.device).resolve().name
    model = None
    if re.fullmatch(r'video\d+', node):
        try:
            model = (Path('/sys/class/video4linux') / node / 'name').read_text(encoding='utf-8').strip()
        except (OSError, UnicodeError):
            pass
    photo = capture_metadata(software=f'{PROGRAM_NAME} {VERSION}',
                             acquired_at=measurement.frame_received_at, camera={'model': model},
                             session_id=image_path.parent.name, number=measurement.evaluation)
    artist, copyright = resolve_attribution(args.artist, args.copyright,
                                            legacy_copyright=args.legacy_copyright)
    for path, pixels in ((image_path, frame), (roi_path, roi)):
        payload = encode_image(pixels, 'png', 90, artist, metadata=photo, copyright=copyright)
        atomic_bytes(path, payload)


def main() -> int:
    args = parse_args()
    if args.debug:
        print("Backend:", "DirectShow" if sys.platform == "win32" else "V4L2")
    cap: cv2.VideoCapture | None = None

    try:
        if args.min_fps <= 0:
            raise ValueError("--min-fps must be positive.")
        if args.settle < 0:
            raise ValueError("--settle must be >= 0.")
        if args.settle_min_frames < 1:
            raise ValueError("--settle-min-frames must be >= 1.")
        if args.low < 0 or args.low > 255:
            raise ValueError("--low must be in 0...255.")
        if args.high < 0 or args.high > 255:
            raise ValueError("--high must be in 0...255.")
        if args.low >= args.high:
            raise ValueError("--low must be < --high.")
        if args.low_max < 0 or args.high_max < 0:
            raise ValueError("--low-max and --high-max must be >= 0.")
        if args.exposure is not None and (
            not math.isfinite(args.exposure) or args.exposure <= 0
        ):
            raise ValueError("--exposure must be a finite positive value in ms.")
        validate_run_name(args.name)

        rules = build_rules(args)

        output_dir = args.output_dir.expanduser().resolve()
        output_dir.mkdir(parents=True, exist_ok=True)

        controls = parse_controls(args.device)
        exposure_info = find_control(controls, EXPOSURE_CONTROL_CANDIDATES)
        if exposure_info is None:
            raise RuntimeError(
                "Camera does not expose V4L2 exposure_time_absolute."
            )
        if (
            exposure_info.minimum is None
            or exposure_info.maximum is None
            or exposure_info.step is None
            or exposure_info.step <= 0
        ):
            raise RuntimeError("Could not read exposure min/max/step.")

        capture_modes = parse_capture_modes(args.device)
        if args.list_capture_modes:
            print_capture_modes(capture_modes)
            return 0

        (
            requested_roi_width,
            requested_roi_height,
            roi_description,
            max_mode,
        ) = resolve_requested_roi(args)

        selected_capture, capture_warning = choose_capture_mode(
            capture_modes,
            args,
            requested_roi_width,
            requested_roi_height,
            max_mode=max_mode,
        )

        # Read the current exposure before changing automatic modes. It is a
        # fallback only; by default v0.2 obtains the search seed from camera AE.
        current_exposure = get_control(args.device, exposure_info.name)
        if current_exposure is None:
            current_exposure = exposure_info.value
        if current_exposure is None:
            current_exposure = exposure_info.default
        if current_exposure is None:
            current_exposure = exposure_info.minimum
        current_exposure = round_to_control(exposure_info, current_exposure)

        # White balance is fixed before determining the exposure seed.
        ct_info = find_control(controls, CT_CONTROL_CANDIDATES)
        auto_wb_info = find_control(controls, AUTO_WB_CANDIDATES)
        ct_name: str | None = ct_info.name if ct_info else None
        ct_value: int | None = None

        if args.ct is not None:
            if ct_info is None:
                raise RuntimeError("--ct requested but camera has no CT control.")
            validate_control_value(ct_info, args.ct, "CT")
            ct_value = args.ct
        elif ct_info is not None:
            ct_value = get_control(args.device, ct_info.name)
            if ct_value is None:
                ct_value = ct_info.value
            if ct_value is None:
                ct_value = ct_info.default

        if ct_info is not None and auto_wb_info is not None and ct_value is not None:
            set_control(args.device, auto_wb_info.name, 0)
            if get_control(args.device, auto_wb_info.name) not in (None, 0):
                raise RuntimeError("Unable to disable automatic white balance.")
            set_control(args.device, ct_info.name, ct_value)
        elif args.ct is not None:
            raise RuntimeError("Could not establish fixed CT.")

        gain_info = find_control(controls, GAIN_CONTROL_CANDIDATES)
        gain_name: str | None = gain_info.name if gain_info else None
        gain_value: int | None = None
        if args.gain is not None:
            if gain_info is None:
                raise RuntimeError("--gain requested but camera has no gain control.")
            validate_control_value(gain_info, args.gain, "Gain")
            gain_value = args.gain
            # Set the requested gain before asking camera AE for a seed. Some
            # cameras may still alter gain in their AE mode; that is checked
            # after AE settling and the requested value is restored in manual.
            set_control(args.device, gain_info.name, gain_value)
        elif gain_info is not None:
            gain_value = get_control(args.device, gain_info.name)
            if gain_value is None:
                gain_value = gain_info.value
            if gain_value is None:
                gain_value = gain_info.default

        auto_exposure_info = find_control(controls, AUTO_EXPOSURE_CANDIDATES)
        auto_exposure_name: str | None = None
        manual_value: int | None = None
        ae_seed_value: int | None = None
        if auto_exposure_info is not None:
            auto_exposure_name = auto_exposure_info.name
            manual_value = manual_exposure_value(auto_exposure_info)
            ae_seed_value = automatic_exposure_value(auto_exposure_info)

        dynamic_info = find_control(controls, DYNAMIC_FRAMERATE_CANDIDATES)
        dynamic_name: str | None = None
        if dynamic_info is not None:
            dynamic_name = dynamic_info.name
            try:
                set_control(args.device, dynamic_info.name, 1)
            except RuntimeError as exc:
                print(f"WARNING: Could not enable {dynamic_info.name}: {exc}")
                dynamic_name = None

        exposure_seed_requested_ms: float | None = args.exposure
        exposure_seed_settle_time_s = 0.0
        exposure_seed_settle_frames = 0

        if args.exposure is not None:
            # Explicit user seed: skip the camera AE seed stage completely.
            exposure_seed_control = exposure_ms_to_control(
                exposure_info, args.exposure
            )
            exposure_seed_source = "user override"

            if auto_exposure_info is not None and manual_value is not None:
                set_control(args.device, auto_exposure_info.name, manual_value)
                readback = get_control(args.device, auto_exposure_info.name)
                if readback not in (None, manual_value):
                    raise RuntimeError(
                        f"Unable to set {auto_exposure_info.name} to Manual Mode."
                    )

            controls = parse_controls(args.device)
            exposure_info = find_control(controls, EXPOSURE_CONTROL_CANDIDATES)
            assert exposure_info is not None
            if exposure_info.inactive:
                raise RuntimeError(
                    f"{exposure_info.name} remains inactive in manual exposure mode."
                )

            if gain_info is not None and gain_value is not None:
                set_control(args.device, gain_info.name, gain_value)
            set_control(args.device, exposure_info.name, exposure_seed_control)

            cap = open_capture(args.device, selected_capture)
            for _ in range(3):
                read_frame(cap)

        elif auto_exposure_info is not None and ae_seed_value is not None:
            # Default: let the camera's own AE produce a starting exposure.
            set_control(args.device, auto_exposure_info.name, ae_seed_value)
            ae_readback = get_control(args.device, auto_exposure_info.name)
            if ae_readback not in (None, ae_seed_value):
                raise RuntimeError(
                    f"Unable to set {auto_exposure_info.name} to AE seed mode."
                )

            cap = open_capture(args.device, selected_capture)
            for _ in range(3):
                read_frame(cap)

            # ROI is not resolved yet, so drain frames directly here. The same
            # time/frame minima as normal settling are used.
            ae_start = time.perf_counter()
            ae_frames = 0
            while True:
                read_frame(cap)
                ae_frames += 1
                elapsed = time.perf_counter() - ae_start
                if elapsed >= args.settle and ae_frames >= args.settle_min_frames:
                    break
            exposure_seed_settle_time_s = time.perf_counter() - ae_start
            exposure_seed_settle_frames = ae_frames

            exposure_seed_control = get_control(args.device, exposure_info.name)
            if exposure_seed_control is None:
                exposure_seed_control = current_exposure
            exposure_seed_control = round_to_control(
                exposure_info, exposure_seed_control
            )
            exposure_seed_source = "camera AE"

            if gain_info is not None:
                ae_gain = get_control(args.device, gain_info.name)
                if args.gain is None and ae_gain is not None:
                    gain_value = ae_gain
                elif (
                    args.gain is not None
                    and ae_gain is not None
                    and ae_gain != args.gain
                ):
                    print(
                        f"WARNING: AE changed gain from requested {args.gain} "
                        f"to {ae_gain}; restoring {args.gain} for the search."
                    )

            set_control(args.device, auto_exposure_info.name, manual_value)
            manual_readback = get_control(args.device, auto_exposure_info.name)
            if manual_readback not in (None, manual_value):
                raise RuntimeError(
                    f"Unable to set {auto_exposure_info.name} to Manual Mode."
                )

            controls = parse_controls(args.device)
            exposure_info = find_control(controls, EXPOSURE_CONTROL_CANDIDATES)
            assert exposure_info is not None
            if exposure_info.inactive:
                raise RuntimeError(
                    f"{exposure_info.name} remains inactive in manual exposure mode."
                )

            if gain_info is not None and gain_value is not None:
                set_control(args.device, gain_info.name, gain_value)
            set_control(args.device, exposure_info.name, exposure_seed_control)

        else:
            # Generic fallback for cameras that have a writable exposure but no
            # discoverable automatic exposure mode.
            exposure_seed_control = current_exposure
            exposure_seed_source = "current camera value (AE unavailable)"

            if auto_exposure_info is not None and manual_value is not None:
                set_control(args.device, auto_exposure_info.name, manual_value)
            controls = parse_controls(args.device)
            exposure_info = find_control(controls, EXPOSURE_CONTROL_CANDIDATES)
            assert exposure_info is not None
            if exposure_info.inactive:
                raise RuntimeError(
                    f"{exposure_info.name} remains inactive in manual exposure mode."
                )
            if gain_info is not None and gain_value is not None:
                set_control(args.device, gain_info.name, gain_value)
            set_control(args.device, exposure_info.name, exposure_seed_control)

            cap = open_capture(args.device, selected_capture)
            for _ in range(3):
                read_frame(cap)

        actual_mode = actual_capture_mode(cap)

        if (
            actual_mode.width != selected_capture.width
            or actual_mode.height != selected_capture.height
            or actual_mode.fourcc != selected_capture.fourcc
        ):
            raise RuntimeError(
                "Camera/OpenCV did not accept selected capture mode. "
                f"Requested: {selected_capture.label}; actual: {actual_mode.label}"
            )

        if max_mode:
            roi_width = actual_mode.width
            roi_height = actual_mode.height
            roi_description = f"MAX full frame {roi_width}x{roi_height}"
        else:
            assert requested_roi_width is not None
            assert requested_roi_height is not None
            roi_width = requested_roi_width
            roi_height = requested_roi_height

        bounds = centered_roi_bounds(
            actual_mode.width,
            actual_mode.height,
            roi_width,
            roi_height,
        )
        roi_pixels = roi_width * roi_height

        if args.preview:
            init_preview_window(roi_width, roi_height)

        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        if args.name is not None:
            stamp = f"{stamp}-{args.name}"
        run_dir = create_run_directory(output_dir, stamp)
        csv_path = run_dir / f"{args.prefix}-data.csv"
        log_path = run_dir / f"{args.prefix}.log"
        iter_fig_path = run_dir / f"{args.prefix}-iter.png"
        rgb_fig_path = run_dir / f"{args.prefix}-rgb.png"
        hist_fig_path = run_dir / f"{args.prefix}-hist.png"
        image_path = run_dir / f"{args.prefix}-img.png"
        roi_path = run_dir / f"{args.prefix}-roi.png"

        roi_json_path = Path.cwd() / ROI_JSON_NAME
        roi_json_present = roi_json_path.exists()

        target_text = "max" if args.target == "max" else f"{float(args.target):g}"
        exp_min_ms = exposure_info.minimum * EXPOSURE_ABSOLUTE_MS
        exp_max_ms = exposure_info.maximum * EXPOSURE_ABSOLUTE_MS
        exp_step_ms = exposure_info.step * EXPOSURE_ABSOLUTE_MS

        print("USB/UVC auto exposure calibration")
        print("=================================")
        print(f"Version:       {VERSION}")
        print(f"Device:        {args.device}")
        print(f"Capture:       {actual_mode.label}")
        print(f"ROI:           {roi_description} ({roi_pixels} pixels)")
        print(
            f"Exposure:      {exp_min_ms:.1f}...{exp_max_ms:.1f} ms, "
            f"step={exp_step_ms:.1f} ms"
        )
        print(f"Target:        {target_text}")
        print(
            f"Seed:          {exposure_seed_control * EXPOSURE_ABSOLUTE_MS:.1f} ms "
            f"({exposure_seed_source})"
        )
        if exposure_seed_requested_ms is not None:
            print(f"Seed request:  {exposure_seed_requested_ms:g} ms")
        print(f"CT:            {ct_value if ct_value is not None else 'not fixed/unavailable'}")
        print(f"Gain:          {gain_value if gain_value is not None else 'unavailable'}")
        print(
            f"AE:            manual"
            + (f" via {auto_exposure_name}={manual_value}" if auto_exposure_name else "")
        )
        print(
            f"Dynamic FPS:   {'enabled via ' + dynamic_name if dynamic_name else 'not available/not changed'}"
        )
        print(f"Preview:       {'ROI window' if args.preview else 'off'}")
        print(f"Output dir:    {run_dir}")
        if capture_warning:
            print(f"WARNING:       {capture_warning}")
        if roi_json_present:
            print(
                "roi.json:      found, but support is a placeholder in this "
                "version; centered ROI is used"
            )
        else:
            print("roi.json:      not found; centered ROI is used")
        print(format_rule_line("R", rules["r"]))
        print(format_rule_line("G", rules["g"]))
        print(format_rule_line("B", rules["b"]))
        print()
        print("Eval  Phase        Exposure    RGB mean       R       G       B  Low  High  Status")
        print("----  ------------ ----------- --------- ------- ------- ------- ---- ----- ---------")

        measurements: list[Measurement] = []
        cache: dict[int, Measurement] = {}
        evaluation_counter = 0

        def evaluate(
            control: int,
            phase: str,
            *,
            reuse: bool = True,
            set_control_first: bool = True,
        ) -> Measurement:
            nonlocal evaluation_counter
            if reuse and control in cache:
                return cache[control]

            validate_control_value(exposure_info, control, "Exposure control")
            if set_control_first:
                control_time = set_control(args.device, exposure_info.name, control)
            else:
                control_time = 0.0
            readback = get_control(args.device, exposure_info.name)
            if readback is not None and readback != control:
                raise RuntimeError(
                    f"Exposure readback {readback} differs from requested {control}."
                )

            exposure_ms = control * EXPOSURE_ABSOLUTE_MS
            settle_time, settle_frames = settle_camera(
                cap,
                args.settle,
                args.settle_min_frames,
                preview=args.preview,
                bounds=bounds,
                exposure_ms=exposure_ms,
                target=args.target,
            )

            measure_start = time.perf_counter()
            frame = read_frame(cap)
            received_at = datetime.now().astimezone().isoformat(timespec='microseconds')
            roi = extract_roi(frame, bounds)
            (
                r,
                g,
                b,
                rgb_mean,
                low_any_count,
                low_any_pct,
                high_any_count,
                high_any_pct,
                exact_black_count,
                exact_black_pct,
                exact_white_count,
                exact_white_pct,
                low_exceeded,
                high_exceeded,
                low_blocking,
                high_blocking,
                low_ignored,
                high_ignored,
                accepted,
            ) = analyze_roi(roi, rules)
            measure_time = time.perf_counter() - measure_start

            evaluation_counter += 1
            measurement = Measurement(
                evaluation=evaluation_counter,
                phase=phase,
                control_value=control,
                exposure_ms=exposure_ms,
                r=r,
                g=g,
                b=b,
                rgb_mean=rgb_mean,
                low_any_count=low_any_count,
                low_any_pct=low_any_pct,
                high_any_count=high_any_count,
                high_any_pct=high_any_pct,
                exact_black_count=exact_black_count,
                exact_black_pct=exact_black_pct,
                exact_white_count=exact_white_count,
                exact_white_pct=exact_white_pct,
                low_exceeded=low_exceeded,
                high_exceeded=high_exceeded,
                low_blocking=low_blocking,
                high_blocking=high_blocking,
                low_ignored=low_ignored,
                high_ignored=high_ignored,
                accepted=accepted,
                settle_time_s=settle_time,
                settle_frames=settle_frames,
                measure_time_s=measure_time,
                control_time_s=control_time,
                frame=frame.copy(),
                frame_received_at=received_at,
            )
            measurements.append(measurement)
            if reuse:
                cache[control] = measurement
            print_measurement(measurement, args.verbose)

            if args.preview:
                show_preview(
                    frame,
                    bounds,
                    exposure_ms=exposure_ms,
                    status="measured",
                    target=args.target,
                    rgb_mean=rgb_mean,
                    r_mean=r.mean,
                    g_mean=g.mean,
                    b_mean=b.mean,
                    low_exceeded=low_exceeded,
                    high_exceeded=high_exceeded,
                )

            return measurement

        def low_pass(m: Measurement) -> bool:
            for name, stats in (("r", m.r), ("g", m.g), ("b", m.b)):
                if not rules[name].ignore_low and stats.low_exceeded:
                    return False
            return True

        def high_pass(m: Measurement) -> bool:
            for name, stats in (("r", m.r), ("g", m.g), ("b", m.b)):
                if not rules[name].ignore_high and stats.high_exceeded:
                    return False
            return True

        def all_low_ignored() -> bool:
            return all(rules[c].ignore_low for c in ("r", "g", "b"))

        def all_high_ignored() -> bool:
            return all(rules[c].ignore_high for c in ("r", "g", "b"))

        min_idx = 0
        max_idx = max_control_index(exposure_info)
        start_idx = max(min_idx, min(max_idx, control_index(exposure_info, exposure_seed_control)))

        # Evaluate the selected seed first. Normal searches are directional
        # from this point; the whole hardware exposure range is deliberately
        # NOT scanned in advance.
        start_measurement = evaluate(
            control_value(exposure_info, start_idx),
            "start",
            set_control_first=False,
        )
        seed_warning = user_seed_safety_warning(
            start_measurement, exposure_seed_requested_ms is not None
        )
        if seed_warning is not None:
            print(f"  {seed_warning}")

        def target_bracketed(a: Measurement, b: Measurement, target: float) -> bool:
            if not (a.accepted and b.accepted):
                return False
            da = a.rgb_mean - target
            db = b.rgb_mean - target
            return da == 0.0 or db == 0.0 or (da < 0.0 < db) or (db < 0.0 < da)

        def known_safe_controls() -> tuple[int | None, int | None]:
            safe = [m.control_value for m in cache.values() if m.accepted]
            if not safe:
                return None, None
            return min(safe), max(safe)

        def refine_target(
            a_idx: int,
            b_idx: int,
            target: float,
        ) -> None:
            """Refine a safe target bracket to adjacent native control steps."""
            lo = min(a_idx, b_idx)
            hi = max(a_idx, b_idx)
            m_lo = evaluate(control_value(exposure_info, lo), "target")
            m_hi = evaluate(control_value(exposure_info, hi), "target")

            while hi - lo > 1:
                mid = (lo + hi) // 2
                m_mid = evaluate(control_value(exposure_info, mid), "target")

                # Exposure/RGB response is expected to be monotonic over the
                # local bracket. Safety is still checked at every point.
                if not m_mid.accepted:
                    if m_mid.high_blocking:
                        hi = mid
                        m_hi = m_mid
                    elif m_mid.low_blocking:
                        lo = mid
                        m_lo = m_mid
                    elif m_mid.rgb_mean >= target:
                        hi = mid
                        m_hi = m_mid
                    else:
                        lo = mid
                        m_lo = m_mid
                    continue

                if m_mid.rgb_mean < target:
                    lo = mid
                    m_lo = m_mid
                else:
                    hi = mid
                    m_hi = m_mid

            # One native-step neighbor outside each side is useful against
            # frame noise and costs at most two extra measurements.
            for idx in range(max(min_idx, lo - 1), min(max_idx, hi + 1) + 1):
                evaluate(control_value(exposure_info, idx), "target-final")

        def refine_target_or_safety(
            safe_idx: int,
            rejected_idx: int,
            target: float,
        ) -> tuple[str, int, int | None]:
            """Refine toward a rejected point until target or safety wins.

            ``safe_idx`` must be accepted and ``rejected_idx`` rejected. The
            interval is searched from the safe side. If an accepted point
            crosses the RGB target, return ``("target", a_idx, b_idx)`` with
            two accepted points bracketing the target. If the rejected side is
            reached first, return ``("safety", boundary_safe_idx, None)``.

            This avoids refining an entire safety boundary before we know that
            the boundary actually prevents the requested RGB target.
            """
            m_safe = evaluate(control_value(exposure_info, safe_idx), "target")
            m_rejected = evaluate(
                control_value(exposure_info, rejected_idx), "target-search"
            )
            if not m_safe.accepted:
                raise RuntimeError("Internal error: target/safety anchor is not safe")
            if m_rejected.accepted:
                raise RuntimeError("Internal error: target/safety limit is not rejected")

            anchor_idx = safe_idx
            anchor = m_safe
            limit_idx = rejected_idx

            while abs(limit_idx - anchor_idx) > 1:
                mid = (anchor_idx + limit_idx) // 2
                m_mid = evaluate(control_value(exposure_info, mid), "target")

                if m_mid.accepted:
                    if target_bracketed(anchor, m_mid, target):
                        return "target", anchor_idx, mid
                    anchor_idx = mid
                    anchor = m_mid
                else:
                    limit_idx = mid

            return "safety", anchor_idx, None

        def refine_safety_boundary(
            accepted_idx: int,
            rejected_idx: int,
        ) -> int:
            """Return the safe native-step boundary between accepted/rejected."""
            if accepted_idx == rejected_idx:
                return accepted_idx

            if accepted_idx < rejected_idx:
                # Upward search: largest accepted exposure.
                lo = accepted_idx
                hi = rejected_idx
                while hi - lo > 1:
                    mid = (lo + hi) // 2
                    m_mid = evaluate(control_value(exposure_info, mid), "safety")
                    if m_mid.accepted:
                        lo = mid
                    else:
                        hi = mid
                return lo

            # Downward search: smallest accepted exposure.
            lo = rejected_idx
            hi = accepted_idx
            while hi - lo > 1:
                mid = (lo + hi) // 2
                m_mid = evaluate(control_value(exposure_info, mid), "safety")
                if m_mid.accepted:
                    hi = mid
                else:
                    lo = mid
            return hi

        def violation_score(m: Measurement) -> int:
            score = 0
            for name, stats in (("r", m.r), ("g", m.g), ("b", m.b)):
                rule = rules[name]
                if not rule.ignore_low:
                    score += max(0, stats.low_count - rule.low_max)
                if not rule.ignore_high:
                    score += max(0, stats.high_count - rule.high_max)
            return score

        selected: Measurement
        status: str

        if args.target == "max":
            # Maximum-safe mode searches upward. If an explicit or camera seed
            # is already too bright, first recover a safe point below it; this
            # is only a robustness fallback, not the normal search direction.
            current_idx = start_idx
            current = start_measurement
            last_safe_idx: int | None = current_idx if current.accepted else None
            rejected_above_idx: int | None = None

            if not current.accepted and current.high_blocking:
                lo = min_idx
                hi = current_idx
                m_lo = evaluate(control_value(exposure_info, lo), "max-recover")
                if m_lo.accepted:
                    # Find the largest accepted point below the rejected seed.
                    last_safe_idx = refine_safety_boundary(lo, hi)
                    current_idx = last_safe_idx
                    current = evaluate(
                        control_value(exposure_info, current_idx), "max-start"
                    )
                    rejected_above_idx = start_idx
                else:
                    # No known safe point below the seed. Continue with the
                    # measured set; a safe point may still appear upward only
                    # in unusual low/high-rule combinations.
                    current_idx = start_idx
                    current = start_measurement

            # If the seed is too dark, move upward until the safe interval is
            # entered. Once safe, continue upward looking for the high boundary.
            step = max(1, max(1, current_idx - min_idx) // 2)
            while current_idx < max_idx and rejected_above_idx is None:
                next_idx = min(max_idx, current_idx + step)
                if next_idx == current_idx:
                    break
                m_next = evaluate(control_value(exposure_info, next_idx), "max-search")

                if m_next.accepted:
                    last_safe_idx = next_idx
                    current_idx = next_idx
                    current = m_next
                    step = max(1, step * 2)
                    if current_idx == max_idx:
                        break
                    continue

                if last_safe_idx is not None:
                    rejected_above_idx = next_idx
                    break

                # Still below the low boundary: keep moving upward. If the
                # high condition is already exceeded too, there is no safe
                # interval along this path.
                if m_next.high_blocking and not m_next.low_blocking:
                    rejected_above_idx = next_idx
                    break

                current_idx = next_idx
                current = m_next
                step = max(1, step * 2)

            if last_safe_idx is not None:
                if rejected_above_idx is not None:
                    boundary_idx = refine_safety_boundary(
                        last_safe_idx, rejected_above_idx
                    )
                    selected = evaluate(
                        control_value(exposure_info, boundary_idx), "target-max"
                    )
                else:
                    selected = evaluate(
                        control_value(exposure_info, last_safe_idx), "target-max"
                    )
                status = "OK"
            else:
                candidates = list(cache.values())
                selected = min(
                    candidates,
                    key=lambda m: (violation_score(m), -m.control_value),
                )
                status = "NO SAFE EXPOSURE"

        else:
            target = float(args.target)

            # Keep target direction separate from a possible safety-recovery
            # direction. If a rejected seed lies on the same side as the target
            # (for example high clipping while RGB mean is still below target),
            # we must recover to the nearest safe boundary and stop there rather
            # than continuing away from the boundary.
            if start_measurement.rgb_mean < target:
                target_direction = +1
            elif start_measurement.rgb_mean > target:
                target_direction = -1
            else:
                target_direction = 0

            if start_measurement.low_blocking and not start_measurement.high_blocking:
                direction = +1
            elif start_measurement.high_blocking and not start_measurement.low_blocking:
                direction = -1
            else:
                direction = target_direction

            if direction == 0 and start_measurement.accepted:
                selected = start_measurement
                status = "OK"
            else:
                prev_idx = start_idx
                prev = start_measurement
                bracket: tuple[int, int] | None = None
                safety_boundary_idx: int | None = None
                target_outside_status: str | None = None

                # If the seed is outside the safe range, move conservatively
                # toward the safe interval first. A proportional estimate from a
                # nearly black or clipped seed is not meaningful and can jump
                # straight to a hardware endpoint. Once a safe point is reached,
                # the normal proportional target estimate is used below.
                if start_measurement.low_blocking:
                    estimated_control = round_to_control(
                        exposure_info,
                        start_measurement.control_value * 2.0,
                    )
                    est_idx = control_index(exposure_info, estimated_control)
                elif start_measurement.high_blocking:
                    estimated_control = round_to_control(
                        exposure_info,
                        start_measurement.control_value / 2.0,
                    )
                    est_idx = control_index(exposure_info, estimated_control)
                elif start_measurement.rgb_mean > 0.0:
                    estimated_control = round_to_control(
                        exposure_info,
                        start_measurement.control_value
                        * target / start_measurement.rgb_mean,
                    )
                    est_idx = control_index(exposure_info, estimated_control)
                else:
                    est_idx = start_idx + direction

                if direction > 0:
                    est_idx = max(start_idx + 1, est_idx)
                    est_idx = min(max_idx, est_idx)
                else:
                    est_idx = min(start_idx - 1, est_idx)
                    est_idx = max(min_idx, est_idx)

                # Distance used for geometric continuation if the proportional
                # estimate does not yet bracket the target or a safety limit.
                step = max(1, abs(est_idx - start_idx))

                while True:
                    if prev_idx == (max_idx if direction > 0 else min_idx):
                        break

                    next_idx = est_idx if est_idx != prev_idx else prev_idx + direction
                    next_idx = max(min_idx, min(max_idx, next_idx))
                    if next_idx == prev_idx:
                        break

                    phase = "target-est" if prev_idx == start_idx else "target-search"
                    m_next = evaluate(control_value(exposure_info, next_idx), phase)

                    if target_bracketed(prev, m_next, target):
                        bracket = (prev_idx, next_idx)
                        break

                    # A rejected point reached from a safe point does not
                    # automatically mean that the numeric target is outside the
                    # safe range. The rejected point may simply overshoot both
                    # the target and a safety boundary. Search the interval from
                    # the safe side toward the rejected side and stop at whichever
                    # comes first: a safe target bracket or the native-step safety
                    # boundary.
                    if prev.accepted and not m_next.accepted:
                        outcome, a_idx, b_idx = refine_target_or_safety(
                            prev_idx, next_idx, target
                        )
                        if outcome == "target":
                            assert b_idx is not None
                            bracket = (a_idx, b_idx)
                        else:
                            safety_boundary_idx = a_idx
                            target_outside_status = (
                                "TARGET ABOVE SAFE RANGE"
                                if direction > 0 else "TARGET BELOW SAFE RANGE"
                            )
                        break

                    # When a rejected search point first enters the safe interval,
                    # do not refine that safety boundary pre-emptively. Use the
                    # newly safe point as the new target-search anchor and head
                    # directly toward the RGB target. If a blocking boundary is
                    # encountered before the target, the branch above will refine
                    # only that boundary. This avoids unnecessary full safety-
                    # boundary searches during normal target calibration.
                    if not prev.accepted and m_next.accepted:
                        if m_next.rgb_mean == target:
                            bracket = (next_idx, next_idx)
                            break

                        direction = +1 if m_next.rgb_mean < target else -1
                        prev_idx = next_idx
                        prev = m_next

                        if m_next.rgb_mean > 0.0:
                            estimated_control = round_to_control(
                                exposure_info,
                                m_next.control_value * target / m_next.rgb_mean,
                            )
                            est_idx = control_index(exposure_info, estimated_control)
                        else:
                            est_idx = next_idx + direction

                        if direction > 0:
                            est_idx = max(next_idx + 1, est_idx)
                            est_idx = min(max_idx, est_idx)
                        else:
                            est_idx = min(next_idx - 1, est_idx)
                            est_idx = max(min_idx, est_idx)

                        step = max(1, abs(est_idx - next_idx))
                        continue
                    elif not prev.accepted and not m_next.accepted:
                        # If we crossed from low rejection directly to high
                        # rejection (or vice versa) without any accepted point,
                        # no safe exposure exists on the traversed interval.
                        if (
                            (prev.low_blocking and m_next.high_blocking)
                            or (prev.high_blocking and m_next.low_blocking)
                        ):
                            break
                        prev_idx = next_idx
                        prev = m_next
                    else:
                        # Both points are safe but target was not crossed.
                        prev_idx = next_idx
                        prev = m_next

                    if prev_idx == (max_idx if direction > 0 else min_idx):
                        break

                    # Continue geometrically in the same direction only.
                    step = max(1, step * 2)
                    est_idx = prev_idx + direction * step
                    est_idx = max(min_idx, min(max_idx, est_idx))

                if bracket is not None:
                    refine_target(bracket[0], bracket[1], target)
                    candidates = [m for m in cache.values() if m.accepted]
                    selected = min(
                        candidates,
                        key=lambda m: (abs(m.rgb_mean - target), m.control_value),
                    )
                    status = "OK"
                elif safety_boundary_idx is not None:
                    evaluate(
                        control_value(exposure_info, safety_boundary_idx),
                        "target-boundary",
                    )
                    candidates = [m for m in cache.values() if m.accepted]
                    if candidates:
                        selected = min(
                            candidates,
                            key=lambda m: (
                                abs(m.rgb_mean - target),
                                m.control_value,
                            ),
                        )
                        status = target_outside_status or "OK"
                    else:
                        selected = min(
                            cache.values(),
                            key=lambda m: (
                                violation_score(m),
                                abs(m.rgb_mean - target),
                                m.control_value,
                            ),
                        )
                        status = "NO SAFE EXPOSURE"
                else:
                    # Hardware endpoint reached, or no safe bracket was found.
                    candidates = [m for m in cache.values() if m.accepted]
                    if candidates:
                        selected = min(
                            candidates,
                            key=lambda m: (
                                abs(m.rgb_mean - target),
                                m.control_value,
                            ),
                        )
                        if direction > 0 and selected.rgb_mean < target:
                            status = "TARGET ABOVE HARDWARE RANGE"
                        elif direction < 0 and selected.rgb_mean > target:
                            status = "TARGET BELOW HARDWARE RANGE"
                        else:
                            status = "OK"
                    else:
                        selected = min(
                            cache.values(),
                            key=lambda m: (
                                violation_score(m),
                                abs(m.rgb_mean - target),
                                m.control_value,
                            ),
                        )
                        status = "NO SAFE EXPOSURE"

        # Final verification is authoritative. It is deliberately not taken
        # from the search cache, because frame-to-frame variation can make a
        # native-step boundary point alternate between accepted and rejected.
        #
        # If verification rejects the selected exposure only because of a high
        # condition, move downward one native step at a time. If it rejects
        # only because of a low condition, move upward one native step at a
        # time. Stop at the first newly verified safe exposure. This keeps the
        # final returned setting consistent with the acceptance rules instead
        # of trusting an earlier search frame at the same control value.
        verification_idx = control_index(exposure_info, selected.control_value)
        verification = evaluate(selected.control_value, "verify", reuse=False)
        cache[verification.control_value] = verification

        while not verification.accepted:
            if verification.high_blocking and not verification.low_blocking:
                next_idx = verification_idx - 1
                phase = "verify-high"
            elif verification.low_blocking and not verification.high_blocking:
                next_idx = verification_idx + 1
                phase = "verify-low"
            else:
                # Simultaneous blocking low and high conditions do not define
                # a safe monotonic correction direction. Do not guess.
                status = "NO SAFE EXPOSURE"
                break

            if next_idx < min_idx or next_idx > max_idx:
                status = "NO SAFE EXPOSURE"
                break

            verification_idx = next_idx
            verification = evaluate(
                control_value(exposure_info, verification_idx),
                phase,
                reuse=False,
            )
            # Replace any older cached measurement at this control value with
            # the authoritative verification result. This also prevents a
            # previously accepted but now rejected boundary frame from being
            # reported as a known-safe point.
            cache[verification.control_value] = verification

        # The last verification attempt is the actual final camera setting and
        # therefore the value reported as selected, whether it passed or not.
        selected = verification
        if not verification.accepted and status != "NO SAFE EXPOSURE":
            status = "NO SAFE EXPOSURE"

        safe_min_control, safe_max_control = known_safe_controls()

        result = SearchResult(
            selected=selected,
            verification=verification,
            status=status,
            safe_min_control=safe_min_control,
            safe_max_control=safe_max_control,
        )

        # The verification measurement already left its exposure value set in
        # the camera. Do not write the same UVC control redundantly once more.

        save_measurements_csv(csv_path, measurements)

        final_frame = verification.frame
        assert final_frame is not None
        final_roi = extract_roi(final_frame, bounds)
        save_result_images(image_path, roi_path, final_frame, final_roi, args, verification)

        if not args.no_figures:
            save_iteration_figure(iter_fig_path, measurements, selected, args.show)
            save_rgb_figure(rgb_fig_path, measurements, args.target, args.show)
            save_histogram_figure(hist_fig_path, final_roi, rules, args.show)

        write_log(
            log_path,
            args=args,
            device=args.device,
            selected_capture=selected_capture,
            actual_mode=actual_mode,
            capture_warning=capture_warning,
            roi_description=roi_description,
            bounds=bounds,
            rules=rules,
            exposure_info=exposure_info,
            auto_exposure_name=auto_exposure_name,
            auto_exposure_manual_value=manual_value,
            auto_exposure_seed_value=ae_seed_value,
            exposure_seed_source=exposure_seed_source,
            exposure_seed_requested_ms=exposure_seed_requested_ms,
            exposure_seed_control=exposure_seed_control,
            exposure_seed_settle_time_s=exposure_seed_settle_time_s,
            exposure_seed_settle_frames=exposure_seed_settle_frames,
            dynamic_name=dynamic_name,
            ct_name=ct_name,
            ct_value=ct_value,
            gain_name=gain_name,
            gain_value=gain_value,
            result=result,
            measurements=measurements,
            run_dir=run_dir,
            roi_json_present=roi_json_present,
        )

        v = verification
        print()
        print("Auto exposure result")
        print("--------------------")
        print(f"Status        : {result.status}")
        print(f"Target        : {target_text}")
        print(f"Decision eval : {format_decision_eval(v)}")
        print(f"Exposure      : {selected.exposure_ms:.1f} ms")
        print(f"Control value : {selected.control_value}")
        print(f"CT            : {ct_value if ct_value is not None else 'n/a'}")
        print(f"Gain          : {gain_value if gain_value is not None else 'n/a'}")
        print()
        print(f"R mean        : {v.r.mean:.3f}")
        print(f"G mean        : {v.g.mean:.3f}")
        print(f"B mean        : {v.b.mean:.3f}")
        print(f"RGB mean      : {v.rgb_mean:.3f}")
        print()

        for label, ch in (("R", v.r), ("G", v.g), ("B", v.b)):
            print(
                f"{label} low         : {ch.low_count} px "
                f"({ch.low_pct:.4f} %)"
            )
            print(
                f"{label} high        : {ch.high_count} px "
                f"({ch.high_pct:.4f} %)"
            )
            print(
                f"{label}=0           : {ch.zero_count} px "
                f"({ch.zero_pct:.4f} %)"
            )
            print(
                f"{label}=255         : {ch.full_count} px "
                f"({ch.full_pct:.4f} %)"
            )

        print(
            f"RGB=(0,0,0)   : {v.exact_black_count} px "
            f"({v.exact_black_pct:.4f} %)"
        )
        print(
            f"RGB=(255,255,255): {v.exact_white_count} px "
            f"({v.exact_white_pct:.4f} %)"
        )
        print(
            f"Any low       : {v.low_any_count} px "
            f"({v.low_any_pct:.4f} %)"
        )
        print(
            f"Any high      : {v.high_any_count} px "
            f"({v.high_any_pct:.4f} %)"
        )
        print()
        print(f"Low exceeded  : {'YES' if v.low_exceeded else 'NO'}")
        print(f"High exceeded : {'YES' if v.high_exceeded else 'NO'}")
        print(f"Low ignored   : {'YES' if v.low_ignored else 'NO'}")
        print(f"High ignored  : {'YES' if v.high_ignored else 'NO'}")
        print(f"Low blocking  : {'YES' if v.low_blocking else 'NO'}")
        print(f"High blocking : {'YES' if v.high_blocking else 'NO'}")
        print(f"Max exceeded  : {'YES' if v.high_exceeded else 'NO'}")
        print(f"Accepted      : {'YES' if v.accepted else 'NO'}")
        print()
        print(f"Data CSV      : {csv_path}")
        print(f"Log           : {log_path}")
        print(f"Final image   : {image_path}")
        print(f"Final ROI     : {roi_path}")
        if not args.no_figures:
            print(f"Iteration fig : {iter_fig_path}")
            print(f"RGB fig       : {rgb_fig_path}")
            print(f"Histogram fig : {hist_fig_path}")

        if result.status != "OK":
            print()
            if result.status in {
                "TARGET BELOW SAFE RANGE",
                "TARGET ABOVE SAFE RANGE",
            } and args.target != "max":
                target_value = f"{float(args.target):g}"
                direction_text = (
                    "BELOW SAFE RANGE"
                    if result.status == "TARGET BELOW SAFE RANGE"
                    else "ABOVE SAFE RANGE"
                )
                print(
                    f"WARNING: TARGET {target_value} {direction_text} "
                    f"(decision eval {v.evaluation})"
                )
            else:
                print(
                    f"WARNING: {result.status} "
                    f"(decision eval {v.evaluation})"
                )

        return 0

    except KeyboardInterrupt:
        print("\nStopped by user.", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        if args.debug:
            traceback.print_exc()
        return 1
    finally:
        if cap is not None:
            cap.release()
        if args.preview:
            try:
                cv2.destroyAllWindows()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
