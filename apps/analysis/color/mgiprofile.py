#!/usr/bin/env python3
"""Normalised X profiles from PNG sequences. Python port of mgiprofile 1.0."""
import argparse
import csv
from pathlib import Path

import cv2
import numpy as np


def read_png_matrix(path):
    """Read PNG samples at their native depth and return equally weighted gray in [0, 1]."""
    path = Path(path)
    with path.open("rb") as stream:
        header = stream.read(33)
        if len(header) != 33 or header[:8] != b"\x89PNG\r\n\x1a\n" or header[8:16] != b"\x00\x00\x00\rIHDR":
            raise ValueError(f"Invalid PNG header: {path}")
        colour_type = header[25]
        if colour_type == 0:
            # R's png reader expands gray transparency to two channels.
            while chunk := stream.read(8):
                if len(chunk) != 8 or chunk[4:] in (b"IDAT", b"IEND"):
                    break
                if chunk[4:] == b"tRNS":
                    colour_type = 4
                    break
                stream.seek(int.from_bytes(chunk[:4], "big") + 4, 1)
        if colour_type == 4:
            raise ValueError(f"Grayscale with alpha is unsupported by the R 1.0 reference: {path}")
    image = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
    if image is None or image.dtype not in (np.uint8, np.uint16):
        raise ValueError(f"Cannot decode PNG: {path}")
    normalized = image.astype(np.float64) / np.iinfo(image.dtype).max
    if normalized.ndim == 2:
        return normalized
    # OpenCV decodes colour in BGR(A) order. Alpha does not weight the intensity.
    b, g, r = normalized[:, :, :3].transpose(2, 0, 1)
    return ((r + g + b) / 3).squeeze()  # R drops singleton dimensions for colour planes.


def mgi_profile(image):
    """Average each image column, preserving its left-to-right pixel position."""
    image = np.asarray(image)
    if image.ndim != 2 or not np.isfinite(image).all() or (image < 0).any() or (image > 255).any():
        raise ValueError("Expected a finite gray matrix in [0, 255]")
    return image.mean(axis=0, dtype=np.float64)


def scale_image(image, to=255):
    """Convert a 2D matrix between the reference package's 0–1 and 0–255 scales."""
    image = np.asarray(image)
    if image.ndim != 2 or not np.issubdtype(image.dtype, np.number) or to not in (1, 255):
        raise ValueError("Expected a numeric matrix and a target scale of 1 or 255")
    limit = 1 if to == 255 else 255
    if not np.isfinite(image).all() or (image < 0).any() or (image > limit).any():
        raise ValueError(f"Input outside [0, {limit}]")
    values = image.astype(np.float64, copy=False)
    return values * 255 if to == 255 else values / 255


def image_files(directory):
    files = sorted(p for p in Path(directory).iterdir()
                   if p.is_file() and p.suffix == ".png" and not p.name.startswith("."))
    if not files:
        raise ValueError("The directory contains no lowercase .png files")
    return files


def profile_matrix(files):
    profiles = []
    for path in files:
        profile = mgi_profile(read_png_matrix(path))
        if profiles and len(profile) != len(profiles[0]):
            raise ValueError(f"All frames must have the same width: {path}")
        profiles.append(profile)
    return np.column_stack(profiles)


def mgi_from_dir(directory):
    """Return a width × frame count matrix in lexical filename order."""
    return profile_matrix(image_files(directory))


def save_figures(directory, matrix):
    from matplotlib.figure import Figure

    width, count = matrix.shape
    x = np.arange(width)
    frames = np.arange(1, count + 1)
    for name in ("profile", "profiles", "heatmap", "waterfall", "surface"):
        figure = Figure(figsize=(8, 5), layout="constrained")
        ax = figure.add_subplot(projection="3d" if name == "surface" else None)
        ax.set_xlabel("X (pixel)")
        if name == "heatmap":
            image = ax.imshow(matrix.T, origin="lower", aspect="auto", vmin=0, vmax=1,
                              extent=(-0.5, width - 0.5, 0.5, count + 0.5))
            if min(width, count) > 1 and np.ptp(matrix) > 0:
                ax.contour(x, frames, matrix.T, colors="white", linewidths=0.4)
            figure.colorbar(image, ax=ax, label="MGI (0–1)")
            ax.set_ylabel("Frame")
        elif name == "surface":
            xx, yy = np.meshgrid(x, frames)
            if min(width, count) >= 2:
                ax.plot_surface(xx, yy, matrix.T, cmap="viridis", vmin=0, vmax=1)
            else:
                ax.scatter(xx, yy, matrix.T)
            ax.set_ylabel("Frame")
            ax.set_zlabel("MGI (0–1)")
            ax.set_zlim(0, 1)
        elif name == "waterfall":
            ax.plot(x, matrix + (frames - 1) * (20 / 255), color="navy")
            ax.set_ylabel("MGI + frame offset (20/255 per frame)")
        else:
            ax.plot(x, matrix[:, 0] if name == "profile" else matrix)
            ax.set_ylabel("MGI (0–1)")
            ax.set_ylim(0, 1)
        figure.savefig(directory / f"{name}.png", dpi=150)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version="%(prog)s 1.0")
    parser.add_argument("directory", type=Path, help="Input directory of ordered PNG frames")
    parser.add_argument("--output-dir", type=Path, default=Path("mgiprofile"),
                        help="New output directory (default: mgiprofile)")
    parser.add_argument("--plots", action="store_true", help="Write profile, heatmap, waterfall and surface figures")
    args = parser.parse_args()
    try:
        files = image_files(args.directory)
        matrix = profile_matrix(files)
        args.output_dir.mkdir(parents=True, exist_ok=False)
        names = [f"t{i}" for i in range(1, len(files) + 1)]
        np.savetxt(args.output_dir / "mgi.csv", matrix, fmt="%.17g", delimiter=",",
                   header=",".join(names), comments="")
        with (args.output_dir / "frames.csv").open("w", encoding="utf-8", newline="") as out:
            writer = csv.writer(out)
            writer.writerow(("column", "picture_name"))
            writer.writerows(zip(names, (p.name for p in files)))
        if args.plots:
            save_figures(args.output_dir, matrix)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{parser.prog}: {exc}\n")


if __name__ == "__main__":
    main()
