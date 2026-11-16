#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Created on Sun Nov  2 17:39:40 2025

@author: kim
"""

import numpy as np
from pathlib import Path
from PIL import Image

def make_gradient_circle_series(
    outdir="demo_gradient_frames",
    width=256,
    height=128,
    n_frames=40,
    radius=32,
    margin=20,
):
    outpath = Path(outdir)
    outpath.mkdir(parents=True, exist_ok=True)

    # circle center over time (x moves, y stays centered)
    xs = np.linspace(margin, width - margin, n_frames)
    y0 = height // 2

    yy, xx = np.mgrid[0:height, 0:width]

    for i, x0 in enumerate(xs, start=1):
        # distance from each pixel to circle center
        dist = np.sqrt((xx - x0) ** 2 + (yy - y0) ** 2)

        # radial intensity profile: center 0, outside 255
        # use a smooth transition (clamp 0–255)
        intensity = np.clip((dist / radius) * 255, 0, 255).astype(np.uint8)

        img = Image.fromarray(intensity)
        img.save(outpath / f"frame_{i:04d}.png")

    print(f"Created {n_frames} gradient frames in {outpath.resolve()}")

if __name__ == "__main__":
    make_gradient_circle_series()
