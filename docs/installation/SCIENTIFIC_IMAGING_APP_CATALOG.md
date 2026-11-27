# Installable Scientific Imaging commands

The installer reads one catalog for platform compatibility, the menu, dependency
checks and automation. The catalog contains 78 Python commands and one native
Pi preview. Raspberry Pi OS Trixie offers 74 standard components plus the optional native preview. Ubuntu selects 65. The Windows installer selects 61 commands. The earlier pilot’s file-analysis entries use the existing Python environments. See the [scientific commands and data formats](../testing/COLOUR_ANALYSIS.md). The commands below derive the counts and individual entries from
the source. [Authoritative application catalog](../../scripts/install/app-catalog.json) See the [historical inventory](../testing/HISTORICAL_INVENTORY.md) for the 26 additions, three retired progressive graph generators and the revised ROI and prompt interfaces.

```sh
cd scientific-imaging/scripts/install
/usr/bin/python3 -IB sci_apps.py list
/usr/bin/python3 -IB sci_apps.py list --json
bash 01-install.sh --all --plan --json
```

The camera and capture group includes Pi preview, still capture, timelapse,
Cam-imgcheck and both Pi video recorders, together with supported USB tools.
Calibration and focus include exposure, white balance, camera-characterization
and sharpness tools. ROI and image analysis include editing, extraction,
profiling and perspective correction. Video analysis and media conversion
include timing, scaling, retiming, frame extraction and recording playback.

General apps use `/opt/lab314` on Pi and the existing `science` environment
on Ubuntu. Pi CSI commands use `/opt/rpi`; the native preview uses the
target system's compiled camera libraries.

| Component | Compatibility |
|---|---|
| `vrecorder-usb.py` | Ubuntu with native helpers built against the selected Science FFmpeg SDK. Pi USB Full packaging remains unqualified. |
| `ct-hysteresis-usb.py`, `ct-settling-usb.py`, `ct-sweep-usb.py` | Windows installer and DirectShow workflows. The Linux installer excludes them. |
| `cam-preview` | Optional on Pi. Select `--app cam-preview` or `--all --with-cam-preview`. The [platform matrix](PLATFORM_MATRIX.md) identifies the Pi 5 sensors and displays exercised and the pending Pi 4 tests. |
| `vrecorder-full-rpi.py` | Persistent recordings require ext4. |
| `sres`, `superres` | Importable image-analysis modules, shipped in the application payload source layout. |

Installer support records whether a component can be selected on a host.
Application qualification records the specific sensor, mode, driver, desktop
and filesystem tested. The [platform matrix](PLATFORM_MATRIX.md) lists the Windows commands and dependencies. [Installer and lifecycle guide](SCIENTIFIC_IMAGING_APPS.md)
