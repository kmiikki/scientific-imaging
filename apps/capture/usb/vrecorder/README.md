# vrecorder: persistent capture and per-clip fixed FPS

`vrecorder-usb.py` now runs a persistent Linux/V4L2 session. The normal path is
MJPG input → one FFmpeg camera owner → stable Matroska MJPEG packet broker →
per-recording FFV1 v3/ec1 child. OpenCV receives scaled frames from that same input;
it never opens a camera. Preview defaults to10fps independently of capture FPS.

## Explicit v3 storage (Full, Linux/ext4)

Legacy remains the default. Select `--storage-backend experimental-v3` and an
explicit `--storage-native /absolute/path/storage_native`. Build that helper with
`sh vrecorder/native/storage_build.sh /absolute/new-build-directory` using the
pinned FFmpeg 8.1.2 development environment; the build directory must exist and
must not already contain the helper. This never replaces the production helpers.

The existing factory connects the same persistent camera/preview owner through
NUT and the native `demux-v3` ingress to RecordGate and the storage adapter.
Supported branches: MJPEG → limited-range yuv422p FFV1, validated FFV1 copy, and
exact even-aligned ROI crop of either input through the existing decoder/encoder.
Unsupported profiles, side data, incompatible options and missing helpers fail
explicitly; there is no fallback to legacy. Existing camera selection, controls,
readback and preview remain in the Full session. Windows is unsupported here.

V3 reuses the accepted source-cadence readiness criteria: at least two source
seconds, nominal FPS ±5%, half-window ±10%, delivery ±10%, bounded source/delivery
gaps and a 15-second preparation deadline. Duration starts at the accepted first
key packet. A cancelled pre-key start publishes nothing. The chosen recording
period must also contain strictly increasing source PTS, consecutive owner packet
indices, the same source-gap limit (max(3/FPS, 10 ms)), acceptable average FPS, a live
owner and recent delivery at normal stop. Detected gaps or source loss retain
private failure evidence. Sensor sequence counters are unavailable: the recorded
counts and cadence do not prove that the camera internally lost no frames.

Original rational PTS/DTS/duration and per-packet host observation times remain in
`.NAME.experimental/owner.timestamps`. The witness binds original timing and
encoded payloads. Final MKV uses 1/1000000 time base (TimestampScale 1000 ns), and
the compatible timecode-v2 `.pts` contains relative milliseconds. Host clock
brackets are provenance observations; no sensor exposure time or proven UTC
mapping is claimed. No missing frames or timing gaps are repaired.

Normal stop drains accepted packets, then reuses EXP-4 WAL/checkpoints and EXP-6
validation/publication. The version-1 RecordGate approval binds the selected owner
period and timestamp ledger to the schema-3 publication intent. Readers must use
`storage_publication.inspect_publication(private_directory, session_directory,
native)` and its durable receipt. JSON existence alone is insufficient. Video,
witness and PTS move by no-clobber rename; commit JSON is last. Only one MKV is
written; there is no live/candidate remux. Private ownership, approval, journal,
WAL and failure evidence remain. Recovered/private or partial recordings never
become normal successful measurements automatically. A source failure after the
stop fence still fails the session but is outside the frozen recorded period.

The following legacy finalization and millisecond-container notes describe the
default backend. V3 integrity requires clean native FFV1 CRC and witness checks;
legacy corruption-policy tolerances are not applied to approve damaged v3 data.
See `storage.md` and
[the storage contract](storage.md)
for the integration contract and hardware qualification limits.

Build the two small native helpers against the installed FFmpeg/libav ABI:

```bash
sh vrecorder/native/build.sh
python -B vrecorder-usb.py -i
# Exact mode, AE allowed, dynamic FPS disabled when supported:
python -B vrecorder-usb.py --device /dev/video0 --width 1920 --height 1200 \
  --fourcc MJPG --fps 120 --auto-exposure --output session-new
# Two timed clips, optional explicit setup interval:
python -B vrecorder-usb.py --device /dev/video0 --width 1920 --height 1200 \
  --fourcc MJPG --fps 120 --auto-exposure --auto-record --duration 10 \
  --recordings 2 --setup-seconds 2 --output session-timed
```

C compiler/pkg-config and libavformat/libavcodec/libavutil development headers are
required for building; FFmpeg/ffprobe, v4l2-ctl and GNU time are runtime dependencies.
GUI requires NumPy/OpenCV HighGUI; `--headless` consumes preview without a window.
Optional `--audit-owner` requires strace. The tested host uses the existing
py314-opencv5-cuda environment with FFmpeg8.1.2. Rebuild helpers for another ABI/host.

Without arguments, a terminal prompts for camera and mode. Explicit incomplete
mode without a terminal fails rather than silently choosing a mode. Shared config
inheritance/discovery is retained. `-e/--exposure` is milliseconds, manual exposure
strictly <=1000/FPS including mapped readback. LifeCam mapping and Windows shared
code are unchanged. Supported exposure_dynamic_framerate is set0 capability-wise;
AE can remain ON. Readback/control failures follow shared fatal policy.

After READY/header/readback, the setup preview is live. Terminal commands:
`start [NAME]`, `stop`, `preview on|off`, `status`, `close` (also exit/q).
`--duration` applies to each recording; without it stop is user-driven.
Ctrl+C/SIGTERM/EOF closes safely, finalizing an active clip first. Record stop does
not close the camera. Multiple recordings use the same fixed capture mode/FPS.
Preview runs during setup, recording, finalization and between clips. Closing or
losing the GUI/reader does not kill recording. Runtime OFF skips GUI/slot work,
not the remaining FFmpeg preview branch; open-time OFF removes the branch and
runtime ON is then unavailable. No dynamic graph removal is implemented.

`--output` now names a **new session directory**, not the legacy one-shot MKV path.
Each clip has NAME.mkv/NAME.pts/NAME.json and mux/index/CRC logs; events.jsonl,
owner.log, progress.txt, memory.jsonl and session.json cover the session.
Existing outputs are never intentionally reused. Bounds: preview FIFO2/slot1,
record queue16MiB/64packets, packet32MiB,128clips/session,3600s/clip.

Child writes NAME.live.mkv. Finite copy-remux writes NAME.candidate.mkv.
Before publishing: child/remux success, clean remux log, count ==accepted,
nondecreasing/identical relative packet PTS, all encoded payload SHA256 differences,
and independent FFV1 header/slice CRC on both files. Structural errors remain fatal;
localized frame-level anomalies are checked against the selected corruption policy. Candidate PTS is extracted;
only clean or policy-accepted warning decisions publish video/PTS, with final JSON commit LAST. Live always
remains as evidence (roughly2x storage plus manifests). Frames are never dropped/repaired silently. Final JSON with completed or
completed_with_integrity_warnings lifecycle is the successful-recording marker.
Integrity inspection reports every detected payload/CRC anomaly. Tolerant and
strict select QA alerts; neither vetoes publication of a structurally usable clip. See VRECORDER_INTEGRITY_POLICY.md for thresholds/provenance.

Broker/capture interruption fails clip/session. Child/candidate/JSON failure
fails clip; healthy capture/preview allows another start. Final JSON write error
cannot return completed. Event logging is best effort and cannot strand cleanup.
Video/PTS may exist without committed JSON if a later commit write failed.
Atomic file publication is not a power-loss-proof multi-file transaction.

Original .pts = final FFV1 packet PTS, first recorded packet normalized to0, ms.
Container resolution1ms is accepted; no sub-ms capture or exposure-start promise.
Measured FPS=(N-1)/(last-first). Container PTS, measurement timeline, nominal slots
and derived playback timeline remain distinct. Recorded packet order is not an
authoritative V4L2 sequence/cycle. A gap is observed timing, not exact camera drops.

Playback tooling is additive:

```bash
python -B vrecorder-playback.py session-new/record1.mkv \
  --timing auto --playback-fps 25 --write-pts
python -B vrecorder-playback.py session-new/record1.mkv \
  --timing average --playback-fps 25 --output derived/average.playback.json \
  --pts-output derived/average.playback.pts
```

PTS mode preserves local intervals/gaps scaled by requested_fps/playback_fps.
Average uses first-to-last span/(N-1); no assumption about container duration.
Auto reports fallback if sidecar is invalid/missing and final packet span/count
are available. Committed clean or warning-completed JSON required; explicit --allow-uncommitted marks
legacy/evidence override. Derived JSON preserves exact rational cumulative times;
optional .playback.pts serializes these existing timestamps in timecode-v2 ms,
six decimals, nearest0.000001ms ties-even independently per timestamp. Rounded
intervals are not accumulated. Source MKV/PTS/JSON are never modified; outputs
are exclusive. No video export, interpolation or inferred sequence/drop count.

The explicit `--record-input ffv1` compatibility/testing path preserves continuous
FFV1 encoding; it costs more setup CPU and permits currently mapped raw formats.
Normal MJPEG broker requires MJPG. This selects an intermediate path, not a codec
menu: recorder output is always FFV1/MKV. The old vrecorder.cli/runtime API remains
for v0.1 regression/compatibility; the top-level entrypoint uses session_cli.

Excluded: resolution/pixel-format switching, multi-ROI, external triggers, wall-clock
scheduling, audio, codec menu, Windows capture integration, authoritative capture sequence,
playback video export and general shared refactoring. Native helpers and session
are adapted from lab; forensic audit/benchmark harnesses are not shipped.

Version remains0.1.0 until release/version decision; **0.2.0 is proposed** for this
new functional scope. No tag/push was made. See VRECORDER_FIRST_VERSION_IMPLEMENTATION.md
for validation and the long acceptance gate; this is not deployment approval.

## Integrity policy follow-up

Default `--integrity-policy tolerant` QA thresholds: max_corrupt_fraction=0.0001
(0.01%), max_corrupt_frames=10, max_consecutive_corrupt_frames=1.
Exceedance raises an explicit alert; it never vetoes usable publication.
`--integrity-policy strict` raises a zero-error alert on any corruption, and also
publishes usable recordings. CLEAN requires zero detected anomalies. Every detected
payload/CRC anomaly gives COMPLETED_WITH_INTEGRITY_WARNINGS, including 1% or higher
corruption. Unique packet/frame indices count once regardless of slice count.
SHA-changed/CRC-valid payloads still count as unreliable. No bytes/frames/timestamps
are repaired, dropped or interpolated. Header/framing/packet-count/PTS/capture/mux/
I/O/commit failures remain fatal. Final MKV and PTS publish before final JSON commits.
CLI warnings and session aggregation distinguish warnings from hard failures;
successfully committed warnings exit0 and do not abort camera-program execution.
Example: 1/3611 corrupt frames (0.02769%) exceeds the 0.01% alert, but publishes
with warning metadata, indices, PTS, provenance and threshold comparisons.
USB sequence is unavailable: missing_frames/fraction=null, observed PTS gaps have
no exact inferred drop count. Timeline/source indices remain intact. Separate pure
DropPolicy supports later authoritative backend/platform limits, without a new USB
sequence schema. Playback carries source_integrity and keeps every packet/timestamp.
See [policy contract](../VRECORDER_INTEGRITY_POLICY.md) and its implementation report.

Current feature-pass gate is regression + focused synthetic tests, with optional
short 2–5 min hardware validation. Long soak is a later release/acceptance gate
after the core feature set is substantially complete; no automatic 40 min next run.

## Recording readiness

The persistent session now waits for actual frame delivery before announcing READY.
Default `--startup-warmup-seconds 2.0` starts at the first complete owner packet,
not FFmpeg launch or STREAMON. Preview continues during warm-up. Recording start
checks readiness before reserving/arming a clip. Setup packets never enter the clip.
Warm-up is once per camera-open generation; subsequent recordings on that owner
start without another two-second delay.

FPS mode settle uses apply/readback plus `--mode-settle-frames` (default 1),
without invoking startup warm-up. `--control-settle-seconds` (default 0.0) is a
separate future control-change policy. FPS transitions consume the mode hook; runtime resolution/pixel-format/control
switching remains future work. Readiness never depends on brightness or color.
See `VRECORDER_STABILIZATION_READINESS.md` for API and metadata contracts.

## One ROI and independent preview view

Use the existing shared `roi.json` with `--roi FILE`. Default recording is FOV;
`--recording-mode roi` records the exact crop. Preview defaults to FOLLOW;
`--preview-mode fov/roi` overrides it independently.

Terminal: `preview follow`, `preview fov`, `preview roi`, `recording fov`,
`recording roi`, `roi show`, `roi load FILE`. Preview switches never create a clip.
Changing recording spatial mode while active finalizes the old clip and starts a
new normal clip on the same owner, without startup warm-up. Same-mode commands
have no boundary. ROI reload is idle-only. ROI must match source dimensions and
have even x0/y0/width/height; invalid geometry is rejected, never adjusted.

Preview transports bounded full-source frames at reduced FPS and crops before GUI
display downscaling. Source camera mode stays full frame. Output/spatial metadata,
PTS and integrity contracts are documented in `VRECORDER_ROI.md`. Transport memory
and bandwidth are higher than the former 640-wide preview; hardware performance
neutrality is not claimed by these camera-free development tests.

## Manual/program transitions

`fps VALUE` and recording/preview spatial commands use one bounded serialized
transition engine. `program load FILE`, `program start/pause/resume/stop/status`
run prevalidated JSON v1 events and materialized FPS ramps with a monotonic clock.
Manual overrides do not cancel the program. Different FPS/recording geometry while
active creates one finalized clip boundary; combined changes create only one.
Preview-only and same-value requests do not create clips. Loading/starting a
program alone does not enable recording. Source resolution/fourcc remain fixed.

Linux FPS apply performs a controlled sequential FFmpeg owner restart and shared
mode/control verification, followed by new-mode frame readiness. It preserves the
logical session and does not repeat the two-second startup warm-up. Spatial and
preview changes keep the owner open. There is never a concurrent second camera
owner; multi-FPS sessions necessarily have multiple sequential physical opens.
Failure fences, integrity thresholds and PTS/playback semantics remain unchanged.
See `VRECORDER_PROGRAM_AND_TRANSITIONS.md` for schema, provenance, late-event
coalescing, pending cancellation and failure details. No hard real-time guarantee
or physical FPS-transition performance claim is made.

## USB preview display controls

`video.json` owns `preview.enabled/fps/width/view`; `camera.json` remains source and
controls. `--preview-width PIXELS` and `--preview-view follow|fov|roi` override app
config (`--preview-mode` remains compatible). Width is aspect-preserving display
scaling, 64..3840 pixels, derived height <=2160; no source/recording resize.

Commands: `preview on`, `preview off`, `preview width PIXELS`, `preview fps VALUE`,
`preview view follow|fov|roi`, `preview status`, `status`, `status verbose`.
Existing `preview follow/fov/roi` still works. Missing ROI rejects the display
request and retains the previous valid view; startup reports FOV fallback.

Startup `--preview-fps` (5/10/15/30) fixes transport ceiling. Runtime display FPS
is 1..ceiling, including fractional rates. Above-ceiling requests reject without
camera restart or clip boundary. Startup-off omits the branch: runtime-on rejects.
Headless consumes the available branch without creating a GUI. Off/lower GUI FPS
can reduce display work; FFmpeg conversion/transport remain active. Preview display
commands preserve recording FPS/geometry, PTS, readiness and independent motion.
Width/FPS/on-off are app-local; view retains existing serialized admission and
canonical-barrier busy fences. Later program preview events can retake view.

Status separates source, preview, recording, motion and program. Verbose adds
config/ROI provenance and generations. Bound canonical program ROI cannot be
reloaded through terminal commands. See CAMERA_UI_PREVIEW_CONTROLS_IMPLEMENTATION.md
for all three apps, compatibility limits and validation evidence.

## Configuration and canonical camera-program

Startup discovers WD, parent (P), and grandparent (GP), merging GP → P → WD.
`camera.json` owns camera selection, source mode and controls; `video.json` owns
recording, preview, output and integrity preferences; nearest `roi.json` is the
optional measurement resource. `--config`/`--video-config` add explicit overlays;
explicit CLI values win. Relative resource paths belong to their declaring document.
Startup prints resolved paths and ROI state; `status verbose` adds provenance.
FOV needs no ROI. ROI recording requires source-compatible even x/y/width/height;
geometry is never silently repaired. See CAMERA_CONFIG_FOUNDATION_IMPLEMENTATION.md
for schema examples and relative-ROI opt-in.

Canonical format `camera-program` version1 is explicitly separate from old Program v1:
`camera-program load FILE`, `start`, `pause`, `resume`, `stop`, `status` within that
namespace; manual ingress is `trigger NAME`. A capture:false phase keeps preview
alive without saving. Capture:true phases own recording permission; each phase
boundary creates a fresh capture period even at the same FPS/view. Pause freezes
program clocks while current recording continues; program stop safely finalizes it.
Manual capture commands must respect this ownership. Source resolution/fourcc stay
fixed; FPS changes use sequential owner restart and mode settle.

For qualified motion triggers, supply `--motion-detectors FILE` (or video.json
motion.resources) **before session startup**, then load the program that references
its named detector. The motion-detectors version1 resource, independent analysis
FPS/width/exact ROI and onset qualification are documented in
CAMERA_PROGRAM_MOTION_TRIGGER_IMPLEMENTATION.md. Preview settings and measurement
ROI do not change motion analysis. No live resource rebinding or pre-roll.

Linux USB is the validated target; Windows/RPi are not validated here. Preview
transport is fixed at startup; display target FPS is not a delivered-cadence promise.
No authoritative USB frame sequence or exposure-start timestamp is available.
Corruption alone no longer rejects usable clips. Historical FAILED recordings are
not rewritten or automatically recovered. The USB acceptance report records the
previous policy; see VRECORDER_INTEGRITY_PUBLICATION_POLICY.md for the new contract.


## Experimental storage adapter v1 (development only)

A separate exact-microsecond, single-private-MKV storage boundary is available
only to explicit synthetic/fixture tests. It does not change this recorder's
default MuxWorker/remux/integrity/publication path, and LE is unchanged. No CLI or
JSON recording option activates it. See [storage.md](storage.md) for the source
map, supported Full-A/B/C boundaries, binary witness, resource limits and remaining
EXP-4--EXP-6 gates. It is not approved for real-camera or production recording.

### EXP-4 private journal and header WAL

The experimental storage adapter now uses two checksum journal slots, real
video/witness fsync checkpoints and bounded header undo/WAL. Native writes cannot
overwrite persisted header/body bytes. A read-only inspector reports interrupted
private states; it performs no recovery or publication. Defaults and LE are
unchanged. Details and limits: [storage.md](storage.md).


### EXP-5 explicit private recovery

The experimental adapter now has separate read-only inspection and explicit,
locked WAL recovery with verified whole-Cluster prefixes, preserved uncertain
tails and idempotent private results. Schema-2 recovery journals are rejected by
the older EXP-4 reader. No recorder startup hook or publication is added. See
[storage.md](storage.md)
for supported profiles, blocked cases, actual SIGKILL tests and remaining gates.


### EXP-6 explicit JSON-last publication

The experimental adapter has standalone publish/inspect/recover publication APIs
for complete approved synthetic VALIDATED_PRIVATE transactions. Linux/ext4
renameat2 no-replace moves preserve the one video inode; witness and exact PTS
remain available. A canonical JSON marker is published last, and durable success
requires the validated journal receipt. Partial/recovered-private publication,
normal recorder startup and camera integration are not enabled. See
[storage.md](storage.md).
