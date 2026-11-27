#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
build_maps.py — Aggregate x/y profile CSVs into map CSVs and PNG images.

First stage tool for turning per-image x- or y-direction profile CSVs
(columns: X|Y, R, G, B, BW — case-insensitive) into 2D "maps"
(one row per image/file, one column per coordinate position) and
rendering those maps as images.

The selected files must share an exact coordinate grid and one supported
channel layout. X and Y profiles belong in separate inputs. Unknown or
headerless files cause an error; --pattern can select a subset of the folder.
The trailing frame number is unique. The output CSV header is N,0,1,...,n.
Map images have one row per frame and one column per source coordinate.
- Optional normalization (--normalize): scale each produced map image channel(s) across its own
  data to [0,255]. If not set, values are clipped to [0,255] without scaling.
  When normalization is enabled:
    * rmap: black → red    (i.e., [B,G,R] = [0,0,V])
    * gmap: black → green  ([0,V,0])
    * bmap: black → blue   ([V,0,0])
    * bwmap: black → white ([V,V,V])
    * rgbmap: normalize each R,G,B channel independently to [0,255]
- Optional heatmaps (--heatmap): produce additional '*hmap.png' images.
  Choices:
    * wyrb : White → Yellow → Red → Black (custom LUT)
    * bwr  : Blue → White → Red (OpenCV COLORMAP_BWR)
  Heatmap filenames are derived by inserting 'h' before 'map', e.g., y-rgbmap.png → y-rgbhmap.png.
  For RGB→heatmap, we first convert the RGB map to a luminance-like grayscale and apply the LUT.

Dependencies:
  - Python 3.9+ recommended
  - numpy, pandas, opencv-python

Usage examples:
  # Process current directory, auto-detect orientation, default behavior (no normalization, no heatmaps)
  python build_maps.py

  # Process a specific folder, normalize channels, and output wyrb heatmaps too
  python build_maps.py --input-dir /path/to/csvs --normalize --heatmap wyrb

  # Require X orientation
  python build_maps.py --force-orientation x
"""

from __future__ import annotations

if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--version"]:
        print("build_maps.py 1.0.0")
        raise SystemExit(0)

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "shared/usb-tools/camera_tests_10"))
from rgbxy_profile import read_profile

from typing import Dict, Iterable, List, Literal, Optional, Tuple

import numpy as np
import pandas as pd
import cv2


CoordName = Literal["x", "y"]
HeatmapName = Literal["none", "wyrb", "bwr"]


@dataclass
class MapSpec:
    """Holds aggregate info for a single channel map."""

    channel: str              # 'R','G','B','BW'
    header_n: int             # n (max coordinate) from the FIRST CSV
    rows: List[Tuple[int, np.ndarray]]  # list of (N, values[0..n])




def find_csvs(input_dir: Path, pattern: str = "*.csv") -> List[Path]:
    files = sorted(input_dir.glob(pattern))
    return [p for p in files if p.is_file()]


def extract_number(path: Path) -> Optional[int]:
    """
    Extract trailing integer N from '*N.csv' (N can have leading zeros).
    Returns int(N) or None if not found.
    """
    m = re.search(r"(\d+)(?=\.csv$)", path.name, flags=re.IGNORECASE)
    if not m:
        return None
    try:
        return int(m.group(1))
    except ValueError:
        return None


def build_custom_wyrb_lut() -> np.ndarray:
    """
    Build 256x1 CV_8UC3 LUT: White → Yellow → Red → Black
    Segments:
        0..85:   White(255,255,255) → Yellow(0,255,255) in BGR
        86..170: Yellow(0,255,255) → Red(0,0,255)
        171..255: Red(0,0,255) → Black(0,0,0)
    """
    lut = np.zeros((256, 1, 3), dtype=np.uint8)
    # White→Yellow (B:255→0, G:255→255, R:255→255)
    for i in range(86):
        t = i / 85.0
        b = int(round(255 * (1 - t)))
        g = 255
        r = 255
        lut[i, 0] = (b, g, r)

    # Yellow→Red (B:0→0, G:255→0, R:255→255)
    for i in range(86, 171):
        t = (i - 86) / 85.0
        b = 0
        g = int(round(255 * (1 - t)))
        r = 255
        lut[i, 0] = (b, g, r)

    # Red→Black (B:0→0, G:0→0, R:255→0)
    for i in range(171, 256):
        t = (i - 171) / 85.0
        b = 0
        g = 0
        r = int(round(255 * (1 - t)))
        lut[i, 0] = (b, g, r)

    return lut


def to_uint8_image(arr: np.ndarray, normalize: bool) -> np.ndarray:
    """
    Convert a float64 2D array to uint8.
    If normalize=True: scale min..max -> 0..255 (per-array).
    Else: clip to 0..255.
    """
    a = arr.astype(np.float64)
    if normalize:
        mn = np.nanmin(a)
        mx = np.nanmax(a)
        if np.isfinite(mn) and np.isfinite(mx) and mx > mn:
            a = (a - mn) / (mx - mn) * 255.0
        else:
            a = np.zeros_like(a)
    return np.clip(np.rint(a), 0, 255).astype(np.uint8)


def rgb_from_channels(r: np.ndarray, g: np.ndarray, b: np.ndarray, normalize: bool) -> np.ndarray:
    """
    Stack R, G, B maps into a BGR uint8 image for OpenCV.
    If normalize=True, normalize each channel independently to [0,255].
    Shapes must match.
    """
    if normalize:
        r8 = to_uint8_image(r, True)
        g8 = to_uint8_image(g, True)
        b8 = to_uint8_image(b, True)
    else:
        r8 = to_uint8_image(r, False)
        g8 = to_uint8_image(g, False)
        b8 = to_uint8_image(b, False)
    bgr = np.dstack([b8, g8, r8])
    return bgr


def luminance_from_bgr(img_bgr: np.ndarray) -> np.ndarray:
    """Compute simple luminance-like grayscale from a BGR image."""
    b = img_bgr[..., 0].astype(np.float64)
    g = img_bgr[..., 1].astype(np.float64)
    r = img_bgr[..., 2].astype(np.float64)
    y = 0.0722 * b + 0.7152 * g + 0.2126 * r
    return np.clip(np.rint(y), 0, 255).astype(np.uint8)


def apply_heatmap(img_bgr: np.ndarray, heatmap: HeatmapName) -> np.ndarray:
    """Apply a heatmap to a BGR image by first converting to grayscale intensity."""
    if heatmap == "none":
        return img_bgr
    gray = luminance_from_bgr(img_bgr)
    if heatmap == "bwr":
        return cv2.applyColorMap(gray, cv2.COLORMAP_BWR)
    if heatmap == "wyrb":
        lut = build_custom_wyrb_lut()
        return cv2.LUT(cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR), lut)
    return img_bgr


def write_png(path: Path, img_bgr: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not cv2.imwrite(str(path), img_bgr):
        raise RuntimeError(f"Failed to write image: {path}")


def write_csv(path: Path, header_n: int, rows: List[Tuple[int, np.ndarray]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    cols = ["N"] + [str(i) for i in range(header_n + 1)]
    # Build DataFrame
    data = []
    for N, arr in rows:
        row = [N] + [float(x) for x in arr.tolist()]
        data.append(row)
    df = pd.DataFrame(data, columns=cols)
    df.sort_values(by="N", inplace=True, ignore_index=True)
    df.to_csv(path, index=False)


def main(argv: Optional[Iterable[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Aggregate x/y profile CSVs into map CSVs and PNG images.")
    ap.add_argument("--input-dir", type=Path, default=Path("."), help="Directory containing input CSV files.")
    ap.add_argument("--pattern", type=str, default="*.csv", help="Glob pattern for input CSVs (default: *.csv).")
    ap.add_argument("--force-orientation", type=str, choices=["x", "y"], help="Require the selected orientation.")
    ap.add_argument("--normalize", action="store_true", help="Normalize channels when creating PNGs.")
    ap.add_argument("--heatmap", type=str, choices=["none", "wyrb", "bwr"], default="none", help="Optional heatmap to also produce.")
    args = ap.parse_args(list(argv) if argv is not None else None)

    input_dir: Path = args.input_dir
    files = find_csvs(input_dir, args.pattern)
    if not files:
        print(f"No CSV files found in: {input_dir} (pattern={args.pattern})", file=sys.stderr)
        return 2

    orientation = args.force_orientation
    coordinates = None
    channel_layout = None
    maps: Dict[str, MapSpec] = {}
    numbers = set()
    try:
        for path in files:
            number = extract_number(path)
            if number is None or number in numbers:
                raise ValueError(f"{path}: expected a unique numeric frame suffix")
            axis, channels, values = read_profile(path, axis=orientation)
            if coordinates is None:
                orientation = axis
                coordinates = values[:, 0]
                channel_layout = channels
                maps = {channel: MapSpec(channel, len(coordinates) - 1, []) for channel in channels}
            if channels != channel_layout or not np.array_equal(values[:, 0], coordinates):
                raise ValueError(f"{path}: channel layout and coordinates must match the first profile")
            numbers.add(number)
            for index, channel in enumerate(channels, start=1):
                maps[channel].rows.append((number, values[:, index]))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 3

    out_dir = input_dir / f"maps{orientation}"
    out_dir.mkdir(parents=True, exist_ok=True)
    prefix = f"{orientation}-"

    # Write map CSVs
    written_csv_paths: Dict[str, Path] = {}
    for ch, spec in maps.items():
        name = f"{prefix}{ch.lower()}maps.csv"
        path = out_dir / name
        write_csv(path, spec.header_n, spec.rows)
        written_csv_paths[ch] = path
        print(f"Wrote {path}")

    # Compose images
    # Load the assembled data back as arrays (sorted by N)
    def load_map_array(path: Path) -> Tuple[np.ndarray, List[int]]:
        df = pd.read_csv(path)
        Ns = df["N"].to_list()
        arr = df.drop(columns=["N"]).to_numpy(np.float64)
        return arr, Ns

    # Build per-channel arrays if available
    arrs: Dict[str, Tuple[np.ndarray, List[int]]] = {}
    for ch, pth in written_csv_paths.items():
        arrs[ch] = load_map_array(pth)  # shape (rows, n+1)

    # Helper to make grayscale -> BGR image with optional single-color mapping
    def make_single_channel_bgr(arr: np.ndarray, normalize: bool, color: Optional[str]) -> np.ndarray:
        img8 = to_uint8_image(arr, normalize)
        img_bgr = cv2.cvtColor(img8, cv2.COLOR_GRAY2BGR)
        if normalize and color in {"r", "g", "b"}:
            # Map grayscale to pure channel color
            zeros = np.zeros_like(img8)
            if color == "r":
                img_bgr = np.dstack([zeros, zeros, img8])
            elif color == "g":
                img_bgr = np.dstack([zeros, img8, zeros])
            else:  # 'b'
                img_bgr = np.dstack([img8, zeros, zeros])
        # For BW, normalized mapping is gray→white which is already correct
        return img_bgr

    # Create output images
    # Single channels
    for ch in ("R", "G", "B", "BW"):
        if ch not in arrs:
            continue
        arr, _Ns = arrs[ch]
        color_hint = {"R": "r", "G": "g", "B": "b", "BW": None}[ch]
        bgr = make_single_channel_bgr(arr, args.normalize, color_hint)
        png_name = f"{prefix}{ch.lower()[0]}map.png" if ch != "BW" else f"{prefix}bwmap.png"
        write_png(out_dir / png_name, bgr)
        print(f"Wrote {out_dir / png_name}")
        # Heatmap version if requested
        if args.heatmap != "none":
            hname = png_name.replace("map.png", "hmap.png")
            write_png(out_dir / hname, apply_heatmap(bgr, args.heatmap))  # applied on luminance
            print(f"Wrote {out_dir / hname}")

    # RGB combined (requires R,G,B)
    if all(k in arrs for k in ("R", "G", "B")):
        r_arr, _ = arrs["R"]
        g_arr, _ = arrs["G"]
        b_arr, _ = arrs["B"]
        if r_arr.shape == g_arr.shape == b_arr.shape:
            rgb_bgr = rgb_from_channels(r_arr, g_arr, b_arr, args.normalize)
            png_name = f"{prefix}rgbmap.png"
            write_png(out_dir / png_name, rgb_bgr)
            print(f"Wrote {out_dir / png_name}")
            if args.heatmap != "none":
                hname = png_name.replace("map.png", "hmap.png")
                write_png(out_dir / hname, apply_heatmap(rgb_bgr, args.heatmap))
                print(f"Wrote {out_dir / hname}")
        else:
            print("Skipping rgbmap: R/G/B map arrays have mismatched shapes.", file=sys.stderr)

    print("Done.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
