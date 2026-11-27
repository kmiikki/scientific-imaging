# Scientific Imaging installer validation

25 November 2026. The local source checkout was based on
`dab77ae48d1ec965c433aa78775cb080570995e6` and included uncommitted
application and installer sources. The revision ID alone therefore does not
identify the full tested snapshot. This work used disposable RAM-backed
prefixes and preserved the system application prefixes and both installed
Python environments.

## Installation and lifecycle

| Host | Scope | Result |
|---|---|---|
| Raspberry Pi 5, Raspberry Pi OS Trixie, libcamera 0.8 | All compatible applications | Read-only plan selected 43 and excluded 4. Installation and manifest/runtime diagnostics passed for all 43. Native preview built using the target toolchain. Removal plan verified all 43, and a general command started from an unrelated working directory. |
| Ubuntu 24.04.5, existing Scientific Python `science` | All compatible applications | Read-only JSON plan selected 33 and excluded 14. |
| Ubuntu 24.04.5, same environment | Seven applications including USB Full | PTY menu displayed the selected plan and cancellation left the target absent. Selected installation and diagnostics passed. Update reused the registered Science interpreter and returned `KEEP` for all seven. Approved removal preserved an unmanaged file. |
| Raspberry Pi 5, independent restricted local account | Installed general ROI and CSI still commands | Both commands ran `--help` through installed symlinks from an unrelated working directory. Full account-by-account GUI and device-permission acceptance remains separate. |

The Pi plan estimated 197,108,232 logical bytes of selected Python source
payloads (188 MiB). The resulting `lib` tree occupied 202,009,571 apparent bytes
(193 MiB), including 3,103,425 bytes of native preview runtime. Filesystem
allocation on the test tmpfs was 357,285,888 bytes (341 MiB).
Each generic Python payload retains its own copy of the application and
shared-module layout. Small-file allocation and release staging increase space
use beyond the logical estimate. Installer manifests and the existing payload
layout were retained.

## Regressions

| Suite | Result |
|---|---|
| Installer and payload engine on Ubuntu | 35 passed. |
| Installer and payload engine on Pi 5 | 34 passed and one expected skip for a fixture that requires the absence of `/opt/rpi`. |
| Pi application and Cam-imgcheck suites, plus float normalization | 312 passed in the existing Pi environments. |
| Ubuntu entrypoints, ROI, camera configuration and NumPy normalization rerun | 58 passed plus 38 subtests. |
| USB schedule, publication, recorder and startup rerun with the existing Science FFmpeg on PATH | 160 passed plus 20 subtests. |

The initial combined Ubuntu run returned 1,848 passed, 61 failures and 320
skips. It mixed Pi-specific suites with the Ubuntu host, used the system
FFmpeg, and ran USB schedule tests from the repository root. The follow-up
runs above covered the failing groups with their required interpreter, tools
and working directory. Three older ROI and camera-configuration test files
were corrected to load the current source paths. The combined run was not
repeated as a single invocation.

## Physical camera checks

| Pi 5 workflow | Evidence |
|---|---|
| IMX477 still | One PNG at 640 × 480 under manual exposure, gain and white balance. |
| IMX477 timelapse | Three numbered 640 × 480 PNGs, with a requested one-second interval and clean exit. |
| IMX477 Pi Full and LE | Each produced a 640 × 480 FFV1/MKV clip with 21 decoded frames over the short run. FFprobe and complete FFmpeg decode passed. Full reported clean integrity and matching timestamps. Disposable clips used tmpfs, while persistent Full recordings require ext4. |
| Cam-imgcheck on IMX477 and IMX708 NoIR | Four paired-frame measurements completed at 10 and 30 ms, analogue gain 2. All were inconclusive because the scene failed the chart-contrast check. One IMX708 measurement also exceeded the allowed shadow-clipping difference. The test requires a controlled chart and a real GUI-presented reference for acceptance. |

Previous native Pi 5/IMX477 X11/EGL display acceptance remains bounded to that
setup. This run leaves the complete GUI preview, FOV and rotation checks,
Cam-imgcheck WYSIWYG qualification, Pi 4, long recording, power-loss and clean
image fleet acceptance open. The installer is ready for a supervised lab pilot.
A GitHub release still needs a reviewed committed source snapshot and release
archive. [Physical and analysis checklist](../testing/SCIENTIFIC_IMAGING_ACCEPTANCE.md)
