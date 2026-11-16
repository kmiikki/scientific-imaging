"""Terminal formatting only; stored timestamps/precision remain unchanged."""
from datetime import datetime


def capture_line(row, *, pretty=False):
    timestamp=datetime.fromisoformat(row['ts_iso'])
    if pretty:
        # Decisecond display is truncated; never roll into the next second.
        stamp=timestamp.strftime('%Y-%m-%d %H:%M:%S')+f'.{timestamp.microsecond//100000}'
        return f"{stamp}  time {float(row['time']):.3f} {row['filename']}  latency {float(row['latency_s']):.3f} s"
    stamp=timestamp.replace(tzinfo=None).isoformat(timespec='microseconds')
    return f"{stamp} time {float(row['time']):.6f} {row['filename']} latency {row['latency_s']}"
