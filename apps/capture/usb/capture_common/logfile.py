#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
logfile.py — simple reusable writers for dataloggers

Classes
-------
DataLog:
    CSV-like logger for measurement data. Supports optional time-stamped
    subdirectory, header handling, and configurable separator (csv_sep).
    The *first line* written is treated as the header; if it's a list, each
    field is written as-is; if it's a string, it is normalized by split/strip/join
    to remove stray spaces around delimiters.

ErrorLog:
    Human-readable error log (CSV-formatted). Defaults to csv_sep=", " for
    on-screen readability, but is configurable.

EventLog:
    Generic event log with Datetime,Row,Event fields. Supports lazy creation
    so warning logs need not exist when no events occur.

Notes
-----
- No sensor-specific logic here.
- Backward-friendly API; new parameters are optional with defaults.

Author: Kim Miikki (original) + small cleanups
License: MIT
"""
from __future__ import annotations

import os
import csv
import io
from datetime import datetime
from typing import Iterable, Union
from pathlib import Path
import re
from .files import path_text


class DataLog:
    """Data log object class (CSV-like)."""
    _dt_list: list[str] = []

    # Constructor
    def __init__(
        self,
        timestamp: int,
        file_path: str = "",
        name: str = "",
        ext: str = "log",
        subdirs: bool = True,
        ts_prefix: bool = False,
        csv_sep: str = ",",
        exclusive: bool = False,
    ) -> None:
        """
        Parameters
        ----------
        timestamp : int
            Epoch seconds used for time-stamped naming.
        file_path : str
            Base folder for outputs ("" = current working directory).
        name : str
            Base filename without extension.
        ext : str
            File extension (default "log"; set "csv" if you prefer).
        subdirs : bool
            If True, create a time-stamped subdirectory (YYYYmmdd-HHMMSS).
        ts_prefix : bool
            If True, prepend the timestamp to the *filename* as well.
        csv_sep : str
            CSV separator to use when joining fields (default ",").
        """
        self._csv_sep = csv_sep
        self._ts_prefix = ts_prefix
        self._is_header = False

        # Generate unique timestamp part
        dt = datetime.fromtimestamp(timestamp)
        self._dt_part = dt.strftime("%Y%m%d-%H%M%S")
        # Build directory path
        base = file_path
        if base != "" and not base.endswith("/"):
            base += "/"
        if subdirs:
            base += self._dt_part + "/"
        if (len(base) > 0) and (not os.path.exists(base)):
            os.makedirs(base)

        # Create file path
        self.log_name = ""
        if ts_prefix:
            self.log_name += self._dt_part + "-"
        self.log_name += name + "." + ext
        self.full_path = os.path.abspath(base + self.log_name)
        self._dir_path = os.path.abspath(base) if base else os.path.abspath(".")
        if not self._dir_path.endswith("/"):
            self._dir_path += "/"

        # Create an empty file
        if self.full_path in DataLog._dt_list:
            raise ValueError(f"Log path already in use: {self.full_path}")
        with open(self.full_path, "x" if exclusive else "w", encoding="utf-8"):
            pass
        DataLog._dt_list.append(self.full_path)
        self._registered_path = self.full_path

    def _normalize_header_line(self, s: str) -> str:
        """
        Normalize a header string: split -> strip -> join using self._csv_sep.
        This removes any accidental spaces around delimiters in the header.
        """
        parts = [p.strip() for p in s.split(self._csv_sep)]
        return self._csv_sep.join(parts)

    def write(self, data: Union[list, str]) -> None:
        """
        Write a line to the log.

        - If `data` is a list:
            * If this is the first line (header), strip() each field and join.
            * Otherwise, join as-is using csv_sep.
        - If `data` is a string:
            * If this is the first line (header), normalize by split/strip/join.
            * Otherwise, write as-is.
        """
        if isinstance(data, list):
            output = io.StringIO(newline="")
            values = [str(x).strip() for x in data] if not self._is_header else data
            csv.writer(output, delimiter=self._csv_sep, lineterminator="\n").writerow(values)
            line = output.getvalue()
            self._is_header = True
        else:
            line = str(data)
            if not self._is_header:
                # Header string: normalize to remove stray spaces around separators
                try:
                    line = self._normalize_header_line(line)
                except Exception:
                    # If anything goes wrong, write the raw header string
                    pass
                self._is_header = True

        with open(self.full_path, "a", encoding="utf-8", newline="") as f:
            f.write(line)
            if not line.endswith("\n"):
                f.write("\n")

    @property
    def dir_path(self) -> str:
        """Absolute directory path (always ends with '/')."""
        return self._dir_path

    @property
    def dt_part(self) -> str:
        """Time-stamp fragment 'YYYYmmdd-HHMMSS' used for this log instance."""
        return self._dt_part

    @property
    def ts_prefix(self) -> bool:
        """Whether the timestamp is also prefixed to the filename."""
        return self._ts_prefix

    # Destructor
    def __del__(self) -> None:
        path = getattr(self, "_registered_path", None)
        if path in DataLog._dt_list:
            DataLog._dt_list.remove(path)


class ErrorLog:
    """Error log object class (human-readable CSV by default)."""
    _log_list: list[str] = []

    # Constructor
    def __init__(
        self,
        dir_path: str = "",
        name: str = "error",
        ext: str = "log",
        dt_part: str = "",
        ts_prefix: bool = False,
        csv_sep: str = ", ",
    ) -> None:
        """
        Parameters
        ----------
        dir_path : str
            Target folder ("" = current working directory). Safe with empty path.
        name : str
            Base filename without extension.
        ext : str
            File extension.
        dt_part : str
            Optional timestamp fragment to include in the filename if ts_prefix=True.
        ts_prefix : bool
            If True and dt_part is provided, prepend it to the filename.
        csv_sep : str
            Field separator used in the error log (default ', ' for readability).
        """
        self._csv_sep = csv_sep

        # Build full path safely (no indexing on empty strings)
        base = dir_path or ""
        if base and not base.endswith("/"):
            base += "/"

        name_parts = []
        if ts_prefix and dt_part:
            name_parts.append(dt_part)
        name_parts.append(name)
        filename = "-".join(name_parts) + f".{ext}"
        full_path = (base + filename) if base else filename

        # Duplicate check
        if full_path in ErrorLog._log_list:
            raise ValueError(
                f"The error log object ({full_path}) already exists. "
                "Unable to create a new error log object."
            )

        # Create file
        try:
            open(full_path, "w").close()
        except Exception:
            print("Unable to create an error log")
            return

        ErrorLog._log_list.append(full_path)
        self._full_path = full_path
        self._is_header = False

    def write(self, timestamp: int, measurement: int, error_text: str) -> None:
        """
        Append one error event as a CSV line:
        'Datetime{sep}Measurement{sep}Event'
        """
        with open(self._full_path, "a", encoding="utf-8", newline="") as f:
            if not self._is_header:
                f.write(self._csv_sep.join(["Datetime", "Measurement", "Event"]) + "\n")
                self._is_header = True

            dt_text = datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S.%f")
            out = self._csv_sep.join([dt_text, str(measurement), error_text])
            f.write(out + "\n")

    # Destructor
    def __del__(self) -> None:
        if hasattr(self, "_full_path") and (self._full_path in ErrorLog._log_list):
            ErrorLog._log_list.remove(self._full_path)


class EventLog:
    """Generic event log with optional lazy file creation."""
    _log_list: list[str] = []

    def __init__(
        self,
        dir_path: str = "",
        name: str = "event",
        ext: str = "log",
        lazy: bool = True,
        csv_sep: str = ", ",
    ) -> None:
        """
        Parameters
        ----------
        dir_path : str
            Target folder ("" = current working directory).
        name : str
            Base filename without extension.
        ext : str
            File extension.
        lazy : bool
            If True, do not create the file until the first event is written.
            If False, create an empty file immediately.
        csv_sep : str
            Field separator used in the event log.
        """
        self._csv_sep = csv_sep
        self._lazy = bool(lazy)
        self._is_header = False
        self._is_created = False

        base = dir_path or ""
        if base and not base.endswith("/"):
            base += "/"

        filename = f"{name}.{ext}"
        full_path = (base + filename) if base else filename

        if full_path in EventLog._log_list:
            raise ValueError(
                f"The event log object ({full_path}) already exists. "
                "Unable to create a new event log object."
            )

        EventLog._log_list.append(full_path)
        self._full_path = full_path

        if not self._lazy:
            self._create_file()

    def _create_file(self) -> None:
        if self._is_created:
            return
        try:
            with open(self._full_path, "w", encoding="utf-8", newline=""):
                pass
        except Exception:
            print("Unable to create an event log")
            raise
        self._is_created = True

    def write(
        self,
        timestamp: float | int,
        row: int | None,
        event_text: str,
    ) -> None:
        """Append one event as 'Datetime{sep}Row{sep}Event'."""
        if not self._is_created:
            self._create_file()

        with open(self._full_path, "a", encoding="utf-8", newline="") as f:
            if not self._is_header:
                f.write(self._csv_sep.join(["Datetime", "Row", "Event"]) + "\n")
                self._is_header = True

            dt_text = datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S.%f")
            row_text = "" if row is None else str(row)
            out = self._csv_sep.join([dt_text, row_text, str(event_text)])
            f.write(out + "\n")

    @property
    def full_path(self) -> str:
        """Full event-log path."""
        return self._full_path

    @property
    def lazy(self) -> bool:
        """Whether file creation is delayed until the first event."""
        return self._lazy

    @property
    def is_created(self) -> bool:
        """Whether the backing file has been created."""
        return self._is_created

    def __del__(self) -> None:
        if hasattr(self, "_full_path") and (self._full_path in EventLog._log_list):
            EventLog._log_list.remove(self._full_path)


if __name__ == "__main__":
    ...


class Reporter:
    def __init__(self, base=None, absolute=False):
        self.base = Path(base or Path.cwd()).resolve()
        self.absolute = absolute
        self.lines = []
        self.handle = None
        self.paths = set((str(self.base), str(Path.home())))

    def path(self, value):
        self.paths.add(str(Path(value).expanduser().resolve()))
        return path_text(value, self.base, self.absolute)

    def clean(self, text):
        text = str(text)
        if not self.absolute:
            # Sanitize known paths and arbitrary absolute paths in exception text.
            for path in sorted(self.paths, key=len, reverse=True):
                text = text.replace(path, path_text(path, self.base))
            text = re.sub(r'(?<![\w.])/(?:[^\s\'\"<>:]+)', lambda m: path_text(m.group(), self.base), text)
        return text

    def write(self, text=''):
        text = self.clean(text)
        print(text, flush=True)
        if self.handle:
            self.handle.write(text + '\n')
            self.handle.flush()
        else:
            self.lines.append(text)

    def attach(self, path):
        self.handle = Path(path).open('x', encoding='utf-8')
        self.handle.write('\n'.join(self.lines) + '\n')
        self.handle.flush()

    def close(self):
        if self.handle:
            self.handle.close()

