# Vrecorder integrity publication policy implementation

## Executive result and policy

New structurally usable, technically finalized USB recordings publish despite any
payload/CRC corruption count, fraction or consecutive cluster. Integrity checking
remains enabled; every anomaly is classified and located. No repair, interpolation,
frame replacement/removal, timing compression, re-record or retry was added.

Previously tolerant and strict corruption thresholds could veto candidate promotion,
mark the clip FAILED and leave the user without normal final MKV/PTS artifacts.
Now both policies publish usable clips. Tolerant limits remain QA alert thresholds;
strict means zero-error alert. This is an intentional new-recording behavior change.
Historical FAILED metadata/evidence and the earlier acceptance report are untouched.

## Status and publication decision

- CLEAN: zero detected frame/payload anomalies; lifecycle `completed`, integrity
  `clean`, normal final artifacts and successful JSON commit.
- COMPLETED_WITH_INTEGRITY_WARNINGS: detected anomalies, including above thresholds;
  normal final artifacts and successful JSON commit.
- FAILED: technical capture/source, structural, mux/remux, artifact, I/O or commit
  failure. Corruption threshold exceedance alone is never a USB publication fence.

The existing candidate count/PTS/geometry checks, CRC header/framing/read/scanner
checks, owner failure fence, atomic MKV/PTS promotion and JSON-last commit remain.
Warnings preserve live evidence, candidate diagnostics and original packet order.
Uncommitted output from a later failed commit is still evidence, not completed input.

Session aggregation: any hard failed clip, owner/program failure or motion cleanup
failure wins; otherwise any warning clip makes the session warning; otherwise clean.
Empty/cancelled executions do not invent a measurement clip.

## Threshold meaning and regression examples

Defaults remain fraction 0.0001 (0.01%), absolute 10 and consecutive 1. All comparisons
retain their original values/boundaries. `policy_passed` now measures alert compliance.
`threshold_exceeded`, `threshold_exceedances` and `warning_severity` make exceedances
explicit. Every detected corruption is warning even when below these thresholds.

The exact acceptance policy fixture has 3611 packets, bad frame 1883, PTS 15681ms,
candidate-only payload/CRC anomaly, fraction 1/3611=0.02769316%. It now warns and
publishes despite exceeding 0.01%. A separate real synthetic FFV1 container fixture
has 3611 packets and a candidate-only CRC mutation at frame 1883; it verifies normal
MKV/PTS/JSON/log publication and records that fixture's actual PTS (not a fabricated
copy of the hardware timestamp). Final PTS is byte-identical to extraction from
published MKV. Final bytes equal the candidate hash; live bytes remain unchanged.

Native container fixtures also publish 1/100 (1%) and 20/100 (20%, consecutive cluster).
Pure policy cases include all 10/10 corrupted frames. No replacement hard percentage
has been introduced. Structural usability is still required at every fraction.

## Hard failure distinction

Remux/mux, invalid manifest/container/scanner structure, count/PTS mismatch, source
failure and JSON commit failures retain their regression coverage. New warning-path
fault tests explicitly verify missing mandatory PTS, failed atomic video promotion
and failed final JSON commit remain FAILED with `publication_performed=false`.
Publication cannot turn a broken transaction into a warning success.

Missing frames remain distinct: USB `sequence_available=false`, missing counts and
fractions remain null; PTS gaps never become exact inferred drops. The existing pure
future authoritative DropPolicy remains unchanged and is not exercised by USB's
no-sequence validator. This pass removes the corruption veto only; it introduces no
sequence schema or platform drop policy.

## CLI and program behavior

CLI reports 'Recording completed with integrity warnings. Video published successfully',
counts/fraction/indices, unknown missing count, timing interval, alert threshold,
severity and each exceedance. CLEAN and committed warnings exit 0; hard failures
remain nonzero. This exit contract already existed and is explicitly regression-tested.

The synthetic real Session/canonical-program test corrupts the first clip above the
alert fraction, verifies entry into the next phase and normal completion. No adapter,
Coordinator or TransitionEngine change was required. Warning receipts continue under
existing success semantics; hard failures retain existing fences.

## Metadata and evidence

Existing integrity fields/counts/unique-frame union/categories/PTS/policies remain.
Added fields: `publication_allowed`, `publication_performed`, `structural_ok`,
`threshold_exceeded`, `threshold_exceedances`, `warning_severity`, `candidate_sha256`,
`final_sha256` and `final_hash_basis`. Corruption no longer populates
`policy_failure_reasons`. That compatibility field remains for existing authoritative
missing-policy failures; old metadata readers remain supported.

Candidate whole-file SHA256 uses a bounded 1 MiB read buffer within the existing total
finalization deadline. Final hash records the identical bytes moved by atomic rename;
the explicit basis states that no payload mutation occurs. Existing packet SHA
manifests, complete frame CRC locations, live/candidate logs and live evidence remain.
No exact component root cause is asserted. `publication_performed=true` is committed
only with final JSON; failures reset it and invalidate any false final JSON marker.

## Files changed

Source: vrecorder/integrity.py, finalization.py, session.py, session_cli.py.
Contract tests updated: tests/test_integrity_policy.py, test_session_failures.py.
Added: tests/test_integrity_publication.py (14 tests).
Docs: vrecorder/README.md, VRECORDER_INTEGRITY_POLICY.md and this report.
Only tests describing the former corruption veto were updated; unrelated tests remain.

## Verification

Camera-free regressions are in `tests/test_integrity_policy.py`,
`tests/test_integrity_publication.py`, `tests/test_session_failures.py` and
`tests/test_camera_program_video_adapter.py`. Use one qualified matching
Python/FFmpeg/libav toolchain and report the runner, actual counts and errors.
Historical test totals are not a claim that the current complete tree has passed
new hardware or regression acceptance. Keep private logs/manifests outside the
public source tree.
