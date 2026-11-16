#!/usr/bin/env python3
"""
Linux/V4L2 C920 exposure-vs-FPS matrix test.

Purpose
-------
Test whether the known suspicious short exposure values on Logitech C920
(especially raw 3, 6, 8 -> 0.3, 0.6, 0.8 ms) depend on capture FPS.

For each capture FPS:
  - open 1920x1080 MJPG stream
  - force manual exposure
  - test short exposure values
  - continuously drain frames during a fixed wait
  - measure actual delivered FPS during that wait
  - measure 20 fresh frames after the wait
  - run both ascending and descending exposure passes

Outputs
-------
1) summary CSV: one row per FPS / pass / exposure
2) frames CSV: per-frame measurements for all sample frames

No production source files are modified.
"""

import csv
import subprocess
import time
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

DEVICE = "/dev/video0"
DEVICE_INDEX = 0

WIDTH = 1920
HEIGHT = 1080
FOURCC = "MJPG"

FPS_LEVELS = [30.0, 20.0, 15.0, 10.0, 7.5]

AUTO_EXPOSURE_CTRL = "auto_exposure"
EXPOSURE_CTRL = "exposure_time_absolute"

V4L2_MANUAL = 1
EXPOSURE_UNIT_MS = 0.1

EXPOSURES_MS = [0.2, 0.3, 0.4, 0.5, 0.6, 0.8, 1.0]

# Long enough to prove that a value is stable, but also used to estimate
# the real delivered frame rate under each exposure setting.
WAIT_S = 10.0

SAMPLE_FRAMES = 20

ROI_W = 400
ROI_H = 400

OUTPUT_STEM = "exposure-fps-matrix-linux-c920"


# ---------------------------------------------------------------------------
# V4L2 helpers
# ---------------------------------------------------------------------------

def run_v4l2(*args):
    cmd = ["v4l2-ctl", "-d", DEVICE, *args]
    t0 = time.perf_counter()

    p = subprocess.run(
        cmd,
        text=True,
        capture_output=True,
        check=False,
    )

    elapsed = time.perf_counter() - t0

    if p.returncode != 0:
        raise RuntimeError(
            "Command failed:\n"
            + " ".join(cmd)
            + "\n\n"
            + (p.stderr.strip() or p.stdout.strip())
        )

    return p.stdout.strip(), elapsed


def set_ctrl(name, value):
    _, elapsed = run_v4l2("-c", f"{name}={value}")
    return elapsed


def get_ctrl(name):
    out, elapsed = run_v4l2("-C", name)

    # Examples:
    #   exposure_time_absolute: 3
    #   auto_exposure: 3 (Aperture Priority Mode)
    try:
        rhs = out.rsplit(":", 1)[1].strip()
        value = int(rhs.split()[0])
    except Exception as exc:
        raise RuntimeError(
            f"Could not parse control readback: {out!r}"
        ) from exc

    return value, elapsed


def ms_to_raw(ms):
    return int(round(ms / EXPOSURE_UNIT_MS))


def raw_to_ms(raw):
    return raw * EXPOSURE_UNIT_MS


# ---------------------------------------------------------------------------
# Capture / measurement helpers
# ---------------------------------------------------------------------------

def fourcc_text(value):
    value = int(value)
    return "".join(
        chr((value >> (8 * i)) & 0xFF)
        for i in range(4)
    )


def open_camera(requested_fps):
    cap = cv2.VideoCapture(DEVICE_INDEX, cv2.CAP_V4L2)

    if not cap.isOpened():
        raise RuntimeError(
            f"Could not open camera index {DEVICE_INDEX}"
        )

    cap.set(cv2.CAP_PROP_FRAME_WIDTH, WIDTH)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, HEIGHT)
    cap.set(
        cv2.CAP_PROP_FOURCC,
        cv2.VideoWriter_fourcc(*FOURCC),
    )
    cap.set(cv2.CAP_PROP_FPS, requested_fps)

    time.sleep(0.25)

    actual_w = int(round(cap.get(cv2.CAP_PROP_FRAME_WIDTH)))
    actual_h = int(round(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)))
    actual_fps = float(cap.get(cv2.CAP_PROP_FPS))
    actual_fourcc = fourcc_text(
        cap.get(cv2.CAP_PROP_FOURCC)
    )

    print(
        f"Capture requested: "
        f"{WIDTH} x {HEIGHT}, {requested_fps:g} fps, {FOURCC}"
    )
    print(
        f"Capture actual:    "
        f"{actual_w} x {actual_h}, "
        f"{actual_fps:g} fps, {actual_fourcc}"
    )

    return (
        cap,
        actual_w,
        actual_h,
        actual_fps,
        actual_fourcc,
    )


def center_roi(frame):
    h, w = frame.shape[:2]

    rw = min(ROI_W, w)
    rh = min(ROI_H, h)

    x0 = (w - rw) // 2
    y0 = (h - rh) // 2

    return frame[
        y0:y0 + rh,
        x0:x0 + rw,
    ]


def measure_frame(frame):
    roi = center_roi(frame)

    if roi.ndim == 3:
        gray = cv2.cvtColor(
            roi,
            cv2.COLOR_BGR2GRAY,
        )
    else:
        gray = roi

    mgi = float(np.mean(gray))
    sd = float(np.std(gray))
    minv = int(np.min(gray))
    maxv = int(np.max(gray))

    sat_pct = float(
        np.count_nonzero(gray >= 254)
        * 100.0
        / gray.size
    )

    return mgi, sd, minv, maxv, sat_pct


def drain_for(cap, seconds):
    """
    Continuously read for a fixed time.

    Returns:
      successful frame count,
      read failures,
      elapsed seconds,
      measured delivered FPS.
    """
    start = time.perf_counter()
    deadline = start + seconds

    frames = 0
    failures = 0

    while time.perf_counter() < deadline:
        ok, _ = cap.read()

        if ok:
            frames += 1
        else:
            failures += 1
            time.sleep(0.01)

    elapsed = time.perf_counter() - start

    measured_fps = (
        frames / elapsed
        if elapsed > 0
        else float("nan")
    )

    return (
        frames,
        failures,
        elapsed,
        measured_fps,
    )


def collect_samples(cap, n):
    samples = []
    failures = 0

    while len(samples) < n:
        ok, frame = cap.read()

        if not ok:
            failures += 1

            if failures > 100:
                raise RuntimeError(
                    "Too many frame read failures"
                )

            continue

        mgi, sd, minv, maxv, sat_pct = measure_frame(
            frame
        )

        samples.append(
            {
                "sample_index": len(samples) + 1,
                "mgi": mgi,
                "mgi_sd": sd,
                "mgi_min": minv,
                "mgi_max": maxv,
                "sat_pct": sat_pct,
            }
        )

    return samples, failures


# ---------------------------------------------------------------------------
# Main test
# ---------------------------------------------------------------------------

def main():
    stamp = datetime.now().strftime(
        "%Y%m%d-%H%M%S"
    )

    summary_path = Path(
        f"{OUTPUT_STEM}-{stamp}-summary.csv"
    )

    frames_path = Path(
        f"{OUTPUT_STEM}-{stamp}-frames.csv"
    )

    print(
        "Linux V4L2 C920 exposure-vs-FPS matrix test"
    )
    print("=" * 78)
    print(f"DEVICE: {DEVICE}")
    print(f"OpenCV index: {DEVICE_INDEX}")
    print(
        f"Mode: {WIDTH} x {HEIGHT}, "
        f"{FOURCC}"
    )
    print(
        "FPS levels: "
        + ", ".join(f"{x:g}" for x in FPS_LEVELS)
    )
    print(
        "Exposure sequence: "
        + ", ".join(
            f"{x:g} ms"
            for x in EXPOSURES_MS
        )
    )
    print(f"Fixed wait: {WAIT_S:g} s")
    print(f"Sample frames: {SAMPLE_FRAMES}")
    print()

    summary_fields = [
        "platform",
        "camera",
        "requested_fps",
        "opencv_reported_fps",
        "pass",
        "order_index",
        "timestamp",
        "requested_ms",
        "requested_raw",
        "quantized_ms",
        "before_mode",
        "before_raw",
        "manual_mode_readback",
        "exposure_raw_readback",
        "exposure_ms_readback",
        "manual_mode_set_call_s",
        "exposure_set_call_s",
        "fixed_wait_target_s",
        "fixed_wait_actual_s",
        "drain_frames",
        "drain_failures",
        "measured_stream_fps",
        "fps_ratio_to_requested",
        "sample_frames",
        "sample_read_failures",
        "mgi_mean",
        "mgi_sd_across_frames",
        "mgi_min_across_frames",
        "mgi_max_across_frames",
        "sat_pct_mean",
        "sat_pct_max",
        "actual_width",
        "actual_height",
        "actual_fourcc",
    ]

    frame_fields = [
        "platform",
        "camera",
        "requested_fps",
        "pass",
        "order_index",
        "requested_ms",
        "requested_raw",
        "sample_index",
        "mgi",
        "mgi_sd",
        "mgi_min",
        "mgi_max",
        "sat_pct",
    ]

    with summary_path.open(
        "w",
        newline="",
        encoding="utf-8",
    ) as fs, frames_path.open(
        "w",
        newline="",
        encoding="utf-8",
    ) as ff:

        sw = csv.DictWriter(
            fs,
            fieldnames=summary_fields,
        )

        fw = csv.DictWriter(
            ff,
            fieldnames=frame_fields,
        )

        sw.writeheader()
        fw.writeheader()

        for requested_fps in FPS_LEVELS:
            print()
            print("=" * 78)
            print(
                f"FPS LEVEL: {requested_fps:g}"
            )
            print("=" * 78)

            cap = None

            try:
                (
                    cap,
                    actual_w,
                    actual_h,
                    actual_fps,
                    actual_fourcc,
                ) = open_camera(requested_fps)

                print("Camera warm-up: 2 s")
                drain_for(cap, 2.0)

                passes = [
                    (
                        "ascending",
                        EXPOSURES_MS,
                    ),
                    (
                        "descending",
                        list(
                            reversed(
                                EXPOSURES_MS
                            )
                        ),
                    ),
                ]

                for pass_name, values in passes:
                    print()
                    print("#" * 78)
                    print(
                        f"FPS {requested_fps:g} - "
                        f"PASS: {pass_name}"
                    )
                    print("#" * 78)

                    for order_index, requested_ms in enumerate(
                        values,
                        start=1,
                    ):
                        raw = ms_to_raw(
                            requested_ms
                        )

                        quantized_ms = raw_to_ms(
                            raw
                        )

                        print()
                        print(
                            f"{pass_name} #{order_index}: "
                            f"{requested_ms:g} ms "
                            f"-> raw {raw} "
                            f"-> {quantized_ms:.3f} ms"
                        )

                        before_mode, _ = get_ctrl(
                            AUTO_EXPOSURE_CTRL
                        )

                        before_raw, _ = get_ctrl(
                            EXPOSURE_CTRL
                        )

                        mode_set_s = set_ctrl(
                            AUTO_EXPOSURE_CTRL,
                            V4L2_MANUAL,
                        )

                        exposure_set_s = set_ctrl(
                            EXPOSURE_CTRL,
                            raw,
                        )

                        mode_rb, _ = get_ctrl(
                            AUTO_EXPOSURE_CTRL
                        )

                        raw_rb, _ = get_ctrl(
                            EXPOSURE_CTRL
                        )

                        print(
                            f"  readback: "
                            f"mode={mode_rb}, "
                            f"raw={raw_rb}, "
                            f"{raw_to_ms(raw_rb):.3f} ms"
                        )

                        print(
                            f"  drain for "
                            f"{WAIT_S:g} s..."
                        )

                        (
                            drain_frames,
                            drain_failures,
                            drain_elapsed,
                            measured_fps,
                        ) = drain_for(
                            cap,
                            WAIT_S,
                        )

                        samples, sample_failures = (
                            collect_samples(
                                cap,
                                SAMPLE_FRAMES,
                            )
                        )

                        mgis = np.array(
                            [
                                s["mgi"]
                                for s in samples
                            ],
                            dtype=float,
                        )

                        sats = np.array(
                            [
                                s["sat_pct"]
                                for s in samples
                            ],
                            dtype=float,
                        )

                        mgi_mean = float(
                            np.mean(mgis)
                        )

                        mgi_sd_frames = float(
                            np.std(mgis)
                        )

                        mgi_min_frames = float(
                            np.min(mgis)
                        )

                        mgi_max_frames = float(
                            np.max(mgis)
                        )

                        sat_mean = float(
                            np.mean(sats)
                        )

                        sat_max = float(
                            np.max(sats)
                        )

                        fps_ratio = (
                            measured_fps
                            / requested_fps
                            if requested_fps > 0
                            else float("nan")
                        )

                        print(
                            f"  delivered: "
                            f"{measured_fps:.3f} fps "
                            f"({fps_ratio * 100:.1f}% "
                            f"of requested)"
                        )

                        print(
                            f"  MGI={mgi_mean:.3f} "
                            f"(frame SD="
                            f"{mgi_sd_frames:.3f}, "
                            f"range "
                            f"{mgi_min_frames:.3f}.."
                            f"{mgi_max_frames:.3f}), "
                            f"sat={sat_mean:.3f}%"
                        )

                        row = {
                            "platform": "linux",
                            "camera": "Logitech C920",
                            "requested_fps": requested_fps,
                            "opencv_reported_fps": actual_fps,
                            "pass": pass_name,
                            "order_index": order_index,
                            "timestamp": (
                                datetime.now()
                                .isoformat(
                                    timespec="milliseconds"
                                )
                            ),
                            "requested_ms": requested_ms,
                            "requested_raw": raw,
                            "quantized_ms": quantized_ms,
                            "before_mode": before_mode,
                            "before_raw": before_raw,
                            "manual_mode_readback": mode_rb,
                            "exposure_raw_readback": raw_rb,
                            "exposure_ms_readback": raw_to_ms(
                                raw_rb
                            ),
                            "manual_mode_set_call_s": mode_set_s,
                            "exposure_set_call_s": exposure_set_s,
                            "fixed_wait_target_s": WAIT_S,
                            "fixed_wait_actual_s": drain_elapsed,
                            "drain_frames": drain_frames,
                            "drain_failures": drain_failures,
                            "measured_stream_fps": measured_fps,
                            "fps_ratio_to_requested": fps_ratio,
                            "sample_frames": len(samples),
                            "sample_read_failures": sample_failures,
                            "mgi_mean": mgi_mean,
                            "mgi_sd_across_frames": mgi_sd_frames,
                            "mgi_min_across_frames": mgi_min_frames,
                            "mgi_max_across_frames": mgi_max_frames,
                            "sat_pct_mean": sat_mean,
                            "sat_pct_max": sat_max,
                            "actual_width": actual_w,
                            "actual_height": actual_h,
                            "actual_fourcc": actual_fourcc,
                        }

                        sw.writerow(row)
                        fs.flush()

                        for sample in samples:
                            fw.writerow(
                                {
                                    "platform": "linux",
                                    "camera": "Logitech C920",
                                    "requested_fps": requested_fps,
                                    "pass": pass_name,
                                    "order_index": order_index,
                                    "requested_ms": requested_ms,
                                    "requested_raw": raw,
                                    **sample,
                                }
                            )

                        ff.flush()

            finally:
                if cap is not None:
                    cap.release()

                # Let USB/UVC settle before opening next mode.
                time.sleep(0.5)

    print()
    print("Done.")
    print(f"Summary CSV: {summary_path}")
    print(f"Frame CSV:   {frames_path}")


if __name__ == "__main__":
    main()
