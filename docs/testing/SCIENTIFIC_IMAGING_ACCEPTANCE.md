# Scientific Imaging acceptance

Record the source commit or archive SHA-256, installer payload identifiers,
Trixie release, board, sensor and camera ID, libcamera/Picamera2 versions and
the account used. Keep separate results for Pi 5 with IMX477, Pi 5 with IMX708,
and Pi 4 with each sensor tested. Use ordinary local accounts and isolated
output directories containing only test data. Use RAM-backed storage for
disposable staging and short tests when supported by that application.

## Source package for laboratory acceptance

The 2026-11-25 test ZIP uses the root directory `scientific-imaging-main/`.
Verify its SHA-256 sidecar before unpacking. The catalog selects 43 components
on Raspberry Pi OS Trixie, including the Meson source for `cam-preview`.
Run the install plan before accepting the package on a test device.

The archive includes active source, license texts, installation and test
instructions, and reproducible fixtures. The archived `local.bin/roi_common.py`
is the historical reader exercised by the ROI compatibility regression.
The perspective UI test now uses frozen numerical output and pixel hashes from the original regression.
Standalone Super-Resolution tests in `tests/superres_pytest_pack_v2.zip`, raw workstation benchmarks, generated
executables and recordings are kept on the development machine.

## Installation and shared execution

1. Run the complete plan and install from the reviewed local source. Save the
   summary and verify the two interpreter paths. Run diagnostics with the
   normal login PATH and flag any shadowed commands.
2. From an unrelated working directory, run selected general and camera
   commands by name in the primary lab, maintenance and desktop accounts.
   Verify their executables, shared imports, configuration lookup and normal
   user-owned outputs. Inspect permissions and device group access if needed.
3. Repeat installation and check `KEEP` for matching payloads. Plan removal
   and confirm absent or changed files are reported before any deletion.
   Use an isolated prefix for destructive test cases.

## Camera workflows

| Workflow | Acceptance |
|---|---|
| `cam-preview` and `campreview-rpi.py` | Start each in a verified desktop session. Check the preview at two aspect ratios against a framed target, visual FOV, all supported rotation values, and that quit releases the sensor for the next command. Record the display backend and observed geometry. |
| `camera-rpi.py` | List the cameras and modes, select the verified sensor, save an image with known dimensions and inspect it. Record requested and effective exposure, analogue gain, white balance and camera metadata. Repeat with a different setting. |
| `cam-imgcheck` | Use a stable, high-contrast chart and fixed illumination. Measure the GUI-presented reference and the saved still at matched configuration, crop, orientation, exposure, analogue and digital gain, AWB and colour gains. Save lossless reference and result PNGs and metadata. Compare brightness, clipped fraction and colour under the documented thresholds. Record frame timestamps and classify changed or clipped scenes as inconclusive. Run the bundled WYSIWYG procedure with `--display` and obtain operator confirmation for each reference. Prioritize agreement over frame rate. |
| `tlcam-rpi.py` | Capture a short timed sequence with known exposure and interval. Check filename numbering, image count, timestamps versus the requested grid, saved metadata and clean exit. Verify another process can reopen the sensor. |
| `vrecorder-full-rpi.py` and `vrecorder-le-rpi.py` | Run short captures separately and check playback, codec, frame count and timestamps with FFprobe, complete FFmpeg decode, metadata, and clean termination. Use an ext4 target for persistent Full recordings. Follow the recorder's ext4/hard-link procedure for testing that publication path. |

The Cam-imgcheck source bundle contains the display and paired-frame acceptance
script, the measurement thresholds and examples for the two sensors.
[Cam-imgcheck hardware procedure](../../apps/capture/rpi/cam-imgcheck/source/docs/cam-imgcheck/LAITETESTIT.md) · [WYSIWYG thresholds](../../apps/capture/rpi/cam-imgcheck/source/docs/cam-imgcheck/WYSIWYG.md)

Record long-run throughput, thermal effects, storage exhaustion, endurance
and power-loss recovery in separate test runs. [RPi Full storage architecture](../architecture/VRECORDER_STORAGE_FILESYSTEM_RPI_LINUX.md)

## Analysis smoke tests

- Generate a deterministic RGB image with a grid, a bright center rectangle
  and asymmetric edges. Select and save a ROI with `roi-select.py` and
  `roi-select-ar.py`, then check the saved coordinates with `roi-info.py`.
  Run `roi-crop.py` against a copy and compare dimensions and boundary pixels.
- Use the same chart for `imgprof.py`, `ptransform_extended.py` and
  `ptbatch.py`. Check intensity profiles, known grid intersections and
  consistency between an individual transform and a batch run.
- Use recorded synthetic white balance measurements with `plot_awb.py` and
  `compare_awb.py`. Compare summary statistics to the input reference.
- Generate a small FFmpeg clip from a synthetic test pattern and known frame
  timestamps. Run `video-timing.py`, `video-rescale.py`,
  `video-retime.py` and `vid2pic.py`. Verify durations, output size and frame
  count with FFprobe, check the retimed timestamps and compare extracted
  frames to the input.
