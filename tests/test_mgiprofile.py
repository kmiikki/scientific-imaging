"""Portable numerical regression for the standalone Python port of mgiprofile 1.0."""
import importlib.util
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

import cv2
import numpy as np


ROOT = Path(__file__).resolve().parents[1]
PROGRAM = ROOT / "apps/analysis/color/mgiprofile.py"
SPEC = importlib.util.spec_from_file_location("mgiprofile", PROGRAM)
mgi = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mgi)


class TestMgiProfile(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.frames = self.directory / "frames"
        self.frames.mkdir()
        y, x = np.indices((3, 5))
        self.rgb = np.stack((7 + 9*x + y, 40 + 2*y, 200 - 3*x - y), axis=-1)
        for i in (2, 1):
            image = (self.rgb + i).astype(np.uint8)
            cv2.imencode(".png", image[:, :, ::-1])[1].tofile(self.frames / f"{i:04}.png")

    def test_order_geometry_and_scale(self):
        matrix = mgi.mgi_from_dir(self.frames)
        expected = np.column_stack([(self.rgb + i).mean(axis=(0, 2)) / 255 for i in (1, 2)])
        np.testing.assert_allclose(matrix, expected, rtol=0, atol=1e-15)
        np.testing.assert_allclose(mgi.scale_image(mgi.scale_image(matrix), to=1), expected)

    def test_16_bit_gray_and_unequal_widths(self):
        source = np.array([[0, 257, 65535], [13, 258, 20000]], dtype=np.uint16)
        path = self.frames / "0003.png"
        cv2.imencode(".png", source)[1].tofile(path)
        np.testing.assert_array_equal(mgi.read_png_matrix(path), source / 65535)
        with self.assertRaisesRegex(ValueError, "same width"):
            mgi.mgi_from_dir(self.frames)

    def test_csv_shapes_and_previous_results(self):
        out = self.directory / "results"
        command = [sys.executable, str(PROGRAM), str(self.frames), "--output-dir", str(out)]
        subprocess.run(command, check=True)
        text = (out / "mgi.csv").read_bytes()
        self.assertEqual(text.splitlines()[0], b"t1,t2")
        self.assertEqual(np.loadtxt(out / "mgi.csv", delimiter=",", skiprows=1).shape, (5, 2))
        self.assertNotEqual(subprocess.run(command, capture_output=True).returncode, 0)
        self.assertEqual(text, (out / "mgi.csv").read_bytes())

    def test_original_r_when_available(self):
        r = shutil.which("Rscript")
        if not r or subprocess.run([r, "--vanilla", "-e",
                                   'quit(status=as.integer(!requireNamespace("png", quietly=TRUE)))']).returncode:
            self.skipTest("Optional reference comparison requires Rscript and the R png package")
        with tarfile.open(ROOT / "reference/mgiprofile/mgiprofile_1.0.tar.gz") as archive:
            for name in ("mgi_from_dir", "mgi_profile", "read_png_matrix"):
                member = archive.extractfile(f"mgiprofile/R/{name}.R")
                (self.directory / f"{name}.R").write_bytes(member.read())
        reference = self.directory / "reference.csv"
        expression = ('for (p in list.files(pattern="[.]R$")) source(p); '
                      'options(digits=17); write.csv(mgi_from_dir("frames"), "reference.csv", row.names=FALSE)')
        subprocess.run([r, "--vanilla", "-e", expression], cwd=self.directory, check=True)
        np.testing.assert_allclose(mgi.mgi_from_dir(self.frames),
                                   np.loadtxt(reference, skiprows=1, delimiter=","), rtol=0, atol=1e-14)


if __name__ == "__main__":
    unittest.main()
