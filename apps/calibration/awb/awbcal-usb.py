#!/usr/bin/env python3
"""
awbcal-usb.py

Generic OpenCV/V4L2 white-balance temperature calibration for USB/UVC cameras.

The program minimizes Kim Miikki's RGB mean-distance metric

    d = (|R-G| + |R-B| + |G-B|) / 3

by changing the V4L2 white_balance_temperature control.

Design goals
------------
- Generic V4L2 camera support; Logitech C920 is only a development camera.
- OpenCV is used for capture and NumPy for ROI statistics.
- Automatic white balance is disabled through V4L2.
- Optional -e/--exposure fixes exposure for the entire calibration run;
  camera auto exposure is disabled only when this option is used.
- Optional -g/--gain fixes the V4L2 gain for the entire calibration run.
  The requested gain is reasserted before every CT measurement and scan start.
- Camera CT min/max/step are discovered from the device.
- Capture modes are discovered from the device.
- The default capture policy selects the largest MJPG/YUYV mode that can
  sustain the requested minimum FPS and contain the selected ROI.
- roi.json in the working directory takes precedence over centered ROI options.
  It is validated using roi_common.py. Matching source/capture dimensions use
  absolute coordinates; other resolutions require the same source aspect ratio
  and use relative coordinates. Odd dimensions grow right/down only; overflow
  is an error. No automatic shift, shrink, or centered fallback is allowed.
- Without roi.json, centered ROI modes retain their existing behavior.
- Optimization uses a hierarchical 10-interval / 11-point grid search,
  followed by a final exhaustive scan at the camera's native CT step.
- Scan direction is selectable with -u/--up, -d/--down or -b/--bi.
  Up is the default scan direction.
- Every scan starts from the current CT target. The first target is the
  midpoint of the camera CT range. After each one-direction round the target
  is that direction's minimum. In bi mode the same range is scanned up and
  down from the same target and the new target is the arithmetic mean of the
  two directional minima, rounded to the camera's native CT step.
- Every point of every round is measured again, including interval endpoints
  and CT values already measured on earlier rounds. Measurements are never
  reused across rounds or scan directions.
- In bi mode the two scan directions have equal weight. The CT target is the
  arithmetic mean of the up/down minimum CT values. At the final target CT,
  the up/down target measurements are combined into one measurement by
  averaging their RGB means and recomputing d from the combined RGB means.
  Neither direction is selected because it happens to have a smaller d.
- N=1 is treated as a single calibration, not as a repeated-calibration
  sample. No repeated-calibration statistics, trials summary CSV/log, or
  trial-distribution figures are produced for N=1. Explicit -n 1 is accepted
  without warning. Its result files are written directly into the timestamped
  run directory; no trial-001 subdirectory is created.
- Settling is time-based and the stream is continuously drained while waiting.
- Results are always printed to the terminal and saved to CSV + log.
- Each calibration run is stored in its own timestamped YYYYMMDD-HHMMSS
  directory so files from separate runs never mix together. --name NAME
  appends -NAME to that existing run-directory stem without adding levels.
- Repeated independent calibrations are supported with -n/--trials. Each trial
  starts again from the full camera CT range and is stored in its own
  trial-NNN subdirectory.
- For repeated trials, the CT mean, sample standard deviation, SEM, median,
  range and 95 % confidence interval are calculated. Student's t-distribution
  is used when N < 30 and the normal distribution when N >= 30.
- Repeated-trial CT figures thin x-axis calibration labels dynamically while
  keeping every calibration data point. Integer label spacing uses a readable
  1/2/5 x 10^k progression, with the first and last calibration always shown.
- Four Matplotlib diagnostic figures are created by default:
    1) RGB mean distance d vs CT
    2) RGB mean values vs CT
    3) pairwise absolute RGB distances vs CT
    4) directional minima and CT target vs optimization round
- In CT-based figures, repeated measurements at the same CT from different
  rounds are averaged into one plotted data point. Rounds are not shown as
  separate series in those figures.
- Optional OpenCV ROI preview is available during scanning with -p/--preview.
  The preview shows only a display copy of the active ROI and never changes
  the image data used for calibration. Preview text color is selected
  automatically from the ROI brightness: black text on a light ROI and white
  text on a dark ROI. Press q or Esc in the preview window to stop the
  calibration.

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
    awbcal-usb.py
    awbcal-usb.py -m 4
    awbcal-usb.py -m 6
    awbcal-usb.py --settle 0.30 --measure 3
    awbcal-usb.py -n 10
    awbcal-usb.py -u
    awbcal-usb.py -d
    awbcal-usb.py -b
    awbcal-usb.py -p
    awbcal-usb.py -e 10
    awbcal-usb.py -e 10 -g 0
    awbcal-usb.py --name manfrotto-gray
    awbcal-usb.py -v
    awbcal-usb.py --list-capture-modes

Requirements
------------
- Python 3
- numpy
- opencv-python / OpenCV Python bindings
- matplotlib
- scipy
- v4l2-ctl from v4l-utils
"""

from __future__ import annotations

# Resolve shared helpers relative to the source/payload, including symlinked commands.
from pathlib import Path as _ModulePath
import sys as _module_sys
_shared_modules = _ModulePath(__file__).resolve().parents[3] / "shared" / "usb-tools" / "camera_tests_10"
if _shared_modules.is_dir():
    _module_sys.path.insert(0, str(_shared_modules))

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

_USB_HELPERS = Path(__file__).resolve().parents[2] / "capture" / "usb"
if str(_USB_HELPERS) not in sys.path:
    sys.path.insert(0, str(_USB_HELPERS))
from camera_shared.terminal_output import resolve_output_level

# Suppress a harmless GTK/ATK accessibility bridge warning that can appear
# when OpenCV HighGUI creates the preview window on some Linux desktops.
# This must be set before the GTK backend is initialized.
os.environ.setdefault("NO_AT_BRIDGE", "1")

import cv2
import matplotlib.pyplot as plt
import matplotlib.ticker as mticker
import numpy as np
from scipy.stats import norm, t as student_t


VERSION = "0.18.1"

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

AUTO_WB_CANDIDATES = (
    "white_balance_automatic",
    "white_balance_temperature_auto",
    "auto_white_balance",
)
AUTO_EXPOSURE_CANDIDATES = (
    "auto_exposure",
    "exposure_auto",
)
EXPOSURE_CONTROL_CANDIDATES = (
    "exposure_time_absolute",
)
GAIN_CONTROL_CANDIDATES = ("gain",)
DYNAMIC_FRAMERATE_CANDIDATES = (
    "exposure_dynamic_framerate",
)

# V4L2_CID_EXPOSURE_ABSOLUTE uses units of 100 us.
EXPOSURE_ABSOLUTE_MS = 0.1

DEFAULT_ALLOWED_FOURCC = ("MJPG", "YUYV")
ROI_JSON_NAME = "roi.json"
PROGRAM_NAME = "awbcal-usb.py"
DEFAULT_PREFIX = "awb-ct"
PREVIEW_WINDOW_NAME = "AWB CT calibration - ROI preview"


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


@dataclass
class Measurement:
    evaluation: int
    round_number: int
    phase: str
    ct: int
    r_mean: float
    g_mean: float
    b_mean: float
    abs_rg: float
    abs_rb: float
    abs_gb: float
    distance: float
    frame_distance_mean: float
    frame_distance_std: float
    settle_time_s: float
    settle_frames: int
    measure_time_s: float
    control_time_s: float



@dataclass
class RoundResult:
    round_number: int
    phase: str
    lower_ct: int
    upper_ct: int
    start_target_ct: int
    up_min_ct: int | None
    up_min_d: float | None
    down_min_ct: int | None
    down_min_d: float | None
    target_mean_ct: float
    target_ct: int
    delta_up_down_ct: int | None



@dataclass
class TrialResult:
    trial: int
    optimum_ct: int
    result_d: float
    minimum_d: float
    r_mean: float
    g_mean: float
    b_mean: float
    verification_d: float
    rounds: int
    samples: int
    time_s: float
    trial_dir: Path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Calibrate USB/UVC white-balance temperature by minimizing "
            "RGB mean distance."
        )
    )

    parser.add_argument(
        "--device",
        default="/dev/video0",
        help="V4L2 device (default: /dev/video0)",
    )
    parser.add_argument(
        "-i",
        "--interactive",
        action="store_true",
        help="Choose a USB camera interactively (especially useful on Windows)",
    )
    parser.add_argument(
        "-m",
        "--mode",
        type=int,
        default=0,
        help=f"Centered ROI mode 0-{len(ROI_MODES)-1} (default: 0; ignored with roi.json)",
    )
    parser.add_argument(
        "--roi-width",
        type=int,
        help="Override centered ROI width in pixels",
    )
    parser.add_argument(
        "--roi-height",
        type=int,
        help="Override centered ROI height in pixels",
    )

    parser.add_argument(
        "--min-fps",
        type=float,
        default=30.0,
        help=(
            "Preferred minimum FPS for automatic capture selection "
            "(default: 30)"
        ),
    )
    parser.add_argument(
        "--fourcc",
        help="Force capture FOURCC, e.g. MJPG or YUYV",
    )
    parser.add_argument(
        "--width",
        type=int,
        help="Force capture width; use with --height",
    )
    parser.add_argument(
        "--height",
        type=int,
        help="Force capture height; use with --width",
    )
    parser.add_argument(
        "--fps",
        type=float,
        help="Force/request capture FPS",
    )
    parser.add_argument(
        "--strict-min-fps",
        action="store_true",
        help=(
            "Fail instead of falling back when no capture mode can meet "
            "--min-fps"
        ),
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
        help=(
            "Minimum settling time after each CT change in seconds "
            "(default: 0.30)"
        ),
    )
    parser.add_argument(
        "--settle-min-frames",
        type=int,
        default=3,
        help=(
            "Minimum number of frames drained during settling "
            "(default: 3)"
        ),
    )
    parser.add_argument(
        "--measure",
        type=int,
        default=3,
        help="Frames averaged at each CT point (default: 3)",
    )
    parser.add_argument(
        "--intervals",
        type=int,
        default=10,
        help=(
            "Hierarchical grid intervals per round; points=intervals+1 "
            "(default: 10)"
        ),
    )
    parser.add_argument(
        "-n",
        "--trials",
        type=int,
        default=1,
        help=(
            "Number of calibrations (default: 1); repeated-calibration "
            "statistics are produced only when N > 1"
        ),
    )
    parser.add_argument(
        "-e",
        "--exposure",
        type=float,
        help=(
            "Fixed exposure in ms for the entire calibration run. "
            "When used, camera auto exposure is disabled."
        ),
    )
    parser.add_argument(
        "-g",
        "--gain",
        type=int,
        help=(
            "Fixed V4L2 gain for the entire calibration run. "
            "The requested value is reasserted before every CT measurement."
        ),
    )

    scan_group = parser.add_mutually_exclusive_group()
    scan_group.add_argument(
        "-u",
        "--up",
        dest="scan_mode",
        action="store_const",
        const="up",
        help="Scan CT from low to high (default)",
    )
    scan_group.add_argument(
        "-d",
        "--down",
        dest="scan_mode",
        action="store_const",
        const="down",
        help="Scan CT from high to low",
    )
    scan_group.add_argument(
        "-b",
        "--bi",
        dest="scan_mode",
        action="store_const",
        const="bi",
        help=(
            "Scan every range in both directions and use the mean of "
            "the up/down minima as the next CT target"
        ),
    )
    parser.set_defaults(scan_mode="up")

    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("."),
        help=(
            "Parent directory for timestamped run directories "
            "(default: current directory)"
        ),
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
        help="Show figures interactively after saving them",
    )
    parser.add_argument(
        "-p",
        "--preview",
        action="store_true",
        help=(
            "Show a live OpenCV preview of the active ROI during calibration; "
            "press q or Esc in the preview window to stop"
        ),
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Print every evaluated CT point",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {VERSION}",
    )

    parser.add_argument("--debug", action="store_true", help="include verbose output, backend information and tracebacks")
    return resolve_output_level(parser.parse_args())



_WINDOWS_CAP: cv2.VideoCapture | None = None
_WINDOWS_CAMERA: dict | None = None
_WINDOWS_CAPABILITIES: dict = {}


def _windows_mode_to_capture_mode(item: dict) -> CaptureMode:
    fourcc = str(item.get("pixel_format") or "").upper()
    if fourcc == "YUYV":
        fourcc = "YUYV"
    fps_values = item.get("fps") or []
    fps = max(float(value) for value in fps_values) if fps_values else 0.0
    return CaptureMode(
        fourcc=fourcc,
        width=int(item["width"]),
        height=int(item["height"]),
        fps=fps,
        compressed=(fourcc in {"MJPG", "H264"}),
    )


def _select_windows_camera(args: argparse.Namespace) -> dict:
    import camera_usb

    cameras = []
    for camera in camera_usb.discover_cameras():
        target = camera_usb.get_capture_target(camera)
        if target is None:
            continue
        item = dict(camera)
        item["_capture_target"] = target
        cameras.append(item)

    if not cameras:
        raise RuntimeError("No DirectShow capture camera was found.")

    if args.interactive or len(cameras) > 1:
        print("Cameras:")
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

    return cameras[0]


def _windows_controls_from_capabilities(
    capabilities: dict,
) -> dict[str, ControlInfo]:
    controls: dict[str, ControlInfo] = {}

    ct = capabilities.get("white_balance_temperature")
    if isinstance(ct, dict):
        controls["white_balance_temperature"] = ControlInfo(
            name="white_balance_temperature",
            control_type="integer",
            minimum=int(ct["min"]),
            maximum=int(ct["max"]),
            step=int(ct.get("step", 1) or 1),
            default=int(ct.get("default_value", ct.get("default", ct["min"]))),
            value=int(ct.get("current", ct.get("default_value", ct["min"]))),
            inactive=False,
            menu={},
        )
        controls["auto_white_balance"] = ControlInfo(
            name="auto_white_balance",
            control_type="boolean",
            minimum=0,
            maximum=1,
            step=1,
            default=1 if int(ct.get("caps", 0)) & 0x2 else 0,
            value=1 if int(ct.get("current_flags", 0)) & 0x2 else 0,
            inactive=False,
            menu={},
        )

    gain = capabilities.get("gain")
    if isinstance(gain, dict) and (int(gain.get("caps", 0)) & 0x1):
        controls["gain"] = ControlInfo(
            name="gain",
            control_type="integer",
            minimum=int(gain["min"]),
            maximum=int(gain["max"]),
            step=int(gain.get("step", 1) or 1),
            default=int(gain.get("default_value", gain.get("default", gain["min"]))),
            value=int(gain.get("current", gain.get("default_value", gain["min"]))),
            inactive=False,
            menu={},
        )

    return controls


def _windows_get_control(name: str) -> int | None:
    if _WINDOWS_CAP is None:
        return None
    if name == "white_balance_temperature":
        return int(round(_WINDOWS_CAP.get(cv2.CAP_PROP_WB_TEMPERATURE)))
    if name == "gain":
        value = float(_WINDOWS_CAP.get(cv2.CAP_PROP_GAIN))
        return None if value == -1 else int(round(value))
    if name in AUTO_WB_CANDIDATES:
        value = float(_WINDOWS_CAP.get(cv2.CAP_PROP_AUTO_WB))
        return None if value < 0 else int(round(value))
    return None


def _windows_set_control(name: str, value: int) -> float:
    if _WINDOWS_CAP is None:
        raise RuntimeError("Windows DirectShow capture is not open.")

    import camera_usb_windows

    start = time.perf_counter()
    if name == "white_balance_temperature":
        camera_usb_windows.set_white_balance_temperature(_WINDOWS_CAP, int(value))
    elif name == "gain":
        camera_usb_windows.set_gain(
            _WINDOWS_CAP,
            float(value),
            _WINDOWS_CAPABILITIES,
        )
    elif name in AUTO_WB_CANDIDATES:
        camera_usb_windows.set_auto_white_balance(_WINDOWS_CAP, bool(value))
    else:
        raise RuntimeError(f"Unsupported Windows camera control: {name}")
    return time.perf_counter() - start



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
    if sys.platform == "win32":
        return _windows_controls_from_capabilities(_WINDOWS_CAPABILITIES)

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
    if sys.platform == "win32":
        return _windows_get_control(name)

    try:
        text = run_v4l2(device, ["-C", name]).strip()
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
    if sys.platform == "win32":
        return _windows_set_control(name, value)

    start = time.perf_counter()
    run_v4l2(device, ["-c", f"{name}={value}"])
    return time.perf_counter() - start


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

    raise RuntimeError(
        f"Could not determine Manual Mode value for {info.name}."
    )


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
    return info.minimum + idx * info.step


def exposure_ms_to_control(info: ControlInfo, exposure_ms: float) -> int:
    if not math.isfinite(exposure_ms) or exposure_ms <= 0:
        raise ValueError("--exposure must be a finite positive value in ms.")
    if (
        info.minimum is None
        or info.maximum is None
        or info.step is None
        or info.step <= 0
    ):
        raise RuntimeError("Could not read exposure min/max/step.")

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


def validate_run_name(name: str | None) -> None:
    if name is None:
        return
    if name == "":
        raise ValueError("--name must not be empty.")
    if "/" in name:
        raise ValueError("--name must not contain '/'.")
    if "\x00" in name:
        raise ValueError("--name must not contain NUL.")


def disable_auto_wb(
    device: str,
    controls: dict[str, ControlInfo],
) -> str | None:
    if sys.platform == "win32":
        import camera_usb_windows
        if "auto_white_balance" not in controls:
            return None
        camera_usb_windows.set_auto_white_balance(_WINDOWS_CAP, False)
        value = _windows_get_control("auto_white_balance")
        if value not in (None, 0):
            raise RuntimeError("Unable to disable DirectShow automatic white balance.")
        return "auto_white_balance"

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
    if sys.platform == "win32":
        import camera_usb
        if _WINDOWS_CAMERA is None:
            raise RuntimeError("Windows camera has not been selected.")
        modes: list[CaptureMode] = []
        for item in camera_usb.get_modes(_WINDOWS_CAMERA):
            fps_values = item.get("fps") or []
            for fps in fps_values:
                modes.append(
                    CaptureMode(
                        fourcc=str(item.get("pixel_format") or "").upper(),
                        width=int(item["width"]),
                        height=int(item["height"]),
                        fps=float(fps),
                        compressed=(
                            str(item.get("pixel_format") or "").upper()
                            in {"MJPG", "H264"}
                        ),
                    )
                )
        if not modes:
            raise RuntimeError("No DirectShow capture modes could be parsed.")
        return modes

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
        raise RuntimeError(
            "No discrete V4L2 capture modes could be parsed."
        )

    return modes


def print_capture_modes(modes: list[CaptureMode]) -> None:
    print("Capture modes")
    print("=============")
    for mode in sorted(
        modes,
        key=lambda m: (m.fourcc, m.width, m.height, -m.fps),
    ):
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
        allowed = [
            mode for mode in allowed
            if mode.fourcc == requested_fourcc
        ]
    else:
        allowed = [
            mode for mode in allowed
            if mode.fourcc in DEFAULT_ALLOWED_FOURCC
        ]

    if args.width is not None or args.height is not None:
        if args.width is None or args.height is None:
            raise ValueError("--width and --height must be used together.")
        allowed = [
            mode for mode in allowed
            if mode.width == args.width and mode.height == args.height
        ]

    if args.fps is not None:
        allowed = [
            mode for mode in allowed
            if abs(mode.fps - args.fps) < 0.01
        ]

    if roi_width is not None and roi_height is not None:
        allowed = [
            mode for mode in allowed
            if mode.width >= roi_width and mode.height >= roi_height
        ]

    return allowed


def choose_capture_mode(
    modes: list[CaptureMode],
    args: argparse.Namespace,
    roi_width: int | None,
    roi_height: int | None,
    max_mode: bool,
) -> tuple[CaptureMode, str | None]:
    allowed = filter_requested_capture_modes(
        modes,
        args,
        roi_width,
        roi_height,
    )

    if not allowed:
        raise RuntimeError(
            "No capture mode matches the requested format/resolution/FPS "
            "and selected ROI."
        )

    # MAX means maximum actual capture resolution, independent of the normal
    # minimum-FPS preference.
    if max_mode:
        max_pixels = max(mode.pixels for mode in allowed)
        largest = [mode for mode in allowed if mode.pixels == max_pixels]

        # At equal maximum resolution: higher FPS first; if still equal,
        # prefer uncompressed.
        largest.sort(
            key=lambda mode: (mode.fps, not mode.compressed),
            reverse=True,
        )
        return largest[0], None

    # Explicit --fps means the user has already selected the speed.
    if args.fps is not None:
        allowed.sort(
            key=lambda mode: (
                mode.pixels,
                not mode.compressed,
                mode.fps,
            ),
            reverse=True,
        )
        return allowed[0], None

    fast_enough = [
        mode for mode in allowed
        if mode.fps >= args.min_fps
    ]

    if fast_enough:
        # Primary policy: highest resolution that is fast enough.
        # At equal resolution prefer uncompressed, then higher FPS.
        fast_enough.sort(
            key=lambda mode: (
                mode.pixels,
                not mode.compressed,
                mode.fps,
            ),
            reverse=True,
        )
        return fast_enough[0], None

    if args.strict_min_fps:
        raise RuntimeError(
            f"No capture mode can provide >= {args.min_fps:g} fps "
            "while containing the selected ROI."
        )

    # Generic fallback: use the fastest available mode that fits the ROI.
    # Among equally fast modes, use the largest resolution and prefer
    # uncompressed at equal resolution.
    best_fps = max(mode.fps for mode in allowed)
    fastest = [
        mode for mode in allowed
        if abs(mode.fps - best_fps) < 0.01
    ]
    fastest.sort(
        key=lambda mode: (
            mode.pixels,
            not mode.compressed,
        ),
        reverse=True,
    )

    warning = (
        f"No mode can provide >= {args.min_fps:g} fps; "
        f"falling back to {fastest[0].label}."
    )
    return fastest[0], warning


def open_capture(
    device: str,
    mode: CaptureMode,
) -> cv2.VideoCapture:
    global _WINDOWS_CAP

    if sys.platform == "win32":
        if _WINDOWS_CAMERA is None:
            raise RuntimeError("Windows camera has not been selected.")
        target = _WINDOWS_CAMERA.get("_capture_target") or {}
        index = target.get("index")
        if index is None:
            raise RuntimeError("DirectShow camera index is unavailable.")
        cap = cv2.VideoCapture(int(index), cv2.CAP_DSHOW)
        if not cap.isOpened():
            raise RuntimeError(
                f"Cannot open DirectShow {index}: {target.get('name')}"
            )
        _WINDOWS_CAP = cap
    else:
        cap = cv2.VideoCapture(device, cv2.CAP_V4L2)
        if not cap.isOpened():
            raise RuntimeError(f"Cannot open {device}")

    cap.set(
        cv2.CAP_PROP_FOURCC,
        cv2.VideoWriter_fourcc(*mode.fourcc),
    )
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


def canonical_fourcc(value: str) -> str:
    aliases = {"YUY2": "YUYV"}
    upper = value.upper()
    return aliases.get(upper, upper)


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


def roi_metrics(
    frame: np.ndarray,
    bounds: tuple[int, int, int, int],
) -> tuple[float, float, float, float, float, float, float]:
    roi = extract_roi(frame, bounds)

    # OpenCV frames are BGR.
    b_mean, g_mean, r_mean = np.mean(
        roi,
        axis=(0, 1),
        dtype=np.float64,
    )

    abs_rg = abs(r_mean - g_mean)
    abs_rb = abs(r_mean - b_mean)
    abs_gb = abs(g_mean - b_mean)
    distance = (abs_rg + abs_rb + abs_gb) / 3.0

    return (
        float(r_mean),
        float(g_mean),
        float(b_mean),
        float(abs_rg),
        float(abs_rb),
        float(abs_gb),
        float(distance),
    )



def init_preview_window(
    roi_width: int,
    roi_height: int,
) -> None:
    cv2.namedWindow(
        PREVIEW_WINDOW_NAME,
        cv2.WINDOW_NORMAL,
    )

    # Give small ROIs a useful initial display size while keeping large ROIs
    # within a reasonable desktop-sized window. This changes only the window
    # presentation, never the ROI data or calibration geometry.
    target_width = max(640, roi_width)
    target_width = min(target_width, 1200)

    target_height = int(
        round(target_width * roi_height / roi_width)
    )

    if target_height > 900:
        scale = 900 / target_height
        target_width = int(round(target_width * scale))
        target_height = 900

    cv2.resizeWindow(
        PREVIEW_WINDOW_NAME,
        target_width,
        target_height,
    )


def extract_roi(
    frame: np.ndarray,
    bounds: tuple[int, int, int, int],
) -> np.ndarray:
    x0, y0, width, height = bounds
    roi = frame[
        y0:y0 + height,
        x0:x0 + width,
    ]

    if x0 < 0 or y0 < 0 or width <= 0 or height <= 0 or roi.shape[:2] != (height, width):
        raise RuntimeError("ROI is empty or exceeds the captured frame bounds.")

    return roi


def preview_text_color(
    image: np.ndarray,
) -> tuple[int, int, int]:
    """
    Choose black or white text from the ROI brightness.

    Use the median grayscale value instead of a single pixel or a small local
    patch so isolated highlights or shadows do not flip the text color.
    """
    gray = cv2.cvtColor(
        image,
        cv2.COLOR_BGR2GRAY,
    )
    median_luma = float(np.median(gray))

    if median_luma < 128.0:
        return (255, 255, 255)

    return (0, 0, 0)


def draw_preview_text(
    image: np.ndarray,
    lines: list[str],
) -> None:
    font = cv2.FONT_HERSHEY_SIMPLEX
    font_scale = 0.42
    thickness = 1
    x = 8
    y = 18
    line_step = 18

    text_color = preview_text_color(
        image,
    )

    for line in lines:
        cv2.putText(
            image,
            line,
            (x, y),
            font,
            font_scale,
            text_color,
            thickness,
            cv2.LINE_AA,
        )
        y += line_step

def show_roi_preview(
    frame: np.ndarray,
    bounds: tuple[int, int, int, int],
    *,
    trial: int,
    total_trials: int,
    round_number: int,
    phase: str,
    ct: int,
    status: str,
    metrics: tuple[float, float, float, float] | None = None,
) -> None:
    roi = extract_roi(
        frame,
        bounds,
    )

    # Draw only on a copy: the pixels used for numerical calibration remain
    # completely untouched.
    display = roi.copy()

    lines = [
        f"Calibration {trial}/{total_trials} | Round {round_number}",
        f"{phase} | CT {ct} K | {status}",
    ]

    if metrics is not None:
        r_mean, g_mean, b_mean, distance = metrics
        lines.append(
            f"R {r_mean:.2f}  G {g_mean:.2f}  B {b_mean:.2f}  d {distance:.3f}"
        )

    lines.append("q / Esc: stop")

    draw_preview_text(
        display,
        lines,
    )

    cv2.imshow(
        PREVIEW_WINDOW_NAME,
        display,
    )

    key = cv2.waitKey(1) & 0xFF
    if key in (ord("q"), 27):
        raise KeyboardInterrupt



def settle_camera(
    cap: cv2.VideoCapture,
    seconds: float,
    minimum_frames: int,
    *,
    preview: bool = False,
    bounds: tuple[int, int, int, int] | None = None,
    trial: int = 1,
    total_trials: int = 1,
    round_number: int = 1,
    phase: str = "grid",
    ct: int = 0,
) -> tuple[float, int]:
    start = time.perf_counter()
    frames = 0

    while True:
        if preview:
            if bounds is None:
                raise RuntimeError(
                    "Preview requested without ROI bounds."
                )

            frame = read_frame(cap)
            show_roi_preview(
                frame,
                bounds,
                trial=trial,
                total_trials=total_trials,
                round_number=round_number,
                phase=phase,
                ct=ct,
                status="settling",
            )
        else:
            if not cap.grab():
                raise RuntimeError(
                    "Camera frame grab failed during settling."
                )

        frames += 1
        elapsed = time.perf_counter() - start

        if elapsed >= seconds and frames >= minimum_frames:
            return elapsed, frames

def measure_at_ct(
    cap: cv2.VideoCapture,
    device: str,
    ct: int,
    bounds: tuple[int, int, int, int],
    settle_s: float,
    settle_min_frames: int,
    measure_frames: int,
    evaluation: int,
    round_number: int,
    phase: str,
    *,
    fixed_gain_name: str | None = None,
    fixed_gain_value: int | None = None,
    preview: bool = False,
    trial: int = 1,
    total_trials: int = 1,
) -> Measurement:
    control_time = set_control(
        device,
        "white_balance_temperature",
        ct,
    )
    if fixed_gain_name is not None and fixed_gain_value is not None:
        control_time += set_control(
            device,
            fixed_gain_name,
            fixed_gain_value,
        )

    settle_time, settle_frames = settle_camera(
        cap,
        settle_s,
        settle_min_frames,
        preview=preview,
        bounds=bounds,
        trial=trial,
        total_trials=total_trials,
        round_number=round_number,
        phase=phase,
        ct=ct,
    )

    start_measure = time.perf_counter()
    frame_values: list[
        tuple[float, float, float, float, float, float, float]
    ] = []

    for frame_number in range(1, measure_frames + 1):
        frame = read_frame(cap)
        values = roi_metrics(
            frame,
            bounds,
        )
        frame_values.append(values)

        if preview:
            show_roi_preview(
                frame,
                bounds,
                trial=trial,
                total_trials=total_trials,
                round_number=round_number,
                phase=phase,
                ct=ct,
                status=f"measuring {frame_number}/{measure_frames}",
                metrics=(
                    values[0],
                    values[1],
                    values[2],
                    values[6],
                ),
            )

    measure_time = time.perf_counter() - start_measure

    values = np.asarray(frame_values, dtype=np.float64)

    r_mean = float(np.mean(values[:, 0]))
    g_mean = float(np.mean(values[:, 1]))
    b_mean = float(np.mean(values[:, 2]))

    abs_rg = abs(r_mean - g_mean)
    abs_rb = abs(r_mean - b_mean)
    abs_gb = abs(g_mean - b_mean)
    distance = (abs_rg + abs_rb + abs_gb) / 3.0

    frame_distances = values[:, 6]

    # Hold the just-completed point on screen until the next frame arrives.
    # No extra camera frame is acquired here.
    if preview:
        roi_frame = frame
        show_roi_preview(
            roi_frame,
            bounds,
            trial=trial,
            total_trials=total_trials,
            round_number=round_number,
            phase=phase,
            ct=ct,
            status="point complete",
            metrics=(
                r_mean,
                g_mean,
                b_mean,
                distance,
            ),
        )

    return Measurement(
        evaluation=evaluation,
        round_number=round_number,
        phase=phase,
        ct=ct,
        r_mean=r_mean,
        g_mean=g_mean,
        b_mean=b_mean,
        abs_rg=abs_rg,
        abs_rb=abs_rb,
        abs_gb=abs_gb,
        distance=distance,
        frame_distance_mean=float(np.mean(frame_distances)),
        frame_distance_std=(
            float(np.std(frame_distances, ddof=1))
            if measure_frames > 1
            else 0.0
        ),
        settle_time_s=settle_time,
        settle_frames=settle_frames,
        measure_time_s=measure_time,
        control_time_s=control_time,
    )

def control_index_to_value(
    index: int,
    minimum: int,
    step: int,
) -> int:
    return minimum + index * step


def round_half_up(
    value: float,
) -> int:
    # CT control indices are non-negative. Half-up avoids Python's
    # bankers-rounding when an arithmetic mean lands exactly at x.5.
    return int(math.floor(value + 0.5))


def midpoint_index(
    lower_index: int,
    upper_index: int,
) -> int:
    return round_half_up(
        (lower_index + upper_index) / 2.0
    )


def centered_index_range(
    target_index: int,
    desired_span: int,
    max_index: int,
) -> tuple[int, int]:
    """
    Center a scan range on target_index whenever hardware limits allow it.

    At the global CT limits the range is shifted inward so that its requested
    span is retained whenever possible.
    """
    desired_span = max(
        0,
        min(desired_span, max_index),
    )

    half_low = desired_span // 2
    half_high = desired_span - half_low

    lower = target_index - half_low
    upper = target_index + half_high

    if lower < 0:
        upper += -lower
        lower = 0

    if upper > max_index:
        lower -= upper - max_index
        upper = max_index

    lower = max(0, lower)
    upper = min(max_index, upper)

    actual_span = upper - lower
    if actual_span < desired_span:
        missing = desired_span - actual_span

        if lower == 0:
            upper = min(
                max_index,
                upper + missing,
            )
        elif upper == max_index:
            lower = max(
                0,
                lower - missing,
            )

    return lower, upper


def make_grid_indices(
    lower_index: int,
    upper_index: int,
    intervals: int,
) -> list[int]:
    span = upper_index - lower_index

    if span <= 0:
        return [lower_index]

    if span <= intervals:
        return list(range(lower_index, upper_index + 1))

    raw = np.linspace(
        lower_index,
        upper_index,
        intervals + 1,
    )
    rounded = np.rint(raw).astype(int)

    result: list[int] = []
    for value in rounded:
        value = int(value)
        if not result or value != result[-1]:
            result.append(value)

    result[0] = lower_index
    result[-1] = upper_index

    return result


def best_measurement(
    measurements: list[Measurement],
) -> Measurement:
    return min(
        measurements,
        key=lambda item: (item.distance, item.ct),
    )


def mean_measurement(
    measurements: list[Measurement],
    *,
    phase: str,
) -> Measurement:
    """
    Combine equal-weight measurements made at the same CT.

    This is used for the final bi result: up and down are treated as two
    equally weighted observations of one calibration result. RGB means are
    averaged first and d is then recomputed from those combined RGB means.
    """
    if not measurements:
        raise ValueError("At least one measurement is required.")

    ct_values = {item.ct for item in measurements}
    if len(ct_values) != 1:
        raise ValueError(
            "Mean measurement requires all inputs to have the same CT."
        )

    round_values = {
        item.round_number
        for item in measurements
    }
    if len(round_values) != 1:
        raise ValueError(
            "Mean measurement requires all inputs to be from the same round."
        )

    r_mean = float(np.mean(
        [item.r_mean for item in measurements]
    ))
    g_mean = float(np.mean(
        [item.g_mean for item in measurements]
    ))
    b_mean = float(np.mean(
        [item.b_mean for item in measurements]
    ))

    abs_rg = abs(r_mean - g_mean)
    abs_rb = abs(r_mean - b_mean)
    abs_gb = abs(g_mean - b_mean)
    distance = (
        abs_rg + abs_rb + abs_gb
    ) / 3.0

    return Measurement(
        evaluation=max(
            item.evaluation
            for item in measurements
        ),
        round_number=measurements[0].round_number,
        phase=phase,
        ct=measurements[0].ct,
        r_mean=r_mean,
        g_mean=g_mean,
        b_mean=b_mean,
        abs_rg=abs_rg,
        abs_rb=abs_rb,
        abs_gb=abs_gb,
        distance=distance,
        frame_distance_mean=float(np.mean(
            [
                item.frame_distance_mean
                for item in measurements
            ]
        )),
        frame_distance_std=float(np.mean(
            [
                item.frame_distance_std
                for item in measurements
            ]
        )),
        settle_time_s=float(sum(
            item.settle_time_s
            for item in measurements
        )),
        settle_frames=int(sum(
            item.settle_frames
            for item in measurements
        )),
        measure_time_s=float(sum(
            item.measure_time_s
            for item in measurements
        )),
        control_time_s=float(sum(
            item.control_time_s
            for item in measurements
        )),
    )


def write_measurement_log_line(measurement: Measurement) -> str:
    return (
        f"{measurement.evaluation:4d}  "
        f"round={measurement.round_number:02d}  "
        f"{measurement.phase:<10s}  "
        f"CT={measurement.ct:6d}  "
        f"R={measurement.r_mean:9.3f}  "
        f"G={measurement.g_mean:9.3f}  "
        f"B={measurement.b_mean:9.3f}  "
        f"|RG|={measurement.abs_rg:9.3f}  "
        f"|RB|={measurement.abs_rb:9.3f}  "
        f"|GB|={measurement.abs_gb:9.3f}  "
        f"d={measurement.distance:9.3f}"
    )


def hierarchical_search(
    cap: cv2.VideoCapture,
    device: str,
    ct_info: ControlInfo,
    bounds: tuple[int, int, int, int],
    intervals: int,
    settle_s: float,
    settle_min_frames: int,
    measure_frames: int,
    verbose: bool,
    log_lines: list[str],
    scan_mode: str,
    *,
    fixed_gain_name: str | None = None,
    fixed_gain_value: int | None = None,
    preview: bool = False,
    trial: int = 1,
    total_trials: int = 1,
) -> tuple[
    list[Measurement],
    Measurement,
    int,
    list[RoundResult],
]:
    if (
        ct_info.minimum is None
        or ct_info.maximum is None
        or ct_info.step is None
    ):
        raise RuntimeError(
            "white_balance_temperature min/max/step are unavailable."
        )

    if scan_mode not in {"up", "down", "bi"}:
        raise ValueError(
            f"Unknown scan mode: {scan_mode}"
        )

    ct_min = ct_info.minimum
    ct_max = ct_info.maximum
    ct_step = ct_info.step

    if ct_step <= 0:
        raise RuntimeError("Invalid white-balance temperature step.")

    max_index = (ct_max - ct_min) // ct_step

    lower_index = 0
    upper_index = max_index

    # First target before any measurements: midpoint of the full hardware
    # range. For the C920 2000...6500 K range this is 4250 K.
    target_index = midpoint_index(
        lower_index,
        upper_index,
    )

    all_measurements: list[Measurement] = []
    round_results: list[RoundResult] = []

    evaluation_counter = 0
    round_number = 0

    def evaluate_index(
        index: int,
        current_round: int,
        phase: str,
    ) -> Measurement:
        nonlocal evaluation_counter

        ct = control_index_to_value(
            index,
            ct_min,
            ct_step,
        )

        # Every round and every direction is measured again from the camera.
        evaluation_counter += 1

        measurement = measure_at_ct(
            cap=cap,
            device=device,
            ct=ct,
            bounds=bounds,
            settle_s=settle_s,
            settle_min_frames=settle_min_frames,
            measure_frames=measure_frames,
            evaluation=evaluation_counter,
            round_number=current_round,
            phase=phase,
            fixed_gain_name=fixed_gain_name,
            fixed_gain_value=fixed_gain_value,
            preview=preview,
            trial=trial,
            total_trials=total_trials,
        )

        all_measurements.append(measurement)

        line = write_measurement_log_line(
            measurement
        )
        log_lines.append(line)

        if verbose:
            print(line)

        return measurement

    def prepare_scan(
        start_target_index: int,
        current_round: int,
        phase: str,
        direction: str,
    ) -> None:
        """
        Set and settle at the round target before every scan.

        In bi mode this happens once before the up scan and again before the
        down scan. Thus both directions start from exactly the same CT target
        rather than the second scan inheriting the first scan's endpoint.
        """
        start_target_ct = control_index_to_value(
            start_target_index,
            ct_min,
            ct_step,
        )

        control_time = set_control(
            device,
            "white_balance_temperature",
            start_target_ct,
        )
        if fixed_gain_name is not None and fixed_gain_value is not None:
            control_time += set_control(
                device,
                fixed_gain_name,
                fixed_gain_value,
            )
        settle_time, settle_frames = settle_camera(
            cap,
            settle_s,
            settle_min_frames,
            preview=preview,
            bounds=bounds,
            trial=trial,
            total_trials=total_trials,
            round_number=current_round,
            phase=f"target-{direction}",
            ct=start_target_ct,
        )

        log_lines.append(
            "Scan start: "
            f"round={current_round}, "
            f"phase={phase}, "
            f"direction={direction}, "
            f"target_CT={start_target_ct} K, "
            f"control_time={control_time:.6f} s, "
            f"settle_time={settle_time:.6f} s, "
            f"settle_frames={settle_frames}"
        )

    def scan_direction(
        indices: list[int],
        direction: str,
        current_round: int,
        phase: str,
        start_target_index: int,
    ) -> list[Measurement]:
        prepare_scan(
            start_target_index,
            current_round,
            phase,
            direction,
        )

        if direction == "up":
            ordered = indices
        elif direction == "down":
            ordered = list(reversed(indices))
        else:
            raise ValueError(
                f"Unknown scan direction: {direction}"
            )

        return [
            evaluate_index(
                index,
                current_round,
                f"{phase}-{direction}",
            )
            for index in ordered
        ]

    def run_round(
        indices: list[int],
        current_round: int,
        phase: str,
        start_target_index: int,
        lower_ct: int,
        upper_ct: int,
    ) -> tuple[int, RoundResult, Measurement | None]:
        up_best: Measurement | None = None
        down_best: Measurement | None = None
        directional_measurements: list[
            Measurement
        ] = []

        if scan_mode in {"up", "bi"}:
            up_measurements = scan_direction(
                indices,
                "up",
                current_round,
                phase,
                start_target_index,
            )
            directional_measurements.extend(
                up_measurements
            )
            up_best = best_measurement(
                up_measurements
            )

        if scan_mode in {"down", "bi"}:
            down_measurements = scan_direction(
                indices,
                "down",
                current_round,
                phase,
                start_target_index,
            )
            directional_measurements.extend(
                down_measurements
            )
            down_best = best_measurement(
                down_measurements
            )

        if scan_mode == "up":
            assert up_best is not None
            target_mean_ct = float(
                up_best.ct
            )
            result_target_index = (
                up_best.ct - ct_min
            ) // ct_step

        elif scan_mode == "down":
            assert down_best is not None
            target_mean_ct = float(
                down_best.ct
            )
            result_target_index = (
                down_best.ct - ct_min
            ) // ct_step

        else:
            assert up_best is not None
            assert down_best is not None

            up_index = (
                up_best.ct - ct_min
            ) // ct_step
            down_index = (
                down_best.ct - ct_min
            ) // ct_step

            target_mean_ct = (
                up_best.ct + down_best.ct
            ) / 2.0

            result_target_index = round_half_up(
                (up_index + down_index) / 2.0
            )

        result_target_ct = (
            control_index_to_value(
                result_target_index,
                ct_min,
                ct_step,
            )
        )

        delta = None
        if (
            up_best is not None
            and down_best is not None
        ):
            delta = (
                up_best.ct
                - down_best.ct
            )

        round_result = RoundResult(
            round_number=current_round,
            phase=phase,
            lower_ct=lower_ct,
            upper_ct=upper_ct,
            start_target_ct=(
                control_index_to_value(
                    start_target_index,
                    ct_min,
                    ct_step,
                )
            ),
            up_min_ct=(
                up_best.ct
                if up_best is not None
                else None
            ),
            up_min_d=(
                up_best.distance
                if up_best is not None
                else None
            ),
            down_min_ct=(
                down_best.ct
                if down_best is not None
                else None
            ),
            down_min_d=(
                down_best.distance
                if down_best is not None
                else None
            ),
            target_mean_ct=target_mean_ct,
            target_ct=result_target_ct,
            delta_up_down_ct=delta,
        )
        round_results.append(
            round_result
        )

        if up_best is not None:
            print(
                f"  up minimum:   CT={up_best.ct} K, "
                f"d={up_best.distance:.6f}"
            )
            log_lines.append(
                f"Up minimum: CT={up_best.ct} K, "
                f"d={up_best.distance:.10f}"
            )

        if down_best is not None:
            print(
                f"  down minimum: CT={down_best.ct} K, "
                f"d={down_best.distance:.6f}"
            )
            log_lines.append(
                f"Down minimum: CT={down_best.ct} K, "
                f"d={down_best.distance:.10f}"
            )

        if scan_mode == "bi":
            assert delta is not None
            print(
                f"  target:       mean={target_mean_ct:.3f} K "
                f"-> {result_target_ct} K, "
                f"up-down={delta:+d} K"
            )
            log_lines.append(
                "Round target: "
                f"arithmetic_mean={target_mean_ct:.6f} K, "
                f"control_target={result_target_ct} K, "
                f"up_minus_down={delta:+d} K, "
                f"abs_delta={abs(delta)} K"
            )
        else:
            print(
                f"  target:       CT={result_target_ct} K"
            )
            log_lines.append(
                f"Round target: CT={result_target_ct} K"
            )

        representative: Measurement | None = None

        if phase == "final":
            # The final scan is exhaustive at native CT step, therefore the
            # target CT is guaranteed to have been actually measured.
            target_measurements = [
                item
                for item in directional_measurements
                if item.ct == result_target_ct
            ]

            if not target_measurements:
                raise RuntimeError(
                    "Final CT target was not measured in final "
                    "exhaustive scan."
                )

            if scan_mode == "bi":
                if len(target_measurements) != 2:
                    raise RuntimeError(
                        "Bi final target must have exactly one up and one "
                        "down measurement."
                    )

                # Locked bi semantics: up and down have equal weight. Do not
                # choose whichever direction happens to have the lower d.
                # Average RGB first and recompute d from the combined means.
                representative = mean_measurement(
                    target_measurements,
                    phase="final-bi-mean",
                )
            else:
                if len(target_measurements) != 1:
                    raise RuntimeError(
                        "One-direction final target must have exactly one "
                        "measurement."
                    )
                representative = target_measurements[0]

        return (
            result_target_index,
            round_result,
            representative,
        )

    while True:
        span_indices = (
            upper_index - lower_index
        )

        lower_ct = control_index_to_value(
            lower_index,
            ct_min,
            ct_step,
        )
        upper_ct = control_index_to_value(
            upper_index,
            ct_min,
            ct_step,
        )
        start_target_ct = (
            control_index_to_value(
                target_index,
                ct_min,
                ct_step,
            )
        )

        if span_indices <= intervals:
            round_number += 1
            indices = list(
                range(
                    lower_index,
                    upper_index + 1,
                )
            )

            print(
                f"Final scan: {lower_ct}...{upper_ct} K "
                f"(step {ct_step} K, {len(indices)} points), "
                f"target={start_target_ct} K, "
                f"mode={scan_mode}"
            )

            log_lines.append("")
            log_lines.append(
                "Final exhaustive scan: "
                f"{lower_ct}...{upper_ct} K, "
                f"step={ct_step} K, "
                f"target={start_target_ct} K, "
                f"mode={scan_mode}"
            )

            (
                target_index,
                _,
                representative,
            ) = run_round(
                indices,
                round_number,
                "final",
                target_index,
                lower_ct,
                upper_ct,
            )

            if representative is None:
                raise RuntimeError(
                    "Final scan did not produce a "
                    "representative measurement."
                )

            return (
                all_measurements,
                representative,
                round_number,
                round_results,
            )

        round_number += 1

        grid_indices = make_grid_indices(
            lower_index,
            upper_index,
            intervals,
        )

        nominal_interval_indices = (
            (upper_index - lower_index)
            / intervals
        )
        nominal_interval_ct = (
            nominal_interval_indices
            * ct_step
        )

        print(
            f"Round {round_number}: "
            f"{lower_ct}...{upper_ct} K, "
            f"{len(grid_indices)} points, "
            f"interval ~{nominal_interval_ct:g} K, "
            f"target={start_target_ct} K, "
            f"mode={scan_mode}"
        )

        log_lines.append("")
        log_lines.append(
            f"Round {round_number}: "
            f"range={lower_ct}...{upper_ct} K, "
            f"points={len(grid_indices)}, "
            f"nominal_interval={nominal_interval_ct:g} K, "
            f"start_target={start_target_ct} K, "
            f"mode={scan_mode}"
        )

        (
            target_index,
            _,
            _,
        ) = run_round(
            grid_indices,
            round_number,
            "grid",
            target_index,
            lower_ct,
            upper_ct,
        )

        # Next range width = one tenth of current range, centered on the new
        # target except where a hardware CT boundary forces a shift.
        refinement_span = max(
            1,
            round_half_up(
                span_indices / intervals
            ),
        )

        new_lower, new_upper = (
            centered_index_range(
                target_index,
                refinement_span,
                max_index,
            )
        )

        if (
            new_lower == lower_index
            and new_upper == upper_index
        ):
            raise RuntimeError(
                "Search range did not shrink; aborting to "
                "avoid an infinite loop."
            )

        lower_index = new_lower
        upper_index = new_upper


def save_rounds_csv(
    path: Path,
    round_results: list[RoundResult],
) -> None:
    fields = [
        "round",
        "phase",
        "range_low_K",
        "range_high_K",
        "start_target_K",
        "up_min_CT_K",
        "up_min_d",
        "down_min_CT_K",
        "down_min_d",
        "target_mean_K",
        "target_CT_K",
        "up_minus_down_K",
        "abs_up_minus_down_K",
    ]

    with path.open(
        "w",
        newline="",
        encoding="utf-8",
    ) as file:
        writer = csv.DictWriter(
            file,
            fieldnames=fields,
        )
        writer.writeheader()

        for item in round_results:
            writer.writerow({
                "round": item.round_number,
                "phase": item.phase,
                "range_low_K": item.lower_ct,
                "range_high_K": item.upper_ct,
                "start_target_K": item.start_target_ct,
                "up_min_CT_K": (
                    item.up_min_ct
                    if item.up_min_ct is not None
                    else ""
                ),
                "up_min_d": (
                    item.up_min_d
                    if item.up_min_d is not None
                    else ""
                ),
                "down_min_CT_K": (
                    item.down_min_ct
                    if item.down_min_ct is not None
                    else ""
                ),
                "down_min_d": (
                    item.down_min_d
                    if item.down_min_d is not None
                    else ""
                ),
                "target_mean_K": item.target_mean_ct,
                "target_CT_K": item.target_ct,
                "up_minus_down_K": (
                    item.delta_up_down_ct
                    if item.delta_up_down_ct is not None
                    else ""
                ),
                "abs_up_minus_down_K": (
                    abs(item.delta_up_down_ct)
                    if item.delta_up_down_ct is not None
                    else ""
                ),
            })


def save_measurements_csv(
    path: Path,
    measurements: list[Measurement],
) -> None:
    """
    Save every actual measurement as its own CSV row.

    Repeated CT values from different optimization rounds are intentionally
    preserved as separate rows. Averaging repeated CT values is done only for
    visualization, never in the raw measurement CSV.
    """
    fields = [
        "evaluation",
        "round",
        "phase",
        "ct_K",
        "R_mean",
        "G_mean",
        "B_mean",
        "ABS_RG",
        "ABS_RB",
        "ABS_GB",
        "distance_d",
        "frame_distance_mean",
        "frame_distance_std",
        "control_time_s",
        "settle_time_s",
        "settle_frames",
        "measure_time_s",
    ]

    with path.open(
        "w",
        newline="",
        encoding="utf-8",
    ) as file:
        writer = csv.DictWriter(
            file,
            fieldnames=fields,
        )
        writer.writeheader()

        for item in measurements:
            writer.writerow({
                "evaluation": item.evaluation,
                "round": item.round_number,
                "phase": item.phase,
                "ct_K": item.ct,
                "R_mean": item.r_mean,
                "G_mean": item.g_mean,
                "B_mean": item.b_mean,
                "ABS_RG": item.abs_rg,
                "ABS_RB": item.abs_rb,
                "ABS_GB": item.abs_gb,
                "distance_d": item.distance,
                "frame_distance_mean": item.frame_distance_mean,
                "frame_distance_std": item.frame_distance_std,
                "control_time_s": item.control_time_s,
                "settle_time_s": item.settle_time_s,
                "settle_frames": item.settle_frames,
                "measure_time_s": item.measure_time_s,
            })

def measurement_rows_sorted(
    measurements: list[Measurement],
) -> list[Measurement]:
    return sorted(
        measurements,
        key=lambda item: (item.ct, item.evaluation),
    )


def aggregate_measurements_by_ct(
    measurements: list[Measurement],
) -> list[dict[str, float | int]]:
    """
    Average repeated measurements made at the same CT.

    Every optimization round remains an independent measurement series during
    acquisition. Aggregation is only for visualization: if a CT was measured
    on two or more rounds, the plotted point is the arithmetic mean of all
    measurements at that CT.
    """
    groups: dict[int, list[Measurement]] = {}

    for item in measurements:
        groups.setdefault(item.ct, []).append(item)

    aggregated: list[dict[str, float | int]] = []

    for ct in sorted(groups):
        items = groups[ct]

        aggregated.append({
            "ct": ct,
            "n": len(items),
            "r_mean": float(np.mean([item.r_mean for item in items])),
            "g_mean": float(np.mean([item.g_mean for item in items])),
            "b_mean": float(np.mean([item.b_mean for item in items])),
            "abs_rg": float(np.mean([item.abs_rg for item in items])),
            "abs_rb": float(np.mean([item.abs_rb for item in items])),
            "abs_gb": float(np.mean([item.abs_gb for item in items])),
            "distance": float(np.mean([item.distance for item in items])),
        })

    return aggregated


def save_distance_figure(
    path: Path,
    measurements: list[Measurement],
    optimum: Measurement,
    show: bool,
) -> None:
    data = aggregate_measurements_by_ct(measurements)

    x = np.asarray([int(item["ct"]) for item in data])
    y = np.asarray([float(item["distance"]) for item in data])

    optimum_point = next(
        item for item in data
        if int(item["ct"]) == optimum.ct
    )
    optimum_y = float(optimum_point["distance"])

    fig, ax = plt.subplots()
    ax.plot(x, y, marker="o", markersize=3)
    ax.plot(
        optimum.ct,
        optimum_y,
        marker="o",
        markersize=7,
        linestyle="none",
    )
    ax.axvline(
        optimum.ct,
        linestyle=":",
        linewidth=1,
    )

    # Keep the result out of the data area. The only common geometric feature
    # of all optimization curves is a global minimum, so a fixed annotation
    # beside the minimum can easily overlap the curve.
    ax.set_title(
        "RGB mean distance\n"
        f"Optimal CT = {optimum.ct} K, mean d = {optimum_y:.3f}"
    )
    ax.set_xlabel("Color temperature (K)")
    ax.set_ylabel("Distance d")
    ax.set_xlim(min(x), max(x))
    ax.set_ylim(bottom=0)

    fig.tight_layout()
    fig.savefig(path, dpi=300)

    if show:
        plt.show()

    plt.close(fig)

def save_rgb_figure(
    path: Path,
    measurements: list[Measurement],
    optimum: Measurement,
    show: bool,
) -> None:
    data = aggregate_measurements_by_ct(measurements)

    x = np.asarray([int(item["ct"]) for item in data])
    r = np.asarray([float(item["r_mean"]) for item in data])
    g = np.asarray([float(item["g_mean"]) for item in data])
    b = np.asarray([float(item["b_mean"]) for item in data])

    fig, ax = plt.subplots()
    ax.plot(x, r, marker="o", markersize=3, label="R mean")
    ax.plot(x, g, marker="o", markersize=3, label="G mean")
    ax.plot(x, b, marker="o", markersize=3, label="B mean")

    ax.axvline(
        optimum.ct,
        linestyle=":",
        linewidth=1,
    )

    ax.set_title("RGB mean values")
    ax.set_xlabel("Color temperature (K)")
    ax.set_ylabel("RGB mean value")
    ax.set_xlim(min(x), max(x))
    ax.legend()

    fig.tight_layout()
    fig.savefig(path, dpi=300)

    if show:
        plt.show()

    plt.close(fig)

def save_pairwise_figure(
    path: Path,
    measurements: list[Measurement],
    optimum: Measurement,
    show: bool,
) -> None:
    data = aggregate_measurements_by_ct(measurements)

    x = np.asarray([int(item["ct"]) for item in data])
    rg = np.asarray([float(item["abs_rg"]) for item in data])
    rb = np.asarray([float(item["abs_rb"]) for item in data])
    gb = np.asarray([float(item["abs_gb"]) for item in data])

    fig, ax = plt.subplots()
    ax.plot(x, rg, marker="o", markersize=3, label="|R-G|")
    ax.plot(x, rb, marker="o", markersize=3, label="|R-B|")
    ax.plot(x, gb, marker="o", markersize=3, label="|G-B|")

    ax.axvline(
        optimum.ct,
        linestyle=":",
        linewidth=1,
    )

    ax.set_title("RGB mean absolute distances")
    ax.set_xlabel("Color temperature (K)")
    ax.set_ylabel("Absolute RGB mean difference")
    ax.set_xlim(min(x), max(x))
    ax.set_ylim(bottom=0)
    ax.legend()

    fig.tight_layout()
    fig.savefig(path, dpi=300)

    if show:
        plt.show()

    plt.close(fig)


def save_round_ct_figure(
    path: Path,
    round_results: list[RoundResult],
    scan_mode: str,
    show: bool,
) -> None:
    rounds = np.asarray(
        [
            item.round_number
            for item in round_results
        ],
        dtype=int,
    )
    targets = np.asarray(
        [
            item.target_ct
            for item in round_results
        ],
        dtype=np.float64,
    )

    fig, ax = plt.subplots()

    if scan_mode == "bi":
        up = np.asarray(
            [
                float(item.up_min_ct)
                for item in round_results
            ],
            dtype=np.float64,
        )
        down = np.asarray(
            [
                float(item.down_min_ct)
                for item in round_results
            ],
            dtype=np.float64,
        )

        ax.plot(
            rounds,
            up,
            marker="o",
            label="Up minimum",
        )
        ax.plot(
            rounds,
            down,
            marker="o",
            label="Down minimum",
        )
        ax.plot(
            rounds,
            targets,
            marker="o",
            label="CT target",
        )
        ax.legend()
    else:
        label = (
            "Up minimum / CT target"
            if scan_mode == "up"
            else "Down minimum / CT target"
        )
        ax.plot(
            rounds,
            targets,
            marker="o",
            label=label,
        )
        ax.legend()

    ax.set_title(
        "Color temperature by optimization round"
    )
    ax.set_xlabel("Round")
    ax.set_ylabel("Color temperature (K)")
    ax.set_xticks(rounds)

    plotted = list(targets)
    if scan_mode == "bi":
        plotted.extend(up)
        plotted.extend(down)

    if plotted:
        values = np.asarray(
            plotted,
            dtype=np.float64,
        )
        margin = max(
            1.0,
            0.05
            * max(
                1.0,
                float(np.ptp(values)),
            ),
        )
        ax.set_ylim(
            float(np.min(values)) - margin,
            float(np.max(values)) + margin,
        )

    fig.tight_layout()
    fig.savefig(
        path,
        dpi=300,
    )

    if show:
        plt.show()

    plt.close(fig)


def load_calibration_roi(path: Path) -> dict | None:
    """Load the authoritative working-directory ROI before opening a stream."""
    if not path.exists() and not path.is_symlink():
        return None
    try:
        from roi_common import load_roi
    except ImportError as exc:
        raise RuntimeError(
            "roi.json requires roi_common.py from the camera-tools checkpoint "
            "20260913 (or a compatible newer version) alongside this script."
        ) from exc
    return load_roi(path)


def roi_matches_aspect(data: dict, width: int, height: int) -> bool:
    # Compare source image aspect ratios, never the cropped ROI aspect ratio.
    source = data["image"]
    return width * source["height"] == height * source["width"]


def resolve_json_roi(
    data: dict, frame_width: int, frame_height: int,
) -> tuple[tuple[int, int, int, int], str]:
    """Resolve validated inclusive ROI coordinates to (x, y, width, height)."""
    from roi_common import create_roi

    source = data["image"]
    if not roi_matches_aspect(data, frame_width, frame_height):
        raise RuntimeError(
            f"roi.json source {source['width']}x{source['height']} and capture "
            f"{frame_width}x{frame_height} have different aspect ratios; "
            "create a new ROI for this capture mode."
        )
    if (source["width"], source["height"]) == (frame_width, frame_height):
        absolute = data["roi"]["absolute"]
        x0, y0 = absolute["x0"], absolute["y0"]
        width = absolute["x1"] - x0 + 1
        height = absolute["y1"] - y0 + 1
        method = "absolute"
    else:
        relative = data["roi"]["relative"]
        # Round half up, matching the camera tools' pixel mapping convention.
        x0 = math.floor(relative["x0"] * frame_width + 0.5)
        y0 = math.floor(relative["y0"] * frame_height + 0.5)
        width = max(1, math.floor(relative["width"] * frame_width + 0.5))
        height = max(1, math.floor(relative["height"] * frame_height + 0.5))
        method = f"relative from {source['width']}x{source['height']}"
    resolved = create_roi(
        frame_width, frame_height, x0, y0, width, height, adjustment="grow",
    )
    absolute = resolved["roi"]["absolute"]
    bounds = tuple(absolute[key] for key in ("x0", "y0", "width", "height"))
    parity = "; even grow" if resolved["selection"]["adjusted"] else ""
    description = (
        f"roi.json {method}{parity}: {bounds[2]}x{bounds[3]} "
        f"at ({bounds[0]}, {bounds[1]})"
    )
    return bounds, description


def resolve_requested_roi(
    args: argparse.Namespace,
) -> tuple[int | None, int | None, str, bool]:
    if args.mode < 0 or args.mode >= len(ROI_MODES):
        raise ValueError(
            f"ROI mode must be 0-{len(ROI_MODES)-1}."
        )

    if (
        (args.roi_width is None)
        != (args.roi_height is None)
    ):
        raise ValueError(
            "--roi-width and --roi-height must be used together."
        )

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

    return (
        roi[0],
        roi[1],
        f"mode {args.mode}: {ROI_MODE_NAMES[args.mode]}",
        False,
    )




def round_ct_to_control_step(
    value: float,
    minimum: int,
    maximum: int,
    step: int,
) -> int:
    if step <= 0:
        raise ValueError("CT step must be positive.")

    raw_index = (value - minimum) / step
    index = int(np.floor(raw_index + 0.5))
    result = minimum + index * step

    return min(maximum, max(minimum, result))


def calculate_trial_statistics(
    results: list[TrialResult],
) -> dict[str, float | int | str | None]:
    values = np.asarray(
        [result.optimum_ct for result in results],
        dtype=np.float64,
    )
    n = len(values)

    if n < 2:
        raise ValueError(
            "Repeated-calibration statistics require at least two results."
        )

    mean = float(np.mean(values))
    minimum = float(np.min(values))
    maximum = float(np.max(values))
    median = float(np.median(values))

    std = float(np.std(values, ddof=1))
    sem = std / math.sqrt(n)

    if n < 30:
        method = "Student's t-distribution"
        critical = float(
            student_t.ppf(
                0.975,
                df=n - 1,
            )
        )
    else:
        method = "Normal distribution"
        critical = float(norm.ppf(0.975))

    half_width = critical * sem

    return {
        "N": n,
        "mean": mean,
        "std": std,
        "sem": sem,
        "min": minimum,
        "max": maximum,
        "median": median,
        "ci_low": mean - half_width,
        "ci_high": mean + half_width,
        "confidence": 0.95,
        "method": method,
    }


def save_trials_csv(
    path: Path,
    results: list[TrialResult],
) -> None:
    fields = [
        "trial",
        "optimal_CT_K",
        "result_d",
        "minimum_d",
        "R_mean",
        "G_mean",
        "B_mean",
        "verification_d",
        "rounds",
        "samples",
        "time_s",
        "trial_dir",
    ]

    with path.open(
        "w",
        newline="",
        encoding="utf-8",
    ) as file:
        writer = csv.DictWriter(
            file,
            fieldnames=fields,
        )
        writer.writeheader()

        for result in results:
            writer.writerow({
                "trial": result.trial,
                "optimal_CT_K": result.optimum_ct,
                "result_d": result.result_d,
                "minimum_d": result.minimum_d,
                "R_mean": result.r_mean,
                "G_mean": result.g_mean,
                "B_mean": result.b_mean,
                "verification_d": result.verification_d,
                "rounds": result.rounds,
                "samples": result.samples,
                "time_s": result.time_s,
                "trial_dir": str(result.trial_dir),
            })


def select_trial_xticks(
    n: int,
    max_labels: int = 12,
) -> np.ndarray:
    """Return readable integer tick positions for repeated-calibration plots.

    Every calibration is still plotted. Only the x-axis labels are thinned.
    For small N every calibration is labelled; for larger N a 1/2/5 x 10^k
    step is selected so the axis has at most roughly ``max_labels`` labels.
    The first and last calibration are always labelled.
    """
    if n < 1:
        return np.asarray([], dtype=int)

    if n <= max_labels:
        return np.arange(1, n + 1, dtype=int)

    required_step = (n - 1) / max(1, max_labels - 1)
    magnitude = 10 ** math.floor(math.log10(required_step))

    step = None
    for multiplier in (1, 2, 5, 10):
        candidate = int(multiplier * magnitude)
        if candidate >= required_step:
            step = max(1, candidate)
            break

    if step is None:
        step = max(1, int(math.ceil(required_step)))

    ticks = [1]
    ticks.extend(range(step, n + 1, step))

    if ticks[-1] != n:
        # Keep the last calibration visible without creating two labels almost
        # on top of each other near the right edge.
        if n - ticks[-1] <= max(1, step // 2):
            ticks[-1] = n
        else:
            ticks.append(n)

    return np.asarray(sorted(set(ticks)), dtype=int)


def save_trials_ct_figure(
    path: Path,
    results: list[TrialResult],
    statistics: dict[str, float | int | str | None],
    show: bool,
) -> None:
    trials = np.asarray(
        [result.trial for result in results],
        dtype=int,
    )
    ct_values = np.asarray(
        [result.optimum_ct for result in results],
        dtype=np.float64,
    )

    fig, ax = plt.subplots()

    ax.plot(
        trials,
        ct_values,
        marker="o",
        linestyle="none",
        label="Optimal CT",
    )

    mean = float(statistics["mean"])
    ax.axhline(
        mean,
        linewidth=1,
        label="Mean",
    )

    ci_low = statistics["ci_low"]
    ci_high = statistics["ci_high"]

    if ci_low is not None and ci_high is not None:
        ax.axhline(
            float(ci_low),
            linestyle=":",
            linewidth=1,
            label="95 % CI",
        )
        ax.axhline(
            float(ci_high),
            linestyle=":",
            linewidth=1,
        )

    ax.set_title(
        f"Optimal color temperature, N = {len(results)}"
    )
    ax.set_xlabel("Calibration")
    ax.set_ylabel("Optimal CT (K)")
    ax.set_xlim(0.5, len(results) + 0.5)
    ax.set_xticks(select_trial_xticks(len(results)))
    ax.legend()

    fig.tight_layout()
    fig.savefig(path, dpi=300)

    if show:
        plt.show()

    plt.close(fig)


def save_trials_distribution_figure(
    path: Path,
    results: list[TrialResult],
    show: bool,
) -> None:
    values = np.asarray(
        [result.optimum_ct for result in results],
        dtype=int,
    )
    unique, counts = np.unique(
        values,
        return_counts=True,
    )

    if len(unique) > 1:
        spacing = float(np.min(np.diff(unique)))
        width = max(1.0, 0.8 * spacing)
    else:
        width = 1.0

    fig, ax = plt.subplots()
    ax.bar(
        unique,
        counts,
        width=width,
    )

    ax.set_title(
        f"Optimal CT distribution, N = {len(results)}"
    )
    ax.set_xlabel("Optimal CT (K)")
    ax.set_ylabel("Count")

    # Keep the x axis numeric so the physical spacing between CT values and
    # possible outliers remains visible. Do not force a tick at every observed
    # CT value: closely spaced integer temperatures would make the labels
    # overlap. Let a bounded integer locator choose a readable set instead.
    ax.xaxis.set_major_locator(
        mticker.MaxNLocator(
            nbins=8,
            integer=True,
        )
    )
    ax.yaxis.set_major_locator(
        mticker.MaxNLocator(
            integer=True,
            min_n_ticks=2,
        )
    )
    ax.set_ylim(bottom=0)

    fig.tight_layout()
    fig.savefig(path, dpi=300)

    if show:
        plt.show()

    plt.close(fig)


def trial_directory(
    run_dir: Path,
    trial: int,
) -> Path:
    path = run_dir / f"trial-{trial:03d}"
    path.mkdir()
    return path


def create_run_directory(
    parent: Path,
    timestamp: str,
) -> Path:
    """
    Create one directory for one calibration run.

    The original mapgains workflow used a YYYYMMDD-HHMMSS analysis directory
    so that files belonging to different runs did not mix in one directory.
    Use the same idea here. If a directory with the same timestamp already
    exists, append -01, -02, ... instead of overwriting it.
    """
    candidate = parent / timestamp

    if not candidate.exists():
        candidate.mkdir()
        return candidate

    counter = 1
    while True:
        candidate = parent / f"{timestamp}-{counter:02d}"
        if not candidate.exists():
            candidate.mkdir()
            return candidate
        counter += 1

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
        if args.measure < 1:
            raise ValueError("--measure must be >= 1.")
        if args.intervals < 2:
            raise ValueError("--intervals must be >= 2.")
        if args.trials < 1:
            raise ValueError("--trials must be >= 1.")
        if args.exposure is not None and (
            not math.isfinite(args.exposure) or args.exposure <= 0
        ):
            raise ValueError("--exposure must be a finite positive value in ms.")
        validate_run_name(args.name)

        output_dir = args.output_dir.expanduser().resolve()
        output_dir.mkdir(
            parents=True,
            exist_ok=True,
        )

        global _WINDOWS_CAMERA, _WINDOWS_CAPABILITIES
        if sys.platform == "win32":
            import camera_usb_windows

            helper_api = getattr(camera_usb_windows, "WINDOWS_HELPER_API", 0)
            if helper_api < 7:
                raise RuntimeError(
                    "camera_usb_windows.py is too old; install the "
                    "capability-enabled helper (API >= 3)."
                )

            _WINDOWS_CAMERA = _select_windows_camera(args)
            _WINDOWS_CAPABILITIES = (
                camera_usb_windows.get_control_capabilities(_WINDOWS_CAMERA)
            )
            if not _WINDOWS_CAPABILITIES:
                raise RuntimeError(
                    "DirectShow GetRange capabilities could not be read."
                )

            args.device = str(
                (_WINDOWS_CAMERA.get("_capture_target") or {}).get("index", "")
            )

        controls = parse_controls(args.device)

        ct_info = controls.get(
            "white_balance_temperature"
        )
        if ct_info is None:
            raise RuntimeError(
                "Camera does not expose a usable white-balance temperature control."
            )

        if (
            ct_info.minimum is None
            or ct_info.maximum is None
            or ct_info.step is None
        ):
            raise RuntimeError(
                "Could not read white-balance temperature min/max/step."
            )

        capture_modes = parse_capture_modes(
            args.device
        )

        if args.list_capture_modes:
            print_capture_modes(capture_modes)
            return 0

        roi_json_path = Path.cwd() / ROI_JSON_NAME
        roi_data = load_calibration_roi(roi_json_path)
        roi_json_present = roi_data is not None
        if roi_json_present:
            requested_roi_width = requested_roi_height = None
            max_mode = False
            if args.mode != 0 or args.roi_width is not None or args.roi_height is not None:
                print("WARNING: roi.json present; centered ROI options ignored.")
            capture_modes = [
                mode for mode in capture_modes
                if roi_matches_aspect(roi_data, mode.width, mode.height)
            ]
            if not filter_requested_capture_modes(capture_modes, args, None, None):
                source = roi_data["image"]
                raise RuntimeError(
                    f"No requested capture mode matches roi.json source aspect ratio "
                    f"({source['width']}x{source['height']}); select a compatible "
                    "capture mode or create a new ROI."
                )
        else:
            (
                requested_roi_width,
                requested_roi_height,
                roi_description,
                max_mode,
            ) = resolve_requested_roi(args)

        selected_capture, capture_warning = (
            choose_capture_mode(
                capture_modes,
                args,
                requested_roi_width,
                requested_roi_height,
                max_mode=max_mode,
            )
        )

        cap = open_capture(
            args.device,
            selected_capture,
        )

        for _ in range(3):
            read_frame(cap)

        actual_mode = actual_capture_mode(cap)

        if actual_mode.width <= 0 or actual_mode.height <= 0:
            raise RuntimeError(
                "Invalid actual capture dimensions."
            )

        if (
            actual_mode.width != selected_capture.width
            or actual_mode.height != selected_capture.height
            or canonical_fourcc(actual_mode.fourcc)
            != canonical_fourcc(selected_capture.fourcc)
        ):
            raise RuntimeError(
                "Camera/OpenCV did not accept the selected capture mode. "
                f"Requested: {selected_capture.label}; "
                f"actual: {actual_mode.label}"
            )

        if roi_json_present:
            bounds, roi_description = resolve_json_roi(
                roi_data, actual_mode.width, actual_mode.height,
            )
            roi_width, roi_height = bounds[2:]
        else:
            if max_mode:
                roi_width = actual_mode.width
                roi_height = actual_mode.height
                roi_description = (
                    f"MAX full frame "
                    f"{roi_width}x{roi_height}"
                )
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

        if args.preview:
            init_preview_window(
                roi_width,
                roi_height,
            )

        auto_wb_name = disable_auto_wb(
            args.device,
            controls,
        )

        if auto_wb_name is None:
            raise RuntimeError(
                "No supported automatic white-balance control "
                "was found. Manual CT calibration cannot be "
                "guaranteed."
            )

        controls = parse_controls(args.device)
        ct_info = controls["white_balance_temperature"]

        if sys.platform == "win32":
            print(
                f"DirectShow CT range: {ct_info.minimum}...{ct_info.maximum} K "
                f"(driver step {ct_info.step} K)"
            )

        assert ct_info.minimum is not None
        assert ct_info.maximum is not None
        assert ct_info.step is not None

        gain_info: ControlInfo | None = None
        fixed_gain_initial_actual: int | None = None

        if args.gain is not None:
            gain_info = find_control(controls, GAIN_CONTROL_CANDIDATES)
            if gain_info is None:
                if IS_WINDOWS:
                    raise RuntimeError(
                        "--gain requested, but the selected DirectShow camera "
                        "does not expose a manually lockable gain control."
                    )
                raise RuntimeError(
                    "--gain requested but camera does not expose a V4L2 gain control."
                )
            validate_control_value(gain_info, args.gain, "Gain")
            set_control(args.device, gain_info.name, args.gain)

        exposure_info: ControlInfo | None = None
        auto_exposure_name: str | None = None
        auto_exposure_manual_value: int | None = None
        dynamic_framerate_name: str | None = None
        fixed_exposure_control: int | None = None
        fixed_exposure_actual_ms: float | None = None
        exposure_settle_time_s = 0.0
        exposure_settle_frames = 0

        if args.exposure is not None and sys.platform == "win32":
            import camera_usb_windows

            if not isinstance(_WINDOWS_CAPABILITIES.get("exposure"), dict):
                raise RuntimeError(
                    "--exposure requested but DirectShow does not report "
                    "an exposure control for this camera."
                )
            exposure_result = camera_usb_windows.set_exposure_ms(
                cap, args.exposure, _WINDOWS_CAPABILITIES
            )
            fixed_exposure_actual_ms = float(exposure_result["actual_ms"])

            exposure_settle_start = time.perf_counter()
            while True:
                read_frame(cap)
                exposure_settle_frames += 1
                elapsed = time.perf_counter() - exposure_settle_start
                if (
                    elapsed >= args.settle
                    and exposure_settle_frames >= args.settle_min_frames
                ):
                    break
            exposure_settle_time_s = (
                time.perf_counter() - exposure_settle_start
            )

        elif args.exposure is not None:
            exposure_info = find_control(controls, EXPOSURE_CONTROL_CANDIDATES)
            if exposure_info is None:
                raise RuntimeError(
                    "--exposure requested but camera does not expose "
                    "V4L2 exposure_time_absolute."
                )
            fixed_exposure_control = exposure_ms_to_control(
                exposure_info, args.exposure
            )

            auto_exposure_info = find_control(
                controls, AUTO_EXPOSURE_CANDIDATES
            )
            if auto_exposure_info is not None:
                auto_exposure_name = auto_exposure_info.name
                auto_exposure_manual_value = manual_exposure_value(
                    auto_exposure_info
                )
                set_control(
                    args.device,
                    auto_exposure_info.name,
                    auto_exposure_manual_value,
                )
                readback = get_control(args.device, auto_exposure_info.name)
                if readback not in (None, auto_exposure_manual_value):
                    raise RuntimeError(
                        f"Unable to set {auto_exposure_info.name} "
                        "to Manual Mode."
                    )

            controls = parse_controls(args.device)
            exposure_info = find_control(
                controls, EXPOSURE_CONTROL_CANDIDATES
            )
            assert exposure_info is not None
            if exposure_info.inactive:
                raise RuntimeError(
                    f"{exposure_info.name} remains inactive after "
                    "requesting fixed exposure."
                )

            dynamic_info = find_control(
                controls, DYNAMIC_FRAMERATE_CANDIDATES
            )
            if dynamic_info is not None:
                try:
                    set_control(args.device, dynamic_info.name, 1)
                    dynamic_framerate_name = dynamic_info.name
                except RuntimeError as exc:
                    print(
                        f"WARNING: Could not enable {dynamic_info.name}: {exc}"
                    )

            set_control(
                args.device,
                exposure_info.name,
                fixed_exposure_control,
            )
            exposure_readback = get_control(
                args.device, exposure_info.name
            )
            if exposure_readback is not None and (
                exposure_readback != fixed_exposure_control
            ):
                raise RuntimeError(
                    f"Camera reports {exposure_info.name}={exposure_readback} "
                    f"after setting {fixed_exposure_control}."
                )
            if exposure_readback is None:
                exposure_readback = fixed_exposure_control
            fixed_exposure_actual_ms = (
                exposure_readback * EXPOSURE_ABSOLUTE_MS
            )

            exposure_settle_start = time.perf_counter()
            while True:
                read_frame(cap)
                exposure_settle_frames += 1
                elapsed = time.perf_counter() - exposure_settle_start
                if (
                    elapsed >= args.settle
                    and exposure_settle_frames >= args.settle_min_frames
                ):
                    break
            exposure_settle_time_s = (
                time.perf_counter() - exposure_settle_start
            )

        elif args.gain is not None:
            # With gain-only operation, give the control the same normal
            # settling interval before the first calibration point.
            gain_settle_start = time.perf_counter()
            while True:
                read_frame(cap)
                exposure_settle_frames += 1
                elapsed = time.perf_counter() - gain_settle_start
                if (
                    elapsed >= args.settle
                    and exposure_settle_frames >= args.settle_min_frames
                ):
                    break
            exposure_settle_time_s = time.perf_counter() - gain_settle_start

        if args.gain is not None:
            assert gain_info is not None
            fixed_gain_initial_actual = get_control(args.device, gain_info.name)

        stamp = datetime.now().strftime(
            "%Y%m%d-%H%M%S"
        )
        if args.name is not None:
            stamp = f"{stamp}-{args.name}"

        run_dir = create_run_directory(
            output_dir,
            stamp,
        )

        trials_csv_path = (
            run_dir
            / f"{args.prefix}-trials.csv"
        )
        trials_log_path = (
            run_dir
            / f"{args.prefix}-trials.log"
        )
        trials_ct_fig_path = (
            run_dir
            / f"{args.prefix}-trials-ct.png"
        )
        trials_distribution_fig_path = (
            run_dir
            / f"{args.prefix}-trials-distribution.png"
        )


        print("AWB color-temperature calibration")
        print("=================================")
        print(f"Version:       {VERSION}")
        print(f"Device:        {args.device}")
        print(f"Capture:       {actual_mode.label}")
        print(
            f"ROI:           {roi_description} "
            f"({roi_width * roi_height} pixels)"
        )
        print(
            f"CT control:    {ct_info.minimum}..."
            f"{ct_info.maximum}, step={ct_info.step}"
        )
        print(
            f"Auto WB:       disabled via "
            f"{auto_wb_name}"
        )
        print(
            f"Settling:      >= {args.settle:.3f} s "
            f"and >= {args.settle_min_frames} frames"
        )
        print(
            f"Measure:       {args.measure} frames/CT"
        )
        print(
            f"Search:        {args.intervals} intervals, "
            f"{args.intervals + 1} grid points/round"
        )
        print(
            f"Scan mode:     {args.scan_mode}"
        )
        print(f"Trials:        {args.trials}")
        if args.exposure is None:
            print("Exposure:      camera AE / existing behavior")
        else:
            assert fixed_exposure_actual_ms is not None
            print(
                f"Exposure:      {fixed_exposure_actual_ms:.3f} ms fixed"
            )
        if args.gain is None:
            print("Gain:          camera/current behavior")
        else:
            print(
                f"Gain:          {args.gain} requested, "
                f"{fixed_gain_initial_actual if fixed_gain_initial_actual is not None else 'unknown'} "
                "current readback; fixed/reasserted"
            )
        print(
            f"Preview:       {'ROI window' if args.preview else 'off'}"
        )
        print(
            "Metric:        "
            "d = (|R-G| + |R-B| + |G-B|) / 3"
        )
        print(f"Output dir:    {run_dir}")

        if capture_warning:
            print(f"WARNING:       {capture_warning}")

        if roi_json_present:
            print(
                f"roi.json:      applied from {roi_json_path}"
            )
        else:
            print(
                "roi.json:      not found; centered ROI is used"
            )

        print()

        trial_results: list[TrialResult] = []
        total_start = time.perf_counter()

        for trial in range(1, args.trials + 1):
            if args.trials == 1:
                trial_dir = run_dir
            else:
                trial_dir = trial_directory(
                    run_dir,
                    trial,
                )

            csv_path = (
                trial_dir
                / f"{args.prefix}-data.csv"
            )
            log_path = (
                trial_dir
                / f"{args.prefix}.log"
            )
            distance_fig_path = (
                trial_dir
                / f"{args.prefix}-distance.png"
            )
            rgb_fig_path = (
                trial_dir
                / f"{args.prefix}-rgb.png"
            )
            pairwise_fig_path = (
                trial_dir
                / f"{args.prefix}-pairwise.png"
            )
            round_ct_fig_path = (
                trial_dir
                / f"{args.prefix}-ct-round.png"
            )
            rounds_csv_path = (
                trial_dir
                / f"{args.prefix}-rounds.csv"
            )

            if args.trials == 1:
                calibration_heading = "Calibration"
            else:
                calibration_heading = (
                    f"Calibration {trial}/{args.trials}"
                )

            print(calibration_heading)
            print("-" * len(calibration_heading))

            trial_log_lines: list[str] = [
                "AWB color-temperature calibration",
                "=================================",
                f"Version: {VERSION}",
                f"Date/time: {datetime.now().isoformat(timespec='seconds')}",
                *(
                    [f"Trial: {trial}/{args.trials}"]
                    if args.trials > 1
                    else []
                ),
                (
                f"Device: DirectShow "
                f"{(_WINDOWS_CAMERA.get('_capture_target') or {}).get('index')}: "
                f"{(_WINDOWS_CAMERA.get('_capture_target') or {}).get('name')}"
                if sys.platform == "win32" and _WINDOWS_CAMERA is not None
                else f"Device: {args.device}"
            ),
                f"Run directory: {run_dir}",
                *(
                    [f"Name: {args.name}"]
                    if args.name is not None
                    else []
                ),
                *(
                    [f"Trial directory: {trial_dir}"]
                    if args.trials > 1
                    else []
                ),
                f"Capture requested: {selected_capture.label}",
                f"Capture actual: {actual_mode.label}",
                f"Capture warning: {capture_warning}",
                f"ROI: {roi_description}",
                f"ROI bounds: x={bounds[0]}, y={bounds[1]}, "
                f"w={bounds[2]}, h={bounds[3]}",
                f"ROI pixels: {roi_width * roi_height}",
                f"roi.json present: {roi_json_present}",
                f"ROI source: {roi_json_path if roi_json_present else 'centered ROI'}",
                (
                    f"CT control: min={ct_info.minimum}, "
                    f"max={ct_info.maximum}, step={ct_info.step}, "
                    f"default={ct_info.default}"
                ),
                f"Auto WB control disabled: {auto_wb_name}",
                f"Fixed exposure requested: {args.exposure} ms",
                f"Fixed exposure control: {fixed_exposure_control}",
                f"Fixed exposure actual: {fixed_exposure_actual_ms} ms",
                f"Fixed gain requested: {args.gain}",
                f"Fixed gain control: {gain_info.name if gain_info is not None else None}",
                f"Fixed gain initial readback: {fixed_gain_initial_actual}",
                f"Auto exposure control: {auto_exposure_name}",
                f"Manual exposure menu value: {auto_exposure_manual_value}",
                f"Dynamic framerate control enabled: {dynamic_framerate_name}",
                f"Exposure settling time: {exposure_settle_time_s:.6f} s",
                f"Exposure settling frames: {exposure_settle_frames}",
                f"Settling minimum time: {args.settle} s",
                f"Settling minimum frames: {args.settle_min_frames}",
                f"Measure frames: {args.measure}",
                f"Grid intervals: {args.intervals}",
                f"Scan mode: {args.scan_mode}",
                f"Preview: {args.preview}",
                "",
                "Metric:",
                "d = (|R-G| + |R-B| + |G-B|) / 3",
                "",
                "Measurements:",
                (
                    "eval  round  phase       CT       R         G         B"
                    "      |RG|      |RB|      |GB|        d"
                ),
            ]

            trial_start = time.perf_counter()

            (
                measurements,
                optimum,
                rounds,
                round_results,
            ) = hierarchical_search(
                cap=cap,
                device=args.device,
                ct_info=ct_info,
                bounds=bounds,
                intervals=args.intervals,
                settle_s=args.settle,
                settle_min_frames=args.settle_min_frames,
                measure_frames=args.measure,
                verbose=args.verbose,
                log_lines=trial_log_lines,
                scan_mode=args.scan_mode,
                fixed_gain_name=(gain_info.name if gain_info is not None else None),
                fixed_gain_value=args.gain,
                preview=args.preview,
                trial=trial,
                total_trials=args.trials,
            )

            verification = measure_at_ct(
                cap=cap,
                device=args.device,
                ct=optimum.ct,
                bounds=bounds,
                settle_s=args.settle,
                settle_min_frames=args.settle_min_frames,
                measure_frames=args.measure,
                evaluation=len(measurements) + 1,
                round_number=rounds,
                phase="verify",
                fixed_gain_name=(gain_info.name if gain_info is not None else None),
                fixed_gain_value=args.gain,
                preview=args.preview,
                trial=trial,
                total_trials=args.trials,
            )

            trial_elapsed = time.perf_counter() - trial_start

            save_measurements_csv(
                csv_path,
                measurements,
            )
            save_rounds_csv(
                rounds_csv_path,
                round_results,
            )

            if not args.no_figures:
                save_distance_figure(
                    distance_fig_path,
                    measurements,
                    optimum,
                    args.show,
                )
                save_rgb_figure(
                    rgb_fig_path,
                    measurements,
                    optimum,
                    args.show,
                )
                save_pairwise_figure(
                    pairwise_fig_path,
                    measurements,
                    optimum,
                    args.show,
                )
                save_round_ct_figure(
                    round_ct_fig_path,
                    round_results,
                    args.scan_mode,
                    args.show,
                )

            final_round = round_results[-1]

            if args.scan_mode == "bi":
                if (
                    final_round.up_min_d is None
                    or final_round.down_min_d is None
                ):
                    raise RuntimeError(
                        "Bi final round is missing a directional minimum."
                    )

                directional_reference_d = (
                    final_round.up_min_d
                    + final_round.down_min_d
                ) / 2.0
                directional_reference_label = (
                    "Mean directional minimum distance"
                )
                terminal_reference_label = "Dir mean d"
            else:
                directional_values = [
                    value
                    for value in (
                        final_round.up_min_d,
                        final_round.down_min_d,
                    )
                    if value is not None
                ]
                if len(directional_values) != 1:
                    raise RuntimeError(
                        "One-direction final round must have exactly one "
                        "directional minimum."
                    )

                directional_reference_d = directional_values[0]
                directional_reference_label = (
                    "Directional minimum distance"
                )
                terminal_reference_label = "Min d"

            trial_log_lines += [
                "",
                "Calibration result",
                "------------------",
                f"CT target: {optimum.ct} K",
                (
                    f"Combined target distance: {optimum.distance:.10f}"
                    if args.scan_mode == "bi"
                    else f"Target measurement distance: {optimum.distance:.10f}"
                ),
                f"{directional_reference_label}: {directional_reference_d:.10f}",
                f"R mean at target: {optimum.r_mean:.10f}",
                f"G mean at target: {optimum.g_mean:.10f}",
                f"B mean at target: {optimum.b_mean:.10f}",
                f"Verification distance: {verification.distance:.10f}",
                f"Rounds: {rounds}",
                f"Samples: {len(measurements)}",
                f"Time: {trial_elapsed:.6f} s",
                "",
                f"Measurements CSV: {csv_path}",
                f"Rounds CSV: {rounds_csv_path}",
            ]

            if not args.no_figures:
                trial_log_lines += [
                    f"Distance figure: {distance_fig_path}",
                    f"RGB figure: {rgb_fig_path}",
                    f"Pairwise figure: {pairwise_fig_path}",
                    f"CT vs round figure: {round_ct_fig_path}",
                ]

            if args.gain is not None and gain_info is not None:
                trial_gain_actual = get_control(args.device, gain_info.name)
                trial_log_lines += [
                    f"Fixed gain final readback: {trial_gain_actual}",
                ]

            log_path.write_text(
                "\n".join(trial_log_lines) + "\n",
                encoding="utf-8",
            )

            result = TrialResult(
                trial=trial,
                optimum_ct=optimum.ct,
                result_d=optimum.distance,
                minimum_d=directional_reference_d,
                r_mean=optimum.r_mean,
                g_mean=optimum.g_mean,
                b_mean=optimum.b_mean,
                verification_d=verification.distance,
                rounds=rounds,
                samples=len(measurements),
                time_s=trial_elapsed,
                trial_dir=trial_dir,
            )
            trial_results.append(result)

            print()
            if args.trials == 1:
                print("Calibration result")
                print("------------------")
            else:
                print("Trial result")
                print("------------")
            print(f"CT target: {optimum.ct} K")
            if args.scan_mode == "bi":
                print(f"Bi mean d: {optimum.distance:.6f}")
            else:
                print(f"Target d : {optimum.distance:.6f}")
            print(
                f"{terminal_reference_label:<10s}: "
                f"{directional_reference_d:.6f}"
            )
            print(f"Verify d : {verification.distance:.6f}")
            print(f"Rounds   : {rounds}")
            print(f"Samples  : {len(measurements)}")
            print(f"Time     : {trial_elapsed:.3f} s")
            print()

        total_elapsed = time.perf_counter() - total_start

        if args.trials == 1:
            # N=1 is a single calibration, not a repeated-calibration sample.
            # Do not calculate or emit pseudo-statistics such as a one-value
            # mean/median/range, and do not create trials summary artifacts.
            result = trial_results[0]
            final_ct = result.optimum_ct

            set_control(
                args.device,
                "white_balance_temperature",
                final_ct,
            )
            final_control_value = get_control(
                args.device,
                "white_balance_temperature",
            )

            single_log_path = (
                result.trial_dir
                / f"{args.prefix}.log"
            )

            print(f"Camera CT: {final_ct} K")
            print(f"Camera reports CT: {final_control_value}")
            if args.gain is not None and gain_info is not None:
                final_gain_readback = get_control(args.device, gain_info.name)
                print(
                    f"Camera gain: requested {args.gain}, "
                    f"reports {final_gain_readback}"
                )
            print(f"Total time: {total_elapsed:.3f} s")
            print()
            print(f"Run dir : {run_dir}")
            print(f"Log     : {single_log_path}")

            return 0

        statistics = calculate_trial_statistics(
            trial_results
        )

        save_trials_csv(
            trials_csv_path,
            trial_results,
        )

        if not args.no_figures:
            save_trials_ct_figure(
                trials_ct_fig_path,
                trial_results,
                statistics,
                args.show,
            )
            save_trials_distribution_figure(
                trials_distribution_fig_path,
                trial_results,
                args.show,
            )

        final_ct = round_ct_to_control_step(
            float(statistics["mean"]),
            ct_info.minimum,
            ct_info.maximum,
            ct_info.step,
        )
        set_control(
            args.device,
            "white_balance_temperature",
            final_ct,
        )

        final_control_value = get_control(
            args.device,
            "white_balance_temperature",
        )
        final_gain_readback = (
            get_control(args.device, gain_info.name)
            if args.gain is not None and gain_info is not None
            else None
        )

        summary_lines = [
            "AWB color-temperature repeated calibration",
            "==========================================",
            f"Version: {VERSION}",
            f"Date/time: {datetime.now().isoformat(timespec='seconds')}",
            (
                f"Device: DirectShow "
                f"{(_WINDOWS_CAMERA.get('_capture_target') or {}).get('index')}: "
                f"{(_WINDOWS_CAMERA.get('_capture_target') or {}).get('name')}"
                if sys.platform == "win32" and _WINDOWS_CAMERA is not None
                else f"Device: {args.device}"
            ),
            f"Run directory: {run_dir}",
            *(
                [f"Name: {args.name}"]
                if args.name is not None
                else []
            ),
            f"Capture: {actual_mode.label}",
            f"ROI: {roi_description}",
            (
                f"CT control: min={ct_info.minimum}, "
                f"max={ct_info.maximum}, step={ct_info.step}"
            ),
            f"Fixed exposure requested: {args.exposure} ms",
            f"Fixed exposure control: {fixed_exposure_control}",
            f"Fixed exposure actual: {fixed_exposure_actual_ms} ms",
            f"Fixed gain requested: {args.gain}",
            f"Fixed gain control: {gain_info.name if gain_info is not None else None}",
            f"Fixed gain initial readback: {fixed_gain_initial_actual}",
            f"Auto exposure control: {auto_exposure_name}",
            f"Manual exposure menu value: {auto_exposure_manual_value}",
            f"Dynamic framerate control enabled: {dynamic_framerate_name}",
            f"Trials: {args.trials}",
            f"Scan mode: {args.scan_mode}",
            "Confidence level: 95 %",
            f"CI method: {statistics['method']}",
            "",
            "Trial results",
            "-------------",
        ]

        for result in trial_results:
            summary_lines.append(
                f"{result.trial:3d}: "
                f"CT={result.optimum_ct} K, "
                f"result d={result.result_d:.6f}, "
                f"min d={result.minimum_d:.6f}, "
                f"verify d={result.verification_d:.6f}, "
                f"time={result.time_s:.3f} s"
            )

        summary_lines += [
            "",
            "CT statistics",
            "-------------",
            f"N      : {statistics['N']}",
            f"Mean   : {float(statistics['mean']):.6f} K",
            f"Median : {float(statistics['median']):.6f} K",
            f"Min    : {float(statistics['min']):.6f} K",
            f"Max    : {float(statistics['max']):.6f} K",
        ]

        if statistics["std"] is not None:
            summary_lines += [
                f"STD    : {float(statistics['std']):.6f} K",
                f"SEM    : {float(statistics['sem']):.6f} K",
                (
                    "95% CI : "
                    f"[{float(statistics['ci_low']):.6f}, "
                    f"{float(statistics['ci_high']):.6f}] K"
                ),
            ]
        else:
            summary_lines += [
                "STD    : n/a",
                "SEM    : n/a",
                "95% CI : n/a",
            ]

        summary_lines += [
            "",
            f"Final mean CT (unrounded): {float(statistics['mean']):.6f} K",
            f"Final camera CT          : {final_ct} K",
            f"Camera reports CT        : {final_control_value}",
            f"Final gain readback      : {final_gain_readback}",
            f"Total time               : {total_elapsed:.3f} s",
            "",
            f"Trials CSV: {trials_csv_path}",
        ]

        if not args.no_figures:
            summary_lines += [
                f"CT trials figure: {trials_ct_fig_path}",
                (
                    "CT distribution figure: "
                    f"{trials_distribution_fig_path}"
                ),
            ]

        trials_log_path.write_text(
            "\n".join(summary_lines) + "\n",
            encoding="utf-8",
        )

        print("Repeated calibration summary")
        print("----------------------------")
        print(f"N       : {statistics['N']}")
        print(
            f"Mean CT : {float(statistics['mean']):.3f} K"
        )

        if statistics["std"] is not None:
            print(
                f"STD     : {float(statistics['std']):.3f} K"
            )
            print(
                f"SEM     : {float(statistics['sem']):.3f} K"
            )
            print(
                "95% CI  : "
                f"[{float(statistics['ci_low']):.3f}, "
                f"{float(statistics['ci_high']):.3f}] K"
            )
            print(
                f"Method  : {statistics['method']}"
            )

        print(f"Median  : {float(statistics['median']):.3f} K")
        print(
            f"Range   : "
            f"{float(statistics['min']):.0f}..."
            f"{float(statistics['max']):.0f} K"
        )
        print(f"Camera CT: {final_ct} K")
        if args.gain is not None:
            print(
                f"Gain    : requested {args.gain}, "
                f"reports {final_gain_readback}"
            )
        print(f"Time    : {total_elapsed:.3f} s")

        print()
        print(f"Run dir : {run_dir}")
        print(f"Trials  : {trials_csv_path}")
        print(f"Log     : {trials_log_path}")

        if not args.no_figures:
            print(f"CT plot : {trials_ct_fig_path}")
            print(
                f"CT dist : {trials_distribution_fig_path}"
            )

        return 0

    except KeyboardInterrupt:
        print("\nInterrupted.")
        return 130

    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        if args.debug:
            traceback.print_exc()
        return 1

    finally:
        if cap is not None:
            cap.release()
        cv2.destroyAllWindows()


if __name__ == "__main__":
    raise SystemExit(main())
