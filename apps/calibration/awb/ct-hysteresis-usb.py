#!/usr/bin/env python3
"""
ct-sweep-usb.py

Windows/DirectShow diagnostic CT sweep for USB/UVC cameras.

Purpose
-------
Measure the *effective* white-balance temperature response of a camera without
using the AWB optimizer.  The tool sweeps CT upward and downward while keeping
exposure and gain fixed, then records requested/read-back CT and ROI RGB means.

Default diagnostic sweep:
    5600 ... 6400 K
    10 K requested step
    up + down
    >= 1.0 s and >= 30 frames settling per CT
    5 measured frames per CT
    exposure request 30 ms
    gain 0 when supported

The camera's native DirectShow GetRange capability data is used to validate CT,
exposure and gain.  roi.json in the working directory is used when present.

Outputs are written to a timestamped ct-sweep-* directory:
    ct-sweep.csv
    ct-sweep-rgb.png
    ct-sweep-distance.png
    ct-sweep-readback.png
"""

from __future__ import annotations

VERSION = "0.2"
PROGRAM_NAME = "ct-hysteresis-usb.py"

# Resolve shared helpers relative to the source/payload, including symlinked commands.
if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--version"]:
        print(f"{PROGRAM_NAME} {VERSION}")
        raise SystemExit(0)

from pathlib import Path as _ModulePath
import sys as _module_sys
_shared_modules = _ModulePath(__file__).resolve().parents[3] / "shared" / "usb-tools" / "camera_tests_10"
if _shared_modules.is_dir():
    _module_sys.path.insert(0, str(_shared_modules))

import argparse
import csv
import math
import sys
import time
from datetime import datetime
from pathlib import Path

import cv2
import matplotlib.pyplot as plt
import numpy as np

import camera_usb
import camera_usb_windows

ROI_JSON_NAME = "roi.json"


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="DirectShow CT up/down diagnostic sweep.")
    p.add_argument("-i", "--interactive", action="store_true",
                   help="Choose camera interactively.")
    p.add_argument("--camera", metavar="VID:PID",
                   help="Select hardware key, e.g. 04f2:b73b.")
    p.add_argument("-e", "--exposure", type=float, default=30.0,
                   help="Requested fixed exposure in ms (default: 30).")
    p.add_argument("-g", "--gain", type=float, default=0.0,
                   help="Fixed gain when camera supports gain (default: 0).")
    p.add_argument("--ct-min", type=int, default=5600,
                   help="Sweep minimum CT in K (default: 5600).")
    p.add_argument("--ct-max", type=int, default=6400,
                   help="Sweep maximum CT in K (default: 6400).")
    p.add_argument("--ct-step", type=int, default=10,
                   help="Requested CT step in K (default: 10).")
    p.add_argument("--settle", type=float, default=1.0,
                   help="Minimum settling time per CT in s (default: 1.0).")
    p.add_argument("--settle-frames", type=int, default=30,
                   help="Minimum settling frames per CT (default: 30).")
    p.add_argument("--measure", type=int, default=5,
                   help="Measured frames averaged per CT (default: 5).")
    p.add_argument("--up-only", action="store_true",
                   help="Run only upward sweep.")
    p.add_argument("--down-only", action="store_true",
                   help="Run only downward sweep.")
    p.add_argument("--no-roi", action="store_true",
                   help="Ignore roi.json and measure full frame.")
    p.add_argument("-o", "--output-dir", type=Path, default=Path("."),
                   help="Parent output directory (default: current directory).")
    return p.parse_args()


def select_camera(args: argparse.Namespace) -> dict:
    cameras = []
    for camera in camera_usb.discover_cameras():
        target = camera_usb.get_capture_target(camera)
        if target is None:
            continue
        item = dict(camera)
        item["_capture_target"] = target
        cameras.append(item)

    if args.camera:
        key = args.camera.lower()
        cameras = [c for c in cameras if str(c.get("key", "")).lower() == key]

    if not cameras:
        raise RuntimeError("No matching DirectShow capture camera found.")

    if args.interactive or len(cameras) > 1:
        print("Cameras:")
        for i, c in enumerate(cameras, 1):
            t = c["_capture_target"]
            print(
                f"  {i}  {c.get('key')}  {c.get('name')}  "
                f"[DirectShow {t.get('index')}: {t.get('name')}]"
            )
        while True:
            raw = input("Camera [1]: ").strip()
            try:
                n = int(raw or "1")
            except ValueError:
                n = 0
            if 1 <= n <= len(cameras):
                return cameras[n - 1]
            print(f"Enter 1...{len(cameras)}.")

    return cameras[0]


def choose_mode(camera: dict) -> dict:
    modes = camera_usb.get_modes(camera)
    if not modes:
        raise RuntimeError("No capture modes reported.")

    resolutions = sorted(
        {(int(m["width"]), int(m["height"])) for m in modes},
        key=lambda wh: (wh[0] * wh[1], wh[0], wh[1]),
        reverse=True,
    )
    width, height = resolutions[0]
    mode = camera_usb.choose_capture_mode(
        modes, width, height, target_fps=30.0
    )
    if mode is None:
        raise RuntimeError("Unable to choose a capture mode.")
    return mode


def open_capture(camera: dict, mode: dict) -> cv2.VideoCapture:
    target = camera["_capture_target"]
    index = target.get("index")
    if index is None:
        raise RuntimeError("DirectShow index unavailable.")

    cap = cv2.VideoCapture(int(index), cv2.CAP_DSHOW)
    if not cap.isOpened():
        raise RuntimeError(
            f"Unable to open DirectShow {index}: {target.get('name')}"
        )

    fourcc = str(mode.get("pixel_format") or "YUYV").upper()
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*fourcc))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, int(mode["width"]))
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, int(mode["height"]))

    fps_values = mode.get("fps") or []
    fps = max(float(v) for v in fps_values) if fps_values else 30.0
    cap.set(cv2.CAP_PROP_FPS, fps)

    # Warm up and verify dimensions.
    good = 0
    for _ in range(10):
        ok, frame = cap.read()
        if ok and frame is not None:
            good += 1
    if not good:
        cap.release()
        raise RuntimeError("No usable frames from camera.")

    return cap


def load_roi_bounds(frame_width: int, frame_height: int, ignore: bool):
    if ignore:
        return (0, 0, frame_width, frame_height), "full frame (--no-roi)"

    path = Path.cwd() / ROI_JSON_NAME
    if not path.exists():
        return (0, 0, frame_width, frame_height), "full frame (roi.json not found)"

    try:
        from roi_common import load_roi, create_roi
    except ImportError as exc:
        raise RuntimeError(
            "roi.json requires roi_common.py alongside this script."
        ) from exc

    data = load_roi(path)
    source = data["image"]

    if frame_width * source["height"] != frame_height * source["width"]:
        raise RuntimeError(
            f"roi.json source {source['width']}x{source['height']} and capture "
            f"{frame_width}x{frame_height} have different aspect ratios."
        )

    if (source["width"], source["height"]) == (frame_width, frame_height):
        a = data["roi"]["absolute"]
        x0 = int(a["x0"])
        y0 = int(a["y0"])
        width = int(a["x1"] - a["x0"] + 1)
        height = int(a["y1"] - a["y0"] + 1)
        method = "absolute"
    else:
        r = data["roi"]["relative"]
        x0 = math.floor(float(r["x0"]) * frame_width + 0.5)
        y0 = math.floor(float(r["y0"]) * frame_height + 0.5)
        width = max(1, math.floor(float(r["width"]) * frame_width + 0.5))
        height = max(1, math.floor(float(r["height"]) * frame_height + 0.5))
        method = f"relative from {source['width']}x{source['height']}"

    resolved = create_roi(
        frame_width, frame_height, x0, y0, width, height, adjustment="grow"
    )
    a = resolved["roi"]["absolute"]
    bounds = (int(a["x0"]), int(a["y0"]), int(a["width"]), int(a["height"]))
    return bounds, f"roi.json {method}: {bounds[2]}x{bounds[3]} at ({bounds[0]}, {bounds[1]})"


def settle(cap: cv2.VideoCapture, seconds: float, frames: int) -> tuple[float, int]:
    start = time.perf_counter()
    count = 0
    while True:
        ok, frame = cap.read()
        if not ok or frame is None:
            raise RuntimeError("Camera frame read failed during settling.")
        count += 1
        elapsed = time.perf_counter() - start
        if elapsed >= seconds and count >= frames:
            return elapsed, count


def measure_roi(cap: cv2.VideoCapture, bounds, frames: int):
    x, y, w, h = bounds
    rows = []
    for _ in range(frames):
        ok, frame = cap.read()
        if not ok or frame is None:
            raise RuntimeError("Camera frame read failed during measurement.")
        roi = frame[y:y+h, x:x+w]
        if roi.size == 0:
            raise RuntimeError("ROI is empty.")
        b, g, r = np.mean(roi, axis=(0, 1), dtype=np.float64)
        rows.append((float(r), float(g), float(b)))

    arr = np.asarray(rows, dtype=np.float64)
    r, g, b = np.mean(arr, axis=0)
    rg = abs(r - g)
    rb = abs(r - b)
    gb = abs(g - b)
    d = (rg + rb + gb) / 3.0
    return r, g, b, rg, rb, gb, d


def ct_values(start: int, stop: int, step: int) -> list[int]:
    values = list(range(start, stop + 1, step))
    if not values or values[-1] != stop:
        values.append(stop)
    return values


def plot_results(rows: list[dict], outdir: Path) -> None:
    for direction in ("up", "down"):
        subset = [r for r in rows if r["direction"] == direction]
        if not subset:
            continue
        subset.sort(key=lambda r: r["requested_ct"])

    fig, ax = plt.subplots(figsize=(10, 7))
    for direction, marker in (("up", "o"), ("down", "s")):
        s = sorted(
            [r for r in rows if r["direction"] == direction],
            key=lambda r: r["requested_ct"],
        )
        if not s:
            continue
        x = [r["requested_ct"] for r in s]
        ax.plot(x, [r["r_mean"] for r in s], marker=marker, label=f"R {direction}")
        ax.plot(x, [r["g_mean"] for r in s], marker=marker, label=f"G {direction}")
        ax.plot(x, [r["b_mean"] for r in s], marker=marker, label=f"B {direction}")
    ax.set_xlabel("Requested color temperature (K)")
    ax.set_ylabel("ROI RGB mean")
    ax.set_title("CT sweep: RGB response")
    ax.grid(True, alpha=0.25)
    ax.legend()
    fig.tight_layout()
    fig.savefig(outdir / "ct-sweep-rgb.png", dpi=160)
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(10, 7))
    for direction, marker in (("up", "o"), ("down", "s")):
        s = sorted(
            [r for r in rows if r["direction"] == direction],
            key=lambda r: r["requested_ct"],
        )
        if not s:
            continue
        x = [r["requested_ct"] for r in s]
        ax.plot(x, [r["distance"] for r in s], marker=marker, label=direction)
    ax.set_xlabel("Requested color temperature (K)")
    ax.set_ylabel("d")
    ax.set_title("CT sweep: RGB mean distance")
    ax.grid(True, alpha=0.25)
    ax.legend()
    fig.tight_layout()
    fig.savefig(outdir / "ct-sweep-distance.png", dpi=160)
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(10, 7))
    for direction, marker in (("up", "o"), ("down", "s")):
        s = sorted(
            [r for r in rows if r["direction"] == direction],
            key=lambda r: r["requested_ct"],
        )
        if not s:
            continue
        x = [r["requested_ct"] for r in s]
        y = [r["readback_ct"] for r in s]
        ax.plot(x, y, marker=marker, label=direction)
    lo = min(r["requested_ct"] for r in rows)
    hi = max(r["requested_ct"] for r in rows)
    ax.plot([lo, hi], [lo, hi], linestyle="--", label="requested = readback")
    ax.set_xlabel("Requested CT (K)")
    ax.set_ylabel("DirectShow readback CT (K)")
    ax.set_title("CT sweep: requested vs readback")
    ax.grid(True, alpha=0.25)
    ax.legend()
    fig.tight_layout()
    fig.savefig(outdir / "ct-sweep-readback.png", dpi=160)
    plt.close(fig)



def parse_hysteresis_args():
    p = argparse.ArgumentParser(
        description="DirectShow CT hysteresis test: approach identical CT targets from below and above."
    )
    p.add_argument("-i", "--interactive", action="store_true",
                   help="Select camera interactively.")
    p.add_argument("--camera", help="Camera VID:PID, e.g. 04f2:b73b.")
    p.add_argument("-e", "--exposure", type=float, default=30.0,
                   help="Fixed exposure request in ms (default: 30).")
    p.add_argument("--targets", type=int, nargs="+",
                   default=[5700, 5900, 6100, 6200],
                   help="Target CT values in K (default: 5700 5900 6100 6200).")
    p.add_argument("--offset", type=int, default=300,
                   help="Approach offset in K (default: 300).")
    p.add_argument("--cycles", type=int, default=3,
                   help="Number of up/down repetitions per target (default: 3).")
    p.add_argument("--pre-settle", type=float, default=2.0,
                   help="Settle time at approach CT in seconds (default: 2).")
    p.add_argument("--target-settle", type=float, default=3.0,
                   help="Settle time at target CT in seconds (default: 3).")
    p.add_argument("--settle-frames", type=int, default=30,
                   help="Minimum frames during each settle (default: 30).")
    p.add_argument("--measure", type=int, default=10,
                   help="Frames averaged at target (default: 10).")
    p.add_argument("--no-roi", action="store_true",
                   help="Ignore roi.json and measure full frame.")
    p.add_argument("-o", "--output-dir", type=Path, default=Path("."),
                   help="Parent output directory.")
    return p.parse_args()


def _native_flag_text(flags):
    if flags is None:
        return "n/a"
    parts = []
    if int(flags) & 0x1:
        parts.append("manual")
    if int(flags) & 0x2:
        parts.append("auto")
    return "|".join(parts) if parts else f"0x{int(flags):X}"


def main() -> int:
    if sys.platform != "win32":
        print("ERROR: this diagnostic targets Windows/DirectShow.", file=sys.stderr)
        return 2

    args = parse_hysteresis_args()

    if args.offset <= 0 or args.cycles < 1 or args.measure < 1:
        print("ERROR: invalid offset/cycles/measure settings.", file=sys.stderr)
        return 2
    if args.pre_settle < 0 or args.target_settle < 0 or args.settle_frames < 0:
        print("ERROR: invalid settle settings.", file=sys.stderr)
        return 2
    if args.exposure <= 0:
        print("ERROR: exposure must be positive.", file=sys.stderr)
        return 2

    cap = None
    try:
        if getattr(camera_usb_windows, "WINDOWS_HELPER_API", 0) < 6:
            raise RuntimeError("camera_usb_windows.py API >= 6 is required.")

        # Reuse ct-sweep's selection machinery.
        class _SelectionArgs:
            interactive = args.interactive
            camera = args.camera
        camera = select_camera(_SelectionArgs())
        capabilities = camera_usb_windows.get_control_capabilities(camera)

        ct_cap = capabilities.get("white_balance_temperature")
        if not isinstance(ct_cap, dict):
            raise RuntimeError("Camera has no DirectShow white-balance temperature control.")

        native_min = int(ct_cap["min"])
        native_max = int(ct_cap["max"])
        for target in args.targets:
            if target - args.offset < native_min or target + args.offset > native_max:
                raise RuntimeError(
                    f"Target {target} K with ±{args.offset} K approach is outside "
                    f"native CT range {native_min}..{native_max} K."
                )

        mode = choose_mode(camera)
        cap = open_capture(camera, mode)

        width = int(round(cap.get(cv2.CAP_PROP_FRAME_WIDTH)))
        height = int(round(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)))
        fps = float(cap.get(cv2.CAP_PROP_FPS))
        bounds, roi_desc = load_roi_bounds(width, height, args.no_roi)

        exp_result = camera_usb_windows.set_exposure_ms(
            cap, args.exposure, capabilities
        )
        camera_usb_windows.set_auto_white_balance(cap, False)

        # Do NOT write gain here. HP's native gain reports auto-only; writing a
        # numeric gain through OpenCV would not make it manual.
        gain_cap = capabilities.get("gain")
        gain_caps = None
        gain_initial = None
        gain_flags = None
        if isinstance(gain_cap, dict):
            gain_caps = gain_cap.get("caps")
            gain_initial = gain_cap.get("current")
            gain_flags = gain_cap.get("current_flags")

        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        outdir = args.output_dir.expanduser().resolve() / f"ct-hysteresis-{stamp}"
        outdir.mkdir(parents=True, exist_ok=False)

        print(f"{PROGRAM_NAME} v{VERSION}")
        print("-" * 34)
        print(f"Camera:         {camera.get('name')}")
        print(f"Hardware:       {camera.get('key')}")
        print(f"Capture:        {width}x{height} @ {fps:g} fps")
        print(f"ROI:            {roi_desc}")
        print(f"CT native:      {native_min}..{native_max} K")
        print(
            f"Exposure:       {args.exposure:g} ms requested, "
            f"{exp_result['actual_ms']:g} ms actual, "
            f"native={_native_flag_text((exp_result.get('native') or {}).get('flags'))}"
        )
        if isinstance(gain_cap, dict):
            print(
                f"Gain native:    range {gain_cap.get('min')}..{gain_cap.get('max')}, "
                f"caps={_native_flag_text(gain_caps)}, "
                f"initial={gain_initial}, flags={_native_flag_text(gain_flags)}"
            )
        else:
            print("Gain native:    unsupported")
        print(f"Targets:        {' '.join(str(v) for v in args.targets)} K")
        print(f"Approach:       ±{args.offset} K")
        print(f"Cycles:         {args.cycles}")
        print(
            f"Settling:       approach >= {args.pre_settle:g} s, "
            f"target >= {args.target_settle:g} s, >= {args.settle_frames} frames"
        )
        print(f"Measure:        {args.measure} frames")
        print(f"Output:         {outdir}")
        print("")

        rows = []

        for target in args.targets:
            print(f"TARGET {target} K")
            print("-" * 20)
            for cycle in range(1, args.cycles + 1):
                for direction, approach in (
                    ("up", target - args.offset),
                    ("down", target + args.offset),
                ):
                    # Establish a known directional history.
                    camera_usb_windows.set_white_balance_temperature(cap, approach)
                    pre_time, pre_frames = settle(
                        cap, args.pre_settle, args.settle_frames
                    )

                    # Move to the identical target from the selected direction.
                    t0 = time.perf_counter()
                    camera_usb_windows.set_white_balance_temperature(cap, target)
                    control_time = time.perf_counter() - t0
                    target_time, target_frames = settle(
                        cap, args.target_settle, args.settle_frames
                    )

                    runtime = camera_usb_windows.read_runtime_controls(
                        cap, capabilities
                    )
                    native_exp = camera_usb_windows.get_native_exposure(capabilities)
                    readback = int(round(cap.get(cv2.CAP_PROP_WB_TEMPERATURE)))

                    r, g, b, rg, rb, gb, d = measure_roi(
                        cap, bounds, args.measure
                    )

                    row = {
                        "target_ct": target,
                        "cycle": cycle,
                        "direction": direction,
                        "approach_ct": approach,
                        "readback_ct": readback,
                        "r_mean": r,
                        "g_mean": g,
                        "b_mean": b,
                        "abs_rg": rg,
                        "abs_rb": rb,
                        "abs_gb": gb,
                        "distance": d,
                        "exposure_raw": runtime.get("exposure_raw"),
                        "exposure_ms": runtime.get("exposure_ms"),
                        "exposure_native_raw": native_exp.get("raw"),
                        "exposure_native_flags": native_exp.get("flags"),
                        "gain_readback": runtime.get("gain_raw"),
                        "awb_readback": runtime.get("auto_wb"),
                        "control_time_s": control_time,
                        "pre_settle_s": pre_time,
                        "pre_settle_frames": pre_frames,
                        "target_settle_s": target_time,
                        "target_settle_frames": target_frames,
                    }
                    rows.append(row)

                    print(
                        f"cycle {cycle} {direction:4s}: "
                        f"{approach:4d}->{target:4d} K "
                        f"read={readback:4d}  "
                        f"R={r:8.3f} G={g:8.3f} B={b:8.3f} d={d:7.3f}  "
                        f"exp={runtime.get('exposure_ms')!s} ms "
                        f"gain={runtime.get('gain_raw')!s} "
                        f"expflag={_native_flag_text(native_exp.get('flags'))}"
                    )
            print("")

        csv_path = outdir / "ct-hysteresis.csv"
        with csv_path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)

        # Per-target summary.
        summary_rows = []
        print("SUMMARY")
        print("-" * 20)
        for target in args.targets:
            subset = [r for r in rows if r["target_ct"] == target]
            up = [r for r in subset if r["direction"] == "up"]
            down = [r for r in subset if r["direction"] == "down"]

            def mean(key, data):
                return float(np.mean([float(r[key]) for r in data]))

            up_r, up_g, up_b, up_d = (mean(k, up) for k in ("r_mean","g_mean","b_mean","distance"))
            dn_r, dn_g, dn_b, dn_d = (mean(k, down) for k in ("r_mean","g_mean","b_mean","distance"))

            dr = up_r - dn_r
            dg = up_g - dn_g
            db = up_b - dn_b
            dd = up_d - dn_d
            channel_mean_abs = (abs(dr) + abs(dg) + abs(db)) / 3.0

            summary = {
                "target_ct": target,
                "up_r_mean": up_r,
                "up_g_mean": up_g,
                "up_b_mean": up_b,
                "up_d_mean": up_d,
                "down_r_mean": dn_r,
                "down_g_mean": dn_g,
                "down_b_mean": dn_b,
                "down_d_mean": dn_d,
                "delta_r_up_minus_down": dr,
                "delta_g_up_minus_down": dg,
                "delta_b_up_minus_down": db,
                "delta_d_up_minus_down": dd,
                "mean_abs_channel_delta": channel_mean_abs,
            }
            summary_rows.append(summary)

            print(
                f"{target:4d} K: "
                f"ΔR={dr:+7.3f} ΔG={dg:+7.3f} ΔB={db:+7.3f} "
                f"mean|ΔRGB|={channel_mean_abs:7.3f} Δd={dd:+7.3f}"
            )

        summary_path = outdir / "ct-hysteresis-summary.csv"
        with summary_path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=list(summary_rows[0].keys()))
            writer.writeheader()
            writer.writerows(summary_rows)

        # Plot channel mean for paired directional approaches.
        import matplotlib.pyplot as plt

        x = np.arange(len(args.targets), dtype=float)
        width_bar = 0.36
        up_levels = []
        down_levels = []
        for s in summary_rows:
            up_levels.append((s["up_r_mean"] + s["up_g_mean"] + s["up_b_mean"]) / 3.0)
            down_levels.append((s["down_r_mean"] + s["down_g_mean"] + s["down_b_mean"]) / 3.0)

        fig, ax = plt.subplots(figsize=(9, 5.5))
        ax.plot(args.targets, up_levels, "o-", label="approach from below")
        ax.plot(args.targets, down_levels, "s-", label="approach from above")
        ax.set_title("CT hysteresis: mean RGB level")
        ax.set_xlabel("Target color temperature (K)")
        ax.set_ylabel("Mean of R, G, B")
        ax.grid(True, alpha=0.25)
        ax.legend()
        fig.tight_layout()
        fig.savefig(outdir / "ct-hysteresis-level.png", dpi=180)
        plt.close(fig)

        fig, ax = plt.subplots(figsize=(9, 5.5))
        ax.plot(
            [s["target_ct"] for s in summary_rows],
            [s["mean_abs_channel_delta"] for s in summary_rows],
            "o-",
        )
        ax.set_title("CT hysteresis: directional RGB difference")
        ax.set_xlabel("Target color temperature (K)")
        ax.set_ylabel("Mean |up - down| across RGB channels")
        ax.grid(True, alpha=0.25)
        fig.tight_layout()
        fig.savefig(outdir / "ct-hysteresis-delta.png", dpi=180)
        plt.close(fig)

        print("")
        print(f"CSV:           {csv_path}")
        print(f"Summary CSV:   {summary_path}")
        print(f"Level figure:  {outdir / 'ct-hysteresis-level.png'}")
        print(f"Delta figure:  {outdir / 'ct-hysteresis-delta.png'}")
        return 0

    except (RuntimeError, ValueError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    finally:
        if cap is not None:
            cap.release()


if __name__ == "__main__":
    raise SystemExit(main())
