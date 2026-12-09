# ROI Camera — Raspberry Pi / Picamera2

`roi-camera-rpi.py` ports the USB workflow to Picamera2 and reuses `roi-select.py`
for live and file selection. Run in the `/opt/rpi` camera environment (for example,
`conda activate /opt/rpi`) with Picamera2/libcamera, OpenCV and NumPy, from a
working graphical desktop terminal. Import and --help do not discover/open cameras.

```bash
/opt/rpi/bin/python apps/roi/editor/roi-camera-rpi.py --help
```

## Selection and capture

`--camera INDEX` means Picamera2's reported Num index; `--device ID` selects exact
Id; `-n/--camera-number N` is a one-based list position. Multiple cameras prompt
unless selected explicitly. Sensor model is never inferred from index.

`--list-cameras` does not start streaming; `--list-modes --camera INDEX` opens the
camera for property inspection without streaming. `--sensor-mode N` is zero-based.
Default mode maximizes pixel count, then bit depth. Image size precedence is
`-r WIDTHxHEIGHT`, rpicam.json resolution, then sensor mode. Unreported geometry
changes are rejected. Different aspect ratios may ISP-crop sensor FOV; saved FOV
means the complete configured stream, not necessarily the entire sensor.

`-c/--config` selects explicit RPi configuration. Otherwise camera_common resolves
rpicam.json from the existing output directory and two parents. CLI overrides
configuration, which is never written back. Output directory must already exist.

`-e/--exposure MS` converts milliseconds to integer microseconds without USB's
100 µs quantization. `-g/--gain` is an analogue multiplier, not a USB register.
Out-of-range requests are rejected. Exposure defaults to AE unless configured
manual. Entering manual exposure retains last metadata gain unless explicitly
selected; before the first frame it uses 1× or camera minimum. Returning to AE
restores automatic gain unless gain was explicitly fixed.

ExposureTime, AnalogueGain and FrameDurationLimits bounds come from the configured
camera. Long exposure can slow preview. After controls change, discard at least
three frames and require three consecutive acceptable readbacks. The verification
window is 16 requests, with up to two extra confirmations only for an already
started success streak (18 maximum). Individual timeouts depend on exposure.
Interactive focus failure returns to the menu and offers verified-position restore;
CLI failure exits. A request is never represented as measurement.

Picamera2 RGB888 yields BGR-ordered NumPy pixels for OpenCV. Image/metadata share
one CompletedRequest, pixels are copied and the request released in finally.
Errors, interrupts and timeouts close the camera. See the
[Picamera2 manual](https://datasheets.raspberrypi.com/camera/picamera2-manual.pdf).

## Keyboard and mouse

| Control | Live selection |
|---|---|
| Left drag | ROI, with existing edge/black-margin handling |
| Right click | Clear selection |
| Enter / Space | Accept selection and exactly that frame's pixels |
| P | Freeze/unfreeze |
| R | Rotate display 90°; map ROI to native coordinates |
| Z | 1×/2×/4×/6×/8× zoom around mouse |
| G / I | Display-only grayscale/inverse |
| F | Fullscreen |
| 0 / . / + / − | AE / manual 20 ms / increase / decrease exposure |
| A | Terminal AF menu, only supported cameras |
| W | Terminal WB menu |
| Esc / Q / C | Cancel |

A/W use the invoking terminal. Focus menu: auto, lock, distance, raw (value alias).
Distance is preferred manually: 75mm, 7.5cm, 0.075m, 1m, 10m, inf. Case, surrounding
space, space before unit and decimal comma are accepted. raw accepts dioptres.
restore re-applies the previous accepted LensPosition manually and verifies it.
Failures are recorded before retry. cancel after failed change first restores;
failed restore leaves the menu open and no uncertain frame is accepted.

Return keyboard focus to preview after terminal entry. Noninteractive runs use
CLI. AF/WB state/readback appear in title and a separate overlay, even fullscreen,
without changing source pixels or ROI. Frozen display/saved metadata belongs to
the frozen frame; later settings appear only after unfreeze.

`--legacy-file` first captures full FOV, then invokes roi-select.py with the same
Python. Legacy G/I affect saved images as in USB; 1×/2×/4× zoom is display-only.
Live P/R belong to the live editor. `--selector FILE` requires the same interface:
select_roi_live() for live, the existing ROI file CLI/storage for legacy.
roi-select-ar remains a separate aspect/grid editor.

## Autofocus and white balance

AF support requires reported AfMode/LensPosition; lock additionally requires
AfTrigger. IMX477 microscope focus is mechanical. Unsupported AF hides its menu
and rejects explicit AF requests.

| Option | Behavior |
|---|---|
| `--af-mode auto` | AfModeEnum.Continuous, default on AF cameras |
| `--af-mode manual --af-lock` | autofocus_cycle success + Focused metadata, read actual position, set Manual and reverify |
| `--focus-distance 75mm` / `inf` | Nominal LP=1/metres, inf=0; select Manual and verify |
| `--lens-position VALUE` | Validate camera bounds, set Manual position and verify |
| `--wb-mode auto` | AwbEnable=True, default absent manual config |
| `--rgain R --bgain B` | Manual WB, AwbEnable=False, ColourGains=(R,B) |
| `--wb-mode manual --rgain R --bgain B` | Explicit manual; both gains may instead come from configuration |

AF lock/distance/lens-position are mutually exclusive. Distance/position imply
manual; explicit auto conflicts. Gain requests must be a pair and cannot combine
with auto WB. No Kelvin/CT option. AF search timeout is at least 30 s and grows for
long exposures. True alone is insufficient: reapply the found position in Manual
and verify.

Three successive LensPosition readbacks must be within max(.01 D,1% of request),
exposure max(100 µs,2%), analogue gain max(.05,5%). These are verification tolerances,
not camera limits or optical guarantees. ColourGains requires exact float32
representation agreement, retaining original request and controller float32 pair
separately. No camera-specific gain normalization.

AF/WB/exposure modes are independent. Auto WB gains are observations, not verified
fixed requests; continuous AF is not locked. Manual AfState=Idle is normal and
needs no Focused state. Search success, positional verification and optical
sharpness are different. Inverse-LP distance is nominal, not calibrated physical
focus. Failed search/readback rejects the new accepted ROI set.

## Output and compatibility

- roi-fov.png: full accepted stream, not enlarged preview.
- roi.json: unchanged v1.0, inclusive x1/y1 and relative coordinates.
- roi.png: final even-aligned JSON ROI from the same FOV pixels.
- roi-camera-metadata.json: separate camera data; no AF/WB schema expansion.

capture records camera model/index/Id, AF support/method, requested/found/actual
position, search and verification. requested_distance retains original/normalized
value/unit and metres. Infinity uses standard JSON metres:null, infinite:true,
requested LP 0. actual_nominal_distance is an estimate; optical_focus_verified is
false. WB retains mode, original request, float32 controller values, ColourGains
and verification. Exposure/gain requests/readbacks and accepted request metadata
are preserved separately.

A failed camera operation creates roi-camera-error-<timestamp>-<unique>.json with
accepted_frame:null, requested states, search result and latest observed metadata.
requested_controls separates exposure/gain/WB/focus auto/manual modes.
verification_history records requested, observed, tolerance, passed, required,
mode and reason per frame, including timestamps, post-command exposure, initial
discard and success streak. Automatic controls need no fixed-value equality.
Focused is checked during AF search before Manual. Failure does not overwrite
previous accepted metadata/ROI.

Existing four outputs prompt once; -f/--force authorizes replacement. Existing
outputs in noninteractive runs require -f. Stage files, verify image/JSON agreement,
then publish. Cancellation publishes no legacy FOV either. Handled publication
failure restores previous files. Without force, hard links prevent a raced file
overwrite. Even force rejects symlinks. .roi-camera.lock serializes this program;
multi-file publication is **not a power-loss-atomic transaction**, and unrelated
tools may not honor the lock.

| ROI module | Version and distinction |
|---|---|
| shared/usb-tools/camera_tests_10/roi_common.py | 0.2.2 explicitly selected here; even alignment preserves top-left |
| apps/capture/usb/camera_shared/roi_common.py | 0.2.2 API, additionally validates boolean roi.relative_enabled |
| shared/usb-tools/camera_tests_10/local.bin/roi_common.py | 0.2.0 may move edge anchor left/up when growing odd ROI; lacks timestamped_roi_filename, validate_roi, resolve_roi |

All use ROI JSON 1.0's basic fields. The affected USB/editor entrypoints now locate
the intended shared helper relative to their resolved source/payload path; this
does not merge or replace module versions. RPi also binds the shared 0.2.2 helper
for live/legacy subprocesses. AWB/sharpness readers require at least 16×16 pixels;
smaller editor ROIs remain schema-valid. Relative use at another resolution needs
consumer opt-in and equal aspect ratio.

## Camera-free tests

```bash
/opt/rpi/bin/python tests/rpi_roi_camera/test_roi_camera.py
/opt/rpi/bin/python tests/rpi_roi_camera/run_existing_tests.py
```

Mocks cover geometry, rotation, zoom/mouse, freezing/fullscreen overlay, live/legacy
publication, CLI/configuration/metadata and camera failures. AF/WB cases include
success/failure/timeout/missing metadata/bounds/conflicting readback/frozen-frame
provenance. The existing-test driver stages the older adjacent-file layout only
in a temporary directory for test_roi_camera_usb, test_roi_select and
ROIParityTests; it does not discover/open cameras.

Historical port evidence: 74/74 new and 25/25 existing cases, syntax/help from an
unrelated directory, and seven geometry/display helper ASTs equal to USB. Later
endpoint diagnostics reached 94/94 ROI cases plus 25/25 existing regressions.
A prior OpenCV/GDAL libavif build/runtime mismatch (1.2.1/1.4.1) did not prevent
PNG tests. These are software results, not GUI/camera acceptance.

## Hardware procedure

These commands require an authorized hardware session. Verify indices; the example
0=IMX477/1=IMX708 arrangement is not an application assumption.

```bash
/opt/rpi/bin/python apps/roi/editor/roi-camera-rpi.py --list-cameras
/opt/rpi/bin/python apps/roi/editor/roi-camera-rpi.py --camera 0 --list-modes
/opt/rpi/bin/python apps/roi/editor/roi-camera-rpi.py --camera 1 --list-modes
mkdir -p results/roi-imx477 results/roi-imx708 results/roi-imx708-lock results/roi-legacy

# IMX477: mechanical rail focus, AE and auto WB.
/opt/rpi/bin/python apps/roi/editor/roi-camera-rpi.py --camera 0 -r 1280x960 --wb-mode auto -o results/roi-imx477

# IMX708: continuous AF, AE and auto WB.
/opt/rpi/bin/python apps/roi/editor/roi-camera-rpi.py --camera 1 -r 1280x720 --af-mode auto --wb-mode auto -o results/roi-imx708

# IMX708: successful AF search, position lock and verification.
/opt/rpi/bin/python apps/roi/editor/roi-camera-rpi.py --camera 1 -r 1280x720 --af-mode manual --af-lock -o results/roi-imx708-lock

# IMX477: legacy capture-then-select workflow.
/opt/rpi/bin/python apps/roi/editor/roi-camera-rpi.py --camera 0 -r 1280x960 --legacy-file -o results/roi-legacy
```

Test A→distance and A→raw (value alias); bounds are checked without clamping.
CLI accepts `--camera 1 --focus-distance 75mm`, or inf. Use actual camera limits
and individually chosen WB values in the following example:

```bash
# Choose LENS_VALUE within reported camera bounds; RGAIN/BGAIN
# are chosen for this individual camera and setup.
/opt/rpi/bin/python apps/roi/editor/roi-camera-rpi.py --camera 1 --af-mode manual \
  --lens-position "$LENS_VALUE" --wb-mode manual --rgain "$RGAIN" --bgain "$BGAIN" \
  -e 20 -g 1 -o results/roi-imx708 -f
```

On each camera test display/selection keys, edge drags, controls and Q/Esc/window
close/Ctrl-C. ROI PNG must exactly match JSON's FOV crop; zoom must not alter saved
FOV; post-freeze control changes must not rewrite old accepted metadata. Check
replacement cancellation, legacy-editor cancellation and camera release/reopen.
IMX708 needs continuous response, successful/failed lock, manual position and
WB auto/manual checks. IMX477 must hide AF and reject explicit AF. NoIR gains are
not compared with another camera's gains as an acceptance criterion.

## Endpoint diagnostics and temperature

SensorTemperature is retained for accepted and failed frames.
`--sensor-temperature-warn CELSIUS` is an optional diagnostic threshold, warning
once per excursion. Default is unset because no manufacturer safety limit has
been validated here. Temperature neither accepts nor rejects LensPosition.
[Libcamera SensorTemperature/AfMode](https://github.com/raspberrypi/libcamera/blob/main/src/libcamera/control_ids_core.yaml)
defines internal sensor/module temperature with device-dependent range. Observed
69°C/80°C values are not ambient operating-temperature specifications.

## Aspect-ratio editor 0.17.0

Run `roi-select-ar.py` and press Enter at the image prompt to generate a
reference image. Enter at the width and height prompts accepts 1920 × 1080.
Enter any positive even width and height for custom dimensions. Ctrl+C cancels.

In the aspect-ratio crop and resize positioning window, arrows move by the
small step and Shift+arrows use the large step. Both sizes appear below the
image. Press **+** to double them, **-** to halve them with integer rounding
down, or **0** to restore 1 and 10 pixels. The steps stay between one pixel and
the larger image dimension, with room for the default 10 on small images.
Changing a step leaves the ROI coordinates and size as they are. In Grid ROI
mode, arrows still add or remove grid splits.

![ROI movement steps on a generated 1920 × 1080 image](../../../docs/testing/phase1/roi-steps.png)
