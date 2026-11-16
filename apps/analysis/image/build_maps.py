#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
build_maps.py — Aggregate x/y profile CSVs into map CSVs and PNG images.

First stage tool for turning per-image x- or y-direction profile CSVs
(columns: X|Y, R, G, B, BW — case-insensitive) into 2D "maps"
(one row per image/file, one column per coordinate position) and
rendering those maps as images.

Key behaviors (as requested):
- Read ALL CSV files in a folder (default: current directory).
- Do NOT trust filename for orientation; detect from the first CSV that
  contains a coordinate column named exactly 'x' or 'y' (case-insensitive).
- For all subsequent files, only process those that contain the SAME coordinate
  column name (case-insensitive). If not found, skip and continue.
- Output folder is created under the input directory:
    * 'mapsx' if orientation is X
    * 'mapsy' if orientation is Y
    * 'maps'  if orientation cannot be detected
- From each input CSV filename, extract file number N from the suffix pattern '*N.csv'
  where N is an integer (e.g., 'x-0001.csv' -> N = 0001 -> stored as 1).
- Create up to four aggregate CSVs in the output folder:
    * (x|y|none)-rmaps.csv, (x|y|none)-gmaps.csv, (x|y|none)-bmaps.csv, (x|y|none)-bwmaps.csv
  Only write files for channels that exist in at least one processed CSV.
- Header row format (shared across all map CSVs):
    N,0,1,2,...,n     where n == last coordinate value (from the FIRST processed CSV).
- Each subsequent data row is:
    N,<v@0>,<v@1>,...,<v@n>   where v@k comes from that CSV’s channel column at coordinate k.
  (This is effectively a channel-wise transposition into the map.)
- After writing the map CSVs, render images (pixels, not plots) to PNG:
    * x-rgbmap.png, x-rmap.png, x-gmap.png, x-bmap.png, x-bwmap.png
      (or y-*.png / *.png depending on orientation)
  RGB map is built if all R,G,B channels are available; single-channel maps built per channel present.
- Image coordinate logic:
    * The image width is n+1 (coordinates 0..n, origin at the upper-left pixel).
    * The image height is the number of rows (files) in the map CSV (top row = first N encountered).
    * For Y-orientation maps: we keep the same convention—row 0 is the top (smallest index),
      row (H-1) is the bottom (largest index). (I.e., 0-values at top, n-values at bottom.)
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

  # Force orientation to X if auto-detect is ambiguous
  python build_maps.py --force-orientation x
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path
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


CHANNELS = ("R", "G", "B", "BW")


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


def detect_orientation(df: pd.DataFrame) -> Optional[CoordName]:
    cols_lower = {c.lower(): c for c in df.columns}
    if "x" in cols_lower and "y" in cols_lower:
        # If both exist, prefer 'x' for determinism (can be overridden).
        return "x"
    if "x" in cols_lower:
        return "x"
    if "y" in cols_lower:
        return "y"
    return None


def get_column(df: pd.DataFrame, name: str) -> Optional[pd.Series]:
    """Case-insensitive exact column access; returns None if not present."""
    for c in df.columns:
        if c.lower() == name.lower():
            return df[c]
    return None


def reindex_channel_by_coord(coord: pd.Series, values: pd.Series, n: int) -> np.ndarray:
    """
    Align values by integer coordinate indices 0..n.
    - Coordinates are rounded to nearest integer index.
    - If multiple samples map to the same index, use their mean.
    - Missing indices are filled via linear interpolation; endpoints via nearest fill.
    Returns np.ndarray shape (n+1,) dtype=float64.
    """
    idx = np.rint(coord.to_numpy(np.float64)).astype(int)
    vals = values.to_numpy(np.float64)

    # Keep only indices within [0, n]
    mask = (idx >= 0) & (idx <= n)
    idx = idx[mask]
    vals = vals[mask]

    # Aggregate duplicates by mean
    accum = np.zeros(n + 1, dtype=np.float64)
    count = np.zeros(n + 1, dtype=np.int64)
    for i, v in zip(idx, vals):
        accum[i] += v
        count[i] += 1
    with np.errstate(invalid="ignore"):
        out = np.divide(accum, np.maximum(count, 1), where=count > 0)
    out[count == 0] = np.nan

    # Interpolate NaNs linearly; pad ends with nearest
    inds = np.arange(n + 1)
    valid = ~np.isnan(out)
    if valid.any():
        first = inds[valid][0]
        last = inds[valid][-1]
        # Pad ends
        out[:first] = out[first]
        out[last + 1 :] = out[last]
        # Interpolate interior NaNs
        nan_inds = np.where(~valid)[0]
        if nan_inds.size:
            out_interp = pd.Series(out).interpolate(method="linear").to_numpy()
            out = out_interp
    else:
        out[:] = 0.0
    return out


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
    ap.add_argument("--force-orientation", type=str, choices=["x", "y"], help="Force orientation if auto-detect is ambiguous.")
    ap.add_argument("--normalize", action="store_true", help="Normalize channels when creating PNGs.")
    ap.add_argument("--heatmap", type=str, choices=["none", "wyrb", "bwr"], default="none", help="Optional heatmap to also produce.")
    args = ap.parse_args(list(argv) if argv is not None else None)

    input_dir: Path = args.input_dir
    files = find_csvs(input_dir, args.pattern)
    if not files:
        print(f"No CSV files found in: {input_dir} (pattern={args.pattern})", file=sys.stderr)
        return 2

    # Read first CSV that has either 'x' or 'y' column
    first_df: Optional[pd.DataFrame] = None
    first_path: Optional[Path] = None
    first_N: Optional[int] = None
    for p in files:
        try:
            df = pd.read_csv(p)
        except Exception as e:
            print(f"Skipping unreadable CSV '{p.name}': {e}", file=sys.stderr)
            continue
        orient = detect_orientation(df)
        if orient is not None:
            first_df = df
            first_path = p
            first_N = extract_number(p)
            break

    # Determine orientation
    if args.force_orientation:
        orientation: Optional[CoordName] = args.force_orientation  # type: ignore[assignment]
    else:
        orientation = detect_orientation(first_df) if first_df is not None else None

    # Output directory and base prefix
    if orientation == "x":
        out_dir = input_dir / "mapsx"
        prefix = "x-"
    elif orientation == "y":
        out_dir = input_dir / "mapsy"
        prefix = "y-"
    else:
        out_dir = input_dir / "maps"
        prefix = ""

    out_dir.mkdir(parents=True, exist_ok=True)

    # Prepare map collectors
    maps: Dict[str, MapSpec] = {}
    header_n: Optional[int] = None

    # If we found an oriented first df, compute header_n from it
    if first_df is not None and orientation is not None:
        coord_s = get_column(first_df, orientation)
        if coord_s is None:
            print("Internal error: orientation detected but column missing in first file; proceeding without fixed n.", file=sys.stderr)
        else:
            try:
                header_n = int(round(float(pd.to_numeric(coord_s.iloc[-1], errors="coerce"))))
            except Exception:
                header_n = None

    # Pass 1: determine header_n if still unknown
    if header_n is None:
        # Search for any CSV with any 'x' or 'y' column; take its last value as n
        for p in files:
            try:
                df = pd.read_csv(p)
            except Exception:
                continue
            orient2 = detect_orientation(df)
            if orient2 is None:
                continue
            coord_s = get_column(df, orient2)
            if coord_s is not None and len(coord_s) > 0:
                try:
                    header_n = int(round(float(pd.to_numeric(coord_s.iloc[-1], errors="coerce"))))
                    orientation = orient2 if orientation is None else orientation
                    break
                except Exception:
                    pass

    if header_n is None:
        print("Could not determine coordinate range n from any CSV; aborting.", file=sys.stderr)
        return 3

    # Pass 2: process all CSVs matching the selected orientation (if any)
    num_rows_added = 0
    for p in files:
        N = extract_number(p)
        if N is None:
            print(f"Skipping '{p.name}' (no trailing number)", file=sys.stderr)
            continue
        try:
            df = pd.read_csv(p)
        except Exception as e:
            print(f"Skipping unreadable CSV '{p.name}': {e}", file=sys.stderr)
            continue

        # Orientation gating
        if orientation is not None:
            if get_column(df, orientation) is None:
                # Skip files that don't have the required coordinate column
                continue
            coord_s = get_column(df, orientation)
        else:
            # If no orientation could be detected at all, try x then y per-file
            coord_s = get_column(df, "x") or get_column(df, "y")
            if coord_s is None:
                continue

        # Build per-channel rows
        for ch in CHANNELS:
            s = get_column(df, ch)
            if s is None:
                continue
            values = reindex_channel_by_coord(coord_s, s, header_n)
            if ch not in maps:
                maps[ch] = MapSpec(channel=ch, header_n=header_n, rows=[])
            maps[ch].rows.append((N, values))
        num_rows_added += 1

    if not maps:
        print("No channel data found in any CSVs; nothing to do.", file=sys.stderr)
        return 0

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

