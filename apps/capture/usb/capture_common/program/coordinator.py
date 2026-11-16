"""Single-owner pure coordinator: decisions and receipts, never capture effects.

Use compiled Phase 1 plans. The caller pumps this object; it creates no workers,
performs no I/O and never polls or sleeps internally. Clock returns integer ns.
"""
from collections import deque
from fractions import Fraction
from collections.abc import Mapping
from .model import CompiledProgram, canonical_bytes, MAX_METADATA_BYTES, MAX_ID_LENGTH
from .runtime_model import (State, CoordinatorError, TriggerOccurrence, ApplyRequest,
                            ApplyReceipt, InputDecision, Provenance, Snapshot)

NS = 1_000_000_000
TERMINAL = frozenset((State.STOPPED, State.COMPLETED, State.FAILED))


def _identifier(value):
    return type(value) is str and bool(value.strip()) and len(value) <= MAX_ID_LENGTH


def _ns(value):
    return type(value) is int and value >= 0


def _payload(value):
    try:
        return isinstance(value, Mapping) and len(canonical_bytes(value)) <= MAX_METADATA_BYTES
    except (TypeError, ValueError, RecursionError):
        return False


class Coordinator:
    """Explicit load/start/advance/receipt API with caller-supplied clock and IDs.

    Restart/recovery requires a fresh Coordinator and fresh execution ID; terminal
    instances cannot restart. The app must own serialization and effect cleanup.
    """
    def __init__(self, plan=None, *, clock, id_factory, apply_timeout_ns=None,
                 occurrence_limit=256, provenance_limit=512):
        if not callable(clock) or not callable(id_factory):
            raise CoordinatorError('clock and id_factory must be callable')
        if type(occurrence_limit) is not int or not 1 <= occurrence_limit <= 256:
            raise CoordinatorError('occurrence_limit must be 1..256')
        if type(provenance_limit) is not int or not 1 <= provenance_limit <= 4096:
            raise CoordinatorError('provenance_limit must be 1..4096')
        if apply_timeout_ns is not None and (not _ns(apply_timeout_ns) or apply_timeout_ns == 0):
            raise CoordinatorError('apply_timeout_ns must be a positive integer or None')
        self._clock, self._id_factory = clock, id_factory
        self._timeout = apply_timeout_ns
        self._limit = occurrence_limit
        self._history = deque(maxlen=provenance_limit)
        self._history_evicted = self._serial = 0
        self._last_ns = None
        self._plan = None
        self._phases = {}
        self._triggers = {}
        self._state = State.UNLOADED
        self._execution_id = None
        self._generation = 0
        self._phase = None
        self._program_start = None
        self._trigger_floor_ns = None
        self._phase_start_s = None
        self._phase_end_s = None
        self._pause_ns = None
        self._paused_ns = 0
        self._frozen_s = None
        self._active = None
        self._operation_serial = 0
        self._queue = []
        self._seen = set()
        self._event_cursor = 0
        self._stop_reason = self._failure_reason = self._completion_reason = None
        self._cleanup_pending = False
        if plan is not None:
            self.load(plan)

    def _now(self):
        now = self._clock()
        if not _ns(now) or (self._last_ns is not None and now < self._last_ns):
            raise CoordinatorError('clock must return nondecreasing integer monotonic ns')
        self._last_ns = now
        return now

    def _program_s(self, now):
        if self._frozen_s is not None:
            return self._frozen_s
        if self._program_start is None:
            return Fraction(0)
        end = self._pause_ns if self._pause_ns is not None else now
        return Fraction(end - self._program_start - self._paused_ns, NS)

    def _phase_s(self, now):
        if self._phase_start_s is None:
            return None
        end = self._phase_end_s if self._phase_end_s is not None else self._program_s(now)
        return end - self._phase_start_s

    def _log(self, kind, now, **details):
        self._serial += 1
        if len(self._history) == self._history.maxlen:
            self._history_evicted += 1
        self._history.append(Provenance(self._serial, kind, now, self._program_s(now),
            self._phase_s(now), self._phase.id if self._phase else None,
            self._generation, details))

    def _require(self, *states):
        if self._state not in states:
            raise CoordinatorError(f'operation invalid in {self._state.value}')

    def load(self, plan):
        self._require(State.UNLOADED, State.LOADED)
        if not isinstance(plan, CompiledProgram):
            raise CoordinatorError('load requires a compiled Phase 1 plan')
        now = self._now()
        self._plan = plan
        self._phases = {p.id: p for p in plan.phases}
        self._triggers = {t.id: t for t in plan.triggers}
        self._state = State.LOADED
        self._log('loaded', now, program_id=plan.id, normalized_sha256=plan.normalized_sha256)

    def start(self):
        self._require(State.LOADED)
        identity = self._id_factory()
        if not _identifier(identity):
            raise CoordinatorError('id_factory must return a bounded nonempty execution ID')
        now = self._now()
        self._execution_id = identity
        self._program_start = now  # Design section 8: start accepted after app preflight.
        self._state = State.TRANSITIONING
        return self._enter(self._plan.entry_phase, now, reason='initial_entry')

    def _request(self, intent, now, *, target=None, settings=None, reason,
                 transition_id=None, eligible=None, events=(), trigger=None):
        if self._active is not None:
            raise CoordinatorError('application operation already in flight')
        self._operation_serial += 1
        phase = self._phases[target] if target is not None else None
        origins = tuple(o for e in events for o in e.origins)
        request = ApplyRequest(f'op:{self._operation_serial}', self._execution_id,
            self._generation, intent, self._phase.id if self._phase else None,
            target, phase.capture if phase else (self._phase.capture if intent == 'settings' else False),
            phase.entry_settings if phase else (settings or {}), reason, transition_id,
            now, self._program_s(now), self._phase_s(now), eligible,
            tuple(e.after_s for e in events), tuple(e.id for e in events), origins, trigger,
            {'program_id': self._plan.id, 'source_sha256': self._plan.source_sha256,
             'normalized_sha256': self._plan.normalized_sha256,
             'profile': self._plan.profile, 'profile_version': self._plan.profile_version})
        self._active = request
        self._log('apply_requested', now, request=request,
                  lateness_s=None if eligible is None else self._program_s(now)-eligible)
        return request

    def _enter(self, target, now, *, reason, transition_id=None, eligible=None, trigger=None):
        # Skip only BEFORE an apply request. Never assume the app's future latency.
        count = 0
        while target is not None:
            phase = self._phases[target]
            due = [t for t in phase.transitions if 'at_program_s' in t.when
                   and t.when['at_program_s'] <= self._program_s(now)]
            if not due:
                break
            edge = min(due, key=lambda t: (t.when['at_program_s'], t.priority))
            self._log('phase_skipped_deadline_expired', now, skipped_phase_id=target,
                      transition_id=edge.id, scheduled_program_s=edge.when['at_program_s'])
            target, transition_id, eligible = edge.to, edge.id, edge.when['at_program_s']
            count += 1
            if count > len(self._phases):
                raise CoordinatorError('compiled DAG skip bound exceeded')
        return self._request('complete' if target is None else 'enter', now, target=target,
            reason=reason, transition_id=transition_id, eligible=eligible, trigger=trigger)

    def _retire(self, now, reason, selected=None):
        if self._phase:
            for event in self._phase.events[self._event_cursor:]:
                self._log('event_cancelled', now, reason=reason, event_id=event.id,
                          event_origins=event.origins, scheduled_phase_s=event.after_s)
            self._event_cursor = len(self._phase.events)
        for _, _, occurrence in self._queue:
            self._log('trigger_selected' if occurrence is selected else 'trigger_superseded',
                      now, reason=reason, occurrence=occurrence)
        self._queue.clear()
        self._seen.clear()

    def _eligible(self, now):
        if self._phase is None:
            return []
        current = self._program_s(now)
        candidates = []
        for edge in self._phase.transitions:
            if 'after_s' in edge.when:
                deadline = self._phase_start_s + edge.when['after_s']
                if deadline <= current:
                    candidates.append((deadline, edge.priority, -1, edge, None))
            elif 'at_program_s' in edge.when:
                deadline = edge.when['at_program_s']
                if deadline <= current:
                    candidates.append((deadline, edge.priority, -1, edge, None))
            else:
                for received_s, serial, occurrence in self._queue:
                    if occurrence.trigger_id == edge.when['trigger']:
                        candidates.append((received_s, edge.priority, serial, edge, occurrence))
        return candidates

    def advance(self):
        now = self._now()
        if self._state in TERMINAL or self._state in (State.UNLOADED, State.LOADED, State.PAUSED):
            return None
        if self._active:
            if self._timeout is not None and now-self._active.requested_monotonic_ns >= self._timeout:
                self._fail(now, 'apply_timeout')
            return None
        if self._state == State.STOPPING:
            return self._request('stop', now, reason=self._stop_reason)
        if self._state != State.ACTIVE:
            return None
        eligible = self._eligible(now)
        if eligible:
            selected = min(eligible, key=lambda item: item[:3])
            deadline, _, _, edge, occurrence = selected
            for competitor in eligible:
                if competitor is not selected:
                    self._log('transition_superseded', now, transition_id=competitor[3].id,
                              trigger=competitor[4], scheduled_program_s=competitor[0],
                              reason='another_edge_selected')
            self._log('transition_selected', now, transition_id=edge.id,
                      scheduled_program_s=deadline, trigger=occurrence,
                      lateness_s=self._program_s(now)-deadline)
            self._retire(now, 'superseded_by_exit', occurrence)
            self._phase_end_s = self._program_s(now)
            self._state = State.TRANSITIONING
            return self._enter(edge.to, now, reason='phase_transition',
                               transition_id=edge.id, eligible=deadline, trigger=occurrence)
        events = []
        phase_s = self._phase_s(now)
        while self._event_cursor < len(self._phase.events):
            event = self._phase.events[self._event_cursor]
            if event.after_s > phase_s:
                break
            events.append(event)
            self._event_cursor += 1
        if events:
            patch = {}
            for event in events:
                patch.update(event.set)
                self._log('event_submitted', now, event_id=event.id, event_origins=event.origins,
                          scheduled_phase_s=event.after_s, lateness_s=phase_s-event.after_s)
            return self._request('settings', now, settings=patch, reason='phase_events',
                                 eligible=self._phase_start_s+events[-1].after_s, events=tuple(events))
        return None

    def submit_trigger(self, occurrence):
        now = self._now()
        reason = None
        if not isinstance(occurrence, TriggerOccurrence):
            reason = 'malformed_occurrence'
        elif self._state != State.ACTIVE:
            reason = 'state_rejects_trigger'
        elif not all(_identifier(v) for v in (occurrence.occurrence_id, occurrence.execution_id,
                                              occurrence.trigger_id, occurrence.phase_id)):
            reason = 'malformed_identity'
        elif occurrence.execution_id != self._execution_id:
            reason = 'wrong_execution'
        elif type(occurrence.phase_generation) is not int or occurrence.phase_generation != self._generation:
            reason = 'stale_generation'
        elif occurrence.phase_id != self._phase.id:
            reason = 'wrong_phase'
        elif occurrence.trigger_id not in self._triggers:
            reason = 'unknown_trigger'
        elif occurrence.source != self._triggers[occurrence.trigger_id].source:
            reason = 'wrong_source'
        elif not any(t.when.get('trigger') == occurrence.trigger_id for t in self._phase.transitions):
            reason = 'unmatched_trigger'
        elif (not _ns(occurrence.received_monotonic_ns) or occurrence.received_monotonic_ns > now
              or occurrence.received_monotonic_ns < self._trigger_floor_ns
              or (occurrence.observed_monotonic_ns is not None and
                  (not _ns(occurrence.observed_monotonic_ns) or occurrence.observed_monotonic_ns > now))):
            reason = 'malformed_timestamp'
        elif not _payload(occurrence.source_detail):
            reason = 'malformed_source_detail'
        elif occurrence.occurrence_id in self._seen:
            reason = 'duplicate_occurrence'
        elif len(self._queue) >= self._limit or len(self._seen) >= self._limit:
            reason = 'occurrence_capacity'
        if reason:
            # Do not retain malformed/unbounded caller data in bounded provenance.
            self._log('trigger_rejected', now, reason=reason,
                      occurrence_id=getattr(occurrence, 'occurrence_id', None)
                      if _identifier(getattr(occurrence, 'occurrence_id', None)) else None)
            return InputDecision(False, reason)
        # Actual coordinator receipt controls eligibility. Producer time is evidence only.
        self._serial += 1
        self._queue.append((self._program_s(now), self._serial, occurrence))
        self._seen.add(occurrence.occurrence_id)
        self._log('trigger_accepted', now, occurrence=occurrence, received_program_s=self._program_s(now))
        return InputDecision(True, 'accepted')

    def submit_receipt(self, receipt):
        now = self._now()
        active = self._active
        if (not isinstance(receipt, ApplyReceipt) or active is None or
            receipt.operation_id != active.operation_id or receipt.execution_id != self._execution_id or
            type(receipt.phase_generation) is not int or receipt.phase_generation != active.phase_generation or
            type(receipt.success) is not bool or not _ns(receipt.completed_monotonic_ns) or
            not active.requested_monotonic_ns <= receipt.completed_monotonic_ns <= now or
            not _payload(receipt.provenance) or not isinstance(receipt.warnings, tuple) or len(receipt.warnings) > 64 or
            any(type(w) is not str or len(w) > 1024 for w in receipt.warnings) or
            (receipt.error is not None and (type(receipt.error) is not str or len(receipt.error) > 4096))):
            self._log('receipt_rejected', now, reason='invalid_or_stale_receipt')
            return InputDecision(False, 'invalid_or_stale_receipt')
        if self._state != State.FAILED and self._timeout is not None and now-active.requested_monotonic_ns >= self._timeout:
            self._fail(now, 'apply_timeout')
        self._active = None
        self._log('apply_receipt', now, receipt=receipt, request=active,
                  apply_latency_ns=receipt.completed_monotonic_ns-active.requested_monotonic_ns,
                  acknowledgement_delay_ns=now-receipt.completed_monotonic_ns)
        if self._state == State.FAILED:
            # Valid late receipt releases operation bookkeeping, never lifts failure fence.
            return InputDecision(True, 'receipt_after_failure_cleanup_required')
        if not receipt.success:
            self._fail(now, receipt.error or 'application_apply_failed')
            return InputDecision(True, 'apply_failed')
        if self._state == State.STOPPING and active.intent != 'stop':
            self._log('target_entry_fenced_by_stop', now, target_phase_id=active.target_phase_id)
            return self._request('stop', now, reason=self._stop_reason)
        if active.intent == 'stop':
            self._state = State.STOPPED
            self._cleanup_pending = False
        elif active.intent == 'complete':
            self._frozen_s = self._program_s(now)
            self._state = State.COMPLETED
            self._completion_reason = active.transition_id or active.reason
            self._cleanup_pending = False
        elif active.intent == 'enter':
            self._phase = self._phases[active.target_phase_id]
            self._generation += 1
            self._phase_start_s = self._program_s(now)
            self._trigger_floor_ns = now
            self._phase_end_s = None
            self._event_cursor = 0
            self._state = State.ACTIVE
            self._log('phase_entered', now, operation_id=active.operation_id,
                      entry_origins=self._phase.entry_origins)
        # settings success remains ACTIVE; clocks never paused by apply.
        return InputDecision(True, 'acknowledged')

    def pause(self):
        self._require(State.ACTIVE)
        if self._active:
            raise CoordinatorError('busy: application apply in flight')
        now = self._now()
        self._pause_ns = now
        self._state = State.PAUSED
        for _, _, occurrence in self._queue:
            self._log('trigger_superseded', now, reason='program_pause', occurrence=occurrence)
        self._queue.clear()
        # Keep current-generation dedup IDs: paused input cannot be replayed on resume.
        self._log('paused', now)

    def resume(self):
        self._require(State.PAUSED)
        now = self._now()
        self._paused_ns += now-self._pause_ns
        self._pause_ns = None
        self._state = State.ACTIVE
        self._trigger_floor_ns = now
        self._log('resumed', now)

    def stop(self, reason='operator_stop'):
        self._require(State.LOADED, State.ACTIVE, State.PAUSED, State.TRANSITIONING)
        if not _identifier(reason):
            raise CoordinatorError('stop reason must be bounded nonempty string')
        now = self._now()
        # A loaded plan has no execution yet, but cleanup still uses explicit receipt.
        if self._execution_id is None:
            identity = self._id_factory()
            if not _identifier(identity):
                raise CoordinatorError('invalid execution ID')
            self._execution_id = identity
        self._frozen_s = self._program_s(now)
        self._stop_reason = reason
        self._cleanup_pending = True
        self._state = State.STOPPING
        self._retire(now, 'operator_stop')
        self._log('stop_fence', now, reason=reason, pending_operation=self._active)
        if self._active:
            return None
        return self._request('stop', now, reason=reason)

    def _fail(self, now, reason):
        self._frozen_s = self._program_s(now)
        self._failure_reason = reason
        self._cleanup_pending = True
        self._state = State.FAILED
        self._retire(now, 'application_failure')
        self._log('failure_fence', now, reason=reason, pending_operation=self._active)

    def fail_application(self, reason):
        self._require(State.ACTIVE, State.PAUSED, State.TRANSITIONING, State.STOPPING)
        if type(reason) is not str or not reason.strip() or len(reason) > 4096:
            raise CoordinatorError('failure reason must be bounded nonempty string')
        self._fail(self._now(), reason)

    def snapshot(self):
        now = self._now()
        phase_s = self._phase_s(now)
        remaining = self._phase.events[self._event_cursor:] if self._phase else ()
        return Snapshot(self._state, self._plan.id if self._plan else None,
            self._plan.source_sha256 if self._plan else None,
            self._plan.normalized_sha256 if self._plan else None, self._execution_id,
            self._phase.id if self._phase else None, self._generation,
            bool(self._phase and self._phase.capture and self._state not in TERMINAL),
            bool(self._state == State.ACTIVE and self._phase and not self._phase.capture),
            self._program_s(now), phase_s, self._active, len(self._queue), len(self._seen),
            len(remaining), sum(e.after_s <= phase_s for e in remaining) if phase_s is not None else 0,
            self._stop_reason, self._failure_reason, self._completion_reason,
            self._cleanup_pending, tuple(self._history), self._history_evicted)
