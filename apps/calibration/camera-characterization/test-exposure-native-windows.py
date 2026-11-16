#!/usr/bin/env python3
"""
Windows DirectShow native exposure diagnostic.

Purpose:
- Validate Microsoft DirectShow IAMCameraControl exposure mode flags independently
  of the current production helper interpretation.
- Correct SDK constants used here:
    Auto   = 0x1
    Manual = 0x2
- Test manual seed -> AUTO using native DirectShow calls only for exposure mode/value.
- Log ROI MGI, saturated pixel percentage, settle diagnostics, readback raw/flags,
  and run both ascending and descending seed orders.

This script DOES NOT modify production source code.

Expected project layout:
  test-exposure-native-windows.py
  camera_shared/
    backends/
      usb/
        camera_usb_windows.py
"""

from __future__ import annotations

from collections import deque
from datetime import datetime
from pathlib import Path
import csv
import json
import subprocess
import shutil
import time

import cv2
import numpy as np

from camera_shared.backends.usb.camera_usb_windows import (
    _NATIVE_EXPOSURE_PS,
    exposure_ms_to_raw,
    exposure_raw_to_ms,
    get_capture_target,
    get_control_capabilities,
)


PLATFORM = "windows"
OUTPUT_STEM = "exposure-diagnostic-windows"
OUTPUT_CSV = Path(
    f"{OUTPUT_STEM}-{datetime.now().strftime('%Y%m%d-%H%M%S')}.csv"
)

CAMERA = {
    "key": "045e:0772",
    "name": "Microsoft LifeCam Studio",
    "usb_interface": "00",
}

WIDTH = 1920
HEIGHT = 1080
FPS = 30.0
FOURCC = "MJPG"

SEEDS_MS = [
    0.5,
    1,
    2,
    3,
    4,
    5,
    10,
    20,
    50,
    100,
    200,
]

# Run the same seed set both ways to expose possible history/order effects.
RUN_DESCENDING_PASS = True

USE_ROI = True
ROI_WIDTH = 400
ROI_HEIGHT = 400

MANUAL_MIN_SETTLE_S = 0.5
MANUAL_STABLE_WINDOW_S = 1.0
MANUAL_MAX_SETTLE_S = 5.0

AUTO_MIN_SETTLE_S = 2.0
AUTO_STABLE_WINDOW_S = 2.0
AUTO_MAX_SETTLE_S = 15.0

MGI_STABLE_SPAN = 2.0
MEASURE_FRAMES = 10
SATURATION_THRESHOLD = 250

# Microsoft DirectShow IAMCameraControl flags.
DSHOW_AUTO = 0x1
DSHOW_MANUAL = 0x2


def crop_roi(frame):
    if not USE_ROI:
        return frame

    h, w = frame.shape[:2]
    x0 = max(0, (w - ROI_WIDTH) // 2)
    y0 = max(0, (h - ROI_HEIGHT) // 2)
    x1 = min(w, x0 + ROI_WIDTH)
    y1 = min(h, y0 + ROI_HEIGHT)
    return frame[y0:y1, x0:x1]


def read_frame(cap):
    ok, frame = cap.read()
    if not ok or frame is None:
        raise RuntimeError("Camera frame read failed.")
    return frame


def frame_stats(frame):
    roi = crop_roi(frame)
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)

    return {
        "mgi": float(np.mean(gray)),
        "sat_pct": float(
            np.count_nonzero(gray >= SATURATION_THRESHOLD)
            / gray.size
            * 100.0
        ),
    }


def measure_stats(cap, frames=MEASURE_FRAMES):
    mgis = []
    sats = []

    for _ in range(frames):
        stats = frame_stats(read_frame(cap))
        mgis.append(stats["mgi"])
        sats.append(stats["sat_pct"])

    return {
        "mgi": float(np.mean(mgis)),
        "mgi_sd": float(np.std(mgis)),
        "mgi_min": float(np.min(mgis)),
        "mgi_max": float(np.max(mgis)),
        "sat_pct": float(np.mean(sats)),
    }


def settle_mgi(
    cap,
    *,
    label,
    min_settle_s,
    stable_window_s,
    max_settle_s,
    tolerance,
):
    start = time.monotonic()
    history = deque()
    last_bucket = None
    last_mgi = None
    last_span = None

    while True:
        stats = frame_stats(read_frame(cap))
        mgi = stats["mgi"]

        now = time.monotonic()
        elapsed = now - start
        last_mgi = mgi

        history.append((now, mgi))
        cutoff = now - stable_window_s

        while history and history[0][0] < cutoff:
            history.popleft()

        if len(history) >= 2:
            window_duration = history[-1][0] - history[0][0]
        else:
            window_duration = 0.0

        values = [value for _, value in history]
        span = max(values) - min(values) if values else float("inf")
        last_span = span

        bucket = int(elapsed * 2)
        if bucket != last_bucket:
            print(
                f"\r{label}: {elapsed:5.1f} s  "
                f"MGI={mgi:7.2f}  span={span:6.2f}",
                end="",
                flush=True,
            )
            last_bucket = bucket

        stable = (
            elapsed >= min_settle_s
            and window_duration >= stable_window_s * 0.90
            and span <= tolerance
        )

        if stable:
            print("  -> stable")
            return {
                "settled": True,
                "settle_time_s": elapsed,
                "last_mgi": last_mgi,
                "window_span": last_span,
            }

        if elapsed >= max_settle_s:
            print("  -> timeout")
            return {
                "settled": False,
                "settle_time_s": elapsed,
                "last_mgi": last_mgi,
                "window_span": last_span,
            }


def build_corrected_native_ps():
    """
    Reuse the project's native DirectShow probe body, but patch ONLY the two
    constants locally in this diagnostic process.

    This intentionally avoids the production wrappers because the 0.5.4
    wrappers interpret the flags in the opposite order.
    """
    manual_old = "const int Manual = 0x1;"
    auto_old = "const int Auto = 0x2;"

    if manual_old not in _NATIVE_EXPOSURE_PS:
        raise RuntimeError(
            "Expected old Manual constant was not found in _NATIVE_EXPOSURE_PS. "
            "The source may already have changed; inspect before running."
        )

    if auto_old not in _NATIVE_EXPOSURE_PS:
        raise RuntimeError(
            "Expected old Auto constant was not found in _NATIVE_EXPOSURE_PS. "
            "The source may already have changed; inspect before running."
        )

    script = _NATIVE_EXPOSURE_PS.replace(
        manual_old,
        "const int Manual = 0x2;",
        1,
    ).replace(
        auto_old,
        "const int Auto = 0x1;",
        1,
    )

    return script


CORRECTED_NATIVE_PS = build_corrected_native_ps()


def native_exposure(capabilities, *, mode, raw=0):
    """
    mode:
      read   -> IAMCameraControl.Get
      manual -> Set(Exposure, raw, Manual=0x2), then Get
      auto   -> Set(Exposure, current_raw, Auto=0x1), then Get
    """
    if mode not in {"read", "manual", "auto"}:
        raise ValueError(f"Invalid mode: {mode}")

    device_path = str(capabilities.get("device_path") or "")
    if not device_path:
        raise RuntimeError("DirectShow device path is unavailable.")

    powershell = shutil.which("powershell") or shutil.which("pwsh")
    if powershell is None:
        raise RuntimeError("PowerShell is unavailable.")

    escaped_path = device_path.replace('"', '""')

    script = (
        CORRECTED_NATIVE_PS
        .replace("__DEVICE_PATH__", escaped_path)
        .replace("__MODE__", mode)
        .replace("__RAW__", str(int(raw)))
    )

    started = time.monotonic()

    result = subprocess.run(
        [
            powershell,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            script,
        ],
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        timeout=15.0,
        check=False,
    )

    elapsed = time.monotonic() - started

    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(
            "Native DirectShow exposure operation failed"
            + (f": {detail}" if detail else ".")
        )

    output = result.stdout.strip().splitlines()
    payload = output[-1].strip() if output else ""

    try:
        data = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"Native DirectShow returned invalid JSON: {payload!r}"
        ) from exc

    hr = int(data.get("hr", -1))
    if hr != 0:
        raise RuntimeError(
            f"Native DirectShow operation failed with HRESULT "
            f"0x{hr & 0xFFFFFFFF:08X}"
        )

    return {
        "hr": hr,
        "raw": int(data["value"]),
        "flags": int(data["flags"]),
        "call_time_s": elapsed,
    }


def quantize_raw(requested_ms, exposure_caps):
    requested_raw = exposure_ms_to_raw(requested_ms)

    raw_min = int(exposure_caps["min"])
    raw_max = int(exposure_caps["max"])
    raw_step = int(exposure_caps.get("step", 1) or 1)

    raw = max(raw_min, min(requested_raw, raw_max))

    raw = (
        raw_min
        + round((raw - raw_min) / raw_step) * raw_step
    )

    raw = max(raw_min, min(raw, raw_max))
    return int(raw)


def run_seed(cap, capabilities, seed_ms, pass_name, order_index):
    exposure_caps = capabilities.get("exposure")
    if not isinstance(exposure_caps, dict):
        raise RuntimeError("Native DirectShow exposure capability is unavailable.")

    requested_raw = quantize_raw(seed_ms, exposure_caps)
    actual_seed_ms = exposure_raw_to_ms(requested_raw)

    print()
    print("=" * 78)
    print(
        f"{pass_name} #{order_index}: requested {seed_ms:g} ms "
        f"-> raw {requested_raw} -> {actual_seed_ms:.6f} ms"
    )
    print("=" * 78)

    before = native_exposure(capabilities, mode="read")

    manual = native_exposure(
        capabilities,
        mode="manual",
        raw=requested_raw,
    )

    if not (manual["flags"] & DSHOW_MANUAL):
        raise RuntimeError(
            f"Manual mode did not stick: flags=0x{manual['flags']:X}"
        )

    if manual["raw"] != requested_raw:
        raise RuntimeError(
            f"Manual raw did not stick: requested {requested_raw}, "
            f"readback {manual['raw']}"
        )

    manual_settle = settle_mgi(
        cap,
        label="Manual settle",
        min_settle_s=MANUAL_MIN_SETTLE_S,
        stable_window_s=MANUAL_STABLE_WINDOW_S,
        max_settle_s=MANUAL_MAX_SETTLE_S,
        tolerance=MGI_STABLE_SPAN,
    )

    manual_stats = measure_stats(cap)

    auto_before = native_exposure(capabilities, mode="read")

    auto = native_exposure(
        capabilities,
        mode="auto",
    )

    if not (auto["flags"] & DSHOW_AUTO):
        raise RuntimeError(
            f"AUTO mode did not stick: flags=0x{auto['flags']:X}"
        )

    auto_settle = settle_mgi(
        cap,
        label="Auto settle  ",
        min_settle_s=AUTO_MIN_SETTLE_S,
        stable_window_s=AUTO_STABLE_WINDOW_S,
        max_settle_s=AUTO_MAX_SETTLE_S,
        tolerance=MGI_STABLE_SPAN,
    )

    auto_stats = measure_stats(cap)
    auto_after = native_exposure(capabilities, mode="read")

    print(
        f"Manual: raw={manual['raw']}, flags=0x{manual['flags']:X}, "
        f"MGI={manual_stats['mgi']:.2f}, "
        f"sat={manual_stats['sat_pct']:.2f} %, "
        f"settled={'yes' if manual_settle['settled'] else 'no'}"
    )

    print(
        f"Auto:   raw={auto_after['raw']}, flags=0x{auto_after['flags']:X}, "
        f"MGI={auto_stats['mgi']:.2f}, "
        f"sat={auto_stats['sat_pct']:.2f} %, "
        f"settled={'yes' if auto_settle['settled'] else 'no'}"
    )

    return {
        "platform": PLATFORM,
        "pass": pass_name,
        "order_index": order_index,
        "timestamp": datetime.now().isoformat(timespec="milliseconds"),
        "requested_seed_ms": seed_ms,
        "requested_raw": requested_raw,
        "quantized_seed_ms": actual_seed_ms,

        "before_raw": before["raw"],
        "before_flags": before["flags"],

        "manual_requested_flag": DSHOW_MANUAL,
        "manual_hr": manual["hr"],
        "manual_raw_readback": manual["raw"],
        "manual_flags_readback": manual["flags"],
        "manual_call_time_s": manual["call_time_s"],
        "manual_mgi": manual_stats["mgi"],
        "manual_mgi_sd": manual_stats["mgi_sd"],
        "manual_mgi_min": manual_stats["mgi_min"],
        "manual_mgi_max": manual_stats["mgi_max"],
        "manual_sat_pct": manual_stats["sat_pct"],
        "manual_settled": manual_settle["settled"],
        "manual_settle_s": manual_settle["settle_time_s"],
        "manual_window_span": manual_settle["window_span"],

        "auto_pre_raw": auto_before["raw"],
        "auto_pre_flags": auto_before["flags"],
        "auto_requested_flag": DSHOW_AUTO,
        "auto_hr": auto["hr"],
        "auto_immediate_raw_readback": auto["raw"],
        "auto_immediate_flags_readback": auto["flags"],
        "auto_call_time_s": auto["call_time_s"],
        "auto_final_raw_readback": auto_after["raw"],
        "auto_final_flags_readback": auto_after["flags"],
        "auto_mgi": auto_stats["mgi"],
        "auto_mgi_sd": auto_stats["mgi_sd"],
        "auto_mgi_min": auto_stats["mgi_min"],
        "auto_mgi_max": auto_stats["mgi_max"],
        "auto_sat_pct": auto_stats["sat_pct"],
        "auto_settled": auto_settle["settled"],
        "auto_settle_s": auto_settle["settle_time_s"],
        "auto_window_span": auto_settle["window_span"],
    }


def save_csv(results):
    if not results:
        return

    with OUTPUT_CSV.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(results[0].keys()))
        writer.writeheader()
        writer.writerows(results)


def main():
    print("Windows DirectShow native exposure diagnostic")
    print("=" * 78)
    print("Independent constants used by THIS diagnostic:")
    print(f"  AUTO   = 0x{DSHOW_AUTO:X}")
    print(f"  MANUAL = 0x{DSHOW_MANUAL:X}")
    print()
    print("Production source is not modified.")

    target = get_capture_target(CAMERA)
    if not target:
        raise RuntimeError("Selected LifeCam was not found.")

    capabilities = get_control_capabilities(CAMERA)
    exposure_caps = capabilities.get("exposure")

    if not isinstance(exposure_caps, dict):
        raise RuntimeError("Exposure capability was not reported.")

    print()
    print(
        "Native exposure range:"
        f" min={exposure_caps.get('min')},"
        f" max={exposure_caps.get('max')},"
        f" step={exposure_caps.get('step')},"
        f" default={exposure_caps.get('default')}"
    )

    print(f"Device path: {capabilities.get('device_path')}")
    print(f"OpenCV index: {target.get('index')}")

    cap = cv2.VideoCapture(
        int(target["index"]),
        cv2.CAP_DSHOW,
    )

    if not cap.isOpened():
        raise RuntimeError("Unable to open selected camera through DirectShow.")

    results = []

    try:
        cap.set(
            cv2.CAP_PROP_FOURCC,
            cv2.VideoWriter_fourcc(*FOURCC),
        )
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, WIDTH)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, HEIGHT)
        cap.set(cv2.CAP_PROP_FPS, FPS)

        actual_fourcc = int(cap.get(cv2.CAP_PROP_FOURCC))
        fourcc_text = "".join(
            chr((actual_fourcc >> (8 * i)) & 0xFF)
            for i in range(4)
        )

        print()
        print(
            "Capture:"
            f" {cap.get(cv2.CAP_PROP_FRAME_WIDTH):g}"
            f" x {cap.get(cv2.CAP_PROP_FRAME_HEIGHT):g},"
            f" {cap.get(cv2.CAP_PROP_FPS):g} fps,"
            f" {fourcc_text}"
        )
        print(
            "MGI source:",
            f"center ROI {ROI_WIDTH}x{ROI_HEIGHT}" if USE_ROI else "full frame",
        )
        print(f"Output: {OUTPUT_CSV}")

        print()
        print("Camera warm-up...")
        warmup_start = time.monotonic()
        while time.monotonic() - warmup_start < 2.0:
            read_frame(cap)

        passes = [("ascending", SEEDS_MS)]
        if RUN_DESCENDING_PASS:
            passes.append(("descending", list(reversed(SEEDS_MS))))

        for pass_name, seeds in passes:
            print()
            print("#" * 78)
            print(f"PASS: {pass_name}")
            print("#" * 78)

            for index, seed_ms in enumerate(seeds, start=1):
                row = run_seed(
                    cap,
                    capabilities,
                    seed_ms,
                    pass_name,
                    index,
                )
                results.append(row)

                # Persist after every seed so a later failure does not lose the run.
                save_csv(results)

        print()
        print("=" * 78)
        print("SUMMARY")
        print("=" * 78)

        for row in results:
            print(
                f"{row['pass']:10s} "
                f"{row['requested_seed_ms']:7g} ms -> "
                f"manual MGI {row['manual_mgi']:7.2f}, "
                f"AUTO MGI {row['auto_mgi']:7.2f}, "
                f"manual flags 0x{row['manual_flags_readback']:X}, "
                f"AUTO flags 0x{row['auto_final_flags_readback']:X}"
            )

        print()
        print(f"Results saved: {OUTPUT_CSV}")

    finally:
        cap.release()


if __name__ == "__main__":
    main()
