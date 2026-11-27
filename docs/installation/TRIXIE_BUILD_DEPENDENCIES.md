# Raspberry Pi OS Trixie C/C++ build requirements

The Raspberry Pi installer provisions missing build packages when native cam-preview is selected. APT uses the configured Trixie and Raspberry Pi package sources. The existing Python environments and the normal camera stack are managed separately. See [selection and package cleanup](NATIVE_PREVIEW.md).

## Native preview requirements

| Package | Source-level requirement |
|---|---|
| g++ | C++20 compiler and distribution toolchain dependencies including GCC, linker and libc development headers |
| pkgconf | Trixie provider of pkg-config for Meson dependency discovery |
| meson | included Meson project, version >=0.64 |
| ninja-build | Meson build backend |
| libcamera-dev | libcamera C++ API and pkg-config |
| libboost-program-options-dev | Boost.Program_options and Boost headers |
| libexif-dev | image/meson.build |
| libjpeg-dev | image/meson.build / libjpeg |
| libtiff-dev | image/meson.build / libtiff-4 |
| libpng-dev | image/meson.build / libpng |
| libdrm-dev | DRM preview and EGL drm_fourcc header |
| libx11-dev | EGL preview / X11 |
| libepoxy-dev | EGL/OpenGL wrapper headers and library |

For a host that already has build-essential and pkg-config, the additional
preview package set is:

```text
meson ninja-build libcamera-dev libboost-program-options-dev
libexif-dev libjpeg-dev libtiff-dev libpng-dev
libdrm-dev libx11-dev libepoxy-dev
```

`libboost-program-options-dev` pulls the distribution's required Boost headers;
`libboost-all-dev` is not required by the selected recipe. EGL uses `epoxy/egl.h`
and `epoxy/gl.h`; an additional Mesa EGL/GLES development package is not inferred
without a source requirement.

The selected recipe disables libav encoding, Qt, OpenCV C++, TFLite, Hailo and
IMX500. Enabling libav separately also requires libavdevice/libswresample and
matching libraries. Installing Python cv2 does not provide `opencv4.pc` for an
optional C++ OpenCV build. Optional AI features need their own external SDKs and
models; they are not supplied by the default preview profile.

## Other existing native build paths

| Package / SDK | Requirement |
|---|---|
| libavformat-dev | USB Full packet_bridge and ffv1_crc |
| libavcodec-dev | same helpers |
| libavutil-dev | same helpers |
| libswscale-dev | optional experimental storage_build.sh |

These libav development packages are not preview requirements. Ubuntu USB Full
uses the chosen Science environment's matched FFmpeg headers/libraries. RPi CSI
Full uses PyAV and does not require the USB-specific helpers. Experimental storage
has exact FFmpeg ABI checks and remains opt-in; a CLI version alone is insufficient.

## Verified compatibility and limits

A prior Pi 5 / 8 GiB test used Meson 1.7.0, Ninja 1.12.1, build-essential 12.12,
pkg-config 1.8.1, libcamera 0.8.0, libexif 0.6.25, libjpeg 2.1.5, libtiff 4.7.0,
libpng 1.6.48, libdrm 2.4.134, X11 1.8.12, libepoxy 1.5.10 and
Boost.Program_options 1.83.0.2+b2. These are bounded acceptance versions, not an
assertion that another machine already has them or an exact universal lockfile.

The preview checks the minimum Meson version, Ninja, pkg-config, the C++
compiler, eight pkg-config libraries and Boost.Program_options. Meson also
requires a working C compiler. The resulting binary uses the target's
libcamera and libcamera-base ABI. The EGL plugin uses X11
and epoxy, and DRM needs access to the appropriate DRM device. To inspect the
resolved libraries for the installed binary, use
`ldd "$TARGET/bin-rpi/cam-preview"`. The installer also checks the plugins. Meson checks
actual compile and link compatibility. Missing prerequisites and build failures
are reported separately in the summary and the latest failure JSON; other selected applications continue. Build temporaries
use checked-capacity RAM storage rather than leaving caches on the microSD.

Libcamera 0.8 fixes in `core/buffer_sync.hpp`, `core/options.cpp` and
`core/rpicam_app.cpp` address the missing Span header, renamed enum values and
`transformFromRotation`'s optional return value. The existing Meson structure and
`-Wno-error=deprecated-declarations` option remain. A real IMX477 preview passed;
other libcamera versions require separate qualification.

## Consolidated Raspberry Pi base provisioning

| Scope | Providers |
|---|---|
| General analysis in `/opt/lab314` | NumPy, OpenCV, pandas, Matplotlib, SciPy and Pillow. For graphical ROI editing check OpenCV HighGUI and the active display. Tk supplies optional display geometry. |
| CSI in `/opt/rpi` | Picamera2 and libcamera bindings from the matching OS camera stack, NumPy, OpenCV, Pillow, SciPy and Matplotlib where used by calibration, Tk where used by AWB tools, and PyAV for the Pi Full and LE recorders. |
| Shell commands | `ffmpeg`, `ffprobe` and `mkvmerge` for video workflows. `v4l2-ctl` and `udevadm` cover USB/V4L2 discovery and controls. On Trixie these come from `ffmpeg`, `mkvtoolnix`, `v4l-utils` and `udev`. |
| Native Pi preview | Meson >= 0.64.0, Ninja, pkg-config, C++ toolchain, the listed camera/image/DRM/X11/EGL development packages and Boost.Program_options. The build uses two jobs, at least 512 MiB free in `/dev/shm` and at least 2 GiB available RAM. |
| Hardware and media qualification | CSI or USB camera and device access for the selected account, a graphical session where required, FFmpeg codecs/muxers appropriate for each workflow, and ext4 for persistent Pi Full recording. |

The target-specific plan gives the precise set of available, missing and
incompatible checks by application. It also marks optional features and lists
hardware requirements. Import errors can reveal a mismatched Python module ABI;
an available import or command does not establish camera operation or support
for all codec features. The Meson build remains the final toolchain/API check.
[Application catalog](SCIENTIFIC_IMAGING_APP_CATALOG.md)
