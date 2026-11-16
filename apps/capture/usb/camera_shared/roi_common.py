#!/usr/bin/env python3
"""Common ROI geometry and roi.json helpers.

The module is intentionally independent of OpenCV, NumPy, Picamera2 and
command-line user interfaces.  Its primary in-memory representation is a
JSON-compatible Python dictionary.

Coordinate convention
---------------------
For an M x N image, valid pixel indices are x=0..M-1 and y=0..N-1.
ROI end coordinates x1 and y1 are inclusive.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import tempfile
from typing import Any


_COMMON_VERSION = "0.2.2"
SCHEMA_VERSION = "1.0"
ROI_FILENAME = "roi.json"
_STEM_RE = re.compile(r"^\d{8}-\d{6}$")
ROI_RECORD_FIELDS = (
    "image",
    "image_width",
    "image_height",
    "x0",
    "x1",
    "y0",
    "y1",
    "width",
    "height",
    "x0_rel",
    "y0_rel",
    "width_rel",
    "height_rel",
    "aspect_ratio",
    "even_dimensions",
    "arbitrary_dimensions",
    "adjustment",
    "adjusted",
)
_SEARCH_PARENT_LEVELS = 2
_ADJUSTMENT_MODES = {"grow", "shrink", "none"}


class ROIError(ValueError):
    """Raised when ROI data or ROI operations are invalid."""


def get_version() -> str:
    """Return the roi_common module version."""

    return _COMMON_VERSION


def timestamped_roi_filename(stem: str) -> str:
    """Return roi-YYYYMMDD-HHMMSS.json for a shared capture commit stem."""

    if not isinstance(stem, str) or not _STEM_RE.fullmatch(stem):
        raise ROIError("stem must use YYYYMMDD-HHMMSS")
    return f"roi-{stem}.json"


def roi_to_record(data: dict[str, Any], image: str) -> dict[str, Any]:
    """Return a flat ROI record suitable for batch CSV manifests.

    ``image`` is supplied by the caller so that each batch tool can apply its
    own privacy-conscious path policy relative to the manifest location.
    """

    if not isinstance(image, str) or not image.strip():
        raise ROIError("image must be a non-empty string")

    _validate_data(data)

    image_data = data["image"]
    absolute = data["roi"]["absolute"]
    relative = data["roi"]["relative"]
    geometry = data["geometry"]
    selection = data["selection"]

    return {
        "image": image,
        "image_width": image_data["width"],
        "image_height": image_data["height"],
        "x0": absolute["x0"],
        "x1": absolute["x1"],
        "y0": absolute["y0"],
        "y1": absolute["y1"],
        "width": absolute["width"],
        "height": absolute["height"],
        "x0_rel": relative["x0"],
        "y0_rel": relative["y0"],
        "width_rel": relative["width"],
        "height_rel": relative["height"],
        "aspect_ratio": geometry["aspect_ratio"],
        "even_dimensions": geometry["even_dimensions"],
        "arbitrary_dimensions": geometry["arbitrary_dimensions"],
        "adjustment": selection["adjustment"],
        "adjusted": selection["adjusted"],
    }


def create_roi(
    image_width: int,
    image_height: int,
    x0: int,
    y0: int,
    roi_width: int,
    roi_height: int,
    *,
    name: str | None = None,
    arbitrary_dimensions: bool = False,
    adjustment: str = "grow",
    selection: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create, validate and return a complete JSON-compatible ROI dictionary.

    ``x0`` and ``y0`` identify the first ROI pixel.  ``roi_width`` and
    ``roi_height`` are pixel counts.  ``x1`` and ``y1`` are derived as
    inclusive end coordinates.

    By default ROI width and height must be even.  Odd dimensions are adjusted
    using ``adjustment='grow'`` or ``adjustment='shrink'``.  Set
    ``arbitrary_dimensions=True`` together with ``adjustment='none'`` to keep
    dimensions exactly as supplied, including odd legacy ROIs.
    """

    _require_positive_int("image_width", image_width)
    _require_positive_int("image_height", image_height)
    _require_nonnegative_int("x0", x0)
    _require_nonnegative_int("y0", y0)
    _require_positive_int("roi_width", roi_width)
    _require_positive_int("roi_height", roi_height)

    if not isinstance(arbitrary_dimensions, bool):
        raise ROIError("arbitrary_dimensions must be boolean")

    if adjustment not in _ADJUSTMENT_MODES:
        allowed = ", ".join(sorted(_ADJUSTMENT_MODES))
        raise ROIError(f"adjustment must be one of: {allowed}")

    if arbitrary_dimensions and adjustment != "none":
        raise ROIError(
            "arbitrary_dimensions=True requires adjustment='none'"
        )

    # First validate the selection exactly as supplied.  Adjustment must not
    # be used to rescue an ROI that is already outside the image.
    _validate_bounds(
        image_width,
        image_height,
        x0,
        y0,
        roi_width,
        roi_height,
    )

    adjusted = False
    if not arbitrary_dimensions and not _is_even_dimensions(roi_width, roi_height):
        if adjustment == "none":
            raise ROIError(
                "ROI width and height must be even when arbitrary_dimensions=False"
            )
        x0, y0, roi_width, roi_height, adjusted = _adjust_even_dimensions(
            image_width,
            image_height,
            x0,
            y0,
            roi_width,
            roi_height,
            adjustment,
        )

    x1 = x0 + roi_width - 1
    y1 = y0 + roi_height - 1

    relative = _absolute_to_relative(
        image_width,
        image_height,
        x0,
        y0,
        roi_width,
        roi_height,
    )

    selection_data: dict[str, Any] = dict(selection or {})
    if "adjustment" in selection_data or "adjusted" in selection_data:
        raise ROIError(
            "selection must not define 'adjustment' or 'adjusted'; "
            "use create_roi() arguments instead"
        )
    selection_data["adjustment"] = adjustment
    selection_data["adjusted"] = adjusted

    data: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "image": {
            "width": image_width,
            "height": image_height,
        },
        "roi": {
            "absolute": {
                "x0": x0,
                "x1": x1,
                "y0": y0,
                "y1": y1,
                "width": roi_width,
                "height": roi_height,
            },
            "relative": relative,
        },
        "geometry": {
            "aspect_ratio": roi_width / roi_height,
            "even_dimensions": _is_even_dimensions(roi_width, roi_height),
            "arbitrary_dimensions": arbitrary_dimensions,
        },
        "selection": selection_data,
    }

    if name is not None:
        if not isinstance(name, str) or not name.strip():
            raise ROIError("name must be a non-empty string or None")
        data["name"] = name
        # Keep the established, human-friendly key order with name near top.
        data = {
            "schema_version": data["schema_version"],
            "name": data["name"],
            "image": data["image"],
            "roi": data["roi"],
            "geometry": data["geometry"],
            "selection": data["selection"],
        }

    _validate_data(data)
    return data


def load_roi(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Read, validate and return a roi.json dictionary."""

    roi_path = Path(path).expanduser()
    try:
        with roi_path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        raise
    except json.JSONDecodeError as exc:
        raise ROIError(
            f"invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}"
        ) from exc
    except OSError as exc:
        raise ROIError(f"unable to read ROI file: {exc}") from exc

    _validate_data(data)
    return data


def save_roi(
    data: dict[str, Any],
    path: str | os.PathLike[str] = ROI_FILENAME,
    *,
    overwrite: bool = False,
) -> Path:
    """Validate and atomically write ROI data as JSON.

    Existing files are preserved unless ``overwrite=True``.
    """

    if not isinstance(overwrite, bool):
        raise ROIError("overwrite must be boolean")

    _validate_data(data)
    roi_path = Path(path).expanduser()

    if roi_path.exists() and not overwrite:
        raise FileExistsError(roi_path)

    parent = roi_path.parent
    if not parent.exists():
        raise ROIError("destination directory does not exist")
    if not parent.is_dir():
        raise ROIError("destination parent is not a directory")

    temp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=parent,
            prefix=f".{roi_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temp_name = handle.name
            json.dump(data, handle, indent=2, ensure_ascii=False)
            handle.write("\n")

        if roi_path.exists() and not overwrite:
            # Re-check after creating the temporary file to reduce the race
            # window for accidental replacement.
            raise FileExistsError(roi_path)

        os.replace(temp_name, roi_path)
        temp_name = None
    except (OSError, FileExistsError):
        if temp_name is not None:
            try:
                Path(temp_name).unlink(missing_ok=True)
            except OSError:
                pass
        raise

    return roi_path


def find_roi_file(
    path: str | os.PathLike[str] | None = None,
    *,
    start: str | os.PathLike[str] | None = None,
) -> Path | None:
    """Find a ROI file.

    If ``path`` is supplied, it is an explicit override and must exist as a
    file.  Otherwise search ``start`` (default: current working directory),
    then its parent and grandparent.  The nearest match wins.
    """

    if path is not None:
        explicit = Path(path).expanduser()
        if not explicit.exists():
            raise FileNotFoundError(explicit)
        if not explicit.is_file():
            raise ROIError("explicit ROI path is not a file")
        return explicit

    current = Path(start).expanduser() if start is not None else Path.cwd()
    if not current.exists():
        raise FileNotFoundError(current)
    if not current.is_dir():
        raise ROIError("ROI search start must be a directory")

    for level in range(_SEARCH_PARENT_LEVELS + 1):
        candidate = current / ROI_FILENAME
        if candidate.is_file():
            return candidate
        if level < _SEARCH_PARENT_LEVELS:
            parent = current.parent
            if parent == current:
                break
            current = parent

    return None


def format_path(
    path: str | os.PathLike[str],
    *,
    base: str | os.PathLike[str] | None = None,
    full_path: bool = False,
) -> str:
    """Return a privacy-conscious display path.

    Full absolute paths are returned only when ``full_path=True``.  Otherwise
    paths in the current/selected tree, including up to two parent levels, are
    shown relatively.  Unrelated paths fall back to the basename.
    """

    target = Path(path).expanduser().resolve()
    if full_path:
        return str(target)

    base_path = (Path(base).expanduser() if base is not None else Path.cwd()).resolve()
    rel = Path(os.path.relpath(target, base_path))
    parts = rel.parts

    leading_parents = 0
    for part in parts:
        if part == "..":
            leading_parents += 1
        else:
            break

    if leading_parents <= _SEARCH_PARENT_LEVELS:
        return str(rel)

    return target.name


def _validate_data(data: Any) -> None:
    if not isinstance(data, dict):
        raise ROIError("ROI data must be a dictionary")

    schema_version = data.get("schema_version")
    if schema_version != SCHEMA_VERSION:
        raise ROIError(
            f"unsupported schema_version {schema_version!r}; expected {SCHEMA_VERSION!r}"
        )

    if "name" in data:
        name = data["name"]
        if not isinstance(name, str) or not name.strip():
            raise ROIError("name must be a non-empty string")

    image = _require_dict(data, "image")
    image_width = _require_positive_int("image.width", image.get("width"))
    image_height = _require_positive_int("image.height", image.get("height"))

    roi = _require_dict(data, "roi")
    if "relative_enabled" in roi and type(roi["relative_enabled"]) is not bool:
        raise ROIError("roi.relative_enabled must be boolean")
    absolute = _require_dict(roi, "absolute")
    relative = _require_dict(roi, "relative")

    x0 = _require_nonnegative_int("roi.absolute.x0", absolute.get("x0"))
    x1 = _require_nonnegative_int("roi.absolute.x1", absolute.get("x1"))
    y0 = _require_nonnegative_int("roi.absolute.y0", absolute.get("y0"))
    y1 = _require_nonnegative_int("roi.absolute.y1", absolute.get("y1"))
    roi_width = _require_positive_int("roi.absolute.width", absolute.get("width"))
    roi_height = _require_positive_int("roi.absolute.height", absolute.get("height"))

    if x1 != x0 + roi_width - 1:
        raise ROIError("roi.absolute.x1 is inconsistent with x0 and width")
    if y1 != y0 + roi_height - 1:
        raise ROIError("roi.absolute.y1 is inconsistent with y0 and height")

    _validate_bounds(
        image_width,
        image_height,
        x0,
        y0,
        roi_width,
        roi_height,
    )

    expected_relative = _absolute_to_relative(
        image_width,
        image_height,
        x0,
        y0,
        roi_width,
        roi_height,
    )
    for key, expected in expected_relative.items():
        actual = _require_number(f"roi.relative.{key}", relative.get(key))
        if not (0.0 <= actual <= 1.0):
            raise ROIError(f"roi.relative.{key} must be in range 0..1")
        if not math.isclose(actual, expected, rel_tol=0.0, abs_tol=1e-12):
            raise ROIError(f"roi.relative.{key} is inconsistent with absolute ROI")

    geometry = _require_dict(data, "geometry")
    aspect_ratio = _require_number("geometry.aspect_ratio", geometry.get("aspect_ratio"))
    expected_aspect_ratio = roi_width / roi_height
    if not math.isclose(
        aspect_ratio,
        expected_aspect_ratio,
        rel_tol=0.0,
        abs_tol=1e-12,
    ):
        raise ROIError("geometry.aspect_ratio is inconsistent with ROI dimensions")

    even_dimensions = geometry.get("even_dimensions")
    if not isinstance(even_dimensions, bool):
        raise ROIError("geometry.even_dimensions must be boolean")
    expected_even = _is_even_dimensions(roi_width, roi_height)
    if even_dimensions != expected_even:
        raise ROIError("geometry.even_dimensions is inconsistent with ROI dimensions")

    arbitrary_dimensions = geometry.get("arbitrary_dimensions")
    if not isinstance(arbitrary_dimensions, bool):
        raise ROIError("geometry.arbitrary_dimensions must be boolean")
    if not arbitrary_dimensions and not even_dimensions:
        raise ROIError(
            "odd ROI dimensions require geometry.arbitrary_dimensions=true"
        )

    selection = _require_dict(data, "selection")
    adjustment = selection.get("adjustment")
    if adjustment not in _ADJUSTMENT_MODES:
        allowed = ", ".join(sorted(_ADJUSTMENT_MODES))
        raise ROIError(f"selection.adjustment must be one of: {allowed}")

    adjusted = selection.get("adjusted")
    if not isinstance(adjusted, bool):
        raise ROIError("selection.adjusted must be boolean")

    # Keep provenance flexible, but ensure present values are usable strings.
    for key in ("tool", "method", "source", "reference"):
        if key in selection:
            value = selection[key]
            if not isinstance(value, str) or not value.strip():
                raise ROIError(f"selection.{key} must be a non-empty string")


def _validate_bounds(
    image_width: int,
    image_height: int,
    x0: int,
    y0: int,
    roi_width: int,
    roi_height: int,
) -> None:
    x1 = x0 + roi_width - 1
    y1 = y0 + roi_height - 1

    if not (0 <= x0 <= x1 < image_width):
        raise ROIError(
            f"ROI X range {x0}..{x1} is outside image range 0..{image_width - 1}"
        )
    if not (0 <= y0 <= y1 < image_height):
        raise ROIError(
            f"ROI Y range {y0}..{y1} is outside image range 0..{image_height - 1}"
        )


def _adjust_even_dimensions(
    image_width: int,
    image_height: int,
    x0: int,
    y0: int,
    roi_width: int,
    roi_height: int,
    mode: str,
) -> tuple[int, int, int, int, bool]:
    adjusted = False

    # x0 and y0 are fixed anchors.  Parity adjustment is allowed only at
    # the right and bottom edges of the ROI.  In particular, grow must never
    # move the ROI left/up to make room; if right/down growth does not fit,
    # that is an error.
    if roi_width % 2:
        if mode == "grow":
            if x0 + roi_width >= image_width:
                raise ROIError(
                    "unable to grow odd ROI width to the right within image bounds"
                )
            roi_width += 1
        elif mode == "shrink":
            if roi_width <= 1:
                raise ROIError("unable to shrink ROI width below one pixel")
            roi_width -= 1
        adjusted = True

    if roi_height % 2:
        if mode == "grow":
            if y0 + roi_height >= image_height:
                raise ROIError(
                    "unable to grow odd ROI height downward within image bounds"
                )
            roi_height += 1
        elif mode == "shrink":
            if roi_height <= 1:
                raise ROIError("unable to shrink ROI height below one pixel")
            roi_height -= 1
        adjusted = True

    _validate_bounds(
        image_width,
        image_height,
        x0,
        y0,
        roi_width,
        roi_height,
    )
    return x0, y0, roi_width, roi_height, adjusted


def _absolute_to_relative(
    image_width: int,
    image_height: int,
    x0: int,
    y0: int,
    roi_width: int,
    roi_height: int,
) -> dict[str, float]:
    return {
        "x0": x0 / image_width,
        "y0": y0 / image_height,
        "width": roi_width / image_width,
        "height": roi_height / image_height,
    }


def _is_even_dimensions(width: int, height: int) -> bool:
    return width % 2 == 0 and height % 2 == 0


def _require_dict(container: dict[str, Any], key: str) -> dict[str, Any]:
    value = container.get(key)
    if not isinstance(value, dict):
        raise ROIError(f"{key} must be a dictionary")
    return value


def _require_positive_int(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ROIError(f"{name} must be a positive integer")
    return value


def _require_nonnegative_int(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ROIError(f"{name} must be a non-negative integer")
    return value


def _require_number(name: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ROIError(f"{name} must be numeric")
    result = float(value)
    if not math.isfinite(result):
        raise ROIError(f"{name} must be finite")
    return result


def validate_roi(data: dict[str, Any]) -> None:
    """Validate an embedded or standalone ROI without doing file I/O."""
    _validate_data(data)


def resolve_roi(data: dict[str, Any], width: int, height: int) -> dict[str, Any]:
    """Resolve a source ROI to capture pixels; never shift or shrink to fit."""
    _validate_data(data)
    source = data["image"]
    if width * source["height"] != height * source["width"]:
        raise ROIError("ROI source and capture have different aspect ratios; create a new ROI or disable it")
    if (width, height) == (source["width"], source["height"]):
        a = data["roi"]["absolute"]
        x, y, w, h = a["x0"], a["y0"], a["width"], a["height"]
        mapping = "absolute"
    else:
        r = data["roi"]["relative"]
        x, y = math.floor(r["x0"] * width + .5), math.floor(r["y0"] * height + .5)
        w, h = max(1, math.floor(r["width"] * width + .5)), max(1, math.floor(r["height"] * height + .5))
        mapping = "relative"
    result = create_roi(width, height, x, y, w, h, adjustment="grow")
    result["selection"]["mapping"] = mapping
    return result
