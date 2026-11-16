from __future__ import annotations

import csv
from pathlib import Path
from capture_common.values import ConfigError
from .model import BASE_FIELDS, MOTION_FIELDS

from .model import (
    active_fields,
    normalize_rows,
    sort_rows_by_time,
    ScheduleConfig,
)


def load_schedule(path: str | Path) -> list[dict]:
    path = Path(path)
    with path.open("r", newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames is None:
            return []

        rows: list[dict] = []
        for raw in reader:
            row = {}
            for key, value in raw.items():
                if key is None:
                    continue
                k = key.strip().lower()
                v = "" if value is None else value.strip()
                if v != "":
                    row[k] = v
            if row:
                rows.append(row)
        return rows


def save_schedule(
    path: str | Path,
    rows: list[dict],
    config: ScheduleConfig,
) -> None:
    path = Path(path)
    ordered = [dict(row) for row in rows]
    sort_rows_by_time(ordered, config)
    normalized = normalize_rows(ordered, config)
    fields = active_fields(normalized)

    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=fields,
            extrasaction="ignore",
            lineterminator="\n",
        )
        writer.writeheader()
        for row in normalized:
            writer.writerow({field: row.get(field, "") for field in fields})


def load_runtime_rows(path: str | Path) -> list[dict]:
    """Strict CSV transport; the application validates/converts actions."""
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        fields = [x.strip().lower() for x in reader.fieldnames or []]
        if len(fields) != len(set(fields)) or not {"time", "action", "value"} <= set(fields):
            raise ConfigError("Schedule requires unique time,action,value columns")
        if set(fields) - set(BASE_FIELDS + MOTION_FIELDS):
            raise ConfigError("Unknown schedule columns")
        rows = []
        for raw in reader:
            if None in raw:
                raise ConfigError("Too many fields in schedule row")
            row = {k.strip().lower(): (v or "").strip() for k, v in raw.items()}
            if any(row.values()):
                rows.append(row)
    return rows
