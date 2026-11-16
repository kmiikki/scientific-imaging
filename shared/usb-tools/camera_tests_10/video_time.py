#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
video_time.py

Reusable video start-time resolver.

Goals
-----
- Collect possible video start times from several sources.
- Keep trusted recording/metadata sources separate from heuristics.
- Never silently use filename/filesystem timestamps as authoritative epoch time.
- Preserve raw detected time and apply user offset separately.
- Use only the Python standard library plus the external ffprobe executable.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from pathlib import Path
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from typing import Iterable

SOURCE_PRIORITIES = {
    "capture_time": 100,
    "recorder_start_time": 95,
    "sidecar_start_time": 90,
    "stream_creation_time": 80,
    "format_creation_time": 70,
    "filename_time": 40,
    "filesystem_birth": 20,
    "filesystem_mtime": 10,
}

TRUSTED_SOURCE_TYPES = {
    "capture_time",
    "recorder_start_time",
    "sidecar_start_time",
    "stream_creation_time",
    "format_creation_time",
}

HEURISTIC_SOURCE_TYPES = {
    "filename_time",
    "filesystem_birth",
    "filesystem_mtime",
}


@dataclass(frozen=True)
class TimeCandidate:
    source: str
    source_type: str
    dt: datetime | None
    raw_value: str | None
    priority: int
    trusted_for_epoch: bool
    note: str = ""

    @property
    def has_timezone(self) -> bool:
        return (
            self.dt is not None
            and self.dt.tzinfo is not None
            and self.dt.utcoffset() is not None
        )

    @property
    def epoch_us(self) -> int | None:
        if not self.has_timezone:
            return None
        return datetime_to_epoch_us(self.dt)

    @property
    def iso8601(self) -> str | None:
        if self.dt is None:
            return None
        return self.dt.isoformat(timespec="microseconds")

    def to_dict(self) -> dict:
        data = asdict(self)
        data["dt"] = self.iso8601
        data["epoch_us"] = self.epoch_us
        data["has_timezone"] = self.has_timezone
        return data


@dataclass(frozen=True)
class StartTimeResolution:
    path: str
    candidates: tuple[TimeCandidate, ...]
    selected: TimeCandidate | None
    offset_us: int
    adjusted_epoch_us: int | None
    adjusted_iso8601: str | None

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "offset_us": self.offset_us,
            "offset_s": self.offset_us / 1_000_000.0,
            "selected": self.selected.to_dict() if self.selected else None,
            "adjusted_epoch_us": self.adjusted_epoch_us,
            "adjusted_iso8601": self.adjusted_iso8601,
            "candidates": [c.to_dict() for c in self.candidates],
        }


class VideoTimeError(RuntimeError):
    pass


def datetime_to_epoch_us(dt: datetime) -> int:
    """Convert timezone-aware datetime to integer Unix epoch microseconds."""
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("Timezone-aware datetime required for epoch conversion.")
    utc = dt.astimezone(timezone.utc)
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    delta = utc - epoch
    return (
        delta.days * 86_400_000_000
        + delta.seconds * 1_000_000
        + delta.microseconds
    )


def epoch_us_to_datetime(epoch_us: int, tz=timezone.utc) -> datetime:
    sec, usec = divmod(int(epoch_us), 1_000_000)
    return datetime.fromtimestamp(sec, tz=timezone.utc).replace(
        microsecond=usec
    ).astimezone(tz)


def parse_iso_datetime(value: str) -> datetime | None:
    if not value:
        return None
    s = value.strip()
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return None


def find_ffprobe(executable: str = "ffprobe") -> str:
    found = shutil.which(executable)
    if not found:
        raise VideoTimeError(
            f"ffprobe not found: {executable!r}. Install FFmpeg or provide a path."
        )
    return found


def run_ffprobe(path: Path, executable: str = "ffprobe") -> dict:
    ffprobe = find_ffprobe(executable)
    cmd = [
        ffprobe,
        "-v", "error",
        "-show_entries",
        "format=format_name,start_time:format_tags:"
        "stream=index,codec_type,start_time:stream_tags",
        "-of", "json",
        str(path),
    ]
    result = subprocess.run(
        cmd,
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        raise VideoTimeError(result.stderr.strip() or "ffprobe failed")
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise VideoTimeError("Invalid JSON returned by ffprobe.") from exc


def _get_tag_case_insensitive(tags: dict | None, key: str) -> str | None:
    if not tags:
        return None
    key_l = key.lower()
    for k, value in tags.items():
        if str(k).lower() == key_l:
            return str(value)
    return None


def collect_ffprobe_candidates(path: Path, *, executable: str = "ffprobe") -> list[TimeCandidate]:
    data = run_ffprobe(path, executable=executable)
    candidates: list[TimeCandidate] = []

    for stream in data.get("streams") or []:
        if stream.get("codec_type") != "video":
            continue
        index = stream.get("index")
        raw = _get_tag_case_insensitive(stream.get("tags") or {}, "creation_time")
        if not raw:
            continue
        dt = parse_iso_datetime(raw)
        trusted = dt is not None and dt.tzinfo is not None and dt.utcoffset() is not None
        note = ""
        if dt is None:
            note = "Unparseable stream creation_time."
        elif not trusted:
            note = "Stream creation_time has no timezone; not epoch-safe."
        candidates.append(TimeCandidate(
            source=f"stream[{index}].tags.creation_time",
            source_type="stream_creation_time",
            dt=dt,
            raw_value=raw,
            priority=SOURCE_PRIORITIES["stream_creation_time"],
            trusted_for_epoch=trusted,
            note=note,
        ))

    fmt = data.get("format") or {}
    raw = _get_tag_case_insensitive(fmt.get("tags") or {}, "creation_time")
    if raw:
        dt = parse_iso_datetime(raw)
        trusted = dt is not None and dt.tzinfo is not None and dt.utcoffset() is not None
        note = ""
        if dt is None:
            note = "Unparseable format creation_time."
        elif not trusted:
            note = "Format creation_time has no timezone; not epoch-safe."
        candidates.append(TimeCandidate(
            source="format.tags.creation_time",
            source_type="format_creation_time",
            dt=dt,
            raw_value=raw,
            priority=SOURCE_PRIORITIES["format_creation_time"],
            trusted_for_epoch=trusted,
            note=note,
        ))
    return candidates


_FILENAME_PATTERNS = (
    re.compile(
        r"(?<!\d)(?P<Y>\d{4})(?P<m>\d{2})(?P<d>\d{2})[-_T ]"
        r"(?P<H>\d{2})(?P<M>\d{2})(?P<S>\d{2})(?:[._-](?P<f>\d{1,6}))?(?!\d)"
    ),
    re.compile(
        r"(?<!\d)(?P<Y>\d{4})[-_](?P<m>\d{2})[-_](?P<d>\d{2})[T_ ]"
        r"(?P<H>\d{2})[-:](?P<M>\d{2})[-:](?P<S>\d{2})(?:[._-](?P<f>\d{1,6}))?(?!\d)"
    ),
)


def collect_filename_candidate(path: Path) -> list[TimeCandidate]:
    for pattern in _FILENAME_PATTERNS:
        match = pattern.search(path.stem)
        if not match:
            continue
        gd = match.groupdict()
        fraction = gd.get("f") or ""
        microsecond = int(fraction.ljust(6, "0")[:6]) if fraction else 0
        try:
            dt = datetime(
                int(gd["Y"]), int(gd["m"]), int(gd["d"]),
                int(gd["H"]), int(gd["M"]), int(gd["S"]), microsecond,
            )
        except ValueError:
            continue
        return [TimeCandidate(
            source="filename_time",
            source_type="filename_time",
            dt=dt,
            raw_value=match.group(0),
            priority=SOURCE_PRIORITIES["filename_time"],
            trusted_for_epoch=False,
            note="Datetime parsed from filename; timezone/semantics unknown, heuristic only.",
        )]
    return []


def collect_filesystem_candidates(path: Path) -> list[TimeCandidate]:
    candidates: list[TimeCandidate] = []
    st = path.stat()
    local_tz = datetime.now().astimezone().tzinfo

    birth_value = None
    birth_note = ""
    if hasattr(st, "st_birthtime"):
        birth_value = float(st.st_birthtime)
        birth_note = "Filesystem birth time; may change when files are copied."
    elif os.name == "nt":
        birth_value = float(st.st_ctime)
        birth_note = "Windows file creation time; may reflect copy/download time."

    if birth_value is not None:
        candidates.append(TimeCandidate(
            source="filesystem_birth",
            source_type="filesystem_birth",
            dt=datetime.fromtimestamp(birth_value, tz=local_tz),
            raw_value=f"{birth_value:.6f}",
            priority=SOURCE_PRIORITIES["filesystem_birth"],
            trusted_for_epoch=False,
            note=birth_note,
        ))

    mtime = float(st.st_mtime)
    candidates.append(TimeCandidate(
        source="filesystem_mtime",
        source_type="filesystem_mtime",
        dt=datetime.fromtimestamp(mtime, tz=local_tz),
        raw_value=f"{mtime:.6f}",
        priority=SOURCE_PRIORITIES["filesystem_mtime"],
        trusted_for_epoch=False,
        note="Filesystem modification time; may reflect copy/export/processing time.",
    ))
    return candidates


def sort_candidates(candidates: Iterable[TimeCandidate]) -> list[TimeCandidate]:
    return sorted(candidates, key=lambda c: (not c.trusted_for_epoch, -c.priority, c.source))


def select_start_candidate(candidates: Iterable[TimeCandidate]) -> TimeCandidate | None:
    for candidate in sort_candidates(candidates):
        if candidate.trusted_for_epoch and candidate.epoch_us is not None:
            return candidate
    return None


def resolve_video_start_time(
    path,
    *,
    offset_s: float = 0.0,
    ffprobe_executable: str = "ffprobe",
    include_filename: bool = True,
    include_filesystem: bool = True,
) -> StartTimeResolution:
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise VideoTimeError(f"File not found: {path}")

    candidates: list[TimeCandidate] = []
    try:
        candidates.extend(collect_ffprobe_candidates(path, executable=ffprobe_executable))
    except VideoTimeError as exc:
        candidates.append(TimeCandidate(
            source="ffprobe",
            source_type="format_creation_time",
            dt=None,
            raw_value=None,
            priority=SOURCE_PRIORITIES["format_creation_time"],
            trusted_for_epoch=False,
            note=f"ffprobe unavailable/failed: {exc}",
        ))

    if include_filename:
        candidates.extend(collect_filename_candidate(path))
    if include_filesystem:
        candidates.extend(collect_filesystem_candidates(path))

    ordered = tuple(sort_candidates(candidates))
    selected = select_start_candidate(ordered)
    offset_us = int(round(float(offset_s) * 1_000_000))

    adjusted_epoch_us = None
    adjusted_iso8601 = None
    if selected is not None and selected.epoch_us is not None:
        adjusted_epoch_us = selected.epoch_us + offset_us
        adjusted_dt = epoch_us_to_datetime(adjusted_epoch_us, tz=selected.dt.tzinfo)
        adjusted_iso8601 = adjusted_dt.isoformat(timespec="microseconds")

    return StartTimeResolution(
        path=str(path),
        candidates=ordered,
        selected=selected,
        offset_us=offset_us,
        adjusted_epoch_us=adjusted_epoch_us,
        adjusted_iso8601=adjusted_iso8601,
    )


def print_resolution(result: StartTimeResolution) -> None:
    print("Video start-time resolver")
    print("")
    print(f"File: {result.path}")
    print("")
    print("Candidates")
    print("----------")
    if not result.candidates:
        print("No candidates found.")
    else:
        for idx, c in enumerate(result.candidates, 1):
            trusted = "trusted" if c.trusted_for_epoch else "heuristic"
            value = c.iso8601 or c.raw_value or "unavailable"
            print(f"{idx:2d}  {c.source:<34} {trusted:<9} p={c.priority:<3d}  {value}")
            if c.note:
                print(f"    {c.note}")

    print("")
    if result.selected is None:
        print("Selected start time: none")
        print("No trusted epoch-safe start time was found.")
    else:
        s = result.selected
        print(f"Selected source:     {s.source}")
        print(f"Raw start time:      {s.iso8601}")
        print(f"Raw epoch us:        {s.epoch_us}")
        print(f"Start offset:        {result.offset_us / 1_000_000:+.6f} s")
        print(f"Adjusted start time: {result.adjusted_iso8601}")
        print(f"Adjusted epoch us:   {result.adjusted_epoch_us}")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Collect and resolve possible video start times.")
    parser.add_argument("file", type=Path, help="video file")
    parser.add_argument("--offset", type=float, default=0.0, metavar="SECONDS",
                        help="signed start-time offset in seconds (default: 0)")
    parser.add_argument("--ffprobe", default="ffprobe",
                        help="ffprobe executable/path (default: ffprobe)")
    parser.add_argument("--no-filename", action="store_true",
                        help="do not inspect datetime patterns in filename")
    parser.add_argument("--no-filesystem", action="store_true",
                        help="do not include filesystem timestamps")
    parser.add_argument("--json", action="store_true", help="print result as JSON")
    return parser


def main(argv=None) -> int:
    args = build_arg_parser().parse_args(argv)
    try:
        result = resolve_video_start_time(
            args.file,
            offset_s=args.offset,
            ffprobe_executable=args.ffprobe,
            include_filename=not args.no_filename,
            include_filesystem=not args.no_filesystem,
        )
    except VideoTimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    else:
        print_resolution(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
