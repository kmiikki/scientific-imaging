#!/usr/bin/env python3
"""Deterministic bootstrap defaults for camera-config.py.

This module is deliberately data-only with a tiny lookup API.  Values here are
used to provide sensible Enter-accept defaults in the interactive configuration
workflow when no explicit/inherited value exists.  They are not queried from a
live camera and they are not an automatic runtime dependency of capture tools.

The manual white-balance gains below for the Raspberry Pi base cameras are
provisional neutral placeholders until measured reference values are inserted.
They intentionally avoid pretending that an unknown illumination has a known
colour temperature.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any


DEFAULT_EXPOSURE_MS = 20.0
DEFAULT_IMAGE_FORMAT = "jpg"
DEFAULT_JPEG_QUALITY = 90

# Base Raspberry Pi cameras.  Replace rgain/bgain values with measured values
# as they become available.  Keep gain values numeric; camera-config.py shows
# WB gains with at most two decimals but accepts up to six decimal places.
RPI_DEFAULTS: dict[str, dict[str, Any]] = {
    "imx219": {
        "name": "Raspberry Pi Camera Module v2",
        "resolution": {"width": 3280, "height": 2464},
        "exposure": {
            "exposure_ms": DEFAULT_EXPOSURE_MS,
            "analogue_gain": 1.0,
        },
        "white_balance": {
            "rgain": 1.0,
            "bgain": 1.0,
        },
        "image": {
            "format": DEFAULT_IMAGE_FORMAT,
            "quality": DEFAULT_JPEG_QUALITY,
        },
    },
    "imx477": {
        "name": "Raspberry Pi HQ Camera",
        "resolution": {"width": 4056, "height": 3040},
        "exposure": {
            "exposure_ms": DEFAULT_EXPOSURE_MS,
            "analogue_gain": 1.0,
        },
        "white_balance": {
            "rgain": 1.0,
            "bgain": 1.0,
        },
        "image": {
            "format": DEFAULT_IMAGE_FORMAT,
            "quality": DEFAULT_JPEG_QUALITY,
        },
    },
    "imx708": {
        "name": "Raspberry Pi Camera Module 3",
        "resolution": {"width": 4608, "height": 2592},
        "exposure": {
            "exposure_ms": DEFAULT_EXPOSURE_MS,
            "analogue_gain": 1.0,
        },
        "white_balance": {
            "rgain": 1.0,
            "bgain": 1.0,
        },
        "image": {
            "format": DEFAULT_IMAGE_FORMAT,
            "quality": DEFAULT_JPEG_QUALITY,
        },
    },
}

# Known USB cameras from the current development/test setup.  Manual exposure
# remains the deterministic 20 ms workflow fallback.  Gain values below are the
# V4L2 driver defaults observed for these models.  Runtime V4L2 capability data,
# when available, has priority for min/max/step/default prompts.  WB defaults are
# intentionally omitted here because a live static capability query can provide
# the driver's CT default without pretending it is a calibrated illumination.
USB_DEFAULTS: dict[str, dict[str, Any]] = {
    "32e4:5234": {
        "name": "Global Shutter Camera: Global S",
        "resolution": {"width": 1920, "height": 1200},
        "exposure": {
            "exposure_ms": DEFAULT_EXPOSURE_MS,
            # UVC/V4L2 driver default for the current AR0234 camera.
            "gain": 128,
        },
        "white_balance": {
            # UVC/V4L2 driver CT default; not a calibrated illumination value.
            "ct_k": 4650,
        },
        "image": {
            "format": DEFAULT_IMAGE_FORMAT,
            "quality": DEFAULT_JPEG_QUALITY,
        },
    },
    "046d:082d": {
        "name": "HD Pro Webcam C920",
        "resolution": {"width": 1920, "height": 1080},
        "exposure": {
            "exposure_ms": DEFAULT_EXPOSURE_MS,
            # UVC/V4L2 driver default for Logitech C920.
            "gain": 0,
        },
        "white_balance": {
            # UVC/V4L2 driver CT default; not a calibrated illumination value.
            "ct_k": 4000,
        },
        "image": {
            "format": DEFAULT_IMAGE_FORMAT,
            "quality": DEFAULT_JPEG_QUALITY,
        },
    },
}


def get_camera_defaults(camera_type: str, hardware_key: str) -> dict[str, Any]:
    """Return a deep copy of known defaults for one hardware key."""

    if camera_type == "rpi":
        table = RPI_DEFAULTS
    elif camera_type == "usb":
        table = USB_DEFAULTS
    else:
        raise ValueError("camera_type must be 'usb' or 'rpi'")
    return deepcopy(table.get(hardware_key.lower(), {}))


def known_camera_keys(camera_type: str) -> tuple[str, ...]:
    """Return known hardware keys in deterministic insertion order."""

    if camera_type == "rpi":
        return tuple(RPI_DEFAULTS)
    if camera_type == "usb":
        return tuple(USB_DEFAULTS)
    raise ValueError("camera_type must be 'usb' or 'rpi'")


CAPTURE_DEFAULTS = {
    "artist": "",
    "preview": {"enabled": True, "fullscreen": False, "text": True},
    "still": {"datetime_dir": False, "name": "", "prefix": "", "digits": 4, "start": 1, "metadata_mode": "json"},
}
TRANSFORM_DEFAULTS = {"rotate": 0, "grayscale": False, "inverse": False}
