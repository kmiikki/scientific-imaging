# Pending Raspberry Pi hardware tests

These procedures are prepared only. Do not start cameras until separately
authorized. No camera indexes are assumed: confirm model-to-index mapping at
the approved session, then record both the index and the individual camera ID
when available. Use the hybrid camera environment `envrun rpi`, not the
analysis environment `lab314`.

## Preflight camera mapping and execution order

`rpicam-hello --list-cameras` on 2026-10-29 reported **0 = imx477** and
**1 = imx708_noir**. This is an observed mapping, not a permanent index
assignment. Repeat enumeration before an authorized session. The sandbox
could not access dmaHeap; enumeration succeeded outside it without starting
a capture stream. See [PREFLIGHT-rpi.md](README-rpi.md) for offline results.

Run the following stages sequentially, closing each application before the next:

1. IMX477 AWB and output/ROI checks.
2. IMX708 NoIR AWB and output/ROI checks.
3. IMX477 sharpness with manual micrometer position records.
4. IMX708 NoIR normal sharpness with stable lens position.
5. Separately authorized IMX708 AF acceptance, after inspecting AF controls.

After authorization, prepare absolute `SESSION_DIR`, `ROI_IMX477` and
`ROI_IMX708` paths. Create the session and two AWB output directories below;
use a new session directory to avoid overwriting focus CSVs. Each ROI must
match its actual 1280x720 view geometry. Using the observed mapping only after
reconfirmation, the commands are:

```bash
DISPLAY=:0 /opt/rpi/bin/python apps/calibration/awb/awbgains-rpi.py \
  --camera 0 --width 1280 --height 720 --roi-file "$ROI_IMX477" \
  --output "$SESSION_DIR/imx477-awb"

DISPLAY=:0 /opt/rpi/bin/python apps/calibration/awb/awbgains-rpi.py \
  --camera 1 --width 1280 --height 720 --roi-file "$ROI_IMX708" \
  --output "$SESSION_DIR/imx708-awb"

DISPLAY=:0 /opt/rpi/bin/python apps/calibration/focus/roi-sharpness-rpi.py \
  --camera 0 --width 1280 --height 720 --roi-file "$ROI_IMX477" \
  --csv "$SESSION_DIR/imx477-sharpness.csv"

DISPLAY=:0 /opt/rpi/bin/python apps/calibration/focus/roi-sharpness-rpi.py \
  --camera 1 --width 1280 --height 720 --roi-file "$ROI_IMX708" \
  --csv "$SESSION_DIR/imx708-sharpness.csv"

# Separate AF authorization and Picamera2 control inspection required first:
DISPLAY=:0 /opt/rpi/bin/python apps/calibration/focus/roi-sharpness-rpi.py \
  --camera 1 --width 1280 --height 720 --roi-file "$ROI_IMX708" \
  --csv "$SESSION_DIR/imx708-af.csv"
```

The commands are prepared, not executed. Desktop access and actual Picamera2
camera controls remain to be verified during the approved hardware session.
For AWB, exercise cancellation during measurement and ordinary idle exit; for
sharpness, check Escape and Ctrl+C. Verify output integrity and that the camera
can subsequently be reopened before moving to the next stage.

## Camera configurations

- **Sony IMX477 HQ:** microscope objective on a copystand with a micrometer
  adjustment rail. Focus and objective position are adjusted manually. There
  is no focus motor, so software autofocus and automatic objective movement
  are not possible in this configuration. ROI Sharpness measures the image;
  the operator moves the objective and records micrometer position and the
  corresponding sharpness value.
- **Sony IMX708 NoIR — official Raspberry Pi Camera Module 3 NoIR:** includes
  autofocus (PDAF and VCM) and software LensPosition adjustment. AWB and ROI
  Sharpness are both included. AF hardware is a known feature of this module;
  AF tests remain a separate, later-authorized test scope. Check the controls
  exposed by Picamera2 before executing those tests.

These model descriptions do not assign Picamera2 camera indexes. Verify the
actual mapping before selecting either camera in an authorized test session.

## Common preparation

1. Record model, individual ID (or unknown), filters, optics, illumination and
   the output stem in session notes. Rgain/Bgain belong to that individual and
   configuration. Between-camera equality is not an acceptance criterion.
2. Use stable warmed-up illumination and a fixed camera/target. Prepare a
   read-only schema-1.0 ROI for the actual stream geometry. Commands below use
   1280x720 for both applications so the same file can be checked in each.
   Create another ROI if field of view or sensor crop differs; matching output
   resolution alone does not establish matching geometry.
3. Set `CAMERA_INDEX`, `ROI_FILE` (absolute path) and `RESULTS_DIR` (absolute,
   separate directory) for each camera/session. Ensure the output directory
   exists. Never run both applications on the same camera simultaneously.

## AWB: IMX477 microscope and IMX708 NoIR, separately

Only after authorization, from the repository root, with the variables above:

```bash
DISPLAY=:0 /opt/rpi/bin/python apps/calibration/awb/awbgains-rpi.py \
  --camera "$CAMERA_INDEX" --width 1280 --height 720 \
  --roi-file "$ROI_FILE" --output "$RESULTS_DIR"
```

This retains the existing preview/optimize/conservative defaults and numerical
limits. Run on each camera separately:

1. Confirm actual configuration and sensor choice. Press R for file ROI, check
   manual/JSON switching, neutral target selection and G reference view.
2. Press S for the default repeated trials. Confirm exposure/analogue-gain
   locking, requested/applied ColourGains and independent final verification.
   Check actual neutral-ROI gray balance first, then same-camera repeatability;
   do not require gains to match another unit or model.
3. Inspect evaluation/sample records for the timing of gain commands, matching
   readback and pixel response. Preserve raw records; metadata matching alone
   is not proof of optical/ISP settling. If records cannot establish a delay,
   report it as undetermined rather than inferring it from metadata identity.
4. Check CSV/JSON/JSONL/log and the two native ROI PNGs per completed trial
   against their recorded sample/timestamp/gains. Optional plots and auto mode
   can then be exercised in separately named output series. Test cancellation
   and shutdown; retain completed-trial results.
5. Any conservative/fast comparison must use the same camera, ROI, sensor
   geometry, fixed exposure, analogue gain and explicit initial gains under
   controlled illumination. Keep conservative as default. Interpret numerical
   stop statuses separately from achieved gray balance and verification D/SD.

IMX708 NoIR can neutralize a gray card while other colors remain affected by
IR sensitivity. Different Rgain/Bgain from filtered cameras, or from other
units of the same model, do not imply failure. Do not change algorithms,
introduce model-specific gains/limits or equalize measurements across cameras.

## ROI Sharpness: both cameras (IMX708 AF tested separately)

Only after authorization, using a distinct CSV per camera/session:

```bash
DISPLAY=:0 /opt/rpi/bin/python apps/calibration/focus/roi-sharpness-rpi.py \
  --camera "$CAMERA_INDEX" --width 1280 --height 720 \
  --roi-file "$ROI_FILE" --csv "$RESULTS_DIR/sharpness.csv"
```

1. Confirm initial manual ROI, R activation/restoration of JSON/manual ROI,
   green/cyan outlines, full/cropped view and manual-drag override. Confirm
   JSON is unchanged and CSV `roi_source` follows the active ROI.
2. Reject a mismatched-resolution ROI by default. Exercise `--roi-relative`
   only for corresponding fields of view and equal aspect ratios; reject a
   different aspect ratio. Check unannotated native-ROI sharpness and metadata.
3. **IMX477 microscope:** no focus motor is present. Adjust objective position
   manually with the copystand micrometer rail. Record z, units, direction of
   approach and corresponding CSV time/frame range externally. Keep ROI,
   illumination and imaging settings consistent; inspect exposure/gain metadata
   for confounding changes. These paired records can later support S(z).
   No autofocus or focus-motor control tests are planned for this IMX477
   configuration. Do not use F/A/C/J/K as physical focus controls on this setup,
   and do not implement motor control or automatic objective movement.
4. **IMX708 NoIR:** validate ROI sharpness independently of autofocus. Keep the
   lens position stable during comparison and record available lens metadata.
   Automatic focus is a separate feature/acceptance exercise, not a prerequisite
   for a valid sharpness measurement.
5. Check Escape and Ctrl+C shutdown and the CSV output.

## Separate IMX708 autofocus acceptance

1. Obtain separate authorization for this AF test scope. Confirm the selected
   camera is the intended Camera Module 3 NoIR using the actual model-to-index
   mapping. Its autofocus hardware is known; the pre-test check concerns the
   Picamera2 software interface, not whether an AF hardware variant is fitted.
2. Inspect Picamera2's available AfMode, LensPosition and other AF controls
   needed by each test, including ROI/window selection and AF triggering.
   Record advertised ranges and modes before issuing focus commands. If a
   required control is missing, record the affected test as blocked/not
   performed and investigate the software/configuration; do not reinterpret
   the module as lacking AF hardware. Retain AWB and normal sharpness tests.
3. Test manual software LensPosition adjustment in manual AfMode (J/K in the
   application). Check the commanded position, reported lens metadata and
   corresponding ROI sharpness response within the advertised range.
4. Test A single AF and C continuous AF. Verify ROI-based focusing for each
   mode using the active manual or JSON ROI and the corresponding AF window.
5. Test F ROI-based software focus sweep, X cancellation, R inhibition during
   sweep and optional hysteresis. Verify the active ROI is used throughout.

These features remain unchanged in the application. This separate AF acceptance
scope applies to the Camera Module 3 NoIR, never to the motorless IMX477
microscope setup. Normal ROI Sharpness measurements remain planned for both
cameras independently of this separate AF acceptance.
