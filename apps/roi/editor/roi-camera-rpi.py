#!/usr/bin/env python3
"""Picamera2 port of roi-camera-usb.py, retaining the existing ROI selector.

Run with envrun rpi. Import and --help never discover or open cameras.
ROI helpers are selected from the installed directory or repository path,
independently of PYTHONPATH.
"""
from __future__ import annotations

VERSION = "1.0.2"

if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--version"]:
        print(f"roi-camera-rpi.py {VERSION}")
        raise SystemExit(0)

import argparse
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from typing import Any

os.environ.setdefault("NO_AT_BRIDGE", "1")
import cv2
import numpy as np

TOOL_NAME = "roi-camera-rpi.py"
WINDOW_NAME = "Raspberry Pi camera ROI source"
FOV_FILENAME = "roi-fov.png"
ROI_FILENAME = "roi.json"
ROI_IMAGE_FILENAME = "roi.png"
METADATA_FILENAME = "roi-camera-metadata.json"
OUTPUT_NAMES = (FOV_FILENAME, ROI_IMAGE_FILENAME, ROI_FILENAME, METADATA_FILENAME)
PREVIEW_TARGET_FPS = 30.0
DEFAULT_MANUAL_EXPOSURE_MS = 20.0
ZOOM_LEVELS = (1, 2, 4)
EXPOSURE_STEPS_MS = (1000., 900., 500., 250., 100., 50., 40., 25., 20.,
                     15., 10., 5., 2.5, 1., .75, .5, .25)
_HERE = Path(__file__).resolve().parent
SHARED_DIR = (_HERE / "rpi_preview" if (_HERE / "rpi_preview/camera_common.py").is_file()
              else _HERE if (_HERE / "camera_common.py").is_file()
              else Path(__file__).resolve().parents[3] / "shared/usb-tools/camera_tests_10")

_USB_HELPERS = _HERE if (_HERE/'camera_shared'/'__init__.py').is_file() else _HERE.parents[1]/'capture/usb'
if str(_USB_HELPERS) not in sys.path:
    sys.path.insert(0, str(_USB_HELPERS))
from camera_shared.terminal_output import add_output_arguments, configure_pi_logging, resolve_output_level


class ROICameraError(RuntimeError):
    """Camera selection, capture, preview or output failure."""


def _finite(value):
    return isinstance(value, (int, float, np.number)) and not isinstance(value, bool) and math.isfinite(value)


def _check(name, requested, observed, tolerance, passed, reason, *, required=True, mode=None):
    return dict(name=name, mode=mode, required=required, requested=requested,
                observed=observed, tolerance=tolerance, passed=passed, reason=reason)


def _failed_checks(checks):
    return [item for item in checks if item["required"] and not item["passed"]]


def _diagnostic_text(checks):
    return "; ".join(f"{c['name']}: requested={c['requested']}, observed={c['observed']}, "
                     f"tolerance={c['tolerance']}: {c['reason']}" for c in _failed_checks(checks))


def _diagnostic_json(value):
    """Keep invalid observations legible while emitting standards-compliant JSON."""
    if isinstance(value, dict):
        return {str(k): _diagnostic_json(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_diagnostic_json(v) for v in value]
    if isinstance(value, np.generic):
        return _diagnostic_json(value.item())
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    return value


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ROICameraError(f"unable to load module: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


camera_common = _load_module("_roi_rpi_camera_common", SHARED_DIR / "camera_common.py")
camera_rpi = _load_module("_roi_rpi_camera_backend", SHARED_DIR / "camera_rpi.py")
cli_input = _load_module("_roi_rpi_cli_input", SHARED_DIR / "cli_input.py")
roi_common = _load_module("_roi_rpi_roi_common", SHARED_DIR / "roi_common.py")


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


def _find_selector(path: str | None) -> Path:
    if path:
        candidate = Path(path).expanduser()
        if not candidate.is_file():
            raise ROICameraError(f"ROI selector not found: {candidate}")
        return candidate.resolve()

    for local in (Path(__file__).resolve().parent / "roi-select.py",
                  Path(__file__).resolve().parent / "rpi_preview/roi-select.py"):
        if local.is_file():
            return local

    found = shutil.which("roi-select.py")
    if found:
        return Path(found)

    raise ROICameraError(
        "roi-select.py was not found beside roi-camera-rpi.py, in rpi_preview, or on PATH"
    )


def _prepare_output_dir(path: str) -> Path:
    output_dir = Path(path).expanduser().resolve()
    if not output_dir.exists():
        raise ROICameraError(f"output directory does not exist: {output_dir}")
    if not output_dir.is_dir():
        raise ROICameraError(f"output path is not a directory: {output_dir}")
    return output_dir


def _overwrite_preflight(output_dir: Path, force: bool) -> bool:
    outputs = [output_dir / name for name in OUTPUT_NAMES]
    existing = [path for path in outputs if os.path.lexists(path)]
    if not existing or force:
        return True

    print("Existing ROI workflow output(s):")
    for path in existing:
        print(f"  {path.name}")

    if not sys.stdin.isatty():
        raise ROICameraError("ROI outputs already exist; use -f/--force to overwrite")

    return cli_input.input_yes_no("Overwrite ROI workflow outputs", default=False)


def _resolve_config(
    output_dir: Path,
    explicit_config: str | None,
) -> tuple[dict[str, Any], list[Path]]:
    try:
        return camera_common.resolve_config_tree(
            "rpi",
            start=output_dir,
            explicit=explicit_config,
        )
    except (camera_common.CameraConfigError, OSError, ValueError, TypeError) as exc:
        raise ROICameraError(f"unable to resolve RPi camera config: {exc}") from exc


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


def _nearest_step_index(steps: tuple[float, ...], exposure_ms: float) -> int:
    return min(range(len(steps)), key=lambda index: abs(steps[index] - exposure_ms))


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
    status_text: str = "",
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
    if status_text:
        flags.append(status_text)
    try:
        cv2.setWindowTitle(WINDOW_NAME, f"{WINDOW_NAME} - " + " | ".join(flags))
    except (cv2.error, AttributeError):
        pass


def _write_fov(path: Path, image) -> None:
    try:
        ok = cv2.imwrite(str(path), image)
    except cv2.error as exc:
        raise ROICameraError(f"unable to write {path.name}") from exc
    if not ok:
        raise ROICameraError(f"unable to write {path.name}")


def _load_capture_support():
    usb_helpers = Path(__file__).resolve().parent.parent.parent.parent / "apps/capture/usb"
    if usb_helpers.is_dir() and str(usb_helpers) not in sys.path:
        sys.path.insert(0, str(usb_helpers))
    from camera_shared import image_metadata
    return image_metadata


def _capture_png_writer(camera, attribution):
    _load_capture_support()
    from camera_shared.camera_session import encode_image
    from camera_shared.image_metadata import capture_metadata

    artist, copyright_notice = attribution

    def write(path, pixels, record):
        metadata = capture_metadata(
            software=f"{TOOL_NAME} {VERSION}", acquired_at=record.get("frame_received_at"),
            camera=camera, actual=record.get("frame_metadata"),
            white_balance_mode=record.get("white_balance", {}).get("mode"))
        path.write_bytes(encode_image(pixels, "png", 90, artist, metadata=metadata,
                                      copyright=copyright_notice))
    return write


def _preview_and_capture(
    cap: PicameraCapture,
    camera: dict[str, Any],
    controls: dict[str, dict[str, Any]],
    output_path: Path,
    *,
    initial_auto_exposure: bool,
    initial_exposure_ms: float | None,
    selector_module=None,
    legacy_file: bool = False,
    write_capture=None,
):
    # Warm up the stream with a few frames.  Do not impose a fixed multi-second
    # delay; the latest frame is always used when Enter/Space is pressed.
    frame = None
    for _ in range(8):
        ok, candidate = cap.read()
        if ok and candidate is not None:
            frame = candidate
    if frame is None:
        raise ROICameraError("camera did not return a frame")
    cap.print_focus_result()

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
    steps = _filtered_exposure_steps(controls.get("ExposureTime"))

    cv2.namedWindow(WINDOW_NAME, cv2.WINDOW_NORMAL | cv2.WINDOW_KEEPRATIO)
    cv2.resizeWindow(WINDOW_NAME, normal_window_width, normal_window_height)
    cv2.setMouseCallback(WINDOW_NAME, _mouse_callback, mouse_state)

    if not legacy_file:
        # Live selection is the main workflow: one window, one Enter/Space
        # commit, and no intermediate capture or selector launch.
        def change_exposure(key: int) -> None:
            nonlocal auto_exposure, exposure_ms
            if _interactive_settings(cap, key):
                return
            if key == ord("0"):
                if _set_auto_exposure(camera, controls, cap=cap):
                    auto_exposure, exposure_ms = True, None
                    print("Exposure: auto")
            elif key == ord("."):
                actual = _set_manual_exposure(
                    camera, controls, DEFAULT_MANUAL_EXPOSURE_MS,
                    cap=cap,
                )
                if actual is not None:
                    auto_exposure, exposure_ms = False, actual
                    print(f"Exposure requested: {_format_number(actual)} ms")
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
                )
                if actual is not None:
                    auto_exposure, exposure_ms = False, actual
                    print(f"Exposure requested: {_format_number(actual)} ms")

        host = {
            "name": WINDOW_NAME,
            "normal_size": (normal_window_width, normal_window_height),
            "screen_size": (screen_width, screen_height),
            "fullscreen": False,
            "normal_position": None,
        }
        print("Live ROI selection: Enter/Space save; P freeze; R rotate; Esc/Q exit")
        print("W: white balance menu (terminal)")
        if cap.af_supported:
            print("A: autofocus menu (terminal): Auto / Manual AF Lock / Manual Value")
        previous_cv2 = selector_module.cv2
        selector_module.cv2 = _PreviewCV2(previous_cv2, cap)
        try:
            return selector_module.select_roi_live(cap, frame, host=host, on_key=change_exposure)
        finally:
            selector_module.cv2 = previous_cv2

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
    print("w       white balance menu (terminal)")
    if cap.af_supported:
        print("a       autofocus menu (terminal): Auto / Manual AF Lock / Manual Value")
    print("Enter/Space  capture roi-fov.png and open image selector")
    print("Esc/Q        exit")

    window_seen = False
    try:
        while True:
            ok, raw = cap.read()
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
                status_text=str(cap.status_text()),
            )
            _PreviewCV2(cv2, cap).imshow(WINDOW_NAME, display)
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
            if _interactive_settings(cap, key):
                continue

            if key in (10, 13, 32):
                if write_capture is None:
                    _write_fov(output_path, processed)
                else:
                    write_capture(output_path, processed, cap.preview_record)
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
                )
                if actual is not None:
                    auto_exposure = False
                    exposure_ms = actual
                    print(f"Exposure requested: {_format_number(actual)} ms")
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
                )
                if actual is not None:
                    auto_exposure = False
                    exposure_ms = actual
                    print(f"Exposure requested: {_format_number(actual)} ms")
                continue
    finally:
        try:
            cv2.destroyWindow(WINDOW_NAME)
        except cv2.error:
            pass

def _positive_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("value must be finite and positive")
    return number


def _nonnegative_int(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("index must be nonnegative")
    return number


def _parse_focus_distance(text):
    original = text
    text = text.strip().lower()
    if text in ("inf", "infinity", "∞"):
        return dict(input=original, value=None, unit="inf", metres=None, infinite=True, lens_position=0.0)
    match = re.fullmatch(r"([+]?(?:\d+(?:[.,]\d*)?|[.,]\d+)(?:e[+-]?\d+)?)\s*(mm|cm|m)", text)
    if match is None:
        raise argparse.ArgumentTypeError("focus distance must be positive mm, cm, m, or inf (e.g. 75mm)")
    value = float(match[1].replace(",", "."))
    unit = match[2]
    metres = value * {"mm": .001, "cm": .01, "m": 1.0}[unit]
    if not _finite(metres) or metres <= 0 or not _finite(1 / metres):
        raise argparse.ArgumentTypeError("focus distance must convert to finite positive metres and dioptres")
    return dict(input=original, value=value, unit=unit, metres=metres, infinite=False, lens_position=1 / metres)


def _nominal_distance(position):
    if not _finite(position) or position < 0:
        return None
    metres = None if position == 0 else 1 / position
    if metres is not None and not _finite(metres):
        return None
    return {"metres": metres, "infinite": position == 0}


def _distance_label(distance):
    if distance is None:
        return "unknown"
    if distance["infinite"]:
        return "infinity"
    metres = distance["metres"]
    scale, unit = (1000, "mm") if metres < .01 else ((100, "cm") if metres < 1 else (1, "m"))
    return f"{metres * scale:.3g} {unit}"


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=(
        "Select a Raspberry Pi camera ROI live with Picamera2. "
        "Enter/Space saves; --legacy-file captures before image-based selection."))
    parser.add_argument("--version", action="version", version=f"{TOOL_NAME} {VERSION}")
    add_output_arguments(parser)
    parser.add_argument("-e", "--exposure", type=_positive_float, metavar="MS",
                        help="Manual exposure in ms; default AE unless rpicam.json requests manual.")
    parser.add_argument("-g", "--gain", type=_positive_float, metavar="MULTIPLIER",
                        help="Fixed analogue gain multiplier (not a USB gain register value).")
    parser.add_argument("-r", "--resolution", type=_parse_resolution, metavar="WIDTHxHEIGHT",
                        help="Output size: CLI, per-camera rpicam.json, then largest sensor mode.")
    parser.add_argument("-o", "--output-dir", default=".", metavar="DIR",
                        help="Existing output/config inheritance directory (default: current).")
    parser.add_argument("-c", "--config", help="Explicit rpicam.json configuration.")
    parser.add_argument("--camera", type=_nonnegative_int, metavar="INDEX",
                        help="Picamera2 camera Num index; never inferred from model.")
    parser.add_argument("-n", "--camera-number", type=int, metavar="N",
                        help="Choose entry N (starting at 1) from the detected camera list.")
    parser.add_argument("--device", metavar="ID", help="Select Picamera2 camera Id exactly.")
    parser.add_argument("--sensor-mode", type=_nonnegative_int, metavar="INDEX",
                        help="Zero-based sensor mode from --list-modes; default largest mode.")
    parser.add_argument("--af-mode", choices=("auto", "manual"),
                        help="auto = continuous AF; manual uses --af-lock, --focus-distance or --lens-position.")
    focus = parser.add_mutually_exclusive_group()
    focus.add_argument("--af-lock", action="store_true", help="Run autofocus_cycle, verify and lock focus.")
    focus.add_argument("--lens-position", type=float, metavar="VALUE", help="Manual lens position (dioptres).")
    focus.add_argument("--focus-distance", type=_parse_focus_distance, metavar="VALUE",
                       help="Approximate focus distance, e.g. 75mm, 7.5cm, 0.075m, inf; implies manual AF.")
    parser.add_argument("--wb-mode", choices=("auto", "manual"),
                        help="White balance mode; manual requires both gains (or manual config).")
    parser.add_argument("--sensor-temperature-warn", type=_positive_float, metavar="CELSIUS",
                        help="Optional internal sensor diagnostic warning threshold, NOT an ambient/safety limit.")
    parser.add_argument("--rgain", type=_positive_float, help="Manual red ColourGain.")
    parser.add_argument("--bgain", type=_positive_float, help="Manual blue ColourGain.")
    parser.add_argument("--list-cameras", action="store_true", help="Discover cameras, without starting capture.")
    parser.add_argument("--list-modes", action="store_true",
                        help="Open selected camera to list modes, without starting capture.")
    parser.add_argument("--selector", metavar="FILE", help="roi-select.py path (default: alongside program).")
    parser.add_argument("--artist", help="Optional image author, or empty to disable artist.txt.")
    parser.add_argument("--copyright", help="Optional image copyright notice.")
    parser.add_argument("--legacy-copyright", action=argparse.BooleanOptionalAction, default=None,
                        help="Use Artist as Copyright when no independent notice is configured.")
    parser.add_argument("--legacy-file", action="store_true", help="Capture, then launch file ROI selector.")
    parser.add_argument("-f", "--force", action="store_true", help="Overwrite workflow outputs without asking.")
    args = resolve_output_level(parser.parse_args(argv))
    if args.camera_number is not None and args.camera_number < 1:
        parser.error("--camera-number must start at 1")
    manual_value = args.lens_position is not None or args.focus_distance is not None
    if manual_value:
        if args.af_mode == "auto":
            parser.error("--focus-distance/--lens-position conflict with --af-mode auto")
        args.af_mode = "manual"
    if args.af_mode == "manual" and not (args.af_lock or manual_value):
        parser.error("--af-mode manual requires --af-lock, --focus-distance or --lens-position")
    if (args.af_lock or args.lens_position is not None) and args.af_mode != "manual":
        parser.error("--af-lock and --lens-position require --af-mode manual")
    if args.lens_position is not None and (not math.isfinite(args.lens_position) or args.lens_position < 0):
        parser.error("--lens-position must be finite and nonnegative")
    if (args.rgain is None) != (args.bgain is None):
        parser.error("--rgain and --bgain must be given together")
    if args.wb_mode == "auto" and args.rgain is not None:
        parser.error("manual ColourGains conflict with --wb-mode auto")
    return args


def _select_camera(cameras, *, index=None, device=None, camera_number=None):
    if not cameras:
        raise ROICameraError("no supported CSI camera detected")
    candidates = [c for c in cameras if (index is None or c["num"] == index)
                  and (device is None or c.get("id") == device)]
    if not candidates:
        raise ROICameraError("no detected CSI camera matches the selection")
    if camera_number is not None:
        if camera_number > len(candidates):
            raise ROICameraError("--camera-number is outside the detected camera list")
        return candidates[camera_number - 1]
    if len(candidates) == 1:
        return candidates[0]
    _print_cameras(candidates)
    if not sys.stdin.isatty():
        raise ROICameraError("multiple cameras detected; specify --camera INDEX")
    number = cli_input.input_int("Choose list entry (starting at 1)", default=1,
                                 min_value=1, max_value=len(candidates))
    return candidates[number - 1]


def _print_cameras(cameras):
    if not cameras:
        raise ROICameraError("no supported CSI camera detected")
    for entry, camera in enumerate(cameras, 1):
        print(f"{entry}: index={camera['num']} model={camera['model']} id={camera.get('id')}")


def _choose_mode(modes, index=None):
    if not modes:
        raise ROICameraError("camera did not report sensor modes")
    if index is not None:
        if index >= len(modes):
            raise ROICameraError("--sensor-mode is outside the reported mode list")
        if not modes[index].get("size"):
            raise ROICameraError("selected sensor mode has no reported dimensions")
        return modes[index]
    available = [mode for mode in modes if mode.get("size")]
    if not available:
        raise ROICameraError("camera did not report sensor mode dimensions")
    return max(available, key=lambda m: (m["size"][0] * m["size"][1], m.get("bit_depth", 0)))


def _bounds(controls, name):
    try:
        low, high = map(float, controls[name][:2])
    except (KeyError, TypeError, ValueError) as exc:
        raise ROICameraError(f"camera did not report valid {name} limits") from exc
    allow_zero = name in ("LensPosition", "ColourGains")
    if not (math.isfinite(low) and math.isfinite(high) and
            (low >= 0 if allow_zero else low > 0) and low <= high):
        raise ROICameraError(f"invalid camera {name} limits: {low}..{high}")
    return low, high


def _checked(value, limits, name):
    low, high = limits
    if not math.isfinite(value) or not low <= value <= high:
        raise ROICameraError(f"{name} {value:g} outside camera limits {low:g}..{high:g}")
    return value


def _picamera_factory(index):
    return camera_rpi._picamera2_class()(index)


class PicameraCapture:
    """Owned Picamera2 stream with OpenCV's read/release interface.

    The array and metadata always come from the same request. No request or
    camera-backed array escapes read(). Geometry is fixed for the whole session.
    """
    def __init__(self, camera, *, factory=None):
        self.camera = dict(camera)
        self.picam = (factory or _picamera_factory)(int(camera["num"]))
        self.started = False
        self.closed = False
        self.metadata = {}
        self.last_observed_metadata = {}
        self.pending = False
        self.flush = None
        self.last_timestamp = None
        self.manual_us = None
        self.fixed_gain = None
        self.expected_gain = None
        self.timeout = 5.0
        self.resolution = None
        self.preview_record = {}
        self.af_supported = False
        self.focus_target = None
        self.focus_state = {"supported": False, "mode": None, "method": None,
                            "requested_lens_position": None, "af_search_success": None,
                            "verified": False}
        self.wb_gains = None
        self.wb_state = {"mode": "auto", "requested_colour_gains": None, "verified": False}
        self.startup_lock = False
        self.last_verification = {}
        self.verification_history = []
        self.operation = None
        self.operation_active = False
        self.last_confirmed_focus = None
        self.diagnostic_dir = None
        self.failure_records = []
        self.temperature_warn = None
        self.temperature = {}
        self._temperature_above = False

    @property
    def modes(self):
        return self.picam.sensor_modes

    def configure(self, mode, resolution, settings, *, exposure_ms=None, gain=None,
                  af_mode=None, af_lock=False, lens_position=None,
                  wb_mode=None, rgain=None, bgain=None, focus_distance=None):
        # Picamera2 RGB888 arrays are B,G,R, matching OpenCV and the USB selector.
        config = self.picam.create_preview_configuration(
            main={"format": "RGB888", "size": resolution}, raw=None,
            sensor={"output_size": tuple(mode["size"]), "bit_depth": mode["bit_depth"]},
            buffer_count=4, queue=False)
        self.picam.configure(config)
        actual_config = self.picam.camera_configuration()
        actual = actual_config["main"]
        if tuple(actual["size"]) != tuple(resolution) or actual["format"] != "RGB888":
            raise ROICameraError(f"camera changed requested output geometry/format: {actual}")
        sensor = actual_config.get("sensor", {})
        if (tuple(sensor.get("output_size", ())) != tuple(mode["size"])
                or sensor.get("bit_depth") != mode["bit_depth"]):
            raise ROICameraError(f"camera changed requested sensor mode: {sensor}")
        self.resolution = tuple(resolution)
        self.controls = dict(self.picam.camera_controls)
        self.af_supported = "AfMode" in self.controls and "LensPosition" in self.controls
        self.focus_state["supported"] = self.af_supported
        if af_mode is not None and not self.af_supported:
            raise ROICameraError("camera has no AF/LensPosition support; explicit AF options are unavailable")
        self.exposure_limits = _bounds(self.controls, "ExposureTime")
        self.frame_limits = _bounds(self.controls, "FrameDurationLimits")
        self.gain_limits = _bounds(self.controls, "AnalogueGain")
        self.exposure_limits = (self.exposure_limits[0], min(self.exposure_limits[1], self.frame_limits[1]))
        exposure = settings.get("exposure", {})
        self.fixed_gain = gain if gain is not None else exposure.get("analogue_gain")
        if self.fixed_gain is not None:
            _checked(self.fixed_gain, self.gain_limits, "AnalogueGain")
        automatic = exposure_ms is None and exposure.get("auto", True)
        initial_ms = exposure_ms if exposure_ms is not None else exposure.get("exposure_ms", 20.0)
        self.set_exposure(None if automatic else initial_ms)
        wb = settings.get("white_balance", {})
        wb_auto = wb.get("auto", True) if wb_mode is None else wb_mode == "auto"
        if rgain is not None:
            wb_auto = False
        red = rgain if rgain is not None else wb.get("rgain")
        blue = bgain if bgain is not None else wb.get("bgain")
        self.set_white_balance(wb_auto, red, blue, verify=False)
        if "ev" in exposure:
            self.picam.set_controls({"ExposureValue": exposure["ev"]})
        if self.af_supported:
            self.startup_lock = af_lock
            if af_lock:
                if "AfTrigger" not in self.controls:
                    raise ROICameraError("camera has no AfTrigger control for autofocus_cycle")
                self.focus_state.update(mode="manual", method="af-lock")
            else:
                method = "distance" if focus_distance is not None else ("value" if af_mode == "manual" else "auto")
                self.set_focus(method, lens_position, verify=False, distance=focus_distance)
        return automatic, None if automatic else self.manual_us / 1000.0

    def set_exposure(self, milliseconds):
        previous_us = self.manual_us or self.metadata.get("ExposureTime", 83333)
        low_frame, max_frame = self.frame_limits
        min_frame = int(min(max_frame, max(low_frame, round(1_000_000 / PREVIEW_TARGET_FPS))))
        if milliseconds is None:
            # Explicit zero resets the manual override in Picamera2, including
            # its ExposureTimeMode/AnalogueGainMode compatibility layer.
            controls = {"AeEnable": True, "ExposureTime": 0,
                        "AnalogueGain": self.fixed_gain if self.fixed_gain is not None else 0.0,
                        "FrameDurationLimits": (min_frame, int(min(max_frame, max(min_frame, 83333))))}
            requested_us = None
            expected_gain = self.fixed_gain
        else:
            _checked(milliseconds * 1000, self.exposure_limits, "ExposureTime (us)")
            requested_us = int(round(milliseconds * 1000))
            expected_gain = self.fixed_gain
            if expected_gain is None:
                expected_gain = float(self.metadata.get("AnalogueGain", max(1.0, self.gain_limits[0])))
            _checked(expected_gain, self.gain_limits, "AnalogueGain")
            controls = {"AeEnable": False, "ExposureTime": requested_us,
                        "AnalogueGain": expected_gain,
                        "FrameDurationLimits": (min_frame, int(max_frame))}
        self.picam.set_controls(controls)
        self.manual_us, self.expected_gain = requested_us, expected_gain
        # After shortening exposure, old long-exposure requests can still be
        # in flight. The flush must have time to drain those too.
        self.timeout = max(5.0, 3 * max(previous_us, requested_us or 83333) / 1_000_000 + 2)
        self.pending = True
        self.flush = time.monotonic_ns()

    def start(self):
        self.picam.start(show_preview=False)
        self.started = True
        if self.startup_lock:
            self.set_focus("af-lock")

    def _changed(self):
        self.pending = True
        self.flush = time.monotonic_ns()

    def set_white_balance(self, automatic, red=None, blue=None, *, verify=True):
        if "AwbEnable" not in self.controls:
            raise ROICameraError("camera does not expose AwbEnable")
        gains = None
        controls = {"AwbEnable": automatic}
        if not automatic:
            if red is None or blue is None:
                raise ROICameraError("manual WB requires both Rgain and Bgain")
            limits = _bounds(self.controls, "ColourGains")
            for value in (red, blue):
                if value <= 0:
                    raise ROICameraError("ColourGains must be positive")
                _checked(value, limits, "ColourGains")
            # libcamera float[2] representation; retain the original request
            # separately and compare readback using the same float32 identity.
            gains = tuple(float(np.float32(value)) for value in (red, blue))
            if any(not math.isfinite(value) or value <= 0 for value in gains):
                raise ROICameraError("ColourGains cannot be represented as positive libcamera float32 values")
            controls["ColourGains"] = gains
        self.picam.set_controls(controls)
        self.wb_gains = gains
        self.wb_state = {"mode": "auto" if automatic else "manual",
                         "requested_colour_gains": None if automatic else [red, blue],
                         "control_colour_gains": gains, "verified": False}
        self._changed()
        if verify and self.started:
            self.read(record_preview=False)
            print(f"WB {self.wb_state['mode']}: requested={self.wb_state['requested_colour_gains']} "
                  f"actual={self.metadata.get('ColourGains')}")

    def set_focus(self, method, position=None, *, verify=True, distance=None):
        if method == "raw":
            method = "value"
        if distance is not None:
            position = distance["lens_position"]
        self.verification_history = []
        self.last_verification = {}
        self.operation = {"name": "focus", "method": method, "requested_lens_position": position,
                          "requested_distance": deepcopy(distance)}
        self.operation_active = True
        try:
            self._set_focus(method, position, verify=verify, distance=distance)
        except (ROICameraError, RuntimeError, ValueError, TypeError) as exc:
            self.focus_state["verified"] = False
            if not _failed_checks(self.last_verification.get("checks", [])):
                checks = [_check("FocusOperation", deepcopy(self.operation),
                                 self.last_observed_metadata.get("LensPosition"),
                                 {"camera_limits": self.controls.get("LensPosition")}, False, str(exc))]
                self._record_checks(checks, None, 0)
            self.operation["error"] = str(exc)
            raise ROICameraError(str(exc) + "; " + _diagnostic_text(self.last_verification.get("checks", []))) from exc
        finally:
            self.operation_active = False

    def _set_focus(self, method, position=None, *, verify=True, distance=None):
        if not self.af_supported:
            raise ROICameraError("camera has no AF/LensPosition support")
        from libcamera import controls as lc_controls

        if method == "auto":
            self.picam.set_controls({"AfMode": lc_controls.AfModeEnum.Continuous})
            self.focus_target = None
            self.focus_state = {"supported": True, "mode": "auto", "method": "continuous",
                                "requested_lens_position": None, "af_search_success": None,
                                "verified": False}
        elif method in ("value", "distance", "af-lock"):
            limits = _bounds(self.controls, "LensPosition")
            if method in ("value", "distance"):
                if position is None:
                    raise ROICameraError("manual focus requires LensPosition")
                _checked(position, limits, "LensPosition")
                target = float(position)
            else:
                if not self.started or "AfTrigger" not in self.controls:
                    raise ROICameraError("AF lock requires a running camera with AfTrigger")
                self.focus_target = None
                self.focus_state = {"supported": True, "mode": "manual", "method": method,
                                    "requested_lens_position": None, "af_search_success": None,
                                    "verified": False}
                try:
                    job = self.picam.autofocus_cycle(wait=False)
                    success = self.picam.wait(job, timeout=max(30.0, 4 * self.timeout))
                except Exception as exc:
                    self.focus_state["af_search_success"] = False
                    self._record_checks([_check("AutofocusCycle", True, None,
                                               {"timeout_seconds": max(30.0, 4 * self.timeout)}, False,
                                               str(exc), mode="auto-search")], None, 0)
                    raise ROICameraError(f"AF search failed; focus is NOT locked: {exc}") from exc
                self.focus_state["af_search_success"] = bool(success)
                self._record_checks([_check("AutofocusCycle", True, bool(success), None, bool(success),
                                           "AF algorithm reported success" if success else "AF algorithm reported failure",
                                           mode="auto-search")], None, 0)
                if not success:
                    raise ROICameraError("AF search failed; focus is NOT locked")
                self._changed()
                self.read(record_preview=False)
                target = self.metadata.get("LensPosition")
                search_ok = self.metadata.get("AfState") == lc_controls.AfStateEnum.Focused
                self._record_checks([_check("AfSearchState", int(lc_controls.AfStateEnum.Focused),
                                           self.metadata.get("AfState"), {"absolute": 0}, search_ok,
                                           "AF search reported Focused" if search_ok else "search did not report Focused",
                                           mode="auto-search"),
                                     _check("AfSearchLensPosition", {"within_camera_limits": limits}, target,
                                            {"absolute": 0}, _finite(target) and limits[0] <= target <= limits[1],
                                            "finite in-range position required for lock", mode="auto-search")], None, 0)
                if (target is None or self.metadata.get("AfState") != lc_controls.AfStateEnum.Focused):
                    raise ROICameraError("AF did not provide focused LensPosition metadata; focus is NOT locked")
                _checked(float(target), limits, "AF LensPosition readback")
            self.picam.set_controls({"AfMode": lc_controls.AfModeEnum.Manual, "LensPosition": target})
            self.focus_target = target
            self.focus_state = {"supported": True, "mode": "manual", "method": method,
                                "requested_lens_position": position if method in ("value", "distance") else None,
                                "requested_distance": deepcopy(distance),
                                "lock_target": target,
                                "af_search_success": True if method == "af-lock" else None,
                                "verified": False}
        else:
            raise ROICameraError(f"unknown AF method: {method}")
        self._changed()
        if verify and self.started:
            self.read(record_preview=False)
            if self.focus_target is not None and not self.focus_state["verified"]:
                raise ROICameraError("LensPosition readback failed; focus is NOT locked")
            self.print_focus_result()

    def print_focus_result(self):
        state = self.focus_state
        actual = self.metadata.get("LensPosition")
        if state["mode"] != "manual":
            print("Focus: continuous autofocus")
            return
        if not state["verified"]:
            print("Focus position verified: NO")
            return
        if state.get("af_search_success"):
            print("Autofocus completed successfully.\n\nFocus locked.")
            print(f"Approximate distance: {_distance_label(_nominal_distance(actual))}")
            print(f"LensPosition:         {actual:.6g} D\nVerified:             YES")
        else:
            if state.get("requested_distance"):
                print(f"Requested focus distance: {_distance_label(state['requested_distance'])}")
            print(f"Requested LensPosition:   {self.focus_target:.6g} D")
            print(f"Actual LensPosition:      {actual:.6g} D\nFocus position verified:  YES")
        print("Distance is approximate; metadata verifies the control position, not optical sharpness.")

    def _snapshot(self):
        focus = dict(self.focus_state, actual_lens_position=self.metadata.get("LensPosition"),
                     af_state=self.metadata.get("AfState"),
                     actual_nominal_distance=_nominal_distance(self.metadata.get("LensPosition")),
                     verification_scope="control metadata only", optical_focus_verified=False)
        wb = dict(self.wb_state, actual_colour_gains=self.metadata.get("ColourGains"))
        return {"tool": TOOL_NAME, "camera": self.camera, "af": focus, "white_balance": wb,
                "exposure": {"mode": "auto" if self.manual_us is None else "manual",
                             "requested_us": self.manual_us, "actual_us": self.metadata.get("ExposureTime"),
                             "requested_analogue_gain": self.expected_gain,
                             "actual_analogue_gain": self.metadata.get("AnalogueGain")},
                "frame_metadata": deepcopy(self.metadata), "verification": deepcopy(self.last_verification),
                "temperature": deepcopy(self.temperature)}

    def status_text(self):
        # This describes the displayed frame, even while the selector is frozen
        # and an interactive control measurement has read newer camera frames.
        record = self.preview_record or self._snapshot()
        af, wb = record["af"], record["white_balance"]
        focus = "AF unavailable"
        if af["supported"]:
            focus = f"AF {af['mode']}/{af['method']} LP={af.get('actual_lens_position')}"
            if af["mode"] == "manual":
                focus += " position verified" if af["verified"] else " UNVERIFIED"
            focus += " (~" + _distance_label(af.get("actual_nominal_distance")) + ")"
        exposure = record["exposure"]
        return (f"{focus} | WB {wb['mode']} gains={wb.get('actual_colour_gains')} | "
                f"EXP {exposure['mode']} actual={exposure['actual_us']} us")

    def requested_controls(self):
        return {"ExposureTime": {"mode": "auto" if self.manual_us is None else "manual", "value": self.manual_us},
                "AnalogueGain": {"mode": "auto" if self.expected_gain is None else "manual", "value": self.expected_gain},
                "ColourGains": {"mode": self.wb_state["mode"], "value": self.wb_gains},
                "LensPosition": {"mode": self.focus_state["mode"], "value": self.focus_target}}

    def _control_checks(self, metadata):
        checks = []
        def scalar(name, target, tolerance, mode):
            actual = metadata.get(name)
            if target is None:
                checks.append(_check(name, None, actual, None, None,
                                     "automatically controlled; no fixed target", required=False, mode=mode))
                return
            valid = _finite(actual)
            passed = valid and math.isclose(float(actual), float(target), abs_tol=tolerance, rel_tol=0.0)
            reason = "within tolerance" if passed else (
                "missing or non-finite metadata" if not valid else "outside tolerance")
            checks.append(_check(name, target, actual, {"absolute": tolerance, "relative": 0.0},
                                 passed, reason, mode=mode))
        scalar("ExposureTime", self.manual_us, max(100, (self.manual_us or 0) * .02),
               "auto" if self.manual_us is None else "manual")
        scalar("AnalogueGain", self.expected_gain, max(.05, (self.expected_gain or 0) * .05),
               "auto" if self.expected_gain is None else "manual")
        actual = metadata.get("ColourGains")
        if self.wb_gains is None:
            checks.append(_check("ColourGains", None, actual, None, None,
                                 "auto WB; no fixed gain target", required=False, mode="auto"))
        else:
            valid = (isinstance(actual, (tuple, list)) and len(actual) == 2 and
                     all(_finite(v) and v > 0 for v in actual))
            passed = valid and tuple(float(np.float32(v)) for v in actual) == self.wb_gains
            checks.append(_check("ColourGains", self.wb_gains, actual,
                                 {"representation": "float32", "absolute": 0.0}, passed,
                                 "float32 identity" if passed else "missing/invalid metadata or float32 mismatch",
                                 mode="manual"))
        scalar("LensPosition", self.focus_target, max(.01, abs(self.focus_target or 0) * .01),
               self.focus_state["mode"])
        # Idle is normal in Manual. This state is observational here, not an
        # optical focus criterion. Only the separate AF search checks Focused.
        checks.append(_check("AfState", None, metadata.get("AfState"), None, None,
                             "observed only; Manual expects Idle, not Focused", required=False,
                             mode=self.focus_state["mode"]))
        checks.append(_check("AeState", None, metadata.get("AeState"), None, None,
                             "observed only; auto AE need not equal a fixed exposure/gain", required=False))
        return checks

    def _matches(self, metadata):
        return not _failed_checks(self._control_checks(metadata))

    def _observe_temperature(self, metadata):
        value = metadata.get("SensorTemperature")
        above = _finite(value) and self.temperature_warn is not None and value >= self.temperature_warn
        self.temperature = {"sensor_celsius": value, "warning_threshold_celsius": self.temperature_warn,
                            "warning": bool(above), "kind": "internal sensor/module temperature",
                            "threshold_kind": "user diagnostic threshold, not ambient or safety rating"}
        if above and not self._temperature_above:
            print(f"WARNING: SensorTemperature={value:g} C exceeds configured diagnostic threshold "
                  f"{self.temperature_warn:g} C. This is internal sensor/module temperature, "
                  "not ambient temperature or a manufacturer safety limit.", file=sys.stderr)
        self._temperature_above = bool(above)

    def _record_checks(self, checks, attempt, matches):
        self.last_verification = {"attempt": attempt, "consecutive_matches": matches,
                                  "phase": "operation" if attempt is None else ("settling" if self.pending else "stream"),
                                  "required_matches": None if attempt is None else (3 if self.pending else 1),
                                  "acquisition_frames": 16,
                                  "confirmation_reserve_frames": 2, "flush_requested_ns": self.flush,
                                  "checks": checks, "temperature": deepcopy(self.temperature)}
        self.verification_history.append(deepcopy(self.last_verification))
        self.verification_history = self.verification_history[-64:]

    def read(self, *, record_preview=True):
        if self.closed or not self.started:
            raise ROICameraError("read requested from a stopped camera")
        if not self.operation_active:
            self.verification_history = []
        settling = self.pending
        matches = 0
        # Sixteen acquisition attempts, plus up to two confirmations if a
        # matching run has started. The reserve cannot start a new matching run.
        for attempt in range(18 if settling else 1):
            if settling and attempt >= 16 and matches == 0:
                break
            request = None
            checks = []
            try:
                job = self.picam.capture_request(wait=False, flush=self.flush)
                request = self.picam.wait(job, timeout=self.timeout)
                metadata = dict(request.get_metadata())
                self.last_observed_metadata = metadata
                self._observe_temperature(metadata)
                checks = self._control_checks(metadata)
                timestamp = metadata.get("SensorTimestamp")
                fresh = (_finite(timestamp) and timestamp > 0 and
                         (self.last_timestamp is None or timestamp > self.last_timestamp))
                checks.append(_check("SensorTimestamp", {"greater_than": self.last_timestamp}, timestamp,
                                     {"absolute": 0}, fresh,
                                     "strictly increasing" if fresh else "missing, invalid or stale SensorTimestamp"))
                if self.flush is not None:
                    exposure = metadata.get("ExposureTime")
                    start = timestamp - exposure * 1000 if _finite(timestamp) and _finite(exposure) and exposure > 0 else None
                    after = start is not None and start >= self.flush
                    checks.append(_check("ExposureStartAfterControls", {"at_least_ns": self.flush}, start,
                                         {"absolute": 0}, after,
                                         "post-control exposure" if after else "missing timestamp/exposure or pre-control frame"))
                if not fresh:
                    self._record_checks(checks, attempt + 1, 0)
                    raise ROICameraError(_diagnostic_text(checks))
                self.last_timestamp = timestamp
                control_match = not _failed_checks(checks)
                if settling:
                    warm = attempt >= 3
                    checks.append(_check("PipelineWarmup", 3, min(attempt, 3), {"absolute": 0}, warm,
                                         "pipeline frames discarded" if warm else "initial pipeline frame discarded"))
                    matches = matches + 1 if warm and control_match else 0
                    checks.append(_check("ConsecutiveMatches", 3, matches, {"absolute": 0}, matches >= 3,
                                         "confirmed" if matches >= 3 else "insufficient consecutive matching fresh frames"))
                else:
                    matches = int(control_match)
                self._record_checks(checks, attempt + 1, matches)
                if settling and matches < 3:
                    continue
                if not control_match:
                    raise ROICameraError("manual controls changed after confirmation; " + _diagnostic_text(checks))
                frame = request.make_array("main").copy()
                w, h = self.resolution
                shape_ok = frame.shape == (h, w, 3) and frame.dtype == np.uint8
                checks.append(_check("FrameShape", [h, w, 3, "uint8"], [*frame.shape, str(frame.dtype)],
                                     {"absolute": 0}, shape_ok, "valid" if shape_ok else "unexpected camera frame"))
                self.last_verification["checks"] = deepcopy(checks)
                self.verification_history[-1] = deepcopy(self.last_verification)
                if not shape_ok:
                    raise ROICameraError(_diagnostic_text(checks))
                self.metadata = metadata
                if self.focus_target is not None:
                    self.focus_state["verified"] = True
                if self.af_supported and _finite(metadata.get("LensPosition")):
                    self.last_confirmed_focus = float(metadata["LensPosition"])
                self.wb_state["verified"] = self.wb_gains is not None
                self.pending = False
                self.flush = None
                if record_preview:
                    self.preview_record = self._snapshot()
                    self.preview_record["frame_received_at"] = datetime.now().astimezone().isoformat(
                        timespec="microseconds")
                return True, frame
            except Exception as exc:
                self.focus_state["verified"] = False
                self.wb_state["verified"] = False
                if not isinstance(exc, ROICameraError):
                    checks.append(_check("CaptureRequest", "completed request", None,
                                         {"timeout_seconds": self.timeout}, False, str(exc)))
                    self._record_checks(checks, attempt + 1, matches)
                raise ROICameraError(f"Picamera2 capture failed: {exc}") from exc
            finally:
                if request is not None:
                    request.release()
        self.focus_state["verified"] = False
        self.wb_state["verified"] = False
        raise ROICameraError("camera did not settle; focus lock not confirmed; " +
                             _diagnostic_text(self.last_verification.get("checks", [])))

    def release(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.picam.cancel_all_and_flush()
        finally:
            try:
                # Also stop a partially started camera after start() fails.
                if self.started or getattr(self.picam, "started", False):
                    self.picam.stop()
            finally:
                self.started = False
                self.picam.close()


def _filtered_exposure_steps(control):
    if control is None:
        return ()
    return tuple(ms for ms in EXPOSURE_STEPS_MS if control[0] <= ms * 1000 <= control[1])


def _set_manual_exposure(camera, controls, requested_ms, *, cap):
    del camera, controls
    try:
        cap.set_exposure(requested_ms)
    except ROICameraError as exc:
        print(f"Exposure unchanged: {exc}")
        return None
    return cap.manual_us / 1000.0


def _set_auto_exposure(camera, controls, *, cap):
    del camera, controls
    cap.set_exposure(None)
    return True


class _PreviewCV2:
    """Add state to title and a display-only copy, including in fullscreen."""
    def __init__(self, cv_module, cap):
        self.module = cv_module
        self.cap = cap

    def __getattr__(self, name):
        return getattr(self.module, name)

    def setWindowTitle(self, name, title):
        return self.module.setWindowTitle(name, f"{title} | {self.cap.status_text()}")

    def imshow(self, name, canvas):
        shown = canvas.copy()
        # Work on the rendered canvas; neither source pixels nor the selector's
        # coordinate geometry/display buffer is changed by this annotation.
        scale = min(.55, max(.25, shown.shape[1] / 1400))
        spacing = max(14, round(26 * scale / .55))
        lines = str(self.cap.status_text()).split(" | ")
        self.module.rectangle(shown, (0, 0), (shown.shape[1] - 1, spacing * len(lines) + 4), 0, -1)
        colour = 255 if shown.ndim == 2 else (255, 255, 255)
        for index, line in enumerate(lines, 1):
            self.module.putText(shown, line, (5, spacing * index), self.module.FONT_HERSHEY_SIMPLEX,
                                scale, colour, 1, self.module.LINE_AA)
        return self.module.imshow(name, shown)


def _interactive_settings(cap, key):
    if key not in (ord("a"), ord("A"), ord("w"), ord("W")):
        return False
    focus = key in (ord("a"), ord("A"))
    if focus and not cap.af_supported:
        print("This camera has no software focus controls.")
        return True
    if not sys.stdin.isatty():
        print("Settings menus require a terminal; use the AF/WB CLI options instead.")
        return True
    print("Enter settings in the terminal, then return to the preview window.")
    if focus:
        _focus_menu(cap)
    else:
        method = cli_input.input_choice("White balance", ("auto", "manual"), default="auto")
        red = blue = None
        if method == "manual":
            low, high = _bounds(cap.controls, "ColourGains")
            low = max(low, float(np.finfo(np.float32).tiny))
            red = cli_input.input_float("Rgain", min_value=low, max_value=high)
            blue = cli_input.input_float("Bgain", min_value=low, max_value=high)
        cap.set_white_balance(method == "auto", red, blue)
    return True


def _focus_menu(cap):
    previous = cap.last_confirmed_focus
    failed = False
    while True:
        print("Focus mode:\n  auto      Continuous autofocus\n  lock      Autofocus once and lock\n"
              "  distance  Set approximate focus distance\n  raw       Set LensPosition in dioptres")
        print("value is an alias for raw; cancel returns without a change.")
        choices = ("auto", "lock", "distance", "raw", "value", "cancel")
        if previous is not None:
            print(f"restore   Restore previous readable position: {previous:g} D (manual)")
            choices += ("restore",)
        method = cli_input.input_choice("Focus", choices, default="auto")
        if method == "cancel":
            if not failed:
                return
            if previous is None:
                print("No previous position is available. Choose a verifiable focus setting before resuming.")
                continue
            method = "restore"
        try:
            if method == "distance":
                text_value = cli_input.input_text("Approximate focus distance (mm/cm/m/inf)")
                try:
                    distance = _parse_focus_distance(text_value)
                except argparse.ArgumentTypeError as exc:
                    cap.last_verification = {"checks": [_check("FocusDistanceInput", text_value, None, None, False, str(exc))]}
                    cap.verification_history = [deepcopy(cap.last_verification)]
                    raise
                cap.set_focus("distance", distance=distance)
            elif method == "restore":
                cap.set_focus("value", previous)
            else:
                position = None
                if method in ("raw", "value"):
                    low, high = _bounds(cap.controls, "LensPosition")
                    position = cli_input.input_float("LensPosition (dioptres)", min_value=low, max_value=high)
                cap.set_focus("af-lock" if method == "lock" else ("value" if method == "raw" else method), position)
            return
        except (ROICameraError, RuntimeError, ValueError, TypeError, argparse.ArgumentTypeError) as exc:
            failed = True
            print(f"Focus change failed: {exc}", file=sys.stderr)
            _write_failure_report(cap.diagnostic_dir, cap, exc)
            # A timed-out async job must not consume requests during a retry.
            try:
                cap.picam.cancel_all_and_flush()
            except Exception as cleanup_error:
                print(f"Unable to cancel pending camera jobs: {cleanup_error}", file=sys.stderr)
            print("Returning to Focus menu; retry, choose auto, or restore the previous position.")


@contextmanager
def _selector_imports():
    """Bind the selected schema helper without replacing another application's import."""
    previous = sys.modules.get("roi_common")
    sys.modules["roi_common"] = roi_common
    try:
        yield
    finally:
        if previous is None:
            sys.modules.pop("roi_common", None)
        else:
            sys.modules["roi_common"] = previous


def _load_selector(selector: Path):
    with _selector_imports():
        module = _load_module("_roi_rpi_live_selector", selector)
    if not callable(getattr(module, "select_roi_live", None)):
        raise ROICameraError(f"selector does not support live ROI: {selector}")
    return module


def _publish_outputs(stage: Path, output_dir: Path, *, force: bool):
    """Publish one validated trio, restoring previous files on ordinary I/O failure.

    This is not a power-loss-atomic multi-file transaction. A lock excludes other
    instances of this tool; no-force uses hard links for race-safe no-clobber.
    """
    data = roi_common.load_roi(stage / ROI_FILENAME)
    fov = cv2.imread(str(stage / FOV_FILENAME), cv2.IMREAD_UNCHANGED)
    crop = cv2.imread(str(stage / ROI_IMAGE_FILENAME), cv2.IMREAD_UNCHANGED)
    a = data["roi"]["absolute"]
    if fov is None or fov.shape[:2] != (data["image"]["height"], data["image"]["width"]):
        raise ROICameraError("FOV and ROI JSON dimensions do not match")
    expected = fov[a["y0"]:a["y1"] + 1, a["x0"]:a["x1"] + 1]
    if crop is None or not np.array_equal(crop, expected):
        raise ROICameraError("roi.png does not match the selected pixels of roi-fov.png")
    with (stage / METADATA_FILENAME).open(encoding="utf-8") as handle:
        metadata = json.load(handle)
    if metadata.get("image") != data["image"]:
        raise ROICameraError("capture metadata and FOV dimensions do not match")
    lock = output_dir / ".roi-camera.lock"
    fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    backups, published = {}, []
    try:
        for name in OUTPUT_NAMES:
            destination = output_dir / name
            if os.path.lexists(destination):
                if not force:
                    raise FileExistsError(destination)
                if destination.is_symlink() or not destination.is_file():
                    raise ROICameraError(f"refusing to replace non-regular output: {destination}")
                backup = stage / (name + ".backup")
                shutil.copy2(destination, backup)
                backups[name] = backup
        try:
            for name in OUTPUT_NAMES:
                if force:
                    os.replace(stage / name, output_dir / name)
                else:
                    os.link(stage / name, output_dir / name)
                published.append(name)
        except BaseException:
            for name in reversed(published):
                if name in backups:
                    os.replace(backups[name], output_dir / name)
                else:
                    (output_dir / name).unlink()
            raise
    finally:
        os.close(fd)
        lock.unlink()


def _write_metadata(stage, data, capture, workflow):
    if capture:
        identity = _load_capture_support().public_camera_identity(capture.get("camera"))
        from camera_shared.dataset_metadata import portable_request_metadata
        capture = dict(capture, camera=identity,
                       frame_metadata=portable_request_metadata(capture.get("frame_metadata")))
    record = {"tool": TOOL_NAME, "workflow": workflow, "image": data["image"],
              "files": {"fov": FOV_FILENAME, "roi": ROI_FILENAME, "crop": ROI_IMAGE_FILENAME},
              "capture": capture}
    (stage / METADATA_FILENAME).write_text(
        json.dumps(record, indent=2, default=str, allow_nan=False) + "\n", encoding="utf-8")


def _save_live_selection(selector_module, raw_roi, frame, output_dir: Path, *, force: bool, metadata=None, write_capture=None):
    height, width = frame.shape[:2]
    data = roi_common.create_roi(
        width, height, *raw_roi, name="roi", arbitrary_dimensions=False, adjustment="grow",
        selection={"tool": TOOL_NAME, "method": "manual-live", "reference": FOV_FILENAME})
    crop = selector_module.crop_final_roi(frame, data)
    with tempfile.TemporaryDirectory(prefix=".roi-camera-", dir=output_dir) as temp:
        stage = Path(temp)
        if write_capture is None:
            _write_fov(stage / FOV_FILENAME, frame)
            selector_module.write_selected_image(stage / ROI_IMAGE_FILENAME, crop)
        else:
            write_capture(stage / FOV_FILENAME, frame, metadata)
            write_capture(stage / ROI_IMAGE_FILENAME, crop, metadata)
        roi_common.save_roi(data, stage / ROI_FILENAME)
        _write_metadata(stage, data, metadata, "live (display effects do not alter saved source)")
        _publish_outputs(stage, output_dir, force=force)
    print("Saved: " + ", ".join(str(output_dir / name) for name in OUTPUT_NAMES))


def _launch_selector(selector, fov_path, output_dir, *, overwrite_authorized):
    # A small subprocess bootstrap makes the chosen helper independent of both
    # PYTHONPATH and the custom selector's own directory. No source is modified.
    bootstrap = (
        "import importlib.util, runpy, sys; "
        "s=importlib.util.spec_from_file_location('roi_common', sys.argv.pop(1)); "
        "m=importlib.util.module_from_spec(s); sys.modules['roi_common']=m; "
        "s.loader.exec_module(m); p=sys.argv.pop(1); sys.argv[0]=p; "
        "runpy.run_path(p, run_name='__main__')")
    argv = [sys.executable, "-c", bootstrap, str(SHARED_DIR / "roi_common.py"),
            str(selector.resolve()), str(fov_path), "-o", str(output_dir / ROI_FILENAME)]
    if overwrite_authorized:
        argv.append("-f")
    return subprocess.run(argv, check=False).returncode


def _finish_legacy(selector, stage, output_dir, *, force, metadata=None, write_capture=None):
    rc = _launch_selector(selector, stage / FOV_FILENAME, stage, overwrite_authorized=False)
    if rc:
        return rc
    if not (stage / ROI_FILENAME).exists():
        print("ROI selection cancelled; existing outputs preserved.")
        return 0
    data = roi_common.load_roi(stage / ROI_FILENAME)
    data["selection"]["reference"] = FOV_FILENAME
    roi_common.save_roi(data, stage / ROI_FILENAME, overwrite=True)
    if write_capture is not None:
        crop_path = stage / ROI_IMAGE_FILENAME
        pixels = cv2.imdecode(np.frombuffer(crop_path.read_bytes(), np.uint8), cv2.IMREAD_UNCHANGED)
        if pixels is None:
            raise ROICameraError("unable to read the selected crop")
        write_capture(crop_path, pixels, metadata)
    _write_metadata(stage, data, metadata, "legacy-file (display grayscale/inverse applied to saved source)")
    _publish_outputs(stage, output_dir, force=force)
    print("Saved: " + ", ".join(str(output_dir / name) for name in OUTPUT_NAMES))
    return 0


def _write_failure_report(output_dir, cap, error):
    """Record a failed camera operation separately from any accepted ROI set."""
    record = {"tool": TOOL_NAME, "status": "failed", "error": str(error),
              "accepted_frame": None, "camera": cap.camera,
              "requested_af": cap.focus_state, "requested_white_balance": cap.wb_state,
              "requested_controls": cap.requested_controls(), "operation": cap.operation,
              "last_observed_metadata": cap.last_observed_metadata,
              "last_verification": cap.last_verification,
              "verification_history": cap.verification_history,
              "temperature": cap.temperature}
    record = _diagnostic_json(deepcopy(record))
    cap.failure_records.append(record)
    if output_dir is None:
        print("Failure diagnostics retained in memory (no output directory configured).", file=sys.stderr)
        return
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=output_dir,
                                         prefix=time.strftime("roi-camera-error-%Y%m%d-%H%M%S-"),
                                         suffix=".json", delete=False) as handle:
            json.dump(record, handle, indent=2, default=str, allow_nan=False)
            handle.write("\n")
            print(f"Failure metadata: {handle.name}", file=sys.stderr)
    except OSError as exc:
        print(f"Unable to save failure metadata: {exc}", file=sys.stderr)


def main(argv=None) -> int:
    args = parse_args(argv)
    configure_pi_logging(args.debug)
    try:
        if not (args.list_cameras or args.list_modes):
            output_dir = _prepare_output_dir(args.output_dir)
            selector = _find_selector(args.selector)
            selector_module = None if args.legacy_file else _load_selector(selector)
            config, sources = _resolve_config(output_dir, args.config)
            existing = any(os.path.lexists(output_dir / name) for name in OUTPUT_NAMES)
            if not _overwrite_preflight(output_dir, args.force):
                print("Cancelled before opening camera.")
                return 0
            overwrite = args.force or existing
        cameras = camera_rpi.discover_cameras(index=args.camera, device=args.device)
        if args.list_cameras:
            _print_cameras(cameras)
            return 0 if cameras else 2
        camera = _select_camera(cameras, index=args.camera, device=args.device,
                                camera_number=args.camera_number)
        cap = PicameraCapture(camera)
        if not args.list_modes:
            cap.diagnostic_dir = output_dir
            cap.temperature_warn = args.sensor_temperature_warn
        try:
            modes = cap.modes
            if args.list_modes:
                for index, mode in enumerate(modes):
                    print(f"{index}: {mode}")
                return 0
            mode = _choose_mode(modes, args.sensor_mode)
            resolution = args.resolution or _config_resolution(config, camera["key"]) or tuple(mode["size"])
            settings = _effective_settings(config, camera["key"])
            resolve_attribution = _load_capture_support().resolve_attribution
            configured = config.get("capture", {})
            attribution = resolve_attribution(
                configured.get("artist") if args.artist is None else args.artist,
                configured.get("copyright") if args.copyright is None else args.copyright,
                legacy_copyright=(configured.get("legacy_copyright", False)
                                  if args.legacy_copyright is None else args.legacy_copyright))
            write_capture = _capture_png_writer(camera, attribution)
            automatic, exposure_ms = cap.configure(mode, resolution, settings,
                                                   exposure_ms=args.exposure, gain=args.gain,
                                                   af_mode=args.af_mode, af_lock=args.af_lock,
                                                   lens_position=args.lens_position, wb_mode=args.wb_mode,
                                                   rgain=args.rgain, bgain=args.bgain,
                                                   focus_distance=args.focus_distance)
            print(f"{TOOL_NAME} {VERSION} | {camera['model']} #{camera['num']} | "
                  f"{resolution[0]}x{resolution[1]}")
            print("Exposure:", "auto" if automatic else f"{exposure_ms:g} ms")
            if args.verbose:
                print(f"Sensor mode: {mode}")
                print("Config sources:", " -> ".join(map(str, sources)) or "defaults/CLI")
                print("Resolved settings:", json.dumps(settings, default=str))
                print(f"Exposure limits (us): {cap.exposure_limits}; gain: {cap.gain_limits}")
            if args.debug:
                print("Camera controls:", json.dumps(cap.controls, default=str))
            # Keep the legacy FOV private until the second-stage selector accepts.
            with tempfile.TemporaryDirectory(prefix=".roi-camera-", dir=output_dir) as temp:
                stage = Path(temp)
                cap.start()
                captured = _preview_and_capture(
                    cap, camera, cap.controls, stage / FOV_FILENAME,
                    initial_auto_exposure=automatic, initial_exposure_ms=exposure_ms,
                    selector_module=selector_module, legacy_file=args.legacy_file, write_capture=write_capture)
                metadata = deepcopy(cap.preview_record)
                cap.release()
                cv2.destroyAllWindows()
                if not captured:
                    return 0
                if args.debug:
                    print(f"Accepted frame metadata: {metadata}")
                if isinstance(captured, tuple):
                    raw_roi, frame = captured
                    _save_live_selection(selector_module, raw_roi, frame, output_dir,
                                         force=overwrite, metadata=metadata, write_capture=write_capture)
                    return 0
                return _finish_legacy(selector, stage, output_dir, force=overwrite, metadata=metadata,
                                      write_capture=write_capture)
        except ROICameraError as exc:
            if cap.started and not args.list_modes:
                _write_failure_report(output_dir, cap, exc)
            raise
        finally:
            try:
                cap.release()
            finally:
                cv2.destroyAllWindows()
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130
    except (ROICameraError, camera_rpi.RPiBackendUnavailable, camera_common.CameraConfigError,
            roi_common.ROIError, OSError, ValueError, TypeError, RuntimeError, EOFError, cv2.error) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        if args.debug:
            traceback.print_exc()
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
