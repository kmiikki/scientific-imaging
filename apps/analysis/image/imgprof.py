#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Created on Thu Oct  9 23:04:11 2025

@authors: Kim Miikki and ChatGPT 5

imgprof.py — Image profiles & separable 2D map analysis (batch-ready)

Features
--------
- 1D profiles (x,y) and 2D maps (Gray, RGB, R, G, B)
- R² (Gray + per-channel R,G,B) with qualitative classification
- Per-image summary.txt (stats + R² + paths)
- Batch summary CSV (auto-creates parent folder)
- Coordinate figure of original image (axes + grid, origin top-left; adjustable steps)
- Optional difference maps (orig - map) + RGB error norm via --diff
- Adjustable output DPI and summary figure size

Usage
-----
  python imgprof.py <image_or_folder>
                    [--dpi 300] [--size 15 8]
                    [--gray-only]
                    [--diff]
                    [--grid-step N | --grid-step-x NX --grid-step-y NY]
                    [--batch-csv results/batch_summary.csv]
"""

if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--version"]:
        print("imgprof.py 1.0.0")
        raise SystemExit(0)

from pathlib import Path
import argparse
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
import cv2
import sys
from typing import Optional, Tuple, Dict, Any

# ---------- helpers ----------

def ensure_dir(p: Path) -> None:
    p.mkdir(parents=True, exist_ok=True)

def save_csv_1d(arr: np.ndarray, path: Path, header: str) -> None:
    pd.DataFrame(arr).to_csv(path, index=False, header=[header])

def normalize_to_255(a: np.ndarray) -> np.ndarray:
    a_min, a_max = float(np.min(a)), float(np.max(a))
    if a_max - a_min < 1e-8:
        return np.full_like(a, 127.5, dtype=float)
    return 255.0 * (a - a_min) / (a_max - a_min)

def r2_explained(orig: np.ndarray, approx: np.ndarray) -> float:
    mu = float(np.mean(orig))
    ss_tot = float(np.sum((orig - mu) ** 2))
    if ss_tot <= 0:
        return float("nan")
    ss_res = float(np.sum((orig - approx) ** 2))
    return 1.0 - ss_res / ss_tot

def classify_r2(r2: float) -> str:
    if np.isnan(r2): return "Undefined"
    if r2 >= 0.95:  return "Highly separable (very symmetric or smooth image)"
    if r2 >= 0.80:  return "Moderately separable (mostly explained by profiles)"
    if r2 >= 0.60:  return "Partially structured (significant 2D components)"
    return "Complex image (strong 2D structure or asymmetry)"

def channel_stats(name: str, img2d: np.ndarray) -> Dict[str, float]:
    return {
        f"{name}_min": float(np.min(img2d)),
        f"{name}_max": float(np.max(img2d)),
        f"{name}_mean": float(np.mean(img2d)),
        f"{name}_std": float(np.std(img2d)),
        f"{name}_x_var": float(np.var(np.mean(img2d, axis=0))),
        f"{name}_y_var": float(np.var(np.mean(img2d, axis=1))),
    }

def plot_1d(x, y, xlabel, ylabel, title, outpath: Path, dpi: int):
    plt.figure(figsize=(6, 4))
    plt.plot(x, y, lw=1.5)
    plt.title(title)
    plt.xlabel(xlabel); plt.ylabel(ylabel)
    plt.grid(True, alpha=0.3)
    plt.tight_layout()
    plt.savefig(outpath, dpi=dpi)
    plt.close()

def plot_2d(data, cmap, title, outpath: Path, dpi: int, with_axes=True):
    plt.figure()
    plt.imshow(data, cmap=cmap, origin="upper")
    if with_axes:
        plt.title(title); plt.colorbar(label="Intensity")
        plt.xlabel("x (pixels)"); plt.ylabel("y (pixels)")
    else:
        plt.axis("off")
    plt.tight_layout()
    plt.savefig(outpath, dpi=dpi)
    plt.close()

def plot_diff_signed(diff: np.ndarray, title: str, outpath: Path, dpi: int):
    """Plot signed difference with zero-centered symmetric color scale."""
    vmax = float(np.max(np.abs(diff)))
    if vmax < 1e-8:
        vmax = 1.0
    plt.figure()
    im = plt.imshow(diff, cmap="seismic", vmin=-vmax, vmax=vmax, origin="upper")
    plt.title(title)
    cbar = plt.colorbar(im)
    cbar.set_label("orig - map (intensity)")
    plt.xlabel("x (pixels)"); plt.ylabel("y (pixels)")
    plt.tight_layout()
    plt.savefig(outpath, dpi=dpi)
    plt.close()

def make_map(xprof: np.ndarray, yprof: np.ndarray) -> np.ndarray:
    return (yprof[:, None] + xprof[None, :]) / 2.0

def choose_tick_step(n: int) -> int:
    """Choose a pleasing pixel tick step so that ~6–14 ticks appear."""
    candidates = [5,10,20,25,50,100,200,250,500,1000]
    for c in candidates:
        ticks = max(1, n // c)
        if 6 <= ticks <= 14:
            return c
    return max(1, n // 10)

def save_original_with_coords(
    img_rgb_u8: np.ndarray,
    outpath: Path,
    dpi: int,
    step_x: Optional[int] = None,
    step_y: Optional[int] = None,
):
    """Save original image with pixel axes + grid (origin at top-left)."""
    h, w, _ = img_rgb_u8.shape
    xs = step_x if step_x and step_x > 0 else choose_tick_step(w)
    ys = step_y if step_y and step_y > 0 else choose_tick_step(h)

    fig = plt.figure()
    ax = fig.add_subplot(111)
    ax.imshow(img_rgb_u8, origin="upper")
    ax.set_title("Original image with pixel coordinates")
    ax.set_xlabel("x (pixels)"); ax.set_ylabel("y (pixels)")
    ax.set_xticks(np.arange(0, w + 1, xs))
    ax.set_yticks(np.arange(0, h + 1, ys))
    ax.grid(True, which="both", alpha=0.25)
    # origin="upper" already places (0,0) at top-left and y increases downward.
    plt.tight_layout()
    plt.savefig(outpath, dpi=dpi)
    plt.close(fig)

# ---------- per-image analysis ----------

def analyze_image(
    image_path: Path,
    dpi: int,
    figsize: Tuple[float, float],
    gray_only: bool,
    diff_enabled: bool,
    grid_step_x: Optional[int],
    grid_step_y: Optional[int],
) -> Optional[Dict[str, Any]]:
    image_name = image_path.stem
    out_dir = Path(f"analysis-{image_name}")
    ensure_dir(out_dir)

    img_bgr = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
    if img_bgr is None:
        print(f"⚠️  Skipping {image_path.name} (cannot read)")
        return None

    # Keep an 8-bit copy for the coordinate figure
    img_rgb_u8 = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)
    img_rgb = img_rgb_u8.astype(float)
    h, w, _ = img_rgb.shape

    # Save coordinate figure
    save_original_with_coords(
        img_rgb_u8,
        out_dir / "original_with_coords.png",
        dpi=dpi,
        step_x=grid_step_x,
        step_y=grid_step_y,
    )

    # Gray
    Gray = np.mean(img_rgb, axis=2)
    gray_x = np.mean(Gray, axis=0)
    gray_y = np.mean(Gray, axis=1)

    # Save 1D profiles (Gray)
    save_csv_1d(gray_x, out_dir / "Gray_x_profile.csv", "Gray_x")
    save_csv_1d(gray_y, out_dir / "Gray_y_profile.csv", "Gray_y")
    plot_1d(np.arange(w), gray_x, "x (pixels)", "Mean value", "Gray X-profile", out_dir / "Gray_x_profile.png", dpi)
    plot_1d(np.arange(h), gray_y, "y (pixels)", "Mean value", "Gray Y-profile", out_dir / "Gray_y_profile.png", dpi)

    # Gray map & R²
    Gray_map = make_map(gray_x, gray_y)
    pd.DataFrame(Gray_map).to_csv(out_dir / "Gray_map.csv", index=False)
    plot_2d(Gray_map, "gray", "Gray map (no axes)", out_dir / "Gray_map_no_axes.png", dpi, with_axes=False)
    plot_2d(Gray_map, "gray", "Gray map", out_dir / "Gray_map.png", dpi, with_axes=True)
    r2_gray = r2_explained(Gray, Gray_map)
    clas_gray = classify_r2(r2_gray)

    # Gray difference maps (optional)
    if diff_enabled:
        gray_diff = Gray - Gray_map
        pd.DataFrame(gray_diff).to_csv(out_dir / "Gray_diff.csv", index=False)
        plot_diff_signed(gray_diff, "Gray difference (orig - map)", out_dir / "Gray_diff.png", dpi)

    # Stats (Gray)
    stats_gray = channel_stats("Gray", Gray)

    # Optional RGB channel processing
    stats_R = stats_G = stats_B = {}
    r2_R = r2_G = r2_B = float("nan")
    clas_R = clas_G = clas_B = "Undefined"
    RGB_map_vis = None

    if not gray_only:
        R, G, B = img_rgb[:, :, 0], img_rgb[:, :, 1], img_rgb[:, :, 2]
        # Per-channel maps
        for key, arr2d, cmap in [("R", R, "Reds"), ("G", G, "Greens"), ("B", B, "Blues")]:
            xprof = np.mean(arr2d, axis=0)
            yprof = np.mean(arr2d, axis=1)
            m = make_map(xprof, yprof)
            pd.DataFrame(m).to_csv(out_dir / f"{key}_map.csv", index=False)
            plot_2d(m, cmap, f"{key}-map", out_dir / f"{key}_map.png", dpi, with_axes=True)

        # Build RGB 2D map for visualization
        R_map = pd.read_csv(out_dir / "R_map.csv").to_numpy()
        G_map = pd.read_csv(out_dir / "G_map.csv").to_numpy()
        B_map = pd.read_csv(out_dir / "B_map.csv").to_numpy()
        RGB_map = np.stack([R_map, G_map, B_map], axis=2)
        RGB_map_vis = np.clip(RGB_map / 255.0, 0, 1)
        plt.imsave(out_dir / "RGB_map_no_axes.png", RGB_map_vis, origin="upper")
        plot_2d(RGB_map_vis, None, "RGB map", out_dir / "RGB_map.png", dpi, with_axes=True)

        # Per-channel R²
        r2_R = r2_explained(R, R_map); clas_R = classify_r2(r2_R)
        r2_G = r2_explained(G, G_map); clas_G = classify_r2(r2_G)
        r2_B = r2_explained(B, B_map); clas_B = classify_r2(r2_B)

        # Per-channel stats
        stats_R = channel_stats("R", R)
        stats_G = channel_stats("G", G)
        stats_B = channel_stats("B", B)

        # Optional differences & RGB error norm
        if diff_enabled:
            R_diff = R - R_map
            G_diff = G - G_map
            B_diff = B - B_map
            pd.DataFrame(R_diff).to_csv(out_dir / "R_diff.csv", index=False)
            pd.DataFrame(G_diff).to_csv(out_dir / "G_diff.csv", index=False)
            pd.DataFrame(B_diff).to_csv(out_dir / "B_diff.csv", index=False)
            plot_diff_signed(R_diff, "R difference (orig - map)", out_dir / "R_diff.png", dpi)
            plot_diff_signed(G_diff, "G difference (orig - map)", out_dir / "G_diff.png", dpi)
            plot_diff_signed(B_diff, "B difference (orig - map)", out_dir / "B_diff.png", dpi)

            rgb_err = np.sqrt((R_diff**2) + (G_diff**2) + (B_diff**2))
            pd.DataFrame(rgb_err).to_csv(out_dir / "RGB_error_norm.csv", index=False)
            plt.figure()
            im = plt.imshow(rgb_err, cmap="magma", origin="upper")
            plt.title("RGB error norm (Euclidean)")
            cbar = plt.colorbar(im); cbar.set_label("sqrt(dR^2 + dG^2 + dB^2)")
            plt.xlabel("x (pixels)"); plt.ylabel("y (pixels)")
            plt.tight_layout()
            plt.savefig(out_dir / "RGB_error_norm.png", dpi=dpi)
            plt.close()

    # Summary figure (normalized Gray profiles)
    gx_norm = normalize_to_255(gray_x)
    gy_norm = normalize_to_255(gray_y)

    fig = plt.figure(figsize=figsize)
    fig.suptitle(f"Summary of {image_name} (normalized Gray profiles)", fontsize=14, fontweight="bold")
    if gray_only:
        gs = fig.add_gridspec(1, 3, width_ratios=[1, 1, 0.35])
        ax1 = fig.add_subplot(gs[0, 0]); ax1.imshow(Gray_map, cmap="gray", origin="upper"); ax1.set_title("Gray 2D map"); ax1.axis("off")
        ax2 = fig.add_subplot(gs[0, 1]); ax2.plot(np.arange(w), gx_norm, color="black"); ax2.set_title("Gray X-profile (norm)"); ax2.set_xlabel("x (pixels)"); ax2.set_ylabel("Intensity (0–255)"); ax2.grid(True, alpha=0.3)
        ax3 = fig.add_subplot(gs[0, 2]); ax3.plot(gy_norm, np.arange(h), color="black"); ax3.set_title("Gray Y-profile (norm)"); ax3.set_xlabel("Intensity (0–255)"); ax3.set_ylabel("y (pixels)"); ax3.invert_yaxis(); ax3.grid(True, alpha=0.3)
    else:
        gs = fig.add_gridspec(2, 4, width_ratios=[1,1,1,0.25])
        ax1 = fig.add_subplot(gs[0,0]); ax1.imshow(Gray_map, cmap="gray", origin="upper"); ax1.set_title("Gray 2D map"); ax1.axis("off")
        ax2 = fig.add_subplot(gs[0,1]); ax2.imshow(RGB_map_vis, origin="upper"); ax2.set_title("RGB 2D map"); ax2.axis("off")
        ax3 = fig.add_subplot(gs[0,2]); ax3.plot(np.arange(w), gx_norm, color="black"); ax3.set_title("Gray X-profile (norm)"); ax3.set_xlabel("x (pixels)"); ax3.set_ylabel("Intensity (0–255)"); ax3.grid(True, alpha=0.3)
        ax4 = fig.add_subplot(gs[0,3]); ax4.plot(gy_norm, np.arange(h), color="black"); ax4.set_title("Gray Y-profile (norm)"); ax4.set_xlabel("Intensity (0–255)"); ax4.set_ylabel("y (pixels)"); ax4.invert_yaxis(); ax4.grid(True, alpha=0.3)
        for i,(key,cmap) in enumerate([("R","Reds"),("G","Greens"),("B","Blues")]):
            ax = fig.add_subplot(gs[1,i])
            m = pd.read_csv(out_dir / f"{key}_map.csv").to_numpy()
            ax.imshow(m, cmap=cmap, origin="upper"); ax.set_title(f"{key}-map"); ax.axis("off")
    plt.tight_layout(rect=[0,0,1,0.96])
    plt.savefig(out_dir / f"summary_{image_name}.png", dpi=dpi)
    plt.close(fig)

    # summary.txt
    with open(out_dir / "summary.txt", "w", encoding="utf-8") as f:
        f.write(f"Image: {image_path.name}\n")
        f.write(f"Resolution: {w}×{h}\n")
        f.write(f"Mode: {'Gray-only' if gray_only else 'RGB+Gray'}\n")
        f.write(f"DPI: {dpi}\n\n")

        f.write("--- Image Statistics (Gray) ---\n")
        for k,v in channel_stats("Gray", Gray).items():
            f.write(f"{k}: {v:.6f}\n")
        f.write("\n")

        if not gray_only:
            f.write("--- Image Statistics (RGB channels) ---\n")
            for d in (stats_R, stats_G, stats_B):
                for k,v in d.items():
                    f.write(f"{k}: {v:.6f}\n")
            f.write("\n")

        f.write("--- Model Fit (R²) ---\n")
        f.write(f"Gray: {r2_gray:.6f}  [{clas_gray}]\n")
        if not gray_only:
            f.write(f"R   : {r2_R:.6f}  [{clas_R}]\n")
            f.write(f"G   : {r2_G:.6f}  [{clas_G}]\n")
            f.write(f"B   : {r2_B:.6f}  [{clas_B}]\n")
        f.write("\n")

        if diff_enabled:
            f.write("Difference maps saved: Gray_diff.png (+ CSV)\n")
            if not gray_only:
                f.write("Channel differences: R_diff.png, G_diff.png, B_diff.png (+ CSV)\n")
                f.write("RGB error norm: RGB_error_norm.png (+ CSV)\n")
            f.write("\n")

        f.write("R² describes how much of the original image's variance is explained by the separable 2D model based on x- and y-profiles.\n")
        f.write("If R² ≈ 1 → the image is largely separable (smooth or symmetric).\n")
        f.write("If R² ≪ 1 → the image has complex 2D structure beyond the mean profiles.\n")

    # assemble batch row
    row: Dict[str, Any] = {
        "image": image_path.name, "width": w, "height": h,
        "mode": "Gray-only" if gray_only else "RGB+Gray",
        "R2_gray": r2_gray, "class_gray": clas_gray,
        **stats_gray
    }
    if not gray_only:
        row.update({
            "R2_R": r2_R, "class_R": clas_R,
            "R2_G": r2_G, "class_G": clas_G,
            "R2_B": r2_B, "class_B": clas_B,
        })
        row.update(stats_R); row.update(stats_G); row.update(stats_B)

    print(f"✅ {image_path.name} → R² Gray={r2_gray:.4f}"
          + (f", R={r2_R:.4f}, G={r2_G:.4f}, B={r2_B:.4f}" if not gray_only else "")
          + f"  [{clas_gray}]")

    return row

# ---------- entry point (batch) ----------

def main():
    ap = argparse.ArgumentParser(description="imgprof: image profiles & separable 2D map analysis with batch summary.")
    ap.add_argument("path", type=str, help="Image file or folder")
    ap.add_argument("--dpi", type=int, default=300, help="Output DPI (default 300)")
    ap.add_argument("--size", type=float, nargs=2, metavar=("W","H"), default=(15.0, 8.0),
                    help="Summary figure size in inches (default 15 8)")
    ap.add_argument("--gray-only", action="store_true", help="Skip RGB maps & stats (faster)")
    ap.add_argument("--diff", action="store_true", help="Enable difference maps and RGB error norm (disabled by default)")
    ap.add_argument("--grid-step", type=int, default=None, help="Grid tick step (pixels) for BOTH axes")
    ap.add_argument("--grid-step-x", type=int, default=None, help="Grid tick step (pixels) for X axis (overrides --grid-step)")
    ap.add_argument("--grid-step-y", type=int, default=None, help="Grid tick step (pixels) for Y axis (overrides --grid-step)")
    ap.add_argument("--batch-csv", type=str, default="batch_summary.csv",
                    help="Output CSV path for batch summary (default batch_summary.csv)")
    args = ap.parse_args()

    target = Path(args.path)
    rows = []
    step_x = args.grid_step_x or args.grid_step
    step_y = args.grid_step_y or args.grid_step

    if target.is_file():
        row = analyze_image(
            target, dpi=args.dpi, figsize=tuple(args.size),
            gray_only=args.gray_only, diff_enabled=args.diff,
            grid_step_x=step_x, grid_step_y=step_y
        )
        if row is not None:
            rows.append(row)
    elif target.is_dir():
        files = [f for f in sorted(target.iterdir())
                 if f.suffix.lower() in [".png",".jpg",".jpeg",".bmp",".tif",".tiff"]]
        if not files:
            print("No supported image files in folder.")
            sys.exit(0)
        print(f"Found {len(files)} image(s) in {target}")
        for f in files:
            r = analyze_image(
                f, dpi=args.dpi, figsize=tuple(args.size),
                gray_only=args.gray_only, diff_enabled=args.diff,
                grid_step_x=step_x, grid_step_y=step_y
            )
            if r is not None:
                rows.append(r)
        print("\n✅ All images processed.")
    else:
        print("Error: not a file or directory.")
        sys.exit(1)

    # Batch CSV
    if rows:
        df = pd.DataFrame(rows)
        base_cols = ["image","width","height","mode","R2_gray","class_gray"]
        gray_cols = ["Gray_min","Gray_max","Gray_mean","Gray_std","Gray_x_var","Gray_y_var"]
        r2_cols  = [c for c in ["R2_R","class_R","R2_G","class_G","R2_B","class_B"] if c in df.columns]
        rgb_cols = [c for c in df.columns if c.startswith(("R_","G_","B_"))]
        cols = [c for c in base_cols + gray_cols + r2_cols + rgb_cols if c in df.columns]
        df = df[cols]
        out_csv = Path(args.batch_csv)
        out_csv.parent.mkdir(parents=True, exist_ok=True)  # ensure folder exists
        df.to_csv(out_csv, index=False)
        print(f"📄 Batch summary written: {out_csv.resolve()}")

if __name__ == "__main__":
    main()
