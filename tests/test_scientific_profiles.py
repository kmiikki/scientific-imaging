"""Review regressions for profile formats and recorded frame associations."""
import csv
from decimal import Decimal
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
APPS = ROOT / "apps"
SHARED = ROOT / "shared/usb-tools/camera_tests_10"
sys.path.insert(0, str(SHARED))
from frame_times import read_frame_times
from rgbxy_profile import read_profile


class ScientificProfiles(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.work = Path(folder.name)

    def run_tool(self, name, *flags, success=True):
        script, = APPS.rglob(name + ".py")
        result = subprocess.run(
            [sys.executable, "-B", str(script), *map(str, flags)], cwd=self.work,
            env={**os.environ, "MPLBACKEND": "Agg"}, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        return result

    def test_profile_readers_reject_unknown_layouts(self):
        profile = self.work / "x-001.csv"
        invalid = (
            "0,30,20,10,20\n1,35,21,11,22\n",
            "x,B,G,R,BW\n0,30,20,10,20\n",
            "y,R,G,B,BW\n0,30,20,10,20\n",
            "x,R,G,B,BW\n0,NaN,20,10,20\n",
            "x,R,G,B,BW\n0,10,20,30,20\n2,10,20,30,20\n",
        )
        for content in invalid:
            profile.write_text(content)
            with self.subTest(content=content), self.assertRaises(ValueError):
                read_profile(profile)
        profile.write_text(invalid[0])
        for tool in ("rgbxy-peaks", "rgbxy-iratios"):
            self.assertIn("expected x/y", self.run_tool(tool, profile.name, success=False).stderr)
        (self.work / "x-002.csv").write_text("x,R,G,B,BW\n0,30,20,10,20\n")
        for tool in ("build_maps", "rgbxy-masd"):
            self.assertIn("expected x/y", self.run_tool(tool, success=False).stderr)

    def test_bw_subset_maps_and_grid_mismatch(self):
        one = self.work / "y-1.csv"
        two = self.work / "y-2.csv"
        one.write_text("y,BW\n0,23\n1,31\n")
        two.write_text("y,BW\n0,27\n1,37\n")
        self.run_tool("build_maps")
        np.testing.assert_array_equal(np.loadtxt(self.work / "mapsy/y-bwmaps.csv",
                                                 skiprows=1, delimiter=","),
                                      [[1, 23, 31], [2, 27, 37]])
        two.write_text("y,BW\n0,27\n")
        self.assertIn("coordinates must match", self.run_tool("build_maps", success=False).stderr)

    def test_uneven_times_preserve_frame_names_and_scientific_gray(self):
        for n, colour in enumerate(((250, 0, 255), (20, 45, 230), (30, 45, 231)), start=1):
            self.assertTrue(cv2.imwrite(str(self.work / f"{n:04d}.png"),
                                        np.full((12, 17, 3), colour, dtype=np.uint8)))
        source = self.work / "run-images.csv"
        source.write_text("filename,frame_received_s,status\n0001.png,0.147,OK\n"
                          ",,ACQUISITION_ERROR\n0002.png,0.552,OK\n0003.png,1.129000004,OK\n")
        self.run_tool("rgbmean", "--timestamps", source)
        with (self.work / "rgb/rgb.csv").open(newline="") as stream:
            means = list(csv.DictReader(stream))
        self.assertEqual([Decimal(row["time [s]"]) for row in means],
                         list(map(Decimal, ("0.147", "0.552", "1.129000004"))))
        arithmetic = (250 + 255) / 3
        self.assertAlmostEqual(float(means[0]["bw"]), arithmetic, places=9)
        self.assertNotAlmostEqual(float(means[0]["bw"]), 0.114 * 250 + 0.299 * 255)
        self.run_tool("rgbxy", "-s", "-no_image")
        self.run_tool("rgbxy-masd", "--input-dir", "rgbx", "--timestamps", source, "--dpi", "40")
        with (self.work / "rgbxy-masd/rgbx-mad-msd.csv").open(newline="") as stream:
            diffs = list(csv.DictReader(stream))
        self.assertEqual([Decimal(row["Time"]) for row in diffs], list(map(Decimal, ("0.552", "1.129000004"))))
        self.assertEqual([float(row["R_MAD"]) for row in diffs], [25, 1])
        self.assertEqual([float(row["B_MSD"]) for row in diffs], [52900, 100])
        (self.work / "0002.png").unlink()
        self.assertIn("missing images", self.run_tool("rgbmean", "--timestamps", source, success=False).stderr)
        (self.work / "0003.png").rename(self.work / "different.png")
        self.assertIn("missing timings", self.run_tool("rgbmean", "--timestamps", source, success=False).stderr)

    def test_video_timing_uses_source_ticks_and_rejects_bad_join(self):
        path = self.work / "video.csv"
        original = ("frame_file,time,source_pts,time_base\n"
                    "img/frame1.png,0.000000,45001,1/90000\n"
                    "img/frame2.png,0.033367,48004,1/90000\n")
        path.write_text(original)
        records = read_frame_times(path, ["frame1.png", "frame2.png"])
        self.assertAlmostEqual(float(records["frame2.png"]), 3003 / 90000, places=15)
        for modified in (original.replace("0.033367", "0.033333"),
                         original.replace("frame2.png", "frame1.png")):
            path.write_text(modified)
            with self.assertRaises(ValueError):
                read_frame_times(path, ["frame1.png", "frame2.png"])


if __name__ == "__main__":
    unittest.main()
