#!/usr/bin/env python3
"""Offline ROI Camera tests. No camera discovery, capture or real GUI is used."""
from contextlib import ExitStack, contextmanager, redirect_stdout, redirect_stderr
from copy import deepcopy
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "apps/roi/editor/roi-camera-rpi.py"
EDITOR = APP.parent


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


m = load("roi_camera_rpi_test", APP)
selector = m._load_selector(EDITOR / "roi-select.py")
CAMERAS = [dict(num=4, model="sensor-a", key="sensor-a", id="path-a"),
           dict(num=9, model="sensor-b", key="sensor-b", id="path-b")]
MODE = dict(size=(32, 24), bit_depth=12, fps=30)
FRAME = np.arange(24 * 32 * 3, dtype=np.uint8).reshape(24, 32, 3)


class FakeRequest:
    def __init__(self, metadata, frame=None):
        self.metadata = metadata
        self.frame = FRAME.copy() if frame is None else frame
        self.release = Mock()
        self.make_array = Mock(return_value=self.frame)

    def get_metadata(self):
        return self.metadata


class FakePicamera:
    def __init__(self):
        self.sensor_modes = [MODE]
        self.camera_controls = {"ExposureTime": (100, 2_000_000, 10000),
                                "FrameDurationLimits": (10000, 2_100_000, 33333),
                                "AnalogueGain": (1.0, 8.0, 1.0),
                                "AwbEnable": (False, True, True), "ColourGains": (0.0, 32.0, 1.0)}
        self.set_controls = Mock()
        self.start = Mock()
        self.stop = Mock()
        self.close = Mock()
        self.cancel_all_and_flush = Mock()
        self.requests = []
        self.base_timestamp = time.monotonic_ns() + 3_000_000_000
        self.started = False
        self.request_metadata = []
        self.make_error = None
        self.wait_error = None
        self.changed_geometry = False
        self.capture_request = Mock(side_effect=self._capture)

    def create_preview_configuration(self, **kwargs):
        self.created_config = kwargs
        return deepcopy(kwargs)

    def configure(self, config):
        self.config = config

    def camera_configuration(self):
        result = deepcopy(self.config)
        if self.changed_geometry:
            result["main"]["size"] = (16, 24)
        return result

    def _capture(self, **kwargs):
        return object()

    def wait(self, job, timeout):
        if self.wait_error:
            raise self.wait_error
        metadata = {"SensorTimestamp": self.base_timestamp + len(self.requests) * 100_000_000,
                    "ExposureTime": 20000, "AnalogueGain": 2.0, "ColourGains": (1.5, 2.5)}
        if self.request_metadata:
            metadata.update(self.request_metadata.pop(0))
        request = FakeRequest(metadata)
        if self.make_error:
            request.make_array.side_effect = self.make_error
        self.requests.append(request)
        return request


@contextmanager
def gui():
    """Patch every GUI boundary; image/geometry calculations stay real."""
    with ExitStack() as stack:
        patched = {}
        for name in ("namedWindow", "resizeWindow", "setMouseCallback", "imshow", "waitKey",
                     "destroyWindow", "destroyAllWindows", "setWindowTitle", "setWindowProperty",
                     "getWindowProperty", "getWindowImageRect", "moveWindow"):
            patched[name] = stack.enter_context(patch.object(cv2, name))
        patched["getWindowProperty"].return_value = 1
        patched["getWindowImageRect"].return_value = (0, 0, 640, 480)
        stack.enter_context(patch.object(m, "_screen_size", return_value=(640, 480)))
        stack.enter_context(patch.object(selector, "_X11PointerTracker",
                           return_value=SimpleNamespace(available=False, close=Mock())))
        stack.enter_context(patch.object(selector, "_poll_external_drag", return_value=False))
        yield patched


class OfflineTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(redirect_stdout(io.StringIO()))
        self.stack.enter_context(redirect_stderr(io.StringIO()))
        # An accidental real camera operation fails the test immediately.
        self.stack.enter_context(patch.object(m, "_picamera_factory", side_effect=AssertionError("real camera forbidden")))
        self.stack.enter_context(patch.object(m.camera_rpi, "discover_cameras", side_effect=AssertionError("discovery forbidden")))
        temp = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.out = Path(temp)


class CLITests(OfflineTests):
    def test_defaults(self):
        args = m.parse_args([])
        self.assertIsNone(args.camera)
        self.assertIsNone(args.exposure)
        self.assertFalse(args.legacy_file)
        self.assertFalse(args.force)
        self.assertEqual(args.output_dir, ".")

    def test_options_and_units(self):
        args = m.parse_args(["--camera", "9", "--sensor-mode", "1", "-e", "0.137", "-g", "1.5",
                             "-r", "1280x960", "--legacy-file", "-f", "--device", "path-b"])
        self.assertEqual((args.camera, args.sensor_mode, args.exposure, args.gain), (9, 1, .137, 1.5))
        self.assertEqual(args.resolution, (1280, 960))
        self.assertTrue(args.legacy_file)

    def test_invalid_arguments_fail_before_camera(self):
        for args in (["-e", "nan"], ["-g", "inf"], ["-e", "0"], ["--camera", "-1"],
                     ["--sensor-mode", "-1"], ["-n", "0"], ["-r", "0x4"], ["-r", "bad"]):
            with self.subTest(args=args), self.assertRaises(SystemExit) as cm:
                m.main(args)
            self.assertEqual(cm.exception.code, 2)

    def test_help_and_foreign_cwd(self):
        result = subprocess.run([sys.executable, str(APP), "--help"], cwd=self.out,
                                env={**os.environ, "PYTHONPATH": ""}, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--legacy-file", result.stdout)

    def test_camera_index_is_not_list_position(self):
        self.assertIs(m._select_camera(CAMERAS, index=9), CAMERAS[1])
        self.assertIs(m._select_camera(CAMERAS, device="path-a"), CAMERAS[0])
        self.assertIs(m._select_camera(CAMERAS, camera_number=2), CAMERAS[1])
        with self.assertRaises(m.ROICameraError):
            m._select_camera(CAMERAS, index=0)

    def test_multiple_cameras_require_selection_noninteractive(self):
        with patch.object(sys.stdin, "isatty", return_value=False), self.assertRaises(m.ROICameraError):
            m._select_camera(CAMERAS)

    def test_interactive_camera_selection(self):
        with patch.object(sys.stdin, "isatty", return_value=True), patch("builtins.input", return_value="2"):
            self.assertIs(m._select_camera(CAMERAS), CAMERAS[1])

    def test_mode_selection_and_errors(self):
        large = dict(size=(64, 48), bit_depth=10)
        self.assertIs(m._choose_mode([MODE, large]), large)
        self.assertIs(m._choose_mode([MODE, large], 0), MODE)
        for modes, index in (([], None), ([MODE], 1)):
            with self.assertRaises(m.ROICameraError):
                m._choose_mode(modes, index)

    def test_rpicam_config_and_cli_precedence(self):
        config = m.camera_common.create_config("rpi", cameras={"sensor-a": {
            "resolution": {"width": 32, "height": 24},
            "exposure": {"auto": False, "exposure_ms": 15, "analogue_gain": 3}}})
        path = self.out / "rpicam.json"
        m.camera_common.save_config(config, "rpi", path)
        resolved, sources = m._resolve_config(self.out, None)
        self.assertIn(path, sources)
        self.assertEqual(m._config_resolution(resolved, "sensor-a"), (32, 24))
        settings = m._effective_settings(resolved, "sensor-a")
        fake = FakePicamera()
        cap = m.PicameraCapture(CAMERAS[0], factory=lambda _: fake)
        self.addCleanup(cap.release)
        cap.configure(MODE, (32, 24), settings, exposure_ms=20, gain=2)
        self.assertEqual((cap.manual_us, cap.fixed_gain), (20000, 2))
        self.assertEqual(settings["exposure"]["exposure_ms"], 15)

    def test_selector_module_binding_is_local(self):
        sentinel = object()
        with patch.dict(sys.modules, {"roi_common": sentinel}):
            loaded = m._load_selector(EDITOR / "roi-select.py")
            self.assertIs(loaded.roi_common, m.roi_common)
            self.assertIs(sys.modules["roi_common"], sentinel)

    def test_selector_without_live_entrypoint_rejected(self):
        path = self.out / "selector.py"
        path.write_text("pass\n")
        with self.assertRaises(m.ROICameraError):
            m._load_selector(path)


class CaptureTests(OfflineTests):
    def new_cap(self, *, exposure=20, gain=2):
        fake = FakePicamera()
        factory = Mock(return_value=fake)
        cap = m.PicameraCapture(CAMERAS[1], factory=factory)
        self.addCleanup(cap.release)
        factory.assert_called_once_with(9)
        cap.configure(MODE, (32, 24), {}, exposure_ms=exposure, gain=gain)
        cap.start()
        return cap, fake

    def test_configuration_format_and_mode(self):
        cap, fake = self.new_cap()
        self.assertEqual(fake.created_config["main"], {"format": "RGB888", "size": (32, 24)})
        self.assertEqual(fake.created_config["sensor"], {"output_size": (32, 24), "bit_depth": 12})
        self.assertFalse(fake.created_config["queue"])
        self.assertIsNone(fake.created_config["raw"])

    def test_exposure_units_no_usb_100us_rounding(self):
        cap, fake = self.new_cap(exposure=.137)
        self.assertEqual(cap.manual_us, 137)
        self.assertEqual(fake.set_controls.call_args_list[0].args[0]["ExposureTime"], 137)

    def test_limits_and_long_frame_duration(self):
        cap, fake = self.new_cap(exposure=1500)
        controls = fake.set_controls.call_args_list[0].args[0]
        self.assertGreaterEqual(controls["FrameDurationLimits"][1], 1_500_000)
        for value in (.001, 2500, float("nan")):
            with self.subTest(value=value), self.assertRaises(m.ROICameraError):
                cap.set_exposure(value)
        self.assertEqual(cap.manual_us, 1_500_000)

    def test_gain_outside_limits(self):
        with self.assertRaises(m.ROICameraError):
            self.new_cap(gain=20)

    def test_shortening_exposure_allows_previous_long_requests_to_drain(self):
        cap, fake = self.new_cap(exposure=2000)
        cap.set_exposure(None)
        self.assertGreaterEqual(cap.timeout, 8.0)

    def test_manual_to_auto_releases_exposure_override_keeps_cli_gain(self):
        cap, fake = self.new_cap()
        cap.set_exposure(None)
        controls = fake.set_controls.call_args.args[0]
        self.assertTrue(controls["AeEnable"])
        self.assertEqual(controls["ExposureTime"], 0)
        self.assertEqual(controls["AnalogueGain"], 2)

    def test_auto_without_fixed_gain_and_manual_latches_metadata_gain(self):
        cap, fake = self.new_cap(exposure=None, gain=None)
        self.assertEqual(fake.set_controls.call_args_list[0].args[0]["AnalogueGain"], 0)
        cap.read()
        cap.set_exposure(20)
        self.assertEqual(fake.set_controls.call_args.args[0]["AnalogueGain"], 2)
        cap.set_exposure(None)
        self.assertEqual(fake.set_controls.call_args.args[0]["AnalogueGain"], 0)

    def test_delayed_settings_frames_are_discarded_and_released(self):
        cap, fake = self.new_cap()
        fake.request_metadata = [{"ExposureTime": 1000}] * 5 + [{"ExposureTime": 19990}] * 3
        ok, frame = cap.read()
        self.assertTrue(ok)
        self.assertEqual(len(fake.requests), 8)
        self.assertEqual(cap.metadata["ExposureTime"], 19990)
        np.testing.assert_array_equal(frame, FRAME)
        for request in fake.requests:
            request.release.assert_called_once()
        fake.requests[-1].frame[:] = 0
        np.testing.assert_array_equal(frame, FRAME)
        self.assertIsNotNone(fake.capture_request.call_args_list[0].kwargs["flush"])

    def test_unsettled_controls_fail_without_accepting_frame(self):
        cap, fake = self.new_cap()
        fake.request_metadata = [{"ExposureTime": 1000}] * 16
        with self.assertRaisesRegex(m.ROICameraError, "settle"):
            cap.read()
        self.assertEqual(cap.metadata, {})
        self.assertTrue(all(r.release.call_count == 1 for r in fake.requests))

    def test_copy_failure_releases_request(self):
        cap, fake = self.new_cap()
        fake.make_error = RuntimeError("broken buffer")
        with self.assertRaisesRegex(m.ROICameraError, "broken buffer"):
            cap.read()
        self.assertTrue(all(r.release.call_count == 1 for r in fake.requests))

    def test_timeout_cleans_up_camera(self):
        cap, fake = self.new_cap()
        fake.wait_error = TimeoutError("camera disconnected")
        with self.assertRaisesRegex(m.ROICameraError, "disconnected"):
            cap.read()
        cap.release()
        fake.cancel_all_and_flush.assert_called_once()
        fake.stop.assert_called_once()
        fake.close.assert_called_once()
        cap.release()
        fake.close.assert_called_once()

    def test_missing_stale_timestamp(self):
        for metadata in ({"SensorTimestamp": None}, {"SensorTimestamp": 1}):
            with self.subTest(metadata=metadata):
                cap, fake = self.new_cap()
                fake.request_metadata = [metadata] * 4
                with self.assertRaisesRegex(m.ROICameraError, "Timestamp"):
                    cap.read()

    def test_close_even_when_stop_fails(self):
        cap, fake = self.new_cap()
        fake.stop.side_effect = RuntimeError("stop failed")
        with self.assertRaises(RuntimeError):
            cap.release()
        fake.close.assert_called_once()

    def test_geometry_change_is_rejected(self):
        fake = FakePicamera()
        fake.changed_geometry = True
        cap = m.PicameraCapture(CAMERAS[0], factory=lambda _: fake)
        self.addCleanup(cap.release)
        with self.assertRaisesRegex(m.ROICameraError, "geometry"):
            cap.configure(MODE, (32, 24), {})

    def test_frame_shape_change_is_rejected(self):
        cap, fake = self.new_cap()
        original_wait = fake.wait
        def wait(*args, **kwargs):
            req = original_wait(*args, **kwargs)
            req.make_array.return_value = np.zeros((2, 2, 3), np.uint8)
            return req
        fake.wait = wait
        with self.assertRaisesRegex(m.ROICameraError, "unexpected camera frame"):
            cap.read()
        self.assertTrue(all(r.release.call_count == 1 for r in fake.requests))


class GeometryTests(OfflineTests):
    def test_rotation_roundtrip_all_corners(self):
        for rotation in (0, 90, 180, 270):
            for roi in ((0, 0, 8, 6), (24, 18, 8, 6), (4, 2, 10, 12), (0, 0, 32, 24)):
                with self.subTest(rotation=rotation, roi=roi):
                    displayed = selector._rotate_roi(roi, rotation, 32, 24)
                    self.assertEqual(selector._unrotate_roi(displayed, rotation, 32, 24), roi)
                    rotated_frame = np.rot90(FRAME, -(rotation // 90))
                    x, y, w, h = displayed
                    source = np.rot90(rotated_frame[y:y+h, x:x+w], rotation // 90)
                    x, y, w, h = roi
                    np.testing.assert_array_equal(source, FRAME[y:y+h, x:x+w])

    def test_zoom_pointer_edges_and_center(self):
        for zoom in (1, 2, 4, 6, 8):
            for center in ((0, 0), (1919, 1199), (960, 600)):
                viewport = selector._zoom_viewport(1920, 1200, zoom, center)
                x, y, w, h = viewport
                self.assertTrue(0 <= x <= 1920-w and 0 <= y <= 1200-h)
                geometry = selector._compute_preview_geometry(w, h, 640, 480)
                self.assertEqual(selector._canvas_to_image((geometry.image_left, geometry.image_top),
                                 geometry, 1920, 1200, viewport), (x, y))
                self.assertEqual(selector._canvas_to_image((geometry.image_right, geometry.image_bottom),
                                 geometry, 1920, 1200, viewport), (x+w-1, y+h-1))
                self.assertEqual(selector._canvas_to_image((-100, -100), geometry, 1920, 1200, viewport), (x, y))

    def test_drag_mouse_in_zoom_maps_full_image_coordinates(self):
        geometry = selector._compute_preview_geometry(16, 12, 160, 120)
        state = selector.SelectionState(image=FRAME[6:18, 8:24], image_width=32, image_height=24,
                                        arbitrary_dimensions=False, adjustment="grow", geometry=geometry, display=None)
        state.viewport = (8, 6, 16, 12)
        with gui():
            selector._mouse_callback(cv2.EVENT_LBUTTONDOWN, 0, 0, cv2.EVENT_FLAG_LBUTTON, state)
            selector._mouse_callback(cv2.EVENT_LBUTTONUP, 159, 119, 0, state)
        self.assertEqual(state.raw_roi, (8, 6, 16, 12))
        self.assertEqual(state.final_roi, state.raw_roi)

    def test_freeze_rotation_zoom_effects_fullscreen_preserve_accepted_frame(self):
        cap = Mock()
        cap.read.return_value = (True, FRAME.copy())
        states = []
        sequence = iter([ord("p"), ord("g"), ord("i"), ord("z"), ord("r"), ord("f"), ord("f"), 13])
        with gui() as g:
            def callback(name, function, state):
                states.append(state)
            def key(delay):
                if delay == 1:
                    return -1
                state = states[-1]
                if state.raw_roi is None:
                    # Real mouse events, including pixel-count endpoint convention.
                    selector._mouse_callback(cv2.EVENT_LBUTTONDOWN, 4, 2, cv2.EVENT_FLAG_LBUTTON, state)
                    selector._mouse_callback(cv2.EVENT_LBUTTONUP, 11, 7, 0, state)
                return next(sequence)
            g["setMouseCallback"].side_effect = callback
            g["waitKey"].side_effect = key
            host = dict(name="test", normal_size=(32, 24), screen_size=(64, 48), fullscreen=False)
            raw_roi, frame = selector.select_roi_live(cap, FRAME, host=host)
        self.assertEqual(raw_roi, (4, 2, 8, 6))
        cap.read.assert_called_once()
        self.assertFalse(host["fullscreen"])
        np.testing.assert_array_equal(frame, FRAME)
        self.assertFalse(np.shares_memory(frame, FRAME))
        m._save_live_selection(selector, raw_roi, frame, self.out, force=False)
        np.testing.assert_array_equal(cv2.imread(str(self.out / "roi.png")), FRAME[2:8, 4:12])

    def test_live_exposure_keys_reach_adapter(self):
        cap = Mock()
        cap.read.return_value = True, FRAME.copy()
        cap.manual_us = 20000
        def select(cap_arg, frame, *, host, on_key):
            for key in (ord("0"), ord("."), ord("+"), ord("-")):
                on_key(key)
            return None
        with gui(), patch.object(selector, "select_roi_live", side_effect=select):
            m._preview_and_capture(cap, CAMERAS[0], {"ExposureTime": (100, 1000000, 0)},
                                   self.out / "roi-fov.png", initial_auto_exposure=True,
                                   initial_exposure_ms=None, selector_module=selector)
        self.assertEqual(cap.set_exposure.call_args_list[0].args, (None,))
        self.assertEqual(cap.set_exposure.call_args_list[1].args, (20.0,))

    def test_legacy_zoom_never_crops_saved_fov(self):
        cap = Mock()
        cap.read.return_value = (True, FRAME.copy())
        sequence = iter([ord("g"), ord("i"), ord("z"), ord("z"), 13])
        with gui() as g:
            g["waitKey"].side_effect = lambda _: next(sequence)
            result = m._preview_and_capture(cap, CAMERAS[0], {}, self.out / "roi-fov.png",
                                           initial_auto_exposure=True, initial_exposure_ms=None,
                                           legacy_file=True)
        self.assertTrue(result)
        saved = cv2.imread(str(self.out / "roi-fov.png"), cv2.IMREAD_UNCHANGED)
        np.testing.assert_array_equal(saved, cv2.bitwise_not(cv2.cvtColor(FRAME, cv2.COLOR_BGR2GRAY)))


class OutputTests(OfflineTests):
    def save(self, force=False, frame=None):
        m._save_live_selection(selector, (4, 2, 7, 5), FRAME if frame is None else frame, self.out, force=force)

    def contents(self):
        return {name: (self.out / name).read_bytes() for name in m.OUTPUT_NAMES}

    def test_trio_and_three_json_consumers(self):
        self.save()
        modules = [m.roi_common,
                   load("usb_roi_reader", ROOT / "apps/capture/usb/camera_shared/roi_common.py"),
                   load("legacy_roi_reader", m.SHARED_DIR / "local.bin/roi_common.py")]
        for module in modules:
            data = module.load_roi(self.out / "roi.json")
            self.assertEqual(data["schema_version"], "1.0")
            self.assertEqual(data["roi"]["absolute"], dict(x0=4, y0=2, x1=11, y1=7, width=8, height=6))
        np.testing.assert_array_equal(cv2.imread(str(self.out / "roi-fov.png")), FRAME)
        np.testing.assert_array_equal(cv2.imread(str(self.out / "roi.png")), FRAME[2:8, 4:12])

    def test_awb_focus_json_compatibility(self):
        m._save_live_selection(selector, (4, 2, 16, 16), FRAME, self.out, force=False)
        awb = load("awb_roi_reader", ROOT / "apps/calibration/awb/awb_roi_shared.py")
        focus = load("focus_roi_reader", ROOT / "apps/calibration/focus/roi-sharpness-rpi.py")
        for module in (awb, focus):
            roi, mapping = module.roi_from_json(self.out / "roi.json", 32, 24)
            self.assertEqual(roi.rect(32, 24), (4, 2, 20, 18))
            self.assertEqual(mapping, "absolute")

    def test_odd_roi_at_right_edge_does_not_shift_anchor(self):
        with self.assertRaises(m.roi_common.ROIError):
            m._save_live_selection(selector, (25, 2, 7, 6), FRAME, self.out, force=False)
        self.assertEqual(list(self.out.iterdir()), [])

    def test_no_force_preserves_all_files(self):
        self.save()
        before = self.contents()
        with self.assertRaises(FileExistsError):
            self.save(frame=FRAME ^ 255)
        self.assertEqual(self.contents(), before)

    def test_force_replaces_consistent_trio(self):
        self.save()
        self.save(force=True, frame=FRAME ^ 255)
        np.testing.assert_array_equal(cv2.imread(str(self.out / "roi-fov.png")), FRAME ^ 255)
        np.testing.assert_array_equal(cv2.imread(str(self.out / "roi.png")), FRAME[2:8, 4:12] ^ 255)

    def test_write_failure_preserves_old_trio(self):
        self.save()
        before = self.contents()
        with patch.object(selector, "write_selected_image", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.save(force=True, frame=FRAME ^ 255)
        self.assertEqual(self.contents(), before)
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), sorted(m.OUTPUT_NAMES))

    def test_failed_publication_rolls_back_old_trio(self):
        self.save()
        before = self.contents()
        replace = os.replace
        def fail(source, destination):
            if Path(source).name == "roi.png" and Path(destination).parent == self.out:
                raise OSError("publication failed")
            return replace(source, destination)
        with patch.object(m.os, "replace", side_effect=fail), self.assertRaises(OSError):
            self.save(force=True, frame=FRAME ^ 255)
        self.assertEqual(self.contents(), before)

    def test_racing_output_creation_not_overwritten(self):
        link = os.link
        def race(source, destination):
            if Path(destination).name == "roi.png":
                Path(destination).write_bytes(b"other writer")
            return link(source, destination)
        with patch.object(m.os, "link", side_effect=race), self.assertRaises(FileExistsError):
            self.save()
        self.assertEqual((self.out / "roi.png").read_bytes(), b"other writer")
        self.assertFalse((self.out / "roi-fov.png").exists())
        self.assertFalse((self.out / "roi.json").exists())

    def test_symlink_and_active_lock_refused(self):
        external = self.out / "external"
        external.write_bytes(b"original")
        (self.out / "roi.png").symlink_to(external)
        with self.assertRaises(m.ROICameraError):
            self.save(force=True)
        self.assertEqual(external.read_bytes(), b"original")
        (self.out / "roi.png").unlink()
        (self.out / ".roi-camera.lock").write_text("another writer")
        with self.assertRaises(FileExistsError):
            self.save(force=True)
        self.assertTrue((self.out / ".roi-camera.lock").exists())

    def test_legacy_cancel_preserves_old_trio(self):
        self.save()
        before = self.contents()
        with tempfile.TemporaryDirectory(dir=self.out) as temp, patch.object(m, "_launch_selector", return_value=0):
            self.assertEqual(m._finish_legacy(EDITOR / "roi-select.py", Path(temp), self.out, force=True), 0)
        self.assertEqual(self.contents(), before)

    def test_legacy_selector_failure_preserves_old_trio(self):
        self.save()
        before = self.contents()
        with tempfile.TemporaryDirectory(dir=self.out) as temp, patch.object(m, "_launch_selector", return_value=2):
            self.assertEqual(m._finish_legacy(EDITOR / "roi-select.py", Path(temp), self.out, force=True), 2)
        self.assertEqual(self.contents(), before)

    def test_legacy_subprocess_uses_selected_schema_and_publishes_matching_gray_trio(self):
        # Exercise the real subprocess bootstrap but substitute only the GUI in
        # the existing selector. Its CLI, image read, crop and JSON write run.
        shim = self.out / "headless_selector.py"
        shim.write_text("import runpy, sys\n" +
            f"d=runpy.run_path({str(EDITOR / 'roi-select.py')!r})\n" +
            "d['main'].__globals__['select_roi']=lambda *a, **k: (4,2,7,5)\n" +
            "d['main'].__globals__['close_highgui']=lambda: None\n" +
            "sys.exit(d['main']())\n")
        with tempfile.TemporaryDirectory(dir=self.out) as temp:
            stage = Path(temp)
            gray = cv2.cvtColor(FRAME, cv2.COLOR_BGR2GRAY)
            m._write_fov(stage / "roi-fov.png", gray)
            rc = m._finish_legacy(shim, stage, self.out, force=False)
        self.assertEqual(rc, 0)
        data = m.roi_common.load_roi(self.out / "roi.json")
        self.assertEqual(data["selection"]["reference"], "roi-fov.png")
        np.testing.assert_array_equal(cv2.imread(str(self.out / "roi.png"), cv2.IMREAD_UNCHANGED), gray[2:8, 4:12])

    def test_inconsistent_trio_not_published(self):
        with tempfile.TemporaryDirectory(dir=self.out) as temp:
            stage = Path(temp)
            m._write_fov(stage / "roi-fov.png", FRAME)
            m._write_fov(stage / "roi.png", FRAME[:6, :8])
            m.roi_common.save_roi(m.roi_common.create_roi(32, 24, 4, 2, 8, 6), stage / "roi.json")
            with self.assertRaisesRegex(m.ROICameraError, "does not match"):
                m._publish_outputs(stage, self.out, force=False)
        self.assertFalse((self.out / "roi.json").exists())


class MainTests(OfflineTests):
    def run_main(self, *, preview=None, setup_error=None, start_error=None, legacy=False):
        fake = FakePicamera()
        if setup_error:
            fake.configure = Mock(side_effect=setup_error)
        if start_error:
            fake.start.side_effect = start_error
        cap = m.PicameraCapture(CAMERAS[0], factory=lambda _: fake)
        with patch.object(m.camera_rpi, "discover_cameras", return_value=CAMERAS), \
             patch.object(m, "PicameraCapture", return_value=cap), \
             patch.object(m, "_preview_and_capture", return_value=preview), gui():
            rc = m.main(["--camera", "4", "-o", str(self.out)] + (["--legacy-file"] if legacy else []))
        return rc, fake

    def test_main_live_success_and_release(self):
        rc, fake = self.run_main(preview=((4, 2, 8, 6), FRAME))
        self.assertEqual(rc, 0)
        fake.close.assert_called_once()
        fake.stop.assert_called_once()
        self.assertTrue((self.out / "roi.json").exists())

    def test_main_cancel_and_release(self):
        rc, fake = self.run_main()
        self.assertEqual(rc, 0)
        fake.close.assert_called_once()
        self.assertEqual(list(self.out.iterdir()), [])

    def test_configuration_start_and_interrupt_errors_close_camera(self):
        for args in (dict(setup_error=RuntimeError("configure")), dict(start_error=RuntimeError("start")),
                     dict(start_error=KeyboardInterrupt())):
            with self.subTest(args=args):
                rc, fake = self.run_main(**args)
                self.assertEqual(rc, 130 if isinstance(args.get("start_error"), KeyboardInterrupt) else 2)
                fake.close.assert_called_once()
                self.assertFalse((self.out / "roi.json").exists())

    def test_existing_output_refused_before_discovery(self):
        (self.out / "roi.json").write_text("old")
        with patch.object(sys.stdin, "isatty", return_value=False):
            self.assertEqual(m.main(["-o", str(self.out)]), 2)
        self.assertEqual((self.out / "roi.json").read_text(), "old")


class FocusWBPicamera(FakePicamera):
    def __init__(self, *, autofocus=True):
        super().__init__()
        if autofocus:
            self.camera_controls.update({"AfMode": (0, 2, 0), "AfTrigger": (0, 1, 0),
                                         "LensPosition": (0.0, 7.0, 1.0)})
        self.lens = 1.25
        self.colour_gains = (1.5, 2.5)
        self.af_job = object()
        self.af_success = True
        self.af_state = 2  # libcamera AfStateEnum.Focused
        self.af_error = None
        self.obey_lens = True
        self.obey_wb = True
        self.missing_lens = False
        self.set_controls = Mock(side_effect=self._set)
        self.autofocus_cycle = Mock(return_value=self.af_job)

    def _set(self, controls):
        if "LensPosition" in controls and self.obey_lens:
            self.lens = controls["LensPosition"]
        if "ColourGains" in controls and self.obey_wb:
            self.colour_gains = controls["ColourGains"]

    def wait(self, job, timeout):
        if job is self.af_job:
            if self.af_error:
                raise self.af_error
            self.lens = 2.375
            return self.af_success
        req = super().wait(job, timeout)
        req.metadata.update(ColourGains=self.colour_gains, AfState=self.af_state)
        if not self.missing_lens:
            req.metadata["LensPosition"] = self.lens
        return req


class FocusWBTests(OfflineTests):
    def new_cap(self, *, autofocus=True, start=True, **kwargs):
        fake = FocusWBPicamera(autofocus=autofocus)
        cap = m.PicameraCapture(CAMERAS[0], factory=lambda _: fake)
        self.addCleanup(cap.release)
        cap.configure(MODE, (32, 24), {}, **kwargs)
        if start:
            cap.start()
        return cap, fake

    def test_cli_af_and_wb_valid_combinations(self):
        for args in (["--af-mode", "auto"], ["--af-mode", "manual", "--af-lock"],
                     ["--af-mode", "manual", "--lens-position", "0"],
                     ["--rgain", "1.3", "--bgain", "2.7"], ["--wb-mode", "auto"],
                     ["--wb-mode", "manual", "--rgain", "1.3", "--bgain", "2.7"]):
            with self.subTest(args=args):
                m.parse_args(args)

    def test_cli_conflicts_rejected(self):
        for args in (["--af-lock"], ["--af-mode", "manual"],
                     ["--af-mode", "auto", "--af-lock"],
                     ["--af-mode", "manual", "--af-lock", "--lens-position", "1"],
                     ["--af-mode", "manual", "--lens-position", "nan"],
                     ["--af-mode", "manual", "--lens-position", "-1"],
                     ["--rgain", "1.2"], ["--bgain", "1.2"],
                     ["--wb-mode", "auto", "--rgain", "1.2", "--bgain", "2"]):
            with self.subTest(args=args), self.assertRaises(SystemExit):
                m.parse_args(args)

    def test_no_af_camera_no_auto_controls_or_menu(self):
        cap, fake = self.new_cap(autofocus=False)
        self.assertFalse(cap.af_supported)
        self.assertFalse(any("AfMode" in c.args[0] for c in fake.set_controls.call_args_list))
        with patch.object(m.cli_input, "input_choice") as choose:
            self.assertTrue(m._interactive_settings(cap, ord("a")))
            choose.assert_not_called()
        self.assertFalse(cap._snapshot()["af"]["supported"])

    def test_explicit_af_rejected_on_camera_without_support(self):
        for options in (dict(af_mode="auto"), dict(af_mode="manual", af_lock=True),
                        dict(af_mode="manual", lens_position=1)):
            with self.subTest(options=options), self.assertRaisesRegex(m.ROICameraError, "no AF"):
                self.new_cap(autofocus=False, **options)

    def test_continuous_is_the_auto_mode(self):
        from libcamera import controls
        cap, fake = self.new_cap(af_mode="auto")
        self.assertEqual(fake.set_controls.call_args.args[0]["AfMode"], controls.AfModeEnum.Continuous)
        cap.read()
        self.assertEqual(cap.preview_record["af"]["mode"], "auto")
        self.assertIsNone(cap.preview_record["af"]["af_search_success"])
        self.assertFalse(cap.preview_record["af"]["verified"])

    def test_lock_uses_af_cycle_then_actual_lens_position(self):
        from libcamera import controls
        cap, fake = self.new_cap()
        cap.set_focus("af-lock")
        fake.autofocus_cycle.assert_called_once_with(wait=False)
        self.assertEqual(fake.set_controls.call_args.args[0],
                         {"AfMode": controls.AfModeEnum.Manual, "LensPosition": 2.375})
        self.assertTrue(cap.focus_state["af_search_success"])
        self.assertTrue(cap.focus_state["verified"])
        self.assertEqual(cap.metadata["LensPosition"], 2.375)
        self.assertIsNone(cap.focus_state["requested_lens_position"])
        self.assertTrue(all(req.release.call_count == 1 for req in fake.requests))

    def test_startup_lock_is_after_camera_start(self):
        cap, fake = self.new_cap(start=False, af_mode="manual", af_lock=True)
        fake.autofocus_cycle.assert_not_called()
        cap.start()
        self.assertTrue(cap.started)
        self.assertTrue(cap.focus_state["verified"])

    def test_unsuccessful_af_cycle_never_claims_lock(self):
        cap, fake = self.new_cap()
        fake.af_success = False
        with self.assertRaisesRegex(m.ROICameraError, "NOT locked"):
            cap.set_focus("af-lock")
        self.assertFalse(cap.focus_state["af_search_success"])
        self.assertFalse(cap.focus_state["verified"])
        self.assertFalse(any("LensPosition" in c.args[0] for c in fake.set_controls.call_args_list))

    def test_af_timeout_never_claims_lock(self):
        cap, fake = self.new_cap()
        fake.af_error = TimeoutError("AF timeout")
        with self.assertRaisesRegex(m.ROICameraError, "NOT locked"):
            cap.set_focus("af-lock")
        self.assertFalse(cap.focus_state["af_search_success"])
        self.assertFalse(cap.focus_state["verified"])

    def test_success_without_focused_state_or_lens_readback_is_rejected(self):
        for attr, value in (("missing_lens", True), ("af_state", 3)):
            with self.subTest(attr=attr):
                cap, fake = self.new_cap()
                setattr(fake, attr, value)
                with self.assertRaisesRegex(m.ROICameraError, "NOT locked"):
                    cap.set_focus("af-lock")
                self.assertFalse(cap.focus_state["verified"])

    def test_manual_value_verification_and_dynamic_range(self):
        cap, fake = self.new_cap(af_mode="manual", lens_position=0)
        self.assertFalse(cap.focus_state["verified"])
        cap.read()
        self.assertTrue(cap.focus_state["verified"])
        self.assertEqual(cap.metadata["LensPosition"], 0)
        cap.set_focus("value", 6.75)
        self.assertEqual(cap.metadata["LensPosition"], 6.75)
        before = fake.set_controls.call_count
        with self.assertRaisesRegex(m.ROICameraError, "limits"):
            cap.set_focus("value", 7.01)
        self.assertEqual(fake.set_controls.call_count, before)

    def test_manual_value_readback_mismatch_is_not_verified(self):
        cap, fake = self.new_cap()
        fake.obey_lens = False
        with self.assertRaisesRegex(m.ROICameraError, "not confirmed"):
            cap.set_focus("value", 6)
        self.assertFalse(cap.focus_state["verified"])
        self.assertNotEqual(cap.metadata.get("LensPosition"), 6)

    def test_af_lock_final_manual_readback_must_match_found_value(self):
        cap, fake = self.new_cap()
        original_set = fake._set
        def drifting(controls):
            original_set(controls)
            if "LensPosition" in controls:
                fake.lens = 6.5
        fake.set_controls.side_effect = drifting
        with self.assertRaisesRegex(m.ROICameraError, "not confirmed"):
            cap.set_focus("af-lock")
        self.assertTrue(cap.focus_state["af_search_success"])
        self.assertFalse(cap.focus_state["verified"])

    def test_wb_manual_float32_readback_preserves_requested_values(self):
        cap, fake = self.new_cap(rgain=1.3, bgain=2.7)
        self.assertFalse(cap.wb_state["verified"])
        cap.read()
        self.assertEqual(cap.wb_state["requested_colour_gains"], [1.3, 2.7])
        self.assertEqual(cap.metadata["ColourGains"], tuple(float(np.float32(v)) for v in (1.3, 2.7)))
        self.assertTrue(cap.wb_state["verified"])
        controls = fake.set_controls.call_args_list[1].args[0]
        self.assertFalse(controls["AwbEnable"])
        self.assertNotIn("ColourTemperature", controls)

    def test_wb_auto_does_not_claim_fixed_gains_verified(self):
        cap, fake = self.new_cap(rgain=1.3, bgain=2.7)
        cap.set_white_balance(True)
        self.assertEqual(fake.set_controls.call_args.args[0], {"AwbEnable": True})
        self.assertIsNone(cap.wb_state["requested_colour_gains"])
        self.assertFalse(cap.wb_state["verified"])
        self.assertIsNotNone(cap.metadata["ColourGains"])

    def test_wb_manual_requires_both_gains_within_reported_limits(self):
        cap, fake = self.new_cap()
        for gains in ((1, None), (0, 2), (1, 33), (float("nan"), 1)):
            with self.subTest(gains=gains), self.assertRaises(m.ROICameraError):
                cap.set_white_balance(False, *gains)

    def test_wb_readback_mismatch_is_not_verified(self):
        cap, fake = self.new_cap()
        fake.obey_wb = False
        with self.assertRaisesRegex(m.ROICameraError, "settle"):
            cap.set_white_balance(False, 1.3, 2.7)
        self.assertFalse(cap.wb_state["verified"])

    def test_adjacent_float32_gain_is_not_mistaken_for_requested(self):
        cap, fake = self.new_cap()
        fake.obey_wb = False
        fake.colour_gains = (float(np.nextafter(np.float32(1.3), np.float32(2))), float(np.float32(2.7)))
        with self.assertRaises(m.ROICameraError):
            cap.set_white_balance(False, 1.3, 2.7)
        self.assertFalse(cap.wb_state["verified"])

    def test_exposure_controls_do_not_change_focus_or_white_balance(self):
        cap, fake = self.new_cap()
        cap.set_focus("value", 3)
        cap.set_white_balance(False, 1.3, 2.7)
        af, wb = deepcopy(cap.focus_state), deepcopy(cap.wb_state)
        cap.set_exposure(20)
        cap.set_exposure(None)
        controls = fake.set_controls.call_args.args[0]
        self.assertFalse(any(k in controls for k in ("AfMode", "LensPosition", "AwbEnable", "ColourGains")))
        self.assertEqual(cap.focus_state, af)
        self.assertEqual(cap.wb_state, wb)

    def test_interactive_auto_lock_value_and_wb(self):
        cap = Mock()
        cap.af_supported = True
        cap.last_confirmed_focus = None
        cap.controls = {"LensPosition": (0, 7, 1), "ColourGains": (0, 32, 1)}
        with patch.object(sys.stdin, "isatty", return_value=True):
            for choice in ("auto", "lock", "value"):
                with patch.object(m.cli_input, "input_choice", return_value=choice), \
                     patch.object(m.cli_input, "input_float", return_value=3.5):
                    m._interactive_settings(cap, ord("a"))
                cap.set_focus.assert_called_with("af-lock" if choice == "lock" else choice,
                                                 3.5 if choice == "value" else None)
            with patch.object(m.cli_input, "input_choice", return_value="manual"), \
                 patch.object(m.cli_input, "input_float", side_effect=[1.3, 2.7]):
                m._interactive_settings(cap, ord("w"))
            cap.set_white_balance.assert_called_with(False, 1.3, 2.7)

    def test_frozen_frame_metadata_stays_with_accepted_image(self):
        cap, fake = self.new_cap()
        _, frame = cap.read()
        displayed = deepcopy(cap.preview_record)
        cap.set_focus("value", 5)
        cap.set_white_balance(False, 1.3, 2.7)
        self.assertEqual(cap.preview_record, displayed)
        self.assertEqual(cap.metadata["LensPosition"], 5)
        self.assertIn("LP=1.25", cap.status_text())
        m._save_live_selection(selector, (4, 2, 8, 6), frame, self.out, force=False,
                               metadata=cap.preview_record)
        saved = json.loads((self.out / m.METADATA_FILENAME).read_text())["capture"]
        self.assertEqual(saved["af"]["actual_lens_position"], 1.25)
        self.assertEqual(saved["white_balance"]["mode"], "auto")
        cap.read()
        self.assertEqual(cap.preview_record["af"]["actual_lens_position"], 5)
        self.assertEqual(cap.preview_record["white_balance"]["mode"], "manual")

    def test_saved_metadata_separates_requests_actual_and_success(self):
        cap, fake = self.new_cap(rgain=1.3, bgain=2.7)
        cap.set_focus("af-lock")
        _, frame = cap.read()
        m._save_live_selection(selector, (4, 2, 8, 6), frame, self.out, force=False,
                               metadata=cap.preview_record)
        data = json.loads((self.out / m.METADATA_FILENAME).read_text())
        self.assertTrue(data["capture"]["af"]["af_search_success"])
        self.assertTrue(data["capture"]["af"]["verified"])
        self.assertEqual(data["capture"]["af"]["actual_lens_position"], 2.375)
        self.assertEqual(data["capture"]["white_balance"]["requested_colour_gains"], [1.3, 2.7])
        roi_data = json.loads((self.out / "roi.json").read_text())
        self.assertEqual(roi_data["schema_version"], "1.0")
        self.assertNotIn("af", roi_data)
        self.assertNotIn("white_balance", roi_data)

    def test_camera_state_is_added_to_title_not_pixels(self):
        cap, fake = self.new_cap()
        cap.read()
        with gui() as g:
            proxy = m._PreviewCV2(cv2, cap)
            proxy.setWindowTitle("window", "LIVE | 2x")
            text = g["setWindowTitle"].call_args.args[1]
        self.assertIn("AF auto/continuous", text)
        self.assertIn("WB auto", text)
        self.assertIn("LP=1.25", text)
        self.assertIn("EXP auto", text)

    def test_fullscreen_status_overlay_does_not_modify_source_canvas(self):
        cap, fake = self.new_cap()
        cap.read()
        canvas = np.full((480, 640, 3), 127, dtype=np.uint8)
        before = canvas.copy()
        with gui() as g:
            m._PreviewCV2(cv2, cap).imshow("fullscreen", canvas)
            shown = g["imshow"].call_args.args[1]
        np.testing.assert_array_equal(canvas, before)
        self.assertEqual(shown.shape, canvas.shape)
        self.assertFalse(np.array_equal(shown, canvas))

    def test_failed_af_session_saves_failure_record_and_preserves_roi_outputs(self):
        m._save_live_selection(selector, (4, 2, 8, 6), FRAME, self.out, force=False)
        before = {name: (self.out / name).read_bytes() for name in m.OUTPUT_NAMES}
        fake = FocusWBPicamera()
        fake.af_success = False
        cap = m.PicameraCapture(CAMERAS[0], factory=lambda _: fake)
        with patch.object(m.camera_rpi, "discover_cameras", return_value=CAMERAS), \
             patch.object(m, "PicameraCapture", return_value=cap), gui():
            rc = m.main(["--camera", "4", "-o", str(self.out), "-f",
                         "--af-mode", "manual", "--af-lock"])
        self.assertEqual(rc, 2)
        reports = list(self.out.glob("roi-camera-error-*.json"))
        self.assertEqual(len(reports), 1)
        report = json.loads(reports[0].read_text())
        self.assertIsNone(report["accepted_frame"])
        self.assertFalse(report["requested_af"]["af_search_success"])
        self.assertFalse(report["requested_af"]["verified"])
        self.assertEqual(before, {name: (self.out / name).read_bytes() for name in m.OUTPUT_NAMES})
        fake.close.assert_called_once()


class EndpointDiagnosticsTests(OfflineTests):
    def new_cap(self, **options):
        fake = FocusWBPicamera()
        fake.camera_controls["LensPosition"] = (0.0, 15.0, 1.0)
        cap = m.PicameraCapture(CAMERAS[1], factory=lambda _: fake)
        self.addCleanup(cap.release)
        cap.diagnostic_dir = self.out
        cap.configure(MODE, (32, 24), {}, **options)
        cap.start()
        return cap, fake

    def test_original_reports_have_matching_manual_position_and_auto_wb(self):
        for value in (0, 15):
            report = json.loads((Path(__file__).parent / "fixtures" / f"imx708-lens-{value}-original-error.json").read_text())
            cap, fake = self.new_cap(af_mode="manual", lens_position=value)
            observed = report["last_observed_metadata"]
            self.assertEqual(observed["AfState"], 0)
            self.assertEqual(report["requested_white_balance"]["mode"], "auto")
            self.assertIsNone(cap.manual_us)
            self.assertIsNone(cap.expected_gain)
            checks = cap._control_checks(observed)
            self.assertEqual(m._failed_checks(checks), [])
            self.assertTrue(next(c for c in checks if c["name"] == "LensPosition")["passed"])

    def test_endpoint_reached_at_end_of_old_window_gets_full_confirmation(self):
        for value in (0, 15):
            for arrival in (14, 15):  # first match at frame 15 or 16
                with self.subTest(value=value, arrival=arrival):
                    cap, fake = self.new_cap()
                    original_wait = fake.wait
                    def delayed(job, timeout):
                        req = original_wait(job, timeout)
                        index = len(fake.requests) - 1
                        req.metadata.update(LensPosition=value if index >= arrival else 1.0, AfState=0,
                                            ExposureTime=29997, AnalogueGain=1.56097555)
                        return req
                    fake.wait = delayed
                    # The old 16-frame loop would have only 1 or 2 matches:
                    old_matches = 16 - arrival
                    self.assertLess(old_matches, 3)
                    cap.set_focus("value", value)
                    self.assertEqual(len(fake.requests), arrival + 3)
                    self.assertEqual(cap.last_verification["consecutive_matches"], 3)
                    self.assertTrue(cap.focus_state["verified"])
                    self.assertEqual(cap.metadata["LensPosition"], value)
                    self.assertEqual(m._failed_checks(cap.last_verification["checks"]), [])
                    self.assertTrue(all(r.release.call_count == 1 for r in fake.requests))

    def test_broken_confirmation_run_is_rejected_with_specific_counter(self):
        cap, fake = self.new_cap()
        original_wait = fake.wait
        def delayed(job, timeout):
            req = original_wait(job, timeout)
            req.metadata.update(LensPosition=15 if len(fake.requests) == 16 else 1.0, AfState=0)
            return req
        fake.wait = delayed
        with self.assertRaisesRegex(m.ROICameraError, "LensPosition.*ConsecutiveMatches"):
            cap.set_focus("value", 15)
        self.assertEqual(len(fake.requests), 17)
        self.assertFalse(cap.focus_state["verified"])
        failures = m._failed_checks(cap.last_verification["checks"])
        self.assertEqual({c["name"] for c in failures}, {"LensPosition", "ConsecutiveMatches"})

    def test_manual_controls_fail_independently_and_auto_values_are_observations(self):
        cap, fake = self.new_cap()
        actual = dict(ExposureTime=29997, AnalogueGain=1.56, ColourGains=(1.2, 1.8), LensPosition=0, AfState=0)
        cap.focus_target = 0
        cap.focus_state.update(mode="manual", method="value")
        self.assertTrue(cap._matches(actual))
        cap.manual_us, cap.expected_gain, cap.wb_gains = 20000, 2.0, (1.3, 2.7)
        checks = cap._control_checks(actual)
        self.assertEqual({c["name"] for c in m._failed_checks(checks)},
                         {"ExposureTime", "AnalogueGain", "ColourGains"})
        self.assertTrue(next(c for c in checks if c["name"] == "LensPosition")["passed"])
        for check in checks:
            for key in ("requested", "observed", "tolerance", "reason", "required", "mode"):
                self.assertIn(key, check)

    def test_stale_matching_position_is_never_accepted(self):
        cap, fake = self.new_cap(af_mode="manual", lens_position=0)
        fake.base_timestamp = 1_000_000_000
        with self.assertRaisesRegex(m.ROICameraError, "ExposureStartAfterControls"):
            cap.read()
        self.assertFalse(cap.focus_state["verified"])
        self.assertEqual(cap.preview_record, {})

    def test_failure_report_preserves_all_frame_checks_and_control_requests(self):
        cap, fake = self.new_cap()
        cap.set_exposure(20)
        fake.request_metadata = [{"ExposureTime": 29997}] * 16
        with self.assertRaises(m.ROICameraError) as caught:
            cap.set_focus("value", 0)
        m._write_failure_report(self.out, cap, caught.exception)
        record = json.loads(next(self.out.glob("roi-camera-error-*.json")).read_text())
        self.assertEqual(record["requested_controls"]["ExposureTime"], {"mode": "manual", "value": 20000})
        self.assertEqual(len(record["verification_history"]), 16)
        last = record["last_verification"]
        failure = next(c for c in last["checks"] if c["name"] == "ExposureTime")
        self.assertEqual((failure["requested"], failure["observed"]), (20000, 29997))
        self.assertFalse(failure["passed"])
        self.assertEqual(failure["tolerance"]["absolute"], 400)

    def test_menu_failure_can_restore_zero_without_ending_session(self):
        cap, fake = self.new_cap(af_mode="manual", lens_position=0)
        cap.read()
        self.assertEqual(cap.last_confirmed_focus, 0)
        fake.obey_lens = False
        with patch.object(sys.stdin, "isatty", return_value=True), \
             patch.object(m.cli_input, "input_choice", side_effect=["raw", "restore"]), \
             patch.object(m.cli_input, "input_float", return_value=15):
            m._interactive_settings(cap, ord("a"))
        self.assertTrue(cap.started)
        fake.close.assert_not_called()
        self.assertEqual(cap.focus_target, 0)
        self.assertTrue(cap.focus_state["verified"])
        cap.read()  # session can continue acquiring, not just leave the menu
        records = list(self.out.glob("roi-camera-error-*.json"))
        self.assertEqual(len(records), 1)
        self.assertEqual(json.loads(records[0].read_text())["operation"]["requested_lens_position"], 15)

    def test_menu_control_write_failure_returns_to_menu_and_retry_works(self):
        cap, fake = self.new_cap()
        cap.read()
        original_set = fake._set
        attempts = []
        def fail_once(controls):
            if "LensPosition" in controls:
                attempts.append(controls["LensPosition"])
                if len(attempts) == 1:
                    raise RuntimeError("control write failed")
            original_set(controls)
        fake.set_controls.side_effect = fail_once
        with patch.object(sys.stdin, "isatty", return_value=True), \
             patch.object(m.cli_input, "input_choice", side_effect=["raw", "raw"]), \
             patch.object(m.cli_input, "input_float", side_effect=[15, 14]):
            m._interactive_settings(cap, ord("a"))
        self.assertTrue(cap.focus_state["verified"])
        self.assertEqual(cap.focus_target, 14)
        self.assertEqual(len(cap.failure_records), 1)
        self.assertTrue(cap.started)

    def test_temperature_optional_threshold_is_diagnostic_not_rejection(self):
        cap, fake = self.new_cap()
        cap.temperature_warn = 75
        with redirect_stderr(io.StringIO()) as output:
            for value in (69, 80, 80):
                cap._observe_temperature({"SensorTemperature": value})
        self.assertEqual(output.getvalue().count("WARNING"), 1)
        self.assertTrue(cap.temperature["warning"])
        self.assertIn("not ambient", output.getvalue())
        self.assertEqual(cap.temperature["sensor_celsius"], 80)
        self.assertTrue(cap._matches({"SensorTemperature": 80}))  # auto controls: temperature is not a gate
        cap.temperature_warn = None
        cap._observe_temperature({"SensorTemperature": 80})
        self.assertFalse(cap.temperature["warning"])

    def test_nonfinite_observation_is_rejected_and_diagnostic_json_remains_valid(self):
        cap, fake = self.new_cap(af_mode="manual", lens_position=0)
        fake.lens = float("nan")
        with self.assertRaises(m.ROICameraError) as caught:
            cap.read()
        m._write_failure_report(self.out, cap, caught.exception)
        report = json.loads(next(self.out.glob("roi-camera-error-*.json")).read_text(),
                            parse_constant=lambda value: self.fail("non-standard JSON constant: " + value))
        check = next(c for c in report["last_verification"]["checks"] if c["name"] == "LensPosition")
        self.assertEqual(check["observed"], "nan")
        self.assertFalse(check["passed"])


class FocusDistanceTests(OfflineTests):
    def test_main_distance_option_reaches_camera_and_metadata(self):
        fake = FocusWBPicamera()
        fake.camera_controls["LensPosition"] = (0, 15, 1)
        cap = m.PicameraCapture(CAMERAS[1], factory=lambda _: fake)
        def preview(*args, **kwargs):
            _, frame = cap.read()
            return (4, 2, 8, 6), frame
        with patch.object(m.camera_rpi, "discover_cameras", return_value=CAMERAS), \
             patch.object(m, "PicameraCapture", return_value=cap), \
             patch.object(m, "_preview_and_capture", side_effect=preview), gui():
            rc = m.main(["--camera", "9", "--focus-distance", "75mm", "-o", str(self.out)])
        self.assertEqual(rc, 0)
        af = json.loads((self.out / m.METADATA_FILENAME).read_text())["capture"]["af"]
        self.assertEqual(af["mode"], "manual")
        self.assertEqual(af["requested_distance"]["unit"], "mm")
        self.assertTrue(af["verified"])
        fake.close.assert_called_once()

    def test_equivalent_units_and_normalized_spelling(self):
        for text in ("75mm", "7.5cm", "0.075m", " 7.5 CM ", "7,5cm", "+7.5e-2 M"):
            with self.subTest(text=text):
                distance = m._parse_focus_distance(text)
                self.assertAlmostEqual(distance["metres"], .075)
                self.assertAlmostEqual(distance["lens_position"], 13.3333333333333)
                self.assertEqual(distance["input"], text)
                self.assertEqual(m._distance_label(distance), "7.5 cm")
        self.assertEqual(m._parse_focus_distance("1m")["lens_position"], 1)
        self.assertEqual(m._parse_focus_distance("10m")["lens_position"], .1)

    def test_infinity_and_zero_are_not_missing(self):
        for text in ("inf", " INF ", "infinity", "∞"):
            distance = m._parse_focus_distance(text)
            self.assertEqual(distance["lens_position"], 0.0)
            self.assertTrue(distance["infinite"])
            self.assertIsNone(distance["metres"])
            self.assertEqual(m._distance_label(m._nominal_distance(0)), "infinity")
            json.dumps(distance, allow_nan=False)

    def test_invalid_distance_inputs(self):
        for text in ("", "75", "0m", "-1cm", "nanm", "infm", "1km", "1e999m", "1e-999m", "1.2.3cm"):
            with self.subTest(text=text), self.assertRaises(m.argparse.ArgumentTypeError):
                m._parse_focus_distance(text)

    def test_cli_manual_inference_and_existing_forms(self):
        for args in (["--focus-distance", "75mm"], ["--focus-distance", "inf"],
                     ["--lens-position", "0"], ["--af-mode", "manual", "--lens-position", "1"],
                     ["--af-mode", "manual", "--af-lock"]):
            self.assertEqual(m.parse_args(args).af_mode, "manual")

    def test_cli_conflicts(self):
        for args in (["--focus-distance", "75mm", "--lens-position", "1"],
                     ["--focus-distance", "75mm", "--af-lock"],
                     ["--focus-distance", "inf", "--af-mode", "auto"],
                     ["--lens-position", "0", "--af-mode", "auto"]):
            with self.subTest(args=args), self.assertRaises(SystemExit):
                m.parse_args(args)

    def test_distance_range_uses_camera_limits_without_clamping(self):
        fake = FocusWBPicamera()
        fake.camera_controls["LensPosition"] = (0, 15, 1)
        cap = m.PicameraCapture(CAMERAS[1], factory=lambda _: fake)
        self.addCleanup(cap.release)
        cap.configure(MODE, (32, 24), {}, af_mode="manual", focus_distance=m._parse_focus_distance("75mm"))
        cap.start()
        cap.read()
        self.assertAlmostEqual(cap.focus_target, 1 / .075)
        with self.assertRaisesRegex(m.ROICameraError, "limits"):
            cap.set_focus("distance", distance=m._parse_focus_distance("1mm"))
        self.assertAlmostEqual(cap.focus_target, 1 / .075)
        cap.set_focus("distance", distance=m._parse_focus_distance("inf"))
        self.assertEqual(cap.metadata["LensPosition"], 0)

    def test_display_appropriate_units_and_af_lock_distance(self):
        for position, label in ((200, "5 mm"), (1/.075, "7.5 cm"), (.9704, "1.03 m"), (.01, "100 m")):
            self.assertEqual(m._distance_label(m._nominal_distance(position)), label)
        fake = FocusWBPicamera()
        cap = m.PicameraCapture(CAMERAS[1], factory=lambda _: fake)
        self.addCleanup(cap.release)
        cap.focus_state.update(mode="manual", verified=True, af_search_success=True)
        cap.metadata = {"LensPosition": .9704}
        with redirect_stdout(io.StringIO()) as out:
            cap.print_focus_result()
        self.assertIn("Autofocus completed successfully", out.getvalue())
        self.assertIn("1.03 m", out.getvalue())
        self.assertIn("0.9704 D", out.getvalue())
        self.assertIn("not optical sharpness", out.getvalue())

    def test_distance_metadata_and_roi_schema(self):
        fake = FocusWBPicamera()
        fake.camera_controls["LensPosition"] = (0, 15, 1)
        cap = m.PicameraCapture(CAMERAS[1], factory=lambda _: fake)
        self.addCleanup(cap.release)
        cap.configure(MODE, (32, 24), {}, af_mode="manual", focus_distance=m._parse_focus_distance("7.5cm"))
        cap.start()
        _, frame = cap.read()
        m._save_live_selection(selector, (4, 2, 8, 6), frame, self.out, force=False, metadata=cap.preview_record)
        af = json.loads((self.out / m.METADATA_FILENAME).read_text())["capture"]["af"]
        self.assertEqual(af["method"], "distance")
        self.assertEqual(af["requested_distance"]["input"], "7.5cm")
        self.assertEqual(af["requested_distance"]["unit"], "cm")
        self.assertAlmostEqual(af["requested_distance"]["metres"], .075)
        self.assertAlmostEqual(af["actual_nominal_distance"]["metres"], .075)
        self.assertTrue(af["verified"])
        self.assertFalse(af["optical_focus_verified"])
        self.assertEqual(m.roi_common.load_roi(self.out / "roi.json")["schema_version"], "1.0")

    def test_interactive_distance_and_raw_alias(self):
        cap = Mock()
        cap.af_supported = True
        cap.last_confirmed_focus = None
        cap.controls = {"LensPosition": (0, 15, 1)}
        with patch.object(sys.stdin, "isatty", return_value=True), \
             patch.object(m.cli_input, "input_choice", return_value="distance"), \
             patch.object(m.cli_input, "input_text", return_value="75mm"):
            m._interactive_settings(cap, ord("a"))
        self.assertEqual(cap.set_focus.call_args.args, ("distance",))
        self.assertAlmostEqual(cap.set_focus.call_args.kwargs["distance"]["lens_position"], 1/.075)
        for choice in ("raw", "value"):
            with patch.object(sys.stdin, "isatty", return_value=True), \
                 patch.object(m.cli_input, "input_choice", return_value=choice), \
                 patch.object(m.cli_input, "input_float", return_value=0):
                m._interactive_settings(cap, ord("a"))
            cap.set_focus.assert_called_with("value", 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
