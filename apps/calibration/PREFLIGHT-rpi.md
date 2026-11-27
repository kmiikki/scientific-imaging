# Raspberry Pi camera acceptance preflight — 2026-10-29

Status: source integration and offline preflight PASS. Camera capture and
hardware acceptance have not been performed and require separate authorization.

## Repository and source integrity

- Branch `master`; working tree already had 13 modified tracked files and
  untracked application/test/import trees. No commit was made.
- No AGENTS.md found in the repository or checked ancestor directories.
- AWB v0.4.2 is at `apps/calibration/awb/awbgains-rpi.py`.
- ROI Sharpness v1.4 is at
  `apps/calibration/focus/roi-sharpness-rpi.py`.
- Rechecked all 20 imported non-manifest files against the retained staging
  packages: byte-identical. All 18 AWB checksum entries pass. Modules, original
  tests, fixture and documentation are present; no source integration gap found.
- All 16 distinct imported Python sources compile in memory. Algorithms,
  application-local ROI handling, CLI/defaults and output formats are unchanged.

## Camera enumeration

Explicitly requested `rpicam-hello --list-cameras` reported:

| Index | Model | Reported sensor size | Device path |
| --- | --- | --- | --- |
| 0 | imx477 | 4056x3040 | `/base/axi/pcie@1000120000/rp1/i2c@88000/imx477@1a` |
| 1 | imx708_noir | 4608x2592 | `/base/axi/pcie@1000120000/rp1/i2c@80000/imx708@1a` |

The sandbox initially reported `Could not open any dmaHeap device` and
`No cameras available!`. Approved enumeration outside the sandbox succeeded.
This was device-access isolation, not evidence that the cameras were absent.
Only enumeration was performed; no capture stream was started. Reconfirm the
mapping before later tests; indexes are not permanent individual identifiers.

## Hybrid camera environment

Inspected `/usr/local/bin/envrun` and used **`envrun rpi`** for all application
test runs. No lab314 camera tests were run.

| Component | Verified version/source |
| --- | --- |
| Python | `/opt/rpi/bin/python`, 3.13.13 |
| Picamera2 | 0.3.37, `/usr/lib/python3/dist-packages` |
| libcamera Python bindings/library | 0.7.2+rpt20260817-1 (installed Debian packages) |
| OpenCV | 4.10.0, system Python extension |
| NumPy | 2.4.3, rpi environment |
| SciPy | 1.17.1, rpi environment |
| Matplotlib | 3.10.9, rpi environment |

All six dependency modules imported successfully without constructing a camera.
The hybrid rpi environment exposes system dist-packages alongside its own
scientific packages. The first dependency probe produced a Matplotlib cache
warning because its default home cache was not writable in the sandbox;
subsequent tests set MPLCONFIGDIR to a temporary directory and passed.
No dependency installation or environment modification was needed.

## Fresh offline results

| Check | Result |
| --- | --- |
| Existing AWB unittest suite | 83/83 PASS; no skips/errors/failures |
| Repository integration suite | 6/6 PASS |
| AWB `--self-test` | PASS |
| Focus `--self-test` | PASS |
| AWB `--version` | 0.4.2 |
| AWB, focus, plot_awb and compare_awb `--help` | PASS |
| Imported-source syntax and checksum checks | PASS |

These are newly executed results, not copied from the earlier validation report.
Tests ran from `/tmp/rpi-preflight-7oz3mamw/`, using absolute application paths
and envrun rpi. This checks startup outside the application directories. The
unit suites were launched via a temporary unittest runner because envrun accepts
a script path rather than Python's `-m` option.

The tests exercise ROI JSON strict/relative geometry, nearest-file precedence,
shared-tool-generated JSON compatibility, CLI camera/default/path handling,
same-request sample processing, numerical serialization, output references,
lossless PNGs, headless plotting, readback/optimizer logic and failure paths.
AWB output schemas and image references are covered by the existing suite;
focus CSV/physical metadata still require the hardware checks below.

Application-test runs blocked actual camera-library imports with a temporary
import guard; fake-camera tests and mocked constructors were used. The separate
dependency probe imported the real libraries without constructing/opening a
camera. Bytecode was disabled for test runs; TMPDIR and Matplotlib caches were
outside the repository. Logs and a before-file snapshot are retained under the
temporary directory above (not durable repository artifacts).

## Prepared next steps and remaining limits

[HARDWARE-TESTS-rpi.md](HARDWARE-TESTS-rpi.md) contains the complete prepared
commands and order: IMX477 AWB, IMX708 AWB, IMX477 manual sharpness, IMX708
sharpness, then separately authorized IMX708 AF acceptance. It includes ROI and
output checks, manual micrometer records, per-camera gray-balance/repeatability
criteria, readback versus pixel-response timing and controlled shutdown.

No software preflight blocker was found. For the actual session, prepare the
neutral target/illumination, desktop access, per-camera ROI files with verified
view geometry, fresh output directories and session metadata. Picamera2's
actual AfMode/LensPosition/other AF controls and ranges remain uninspected:
opening camera objects to inspect these is deferred to the approved hardware
session. IMX477 has no focus motor; IMX708 Camera Module 3 NoIR has PDAF/VCM AF.

Stop after preflight and wait for explicit permission before opening cameras,
issuing lens commands or running hardware tests. No application code, USB
programs, legacy programs or original staging packages were changed.
