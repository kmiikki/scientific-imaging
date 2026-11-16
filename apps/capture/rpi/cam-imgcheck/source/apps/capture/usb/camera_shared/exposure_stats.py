"""8-bit BGR exposure statistics shared with the RPi exposure optimizer."""
from dataclasses import dataclass
import numpy as np

@dataclass(frozen=True)
class ChannelRule:
    low: int
    high: int
    low_max: int
    high_max: int
    ignore_low: bool
    ignore_high: bool

@dataclass
class ChannelStats:
    mean: float
    low_count: int
    low_pct: float
    high_count: int
    high_pct: float
    zero_count: int
    zero_pct: float
    full_count: int
    full_pct: float
    low_exceeded: bool
    high_exceeded: bool


def pct(count: int, total: int) -> float:
    return 100.0 * count / total if total else 0.0


def channel_stats(values: np.ndarray, rule: ChannelRule) -> ChannelStats:
    total = int(values.size)
    low_count = int(np.count_nonzero(values <= rule.low))
    high_count = int(np.count_nonzero(values >= rule.high))
    zero_count = int(np.count_nonzero(values == 0))
    full_count = int(np.count_nonzero(values == 255))

    return ChannelStats(
        mean=float(np.mean(values, dtype=np.float64)),
        low_count=low_count,
        low_pct=pct(low_count, total),
        high_count=high_count,
        high_pct=pct(high_count, total),
        zero_count=zero_count,
        zero_pct=pct(zero_count, total),
        full_count=full_count,
        full_pct=pct(full_count, total),
        low_exceeded=(low_count > rule.low_max),
        high_exceeded=(high_count > rule.high_max),
    )

def analyze_roi(
    roi: np.ndarray,
    rules: dict[str, ChannelRule],
) -> tuple[
    ChannelStats,
    ChannelStats,
    ChannelStats,
    float,
    int,
    float,
    int,
    float,
    int,
    float,
    int,
    float,
    bool,
    bool,
    bool,
    bool,
    bool,
    bool,
    bool,
]:
    if roi.dtype != np.uint8:
        raise RuntimeError(f"Expected 8-bit ROI, got dtype {roi.dtype}.")
    if roi.ndim != 3 or roi.shape[2] != 3:
        raise RuntimeError("Expected a 3-channel BGR image.")

    b_values = roi[:, :, 0]
    g_values = roi[:, :, 1]
    r_values = roi[:, :, 2]
    total = int(roi.shape[0] * roi.shape[1])

    r = channel_stats(r_values, rules["r"])
    g = channel_stats(g_values, rules["g"])
    b = channel_stats(b_values, rules["b"])
    rgb_mean = (r.mean + g.mean + b.mean) / 3.0

    low_any_mask = (
        (r_values <= rules["r"].low)
        | (g_values <= rules["g"].low)
        | (b_values <= rules["b"].low)
    )
    high_any_mask = (
        (r_values >= rules["r"].high)
        | (g_values >= rules["g"].high)
        | (b_values >= rules["b"].high)
    )
    exact_black_mask = (
        (r_values == 0) & (g_values == 0) & (b_values == 0)
    )
    exact_white_mask = (
        (r_values == 255) & (g_values == 255) & (b_values == 255)
    )

    low_any_count = int(np.count_nonzero(low_any_mask))
    high_any_count = int(np.count_nonzero(high_any_mask))
    exact_black_count = int(np.count_nonzero(exact_black_mask))
    exact_white_count = int(np.count_nonzero(exact_white_mask))

    # Raw threshold exceedance is ALWAYS reported, regardless of ignore flags.
    # Ignore flags affect only whether an exceedance blocks acceptance/search.
    low_exceeded = any(
        stats.low_exceeded
        for stats in (r, g, b)
    )
    high_exceeded = any(
        stats.high_exceeded
        for stats in (r, g, b)
    )
    low_blocking = any(
        stats.low_exceeded and not rules[name].ignore_low
        for name, stats in (("r", r), ("g", g), ("b", b))
    )
    high_blocking = any(
        stats.high_exceeded and not rules[name].ignore_high
        for name, stats in (("r", r), ("g", g), ("b", b))
    )
    low_ignored = any(
        stats.low_exceeded and rules[name].ignore_low
        for name, stats in (("r", r), ("g", g), ("b", b))
    )
    high_ignored = any(
        stats.high_exceeded and rules[name].ignore_high
        for name, stats in (("r", r), ("g", g), ("b", b))
    )
    accepted = not low_blocking and not high_blocking

    return (
        r,
        g,
        b,
        rgb_mean,
        low_any_count,
        pct(low_any_count, total),
        high_any_count,
        pct(high_any_count, total),
        exact_black_count,
        pct(exact_black_count, total),
        exact_white_count,
        pct(exact_white_count, total),
        low_exceeded,
        high_exceeded,
        low_blocking,
        high_blocking,
        low_ignored,
        high_ignored,
        accepted,
    )

