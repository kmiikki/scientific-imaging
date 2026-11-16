"""Immutable plan entities. No clocks, workers, capture or runtime state."""
from dataclasses import dataclass, fields
from fractions import Fraction
from collections.abc import Mapping
from types import MappingProxyType
import json

MAX_FILE_BYTES = 1024 * 1024
MAX_PHASES = 256
MAX_EDGES = 1024
MAX_TRIGGERS = 64
MAX_EVENTS = 4096
MAX_ID_LENGTH = 128
MAX_METADATA_BYTES = 16384
MAX_DEPTH = 32
FORBIDDEN_FIELDS = frozenset(('capture', 'stop', 'resume', 'trigger', 'next',
    'next_phase', 'next phase', 'capture_domain', 'profile'))


def freeze(value):
    if isinstance(value, Mapping):
        return MappingProxyType({k: freeze(v) for k, v in value.items()})
    if isinstance(value, (tuple, list)):
        return tuple(freeze(v) for v in value)
    return value


class Frozen:
    def __post_init__(self):
        for f in fields(self):
            object.__setattr__(self, f.name, freeze(getattr(self, f.name)))


@dataclass(frozen=True)
class Transition(Frozen):
    id: str
    to: str | None
    priority: int
    when: Mapping
    metadata: Mapping


@dataclass(frozen=True)
class TriggerDefinition(Frozen):
    id: str
    source: str
    parameters: Mapping
    metadata: Mapping


@dataclass(frozen=True)
class TimedEvent(Frozen):
    id: str
    after_s: Fraction
    set: Mapping
    metadata: Mapping


@dataclass(frozen=True)
class Ramp(Frozen):
    id: str
    type: str
    parameter: str
    start_s: Fraction
    arguments: Mapping
    metadata: Mapping


@dataclass(frozen=True)
class Phase(Frozen):
    id: str
    capture: bool
    transitions: tuple
    name: str | None
    metadata: Mapping
    settings: Mapping
    events: tuple
    ramps: tuple


@dataclass(frozen=True)
class Program(Frozen):
    format: str
    version: int
    id: str
    capture_domain: str
    profile: str
    entry_phase: str
    phases: tuple
    name: str | None
    metadata: Mapping
    defaults: Mapping
    triggers: tuple
    source_bytes: bytes


@dataclass(frozen=True)
class EventOrigin(Frozen):
    kind: str
    id: str
    index: int | None
    metadata: Mapping


@dataclass(frozen=True)
class CompiledEvent(Frozen):
    id: str
    after_s: Fraction
    set: Mapping
    origins: tuple


@dataclass(frozen=True)
class CompiledPhase(Frozen):
    id: str
    capture: bool
    name: str | None
    metadata: Mapping
    entry_settings: Mapping
    transitions: tuple
    events: tuple
    entry_origins: tuple


@dataclass(frozen=True)
class CompiledProgram(Frozen):
    id: str
    capture_domain: str
    profile: str
    profile_version: int
    entry_phase: str
    phases: tuple
    triggers: tuple
    source_sha256: str
    normalized_sha256: str
    normalized_bytes: bytes


def canonical_value(value):
    """Type-tagged encoding avoids ambiguity with user metadata and exact ratios."""
    if isinstance(value, Fraction):
        return ['number', str(value.numerator), str(value.denominator)]
    if isinstance(value, Mapping):
        return ['object', [[k, canonical_value(v)] for k, v in sorted(value.items())]]
    if isinstance(value, (tuple, list)):
        return ['array', [canonical_value(v) for v in value]]
    if hasattr(value, '__dataclass_fields__'):
        return canonical_value({f.name: getattr(value, f.name) for f in fields(value)})
    if value is None or type(value) in (str, bool, int):
        return [type(value).__name__, value]
    raise TypeError(f'unsupported canonical value: {type(value).__name__}')


def canonical_bytes(value):
    return json.dumps(canonical_value(value), ensure_ascii=True,
                      separators=(',', ':'), allow_nan=False).encode('utf-8')
