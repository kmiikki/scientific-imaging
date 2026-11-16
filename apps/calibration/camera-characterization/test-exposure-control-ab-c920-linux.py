#!/usr/bin/env python3
"""
Logitech C920 Linux/V4L2 short-exposure control A/B test.

Purpose
-------
Map raw exposure values 1..20 while changing one potentially interacting
camera control at a time:

  1) power_line_frequency
  2) exposure_dynamic_framerate

The test is designed to answer whether the known bad C920 short-exposure
values (e.g. raw 3, 6, 8) depend on flicker-control or dynamic-framerate state.

Principles
----------
- 1920x1080 MJPG @ 30 fps
- manual exposure
- raw exposure sweep 1..20 (0.1..2.0 ms)
- one control factor changed at a time relative to the startup baseline
- ascending + deterministic randomized pass
- continuous frame draining during fixed wait
- delivered FPS measured from successful reads
- MGI + saturation measured from fresh frames
- full control snapshot stored in every summary row
- original control values restored at exit when possible

No production source files are modified.
"""

import csv
import random
import re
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
FPS = 30.0
FOURCC = "MJPG"

AUTO_EXPOSURE_CTRL = "auto_exposure"
EXPOSURE_CTRL = "exposure_time_absolute"
POWER_LINE_CTRL = "power_line_frequency"
DYNAMIC_FPS_CTRL = "exposure_dynamic_framerate"

V4L2_MANUAL = 1
EXPOSURE_UNIT_MS = 0.1

RAW_VALUES = list(range(1, 21))

# The previous 10 s fixed-wait test already ruled out ordinary settling.
# 3 s is long enough for this comparative matrix while keeping runtime sane.
WAIT_S = 3.0
SAMPLE_FRAMES = 10

ROI_W = 400
ROI_H = 400

RANDOM_SEED = 20261001

OUTPUT_STEM = "exposure-control-ab-linux-c920"


# ---------------------------------------------------------------------------
# Generic V4L2 helpers
# ---------------------------------------------------------------------------

def run_cmd(cmd):
    t0 = time.perf_counter()
    p = subprocess.run(
        cmd,
        text=True,
        capture_output=True,
        check=False,
    )
    elapsed = time.perf_counter() - t0
    return p, elapsed


def run_v4l2(*args, check=True):
    cmd = ["v4l2-ctl", "-d", DEVICE, *args]
    p, elapsed = run_cmd(cmd)

    if check and p.returncode != 0:
        raise RuntimeError(
            "Command failed:\n"
            + " ".join(cmd)
            + "\n\n"
            + (p.stderr.strip() or p.stdout.strip())
        )

    return p.stdout.strip(), elapsed, p.returncode, p.stderr.strip()


def parse_first_int_after_colon(text):
    rhs = text.rsplit(":", 1)[1].strip()
    m = re.match(r"[-+]?\d+", rhs)
    if not m:
        raise ValueError(f"No integer value found in {text!r}")
    return int(m.group(0))


def control_exists(name):
    out, _, rc, _ = run_v4l2("-C", name, check=False)
    return rc == 0 and ":" in out


def get_ctrl(name):
    out, elapsed, rc, err = run_v4l2("-C", name, check=False)
    if rc != 0:
        raise RuntimeError(
            f"Could not read control {name!r}: {err or out}"
        )
    try:
        value = parse_first_int_after_colon(out)
    except Exception as exc:
        raise RuntimeError(
            f"Could not parse control readback: {out!r}"
        ) from exc
    return value, elapsed, out


def set_ctrl(name, value):
    out, elapsed, rc, err = run_v4l2(
        "-c", f"{name}={value}", check=False
    )
    if rc != 0:
        raise RuntimeError(
            f"Could not set {name}={value}: {err or out}"
        )
    return elapsed


def list_controls():
    out, _, _, _ = run_v4l2("-L", check=False)
    return out


def get_kernel_version():
    p, _ = run_cmd(["uname", "-r"])
    return p.stdout.strip()


def get_usb_identity():
    # Best-effort: enough provenance for the CSV header/rows.
    out, _, _, _ = run_v4l2("--all", check=False)
    vid_pid = ""
    card = ""
    driver = ""

    for line in out.splitlines():
        s = line.strip()
        if s.startswith("Card type"):
            card = s.split(":", 1)[1].strip()
        elif s.startswith("Driver name"):
            driver = s.split(":", 1)[1].strip()
        elif "Bus info" in s:
            # usually usb-...
            pass

    # lsusb is best effort only.
    p, _ = run_cmd(["lsusb"])
    for line in p.stdout.splitlines():
        if "Logitech" in line and ("C920" in line or "HD Pro Webcam" in line):
            m = re.search(r"ID\s+([0-9a-fA-F]{4}:[0-9a-fA-F]{4})", line)
            if m:
                vid_pid = m.group(1).lower()
                break

    return card, driver, vid_pid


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


def open_camera():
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
    cap.set(cv2.CAP_PROP_FPS, FPS)

    time.sleep(0.25)

    actual_w = int(round(cap.get(cv2.CAP_PROP_FRAME_WIDTH)))
    actual_h = int(round(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)))
    actual_fps = float(cap.get(cv2.CAP_PROP_FPS))
    actual_fourcc = fourcc_text(
        cap.get(cv2.CAP_PROP_FOURCC)
    )

    print(
        f"Capture: {actual_w} x {actual_h}, "
        f"{actual_fps:g} fps, {actual_fourcc}"
    )

    return cap, actual_w, actual_h, actual_fps, actual_fourcc


def center_roi(frame):
    h, w = frame.shape[:2]
    rw = min(ROI_W, w)
    rh = min(ROI_H, h)
    x0 = (w - rw) // 2
    y0 = (h - rh) // 2
    return frame[y0:y0 + rh, x0:x0 + rw]


def measure_frame(frame):
    roi = center_roi(frame)

    if roi.ndim == 3:
        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    else:
        gray = roi

    mgi = float(np.mean(gray))
    sd = float(np.std(gray))
    minv = int(np.min(gray))
    maxv = int(np.max(gray))
    sat_pct = float(
        np.count_nonzero(gray >= 254) * 100.0 / gray.size
    )

    return mgi, sd, minv, maxv, sat_pct


def drain_for(cap, seconds):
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
    delivered_fps = frames / elapsed if elapsed > 0 else float("nan")

    return frames, failures, elapsed, delivered_fps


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

        mgi, sd, minv, maxv, sat_pct = measure_frame(frame)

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
# Test-case construction
# ---------------------------------------------------------------------------

def make_test_cases(baseline_plf, baseline_dyn, have_plf, have_dyn):
    """
    Change one factor at a time relative to startup baseline.
    """
    cases = []

    cases.append(
        {
            "case": "baseline",
            "factor": "baseline",
            "power_line_frequency": baseline_plf if have_plf else None,
            "exposure_dynamic_framerate": baseline_dyn if have_dyn else None,
        }
    )

    if have_plf:
        for value, label in [
            (0, "plf_disabled"),
            (1, "plf_50hz"),
            (2, "plf_60hz"),
        ]:
            cases.append(
                {
                    "case": label,
                    "factor": "power_line_frequency",
                    "power_line_frequency": value,
                    "exposure_dynamic_framerate": baseline_dyn if have_dyn else None,
                }
            )

    if have_dyn:
        for value, label in [
            (0, "dynamic_fps_off"),
            (1, "dynamic_fps_on"),
        ]:
            cases.append(
                {
                    "case": label,
                    "factor": "exposure_dynamic_framerate",
                    "power_line_frequency": baseline_plf if have_plf else None,
                    "exposure_dynamic_framerate": value,
                }
            )

    # Remove exact duplicates while preserving order.
    unique = []
    seen = set()
    for c in cases:
        key = (
            c["power_line_frequency"],
            c["exposure_dynamic_framerate"],
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(c)

    return unique


def apply_case(case, have_plf, have_dyn):
    if have_plf and case["power_line_frequency"] is not None:
        set_ctrl(
            POWER_LINE_CTRL,
            case["power_line_frequency"],
        )

    if have_dyn and case["exposure_dynamic_framerate"] is not None:
        set_ctrl(
            DYNAMIC_FPS_CTRL,
            case["exposure_dynamic_framerate"],
        )

    # Always reassert manual exposure after changing related controls.
    set_ctrl(AUTO_EXPOSURE_CTRL, V4L2_MANUAL)

    # Read back actual state.
    plf_rb = (
        get_ctrl(POWER_LINE_CTRL)[0]
        if have_plf
        else None
    )
    dyn_rb = (
        get_ctrl(DYNAMIC_FPS_CTRL)[0]
        if have_dyn
        else None
    )
    mode_rb = get_ctrl(AUTO_EXPOSURE_CTRL)[0]

    return plf_rb, dyn_rb, mode_rb


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")

    summary_path = Path(
        f"{OUTPUT_STEM}-{stamp}-summary.csv"
    )
    frames_path = Path(
        f"{OUTPUT_STEM}-{stamp}-frames.csv"
    )
    controls_path = Path(
        f"{OUTPUT_STEM}-{stamp}-controls.txt"
    )

    print("C920 Linux/V4L2 exposure control A/B test")
    print("=" * 78)
    print(f"DEVICE: {DEVICE}")
    print(f"OpenCV index: {DEVICE_INDEX}")
    print(f"Capture request: {WIDTH} x {HEIGHT}, {FPS:g} fps, {FOURCC}")
    print(f"Raw exposure values: {RAW_VALUES[0]}..{RAW_VALUES[-1]}")
    print(f"Exposure range: {raw_to_ms(RAW_VALUES[0]):.1f}..{raw_to_ms(RAW_VALUES[-1]):.1f} ms")
    print(f"Fixed wait: {WAIT_S:g} s")
    print(f"Sample frames: {SAMPLE_FRAMES}")
    print(f"Random seed: {RANDOM_SEED}")
    print()

    controls_text = list_controls()
    controls_path.write_text(
        f"Kernel: {get_kernel_version()}\n\n"
        f"v4l2-ctl -L:\n{controls_text}\n",
        encoding="utf-8",
    )

    card, driver, vid_pid = get_usb_identity()

    have_plf = control_exists(POWER_LINE_CTRL)
    have_dyn = control_exists(DYNAMIC_FPS_CTRL)

    baseline_mode = get_ctrl(AUTO_EXPOSURE_CTRL)[0]
    baseline_exp = get_ctrl(EXPOSURE_CTRL)[0]
    baseline_plf = (
        get_ctrl(POWER_LINE_CTRL)[0]
        if have_plf
        else None
    )
    baseline_dyn = (
        get_ctrl(DYNAMIC_FPS_CTRL)[0]
        if have_dyn
        else None
    )

    print("Startup control state:")
    print(f"  auto_exposure: {baseline_mode}")
    print(f"  exposure_time_absolute: {baseline_exp}")
    print(f"  power_line_frequency: {baseline_plf if have_plf else 'not available'}")
    print(f"  exposure_dynamic_framerate: {baseline_dyn if have_dyn else 'not available'}")
    print()

    cases = make_test_cases(
        baseline_plf,
        baseline_dyn,
        have_plf,
        have_dyn,
    )

    print("Test cases:")
    for c in cases:
        print(
            f"  {c['case']}: "
            f"PLF={c['power_line_frequency']}, "
            f"dynamic_fps={c['exposure_dynamic_framerate']}"
        )
    print()

    rng = random.Random(RANDOM_SEED)
    randomized_raws = RAW_VALUES.copy()
    rng.shuffle(randomized_raws)

    passes = [
        ("ascending", RAW_VALUES),
        ("randomized", randomized_raws),
    ]

    summary_fields = [
        "platform",
        "camera",
        "vid_pid",
        "kernel",
        "case",
        "factor",
        "power_line_frequency_requested",
        "power_line_frequency_readback",
        "exposure_dynamic_framerate_requested",
        "exposure_dynamic_framerate_readback",
        "pass",
        "order_index",
        "timestamp",
        "requested_raw",
        "requested_ms",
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
        "opencv_reported_fps",
        "actual_fourcc",
    ]

    frame_fields = [
        "platform",
        "camera",
        "case",
        "pass",
        "order_index",
        "requested_raw",
        "requested_ms",
        "sample_index",
        "mgi",
        "mgi_sd",
        "mgi_min",
        "mgi_max",
        "sat_pct",
    ]

    cap = None

    try:
        cap, actual_w, actual_h, actual_fps, actual_fourcc = open_camera()

        print("Camera warm-up: 2 s")
        drain_for(cap, 2.0)

        with summary_path.open(
            "w", newline="", encoding="utf-8"
        ) as fs, frames_path.open(
            "w", newline="", encoding="utf-8"
        ) as ff:

            sw = csv.DictWriter(fs, fieldnames=summary_fields)
            fw = csv.DictWriter(ff, fieldnames=frame_fields)
            sw.writeheader()
            fw.writeheader()

            for case_index, case in enumerate(cases, start=1):
                print()
                print("=" * 78)
                print(
                    f"CASE {case_index}/{len(cases)}: "
                    f"{case['case']}"
                )
                print("=" * 78)

                plf_rb, dyn_rb, mode_rb = apply_case(
                    case,
                    have_plf,
                    have_dyn,
                )

                print(
                    f"Control readback: "
                    f"manual={mode_rb}, "
                    f"PLF={plf_rb}, "
                    f"dynamic_fps={dyn_rb}"
                )

                # Give changed control state a short stabilization period.
                drain_for(cap, 1.0)

                for pass_name, raw_sequence in passes:
                    print()
                    print("#" * 78)
                    print(
                        f"{case['case']} - PASS: {pass_name}"
                    )
                    print("#" * 78)

                    for order_index, raw in enumerate(
                        raw_sequence,
                        start=1,
                    ):
                        requested_ms = raw_to_ms(raw)

                        before_mode = get_ctrl(
                            AUTO_EXPOSURE_CTRL
                        )[0]
                        before_raw = get_ctrl(
                            EXPOSURE_CTRL
                        )[0]

                        mode_set_s = set_ctrl(
                            AUTO_EXPOSURE_CTRL,
                            V4L2_MANUAL,
                        )
                        exposure_set_s = set_ctrl(
                            EXPOSURE_CTRL,
                            raw,
                        )

                        mode_after = get_ctrl(
                            AUTO_EXPOSURE_CTRL
                        )[0]
                        raw_after = get_ctrl(
                            EXPOSURE_CTRL
                        )[0]

                        (
                            drain_frames,
                            drain_failures,
                            drain_elapsed,
                            measured_fps,
                        ) = drain_for(
                            cap,
                            WAIT_S,
                        )

                        samples, sample_failures = collect_samples(
                            cap,
                            SAMPLE_FRAMES,
                        )

                        mgis = np.array(
                            [s["mgi"] for s in samples],
                            dtype=float,
                        )
                        sats = np.array(
                            [s["sat_pct"] for s in samples],
                            dtype=float,
                        )

                        mgi_mean = float(np.mean(mgis))
                        mgi_sd_frames = float(np.std(mgis))
                        mgi_min_frames = float(np.min(mgis))
                        mgi_max_frames = float(np.max(mgis))
                        sat_mean = float(np.mean(sats))
                        sat_max = float(np.max(sats))

                        fps_ratio = (
                            measured_fps / FPS
                            if FPS > 0
                            else float("nan")
                        )

                        # Re-read potentially interacting controls on every row.
                        plf_now = (
                            get_ctrl(POWER_LINE_CTRL)[0]
                            if have_plf
                            else None
                        )
                        dyn_now = (
                            get_ctrl(DYNAMIC_FPS_CTRL)[0]
                            if have_dyn
                            else None
                        )

                        print(
                            f"raw {raw:2d} "
                            f"({requested_ms:3.1f} ms): "
                            f"MGI={mgi_mean:7.3f}, "
                            f"sat={sat_mean:7.3f}%, "
                            f"fps={measured_fps:6.2f}, "
                            f"rb={raw_after}"
                        )

                        row = {
                            "platform": "linux",
                            "camera": card or "Logitech C920",
                            "vid_pid": vid_pid,
                            "kernel": get_kernel_version(),
                            "case": case["case"],
                            "factor": case["factor"],
                            "power_line_frequency_requested": (
                                case["power_line_frequency"]
                                if have_plf
                                else None
                            ),
                            "power_line_frequency_readback": plf_now,
                            "exposure_dynamic_framerate_requested": (
                                case["exposure_dynamic_framerate"]
                                if have_dyn
                                else None
                            ),
                            "exposure_dynamic_framerate_readback": dyn_now,
                            "pass": pass_name,
                            "order_index": order_index,
                            "timestamp": datetime.now().isoformat(
                                timespec="milliseconds"
                            ),
                            "requested_raw": raw,
                            "requested_ms": requested_ms,
                            "before_mode": before_mode,
                            "before_raw": before_raw,
                            "manual_mode_readback": mode_after,
                            "exposure_raw_readback": raw_after,
                            "exposure_ms_readback": raw_to_ms(raw_after),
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
                            "opencv_reported_fps": actual_fps,
                            "actual_fourcc": actual_fourcc,
                        }

                        sw.writerow(row)
                        fs.flush()

                        for sample in samples:
                            fw.writerow(
                                {
                                    "platform": "linux",
                                    "camera": card or "Logitech C920",
                                    "case": case["case"],
                                    "pass": pass_name,
                                    "order_index": order_index,
                                    "requested_raw": raw,
                                    "requested_ms": requested_ms,
                                    **sample,
                                }
                            )
                        ff.flush()

    finally:
        if cap is not None:
            cap.release()

        # Best-effort restoration of startup control state.
        print()
        print("Restoring startup control state...")

        try:
            if have_plf and baseline_plf is not None:
                set_ctrl(POWER_LINE_CTRL, baseline_plf)
                print(f"  power_line_frequency -> {baseline_plf}")
        except Exception as exc:
            print(f"  WARNING: could not restore PLF: {exc}")

        try:
            if have_dyn and baseline_dyn is not None:
                set_ctrl(DYNAMIC_FPS_CTRL, baseline_dyn)
                print(f"  exposure_dynamic_framerate -> {baseline_dyn}")
        except Exception as exc:
            print(f"  WARNING: could not restore dynamic FPS: {exc}")

        try:
            set_ctrl(EXPOSURE_CTRL, baseline_exp)
            print(f"  exposure_time_absolute -> {baseline_exp}")
        except Exception as exc:
            print(f"  WARNING: could not restore exposure: {exc}")

        try:
            set_ctrl(AUTO_EXPOSURE_CTRL, baseline_mode)
            print(f"  auto_exposure -> {baseline_mode}")
        except Exception as exc:
            print(f"  WARNING: could not restore auto_exposure: {exc}")

    print()
    print("Done.")
    print(f"Summary CSV:  {summary_path}")
    print(f"Frames CSV:   {frames_path}")
    print(f"Controls TXT: {controls_path}")


if __name__ == "__main__":
    main()
