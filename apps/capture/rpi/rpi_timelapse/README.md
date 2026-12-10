# Raspberry Pi timelapse (`tlcam-rpi.py`)

`tlcam-rpi.py` uses Picamera2 requests for Raspberry Pi cameras. It shares the
USB timelapse scheduler, capture-window accounting, CSV schedule parser and
OpenCV difference detector. Camera-specific controls and request freshness use
the existing RPi still-camera backend. The image and its metadata come from
the same capture request.

For an existing managed installation, run the focused update on the Pi from
the release checkout. The installed command uses the hardware Python.

```sh
./update.sh --app tlcam-rpi.py --plan
sudo ./update.sh --app tlcam-rpi.py
/opt/sci/bin-rpi/tlcam-rpi.py --version
```

Activate the hardware environment before starting an installed program:

```sh
conda activate /opt/rpi
cd /path/to/workdir
tlcam-rpi.py --camera 0 --auto-start --interval 2 --max-frames 5 --output-dir ./timelapse
tlcam-rpi.py --camera 1 --auto-start --interval 2 --max-frames 5 --iso 200 \
  --rgain 1.5 --bgain 2.5 --af-lock --output-dir ./timelapse
```

Use `--motion --motion-interval 1 --detect-interval 0.5` to enable a full-session
motion rule. The initial frame establishes a reference. The existing USB
detector compares raw RGB888 ROI pixels before any display transforms; its
`motion`/`change`, channel, metric, threshold, area, direction, denoise and
size controls are available as `--detect-*`. `--motion-hold` and
`--motion-return` use the existing USB burst scheduler. `--schedule FILE`
loads the existing tlcam CSV interval and motion events. A trigger saves a
before/after PNG pair and a JSON metadata record for the requests. Normal
numbered images continue on the absolute timing grid; a detection frame is
reused for an immediately triggered motion capture when accepted by the
scheduler, with the same request metadata. No motion pair is saved when
automatic saving is paused.

Exposure is entered in milliseconds. `--iso` and `--ISO` are alternatives to
`--gain`; ISO 100 means analogue gain 1x on this agreed gain-based scale.
Digital gain remains separate. Manual white balance needs both `--rgain` and
`--bgain`, which disable AWB. IMX708 supports continuous AF (`--af-mode auto`),
one verified AF cycle followed by Manual lock (`--af-lock`), or explicit
`--lens-position` in dioptres. Unsupported AF controls are rejected by the
camera backend. One-shot AF runs before the capture clock starts.

Working-directory `rpicam.json` and `roi.json` discovery follows the existing
RPi still-camera rules; `tlcam-rpi.json` is an optional timelapse overlay.
Relative `--output-dir` is resolved from the working directory. The session
JSON records configuration hashes, camera and sensor settings, requested controls,
same-request readbacks and the requested gain-based ISO. Numbered JPG/PNG images, a frame JSONL, image,
timing and camera-value CSV files, and motion pairs are stored in the session
directory. `--force` permits replacing numbered files in a non-timestamped
directory; otherwise existing numbers are rejected.

JPEG and PNG capture metadata include the actual exposure of the saved
request, when reported, plus the acquisition timestamp and camera model.
`--artist NAME` and `--copyright TEXT` set optional image credits. The working
directory's `artist.txt` can supply Artist, and `--legacy-copyright` explicitly
uses the Artist as Copyright. The
[metadata specification](../../../../docs/architecture/CAMERA_IMAGE_METADATA.md)
describes precedence, portable paths and omitted fields.

## Align, start and stop

On the Pi desktop, start with `--preview` and omit `--auto-start` to aim and
focus before starting the clock. The READY picture updates while the terminal
waits. Press Enter in the picture window or accept the terminal prompt to
start. Answer `n` in the terminal to leave without starting a session.
`--auto-start` retains the unattended workflow. `--no-preview --auto-start`
runs without a desktop. To display the window when launching over SSH, use
the active desktop's display environment.

| Key | Action |
|---|---|
| Enter | Begin the measurement while READY. |
| ? | Show or hide the keyboard guide. |
| P | Freeze the displayed frame. Press again to resume the live view. |
| O | Turn the picture off in the open window. Press again to restore the live view. |
| [ or ] | Lower or raise the displayed preview FPS limit, including while paused or off. |
| Space or V | Show the configured ROI or the full field of view. |
| F | Toggle fullscreen. |
| R, G, I | Rotate the view, toggle grayscale or toggle inversion. |
| T | Toggle status text. |
| Q or Esc | Close the preview for this session. Scheduled imaging continues. |
| Ctrl+C in the terminal | Finish the current image, write the session summary and release the camera. |

The window keeps its last image during capture. Pause, preview off, help and
display transforms leave the capture schedule and saved pixels independent of
the display. Configure measurement rotation and ROI before launching. Use
`--preview-fps` (1–30, default 2) to set the initial upper limit on display updates.
The speed steps are 1, 2, 3, 5, 10, 15, 20, 25 and 30 fps. Actual rendering
depends on camera frame delivery and available time between captures. The
display limit does not change the source `--fps` or measurement interval.
`--preview-width` selects the lores width, up to the capture width. The preview
fits the window while preserving aspect ratio. The default `--text-style overlay`
shows text directly over the image. Choose `--text-style panel` for text on a
black background. Existing schema 1.0 camera and timelapse settings still apply.

The READY view and expanded help below were captured from the timelapse
window on the Raspberry Pi desktop using a synthetic focus chart.

![READY view with the compact shortcut bar](../../../../docs/testing/phase2/timelapse-ready.png)

![Paused preview with the expanded keyboard guide](../../../../docs/testing/phase2/timelapse-help.png)

## Timing and diagnostics

The scheduler aligns the start near a wall-clock second and uses absolute
monotonic targets thereafter. `scheduled_s`, `capture_start_s` and
`frame_received_s` in the images CSV describe different events. The frame JSONL
contains the sensor timestamp from the accepted request. Motion observations
yield to an imminent scheduled shot. Allow room for the capture budget when
choosing the normal and motion intervals. Expired slots appear in the events
file and in the final missed count.

Normal output shows the image number, local dispatch time, monotonic elapsed
time and capture-to-save duration. Date and UTC offset appear when either
changes. The summary shows saved, failed and missed images, duration and
termination reason. Use `--quiet` to omit the per-image rows. Add `--verbose`
for configuration sources and resolved controls.
`--debug` also emits camera and preview diagnostics. A failed run can leave
images with incomplete sidecars. Keep the directory, inspect the session JSON,
frame JSONL and timing CSV, then correct the cause before starting a new run.

[Architecture and timing semantics](../../../../docs/architecture/RPI_TIMELAPSE.md) · [Test results and user acceptance](../../../../docs/testing/PHASE_2_ACCEPTANCE.md)
