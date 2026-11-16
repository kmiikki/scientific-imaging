from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import sys
import argparse

from .csvio import load_schedule, save_schedule
from .model import (
    ScheduleConfig,
    active_fields,
    detect_schedule_format,
    detect_time_mode,
    has_motion,
    normalize_action,
    normalize_time,
    parse_time,
    sort_rows_by_time,
    validate_schedule,
)
from .terminal_ui import (
    Key,
    bold,
    enter_screen,
    leave_screen,
    read_key,
    render_frame,
    reverse,
    terminal_size,
)


DISPLAY_NAMES = {
    "time": "Time",
    "action": "Action",
    "value": "Value",
    "end": "End",
    "hold": "Hold",
    "return": "Return",
}

DEFAULT_WIDTHS = {
    "time": 12,
    "action": 12,
    "value": 14,
    "end": 12,
    "hold": 10,
    "return": 12,
}


DIRECT_EDIT_FIELDS = {"time", "value", "end", "hold"}
ENUM_FIELDS = {"action", "return"}


def _enum_values(field: str, config: ScheduleConfig) -> list[str]:
    if field == "return":
        return ["previous", "none"]

    if field == "action":
        if config.kind == "timelapse":
            return ["interval", "motion", "stop", "resume"]
        return [config.value_mode, "motion", "stop", "resume"]

    return []


def _apply_action_cleanup(row: dict) -> None:
    action = normalize_action(row.get("action", ""))
    row["action"] = action

    if action != "motion":
        for extra in ("end", "hold", "return"):
            row.pop(extra, None)

    if action in {"stop", "resume"}:
        row.pop("value", None)



def _set_time_value(
    rows: list[dict],
    row_index: int,
    value: str,
    config: ScheduleConfig,
) -> tuple[int, str | None]:
    """Validate and normalize Time immediately, then stable-sort rows.

    Returns (new_row_index, error_message).
    """
    row = rows[row_index]

    try:
        normalized = normalize_time(value, config)
    except Exception as exc:
        return row_index, str(exc)

    row["time"] = normalized
    sort_rows_by_time(rows, config)

    # Keep the selection on the edited row after sorting.
    for i, candidate in enumerate(rows):
        if candidate is row:
            return i, None

    return row_index, None


@dataclass
class EditResult:
    rows: list[dict]
    modified: bool
    saved: bool
    filename: str | None


def _prompt_line(
    prompt: str,
    default: str = "",
    typed: str = "",
) -> str | None:
    sys.stdout.write("\x1b[?25h")
    sys.stdout.write(prompt)
    if typed:
        sys.stdout.write(typed)
    sys.stdout.flush()

    chars: list[str] = list(typed)

    while True:
        key = read_key()

        if key.name == "ENTER":
            sys.stdout.write("\n")
            sys.stdout.flush()
            sys.stdout.write("\x1b[?25l")
            sys.stdout.flush()
            return "".join(chars) if chars else default

        if key.name == "ESC":
            sys.stdout.write("\n")
            sys.stdout.flush()
            sys.stdout.write("\x1b[?25l")
            sys.stdout.flush()
            return None

        if key.name == "BACKSPACE":
            if chars:
                chars.pop()
                sys.stdout.write("\b \b")
                sys.stdout.flush()
            continue

        if key.name == "CHAR" and key.text.isprintable():
            chars.append(key.text)
            sys.stdout.write(key.text)
            sys.stdout.flush()


def _cycle_enum(
    field: str,
    current: str,
    config: ScheduleConfig,
    step: int = 1,
) -> str:
    options = _enum_values(field, config)
    if not options:
        return current

    try:
        index = options.index(current)
    except ValueError:
        index = -1 if step > 0 else 0

    return options[(index + step) % len(options)]


def _blank_row(config: ScheduleConfig) -> dict:
    action = "interval" if config.kind == "timelapse" else config.value_mode
    return {"time": "", "action": action, "value": ""}


def _cell_value(row: dict, field: str) -> str:
    return str(row.get(field, ""))


def _display_status(
    config: ScheduleConfig,
    filename: str | None,
    modified: bool,
    direct_edit: bool,
) -> str:
    parts = [
        f"kind={config.kind}",
        f"time={config.time_mode}",
        f"direct={'ON' if direct_edit else 'OFF'}",
    ]
    if config.kind == "video":
        parts.append(f"value={config.value_mode}")
    if filename:
        parts.append(f"file={filename}")
    if modified:
        parts.append("modified")
    return "  ".join(parts)


def _draw(
    rows: list[dict],
    config: ScheduleConfig,
    row_index: int,
    col_index: int,
    filename: str | None,
    modified: bool,
    direct_edit: bool,
    message: str = "",
    top_row: int = 0,
) -> tuple[list[str], int]:
    cols, lines = terminal_size()

    fields = active_fields(rows)
    widths = {f: DEFAULT_WIDTHS[f] for f in fields}

    frame: list[str] = []
    frame.append(bold("Schedule editor"))
    frame.append(_display_status(config, filename, modified, direct_edit))
    frame.append("")

    header = " #  "
    for field in fields:
        header += f"{DISPLAY_NAMES[field]:<{widths[field]}} "
    frame.append(bold(header[:cols]))

    sep = "-" * min(cols, len(header))
    frame.append(sep)

    visible_rows = max(1, lines - 9)
    end_row = min(len(rows), top_row + visible_rows)

    for idx in range(top_row, end_row):
        row = rows[idx]
        line = f"{idx + 1:>3} "
        for c, field in enumerate(fields):
            text = _cell_value(row, field)
            cell = f"{text:<{widths[field]}}"[:widths[field]]
            if idx == row_index and c == col_index:
                cell = reverse(cell)
            line += cell + " "
        frame.append(line[:cols])

    frame.append("")
    frame.append(
        "Arrows move  Enter edit  F2 direct edit  Space cycle (direct)  "
        "Ctrl+N add before  Ctrl+E add end  Ctrl+D delete  Ctrl+S save  Q/Esc quit"
    )
    if message:
        for line in message.splitlines()[:5]:
            frame.append(line[:cols])
    else:
        frame.append("Same timestamp may contain multiple compatible events.")

    render_frame("\n".join(frame))
    return fields, visible_rows


def _validate_for_save(rows: list[dict], config: ScheduleConfig) -> tuple[bool, str]:
    errors = validate_schedule(rows, config)
    if errors:
        lines = ["NOT SAVED"]
        lines.extend(f"- {error}" for error in errors[:3])
        if len(errors) > 3:
            lines.append(f"- ... {len(errors) - 3} more error(s)")
        return False, "\n".join(lines)
    return True, "Schedule is valid."


def edit_schedule(
    rows: list[dict] | None = None,
    *,
    config: ScheduleConfig | None = None,
    filename: str | None = None,
    save_on_ctrl_s: bool = True,
) -> EditResult:
    config = config or ScheduleConfig()
    config.validate()

    rows = [dict(r) for r in (rows or [])]
    if not rows:
        rows = [_blank_row(config)]

    row_index = 0
    col_index = 0
    top_row = 0
    modified = False
    saved = False
    message = ""
    direct_edit = False

    enter_screen()

    try:
        while True:
            fields, visible_rows = _draw(
                rows,
                config,
                row_index,
                col_index,
                filename,
                modified,
                direct_edit,
                message,
                top_row,
            )
            message = ""

            # Dynamic column count may change after editing Action.
            col_index = min(col_index, len(fields) - 1)

            key = read_key()

            if key.name == "F2":
                direct_edit = not direct_edit
                message = f"Direct edit {'ON' if direct_edit else 'OFF'}."
                continue

            if key.name in {"ESC", "CTRL_C"} or (
                key.name == "CHAR" and key.text.lower() == "q"
            ):
                if modified:
                    message = "Unsaved changes. Press Q/Esc again to discard, or Ctrl+S to save."
                    _draw(
                        rows,
                        config,
                        row_index,
                        col_index,
                        filename,
                        modified,
                        direct_edit,
                        message,
                        top_row,
                    )
                    key2 = read_key()
                    if not (
                        key2.name in {"ESC", "CTRL_C"}
                        or (key2.name == "CHAR" and key2.text.lower() == "q")
                    ):
                        continue
                break

            if key.name == "UP":
                row_index = max(0, row_index - 1)

            elif key.name == "DOWN":
                row_index = min(len(rows) - 1, row_index + 1)

            elif key.name == "LEFT":
                col_index = max(0, col_index - 1)

            elif key.name in {"RIGHT", "TAB"}:
                col_index = min(len(fields) - 1, col_index + 1)

            elif key.name == "HOME":
                col_index = 0

            elif key.name == "END":
                col_index = len(fields) - 1

            elif key.name == "CTRL_N":
                # Insert before the currently selected row.
                rows.insert(row_index, _blank_row(config))
                modified = True

            elif key.name == "CTRL_E":
                # Append a new row at the end and move selection to it.
                rows.append(_blank_row(config))
                row_index = len(rows) - 1
                modified = True

            elif key.name == "CTRL_D":
                _draw(
                    rows,
                    config,
                    row_index,
                    col_index,
                    filename,
                    modified,
                    direct_edit,
                    f"Delete row {row_index + 1}? [y/N]",
                    top_row,
                )
                confirm = read_key()

                if confirm.name == "CHAR" and confirm.text.lower() == "y":
                    if len(rows) > 1:
                        del rows[row_index]
                        row_index = min(row_index, len(rows) - 1)
                    else:
                        rows[0] = _blank_row(config)
                    modified = True
                    message = "Row deleted."
                else:
                    message = "Delete cancelled."

            elif key.name == "ENTER":
                # Enter always opens the same inline editor for every field.
                field = fields[col_index]
                initial = _cell_value(rows[row_index], field)
                prompt = f"\n{DISPLAY_NAMES[field]} [{initial}]: "
                value = _prompt_line(prompt, initial)

                if value is not None:
                    value = value.strip()

                    if field in ENUM_FIELDS:
                        # Empty input keeps the default/current value because
                        # _prompt_line() returns initial on bare Enter.
                        if value:
                            rows[row_index][field] = value.lower()
                        else:
                            rows[row_index].pop(field, None)

                        if field == "action":
                            _apply_action_cleanup(rows[row_index])
                    else:
                        if field == "time":
                            if value:
                                new_index, error = _set_time_value(
                                    rows, row_index, value, config
                                )
                                if error:
                                    message = f"Invalid time: {error}"
                                    continue
                                row_index = new_index
                            else:
                                rows[row_index].pop(field, None)
                        else:
                            if value:
                                rows[row_index][field] = value
                            else:
                                rows[row_index].pop(field, None)

                    modified = True

            elif (
                direct_edit
                and key.name == "CHAR"
                and key.text == " "
                and fields[col_index] in ENUM_FIELDS
            ):
                # Enum cycling is a Direct Edit feature only.
                field = fields[col_index]
                initial = _cell_value(rows[row_index], field)
                value = _cycle_enum(field, initial, config)
                rows[row_index][field] = value
                if field == "action":
                    _apply_action_cleanup(rows[row_index])
                modified = True
                message = f"{DISPLAY_NAMES[field]}: {value}"

            elif (
                direct_edit
                and key.name == "CHAR"
                and fields[col_index] in DIRECT_EDIT_FIELDS
                and key.text in "0123456789.-:"
            ):
                field = fields[col_index]
                initial = _cell_value(rows[row_index], field)
                prompt = f"\n{DISPLAY_NAMES[field]} [{initial}]: "
                value = _prompt_line(prompt, initial, typed=key.text)

                if value is not None:
                    value = value.strip()

                    if field == "time":
                        if value:
                            new_index, error = _set_time_value(
                                rows, row_index, value, config
                            )
                            if error:
                                message = f"Invalid time: {error}"
                                continue
                            row_index = new_index
                        else:
                            rows[row_index].pop(field, None)
                    else:
                        if value:
                            rows[row_index][field] = value
                        else:
                            rows[row_index].pop(field, None)

                    modified = True

            elif key.name == "CTRL_S":
                ok, msg = _validate_for_save(rows, config)
                if not ok:
                    message = msg
                    continue

                if filename and save_on_ctrl_s:
                    save_schedule(filename, rows, config)
                    saved = True
                    modified = False
                    message = f"Saved: {filename}"
                else:
                    saved = True
                    modified = False
                    message = msg

            if row_index < top_row:
                top_row = row_index
            elif row_index >= top_row + visible_rows:
                top_row = row_index - visible_rows + 1

    finally:
        leave_screen()

    return EditResult(
        rows=rows,
        modified=modified,
        saved=saved,
        filename=filename,
    )


def edit_schedule_file(
    filename: str,
    *,
    config: ScheduleConfig | None = None,
) -> EditResult:
    path = Path(filename)
    rows = load_schedule(path) if path.exists() else []

    detected_kind, detected_value_mode = detect_schedule_format(rows)
    detected_time_mode = detect_time_mode(rows)

    if (
        config is not None
        and rows
        and detected_time_mode is not None
        and config.time_mode != detected_time_mode
    ):
        raise ValueError(
            f"CSV time format is {detected_time_mode}, but editor was started "
            f"with time mode {config.time_mode}. Omit --time-mode to auto-detect."
        )

    if config is None:
        kind = detected_kind or "timelapse"
        value_mode = (
            detected_value_mode
            if detected_value_mode is not None
            else ("interval" if kind == "timelapse" else "fps")
        )
        time_mode = detected_time_mode or "seconds"
        config = ScheduleConfig(
            kind=kind,
            time_mode=time_mode,
            value_mode=value_mode,
        )
    else:
        config.validate()

        if detected_kind is not None and detected_kind != config.kind:
            raise ValueError(
                f"CSV format is {detected_kind}, but editor was started as "
                f"{config.kind}. Omit --kind to auto-detect the file."
            )

        if (
            detected_kind == "video"
            and detected_value_mode is not None
            and detected_value_mode != config.value_mode
        ):
            raise ValueError(
                f"CSV video mode is {detected_value_mode}, but editor was "
                f"started with {config.value_mode}. Omit --value-mode to "
                "auto-detect the file."
            )

    sort_rows_by_time(rows, config)
    return edit_schedule(rows, config=config, filename=str(path))


class FriendlyParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        self.print_usage(sys.stderr)
        self.exit(
            2,
            f"Error: {message}\n"
            "Try --help for examples. Existing CSV files are auto-detected.\n",
        )


def build_parser() -> argparse.ArgumentParser:
    p = FriendlyParser(
        description=(
            "Dependency-free terminal schedule editor.\n"
            "Existing CSV schedule type is detected automatically."
        ),
        epilog=(
            "Automatic detection from existing CSV:\n"
            "  interval       -> timelapse\n"
            "  fps            -> video / fps\n"
            "  frame_ms       -> video / frame_ms\n"
            "  interval + fps/frame_ms -> INVALID mixed format\n"
            "  fps + frame_ms          -> INVALID mixed video format\n"
            "\n"
            "Examples:\n"
            "  python -m capture_common.schedule.editor schedule.csv\n"
            "  python -m capture_common.schedule.editor new.csv --kind video\n"
            "  python -m capture_common.schedule.editor new.csv --kind video --value-mode frame_ms\n"
            "  python -m capture_common.schedule.editor new.csv --time-mode clock\n"
            "\n"
            "For an existing valid CSV, --kind, --value-mode and usually\n"
            "--time-mode can be omitted."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    p.add_argument("file", help="Schedule CSV file")
    p.add_argument(
        "--kind",
        choices=["timelapse", "video"],
        default=None,
        help="force schedule type; normally auto-detected for existing CSV",
    )
    p.add_argument(
        "--time-mode",
        "--time_mode",
        dest="time_mode",
        choices=["seconds", "clock"],
        default=None,
        help="force time mode; normally auto-detected for existing CSV",
    )
    p.add_argument(
        "--value-mode",
        "--value_mode",
        dest="value_mode",
        choices=["interval", "fps", "frame_ms"],
        default=None,
        help="force value mode; normally auto-detected for existing CSV",
    )
    return p


def resolve_config(
    args: argparse.Namespace,
    parser: argparse.ArgumentParser,
) -> ScheduleConfig | None:
    path = Path(args.file)

    if not path.exists() and not any(
        value is not None
        for value in (args.kind, args.time_mode, args.value_mode)
    ):
        return None

    rows = load_schedule(path) if path.exists() else []

    try:
        detected_kind, detected_value_mode = detect_schedule_format(rows)
    except ValueError as exc:
        parser.error(str(exc))

    detected_time_mode = detect_time_mode(rows)

    if args.kind and detected_kind and args.kind != detected_kind:
        parser.error(
            f"CSV is {detected_kind}, but --kind {args.kind} was requested"
        )

    kind = args.kind or detected_kind or "timelapse"

    if kind == "timelapse":
        if args.value_mode not in (None, "interval"):
            parser.error(
                f"timelapse cannot use --value-mode {args.value_mode}; "
                "it uses interval"
            )
        if detected_value_mode not in (None, "interval"):
            parser.error(
                f"CSV contains video value mode {detected_value_mode}"
            )
        value_mode = "interval"

    else:
        if args.value_mode == "interval":
            parser.error(
                "video cannot use --value-mode interval; use fps or frame_ms"
            )

        if (
            args.value_mode
            and detected_value_mode
            and args.value_mode != detected_value_mode
        ):
            parser.error(
                f"CSV video mode is {detected_value_mode}, but "
                f"--value-mode {args.value_mode} was requested"
            )

        value_mode = args.value_mode or detected_value_mode or "fps"

    # For an existing CSV, detected time format is the default.
    # Explicit --time-mode may override only if it is compatible with the file.
    if args.time_mode and detected_time_mode and args.time_mode != detected_time_mode:
        parser.error(
            f"CSV time format is {detected_time_mode}, but "
            f"--time-mode {args.time_mode} was requested"
        )

    time_mode = detected_time_mode or args.time_mode or "seconds"

    return ScheduleConfig(
        kind=kind,
        time_mode=time_mode,
        value_mode=value_mode,
    )


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    config = resolve_config(args, parser)

    try:
        result = edit_schedule_file(args.file, config=config)
    except (ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    if result.saved:
        print(f"Saved {args.file}")
    elif result.modified:
        print("Exited with unsaved changes discarded.")
    else:
        print("No changes.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
