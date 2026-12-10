# Scientific Imaging 1.2.2 verification

The reference is commit `5ad07b8ccc6b39931353dda763cf1bea0b798399`.
Scientific Imaging and the Linux installer advance from 1.2.1 to 1.2.2.
The component versions and previous source identifiers are in the
[application version table](../installation/APPLICATION_VERSIONS.md). Native
cam-preview remains 0.2.3. The 1.2.2 commit is the publication identity.
Local Thermal Capture, MI48 USB and migration work were kept outside the
isolated publication checkout.

## Issue disposition

| Issue | Status | Change and evidence |
|---|---|---|
| SPi10 | PASS | Real IMX708 desktop preview mapped before acquisition. Enter created the measurement, which recorded nine images. |
| SPi11 | PASS | The real window ID, position and 1100 × 619 size stayed the same across rate, pause and off/on changes. After Q the window unmapped and additional scheduled images were saved. Synthetic screenshots document the compact and help views. |
| SPi12 | DEFERRED | The historical reboot's cause remains undetermined. Multi-day operation and thermal equilibrium need separate measurements. |
| SPi13 | PASS / DEFERRED | Preview takes the lores stream and uses bounded display work. Motion analysis runs only when a scheduler rule needs it. Long-run resource and thermal tests remain open. |
| SPi14 | PASS | The repository root has `install.sh`, `update.sh`, `diagnose.sh` and `remove.sh`. Numbered scripts and noninteractive selectors use the same implementation. |
| SPi15 | PASS | The TTY menu prints suite/installer versions, platform, installed and available counts. Per-app details are in the list option. |
| SPi16 | PASS | Install, update, diagnostics and removal share selection and read-only planning. Existing CLI selectors and removal authorization remain enabled. |
| SPi17 | PASS | Ordinary operations omit development acceptance gates. Unsupported platform, missing dependency and integrity errors remain visible. |
| SPi18 | PASS / DEFERRED | Real microSD and controlled tmpfs measurements are recorded in the [installer report](INSTALLER_1_2_2.md). Automated tests verify managed ownership, hash checks, shared links, removal of one owner and staged rollback. Sudden power loss is deferred. |
| SPi19 | PASS | Human-readable operations report elapsed wall time from a monotonic clock and actual status counts. Long apply operations show completed stages or application counts. |
| SPi20 | PASS | `[` and `]` update the preview limit before Enter and during measurement, including paused and disabled preview. The GUI run continued on its two-second grid with no misses. |
| SPi21 | PASS | Console rows show the clock time, elapsed time and capture-to-save duration. Date changes, counts and stop reason are visible. The CSV and JSONL retain full timing precision. |
| SPi22 | PASS / DEFERRED | Short physical measurements distinguish sensor cadence, display rate and measurement intervals. Source controls remain unchanged. Controlled thermal equilibrium and wider sensor comparisons are deferred. |
| SPi23 | PASS / NOT TESTED | Same-request EXIF and XMP restored for supported still paths. The physical and synthetic checks below distinguish coverage by API and format. |
| SPi24 | PASS / NOT TESTED | New portable paths are dataset-relative. Deliberate corruption, moved sessions, copied images, a separate Linux user account and legacy Windows/POSIX path forms are covered. Native Windows dataset validation was not performed. |
| SPi25 | PASS / DEFERRED | The physical lifecycle runner exercised 55 raw Picamera2 cycles and 25 still-backend cycles. The 1,000-cycle test is deferred. |
| SPi26 | PASS | `reslog.py` and the separate text/plot analyzer support camera measurements and lifecycle checks. [Resource procedure](RESOURCE_MONITORING.md) |
| SPi27 | PASS / DEFERRED | Legacy controls and attribution were reviewed against the original project and previous Scientific Imaging versions. The [parity matrix](CAMERA_FEATURE_PARITY.md) records remaining format and API limitations. |

## Physical Raspberry Pi 5 and IMX708

One Raspberry Pi 5 was available. Card tr2 was active, with ext4 on
`mmcblk0p2`. tr1, tr2 and tr3 are rotating cards for the same board. This
test used a disposable prefix and disposable measurement directories. The
card image, kernel and system Scientific Imaging installation were not changed.

The CSI timelapse ran at 1920 × 1080 with mode 1 and a requested 15 fps source.
Reported FrameDuration was 66,656 µs in the saved frames, corresponding to
approximately 15.002 fps. A separate raw lifecycle probe measured 15.003 fps
from 45 consecutive sensor timestamps and a 66,664 µs median FrameDuration.
The measurement and display rates are independent of this camera source rate.

| IMX708 timelapse | Saved | Failed | Missed | Median capture + save | Median JPEG bytes | Actual EXIF exposure |
|---|---:|---:|---:|---:|---:|---:|
| 1 s, headless, requested manual 8 ms | 8 | 0 | 0 | 469.7 ms | 160,683 | 7.989 ms |
| 5 s, headless, AE | 3 | 0 | 0 | 511.1 ms | 217,658 | 35.753 ms |
| 1 s, headless, requested manual 20 ms | 3 | 0 | 0 | 442.4 ms | 196,886 | 19.987 ms |
| 2 s, desktop, manual 8 ms, key transitions | 9 | 0 | 0 | 470.5 ms | 162,364 | 7.989 ms |

The desktop run used requested limits of 2, 3 and 5 fps with live, paused,
off and closed states. It rendered 26 incoming live frames from first to last
live render over 16.32 seconds. The aggregate 1.53 live fps includes pauses,
transitions and capture work. It is not a steady-state rendering measurement.
A controlled SIGINT completed the existing image and stopped the run.
All 23 timelapse images decoded, matched their SHA-256 and matched their
recorded exposure by independent ExifTool inspection. Image numbering and
sensor timestamp ordering passed. The manual 8 ms set carries Unicode XMP
Creator and Copyright, and the other sets omit unset attribution.
The nine-image session passed verification after a directory move and rename
and from a different working directory. ExifTool retained camera model,
exposure and acquisition time on a JPEG copied out of the session. A check of
the test datasets' JSON, JSONL and CSV found no test-root paths. Camera RPi
1.1.1 independently recorded 19.987 ms and optional EXIF Artist/Copyright
in a physical JPEG and PNG. Cam-imgcheck 0.2.1 captured one verified PNG with
a reported 33.455 ms exposure. A relocated synthetic dataset was also read
successfully under a different local Linux account.

Three additional short desktop checks kept source mode, 1920 × 1080
resolution, nominal 8 ms exposure and the four-second interval fixed.
Each run configured one preview condition and saved three JPEGs. Medians
are from half-second logger snapshots over the full invocation, including
startup and saves. The runs began at different temperatures after the card
benchmarks and cannot establish thermal equilibrium or causality.

| Preview | Observed live fps | Median CPU, % of one core | Median system CPU, % | Median RSS | Temperature median / peak |
|---|---:|---:|---:|---:|---:|
| Off at launch | 0 | 2.0 | 1.25 | 186.2 MiB | 76.55 / 78.75 °C |
| Limit 1 fps | 0.986 | 6.0 | 2.01 | 270.3 MiB | 75.45 / 77.65 °C |
| Limit 5 fps | 3.946 | 10.0 | 3.03 | 271.0 MiB | 75.45 / 77.10 °C |

Firmware status was `0xe0000` during these checks. Current-state bits were
clear and historical bits were set. No source-FPS optimization was enabled
on the basis of these short runs. Thermal equilibrium, cold idle and matched
ISP and rate comparisons remain open.

The independent resource logger used 0.589% of one core over a 15-second
1 Hz run with PSS, microSD counters and firmware flags enabled. Its peak RSS
was 13,496 KiB and it wrote 3,735 CSV bytes. The monitored process was idle.

The longer raw lifecycle recorded 7 to 66 open descriptors and RSS
56,436 to 58,660 KiB from cycle 1 to 50. The still backend recorded 7 to 23
descriptors and RSS 167,328 to 169,124 KiB from cycle 1 to 20. Both had
three threads in those observations. A separate six-cycle diagnostic found
that the extra descriptors in both paths were DMA heap and eventpoll handles.
After cyclic garbage collection, both returned to the starting three
descriptors, all inherited pipes. Each cycle validated a frame and the next
cycle reopened the device. Periodic descriptor variation should be assessed
in the extended repeated-open run. See the [Picamera2 0.3.39 close implementation](https://github.com/raspberrypi/picamera2/blob/v0.3.39/picamera2/picamera2.py#L740-L769).

On Niobium, metadata construction plus EXIF/XMP serialization took a median
0.078 ms over 500 synthetic full-resolution iterations. The 4056 × 3040 JPEG
encoding medians with and without scientific tags differed less than ordinary
variation in a 20-pair synthetic comparison. The additional tags added
709 bytes to that JPEG. These CPU/encoding measurements exclude disk and do
not represent a physical IMX477 capture.

## Metadata and application coverage

The [camera metadata specification](../architecture/CAMERA_IMAGE_METADATA.md)
lists the full EXIF and XMP field mapping, credit precedence, clock-correlation
basis, integrity policy and schema version. The [inventory](CAMERA_FEATURE_PARITY.md)
covers Pi/USB stills and timelapse, Cam-imgcheck, camera ROI, calibration,
native preview and recorder paths. The UVC APIs used here do not provide
verified frame-specific exposure, gain or sensor timestamps. Those values
are omitted for USB, which records observable receipt time and camera identity.
Recorder container attribution and inherited tags on the USB legacy existing-file
ROI crop remain follow-up work. Existing format-native RAW metadata and recorder
timing sidecars are retained.

The offline verifier accepts legacy absolute Windows and POSIX references by
matching the filename within the current dataset. It never follows old machine
paths. New schema 1.1 references are portable and checked for escapes. Image
bytes are verified at their final published size after metadata insertion.

## Automated and integration tests

| Group | PASS | FAIL after targeted verification | Skipped |
|---|---:|---:|---:|
| Niobium application/regression tests with a libcamera enum fixture | 375 | 0 | 8 |
| USB capture and recorder inventory | 1483 | 0 | 313 |
| AWB calibration and perspective | 87 | 0 | 0 |
| Linux installer lifecycle and Windows installer Python tests | 74 | 0 | 0 |
| Bundled Cam-imgcheck and Camera RPi tests | 85 | 0 | 1 |
| Raspberry Pi LE recorder unit tests in the tr2 hardware interpreter | 13 | 0 | 0 |

The full USB run initially passed 1479 tests and found four FFmpeg 9.1
failures in the USB Light Edition. All came from an informational warning
about dropping the Matroska stream duration tag from the temporary null
decode sink. Light Edition 0.1.1 disables stream metadata mapping for this
read-only sink. The repeat of all 144 affected Light Edition tests passed
with FFmpeg 9.1, and its 13 decode checks independently passed with FFmpeg
8.0.1. The source recording, decode error detection and packet timing checks
continue to be tested. The installed launcher on tr2 reported 0.1.1.
Skipped cases include unavailable hardware and conditional runtime/native
features. The Raspberry Pi recorder unit tests used fixture frames.

## Deferred and unavailable evidence

- IMX477 was unavailable on the active card. The historical 9,999-image
  4056 × 3040 one-second run recorded no failures or missed images,
  approximately 2 h 47 min, 10.6 GiB and a maximum observed 74.7 °C.
  Its full dataset was not available for independent audit in this task.
- Repeat the full-resolution one-second run when IMX477 is attached again.
  Keep the original data read-only and use the offline verifier when accessible.
- Physical USB cameras and native Windows operation were not available.
- Defer 24-hour, 72-hour, week-long and thermal equilibrium measurements.
  Use the [test and acceptance procedure](../architecture/RPI_TIMELAPSE.md#deferred-validation).
