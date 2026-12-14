#!/usr/bin/env python3
"""Select a USB/UVC camera ROI live, or use the image-based workflow.

Workflow
--------
  Default: live camera with in-window ROI selection -> roi.json + roi.png
  Enter/Space: roi-fov.png -> roi-select.py -> roi.json + roi.png

The program uses camera_common.py for inherited USB camera configuration and
camera_usb.py for physical-camera discovery and capture modes. Linux uses
V4L2 controls; Windows uses DirectShow capabilities from camera_usb_windows.py
with OpenCV for the live stream and runtime control writes.

No Raspberry Pi / Picamera2 modules are imported by this program.
"""

from __future__ import annotations

VERSION = "1.0.2"

# Resolve shared helpers relative to the source/payload, including symlinked commands.

if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--version"]:
        print(f"roi-camera-usb.py {VERSION}")
        raise SystemExit(0)

from pathlib import Path as _ModulePath
import sys as _module_sys
_shared_modules = _ModulePath(__file__).resolve().parents[3] / "shared" / "usb-tools" / "camera_tests_10"
if _shared_modules.is_dir():
    _module_sys.path.insert(0, str(_shared_modules))

import argparse
from copy import deepcopy
from datetime import datetime
import importlib.util
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import traceback
from typing import Any

# Keep GTK accessibility noise out of the terminal before importing cv2.
os.environ.setdefault("NO_AT_BRIDGE", "1")

import cv2

import camera_common
import camera_usb
import cli_input

_USB_HELPERS = Path(__file__).resolve().parents[2] / "capture" / "usb"
if str(_USB_HELPERS) not in sys.path:
    sys.path.insert(0, str(_USB_HELPERS))
from camera_shared.terminal_output import add_output_arguments, resolve_output_level


TOOL_NAME = "roi-camera-usb.py"
WINDOW_NAME = "USB camera ROI source"
FOV_FILENAME = "roi-fov.png"
ROI_FILENAME = "roi.json"
ROI_IMAGE_FILENAME = "roi.png"
PREVIEW_TARGET_FPS = 30.0
DEFAULT_MANUAL_EXPOSURE_MS = 20.0
ZOOM_LEVELS = (1, 2, 4)

# Long -> short.  '+' moves left (longer), '-' moves right (shorter).
EXPOSURE_STEPS_MS = (
    1000.0,
    900.0,
    500.0,
    250.0,
    100.0,
    50.0,
    40.0,
    25.0,
    20.0,
    15.0,
    10.0,
    5.0,
    2.5,
    1.0,
    0.75,
    0.5,
    0.25,
)


class ROICameraUSBError(RuntimeError):
    """Raised for camera-selection, setup, preview or output errors."""


def _format_number(value: int | float) -> str:
    if isinstance(value, int):
        return str(value)
    number = float(value)
    if number.is_integer():
        return str(int(number))
    return f"{number:.6f}".rstrip("0").rstrip(".")


def _parse_resolution(text: str) -> tuple[int, int]:
    match = re.fullmatch(r"\s*(\d+)\s*[xX]\s*(\d+)\s*", text)
    if match is None:
        raise argparse.ArgumentTypeError("resolution must be WIDTHxHEIGHT")
    width = int(match.group(1))
    height = int(match.group(2))
    if width <= 0 or height <= 0:
        raise argparse.ArgumentTypeError("resolution dimensions must be positive")
    return width, height


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Select an ROI directly from a live USB/UVC camera. Press Enter/Space "
            "to save the ROI. --legacy-file restores image-based selection. Linux/V4L2 is the "
            "primary supported backend."
        )
    )
    parser.add_argument(
        "-e",
        "--exposure",
        type=float,
        metavar="MS",
        help=(
            "Fixed manual exposure in milliseconds. If omitted, automatic "
            "exposure is used unless configuration explicitly requests manual exposure."
        ),
    )
    parser.add_argument(
        "-g",
        "--gain",
        type=float,
        metavar="VALUE",
        help="Fixed camera gain when the selected camera exposes a gain control.",
    )
    parser.add_argument(
        "-r",
        "--resolution",
        type=_parse_resolution,
        metavar="WIDTHxHEIGHT",
        help=(
            "Capture resolution. If omitted: effective usbcam config resolution, "
            "then the largest supported resolution."
        ),
    )
    parser.add_argument(
        "-o",
        "--output-dir",
        metavar="DIR",
        default=".",
        help="Output/config inheritance directory. Default: current directory.",
    )
    parser.add_argument(
        "-c",
        "--config",
        metavar="FILE",
        help="Use this USB camera config explicitly instead of inherited usbcam.json files.",
    )
    parser.add_argument(
        "--camera",
        metavar="VID:PID",
        help="Select a USB camera model/hardware key, e.g. 32e4:5234.",
    )
    parser.add_argument(
        "-n", "--camera-number", type=int, metavar="N",
        help="Choose camera number N from the matching camera list (starting at 1).",
    )
    parser.add_argument(
        "--device",
        metavar="SELECTOR",
        help=(
            "Select a physical camera by /dev/videoN, serial, by-id path, "
            "or USB path."
        ),
    )
    parser.add_argument(
        "--selector",
        metavar="FILE",
        help="roi-select.py path. Default: alongside this program or on PATH.",
    )
    parser.add_argument("--artist", help="Optional image author, or empty to disable artist.txt.")
    parser.add_argument("--copyright", help="Optional image copyright notice.")
    parser.add_argument("--legacy-copyright", action=argparse.BooleanOptionalAction, default=None,
                        help="Use Artist as Copyright when no independent notice is configured.")
    parser.add_argument(
        "--legacy-file",
        action="store_true",
        help="Use the original capture-then-select workflow (Enter/Space).",
    )
    parser.add_argument(
        "-f",
        "--force",
        action="store_true",
        help="Overwrite the ROI workflow outputs without asking.",
    )
    parser.add_argument("--version", action="version", version=f"{TOOL_NAME} {VERSION}")
    add_output_arguments(parser)
    return resolve_output_level(parser.parse_args())


def _camera_matches_device(camera: dict[str, Any], selector: str) -> bool:
    wanted = selector.strip()
    if not wanted:
        return False
    values = (
        camera.get("device"),
        camera.get("serial"),
        camera.get("by_id"),
        camera.get("path"),
    )
    for value in values:
        if value is not None and str(value) == wanted:
            return True
    return False


def _print_camera_line(index: int, camera: dict[str, Any]) -> None:
    extra: list[str] = []
    if camera.get("device"):
        extra.append(str(camera["device"]))
    if camera.get("serial"):
        extra.append(f"serial {camera['serial']}")
    suffix = f"  [{' | '.join(extra)}]" if extra else ""
    print(f"  {index}  {camera.get('key', '?')}  {camera.get('name', '?')}{suffix}")


def _select_camera(
    cameras: list[dict[str, Any]],
    *,
    requested_key: str | None,
    device_selector: str | None,
    camera_number: int | None = None,
) -> dict[str, Any]:
    candidates = cameras

    if requested_key:
        try:
            key = camera_common.normalize_hardware_key("usb", requested_key)
        except (ValueError, TypeError) as exc:
            raise ROICameraUSBError(str(exc)) from exc
        candidates = [camera for camera in candidates if camera.get("key") == key]
        if not candidates:
            raise ROICameraUSBError(f"no detected USB camera matches {key}")

    if device_selector:
        candidates = [
            camera for camera in candidates if _camera_matches_device(camera, device_selector)
        ]
        if not candidates:
            raise ROICameraUSBError(
                f"no detected USB camera matches device selector: {device_selector}"
            )

    if not candidates:
        raise ROICameraUSBError("no USB/UVC capture cameras detected")
    if camera_number is not None:
        if not 1 <= camera_number <= len(candidates):
            raise ROICameraUSBError(
                f"camera number must be between 1 and {len(candidates)}"
            )
        return candidates[camera_number - 1]
    if len(candidates) == 1:
        return candidates[0]

    if not sys.stdin.isatty():
        raise ROICameraUSBError(
            "multiple USB cameras match; use -n, --camera and/or --device in non-interactive mode"
        )

    print("Detected cameras:")
    for index, camera in enumerate(candidates, start=1):
        _print_camera_line(index, camera)
    choices = tuple(str(i) for i in range(1, len(candidates) + 1))
    selected = cli_input.input_choice("Camera", choices, default="1")
    return candidates[int(selected) - 1]


def _find_selector(path: str | None) -> Path:
    if path:
        candidate = Path(path).expanduser()
        if not candidate.is_file():
            raise ROICameraUSBError(f"ROI selector not found: {candidate}")
        return candidate

    local = Path(__file__).resolve().parent / "roi-select.py"
    if local.is_file():
        return local

    found = shutil.which("roi-select.py")
    if found:
        return Path(found)

    raise ROICameraUSBError(
        "roi-select.py was not found alongside roi-camera-usb.py or on PATH"
    )


def _prepare_output_dir(path: str) -> Path:
    output_dir = Path(path).expanduser().resolve()
    if not output_dir.exists():
        raise ROICameraUSBError(f"output directory does not exist: {output_dir}")
    if not output_dir.is_dir():
        raise ROICameraUSBError(f"output path is not a directory: {output_dir}")
    return output_dir


def _overwrite_preflight(output_dir: Path, force: bool) -> bool:
    outputs = [
        output_dir / FOV_FILENAME,
        output_dir / ROI_FILENAME,
        output_dir / ROI_IMAGE_FILENAME,
    ]
    existing = [path for path in outputs if path.exists()]
    if not existing or force:
        return True

    print("Existing ROI workflow output(s):")
    for path in existing:
        print(f"  {path.name}")

    if not sys.stdin.isatty():
        raise ROICameraUSBError("ROI outputs already exist; use -f/--force to overwrite")

    return cli_input.input_yes_no("Overwrite ROI workflow outputs", default=False)


def _resolve_config(
    output_dir: Path,
    explicit_config: str | None,
) -> tuple[dict[str, Any], list[Path]]:
    try:
        return camera_common.resolve_config_tree(
            "usb",
            start=output_dir,
            explicit=explicit_config,
        )
    except (camera_common.CameraConfigError, OSError, ValueError, TypeError) as exc:
        raise ROICameraUSBError(f"unable to resolve USB camera config: {exc}") from exc


def _effective_settings(
    config: dict[str, Any],
    hardware_key: str,
) -> dict[str, Any]:
    # The common defaults are always valid even when this camera has no branch.
    settings = deepcopy(config.get("defaults", {}))
    camera_entry = config.get("cameras", {}).get(hardware_key)
    if isinstance(camera_entry, dict):
        settings = camera_common.deep_merge(settings, camera_entry)
    return settings


def _config_resolution(
    config: dict[str, Any],
    hardware_key: str,
) -> tuple[int, int] | None:
    camera_entry = config.get("cameras", {}).get(hardware_key)
    if not isinstance(camera_entry, dict):
        return None
    resolution = camera_entry.get("resolution")
    if not isinstance(resolution, dict):
        return None
    width = resolution.get("width")
    height = resolution.get("height")
    if (
        isinstance(width, int)
        and not isinstance(width, bool)
        and width > 0
        and isinstance(height, int)
        and not isinstance(height, bool)
        and height > 0
    ):
        return width, height
    return None


def _choose_resolution(
    args_resolution: tuple[int, int] | None,
    config: dict[str, Any],
    hardware_key: str,
    modes: list[dict[str, Any]],
) -> tuple[tuple[int, int], str]:
    if args_resolution is not None:
        return args_resolution, "command line"

    inherited = _config_resolution(config, hardware_key)
    if inherited is not None:
        return inherited, "effective usbcam config"

    largest = camera_usb.largest_discrete_resolution(modes)
    if largest is None:
        raise ROICameraUSBError(
            "capture mode information is unavailable and no resolution was supplied"
        )
    return largest, "largest supported mode"


def _available_resolutions(modes: list[dict[str, Any]]) -> list[tuple[int, int]]:
    sizes = {
        (int(mode["width"]), int(mode["height"]))
        for mode in modes
        if isinstance(mode.get("width"), int) and isinstance(mode.get("height"), int)
    }
    return sorted(sizes, key=lambda wh: (wh[0] * wh[1], wh[0], wh[1]), reverse=True)


def _manual_menu_value(control: dict[str, Any] | None) -> int:
    value = camera_usb.find_menu_value(control, "manual")
    if value is not None:
        return value
    return 1


def _auto_menu_value(control: dict[str, Any] | None) -> int:
    # UVC commonly calls mode 3 "Aperture Priority Mode".  Prefer it because
    # exposure time is then controlled automatically while the aperture is fixed.
    for fragment in ("aperture priority", "auto"):
        value = camera_usb.find_menu_value(control, fragment)
        if value is not None:
            return value
    if control and "default" in control:
        return int(control["default"])
    return 3


def _set_if_supported(
    camera: dict[str, Any],
    controls: dict[str, dict[str, Any]],
    name: str,
    value: int,
    *,
    label: str | None = None,
) -> bool:
    if name not in controls:
        return False
    ok = camera_usb.set_control(camera, name, value)
    if not ok:
        text = label or name
        print(f"Warning: unable to set {text}.", file=sys.stderr)
    return ok


def _apply_initial_controls(
    camera: dict[str, Any],
    controls: dict[str, dict[str, Any]],
    settings: dict[str, Any],
) -> tuple[bool, float | None]:
    # 50 Hz mains suppression is the default in the current European workflow.
    power = controls.get("power_line_frequency")
    if power:
        value_50 = camera_usb.find_menu_value(power, "50", "hz")
        if value_50 is not None:
            _set_if_supported(
                camera,
                controls,
                "power_line_frequency",
                value_50,
                label="power-line frequency 50 Hz",
            )

    # Let long manual exposure reduce actual preview frame rate when supported.
    if "exposure_dynamic_framerate" in controls:
        _set_if_supported(
            camera,
            controls,
            "exposure_dynamic_framerate",
            1,
            label="dynamic frame rate",
        )

    exposure = settings.get("exposure", {})
    auto_exposure = bool(exposure.get("auto", True))
    actual_exposure_ms: float | None = None

    auto_ctrl = controls.get("auto_exposure")
    exp_ctrl = controls.get("exposure_time_absolute")
    if auto_exposure:
        if auto_ctrl:
            _set_if_supported(
                camera,
                controls,
                "auto_exposure",
                _auto_menu_value(auto_ctrl),
                label="automatic exposure",
            )
    else:
        if auto_ctrl:
            _set_if_supported(
                camera,
                controls,
                "auto_exposure",
                _manual_menu_value(auto_ctrl),
                label="manual exposure mode",
            )
            time.sleep(0.05)
        requested = exposure.get("exposure_ms")
        if requested is not None and exp_ctrl:
            absolute = camera_usb.exposure_ms_to_absolute(exp_ctrl, float(requested))
            _set_if_supported(
                camera,
                controls,
                "exposure_time_absolute",
                absolute,
                label="exposure time",
            )
            readback = camera_usb.get_control_value(camera, "exposure_time_absolute")
            if readback is not None:
                actual_exposure_ms = camera_usb.exposure_absolute_to_ms(readback)
            else:
                actual_exposure_ms = camera_usb.exposure_absolute_to_ms(absolute)

    if "gain" in exposure and "gain" in controls:
        gain = camera_usb.quantize_control_value(
            controls["gain"], float(exposure["gain"])
        )
        _set_if_supported(camera, controls, "gain", gain, label="gain")

    white_balance = settings.get("white_balance", {})
    awb_auto = bool(white_balance.get("auto", True))
    if "white_balance_automatic" in controls:
        _set_if_supported(
            camera,
            controls,
            "white_balance_automatic",
            1 if awb_auto else 0,
            label="automatic white balance",
        )
        if not awb_auto:
            time.sleep(0.05)

    if not awb_auto and "ct_k" in white_balance and "white_balance_temperature" in controls:
        ct = camera_usb.quantize_control_value(
            controls["white_balance_temperature"],
            float(white_balance["ct_k"]),
        )
        _set_if_supported(
            camera,
            controls,
            "white_balance_temperature",
            ct,
            label="white balance temperature",
        )

    return auto_exposure, actual_exposure_ms




def _windows_capabilities(camera: dict[str, Any]) -> dict[str, Any]:
    import camera_usb_windows

    helper_api = getattr(camera_usb_windows, "WINDOWS_HELPER_API", 0)
    if helper_api < 4:
        raise ROICameraUSBError(
            "camera_usb_windows.py is too old; install Windows helper API >= 4."
        )
    capabilities = camera_usb_windows.get_control_capabilities(camera)
    if not capabilities:
        raise ROICameraUSBError(
            "DirectShow control capabilities could not be read for this camera."
        )
    return capabilities


def _windows_exposure_steps(capabilities: dict[str, Any]) -> tuple[float, ...]:
    info = capabilities.get("exposure")
    if not isinstance(info, dict):
        return ()
    raw_min = int(info["min"])
    raw_max = int(info["max"])
    min_ms = 1000.0 * (2.0 ** raw_min)
    max_ms = 1000.0 * (2.0 ** raw_max)
    lower = min(min_ms, max_ms)
    upper = max(min_ms, max_ms)
    return tuple(step for step in EXPOSURE_STEPS_MS if lower <= step <= upper)


def _apply_windows_initial_controls(
    cap: cv2.VideoCapture,
    camera: dict[str, Any],
    settings: dict[str, Any],
    capabilities: dict[str, Any],
    *,
    cli_exposure_ms: float | None,
    cli_gain: float | None,
) -> tuple[bool, float | None, float | None]:
    import camera_usb_windows

    exposure_cfg = settings.get("exposure", {})
    configured_auto = bool(exposure_cfg.get("auto", True))

    requested_exposure = (
        float(cli_exposure_ms)
        if cli_exposure_ms is not None
        else exposure_cfg.get("exposure_ms")
    )
    auto_exposure = configured_auto and cli_exposure_ms is None
    actual_exposure_ms: float | None = None

    if auto_exposure:
        camera_usb_windows.set_auto_exposure(camera, True)
    else:
        camera_usb_windows.set_auto_exposure(camera, False)
        if requested_exposure is not None:
            result = camera_usb_windows.set_exposure_ms(
                cap, float(requested_exposure), capabilities
            )
            actual_exposure_ms = float(result["actual_ms"])

    gain_value = (
        float(cli_gain)
        if cli_gain is not None
        else exposure_cfg.get("gain")
    )
    actual_gain: float | None = None
    if gain_value is not None:
        if not isinstance(capabilities.get("gain"), dict):
            camera_name = str(
                camera.get("name")
                or camera.get("key")
                or "selected camera"
            )
            raise ROICameraUSBError(
                f"Gain control is not available for {camera_name}; omit -g."
            )
        try:
            actual_gain = camera_usb_windows.set_gain(
                cap,
                float(gain_value),
                capabilities,
            )
        except RuntimeError as exc:
            raise ROICameraUSBError(str(exc)) from exc

    white_balance = settings.get("white_balance", {})
    awb_auto = bool(white_balance.get("auto", True))
    if awb_auto:
        camera_usb_windows.set_auto_white_balance(cap, True)
    elif "ct_k" in white_balance:
        camera_usb_windows.set_white_balance_temperature(
            cap, int(round(float(white_balance["ct_k"])))
        )

    return auto_exposure, actual_exposure_ms, actual_gain



def _filtered_exposure_steps(control: dict[str, Any] | None) -> tuple[float, ...]:
    if not control:
        return EXPOSURE_STEPS_MS
    minimum = float(control.get("min", 1)) * 0.1
    maximum = float(control.get("max", 10000)) * 0.1
    return tuple(step for step in EXPOSURE_STEPS_MS if minimum <= step <= maximum)


def _nearest_step_index(steps: tuple[float, ...], exposure_ms: float) -> int:
    return min(range(len(steps)), key=lambda index: abs(steps[index] - exposure_ms))


def _set_manual_exposure(
    camera: dict[str, Any],
    controls: dict[str, dict[str, Any]],
    requested_ms: float,
    *,
    cap: cv2.VideoCapture | None = None,
    windows_capabilities: dict[str, Any] | None = None,
) -> float | None:
    if sys.platform == "win32":
        if cap is None:
            print("Windows capture stream is unavailable.")
            return None
        import camera_usb_windows
        try:
            camera_usb_windows.set_auto_exposure(camera, False)
            result = camera_usb_windows.set_exposure_ms(cap, requested_ms)
        except RuntimeError as exc:
            print(f"Unable to set manual exposure: {exc}")
            return None
        return float(result["actual_ms"])

    exp_ctrl = controls.get("exposure_time_absolute")
    if not exp_ctrl:
        print("Manual exposure control is unavailable.")
        return None

    auto_ctrl = controls.get("auto_exposure")
    if auto_ctrl:
        camera_usb.set_control(camera, "auto_exposure", _manual_menu_value(auto_ctrl))
        time.sleep(0.03)

    absolute = camera_usb.exposure_ms_to_absolute(exp_ctrl, requested_ms)
    if not camera_usb.set_control(camera, "exposure_time_absolute", absolute):
        print("Unable to set manual exposure.")
        return None

    readback = camera_usb.get_control_value(camera, "exposure_time_absolute")
    if readback is None:
        readback = absolute
    return camera_usb.exposure_absolute_to_ms(readback)


def _set_auto_exposure(
    camera: dict[str, Any],
    controls: dict[str, dict[str, Any]],
    *,
    cap: cv2.VideoCapture | None = None,
    windows_capabilities: dict[str, Any] | None = None,
) -> bool:
    if sys.platform == "win32":
        import camera_usb_windows
        try:
            return camera_usb_windows.set_auto_exposure(camera, True)
        except RuntimeError as exc:
            print(f"Unable to enable automatic exposure: {exc}")
            return False

    auto_ctrl = controls.get("auto_exposure")
    if not auto_ctrl:
        print("Automatic exposure control is unavailable.")
        return False
    return camera_usb.set_control(camera, "auto_exposure", _auto_menu_value(auto_ctrl))


def _fourcc_text(value: float) -> str:
    code = int(value)
    return "".join(chr((code >> (8 * i)) & 0xFF) for i in range(4)).rstrip("\x00")


def _open_capture(
    camera: dict[str, Any],
    mode: dict[str, Any],
) -> cv2.VideoCapture:
    target = camera_usb.get_capture_target(camera)
    if target is None:
        raise ROICameraUSBError("this USB camera has no usable capture-device mapping")

    backend = str(target.get("backend") or "")
    if backend == "v4l2":
        device = target.get("device")
        cap = cv2.VideoCapture(str(device), cv2.CAP_V4L2)
        capture_label = str(device)
    elif backend == "dshow":
        index = target.get("index")
        if index is None:
            raise ROICameraUSBError("DirectShow camera mapping has no capture index")
        cap = cv2.VideoCapture(int(index), cv2.CAP_DSHOW)
        capture_label = str(target.get("name") or f"DirectShow index {index}")
    else:
        raise ROICameraUSBError(f"unsupported USB capture backend: {backend or 'unknown'}")

    if not cap.isOpened():
        cap.release()
        raise ROICameraUSBError(f"unable to open camera: {capture_label}")

    pixel_format = str(mode.get("pixel_format") or "MJPG")
    width = int(mode["width"])
    height = int(mode["height"])
    fps = float(mode["selected_fps"])

    if len(pixel_format) >= 4:
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*pixel_format[:4]))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
    cap.set(cv2.CAP_PROP_FPS, fps)
    if hasattr(cv2, "CAP_PROP_BUFFERSIZE"):
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

    actual_width = int(round(cap.get(cv2.CAP_PROP_FRAME_WIDTH)))
    actual_height = int(round(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)))
    if actual_width != width or actual_height != height:
        cap.release()
        raise ROICameraUSBError(
            f"camera opened at {actual_width}x{actual_height}, requested {width}x{height}"
        )

    return cap


def _screen_size() -> tuple[int, int]:
    # xrandr is reliable on the primary Linux desktop and avoids importing a GUI
    # toolkit solely to query screen dimensions.
    if sys.platform.startswith("linux") and shutil.which("xrandr"):
        try:
            result = subprocess.run(
                ["xrandr", "--current"],
                text=True,
                capture_output=True,
                check=False,
                timeout=2.0,
            )
            if result.returncode == 0:
                for line in result.stdout.splitlines():
                    match = re.search(r"\b(\d+)x(\d+)(?:\.\d+)?\*", line)
                    if match:
                        return int(match.group(1)), int(match.group(2))
        except (OSError, subprocess.SubprocessError):
            pass

    try:
        import tkinter as tk

        root = tk.Tk()
        root.withdraw()
        width = int(root.winfo_screenwidth())
        height = int(root.winfo_screenheight())
        root.destroy()
        if width > 0 and height > 0:
            return width, height
    except Exception:
        pass

    return 1920, 1080


def _normal_preview_size(
    image_width: int,
    image_height: int,
    screen_width: int,
    screen_height: int,
) -> tuple[int, int]:
    """Match campreview-usb's compact normal window, capped by the screen."""
    width = min(1200, max(640, image_width))
    height = int(round(width * image_height / image_width))
    scale = min(1.0, 900 / height, (screen_width * 0.90) / width,
                (screen_height * 0.85) / height)
    return max(1, round(width * scale)), max(1, round(height * scale))


def _viewport_rect(
    image_width: int,
    image_height: int,
    zoom: int,
    center: tuple[float, float] | None,
) -> tuple[int, int, int, int]:
    """Return a clamped source-image viewport for logical 1x/2x/4x zoom."""
    if zoom <= 1:
        return 0, 0, image_width, image_height

    crop_width = max(1, int(round(image_width / zoom)))
    crop_height = max(1, int(round(image_height / zoom)))

    if center is None:
        cx = (image_width - 1) / 2.0
        cy = (image_height - 1) / 2.0
    else:
        cx, cy = center

    x0 = int(round(cx - (crop_width - 1) / 2.0))
    y0 = int(round(cy - (crop_height - 1) / 2.0))
    x0 = min(max(0, x0), max(0, image_width - crop_width))
    y0 = min(max(0, y0), max(0, image_height - crop_height))
    return x0, y0, crop_width, crop_height


def _aspect_fit_with_rect(frame, canvas_width: int, canvas_height: int):
    """Aspect-fit frame and return both canvas and its image rectangle."""
    height, width = frame.shape[:2]
    scale = min(canvas_width / width, canvas_height / height)
    out_width = max(1, int(round(width * scale)))
    out_height = max(1, int(round(height * scale)))
    interpolation = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LINEAR
    resized = cv2.resize(frame, (out_width, out_height), interpolation=interpolation)

    if frame.ndim == 2:
        canvas = __import__("numpy").zeros((canvas_height, canvas_width), dtype=frame.dtype)
    else:
        channels = frame.shape[2]
        canvas = __import__("numpy").zeros(
            (canvas_height, canvas_width, channels), dtype=frame.dtype
        )
    x0 = (canvas_width - out_width) // 2
    y0 = (canvas_height - out_height) // 2
    canvas[y0 : y0 + out_height, x0 : x0 + out_width] = resized
    return canvas, (x0, y0, out_width, out_height)


def _aspect_fit(frame, canvas_width: int, canvas_height: int):
    return _aspect_fit_with_rect(frame, canvas_width, canvas_height)[0]


def _map_canvas_to_source(
    x: int,
    y: int,
    display_rect: tuple[int, int, int, int] | None,
    viewport_rect: tuple[int, int, int, int] | None,
) -> tuple[float, float] | None:
    """Map a mouse position in the preview canvas back to full-FOV pixels."""
    if display_rect is None or viewport_rect is None:
        return None
    dx, dy, dw, dh = display_rect
    vx, vy, vw, vh = viewport_rect
    if dw <= 0 or dh <= 0 or vw <= 0 or vh <= 0:
        return None
    if x < dx or y < dy or x >= dx + dw or y >= dy + dh:
        return None

    if dw == 1:
        sx = float(vx)
    else:
        sx = vx + (x - dx) * (vw - 1) / (dw - 1)
    if dh == 1:
        sy = float(vy)
    else:
        sy = vy + (y - dy) * (vh - 1) / (dh - 1)
    return float(sx), float(sy)


def _mouse_callback(event: int, x: int, y: int, _flags: int, state: dict[str, Any]) -> None:
    if event != cv2.EVENT_MOUSEMOVE:
        return
    source = _map_canvas_to_source(
        x,
        y,
        state.get("display_rect"),
        state.get("viewport_rect"),
    )
    if source is not None:
        state["source"] = source


def _window_position() -> tuple[int, int] | None:
    """Return the current preview content origin when OpenCV exposes it."""
    getter = getattr(cv2, "getWindowImageRect", None)
    if getter is None:
        return None
    try:
        x, y, _w, _h = getter(WINDOW_NAME)
    except cv2.error:
        return None
    return int(x), int(y)


def _recreate_normal_window(
    width: int,
    height: int,
    *,
    position: tuple[int, int] | None = None,
) -> None:
    """Force a real fullscreen -> normal transition on GTK/Wayland/X11.

    Some OpenCV HighGUI backends enter fullscreen correctly but ignore the
    WINDOW_NORMAL property when leaving fullscreen.  Recreating the same named
    window is deterministic and preserves our logical zoom state.
    """
    try:
        cv2.destroyWindow(WINDOW_NAME)
        cv2.waitKey(1)
    except cv2.error:
        pass

    cv2.namedWindow(WINDOW_NAME, cv2.WINDOW_NORMAL | cv2.WINDOW_KEEPRATIO)
    cv2.resizeWindow(WINDOW_NAME, width, height)
    if position is not None:
        try:
            cv2.moveWindow(WINDOW_NAME, position[0], position[1])
        except cv2.error:
            pass


def _processed_frame(frame, *, gray: bool, inverse: bool):
    result = frame
    if gray:
        if result.ndim == 3:
            if result.shape[2] == 4:
                result = cv2.cvtColor(result, cv2.COLOR_BGRA2GRAY)
            else:
                result = cv2.cvtColor(result, cv2.COLOR_BGR2GRAY)
    if inverse:
        result = cv2.bitwise_not(result)
    return result


def _set_window_title(
    *,
    auto_exposure: bool,
    exposure_ms: float | None,
    gray: bool,
    inverse: bool,
    zoom: int,
    fullscreen: bool,
) -> None:
    if auto_exposure:
        exposure_text = "EXP auto"
    elif exposure_ms is None:
        exposure_text = "EXP manual"
    else:
        exposure_text = f"EXP {_format_number(exposure_ms)} ms"
    flags: list[str] = [exposure_text]
    if gray:
        flags.append("gray")
    if inverse:
        flags.append("inverse")
    flags.append(f"zoom {zoom}x")
    if fullscreen:
        flags.append("fullscreen")
    try:
        cv2.setWindowTitle(WINDOW_NAME, f"{WINDOW_NAME} - " + " | ".join(flags))
    except (cv2.error, AttributeError):
        pass


def _write_fov(path: Path, image) -> None:
    try:
        ok = cv2.imwrite(str(path), image)
    except cv2.error as exc:
        raise ROICameraUSBError(f"unable to write {path.name}") from exc
    if not ok:
        raise ROICameraUSBError(f"unable to write {path.name}")


class _CaptureStamp:
    def __init__(self, capture):
        self.capture = capture
        self.received = None

    def read(self):
        ok, frame = self.capture.read()
        if ok and frame is not None:
            self.received = datetime.now().astimezone()
        return ok, frame


def _capture_png_writer(camera, attribution, capture):
    from camera_shared.camera_session import encode_image
    from camera_shared.image_metadata import capture_metadata
    from capture_common.files import atomic_bytes

    artist, copyright_notice = attribution

    def write(path, pixels):
        metadata = capture_metadata(
            software=f"{TOOL_NAME} {VERSION}", acquired_at=capture.received,
            camera={"model": camera["name"]})
        atomic_bytes(path, encode_image(pixels, "png", 90, artist, metadata=metadata,
                                       copyright=copyright_notice), replace=True)
    return write


def _preview_and_capture(
    cap: cv2.VideoCapture,
    camera: dict[str, Any],
    controls: dict[str, dict[str, Any]],
    output_path: Path,
    *,
    initial_auto_exposure: bool,
    initial_exposure_ms: float | None,
    windows_capabilities: dict[str, Any] | None = None,
    selector_module=None,
    legacy_file: bool = False,
    capture_stamp=None,
    write_capture=None,
):
    # Warm up the stream with a few frames.  Do not impose a fixed multi-second
    # delay; the latest frame is always used when Enter/Space is pressed.
    frame = None
    reader = capture_stamp or cap
    for _ in range(8):
        ok, candidate = reader.read()
        if ok and candidate is not None:
            frame = candidate
    if frame is None:
        raise ROICameraUSBError("camera did not return a frame")

    image_height, image_width = frame.shape[:2]
    screen_width, screen_height = _screen_size()
    normal_window_width, normal_window_height = _normal_preview_size(
        image_width, image_height, screen_width, screen_height
    )
    zoom_index = 0
    zoom_center: tuple[float, float] = (
        (image_width - 1) / 2.0,
        (image_height - 1) / 2.0,
    )
    mouse_state: dict[str, Any] = {
        "source": zoom_center,
        "display_rect": None,
        "viewport_rect": (0, 0, image_width, image_height),
    }
    fullscreen = False
    normal_window_position: tuple[int, int] | None = None
    gray = False
    inverse = False
    auto_exposure = initial_auto_exposure
    exposure_ms = initial_exposure_ms
    if sys.platform == "win32":
        steps = _windows_exposure_steps(windows_capabilities or {})
    else:
        steps = _filtered_exposure_steps(controls.get("exposure_time_absolute"))

    cv2.namedWindow(WINDOW_NAME, cv2.WINDOW_NORMAL | cv2.WINDOW_KEEPRATIO)
    cv2.resizeWindow(WINDOW_NAME, normal_window_width, normal_window_height)
    cv2.setMouseCallback(WINDOW_NAME, _mouse_callback, mouse_state)

    if not legacy_file:
        # Live selection is the main workflow: one window, one Enter/Space
        # commit, and no intermediate capture or selector launch.
        def change_exposure(key: int) -> None:
            nonlocal auto_exposure, exposure_ms
            if key == ord("0"):
                if _set_auto_exposure(camera, controls, cap=cap,
                                      windows_capabilities=windows_capabilities):
                    auto_exposure, exposure_ms = True, None
                    print("Exposure: auto")
            elif key == ord("."):
                actual = _set_manual_exposure(
                    camera, controls, DEFAULT_MANUAL_EXPOSURE_MS,
                    cap=cap, windows_capabilities=windows_capabilities,
                )
                if actual is not None:
                    auto_exposure, exposure_ms = False, actual
                    print(f"Exposure: {_format_number(actual)} ms")
            elif key in (ord("+"), ord("="), ord("-"), ord("_")):
                if not steps:
                    print("No manual exposure steps are available for this camera.")
                    return
                longer = key in (ord("+"), ord("="))
                if auto_exposure or exposure_ms is None:
                    requested = min(steps, key=lambda step: abs(step - (25.0 if longer else 15.0)))
                else:
                    index = _nearest_step_index(steps, exposure_ms)
                    requested = steps[max(0, index - 1) if longer else min(len(steps) - 1, index + 1)]
                actual = _set_manual_exposure(
                    camera, controls, requested, cap=cap,
                    windows_capabilities=windows_capabilities,
                )
                if actual is not None:
                    auto_exposure, exposure_ms = False, actual
                    print(f"Exposure: {_format_number(actual)} ms")

        host = {
            "name": WINDOW_NAME,
            "normal_size": (normal_window_width, normal_window_height),
            "screen_size": (screen_width, screen_height),
            "fullscreen": False,
            "normal_position": None,
        }
        print("Live ROI selection: Enter/Space save; P freeze; R rotate; Esc/Q exit")
        return selector_module.select_roi_live(reader, frame, host=host, on_key=change_exposure)

    print("")
    print("Preview controls")
    print("----------------")
    print("+ / -   longer / shorter manual exposure")
    print(".       manual exposure 20 ms")
    print("0       automatic exposure")
    print("g       gray on/off")
    print("i       inverse on/off")
    print("z       preview zoom 1x/2x/4x around mouse pointer")
    print("f       fullscreen on/off")
    print("Enter/Space  capture roi-fov.png and open image selector")
    print("Esc/Q        exit")

    window_seen = False
    try:
        while True:
            ok, raw = reader.read()
            if ok and raw is not None:
                frame = raw

            processed = _processed_frame(frame, gray=gray, inverse=inverse)
            zoom = ZOOM_LEVELS[zoom_index]
            viewport_rect = _viewport_rect(
                image_width, image_height, zoom, zoom_center
            )
            vx, vy, vw, vh = viewport_rect
            viewport = processed[vy : vy + vh, vx : vx + vw]
            if fullscreen:
                display, display_rect = _aspect_fit_with_rect(
                    viewport, screen_width, screen_height
                )
            else:
                display, display_rect = _aspect_fit_with_rect(
                    viewport, normal_window_width, normal_window_height
                )
            mouse_state["viewport_rect"] = viewport_rect
            mouse_state["display_rect"] = display_rect

            _set_window_title(
                auto_exposure=auto_exposure,
                exposure_ms=exposure_ms,
                gray=gray,
                inverse=inverse,
                zoom=zoom,
                fullscreen=fullscreen,
            )
            cv2.imshow(WINDOW_NAME, display)
            key = cv2.waitKey(10)

            try:
                visible = cv2.getWindowProperty(WINDOW_NAME, cv2.WND_PROP_VISIBLE)
                if visible > 0:
                    window_seen = True
                elif window_seen:
                    print("Preview window closed.")
                    return False
            except cv2.error:
                return False

            if key < 0:
                continue
            key &= 0xFF

            if key in (10, 13, 32):
                (write_capture or _write_fov)(output_path, processed)
                print(f"Captured: {output_path}")
                return True

            if key in (27, ord("q"), ord("Q")):
                print("Cancelled.")
                return False

            if key in (ord("g"), ord("G")):
                gray = not gray
                print(f"Gray: {'on' if gray else 'off'}")
                continue

            if key in (ord("i"), ord("I")):
                inverse = not inverse
                print(f"Inverse: {'on' if inverse else 'off'}")
                continue

            if key in (ord("f"), ord("F")):
                if not fullscreen:
                    # Remember the normal-window position before HighGUI changes
                    # the native window into fullscreen mode.  The zoom itself is
                    # already retained by zoom_index.
                    normal_window_position = _window_position()
                    cv2.setWindowProperty(
                        WINDOW_NAME, cv2.WND_PROP_FULLSCREEN, cv2.WINDOW_FULLSCREEN
                    )
                    fullscreen = True
                    print("Fullscreen: on")
                else:
                    # GTK/Wayland/X11 combinations do not always honour
                    # WND_PROP_FULLSCREEN=WINDOW_NORMAL.  Recreate the same named
                    # normal window so F is a reliable two-way toggle.
                    _recreate_normal_window(
                        normal_window_width,
                        normal_window_height,
                        position=normal_window_position,
                    )
                    cv2.setMouseCallback(WINDOW_NAME, _mouse_callback, mouse_state)
                    fullscreen = False
                    print("Fullscreen: off")
                continue

            if key in (ord("z"), ord("Z")):
                zoom_index = (zoom_index + 1) % len(ZOOM_LEVELS)
                zoom = ZOOM_LEVELS[zoom_index]
                if zoom == 1:
                    zoom_center = ((image_width - 1) / 2.0, (image_height - 1) / 2.0)
                else:
                    zoom_center = tuple(mouse_state.get("source", zoom_center))
                print(f"Preview zoom: {zoom}x")
                continue

            if key == ord("0"):
                if _set_auto_exposure(
                    camera,
                    controls,
                    cap=cap,
                    windows_capabilities=windows_capabilities,
                ):
                    auto_exposure = True
                    exposure_ms = None
                    print("Exposure: auto")
                continue

            if key == ord("."):
                actual = _set_manual_exposure(
                    camera,
                    controls,
                    DEFAULT_MANUAL_EXPOSURE_MS,
                    cap=cap,
                    windows_capabilities=windows_capabilities,
                )
                if actual is not None:
                    auto_exposure = False
                    exposure_ms = actual
                    print(f"Exposure: {_format_number(actual)} ms")
                continue

            if key in (ord("+"), ord("="), ord("-"), ord("_")):
                if not steps:
                    print("No manual exposure steps are available for this camera.")
                    continue

                longer = key in (ord("+"), ord("="))
                if auto_exposure or exposure_ms is None:
                    requested = 25.0 if longer else 15.0
                    # Respect cameras whose range excludes the canonical jump.
                    requested = min(steps, key=lambda step: abs(step - requested))
                else:
                    index = _nearest_step_index(steps, exposure_ms)
                    if longer:
                        index = max(0, index - 1)
                    else:
                        index = min(len(steps) - 1, index + 1)
                    requested = steps[index]

                actual = _set_manual_exposure(
                    camera,
                    controls,
                    requested,
                    cap=cap,
                    windows_capabilities=windows_capabilities,
                )
                if actual is not None:
                    auto_exposure = False
                    exposure_ms = actual
                    print(f"Exposure: {_format_number(actual)} ms")
                continue
    finally:
        try:
            cv2.destroyWindow(WINDOW_NAME)
        except cv2.error:
            pass


def _launch_selector(
    selector: Path,
    fov_path: Path,
    output_dir: Path,
    *,
    overwrite_authorized: bool,
) -> int:
    roi_path = output_dir / ROI_FILENAME
    argv = [
        sys.executable,
        str(selector),
        str(fov_path),
        "-o",
        str(roi_path),
    ]
    if overwrite_authorized:
        argv.append("-f")

    print("")
    print("Launching ROI selector...")
    try:
        result = subprocess.run(argv, check=False)
    except OSError as exc:
        raise ROICameraUSBError(f"unable to launch roi-select.py: {exc}") from exc
    return int(result.returncode)


def _load_selector(selector: Path):
    spec = importlib.util.spec_from_file_location("roi_select_live", selector)
    if spec is None or spec.loader is None:
        raise ROICameraUSBError(f"unable to load ROI selector: {selector}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    if not hasattr(module, "select_roi_live"):
        raise ROICameraUSBError(f"selector does not support live ROI: {selector}")
    return module


def _save_live_selection(selector_module, raw_roi, frame, output_dir: Path, *, force: bool, write_capture=None):
    import roi_common

    fov_path = output_dir / FOV_FILENAME
    roi_path = output_dir / ROI_FILENAME
    selected_path = output_dir / ROI_IMAGE_FILENAME
    height, width = frame.shape[:2]
    data = roi_common.create_roi(
        width, height, *raw_roi, name="roi",
        arbitrary_dimensions=False, adjustment="grow",
        selection={"tool": TOOL_NAME, "method": "manual-live",
                   "reference": FOV_FILENAME},
    )
    crop = selector_module.crop_final_roi(frame, data)
    if write_capture is None:
        _write_fov(fov_path, frame)
        selector_module.write_selected_image(selected_path, crop)
    else:
        write_capture(fov_path, frame)
        write_capture(selected_path, crop)
    roi_common.save_roi(data, roi_path, overwrite=force)
    print(f"Saved: {fov_path}, {roi_path}, {selected_path}")


def main() -> int:
    args = parse_args()

    if args.exposure is not None and args.exposure <= 0:
        print("ERROR: --exposure must be positive.", file=sys.stderr)
        return 2

    try:
        output_dir = _prepare_output_dir(args.output_dir)
        selector = _find_selector(args.selector)
        selector_module = None if args.legacy_file else _load_selector(selector)

        cameras = camera_usb.discover_cameras()
        if sys.platform == "win32":
            cameras = [
                candidate
                for candidate in cameras
                if camera_usb.get_capture_target(candidate) is not None
            ]
            if not cameras:
                raise ROICameraUSBError(
                    "no DirectShow-capable USB/UVC capture cameras detected"
                )

        camera = _select_camera(
            cameras,
            requested_key=args.camera,
            device_selector=args.device,
            camera_number=args.camera_number,
        )
        hardware_key = str(camera["key"])

        config, sources = _resolve_config(output_dir, args.config)
        usb_helpers = Path(__file__).resolve().parent.parent.parent.parent / "apps/capture/usb"
        if usb_helpers.is_dir() and str(usb_helpers) not in sys.path:
            sys.path.insert(0, str(usb_helpers))
        from camera_shared.image_metadata import resolve_attribution
        configured = config.get("capture", {})
        attribution = resolve_attribution(
            configured.get("artist") if args.artist is None else args.artist,
            configured.get("copyright") if args.copyright is None else args.copyright,
            legacy_copyright=(configured.get("legacy_copyright", False)
                              if args.legacy_copyright is None else args.legacy_copyright))
        settings = _effective_settings(config, hardware_key)

        modes = camera_usb.get_modes(camera)
        resolution, resolution_source = _choose_resolution(
            args.resolution,
            config,
            hardware_key,
            modes,
        )
        width, height = resolution
        mode = camera_usb.choose_capture_mode(
            modes,
            width,
            height,
            target_fps=PREVIEW_TARGET_FPS,
        )
        if mode is None:
            available = _available_resolutions(modes)
            details = ""
            if available:
                preview = ", ".join(f"{w}x{h}" for w, h in available[:12])
                if len(available) > 12:
                    preview += ", ..."
                details = f" Available: {preview}"
            raise ROICameraUSBError(
                f"resolution {width}x{height} has no discrete capture mode.{details}"
            )

        overwrite_authorized = args.force
        if not _overwrite_preflight(output_dir, args.force):
            print("Cancelled before opening camera.")
            return 0
        if not args.force:
            # If anything existed, Yes from the one preflight question authorizes
            # the complete workflow and must be passed to roi-select.py too.
            overwrite_authorized = any(
                (output_dir / name).exists()
                for name in (FOV_FILENAME, ROI_FILENAME, ROI_IMAGE_FILENAME)
            )

        controls = camera_usb.get_controls(camera)
        windows_capabilities: dict[str, Any] | None = None
        if sys.platform == "win32":
            windows_capabilities = _windows_capabilities(camera)

        print(f"{TOOL_NAME} {VERSION}")
        print("-----------------")
        print(f"Camera:     {camera.get('name', hardware_key)}")
        print(f"Hardware:   {hardware_key}")
        if camera.get("device"):
            print(f"Device:     {camera['device']}")
        if camera.get("serial"):
            print(f"Serial:     {camera['serial']}")
        if args.verbose:
            print("Config sources:", " -> ".join(map(str, sources)) or "defaults/CLI")
            print("Capture mode:", mode)
        if args.debug:
            print("Backend:", "DirectShow" if sys.platform == "win32" else "V4L2")
        print(f"Resolution: {width}x{height} ({resolution_source})")
        print(
            "Mode:       "
            f"{mode.get('pixel_format')} @ {_format_number(mode['selected_fps'])} fps "
            f"(target {_format_number(PREVIEW_TARGET_FPS)} fps)"
        )
        print(f"Output:     {output_dir / FOV_FILENAME}")
        if args.exposure is not None:
            print(f"Exposure:   {args.exposure:g} ms requested (CLI)")
        else:
            print("Exposure:   auto/default")
        if args.gain is not None:
            print(f"Gain:       {args.gain:g} requested (CLI)")

        if sys.platform == "win32":
            initial_auto_exposure = True
            initial_exposure_ms = None
        else:
            # CLI overrides are folded into a private settings copy so Linux
            # keeps the existing V4L2 control path.
            linux_settings = deepcopy(settings)
            exposure_settings = linux_settings.setdefault("exposure", {})
            if args.exposure is not None:
                exposure_settings["auto"] = False
                exposure_settings["exposure_ms"] = float(args.exposure)
            if args.gain is not None:
                exposure_settings["gain"] = float(args.gain)
            initial_auto_exposure, initial_exposure_ms = _apply_initial_controls(
                camera,
                controls,
                linux_settings,
            )

        cap = _open_capture(camera, mode)
        try:
            capture_stamp = _CaptureStamp(cap)
            write_capture = _capture_png_writer(camera, attribution, capture_stamp)
            # Some UVC devices reset controls when the stream starts. Reapply
            # desired settings after VideoCapture has configured the mode.
            if sys.platform == "win32":
                assert windows_capabilities is not None
                (
                    initial_auto_exposure,
                    initial_exposure_ms,
                    actual_gain,
                ) = _apply_windows_initial_controls(
                    cap,
                    camera,
                    settings,
                    windows_capabilities,
                    cli_exposure_ms=args.exposure,
                    cli_gain=args.gain,
                )
                if initial_auto_exposure:
                    print("Exposure:   automatic (DirectShow IAMCameraControl)")
                elif initial_exposure_ms is not None:
                    print(
                        "Exposure actual: "
                        f"{_format_number(initial_exposure_ms)} ms"
                    )
                if actual_gain is not None:
                    print(f"Gain actual: {_format_number(actual_gain)}")
            else:
                linux_settings = deepcopy(settings)
                exposure_settings = linux_settings.setdefault("exposure", {})
                if args.exposure is not None:
                    exposure_settings["auto"] = False
                    exposure_settings["exposure_ms"] = float(args.exposure)
                if args.gain is not None:
                    exposure_settings["gain"] = float(args.gain)
                initial_auto_exposure, initial_exposure_ms = _apply_initial_controls(
                    camera,
                    controls,
                    linux_settings,
                )

            captured = _preview_and_capture(
                cap,
                camera,
                controls,
                output_dir / FOV_FILENAME,
                initial_auto_exposure=initial_auto_exposure,
                initial_exposure_ms=initial_exposure_ms,
                windows_capabilities=windows_capabilities,
                selector_module=selector_module,
                legacy_file=args.legacy_file,
                capture_stamp=capture_stamp,
                write_capture=write_capture,
            )
        finally:
            cap.release()
            cv2.destroyAllWindows()

        if not captured:
            return 0

        if isinstance(captured, tuple):
            raw_roi, accepted_frame = captured
            _save_live_selection(
                selector_module, raw_roi, accepted_frame, output_dir,
                force=overwrite_authorized or args.force,
                write_capture=write_capture,
            )
            return 0

        rc = _launch_selector(
            selector,
            output_dir / FOV_FILENAME,
            output_dir,
            overwrite_authorized=overwrite_authorized or args.force,
        )
        if rc != 0:
            print(f"roi-select.py exited with status {rc}.", file=sys.stderr)
        return rc

    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130
    except (
        ROICameraUSBError,
        camera_common.CameraConfigError,
        OSError,
        ValueError,
        TypeError,
    ) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        if args.debug:
            traceback.print_exc()
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
