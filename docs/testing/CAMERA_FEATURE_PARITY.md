# Camera acquisition feature parity

This audit compares the [legacy still camera](https://github.com/kmiikki/rpi-camera/blob/master/python/camera.py)
and [legacy Pi timelapse](https://github.com/kmiikki/rpi-camera/blob/master/python/tlpicam.py)
with the Scientific Imaging 1.2.1 baseline at commit
`5ad07b8ccc6b39931353dda763cf1bea0b798399` and the 1.2.2 capture paths.
The legacy still program configured `raspistill`. It read the first line of
`artist.txt` and wrote that value to IFD0 Artist and Copyright. The legacy
timelapse used PiCamera continuous capture at a fixed 1 FPS and recorded
delayed frames. Neither source audit nor its reports establish every EXIF
field that the old camera stack wrote.

| Legacy behaviour | Classification | Scientific Imaging 1.2.2 |
| --- | --- | --- |
| Numbered files, starting number and digit limit | Preserved | Still and timelapse capture retain their established number, prefix and overflow policies. |
| Naming and directory selection | Preserved | Both capture families retain prefixes and optional dated directories. Portable snapshots refer to files from within the dataset. |
| JPEG quality and supported resolution | Preserved | Existing quality controls and selected camera modes remain. Encoding still uses the selected format once. |
| Automatic and manual exposure | Preserved | Picamera2 uses integer-microsecond controls and verifies actual readback. UVC capture preserves negotiated controls and backend-specific limits. |
| Analogue/digital gain and ISO use | Improved | Reported gains travel with the frame when available. Any gain-based ISO setting remains a request, and the EXIF ISO tag is used only for a reported sensor sensitivity. |
| Automatic/manual white balance and colour gains | Preserved | Existing operator controls and measurement records remain. Same-request values are embedded when supplied by Picamera2. |
| Preview and capture actions | Improved | Current controls retain live preview, review/freeze, capture, start and quit behaviours. Pi timelapse offers adjustment of the preview cadence independently of the measurement interval. |
| Artist and Copyright | Missing regression, restored | Working-directory `artist.txt` is an optional Artist fallback. Configured or CLI Artist and Copyright may differ. The compatibility switch reuses Artist for Copyright. |
| Exposure in a standalone saved still | Missing regression, restored | Pi capture embeds actual exposure, gains and sensor timing from the request that supplied the pixels. USB UVC permits host frame receipt and independent control observation. |
| Timing and camera-settings records | Improved | Scheduled timing, captured-frame metadata, settings, readback and integrity results remain available. Retained checksums cover final file bytes. |
| Camera-source ROI and still/preview capture | Preserved | ROI geometry and live/legacy selection remain. Saved live camera FOV and ROI PNGs carry matching acquisition metadata and their own dimensions. |
| Fixed PiCamera source FPS and raspistill subprocess | Intentionally replaced | Picamera2 provides the continuously configured request streams. Current sensor FPS and exposure limits govern capture. |
| Legacy relay power cycling and legacy sharpening/DRC options | Outside current scope | The supported persistent-session workflow and documented libcamera controls govern the current capture path. |

## Installed acquisition inventory

| Entry points | Save path and coverage |
| --- | --- |
| `camera-rpi.py`, `tlcam-rpi.py` | Picamera2 same-request frame and metadata through the common JPEG/PNG encoder. Pi timelapse retains the full structured dataset alongside each image. |
| `cam-imgcheck` | Bundled version of the encoder for verified stills, frozen preview saves and verification reference PNGs. Reference and still observations come from their respective requests. |
| `camera-usb.py`, `tlcam-usb.py` | OpenCV/UVC frames through the common JPEG/PNG encoder. Receipt time and camera model are available. An aligned sensor timestamp and actual per-frame exposure/ISO/gains are unavailable from these backends. Motion evidence pairs also use the common encoder. |
| `roi-camera-rpi.py`, `roi-camera-usb.py` | Saved camera FOV and live ROI crop use the common PNG encoder. The Pi file-selector path also writes camera metadata on its derived crop. The standalone selector in the USB legacy file workflow still writes a crop without inherited acquisition fields. Its accompanying FOV holds the acquisition metadata. |
| `autoexp-rpi.py`, `autoexp-usb.py`, `awbgains-rpi.py` | Calibration verification or trial save paths produce PNG image evidence. Pi exposure and AWB measurements have frame-paired sensor data. USB exposure observations are separate from the sensor frame. The AWB comparison image is a derived composite using the original ROI sample. |
| `awbcal-usb.py`, `ct-hysteresis-usb.py`, `ct-settling-usb.py`, `ct-sweep-usb.py`, `wb-format-compare.py`, `wb-settling-scan.py`, `wb-step-response.py`, `roi-sharpness-rpi.py` | Calibration, plots or readback records. Plot PNGs are derived graphics. |
| `cam-preview`, `campreview-rpi.py`, `campreview-usb.py` | Preview-only entry points. Vendored upstream native still and RAW tools are outside the installed Scientific Imaging command catalog. |
| `vrecorder-full-rpi.py`, `vrecorder-le-rpi.py` | Persistent Pi camera, FFV1/MKV and synchronized sensor timing. Pi LE records per-request exposure and gains in its timestamps JSONL. Pi Full couples copied frames to request metadata and uses its sensor ledger for integrity. The recorder-specific recording and container metadata paths were reviewed. Expanded container attribution and portable cleanup of local path fields in recorder diagnostics remain open. |
| `vrecorder-usb.py`, `vrecorder_le.py` | FFV1/MKV with observed packet/recording timing and diagnostics. Exact per-frame exposure is unavailable from the active USB paths. Existing recorder summaries may retain camera selectors and configuration paths and should be treated as local diagnostics. |
| Legacy camera-characterization probes and unpublished Thermal Capture | Uninstalled diagnostic probes and unpublished camera acquisition work fall outside this release. Future published acquisition should adopt the same privacy and frame-association rules. |

USB Timelapse's standalone motion detector is evaluated in active motion
windows. Camera-program motion analysis is triggered by its scheduled or armed
phase. The Full USB recorder initializes the motion branch when detector
resources are configured, and the scoring worker requires an armed trigger.
Ordinary Pi timelapse and LE recorder captures do not use that motion analysis.

The implementation and portability contract is described in the
[camera measurement metadata architecture](../architecture/CAMERA_IMAGE_METADATA.md).
Synthetic acquisition tests cover frozen and fresh frames, actual exposure,
independent attribution, decoded dimensions, image checksums, portable
configuration identities and preservation of existing numbering. Physical and
long-duration evidence is recorded separately in the release acceptance record.
