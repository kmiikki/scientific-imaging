# CamPreview RPi v1.1.2

This Python Picamera2 preview displays live frames and metadata from the same request. It opens the camera once per session and saves no images or sessions. It is separate from the C++ preview. The GUI, camera callback, and control worker run independently; the latest-frame slot drops display backlog.

The managed `campreview-rpi.py` runs with `/opt/rpi/bin/python3`. Use that interpreter when launching the script from source. Check the connected cameras and their Picamera2 indices with `--list-cameras` and substitute the index for your camera in the examples. Run from a directory without an unrelated auto-discovered `roi.json` when requesting a centered ROI. Configuration and ROI discovery follow the working directory, while imports follow the program location.

The window fits the available desktop and follows the preview's aspect ratio
when the view or rotation changes. Use T to toggle text, F for fullscreen, and
Tab when the shortcut panel has multiple pages. Space switches between an
available ROI and the full field. The shortcut remains visible when an ROI
has yet to be set. Zoom, rotation, and desktop scaling affect
the displayed image. Sensor modes and control readbacks refer to the acquired
stream. The frozen view holds the image and its metadata. Its separate
**LIVE controls** line shows current control readback.

```bash
# In an SSH shell; source conda.sh only if conda is not already initialized.
. /opt/conda/etc/profile.d/conda.sh
conda activate /opt/rpi
python -c 'import sys; print(sys.executable)'  # /opt/rpi/bin/python
export PATH="/opt/scientific-imaging:$PATH"

# IMX477: manual-focus hardware; local display from SSH
DISPLAY=:0 XAUTHORITY="$HOME/.Xauthority" QT_QPA_PLATFORM=xcb \
  campreview-rpi.py \
  --camera 0 --width 1280 --height 720 -m 0 --iso 150 -e 20 \
  --rgain 3.0491521 --bgain 1.5196372

# IMX708 NoIR: explicit manual lens position in dioptres
DISPLAY=:0 XAUTHORITY="$HOME/.Xauthority" QT_QPA_PLATFORM=xcb \
  campreview-rpi.py \
  --camera 1 --width 1280 --height 720 -m 0 --iso 150 -e 20 \
  --rgain 1.1971209 --bgain 1.9510560 --lens-position 0.619017
```

`--iso` and `-g/--gain` are mutually exclusive. Gain-based ISO means **ISO 100 = analogue gain 1x**. DigitalGain is separate and is never included in ISO. The camera's analogue gain bounds are checked without clipping. Omitting both retains the existing gain default. CLI and terminal exposure values use **milliseconds**; libcamera metadata uses microseconds internally. The display keeps requested and reported exposure separate in milliseconds, and analogue and digital gains separate. Readback is a camera-reported setting, not an independent physical integration-time measurement.

| Key | Action |
|---|---|
| Space | Switch ROI/FOV when a distinct ROI exists; FOV shows the ROI rectangle |
| R | Rotate 0/90/180/270 degrees |
| P | Freeze/unfreeze image with its paired metadata; camera remains live |
| Z | Zoom 1/2/4/6/8× around the pointer |
| G / I | Grayscale / inverse display |
| T / F | Toggle text / fullscreen |
| E | Exposure menu in the SSH terminal: auto/manual, milliseconds, analogue gain |
| W | White balance menu: auto or red/blue gains |
| A | AF menu on AF cameras: continuous auto, one-shot lock, distance, LensPosition, restore |
| + / - | Step exposure by about one third EV |
| B | Set analogue gain in the terminal |
| 0 | Return to auto exposure |
| Q / Esc | Exit and release camera; window close and Ctrl+C also exit |

For E/W/A, type answers in the interactive SSH terminal and return focus to the preview window. `cancel` or `q` cancels. IMX477 has no AF menu and explicit AF options are rejected. IMX708 `--focus-distance` accepts `75mm`, `7.5cm`, `0.075m`, and `inf`; LensPosition is in dioptres. Metadata states do not prove optical sharpness.

`--camera INDEX`, `-n/--camera-number N`, `--device ID`, and `-i/--interactive` select a camera. `--list-cameras`, `--list-capture-modes`/`--list-sensor-modes`, and `--list-resolutions` inspect it. `--sensor-mode INDEX`, `--width/--height`, `--fps`, `--min-fps`, and `--strict-min-fps` choose geometry and timing. Mode listing includes size, bit depth, advertised FPS, and crop. Startup shows the camera and preview size and target rate. Add `-v` or `--verbose` for the selected sensor mode, resolved configuration, source files, and measured timing. `--debug` also shows backend diagnostics and request verification. The default favors a usable full-FOV mode and output up to 1280 pixels wide, with a preferred 30 fps target. Verbose output reports callback FPS separately. Long exposure may reduce delivered FPS; strict minimum FPS rejects incompatible settings.

`rpicam.json` is inherited from the working directory and two parents; camera-specific settings override defaults and CLI options override both. `--config FILE` selects one source. ROI priority is `--fov` (disable), explicit `--roi FILE`, embedded configuration ROI, discovered `roi.json`, then centered `--roi-width/--roi-height` or `-m/--mode` 0..6 (320×240, 640×480, 800×600, 1024×768, 1280×1024, 1920×1080, full FOV). ROI JSON 1.0 and optional adjacent `roi-camera-metadata.json` use the existing shared validation and sensor-crop mapping. A cropped mode without sufficient reference metadata shows FOV and an ROI error instead of moving the ROI silently.

The normal window follows the displayed ROI/FOV aspect ratio and is recreated when that ratio changes; a tiny transient HighGUI image rectangle is ignored during startup. Fullscreen preserves aspect ratio, so a portrait image on a landscape screen still has unavoidable side space. The original frame, ROI coordinates, and any captured pixels are unaffected by display scaling, rotation, zoom, or freeze. Freeze retains the selected frame and metadata while labeling newer live controls separately. Manual controls show SETTLING until three fresh post-change metadata matches, then VERIFIED; slow delivery does not block the GUI. Rapid requests use the existing bounded command queue. This live preview does not use EXP's per-candidate exposure fence.

`--auto-exposure`/`--no-auto-exposure`, `--auto-wb`/`--no-auto-wb`, `--rgain`/`--bgain`, `--af-mode`, `--af-lock`, `--temperature-warn`, and `--rotate` retain their existing meanings. This program writes no settings or ROI files. Camera-specific visual acceptance and throughput remain separate from software tests.

Use DISPLAY/XAUTHORITY from an authorized active display session. The example
`XAUTHORITY="$HOME/.Xauthority"` is appropriate only if that file belongs to the
active session; setting variables alone does not establish a working display.
The current application installer uses `/opt/sci/bin-rpi/`; the flat
`/opt/scientific-imaging` layout above belongs to the older installation method.

Exposure and analogue gain use separate prompts. Enter accepts the displayed
mode or value, and `cancel` discards the change. The camera can retain the
other control when libcamera exposes independent exposure and gain modes.
With coupled controls, manual exposure holds gain and the preview reports when
returning to automatic exposure also returns gain to automatic.
