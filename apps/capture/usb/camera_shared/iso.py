"""Gain-based ISO scale for analogue multipliers, not USB gain control units."""
import math


def _positive(value):
    if isinstance(value, bool):
        raise ValueError('ISO and analogue gain must be finite and positive')
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError('ISO and analogue gain must be finite and positive') from exc
    if not math.isfinite(number) or number <= 0:
        raise ValueError('ISO and analogue gain must be finite and positive')
    return number


def iso_to_analogue_gain(iso):
    """ISO 100 = analogue gain 1x; excludes digital gain."""
    return _positive(_positive(iso) / 100.0)


def analogue_gain_to_iso(gain):
    """Convert a positive analogue multiplier to the software ISO scale."""
    return _positive(_positive(gain) * 100.0)
