"""Read scalar red/blue gains from archived and current Pi trial CSVs."""
import csv
from pathlib import Path

import numpy as np


def read_trials(selection, *, minimum, maximum):
    """Return (path, 2xN gains, optional trial identifiers) for each table."""
    if selection:
        paths = [Path(path) for path in selection]
    else:
        paths = sorted(set(Path.cwd().glob("awbgains-trials-*.csv")) |
                       set(Path.cwd().glob("awbgains-*-trials.csv")))
    if not 1 <= len(paths) <= maximum or len({p.resolve() for p in paths}) != len(paths):
        raise ValueError(f"Select 1–{maximum} distinct AWB gain trial tables explicitly")
    result = []
    for path in paths:
        with path.open(encoding="utf-8-sig", newline="") as source:
            rows = csv.DictReader(source, strict=True)
            names = rows.fieldnames or []
            gains = ("rgain_opt", "bgain_opt")
            if len(set(names)) != len(names) or any(key not in names for key in gains):
                raise ValueError(f"{path}: expected R/B gain trial columns rgain_opt,bgain_opt; USB temperature is a different control")
            data, trials = [], []
            for row in rows:
                if None in row or any(value is None for value in row.values()):
                    raise ValueError(f"{path}:{rows.line_num}: inconsistent row width")
                data.append([float(row[key]) for key in gains])
                if "trial" in names:
                    trials.append(row["trial"].strip())
        values = np.asarray(data, dtype=float)
        if len(data) < minimum or not np.isfinite(values).all() or (values <= 0).any():
            raise ValueError(f"{path}: expected at least {minimum} rows of finite positive gain pairs")
        if trials and (not all(trials) or len(set(trials)) != len(trials)):
            raise ValueError(f"{path}: trial identifiers must be nonempty and unique")
        result.append((path, values.T, trials))
    return result
