# 1. Set up a laboratory workflow

Scientific Imaging combines camera acquisition, calibration, region-of-interest (ROI) selection, measurement verification, and offline image and video analysis. Start with a short trial under the same conditions as the planned run. Check the images and metadata before starting a long acquisition.

| Stage | Action | Record |
| --- | --- | --- |
| Prepare | Identify the camera, choose a supported mode, and create a writable experiment directory. | Device identity, source resolution, frame rate, and installed versions. |
| Set controls | Compose, focus, set exposure and white balance, and validate the ROI. | Lighting, lens state, crop, resolved settings, and reference image. |
| Measure | Capture a short pilot, inspect the output, and start the run. | Original images or clips, metadata, logs, and scheduled versus actual timing. |
| Analyze | Verify originals, apply calibration, and write derived data separately. | Verification results, calibration files, analysis commands, and units. |

| Platform | Camera and analysis selections |
| --- | --- |
| Raspberry Pi OS Trixie ARM64 | CSI through Picamera2/libcamera, optional native preview, Linux USB/UVC tools, and offline analysis. |
| Ubuntu | V4L2 USB/UVC acquisition, USB Full recorder with its selected SDK, and offline analysis. |
| Windows 11 x64 | DirectShow USB acquisition and Light Edition recording, Windows color-temperature tools, and offline analysis. Camera controls differ from Linux. |

The supported mode list is specific to the attached device and API. Installer availability and physical verification are documented separately in the [platform matrix](repo:docs/installation/PLATFORM_MATRIX.md) and [release verification](repo:docs/testing/RELEASE_1_2_3.md).

# 2. Install, update, and open the tools

## Linux installation

Start in a reviewed copy of the Scientific Imaging 1.2.7 source. Provision the documented Python environments before installing. Raspberry Pi OS uses the laboratory Python setup for general tools and the camera environment for CSI tools. On Ubuntu, point the installer to the existing root containing `envs/science` with `--science-root PATH`. Use the same prefix and environment when planning and applying.

```sh
./install.sh
./install.sh --all --plan
sudo ./install.sh --all
./diagnose.sh --all
./update.sh --all --plan
sudo ./update.sh --all
```

The menu, listing, diagnostics, and read-only plans work as an ordinary user. A protected installation checks write access as soon as you choose a modifying action. For an update, use the new source release and review the plan before applying. Select `--app NAME` for targeted operations and `--with-cam-preview` to include the optional Pi native preview with an all-app install. Keep data separate from the managed application prefix. The [Linux lifecycle guide](repo:docs/installation/SCIENTIFIC_IMAGING_APPS.md) describes dependencies, repair, and removal.

The update plan lists changes with their application versions and counts unchanged applications. A payload update can retain the same application version when its installed files change. Use `--verbose` to show the full list and payload identifiers.

## Windows installation

In PowerShell from the extracted 1.2.7 package, use the existing Scientific Python `science` environment. The default install belongs to your user account.

```powershell
$installer = (Resolve-Path .\scripts\install\windows\spi.ps1).Path
& $installer plan
& $installer install
& $installer diagnose
& $installer update --plan
& $installer update
```

Use the new extracted package for an update. Reopen the installed script to run applications. See [Windows installation](repo:docs/installation/WINDOWS_INSTALLATION.md) for executable discovery and custom prefixes.

## Find and run an application

Run `spi` on Linux. On Windows, run the installed `spi.ps1` or its `menu` action. The menu begins in your working directory and shows the compatible applications actually installed. The menu displays the selected executable and arguments, runs it in the chosen directory, reports a failed exit, and returns to the menu. Use `a` to list, `s` to search names and descriptions, `w` to show the working directory, and `c` to change it for the menu session. The action columns adjust to the terminal width. Enter `0` to exit. Direct application commands remain available.

```sh
spi --list
spi --search white
spi --info cam-imgcheck
spi --cwd "measurement data" run roi-info.py --help
```

In Windows, pass `menu --list` or `menu run APP ARGUMENTS` to the installed script. Each host runs its managed interpreter. The standard installation adds offline manuals and desktop shortcuts. Find the manuals in the desktop application menu on supported Linux systems and in the Scientific Imaging Start menu group on Windows.

```sh
spi-docs --help
spi-docs manual
spi-docs color
```

Under SSH or without a desktop viewer, `spi-docs` prints the installed local PDF path. On Windows use the installed `spi-docs.ps1` or `spi.ps1 menu run spi-docs manual`.

## Use the Raspberry Pi desktop

From the extracted source, run `bash scripts/install/05-desktop.sh` as the desktop user. The optional setup adds Scientific Imaging, Scientific Imaging User Guide, and Scientific Imaging Color Calibration Guide to your configured desktop. Both guides open directly from the installed offline documentation.

1. Open the Scientific Imaging shortcut and select or create an experiment directory.
2. For a new experiment, confirm the proposed name such as `2026-12-17-HQ-camera-test` under `~/data`. Edit the description to change the stem. An empty directory can be reused with confirmation. For a non-empty directory, choose explicitly whether to reuse it, edit the description, or create a numbered directory beginning with `-02`.
3. In the interactive terminal, use `mkdir` and `cd` to navigate to the measurement subdirectory. Run `spi` or an individual application there.
4. After the application or `spi` exits, use the same terminal for the next measurement or analysis. Starting `spi` in an existing shell opens its usual menu.

## Keep configuration beside the experiment

Create a dedicated directory for the experiment and a separate output directory for each run. Tools that implement inheritance search for resources such as `rpicam.json`, `usbcam.json`, `camera.json`, `video.json`, and `roi.json` in the working directory and nearby parent directories. The filenames and precedence vary by application. Explicit CLI values override inherited settings where supported. Use an explicit configuration path for unattended jobs and save the resolved configuration with the experiment. Keep originals, reference images, and processed outputs in separate locations. Record the suite and application versions, source commit or archive checksum, and installed payload ID from diagnostics.

# 3. Prepare the camera and lock the measurement conditions

## Raspberry Pi CSI workflow

1. Attach the supported CSI camera, use a single application at a time, and list the cameras and sensor modes. Pick the actual Picamera2 index or stable camera ID.
2. Run `campreview-rpi.py` or `cam-imgcheck`. Choose source mode, resolution, crop, rotation, and display conditions. CamPreview RPi shows sensor readbacks alongside requested or configured values. Use E for exposure, B for analogue gain, and W for white balance. Enter accepts the shown exposure or gain default. Type `cancel` to keep the current setting. Measure exposure with `autoexp-rpi.py` if needed. Avoid clipping the reference target and movement during the exposure.
3. Use `awbgains-rpi.py` to measure red and blue gains with a neutral target. Apply both gains to the capture tool when locking white balance. The companion Color Calibration Guide covers calibration and verification.
4. Save the settings, focus and validate the ROI, and make a short still or timelapse pilot. Compare the output geometry and per-frame metadata with the intended conditions.

```sh
camera-rpi.py --list-cameras
camera-rpi.py --camera 0 --list-modes
camera-config.py rpi --list-controls
cam-imgcheck --camera 0 --shutter 8000 --ag 1
```

These settings illustrate syntax only. `cam-imgcheck --shutter` takes microseconds. Raspberry Pi still and timelapse `--exposure` take milliseconds. Analog gain is a multiplier. Where supported, ISO is 100 × analog gain and excludes digital gain. Exposure, capture cadence, and preview rate are separate controls. Long exposure may reduce camera cadence.

## USB/UVC workflow

1. List cameras and capture modes for the target device. On Linux, use the stable `/dev/v4l/by-id/` capture node or a unique hardware selector when appropriate. On Windows, use the DirectShow device and exact PnP instance ID when names are ambiguous.
2. Use `campreview-usb.py` on Linux or the acquisition application's preview. Check framing and the driver exposure and white-balance readbacks. USB gain is shown in device units. Use `autoexp-usb.py` and `awbcal-usb.py` on supported Linux hardware. On Windows select the supported camera controls or use the temperature-characterization tools in the companion guide.

Both Python preview windows fit the desktop while preserving the displayed image's aspect ratio. Space toggles a distinct ROI, R rotates, Z zooms around the pointer, and P freezes the view. Use T to hide text and F for fullscreen. These display controls leave the camera stream settings intact.
3. Inspect the active configuration, format, and readback after settling. Test the identical advertised resolution, pixel format, and frame rate on the target host.
4. Record the configuration and run a short still or video pilot. Confirm the selected device and output geometry before a longer run.

```sh
camera-usb.py --list-cameras
camera-config.py usb --list-modes
camera-config.py usb --list-controls
tlcam-usb.py --check
```

Gain units and exposure support depend on the USB camera and backend. UVC still metadata captures camera identity and observable receipt time. The APIs used here do not provide verified frame-specific sensor timestamps, exposure, or gain for those paths.

# 4. Focus, compose, and select an ROI

Use fixed lighting, exposure, and gain and choose a textured stationary target. Run `cam-imgcheck` with a Raspberry Pi CSI camera and select LIVE FAST for a responsive lores preview or LIVE VERIFIED for main-stream inspection. Keep the stream and target fixed when comparing sharpness. Enter or Space requests a verified still for review, S saves in the applicable mode, L returns to live, and P holds or resumes the live display. F runs a single autofocus cycle on supported cameras. Press ? for the grouped keyboard help. Use Tab and Shift+Tab if the in-image help has more than one page. To select a manual ROI, drag from inside the image in LIVE or PAUSED and release to apply the outline. The display preserves the configured aspect ratio, including after rotation. A paused lores save has lores dimensions. Capture a settled main still for full-resolution inspection.

```sh
cam-imgcheck --camera 0 --sharpness-history --sharpness-seconds 60
```

| Key | Action |
| --- | --- |
| Z / N | Toggle the graph or switch between the active analysis area and the full field. |
| 6 / 4 / 5 | Move the graph to the next corner or lower/raise its background opacity. |
| Backspace | Clear the graph and its observed maximum. |
| H / Y / 7 / 8 | Toggle or move the histogram, or adjust its own background opacity. |
| X / P | Switch FAST and VERIFIED, or pause and resume the live display. |

The graph is off by default. It scrolls on host monotonic elapsed seconds, with a default 60-second window and a sample rate up to 5 Hz. The default active scope uses the ROI when present and the full field otherwise. Set full-field scope with `--sharpness-scope fov`. Set the initial corner with `--sharpness-position` and the background coverage with `--sharpness-opacity` (default 76 percent). Now and Max display rounded integers with thousands separators. They occupy two lines when the combined text is too wide. Max remains since reset even after the peak scrolls out of view. Changing the measurement area, native geometry, or FAST/VERIFIED mode clears incompatible values. The graph holds during pause and still review. Laplacian variance is a relative focusing signal, affected by exposure, noise, target texture, and image sampling. Keep the histogram on if it helps check clipping.

![Cam-imgcheck with the sharpness history and histogram. The application window uses synthetic chart pixels with changing blur and a 12-second display window. The numbers are illustrative.](../cam-imgcheck/live-sharpness.png)

Use `roi-camera-rpi.py` or `roi-camera-usb.py` for a live ROI, or `roi-select.py` for an existing image. Use `roi-select-ar.py` to impose an aspect ratio. Inspect the saved coordinates with `roi-info.py` and compare the selected area with a known reference image. Recreate or revalidate the ROI when changing source dimensions, cropping, or camera position. Supply an explicit ROI for a run that depends on it. If you request an invalid or unavailable ROI, resolve the reported problem before measuring. A missing optional ROI can leave the application in full-field mode. `roiapps.py` remains a separate menu.

# 5. Capture comparable still images

Use the same camera, geometry, illumination, focus, exposure, gain, white balance, and encoding across the series. Include a reference target or independent control image when comparing sessions. Choose PNG for lossless still storage if available. Retain the original file and sidecar, and write cropped and enhanced versions separately.

```sh
camera-rpi.py --camera 0 --once --format png --output-dir ./still
camera-usb.py --help
```

Camera RPi uses . (dot) for 20 ms and 0 for automatic exposure. When you capture with the live window open, the brief capture preview and saved still come from the same sensor request. They may differ slightly due to scaling or stream processing. Inspect frame-specific readback while automatic exposure or white balance is adjusting. For a Pi manual shot, add the measured `--exposure`, `--gain`, `--rgain`, and `--bgain` values and verify the resulting metadata against the request. Use `--roi FILE` where supported, or capture full fields and crop offline with `roi-crop.py`. On USB use the controls exposed by your backend and inspect the first output. Image metadata can include attribution, timestamp, and camera settings when available from the same request. Provide the project-approved artist and copyright details before saving. Keep the capture resolution distinct from the on-screen preview dimensions. [Still camera guidance](repo:apps/capture/rpi/rpi_still/README.md)

# 6. Run timelapse and motion-triggered acquisition

Prepare the selected camera, storage, and clock. Estimate total bytes from a short run in the actual format. Set the capture interval with room for exposure and save time. Leave processing and unnecessary display work out of a long acquisition. The following trial examples capture up to five frames in a new measurement location.

```sh
tlcam-rpi.py --camera 0 --auto-start --interval 2 \
  --max-frames 5 --output-dir ./timelapse
tlcam-usb.py --check
tlcam-usb.py -I 2 -n 5 --no-preview
```

Pi timelapse can align and preview before Enter starts a run. Bracket keys adjust display FPS without changing the scheduled capture interval. During capture, inspect saved, failed, and missed counts. End the run through the program's documented stop control. Preserve the session metadata, CSV or JSONL logs, and images together.

Use Pi `--motion --motion-interval 1 --detect-interval 0.5` for a full-session motion rule, or use a `--schedule` file for a planned sequence. For USB use the shared tlcam schedule and bundled examples. A static baseline lets you choose a threshold above sensor noise and light flicker. Test the intended motion and keep the ROI, channel, threshold, hold behavior, and reference policy in the experiment record. Pi motion detections can write before/after PNGs with a metadata record while scheduled images continue on the capture grid. The Full USB recorder supports motion or programmed recording where configured. Light Edition does not offer that feature. [Pi timelapse](repo:apps/capture/rpi/rpi_timelapse/README.md) · [USB scheduling and motion](repo:apps/capture/usb/README.md)

# 7. Record video and extract frame timing

For Pi CSI use `vrecorder-le-rpi.py` for a simple sensor-timed FFV1/MKV workflow. Use `vrecorder-full-rpi.py` when you need Full finalization and can record to ext4. Use `vrecorder_le.py` for USB Light Edition on Raspberry Pi OS, Ubuntu, or Windows. Select the advertised camera mode and recording view. The Ubuntu `vrecorder-usb.py` Full recorder uses its selected FFmpeg SDK and has additional requirements. Check free space and run a short recording before unattended use.

```sh
vrecorder_le.py -i --preview on
vid2pic.py clip.mkv --png
vid2pic.py clip.mkv --pts-only
```

Keep the original container plus the recorder's logs and sidecars. Use `vrecorder-playback.py` for recorder information and timing export, `video-timing.py` to inspect packet timestamps and gaps, and `vid2pic.py` to extract original presentation times with frames. The last two examples are alternative extraction modes. When retiming or rescaling, create a derivative with `video-retime.py` or `video-rescale.py` and record changed geometry and timebase. Preserve timestamps with their frame filenames. A nominal FPS alone cannot recover the original timing when frames were delayed, dropped, or unevenly spaced. [Recorder variants](repo:docs/architecture/VRECORDER_LIGHT_EDITIONS.md)

# 8. Interpret timestamps and verify datasets

Distinguish scheduled due time, sensor or device timestamp, host receipt, and capture-to-save duration. Pi CSI can record sensor time and same-request metadata. UVC paths may record receipt rather than exposure start. Video packet PTS describes presentation order and relative time and is not automatically an exposure clock. Keep UTC offsets and clock-correlation information when combining records from multiple instruments.

Copy the complete dataset directory with all files. New dataset-relative references let a moved session be verified without depending on the acquisition machine. The Pi timelapse verifier checks the session and capture records, decodes images, and compares available checksums. Legacy path forms are mapped by filename within the current dataset. Check the verifier's nonzero exit as a measurement issue and preserve the original for diagnosis.

```sh
python3 scripts/tools/verify-timelapse.py /path/to/measurement \
  --expect-count 5
```

Run the supporting script from the source checkout in an environment with Pillow. Checksum agreement and successful decoding support file integrity. Compare timings, camera controls, calibration, and reference images to assess scientific suitability. Embedded EXIF or XMP content depends on format, application, and API. Preserve the sidecar for detail and note any legacy export that omits tags. [Metadata specification](repo:docs/architecture/CAMERA_IMAGE_METADATA.md)

# 9. Establish a scale and correct perspective

Place a calibrated grid or scale in the object plane and keep the camera rigid. Use the same camera, zoom, focus, geometry, and working distance as the measurements. Measure known feature separations with `calen.py` or a periodic scale with `calscale.py`. Enter the certified physical pitch or reference dimension and its unit. Record pixels per unit, direction, fitting choices, and independent residual checks. `pitch.py` measures periodic spacing in a test image or series. Recalibrate after changing capture geometry.

For an oblique camera, capture a coplanar grid. Run `ptransform_extended.py` on its image, select the four outer grid intersections, and confirm the cell counts and physical dimensions. Save the calibration JSON. Apply it only to same-geometry frames using `ptbatch.py`. Verify distances at several locations in the rectified plane before using dimensions downstream.

```sh
ptransform_extended.py calibration-grid.jpg
ptbatch.py rectified-calibration-grid-calibration.json \
  --input-dir frames --output-dir rectified --format png
calscale.py calibration-grid.jpg -p
```

The example filenames are illustrative. Replace them with your own inputs. The transform corrects planar perspective. A target outside the plane and uncorrected lens distortion can introduce position-dependent error. Check the experimental automatic grid-count suggestion against the physical grid. [Perspective procedures](repo:apps/geometry/perspective/README.md)

# 10. Analyze color, position, and time

For frame-wise RGB intensity, select original or consistently cropped images with matched geometry and exposure. Run `rgbmean.py` in a directory of frames and join the recorded timestamp table. It writes `rgb.csv` with channel and unweighted BW means. Plot the series with `rgb-scatter.py`. Use `rgb-iratios.py` for within-frame ratios or `rgbratio.py` for matched test/reference series. Avoid ratios near zero signal. Use `rgb-histograms.py` and `rgbinfo.py` to check clipping and channel behavior. Digital numbers depend on bit depth and image processing. Apply the Color Calibration Guide when comparing illumination or devices.

```sh
rgbmean.py --timestamps /path/to/frame-times.csv
rgb-scatter.py -f rgb.csv
```

Extract timed image series with `vid2pic.py` if the source is video. For an image sequence without measured timing, document any assumed interval before treating it as seconds. For rate estimates use `rgb-der.py` on a timed series. Retain the unfiltered data if using `rgb-sgraph.py` to smooth first and record its window parameters.

Use `rgbxy.py` for row and column RGB profiles, `imgprof.py` for image intensity profiles, and `mgiprofile.py` for normalized column profiles and a position-by-frame matrix. Apply the spatial scale to convert pixels to physical units. `rgbxy-peaks.py` identifies profile features, `rgbxy-masd.py` compares successive profiles, and `build_maps.py` aggregates profiles into maps. Check alignment and common coverage before interpreting differences.

For derived images use `levels-batch.py`, `resize-batch.py`, `pics2png.py`, or the RGB split/merge commands. Keep source depth and encoding in mind. Level adjustment changes digital numbers and resizing changes sampling. Use quantitative measurements from original calibrated data or a documented, validated processing pipeline. [Color-analysis guidance](repo:docs/testing/COLOUR_ANALYSIS.md)

# 11. Monitor resources and troubleshoot

The standalone Linux resource logger samples a running process and host state. Use its process ID and a new CSV. Analyze after capture, optionally with a plot. Record PID, directory, hardware and cooling conditions privately where needed. Sustained resource changes require comparable conditions and duration. A short PID trace establishes neither long-run stability nor thermal equilibrium.

```sh
python3 scripts/reslog.py 12345 preview.csv --interval 5
python3 scripts/tools/analyze-reslog.py preview.csv --plot preview.png
```

| Symptom | Check |
| --- | --- |
| Camera missing or busy | List devices and supported modes. Close the other camera client. Check the device's access permissions and the installed interpreter. |
| Image brightness or color changes | Compare requested and applied controls. Allow settling and lock supported automatic functions for comparable acquisition. |
| ROI mismatch | Inspect its source dimensions and rotation. Regenerate it against the current source geometry. |
| Preview too slow | Reduce the display rate or use headless mode. Check actual recorded timing separately. |
| Gaps or failed saves | Check exposure, filesystem capacity and recorder format, and compare timestamps and failure/missed counters. |
| Unexpected install or launch failure | Run diagnostics and check the exact installed version, environment, dependencies, and working directory. |

Normal camera output shows relevant settings, controls, results, warnings and errors. Add `-v` or `--verbose` for configuration, source settings, and timing when supported. Use `--debug` for backend diagnostics. Save complete messages with a reproducible command when investigating a failure. Physical IMX477 and unavailable USB verification, 24-hour/72-hour/week-long runs, thermal equilibrium, and the 1,000-cycle lifecycle test are deferred for this release. For support and brief smoke tests see [release verification](repo:docs/testing/RELEASE_1_2_3.md) and [resource monitoring](repo:docs/testing/RESOURCE_MONITORING.md).

# 12. Application reference

The reference lists each catalog command, including optional and platform-specific entries. Pi means Raspberry Pi OS. A listed application may require a particular camera, dependencies, and working desktop. Typical inputs, controls and outputs after installation appear under each command. Actual availability depends on your installed selection. Use the command's help or interactive prompts before a measurement.

{{APPLICATION_REFERENCE}}

# 13. Supporting utilities and references

| Supporting utility | Access and use |
| --- | --- |
| Resource logger | `scripts/reslog.py` uses Linux procfs and sysfs to sample CPU, RSS, descriptors, and optional device/firmware metrics. It is run from the source tree. |
| Resource analysis | `scripts/tools/analyze-reslog.py` summarizes resource CSV logs and optionally writes a Matplotlib plot. |
| Timelapse integrity verifier | `scripts/tools/verify-timelapse.py` checks the dataset in place or after copying and accepts an expected frame count or final SHA-256. |
| Installer and diagnostics | `install.sh`, `update.sh`, `diagnose.sh`, and `remove.sh` manage Linux deployments. Windows uses the PowerShell dispatcher. |

- [Source repository and attribution](https://github.com/kmiikki/scientific-imaging)
- [Application catalog](repo:docs/installation/SCIENTIFIC_IMAGING_APP_CATALOG.md) and [version inventory](repo:docs/installation/APPLICATION_VERSIONS.md)
- [Metadata specification](repo:docs/architecture/CAMERA_IMAGE_METADATA.md) and [camera feature inventory](repo:docs/testing/CAMERA_FEATURE_PARITY.md)
- [Cam-imgcheck controls](repo:docs/cam-imgcheck/README.md) and [scientific verification](repo:docs/testing/RELEASE_1_2_3.md)
- Kim Miikki and Alp Karakoç, [Raspberry Pi High Speed Camera Software](https://github.com/kmiikki/rpi-camera/blob/master/documentation/Raspberry_Pi_High_Speed_Camera_Software.pdf). October 26, 2020. Historical reference for the sequence from composition and ROI through exposure, calibration, capture, and analysis. Section 8.9 describes the earlier live sharpness monitor.
- Kim Miikki, [Raspberry Pi AWB determination methods and their statistical analyses](https://github.com/kmiikki/rpi-camera/blob/master/documentation/Raspberry_Pi_AWB_determination_methods_and_their_statistical_analyses.pdf). Historical calibration reference.
- [Project license](repo:LICENSE) and [third-party notices](repo:THIRD_PARTY_NOTICES.md)
