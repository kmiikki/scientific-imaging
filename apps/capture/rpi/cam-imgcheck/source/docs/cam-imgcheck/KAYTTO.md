# cam-imgcheck.py 0.3.2

Commands in this guide run from the bundled `source/` directory. For the repository
launcher, see the [repository usage guide](../../../../../../../docs/cam-imgcheck/README.md).

## Select exposure and accept an image

Use a working graphical camera session. This example selects the reported IMX708
index, 30 ms exposure and gain 2. LIVE FAST displays RGB lores. LIVE VERIFIED and
still captures use the RGB888 main stream from the same configuration.

The preview preserves its aspect ratio when rotated. The grouped help opens
with `?` and fits below or beside the preview. Start a manual ROI inside the
image, drag the yellow outline in LIVE or PAUSED, and release to apply the ROI.
The selection stops at the image edge and is stored in native main coordinates.

Check `--list-cameras` for the index on your Pi. USB/UVC devices do not appear in
the CSI list. The only CSI camera is selected automatically. With several CSI
cameras the menu opens on a terminal, with or without `-i`. For unattended runs
with several cameras use `--camera INDEX` or `--camera-id ID`.

```bash
python3 apps/capture/rpi/cam-imgcheck.py --camera 0 --resolution 1280x720 --shutter 30000 --ag 2 --awb-lock --hist-mode RGB+GRAY --save-reference --output-dir measurement
```

1. Frame the target. LIVE `req/actual` pairs show requested EXP (µs)/AG (multiplier)
   and metadata read from that same frame. Automatic requests show `auto`.
   T reveals white-balance readback.
2. Adjust exposure with +/−, AG with 1/2. The default step is 1/3 EV, factor
   2^(1/3). E accepts exact microseconds (for example 30000); G accepts exact AG
   (2.5). Use a decimal point; Backspace edits, Esc cancels.
3. The displayed frame retains its camera readback while a control change
   is pending. FAST shows current lores frames as the requested setting takes
   effect. VERIFIED waits for confirmed main frames. No preview fps target
   shortens exposure. Requests outside the selected mode's limits are rejected.
   Manual AG fixes exposure while 0 restores automatic exposure with fixed AG.
4. Space/Enter captures a new verified still and enters REVIEW. `WYSIWYG deviation`
   marks an exceeded bound; T shows differences and sensor separation in ms.
   `camera.wysiwyg.sensor_delta_ns` equals still `sensor_timestamp_ns` minus
   `camera.wysiwyg.reference_metadata.SensorTimestamp`. Receive/presentation times
   are separate. Invalid/missing/reversed stamps yield `null`. Brightness and time
   differences stay together even on deviation; brightness judgment uses pixels.
   Changing illumination or automatic controls can explain between-request
   differences. K freezes displayed EXP/AG/R/B gains before acceptance.
5. LIVE S captures and saves a verified still. REVIEW S saves the displayed
   still with its original save region and selected rotation. P pauses or resumes
   LIVE. S in PAUSED saves the held display source and indicates its source
   resolution. L returns to LIVE. Q/Esc/window close exits after an active
   camera/save operation completes.

LIVE FAST is the default. X toggles LIVE VERIFIED and LIVE FAST. FAST samples
lores histograms and statistics about five times per second while preserving
native ROI coordinates. Space/Enter in FAST first opens a verified main
reference. Enter or Space approves the still for review, S approves capture and
save, and L returns to LIVE. FAST S captures immediately unless
`--save-reference` requests an explicitly approved reference. The verified
capture and full main analysis also apply to `--once`.

`--save-reference` writes a matching `-reference.png` when a comparison frame
exists: full main pixels without overlays. JSON records its name, SHA-256, sensor
timestamp and comparison region for later inspection.

## View and rotation

The footer groups the mode and measured display rate, **requested / camera**
EXP/AG, status and common commands. Both the compact bar and expanded guide use
16 px Inter Semibold key labels and Inter Regular action text with distinct gray levels. If the screen is small, Tab advances its
pages or the pages of the measurement panel.

| Key | Action | Startup option |
|---|---|---|
| X | Toggle the LIVE preview stream | `--preview-mode {verified,fast}`, default fast |
| P | Pause or resume LIVE | |
| S | Save a new live still, the paused view or the reviewed still | |
| R | Rotate 90° clockwise, returning after four presses | `--rotate {0,90,180,270}`, default 0 |
| T | Toggle analysis rows and actual window height | `--analysis {show,hide}`, default hide |
| ? | Toggle extended key guide | `--show-keys`, initially closed |
| H | Independently toggle histogram | `--histogram` / `--hide-histogram`, initially visible |
| Z | Toggle live Laplacian variance history | `--sharpness-history`, off by default |
| N | Toggle graph measurement area | `--sharpness-scope active\|fov`, default active |
| 6 | Cycle the sharpness graph corner | `--sharpness-position`, default top-left |
| 4 / 5 | Decrease or increase graph background opacity | `--sharpness-opacity`, default 76% |
| Backspace | Reset history and maximum | `--sharpness-seconds SECONDS` sets the window, default 60 s |

These work in LIVE/REVIEW. Main-window R rotates; W → R enters WB gains. T shows
ROI geometry, RGB/GRAY statistics, sharpness, AF, DigitalGain and WYSIWYG metrics.
Analysis and metadata continue in the compact view.

Mouse selection works on rotated full FOV or enlarged ROI. JSON/manual ROI,
histograms and comparisons use native main coordinates. Saving crops the accepted
still, then rotates PNG/JPEG pixels to the selected save angle. Rotate in REVIEW and
save again to retain the same still in another orientation, with a new numbered
name. The optional full `-reference.png` uses that same save angle. Outputs contain
image content without display overlays.

`source_size` describes the source stream. `saved_xywh` is the pre-rotation
rectangle in `saved_xywh_space`. For a paused preview, `saved_native_xywh`
also records the corresponding main coordinates. `rotation_cw_degrees`
specifies the angle and `saved_size` the written dimensions. A 321×241 ROI
becomes 241×321 at 90°/270°.
`camera.presentation.rotate` records the capture-time display angle.

## White balance, focus and aperture

W opens WB view. A enables AWB; K freezes displayed ColourGains and verifies manual
readback; R accepts a red,blue pair (1.2,1.8); Esc closes. CLI equivalents are
`--awb`, `--awb-lock`, `--awbgains R,B`.

IMX477 aperture/focus are mechanical. `--aperture 5.6` records a user-reported
f-number, separately from any camera `Aperture` readback. IMX708 F/C/M and [ / ]
control one-shot AF, continuous AF, AF lock and lens position (0.1 D steps).
Requested/reported AF windows remain distinct in metadata. ROI Laplacian variance
helps assess focus.

A single AF cycle records the current scan’s Scanning and Focused sensor
timestamps and the lens position from that Focused frame. AF lock also
requests that position in Manual mode and verifies its readback. Check the
saved still’s sharpness on the selected target for optical acceptance.

I cycles reported numeric ISP controls; comma/period decrease/increase. For example,
`--isp-select Contrast --isp Contrast=1.1` selects/sets a supported control.
Repeat `--isp` for different names. Bounds come from the camera. Requests remain
separate from readback; absent readback is `None`. Electronic aperture requires a
reported numeric Aperture control.

## Focus history

Enable the graph with Z. Measure the active analysis area, or use N to select
the full field with an ROI still active. The graph uses the source-stream pixels
and elapsed host monotonic time. The running maximum is retained until reset.
Now and Max use separate lines when the combined text is too wide. The graph
keeps its plotting area and displays rounded whole values with thousands separators.
Hold exposure, gain, lighting and target detail constant while adjusting focus.
This metric supports relative focusing comparisons. Measurements resume in live
mode, and the graph holds during pause and still review. Switching measurement
area or stream geometry starts a fresh comparison.

## ROI and histogram

Native `roi.json` v1.0 lookup uses current, parent and grandparent directories.
The nearest file wins; invalid nearest JSON stops startup. `--roi-file` selects
explicitly; `--roi-px X,Y,W,H` uses native main pixels. Precedence is explicit
source, manual area, JSON, then full FOV. Mapping another resolution requires
`--roi-relative` and equal aspect ratio. The 1280×720 example saves a 321×241 area.

Left-drag selects manual ROI. Cyan marks JSON ROI, green manual ROI. U switches
sources; V toggles enlarged ROI/FOV; B analyzes full FOV; O restores startup
source/view. REVIEW analysis may change, but S retains the still's original save
region.

| Key | Histogram display in either mode |
|---|---|
| H | Hide/show selected curves |
| J | Cycle RGB, GRAY, RGB + GRAY |
| D | Toggle translucent/opaque dark background |
| 7 / 8 | Change background opacity by 5 percentage points; CLI permits every integer 0–100 |
| Y | Cycle corners; default bottom-right |

Defaults are RGB + GRAY, 35% opacity. Curves are drawn after the background.
FOV/active brightness, channel means/medians and low/high clipping fractions use
original pixels and inclusive thresholds. Combined clipping counts each pixel
once. GRAY is OpenCV COLOR_BGR2GRAY on encoded 8-bit pixels (R .299, G .587,
B .114 with integer rounding). Historical `histogram.BW` stores the same GRAY
distribution. Sharpness is `null` when either region dimension is below 16 pixels.

## CLI and files

```bash
python3 apps/capture/rpi/cam-imgcheck.py --list-cameras
python3 apps/capture/rpi/cam-imgcheck.py --camera 0 --list-modes
python3 apps/capture/rpi/cam-imgcheck.py --camera 0 --once --rotate 90 --resolution 1280x720 --roi-file examples/cam-imgcheck/roi.json --capture roi --shutter 20000 --ag 2 --colour-gains 1.2,1.8 --number 1 --no-datetime -o output
python3 apps/capture/rpi/cam-imgcheck.py --camera 1 --start-mode review --af-lock --hist-mode GRAY --hist-opacity 60 --hist-position top-left
```

A single camera may be auto-selected; otherwise use index, exact Id or interactive
selection. Per-camera `rpicam.json` inherits under the application's directory
rules. Explicit CLI values override inherited settings. Default mode maximizes
pixel area, then bit depth. Invalid/conflicting options stop with an error.

`--once` saves one still/JSON without a display (`no displayed reference`).
`--capture active` follows the accepted source; `fov` saves full main; `roi`
requires active ROI. PNG is lossless; JPEG alters levels. Comparison precedes
encoding.

Default names are `img-YYYYMMDD-HHMMSS-ffffff.png`. `--number 1` uses
`img-YYYYMMDD-HHMMSS-0001.png`; `--no-datetime --number 1` uses `img-0001.png`.
Numbers advance after successful saves and can exceed the minimum width.
Existing names are rejected. JSON records sensor timestamp, zoned receive time,
save time, camera/mode, requests/readbacks, verification, ROI, histograms,
WYSIWYG and capture-time presentation. GPU/display calibration is outside the
comparison. Final console timings separate LIVE reception, analysis, rendering
and actual display rate from still timing.

## All arguments

The following help belongs to this version. `None` means no explicit value.
Numeric camera limits depend on sensor mode; see [hardware procedures](LAITETESTIT.md).

```text
usage: cam-imgcheck.py [-h] [--version] [-v] [--debug] [--list-cameras] [-i]
                       [--camera CAMERA | --camera-id CAMERA_ID] [-c CONFIG]
                       [--list-modes] [--sensor-mode SENSOR_MODE]
                       [--resolution WxH] [--shutter US | --ae] [--ag AG]
                       [--awb | --awbgains R,B | --awb-lock] [--lock-controls]
                       [--isp NAME=VALUE]
                       [--isp-select {Brightness,Contrast,Saturation,Sharpness,ExposureValue,Aperture}]
                       [--af-mode {manual,auto,continuous}]
                       [--lens-position D] [--af-lock] [--roi-file ROI_FILE]
                       [--roi-px X,Y,W,H] [--roi-source {fov,json,manual}]
                       [--roi-relative] [--view {fov,roi}]
                       [--capture {active,fov,roi}] [--low LOW] [--high HIGH]
                       [--rotate {0,90,180,270}] [--analysis {show,hide}]
                       [--show-keys] [--hist-background {overlay,opaque}]
                       [--hist-opacity PERCENT]
                       [--hist-position {bottom-right,bottom-left,top-left,top-right}]
                       [--hist-mode {off,RGB,GRAY,RGB+GRAY}] [--histogram |
                       --hide-histogram] [--sharpness-history]
                       [--sharpness-seconds SECONDS]
                       [--sharpness-scope {active,fov}]
                       [--sharpness-position {bottom-right,bottom-left,top-left,top-right}]
                       [--sharpness-opacity PERCENT]
                       [--display-width DISPLAY_WIDTH]
                       [--display-height DISPLAY_HEIGHT]
                       [--output-dir OUTPUT_DIR] [--prefix PREFIX]
                       [--number START] [--digits DIGITS] [--no-datetime]
                       [--format {png,jpg}] [--quality QUALITY]
                       [--artist ARTIST] [--copyright COPYRIGHT]
                       [--legacy-copyright | --no-legacy-copyright]
                       [--save-reference] [--start-mode {live,review} |
                       --no-live] [--preview-mode {verified,fast}]
                       [--ev-step EV_STEP] [--aperture F] [--once]

Scientific Imaging: inspect and save verified still images from one CSI
camera.

options:
  -h, --help            show this help message and exit
  --version             show program's version number and exit
  -v, --verbose         show configuration, sensor mode and timing details
                        (default: False)
  --debug               include verbose output, camera logs and request
                        diagnostics (default: False)
  --list-cameras        list detected CSI cameras and exit (default: False)
  -i, --interactive     enable the selection menu on a terminal (also opened
                        automatically for multiple CSI cameras) (default:
                        False)
  --camera CAMERA       nonnegative reported Picamera2 CSI index (default:
                        None)
  --camera-id CAMERA_ID
                        exact Picamera2 Id (default: None)
  -c, --config CONFIG   explicit rpicam.json file; otherwise inherit from
                        working directory and parents (default: None)
  --list-modes          list selected camera sensor modes and exit (default:
                        False)
  --sensor-mode SENSOR_MODE
                        zero-based reported index; otherwise largest area,
                        then greatest bit depth (default: None)
  --resolution WxH      main width x height in pixels, each >=2 and within
                        mode; otherwise camera configuration or sensor size
                        (default: None)
  --shutter US          manual ExposureTime in integer microseconds,
                        1..1000000 within mode range; otherwise
                        configuration/AE (default: None)
  --ae, --auto-exposure
                        enable automatic exposure time; may combine with fixed
                        AG (default: False)
  --ag AG               positive analog gain multiplier within selected camera
                        limits; otherwise configuration or automatic under AE
                        (default: None)
  --awb, --auto-wb      enable automatic white balance; otherwise use
                        configuration or AWB (default: False)
  --awbgains, --colour-gains R,B
                        manual positive red,blue multipliers within camera
                        ColourGains range (default: None)
  --awb-lock            start AWB, freeze measured R/B gains and verify
                        manually (default: False)
  --lock-controls       freeze measured exposure, AG and WB at startup (GUI K)
                        (default: False)
  --isp NAME=VALUE      repeatable scalar within reported camera limits:
                        Brightness, Contrast, Saturation, Sharpness,
                        ExposureValue, Aperture (default: [])
  --isp-select {Brightness,Contrast,Saturation,Sharpness,ExposureValue,Aperture}
                        initial ISP control for ,/.; default first available
                        (default: None)
  --af-mode {manual,auto,continuous}
                        auto runs one search; absent: continuous on AF
                        cameras, mechanical otherwise (default: None)
  --lens-position D     manual lens position in dioptres, >=0 within camera
                        limits (default: None)
  --af-lock             single AF search and verified manual lens lock,
                        requires AF hardware (default: False)
  --roi-file ROI_FILE   explicit native ROI JSON (default: C, P, GP) (default:
                        None)
  --roi-px X,Y,W,H      manual rectangle in main pixels: nonnegative x,y and
                        positive width,height within FOV (default: None)
  --roi-source {fov,json,manual}
                        select analysis/AF region; otherwise manual, nearest
                        JSON, then FOV (default: None)
  --roi-relative        explicitly allow proportional native JSON mapping at
                        identical aspect ratio (default: False)
  --view {fov,roi}      initial FOV or active ROI display (default: fov)
  --capture {active,fov,roi}
                        save active source, full FOV, or explicitly require
                        ROI (default: active)
  --low LOW             inclusive shadow threshold, 8-bit DN, 0 <= low < high
                        (default: 0)
  --high HIGH           inclusive highlight threshold, 8-bit DN, low < high <=
                        255 (default: 255)
  --rotate {0,90,180,270}
                        clockwise display and saved image rotation in degrees,
                        after native ROI crop (default: 0)
  --analysis {show,hide}
                        initial visibility of detailed analysis text; metrics
                        are always computed (default: hide)
  --show-keys           start with the keyboard guide open (toggle with ?)
                        (default: False)
  --hist-background {overlay,opaque}
                        background treatment; opaque uses 100 percent
                        (default: overlay)
  --hist-opacity PERCENT
                        overlay background coverage, integer percent 0..100;
                        curves independent (default: 35)
  --hist-position {bottom-right,bottom-left,top-left,top-right}
                        histogram corner in displayed camera image (default:
                        bottom-right)
  --hist-mode {off,RGB,GRAY,RGB+GRAY}
                        channel curves (GRAY is BGR2GRAY on encoded pixels) or
                        hide (default: RGB+GRAY)
  --histogram           show selected histogram channels (default: False)
  --hide-histogram      start with panel hidden; H restores selected channels
                        (default: False)
  --sharpness-history   show the live Laplacian variance graph (GUI Z)
                        (default: False)
  --sharpness-seconds SECONDS
                        sharpness history duration, 1..300 seconds (default:
                        60)
  --sharpness-scope {active,fov}
                        measure the active analysis area or full field (GUI N)
                        (default: active)
  --sharpness-position {bottom-right,bottom-left,top-left,top-right}
                        sharpness graph corner (GUI 6) (default: top-left)
  --sharpness-opacity PERCENT
                        sharpness graph background coverage, 0..100 percent
                        (GUI 4/5) (default: 76)
  --display-width DISPLAY_WIDTH
                        positive maximum displayed image width in pixels
                        (default: 960)
  --display-height DISPLAY_HEIGHT
                        positive maximum displayed image height in pixels
                        (default: 620)
  --output-dir, -o OUTPUT_DIR
                        destination directory for accepted stills and JSON
                        (default: .)
  --prefix PREFIX       nonempty filename component (default: img)
  --number START        nonnegative starting integer; omit for timestamp-only
                        naming (default: None)
  --digits DIGITS       minimum number width, 1..128, grows after overflow
                        (default: 4)
  --no-datetime         omit datetime from filename; requires --number
                        (default: False)
  --format {png,jpg}    image codec: lossless png or lossy jpg (default: png)
  --quality QUALITY     JPEG quality 1..100 (PNG ignores it) (default: 95)
  --artist ARTIST       optional image author, or empty to disable artist.txt
                        (default: None)
  --copyright COPYRIGHT
                        optional image copyright notice (default: None)
  --legacy-copyright, --no-legacy-copyright
                        use Artist as Copyright when no independent notice is
                        configured (default: None)
  --save-reference      save the approved full main display source as a
                        separate evidence PNG (default: False)
  --start-mode {live,review}
                        initial GUI operating mode (default: live)
  --no-live             alias for --start-mode review (default: None)
  --preview-mode {verified,fast}
                        LIVE stream: settled main frames or lores with a
                        separate histogram cadence (GUI X) (default: fast)
  --ev-step EV_STEP     EXP and AG keyboard step in EV, >0 and <=3 (default:
                        0.3333333333333333)
  --aperture F          positive finite user-reported f-number (metadata only)
                        (default: None)
  --once                headless: capture and save one verified still
                        (default: False)
```
