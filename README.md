# Scientific Imaging

Tools for scientific camera capture, calibration, region-of-interest selection,
image analysis, perspective geometry and video workflows.

## Applications and platforms

- [USB camera suite](apps/capture/usb/README.md): still capture, timelapse,
  VRECORDER Full and Light Edition, playback and shared camera/scheduling tools.
- Raspberry Pi CSI applications in `apps/capture/rpi/`: still capture, preview,
  timelapse and VRECORDER Full/LE using Picamera2 and libcamera.
- [Cam-imgcheck](docs/cam-imgcheck/README.md): camera exposure and still-image
  brightness checks. Its application-specific source tree remains bundled under
  `apps/capture/rpi/cam-imgcheck/`; hardware WYSIWYG acceptance remains pending.
- Calibration, image/video analysis, ROI editing/extraction and perspective tools
  under `apps/calibration/`, `apps/analysis/`, `apps/roi/` and `apps/geometry/`.
- Media utilities under `apps/media/`. Empty layout placeholders do not imply
  additional implemented applications.

The [application catalogue](docs/installation/SCIENTIFIC_IMAGING_APP_CATALOG.md)
identifies the 46 Python installation commands and optional native preview.
Ubuntu and Raspberry Pi OS Trixie have application installation support.
Windows LE uses the USB source tree and DirectShow/Win32 paths; the Linux
installer is not a Windows installer. Catalog membership does not establish
hardware acceptance for every camera, mode or application.

## Installation and requirements

Use the [application installation guide](docs/installation/SCIENTIFIC_IMAGING_APPS.md)
from a checkout or extracted source package:

```sh
cd scientific-imaging/scripts/install
/usr/bin/python3 -IB sci_apps.py list
```

Select applications with repeated `--app` arguments and inspect `--plan` first.
The existing lifecycle installs, diagnoses, updates and removes owned files under
`/opt/sci`. It does not install OS packages or Python environments. Ubuntu uses
an existing Scientific Python `science` environment; Raspberry Pi uses
`/opt/lab314` for general applications and `/opt/rpi` for CSI applications.

USB Full builds its two native helpers against the selected Ubuntu Science SDK.
Optional C++ `cam-preview` uses the included Meson/Ninja project; its bounded
Pi 5/libcamera 0.8/IMX477 acceptance does not qualify other camera stacks.
See [native build requirements](docs/installation/TRIXIE_BUILD_DEPENDENCIES.md),
[external tools](docs/dependency-audit/EXTERNAL_TOOLS.md) and the
[Full recorder ext4 requirement](docs/architecture/VRECORDER_STORAGE_FILESYSTEM_RPI_LINUX.md).

Shared Python helpers resolve relative to the source/payload rather than the
current working directory. Source commands can be invoked with their selected
Python interpreter and absolute script path; keep the repository layout intact.
Do not set a permanent global `PYTHONPATH` to a personal checkout.

## Usage, testing and limitations

The [VRECORDER variants](docs/architecture/VRECORDER_LIGHT_EDITIONS.md) guide
compares capture backends, controls, preview, ROI and timestamp/integrity coverage.
Use the [Linux LE](docs/testing/LINUX_LE_HARDWARE_SMOKE_TEST.md) or
[Windows LE](docs/testing/WINDOWS_LE_HARDWARE_SMOKE_TEST.md) procedure for bounded
host-camera validation. LE requires no project-specific C build.

Camera-free USB regressions run from the suite directory in an environment with
its dependencies and matching FFmpeg tools/SDK:

```sh
cd scientific-imaging/apps/capture/usb
python3 -B -m pytest -q -p no:cacheprovider tests
```

Individual RPi tests are under `tests/`; they distinguish synthetic cases from
platform dependencies. Automated tests do not replace physical camera, GUI,
long-duration or power-loss acceptance. The experimental storage backend has
additional exact FFmpeg ABI and Linux/ext4 requirements; it remains opt-in.
The image-analysis `sres`/`superres` float-normalization path currently uses
`ndarray.ptp()`, which is unavailable in NumPy 2; use compatible input/dependency
conditions until that separately scoped compatibility issue is corrected.

## License and attribution

Preserve Kim Miikki, Alp Karakoc and all other existing author/copyright notices.
See [third-party notices and license scope](THIRD_PARTY_NOTICES.md).
Original Scientific Imaging code authored by Kim Miikki uses the [MIT license](LICENSE).
Existing third-party/per-file licenses retain their own scope; this does not
relicense independently copyrighted code or the historical camera project.
