#!/usr/bin/env python3
"""
campreview-usb.py

Live OpenCV/V4L2 preview for USB/UVC cameras.

The program shares the USB camera control vocabulary and capture-mode policy
used by autoexp-usb.py and awbcal-usb.py.  The user-facing camera controls are:

    -e, --exposure MS    fixed manual exposure
    -c, --ct K           fixed white-balance color temperature
    -g, --gain VALUE     fixed V4L2 gain
    -m, --mode N         centered ROI mode when roi.json is not present
        --fov            disable ROI preview completely
        --device DEV     V4L2 device

Only controls explicitly given on the command line are forced.  For example,
``-c 5600`` disables automatic white balance and fixes CT, but does not force
exposure or gain.

ROI awareness
-------------
The default ROI is the full camera field of view (FOV).  If an ROI is defined
explicitly -- for example by ``roi.json``, ``-m / --mode`` or
``--roi-width / --roi-height`` -- ROI preview is enabled and the initial view
is the ROI.  Press Space to toggle the preview window between the ROI and the
full FOV.

If ``roi.json`` exists in the current working directory, it is authoritative.
Its absolute coordinates are used when its reference image dimensions match
the actual capture dimensions; otherwise its relative ROI is mapped to the
actual capture frame.  If ``roi.json`` is absent, the normal centered ROI modes
can be selected explicitly:

0  320x240
1  640x480
2  800x600
3  1024x768
4  1280x1024
5  1920x1080
6  MAX / full frame

In FOV view an enabled ROI is outlined; in ROI view the ROI itself fills the
preview.  ``--fov`` disables ROI handling completely for the preview, even if
``roi.json`` or ROI CLI options are present.  The window is resizable and
preserves the displayed image aspect ratio.  Press Space to toggle ROI/FOV
when a distinct ROI is enabled.  Press T to toggle the text overlay on/off;
press F to toggle fullscreen; press q or Esc to quit.

Requested camera controls are written exactly as requested (subject only to the
camera's native exposure step).  The preview window opens as soon as the first
usable frame is available; control readback settling happens asynchronously
while the live preview is already running.  The overlay always follows the live
V4L2 readback.  Once explicitly requested controls have remained stable long
enough, their settled readback is also reported in the terminal.  No
camera-specific compensation is applied.

Examples
--------
    campreview-usb.py
    campreview-usb.py -m 0
    campreview-usb.py --fov
    campreview-usb.py -e 8.3 -c 5600 -g 0
    campreview-usb.py --exposure 8.3 --ct 5600 --gain 0 --mode 0

Requirements
------------
- Python 3
- numpy
- opencv-python / OpenCV Python bindings
- v4l2-ctl from v4l-utils
"""

from __future__ import annotations

# Resolve shared helpers relative to the source/payload, including symlinked commands.
from pathlib import Path as _ModulePath
import sys as _module_sys
_shared_modules = _ModulePath(__file__).resolve().parents[3] / "shared" / "usb-tools" / "camera_tests_10"
if _shared_modules.is_dir():
    _module_sys.path.insert(0, str(_shared_modules))

from camera_preview import rotate_image, transform_image, fit_image, screen_size
import argparse
import json
import math
import os
import re
import subprocess
import sys
import time
import traceback
from dataclasses import dataclass
from pathlib import Path

# Suppress a harmless GTK/AT-SPI accessibility bridge warning that can appear
# when OpenCV HighGUI creates a window on some Linux desktops.
os.environ.setdefault("NO_AT_BRIDGE", "1")

# Disable the optional accessibility bridge before HighGUI initializes GTK.
# Respect an explicit NO_AT_BRIDGE=0 for users of assistive technology.
os.environ.setdefault('NO_AT_BRIDGE', '1')
import cv2
import numpy as np

_USB_HELPERS = Path(__file__).resolve().parents[2] / "capture" / "usb"
if str(_USB_HELPERS) not in sys.path:
    sys.path.insert(0, str(_USB_HELPERS))
from camera_shared.terminal_output import add_output_arguments, resolve_output_level


VERSION = "0.11.1"
PROGRAM_NAME = "campreview-usb.py"
WINDOW_NAME = "USB camera preview"
ROI_JSON_NAME = "roi.json"
CONTROL_REFRESH_S = 0.5
SETTLE_CONFIRM_MIN_S = 1.0
SETTLE_STABLE_READS = 3

ROI_MODES: list[tuple[int, int] | None] = [
    (320, 240),
    (640, 480),
    (800, 600),
    (1024, 768),
    (1280, 1024),
    (1920, 1080),
    None,  # MAX = full capture frame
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
CT_CONTROL_CANDIDATES = ("white_balance_temperature",)
GAIN_CONTROL_CANDIDATES = ("gain",)
AUTO_EXPOSURE_CANDIDATES = (
    "auto_exposure",
    "exposure_auto",
)
EXPOSURE_CONTROL_CANDIDATES = ("exposure_time_absolute",)
DYNAMIC_FRAMERATE_CANDIDATES = ("exposure_dynamic_framerate",)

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
class RoiSpec:
    source: str
    reference_width: int | None
    reference_height: int | None
    absolute: tuple[int, int, int, int] | None
    relative: tuple[float, float, float, float] | None


@dataclass
class LiveControls:
    exposure_ms: float | None = None
    ct: int | None = None
    gain: int | None = None
    ae_value: int | None = None
    awb_value: int | None = None


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Live ROI-aware preview for a USB/UVC camera using OpenCV/V4L2."
    )
    parser.add_argument("-i", "--interactive", action="store_true", help="Show the camera chooser even when one camera matches; multiple cameras prompt automatically")
    parser.add_argument(
        "--device",
        default=None,
        help="Runtime camera selector: device, serial, by-id or path",
    )
    parser.add_argument(
        "-m",
        "--mode",
        type=int,
        default=None,
        help=(
            f"Centered ROI mode 0-{len(ROI_MODES)-1} when roi.json is absent. "
            "If omitted, the default ROI is the full FOV."
        ),
    )
    parser.add_argument(
        "--fov",
        action="store_true",
        help=(
            "Disable ROI handling completely in the preview and always show "
            "the full field of view"
        ),
    )
    parser.add_argument(
        "-e",
        "--exposure",
        type=float,
        help="Fixed manual exposure in ms",
    )
    parser.add_argument(
        "-c",
        "--ct",
        type=int,
        help="Fixed white-balance color temperature in K",
    )
    parser.add_argument(
        "-g",
        "--gain",
        type=int,
        help="Fixed V4L2 gain value",
    )

    # Same advanced capture policy as the USB calibration tools.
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
        "--version",
        action="version",
        version=f"%(prog)s {VERSION}",
    )
    parser.add_argument("-r", "--rotate", type=int, choices=(0, 90, 180, 270))
    parser.add_argument("--config", help="Explicit camera config; otherwise inherit usbcam.json")
    parser.add_argument("--camera", help="VID:PID hardware key")
    parser.add_argument("-n", "--camera-number", type=int, metavar="N", help="Choose camera number N from the matching camera list (starting at 1)")
    add_output_arguments(parser)
    return resolve_output_level(parser.parse_args())


def run_v4l2(device: str, extra: list[str]) -> str:
    cmd = ["v4l2-ctl", "-d", device] + extra
    try:
        result = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(
            "v4l2-ctl was not found. Install v4l-utils."
        ) from exc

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
    return int(match.group(0)) if match else None


def get_controls(device: str, names: list[str]) -> dict[str, int | None]:
    """Read several V4L2 controls with one v4l2-ctl call when possible.

    Live preview must stay responsive, so periodic metadata refresh should not
    launch one subprocess per control.  Fall back to individual reads if a
    driver/tool combination does not accept the batched form.
    """
    unique_names = list(dict.fromkeys(name for name in names if name))
    if not unique_names:
        return {}

    try:
        text = run_v4l2(
            device,
            ["--get-ctrl", ",".join(unique_names)],
        )
    except Exception:
        return {name: get_control(device, name) for name in unique_names}

    result: dict[str, int | None] = {name: None for name in unique_names}
    for line in text.splitlines():
        if ":" not in line:
            continue
        name, value_text = line.split(":", 1)
        name = name.strip()
        if name not in result:
            continue
        match = re.search(r"-?\d+", value_text)
        if match:
            result[name] = int(match.group(0))

    return result


def set_control(device: str, name: str, value: int) -> None:
    from camera_usb import set_control_verified
    set_control_verified({"device": device}, name, value, print)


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
    if info.menu:
        for value, label in info.menu.items():
            if "manual" in label.lower():
                return value

    if (
        (info.minimum is None or 1 >= info.minimum)
        and (info.maximum is None or 1 <= info.maximum)
    ):
        return 1

    raise RuntimeError(f"Could not determine Manual Mode value for {info.name}.")


def round_to_control(info: ControlInfo, raw_value: float) -> int:
    if info.minimum is None or info.maximum is None:
        raise RuntimeError(f"Could not read {info.name} min/max.")
    step = info.step if info.step is not None and info.step > 0 else 1
    max_index = (info.maximum - info.minimum) // step
    index = int(math.floor((raw_value - info.minimum) / step + 0.5))
    index = max(0, min(max_index, index))
    return info.minimum + index * step


def exposure_ms_to_control(info: ControlInfo, exposure_ms: float) -> int:
    if not math.isfinite(exposure_ms) or exposure_ms <= 0:
        raise ValueError("--exposure must be a finite positive value in ms.")
    if info.minimum is None or info.maximum is None:
        raise RuntimeError("Could not read exposure min/max.")

    minimum_ms = info.minimum * EXPOSURE_ABSOLUTE_MS
    maximum_ms = info.maximum * EXPOSURE_ABSOLUTE_MS
    raw_control = exposure_ms / EXPOSURE_ABSOLUTE_MS
    eps = 1e-9
    if raw_control < info.minimum - eps or raw_control > info.maximum + eps:
        raise ValueError(
            f"Exposure {exposure_ms:g} ms is outside camera range "
            f"{minimum_ms:g}...{maximum_ms:g} ms."
        )
    return round_to_control(info, raw_control)


def disable_auto_wb(
    device: str,
    controls: dict[str, ControlInfo],
) -> str | None:
    for name in AUTO_WB_CANDIDATES:
        if name in controls:
            set_control(device, name, 0)
            value = get_control(device, name)
            if value not in (None, 0):
                raise RuntimeError(
                    f"Unable to disable automatic white balance via {name}."
                )
            return name
    return None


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
            current_size = (int(size_match.group(1)), int(size_match.group(2)))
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


def capture_modes_from_camera_usb(camera: dict) -> list[CaptureMode]:
    """Return common camera_usb modes as campreview CaptureMode objects.

    Used on non-Linux backends (currently Windows/DirectShow). Linux keeps
    the existing native V4L2 parser unchanged.
    """
    import camera_usb

    result: list[CaptureMode] = []
    seen: set[tuple[str, int, int, float]] = set()

    for mode in camera_usb.get_modes(camera):
        try:
            fourcc = str(mode.get("pixel_format") or "").upper()
            width = int(mode["width"])
            height = int(mode["height"])
        except (KeyError, TypeError, ValueError):
            continue

        fps_values = mode.get("fps")
        if not fourcc or width <= 0 or height <= 0 or not isinstance(fps_values, list):
            continue

        compressed = fourcc in {"MJPG", "H264"}
        for raw_fps in fps_values:
            try:
                fps = float(raw_fps)
            except (TypeError, ValueError):
                continue
            if fps <= 0:
                continue
            key = (fourcc, width, height, fps)
            if key in seen:
                continue
            seen.add(key)
            result.append(
                CaptureMode(
                    fourcc=fourcc,
                    width=width,
                    height=height,
                    fps=fps,
                    compressed=compressed,
                )
            )

    if not result:
        raise RuntimeError("No capture modes are available for this camera.")
    return result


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


def open_capture(
    device: str | None,
    mode: CaptureMode,
    *,
    capture_target: dict | None = None,
) -> cv2.VideoCapture:
    if sys.platform.startswith("linux"):
        if not device:
            raise RuntimeError("Linux capture device is unavailable.")
        cap = cv2.VideoCapture(device, cv2.CAP_V4L2)
        target_text = device
    elif sys.platform == "win32":
        if not capture_target or capture_target.get("backend") != "dshow":
            raise RuntimeError("No DirectShow capture target is available for this camera.")
        index = capture_target.get("index")
        if index is None:
            raise RuntimeError("DirectShow capture index is unavailable.")
        cap = cv2.VideoCapture(int(index), cv2.CAP_DSHOW)
        target_text = str(capture_target.get("name") or f"DirectShow index {index}")
    else:
        raise RuntimeError(f"Unsupported platform: {sys.platform}")

    if not cap.isOpened():
        cap.release()
        raise RuntimeError(f"Cannot open {target_text}")

    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*mode.fourcc))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, mode.width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, mode.height)
    cap.set(cv2.CAP_PROP_FPS, mode.fps)
    if hasattr(cv2, "CAP_PROP_BUFFERSIZE"):
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    return cap


def fourcc_to_string(value: float) -> str:
    number = int(value)
    return "".join(
        chr((number >> (8 * index)) & 0xFF)
        for index in range(4)
    ).strip("\x00")


def canonical_fourcc(value: str) -> str:
    """Normalize equivalent FOURCC names used by different camera APIs."""
    fourcc = str(value or "").upper()
    aliases = {
        "YUY2": "YUYV",
    }
    return aliases.get(fourcc, fourcc)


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


def resolve_requested_roi(
    args: argparse.Namespace,
) -> tuple[int | None, int | None, str, bool, bool]:
    """Resolve CLI ROI settings.

    Returns ``(width, height, description, max_mode, explicitly_defined)``.
    With no ROI option, the ROI defaults to the full FOV without requesting
    the special MAX capture mode.
    """
    if args.mode is not None and (args.mode < 0 or args.mode >= len(ROI_MODES)):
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
            True,
        )

    if args.mode is None:
        return None, None, "FOV (default)", False, False

    roi = ROI_MODES[args.mode]
    if roi is None:
        return None, None, f"mode {args.mode}: MAX / full frame", True, True
    return (
        roi[0],
        roi[1],
        f"mode {args.mode}: {ROI_MODE_NAMES[args.mode]}",
        False,
        True,
    )


def _require_number(mapping: dict, key: str, context: str) -> float:
    value = mapping.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{ROI_JSON_NAME}: {context}.{key} must be numeric.")
    return float(value)


def load_roi_json(path: Path) -> RoiSpec:
    try:
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path}: invalid JSON: {exc}") from exc
    except OSError as exc:
        raise RuntimeError(f"Unable to read {path}: {exc}") from exc

    if not isinstance(data, dict):
        raise ValueError(f"{path}: top level must be an object.")

    image = data.get("image")
    roi = data.get("roi")
    if not isinstance(image, dict) or not isinstance(roi, dict):
        raise ValueError(f"{path}: missing image/roi objects.")

    reference_width = int(_require_number(image, "width", "image"))
    reference_height = int(_require_number(image, "height", "image"))
    if reference_width <= 0 or reference_height <= 0:
        raise ValueError(f"{path}: image dimensions must be positive.")

    absolute_tuple: tuple[int, int, int, int] | None = None
    absolute = roi.get("absolute")
    if isinstance(absolute, dict):
        x0 = int(_require_number(absolute, "x0", "roi.absolute"))
        y0 = int(_require_number(absolute, "y0", "roi.absolute"))
        width = int(_require_number(absolute, "width", "roi.absolute"))
        height = int(_require_number(absolute, "height", "roi.absolute"))
        if x0 < 0 or y0 < 0 or width <= 0 or height <= 0:
            raise ValueError(f"{path}: invalid absolute ROI geometry.")
        if x0 + width > reference_width or y0 + height > reference_height:
            raise ValueError(f"{path}: absolute ROI exceeds reference image bounds.")
        absolute_tuple = (x0, y0, width, height)

    relative_tuple: tuple[float, float, float, float] | None = None
    relative = roi.get("relative")
    if isinstance(relative, dict):
        rx0 = _require_number(relative, "x0", "roi.relative")
        ry0 = _require_number(relative, "y0", "roi.relative")
        rwidth = _require_number(relative, "width", "roi.relative")
        rheight = _require_number(relative, "height", "roi.relative")
        values = (rx0, ry0, rwidth, rheight)
        if not all(math.isfinite(v) for v in values):
            raise ValueError(f"{path}: relative ROI values must be finite.")
        if rx0 < 0 or ry0 < 0 or rwidth <= 0 or rheight <= 0:
            raise ValueError(f"{path}: invalid relative ROI geometry.")
        if rx0 + rwidth > 1.0 + 1e-9 or ry0 + rheight > 1.0 + 1e-9:
            raise ValueError(f"{path}: relative ROI exceeds image bounds.")
        relative_tuple = values

    if absolute_tuple is None and relative_tuple is None:
        raise ValueError(f"{path}: no usable absolute or relative ROI found.")

    if relative_tuple is None and absolute_tuple is not None:
        x0, y0, width, height = absolute_tuple
        relative_tuple = (
            x0 / reference_width,
            y0 / reference_height,
            width / reference_width,
            height / reference_height,
        )

    return RoiSpec(
        source=str(path),
        reference_width=reference_width,
        reference_height=reference_height,
        absolute=absolute_tuple,
        relative=relative_tuple,
    )


def _round_half_up(value: float) -> int:
    return int(math.floor(value + 0.5))


def roi_bounds_from_spec(
    spec: RoiSpec,
    frame_width: int,
    frame_height: int,
) -> tuple[int, int, int, int]:
    if (
        spec.absolute is not None
        and spec.reference_width == frame_width
        and spec.reference_height == frame_height
    ):
        return spec.absolute

    if spec.relative is None:
        raise RuntimeError(
            f"{ROI_JSON_NAME} has no relative ROI for mapping to "
            f"{frame_width}x{frame_height}."
        )

    rx0, ry0, rwidth, rheight = spec.relative
    x0 = _round_half_up(rx0 * frame_width)
    y0 = _round_half_up(ry0 * frame_height)
    width = max(1, _round_half_up(rwidth * frame_width))
    height = max(1, _round_half_up(rheight * frame_height))

    x0 = min(max(x0, 0), frame_width - 1)
    y0 = min(max(y0, 0), frame_height - 1)
    width = min(width, frame_width - x0)
    height = min(height, frame_height - y0)

    if width <= 0 or height <= 0:
        raise RuntimeError(f"{ROI_JSON_NAME} maps to an empty ROI.")
    return x0, y0, width, height


def preview_text_color(roi: np.ndarray) -> tuple[int, int, int]:
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    median_luma = float(np.median(gray))
    return (255, 255, 255) if median_luma < 128.0 else (0, 0, 0)


def preview_window_size(frame_width: int, frame_height: int) -> tuple[int, int]:
    target_width = min(1200, max(640, frame_width))
    target_height = int(round(target_width * frame_height / frame_width))
    if target_height > 900:
        scale = 900 / target_height
        target_width = int(round(target_width * scale))
        target_height = 900
    return target_width, target_height


def init_preview_window(frame_width: int, frame_height: int) -> tuple[int, int]:
    flags = cv2.WINDOW_NORMAL
    if hasattr(cv2, "WINDOW_KEEPRATIO"):
        flags |= cv2.WINDOW_KEEPRATIO
    cv2.namedWindow(WINDOW_NAME, flags)

    target_width, target_height = preview_window_size(frame_width, frame_height)
    cv2.resizeWindow(WINDOW_NAME, target_width, target_height)
    return target_width, target_height


def _window_position() -> tuple[int, int] | None:
    """Return the current preview content origin when OpenCV exposes it."""
    getter = getattr(cv2, "getWindowImageRect", None)
    if getter is None:
        return None
    try:
        x, y, _width, _height = getter(WINDOW_NAME)
    except cv2.error:
        return None
    return int(x), int(y)


def _recreate_normal_window(
    width: int,
    height: int,
    *,
    position: tuple[int, int] | None = None,
) -> None:
    """Force a reliable fullscreen -> normal transition on HighGUI/GTK."""
    try:
        cv2.destroyWindow(WINDOW_NAME)
        cv2.waitKey(1)
    except cv2.error:
        pass

    flags = cv2.WINDOW_NORMAL
    if hasattr(cv2, "WINDOW_KEEPRATIO"):
        flags |= cv2.WINDOW_KEEPRATIO
    cv2.namedWindow(WINDOW_NAME, flags)
    cv2.resizeWindow(WINDOW_NAME, width, height)
    if position is not None:
        try:
            cv2.moveWindow(WINDOW_NAME, position[0], position[1])
        except cv2.error:
            pass


def format_menu_value(info: ControlInfo | None, value: int | None) -> str:
    if value is None:
        return "n/a"
    if info is not None and info.menu and value in info.menu:
        return info.menu[value]
    return str(value)


def refresh_live_controls(
    device: str,
    exposure_info: ControlInfo | None,
    ct_info: ControlInfo | None,
    gain_info: ControlInfo | None,
    auto_exposure_info: ControlInfo | None,
    auto_wb_info: ControlInfo | None,
) -> LiveControls:
    names = [
        info.name
        for info in (
            exposure_info,
            ct_info,
            gain_info,
            auto_exposure_info,
            auto_wb_info,
        )
        if info is not None
    ]
    values = get_controls(device, names)
    result = LiveControls()

    if exposure_info is not None:
        value = values.get(exposure_info.name)
        if value is not None:
            result.exposure_ms = value * EXPOSURE_ABSOLUTE_MS
    if ct_info is not None:
        result.ct = values.get(ct_info.name)
    if gain_info is not None:
        result.gain = values.get(gain_info.name)
    if auto_exposure_info is not None:
        result.ae_value = values.get(auto_exposure_info.name)
    if auto_wb_info is not None:
        result.awb_value = values.get(auto_wb_info.name)

    return result


def refresh_windows_live_controls(
    cap: cv2.VideoCapture,
    capabilities: dict[str, Any] | None = None,
) -> LiveControls:
    """Read controls from the already-open DirectShow stream."""
    import camera_usb_windows

    values = camera_usb_windows.read_runtime_controls(cap, capabilities)
    result = LiveControls()
    result.exposure_ms = values.get("exposure_ms")

    ct = values.get("wb_temperature")
    if ct is not None and ct >= 0:
        result.ct = int(round(ct))

    gain = values.get("gain_raw")
    if gain is not None and gain >= 0:
        result.gain = int(round(gain))

    auto_wb = values.get("auto_wb")
    if auto_wb is not None and auto_wb >= 0:
        result.awb_value = int(round(auto_wb))

    result.ae_value = None
    return result


def _zoom_viewport(
    width: int, height: int, zoom: int, center: tuple[float, float]
) -> tuple[int, int, int, int]:
    crop_w = max(1, round(width / zoom))
    crop_h = max(1, round(height / zoom))
    left = max(0, min(width - crop_w, round(center[0] * (width - 1) - crop_w / 2)))
    top = max(0, min(height - crop_h, round(center[1] * (height - 1) - crop_h / 2)))
    return left, top, crop_w, crop_h


def draw_preview(
    frame: np.ndarray,
    bounds: tuple[int, int, int, int],
    *,
    roi_enabled: bool,
    roi_view: bool,
    roi_description: str,
    capture: CaptureMode,
    live: LiveControls,
    auto_exposure_info: ControlInfo | None,
    auto_wb_info: ControlInfo | None,
    show_text: bool,
    rotate: int = 0,
    transforms: dict | None = None,
    geometry: dict | None = None,
    canvas_size: tuple[int, int] | None = None,
    zoom: int = 1,
    zoom_center: tuple[float, float] = (0.5, 0.5),
    inverse: bool = False,
    gray: bool = False,
    frozen: bool = False,
) -> np.ndarray:
    x0, y0, width, height = bounds
    roi = extract_roi(frame, bounds) if roi_enabled else frame

    if roi_enabled and roi_view:
        display = roi.copy()
        color_source = roi
        view_text = f"ROI {width}x{height}"
    else:
        display = frame.copy()
        color_source = roi if roi_enabled else frame
        view_text = f"FOV {frame.shape[1]}x{frame.shape[0]}"

        # In FOV view, show where the enabled ROI lies.  --fov sets
        # roi_enabled=False, so no ROI marker is drawn in that mode.
        if roi_enabled and (
            x0 != 0
            or y0 != 0
            or width != frame.shape[1]
            or height != frame.shape[0]
        ):
            marker_color = preview_text_color(color_source)
            x1 = min(display.shape[1] - 1, x0 + width - 1)
            y1 = min(display.shape[0] - 1, y0 + height - 1)
            cv2.rectangle(
                display,
                (x0, y0),
                (x1, y1),
                marker_color,
                1,
                cv2.LINE_AA,
            )

    display = transform_image(display, {**(transforms or {}), "rotate": rotate}, geometry)
    if gray:
        display = cv2.cvtColor(cv2.cvtColor(display, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
    if inverse:
        display = cv2.bitwise_not(display)
    sw, sh = screen_size_cached
    display = fit_image(display, *(canvas_size or (min(1280, sw), max(100, sh - 100))))
    if zoom > 1:
        height_px, width_px = display.shape[:2]
        left, top, crop_w, crop_h = _zoom_viewport(width_px, height_px, zoom, zoom_center)
        display = cv2.resize(
            display[top:top + crop_h, left:left + crop_w],
            (width_px, height_px),
            interpolation=cv2.INTER_LINEAR,
        )
    if show_text:
        color = (255, 255, 255)
        exposure_text = (
            f"{live.exposure_ms:.1f} ms"
            if live.exposure_ms is not None
            else "n/a"
        )
        ct_text = f"{live.ct} K" if live.ct is not None else "n/a"
        gain_text = str(live.gain) if live.gain is not None else "n/a"

        lines = [
            f"Exposure {exposure_text} | CT {ct_text} | Gain {gain_text}",
            (
                f"AE {format_menu_value(auto_exposure_info, live.ae_value)} | "
                f"AWB {format_menu_value(auto_wb_info, live.awb_value)}"
            ),
            f"View {view_text}",
        ]

        if roi_enabled:
            lines.append(
                f"ROI {roi_description}: x={x0} y={y0} w={width} h={height}"
            )
        else:
            lines.append("ROI disabled")

        lines.append(
            f"Capture {capture.width}x{capture.height} "
            f"{capture.fourcc} @ {capture.fps:.3f} nominal fps"
        )
        if roi_enabled and (
            x0 != 0
            or y0 != 0
            or width != frame.shape[1]
            or height != frame.shape[0]
        ):
            lines.append("SPACE: ROI/FOV | R: rotate | Z: zoom | P: freeze | G: gray | I: inverse")
        else:
            lines.append("R: rotate | Z: zoom | P: freeze | G: gray | I: inverse")
        lines.append(f"Zoom {zoom}x | {'Frozen' if frozen else 'Live'} | T: text | F: fullscreen | q / Esc: quit")

        text_x = 8
        text_y = 18
        line_height = 18
        # Draw a compact translucent dark panel behind the whole overlay.
        # This keeps small text readable on bright images without the
        # "double/outlined" appearance caused by thick text strokes.
        font = cv2.FONT_HERSHEY_SIMPLEX
        font_scale = 0.42
        thickness = 1
        padding_x = 7
        padding_y = 5

        max_width = 0
        for line in lines:
            (w, _h), _baseline = cv2.getTextSize(
                line, font, font_scale, thickness
            )
            max_width = max(max_width, w)

        panel_left = max(0, text_x - padding_x)
        panel_top = max(0, text_y - line_height - padding_y)
        panel_right = min(
            display.shape[1] - 1,
            text_x + max_width + padding_x,
        )
        panel_bottom = min(
            display.shape[0] - 1,
            text_y + (len(lines) - 1) * line_height + padding_y,
        )

        if panel_right > panel_left and panel_bottom > panel_top:
            roi = display[panel_top:panel_bottom + 1, panel_left:panel_right + 1]
            dark = roi.copy()
            dark[:] = 0
            cv2.addWeighted(dark, 0.48, roi, 0.52, 0.0, roi)

        for line in lines:
            cv2.putText(
                display,
                line,
                (text_x, text_y),
                font,
                font_scale,
                color,
                thickness,
                cv2.LINE_AA,
            )
            text_y += line_height

    return display


def apply_requested_controls(
    args: argparse.Namespace,
    controls: dict[str, ControlInfo],
) -> None:
    if args.exposure is not None:
        exposure_info = find_control(controls, EXPOSURE_CONTROL_CANDIDATES)
        if exposure_info is None:
            raise RuntimeError(
                "--exposure requested but camera does not expose "
                "V4L2 exposure_time_absolute."
            )
        exposure_control = exposure_ms_to_control(exposure_info, args.exposure)

        auto_exposure_info = find_control(controls, AUTO_EXPOSURE_CANDIDATES)
        if auto_exposure_info is not None:
            manual_value = manual_exposure_value(auto_exposure_info)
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
                f"{exposure_info.name} remains inactive after requesting "
                "fixed exposure."
            )

        dynamic_info = find_control(controls, DYNAMIC_FRAMERATE_CANDIDATES)
        if dynamic_info is not None:
            try:
                set_control(args.device, dynamic_info.name, 1)
            except RuntimeError as exc:
                print(f"WARNING: Could not enable {dynamic_info.name}: {exc}")

        # Do not treat an immediate value readback as authoritative.  Some
        # UVC cameras accept a value and then report a slightly different
        # native value after streaming a few frames.  main() drains frames
        # and reports the settled V4L2 readback instead.
        set_control(args.device, exposure_info.name, exposure_control)

    if args.ct is not None:
        controls = parse_controls(args.device)
        ct_info = find_control(controls, CT_CONTROL_CANDIDATES)
        if ct_info is None:
            raise RuntimeError(
                "--ct requested but camera does not expose "
                "white_balance_temperature."
            )
        validate_control_value(ct_info, args.ct, "CT")

        auto_wb_name = disable_auto_wb(args.device, controls)
        if auto_wb_name is None:
            raise RuntimeError(
                "--ct requested but no supported automatic white-balance "
                "control was found; fixed CT cannot be guaranteed."
            )

        controls = parse_controls(args.device)
        ct_info = find_control(controls, CT_CONTROL_CANDIDATES)
        assert ct_info is not None
        if ct_info.inactive:
            raise RuntimeError(
                f"{ct_info.name} remains inactive after disabling auto WB."
            )
        # Settled readback is reported after post-control frames are drained.
        set_control(args.device, ct_info.name, args.ct)

    if args.gain is not None:
        controls = parse_controls(args.device)
        gain_info = find_control(controls, GAIN_CONTROL_CANDIDATES)
        if gain_info is None:
            raise RuntimeError("--gain requested but camera does not expose V4L2 gain.")
        validate_control_value(gain_info, args.gain, "Gain")
        if gain_info.inactive:
            raise RuntimeError(f"{gain_info.name} is inactive.")
        # Settled readback is reported after post-control frames are drained.
        set_control(args.device, gain_info.name, args.gain)


def _requested_control_signature(
    args: argparse.Namespace,
    live: LiveControls,
) -> tuple[float | int | None, ...]:
    """Return only explicitly requested controls for startup stability checks."""
    values: list[float | int | None] = []
    if args.exposure is not None:
        values.append(live.exposure_ms)
    if args.ct is not None:
        values.append(live.ct)
    if args.gain is not None:
        values.append(live.gain)
    return tuple(values)


def print_requested_controls(
    args: argparse.Namespace,
    exposure_info: ControlInfo | None,
) -> None:
    """Print requested startup controls without blocking for live readback."""
    if args.exposure is not None:
        if exposure_info is None:
            target_ms = None
        else:
            target_control = exposure_ms_to_control(exposure_info, args.exposure)
            target_ms = target_control * EXPOSURE_ABSOLUTE_MS

        if target_ms is not None and abs(target_ms - args.exposure) > 1e-9:
            print(
                f"Exposure:      {args.exposure:g} ms requested, "
                f"{target_ms:g} ms set"
            )
        else:
            print(f"Exposure:      {args.exposure:g} ms requested")

    if args.ct is not None:
        print(f"CT:            {args.ct} K requested")

    if args.gain is not None:
        print(f"Gain:          {args.gain} requested")


def requested_controls_present(args: argparse.Namespace) -> bool:
    return any(
        value is not None
        for value in (args.exposure, args.ct, args.gain)
    )


def print_settled_requested_controls(
    args: argparse.Namespace,
    exposure_info: ControlInfo | None,
    live: LiveControls,
    *,
    windows: bool = False,
) -> None:
    """Print requested values against the settled live V4L2 readback.

    This is called asynchronously from the preview loop after the requested
    controls have remained stable.  No compensation is applied if a camera
    reports a value different from the one written.
    """
    if args.exposure is not None:
        actual_text = (
            f"{live.exposure_ms:.3f} ms"
            if live.exposure_ms is not None
            else "n/a"
        )

        if windows:
            print(
                f"Exposure:      {args.exposure:g} ms requested, "
                f"{actual_text} actual"
            )
        else:
            if exposure_info is None:
                target_ms = None
            else:
                target_control = exposure_ms_to_control(
                    exposure_info, args.exposure
                )
                target_ms = target_control * EXPOSURE_ABSOLUTE_MS

            if target_ms is not None and abs(target_ms - args.exposure) > 1e-9:
                print(
                    f"Exposure:      {args.exposure:g} ms requested, "
                    f"{target_ms:g} ms set, {actual_text} actual"
                )
            else:
                print(
                    f"Exposure:      {args.exposure:g} ms requested, "
                    f"{actual_text} actual"
                )

    if args.ct is not None:
        actual_text = f"{live.ct} K" if live.ct is not None else "n/a"
        print(f"CT:            {args.ct} K requested, {actual_text} actual")

    if args.gain is not None:
        actual_text = str(live.gain) if live.gain is not None else "n/a"
        print(f"Gain:          {args.gain} requested, {actual_text} actual")


def choose_preview_camera(cameras, args, sources=()):
    """Select runtime hardware, never create a hardware configuration branch."""
    if args.camera:
        cameras = [c for c in cameras if c['key'] == args.camera.lower()]
    if args.device:
        cameras = [c for c in cameras if args.device in (c.get('device'), c.get('serial'), c.get('by_id'), c.get('path'))]
    if not cameras:
        raise RuntimeError('No matching capture camera detected; check the connection and --device/--camera selectors')
    if args.camera_number is not None:
        if not 1 <= args.camera_number <= len(cameras):
            raise RuntimeError(f'Camera number must be between 1 and {len(cameras)}')
        return cameras[args.camera_number - 1]
    if not args.interactive and len(cameras) == 1:
        return cameras[0]
    if not sys.stdin.isatty():
        raise RuntimeError('Multiple capture cameras require an interactive terminal or -n/--device/--camera')
    print('Cameras:')
    for number, camera in enumerate(cameras, 1):
        if camera.get('serial'):
            identity = 'serial ' + camera['serial']
        elif camera.get('device'):
            identity = str(camera['device'])
        elif isinstance(camera.get('_capture_target'), dict):
            target = camera['_capture_target']
            identity = f'DirectShow {target.get("index")}: {target.get("name")}'
        else:
            identity = 'capture target unavailable'
        origin = 'config' if sources else 'defaults'
        print(f'  {number}  {camera["key"]}  {camera["name"]}  [{"detected"}, {origin}]  {identity}')
    while True:
        answer = input('Camera [1]: ').strip()
        try:
            choice = int(answer or '1')
        except ValueError:
            choice = 0
        if 1 <= choice <= len(cameras):
            return cameras[choice-1]
        print(f'Enter a camera number from 1 to {len(cameras)}.')


def main() -> int:
    args = parse_args()
    cap: cv2.VideoCapture | None = None

    try:
        if args.min_fps <= 0 or not math.isfinite(args.min_fps):
            raise ValueError("--min-fps must be a finite positive value.")
        if args.fps is not None and (args.fps <= 0 or not math.isfinite(args.fps)):
            raise ValueError("--fps must be a finite positive value.")

        import camera_usb
        from camera_common import resolve_config_tree, deep_merge
        from roi_common import resolve_roi, load_roi, find_roi_file
        config, sources = resolve_config_tree("usb", explicit=args.config)
        cameras = camera_usb.discover_cameras()

        if sys.platform == "win32":
            usable_cameras = []
            for item in cameras:
                target = camera_usb.get_capture_target(item)
                if target is None:
                    continue
                candidate = dict(item)
                candidate["_capture_target"] = target
                usable_cameras.append(candidate)
            cameras = usable_cameras

        camera = choose_preview_camera(cameras, args, sources)
        capture_target = camera.get("_capture_target")
        args.device = camera.get("device")
        settings = deep_merge(config["defaults"], config["cameras"].get(camera["key"], {}))
        args.rotate = args.rotate if args.rotate is not None else settings.get("transforms", {}).get("rotate", settings.get("geometry", {}).get("rotation", 0))
        if args.verbose:
            print("Config sources:", ", ".join(os.path.relpath(p, Path.cwd()) for p in sources) or "defaults/CLI")
            print("Resolved settings:", json.dumps(settings, default=str))
        if args.debug:
            print("Backend:", "DirectShow" if sys.platform == "win32" else "V4L2")
        resolution = settings.get("resolution", {})
        if args.width is None and args.height is None:
            args.width, args.height = resolution.get("width"), resolution.get("height")
        stream = settings.get("stream", {})
        if args.fourcc is None:
            args.fourcc = stream.get("fourcc")
        if args.fps is None:
            args.fps = stream.get("fps")
        exposure = settings.get("exposure", {})
        wb = settings.get("white_balance", {})
        if args.exposure is None and exposure.get("auto") is False:
            args.exposure = exposure.get("exposure_ms")
        if args.gain is None:
            args.gain = exposure.get("gain")
        if args.ct is None and wb.get("auto") is False:
            args.ct = wb.get("ct_k")
        if sys.platform.startswith("linux"):
            capture_modes = parse_capture_modes(args.device)
        elif sys.platform == "win32":
            capture_modes = capture_modes_from_camera_usb(camera)
        else:
            raise RuntimeError(f"Unsupported platform: {sys.platform}")

        if args.list_capture_modes:
            print_capture_modes(capture_modes)
            return 0

        roi_json_path = find_roi_file() or Path.cwd() / ROI_JSON_NAME
        roi_spec: RoiSpec | None = None
        roi_enabled = False

        requested_roi_width: int | None = None
        requested_roi_height: int | None = None
        fallback_roi_description = "FOV (default)"
        max_mode = False
        cli_roi_defined = (
            args.mode is not None
            or args.roi_width is not None
            or args.roi_height is not None
        )

        embedded_roi = None if args.fov or settings.get("use_roi") is False else settings.get("roi")
        if settings.get("use_roi") is False:
            args.fov = True
        if args.fov:
            if roi_json_path.exists() or cli_roi_defined:
                print("ROI:           disabled by --fov")
            # --fov intentionally avoids even parsing roi.json: ROI handling is
            # completely disabled for the preview.
        elif embedded_roi is not None:
            roi_enabled = True
        elif roi_json_path.exists():
            embedded_roi = load_roi(roi_json_path)
            roi_spec = load_roi_json(roi_json_path)
            roi_enabled = True
            fallback_roi_description = "roi.json"
            if args.mode is not None:
                print("WARNING: roi.json present; --mode ignored.")
            if args.roi_width is not None or args.roi_height is not None:
                print("WARNING: roi.json present; --roi-width/--roi-height ignored.")
        else:
            (
                requested_roi_width,
                requested_roi_height,
                fallback_roi_description,
                max_mode,
                roi_enabled,
            ) = resolve_requested_roi(args)

        selected_capture, capture_warning = choose_capture_mode(
            capture_modes,
            args,
            requested_roi_width,
            requested_roi_height,
            max_mode=max_mode,
        )

        if embedded_roi is not None and (embedded_roi["image"]["width"] * selected_capture.height != embedded_roi["image"]["height"] * selected_capture.width):
            raise ValueError("ROI source aspect ratio differs from capture; choose a compatible mode or --fov")
        cap = open_capture(
            args.device,
            selected_capture,
            capture_target=capture_target,
        )
        for _ in range(3):
            read_frame(cap)

        actual_mode = actual_capture_mode(cap)
        if actual_mode.width <= 0 or actual_mode.height <= 0:
            raise RuntimeError("Invalid actual capture dimensions.")
        if (
            actual_mode.width != selected_capture.width
            or actual_mode.height != selected_capture.height
            or canonical_fourcc(actual_mode.fourcc)
            != canonical_fourcc(selected_capture.fourcc)
        ):
            raise RuntimeError(
                "Camera/OpenCV did not accept the selected capture mode. "
                f"Requested: {selected_capture.label}; actual: {actual_mode.label}"
            )

        full_bounds = (0, 0, actual_mode.width, actual_mode.height)

        if args.fov:
            bounds = full_bounds
            roi_description = "disabled by --fov"
            roi_enabled = False
        elif embedded_roi is not None:
            resolved = resolve_roi(embedded_roi, actual_mode.width, actual_mode.height)
            a = resolved["roi"]["absolute"]
            bounds = tuple(a[k] for k in ("x0", "y0", "width", "height"))
            roi_description = resolved["selection"]["mapping"]
        elif roi_spec is not None:
            bounds = roi_bounds_from_spec(
                roi_spec,
                actual_mode.width,
                actual_mode.height,
            )
            if (
                roi_spec.reference_width == actual_mode.width
                and roi_spec.reference_height == actual_mode.height
                and roi_spec.absolute is not None
            ):
                roi_description = "roi.json absolute"
            else:
                roi_description = (
                    f"roi.json mapped from "
                    f"{roi_spec.reference_width}x{roi_spec.reference_height}"
                )
        elif max_mode:
            bounds = full_bounds
            roi_description = f"{fallback_roi_description} {actual_mode.width}x{actual_mode.height}"
        elif requested_roi_width is not None and requested_roi_height is not None:
            bounds = centered_roi_bounds(
                actual_mode.width,
                actual_mode.height,
                requested_roi_width,
                requested_roi_height,
            )
            roi_description = fallback_roi_description
        else:
            # No explicit ROI: by definition ROI == FOV.
            bounds = full_bounds
            roi_description = "FOV (default)"
            roi_enabled = False

        roi_is_distinct = bounds != full_bounds
        roi_view = roi_enabled and roi_is_distinct

        controls: dict[str, ControlInfo] = {}
        controls_live_readback = True
        windows_control_results: dict[str, Any] = {}
        windows_capabilities: dict[str, Any] = {}

        if sys.platform.startswith("linux"):
            controls = parse_controls(args.device)
            from camera_capture_usb import apply_settings
            common_settings = {
                k: settings[k]
                for k in ("exposure", "white_balance")
                if k in settings
            } if sources else {}
            if args.exposure is not None:
                common_settings.pop("exposure", None)
            if args.ct is not None:
                common_settings.pop("white_balance", None)
            if common_settings:
                apply_settings(camera, common_settings, print)
            apply_requested_controls(args, controls)

        elif sys.platform == "win32":
            import camera_usb_windows

            helper_api = getattr(camera_usb_windows, "WINDOWS_HELPER_API", 0)
            if helper_api < 7:
                raise RuntimeError(
                    "camera_usb_windows.py is an older helper version. "
                    "Replace the exact file camera_usb_windows.py with the "
                    "matching capability-enabled version."
                )

            windows_capabilities = camera_usb_windows.get_control_capabilities(camera)

            if args.gain is not None:
                windows_control_results["gain"] = camera_usb_windows.set_gain(
                    cap, args.gain, windows_capabilities
                )

            if args.exposure is not None:
                windows_control_results["exposure"] = (
                    camera_usb_windows.set_exposure_ms(
                        cap, args.exposure, windows_capabilities
                    )
                )

            if args.ct is not None:
                windows_control_results["ct"] = (
                    camera_usb_windows.set_white_balance_temperature(cap, args.ct)
                )

            if args.ct is None and sources:
                wb_settings = settings.get("white_balance", {})
                if wb_settings.get("auto") is True:
                    camera_usb_windows.set_auto_white_balance(cap, True)
                elif (
                    wb_settings.get("auto") is False
                    and wb_settings.get("ct_k") is not None
                ):
                    windows_control_results["ct"] = (
                        camera_usb_windows.set_white_balance_temperature(
                            cap, int(wb_settings["ct_k"])
                        )
                    )
        else:
            controls_live_readback = False

        # Control names/menu metadata from the initial capability discovery are
        # sufficient for live readback.  Avoid another blocking capability
        # query before opening the preview window.
        exposure_info = find_control(controls, EXPOSURE_CONTROL_CANDIDATES)
        ct_info = find_control(controls, CT_CONTROL_CANDIDATES)
        gain_info = find_control(controls, GAIN_CONTROL_CANDIDATES)
        auto_exposure_info = find_control(controls, AUTO_EXPOSURE_CANDIDATES)
        auto_wb_info = find_control(controls, AUTO_WB_CANDIDATES)

        # Do not block startup waiting for control readback to settle.  Some
        # UVC cameras initially echo the written value and normalize it only
        # after streaming has continued (for example gain 70 -> 69 on a C920).
        # The preview therefore opens first; live readback and settling are
        # handled asynchronously inside the preview loop.
        if sys.platform == "win32":
            live = refresh_windows_live_controls(cap, windows_capabilities)
        else:
            live = LiveControls()

        print("USB camera preview")
        print("==================")
        print(f"Version:       {VERSION}")
        if sys.platform == "win32" and capture_target:
            print(
                f"Device:        DirectShow {capture_target.get('index')}: "
                f"{capture_target.get('name')}"
            )
        else:
            print(f"Device:        {args.device}")
        print(f"Capture:       {actual_mode.label}")
        if sys.platform == "win32":
            if args.exposure is not None:
                exp_result = windows_control_results.get("exposure", {})
                actual_ms = exp_result.get("actual_ms")
                raw_value = exp_result.get("raw")
                if actual_ms is not None:
                    print(
                        f"Exposure:      {args.exposure:g} ms requested, "
                        f"{actual_ms:g} ms set (DirectShow {raw_value})"
                    )
                else:
                    print(f"Exposure:      {args.exposure:g} ms requested")
            if args.ct is not None:
                actual_ct = windows_control_results.get("ct")
                if actual_ct is not None:
                    print(f"CT:            {args.ct} K requested, {actual_ct} K set")
                else:
                    print(f"CT:            {args.ct} K requested")
            if args.gain is not None:
                actual_gain = windows_control_results.get("gain")
                if actual_gain is not None:
                    print(
                        f"Gain:          {args.gain:g} requested, "
                        f"{actual_gain:g} set"
                    )
                else:
                    print(f"Gain:          {args.gain:g} requested")
        else:
            print_requested_controls(args, exposure_info)

        if requested_controls_present(args):
            print("Readback:      live (settling in preview)")
        x0, y0, width, height = bounds
        if args.fov:
            print("ROI:           disabled by --fov")
        else:
            print(
                f"ROI:           {roi_description} "
                f"(x={x0}, y={y0}, w={width}, h={height})"
            )
        if roi_spec is not None:
            print(f"ROI source:    {os.path.relpath(roi_json_path, Path.cwd())}")
        if roi_is_distinct and roi_enabled:
            print("Preview:       ROI (SPACE toggles ROI/FOV)")
        else:
            print("Preview:       FOV")
        if capture_warning:
            print(f"WARNING:       {capture_warning}")
        print("Text:          on (T toggles text overlay)")
        print("Zoom:          Z cycles 1x/2x/4x/6x/8x around the pointer")
        print("Freeze:        P toggles freeze")
        print("Gray:          G toggles grayscale preview")
        print("Inverse:       I toggles inverse preview")
        print("Fullscreen:    F toggles fullscreen on/off")
        print("Quit:          q or Esc")
        print()

        if roi_view:
            normal_window_width, normal_window_height = init_preview_window(width, height)
        else:
            normal_window_width, normal_window_height = init_preview_window(
                actual_mode.width, actual_mode.height
            )
        fullscreen = False
        normal_window_position: tuple[int, int] | None = None
        # First priority is to put the first usable frame on screen.  Live
        # V4L2 polling starts only after that frame has been shown, so control
        # readback can never add an artificial startup delay to the preview.
        last_refresh = 0.0
        window_seen_visible = False
        show_text = True
        zoom_levels = (1, 2, 4, 6, 8)
        zoom_index = 0
        zoom_center = (0.5, 0.5)
        inverse = False
        gray = False
        frozen_frame = None
        pointer = {"x": 0, "y": 0, "seen": False}

        def on_preview_mouse(event, x, y, flags, userdata):
            if event == cv2.EVENT_MOUSEMOVE:
                pointer.update(x=x, y=y, seen=True)

        cv2.setMouseCallback(WINDOW_NAME, on_preview_mouse)

        settle_tracking = requested_controls_present(args)
        settle_epoch = time.monotonic()
        settle_previous_signature: tuple[float | int | None, ...] | None = None
        settle_stable_reads = 0
        settle_announced = False
        settled_signature: tuple[float | int | None, ...] | None = None
        first_frame_shown = False

        while True:
            frame = frozen_frame if frozen_frame is not None else read_frame(cap)

            display = draw_preview(
                frame,
                bounds,
                roi_enabled=roi_enabled,
                roi_view=roi_view,
                roi_description=roi_description,
                capture=actual_mode,
                live=live,
                auto_exposure_info=auto_exposure_info,
                auto_wb_info=auto_wb_info,
                show_text=show_text,
                rotate=args.rotate,
                transforms=settings.get("transforms", {}),
                geometry=settings.get("geometry", {}),
                canvas_size=screen_size_cached if fullscreen else (normal_window_width, normal_window_height),
                zoom=zoom_levels[zoom_index],
                zoom_center=zoom_center,
                inverse=inverse,
                gray=gray,
                frozen=frozen_frame is not None,
            )
            cv2.imshow(WINDOW_NAME, display)

            # Let HighGUI process the first frame before doing any potentially
            # slower v4l2-ctl readback work.  Subsequent control polling is
            # periodic and never gates creation of the preview window.
            key = cv2.waitKey(1)
            first_frame_shown = True

            now = time.monotonic()
            if controls_live_readback and first_frame_shown and (
                last_refresh == 0.0
                or now - last_refresh >= CONTROL_REFRESH_S
            ):
                if sys.platform == "win32":
                    live = refresh_windows_live_controls(
                        cap, windows_capabilities
                    )
                else:
                    live = refresh_live_controls(
                        args.device,
                        exposure_info,
                        ct_info,
                        gain_info,
                        auto_exposure_info,
                        auto_wb_info,
                    )
                last_refresh = now

                if settle_tracking:
                    signature = _requested_control_signature(args, live)
                    signature_valid = bool(signature) and all(
                        value is not None for value in signature
                    )

                    if not signature_valid:
                        settle_previous_signature = None
                        settle_stable_reads = 0
                    elif settle_announced and signature != settled_signature:
                        # A later camera/driver normalization is authoritative.
                        # Keep the preview live, withdraw the old settled state,
                        # and confirm the new value asynchronously.
                        print("Controls changed after settling; confirming live readback...")
                        settle_announced = False
                        settled_signature = None
                        settle_epoch = now
                        settle_previous_signature = signature
                        settle_stable_reads = 1
                    elif not settle_announced:
                        # Deliberately start counting stable reads only after a
                        # minimum streaming interval.  This preserves the C920
                        # normalization check without delaying the preview.
                        if now - settle_epoch >= SETTLE_CONFIRM_MIN_S:
                            if signature == settle_previous_signature:
                                settle_stable_reads += 1
                            else:
                                settle_previous_signature = signature
                                settle_stable_reads = 1

                            if settle_stable_reads >= SETTLE_STABLE_READS:
                                print("Controls settled:")
                                print_settled_requested_controls(
                                    args,
                                    exposure_info,
                                    live,
                                    windows=(sys.platform == "win32"),
                                )
                                settled_signature = signature
                                settle_announced = True

            if key >= 0:
                key &= 0xFF
                if key in (ord("q"), 27):
                    break
                if key in (ord("r"), ord("R")):
                    args.rotate = (args.rotate + 90) % 360
                    print(f"Rotation: {args.rotate} degrees clockwise")
                if key in (ord("p"), ord("P")):
                    frozen_frame = None if frozen_frame is not None else frame.copy()
                    print(f"Freeze:        {'off' if frozen_frame is None else 'on'}")
                if key in (ord("i"), ord("I")):
                    inverse = not inverse
                    print(f"Inverse:       {'on' if inverse else 'off'}")
                if key in (ord("g"), ord("G")):
                    gray = not gray
                    print(f"Gray:          {'on' if gray else 'off'}")
                if key in (ord("z"), ord("Z")):
                    if pointer["seen"]:
                        canvas_h, canvas_w = display.shape[:2]
                        left, top, crop_w, crop_h = _zoom_viewport(
                            canvas_w, canvas_h, zoom_levels[zoom_index], zoom_center
                        )
                        source_x = left + min(max(pointer["x"], 0), canvas_w - 1) * crop_w / canvas_w
                        source_y = top + min(max(pointer["y"], 0), canvas_h - 1) * crop_h / canvas_h
                        zoom_center = (source_x / max(1, canvas_w - 1), source_y / max(1, canvas_h - 1))
                    zoom_index = (zoom_index + 1) % len(zoom_levels)
                    print(f"Zoom:          {zoom_levels[zoom_index]}x")
                if key == 32 and roi_enabled and roi_is_distinct:
                    roi_view = not roi_view
                    print(f"Preview:       {'ROI' if roi_view else 'FOV'}")
                if key in (ord("t"), ord("T")):
                    show_text = not show_text
                    print(f"Text:          {'on' if show_text else 'off'}")
                if key in (ord("f"), ord("F")):
                    if not fullscreen:
                        normal_window_position = _window_position()
                        try:
                            cv2.setWindowProperty(
                                WINDOW_NAME,
                                cv2.WND_PROP_FULLSCREEN,
                                cv2.WINDOW_FULLSCREEN,
                            )
                        except cv2.error:
                            print(
                                "Fullscreen is not supported by this OpenCV backend."
                            )
                        else:
                            fullscreen = True
                            print("Fullscreen:    on")
                    else:
                        try:
                            _recreate_normal_window(
                                normal_window_width,
                                normal_window_height,
                                position=normal_window_position,
                            )
                        except cv2.error:
                            print(
                                "Unable to restore the normal preview window.",
                                file=sys.stderr,
                            )
                            break
                        fullscreen = False
                        cv2.setMouseCallback(WINDOW_NAME, on_preview_mouse)
                        print("Fullscreen:    off")

            try:
                visible = cv2.getWindowProperty(WINDOW_NAME, cv2.WND_PROP_VISIBLE)
            except cv2.error:
                break
            if visible > 0:
                window_seen_visible = True
            elif window_seen_visible:
                break

        return 0

    except KeyboardInterrupt:
        print("\nStopped.")
        return 130
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        if args.debug:
            traceback.print_exc()
        return 1
    finally:
        if cap is not None:
            cap.release()
        try:
            cv2.destroyAllWindows()
            cv2.waitKey(1)
        except cv2.error:
            pass


screen_size_cached = screen_size() if __name__ == "__main__" else (1920, 1080)

if __name__ == "__main__":
    raise SystemExit(main())
