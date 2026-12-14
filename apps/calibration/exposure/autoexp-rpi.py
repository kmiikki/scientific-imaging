#!/usr/bin/env python3
"""EXP Raspberry Pi / Picamera2. USB v0.13 search and statistics port.
Source SHA256 a405214ccaea1894a399bdcdf0fa9b48272e28e52dfb2337043429c763f23f5d.
Camera imports are lazy. See README-rpi.md for timing and platform differences.
"""
from __future__ import annotations
import argparse, csv, hashlib, math, os, re, sys, time, json, struct, signal
from dataclasses import dataclass, asdict
from datetime import datetime
from pathlib import Path
import traceback
_HERE = Path(__file__).resolve().parent
_SHARED_ROOT = (_HERE if (_HERE/'camera_shared'/'__init__.py').is_file()
                else _HERE.parents[1] / 'capture' / 'usb')
if str(_SHARED_ROOT) not in sys.path:
    sys.path.insert(0, str(_SHARED_ROOT))
from camera_shared.camera_session import encode_image
from camera_shared.controls import ExposureReadbackTracker
from camera_shared.dataset_metadata import portable_request_metadata
from camera_shared.image_metadata import capture_metadata, public_camera_identity, resolve_attribution
from capture_common.files import atomic_bytes
from camera_shared.iso import iso_to_analogue_gain
from camera_shared.terminal_output import configure_pi_logging, resolve_output_level
import cv2
import numpy as np
import matplotlib.pyplot as plt
VERSION = "1.1.2"
PROGRAM_NAME = "autoexp-rpi.py"
DEFAULT_PREFIX = "autoexp"
PREVIEW_WINDOW_NAME = "EXP Raspberry Pi - ROI preview"
EXPOSURE_ABSOLUTE_MS = 0.001  # integer microsecond commands, not sensor line resolution
EXPOSURE_READBACK_MIN_US = 50.0
EXPOSURE_READBACK_RELATIVE = 0.01
MAX_REFINEMENT_PROBES = 18
MAX_RECOVERY_PROBES = 8
MAX_CORRECTION_PROBES = 8
ROI_MODES = [(320,240),(640,480),(800,600),(1024,768),(1280,1024),(1920,1080),None]
ROI_MODE_NAMES = ['320x240','640x480','800x600','1024x768','1280x1024','1920x1080 (FHD)','MAX']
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
    readback: dict | None = None

@dataclass(frozen=True)
class SearchResult:
    selected: Measurement
    verification: Measurement
    status: str
    safe_min_control: int | None
    safe_max_control: int | None
    final_safe: bool | None = None
    search_complete: bool | None = None
    goal_reached: bool | None = None
    termination_reason: str | None = None
    quantization_limited: bool = False
    correction_attempts: int = 0
    best_safe_control: int | None = None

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
            "Calibrate exposure using Picamera2; exposure in milliseconds."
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
    gain_input = parser.add_mutually_exclusive_group()
    gain_input.add_argument(
        "-g",
        "--gain",
        type=float,
        help="Fixed analogue gain multiplier",
    )
    gain_input.add_argument('--iso', type=float,
                           help='Gain-based ISO scale: ISO 100 = analogue gain 1x.')
    parser.add_argument('--lens-position', type=float,
                        help='Explicit manual LensPosition in dioptres (requires focus controls)')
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

    parser.add_argument('--camera', type=int, help="Picamera2 CSI index; default first CSI camera")
    parser.add_argument('--sensor-mode', type=int, help='Index in Picamera2 sensor_modes')
    parser.add_argument('--roi-file', type=Path)
    parser.add_argument('--roi-relative', action='store_true')
    parser.add_argument('--colour-gains', type=lambda x: tuple(map(float,x.split(','))))
    parser.add_argument('--startup-s', type=float, default=2.)
    parser.add_argument('--control-timeout', type=float, default=10.)
    parser.add_argument('--exposure-tolerance-us', type=float, default=50.,
                        help='Strict fence allowance (default 50 us); final readback uses max(50 us, 1%% of request)')
    parser.add_argument('--gain-tolerance', type=float, default=.02,
                        help='Relative analogue gain readback tolerance (default 2 percent)')
    parser.add_argument('--artist', help='image author (otherwise read local artist.txt)')
    parser.add_argument('--copyright', help='optional independent copyright notice')
    parser.add_argument('--legacy-copyright', action='store_true',
                        help='use Artist as Copyright when no independent notice is supplied')
    parser.add_argument("--debug", action="store_true", help="include verbose output, camera logs and technical diagnostics")
    return resolve_output_level(parser.parse_args())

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

def preview_size(roi_width: int, roi_height: int) -> tuple[int, int]:
    """Bound the display copy while retaining the native ROI aspect ratio."""
    target_width = min(1200, max(640, roi_width))
    target_height = int(round(target_width * roi_height / roi_width))
    if target_height > 900:
        scale = 900 / target_height
        target_width = int(round(target_width * scale))
        target_height = 900
    return target_width, target_height


def init_preview_window(roi_width: int, roi_height: int) -> None:
    # Match the client area to the display copy. HighGUI/Qt can otherwise
    # center a small native ROI inside a larger, independently sized window.
    cv2.namedWindow(PREVIEW_WINDOW_NAME, cv2.WINDOW_AUTOSIZE | cv2.WINDOW_GUI_NORMAL)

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

def display_phase(phase):
    return {'fence':'Exposure transition', 'measurement':'Measuring'}.get(phase.lower(),phase)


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
    display = cv2.resize(
        roi, preview_size(roi.shape[1], roi.shape[0]), interpolation=cv2.INTER_NEAREST
    )

    target_text = "max" if target == "max" else f"{float(target):.1f}"
    lines = [
        f"Exposure {exposure_ms:.1f} ms | target {target_text} | {display_phase(status)}",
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
        f"{display_phase(measurement.phase):<12s} "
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

@dataclass(frozen=True)
class Roi:
    """Normalized x, y, width, height, all relative to image dimensions."""
    x: float
    y: float
    w: float
    h: float

    def rect(self, width: int, height: int) -> tuple[int, int, int, int]:
        x0 = max(0, min(width - 1, round(self.x * width)))
        y0 = max(0, min(height - 1, round(self.y * height)))
        x1 = max(x0 + 1, min(width, round((self.x + self.w) * width)))
        y1 = max(y0 + 1, min(height, round((self.y + self.h) * height)))
        return x0, y0, x1, y1

    @staticmethod
    def from_pixels(x0: int, y0: int, x1: int, y1: int,
                    width: int, height: int) -> "Roi":
        x0, x1 = sorted((max(0, min(width, x0)), max(0, min(width, x1))))
        y0, y1 = sorted((max(0, min(height, y0)), max(0, min(height, y1))))
        if x1 - x0 < 16 or y1 - y0 < 16:
            raise ValueError("ROI must be at least 16 x 16 pixels")
        return Roi(x0 / width, y0 / height, (x1 - x0) / width,
                   (y1 - y0) / height)

def parse_roi(text: str) -> Roi:
    values = [float(x) for x in text.split(",")]
    if len(values) != 4:
        raise ValueError("ROI expects x,y,width,height normalized to [0,1]")
    x, y, w, h = values
    if not all(math.isfinite(v) for v in values) or min(x, y) < 0 or min(w, h) <= 0 or x + w > 1 or y + h > 1:
        raise ValueError("ROI must lie inside the image and have non-zero area")
    return Roi(x, y, w, h)

def find_roi_json(explicit: Path | None = None, start: Path | None = None) -> Path | None:
    """C-P-GP: current working directory, parent, grandparent (first file wins)."""
    if explicit is not None:
        path = explicit.expanduser()
        if not path.is_file():
            raise ValueError(f"Explicit ROI file does not exist or is not a file: {path}")
        return path
    current = (start if start is not None else Path.cwd()).expanduser()
    if not current.is_dir():
        raise ValueError(f"ROI search start is not a directory: {current}")
    for _ in range(3):
        candidate = current / "roi.json"
        if candidate.is_file():
            return candidate
        if current.parent == current:
            break
        current = current.parent
    return None

def roi_from_json(path: Path, width: int, height: int, allow_relative: bool = False) -> tuple[Roi, str]:
    """Read shared roi.json, strictly validate source geometry, then map ROI.

    Default is exact source/capture resolution match. A different resolution
    requires explicit --roi-relative AND identical image aspect ratios.
    There is no crop clamping, implicit scaling or search-path fallback.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"Cannot read ROI JSON {path}: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema_version") != "1.0":
        raise ValueError("roi.json must use the shared schema_version '1.0'")
    try:
        image = data["image"]
        src_w, src_h = image["width"], image["height"]
        a, r = data["roi"]["absolute"], data["roi"]["relative"]
        ax, ay, aw, ah = (a[key] for key in ("x0", "y0", "width", "height"))
        end_x, end_y = a["x1"], a["y1"]
    except (KeyError, TypeError) as exc:
        raise ValueError(f"roi.json missing shared ROI geometry: {exc}") from exc
    values = (src_w, src_h, ax, ay, aw, ah, end_x, end_y)
    if any(type(x) is not int for x in values) or src_w <= 0 or src_h <= 0 or aw <= 0 or ah <= 0:
        raise ValueError("roi.json absolute coordinates and source dimensions must be positive integers")
    if ax < 0 or ay < 0 or end_x != ax + aw - 1 or end_y != ay + ah - 1 or end_x >= src_w or end_y >= src_h:
        raise ValueError("roi.json contains out-of-bounds or inconsistent inclusive coordinates")
    # Validate the remaining standardized fields instead of silently accepting
    # a non-conforming file. Keep the JSON read-only; never rewrite geometry.
    geo, selection = data.get("geometry"), data.get("selection")
    if not isinstance(geo, dict) or not isinstance(selection, dict):
        raise ValueError("roi.json needs the shared geometry and selection records")
    aspect = geo.get("aspect_ratio")
    even = (aw % 2 == 0 and ah % 2 == 0)
    if isinstance(aspect, bool) or not isinstance(aspect, (int, float)) or not math.isfinite(aspect) or not math.isclose(aspect, aw / ah, rel_tol=0, abs_tol=1e-12):
        raise ValueError("roi.json geometry.aspect_ratio is inconsistent")
    if type(geo.get("even_dimensions")) is not bool or geo["even_dimensions"] != even:
        raise ValueError("roi.json geometry.even_dimensions is inconsistent")
    if type(geo.get("arbitrary_dimensions")) is not bool or (not even and not geo["arbitrary_dimensions"]):
        raise ValueError("roi.json odd dimensions require arbitrary_dimensions=true")
    if selection.get("adjustment") not in ("grow", "shrink", "none") or type(selection.get("adjusted")) is not bool:
        raise ValueError("roi.json selection.adjustment / adjusted is invalid")
    expected = {"x0": ax / src_w, "y0": ay / src_h, "width": aw / src_w, "height": ah / src_h}
    if not isinstance(r, dict):
        raise ValueError("roi.relative is missing")
    for key, value in expected.items():
        rv = r.get(key)
        if isinstance(rv, bool) or not isinstance(rv, (int, float)) or not math.isfinite(rv) or not math.isclose(rv, value, rel_tol=0, abs_tol=1e-12):
            raise ValueError(f"roi.relative.{key} does not match the shared absolute ROI")
    if (width, height) == (src_w, src_h):
        x, y, w, h = ax, ay, aw, ah
        mapping = "absolute"
    elif not allow_relative:
        raise ValueError(f"ROI source is {src_w}x{src_h}; camera stream is {width}x{height}. "
                         "Exact resolution required (or explicitly use --roi-relative for same-aspect images)")
    else:
        if width * src_h != height * src_w:
            raise ValueError(f"ROI aspect ratio mismatch: source {src_w}x{src_h}, stream {width}x{height}")
        # Same nearest-integer convention as roi_common.resolve_roi(), no
        # quiet grow/shrink or edge clipping in this read-only analysis tool.
        x = math.floor(expected["x0"] * width + .5)
        y = math.floor(expected["y0"] * height + .5)
        w = max(1, math.floor(expected["width"] * width + .5))
        h = max(1, math.floor(expected["height"] * height + .5))
        mapping = "relative (opt-in)"
    if x < 0 or y < 0 or x + w > width or y + h > height or min(w, h) < 16:
        raise ValueError("ROI is outside stream bounds or smaller than 16x16 pixels")
    return Roi(x / width, y / height, w / width, h / height), mapping

def bounded_verification(args, info, selected, search_status, evaluate, cache,
                         *, search_reason=None, quantization_limited=False):
    """Fresh verification with a finite, direction-preserving correction budget.

    Duplicate readbacks increase the next request probe geometrically, without
    reusing pixels or assuming the remainder of the range is a plateau.
    """
    had_safe = any(m.accepted for m in cache.values())
    initial_control = selected.control_value
    verification = evaluate(initial_control, 'verify', reuse=False)
    cache[initial_control] = verification
    attempts = 0
    step = 1
    direction = None
    reason = search_reason
    while not verification.accepted and attempts < MAX_CORRECTION_PROBES:
        next_direction = (-1 if verification.high_blocking and not verification.low_blocking
                          else 1 if verification.low_blocking and not verification.high_blocking else 0)
        if not next_direction:
            reason = 'simultaneous_low_and_high_rejection'
            break
        if direction is not None and direction != next_direction:
            reason = 'correction_direction_changed'
            break
        direction = next_direction
        idx = control_index(info, verification.control_value)
        next_idx = max(0, min(max_control_index(info), idx + direction * step))
        if next_idx == idx:
            reason = 'camera_limit_reached'
            break
        previous = verification
        verification = evaluate(control_value(info,next_idx),
                                'verify-high' if direction < 0 else 'verify-low', reuse=False)
        cache[verification.control_value] = verification
        attempts += 1
        duplicate = bool(verification.readback and previous.readback
                         and verification.readback['configuration_id'] == previous.readback['configuration_id']
                         and verification.readback['different_request_same_setting']
                         and verification.readback['reported_exposure_us'] == previous.readback['reported_exposure_us'])
        if duplicate:
            quantization_limited = True
        step = step * 2 if duplicate else 1
    if not verification.accepted and attempts == MAX_CORRECTION_PROBES:
        reason = 'correction_budget_exhausted'

    # Keep a genuinely measured safe candidate, but never restore it from a
    # cached image. Reserve at most one extra fresh fenced fallback attempt.
    safe = [m for m in cache.values() if m.accepted]
    fallback_candidates = [m for m in safe if direction is None or (
        direction*(m.control_value-verification.control_value) >= 0 and
        (m.readback is not None and verification.readback is not None and
         m.readback['configuration_id'] == verification.readback['configuration_id'] and
         direction*(m.readback['reported_exposure_us']-
                    verification.readback['reported_exposure_us']) >= 0))]
    if not verification.accepted and fallback_candidates:
        fallback = (max(fallback_candidates,key=lambda m:m.control_value) if args.target == 'max'
                    else min(fallback_candidates,key=lambda m:(abs(m.rgb_mean-float(args.target)),m.control_value)))
        verification = evaluate(fallback.control_value,'verify-fallback',reuse=False)
        cache[verification.control_value] = verification
        reason = reason or 'fresh_fallback_after_rejection'

    final_safe = verification.accepted
    # A later safe image does not retroactively establish an absent bracket or
    # a maximum. Corrections and exhausted/quantized refinement remain explicit.
    complete = final_safe and search_status != 'NO SAFE EXPOSURE' and reason is None and attempts == 0
    goal = complete and search_status == 'OK'
    if final_safe:
        if complete:
            status = search_status
            reason = 'search_goal_verified' if goal else 'target_outside_verified_range'
        else:
            status = 'SAFE - SEARCH INCOMPLETE'
            reason = reason or ('safe_only_after_verification' if search_status == 'NO SAFE EXPOSURE'
                                else 'safe_after_bounded_correction')
    else:
        status = 'FINAL VERIFICATION FAILED' if had_safe else 'NO SAFE EXPOSURE'
        reason = reason or 'final_image_rejected'
    safe = [m for m in cache.values() if m.accepted]
    controls = [m.control_value for m in safe]
    best = (max(controls) if args.target == 'max' else
            min(safe,key=lambda m:(abs(m.rgb_mean-float(args.target)),m.control_value)).control_value) if safe else None
    return SearchResult(verification,verification,status,min(controls) if controls else None,
                        max(controls) if controls else None,final_safe,complete,goal,reason,
                        quantization_limited,attempts,best)


def optimize(args, rules, exposure_info, exposure_seed_control, exposure_seed_requested_ms, evaluate, cache,
             *, readback_tracker=None):
    refinement = dict(probes=0, reason=None, quantized=False)

    def refine_budget():
        if readback_tracker is None or args.target != 'max':
            return True
        if refinement['probes'] >= MAX_REFINEMENT_PROBES:
            refinement['reason'] = 'refinement_budget_exhausted'
            return False
        refinement['probes'] += 1
        return True

    def same_boundary(a_idx, b_idx):
        if readback_tracker is None or args.target != 'max':
            return False
        a = cache.get(control_value(exposure_info,a_idx))
        b = cache.get(control_value(exposure_info,b_idx))
        if (a is not None and b is not None and a.readback and b.readback
                and a.readback['configuration_id'] == b.readback['configuration_id']
                and a.readback['reported_exposure_us'] == b.readback['reported_exposure_us']):
            refinement.update(reason='quantized_boundary_unresolved',quantized=True)
            return True
        return False

    def recover_safe_interval(a_idx, b_idx, phase):
        """Two opposite rejections do not establish an empty safe interval.

        Used only by the readback-aware path when no safe anchor exists,
        including heavily overexposed long seeds. Normal target search stays
        unchanged once an accepted anchor is available.
        """
        lo,hi = sorted((a_idx,b_idx))
        low = cache[control_value(exposure_info,lo)]
        high = cache[control_value(exposure_info,hi)]
        if not (low.low_blocking and not low.high_blocking
                and high.high_blocking and not high.low_blocking):
            return None
        for _ in range(MAX_RECOVERY_PROBES):
            if hi-lo <= 1:
                return None
            mid = (lo+hi)//2
            measured = evaluate(control_value(exposure_info,mid),phase)
            if measured.accepted:
                return mid
            if measured.high_blocking and not measured.low_blocking:
                hi = mid
            elif measured.low_blocking and not measured.high_blocking:
                lo = mid
            else:
                return None
        refinement['reason'] = 'safe_recovery_budget_exhausted'
        return None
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
                if same_boundary(lo,hi) or not refine_budget():
                    break
                mid = (lo + hi) // 2
                m_mid = evaluate(control_value(exposure_info, mid), "safety")
                if m_mid.accepted:
                    lo = mid
                else:
                    hi = mid
            same_boundary(lo,hi)
            return lo

        # Downward search: smallest accepted exposure.
        lo = rejected_idx
        hi = accepted_idx
        while hi - lo > 1:
            if same_boundary(lo,hi) or not refine_budget():
                break
            mid = (lo + hi) // 2
            m_mid = evaluate(control_value(exposure_info, mid), "safety")
            if m_mid.accepted:
                hi = mid
            else:
                lo = mid
        same_boundary(lo,hi)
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
            if readback_tracker is not None and not m_lo.accepted and m_lo.low_blocking and not m_lo.high_blocking:
                # A dark minimum and bright seed do not prove absence of a
                # safe interval. Probe that bounded bracket before giving up.
                recovered = recover_safe_interval(lo,hi,'max-recover')
                if recovered is not None:
                    lo = recovered
                    m_lo = cache[control_value(exposure_info,lo)]
            if m_lo.accepted:
                # Find the largest accepted point below the rejected seed.
                # The RPi path refines this bracket once below, using the
                # actual rejected endpoint found during bounded recovery.
                last_safe_idx = lo if readback_tracker is not None else refine_safety_boundary(lo, hi)
                current_idx = last_safe_idx
                current = evaluate(
                    control_value(exposure_info, current_idx), "max-start"
                )
                rejected_above_idx = hi if readback_tracker is not None else start_idx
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
                        if readback_tracker is not None:
                            recovered = recover_safe_interval(prev_idx,next_idx,'target-recover')
                            if recovered is not None:
                                prev_idx = recovered
                                prev = cache[control_value(exposure_info,recovered)]
                                if prev.rgb_mean == target:
                                    bracket = (recovered,recovered)
                                    break
                                direction = 1 if prev.rgb_mean < target else -1
                                estimate = round_to_control(exposure_info,prev.control_value*target/prev.rgb_mean)
                                est_idx = control_index(exposure_info,estimate)
                                est_idx = (min(max_idx,max(prev_idx+1,est_idx)) if direction > 0
                                           else max(min_idx,min(prev_idx-1,est_idx)))
                                step = max(1,abs(est_idx-prev_idx))
                                continue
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

    if readback_tracker is not None:
        return bounded_verification(args,exposure_info,selected,status,evaluate,cache,
                                    search_reason=refinement['reason'],
                                    quantization_limited=refinement['quantized'])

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

    return result



def float_gains(values):
    if len(values) != 2 or not all(math.isfinite(v) and v > 0 for v in values):
        raise ValueError('Colour gains require two finite positive multipliers')
    return struct.unpack('=2f', struct.pack('=2f', *values))


def exposure_readback(requested_us, reported_us, *, strict_fence_us=None):
    """Compare reported metadata, not measured physical integration time.

    Measurement acceptance and the existing strict fence proof are separate.
    Keep this policy calculation shared by checks, audit records and output.
    """
    try:
        requested = float(requested_us)
    except (TypeError, ValueError, OverflowError):
        requested = math.nan
    try:
        reported = float(reported_us)
    except (TypeError, ValueError, OverflowError):
        reported = math.nan
    finite = math.isfinite(requested) and math.isfinite(reported)
    relative = EXPOSURE_READBACK_RELATIVE * requested if math.isfinite(requested) else 0.
    tolerance = (max(EXPOSURE_READBACK_MIN_US, relative)
                 if strict_fence_us is None else strict_fence_us)
    difference = reported - requested if finite else None
    return dict(requested_exposure_us=requested_us, reported_exposure_us=reported_us,
                exposure_difference_us=difference, exposure_tolerance_us=tolerance,
                exposure_readback_passed=finite and abs(difference) <= tolerance,
                exposure_readback_policy='absolute-relative' if strict_fence_us is None else 'strict-fence')


def exposure_limits(controls, fps=None):
    lo, hi, default = controls['ExposureTime']
    flo, fhi, _ = controls['FrameDurationLimits']
    hi = min(int(hi), int(fhi))
    if fps is not None:
        hi = min(hi, int(1e6 / fps))
    if int(lo) > hi:
        raise ValueError('No ExposureTime range within frame-duration limits')
    return ControlInfo('ExposureTime', 'integer', int(lo), hi, 1, int(default or lo))


def validate_args(args):
    if args.iso is not None:
        args.gain = iso_to_analogue_gain(args.iso)
    if args.lens_position is not None and (not math.isfinite(args.lens_position) or args.lens_position < 0):
        raise ValueError('--lens-position must be finite and nonnegative (dioptres)')
    for name in ('settle','startup_s','exposure_tolerance_us','gain_tolerance'):
        v = getattr(args, name)
        if not math.isfinite(v) or v < 0:
            raise ValueError(f'{name} must be finite and nonnegative')
    if not math.isfinite(args.control_timeout) or args.control_timeout <= args.settle:
        raise ValueError('--control-timeout must exceed --settle')
    if args.settle_min_frames < 1 or (args.camera is not None and args.camera < 0):
        raise ValueError('Invalid frame count or camera index')
    if args.exposure is not None and (not math.isfinite(args.exposure) or args.exposure <= 0):
        raise ValueError('Exposure seed must be finite and positive')
    if args.gain is not None and (not math.isfinite(args.gain) or args.gain <= 0):
        raise ValueError('Analogue gain must be a positive multiplier')
    if args.fps is not None and (not math.isfinite(args.fps) or args.fps <= 0):
        raise ValueError('FPS must be finite and positive')
    if args.ct is not None:
        raise ValueError('-c/--ct has no portable writable libcamera equivalent; use --colour-gains R,B')
    if args.device != '/dev/video0' or args.fourcc or args.strict_min_fps or args.min_fps != 30.:
        raise ValueError('USB device/FOURCC/min-FPS selection is unsupported; use --camera/--sensor-mode/--fps')
    if (args.width is None) != (args.height is None):
        raise ValueError('--width and --height must be paired')
    if args.width is not None and min(args.width,args.height) < 16:
        raise ValueError('Output dimensions must be at least 16')
    if args.colour_gains is not None:
        float_gains(args.colour_gains)
    validate_run_name(args.name)
    validate_run_name(args.prefix)
    if args.prefix in ('', '.', '..'):
        raise ValueError('Invalid prefix')
    resolve_requested_roi(args)
    return build_rules(args)


class PiExposure:
    """Owns one camera; all accepted pixels and metadata share one request.

    A deliberately distant exposure fence precedes each observation so nearby
    quantized controls cannot silently admit frames from the preceding candidate.
    Integer-us search coordinates are not a promise of physical sensor resolution.
    """
    def __init__(self, camera, args):
        self.camera, self.args = camera, args
        self.last_stamp = None
        self.last_frame_received_at = None
        self.audit = []
        self.on_frame = None
        self.expected_size = None
        self.info = None
        self.readbacks = ExposureReadbackTracker()
        self.last_readback = None
        self.focus_controls = {}

    def capture(self, timeout):
        job = self.camera.capture_request(wait=False)
        try:
            req = self.camera.wait(job, timeout=max(.001, timeout))
        except BaseException:
            self.camera.cancel_all_and_flush()
            raise
        try:
            frame = np.array(req.make_array('main'), copy=True)
            md = dict(req.get_metadata())
            received_at = datetime.now().astimezone().isoformat(timespec='microseconds')
        finally:
            req.release()
        if self.expected_size and frame.shape != (self.expected_size[1], self.expected_size[0], 3):
            raise RuntimeError('Unexpected captured frame geometry')
        stamp = md.get('SensorTimestamp')
        if stamp is None or (self.last_stamp is not None and stamp <= self.last_stamp):
            raise RuntimeError('Missing/non-increasing SensorTimestamp')
        self.last_stamp = stamp
        self.last_frame_received_at = received_at
        return frame, md

    def prepare(self):
        a, cam = self.args, self.camera
        modes = cam.sensor_modes
        if a.list_capture_modes:
            print(json.dumps(modes, default=str, indent=2))
            return None
        rw, rh, _, maximum = resolve_requested_roi(a)
        size = (a.width, a.height) if a.width else (tuple(cam.camera_properties['PixelArraySize']) if maximum else (max(1280,rw),max(720,rh)))
        kw = dict(main={'size':size,'format':'RGB888'}, raw=None, buffer_count=4, queue=False)
        import libcamera
        kw['colour_space'] = libcamera.ColorSpace.Sycc()
        if a.sensor_mode is not None:
            if not 0 <= a.sensor_mode < len(modes):
                raise ValueError('Invalid --sensor-mode index')
            mode = modes[a.sensor_mode]
            kw['sensor'] = {'output_size':mode['size'],'bit_depth':mode['bit_depth']}
        cam.configure(cam.create_preview_configuration(**kw))
        actual = cam.camera_configuration()
        if tuple(actual['main']['size']) != size or actual['main']['format'] != 'RGB888':
            raise RuntimeError('Camera did not accept RGB888 output dimensions')
        controls = cam.camera_controls
        for key in ('ExposureTime','FrameDurationLimits','AnalogueGain','ColourGains','AeEnable','AwbEnable'):
            if key not in controls:
                raise RuntimeError(f'Missing required control: {key}')
        if a.lens_position is not None:
            if 'LensPosition' not in controls or 'AfMode' not in controls:
                raise ValueError('--lens-position is unsupported by this camera (LensPosition/AfMode required)')
            if not controls['LensPosition'][0] <= a.lens_position <= controls['LensPosition'][1]:
                raise ValueError('LensPosition outside advertised camera bounds')
            self.focus_controls = dict(AfMode=libcamera.controls.AfModeEnum.Manual,
                                       LensPosition=a.lens_position)
        self.expected_size = size
        self.info = exposure_limits(controls,a.fps)
        self.frame_min, self.frame_max = map(int,controls['FrameDurationLimits'][:2])
        if a.fps and not self.frame_min <= round(1e6/a.fps) <= self.frame_max:
            raise ValueError('--fps outside selected sensor frame-duration range')
        seed = exposure_ms_to_control(self.info,a.exposure) if a.exposure is not None else None
        if a.gain is not None and not controls['AnalogueGain'][0] <= a.gain <= controls['AnalogueGain'][1]:
            raise ValueError('Analogue gain outside advertised bounds')
        initial = {'AeEnable':seed is None, 'AwbEnable':a.colour_gains is None}
        initial.update(self.focus_controls)
        if seed is not None:
            initial.update(ExposureTime=seed,AnalogueGain=a.gain or controls['AnalogueGain'][2] or 1.)
        if a.colour_gains:
            initial['ColourGains'] = float_gains(a.colour_gains)
        self.set_frame_limits(initial, seed or self.info.default)
        cam.set_controls(initial)
        cam.start()
        began = time.monotonic(); n = 0
        while n < max(3,a.settle_min_frames) or time.monotonic()-began < a.startup_s:
            _, md = self.capture(a.control_timeout + self.info.maximum/1e6*2)
            n += 1
        if seed is None:
            seed = round_to_control(self.info,float(md['ExposureTime']))
        self.gain = float(a.gain if a.gain is not None else md['AnalogueGain'])
        if a.gain is not None and abs(float(md['AnalogueGain'])-a.gain) > a.gain*a.gain_tolerance:
            print('WARNING: AE seed used a different gain; restoring requested gain before search')
        self.colour = float_gains(a.colour_gains or md['ColourGains'])
        if not controls['AnalogueGain'][0] <= self.gain <= controls['AnalogueGain'][1]:
            raise ValueError('Seed analogue gain outside camera bounds')
        if any(not controls['ColourGains'][0] <= v <= controls['ColourGains'][1] for v in self.colour):
            raise ValueError('Colour gains outside camera bounds')
        self.config = actual
        self.properties = dict(cam.camera_properties)
        self.camera_id = getattr(getattr(cam, 'camera', None), 'id', None)
        self.seed_metadata = md
        return seed, size

    def set_frame_limits(self, command, exposure):
        if self.args.fps:
            duration = round(1e6/self.args.fps)
            command['FrameDurationLimits'] = (duration,duration)
        else:
            command['FrameDurationLimits'] = (self.frame_min,self.frame_max)

    def matches(self, md, exposure, *, strict_fence=False):
        try:
            values = [float(md[k]) for k in ('ExposureTime','AnalogueGain','FrameDuration')]
            return (all(math.isfinite(x) for x in values)
                    and exposure_readback(exposure, md['ExposureTime'],
                        strict_fence_us=self.args.exposure_tolerance_us if strict_fence else None)['exposure_readback_passed']
                    and abs(values[1]-self.gain) <= self.gain*self.args.gain_tolerance
                    and float_gains(md['ColourGains']) == self.colour
                    and values[2] >= values[0] and self.focus_matches(md))
        except (KeyError,ValueError,TypeError,OverflowError):
            return False

    def focus_matches(self, md):
        if self.args.lens_position is None:
            return True
        try:
            actual = float(md['LensPosition'])
            return (math.isfinite(actual)
                    and abs(actual-self.args.lens_position) <= max(.01, abs(self.args.lens_position)*.01)
                    and md.get('AfState', 0) == 0)
        except (KeyError, TypeError, ValueError, OverflowError):
            return False

    def readback_configuration(self):
        timing = {}
        self.set_frame_limits(timing, self.info.default)
        return json.loads(json.dumps(dict(camera=self.args.camera,
                         camera_id=getattr(self,'camera_id',None),
                         properties=getattr(self,'properties',{}),
                         capture=getattr(self,'config',{}),sensor_mode=self.args.sensor_mode,
                         timing=timing,analogue_gain=self.gain,colour_gains=self.colour,
                         lens_position=self.args.lens_position),default=str))

    def confirm(self, exposure, phase, *, fence=None):
        command = dict(AeEnable=False,AwbEnable=False,ExposureTime=int(exposure),
                       AnalogueGain=self.gain,ColourGains=self.colour)
        command.update(self.focus_controls)
        self.set_frame_limits(command,exposure)
        command_ns = time.monotonic_ns()
        self.camera.set_controls(command)
        self.last_control_s = (time.monotonic_ns()-command_ns)/1e9
        began = time.monotonic()
        deadline = began + self.args.control_timeout + 4*self.info.maximum/1e6
        count = seen = 0; first = None
        while time.monotonic() < deadline:
            try:
                frame, md = self.capture(deadline-time.monotonic())
            except TimeoutError as exc:
                last = self.audit[-1] if self.audit and self.audit[-1]['command_monotonic_ns'] == command_ns else None
                detail = (f'; last reported {last["reported_exposure_us"]} us, '
                          f'tolerance {last["exposure_tolerance_us"]:g} us, '
                          f'accepted={last["accepted_readback"]}' if last else '; no completed readback')
                raise RuntimeError(f'{display_phase(phase)} readback timeout: requested {exposure} us{detail}') from exc
            seen += 1
            now = time.monotonic()
            if self.on_frame is not None:
                self.on_frame(frame, exposure, phase)
            check = exposure_readback(exposure, md.get('ExposureTime'),
                strict_fence_us=self.args.exposure_tolerance_us if phase == 'fence' else None)
            provenance_ok = fence is None or (
                md['SensorTimestamp'] > fence['sensor_timestamp']
                and check['exposure_difference_us'] is not None
                and abs(float(md['ExposureTime'])-fence['requested_exposure_us']) > fence['strict_tolerance_us'])
            ok = self.matches(md,exposure,strict_fence=phase == 'fence') and provenance_ok
            self.audit.append({'phase':phase,
                               'command_monotonic_ns':command_ns,'receive_monotonic_ns':time.monotonic_ns(),
                               'accepted_readback':ok,'metadata':md,**check,
                               'confirmed_fence':fence,
                               'fence_provenance_passed':provenance_ok if fence is not None else None})
            if self.args.lens_position is not None:
                self.audit[-1].update(requested_lens_position=self.args.lens_position,
                                      reported_lens_position=md.get('LensPosition'),
                                      lens_readback_passed=self.focus_matches(md))
            if ok:
                count += 1
                if first is None: first = now
            else:
                count = 0; first = None
            if count >= max(2,self.args.settle_min_frames) and now-first >= self.args.settle:
                return frame,md,now-began,seen
        raise RuntimeError(f'Exposure/gain readback timeout at {exposure} us')

    def measure(self, exposure):
        # Confirm a disjoint readback interval first. This also fences repeated
        # final verification of the same control against search frames.
        delta = max(1000, math.ceil(4*self.args.exposure_tolerance_us+1))
        anchor = max(self.info.minimum, exposure // 2)
        if abs(anchor-exposure) <= 2*self.args.exposure_tolerance_us:
            anchor = min(self.info.maximum, exposure+delta)
        if abs(anchor-exposure) <= 2*self.args.exposure_tolerance_us:
            raise RuntimeError('Exposure range too narrow for an unambiguous readback fence; reduce tolerance')
        # Keep fence selection and its strict confirmation unchanged. A wider
        # measurement allowance must never admit a confirmed fence readback.
        tolerance = exposure_readback(exposure,exposure)['exposure_tolerance_us']
        if abs(anchor-exposure) <= self.args.exposure_tolerance_us + tolerance:
            raise RuntimeError('Fence and candidate readback intervals overlap; exposure transition is ambiguous')
        _, fence_md, _, _ = self.confirm(anchor,'fence')
        proof = dict(requested_exposure_us=anchor,reported_exposure_us=fence_md['ExposureTime'],
                     sensor_timestamp=fence_md['SensorTimestamp'],
                     strict_tolerance_us=self.args.exposure_tolerance_us)
        result = self.confirm(exposure,'measurement',fence=proof)
        self.last_readback = self.readbacks.observe(self.readback_configuration(),
                            int(exposure), int(result[1]['ExposureTime']),
                            phase='measurement', verified=True)
        self.audit[-1]['readback_progress'] = self.last_readback
        return result


def make_measurement(number, phase, control, frame, bounds, rules, **timing):
    started = time.perf_counter()
    values = analyze_roi(extract_roi(frame,bounds),rules)
    elapsed = time.perf_counter()-started
    names = list(Measurement.__dataclass_fields__)[4:23]
    return Measurement(evaluation=number,phase=phase,control_value=control,
                       exposure_ms=control*.001,**dict(zip(names,values)),
                       settle_time_s=timing.get('settle_time',0.),settle_frames=timing.get('frames',0),
                       measure_time_s=elapsed,control_time_s=timing.get('control_time',0.),frame=frame)


def measurement_record(m):
    return {k:(asdict(v) if isinstance(v,ChannelStats) else v)
            for k,v in vars(m).items() if k != 'frame'}


def result_outcome(result):
    """One final outcome for console, JSON, log and saved-image semantics.

    Preserve the CLI contract: completed runs return 0 (including warnings),
    execution failures 1, and interruption 130. Status is not the exit code.
    """
    safe = result.verification.accepted
    return dict(status=result.status,final_safe=safe,
                search_complete=result.search_complete,
                goal_reached=result.goal_reached,
                termination_reason=result.termination_reason,
                quantization_limited=result.quantization_limited,
                correction_attempts=result.correction_attempts,
                best_safe_control=result.best_safe_control,
                final_image_role='verified-safe' if safe else 'rejected-diagnostic',exit_code=0)


def outcome_text(result):
    outcome = result_outcome(result)
    return (f'Status: {outcome["status"]}\nFinal image safe: {outcome["final_safe"]}\n'
            f'Search complete: {outcome["search_complete"]}\nGoal reached: {outcome["goal_reached"]}\n'
            f'Termination reason: {outcome["termination_reason"]}\n'
            f'Decision eval: {format_decision_eval(result.verification)}')


def save_results(run_dir, args, result, measurements, metadata, bounds, rules, context):
    prefix = run_dir/args.prefix
    save_measurements_csv(Path(str(prefix)+'-data.csv'),measurements)
    summary = dict(program_version=VERSION,source_usb_version='0.13',
                   status=result.status,decision_eval=format_decision_eval(result.verification),
                   requested_exposure_us=result.selected.control_value,
                   reported_exposure_us=metadata[-1]['metadata']['ExposureTime'],
                   roi_bounds=list(bounds),rules={k:asdict(v) for k,v in rules.items()},
                   settings=vars(args),context=context,
                   measurements=[measurement_record(m) for m in measurements],readbacks=metadata)
    summary.update(exposure_readback(result.selected.control_value,metadata[-1]['metadata']['ExposureTime']))
    summary.update(result_outcome(result))
    final_record = metadata[-1]
    if final_record.get('evaluation', result.verification.evaluation) != result.verification.evaluation:
        raise ValueError('final pixels and exposure readback refer to different evaluations')
    final_metadata = final_record['metadata']
    summary.update(requested_iso=args.iso,requested_analogue_gain=args.gain,
                   reported_analogue_gain=final_metadata.get('AnalogueGain'),
                   reported_digital_gain=final_metadata.get('DigitalGain'),
                   requested_lens_position=args.lens_position,
                   reported_lens_position=final_metadata.get('LensPosition'))
    frame = result.verification.frame
    roi = extract_roi(frame,bounds)
    properties = context.get('camera_properties', {})
    identity = {'model': properties.get('Model'), 'manufacturer': properties.get('Manufacturer')}
    photo = capture_metadata(software=f'{PROGRAM_NAME} {VERSION}', camera=identity,
                             acquired_at=final_record.get('frame_received_at'), actual=final_metadata,
                             session_id=run_dir.name, number=result.verification.evaluation,
                             white_balance_mode='manual')
    artist, copyright = resolve_attribution(args.artist, args.copyright,
                                            legacy_copyright=args.legacy_copyright)
    images = {}
    for suffix,image in (('-img.png',frame),('-roi.png',roi)):
        path = Path(str(prefix)+suffix)
        payload = encode_image(image, 'png', 90, artist, metadata=photo, copyright=copyright)
        atomic_bytes(path, payload)
        images[path.name] = hashlib.sha256(payload).hexdigest()
    summary['image_sha256'] = images

    local_log = json.dumps(summary,indent=2,default=str,allow_nan=False)
    Path(str(prefix)+'.log').write_text(f'EXP {VERSION}\n'+outcome_text(result)+'\n'+local_log+'\n')
    portable_settings = {key: value for key, value in vars(args).items()
                         if key not in ('device', 'roi_file')}
    portable_settings['output_dir'] = '.'
    portable_context = dict(context, camera_properties=public_camera_identity(identity),
                            seed_metadata=portable_request_metadata(context.get('seed_metadata')))
    summary.update(settings=portable_settings, context=portable_context,
                   readbacks=[dict(row, metadata=portable_request_metadata(row['metadata'])) for row in metadata])
    text = json.dumps(summary,indent=2,default=str,allow_nan=False)
    Path(str(prefix)+'-summary.json').write_text(text+'\n')
    if not args.no_figures:
        save_iteration_figure(Path(str(prefix)+'-iter.png'),measurements,result.selected,args.show)
        save_rgb_figure(Path(str(prefix)+'-rgb.png'),measurements,args.target,args.show)
        save_histogram_figure(Path(str(prefix)+'-hist.png'),roi,rules,args.show)


def main():
    args = parse_args(); camera = None; run_dir = None; measurements = []
    exit_code = 0
    cleanup_interrupted = [False]
    configure_pi_logging(args.debug)
    try:
        rules = validate_args(args)
        roi_file = find_roi_json(args.roi_file)
        from picamera2 import Picamera2
        directory = Path(__file__).resolve().parent
        helpers = directory / "rpi_preview"
        if not (helpers / "camera_rpi.py").is_file():
            helpers = directory.parent.parent.parent / "shared/usb-tools/camera_tests_10"
        sys.path.insert(0, str(helpers))
        from camera_rpi import select_camera_index
        args.camera = select_camera_index(args.camera)
        camera = Picamera2(args.camera)
        backend = PiExposure(camera,args)
        prepared = backend.prepare()
        if prepared is None: return 0
        seed,size = prepared
        print(f'EXP Raspberry Pi {VERSION} | CSI #{args.camera}, {size[0]}x{size[1]} | '
              f'seed {seed/1000:g} ms, analog gain {backend.gain:g}')
        if args.verbose:
            print('Stream configuration:', json.dumps(backend.config, default=str))
            print('Exposure limits:', json.dumps(asdict(backend.info), default=str))
        if args.debug:
            print('Seed request metadata:', json.dumps(backend.seed_metadata, default=str))
        rw,rh,description,maximum = resolve_requested_roi(args)
        if roi_file:
            roi,mapping = roi_from_json(roi_file,*size,args.roi_relative)
            x0,y0,x1,y1 = roi.rect(*size); bounds=(x0,y0,x1-x0,y1-y0)
            description = f'ROI file, {mapping}'
        else:
            bounds = centered_roi_bounds(*size,*(size if maximum else (rw,rh)))
        if args.preview:
            init_preview_window(bounds[2],bounds[3])
            backend.on_frame = lambda frame,exposure,phase: show_preview(frame,bounds,exposure_ms=exposure/1000,status=phase,target=args.target)
        stamp = datetime.now().strftime('%Y%m%d-%H%M%S-%f')
        run_dir = create_run_directory(args.output_dir.expanduser(),stamp+('-'+args.name if args.name else ''))
        cache = {}; metadata = []
        def evaluate(control,phase,*,reuse=True,set_control_first=True):
            if reuse and control in cache: return cache[control]
            validate_control_value(backend.info,control,'ExposureTime')
            frame,md,seconds,frames = backend.measure(control)
            m = make_measurement(len(measurements)+1,phase,control,frame,bounds,rules,settle_time=seconds,frames=frames,control_time=backend.last_control_s)
            m.readback = backend.last_readback
            # Avoid retaining full-resolution images for the whole search.
            for old in measurements: old.frame = None
            measurements.append(m)
            check = exposure_readback(control,md['ExposureTime'])
            metadata.append(dict(evaluation=m.evaluation,phase=phase,metadata=md,
                                 frame_received_at=backend.last_frame_received_at,
                                 readback_progress=m.readback,requested_iso=args.iso,
                                 requested_analogue_gain=backend.gain,
                                 requested_lens_position=args.lens_position,**check))
            if reuse: cache[control] = m
            print_measurement(m,args.verbose)
            print(f'  requested {control/1000:g} ms; reported {md["ExposureTime"]/1000:g} ms')
            if args.verbose:
                print(f'Requested exposure: {control/1000:.3f} ms\n'
                      f'Reported exposure: {md["ExposureTime"]/1000:.3f} ms\n'
                      f'Readback difference: {check["exposure_difference_us"]/1000:+.3f} ms\n'
                      f'Readback tolerance: {check["exposure_tolerance_us"]/1000:.3f} ms (max of 0.050 ms and 1%)\n'
                      f'Readback check: {"PASS" if check["exposure_readback_passed"] else "FAIL"}')
            if args.preview:
                show_preview(frame,bounds,exposure_ms=m.exposure_ms,status=phase,target=args.target,rgb_mean=m.rgb_mean,r_mean=m.r.mean,g_mean=m.g.mean,b_mean=m.b.mean,low_exceeded=m.low_exceeded,high_exceeded=m.high_exceeded)
            return m
        result = optimize(args,rules,backend.info,seed,args.exposure,evaluate,cache,
                          readback_tracker=backend.readbacks)
        print(outcome_text(result))
        context = dict(configuration=backend.config,camera_properties=backend.properties,
                       seed_source='user override' if args.exposure is not None else 'camera AE',
                       seed_control_us=seed,seed_metadata=backend.seed_metadata,
                       exposure_limits=asdict(backend.info),analogue_gain=backend.gain,
                       colour_gains=backend.colour,roi=description)
        # Save sensor readbacks from all requests, including rejected and fence frames.
        with (run_dir/(args.prefix+'-readbacks.jsonl')).open('w', encoding='utf-8') as readbacks:
            for row in backend.audit:
                record = dict(row, metadata=portable_request_metadata(row['metadata']))
                readbacks.write(json.dumps(record, default=str) + '\n')
        save_results(run_dir,args,result,measurements,metadata,bounds,rules,context)
        print(f'Output: {run_dir}')
        if result.status != 'OK': print('WARNING: '+result.status)
        exit_code = result_outcome(result)['exit_code']
    except KeyboardInterrupt:
        print('Stopped by user',file=sys.stderr); exit_code = 130
    except Exception as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        if args.debug:
            traceback.print_exc()
        exit_code = 1
    finally:
        # Do not interrupt Picamera2 halfway through close()/thread.join().
        # Preserve SIGINT intent and report exit 130 after resources are closed.
        previous_interrupt = signal.getsignal(signal.SIGINT)
        signal.signal(signal.SIGINT, lambda *_: cleanup_interrupted.__setitem__(0,True))
        try:
            try:
                if run_dir is not None:
                    save_measurements_csv(run_dir/(args.prefix+'-data.csv'),measurements)
                    (run_dir/(args.prefix+'-readbacks.jsonl')).write_text(''.join(json.dumps(row,default=str)+'\n' for row in backend.audit))
            finally:
                try:
                    if camera is not None:
                        try: camera.stop()
                        finally: camera.close()
                finally:
                    if args.preview: cv2.destroyAllWindows()
        finally:
            signal.signal(signal.SIGINT,previous_interrupt)
    if cleanup_interrupted[0]:
        exit_code = 130
        print('Stopped during camera cleanup; resources closed; exit code 130',file=sys.stderr)
        if run_dir is not None:
            summary_path = run_dir/(args.prefix+'-summary.json')
            if summary_path.exists():
                summary = json.loads(summary_path.read_text())
                summary.update(exit_code=130,execution_interrupted_during_cleanup=True)
                text = json.dumps(summary,indent=2,allow_nan=False)
                summary_path.write_text(text+'\n')
                (run_dir/(args.prefix+'.log')).write_text(f'EXP {VERSION}\n'+outcome_text(result)+
                    '\nExecution interrupted during cleanup; exit code 130\n'+text+'\n')
    return exit_code


if __name__ == '__main__':
    raise SystemExit(main())
