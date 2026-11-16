# Perspective correction – ROI grid detection experiment (v3)

Requires Python, NumPy, OpenCV (`cv2`), SciPy (`scipy.signal`).

Interactive:

```bash
python ptransform_extended.py original-grid-2021.jpg
```

Click the four **outermost grid intersections** in any order. Enter/Space accepts; right click restarts; Esc cancels. The software rectifies only this small ROI to a **temporary 1024 × 1024 square**, computes the X/Y intensity profiles and finds dominant periodic bright/dark lines. It assumes ROI boundaries are grid lines. It proposes **only** cell counts (e.g. 10 × 5) for confirmation; the image does not establish physical size. If incorrect or missing, decline and enter counts. Next choose a physical unit (`um`, `mm`, `cm`, `m`, `km`) and grid-cell width and height. The default cell dimensions always represent **10 × 10 mm**, displayed as 1 × 1 cm when cm is selected, for example. Finally approve the calibration summary or revise all values. The final full-image rectification is calculated **directly from the source image** at the confirmed aspect ratio, with black borders allowed and **no lens-distortion correction**.

Generated files for `original-grid-2021.jpg`:
- `rectified-original-grid-2021.png`: full-image rectification, output width 1600 px by default.
- `rectified-original-grid-2021-reference.png`: selected reference rectangle rectified and saved separately.
- `rectified-original-grid-2021-calibration.json`: calibration for batch processing.

Batch transform, with fixed camera settings and source resolution:

```bash
python ptbatch.py rectified-original-grid-2021-calibration.json --input-dir frames --output-dir pt --format png
```

Reproducible no-GUI test with the provided 2021 image (if available):

```bash
python ptransform_extended.py original-grid-2021.jpg \
  --corners 671 603 2673 617 3024 1345 318 1343 --non-interactive
```

**Limitations:** The grid detector is experimental, validated on the included 2021 test image only. Extra printed markings, partial grids, low contrast or misleading periodic textures may produce a wrong count; always verify the suggestion and correct manually when necessary. Image geometry is bounded by an output-pixel safety limit and cannot cover a perspective horizon crossing the source image.
