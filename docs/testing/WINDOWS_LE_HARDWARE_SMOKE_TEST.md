# Windows 11 — VRECORDER Light Edition Hardware Smoke Test

This is a short user-operated M1–M3 acceptance procedure. It does not install
software, alter drivers/registry/PowerShell policy or implement camera controls.
Historical A–I results came from separate runs, not one uninterrupted acceptance
run. They do not establish universal high-FPS or driver support.

## Dependencies and preparation

Copy the complete Scientific Imaging USB application tree to Windows. Use an
existing compatible Python environment, NumPy, OpenCV with **HighGUI** (not only a
headless build), shared-module dependencies and FFmpeg/FFprobe with DirectShow.
Do not run native/build.sh on Windows.

Close other camera clients yourself. The tool does not kill unrelated FFmpeg
processes. Choose a separate local **NTFS test directory**, not a research-data
folder. Default recording duration is 10 s, allowed 10–30 s; the procedure has
seven short recordings plus idle previews/finalization, not a soak. Verify:

```powershell
Set-Location C:\work\scientific-imaging\apps\capture\usb
python --version
python -c "import sys, struct, cv2, numpy; print(sys.executable); print(struct.calcsize('P')*8); print(cv2.__version__, numpy.__version__)"
ffmpeg -version
ffprobe -version
```

Python/FFmpeg are never changed automatically. If python resolves to the Store
alias or wrong interpreter, provide the existing interpreter's full path with
`-Python`.

## Launch

From the USB directory in PowerShell:

```powershell
.\tools\windows_le_smoke.ps1 -OutputDir C:\Temp\VRecorderTests -Duration 10
```

To select the existing environment and FFmpeg tools explicitly:

```powershell
.\tools\windows_le_smoke.ps1 `
  -Python C:\work\venv\Scripts\python.exe `
  -FFmpeg C:\tools\ffmpeg\bin\ffmpeg.exe `
  -FFprobe C:\tools\ffmpeg\bin\ffprobe.exe `
  -OutputDir C:\Temp\VRecorderTests -Duration 10
```

If policy blocks .ps1, use Python directly. **Do not bypass/change ExecutionPolicy;
administrator rights are unnecessary.**

```powershell
python .\tools\windows_le_smoke.py --output-dir C:\Temp\VRecorderTests --duration 10
```

Preflight only, without a camera stream:

```powershell
python .\tools\windows_le_smoke.py --output-dir C:\Temp\VRecorderTests --preflight-only
```

Preflight records OS/Python/architecture/executables, imports, tool versions/builds/
paths/hashes, dshow input, FFV1, Matroska/tee/FIFO and required FIFO options. It tests
NTFS hard-link/no-overwrite/atomic metadata primitives and the actual M3 graph with
a synthetic source, without camera or GUI. Missing prerequisites block hardware
stages. HighGUI availability alone does not qualify a visible window.

## Camera and mode selection

Select the intended PnP camera by number; name, VID:PID, interface and instance_id
are displayed. Existing shared/LE DirectShow helpers resolve exact physical
identity for same-name/composite devices. Friendly name is not a fallback;
ambiguity blocks the test.

Select an actually advertised LE-compatible endpoint mode. Smaller/moderate-rate
modes appear first, but 640×480 is not an assumed capability. Explicit selection
requires all four geometry/format/rate fields:

```powershell
python .\tools\windows_le_smoke.py --output-dir C:\Temp\VRecorderTests `
  --instance-id 'USB\VID_XXXX&PID_YYYY\ACTUAL_INSTANCE' `
  --width 640 --height 480 --fourcc MJPG --fps 30
```

Replace identity/mode with real device values; interpolated FPS values are rejected.
Full friendly-name/PnP/moniker/mode details stay in the private local report.

Hardware stages use the same Recorder source/mode/control/preview path as LE. F
also runs the actual CLI in a subprocess. User configs are unchanged: API tests
use explicit test mode/current driver controls; F's fresh WD/P/GP directories use
the existing schema helper. Actual exposure/gain/WB remain unknown, not verified
auto state. Manual controls/readback belong to a later separate acceptance stage.

## ROI and preview

Select ROI with the existing separate tool, then supply shared roi.json:

```powershell
.\tools\windows_le_smoke.ps1 -OutputDir C:\Temp\VRecorderTests -Roi C:\experiment\roi.json
# or
python .\tools\windows_le_smoke.py --output-dir C:\Temp\VRecorderTests --roi C:\experiment\roi.json
```

Shared schema, source-size, relative opt-in, bounds and alignment checks remain.
VRECORDER policy requires even x/y/w/h and exact crop. ROI is not generated
implicitly. Missing/invalid optional ROI leaves D NOT RUN with a reason; rerun
with a valid resource. FOV needs no ROI. Source ROI is not copied into the default
shareable ZIP.

Preview shows full FOV even during ROI recording. Outline is display-only and an
optional acceptance observation. Default width/FPS is 640/10; override with
`-PreviewWidth 960 -PreviewFps 5` or `--preview-width 960 --preview-fps 5`.
Shared aspect-ratio checks remain; preview does not change recording mode/FPS/PTS.
Stay at the machine for GUI stages.

## Stages and user observations

| Stage | Acceptance |
|---|---|
| A | Idle FOV; user confirms visible image, GUI render/raw-frame evidence; normal release |
| B | FOV, preview off, manual stop; MKV/PTS/JSON/log and return code |
| C | FOV + preview; user confirms full FOV during recording |
| D | Exact ROI + preview; output dimensions match target; full FOV remains visible |
| E | Idle→record→idle→record→idle in one Recorder; both finalized; all three idle views confirmed |
| F | Actual duration/auto-record CLI with immediate stdin close; publication/sane PTS span show EOF did not truncate; headless preview off |
| G | Close **only preview** during first five seconds with X/q; progress continues; normal stop/publication; confirm prior FOV visibility |
| H | All owned FFmpeg/app processes reaped and GUI/raw workers closed; no global taskkill |
| I | Invalid ROI/unsupported manual controls rejected before capture; actual preparation with mocked discovery is admission testing, **not control hardware acceptance** |

Answer y/n. Process launch alone is insufficient: user confirmation and render
evidence are required. E releases the restored idle owner before spawning the
next recording. Friendly-name queries alone cannot prove released ownership.

The hardware package does not inject receiver/GUI hangs. Synthetic M3
stall/overflow/failure tests are separate; G checks actual window closure.
Observations do not promise pixel quality or cadence. To select stages:

```powershell
python .\tools\windows_le_smoke.py --output-dir C:\Temp\VRecorderTests --skip D G
```

H cannot be skipped. Missing ROI or skipped stages are not PASS. Recording does
not wait for Enter; confirmation follows capture or occurs in idle. Idle source
stays open during confirmation, so do not leave it unattended. Ctrl-C uses bounded
cleanup and reports retained results. Do not unplug the camera deliberately.

## Outcomes, PTS and integrity

PASS means performed and satisfied; FAIL performed but unsatisfied; NOT RUN means
user selection/optional resource/preflight-only; BLOCKED means environment/camera
or prior unsafe cleanup prevented execution. Overall PASS needs every A–I stage;
partial runs are NOT RUN, not full hardware acceptance. Exit: 0 PASS, 1 FAIL,
2 BLOCKED/NOT RUN.

Each representative clip needs nonempty matching-stem MKV/PTS/JSON/log, one FFV1
video stream, correct geometry, publication/returncode, packet/sidecar counts,
zero origin, nondecreasing PTS and packet→relative-ms→sidecar agreement to six
decimals. Duplicates stay. Report min/max/median gap and `(N−1)/span`; >2× requested
period is a gap alert, not exact loss count. Preserve time_base/provenance.

Preview slot/overflow, FFmpeg source-drop counts and PTS gaps are separate domains.
Unknown upstream/sensor loss or exposure-start cannot be reconstructed from nominal
FPS. Reduced native CRC coverage remains COMPLETED_WITH_INTEGRITY_WARNINGS;
warning alone does not fail usable publication. Manual-control/readback acceptance
remains separate.

## Reports and privacy

Every run uses an exclusive directory:

```text
C:\Temp\VRecorderTests\windows-le-smoke-YYYYMMDD-HHMMSS-xxxxxxxx\
  summary.json / summary.md
  environment.json / camera-discovery.json / tests.json / pts_analysis.json
  logs\
  evidence\
  recordings\
C:\Temp\VRecorderTests\windows-le-smoke-YYYYMMDD-HHMMSS-xxxxxxxx.zip
```

Full private reports retain paths, PnP/moniker, technical details, build/hash data,
metadata and raw logs. camera-discovery.json is generated discovery, not a copy of
the user's source configuration. Idle logs are snapshotted before handoff/close;
normal cleanup removes the library's own temporary idle log. Tool temporaries use
run evidence storage.

**The default ZIP uses a technical allowlist:** status/category, mode/VID:PID/
interface, PTS statistics/provenance, artifact hash/size, import/features and
redacted build flags. Raw paths, usernames, friendly names, instance_id/moniker,
arbitrary error text and original configs/metadata are omitted. ZIP logs contain
redacted line/category counts +SHA256, not raw text. FFmpeg can embed identifying
data almost anywhere in an error message.

Videos, raw images, preview frames/snapshots and source configs are excluded by
default. Originals remain local. Deliberately opting into MKVs:

```powershell
.\tools\windows_le_smoke.ps1 -OutputDir C:\Temp\VRecorderTests -IncludeVideos
# or --include-videos
```

Opt-in can include retained private/synthetic MKVs containing research/personal
data. Inspect before sharing. The tool uploads nothing. Normally share only the
default redacted ZIP; select/redact necessary raw error lines separately rather
than sending a complete recordings folder.

## Windows limitations and historical evidence

Earlier user-supplied Windows evidence supports named FOV/ROI/preview/reopen/
duration/window-close/cleanup/publication paths. It does not qualify all nested
Jobs, faults, power loss, controls, long soaks or high-FPS behavior. Synthetic
graph/features are not camera/driver acceptance; cleanup concerns owned processes,
not a global process audit.

Earlier Linux-only preflight correctly reported A–I BLOCKED and produced a redacted
ZIP without media; that was fallback-reporting evidence, not Windows hardware
PASS. The PowerShell launcher still needs actual Windows parser/host qualification
where not independently tested. Historical camera-free regressions and a rerun
after a remux crash do not establish its cause or universal platform acceptance.

### Release clarification, 2026-10-14

Local discovery is named camera-discovery.json so inherited camera.json lookup
cannot mistake it for user configuration. Requested mode/rate is checked separately
from negotiated source and observed packet timing. High requested FPS and smoke
functional PASS do not by themselves prove target FPS. Report actual packet-derived
rate, gaps and source diagnostics; do not invent a tolerance or reclassify unsupported
manual controls as applied. Keep these limits when interpreting historical A–I
runs and when qualifying a new camera/build.
