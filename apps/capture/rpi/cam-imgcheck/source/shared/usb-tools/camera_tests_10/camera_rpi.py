#!/usr/bin/env python3
"""Raspberry Pi camera discovery and static capability helpers.

Picamera2 is imported lazily inside functions.  Importing this module is safe on
ordinary Ubuntu/Windows machines where Picamera2 is not installed.
"""

from __future__ import annotations

from typing import Any


class RPiBackendUnavailable(RuntimeError):
    pass


def _picamera2_class():
    try:
        from picamera2 import Picamera2
    except ImportError as exc:
        raise RPiBackendUnavailable(
            "Picamera2 is required for Raspberry Pi camera discovery"
        ) from exc
    return Picamera2


def discover_cameras() -> list[dict[str, Any]]:
    """Return Picamera2 global camera information without starting a stream."""

    Picamera2 = _picamera2_class()
    result: list[dict[str, Any]] = []
    for info in Picamera2.global_camera_info():
        if not isinstance(info, dict):
            continue
        model = str(info.get("Model") or "").strip().lower()
        if not model:
            continue
        result.append(
            {
                "key": model,
                "name": model,
                "model": model,
                "num": info.get("Num"),
                "id": info.get("Id"),
                "location": info.get("Location"),
                "rotation": info.get("Rotation"),
            }
        )
    return result


def get_capabilities(camera: dict[str, Any]) -> dict[str, Any]:
    """Best-effort static Picamera2 controls/modes, without starting capture.

    Creating a Picamera2 object may claim the camera temporarily, but this
    function never configures or starts a capture stream.  Failures simply
    return an empty dictionary so deterministic camera_defaults.py values remain
    usable.
    """

    Picamera2 = _picamera2_class()
    camera_num = camera.get("num")
    if camera_num is None:
        return {}
    picam = None
    try:
        picam = Picamera2(int(camera_num))
        controls = getattr(picam, "camera_controls", {}) or {}
        modes = getattr(picam, "sensor_modes", []) or []
        out: dict[str, Any] = {"camera_controls": controls, "sensor_modes": modes}

        # Picamera2 commonly exposes control tuples as (min, max, default).
        analogue = controls.get("AnalogueGain") if isinstance(controls, dict) else None
        if isinstance(analogue, (tuple, list)) and len(analogue) >= 2:
            item: dict[str, Any] = {"min": analogue[0], "max": analogue[1]}
            if len(analogue) >= 3:
                item["default"] = analogue[2]
            out["analogue_gain"] = item

        exposure = controls.get("ExposureTime") if isinstance(controls, dict) else None
        if isinstance(exposure, (tuple, list)) and len(exposure) >= 2:
            item = {"min": exposure[0] / 1000.0, "max": exposure[1] / 1000.0, "unit": "ms"}
            if len(exposure) >= 3:
                item["default"] = exposure[2] / 1000.0
            out["exposure_ms"] = item
        return out
    except Exception:
        return {}
    finally:
        if picam is not None:
            try:
                picam.close()
            except Exception:
                pass


def get_modes(camera: dict[str, Any]) -> list[dict[str, Any]]:
    """Return normalized Picamera2 sensor modes without starting capture."""

    capabilities = get_capabilities(camera)
    modes = capabilities.get("sensor_modes", [])
    if not isinstance(modes, list):
        return []

    normalized: list[dict[str, Any]] = []
    for index, mode in enumerate(modes, start=1):
        if not isinstance(mode, dict):
            continue
        item: dict[str, Any] = {"mode": index}
        size = mode.get("size")
        if isinstance(size, (tuple, list)) and len(size) >= 2:
            item["width"] = int(size[0])
            item["height"] = int(size[1])
        if "bit_depth" in mode:
            item["bit_depth"] = mode.get("bit_depth")
        if "fps" in mode:
            item["fps"] = mode.get("fps")
        if "format" in mode:
            item["pixel_format"] = str(mode.get("format"))
        if "crop_limits" in mode:
            item["crop_limits"] = mode.get("crop_limits")
        if "exposure_limits" in mode:
            item["exposure_limits"] = mode.get("exposure_limits")
        normalized.append(item)
    return normalized


def get_controls(camera: dict[str, Any]) -> dict[str, Any]:
    """Return Picamera2 camera controls without starting capture."""

    capabilities = get_capabilities(camera)
    controls = capabilities.get("camera_controls", {})
    return controls if isinstance(controls, dict) else {}
