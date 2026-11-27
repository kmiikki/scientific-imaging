#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
from pathlib import Path
import unittest
import sys

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("roi_select", HERE.parent / "apps" / "roi" / "editor" / "roi-select.py")
assert SPEC is not None and SPEC.loader is not None
roi_select = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = roi_select
SPEC.loader.exec_module(roi_select)


class InitialWindowSizeTests(unittest.TestCase):
    def test_4_3_image_on_1024x768_screen_uses_80_percent(self):
        self.assertEqual(
            roi_select._initial_window_size(
                1920, 1440, screen_width=1024, screen_height=768
            ),
            (819, 614),
        )

    def test_16_10_image_on_full_hd_screen_is_aspect_fit(self):
        width, height = roi_select._initial_window_size(
            1920, 1200, screen_width=1920, screen_height=1080
        )
        self.assertEqual((width, height), (1382, 864))

    def test_small_native_image_is_not_upscaled(self):
        self.assertEqual(
            roi_select._initial_window_size(
                640, 480, screen_width=1920, screen_height=1080
            ),
            (640, 480),
        )


if __name__ == "__main__":
    unittest.main()
