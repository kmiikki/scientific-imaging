"""Immutable application-neutral coordinator messages. All times are monotonic ns."""
from dataclasses import dataclass, field
from enum import Enum
from fractions import Fraction
from collections.abc import Mapping
from .model import Frozen


class State(str, Enum):
    UNLOADED = 'UNLOADED'
    LOADED = 'LOADED'
    TRANSITIONING = 'TRANSITIONING'
    ACTIVE = 'ACTIVE'
    PAUSED = 'PAUSED'
    STOPPING = 'STOPPING'
    STOPPED = 'STOPPED'
    COMPLETED = 'COMPLETED'
    FAILED = 'FAILED'


class CoordinatorError(ValueError):
    """Invalid local API use, without an implicit application effect."""


@dataclass(frozen=True)
class TriggerOccurrence(Frozen):
    occurrence_id: str
    execution_id: str
    phase_generation: int
    trigger_id: str
    source: str
    received_monotonic_ns: int
    phase_id: str
    observed_monotonic_ns: int | None = None
    source_detail: Mapping = field(default_factory=dict)


@dataclass(frozen=True)
class ApplyRequest(Frozen):
    operation_id: str
    execution_id: str
    phase_generation: int
    intent: str  # enter, settings, complete, stop
    source_phase_id: str | None
    target_phase_id: str | None
    target_capture: bool
    settings: Mapping
    reason: str
    transition_id: str | None
    requested_monotonic_ns: int
    requested_program_s: Fraction
    requested_phase_s: Fraction | None
    eligible_program_s: Fraction | None
    scheduled_phase_s: tuple
    event_ids: tuple
    event_origins: tuple
    trigger: TriggerOccurrence | None
    provenance: Mapping


@dataclass(frozen=True)
class ApplyReceipt(Frozen):
    operation_id: str
    execution_id: str
    phase_generation: int
    success: bool
    completed_monotonic_ns: int
    error: str | None = None
    warnings: tuple = ()
    provenance: Mapping = field(default_factory=dict)


@dataclass(frozen=True)
class InputDecision(Frozen):
    accepted: bool
    reason: str


@dataclass(frozen=True)
class Provenance(Frozen):
    serial: int
    kind: str
    monotonic_ns: int
    program_s: Fraction
    phase_s: Fraction | None
    phase_id: str | None
    phase_generation: int
    details: Mapping


@dataclass(frozen=True)
class Snapshot(Frozen):
    state: State
    program_id: str | None
    source_sha256: str | None
    normalized_sha256: str | None
    execution_id: str | None
    phase_id: str | None
    phase_generation: int
    capture: bool
    waiting: bool
    program_elapsed_s: Fraction
    phase_elapsed_s: Fraction | None
    active_operation: ApplyRequest | None
    pending_occurrences: int
    dedup_count: int
    unsubmitted_events: int
    due_events: int
    stop_reason: str | None
    failure_reason: str | None
    completion_reason: str | None
    cleanup_pending: bool
    provenance: tuple
    provenance_evicted: int
