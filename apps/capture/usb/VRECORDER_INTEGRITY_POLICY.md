# Vrecorder integrity policy

New recordings use observational integrity classification. A structurally usable,
technically finalized recording is published even with substantial corruption.
Existing historical FAILED metadata and evidence remain unchanged.

- CLEAN (`integrity.status=clean`, lifecycle `session_status=completed`): no detected
  payload/frame anomaly or confirmed missing frames.
- COMPLETED_WITH_INTEGRITY_WARNINGS (`completed_with_integrity_warnings`): normal
  published MKV, original PTS and committed final JSON with detected anomalies.
- FAILED (`failed`): hard capture/source, structural, mux/remux, mandatory artifact,
  I/O or transaction failure. No false successful commit is permitted.

## Alerts, not corruption vetoes

Default tolerant QA thresholds remain fraction 0.0001 (0.01%), count 10 and consecutive
count 1. Any corruption is a warning, even below all thresholds. Exceeding any threshold
sets `threshold_exceeded=true`, lists `threshold_exceedances`, and labels warning
severity `above_policy_threshold`; otherwise severity is `within_tolerance`.
Strict now means a zero-error **alert**, not rejection of a usable recording. This
intentional behavior change applies to new recordings under either CLI mode.

1/3611=0.02769316% exceeds the fraction alert yet publishes with warnings.
1% and higher corruption also publishes when technical structure remains usable.
`policy_passed` describes alert compliance; `passed`/`publication_allowed` describe
validation eligibility. A failed commit sets publication success false.

## Observations and evidence

Unique unreliable frame indices are the union of live/candidate CRC-invalid frames
and payload-SHA-changed packets, never slice counts. Categories remain
shared_corruption, candidate_only_corruption, payload_changed_but_crc_valid and
other_integrity_anomaly. No component root cause is claimed. All affected indices,
final-relative PTS, CRC diagnostics, hashes and policies are retained. Candidate SHA-256
is measured; final SHA256 describes the same bytes promoted by atomic rename, with
that basis explicitly recorded. `structural_ok=true` records successful structural
inspection; `publication_performed=true` appears in successfully committed final JSON.

No bytes, frames or timestamps are repaired, replaced, interpolated or silently
removed. Gaps and corrupt packet timestamps remain in measurement/playback timelines.
Original PTS and the 1 ms timing contract are unchanged.

## Missing frames and timing gaps

These remain separate from payload corruption. USB lacks authoritative sequence:
sequence_available=false; missing_frames/fraction/ranges=null. Observed PTS gaps are
reported without an exact inferred dropped count. The preexisting pure future
DropPolicy validation/threshold behavior remains unchanged; it is not used by USB
publication and is not a corruption veto. Platform-specific authoritative policies
remain a later acceptance decision.

## Transaction and execution

Structural manifests/count/PTS checks, CRC header/framing/read failures, source fences,
remux success, exact geometry, mandatory PTS and JSON-last publication remain strict.
Known frame/slice CRC invalidity is observational; unreadable structure is a hard failure.
Detailed completeness failures in integrity diagnostics also fail safely.
Live evidence and diagnostic logs remain under the existing retention policy.

Warnings exit 0, allow the next clip/program phase, and never request an automatic
re-record. Hard failures exit nonzero and preserve existing fences. Session aggregation
is FAILED if any hard clip/session failure exists, else warning if any warning clip,
else CLEAN (an empty/cancelled session creates no invented recording).

Playback already accepts committed clean and warning recordings, propagates integrity,
and rejects historical failed inputs except explicit evidence override. No reader
reinterpretation or runtime/program/TransitionEngine redesign is introduced.

Validation is software regression and synthetic container publication. No hardware or
soak is required by this policy pass. Long acceptance remains a later release gate.
