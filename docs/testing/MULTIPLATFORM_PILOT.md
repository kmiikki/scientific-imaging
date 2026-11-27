# Scientific Imaging physical acceptance

Use the OS-specific test ZIP, validate its SHA-256 against the supplied sidecar, then extract it to a short local path. Start at START-HERE.md. Record the package ID, installed payload IDs, OS, CPU, kernel, page size, Python and camera stack, sensor or UVC device and selected mode. Keep each device's results in its own ordinary-user data directory outside the install prefix. Use an isolated prefix for the install, update and remove cycle.

## Evidence and acceptance gates

| Scope | Existing evidence | Required follow-up |
|---|---|---|
| Pi 5 CSI | Both IMX477 and IMX708 NoIR have short physical capture evidence. The 25 November pilot installed and diagnosed 43 commands. Still, three-frame timelapse and two FFV1 recorders produced verified files on IMX477. Earlier IMX477 ext4 finalization and native X11/EGL preview passed. | Pi 5 operation is mandatory. Check installed camera workflows and lifecycle. Assess GUI geometry and image agreement with an operator at the display. Preserve the precise scope, recording duration and sensor for each pass. |
| Pi 4 | The Trixie installer retains the same CSI, UVC and analysis paths. | Start physical tests after the successful Pi 5 round. Use an advertised mode. Record delivered FPS, frame gaps, queue peaks, RAM, temperature and storage rate alongside Pi 5 under comparable settings. Pi 4 issues and outstanding hardware tests do not block a commit, push or release. Keep Pi 5 defaults and performance. |
| Ubuntu | ELP USB still/preview, six verified images, and 42 timelapse images across two runs. Full has short successful clips and an intermittent 1920×1200 high-rate integrity anomaly. The historical Linux LE release includes 285 focused passes, plus 1,361 tests and 242 subtests in its full software run. | Test the installed entries with the existing Science environment. Repeat recording and complete decode under the current integrity/publication policy. Evaluate the high-rate mode separately. |
| Windows | Windows 11 DirectShow LE FOV/ROI, preview, MKV, PTS, cleanup and smoke stages A–I were exercised across separate ELP and LifeCam sessions. ELP MJPG 640×480 requested 200 FPS delivered about 34 FPS. LifeCam 1080p YUYV requested 30 delivered about 19–20 FPS. | Retain these results. Qualify the new installer, selected Science runtime, NTFS transactions, PnP device selection, GUI and installed commands on native Windows. Record requested and delivered rate separately. |

The [25 November suite report](../installation/SCIENTIFIC_IMAGING_SUITE_VALIDATION.md), [ELP still and timelapse results](../../apps/capture/usb/CAMERA_TLCAM_USB_HARDWARE_ACCEPTANCE.md), [USB Full short run](../../apps/capture/usb/VRECORDER_USB_FINALIZATION_ACCEPTANCE.md), [long run](../../apps/capture/usb/VRECORDER_LONG_ACCEPTANCE_20261010.md), [current integrity policy](../../apps/capture/usb/VRECORDER_INTEGRITY_PUBLICATION_POLICY.md) and [Windows LE report](../../WINDOWS_LE_RELEASE_FINALIZATION_REPORT.md) describe different snapshots. The hardware retest targets changes in packaging, Python selection, dependency discovery and launch paths. Reuse previous algorithm and hardware results within their measured conditions.

Complete the [scientific analysis acceptance procedure](COLOUR_ANALYSIS.md) with the saved scientific timelapse series.

## Raspberry Pi 5, then Pi 4

On Trixie ARM64, start in the extracted package root in Bash. Both Python environments must already exist. The commands below explicitly select the optional native preview. The installer provisions missing build packages on this path. To check the standard 62-command installation, omit `--with-cam-preview` in both install commands and use the Python preview. See the [native selection and lifecycle guide](../installation/NATIVE_PREVIEW.md).

```bash
export PYTHONDONTWRITEBYTECODE=1
SOURCE=$PWD
PILOT=$(mktemp -d "$HOME/spi-pilot.XXXXXXXX")
TARGET="$PILOT/install"
mkdir "$PILOT/data"
bash scripts/install/01-install.sh --all --with-cam-preview --target "$TARGET" --plan
bash scripts/install/01-install.sh --all --with-cam-preview --target "$TARGET"
bash scripts/install/02-diagnose.sh --all --target "$TARGET"
uname -r
getconf PAGESIZE
rpicam-hello --list-cameras
cd "$PILOT/data"
C=0  # Set to the enumerated index for this test.
B="$TARGET/bin-rpi"
"$B/camera-rpi.py" --camera "$C" --list-modes
"$B/camera-rpi.py" --camera "$C" --once --fov --resolution 640x480 --format png -o still
"$B/cam-preview" --camera "$C" -t 5sec
"$B/campreview-rpi.py" --camera "$C" --fov
# Short acquisition smoke test, using independent automatic camera settings.
"$B/tlcam-rpi.py" --camera "$C" --auto-start --interval 1 --max-frames 3 --resolution 640x480 --format png --no-preview --output-dir tl-smoke
findmnt -T "$PWD"
for recorder in le full; do
    "$B/vrecorder-$recorder-rpi.py" --camera "$C" --sensor-mode 0 --resolution 640x480 --fps 10 --auto-exposure --preview off --headless --auto-record --duration 3 --output "$recorder"
done
```

Run GUI programs serially on the local display, closing each before starting the next. Check output dimensions, control readbacks, saved ROI against FOV, frame numbering, timing and sensor release. Use the same optical geometry when sharing ROI. Check white-balance gains on a neutral patch and sharpness against a physical focus change. IMX477 focus is mechanical. IMX708 autofocus and motion triggers need separate trials. For each recorded MKV run `ffprobe -v error -count_frames -show_streams FILE.mkv` and `ffmpeg -v error -xerror -i FILE.mkv -f null -`. Inspect Full integrity JSON, PTS and sensor timestamps. Persistent Full targets require ext4.

### Scientific capture under calibrated lighting

Run this sequence for each camera and lighting setup before acquiring scientific data. Set up the optics and focus, warm up the illumination and put the operator's neutral gray card in the sample plane. Select an evenly lit, unsaturated central patch. Keep illumination, filters, focus, camera position, sensor mode, crop and stream geometry fixed through calibration, exposure selection and capture. A lighting change invalidates the white-balance pair and calls for fresh calibration and exposure selection. Record the camera ID and optical setup with both summaries.

1. **Calibrate red and blue gains.** This pilot uses analogue gain 2× and a 1280×720 main stream. From the camera's mode listing choose an index and its exact sensor output size and bit depth. Pick an advertised source FPS with time for the expected exposure. The mode size below is the sensor mode's size, distinct from the main-stream dimensions. Create a fresh session for each run.

   ```bash
   RUN=$(mktemp -d "$PILOT/data/science.XXXXXXXX")
   mkdir "$RUN/roi" "$RUN/awb" "$RUN/exp"
   cd "$RUN"
   read -r -p 'Mode index, sensor WIDTHxHEIGHT, bit depth, source FPS: ' MODE SENSOR_SIZE DEPTH FPS
   GAIN=2
   "$B/roi-camera-rpi.py" --camera "$C" --sensor-mode "$MODE" -r 1280x720 -o "$RUN/roi"
   ROI="$RUN/roi/roi.json"
   "$B/awbgains-rpi.py" --camera "$C" --width 1280 --height 720 \
     --sensor-size "$SENSOR_SIZE" --sensor-bit-depth "$DEPTH" --fps "$FPS" \
     --roi-file "$ROI" --mode optimize --settling conservative \
     --analogue-gain "$GAIN" --output "$RUN/awb"
   ```

   In the ROI editor save the central gray-card patch. In AWB use **R** as needed until the display identifies that JSON ROI, then press **S**. Review repeated trials, saturation, verification distance and its spread. Record one accepted trial's actual `applied_rgain` and `applied_bgain` from its `verification_samples` in `*-summary.json`, with the trial number. Retain the CSVs, verified ROI images and summary. Use this measured pair under the same light.

2. **Select exposure with those gains fixed.** The pilot uses a gray-card RGB mean target of 127.5 on the 0–255 scale. Choose the target to suit the measurement. On IMX708, use the preview to establish focus on the sample plane and read the verified lens position in dioptres. Supply that position to AutoEXP. An earlier continuous-AF run observed a change from 1.0 to 4.0 D even with exposure, analogue gain and WB verified. The AWB CLI has no lens-position option, so check its observed geometry and focus against the reference. IMX477 uses mechanical focus.

   ```bash
   read -r -p 'Verified sensor readbacks, Rgain Bgain: ' RGAIN BGAIN
   EXP_FOCUS=()
   # On IMX708 run both lines below. Leave EXP_FOCUS empty on IMX477.
   # read -r -p 'Verified reference LensPosition in dioptres: ' LENS_D
   # EXP_FOCUS=(--lens-position "$LENS_D")
   TARGET_RGB=127.5
   "$B/autoexp-rpi.py" --camera "$C" --sensor-mode "$MODE" --width 1280 --height 720 \
     --fps "$FPS" --roi-file "$ROI" --gain "$GAIN" --colour-gains "$RGAIN,$BGAIN" \
     "${EXP_FOCUS[@]}" --target "$TARGET_RGB" --output-dir "$RUN/exp"
   ```

   Inspect `*-summary.json`, the final ROI PNG and readbacks. For this target run require `status=OK`, `final_safe`, `search_complete`, `goal_reached` and `exposure_readback_passed`. Record `requested_exposure_us` and `reported_exposure_us` separately. On IMX708 check `reported_lens_position` against `requested_lens_position` in this accepted AutoEXP run. Carry the actual verified lens readback into the timelapse. A partial search, rejected frame or an interrupted run needs investigation before using its settings.

3. **Acquire the timed series with manual controls.** Replay the accepted exposure **request** in milliseconds, preserving the corresponding measured exposure in the record. The following command saves a bounded, three-image series of the selected ROI. After checking the card response, place the specimen in the same plane under the same light. Use a fresh output directory for specimen data. Choose `--fov` in place of `--roi "$ROI"` when the experiment calls for full-field images, and retain the reference ROI for measurement. Set acquisition interval and count for the experiment.

   ```bash
   read -r -p 'Accepted AutoEXP requested_exposure_us: ' EXP_US
   EXP_MS=$(/usr/bin/python3 -c 'import sys; print(int(sys.argv[1])/1000)' "$EXP_US")
   TL_FOCUS=()
   if (( ${#EXP_FOCUS[@]} )); then
       read -r -p 'Accepted AutoEXP reported_lens_position in dioptres: ' VERIFIED_LENS_D
       TL_FOCUS=(--af-mode manual --lens-position "$VERIFIED_LENS_D")
   fi
   "$B/tlcam-rpi.py" --camera "$C" --sensor-mode "$MODE" --resolution 1280x720 --fps "$FPS" \
     --roi "$ROI" --no-auto-exposure --exposure "$EXP_MS" --gain "$GAIN" \
     --no-auto-wb --rgain "$RGAIN" --bgain "$BGAIN" "${TL_FOCUS[@]}" \
     --auto-start --interval 2 --max-frames 3 --no-motion --format png --no-preview --output-dir "$RUN/tl-card"
   ```

   Check the actual sensor mode, crop and ROI against the reference. In the frame JSONL compare each image's `requested_controls` against `reported_exposure_us`, `reported_analogue_gain` and `reported_colour_gains` within the program's verification tolerances. Inspect `digital_gain`, focus and verification records, frame numbers, timing CSV and failed/dropped counts. Check that fresh card pixels reproduce the selected result under those settings. Keep the original PNGs, configuration, calibration and exposure summaries, camera readbacks and session logs together.

### Separate display and focus checks

Use the saved ROI for `roi-sharpness-rpi.py --camera "$C" --width 1280 --height 720 --roi-file "$ROI" --csv sharpness.csv` in its matching geometry. For Cam-imgcheck use the same accepted WB pair on the displayed reference and saved still. Its fixed-exposure pairs test display agreement. The following example assumes an enumerated IMX708 and uses shutter times in microseconds.

```bash
"$B/cam-imgcheck" --camera "$C" --sensor-mode "$MODE" --resolution 1280x720 \
  --roi-file "$ROI" --shutter "$EXP_US" --ag "$GAIN" --awbgains "$RGAIN,$BGAIN" "${TL_FOCUS[@]}" --output-dir imgcheck
/opt/rpi/bin/python3 -B "$SOURCE/apps/capture/rpi/cam-imgcheck/source/tests/rpi_imgcheck/wysiwyg_acceptance.py" \
  --camera "$C" --model imx708 --sensor-mode "$MODE" --display --repeat 1 --shutters "$EXP_US" \
  --gains "$GAIN" --awbgains "$RGAIN,$BGAIN" --lens-position "${VERIFIED_LENS_D:?Enter the verified IMX708 lens position}" --out "$PWD/wysiwyg-calibrated"
```

Identify the actual target in the log. A white/gray balance card can verify neutrality. For a contrast-dependent display check, record the reference percentiles and clipping and apply the protocol thresholds. Set the illumination before calibration. Keep the scene fixed through the displayed-reference confirmation and still capture. Report any deviation or inconclusive pair together with its readbacks.

For Cam-imgcheck use the [paired display protocol](../../apps/capture/rpi/cam-imgcheck/source/docs/cam-imgcheck/LAITETESTIT.md) and the documented [digital tolerances](../../apps/capture/rpi/cam-imgcheck/source/docs/cam-imgcheck/WYSIWYG.md). Use a stationary contrast chart, stable exposure/gains and a displayed reference confirmed by the operator. Earlier low-contrast pairs were inconclusive. Record overload, endurance and power-interruption behavior as separate measurements. Pi USB tests follow the Linux USB workflow below, using the installed general commands in TARGET/bin. USB Full's native package is Ubuntu-only.

## Ubuntu and Linux USB workflows

On Ubuntu, use the same isolated prefix steps with the existing Scientific Python root. Replace SCI_ROOT with the root containing envs/science. Other Linux distributions are outside the OS detection contract.

```bash
export PYTHONDONTWRITEBYTECODE=1
SOURCE=$PWD
SCI_ROOT="${MAMBA_ROOT_PREFIX:?Set the verified existing Scientific Python root}"
PILOT=$(mktemp -d "$HOME/spi-pilot.XXXXXXXX")
TARGET="$PILOT/install"
bash scripts/install/01-install.sh --all --science-root "$SCI_ROOT" --target "$TARGET" --plan
bash scripts/install/01-install.sh --all --science-root "$SCI_ROOT" --target "$TARGET"
export PATH="$SCI_ROOT/envs/science/bin:$PATH"
bash scripts/install/02-diagnose.sh --all --target "$TARGET"
mkdir "$PILOT/data"
cd "$PILOT/data"
"$TARGET/bin/roi-info.py" --help
v4l2-ctl --list-devices
"$TARGET/bin/camera-usb.py" --list-cameras
"$TARGET/bin/camera-usb.py" --interactive
"$TARGET/bin/tlcam-usb.py" --interactive
"$TARGET/bin/vrecorder_le.py" --interactive
```

Select the intended advertised camera and mode. Save one lossless still with metadata, a three-frame timed sequence and a short LE clip. Check dimensions, timing, reported drops, complete decode, file ownership and device reopen. Compare a known ROI crop to its source and a short synthetic video to its FFprobe frame count. Use the [analysis acceptance checklist](SCIENTIFIC_IMAGING_ACCEPTANCE.md) and the [Linux LE stage checks](LINUX_LE_HARDWARE_SMOKE_TEST.md). For USB Full compare source/candidate checksums and inspect integrity warnings even when publication succeeds.

## Linux lifecycle checks on a disposable prefix

Keep PYTHONDONTWRITEBYTECODE=1 in the shell when you own the test payload. It prevents Python from creating unowned __pycache__ entries inside the verified file tree. In the normal root-owned installation, ordinary users cannot write to the payload. Create a sentinel data file outside the managed payload inside the test prefix. Record its checksum. Repeat the first install command and verify KEEP for every selected component. Run the update path and diagnose. For a content-changing test compare the previous and candidate packages using the same target and a small selected component. Check a new manifest and command target, absence of the old release and duplicates, and unchanged sentinel bytes. For repair use the documented missing-link procedure in the isolated prefix. Test refusal on modified/foreign payload entries and restore your fixture before removal.

```bash
bash "$SOURCE/scripts/install/03-update.sh" --all --plan --target "$TARGET"
bash "$SOURCE/scripts/install/03-update.sh" --all --target "$TARGET"
bash "$SOURCE/scripts/install/02-diagnose.sh" --all --target "$TARGET"
bash "$SOURCE/scripts/install/04-remove.sh" --all --plan --target "$TARGET"
bash "$SOURCE/scripts/install/04-remove.sh" --all --approve-all --target "$TARGET"
```

## Windows

Follow the [Windows installer and native acceptance guide](../installation/WINDOWS_INSTALLATION.md). Start with a short local test path, the registered 64-bit Science interpreter and a disposable target. Check plan, install, list, diagnose, reinstall, changed update, removal and preservation of user files. Run file-only analysis, then physical USB still, timelapse and the [DirectShow LE smoke stages](WINDOWS_LE_HARDWARE_SMOKE_TEST.md). Record Windows build, actual device/mode, FFmpeg, data directory and hashes. Report fixture/PowerShell syntax checks separately from native NTFS, Win32 and camera behavior.
