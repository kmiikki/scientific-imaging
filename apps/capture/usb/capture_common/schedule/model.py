from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable
from .semantics import normal_setting_action


BASE_FIELDS = ["time", "action", "value"]
MOTION_FIELDS = ["end", "hold", "return"]

TIMELAPSE_ACTIONS = {"interval", "motion", "stop", "resume"}
VIDEO_ACTIONS = {"fps", "frame_ms", "motion", "stop", "resume"}


COMMON_ACTIONS = {"motion", "stop", "resume"}
TIMELAPSE_ONLY_ACTIONS = {"interval"}
VIDEO_ONLY_ACTIONS = {"fps", "frame_ms"}


@dataclass
class ScheduleConfig:
    kind: str = "timelapse"      # timelapse | video
    time_mode: str = "seconds"   # seconds | clock
    value_mode: str = "interval" # interval | fps | frame_ms

    def validate(self) -> None:
        if self.kind not in {"timelapse", "video"}:
            raise ValueError(f"Unsupported kind: {self.kind}")
        if self.time_mode not in {"seconds", "clock"}:
            raise ValueError(f"Unsupported time_mode: {self.time_mode}")
        if self.kind == "timelapse":
            self.value_mode = "interval"
        elif self.value_mode not in {"fps", "frame_ms"}:
            raise ValueError("Video value_mode must be fps or frame_ms")



def validate_format_against_config(
    rows: list[dict],
    config: ScheduleConfig,
) -> list[str]:
    """Return format-level errors before row-level validation."""
    try:
        detected_kind, detected_value_mode = detect_schedule_format(rows)
    except ValueError as exc:
        return [str(exc)]

    errors: list[str] = []

    if detected_kind is not None and detected_kind != config.kind:
        errors.append(
            f"file contains {detected_kind} parameters but current schedule "
            f"kind is {config.kind}"
        )
        return errors

    if (
        detected_kind == "video"
        and detected_value_mode is not None
        and detected_value_mode != config.value_mode
    ):
        errors.append(
            f"file contains video mode {detected_value_mode} but current "
            f"video value mode is {config.value_mode}"
        )

    return errors


def has_motion(rows: Iterable[dict]) -> bool:
    return any((row.get("action") or "").strip().lower() == "motion" for row in rows)


def active_fields(rows: list[dict]) -> list[str]:
    fields = list(BASE_FIELDS)
    if has_motion(rows):
        fields.extend(MOTION_FIELDS)
    return fields


def normalize_action(action: str) -> str:
    return (action or "").strip().lower()



def detect_schedule_format(rows: list[dict]) -> tuple[str | None, str | None]:
    """Detect schedule kind/value mode from action names.

    Returns (kind, value_mode), or (None, None) for empty/ambiguous rows.
    Raises ValueError for mixed incompatible formats.
    """
    actions = {
        normalize_action(row.get("action", ""))
        for row in rows
        if normalize_action(row.get("action", ""))
    }

    has_interval = "interval" in actions
    has_fps = "fps" in actions
    has_frame_ms = "frame_ms" in actions

    if has_interval and (has_fps or has_frame_ms):
        video_names = [name for name in ("fps", "frame_ms") if name in actions]
        raise ValueError(
            "invalid mixed schedule format: timelapse action 'interval' "
            f"cannot be mixed with video action(s) {', '.join(video_names)}"
        )

    if has_fps and has_frame_ms:
        raise ValueError(
            "invalid mixed video format: 'fps' and 'frame_ms' cannot be "
            "used in the same schedule"
        )

    if has_interval:
        return "timelapse", "interval"
    if has_fps:
        return "video", "fps"
    if has_frame_ms:
        return "video", "frame_ms"

    return None, None


def detect_time_mode(rows: list[dict]) -> str | None:
    """Detect clock vs elapsed-seconds format from existing CSV content.

    Rule:
      - If any Time or motion End value contains ':', the schedule is clock mode.
      - Otherwise, if there are non-empty values, it is seconds mode.
      - Empty schedule -> unknown.

    This intentionally allows compact clock entries such as "2" alongside
    "00:30:00"; once a colon is present anywhere, the whole file is clock mode.
    """
    values: list[str] = []

    for row in rows:
        time_value = str(row.get("time", "")).strip()
        if time_value:
            values.append(time_value)

        if normalize_action(row.get("action", "")) == "motion":
            end_value = str(row.get("end", "")).strip()
            if end_value:
                values.append(end_value)

    if not values:
        return None

    return "clock" if any(":" in value for value in values) else "seconds"


def parse_seconds_time(value: str) -> float:
    v = (value or "").strip()
    if not v:
        raise ValueError("time is empty")
    x = float(v)
    if x < 0:
        raise ValueError("time must be >= 0")
    return x


def parse_clock_time(value: str) -> int:
    v = (value or "").strip()
    if not v:
        raise ValueError("time is empty")

    parts = v.split(":")
    if len(parts) == 1:
        h, m, s = int(parts[0]), 0, 0
    elif len(parts) == 2:
        h, m = map(int, parts)
        s = 0
    elif len(parts) == 3:
        h, m, s = map(int, parts)
    else:
        raise ValueError("clock time must be H, H:M or H:M:S")

    if h < 0 or not (0 <= m <= 59) or not (0 <= s <= 59):
        raise ValueError("invalid clock time")
    return h * 3600 + m * 60 + s


def normalize_clock_time(value: str) -> str:
    total = parse_clock_time(value)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def parse_time(value: str, config: ScheduleConfig) -> float:
    if config.time_mode == "clock":
        return float(parse_clock_time(value))
    return parse_seconds_time(value)


def normalize_time(value: str, config: ScheduleConfig) -> str:
    if config.time_mode == "clock":
        return normalize_clock_time(value)

    x = parse_seconds_time(value)
    if x.is_integer():
        return str(int(x))
    return format(x, ".12g")



def sort_rows_by_time(rows: list[dict], config: ScheduleConfig) -> None:
    """Stable in-place sort by parsed schedule time.

    Equal timestamps keep their existing relative order.
    Rows with temporarily invalid/empty times are placed at the end.
    """
    decorated = []
    for index, row in enumerate(rows):
        try:
            parsed = parse_time(row.get("time", ""), config)
            key = (0, parsed, index)
        except Exception:
            key = (1, 0.0, index)
        decorated.append((key, row))

    decorated.sort(key=lambda item: item[0])
    rows[:] = [row for _, row in decorated]


def _positive_number(value: str, field: str, allow_zero: bool = False) -> float:
    if value is None or str(value).strip() == "":
        raise ValueError(f"{field} is empty")
    x = float(value)
    if allow_zero:
        if x < 0:
            raise ValueError(f"{field} must be >= 0")
    elif x <= 0:
        raise ValueError(f"{field} must be > 0")
    return x


def validate_row(row: dict, config: ScheduleConfig) -> list[str]:
    errors: list[str] = []

    action = normalize_action(row.get("action", ""))
    if not action:
        errors.append("action is empty")
        return errors

    allowed = TIMELAPSE_ACTIONS if config.kind == "timelapse" else VIDEO_ACTIONS
    if action not in allowed:
        errors.append(f"unsupported action '{action}'")

    try:
        parse_time(row.get("time", ""), config)
    except Exception as exc:
        errors.append(str(exc))

    if action in {"stop", "resume"}:
        return errors

    if action == "motion":
        try:
            _positive_number(row.get("value", ""), "value")
        except Exception as exc:
            errors.append(str(exc))

        end = (row.get("end") or "").strip()
        if end:
            try:
                if parse_time(end, config) <= parse_time(row.get("time", ""), config):
                    errors.append("end must be > start time")
            except Exception as exc:
                errors.append(f"end: {exc}")

        hold = (row.get("hold") or "").strip()
        if hold:
            try:
                _positive_number(hold, "hold", allow_zero=True)
            except Exception as exc:
                errors.append(str(exc))

        ret = (row.get("return") or "").strip().lower()
        if ret and ret not in {"previous", "none"}:
            errors.append("return must be previous or none")
        return errors

    # Normal setting row.
    try:
        _positive_number(row.get("value", ""), "value")
    except Exception as exc:
        errors.append(str(exc))

    return errors



def _format_time_for_message(value: float, config: ScheduleConfig) -> str:
    if config.time_mode == "clock":
        total = int(value)
        h, rem = divmod(total, 3600)
        m, s = divmod(rem, 60)
        return f"{h:02d}:{m:02d}:{s:02d}"
    if float(value).is_integer():
        return str(int(value))
    return format(value, ".12g")






def _validate_motion_context(rows: list[dict], config: ScheduleConfig) -> list[str]:
    """Validate non-overlapping motion windows and return=previous context."""
    errors: list[str] = []
    normal_action = normal_setting_action(config)

    normal_events: list[tuple[float, int]] = []
    motions: list[tuple[float, float | None, int, dict]] = []

    for idx, row in enumerate(rows, start=1):
        action = normalize_action(row.get("action", ""))

        try:
            start = parse_time(row.get("time", ""), config)
        except Exception:
            continue

        if action == normal_action:
            normal_events.append((start, idx))
            continue

        if action != "motion":
            continue

        end_text = str(row.get("end", "")).strip()
        if end_text:
            try:
                end = parse_time(end_text, config)
            except Exception:
                end = None
        else:
            end = None

        motions.append((start, end, idx, row))

    # Stable chronological order. Equal starts keep CSV/editor row order.
    motions.sort(key=lambda item: (item[0], item[2]))

    # Motion windows are [start, end). One open-ended motion blocks all later ones.
    previous_motion = None
    for motion in motions:
        start, end, idx, row = motion

        if previous_motion is not None:
            p_start, p_end, p_idx, _ = previous_motion

            overlaps = p_end is None or start < p_end
            if overlaps:
                p_end_text = (
                    "open"
                    if p_end is None
                    else _format_time_for_message(p_end, config)
                )
                end_text = (
                    "open"
                    if end is None
                    else _format_time_for_message(end, config)
                )
                errors.append(
                    f"motion rows {p_idx} and {idx} overlap"
                )

                if p_end is None:
                    errors.append(
                        f"row {p_idx} has no End, so it is still active at "
                        f"time {_format_time_for_message(start, config)}"
                    )
                    errors.append(
                        f"set row {p_idx} End <= "
                        f"{_format_time_for_message(start, config)}, "
                        "or remove one of the motion rules"
                    )
                else:
                    errors.append(
                        f"row {p_idx} is active until "
                        f"{_format_time_for_message(p_end, config)}, "
                        f"but row {idx} starts at "
                        f"{_format_time_for_message(start, config)}"
                    )
                    errors.append(
                        f"set row {p_idx} End <= "
                        f"{_format_time_for_message(start, config)}, "
                        f"or move row {idx} to "
                        f"{_format_time_for_message(p_end, config)} or later"
                    )

        # Keep the motion whose active window extends furthest. This catches
        # nested overlaps as well as simple adjacent comparisons.
        if previous_motion is None:
            previous_motion = motion
        else:
            p_start, p_end, p_idx, p_row = previous_motion
            if p_end is None:
                pass
            elif end is None or end > p_end:
                previous_motion = motion

        # Explicit previous requires a normal setting to be effective at
        # motion activation time. Same-timestamp normal rows count because
        # normal setting events are processed before motion events.
        ret = (row.get("return") or "").strip().lower()
        if ret == "previous":
            has_previous = any(t <= start for t, _ in normal_events)
            if not has_previous:
                errors.append(
                    f"row {idx}: return=previous has no normal "
                    f"{normal_action} setting at or before motion start "
                    f"{_format_time_for_message(start, config)}"
                )

    return errors


def validate_schedule(rows: list[dict], config: ScheduleConfig) -> list[str]:
    errors: list[str] = []

    errors.extend(validate_format_against_config(rows, config))

    for idx, row in enumerate(rows, start=1):
        row_errors = validate_row(row, config)
        errors.extend(f"row {idx}: {msg}" for msg in row_errors)

    errors.extend(_validate_motion_context(rows, config))

    # Same timestamp is allowed, but conflicting duplicate normal-setting actions are not.
    seen: dict[tuple[float, str], int] = {}
    for idx, row in enumerate(rows, start=1):
        action = normalize_action(row.get("action", ""))
        if action in {"motion", "stop", "resume"}:
            continue
        try:
            t = parse_time(row.get("time", ""), config)
        except Exception:
            continue
        key = (t, action)
        if key in seen:
            errors.append(
                f"rows {seen[key]} and {idx}: duplicate '{action}' at the same time"
            )
        else:
            seen[key] = idx

    return errors


def normalize_rows(rows: list[dict], config: ScheduleConfig) -> list[dict]:
    out: list[dict] = []

    for row in rows:
        action = normalize_action(row.get("action", ""))
        clean = {
            "time": normalize_time(row.get("time", ""), config),
            "action": action,
        }

        if action not in {"stop", "resume"}:
            clean["value"] = str(row.get("value", "")).strip()

        if action == "motion":
            end = str(row.get("end", "")).strip()
            hold = str(row.get("hold", "")).strip()
            ret = str(row.get("return", "")).strip().lower()

            if end:
                clean["end"] = normalize_time(end, config)
            if hold:
                clean["hold"] = hold
            if ret:
                clean["return"] = ret

        out.append(clean)

    return out
