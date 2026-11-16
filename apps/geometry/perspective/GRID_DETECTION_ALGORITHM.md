# Reference Grid Detection: ROI Profiles and Peak Counting

This document explains the **implemented** detection method in `perspective_core.py` (`reference_crop()` and `detect_grid()`) and its use by `ptransform_extended.py` (calibration JSON schema version **2**, October 2026). See [Extended Perspective Transformation](PERSPECTIVE_TRANSFORMATION_ALGORITHM.md) for the final full-image warp.

## What the detector determines — and what it does not

The detector proposes the **number of grid cells along X and Y** inside four user-selected *outermost* grid intersections. It does **not** measure cell size in mm/cm or determine absolute distance from pixel data. Cell dimensions default to **10 × 10 mm** and must be confirmed or changed separately by the user. The selected unit may be `um`, `mm`, `cm`, `m`, or `km` (default `mm`).

Example: 10 X-cells and 5 Y-cells with confirmed 10 × 10 mm cells means a reference rectangle of 100 × 50 mm, aspect ratio **2:1**. The same cell counts could correspond to a different physical size if different cell dimensions were entered.

## 1. Start with the four selected outer grid corners

The four points define a quadrilateral in the **original camera image**. They must correspond to the four outer grid-line intersections. The grid count is determined only from this reference **region of interest (ROI)**, not from the entire camera image or the black borders of the extended output.

Raw X/Y intensity projections of the uncorrected camera image are often poor for grid detection: perspective makes the grid lines slant across many rows or columns, smearing the response when pixels are averaged.

## 2. Perform a preliminary perspective correction of the ROI

The script maps the selected quadrilateral to a **1024 × 1024 px square** (`reference_crop(image, points, 1, 1, 1024)`). This is intentionally allowed to stretch the grid: at this stage, its physical width/height ratio is still unknown.

The preliminary warp aligns grid-line directions with the output X/Y axes. **Line count is invariant under this axis scaling** even when the initially square output turns square physical cells into rectangular pixels.

This small preliminary image is used **only for detection**. The final full-image warp is later recomputed from the original source with the user-confirmed dimensions, avoiding repeated interpolation of the final image.

## 3. Form two one-dimensional profiles

The current implementation first converts the rectified ROI from OpenCV BGR to **grayscale**:

```python
gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY).astype(np.float64)
profile_x = gray.mean(axis=0)  # mean over rows: one value per x column
profile_y = gray.mean(axis=1)  # mean over columns: one value per y row
```

Equivalently, for an ROI of width \(W\) and height \(H\):

\[
P_x(x)=\frac{1}{H}\sum_{y=0}^{H-1}I(x,y),\qquad
P_y(y)=\frac{1}{W}\sum_{x=0}^{W-1}I(x,y).
\]

Grid lines running vertically create localized features in \(P_x\); horizontal lines do so in \(P_y\).

> **Important:** Earlier diagnostic charts showed separate R/G/B channels, but the *current v4 detector* actually works with one grayscale profile per direction. Individual RGB-channel peak fusion is **not implemented**.

## 4. Remove slowly varying illumination

For each profile, the detector computes a smooth background with a one-dimensional Gaussian blur. Its odd kernel width is chosen from the profile length:

```python
window = max(9, (span // 8) | 1)
baseline = cv2.GaussianBlur(profile[None, :], (window, 1), 0).ravel()
residual = profile - baseline
```

This suppresses broad lighting gradients while retaining more localized grid-line responses. The implementation then applies a five-sample Gaussian smoothing kernel before finding peaks.

## 5. Detect both bright lines and dark lines

A grid line may appear as a **peak** or a **trough** depending on its brightness relative to the background. Both polarities are tested:

```python
for polarity in (1, -1):
    signal = cv2.GaussianBlur((polarity * residual)[None, :], (5, 1), 0).ravel()
    peaks, properties = find_peaks(
        signal,
        prominence=max(0.8, signal.std() * 0.35),
        distance=max(3, span // (maximum_cells * 2)),
    )
```

Multiplying the residual by −1 makes dark-line troughs into positive peaks. `scipy.signal.find_peaks()` uses **prominence**, not simply absolute grayscale intensity; a minimum separation prevents excessively close detections. The default `maximum_cells` is 150.

A subsequent prominence filter keeps only stronger candidates:

\[
\mathrm{prominence}\geq
\max(1.2,\ 0.23\times\mathrm{maximum\ prominence}).
\]

This is intended to reduce confusion from weak secondary markings. It is a heuristic rather than a universal grid classifier.

## 6. Treat ROI boundaries as known grid lines

Ordinary peak detectors typically cannot identify a peak exactly at the first or last profile sample. Instead, this tool makes an explicit assumption:

**The ROI starts and ends at the outermost grid lines in each direction.**

Thus a grid with \(N\) cells has \(N-1\) *internal* grid lines, plus two assumed boundary lines. For example:

| Direction | Cells | Expected internal lines | Boundary lines |
|---|---:|---:|---:|
| X | 10 | 9 | 2 |
| Y | 5 | 4 | 2 |

The code does not require detecting the boundary intensity maxima; the correctness of that assumption depends on the user's corner selection.

## 7. Test candidate numbers of cells for periodicity

For each axis and polarity, the implementation evaluates candidate cell counts from 2 up to `min(maximum_cells, span // 4)`. For a candidate of \(N\) cells across a profile of length \(L\), it predicts \(N-1\) evenly spaced *internal* line positions:

\[
q_j=j\frac{L-1}{N},\qquad j=1,\ldots,N-1.
\]

A detected line supports an expected position when it is within

\[
\tau=\max\left(3.5,\ 0.17\frac{L-1}{N}\right)
\]

pixels. The implementation then evaluates:

- **Recall:** fraction of expected internal line positions supported by at least one candidate peak.
- **Precision:** fraction of significant detected peaks that fall near at least one expected position.
- **Score:** `0.58 * recall + 0.42 * precision - 0.001 * N`.

It selects the highest-scoring candidate across both polarities. A detection is reported as `reliable=True` only if:

- recall ≥ **0.75**;
- precision ≥ **0.68**;
- at least **2** expected internal positions are supported.

Otherwise that axis returns `cells: None, reliable: False`. Consequently **`None` does not mean no peaks were seen**; it means that no candidate grid passed the reliability requirements. Also, because at least two supported internal lines are required, grids with very few cells may not be automatically accepted even when visually obvious.

The result includes the estimated cell count, whether it is reliable, the number of matched internal lines, support/precision values, and which line polarity (`bright` or `dark`) won.

## 8. Ask the user to confirm or correct

Example interactive sequence:

```text
ROI grid detection (boundary lines assumed at outermost edges):
  X: 10, reliable=True
  Y: 5, reliable=True

Reference grid count (no physical size inferred from the image):
  Suggested grid: 10 x 5 cells
Accept detected grid cell counts? [Y/n]:

Grid unit (um/mm/cm/m/km) [mm]: cm
Grid cell width (cm) [1]:
Grid cell height (cm) [1]:

Reference grid calibration:
  Grid cells: 10 x 5
  Cell size: 1 x 1 cm
  Reference size: 10 x 5 cm
  Aspect ratio (W/H): 2
Accept calibration? [Y/n]:
```

If detection is incomplete or the user rejects the proposed counts, the program requests corrected values. Accepted values determine the final homography; the detector never silently supplies physical dimensions. Confirmation and detection results are also saved in calibration JSON.

## 9. Apply the confirmed geometry to the whole image

Once counts and physical cell sizes are confirmed, the tool recalculates a **new homography from the original image**, using the confirmed reference aspect ratio. It uses the extended output-bounds algorithm documented in [Extended Perspective Transformation](PERSPECTIVE_TRANSFORMATION_ALGORITHM.md).

The output is not limited to the ROI: the same projective mapping is extended to the full source image. A separately saved `*-reference` image shows only the selected, correctly proportioned reference area.

## Memory and computational considerations

- Grid detection uses one small **1024 × 1024** rectified ROI, not a giant full-image canvas.
- The mean intensity projections reduce it to two short 1D arrays.
- The source image is warped **once** for the final full-resolution output.
- For a batch of images, `ptbatch.py` **does not rerun grid detection**; it reads an already confirmed calibration and processes images individually.

## Limitations and possible future work

The current algorithm is a **heuristic tuned against the available grid test case**, not a general-purpose guaranteed grid detector. It can struggle with very weak lines, extra periodic markings, obstructions, low contrast, uneven line spacing, or imperfectly selected corners. It currently averages grayscale intensity and scores roughly equal spacing after a preliminary perspective warp. It does not perform RGB-channel fusion, confidence calibration against a broad dataset, or iterative refinement of the corner coordinates.

A natural future extension would be diagnostic plots of the two ROI profiles showing detected peaks and the fitted grid, plus optional color-channel analysis. **These are suggestions, not features of the documented v4 implementation.** Manual correction remains the fallback if the detector cannot establish a reliable count.

## Implementation pointers

| Operation | Source |
|---|---|
| Corner selection and acceptance dialogue | `ptransform_extended.py` |
| Normalized temporary ROI | `perspective_core.py`: `reference_crop()` |
| Grayscale profile extraction and periodicity scoring | `perspective_core.py`: `detect_grid()` |
| Final full-image geometry | `perspective_core.py`: `create_geometry()` |
| Calibration JSON generation | `ptransform_extended.py`: `main()` |

See also [Extended Perspective Transformation](PERSPECTIVE_TRANSFORMATION_ALGORITHM.md).
