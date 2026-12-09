# WYSIWYG brightness agreement

## Implemented capture path

Verified LIVE and still share the full-size RGB888 main stream,
sensor mode and Picamera2 configuration. Each main frame passes the existing
StillCapture freshness and control checks. Only its display copy is resized. RGB/GRAY analysis uses
original 8-bit pixels before overlays. Exposure is not shortened by a preview FPS
target. Requests beyond mode/FrameDurationLimits and manual exposure read back too
short are rejected under the original tolerances.

FAST is the default and displays RGB lores from the same configuration. It
refreshes lores statistics at roughly 5 Hz and observes camera readback as
controls take effect. Space/Enter displays a settled full-size main reference
for explicit approval. S also does this if `--save-reference` is active. The
approved main reference and the subsequent fresh, settled main still are the
inputs to WYSIWYG. Lores is for framing and exposure adjustment.

Space/Enter retains exactly the displayed frame record as reference; a newly
completed background preview may be discarded. The fresh still is compared with
the active region in matching native main coordinates. A differing selected save
region is also checked. Neither image is altered by comparison. `--save-reference`
writes the full main reference PNG for manual acceptance. S can save the same
accepted still later without another camera request. P holds or resumes the live
view. A paused Save preserves the current source stream and its metadata. FAST
paused saves use lores pixels.

Manual EXP/AG/WB are verified from the request. AE/AWB may change imaging between
requests. K/`--lock-controls` visibly freezes all three; W/K or `--awb-lock`
freezes WB alone. DigitalGain, AfState, ColourGains, available color matrices and
other returned metadata, stream color space and sensor mode remain in the record.
Missing ISP readback is never treated as verified actual state.

Display/save rotation follows cropping. R, T and histogram settings retain original
data. S's optional `-reference.png` is full main in the saved orientation. Restore
both images to native orientation with `np.rot90(decoded, rotation_cw_degrees // 90)`
before applying native ROI coordinates. The measurement driver's
`reference-main.png`/`same-request-lores.png` remain native even with `--rotate`.

## Metrics and acceptance thresholds

GRAY/Y is OpenCV COLOR_BGR2GRAY on encoded 8-bit pixels; DN is an integer level
0–255. Both frames record mean, median, p05/p95, 256-bin GRAY histogram, RGB channel
means and low/high clipping fractions. The difference histogram has 511 bins,
−255…255. Histogram distance is 1D Wasserstein distance from absolute cumulative
distribution differences.

| Metric | Maximum difference |
|---|---:|
| GRAY mean and median | 3 DN |
| Dark p05 and bright p95 levels | 4 DN |
| Each RGB channel mean | 4 DN |
| GRAY histogram Wasserstein distance | 3 DN |
| Low/high clipping fraction change, each | 1 percentage point |
| Pixelwise absolute GRAY difference p95 | 16 DN |

These provisional engineering thresholds assume a stable stationary target.
3–4 DN is about 1.2–1.6% of full code range. The pixel bound permits more noise;
clipping limits reveal saturation differences hidden by similar means. Constants
are recorded in each comparison. Validate these bounds against actual measurement
requirements using real image pairs.

`deviation` means any bound was exceeded. It does not distinguish flicker, target
motion, noise and ISP changes. Inspect images and request metadata. JPEG compression
and physical display brightness/color calibration need separate assessment.

## Existing evidence and limits

| Input / check | Result |
|---|---|
| Synthetic RGB image compared with itself | All differences zero, within limits |
| 8×8 black vs uniform 18 DN | Mean difference 18 DN; 64 pixels in difference bin +18; deviation |
| Simulated IMX477/IMX708 protocols on Windows | Main reference, same-request lores, fresh PNG still and comparison JSON generated/checked |
| Actual IMX477 v0.1.2 reference/still pairs | Pending; no qualifying hardware run |
| Actual IMX708 v0.1.2 reference/still pairs | Pending; no qualifying hardware run |
| Display brightness/color calibration | Pending |

Previously reported v0.1 headless IMX477 33/33 and IMX708 36/36 results (the latter
after AG=2 correction) are historical input. V0.1.1 headless capture reportedly
returned 0 for both; an initial IMX477 GUI showed LIVE/histogram. They do not
replace v0.1.2 hardware acceptance.

## Reproducible hardware procedure

Use stable lighting, a fixed target/focus and neutral gray beside dark/bright
areas. Flicker or continuous AF can increase pair differences. The IMX708 driver's
default lens position is 1 D; select a suitable `--lens-position`.

`tests/rpi_imgcheck/wysiwyg_acceptance.py` defaults to 30 pairs/camera: five shutter
times × AG 2/4 × three repetitions. `--shutters`, `--gains`, `--repeat`,
`--awbgains`, `--sensor-mode`, `--lens-position` select reproducible subsets. Mode
bounds are checked through the actual application. `inconclusive chart` marks
GRAY p95−p05 <24 DN or ≥80% clipped pixels. Adjust lighting/filtering between
subsets when needed, keeping it stable within each pair.

For each pair the driver obtains main/lores from one accepted CompletedRequest,
resizes main to lores with INTER_AREA and compares them. It reports aspect ratio
and available per-stream ScalerCrop geometry. Lores deviation is diagnostic and
does not decide main-path acceptance.

It then captures a fresh main still through the application, compares the reference
and verifies saved PNG pixels. `--display` presents the reference using the same
renderer and waits for Enter before capture; this needs a verified HighGUI session.
Headless `reference_presented` is false. Test continuous manual LIVE with the actual
application and `--save-reference`.

Outputs include `results.json`, per-case `reference-main.png`,
`same-request-lores.png`, `same-request.json`, still PNG and metadata. Main reference
has no overlays. Presented references and manual LIVE acceptance are needed to
qualify the display path. See [transfer and hardware commands](LAITETESTIT.md).
