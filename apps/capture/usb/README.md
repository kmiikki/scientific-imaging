# tlcam-usb.py — shared camera architecture (0.5.7)

This release refactors the tested 0.4.7 capture implementation into shared
packages for tlcam, vrecorder and a future RPi CSI camera backend.
The command line, JSON/CSV formats, initial synchronization, runtime commands,
preview behaviour and conditional final-settings policy are preserved.
The program works standalone; no server or network service is needed.

See **ARCHITECTURE.md** for package ownership, camera contracts, migration and
examples of using the same helpers from another application. This archive does not
include an RPi CSI camera driver. It now includes vrecorder-usb 0.1.0; see vrecorder/README.md.

## Terminal output

The USB still camera, preview, timelapse, ROI camera, and video recorders
show active settings, controls, progress, and warnings by default. Add
`-v` or `--verbose` for configuration and acquisition details, or
`--debug` for backend diagnostics. Timelapse's `--show-settings` still
returns the resolved settings as JSON. When an optional ROI is absent,
capture uses the application's existing full-frame or manual-selection
behavior. A requested or invalid ROI still produces a diagnostic.

## Shared helpers and supported schedule editor (2026-10-09)

The camera-independent helpers now live in `capture_common`, including generic
prompts, compact number presentation, strict JSON reading and relative-path
reporting. Camera controls/ROI/discovery remain in `camera_shared`; tlcam retains
its runtime scheduler, command semantics and output policy.

The existing schedule editor (v1.14, including v1.12 behavior) ships as a normal
tool in this archive. From the extracted project root:

```bash
python3 -m capture_common.schedule.editor schedule.csv
python3 -m capture_common.schedule.editor new-video.csv --kind video --value-mode fps
python3 -m capture_common.schedule.editor new-clock.csv --time-mode clock
```

Existing CSV types and seconds/clock modes are auto-detected. The editor needs
only the Python standard library and a terminal; it does not open a camera.
See **CAPTURE_COMMON.md** for ownership, formats and keyboard controls. Video
schedule editing is available. The minimal recorder does not yet execute video schedules.

Extract this consolidated build into a clean directory so the removed
`capture_common/schedule_model.py` cannot remain as an obsolete second copy.

Python 3.10 or newer is required. Real capture needs OpenCV, NumPy and Pillow.
Checks and scheduling simulations still use only the standard library.
The adapter contains Linux V4L2 and Windows DirectShow paths. Real camera/driver
compatibility has NOT been verified in the build environment.

## LifeCam Studio manual exposure on Linux (0.5.5)

Microsoft LifeCam Studio `045e:0772` reports a linear V4L2 exposure control but
some raw settings produce white frames and severely reduced frame delivery,
even when SET/GET readback agrees. Manual Linux/V4L2 requests therefore snap to
the nearest setting in the validated exponential series:

```text
1, 2, 4, 9, 19, 39, 78, 156, 312, 625, 1250, 2500, 5000, 10000
```

Requests remain in milliseconds in CLI, interactive setup and replay JSON.
Selection minimizes distance from `10 * requested_ms` in linear raw/ms space;
ties select the lower setting. For example, `-e 0.6` writes raw 4 and `-e 0.7`
writes raw 9. Decimal midpoint requests such as 0.65 ms are supported. Requests
outside the native 0.1..1000 ms range are rejected, not silently clamped.

When mapping changes the requested value, startup and the live `exp` command report:

```text
Requested exposure: 0.600 ms
Applied exposure setting: 0.400 ms (V4L2 raw 4)
Camera quirk: LifeCam exponential exposure mapping
```

This is an **applied setting**, not measured sensor integration time. The quirk
requires Linux, V4L2, exact VID:PID and `exposure_time_absolute` with
`min=1, max=10000, step=1`. Friendly name, serial and USB path do not activate it.
A changed/missing signature disables mapping with an explicit diagnostic;
ordinary V4L2 conversion then applies. Other cameras, Windows/DirectShow and
their existing conversions are unchanged. Windows uses its own logarithmic
exposure scale and does not need this Linux quirk. FPS and long-exposure
compatibility policies are separate and unchanged; mapping never lowers FPS.
No strict-mode option or vendor/XU control is added.

Session hardware metadata records activation, the observed/expected signature
and the canonical series in `control_diagnostics.exposure_mapping`. Replay
settings retain the requested value. Camera-value CSV rows and live settings
history separately record `exposure_requested_ms`,
`exposure_applied_setting_ms`, `exposure_raw`, `exposure_quirk`,
`exposure_mapping_diagnostic` and `exposure_readback_semantics`. These setting
provenance fields accompany native readback; they are not sensor measurements.
The live status page distinguishes requested/applied settings. Reopen/recovery
rechecks capabilities and logs its mapping diagnostics and notices.

Auto exposure never maps or writes a manual exposure value. On this LifeCam
Linux path, `exposure_ms` and requested/applied manual fields are empty in auto
readback. `exposure_raw` remains available with semantics
`auto-seed-setting-not-integration-time`: it may be a retained seed/setting,
not the instantaneous exposure time. Manual readback has semantics
`v4l2-setting-not-integration-time`.

The signature guard prevents mapping when the advertised API changes. It cannot
detect a future driver that internally corrects exposure while advertising
exactly the same signature; that case needs renewed hardware verification.

Separate known issue in the supplied 0.5.4 Windows source: exposure Auto/Manual
flags are still reversed relative to the confirmed Auto=0x1, Manual=0x2 values.
This Linux-only release leaves that Windows code unchanged.

## First run on your camera

Extract to a new directory and run from that directory. If your existing
OpenCV/CUDA environment already works, keep that OpenCV installation; do not
replace it with the pip OpenCV wheel merely to run this program.

```sh
python3 -c "import cv2, numpy, PIL; print(cv2.__version__)"
python3 -m unittest discover -s tests -v
python3 tlcam-usb.py --check
python3 tlcam-usb.py -c /path/to/camera-usb.json --check
python3 tlcam-usb.py -c /path/to/camera-usb.json -I 2 -n 5 --no-preview
```

Use your actual camera JSON path. Camera baseline files named `usbcam.json` are
also discovered using the existing inheritance rules. Add `--camera-key VID:PID`
or `--device /dev/videoN` when necessary to select exactly one device. The program
never substitutes another camera if a selector fails. Linux needs `v4l2-ctl`
(the `v4l-utils` package) and access to the selected video device.

If only Pillow is missing, install Pillow in your current environment.
`requirements.txt` is supplied for a fresh environment; its OpenCV wheel is not
needed when a working custom OpenCV build is already installed. For unattended
headless installations, opencv-python-headless may replace opencv-python; leave
preview disabled. Windows commands can use `py -3` instead of `python3`.

The last command takes five images after settings application, settling and the
`Start capture? [Y/n]` prompt. `-a` / `--auto-start` skips that prompt. The original
active `get_sec_fractions(4)` alignment loop runs once, after the prompt, followed
by the first acquisition. This preserves the established behavior; measured
acquisition timestamps are recorded, not replaced by calculated schedule times.

Default output is a fresh datetime directory. The exact directory and metadata
filename are printed before alignment. Check the five images and CSV files before
starting a long session. `examples/basic.json` is illustrative, not a tested
preset for your particular camera; do not use its mode/control values blindly.

## Interactive setup and terminal formats

```sh
python3 tlcam-usb.py
python3 tlcam-usb.py -i
python3 tlcam-usb.py -t examples/basic.json --pretty
python3 tlcam-usb.py -t examples/basic.json --no-pretty
```

When camera settings are incomplete and stdin is a terminal, setup opens
automatically. `-i` explicitly opens setup even with an existing configuration;
`--no-interactive` disables it. A complete aware configuration or explicit JSON
continues without setup questions; the existing Start capture confirmation and
JSON auto-start setting still apply. Checks, settings dumps and simulations never
open the wizard. Piped/non-terminal input never silently starts an interactive
question sequence.

In manual setup the wizard lists detected cameras and their modes, then asks about exposure,
gain, white balance, ROI use, rotation, format, output, numbering, timing, preview,
terminal format and auto start. Existing configuration values are defaults.
After selecting the camera, choose **manual** (default) for the complete wizard
or **auto** to apply the resolved default settings without those questions.
Auto selects the camera's configured mode if available, otherwise a supported
1920 × 1200 YUYV / 30 fps mode, otherwise the first reported mode. It enables
automatic exposure and AWB, leaves manual gain/CT unapplied, and keeps an
explicit CLI camera-control override. Existing JSON and explicitly chosen
schedule/output settings remain active. In auto setup, Start capture is the only
normal question after selecting the mode; an existing image collision in a reused
directory still requires the existing overwrite safeguard. CLI `--auto-start`
continues to skip the Start capture question when explicitly supplied.
In manual setup the interval precedes digits and first image number. The
numbering span is shown in seconds and readable time; `Accept timing and
numbering [yes]` permits changes by answering No before capture setup continues.
The program warns before that confirmation if the requested duration exceeds
the nominal number or maximum-image capacity.
Preview is on by default; select No or use `--no-preview` for headless or
performance-sensitive capture. After initial image settling, a fresh frame opens
the preview **before** Start capture. The terminal reports whether the window
opened or why it could not. The preview keeps updating while the Start capture
question is open; the first saved image refreshes it after alignment.
The active-settings summary, including exposure, AWB, ROI and image format, is
printed with blank lines directly before the Start capture question.
The window remains open until Esc/Q in the preview or `preview off`; some OpenCV
backends report a false visibility value even for an open window, so visibility
alone no longer closes it.
The number-range limit is printed as a separate block immediately before the
requested duration, in seconds and readable hours/minutes/seconds. For a 2 s
interval and range 1..9999, the nominal first-to-last span is **19996 s =
5 h 33 min 16 s**; 5 h 43 min would be 600 seconds too long.
Explicit CLI values remain fixed. Camera ranges and native steps are checked;
mode/control application and verification still happen before settling.
No file or camera stream is opened by the wizard. Conflicting existing images
require explicit overwrite approval (default no); that approval is not replayed.
The final resolved settings, including terminal format and auto-start choice,
are saved in the session JSON as before.

`-P` / `--pretty` selects the requested compact terminal format:

```text
2026-09-25 00:08:14.0  time 90.000 sample-000046.jpg  latency 0.091 s
```

The default normal format is:

```text
2026-09-25T00:08:14.000091 time 90.000086 sample-000046.jpg latency 0.090726881
```

These are measured acquisition-start/session times, not scheduled times. Pretty
output truncates the calendar timestamp to one decimal and rounds elapsed time
and latency to three decimals. Normal output shows elapsed time to six decimals
and retains the stored latency string. Both omit the timezone from terminal
capture lines only; CSV/JSON timestamps retain timezone and their existing
precision. `settings.terminal.pretty` stores the choice in replay JSON.

User hardware feedback for 0.2.0: Linux / Python 3.14 / OpenCV 5, AR0234,
1920 x 1200 YUYV at 30 fps, 2 s interval, no preview: 46 saved images,
zero failures and zero drops. Reported pre-acquisition timestamps were 62–129 µs
past the whole second; settle used four fresh frames. This is a short user-run
hardware result, separate from the automated build tests below.

## USB capture lifecycle

The child process alone owns OpenCV VideoCapture. It drains the stream between
requests and supplies a newly read frame for each request. A native backend call
that blocks can be terminated by closing the child process; no second camera
process is opened until the first has exited. There is no claim that the measured
request time equals the sensor exposure-start time. IPC copies large frames and
its cost must be measured on the target machine.

Requested resolution, FourCC and FPS are checked against OpenCV readback.
V4L2 controls use the original native control mapping and explicit verification;
DirectShow uses the bundled camera helper, including native exposure conversion.
Unsupported controls fail visibly. Manual exposure duration contributes to frame
wait budgets and interval warnings. The adapter does not shorten an exposure to
make an interval fit. Windows RGB gain controls are not supported by this helper. Multiple Windows
cameras with the same VID:PID are rejected, because the existing native-control
helper cannot safely distinguish their control targets.

Settle has a finite seconds budget (default 8 s). It compares per-channel means
of the original ROI pixels and requires three consecutive comparisons within
one intensity unit by default, thus at least four distinct frames. It does not
resize or change the ROI. Control writes are verified separately. If fresh images
remain unstable until the budget expires, a warning is shown; missing camera
frames are acquisition failures, not an image-stability timeout. `--no-settle-image`
disables image comparisons but still requires a fresh frame and verified controls.
The budget is not silently extended for long exposures.

Consecutive acquisition/startup failures stop capture at the configured limit,
default three. A failed acquisition and reports of that same failure are not
counted separately. Recovery closes the old process, reapplies settings and settles.
Missed active targets during recovery are logged as camera-unavailable drops.
Readback errors are logged separately; a broken connection is handled by the next
acquisition attempt. File-writing errors stop the session and preserve already
published images.

## Metadata in still images

Camera USB and USB Timelapse embed the reported camera model, image dimensions,
application version and frame delivery time in JPEG and PNG. The OpenCV UVC
backend supplies a host receipt timestamp. Settings and asynchronous control
readback stay in measurement records. Image files omit unverified per-frame
exposure, gain, ISO and sensor timestamps.

Use `--artist`, `--copyright` or the corresponding camera configuration
fields to attribute saved images. The first line of `artist.txt` in the start
directory supplies an optional default Artist. `--legacy-copyright` reuses it
for Copyright when no independent value has been set. JPEG uses EXIF for ASCII
attribution and XMP for Unicode. PNG also provides Author and Copyright text.

The measurement directory is the base for image, log and local configuration
references. External configuration sources are identified by their hashes.
USB Timelapse image CSV records include `frame_received_at` and the SHA-256
of the published metadata-bearing image.

## Files and timing

Each session has unique names, even when `--no-datetime-dir` reuses a directory:

- `tlcam-SESSION[-NAME].json`: replay settings, hardware information and final status.
- `tlcam-SESSION[-NAME]-images.csv`: one row per attempted scheduled/manual image.
- `tlcam-SESSION[-NAME]-camera-values.csv`: initial/changed values with their own
  readback times, plus a per-cycle `cycle_end_s` diagnostic.
- `tlcam-SESSION[-NAME]-first-image.json`: one snapshot for the first successful image.
- `tlcam-SESSION[-NAME]-events.csv`: created when events/errors occur, with quoted text.
- `PREFIX0001.jpg` or `.png`: the normal image sequence.

Images CSV columns:
`ts_iso,timestamp,time,cycle,timing_id,number,filename,scheduled_s,frame_received_s,interval_s,latency_s,settings_id,status`.
Camera-values CSV columns:
`time,cycle,number,settings_id,parameter,value,source`.
No separate diagnostic mode is required. Control readback is not per-frame sensor
metadata, so its `number` is blank. Pre-session readback also has blank session time.
Unavailable values are empty, not substituted with requested values. Runtime
settings changes increment settings_id only after successful verification and
commit a complete history entry before the first image using that ID. Rejected
and rolled-back requests keep the previous ID.

`latency_s` ends after image encoding, file flush/fsync and atomic publication.
CSV/JSON work, control readback, detection-pair storage and preview happen afterwards. `cycle_end_s` is a
later diagnostic sample before final wait calculation (its own log write follows
that sample). The final scheduling calculation is after output operations and
is repeated after drop logging. The wait services terminal input and window close
events without a continuous busy loop. Only the agreed initial alignment spins.

A lock prevents simultaneous sessions in one output directory, even with `-f`.
Image files are published atomically; without force, a late filename collision
cannot overwrite an existing file. Force replaces only images actually written,
not the entire old series; it is never saved as reusable permission in JSON.
Unique metadata/CSV files are never truncated by force. Atomic no-overwrite
publication uses a hard link on the output filesystem; unsupported filesystems
fail visibly. `.tlcam.lock` may remain after exit; its existence is not the lock.

## Live terminal

Press **TAB** to open the command line. It starts disabled. The prompt, for example
`C0856 E+>`, shows the last successfully completed cycle and terminal echo state.
TAB closes an empty command line; with text present it does nothing. Enter submits
one complete command. Esc clears input. Camera work runs outside the input thread.

```text
help
status
interval 0.5
pause
resume
capture
exp 20
exp 10 ns
ct 5000 s
awb
motion 0.5 end=+60 hold=5 return=previous
motion off
digits 6
echo off
preview on
quit
```

`help` / `?` and `status` use separate screens; any key closes them and is consumed.
Capture continues while a screen or quit confirmation is open. Normal echo hidden
while editing/in an overlay is counted rather than retained in an unbounded buffer.
Command results and errors remain visible; an essential message dismisses an overlay.
When the command line is closed, capture rows and the final session summary are
printed sequentially without screen cursor positioning.
`echo` alone reports its state; `echo on/off` changes terminal capture rows only.
CSV, metadata and event recording continue regardless of echo.

`quit` asks `End capture session? [y/N]:`; blank/no/Esc keeps the session running.
Ctrl+C finishes the current protected image without asking. Esc/Q in the preview
closes only that window. `preview on` opens it again at the next available camera frame.
Ctrl+C also restores the cursor to a clean bottom line when the command prompt,
status screen or help screen is open, before printing the session summary.

Preview keys match campreview-usb: **F** toggles fullscreen/windowed view;
**SPACE** toggles ROI/full field of view when an ROI is configured.
Both operate on the latest preview frame, so they respond between captures.
The initial window is explicitly sized to 960 x 720; GUI startup events are
processed before the Start capture prompt. On Linux, the optional GTK accessibility
bridge is disabled by default, as in campreview-usb, to avoid its atk-bridge warning.
Set `NO_AT_BRIDGE=0` when accessibility support is needed. Other diagnostics remain visible.
The initial view is ROI when configured, otherwise FOV. These display controls
never change the saved ROI or the motion detection area. No extra camera read
is needed to switch views. Esc/Q closes only the preview, leaving capture running.

The preview's default 2 fps cap is still a test setting, not a separately locked
specification decision. The preview requests unsaved camera frames between captures when there is enough time before the next scheduled event. Near a scheduled capture, it skips optional reads; short intervals can therefore show only saved frames. Preview-only frames do not create image numbers or CSV image rows.

See [RUNTIME.md](RUNTIME.md) for exact timing, motion, control and pause semantics.

At session end, `tlcam-<session>-final.json` is written only when a successful
user setting change in the last active schedule row is still effective.
Without a schedule, the whole session counts as one row. Each successfully
applied explicit schedule row begins a new change-tracking period; automatic
motion expiry/hold transitions do not begin another row. Rejected commands,
readback fluctuations, pause/capture/status commands and reverted changes do
not cause a final file. Camera settings, interval, motion settings, digits and
the terminal preview on/off command participate in this check.

The final file contains the current reusable settings with `schedule: null`.
It can be passed to `--tlconfig` to start a new session from zero, using the
configured starting image number. Automatic camera modes remain automatic;
inactive manual values and readback values are not substituted for them.
Transient pause, settle, motion hold and pending commands are not replayed.
If normal capture is no longer permitted, a remembered interval is not activated
by the final file. Original metadata retains initial settings, schedule and
change history. The final filename is recorded there and printed on shutdown.
No reusable final file is produced if a camera-control failure leaves the
hardware state unknown.

`--rotate 0|90|180|270` sets clockwise rotation for saved images and preview,
overriding configuration rotation. ROI cropping is performed before rotation.
`interval SEC` takes effect immediately; old `next`/`now` suffixes are removed.
Live `start`, `stop` and `end` are not aliases. CSV `stop` remains a schedule pause.
The clock is aligned only once at session startup. Neither live interval changes
nor `capture` realign time or round their application time to whole seconds.

## Camera controls and runtime settle

`exposure` (`exp`) uses milliseconds; `ct` uses kelvin. `gain`, `rgain`, `bgain`
use camera-native units and ranges. `exposure auto`, `gain auto`, `ct auto` and
`awb` require supported camera controls. `awb` is an alias for `ct auto`.
Every camera command accepts optional `s` (settle) or `ns` (no settle).

Runtime settle defaults **on**. Choose it using `--runtime-settle` /
`--no-runtime-settle`, `settings.capture.runtime_settle`, interactive setup, or a
CSV `runtime_settle,on/off` row. A per-command suffix overrides the default only
for that command. Initial image settling remains separate.

Controls use the same native adapter at startup and during capture. A failed
write/readback restores the previous working settings. A restoration that cannot
be verified stops the session. An uncertain timed-out control write also stops.
Unsupported automatic gain is rejected, never emulated by changing exposure.
No control command generates an extra image.

## Motion detection and reference pairs

Detection is off by default. Use a schedule motion row, the live `motion` command,
or `--motion --motion-interval SEC` (see `--help`). `--no-motion` is an explicit
barrier against all these sources. A live motion window without End is indefinite.
The detection sampling interval is separate from its triggered capture interval.
Default sampling is 1 s, configurable with `--detect-interval` / JSON. Capture
frames are reused when detection is due; an additional read close to the next
capture target is deferred to that capture. The detector uses the saved-image ROI.

`settings.detection.mode=motion` compares successive frames. `change` retains the
reference until enough difference accumulates and can detect slow change. Channels
are gray/r/g/b/rgb. Pixel comparison defaults to median 3x3, difference threshold
10 and changed area 1%. RGB counts a changed pixel once. Auto sizing reduces large
ROIs toward 640 pixels on the long side while keeping the short side at least 240;
small ROIs are not enlarged or reduced. These are configurable starting values.

Mean measurement uses the original ROI resolution and no median filter; direction
can be either/increase/decrease, default difference threshold 10. Gray conversion
or explicit channel selection happens before measurement. The detector is an
isolated, replaceable component; camera, scheduling and storage are separate.

A newly accepted trigger stores a separate lossless before/after PNG pair at the
analysis resolution and channels in `tlcam-SESSION[-NAME]-motion/`, linked by a
motion CSV. Retriggers of an existing hold do not duplicate pairs. Automatic pair
saving is suppressed during pause, like other automatic disk image saving.
The ordinary image names stay unchanged. No JSON is created for each image/pair.

On first motion activation, images CSV gains `detection_settings_id,trigger`
immediately before `status`. Existing rows are migrated with blank new fields.
The migration streams the existing file instead of loading it all into memory,
but its disk cost can affect a short interval. Detection configuration is recorded
in metadata with algorithm/version ID. Runtime detector-type/threshold editing
and a server transport are not implemented; select detector configuration before
capture. Standalone operation is complete without any server.

## Motion simulation

```sh
python tlcam-usb.py --simulate -s examples/motion-schedule.csv --scenario examples/capture-during-motion.json --simulate-until 75
```

This example keeps its normal 10 s grid. A manual capture at 42.5 s is independent;
it does not reset the grid, round to 43 s, or wait for motion. The example contains
no detection inputs, so the window does not start a motion burst. Normal capture
continues. The separate `motion-events.json` supplies synthetic detection events
for scheduler tests; it does not replace real OpenCV analysis in capture mode.

Supported scenario actions: `interval` (`value`), `capture`, `pause`, `resume`,
`settle_start`, `settle_end`, `quit`, and `detection` (`result`: detected/no_change/
not_evaluated, optional `received_s`). Each has `time_s` and `action`.

## Configuration

Undated `tlcam.json` files are merged from the farthest ancestor to the working
directory. `-t FILE` selects an explicit configuration instead. Camera baseline
`usbcam.json` supplies missing camera values; `-c FILE` explicitly overrides
camera values. Individual CLI values win. Dated session files are not discovered.

The accepted root is:

```json
{
  "schema_version": "1.0",
  "program": "tlcam-usb.py",
  "settings": {}
}
```

`history` and `session` may also be present but are not replayed. Missing settings
inherit defaults; explicit `null` disables an optional initial interval, limit,
ROI or schedule. Unknown setting keys, duplicate JSON keys, booleans as numbers,
NaN/infinity and invalid ranges are rejected. `force` is never a JSON setting:
only `-f` grants permission for this invocation.

Resolved settings can be printed without writing a file:

```sh
python tlcam-usb.py -t examples/basic.json --show-settings
```

Use shell redirection if you want to save the resulting replay JSON. The output
base is resolved to an absolute path, preserving where a relative path was
defined. Moving the resulting file does not retarget that output base implicitly.

`settings.camera` uses a small adapter wrapper:

```json
{
  "selector": {"key": "32e4:5234", "serial": "2601240001"},
  "settings": {
    "name": "Example camera",
    "resolution": {"width": 1920, "height": 1200},
    "stream": {"fourcc": "YUYV", "fps": 30},
    "exposure": {"auto": true},
    "white_balance": {"auto": true}
  }
}
```

The inner settings preserve the common camera field names. Identity fields are
separate because the legacy camera schema rejects `serial` inside a settings
entry. Supported selector fields are `key`, `serial`, `by_id`, `device` and
`instance_id`. A unique real device match will be checked by the USB adapter.
`--camera-key` optionally selects a VID:PID entry; `-c/--camera` always means a
configuration file. Multiple camera models in an imported file require a key in
non-interactive capture; the wizard can provide missing values.

ROI and schedule can be embedded objects, `null`, or source-path strings.
Source paths are resolved relative to their defining JSON. The resolved output
embeds their contents. CLI `--roi FILE` and `--schedule FILE` use the working
directory. A ready ROI is validated and used exactly; mismatched source/capture
resolution is rejected. No scaling or parity growth is performed.

`settings.detection.disabled` is the explicit disable barrier for `--no-motion`;
it disables schedule windows too and survives replay. `enabled: false` alone
only disables full-session motion. This extra field makes the previously agreed
CLI distinction representable in a replayable configuration.

The CSV schedule reader uses the existing editor's time-mode parser. If any
Time/End value contains a colon, that file is in clock mode: a compact `2` then
means two hours, not two seconds. For decimal seconds, use seconds-only entries.
Schedules may exceed 24 hours. A scheduled `return=previous` can use a CLI initial
interval or one established by a live command before the event. With no statically
known interval, validation warns; the runtime rejects that event if no interval
exists when it is applied. A rejected motion event leaves the previous rule intact.

The example camera mode/controls are illustrative, not hardware-tested presets.
Stream FPS, exposure and whole-cycle time remain distinct quantities.

## Tests and scope

The complete USB suite, including pytest function tests, runs from this directory:

```sh
python3 -m pytest -rs tests
```

Native codec tests require a matching C/pkg-config/FFmpeg development toolchain.
For the optional storage backend, build `vrecorder/native/storage_build.sh` into
an owned separate directory and set `VRECORDER_STORAGE_NATIVE` to its executable.
An unset helper prerequisite is skipped; an explicitly configured invalid helper
is an error. Native checkpoint tests also require working local Unix-socket IPC;
a restricted runner that denies IPC cannot qualify that contract.

Publication tests require the actual test directory to be on Linux/ext4. They
skip unsupported filesystems, including tmpfs, without changing ext4 assertions.
Use RAM temporary data for ordinary tests; run the small ext4 subset only on an
explicitly approved ext4 test directory. Cross-platform Windows test doubles can
run on Linux, but actual Windows execution and driver acceptance require Windows.
A missing prerequisite is a documented skip, not a successful platform test.

```sh
python3 -m unittest discover -s tests -v
```

Tests include updated scheduling/configuration coverage, a POSIX pseudo-terminal
with capture continuing during quit confirmation/help, control rollback, paused
detection, motion handover, digit extension/collision handling, and synthetic images
through actual ROI/encoding/publication/CSV storage, first-image JSON, latency
separation, late logging/drop behavior, force and directory locking, quoted error
text, finite settle and termination of a deliberately blocked child process.
OpenCV worker tests replace the physical driver with a test double. Image tests
are skipped if dependencies are missing; install capture dependencies to run
those tests. See `TEST-RESULTS.txt` for the build result.

No physical USB camera, graphical preview, Windows driver, Raspberry Pi
performance or multi-week endurance test was available in the build environment.
The user supplied the separate 0.2.0 hardware result recorded above. The code is ready for the short target-camera integration run above, not a
claim of completed hardware qualification or completion of the entire specification.

The original camera tools were not modified. Bundled sources and their minimal
package-specific changes are listed in `SOURCES.md`. Unused legacy helper functions
remain in those modules; the runner does not call their old stream/settle/storage
implementations.

## Windows fractional camera FPS (0.5.4)

A fractional mode may produce an integer OpenCV DirectShow FPS readback, such
as LifeCam Studio 1920 x 1080 YUYV at 7.5 fps reporting YUY2 at 8 fps.
Startup now accepts only a nearest-integer FPS approximation in this DirectShow
case and prints a notice. Resolution and pixel format remain strictly checked;
YUY2/YUYV are aliases. The V4L2 1% FPS tolerance is unchanged. Other FPS
mismatches and missing/non-finite FPS are still rejected.

Session hardware metadata retains both requested_mode and mode (reported),
fps_source, fps_measured=false and warnings. This does not establish the actual
sensor cadence or change the requested setting/timelapse interval. A future
video recorder must not use this property as a measured frame rate or PTS.

## Recovery diagnostics (0.5.4)

Every failed camera recovery is now printed even with echo off, including the
consecutive failure count and whether failure occurred during opening or settle.
Timeouts identify the awaited worker reply (ready/frame/control/readback). The
terminal announces the failure limit and successful recovery. Error events use
result=ERROR; rejected/rolled-back controls also retain the reason in CSV.
The three-failure policy, settings replay and final-settings eligibility are
unchanged. This release improves diagnosis; it does not claim to repair the
LifeCam stream stall following a runtime switch to automatic exposure.

## Camera controls and recovery (0.5.4)

Manual setup displays camera capability min/max values in numeric prompts.
Resolved CLI/configuration values retain precedence; otherwise the native
factory default (`default` or Windows `default_value`) is used, then a current
value, then a fallback if capabilities are missing. CT-only cameras skip the
WB method question. For example, a camera advertising 2500..10000 K and default
4500 displays `Color temperature (2500..10000 K) [4500]:`. No VID:PID-specific
values are built into this behaviour. Channel gains show their own ranges and
defaults when supported. Windows exposure raw log2 limits/defaults are converted
to milliseconds; requested values may quantize to the native exposure steps.

After a successful or rolled-back runtime control transaction, the program
requests a fresh frame. A successful SET/readback and a successful stream health
check are logged separately. `ns` skips stabilization, not this health check.
A stalled stream is closed and reopened in the same session, with the same
physical identity, full capture mode and accepted settings reapplied. Numeric
device indices may change; an absent or ambiguous physical identity never falls
back to a different camera. Stable serial/by-id/instance identifiers are best;
a device-only selector has only that device path's identity guarantee.

A rejected control keeps capture running. If a control response is missing or
rollback failed, the program reopens with the previous accepted configuration.
The control exception itself does not increment the frame failure streak.
Failed reopen/fresh-frame recovery attempts do increment it. Any fresh recovery
frame resets the streak. With limit 3, an initial stream failure permits two
further failures; the third consecutive failure ends the session. Normal
capture after recovery uses the existing session, logs and image numbering.

**Exit policy: leave last state.** Normal exit does not force AE/AWB on or restore
factory defaults. Recovery explicitly reapplies the known configuration; on an
unknown control result it uses the previous one. If recovery fails, the program
reports the unverified state and closes/terminates its worker without further
speculative camera writes. This cannot guarantee that a hung USB device is reset;
physical reconnection may still be necessary. No Windows system mode is changed.
An unresolved control state suppresses reusable final settings. Successful
control SET followed by a stream failure remains distinguishable: recorded
control intent is known, but stream functionality has not been verified.

Manual exposure readback verifies the **standard exposure control**, not the
whole imaging pipeline. Internal automatic gain, brightness compensation or
other processing may remain active. No TrueColor/vendor-XU controls are used.

### Windows compatibility notes

User tests: Microsoft LifeCam Studio worked in Windows Camera Basic mode but
Photo/Video failed after switching to Advanced. HP HD Camera worked in both.
These are device-specific observations, not a rule that Advanced is preferable.
The reported tlcam LifeCam tests used Basic mode. As a troubleshooting step, test
Basic mode manually and close other camera applications. tlcam never changes
Basic/Advanced Camera Mode. No LifeCam-specific registers, selector-22 logic or
vendor extension-unit reverse engineering is included.

Recommended target test: short session, `exp 8`, `exp auto`, `ct 2700`, and the
same exposure switch with `ns`; inspect `stream_health`, recovery events and
saved-image continuity. Simulated tests cannot prove that a particular driver
will recover after a hardware/firmware stall.

## Windows composite cameras (0.5.4)

IR and RGB functions may share VID:PID. A full PnP instance_id now resolves both
the FFmpeg DirectShow target and native control capabilities. Different USB
interfaces or physical instances are not rejected merely for sharing VID:PID.
A supplied instance ID must match exactly after symbolic-path normalization;
there is no friendly-name fallback. Legacy VID:PID/interface-only matching is
accepted only when unique. Mode queries use the selected alternative device
path rather than a potentially duplicated friendly name. OpenCV index mapping
still relies on DirectShow enumeration order and requires hardware validation.


## Video recording milestone

The historical v0.1 one-shot API remains covered by regression tests. The current
`vrecorder-usb.py` entrypoint uses the persistent fixed-mode session documented
below, with terminal start/stop/close commands and Ctrl+C safe session close.
Shared packages are retained; only USB controls gain an opt-in fixed-FPS policy.
The tlcam application is unchanged.
See [vrecorder/README.md](vrecorder/README.md) for CLI, timestamp semantics,
installation dependencies, limits and physical camera verification.

## First persistent vrecorder integration candidate

The current top-level vrecorder-usb.py now provides a fixed-mode persistent session
with same-stream setup/recording preview, MJPEG broker, FFV1 child and transactional
SHA/CRC-validated publication. See [vrecorder usage](vrecorder/README.md) and
[VRECORDER_FIRST_VERSION_IMPLEMENTATION.md](vrecorder/README.md).
Historical subtrees, ZIP archives and root recordings remain read-only references.
