# Scientific Imaging application installer v1.0

Use a local checkout or an extracted source ZIP. Git metadata is not required.
The supported installer hosts are Ubuntu and Raspberry Pi OS Trixie. Verify the
source package's origin before using sudo.

The included `install_sci_apps.sh`, `verify_sci_apps.sh`, payload engine and
shebang tool retain the existing rpi-images installation architecture: SHA-256
manifests, ownership checks and permissions policy. No second checkout is needed.
The controller recognizes an existing Ubuntu Science environment and distinguishes
bundled local modules from external dependencies. It does not run APT, pip or
Conda, alter the source checkout or environments, or change Bash activation.

## Paths and execution

| Component | Command / location | Interpreter / implementation |
|---|---|---|
| General application, Ubuntu | `/opt/sci/bin/<application>` | existing Science installation's `envs/science/bin/python3` |
| General application, Pi | `/opt/sci/bin/<application>` | `/opt/lab314/bin/python3` |
| Pi camera application | `/opt/sci/bin-rpi/<application>` | `/opt/rpi/bin/python3` |
| Optional C++ preview | `/opt/sci/bin-rpi/cam-preview` | ELF built on the target using Meson/Ninja |
| Application files | `/opt/sci/lib/<name>-<version>/` | original internal module layout |
| Installer records | `/opt/sci/lib/.sci-apps-v1/` | ownership manifests, lock and latest preview failure |

A Python command is a relative symlink to the installed original entrypoint with
a fixed shebang. No application wrappers are created. Shared helper lookup is
relative to the resolved script path, so symlinks and a different working
directory preserve the apps/shared layout. No global `PYTHONPATH` is required.
Cam-imgcheck keeps its application-specific launcher and source versions.
RPi Full uses `apps/capture/rpi/vrecorder-full-rpi.py` and its existing backend.
Camera and general Python environments remain separate interpreters.

Normal installation is root-owned: directories, entrypoint and USB Full's two
native helpers are 0755; other payload files are 0644. Trusted-parent, symlink and
source/target-overlap checks remain enforced. Target parents must not be writable
by other users. Tests in a user-owned isolated target run as that user, without
sudo. Run applications as a regular user; sudo can create root-owned caches.

PATH uses `sci-path.sh`. A Pi base installation can supply `/opt/sci/bin` and
`/opt/sci/bin-rpi`. This application installer does not edit startup files.
Where necessary, an administrator can use the included fragment with the host's
existing shell/PATH policy. From `scripts/install/`, `. ./sci-path.sh` enables the
paths for the current session. Diagnostics report missing or shadowed commands.

## Raspberry Pi

```sh
cd scientific-imaging/scripts/install
/usr/bin/python3 -IB sci_apps.py list
bash 01-install.sh --app vrecorder-full-rpi.py --app cam-preview --plan
sudo bash 01-install.sh --app vrecorder-full-rpi.py --app cam-preview
bash 02-diagnose.sh --app vrecorder-full-rpi.py --app cam-preview
sudo bash 03-update.sh --app vrecorder-full-rpi.py --app cam-preview
```

`cam-preview` is optional and must be selected explicitly. Its build failure does
not prevent processing other selected applications. Camera dependencies are
checked with `/opt/rpi`; general dependencies with `/opt/lab314`. Full additionally
needs PyAV and existing FFmpeg/FFprobe tools. The installer does not install them.

## Ubuntu

General applications use the existing Scientific Python **science** environment.
Its root is selected with `--science-root`, `MAMBA_ROOT_PREFIX`, or an unambiguous
existing `~/.local/state/scientific-python/installations.json` registry entry.
For sudo installation, pass the root verified from the existing installation
explicitly: root's HOME is not the invoking user's configuration.

```sh
cd scientific-imaging/scripts/install
# Set SCI_ROOT to the verified root of your existing Scientific Python installation.
SCI_ROOT=/path/to/existing/scientific-python
bash 01-install.sh --app video-timing.py --science-root "$SCI_ROOT" --plan
sudo bash 01-install.sh --app video-timing.py --science-root "$SCI_ROOT"
bash 02-diagnose.sh --app video-timing.py
sudo bash 03-update.sh --app video-timing.py --science-root "$SCI_ROOT"
```

Replace the example path before running the commands. Pi applications are not
installed on Ubuntu, and `/opt/rpi` is not assumed there.

## Updates, removal and results

Repeat `--app NAME` for each [selected application](SCIENTIFIC_IMAGING_APP_CATALOG.md).
Identical content yields `KEEP`; changed content is updated with `03-update.sh`.
The Python payload version hashes source content and interpreter path; it does
not replace the application's own version number. Existing application settings
lookup and output paths are retained; user data is not migrated.

```sh
sudo bash 04-remove.sh --app video-timing.py --plan
sudo bash 04-remove.sh --app video-timing.py
```

Removal verifies ownership and checksums and removes only that installer's
command, payload version and manifest. Other files, settings, research data and
Python environments remain. Changed or foreign payloads are rejected. A separately
installed Cam-imgcheck pilot can be diagnosed and preserved, but is not silently
adopted or removed; maintain it using its own original installation manifest.

Each component has a PASS/FAIL result, followed by a run summary:

| Result | Exit code | Meaning |
|---|---|---|
| SUCCESS | 0 | Every selected component succeeded |
| PARTIAL | 2 | Some components succeeded and others failed |
| FAILED | 1 | All selected components failed or a prerequisite prevented the run |

Invalid arguments can also produce argparse exit code 2 without a component
summary. `--plan` does not build or publish applications. Diagnostics do not
change the installation; Python imports run with bytecode writing disabled.

The existing payload engine restores the prior payload after a handled update
exception. This is not a power-loss recovery guarantee. C++ is built before
changing the current command; the new ELF, fork libraries and loader are checked
before atomically replacing the command symlink. Build/publication failure keeps
the old command. The latest preview failure is recorded in
`lib/.sci-apps-v1/cam-preview-last-error.json` and remains visible to diagnostics
even when the old binary is still usable.

## Building optional C++ preview

The controller uses `platform/raspberry-pi/cam-preview/rpicam-apps` and its existing
Meson/Ninja project. No separate C++ installer, wrapper or build system is needed.
The selected features enable DRM/EGL and disable Qt/libav/OpenCV/TFLite/Hailo;
IMX500 is false. `-Wno-error=deprecated-declarations` allows only deprecation
warnings; other `werror=true` checks remain.

The Meson `cam-preview` target is `install:false`. The installer copies the ELF,
its own librpicam_app and matching preview/postproc plugins into
`/opt/sci/lib/cam-preview-<version>/`. Meson prefix/libdir and rpath point to that
same version. It does not run `meson install` or replace other rpicam programs or
system libraries. Builds use at most two jobs and no network downloads.
Temporary builds use `/dev/shm`, requiring 512 MiB free and MemAvailable of at
least 2 GiB. The intended host is an 8 GiB Pi 5; these are capacity prerequisites,
not an exact compiler-memory bound.

A bounded prior Pi test built against libcamera 0.8 and displayed actual IMX477
images in X11/EGL. Compatibility fixes cover a missing Span header, named enum
values and `transformFromRotation`'s optional return value, preserving the
existing Meson structure and behavior. Other libcamera versions are not qualified
by that test.

An older independently installed `/usr/local/bin/cam-preview` may shadow the new
command or need an unavailable ABI. Use `/opt/sci/bin-rpi/cam-preview` explicitly
in that case. Diagnostics warn about shadowing; the installer does not alter a
foreign binary or PATH order. Removal/renaming belongs to the administrator.
See [Trixie development requirements](TRIXIE_BUILD_DEPENDENCIES.md); this installer
checks them without installing packages.

## Ubuntu USB Full native helpers

```sh
sudo bash 01-install.sh --app vrecorder-usb.py --science-root "$SCI_ROOT"
bash 02-diagnose.sh --app vrecorder-usb.py
sudo bash 03-update.sh --app vrecorder-usb.py --science-root "$SCI_ROOT"
```

`apps/capture/usb/vrecorder/native/build.sh` builds `packet_bridge` and `ffv1_crc`
in the temporary payload. SDK selection uses the chosen Science environment's
`lib/pkgconfig` and `share/pkgconfig`; pkg-config's libdir must resolve to that
same environment. Foreign `PKG_CONFIG_PATH` and sysroot settings are not used.
Missing SDK files produce an explicit failure without package installation.

Helpers remain under the payload's original `apps/capture/usb/vrecorder/native/`
layout. The profile's optional `native_executables` list grants 0755 only to those
files. SHA-256 validation, diagnostics, updates and ownership-based removal cover
them. Loader/startup checks require FFmpeg libraries from the same environment.
Local development ELFs are not part of the source distribution.

Activate the normal `science` environment before running Full. The shebang
selects Python; PATH still selects FFmpeg/FFprobe. Prior Ubuntu packaging and a
camera-free synthetic recording passed; this is not physical USB-camera
acceptance or qualification of Raspberry Pi USB Full packaging. `--plan` checks
SDK prerequisites without compiling; install/update use the existing recipe.

## Recorder storage and acceptance limits

The initial RPi Full persistent recording target must be **ext4**. Finalization
publishes metadata using hard links; exFAT lacks them and links cannot cross
filesystems. Temporary and published files must be on the same filesystem in the
existing recording directory. Check `findmnt -T PATH`; see the
[full explanation and bounded acceptance](../architecture/VRECORDER_STORAGE_FILESYSTEM_RPI_LINUX.md).
This is a Full recording requirement, not an ext4 requirement for every program.
Installation targets must support the installer's POSIX permissions and links.
Small test videos/build artifacts may use RAM storage when capacity permits;
production Full recordings are not written directly to exFAT.

The prior installer acceptance covered selected lifecycle paths, a short IMX477
recording, native preview and synthetic Ubuntu Full. It did not exercise every
catalog entry, all sensors/ABIs, long recordings, power loss or a clean fleet
installation. Use the application-specific test procedures for those checks.
