#!/usr/bin/env python3
"""
roi-select-ar.py

Interactive aspect-ratio/grid ROI selector and crop/resize helper.

Modes
-----
1. Grid ROI
   - Add/remove vertical and horizontal splits with arrow keys.
   - Drag a rectangle; every grid cell touched by the drag is included.
   - Final ROI dimensions are always even.

2. Aspect-ratio crop
   - Select a target resolution/aspect ratio.
   - Compute the largest matching crop that fits inside the source image.
   - Choose one of nine anchor positions, then fine-adjust with arrow keys.
   - Crop only; no resize.

3. Resize
   - Select a target resolution.
   - Compute the largest matching source crop.
   - Choose/adjust its position.
   - Apply crop + resize to images in the working directory or one selected video.

The program uses roi_common.py for roi.json compatibility.
"""

from __future__ import annotations

VERSION = "0.17.0"

# Resolve shared helpers relative to the source/payload, including symlinked commands.
if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--version"]:
        print(f"roi-select-ar.py {VERSION}")
        raise SystemExit(0)

from pathlib import Path as _ModulePath
import sys as _module_sys
_shared_modules = _ModulePath(__file__).resolve().parents[3] / "shared" / "usb-tools" / "camera_tests_10"
if _shared_modules.is_dir():
    _module_sys.path.insert(0, str(_shared_modules))

import argparse
import ctypes
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import time
import sys
from typing import Iterable

os.environ.setdefault("NO_AT_BRIDGE", "1")

import cv2
import numpy as np

try:
    import roi_common
except ImportError as exc:
    raise SystemExit(
        "roi-select-ar.py requires roi_common.py in the same directory or PYTHONPATH."
    ) from exc


TOOL_NAME = "roi-select-ar.py"
WINDOW_NAME = "ROI aspect-ratio selection"
DEFAULT_STEPS = (1, 10)

GUIDE_OFF = "off"
GUIDE_THIRDS = "thirds"
GUIDE_PHI = "phi"
GUIDE_SPIRAL = "spiral"
GUIDE_SEQUENCE = (GUIDE_THIRDS, GUIDE_PHI, GUIDE_SPIRAL)

GUIDE_NAMES = {
    GUIDE_OFF: "Off",
    GUIDE_THIRDS: "Rule of thirds",
    GUIDE_PHI: "Phi grid",
    GUIDE_SPIRAL: "Golden spiral",
}

SPIRAL_CORNERS = (
    "top-left",
    "top-right",
    "bottom-right",
    "bottom-left",
)

# BGR colors used only in the live preview.  Every guide also gets a dark
# outline, so visibility does not depend on the source-image colors.
GUIDE_COLOR_THIRDS = (0, 215, 255)   # yellow/orange
GUIDE_COLOR_PHI = (255, 0, 255)      # magenta
GUIDE_COLOR_SPIRAL = (80, 255, 80)   # green
GUIDE_OUTLINE_COLOR = (0, 0, 0)

INITIAL_MAX_WIDTH = 1200
INITIAL_MAX_HEIGHT = 800

RESOLUTION_PRESETS = {
    "8k":        (7680, 4320, "16:9"),
    "4k-dci":    (4096, 2160, "256:135"),
    "4k":        (3840, 2160, "16:9"),
    "1440p":     (2560, 1440, "16:9"),
    "1080p":     (1920, 1080, "16:9"),
    "1200p":     (1920, 1200, "16:10"),
    "1600x1200": (1600, 1200, "4:3"),
    "720p":      (1280, 720,  "16:9"),
    "1024x768":  (1024, 768,  "4:3"),
    "800x600":   (800, 600,   "4:3"),
    "640x480":   (640, 480,   "4:3"),
}

# A measured aspect ratio is identified as a familiar standard ratio when its
# relative difference is at most this value.  Keep this near the presets so it
# is easy to tune if needed.
ASPECT_RATIO_TOLERANCE = 0.005  # 0.5 %

# Common image/video ratios used only for user-facing recognition.  The label
# is deliberately kept in its familiar form (e.g. 16:10 instead of 8:5).
STANDARD_ASPECT_RATIOS = {
    "1:1":    (1, 1),
    "5:4":    (5, 4),
    "4:3":    (4, 3),
    "3:2":    (3, 2),
    "16:10":  (16, 10),
    "16:9":   (16, 9),
    "256:135": (256, 135),
    "2:1":    (2, 1),
}

IMAGE_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"
}
VIDEO_EXTENSIONS = {
    ".mp4", ".mkv", ".avi", ".mov", ".m4v", ".webm"
}

# OpenCV waitKeyEx arrow codes seen on common backends.
#
# Do not include the legacy 81..84 values here: with waitKeyEx those collide
# with ordinary ASCII Q/R/S/T.  Modern GTK/X11, Qt and Win32 backends return
# unambiguous extended codes.  Some GTK builds prefix the X11 keysym with
# modifier/backend bits (for example 0x10ff51 for Left), so key_is() also
# compares the low 16-bit X11 keysym.
ARROW_LEFT = {37, 2424832, 65361, 16777234}
ARROW_UP = {38, 2490368, 65362, 16777235}
ARROW_RIGHT = {39, 2555904, 65363, 16777236}
ARROW_DOWN = {40, 2621440, 65364, 16777237}

X11_RETURN = 0xFF0D
X11_KP_ENTER = 0xFF8D
X11_ESCAPE = 0xFF1B

STEP_DOUBLE = {ord("+"), 0xFFAB, 0x6B0000}
STEP_HALVE = {ord("-"), 0xFFAD, 0x6D0000}
STEP_RESET = {ord("0"), 0xFFB0, 0x600000}


class ARSelectError(ValueError):
    pass



def close_highgui() -> None:
    """Close OpenCV HighGUI windows and give the backend time to release GUI resources.

    The extra event-loop flushes are harmless on GTK/X11 and help Qt backends
    (notably Windows OpenCV builds) shut down more cleanly.
    """
    try:
        cv2.destroyAllWindows()
    except cv2.error:
        return

    # Let HighGUI/Qt/GTK process pending close/destruction events.
    for _ in range(6):
        try:
            cv2.waitKey(1)
        except cv2.error:
            break

    # A short pause gives backend-owned GUI threads a chance to release TLS
    # resources before the Python process exits.
    time.sleep(0.05)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Interactive grid/aspect-ratio ROI selector and crop/resize helper."
    )
    parser.add_argument(
        "image",
        nargs="?",
        metavar="IMAGE",
        help="Reference image. If omitted, the program asks for one; Enter creates a generic image.",
    )
    parser.add_argument(
        "-f",
        "--force",
        action="store_true",
        help="Overwrite existing roi.json and output files without asking.",
    )
    parser.add_argument(
        "--key-debug",
        action="store_true",
        help="Print raw OpenCV key codes in GUI modes for backend diagnostics.",
    )
    return parser.parse_args()


def ask_yes_no(prompt: str, *, default: bool = False) -> bool:
    suffix = "Y/n" if default else "y/N"
    while True:
        value = input(f"{prompt} ({suffix}): ").strip().lower()
        if not value:
            return default
        if value in {"y", "yes"}:
            return True
        if value in {"n", "no"}:
            return False
        print("Please answer Y or N.")



def exact_aspect_ratio(width: int, height: int) -> tuple[int, int]:
    """Return the exact reduced integer aspect ratio width:height."""
    if width <= 0 or height <= 0:
        raise ARSelectError("Image dimensions must be positive.")
    divisor = math.gcd(int(width), int(height))
    return int(width) // divisor, int(height) // divisor


def identify_aspect_ratio(
    width: int,
    height: int,
    *,
    tolerance: float = ASPECT_RATIO_TOLERANCE,
):
    """Return display information for an exact or tolerance-matched ratio.

    Result keys:
      label        familiar standard label, or exact reduced ratio
      actual       measured width / height ratio
      deviation    signed relative deviation from matched standard, or None
      exact_match  True only when dimensions reduce exactly to that standard
      standard     True when label is from STANDARD_ASPECT_RATIOS
    """
    ar_w, ar_h = exact_aspect_ratio(width, height)
    actual = width / height

    best_label = None
    best_ratio = None
    best_error = None
    best_exact = False

    for label, (std_w, std_h) in STANDARD_ASPECT_RATIOS.items():
        standard = std_w / std_h
        relative_error = abs(actual - standard) / standard

        # Exact equality is tested by cross multiplication, avoiding float
        # roundoff and allowing familiar non-reduced labels such as 16:10.
        exact = (width * std_h == height * std_w)

        if relative_error <= tolerance:
            if (
                best_error is None
                or relative_error < best_error
                or (relative_error == best_error and exact and not best_exact)
            ):
                best_label = label
                best_ratio = standard
                best_error = relative_error
                best_exact = exact

    if best_label is None:
        return {
            "label": f"{ar_w}:{ar_h}",
            "actual": actual,
            "deviation": None,
            "exact_match": False,
            "standard": False,
        }

    deviation = None
    if not best_exact:
        deviation = (actual - best_ratio) / best_ratio

    return {
        "label": best_label,
        "actual": actual,
        "deviation": deviation,
        "exact_match": best_exact,
        "standard": True,
    }


def format_aspect_ratio(width: int, height: int) -> str:
    """Format aspect ratio for the interactive status display."""
    info = identify_aspect_ratio(width, height)
    label = info["label"]
    actual = info["actual"]
    deviation = info["deviation"]

    if deviation is None:
        return f"{label} ({actual:.3f})"

    return f"{label} ({actual:.3f}, {deviation * 100:+.2f} %)"


def ask_positive_even(label: str, *, default: int | None = None) -> int:
    prompt = label if default is None else f"{label} [{default}]"
    while True:
        raw = input(f"{prompt}: ").strip()
        if not raw and default is not None:
            return default
        try:
            value = int(raw)
        except ValueError:
            print("Enter a positive even integer.")
            continue
        if value <= 0 or value % 2:
            print("Value must be a positive even integer.")
            continue
        return value


def ask_positive_int(label: str) -> int:
    while True:
        raw = input(f"{label}: ").strip()
        try:
            value = int(raw)
        except ValueError:
            print("Enter a positive integer.")
            continue
        if value <= 0:
            print("Value must be positive.")
            continue
        return value


def read_image(path: Path):
    path = path.expanduser()
    if not path.is_file():
        raise FileNotFoundError(path)
    image = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if image is None:
        raise ARSelectError(f"Unable to read image: {path}")
    return image


def create_generic_image(width: int, height: int):
    """Create a technical reference image without a grid-like background."""
    # Smooth 2-D color gradient.  Keep it deliberately non-gray so masking
    # remains easy to judge while not competing with the real selection grid.
    x = np.linspace(0.0, 1.0, width, dtype=np.float32)
    y = np.linspace(0.0, 1.0, height, dtype=np.float32)
    xx, yy = np.meshgrid(x, y)

    b = (45 + 150 * xx).clip(0, 255)
    g = (65 + 120 * yy).clip(0, 255)
    r = (180 - 80 * xx + 45 * yy).clip(0, 255)
    image = np.dstack((b, g, r)).astype(np.uint8)

    scale = max(1.0, min(width, height) / 900.0)
    border = max(2, int(round(3 * scale)))
    cv2.rectangle(image, (0, 0), (width - 1, height - 1), (0, 0, 0), border)

    # Center target.
    cx, cy = width // 2, height // 2
    arm = max(20, min(width, height) // 16)
    thick = max(1, int(round(2 * scale)))
    cv2.line(image, (cx - arm, cy), (cx + arm, cy), (255, 255, 255), thick)
    cv2.line(image, (cx, cy - arm), (cx, cy + arm), (255, 255, 255), thick)
    cv2.circle(image, (cx, cy), max(8, arm // 4), (0, 0, 0), thick)

    font = cv2.FONT_HERSHEY_SIMPLEX
    font_scale = max(0.5, min(1.6, min(width, height) / 900.0))
    text_thick = max(1, int(round(2 * scale)))

    def label(text: str, x0: int, y0: int):
        # Black outline + white face works on both bright and dark gradients.
        cv2.putText(image, text, (x0, y0), font, font_scale,
                    (0, 0, 0), text_thick + 2, cv2.LINE_AA)
        cv2.putText(image, text, (x0, y0), font, font_scale,
                    (255, 255, 255), text_thick, cv2.LINE_AA)

    pad = max(12, int(18 * scale))
    label("TL", pad, pad + int(25 * font_scale))
    tr_size, _ = cv2.getTextSize("TR", font, font_scale, text_thick)
    label("TR", max(pad, width - pad - tr_size[0]), pad + int(25 * font_scale))
    label("BL", pad, max(pad, height - pad))
    br_size, _ = cv2.getTextSize("BR", font, font_scale, text_thick)
    label("BR", max(pad, width - pad - br_size[0]), max(pad, height - pad))

    res_text = f"{width} x {height}"
    size, _ = cv2.getTextSize(res_text, font, font_scale, text_thick)
    label(res_text, max(0, cx - size[0] // 2), min(height - pad, cy + arm + 45))

    return image


def fit_preview(image):
    h, w = image.shape[:2]
    scale = min(INITIAL_MAX_WIDTH / w, INITIAL_MAX_HEIGHT / h, 1.0)
    if scale >= 1.0:
        return image.copy(), 1.0
    pw = max(1, int(round(w * scale)))
    ph = max(1, int(round(h * scale)))
    return cv2.resize(image, (pw, ph), interpolation=cv2.INTER_AREA), scale


def source_to_preview_roi(roi, scale: float):
    x, y, w, h = roi
    return (
        int(round(x * scale)),
        int(round(y * scale)),
        max(1, int(round(w * scale))),
        max(1, int(round(h * scale))),
    )


def preview_to_source_point(x: int, y: int, scale: float, width: int, height: int):
    sx = int(math.floor(x / scale))
    sy = int(math.floor(y / scale))
    sx = min(max(sx, 0), width - 1)
    sy = min(max(sy, 0), height - 1)
    return sx, sy


def even_shrink_roi(roi, image_width: int, image_height: int):
    """Keep x/y stable when possible; shrink right/bottom by at most one pixel."""
    x, y, w, h = map(int, roi)
    if w % 2:
        w -= 1
    if h % 2:
        h -= 1
    if w < 2 or h < 2:
        raise ARSelectError("Selected ROI is too small after even-dimension adjustment.")
    x = min(max(x, 0), image_width - w)
    y = min(max(y, 0), image_height - h)
    return x, y, w, h


def grid_boundaries(length: int, cells: int) -> list[int]:
    # Round ideal boundaries, then enforce exact endpoints and monotonicity.
    points = [int(round(i * length / cells)) for i in range(cells + 1)]
    points[0] = 0
    points[-1] = length
    for i in range(1, len(points)):
        points[i] = max(points[i], points[i - 1])
    return points


def intersected_grid_roi(
    drag_roi,
    image_width: int,
    image_height: int,
    vertical_splits: int,
    horizontal_splits: int,
):
    dx, dy, dw, dh = drag_roi
    if dw <= 0 or dh <= 0:
        return None

    x0, y0 = dx, dy
    x1, y1 = dx + dw, dy + dh  # exclusive
    xb = grid_boundaries(image_width, vertical_splits + 1)
    yb = grid_boundaries(image_height, horizontal_splits + 1)

    cols = []
    rows = []

    for c in range(len(xb) - 1):
        if max(x0, xb[c]) < min(x1, xb[c + 1]):
            cols.append(c)
    for r in range(len(yb) - 1):
        if max(y0, yb[r]) < min(y1, yb[r + 1]):
            rows.append(r)

    if not cols or not rows:
        return None

    gx0 = xb[min(cols)]
    gx1 = xb[max(cols) + 1]
    gy0 = yb[min(rows)]
    gy1 = yb[max(rows) + 1]
    return even_shrink_roi(
        (gx0, gy0, gx1 - gx0, gy1 - gy0),
        image_width,
        image_height,
    )


def apply_dim_overlay(display, roi_preview):
    """Dim + hatch everything outside the selected ROI."""
    h, w = display.shape[:2]
    x, y, rw, rh = roi_preview
    x1, y1 = x + rw, y + rh

    outside = np.ones((h, w), dtype=bool)
    outside[max(0, y):min(h, y1), max(0, x):min(w, x1)] = False

    dark = (display.astype(np.float32) * 0.55).astype(np.uint8)
    result = display.copy()
    result[outside] = dark[outside]

    # Sparse double-contrast diagonal hatch.
    spacing = 20
    for offset in range(-h, w, spacing):
        p1 = (max(0, offset), max(0, -offset))
        p2 = (min(w - 1, offset + h - 1), min(h - 1, h - 1 + offset))
        layer = np.zeros((h, w), dtype=np.uint8)
        cv2.line(layer, p1, p2, 255, 1, cv2.LINE_AA)
        mask = (layer > 0) & outside
        result[mask] = (35, 35, 35)

        layer2 = np.zeros((h, w), dtype=np.uint8)
        p1b = (min(w - 1, p1[0] + 1), p1[1])
        p2b = (min(w - 1, p2[0] + 1), p2[1])
        cv2.line(layer2, p1b, p2b, 255, 1, cv2.LINE_AA)
        mask2 = (layer2 > 0) & outside
        result[mask2] = (220, 220, 220)

    return result


def draw_grid(display, image_width: int, image_height: int,
              vertical_splits: int, horizontal_splits: int, scale: float):
    xb = grid_boundaries(image_width, vertical_splits + 1)
    yb = grid_boundaries(image_height, horizontal_splits + 1)
    ph, pw = display.shape[:2]

    for x in xb[1:-1]:
        px = min(pw - 1, int(round(x * scale)))
        cv2.line(display, (px, 0), (px, ph - 1), (0, 0, 0), 3, cv2.LINE_AA)
        cv2.line(display, (px, 0), (px, ph - 1), (245, 245, 245), 1, cv2.LINE_AA)

    for y in yb[1:-1]:
        py = min(ph - 1, int(round(y * scale)))
        cv2.line(display, (0, py), (pw - 1, py), (0, 0, 0), 3, cv2.LINE_AA)
        cv2.line(display, (0, py), (pw - 1, py), (245, 245, 245), 1, cv2.LINE_AA)


def draw_roi_border(display, roi_preview):
    x, y, w, h = roi_preview
    x2 = min(display.shape[1] - 1, x + w - 1)
    y2 = min(display.shape[0] - 1, y + h - 1)
    cv2.rectangle(display, (x, y), (x2, y2), (0, 0, 0), 5, cv2.LINE_AA)
    cv2.rectangle(display, (x, y), (x2, y2), (255, 255, 0), 3, cv2.LINE_AA)



def _draw_contrast_line(display, p1, p2, color, *, inner=1, outer=3):
    """Draw a guide line with a dark outline for arbitrary source colors."""
    cv2.line(display, p1, p2, GUIDE_OUTLINE_COLOR, outer, cv2.LINE_AA)
    cv2.line(display, p1, p2, color, inner, cv2.LINE_AA)


def _draw_contrast_polyline(display, points, color, *, inner=1, outer=3):
    if len(points) < 2:
        return
    pts = np.asarray(points, dtype=np.int32).reshape((-1, 1, 2))
    cv2.polylines(display, [pts], False, GUIDE_OUTLINE_COLOR, outer, cv2.LINE_AA)
    cv2.polylines(display, [pts], False, color, inner, cv2.LINE_AA)


def _draw_guide_point(display, point, color):
    x, y = point
    cv2.circle(display, (x, y), 6, GUIDE_OUTLINE_COLOR, 3, cv2.LINE_AA)
    cv2.circle(display, (x, y), 4, color, 2, cv2.LINE_AA)


def _guide_rect(roi_preview, display_shape):
    x, y, w, h = roi_preview
    dh, dw = display_shape[:2]
    x0 = max(0, min(dw - 1, int(x)))
    y0 = max(0, min(dh - 1, int(y)))
    x1 = max(x0, min(dw - 1, int(x + w - 1)))
    y1 = max(y0, min(dh - 1, int(y + h - 1)))
    return x0, y0, x1, y1


def draw_rule_of_thirds(display, roi_preview):
    x0, y0, x1, y1 = _guide_rect(roi_preview, display.shape)
    width = x1 - x0
    height = y1 - y0
    if width < 3 or height < 3:
        return

    xs = (
        int(round(x0 + width / 3.0)),
        int(round(x0 + 2.0 * width / 3.0)),
    )
    ys = (
        int(round(y0 + height / 3.0)),
        int(round(y0 + 2.0 * height / 3.0)),
    )

    for x in xs:
        _draw_contrast_line(display, (x, y0), (x, y1), GUIDE_COLOR_THIRDS)
    for y in ys:
        _draw_contrast_line(display, (x0, y), (x1, y), GUIDE_COLOR_THIRDS)

    for x in xs:
        for y in ys:
            _draw_guide_point(display, (x, y), GUIDE_COLOR_THIRDS)


def draw_phi_grid(display, roi_preview):
    x0, y0, x1, y1 = _guide_rect(roi_preview, display.shape)
    width = x1 - x0
    height = y1 - y0
    if width < 3 or height < 3:
        return

    # 1 : 0.618... : 1 => guide positions at 1/phi^2 and 1/phi.
    phi = (1.0 + math.sqrt(5.0)) / 2.0
    f1 = 1.0 / (phi * phi)  # 0.381966...
    f2 = 1.0 / phi          # 0.618034...

    xs = (
        int(round(x0 + width * f1)),
        int(round(x0 + width * f2)),
    )
    ys = (
        int(round(y0 + height * f1)),
        int(round(y0 + height * f2)),
    )

    for x in xs:
        _draw_contrast_line(display, (x, y0), (x, y1), GUIDE_COLOR_PHI)
    for y in ys:
        _draw_contrast_line(display, (x0, y), (x1, y), GUIDE_COLOR_PHI)

    for x in xs:
        for y in ys:
            _draw_guide_point(display, (x, y), GUIDE_COLOR_PHI)


def _golden_rect_inside(roi_preview, *, portrait: bool = False):
    """Return the largest centered golden rectangle inside the preview ROI.

    For non-square crops the orientation is chosen by the caller from the crop
    geometry.  Square crops can use either landscape or portrait orientation.
    """
    x, y, w, h = roi_preview
    phi = (1.0 + math.sqrt(5.0)) / 2.0

    if w <= 1 or h <= 1:
        return float(x), float(y), max(1.0, float(w)), max(1.0, float(h))

    if portrait:
        # Golden rectangle with h/w = phi.
        if h / w >= phi:
            gw = w
            gh = w * phi
        else:
            gh = h
            gw = h / phi
    else:
        # Golden rectangle with w/h = phi.
        if w / h >= phi:
            gh = h
            gw = h * phi
        else:
            gw = w
            gh = w / phi

    gx = x + (w - gw) / 2.0
    gy = y + (h - gh) / 2.0
    return gx, gy, gw, gh


def _transform_unit_point(u, v, orientation):
    """Transform a point inside canonical 1 x 1/phi golden rectangle.

    orientation order:
      0 = top-left
      1 = top-right
      2 = bottom-right
      3 = bottom-left

    The important detail is that the vertical domain is 1/phi, not 1.0.
    """
    phi = (1.0 + math.sqrt(5.0)) / 2.0
    golden_h = 1.0 / phi

    if orientation == 0:      # top-left
        return 1.0 - u, golden_h - v
    if orientation == 1:      # top-right
        return u, golden_h - v
    if orientation == 2:      # bottom-right
        return u, v
    return 1.0 - u, v         # bottom-left


def _transform_rect(rect, orientation):
    x, y, w, h = rect
    corners = [
        _transform_unit_point(x, y, orientation),
        _transform_unit_point(x + w, y, orientation),
        _transform_unit_point(x, y + h, orientation),
        _transform_unit_point(x + w, y + h, orientation),
    ]
    xs = [p[0] for p in corners]
    ys = [p[1] for p in corners]
    return min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)


def _golden_subdivision_rects(levels=9):
    """Generate normalized Fibonacci/golden-square subdivision rectangles.

    Canonical orientation places the spiral eye toward bottom-right.  Each
    tuple is (square_x, square_y, square_w, square_h, arc_corner, arc_start,
    arc_end), in normalized golden-rectangle coordinates.
    """
    phi = (1.0 + math.sqrt(5.0)) / 2.0

    # Start with golden rectangle 1 x 1/phi.  Repeatedly remove the largest
    # possible square while rotating the removal side clockwise:
    # left -> top -> right -> bottom -> ...
    rx, ry, rw, rh = 0.0, 0.0, 1.0, 1.0 / phi
    side = 0
    squares = []

    for _ in range(levels):
        size = min(rw, rh)
        if size <= 1e-5:
            break

        if side == 0:  # remove square from left
            sx, sy = rx, ry
            square = (sx, sy, size, size, "br", 180.0, 270.0)
            rx += size
            rw -= size
        elif side == 1:  # remove square from top
            sx, sy = rx, ry
            square = (sx, sy, size, size, "bl", 270.0, 360.0)
            ry += size
            rh -= size
        elif side == 2:  # remove square from right
            sx, sy = rx + rw - size, ry
            square = (sx, sy, size, size, "tl", 0.0, 90.0)
            rw -= size
        else:  # remove square from bottom
            sx, sy = rx, ry + rh - size
            square = (sx, sy, size, size, "tr", 90.0, 180.0)
            rh -= size

        squares.append(square)
        side = (side + 1) % 4

    return squares


def _arc_points_in_square(square, orientation, samples=28):
    sx, sy, sw, sh, corner, a0, a1 = square

    corners = {
        "tl": (sx, sy),
        "tr": (sx + sw, sy),
        "br": (sx + sw, sy + sh),
        "bl": (sx, sy + sh),
    }
    cx, cy = corners[corner]
    radius = sw

    points = []
    for i in range(samples + 1):
        t = i / samples
        angle = math.radians(a0 + (a1 - a0) * t)
        u = cx + radius * math.cos(angle)
        v = cy + radius * math.sin(angle)
        points.append(_transform_unit_point(u, v, orientation))
    return points


def _golden_orientation_state(roi_preview, state_index: int):
    """Return (portrait, corner_index, state_count) for current crop geometry."""
    _, _, w, h = roi_preview

    if w == h:
        # Square: 4 landscape + 4 portrait states.
        state_count = 8
        state_index %= state_count
        portrait = state_index >= 4
        corner = state_index % 4
        return portrait, corner, state_count

    # Non-square: the crop itself selects the only meaningful orientation.
    portrait = h > w
    state_count = 4
    corner = state_index % state_count
    return portrait, corner, state_count


def _clip_overlay_to_roi(base, overlay, roi_preview):
    """Copy only ROI pixels from overlay back to base."""
    x, y, w, h = roi_preview
    bh, bw = base.shape[:2]
    x0 = max(0, int(round(x)))
    y0 = max(0, int(round(y)))
    x1 = min(bw, int(round(x + w)))
    y1 = min(bh, int(round(y + h)))
    if x1 <= x0 or y1 <= y0:
        return
    base[y0:y1, x0:x1] = overlay[y0:y1, x0:x1]


def draw_golden_spiral(display, roi_preview, orientation_state: int):
    """Draw a clipped golden-rectangle/Fibonacci guide inside the crop."""
    portrait, corner_orientation, _ = _golden_orientation_state(
        roi_preview, orientation_state
    )

    # Draw onto a temporary layer, then copy only crop pixels back.  This is a
    # hard safety net against any transform/rounding error escaping the ROI.
    layer = display.copy()

    gx, gy, gw, gh = _golden_rect_inside(roi_preview, portrait=portrait)
    phi = (1.0 + math.sqrt(5.0)) / 2.0

    # Normalized subdivision generator is landscape (1 x 1/phi).  For portrait
    # orientation, swap normalized axes when mapping to pixels.
    def to_px(u, v):
        if portrait:
            # Map normalized landscape geometry into a portrait golden rectangle.
            # Swap axes and scale with gh, keeping circular arcs circular.
            px = int(round(gx + v * gh))
            py = int(round(gy + u * gh))
        else:
            px = int(round(gx + u * gw))
            py = int(round(gy + v * gw))
        return px, py

    outer = [
        _transform_unit_point(0.0, 0.0, corner_orientation),
        _transform_unit_point(1.0, 0.0, corner_orientation),
        _transform_unit_point(1.0, 1.0 / phi, corner_orientation),
        _transform_unit_point(0.0, 1.0 / phi, corner_orientation),
        _transform_unit_point(0.0, 0.0, corner_orientation),
    ]
    _draw_contrast_polyline(
        layer,
        [to_px(u, v) for u, v in outer],
        GUIDE_COLOR_SPIRAL,
        inner=1,
        outer=3,
    )

    squares = _golden_subdivision_rects(levels=10)

    for square in squares:
        sx, sy, sw, sh, *_ = square
        rect = _transform_rect((sx, sy, sw, sh), corner_orientation)
        rx, ry, rw, rh = rect
        corners = [
            to_px(rx, ry),
            to_px(rx + rw, ry),
            to_px(rx + rw, ry + rh),
            to_px(rx, ry + rh),
            to_px(rx, ry),
        ]
        _draw_contrast_polyline(
            layer,
            corners,
            GUIDE_COLOR_SPIRAL,
            inner=1,
            outer=3,
        )

    spiral_points = []
    for square in squares:
        arc = _arc_points_in_square(square, corner_orientation)
        pts = [to_px(u, v) for u, v in arc]
        if spiral_points and pts and spiral_points[-1] != pts[0]:
            _draw_contrast_polyline(
                layer,
                spiral_points,
                GUIDE_COLOR_SPIRAL,
                inner=2,
                outer=4,
            )
            spiral_points = []
        spiral_points.extend(pts)

    if spiral_points:
        _draw_contrast_polyline(
            layer,
            spiral_points,
            GUIDE_COLOR_SPIRAL,
            inner=2,
            outer=4,
        )

    _clip_overlay_to_roi(display, layer, roi_preview)


def draw_composition_guide(display, roi_preview, guide_mode: str, spiral_orientation: int):
    """Draw a preview-only composition guide inside the selected ROI."""
    if guide_mode == GUIDE_THIRDS:
        draw_rule_of_thirds(display, roi_preview)
    elif guide_mode == GUIDE_PHI:
        draw_phi_grid(display, roi_preview)
    elif guide_mode == GUIDE_SPIRAL:
        draw_golden_spiral(display, roi_preview, spiral_orientation)



def spiral_state_count_for_roi(roi) -> int:
    """Return 8 for square crops, otherwise 4."""
    if roi is None:
        return 4
    _, _, w, h = roi
    return 8 if int(w) == int(h) else 4


def cycle_guide(current: str | None) -> str:
    if current not in GUIDE_SEQUENCE:
        return GUIDE_THIRDS
    index = GUIDE_SEQUENCE.index(current)
    return GUIDE_SEQUENCE[(index + 1) % len(GUIDE_SEQUENCE)]


def print_guide_status(
    guide_mode: str,
    spiral_orientation: int,
    roi_preview=None,
) -> None:
    if guide_mode != GUIDE_SPIRAL:
        print(f"Composition guide: {GUIDE_NAMES[guide_mode]}")
        return

    if roi_preview is None:
        corner = SPIRAL_CORNERS[spiral_orientation % 4]
        print(f"Composition guide: {GUIDE_NAMES[guide_mode]} ({corner})")
        return

    portrait, corner_index, state_count = _golden_orientation_state(
        roi_preview, spiral_orientation
    )
    orientation_name = "portrait" if portrait else "landscape"
    corner = SPIRAL_CORNERS[corner_index]
    if state_count == 8:
        print(
            f"Composition guide: {GUIDE_NAMES[guide_mode]} "
            f"({orientation_name}, {corner})"
        )
    else:
        print(f"Composition guide: {GUIDE_NAMES[guide_mode]} ({corner})")


def render_grid_view(
    base_preview,
    image_width,
    image_height,
    scale,
    vertical_splits,
    horizontal_splits,
    roi=None,
    drag=None,
    guide_mode=GUIDE_OFF,
    spiral_orientation=2,
):
    display = base_preview.copy()
    if roi is not None:
        rp = source_to_preview_roi(roi, scale)
        display = apply_dim_overlay(display, rp)

    draw_grid(
        display,
        image_width,
        image_height,
        vertical_splits,
        horizontal_splits,
        scale,
    )

    if drag is not None:
        x0, y0, x1, y1 = drag
        cv2.rectangle(
            display,
            (min(x0, x1), min(y0, y1)),
            (max(x0, x1), max(y0, y1)),
            (0, 255, 255),
            1,
            cv2.LINE_AA,
        )

    if roi is not None:
        roi_preview = source_to_preview_roi(roi, scale)
        draw_composition_guide(
            display,
            roi_preview,
            guide_mode,
            spiral_orientation,
        )
        draw_roi_border(display, roi_preview)
    return display


def print_key_debug(key: int) -> None:
    """Print and log OpenCV HighGUI key code details for backend diagnostics."""
    unsigned = key & 0xFFFFFFFF
    low8 = unsigned & 0xFF
    low16 = unsigned & 0xFFFF
    low24 = unsigned & 0xFFFFFF
    ascii_repr = ""
    if 32 <= low8 <= 126:
        ascii_repr = f" ascii={chr(low8)!r}"
    line = (
        "KEY "
        f"raw={key} "
        f"hex=0x{unsigned:08X} "
        f"low8=0x{low8:02X} "
        f"low16=0x{low16:04X} "
        f"low24=0x{low24:06X}"
        f"{ascii_repr}"
    )
    print(line, flush=True)
    try:
        with open("key-debug.log", "a", encoding="utf-8") as debug_file:
            debug_file.write(line + "\n")
            debug_file.flush()
    except OSError:
        pass


def key_is(key: int, codes: set[int]) -> bool:
    """Match a waitKeyEx code across GTK/X11, Qt and Win32 backends."""
    if key in codes:
        return True

    # GTK/OpenCV may prepend backend/modifier bits to an X11 keysym, e.g.
    # 0x10ff51 instead of 0xff51.  The low 16 bits preserve the keysym.
    low16 = key & 0xFFFF
    return low16 in codes


def key_is_accept(key: int) -> bool:
    """Enter, keypad Enter or Space, including prefixed X11 keysyms."""
    if key in (10, 13, 32):
        return True
    low16 = key & 0xFFFF
    return low16 in (10, 13, 32, X11_RETURN, X11_KP_ENTER)


def key_is_cancel(key: int) -> bool:
    """Esc or Q without confusing extended arrow key codes with ASCII."""
    if key in (27, ord("q"), ord("Q")):
        return True
    low16 = key & 0xFFFF
    if low16 == X11_ESCAPE:
        return True
    # A prefixed printable Q/q is still Q/q, but X11 Left is 0xff51 and
    # therefore cannot be mistaken for ASCII 'Q' here.
    return low16 in (ord("q"), ord("Q"))


def _shift_pressed_linux() -> bool:
    if not sys.platform.startswith("linux") or not os.environ.get("DISPLAY"):
        return False
    try:
        x11 = ctypes.cdll.LoadLibrary("libX11.so.6")
        x11.XOpenDisplay.restype = ctypes.c_void_p
        display = x11.XOpenDisplay(None)
        if not display:
            return False
        try:
            root = x11.XDefaultRootWindow(ctypes.c_void_p(display))
            root_ret = ctypes.c_ulong()
            child_ret = ctypes.c_ulong()
            root_x = ctypes.c_int()
            root_y = ctypes.c_int()
            win_x = ctypes.c_int()
            win_y = ctypes.c_int()
            mask = ctypes.c_uint()
            ok = x11.XQueryPointer(
                ctypes.c_void_p(display),
                root,
                ctypes.byref(root_ret),
                ctypes.byref(child_ret),
                ctypes.byref(root_x),
                ctypes.byref(root_y),
                ctypes.byref(win_x),
                ctypes.byref(win_y),
                ctypes.byref(mask),
            )
            return bool(ok and (mask.value & 1))  # ShiftMask
        finally:
            x11.XCloseDisplay(ctypes.c_void_p(display))
    except Exception:
        return False


def shift_pressed() -> bool:
    if sys.platform.startswith("win"):
        try:
            return bool(ctypes.windll.user32.GetAsyncKeyState(0x10) & 0x8000)
        except Exception:
            return False
    return _shift_pressed_linux()



def format_grid_aspect(cols: int, rows: int) -> str:
    """Return grid size, decimal AR, and reduced integer ratio.

    Aspect ratio is always width/height (columns/rows).  The reduced ratio
    therefore naturally preserves orientation:
        8 x 6 -> AR=1.333  4:3
        6 x 8 -> AR=0.750  3:4
        7 x 4 -> AR=1.750  7:4
    """
    if cols <= 0 or rows <= 0:
        raise ValueError("grid dimensions must be positive")

    divisor = math.gcd(cols, rows)
    ratio_w = cols // divisor
    ratio_h = rows // divisor
    aspect = cols / rows

    return f"Grid: {cols} x {rows}   AR={aspect:.3f}   {ratio_w}:{ratio_h}"


def print_grid_aspect(cols: int, rows: int) -> None:
    print(format_grid_aspect(cols, rows))


def format_selection_aspect(width: int, height: int) -> str:
    """Return selected ROI pixel dimensions, decimal AR and reduced ratio."""
    if width <= 0 or height <= 0:
        raise ValueError("selection dimensions must be positive")

    divisor = math.gcd(width, height)
    ratio_w = width // divisor
    ratio_h = height // divisor
    aspect = width / height

    return (
        f"Selection: {width} x {height}   "
        f"AR={aspect:.3f}   {ratio_w}:{ratio_h}"
    )


def print_selection_aspect(width: int, height: int) -> None:
    print(format_selection_aspect(width, height))

def select_grid_roi(image, *, key_debug: bool = False):
    h, w = image.shape[:2]
    preview, scale = fit_preview(image)

    state = {
        "vs": 0,
        "hs": 0,
        "roi": None,
        "dragging": False,
        "start": None,
        "current": None,
        "clear_on_release": False,
        "guide_mode": None,
        "guide_visible": False,
        "spiral_orientation": 0,  # top-left initial orientation
    }

    print("")
    print("Grid ROI")
    print("--------")
    print("Right / Left = add/remove vertical split")
    print("Up / Down    = add/remove horizontal split")
    print("Mouse drag   = select all grid cells touched by the rectangle")
    print("Click after a selection = clear selection")
    print("S             = show/hide current composition guide")
    print("G             = cycle composition guide (Thirds/Phi/Spiral)")
    print("R             = rotate Golden spiral clockwise")
    print("Enter / Space = accept")
    print("Q / Esc       = cancel")
    print_grid_aspect(state["vs"] + 1, state["hs"] + 1)

    def redraw():
        drag = None
        if state["dragging"] and state["start"] and state["current"]:
            drag = (*state["start"], *state["current"])
        cv2.imshow(
            WINDOW_NAME,
            render_grid_view(
                preview, w, h, scale,
                state["vs"], state["hs"],
                state["roi"], drag,
                state["guide_mode"] if state["guide_visible"] else GUIDE_OFF,
                state["spiral_orientation"],
            ),
        )

    def mouse(event, x, y, flags, userdata):
        del flags, userdata
        x = min(max(x, 0), preview.shape[1] - 1)
        y = min(max(y, 0), preview.shape[0] - 1)

        if event == cv2.EVENT_LBUTTONDOWN:
            if state["roi"] is not None:
                state["roi"] = None
                state["dragging"] = False
                state["start"] = None
                state["current"] = None
                state["clear_on_release"] = True
                redraw()
                return
            state["clear_on_release"] = False
            state["dragging"] = True
            state["start"] = (x, y)
            state["current"] = (x, y)
            redraw()

        elif event == cv2.EVENT_MOUSEMOVE and state["dragging"]:
            state["current"] = (x, y)
            redraw()

        elif event == cv2.EVENT_LBUTTONUP:
            if state["clear_on_release"]:
                state["clear_on_release"] = False
                return
            if not state["dragging"] or state["start"] is None:
                return
            state["current"] = (x, y)
            sx0, sy0 = preview_to_source_point(
                *state["start"], scale, w, h
            )
            sx1, sy1 = preview_to_source_point(x, y, scale, w, h)
            x0, x1 = sorted((sx0, sx1))
            y0, y1 = sorted((sy0, sy1))
            # +1 because mouse endpoints designate pixels; grid helper uses exclusive end.
            drag_roi = (x0, y0, x1 - x0 + 1, y1 - y0 + 1)
            try:
                state["roi"] = intersected_grid_roi(
                    drag_roi, w, h, state["vs"], state["hs"]
                )
                _, _, roi_w, roi_h = state["roi"]
                print_selection_aspect(roi_w, roi_h)
            except ARSelectError as exc:
                print(f"Selection error: {exc}")
                state["roi"] = None
            state["dragging"] = False
            state["start"] = None
            state["current"] = None
            redraw()

    cv2.namedWindow(WINDOW_NAME, cv2.WINDOW_AUTOSIZE)
    cv2.setMouseCallback(WINDOW_NAME, mouse)
    redraw()

    try:
        while True:
            key = cv2.waitKeyEx(30)
            if key < 0:
                continue
            if key_debug:
                print_key_debug(key)

            if key_is(key, ARROW_RIGHT):
                # Never create more grid columns than source pixels.
                state["vs"] = min(w - 1, state["vs"] + 1)
                state["roi"] = None
                print_grid_aspect(state["vs"] + 1, state["hs"] + 1)
                redraw()
            elif key_is(key, ARROW_LEFT):
                state["vs"] = max(0, state["vs"] - 1)
                state["roi"] = None
                print_grid_aspect(state["vs"] + 1, state["hs"] + 1)
                redraw()
            elif key_is(key, ARROW_UP):
                # Never create more grid rows than source pixels.
                state["hs"] = min(h - 1, state["hs"] + 1)
                state["roi"] = None
                print_grid_aspect(state["vs"] + 1, state["hs"] + 1)
                redraw()
            elif key_is(key, ARROW_DOWN):
                state["hs"] = max(0, state["hs"] - 1)
                state["roi"] = None
                print_grid_aspect(state["vs"] + 1, state["hs"] + 1)
                redraw()
            elif (key & 0xFFFF) in (ord("s"), ord("S")):
                if state["roi"] is None:
                    print("Select an ROI before enabling composition guide.")
                    continue
                if state["guide_mode"] is None:
                    state["guide_mode"] = GUIDE_THIRDS
                    state["guide_visible"] = True
                else:
                    state["guide_visible"] = not state["guide_visible"]
                if state["guide_visible"]:
                    print_guide_status(
                        state["guide_mode"],
                        state["spiral_orientation"],
                        source_to_preview_roi(state["roi"], scale),
                    )
                else:
                    print("Composition guide: hidden")
                redraw()
            elif (key & 0xFFFF) in (ord("g"), ord("G")):
                if state["roi"] is None:
                    print("Select an ROI before enabling composition guide.")
                    continue
                state["guide_mode"] = cycle_guide(state["guide_mode"])
                state["guide_visible"] = True
                print_guide_status(
                    state["guide_mode"],
                    state["spiral_orientation"],
                    source_to_preview_roi(state["roi"], scale),
                )
                redraw()
            elif (key & 0xFFFF) in (ord("r"), ord("R")):
                if (state["roi"] is None or not state["guide_visible"] or state["guide_mode"] != GUIDE_SPIRAL):
                    continue
                state_count = spiral_state_count_for_roi(state["roi"])
                state["spiral_orientation"] = (
                    state["spiral_orientation"] + 1
                ) % state_count
                print_guide_status(
                    state["guide_mode"],
                    state["spiral_orientation"],
                    source_to_preview_roi(state["roi"], scale),
                )
                redraw()
            elif key_is_accept(key):
                if state["roi"] is None:
                    print("Select an ROI before accepting.")
                    continue
                return state["roi"], state["vs"], state["hs"]
            elif key_is_cancel(key):
                return None
    finally:
        close_highgui()


def select_resolution(*, for_resize: bool):
    print("")
    print("Select target resolution" if for_resize else "Select target aspect ratio / resolution")
    print("-----------------------------------------------")
    items = list(RESOLUTION_PRESETS.items())
    for i, (key, (width, height, ar)) in enumerate(items, 1):
        print(
            f"{i:2d}  {key:<10} {width:>5}x{height:<5}  "
            f"{ar:<9}  {width / height:.3f}"
        )
    print(f"{len(items) + 1:2d}  Custom")

    while True:
        raw = input("Selection: ").strip()
        try:
            selection = int(raw)
        except ValueError:
            print("Enter a valid number.")
            continue

        if 1 <= selection <= len(items):
            key, value = items[selection - 1]
            width, height, ar = value
            return key, width, height, ar

        if selection == len(items) + 1:
            # Target dimensions are kept even because the result is intended for
            # image/video output and because source ROI dimensions must be even.
            width = ask_positive_even("Target width")
            height = ask_positive_even("Target height")
            g = math.gcd(width, height)
            ar = f"{width // g}:{height // g}"
            return "custom", width, height, ar

        print("Selection out of range.")



def default_orientation(image_width: int, image_height: int) -> str:
    """Follow source orientation; square source defaults to landscape."""
    return "portrait" if image_height > image_width else "landscape"


def orient_dimensions(width: int, height: int, orientation: str) -> tuple[int, int]:
    """Orient canonical dimensions without changing their aspect ratio."""
    long_side = max(int(width), int(height))
    short_side = min(int(width), int(height))

    if long_side == short_side:
        return long_side, short_side

    if orientation == "portrait":
        return short_side, long_side
    return long_side, short_side


def opposite_orientation(orientation: str) -> str:
    return "portrait" if orientation == "landscape" else "landscape"


def largest_aspect_crop(image_width: int, image_height: int,
                        target_width: int, target_height: int):
    """Largest even crop fitting source while approximating target AR."""
    target_ratio = target_width / target_height
    source_ratio = image_width / image_height

    if source_ratio >= target_ratio:
        # Source is too wide: use full height.
        crop_h = image_height
        crop_w = int(math.floor(crop_h * target_ratio))
    else:
        # Source is too tall: use full width.
        crop_w = image_width
        crop_h = int(math.floor(crop_w / target_ratio))

    crop_w -= crop_w % 2
    crop_h -= crop_h % 2

    if crop_w < 2 or crop_h < 2:
        raise ARSelectError("Target aspect ratio produces an invalid crop.")

    # Safety clamp.
    crop_w = min(crop_w, image_width - image_width % 2)
    crop_h = min(crop_h, image_height - image_height % 2)
    return crop_w, crop_h


ANCHORS = {
    1: ("Top left",      0.0, 0.0),
    2: ("Top center",    0.5, 0.0),
    3: ("Top right",     1.0, 0.0),
    4: ("Center left",   0.0, 0.5),
    5: ("Center center", 0.5, 0.5),
    6: ("Center right",  1.0, 0.5),
    7: ("Bottom left",   0.0, 1.0),
    8: ("Bottom center", 0.5, 1.0),
    9: ("Bottom right",  1.0, 1.0),
}


def anchor_factors(anchor_number: int) -> tuple[float, float]:
    """Return normalized x/y factors for a standard 3x3 anchor."""
    try:
        _, fx, fy = ANCHORS[int(anchor_number)]
    except (KeyError, TypeError, ValueError):
        raise ARSelectError(f"Invalid anchor: {anchor_number!r}")
    return fx, fy


def reorient_roi_from_anchor(
    roi,
    new_width: int,
    new_height: int,
    anchor_number: int,
    image_width: int,
    image_height: int,
):
    """Resize/reorient ROI while keeping its selected anchor point fixed.

    The anchor is semantic state (TL/TC/.../BR), not inferred from x/y.
    The result is clamped only if the fixed anchor would otherwise place the
    new ROI outside the source image.
    """
    x, y, old_width, old_height = roi
    fx, fy = anchor_factors(anchor_number)

    anchor_x = x + fx * old_width
    anchor_y = y + fy * old_height

    new_x = int(round(anchor_x - fx * new_width))
    new_y = int(round(anchor_y - fy * new_height))

    new_x = max(0, min(new_x, image_width - new_width))
    new_y = max(0, min(new_y, image_height - new_height))

    return new_x, new_y, int(new_width), int(new_height)


def choose_anchor(image_width: int, image_height: int, roi_width: int, roi_height: int):
    """Choose one of the nine standard crop anchor positions."""
    margin_x = image_width - roi_width
    margin_y = image_height - roi_height

    if margin_x < 0 or margin_y < 0:
        raise ARSelectError("ROI does not fit inside the source image.")

    print("")
    print("Crop position")
    print("-------------")
    for n, (name, _, _) in ANCHORS.items():
        print(f"{n}  {name}")

    while True:
        raw = input("Selection (Default=5 = Center): ").strip()
        if raw == "":
            value = 5
        else:
            try:
                value = int(raw)
            except ValueError:
                print("Enter 1...9.")
                continue

        if value not in ANCHORS:
            print("Enter 1...9.")
            continue

        name, fx, fy = ANCHORS[value]
        x = int(round(margin_x * fx))
        y = int(round(margin_y * fy))
        return value, name, (x, y, roi_width, roi_height)


def choose_resize_anchor(
    image_width: int,
    image_height: int,
    roi_width: int,
    roi_height: int,
):
    """Choose only geometrically meaningful anchors for largest-fit resize crop."""
    margin_x = image_width - roi_width
    margin_y = image_height - roi_height

    if margin_x < 0 or margin_y < 0:
        raise ARSelectError("ROI does not fit inside the source image.")

    # Largest-fit crop may leave no margin at all.
    if margin_x == 0 and margin_y == 0:
        print("")
        print("Crop position: full frame (no margins)")
        return 5, "Center", (0, 0, roi_width, roi_height)

    print("")
    print("Crop position")
    print("-------------")

    # Largest-fit crop can normally leave margins on only one axis.
    if margin_x > 0 and margin_y == 0:
        options = {
            1: ("Left",   0.0),
            2: ("Center", 0.5),
            3: ("Right",  1.0),
        }
        for n, (name, _) in options.items():
            print(f"{n}  {name}")

        while True:
            raw = input("Selection (Default=2 = Center): ").strip()
            if raw == "":
                value = 2
            else:
                try:
                    value = int(raw)
                except ValueError:
                    print("Enter 1...3.")
                    continue

            if value not in options:
                print("Enter 1...3.")
                continue

            name, fx = options[value]
            x = int(round(margin_x * fx))
            y = 0
            anchor_number = {1: 4, 2: 5, 3: 6}[value]
            return anchor_number, name, (x, y, roi_width, roi_height)

    if margin_x == 0 and margin_y > 0:
        options = {
            1: ("Top",    0.0),
            2: ("Center", 0.5),
            3: ("Bottom", 1.0),
        }
        for n, (name, _) in options.items():
            print(f"{n}  {name}")

        while True:
            raw = input("Selection (Default=2 = Center): ").strip()
            if raw == "":
                value = 2
            else:
                try:
                    value = int(raw)
                except ValueError:
                    print("Enter 1...3.")
                    continue

            if value not in options:
                print("Enter 1...3.")
                continue

            name, fy = options[value]
            x = 0
            y = int(round(margin_y * fy))
            anchor_number = {1: 2, 2: 5, 3: 8}[value]
            return anchor_number, name, (x, y, roi_width, roi_height)

    # Fallback for any geometry where both axes still have margins.
    return choose_anchor(
        image_width,
        image_height,
        roi_width,
        roi_height,
    )


def render_movable_roi(
    base_preview,
    roi,
    scale,
    guide_mode=GUIDE_OFF,
    spiral_orientation=2,
):
    display = base_preview.copy()
    rp = source_to_preview_roi(roi, scale)
    display = apply_dim_overlay(display, rp)
    draw_composition_guide(display, rp, guide_mode, spiral_orientation)
    draw_roi_border(display, rp)
    return display


def move_roi_gui(
    image,
    roi,
    *,
    key_debug: bool = False,
    mode: str | None = None,
    canonical_target: tuple[int, int] | None = None,
    orientation: str | None = None,
    anchor_number: int = 5,
):
    h, w = image.shape[:2]
    preview, scale = fit_preview(image)
    x, y, rw, rh = roi
    guide_mode = None
    guide_visible = False
    spiral_orientation = 0  # top-left initial orientation
    small, large = DEFAULT_STEPS
    step_limit = max(large, w, h)

    can_toggle_orientation = (
        mode in {"ar-crop", "resize"}
        and canonical_target is not None
        and canonical_target[0] != canonical_target[1]
        and orientation in {"landscape", "portrait"}
    )

    print("")
    print("ROI position adjustment")
    print("-----------------------")
    print("Arrow keys    = move 1 px")
    print("Shift + arrow = move 10 px")
    print("+ / - / 0    = double / halve / reset movement steps")
    print("S             = show/hide current composition guide")
    print("G             = cycle composition guide (Thirds/Phi/Spiral)")
    print("R             = rotate Golden spiral clockwise")
    if can_toggle_orientation:
        print("O             = toggle crop orientation (Portrait/Landscape)")
    print("Enter / Space = accept")
    print("Q / Esc       = cancel")

    cv2.namedWindow(WINDOW_NAME, cv2.WINDOW_AUTOSIZE)

    try:
        while True:
            display = render_movable_roi(
                preview, (x, y, rw, rh), scale,
                guide_mode if guide_visible else GUIDE_OFF, spiral_orientation,
            )
            dh, dw = display.shape[:2]
            canvas = np.zeros((dh + 27, max(dw, 275), 3), dtype=np.uint8)
            canvas[:dh, :dw] = display
            cv2.putText(canvas, f"Steps {small} / {large} px   + / - / 0",
                        (8, dh + 19), cv2.FONT_HERSHEY_SIMPLEX, .5,
                        (240, 240, 240), 1, cv2.LINE_AA)
            cv2.imshow(WINDOW_NAME, canvas)
            key = cv2.waitKeyEx(30)
            if key < 0:
                continue
            if key_debug:
                print_key_debug(key)

            if key_is(key, STEP_DOUBLE):
                small, large = min(step_limit, small * 2), min(step_limit, large * 2)
                continue
            if key_is(key, STEP_HALVE):
                small, large = max(1, small // 2), max(1, large // 2)
                continue
            if key_is(key, STEP_RESET):
                small, large = DEFAULT_STEPS
                continue

            step = large if shift_pressed() else small
            old_roi = (x, y, rw, rh)
            moved = False

            if key_is(key, ARROW_LEFT):
                x = max(0, x - step)
                moved = (x, y, rw, rh) != old_roi
            elif key_is(key, ARROW_RIGHT):
                x = min(w - rw, x + step)
                moved = (x, y, rw, rh) != old_roi
            elif key_is(key, ARROW_UP):
                y = max(0, y - step)
                moved = (x, y, rw, rh) != old_roi
            elif key_is(key, ARROW_DOWN):
                y = min(h - rh, y + step)
                moved = (x, y, rw, rh) != old_roi
            elif (key & 0xFFFF) in (ord("s"), ord("S")):
                if guide_mode is None:
                    guide_mode = GUIDE_THIRDS
                    guide_visible = True
                else:
                    guide_visible = not guide_visible
                if guide_visible:
                    print_guide_status(
                        guide_mode,
                        spiral_orientation,
                        source_to_preview_roi((x, y, rw, rh), scale),
                    )
                else:
                    print("Composition guide: hidden")
            elif (key & 0xFFFF) in (ord("g"), ord("G")):
                guide_mode = cycle_guide(guide_mode)
                guide_visible = True
                print_guide_status(
                    guide_mode,
                    spiral_orientation,
                    source_to_preview_roi((x, y, rw, rh), scale),
                )
            elif (key & 0xFFFF) in (ord("r"), ord("R")):
                if guide_visible and guide_mode == GUIDE_SPIRAL:
                    state_count = spiral_state_count_for_roi((x, y, rw, rh))
                    spiral_orientation = (
                        spiral_orientation + 1
                    ) % state_count
                    print_guide_status(
                        guide_mode,
                        spiral_orientation,
                        source_to_preview_roi((x, y, rw, rh), scale),
                    )
            elif (key & 0xFFFF) in (ord("o"), ord("O")) and can_toggle_orientation:
                new_orientation = opposite_orientation(orientation)
                target_w, target_h = orient_dimensions(
                    canonical_target[0],
                    canonical_target[1],
                    new_orientation,
                )

                if mode == "ar-crop":
                    new_rw, new_rh = target_w, target_h
                    if new_rw > w or new_rh > h:
                        print(
                            f"{new_orientation.title()} {new_rw}x{new_rh} "
                            f"does not fit source image {w}x{h}."
                        )
                        continue
                else:
                    new_rw, new_rh = largest_aspect_crop(
                        w, h, target_w, target_h
                    )

                # Always preserve the selected semantic Crop position anchor
                # from the CURRENT ROI:
                # TL keeps x/y, TR keeps right/top, CC keeps center, etc.
                x, y, rw, rh = reorient_roi_from_anchor(
                    (x, y, rw, rh),
                    new_rw,
                    new_rh,
                    anchor_number,
                    w,
                    h,
                )
                orientation = new_orientation

                print(
                    f"Crop orientation: {orientation.title()} "
                    f"({target_w}x{target_h})"
                )
                if mode == "resize":
                    print(f"Maximum source crop: {rw}x{rh}")

                # Square ROI changes the number of meaningful spiral states.
                spiral_orientation %= spiral_state_count_for_roi((x, y, rw, rh))
            elif key_is_accept(key):
                return (x, y, rw, rh), orientation
            elif key_is_cancel(key):
                return None

            if moved:
                print(f"ROI: x={x}, y={y}, width={rw}, height={rh}")
    finally:
        close_highgui()


def choose_mode() -> str:
    print("")
    print("Select mode")
    print("-----------")
    print("1  Grid ROI")
    print("2  Aspect-ratio crop")
    print("3  Resize")
    while True:
        raw = input("Selection: ").strip()
        if raw == "1":
            return "grid"
        if raw == "2":
            return "ar-crop"
        if raw == "3":
            return "resize"
        print("Select 1, 2 or 3.")


def build_roi_data(image_width: int, image_height: int, roi, *,
                   method: str, reference: str, extra_selection: dict | None = None):
    x, y, w, h = roi
    selection = {
        "tool": TOOL_NAME,
        "method": method,
        "reference": reference,
    }
    if extra_selection:
        selection.update(extra_selection)

    # ROI is already even; adjustment='grow' keeps compatibility with the
    # established roi_common schema while reporting adjusted=False.
    return roi_common.create_roi(
        image_width,
        image_height,
        x,
        y,
        w,
        h,
        name="roi",
        arbitrary_dimensions=False,
        adjustment="grow",
        selection=selection,
    )


def save_roi_interactive(data: dict, path: Path, force: bool) -> bool:
    overwrite = force
    if path.exists() and not force:
        if not ask_yes_no(f"{path.name} already exists. Overwrite?", default=False):
            print("roi.json not written.")
            return False
        overwrite = True

    roi_common.save_roi(data, path, overwrite=overwrite)
    print(f"Saved: {path}")
    return True


def list_wd_images(wd: Path) -> list[Path]:
    return sorted(
        p for p in wd.iterdir()
        if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS
    )


def list_wd_videos(wd: Path) -> list[Path]:
    return sorted(
        p for p in wd.iterdir()
        if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS
    )


def image_dimensions(path: Path) -> tuple[int, int] | None:
    image = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
    if image is None:
        return None
    h, w = image.shape[:2]
    return int(w), int(h)


def video_dimensions(path: Path) -> tuple[int, int] | None:
    cap = cv2.VideoCapture(str(path))
    try:
        if not cap.isOpened():
            return None
        w = int(round(cap.get(cv2.CAP_PROP_FRAME_WIDTH)))
        h = int(round(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)))
        if w <= 0 or h <= 0:
            return None
        return w, h
    finally:
        cap.release()


def matching_images(paths: Iterable[Path], width: int, height: int):
    matched = []
    skipped = []
    for path in paths:
        dims = image_dimensions(path)
        if dims == (width, height):
            matched.append(path)
        else:
            skipped.append((path, dims))
    return matched, skipped


def output_conflicts(paths: Iterable[Path], output_dir: Path) -> list[Path]:
    return [output_dir / p.name for p in paths if (output_dir / p.name).exists()]


def prepare_output_dir(output_dir: Path, paths: list[Path], force: bool) -> bool:
    conflicts = output_conflicts(paths, output_dir)
    if conflicts and not force:
        print(f"{len(conflicts)} output file(s) already exist in {output_dir.name}/.")
        if not ask_yes_no("Overwrite existing output file(s)?", default=False):
            return False
    output_dir.mkdir(parents=True, exist_ok=True)
    return True


def process_images(paths: list[Path], output_dir: Path, roi,
                   *, target_size: tuple[int, int] | None):
    x, y, w, h = roi
    interpolation = cv2.INTER_AREA

    for i, path in enumerate(paths, 1):
        image = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
        if image is None:
            print(f"Skip unreadable image: {path.name}")
            continue

        cropped = image[y:y + h, x:x + w]
        if target_size is not None:
            cropped = cv2.resize(cropped, target_size, interpolation=interpolation)

        out = output_dir / path.name
        ok = cv2.imwrite(str(out), cropped)
        if not ok:
            raise ARSelectError(f"Unable to write output image: {out}")
        print(f"[{i}/{len(paths)}] {path.name}")


def select_resize_input(wd: Path, source_width: int, source_height: int):
    images = list_wd_images(wd)
    matched, skipped = matching_images(images, source_width, source_height)
    videos = list_wd_videos(wd)

    print("")
    print("Supported input")
    print("---------------")
    options = []
    index = 1

    if matched:
        suffix_counts = {}
        for p in matched:
            suffix_counts[p.suffix.lower()] = suffix_counts.get(p.suffix.lower(), 0) + 1
        desc = ", ".join(f"{n} {ext.upper().lstrip('.')} file(s)"
                         for ext, n in sorted(suffix_counts.items()))
        print(f"{index}  Images: {desc}")
        options.append(("images", matched))
        index += 1

    for video in videos:
        dims = video_dimensions(video)
        if dims != (source_width, source_height):
            continue
        print(f"{index}  {video.name}")
        options.append(("video", video))
        index += 1

    if skipped:
        print(f"Note: {len(skipped)} image file(s) have different geometry and are not selectable.")

    if not options:
        print("No supported WD input matches the reference geometry.")
        return None

    while True:
        raw = input("Selection: ").strip()
        try:
            value = int(raw)
        except ValueError:
            print("Enter a valid number.")
            continue
        if 1 <= value <= len(options):
            return options[value - 1]
        print("Selection out of range.")


def ffmpeg_resize_video(source: Path, destination: Path, roi,
                        target_size: tuple[int, int], *, force: bool):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise ARSelectError("ffmpeg not found in PATH.")

    x, y, w, h = roi
    tw, th = target_size
    vf = f"crop={w}:{h}:{x}:{y},scale={tw}:{th}:flags=lanczos"

    cmd = [
        ffmpeg,
        "-y" if force else "-n",
        "-i", str(source),
        "-map", "0:v:0",
        "-map", "0:a?",
        "-vf", vf,
        "-c:v", "libx264",
        "-crf", "18",
        "-preset", "medium",
        "-pix_fmt", "yuv420p",
        "-c:a", "copy",
        str(destination),
    ]
    print("")
    print("Running ffmpeg...")
    result = subprocess.run(cmd)
    if result.returncode != 0:
        raise ARSelectError(f"ffmpeg failed with exit code {result.returncode}")


def print_roi_summary(mode: str, image_width: int, image_height: int, roi,
                      target_size: tuple[int, int] | None = None,
                      target_ar: str | None = None):
    x, y, w, h = roi
    print("")
    print("Selection summary")
    print("-----------------")
    print(f"Mode:             {mode}")
    print(f"Input geometry:   {image_width}x{image_height}")
    if mode == "Aspect-ratio crop":
        print(f"Crop size:         {roi[2]}x{roi[3]}")
    if target_size is not None:
        print(f"Target:           {target_size[0]}x{target_size[1]}")
    if target_ar is not None:
        print(f"Target AR:        {target_ar}")
    print("")
    print("ROI:")
    print(f"X:                {x}")
    print(f"Y:                {y}")
    print(f"Width:            {w}")
    print(f"Height:           {h}")
    print(f"ROI AR:           {w / h:.8f}")


def acquire_reference(args):
    raw = args.image
    if raw is None:
        raw = input("Input image (Enter = generic image): ").strip()

    if raw:
        path = Path(raw).expanduser()
        image = read_image(path)
        h, w = image.shape[:2]
        reference = str(path)
        print(f"Reference image: {path}")
        print(f"Image size:      {w}x{h}")
        print(f"Aspect ratio:    {format_aspect_ratio(int(w), int(h))}")
        return image, int(w), int(h), reference, path

    width = ask_positive_even("Generic image width", default=1920)
    height = ask_positive_even("Generic image height", default=1080)
    image = create_generic_image(width, height)
    reference = f"generic-{width}x{height}"
    print(f"Generated generic image: {width}x{height}")
    print(f"Aspect ratio:           {format_aspect_ratio(width, height)}")
    return image, width, height, reference, None


def main() -> int:
    args = parse_args()
    wd = Path.cwd()

    if args.key_debug:
        try:
            ui_backend = cv2.currentUIFramework()
        except Exception:
            ui_backend = "<unavailable>"
        print("KEY DEBUG: ON", flush=True)
        print(f"OpenCV: {cv2.__version__}", flush=True)
        print(f"HighGUI backend: {ui_backend}", flush=True)
        print(f"Debug log: {wd / 'key-debug.log'}", flush=True)
        try:
            with open(wd / "key-debug.log", "w", encoding="utf-8") as debug_file:
                debug_file.write("KEY DEBUG: ON\n")
                debug_file.write(f"OpenCV: {cv2.__version__}\n")
                debug_file.write(f"HighGUI backend: {ui_backend}\n")
        except OSError:
            pass

    try:
        image, image_width, image_height, reference, image_path = acquire_reference(args)
        mode = choose_mode()

        target_size = None
        target_ar = None
        preset_name = None
        extra_selection = {}

        if mode == "grid":
            result = select_grid_roi(image, key_debug=args.key_debug)
            if result is None:
                print("Selection cancelled.")
                return 1
            roi, vs, hs = result
            extra_selection = {
                "vertical_splits": vs,
                "horizontal_splits": hs,
            }
            method = "grid-gui"
            mode_label = "Grid ROI"

        else:
            preset_name, target_width, target_height, target_ar = select_resolution(
                for_resize=(mode == "resize")
            )

            # Preset/custom dimensions are canonical and do not encode
            # orientation.  The initial orientation follows the source image;
            # a square source defaults to landscape.
            orientation = default_orientation(image_width, image_height)
            oriented_width, oriented_height = orient_dimensions(
                target_width, target_height, orientation
            )

            if mode == "ar-crop":
                # Crop mode: oriented dimensions are the exact crop size.
                # No resize is performed.
                if oriented_width > image_width or oriented_height > image_height:
                    alternate = opposite_orientation(orientation)
                    alt_w, alt_h = orient_dimensions(
                        target_width, target_height, alternate
                    )
                    if alt_w <= image_width and alt_h <= image_height:
                        orientation = alternate
                        oriented_width, oriented_height = alt_w, alt_h
                    else:
                        raise ARSelectError(
                            "Selected crop size does not fit inside the source "
                            f"image {image_width}x{image_height} in either orientation."
                        )

                crop_w = oriented_width
                crop_h = oriented_height
                print("")
                print(
                    f"Crop size:           {crop_w}x{crop_h} "
                    f"({orientation.title()})"
                )
            else:
                # Resize mode: oriented dimensions are the final output size.
                # First create the largest source crop with the same aspect ratio.
                crop_w, crop_h = largest_aspect_crop(
                    image_width,
                    image_height,
                    oriented_width,
                    oriented_height,
                )
                print("")
                print(f"Maximum source crop: {crop_w}x{crop_h}")
                print(
                    f"Output resolution:   {oriented_width}x{oriented_height} "
                    f"({orientation.title()})"
                )

            if mode == "resize":
                anchor_number, anchor_name, initial_roi = choose_resize_anchor(
                    image_width, image_height, crop_w, crop_h
                )
            else:
                anchor_number, anchor_name, initial_roi = choose_anchor(
                    image_width, image_height, crop_w, crop_h
                )
            print(f"Initial position: {anchor_name}")

            gui_result = move_roi_gui(
                image,
                initial_roi,
                key_debug=args.key_debug,
                mode=mode,
                canonical_target=(target_width, target_height),
                orientation=orientation,
                anchor_number=anchor_number,
            )
            if gui_result is None:
                print("Selection cancelled.")
                return 1
            roi, orientation = gui_result
            oriented_width, oriented_height = orient_dimensions(
                target_width, target_height, orientation
            )

            extra_selection = {
                "preset": preset_name,
                "target_aspect_ratio": target_ar,
                "orientation": orientation,
                "anchor": anchor_number,
                "anchor_name": anchor_name,
            }

            if mode == "ar-crop":
                method = "aspect-ratio-gui"
                mode_label = "Aspect-ratio crop"
            else:
                method = "resize-gui"
                mode_label = "Resize"
                target_size = (oriented_width, oriented_height)
                extra_selection["target_width"] = oriented_width
                extra_selection["target_height"] = oriented_height

        print_roi_summary(
            mode_label,
            image_width,
            image_height,
            roi,
            target_size=target_size,
            target_ar=target_ar,
        )

        # roi.json is meaningful for grid and crop modes.  Resize mode also has
        # a source ROI, but the agreed workflow reserves roi.json for non-resize.
        if mode != "resize":
            if ask_yes_no("Save roi.json?", default=True):
                data = build_roi_data(
                    image_width,
                    image_height,
                    roi,
                    method=method,
                    reference=reference,
                    extra_selection=extra_selection,
                )
                save_roi_interactive(data, wd / roi_common.ROI_FILENAME, args.force)

        if mode in {"grid", "ar-crop"}:
            if not ask_yes_no("Crop image files in working directory?", default=False):
                print("Done.")
                return 0

            images = list_wd_images(wd)
            matched, skipped = matching_images(images, image_width, image_height)
            if skipped:
                print(f"{len(skipped)} image file(s) skipped because geometry differs.")
            if not matched:
                print("No supported image files match the reference geometry.")
                return 0

            print(f"Matching images: {len(matched)}")
            if not ask_yes_no(
                f"Crop {len(matched)} image file(s) using selected ROI?",
                default=False,
            ):
                print("Crop cancelled.")
                return 0

            output_dir = wd / "roi"
            if not prepare_output_dir(output_dir, matched, args.force):
                print("Crop cancelled.")
                return 0

            process_images(matched, output_dir, roi, target_size=None)
            print(f"Output directory: {output_dir}")
            return 0

        # Resize mode.
        selection = select_resize_input(wd, image_width, image_height)
        if selection is None:
            return 0

        kind, source = selection
        output_dir = wd / "resize"

        if kind == "images":
            paths = source
            print("")
            print(f"Resize {len(paths)} image file(s) to "
                  f"{target_size[0]}x{target_size[1]}.")
            if not ask_yes_no("Proceed?", default=False):
                print("Resize cancelled.")
                return 0
            if not prepare_output_dir(output_dir, paths, args.force):
                print("Resize cancelled.")
                return 0
            process_images(paths, output_dir, roi, target_size=target_size)
            print(f"Output directory: {output_dir}")
            return 0

        video = source
        destination = output_dir / video.name
        print("")
        print(f"Video:             {video.name}")
        print(f"Source geometry:   {image_width}x{image_height}")
        print(f"Crop:              {roi[2]}x{roi[3]} at ({roi[0]},{roi[1]})")
        print(f"Output resolution: {target_size[0]}x{target_size[1]}")
        if not ask_yes_no("Proceed?", default=False):
            print("Resize cancelled.")
            return 0

        if destination.exists() and not args.force:
            if not ask_yes_no(
                f"{destination.name} already exists in resize/. Overwrite?",
                default=False,
            ):
                print("Resize cancelled.")
                return 0

        output_dir.mkdir(parents=True, exist_ok=True)
        ffmpeg_resize_video(video, destination, roi, target_size, force=True)
        print(f"Output: {destination}")
        return 0

    except (ARSelectError, FileNotFoundError, roi_common.ROIError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nCancelled.")
        return 130


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    finally:
        close_highgui()
