"""USB-only bootstrap data reused from imported camera_tests_10; no backends."""
from copy import deepcopy
from typing import Any

DEFAULT_EXPOSURE_MS = 20.0

DEFAULT_IMAGE_FORMAT = "jpg"

DEFAULT_JPEG_QUALITY = 90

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

CAPTURE_DEFAULTS = {
    "artist": "",
    "preview": {"enabled": True, "fullscreen": False, "text": True},
    "still": {"datetime_dir": False, "name": "", "prefix": "", "digits": 4, "start": 1, "metadata_mode": "json"},
}

TRANSFORM_DEFAULTS = {"rotate": 0, "grayscale": False, "inverse": False}

def get_camera_defaults(camera_type, hardware_key):
    if camera_type != 'usb':raise ValueError('direct still bootstrap supports USB only')
    return deepcopy(USB_DEFAULTS.get(hardware_key.lower(),{}))
