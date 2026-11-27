# Aalto laboratory setup on a clean Pi 5

Use the laboratory-approved Raspberry Pi OS Trixie 64-bit image, local
operator account, supported camera and a local display. Run the existing
Scientific Python Environment installer with the laboratory's Trixie
profile and complete its hardware and scientific runtime checks.

```sh
uname -m
cat /etc/os-release
/opt/rpi/bin/python3 -c 'import cv2, libcamera, picamera2'
/opt/lab314/bin/python3 -c 'import cv2, numpy, scipy, pandas, matplotlib'
rpicam-hello --list-cameras
```

Obtain the verified SPi ARM64 ZIP and its SHA-256 sidecar. From their
directory run the following. Replace the filename with the selected
package from the release record.

```bash
read -r -p 'Exact SPi ARM64 ZIP name: ' ARCHIVE
sha256sum -c "$ARCHIVE.sha256"
unzip -q "$ARCHIVE" -d "$HOME/spi-delivery"
cd "$HOME/spi-delivery/SPi"
sha256sum -c --quiet SHA256SUMS
bash scripts/install/01-install.sh --all --plan
sudo bash scripts/install/01-install.sh --all
bash scripts/install/02-diagnose.sh --all
```

The standard install selects 74 commands. To select native cam-preview as
well, add `--with-cam-preview` to both install commands. The controller
checks and installs missing supported build packages and builds on this Pi.
An existing standard installation can add it with
`sudo bash scripts/install/01-install.sh --app cam-preview`.
Use the approved package indexes, network or mirror access configured for
the laboratory. The preview compiler, libcamera and display SDK prerequisites
are in [the native preview guide](NATIVE_PREVIEW.md). The ordinary application
uninstaller retains those system packages. Explicit build-dependency cleanup
has its own plan and approval commands.

Use the installation's bin and bin-rpi directories or the profile's configured
PATH. Capture to a separate local measurement directory with adequate
space. Record the camera ID, supported sensor mode, display backend,
libcamera and Python versions, and each software package checksum.
The [acquisition acceptance procedure](../testing/MULTIPLATFORM_PILOT.md)
and the [analysis acceptance procedure](../testing/COLOUR_ANALYSIS.md) cover
a fixed-lighting IMX708 run. Repeat the software install and camera/GUI
qualification on a pristine laboratory card. Preserve the previous image and
its records for comparison.
