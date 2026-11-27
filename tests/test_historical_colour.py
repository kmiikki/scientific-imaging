"""Regression checks for the file-based colour commands, without camera hardware."""
import csv
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np

TOOLS = Path(__file__).resolve().parents[1] / "apps/analysis/color"
sys.path.insert(0, str(TOOLS))
import grayness


class HistoricalColour(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "data").mkdir()
        y, x = np.indices((11, 17))
        self.bgr = np.stack(((17 * x + y) % 256, (x + 2 * y) % 140,
                             (250 - 3 * x + y) % 256), axis=2).astype(np.uint8)

    def run_tool(self, name, *args, success=True):
        result = subprocess.run([sys.executable, "-B", str(TOOLS / name), *map(str, args)],
                                cwd=self.root / "data", capture_output=True, text=True,
                                env=dict(os.environ, MPLBACKEND="Agg", MPLCONFIGDIR=str(self.root / "mpl")))
        if success:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0)
        return result

    def test_channel_reconstructions(self):
        data = self.root / "data"
        cv2.imwrite(str(data / "0001.png"), self.bgr)
        self.run_tool("rgbsplit.py")
        for idx, prefix in enumerate(("B-", "G-", "R-")):
            expected = np.zeros_like(self.bgr)
            expected[:, :, idx] = self.bgr[:, :, idx]
            np.testing.assert_array_equal(cv2.imread(str(data / (prefix + "0001.png"))), expected)
        np.testing.assert_array_equal(cv2.imread(str(data / "BW-0001.png"), -1),
                                      cv2.cvtColor(self.bgr, cv2.COLOR_BGR2GRAY))
        self.run_tool("rgbsplit.py")
        self.assertFalse((data / "R-R-0001.png").exists())
        self.run_tool("rgbcombine.py")
        np.testing.assert_array_equal(cv2.imread(str(data / "img/0001.png")), self.bgr)

        deep = (self.bgr.astype(np.uint16) * 257 + 7).astype(np.uint16)
        cv2.imwrite(str(data / "0002.png"), deep)
        self.run_tool("bw-rgbsplit.py")
        self.run_tool("bw-rgbcombine.py")
        np.testing.assert_array_equal(cv2.imread(str(data / "img/0002.png"), -1), deep)
        (data / "BWG-0002.png").unlink()
        self.run_tool("bw-rgbcombine.py")
        expected = deep.copy()
        expected[:, :, 1] = 0
        np.testing.assert_array_equal(cv2.imread(str(data / "img/0002.png"), -1), expected)
        cv2.imwrite(str(data / "BWG-0002.png"), deep[:-1, :, 1])
        self.run_tool("bw-rgbcombine.py", success=False)

    def test_grayness_histogram_labels_and_score(self):
        counts = grayness.distributions(self.bgr)
        expect = [np.bincount(self.bgr[:, :, i].ravel(), minlength=256) for i in (2, 1, 0)]
        np.testing.assert_array_equal(counts, expect)
        diffs, score = grayness.measure(counts)
        d = np.abs(np.array(expect)[[0, 0, 1]] - np.array(expect)[[1, 2, 2]])
        np.testing.assert_array_equal(diffs, d)
        self.assertAlmostEqual(float(score), float((d ** 2).mean()), places=6)
        charts = []

        def capture(figure, target, **kwargs):
            charts.append([(line.get_label(), line.get_ydata().copy()) for line in figure.axes[0].lines])

        with patch("matplotlib.figure.Figure.savefig", new=capture):
            grayness.plot_series(counts, diffs, "fixture", self.root)
        self.assertEqual([label for label, _ in charts[0]], ["Red", "Green", "Blue"])
        np.testing.assert_array_equal([v for _, v in charts[0]], expect)
        np.testing.assert_array_equal([v for _, v in charts[1]][:3], d)
        np.testing.assert_allclose(charts[1][-1][1], d.mean(axis=0))
        neutral = np.full((9, 7, 3), 129, dtype=np.uint8)
        cv2.imwrite(str(self.root / "data/neutral.png"), neutral)
        result = self.run_tool("grayness.py", "neutral.png")
        self.assertIn("MSE: 0.0", result.stdout)
        self.assertIn("RGB histogram distributions are consistent with grayness.", result.stdout)
        self.assertEqual(len(list((self.root / "data").glob("rgb-*hist-*.png"))), 2)

    def test_equal_histograms_can_have_no_gray_pixels(self):
        image = np.array([[[0, 17, 251], [17, 251, 0], [251, 0, 17]]], dtype=np.uint8)
        self.assertTrue(np.all(np.ptp(image, axis=2) > 0))
        cv2.imwrite(str(self.root / "data/permuted.png"), image)
        result = self.run_tool("grayness.py", "permuted.png")
        self.assertIn("MSE: 0.0", result.stdout)
        self.assertIn("RGB histogram distributions are consistent with grayness.", result.stdout)
        self.assertNotIn("Perfectly Gray", result.stdout)

    def test_historical_luminance_histogram_is_explicit_exception(self):
        values = np.array([[[250, 0, 255], [0, 255, 9], [21, 52, 63]]], dtype=np.uint8)
        cv2.imwrite(str(self.root / "data/asymmetric.png"), values)
        self.run_tool("rgb-histograms.py")
        counts = np.loadtxt(self.root / "data/rgb/data-asymmetric-png.csv", delimiter=",", dtype=int)
        luma = cv2.cvtColor(values, cv2.COLOR_BGR2GRAY)
        expected = np.bincount(luma.ravel(), minlength=256)
        np.testing.assert_array_equal(counts[:, 0], expected)
        for i, channel in enumerate((2, 1, 0), start=1):
            np.testing.assert_array_equal(counts[:, i], np.bincount(values[:, :, channel].ravel(), minlength=256))
        self.assertFalse(np.array_equal(np.rint(values.astype(float).mean(axis=2)), luma))

    def test_numbered_frame_selection(self):
        data = self.root / "data"
        for n, im in [("0002.png", self.bgr), ("0001.png", self.bgr[::-1]),
                      ("paper.png", self.bgr), ("17x.png", self.bgr)]:
            cv2.imwrite(str(data / n), im)
        self.run_tool("rgbmean.py", "-s", "0", "-i", "30", "-u", "s", "--numbered-frames")
        with (data / "rgb/rgb.csv").open(newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual([r["picture_name"] for r in rows], ["0001.png", "0002.png"])
        self.assertEqual([float(r["time [s]"]) for r in rows], [0, 30])
        np.testing.assert_allclose([float(rows[0][c]) for c in ("blue", "green", "red")],
                                   self.bgr.mean(axis=(0, 1)), atol=1e-10)
        self.run_tool("rgbmean.py", "-s", "0", "-i", "30", "-u", "s")
        with (data / "rgb/rgb.csv").open(newline="") as stream:
            self.assertEqual(len(list(csv.DictReader(stream))), 4)


if __name__ == "__main__":
    unittest.main()
