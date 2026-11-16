# Runtime contract — 0.5.3

This records the latest approved timing rules implemented in this release. It
supersedes the older `interval next/now`, repeated whole-second alignment,
manual-capture grid reset and old-motion restoration descriptions.

## Clock, order and ownership

The original active whole-second alignment runs once after startup settle and
Start capture confirmation (or auto start). A monotonic session clock runs from
then on, including pause and settle. Images record wall/session time measured
immediately before acquisition, not a substituted scheduled timestamp.
Positive finite decimal intervals are accepted; whole seconds are recommended.

One main loop owns scheduling, storage and camera-control requests. A terminal
thread submits completed commands through a bounded queue; a child process owns
the native camera. No input thread writes camera settings or takes pictures.
At a shared event time: session termination/limits, motion End, schedule events
(interval before motion), entered live commands, detections, hold expiry, then
an automatic image. At most one automatic image starts at that processing point.
Separate explicit capture commands are retained and processed individually.

`latency_s` ends after the main image is encoded, flushed and atomically published.
Control readback, reference-pair storage and logging have separate costs. The
cycle-end diagnostic is sampled after pair storage/readback; its own log write
follows it. Final wait is calculated last, after these operations and ordinary
output submission. Production and simulation use the capture-start window below;
completion costs do not relabel an already valid image as missed. Legacy
adaptive/strict fields remain readable but cannot bypass this admission rule.

## Commands and grids

| Action | Behavior |
|---|---|
| `interval SEC` | Set current normal interval and replace its grid with origin at application time. If normal capture is active and unpaused, its first image is immediately due. |
| During motion hold | Update the normal interval/grid, retaining the motion grid and hold; no extra normal image. |
| During pause | Update the normal interval/grid, saving no automatic image. |
| `capture` | Independent image at the next safe point, even while paused. Does not reset either grid, hold, return or reference. |
| Capture coincides with a due automatic slot | That one slot is a `capture_override` drop; capture is a separate cycle/image. Expired future slots follow the capture-start window policy. |
| `pause` | Mask automatic image/pair saving. Detection, schedule, clocks and hold keep running. |
| `resume` | Remove the manual pause; take the next equal/future slot on the existing effective grid. No extra immediate image or catch-up debt. |
| CSV `stop` / `resume` | Independent schedule pause. Live resume cannot remove a schedule pause. |
| `quit` | Confirm, finish the current protected image, cancel pending commands, finalize and close. Default answer is No. |

Example: pause at 105, `interval 4` at 107, resume at 114 -> next image at 115.
A manual capture does not alter that calculation. Pause, settle and a motion
replacement of the normal grid create no normal-grid drop debt. Only active
missed slots increment drop/cycle counters; camera-unavailable and overrun causes
are recorded separately. Failed attempts do not consume image numbers.

## Scientific capture-start admission (2026-10-11)

Within each unchanged cadence/grid, target `t_n = origin + index * interval`.
Late capture or slow save never changes origin. Explicit interval/phase changes
retain their established fresh-grid semantics.

Before scheduled acquisition/selection, require strictly:

`now < min(t_n + interval/2, t_(n+1) - B - G)`.

`G = 0.001 s`. `B` estimates known manual exposure plus one source-frame period
for readout/dispatch allowance. With AE, exposure duration is unknown: source
period is an estimate, not a guarantee. Encoder, filesystem, readback and terminal
cost are excluded from B. No valid window (B+G >= interval) is an explicit error.

Equality is MISSED. All expired unfulfilled slots retire in one range event,
including cycle IDs, target range, origin, interval and reason. A still-valid
delayed slot may be saved; otherwise wait for the next original target. No burst
of expired observations, target substitution or changed t0.

Absolute lateness <= 0.001 s is ON_TIME independently of interval. Greater valid
lateness is DELAYED and produces a warning, with `lateness/interval` as diagnostic
information. A one-minute lag on an hour grid remains useful. Save completion can
expire a future slot, but cannot invalidate the image already started validly.

`capture_start_s` means application acquisition dispatch; frames reused following
a detector read use delivered-frame selection time with an explicit basis label.
The USB source continuously streams; these are not sensor exposure-start times.
`frame_received_s`, acquisition, encode, write, previous completion and wake/dispatch
timing remain separately available in the timing log. Unknown values are null.

Four bounded material-lag samples label STALLED/RECOVERING/DIVERGING; on-time
jitter clears this history. Labels never force resync, drop or repair.
If a protected cycle spans the finite duration end, remaining unfulfilled targets
strictly before that end have an explicit duration_elapsed_unfulfilled MISSED
range. A satisfied max-frames/image-number goal does not invent later targets. Local image
losses and material timing anomalies produce completed_with_warnings; hard owner,
output, transaction and invariant failures remain failed. Successful image numbers
stay compact; cycle IDs and explicit missed ranges preserve the intended timeline.

## Motion window versus active hold

A motion window enables detection. It does not itself start a burst or stop an
already active normal grid. A first accepted detection starts the motion grid
at frame receipt. If that same frame is already being saved by ordinary capture,
it satisfies the initial motion image; another read/save is not requested.

A positive hold expires at last accepted detection receipt + hold seconds.
Retriggering that same rule extends the hold without resetting the motion grid.
With hold=0, an evaluated no-change ends the override; not-evaluated does not.
At exact positive-hold expiry, an accepted detection refreshes it first. A frame
received at or beyond End is not accepted for that window.

`motion off` or End disables new detections. Positive hold continues to expiry;
zero hold ends immediately. Return previous uses the latest normal interval and
its existing grid, including live interval changes during the hold. Return none
keeps the interval remembered but disables normal saving. A later interval command
can enable it again. Neither return mode generates an extra image or uses the
last old image as a new grid origin.

New motion rules replace detection configuration, not an already active hold.
That hold continues until expiry or the new rule's first detection. The latter
replaces the old interval, hold and return together and starts a new motion grid.
Old End events are scoped to their rule ID and cannot terminate a newer window.
Replaced motion rules are never restored automatically.

Live syntax:

```text
motion INTERVAL [end=TIME] [hold=SECONDS] [return=previous|none]
motion off
```

Without End, the window is indefinite. Without hold, use session hold default.
Without return, use session return default; when unset, choose previous if a
normal interval exists, otherwise none. Explicit previous needs a normal interval
when applied. A future CSV row may rely on a prior live interval; check mode warns
when no static interval is known, runtime rejects the row if still unavailable.
Rejected events are displayed and logged without replacing the existing rule.

End accepts absolute session seconds (`end=5000`), a positive relative offset
(`end=+60`), or the next local clock occurrence (`end=12:30:00`). A passed/equal
local clock value resolves to the next day. Resolution happens once at application
and prints the date, local offset and session deadline. Subsequent wall-clock
changes do not move that monotonic deadline or resynchronize the session.

## Camera settings, settle and restoration

Commands: exposure/exp, gain, ct/awb, rgain, bgain. Numeric native ranges/steps and
automatic-mode support are checked before writes. Startup and runtime use the same
native controls. Successful writes are verified, settings history committed, then
settings_id incremented for subsequent image rows. Failures restore the previous
working configuration. If restoration cannot be verified or a control reply
times out, reopen using the previous accepted configuration and verify fresh
frames before continuing. Rejected and rolled-back changes retain their old
settings_id. Failed recovery ends at the configured failure limit; an unresolved
control state is never claimed restored or exported as final settings.

Runtime settle is on by default; CLI/JSON, setup and CSV can select the default.
`s` or `ns` overrides it for one command. Settling uses the configured seconds
budget and original ROI channel means. It masks image saving and detection but
keeps timers/schedule running. An active hold may expire. Settle completes before
the next queued camera command; pause cannot cancel it. Ending the session can.
After settle, continue at the next grid slot without settle drop debt. Manual
pause remains independent. Missing frames are acquisition failures, not stability.

All accepted camera changes (including no-settle) clear the detector reference.
The first fresh frame establishes a new reference and cannot trigger. Active hold
continues. With ns, no stability wait protects subsequent comparisons from
transitional frames; this is the selected trade-off for short intervals.

## Digits, metadata and safety

`digits N` accepts 1..6, increase only; the same value is a no-op. Before extension,
check the entire remaining numeric range for any existing matching image, across
padding widths. A collision rejects the change unless this invocation has -f.
Already saved filenames are unchanged. Duration/max-frames limits remain unchanged.
The terminal reports remaining capacity and, for a simple interval session, its
nominal first-to-last span in seconds and human time.

Initial replay settings remain immutable in metadata. Runtime camera states and
digit changes have histories; commands/transitions/errors are in a quoted event
CSV. Camera values use a separate CSV with their readback time and settings_id.
One first-image JSON accompanies default CSV mode, never thousands of JSON files.
Force overwrites only images actually written; it is not persisted as permission.

## Scope and verification limits

Automated tests cover pure timing, fake-driver control writes/readbacks/rollback,
actual PNG/JPEG/CSV storage, synthetic OpenCV detection and POSIX pseudo-terminal
input while acquisition continues. Physical USB control behavior, Windows console
and DirectShow, graphical preview, RPi throughput and multi-week endurance still
require target-system testing. Preview 2 fps remains a test default.

Detector settings are selected before capture. Runtime commands to change detector
type/threshold are not part of this release. IoT remains the inactive standalone
integration boundary; no network transport or remote-camera streaming is claimed.

## Control transactions and frame health (0.5.3)

A control OK means SET/readback accepted that standard control, not that all
internal image processing is manual or that the stream is healthy. DirectShow
runtime changes only write the affected control group. Full open/reopen and
rollback apply the full required configuration.

After OK/ROLLED_BACK, request one fresh frame with the normal bounded frame
budget. This diagnostic frame is not a numbered saved image or motion input.
Log stream_health separately. This is mandatory even for `exp VALUE ns`;
optional settle remains a separate stabilization phase. No clock synchronization
is repeated. A frame failure enters the existing camera recovery path.

REJECTED leaves known settings and capture unchanged. Missing control reply or
failed rollback enters recovery using the previous accepted configuration; the
control failure is logged as control_error, not counted as a failed image. If
recovery succeeds, continue the session. If it fails, only actual failed
recovery attempts increment the consecutive failure streak.

Recovery: close/terminate the previous camera owner, re-resolve the pinned
physical identity, open and apply resolution/FourCC/FPS/controls, then obtain
fresh frames and settle. Never silently select a different device. The factory
creates a new frame-ID generation. Any fresh recovery frame resets the streak;
repeated exceptions propagating through layers are still counted once per
attempt. At limit 3: initial stream failure + two failed recoveries ends capture.
A control-only failure starts recovery with no extra frame-failure increment.

Terminal messages report attempts, open/settle phase, count/limit and completion.
Events include control_error, stream_health, camera_reopen_attempt (STARTED),
camera_reopen_failed (ERROR), camera_disappeared (ERROR), camera_recovered (OK).
Session metadata adds camera_failure_streak, control_state_verified and
camera_exit_policy. Image failures/cycles remain separate from recovery attempts.

The exit policy is leave_last_state. No automatic AE/AWB reset, factory reset,
OS camera-mode switch or vendor register write occurs on exit. Unknown control
state triggers recovery; if unresolved, final settings are not exported. Known
SET intent with failed frame delivery may still be exported under the existing
final eligibility rules; it is not proof of a usable stream. Metadata and stream
health events record that distinction. Device reset after a native driver hang
cannot be guaranteed by releasing/terminating the process.
