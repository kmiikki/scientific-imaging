"""Exact session-time arithmetic and common validation."""
from decimal import Decimal, InvalidOperation, ROUND_FLOOR
import math


class ConfigError(ValueError):
    pass


def seconds(value, *, zero=True):
    if isinstance(value, bool):
        raise ConfigError("Time must be a finite number, not a boolean")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ConfigError(f"Invalid time: {value!r}") from None
    if not result.is_finite() or result < 0 or (not zero and result == 0):
        raise ConfigError("Time must be finite and " + ("non-negative" if zero else "positive"))
    return result


def number(value, name, minimum=0, maximum=None, positive=False, integer=False):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ConfigError(f"{name} must be a finite number")
    if value < minimum or (positive and value == 0) or (maximum is not None and value > maximum):
        raise ConfigError(f"{name} is outside its allowed range")
    if integer and type(value) is not int:
        raise ConfigError(f"{name} must be an integer")
    return value


def next_second(value):
    return seconds(value).to_integral_value(rounding=ROUND_FLOOR) + 1


def human_time(value):
    value = seconds(value)
    days, rest = divmod(value, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, rest = divmod(rest, 60)
    return f"{int(days)} d {int(hours):02d} h {int(minutes):02d} min {rest:g} s"


def nominal_time(value):
    """Concise first-to-last duration, with fractional seconds preserved."""
    result=human_time(seconds(value).normalize())
    return result[4:] if result.startswith('0 d ') else result


def compact_number(value):
    """Presentation only: trim float artifacts by at most one representable step.

    Keep the original spelling if 16 significant digits would lose more than
    one ULP. Callers must still parse/validate the original value, not this text.
    """
    if isinstance(value,float) and math.isfinite(value):
        text=format(value,'.16g')
        if abs(float(text)-value)<=math.ulp(value):return text
    return str(value)

