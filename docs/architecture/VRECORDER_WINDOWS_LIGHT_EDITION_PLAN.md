# VRECORDER Windows Light Edition design

The historical proposal dates to 2026-10-13. The
[release clarification](#windows-le-release-14102026) below describes implemented
M1–M3 and bounded Windows evidence; the original proposal is not a statement that
LE is still absent. Later controlled-start/source-time behavior is documented in
[current variants](VRECORDER_LIGHT_EDITIONS.md).

## 1. Purpose and user contract

vrecorder_le.py is a smaller VRECORDER variant with familiar camera/mode/control/
configuration/start/stop/status, names, metadata, packet PTS and safe finalization.
It is not a second general recorder. ROI is selected externally and loaded using
existing roi.json; recording chooses FOV or exact source-pixel ROI without resize.
Preview Yes/No reuses the existing concept. Yes targets full-FOV preview during
recording with ROI borders; No omits the branch. No separate preview ROI toggle.
Same-stem .pts is mandatory and packet-derived, never frame-index/FPS.

Idle-only preview (option A) is not a silent substitute for Yes. Recommended option
B shares the recording owner; if isolation fails, any reduced A release needs an
explicit separate decision, not an invented acceptance pass.

## 2. Scope

LE v1 excludes Program/Phase/Coordinator/TransitionEngine integration, automatic
FPS/ROI changes, motion, persistent packet gates and full native slice-CRC maps.
One recording is active; multiple manual clips retain logical UI/output context
but reopen physical ownership per process. Full Linux runtime/policy remains
separate. LE is an application-owned module in vrecorder with one small USB-root
entrypoint, not copied Session code, a second Windows tree or a broad new backend
framework.

## 3. UI and configuration

Startup order: config summary→exact camera→advertised mode→controls→ROI→preview
Yes/No→idle/status/start. Config/CLI supplies values; prompt only for missing ones.
camera.json owns source/controls/selector; video.json recording/preview/output/
integrity preferences; roi.json the resource. GP→P→WD/explicit/CLI precedence stays.
No le.json/ui.json. video.json retains program vrecorder-usb.py; Windows instance_id
comes from the supported shared camera selector or CLI, not an assumed unchanged
Linux configure path. Unsupported program/motion/repeated-auto-record requests
must be visible and rejected rather than silently ignored.

| Command | LE semantics |
|---|---|
| start [NAME] | New recording using existing naming/reservation |
| stop | Finalize then return idle |
| close/exit/q | Finalize active capture and release owners |
| status / verbose | SOURCE/PREVIEW/RECORDING; unsupported programs/motion visible |
| preview on/off/width/fps/status | Display intent within startup transport ceiling |
| recording fov/roi | Idle-only next-clip geometry; busy while recording |
| roi show/load FILE | Existing schema/provenance; load idle-only |
| fps / source controls | Idle-only next-open validation/readback |
| program/camera-program/trigger | Unsupported, not parse-and-ignore |

Effective LE preview is FOV+ROI outline regardless of inherited follow/fov/roi
preference; do not rewrite shared config or Full's distinct view semantics.
Explicit headless creates no window and reports GUI=none. Product GUI support is
required, while users can choose No/headless. GUI Yes requires a real HighGUI image,
not a silent console fallback.

## 4. External ROI selection

Use the separate [ROI editor](../../apps/roi/editor/roi-select.py) with a source-FOV
image, load its existing resource, show path/hash/status and source-validated bounds,
preview full FOV/border, then choose recording ROI/FOV. Do not open a second live
selector during recording; release LE ownership or use an offline image.

Schema retains image.width/height and inclusive x0/y0/x1/y1/width/height, with
x1=x0+width−1, y1=y0+height−1. Require positive in-bounds width/height and even
x0/y0/width/height under the existing conservative 4:2:0/4:2:2 policy.
`crop=w:h:x0:y0:exact=1` must not rescale, interpolate, move/grow/shrink or rescue
alignment. Output is ROI w/h or FOV W/H; pixel-format conversion is separate from
sensor-data identity. create_roi's grow default is not an exact-video repair.

relative_enabled is explicit opt-in: report RELATIVE_RESOLVED and resolved integer
bounds, never infer them from display scale or apply alignment repair. Exact-size
ROI is preferred. Invalid/missing ROI permits FOV but rejects an explicit ROI request
without replacing prior valid state. No automatic reload during capture. Overlay
is on the GUI copy only.

## 5. Camera/mode/control limits

Reuse shared Windows exact PnP/interface→alternative-moniker resolution. VID:PID,
friendly name or OpenCV enumeration alone cannot identify composite/same-name
cameras; serial may be null. Require advertised and negotiated full source mode;
min/max endpoint listings do not imply every intermediate FPS. ROI output dimensions
cannot prove source resolution.

Exposure stays user-facing ms. DirectShow raw log2-seconds maps to 1000×2**raw;
validate both requested/quantized actual ≤1000/FPS. A 5 ms request may become
3.90625 ms; report both without clamping or V4L2-unit assumptions. Gain/WB/AE are
capability-specific. OpenCV setters are not FFmpeg-owner controls. Pre-open COM
success is insufficient if reopen resets state: require device-specific post-open
persistence/readback without a competing stream, or reject required controls.

PowerShell Add-Type/.NET COM is a real runtime dependency despite no project C
build. video_device_load/save is driver-specific, not universal exposure CLI.
Unknown/unsupported control capability is visible, never fake Linux parity.

## 6. Same-owner preview Yes/No

Reuse the current preview split/tee/FIFO/drop/onfail-ignore policy **only for
preview**, with existing HighGUI/aspect/width/FPS/latest-frame concepts.

```text
DirectShow full frame -> decode once -> split
  recording:
    FOV / exact ROI crop -> FFV1 v3 -> private live MKV
    no preview-select/fps/scale/setpts filtering
  preview (only when Yes):
    full FOV -> time-based select -> aspect-preserving scale -> BGR24
    -> preview-only tee/FIFO queue=2, overflow drops, onfail=ignore
    -> Windows stdout binary transport -> latest-frame receiver -> GUI + ROI outline
    -> null/discard sink keeps preview output isolated if pipe fails
```

Crop only after splitting the recording branch. Preview filters never alter
recording timestamps; border mapping is display-only. Windows raw preview uses
stdout, q uses stdin, stderr retains diagnostics and progress uses a separate
qualified channel. A blocking binary reader assembles exact W×H×3 BGR24 frames
and replaces a latest slot; GUI never blocks on recording locks. No arbitrary
pass_fds or POSIX pipe select. Reader/Job cleanup must be bounded.

[tee/FIFO](https://ffmpeg.org/ffmpeg-formats.html#tee) isolation needs pinned-build
startup/close/hang tests, including discard slave. Recording has no onfail-ignore
or drop queue. Shared CPU is still a throughput risk. No omits preview/window.
Runtime off may stop rendering but must continue draining an existing branch;
on requires an existing branch or next-clip intent/rejection without graph rebuild
or reopen. Display width/FPS stay within declared transport ceilings.

Idle OpenCV preview releases/joins before recording; while recording GUI receives
only frames from FFmpeg's owner. Option A is a reduced exclusive idle-only fallback;
B is the recommended same-owner recording/FOV-preview path; concurrent dual-open
is not accepted. No persistent bridge or program framework is needed for B.

## 7. Recording lifecycle

```text
IDLE / PREVIEW -> PREFLIGHT -> RELEASE_IDLE_OWNER -> OPENING
 -> START_CONFIRMATION -> RECORDING -> STOP_REQUESTED
 -> TRAILER/CLOSE -> VERIFYING -> PTS/METADATA/COMMIT -> IDLE
failure -> bounded cleanup + retained evidence + FAILED
```

Reserve every stem artifact exclusively; FFmpeg -n alone cannot reserve the entire
transaction. One selected FFV1 v3/ec1 Matroska video stream; preview on/off retains
the same recording timing policy. No output CFR -r or recording fps/setpts grid.
Startup needs negotiated source and actual encoded evidence, not Popen/file presence.
The original proposal's first-frame readiness was not Linux pre-gate parity; the
later shared controlled gate is specified in current variants. No sleep/brightness
shortcut. Duration origin/PTS/stop latency needs synthetic tests; preview duration
must not end measurement alone.

Stop sends q, drains, waits boundedly for trailer/returncode and finalizes.
Ctrl-C/close uses the same cleanup. Forced termination/crash stays hard/incomplete.
ctypes Jobs need assignment/close/nesting/race tests; no orphan FFmpeg or killpg
assumption. Mode/control/ROI mutation is idle-only, and stop/failure fences starts.

## 8. Mandatory packet PTS

DShow sample/graph timing may fall back on missing/zero sample time or lose frames
under realtime buffer pressure despite exit 0. It is not exposure-start/hardware
clock proof. Qualify actual device/build/mode. Passthrough/copyts preserves observed
intervals only after validating mux behavior; 100 ns input/encoder precision does
not remove Matroska millisecond quantization. Preserve duplicates/gaps; reject
missing/nonfinite/decreasing PTS without inventing loss counts.

Reuse the pts_rows/extract_pts algorithm: final recorded packets' Decimal pts_time,
subtract first, multiply by 1000 and write timecode v2 .pts to six decimal ms places.
One FFV1 packet/frame with no reorder must be verified. These are neither preview
frames nor host receipts. Test Windows temp close/unlink/replace failures without
masking original errors. Mandatory .pts belongs to the publication transaction.

FPS=(N−1)/span, unavailable for N<2/zero span. Retain raw timebases, origin,
quantization, duplicates/max interval, observed fallback/mixed/unknown source and
stage evidence. progress.frame is not authoritative sensor sequence. Reopen means
new origin; host release/open observations are planned app gaps, not exact exposure
gaps or seamless concatenated timelines. Exact missing_frames stays null.

## 9. Finalization and integrity

Private live→graceful exit→finite candidate remux→probe structure/FFV1/geometry/
count/PTS→live/candidate payload/relative PTS comparison→read-only decode→.pts→
final MKV/.pts→JSON-last. Preserve logs/evidence/no-overwrite names. Atomic per-file
publication is not power-loss atomicity; test NTFS locks/link/rename/partial commits.

Do not call Full's mandatory-native verifier using fake empty CRC. Reuse disk-backed
manifests and policy with honest LE coverage. Missing .pts, invalid timing/structure,
counts, unsafe processes or failed commit cannot be successful. Usable payload
anomalies publish warnings, including thresholds; no repair/drop/veto. Decode does
not repair published pixels; SHA is fixity, not original camera correctness.

Reduced native CRC mapping is not CLEAN: successful publication has
COMPLETED_WITH_INTEGRITY_WARNINGS/reduced_verification_coverage, distinguishing
verification gaps from detected corruption. Exact count/fraction/map is null/partial
without complete evidence. Hard failures fail; warning completion exits 0.
Required evidence includes process returns, streams/geometry, packet/.pts counts,
decode warnings, payload comparison, final SHA and publication result. Full Python
CRC is a later optional feature, not a Linux scanner replacement.

Recording drops are immediately visible with build-pinned parsing/stage accounting;
preview drops are allowed in a separate domain. Safely finalized best-available
video may be retained with warnings, never called fully verified/gapless.

## 10. Metadata and status

Preserve names/application family/version/session_status/integrity/spatial/timing/
config provenance. Additive profile evidence must not invent Linux owner or
accepted-packet indexes. Retain exact identity/interface/moniker, requested/verified
source, controls request/quantization/readback/unknown, ROI path/hash/resolution/
geometry, preview intent/effective FOV/outline/GUI/width/FPS/ceiling, tool build/hash,
host lifecycle times, packet time provenance/count/.pts/measured FPS/gaps/duplicates,
verifier coverage and commit outcome.

Status separates SOURCE/PREVIEW/RECORDING and unsupported program/motion; verbose
adds paths/config inheritance/actual controls/uncertainty/coverage. Do not call a
published warning clip generic recording failure.

## 11. Reuse boundary

Reuse config discovery/shared schemas, exact Windows identity/control vocabulary,
ROI loaders/Spatial/crop_filter, preview display/latest-slot principles, packet PTS,
manifest/naming/files/status/policy. Adapt Windows stdout/channel/process/clip/
verification effects. Do not copy Session, add another ROI editor/schema, apply
silent crop repair, fake native CRC or prematurely introduce a broad framework.

## 12. Historical Windows setup example

Use approved existing Python/HighGUI/NumPy/shared imports (including Pillow as used)
and matched Windows FFmpeg/FFprobe with dshow/FFV1/Matroska/tee/FIFO features.
No CUDA, Linux headers/pkg-config/build.sh/project helper binaries. Disclose COM/
Add-Type requirements; no execution-policy bypass or unexplained admin install.
The following is a prerequisite probe, not a complete new installer:

```powershell
Set-Location C:\work\scientific-imaging\apps\capture\usb
py -3 -m venv C:\work\venv-vrecorder-le
$Python = 'C:\work\venv-vrecorder-le\Scripts\python.exe'
$FfmpegBin = 'C:\tools\ffmpeg-approved\bin'
$env:PATH = "$FfmpegBin;$env:PATH"
# Future component-specific dependencies; qualify the existing shared list separately.
& $Python --version
& "$FfmpegBin\ffmpeg.exe" -version
& "$FfmpegBin\ffprobe.exe" -version
& "$FfmpegBin\ffmpeg.exe" -h demuxer=dshow
& "$FfmpegBin\ffmpeg.exe" -h encoder=ffv1
& "$FfmpegBin\ffmpeg.exe" -h muxer=tee
& "$FfmpegBin\ffmpeg.exe" -h muxer=fifo
```

Camera-free tests cover command/process/channel/failure/publication, synthetic
FOV/ROI/nonuniform PTS and preview stalls. Physical tests separately qualify exact
identity/mode/persistence, real GUI, packet accounting and safe stop.

## 13. Test and acceptance requirements

- Shared precedence, visible unsupported requests, duplicate/composite identity.
- Exact ROI/source mismatch/relative opt-in/alignment rejection; off-origin pixel
  checks proving first/last crop pixels and absent saved overlay.
- Yes/No full-FOV preview including ROI; independent display width/FPS and
  record-only vs preview-enabled nonuniform count/PTS equality.
- Slow/hung/closed GUI, paused reader/FIFO overflow: recording packet/PTS retained;
  preview may drop. Test raw framing/partial reads/EOF and channel cleanup.
- Zero-origin/duplicate/gap .pts/count equality; missing/decreasing fail.
- Honest warning coverage/corruption publication vs hard commit/structure/crash.
- No overwrite/Unicode/NTFS/locks, manual/duration/Ctrl-C and idle handoffs.
- Program/motion/active mode mutation rejected; Linux tests remain unaffected.

Hardware acceptance needs actual device/driver/build/mode, controls after reopen,
full preview before/during/after FOV/ROI clips, geometry/PTS/accounting/warnings,
on/off and ownership cleanup. A visible window alone does not qualify Yes: isolation
and timing evidence are mandatory. Keep short runs 30–120 s, max 2–5 min; long soak
is separately authorized. The historical 1076+242 baseline is not a new run.

## 14. Source references and historical scope

Under apps/capture/usb: session_cli/video_config, config_discovery, shared ROI,
spatial, camera preview, preview.command/LatestFrame/RawReader/gui_worker, Session,
runtime timing/extraction, finalization, capture_common.files and Windows discovery/
COM/control functions. [FFmpeg filters](https://ffmpeg.org/ffmpeg-filters.html#crop)
and [FFprobe](https://ffmpeg.org/ffprobe.html) document primitives; pinned upstream
behavior is not device acceptance. Current external ROI editor is already under
apps/roi/editor; no private checkout is a runtime dependency.

## Windows LE release 14.10.2026

M1–M3 implement an application-owned FFmpeg/DirectShow clip runtime without Full's
C helpers: exact identity/mode, FFV1/MKV, FOV/exact ROI, recording-time FOV preview,
GUI-only borders, packet PTS, metadata/logs and checked stop/finalization/cleanup.
Canonical programs/motion/automatic FPS/ROI/persistent physical ownership are absent.

### Installation and usage

See [Windows smoke](../testing/WINDOWS_LE_HARDWARE_SMOKE_TEST.md). From the USB tree:
`python vrecorder_le.py -i --preview on --output recordings`. Use advertised modes,
exact PnP/moniker identity and existing config ownership/GP-P-WD rules. Unsupported
manual exposure/gain/WB is rejected without fake verified readback. ROI load and
recording fov/roi remain idle-only; runtime preview intent stays within startup
branch limits. Single-owner handoff and exact even crop remain.

Same-stem MKV/.pts/.json/.log uses no-overwrite/JSON-last. Packet gaps/duplicates stay;
PTS is not exposure-start and exact loss count is null. Reduced CRC/control
coverage warns; source/structure/PTS/commit errors fail. Preview failure cannot
mask recording failure.

### Earlier user-supplied Windows evidence

These approximate historical values were not rerun by the publication task and
are not requested-rate acceptance:

| Camera/mode/check | Requested FPS | Observed result |
|---|---:|---|
| ELP 32e4:5234, 640×480 MJPG | 200 | ~34.37 FPS |
| ELP 32e4:5234, 1280×720 MJPG | 200 | ~34.37 FPS |
| ELP 32e4:5234, 1920×1080 MJPG | 120 | ~24.78 FPS |
| ELP 640×480 DirectShow-to-null, no FFV1 | 200 | ~344 frames /10.05 s, ~34 FPS |
| LifeCam 045e:0772, advertised 1920×1080 YUYV | 30 | Advertised source mode only |
| LifeCam FOV, preview off | 30 | ~19.26; another run ~19.80 |
| LifeCam FOV, preview on | 30 | ~19.13 |
| LifeCam 466×240 ROI + FOV preview | 30 | ~29.95 |

ELP FOV/ROI/preview/FFV1/PTS/cleanup worked. LifeCam full-resolution diagnostics
showed realtime buffer/drop messages; the supplied ROI run had no actual source-drop
message. That difference does not establish a unique bottleneck. A–I passed in
**separate Windows runs**, not one uninterrupted acceptance run. Exact runtimes,
jitter, drivers and authoritative sensor-loss counts are unavailable here.

### Accepted limits and troubleshooting

The high-FPS DirectShow limitation remains documented, not silently fixed. The
to-null result shows FFV1 alone cannot explain it and does not prove the camera
itself is limited to 34 FPS. Windows UVC/DirectShow and processing are possible
factors; exact cause is unknown. Media Foundation/GStreamer/native C++ are future
investigations, not guaranteed fixes or release requirements.

Native slice/frame CRC localization, some control application/readback, Qt
QThreadStorage shutdown warnings, complete fault/nested-Job/power-loss qualification
and scientific GUI cadence remain limitations. Inspect requested vs advertised vs
negotiated INPUT mode; ROI/preview output is not source mode. A stale smoke tool
may confuse camera-discovery.json with camera.json: use the current naming.
For low FPS preserve PTS/source diagnostics, never synthesize nominal time or exact
drop counts. drop_pkts_on_overflow option text is not a source-drop event.
For blocked publication inspect NTFS/artifacts/bounded exit/private evidence;
never replace failed verification with fake CLEAN.
