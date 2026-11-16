# Linux VRECORDER LE: bounded hardware smoke test

Run from a host terminal with access to the selected USB camera's `/dev/video*`.
`apps/capture/usb/tools/linux_le_smoke.py` uses the shared LE Recorder and
platform-independent artifact/PTS/preview checks. No project C build or long soak
is required.

## Before camera capture

Provide the [LE dependencies](../architecture/VRECORDER_LIGHT_EDITIONS.md), choose
an empty test-output directory and close your other capture application normally.
The smoke tool checks fuser visibility; busy/unknown ownership blocks the test
without terminating unrelated processes.

```sh
cd apps/capture/usb
python tools/linux_le_smoke.py --preflight-only --output-dir ./linux-le-tests
python vrecorder_le.py -i --preview off
```

Preflight checks the environment, publication primitives and a synthetic
preview/FFV1 graph without opening a camera; stages A–I are NOT RUN. The second
command lists modes; exit with close before running smoke. Replace the example
with a complete actually advertised device/mode:

```sh
python tools/linux_le_smoke.py \
  --device /dev/v4l/by-id/SELECTED-CAMERA-video-index0 \
  --width 640 --height 480 --fourcc MJPG --fps 30 \
  --roi /path/to/existing/roi.json --duration 10 --output-dir ./linux-le-tests
```

`--camera-key` + `--serial` are also supported. `--exposure MS` requests manual
exposure; otherwise shared AE is requested. Each clip is 2–30 s, default 10 s;
this is not a 20/40-minute soak. `--skip` selects stages. `--headless` leaves GUI
stages A/G NOT RUN and makes C/D/E transport-only checks, not visual acceptance.

## Stages and interpretation

| Stage | Check |
|---|---|
| A | Idle FOV preview, user confirmation |
| B | FOV, preview off |
| C | FOV + FOV preview |
| D | Exact ROI + FOV preview; NOT RUN without valid ROI |
| E | Two sequential recordings in the same LE instance |
| F | Actual CLI, duration, stdin EOF and finalization |
| G | Close only GUI within first five seconds; recording continues |
| H | Owned-child cleanup and final camera ownership |
| I | Reject unadvertised mode before capture |

Use ≥10 s for G. Normally A/C/D/E/G request visual confirmation. Headless cannot
produce full A–I hardware PASS. Each stage is PASS/FAIL/BLOCKED/NOT RUN. Missing
device visibility despite sysfs presence is HARDWARE ACCESS BLOCKED; discovery
without matches is not proof of physical disconnection.

Outputs include summary.json/summary.md, camera-discovery.json, evidence/, logs/
and recordings/. PTS is checked against fresh FFprobe packet data: count,
first/last, min/median/max intervals, duplicates, measured FPS and gap alerts.
Source/preview diagnostics remain separate. Negotiated header FPS and measured
packet rate are distinct. recording_pass is separate from fps_target_met:null;
there is no invented tolerance or automatic performance acceptance.

Exit 0: all required stages PASS; 1: some FAIL; 2: BLOCKED/NOT RUN or preflight-only.
Reduced CRC coverage is a warning, not automatic recording failure. Raw reports
may contain identities, paths and images; keep them local. Linux smoke does not
create a public ZIP or upload logs.

## Hardware qualification boundary

Software-only runs and hosts with masked video nodes do not establish physical
camera acceptance. Run from an authorized host terminal and separately qualify
ARM64, device modes, GUI and throughput. Do not change device permissions or use
privileged capture to conceal an inaccessible test environment.
