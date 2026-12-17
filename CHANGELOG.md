# Scientific Imaging changelog

## 1.2.7

- The Linux installer uses compact per-application manifests and verified shared
  file reuse. A durable per-application transaction supports interrupted
  updates and `--repair` of managed launchers or payloads.
- Optional Raspberry Pi desktop setup adds the experiment terminal and two
  offline PDF shortcuts. The terminal stays available for subsequent commands.
- Cam-imgcheck 0.3.3 puts help below the preview or in a paginated overlay
  and wraps status readbacks at control boundaries.
- CamPreview RPi 1.1.3 separates shutter and analogue gain prompts. Python
  camera windows select a compatible Qt platform with user overrides honored.
- Camera RPi 1.1.3 shows a capture preview synchronized with the saved still and
  records requested controls separately from the captured frame's readback.
- `spi` and `spi-docs` use the suite version and ship both updated PDF guides.

## 1.2.6

- CamPreview RPi 1.1.2 and USB Preview 0.11.2 share a responsive layout for
  camera identity, view state, control readbacks and keyboard shortcuts.
- Windowed previews follow the image aspect ratio, including ROI views and
  portrait rotation. Fullscreen fits the image inside the display area.
- Both previews round values for display. CSI distinguishes sensor metadata
  from configured and requested values. USB identifies nominal frame rates
  and driver readbacks, including raw gain in device units.
- `spi-docs` installs the refreshed 1.2.6 offline guides.

## 1.2.5

- Cam-imgcheck 0.3.2 fits the status and help panels to the camera image in
  landscape and portrait views. The grouped help fits on a Full HD desktop.
- The ROI outline follows the pointer in LIVE and PAUSED. Releasing the
  button commits the selection in native main coordinates.
- Cam-imgcheck uses native Qt Wayland when the matching plugins are
  available and selects XWayland for Qt builds with only XCB. Explicit
  platform settings take precedence.
- Linux and Windows installation and update summaries show application
  versions, payload-only changes, counts and actionable diagnostics.
  Verbose output includes unchanged applications and payload identifiers.
- `spi-docs` installs the refreshed 1.2.5 offline guides.

## 1.2.4

- The `spi` main menu arranges complete actions in columns sized for the
  terminal. `0. Exit` stays together in the default desktop terminal.
- Cam-imgcheck 0.3.1 places Now and Max on separate lines when they need
  more room. Both values keep their existing decimal format and font size,
  and the plot retains its height.
- `spi-docs` installs the refreshed 1.2.4 offline guides.
  [Deployment and verification](docs/testing/RELEASE_1_2_4.md)

## 1.2.3

- Start the Linux installer and browse, diagnose, or preview changes with an
  ordinary account. System changes check the target permissions before
  preparing files.
- Cam-imgcheck 0.3.0 adds optional Laplacian variance history for manual
  focusing. It uses elapsed time and supports independent visibility, corner
  and opacity controls alongside the histogram. [Cam-imgcheck guide](docs/cam-imgcheck/README.md)
- Camera tools align normal, verbose and debug output and preserve useful
  warnings, errors and capture metadata.
- The managed `spi` launcher browses, searches and starts installed applications
  in the selected working directory. Direct commands and the standalone
  `roiapps.py` menu remain available.
- The workflow and color calibration guides are available offline in the
  standard installation. `spi-docs` and the desktop shortcuts open the PDFs.
  [Deployment and verification](docs/testing/RELEASE_1_2_3.md)

## 1.2.2

- Raspberry Pi Timelapse 1.0.2 adjusts the preview FPS limit with `[` and `]`
  using the same continuously configured camera session and capture schedule.
  The terminal shows an aligned capture table, actual counts and capture-to-save duration.
- Supported still-image paths embed exposure and other measured camera
  readbacks when the API supplies them, with optional Artist and Copyright.
  Timelapse and still-capture records use portable dataset references.
- Installer 1.2.2 adds repository-root install, update, diagnostics and removal
  commands. Each provides operation selection, read-only plans and elapsed time.
  Managed Python deployments verify unchanged applications in one process and
  share verified identical resources on supported filesystems.
- `reslog.py`, the timelapse verifier and physical camera lifecycle checks are
  available from the source checkout. [Verification results](docs/testing/RELEASE_1_2_2.md)
- USB VRECORDER Light Edition 0.1.1 leaves container stream tags out of its
  read-only verification sink, avoiding an FFmpeg 9.1 metadata warning.

## 1.2.1 · Phase 2 · PENDING ACCEPTANCE

- Raspberry Pi Timelapse 1.0.1 updates the live view during start confirmation.
  A rate-limited lores preview stays in the same window across shots. P freezes
  the display, O turns the picture off or back on, and ? lists the controls.
  Captures continue with the display frozen, off or closed.
- The capture scheduler waits on its absolute deadlines. Headless runs can
  sleep until the next scheduled event. The normal terminal summary reports
  saved, failed and missed shots. The managed timelapse payload includes the
  same Inter fonts as Camera RPi. [User guide](apps/capture/rpi/rpi_timelapse/README.md)
- [Phase 2 hardware results and pending laboratory checks](docs/testing/PHASE_2_ACCEPTANCE.md)
  include the short IMX708 comparison. The cause of the earlier crpi08 reboot
  remains open.

## 1.2.0 · Phase 1 · PENDING ACCEPTANCE

The suite version follows the application installer's minor version. Individual
application versions and installed payload identifiers remain independently
tracked. [Application versions](docs/installation/APPLICATION_VERSIONS.md)

- The Linux installer checks write access before planning a write operation.
  Read-only plans and diagnostics can run as an ordinary user. It shows
  prerequisite and planning progress and streams the optional cam-preview
  Meson/Ninja build. Each operation reuses its checked Python imports and common
  source snapshot. [Installer guide](docs/installation/SCIENTIFIC_IMAGING_APPS.md)
- Cam-imgcheck 0.2.0 starts in LIVE FAST. The window shows displayed frame rate,
  requested and reported exposure and gain, and the X mode shortcut. Exposure
  updates use lores readback in FAST and preserve the settled main still path.
  P now pauses or resumes. S saves a fresh live still, the paused view, or the
  reviewed still according to the active mode. Space/Enter still prepares or
  captures a verified still. An explicitly requested reference is approved in
  the window. [Cam-imgcheck guide](docs/cam-imgcheck/README.md)
- Camera RPi 1.1.0 adds window help, pause/resume and S to save. Ordinary output
  shows the active settings and save results with important warnings and errors.
  `--verbose` adds configuration and `--debug` adds camera logs.
  [Camera RPi guide](apps/capture/rpi/rpi_still/README.md)
- The Cam-imgcheck and Camera RPi keyboard panels use 16 px Inter Semibold
  labels in `#E8E8E8` and Inter Regular action text in `#B8B8B8`. The installers
  include both faces and the applications cache the rendered panels. The
  operator visually accepted the keyboard typography and layout.
  [Window screenshots](docs/testing/PHASE_1_ACCEPTANCE.md#visual-comparison-for-the-operator)
- Aspect-ratio ROI editor 0.17.0 offers a 1920 × 1080 generic image on Enter and
  shows the active movement steps. Use +, - and 0 to double, halve or reset
  them. [ROI editor guide](apps/roi/editor/README-rpi.md)

The IMX477 and applicable USB/UVC checks remain pending. The Linux managed
update runs through `03-update.sh`. Phase 1 measurements,
compatibility details and the operator acceptance procedure are recorded in the
[acceptance report](docs/testing/PHASE_1_ACCEPTANCE.md).
