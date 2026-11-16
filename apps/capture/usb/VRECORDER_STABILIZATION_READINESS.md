# Stabilization and readiness — 2026-10-10

Startup warm-up and mode settle are distinct contracts. The session remains a single persistent FFmpeg camera owner, with the same preview and transactional recording path. This component adds no runtime mode switching or control editing feature.

## Startup and recording gate

Default `--startup-warmup-seconds 2.0`. Start/reopen resets readiness to NOT_READY. The timer starts when the broker reader has received the **first complete nonempty video packet** from the existing persistent owner. For the intended MJPEG transport, this is the encoded delivered camera frame. The FFV1 compatibility path starts at its first delivered encoded frame. Receipt means the parent has received the complete framed payload; it does not prove sensor exposure start, V4L2 sequence or driver timestamp semantics.

The transport-header event is still an internal header-availability event, not readiness. Process launch, STREAMON, FFmpeg launch and packet PTS do not start the warm-up timer. Monotonic receipt time does. While WARMING_UP, the pipeline and preview continue draining normally and no clip gate opens. After at least the configured elapsed time, readiness latches READY; measured actual duration is first delivered frame to the first readiness observation satisfying the deadline. Sampling/packet scheduling may make actual time slightly greater than requested.

Session `open()` waits for header availability, live-mode verification and READY, then prints the normal terminal UI. `open(wait=False)` remains a nonblocking low-level startup option, but recording start is rejected until READY; callers can use `wait_ready()`. Header wait retains its existing bounded timeout; readiness wait uses a bounded timeout (by default 15 seconds plus the requested startup interval during open). Source death is a hard failure, not a readiness success. Preview is active during this wait; Ctrl+C still closes the session safely.

The recording gate checks readiness under its existing lock before reserving metadata or arming. A premature interactive `start` fails explicitly without reserving a clip; auto-record waits through session open. Warm-up packets belong to setup, not the measurement clip: they are neither accepted clip packets, final PTS entries, nor inferred dropped/missing frames.

Warm-up is performed **once per capture generation**, not once per recording. Ten seconds of preview followed by Record requires no additional startup delay. Record1/stop/preview/record2 uses the same completed readiness. Actual owner reopen requires `capture_started()` and a new first frame; no automatic owner restart was added. Closing or losing capture makes readiness NOT_READY while retaining completed-duration diagnostics.

## Separate future settle API

`vrecorder/readiness.py` provides a small thread-safe component with an injectable monotonic clock. Its production `Session` integration is always installed on the `RecordGate`; isolated low-level gate fixtures can omit a readiness component because they have no capture owner.

- `capture_started()`, `frame_received()`, `capture_stopped()` govern startup generations.
- `summary()` reports NOT_READY/WARMING_UP/READY; `require_ready()` returns the recording snapshot or rejects.
- `begin_mode_change(verification_required=True)` returns a token and blocks readiness.
- `mode_applied_verified(token, verified=True)` attests successful apply/readback. If the backend cannot read back, that must be declared explicitly with `verification_required=False`.
- `new_mode_frame(token)` attests a valid frame from the **new** mode. One such frame is the default; `--mode-settle-frames` can configure a larger count. Stale tokens or pre-apply frames do not satisfy settle.
- `begin_control_change(settle_seconds=..., verification_required=True)` and `control_applied_verified(...)` block readiness until application/verification and the independently configured delay complete.

FPS-only, resolution and pixel-format changes use apply/verify/new-mode-frame settle. They do **not** invoke the two-second startup warm-up when capture remains open. Control settling starts at successful application/verification, independently of startup. `--control-settle-seconds` defaults to 0.0; future control-specific callers can override it. No universal two-second control delay is imposed. Initial camera-control setup remains before capture and is covered by startup; no runtime controls were introduced.

Future callers must serialize mode/control changes with the recording gate, end the prior clip/segment before changing capture settings, and provide real backend evidence that a delivered frame belongs to the new mode. The current packet reader does not invent mode identity or automatically route frames into these future hooks. A backend which truly restarts capture must use a new startup generation; a mode-only settle must not conceal a real reopen.

## Metadata

Each clip includes a `readiness` snapshot taken at gate start. Session checkpoints and final session JSON include a summary. Example fields:

```json
{
  "state": "READY",
  "capture_active": true,
  "capture_generation": 1,
  "first_frame_received": true,
  "startup_warmup_required": true,
  "startup_warmup_seconds_requested": 2.0,
  "startup_warmup_seconds_actual": 2.01,
  "startup_warmup_complete": true,
  "startup_warmup_completed_before_recording": true,
  "mode_settle_applied": false,
  "mode_settle_pending": false,
  "mode_settle_frames_requested": 1,
  "control_settle_applied": false,
  "control_settle_pending": false,
  "control_settle_seconds_requested": 0.0
}
```

Final closed session summary has `capture_active=false` and NOT_READY; earlier clip snapshots remain READY. Actual elapsed time is measured relative to first packet arrival, not wall-clock epoch or process launch. `timing_origin` states this explicitly. The complete warm-up duration is latched once and does not grow with preview duration or clip count.

## No image readiness or timeline changes

Brightness, RGB means, histograms, scene change, exposure convergence and color stability are never inputs. A changing laboratory scene cannot trigger a readiness delay. No image analysis gate or frame repair was added.

The original PTS remains normalized published MKV packet PTS, with the existing 1 ms contract. Integrity policies, final JSON commit-marker, playback calculations and serialization are unchanged. Measurement missing-frame counts remain unknown without authoritative sequence/cycle; setup exclusion does not manufacture a drop count.

## Development validation and future use

Full regressions plus focused monotonic-clock tests and short camera-free FFmpeg session tests cover readiness. No physical camera or 40-minute soak is required for this development pass. A later release gate can include a long soak; it is not the next mandatory development task. When runtime piecewise FPS, mode switching, schedules or triggers are eventually designed, they can consume this readiness API; those features are not implemented here.

### GUI-death regression discovered during integration

Waiting through warm-up makes GUI-death testing occur after the GUI has been actively
consuming frames. An earlier synchronized GUI stop/control/diagnostic value could
retain a process-owned lock when that consumer was killed, blocking cleanup. The
session now uses lock-free advisory stop/enable flags and a single-GUI-writer raw
consumed counter. The stop wrapper preserves `set/is_set/wait` with short bounded
polling. These values are diagnostics/UI signals, not recording commit synchronization.
The frame slot still uses its existing bounded allocation/nonblocking lock; the
capture/record data path is unchanged. This small regression repair is included
because previously passing GUI-death behavior must remain valid after warm-up.

## Controlled FPS apply follow-up (2026-10-10)

The program/manual transition engine now consumes the mode-settle API. Linux
FFmpeg FPS transitions intentionally retire/reap the old owner before starting
a new owner with the same geometry/fourcc. The logical startup generation is
preserved for this explicit controlled transition only; shared mode/control
readback and post-verification new-owner packets complete mode settle. No 2 s
startup timer is rearmed. Real source loss remains failure, not controlled mode
settle. Preview/ROI-only changes retain the original owner and readiness.
See `VRECORDER_PROGRAM_AND_TRANSITIONS.md` for exact backend/provenance limits.
