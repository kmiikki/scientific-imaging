"""Camera-independent control confirmation and presentation for AWB v0.2."""
from __future__ import annotations

import math
import time
import struct


class GainTimeout(RuntimeError):
    pass


def gain_pair(value):
    try:
        pair = tuple(float(v) for v in value)
    except (TypeError, ValueError, OverflowError):
        return None
    return pair if len(pair) == 2 and all(math.isfinite(v) for v in pair) else None


def control_gains(value):
    """ColourGains is a libcamera float[2]: canonicalize only at this boundary.

    This is control representation, not a claim about sensor gain precision.
    Decimal rounding and an absolute tolerance can accept a previous command.
    """
    pair = gain_pair(value)
    if pair is None or min(pair) <= 0:
        raise ValueError("Expected two positive finite gains")
    try:
        result = struct.unpack('=2f', struct.pack('=2f', *pair))
    except (OverflowError, struct.error) as exc:
        raise ValueError("ColourGains outside float32 range") from exc
    if not all(math.isfinite(v) and v > 0 for v in result):
        raise ValueError("ColourGains outside positive float32 range")
    return result


def gains_match(actual, requested, tolerance=None):
    """Exact float32 control identity; optional legacy tolerance only tightens.

    Never accept an adjacent representable control value. The readback is
    canonicalized too, allowing Python double representations of the same float.
    """
    try:
        return control_gains(actual) == control_gains(requested) and (
            tolerance is None or all(abs(a-b) <= tolerance for a,b in
                                    zip(gain_pair(actual), gain_pair(requested))))
    except ValueError:
        return False


def wait_for_gains(capture, requested, *, tolerance, seconds, frames, timeout,
                   on_frame=None, clock=time.monotonic):
    """Return pixels AND metadata of a confirmed frame, never a separate capture.

    A mismatch resets both the matching-frame count and post-match settling
    clock. The timeout bounds the loop between capture calls; it cannot cancel
    a blocked camera driver. No resubmission of controls while draining frames.
    """
    wanted = gain_pair(requested)
    if wanted is None or min(wanted) <= 0:
        raise ValueError("Expected two positive finite gains")
    if not (math.isfinite(tolerance) and 0 < tolerance
            and math.isfinite(seconds) and seconds >= 0
            and isinstance(frames, int) and frames >= 2
            and math.isfinite(timeout) and timeout > seconds):
        raise ValueError("Invalid gain confirmation settings")
    started = clock()
    deadline = started + timeout
    match_start = None
    matched = seen = 0
    actual = None
    previous_timestamp = None
    while clock() < deadline:
        frame, meta = capture()
        now = clock()
        seen += 1
        actual = gain_pair(meta.get("ColourGains"))
        stamp = meta.get("SensorTimestamp")
        fresh = stamp is None or previous_timestamp is None or stamp > previous_timestamp
        if stamp is not None:
            previous_timestamp = stamp
        ok = fresh and gains_match(actual, wanted, tolerance)
        if ok:
            if match_start is None:
                match_start = now
            matched += 1
        else:
            matched = 0
            match_start = None
        if on_frame is not None:
            on_frame(frame)
        if now >= deadline:
            break
        if matched >= frames and now - match_start >= seconds:
            return frame, meta, {"wait_seconds": now - started,
                                 "discarded_frames": seen - 1,
                                 "matching_frames": matched,
                                 "gain_match_policy": "float32-control-identity"}
    got = "missing/invalid" if actual is None else f"({actual[0]:.6f}, {actual[1]:.6f})"
    raise GainTimeout(
        f"ColourGains did not settle within {timeout:g} s: requested "
        f"({wanted[0]:.6f}, {wanted[1]:.6f}), last readback {got}, "
        f"float32 control identity required (additional tolerance {tolerance:g}); {seen} frames examined")


def roi_text(roi, width, height):
    x0, y0, x1, y1 = roi.rect(width, height)
    return f"{x1-x0} x {y1-y0} pixels at ({x0}, {y0})"


def elapsed_text(seconds):
    minutes, remainder = divmod(float(seconds), 60)
    hours, minutes = divmod(int(minutes), 60)
    return f"{hours:d}:{minutes:02d}:{remainder:06.3f}"


def trial_lines(row):
    lines = [f"Optimal rgain: {row['rgain_opt']:.3f}",
             f"Optimal bgain: {row['bgain_opt']:.3f}"]
    if 'historical_min_distance' in row:
        lines.append(f"Earlier minimum D : {row['historical_min_distance']:.3f}")
    lines.append(f"Final selection D : {row['distance']:.3f}" if 'optimizer_success' in row else f"Measured D        : {row['distance']:.3f}")
    if 'verify_distance' in row:
        lines.append(f"Verification D    : {row['verify_distance']:.3f} (SD {row['verify_distance_std'] or 0:.3f}, N={row['verify_samples']})")
    lines.append(f"Evaluations  : {row['evaluations']}")
    if "optimizer_success" in row:
        state = "Converged" if row["optimizer_success"] else "Not converged"
        lines.append(f"Optimizer    : {state} ({row['optimizer_message']})")
    else:
        lines.append("Method       : Camera auto AWB (not ROI-constrained)")
    return lines + ["", f"Time elapsed: {elapsed_text(row['seconds'])}"]


def summary_lines(trials, red, blue, *, mode, total_seconds):
    distances = sorted(float(t["distance"]) for t in trials)
    n = len(distances)
    mean = sum(distances) / n
    median = (distances[(n-1)//2] + distances[n//2]) / 2
    sem = (math.sqrt(sum((x-mean)**2 for x in distances) / (n-1))
           / math.sqrt(n)) if n > 1 else None
    confidence = red.get('confidence', .95)
    lines = [f"Trials: {n}", f"Mode  : {mode}", f"p     : {confidence:g}",
             "Method: Student's t-distribution (independent normal trials assumed)"]
    if mode == "optimize":
        converged = sum(bool(t.get("optimizer_success")) for t in trials)
        lines += [f"Converged trials: {converged}/{n}"]
        if converged < n:
            lines += ["WARNING: Statistics include selected candidates from non-converged trials."]
    lines += ["", "Selected candidate distances:" if mode == "optimize" else "Measured distances:",
              f"Min   : {distances[0]:.3f}", f"Max   : {distances[-1]:.3f}",
              f"Mean  : {mean:.3f}", f"Median: {median:.3f}",
              "SEM   : " + (f"{sem:.3f}" if sem is not None else "n/a"), ""]
    for name, result in (("rgain", red), ("bgain", blue)):
        ci = result["ci"]
        interval = f"{ci[0]:.3f},{ci[1]:.3f}" if ci is not None else "n/a (one trial)"
        lines.append(f"{name}= {result['mean']:.3f} [{100*confidence:g}% CI: {interval}]")
    return lines + ["", f"Total time elapsed: {elapsed_text(total_seconds)}"]
