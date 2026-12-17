# Scientific Imaging

Tools for scientific camera capture, calibration, region-of-interest selection,
image analysis, perspective geometry and video workflows.

**Scientific Imaging 1.2.7**

[Changelog](CHANGELOG.md) · [Installation and updates](docs/installation/SCIENTIFIC_IMAGING_APPS.md)

## Applications and platforms

The release catalog contains 81 commands. Raspberry Pi OS selects 76 plus the optional native preview. Ubuntu selects 67 and Windows selects 63. [Versions and changes](docs/installation/APPLICATION_VERSIONS.md) · [Pre-release verification and scientific contracts](docs/testing/PRE_RELEASE.md)

- [USB camera suite](apps/capture/usb/README.md): still capture, timelapse,
  VRECORDER Full and Light Edition, playback and shared camera/scheduling tools.
- Raspberry Pi CSI applications in `apps/capture/rpi/`: still capture, preview,
  timelapse and VRECORDER Full/LE using Picamera2 and libcamera.
- [Cam-imgcheck](docs/cam-imgcheck/README.md): camera exposure and still-image
  brightness checks. Its application-specific source tree remains bundled under
  `apps/capture/rpi/cam-imgcheck/`; the [platform matrix](docs/installation/PLATFORM_MATRIX.md) records the IMX708 focus and display/still comparisons.
- Calibration, image/video analysis, ROI editing/extraction and perspective tools
  under `apps/calibration/`, `apps/analysis/`, `apps/roi/` and `apps/geometry/`.
- Media utilities under `apps/media/`. Empty layout placeholders do not imply
  additional implemented applications.

Raspberry Pi OS Trixie ARM64 and Ubuntu use the shell installer. Windows x64 uses the PowerShell installer with the existing Scientific Python environment. The platform matrix distinguishes installer selection from measured hardware behavior. [Platform matrix](docs/installation/PLATFORM_MATRIX.md) · [Windows installation](docs/installation/WINDOWS_INSTALLATION.md) · [Physical pilot](docs/testing/MULTIPLATFORM_PILOT.md)

## Documentation

- [Scientific Imaging 1.2.7 User Guide (PDF)](docs/manuals/Scientific_Imaging_1.2.7_User_Guide.pdf)
- [Scientific Imaging 1.2.7 Color Calibration Guide (PDF)](docs/manuals/Scientific_Imaging_1.2.7_Color_Calibration_Guide.pdf)

Standard installations include both PDFs for offline use. Open them from the
Scientific Imaging desktop shortcuts or run `spi-docs manual`, `spi-docs color`
or `spi-docs --help`. On Windows use the managed `spi-docs.ps1` wrapper. SSH and
headless sessions display the local document path. The default PDF viewer opens
the guides on desktops.

## Installation and requirements

Start from the root of a reviewed local checkout or extracted source release.
On Raspberry Pi OS Trixie, open the installer as an ordinary user to browse
the available applications and preview the standard installation.
On Ubuntu, supply the verified existing Scientific Python root as
`--science-root /absolute/science-root` when running under sudo.

```sh
cd scientific-imaging
./install.sh
```

For unattended setup, use the same reviewed source and run the plan first.

```sh
./install.sh --all --plan
sudo ./install.sh --all
./diagnose.sh --all
```

Run `sudo ./update.sh` from the new source checkout to update the installed
selection, or `sudo ./remove.sh` to review and remove managed applications.
Run `./diagnose.sh` to choose which installed applications to check. Each
menu offers application status and selection by category or command.
Write operations on a system target prompt for an elevated invocation before
preparing payloads. Normal launcher and documentation use requires ordinary
user privileges.

The Pi uses `/opt/lab314` for general applications and `/opt/rpi` for CSI
applications. Ubuntu uses an existing Scientific Python `science` environment.
The application installer checks prerequisites and manages files under
`/opt/sci`. Provision the existing Python environments separately. Selecting native Pi preview also provisions its missing OS build packages.
[Installation, repair and lifecycle guide](docs/installation/SCIENTIFIC_IMAGING_APPS.md)

USB Full builds its two native helpers against the selected Ubuntu Science SDK.
On Pi, select `--all --with-cam-preview` or `--app cam-preview` to build the optional native preview on the device. The standard selection includes the Python CSI preview.
See the [native preview installation and usage guide](docs/installation/NATIVE_PREVIEW.md),
[native build requirements](docs/installation/TRIXIE_BUILD_DEPENDENCIES.md),
[external tools](docs/dependency-audit/EXTERNAL_TOOLS.md) and the
[Full recorder ext4 requirement](docs/architecture/VRECORDER_STORAGE_FILESYSTEM_RPI_LINUX.md).

Shared Python helpers resolve relative to the source/payload rather than the
current working directory. Source commands can be invoked with their selected
Python interpreter and absolute script path; keep the repository layout intact.
Do not set a permanent global `PYTHONPATH` to a personal checkout.

On Raspberry Pi OS, run `bash scripts/install/05-desktop.sh` as your desktop
user to add the Scientific Imaging and two PDF shortcuts to your XDG desktop.
The Scientific Imaging shortcut opens a terminal in an experiment directory.
[Desktop and experiment workflow](docs/installation/SCIENTIFIC_IMAGING_APPS.md#optional-raspberry-pi-desktop-shortcuts)

## Usage, testing and limitations

Run `spi` to browse the installed applications, choose a working directory
and launch a command with optional arguments. On Windows open the installed
`spi.ps1` without arguments. Direct application commands are also available.

Camera commands use normal output for settings, controls, results, warnings
and errors. Use `--verbose` for configuration and timings or `--debug` for
backend diagnostics where supported. The [Cam-imgcheck guide](docs/cam-imgcheck/README.md)
covers its independent camera histogram and focus graph controls.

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
The `sres` and `superres` float normalization is tested with NumPy 2.
For long camera measurements, use the [resource logger and lifecycle procedures](docs/testing/RESOURCE_MONITORING.md)
and the [portable camera metadata specification](docs/architecture/CAMERA_IMAGE_METADATA.md).

## Citing a version

Record the exact Git commit (`git rev-parse HEAD`) or the versioned source archive
and its SHA-256. For installed applications also record the payload identifiers
printed by diagnostics, and the application version where the command exposes
one. Record local modifications separately. This lets readers identify the
source, interpreter choice and installed payload used in an experiment.

## License and attribution

Preserve Kim Miikki, Alp Karakoc and all other existing author/copyright notices.
See [third-party notices and license scope](THIRD_PARTY_NOTICES.md).
Original Scientific Imaging code authored by Kim Miikki uses the [MIT license](LICENSE).
Existing third-party/per-file licenses retain their own scope; this does not
relicense independently copyrighted code or the historical camera project.
