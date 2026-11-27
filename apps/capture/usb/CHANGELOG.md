# Unreleased

- Report the existing USB Video Recorder version (0.1.0) consistently at
  startup and in versioned diagnostic messages.

# VRECORDER Full v3 finalization optimization v1.0 (2026-10-25, working tree)

- Reuse deterministic native CRC/decode results only within one locked publication
  call, bound to exact inode identities and freshly re-read SHA-256 of all media.
  Keep every witness/PTS/index/owner/journal/fsync/JSON-last/readback check; every
  separate inspection/recovery performs native verification again.
- Add monotonic native CRC/decode timing and bounded reuse metrics; preserve
  legacy default, LE, capture/RecordGate, recovery schemas and production binaries.
- See [the storage contract](vrecorder/storage.md) for
  the verification contract and tamper/crash/legacy regression boundaries.

# VRECORDER Full camera → v3 storage integration v1.0 (2026-10-25, working tree)

- Add explicit experimental-v3 selection through the existing storage factory;
  legacy remains default. Feed one persistent camera/preview owner through NUT
  and exact v3 packet ingress, preserving original timing and clock provenance.
- Reuse RecordGate, accepted readiness criteria and EXP-4/5/6 storage safeguards.
  Bind normal owner-period completeness to publication; retain failed/gapped
  captures privately. Publish one MKV by no-clobber rename with JSON last.
- Support MJPEG/FFV1 input and existing exact ROI crop for both; no fallback.
  Keep LE and production native binaries unchanged. Linux/ext4 only.
- See vrecorder/README.md and the Full v3 integration section for actual
  regressions, hardware results and limitations; no default/backend version bump.

# VRECORDER EXP-6 atomic no-clobber publication v1.0 -- experimental (2026-10-25, working tree)

- Add explicit Linux/ext4 JSON-last publication, read-only inspection and
  idempotent resume with schema-3 intent/journal, OS locks and inode-bound roles.
- Use renameat2(RENAME_NOREPLACE), source/target fsync ordering, original witness
  and exact timecode-v2 PTS; never remux/copy the video or overwrite conflicts.
- Reject partial/recovered-private publication and uncertain ownership. Preserve
  Full default, LE, native assets and capture/recovery schemas. No camera activation.
- See [the storage contract](vrecorder/storage.md).

# VRECORDER EXP-5 crash recovery v1.0 -- experimental (2026-10-25, working tree)

- Add explicit read-only inspection and private recovery, with identity/OS-lock
  checks, data-verified checkpoints, bounded preserved tails and header WAL replay.
- Add versioned recovery journals, idempotent Cues/header completion and isolated
  SIGKILL/torn-write/reorder/errno regressions. Retain unsupported evidence visibly.
- Preserve Full default, LE, production native binaries and schema-1 meanings.
  Physical power-loss/ENOSPC and EXP-6 publication remain separate gates.
- See [the storage contract](vrecorder/storage.md).

# VRECORDER EXP-4 durable journal/header WAL v1.0 -- experimental (2026-10-25, working tree)

- Add UUID ownership, two bounded checksum journal slots and synchronized
  closed-Cluster video/witness checkpoints to the experimental storage adapter.
- Persist header undo/WAL before exact header writes; deny native in-place writes,
  retain failed private recordings, and provide a read-only journal inspector.
- Preserve Full default, LE and production native assets. Recovery, power-loss
  acceptance and durable user publication remain separate EXP-5/EXP-6 gates.
- See [the storage contract](vrecorder/storage.md).

# VRECORDER Full storage adapter v1.0 -- experimental (2026-10-24, working tree)

- Add an internal opt-in private-MKV storage adapter based on EXP-3.2, with
  original FFV1 packet witness, exact microsecond PTS, streamed tail Cues and
  prevalidated bounded header updates. Add N/Q capacity and I/O error tests.
- Preserve the default Full MuxWorker/remux/publication path, LE, camera ownership
  and installed native binaries. No user-facing storage selector or real-camera
  activation. MJPEG+crop and non-default FFV1 configurations remain unsupported.
- See [the storage contract](vrecorder/storage.md)
  for test results and the separate journal/recovery/publication gates.

# VRECORDER LE 0.1.0 — controlled startup (2026-10-24, working tree)

- Keep one camera/FFV1 owner through measured preparation and the recording
  gate; start at the next key packet after source/readback/cadence readiness.
  Clip duration starts there. Cancel before the gate without publishing a video.
- Extract and verify the exact packet range; retain per-frame input timestamp
  provenance and bracketed host clock anchors beside the unchanged PTS format.
  Recognize only explicit uvcvideo host-monotonic clock settings for UTC mapping;
  flag clock jumps and leave other source domains unclaimed.
- Keep automatic FFV1 threads, the null-decode encoder time base fix and reduced
  native-CRC coverage. Full, shared camera code and DirectShow input flags unchanged.
- See docs/architecture/VRECORDER_LIGHT_EDITIONS.md and the controlled-start
  report dated 2026-10-24 for criteria, temporary-disk cost and platform limits.

# 0.5.5 — shared helper consolidation (2026-10-09)

- Move the existing schedule model into capture_common/schedule/model.py and
  separate declarative semantics; restore the v1.14 editor and its CSV/UI code
  as supported modules. Run with python3 -m capture_common.schedule.editor.
- Share generic prompts, compact numeric formatting, strict JSON loading,
  relative-path reporting and the unchanged fractional-second clock helper.
- Keep tlcam schedule conversion/validation and runtime execution local; no
  video runtime, wrappers, capture or backend behavior changes.
- Add schedule/CSV/editor and helper regression tests; preserve all 219 prior
  tlcam tests. See TEST-RESULTS.txt for the complete current run.

# 0.5.5 — LifeCam Studio Linux/V4L2 exposure mapping (2026-10-09)

- Add a pure exposure profile restricted to Linux/V4L2, VID:PID 045e:0772 and
  exposure_time_absolute min=1/max=10000/step=1. Diagnose mismatched signatures.
- Snap manual requested ms to the nearest canonical raw setting in linear
  space, lower on ties. Preserve the request; verify the written mapped value.
- Share mapping across startup, live changes, rollback and reopen. Preserve
  FPS/stream policy, other cameras and Windows conversion/flags without changes.
- Show requested/applied settings in notices/status; persist activation and
  separate setting provenance in hardware JSON, settings history and value CSV.
- Do not map AE; identify LifeCam auto readback as seed/setting rather than
  instantaneous exposure. No strict option or vendor/XU writes.
- Add measured-case, activation, regression, worker, rollback, setup and real
  capture-loop/metadata tests. Physical camera testing remains to be done.
- Record the existing reversed Windows exposure flags as an out-of-scope issue.

# 0.5.4 — Windows composite camera identity (2026-09-28)

- Remove the blanket same-VID:PID rejection for uniquely identified Windows
  camera instances, including composite RGB/IR functions.
- Use full normalized PnP identity in both capture and native-control discovery.
- Reject ambiguous targets and never fall back to another instance/friendly name.
- Query modes through the unique DirectShow alternative path.
- 187 tests pass, including composite interfaces, identical models, missing
  instances, ambiguous legacy selectors and duplicate monikers.

# 0.5.3 — camera capability prompts and control recovery (2026-09-28)

- Display camera numeric ranges and resolved defaults; recognize DirectShow
  default_value, convert exposure bounds from log2 seconds to ms, and skip the
  single-choice WB prompt. Keep a WB method choice for multiple methods.
- Avoid unrelated exposure/WB writes during DirectShow runtime control changes.
- Require a bounded fresh-frame health check after OK/ROLLED_BACK even with ns.
- Recover stalled streams in the same session using a newly resolved pinned
  physical identity and full settings; report camera disappearance separately.
- Recover unknown control outcomes with the previous accepted configuration;
  distinguish control errors from failed frame/recovery attempts.
- Reset consecutive recovery failures on fresh frames; keep the configured
  failure limit. Persist recovery attempt events and final failure streak.
- Explicit leave-last-state exit policy; suppress final export if control state
  remains unknown after failed recovery. No implicit AE/AWB/system-mode reset.
- Clarify standard manual exposure vs internal automatic image processing and
  document the user-reported Basic/Advanced device compatibility observations.
- No camera-specific vendor/XU changes. Shared packages and USB backend retained.
- 182 tests pass, including capability prompts, post-control health checks,
  control failure recovery, physical identity pinning and failure limits.
  Windows hardware/GUI recovery still requires target testing.

# 0.5.2 — visible camera recovery diagnostics (2026-09-28)

- Print all recovery attempts/failures, their phase, consecutive count and final
  limit. Previously only the first acquisition error reached the terminal.
- Distinguish opening from waiting for fresh frames/settle; include awaited
  worker reply in USB timeout messages.
- Mark camera error events ERROR, and retain control rejection/rollback reasons.
- Preserve the existing three-failure accounting and final-settings behaviour.
- Underlying LifeCam automatic-exposure stream stall remains unconfirmed.

# 0.5.1 — DirectShow fractional FPS (2026-09-28)

- Accept narrowly bounded nearest-integer DirectShow FPS readback for fractional
  requests (7.5 -> 8), with an explicit notice before settle/start.
- Preserve requested and reported mode separately in session hardware metadata;
  identify FPS as unmeasured OpenCV property readback.
- Keep resolution/FourCC and V4L2 checks unchanged. Reject larger FPS mismatches,
  integer-request mismatches outside the existing tolerance, and invalid values.

# 0.5.0 — shared architecture (2026-09-28)

- Move common camera config, ROI, transforms, preview, encoding, settle,
  detection and control intent out of tlcam into camera_shared.
- Move USB acquisition, discovery and native controls into
  camera_shared/backends/usb; add a lazy backend factory and typed contracts
  matching the implemented fresh-frame, readback and control APIs.
- Inject the backend into the runtime, including startup validation, selection,
  camera creation and reopen. Leave an explicitly unimplemented RPi extension.
- Move clocks, scalar validation, atomic file publishing, DataLog, schedule
  model and standalone integration placeholder into capture_common.
- Make terminal rendering/input independent of the application's command parser,
  help text and confirmed quit event. tlcam/terminal.py is now a small adapter.
- Keep timelapse scheduling, event semantics, configuration policy, session
  storage schema and final-settings eligibility in tlcam.
- Update all imports and source provenance. Fix the test PTY fixture's import
  root so documented unittest invocation also works without PYTHONPATH.
- 167 tests pass: 161 existing tests and 6 new boundary/contract tests.
  Camera hardware and graphical desktop testing still required on target systems.

# 0.4.7 — conditional final settings

- Write a separate -final.json only for surviving user setting changes in the last active schedule row (or the single unscheduled session).
- Preserve immutable start metadata and history. Final settings have no schedule, pending commands or elapsed timeline; they can be loaded with --tlconfig.
- Preserve automatic modes and distinguish remembered intervals from normal capture permission. Rejected, reverted and automatic-only changes do not create a final file.
- Print the final filename after shutdown and link it from the session metadata.

# 0.4.6 — command-line rotation

- Add --rotate {0,90,180,270}, using the existing clockwise image transform for saved images and preview. CLI rotation overrides configuration rotation.
- End-of-session metadata behavior remains the initial settings plus history and final session counters; a separate final-settings replay file is pending specification.

# 0.4.5 — preview startup sizing

- Explicitly size the initial preview window to 960 x 720 and process startup GUI events before the Start capture prompt and time synchronization.
- Match campreview-usb's Linux NO_AT_BRIDGE default; preserve explicit user settings and leave other diagnostics visible.
- Reuse explicit window sizing when returning from fullscreen.

# 0.4.4 — terminal cleanup and preview view controls

- Ctrl+C restores the main screen and bottom cursor position after command, status or help mode, preventing the final summary from overwriting earlier output.
- F toggles fullscreen, with the same window recreation on return as campreview-usb.
- SPACE toggles ROI/FOV using the latest camera frame; saved images and motion detection continue to use the configured ROI.
- Added signal/PTY cleanup tests and preview/ROI saving regression coverage.

# 0.4.3 — live preview between captures

- Preview refreshes from unsaved camera frames between scheduled images, including during long intervals.
- Extra preview reads yield near scheduled events; camera frames remain owned by the capture loop.
- Detection frames can refresh preview without an extra camera read.

# 0.4.0 — live runtime control

- TAB command line, protected input, status/help screens, echo control and confirmed quit.
- Shared runtime events for live timing and CSV; fractional intervals remain unrounded.
- Independent capture commands, persistent normal grid, pause masking and motion holds.
- Verified camera changes, rollback to working settings, s/ns and FIFO runtime settle.
- OpenCV motion/change detection, raw-pixel mean mode, ROI and separate reference pairs.
- Live digit growth with full remaining-range checks, settings history and quoted event audit.
- Old next/now, capture-grid reset and automatic old-motion restoration expectations
  intentionally replaced by the latest approved rules and explicit regression tests.

# 0.3.0 — interactive setup

- Guided camera/output/timing setup and requested pretty/normal terminal formatting.
- 97 automated tests passed in that release.

# 0.2.0 — USB capture

- Native USB acquisition process, bounded settling, atomic image publication and CSVs.
- 82 automated tests passed; subsequent user test saved 46 AR0234 images without drops.

# 0.1.0 — stage 1

- Configuration/CLI and read-only checks.
- Deterministic scheduler and scenario simulation.
- Camera/ROI compatibility adapters for configuration only.
- 63 tests passed.
- USB acquisition, real output, preview and interactive setup remain next-stage work.
# 0.4.1 — terminal and preview integration fix

- Print capture rows and the closing summary in normal terminal order when the
  live command prompt has not been opened; preserve TAB/overlay behavior.
- Preview on by default, open a fresh camera frame before Start capture, keep
  refreshing it while waiting for the answer and report any GUI failure.
- Separate nominal number-range duration from requested duration in interactive
  setup, preserving seconds and a clearer readable time.
- Add a real pseudo-terminal regression for clean output and preview startup
  tests for both graphical success and a missing graphical display.
# 0.4.2 — guided timing and persistent preview

- Manual setup asks interval before digits and first image number, displays the
  calculated limit, warns about requested duration and offers an explicit
  default-Yes timing confirmation with a chance to repeat the group.
- Auto setup after camera selection uses the resolved defaults with automatic
  exposure/white balance and no further routine setup questions.
- A full active-settings summary appears immediately before Start capture.
- Ignore OpenCV visibility properties that incorrectly mark a displayed
  preview as closed. Esc/Q and the preview off command still close it.


## 2026-10-09 — vrecorder-usb 0.1.0

- Added a Linux/V4L2 single-segment FFmpeg recorder; no OpenCV capture stream.
- Reused shared discovery, config inheritance and verified camera controls,
  including LifeCam mapping unchanged. Strict requested/applied exposure vs FPS.
- Added lossless decoded-frame FFV1/MKV, finalized-video relative packet PTS,
  session metadata and log; no ROI, transforms, preview or FPS/mode switching.
- Added bounded normal/Ctrl+C finalization and explicit failure metadata.
- Added 20 vrecorder tests, including real FFmpeg/ffprobe and SIGINT tests.
