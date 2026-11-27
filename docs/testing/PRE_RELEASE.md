# SPi pre-release scientific and installation contracts

See the [79-command version and grayscale ledger](../installation/APPLICATION_VERSIONS.md)
and the [platform matrix](../installation/PLATFORM_MATRIX.md). Camera tests in the
matrix describe the named sensor, application version and data path. Installation
and diagnostics establish deployment, interpreter and payload integrity.
They are separate from operator acceptance of a scientific measurement.

## Scientific intensity

The default scientific intensity is `GRAY = (R + G + B) / 3` in the input's
digital units. Average in floating point before rounding. In particular,
three uint8 or uint16 planes must be promoted before summing. OpenCV's default
colour decoding supplies 8-bit BGR, even for a deeper input. RGBmean reports the
three channel means and their arithmetic mean to ten decimals. RGBXY averages
down rows for X and across columns for Y, and its CSV precision is 0.001 DN.
Imgprof converts decoded 8-bit RGB to float before the arithmetic pixel mean.
Mgiprofile uses the native 8/16-bit decoded PNG and divides by 255/65535 before
averaging; RGB alpha is ignored. Its first dimension is zero-based X and
`frames.csv` identifies the original filename for each ordinal column.

The established exceptions below have different scientific or display meanings.

| Application | Method and bit depth | Effect of replacing it with the scientific mean |
|---|---|---|
| rgb-histograms.py | Historical 8-bit OpenCV video-luma proxy (0.299 R, 0.587 G, 0.114 B, quantized) for its separate BW histogram and threshold counts. R/G/B histogram bins are independent. | BW bins, plots and low/high counts would differ. The validated reference defines this historical exception. |
| rgbsplit.py | Separate tinted channels plus a historical OpenCV-weighted 8-bit BW rendering. bw-rgbsplit produces independent native-depth channel planes. | The BW image changes; RGB reconstruction is independent of this rendering. |
| grayness.py | Three 256-bin unnormalized marginal 8-bit histograms and mean squared difference between their counts. Threshold 2000 in the original count-squared scale. | Equal marginals do not imply R=G=B per pixel. The score depends on image size and bin populations. The revised message describes the observed distributions. |
| cam-imgcheck 0.1.3 | Validated 8-bit OpenCV conversion for the legacy GRAY histograms, exposure/photometry and WYSIWYG comparison, and the internal focus metric. | Changes existing reported levels and thresholds. The private bundle and its autofocus state machine retain the accepted source hashes. Relabeling or offering an arithmetic histogram would need independent validation. |
| autoexp-rpi.py, autoexp-usb.py | OpenCV 8-bit exposure brightness, clipping and related ROI diagnostics. These are camera-control objectives. | Changes the exposure selected on coloured targets and invalidates the previously tested calibration thresholds. |
| roi-sharpness-rpi.py, campreview-usb.py | OpenCV 8-bit grayscale for Laplacian focus/preview measurement; an optional monochrome display conversion is also available in USB Preview. | Changes contrast weights in the focus score and can change lens selection. |
| ROI camera editors and ROI select | Weighted grayscale where requested for the view or image export. The ROI JSON coordinates are independent of that choice. | Changes rendered/exported pixels. Use the colour acquisition as the scientific source. |
| Perspective core, fiberangle.py | OpenCV grayscale for feature projection, fibre tracing and threshold/edge operations. | Can move detected points and fitted geometry. |
| Camera, Timelapse and Recorder shared paths | Weighted grayscale when used for monochrome preview or the selected motion detector. Recording and metadata use the configured pixel format. | Trigger thresholds and views may change. |
| build_maps.py | Numeric maps stack the input R/G/B/BW profiles. Optional RGB heatmap uses weighted BT.709 display intensity on the rendered 8-bit image. | Only the optional colour visualization would change. |

Run `tests/test_scientific_profiles.py` for asymmetric RGB evidence and
`tests/test_historical_colour.py` for channel order, native-depth planes,
equal marginal distributions and unchanged histogram methods.

## RGBXY interchange

RGBXY 2.1.1 writes contiguous zero-based pixel locations in saved orientation.
Use `x,R,G,B,BW`, `y,R,G,B,BW` or the producer's advertised RGB-only or BW-only
layout. Ratios and peaks require RGB with optional BW. MAD/MSD requires all four
channels. Maps accept any canonical layout and require a common axis, layout
and coordinate grid for the entire batch. Select one input sequence with
`--pattern` when a directory has unrelated CSV files. Readers reject legacy
headerless BGR, reordered columns, nonfinite/invalid values and wrong-axis files.
The latest CSV reader preserves the numerical profiles for canonical inputs.

## ROI migration

`roi-ini2json.py /path/to/roi.ini` reads semicolon-separated legacy records
(another delimiter can be chosen). Supply the eight integer `img_*` and `crop_*`
boundary fields. The upper/right legacy endpoints are exclusive in the source
coordinates, so subtract the image origin and store inclusive endpoints in ROI
JSON 1.0. `roixy.ini` supplies width, height, roi_x0, roi_y0, roi_w and roi_h as
comma-separated key/value rows. Write to `roi.json` alongside the file. Preserve
original bytes. A directory with both types needs an explicit file selection.
The converter refuses missing, fractional or duplicate required coordinates.

ROI Sharpness 1.5 keeps its manual rectangle, `--roi`, `--roi-file`, R toggle,
CSV metadata and hardware/software autofocus. It starts in manual mode. The
JSON is authoritative and requires matching resolution by default.
`--roi-relative` permits the same aspect ratio, rounds the normalized origin and
size independently, and still validates bounds and the focus tool's 16×16
minimum. Some old jobs rounded each endpoint independently. For example, for an
original 100×100 reference and an exclusive rectangle (11,13)–(31,35), JSON
maps to (17,20)–(47,53) at 150×150. To reproduce the historical manual rectangle
(16,20)–(46,52), start with `--roi 0.11,0.13,0.20,0.22`. Preserve the actual
stream orientation and verify geometry on a saved reference. The JSON geometry
itself is unchanged.

## AWB trial analysis

The four trial analysis tools accept archived `awbgains-trials-*.csv` and
current `awbgains-*-trials.csv` from Raspberry Pi. Use explicit table paths
when the working directory contains unrelated series. Expect finite positive
`rgain_opt,bgain_opt` estimates of dimensionless R/B gains. Acquisition hand-off
should use the applied values verified in the current run's summary. The USB
calibration uses a camera white-balance temperature control in kelvins and does
not record equivalent optimized R/B gain pairs. A neutral-looking USB RGB patch
or a matching kelvin value cannot be used as that estimate.

`awbgains-hypom.py --paired A.csv B.csv` requires matched observations in their
existing row order, equal sample counts and equal trial identifier order if
both tables have IDs. An operator must establish matching experimental units;
a repeated index or equality of lengths cannot establish pairing. The
coordinate decision retains the historical unadjusted channel criteria.
KS retains the Euclidean pair-distance distribution and reports D and nominal
p. Distances within each sample reuse observations, so the usual independent
two-sample KS significance interpretation is inappropriate. Shapiro–Wilk
requires at least three trials. The plotter uses each trial set's actual count.

## Measurement time

| Producer or analysis | Timing contract |
|---|---|
| CSI Timelapse | Images CSV maps filename, serial number and cycle to host monotonic relative acquisition/arrival fields and wall time. Per-frame CSI metadata records the sensor timestamp in ns when available. |
| USB Timelapse | Images CSV maps filename to host `frame_received_s`; keep the scheduled interval and failed-attempt rows separately. USB receipt is a host-observed event, not a sensor exposure timestamp. |
| LE and Full | Original frame presentation times live in the recorded stream; available provenance and clock references are in recorder sidecars. FFV1 workflows must use the actual stream and accompanying records. |
| vid2pic 1.2.1 | `frame_file`, original integer `source_pts` and rational `time_base` are authoritative. `time` is the rounded relative-seconds convenience column. An absolute epoch is only available with suitable recording metadata. Preserve the original CSV, video and PTS file. |
| RGBmean and MAD/MSD | Pass `--timestamps /absolute/path/to/records.csv`. RGBmean resolves the image filename, MAD/MSD the profile's originating image stem. Exact sets, unique keys and strictly increasing times are required. Vid2pic is read from the original rational PTS and CSV seconds are checked against that source. The MAD/MSD result time is the second frame of each pair. Conflicts are errors. |
| RGB derivative and RGB graph tools | Use the timed RGBmean CSV directly. The derivative divides by the observed adjacent time differences. Use an explicit nominal interval only for a deliberate alternative time basis. Row-window smoothing remains indexed by observation and does not resample uneven intervals. |
| RGBXY, spatial maps, mgiprofile | Single-frame X/Y coordinates are spatial. Stack order and MGI renderings are ordinal; use each originating filename or frame number to join the corresponding original timing records. MGI plots do not display metric elapsed seconds on the frame axis. A direct metric-time plotting interface is separate future work. |

With no recorded time input, the analysis index is an ordinal. Explicit `-i`
selects a nominal interval. For physical acceptance, record which timing source
was used. Keep the measurement-relative seconds, exact original PTS and time
base, and actual absolute time when available. Do not derive them from FPS.
