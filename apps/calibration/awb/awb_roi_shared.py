#!/usr/bin/env python3
"""Reusable Raspberry Pi ROI geometry (derived from roi-sharpness-picamera2 v1.4).

Shared roi.json schema v1.0, C-P-GP lookup, strict validation, normalized ROI.
Original design and roi-sharpness implementation: Kim Miikki.
MIT license, unless the local repository declares otherwise.
"""
from __future__ import annotations

import math
import json
from pathlib import Path
from dataclasses import dataclass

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
