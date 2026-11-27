"""Scientific and time-axis regressions for the preserved file-based measurement commands."""
import csv
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np
from scipy import stats
from scipy.spatial.distance import pdist

APPS = Path(__file__).resolve().parents[1] / "apps"


class Measurements(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)

    def invoke(self, tool, *args):
        entry, = APPS.rglob(tool + ".py")
        result = subprocess.run(
            [sys.executable, "-B", str(entry), *args], cwd=self.work, text=True,
            capture_output=True, env={**os.environ, "MPLBACKEND": "Agg"}, timeout=90)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def test_paired_awb_and_euclidean_distribution(self):
        i = np.arange(1, 15)
        series = []
        for j in (0, 1):
            samples = np.column_stack((1+i/10+np.sin(i+j)*.11, 2-i/30+np.cos(i*2+j)*.07))
            series.append(samples)
            np.savetxt(self.work / f"awbgains-20261127-{j}-trials.csv", samples,
                       delimiter=",", header="rgain_opt,bgain_opt", comments="")
        text = self.invoke("awbgains-hypom", "--paired", "--coordinates")
        pvals = stats.ttest_rel(*series, axis=0).pvalue
        self.assertEqual(text.split("Coordinate decision (either p < 0.05): ")[1].strip(),
                         "reject" if min(pvals) < .05 else "fail to reject")
        output = self.invoke("awbgains-ksanalysis")
        numerical = dict(line.split("= ") for line in output.splitlines() if line.startswith(("D= ", "p= ")))
        self.assertIn("sharing observations are dependent", output)
        expected = stats.ks_2samp(pdist(series[0]), pdist(series[1]))
        self.assertAlmostEqual(float(numerical["D"]), expected.statistic)
        self.assertAlmostEqual(float(numerical["p"]), expected.pvalue)

    def test_awb_pairing_and_usb_temperature_rejection(self):
        for name, content in (
            ("a.csv", "trial,rgain_opt,bgain_opt\n1,1.1,1.2\n2,1.2,1.3\n"),
            ("b.csv", "trial,rgain_opt,bgain_opt\n2,1.1,1.2\n1,1.3,1.4\n"),
            ("awbcal-usb.csv", "trial,optimal_CT_K\n1,3000\n2,3500\n"),
        ):
            (self.work / name).write_text(content)
        for tool, options, phrase in (
            ("awbgains-hypom", ["a.csv", "b.csv"], "--paired is required"),
            ("awbgains-hypom", ["--paired", "a.csv", "b.csv"], "matching trial identifier"),
            ("awbgains-plotter", ["awbcal-usb.csv"], "USB temperature is a different control"),
        ):
            entry, = APPS.rglob(tool + ".py")
            run = subprocess.run([sys.executable, "-B", str(entry), *options],
                                 cwd=self.work, text=True, capture_output=True, timeout=30)
            self.assertNotEqual(run.returncode, 0)
            self.assertIn(phrase, run.stderr)

    def test_synthetic_fibre(self):
        for index in (1, 2):
            image = np.full((150, 320, 3), 10, np.uint8)
            cv2.line(image, (20, 45+index), (295, 83+index), (240, 240, 240), 7)
            self.assertTrue(cv2.imwrite(str(self.work / f"frame{index:04}.png"), image))
        self.invoke("fiberangle")
        file, = self.work.glob("*-results/data.csv")
        with file.open(encoding="utf-8") as stream:
            rows = list(csv.reader(stream))[1:]
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertAlmostEqual(float(row[-1]), -np.degrees(np.arctan2(38, 275)), delta=.03)


if __name__ == "__main__":
    unittest.main()
