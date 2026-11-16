# VRECORDER: Windows FFmpeg backend feasibility and architecture

Historical design, 2026-10-13: **PROPOSED, not implementation/acceptance evidence**.
The later [Light Edition](VRECORDER_LIGHT_EDITIONS.md) implements a separately
bounded workflow. This document preserves the broader Windows simple-profile
proposal and does not ask for another implementation cycle.

## 1. Recommendation and feasibility

A simplified Windows profile is feasible in principle when per-clip camera reopen
is explicitly accepted. One DirectShow→FFmpeg→FFV1/Matroska process per clip avoids
copying Linux's persistent packet-wire/gate and requires no project-specific
packet_bridge/ffv1_crc build. FFmpeg and DirectShow remain native dependencies.

The proposed windows-dshow-simple.v1 supports sequential clips, explicit reopen,
release of idle preview before capture, packet-derived PTS, checked finalization
and visibly reduced integrity coverage. No continuous recording preview is promised
by that MVP. Reduced ownership/preview/CRC capability must not weaken actual PTS,
no-silent-recorded-drop policy, failure detection, checked publication, output/PTS
counts or stop/failure fences. No Linux parity or sensor exposure-start promise.

Feasibility depends on device timestamps, control persistence across FFmpeg reopen,
and adequate active-clip frame-loss/accounting diagnostics. A camera/build without
the required evidence cannot be qualified for that scientific profile; consumer
video is not an automatic fallback. The historical reported baseline was 1076
pytest +242 subtests, not a new Windows run.

## 2. Preserve the Linux path

Linux Session keeps persistent V4L2 ownership, bridge demux/context/PTS/DTS/duration,
RecordGate measurement selection, bounded queue and per-clip mux/FFV1 child.
Finalization copy-remuxes live→candidate, compares encoded SHA/PTS/count, scans
both with native CRC and publishes MKV/.pts/JSON. Preview/motion never open a
second camera. Corruption warns on usable output; source/structure/I/O/transaction
errors fail. Thresholds alert without veto; missing sensor sequence means null
loss count, not an exact count inferred from nominal gaps.

Ubuntu/Pi strict USB retain both helpers and the scientific contract regardless
of performance limits. Session/Coordinator/TransitionEngine/readiness/policy are
not rewritten for Windows. The reviewed Full CLI is Linux-only; replacing
-f v4l2 with dshow cannot port configure, helper/health or process assumptions.

## 3. Proposed Windows recording path

```text
Shared config / program / explicit profile admission
  -> exact PnP identity + DirectShow moniker resolution
  -> mode + controls + ROI preflight, preview owner closed
  -> Windows process supervisor
       FFmpeg opens DirectShow once for this clip
       selected input -> FFV1 v3, passthrough timestamps -> private live MKV
       stdout: progress, stderr: complete diagnostic evidence
       per-frame/packet encoder/mux accounting written to disk
  -> q / automatic end -> bounded wait -> return-code and evidence check
  -> FFmpeg streamcopy remux -> private candidate MKV
  -> FFprobe structure/packet/time/hash + full decode diagnostic
  -> original output bytes retained, candidate .pts + metadata
  -> shared publication ordering -> final video + .pts + JSON + logs
  -> optional idle preview reopen / next clip
```

Recording writes video to a private file; encoded payload does not pass through a
Python stdin gate. Progress is status, not scientific PTS. Final .pts comes from
finalized candidate packets via FFprobe.

### Exact selection and controls

Resolve PnP instance/interface to the exact DirectShow alternative moniker using
shared helpers. Friendly names cannot disambiguate composite/same-name cameras.
Validate advertised input subtype/size/FPS and negotiated Input #0 separately.

Native exposure uses 1000×2**raw ms, rounded to the nearest supported integer step.
Validate requested and quantized/applied exposure against frame period and report
range/step/flags/readback: 8 ms at 120 FPS may become 7.8125 ms; 5 ms at 200 FPS may
become 3.90625 ms. Never claim the exact request was applied. Gain/WB are device
specific, not V4L2 registers. See
[CameraControlProperty](https://learn.microsoft.com/en-us/windows/win32/api/strmif/ne-strmif-cameracontrolproperty).

OpenCV-cap control methods are not a control API for an FFmpeg owner. Serialized
pre-open bind/set/readback/release may be possible, but persistence into a new
filter instance is unproven. Post-open inspection must not open a competing stream;
reject a required manual setting if actual state cannot be verified. Driver
video_device_load/save is optional serialization, not generic exposure CLI.
Verified AE may be the first supported mode. Unknown/pre-open-only is not verified
manual. Shared helpers' PowerShell Add-Type compiles managed C# COM interop at
runtime; Python+FFmpeg does not eliminate .NET/COM/policy requirements. Diagnose
blocked Add-Type, never bypass execution/IT policy.

### Readiness, duration and receipts

Popen/discovery/file creation is not READY. Require valid input evidence,
negotiated settings and first encoded packet/progress, retaining monotonic launch,
first-input/recorded-observation/receipt times without calling them sensor time.
The direct-record MVP has first-valid-frame confirmation, not Linux monotonic
pre-gate warm-up parity. Reject requests requiring that parity unless an explicit
reduced profile is accepted. Idle preview before reopen does not stabilize the new
owner. A future source-relative preroll/filter or private acquisition/extraction
needs exact boundaries and its own acceptance, not silent trimming or sleep(2).

Write tentative private output. Check latest execution/phase/generation/operation
fence before launch and successful receipt. Stop during startup cannot commit
ACTIVE: cancel/clean up boundedly and retain properly classified evidence.
One shared mutation operation runs at a time, not another Windows scheduler.
Duration uses a documented saved-PTS/host policy, not unqualified Popen time;
FFmpeg -t needs origin/latency tests. Scheduled start is a request/deadline, not an
exact exposure gate; lateness includes open/control/start cost and is not backdated.

Finalize sequential clips before the next camera open, including same-mode phases.
Program pause freezes logical clocks while capture continues; program stop closes
the program-owned clip through receipts. capture:false creates no measurement
artifact. Manual triggers use Coordinator; unsupported motion is rejected, not
simulated from preview.

### Shutdown and containment

Use list argv, shell=False, stdin for q only, independent progress reading and
continuous stderr drain to disk. No POSIX pipe-select/pass_fds/time wrapper/killpg
assumptions. Console input enqueues events rather than mutating capture directly.
Normal stop sends q and drains/waits for trailer/returncode. Windows terminate/kill
is not graceful finalization; crash/timeout/forced kill is hard/incomplete even if
FFprobe can read some data. [subprocess](https://docs.python.org/3.14/library/subprocess.html)
documents Windows signal behavior.

App-crash cleanup requires containment, preferably ctypes
[Job Objects](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects)
with kill-on-close. Test assignment race and nesting inside a parent Job. Fully
race-free suspended CreateProcess is a separate supervisor responsibility, not a
promise from CREATE_NEW_PROCESS_GROUP. Failed containment cannot leave an unmanaged
recording child in an accepted backend.

## 4. Ownership and preview

MVP uses exclusive handoff: stop/release/join bounded idle preview before FFmpeg
opens, then optionally reopen preview after finalize. Controls inspection shares
the same serialization. No concurrent OpenCV/FFmpeg camera-open assumption.
Preview enabled is intent; status distinguishes requested:on from
suspended_during_recording, ownership and reopen reason. Preview on/off/width/FPS/
view must not stop/split active clips: retain next-idle intent or explicitly reject
unsupported action. Preview off never stops recording.

A later one-FFmpeg split is possible without bridge: raw preview stdout and a
separate qualified progress channel, bounded latest-frame/FIFO/onfail isolation.
FOV preview with ROI recording splits **before crop**. Windows arbitrary POSIX fd
inheritance is not assumed. GUI cannot block recording; this is separate capability
acceptance rather than an automatic MVP feature.

## 5. Transitions, gaps and provenance

```text
IDLE (preview owner or no owner)
  -> PREFLIGHT -> RELEASING_PREVIEW -> OPENING -> START_CONFIRMATION
  -> RECORDING -> STOP_REQUESTED -> DRAINING/TRAILER
  -> FINALIZING/VERIFYING -> COMMITTING
  -> IDLE tai seuraavan clipin PREFLIGHT

hard failure / stop fence -> CLEANUP -> FAILED tai STOPPED
```

Combine simultaneous FPS/ROI into one lifecycle barrier; same-mode phase still gets
a fresh clip. Report four distinct domains: planned reopen transition; observed
in-clip PTS gaps; confirmed application-stage loss with its count domain/uncertainty;
and unknown upstream/sensor loss (null is not zero).

Transition evidence includes ID/reason, old/new clip/phase, requested settings,
device/deadline, host-monotonic stop/exit/reconfigure/open/first-input/first-recorded/
receipt times, old-last/new-first PTS+timebase, planned_gap, clock reset, start/end
uncertainty and exact_missing_frames:null. Owner-closed→launch is an app interval,
not exposure-last→first. Never subtract unrelated normalized clip clocks as a
continuous timeline. .pts starts at zero per clip; session capture periods/gaps
remain explicit and cannot be concatenated seamlessly by analysis/playback.

## 6. DirectShow timestamps

[IMediaSample.GetTime](https://learn.microsoft.com/en-us/windows/win32/api/strmif/nf-strmif-imediasample-gettime)
returns optional stream-domain sample start/stop, not automatically sensor time.
Reviewed [FFmpeg n8.0 dshow_pin](https://raw.githubusercontent.com/FFmpeg/FFmpeg/n8.0/libavdevice/dshow_pin.c)
uses selected sample time plus graph offset, falling back to graph clock for
missing/zero sample time; false selects graph clock. Extreme sample timestamps may
be discarded. Verbose diagnostics can expose selected/sample/graph time.
[dshow.c](https://raw.githubusercontent.com/FFmpeg/FFmpeg/n8.0/libavdevice/dshow.c)
uses 1/10000000 input timebase and defaults use_video_device_timestamps to 1.
The documented wallclock alternative is graph IReferenceClock, not Python monotonic
or sensor exposure. See [DirectShow clocks](https://learn.microsoft.com/en-us/windows/win32/directshow/time-and-clocks-in-directshow).

Explicitly request device sample time, but classify observed selection as mixed/
graph_fallback/unknown when evidence differs, including initial zero fallback.
copyts/start_at_zero shifts origin; fps_mode passthrough avoids sync duplication/
drop. Older vsync 0 is a separately qualified compatibility option, not a second
policy. Input framerate must not become output nominal-frame-index PTS. Verify
encoder precision and Matroska scale: 100 ns input does not remove 1 ms output
quantization. FFmpeg can still alter timestamps; compare input/encoder/mux/final
packets under a constant origin shift and documented quantization. avg_frame_rate
and progress FPS are not measured acquisition. Use (N−1)/span, unavailable for N<2.

### Loss diagnostics

DShow realtime buffer pressure may drop packets while FFmpeg exits 0. rtbufsize is
a finite budget, not a performance cure. Allocation errors/fallback/discard paths
also need accounting. Passthrough alone cannot prove source→file losslessness.
Drain all stderr, retain repeated messages, pin parser behavior to the tested
build and compare receive/input→encoder-pre/post→mux/FFprobe counts. Logs are not
a stable API; lost/truncated/unparsed telemetry cannot become fully verified.

Incomplete accounting can retain useful warning output, not a fully verified label.
Detected loss is reported immediately and stop policy closes safely. Source crash,
unsafe output or failed finalization is FAILED. No USB profile can promise exact
sensor loss or gapless acquisition without authoritative sequence evidence.

Proposed timing block; field names are design examples, not an implemented schema:

```json
{
  "backend_profile": "windows-dshow-simple.v1",
  "timestamp_source_requested": "directshow_sample",
  "timestamp_source_observed": "unknown_until_evidence_check",
  "clock_domain": "directshow_stream_or_graph_clock",
  "sensor_exposure_start": false,
  "input_time_base": "1/10000000",
  "container_time_base": "observed_from_ffprobe",
  "pts_origin": "first_recorded_video_packet",
  "pts_generated_from_nominal_fps": false,
  "interval_preservation_verified": false,
  "exact_sensor_missing_frames": null,
  "hardware_capture_timestamps_verified": false
}
```

False values represent conservative unverified state, not test results. Actual
clips fill observed scale/resolution, fallback/loss diagnostics, first/last PTS,
duplicate/decreasing checks, uncertainty and transition IDs. Wallclock supports
experiment correlation; logical lifecycle uses injected monotonic time. Each open
may reset clock/origin.

## 7. Integrity and publication

| Verification | Establishes | Does not establish |
|---|---|---|
| Graceful exit + diagnostics | Process-reported completion | Zero CRC/loss or power-loss atomicity |
| FFprobe structure/codec/geometry | Readable expected stream | Complete container validity/native source geometry/all slice CRC |
| Packet PTS/DTS/count + stage audit | Retained timing/order and count consistency in observed domain | Unknown sensor sequence loss |
| Complete single-thread decode/log | Decodability and detected diagnostics | Immutable complete packet-index CRC map or absence of concealment |
| Live/candidate payload SHA/size | Detect remux payload changes | Original correctness of live data |
| File SHA256 | Later fixity comparison | Error-free creation |
| Possible FFprobe+Python CRC | Profile-limited complete indices after conformance | Sensor provenance, general FFV1 parser or unmeasured throughput |

[FFV1 decoder concealment](https://raw.githubusercontent.com/FFmpeg/FFmpeg/n8.0/libavcodec/ffv1dec.c)
can output pixels after slice CRC error. Decode is read-only diagnostics, never
publication of repaired/reencoded output. Preserve candidate payload/PTS. Duplicate
PTS, multiple slices and logging/threading prevent simplistic exact stderr-index
mapping. Reduced MVP sets full_bad_frame_map:false, corrupt_frame_count:null and
partial/not_performed coverage; never fake zero/native classify_report input.

FFprobe show_data can supply encoded payload/extradata for a future exact
[RFC 9043](https://www.rfc-editor.org/rfc/rfc9043.html) Python v3/ec1 scanner. Packet
order resolves duplicate-PTS indices; deduplicate slices by frame. Hex/ASCII parsing,
bounded streaming, bit-order/init/xor and header/footer assumptions need golden
native-reference tests. Whole show_packets JSON in memory is unsuitable for long
clips; do not assume a newer base64 option exists in an older binary or substitute
default zlib CRC. Required full CRC coverage makes that verifier an admission
prerequisite; Linux retains native scanning.

Finalize private live→graceful close→candidate copy-remux→structure/timing/count/
hash/decode→.pts→metadata→normal names. Reuse same-stem reservation, no-overwrite,
payload preservation and JSON-last. Atomic individual operations are not a
power-loss multi-file transaction; test Windows locks/antivirus/hardlink/fsync.
Do not call Linux validate_candidate with an empty checker or disabled guard.

Reduced coverage yields completed session/exit 0 with integrity warnings and
reason reduced_verification_coverage, distinguishing verification gaps from actual
payload anomalies. Exact corruption fraction/threshold results remain null without
complete counts. UI states publication with reduced verification/unknown exact
corrupt count. CLEAN after full requested coverage means no detected anomaly, not
perfect sensor evidence. Usable 1%/20% corruption warns; source/invalid timing/
structure/I/O/commit/forced-stop errors fail and fence later phases. Classify
localized payload vs unusable structure vs checker failure; unknown diagnostics
are not clean. Hard failure outranks warnings in aggregate; warnings do not cause
an automatic experiment retry.

## 8. Shared/backend boundary and dispatch

| Component | Reuse | Boundary |
|---|---|---|
| Config/ROI/models | Pure schema/validation | Identity/control/mode admission |
| Program parser/compiler/Coordinator | Existing logical lifecycle | Capabilities + verified effect receipts |
| TransitionEngine | Serialized requests/barriers | Windows clip effects, never a second mutation engine |
| VideoProfile | FPS/view validation | Plan-wide motion/readiness/preview requirements |
| VideoProgramAdapter | Provenance/fences | Health/open_gate/effect/readiness still assume Linux ownership |
| Spatial/crop/preview helpers | Exact geometry/display | Availability/handoff |
| pts_rows/extract_pts | Packet timing algorithm | Windows handle/temp behavior |
| packet_manifest/compare_manifests | Disk-backed SHA/relative PTS/count | Different count domains/verifier coverage |
| integrity aggregation | Alerts/no-veto, hard>warnings | Add explicit profile evidence, no fake native report |
| CLI concepts | Naming/status/commands | Dispatch before Linux configure/executable checks/stdin-select |
| Session/RecordGate/MuxWorker | Preserve Linux implementation | Not a Windows base class or copied complete app |
| Camera/USBBackend | Identity/control/idle preview | get()/receipt time is not an FFmpeg packet API |
| One-shot runtime.record | q/wait/error patterns | V4L2/Unix assumptions are not already portable |

Proposed interface, not implementation:

```text
RecordingBackend:
  capabilities() -> BackendCapabilities
  preflight(device, resolved_mode, controls, spatial, requirements) -> Admission
  start_clip(ClipRequest, fence_check) -> pending Operation
  request_stop(operation, reason) -> pending Operation
  poll_events() -> bounded AppEvents / verified Outcomes
  preview_intent(display_settings) -> effective display state
  snapshot() -> immutable app/evidence state
  close(deadline) -> checked cleanup result

FinalizationEvidence:
  structure + packet timing/counts + payload comparison
  verifier coverage + anomalies + warnings + publication eligibility
```

Operations carry execution/phase/generation/operation IDs. Coordinator does not
call cameras; barriers are not coalesced, one mutation is in flight, and latest
fences apply before launch/receipt. Preserve naming/provenance. Dispatch explicitly
by platform/profile **before** Linux-required helper/configure/open checks. Windows
must not demand Linux helpers; strict requests cannot silently select reduced
simple. No interface extraction/refactoring is performed by documentation cleanup.

## 9. Capability, device verification and clip evidence

Capability is implemented behavior/profile version. Device verification binds PnP,
driver/build/mode/controls/OS acceptance and becomes stale after relevant changes.
Clip properties are actual observed mode/timing/count/CRC/publication evidence.
Persistent owner/same-owner boundaries/Linux pre-gate warm-up are true in strict
Linux but false in simple MVP; reopen gaps are expected. Continuous preview is
not MVP capability. Packet passthrough and application frame maps need pinned-build
and per-clip evidence. Slice CRC/full map is false until an optional verifier
passes. Sensor capture time/exact missing count are never inferred from USB PTS.
Program pause continues capture; MVP motion remains unsupported.

Preflight the full compiled plan, including ramps/materialized states, exposure,
ROI and trigger sources. Reject unsupported motion/continuous preview/strict CRC/
Linux warm-up before mutation unless the user explicitly chooses a documented
reduced level. Never rewrite the program silently.

## 10. Windows installation proposal

Use a separate existing Python environment, matched approved FFmpeg/FFprobe,
optional HighGUI/NumPy idle preview and existing PowerShell/.NET COM controls.
No CUDA/Linux SDK/compiler/custom helper requirement. PyAV/pywin32 is not a
requirement of this proposed record data path; stdlib ctypes Jobs still need ABI
tests. Select tool builds by hashes/versions/features, not presence alone. Use
list argv for Unicode/space paths, not shell concatenation.

The following historical workflow probes prerequisites; it is not a completed
Windows installer, split-requirements package or implementation dispatch:

```powershell
Set-Location C:\work\scientific-imaging
py -3 -m venv .venv-vrecorder
$Python = Join-Path $PWD '.venv-vrecorder\Scripts\python.exe'
# Install the approved future Windows USB-video profile dependencies.
# This proposal does not provide another installer or packaging extras.
$FfmpegBin = 'C:\tools\ffmpeg-approved\bin'
$env:PATH = "$FfmpegBin;$env:PATH"
& $Python --version
& "$FfmpegBin\ffmpeg.exe" -version
& "$FfmpegBin\ffprobe.exe" -version
& "$FfmpegBin\ffmpeg.exe" -devices
& "$FfmpegBin\ffmpeg.exe" -h encoder=ffv1
& "$FfmpegBin\ffmpeg.exe" -h demuxer=dshow
& "$FfmpegBin\ffmpeg.exe" -h muxer=matroska
# Camera-free: run the future Windows command/process/finalization fixtures.
# Separate camera acceptance (listing can intentionally return nonzero):
& "$FfmpegBin\ffmpeg.exe" -list_devices true -f dshow -i dummy
# Use the exact resolved moniker; no friendly-name fallback.
$VideoTarget = 'video=RESOLVED_ALTERNATIVE_MONIKER'
& "$FfmpegBin\ffmpeg.exe" -list_options true -f dshow -i $VideoTarget
```

Install GUI dependencies separately only when required; a proposed headless runner
must not import cv2 solely for startup. Diagnose policy/permissions without bypass.
Illustrative MJPG argv, requiring pinned-build qualification before use:

```text
ffmpeg.exe -hide_banner -n -loglevel repeat+level+debug
  -progress pipe:1 -copyts -start_at_zero
  -f dshow -use_video_device_timestamps 1
  -rtbufsize EXPLICIT_BOUNDED_BUDGET
  -video_size WxH -framerate FPS -vcodec mjpeg
  -i video=RESOLVED_ALTERNATIVE_MONIKER
  -map 0:v:0 -an [exact ROI crop if requested]
  -c:v ffv1 -level 3 -slicecrc 1
  -fps_mode passthrough -enc_time_base 1:1000000
  [validated per-stream stats_enc_pre/post/mux_pre files and formats]
  -live 1 -cluster_size_limit 1048576 -cluster_time_limit 1000
  -f matroska CLIP.live.mkv
```

Leave stdin for q (no nostdin). Qualify exact flags/stats/pixel format. Debug logging
cost belongs to mode acceptance; disable-required-telemetry is not a correctness
preserving overload fix. Camera-free checks cover lookup/hash/features, synthetic
record/probe/decode, no-overwrite publication and crash cleanup. Actual camera
checks separately qualify identity/mode/readback/timing/loss and preview handoff.
Installed is distinct from hardware VALIDATED.

## 11. Test and hardware gates

Keep Linux Session/native regression on Linux, not as Windows skip placeholders.
Report portable/Windows cases separately from the historical 1076 +242 baseline.
Camera-free requirements:

1. Correct raw/MJPG argv, exact ROI, no nominal output resampling or Linux-only flags.
2. Deterministic nonuniform PTS, duplicates/gaps, zero origin, (N−1)/span and N<2 null.
3. Input/encoder/mux/FFprobe FFV1 counts/timing; preview-only no boundary,
   combined FPS+ROI one boundary, same-mode phases fresh clips.
4. Pinned DShow missing/zero/graph/extreme/drop/repeated/malformed/truncated telemetry.
5. Three sequential clips, duration/stop during open/finalize, stale generations,
   pause capture, capture:false and expired phases without fake artifacts.
6. Exit/kill/hang/progress/q failure, retained evidence, no orphans/new gates.
7. Simulated write/full/locked targets, PTS/JSON commit failures, codec/geometry/
   malformed container/count mismatch, without hostile disk-filling tests.
8. Bitflip/decode concealment, explicit partial map and no repaired publication;
   optional Python/native CRC equality, multi-slice dedup and >20 anomalies.
9. NTFS close-before-rename/link, case/Unicode/space paths/monikers and AV locks.

Hardware acceptance separately covers exact/composite identity, advertised modes,
negotiated/readback controls and persistence, timestamp stages/fallback/granularity,
three exclusive idle→record→finalize→preview cycles, actual gap records, FPS/ROI/
same-mode boundaries, finite loss budgets/diagnostics, manual/auto/Ctrl-C cleanup,
program timer/manual capture and unsupported motion rejection. No NTP/clock
manipulation. Mode/format switching requires explicit supported manual boundaries,
not new canonical fields. Short development runs are 30–120 s, at most 2–5 min;
long resource/duration/index soak is a separate release gate. Design approval is
not Windows VALIDATED status.

## 12. Risks and decisions

Driver-synthetic/mixed clocks, realtime-buffer loss despite exit 0, control reset,
double binding, missing readiness parity, decoder concealment, incomplete CRC maps,
Linux-coupled adapter logic, Job/file-lock failures, finite remux/decode budgets and
version-dependent logging all require concrete qualification. Unknown provenance,
parser or verifier results cannot become fully verified. DirectShow is a legacy
API; Media Foundation is outside this proposal. Actual COM/Jobs/clock behavior
needs a Windows host, not a Linux audit inference.

## 13. Historical implementation order

1. Additive capability/evidence contract and pure tests, preserving Linux effects.
2. Camera-free single-clip supervisor/containment/finalizer with explicit reduced
   coverage and nonuniform timing/failure tests.
3. Exact device/mode/control/readiness/loss qualification and short Windows tests.
4. Sequential clips, exclusive idle handoff and shared program receipts/fences.
5. Optional full Python CRC and separately qualified same-process preview.

The proposal includes manual/duration, FOV/valid rectangular ROI, sequential FPS/
view boundaries, gap metadata and supported manual/timer programs. It excludes
silent nominal timing, concurrent camera owners, new triggers/resolution scheduler,
CSI or weaker Linux guarantees. Preserve existing models/config/ROI/PTS/policy/
Coordinator/TransitionEngine while isolating genuine platform effects.

## 14. Source evidence

Repository-relative USB sources: session.py (BudgetQueue/MuxWorker/RecordGate/
capture_command/Session readiness/transitions/open/close), runtime.py, session_cli.py,
finalization.py, integrity.py, native/packet_bridge.c and ffv1_crc.c, transitions.py,
program_adapter.py, spatial.py; shared USB identity/control/acquisition modules,
interfaces.py and capture_common/files.py. Existing identity/publication/program/
transition tests document exact selection and warning-vs-hard-failure invariants.

The linked FFmpeg behavior is pinned to n8.0, not a statement that all shipped
binaries match it: dshow_pin Receive, dshow buffer/drop/callback/timebase/options and
ffv1dec damaged-slice handling are the relevant upstream functions. Private
historical report locations are not prerequisites for understanding this design.
