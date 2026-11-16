"""Read validated geometry exactly; never invoke legacy resolve_roi/grow."""
from copy import deepcopy
from camera_shared.roi_common import validate_roi
from capture_common.values import ConfigError


def bounds(data, width, height):
    if data is None:
        return None
    validate_roi(data)
    if (data["image"]["width"], data["image"]["height"]) != (width, height):
        raise ConfigError("ROI source resolution differs from capture; create a matching ROI or disable it")
    a = data["roi"]["absolute"]
    return a["x0"], a["y0"], a["width"], a["height"]
