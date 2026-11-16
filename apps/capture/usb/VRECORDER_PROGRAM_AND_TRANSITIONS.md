# Program and common transitions — v1 development contract

Manual terminal commands and timed program events use `TransitionEngine`; neither
has a private FPS/spatial mutation path. One clip has one fixed source FPS and one
immutable FOV/ROI rectangle. Source resolution and pixel format stay fixed for the
logical session. Existing readiness, integrity policies, transactional publication,
packet PTS and playback algorithms remain in force.

## Commands

```text
fps 60
recording fov
recording roi
preview follow
preview fov
preview roi
program load FILE
program start
program pause
program resume
program stop
program status
```

`start [NAME]`, `stop`, `status`, ROI loading and session close remain available.
`fps` submits a validated asynchronous manual request; status identifies the active
transition. Spatial command wrappers submit through that same engine and wait for
completion. A normal stop waits for outstanding transitions before stopping the
resulting active clip. Start rejects an unfinished transition. Loading a program
never starts recording. The `recording` event field selects spatial geometry; it
is not an enable/start flag. Use the existing recording command to open the gate.

A different FPS or recording view while recording finalizes the old clip, applies
all requested state changes, then opens one new normally named clip. A combined
FPS+recording change produces **one** boundary. While idle it changes the next
clip's state without starting one. Preview-only changes and same-value requests
produce no boundary, camera restart or readiness reset. ROI must already be valid
before requesting ROI. Runtime ROI reload remains idle-only.

## Program JSON v1

```json
{
  "version": 1,
  "events": [
    {"at_s": 0, "fps": 120, "recording": "roi", "preview": "follow"},
    {"at_s": 30, "fps": 60},
    {"at_s": 60, "recording": "fov", "preview": "fov"}
  ]
}
```

Only `version`, `events` and `ramps` are allowed at the root. Events require finite,
nonnegative `at_s` and at least one of `fps`, `recording` (fov/roi), `preview`
(follow/fov/roi). Unknown/duplicate JSON keys, invalid types, NaN/infinity, empty
programs and unsupported FPS fail. Events are sorted; equal-time nonconflicting
fields merge into one transaction, but conflicting values for a field fail.
The complete materialized timeline is validated at load and again at start.
Files are limited to 1 MiB and expansion to 4096 events; no capture mutation occurs
until start. The file SHA-256 and canonical expanded event list are retained.

Optional `ramps` entries:

```json
{"type":"values","parameter":"fps","start_s":0,"hold_s":10,
 "values":[120,80,60,30,10]}
```

```json
{"type":"linear","parameter":"fps","start_s":0,"from":120,"to":60,
 "duration_s":60,"step_s":20}
```

Values yield start+i*hold; linear yields from+(to-from)*offset/duration at offset
0, step, ... plus the exact endpoint when needed. Rational expansion happens at
load; execution uses only materialized events. Every generated value must match an
advertised FPS at the unchanged source geometry/fourcc. The linear example yields
120,100,80,60; it is rejected if any rate is unavailable. No rounding/snapping to
camera modes is performed. No exposure/ROI/geometry ramps exist in v1.

## Clock, override and serialization

Elapsed program time uses monotonic time. Pause freezes only this clock; capture,
preview and recording continue. Resume excludes paused wall time and does not
restore earlier state. Manual override works while running or paused; it does not
cancel the program. The next relevant program event can overwrite that parameter;
events touching other parameters leave the manual value alone.

Stop cancels future scheduling and not-yet-started program fields in the bounded
pending request; retained manual fields survive. An already active transaction is
allowed to finish safely: a finalization/backend operation cannot be rolled back
mid-flight. Wait for its completion before reloading/restarting the program.
Stop leaves applied state and recording enablement unchanged. A completed or
stopped loaded program may restart from elapsed zero after its active work finishes.

The engine has one active transaction and at most **one pending desired-state**.
A later pending request retains untouched fields and replaces earlier values for
the same field. Each input, coalescing/cancellation and apply/failure is logged.
Contributors and per-field manual/program sources explain merged transactions;
inline contributor history is capped at 64, with all original inputs in events.jsonl.
If multiple program events became due, only their final desired state is submitted;
all event IDs remain in provenance and superseded/coalesced events are logged.
There is no unbounded FIFO of historical mode changes and no blind catch-up burst.

V1 is not hard real-time. Finalization is synchronous at a boundary, and CPU/I/O,
mode verification and restarted owner delivery add latency. Event lateness is
reported relative to monotonic program time. Session/UI waits poll the clock;
a blocking spatial command can defer polling and thus coalesce events afterward.

## Linux/V4L2 FPS mechanism and readiness

FFmpeg's launched V4L2 input FPS cannot be safely retargeted with a filter command.
This implementation therefore uses the explicitly permitted **controlled owner
restart** for FPS only:

1. Validate exact current W/H/fourcc mode support and exposure before stopping a clip.
2. Finalize/commit the old clip; a failed result prevents the next clip/mode apply.
3. Begin mode settle. Request old owner shutdown and reap its FFmpeg/time process,
   native demux and packet/preview reader before launching the next owner.
4. Reapply shared camera controls with `fixed_fps=True`, including supported
   exposure_dynamic_framerate=0, while allowing AE and preserving LifeCam mapping.
5. Launch the new persistent owner with requested FPS, same source geometry and
   transport; shared `verify_live` checks negotiated mode and control readback.
6. Observe complete new-owner packets **after** verification; finish configured
   mode-settle frame count, then READY and (if previously active) the next clip.

Physical capture closes/reopens at FPS boundaries. There is only one V4L2 owner
at a time, not a claim of one physical open for the entire multi-FPS session.
Logical session/readiness startup generation and the original warm-up duration
remain unchanged; mode generation advances. There is no automatic 2 s warm-up and
no image-based settling. GUI/shared latest-frame slot persist across owner changes.
Spatial/preview-only transitions retain the same physical owner PID and generation.
Real unrelated source death/readback/new-mode delivery failure remains fatal.
A controlled restart does not grant general source-failure recovery privileges.

Initial stream open still waits for startup warm-up starting at its first delivered
packet. The normal strict exposure <= frame period check remains; an incompatible
manual exposure rejects the FPS/program **before** any boundary. No fallback FPS,
exposure change or altered units is applied. Missing dynamic-framerate control is
still tolerated via existing shared capability handling.

## Failure and metadata

Failed finalization, broker/source failure or mode verification/settle failure
prevents the next clip. Program apply failure sets program failed and stops future
events; pending transitions are discarded with explicit failure records. A clean
or policy-accepted integrity-warning result can continue through a boundary. Event
logging is best effort and cannot strand transition/session cleanup. Session close
stops program scheduling, closes the engine, finalizes current recording and reaps
resources using the existing bounded cleanup path.

Each clip snapshots `source_fps_requested`, `source_fps_verified`, `spatial`,
`readiness`, `started_by` (initial/manual/program) and `transition`. Provenance
contains request ID/source, requested monotonic time, old/new state, requested and
verified FPS, apply time, first verified new-mode packet time (FPS changes only),
record-gate opening time, and first accepted recording packet monotonic time.
For program-origin transactions it includes file/hash/events, scheduled and
request-seen program time, applied program time, lateness and per-event timings.
`new_clip_start_monotonic_s` is gate-open/ARMING time;
`new_clip_first_packet_monotonic_s` is actual first accepted packet arrival.
Session `program` stores clock/status, identity/timeline and pending transition;
`controlled_owner_history` identifies retired sequential owners and their exit codes.

Each new clip's final packet PTS normalizes independently to zero. Setup/boundary
frames are outside clips, not manufactured dropped frames. Source packet indices
are not authoritative V4L2 sequence/cycle. Container timing stays 1 ms; observed
PTS gaps are preserved and exact camera drop counts remain unknown. Spatial,
integrity and playback contracts are unchanged.

## Limits and future work

Camera-free regressions cover programs, ramps, clocks, coalescing, failure fences
and real FFmpeg clips with controlled FPS restart. Physical FPS-transition latency,
AE behavior and platform cadence have not been validated in this pass. There is
no timing/performance guarantee for short ramp holds versus remux latency. A short
bounded hardware check is the appropriate follow-up when needed; long soak is a
later release gate, not automatic development validation. No resolution/pixel
format switching, schedule, triggers, logger sync, async-finalization redesign,
new timestamp schema or playback export is implemented. Future control inputs can
submit validated desired-state requests to the engine without bypassing these fences.
