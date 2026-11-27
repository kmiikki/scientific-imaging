"""Validated reader for the RGBXY 2.1.1 CSV contract."""
import csv
import re

import numpy as np


CHANNEL_LAYOUTS = {("R", "G", "B", "BW"), ("R", "G", "B"), ("BW",)}


def read_profile(path, *, axis=None, layouts=CHANNEL_LAYOUTS):
    """Return the axis, channel labels, and a finite array in the declared order."""
    try:
        with open(path, encoding="utf-8-sig", newline="") as stream:
            rows = csv.reader(stream, strict=True)
            header = next(rows, [])
            if not header:
                raise ValueError("missing X/Y coordinate and channel header")
            orientation = header[0].strip().lower()
            channels = tuple(label.strip().upper() for label in header[1:])
            if orientation not in ("x", "y") or channels not in layouts:
                raise ValueError("expected x/y followed by R,G,B, R,G,B,BW or BW (according to the command)")
            match = re.match(r"([xy])-", path.name, re.IGNORECASE)
            if (axis and orientation != axis) or (match and orientation != match[1].lower()):
                raise ValueError("profile axis disagrees with the requested direction or filename")
            data = []
            for row in rows:
                if len(row) != len(header):
                    raise ValueError(f"line {rows.line_num}: wrong number of fields")
                coordinate = float(row[0])
                if coordinate != len(data):
                    raise ValueError(f"line {rows.line_num}: expected contiguous {orientation} coordinate {len(data)}")
                data.append([coordinate, *(float(value) for value in row[1:])])
        if not data:
            raise ValueError("no profile rows")
        values = np.asarray(data, dtype=np.float64)
        if not np.isfinite(values).all():
            raise ValueError("profile contains nonfinite values")
        if ((values[:, 1:] < 0) | (values[:, 1:] > 255)).any():
            raise ValueError("8-bit RGBXY profile intensity is outside 0–255 DN")
        return orientation, channels, values
    except (OSError, ValueError, csv.Error) as exc:
        raise ValueError(f"{path}: {exc}") from exc
