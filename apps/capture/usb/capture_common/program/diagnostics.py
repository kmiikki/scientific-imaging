"""Structured, deterministic validation failures; no application logging."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Diagnostic:
    code: str
    path: str
    message: str


class ProgramError(ValueError):
    def __init__(self, code, path, message):
        self.diagnostics = (Diagnostic(code, path, message),)
        super().__init__(f'{code} at {path}: {message}')


def fail(code, path, message):
    raise ProgramError(code, path, message)
