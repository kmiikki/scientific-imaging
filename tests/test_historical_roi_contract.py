"""Verify migration of both historical coordinate conventions with actual SPi readers."""
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
CONVERTER = ROOT / "apps/roi/extraction/roi-ini2json.py"
sys.path.insert(0, str(ROOT / "apps/capture/usb"))
sys.path.insert(0, str(ROOT / "apps/capture/rpi/cam-imgcheck/source/apps/capture/rpi"))
from camera_shared.roi import bounds
from imgcheck.regions import Regions


class HistoricalROI(unittest.TestCase):
    def test_independent_ini_inputs_give_the_same_pixels(self):
        width, height, x, y, w, h = 53, 37, 22, 18, 31, 19
        self.assertEqual((x + w, y + h), (width, height))
        yy, xx = np.indices((height, width))
        frame = np.stack([xx, yy, xx + 3*yy], axis=-1)
        expected = frame[18:37, 22:53]
        spec = importlib.util.spec_from_file_location("spi_historical_focus", ROOT / "apps/calibration/focus/roi-sharpness-rpi.py")
        focus = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = focus
        spec.loader.exec_module(focus)
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for filename in ("roi.ini", "roixy.ini"):
                with self.subTest(filename=filename):
                    folder = work / filename.split(".")[0]
                    folder.mkdir()
                    src = folder / filename
                    if filename == "roixy.ini":
                        content = "width,53\nheight,37\nroi_x0,22\nroi_y0,18\nroi_w,31\nroi_h,19\n"
                    else:
                        legacy = dict(img_x0=100, img_x1=153, img_y0=200, img_y1=237,
                                      crop_x0=122, crop_x1=153, crop_y0=218, crop_y1=237)
                        content = "".join(f"original;{k};{v}\n" for k, v in legacy.items())
                    src.write_bytes(content.encode())
                    subprocess.run([sys.executable, "-B", str(CONVERTER), str(src)], capture_output=True, check=True)
                    out = folder / "roi.json"
                    data = json.loads(out.read_text())
                    self.assertEqual(src.read_bytes(), content.encode())
                    self.assertEqual(data["schema_version"], "1.0")
                    self.assertEqual(data["roi"]["absolute"]["x1"], 52)
                    self.assertEqual(data["roi"]["absolute"]["y1"], 36)
                    self.assertEqual(bounds(data, width, height), (x, y, w, h))
                    roi = Regions((width,height), file=out).active.xywh
                    self.assertEqual(roi, (x, y, w, h))
                    self.assertEqual(focus.roi_from_json(out, width, height)[0].rect(width, height),
                                     (x, y, x+w, y+h))
                    np.testing.assert_allclose([data["roi"]["relative"][key] for key in ("x0","y0","width","height")],
                                               [x/width, y/height, w/width, h/height], atol=1e-14)
                    ax, ay, aw, ah = roi
                    crop = frame[ay:ay+ah, ax:ax+aw]
                    np.testing.assert_array_equal(crop, expected)
                    for axis in (0, 1):
                        np.testing.assert_array_equal(crop.mean(axis=axis), expected.mean(axis=axis))

    def test_focus_geometry_migration_and_removed_cli(self):
        focus_path = ROOT / "apps/calibration/focus/roi-sharpness-rpi.py"
        spec = importlib.util.spec_from_file_location("focus_migrated_geometry", focus_path)
        focus = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = focus
        spec.loader.exec_module(focus)
        with tempfile.TemporaryDirectory() as folder:
            ini = Path(folder) / "roi.ini"
            values = dict(img_x0=0, img_x1=100, img_y0=0, img_y1=100,
                          crop_x0=11, crop_x1=31, crop_y0=13, crop_y1=35)
            ini.write_text("".join(f"original;{key};{value}\n" for key, value in values.items()))
            subprocess.run([sys.executable, "-B", str(CONVERTER), str(ini)], check=True, capture_output=True)
            output = ini.with_suffix(".json")
            self.assertEqual(focus.roi_from_json(output, 100, 100)[0].rect(100, 100), (11, 13, 31, 35))
            self.assertEqual(focus.roi_from_json(output, 150, 150, True)[0].rect(150, 150), (17, 20, 47, 53))
            self.assertEqual(focus.parse_roi("0.11,0.13,0.20,0.22").rect(150, 150), (16, 20, 46, 52))
            result = subprocess.run([sys.executable, "-B", str(focus_path), "--roi-ini", str(ini)],
                                    capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("unrecognized arguments: --roi-ini", result.stderr)

    def test_ambiguous_directory_skips_both_files_even_with_force(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            for name in ("roi.ini", "roixy.ini", "roi.json"):
                (work / name).write_text(name)
            result = subprocess.run([sys.executable, "-B", str(CONVERTER), "--force", folder],
                                    text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Two legacy ROIs", result.stderr)
            for file in work.iterdir():
                self.assertEqual(file.read_text(), file.name)


if __name__ == "__main__":
    unittest.main()
