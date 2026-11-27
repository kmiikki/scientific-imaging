"""Offline regression for the historical RATCV image/profile tools."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import cv2
import numpy as np

SOURCE = Path(__file__).resolve().parents[1] / "apps/analysis/color"


class HistoricalRATCV(unittest.TestCase):
    def test_wide_layout_keeps_profiles_and_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            outputs = []
            for mode in ([], ["-wide"]):
                root = Path(tmp) / ("wide" if mode else "default")
                root.mkdir()
                x = np.arange(100)
                values = np.column_stack((x, x + 40, x + 30, x + 10, x + 80 / 3))
                np.savetxt(root / "x-frame.csv", values, header="x,R,G,B,BW", comments="",
                           fmt=["%d", "%.10f", "%.10f", "%.10f", "%.10f"], delimiter=",")
                im = np.full((60, 100, 3), (30, 80, 140), dtype=np.uint8)
                self.assertTrue(cv2.imwrite(str(root / "frame.png"), im))
                for script, args in [(SOURCE / "rgbxy-iratios.py", ["x-frame.csv"]),
                                     (SOURCE.parent / "image/testlines.py", ["frame.png", "-r", "-g", "-dec"])]:
                    subprocess.run([sys.executable, "-B", str(script), *args, *mode],
                                   cwd=root, check=True, capture_output=True)
                outputs.append(root)
            default, wide = outputs
            for file in ("rgb-x-frame/rgbratios.csv", "frame/lines-frame.csv", "frame/diff-RGB-frame.csv"):
                self.assertEqual((default / file).read_bytes(), (wide / file).read_bytes())
            for file in ("rgb-x-frame/1_RGB.png", "frame/diff-RGB-frame.png", "frame/diff-BW-frame.png"):
                hd, wd = cv2.imread(str(default / file)).shape[:2]
                hw, ww = cv2.imread(str(wide / file)).shape[:2]
                self.assertGreater(ww / hw, 1.4 * wd / hd)
            np.testing.assert_array_equal(cv2.imread(str(default / "frame/frame.png")),
                                          cv2.imread(str(wide / "frame/frame.png")))
            self.assertIn("-wide", (wide / "frame/frame.log").read_text())


if __name__ == "__main__":
    unittest.main()
