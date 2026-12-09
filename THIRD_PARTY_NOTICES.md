# License scope and third-party notices

## Original project code

The default license for original Scientific Imaging code authored by Kim Miikki
is [MIT](LICENSE). Retain its copyright and permission notice in copies or
substantial portions. This decision does not relicense third-party code, assets,
libraries, or independently copyrighted contributions. Existing per-file licenses
and notices take precedence within their scope. Preserve other author attribution,
including Alp Karakoc; the copyright holders' MIT authorization includes the existing
Kim Miikki / Alp Karakoc contribution in `apps/roi/editor/roi-select.py`.

The explicit MIT notices in `apps/calibration/awb/awbgains-rpi.py`,
`apps/calibration/awb/awb_roi_shared.py` and the two application-specific
`capture_common/logfile.py` copies retain their own scope. The confirmed project-owned source portions in the supplied USB helper files
and Cam-imgcheck source bundle are covered by the project MIT authorization.
`apps/capture/usb/SOURCES.md` records their supplied-source provenance and hashes.
This does not grant rights to separately licensed external libraries or assets.

## Included third-party source and resources

| Component | Version / owner | Applicable terms | Required treatment |
|---|---|---|---|
| `platform/raspberry-pi/cam-preview/rpicam-apps/` | Local fork of rpicam-apps 1.12.0; Raspberry Pi (Trading) Limited / Raspberry Pi Ltd and per-file contributors | BSD-2-Clause for source/resources covered by the upstream license, subject to differing per-file notices | Preserve [license.txt](platform/raspberry-pi/cam-preview/rpicam-apps/license.txt), copyright headers and disclaimer. Binary redistribution must reproduce the notice/conditions/disclaimer in accompanying material. Preserve local compatibility modifications. |
| Upstream object-blur documentation/stage contributions | Per-file attribution includes Kletternaut, 2026 | Covered by the fork's source license unless the particular file states otherwise | Preserve all original attribution and notices; do not replace them with MIT. |
| Inter Regular and Semibold OpenType fonts for camera keyboard panels | Inter 4.001 (`9221beed3`), The Inter Project Authors | SIL Open Font License 1.1 | The bundled fonts are subsets of the upstream static faces. Preserve the [included copyright and license](apps/capture/usb/camera_shared/shortcut_fonts/OFL) in both camera runtimes. [Upstream notice](https://github.com/rsms/inter/blob/master/LICENSE.txt) |

The upstream `.clang-format` has an explicit **GPL-2.0-only** identifier. The BSD
project label does not override it. The formatter configuration is retained with its identifier unchanged and the
[complete GPLv2 text](LICENSES/GPL-2.0-only.txt). Source redistribution must preserve
its notices/license; modified versions must also meet the applicable GPL terms. It is formatting configuration, not a linked runtime
library or Meson source dependency. This file's terms do not automatically change
the license of unrelated application code.

The packaged RGBmean, RGBXY, internal-ratios and peaks applications are
from Kim Miikki's rpi-camera repository (9e8336d355116e251e4dc71a2dbbc60c20a28cbf).
The upstream [licenses.txt at this revision](https://github.com/kmiikki/rpi-camera/blob/9e8336d355116e251e4dc71a2dbbc60c20a28cbf/licenses.txt) specifies MIT for all scripts except `numlog.py`, which is GPLv3. SPi excludes `numlog.py` from its source selection, installers, reference material and distributions. Retain the upstream
[2020 MIT notice](apps/analysis/color/rpi-camera-MIT.txt).
The inventoried 2020 MIT image, geometry and gain-analysis tools retain that notice. The external historical checkout is outside the release.

The retained RATCV plot options in rgbxy-iratios.py and testlines.py carry the [2022 MIT notice](apps/analysis/color/ratcv-MIT.txt). Their [pinned source](https://github.com/kmiikki/ratcv/tree/a41f2e87fbcf4b8af4f7a2a85c99ce0732d3189c/python) identifies each original entrypoint.

Kim Miikki confirmed authorship and granted permission on 27 November 2026 to distribute the original `rgbmean-unit.py` under MIT in SPi. The [first BVI revision](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b/rgbmean-unit.py) preserves Git blob `ae64a5c57169d58f1081049bc16df12447307188`. That command was retired from the final SPi source and all installers. The grant and pinned historical source remain documented. Later BVI-specific changes have separate provenance.

The successive-frame MAD/MSD program is the mad-analysis/rgbxy-masd.py source
from Kim Miikki's pchip-onset-analysis, Git blob 6b84da6195e4d4c6c18b819695ca1d42b39bca29.
Retain its [2026 MIT notice](apps/analysis/color/pchip-onset-analysis-MIT.txt).
The [analysis guide](docs/testing/COLOUR_ANALYSIS.md) identifies SPi adaptations.

## External dependencies, not bundled libraries

Scientific Imaging does not need to redistribute an OS package or Python environment
merely because an application uses it. The proposed source release contains no
prebuilt FFmpeg, OpenCV, Picamera2 or other third-party shared-library bundle.
Local generated ELF helpers/build trees are not source-release dependencies.

| Dependency / use | License family / owners | Distribution implications |
|---|---|---|
| FFmpeg / FFprobe and libav* | FFmpeg developers; LGPL-2.1-or-later by default, GPL applies to builds enabling GPL parts; some configurations are nonredistributable | Inspect the exact build flags and library set before any future binary distribution. Preserve matching-source/license obligations; no blanket binary redistribution approval is given. |
| libcamera | libcamera contributors; predominantly LGPL-2.1-or-later, per-file exceptions | Supplied by the target camera stack. Inspect the actual package when distributing binaries; keep its notices. |
| Picamera2 | Raspberry Pi Ltd and contributors; BSD-2-Clause | External Pi Python/camera-stack dependency, not relicensed as MIT. |
| OpenCV | OpenCV contributors; Apache-2.0 for modern releases (older releases may use BSD terms) | Verify the installed version and enabled third-party codec/backend licenses. Python cv2 is not the C++ SDK. |
| NumPy / SciPy / Matplotlib | Respective developers; BSD-style licenses for NumPy/SciPy, Matplotlib's PSF-based license and bundled notices | External analysis dependencies; retain the exact distribution's notices if later bundled. |
| Pillow | Pillow contributors; PIL / MIT-CMU terms (verify the exact installed release) | External image I/O dependency; retain license/notices when redistributing. |
| PyAV | PyAV developers; BSD-3-Clause, plus separately licensed FFmpeg libraries | Required by RPi Full; importing PyAV does not erase FFmpeg obligations. |
| Boost.Program_options | Boost contributors; Boost Software License 1.0 | External C++ dependency; retain applicable notices if later bundled. |
| JPEG / TIFF / PNG / Exif / DRM / X11 / epoxy | Respective projects and contributors; package-specific licenses | External build/runtime dependencies. Consult the exact package's copyright/license records; no single MIT label is assigned to this set. |
| Qt / TFLite / Hailo / IMX500 and model assets | Optional backend/SDK/model-specific terms | Disabled in the selected preview profile. External optional SDKs/models are not supplied or approved for redistribution by this source release. |

Project-specific `packet_bridge`, `ffv1_crc` and optional `storage_native` are
compiled from included C sources against a selected external SDK. No generated
helper binary is selected for this source release. Building/linking and later
redistributing helpers or shared libraries requires respecting the actual SDK's
terms; keeping a dependency external does not authorize a future binary bundle.

## References

- [rpicam-apps upstream license](https://github.com/raspberrypi/rpicam-apps/blob/main/license.txt)
- [FFmpeg legal/build guidance](https://ffmpeg.org/legal.html)
- [libcamera license](https://docs.libcamera.org/master/#licensing)
- [Picamera2 license](https://github.com/raspberrypi/picamera2/blob/main/LICENSE)
- [OpenCV license](https://opencv.org/license/)
- [NumPy license](https://numpy.org/doc/stable/license.html)
- [SciPy license](https://github.com/scipy/scipy/blob/main/LICENSE.txt)
- [Matplotlib license](https://matplotlib.org/stable/project/license.html)
- [Pillow license](https://github.com/python-pillow/Pillow/blob/main/LICENSE)
- [PyAV license](https://github.com/PyAV-Org/PyAV/blob/main/LICENSE.txt)
- [Boost Software License](https://www.boost.org/users/license.html)

Use the exact vendored/installed version and its per-file notices as evidence;
upstream main-branch documents do not silently change a locally supplied license.

The additional colour, histogram and RGB smoothing scripts
from rpi-camera share its 2020 MIT notice.

Kim Miikki wrote `rgb-der.py` on a Raspberry Pi. Joni Kurki later used it
in his master's thesis and preserved the script in his
[BVI Nucleation Pipeline repository](https://github.com/Kurkijoni/bvi-nucleation-pipeline).
The [first commit on 13 February 2025](https://github.com/Kurkijoni/bvi-nucleation-pipeline/commit/8a56b7b04dd9cbd4bddf22aa532eac4e121caf5b)
credits Miikki's prior work. The [archived upstream file](https://github.com/Kurkijoni/bvi-nucleation-pipeline/blob/d8cdd423a866f331a737ee3c2573692f5756d741/rgb-der.py)
has SHA-256 `90451367be007a680537a991f29f1f43819ef6dbbcdd24c4e4c539742301c7da`.

On 27 November 2026, Kim Miikki confirmed his original authorship and granted
permission to publish the original and updated `rgb-der.py` under the MIT
license as part of Scientific Imaging Suite. The installed script carries
the copyright notice, SPDX identifier and full MIT terms. SPi's existing
time-column conversion and input validation changes are preserved.

The original mgiprofile R package is by Kim Miikki (2025, MIT + file LICENSE);
its unmodified source distribution is retained in reference/mgiprofile.
