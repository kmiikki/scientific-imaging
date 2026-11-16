# Shared capture architecture — 0.5.0

## Purpose and dependency direction

This release prepares one source tree for USB timelapse, USB video, and future
RPi CSI variants. Shared code has one owner and one on-disk implementation.
tlcam-usb.py and vrecorder-usb.py are peer application entry points.

| Location | Ownership |
|---|---|
| tlcam-usb.py | Thin USB timelapse entry point; launch as before |
| tlcam/cli.py, config.py, interactive.py | Timelapse options, defaults, schedule/config policy; current USB setup UI |
| tlcam/runtime.py, scheduler.py, live.py, events.py | Timelapse orchestration, schedule and live command semantics |
| tlcam/storage.py, final_settings.py, display.py | Timelapse output schemas, final-settings eligibility and text formatting |
| tlcam/terminal.py | Small adapter supplying tlcam command parser, help and quit event |
| camera_shared/ | Camera config/ROI, preview/transforms, encoding, settle, detection and control intent |
| camera_shared/backends/usb/ | USB discovery, OpenCV acquisition process, V4L2/DirectShow controls and rollback |
| camera_shared/backends/rpi/README.md | Explicit extension point, without a claimed RPi implementation |
| capture_common/ | Terminal engine, clocks, values/formatting, prompts, atomic files, JSON input, DataLog/Reporter, integration placeholder |
| capture_common/schedule/ | Shared model, CSV I/O, editor, declarative semantics and editor terminal UI |
| vrecorder/, vrecorder-usb.py | Linux/V4L2 single-segment FFmpeg owner, strict exposure/FPS policy, FFV1/MKV, PTS and session metadata |
| tests/ | Regression, shared-boundary, spawned-process and POSIX PTY checks |

Applications depend on camera_shared and capture_common. camera_shared may use
capture_common. Neither shared package imports tlcam or vrecorder. Shared image
processing and UI do not import USB drivers. Backends are loaded on request.

vrecorder/ and vrecorder-usb.py live alongside tlcam/, not underneath it.
Both applications import the same shared packages. Do not copy helpers into the
application directories. Future tlcam-rpi.py/vrecorder-rpi.py should select a
working RPi backend; they are not included as nonfunctional launchers.

A USB camera on a Raspberry Pi still uses the USB backend. "RPi backend" means
the CSI camera stack, not the operating system or the host board itself.

## Shared camera modules

| Module | Public role |
|---|---|
| interfaces.py | Camera and CameraBackend protocols; detector contract |
| errors.py | AcquisitionError, ControlRejected, ControlFatal |
| backends/__init__.py | get_backend("usb"); unsupported names fail explicitly |
| backends/usb/backend.py | USBBackend validation, identity selection and opening |
| backends/usb/acquisition.py | USBCamera, bounded worker lifecycle, fresh-frame requests |
| backends/usb/controls.py | Verified native control writes and rollback |
| backends/usb/exposure_quirks.py | Pure capability-guarded exposure mapping and diagnostics; no FPS policy |
| controls.py | Backend-independent candidate camera settings |
| camera_common.py | Existing shared camera configuration helpers |
| roi.py, roi_common.py | ROI validation, bounds and geometry |
| camera_preview.py | Existing crop, transform and fit functions |
| preview.py | Preview window lifecycle, cached image, F and SPACE toggles |
| settle.py | Fresh-frame image stabilization, finite budget and cancellation |
| detection.py | Replaceable OpenCV difference detector |
| camera_session.py | Existing image encoding/metadata helpers; tlcam uses encode_image |

The low-level camera_* helpers retain their source provenance in SOURCES.md.
They are moved, not reimplemented. Their broader legacy functions remain present;
new applications should select the needed helper rather than adopt an entire
legacy session workflow. There is no second copy of these helpers under tlcam.

## Camera contract

```python
from camera_shared.backends import get_backend

backend = get_backend("usb")
backend.validate(camera_settings)
identity = backend.select(selector)
camera = backend.open(identity, camera_settings, generation=1)
try:
    frame_id, received, pixels = camera.get(deadline=deadline)
finally:
    camera.close()
```

- `deadline` and `received` use absolute `time.perf_counter()` seconds. They are
  not Unix timestamps and not elapsed session seconds. The application subtracts
  the session origin when writing elapsed timestamps.
- The current frame result is a tuple: `((generation, sequence), received, pixels)`.
  Images consumed by the current shared processing path are uint8 BGR NumPy
  arrays. The old unused Frame/get(after, deadline_s) sketch has been replaced
  with the actual contract; no timestamp conversion is hidden in the adapter.
- `get()` obtains a fresh frame. Frame IDs remain unique after reopening by using
  a new generation. A backend must not return an old cached image as a new frame.
- `info` supplies `mode`, `controls`, `source`, `readback_perf` after open.
  LifeCam Linux mapping additionally supplies `control_diagnostics`, with
  notices in the existing `warnings` list. Requested settings remain immutable
  intent; native applied setting/readback provenance is reported separately.
- `readback(deadline=...)` returns `values`, `source`, `at` (perf_counter).
- `change(action, value, deadline=...)` returns a transaction result, verified
  settings/readback when available and `at`. USB results include OK, REJECTED or
  ROLLED_BACK. Failure to restore a known state raises ControlFatal.
  Optional `notices` are backend-produced text; applications emit/log them
  without testing camera identities. Startup, live changes and rollback all
  use the same CameraControls -> requested_controls exposure mapping. The
  legacy apply_settings helper selects the same guarded profile. Reopen
  repeats signature selection. DirectShow never selects this V4L2 profile.
- Acquisition failures raise AcquisitionError. `broken` marks when reopening is
  required. `close()` owns cleanup; the USB process is terminated if a native call
  does not return. No second process may reopen a device that failed to close.
- The backend never owns timelapse timing, numbering, output files or motion
  hold/return rules. The runtime injects it at selection/open/reopen boundaries.

`tlcam.runtime.run(resolved, backend=backend)` permits another implementation.
Omitting the argument preserves USB behaviour. `capture_loop` already operates
on a camera object and a reopen callback, independent of how it was opened.

This is a working still-frame/control boundary, not a finished universal camera
product API. The current interactive chooser and camera schema are USB-oriented.
A CSI release must supply its setup/config adapter, native units/ranges and
capability reporting; it must not silently interpret USB-specific stream values.
The RPi library choice is deliberately left open.

For video, introduce an explicit recording/encoding capability alongside the
frame protocol. Do not force native RPi encoding through a stream of OpenCV
frames, and do not infer encoder support merely from Camera conformance.

## Terminal and preview reuse

```python
from capture_common.terminal import Terminal

terminal = Terminal(
    enabled=True,
    parse_command=my_command_parser,
    quit_event=my_confirmed_quit_event_factory,
    help_text=my_help_text,
).start()
```

The parser returns an event with an `action` attribute. The terminal handles
input editing, TAB, help/status rendering, echo, confirmation (default No),
bounded queues and terminal restoration. `quit_event` is called only after Yes.
The application consumes `drain()` and decides what commands do. No terminal
thread calls the camera or changes the schedule.

```python
from camera_shared.preview import Preview
preview = Preview(enabled=True, fps=2, title="vrecorder-usb preview")
```

Supply frames from the application's camera owner via `show_raw`. The settings
view passed to that method contains `roi` and `camera.settings` with optional
`transforms` and `geometry`. `show(pixels, now)` is available for prepared images.
The preview never opens a second camera. The application must service `poll()`
on the GUI thread and decide when frame acquisition fits its workload.

The existing tlcam preview retains its 960 x 720 fitted canvas, normal window
restoration, F fullscreen, SPACE ROI/FOV and Esc/Q close-window-only behaviour.
Its runtime still controls preview read budgets. Moving the class does not
promise a new refresh rate, high-resolution fullscreen renderer or video PTS.

## Configuration and output policy

User-facing filenames and formats are unchanged: --tlconfig, --camera,
--schedule, inherited tlcam.json/usbcam.json, ROI loading, CSV logs, first-image
JSON and conditional final JSON work as in 0.4.7. There is no new backend field
silently injected into saved configurations.

Common config primitives and camera schema helpers are shared; tlcam defaults,
schedule validation and path/discovery policy stay in tlcam/config.py.
Timelapse session files, .tlcam.lock, numbering, collision/force rules and final
settings eligibility stay in tlcam/storage.py and final_settings.py. Only generic
atomic byte publication and JSON encoding moved to capture_common/files.py.
Temporary publication files now use the neutral .capture- prefix.

The capture_common/schedule package understands the existing common editor
formats and includes the supported terminal editor. Its model and declarative
semantics do not execute capture. tlcam/schedule.py converts/validates tlcam
events; scheduler.py implements the unchanged timelapse execution semantics.
Vrecorder needs its own recording/segment/PTS policy, rather than reusing the
still-image scheduler unchanged. Likewise detection is shared, while motion
activation, hold/return and saving decisions belong to each application.

## Migration and testing

1. Extract the complete 0.5.0 archive to a **new directory**. Do not merge it over
   an old tree: obsolete tlcam/vendor and old helper modules would remain there.
2. Copy your configuration files if desired, preserving relative path meaning.
   Use the existing working OpenCV environment; no dependency upgrade is required.
3. Run `python3 -m unittest discover -s tests -v` and `python3 tlcam-usb.py --check`.
4. Test a short capture, runtime exposure/settle, preview and Ctrl+C on the camera.

Internal helper import paths changed. External scripts importing tlcam.usb,
tlcam.controls, tlcam.clock, tlcam.values, tlcam.roi, tlcam.settle,
tlcam.detection or tlcam.vendor must switch to the locations above. No duplicate
compatibility implementations are installed. The small terminal/preview adapters
retain their tlcam-facing call signatures.

Validation: 167 tests pass (161 previous + 6 new). The new tests check import
isolation without application/USB modules, custom terminal grammar and confirmed
quit, protocol conformance, explicit unsupported-backend rejection, atomic file
safety and injected-backend startup/cleanup. Existing tests cover scheduling,
CSV/JSON, final settings, controls/rollback, preview doubles, worker timeout and
PTY restoration. Test results are included in TEST-RESULTS.txt.

This build environment has no physical USB camera or graphical desktop. Passing
tests does not certify the target device, window manager or a future RPi backend.

## 0.5.3 additions

camera_shared/control_prompts.py resolves numeric capability presentation,
including Windows default_value. USBBackend.open re-resolves a pinned physical
identity on each open. camera_shared.errors.CameraDisconnected is a distinct
AcquisitionError subtype. settle accepts an optional on_frame callback, invoked
only for unique fresh frames, allowing the application to reset failure streaks.
Runtime ownership and package dependency direction are unchanged. See RUNTIME.md
for post-control health checks and the explicit leave-last-state exit policy.
The current suite has 182 tests; the 167 count above describes the initial 0.5.0
architecture validation.

## Shared helper consolidation (2026-10-09)

See CAPTURE_COMMON.md for the final tree and exact migration map. Generic
Prompts/choose_index moved from tlcam.interactive to capture_common.prompts;
compact_number moved to values. read_json moved from tlcam.config to files.
path_text and Reporter moved from camera_session to files/logfile. The original
fraction reader moved unchanged from tlcam.runtime to capture_common.clock.
Existing application modules import these objects directly, not wrapper copies.

The old capture_common/schedule_model.py is removed. Import its model functions
from capture_common.schedule.model and event_semantics from .semantics. The
editor v1.14 model already matched the bundled model before consolidation.
The editor CLI now runs directly as a package module, without a root wrapper.
Strict runtime CSV transport is shared; conversion to tlcam event dictionaries
and runtime_settle policy remain in tlcam/schedule.py. Editor repair import and
runtime strict import retain their different prior acceptance rules.

No camera acquisition, discovery, ROI, LifeCam profile, native Windows/Linux
backend or runtime-scheduler algorithm was changed. Camera-aware deep_merge
stays in camera_common because CT/gains exclusivity and atomic ROI are policy,
not generic dictionary merging. vrecorder-usb 0.1.0 is an application-only addition;
its sole FFmpeg capture owner and finalized-video timestamp policy are documented
in vrecorder/README.md. Shared packages are unchanged.
