# Scientific Imaging application installer

Use a local checkout or an extracted source ZIP. Git metadata is not required.
This shell installer supports Ubuntu and Raspberry Pi OS Trixie. For Windows use the [Windows installer](WINDOWS_INSTALLATION.md). Verify the
source package's origin before using sudo.

From the checkout root use `./install.sh`, `./update.sh`, `./diagnose.sh` and
`./remove.sh`. The numbered scripts under `scripts/install/` remain compatible
entry points to the same controller. `install_sci_apps.sh`, `verify_sci_apps.sh`,
the payload engine and the shebang tool are lower-level implementation helpers.
`scripts/install-rpi-python.sh` stages standalone Pi sources for testing and
packaging. Managed installation uses SHA-256 manifests, ownership checks and a
fixed permissions policy.
The controller recognizes an existing Ubuntu Science environment and distinguishes
bundled local modules from external dependencies. The optional native Pi preview provisions its build packages through APT. Python applications use the existing environments.

## Paths and execution

| Component | Command / location | Interpreter / implementation |
|---|---|---|
| General application, Ubuntu | `/opt/sci/bin/<application>` | existing Science installation's `envs/science/bin/python3` |
| Scientific Imaging launcher | `/opt/sci/bin/spi` | `/usr/bin/python3` |
| Offline manuals | `/opt/sci/bin/spi-docs` | `/usr/bin/python3` |
| General application, Pi | `/opt/sci/bin/<application>` | `/opt/lab314/bin/python3` |
| Pi camera application | `/opt/sci/bin-rpi/<application>` | `/opt/rpi/bin/python3` |
| Optional C++ preview | `/opt/sci/bin-rpi/cam-preview` | ELF built on the target using Meson/Ninja |
| Application files | `/opt/sci/lib/<name>-<version>/` | original internal module layout |
| Installer records | `/opt/sci/lib/.sci-apps-v1/` | ownership manifests, recovery journals, lock and latest preview failure |

A Python command is a relative symlink to the installed original entrypoint with
a fixed shebang. No application wrappers are created. Shared helper lookup is
relative to the resolved script path, so symlinks and a different working
directory preserve the apps/shared layout. No global `PYTHONPATH` is required.
Cam-imgcheck keeps its application-specific launcher and source versions.
Cam-imgcheck and Camera RPi carry their own Inter Regular and Semibold faces
and license. The 16 px keyboard panels use Pillow with FreeType for antialiasing.
RPi Full uses `apps/capture/rpi/vrecorder-full-rpi.py` and its existing backend.
Camera and general Python environments remain separate interpreters.

Normal installation is root-owned: directories, entrypoint and USB Full's two
native helpers are 0755; other payload files are 0644. Trusted-parent, symlink and
source/target-overlap checks remain enforced. Target parents must not be writable
by other users. Tests in a user-owned isolated target run as that user, without
sudo. For a user-owned test target, export `PYTHONDONTWRITEBYTECODE=1` before running installed applications so Python does not add unowned caches to the verified payload. Run applications as a regular user; sudo can create root-owned caches.

PATH uses `sci-path.sh`. A Pi base installation can supply `/opt/sci/bin` and
`/opt/sci/bin-rpi`. This application installer does not edit startup files.
Where necessary, an administrator can use the included fragment with the host's
existing shell/PATH policy. From `scripts/install/`, `. ./sci-path.sh` enables the
paths for the current session. Diagnostics report missing or shadowed commands.

## Install and inspect the suite

On Raspberry Pi OS Trixie:

```sh
cd scientific-imaging
./install.sh
./install.sh --all --plan
sudo ./install.sh --all
```

Each operation opens a menu when run from a terminal without a selection.
The menu shows both versions, platform, prefix and application counts. Choose
all, a category, individual commands, or the application and installation
status list. Use `P` to switch to read-only planning. Install, update and
removal show a plan before applying the selection. Answer `y` to apply, `r` to return, or press Enter to cancel.
Diagnostics check the selected commands immediately. In automation, supply
`--all`, `--category CATEGORY`, or one or more `--app NAME` arguments. An
explicit selection does not prompt.

A write operation checks the target before dependency probes and plan
generation. Use sudo for a root-owned prefix or select a writable test prefix.
Ordinary users can run `--plan`, list the catalog and diagnose a readable
installation. Plans show the installed and source suite versions, the
selected changes with application versions, and the unchanged and error
counts. A changed payload with the same application version is a payload
update. The USB Full recorder's plan defers the native payload comparison
to apply time. Legacy receipts without a recoverable version show
`Unknown`. Operations show progress on stderr and summarize the result
with elapsed wall-clock time in `HH:MM:SS.mmm`. Use `--verbose` for
unchanged commands, interpreter and installation paths, and payload
identifiers. Use `--debug` for full component errors. Native builds also print live Meson and
Ninja output and elapsed-time notices during quiet stages.

Each Linux Python manifest contains the entrypoint, explicit application files,
and the components declared in `app-catalog.json` and `payload-components.json`.
Component dependencies are resolved before hashing. Add a runtime file to its
component or application manifest when adding an import, asset, or subprocess
entrypoint. Cam-imgcheck retains its independently pinned bundle.

The controller reads and hashes each required source file once per operation.
The bounded RAM snapshot and dependency probes are shared across the applications
in a plan or update. Files are staged in the target filesystem after a free-space
check. SHA-256, installed file lists, launcher targets, ownership and permissions
are checked even for unchanged application versions. App-local import and loader
checks run on staged publications and in diagnostics.

During deployment, generic releases can share identical non-executable files
through hard links. Each release has its own versioned tree and ownership record.
The installer checks a candidate's SHA-256, owner and mode before linking and
verifies the staged tree before publication. Updating or removing a release
changes its directory entries. Other installed releases keep their links.
Entry points, application-native executables and the separate Cam-imgcheck
bundle keep independent payload files. Treat managed releases as immutable and
use the installer to apply changes. [Phase 1 measurements](../testing/PHASE_1_ACCEPTANCE.md)

A 1.2.6 installation can move to the compact manifests with its normal update
selection. The existing ownership records are verified in place. The update
reports the one-time layout migration separately from application upgrades and
shared component changes. Installed selections and data outside verified
payloads retain their existing paths.

On Pi, the default menu choice and `--all` select the 76 standard commands. The camera category selects its standard subset. To add the native preview, use `--with-cam-preview` with `--all` or `--category camera`, choose the corresponding menu item, or install it separately with `--app cam-preview`. The installer reports unsupported commands
separately from supported commands whose prerequisites are missing. It processes
independent commands after a dependency, verification or native build failure.

```sh
./install.sh --category analysis --plan
sudo ./install.sh --app roi-crop.py --app video-timing.py
/usr/bin/python3 -IB scripts/install/sci_apps.py list
```

For Ubuntu, pass the root containing `envs/science` with `--science-root`.
The installer also accepts `MAMBA_ROOT_PREFIX` or one unambiguous root in
`~/.local/state/scientific-python/installations.json`. An explicit path avoids
using root's settings under sudo.

```sh
SCI_ROOT=/absolute/science-root
./install.sh --all --science-root "$SCI_ROOT" --plan
sudo ./install.sh --all --science-root "$SCI_ROOT"
```

Run `--plan` as an ordinary user against the intended prefix. It verifies
source and available prerequisites without publishing files, installing
dependencies, building applications or touching the Python environments. The
plan estimates logical installed Python payload bytes before hard-link sharing. Native build space,
native payloads and filesystem overhead are reported separately or excluded
from the estimate. Runtime probes and native build scratch use writable RAM
storage. Set `TMPDIR` to a writable tmpfs when the default locations are unsuitable.

## Optional Raspberry Pi desktop shortcuts

After installing the suite and offline manuals, run this from the source checkout
as the desktop user.

```sh
bash scripts/install/05-desktop.sh
```

The script uses the current XDG desktop folder, including localized names.
It adds **Scientific Imaging**, **Scientific Imaging User Guide**, and
**Scientific Imaging Color Calibration Guide**. The guides run `spi-docs manual`
and `spi-docs color`. The shortcuts refer to installed commands, so they work
after the source drive is removed. Repeating setup keeps the already installed
shortcuts and reports conflicting names. If PDF files are associated with
GIMP, Scientific Imaging uses an available PDF reader for these two commands.

Open **Scientific Imaging** and select a working directory. New experiments
default to `~/data/YYYY-MM-DD-SHORT_DESCRIPTION`, with the local date fixed
for the current selection. The description accepts Unicode and turns spaces
into hyphens. Confirm the proposed name. You can reuse an empty directory or
explicitly choose to reuse a non-empty one. You can also edit the description
or let the launcher propose the first available suffix beginning with `-02`.
The existing-directory option accepts other paths and naming conventions.

Use the interactive terminal to create and enter the needed subdirectories.
Run `spi` or a direct command when ready. Continue in the same shell after a
command exits.

## Launch installed applications

Open `spi` from your measurement directory. The menu groups the compatible
commands installed in this prefix. Use `a` to list them, `s` to search by name,
title or description, `w` to show the working directory, and `c` to change it
for this menu session. Choose an application to view its description and
version, then enter arguments or press Enter to launch it. Quote argument
values containing spaces. The action columns adjust to the terminal width.
Press `0` to exit. The menu displays the managed command and returns after
the application exits.

```sh
spi --list
spi --search timelapse
spi --info roi-info.py
spi --cwd "/path/to/measurement folder" run roi-info.py --help
roiapps.py
```

The launcher uses the managed command's interpreter. Direct application
commands continue to run independently. On a custom prefix, the full path
to its `bin/spi` selects that prefix automatically. Linux operators can
also use `spi --target ABSOLUTE_PREFIX --list`. This interface follows the
numbered categories and return-to-menu navigation of Kim Miikki's original
camera menu and Kim Miikki and Alp Karakoc's original ROI menu.

[Historical camera menu](https://github.com/kmiikki/rpi-camera/blob/master/python/camapps.py) · [Historical ROI menu](https://github.com/kmiikki/rpi-camera/blob/master/python/roiapps.py)

## Read the offline manuals

The standard installation places both versioned PDFs in the managed
`spi-docs` payload. Launch the guides from **Measurement and Resource Tools**
in `spi`, or use these commands.

```sh
spi-docs manual
spi-docs color
spi-docs --help
```

The launcher opens the default PDF viewer on a desktop. It prints the
absolute PDF path in SSH or headless sessions and when the system has no
working opener. Reading the PDFs works from an ordinary account offline.
For the default `/opt/sci` installation on a system with a desktop
applications directory, the menu also offers **Scientific Imaging User Guide**
and **Scientific Imaging Color Calibration Guide**. A custom installation
supports the same commands from its `bin` directory. Standard updates refresh
the versioned manuals, and removal of `spi-docs` uninstalls its PDFs and
managed desktop launchers.

## Diagnose, update and remove

```sh
./diagnose.sh --all
sudo ./update.sh --all
./remove.sh --all --plan
sudo ./remove.sh --all --approve-all
```

For these lifecycle commands, `--all` reads the managed ownership records at
the selected prefix. On Pi, bulk diagnostics also report the native preview
when it is absent or a previous build failed. Updates preserve the installed selection and use the
recorded Ubuntu interpreter unless an explicit `--science-root` is given.
A suite update adds the launcher and installed manuals to older managed
installations. Updating one named application keeps that selection.
`KEEP` means the existing payload identity and verification checks match.
Diagnostics report the manifest-verified payload, interpreter, command,
effective PATH lookup, runtime prerequisites and known limits. Camera and
desktop operation are separate tests. Diagnose a specific command with
`--app NAME`, including `cam-preview` when investigating a previous failed
installation without a managed binary.

Bulk removal needs `--approve-all` after a noninteractive review, or approval
of the interactive removal plan. For scripted category removal, review
`--category CATEGORY --plan` and pass the chosen commands explicitly with
`--app NAME`. Removal verifies the exact relative
symlink, ownership and checksums before deleting the command, payload and
its ownership record. It does not need the application's runtime dependencies.
User configuration, calibration, ROI, measurements and other data outside the
verified payload stay in place. Unexpected files inside a payload block removal.
A separately installed verified Cam-imgcheck pilot is reported as `SKIPPED`.
Maintain that pilot with its original manifest.

Repeat an interrupted update using the verified source. To repair one managed
application separately, run:

```sh
./install.sh --app roi-crop.py --repair --plan
sudo ./install.sh --app roi-crop.py --repair
./diagnose.sh --app roi-crop.py
```

The installer prepares and verifies the replacement before changing the current
command. Its durable journal records the old and new receipts, the verified
staged payload, and the launcher state. The launcher and receipt are replaced
individually with atomic filesystem operations. The receipt is the commit
point. An interrupted update finishes the verified publication or restores the
previous state. The previous working payload stays available until the new
receipt is durable. A retry resolves the same journal before changing the app.

Repair first uses the verified installed files to restore a missing launcher.
It can also rebuild missing or damaged managed files from the verified source
release. A malformed receipt or foreign file needs administrator review. The
installer reports the conflicting path and preserves the file. The recovery
journal applies to Linux Python applications. The optional native preview uses
its existing journal. See the [1.2.7 verification report](../testing/RELEASE_1_2_7.md).

| Exit | Result | Meaning |
|---|---|---|
| 0 | SUCCESS | All applicable selected work passed, or there was no managed work. |
| 2 | PARTIAL | Some selected commands passed and others failed. Invalid arguments also return 2, without a report. |
| 1 | FAILED | No selected command passed, or platform or prefix validation stopped the run. |

When install encounters a different managed version, use the update entry point
to refresh that application. For a migration of an existing installation, plan
and run the update before installing the newly selected applications.

Plan readiness is `READY` or `KEEP`. Install and update report `INSTALLED`,
`UPDATED` or `KEEP`; diagnostics report `PASS`. The summary distinguishes
`MISSING DEPENDENCY`, `UNSUPPORTED`, `SKIPPED` and `FAIL`. Relevant functional
limits appear with the affected command. Bulk installation
exclusions do not count as failures. An explicitly selected unsupported
application does count as a failure.

## Update from the 90-command pilot

From the new package, run `./update.sh --all --plan` and review the removals,
then run `./update.sh --all` with the same prefix. This removes the eleven
retired commands through their ownership receipts, including installations
containing only retired commands. It updates surviving applications in place.
Run `./diagnose.sh --all` afterwards. Use the same `--target` and environment
selection for all commands. Repair restores a missing verified command link.
Normal removal retains the shared runtime and system build tools.

## Integration with the Pi base installer

The base installer should approve a specific trusted local source with reviewed
ownership, permissions and content hashes. It should provision the prerequisites
in the appropriate environments and use the same source and prefix to plan and
apply. Existing source approval must also cover `app-catalog.json`, the other
installer files and the application source the installer could execute.

```sh
/usr/bin/python3 -IB "$source/scripts/install/sci_apps.py" list --json
bash "$source/scripts/install/01-install.sh" --all --plan --json
sudo bash "$source/scripts/install/01-install.sh" --all
bash "$source/scripts/install/02-diagnose.sh" --all
sudo bash "$source/scripts/install/03-update.sh" --all
```

Catalog and plan JSON use `schema: 1`. Catalog `applications` list names,
categories, install platforms, environments, prerequisites and native build
requirements. The plan lists the suite and installer versions, elapsed seconds,
host platform, prefix, selection size, per-app
`selected`, `status`, `managed`, `installed_version`, and dependency
checks including their type, status and optionality. Build expectations are
listed as `native_build`. Consumers should save every emitted report, including on exit 1 or 2.
Planning progress appears on stderr, leaving stdout available for schema 1 JSON.
Use selected plan rows for scope preview, and managed rows from
`02-diagnose.sh --all --plan --json` to reconcile ownership after an install or
a partial result. For older source releases keep explicit `--app` selection.
In the base installer, replace the suite-wide requirement to repeat
`--imaging-app` with this plan and full-install path. Keep the existing explicit
source approval and per-application selection. Extend the source hash coverage
to the JSON catalog and the executable source, including config manifests and
the shebang tool. Record only applications whose ownership can be verified
afterwards, so subsequent base lifecycle operations do not claim an external or
failed install. The base installer can continue supplying `sci-path.sh` through
its own account-independent PATH policy. [Consolidated dependencies](TRIXIE_BUILD_DEPENDENCIES.md)

## Building the native C++ preview

The controller uses `platform/raspberry-pi/cam-preview/rpicam-apps` and its existing
Meson/Ninja project. No separate C++ installer, wrapper or build system is needed.
The selected features enable DRM/EGL and disable Qt/libav/OpenCV/TFLite/Hailo;
IMX500 is false. `-Wno-error=deprecated-declarations` allows only deprecation
warnings; other `werror=true` checks remain.

The Meson `cam-preview` target is `install:false`. The installer copies the ELF,
its own librpicam_app and matching preview/postproc plugins into
`/opt/sci/lib/cam-preview-<version>/`. Meson prefix/libdir and rpath point to that
same version. It does not run `meson install` or replace other rpicam programs or
system libraries. Meson builds the preview and its DRM, EGL and core postprocessing
targets with two jobs and downloads disabled. APT can use the network to provide
the packages required before compilation. The installer checks for 512 MiB free
in `/dev/shm` and 2 GiB available RAM. The compiler runs as an ordinary user,
including when the installer publishes to a root-owned system prefix.

A bounded prior Pi test built against libcamera 0.8 and displayed actual IMX477
images in X11/EGL. Compatibility fixes cover a missing Span header, named enum
values and `transformFromRotation`'s optional return value, preserving the
existing Meson structure and behavior. Other libcamera versions are not qualified
by that test.

An older independently installed `/usr/local/bin/cam-preview` may shadow the new
command or need an unavailable ABI. Use `/opt/sci/bin-rpi/cam-preview` explicitly
in that case. Diagnostics warn about shadowing; the installer does not alter a
foreign binary or PATH order. Removal/renaming belongs to the administrator.
See the [native component commands, package retention and recovery procedure](NATIVE_PREVIEW.md) and [Trixie development requirements](TRIXIE_BUILD_DEPENDENCIES.md).

## Ubuntu USB Full native helpers

```sh
sudo ./install.sh --app vrecorder-usb.py --science-root "$SCI_ROOT"
./diagnose.sh --app vrecorder-usb.py
sudo ./update.sh --app vrecorder-usb.py --science-root "$SCI_ROOT"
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

See the [physical camera and analysis checklist](../testing/SCIENTIFIC_IMAGING_ACCEPTANCE.md) for acceptance by board, sensor and workflow.

See the [suite validation report](SCIENTIFIC_IMAGING_SUITE_VALIDATION.md) for measured storage, installer results and physical tests.
