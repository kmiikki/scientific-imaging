#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--version"]:
        print("csv2json.py 0.1")
        raise SystemExit(0)

import argparse
import csv
from datetime import datetime
import json
from pathlib import Path
import sys

PROGRAM = "csv2json.py"
VERSION = "0.1"
CANONICAL_TIME_FIELDS = ("timestamp", "ts_iso", "time")


class CSV2JSONError(RuntimeError):
    pass


def infer_value(value):
    if value is None:
        return None

    s = value.strip()
    if s == "":
        return None

    low = s.lower()
    if low == "true":
        return True
    if low == "false":
        return False

    signless = s[1:] if s[:1] in "+-" else s
    if signless.isdigit() and (len(signless) == 1 or not signless.startswith("0")):
        try:
            return int(s)
        except ValueError:
            pass

    try:
        return float(s)
    except ValueError:
        return s


def detect_dialect(sample):
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        return csv.excel


def read_csv(path):
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            sample = f.read(8192)
            f.seek(0)

            dialect = detect_dialect(sample)
            reader = csv.DictReader(f, dialect=dialect)

            if not reader.fieldnames:
                raise CSV2JSONError("CSV header not found.")

            original = reader.fieldnames
            columns = [name.strip() if name is not None else "" for name in original]

            if any(not name for name in columns):
                raise CSV2JSONError("CSV contains an empty column name.")
            if len(set(columns)) != len(columns):
                raise CSV2JSONError("CSV contains duplicate column names.")

            records = []
            for row_no, row in enumerate(reader, start=2):
                if None in row:
                    raise CSV2JSONError(
                        f"Row {row_no} contains more fields than the header."
                    )

                record = {}
                for old, new in zip(original, columns):
                    record[new] = infer_value(row.get(old))
                records.append(record)

            return columns, records, getattr(dialect, "delimiter", ",")

    except OSError as exc:
        raise CSV2JSONError(f"Unable to read CSV: {exc}") from exc


def find_time_fields(columns):
    present = set(columns)
    return [name for name in CANONICAL_TIME_FIELDS if name in present]


def build_document(source, columns, records, delimiter):
    time_fields = find_time_fields(columns)

    metadata = {
        "source": source.name,
        "source_type": "timeseries" if time_fields else "tabular",
        "created": datetime.now().astimezone().isoformat(timespec="microseconds"),
        "converter": PROGRAM,
        "converter_version": VERSION,
        "record_count": len(records),
        "columns": columns,
        "csv_delimiter": delimiter,
    }
    if time_fields:
        metadata["time_fields"] = time_fields

    return {"metadata": metadata, "records": records}


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Convert CSV to generic metadata + records JSON."
    )
    parser.add_argument("file", type=Path, help="input CSV file")
    args = parser.parse_args(argv)

    source = args.file.expanduser()
    if not source.is_file():
        print(f"Error: file not found: {source}", file=sys.stderr)
        return 1

    output = source.with_suffix(".json")

    try:
        columns, records, delimiter = read_csv(source)
    except CSV2JSONError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print("CSV to JSON")
    print("")
    print(f"Input:   {source}")
    print(f"Output:  {output}")
    print(f"Rows:    {len(records)}")
    print(f"Columns: {len(columns)}")

    time_fields = find_time_fields(columns)
    if time_fields:
        print(f"Time:    {', '.join(time_fields)}")
    else:
        print("Time:    none (generic tabular data)")

    if output.exists():
        answer = input(f"Output exists. Overwrite {output.name}? [y/N]: ").strip().lower()
        if answer not in {"y", "yes"}:
            print("Cancelled.")
            return 1

    document = build_document(source, columns, records, delimiter)

    try:
        with output.open("w", encoding="utf-8", newline="\n") as f:
            json.dump(document, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.write("\n")
    except (OSError, ValueError) as exc:
        print(f"Error: unable to write JSON: {exc}", file=sys.stderr)
        return 1

    print(f"Created: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
