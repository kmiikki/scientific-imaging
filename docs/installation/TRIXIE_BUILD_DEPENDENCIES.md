# Raspberry Pi OS Trixie C/C++ build requirements

The Scientific Imaging installer checks dependencies; it does not install OS
packages or Python environments. Installed `rpicam-apps`, `python3-libcamera` and
`python3-picamera2` runtime packages do not by themselves supply C/C++ headers.
Use the base installation/package-management workflow to provision the required
SDKs before selecting a native component.

## Native preview requirements

| Package | Source-level requirement |
|---|---|
| build-essential | C11/C++20, cc/c++, linker, libc/threads/dl |
| pkg-config | Meson dependency discovery |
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

The optional component checks Meson, Ninja, pkg-config, the C++ compiler and eight
pkg-config libraries. Meson checks actual compile/link and Boost requirements.
Missing dependencies or build failure produce component FAIL, a run summary and
the latest failure JSON; other selected applications continue. Build temporaries
use checked-capacity RAM storage rather than leaving caches on the microSD.

Libcamera 0.8 fixes in `core/buffer_sync.hpp`, `core/options.cpp` and
`core/rpicam_app.cpp` address the missing Span header, renamed enum values and
`transformFromRotation`'s optional return value. The existing Meson structure and
`-Wno-error=deprecated-declarations` option remain. A real IMX477 preview passed;
other libcamera versions require separate qualification.
