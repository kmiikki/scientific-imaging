# VRECORDER Light Edition for Raspberry Pi

`vrecorder-le-rpi.py` ports the current Linux USB Light Edition workflow to Picamera2. It records one lossless FFV1 v3 stream in Matroska at a time. `start [duration SECONDS]`, `stop`, `status`, `preview on/off/status/width/fps`, `recording fov/roi`, `roi show/load FILE`, and `close` are terminal commands. `--auto-record --duration N` records once and exits. The numbered `record0001` stem and `.mkv`, `.pts`, `.json`, `.log`, and `.timestamps.jsonl` artifacts follow LE's publication model. An unready recording is cancelled without publishing a video. LE intentionally rejects motion resources and multiple automatic recordings, as does the current USB LE source.

Run with `conda activate /opt/rpi`; the shebang is `#!/usr/bin/env python3`. Examples after installation:

```sh
cd ~/recording-session
vrecorder-le-rpi.py --camera 0 --sensor-mode 1 --resolution 1280x720 --fps 10 --iso 200 --exposure 8 --rgain 1.5 --bgain 1.5 --auto-record --duration 12 --output clips
vrecorder-le-rpi.py --camera 1 --sensor-mode 1 --resolution 1280x720 --fps 10 --iso 200 --auto-wb --af-mode auto --auto-record --duration 12 --output clips
vrecorder-le-rpi.py --camera 1 --sensor-mode 1 --resolution 1280x720 --fps 10 --af-lock --auto-record --duration 12 --output clips
vrecorder-le-rpi.py --camera 1 --sensor-mode 1 --resolution 1280x720 --fps 10 --lens-position 1.0 --auto-record --duration 12 --output clips
vrecorder-le-rpi.py --interactive
```

`--iso` and `--ISO` are aliases and exclude `--gain`. This is the agreed gain-based scale, ISO 100 = analogue gain 1×; it excludes DigitalGain. Manual exposure is in milliseconds. `--rgain` and `--bgain` must be supplied together and disable AWB. When automatic exposure, WB, or continuous AF is chosen, that automatic control remains active during recording. IMX708 supports continuous AF, a successful one-shot AF followed by verified Manual LensPosition lock, and an explicit manual LensPosition. IMX477 has no AF controls. Interactive setup offers the same exposure, gain/ISO, WB, and focus choices before opening the stream. Fixed controls are checked against camera limits and frame metadata; requests and reported values remain separate in the JSON and per-frame JSONL.

The source request's RGB888 array and metadata are copied together; that request is released by the shared Picamera2 backend. The application never duplicates a frame to fill a time gap. `SensorTimestamp` (nanoseconds) determines the recording PTS and duration. The installed FFmpeg Matroska muxer stores a 1 ms time base; exact sensor timestamps are preserved in `.timestamps.jsonl` and container PTS is checked against them within 1 ms. Nominal FPS is an acquisition limit, not a measured elapsed time. A bounded two-frame application queue counts any dropped frames in final metadata. Recording uses BGR0 FFV1 losslessly. A read-only FFmpeg decode and FFprobe packet, geometry, and PTS checks run before publication. Reduced slice-CRC localization is disclosed as an integrity warning.

`rpicam.json`, shared `roi.json`, and relative output paths follow current working directory discovery and resolution. An optional LE `video.json` may set recording, preview, and output options. Its USB camera selector/settings are rejected in the RPi port; use `rpicam.json` and RPi CLI controls. Select the advertised sensor mode with `--list-modes` before choosing FPS and geometry. A manual exposure must fit the requested frame period; the reported `FrameDuration` is verified within 50 µs or 1%, whichever is larger. The fixed frame period and Picamera2 delivery may limit achievable frame rate. Unsupported encoder or control combinations fail explicitly.

Preview appears on the local RPi display using the active `DISPLAY` and `XAUTHORITY`. `V` or Space switches FOV/ROI, `F` fullscreen, `T` text, `R` rotation, `G` grayscale, `I` inverse, and `Q` or Escape closes only the preview. Text defaults to overlay; `--text-style panel` selects a black-backed panel. All preview effects are display-only. Terminal `close`, recording duration, and Ctrl+C finalize the clip and release camera and encoder resources. When starting from SSH, set the same display environment as other installed RPi camera programs.

This port has targeted offline and short device checks. Extended throughput, storage-failure recovery, and broad sensor-mode acceptance remain separate validation work.
