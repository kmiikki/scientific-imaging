#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "shared/usb-tools/camera_tests_10"))

import camera_usb


SPEC = importlib.util.spec_from_file_location("roi_camera_usb", HERE.parent / "apps" / "roi" / "editor" / "roi-camera-usb.py")
assert SPEC is not None and SPEC.loader is not None
roi_camera_usb = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(roi_camera_usb)


class ModeSelectionTests(unittest.TestCase):
    def test_ar0234_prefers_yuyv_when_both_formats_offer_30(self):
        modes = [
            {"pixel_format": "MJPG", "width": 1920, "height": 1200, "fps": [120.0, 30.0]},
            {"pixel_format": "YUYV", "width": 1920, "height": 1200, "fps": [80.0, 30.0]},
        ]
        selected = camera_usb.choose_capture_mode(modes, 1920, 1200)
        self.assertIsNotNone(selected)
        self.assertEqual(selected["pixel_format"], "YUYV")
        self.assertEqual(selected["selected_fps"], 30.0)

    def test_c920_prefers_mjpg_30_over_yuyv_5(self):
        modes = [
            {"pixel_format": "YUYV", "width": 1920, "height": 1080, "fps": [5.0]},
            {"pixel_format": "MJPG", "width": 1920, "height": 1080, "fps": [30.0, 24.0]},
        ]
        selected = camera_usb.choose_capture_mode(modes, 1920, 1080)
        self.assertEqual(selected["pixel_format"], "MJPG")
        self.assertEqual(selected["selected_fps"], 30.0)

    def test_equal_distance_fps_tie_uses_lower_fps(self):
        modes = [
            {"pixel_format": "MJPG", "width": 640, "height": 480, "fps": [40.0, 20.0]},
        ]
        selected = camera_usb.choose_capture_mode(modes, 640, 480, target_fps=30.0)
        self.assertEqual(selected["selected_fps"], 20.0)

    def test_largest_resolution_by_area(self):
        modes = [
            {"pixel_format": "MJPG", "width": 1920, "height": 1080, "fps": [30.0]},
            {"pixel_format": "YUYV", "width": 2304, "height": 1536, "fps": [2.0]},
        ]
        self.assertEqual(camera_usb.largest_discrete_resolution(modes), (2304, 1536))


class ResolutionPrecedenceTests(unittest.TestCase):
    def test_cli_resolution_wins(self):
        config = {"cameras": {"32e4:5234": {"resolution": {"width": 1920, "height": 1200}}}}
        modes = [{"pixel_format": "MJPG", "width": 1280, "height": 720, "fps": [30.0]}]
        resolution, source = roi_camera_usb._choose_resolution(
            (640, 480), config, "32e4:5234", modes
        )
        self.assertEqual(resolution, (640, 480))
        self.assertEqual(source, "command line")

    def test_config_resolution_wins_over_largest(self):
        config = {"cameras": {"32e4:5234": {"resolution": {"width": 1280, "height": 720}}}}
        modes = [
            {"pixel_format": "MJPG", "width": 1920, "height": 1200, "fps": [30.0]},
            {"pixel_format": "MJPG", "width": 1280, "height": 720, "fps": [30.0]},
        ]
        resolution, source = roi_camera_usb._choose_resolution(
            None, config, "32e4:5234", modes
        )
        self.assertEqual(resolution, (1280, 720))
        self.assertEqual(source, "effective usbcam config")

    def test_largest_used_without_cli_or_config(self):
        config = {"cameras": {}}
        modes = [
            {"pixel_format": "MJPG", "width": 1920, "height": 1080, "fps": [30.0]},
            {"pixel_format": "YUYV", "width": 2304, "height": 1536, "fps": [2.0]},
        ]
        resolution, source = roi_camera_usb._choose_resolution(None, config, "046d:082d", modes)
        self.assertEqual(resolution, (2304, 1536))
        self.assertEqual(source, "largest supported mode")


class ExposureStepTests(unittest.TestCase):
    def test_c920_range_filters_too_long_and_too_short_steps(self):
        control = {"min": 3, "max": 2047, "step": 1}
        steps = roi_camera_usb._filtered_exposure_steps(control)
        self.assertNotIn(250.0, steps)
        self.assertNotIn(0.25, steps)
        self.assertIn(100.0, steps)
        self.assertIn(0.5, steps)

    def test_uvc_exposure_conversion(self):
        control = {"min": 1, "max": 10000, "step": 1}
        self.assertEqual(camera_usb.exposure_ms_to_absolute(control, 20.0), 200)
        self.assertEqual(camera_usb.exposure_absolute_to_ms(200), 20.0)


class OutputTests(unittest.TestCase):
    def test_no_existing_outputs_needs_no_force(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertTrue(roi_camera_usb._overwrite_preflight(Path(temp), False))

    def test_format_number_hides_float_noise(self):
        self.assertEqual(roi_camera_usb._format_number(15.600000000000001), "15.6")
        self.assertEqual(roi_camera_usb._format_number(20.0), "20")

class ViewportZoomTests(unittest.TestCase):
    def test_1x_is_full_fov(self):
        self.assertEqual(
            roi_camera_usb._viewport_rect(1920, 1200, 1, (100.0, 100.0)),
            (0, 0, 1920, 1200),
        )

    def test_2x_center_crop(self):
        x0, y0, w, h = roi_camera_usb._viewport_rect(
            1920, 1200, 2, ((1920 - 1) / 2, (1200 - 1) / 2)
        )
        self.assertEqual((w, h), (960, 600))
        self.assertEqual((x0, y0), (480, 300))

    def test_4x_crop_clamps_at_top_left(self):
        self.assertEqual(
            roi_camera_usb._viewport_rect(1920, 1200, 4, (0.0, 0.0)),
            (0, 0, 480, 300),
        )

    def test_4x_crop_clamps_at_bottom_right(self):
        self.assertEqual(
            roi_camera_usb._viewport_rect(1920, 1200, 4, (1919.0, 1199.0)),
            (1440, 900, 480, 300),
        )

    def test_mouse_mapping_uses_viewport_coordinates(self):
        # A 960x600 source viewport displayed at 480x300 maps its center back
        # to approximately the center of that viewport in full-FOV pixels.
        source = roi_camera_usb._map_canvas_to_source(
            240,
            150,
            (0, 0, 480, 300),
            (480, 300, 960, 600),
        )
        self.assertIsNotNone(source)
        sx, sy = source
        self.assertAlmostEqual(sx, 960.5, delta=2.0)
        self.assertAlmostEqual(sy, 600.5, delta=2.0)

    def test_mouse_in_black_margin_is_ignored(self):
        self.assertIsNone(
            roi_camera_usb._map_canvas_to_source(
                5,
                5,
                (100, 50, 800, 500),
                (0, 0, 1920, 1200),
            )
        )


if __name__ == "__main__":
    unittest.main()
