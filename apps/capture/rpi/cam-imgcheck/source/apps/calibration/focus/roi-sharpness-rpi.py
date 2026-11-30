#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ROI sharpness and contrast-detect focus for Raspberry Pi libcamera/Picamera2.

Original concept: Kim Miikki, 2020 (roi-sharpness.py).
Port / experimental software AF prototype: 2026-10-22.
Optional hysteresis scan and quiet camera startup: v1.3 (2026-10-22).
Shared roi.json C-P-GP lookup with manual/JSON toggle: v1.4 (2026-10-22).

OpenCV is used for processing and GUI; Picamera2 acquires sensor frames and
matching libcamera metadata. The AF sweep is nonblocking with respect to UI.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import statistics
import sys
import time
import tempfile
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

WINDOW = "ROI sharpness | Picamera2"


def dioptres_to_metres(value: float | None) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    return math.inf if value <= 0 else 1.0 / value


def distance_label(value: float | None) -> str:
    distance = dioptres_to_metres(value)
    if distance is None:
        return "n/a"
    return "infinity" if math.isinf(distance) else f"{distance:.3f} m"


def sensor_window(bounds, roi):
    """Map normalized x, y, width, height to sensor-space ScalerCrop coordinates."""
    sx, sy, sw, sh = bounds
    x, y, w, h = roi
    return round(sx+x*sw), round(sy+y*sh), round(w*sw), round(h*sh)


def sharpness(gray: np.ndarray) -> float:
    """Laplacian variance on the native-size, unannotated grayscale ROI."""
    if gray.ndim != 2 or min(gray.shape) < 16:
        return float("nan")
    return float(cv2.Laplacian(gray, cv2.CV_64F, ksize=3).var())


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


def parse_legacy_ini(path: Path) -> Roi:
    """Read original semicolon-separated crop coordinates, not unused roi_* values."""
    entries: dict[str, float] = {}
    with path.open(newline="", encoding="utf-8-sig") as f:
        for row in csv.reader(f, delimiter=";"):
            if len(row) >= 3 and row[1].strip() in (
                    "img_x0", "img_x1", "img_y0", "img_y1",
                    "crop_x0", "crop_x1", "crop_y0", "crop_y1"):
                entries[row[1].strip()] = float(row[2].strip())
    ix0 = entries.get("img_x0", 0.0)
    iy0 = entries.get("img_y0", 0.0)
    ix1, iy1 = entries["img_x1"], entries["img_y1"]
    iw, ih = ix1 - ix0, iy1 - iy0
    if iw <= 0 or ih <= 0:
        raise ValueError("Invalid original image dimensions in ROI ini")
    x = (entries.get("crop_x0", ix0) - ix0) / iw
    y = (entries.get("crop_y0", iy0) - iy0) / ih
    w = (entries.get("crop_x1", ix1) - entries.get("crop_x0", ix0)) / iw
    h = (entries.get("crop_y1", iy1) - entries.get("crop_y0", iy0)) / ih
    return parse_roi(f"{x},{y},{w},{h}")


# Shared ROI schema v1.0: image.width/height, roi.absolute inclusive x1/y1,
# roi.relative x0/y0/width/height.  This script does not write roi.json:
# roi-select.py / roi_common.py remain the owners of persistent geometry.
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


def make_grid(low: float, high: float, count: int) -> list[float]:
    if not low < high or count < 3:
        raise ValueError("Sweep needs low < high and at least 3 points")
    return [float(x) for x in np.linspace(low, high, count)]


class SoftwareFocus:
    """Three-stage, frame-driven autofocus; optional bidirectional hysteresis scan.

    Hysteresis is strictly opt-in. The baseline search has the same number of
    measurements and controls as v1.2 when ``--hysteresis`` is absent.
    """
    def __init__(self, picam, low: float, high: float, coarse_points: int,
                 fine_points: int, precision_points: int, samples: int, settle_seconds: float,
                 settle_frames: int, timeout_seconds: float, lens_tolerance: float,
                 hysteresis: bool = False, hysteresis_points: int = 11,
                 hysteresis_span: float = .2):
        self.picam = picam
        self.low, self.high = low, high
        self.coarse_points = coarse_points
        self.fine_points = fine_points
        self.precision_points = precision_points
        self.lens_tolerance = lens_tolerance
        self.samples = samples
        self.settle_seconds = settle_seconds
        self.settle_frames = settle_frames
        self.timeout_seconds = timeout_seconds
        self.hysteresis = hysteresis
        self.hysteresis_points = hysteresis_points
        self.hysteresis_span = hysteresis_span
        self.active = False
        self.phase = "idle"
        self.grid: list[float] = []
        self.index = 0
        self.values: list[float] = []
        self.observed_positions: list[float] = []
        self.last_measured_lens: float | None = None
        self.results: list[tuple[float, float]] = []
        self.target = 0.0
        self.command_time = 0.0
        self.arrival_frames = 0
        self.best: tuple[float, float] | None = None
        self.best_measured_lens: float | None = None
        self.normal_best: tuple[float, float] | None = None
        self.normal_best_lens: float | None = None
        self.hyst_grid: list[float] = []
        self.hyst_forward: list[tuple[float, float]] = []
        self.hyst_reverse: list[tuple[float, float]] = []
        self.hyst_preposition_limited = False
        self.last_sample: tuple[float, float] | None = None
        self.message = "idle"
        self.last_update = ""
        self.last_measured_phase = ""
        self.current_step = 0.0

    def start(self):
        self.current_step = (self.high - self.low) / (self.coarse_points - 1)
        self.normal_best = None
        self.normal_best_lens = None
        self.hyst_forward = []
        self.hyst_reverse = []
        self.hyst_grid = []
        self.hyst_preposition_limited = False
        self.last_sample = None
        self._begin_phase("coarse", make_grid(self.low, self.high, self.coarse_points))

    def cancel(self, reason="cancelled"):
        self.active = False
        self.phase = "idle"
        self.message = reason

    def _begin_phase(self, phase: str, grid: list[float]):
        self.phase = phase
        self.grid = grid
        self.index = 0
        self.results = []
        self.best = None
        self.best_measured_lens = None
        self.active = True
        self.message = phase
        self._command_current()

    def _command_current(self):
        self.target = self.grid[self.index]
        self.picam.set_controls({"LensPosition": float(self.target)})
        self.command_time = time.monotonic()
        self.arrival_frames = 0
        self.values = []
        self.observed_positions = []
        self.last_update = f"{self.phase} {self.index + 1}/{len(self.grid)}: {self.target:.3f} D"

    def _start_hysteresis(self):
        assert self.normal_best is not None
        center = self.normal_best[0]
        lo = max(self.low, center - self.hysteresis_span)
        hi = min(self.high, center + self.hysteresis_span)
        self.hyst_grid = make_grid(lo, hi, self.hysteresis_points)
        step = self.hyst_grid[1] - self.hyst_grid[0]
        self.pre_up = max(self.low, lo - step)
        self.pre_down = min(self.high, hi + step)
        self.hyst_preposition_limited = (self.pre_up >= lo or self.pre_down <= hi)
        # Approach low from BELOW before traversing increasing target positions.
        # A later pre-position from ABOVE prepares the decreasing sweep.
        self._begin_phase("hyst-pre-up", [self.pre_up])

    def hysteresis_summary(self) -> dict[str, float | int | bool]:
        """Paired results at identical commands, in opposite travel directions."""
        if not self.hyst_forward or not self.hyst_reverse:
            raise ValueError("No completed bidirectional scan")
        up = {round(d, 9): v for d, v in self.hyst_forward}
        down = {round(d, 9): v for d, v in self.hyst_reverse}
        keys = sorted(up.keys() & down.keys())
        if not keys:
            raise ValueError("No matched focus positions")
        peak_up = max(self.hyst_forward, key=lambda point: point[1])
        peak_down = max(self.hyst_reverse, key=lambda point: point[1])
        diffs = [100 * (down[d] - up[d]) / max(1.0, (abs(up[d]) + abs(down[d])) / 2)
                 for d in keys]
        return {"up_peak_d": peak_up[0], "up_peak_var": peak_up[1],
                "down_peak_d": peak_down[0], "down_peak_var": peak_down[1],
                "peak_shift_d": peak_down[0] - peak_up[0],
                "median_signed_pct": float(statistics.median(diffs)),
                "median_abs_pct": float(statistics.median(map(abs, diffs))),
                "matched_points": len(keys),
                "limited_endpoint_approach": self.hyst_preposition_limited}

    def update(self, metric: float, metadata: dict) -> tuple[str, tuple[float, float] | None]:
        """Called once per image+metadata pair. Events trigger terminal reporting."""
        if not self.active:
            return "", None
        now = time.monotonic()
        if now - self.command_time > self.timeout_seconds:
            self.cancel(f"timeout at {self.target:.3f} D")
            return "timeout", None
        actual = metadata.get("LensPosition")
        if actual is None:
            self.cancel("no LensPosition metadata; cannot validate settle")
            return "missing-metadata", None
        if not math.isfinite(float(actual)) or abs(float(actual) - self.target) > self.lens_tolerance:
            self.arrival_frames = 0
            return "", None
        if now - self.command_time < self.settle_seconds:
            return "", None
        self.arrival_frames += 1
        if self.arrival_frames <= self.settle_frames:
            return "", None
        if not math.isfinite(metric):
            return "", None
        self.values.append(metric)
        self.observed_positions.append(float(actual))
        # Pre-positioning also waits for a frame at a valid lens position, but
        # should not count as a focus measurement or pollute paired results.
        needed = 1 if self.phase.startswith("hyst-pre-") else self.samples
        if len(self.values) < needed:
            return "", None
        if self.phase == "hyst-pre-up":
            self._begin_phase("hyst-up", list(self.hyst_grid))
            return "", None
        if self.phase == "hyst-pre-down":
            self._begin_phase("hyst-down", list(reversed(self.hyst_grid)))
            return "", None

        result = (self.target, float(statistics.median(self.values)))
        self.last_sample = result
        self.results.append(result)
        self.last_measured_phase = self.phase
        self.last_measured_lens = float(statistics.median(self.observed_positions))
        if self.best is None or result[1] > self.best[1]:
            self.best = result
            self.best_measured_lens = self.last_measured_lens
        if self.phase == "hyst-up":
            self.hyst_forward.append(result)
        elif self.phase == "hyst-down":
            self.hyst_reverse.append(result)
        self.index += 1
        if self.index < len(self.grid):
            self._command_current()
            return ("hyst-sample" if self.phase.startswith("hyst-") else "sample"), result

        if self.phase in ("coarse", "fine"):
            assert self.best is not None
            center = self.best[0]
            half_width = self.current_step
            lo = max(self.low, center - half_width)
            hi = min(self.high, center + half_width)
            next_phase, points = (("fine", self.fine_points) if self.phase == "coarse"
                                  else ("precision", self.precision_points))
            self.current_step = (hi - lo) / (points - 1)
            self._begin_phase(next_phase, make_grid(lo, hi, points))
            return "sample", result
        if self.phase == "precision":
            assert self.best is not None
            self.normal_best = self.best
            self.normal_best_lens = self.best_measured_lens
            if self.hysteresis:
                self._start_hysteresis()
                return "focus-best", result
            best_result = self.best
            self.picam.set_controls({"LensPosition": best_result[0]})
            self.cancel("complete; final focus commanded")
            return "complete", best_result
        if self.phase == "hyst-up":
            # Add one step beyond the high end before descending, ensuring
            # the reverse pass approaches the first measured point from above.
            self._begin_phase("hyst-pre-down", [self.pre_down])
            return "hyst-sample", result
        if self.phase == "hyst-down":
            assert self.normal_best is not None
            self.picam.set_controls({"LensPosition": self.normal_best[0]})
            self.cancel("hysteresis complete; original best restored")
            return "hyst-complete", result
        raise RuntimeError(f"Invalid focus phase {self.phase}")

class RoiReporter:
    """Rate-limited, noise-resistant console telemetry for single/continuous hardware AF.

    Independent of the per-frame CSV log. Uses a median over all frames in each
    report interval and compares against the last printed report, not the last
    frame. Periodic heartbeat distinguishes quiet/stable from a stopped feed.
    """
    def __init__(self, interval_s: float, change_pct: float, heartbeat_s: float,
                 lens_change_d: float):
        self.interval_s = interval_s
        self.change_pct = change_pct
        self.heartbeat_s = heartbeat_s
        self.lens_change_d = lens_change_d
        self.reset()

    def reset(self):
        self.started_at: float | None = None
        self.last_print_at: float | None = None
        self.last_print_metric: float | None = None
        self.last_print_lens: float | None = None
        self.metrics: list[float] = []
        self.lenses: list[float] = []

    def add(self, metric: float, lens, now: float) -> str | None:
        if self.started_at is None:
            self.started_at = now
        if math.isfinite(metric):
            self.metrics.append(float(metric))
        if lens is not None and math.isfinite(float(lens)):
            self.lenses.append(float(lens))
        if now - self.started_at < self.interval_s:
            return None
        self.started_at = now
        if not self.metrics:
            self.lenses.clear()
            return None
        value = float(statistics.median(self.metrics))
        pos = float(statistics.median(self.lenses)) if self.lenses else None
        self.metrics.clear()
        self.lenses.clear()
        previous = self.last_print_metric
        pct = None if previous is None else 100.0 * (value - previous) / max(abs(previous), 1.0)
        metric_changed = pct is not None and abs(pct) >= self.change_pct
        lens_changed = (pos is not None and self.last_print_lens is not None
                        and abs(pos - self.last_print_lens) >= self.lens_change_d)
        heartbeat = (self.last_print_at is None or
                     now - self.last_print_at >= self.heartbeat_s)
        if not (previous is None or metric_changed or lens_changed or heartbeat):
            return None
        status = 'initial' if previous is None else (
            f'{pct:+.1f}%' if metric_changed else
            'lens moved' if lens_changed else 'stable')
        lens_text = (f'{pos:.3f} D | {distance_label(pos)}'
                     if pos is not None else 'lens n/a')
        self.last_print_at = now
        self.last_print_metric = value
        self.last_print_lens = pos
        return f'ROI: {lens_text} | var={value:.3f} | {status}'


def af_state_label(state) -> str:
    """Interpret per-frame libcamera autofocus states; do not infer success from a trigger."""
    try:
        return {0: "idle", 1: "scanning", 2: "focused", 3: "failed"}.get(
            int(state), "unknown")
    except (TypeError, ValueError):
        return "n/a"


class FocusApp:
    def __init__(self, args):
        from picamera2 import Picamera2  # import only on Raspberry Pi
        from libcamera import controls
        self.controls = controls
        self.args = args
        json_path = find_roi_json(args.roi_file)  # validate explicit path before acquiring camera
        directory = Path(__file__).resolve().parent
        helpers = directory / "rpi_preview"
        if not (helpers / "camera_rpi.py").is_file():
            helpers = directory.parent.parent.parent / "shared/usb-tools/camera_tests_10"
        sys.path.insert(0, str(helpers))
        from camera_rpi import select_camera_index
        args.camera = select_camera_index(args.camera)
        self.picam = Picamera2(args.camera)
        config = self.picam.create_preview_configuration(
            main={"size": (args.width, args.height), "format": "RGB888"},
            queue=False, buffer_count=4)
        self.picam.configure(config)
        self.available = self.picam.camera_controls
        self.has_focus = "LensPosition" in self.available and "AfMode" in self.available
        self.lens_min = self.lens_max = self.lens_default = None
        if self.has_focus:
            minimum, maximum, default = self.available["LensPosition"]
            self.lens_min = float(minimum)
            self.lens_max = float(maximum)
            self.lens_default = float(default if default is not None else minimum)
        if args.roi is not None:
            self.roi = parse_roi(args.roi)
        elif args.roi_ini and args.roi_ini.exists():
            self.roi = parse_legacy_ini(args.roi_ini)
        else:
            self.roi = Roi(.25, .25, .5, .5)
        if self.roi.rect(args.width, args.height)[2] - self.roi.rect(args.width, args.height)[0] < 16 or \
           self.roi.rect(args.width, args.height)[3] - self.roi.rect(args.width, args.height)[1] < 16:
            raise ValueError("Initial ROI must be at least 16x16 pixels")
        self.default_roi = self.roi
        self.manual_roi = self.roi
        self.roi_source = "manual"       # active analysis source, never ambiguous
        self.json_roi = None
        self.json_roi_path = json_path
        self.json_mapping = None
        if self.json_roi_path is not None:
            try:
                self.json_roi, self.json_mapping = roi_from_json(
                    self.json_roi_path, args.width, args.height, args.roi_relative)
                print(f"ROI JSON found ({self.json_mapping}): {self.json_roi_path} -> {self.json_roi}")
            except ValueError as exc:
                print(f"ROI JSON unavailable: {exc}; manual selection remains active")
        else:
            print("ROI JSON: not found (C-P-GP); manual selection remains active")
        self.roi_mode = False
        self.overlay = True
        self.print_values = False
        self.drag_start = None
        self.drag_current = None
        self.view_width = args.width
        self.view_height = args.height
        self.csv_handle = None
        self.csv_writer = None
        self.sweep = None
        self.hardware_af = False
        self.hardware_af_continuous = False
        self.roi_report = RoiReporter(args.roi_report_interval,
                                      args.roi_report_change_pct,
                                      args.roi_report_heartbeat,
                                      args.roi_report_lens_change)
        self.positive_samples = 0
        self.exposure_locked = False
        self.last_metadata = {}
        self.last_frame = None
        self.last_metric = float("nan")
        if args.csv:
            args.csv.parent.mkdir(parents=True, exist_ok=True)
            self.csv_handle = args.csv.open("w", newline="", encoding="utf-8")
            self.csv_writer = csv.writer(self.csv_handle, delimiter=";")
            self.csv_writer.writerow(["sensor_timestamp_ns", "monotonic_read_ns", "roi_x", "roi_y", "roi_w", "roi_h",
                                      "laplacian_variance", "lens_position_D", "nominal_distance_m",
                                      "exposure_us", "analogue_gain", "af_state", "scan_phase", "scan_target_D", "roi_source"])
        if "Sharpness" in self.available and args.disable_isp_sharpening:
            lo, hi, _ = self.available["Sharpness"]
            self.picam.set_controls({"Sharpness": max(float(lo), min(float(hi), 0.0))})
        if self.has_focus:
            self.picam.set_controls({"AfMode": controls.AfModeEnum.Manual})
            low = max(self.lens_min, args.scan_min)
            high = min(self.lens_max, args.scan_max)
            if low < high:
                self.sweep = SoftwareFocus(self.picam, low, high, args.coarse_points,
                                           args.fine_points, args.precision_points,
                                           args.samples, args.settle_s, args.settle_frames,
                                           args.timeout_s, args.lens_tolerance,
                                           args.hysteresis, args.hysteresis_points,
                                           args.hysteresis_span)
            else:
                print("Software scan disabled: requested scan range does not overlap lens control range")
        self.picam.start()
        print(f"AF supported: {self.has_focus}; lens bounds (D): {self.lens_min}, {self.lens_max}")
        print(f"ROI: {self.roi}; controls: F software sweep, A built-in AF, C continuous AF,")
        print("A and C report median ROI metric (~1 s): >=2% change, >=0.05 D movement, or 10 s heartbeat")
        print("F: three-stage search; optional hysteresis: " + ("ON" if args.hysteresis else "OFF (default)"))
        print("R toggle manual/roi.json (if valid); mouse drag selects manual ROI automatically")
        print("ROI colors: manual GREEN; roi.json CYAN; active ROI has thicker outline")
        print("J/K lens -/+ 0.25 D, X cancel, SPACE ROI crop/full, O reset manual ROI, V console, T overlay, ESC quit")
        print("Ctrl+C in the SSH terminal: normal cleanup and exit")
        cv2.namedWindow(WINDOW, cv2.WINDOW_NORMAL)
        cv2.setMouseCallback(WINDOW, self.on_mouse)

    def on_mouse(self, event, x, y, flags, userdata):
        if self.roi_mode or (self.sweep is not None and self.sweep.active):
            return
        if event == cv2.EVENT_LBUTTONDOWN:
            # Beginning a new mouse selection always returns to manual mode.
            if self.roi_source == "json":
                self.activate_manual_roi()
            self.drag_start = (x, y)
            self.drag_current = (x, y)
        elif event == cv2.EVENT_MOUSEMOVE and self.drag_start is not None:
            self.drag_current = (x, y)
        elif event == cv2.EVENT_LBUTTONUP and self.drag_start is not None:
            try:
                selected = Roi.from_pixels(*self.drag_start, x, y,
                                           self.view_width, self.view_height)
                self.manual_roi = selected
                self.activate_manual_roi()
                print(f"Selected manual ROI: {self.roi}")
            except ValueError as exc:
                print(exc)
            self.drag_start = self.drag_current = None

    def activate_manual_roi(self):
        self.roi = self.manual_roi
        self.roi_source = "manual"
        self.roi_report.reset()
        if self.hardware_af:
            self.update_hardware_af_window()

    def toggle_json_roi(self):
        if self.sweep is not None and self.sweep.active:
            print("ROI toggle postponed: finish or cancel F first")
            return
        if self.roi_source == "json":
            self.activate_manual_roi()
            print(f"ROI source: MANUAL {self.roi}")
            return
        # Allow an edited roi.json to be applied during the same session.
        path = find_roi_json(self.args.roi_file)
        if path is None:
            print("ROI JSON toggle: no roi.json in C-P-GP; keeping manual ROI")
            return
        try:
            loaded, mapping = roi_from_json(path, self.view_width, self.view_height,
                                            self.args.roi_relative)
        except ValueError as exc:
            print(f"ROI JSON toggle rejected: {exc}; keeping manual ROI")
            return
        self.json_roi = loaded
        self.json_roi_path = path
        self.json_mapping = mapping
        self.roi = self.json_roi
        self.roi_source = "json"
        self.roi_report.reset()
        if self.hardware_af:
            self.update_hardware_af_window()
        print(f"ROI source: JSON [{mapping}] {path} -> {loaded}")

    def start_software(self):
        if self.sweep is None:
            print("No supported motorized lens / usable scan range")
            return
        self.hardware_af = False
        self.hardware_af_continuous = False
        self.roi_report.reset()
        self.picam.set_controls({"AfMode": self.controls.AfModeEnum.Manual})
        self.lock_exposure()
        self.sweep.start()
        print(f"Starting ROI software focus, {self.sweep.low:.2f} ... {self.sweep.high:.2f} D"
              + ("; bidirectional hysteresis ENABLED" if self.sweep.hysteresis else ""))

    def hardware_af_window(self):
        """Map normalized displayed ROI to sensor-space ScalerCrop coordinates."""
        if "AfMetering" not in self.available or "AfWindows" not in self.available:
            return None
        bounds = self.last_metadata.get("ScalerCrop")
        if bounds is None:
            return None
        return sensor_window(bounds, (self.roi.x, self.roi.y, self.roi.w, self.roi.h))

    def update_hardware_af_window(self):
        if not self.hardware_af:
            return
        window = self.hardware_af_window()
        if window is not None:
            self.picam.set_controls({"AfMetering": self.controls.AfMeteringEnum.Windows,
                                     "AfWindows": [window]})
            print(f"Hardware AF window updated for ROI: {window}")

    def start_hardware(self, continuous=False):
        if not self.has_focus:
            print("Camera does not advertise autofocus controls")
            return
        self.cancel_sweep()
        self.hardware_af = True
        self.hardware_af_continuous = continuous
        self.roi_report.reset()
        c = self.controls
        commands = {"AfMode": c.AfModeEnum.Continuous if continuous else c.AfModeEnum.Auto}
        window = self.hardware_af_window()
        if window is not None:
            commands.update({"AfMetering": c.AfMeteringEnum.Windows, "AfWindows": [window]})
        else:
            print("Hardware AF window unavailable: camera uses its default region")
        if not continuous:
            # Submit mode change and trigger together to avoid a request-order race.
            commands["AfTrigger"] = c.AfTriggerEnum.Start
        self.picam.set_controls(commands)
        print("Hardware AF started", "(continuous)" if continuous else "(single)")

    def cancel_sweep(self):
        if self.sweep and self.sweep.active:
            self.sweep.cancel()
            print("Software sweep cancelled")
        self.unlock_exposure()

    def manual_adjust(self, change):
        if not self.has_focus:
            return
        self.cancel_sweep()
        self.hardware_af = False
        self.hardware_af_continuous = False
        self.roi_report.reset()
        md_pos = self.last_metadata.get("LensPosition", self.lens_default)
        requested = min(self.lens_max, max(self.lens_min, float(md_pos) + change))
        self.picam.set_controls({"AfMode": self.controls.AfModeEnum.Manual,
                                 "LensPosition": requested})
        print(f"Manual focus {requested:.3f} D / {distance_label(requested)}")

    def lock_exposure(self):
        """Hold the measured exposure/gain/WB over the focus scan, where supported."""
        if self.exposure_locked:
            return
        md = self.last_metadata
        commands = {}
        if all(x in md for x in ("ExposureTime", "AnalogueGain")):
            commands["ExposureTime"] = int(md["ExposureTime"])
            commands["AnalogueGain"] = float(md["AnalogueGain"])
            if "ExposureTimeMode" in self.available and "AnalogueGainMode" in self.available:
                commands["ExposureTimeMode"] = 1
                commands["AnalogueGainMode"] = 1
            elif "AeEnable" in self.available:
                commands["AeEnable"] = False
            else:
                print("Warning: no known AE lock control, focus metrics may vary with exposure")
        else:
            print("Warning: missing exposure metadata; cannot lock exposure reliably")
        if "AwbEnable" in self.available and "ColourGains" in md:
            commands["AwbEnable"] = False
            commands["ColourGains"] = tuple(md["ColourGains"])
        if commands:
            self.picam.set_controls(commands)
            self.exposure_locked = True
            print(f"Exposure/WB lock requested: {commands}")

    def unlock_exposure(self):
        if not self.exposure_locked:
            return
        commands = {}
        if "ExposureTimeMode" in self.available and "AnalogueGainMode" in self.available:
            commands.update({"ExposureTimeMode": 0, "AnalogueGainMode": 0})
        elif "AeEnable" in self.available:
            commands["AeEnable"] = True
        if "AwbEnable" in self.available:
            commands["AwbEnable"] = True
        if commands:
            self.picam.set_controls(commands)
        self.exposure_locked = False

    def draw(self, frame: np.ndarray, metric: float, metadata: dict) -> np.ndarray:
        height, width = frame.shape[:2]
        x0, y0, x1, y1 = self.roi.rect(width, height)
        if self.roi_mode:
            display = cv2.resize(frame[y0:y1, x0:x1], (width, height), interpolation=cv2.INTER_NEAREST)
        else:
            display = frame.copy()
            # BGR: green = mouse/manual, cyan = shared roi.json.
            # Show both when available; active analysis region is thicker.
            rectangles = [(self.manual_roi, (0, 255, 0), "manual")]
            if self.json_roi is not None:
                rectangles.append((self.json_roi, (255, 255, 0), "json"))
            # Draw inactive first; thick active rectangle must be on top.
            for region, color, kind in sorted(rectangles, key=lambda item: item[2] == self.roi_source):
                rx0, ry0, rx1, ry1 = region.rect(width, height)
                cv2.rectangle(display, (rx0, ry0), (rx1 - 1, ry1 - 1),
                              color, 3 if kind == self.roi_source else 1)
            if self.drag_start is not None and self.drag_current is not None:
                cv2.rectangle(display, self.drag_start, self.drag_current, (255, 0, 255), 1)
        if self.overlay:
            lens = metadata.get("LensPosition")
            if self.sweep and self.sweep.active:
                mode = self.sweep.last_update
            elif self.hardware_af:
                af_type = "continuous" if self.hardware_af_continuous else "single"
                mode = f"{af_type} / {af_state_label(metadata.get('AfState'))}"
            else:
                mode = "manual / fixed"
            lines = [f"ROI: {self.roi_source.upper()} | Laplacian variance: {metric:.1f}",
                     f"Lens: {float(lens):.3f} D ({distance_label(float(lens))})" if lens is not None else "Lens: fixed / unavailable",
                     f"AF: {mode}",
                     f"Exposure: {metadata.get('ExposureTime', 'n/a')} us | Gain: {metadata.get('AnalogueGain', 'n/a')}"]
            for i, line in enumerate(lines):
                yy = 30 + i * 30
                cv2.putText(display, line, (12, yy), cv2.FONT_HERSHEY_SIMPLEX,
                            0.65, (0, 0, 0), 4, cv2.LINE_AA)
                cv2.putText(display, line, (12, yy), cv2.FONT_HERSHEY_SIMPLEX,
                            0.65, (255, 255, 255), 1, cv2.LINE_AA)
        return display

    def write_log(self, metric: float, metadata: dict):
        if self.csv_writer is None:
            return
        lens = metadata.get("LensPosition")
        dist = dioptres_to_metres(float(lens)) if lens is not None else None
        scan = self.sweep if self.sweep and self.sweep.active else None
        self.csv_writer.writerow([
            metadata.get("SensorTimestamp", ""), time.monotonic_ns(),
            self.roi.x, self.roi.y, self.roi.w, self.roi.h,
            round(metric, 5), lens, dist if dist is not None and math.isfinite(dist) else "",
            metadata.get("ExposureTime", ""), metadata.get("AnalogueGain", ""),
            metadata.get("AfState", ""), scan.phase if scan else "",
            scan.target if scan else "", self.roi_source])

    def loop(self):
        try:
            while True:
                # One request owns BOTH the pixels and the associated frame metadata.
                with self.picam.captured_request() as request:
                    frame = request.make_array("main")
                    metadata = request.get_metadata()
                self.last_metadata = metadata
                self.last_frame = frame
                height, width = frame.shape[:2]
                self.view_width, self.view_height = width, height
                x0, y0, x1, y1 = self.roi.rect(width, height)
                # Picamera2's RGB888 data is BGR byte order as delivered to OpenCV.
                gray = cv2.cvtColor(frame[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
                metric = sharpness(gray)
                self.last_metric = metric
                # Log this frame BEFORE a completed scan point commands the next
                # lens position. Otherwise scan_target_D belongs to a later frame.
                self.write_log(metric, metadata)
                if self.hardware_af:
                    message = self.roi_report.add(metric, metadata.get("LensPosition"),
                                                   time.monotonic())
                    if message:
                        state = af_state_label(metadata.get("AfState"))
                        mode = "C" if self.hardware_af_continuous else "A"
                        print(f"{message} | AF={mode}/{state}", flush=True)
                if self.sweep and self.sweep.active:
                    event, result = self.sweep.update(metric, metadata)
                    if result:
                        # "complete" and "focus-best" return the baseline winner,
                        # not the last sampled point. For display use last_sample.
                        sample = self.sweep.last_sample if event in ("complete", "focus-best") else result
                        actual = self.sweep.last_measured_lens
                        pos_text = f" | actual={actual:.4f} D" if actual is not None else ""
                        label = ("Hysteresis" if self.sweep.last_measured_phase.startswith("hyst-")
                                 else "Focus measurement")
                        print(f"{label} [{self.sweep.last_measured_phase}]: "
                              f"target={sample[0]:.3f} D{pos_text} | var={sample[1]:.3f}")
                    if event in ("complete", "focus-best"):
                        best_actual = self.sweep.normal_best_lens
                        actual_text = f", measured lens={best_actual:.4f} D" if best_actual is not None else ""
                        assert self.sweep.normal_best is not None
                        normal = self.sweep.normal_best
                        print(f"BEST: {normal[0]:.3f} D = {distance_label(normal[0])}, "
                              f"score={normal[1]:.3f}{actual_text}")
                        if event == "complete":
                            self.unlock_exposure()
                        else:
                            print(f"HYSTERESIS: bidirectional check around {normal[0]:.3f} D "
                                  f"({len(self.sweep.hyst_grid)} points per direction)")
                    elif event == "hyst-complete":
                        info = self.sweep.hysteresis_summary()
                        print(f"HYSTERESIS: forward peak={info['up_peak_d']:.3f} D "
                              f"(var={info['up_peak_var']:.3f}); reverse peak="
                              f"{info['down_peak_d']:.3f} D (var={info['down_peak_var']:.3f})")
                        print(f"HYSTERESIS: reverse-minus-forward peak shift="
                              f"{info['peak_shift_d']:+.3f} D; median signed change="
                              f"{info['median_signed_pct']:+.2f}%; median absolute change="
                              f"{info['median_abs_pct']:.2f}% (n={info['matched_points']})")
                        if info['limited_endpoint_approach']:
                            print("HYSTERESIS: boundary limits prevent conditioning "
                                  "the endpoint from outside the test range")
                        print(f"HYSTERESIS: original BEST focus {self.sweep.normal_best[0]:.3f} D "
                              "restored; differences can also reflect noise or drift")
                        self.unlock_exposure()
                    elif event in ("timeout", "missing-metadata"):
                        print(f"Software focus aborted: {self.sweep.message}")
                        self.unlock_exposure()
                if self.print_values:
                    print(f"{metadata.get('SensorTimestamp', '')};{metric:.3f};{metadata.get('LensPosition', '')}")
                cv2.imshow(WINDOW, self.draw(frame, metric, metadata))
                key = cv2.waitKey(1) & 0xFF
                if key == 27:  # ESC
                    break
                if key == ord('f'):
                    self.start_software()
                elif key == ord('a'):
                    self.start_hardware()
                elif key == ord('c'):
                    self.start_hardware(continuous=True)
                elif key == ord('x'):
                    self.cancel_sweep()
                elif key == ord('j'):
                    self.manual_adjust(-.25)
                elif key == ord('k'):
                    self.manual_adjust(+.25)
                elif key == ord(' '):
                    self.roi_mode = not self.roi_mode
                elif key == ord('r'):
                    self.toggle_json_roi()
                elif key == ord('o') and not (self.sweep and self.sweep.active):
                    self.manual_roi = self.default_roi
                    self.activate_manual_roi()
                    print(f"Manual ROI reset: {self.roi}")
                elif key == ord('t'):
                    self.overlay = not self.overlay
                elif key == ord('v'):
                    self.print_values = not self.print_values
        except KeyboardInterrupt:
            print("\nCtrl+C: closing ROI preview and releasing camera...", flush=True)
        finally:
            try:
                self.cancel_sweep()
                self.picam.stop()
                self.picam.close()
            finally:
                if self.csv_handle:
                    self.csv_handle.close()
                cv2.destroyAllWindows()


def self_test():
    assert dioptres_to_metres(0) == math.inf
    assert dioptres_to_metres(2) == 0.5
    assert parse_roi(".25,.25,.5,.5").rect(800, 600) == (200, 150, 600, 450)
    rng = np.random.default_rng(8)
    blank = np.zeros((64, 64), dtype=np.uint8)
    texture = rng.integers(0, 255, (64, 64), dtype=np.uint8)
    assert sharpness(texture) > sharpness(blank)
    assert make_grid(0, 10, 3) == [0.0, 5.0, 10.0]
    class FakeCamera:
        def __init__(self): self.position = None
        def set_controls(self, c): self.position = c["LensPosition"]
    fake = FakeCamera()
    sweep = SoftwareFocus(fake, 0, 6, 7, 9, 11, 3, 0, 0, 1000, 0.03)
    sweep.start()
    event = ""
    # Synthetic unimodal sharpness curve peaking at 3.65 diopters.
    for _ in range(300):
        metadata = {"LensPosition": fake.position}
        score = 1000 - 60 * (fake.position - 3.65)**2
        event, result = sweep.update(score, metadata)
        if event == "complete":
            assert abs(result[0] - 3.65) <= .025, result
            break
    assert event == "complete", "autofocus state machine did not finish"
    # Ensure that all three stages were actually used, not just two.
    assert sweep.last_measured_phase == "precision"
    # Opt-in hysteresis: test both directions at precisely the same dioptre grid,
    # check resulting summary, and verify final restoration of baseline BEST.
    hf = FakeCamera()
    hyst = SoftwareFocus(hf, 0, 6, 7, 9, 11, 3, 0, 0, 1000, .03,
                         hysteresis=True, hysteresis_points=7, hysteresis_span=.3)
    hyst.start()
    events = []
    for _ in range(1000):
        direction_offset = (.1 if hyst.phase == "hyst-up" else
                            -.1 if hyst.phase == "hyst-down" else 0)
        score = 1000 - 60 * (hf.position - (3.65 + direction_offset))**2
        event, res = hyst.update(score, {"LensPosition": hf.position})
        if event:
            events.append(event)
        if event == "hyst-complete":
            break
    assert events.count("focus-best") == 1, events
    assert events.count("hyst-sample") == 13, events  # last point uses hyst-complete
    assert events[-1] == "hyst-complete", events
    assert len(hyst.hyst_forward) == len(hyst.hyst_reverse) == 7
    summ = hyst.hysteresis_summary()
    assert summ["matched_points"] == 7, summ
    assert math.isclose(hf.position, hyst.normal_best[0], abs_tol=1e-9)
    # With the optional flag off, absolutely no extra phases are traversed.
    assert not sweep.hyst_grid and not sweep.hyst_forward and not sweep.hyst_reverse
    # C-P-GP precedence and shared roi.json schema, including inclusive x1/y1.
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        gp, parent, child = root / "gp", root / "gp" / "p", root / "gp" / "p" / "c"
        child.mkdir(parents=True)
        assert find_roi_json(start=child) is None
        roi_example = {"schema_version": "1.0", "name": "test",
            "image": {"width": 1920, "height": 1080},
            "roi": {"absolute": {"x0": 480, "x1": 959, "y0": 270, "y1": 539,
                                  "width": 480, "height": 270},
                    "relative": {"x0": .25, "y0": .25, "width": .25, "height": .25}},
            "geometry": {"aspect_ratio": 480/270, "even_dimensions": True,
                         "arbitrary_dimensions": False},
            "selection": {"tool": "roi-select.py", "method": "manual", "adjustment": "grow", "adjusted": False}}
        grand = gp / "roi.json"
        grand.write_text(json.dumps(roi_example))
        assert find_roi_json(start=child) == grand
        parent_json = parent / "roi.json"
        parent_json.write_text(json.dumps(roi_example))
        assert find_roi_json(start=child) == parent_json
        current_json = child / "roi.json"
        current_json.write_text(json.dumps(roi_example))
        assert find_roi_json(start=child) == current_json
        assert find_roi_json(explicit=grand, start=child) == grand
        exact, mapping = roi_from_json(current_json, 1920, 1080)
        assert mapping == "absolute" and exact.rect(1920, 1080) == (480, 270, 960, 540)
        try:
            roi_from_json(current_json, 1280, 720)
            assert False, "a resolution mismatch must be rejected by default"
        except ValueError as exc:
            assert "Exact resolution" in str(exc)
        scaled, mapping = roi_from_json(current_json, 1280, 720, True)
        assert mapping.startswith("relative") and scaled.rect(1280, 720) == (320, 180, 640, 360)
        # Minimal headless exercise of R-toggle and manual-drag override.
        app = FocusApp.__new__(FocusApp)
        app.args = argparse.Namespace(roi_file=None, roi_relative=False)
        app.sweep = None
        app.hardware_af = False
        app.roi_report = type("SilentReporter", (), {"reset": lambda self: None})()
        app.manual_roi = Roi(.05, .05, .1, .1)
        app.default_roi = app.manual_roi
        app.roi = app.manual_roi
        app.roi_source = "manual"
        app.json_roi = None
        app.view_width, app.view_height = 1920, 1080
        app.roi_mode = False
        app.overlay = False
        app.drag_start = app.drag_current = None
        old_cwd = Path.cwd()
        try:
            os.chdir(child)
            app.toggle_json_roi()
            assert app.roi_source == "json" and app.roi == exact
            canvas = app.draw(np.zeros((1080, 1920, 3), dtype=np.uint8), 100.0, {})
            assert tuple(canvas[270, 480]) == (255, 255, 0), "active JSON rectangle is cyan"
            assert tuple(canvas[54, 96]) == (0, 255, 0), "manual rectangle is green"
            app.toggle_json_roi()
            assert app.roi_source == "manual" and app.roi == app.manual_roi
            app.toggle_json_roi()
            app.on_mouse(cv2.EVENT_LBUTTONDOWN, 200, 200, 0, None)
            assert app.roi_source == "manual"
            app.on_mouse(cv2.EVENT_LBUTTONUP, 400, 400, 0, None)
            assert app.manual_roi == app.roi and app.roi_source == "manual"
            app.toggle_json_roi()
            assert app.roi_source == "json" and app.manual_roi == app.manual_roi
        finally:
            os.chdir(old_cwd)
        try:
            roi_from_json(current_json, 1920, 1200, True)
            assert False, "different aspect must always be rejected"
        except ValueError as exc:
            assert "aspect ratio" in str(exc)
        roi_example["roi"]["absolute"]["x1"] = 960
        current_json.write_text(json.dumps(roi_example))
        try:
            roi_from_json(current_json, 1920, 1080)
            assert False, "inclusive x1 must be consistent"
        except ValueError as exc:
            assert "inconsistent" in str(exc)

    reporter = RoiReporter(1.0, 2.0, 10.0, .05)
    assert reporter.add(100.0, 3.0, 0.0) is None
    first = reporter.add(100.0, 3.0, 1.0)
    assert first and first.startswith("ROI:") and "initial" in first, first
    assert reporter.add(100.5, 3.0, 2.0) is None  # noisy sub-threshold value
    changed = reporter.add(105.0, 3.0, 3.0)
    assert changed and "+5.0%" in changed, changed
    assert reporter.add(105.0, 3.02, 4.0) is None
    moved = reporter.add(105.0, 3.1, 5.0)
    assert moved and "lens moved" in moved, moved
    assert reporter.add(105.0, 3.1, 6.0) is None
    heartbeat = reporter.add(105.0, 3.1, 15.1)
    assert heartbeat and "stable" in heartbeat, heartbeat
    reporter.reset()
    assert reporter.add(105.0, None, 20) is None
    assert 'lens n/a' in reporter.add(105.0, None, 21)
    assert af_state_label(2) == "focused"
    assert af_state_label(3) == "failed"
    print("SELF-TEST PASS: dioptres, manual ROI, C-P-GP roi.json, resolution strict/relative, sharpness, 3-stage focus, hysteresis, A/C reports")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    p.add_argument("--camera", type=int, help="Picamera2 CSI index; default first CSI camera")
    p.add_argument("--width", type=int, default=1280)
    p.add_argument("--height", type=int, default=720)
    p.add_argument("--roi", help="Normalized x,y,width,height, e.g. 0.25,0.25,0.5,0.5")
    p.add_argument("--roi-file", type=Path, help="Explicit roi.json path; otherwise discover C-P-GP (cwd/parent/grandparent)")
    p.add_argument("--roi-relative", action="store_true",
                   help="Opt in to roi.json scaling for exact same-aspect ratios at different resolutions")
    p.add_argument("--roi-ini", type=Path, default=None,
                   help="Explicit legacy roi.ini only (no automatic discovery; use roi.json for shared ROI)")
    p.add_argument("--scan-min", type=float, default=0.0, help="Lower dioptre bound for software autofocus")
    p.add_argument("--scan-max", type=float, default=10.0, help="Upper dioptre bound for software autofocus")
    p.add_argument("--coarse-points", type=int, default=21)
    p.add_argument("--fine-points", type=int, default=11)
    p.add_argument("--precision-points", type=int, default=11,
                   help="Third-stage positions around best fine focus (11 -> 0.02 D steps by default)")
    p.add_argument("--hysteresis", action="store_true",
                   help="After normal F, additionally measure forward/backward focus curves (OFF by default)")
    p.add_argument("--hysteresis-points", type=int, default=11,
                   help="Extra points PER direction in optional hysteresis test")
    p.add_argument("--hysteresis-span", type=float, default=.20,
                   help="Optional hysteresis half-width (D) around the normal BEST")
    p.add_argument("--camera-logs", choices=("error", "warning", "info", "debug"),
                   help="libcamera verbosity; default ERROR unless LIBCAMERA_LOG_LEVELS is already set")
    p.add_argument("--lens-tolerance", type=float, default=0.10,
                   help="Maximum |reported - commanded| lens position in dioptres")
    p.add_argument("--samples", type=int, default=3, help="Median of this many frames at each step")
    p.add_argument("--settle-s", type=float, default=.12, help="Minimum time after commanding lens (seconds)")
    p.add_argument("--settle-frames", type=int, default=2)
    p.add_argument("--timeout-s", type=float, default=5.0, help="Per lens-position timeout")
    p.add_argument("--csv", type=Path, help="Optional semicolon-delimited per-frame metadata log")
    p.add_argument("--roi-report-interval", type=float, default=1.0,
                   help="A/C modes: seconds per median ROI report window")
    p.add_argument("--roi-report-change-pct", type=float, default=2.0,
                   help="A/C modes: minimum percentage change for console print")
    p.add_argument("--roi-report-lens-change", type=float, default=.05,
                   help="A/C modes: minimum lens position change in dioptres for console print")
    p.add_argument("--roi-report-heartbeat", type=float, default=10.0,
                   help="A/C modes: maximum seconds between console reports")
    p.add_argument("--disable-isp-sharpening", action=argparse.BooleanOptionalAction, default=True)
    p.add_argument("--self-test", action="store_true", help="Offline tests, without Pi hardware")
    args = p.parse_args()
    if args.self_test:
        self_test()
        return
    if args.width < 64 or args.height < 64 or args.samples < 1 or args.coarse_points < 3 or args.fine_points < 3 or args.precision_points < 3 or args.hysteresis_points < 3:
        p.error("Invalid image dimensions, samples or scan points")
    if args.settle_s < 0 or args.settle_frames < 0 or args.timeout_s <= 0 or args.lens_tolerance <= 0 or not math.isfinite(args.hysteresis_span) or args.hysteresis_span <= 0:
        p.error("Invalid settling/timeout values")
    if (args.roi_report_interval <= 0 or args.roi_report_heartbeat <= 0 or
            args.roi_report_change_pct < 0 or args.roi_report_lens_change < 0):
        p.error("Invalid ROI report interval, threshold or heartbeat")
    # Configure native libcamera logger before importing Picamera2 / libcamera.
    # Never redirect stderr: actual ERROR/FATAL messages remain visible.
    if args.camera_logs is not None:
        level = {"error": "ERROR", "warning": "WARN", "info": "INFO", "debug": "DEBUG"}[args.camera_logs]
        os.environ["LIBCAMERA_LOG_LEVELS"] = level
    else:
        os.environ.setdefault("LIBCAMERA_LOG_LEVELS", "ERROR")
    try:
        FocusApp(args).loop()
    except KeyboardInterrupt:
        # Also catches interruption during camera initialization, before loop().
        print("\nCtrl+C: program interrupted; exiting normally.", flush=True)
        return
    except (ImportError, OSError, RuntimeError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
