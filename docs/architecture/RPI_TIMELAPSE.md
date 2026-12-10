# Raspberry Pi timelapse architecture

This document covers the CSI timelapse through Scientific Imaging 1.2.2. The accepted
image format, capture controls and motion schedule predate this change. See the
[operator guide](../../apps/capture/rpi/rpi_timelapse/README.md) and the
[Phase 2 measurements](../testing/PHASE_2_ACCEPTANCE.md).

## Findings from version 1.0

| Laboratory observation | Finding in the Phase 1 source |
|---|---|
| SPi10, frozen alignment view | The program drew one frame before asking for confirmation. A worker waited for terminal input while the main thread serviced HighGUI events. Neither requested another frame during confirmation. |
| SPi11, flicker and geometry changes | Waiting displayed the lores stream. Each capture or motion check sent the full main array to the same display routine. Every size change could resize the window. An aspect-ratio change explicitly destroyed and reopened it. A window manager then chose the placement. This explains a mechanism for recentering. The exact placement seen on crpi08 depends on its desktop. |
| SPi12, unexpected reboot | The earlier boot journal for crpi08 was unavailable. The observed historical throttling flags and later temperature do not identify a reset cause. The Phase 2 test is on a different board and sensor. |
| SPi13, continuous work | The wait loop woke at least every 20 ms, even headless, then spun for the last 2 ms. Initial wall-second alignment also spun. Visible previews copied both the retained frame and a transform input, sometimes at full capture resolution. Motion analysis was already conditional. |

The camera already stayed open. The adapter configured RGB888 main and lores
streams once. Reading the other stream selected a buffer from a camera
request. There was no per-shot stop, mode switch or restart. Both streams
still incur sensor/ISP work while configured. Skipping a display copy saves
application work; it does not switch off the sensor.

## Reference designs and decision

The legacy `tlpicam.py` opened a measuring camera, set 1 fps, started its
native preview once, warmed the camera and used continuous capture. It slept
for the remainder of an interval computed against the original grid. The
firmware handled the display separately from Python. The useful properties
are a persistent capture session, a stable preview and idle time between
images. The legacy framerate, startup spin, optional lighting relay and
PiCamera API are specific to that application. [Historical source at the reviewed revision](https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/python/tlpicam.py)

| Option | Resource and hardware trade-off | Decision for this release |
|---|---|---|
| Existing HighGUI + lores | Desktop window, key handling, display ROI and Phase 1 overlays already work on the Pi. Rendering requires CPU and a display-sized canvas. Rate limiting and a single pending frame bound the work. | Use the existing display for this patch. Keep all window calls on the main thread and stop new image work on pause/off. |
| Picamera2 QtGL | Can display GPU textures with less CPU copying. A replacement needs Qt keyboard and overlay handling, tested bindings and a compatible compositor. Freezing a camera-backed buffer must leave sufficient requests available for capture. | Candidate for a later comparison if the long-run measurements justify changing the desktop renderer. |
| Picamera2 DRM/KMS | Direct display can suit a dedicated console. Owning a display plane does not provide a movable desktop window or the existing input model. | Consider only for a separately requested console deployment. |
| Native libcamera with EGL/GLES | The bundled cam-preview maps DMA buffers to textures and demonstrates accelerated rendering. A second process cannot independently own this measurement camera. Embedding the native pipeline would require buffer lifetime, input, overlays and shutdown to share one owner. | Use cam-preview as a short live reference. Keep one owner of camera requests. |

Camera RPi supplies Phase 1's compact and expanded keyboard panel rendering.
Cam-imgcheck's FAST mode demonstrates that a lores observation can give a
faster display response while still capture uses a separately verified
request. Neither reference implies that a preview is a measurement or that a
GPU backend consumes less board power. [Camera RPi](../../apps/capture/rpi/camera-rpi.py) · [Phase 1 results](../testing/PHASE_1_ACCEPTANCE.md) · [Native EGL implementation](../../platform/raspberry-pi/cam-preview/rpicam-apps/preview/egl_preview.cpp) · [Picamera2 preview options](https://datasheets.raspberrypi.com/camera/picamera2-manual.pdf)

## Capture, preview and data ownership

* The capture stream remains configured at the selected resolution and sensor
  mode. The verified still path accepts a fresh request after dispatch and
  reads its pixels and metadata together. The AF lock and camera control
  settling happen before time zero. Cycling the sensor or changing mode
  during measurement would change freshness, field of view or response time.
* The preview consumes lores pixels. It owns the retained display array and
  does not keep a camera request alive. Only the newest display frame is useful.
  Full stills and detector reads never resize the display window. During
  acquisition and encoding the previous picture remains visible. Long exposures
  or slow writes can delay keyboard response until the next wait. Display keys
  operate on a separate copy of the visual settings. A recoverable preview
  exception closes the window and allows scheduled capture to continue.
  Native GUI and camera libraries still share the measurement process.
  The display FPS limit can change with `[` and `]` in any open preview state.
  It gates lores buffer collection and GUI refresh without setting libcamera
  controls or changing the measurement scheduler.
* Capture ROI uses the configured main-image coordinates. Display maps that
  rectangle to lores before drawing or cropping. The optional detector uses
  the raw measurement ROI before display rotation, grayscale or inversion.
  Camera/ISP transforms would affect the captured data. Keeping these
  operations in the rate-limited renderer preserves independent display and
  measurement geometry. No histogram or focus metric is needed in the idle
  path, so a separate adjustment mode adds no savings.
* The bounded measurement path stays synchronous. Capture, encoding, file
  publication and the corresponding log records complete in order. A slower
  disk can cost a slot. The scheduler records expired slots on the original
  grid rather than accumulating images for background writers. Display frames
  may be superseded without affecting a measurement. Picamera2's
  `CompletedRequest.make_array` returns an owned image copy before camera
  buffer reuse. [Picamera2 request implementation](https://github.com/raspberrypi/picamera2/blob/v0.3.39/picamera2/request.py)

## Time and incomplete measurements

Each scheduled time is relative to the session's monotonic clock. The
`images` CSV records the target, actual application dispatch or selection,
frame receipt and time to image publication. The stored wall clock includes
the local UTC offset. Wall-clock adjustment does not move the capture grid.
On Linux, libcamera defines `SensorTimestamp` as first-row exposure time in
nanoseconds since boot using CLOCK_BOOTTIME. Compare deltas between requests
on the same boot. It is a different quantity from UTC, callback receipt or
application dispatch. A timestamp's units do not establish its accuracy.
[libcamera control definition](https://github.com/raspberrypi/libcamera/blob/main/src/libcamera/control_ids_core.yaml)

Numbered images are encoded before publication in the output directory using
a temporary file, fsync and an exclusive link, or replacement with explicit
`--force`. The JSONL records include the image digest and the same request's
readbacks. The session summary distinguishes completed, completed with warnings
and failed runs. Expired slots have a missed count and grid coordinates. A
failure after image publication can leave an image without complete sidecars.
A full filesystem or power loss can also leave a session marked running.
Inspect the image hashes, JSONL, CSV and final counters together before using
such a run. Local capture does not require network access.

## Deferred validation

**PENDING ACCEPTANCE — IMX477 laboratory desktop.** Use a contrast chart,
identify the camera and sensor mode with `--list-cameras` and `--list-modes`,
and record the mode, capture dimensions, exposure, gain, WB, camera fps,
kernel, display session and cooling. Select a fresh output directory for each
run. A typical short validation on a terminal in the active desktop uses:

```sh
tlcam-rpi.py --camera 0 --preview --preview-fps 2 --resolution 1280x720 \
  --format png --interval 5 --max-frames 8 --output-dir ./imx477-acceptance
```

Adjust camera index, mode and resolution to match the actual IMX477 setup.
Before Enter, move the chart and verify the READY image follows it. Position
and resize the window by hand. During capture confirm that location, size,
rotation, ROI, fullscreen state and help survive a shot. Freeze and restore,
turn the picture off and on, then close just the preview. Check that numbering
continues in each state. Repeat briefly at the laboratory's full measurement
resolution and at a longer interval. Interrupt once with Ctrl+C and confirm
that another capture can open the same sensor. Record the operator's judgment
of flicker and readability as well as file integrity.

**DEFERRED — long runs.** Use the same board, storage medium and chart. Record
wall-clock and process identifiers, starting temperature, ambient temperature
if measured, case, fan mode and power supply. Calculate expected storage from
actual image sizes and the requested interval before each run. Keep telemetry
outside the output directory so its disk use and sampling cost can be assessed.

| Run | Procedure and evidence |
|---|---|
| One-hour thermal comparison | Start each condition from comparable temperatures. Hold source mode, fps, resolution, interval and controls fixed. Compare preview on/off and, in a separate pair, case/cooling conditions. Once per minute record temperature, current and historical throttle flags, process CPU/RSS and board activity. Extend to equilibrium only in an explicitly scheduled run. |
| 24-hour stability | Run the standard capture with live preview. Record free space, sequence counters, sensor deltas and errors. Test controlled stop and camera reopen at the end. |
| 72-hour memory and timing | Include the site's short and long intervals. Sample RSS and thread count through the run, compare after warmup and at the same points in successive intervals, and inspect dispatch lateness, sensor gaps and saved counts. |
| Seven days with preview | Use the intended laboratory configuration and storage. Confirm every expected slot is accounted for, numbers are unique, images decode with the chosen geometry, and SHA-256 values match the JSONL. Compare timing and resource trends across days. |
| Optional power interruption | If required, use a dedicated test card and disposable output. Preserve prior-boot journals and inspect the last complete frame, ordering and sidecars after reboot. Record the recovery procedure before testing. |

Use `pidstat -p PID 60` if installed, or take successive samples from
`/proc/PID/stat` and `/proc/PID/status`. Record `vcgencmd measure_temp`,
`vcgencmd get_throttled`, disk free space and any kernel/libcamera errors.
Stop if the board reports active throttling, undervoltage or storage errors
and document the condition. After an unexpected restart preserve
`journalctl -k -b -1`, boot history and any available power or cooling
observations before attempting another measurement. Determine whether the
journal actually spans the incident. Compare this evidence with the capture
logs before attributing a cause.

The [resource verification guide](../testing/RESOURCE_MONITORING.md) documents
the passive logger, physical lifecycle runner and independent dataset verifier.
The [metadata specification](CAMERA_IMAGE_METADATA.md) documents the embedded
fields and dataset-relative reference base.

A run passes when all images and reported counts reconcile, all drops or
failures are explained against the agreed acquisition requirements, the
camera reopens and both operator review and the site's timing tolerances are
satisfied. The site should set its allowable delay, temperature and memory
trend before qualification. The short [Phase 2 run](../testing/PHASE_2_ACCEPTANCE.md)
is the baseline for this procedure.
