#!/usr/bin/env python3
"""
LifeCam Studio USB-control trace sequence for Linux/Raspberry Pi.

This script is intended to be run while usbmon/tcpdump/dumpcap is capturing
the USB bus. It does NOT use OpenCV and does not stream video. Its only job is
to generate a clean, easy-to-identify V4L2/UVC exposure-control sequence:

    2 -> 3 -> 4 -> 3 -> 2

For every step it:
  - reasserts manual exposure
  - writes exposure_time_absolute
  - reads the control back immediately
  - waits
  - reads it back again

It also writes a CSV log with wall-clock and monotonic timestamps so the
control operations can be correlated with the usbmon capture.

Target camera:
  Microsoft LifeCam Studio
  expected VID:PID 045e:0772
  expected video node /dev/video8 (change DEVICE if needed)
"""

import csv
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

DEVICE = "/dev/video0"

AUTO_EXPOSURE_CTRL = "auto_exposure"
EXPOSURE_CTRL = "exposure_time_absolute"
POWER_LINE_CTRL = "power_line_frequency"

V4L2_MANUAL = 1
POWER_LINE_DISABLED = 0

SEQUENCE = [2, 3, 4, 3, 2]

PRE_DELAY_S = 2.0
POST_SET_DELAY_S = 1.0
BETWEEN_STEPS_S = 2.0

OUTPUT_STEM = "lifecam-usb-control-trace"


def run(cmd, check=True):
    t0 = time.perf_counter()
    p = subprocess.run(
        cmd,
        text=True,
        capture_output=True,
        check=False,
    )
    elapsed = time.perf_counter() - t0

    if check and p.returncode != 0:
        raise RuntimeError(
            "Command failed:\n"
            + " ".join(cmd)
            + "\n\n"
            + (p.stderr.strip() or p.stdout.strip())
        )

    return p.stdout.strip(), p.stderr.strip(), p.returncode, elapsed


def run_v4l2(*args, check=True):
    return run(["v4l2-ctl", "-d", DEVICE, *args], check=check)


def parse_first_int_after_colon(text):
    rhs = text.rsplit(":", 1)[1].strip()
    m = re.match(r"[-+]?\d+", rhs)
    if not m:
        raise ValueError(f"No integer value in {text!r}")
    return int(m.group(0))


def get_ctrl(name):
    out, err, rc, elapsed = run_v4l2("-C", name, check=False)
    if rc != 0:
        raise RuntimeError(f"Could not read {name}: {err or out}")
    return parse_first_int_after_colon(out), elapsed, out


def set_ctrl(name, value):
    out, err, rc, elapsed = run_v4l2(
        "-c", f"{name}={value}", check=False
    )
    if rc != 0:
        raise RuntimeError(
            f"Could not set {name}={value}: {err or out}"
        )
    return elapsed


def iso_now():
    return datetime.now(timezone.utc).astimezone().isoformat(
        timespec="milliseconds"
    )


def identify_camera():
    out, _, _, _ = run_v4l2("--all")

    card = ""
    bus = ""
    for line in out.splitlines():
        s = line.strip()
        if s.startswith("Card type"):
            card = s.split(":", 1)[1].strip()
        elif s.startswith("Bus info"):
            bus = s.split(":", 1)[1].strip()

    lsusb, _, _, _ = run(["lsusb"], check=False)
    vidpid_line = ""
    for line in lsusb.splitlines():
        if "045e:0772" in line.lower():
            vidpid_line = line.strip()
            break

    return card, bus, vidpid_line


def main():
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    csv_path = Path(f"{OUTPUT_STEM}-{stamp}.csv")

    card, bus, vidpid_line = identify_camera()

    print("LifeCam USB exposure-control trace generator")
    print("=" * 78)
    print(f"Device:   {DEVICE}")
    print(f"Card:     {card or 'unknown'}")
    print(f"Bus info: {bus or 'unknown'}")
    print(f"lsusb:    {vidpid_line or '045e:0772 not found'}")
    print(f"Sequence: {SEQUENCE}")
    print()

    if "LifeCam Studio" not in card:
        raise RuntimeError(
            f"{DEVICE} does not look like Microsoft LifeCam Studio: {card!r}"
        )

    baseline_auto = get_ctrl(AUTO_EXPOSURE_CTRL)[0]
    baseline_exp = get_ctrl(EXPOSURE_CTRL)[0]
    baseline_plf = get_ctrl(POWER_LINE_CTRL)[0]

    print("Startup controls:")
    print(f"  auto_exposure: {baseline_auto}")
    print(f"  exposure_time_absolute: {baseline_exp}")
    print(f"  power_line_frequency: {baseline_plf}")
    print()

    fields = [
        "step",
        "utc_local_timestamp",
        "monotonic_s",
        "operation",
        "requested_raw",
        "readback_raw",
        "call_elapsed_s",
        "note",
    ]

    try:
        # Known baseline for the trace.
        set_ctrl(AUTO_EXPOSURE_CTRL, V4L2_MANUAL)
        set_ctrl(POWER_LINE_CTRL, POWER_LINE_DISABLED)

        print(
            f"Known state set: manual={V4L2_MANUAL}, "
            f"power_line_frequency={POWER_LINE_DISABLED}"
        )
        print(
            f"Waiting {PRE_DELAY_S:g} s before sequence so the "
            "start is easy to identify in usbmon..."
        )
        time.sleep(PRE_DELAY_S)

        with csv_path.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=fields)
            w.writeheader()

            for step, raw in enumerate(SEQUENCE, start=1):
                print()
                print("=" * 78)
                print(f"STEP {step}/{len(SEQUENCE)}: exposure raw {raw}")
                print("=" * 78)

                # Reassert manual before every exposure write.
                tstamp = iso_now()
                mono = time.perf_counter()
                elapsed = set_ctrl(AUTO_EXPOSURE_CTRL, V4L2_MANUAL)
                w.writerow(
                    {
                        "step": step,
                        "utc_local_timestamp": tstamp,
                        "monotonic_s": f"{mono:.9f}",
                        "operation": "SET auto_exposure",
                        "requested_raw": V4L2_MANUAL,
                        "readback_raw": "",
                        "call_elapsed_s": f"{elapsed:.9f}",
                        "note": "manual",
                    }
                )
                f.flush()

                # Exposure SET.
                tstamp = iso_now()
                mono = time.perf_counter()
                elapsed = set_ctrl(EXPOSURE_CTRL, raw)
                w.writerow(
                    {
                        "step": step,
                        "utc_local_timestamp": tstamp,
                        "monotonic_s": f"{mono:.9f}",
                        "operation": "SET exposure_time_absolute",
                        "requested_raw": raw,
                        "readback_raw": "",
                        "call_elapsed_s": f"{elapsed:.9f}",
                        "note": "",
                    }
                )
                f.flush()

                # Immediate V4L2 GET.
                tstamp = iso_now()
                mono = time.perf_counter()
                rb, elapsed, text = get_ctrl(EXPOSURE_CTRL)
                w.writerow(
                    {
                        "step": step,
                        "utc_local_timestamp": tstamp,
                        "monotonic_s": f"{mono:.9f}",
                        "operation": "GET exposure_time_absolute immediate",
                        "requested_raw": raw,
                        "readback_raw": rb,
                        "call_elapsed_s": f"{elapsed:.9f}",
                        "note": text,
                    }
                )
                f.flush()

                print(f"  SET raw={raw}")
                print(f"  immediate readback={rb}")

                time.sleep(POST_SET_DELAY_S)

                # Delayed V4L2 GET.
                tstamp = iso_now()
                mono = time.perf_counter()
                rb2, elapsed, text = get_ctrl(EXPOSURE_CTRL)
                w.writerow(
                    {
                        "step": step,
                        "utc_local_timestamp": tstamp,
                        "monotonic_s": f"{mono:.9f}",
                        "operation": "GET exposure_time_absolute delayed",
                        "requested_raw": raw,
                        "readback_raw": rb2,
                        "call_elapsed_s": f"{elapsed:.9f}",
                        "note": text,
                    }
                )
                f.flush()

                print(
                    f"  delayed ({POST_SET_DELAY_S:g}s) readback={rb2}"
                )

                if step < len(SEQUENCE):
                    time.sleep(BETWEEN_STEPS_S)

    finally:
        print()
        print("Restoring startup controls...")

        for name, value in [
            (POWER_LINE_CTRL, baseline_plf),
            (EXPOSURE_CTRL, baseline_exp),
            (AUTO_EXPOSURE_CTRL, baseline_auto),
        ]:
            try:
                set_ctrl(name, value)
                print(f"  {name} -> {value}")
            except Exception as exc:
                print(f"  WARNING: could not restore {name}: {exc}")

    print()
    print("Done.")
    print(f"Control log: {csv_path}")


if __name__ == "__main__":
    main()
