#!/usr/bin/env python3
"""Create committed USB/UVC or Raspberry Pi camera configuration snapshots.

Primary use:
    camera-config.py usb
    camera-config.py rpi

The normal command resolves undated baseline inheritance, edits/overrides the
result, and writes a NEW timestamped file such as
``rpicam-20260913-181500.json``.  It never updates the undated baseline.

A timestamped snapshot can be promoted to a clean undated baseline with:
    camera-config.py rpi --promote rpicam-20260913-181500.json

Promotion removes session metadata (if present), replaces config_meta with a
fresh provenance block, and writes ``rpicam.json``/``usbcam.json`` in the
current directory.
"""

from __future__ import annotations

# Resolve shared helpers relative to the source/payload, including symlinked commands.
VERSION = "1.0.1"

if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--version"]:
        print(f"camera-config.py {VERSION}")
        raise SystemExit(0)

from pathlib import Path as _ModulePath
import sys as _module_sys
_shared_modules = _ModulePath(__file__).resolve().parents[3] / "shared" / "usb-tools" / "camera_tests_10"
if _shared_modules.is_dir():
    _module_sys.path.insert(0, str(_shared_modules))

import argparse
import json
import math
from pathlib import Path
import sys
from typing import Any
import traceback

_USB_HELPERS = Path(__file__).resolve().parents[2] / "capture" / "usb"
if str(_USB_HELPERS) not in sys.path:
    sys.path.insert(0, str(_USB_HELPERS))
from camera_shared.terminal_output import add_output_arguments, configure_pi_logging, resolve_output_level

from camera_common import (
    CAMERA_TYPES,
    DEFAULT_EXPOSURE_MS,
    CameraConfigError,
    committed_config,
    deep_merge,
    effective_camera,
    filename_for_type,
    new_stem,
    normalize_hardware_key,
    promote_config,
    resolve_config_tree,
    save_config,
    timestamped_filename,
    validate_config,
)
from camera_defaults import (
    DEFAULT_IMAGE_FORMAT,
    DEFAULT_JPEG_QUALITY,
    get_camera_defaults,
    known_camera_keys,
)
from cli_input import input_choice, input_float, input_int, input_text, input_yes_no


TOOL_NAME = "camera-config.py"
GAIN_MAX_DECIMALS = 6
GAIN_DISPLAY_DECIMALS = 2


def _normalize_number_text(text: str) -> str:
    return text.strip().replace(" ", "").replace(",", ".")


def _resolution_arg(text: str) -> tuple[int, int]:
    cleaned = text.lower().replace("×", "x").strip()
    try:
        left, right = cleaned.split("x", 1)
        width = int(left)
        height = int(right)
    except (ValueError, AttributeError):
        raise argparse.ArgumentTypeError("resolution must be WIDTHxHEIGHT") from None
    if width <= 0 or height <= 0:
        raise argparse.ArgumentTypeError("resolution dimensions must be positive")
    return width, height


def _finite_float(text: str) -> float:
    try:
        value = float(_normalize_number_text(text))
    except ValueError:
        raise argparse.ArgumentTypeError("must be a number") from None
    if not math.isfinite(value):
        raise argparse.ArgumentTypeError("must be finite")
    return value


def _positive_float(text: str) -> float:
    value = _finite_float(text)
    if value <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return value


def _nonnegative_float(text: str) -> float:
    value = _finite_float(text)
    if value < 0:
        raise argparse.ArgumentTypeError("must be non-negative")
    return value


def _gain_float(text: str) -> float:
    normalized = _normalize_number_text(text)
    if normalized.count(".") > 1:
        raise argparse.ArgumentTypeError("must be a number")
    if "." in normalized:
        fraction = normalized.split(".", 1)[1]
        if "e" in fraction.lower() or len(fraction) > GAIN_MAX_DECIMALS:
            raise argparse.ArgumentTypeError(
                f"use at most {GAIN_MAX_DECIMALS} decimal places"
            )
    value = _positive_float(normalized)
    return value


def _nonnegative_gain_float(text: str) -> float:
    normalized = _normalize_number_text(text)
    if normalized.count(".") > 1:
        raise argparse.ArgumentTypeError("must be a number")
    if "." in normalized:
        fraction = normalized.split(".", 1)[1]
        if "e" in fraction.lower() or len(fraction) > GAIN_MAX_DECIMALS:
            raise argparse.ArgumentTypeError(
                f"use at most {GAIN_MAX_DECIMALS} decimal places"
            )
    value = _finite_float(normalized)
    if value < 0:
        raise argparse.ArgumentTypeError("must be non-negative")
    return value


def _positive_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("must be an integer") from None
    if value <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return value


def _usb_gain_int(text: str) -> int:
    """Parse a non-negative integer UVC gain value.

    Integral decimal spellings such as ``1.0`` are accepted for compatibility
    with early config examples, but the stored value is an integer.
    """

    try:
        value = float(_normalize_number_text(text))
    except ValueError:
        raise argparse.ArgumentTypeError("must be an integer") from None
    if not math.isfinite(value) or value < 0 or not value.is_integer():
        raise argparse.ArgumentTypeError("must be a non-negative integer")
    return int(value)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=TOOL_NAME,
        description="Create committed USB/UVC and Raspberry Pi camera configuration snapshots.",
    )
    parser.add_argument("--version", action="version", version=f"{TOOL_NAME} {VERSION}")
    add_output_arguments(parser)
    parser.add_argument("camera_type", choices=CAMERA_TYPES, metavar="{usb,rpi}")
    parser.add_argument(
        "--config",
        metavar="FILE",
        help="use this exact config as the base instead of directory inheritance",
    )
    parser.add_argument(
        "--promote",
        metavar="SNAPSHOT",
        help="promote a snapshot to clean usbcam.json/rpicam.json in the current directory",
    )
    parser.add_argument("-i", "--interactive", action="store_true")
    parser.add_argument("-f", "--force", action="store_true")
    parser.add_argument("--silent", action="store_true")

    inspect_group = parser.add_mutually_exclusive_group()
    inspect_group.add_argument(
        "--list-cameras",
        action="store_true",
        help="list detected cameras and exit",
    )
    inspect_group.add_argument(
        "--list-modes",
        action="store_true",
        help="list capture/sensor modes for a detected camera and exit",
    )
    inspect_group.add_argument(
        "--list-controls",
        action="store_true",
        help="list camera controls for a detected camera and exit",
    )

    parser.add_argument(
        "--camera",
        dest="hardware_key",
        metavar="KEY",
        help="hardware key: USB VID:PID or RPi sensor model",
    )
    parser.add_argument("--name", metavar="TEXT")
    parser.add_argument("--resolution", type=_resolution_arg, metavar="WIDTHxHEIGHT")
    parser.add_argument("--output-dir", metavar="DIR")
    parser.add_argument("-r", "--rotate", type=int, choices=(0, 90, 180, 270))

    exposure = parser.add_mutually_exclusive_group()
    exposure.add_argument(
        "--auto-exposure",
        dest="exposure_auto",
        action="store_const",
        const=True,
    )
    exposure.add_argument(
        "--manual-exposure",
        dest="exposure_auto",
        action="store_const",
        const=False,
    )
    parser.set_defaults(exposure_auto=None)
    parser.add_argument("--exposure-ms", type=_positive_float, metavar="MS")
    parser.add_argument("--ev", type=_finite_float, metavar="EV")
    parser.add_argument("--gain", type=_usb_gain_int, metavar="VALUE")
    parser.add_argument("--analogue-gain", type=_gain_float, metavar="VALUE")

    wb = parser.add_mutually_exclusive_group()
    wb.add_argument("--auto-wb", dest="wb_auto", action="store_const", const=True)
    wb.add_argument("--manual-wb", dest="wb_auto", action="store_const", const=False)
    parser.set_defaults(wb_auto=None)
    parser.add_argument("--ct-k", type=_positive_int, metavar="K")
    parser.add_argument("--rgain", type=_gain_float, metavar="VALUE")
    parser.add_argument("--bgain", type=_gain_float, metavar="VALUE")

    parser.add_argument("--image-format", choices=("jpg", "png"), metavar="{jpg,png}")
    parser.add_argument("--quality", type=int, metavar="1..100")
    return parser


def _has_field_args(args: argparse.Namespace) -> bool:
    return any(
        value is not None
        for value in (
            args.name,
            args.resolution,
            args.output_dir,
            args.exposure_auto,
            args.exposure_ms,
            args.ev,
            args.gain,
            args.analogue_gain,
            args.wb_auto,
            args.ct_k,
            args.rgain,
            args.bgain,
            args.image_format,
            args.quality,
            args.rotate,
        )
    )


def _has_camera_field_args(args: argparse.Namespace) -> bool:
    return any(
        value is not None
        for value in (
            args.name,
            args.resolution,
            args.exposure_auto,
            args.exposure_ms,
            args.ev,
            args.gain,
            args.analogue_gain,
            args.wb_auto,
            args.ct_k,
            args.rgain,
            args.bgain,
            args.image_format,
            args.quality,
            args.rotate,
        )
    )


def _validate_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    inspect_action = args.list_cameras or args.list_modes or args.list_controls
    if inspect_action:
        if args.promote is not None or args.config is not None or _has_field_args(args):
            parser.error("listing actions cannot be combined with config-editing arguments")
        if args.interactive or args.force:
            parser.error("listing actions cannot be combined with -i/--interactive or -f/--force")
        if args.list_cameras and args.hardware_key is not None:
            parser.error("--camera is not used with --list-cameras")

    if args.camera_type == "usb" and args.analogue_gain is not None:
        parser.error("--analogue-gain is only valid for rpi configuration")
    if args.camera_type == "rpi" and args.gain is not None:
        parser.error("--gain is only valid for usb configuration")
    if (args.rgain is None) != (args.bgain is None):
        parser.error("--rgain and --bgain must be supplied together")
    if args.ct_k is not None and args.rgain is not None:
        parser.error("--ct-k and --rgain/--bgain are alternative manual WB methods")
    if args.quality is not None and not 1 <= args.quality <= 100:
        parser.error("--quality must be in range 1...100")
    if args.promote is not None:
        incompatible = _has_field_args(args) or args.hardware_key is not None or args.config is not None
        if incompatible or args.interactive:
            parser.error("--promote cannot be combined with config-editing arguments")


def _set_nested(container: dict[str, Any], section: str, key: str, value: Any) -> None:
    block = container.setdefault(section, {})
    if not isinstance(block, dict):
        raise CameraConfigError(f"{section} must be a dictionary")
    block[key] = value


def _load_backend(camera_type: str):
    """Import only the backend selected by the user.

    camera_rpi itself contains no top-level Picamera2 import, so ordinary
    Ubuntu/Windows USB use never depends on Picamera2 being installed.
    """

    if camera_type == "usb":
        import camera_usb as backend
    else:
        import camera_rpi as backend
    return backend


def _discover_cameras(camera_type: str) -> tuple[list[dict[str, Any]], str | None]:
    try:
        backend = _load_backend(camera_type)
        found = backend.discover_cameras()
        if not isinstance(found, list):
            return [], "backend returned invalid discovery data"
        return found, None
    except Exception as exc:
        # Configuration editing must remain usable even when optional hardware
        # discovery is unavailable (e.g. Windows bonus support or editing an
        # RPi config on a non-Pi machine).
        return [], str(exc)


def _capabilities_for_key(
    camera_type: str,
    discovered: list[dict[str, Any]],
    key: str,
) -> dict[str, Any]:
    match = next((item for item in discovered if item.get("key") == key), None)
    if match is None:
        return {}
    try:
        backend = _load_backend(camera_type)
        capabilities = backend.get_capabilities(match)
        return capabilities if isinstance(capabilities, dict) else {}
    except Exception:
        return {}


def _discovered_name(discovered: list[dict[str, Any]], key: str) -> str | None:
    for item in discovered:
        if item.get("key") == key and item.get("name"):
            return str(item["name"])
    return None


def _configured_and_known_keys(
    data: dict[str, Any],
    camera_type: str,
    discovered: list[dict[str, Any]],
) -> list[str]:
    keys: list[str] = []
    for item in discovered:
        key = item.get("key")
        if isinstance(key, str) and key not in keys:
            keys.append(key)
    for key in data["cameras"]:
        if key not in keys:
            keys.append(key)
    for key in known_camera_keys(camera_type):
        if key not in keys:
            keys.append(key)
    return keys


def _select_camera_key(
    data: dict[str, Any],
    camera_type: str,
    requested: str | None,
    discovered: list[dict[str, Any]],
) -> str:
    if requested is not None:
        return normalize_hardware_key(camera_type, requested)

    keys = _configured_and_known_keys(data, camera_type, discovered)
    if not keys:
        return normalize_hardware_key(
            camera_type,
            input_text("USB hardware key (VID:PID)" if camera_type == "usb" else "RPi sensor model"),
        )

    detected_keys = {item.get("key") for item in discovered}
    print("\nCameras:")
    choices: list[str] = []
    for index, key in enumerate(keys, start=1):
        configured = data["cameras"].get(key, {})
        reference = get_camera_defaults(camera_type, key)
        name = (
            configured.get("name")
            or _discovered_name(discovered, key)
            or reference.get("name")
            or key
        )
        tags: list[str] = []
        if key in detected_keys:
            tags.append("detected")
        if key in data["cameras"]:
            tags.append("configured")
        elif reference:
            tags.append("defaults")
        suffix = f"  [{', '.join(tags)}]" if tags else ""
        print(f"  {index}  {key:<10} {name}{suffix}")
        choices.append(str(index))

    new_index = len(keys) + 1
    print(f"  {new_index}  new camera")
    choices.append(str(new_index))

    selected = input_choice("Camera", choices, default="1")
    index = int(selected) - 1
    if index < len(keys):
        return keys[index]
    return normalize_hardware_key(
        camera_type,
        input_text("USB hardware key (VID:PID)" if camera_type == "usb" else "RPi sensor model"),
    )

def _camera_effective_loose(data: dict[str, Any], key: str) -> dict[str, Any]:
    entry = data["cameras"].get(key, {})
    return deep_merge(data["defaults"], entry)


def _default_value(
    effective: dict[str, Any],
    reference: dict[str, Any],
    section: str,
    key: str,
    fallback: Any = None,
) -> Any:
    current = effective.get(section, {})
    if isinstance(current, dict) and key in current:
        return current[key]
    ref = reference.get(section, {})
    if isinstance(ref, dict) and key in ref:
        return ref[key]
    return fallback


def _ensure_entry(data: dict[str, Any], camera_type: str, key: str) -> dict[str, Any]:
    if key not in data["cameras"]:
        reference = get_camera_defaults(camera_type, key)
        name = reference.get("name", key)
        data["cameras"][key] = {"name": name}
    return data["cameras"][key]


def _apply_field_args(data: dict[str, Any], args: argparse.Namespace) -> str | None:
    if args.output_dir is not None:
        text = args.output_dir.strip()
        if not text:
            raise CameraConfigError("--output-dir must not be empty")
        data["general"]["output_dir"] = text

    if not _has_camera_field_args(args):
        if args.hardware_key is None:
            return None
        return normalize_hardware_key(args.camera_type, args.hardware_key)

    if args.hardware_key is None:
        raise CameraConfigError("--camera is required when camera fields are supplied")
    key = normalize_hardware_key(args.camera_type, args.hardware_key)
    entry = _ensure_entry(data, args.camera_type, key)

    if args.name is not None:
        name = args.name.strip()
        if not name:
            raise CameraConfigError("--name must not be empty")
        entry["name"] = name
    if args.resolution is not None:
        width, height = args.resolution
        entry["resolution"] = {"width": width, "height": height}

    exposure_auto = args.exposure_auto
    if exposure_auto is None and args.exposure_ms is not None:
        exposure_auto = False
    if exposure_auto is not None:
        _set_nested(entry, "exposure", "auto", exposure_auto)
    if args.exposure_ms is not None:
        _set_nested(entry, "exposure", "exposure_ms", args.exposure_ms)
    if args.ev is not None:
        _set_nested(entry, "exposure", "ev", args.ev)
    if args.camera_type == "usb" and args.gain is not None:
        _set_nested(entry, "exposure", "gain", args.gain)
    if args.camera_type == "rpi" and args.analogue_gain is not None:
        _set_nested(entry, "exposure", "analogue_gain", args.analogue_gain)

    wb_auto = args.wb_auto
    if wb_auto is None and (args.ct_k is not None or args.rgain is not None):
        wb_auto = False
    if wb_auto is not None:
        _set_nested(entry, "white_balance", "auto", wb_auto)
    if args.ct_k is not None:
        wb_block = entry.setdefault("white_balance", {})
        wb_block.pop("manual_mode", None)
        wb_block.pop("rgain", None)
        wb_block.pop("bgain", None)
        _set_nested(entry, "white_balance", "ct_k", args.ct_k)
    if args.rgain is not None:
        wb_block = entry.setdefault("white_balance", {})
        wb_block.pop("manual_mode", None)
        wb_block.pop("ct_k", None)
        _set_nested(entry, "white_balance", "rgain", args.rgain)
        _set_nested(entry, "white_balance", "bgain", args.bgain)

    if args.rotate is not None:
        _set_nested(entry, "transforms", "rotate", args.rotate)
    if args.image_format is not None:
        _set_nested(entry, "image", "format", args.image_format)
    if args.quality is not None:
        _set_nested(entry, "image", "quality", args.quality)

    return key


def _interactive_general(data: dict[str, Any]) -> None:
    general = data["general"]
    current = general.get("output_dir")
    if current is None:
        if input_yes_no("Set output directory", default=False):
            general["output_dir"] = input_text("Output directory")
    elif input_yes_no("Change output directory", default=False):
        general["output_dir"] = input_text("Output directory", default=current)


def _cap_number(
    capabilities: dict[str, Any], section: str, key: str
) -> int | float | None:
    block = capabilities.get(section, {})
    if not isinstance(block, dict):
        return None
    value = block.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def _manual_default(
    effective: dict[str, Any],
    reference: dict[str, Any],
    capabilities: dict[str, Any],
    *,
    camera_type: str,
    section: str,
    key: str,
    capability_section: str | None = None,
    fallback: Any = None,
) -> Any:
    """Resolve a prompt default without opening a stream.

    Existing/inherited JSON always wins.  For USB, a detected driver's static
    default is next because UVC control scales are device-specific.  For RPi,
    deterministic camera_defaults.py values remain preferred over Picamera2's
    technical defaults.  The final fallback is caller supplied.
    """

    current = effective.get(section, {})
    if isinstance(current, dict) and key in current:
        return current[key]

    cap_section = capability_section or key
    ref = reference.get(section, {})
    if camera_type == "usb":
        cap_default = _cap_number(capabilities, cap_section, "default")
        if cap_default is not None:
            return cap_default
        if isinstance(ref, dict) and key in ref:
            return ref[key]
    else:
        if isinstance(ref, dict) and key in ref:
            return ref[key]
        cap_default = _cap_number(capabilities, cap_section, "default")
        if cap_default is not None:
            return cap_default
    return fallback


def _interactive_camera(
    data: dict[str, Any],
    camera_type: str,
    requested_key: str | None,
    discovered: list[dict[str, Any]],
) -> str:
    key = _select_camera_key(data, camera_type, requested_key, discovered)
    entry = _ensure_entry(data, camera_type, key)
    reference = get_camera_defaults(camera_type, key)
    effective = _camera_effective_loose(data, key)
    capabilities = _capabilities_for_key(camera_type, discovered, key)

    current_name = (
        entry.get("name")
        or _discovered_name(discovered, key)
        or reference.get("name")
        or key
    )
    entry["name"] = input_text("Camera name", default=current_name)
    print("Use --list-modes to show supported resolutions and frame rates.")

    resolution = effective.get("resolution")
    if not isinstance(resolution, dict):
        resolution = reference.get("resolution")
    if isinstance(resolution, dict):
        width = input_int("Resolution width", default=int(resolution["width"]), min_value=1)
        height = input_int("Resolution height", default=int(resolution["height"]), min_value=1)
        entry["resolution"] = {"width": width, "height": height}
    elif input_yes_no("Set capture resolution", default=False):
        width = input_int("Resolution width", min_value=1)
        height = input_int("Resolution height", min_value=1)
        entry["resolution"] = {"width": width, "height": height}

    current_exposure = effective.get("exposure", {})
    current_auto = bool(current_exposure.get("auto", True))
    exposure_auto = input_yes_no("Automatic exposure", default=current_auto)
    _set_nested(entry, "exposure", "auto", exposure_auto)

    if exposure_auto:
        current_ev = float(current_exposure.get("ev", 0.0))
        ev = input_float("Exposure compensation (EV)", default=current_ev)
        _set_nested(entry, "exposure", "ev", ev)
    else:
        exp_default = _manual_default(
            effective,
            reference,
            capabilities,
            camera_type=camera_type,
            section="exposure",
            key="exposure_ms",
            capability_section="exposure_ms",
            fallback=DEFAULT_EXPOSURE_MS,
        )
        exp_min = _cap_number(capabilities, "exposure_ms", "min")
        exp_max = _cap_number(capabilities, "exposure_ms", "max")
        exposure_ms = input_float(
            "Exposure time (ms)",
            default=float(exp_default),
            min_value=float(exp_min) if exp_min is not None else 1e-9,
            max_value=float(exp_max) if exp_max is not None else None,
        )
        _set_nested(entry, "exposure", "exposure_ms", exposure_ms)

        if camera_type == "usb":
            gain_default = _manual_default(
                effective,
                reference,
                capabilities,
                camera_type=camera_type,
                section="exposure",
                key="gain",
                capability_section="gain",
            )
            gain_min = _cap_number(capabilities, "gain", "min")
            gain_max = _cap_number(capabilities, "gain", "max")
            if gain_default is not None:
                gain = input_int(
                    "Gain",
                    default=int(gain_default),
                    min_value=int(gain_min) if gain_min is not None else 0,
                    max_value=int(gain_max) if gain_max is not None else None,
                )
                _set_nested(entry, "exposure", "gain", gain)
            elif input_yes_no("Set gain", default=False):
                gain = input_int(
                    "Gain",
                    min_value=int(gain_min) if gain_min is not None else 0,
                    max_value=int(gain_max) if gain_max is not None else None,
                )
                _set_nested(entry, "exposure", "gain", gain)
        else:
            gain_default = _manual_default(
                effective,
                reference,
                capabilities,
                camera_type=camera_type,
                section="exposure",
                key="analogue_gain",
                capability_section="analogue_gain",
            )
            gain_min = _cap_number(capabilities, "analogue_gain", "min")
            gain_max = _cap_number(capabilities, "analogue_gain", "max")
            if gain_default is not None:
                gain = input_float(
                    "Analogue gain",
                    default=float(gain_default),
                    min_value=float(gain_min) if gain_min is not None else 1e-9,
                    max_value=float(gain_max) if gain_max is not None else None,
                    max_decimals=GAIN_MAX_DECIMALS,
                    display_decimals=GAIN_DISPLAY_DECIMALS,
                )
                _set_nested(entry, "exposure", "analogue_gain", gain)
            elif input_yes_no("Set analogue gain", default=False):
                gain = input_float(
                    "Analogue gain",
                    min_value=float(gain_min) if gain_min is not None else 1e-9,
                    max_value=float(gain_max) if gain_max is not None else None,
                    max_decimals=GAIN_MAX_DECIMALS,
                    display_decimals=GAIN_DISPLAY_DECIMALS,
                )
                _set_nested(entry, "exposure", "analogue_gain", gain)

    current_wb = effective.get("white_balance", {})
    current_wb_auto = bool(current_wb.get("auto", True))
    wb_auto = input_yes_no("Automatic white balance", default=current_wb_auto)
    _set_nested(entry, "white_balance", "auto", wb_auto)

    if not wb_auto:
        ref_wb = reference.get("white_balance", {})
        has_gains = (
            "rgain" in current_wb and "bgain" in current_wb
        ) or ("rgain" in ref_wb and "bgain" in ref_wb)
        has_ct = (
            "ct_k" in current_wb
            or "ct_k" in ref_wb
            or isinstance(capabilities.get("white_balance_ct"), dict)
        )

        if camera_type == "rpi":
            method = "gains"
        elif has_gains and not has_ct:
            method = "gains"
        elif has_ct and not has_gains:
            method = "ct"
        else:
            method = input_choice("Manual WB method", ("ct", "gains"), default="ct")

        if method == "gains":
            rgain_default = _default_value(effective, reference, "white_balance", "rgain")
            bgain_default = _default_value(effective, reference, "white_balance", "bgain")
            rgain = input_float(
                "Red gain",
                default=float(rgain_default) if rgain_default is not None else None,
                min_value=1e-9,
                max_decimals=GAIN_MAX_DECIMALS,
                display_decimals=GAIN_DISPLAY_DECIMALS,
            )
            bgain = input_float(
                "Blue gain",
                default=float(bgain_default) if bgain_default is not None else None,
                min_value=1e-9,
                max_decimals=GAIN_MAX_DECIMALS,
                display_decimals=GAIN_DISPLAY_DECIMALS,
            )
            wb_block = entry.setdefault("white_balance", {})
            wb_block.pop("manual_mode", None)
            wb_block.pop("ct_k", None)
            _set_nested(entry, "white_balance", "rgain", rgain)
            _set_nested(entry, "white_balance", "bgain", bgain)
        else:
            ct_default = _manual_default(
                effective,
                reference,
                capabilities,
                camera_type=camera_type,
                section="white_balance",
                key="ct_k",
                capability_section="white_balance_ct",
            )
            ct_min = _cap_number(capabilities, "white_balance_ct", "min")
            ct_max = _cap_number(capabilities, "white_balance_ct", "max")
            ct_k = input_int(
                "White balance CT (K)",
                default=int(ct_default) if ct_default is not None else None,
                min_value=int(ct_min) if ct_min is not None else 1,
                max_value=int(ct_max) if ct_max is not None else None,
            )
            wb_block = entry.setdefault("white_balance", {})
            wb_block.pop("manual_mode", None)
            wb_block.pop("rgain", None)
            wb_block.pop("bgain", None)
            _set_nested(entry, "white_balance", "ct_k", ct_k)

    rotation = effective.get("transforms", {}).get("rotate", effective.get("geometry", {}).get("rotation", 0))
    rotation = input_choice("Clockwise rotation", ("0", "90", "180", "270"), default=str(rotation))
    _set_nested(entry, "transforms", "rotate", int(rotation))
    image = effective.get("image", {})
    ref_image = reference.get("image", {})
    fmt_default = image.get("format", ref_image.get("format", DEFAULT_IMAGE_FORMAT))
    image_format = input_choice("Image format", ("jpg", "png"), default=str(fmt_default))
    _set_nested(entry, "image", "format", image_format)
    if image_format == "jpg":
        quality_default = image.get("quality", ref_image.get("quality", DEFAULT_JPEG_QUALITY))
        quality = input_int("JPEG quality", default=int(quality_default), min_value=1, max_value=100)
        _set_nested(entry, "image", "quality", quality)

    # Final selected camera must have complete manual values if auto was disabled.
    effective_camera(data, camera_type, key, require_manual_values=True)
    return key

def _interactive_missing_for_explicit(
    data: dict[str, Any],
    camera_type: str,
    key: str | None,
    discovered: list[dict[str, Any]],
) -> str | None:
    """Prompt only for values required/relevant to explicit CLI settings."""

    if key is None:
        return None
    reference = get_camera_defaults(camera_type, key)
    entry = _ensure_entry(data, camera_type, key)
    effective = _camera_effective_loose(data, key)
    capabilities = _capabilities_for_key(camera_type, discovered, key)

    if "name" not in entry or not entry["name"].strip():
        entry["name"] = input_text(
            "Camera name",
            default=_discovered_name(discovered, key) or reference.get("name", key),
        )

    exp = effective.get("exposure", {})
    if exp.get("auto") is False and "exposure_ms" not in exp:
        default = _manual_default(
            effective,
            reference,
            capabilities,
            camera_type=camera_type,
            section="exposure",
            key="exposure_ms",
            capability_section="exposure_ms",
            fallback=DEFAULT_EXPOSURE_MS,
        )
        exp_min = _cap_number(capabilities, "exposure_ms", "min")
        exp_max = _cap_number(capabilities, "exposure_ms", "max")
        _set_nested(
            entry,
            "exposure",
            "exposure_ms",
            input_float(
                "Exposure time (ms)",
                default=float(default),
                min_value=float(exp_min) if exp_min is not None else 1e-9,
                max_value=float(exp_max) if exp_max is not None else None,
            ),
        )

    # In interactive completion mode, also materialize a known manual gain.
    exp = _camera_effective_loose(data, key).get("exposure", {})
    if exp.get("auto") is False:
        if camera_type == "usb" and "gain" not in exp:
            default = _manual_default(
                effective,
                reference,
                capabilities,
                camera_type=camera_type,
                section="exposure",
                key="gain",
                capability_section="gain",
            )
            if default is not None:
                gain_min = _cap_number(capabilities, "gain", "min")
                gain_max = _cap_number(capabilities, "gain", "max")
                _set_nested(
                    entry,
                    "exposure",
                    "gain",
                    input_int(
                        "Gain",
                        default=int(default),
                        min_value=int(gain_min) if gain_min is not None else 0,
                        max_value=int(gain_max) if gain_max is not None else None,
                    ),
                )
        elif camera_type == "rpi" and "analogue_gain" not in exp:
            default = _manual_default(
                effective,
                reference,
                capabilities,
                camera_type=camera_type,
                section="exposure",
                key="analogue_gain",
                capability_section="analogue_gain",
            )
            if default is not None:
                gain_min = _cap_number(capabilities, "analogue_gain", "min")
                gain_max = _cap_number(capabilities, "analogue_gain", "max")
                _set_nested(
                    entry,
                    "exposure",
                    "analogue_gain",
                    input_float(
                        "Analogue gain",
                        default=float(default),
                        min_value=float(gain_min) if gain_min is not None else 1e-9,
                        max_value=float(gain_max) if gain_max is not None else None,
                        max_decimals=GAIN_MAX_DECIMALS,
                        display_decimals=GAIN_DISPLAY_DECIMALS,
                    ),
                )

    wb = _camera_effective_loose(data, key).get("white_balance", {})
    if wb.get("auto") is False and "ct_k" not in wb and not ({"rgain", "bgain"} <= set(wb)):
        ref_wb = reference.get("white_balance", {})
        if camera_type == "rpi" or ({"rgain", "bgain"} <= set(ref_wb)):
            rg = ref_wb.get("rgain")
            bg = ref_wb.get("bgain")
            rgain = input_float(
                "Red gain",
                default=float(rg) if rg is not None else None,
                min_value=1e-9,
                max_decimals=GAIN_MAX_DECIMALS,
                display_decimals=GAIN_DISPLAY_DECIMALS,
            )
            bgain = input_float(
                "Blue gain",
                default=float(bg) if bg is not None else None,
                min_value=1e-9,
                max_decimals=GAIN_MAX_DECIMALS,
                display_decimals=GAIN_DISPLAY_DECIMALS,
            )
            _set_nested(entry, "white_balance", "rgain", rgain)
            _set_nested(entry, "white_balance", "bgain", bgain)
        elif "ct_k" in ref_wb or isinstance(capabilities.get("white_balance_ct"), dict):
            ct_default = _manual_default(
                effective,
                reference,
                capabilities,
                camera_type=camera_type,
                section="white_balance",
                key="ct_k",
                capability_section="white_balance_ct",
            )
            ct_min = _cap_number(capabilities, "white_balance_ct", "min")
            ct_max = _cap_number(capabilities, "white_balance_ct", "max")
            _set_nested(
                entry,
                "white_balance",
                "ct_k",
                input_int(
                    "White balance CT (K)",
                    default=int(ct_default) if ct_default is not None else None,
                    min_value=int(ct_min) if ct_min is not None else 1,
                    max_value=int(ct_max) if ct_max is not None else None,
                ),
            )
        else:
            method = input_choice("Manual WB method", ("ct", "gains"), default="ct")
            if method == "ct":
                _set_nested(entry, "white_balance", "ct_k", input_int("White balance CT (K)", min_value=1))
            else:
                _set_nested(
                    entry,
                    "white_balance",
                    "rgain",
                    input_float("Red gain", min_value=1e-9, max_decimals=6, display_decimals=2),
                )
                _set_nested(
                    entry,
                    "white_balance",
                    "bgain",
                    input_float("Blue gain", min_value=1e-9, max_decimals=6, display_decimals=2),
                )

    effective_camera(data, camera_type, key, require_manual_values=True)
    return key

def _print_config(data: dict[str, Any], target: Path, camera_type: str, sources: list[Path]) -> None:
    print(f"\nType:   {camera_type}")
    if sources:
        print("Sources:")
        for path in sources:
            print(f"  {path}")
    else:
        print("Sources: none")
    print(f"Target: {target}")
    print(json.dumps(data, indent=2, ensure_ascii=False))



def _display_number(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return str(value)
        return format(value, ".12g")
    return str(value)


def _select_detected_camera(
    camera_type: str,
    discovered: list[dict[str, Any]],
    requested_key: str | None,
) -> dict[str, Any]:
    if not discovered:
        raise CameraConfigError("no cameras detected")

    if requested_key is not None:
        key = normalize_hardware_key(camera_type, requested_key)
        matches = [item for item in discovered if item.get("key") == key]
        if not matches:
            raise CameraConfigError(f"camera {key} is not detected")
        # Same-model units have the same capability model. Runtime physical-unit
        # selection is handled by capture applications, not by config listing.
        return matches[0]

    if len(discovered) == 1:
        return discovered[0]

    print("\nDetected cameras:")
    choices: list[str] = []
    for index, item in enumerate(discovered, start=1):
        key = str(item.get("key") or "?")
        name = str(item.get("name") or key)
        extra: list[str] = []
        if camera_type == "usb":
            if item.get("device"):
                extra.append(str(item["device"]))
            if item.get("serial"):
                extra.append(f"serial {item['serial']}")
        else:
            if item.get("num") is not None:
                extra.append(f"camera {item['num']}")
        suffix = f"  [{' | '.join(extra)}]" if extra else ""
        print(f"  {index}  {key:<10} {name}{suffix}")
        choices.append(str(index))

    selected = input_choice("Camera", choices, default="1")
    return discovered[int(selected) - 1]


def _print_camera_list(camera_type: str, discovered: list[dict[str, Any]]) -> None:
    heading = "Detected USB/UVC cameras" if camera_type == "usb" else "Detected Raspberry Pi cameras"
    print(heading)
    print()
    if not discovered:
        print("  none")
        return

    for index, item in enumerate(discovered, start=1):
        key = str(item.get("key") or "?")
        name = str(item.get("name") or key)
        print(f"  {index}  {key}  {name}")
        if camera_type == "usb":
            if item.get("device"):
                print(f"       device: {item['device']}")
            if item.get("serial"):
                print(f"       serial: {item['serial']}")
            if item.get("by_id"):
                print(f"       by-id:  {item['by_id']}")
            elif item.get("path"):
                print(f"       path:   {item['path']}")
        else:
            if item.get("num") is not None:
                print(f"       number: {item['num']}")
            if item.get("id"):
                print(f"       id:     {item['id']}")


def _fps_text(values: Any) -> str:
    if not isinstance(values, list) or not values:
        return "-"
    return ", ".join(_display_number(float(v)) for v in values)


def _print_usb_modes(camera: dict[str, Any], modes: list[dict[str, Any]]) -> None:
    key = str(camera.get("key") or "?")
    name = str(camera.get("name") or key)
    print(f"{name}\n{key}\n")
    print("Available capture modes")
    print("USB/UVC does not normally distinguish still-image and video hardware modes.")
    print()

    discrete = [m for m in modes if "width" in m and "height" in m]
    if not modes:
        print("  Mode information is unavailable on this system.")
        return

    print(f"  {'Resolution':<13} {'Format':<9} Frame rates")
    print(f"  {'----------':<13} {'------':<9} -----------")
    for mode in modes:
        if "width" in mode and "height" in mode:
            resolution = f"{mode['width']}x{mode['height']}"
        else:
            resolution = str(mode.get("size_description") or mode.get("size_type") or "-")
        fmt = str(mode.get("pixel_format") or "-")
        fps = _fps_text(mode.get("fps"))
        print(f"  {resolution:<13} {fmt:<9} {fps} fps" if fps != "-" else f"  {resolution:<13} {fmt:<9} -")

    if discrete:
        largest = max(discrete, key=lambda m: int(m["width"]) * int(m["height"]))
        fps_candidates = [
            (float(fps), m)
            for m in discrete
            for fps in m.get("fps", [])
            if isinstance(fps, (int, float))
        ]
        print("\nSummary")
        print(f"  Largest capture mode: {largest['width']}x{largest['height']} ({largest.get('pixel_format', '-')})")
        if fps_candidates:
            best_fps, best_mode = max(fps_candidates, key=lambda item: item[0])
            print(
                "  Highest frame rate:  "
                f"{_display_number(best_fps)} fps @ {best_mode['width']}x{best_mode['height']} "
                f"({best_mode.get('pixel_format', '-')})"
            )


def _print_rpi_modes(camera: dict[str, Any], modes: list[dict[str, Any]]) -> None:
    key = str(camera.get("key") or "?")
    name = str(camera.get("name") or key)
    print(f"{name}\nModel: {key}\n")
    print("Sensor modes")
    print("Output resolution can differ from the sensor-mode resolution.")
    print()
    if not modes:
        print("  Sensor-mode information is unavailable.")
        return

    print(f"  {'Mode':>4}  {'Resolution':<13} {'Format':<12} {'Bits':>4} {'Max fps':>9}")
    print(f"  {'----':>4}  {'----------':<13} {'------':<12} {'----':>4} {'-------':>9}")
    for mode in modes:
        if "width" in mode and "height" in mode:
            resolution = f"{mode['width']}x{mode['height']}"
        else:
            resolution = "-"
        print(
            f"  {str(mode.get('mode', '-')):>4}  {resolution:<13} "
            f"{str(mode.get('pixel_format', '-')):<12} "
            f"{_display_number(mode.get('bit_depth')):>4} "
            f"{_display_number(mode.get('fps')):>9}"
        )

    sized = [m for m in modes if "width" in m and "height" in m]
    fps_modes = [m for m in modes if isinstance(m.get("fps"), (int, float))]
    if sized or fps_modes:
        print("\nSummary")
    if sized:
        largest = max(sized, key=lambda m: int(m["width"]) * int(m["height"]))
        print(f"  Largest sensor mode: {largest['width']}x{largest['height']}")
    if fps_modes:
        fastest = max(fps_modes, key=lambda m: float(m["fps"]))
        resolution = (
            f"{fastest['width']}x{fastest['height']}"
            if "width" in fastest and "height" in fastest
            else "unknown resolution"
        )
        print(f"  Highest max fps:     {_display_number(fastest['fps'])} fps @ {resolution}")


def _pretty_control_name(name: str) -> str:
    known = {
        "white_balance_automatic": "Automatic white balance",
        "white_balance_temperature": "White balance CT",
        "gain": "Gain",
        "auto_exposure": "Automatic exposure",
        "exposure_time_absolute": "Exposure time",
        "exposure_dynamic_framerate": "Dynamic frame rate",
    }
    return known.get(name, name.replace("_", " ").strip().title())


def _menu_value_text(info: dict[str, Any], field: str) -> str:
    value = info[field]
    text = _display_number(value)
    menu = info.get("menu")
    if isinstance(menu, dict):
        label = menu.get(value)
        if label is None:
            label = menu.get(str(value))
        if label:
            text += f" ({label})"
    elif field == "value" and info.get("value_label"):
        text += f" ({info['value_label']})"
    return text


def _print_usb_controls(camera: dict[str, Any], controls: dict[str, Any]) -> None:
    key = str(camera.get("key") or "?")
    name = str(camera.get("name") or key)
    print(f"{name}\n{key}\n")
    print("Camera controls")
    print()
    if not controls:
        print("  Control information is unavailable on this system.")
        return

    order = [
        "auto_exposure",
        "exposure_time_absolute",
        "exposure_dynamic_framerate",
        "gain",
        "white_balance_automatic",
        "white_balance_temperature",
    ]
    names = [n for n in order if n in controls] + sorted(n for n in controls if n not in order)
    for ctrl_name in names:
        info = controls[ctrl_name]
        if not isinstance(info, dict):
            continue
        label = _pretty_control_name(ctrl_name)
        parts: list[str] = []
        if ctrl_name == "exposure_time_absolute":
            for field in ("min", "max", "step", "default", "value"):
                if field in info:
                    parts.append(f"{field}={_display_number(float(info[field]) * 0.1)} ms")
        else:
            for field in ("min", "max", "step", "default", "value"):
                if field in info:
                    parts.append(f"{field}={_menu_value_text(info, field)}")
        flags = info.get("flags")
        if isinstance(flags, list) and flags:
            parts.append("flags=" + ",".join(str(v) for v in flags))
        print(f"  {label} ({ctrl_name})")
        print("    " + ("  ".join(parts) if parts else str(info.get("type") or "available")))


def _print_rpi_controls(camera: dict[str, Any], controls: dict[str, Any]) -> None:
    key = str(camera.get("key") or "?")
    name = str(camera.get("name") or key)
    print(f"{name}\nModel: {key}\n")
    print("Camera controls")
    print()
    if not controls:
        print("  Control information is unavailable.")
        return

    for name in sorted(controls):
        value = controls[name]
        if isinstance(value, (tuple, list)) and len(value) >= 2:
            minimum = value[0]
            maximum = value[1]
            default = value[2] if len(value) >= 3 else None
            if name == "ExposureTime":
                try:
                    minimum = float(minimum) / 1000.0
                    maximum = float(maximum) / 1000.0
                    default = float(default) / 1000.0 if default is not None else None
                    print(
                        f"  {name}: min={_display_number(minimum)} ms  "
                        f"max={_display_number(maximum)} ms  default={_display_number(default)} ms"
                    )
                    continue
                except (TypeError, ValueError):
                    pass
            print(
                f"  {name}: min={_display_number(minimum)}  max={_display_number(maximum)}  "
                f"default={_display_number(default)}"
            )
        else:
            print(f"  {name}: {value}")


def _run_listing(args: argparse.Namespace) -> int:
    discovered, discovery_error = _discover_cameras(args.camera_type)
    if discovery_error and not discovered:
        raise CameraConfigError(f"hardware discovery unavailable: {discovery_error}")

    if args.list_cameras:
        _print_camera_list(args.camera_type, discovered)
        return 0

    camera = _select_detected_camera(args.camera_type, discovered, args.hardware_key)
    backend = _load_backend(args.camera_type)

    if args.list_modes:
        modes = backend.get_modes(camera)
        if args.camera_type == "usb":
            _print_usb_modes(camera, modes)
        else:
            _print_rpi_modes(camera, modes)
        return 0

    if args.list_controls:
        controls = backend.get_controls(camera)
        if args.camera_type == "usb":
            _print_usb_controls(camera, controls)
        else:
            _print_rpi_controls(camera, controls)
        return 0

    raise CameraConfigError("no listing action selected")


def _run_promote(args: argparse.Namespace) -> int:
    source = Path(args.promote).expanduser()
    if not source.is_file():
        raise FileNotFoundError(source)

    # Explicit source may contain a session; load/validate it as a normal file.
    from camera_common import load_config

    data = load_config(source, args.camera_type, resolved=False)
    clean = promote_config(data, args.camera_type, tool=TOOL_NAME)
    target = Path.cwd() / filename_for_type(args.camera_type)
    exists = target.exists()

    if exists and not args.force:
        if sys.stdin.isatty():
            if not input_yes_no(f"Overwrite {target.name}", default=False):
                if not args.silent:
                    print("Not written.")
                return 0
        else:
            raise CameraConfigError(
                f"{target} already exists; use -f/--force for non-interactive overwrite"
            )

    save_config(clean, args.camera_type, target, overwrite=exists, resolved=False)
    if not args.silent:
        print(f"Promoted: {source}")
        print(f"Written:  {target}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = resolve_output_level(parser.parse_args(argv))
    _validate_args(parser, args)
    if args.camera_type == "rpi":
        configure_pi_logging(args.debug)

    try:
        if args.promote is not None:
            return _run_promote(args)
        if args.list_cameras or args.list_modes or args.list_controls:
            return _run_listing(args)

        field_args = _has_field_args(args)
        interactive = args.interactive or not field_args

        data, sources = resolve_config_tree(
            args.camera_type,
            explicit=args.config,
        )

        selected_key = _apply_field_args(data, args) if field_args else None

        discovered: list[dict[str, Any]] = []
        discovery_error: str | None = None
        if interactive:
            discovered, discovery_error = _discover_cameras(args.camera_type)

        if interactive and not args.silent:
            print(f"{TOOL_NAME} {VERSION} | {args.camera_type}")
            print("No camera stream is opened by this program.")
            if discovery_error:
                print(f"Hardware discovery unavailable: {discovery_error}")

        if interactive:
            if field_args:
                if selected_key is None and args.hardware_key is not None:
                    selected_key = normalize_hardware_key(args.camera_type, args.hardware_key)
                _interactive_missing_for_explicit(data, args.camera_type, selected_key, discovered)
            else:
                _interactive_general(data)
                selected_key = _interactive_camera(
                    data, args.camera_type, args.hardware_key, discovered
                )
        elif selected_key is not None:
            effective_camera(data, args.camera_type, selected_key, require_manual_values=True)

        validate_config(data, args.camera_type, resolved=False)

        from datetime import datetime
        commit_time = datetime.now().astimezone()
        stem = new_stem(commit_time)
        target = Path.cwd() / timestamped_filename(args.camera_type, stem)
        snapshot = committed_config(
            data, args.camera_type, tool=TOOL_NAME, now=commit_time
        )

        if not args.silent:
            if args.verbose:
                _print_config(snapshot, target, args.camera_type, sources)
            else:
                print(f"{TOOL_NAME} {VERSION} | {args.camera_type} | {selected_key or 'camera defaults'}")
                print(f"Configuration target: {target}")

        if interactive and not args.force:
            if not input_yes_no("Commit configuration", default=False):
                if not args.silent:
                    print("Not written.")
                return 0

        save_config(
            snapshot,
            args.camera_type,
            target,
            overwrite=args.force and target.exists(),
            resolved=False,
        )
        if not args.silent:
            print(f"Written: {target}")
        return 0

    except (CameraConfigError, FileNotFoundError, FileExistsError, KeyError) as exc:
        print(f"{TOOL_NAME}: error: {exc}", file=sys.stderr)
        if args.debug:
            traceback.print_exc()
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
