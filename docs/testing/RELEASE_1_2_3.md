# Scientific Imaging 1.2.3 deployment and verification

Scientific Imaging 1.2.3 includes the managed Linux and Windows installer
updates, the umbrella launcher and offline documentation. The changes build on
the [1.2.2 release](RELEASE_1_2_2.md), including portable capture records and
supported embedded image metadata.

## Laboratory deployment

1. Obtain the source archive for the reviewed release or a checkout of the
   release tag. Keep the source tree together for installation and recovery.
2. On Raspberry Pi OS Trixie or Ubuntu, use `./install.sh --all --plan` to see
   the proposed changes. For a fresh standard installation use
   `sudo ./install.sh --all`. To upgrade a managed standard installation use
   `sudo ./update.sh --all` from the 1.2.3 source. Ubuntu needs the existing
   Scientific Python root if automatic selection cannot resolve it. See the
   [Linux lifecycle guide](../installation/SCIENTIFIC_IMAGING_APPS.md).
3. On Windows, use the PowerShell installer with the existing Scientific
   Python environment. The normal install and update operations maintain the
   corresponding documentation release. See the
   [Windows lifecycle guide](../installation/WINDOWS_INSTALLATION.md).
4. Run diagnostics, open both installed PDFs, and start `spi` (Linux) or the
   installed `spi.ps1` (Windows) from the intended measurement directory.
   Run the first short capture with a synthetic target and verify its image,
   camera controls, timestamp and metadata before starting a measurement.

Use `spi-docs manual`, `spi-docs color` or the corresponding Windows
`spi-docs.ps1` commands to access the offline PDFs. The desktop shortcuts use the
system PDF viewer. CLI use in a headless or SSH session reports the local path.
The [workflow manual](https://github.com/kmiikki/scientific-imaging/releases/download/v1.2.3/Scientific_Imaging_1.2.3_User_Guide.pdf) and
[color calibration guide](https://github.com/kmiikki/scientific-imaging/releases/download/v1.2.3/Scientific_Imaging_1.2.3_Color_Calibration_Guide.pdf)
are also included in the repository.

## Verification scope

| Area | Evidence |
|---|---|
| Cam-imgcheck 0.3.0 | 43 camera-free capture, metadata, ROI, WYSIWYG and GUI regressions plus 8 focus-overlay regressions. Independent visibility, corner and opacity controls were exercised together, with tests for bounded time history, the current value and maximum, reset and ROI/stream changes. |
| Cam-imgcheck desktop | OpenCV ran in a local virtual X display with synthetic chart frames. The [live graph and updated shortcut guide](../cam-imgcheck/README.md#focus-with-sharpness-history) show the actual application rendering. |
| Physical IMX708 smoke | Raspberry Pi 5 listed one IMX708 and saved one verified PNG and JSON using a requested 8,000 µs exposure and analog gain 2. Capture reported 7,992 µs, gain 2 and a valid sensor timestamp. This checks one bounded capture path. |
| Native cam-preview 0.2.4 | Meson built the native preview and EGL/DRM plugins on Raspberry Pi OS Trixie with libcamera 0.8.0. The installed-interface version and help smoke commands returned the expected values. |
| Managed installation | 67 Linux installer regressions and 15 Windows manager regressions run on Linux. Upgrade tests cover an older managed selection, documentation version replacement, headless paths, desktop open dispatch, shortcut ownership, and rollback on a failed removal. Native Windows desktop operation remains unevaluated. |
| USB capture and video | 1,483 tests passed, with 313 skips and 260 passing subtests. The skipped tests cover unavailable backends or conditions reported by the suite. |
| Raspberry Pi regressions | 286 tests passed and one was skipped across still, exposure, calibration, preview, timelapse, ROI, and Full and LE recorder suites on Raspberry Pi OS. The automated fixtures were camera-free. |
| Scientific formats and catalog | Core tests and catalog checks verify measured-frame metadata, timestamps, ROI interchange, color analysis, and complete matching names across the 81-command catalog and User Guide. Versions are in the [application ledger](../installation/APPLICATION_VERSIONS.md). |
| Guides | All 39 PDF pages were rendered and reviewed. PDF and editable Word outputs share their text, figures, catalog data, and section structure. Checks confirmed all 81 command names in both User Guide formats and audited PDF links and private-path patterns. Both historical references informed structure and scope. |
| Actual offline PDFs | A disposable Ubuntu prefix containing a 1.2.2 application updated to install both 1.2.3 guides and launchers. Both local PDF files matched the repository bytes, the headless launcher returned their readable paths, diagnostics succeeded, repeating the update kept all three components, and removing the documentation component preserved the umbrella launcher. |

## Deferred or not evaluated

- The 24-hour, 72-hour, week-long, extended thermal equilibrium and 1,000-cycle
  lifecycle runs are deferred. The cause of the earlier reboot remains open.
- No new physical IMX477 or USB camera validation is included. Hardware results
  from earlier releases retain the application version, platform and sensor scope
  recorded in the [platform matrix](../installation/PLATFORM_MATRIX.md).
- Cam-imgcheck sharpness history is a relative focusing aid. Hold illumination,
  image processing, exposure and measurement geometry constant during a
  comparison. Live measurements and synthetic GUI checks do not establish optical
  resolution or accuracy of a laboratory measurement.
