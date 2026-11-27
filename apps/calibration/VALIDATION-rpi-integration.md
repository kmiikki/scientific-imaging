# Raspberry Pi calibration integration validation

Date: 2026-10-29. Scope: AWB v0.4.2 and ROI Sharpness v1.4, offline only.

## Changes

- Imported AWB into `apps/calibration/awb/`, keeping its flat Python module and
  test layout, including `tests_data/readback-regression.json`.
- Renamed only AWB documentation/manifest files to `README-rpi.md`,
  `VALIDATION-rpi.md`, and `SHA256SUMS-rpi`. Adjusted the two documentation
  filenames in the manifest without changing any recorded hashes.
- Imported the focus script and its original README into
  `apps/calibration/focus/` with their original filenames.
- Added repository-specific interpreter, invocation, ROI lookup, dependency
  and testing instructions in `README-rpi.md` in this directory.
- Kept application-local ROI implementations and all source code unchanged.
  No changes to USB applications, legacy programs or shared/platform code.

## Initial results on this Pi (system Python)

| Check | Result |
| --- | --- |
| AWB unittest discovery | 83 passed, zero failures/errors/skips |
| AWB `--self-test` | PASS |
| ROI Sharpness `--self-test` | PASS |
| AWB `--help` and `--version` | PASS |
| Focus, plot_awb and compare_awb `--help` | PASS |
| Syntax compilation in memory, 17 Python files | PASS; no bytecode output |
| Imported file comparison | 20 files byte-identical to staging; manifest handled separately |
| AWB SHA256 manifest | All 18 entries PASS |
| Snapshot of 636 pre-existing files | No changed or deleted files |

Tests ran with `/usr/bin/python3` 3.13.5, NumPy 2.2.4, SciPy 1.15.3,
Matplotlib 3.10.1+dfsg1 and OpenCV 4.10.0. No dependencies were installed.
These are the original system-Python results; see the hybrid environment
revalidation below for the current invocation guidance.

Unit tests, self-tests and CLI checks ran from a temporary directory outside the
repository. `PYTHONDONTWRITEBYTECODE=1`/`-B`, `MPLBACKEND=Agg`, and temporary
`MPLCONFIGDIR`/`TMPDIR` paths prevented repository caches and result artifacts.
A temporary `sitecustomize` import guard rejected real `picamera2`, `libcamera`
and `picamera` imports. No camera initialization or hardware tests were run.
Existing unrelated repository tests were not executed; no existing application
source was changed. Test logs remain in the temporary audit directory
`/tmp/rpi-calibration-integration-aai4np74/` (not a durable repository artifact).

AWB coverage includes optimization budgets/refresh/final rechecks, float32 gain
readback, synthetic measurements, CLI defaults/aliases, statistics, headless
plots, lossless ROI images, serialization and failure/interruption paths.
Focus self-tests include synthetic three-stage autofocus, optional hysteresis,
ROI lookup/validation/mapping, manual/JSON switching, rectangle colors and
reporting. Passing these checks does not validate physical camera operation.

## Hybrid environment revalidation (2026-10-29)

Rechecked the working tree and actual application files rather than relying on
the initial report. Branch: `master`; 13 tracked files already modified and
the imported application directories remain untracked. No AGENTS.md found in
the repository or checked ancestor directories. No commit was created.

The integration is complete at the source/application level: both target
directories, all imported modules, tests, fixture and original documentation
are present. All 20 imported files other than the renamed checksum manifest
are byte-identical to staging; all 18 AWB checksum entries pass. All 16 distinct
imported Python files compile in memory. The earlier 17-file syntax count
included a duplicate match, not an additional source file.

The host is intentionally hybrid:

| Environment | Interpreter | NumPy | SciPy | Matplotlib | OpenCV |
| --- | --- | --- | --- | --- | --- |
| `envrun lab314` | `/opt/lab314/bin/python`, 3.14.4 | 2.4.4 | 1.17.1 | 3.10.9 | 4.13.0 |
| `envrun rpi` | `/opt/rpi/bin/python`, 3.13.13 | 2.4.3 | 1.17.1 | 3.10.9 | System Python binding available |

`/usr/local/bin/envrun` selects the interpreter. The interactive shell activates
`lab314`; the camera-side `rpi` environment adds `/usr/lib/python3/dist-packages`
using `aalto-system-dist-packages.pth`. Picamera2 0.3.37 and libcamera bindings
are discoverable there. Direct `lab314` does not find those camera bindings;
this is an environment distinction, not a missing-package conclusion about the
hybrid setup. No packages or environment configuration were changed.

| Offline check | lab314 | rpi |
| --- | --- | --- |
| Existing AWB suite | 83/83 PASS, no skips | 83/83 PASS, no skips |
| Repository integration checks | 6/6 PASS | 6/6 PASS |
| AWB self-test | PASS | PASS via `envrun rpi` |
| Focus self-test | PASS | PASS via `envrun rpi` |
| Four application/tool help commands and AWB version | PASS | Not repeated |

New `tests/rpi_calibration/test_integration.py` checks shared-tool-generated JSON
in both application readers, native and opt-in relative geometry, nearest
invalid-file precedence, explicit-file selection, focus defaults, CLI camera
selection and relative ROI/output/CSV paths. Both camera application constructors
are mocked. Application/tool module imports pass without importing camera
libraries. Run commands are documented in `README-rpi.md`.

Tests ran outside the repository with camera-library imports blocked by a
temporary import guard, bytecode disabled and Matplotlib/TMPDIR under
`/tmp/rpi-lab314-validation-gqpq_9op/`. Logs and the verification snapshot are
there. No hardware operation was attempted. Application source, original tests,
algorithms, ROI handling, CLI/defaults and output formats remain unchanged.
Updated documentation replaces the system-only recommendation with the observed
hybrid arrangement and adds procedures for both sensors. No integration code
defect was found; no refactor or application correction was necessary.

## Remaining hardware acceptance

The detailed next procedures and command templates for **AWB and sharpness on
both IMX477 and IMX708 NoIR** are in [HARDWARE-TESTS-rpi.md](HARDWARE-TESTS-rpi.md).
The notes below are retained as context; automatic focus on IMX708 is a separate
acceptance feature. All camera tests remain pending explicit authorization.

Perform only with separate authorization and retain actual settings/metadata:

Apply the [AWB calibration scope and acceptance principles](README-rpi.md#awb-calibration-scope-and-acceptance-principles)
to every AWB test series. Record available camera model, individual identifier,
filters, optics and illumination alongside the output stem. Preserve gain
measurements per individual/configuration; do not require equal Rgain/Bgain
between units of the same model. The primary acceptance criterion is measured
neutral-ROI gray balance, and repeatability is assessed primarily on the same
camera under the same controlled conditions. No model constants or automatic
gain equalization are introduced.

1. **AWB / IMX708 NoIR:** confirm camera selection and actual stream configuration, manual/JSON
   ROI switching, neutral-reference view, exposure/gain locking and readback.
2. **AWB:** exercise optimization and auto measurement, independent verification,
   cancellation and clean shutdown; confirm numerical outputs, optional plots
   and both native ROI PNGs match their recorded sample/timestamp/gains.
3. **AWB:** compare conservative/fast settling under controlled identical
   illumination, sensor geometry, ROI, exposure and initial gains before making
   performance or calibration-quality claims. Keep conservative as default.
   Evaluate neutral-gray balance, optimization repeatability and the delay
   between ColourGains readback and the corresponding pixel response. Matching
   metadata alone does not establish that the image response has settled.
   The user reports successful gray-card calibration of cameras without IR-cut
   filters, including this IMX708 NoIR. Other colors can be distorted by IR
   sensitivity, and Rgain/Bgain can differ from an IR-filtered camera; those
   differences alone are not calibration failures. Do not change the AWB
   algorithm or introduce camera-specific gain limits on this basis.
4. **Focus / IMX477 microscope:** verify manual/JSON ROI transitions, full/cropped preview, JSON
   immutability and CSV `roi_source`; verify mismatch rejection and explicit
   same-aspect relative mapping with corresponding field of view.
5. **Focus / IMX477 microscope:** measure ROI sharpness while the operator
   adjusts the objective position manually using the micrometer rail on the
   copystand. This system has no focus motor. Record micrometer positions and
   their displacement units alongside sharpness values to support a later
   S(z) curve; keep ROI, illumination and imaging settings consistent.
   The current application does not acquire micrometer displacement, so that
   position record is external. Verify metadata reporting and clean shutdown
   with Escape/Ctrl+C. Do not implement motor control or automatic objective
   movement. F/A/C, LensPosition and motor hysteresis acceptance are not
   applicable to this setup; the application's existing capabilities remain
   unchanged for cameras that support them.

The original package validation documents are historical evidence only. Their
pending hardware checks remain pending after this integration. No Git commit
was created.
