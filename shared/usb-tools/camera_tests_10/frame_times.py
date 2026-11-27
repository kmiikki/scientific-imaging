"""Join existing Vid2pic or Timelapse records to the exact selected image set."""
import csv
from decimal import Decimal, InvalidOperation, localcontext
from fractions import Fraction
from pathlib import PurePosixPath


def read_frame_times(path, image_keys, *, profiles=False):
    """Return recorded relative seconds in the selected image/profile order.

    Vid2pic uses frame_file and time. Timelapse uses filename and frame_received_s.
    Profiles retain the source image's stem in RGBXY.
    """
    by_name = {}
    first_tick = None
    source_base = None
    with path.open(encoding="utf-8-sig", newline="") as source:
        rows = csv.DictReader(source, strict=True)
        names = rows.fieldnames or []
        if {"frame_file", "time", "source_pts", "time_base"} <= set(names):
            key, time = "frame_file", "time"
        elif "filename" in names and "frame_received_s" in names:
            key, time = "filename", "frame_received_s"
        else:
            raise ValueError(f"{path}: expected Vid2pic frame_file/time or Timelapse filename/frame_received_s")
        if len(names) != len(set(names)):
            raise ValueError(f"{path}: duplicate timestamp header")
        for row in rows:
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f"{path}:{rows.line_num}: inconsistent row width")
            if key == "filename" and row.get("status") not in (None, "", "OK"):
                if row[key].strip():
                    raise ValueError(f"{path}:{rows.line_num}: failed attempt references an image")
                continue
            name = PurePosixPath(row[key].replace(chr(92), "/")).name
            if not name:
                raise ValueError(f"{path}:{rows.line_num}: missing image filename")
            if profiles:
                name = PurePosixPath(name).stem
            if name in by_name:
                raise ValueError(f"{path}:{rows.line_num}: duplicate frame key {name!r}")
            try:
                seconds = Decimal(row[time])
            except InvalidOperation as exc:
                raise ValueError(f"{path}:{rows.line_num}: invalid recorded seconds") from exc
            if not seconds.is_finite():
                raise ValueError(f"{path}:{rows.line_num}: nonfinite recorded seconds")
            if key == "frame_file":
                try:
                    tick, base = int(row["source_pts"]), Fraction(row["time_base"])
                except (ValueError, ZeroDivisionError) as exc:
                    raise ValueError(f"{path}:{rows.line_num}: invalid original PTS or time base") from exc
                if base <= 0 or (source_base is not None and base != source_base):
                    raise ValueError(f"{path}:{rows.line_num}: inconsistent time base")
                if first_tick is None:
                    first_tick, source_base = tick, base
                relative = (tick - first_tick) * base
                if Fraction(seconds) * 1_000_000 != round(relative * 1_000_000):
                    raise ValueError(f"{path}:{rows.line_num}: relative time disagrees with source PTS")
                with localcontext() as context:
                    context.prec = 50
                    seconds = Decimal(relative.numerator) / Decimal(relative.denominator)
            by_name[name] = seconds
    missing = set(image_keys) - by_name.keys()
    extra = by_name.keys() - set(image_keys)
    if missing or extra or len(set(image_keys)) != len(image_keys):
        raise ValueError(f"{path}: image/timestamp mismatch; missing timings {sorted(missing)}, missing images {sorted(extra)}")
    result = [by_name[name] for name in image_keys]
    if any(a >= b for a, b in zip(result, result[1:])):
        raise ValueError(f"{path}: recorded times must strictly increase in image order")
    return dict(zip(image_keys, result))
