# Extended Perspective Transformation: Algorithm and Geometry

This document describes the implementation in `ptransform_extended.py`, `perspective_core.py`, and `ptbatch.py` (calibration JSON schema version **2**, October 2026). It is intended for users who want to understand the mathematics and the image-processing workflow, not just run the command-line tools.

## Goal and scope

Four points identify the **outer corners of a rectangular reference grid** in a photograph. The software uses those correspondences to calculate a planar **homography** and applies that *same transformation beyond the reference quadrilateral*, to the entire source image. Areas in the rectangular output with no corresponding source pixels remain black.

This tool does **not** correct lens distortion, estimate 3D geometry, or infer physical distances from pixels alone. It assumes the subject to be rectified lies on one plane and that the camera/viewpoint and image dimensions remain unchanged when reusing a calibration.

## 1. Select and order the reference corners

The user clicks four outer grid intersections. `order_corners()` orders the points as:

1. top-left (TL),
2. top-right (TR),
3. bottom-right (BR),
4. bottom-left (BL).

The current ordering heuristic sorts by image `y` and then by `x`; it is intended for **roughly image-aligned grids**. It validates that the four points are distinct, finite, and form a convex quadrilateral. Very strongly rotated grids may require a more general corner-ordering method.

The grid detector uses these corners as the **assumed boundary lines** of the reference grid. They must correspond to actual outermost grid-line intersections, not arbitrary points just outside the grid.

## 2. Establish the physical reference rectangle

The reference grid stores the number of cells in each direction, the cell dimensions, and a unit (`um`, `mm`, `cm`, `m`, or `km`). For example:

- 10 cells in X and 5 in Y;
- each cell 10 × 10 mm;
- reference width 100 mm and height 50 mm;
- reference aspect ratio 2:1.

Cell **counts** may be proposed by the ROI-based detector described in [Grid Detection Algorithm](GRID_DETECTION_ALGORITHM.md), but **physical cell sizes are not determined from the image**. The default is physically 10 × 10 mm; choosing `cm` displays that default as 1 × 1 cm. The user confirms or changes the values.

The software converts dimensions to millimetres and creates destination-corner coordinates in a convenient intermediate scale of 10 pixels/mm:

\[
(0,0),\quad (W,0),\quad (W,H),\quad (0,H),
\]

where \(W=10\,w_{\rm mm}\) and \(H=10\,h_{\rm mm}\). This intermediate scale is **not** the requested final output resolution; it is rescaled later.

## 3. Compute the homography

`cv2.getPerspectiveTransform()` computes a 3 × 3 matrix from the source and destination corner correspondences:

\[
\begin{bmatrix}x'\\y'\\1\end{bmatrix}
\sim
\underbrace{\begin{bmatrix}
h_{11}&h_{12}&h_{13}\\
h_{21}&h_{22}&h_{23}\\
h_{31}&h_{32}&h_{33}
\end{bmatrix}}_{H}
\begin{bmatrix}x\\y\\1\end{bmatrix}.
\]

Explicitly,

\[
x'=\frac{h_{11}x+h_{12}y+h_{13}}{h_{31}x+h_{32}y+h_{33}},\qquad
y'=\frac{h_{21}x+h_{22}y+h_{23}}{h_{31}x+h_{32}y+h_{33}}.
\]

The matrix describes a transformation of a plane: it is **not limited to the area inside the four selected points**. Extending it to the whole source image is the central purpose of the tool.

## 4. Determine an output rectangle for the full source image

In default `extended` mode, `full_image_bounds()` projects the **four outer corners of the source image** using the reference homography, then computes the minimum and maximum X/Y coordinates of the transformed corners. These give an axis-aligned bounding rectangle in rectified coordinates.

The function adds a translation

\[
T=\begin{bmatrix}1&0&-x_{\min}\\0&1&-y_{\min}\\0&0&1\end{bmatrix}
\]

so the output rectangle starts at pixel coordinate (0,0). The extended homography is \(H_e=TH\).

**Perspective-horizon check:** the projective denominator is

\[
d(x,y)=h_{31}x+h_{32}y+h_{33}.
\]

If its zero line crosses the image, the projected region can become unbounded. The code tests transformed corner denominators and rejects a horizon crossing (or near-zero denominator) instead of attempting a huge output allocation. This is a deliberate restriction of the automatic full-image bounding method.

An alternative `reference` mode transforms only the selected reference rectangle; the default is `extended`.

## 5. Apply the requested *final* output width

`--output-width-px` (default **1600**) specifies the width of the **final saved output image**, not the size of the selected reference area. The height is computed from the extended bounding rectangle without independently stretching X and Y:

\[
s=\frac{\mathrm{output\_width\_px}}{\mathrm{natural\_width}},\qquad
\mathrm{output\_height\_px}=\left\lceil s\,\mathrm{natural\_height}\right\rceil.
\]

The homography becomes

\[
H_{\mathrm{out}}=
\begin{bmatrix}s&0&0\\0&s&0\\0&0&1\end{bmatrix}H_e.
\]

Uniform scaling preserves the calibrated reference aspect ratio. Portrait and landscape results use the same procedure; no orientation switch is needed.

To prevent accidental oversized outputs, the implementation rejects images exceeding `MAX_OUTPUT_PIXELS = 60_000_000` by default. This limit can be overridden with `--max-output-pixels`, subject to available system memory.

## 6. Warp directly to the final image

The image is resampled **once**, directly from the original source:

```python
output = cv2.warpPerspective(
    image,
    output_homography,
    (output_width_px, output_height_px),
    flags=cv2.INTER_LINEAR,
    borderMode=cv2.BORDER_CONSTANT,
    borderValue=(0, 0, 0),
)
```

Black borders are expected where the destination has no source-image data. They are not an error and need not be cropped.

### Why this version uses less memory

An older implementation generated very large, approximately five-times-width and five-times-height intermediate images, then analyzed/cropped them. In this implementation, **bounding-box geometry is computed from points**, without generating those expanded canvases. The full-resolution resampling allocates only the actual final output image (plus OpenCV's normal working memory). Consequently, RAM use primarily depends on input size, final output size, and channel depth, not on an arbitrarily oversized temporary canvas.

## 7. Save the reference-area image separately

Besides the extended image, `ptransform_extended.py` saves `*-reference.png` (or the same suffix as a custom output). This is a separate perspective-corrected image containing **only the selected reference quadrilateral**, using the confirmed physical aspect ratio. Its width is capped for preview and its pixel count is limited to 12 million; it does not replace the extended transformation.

The **preliminary** ROI used for grid detection is different: it is a 1024 × 1024 image made solely to count grid lines, before the correct physical aspect ratio is established.

## 8. Reuse the calibration for batch processing

The interactive tool writes a `*-calibration.json` file (schema version 2) containing:

- source image size;
- ordered reference corner coordinates;
- confirmed grid counts, cell sizes, and unit;
- grid-detection estimates and confirmation status;
- output mode, final dimensions, and output homography;
- reference image filename and a flag indicating that lens distortion correction was not applied.

`ptbatch.py` reads the JSON and applies the saved output homography to each input image **one at a time**. It rejects images whose dimensions differ from those in the calibration. Images also need unchanged camera positioning and planar geometry; matching pixel dimensions alone does not guarantee that the same calibration remains valid.

Example:

```bash
python ptransform_extended.py grid1_8x8.jpg
python ptbatch.py rectified-grid1_8x8-calibration.json \
    --input-dir frames --output-dir pt --format png
```

## Limitations and validation

- Rectification assumes a **planar scene** and a correct rectangular reference.
- The current corner-ordering heuristic is not designed for arbitrary, extreme rotations.
- The method does **not** correct lens distortion.
- The four clicked grid corners and the confirmed physical aspect ratio determine geometric accuracy; an incorrect ratio makes squares become rectangles.
- Projective horizons crossing the source image are rejected in full-image bounding mode.
- Black output regions are valid; they represent areas not covered by the source image.
- The implementation has been exercised on the available historical grid example; test against independent reference geometry when measurement accuracy matters.

## Implementation pointers

| Operation | Source |
|---|---|
| Four-point selection and calibration prompts | `ptransform_extended.py`: `select_points()`, `main()` |
| Corner ordering | `perspective_core.py`: `order_corners()` |
| Reference homography | `perspective_core.py`: `reference_homography()` |
| Full-image bounds and horizon check | `perspective_core.py`: `full_image_bounds()` |
| Final sizing and uniform scale | `perspective_core.py`: `create_geometry()` |
| Single-pass resampling | `perspective_core.py`: `warp()` |
| Saved-calibration batch application | `ptbatch.py` |

See also [Grid Detection Algorithm](GRID_DETECTION_ALGORITHM.md).
