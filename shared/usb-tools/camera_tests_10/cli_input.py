#!/usr/bin/env python3
"""
Small helpers for interactive command-line input.

The functions in this module handle prompting, defaults, basic type
conversion, and validation of individual values. Application-specific
validation belongs in the calling program.
"""

from __future__ import annotations

import math
from collections.abc import Sequence


__all__ = [
    "input_text",
    "input_int",
    "input_float",
    "input_yes_no",
    "input_choice",
]


def _validate_prompt(prompt: str) -> str:
    if not isinstance(prompt, str):
        raise TypeError("prompt must be a string")

    prompt = prompt.rstrip()
    if not prompt:
        raise ValueError("prompt must not be empty")

    return prompt


def input_text(
    prompt: str,
    *,
    default: str | None = None,
    allow_empty: bool = False,
) -> str:
    """Read a text value from stdin.

    If ``default`` is supplied, an empty input returns the default.  With no
    default, empty input is accepted only when ``allow_empty=True``.
    """

    prompt = _validate_prompt(prompt)

    if default is not None:
        if not isinstance(default, str):
            raise TypeError("default must be a string or None")
        if not default and not allow_empty:
            raise ValueError("default must not be empty when allow_empty=False")

    if not isinstance(allow_empty, bool):
        raise TypeError("allow_empty must be bool")

    prompt_text = f"{prompt}: " if default is None else f"{prompt} ({default}): "

    while True:
        text = input(prompt_text).strip()
        if text:
            return text
        if default is not None:
            return default
        if allow_empty:
            return ""
        print("A value is required.")


def _format_number(value: int | float) -> str:
    """Format a prompt number without binary-float display noise."""

    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    number = float(value)
    # 12 significant digits is plenty for human-entered camera controls while
    # removing artifacts such as 15.600000000000001.
    return format(number, ".12g")


def _format_numeric_prompt(
    prompt: str,
    *,
    default: int | float | None,
    min_value: int | float | None,
    max_value: int | float | None,
    display_decimals: int | None = None,
) -> str:
    parts = [prompt]

    if min_value is not None and max_value is not None:
        parts.append(f"[{_format_number(min_value)}...{_format_number(max_value)}]")
    elif min_value is not None:
        parts.append(f"[>= {_format_number(min_value)}]")
    elif max_value is not None:
        parts.append(f"[<= {_format_number(max_value)}]")

    if default is not None:
        if display_decimals is None or isinstance(default, int):
            default_text = _format_number(default)
        else:
            default_text = f"{float(default):.{display_decimals}f}"
        parts.append(f"({default_text})")

    return " ".join(parts) + ": "


def _range_error(
    *,
    min_value: int | float | None,
    max_value: int | float | None,
) -> str:
    if min_value is not None and max_value is not None:
        return f"Value must be in range {min_value}...{max_value}."
    if min_value is not None:
        return f"Value must be at least {min_value}."
    if max_value is not None:
        return f"Value must be at most {max_value}."
    raise ValueError("range error requested without range limits")


def _check_in_range(
    value: int | float,
    *,
    min_value: int | float | None,
    max_value: int | float | None,
) -> bool:
    if min_value is not None and value < min_value:
        return False
    if max_value is not None and value > max_value:
        return False
    return True


def _validate_int_parameters(
    *,
    default: int | None,
    min_value: int | None,
    max_value: int | None,
) -> None:
    for name, value in (
        ("default", default),
        ("min_value", min_value),
        ("max_value", max_value),
    ):
        if value is not None and (not isinstance(value, int) or isinstance(value, bool)):
            raise TypeError(f"{name} must be an integer or None")

    if min_value is not None and max_value is not None and min_value > max_value:
        raise ValueError("min_value must not be greater than max_value")

    if default is not None and not _check_in_range(
        default,
        min_value=min_value,
        max_value=max_value,
    ):
        raise ValueError("default must be within the allowed range")


def _validate_float_parameters(
    *,
    default: int | float | None,
    min_value: int | float | None,
    max_value: int | float | None,
) -> None:
    for name, value in (
        ("default", default),
        ("min_value", min_value),
        ("max_value", max_value),
    ):
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError(f"{name} must be a number or None")
        if not math.isfinite(float(value)):
            raise ValueError(f"{name} must be finite")

    if min_value is not None and max_value is not None and min_value > max_value:
        raise ValueError("min_value must not be greater than max_value")

    if default is not None and not _check_in_range(
        default,
        min_value=min_value,
        max_value=max_value,
    ):
        raise ValueError("default must be within the allowed range")


def input_int(
    prompt: str,
    *,
    default: int | None = None,
    min_value: int | None = None,
    max_value: int | None = None,
) -> int:
    """
    Read an integer from stdin.

    The allowed range is inclusive. If default is not None, an empty input
    returns the default value. Otherwise an empty input is rejected.
    """

    prompt = _validate_prompt(prompt)
    _validate_int_parameters(
        default=default,
        min_value=min_value,
        max_value=max_value,
    )

    prompt_text = _format_numeric_prompt(
        prompt,
        default=default,
        min_value=min_value,
        max_value=max_value,
    )

    while True:
        text = input(prompt_text).strip()

        if not text:
            if default is not None:
                return default
            print("A value is required.")
            continue

        try:
            value = int(text)
        except ValueError:
            print("Invalid integer.")
            continue

        if not _check_in_range(
            value,
            min_value=min_value,
            max_value=max_value,
        ):
            print(_range_error(min_value=min_value, max_value=max_value))
            continue

        return value


def input_float(
    prompt: str,
    *,
    default: int | float | None = None,
    min_value: int | float | None = None,
    max_value: int | float | None = None,
    max_decimals: int | None = None,
    display_decimals: int | None = None,
) -> float:
    """Read a finite floating-point number from stdin.

    Both decimal point and decimal comma are accepted. Spaces inside the
    numeric token are ignored, so SI-style grouped input such as ``1,000 000``
    is accepted. ``max_decimals`` limits the number of digits after the decimal
    separator in user input; ``display_decimals`` affects only the displayed
    default and never rounds the returned/stored value.
    """

    prompt = _validate_prompt(prompt)
    _validate_float_parameters(
        default=default,
        min_value=min_value,
        max_value=max_value,
    )
    for name, value in (("max_decimals", max_decimals), ("display_decimals", display_decimals)):
        if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value < 0):
            raise ValueError(f"{name} must be a non-negative integer or None")

    prompt_text = _format_numeric_prompt(
        prompt,
        default=default,
        min_value=min_value,
        max_value=max_value,
        display_decimals=display_decimals,
    )

    while True:
        text = input(prompt_text).strip()

        if not text:
            if default is not None:
                return float(default)
            print("A value is required.")
            continue

        normalized = text.replace(" ", "").replace(",", ".")
        if normalized.count(".") > 1:
            print("Invalid number.")
            continue

        if max_decimals is not None and "." in normalized:
            fractional = normalized.split(".", 1)[1]
            # Scientific notation is intentionally not accepted when a decimal
            # digit limit is requested; gain entry should stay human-readable.
            if "e" in fractional.lower() or len(fractional) > max_decimals:
                print(f"Use at most {max_decimals} decimal places.")
                continue

        try:
            value = float(normalized)
        except ValueError:
            print("Invalid number.")
            continue

        if not math.isfinite(value):
            print("Number must be finite.")
            continue

        if not _check_in_range(
            value,
            min_value=min_value,
            max_value=max_value,
        ):
            print(_range_error(min_value=min_value, max_value=max_value))
            continue

        return value


def input_yes_no(
    prompt: str,
    *,
    default: bool | None = None,
) -> bool:
    """
    Read a yes/no answer from stdin and return bool.

    Accepted answers are y/yes and n/no, case-insensitively.
    """

    prompt = _validate_prompt(prompt)

    if default is not None and not isinstance(default, bool):
        raise TypeError("default must be bool or None")

    if default is True:
        prompt_text = f"{prompt} [Y/n]: "
    elif default is False:
        prompt_text = f"{prompt} [y/N]: "
    else:
        prompt_text = f"{prompt} [y/n]: "

    while True:
        text = input(prompt_text).strip().casefold()

        if not text:
            if default is not None:
                return default
            print("A value is required.")
            continue

        if text in ("y", "yes"):
            return True

        if text in ("n", "no"):
            return False

        print("Please enter yes or no.")


def input_choice(
    prompt: str,
    choices: Sequence[str],
    *,
    default: str | None = None,
    case_sensitive: bool = False,
) -> str:
    """
    Read one value from a fixed sequence of string choices.

    With case_sensitive=False, matching is case-insensitive but the canonical
    value from choices is returned.
    """

    prompt = _validate_prompt(prompt)

    if isinstance(choices, (str, bytes)) or not isinstance(choices, Sequence):
        raise TypeError("choices must be a sequence of strings")

    choices = tuple(choices)
    if not choices:
        raise ValueError("choices must not be empty")

    if any(not isinstance(choice, str) or not choice for choice in choices):
        raise ValueError("choices must contain non-empty strings")

    if not isinstance(case_sensitive, bool):
        raise TypeError("case_sensitive must be bool")

    def key(value: str) -> str:
        return value if case_sensitive else value.casefold()

    lookup: dict[str, str] = {}
    for choice in choices:
        choice_key = key(choice)
        if choice_key in lookup:
            raise ValueError("choices contain duplicate or ambiguous values")
        lookup[choice_key] = choice

    canonical_default: str | None = None
    if default is not None:
        if not isinstance(default, str):
            raise TypeError("default must be a string or None")

        default_key = key(default)
        if default_key not in lookup:
            raise ValueError("default must be one of choices")

        canonical_default = lookup[default_key]

    choice_text = "/".join(choices)
    if canonical_default is None:
        prompt_text = f"{prompt} [{choice_text}]: "
    else:
        prompt_text = f"{prompt} [{choice_text}] ({canonical_default}): "

    while True:
        text = input(prompt_text).strip()

        if not text:
            if canonical_default is not None:
                return canonical_default
            print("A value is required.")
            continue

        selected = lookup.get(key(text))
        if selected is not None:
            return selected

        print("Please choose one of: " + ", ".join(choices) + ".")
