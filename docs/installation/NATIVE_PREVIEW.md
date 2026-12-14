# Native CSI preview on Raspberry Pi OS Trixie

The optional `cam-preview` uses the vendored C++ source, the rpicam-apps
1.12.0 Meson project and the target's libcamera. The application source
derives from the 0.2.2 baseline. SPi 1.2.3 ships cam-preview 0.2.4.
The test package has a separate content-derived package ID in `PACKAGE.json`.
The installed payload ID identifies the source, recipe, ABI inputs and prefix.
Record `cam-preview --version` for the actual rpicam-apps and libcamera builds
and the available preview backends.

## Installation and operation

Run the scripts from the extracted package's `SPi/scripts/install` directory
as the operator. The examples use a user-owned prefix and the existing
Pi imaging environments. For a system prefix such as `/opt/sci`, use an
administrator account with sudo on the **mutating installer commands**.
The installer launches Meson and Ninja under an unprivileged account.

```bash
TARGET="$HOME/spi-apps"
bash 01-install.sh --version
bash 01-install.sh --target "$TARGET" --all --plan
bash 01-install.sh --target "$TARGET" --all
bash 02-diagnose.sh --target "$TARGET" --app cam-preview
```

The standard Pi selection installs 76 commands, including the Python CSI
preview `campreview-rpi.py`. The camera category installs its standard subset.
Both selections leave native build packages to the explicit opt-in.
To include the native preview from the beginning, use the following pair
in place of the standard install commands. This selects 77 commands on Pi.
The menu offers the same choice. For just the camera group plus the native
preview, use `--category camera --with-cam-preview`.
A missing build package may require network access and sudo for APT.

```bash
bash 01-install.sh --target "$TARGET" --all --with-cam-preview --plan
bash 01-install.sh --target "$TARGET" --all --with-cam-preview
```

For a separate installation and subsequent maintenance:

```bash
bash 01-install.sh --target "$TARGET" --app cam-preview
bash 03-update.sh --target "$TARGET" --app cam-preview
bash 03-update.sh --target "$TARGET" --app cam-preview --rebuild
bash 01-install.sh --target "$TARGET" --app cam-preview --reinstall
bash 02-diagnose.sh --target "$TARGET" --app cam-preview
# Use repair only when the installed command symlink is missing.
bash 01-install.sh --target "$TARGET" --app cam-preview --repair
"$TARGET/bin-rpi/cam-preview" --version
rpicam-hello --list-cameras
"$TARGET/bin-rpi/cam-preview" --camera 0 --vf fast
# Five-second full-resolution sensor check. Inspect the selected RAW stream.
"$TARGET/bin-rpi/cam-preview" --camera 0 --vf full -v 2 -t 5sec
bash 04-remove.sh --target "$TARGET" --app cam-preview --plan
bash 04-remove.sh --target "$TARGET" --app cam-preview
```

Select the actual camera index at the desktop. On the EGL/X11 display, Space
switches between fitting the whole image and filling the screen by cropping
when aspect ratios differ. R rotates the displayed image by 180 degrees.
The plus/minus keys select exposure and frame-rate presets, period restores
the default manual preset, 0 enables automatic exposure and Q or Esc exits.
Normal output shows the preview stream and key controls, with libcamera
warnings and errors. Add `-v` or `--verbose` for configuration details or
`--debug` for libcamera diagnostics. The numeric `-v 0` and `-v 2` forms
remain available.

Both `--vf fast` (default) and `--vf full` request the full field of view.
`full` requests full sensor resolution. An explicit `--viewfinder-mode`
overrides the policy. Sensor and displayed image sizes may differ. On tr2 the
IMX708 advertises 2304×1296 at up to 56.03 fps and 4608×2592 at up to
14.35 fps. For a full-resolution run omit `--framerate`, or request a rate
within that mode's limit. In particular, an explicit `--framerate 30` can
cause the mode scorer to choose 2304×1296 even with `--vf full`. Verify the
selected RAW stream and sensor format in the verbose output before recording
performance. Actual rates depend on the sensor mode, exposure, display and board. On a Wayland desktop the existing EGL window uses XWayland. DRM
is a separate backend with its own display access requirements.

## System packages and removal

For the build, SPi checks C++ and the C toolchain, Meson >= 0.64, Ninja,
pkg-config, Boost.Program_options and the libcamera, Exif, JPEG, TIFF,
PNG, DRM, X11 and epoxy development interfaces. The recipe enables DRM and
EGL. The resulting ELF uses the matching system libcamera and image libraries,
and the graphics driver and EGL/OpenGL libraries for display. Its rpicam_app
and plugins come from the same build. See the
[distribution packages](TRIXIE_BUILD_DEPENDENCIES.md).
A normal build uses two parallel jobs in a private directory on /dev/shm.

The installer resolves missing packages with the configured Raspberry Pi OS
APT sources. Inspect the concrete resolver plan with `--plan` or `--dry-run`.
If the package indexes need refreshing, the plan lists the requested packages
and identifies this prerequisite. During application, the installer can refresh
indexes. It simulates the transaction and checks it before invoking dpkg.
An incompatible installed SDK, a candidate requiring changes to existing
packages, or unavailable repositories can require separate OS maintenance.

Normal component and suite removal leave the compiler, SDKs and runtime
libraries installed. SPi stores a package baseline and additions separately
from the installation prefix in
`${XDG_STATE_HOME:-$HOME/.local/state}/spi/cam-preview-build-deps.json`.
Use the same installation account and state directory for a later cleanup.
Keep this ledger after removing the application. It belongs to the machine
and installation account and can cover multiple SPi prefixes. If the entire
installer ran under `sudo -H`, run both cleanup commands under `sudo -H` as
well so they inspect the same root-owned ledger. An installer launched as the
ordinary operator keeps that operator's ledger even when it uses sudo for APT.

```bash
bash 04-remove.sh --remove-build-deps --plan
bash 04-remove.sh --remove-build-deps --approve-remove-build-deps
```

Review the names before approval. Removal is limited to attributable build
packages still matching their installed versions and dpkg records. Packages
present at baseline, runtime libraries, packages subsequently adopted
manually, and packages referenced by other installed packages are retained.
Missing provenance or inaccessible APT history can reduce the removal set.
The plan cannot infer the needs of manually built software outside the OS
package database. Keep any such tools installed by marking them manual with
`apt-mark manual PACKAGE` before reviewing the plan. The optional operation
passes the exact reviewed names to dpkg. SPi never runs a general autoremove.

## Diagnostics and recovery

On Pi, `02-diagnose.sh --all` and `--app cam-preview` report
`OPTIONAL NOT INSTALLED` after a standard installation. A healthy installed
preview reports `PASS`. A loader or libcamera ABI failure reports
`REBUILD REQUIRED`. A failed build or damaged install has a diagnostic
reason. These checks require neither a camera nor a desktop session.
Ubuntu excludes the Pi preview and marks an explicit request `UNSUPPORTED`.
Windows omits it from its component selection and rejects an explicit request. A failed preview
build records its reason in
`$TARGET/lib/.sci-apps-v1/cam-preview-last-error.json`. Check permissions,
headers, disk space and available RAM, then repeat the installation. The
previously verified managed release stays active until a replacement is
compiled and verified. If a system update changes libcamera, the old binary
may require rebuilding before use. Diagnostic checks validate payload hashes,
relative links, ELF resolution, display plugins and the recorded libcamera
identity. A repair can restore a missing verified command symlink.
Rebuild after a loader or ABI failure. Unknown or modified files require
inspection before replacement or removal.

For a hardware check use a camera accessible to the ordinary desktop user,
choose a supported sensor mode and display backend, exercise the keyboard
controls and reopen the camera after exit. VC4 and PiSP expose different
stream configurations. The installer uses the target stack without pinning
system packages. Pi 4 qualification and comparative throughput remain open.
See the [platform matrix](PLATFORM_MATRIX.md) for the scope of hardware results.

## Installer changelog

**1.1.0, 27 November 2026.** Standard Pi installation now leaves the native
preview unselected. Selecting it enables managed build-package provisioning,
a read-only APT plan and separate explicitly approved cleanup. The installer
builds the preview and matching plugins on the target, checks the loader,
the libcamera identity and both compiled preview backends, and supports
forced rebuild, command-link repair and recovery after interrupted publication.
**cam-preview 0.2.3.** During the tr2 run one Escape exit on the 0.2.2
source baseline terminated with SIGSEGV after the EGL window closed. Source
inspection found that the display thread could still be returning a request
while the main thread stopped the camera and cleared the request set.
The destructor now joins the display thread before reading its counters or
stopping the camera. All request-set mutations use its mutex. The executable
also reports its own version alongside the library versions. See the pilot
evidence for repeated key exits and the scope of the physical comparison.

## Physical results on 27 November 2026

The active tr2 microSD card ran Trixie arm64 on a Pi 5 Model B Rev 1.0,
kernel `6.18.60+rpt-rpi-v8`, 4096-byte pages and libcamera
`v0.8.0+rpt20261104`. The operator identified tr3 as another card for this
same Pi. The sole active sensor was the IMX708. The ordinary desktop user's
HDMI session used a 1920×1080, 60 Hz display via XWayland/EGL.
The first native install of the 0.2.2 comparison build, including the target build and verification, took
101 seconds. All build dependencies were already present. The installed
binary reported rpicam-apps v1.12.0 and working EGL/DRM plugin discovery.
The desktop test exercised EGL. Direct DRM screen output remains open.

| IMX708 sensor mode | Displayed frames per 5.5 s run | Approx. displayed fps over timeout | Process CPU (% of one core) | Sampled RSS |
|---|---:|---:|---:|---:|
| fast, 2304×1296 | 157 | 28.5 | 6.66–7.11% | 103.78–103.91 MiB |
| full, 4608×2592 | 71 | 12.9 | 4.00–4.89% | 120.88–120.94 MiB |

Two runs per mode and per binary produced the same frame counts on the
previously installed binary and the first comparison build (0.2.2), with zero reported drops in
all eight runs. These are short desktop measurements. Both modes used the
full sensor crop. Frame counts include startup within the timeout and do not
measure glass-to-glass latency. During a separate inventory under build load,
the board reported 85.1 °C and `get_throttled` returned `0xe0006`. The scientific Python preview also reopened
the camera, rendered at 28.43 fps in its independent run and exited with Q.

Compositor captures of a 4:3 window and a 16:9 stream verified Fit → Fill →
Fit → Fill. Mean intensity near the upper edge switched between 0.06 and
133 on the 0–255 scale. The native R key rotated by 180 degrees. Reversing
that transform in the comparison reduced the frame mean absolute difference
from 61.919 to 0.205. At matched aspect ratios Space correctly reported the
modes as identical. Exposure presets, automatic exposure, Q and Esc were
exercised through the actual window. The camera reopened for successive runs.
Earlier IMX477 and 16 KiB results remain historical; the current installer
was not physically qualified on a Pi 4 or the inactive tr3 card.

The package's companion test evidence records the installer lifecycle and exact
archive digest. Missing-package installation, index refresh, manual adoption,
reverse dependencies and separately approved removal were also exercised with
real APT and dpkg in an isolated package database on Niobium.

The 0.2.3 validation build installed in 230.12 seconds with simultaneous
build load. Its binary reported cam-preview 0.2.3. Two complete 12-cycle
shutdown suites passed (24 Q/Escape exits with camera reopen, two window
aspect ratios). The native display controls also passed on the fixed build.
A compositor comparison measured the upper bar at 0.058 (Fit) and 133.624
(Fill). Reversing the 180-degree rotation reduced frame difference from
62.059 to 1.124. Forty subsequent uninstrumented shutdowns of the baseline
completed normally. No stack trace was recovered from its original SIGSEGV.
The checked-in hardware test can be run in the Pi desktop session:

```bash
# From the extracted SPi source root; TARGET is the installed prefix.
SPI_TEST_CAM_PREVIEW="$TARGET/bin-rpi/cam-preview" SPI_TEST_CAMERA=0 \
  python3 -B tests/rpi_preview/test_native_shutdown.py -v
```
