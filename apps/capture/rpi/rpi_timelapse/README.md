# Raspberry Pi timelapse (`tlcam-rpi.py`)

`tlcam-rpi.py` uses Picamera2 requests for Raspberry Pi cameras. It shares the
USB timelapse scheduler, capture-window accounting, CSV schedule parser and
OpenCV difference detector. Camera-specific controls and request freshness use
the existing RPi still-camera backend. The image and its metadata come from
the same capture request.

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
JSON records source paths, camera and sensor configuration, requested controls,
same-request readbacks, and ISO. Numbered JPG/PNG images, a frame JSONL, image,
timing and camera-value CSV files, and motion pairs are stored in the session
directory. `--force` permits replacing numbered files in a non-timestamped
directory; otherwise existing numbers are rejected.

`--preview` shows the current FOV or ROI on the Pi's local display. Space/V
switches ROI/FOV, F toggles fullscreen, R rotates, G toggles grayscale, I
toggles inverse, T toggles text, and Q/Esc closes the preview only. `Ctrl+C`
ends the session after the current image. Preview transforms are independent
of saved images and motion detection. Preview text is drawn directly over the
image by default (`--text-style overlay`); use `--text-style panel` for white
text on a black background. `--no-text` and T hide the text in either style.
The `preview.text_style` field in `tlcam-rpi.json` accepts the same values.
The minimal HighGUI window omits its toolbar and status bar; image fitting
preserves the complete FOV and its aspect ratio, adding black bars only when
the window shape requires them. For SSH launch, use the current local display's
`DISPLAY` and `XAUTHORITY` values and a local X session.
The window closes when the session ends. A motion burst can exhaust
`--max-frames` much sooner than the normal interval suggests. For a bounded
live preview check, use `--duration` without `--max-frames` and allow enough
time to observe ROI/FOV changes. The terminal prints a final preview diagnostic
line with image-show and GUI-poll counts, thread identifiers, visibility and
window geometry.

The normal capture grid is based on absolute `perf_counter` targets after
camera startup and the established wall-second busy-wait alignment. Camera
request delivery, exposure, encoding and disk I/O can make a slot late or
missed; the original grid never shifts to compensate. Detection reads are
deferred near a scheduled capture. Picamera2 request latency and sensor frame
period limit motion-observation cadence. `--interval` and
`--motion-interval` must leave room for the estimated capture window.
