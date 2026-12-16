# Cam-imgcheck version history

## SPi 0.3.2

- Match the preview, status and grouped help layout to the available work area.
- Show the provisional manual ROI during dragging and commit it on release.
- Select the Qt platform for the running process when the user has left it unset.

## SPi 0.3.1

- Stack Now and Max when they need separate lines in the sharpness graph.
  Reserve the extra text space while keeping the plot height.

## SPi 0.3.0

- Add optional live Laplacian variance history with full-field and active-ROI
  sampling, a 60 s default rolling window and a resettable maximum.
- Add standard normal, verbose and debug terminal output levels.

## SPi 0.2.0 · PENDING ACCEPTANCE

- LIVE FAST starts by default. X toggles verified main and lores, and the footer
  displays frame rate and requested/reported camera settings.
- FAST adjusts exposure without waiting for a full main capture and analysis.
  Stills continue to use fresh, settled main frames.
- P pauses and resumes. S saves according to the selected live, paused or review
  state. Space/Enter retains the verified capture and approval workflow.
- The compact bar and grouped guide use 16 px Inter Semibold key labels
  and Inter Regular action text. Distinct gray levels help identify the labels.
  Glyphs fit the existing text slots and line breaks. The guide reuses its
  bitmap across camera frames.

## SPi 0.1.4, 2026-12-01

- CSI camera selection excludes USB/UVC devices and keeps the Picamera2 indices.
  An interactive terminal opens a menu when more than one CSI camera is found.
- Fast LIVE uses RGB lores with a separate histogram cadence. Verified LIVE
  remains the default. X toggles the two modes.
- Captures retain the verified main path. A capture from fast LIVE requests
  explicit approval of a settled main reference before comparing.

## SPi 0.1.3, 2026-11-27

On tr2 with Picamera2 0.3.39 the old helper returned success from a Focused
request after seeing an earlier scan in progress. A later independent read saw
Scanning and the application refused the lock. The SPi single-search and lock
paths now share the same bounded scan. After acknowledging Auto/Cancel, the
application starts a fresh scan and records the terminal Focused request’s lens
position. A lock additionally verifies manual position readback. Failed or
incomplete scans retain their error.

On tr2 with the installed 0.1.3 and CSI IMX708, all three single searches
reached Focused (4.734, 5.034 and 4.834 D). All three locks copied the
Focused position into Manual and verified its readback (4.807, 4.900 and
4.761 D). Both ROI sharpness metrics exceeded the separate 12 D reference in
all six captures. The original trace is `diagnostics/original-trace.jsonl`
and the repeated measurements are in `corrected/hardware.json` under
`~/spi-af-tr2-imx708.TdFgg2ZI/` on tr2. The other bench's IMX708 NoIR
requires a separate run with this version.

The CLI, GUI title, saved measurement metadata and application installer identify
the SPi patch as 0.1.3. The imported archive is upstream version 0.1.2.

## Upstream v0.1.2 and earlier SPi maintenance

## Scientific Imaging correction, 2026-11-13

- LIVE S requests a new capture with P. REVIEW S uses the displayed still.
- The analysis panel and console show image-pair sensor timestamp separation.
  JSON and hardware-driver results include `sensor_delta_ns`.
- 34/34 software tests passed with simulated cameras and synthetic images.
  IMX477/IMX708 hardware measurements remain pending.

## Original version changes

This version continues v0.1.1. The default view shows the camera image,
RGB + GRAY histogram and two information rows: mode/camera/requested and actual
EXP/AG, followed by settling/error status.

| Main-window key | Change |
|---|---|
| R | Rotate LIVE/REVIEW 90° clockwise; default 0°, configurable with `--rotate`. Rotation applies to PNG/JPEG and `--once`. |
| T | Toggle detailed analysis rows; default `--analysis hide`. Hidden rows release their space; computation/metadata continue. |
| U | Switch JSON/manual ROI; moved from R. |
| D | Toggle histogram overlay/opaque background; moved from T. H, J, Y and 7/8 remain. |
| ? | Extended keyboard help, initially enabled with `--show-keys`. |

W → R still enters Rgain/Bgain. Mouse drags map from rotated display back to native
main coordinates, including enlarged ROI. A still retains its capture-time save
region. S uses the requested save angle, allowing the same still in another
orientation.

JSON adds `rotation_cw_degrees`, `saved_xywh_space` and optional
`reference_rotation_cw_degrees`. `source_size`/`saved_xywh` use native geometry;
`saved_size` describes written dimensions. Hardware drivers accept `--rotate`.

The same verified main stream supplies preview/still pixels. Exposure, gain, WB,
focus controls and WYSIWYG limits retain v0.1.1 semantics.
