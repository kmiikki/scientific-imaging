# Raspberry Pi calibration applications

The standalone Picamera2 calibration applications are:

- **Optimal AWB v0.4.4:** [usage](awb/README-rpi.md),
  [upstream validation history](awb/README-rpi.md).
- **ROI Sharpness 1.5.1:** [usage and hardware acceptance checklist](focus/roi-sharpness-picamera2-v1.5-README.md).

Use these applications independently of the USB calibration tools. Their ROI
implementations remain application-local; neither uses the repository's
`roi_common.py`. No shared camera backend is required.

## Python and dependencies

This Pi uses a hybrid Python setup. Activate `/opt/rpi` with
`conda activate /opt/rpi` for camera programs. `/opt/rpi/bin/python`
selects the hardware Python (3.13.13), whose
`aalto-system-dist-packages.pth` adds `/usr/lib/python3/dist-packages` for
Picamera2/libcamera and OpenCV. The interactive shell activates `lab314`.
Camera-library availability in `rpi` does not imply availability in `lab314`.
The `/opt/lab314` environment remains for analysis. No environment changes or
package installations are needed for the verified offline paths.

| Dependency | AWB | ROI Sharpness |
| --- | --- | --- |
| NumPy, OpenCV | Required | Required |
| SciPy | Required | Not required |
| Picamera2, libcamera Python bindings | Camera operation | Camera operation |
| Matplotlib | Plot generation | Not required |
| Tkinter | Optional screen-size detection | Not required |

The imported packages do not declare minimum dependency versions. The observed
system camera packages are Picamera2 0.3.37, libcamera 0.7.2 and OpenCV 4.10.0;
system Python is 3.13.5. Offline checks do not certify camera compatibility.
OpenCV GUI support and a desktop display are needed for interactive operation.

## Invocation and working directory

From the repository root, these commands do not access the camera:

```bash
/opt/rpi/bin/python apps/calibration/awb/awbgains-rpi.py --help
/opt/rpi/bin/python apps/calibration/awb/awbgains-rpi.py --version
/opt/rpi/bin/python apps/calibration/awb/awbgains-rpi.py --self-test
/opt/rpi/bin/python apps/calibration/focus/roi-sharpness-rpi.py --help
/opt/rpi/bin/python apps/calibration/focus/roi-sharpness-rpi.py --version
/opt/rpi/bin/python apps/calibration/focus/roi-sharpness-rpi.py --self-test
```

Without `--help`, `--version`, or `--self-test`, the main programs
open the selected camera. Camera operation requires a separate hardware check.
Follow the application usage documents when that check is authorized. With
`/opt/scientific-imaging` on PATH in the activated environment, the installed
commands are `awbgains-rpi.py` and `roi-sharpness-rpi.py`. ROI Sharpness 1.5 accepts ROI JSON or normalized manual coordinates. Use the
converter for legacy INI files.

Neither program changes the operator's working directory. Automatic `roi.json`
lookup starts at the **current working directory**, then its parent and
grandparent, not at the script directory. The nearest file wins even when invalid.
`--roi-file` selects a file explicitly. JSON input is read-only; manual ROI is
active initially. Resolution changes require explicit `--roi-relative` and the
same source/target aspect ratio. Convert old ROI files with `roi-ini2json.py`.

AWB's `--output` defaults to the current directory. Focus writes per-frame CSV
only when `--csv` is supplied; relative output paths are relative to the working
directory. Use a separate results directory for measurements.

## AWB calibration scope and acceptance principles

AWB calibration belongs to an individual camera and its imaging configuration.
The user has measured different Rgain/Bgain values across units of the same
model, both with and without filters. Such unit-to-unit variation is expected;
equal gains across cameras are not an acceptance criterion.

The primary success criterion is the realized gray balance of a neutral ROI.
Assess repeatability primarily using the same camera under the same controlled
conditions, including illumination, filters, optics, exposure, gain and ROI.
Keep Rgain/Bgain measurements associated with their individual camera and
configuration. Do not introduce model-specific constants or automatically
normalize gains across camera units. These principles do not change the current
AWB optimization algorithm, CLI defaults or measurement/output behavior.

When available, record the camera model, individual camera identifier, filters
(including their presence or absence), optics and illumination with each
measurement series. Do not treat a camera index alone as a persistent individual
identifier. Keep unavailable information explicitly unknown. Record any context
not captured by the current application in accompanying session notes, linked
to the output stem; no new output schema or automatic identification is implied.

## Offline validation

AWB includes 83 unittest cases in five files, plus its built-in self-test.
Keep `tests_data/` next to those files: one regression test locates its fixture
relative to `test_v04.py`. Focus includes its offline checks in `--self-test`.
These checks use synthetic data and fake cameras; they do not need hardware.

From the repository root:

```bash
PYTHONDONTWRITEBYTECODE=1 MPLBACKEND=Agg /opt/lab314/bin/python -B -m unittest discover \
  -s apps/calibration/awb -p 'test*.py' -v
```

The additional repository integration checks can be run with:

```bash
PYTHONDONTWRITEBYTECODE=1 MPLBACKEND=Agg /opt/lab314/bin/python -B -m unittest discover \
  -s tests/rpi_calibration -v
```

Replace the interpreter with `/opt/rpi/bin/python` to check the camera-side
hybrid environment without opening cameras. The integration tests mock both
application constructors and verify ROI files produced by the existing shared
tool, CLI camera selection, focus defaults and relative paths.

To keep Matplotlib caches and temporary files outside the repository, set
`MPLCONFIGDIR` and `TMPDIR` to a temporary directory. Numerical output, image,
plotting and failure-path tests use temporary directories.

## Import provenance

The original packages are retained under `.import-staging/awb-v0.4.2/` and
`.import-staging/roi-v1.4/`. All imported Python files and AWB regression data are
byte-identical to those sources.

AWB's README and validation history were renamed to `README-rpi.md` and
`VALIDATION-rpi.md`; their contents were preserved. `SHA256SUMS-rpi` preserves
the source hashes with only those two manifest paths adjusted. It can be checked
with `sha256sum -c SHA256SUMS-rpi` from `apps/calibration/awb/`.
Focus's original filenames and documentation were preserved.

The original validation documents describe earlier environments, not acceptance
on this Pi. The integration results are recorded in
[VALIDATION-rpi-integration.md](HARDWARE-TESTS-rpi.md).

The pending, separately authorized camera procedures for both sensors are in
[HARDWARE-TESTS-rpi.md](HARDWARE-TESTS-rpi.md).
