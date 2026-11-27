# VRECORDER-USB finalization and short hardware acceptance

2026-10-11. Current production candidate; no feature/runtime changes, environment
changes, release/version/Git/deploy operations or long soak.

## 1. Executive result

Software and most real USB paths passed. **Acceptance is not approved** because
one real 30 s 1920×1200@120 clip acquired a candidate-only payload/CRC anomaly
and failed the unchanged production integrity policy. One permitted repeat passed
clean. This is intermittent observed corruption, not a claimed component root cause;
a passing repeat does not erase it. No identifiable bounded source fix was found,
so capture/finalization code and integrity limits remain unchanged.

Eleven other published clips passed output validation. Evidence is under
`${EVIDENCE_ROOT}/vrecorder-usb-final`. Videos were produced directly there; no duplicate large-video copies were
made. `artifact-hashes.json` records paths, sizes and SHA-256; failed live/candidate
remain available. Historical/reference recording artifacts were not modified.

## 2. Exact hardware

Production camera_shared USB discovery selected ELP Global Shutter Camera,
VID:PID **32e4:5234**, serial **2601240001**, `/dev/video0`, by-id
`/dev/v4l/by-id/usb-Global_Shutter_Camera_Global_Shutter_Camera_2601240001-video-index0`.
Discovery advertised 1920×1200 MJPG120 and 1280×720 MJPG200, plus 120 at1280×720.
Discovery records are `discovery.txt`; no inferred capability/mode promise.

## 3. Environment

Linux7.0.0-38-generic x86_64/glibc2.39; Python3.14.7, OpenCV5.0.0,
FFmpeg8.1.2. Python and PATH first bin are
`${CONDA_PREFIX}/bin`; DISPLAY=:1.
No package installation. `hardware-inventory.txt` contains exact discovery/environment.
No Git repository exists in production; no Git action was performed.

## 4. Config and exact commands

Actual entrypoint invoked through `run_cli.py`, never substituted by a second camera
engine. All `*-run.json` files contain exact argv, WD, PATH/DISPLAY and command timeline;
`*-console.log` contains startup/status/finalization output. Config bytes under
`configs/`, with hashes in `config-hashes.json`.

WD is `configs/project/<run>`, P=`configs/project`, GP=`configs`:
GP camera.json selects VID:PID/serial with AE/AWB defaults; WD camera.json supplies
source geometry/MJPG/FPS; P video.json supplies preview10/960/follow and tolerant
integrity; WD video.json overrides width640 and recording FPS/FOV. WD ROI is absent
for120, and exact1280×720 resource x160,y100,w640,h400 for other runs. No canonical
config was rewritten. Startup path/ROI provenance is visible and persisted in each
clip capture_context and session config_provenance.

Base command: environment Python `-B` production `vrecorder-usb.py --output
<evidence>/session-<run> --audit-owner`, executed in the run WD. Main120/200 add
`--auto-record --duration 30`;200 adds `--exposure 2`. Motion adds
`--motion-detectors <WD>/detectors.json`. All other actions use documented terminal
commands in `*-run.json`. No hardware run exceeded45 s; total seven stream sessions
**206.596 s** (including one corruption repeat and one harness repeat).

The initial120 launch rejected a missing required `general` object in the harness
camera document before capture. Logs preserved as120-config-rejection.*; only harness
configs were corrected. This is not counted as a production hardware failure.

## 5. Software verification

| Run | Result | Elapsed |
|---|---|---|
| Focused vrecorder/session/CLI/spatial/transitions/adapter/motion/preview/integrity/readiness/playback |374/374 PASS|177.228s|
| Unmodified full baseline |1003/1003 PASS|181.117s|
| Final full regression after hardware and README |1003/1003 PASS|180.548s|

No skipped tests or weakened/edited existing tests. Intentional failure-injection
messages and existing timelapse test ResourceWarnings are recorded, not hardware
findings. Logs focused.log/full-before.log/full-final.log.

## 6. Acceptance matrix

| Test | Result / evidence |
|---|---|
| Software baseline | PASS1003/1003 |
| Startup/config/discovery/controls | PASS, actual resolved sources and readback |
|1920×1200 MJPG@120 | **FAIL first**, clean single repeat; unresolved finding |
|1280×720 MJPG@200 | PASS30s, clean |
|Manual exposure validation | PASS2ms/readback20;6ms rejected against5ms period |
|Preview + recording | PASS clip/owner/readiness invariants; user confirmed visible |
|FOV without ROI | PASS clean120 repeat; NOT_FOUND does not block |
|ROI recording | PASS640×400 exact dimensions, resource x160/y100 |
|FOV→ROI→FOV | PASS first3 transition-repeat clips |
|FPS transition | PASS120→200 at1280×720; sequential owners |
|Combined FPS+spatial | NOT RUN: terminal commands are separate; bounded pass did not add a separate API harness. Existing full regression covers combined boundary |
|Canonical program | PASS idle→a→b, pause/resume/stop, two fresh clips |
|Motion trigger | PASS real motion onset in capture:false, one qualified occurrence/clip |
|Manual stop | PASS transition-repeat record4 |
|Ctrl-C | PASS incidental harness abort safely finalized FOV plus one-frame ROI |
|Duration finalization | PASS120 repeat and200 |
|PTS/count/geometry | PASS all11 published clips |
|Integrity | **FAIL one candidate**,11 clean; policy unchanged |
|Index/full decode/seek/playback | PASS11 published clips; one-frame seek special handling |
|Process cleanup | PASS tracked child identities gone, no sampled zombies |
|Final regression | PASS1003/1003 |

## 7. 120 fps result

Initial3611 accepted/candidate packets, relative PTS identical, last relative PTS
30061ms, measured120.089152fps. Candidate frame **1883**, normalizedPTS
**15681ms**, payload SHA changed and one CRC-invalid slice. Live CRC clean, candidate
one unique bad frame: candidate_only_corruption. Fraction1/3611=**0.02769316%**
exceeds default **0.01%**, although count1/cluster1 meet other limits. Session/clip
failed; no finalrecord1.mkv or record1.pts published. Failed JSON is not a completed
commit marker. Live/candidate, both SHA manifests and diagnostics remain intact.
The root component is unknown; no bit repair/drop/interpolation or threshold change.

Single repeat:3610 packets, span30053ms, measured120.087845fps, tail120.106525fps,
all payload SHA/CRC clean, completed. This confirms intermittence, not resolution.

## 8. 200 fps result and cadence

5998 packets, span30065ms, measured199.467820fps, tail199.494277fps; clean publication.
Source mode readback200fps, original geometry1280×720. Slight difference from
requested FPS is reported without inventing a new acceptance threshold. No exact
drop count inferred. For all multi-frame published clips:

|Run|Clip|N|Last PTS ms|Measured FPS|Tail FPS|Max interval ms|
|---|---|---:|---:|---:|---:|---:|
| 120-retry | record1 | 3610 | 30053 | 120.087845 | 120.106525 | 13 |
| 200 | record1 | 5998 | 30065 | 199.467820 | 199.494277 | 8 |
| motion | record1 | 735 | 6132 | 119.699935 | 119.621904 | 12 |
| program | record1 | 489 | 4076 | 119.725221 | 119.842829 | 12 |
| program | record2 | 836 | 6977 | 119.678945 | 119.655667 | 13 |
| transitions | record1 | 926 | 7732 | 119.632695 | 119.689119 | 12 |
| transitions-retry | record1 | 927 | 7740 | 119.638243 | 119.700103 | 12 |
| transitions-retry | record2 | 371 | 3092 | 119.663648 | 119.509044 | 12 |
| transitions-retry | record3 | 389 | 3245 | 119.568567 | 119.753086 | 13 |
| transitions-retry | record4 | 635 | 3180 | 199.371069 | 199.120603 | 8 |

All firstPTS0, nondecreasing, duplicate/decreasing counts0. One-frame abort clip:
N1, PTS0, measured/tail FPS undefined (null). Full interval histograms/counts in
outputs.json/cadence.json. Container resolution1ms; PTS is not exposure-start.

## 9. Exposure / controls

120 runs AE ON (auto_exposure3);200 manual2ms reads exposure_time_absolute20,
auto_exposure1. exposure_dynamic_framerate0 readback in every actual capture
context. AWB selected. Invalid6ms@200 exits1 with exact frame-period error before
owner/gate startup: diagnostic session folder only, no clip/owner/recording files.
No clamp or unit reinterpretation. Controls/capabilities use existing production path.

## 10. Preview + recording

During active record1 in transition repeat: width960, displayFPS5, viewROI→FOV→FOLLOW,
off→on. First boundary occurred only at recordingROI; recordingFOV and fps200
then produced expected subsequent clips. Transport ceiling10 retained, target5;
no preview-only owner restart, capture readiness generation reset or extra clip.
GUI consumed/rendered frames; user statement: “Preview näkyi, mutta en tiedä,
miten se reagoi.” Visibility is confirmed; subjective responsiveness/motion response
is not confirmed. GUI target FPS is not measured guaranteed cadence. Some ATK bridge
warnings appeared; no reader failure or GUI nonzero exit occurred.

## 11. FOV / ROI

FOV120 worked with absent roi.json. Exact ROI metadata uses shared schema inclusive
ends x0=160,x1=799,y0=100,y1=499,w640,h400. Published ROI stream dimensions640×400;
source remains1280×720, no recording resize. Independent preview views are verified
by status. Pixel-position correctness relies on unchanged deterministic crop tests;
this hardware scene did not provide a calibrated source-pixel fiducial fixture.

## 12. FPS / spatial transitions and readiness

Transition repeat exactly four clean clips: FOV120,ROI120,FOV120,FOV200. Two strace
files, each one open/STREAMON/STREAMOFF/close. No camera reopen for spatial/preview
changes. Controlled owner history records old owner/demux reaped exit0 before
normal new mode path; new state FPS readback200 and mode_settle_applied=true.
Startup first-frame warmup occurred once (~2.000s); capture_generation1 and same
startup actual remain across clips. FPS transition waits new-mode frame/mode-settle;
no new cold-start warm-up. Cross-resolution120-full→200-small is not attempted;
resolution/fourcc are fixed per session.

## 13. Canonical program

Program usb-acceptance:2s capture:false wait,4s capture a, identical-state capture b.
Only a/b create clips; program/phase/execution/hash/generation/operation provenance
present. Phase b pause/resume retains the same clip; explicit program stop yields
STOPPED with no pending operation. Source owner remains one. No manual saving
bypass or new program semantics. Program source file under configs/project/program.

## 14. Motion trigger

Named acceptance detector uses unchanged defaults, analysis480×270@5fps, previous
reference, threshold0.01, consecutive2, independent full-FOV analysisROI(null).
Measurement ROI is configured but not silently used by motion. Initial status:
ACTIVE motion-wait, capturefalse, armedtrue, NO_MOTION. Qualified motion-1
occurrence has source motion/onsettrue, metric887/14400, qualification2, source
frame28 and generation1; next capture phase records one6s clip and completes.
No detector tuning or independent camera owner. Pending occurrence peak1, errors0.
A single outgoing edge disarms after transition, so sustained-episode suppression
within one unchanged phase is supported by synthetic regressions, not independently
proven by this hardware scenario. No claim of precise physical stimulus causality.

## 15. Stop/finalization

Manual stop, automatic30s duration, canonical stop/completion all used current
transactional pipeline. Incidental Ctrl-C after harness JSON-filter error safely
finalized2 clips (second one frame); no force-kill. Corrected harness matched only
record<number>.json, then full transition matrix repeated successfully. The first
harness interruption and all outputs are retained; it is not a recorder failure.

## 16. PTS / output validation

All11 published clips: final packet extraction byte-equals original timecode-v2
.pts; accepted count matches packet count; first0 and no decreasing/duplicate PTS;
expected stream geometry. Gaps retained. Original source hashes unchanged after
playback derive; playback JSON cumulative exact timestamps match playback.pts within
nearest0.000001ms ties-even rule. Count/order preserved including one-frame case.
Cues/SeekHead, clean probe, independent CRC and full decode passed. Published
streams report yuv422p, TV range, bt470bg matrix; transfer/primaries unspecified,
not inferred or changed. Multiple indexed
seeks compare returned-PTS hash to linear decode for multi-frame clips. The diagnostic
validator's fractional seek on a one-frame clip correctly produces no later frame;
helper uses seek0/hash/full decode instead, no source/validator change. Full evidence
outputs.json plus output-check*.log. No video export.

## 17. Integrity

Eleven published clips CLEAN; zero policy-accepted warnings this pass. One failed
candidate above existing tolerant fraction limit. Count/order/relativePTS remain
sound, but candidate payload cannot be treated as reliable. Scientific-frame timing
and missing_frames=null semantics unchanged. Detection, classification, failure
publication fence and evidence retention worked; successful normal publication was
intermittently unavailable. This prevents unconditional readiness approval.

## 18. Process / resource hygiene

Every tracked run child PID/start identity disappeared at completion; no sampled
zombies. All strace instances verify1/1/1/1. Fixed-FPS/program/motion sessions each
one physical owner, FPS transition session two sequential owners. Existing unrelated
long-lived Python/native processes were observed before this task and were not killed;
processes-after.txt is a read-only final inventory.

|Run|Wall s|Physical owners|GUI displayed|Peak summed RSS MiB|Leftover tracked children|
|---|---:|---:|---:|---:|---|
| 120 | 42.671 | 1 | 372 | 1303.6 | [] |
| 120-retry | 44.142 | 1 | 386 | 1304.7 | [] |
| 200 | 36.711 | 1 | 317 | 967.0 | [] |
| motion | 17.121 | 1 | 130 | 1007.3 | [] |
| program | 22.106 | 1 | 178 | 966.5 | [] |
| transitions | 15.123 | 1 | 83 | 800.1 | [] |
| transitions-retry | 28.721 | 2 | 142 | 894.9 | [] |

Peak recorder queue319028bytes/3packets (maxima across clips), under16MiB/64 bounds.
Preview latest slot1, GUI overwritten/dropped counters reported; motion latest slot1
and pending1. CPU/fd/maps/RSS samples in each session memory.jsonl and external
*-resources.json; no obvious accumulating queue/process fault. These short runs do
not prove absence of long-duration leaks or certify performance. No benchmark.

## 19. Files changed / fixes

Only production vrecorder/README.md changed: config paths, canonical commands,
motion startup requirement, current scope/limits. Added this report. Runtime/test/
config/native source unchanged. Bounded test harness fixes only: complete camera
schema, filter final recording JSON versus transient mux-result, one-frame validation.
No identifiable production source fix for observed payload change. All originals
and installer hashes available in evidence.

## 20. Final regressions

Final1003/1003 PASS180.548s, no skips. No old test edits. Focused374 passed before
hardware. No new tests/features introduced by acceptance helpers.

## 21. Protected-tree verification

367 preexisting non-bytecode files hashed before.366 unchanged, intentional README
change only; zero removals. New report is an authorized added artifact. Program/
Coordinator, camera_shared.motion, tlcam Scheduler/legacy motion, TransitionEngine,
readiness, integrity/finalization/playback/PTS, native binaries and historical/reference/
recording evidence all unchanged. Machine evidence before.json/after.json/protection.json.
No version/tag/push/release/deploy and no app config modification.

## 22. Known limitations and finding

**Open blocker:** intermittent candidate-only payload/CRC corruption in a real120fps
short recording, sufficient to fail current fraction policy. Repeat was clean;
component cause unresolved and no repair attempted. No hardware failure hidden by retry.

Other limits:LinuxUSB target, Windows/RPi unvalidated; fixed startup preview transport
ceiling; GUI target not guaranteed cadence; rectangular ROI only; no authoritative
USB sequence/exact drop count or exposure-start promise; no pre-roll/live detector
rebinding; source resolution/fourcc fixed per session. User confirmed preview visible
but not its responsiveness. Combined transition was software-tested only.

## 23. Explicit non-features

No new feature/config/program architecture, ROI shape/editor, backend/platform port,
ML/pre-roll/external trigger, motion science tuning, timestamp schema, export,
installer/repository publishing, release/version change, long soak or root-cause campaign.
No physical direct-camera/tlcam acceptance was run because no shared runtime fix occurred.

## 24. Recommended next step

A separately scoped, bounded decision/fix for the observed live→candidate integrity
finding is required before unconditional USB readiness approval. Do not automatically
repeat hardware/soak or change corruption policy. After resolving this gate: separate
short camera-usb/tlcam acceptance if needed, local/GitHub repository foundation and
documentation consolidation. RPi remains a later session; long soak a later release gate.

VRECORDER-USB NEEDS MORE WORK
