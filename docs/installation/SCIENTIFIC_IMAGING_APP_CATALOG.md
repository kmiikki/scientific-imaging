# Installable Scientific Imaging commands

This list reflects the current `apps/` entrypoints, not acceptance of every application. Select commands with repeated `--app NAME` arguments.

| Command | Location and environment | Source |
|---|---|---|
| `build_maps.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/analysis/image/build_maps.py` |
| `imgprof.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/analysis/image/imgprof.py` |
| `video-rescale.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/analysis/video/video-rescale.py` |
| `video-retime.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/analysis/video/video-retime.py` |
| `video-timing.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/analysis/video/video-timing.py` |
| `awbcal-usb.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/calibration/awb/awbcal-usb.py` |
| `awbgains-rpi.py` | bin-rpi / rpi | `apps/calibration/awb/awbgains-rpi.py` |
| `compare_awb.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/calibration/awb/compare_awb.py` |
| `ct-hysteresis-usb.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/calibration/awb/ct-hysteresis-usb.py` |
| `ct-settling-usb.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/calibration/awb/ct-settling-usb.py` |
| `ct-sweep-usb.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/calibration/awb/ct-sweep-usb.py` |
| `plot_awb.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/calibration/awb/plot_awb.py` |
| `camera-config.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/calibration/camera-characterization/camera-config.py` |
| `campreview-usb.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/calibration/camera-characterization/campreview-usb.py` |
| `csv2json.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/calibration/camera-characterization/csv2json.py` |
| `wb-format-compare.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/calibration/camera-characterization/wb-format-compare.py` |
| `wb-settling-scan.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/calibration/camera-characterization/wb-settling-scan.py` |
| `wb-step-response.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/calibration/camera-characterization/wb-step-response.py` |
| `autoexp-rpi.py` | bin-rpi / rpi | `apps/calibration/exposure/autoexp-rpi.py` |
| `autoexp-usb.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/calibration/exposure/autoexp-usb.py` |
| `roi-sharpness-rpi.py` | bin-rpi / rpi | `apps/calibration/focus/roi-sharpness-rpi.py` |
| `cam-imgcheck` | bin-rpi / rpi | `apps/capture/rpi/cam-imgcheck/cam-imgcheck.py` |
| `camera-rpi.py` | bin-rpi / rpi | `apps/capture/rpi/camera-rpi.py` |
| `campreview-rpi.py` | bin-rpi / rpi | `apps/capture/rpi/campreview-rpi.py` |
| `tlcam-rpi.py` | bin-rpi / rpi | `apps/capture/rpi/tlcam-rpi.py` |
| `vrecorder-full-rpi.py` | bin-rpi / rpi | `apps/capture/rpi/vrecorder-full-rpi.py` |
| `vrecorder-le-rpi.py` | bin-rpi / rpi | `apps/capture/rpi/vrecorder-le-rpi.py` |
| `camera-usb.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/capture/usb/camera-usb.py` |
| `tlcam-usb.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/capture/usb/tlcam-usb.py` |
| `vrecorder-playback.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/capture/usb/vrecorder-playback.py` |
| `vrecorder-usb.py` | bin / Ubuntu science + two native helpers built with the same SDK | `apps/capture/usb/vrecorder-usb.py` |
| `vrecorder_le.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/capture/usb/vrecorder_le.py` |
| `ptbatch.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/geometry/perspective/ptbatch.py` |
| `ptransform_extended.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/geometry/perspective/ptransform_extended.py` |
| `vid2pic.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/media/video-to-images/vid2pic.py` |
| `roi-info.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/roi/analysis/roi-info.py` |
| `roi-camera-rpi.py` | bin-rpi / rpi | `apps/roi/editor/roi-camera-rpi.py` |
| `roi-camera-usb.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/roi/editor/roi-camera-usb.py` |
| `roi-select-ar.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/roi/editor/roi-select-ar.py` |
| `roi-select.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/roi/editor/roi-select.py` |
| `roiapps.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/roi/editor/roiapps.py` |
| `roi-autocrop.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/roi/extraction/roi-autocrop.py` |
| `roi-crop.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/roi/extraction/roi-crop.py` |
| `roi-ini2json.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/roi/extraction/roi-ini2json.py` |
| `roi-margins.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/roi/extraction/roi-margins.py` |
| `roi-pad-v2.py` | bin / lab314 (Pi), science (Ubuntu) | `apps/roi/extraction/roi-pad-v2.py` |
| `cam-preview` | bin-rpi / native, optional, libcamera 0.8 build + IMX477 PASS | `platform/raspberry-pi/cam-preview/rpicam-apps` |

## Limits

There are 47 components: 46 Python commands and one optional C++ component.
USB Full helpers are packaged on Ubuntu using the selected Science SDK.
Raspberry Pi USB Full has not passed hardware/ABI qualification. A bounded
libcamera 0.8 build and IMX477 preview passed; this does not broaden other
applications' acceptance limits.

The installer lists general entrypoints by source inspection. The three `ct-*`
diagnostics currently require Windows/DirectShow at runtime even though the Linux
catalog discovers them. Use their source commands on Windows; listing them does
not establish Linux camera support. Windows LE also has a source-based workflow.

Historical sources, Windows-specific entrypoints, tests, probes, developer tools
and support modules are not additional installation commands. `superres`/`sres`
are modules rather than standalone CLIs. The original apps/shared structure is
copied into each versioned lib payload to preserve dynamic imports; this favors
compatibility over size optimization without introducing another shared runtime.

Pi applications are restricted to Raspberry Pi OS Trixie by the controller.
General commands are listed on both installer hosts, subject to their own runtime
requirements. Only specifically tested applications have functional acceptance;
the complete catalogue has not undergone hardware acceptance.
