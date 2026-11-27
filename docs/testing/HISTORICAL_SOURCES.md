# Public source provenance and the imaging coursework

This historical evidence describes the inventory pilot. The [current selection](../installation/PLATFORM_MATRIX.md) determines installation availability. The [final disposition](HISTORICAL_INVENTORY.md) lists the retired commands.

Inventory date: 27 November 2026. The public repositories and named course
source were checked against the 67-command starting catalog. Scientific
validation of new commands is described below. A–F have the meanings in the
[main inventory](HISTORICAL_INVENTORY.md). An F entry identifies the scope boundary; no research datasets
or excluded source are part of the distribution.

## Public repository survey

GitHub's public owner listing returned 11 repositories. The table reports the
public trees used as sources. A Git object ID pins a source even if a branch
is subsequently updated.

| Repository | Inspected material and decision |
|---|---|
| [rpi-camera, 9e8336d](https://github.com/kmiikki/rpi-camera/tree/9e8336d355116e251e4dc71a2dbbc60c20a28cbf) | Main historical source. Per-program decisions in the suite inventory. Repository MIT, subject to the per-file third-party notices. |
| [ratcv, a41f2e8](https://github.com/kmiikki/ratcv/tree/a41f2e87fbcf4b8af4f7a2a85c99ce0732d3189c) | MIT, © 2022 Kim Miikki. Inspected the code tree of this test-strip imaging framework. Two generic post-processing programs and two compact plot integrations are described below. The repository's example videos are not distributed with SPi. |
| [scientific-imaging, 73fb806](https://github.com/kmiikki/scientific-imaging/tree/73fb8067f9649a2d7fdbf38b9e4749aa1fd9cad4) | Public source tree checked against the local development tree by path. All public Python/shell entry paths under apps/ and legacy/ are present locally. Use the local validated implementation and its per-file license. |
| [rpi-images, 3fb2749](https://github.com/kmiikki/rpi-images/tree/3fb2749e4bcd096b1c230cea77e759b7356a049b) | Installation profiles, existing environments and payload lifecycle. Existing dependency and deployment project; no separate image-analysis command found. |
| [pchip-onset-analysis, ce30cb4](https://github.com/kmiikki/pchip-onset-analysis/tree/ce30cb4a04607a7b8fb328b214ef71856a19cd68) | Generic mad-analysis/rgbxy-masd.py is already represented by the validated SPi MAD/MSD command (A). The repository name in its bundled MIT notice records attribution. All onset-specific PCHIP, MGI/FBRM, regression, gallery, batch and publication code is F. |
| [data-tools, 16887bc](https://github.com/kmiikki/data-tools/tree/16887bc4dcbfa8e22a0d8366f152f792647dd31c) | F. Signal processing, general XY interpolation, onset workflows and humidity/sensor tools. |
| [scientific-python](https://github.com/kmiikki/scientific-python), [sensors](https://github.com/kmiikki/sensors), [serial-debug](https://github.com/kmiikki/serial-debug), [srtools](https://github.com/kmiikki/srtools), [uhexdump](https://github.com/kmiikki/uhexdump) | F for program integration. The first provides the existing scientific runtime; the others are instrumentation, serial debugging, system rescue and hex inspection respectively. |

## RATCV program decisions

| Historical tool, version and class | Input, computation and outputs | SPi decision, platforms and limits |
|---|---|---|
| [acropwin.py 1.0](https://github.com/kmiikki/ratcv/blob/a41f2e87fbcf4b8af4f7a2a85c99ce0732d3189c/python/acropwin.py) — F | RATCV-specific strip-window detector. | External reference only. |
| rgbxy-panalyze.py 1.1 — D | Reads sorted X or Y spatial profile CSVs (coordinate,R,G,B[,BW]); the single-profile rgbxy-peaks.py returns all extrema, but does not implement this series vote. Take the first qualifying peak and valley for each frame/channel, choose the polarity present in more frames independently per channel (ties choose valleys). Height = prominence × relative height. AUC = absolute, rounded trapezoidal area of original signal between rounded width boundaries, right-exclusive. `-s/-i/-u` define the time axis, `-d/-p/-w/-r` control the detector, `-x/-y` control display limits. | Integrated 1.1.1 on Pi/Linux/Windows. Outputs RGB-peaks-heights.png, RGB-peaks-areas.png and aligned RGB-peaks-heights-ratios.png under peaks/. No input-image ROI or numeric CSV output in the source program. Joins ratio measurements by frame when maxima/minima are missing in different channels (historical positional division could pair different frames). Rejects mixed X/Y input. No scikit-learn runtime needed; SciPy trapezoidal integration matched the legacy AUC on the tested inputs. |
| rgbxy_3in1.py, no declared version — D | Takes an image and its X-directed rgbxy-iratios CSV. Draws the correctly ordered original RGB image with its raw mean R/G/B curves and dashed R/G and R/B curves. Both ratios share the same joint minimum and maximum; scales jointly to 0–255. Integer X is the original left-to-right pixel column, Y increases downwards. Single input pair per invocation; no crop or channel reversal. | Integrated as 1.0 (first explicit SPi version) on Pi/Linux/Windows. Writes `<image>-img.png`. Validates X positions, width, finite values and undefined constant scaling. Optional interactive display; `-f` controls the legend. |
| rgbxy-iratios.py 1.1 — C | Relative to the rpi-camera 1.0 version, the RATCV version adds a 6.4×2.4 inch wide layout and tight bounding boxes. Same row-by-row ratio formula and source channel ordering. | Restored the `-wide` switch in the existing SPi command, version 1.1.1. Prior default geometry, numeric output and zero-denominator policy are preserved. |
| rgbxy.py, rgbxy-peaks.py — A | The RATCV files match the rpi-camera files byte for byte. | Existing validated SPi entry points. |
| autocrop.py, cropmargins.py, mapgains.py, roi-aselect.py, roi-manual.py, roi-picture.py — duplicate source | Same bytes as the rpi-camera scripts, covering intensity crop, margin crop, camera gain mapping and saved/interactive rectangles. | One inventory entry and decision for each in the main survey. RATCV copies add no command. |
| gtlvideo.py 1.2 — duplicate family | Same advertised interactive time-lapse video workflow as the rpi-camera edition. RATCV's copy differs in textual layout and has no second timelapse measurement method. | Keep the rpi-camera family decision; no RATCV-specific executable. |
| testlines.py 1.1 — C | A newer variant of the rpi-camera gradient-line calibration image generator. The RATCV edition adds a 6.4×2.4 inch wide figure option. | SPi 1.1.1 restores `-wide` in the same command, leaving the line placement, colours, CSVs and template-derived test image intact. |
| rpi/camerainfo.py, inputs.py, inputs2.py, roi.py — E as separate commands | Import helpers for camera capabilities, prompt validation and legacy ROI configuration. | External historical sources only. Current programs use the camera backend, shared ROI JSON tools and SPi’s cli_input module. |

The four generic commands process ordinary image rasters or RGBXY profile tables. Their imports were checked for camera and legacy ROI helpers, including dynamic import paths. Their runtime dependencies are NumPy and Matplotlib, plus SciPy for peak tracking and OpenCV for images in the overlay and line generator. The MIT license of these programs is retained at
[ratcv-MIT.txt](../../apps/analysis/color/ratcv-MIT.txt). Every numerical
measurement here concerns image processing. The bench did not establish
assay sensitivity or diagnostic performance.

### Reproduction and measured agreement

Run these commands from the indicated data directory using the installed
commands. `rgbxy.py` and `rgbxy-iratios.py` log their actual output directories.

```sh


rgbxy-iratios.py -wide x-0001.csv
testlines.py frame.png -r -g -dec -wide
python -B tests/test_ratcv_analysis.py -v
```

The immutable RATCV scripts from the linked commit and the new commands ran
on identical inputs. Matplotlib line data from the three time-series figures
contained 48 X/Y coordinates (three frames, three channels and two ratios).
The maximum absolute difference was 0. On an accepted, saved tr2 IMX708 PNG,
the five overlaid curves contained 12,800 X/Y coordinates and the maximum
absolute difference was 0. The curves were compared using unequal R, G and B
and the same joint normalized range. Actual PNG outputs were decoded separately.

The checked-in tests cover axis mismatch, scientific parameters, AUC, frame
order, joint normalization, and the effect of selecting the wide plot layouts.

On three saved tr2 IMX708 PNGs the current RGBXY command produced X/Y
profiles. The X series generated all three peak-tracking graphs. Passing
the first saved X profile through the current internal-ratios command
and overlay command produced a decodable plot. On that image both wide
plot integrations also ran against their RATCV originals. All three
CSVs (spatial ratios, line positions and RGB template differences) and
the patched image matched byte-for-byte across original wide, SPi normal
and SPi wide. The RGB ratio plot was 1920×1440 normally and 1716×744
wide. The RGB line-difference plot was 1920×1440 normally and 1716×782
wide. The decoded pixels in both wide figures matched RATCV exactly.

### Established command input migration

Three retained commands and two subsequently retired commands were run from the preceding Ubuntu test package
and the candidate against identical CSV files and supplied terminal choices,
with PYTHONPATH unset. The controlled spectral scan came from the previously
validated 208-frame image series. The RGB and XY smoothers were exercised
with a two-sample moving average. Both interactive time-lapse plotters
rendered their graph sequences. Byte comparison of the four output CSVs
found 907 matching bytes across 30 data rows. All 20 decoded figures were
pixel-identical (39,527,040 pixels). The retained aspectrum.py, rgb-sgraph.py and xy-sgraph.py accounted for 14 plots and all four CSVs. The remaining six plots were from the now retired tlgraphs-rgb.py and tlgraphs-xy.py during inventory. The retained implementations use the established shared cli_input module.

## Imaging coursework

The named mgiprofile 1.0 course distribution is byte-identical to the
[retained reference](../../reference/mgiprofile/mgiprofile_1.0.tar.gz).
DESCRIPTION identifies Kim Miikki as author and copyright holder and sets
MIT + file LICENSE. The extracted local course project also has post-archive
working copies; the archive is the scientific comparison baseline.

| Source and class | Scientific equivalence and disposition |
|---|---|
| read_png_matrix, mgi_profile, mgi_from_dir and scale_image; R 1.0 — B | Same documented channel means, 8/16-bit normalization, alpha handling, deterministic PNG order, X-by-frame matrix and scaling in the standalone mgiprofile.py 1.0. R source remains archived, Python CLI is available on all three systems; see [validation](COLOUR_ANALYSIS.md). |
| visualize_single_profile, visualize_mgi_heatmap, visualize_mgi_waterfall, visualize_mgi_persp and demo.R — C (presentation), B (measurement) | `mgiprofile.py --plots` makes corresponding profile/heatmap/waterfall/surface views. Python export uses the normalized MGI axis. R perspective demo can show a 0–255 vertical scale and different viewpoint. Separate coursework 3d-profile.R demonstrates 1-based X, Z×255 and a blue–grey–red palette based on four-corner facet means. All scientific profiles remain available from the Python matrix; the legacy rendering is documented as a different display, not a numerically distinct analysis. No additional standalone installer command or R runtime. |
| open_manual and package scaffolding — E | R documentation viewer, package plumbing, teaching figures and examples stay with the reference. |

## BVI source and authorship

The initial 13 February 2025 commit records the Git author “joni kurki”. Its
message attributes the pre-existing work to Kim Miikki and describes
version control for Joni Kurki's subsequent work. That is evidence of
lineage. Specific file headers, independent licensed upstreams and explicit
file-level author grants establish the source SPi can distribute.
Neither the first nor the current BVI tree contains a repository-wide
license. The final tree is dated 20 October 2025. No files were changed in
the upstream repository. [First commit](https://github.com/Kurkijoni/bvi-nucleation-pipeline/commit/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b) · [Reviewed tip](https://github.com/Kurkijoni/bvi-nucleation-pipeline/tree/d8cdd423a866f331a737ee3c2573692f5756d741)

| BVI variant and source | Function, coverage and publication decision |
|---|---|
| rgb-histograms, rgbinfo, rgb-scatter, rgb-iratios, split/combine and grayness | The pilot already handles saved-image histograms and CSV-based RGB distributions/ratios. The new split/combine and grayness families use the independently licensed rpi-camera sources. Kim explicitly confirmed authorship of rgbinfo, rgb-scatter and rgb-iratios. See the [colour inventory](HISTORICAL_COLOUR.md) for channel orders, output files and validations. |
| rgbmean-unit, rgb-der | Separate author grants cover the first-commit sources and updates. The former converts the time axis in a saved mean-intensity CSV and is new here. The latter is an existing validated finite difference derivative. [Source and grant history](../../THIRD_PARTY_NOTICES.md) |
| calculate_differences.py (2024) and rgbxy-masd.py | The precursor reads sorted x-*.csv, omits the coordinate column, compares adjacent frames, averages absolute and squared differences independently for R/G/B/BW, labels time with `-s/-i/-u`, and writes differences.csv plus four channel/BW graphs. SPi's validated generic rgbxy-masd performs those measurements, supports X and Y, checks coordinates, writes rgbx-mad-msd.csv or rgby-mad-msd.csv and the same four kinds of plots. The first source identifies “Kim & GPT 4o”. SPi distributes the independently licensed generic tool only. [Scientific validation](COLOUR_ANALYSIS.md) |
| rgbmean.py, rgbxy.py | Later BVI versions selected filenames and changed graph suppression. SPi's existing RGBXY `-k 0` and `-no_image` cover numeric series and suppression. SPi RGBmean independently restores opt-in numeric filename selection. Attribution for the changes in the BVI branch stays with Joni; its later source is outside the grant. [Filename selection commit](https://github.com/Kurkijoni/bvi-nucleation-pipeline/commit/cc5e442) |
| roi-picture.py, roi-batch.py | BVI added an image path, previous rectangles drawn over the current experiment image, and arguments for the input, ROI and output locations. The source credits Alp Karakoc and Kim Miikki for roi-picture and the later branch records changes by Joni. The current ROI JSON tools cover selecting, reusing and batch-applying a rectangle. Showing several previous experiment rectangles together is a distinct historical feature. The BVI-specific GUI and its old INI handling are left at the cited source. [Prior rectangles](https://github.com/Kurkijoni/bvi-nucleation-pipeline/commit/989a82e) · [Batch paths](https://github.com/Kurkijoni/bvi-nucleation-pipeline/commit/3a09faa) |
| tlpicam2ts.py | Fixed-file converter from tlpicam.log to tlpicam.ts (frame, local datetime, Unix seconds, nominal elapsed seconds). It truncates start time to whole seconds, ignores the interval unit and extrapolates nominal times. The current tlcam tools write actual per-frame capture times. This old-format reader has no command line and a generic “pi” header; keep its public reference as E. |
| fbrm2csv, align_fbrm_tr, nucleation_fbrm_bw, tr2csv, tr2rgb, thp-analrh, thp-callog | F. FBRM/probe/temperature alignment, experiment onset and humidity calibration. Their initial presence and later contributors convey no general publication license. |
| process_video_experiment, sliding_segmented_regression, thesis_html_generator, tr-bw-change-detection, tr-bw-sg, tr-bw-sliding-window | F. These later additions implement trial orchestration, change-point fitting/detection or thesis presentation, outside general imaging. The introducing commit specifically attributes the curvature-based change detection to Kim Miikki and Paula Översti. Subsequent adjustments are recorded under Joni's identity. Only the public references are retained. [Curvature credit](https://github.com/Kurkijoni/bvi-nucleation-pipeline/commit/2059570) |
| rpi/camerainfo, inputs, inputs2 and roi | The BVI tree gained four import helpers after the initial commit. SPi bundles the independently licensed helpers required by the active callers. [Helper import](https://github.com/Kurkijoni/bvi-nucleation-pipeline/commit/e184ed0) |

### File-level history

There were 110 Python paths in the initial tree, 31 at the tip and 120
distinct paths across all commits. Each row links to the actual file at
first appearance. Blob prefixes identify the precise initial and final
versions (a dash means absent at that revision). “Other commits” lists
changes after introduction, including deletions. BVI files are not used as
a blanket MIT source. For an rpi-camera match, the same-name entry in the
main survey carries the interface, code credits, platform and integration
decision. “Same body” compares all lines after dropping the interpreter
line and normalizing line endings. Nonmatching candidates are explicit.

| BVI file at first appearance | Initial → final Git blob | Independent source comparison | Other commits | Disposition |
|---|---|---|---|---|
| [align_fbrm_tr.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/align_fbrm_tr.py) | `93919d4e21` → `38a9aa6152` | BVI lineage | 411f069, 23721e4 | F · scope |
| [aspectrum.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/aspectrum.py) | `8032ea7633` → `—` | rpi-camera, identical | b87ec65 | A · pilot |
| [autocrop.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/autocrop.py) | `fc03de3063` → `—` | rpi-camera, identical | b87ec65 | See rpi-camera family |
| [autoexp.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/autoexp.py) | `2aaca59c22` → `—` | rpi-camera, identical | b87ec65 | See rpi-camera family |
| [awb_gains.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/awb_gains.py) | `26192eeddc` → `—` | rpi-camera, same body | b87ec65 | See rpi-camera family |
| [awbgains-hypoc.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/awbgains-hypoc.py) | `c2f6e00d92` → `—` | rpi-camera, identical | b87ec65 | See rpi-camera family |
| [awbgains-hypom.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/awbgains-hypom.py) | `704571dcb8` → `—` | rpi-camera, identical | b87ec65 | D · canonical source |
| [awbgains-ksanalysis.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/awbgains-ksanalysis.py) | `b41eaceb6d` → `—` | rpi-camera, identical | b87ec65 | D · canonical source |
| [awbgains-mse.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/awbgains-mse.py) | `2fc3fc1522` → `—` | rpi-camera, identical | b87ec65 | See rpi-camera family |
| [awbgains-normality.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/awbgains-normality.py) | `cd172d65b0` → `—` | rpi-camera, identical | b87ec65 | D · canonical source |
| [awbgains-plotter.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/awbgains-plotter.py) | `f84c211ae9` → `—` | rpi-camera, identical | b87ec65 | D · canonical source |
| [awbgains-rtrials.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/awbgains-rtrials.py) | `63295e4f5a` → `—` | rpi-camera, identical | b87ec65 | See rpi-camera family |
| [awbgains.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/awbgains.py) | `9c63ae42de` → `—` | rpi-camera, identical | b87ec65 | See rpi-camera family |
| [bracket-exposure.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/bracket-exposure.py) | `0525abb426` → `—` | rpi-camera, same body | b87ec65 | See rpi-camera family |
| [bw-rgbcombine.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/bw-rgbcombine.py) | `3c08373012` → `—` | rpi-camera, same body | b87ec65 | D · canonical source |
| [bw-rgbsplit.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/bw-rgbsplit.py) | `69546898b3` → `—` | rpi-camera, same body | b87ec65 | D · canonical source |
| [cadrop.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/cadrop.py) | `b7cc590863` → `—` | rpi-camera, identical | b87ec65 | F · scope |
| [calculate_differences.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/calculate_differences.py) | `512ff0d7c4` → `—` | BVI lineage | b87ec65 | B · rgbxy-masd.py |
| [calen.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/calen.py) | `f9dee0b9b3` → `—` | rpi-camera, identical | 411f069 | D · canonical source |
| [calibratecam.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/calibratecam.py) | `4a27017164` → `—` | rpi-camera, same body | b87ec65 | See rpi-camera family |
| [calscale.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/calscale.py) | `f8f9c4ae00` → `—` | rpi-camera, identical | b87ec65 | D · canonical source |
| [camapps.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/camapps.py) | `bc9ebee6bb` → `bc9ebee6bb` | rpi-camera, same body | — | See rpi-camera family |
| [camera.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/camera.py) | `4b993dd90c` → `4b993dd90c` | rpi-camera, same body | — | See rpi-camera family |
| [camera_model.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/camera_model.py) | `a52c9faf74` → `—` | rpi-camera, same body | b87ec65 | See rpi-camera family |
| [campreview.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/campreview.py) | `accbe5ea9d` → `accbe5ea9d` | rpi-camera, same body | — | See rpi-camera family |
| [capture-sharpness.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/capture-sharpness.py) | `7aefd7f7c5` → `—` | rpi-camera, identical | b87ec65 | See rpi-camera family |
| [capturepics-preview.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/capturepics-preview.py) | `80bb8d248a` → `—` | rpi-camera, same body | b87ec65 | See rpi-camera family |
| [capturepics.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/capturepics.py) | `1a26c96f02` → `—` | rpi-camera, same body | b87ec65 | See rpi-camera family |
| [cropmargins.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/cropmargins.py) | `26e3a3c02d` → `—` | rpi-camera, identical | b87ec65 | See rpi-camera family |
| [datamerge.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/datamerge.py) | `8512a76736` → `—` | rpi-camera, identical | b87ec65 | A · pilot |
| [dminexp.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/dminexp.py) | `81cf20307f` → `—` | rpi-camera, same body | b87ec65 | See rpi-camera family |
| [expss.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/expss.py) | `47475026db` → `—` | rpi-camera, same body | b87ec65 | See rpi-camera family |
| [fbrm2csv.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/fbrm2csv.py) | `ccee659309` → `cc8feb6c37` | BVI lineage | 411f069, 75dd0ff | F · scope |
| [fiberangle.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/fiberangle.py) | `55eb88d37a` → `—` | rpi-camera, identical | b87ec65 | D · canonical source |
| [filesampler.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/filesampler.py) | `b1032b0c12` → `—` | rpi-camera, same body | b87ec65 | D · canonical source |
| [fpsvideo.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/fpsvideo.py) | `662dea3f26` → `—` | rpi-camera, same body | b87ec65 | See rpi-camera family |
| [frame2images.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/frame2images.py) | `c03f8534d3` → `—` | rpi-camera, identical | b87ec65 | D · canonical source |
| [gen-normgains.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/gen-normgains.py) | `ba1d2f3ce4` → `—` | rpi-camera, identical | b87ec65 | See rpi-camera family |
| [gen_tlfiles.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/gen_tlfiles.py) | `0131638381` → `—` | rpi-camera, same body | b87ec65 | See rpi-camera family |
| [grayness.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/grayness.py) | `c13d4ac8f9` → `—` | rpi-camera, identical | b87ec65 | D · canonical source |
| [gtlvideo.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/gtlvideo.py) | `d2a4824b17` → `—` | rpi-camera variant | b87ec65 | See video family |
| [labels2images.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/labels2images.py) | `3cc5e16fa5` → `—` | rpi-camera, identical | b87ec65 | F · scope |
| [levels-batch.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/levels-batch.py) | `18acac947f` → `—` | rpi-camera, identical | b87ec65 | D · canonical source |
| [mapgains.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/mapgains.py) | `6b9fe699ad` → `—` | rpi-camera, identical | b87ec65 | See rpi-camera family |
| [memanalyze.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/memanalyze.py) | `1959be13fa` → `—` | rpi-camera, identical | b87ec65 | F · scope |
| [mkvfix.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/mkvfix.py) | `8e102aad01` → `—` | rpi-camera, identical | b87ec65 | See rpi-camera family |
| [nucleation_fbrm_bw.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/nucleation_fbrm_bw.py) | `b1b23c13a1` → `561d0f71c9` | BVI lineage | 411f069, 91758a9, c8e0709 | F · scope |
| [numlog.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/numlog.py) | `dddbf6e347` → `—` | rpi-camera, identical | b87ec65 | F · scope |
| [ocean-analyze.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/ocean-analyze.py) | `4595a88605` → `—` | rpi-camera, identical | b87ec65 | F · scope |
| [ocean2csv.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/ocean2csv.py) | `4077c1df1f` → `—` | rpi-camera, identical | b87ec65 | F · scope |
| [optimum_gains.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/optimum_gains.py) | `4a07147fc9` → `—` | rpi-camera, same body | b87ec65 | See rpi-camera family |
| [pics2png.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/pics2png.py) | `7cd8c09920` → `—` | rpi-camera, same body | b87ec65 | D · canonical source |
| [pipgen.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/pipgen.py) | `c22d62f6c2` → `—` | rpi-camera, identical | b87ec65 | F · scope |
| [pips2frame.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/pips2frame.py) | `39f6a010c1` → `—` | rpi-camera, identical | b87ec65 | F · scope |
| [pitch.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/pitch.py) | `269b817c6d` → `—` | rpi-camera, identical | b87ec65 | D · canonical source |
| [process_video_experiment.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/d1b98fa/process_video_experiment.py) | `—` → `5dad087f4f` | BVI lineage | 411f069, d34663f, 85aee19, 1ba45c8, 452b593, a0daca9 | F · scope |
| [ptbatch.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/ptbatch.py) | `58fe8cb4ac` → `—` | rpi-camera, identical | b87ec65 | A · pilot |
| [ptransform.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/ptransform.py) | `21e170ae38` → `—` | rpi-camera, identical | b87ec65 | See rpi-camera family |
| [pts-sampler.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/pts-sampler.py) | `a1d2884d88` → `—` | rpi-camera, identical | b87ec65 | F · scope |
| [ptsextract.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/ptsextract.py) | `460c545edb` → `—` | rpi-camera, identical | b87ec65 | F · scope |
| [ptsgen.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/ptsgen.py) | `3b1d6afdae` → `—` | rpi-camera, identical | b87ec65 | F · scope |
| [resize-batch.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/resize-batch.py) | `705afecdbf` → `—` | rpi-camera, same body | b87ec65 | D · canonical source |
| [rgb-der.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/rgb-der.py) | `1c2e7230e8` → `1c2e7230e8` | file-specific MIT grant | — | A · author grant |
| [rgb-histograms.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/rgb-histograms.py) | `c4cdd5f3db` → `—` | rpi-camera, identical | b87ec65 | A · pilot |
| [rgb-iratios.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/rgb-iratios.py) | `617b7f0e81` → `—` | rpi-camera, same body | b87ec65 | A · pilot |
| [rgb-scatter.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/rgb-scatter.py) | `3df1f6672c` → `—` | rpi-camera, identical | b87ec65 | A · pilot |
| [rgb-sgraph.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/rgb-sgraph.py) | `b7ce3ba9da` → `—` | rpi-camera, identical | b87ec65 | A · pilot |
| [rgbcombine.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/rgbcombine.py) | `5a95821f22` → `—` | rpi-camera, same body | b87ec65 | D · canonical source |
| [rgbinfo.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/rgbinfo.py) | `61b3888da9` → `—` | rpi-camera, same body | b87ec65 | A · pilot |
| [rgbmean-unit.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/rgbmean-unit.py) | `ae64a5c571` → `—` | file-specific MIT grant | b87ec65 | D · author grant |
| [rgbmean.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/rgbmean.py) | `fb706c7319` → `592f0976a7` | rpi-camera, same body | cc5e442 | A/C · filename selection |
| [rgbratio.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/rgbratio.py) | `189bb9bd12` → `—` | rpi-camera, same body | b87ec65 | A · pilot |
| [rgbsplit.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/rgbsplit.py) | `166a2c741e` → `—` | rpi-camera, same body | b87ec65 | D · canonical source |
| [rgbxy-iratios.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/rgbxy-iratios.py) | `e08c0040fa` → `—` | rpi-camera, same body | b87ec65 | A · pilot |
| [rgbxy-masd.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/rgbxy-masd.py) | `2596adc9d6` → `2596adc9d6` | later MIT generic MAD/MSD lineage | — | A · generic MAD/MSD |
| [rgbxy-peaks.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/rgbxy-peaks.py) | `b54ff57fa9` → `—` | rpi-camera, identical | b87ec65 | A · pilot |
| [rgbxy.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/rgbxy.py) | `e81b6d3f88` → `c3000c28ed` | rpi-camera, same body | cc5e442, 5c69137 | A/B · filename selection |
| [roi-aselect.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/roi-aselect.py) | `9235435dd9` → `—` | rpi-camera, identical | b87ec65 | D · canonical source |
| [roi-batch.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/roi-batch.py) | `f02ed9fde3` → `59d437ca75` | rpi-camera, same body | 3a09faa, e72a721 | C · ROI options |
| [roi-manual.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/roi-manual.py) | `f2bef286d2` → `—` | rpi-camera, same body | b87ec65 | D · canonical source |
| [roi-picture.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/roi-picture.py) | `5fc72a1712` → `df34dce769` | rpi-camera, same body | 989a82e, e72a721 | C · ROI display |
| [roi-preview.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/roi-preview.py) | `ae33826e6e` → `—` | rpi-camera, same body | b87ec65 | See rpi-camera family |
| [roi-select.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/roi-select.py) | `b25898a250` → `b25898a250` | rpi-camera, same body | — | A · pilot |
| [roi-sharpness.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/roi-sharpness.py) | `70ff401f95` → `—` | rpi-camera, identical | b87ec65 | See rpi-camera family |
| [roiapps.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/roiapps.py) | `36f2b75ebb` → `36f2b75ebb` | rpi-camera, same body | — | A · pilot |
| [roixy-crop.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/roixy-crop.py) | `740a9ae106` → `740a9ae106` | rpi-camera, identical | — | D · canonical source |
| [roixy.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/roixy.py) | `ccf2b0ee39` → `ccf2b0ee39` | rpi-camera, identical | — | D · canonical source |
| [rpi/camerainfo.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/e184ed0/rpi/camerainfo.py) | `—` → `c7ff44faa1` | import module | — | E · helper |
| [rpi/inputs.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/e184ed0/rpi/inputs.py) | `—` → `b205af3cdf` | import module | — | E · helper |
| [rpi/inputs2.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/e184ed0/rpi/inputs2.py) | `—` → `b291506274` | import module | — | E · helper |
| [rpi/roi.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/e184ed0/rpi/roi.py) | `—` → `7bbd942467` | import module | — | E · helper |
| [rpm2rt.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/rpm2rt.py) | `73fa475a0c` → `—` | rpi-camera, identical | b87ec65 | F · scope |
| [sharpmon.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/sharpmon.py) | `89a734d2ba` → `—` | rpi-camera, identical | b87ec65 | See rpi-camera family |
| [sliding_segmented_regression.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/bee3aef/sliding_segmented_regression.py) | `—` → `d4a06e2f7a` | BVI lineage | a2c3f81, bee4567 | F · scope |
| [testlines.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/testlines.py) | `4b183bc764` → `—` | rpi-camera, identical | b87ec65 | D · canonical source |
| [thasc2txt.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/thasc2txt.py) | `23fc1c3d45` → `—` | rpi-camera, identical | b87ec65 | F · scope |
| [thermfilter.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/thermfilter.py) | `f4bd7a178c` → `—` | rpi-camera, identical | b87ec65 | F · scope |
| [thermoga.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/thermoga.py) | `0924da3052` → `—` | rpi-camera, identical | b87ec65 | F · scope |
| [thesis_html_generator.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/74b4aa1/thesis_html_generator.py) | `—` → `7cc058e613` | BVI lineage | 411f069, af3ec1c, 85aee19, c8b5406, b217fbd, 873f5c8, 9b8f1ec, 0c818ca, 6bcae29 | F · scope |
| [thp-analrh.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/thp-analrh.py) | `c695603cff` → `—` | BVI lineage | b87ec65 | F · scope |
| [thp-callog.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/thp-callog.py) | `402722aaa4` → `—` | BVI lineage | b87ec65 | F · scope |
| [timelapse.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/timelapse.py) | `e928e4fe26` → `e928e4fe26` | rpi-camera, same body | — | See rpi-camera family |
| [tlcron.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/tlcron.py) | `fad5d07a2c` → `—` | rpi-camera, identical | b87ec65 | See rpi-camera family |
| [tlcronmin.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/tlcronmin.py) | `fd610be010` → `—` | rpi-camera, identical | b87ec65 | See rpi-camera family |
| [tlgraph-csv.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/tlgraph-csv.py) | `1449cf400f` → `—` | rpi-camera, identical | b87ec65 | F · retired |
| [tlgraphs-rgb.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/tlgraphs-rgb.py) | `3c84a0fe51` → `—` | rpi-camera, identical | b87ec65 | F · retired |
| [tlgraphs-xy.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/tlgraphs-xy.py) | `db2c7b438d` → `—` | rpi-camera, identical | b87ec65 | F · retired |
| [tlpicam.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/tlpicam.py) | `3e76a0b5cd` → `3e76a0b5cd` | rpi-camera, historical identical | — | See rpi-camera family |
| [tlpicam2ts.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/tlpicam2ts.py) | `323896e5af` → `323896e5af` | BVI lineage | — | E · legacy log |
| [tr-bw-change-detection.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/bee3aef/tr-bw-change-detection.py) | `—` → `6d669290f8` | BVI lineage | a2c3f81, 7d9d10c | F · scope |
| [tr-bw-sg.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/2059570/tr-bw-sg.py) | `—` → `5d5b458563` | BVI lineage | 452b593, e72a721 | F · scope |
| [tr-bw-sliding-window.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/bee3aef/tr-bw-sliding-window.py) | `—` → `2160a9b295` | BVI lineage | a2c3f81, 4d0eca7 | F · scope |
| [tr2csv.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/tr2csv.py) | `b827ec9e41` → `b827ec9e41` | BVI lineage | — | F · scope |
| [tr2rgb.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/tr2rgb.py) | `a09d3bf0fe` → `a09d3bf0fe` | BVI lineage | — | F · scope |
| [vid2mp4.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/vid2mp4.py) | `7f8831a4fa` → `—` | rpi-camera, identical | b87ec65 | See rpi-camera family |
| [vid2pic.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/vid2pic.py) | `b6cb5a1a86` → `—` | rpi-camera, identical | b87ec65 | A · pilot |
| [vidpreview.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/vidpreview.py) | `7f4285b11a` → `—` | rpi-camera, same body | b87ec65 | See rpi-camera family |
| [vrecorder.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/vrecorder.py) | `0def5e490f` → `—` | rpi-camera, identical | b87ec65 | See rpi-camera family |
| [xy-sgraph.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/xy-sgraph.py) | `dae30ad252` → `—` | rpi-camera, identical | b87ec65 | A · pilot |
| [xyarray.py](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/xyarray.py) | `f0208870eb` → `—` | rpi-camera, identical | b87ec65 | See rpi-camera family |
