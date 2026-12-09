# Phase 2 Raspberry Pi timelapse acceptance

9 December 2026. The bench uses a physical IMX708 on tr2. The IMX477 laboratory and long-duration acceptance procedures are [deferred](../architecture/RPI_TIMELAPSE.md#deferred-validation).

## Platform and measurement method

Raspberry Pi 5 Model B Rev 1.0, Raspberry Pi OS (Debian 13 Trixie), kernel `6.18.65+rpt-rpi-v8`, 4,096-byte pages. IMX708 advertised 1536 × 864 (120.13 fps, cropped), 2304 × 1296 (56.03 fps) and 4608 × 2592 (14.35 fps). The system had 27 GiB free on the root filesystem and 3.9 GiB on tmpfs. The local Wayland desktop used labwc and Xwayland. The application window ran on this desktop with the Qt xcb platform. Native cam-preview 0.2.3 reported EGL and DRM support. Picamera2 0.3.39 and libcamera 0.8.0 were present. The system interpreter was Python 3.13.5 with OpenCV 4.10.0, the hardware interpreter was Python 3.13.18 with OpenCV 4.10.0, and lab314 reported Python 3.14.10 with OpenCV 5.1.0. All timelapse runs used the hardware interpreter. Enclosure position and cooling hardware could not be established remotely.

The baseline was Git revision `a33b4fb`, timelapse 1.0. The comparison used the same mounted camera, sensor mode 1, 15 fps source, 8 ms exposure, analogue gain 2, manual WB gains 1.5/1.5 and focus 1.5 D. Each run saved four full-FOV 1920 × 1080 JPEGs on tmpfs. Preview width was 640 px and its configured limit was 2 Hz. Motion was disabled. The longest measurement grid spanned 12 seconds. Native cam-preview ran for five seconds at 640 × 360 and a requested 15 fps as a display reference. It uses its own viewfinder-mode policy.

The sampler read process CPU ticks and resident memory from `/proc/PID/stat` every 100 ms. Between-capture CPU is summed process CPU time divided by measured wall time, with 100% representing one core. The sampler excluded 0.5 seconds on each side of the observed file appearances and excluded startup and shutdown. Short-interval captures left no complete sampling window after these exclusions. System CPU includes all processes and is expressed as a percentage of the four-core machine. Frame dispatch lateness came from the image CSV, sensor intervals from the matching SensorTimestamp values in JSONL. Acquisition spans dispatch to frame receipt. Save time is receipt to image-saved timing and includes pixel preparation, JPEG encoding and file publication. These short temperature series began at different temperatures and do not establish thermal equilibrium.

## Reproduction

Run each source revision through its installed command from a fresh measurement directory. Select only `tlcam-rpi.py` during installation or update. Keep test output and prefix on the same filesystem for both runs. Set `LIBCAMERA_LOG_LEVELS='*:WARN'` for both. Use `--debug` on 1.0.1 to record preview counters.

```sh
tlcam-rpi.py --camera 0 --sensor-mode 1 --resolution 1920x1080 --fps 15 \
  --exposure 8 --gain 2 --rgain 1.5 --bgain 1.5 --lens-position 1.5 \
  --preview-width 640 --preview-fps 2 --format jpg --no-datetime-dir --no-motion \
  --auto-start --max-frames 4 --interval 4 --preview --output-dir ./long-on
```

Repeat with `--no-preview` for the four-second series and for a one-second series, using separate empty output directories. For UI verification use a terminal, `--no-auto-start`, a two-second interval, a visible preview and Ctrl+C to stop.

## Short physical measurements

Values separated by an arrow are baseline 1.0 → candidate 1.0.1. RSS is the median between captures, with the highest sampled RSS for the complete invocation in parentheses. Temperatures list start/end and the highest sample from each invocation.

| Condition | Wall seconds | Between-capture CPU, one core | RSS MiB (peak) | Whole-system CPU | Temperature °C, start/end (peak) |
|---|---:|---:|---:|---:|---|
| Idle reference, 5 s | 5.01 | 0% | — | 0.00% | 60.6/62.8 (63.4) |
| Native cam-preview, 5 s | 5.32 | 3.32% | 97.3 (97.3) | 3.40% | 61.2/64.5 (64.5) |
| 4 s, preview on | 15.17 → 14.87 | 5.26% → 5.20% | 296.1 (296.1) → 270.0 (280.6) | 4.76% → 4.32% | 64.5/65.6 (67.2) → 65.0/65.6 (68.8) |
| 4 s, preview off | 14.96 → 14.95 | 2.10% → 1.88% | 217.6 (223.6) → 185.8 (206.8) | 3.92% → 3.18% | 67.2/64.5 (67.2) → 65.0/65.0 (68.3) |
| 1 s, preview off | 5.92 → 5.92 | — | peak 223.5 → 191.1 | 9.08% → 7.10% | 63.9/63.4 (67.2) → 66.7/67.8 (68.3) |

The four-second between-capture samples covered 8.94–9.04 seconds. Live display rate was **1.73 → 1.85 Hz**, measured between first and last show. Both runs rendered 23 times. GUI polls fell from 459 to 108. The candidate consumed 22 rate-limited lores samples. With preview disabled it delivered zero lores samples to the UI, performed zero renders and issued zero GUI polls. Live CPU was similar in the two short runs. The lower sampled RSS and fewer GUI polls are the clearest changes here. Current throttle flags stayed clear throughout the recorded runs. The firmware already had historical bit 19 set (`0x80000`).

| Condition | Acquisition, median ms | Save, median ms | Maximum dispatch lateness, ms | Median sensor interval, ms |
|---|---:|---:|---:|---:|
| 4 s, preview on | 417.50 → 383.74 | 51.72 → 45.19 | 0.16 → 0.16 | 3998.68 → 3998.54 |
| 4 s, preview off | 411.22 → 388.61 | 47.80 → 45.70 | 0.25 → 0.17 | 3998.68 → 3998.55 |
| 1 s, preview off | 387.08 → 397.78 | 39.66 → 37.73 | 0.15 → 0.15 | 999.67 → 999.64 |

All six measurement sessions saved 4/4 unique numbered JPEGs. Full JPEG decoding, dimensions, SHA-256 against the matching JSONL record, increasing sensor timestamps and the absolute scheduled grids passed. These checks cover files published on tmpfs. Storage stalls, persistent-media durability and memory drift over hours require the deferred runs.

## Acceptance results

| Item | Status | Evidence |
|---|---|---|
| SPi10 live setup and start | PASS on IMX708 | Client-window pixel hashes changed between observations while the terminal awaited confirmation and output was empty. Enter in the preview started the measurement. The three profiling sessions also verified unattended startup. |
| SPi11 window lifecycle | PASS on IMX708 | The test moved and resized the actual window from (760,421), 1100 × 619, to (85,87), 720 × 465. The X11 client ID, position and size remained stable across captures. The rotated fullscreen view stayed 1920 × 1080 across another capture. Final perceived flicker and layout on the IMX477 laboratory desktop await operator acceptance. |
| Help, pause and live restoration | PASS on IMX708 | P froze window pixels, ? changed the paused view and toggled back to the same pixels. Two captures completed with the view frozen. P restored changing live pixels. |
| Preview off, restore and close | PASS on IMX708 | O held the off view steady across a capture and O restored live updates. After Q, the measured X11 map state was `IsUnMapped`, while two additional images completed. The first test incorrectly expected Q to remove the client's name from the X server. The follow-up inspected its map state and verified continued capture. |
| Controlled stop, image integrity and release | PASS on IMX708 | Ctrl+C ended the UI test with 7 saved, 0 failed and 0 missed, exit 0. Another process acquired the camera normally, tested Q and stopped cleanly with 3 saved. Both sets passed independent decoding, SHA-256, dimensions and increasing sensor timestamps. |
| Managed install and update | PASS on tr2 | The Phase 1 installer installed only timelapse 1.0 in a disposable prefix. The Phase 2 `03-update.sh --app tlcam-rpi.py --target PREFIX` reported UPDATED. The installed command reported 1.0.1 and `02-diagnose.sh` reported PASS. The absolute launcher path was used because the test prefix was outside the standard PATH. The owner's first version probe created Python bytecode in the test payload. Integrity checking detected it. Removing those test caches and running with bytecode writes disabled restored the expected managed update. |
| Existing settings and scheduler regression | PASS on Niobium | 15 timelapse tests and 2 installer regressions covering the managed lifecycle and changed payload passed. |
| SPi12 unexpected crpi08 reboot | OPEN · PENDING ACCEPTANCE | tr2 did not reboot and recorded no kernel warnings during this test interval. The historical `0x80000` flag persisted without a current throttle or undervoltage indication. Available evidence cannot establish the cause of the earlier crpi08 reboot. |
| SPi13 continuous processing | PASS for short runs, long-term DEFERRED | The measurements above cover idle, native preview and three timelapse conditions per revision. Thermal equilibrium, multi-day memory and timing, durable media and the IMX477 enclosure test remain open. |

The window checks used the actual HighGUI Qt 5 backend with Xwayland on the labwc desktop. Picamera2 enumerated NULL, DRM, QT, QTGL and QTGL_DIRECT. No additional backend or graphics package was installed. Window hashes were computed on-device with no physical camera pixels retained in the repository. The test-specific prefix, image series, source snapshots, logs and temporary configuration were removed. The installed system applications and Python environments were left in their existing locations.
