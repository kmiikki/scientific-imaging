# Scientific Imaging platform matrix

A check mark identifies an installable command. Pi 4 and Pi 5 use the same software selection. Physical results below are dated 27 November 2026 unless marked historical. The tr2 desktop had one IMX708. A separate bench had an IMX477 and an IMX708 NoIR. Each model, camera unit, optics, illumination and display path has its own acceptance scope. See the [historical inventory](../testing/HISTORICAL_INVENTORY.md) for the 26 additions, three retired progressive graph generators and the revised ROI and prompt interfaces.

Scientific Imaging 1.2.3 contains 81 cataloged commands. Raspberry Pi OS
offers 76 standard commands and the optional native `cam-preview`, for 77
available commands. Ubuntu selects 67 and Windows selects 63. The version
column describes the current catalog. The physical evidence describes the
documented earlier builds and hardware configurations. Extended hardware
qualification is deferred for this release. The [analysis guide](../testing/COLOUR_ANALYSIS.md)
covers scientific inputs and workflows.

| Platform | OS, runtime and camera API | Physical qualification |
|---|---|---|
| Pi 5 | Raspberry Pi OS Trixie 64-bit, CSI Picamera2 and system libcamera via /opt/rpi, general tools and USB/V4L2 via /opt/lab314 | Two Pi 5 hosts passed install and diagnostics for all 43 commands in the earlier pilot (4 KiB and 16 KiB kernel pages). Reinstall, update, bulk removal and user-data preservation verified. CSI stills, timelapse, Cam-imgcheck ROI and short Full/LE videos verified. tr2 also passed two ELP USB/V4L2 still/timelapse/LE sequences at 640×480 MJPG/10 fps; the second used a white card at approximately 40 cm. The operator confirmed this ELP has manual focus only and left it unadjusted. Its optical focus remains unverified. The separate CSI bench had no UVC device. |
| Pi 4 | Same Trixie ARM64 entrypoints and environment split | Physical board, CSI, USB, display, installation and performance verification pending. These checks are deferred for 1.2.3. |
| Ubuntu | Ubuntu Linux, existing Scientific Python science environment, USB via V4L2 | Niobium, Ubuntu 24.04.5 x86-64. The earlier 33-command pilot installed, diagnosed, reinstalled, updated and removed in a user-owned prefix. Two physical USB capture sequences used 32e4:5234 at 640×480 MJPG/10 fps. Other distributions remain open. |
| Windows | Windows x64, existing Scientific Python science environment, DirectShow for supported UVC tools | Historical Windows 11 DirectShow LE hardware results on ELP and LifeCam. Linux-hosted Windows installer and application regressions passed. Native Windows installation, PowerShell 5.1, NTFS lifecycle and current camera acceptance are pending. |

In the earlier pilot, 311 application tests passed on tr2, including camera doubles, real codecs and calibration/ROI tests. The Pi installer passed 36 tests with one expected skip. Ubuntu passed all 37 installer tests and the qualified Linux USB run passed 1,796 tests and 260 subtests. The Windows-focused Linux run passed 79 application regressions and 11 installer lifecycle tests. PowerShell 7.4.6 parsing and argument forwarding passed on Linux.

Versions come from the application catalog. The package manifest identifies all helper sources. Python and executable requirements below use their import or command names. Consult the installation plan for effective interpreter and dependencies.

| Command | Version or source | Pi 4/5 | Ubuntu | Windows | Dependencies and camera API | Physical observations, software verification and pending checks |
|---|---|---|---|---|---|---|
| spi | 1.2.3 | ✓ | ✓ | ✓ | System Python on Linux, managed Science Python on Windows | The menu reads installed application records and launches the supported commands with their managed runtimes. |
| spi-docs | 1.2.3 | ✓ | ✓ | ✓ | System Python or managed Science Python, optional system PDF viewer | Installed manuals are available offline. The launcher prints the local paths during SSH and headless sessions. Native Windows desktop verification is pending. |
| mgiprofile.py | 1.0 | ✓ | ✓ | ✓ | cv2, matplotlib, numpy | Compute full-precision column means on a 0–1 scale and a position-by-frame matrix. |
| rgb-der.py | 1.0.0 | ✓ | ✓ | ✓ | matplotlib, numpy, pandas | Calculate time derivatives of BW and RGB from a timed RGBmean series. |
| rgb-histograms.py | 1.0.1 | ✓ | ✓ | ✓ | cv2, matplotlib, numpy | Count RGB and OpenCV luminance bins in the image series. |
| rgb-iratios.py | 1.0.1 | ✓ | ✓ | ✓ | matplotlib, numpy | Measure channel ratios over time from RGBmean data. |
| rgb-scatter.py | 1.0.1 | ✓ | ✓ | ✓ | matplotlib, numpy | Plot RGBmean values against frame number or time. |
| rgb-sgraph.py | 1.0.0 | ✓ | ✓ | ✓ | matplotlib, numpy, scipy | Smooth an RGB time series with a moving average or Savitzky–Golay filter. |
| rgbinfo.py | 1.0 | ✓ | ✓ | ✓ | cv2, numpy | Report channel and equal-weight BW means in DN and as fractions of 255. |
| rgbmean.py | 1.2.0 | ✓ | ✓ | ✓ | cv2, matplotlib, numpy | Measure per-image R, G, B and unweighted BW means. |
| rgbratio.py | 1.0.1 | ✓ | ✓ | ✓ | matplotlib, numpy | Compare two matched RGBmean time series by channel. |
| rgbxy-iratios.py | 1.1.2 | ✓ | ✓ | ✓ | matplotlib, numpy | Calculate internal channel ratios from an RGBXY profile. |
| rgbxy-masd.py | 1.0.0 | ✓ | ✓ | ✓ | matplotlib, numpy, pandas | Measure channel-wise mean absolute and mean squared differences between consecutive profiles. |
| rgbxy-peaks.py | 1.0.2 | ✓ | ✓ | ✓ | matplotlib, numpy, scipy, sklearn | Measure peaks, valleys and their areas in RGBXY profiles. |
| rgbxy.py | 2.1.1 | ✓ | ✓ | ✓ | cv2, matplotlib, numpy | Measure column and row means in saved image coordinates. |
| build_maps.py | 1.0.0 | ✓ | ✓ | ✓ | cv2, numpy, pandas | File/analysis workflow. See platform pilot checks |
| imgprof.py | 1.0.0 | ✓ | ✓ | ✓ | cv2, matplotlib, numpy, pandas | File/analysis workflow. See platform pilot checks |
| video-rescale.py | 0.1 | ✓ | ✓ | ✓ | ffmpeg, ffprobe | File/analysis workflow. See platform pilot checks |
| video-retime.py | 1.0 | ✓ | ✓ | ✓ | ffmpeg, ffprobe, mkvmerge | File/analysis workflow. See platform pilot checks |
| video-timing.py | 1.2 | ✓ | ✓ | ✓ | matplotlib, ffprobe | Ubuntu installed command analyzed the physical LE recording. |
| awbcal-usb.py | 0.18.1 | ✓ | ✓ | — | cv2, matplotlib, numpy, scipy, v4l2-ctl, V4L2 | Historical V4L2 0.12 gray-card trial recorded a 1920×1080 MJPG calibration. Repeat the calibration with the installed version on each camera. |
| awbgains-rpi.py | 0.4.4 | ✓ | — | — | cv2, libcamera, matplotlib, numpy, picamera2, scipy, tkinter, PIL, CSI | tr2 Manfrotto Lastolite white/gray calibration card, 30 ms and gain 2. Two calibrated trials each had 10 fresh verification frames. Selected R/B 1.779141/2.313547, D 0.200, zero saturated ROI pixels. Both trials stopped at the noise/drift limit. Values apply only to that unit and lighting. |
| compare_awb.py | 1.0.0 | ✓ | ✓ | ✓ | Python standard library / bundled helpers | File/analysis workflow. See platform pilot checks |
| ct-hysteresis-usb.py | 0.2 | — | — | ✓ | cv2, matplotlib, numpy, Windows: powershell, ffmpeg, DirectShow | DirectShow diagnostics, camera-specific repeat required. |
| ct-settling-usb.py | 0.2 | — | — | ✓ | cv2, matplotlib, numpy, Windows: powershell, ffmpeg, DirectShow | DirectShow diagnostics, camera-specific repeat required. |
| ct-sweep-usb.py | 0.2 | — | — | ✓ | cv2, matplotlib, numpy, Windows: powershell, ffmpeg, DirectShow | DirectShow diagnostics, camera-specific repeat required. |
| plot_awb.py | 1.0.0 | ✓ | ✓ | ✓ | matplotlib, numpy, scipy | File/analysis workflow. See platform pilot checks |
| camera-config.py | 1.0.1 | ✓ | ✓ | ✓ | optional V4L2/udev or visible camera API | Config editing portable. Discovery and controls depend on the OS backend |
| campreview-usb.py | 0.11.1 | ✓ | ✓ | — | cv2, numpy, v4l2-ctl, V4L2 | Installed and diagnosed on Linux. Standalone live preview and operator assessment pending in this pilot. |
| csv2json.py | 0.1 | ✓ | ✓ | ✓ | Python standard library / bundled helpers | File/analysis workflow. See platform pilot checks |
| wb-format-compare.py | 1.0.0 | ✓ | ✓ | — | cv2, numpy, v4l2-ctl, V4L2 | Historical V4L2 comparison recorded 11 CT points at 1920×1080, YUYV/5 fps and MJPG/30 fps. Installed-payload device repeat pending. |
| wb-settling-scan.py | 1.0.0 | ✓ | ✓ | — | cv2, numpy, v4l2-ctl, V4L2 | Historical V4L2 1920×1080 MJPG/30 fps settling scan covered 11 CT points and discard counts 6–10. Installed-payload device repeat pending. |
| wb-step-response.py | 1.0.0 | ✓ | ✓ | — | cv2, numpy, v4l2-ctl, V4L2 | Historical V4L2 CSV contains frame times and measured RGB after CT changes, including 2000→6500 K. Installed-payload device repeat pending. |
| autoexp-rpi.py | 1.1.2 | ✓ | — | — | cv2, libcamera, matplotlib, numpy, picamera2, PIL, CSI | tr2, measured WB, 8 fps, 640×360 ROI. Independent verification passed at RGB 127.76 (target 127.5), requested/reported 42,906/42,905 µs. On the other bench neither sensor reached target under its test lighting. IMX708 maximum remains open. |
| autoexp-usb.py | 0.13.2 | ✓ | ✓ | — | cv2, matplotlib, numpy, PIL, v4l2-ctl, V4L2 | Historical V4L2 0.11 target-80 run at 1920×1080 MJPG ended OK with 17 evaluations including verification. Repeat the workflow with the installed version on each camera. |
| roi-sharpness-rpi.py | 1.5.1 | ✓ | — | — | cv2, libcamera, numpy, picamera2, CSI | tr2 IMX708, operator-selected ROI. The software sweep requested and read back 1.720 D. Three PNGs at each of four positions verified an optical change. At 1.0→1.72 D, median Laplacian variance rose 1899→3520 and Tenengrad 5571→6197. Tenengrad was slightly higher at 2.22 D. IMX477 mechanical rail sweep pending. |
| cam-imgcheck | 0.3.0 | ✓ | — | — | cv2, libcamera, numpy, picamera2, PIL, CSI | Phase 1 hardware and UI evidence is in the [acceptance report](../testing/PHASE_1_ACCEPTANCE.md). Historical 0.1.4 CSI selection and LIVE test details are in the [hardware guide](../../apps/capture/rpi/cam-imgcheck/source/docs/cam-imgcheck/LAITETESTIT.md). SPi 0.1.3, tr2 IMX708: 3/3 one-shot searches reached Focused and 3/3 locks verified the terminal frame’s lens position in Manual mode. All six captures had higher ROI Laplacian variance and Tenengrad than the 12 D reference. The separate IMX708 NoIR bench awaits a 0.1.3 retest. With 0.1.2 both benches saved actual ROI PNGs. Headless IMX477 13/13, IMX708 NoIR 14/16 (single AF and AF lock failed). tr2 operator confirmed displayed references at 10/30 ms, default R/B. 10 ms inconclusive, 30 ms within digital thresholds. Calibrated Lastolite-card observation had only 17 DN contrast (gate 24), no clipping; mean gray difference was 2.666 DN, two limits exceeded, inconclusive chart. One operator-confirmed contrasting scene with measured R/B, 42,906 µs, gain 2 and manual 1.0 D passed all nine digital limits (reference/still p05/p95 both 9/201, mean gray difference 0.135 DN, largest RGB mean difference 0.860 DN, pixelwise p95 10 DN, limit 16). Optical focus was not established in this pair. With 0.1.2 a subsequent tr2 one-shot AF remained Scanning; 0.1.3 passed the retest described above. |
| camera-rpi.py | 1.1.2 | ✓ | — | — | cv2, libcamera, numpy, picamera2, PIL, CSI | Phase 1 tested on IMX708 (tr2). Earlier still and metadata tests also used IMX477 and IMX708 NoIR. [Phase 1 results](../testing/PHASE_1_ACCEPTANCE.md) |
| campreview-rpi.py | 1.1.1 | ✓ | — | — | cv2, libcamera, numpy, picamera2, CSI | 50 automated tests passed. On tr2, X11 reported a 1067×800 window for a 4:3 stream and a 450×800 window for a 90° portrait stream. Both were interrupted after observation and the camera reopened. Full operator FOV/rotation assessment pending. |
| tlcam-rpi.py | 1.0.3 | ✓ | — | — | cv2, libcamera, numpy, picamera2, PIL, CSI | [Phase 2 IMX708 results and IMX477 acceptance procedure](../testing/PHASE_2_ACCEPTANCE.md). Earlier short physical sequences on both benches. tr2 fixed exposure, measured WB and 1.0 D lens yielded 3 verified 1280×720 PNGs, ON_TIME, sensor intervals 1.999770/1.999768 s. Card ROI means 127.400–127.423 DN, zero clipped channel samples. The operator confirmed the first headless trial was stationary. It saved four scheduled frames with zero triggers as expected. With the local X11 preview and visible hand motion, the detector measured 18.6923% against a 4% threshold over 0.373473 s. The event log contains one initial trigger and three retriggers. The run reached its seven-frame limit with zero failures or drops. |
| vrecorder-full-rpi.py | 0.1.1 | ✓ | — | — | av, cv2, libcamera, numpy, picamera2, ffmpeg, ffprobe, CSI | Three sensor/host pairings produced 31-frame 640×480 FFV1 clips on ext4, each fully decoded. tr2 integrity clean. Full-rate long captures and physical recording ROI remain open. |
| vrecorder-le-rpi.py | 1.0.1 | ✓ | — | — | av, cv2, libcamera, numpy, picamera2, ffmpeg, ffprobe, CSI | Both Pi hosts, all three sensor/host pairings produced fully decoded 31-frame FFV1 clips. tr2 reported zero queue drops and limited slice-CRC coverage. |
| camera-usb.py | 0.3.8 | ✓ | ✓ | ✓ | cv2, numpy, PIL, Linux: v4l2-ctl, Windows: powershell, ffmpeg, V4L2 / DirectShow | Pi 5 tr2 and Ubuntu each passed two independent 32e4:5234 runs, each saving a PNG with a successful reopen. On Ubuntu, the first manual-exposure scene was dark. The auto-exposure run had measurable contrast. Earlier ELP still/readback checks retained. |
| tlcam-usb.py | 0.5.7 | ✓ | ✓ | ✓ | cv2, numpy, PIL, Linux: v4l2-ctl, Windows: powershell, ffmpeg, V4L2 / DirectShow | Pi 5 tr2 and Ubuntu each passed two physical ELP runs, three numbered PNGs per run and zero failed/dropped. Windows installer capture awaits physical testing. |
| vrecorder-playback.py | 0.1.0 | ✓ | ✓ | ✓ | ffprobe | Installed and diagnosed on Linux. Independent FFprobe and FFmpeg decoding used for the current clips. |
| vrecorder-usb.py | 0.1.1 | — | ✓ | — | cv2, numpy, ffmpeg, ffprobe, v4l2-ctl, udevadm, /usr/bin/time, matching FFmpeg SDK and native helpers, V4L2 | Ubuntu physical 32e4:5234, two short 31-frame clips fully decoded, integrity clean. Earlier 1920×1200/120 Full CRC anomaly and long-run integrity remain open. |
| vrecorder_le.py | 0.1.2 | ✓ | ✓ | ✓ | cv2, numpy, Linux: ffmpeg, ffprobe, v4l2-ctl, udevadm, Windows: powershell, ffmpeg, ffprobe, V4L2 / DirectShow | Two runs each on Pi 5 tr2 and Ubuntu with ELP 32e4:5234. All four 30-frame FFV1 videos decoded and retained the documented limited CRC warnings. Historical Windows 11 ELP/LifeCam A–I across sessions. Delivered high-rate FPS below advertised modes. |
| ptbatch.py | 1.0.0 | ✓ | ✓ | ✓ | cv2, numpy | File/analysis workflow. See platform pilot checks |
| ptransform_extended.py | 1.0.0 | ✓ | ✓ | ✓ | cv2, numpy | File/analysis workflow. See platform pilot checks |
| vid2pic.py | 1.2.1 | ✓ | ✓ | ✓ | ffmpeg, ffprobe | The FFV1 LE and Full comparison covers extracted PNG order, pixels, frame timestamps and downstream quantitative analysis. See the [media inventory](../testing/HISTORICAL_MEDIA.md). |
| roi-info.py | 1.0.0 | ✓ | ✓ | ✓ | Python standard library / bundled helpers | Ubuntu installed help and changed-payload update verified; obsolete version removed and foreign files preserved. |
| roi-camera-rpi.py | 1.0.2 | ✓ | — | — | cv2, libcamera, numpy, picamera2, PIL, CSI | 94 automated ROI tests passed. On tr2 the live mouse selection saved four files. The saved crop matched the full-frame pixels exactly. Cam-imgcheck loaded the same roi.json, reported source origin (539,465) and extent 274×174, and saved a matching 274×174 ROI image. |
| roi-camera-usb.py | 1.0.2 | ✓ | ✓ | ✓ | cv2, numpy, PIL, Windows: powershell, ffmpeg, V4L2 / DirectShow | Installed and diagnosed on Linux. Repeat the standalone live selection, save and geometric checks with each USB camera. |
| roi-select-ar.py | 0.17.0 | ✓ | ✓ | ✓ | cv2, numpy | FFmpeg and FFprobe are required for video input; image-only use does not need them. |
| roi-select.py | 1.0.0 | ✓ | ✓ | ✓ | cv2, numpy | Tk can supply display geometry; HighGUI requires a graphical session. |
| roiapps.py | 1.0.0 | ✓ | ✓ | ✓ | Python standard library / bundled helpers | Menu needs the selected child commands. Some historical menu names lack a supplied command |
| roi-autocrop.py | 1.0.0 | ✓ | ✓ | ✓ | cv2, numpy | File/analysis workflow. See platform pilot checks |
| roi-crop.py | 1.0.0 | ✓ | ✓ | ✓ | cv2, numpy | File/analysis workflow. See platform pilot checks |
| roi-ini2json.py | 1.1 | ✓ | ✓ | ✓ | Python standard library / bundled helpers | File/analysis workflow. See platform pilot checks |
| roi-margins.py | 1.0.0 | ✓ | ✓ | ✓ | cv2, numpy | File/analysis workflow. See platform pilot checks |
| roi-pad-v2.py | 1.0.0 | ✓ | ✓ | ✓ | cv2, numpy | File/analysis workflow. See platform pilot checks |
| awbgains-hypom.py | 1.1.0 | ✓ | ✓ | ✓ | numpy, scipy | Compare corresponding red and blue gains from two repeated calibration methods. |
| awbgains-ksanalysis.py | 1.1.0 | ✓ | ✓ | ✓ | matplotlib, numpy, scipy | Compute all pairwise gain distances, histograms and the two-sample Kolmogorov-Smirnov test. |
| awbgains-normality.py | 1.1.0 | ✓ | ✓ | ✓ | numpy, scipy, matplotlib, seaborn, statsmodels | Run separate red/blue Shapiro-Wilk tests and the original descriptive interval and diagnostic plots. |
| awbgains-plotter.py | 1.1.0 | ✓ | ✓ | ✓ | numpy, scipy, matplotlib | Compare gain-pair scatter and marginal mean confidence intervals for equal-length trial subsets. |
| bw-rgbcombine.py | 1.0.1 | ✓ | ✓ | ✓ | cv2, numpy | Reconstruct color images from single-channel BWR, BWG and BWB planes. |
| bw-rgbsplit.py | 1.0.1 | ✓ | ✓ | ✓ | cv2, numpy | Export the BWR, BWG and BWB single-channel planes at their original depth. |
| calen.py | 1.0.0 | ✓ | ✓ | ✓ | cv2, numpy, matplotlib, scipy | Measure horizontal and vertical separations using Savitzky-Golay edge profiles. |
| calscale.py | 1.0.1 | ✓ | ✓ | ✓ | cv2, numpy, matplotlib, scipy | Determine pixels per physical unit from periodic peaks in an image projection. |
| fiberangle.py | 1.0.0 | ✓ | ✓ | ✓ | numpy, cv2, matplotlib, scipy, sklearn | Trace a bright or dark fiber across columns and measure the fitted spline tangent, length and area. |
| filesampler.py | 1.0.0 | ✓ | ✓ | ✓ | Python standard library | Sample sequential image files at a chosen interval, retaining or renumbering filenames. |
| frame2images.py | 1.0.0 | ✓ | ✓ | ✓ | cv2, numpy | Place saved images on a colored fixed-size frame with controlled opacity. |
| grayness.py | 1.0.2 | ✓ | ✓ | ✓ | cv2, numpy, matplotlib | Compare three channel count distributions and plot their pairwise differences. |
| levels-batch.py | 1.0.0 | ✓ | ✓ | ✓ | cv2, numpy | Adjust input and output levels and gamma in each channel of saved images. |
| pics2png.py | 1.0 | ✓ | ✓ | ✓ | PIL | Convert Pillow-readable still images to PNG files. |
| pitch.py | 1.1 | ✓ | ✓ | ✓ | cv2, numpy, matplotlib, scipy | Measure horizontal or vertical pitch in a single image or an image series. |
| resize-batch.py | 1.0.0 | ✓ | ✓ | ✓ | cv2 | Resize images by a selected axis using bicubic interpolation. |
| rgbcombine.py | 1.0.1 | ✓ | ✓ | ✓ | cv2, numpy | Recombine R-, G- and B- color images, zero-filling missing channels. |
| rgbsplit.py | 1.0.1 | ✓ | ✓ | ✓ | cv2, numpy | Export tint-isolated RGB channels and weighted grayscale from PNG/JPG images. |
| testlines.py | 1.1.1 | ✓ | ✓ | ✓ | numpy, cv2, matplotlib | Generate a controlled RGB line pattern on an image and export reference difference profiles. |
| cam-preview | 0.2.4 | ✓ | — | — | C++20, Meson/Ninja, libcamera-dev, DRM/X11/EGL and image SDKs, CSI | Optional on Raspberry Pi OS. The earlier pilot offered 74 standard commands and 75 with the native preview. Bench Meson build and diagnostics passed. On tr2/IMX708 the native EGL preview with a 4.5 s timeout exited 0 after displaying 127 frames with zero drops. Earlier Pi 5/IMX477 X11/EGL display passed on libcamera 0.8. See the [native preview hardware results](NATIVE_PREVIEW.md) for the tested modes, display paths and acceptance limits. |

The sres and superres modules ship with the image-analysis source. They have no separate installed command. USB Full and its native FFmpeg helpers target Ubuntu. CSI Full uses its own Pi adapter and a persistent ext4 destination. The experimental Linux storage backend has additional ABI, ext4 and recovery qualification requirements.

Historical application results, changed behavior, new installer tests and open measurements are recorded in the [physical test guide](../testing/MULTIPLATFORM_PILOT.md). The [Linux dependency guide](TRIXIE_BUILD_DEPENDENCIES.md) gives the complete native build prerequisites. The [Windows guide](WINDOWS_INSTALLATION.md) covers the installed launcher and Science runtime.
