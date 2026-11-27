#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2023 Kim Miikki. Original author credited ChatGPT as co-pilot.
"""Estimate grayness from differences between the three marginal count histograms."""
import argparse
from datetime import datetime
from pathlib import Path

import cv2
import matplotlib.pyplot as plt
import numpy as np

from rgb_channels import read_image


def distributions(bgr):
    """Return the original 256 unnormalised float32 counts, in R,G,B order."""
    return [cv2.calcHist([bgr], [i], None, [256], [0, 256]).reshape(256) for i in (2, 1, 0)]


def measure(channels):
    red, green, blue = channels
    rg, rb, gb = abs(red - green), abs(red - blue), abs(green - blue)
    # Retain the reference's float32 operation order while labelling RGB correctly.
    mse = (np.mean(gb ** 2) + np.mean(rb ** 2) + np.mean(rg ** 2)) / 3
    return (rg, rb, gb), mse


def plot_series(channels, differences, prefix, output):
    figures = (
        (channels, ("Red", "Green", "Blue"), ("red", "green", "blue"),
         "Color Channel Distribution", "rgb-hist", True),
        ((*differences, sum(differences) / 3), ("ABS(R-G)", "ABS(R-B)", "ABS(B-G)", "Mean"),
         ("green", "red", "blue", "black"), "Color Channel Differences", "rgb-diffhist", False),
    )
    for values, labels, colors, title, stem, logarithmic in figures:
        fig, ax = plt.subplots()
        for data, label, color in zip(values, labels, colors):
            ax.plot(data, color=color, label=label, linewidth=2 if label == "Mean" else None)
        if logarithmic:
            ax.set_yscale("log")
        support = np.flatnonzero(sum(values))
        limits = (max(int(support[0]) - 1, 0), min(int(support[-1]) + 1, 255)) if support.size else (0, 255)
        ax.set(xlim=limits, xlabel="Color Value", ylabel="Pixel Count", title=title)
        ax.grid()
        ax.legend()
        fig.savefig(output / f"{stem}-{prefix}.png", dpi=300)
        plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("filename", type=Path, help="one saved RGB image")
    parser.add_argument("--version", action="version", version="grayness 1.0.2")
    parser.add_argument("--output-dir", type=Path, default=Path.cwd())
    args = parser.parse_args()
    try:
        image = read_image(args.filename, cv2.IMREAD_COLOR)
    except (OSError, ValueError, cv2.error) as error:
        parser.error(str(error))
    channels = distributions(image)
    differences, mse = measure(channels)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    plot_series(channels, differences, f"{stamp}-{args.filename.stem}", args.output_dir)
    print("MSE:", mse)
    print("RGB histogram distributions are consistent with grayness." if mse <= 2000
          else "RGB histogram distributions differ beyond the grayness threshold.")


if __name__ == "__main__":
    main()
