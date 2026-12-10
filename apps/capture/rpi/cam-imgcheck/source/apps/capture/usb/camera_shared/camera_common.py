#!/usr/bin/env python3
"""Common helpers for usbcam.json and rpicam.json.

The module is intentionally independent of OpenCV, NumPy, Picamera2, V4L2,
and command-line user interfaces.  It handles configuration structure,
validation, directory inheritance, effective settings, deterministic snapshot
metadata, and atomic persistence.

Baseline inheritance
--------------------
Only the undated names ``usbcam.json`` and ``rpicam.json`` participate in
automatic directory inheritance.  Search scope is the working directory and all its ancestors.  Files are merged from farthest to nearest, so the
nearest value wins.  Timestamped files are never inherited automatically.

``session`` and ``config_meta`` are document metadata, not camera settings.
They are ignored while baseline files are merged.  This means a timestamped
snapshot can be copied/renamed directly to an undated baseline without a
manual cleanup step; an old session block will not leak into the next run.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import json
import math
import os
from pathlib import Path
import re
import tempfile
from typing import Any


_COMMON_VERSION = "0.5.0"
SCHEMA_VERSION = "2.0"
CAMERA_TYPES = ("usb", "rpi")
CAMERA_FILENAMES = {
    "usb": "usbcam.json",
    "rpi": "rpicam.json",
}
_SEARCH_PARENT_LEVELS = 2
_USB_KEY_RE = re.compile(r"^[0-9a-fA-F]{4}:[0-9a-fA-F]{4}$")
_RPI_KEY_RE = re.compile(r"^[A-Za-z0-9._+\-]+$")
_STEM_RE = re.compile(r"^\d{8}-\d{6}(?:_\d{1,6})?$")

DEFAULT_EXPOSURE_MS = 20.0
DEFAULT_IMAGE_FORMAT = "jpg"
DEFAULT_JPEG_QUALITY = 90


class CameraConfigError(ValueError):
    """Raised when camera configuration data or operations are invalid."""


def get_version() -> str:
    return _COMMON_VERSION


def filename_for_type(camera_type: str) -> str:
    camera_type = _validate_camera_type(camera_type)
    return CAMERA_FILENAMES[camera_type]


def new_stem(now: datetime | None = None) -> str:
    """Return one local commit stem in YYYYMMDD-HHMMSS form.

    Capture workflows should call this exactly once and reuse the returned stem
    for camera, ROI, run-log, and other session files.
    """

    moment = now if now is not None else datetime.now().astimezone()
    return moment.strftime("%Y%m%d-%H%M%S")


def validate_stem(stem: str) -> str:
    if not isinstance(stem, str) or not _STEM_RE.fullmatch(stem):
        raise CameraConfigError("stem must use YYYYMMDD-HHMMSS or YYYYMMDD-HHMMSS_NUMBER")
    return stem


def timestamped_filename(camera_type: str, stem: str) -> str:
    camera_type = _validate_camera_type(camera_type)
    stem = validate_stem(stem)
    base = Path(filename_for_type(camera_type)).stem
    return f"{base}-{stem}.json"


def normalize_hardware_key(camera_type: str, key: str) -> str:
    """Return the canonical hardware key for one camera backend."""

    camera_type = _validate_camera_type(camera_type)
    if not isinstance(key, str) or not key.strip():
        raise CameraConfigError("hardware key must be a non-empty string")

    key = key.strip()
    if camera_type == "usb":
        if not _USB_KEY_RE.fullmatch(key):
            raise CameraConfigError(
                "USB hardware key must be VID:PID using four hexadecimal digits "
                "for each part, for example 32e4:5234"
            )
        return key.lower()

    if not _RPI_KEY_RE.fullmatch(key):
        raise CameraConfigError(
            "RPi hardware key must be a Picamera2/libcamera model name, "
            "for example imx708"
        )
    return key.lower()


def create_config(
    camera_type: str,
    *,
    general: dict[str, Any] | None = None,
    defaults: dict[str, Any] | None = None,
    cameras: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a minimal configuration tree without document metadata."""

    camera_type = _validate_camera_type(camera_type)
    data: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "general": deepcopy(general) if general is not None else {},
        "defaults": (
            deepcopy(defaults)
            if defaults is not None
            else {
                "exposure": {"auto": True, "ev": 0.0},
                "white_balance": {"auto": True},
                "image": {
                    "format": DEFAULT_IMAGE_FORMAT,
                    "quality": DEFAULT_JPEG_QUALITY,
                },
            }
        ),
        "cameras": deepcopy(cameras) if cameras is not None else {},
    }
    validate_config(data, camera_type, resolved=False)
    return data


def load_config(
    path: str | os.PathLike[str],
    camera_type: str,
    *,
    resolved: bool = False,
) -> dict[str, Any]:
    """Read, validate and return one camera configuration dictionary."""

    camera_type = _validate_camera_type(camera_type)
    config_path = Path(path).expanduser()
    try:
        with config_path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        raise
    except json.JSONDecodeError as exc:
        raise CameraConfigError(
            f"invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}"
        ) from exc
    except OSError as exc:
        raise CameraConfigError(f"unable to read camera configuration: {exc}") from exc

    validate_config(data, camera_type, resolved=resolved)
    return data


def save_config(
    data: dict[str, Any],
    camera_type: str,
    path: str | os.PathLike[str] | None = None,
    *,
    overwrite: bool = False,
    resolved: bool = False,
) -> Path:
    """Validate and atomically write camera configuration as JSON."""

    camera_type = _validate_camera_type(camera_type)
    if not isinstance(overwrite, bool):
        raise CameraConfigError("overwrite must be boolean")

    validate_config(data, camera_type, resolved=resolved)
    config_path = Path(path or filename_for_type(camera_type)).expanduser()

    if config_path.exists() and not overwrite:
        raise FileExistsError(config_path)

    parent = config_path.parent
    if not parent.exists():
        raise CameraConfigError("destination directory does not exist")
    if not parent.is_dir():
        raise CameraConfigError("destination parent is not a directory")

    temp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=parent,
            prefix=f".{config_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temp_name = handle.name
            json.dump(data, handle, indent=2, ensure_ascii=False)
            handle.write("\n")

        if config_path.exists() and not overwrite:
            raise FileExistsError(config_path)

        os.replace(temp_name, config_path)
        temp_name = None
    except (OSError, FileExistsError):
        if temp_name is not None:
            try:
                Path(temp_name).unlink(missing_ok=True)
            except OSError:
                pass
        raise

    return config_path


def find_config_files(
    camera_type: str,
    *,
    start: str | os.PathLike[str] | None = None,
) -> list[Path]:
    """Return inherited baseline files from farthest to nearest.

    Only the exact undated baseline filename is considered.  Timestamped
    snapshots are deliberately ignored.
    """

    camera_type = _validate_camera_type(camera_type)
    current = Path(start).expanduser() if start is not None else Path.cwd()
    if not current.exists():
        raise FileNotFoundError(current)
    if not current.is_dir():
        raise CameraConfigError("camera configuration search start must be a directory")

    directories = [current]
    while True:
        parent = directories[-1].parent
        if parent == directories[-1]:
            break
        directories.append(parent)

    filename = filename_for_type(camera_type)
    found = [directory / filename for directory in reversed(directories)]
    return [path for path in found if path.is_file()]


def find_config_file(
    camera_type: str,
    path: str | os.PathLike[str] | None = None,
    *,
    start: str | os.PathLike[str] | None = None,
) -> Path | None:
    """Return an explicit file or the nearest inherited baseline."""

    camera_type = _validate_camera_type(camera_type)
    if path is not None:
        explicit = Path(path).expanduser()
        if not explicit.exists():
            raise FileNotFoundError(explicit)
        if not explicit.is_file():
            raise CameraConfigError("explicit camera configuration path is not a file")
        return explicit

    files = find_config_files(camera_type, start=start)
    return files[-1] if files else None


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge dictionaries without mutating either input."""

    if not isinstance(base, dict) or not isinstance(override, dict):
        raise CameraConfigError("deep_merge inputs must be dictionaries")

    result = deepcopy(base)
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            nested_base = deepcopy(result[key])
            # Manual WB methods are alternatives.  A nearer config that
            # explicitly supplies one method replaces the other method while
            # still allowing auto-only overrides to preserve dormant values.
            if key == "white_balance":
                if "ct_k" in value:
                    nested_base.pop("rgain", None)
                    nested_base.pop("bgain", None)
                    nested_base.pop("manual_mode", None)
                elif "rgain" in value or "bgain" in value:
                    nested_base.pop("ct_k", None)
                    nested_base.pop("manual_mode", None)
            result[key] = deep_merge(nested_base, value)
        else:
            result[key] = deepcopy(value)
    # ROI is an indivisible document, and disable is an inheritance barrier.
    if "roi" in override:
        result["roi"] = deepcopy(override["roi"])
    if result.get("use_roi") is False:
        result.pop("roi", None)
    if isinstance(result.get("geometry"), dict) and "rotation" in result["geometry"]:
        result.setdefault("transforms", {}).setdefault("rotate", result["geometry"]["rotation"])
    if isinstance(override.get("geometry"), dict) and "rotation" in override["geometry"] and "rotate" not in override.get("transforms", {}):
        result.setdefault("transforms", {})["rotate"] = override["geometry"]["rotation"]
    return result


def settings_payload(data: dict[str, Any]) -> dict[str, Any]:
    """Return only inheritable configuration fields.

    ``session`` and ``config_meta`` are intentionally excluded.
    """

    return {
        "schema_version": SCHEMA_VERSION,
        "general": deepcopy(data.get("general", {})),
        "defaults": deep_merge({}, data.get("defaults", {})),
        "cameras": {key: deep_merge({}, value) for key, value in data.get("cameras", {}).items()},
        "capture": deepcopy(data.get("capture", {})),
    }


def resolve_config_tree(
    camera_type: str,
    *,
    start: str | os.PathLike[str] | None = None,
    explicit: str | os.PathLike[str] | None = None,
) -> tuple[dict[str, Any], list[Path]]:
    """Resolve inherited baselines into one standalone configuration tree.

    With ``explicit`` only that file is used as the base.  Otherwise undated
    baselines are merged from the farthest ancestor to the working directory.
    Document metadata from source files does not participate in inheritance.
    """

    camera_type = _validate_camera_type(camera_type)
    result = create_config(camera_type)

    if explicit is not None:
        path = find_config_file(camera_type, explicit)
        assert path is not None
        paths = [path]
    else:
        paths = find_config_files(camera_type, start=start)

    for path in paths:
        loaded = load_config(path, camera_type, resolved=False)
        result = deep_merge(result, settings_payload(loaded))

    validate_config(result, camera_type, resolved=False)
    return result, paths


def effective_camera(
    data: dict[str, Any],
    camera_type: str,
    hardware_key: str,
    *,
    require_manual_values: bool = True,
) -> dict[str, Any]:
    """Return defaults merged with one hardware-specific camera entry."""

    camera_type = _validate_camera_type(camera_type)
    validate_config(data, camera_type, resolved=False)
    key = normalize_hardware_key(camera_type, hardware_key)

    cameras = data["cameras"]
    if key not in cameras:
        raise KeyError(key)

    effective = deep_merge(data["defaults"], cameras[key])
    _validate_settings(
        effective,
        camera_type,
        context=f"effective.{key}",
        camera_entry=True,
        resolved=require_manual_values,
    )
    return effective


def effective_config(
    data: dict[str, Any],
    camera_type: str,
    hardware_key: str,
) -> dict[str, Any]:
    """Return general settings and fully effective settings for one camera."""

    camera = effective_camera(data, camera_type, hardware_key)
    return {
        "general": deepcopy(data["general"]),
        "camera": camera,
    }


def make_config_meta(tool: str, now: datetime | None = None) -> dict[str, str]:
    if not isinstance(tool, str) or not tool.strip():
        raise CameraConfigError("tool must be a non-empty string")
    moment = now if now is not None else datetime.now().astimezone()
    if moment.tzinfo is None:
        moment = moment.astimezone()
    return {
        "created_at": moment.isoformat(timespec="seconds"),
        "tool": tool.strip(),
    }


def make_session(
    camera_type: str,
    hardware_key: str,
    stem: str,
    *,
    remark: str | None = None,
) -> dict[str, Any]:
    key = normalize_hardware_key(camera_type, hardware_key)
    stem = validate_stem(stem)
    session: dict[str, Any] = {"stem": stem, "camera": key}
    if remark is not None and remark.strip():
        session["remark"] = remark.strip()
    return session


def committed_config(
    data: dict[str, Any],
    camera_type: str,
    *,
    tool: str,
    stem: str | None = None,
    hardware_key: str | None = None,
    remark: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Return a standalone snapshot with fresh metadata.

    If ``hardware_key`` is supplied, a fresh session block is added.  If it is
    omitted (for example in camera-config.py), no session block is written.
    """

    camera_type = _validate_camera_type(camera_type)
    payload = settings_payload(data)
    out: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "config_meta": make_config_meta(tool, now=now),
    }
    if hardware_key is not None:
        if stem is None:
            raise CameraConfigError("stem is required when session metadata is written")
        # Validate that the selected camera can actually resolve manual values.
        effective_camera(payload, camera_type, hardware_key, require_manual_values=True)
        out["session"] = make_session(
            camera_type,
            hardware_key,
            stem,
            remark=remark,
        )
    out["general"] = payload["general"]
    out["defaults"] = payload["defaults"]
    out["cameras"] = payload["cameras"]
    out["capture"] = payload["capture"]
    validate_config(out, camera_type, resolved=False)
    return out


def promote_config(
    data: dict[str, Any],
    camera_type: str,
    *,
    tool: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Return a clean undated baseline from a snapshot.

    Session metadata is removed.  Any old config_meta block is discarded and a
    new provenance block is generated for the promotion event.
    """

    camera_type = _validate_camera_type(camera_type)
    payload = settings_payload(data)
    out = {
        "schema_version": SCHEMA_VERSION,
        "config_meta": make_config_meta(tool, now=now),
        "general": payload["general"],
        "defaults": payload["defaults"],
        "cameras": payload["cameras"],
        "capture": payload["capture"],
    }
    validate_config(out, camera_type, resolved=False)
    return out


def validate_config(data: Any, camera_type: str, *, resolved: bool = False) -> None:
    camera_type = _validate_camera_type(camera_type)
    if not isinstance(data, dict):
        raise CameraConfigError("camera configuration must be a dictionary")
    if not isinstance(resolved, bool):
        raise CameraConfigError("resolved must be boolean")

    allowed_top = {
        "schema_version",
        "config_meta",
        "session",
        "general",
        "defaults",
        "cameras", "capture",
    }
    _reject_unknown(data, allowed_top, "top level")

    schema_version = data.get("schema_version")
    if schema_version not in ("1.0", SCHEMA_VERSION):
        raise CameraConfigError(
            f"unsupported schema_version {schema_version!r}; expected {SCHEMA_VERSION!r}"
        )

    if "capture" in data:
        _validate_capture(data["capture"])
    if "config_meta" in data:
        _validate_config_meta(data["config_meta"])
    if "session" in data:
        _validate_session(data["session"], camera_type)

    general = _require_dict(data, "general")
    _validate_general(general)

    defaults = _require_dict(data, "defaults")
    _validate_settings(
        defaults,
        camera_type,
        context="defaults",
        camera_entry=False,
        resolved=False,
    )

    cameras = _require_dict(data, "cameras")
    normalized_keys: set[str] = set()
    for key, value in cameras.items():
        canonical = normalize_hardware_key(camera_type, key)
        if canonical != key:
            raise CameraConfigError(
                f"hardware key {key!r} is not canonical; use {canonical!r}"
            )
        if canonical in normalized_keys:
            raise CameraConfigError(f"duplicate hardware key: {canonical}")
        normalized_keys.add(canonical)
        if not isinstance(value, dict):
            raise CameraConfigError(f"cameras.{key} must be a dictionary")
        _validate_settings(
            value,
            camera_type,
            context=f"cameras.{key}",
            camera_entry=True,
            resolved=False,
        )

        if resolved:
            effective = deep_merge(defaults, value)
            _validate_settings(
                effective,
                camera_type,
                context=f"effective.{key}",
                camera_entry=True,
                resolved=True,
            )


def _validate_camera_type(camera_type: str) -> str:
    if camera_type not in CAMERA_TYPES:
        allowed = ", ".join(CAMERA_TYPES)
        raise CameraConfigError(f"camera type must be one of: {allowed}")
    return camera_type


def _validate_config_meta(value: Any) -> None:
    if not isinstance(value, dict):
        raise CameraConfigError("config_meta must be a dictionary")
    _reject_unknown(value, {"created_at", "tool", "tool_version", "sources", "overrides", "path_style"}, "config_meta")
    created = value.get("created_at")
    tool = value.get("tool")
    if not isinstance(created, str) or not created.strip():
        raise CameraConfigError("config_meta.created_at must be a non-empty string")
    try:
        parsed = datetime.fromisoformat(created.replace("Z", "+00:00"))
    except ValueError as exc:
        raise CameraConfigError("config_meta.created_at must be ISO 8601") from exc
    if parsed.tzinfo is None:
        raise CameraConfigError("config_meta.created_at must include a timezone")
    if not isinstance(tool, str) or not tool.strip():
        raise CameraConfigError("config_meta.tool must be a non-empty string")
    if "tool_version" in value:
        version = value["tool_version"]
        if not isinstance(version, str) or not version.strip():
            raise CameraConfigError("config_meta.tool_version must be a non-empty string")


def _validate_session(value: Any, camera_type: str) -> None:
    if not isinstance(value, dict):
        raise CameraConfigError("session must be a dictionary")
    _reject_unknown(value, {"stem", "camera", "remark", "id", "serial", "started_at", "ready_at", "capture", "readback", "applied_roi", "options"}, "session")
    validate_stem(value.get("stem"))
    normalize_hardware_key(camera_type, value.get("camera"))
    if "remark" in value and not isinstance(value["remark"], str):
        raise CameraConfigError("session.remark must be a string")


def _validate_general(general: dict[str, Any]) -> None:
    allowed = {"output_dir"}
    _reject_unknown(general, allowed, "general")
    if "output_dir" in general:
        value = general["output_dir"]
        if not isinstance(value, str) or not value.strip():
            raise CameraConfigError("general.output_dir must be a non-empty string")


def _validate_settings(
    settings: dict[str, Any],
    camera_type: str,
    *,
    context: str,
    camera_entry: bool,
    resolved: bool,
) -> None:
    allowed = {"exposure", "white_balance", "geometry", "image", "transforms", "stream", "use_roi", "roi"}
    if camera_entry:
        allowed |= {"name", "resolution"}
    _reject_unknown(settings, allowed, context)

    if camera_entry:
        if "name" in settings:
            name = settings["name"]
            if not isinstance(name, str) or not name.strip():
                raise CameraConfigError(f"{context}.name must be a non-empty string")
        elif resolved:
            raise CameraConfigError(f"{context}.name is required")

        if "resolution" in settings:
            _validate_resolution(settings["resolution"], f"{context}.resolution")

    if "transforms" in settings:
        t = settings["transforms"]
        if not isinstance(t, dict):
            raise CameraConfigError(f"{context}.transforms must be a dictionary")
        _reject_unknown(t, {"rotate", "grayscale", "inverse"}, context + ".transforms")
        if "rotate" in t and (type(t["rotate"]) is not int or t["rotate"] not in (0, 90, 180, 270)):
            raise CameraConfigError("rotate must be 0, 90, 180 or 270")
        for flag in ("grayscale", "inverse"):
            if flag in t and type(t[flag]) is not bool:
                raise CameraConfigError(f"{flag} must be boolean")
    if "stream" in settings:
        stream = settings["stream"]
        if not isinstance(stream, dict):
            raise CameraConfigError("stream must be a dictionary")
        _reject_unknown(stream, {"fourcc", "fps"}, context + ".stream")
        if "fourcc" in stream and (not isinstance(stream["fourcc"], str) or len(stream["fourcc"]) != 4):
            raise CameraConfigError("stream.fourcc must contain four characters")
        if "fps" in stream and _require_number("stream.fps", stream["fps"]) <= 0:
            raise CameraConfigError("stream.fps must be positive")
    if "use_roi" in settings and type(settings["use_roi"]) is not bool:
        raise CameraConfigError("use_roi must be boolean")
    if "roi" in settings:
        from camera_shared.roi_common import validate_roi
        validate_roi(settings["roi"])
    if "exposure" in settings:
        _validate_exposure(
            settings["exposure"],
            camera_type,
            f"{context}.exposure",
            resolved=resolved,
        )
    if "white_balance" in settings:
        _validate_white_balance(
            settings["white_balance"],
            camera_type,
            f"{context}.white_balance",
            resolved=resolved,
        )
    if "geometry" in settings:
        _validate_geometry(settings["geometry"], f"{context}.geometry")
    if "image" in settings:
        _validate_image(settings["image"], f"{context}.image")


def _validate_resolution(value: Any, context: str) -> None:
    if not isinstance(value, dict):
        raise CameraConfigError(f"{context} must be a dictionary")
    _reject_unknown(value, {"width", "height"}, context)
    _require_positive_int(f"{context}.width", value.get("width"))
    _require_positive_int(f"{context}.height", value.get("height"))


def _validate_exposure(
    value: Any,
    camera_type: str,
    context: str,
    *,
    resolved: bool,
) -> None:
    if not isinstance(value, dict):
        raise CameraConfigError(f"{context} must be a dictionary")

    allowed = {"auto", "exposure_ms", "ev"}
    gain_key = "gain" if camera_type == "usb" else "analogue_gain"
    allowed.add(gain_key)
    _reject_unknown(value, allowed, context)

    if "auto" in value and not isinstance(value["auto"], bool):
        raise CameraConfigError(f"{context}.auto must be boolean")
    if resolved and "auto" not in value:
        raise CameraConfigError(f"{context}.auto is required")

    if "exposure_ms" in value:
        exposure_ms = _require_number(f"{context}.exposure_ms", value["exposure_ms"])
        if exposure_ms <= 0:
            raise CameraConfigError(f"{context}.exposure_ms must be greater than zero")

    if resolved and value.get("auto") is False and "exposure_ms" not in value:
        raise CameraConfigError(f"{context}.exposure_ms is required when auto=false")

    if "ev" in value:
        _require_number(f"{context}.ev", value["ev"])

    if gain_key in value:
        gain = _require_number(f"{context}.{gain_key}", value[gain_key])
        if camera_type == "usb":
            if gain < 0:
                raise CameraConfigError(f"{context}.gain must be non-negative")
            # UVC/V4L2 gain controls are integer controls.  Accept legacy JSON
            # values such as 1.0 when they are exactly integral, but reject
            # genuinely fractional gain values.
            if not gain.is_integer():
                raise CameraConfigError(f"{context}.gain must be an integer value")
        if camera_type == "rpi" and gain <= 0:
            raise CameraConfigError(f"{context}.analogue_gain must be greater than zero")


def _validate_white_balance(
    value: Any, camera_type: str, context: str, *, resolved: bool
) -> None:
    if not isinstance(value, dict):
        raise CameraConfigError(f"{context} must be a dictionary")

    allowed = {"auto", "manual_mode", "ct_k", "rgain", "bgain"}
    _reject_unknown(value, allowed, context)

    if "auto" in value and not isinstance(value["auto"], bool):
        raise CameraConfigError(f"{context}.auto must be boolean")
    if resolved and "auto" not in value:
        raise CameraConfigError(f"{context}.auto is required")

    method = value.get("manual_mode")
    if method is not None and method not in ("ct", "gains"):
        raise CameraConfigError("manual_mode must be ct or gains")
    if method == "ct" and ("rgain" in value or "bgain" in value):
        raise CameraConfigError("CT mode cannot contain gain values")
    if method == "gains" and "ct_k" in value:
        raise CameraConfigError("gains mode cannot contain ct_k")
    if "ct_k" in value:
        if camera_type == "rpi":
            raise CameraConfigError(f"{context}.ct_k is not valid for rpi; use rgain/bgain")
        _require_positive_int(f"{context}.ct_k", value["ct_k"])

    has_r = "rgain" in value
    has_b = "bgain" in value
    if has_r != has_b:
        raise CameraConfigError(f"{context}.rgain and {context}.bgain must be supplied together")
    if has_r:
        rgain = _require_number(f"{context}.rgain", value["rgain"])
        bgain = _require_number(f"{context}.bgain", value["bgain"])
        if rgain <= 0 or bgain <= 0:
            raise CameraConfigError(f"{context} gains must be greater than zero")

    if resolved and value.get("auto") is False:
        has_ct = "ct_k" in value
        if not has_ct and not has_r:
            raise CameraConfigError(
                f"{context} needs ct_k or rgain+bgain when auto=false"
            )
        if has_ct and has_r:
            raise CameraConfigError(
                f"{context} must use either ct_k or rgain+bgain when auto=false"
            )


def _validate_geometry(value: Any, context: str) -> None:
    if not isinstance(value, dict):
        raise CameraConfigError(f"{context} must be a dictionary")
    _reject_unknown(value, {"rotation", "hflip", "vflip"}, context)

    if "rotation" in value:
        rotation = value["rotation"]
        if isinstance(rotation, bool) or not isinstance(rotation, int):
            raise CameraConfigError(f"{context}.rotation must be an integer")
        if rotation not in (0, 90, 180, 270):
            raise CameraConfigError(f"{context}.rotation must be one of 0, 90, 180, 270")

    for key in ("hflip", "vflip"):
        if key in value and not isinstance(value[key], bool):
            raise CameraConfigError(f"{context}.{key} must be boolean")


def _validate_image(value: Any, context: str) -> None:
    if not isinstance(value, dict):
        raise CameraConfigError(f"{context} must be a dictionary")
    _reject_unknown(value, {"format", "quality"}, context)

    if "format" in value:
        fmt = value["format"]
        if not isinstance(fmt, str) or fmt.lower() not in {"jpg", "png"}:
            raise CameraConfigError(f"{context}.format must be 'jpg' or 'png'")
        if fmt != fmt.lower():
            raise CameraConfigError(f"{context}.format must be lowercase")
    if "quality" in value:
        quality = value["quality"]
        if isinstance(quality, bool) or not isinstance(quality, int):
            raise CameraConfigError(f"{context}.quality must be an integer")
        if not 1 <= quality <= 100:
            raise CameraConfigError(f"{context}.quality must be in range 1...100")


def _reject_unknown(container: dict[str, Any], allowed: set[str], context: str) -> None:
    unknown = set(container) - allowed
    if unknown:
        names = ", ".join(sorted(unknown))
        raise CameraConfigError(f"unknown field(s) in {context}: {names}")


def _require_dict(container: dict[str, Any], key: str) -> dict[str, Any]:
    value = container.get(key)
    if not isinstance(value, dict):
        raise CameraConfigError(f"{key} must be a dictionary")
    return value


def _require_positive_int(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise CameraConfigError(f"{name} must be a positive integer")
    return value


def _require_number(name: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CameraConfigError(f"{name} must be numeric")
    result = float(value)
    if not math.isfinite(result):
        raise CameraConfigError(f"{name} must be finite")
    return result


def _validate_capture(value: Any) -> None:
    if not isinstance(value, dict):
        raise CameraConfigError("capture must be a dictionary")
    _reject_unknown(value, {"artist", "copyright", "legacy_copyright", "preview", "still", "timelapse", "video"}, "capture")
    for field in ("artist", "copyright"):
        if field in value and not isinstance(value[field], str):
            raise CameraConfigError(f"capture.{field} must be a string")
    if "legacy_copyright" in value and type(value["legacy_copyright"]) is not bool:
        raise CameraConfigError("capture.legacy_copyright must be boolean")
    if "preview" in value:
        preview = value["preview"]
        if not isinstance(preview, dict):
            raise CameraConfigError("capture.preview must be a dictionary")
        _reject_unknown(preview, {"enabled", "fullscreen", "text"}, "capture.preview")
        if any(type(v) is not bool for v in preview.values()):
            raise CameraConfigError("preview flags must be boolean")
    for kind in ("still", "timelapse", "video"):
        if kind in value and not isinstance(value[kind], dict):
            raise CameraConfigError(f"capture.{kind} must be a dictionary")
    still = value.get("still", {})
    _reject_unknown(still, {"datetime_dir", "name", "prefix", "digits", "start", "metadata_mode"}, "capture.still")
    if "datetime_dir" in still and type(still["datetime_dir"]) is not bool:
        raise CameraConfigError("datetime_dir must be boolean")
    for key in ("name", "prefix"):
        if key in still:
            validate_filename_part(still[key], key)
    if still.get("metadata_mode", "json") not in ("json", "csv"):
        raise CameraConfigError("metadata_mode must be json or csv")
    digits = still.get("digits", 6)
    if type(digits) is not int or not 1 <= digits <= 6:
        raise CameraConfigError("digits must be an integer in 1..6")
    if "start" in still and (type(still["start"]) is not int or not 0 <= still["start"] < 10 ** digits):
        raise CameraConfigError("start is outside the selected number range")


def validate_filename_part(value: str, name: str = "name") -> str:
    if not isinstance(value, str) or value in (".", "..") or any(c in value for c in '/\\\x00\n\r'):
        raise CameraConfigError(f"{name} must be a filename component, not a path")
    return value
