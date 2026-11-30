# Cam-imgcheck v0.1.4

Check Raspberry Pi CSI camera exposure settings and still-image brightness.
The launcher is under `apps/capture/rpi/cam-imgcheck/`; its `source/` subdirectory
contains the SPi patch to the [v0.1.2 import](../testing/CAM_IMGCHECK_IMPORT.md). Its application-specific modules do not
replace other applications' shared code.

## Launch and dependencies

From the repository root, using Python with the camera dependencies:

```bash
python3 -B apps/capture/rpi/cam-imgcheck/cam-imgcheck.py --help
python3 -B apps/capture/rpi/cam-imgcheck/cam-imgcheck.py --version
python3 -B apps/capture/rpi/cam-imgcheck/cam-imgcheck.py --camera 0 --shutter 20000 --ag 2
```

`--shutter` is in microseconds and `--ag` is a multiplier. `--list-cameras` shows CSI
cameras with their original Picamera2 indices. A single CSI camera is selected
automatically. With several, a terminal opens the selection menu automatically
(`-i` is also accepted). In scripted use select `--camera INDEX` or `--camera-id ID`.
USB/UVC cameras are excluded. Use `--sensor-mode` and `--resolution WxH` for geometry.
`--awb`/`--awbgains R,B` controls white balance; `--lock-controls` freezes measured
startup EXP/AG/WB. Select an area with `--roi-file FILE` or `--roi-px X,Y,W,H`.
`--rotate`, `--format png|jpg` and `--output-dir DIR` control output.
`--start-mode review` starts in REVIEW. `--once` captures a headless still without
a displayed reference. Space/Enter captures a still. REVIEW S saves that still;
LIVE S requests P instead. P captures, compares and saves a new still. T displays
brightness differences and sensor timestamp separation. Q/Esc exits.

Dependencies are Python, NumPy, OpenCV, Pillow and, for camera use, Picamera2 and
libcamera. The GUI needs OpenCV HighGUI and a working display session. The bundle
does not declare universal minimum package versions. The current
[application installer](../installation/SCIENTIFIC_IMAGING_APPS.md) installs
`--app cam-imgcheck`; `scripts/install-rpi-python.sh` does not install it.
The bundled `source/scripts/install-cam-imgcheck.py --prefix PREFIX` is its older,
separate application-specific installation method, not a replacement lifecycle.

An absolute launcher path works from another working directory. `rpicam.json`,
ROI lookup and relative outputs remain working-directory based. `roi.json` lookup
uses current, parent and grandparent directories; an invalid nearest file is not
silently skipped. A bundled example is
`apps/capture/rpi/cam-imgcheck/source/examples/cam-imgcheck/roi.json`.

## WYSIWYG and limitations

`--preview-mode verified` is the default. It settles and analyses each displayed
full-size main frame. `--preview-mode fast` shows RGB lores without settling each
frame. The histogram and other lores statistics refresh at about 5 Hz. X changes
the LIVE mode and the footer shows the active mode.

Both modes use a fresh, settled main frame and full analysis for measurements,
including `--once` and P. From fast LIVE, P or Space/Enter first freezes and
displays a verified main reference. Press Enter, Space or P to approve it or
L to return to LIVE. AE/AWB can change images captured at different times.
Digital comparison uses the uncompressed frames.

One operator-confirmed tr2/IMX708 reference and still pair captured with v0.1.2
passed all nine digital limits at 42,906 µs, gain 2 and manual focus 1.0 D.
The low-contrast gray card was inconclusive. See the [platform matrix](../installation/PLATFORM_MATRIX.md) for the scope of each run.

## Tests and detailed guides

Run the camera-free application regressions from the repository root:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -IB apps/capture/rpi/cam-imgcheck/source/tests/rpi_imgcheck/test_imgcheck.py
```

The detailed bundle guides use `apps/capture/rpi/cam-imgcheck/source/` as their root:

- [Usage and arguments](../../apps/capture/rpi/cam-imgcheck/source/docs/cam-imgcheck/KAYTTO.md)
- [WYSIWYG path and measurement limits](../../apps/capture/rpi/cam-imgcheck/source/docs/cam-imgcheck/WYSIWYG.md)
- [Hardware acceptance procedure](../../apps/capture/rpi/cam-imgcheck/source/docs/cam-imgcheck/LAITETESTIT.md)
- [Version changes](../../apps/capture/rpi/cam-imgcheck/source/docs/cam-imgcheck/MUUTOKSET.md)
