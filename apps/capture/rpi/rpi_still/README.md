# Camera RPi v1.1.2

Picamera2 still camera for Raspberry Pi 5, based on USB camera v0.3.6. Import,
--help and mocked software tests do not open a camera.

For the current [application installer](../../../../docs/installation/SCIENTIFIC_IMAGING_APPS.md),
select `--app camera-rpi.py` and use `/opt/sci/bin-rpi/camera-rpi.py`.
The older flat installer has a different prefix/layout; do not mix its PATH example
with the current lifecycle. Activate the existing `/opt/rpi` camera environment
and verify `python3 -c 'import sys; print(sys.executable)'` points to its interpreter.
The command is the original program, not an application wrapper.

## Streams and dependencies

create_still_configuration uses main RGB888 at the requested still resolution
(BGR NumPy/OpenCV order), RGB888 lores preview up to default width 960, queue=False,
four buffer sets and the reported sensor mode/bit depth. RGB lores requires Pi 5.
Preview uses main FOV (preserve_ar=False); two-pixel alignment is accounted for in
ROI display coordinates. A live still uses pixels and metadata from **one main
request**. The paused Save action uses the held lores request. Each request is
released on error too.

Main stays at still resolution for the session, avoiding mode-switch control/FOV
changes. Preview rate depends on full mode and exposure. Resolution cannot exceed
mode size; default selects largest area then bit depth. Aspect-ratio differences
may crop sensor FOV; ScalerCrop is retained.

The backend reuses ROI Camera controls/AF/WB/freshness/readback, USB preview,
transforms, numbering and JPEG/PNG encoding, plus shared RPi config/discovery/ROI.
rpi_still_backend adapts this to still/lores; rpi_still_storage adapts the USB
transaction for Pi config/names/metadata. Dependencies: Picamera2, libcamera,
NumPy, OpenCV, Pillow; no Matplotlib requirement. Helpers are found relative to
the program in the source or flat layout, even from another WD. Config/ROI lookup
and relative outputs remain WD-based. See the
[Picamera2 manual](https://datasheets.raspberrypi.com/camera/picamera2-manual.pdf).

## CLI

| Group | Options |
|---|---|
| Camera | --camera INDEX, -n/--camera-number N (one-based), --device ID, --list-cameras, --list-modes |
| Geometry | --sensor-mode INDEX (zero-based), --resolution WIDTHxHEIGHT, --fps VALUE |
| Exposure | -e/--exposure MS, --auto-exposure, --no-auto-exposure, -g/--gain MULTIPLIER or --iso/--ISO VALUE |
| WB | --auto-wb, --no-auto-wb, --rgain VALUE --bgain VALUE |
| AF | --af-mode auto/manual, --af-lock, --focus-distance VALUE, --lens-position VALUE |
| ROI | --roi FILE or --fov, otherwise automatic lookup |
| Image | --format jpg/png, --quality 1..100, --artist TEXT, --copyright TEXT, --legacy-copyright, -r/--rotate 0/90/180/270, --grayscale, --inverse |
| Session | -o/--output-dir DIR, -d/--datetime-dir, -N/--name NAME, --prefix TEXT, --digits 1..6, --start NUMBER, -f/--force |
| Metadata | --csv/--no-csv (per-image JSON default), --absolute-paths |
| Preview | --preview, --preview-width 64..3840, --preview-fps 1..30, --preview-view follow/roi/fov, --fullscreen, --text |
| Operation | --once, -i/--interactive, --config FILE, -v/--verbose, --debug, --help, --version |

Boolean options have --no- forms. Defaults: JPEG quality 90, four-digit numbering
from 0001, no prefix/datetime directory, preview/text/AE/AWB on, subject to baseline
config. --once opens no UI or prompts; explicitly select among multiple cameras.

--fps caps fastest camera cadence within FrameDurationLimits; long exposure may
lengthen frame duration. --preview-fps caps GUI updates. Exposure is ms externally,
µs in controls. Analogue gain can be fixed under AE. --iso/--ISO are aliases,
mutually exclusive with gain: ISO=100×analogue gain, excluding DigitalGain. Bounds
are validated without clipping. AE EV stays rpicam.json exposure.ev; manual exposure
otherwise freezes last read analogue gain.

-i prompts session/resolution/exposure/gain (auto, multiplier or ISO 200), WB,
format/quality/Artist/metadata and then AF if supported. A/W also work without -i.

## Keys and remote display

| Key | Action |
|---|---|
| ? | Show or hide the keyboard guide inside the window |
| P | Pause the displayed preview or resume with a current frame |
| S | Save a new main still in live mode or the frozen preview in paused mode |
| Space / Enter | Capture and save a new main still, including during pause |
| Esc / Q | Ordered exit |
| V | Preview-only ROI/FOV |
| R | 0→90→180→270° |
| T / F | Text overlay / fullscreen |
| G / I | Grayscale / inverse |
| + / − | About 1/3 EV within camera bounds |
| . (dot) / 0 | Manual 20 ms if supported / automatic exposure |
| A / W | Supported-camera AF / WB terminal menu |

PAUSED shows the source dimensions of the held view. Saving it preserves the
displayed FOV or ROI, rotation and image transforms, using lores pixels without
the help, status text or ROI border. The JSON marks the capture as
`paused-preview` and uses the frozen request's timestamp and metadata. The
sensor stays configured for main and lores, so resuming requires only a current
frame. Use Space/Enter whenever a main-resolution still is needed.

![Keyboard guide in Camera RPi using synthetic camera pixels](../../../../docs/testing/phase1/camera-rpi-help.png)

The compact bar and guide use 16 px Inter Semibold key labels (`#E8E8E8`) and
Inter Regular action text (`#B8B8B8`). The installation includes both font faces
and their license. Pillow with FreeType renders the panels.
[Keyboard comparison at normal window sizes](../../../../docs/testing/PHASE_1_ACCEPTANCE.md#visual-comparison-for-the-operator)

A/W use the invoking interactive terminal, then return focus to preview. For SSH,
use a verified authorized display session; reuse its DISPLAY/XAUTHORITY values.
A generic XAUTHORITY="$HOME/.Xauthority" is valid only when that file actually
belongs to the active session. An environment assignment alone does not verify GUI.
No-preview uses terminal keys. Invalid menu input is handled; AF restore reapplies
and verifies the previous observed position. WB error restores/verifies prior
state. Diagnostics remain in the session log.

## Terminal output

| Level | Output |
|---|---|
| Default | Program version, camera, selected still size, exposure, gain, white balance, focus, shortcuts, save results, warnings and errors |
| `-v` / `--verbose` | Resolved settings, configuration sources, sensor and stream configuration and CLI overrides |
| `--debug` | Verbose output, initial metadata, technical exceptions and debug logs from Picamera2 and libcamera |

Camera RPi sets the libcamera log level for its own process. WARN is the
ordinary threshold. Normal and verbose modes honor an explicit inherited
`LIBCAMERA_LOG_LEVELS`. `--debug` selects DEBUG.

## AF and WB

AF requires AfMode/LensPosition, and lock additionally AfTrigger. IMX477 has no AF
menu and rejects explicit AF. auto means continuous. lock runs autofocus_cycle,
requires success/Focused metadata, then manually sets/verifies found LensPosition.
Distance accepts 75mm/7.5cm/.075m/1m/10m/inf; raw/value means dioptres.
Focus distance, lens position and lock are mutually exclusive and imply Manual,
conflicting with explicit auto. D=1/metres, inf=0; camera bounds are never silently
clamped. Distance is nominal, not a calibrated physical measurement.

Manual AfState=Idle is normal. Position uses per-request ROI verification
tolerances; optical sharpness remains separate. Endpoint 0/upper bounds retain the
16-attempt plus at most two already-started streak confirmations; freshness,
exposure/gain/WB checks are never bypassed. WB auto uses AwbEnable=True; manual
uses False and a complete ColourGains pair, preserving requests/readbacks. No CT.

## ROI and configuration

ROI JSON v1.0 remains. Automatic lookup covers WD and two parents. Explicit --roi
overrides automatic/embedded ROI; --fov overrides all; use_roi=false disables
automatic lookup but explicit --roi wins. Equal-size ROI uses absolute coordinates;
another equal-aspect resolution uses shared relative/parity rules. Different aspect
ratios fail. Crop precedes rotation/flips/grayscale/inverse. V selects the view
used by a paused preview save. A new still uses the configured capture ROI.
ROI must match optical FOV. The full sensor mode and crop are needed to prove
equivalence across captures.

rpicam.json schema 2.0 (and reader-supported legacy version) retains general,
defaults, cameras, capture. Inheritance goes farthest parent→WD; --config selects
one baseline. Camera values override defaults; CLI overrides baseline; later menu
changes are recorded as overrides. Source configs are never written. No competing
AF schema: select by CLI/A and retain options/distance/readback. Model config key,
individual Id and index are distinct camera selectors.

## Storage and metadata

Images are [prefix]0001.jpg/png. Default continues after the largest matching
prefix/digits/format number; explicit --start is not moved silently. Exhaustion
ends the session. --datetime-dir --name sample creates YYYYMMDD-HHMMSS-sample.
Logs/snapshots use rpicam.

- JSON: rpicam-YYYYMMDD-HHMMSS_0001.json per image.
- CSV: first-image JSON is session baseline; CSV rows retain every observation/
  setting, including settings_json/readback_json/capture_json after A/W/transforms.
- session.readback.controls belongs to that image: available ExposureTime,
  AnalogueGain, DigitalGain, ColourGains, LensPosition, AfState, SensorTimestamp,
  SensorTemperature, FrameDuration and ScalerCrop.
- session.readback.details separates requests/actual values, AF search/verification,
  nominal distance and diagnostics. options.requested_iso retains ISO separately;
  details.exposure retains analogue request/readback; DigitalGain stays observation;
  details.af records method and that frame's LensPosition.
- The snapshot preserves sensor mode, stream, ROI, transforms, attribution,
  version, session ID, image number and SHA-256. Source identities use hashes,
  with relative paths when a configuration file is inside the dataset. Camera
  device paths and installation paths belong to local diagnostics.
- JPEG and PNG embed camera metadata from the saved request. ASCII Artist and
  Copyright have standard EXIF tags. XMP carries Unicode names and the measured
  gains and sensor timestamp. `--artist` and `--copyright` override configuration.
  With neither Artist setting, the first line of a working-directory
  `artist.txt` is used when present. `--legacy-copyright` opts into reusing
  Artist for Copyright. An empty explicit value omits the corresponding entry.
- `--absolute-paths` controls local display and logging. Snapshot file
  references are relative to the directory containing the snapshot.
- frame_received_at follows accepted-main copying; SensorTimestamp is camera time.
  save_started_at/encoded_at separate writing/encoding. Completion is logged after
  success, never predicted in JSON.

One worker waits/captures/encodes/writes. GUI shows SAVING even with text off.
Acquisition shows last preview; preview may continue during disk writing. One save
at a time; mutation keys wait. Q/window-close/Ctrl-C wait for the active save;
a normal preview request may still wait for long exposure.

Without force publication is exclusive. Force archives prior images/related
snapshots under replaced/<id>/. Handled write failure rolls back image/JSON/CSV;
failed rollback stops the session and retains temporaries. Two-file publication
is not power-loss atomic; .capture-incomplete-* may remain. Concurrent sessions in
one output directory, especially with force, are discouraged. Saves are not queued.

## Differences from USB v0.3.6

Workflow, keys, target, format/Artist/numbering/transforms and base JSON/CSV semantics
remain. Pi controls replace V4L2/FourCC/CT/vendor gain/step tables. Per-request ROI
verification replaces USB settle options. Metadata belongs to the accepted request,
and rpicam identifies platform logs. A still is a fresh main frame, not an enlarged
last preview; moving targets need not represent the exact displayed instant.

## Software tests and hardware acceptance

Camera-free tests:

```bash
/opt/rpi/bin/python tests/rpi_camera/test_camera.py -v
/opt/rpi/bin/python tests/rpi_roi_camera/test_roi_camera.py
```

Hardware commands below require a separately authorized camera/display session.
Verify indices; example 0=IMX477/1=IMX708 is not assumed by the application. Run
from an active authorized desktop, using the current installed command on PATH.

```bash
rpicam-hello --list-cameras
camera-rpi.py --list-cameras
camera-rpi.py --camera 0 --list-modes
camera-rpi.py --camera 1 --list-modes

# IMX477: full still, AE/AWB, mechanical focus
camera-rpi.py \
  --camera 0 --fov --auto-exposure --auto-wb --format png \
  --datetime-dir --name imx477 --output-dir "$HOME/capture-results"

# IMX708: continuous AF; menu lock/distance/raw/restore
camera-rpi.py \
  --camera 1 --fov --af-mode auto --auto-exposure --auto-wb \
  --datetime-dir --name imx708 --output-dir "$HOME/capture-results"

# IMX708: AF search/lock with per-image JSON
camera-rpi.py \
  --camera 1 --fov --af-mode manual --af-lock --once \
  --datetime-dir --name imx708-lock --output-dir "$HOME/capture-results"

# IMX708: infinity; endpoint 0 is a real value
camera-rpi.py \
  --camera 1 --fov --focus-distance inf --once --format png \
  --datetime-dir --name imx708-inf --output-dir "$HOME/capture-results"

# Provide an individually measured WB pair; example values only
camera-rpi.py \
  --camera 1 --focus-distance 7.5cm --exposure 20 --gain 2 \
  --rgain 1.5 --bgain 2 --roi /path/to/roi.json --csv \
  --datetime-dir --name roi-csv --output-dir "$HOME/capture-results"
```

Acceptance order:

1. Model/Id/index, sensor mode/control bounds, main resolution and lores geometry.
2. FOV PNG/JPEG, color/Artist/numbering/JSON/CSV/ScalerCrop.
3. ROI at matching optical FOV; both V states retain saved geometry. R/G/I affect
   saved pixels; T/F only display.
4. AE/manual 20 ms/+−/long supported exposure, requested/actual values and gain.
5. WB auto/manual, complete pair/readback; NoIR values are individual.
6. IMX477 rejects AF; focus remains mechanical.
7. IMX708 continuous/lock/distance/raw/value, 0 and reported upper bound (15 only
   if supported), delayed readback and error recovery; assess sharpness separately.
8. Q/Ctrl-C/window close during SAVING preserves output/metadata and releases the
   camera. Check remote terminal A/W focus and target fullscreen.

Earlier bounded ISO/AF-lock hardware evidence does not complete the full interactive
key matrix. GUI acceptance remains a separate visual check.

The live window briefly presents the lores stream from the request used for
its saved main still. The JSON sidecar records the exposure, analogue gain,
digital gain, white balance, and sensor timestamp reported for that still.
Both streams remain configured during capture. Small differences from scaling
and ISP processing are possible, and successive auto frames can differ while
controls converge. CLI exposure and gain overrides are applied on startup.
A still uses the active session controls and the application only reads
configuration again on a new launch.
