#!/usr/bin/env python3
"""Run the unchanged, relocated ROI tests with their original adjacent-file layout.

The repository's older tests expect their application beside the test file.
Only a temporary test directory is populated; production files are untouched.
"""
import importlib.util
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SHARED = ROOT / "shared/usb-tools/camera_tests_10"
sys.path.insert(0, str(SHARED))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def main():
    import camera_rpi
    import camera_usb
    import cv2
    with tempfile.TemporaryDirectory(prefix="roi-original-tests-") as temp:
        stage = Path(temp)
        for name in ("roi-camera-usb.py", "roi-select.py"):
            shutil.copy2(ROOT / "apps/roi/editor" / name, stage / name)
        suite = unittest.TestSuite()
        for name in ("test_roi_camera_usb.py", "test_roi_select.py", "test_camera_v6.py"):
            shutil.copy2(ROOT / "tests" / name, stage / name)
            module = load("original_" + Path(name).stem, stage / name)
            if name == "test_camera_v6.py":
                suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(module.ROIParityTests))
            else:
                suite.addTests(unittest.defaultTestLoader.loadTestsFromModule(module))
        with patch.object(camera_rpi, "discover_cameras", side_effect=AssertionError("No hardware")), \
             patch.object(camera_usb, "discover_cameras", side_effect=AssertionError("No hardware")), \
             patch.object(cv2, "VideoCapture", side_effect=AssertionError("No hardware")):
            result = unittest.TextTestRunner(verbosity=2).run(suite)
        return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
