#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Raspberry Pi Picamera2 AWB gain calibration v0.4.3.

Original AWB optimization/repeated trials: Kim Miikki's awbgains.py (2023).
ROI behaviour follows roi-sharpness-picamera2-v1.4.py (2026).

No camera imports occur during --self-test. Intended for Raspberry Pi OS with
Picamera2/libcamera, OpenCV, NumPy and SciPy available in the active Python env.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_HELPERS = _HERE / "rpi_awb" if (_HERE / "rpi_awb/awb_optimizer.py").is_file() else _HERE
_CAPTURE_HELPERS = (_HERE if (_HERE / "camera_shared").is_dir()
                    else _HERE.parent.parent / "capture" / "usb")
for directory in (_HELPERS, _CAPTURE_HELPERS):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))

import numpy as np
from awb_optimizer import minimize_measured
from awb_roi_shared import Roi, find_roi_json, parse_roi, roi_from_json
from awb_runtime import wait_for_gains, control_gains, roi_text, trial_lines, summary_lines
from awb_analysis import mean_ci, grayness_metrics, statistical_report, make_plots as render_plots, parse_analysis
from awb_preview import neutral_reference_view
from awb_measurement import make_configuration, config_record, collect_samples
from awb_images import save_trial_images
from camera_shared.image_metadata import capture_metadata, resolve_attribution
from camera_shared.terminal_output import add_output_arguments, configure_pi_logging, resolve_output_level

VERSION = "0.4.4"
WINDOW = "AWB gains | Picamera2"


def rgb_distance(bgr: np.ndarray, roi: Roi) -> tuple[float, tuple[float, float, float], float]:
    """AWB objective on the original unannotated BGR image and selected ROI."""
    if bgr.ndim != 3 or bgr.shape[2] != 3:
        raise ValueError("Expected an 8-bit 3-channel BGR image")
    height, width = bgr.shape[:2]
    x0, y0, x1, y1 = roi.rect(width, height)
    if x1 - x0 < 16 or y1 - y0 < 16:
        raise ValueError("ROI smaller than 16x16")
    patch = bgr[y0:y1, x0:x1]
    # Picamera2 RGB888 outputs NumPy channel order B,G,R (OpenCV BGR).
    # No overlay text or ROI outline may enter the measurements.
    b, g, r = (float(x) for x in patch.mean(axis=(0, 1)))
    d = (abs(r - g) + abs(r - b) + abs(g - b)) / 3.0
    saturation = float(np.mean(patch.max(axis=2) >= 250))
    return d, (r, g, b), saturation


def save_results(directory: Path, mode: str, roi: Roi, roi_source: str,
                 settings: dict, trials: list[dict], evaluations: list[dict],
                 make_plots: bool, log_lines: list[str] | None = None, *, stem_name=None) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    name = stem_name or "awbgains-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    csv_path = directory / (name + "-trials.csv")
    if not trials:
        raise ValueError("No completed trials")
    columns = ["trial", "rgain_start", "bgain_start", "rgain_opt", "bgain_opt",
               "distance", "evaluations", "seconds", "saturation_fraction", "exposure_us", "analogue_gain",
               "optimizer_success", "optimizer_status", "optimizer_message", "optimizer_iterations",
               "verify_distance", "verify_distance_std", "verify_samples", "verify_seconds",
               "historical_min_distance", "historical_best_evaluation", "selected_evaluation",
               "optimizer_blocks", "gain_spread", "fresh_distance_spread", "max_recheck_change",
               "roi_image", "roi_reference_image"]
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        for row in trials:
            writer.writerow({k: row.get(k, "") for k in columns})
    with (directory / (name + "-evaluations.csv")).open("w", newline="", encoding="utf-8") as f:
        cols = ["trial", "evaluation", "rgain", "bgain", "distance", "r_mean", "g_mean", "b_mean", "saturation_fraction", "applied_rgain", "applied_bgain", "wait_seconds", "discarded_frames",
                "matching_frames", "sensor_timestamp_ns", "exposure_us", "analogue_gain",
                "distance_std", "sample_count", "sample_fps", "evaluation_seconds", "phase", "gain_match_policy"]
        writer = csv.DictWriter(f, fieldnames=cols)
        writer.writeheader()
        for row in evaluations:
            writer.writerow({k: row.get(k, "") for k in cols})
    with (directory / (name + "-samples.jsonl")).open("w", encoding="utf-8") as f:
        for evaluation in evaluations:
            for sample in evaluation.get("samples", []):
                f.write(json.dumps(dict(trial=evaluation["trial"], evaluation=evaluation["evaluation"],
                                        phase=evaluation.get("phase", "objective"), **sample), allow_nan=False) + "\n")
        for trial in trials:
            for sample in trial.get("verification_samples", []):
                f.write(json.dumps(dict(trial=trial["trial"], phase="verification", **sample), allow_nan=False) + "\n")
    rr = [float(t["rgain_opt"]) for t in trials]
    bb = [float(t["bgain_opt"]) for t in trials]
    summary = {
        "schema": "awbgains-rpi-prototype-v0.1", "program_version": VERSION, "mode": mode,
        "timestamp_local": datetime.now().astimezone().isoformat(),
        "roi_source": roi_source, "roi_normalized": dict(x=roi.x, y=roi.y, width=roi.w, height=roi.h),
        "settings": settings,
        "rgain": mean_ci(rr, settings.get("confidence", .95)), "bgain": mean_ci(bb, settings.get("confidence", .95)), "trials": trials,
        "notes": ["Calibration assumes a neutral patch. This is RGB equality after ISP processing, not a sensor-native radiometric calibration.",
                  "Ordinary t confidence intervals assume sufficiently independent trials and approximately normal trial estimates.",
                  "Camera-specific colour pipeline/CCM and illumination affect gains; no universal physical neutrality is claimed."],
    }
    with (directory / (name + "-summary.json")).open("w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2, allow_nan=False)
    report = statistical_report(trials, settings.get("analysis", ()),
        confidence=settings.get("confidence", .95), coverage=settings.get("ti_coverage", .99),
        stable_light=settings.get("stable_light", False))
    report["plots"] = []
    if make_plots or report["eligible"] or settings.get("grayness"):
        try:
            report["plots"] = render_plots(directory / name, summary, evaluations, report,
                basic=make_plots, grayness=settings.get("grayness", False))
        except Exception as exc:
            report["plot_error"] = str(exc)
            print(f"Plot generation failed; numerical results are saved: {exc}")
    for item, reason in report["skipped"].items():
        print(f"Analysis {item} skipped: {reason}")
    with (directory / (name + "-analysis.json")).open("w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, allow_nan=False)
    (directory / (name + ".log")).write_text("\n".join(log_lines or []) + "\n", encoding="utf-8")
    return csv_path


class AWBApp:
    def __init__(self, args):
        import cv2
        from picamera2 import Picamera2
        import libcamera

        self.cv2 = cv2
        self.args = args
        self.attribution = resolve_attribution(
            args.artist, args.copyright, legacy_copyright=args.legacy_copyright)
        path = find_roi_json(args.roi_file)
        self.manual_default = parse_roi(args.roi) if args.roi else Roi(.25, .25, .5, .5)
        self.manual = self.manual_default
        self.roi = self.manual
        self.roi_source = "manual"
        self.json_roi = None
        self.json_roi_path = path
        self.drag_start = None
        self.drag_current = None
        self.busy = False
        self.gui_ready = False
        self.show_overlay = True
        self.compare_roi = getattr(args, "gray_reference", False)
        self.log_lines = []
        self.aborted = False
        self.last_frame = None
        self.last_metadata = {}
        self.mode = args.mode
        self.width, self.height = args.width, args.height
        self.evaluations = []
        self.trials = []
        self.last_stats = "Press S to measure, R for roi.json, M for auto/optimize"
        if path:
            self.load_json_roi(verbose=getattr(args, "verbose", False))
        directory = Path(__file__).resolve().parent
        helpers = directory / "rpi_preview"
        if not (helpers / "camera_rpi.py").is_file():
            helpers = directory.parent.parent.parent / "shared/usb-tools/camera_tests_10"
        sys.path.insert(0, str(helpers))
        from camera_rpi import select_camera_index
        args.camera = select_camera_index(args.camera)
        self.camera = Picamera2(args.camera)
        self.camera_identity = {"model": self.camera.camera_properties.get("Model")}
        config = make_configuration(self.camera, args, libcamera)
        self.camera.configure(config)
        actual = self.camera.camera_configuration()["main"]
        if tuple(actual["size"]) != (self.width, self.height) or actual["format"] != "RGB888":
            raise RuntimeError(f"Unexpected actual stream configuration: {actual}")
        self.actual_config = config_record(self.camera.camera_configuration())
        self.available = self.camera.camera_controls
        if args.sensor_size:
            sensor = self.actual_config.get("sensor", {})
            if sensor.get("output_size") != list(args.sensor_size) or sensor.get("bit_depth") != args.sensor_bit_depth:
                self.camera.close()
                raise RuntimeError(f"Requested sensor mode not applied: {sensor}")
        if args.fps is not None:
            period = round(1e6 / args.fps)
            lo, hi, _ = self.available["FrameDurationLimits"]
            if not lo <= period <= hi:
                self.camera.close()
                raise ValueError("Requested FPS is outside this sensor mode's frame-duration limits")
        if "ColourGains" not in self.available or "AwbEnable" not in self.available:
            raise RuntimeError("Camera does not advertise required ColourGains/AwbEnable controls")
        self.gain_min = max(args.gain_min, float(self.available["ColourGains"][0]) + 1e-4)
        self.gain_max = min(args.gain_max, float(self.available["ColourGains"][1]))
        if self.gain_min >= self.gain_max:
            raise RuntimeError("Requested colour gain interval outside advertised camera bounds")
        try:
            self.camera.start()
            print(f"Optimal AWB | Picamera2 {VERSION} — Kim Miikki")
            print("Camera started; allow camera auto-controls to settle")
            self.settle(seconds=args.startup_s, frames=max(args.settle_frames, 3))
            init_md = self.last_metadata
            exposure = args.exposure_us if args.exposure_us is not None else int(init_md.get("ExposureTime", 20000))
            again = args.analogue_gain if args.analogue_gain is not None else float(init_md.get("AnalogueGain", 1.0))
            for name, value in (("ExposureTime", exposure), ("AnalogueGain", again)):
                if name not in self.available:
                    raise RuntimeError(f"Camera has no {name} control")
                lo, hi, _ = self.available[name]
                if not float(lo) <= float(value) <= float(hi):
                    raise ValueError(f"{name}={value} outside camera range [{lo}, {hi}]")
            if args.fps is not None and exposure > round(1e6 / args.fps):
                raise ValueError("Exposure exceeds requested FPS frame period; use a shorter exposure or lower FPS")
            self.exposure_us = exposure
            self.analogue_gain = again
            # Setting ExposureTime and AnalogueGain disables AE; do not set gains here.
            self.camera.set_controls({"AeEnable": False, "ExposureTime": exposure, "AnalogueGain": again})
            self.settle(seconds=.3, frames=max(args.settle_frames, 3))
            self.change_mode(self.mode)
            print(f"Exposure     : {self.exposure_us / 1000:g} ms (requested, fixed)")
            print(f"Analogue gain: {self.analogue_gain:g} (requested, fixed)")
            print(f"Capture      : {self.width} x {self.height}, RGB888, {getattr(self.args, 'capture_mode', 'preview')} configuration")
            print(f"ROI          : {roi_text(self.roi, self.width, self.height)}")
            if getattr(args, "verbose", False):
                print("Stream configuration:", json.dumps(self.actual_config, default=str))
                print(f"Settling: {args.settle_s:g} s after match, {args.settle_frames} matching frames")
            if getattr(args, "debug", False):
                print("Startup request metadata:", json.dumps(self.last_metadata, default=str))
            print("R JSON/manual | mouse drag = manual ROI | O reset | M switch mode | S start | V overlay | G neutral reference | ESC quit")
            self.show_overlay = True
        except Exception:
            try:
                self.camera.stop()
            finally:
                self.camera.close()
            raise

    def capture(self):
        req = self.camera.capture_request()
        try:
            arr = np.array(req.make_array("main"), copy=True)
            meta = dict(req.get_metadata())
            meta["frame_received_at"] = datetime.now().astimezone().isoformat(timespec="microseconds")
        finally:
            req.release()
        # RGB888 naming in Picamera2 yields NumPy BGR channel order.
        frame = np.asarray(arr)
        if frame.shape != (self.height, self.width, 3):
            raise RuntimeError(f"Unexpected image shape {frame.shape}")
        self.last_frame = frame
        self.last_metadata = meta
        return frame, meta

    def settle(self, seconds=0., frames=3):
        until = time.monotonic() + seconds
        n = 0
        while n < frames or time.monotonic() < until:
            frame, _ = self.capture()
            if self.gui_ready:
                self.ui_tick(frame)
                if self.aborted:
                    raise KeyboardInterrupt("Measurement aborted")
            n += 1
        return self.last_frame, self.last_metadata

    def load_json_roi(self, verbose=False):
        path = find_roi_json(self.args.roi_file)
        if path is None:
            if verbose:
                print("ROI source: manual (no roi.json discovered)")
            return False
        try:
            roi, mapping = roi_from_json(path, self.width, self.height, self.args.roi_relative)
        except ValueError as ex:
            print(f"WARNING: ROI JSON not active: {ex}", file=sys.stderr)
            return False
        self.json_roi = roi
        self.json_roi_path = path
        if verbose:
            print(f"ROI JSON available [{mapping}]: {path} -> {roi_text(roi, self.width, self.height)}")
        return True

    def toggle_roi(self):
        if self.roi_source == "json":
            self.roi, self.roi_source = self.manual, "manual"
        elif self.load_json_roi():
            self.roi, self.roi_source = self.json_roi, "json"
        else:
            print("Cannot activate roi.json; keeping manual ROI")
        print(f"Active {self.roi_source} ROI: {roi_text(self.roi, self.width, self.height)}")

    def on_mouse(self, event, x, y, flags, userdata):
        if self.busy or getattr(self, "compare_roi", False):
            return
        cv2 = self.cv2
        if event == cv2.EVENT_LBUTTONDOWN:
            if self.roi_source == "json":
                self.roi, self.roi_source = self.manual, "manual"
            self.drag_start = (x, y)
            self.drag_current = (x, y)
        elif event == cv2.EVENT_MOUSEMOVE and self.drag_start is not None:
            self.drag_current = (x, y)
        elif event == cv2.EVENT_LBUTTONUP and self.drag_start is not None:
            try:
                new_roi = Roi.from_pixels(*self.drag_start, x, y, self.width, self.height)
            except ValueError as ex:
                print(f"Invalid manual ROI: {ex}")
            else:
                self.manual = self.roi = new_roi
                self.roi_source = "manual"
                print(f"Selected manual ROI: {roi_text(self.roi, self.width, self.height)}")
            finally:
                self.drag_start = self.drag_current = None

    def show(self, frame):
        if self.busy or getattr(self, "compare_roi", False):
            patch = self.measurement_view(frame)
            self.cv2.imshow(WINDOW, patch)
            return
        if not self.show_overlay:
            self.cv2.imshow(WINDOW, frame)
            return
        annotated = frame.copy()
        x0, y0, x1, y1 = self.roi.rect(self.width, self.height)
        colour = (255, 255, 0) if self.roi_source == "json" else (0, 255, 0)
        self.cv2.rectangle(annotated, (x0, y0), (x1-1, y1-1), colour, 2)
        if self.drag_start and self.drag_current:
            self.cv2.rectangle(annotated, self.drag_start, self.drag_current, (0, 255, 255), 1)
        lines = [f"ROI={self.roi_source.upper()} | mode={self.mode.upper()} | N={self.args.trials}",
                 self.last_stats[:96], "S measure | M mode | R ROI JSON/manual | O reset | V overlay | G neutral reference | ESC quit"]
        for i, line in enumerate(lines):
            self.cv2.putText(annotated, line, (12, 27 + i*27),
                             self.cv2.FONT_HERSHEY_SIMPLEX, .55, (0, 0, 0), 3, self.cv2.LINE_AA)
            self.cv2.putText(annotated, line, (12, 27 + i*27),
                             self.cv2.FONT_HERSHEY_SIMPLEX, .55, (255, 255, 255), 1, self.cv2.LINE_AA)
        self.cv2.imshow(WINDOW, annotated)

    def measurement_view(self, frame):
        if getattr(self, "compare_roi", False):
            return neutral_reference_view(frame, self.roi,
                getattr(self, "preview_width", self.width),
                getattr(self, "preview_height", self.height), self.cv2)[0]
        x0, y0, x1, y1 = self.roi.rect(self.width, self.height)
        patch = frame[y0:y1, x0:x1]
        factor = min(self.width / patch.shape[1], self.height / patch.shape[0])
        size = (max(1, round(patch.shape[1] * factor)),
                max(1, round(patch.shape[0] * factor)))
        # Only display is resized. rgb_distance always receives the original frame.
        return self.cv2.resize(patch, size, interpolation=self.cv2.INTER_NEAREST)

    def report(self, line=""):
        self.log_lines.append(line)
        print(line, flush=True)

    def save_trial_snapshot(self, row, frame, sample, *, phase, requested=None, actual=None):
        # Standalone helper calls used in host tests may have no active session.
        stem = getattr(self, 'session_stem', None)
        if stem is None:
            return
        try:
            actual = actual or {}
            metadata = capture_metadata(
                software=f"awbgains-rpi.py {VERSION}", acquired_at=actual.get("frame_received_at"),
                camera=getattr(self, "camera_identity", {}), actual=actual,
                session_id=stem.name, cycle=row['trial'],
                white_balance_mode="manual" if phase == "verification" else "auto")
            info = save_trial_images(stem, row['trial'], frame, self.roi, sample,
                                     phase=phase, requested=requested, cv=self.cv2,
                                     metadata=metadata, attribution=getattr(self, "attribution", ("", "")))
            row['image_capture'] = info
            row['roi_image'] = info['files'].get('roi')
            row['roi_reference_image'] = info['files'].get('roi-reference')
            for filename in info['files'].values():
                self.report(f"Image saved: {filename}")
            for kind, reason in info['errors'].items():
                self.report(f"Image {kind} failed: {reason}; numerical results retained")
        except KeyboardInterrupt:
            self.aborted = True
            row['image_capture'] = {'phase':phase, 'files':{}, 'errors':{'snapshot':'Interrupted during image saving'}}
            self.report('Image saving interrupted; completed numerical result retained')
        except Exception as exc:
            row['image_capture'] = {'phase':phase, 'files':{}, 'errors':{'snapshot':str(exc)}}
            self.report(f"Image saving failed: {exc}; numerical results retained")

    def measure_frames(self, first, gains=None, count=None, *, grayness=False):
        def metric(frame):
            result = rgb_distance(frame, self.roi)
            if result[2] > self.args.max_saturation:
                raise RuntimeError(f"ROI saturation {result[2]:.2%}; adjust exposure")
            return result
        def tick(frame):
            if getattr(self, "gui_ready", False):
                self.ui_tick(frame)
            if self.aborted:
                raise KeyboardInterrupt("Measurement aborted")
        return collect_samples(first, self.capture, metric,
            count=count or getattr(self.args, "samples", 1), requested=gains,
            tolerance=getattr(self.args, "gain_tolerance", 1e-4), on_frame=tick,
            extra_metric=(lambda frame: grayness_metrics(frame, self.roi)) if grayness else None)

    def confirmed_gains(self, gains):
        self.camera.set_controls({"AwbEnable": False,
                                  "ColourGains": control_gains(gains)})
        def tick(frame):
            if self.gui_ready:
                self.ui_tick(frame)
            if self.aborted:
                raise KeyboardInterrupt("Measurement aborted")
        return wait_for_gains(
            self.capture, gains, tolerance=self.args.gain_tolerance,
            seconds=self.args.settle_s, frames=max(2, self.args.settle_frames),
            timeout=self.args.control_timeout_s, on_frame=tick)

    def ui_tick(self, frame=None):
        if frame is None:
            frame, _ = self.capture()
        self.show(frame)
        k = self.cv2.waitKey(1) & 0xff
        if k in (27, ord('q'), ord('Q')):
            if self.busy:
                self.aborted = True
            else:
                raise KeyboardInterrupt
        if k in (ord('g'), ord('G')):
            self.compare_roi = not getattr(self, "compare_roi", False)
            print("Neutral reference:", "on (G returns to ROI selection)" if self.compare_roi else "off")
        return k

    def change_mode(self, new_mode):
        if new_mode not in ("optimize", "auto"):
            raise ValueError(new_mode)
        self.mode = new_mode
        if new_mode == "auto":
            self.camera.set_controls({"AwbEnable": True})
        else:
            self.camera.set_controls({"AwbEnable": False})
        self.settle(seconds=self.args.settle_s, frames=max(self.args.settle_frames, 3))
        print("Mode:", new_mode)

    def run_optimize_trial(self, trial):
        # Refresh camera's auto AWB initial guess each trial; optimization itself
        # varies ColourGains, and AWB stays OFF while measuring candidate gains.
        initial = getattr(self.args, "initial_gains", None)
        if initial is None:
            self.camera.set_controls({"AwbEnable": True})
            self.settle(seconds=self.args.awb_seed_s, frames=max(3, self.args.settle_frames))
        first = initial if initial is not None else self.last_metadata.get("ColourGains")
        if first is None:
            raise RuntimeError("ColourGains not in camera metadata")
        start = np.clip(np.array(first, dtype=float), self.gain_min, self.gain_max)
        self.camera.set_controls({"AwbEnable": False})
        self.settle(seconds=self.args.settle_s, frames=max(3, self.args.settle_frames))
        evaluations = []
        t0 = time.perf_counter()
        self.report(f"Calibration {trial}/{self.args.trials}")
        print("Optimizing: ", end="", flush=True)
        def objective(x, phase):
            if self.aborted:
                raise KeyboardInterrupt("Measurement aborted")
            gains = np.clip(np.asarray(x, dtype=float), self.gain_min, self.gain_max)
            evaluation_started = time.perf_counter()
            frame, meta, confirmation = self.confirmed_gains(gains)
            actual = meta["ColourGains"]
            measured, frame, meta = self.measure_frames((frame, meta), gains)
            d, (r,g,b), sat = measured["distance"], measured["rgb"], measured["saturation_fraction"]
            if sat > self.args.max_saturation:
                raise RuntimeError(f"ROI saturation {sat:.2%} > limit {self.args.max_saturation:.2%}; adjust exposure")
            row = dict(trial=trial, evaluation=len(evaluations)+1, phase=phase, rgain=float(gains[0]),
                       bgain=float(gains[1]), distance=d, r_mean=r, g_mean=g, b_mean=b,
                       saturation_fraction=sat, applied_rgain=float(actual[0]), applied_bgain=float(actual[1]))
            row.update(confirmation)
            row.update(distance_std=measured["distance_std"], sample_count=measured["sample_count"],
                       sample_fps=measured["sample_fps"], samples=measured["rows"],
                       evaluation_seconds=time.perf_counter()-evaluation_started)
            row.update(sensor_timestamp_ns=meta.get("SensorTimestamp"),
                       exposure_us=meta.get("ExposureTime"), analogue_gain=meta.get("AnalogueGain"))
            evaluations.append(row)
            if len(evaluations) % 5 == 0:
                print(".", end="", flush=True)
            self.last_stats = f"Trial {trial}/{self.args.trials} eval {len(evaluations)} RGB=({r:.1f},{g:.1f},{b:.1f}) D={d:.3f}"
            self.ui_tick(frame)
            return d
        try:
            result = minimize_measured(objective, start,
                bounds=[(self.gain_min, self.gain_max)]*2, iterations=self.args.iterations,
                max_evaluations=getattr(self.args, "max_evaluations", 120),
                refresh_iterations=getattr(self.args, "refresh_iterations", 10),
                gain_xtol=getattr(self.args, "gain_xtol", self.args.tolerance),
                distance_ftol=getattr(self.args, "distance_ftol", self.args.tolerance))
        finally:
            print("\n", flush=True)
        best = evaluations[result.best_index]
        historical = evaluations[result.historical_best_index]
        row = dict(trial=trial, rgain_start=float(start[0]), bgain_start=float(start[1]),
                   rgain_opt=best["rgain"], bgain_opt=best["bgain"], distance=best["distance"],
                   evaluations=len(evaluations), seconds=time.perf_counter()-t0,
                   saturation_fraction=best["saturation_fraction"], exposure_us=best["exposure_us"],
                   analogue_gain=best["analogue_gain"],
                   optimizer_success=result.success, optimizer_status=result.status,
                   optimizer_message=result.message, optimizer_iterations=result.iterations,
                   optimizer_blocks=result.blocks, selected_evaluation=best["evaluation"],
                   historical_min_distance=historical["distance"],
                   historical_best_evaluation=historical["evaluation"],
                   gain_spread=result.gain_spread, fresh_distance_spread=result.fresh_distance_spread,
                   max_recheck_change=result.max_recheck_change)
        if getattr(self.args, "verify_frames", 0):
            verify_started = time.perf_counter()
            frame, meta, _ = self.confirmed_gains((best["rgain"], best["bgain"]))
            measured, verify_frame, verified_metadata = self.measure_frames((frame, meta), (best["rgain"], best["bgain"]),
                                                  count=self.args.verify_frames, grayness=getattr(self.args,"grayness",False))
            row.update(verify_distance=measured["distance"], verify_distance_std=measured["distance_std"],
                       verify_samples=measured["sample_count"], verification_samples=measured["rows"],
                       verify_seconds=time.perf_counter()-verify_started)
            self.save_trial_snapshot(row, verify_frame, measured['rows'][-1], phase='verification',
                                     requested=(best['rgain'],best['bgain']), actual=verified_metadata)
        for line in trial_lines(row):
            self.report(line)
        if result.max_recheck_change > getattr(self.args, "distance_ftol", self.args.tolerance):
            self.report(f"Recheck change: up to {result.max_recheck_change:.3f} D; noise/drift may affect selection")
        self.report()
        return row, evaluations

    def run_auto_trial(self, trial):
        # Auto-ISO disabled; leave AWB running and report its metadata, without
        # attempting to constrain the native AWB statistics to selected ROI.
        started = time.perf_counter()
        self.report(f"Calibration {trial}/{self.args.trials} (camera auto AWB)")
        self.camera.set_controls({"AwbEnable": True})
        frame, meta = self.settle(seconds=self.args.awb_seed_s, frames=max(3, self.args.settle_frames))
        gain = meta.get("ColourGains")
        if gain is None:
            raise RuntimeError("No ColourGains in AWB-auto frame metadata")
        measured, frame, meta = self.measure_frames((frame, meta), grayness=getattr(self.args,"grayness",False))
        d, (r,g,b), sat = measured["distance"], measured["rgb"], measured["saturation_fraction"]
        gain = (float(np.mean([v["applied_rgain"] for v in measured["rows"]])),
                float(np.mean([v["applied_bgain"] for v in measured["rows"]])))
        self.last_stats = f"Auto trial {trial}/{self.args.trials}, gains {gain[0]:.4f}, {gain[1]:.4f}, ROI D={d:.3f}"
        self.ui_tick(frame)
        row = dict(trial=trial, rgain_start=float(gain[0]), bgain_start=float(gain[1]),
                   rgain_opt=float(gain[0]), bgain_opt=float(gain[1]),
                   distance=d, evaluations=1, seconds=time.perf_counter()-started,
                   saturation_fraction=sat, exposure_us=meta.get("ExposureTime"),
                   analogue_gain=meta.get("AnalogueGain"))
        self.save_trial_snapshot(row, frame, measured['rows'][-1], phase='auto_measurement', actual=meta)
        for line in trial_lines(row):
            self.report(line)
        self.report()
        return row, [dict(trial=trial, evaluation=1, samples=measured["rows"],
                         distance=d, sample_count=measured["sample_count"],
                         distance_std=measured["distance_std"],sample_fps=measured["sample_fps"])]

    def run_trials(self):
        self.busy = True
        self.aborted = False
        started = time.perf_counter()
        chosen_mode, chosen_roi, chosen_source = self.mode, self.roi, self.roi_source
        self.evaluations, self.trials = [], []
        self.log_lines = []
        # Choose one shared stem before measurement so completed trial images
        # can be written immediately without retaining every image in memory.
        self.session_name = 'awbgains-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f')
        self.session_stem = Path(self.args.output) / self.session_name
        for line in (f"Optimal AWB | Picamera2 {VERSION} — Kim Miikki",
                     f"Session: {datetime.now().astimezone().isoformat()}",
                     f"Camera: {self.args.camera}",
                     f"Capture: {self.width} x {self.height}, RGB888, {getattr(self.args, 'capture_mode', 'preview')} configuration",
                     f"ROI ({chosen_source}): {roi_text(chosen_roi, self.width, self.height)}",
                     f"Exposure: {self.exposure_us / 1000:g} ms (requested, fixed)",
                     f"Analogue gain: {self.analogue_gain:g} (requested, fixed)",
                     f"Iterations: {self.args.iterations}",
                     f"Evaluation budget: {getattr(self.args, 'max_evaluations', 120)}; refresh every {getattr(self.args, 'refresh_iterations', 10)} iterations",
                     f"Settling: {self.args.settle_s:g} s + >= {max(2,self.args.settle_frames)} matching frames ({getattr(self.args, 'settling', 'conservative')})",
                     "Readback: float32 control identity (no adjacent gain values accepted)",
                     f"Samples/evaluation: {getattr(self.args, 'samples', 1)}",
                     f"Verification frames: {getattr(self.args, 'verify_frames', 0)}",
                     f"Stopping tolerances: gain={getattr(self.args, 'gain_xtol', .001):g}, D={getattr(self.args, 'distance_ftol', .001):g}", ""):
            self.report(line)
        try:
            for trial in range(1, self.args.trials+1):
                if self.aborted:
                    break
                if chosen_mode == "auto":
                    row, evaluations = self.run_auto_trial(trial)
                else:
                    row, evaluations = self.run_optimize_trial(trial)
                self.trials.append(row)
                self.evaluations.extend(evaluations)
        except KeyboardInterrupt:
            self.report("Interrupted: keeping completed trials only")
        except RuntimeError as exc:
            self.report(f"Calibration stopped: {exc}")
        finally:
            self.busy = False
            self.aborted = False
            # Keep the live preview's declared mode consistent with controls.
            self.camera.set_controls({"AwbEnable": chosen_mode == "auto"})
        if self.trials:
            for line in summary_lines(
                    self.trials, mean_ci([r["rgain_opt"] for r in self.trials], getattr(self.args,"confidence",.95)),
                    mean_ci([r["bgain_opt"] for r in self.trials], getattr(self.args,"confidence",.95)),
                    mode=chosen_mode, total_seconds=time.perf_counter()-started):
                self.report(line)
            csvfile = save_results(self.args.output, chosen_mode, chosen_roi, chosen_source,
                                   {"camera":self.args.camera, "width":self.width, "height":self.height,
                                    "main_configuration": {k: v for k, v in
                                        self.camera.camera_configuration()["main"].items()
                                        if k in ("size", "format", "stride", "framesize")},
                                    "configuration_kind": getattr(self.args, "capture_mode", "preview"),
                                    "actual_configuration": getattr(self, "actual_config", {}),
                                    "fps_requested": getattr(self.args, "fps", None),
                                    "noise_reduction": getattr(self.args, "noise_reduction", "unknown"),
                                    "samples": getattr(self.args, "samples", 1),
                                    "verify_frames": getattr(self.args, "verify_frames", 0),
                                    "gain_xtol": getattr(self.args, "gain_xtol", .001),
                                    "distance_ftol": getattr(self.args, "distance_ftol", .001),
                                    "initial_gains": getattr(self.args, "initial_gains", None),
                                    "exposure_us":self.exposure_us, "analogue_gain":self.analogue_gain,
                                    "iterations":self.args.iterations, "settle_s":self.args.settle_s,
                                    "settle_frames":self.args.settle_frames,
                                    "gain_tolerance":self.args.gain_tolerance,
                                    "gain_match_policy":"float32-control-identity",
                                    "settling_policy":getattr(self.args,"settling","conservative"),
                                    "max_evaluations":getattr(self.args,"max_evaluations",120),
                                    "refresh_iterations":getattr(self.args,"refresh_iterations",10),
                                    "confidence":getattr(self.args,"confidence",.95),
                                    "analysis":getattr(self.args,"analysis",()),
                                    "ti_coverage":getattr(self.args,"ti_coverage",.99),
                                    "stable_light":getattr(self.args,"stable_light",False),
                                    "grayness":getattr(self.args,"grayness",False),
                                    "control_timeout_s":self.args.control_timeout_s,
                                    "awb_seed_s":self.args.awb_seed_s,
                                    "gain_range":[self.gain_min,self.gain_max]},
                                   self.trials, self.evaluations, self.args.plots, self.log_lines,
                                   stem_name=self.session_name)
            print("Saved:", csvfile)
        else:
            self.report("No completed trials; nothing saved")

    def run(self):
        cv2 = self.cv2
        # Autosize ensures OpenCV mouse coordinates match acquisition pixels.
        self.preview_width = getattr(self.args, "preview_width", self.width)
        self.preview_height = getattr(self.args, "preview_height", self.height)
        try:
            import tkinter
            root = tkinter.Tk()
            root.withdraw()
            try:
                self.preview_width = min(self.preview_width, max(100, root.winfo_screenwidth()-80))
                self.preview_height = min(self.preview_height, max(100, root.winfo_screenheight()-120))
            finally:
                root.destroy()
        except Exception:
            # Tk is optional; explicit display bounds still work over SSH.
            print(f"Screen size unavailable; using preview bounds {self.preview_width} x {self.preview_height}")
        cv2.namedWindow(WINDOW, cv2.WINDOW_AUTOSIZE)
        cv2.setMouseCallback(WINDOW, self.on_mouse)
        self.gui_ready = True
        try:
            while True:
                frame, _ = self.capture()
                key = self.ui_tick(frame)
                if key in (ord('r'), ord('R')):
                    self.toggle_roi()
                elif key in (ord('o'), ord('O')):
                    self.manual = self.roi = self.manual_default
                    self.roi_source = "manual"
                    print("Manual ROI reset")
                elif key in (ord('m'), ord('M')):
                    self.change_mode("auto" if self.mode == "optimize" else "optimize")
                elif key in (ord('v'), ord('V')):
                    self.show_overlay = not self.show_overlay
                elif key in (ord('s'), ord('S')):
                    self.run_trials()
        finally:
            self.gui_ready = False
            cv2.destroyAllWindows()

    def close(self):
        try:
            self.camera.stop()
        finally:
            self.camera.close()


def self_test():
    from tempfile import TemporaryDirectory
    from awb_roi_shared import parse_roi
    x = np.zeros((80,120,3), dtype=np.uint8)
    x[20:40,30:50] = (100,100,100)
    roi = Roi(30/120,20/80,20/120,20/80)
    dist, rgb, sat = rgb_distance(x, roi)
    assert dist == 0 and rgb == (100,100,100) and sat == 0
    x[20:40,30:50] = (60,100,140)  # BGR => RGB R=140 B=60
    dist, rgb, sat = rgb_distance(x, roi)
    assert rgb == (140.,100.,60.) and abs(dist - 160/3) < 1e-8
    assert mean_ci([1.,2.,3.])["n"] == 3
    assert mean_ci([1.0])["ci"] is None
    assert parse_roi("0.1,0.2,0.5,0.4").x == .1
    with TemporaryDirectory() as td:
        output = Path(td)
        t = [dict(trial=i,rgain_start=1.1,bgain_start=1.3,rgain_opt=1.15+i*.01,
                  bgain_opt=1.33+i*.01,distance=.1,evaluations=8,seconds=2.,
                  saturation_fraction=0.,exposure_us=20000,analogue_gain=1.0) for i in (1,2,3)]
        path = save_results(output, "optimize", roi, "manual", {}, t, [], False)
        assert path.exists() and len(list(output.glob("*-summary.json"))) == 1
        assert find_roi_json(start=output) is None
        gp, parent, child = output / "gp", output / "gp" / "p", output / "gp" / "p" / "c"
        child.mkdir(parents=True)
        roi_data = {"schema_version": "1.0", "image": {"width": 1920, "height": 1080},
                    "roi": {"absolute": {"x0": 480, "x1": 959, "y0": 270, "y1": 539,
                                         "width": 480, "height": 270},
                            "relative": {"x0": .25, "y0": .25, "width": .25, "height": .25}},
                    "geometry": {"aspect_ratio": 480/270, "even_dimensions": True,
                                 "arbitrary_dimensions": False},
                    "selection": {"adjustment": "grow", "adjusted": False}}
        json_path = gp / "roi.json"
        json_path.write_text(json.dumps(roi_data), encoding="utf-8")
        assert find_roi_json(start=child) == json_path
        exact, mapping = roi_from_json(json_path, 1920, 1080)
        assert mapping == "absolute" and exact.rect(1920,1080) == (480,270,960,540)
        scaled, mapping = roi_from_json(json_path, 960,540, True)
        assert mapping.startswith("relative") and scaled.rect(960,540) == (240,135,480,270)
        try:
            roi_from_json(json_path, 960,540)
            assert False, "ROI dimension mismatch not rejected"
        except ValueError:
            pass
        # Pure-state ROI toggle without camera or GUI; same semantics as focus.
        app = AWBApp.__new__(AWBApp)
        app.args = argparse.Namespace(roi_file=json_path, roi_relative=True)
        app.width, app.height = 960,540
        app.manual = app.roi = Roi(.1,.1,.4,.4)
        app.roi_source = "manual"
        app.json_roi = None
        app.toggle_roi()
        assert app.roi_source == "json" and app.roi == scaled
        app.toggle_roi()
        assert app.roi_source == "manual" and app.roi == app.manual
    print("SELF-TEST PASS: RGB/BGR, ROI metrics/toggle, strict C-P-GP, Student-t CI, serialization (no camera)")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    p.add_argument("--camera", type=int, help="Picamera2 CSI index; default first CSI camera")
    p.add_argument("--width", type=int, default=960)
    p.add_argument("--height", type=int, default=540)
    p.add_argument("--roi", default=None, help="Normalized manual ROI x,y,w,h; default central 50 percent")
    p.add_argument("--roi-file", type=Path, help="Explicit roi.json; otherwise C-P-GP lookup")
    p.add_argument("--roi-relative", action="store_true", help="Allow same-aspect ROI mapping from another resolution")
    p.add_argument("--mode", choices=("auto","optimize"), default="optimize")
    p.add_argument("-n", "--trials", type=int, default=5, help="Repeated calibration trials")
    p.add_argument("-i", "--iterations", type=int, default=20, help="Max Nelder-Mead iterations per trial")
    p.add_argument("--tolerance", type=float, default=.001, help="Legacy default for both stopping tolerances")
    p.add_argument("--gain-xtol", type=float, help="Nelder-Mead gain-space stopping tolerance")
    p.add_argument("--distance-ftol", type=float, help="Nelder-Mead RGB-distance stopping tolerance")
    p.add_argument("--capture-mode", choices=("preview", "still", "video"), default="preview")
    p.add_argument("--samples", type=int, default=3, help="Frames per objective evaluation")
    p.add_argument("--verify-frames", type=int, default=10, help="Independent final frames per trial")
    p.add_argument("--fps", type=float, help="Explicit fixed requested FPS; otherwise unrestricted factory range")
    p.add_argument("--sensor-size", type=lambda s: tuple(map(int,s.lower().split("x"))))
    p.add_argument("--sensor-bit-depth", type=int)
    p.add_argument("--noise-reduction", choices=("off", "fast", "hq"), default="off")
    p.add_argument("--initial-gains", type=lambda s: tuple(map(float,s.split(","))),
                   help="Fixed optimizer seed R,B for paired experiments; otherwise camera AWB seed")
    p.add_argument("-e", "--exposure-ms", type=float, help="Exposure in ms; alternative to legacy --exposure-us")
    p.add_argument("--exposure-us", type=int, help="Fixed sensor exposure; default read AE initial metadata")
    p.add_argument("--analogue-gain", type=float, help="Fixed analogue gain; default read AE initial metadata")
    p.add_argument("--startup-s", type=float, default=2.0)
    p.add_argument("--awb-seed-s", type=float, default=2.0,
                   help="Camera auto-AWB settling seconds before each optimization trial to obtain initial gains; skipped with --initial-gains. Also used before auto-mode measurements")
    p.add_argument("--settling", choices=("conservative","fast"), default="conservative",
                   help="Fast is experimental: 0 s post-match delay, 2 matching frames")
    p.add_argument("--settle-s", type=float, default=None)
    p.add_argument("--settle-frames", type=int, default=None)
    p.add_argument("--gain-min", type=float, default=.1)
    p.add_argument("--gain-max", type=float, default=8.0)
    p.add_argument("--gain-tolerance", type=float, default=1e-4, help="Legacy additional limit; cannot relax exact float32 control matching")
    p.add_argument("--control-timeout-s", type=float, default=5.0,
                   help="Gain confirmation timeout; must exceed --settle-s")
    p.add_argument("--artist", help="Optional image author, or empty to disable artist.txt.")
    p.add_argument("--copyright", help="Optional image copyright notice.")
    p.add_argument("--legacy-copyright", action="store_true",
                   help="Use Artist as Copyright when no independent notice is configured.")
    p.add_argument("--version", action="version", version=VERSION)
    add_output_arguments(p)
    p.add_argument("--max-saturation", type=float, default=.01, help="Maximum proportion pixels with any channel >=250")
    p.add_argument("--output", type=Path, default=Path("."))
    p.add_argument("--plots", action="store_true", help="Post-capture optimization, gain/CI and verification figures")
    p.add_argument("--plot-all", action="store_true",
                   help="Enable basic plots, grayness and all optional analyses; sample-count and stable-light requirements still apply")
    p.add_argument("--gray-reference", action="store_true", help="Start with split ROI/neutral-reference display (G toggle)")
    p.add_argument("--preview-width", type=int, default=960, help="Maximum split-view width")
    p.add_argument("--preview-height", type=int, default=540, help="Maximum split-view height")
    p.add_argument("--max-evaluations", type=int, default=120, help="Per-trial search/refresh/recheck measurement budget; verification is additional")
    p.add_argument("--refresh-iterations", type=int, default=10)
    p.add_argument("--analysis", type=parse_analysis, default=(), help="Optional comma list: histogram,qq,ti,normality")
    p.add_argument("--confidence", type=float, default=.95)
    p.add_argument("--ti-coverage", type=float, default=.99)
    p.add_argument("--stable-light", action="store_true", help="Declare controlled illumination; required for normal TI, not proof of assumptions")
    p.add_argument("--grayness", action="store_true", help="Normalized RGB histograms/MSE on verification frames (or auto samples)")
    p.add_argument("--self-test", action="store_true", help="Run headless logic tests, no Raspberry Pi required")
    args = resolve_output_level(p.parse_args())
    if args.plot_all:
        args.plots = True
        args.grayness = True
        args.analysis = ('histogram','qq','ti','normality')
    args.settle_s = (0. if args.settling == "fast" else .15) if args.settle_s is None else args.settle_s
    args.settle_frames = (2 if args.settling == "fast" else 4) if args.settle_frames is None else args.settle_frames
    if args.max_evaluations < 6 or args.refresh_iterations < 1:
        p.error("Require max-evaluations >= 6 and refresh-iterations >= 1")
    if args.preview_width < 100 or args.preview_height < 100:
        p.error("Preview bounds must be >= 100 pixels")
    if not (0 < args.confidence < 1 and 0 < args.ti_coverage < 1):
        p.error("Confidence and TI coverage must be in (0,1)")
    args.gain_xtol = args.tolerance if args.gain_xtol is None else args.gain_xtol
    args.distance_ftol = args.tolerance if args.distance_ftol is None else args.distance_ftol
    if args.exposure_ms is not None:
        if args.exposure_us is not None or not math.isfinite(args.exposure_ms) or args.exposure_ms <= 0:
            p.error("Use one positive exposure argument: --exposure-ms or --exposure-us")
        args.exposure_us = round(args.exposure_ms * 1000)
    if not (1 <= args.samples <= 1000 and 2 <= args.verify_frames <= 1000):
        p.error("Require samples 1..1000 and verify-frames 2..1000")
    if not all(math.isfinite(x) and x > 0 for x in (args.gain_xtol, args.distance_ftol)):
        p.error("Stopping tolerances must be positive and finite")
    if args.fps is not None and (not math.isfinite(args.fps) or not 0 < args.fps <= 1000):
        p.error("Require FPS in (0,1000]")
    if bool(args.sensor_size) != bool(args.sensor_bit_depth):
        p.error("Specify both --sensor-size and --sensor-bit-depth")
    if args.sensor_size and (len(args.sensor_size)!=2 or min(args.sensor_size)<=0 or args.sensor_bit_depth not in (8,10,12,14,16)):
        p.error("Invalid sensor mode")
    if args.initial_gains is not None and (len(args.initial_gains)!=2 or not all(
            math.isfinite(x) and args.gain_min <= x <= args.gain_max for x in args.initial_gains)):
        p.error("Initial gains must be two finite numbers in the gain range")
    if args.self_test:
        self_test()
        return
    if not (2 <= args.trials <= 10000) or args.iterations < 1 or args.width < 32 or args.height < 32:
        p.error("Require trials 2..10000, iterations>=1, dimensions>=32x32")
    if not (0 < args.tolerance < 10) or args.settle_s < 0 or args.startup_s < 0 or args.awb_seed_s < 0 or args.settle_frames < 1:
        p.error("Invalid time/settle/tolerance parameters")
    if not (0 < args.gain_min < args.gain_max) or not 0 <= args.max_saturation < 1:
        p.error("Invalid gains/saturation limits")
    numeric = (args.tolerance, args.settle_s, args.startup_s, args.awb_seed_s,
               args.gain_min, args.gain_max, args.gain_tolerance, args.max_saturation,
               args.control_timeout_s)
    if not all(math.isfinite(v) for v in numeric):
        p.error("Numeric parameters must be finite")
    if args.gain_tolerance <= 0 or args.control_timeout_s <= args.settle_s:
        p.error("Require gain-tolerance>0 and control-timeout-s>settle-s")
    configure_pi_logging(args.debug)
    app = None
    try:
        app = AWBApp(args)
        app.run()
    except KeyboardInterrupt:
        print("Interrupted; closing camera")
    except (ImportError, OSError, RuntimeError, ValueError) as exc:
        if args.debug:
            traceback.print_exc()
        p.exit(1, f"awbgains-rpi: {exc}\n")
    finally:
        if app is not None:
            app.close()


if __name__ == "__main__":
    main()
