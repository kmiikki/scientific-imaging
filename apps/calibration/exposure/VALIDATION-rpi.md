# EXP v1.0 offline validation — 2026-10-29

Interpreter: `envrun rpi` → /opt/rpi/bin/python 3.13.13.
NumPy 2.4.3, OpenCV 4.10.0, Matplotlib 3.10.9.

- **16/16 unittest methods PASS**, no skipped tests.
- USB source hash matches the specified v0.13 SHA256.
- The original USB search body is executed as the independent oracle; 60
  combinations compare every candidate control, phase, acceptance and final
  status. Includes numeric targets, maximum, low/high/channel/ignore rules and
  three nonlinear simulated responses.
- Additional verification correction/rejection, no-safe exposure, seed warnings,
  unit conversion, reported hardware limits, ROI JSON, raw BGR channel statistics,
  CSV/JSON/image/plot outputs and unique directories pass.
- Fake-camera delayed and quantized exposure, fixed-gain mismatch, missing
  metadata, increasing timestamp, request release, full CLI lifecycle and
  configuration-failure cleanup checks pass.
- Syntax compilation passes. `--help` and `--version` succeed; version is 1.0.
- Real picamera2/libcamera/picamera imports were blocked by a temporary import
  guard during the suite. Lifecycle tests install explicit fake modules.
- Test figures and output files were created in temporary directories.
  Last test log: `/tmp/exp-v1-validation.log` (temporary artifact).
- OpenCV emitted an existing GDAL/libavif build/runtime version warning during
  image tests. PNG output and all tests passed; no packages were changed.

No camera was opened and no hardware test or Git commit was performed. The new
program, tests and documentation are additions; USB, legacy, AWB and focus source
files are unchanged. Hardware acceptance remains pending, especially exposure
quantization tolerance, frame duration limits, long-exposure behavior and actual
metadata/pixel response timing. See README-rpi.md for commands and limitations.

## Hardware follow-up and display regression — 2026-11-01

This section supplements the original offline-only release record above.
Persistent evidence, exact invocations, logs, native images and metadata:
`${EVIDENCE_ROOT}/exp-acceptance-20261101-132508-734534/REPORT.md`.
Interpreter remains `/opt/rpi/bin/python` 3.13.13; system camera packages are
Picamera2 0.3.38 and libcamera 0.7.2+rpt20261009-1.

- IMX708 one-shot AF reused CamPreview's existing asynchronous lock and ROI
  Sharpness's native Laplacian-variance metric/window mapping. Scanning and
  Focused were observed, followed by a verified manual position of 0.619017 D
  from an initial 1.0 D. Eight-frame median native ROI variance increased
  1303.233451 to 2663.351474 with identical actual exposure (7919 us), analogue
  gain, ColourGains and DigitalGain in both groups. The operator could not make
  a firm visual sharpness judgment at this preview resolution. IMX477 received
  no AF commands.
- Preview diagnostic: a 320x240 input remained native-size inside a 640x480
  client. Removing Qt's toolbar alone did not fix the unused margins. Explicit
  aspect-preserving scaling of only the display copy, with an image-sized
  compact window, made both image and client 640x480. The operator confirmed
  correct aspect ratio and no unnecessary margins in the corrected live EXP
  preview. Original measurement pixels, ROI geometry and saved images are
  unchanged. No link between window margins and optical softness is asserted.
- Fixed-setting target runs: IMX477 RGB 127.503906 / 127.541515 / 127.501628;
  IMX708 on a verified uniform ROI 127.593216 / 127.879097 / 127.586753. All six
  statuses were OK. Explicit analogue gain, ColourGains and exposure seed were
  identical within each camera series. No new numerical acceptance tolerance
  was introduced; these are measured results, not a new repeatability limit.
- IMX477 max search completed OK, requested 114374 us / reported 114368 us.
  IMX708 max search on the uniform ROI did not complete within the bounded
  300 s run: its 1 us final corrections continued rejecting saturated frames.
  Initial contrast-scene IMX708 target/max failures remain in separate folders;
  they were not overwritten by the uniform-target tests.
- Bounded 100/500 ms seed acquisition readbacks: IMX477 99999/499998 us,
  IMX708 99991/499995 us, using frame durations with overhead. Tight IMX708
  `-e 100 --fps 10` failed correctly: 99549 us readback was outside the
  unchanged 50 us tolerance; no numerical sample was accepted. Its timeout
  printed only `ERROR:`. Full long-seed optimization was not certified: EXP
  changes exposure after its seed, and a long 1 us correction sequence was
  interrupted. Partial CSV/readbacks survived; interrupted runs have no final
  verification images or successful summary.
- SIGINT returned 130 and subsequent full EXP captures reopened both cameras.
  All completed-run PNGs, CSV, JSON/log values and accepted request metadata
  were independently checked. Wrong-setting readbacks remained rejected.
  DigitalGain ranges are recorded per case and were not claimed locked.
- Known unresolved behavior: some contrast-scene runs retain NO SAFE EXPOSURE
  even when their final independent verification is accepted. EXP also has no
  CLI option to retain the separately obtained AF position; new IMX708 EXP
  sessions reported LensPosition 1.0 / Idle. These search/configuration issues
  were not changed as part of the isolated display correction. Metadata alone
  still does not establish optical/ISP settling.

Software checks: **18/18 EXP unittest methods PASS**, including two display
regressions and the unchanged 60-case USB oracle; **47/47 CamPreview tests
PASS**; ROI Sharpness `--self-test` PASS; changed Python sources compile and
`git diff --check` passes. The fake-camera lifecycle fixture now disables
unrelated working-directory ROI discovery, so the suite also passes from the
repository root containing the pre-existing 4056x3040 roi.json. Real camera
imports were blocked for the EXP unit suite. AST comparison confirms that
`optimize`, `make_measurement`, `analyze_roi`, `save_results` and the entire
`PiExposure` class are unchanged. Existing tracked user changes were preserved;
no commit or environment/package modification was made.

## Combined exposure readback tolerance — 2026-11-01

This follow-up replaces the absolute-only measurement comparison described in
the historical records above. It leaves the search, fence selection, strict
fence confirmation, pixel statistics and preview unchanged.

- Verified historical 100 ms / 10 fps invocation had no tolerance override;
  its retained source default was 50 us. Candidate-phase audit: seven stale
  49986 us fence readbacks and 97 readbacks at 99549 us, all rejected. The latter
  differ by -451 us (0.451 percent), beyond the former 50 us limit. Gain/WB were
  correct. No historical failed run was relabelled successful.
- Measurement comparison now accepts inclusive
  `abs(reported_us - requested_us) <= max(50, 0.01 * requested_us)`.
  The existing `--exposure-tolerance-us` option controls only the separate
  strict fence allowance, default 50 us. No new CLI options were added.
- Strictly confirmed fence and candidate timestamps are linked in the audit.
  Candidate readbacks must be later than that fence and outside its strict
  band. Overlapping/touching candidate and fence acceptance intervals fail
  closed without changing the original fence command selection. Increasing
  timestamps, same-request pixel copies, `queue=False`, gain/WB checks and
  consecutive-frame/time settling requirements remain intact.
- Requested/reported exposure, signed difference, actual comparison tolerance
  and exposure-only PASS/FAIL are recorded separately in JSON/audit and verbose
  output. Raw metadata and CSV units/meanings are preserved; exposure PASS is
  distinct from overall control/provenance and RGB safety acceptance.
- **27/27 RPi EXP unit tests PASS**, including inclusive boundaries in both
  directions, absolute floor, relative examples, 100000/99549 us, invalid/wrong
  exposure, closely spaced candidates, old/fence-frame rejection, interval
  overlap, unchanged gain/WB checks and metadata/output consistency. Existing
  60-case USB search oracle and display regressions pass. Real camera imports
  were blocked for software tests; `--help`, syntax and diff checks pass.
- Final-source hardware test, currently identified camera 1 imx708_noir:
  100000 us requested / 99549 us reported, -451 us difference, 1000 us tolerance.
  Four consecutive candidate readbacks passed after a strictly confirmed
  50000 us fence. Fourteen transition/stale readbacks remained rejected.
  Independent audit of the recorded settings, intervals, fence ordering and
  timestamps passed. DigitalGain was 1.0 in accepted candidate frames and
  1.0–1.000082493 across the audit; it was not locked. SIGINT returned 130 and
  reopening/closing the camera succeeded.
- This was a bounded first-seed acceptance test, interrupted after its verbose
  PASS; **full long-exposure optimization was not tested**. Its partial CSV
  and request audit are preserved, with no successful optimization summary or
  final verification image implied.
- Current control info exposes ExposureTime min/max/default (9, 77208145,
  20000 us), without a step attribute. Sensor mode records provide bounds,
  not an identified physical step. The 1 us command grid and repeated rounded
  readback levels do not establish a sensor line time or physical integration
  precision. Reported ExposureTime is metadata, not an independent measurement
  of physical integration time.

Persistent final-source evidence:
`${EVIDENCE_ROOT}/exp-readback-20261101-142747-217665/REPORT.md`.
The separate NO SAFE EXPOSURE status inconsistency, slow max-boundary correction
and focus-setting persistence remain follow-up tasks and were not fixed here.

## EXP v1.1 bounded completion, ISO and explicit focus — 2026-11-01

Source baseline: the user's dirty working tree at master
`2cda46d7d531396e4a3d8dac62953ae030120140`, including the prior preview and
combined-tolerance work. The discretization study at
`${EVIDENCE_ROOT}/exp-discretization-20261101-181109/REPORT.md` supplied the
bounded readback-repeat rationale; no new staircase mapping was performed.

Implementation:

- `camera_shared.controls.ExposureReadbackTracker`: confirmed measurement-only
  tracking of requested/reported settings, previously seen settings and different
  requests with the same report; fixed capture/control identity and reset.
- `camera_shared.iso`: positive finite ISO/analogue multiplier conversions,
  ISO = 100 * analogue gain, separate from DigitalGain and USB register units.
- RPi EXP `--iso` mutually exclusive with `--gain`; `--lens-position` in dioptres,
  opt-in manual focus with advertised bounds and readback checks. IMX477 receives
  no AF controls. Default gain/focus behavior is retained.
- At most eight safe-interval recovery probes, 18 maximum-refinement probes,
  eight final-correction probes and one fresh fallback. The exceptional numeric
  long-seed path can recover an interior safe anchor after opposite rejected
  endpoints; the ordinary target path remains oracle-compatible.
- Explicit final safety/completion/goal/termination fields; late safe verification
  cannot retain NO SAFE EXPOSURE or automatically become OK. Fresh rejected final
  images remain diagnostic. Existing exit contract remains 0/1/130.
- UI-only “Exposure transition” / “Measuring”; audit phases remain
  `fence` / `measurement`. Strict fence and max(50 us, 1%) measurement allowances,
  pixel rules, ROI and native saved pixels are unchanged.
- Empty capture timeouts now identify requested/reported exposure and tolerance.
  SIGINT during cleanup is deferred until camera closure and reflected as exit
  130 in an already written summary/log.

Offline: **49/49 EXP**, including the unchanged 60-case USB oracle, **7/7 shared
helper**, **47/47 existing Python CamPreview**, and **3/3 budget/audit harness**
tests PASS. Hardware-derived fixtures cover the old accepted-image/NO SAFE
contradiction and the 33.333 ms frame-limit rejection. The documented broad
`python -m unittest discover -s tests -v` command was run once in
`apps/capture/usb`: 1054 tests, 3 failures and 103 errors. The environment lacks
pytest and contains x86-64 native recorder executables on this ARM64 host;
native build and runtime/PTY assertions also failed. That suite is not claimed
passing; no unrelated binaries, dependencies or recorder code were changed.

Hardware used `/opt/rpi/bin/python`, local DISPLAY=:0, 1280x720, centered native
320x240 ROI, explicit ISO and WB; IMX708 used LensPosition 0.6190172433853149 D.
The user confirmed the live image and the two new stage labels. Exactly **10 EXP
invocations** used **387.62 seconds** active run time (budget 20 minutes):

| Case | Result |
|---|---|
| IMX708 target | PASS, RGB 127.465781, OK |
| IMX477 target | PASS, RGB 127.368064, OK |
| IMX477 maximum within 8 fps / 125 ms request bound | PASS, final safe, OK; not an unrestricted sensor-wide maximum |
| IMX708 100 ms seed, flexible frame limits | PASS full search, seed readback 99.991 ms, final RGB 127.530230 |
| IMX708 500 ms seed, flexible frame limits | PASS full search, seed readback 499.995 ms, final RGB 127.605490 |
| IMX708 and IMX477 interruption/reopen | Both PASS, exit 130 and reopen/close |
| Initial IMX708 maximum, 30 fps | FAIL: 33.333 ms request reported 32.876 ms, outside 1%; correctly rejected |
| IMX708 maximum retry, 8 fps | FAIL watchdog at 90 s during cleanup; saved image safe but search incomplete; reopen succeeded |
| IMX708 final maximum retry, 8 fps | FAIL acceptance: bounded 87.86 s run, FINAL VERIFICATION FAILED, eight corrections then rejected fresh fallback |

No provenance, timestamp, gain/WB or focus audit inconsistency was observed.
DigitalGain remained recorded, not locked. Saved image/ROI statistics and
summary/log/terminal status checks passed, including rejected diagnostic images.
All cameras were released and reopened after each run. No additional physical
run was started after the budget reached ten.

**Not fully accepted:** IMX708 maximum-boundary final verification remained
unsafe (blue clipping varied between captures at the same reported exposure).
Review also found fallback could reverse an established correction direction;
the final source restricts fallback to that direction and preserves the historical
best-safe observation separately. That final small guard has offline regression
coverage but **has not been hardware-tested**, because the run budget was exhausted.
The last hardware-tested source and final offline-tested source are archived
separately. No claim is made that the final guard alone resolves the noisy maximum
boundary. Fixed-FPS endpoints without integration-margin headroom remain an
explicit limitation, not grounds to widen readback tolerance.

Full commands, source snapshots/hashes, task-only diff, metadata, logs, PNGs,
software results and the remaining acceptance items:
`${EVIDENCE_ROOT}/exp-finish-20261101-190208/REPORT.md`.

## One-run IMX708 maximum follow-up (2026-11-01)

The follow-up report is in
`${EVIDENCE_ROOT}/exp-imx708-max-verify-20261101-193154/REPORT.md`.
Offline EXP tests: 51/51 PASS; shared readback and ISO tests: 7/7 PASS.
The final fallback guard also checks that a confirmed reported exposure
does not reverse the correction direction. No pixel threshold, readback
allowance, fence rule, search budget, or capture configuration changed.

One IMX708 NoIR maximum run used the previous 1280x720 stream, centered
320x240 ROI, ISO 150, fixed ColourGains, explicit LensPosition, and 8 fps.
It completed in 79.39 s without the watchdog. The final fresh frame requested
82.627 ms and reported 82.623 ms; it passed the pixel rules. Status was
`SAFE - SEARCH INCOMPLETE`, with `quantized_boundary_unresolved` and
`goal_reached=false`. Audit checks passed and a no-stream reopen succeeded.
This verifies a safe final image in this one configuration, but does not
establish the maximum. The fallback branch was not entered in this run, so
its new reported-direction condition has offline regression coverage only.
At the boundary, different fresh frames with the same reported exposure
were accepted and rejected because blue pixels reached 255. The recorded
DigitalGain changed slightly; these data do not isolate its causal effect.
