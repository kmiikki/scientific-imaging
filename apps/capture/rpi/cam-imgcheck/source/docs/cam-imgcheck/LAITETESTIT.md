# Transfer, installation and Raspberry Pi 5 hardware acceptance

## WYSIWYG acceptance for both cameras

1. Use the corrected source or its bundled installer with a new test prefix. Identify
   camera indices. Use stable light, fixed focus and a grayscale target. Run section
   5 with `--display` separately for IMX477/IMX708; check mode-permitted 10–1000 ms
   exposures with fixed gain/WB.
2. Press Space in LIVE to take a reviewed still. In FAST the first press presents
   a main reference for approval with Enter. Save twice with S using numbered
   PNG names. The decoded pixels and still sensor timestamp must match.
3. Return with L, change exposure, gain and WB separately and wait for the
   requested readback. LIVE S saves a fresh main still and its metadata. FAST
   with `--save-reference` presents a main reference for approval with Enter.
   Check positive `sensor_delta_ns` for saves with a comparison reference and
   the [brightness bounds](WYSIWYG.md) in stable light. Press P, save the held
   view with S, then resume with P. Record the source size and sensor timestamp
   of the paused save separately.
4. Record each camera separately. Acceptance needs a valid chart, all pixel bounds
   and GUI checks. Missing timestamp differences or unsuitable targets remain
   inconclusive. Record changing-light deviations with capture timestamps and
   repeat under stable light before assigning a cause.

Run the PowerShell sections in one normal Windows PowerShell session with working
OpenSSH authentication. Start at the Scientific Imaging repository root and ZIP
the current bundled source. The syntax supports PowerShell 5.1 and 7. Replace the
example SSH target/key with your authorized account, host and key. Establish the
host key through your normal trusted process first. These are hardware procedures,
not tests performed by publication preparation.

## 1. Connection and inventory

```powershell
$src = (Resolve-Path '.\apps\capture\rpi\cam-imgcheck\source').Path
$local = (New-Item -ItemType Directory -Path (Join-Path $env:TEMP ('imgcheck-' + (Get-Date -Format yyyyMMdd-HHmmss)))).FullName
$zip = Join-Path $local 'cam-imgcheck-tested.zip'
Compress-Archive -Path (Join-Path $src '*') -DestinationPath $zip
$target = '<user>@<raspberry-pi-host>'
$key = Join-Path $env:USERPROFILE '.ssh\id_ed25519'
$opts = @('-F','none','-o','BatchMode=yes','-o','IdentitiesOnly=yes','-o','StrictHostKeyChecking=yes','-o','UpdateHostKeys=no','-o','ConnectTimeout=8','-i',$key)
ssh @opts $target 'hostname && uname -rm && rpicam-hello --list-cameras'
if ($LASTEXITCODE -ne 0) { throw 'Connection or camera listing failed' }
Get-Content -Raw (Join-Path $src 'tests\rpi_imgcheck\pi_inventory.py') | ssh @opts $target '/usr/bin/python3 -B -' | Tee-Object -FilePath (Join-Path $local 'pi-inventory.txt')
if ($LASTEXITCODE -ne 0) { throw 'Pi inventory failed' }
```

Inventory reports available Debian/Python/OpenCV versions, camera IDs, controls
and sensor modes. It opens/closes each camera for inspection: ensure cameras are
available and retain errors as well as successful results.

## 2. Temporary test directory and transfer

Use an authorized temporary directory owned by the invoking account. Preserve the
exact generated path for GUI tests. `mktemp` chooses a fresh name; each hardware
run needs a new output directory. Check `findmnt -T /tmp` and available space on
the target; do not assume `/tmp` is RAM-backed on every Pi.

```powershell
$stage = (ssh @opts $target 'mktemp -d /tmp/cam-imgcheck-XXXXXXXX').Trim()
if ($LASTEXITCODE -ne 0 -or $stage -notmatch '^/tmp/cam-imgcheck-[A-Za-z0-9]+$') { throw 'Cannot create hardware-test directory' }
$stage
scp @opts $zip "$($target):$stage/cam-imgcheck-tested.zip"
if ($LASTEXITCODE -ne 0) { throw 'ZIP transfer failed' }
$sha = (Get-FileHash -Algorithm SHA256 -LiteralPath $zip).Hash.ToLowerInvariant()
ssh @opts $target "cd '$stage' && echo '$sha  cam-imgcheck-tested.zip' | sha256sum -c - && /opt/rpi/bin/python3 -m zipfile -e cam-imgcheck-tested.zip src"
if ($LASTEXITCODE -ne 0) { throw 'Checksum verification or extraction failed' }
ssh @opts $target "cd '$stage/src' && /opt/rpi/bin/python3 -B scripts/install-cam-imgcheck.py --prefix '$stage/install' && /opt/rpi/bin/python3 -B '$stage/install/bin/cam-imgcheck.py' --version"
if ($LASTEXITCODE -ne 0) { throw 'Temporary installation failed' }
```

The bundled installer copies helpers to its own `lib/cam-imgcheck-0.2.0` and the
launcher to `bin/cam-imgcheck.py`. It works from another directory without global
PYTHONPATH changes. Identical content can be reinstalled; differing destination
content is rejected. Its separate permanent-prefix option is
`/opt/rpi/bin/python3 scripts/install-cam-imgcheck.py --prefix /opt/scientific-imaging`,
from the bundle root, with appropriate explicit administration authorization.
The temporary installation is sufficient here. For the repository's normal
lifecycle use `--app cam-imgcheck` in `scripts/install/01-install.sh` instead.
Use the Pi camera Python environment with Picamera2/libcamera, OpenCV, NumPy
and Pillow with FreeType. Both Inter faces are included.

## 3. CLI, headless capture and files

```powershell
$entry = "$stage/install/bin/cam-imgcheck.py"
ssh @opts $target "cd '$stage' && /opt/rpi/bin/python3 -B '$entry' --list-cameras && /opt/rpi/bin/python3 -B '$entry' --camera 0 --list-modes && /opt/rpi/bin/python3 -B '$entry' --camera 1 --list-modes"
ssh @opts $target "cd '$stage' && /opt/rpi/bin/python3 -B '$entry' --camera 0 --once --resolution 1280x720 --roi-file '$stage/src/examples/cam-imgcheck/roi.json' --capture roi --output-dir '$stage/smoke'"
ssh @opts $target "cd '$stage/src' && /opt/rpi/bin/python3 -B tests/rpi_imgcheck/hardware_acceptance.py --camera 0 --model imx477 --out '$stage/imx477' --repeat 3"
$hqStatus = $LASTEXITCODE
ssh @opts $target "cd '$stage/src' && /opt/rpi/bin/python3 -B tests/rpi_imgcheck/hardware_acceptance.py --camera 1 --model imx708 --out '$stage/imx708' --repeat 3"
$afStatus = $LASTEXITCODE
"IMX477 exit=$hqStatus, IMX708 exit=$afStatus"
scp @opts -r "$($target):$stage/imx477" "$local"
scp @opts -r "$($target):$stage/imx708" "$local"
```

Verify indices from inventory; the driver checks the selected model before creating
outputs. Select `--sensor-mode N` supporting 1280×720 when needed. Cases include
AE/AWB, manual 20000 µs, AG 2, RG/BG 1.2/1.8, an odd-sized manual crop and
current/parent/grandparent ROI lookup. The 10/30/100/250/1000 ms series uses AG=2
for full FOV and JSON ROI from the same full-size main stream. Each results.json
row records success/error; one exposure failure does not suppress others. Reruns
require new `--out` directories.

Every accepted PNG is reopened and all channels compared with the *same request's*
full pixels or exact crop. The driver checks hashes, histogram pixel totals,
sensor timestamp, selected ROI path and unchanged ROI file. JSON retains full
control readbacks. IMX477 must reject AF lock; IMX708 cases cover one-shot AF,
continuous AF, manual 1 D and verified lock. Put a textured high-contrast target
in the ROI. Record lens, distance, light and unavailable AF-window readback.

## 4. HighGUI in a real display session

Open a Pi desktop terminal or verified remote display. Enter the stage path printed
by PowerShell. A DISPLAY variable or SSH login alone does not establish functioning
windows; verify on the actual desktop first.

```bash
read -r -p 'Temporary test directory: ' stage
cd "$stage" || exit 1
printf 'DISPLAY=%s WAYLAND_DISPLAY=%s\n' "$DISPLAY" "$WAYLAND_DISPLAY"
# Run only in a working graphical session; the window appears for about a second.
/opt/rpi/bin/python3 -c 'import cv2,numpy as np; cv2.imshow("display probe",np.full((120,240,3),160,np.uint8)); cv2.waitKey(1200); cv2.destroyAllWindows()'
```

After observing the gray test window, run the following commands sequentially.

```bash
entry="$stage/install/bin/cam-imgcheck.py"
roi="$stage/src/examples/cam-imgcheck/roi.json"
for camera in 0 1; do
  /opt/rpi/bin/python3 "$entry" --camera "$camera" --resolution 1280x720 --roi-file "$roi" --capture active --histogram --save-reference --number 1 --output-dir "$stage/gui-$camera"
done
```

1. Verify continuously updated LIVE FAST and the displayed fps. Press ? to
   check shortcut readability. Close the guide with ? and use T to reveal
   analysis. Check cyan JSON ROI, source
   and 321×241 geometry. In FAST, Space presents a verified main reference.
   Approve with Enter, drag another analysis ROI, press S and verify the saved
   region still belongs to the captured still.
2. Test V/U/H/J/D/Y/7/8/O/B; opacity 0/35/100, opaque and all corners. Return LIVE
   with L, draw in enlarged ROI, press P to pause and S to save the held view.
   Check its dimensions and readback. Resume with P. Press X and S to acquire
   and save a new VERIFIED still. Test +/−/0, AG 1/2, exact E/G and W's A/R/K
   controls. Compare the requested values with camera readback from each mode.
3. Mechanically focus IMX477 and inspect sharpness on the same target. On IMX708,
   try F/C/M/[ / ] with a new image after each; inspect LensPosition, AfState,
   available AF window and image visually.
4. Record key response and event-loop behavior during long exposure. Retain JSON
   and console timings. Test Q, reopen, Esc and window close. Record GUI acceptance
   separately for each camera; failed display tests leave GUI qualification open.

Retain camera/mode/control identifiers, exit codes, JSON, errors and observations.
Compare FOV/ROI performance using equal camera/mode/exposure. Headless display
timings are empty. Copy temporary results to your workstation before reboot.

## 5. WYSIWYG image-pair series

Prepare the stable target/focus/light described in WYSIWYG.md. Continue with the
same PowerShell `stage`/`opts`; choose fresh output names for reruns.

```powershell
ssh @opts $target "cd '$stage/src' && /opt/rpi/bin/python3 -B tests/rpi_imgcheck/wysiwyg_acceptance.py --camera 0 --model imx477 --out '$stage/wys477'"
$wys477Status = $LASTEXITCODE
ssh @opts $target "cd '$stage/src' && /opt/rpi/bin/python3 -B tests/rpi_imgcheck/wysiwyg_acceptance.py --camera 1 --model imx708 --out '$stage/wys708' --lens-position 1.0"
$wys708Status = $LASTEXITCODE
"Headless WYSIWYG exit codes $wys477Status $wys708Status"
scp @opts -r "$($target):$stage/wys477" "$local"
scp @opts -r "$($target):$stage/wys708" "$local"
```

Headless runs compare image data. In the verified Pi desktop terminal, run the
presented-reference tests using that same unique stage directory:

```bash
cd "$stage/src" || exit 1
/opt/rpi/bin/python3 -B tests/rpi_imgcheck/wysiwyg_acceptance.py --camera 0 --model imx477 --display --out "$stage/wys477-display"
/opt/rpi/bin/python3 -B tests/rpi_imgcheck/wysiwyg_acceptance.py --camera 1 --model imx708 --display --out "$stage/wys708-display" --lens-position 1.0
```

Accept each displayed reference with Enter. Defaults cover 10/30/100/250/1000 ms,
AG 2/4, three repeats. If nearly uniform black/saturated, adjust the setup and rerun
a suitable subset such as `--shutters 10000 30000 --gains 2 4`. Display mode needs
a working GUI. Exit 1 indicates deviation, insufficient target or error;
results.json distinguishes them.

For continuous LIVE acceptance use section 4. Change EXP/AG, await verified pixels
and histogram, then Space/S/L. Inspect `-reference.png`, `reference_png`,
`reference_sha256` and `wysiwyg`. Test both cameras at 1 s and close during settling.
Record requested/readback EXP, AG, DigitalGain and actual display rate. A too-short
EXP readback must not pass. Copy wys477-display/wys708-display/gui-0/gui-1 outputs
with the same scp pattern.

## 6. Rotation and compact view on both cameras

Use an asymmetric fixed target, marking its top-left corner and a recognizable
detail near an odd ROI edge. Record camera, mode, image and display resolution.
First run automated PNG/ROI checks in two orientations. The driver compares
native pixels from the same request.

```powershell
ssh @opts $target "cd '$stage/src' && /opt/rpi/bin/python3 -B tests/rpi_imgcheck/hardware_acceptance.py --camera 0 --model imx477 --out '$stage/rot477' --rotate 90 --repeat 1"
$rot477 = $LASTEXITCODE
ssh @opts $target "cd '$stage/src' && /opt/rpi/bin/python3 -B tests/rpi_imgcheck/hardware_acceptance.py --camera 1 --model imx708 --out '$stage/rot708' --rotate 270 --repeat 1"
$rot708 = $LASTEXITCODE
"IMX477 exit=$rot477, IMX708 exit=$rot708"
scp @opts -r "$($target):$stage/rot477" "$local"
scp @opts -r "$($target):$stage/rot708" "$local"
```

Run the manual test in section 4's verified display session, first `camera=0`, then
`camera=1`, with a fresh output directory for each.

```bash
camera=0
out=$(mktemp -d "$stage/gui-rotation-$camera-XXXXXXXX")
/opt/rpi/bin/python3 "$entry" --camera "$camera" --resolution 1280x720 --roi-file "$roi" --roi-source json --capture roi --rotate 0 --analysis hide --hist-mode RGB+GRAY --number 1 --no-datetime --save-reference -o "$out"
```

1. Check the two information rows, EXP/AG and histogram. T/H/T/H must genuinely
   shrink/restore panels. Check D/Y/7/8 and ? in LIVE/REVIEW. Test E/G and W→R.
   During settling, stale pixels must not be presented as the new request's actual
   state.
2. Press R four times LIVE, checking orientation and return. Space then S at the
   initial angle; alternate R/S three times, waiting for saves. Obtain four PNGs
   from one request at 0/90/180/270°. Close with Q before verification.
3. Run the following pixel/dimension/ROI/sensor-timestamp comparison.
4. Reopen and draw manual ROI at all four angles, in full FOV and enlarged V view,
   including reverse bottom-right→top-left drags. T shows native coordinates;
   borders and saved crops must contain the chosen detail. U switches manual/JSON.
   W→R gain entry must preserve angle. Check a control error in compact view
   (such as excessive EXP). Record each camera separately.

```bash
/opt/rpi/bin/python3 - "$out" <<'PY'
import json, sys
from pathlib import Path
import cv2
import numpy as np

folder = Path(sys.argv[1])
base_image = None
for n, angle in enumerate((0, 90, 180, 270), 1):
    stem = f'img-{n:04d}'
    meta = json.loads((folder / (stem + '.json')).read_text())
    image = cv2.imread(str(folder / (stem + '.png')))
    assert image is not None and meta['rotation_cw_degrees'] == angle, stem
    assert list(image.shape[1::-1]) == meta['saved_size'], stem
    native = np.rot90(image, angle // 90)
    roi = meta['saved_xywh']
    timestamp = meta['camera']['frame_metadata']['SensorTimestamp']
    assert list(native.shape[1::-1]) == roi[2:] == [321, 241], stem
    if base_image is None:
        base_image, base_roi, base_time = native, roi, timestamp
    assert base_roi == roi and timestamp == base_time, stem
    np.testing.assert_array_equal(native, base_image)
    print(stem, angle, meta['saved_size'], roi, timestamp)
PY
```

Record control readback, GUI behavior and section 5 WYSIWYG results separately.
Copy these output directories using section 3's scp pattern.

## v0.1.4 acceptance on 1 December 2026

The Raspberry Pi 5 Model B Rev 1.0 (tr2, Trixie arm64, libcamera
`v0.8.0+rpt20261104`, OpenCV 4.10.0/Qt) had a CSI Camera Module 3 (IMX708,
Picamera2 index 0) and a Logitech C920 (046d:082d, index 1). The Python CSI
programs listed only the IMX708. Cam-imgcheck listed three IMX708 modes without
an explicit selector. `--camera 1` and the C920's exact `--camera-id` returned a
USB/UVC error before opening it. `camera-usb.py --list-cameras` still listed the
C920. With `LIBCAMERA_PIPELINES_MATCH_LIST=uvcvideo`, the attached C920 was the
sole libcamera device. The CSI commands reported that no supported CSI camera
was present, and the USB list still found the C920.

The existing native cam-preview 0.2.3 was rebuilt on the Pi. Its
`--list-cameras` reported only the IMX708, and the UVC-only pipeline listed no
cameras. The EGL/XWayland preview opened at 1280×720 and exited on timeout.

Both LIVE modes were measured with the same sensor mode (2), 4608×2592 main
stream, 30 ms exposure, analogue gain 2, manual WB gains 1.779141/2.313547,
1 D focus, 3200×1800 ROI, RGB+GRAY histogram and 90° rotation. Counts were
taken from new frames presented with HighGUI and new histogram samples over
roughly 12 seconds per mode.

| Mode | Live image rate (Hz) | Histogram rate (Hz) |
| --- | ---: | ---: |
| `verified` | 0.63–0.69 | 0.63–0.69 |
| `fast` | 12.68–14.32 | 4.71–4.74 |

In fast LIVE the harness pressed P, checked that the verified main reference
was visible, and sent Enter. The subsequent main still passed freshness and
three consecutive control checks. Both PNGs matched their saved SHA-256
digests, and the pair was within all digital comparison limits.
`--once --preview-mode fast` also saved a settled main still with full analysis.
For a manual retest on this camera configuration, run these flags from the
bundle root, substituting a dedicated output directory and running each mode
separately. In 0.2.0 FAST, press Space to present the main reference and S to
approve and save the pair.

```bash
python3 -B apps/capture/rpi/cam-imgcheck.py --camera 0 --sensor-mode 2 \
  --resolution 4608x2592 --shutter 30000 --ag 2 --awbgains 1.779141,2.313547 \
  --lens-position 1 --roi-px 704,408,3200,1800 --rotate 90 --hist-mode RGB+GRAY \
  --display-width 840 --display-height 610 --preview-mode fast --capture roi \
  --save-reference --output-dir "$out"
```

The two-CSI menu and the ELP identity (32e4:5234) were exercised with simulated
inventory. Physical IMX708 + ELP, two CSI cameras and unplugging the CSI flex
cable are open. Qt opened cam-imgcheck on the Wayland desktop with default
settings and with `QT_QPA_PLATFORM=wayland`. The transient failure from the
earlier office installation remains open. Its command and stderr were unknown.
The C920 `KeyError: 'size'` was a separate camera selection error. For any
recurrence, record the exact command, complete stderr and whether the window
appeared before exiting.

The Pi regression run passed 458 tests, including all 41 cam-imgcheck tests.
Two environment-specific tests were skipped (opt-in native keyboard shutdown
and the installer fixture for a machine without /opt/rpi).
The cam-imgcheck suite exercised camera menu selection, stream cadence, ROI
mapping and rotation, request cleanup on failure, and the retained verified
still path. Raw logs, test harnesses, captured images and checksums are retained
locally under `repo-build-reports/cam-imgcheck-0.1.4/`.
