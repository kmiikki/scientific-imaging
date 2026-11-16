# EXP Raspberry Pi — Picamera2 v1.1

Activate `/opt/rpi` with `conda activate /opt/rpi`, then run
`python apps/calibration/exposure/autoexp-rpi.py` from the repository, or
`autoexp-rpi.py` when `/opt/scientific-imaging` is on PATH. Verify the active
interpreter with `python -c 'import sys; print(sys.executable)'`; it should be
`/opt/rpi/bin/python`. This opens the
selected camera unless `--help` or `--version` is requested. Hardware execution
requires access to the camera and local display. See VALIDATION-rpi.md for the
measured acceptance results and remaining limitations.

## Provenance and preserved behavior

The search is copied from `autoexp-usb.py` v0.13, SHA256
`a405214ccaea1894a399bdcdf0fa9b48272e28e52dfb2337043429c763f23f5d`.
Directed numeric target search, proportional estimation, pixel statistics and
cached observations retain the USB behavior. RPi v1.1 adds bounded maximum
refinement, verified readback tracking and bounded fresh final correction.
The original USB and 2022 legacy files remain unchanged. The original search
path remains an independent offline oracle; production RPi execution uses the
readback-aware path and explicit final outcome fields.
The legacy implementation was reviewed but its sensor-specific limits, old
PiCamera acquisition and distinct bracketing algorithm are not used.

RGB means, inclusive low/high thresholds, global/per-channel count allowances,
ignore flags, raw clipping counts and saturation statistics are copied from USB.
RGB888 Picamera2 arrays are BGR in NumPy, matching those statistics and OpenCV.

## CLI and platform differences

- `-t VALUE` and `-t max`, `-e MILLISECONDS`, ROI mode `-m`, thresholds,
  channel overrides, ignore flags, preview, figures and naming retain USB syntax
  and defaults. The default target is 127.5; default centered ROI is 320x240.
- `--camera INDEX` defaults to 0. Verify the model/index mapping before hardware
  testing. No sensor model is hard-coded.
- `-g/--gain` is a positive **analogue multiplier**, not a USB register value.
  `--iso VALUE` is an alternative to `--gain`; they are mutually exclusive.
  Gain-based ISO scale: ISO 100 = analogue gain 1x. Any finite positive ISO is
  allowed subject to camera gain limits: gain = ISO / 100. ISO 0 is invalid,
  not auto; out-of-range values are rejected, not clipped. DigitalGain is
  excluded. Without either argument, the startup camera gain is frozen. With `-e`, AE is disabled from
  the start; otherwise startup AE supplies the seed, then is disabled for search.
- `--lens-position D` explicitly sets manual focus in dioptres, using the same
  name/unit as the existing Python CamPreview/ROI tools. It is applied before
  startup and throughout confirmation. Both LensPosition and AfMode controls
  are required; values outside camera bounds are rejected. Readback must be
  finite and within max(0.01 D, 1% of request); AfState must be Idle if present.
  No AF search is triggered. Omitting it preserves the previous default focus
  behavior. IMX477 receives no AF controls; an explicit request is unsupported.
- `--colour-gains R,B` fixes WB explicitly. Otherwise startup AWB gains are read
  and frozen. `-c/--ct` is rejected with an explanation: there is no portable
  writable libcamera Kelvin control. No invented Kelvin-to-gain mapping is used.
- `--sensor-mode N` selects an index in Picamera2 sensor_modes;
  `--list-capture-modes` lists them (requires opening a camera). `--width` and
  `--height` choose processed output dimensions. Default is at least 1280x720,
  large enough for the centered ROI; mode MAX uses PixelArraySize output.
- USB `--device`, `--fourcc`, nondefault `--min-fps` and `--strict-min-fps`
  selection are unsupported and rejected when requested. The parser retains
  these names for a clear migration error. `--fps` requests a fixed frame
  duration and limits the exposure search accordingly. Without it, advertised
  FrameDurationLimits permit longer exposures. Actual configuration is logged.
- ExposureTime bounds are read **after configuration** and intersected with
  frame-duration bounds. Commands use integer microseconds (1 us command grid),
  not the USB 100 us grid. This does not assert 1 us physical sensor resolution.
  Requested exposure remains in the original CSV exposure_ms/control_value
  columns; control_value now means microseconds. Actual per-request exposure,
  analogue gain, colour gains and timestamp are recorded separately in JSON.

## Request confirmation

Every observation, including verification, first sets and confirms a deliberately
separate exposure (a fence), then applies the candidate. This prevents stale
nearby commands from being accepted just because quantization tolerances overlap.
The preview labels this intermediate stage **Exposure transition**, followed
by **Measuring**. It deliberately applies a distinct exposure to prove a fresh
setting transition. Internal `fence`/`measurement` JSONL values are unchanged.
Fence frames never enter the optimizer. Measurement exposure readback is accepted
when `abs(reported_us - requested_us) <= max(50 us, 0.01 * requested_us)`.
The boundary is inclusive. Examples:

| Requested exposure | Readback tolerance |
| --- | --- |
| 1 ms | 0.050 ms |
| 10 ms | 0.100 ms |
| 100 ms | 1.000 ms |
| 500 ms | 5.000 ms |

This comparison is separate from proving a new setting took effect. Fence
selection is unchanged and fence confirmation still uses the strict absolute
`--exposure-tolerance-us` allowance (default 50 us). This existing option now
controls only the strict fence guard; it does not override the measurement
formula above. No relative-tolerance CLI option is needed. If the measurement
acceptance interval overlaps the strict fence interval, the application fails
closed instead of accepting an ambiguous transition. Candidate requests must
follow the confirmed fence timestamp and lie outside its strict exposure band.
Monotonically increasing SensorTimestamp and `queue=False` remain in effect.

Confirmation also requires fixed analogue gain within `--gain-tolerance`
(relative, default 0.02), exact float32 ColourGains and a frame duration covering
the reported exposure.
At least two matching frames and the configured time/frame minima are required;
a mismatch resets confirmation. These tolerances are explicit acceptance limits,
not claims about a sensor's line time or physical precision. Incompatible
readbacks fail rather than silently reinterpreting requested exposure as actual.

Requested exposure is the command, while reported exposure is the camera's
ExposureTime metadata; neither is an independent measurement of the sensor's
physical integration time. JSON sample records, the final summary and request
audit retain them separately, together with `exposure_difference_us` (reported
minus requested), `exposure_tolerance_us`, `exposure_readback_passed` and
`exposure_readback_policy`. Audit fence rows use the strict-fence policy;
measurement rows also identify their `confirmed_fence` and provenance check.
`accepted_readback` continues to require the other controls and provenance,
whereas `exposure_readback_passed` describes only the exposure comparison.
Verbose output reports the command, metadata, signed difference, tolerance and
PASS/FAIL in milliseconds. CSV exposure columns retain their requested values.

Advertised ExposureTime bounds and the 1 us command grid do not identify a
physical sensor step. Repeated quantized-looking readbacks alone do not establish
line time or physical integration precision. The acceptance rule does not claim
that either is known. DigitalGain remains observed rather than locked.

Pixel arrays and metadata are copied from the same request before release.
Capture jobs have timeouts and queued jobs are cancelled on capture failure.
The confirmation deadline is `--control-timeout` (10 s) plus four maximum
exposure periods for the selected configuration; long-exposure modes can take
substantial time. Preview remains serviced during settling. Ctrl+C interrupts.
Metadata confirmation does not independently prove that optical/ISP response has
settled; that is part of pending hardware acceptance. The fence adds captures
and control writes compared to USB, without altering search decisions for the
same measured observations.

## ROI and outputs

The live preview scales a display-only ROI copy with nearest-neighbor sampling
and retains its aspect ratio. A compact OpenCV window fits that copy, avoiding
unused client-area margins observed with a native 320x240 image in a larger
Qt/Xwayland window. The normal window follows the image size (up to 1200x900);
measurement pixels, ROI coordinates and saved images remain at native size.

The application-local ROI reader is copied from the validated AWB reader:
read-only schema 1.0, inclusive coordinates, C/P/GP discovery from the working
directory, nearest-file precedence, strict dimensions and explicit same-aspect
`--roi-relative`. `--roi-file PATH` overrides discovery. An invalid discovered
file raises an error. A valid JSON ROI takes precedence over centered mode;
without JSON, the USB centered ROI options apply. Files are never rewritten.

Each run creates a unique timestamp/microsecond directory under `--output-dir`,
with optional `--name`. Prefix defaults to `autoexp`. Outputs:

- `-data.csv`: unchanged USB columns/order, requested microsecond control units.
- `.log` and `-summary.json`: status, Decision eval, raw channel statistics,
  settings, ROI, actual configuration, seed and requested/reported exposures.
- `-readbacks.jsonl`: all fence and candidate request metadata, including rejected
  readbacks, for control-latency diagnosis.
- `-img.png`, `-roi.png`: last verification frame and its unannotated native ROI.
- `-iter.png`, `-rgb.png`, `-hist.png`: original USB diagnostic plots unless
  `--no-figures`; `--show` displays them.

Numerical results are written before plots. Partial CSV/readbacks survive an
interrupted search when observations exist; a partial run has no successful
summary. Full-frame retention is limited to the latest observation. Camera
stop/close is attempted even if setup or output fails.

## Offline validation

```bash
MPLBACKEND=Agg MPLCONFIGDIR=/tmp/exp-mpl PYTHONDONTWRITEBYTECODE=1 \
  python tests/rpi_exposure/test_autoexp.py
```

Tests pin the unchanged USB source and execute its original search as an oracle
against 60 simulated target/threshold/response combinations, comparing every
command/phase/decision. Additional checks cover target/max results, no-safe and
verification rejection, BGR/ignore/raw counts, seed units/bounds, shared ROI JSON,
CSV/JSON/PNG/plots, delayed/quantized metadata, request release and full fake-camera
startup/search/output/cleanup. All camera constructors in lifecycle tests are
replaced by fakes. No camera library is required for these tests.

## Hardware use

Confirm indexes first. With the previously observed mapping (0 IMX477, 1 IMX708
NoIR), after preparation of the neutral ROI/lighting:

```bash
python apps/calibration/exposure/autoexp-rpi.py --camera 0 -t 127.5 --name imx477-target
python apps/calibration/exposure/autoexp-rpi.py --camera 1 -t 127.5 --name imx708-target
python apps/calibration/exposure/autoexp-rpi.py --camera 0 -t max --name imx477-max
python apps/calibration/exposure/autoexp-rpi.py --camera 1 -t max --name imx708-max
```

Use `--roi-file` for a neutral ROI matching the actual output geometry. Confirm
requested/reported exposures, gain/WB stability, frame-duration behavior,
readback-to-pixel delay, long exposures, saturation boundaries, output consistency
and interruption/closure. IMX477 focus is manual and receives no lens/AF
commands. IMX708 manual LensPosition is opt-in. Gain values belong to each camera and configuration.

### Fixed settings and bounded hardware checks

For repeated target measurements, keep the camera, lighting and native ROI
unchanged and supply the same `-g MULTIPLIER`, `--colour-gains R,B` and optional
`-e MILLISECONDS` on every invocation. Preserve every status and independent
verification, including rejected candidates. A zero process exit code alone
does not mean that a target or maximum-safe search succeeded.

`-e` is a search seed, not an exposure lock. A bounded 100 or 500 ms seed test
must allow sensor overhead in the frame duration: on the tested configurations,
`-e 100 --fps 8` and `-e 500 --fps 1.9` provide frame-duration bounds of about
125 and 526 ms. Confirm actual metadata. With the former absolute-only 50 us
rule, IMX708 rejected `-e 100 --fps 10`: reported exposure was 99549 us rather
than 100000 us. The current combined rule allows that -451 us difference within
a 1000 us measurement allowance, provided the independent strict fence and
other control checks succeed. It does not claim that 100000 us was physically
delivered. These examples do not promise the same limits on other sensor
configurations.

The search continues after observing the seed. A bounded acquisition check may
be interrupted after the seed is confirmed; record that it is a partial search.
Ctrl+C normally returns 130 and retains partial CSV/readbacks, without a
successful summary or final verification PNGs. Final corrections are now
bounded; an exhausted budget is reported as incomplete, never silently OK.

Use `--lens-position` to reapply a previously found position on each camera
open. This verifies the requested setting, not optical sharpness. DigitalGain
is recorded separately and can vary even when ExposureTime readback is equal.

## Readback progress and bounded search

`camera_shared.controls.ExposureReadbackTracker` accepts only independently
confirmed measurement observations. Requested and reported integer microseconds
stay separate. It identifies new settings, previously seen settings and distinct
requests reaching the same setting. Its identity includes camera/index, configured
sensor/geometry/bit depth, capture configuration, frame-duration policy, fixed
gain/WB and explicit lens setting; a change resets tracking. No extra per-frame
system/device query is used. Rejected, stale and transition frames cannot feed it.

Safe-interval recovery permits at most **8** probes, and maximum-search
refinement at most **18** probes. The same bounded recovery handles an
overexposed numeric-target seed only when it crosses directly into low
rejection without finding a safe anchor; ordinary numeric search is unchanged. If confirmed safe/rejected bracket endpoints share a reported setting,
the unresolved quantized boundary is recorded and refinement stops. This does
not prove that every point in the remaining interval is equivalent or that the
true maximum was found. A dark minimum and bright seed are probed for a safe
interior rather than incorrectly proving no safe interval from those endpoints.

Final verification always captures a new fenced image. If rejected in one
unambiguous direction, at most **8** fresh correction probes follow. Repeated
reported settings increase the next request step geometrically; a distinct
setting returns the step to one. Requests stay within camera bounds and the
correction never reverses direction. At most one additional fresh fallback
verification of the best still-known measured safe candidate in the established
correction direction is reserved. A historical safe request on the opposite
side remains recorded but cannot reverse the correction. A
cached accepted image never substitutes for that capture. No sensor-specific
18/19 us or 14/15 us step is hard-coded.

These are count budgets, not wall-clock guarantees; use an external watchdog
for unattended runs. Fixed low FPS makes every transition slower. For long-seed
optimization, omitting `--fps` permits the camera's advertised duration range,
so later short exposures can run faster. Keep fixed FPS when that is the purpose
of the test and allow sensor overhead.

## Authoritative outcome and saved images

All output channels use the same final outcome. Summary JSON and the log add
`final_safe`, `search_complete`, `goal_reached`, `termination_reason`,
`quantization_limited`, `correction_attempts`, `best_safe_control`,
`final_image_role` and `exit_code`. `best_safe_control` identifies a measured
accepted candidate in the retained observations, not a guarantee about its next
frame. The selected image always belongs to the final actual verification.

| Status | Meaning |
|---|---|
| `OK` | Fresh final image passed; the search established its goal under the existing local search assumptions. |
| `TARGET ... RANGE` | Fresh final image passed; search resolved a range boundary rather than the requested numeric target. |
| `SAFE - SEARCH INCOMPLETE` | Fresh final image passed, but the target/maximum is unconfirmed (for example a quantized boundary, budget limit, correction or late discovery of a safe image). |
| `FINAL VERIFICATION FAILED` | Earlier safe observations existed, but the final fresh image failed; it is diagnostic, not an accepted result. |
| `NO SAFE EXPOSURE` | No safe result was verified among the retained attempts. This does not prove every unmeasured setting unsafe; inspect the termination reason. |

`quantization_limited` describes observed repetition limiting refinement, not
sensor precision measured optically. Identical exposure readbacks can have
different DigitalGain and RGB safety results. Final pixel checks are unchanged.

The existing exit contract is preserved: **0** for a completed run including
warning statuses, **1** for execution/configuration failure, **130** for user or
watchdog interruption. SIGINT during camera cleanup is deferred until resources
are closed; a previously written result retains its search/image facts and adds
`execution_interrupted_during_cleanup=true` with `exit_code=130` in JSON/log.
Check the status and outcome fields, not exit 0 alone.
`-img.png` and `-roi.png` retain their filenames; `final_image_role` explicitly
identifies `verified-safe` or `rejected-diagnostic` content. Requested ISO,
requested analogue gain, reported analogue gain, DigitalGain, requested lens
position and reported lens position are separate summary/sample metadata.

## Examples with ISO and explicit focus

Run from a working directory without an unrelated auto-discovered `roi.json`.
For the previously identified IMX708 (index 1), on the RPi local display,
using the flat `/opt/scientific-imaging` installation:

```bash
DISPLAY=:0 XAUTHORITY="$HOME/.Xauthority" QT_QPA_PLATFORM=xcb \
autoexp-rpi.py \
  --camera 1 --width 1280 --height 720 -m 0 -t 127.5 -e 8 \
  --iso 150 --colour-gains 1.1971209049,1.9510560036 \
  --lens-position 0.619017 --preview --output-dir "$HOME/capture-results"
```

Use `-g 1.5` instead of `--iso 150` for the equivalent analogue gain request.
For IMX477, omit `--lens-position`; its focus is mechanical. The helper functions
`iso_to_analogue_gain()` and `analogue_gain_to_iso()` live in `camera_shared.iso`.
This software scale does not calibrate legacy ISO or USB register gain units.


### Fixed-FPS maximum endpoint limitation

The generic ExposureTime/FrameDurationLimits API does not expose the sensor's
integration-margin staircase. EXP's requested upper endpoint can therefore be
unconfirmable at a fixed FPS even though the advertised API accepts that integer
request. At IMX708 30 fps, requesting 33.333 ms produced 32.876 ms, outside the
unchanged 0.33333 ms measurement tolerance. The point is rejected and the run
fails with a descriptive readback timeout; it is not fed to the progress tracker.
Use a compatible frame-duration policy for the intended test, and inspect the
readback. This version does not silently clip that request, relax tolerance or
claim to infer a general sensor timing profile. Fixed 8 fps bounds the maximum
search to 125 ms; it does not prove a sensor-wide maximum beyond that range.

Use DISPLAY/XAUTHORITY from an authorized active display session. The example
`XAUTHORITY="$HOME/.Xauthority"` is appropriate only if that file belongs to the
active session; setting variables alone does not establish a working display.
The current application installer uses `/opt/sci/bin-rpi/`; the flat
`/opt/scientific-imaging` layout above belongs to the older installation method.
