"""Compare FFV1 video extraction, timing and three downstream analyses to source data."""
import csv
from decimal import Decimal
from fractions import Fraction
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import numpy as np
from PIL import Image


ROOT = Path(__file__).resolve().parents[1]
COLOUR = ROOT / "apps/analysis/color"
VID2PIC = ROOT / "apps/media/video-to-images/vid2pic.py"


def run(command, directory, data=None):
    result = subprocess.run(command, cwd=directory, input=data, capture_output=True,
                            env=dict(os.environ, MPLBACKEND="Agg", OPENBLAS_NUM_THREADS="1"))
    if result.returncode:
        raise RuntimeError(f"{command} failed: {result.stdout[-1200:]!r} {result.stderr[-1800:]!r}")
    return result.stdout


def read_pts(path):
    lines = path.read_text().splitlines()
    if lines[0] != "# timecode format v2":
        raise ValueError(f"Unknown PTS header in {path}")
    return [Decimal(v) / 1000 for v in lines[1:]]


def csv_rows(path):
    with path.open(newline="", encoding="utf-8") as stream:
        return list(csv.DictReader(stream))


def create_fixture(directory):
    # A frame ID and different gradients on each spatial axis expose swaps and transposition.
    t, y, x = np.indices((12, 24, 32))
    rgb = np.stack(((13*t + 5*x + y) % 256, (7*t + x + 9*y) % 256,
                    (3*t + 2*x + 3*y + 73) % 256), axis=-1).astype(np.uint8)
    path = directory / "fixture.mkv"
    run(["ffmpeg", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
         "-video_size", "32x24", "-framerate", "8", "-i", "pipe:0",
         "-vf", "settb=1/1000,setpts=PTS+4*floor(N/4)+500", "-enc_time_base", "1/1000",
         "-fps_mode", "passthrough", "-c:v", "ffv1", "-pix_fmt", "bgr0", str(path)], directory, rgb.tobytes())
    return path, rgb


class VideoAnalysisTest(unittest.TestCase):
    def check_video(self, video, directory, expected_rgb=None):
        """Return observed maximum errors for an FFV1 MKV in a fresh output directory."""
        info = json.loads(run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                               "-show_entries", "stream=width,height,codec_name,pix_fmt,time_base:"
                               "packet=pts,pts_time", "-of", "json", str(video)], directory))
        stream = info["streams"][0]
        self.assertEqual(stream["codec_name"], "ffv1")
        h, w = stream["height"], stream["width"]
        pts = [Decimal(row["pts_time"]) for row in info["packets"]]
        ticks = [row["pts"] for row in info["packets"]]
        self.assertTrue(all(a < b for a, b in zip(pts, pts[1:])))
        raw = run(["ffmpeg", "-v", "error", "-i", str(video), "-map", "0:v:0",
                   "-fps_mode", "passthrough", "-threads:v", "1", "-pix_fmt", "rgb24",
                   "-f", "rawvideo", "pipe:1"], directory)
        reference = np.frombuffer(raw, dtype=np.uint8).reshape((len(pts), h, w, 3))
        if expected_rgb is not None:
            np.testing.assert_array_equal(reference, expected_rgb)
        run([sys.executable, VID2PIC, "-a", "-png", str(video)], directory)
        names = [f"frame{i:0{len(str(len(pts)))}d}.png" for i in range(1, len(pts)+1)]
        images = directory / "img"
        self.assertEqual([p.name for p in sorted(images.glob("*.png"))], names)
        for name, frame in zip(names, reference):
            with Image.open(images / name) as image:
                self.assertEqual(image.mode, "RGB")
                np.testing.assert_array_equal(np.asarray(image), frame)
        self.assertEqual(read_pts(directory / f"{video.stem}.pts"), pts)
        timing = csv_rows(directory / f"{video.stem}.csv")
        self.assertEqual(list(timing[0]), ["ts_iso", "timestamp", "time", "cycle", "delta_s",
                                          "frame_file", "source_pts", "time_base"])
        self.assertEqual([r["frame_file"] for r in timing], [f"img/{name}" for name in names])
        self.assertEqual([int(r["source_pts"]) for r in timing], ticks)
        self.assertEqual({r["time_base"] for r in timing}, {stream["time_base"]})
        self.assertEqual([int(r["cycle"]) for r in timing], list(range(1, len(pts)+1)))
        self.assertEqual([Decimal(r["time"]) for r in timing], [t-pts[0] for t in pts])
        self.assertEqual(timing[0]["delta_s"], "")
        self.assertEqual([Decimal(r["delta_s"]) for r in timing[1:]],
                         [b-a for a, b in zip(pts, pts[1:])])
        run([sys.executable, COLOUR / "rgbmean.py"], images)
        run([sys.executable, COLOUR / "rgbxy.py", "-s", "-no_image"], images)
        run([sys.executable, COLOUR / "mgiprofile.py", images, "--output-dir", "mgi"], directory)
        means = csv_rows(images / "rgb/rgb.csv")
        self.assertEqual([r["picture_name"] for r in means], names)
        self.assertEqual([int(r["number"]) for r in means], list(range(1, len(pts)+1)))
        mapping = csv_rows(directory / "mgi/frames.csv")
        self.assertEqual([r["picture_name"] for r in mapping], names)
        columns = [f"t{i}" for i in range(1, len(pts)+1)]
        self.assertEqual([r["column"] for r in mapping], columns)
        mgi_csv = directory / "mgi/mgi.csv"
        with mgi_csv.open() as f:
            self.assertEqual(next(csv.reader(f)), columns)
        matrix = np.loadtxt(mgi_csv, delimiter=",", skiprows=1, ndmin=2)
        self.assertEqual(matrix.shape, (w, len(pts)))
        maxima = {"rgbmean": 0., "rgbxy": 0., "mgiprofile": 0.}
        for i, (name, frame) in enumerate(zip(names, reference)):
            sums = frame.sum(axis=(0, 1), dtype=np.uint64)
            global_values = [*list(sums/(w*h)), sums.sum()/(3*w*h)]
            values = [float(means[i][k]) for k in ("red", "green", "blue", "bw")]
            error = np.max(np.abs(np.subtract(global_values, values)))
            maxima["rgbmean"] = max(maxima["rgbmean"], float(error))
            for axis, dimension, scale in [(0, "x", h), (1, "y", w)]:
                sums = frame.sum(axis=axis, dtype=np.uint64)
                bw = sums.sum(axis=1) / (3*scale)
                csv_path = images / f"rgb{dimension}" / f"{dimension}-{Path(name).stem}.csv"
                with csv_path.open() as f:
                    self.assertEqual(next(csv.reader(f)), [dimension, "R", "G", "B", "BW"])
                profile = np.loadtxt(csv_path, skiprows=1, delimiter=",", ndmin=2)
                np.testing.assert_array_equal(profile[:, 0], np.arange(len(bw)))
                error = np.max(np.abs(profile[:, 1:] - np.column_stack((sums/scale, bw))))
                maxima["rgbxy"] = max(maxima["rgbxy"], float(error))
                if axis == 0:
                    error = np.max(np.abs(matrix[:, i] - bw/255))
                    maxima["mgiprofile"] = max(maxima["mgiprofile"], float(error))
        self.assertLessEqual(maxima["rgbmean"], 1.1e-10)  # two ten-decimal rounding operations
        self.assertLessEqual(maxima["rgbxy"], .000500000001)  # three-decimal CSV
        self.assertLessEqual(maxima["mgiprofile"], 1e-12)
        return dict(frames=len(pts), width=w, height=h, pix_fmt=stream["pix_fmt"],
                    first_pts_s=str(pts[0]), last_pts_s=str(pts[-1]),
                    max_pixel_error=0, max_pts_error_us=0, max_analysis_errors=maxima)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools required")
    def test_ffv1_png_to_analysis(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            video, rgb = create_fixture(work)
            results = self.check_video(video, work, rgb)
            self.assertEqual(Decimal(results["first_pts_s"]), Decimal("0.500"))
            self.assertEqual(Decimal(results["last_pts_s"]), Decimal("1.883"))
            self.assertEqual(read_pts(work / "fixture.pts"),
                             [Decimal(500+i*125 + 4*(i//4))/1000 for i in range(12)])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools required")
    def test_default_and_pts_only_preserve_rational_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            video = work / "precise.nut"
            run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=32x24:rate=8",
                 "-frames:v", "12", "-vf", "settb=1/90000,setpts=45001+N*11250+floor(N/4)*5",
                 "-enc_time_base", "1/90000", "-fps_mode", "passthrough",
                 "-c:v", "ffv1", "-pix_fmt", "bgr0", str(video)], work)
            source = [45001 + 11250*i + 5*(i//4) for i in range(12)]
            for mode in ("default", "pts-only"):
                with self.subTest(mode=mode):
                    directory = work / mode
                    directory.mkdir()
                    options = ["-png"] if mode == "default" else ["-p"]
                    run([sys.executable, VID2PIC, *options, video], directory)
                    rows = csv_rows(directory / "precise.csv")
                    self.assertEqual([int(r["source_pts"]) for r in rows], source)
                    self.assertEqual({r["time_base"] for r in rows}, {"1/90000"})
                    self.assertEqual([int(r["cycle"]) for r in rows], list(range(1, 13)))
                    with (directory / "precise.pts").open() as f:
                        self.assertEqual(f.readline().strip(), "# timecode format v2")
                        timestamps = [Fraction(line.strip()) / 1000 for line in f]
                    self.assertEqual(len(timestamps), len(source))
                    for i, (t, row) in enumerate(zip(timestamps, rows)):
                        # The v2 decimal is a repeating fraction; recover the exact input tick.
                        self.assertLess(abs(t - Fraction(source[i], 90000)), Fraction(1, 10**45))
                        self.assertEqual(round(t * 90000), source[i])
                        expected_s = Fraction(source[i]-source[0], 90000)
                        self.assertLessEqual(abs(Fraction(row["time"])-expected_s), Fraction(1, 2000000))
                        if mode == "default":
                            self.assertEqual(row["frame_file"], f"img/frame{i+1:02d}.png")
                            self.assertTrue((directory / row["frame_file"]).is_file())
                        else:
                            self.assertEqual(row["frame_file"], "")
                    self.assertEqual((directory / "img").exists(), mode == "default")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools required")
    def test_original_pts_required(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            video = work / "no-timestamps.m2v"
            run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=32x24:rate=25",
                 "-frames:v", "5", "-c:v", "mpeg2video", str(video)], work)
            result = subprocess.run([sys.executable, VID2PIC, "-p", video], cwd=work, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b"frame 1: missing original integer PTS", result.stderr)
            self.assertFalse(video.with_suffix(".pts").exists())
            self.assertFalse(video.with_suffix(".csv").exists())


if __name__ == "__main__":
    unittest.main()
