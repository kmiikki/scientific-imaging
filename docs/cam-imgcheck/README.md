# Cam-imgcheck v0.3.2

Check Raspberry Pi CSI camera exposure settings and still-image brightness.
The launcher is under `apps/capture/rpi/cam-imgcheck/`; its `source/` subdirectory
contains the SPi patch to the [v0.1.2 import](../testing/CAM_IMGCHECK_IMPORT.md). Its application-specific modules do not
replace other applications' shared code.

## Launch and dependencies

From the repository root, using Python with the camera dependencies:

```bash
python3 -B apps/capture/rpi/cam-imgcheck/cam-imgcheck.py --help
python3 -B apps/capture/rpi/cam-imgcheck/cam-imgcheck.py --version
python3 -B apps/capture/rpi/cam-imgcheck/cam-imgcheck.py --camera 0 --shutter 20000 --ag 2
```

`--shutter` is in microseconds and `--ag` is a multiplier. `--list-cameras` shows CSI
cameras with their original Picamera2 indices. A single CSI camera is selected
automatically. With several, a terminal opens the selection menu automatically
(`-i` is also accepted). In scripted use select `--camera INDEX` or `--camera-id ID`.
USB/UVC cameras are excluded. Use `--sensor-mode` and `--resolution WxH` for geometry.
`--awb`/`--awbgains R,B` controls white balance; `--lock-controls` freezes measured
startup EXP/AG/WB. Select an area with `--roi-file FILE` or `--roi-px X,Y,W,H`.
`--rotate`, `--format png|jpg` and `--output-dir DIR` control output.
`--start-mode review` starts in STILL REVIEW. `--once` captures a headless
verified still. The in-window guide opens with ?. Use Tab when the guide or
measurements span multiple pages. The compact bar and grouped guide use 16 px
Inter Semibold key labels (`#E8E8E8`) and Inter Regular action text (`#B8B8B8`).
T displays measurements and Q/Esc exits. Expanded help keeps related controls
together in aligned columns and uses the space below or next to the preview
according to the image shape and available desktop area.

The camera image and its overlays use the configured view's aspect ratio in
every rotation. `--display-width` and `--display-height` limit the on-screen
image. Camera stream sizes and the measurement and capture pixels are
independent of these display limits. Start a manual ROI inside the image
and drag in any direction in LIVE or PAUSED. The yellow outline follows the
pointer and stops at the image edge. Release to apply the ROI and update its
analysis.

![LIVE FAST and the compact shortcut bar using synthetic camera pixels](live-fast.png)

The expanded keyboard guide fits below the image when space permits. On
smaller work areas, the guide overlays the image and keeps the preview size.
Use Tab and Shift+Tab to move between numbered pages. Exposure and gain
readbacks wrap at parameter boundaries.

![Paused main view and the expanded keyboard guide using synthetic camera pixels](sharpness-paused-help.png)

[Keyboard comparison at normal window sizes](../testing/PHASE_1_ACCEPTANCE.md#visual-comparison-for-the-operator)

| Key | Action |
|---|---|
| Z | Show or hide the Laplacian variance history. |
| N | Change the graph measurement between the active analysis area and the full field. |
| 6 | Move the sharpness graph to the next corner. |
| 4 / 5 | Decrease or increase the sharpness graph background opacity. |
| Backspace | Clear the graph and its observed maximum. |
| H | Show or hide the histogram. |
| Y | Move the histogram to the next corner. |
| 7 / 8 | Decrease or increase the histogram background opacity in overlay mode. |
| D / J | Change the histogram background with D or channels with J. |
| X | Toggle LIVE FAST / LIVE VERIFIED. |
| P | Hold the displayed live frame. Press P again for current live frames. |
| S in LIVE | Capture and save a new settled main still. |
| S in PAUSED | Save the frozen view at its source resolution. The footer shows the pixel size. |
| S in STILL REVIEW | Save the reviewed still with its original save region and current rotation. |
| Space / Enter | Capture a new verified still for review. FAST first presents an approvable main reference. |
| L | Return to live or cancel the displayed reference. |

Use F for a single autofocus cycle on supported cameras. Camera RPi uses F for
fullscreen. The Phase 1 replacement for the old Cam-imgcheck P capture-and-save
shortcut is S in LIVE. The saved frame or measurement ROI contains camera pixels,
with the selected crop and rotation applied before encoding.

Dependencies are Python, NumPy, OpenCV, Pillow and, for camera use, Picamera2 and
libcamera. The GUI uses OpenCV HighGUI and Pillow with FreeType. Both Inter
faces and their license are included in the bundle. The bundle
does not declare universal minimum package versions. The current
[application installer](../installation/SCIENTIFIC_IMAGING_APPS.md) installs
`--app cam-imgcheck`; `scripts/install-rpi-python.sh` does not install it.
The bundled `source/scripts/install-cam-imgcheck.py --prefix PREFIX` is its older,
separate application-specific installation method, not a replacement lifecycle.

With Qt HighGUI on a Wayland desktop that also provides XWayland, the
application selects native Wayland when its Qt supplies the platform plugin.
When the matching Qt only supplies XCB, it opens through XWayland. A caller's
`QT_QPA_PLATFORM` takes precedence. For example, run
`QT_QPA_PLATFORM=xcb cam-imgcheck --camera 0` to select XCB for one launch.

An absolute launcher path works from another working directory. `rpicam.json`,
ROI lookup and relative outputs remain working-directory based. `roi.json` lookup
uses current, parent and grandparent directories; an invalid nearest file is not
silently skipped. A bundled example is
`apps/capture/rpi/cam-imgcheck/source/examples/cam-imgcheck/roi.json`.

## Focus with sharpness history

Start the optional graph with Z or `--sharpness-history`. The graph starts
at the top left and the visible histogram at the bottom right. The controls work
independently. If both use the same corner and the image has room, the sharpness
graph is drawn inward from the histogram. Use `--sharpness-position` and
`--sharpness-opacity` to set the initial graph corner and background coverage.
Use `--sharpness-seconds 30` to change the 60 s window.
The horizontal axis is host monotonic elapsed time relative to the right edge
(`0 s`). The graph samples up to five times per second. It displays the latest
Laplacian variance and the highest observed value since the last reset, even
after that peak has scrolled out of view. Now and Max display rounded whole
values with thousands separators. They use separate lines in narrow previews,
leaving the plot height available. Samples retain their full precision.

Use N or `--sharpness-scope fov` to measure the full image while an ROI is active.
The default follows the active analysis region and uses the full field if there is
no active ROI. Changing the measurement area, native stream geometry, or
FAST/VERIFIED setting clears the history. Rotation and view zoom leave the
measurement pixels unchanged. The graph holds while paused or reviewing a still,
and elapsed time advances when live preview resumes.

Focus on a textured, stationary target with fixed exposure, gain and lighting.
Keep the same native stream and region while comparing values. LIVE FAST uses
lores pixels and LIVE VERIFIED uses main pixels. A flat or very small region
can give a zero or unavailable value. Peak variance is a relative focusing aid.

Use `-v` / `--verbose` for configuration and timing and `--debug` for backend
diagnostics. Ordinary output keeps control summaries,
save results, warnings and errors.

![LIVE FAST with the sharpness history and RGB+GRAY histogram on a synthetic focusing chart](live-sharpness.png)

![A 336-pixel live preview of synthetic line pairs, with Now and Max on separate lines above the sharpness plot](sharpness-narrow.png)

## WYSIWYG and limitations

LIVE FAST is the default. It shows RGB lores from the same camera configuration
and field of view. Histograms, clipping and sharpness use the lores pixels and
refresh up to five times per second. The footer shows displayed fps and separates
requested exposure/gain from the displayed frame's camera readback. A control
request can take several sensor frames to appear, especially at long exposures.

LIVE VERIFIED shows settled, full-size RGB888 main frames with per-frame
analysis. The verifier checks fresh sensor timestamps, exposure start after
the request, and consecutive readbacks against manual exposure, gain, white
balance and lens targets where applicable. It retains sensor mode, crop and
per-request metadata. The settle sequence and full-resolution analysis both
increase the time between display updates. Use VERIFIED to judge native-pixel
clipping and sharpness and to compare the displayed main frame with the fresh
main still. The readback verifies camera controls. Optical focus and absolute
photometry require a suitable reference target.

![LIVE VERIFIED and the measurements panel using synthetic camera pixels](live-verified.png)

S in either live mode and `--once` save settled main stills with the same
capture verification and full-resolution analysis. From FAST, Space/Enter
first shows a verified main reference. Enter or Space approves a still for
review and S approves capture and save. With `--save-reference`, S in FAST
also presents the main reference before accepting the pair. VERIFIED can use
its currently displayed main frame directly. Automatic exposure and white
balance may change between requests. The comparison uses uncompressed pixels.

A paused lores save records `camera.frame_role = "paused"`, the lores rectangle,
its corresponding native main rectangle, the original sensor timestamp and
analysis of the frozen pixels. A paused main save retains main pixels.

JPEG and PNG contain EXIF and XMP from the request that supplied the saved
pixels. A reference PNG carries its own request metadata. Optional attribution
comes from `--artist` and `--copyright`, the `capture` block in `rpicam.json`,
or the first line of `artist.txt` in the working directory. Use
`--legacy-copyright` to reuse Artist as Copyright. The JSON sidecar retains
analysis and checksums, and records configuration hashes with dataset-local
paths when available.

One operator-confirmed tr2/IMX708 reference and still pair captured with v0.1.2
passed all nine digital limits at 42,906 µs, gain 2 and manual focus 1.0 D.
The low-contrast gray card was inconclusive. See the [platform matrix](../installation/PLATFORM_MATRIX.md) for the scope of each run.

## Tests and detailed guides

Run the camera-free application regressions from the repository root:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -IB apps/capture/rpi/cam-imgcheck/source/tests/rpi_imgcheck/test_imgcheck.py
PYTHONDONTWRITEBYTECODE=1 python3 -IB apps/capture/rpi/cam-imgcheck/source/tests/rpi_imgcheck/test_sharpness_history.py
```

The detailed bundle guides use `apps/capture/rpi/cam-imgcheck/source/` as their root:

- [Usage and arguments](../../apps/capture/rpi/cam-imgcheck/source/docs/cam-imgcheck/KAYTTO.md)
- [WYSIWYG path and measurement limits](../../apps/capture/rpi/cam-imgcheck/source/docs/cam-imgcheck/WYSIWYG.md)
- [Hardware acceptance procedure](../../apps/capture/rpi/cam-imgcheck/source/docs/cam-imgcheck/LAITETESTIT.md)
- [Version changes](../../apps/capture/rpi/cam-imgcheck/source/docs/cam-imgcheck/MUUTOKSET.md)
