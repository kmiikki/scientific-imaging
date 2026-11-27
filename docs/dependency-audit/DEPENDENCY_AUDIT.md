# Scientific Imaging dependency audit

Historical environment assessment. External rpi-camera entries below document the original audit. The current SPi installer uses the [platform matrix](../installation/PLATFORM_MATRIX.md).

**12 November 2026.** The active desktop applications fit the supplied scientific Python package list. The gaps that affect current workflows are native: graphical OpenCV, FFmpeg with the right capture and codec features, MKVToolNix for retiming, and OS camera services. Three additional Python distributions extend coverage to the legacy tools: Shapely, ExifRead and imageio-ffmpeg.

## Evidence and coverage

This dependency reference records an earlier source inspection. Its matrices
include historical/optional development sources as well as active applications;
line numbers and observed package versions are reference evidence, not a lockfile
or a claim of platform acceptance. Use the current application catalogue and
installer requirements for the supported release scope.

The scan included relative imports, aliases, imports inside functions and exception handlers, literal and loop-driven dynamic imports, module probes, source-file loaders and the explicitly selected ImageIO plugin. Source review followed executable discovery, argv builders, shell strings, embedded PowerShell/C#, native library loads, build scripts, Meson options, tests, examples and environment declarations. ZIP members use `archive!member` notation. Git metadata, caches, generated recordings and private generated evidence are outside the application inventory. The two present ignored Full-recorder ELF helpers were inspected for their actual runtime linkage.

The two CSVs support different lookups. [Usage](DEPENDENCY_USAGE.csv) records source path, line, module expression, import mechanism and enclosing function or guard, including files with zero imports. [Matrix](DEPENDENCY_MATRIX.csv) groups those records by dependency, adds installer declarations and external providers, and gives platform/build evidence. A function-local import may be mandatory when that function runs. `try` describes syntax, not a guarantee of graceful fallback. Source references identify users of a dependency, not a claim that every code path runs on every platform.

## Python dependencies by workflow

| Workflow | Required packages or conditional features | Source evidence |
|---|---|---|
| Still capture, USB preview, time lapse and ROI | NumPy and OpenCV for pixels, device access, transformations and HighGUI. Pillow encodes stills and metadata. Tk can provide screen dimensions. | `apps/capture/usb/requirements.txt`, `apps/capture/usb/camera_shared/camera_session.py:15`, `apps/roi/editor/roi-camera-usb.py:780`, `apps/roi/editor/roi-select.py:989` |
| Image analysis and maps | NumPy, pandas and OpenCV. Image profiling also imports Matplotlib. The super-resolution algorithms use NumPy FFT. | `apps/analysis/image/build_maps.py:80`, `imgprof.py:31` in the same directory, `apps/analysis/image/superres.py` |
| Calibration, perspective and video analysis | SciPy optimization/statistics and grid peak detection. Matplotlib is needed by plotting workflows, including a deferred import for video timing. The current perspective implementation uses OpenCV and NumPy geometry. | `apps/calibration/awb/awb_optimizer.py:10`, `awb_analysis.py:5`, `apps/geometry/perspective/perspective_core.py:100`, `apps/analysis/video/video-timing.py:330` |
| Legacy analysis | scikit-learn (`sklearn`) for regression and related analysis, seaborn and statsmodels for AWB statistics, ImageIO for image/legacy video I/O. All four are in the supplied baseline. | `https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/python/aspectrum.py`, `fiberangle.py`, `rgbxy-peaks.py`, `awbgains-normality.py`, `cadrop.py`, `vid2pic.py` |
| Legacy perspective | **Shapely** is imported at startup. `Polygon(posList)` computes polygon geometry. Its binary distribution brings GEOS. The current perspective tools have no Shapely import. | `https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/python/ptransform.py:17,140` |
| Legacy time-lapse video | **ExifRead** is imported at startup and reads image tags with `process_file`. CR2 conversion also invokes darktable through a POSIX shell loop. | `https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/python/gtlvideo.py:5,178,1321` |
| Legacy video-to-images | **imageio-ffmpeg** supplies the backend selected by `imageio.get_reader(file.name,"ffmpeg")`. The current video-to-images application discovers external executables directly. | `https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/python/vid2pic.py:52`, `apps/media/video-to-images/vid2pic.py:58` |
| Legacy interactive ROI | **PySimpleGUI** is mandatory to open the legacy input dialog. The rest of the workflow uses OpenCV and local `rpi.roi`. Offer a legacy GUI option. Conda-forge supplies the 4.60.5 Tk implementation. | `https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/python/roi-picture.py:9,40,46` |
| Camera hardware on Pi | Picamera2, libcamera Python bindings and the Pi camera pipeline for modern acquisition. The Pi LE recorder specifically imports PyAV (`av`). Legacy capture uses the original `picamera`; `tlpicam.py` imports `RPi.GPIO`. Cron capture uses `CronTab(user=...)` from `python-crontab`. The vendored V4L2 test uses `videodev2`. | `shared/usb-tools/camera_tests_10/camera_rpi.py`, `apps/calibration/exposure/autoexp-rpi.py`, `apps/capture/rpi/vrecorder-le-rpi.py:269`, `https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/python/tlpicam.py:13,16`, `tlcron.py:30`, `tlcronmin.py`, `platform/raspberry-pi/cam-preview/rpicam-apps/utils/test.py:22` |

## Standard library, project modules and tests

- `ctypes`, `ctypes.wintypes`, `subprocess`, `importlib`, `sqlite3`, `unittest.mock` and `tkinter` are standard library modules. Tk needs the native Tcl/Tk runtime. The candidate CPython resolves `tk`. Testing on Windows differs for Unix-only `fcntl`, `pty`, `tty` and `termios`; `msvcrt` is Windows-specific. Some imports occur inside platform branches, others belong to explicitly platform-bound tests or programs.
- `camera_shared`, `capture_common`, `tlcam`, `vrecorder`, `tools.windows_le_smoke`, `rpi.inputs2`, `rpi.roi`, `roi_common`, `camera_usb_windows`, `perspective_core` and the AWB helpers resolve within the project or its staged layout. For example, `roi-camera-rpi.py:97` loads shared code by path, and `scripts/install-rpi-python.sh` assembles a source-relative layout. Desktop ROI tools need the appropriate shared helper directory on the launcher's Python search path. `apps/roi/editor/roi-select-ar.py:49` imports `roi_common`; a copy lives in `shared/usb-tools/camera_tests_10/`.
- `tests/test_preview_rotation.py:10` expects adjacent application scripts and later imports `test_camera_usb`, which has no matching source in this checkout. Its import or collection failure is a test-layout issue. The perspective fixture creates a temporary `baseline.py` from the archived project script. Neither calls for a registry package.
- The USB requirements file specifies NumPy ≥1.24, `opencv-python` ≥4.8 and Pillow ≥10. With conda-forge, satisfy the `cv2` import from the graphical `opencv` family. A second pip OpenCV wheel could replace the same import and load a different GUI/NumPy ABI.
- Most offline tests use `unittest`. The new storage tests and fixtures require **pytest**. `platform/linux/environment.yaml` and `environment-full.yaml` are Python **3.11 super-resolution test** environments. Only the full specification selects pyFFTW and pytest-benchmark. The archived test pack declares pytest and a setuptools build backend. Hardware diagnostics named `test-*.py` in camera characterization are runnable camera probes. See the source-scope column.
- The installers also carry general-purpose scientific packages with no direct repository import, such as xarray, netCDF4, PyArrow, Numba and pyserial. Their absence from application imports supplies no reason to drop them from a general scientific environment. The full version review is in [Installer recommendations](../installation/SCIENTIFIC_IMAGING_APPS.md).

## Compatibility findings

**Python 3.14 and binary availability.** Micromamba 2.10.0 produced complete CPU-Arrow, regular-CPython 3.14.10 dry-run plans for both x86-64 subdirectories. The Linux package filenames were identical with glibc virtual versions 2.39 and 2.43. The complete candidate includes Spyder 6.1.8, a graphical OpenCV 4.13.0 build, FFmpeg 8.1.2 with x264, Shapely 2.2.0, ExifRead 3.5.1 and imageio-ffmpeg 0.8.0. The matrix records versions, build strings and subdirectories for individual packages. Build strings for ABI-compatible bindings can omit `py314`; the solver included their Python constraints and native dependencies. Python-independent `noarch` packages can still depend on an OS virtual package.

**NumPy 2.x.** Float image input whose maximum exceeds the normalization threshold calls removed `ndarray.ptp()` in `apps/analysis/image/sres.py:51` and `superres.py:71`. Both extracted function bodies reproduced an `AttributeError` with an existing NumPy 2.5.1 interpreter on a float32 array containing 0 and 2. The uint8/uint16 branches return earlier. Legacy `pitch.py:416–417` also uses the removed aliases `np.int` and `np.float`. These paths require separate source work before claiming full NumPy 2.x coverage. The release-candidate solve selected NumPy 2.5.4, with Numba 0.68.1 constraining it below 2.6. Keep the solver's NumPy/Numba/llvmlite combination. [NumPy migration guide](https://numpy.org/doc/2.0/numpy_2_0_migration_guide.html)

**GUI and video.** Preview, ROI dragging, windows and keyboard input depend on a working HighGUI backend and display session. Spyder 6.1.8 brings Qt 5/PyQt5 and WebEngine, whereas the selected OpenCV variant uses Qt 6. A successful solve or import does not exercise native event loops, platform plugins or video-device negotiation. Test previews both from a shell and from a Spyder kernel with Matplotlib active. On Ubuntu exercise X11 and the desktop's Wayland/XWayland path. OpenCV 5.0.0 is available and the project records an earlier Linux hardware test with it. The 4.13.x line is the conservative cross-platform release candidate pending side-by-side functional validation. [Qt platform dependencies](https://doc.qt.io/qt-6/linux-requirements.html)

**Hardware boundaries.** No imported Windows COM wrapper is required by the applications. FFmpeg DirectShow, Windows PnP, PowerShell-generated C# and Win32 calls supply those interfaces. V4L2 discovery and udev are Linux-specific. Native Full-recorder helpers and the experimental Linux/ext4 storage profile have additional ABI requirements. Pi-specific Python packages and native stages belong in the camera image. [External tools and native libraries](EXTERNAL_TOOLS.md)

**Limits of verification.** The audit read source, installer ZIPs, upstream package metadata and the exact Windows OpenCL package. It exercised the Linux micromamba executable, generated shell hooks, ran metadata-only solves and reproduced the NumPy issue in isolation. No installer, target Spyder process, target IPython kernel, GUI or camera acceptance run was executed. The repository's previous hardware reports describe their own earlier builds.


## Current source-release scope

The application installer and active source tree are described in
[installation](../installation/SCIENTIFIC_IMAGING_APPS.md). Historical legacy,
standalone RAM-drive utilities and private acceptance records are outside the
proposed source release. Historical matrix rows mentioning them describe the
earlier audit scope, not required runtime files or a second environment installer.
The current application-specific source bundles, Full CSI, native preview and
matched-SDK Ubuntu USB Full packaging must be included in runtime checks.
Library presence or an environment solve does not establish camera acceptance.
