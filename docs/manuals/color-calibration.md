# 1. Scope and offline use

This guide covers repeatable white balance and camera color characterization in Scientific Imaging 1.2.4. It follows the measurement from reference target and camera setup through calibration, analysis, application, and verification. The companion User Guide covers installation, camera discovery, capture, and dataset handling.

Open the installed guide with `spi-docs color`. On Windows, run `spi-docs.ps1 color` from the installed dispatcher's directory or choose the guide from the Scientific Imaging menu. The launcher prints the local PDF path in SSH and headless sessions.

Command examples show synthetic settings and paths. Substitute measured settings, a camera and mode listed on your system, and an empty output directory. In particular, example gains and temperature settings are placeholders. The software's hardware results apply to the camera units and conditions documented in the platform matrix.

# 2. What the camera measures

An RGB channel integrates the light reflected from the target across the camera's spectral sensitivity. The illumination spectrum, target reflectance, optics, filters, sensor, and processing pipeline all affect the recorded values. Demosaicing, the camera color matrix, tone curves, clipping, and conversion to a saved format can change the relationship between the sensor signal and saved RGB values. An 8-bit channel value is usually reported in digital numbers (DN) from 0 to 255. Check the encoding before comparing it with a linear or higher-bit-depth signal.

White balance makes a neutral reference render with similar red, green, and blue values under chosen conditions. A Raspberry Pi camera commonly applies separate red and blue gains with green as the reference. Many USB cameras expose a white balance temperature setting and apply their own mapping internally. A control value in kelvin (K) is a camera setting. The actual correlated color temperature of the illuminant requires an independent instrument. Even two lamps with the same correlated color temperature can have markedly different spectra.

Use automatic white balance (AWB) to establish a starting point or baseline. Lock the selected manual white balance for a measurement series where color changes carry scientific information. Otherwise AWB may adapt to the sample and suppress part of the change of interest.

| Concept | How to interpret it |
| --- | --- |
| Repeatability | Spread across independent repeats with the same camera and setup |
| Accuracy | Agreement with a defined reference and measurement procedure |
| Camera RGB | Device- and processing-dependent channel values |
| Device-independent color | Color represented under a specified observer, illuminant, encoding, and reference white, for example CIE XYZ or Lab |
| White balance | Adjustment of channel relationships near a neutral reference |
| Absolute color calibration | A characterization using known targets and a calibrated mapping over relevant colors and conditions |

A neutral patch with balanced RGB establishes neutrality in that image pipeline. It cannot characterize the sensor's spectral response or guarantee accuracy on saturated colors, unusual spectra, or a different light source. For device-independent color work, use a characterized multi-patch target, an appropriate profile and known illuminant, and independent verification patches.

# 3. Prepare the reference and exposure

## Reference target and illumination

- Use a clean, spectrally neutral gray target. A white target can be useful if every channel retains headroom. Avoid a patch with strong texture, fluorescent brighteners, gloss, or glare.
- Set the target at the specimen plane. Fix the lamp position, geometry, lens, filters, focus, camera position, and field of view. Select an interior ROI away from edges, shadows, and highlights.
- Let the source stabilize. Control stray and mixed light. If lamp behavior is unknown, track the patch's RGB and brightness after switch-on. Note the lamp, warm-up interval, dimmer setting, and temporal variation.
- Use the sensor mode, resolution, capture path, format, processing, and intended frame rate for the experiment. Keep these settings recorded with the ROI source geometry.

## Exposure and gain

Exposure time controls integration. Analog gain amplifies the sensor signal before digitization and can amplify noise or reduce highlight headroom. Digital gain scales later values and can change clipping and the appearance of noise. Record applied or reported values where the backend provides them. Equal control numbers on different cameras do not establish matched physical exposure or sensitivity.

Open the camera preview, inspect the neutral ROI, and select exposure and gain for good signal with headroom in all channels. The exposure commands `autoexp-rpi.py` and `autoexp-usb.py` can help establish that setup. Check their `--help` for current camera, exposure, ROI, and control options. Keep exposure and gain fixed during white balance trials. Recheck all channels after applying gains because a channel can clip even when the average brightness looks acceptable.

```text
Stabilize illumination > Set exposure and ROI > Calibrate
       > Review repeats > Apply a fixed setting > Verify
```

# 4. Raspberry Pi CSI workflow

## Identify the camera and obtain trial data

- List cameras and sensor modes. Compose the image with `campreview-rpi.py` or Cam-imgcheck. Check that the neutral patch lies within the intended capture field.
- Select a manual ROI or create `roi.json` with `roi-camera-rpi.py`. The gain tool starts with its manual ROI. Press R to activate a valid JSON ROI in the preview. Use an explicit `--roi-file` for a reproducible path. Same-aspect remapping from different source dimensions needs `--roi-relative`. Verify the displayed crop.
- Choose `--mode auto` to sample native AWB gains as a baseline or `--mode optimize` for measured gray-target calibration. When comparing modes, hold the image configuration, light, exposure, gain, and target fixed. Keep the two output series separate.

```bash
camera-rpi.py --list-cameras
camera-rpi.py --camera 0 --list-modes
awbgains-rpi.py --camera 0 --width 960 --height 540 --mode optimize \
  --roi 0.25,0.25,0.5,0.5 --exposure-ms 20 --analogue-gain 1 \
  --capture-mode preview --trials 8 --verify-frames 10 \
  --output pi-optimize --plots
```

Check the active ROI before pressing S to start a series. A new search uses the camera AWB seed unless `--initial-gains R,B` provides a different starting pair. The Nelder-Mead search evaluates red/blue pairs under controlled settings. It minimizes the average of the three absolute differences between the ROI's mean RGB values. Fresh final frames verify the applied pair independently of the search evaluations. The program checks reported gains and records settling and verification information.

Keep the `*-trials.csv`, `*-evaluations.csv`, `*-samples.jsonl`, `*-summary.json`, `*-analysis.json`, and available verification images and figures together. Review clipping, control readbacks, convergence or failure status, individual trial distances, and verification distances. Read the gain-pair distribution and trial order before choosing a candidate.

## Save, apply, and verify

Save the chosen pair in the session record and, if useful, in an explicit `rpicam.json` using `camera-config.py rpi --manual-wb --rgain VALUE --bgain VALUE` from the intended configuration directory. Preserve the configuration and card captures together. Apply the pair with `camera-rpi.py` gain options or its `--config` option. Substitute the measured values for the synthetic pair here.

```bash
camera-rpi.py --camera 0 --once --exposure 20 --gain 1 \
  --rgain 1.7 --bgain 2.2 --format png --output-dir pi-verify
```

Capture fresh reference images using the production camera settings. For a selected crop, use `rgbinfo.py` to inspect channel distributions and means. Compare them with your predefined tolerance and record the ROI, observed settings, and clipping. A pair estimated from preview can require verification in still or video mode because format, crop, and processing can differ.

![Cam-imgcheck LIVE VERIFIED showing camera white balance gain readback and RGB statistics. The running application uses synthetic chart pixels and these values are illustrative.](../cam-imgcheck/live-verified.png)

# 5. USB workflow

## Linux V4L2 calibration

Identify the physical UVC camera and supported formats. Confirm that it exposes manual white balance temperature. Some devices expose other controls or apply different quantization, ranges, and settling behavior. Use the same format, resolution, and FPS in calibration and measurement. In the example, `/dev/video0`, MJPG, and 1920 × 1080 at 30 fps stand for a device and mode confirmed locally.

Create a reference ROI with `roi-camera-usb.py` and put its validated `roi.json` in the calibration working directory. When present it takes precedence over the centered ROI. Select valid same-aspect geometry for reuse at different resolutions. A centered ROI can be set using the program's mode or paired width and height options when there is no ROI file.

```bash
camera-usb.py --list-cameras
camera-usb.py --device /dev/video0 --list-modes
awbcal-usb.py --device /dev/video0 --fourcc MJPG \
  --width 1920 --height 1080 --fps 30 --trials 8 --bi \
  --exposure 20 --gain 0 --settle 1 --measure 5 --output-dir usb-awb
```

`awbcal-usb.py` disables automatic white balance and measures the neutral ROI while scanning supported temperature settings. The hierarchical scan repeatedly narrows the range and finishes at the camera's native setting step. Choose `--up`, `--down`, or `--bi` for direction. With `--bi`, both directions are measured. The program gives the directional minima equal weight and measures the combined rounded target. Allow sufficient settling after a setting change. The frames used within each temperature point are samples of that point.

Check the timestamped run directory for measurement and round CSVs, logs, and plots of RGB, distance, and temperature progression. With repeated trials there is a separate trials CSV and summary. The final programmed setting is the single-trial optimum or a representable value derived from the repeated trial mean. Compare the requested and reported setting. If the results show direction dependence or drift, resolve it before adopting a fixed setting.

Set the chosen value explicitly when reopening the camera, for example with `camera-usb.py --ct VALUE`. A `camera-config.py usb` configuration in `usbcam.json` can record `--manual-wb --ct-k VALUE` with the matching exposure, gain, mode, and camera. Confirm the effective setting under the same backend after reopening, then capture new neutral references and inspect measured RGB and clipping. Keep the chosen setting, trial logs, verification frames, and any unverified controls in the session record. Replace the illustrative 5000 K setting below with the selected, supported value.

```bash
camera-usb.py --device /dev/video0 --once --ct 5000 \
  --exposure 20 --gain 0 --fourcc MJPG --resolution 1920x1080 \
  --fps 30 --format png --output-dir usb-verify
```

## Windows DirectShow characterization

The Windows catalog provides `ct-sweep-usb.py`, `ct-hysteresis-usb.py`, and `ct-settling-usb.py`. Run them through the installed `spi.ps1` dispatcher. Use the actual VID:PID provided by camera discovery. Confirm that the camera driver implements manual white balance and inspect readbacks. Linux V4L2 device paths and its calibration program belong to the Linux workflow.

```powershell
$runtime = Join-Path $env:LOCALAPPDATA 'ScientificImaging/runtime'
$spi = Join-Path $runtime 'scripts/install/windows/spi.ps1'
& $spi menu run camera-usb.py --list-cameras
& $spi menu run ct-sweep-usb.py --help
& $spi menu run ct-sweep-usb.py --camera "VID:PID" `
    --ct-min 4000 --ct-max 6500 --ct-step 100 --output-dir win-awb
```

Review the RGB and distance plots with the readback trace. Use separate settling and hysteresis runs if sweep direction or discarded frames affect the minimum. Choose a stable, reproducible setting in the supported range, apply it through a manual camera configuration or capture command where supported, and save verification frames using the same mode. Report any driver quantization, unavailable readbacks, or controls that revert on reopening.

# 6. Identify settling, hysteresis, and format effects

A driver can report the new control value before the delivered image reflects it. Buffered frames and camera processing may extend that delay. Settling describes the approach to a stable level after a change. Hysteresis describes a difference at the same target when approaching it from different prior states. Drift in the illumination or exposure can resemble either effect, so record the order and inspect repeated transitions.

| Tool | What to run and inspect |
| --- | --- |
| `wb-step-response.py` | Linux. Use `--low`, `--high`, `--cycles`, and `--frames` to record frame-level response to repeated temperature steps. Select settings the camera supports. |
| `wb-settling-scan.py` | Linux. Use `--discard-values`, `--reference`, and `--measure` to assess discarded frames against a settled reference. Keep capture mode fixed. |
| `wb-format-compare.py` | Linux. Compare candidate capture formats across `--start`, `--end`, and `--intervals`. Review the negotiated modes and RGB curves when selecting the production format. |
| `ct-sweep-usb.py` | Windows. Use `--ct-min`, `--ct-max`, `--ct-step`, and settling controls. Read the up/down curves, RGB distance and camera readback. |
| `ct-hysteresis-usb.py` | Windows. Use `--targets`, `--offset`, and `--cycles` to compare approaches to the same target. Examine directional offsets. |
| `ct-settling-usb.py` | Windows. Use `--target`, `--offset`, and `--times` to compare the direction-dependent response at different waits. Read the level and difference reports. |

For a format comparison, keep the target and geometry constant, record actual frame rate and settings, and repeat the order in reverse if practical. MJPG and YUYV can differ because of compression, color conversion, camera firmware, and mode negotiation. A temperature value that balances one output path may give a different result on another. Verify the setting in the format used for measurement.

# 7. Analyze repeated determinations

## Trial design and uncertainty

An independent trial is a fresh calibration outcome. Adjacent frames or multiple evaluations of a single run quantify short-term measurement variation. They must not be added to the trial count. Alternate or randomize method order where practical. Pair only measurements defined as corresponding by the experiment design, for example within dedicated repeated blocks. Examine time order, clipping, outliers, failed searches, and settling. Preserve excluded runs and state any rule used to exclude them from your own analysis.

For Pi gains, `awbgains-rpi.py` and `plot_awb.py` summarize each channel separately with the mean, sample standard deviation, and a Student t interval for the mean. This describes the precision of the mean under approximately normal and sufficiently independent trial estimates. Optional histogram, Q-Q, and normality output requires at least 20 trials. Normal tolerance intervals require at least 30 trials and `--stable-light`. This declares stable illumination for the software gate. Assess it independently. The approximate two-sided Howe normal tolerance interval has separate confidence and population-coverage parameters and assumes independent, identically distributed normal trial estimates. Red and blue intervals are marginal.

The USB temperature calibrator reports CT mean, median, range, sample standard deviation, SEM, and a 95% mean interval for repeated trials. Its implemented interval uses Student t below 30 trials and a normal approximation from 30 trials onward. A one-trial run produces a single result without repeated-trial statistics. Ordinary intervals quantify sampling variation conditional on the setup and model assumptions. They exclude errors such as target bias, calibration drift, and spectral mismatch.

## Compare methods and diagnose distributions

| Application | Input, method, and interpretation |
| --- | --- |
| `compare_awb.py` | Two Pi summary JSONs. Lists settings and ROI differences, observed control ranges, gain summaries, independent verification distance, and timing. Use the checks to judge comparability. |
| `plot_awb.py` | A Pi summary JSON and its associated data. Produces standard and optional histogram, Q-Q, normality and tolerance plots, using the same eligibility rules as the acquisition tool. |
| `awbgains-hypom.py` | Two gain trial CSVs with meaningful ordered pairs. Separate two-sided paired t tests evaluate the mean paired difference in each gain. Assume independent pairs and approximately normal differences. The optional coordinate decision uses either channel's nominal cutoff and has no joint correction. |
| `awbgains-ksanalysis.py` | Two gain trial CSVs. Compares empirical distributions of within-method pairwise gain distances with a two-sample KS statistic. Distances share points and are dependent. Treat its p-value as nominal and use the plots descriptively. |
| `awbgains-normality.py` | One gain trial CSV. Produces separate Shapiro-Wilk diagnostics, distribution and Q-Q plots, and descriptive interval figures. Read the plots and consider drift and dependence. |
| `awbgains-plotter.py` | Two to five gain trial CSVs. Plots observed gain pairs and marginal mean intervals, using Student t through 30 trials and a normal approximation above 30. A rectangle of marginal intervals is not a joint confidence region. |

Shapiro-Wilk addresses distribution shape, separately per channel. A large p-value can reflect limited sample size and cannot establish normality or independence. In small samples, use the data and Q-Q plots to assess plausibility. A significant paired test may detect a gain difference that is immaterial to the measurement. Check effect size against operational tolerances, fresh neutral-target error, clipping, duration, and reliability. Failure to reject does not establish equivalence.

```bash
compare_awb.py method-a-summary.json method-b-summary.json
plot_awb.py method-a-summary.json --analysis histogram,qq,normality
awbgains-plotter.py method-a-trials.csv method-b-trials.csv
awbgains-hypom.py --paired method-a-trials.csv method-b-trials.csv
```

Use the paired command only for truly matched data. USB CT measurements are a one-dimensional setting series. The Pi gain-table utilities require red and blue gain columns. Analyze USB temperature trials and verification distances with their own CSVs and plots.

# 8. Verify and preserve the calibration

- Define a measurable acceptance rule appropriate for the experiment before looking at method differences. Include a neutral ROI signal level, a clipping limit, a neutral-balance tolerance, and a repeatability check. Specify the pixel encoding and units.
- Save fresh reference frames under the final fixed settings. For a separate verification crop, `rgbinfo.py` shows RGB and arithmetic channel means. Use `grayness.py` to inspect channel count histograms or `rgbmean.py` to follow an image sequence or drift. A similar histogram does not establish pixel-by-pixel agreement.
- Distinguish the average separation of the three ROI channel means from a pixelwise metric or histogram distance. Pi `--grayness` records optional normalized channel histogram differences and mean pixelwise distance. These quantities have different scales and should not share a threshold.
- Keep the camera and lens identifiers, filters, illumination, reference target, ROI and source geometry, output format and bit depth, requested and read-back exposure and gain, white balance values, trial order, raw reports, selected setting, and validation frames.
- Repeat verification after changes to camera, optics, filters, lighting, format, firmware, or processing. A gain pair that works for one camera unit should be treated as a candidate, even for another unit of the same model.

# 9. References and attribution

This guide accompanies Scientific Imaging 1.2.4. Software copyright and individual upstream credits are recorded in the repository license and notices. Scientific Imaging is maintained by Kim Miikki. The camera methods described here follow the current Picamera2, V4L2, and DirectShow application sources and the release catalog.

- Kim Miikki, *Raspberry Pi AWB determination methods and their statistical analyses*, Aalto University Science + Technology 7/2023, ISBN 978-952-64-1434-8. Reviewed the contents and the methods for native AWB, exhaustive search, Nelder-Mead objectives, grayness, and gain statistics. The historical workflow and figures describe earlier tools and experiments. [Historical report](https://github.com/kmiikki/rpi-camera/blob/master/documentation/Raspberry_Pi_AWB_determination_methods_and_their_statistical_analyses.pdf)
- Scientific Imaging application catalog, Pi AWB workflow, and scientific color analysis. [Application catalog](https://github.com/kmiikki/scientific-imaging/blob/main/scripts/install/app-catalog.json) · [Pi AWB guide](https://github.com/kmiikki/scientific-imaging/blob/main/apps/calibration/awb/README-rpi.md) · [Scientific color analysis](https://github.com/kmiikki/scientific-imaging/blob/main/docs/testing/COLOUR_ANALYSIS.md)
- Platform-specific installation and evidence. [Linux installation](https://github.com/kmiikki/scientific-imaging/blob/main/docs/installation/SCIENTIFIC_IMAGING_APPS.md) · [Windows installation](https://github.com/kmiikki/scientific-imaging/blob/main/docs/installation/WINDOWS_INSTALLATION.md) · [Platform matrix](https://github.com/kmiikki/scientific-imaging/blob/main/docs/installation/PLATFORM_MATRIX.md)
- Scientific Imaging license and upstream notices. [Project license](https://github.com/kmiikki/scientific-imaging/blob/main/LICENSE) · [Third-party notices](https://github.com/kmiikki/scientific-imaging/blob/main/THIRD_PARTY_NOTICES.md)
