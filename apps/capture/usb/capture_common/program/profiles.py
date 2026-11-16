"""Pure application-supplied validation protocol. No built-in camera profiles."""
from collections.abc import Mapping
from typing import Protocol
from .model import TriggerDefinition


class CaptureProfile(Protocol):
    id: str
    version: int
    capture_domain: str
    supported_fields: frozenset[str]

    def normalize_settings(self, settings: Mapping, *, path: str) -> Mapping:
        """Validate supplied fields without requiring complete capture state."""

    def normalize_patch(self, patch: Mapping, *, path: str) -> Mapping:
        """Validate an event's supplied fields; do not fill unspecified fields."""

    def validate_state(self, settings: Mapping, *, capture: bool, path: str) -> None:
        """Validate resolved entry and cumulative phase-local state."""

    def validate_ramp(self, parameter: str, *, path: str) -> None:
        """Reject parameters not eligible for finite scalar ramping."""

    def normalize_trigger(self, trigger: TriggerDefinition, *, path: str) -> Mapping:
        """Validate source capability and typed parameters; return parameters."""
