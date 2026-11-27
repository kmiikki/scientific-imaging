#!/usr/bin/env python3
# (C) Kim Miikki and Alp Karakoc 2020
"""Create roi.json by manually selecting an ROI from an existing image."""

from __future__ import annotations

# Resolve shared helpers relative to the source/payload, including symlinked commands.
if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--version"]:
        print("roi-select.py 1.0.0")
        raise SystemExit(0)

from pathlib import Path as _ModulePath
import sys as _module_sys
_shared_modules = _ModulePath(__file__).resolve().parents[3] / "shared" / "usb-tools" / "camera_tests_10"
if _shared_modules.is_dir():
    _module_sys.path.insert(0, str(_shared_modules))

import argparse
import ctypes
import ctypes.util
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

# Suppress the harmless GTK/AT-SPI accessibility bridge warning that can
# occasionally be emitted by OpenCV HighGUI on Linux.  Set this before cv2
# is imported so GTK sees it during initialization.
os.environ.setdefault("NO_AT_BRIDGE", "1")

import cv2

import roi_common


TOOL_NAME = "roi-select.py"
WINDOW_NAME = "ROI selection"
SELECTED_FILENAME = "roi.png"
INITIAL_SCREEN_FRACTION = 0.80


class SelectROIError(ValueError):
    """Raised for invalid roi-select.py input or operation."""


class _X11PointerTracker:
    """Poll the global pointer on X11 so release works outside HighGUI image."""

    _BUTTON1_MASK = 1 << 8

    def __init__(self) -> None:
        self._lib = None
        self._display = None
        self._root = 0

        if not sys.platform.startswith("linux") or not os.environ.get("DISPLAY"):
            return

        library = ctypes.util.find_library("X11")
        if not library:
            return

        try:
            lib = ctypes.CDLL(library)
            lib.XOpenDisplay.argtypes = [ctypes.c_char_p]
            lib.XOpenDisplay.restype = ctypes.c_void_p
            lib.XDefaultScreen.argtypes = [ctypes.c_void_p]
            lib.XDefaultScreen.restype = ctypes.c_int
            lib.XRootWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
            lib.XRootWindow.restype = ctypes.c_ulong
            lib.XQueryPointer.argtypes = [
                ctypes.c_void_p,
                ctypes.c_ulong,
                ctypes.POINTER(ctypes.c_ulong),
                ctypes.POINTER(ctypes.c_ulong),
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_uint),
            ]
            lib.XQueryPointer.restype = ctypes.c_int
            lib.XCloseDisplay.argtypes = [ctypes.c_void_p]
            lib.XCloseDisplay.restype = ctypes.c_int

            display = lib.XOpenDisplay(None)
            if not display:
                return

            screen = lib.XDefaultScreen(display)
            root = lib.XRootWindow(display, screen)
            self._lib = lib
            self._display = display
            self._root = int(root)
        except (OSError, AttributeError):
            self.close()

    @property
    def available(self) -> bool:
        return self._lib is not None and self._display is not None

    def query(self) -> tuple[int, int, bool] | None:
        if not self.available:
            return None

        root_return = ctypes.c_ulong()
        child_return = ctypes.c_ulong()
        root_x = ctypes.c_int()
        root_y = ctypes.c_int()
        win_x = ctypes.c_int()
        win_y = ctypes.c_int()
        mask = ctypes.c_uint()

        try:
            ok = self._lib.XQueryPointer(
                self._display,
                self._root,
                ctypes.byref(root_return),
                ctypes.byref(child_return),
                ctypes.byref(root_x),
                ctypes.byref(root_y),
                ctypes.byref(win_x),
                ctypes.byref(win_y),
                ctypes.byref(mask),
            )
        except (OSError, ValueError):
            return None

        if not ok:
            return None
        return root_x.value, root_y.value, bool(mask.value & self._BUTTON1_MASK)

    def close(self) -> None:
        if self._lib is not None and self._display is not None:
            try:
                self._lib.XCloseDisplay(self._display)
            except (OSError, ValueError):
                pass
        self._lib = None
        self._display = None
        self._root = 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Create roi.json by manually selecting an ROI from an image."
    )
    parser.add_argument(
        "image",
        metavar="IMAGE",
        help="Image file used for GUI ROI selection.",
    )

    dimension_policy = parser.add_mutually_exclusive_group()
    dimension_policy.add_argument(
        "-s",
        "--shrink",
        action="store_true",
        help="Shrink odd ROI dimensions to even values instead of growing them.",
    )
    dimension_policy.add_argument(
        "-a",
        "--arbitrary",
        action="store_true",
        help="Allow arbitrary ROI dimensions without even-dimension adjustment.",
    )

    parser.add_argument(
        "-c",
        "--classic",
        action="store_true",
        help="Use the classic OpenCV cv2.selectROI() selector.",
    )
    parser.add_argument(
        "-f",
        "--force",
        action="store_true",
        help="Overwrite an existing output file.",
    )
    parser.add_argument(
        "-o",
        "--output",
        metavar="FILE",
        default=roi_common.ROI_FILENAME,
        help=f"Output file. Default: {roi_common.ROI_FILENAME}",
    )
    parser.add_argument(
        "--full-path",
        action="store_true",
        help="Show and store full paths instead of portable relative paths.",
    )
    return parser.parse_args()


def read_image(path: Path):
    image_path = path.expanduser()

    if not image_path.exists():
        raise FileNotFoundError(image_path)
    if not image_path.is_file():
        raise SelectROIError("image path is not a file")

    try:
        image = cv2.imread(str(image_path), cv2.IMREAD_UNCHANGED)
    except cv2.error as exc:
        raise SelectROIError("unable to read image file") from exc

    if image is None:
        raise SelectROIError("unable to read image file")

    height, width = image.shape[:2]
    if width <= 0 or height <= 0:
        raise SelectROIError("image has invalid dimensions")

    return image


@dataclass(frozen=True)
class PreviewGeometry:
    canvas_width: int
    canvas_height: int
    image_left: int
    image_top: int
    image_width: int
    image_height: int

    @property
    def image_right(self) -> int:
        return self.image_left + self.image_width - 1

    @property
    def image_bottom(self) -> int:
        return self.image_top + self.image_height - 1


@dataclass
class SelectionState:
    image: object
    image_width: int
    image_height: int
    arbitrary_dimensions: bool
    adjustment: str
    geometry: PreviewGeometry
    display: object
    anchor_canvas: tuple[int, int] | None = None
    last_canvas: tuple[int, int] | None = None
    dragging: bool = False
    drag_intersects_image: bool = False
    raw_roi: tuple[int, int, int, int] | None = None
    final_roi: tuple[int, int, int, int] | None = None
    pointer: object | None = None
    pointer_reference_screen: tuple[int, int] | None = None
    pointer_reference_canvas: tuple[int, int] | None = None
    canvas_per_screen: tuple[float, float] | None = None
    viewport: tuple[int, int, int, int] | None = None
    pointer_canvas: tuple[int, int] | None = None


def _screen_size() -> tuple[int, int]:
    """Return the primary screen resolution without opening a camera stream.

    Linux is the primary target.  xrandr is preferred there; tkinter is a
    best-effort cross-platform fallback so the selector remains usable on the
    Windows bonus path as well.
    """
    if sys.platform.startswith("linux") and shutil.which("xrandr"):
        try:
            result = subprocess.run(
                ["xrandr", "--current"],
                text=True,
                capture_output=True,
                check=False,
                timeout=2.0,
            )
            if result.returncode == 0:
                for line in result.stdout.splitlines():
                    match = re.search(r"\b(\d+)x(\d+)(?:\.\d+)?\*", line)
                    if match:
                        return int(match.group(1)), int(match.group(2))
        except (OSError, subprocess.SubprocessError):
            pass

    try:
        import tkinter as tk

        root = tk.Tk()
        root.withdraw()
        width = int(root.winfo_screenwidth())
        height = int(root.winfo_screenheight())
        root.destroy()
        if width > 0 and height > 0:
            return width, height
    except Exception:
        pass

    return 1920, 1080


def _initial_window_size(
    image_width: int,
    image_height: int,
    *,
    screen_width: int | None = None,
    screen_height: int | None = None,
) -> tuple[int, int]:
    """Aspect-fit the native image into 80% of the current screen.

    The normal selector never upscales above native image size.  Fullscreen is
    a separate F-toggle, so even on a small display it remains a visibly larger
    working mode.
    """
    if screen_width is None or screen_height is None:
        screen_width, screen_height = _screen_size()

    max_width = max(1, int(screen_width * INITIAL_SCREEN_FRACTION))
    max_height = max(1, int(screen_height * INITIAL_SCREEN_FRACTION))
    scale = min(1.0, max_width / image_width, max_height / image_height)
    return (
        max(1, int(round(image_width * scale))),
        max(1, int(round(image_height * scale))),
    )


def _compute_preview_geometry(
    source_width: int,
    source_height: int,
    canvas_width: int,
    canvas_height: int,
) -> PreviewGeometry:
    if min(source_width, source_height, canvas_width, canvas_height) <= 0:
        raise SelectROIError("invalid preview geometry")

    if canvas_width * source_height <= canvas_height * source_width:
        display_width = canvas_width
        display_height = max(1, int(round(source_height * canvas_width / source_width)))
        display_height = min(display_height, canvas_height)
    else:
        display_height = canvas_height
        display_width = max(1, int(round(source_width * canvas_height / source_height)))
        display_width = min(display_width, canvas_width)

    image_left = (canvas_width - display_width) // 2
    image_top = (canvas_height - display_height) // 2

    return PreviewGeometry(
        canvas_width=canvas_width,
        canvas_height=canvas_height,
        image_left=image_left,
        image_top=image_top,
        image_width=display_width,
        image_height=display_height,
    )


def _point_inside_preview(point: tuple[int, int], geometry: PreviewGeometry) -> bool:
    x, y = point
    return (
        geometry.image_left <= x <= geometry.image_right
        and geometry.image_top <= y <= geometry.image_bottom
    )


def _clamp_to_preview(
    point: tuple[int, int],
    geometry: PreviewGeometry,
) -> tuple[int, int]:
    x, y = point
    return (
        min(max(int(x), geometry.image_left), geometry.image_right),
        min(max(int(y), geometry.image_top), geometry.image_bottom),
    )


def _canvas_to_image(
    point: tuple[int, int],
    geometry: PreviewGeometry,
    source_width: int,
    source_height: int,
    viewport: tuple[int, int, int, int] | None = None,
) -> tuple[int, int]:
    vx, vy, vw, vh = viewport or (0, 0, source_width, source_height)
    x, y = _clamp_to_preview(point, geometry)
    local_x = x - geometry.image_left
    local_y = y - geometry.image_top

    if geometry.image_width <= 1 or vw <= 1:
        image_x = 0
    else:
        image_x = (
            local_x * (vw - 1) + (geometry.image_width - 1) // 2
        ) // (geometry.image_width - 1)

    if geometry.image_height <= 1 or vh <= 1:
        image_y = 0
    else:
        image_y = (
            local_y * (vh - 1) + (geometry.image_height - 1) // 2
        ) // (geometry.image_height - 1)

    return vx + int(image_x), vy + int(image_y)


def _image_roi_to_canvas(
    roi: tuple[int, int, int, int],
    geometry: PreviewGeometry,
    source_width: int,
    source_height: int,
    viewport: tuple[int, int, int, int] | None = None,
) -> tuple[int, int, int, int] | None:
    x0, y0, width, height = roi
    vx, vy, vw, vh = viewport or (0, 0, source_width, source_height)
    x1 = min(x0 + width - 1, vx + vw - 1)
    y1 = min(y0 + height - 1, vy + vh - 1)
    x0, y0 = max(x0, vx), max(y0, vy)
    if x1 < x0 or y1 < y0:
        return None
    x0, y0, x1, y1 = x0 - vx, y0 - vy, x1 - vx, y1 - vy

    display_x0 = geometry.image_left + (x0 * geometry.image_width) // vw
    display_y0 = geometry.image_top + (y0 * geometry.image_height) // vh

    # Map the far pixel boundary and then step back one display pixel.  This
    # makes the drawn rectangle cover the displayed area of the complete ROI.
    display_x1 = (
        geometry.image_left
        + ((x1 + 1) * geometry.image_width + vw - 1) // vw
        - 1
    )
    display_y1 = (
        geometry.image_top
        + ((y1 + 1) * geometry.image_height + vh - 1) // vh
        - 1
    )

    display_x0 = min(max(display_x0, geometry.image_left), geometry.image_right)
    display_x1 = min(max(display_x1, geometry.image_left), geometry.image_right)
    display_y0 = min(max(display_y0, geometry.image_top), geometry.image_bottom)
    display_y1 = min(max(display_y1, geometry.image_top), geometry.image_bottom)
    return display_x0, display_y0, display_x1, display_y1


def _segment_intersects_preview(
    start: tuple[int, int],
    end: tuple[int, int],
    geometry: PreviewGeometry,
) -> bool:
    """Return True when a drag segment crosses the displayed image rectangle."""

    x0, y0 = start
    x1, y1 = end
    left = geometry.image_left
    right = geometry.image_right
    top = geometry.image_top
    bottom = geometry.image_bottom

    if _point_inside_preview(start, geometry) or _point_inside_preview(end, geometry):
        return True

    dx = x1 - x0
    dy = y1 - y0
    t_min = 0.0
    t_max = 1.0

    for p, q in (
        (-dx, x0 - left),
        (dx, right - x0),
        (-dy, y0 - top),
        (dy, bottom - y0),
    ):
        if p == 0:
            if q < 0:
                return False
            continue
        t = q / p
        if p < 0:
            if t > t_max:
                return False
            t_min = max(t_min, t)
        else:
            if t < t_min:
                return False
            t_max = min(t_max, t)

    return t_min <= t_max


def _drag_roi(
    anchor: tuple[int, int],
    point: tuple[int, int],
) -> tuple[int, int, int, int]:
    x_start, y_start = anchor
    x_end, y_end = point
    x0 = min(x_start, x_end)
    y0 = min(y_start, y_end)
    x1 = max(x_start, x_end)
    y1 = max(y_start, y_end)
    return x0, y0, x1 - x0 + 1, y1 - y0 + 1


def _rectangle_color(image):
    if len(image.shape) == 2:
        return 255
    if image.shape[2] == 1:
        return 255
    if image.shape[2] == 4:
        return (0, 255, 0, 255)
    return (0, 255, 0)


def _make_preview_canvas(image, geometry: PreviewGeometry):
    interpolation = (
        cv2.INTER_AREA
        if geometry.image_width < image.shape[1] or geometry.image_height < image.shape[0]
        else cv2.INTER_LINEAR
    )
    resized = cv2.resize(
        image,
        (geometry.image_width, geometry.image_height),
        interpolation=interpolation,
    )

    left = geometry.image_left
    top = geometry.image_top
    right = geometry.canvas_width - geometry.image_width - left
    bottom = geometry.canvas_height - geometry.image_height - top

    return cv2.copyMakeBorder(
        resized,
        top,
        bottom,
        left,
        right,
        cv2.BORDER_CONSTANT,
        value=0,
    )


def _render_state(
    state: SelectionState,
    *,
    drag_point: tuple[int, int] | None = None,
):
    display = _make_preview_canvas(state.image, state.geometry)

    if state.final_roi is not None:
        rectangle = _image_roi_to_canvas(
            state.final_roi,
            state.geometry,
            state.image_width,
            state.image_height,
            state.viewport,
        )
        if rectangle is not None:
            x0, y0, x1, y1 = rectangle
            cv2.rectangle(
                display,
                (x0, y0),
                (x1, y1),
                _rectangle_color(display),
                thickness=2,
            )
    elif (
        state.dragging
        and state.anchor_canvas is not None
        and drag_point is not None
    ):
        # During the drag, draw the raw canvas-space rectangle exactly where
        # the pointer is, including over the black GUI margins.  Do not clamp
        # to the displayed image yet: clamping and image-coordinate mapping
        # happen only when the mouse button is released.
        start_x = min(max(int(state.anchor_canvas[0]), 0), state.geometry.canvas_width - 1)
        start_y = min(max(int(state.anchor_canvas[1]), 0), state.geometry.canvas_height - 1)
        end_x = min(max(int(drag_point[0]), 0), state.geometry.canvas_width - 1)
        end_y = min(max(int(drag_point[1]), 0), state.geometry.canvas_height - 1)
        x0 = min(start_x, end_x)
        y0 = min(start_y, end_y)
        x1 = max(start_x, end_x)
        y1 = max(start_y, end_y)
        cv2.rectangle(
            display,
            (x0, y0),
            (x1, y1),
            _rectangle_color(display),
            thickness=2,
        )

    state.display = display
    return display


def _final_roi_from_raw_values(
    image_width: int,
    image_height: int,
    raw_roi: tuple[int, int, int, int],
    *,
    arbitrary_dimensions: bool,
    adjustment: str,
) -> tuple[int, int, int, int]:
    x0, y0, width, height = raw_roi
    preview = roi_common.create_roi(
        image_width,
        image_height,
        x0,
        y0,
        width,
        height,
        arbitrary_dimensions=arbitrary_dimensions,
        adjustment=adjustment,
    )
    absolute = preview["roi"]["absolute"]
    return (
        absolute["x0"],
        absolute["y0"],
        absolute["width"],
        absolute["height"],
    )


def _final_roi_from_raw(
    state: SelectionState,
    raw_roi: tuple[int, int, int, int],
) -> tuple[int, int, int, int]:
    return _final_roi_from_raw_values(
        state.image_width,
        state.image_height,
        raw_roi,
        arbitrary_dimensions=state.arbitrary_dimensions,
        adjustment=state.adjustment,
    )


def _finish_drag(state: SelectionState, point: tuple[int, int]) -> None:
    """Finish an active drag at *point*, which may lie in a GUI margin."""

    if not state.dragging or state.anchor_canvas is None:
        return

    previous = state.last_canvas if state.last_canvas is not None else state.anchor_canvas
    if _segment_intersects_preview(previous, point, state.geometry):
        state.drag_intersects_image = True

    anchor = state.anchor_canvas
    state.dragging = False
    state.anchor_canvas = None
    state.last_canvas = None

    if not state.drag_intersects_image:
        state.drag_intersects_image = False
        state.raw_roi = None
        state.final_roi = None
        cv2.imshow(WINDOW_NAME, _render_state(state))
        print("Selection ignored: drag did not intersect the image.")
        return

    # Both endpoints are intentionally clamped only here, at release time.
    # Therefore a drag may start or finish anywhere in the black GUI margins;
    # the corresponding endpoint becomes the nearest displayed image edge.
    image_anchor = _canvas_to_image(
        anchor,
        state.geometry,
        state.image_width,
        state.image_height,
        state.viewport,
    )
    image_point = _canvas_to_image(
        point,
        state.geometry,
        state.image_width,
        state.image_height,
        state.viewport,
    )
    raw_roi = _drag_roi(image_anchor, image_point)

    try:
        final_roi = _final_roi_from_raw(state, raw_roi)
    except roi_common.ROIError as exc:
        state.drag_intersects_image = False
        state.raw_roi = None
        state.final_roi = None
        cv2.imshow(WINDOW_NAME, _render_state(state))
        print(f"Selection error: {exc}", file=sys.stderr)
        return

    state.drag_intersects_image = False
    state.raw_roi = raw_roi
    state.final_roi = final_roi
    cv2.imshow(WINDOW_NAME, _render_state(state))

    raw_x0, raw_y0, raw_width, raw_height = raw_roi
    final_x0, final_y0, final_width, final_height = final_roi
    print(f"Selected:   {raw_x0},{raw_y0},{raw_width},{raw_height}")
    if final_roi != raw_roi:
        print(
            f"Adjusted:   {final_x0},{final_y0},{final_width},{final_height} "
            f"({state.adjustment})"
        )
    else:
        print(f"Final ROI:  {final_x0},{final_y0},{final_width},{final_height}")


def _update_pointer_reference(
    state: SelectionState,
    point: tuple[int, int],
) -> None:
    """Calibrate X11 screen coordinates against OpenCV canvas coordinates.

    GTK mouse callbacks are already mapped back to the fixed preview Mat.
    X11, on the other hand, reports root-window coordinates.  Store one
    simultaneous point from both systems so movement outside HighGUI's
    rendered image can be extrapolated without assuming where the GTK window
    is located on the desktop.
    """

    pointer = state.pointer
    if pointer is None or not getattr(pointer, "available", False):
        return

    sample = pointer.query()
    if sample is None:
        return

    screen_x, screen_y, _left_down = sample

    try:
        _image_x, _image_y, rendered_width, rendered_height = cv2.getWindowImageRect(
            WINDOW_NAME
        )
    except cv2.error:
        return

    rendered_width = int(rendered_width)
    rendered_height = int(rendered_height)
    if rendered_width <= 0 or rendered_height <= 0:
        return

    state.pointer_reference_screen = (int(screen_x), int(screen_y))
    state.pointer_reference_canvas = (int(point[0]), int(point[1]))
    state.canvas_per_screen = (
        state.geometry.canvas_width / rendered_width,
        state.geometry.canvas_height / rendered_height,
    )


def _mouse_callback(event: int, x: int, y: int, flags: int, state: SelectionState) -> None:
    point = (int(x), int(y))
    if _point_inside_preview(point, state.geometry):
        state.pointer_canvas = point
    _update_pointer_reference(state, point)

    if event == cv2.EVENT_LBUTTONDOWN:
        state.anchor_canvas = point
        state.last_canvas = point
        state.dragging = True
        state.drag_intersects_image = _point_inside_preview(point, state.geometry)
        state.raw_roi = None
        state.final_roi = None
        cv2.imshow(WINDOW_NAME, _render_state(state, drag_point=point))
        return

    if event == cv2.EVENT_MOUSEMOVE and state.dragging and state.anchor_canvas is not None:
        previous = state.last_canvas if state.last_canvas is not None else state.anchor_canvas
        if _segment_intersects_preview(previous, point, state.geometry):
            state.drag_intersects_image = True
        state.last_canvas = point

        if not (flags & cv2.EVENT_FLAG_LBUTTON):
            _finish_drag(state, point)
            return

        # While the pointer is inside the rendered image, this callback is the
        # sole authority for the drag position.  External X11 polling must not
        # redraw the same drag in a second coordinate system.
        cv2.imshow(WINDOW_NAME, _render_state(state, drag_point=point))
        return

    if event == cv2.EVENT_LBUTTONUP:
        _finish_drag(state, point)
        return

    if event == cv2.EVENT_RBUTTONDOWN:
        state.anchor_canvas = None
        state.last_canvas = None
        state.dragging = False
        state.drag_intersects_image = False
        state.raw_roi = None
        state.final_roi = None
        cv2.imshow(WINDOW_NAME, _render_state(state))


def _screen_to_canvas(
    screen_point: tuple[int, int],
    state: SelectionState,
) -> tuple[int, int] | None:
    """Extrapolate a root-screen point from the latest callback calibration."""

    if (
        state.pointer_reference_screen is None
        or state.pointer_reference_canvas is None
        or state.canvas_per_screen is None
    ):
        return None

    sx, sy = screen_point
    ref_sx, ref_sy = state.pointer_reference_screen
    ref_cx, ref_cy = state.pointer_reference_canvas
    scale_x, scale_y = state.canvas_per_screen

    cx = ref_cx + round((int(sx) - ref_sx) * scale_x)
    cy = ref_cy + round((int(sy) - ref_sy) * scale_y)
    return int(cx), int(cy)


def _window_client_screen_rect(
    state: SelectionState,
) -> tuple[int, int, int, int] | None:
    """Estimate the whole GTK image widget in root-screen coordinates.

    The estimate is anchored to the latest simultaneous OpenCV/X11 pointer
    sample, so it does not depend on GTK's backend-specific interpretation of
    getWindowImageRect() x/y coordinates.
    """

    if (
        state.pointer_reference_screen is None
        or state.pointer_reference_canvas is None
        or state.canvas_per_screen is None
    ):
        return None

    try:
        _x, _y, image_width, image_height = cv2.getWindowImageRect(WINDOW_NAME)
        window_ratio = float(
            cv2.getWindowProperty(WINDOW_NAME, cv2.WND_PROP_ASPECT_RATIO)
        )
    except (cv2.error, TypeError, ValueError):
        return None

    image_width = int(image_width)
    image_height = int(image_height)
    if image_width <= 0 or image_height <= 0 or window_ratio <= 0:
        return None

    ref_sx, ref_sy = state.pointer_reference_screen
    ref_cx, ref_cy = state.pointer_reference_canvas
    scale_x, scale_y = state.canvas_per_screen
    if scale_x <= 0 or scale_y <= 0:
        return None

    # Convert the calibrated canvas coordinate back to the rendered image's
    # root-screen origin.  GTK maps event coordinates using original_size /
    # scaled_size, so use pixel-count scaling here rather than endpoint scaling.
    image_left = ref_sx - ref_cx / scale_x
    image_top = ref_sy - ref_cy / scale_y

    canvas_ratio = state.geometry.canvas_width / state.geometry.canvas_height
    if window_ratio >= canvas_ratio:
        client_height = image_height
        client_width = max(image_width, int(round(client_height * window_ratio)))
        client_left = image_left - (client_width - image_width) / 2.0
        client_top = image_top
    else:
        client_width = image_width
        client_height = max(image_height, int(round(client_width / window_ratio)))
        client_left = image_left
        client_top = image_top - (client_height - image_height) / 2.0

    return (
        int(round(client_left)),
        int(round(client_top)),
        int(client_width),
        int(client_height),
    )


def _screen_point_inside_client(
    point: tuple[int, int],
    state: SelectionState,
) -> bool:
    rect = _window_client_screen_rect(state)
    if rect is None:
        return False
    x, y = point
    left, top, width, height = rect
    return left <= x < left + width and top <= y < top + height


def _point_outside_canvas(point: tuple[int, int], state: SelectionState) -> bool:
    x, y = point
    return not (
        0 <= x < state.geometry.canvas_width
        and 0 <= y < state.geometry.canvas_height
    )


def _start_external_drag(state: SelectionState, point: tuple[int, int]) -> None:
    state.anchor_canvas = point
    state.last_canvas = point
    state.dragging = True
    state.drag_intersects_image = False
    state.raw_roi = None
    state.final_roi = None
    cv2.imshow(WINDOW_NAME, _render_state(state, drag_point=point))


def _poll_external_drag(
    state: SelectionState,
    pointer: _X11PointerTracker,
    previous_left_down: bool,
) -> bool:
    """Track only the part of a drag that HighGUI can no longer report."""

    if not pointer.available:
        return previous_left_down

    sample = pointer.query()
    if sample is None:
        return previous_left_down

    screen_x, screen_y, left_down = sample
    screen_point = (screen_x, screen_y)
    point = _screen_to_canvas(screen_point, state)

    # A margin-start is possible after at least one callback has calibrated the
    # OpenCV canvas against X11 root coordinates.
    if (
        point is not None
        and not state.dragging
        and left_down
        and not previous_left_down
        and _point_outside_canvas(point, state)
        and _screen_point_inside_client(screen_point, state)
    ):
        _start_external_drag(state, point)

    if not state.dragging:
        return left_down

    # If the button has been released, finish immediately even though GTK may
    # have suppressed LBUTTONUP outside the rendered image.
    if not left_down:
        if point is None:
            point = state.last_canvas
        if point is not None:
            _finish_drag(state, point)
        return left_down

    if point is None:
        return left_down

    # Inside the rendered image the OpenCV mouse callback is authoritative.
    # Polling there caused two slightly different coordinate streams to race,
    # which made the rectangle jump/toggle across the image.
    if not _point_outside_canvas(point, state):
        return left_down

    previous = state.last_canvas if state.last_canvas is not None else state.anchor_canvas
    if previous is not None and _segment_intersects_preview(previous, point, state.geometry):
        state.drag_intersects_image = True
    state.last_canvas = point
    cv2.imshow(WINDOW_NAME, _render_state(state, drag_point=point))
    return left_down


def _window_position() -> tuple[int, int] | None:
    getter = getattr(cv2, "getWindowImageRect", None)
    if getter is None:
        return None
    try:
        x, y, _width, _height = getter(WINDOW_NAME)
    except cv2.error:
        return None
    return int(x), int(y)


def _reset_pointer_calibration(state: SelectionState) -> None:
    # Fullscreen/window recreation changes screen-to-canvas geometry.  Ignore
    # stale X11 calibration until the next normal OpenCV mouse callback.
    state.pointer_reference_screen = None
    state.pointer_reference_canvas = None
    state.canvas_per_screen = None


def _recreate_normal_window(
    state: SelectionState,
    width: int,
    height: int,
    *,
    position: tuple[int, int] | None = None,
) -> None:
    """Force a reliable fullscreen -> normal transition on HighGUI/GTK."""
    try:
        cv2.destroyWindow(WINDOW_NAME)
        cv2.waitKey(1)
    except cv2.error:
        pass

    cv2.namedWindow(WINDOW_NAME, cv2.WINDOW_NORMAL | cv2.WINDOW_KEEPRATIO)
    cv2.resizeWindow(WINDOW_NAME, width, height)
    if position is not None:
        try:
            cv2.moveWindow(WINDOW_NAME, position[0], position[1])
        except cv2.error:
            pass
    cv2.imshow(WINDOW_NAME, _render_state(state))
    cv2.setMouseCallback(WINDOW_NAME, _mouse_callback, state)
    _reset_pointer_calibration(state)


def select_roi_responsive(
    image,
    *,
    arbitrary_dimensions: bool,
    adjustment: str,
) -> tuple[int, int, int, int] | None:
    image_height, image_width = image.shape[:2]
    initial_width, initial_height = _initial_window_size(image_width, image_height)
    geometry = _compute_preview_geometry(
        int(image_width),
        int(image_height),
        initial_width,
        initial_height,
    )
    state = SelectionState(
        image=image,
        image_width=int(image_width),
        image_height=int(image_height),
        arbitrary_dimensions=arbitrary_dimensions,
        adjustment=adjustment,
        geometry=geometry,
        display=None,
    )

    print("Selector: responsive")
    print("1. Drag with the left mouse button to select ROI")
    print("2. The drag may start or end in a black margin; endpoints clamp to the image on release")
    print("3. Release the button to apply the dimension policy and update the frame")
    print("4. Normal window uses up to 80% of the screen; image aspect ratio is preserved")
    print("5. F toggles fullscreen on/off")
    print("6. Resize, shrink or maximize the normal window as needed")
    print("7. Right mouse button clears the selection")
    print("8. Enter or Space accepts; Esc, Q or C cancels")

    pointer = _X11PointerTracker()
    state.pointer = pointer

    try:
        # Keep the preview Mat dimensions fixed for the whole selector session.
        # HighGUI scales that fixed Mat when the user resizes/maximizes the
        # window.  Replacing it with progressively larger Mats can make GTK
        # treat the enlarged size as a new minimum window size.
        cv2.namedWindow(WINDOW_NAME, cv2.WINDOW_NORMAL | cv2.WINDOW_KEEPRATIO)
        cv2.resizeWindow(WINDOW_NAME, initial_width, initial_height)
        cv2.imshow(WINDOW_NAME, _render_state(state))
        cv2.setMouseCallback(WINDOW_NAME, _mouse_callback, state)
    except cv2.error as exc:
        pointer.close()
        raise SelectROIError("unable to open ROI selection window") from exc

    window_seen_visible = False
    pointer_left_down = False
    fullscreen = False
    normal_position: tuple[int, int] | None = None

    try:
        while True:
            key = cv2.waitKey(25)

            try:
                visible = cv2.getWindowProperty(WINDOW_NAME, cv2.WND_PROP_VISIBLE)
            except cv2.error:
                return None

            if visible > 0:
                window_seen_visible = True
            elif window_seen_visible:
                return None

            # GTK HighGUI dispatches callbacks only inside the rendered image.
            # Poll X11 while dragging so button release in a black margin is
            # detected immediately instead of only after the pointer returns.
            pointer_left_down = _poll_external_drag(
                state,
                pointer,
                pointer_left_down,
            )

            if key < 0:
                continue

            key &= 0xFF
            if key in (ord("f"), ord("F")):
                if not fullscreen:
                    normal_position = _window_position()
                    try:
                        cv2.setWindowProperty(
                            WINDOW_NAME,
                            cv2.WND_PROP_FULLSCREEN,
                            cv2.WINDOW_FULLSCREEN,
                        )
                    except cv2.error:
                        print("Fullscreen is not supported by this OpenCV backend.")
                        continue
                    fullscreen = True
                    _reset_pointer_calibration(state)
                    print("Fullscreen: on")
                else:
                    try:
                        _recreate_normal_window(
                            state,
                            initial_width,
                            initial_height,
                            position=normal_position,
                        )
                    except cv2.error:
                        print("Unable to restore the normal ROI selection window.", file=sys.stderr)
                        return None
                    fullscreen = False
                    print("Fullscreen: off")
                continue

            if key in (10, 13, 32):  # Enter or Space
                if state.raw_roi is None:
                    print("Select an ROI before accepting.")
                    continue
                # Return the original mouse selection.  create_roi() applies the
                # same deterministic policy again when creating roi.json, which
                # preserves selection.adjusted provenance correctly.
                return state.raw_roi

            if key in (27, ord("q"), ord("Q"), ord("c"), ord("C")):
                return None
    finally:
        pointer.close()
        try:
            cv2.destroyWindow(WINDOW_NAME)
            cv2.waitKey(1)
        except cv2.error:
            pass


def _unrotate_roi(
    roi: tuple[int, int, int, int], rotation: int, width: int, height: int
) -> tuple[int, int, int, int]:
    """Map a displayed ROI back to the unrotated camera frame."""
    x, y, rw, rh = roi
    if rotation == 90:
        return y, height - x - rw, rh, rw
    if rotation == 180:
        return width - x - rw, height - y - rh, rw, rh
    if rotation == 270:
        return width - y - rh, x, rh, rw
    return roi


def _rotate_roi(
    roi: tuple[int, int, int, int], rotation: int, width: int, height: int
) -> tuple[int, int, int, int]:
    """Map an unrotated camera ROI to its displayed rectangle."""
    x, y, rw, rh = roi
    if rotation == 90:
        return height - y - rh, x, rh, rw
    if rotation == 180:
        return width - x - rw, height - y - rh, rw, rh
    if rotation == 270:
        return y, width - x - rw, rh, rw
    return roi


def _zoom_viewport(
    width: int, height: int, zoom: int, center: tuple[int, int]
) -> tuple[int, int, int, int]:
    vw = max(1, round(width / zoom))
    vh = max(1, round(height / zoom))
    cx, cy = center
    x0 = min(max(round(cx - (vw - 1) / 2), 0), width - vw)
    y0 = min(max(round(cy - (vh - 1) / 2), 0), height - vh)
    return x0, y0, vw, vh


def _unrotate_point(point, rotation: int, width: int, height: int):
    x, y = point
    if rotation == 90:
        return y, height - 1 - x
    if rotation == 180:
        return width - 1 - x, height - 1 - y
    if rotation == 270:
        return width - 1 - y, x
    return x, y


def _rotate_point(point, rotation: int, width: int, height: int):
    x, y = point
    if rotation == 90:
        return height - 1 - y, x
    if rotation == 180:
        return width - 1 - x, height - 1 - y
    if rotation == 270:
        return y, width - 1 - x
    return x, y


def select_roi_live(
    cap,
    initial_frame,
    *,
    host: dict,
    arbitrary_dimensions: bool = False,
    adjustment: str = "grow",
    gray: bool = False,
    inverse: bool = False,
    on_key=None,
):
    """Select on a running stream in the camera's existing HighGUI window.

    The existing responsive selector owns mouse geometry, adjustment and
    fullscreen handling. Effects change only the displayed image.
    """
    global WINDOW_NAME
    previous_window_name = WINDOW_NAME
    WINDOW_NAME = host["name"]
    height, width = initial_frame.shape[:2]
    normal_width, normal_height = host["normal_size"]
    screen_width, screen_height = host["screen_size"]
    fullscreen = bool(host["fullscreen"])
    canvas_width, canvas_height = (
        (screen_width, screen_height) if fullscreen else (normal_width, normal_height)
    )
    state = SelectionState(
        image=initial_frame,
        image_width=width,
        image_height=height,
        arbitrary_dimensions=arbitrary_dimensions,
        adjustment=adjustment,
        geometry=_compute_preview_geometry(width, height, canvas_width, canvas_height),
        display=None,
    )
    pointer = _X11PointerTracker()
    state.pointer = pointer
    raw_frame = initial_frame.copy()
    frozen = False
    rotation = 0
    zoom_levels = (1, 2, 4, 6, 8)
    zoom_index = 0
    state.viewport = (0, 0, width, height)
    normal_position = host.get("normal_position")
    window_seen = False
    pointer_left_down = False

    def effect(image):
        shown = image
        if rotation == 90:
            shown = cv2.rotate(shown, cv2.ROTATE_90_CLOCKWISE)
        elif rotation == 180:
            shown = cv2.rotate(shown, cv2.ROTATE_180)
        elif rotation == 270:
            shown = cv2.rotate(shown, cv2.ROTATE_90_COUNTERCLOCKWISE)
        if gray and shown.ndim == 3:
            shown = cv2.cvtColor(shown, cv2.COLOR_BGR2GRAY)
        if inverse:
            shown = cv2.bitwise_not(shown)
        return shown

    print("Live ROI: drag to select; Enter/Space accept; P freeze; R rotate;")
    print("          Z zoom at cursor (1x/2x/4x/6x/8x); G gray; I inverse;")
    print("          F fullscreen; right click clear; Esc/Q/C exit.")
    try:
        cv2.setMouseCallback(WINDOW_NAME, _mouse_callback, state)
        while True:
            if not frozen:
                ok, candidate = cap.read()
                if ok and candidate is not None and candidate.shape[:2] == (height, width):
                    raw_frame = candidate.copy()
            shown = effect(raw_frame)
            vx, vy, vw, vh = state.viewport
            state.image = shown[vy:vy + vh, vx:vx + vw]
            cv2.imshow(WINDOW_NAME, _render_state(state, drag_point=state.last_canvas))
            try:
                cv2.setWindowTitle(WINDOW_NAME, f"{WINDOW_NAME} - {'FROZEN' if frozen else 'LIVE'} | {zoom_levels[zoom_index]}x")
            except (cv2.error, AttributeError):
                pass
            key = cv2.waitKey(10)
            try:
                visible = cv2.getWindowProperty(WINDOW_NAME, cv2.WND_PROP_VISIBLE)
            except cv2.error:
                return None
            if visible > 0:
                window_seen = True
            elif window_seen:
                return None
            pointer_left_down = _poll_external_drag(state, pointer, pointer_left_down)
            if key < 0:
                continue
            key &= 0xFF
            if key in (10, 13, 32):
                if state.raw_roi is None:
                    print("Select an ROI before accepting.")
                    continue
                return _unrotate_roi(state.raw_roi, rotation, width, height), raw_frame.copy()
            if key in (27, ord("q"), ord("Q"), ord("c"), ord("C")):
                return None
            if key in (ord("p"), ord("P")):
                frozen = not frozen
                print(f"Frame: {'frozen' if frozen else 'live'}")
            elif key in (ord("g"), ord("G")):
                gray = not gray
            elif key in (ord("i"), ord("I")):
                inverse = not inverse
            elif key in (ord("z"), ord("Z")):
                center = (
                    _canvas_to_image(
                        state.pointer_canvas, state.geometry,
                        state.image_width, state.image_height, state.viewport,
                    ) if state.pointer_canvas is not None else
                    (state.viewport[0] + state.viewport[2] // 2,
                     state.viewport[1] + state.viewport[3] // 2)
                )
                zoom_index = (zoom_index + 1) % len(zoom_levels)
                state.viewport = _zoom_viewport(
                    state.image_width, state.image_height,
                    zoom_levels[zoom_index], center,
                )
                state.anchor_canvas = state.last_canvas = None
                state.dragging = False
                cw, ch = ((screen_width, screen_height) if fullscreen else (normal_width, normal_height))
                state.geometry = _compute_preview_geometry(
                    state.viewport[2], state.viewport[3], cw, ch,
                )
                _reset_pointer_calibration(state)
                print(f"Preview zoom: {zoom_levels[zoom_index]}x")
            elif key in (ord("r"), ord("R")):
                # Preserve both the exact mouse selection and its adjusted
                # border while changing the displayed coordinate system.
                vx, vy, vw, vh = state.viewport
                source_center = _unrotate_point(
                    (vx + vw // 2, vy + vh // 2), rotation, width, height,
                )
                source_raw = (
                    _unrotate_roi(state.raw_roi, rotation, width, height)
                    if state.raw_roi is not None else None
                )
                source_final = (
                    _unrotate_roi(state.final_roi, rotation, width, height)
                    if state.final_roi is not None else None
                )
                rotation = (rotation + 90) % 360
                state.raw_roi = (
                    _rotate_roi(source_raw, rotation, width, height)
                    if source_raw is not None else None
                )
                state.final_roi = (
                    _rotate_roi(source_final, rotation, width, height)
                    if source_final is not None else None
                )
                state.anchor_canvas = state.last_canvas = None
                state.dragging = False
                shown_width, shown_height = (height, width) if rotation in (90, 270) else (width, height)
                state.image_width, state.image_height = shown_width, shown_height
                # Rotate the viewport center with the image so its subject
                # and the selected ROI stay in view at every zoom level.
                state.viewport = _zoom_viewport(
                    shown_width, shown_height, zoom_levels[zoom_index],
                    _rotate_point(source_center, rotation, width, height),
                )
                cw, ch = ((screen_width, screen_height) if fullscreen else (normal_width, normal_height))
                state.geometry = _compute_preview_geometry(state.viewport[2], state.viewport[3], cw, ch)
                _reset_pointer_calibration(state)
                print(f"Rotation: {rotation} degrees clockwise (preview)")
            elif key in (ord("f"), ord("F")):
                if not fullscreen:
                    normal_position = _window_position()
                    cv2.setWindowProperty(WINDOW_NAME, cv2.WND_PROP_FULLSCREEN, cv2.WINDOW_FULLSCREEN)
                    fullscreen = True
                    state.geometry = _compute_preview_geometry(state.viewport[2], state.viewport[3], screen_width, screen_height)
                    _reset_pointer_calibration(state)
                else:
                    state.geometry = _compute_preview_geometry(state.viewport[2], state.viewport[3], normal_width, normal_height)
                    _recreate_normal_window(state, normal_width, normal_height, position=normal_position)
                    fullscreen = False
            elif on_key is not None:
                on_key(key)
    finally:
        host["fullscreen"] = fullscreen
        host["normal_position"] = normal_position
        pointer.close()
        WINDOW_NAME = previous_window_name


def select_roi_classic(
    image,
    *,
    arbitrary_dimensions: bool,
    adjustment: str,
) -> tuple[int, int, int, int] | None:
    print("Selector: classic cv2.selectROI()")
    print("1. Drag with the mouse to select ROI")
    print("2. Enter or Space accepts; C cancels")

    try:
        cv2.namedWindow(WINDOW_NAME, cv2.WINDOW_NORMAL | cv2.WINDOW_KEEPRATIO)
        rect = cv2.selectROI(
            WINDOW_NAME,
            image,
            showCrosshair=True,
            fromCenter=False,
        )
    except cv2.error as exc:
        raise SelectROIError("unable to open classic ROI selection window") from exc
    finally:
        try:
            cv2.destroyWindow(WINDOW_NAME)
            cv2.waitKey(1)
        except cv2.error:
            pass

    x0, y0, width, height = (int(value) for value in rect)
    if width <= 0 or height <= 0:
        return None

    raw_roi = (x0, y0, width, height)
    image_height, image_width = image.shape[:2]
    final_roi = _final_roi_from_raw_values(
        int(image_width),
        int(image_height),
        raw_roi,
        arbitrary_dimensions=arbitrary_dimensions,
        adjustment=adjustment,
    )

    print(f"Selected:   {x0},{y0},{width},{height}")
    if final_roi != raw_roi:
        fx0, fy0, fwidth, fheight = final_roi
        print(
            f"Adjusted:   {fx0},{fy0},{fwidth},{fheight} "
            f"({adjustment})"
        )
    return raw_roi


def select_roi(
    image,
    *,
    classic: bool,
    arbitrary_dimensions: bool,
    adjustment: str,
) -> tuple[int, int, int, int] | None:
    if classic:
        return select_roi_classic(
            image,
            arbitrary_dimensions=arbitrary_dimensions,
            adjustment=adjustment,
        )
    return select_roi_responsive(
        image,
        arbitrary_dimensions=arbitrary_dimensions,
        adjustment=adjustment,
    )


def selected_output_path(output_path: Path) -> Path:
    return output_path.parent / SELECTED_FILENAME


def crop_final_roi(image, data: dict):
    absolute = data["roi"]["absolute"]
    x0 = absolute["x0"]
    x1 = absolute["x1"]
    y0 = absolute["y0"]
    y1 = absolute["y1"]
    crop = image[y0 : y1 + 1, x0 : x1 + 1]
    if crop.size == 0:
        raise SelectROIError("final ROI crop is empty")
    return crop


def write_selected_image(path: Path, image) -> None:
    # roi.png is the lossless visual/master crop corresponding to roi.json.
    # Preserve the image channels exactly as selected; PNG supports alpha.
    output = image

    try:
        ok = cv2.imwrite(str(path), output)
    except cv2.error as exc:
        raise SelectROIError(f"unable to write selected image: {path.name}") from exc
    if not ok:
        raise SelectROIError(f"unable to write selected image: {path.name}")


def get_dimension_policy(args: argparse.Namespace) -> tuple[bool, str]:
    if args.arbitrary:
        return True, "none"
    if args.shrink:
        return False, "shrink"
    return False, "grow"


def build_selection(
    image_path: Path,
    output_path: Path,
    *,
    full_path: bool,
) -> dict[str, str]:
    return {
        "tool": TOOL_NAME,
        "method": "manual-gui",
        "reference": roi_common.format_path(
            image_path,
            base=output_path.parent,
            full_path=full_path,
        ),
    }


def print_summary(
    data: dict,
    image_path: Path,
    output_path: Path,
    selected_path: Path | None,
    *,
    classic: bool,
    full_path: bool,
) -> None:
    absolute = data["roi"]["absolute"]
    geometry = data["geometry"]
    selection = data["selection"]

    print("")
    print("ROI GUI selection")
    print("-----------------")
    print("Selector:   " + ("classic" if classic else "responsive"))
    print(
        "Image:      "
        + roi_common.format_path(image_path, full_path=full_path)
    )
    print(f"Image size: {data['image']['width']} x {data['image']['height']}")
    print(
        "ROI:        "
        f"{absolute['x0']},{absolute['y0']},"
        f"{absolute['width']},{absolute['height']}"
    )
    print(f"ROI size:   {absolute['width']} x {absolute['height']}")
    if selection["adjusted"]:
        print(f"Adjustment: {selection['adjustment']}")
    elif geometry["arbitrary_dimensions"]:
        print("Dimensions: arbitrary")
    else:
        print("Dimensions: even")

    if (
        absolute["x0"] == 0
        and absolute["y0"] == 0
        and absolute["width"] == data["image"]["width"]
        and absolute["height"] == data["image"]["height"]
    ):
        print("Warning:    ROI covers the entire image.")
    print(
        "Output:     "
        + roi_common.format_path(output_path, full_path=full_path)
    )
    if selected_path is not None:
        print(
            "Selected:   "
            + roi_common.format_path(selected_path, full_path=full_path)
        )


def main() -> int:
    args = parse_args()
    image_path = Path(args.image).expanduser()
    output_path = Path(args.output).expanduser()
    selected_path = selected_output_path(output_path)

    if output_path.resolve() == selected_path.resolve():
        print(
            f"Error: ROI JSON output cannot be {SELECTED_FILENAME}.",
            file=sys.stderr,
        )
        return 2

    if output_path.exists() and not args.force:
        print(
            "Error: output file already exists: "
            + roi_common.format_path(output_path, full_path=args.full_path),
            file=sys.stderr,
        )
        print("Use -f/--force to overwrite it.", file=sys.stderr)
        return 2

    if selected_path.exists() and not args.force:
        print(
            "Error: selected image already exists: "
            + roi_common.format_path(selected_path, full_path=args.full_path),
            file=sys.stderr,
        )
        print("Use -f/--force to overwrite it.", file=sys.stderr)
        return 2

    if not output_path.parent.exists():
        print("Error: destination directory does not exist.", file=sys.stderr)
        return 2
    if not output_path.parent.is_dir():
        print("Error: destination parent is not a directory.", file=sys.stderr)
        return 2

    try:
        image = read_image(image_path)
        image_height, image_width = image.shape[:2]

        print("ROI GUI selection")
        print("-----------------")
        print(
            "Image:      "
            + roi_common.format_path(image_path, full_path=args.full_path)
        )
        print(f"Image size: {image_width} x {image_height}")
        print("")

        arbitrary_dimensions, adjustment = get_dimension_policy(args)
        selected = select_roi(
            image,
            classic=args.classic,
            arbitrary_dimensions=arbitrary_dimensions,
            adjustment=adjustment,
        )
        if selected is None:
            print("Cancelled.")
            return 0

        x0, y0, width, height = selected

        data = roi_common.create_roi(
            int(image_width),
            int(image_height),
            x0,
            y0,
            width,
            height,
            name="roi",
            arbitrary_dimensions=arbitrary_dimensions,
            adjustment=adjustment,
            selection=build_selection(
                image_path,
                output_path,
                full_path=args.full_path,
            ),
        )

        roi_common.save_roi(data, output_path, overwrite=args.force)

        selected_image = crop_final_roi(image, data)
        write_selected_image(selected_path, selected_image)

    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130
    except FileNotFoundError as exc:
        path = exc.filename if exc.filename is not None else exc.args[0]
        print(
            "Error: file not found: "
            + roi_common.format_path(path, full_path=args.full_path),
            file=sys.stderr,
        )
        return 2
    except (SelectROIError, roi_common.ROIError, OSError, ValueError, TypeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    print_summary(
        data,
        image_path,
        output_path,
        selected_path,
        classic=args.classic,
        full_path=args.full_path,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
