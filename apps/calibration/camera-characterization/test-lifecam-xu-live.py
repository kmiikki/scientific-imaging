#!/usr/bin/env python3

from pathlib import Path
import csv
import json
import queue
import shutil
import subprocess
import threading
import time

import cv2
import numpy as np

from camera_shared.backends.usb.camera_usb_windows import (
    get_capture_target,
    get_control_capabilities,
    get_native_exposure,
    set_exposure_ms,
)


CAMERA = {
    "key": "045e:0772",
    "name": "Microsoft LifeCam Studio",
    "usb_interface": "00",
}

WIDTH = 1920
HEIGHT = 1080
FPS = 7.5

EXPOSURE_MS = 8.0

ROI_WIDTH = 400
ROI_HEIGHT = 400

STEP_SECONDS = 15.0

LAMP_SEQUENCE = [
    "OFF",
    "1",
    "2",
    "3",
    "4",
    "OFF",
    "1",
    "2",
    "3",
    "4",
]

XU_GUID = "c987a729-59d3-4569-8467-ff0849fc19e8"
XU_NODE = 4

# Sizes established by the previous read-only probe.
XU_SELECTORS = {
    11: 4,
    12: 4,
    13: 1,
    15: 64,
    16: 5,
    22: 64,
}

XU_POLL_INTERVAL = 0.5

OUTPUT_CSV = Path("lifecam-xu-live.csv")
OUTPUT_XU = Path("lifecam-xu-live-xu.jsonl")


POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")

if not POWERSHELL:
    raise RuntimeError("PowerShell not found.")


def center_roi(frame):
    h, w = frame.shape[:2]

    x1 = (w - ROI_WIDTH) // 2
    y1 = (h - ROI_HEIGHT) // 2

    return frame[
        y1:y1 + ROI_HEIGHT,
        x1:x1 + ROI_WIDTH,
    ]


def make_xu_powershell():
    selectors = ", ".join(
        f"{selector}:{size}"
        for selector, size in XU_SELECTORS.items()
    )

    return rf'''
$ErrorActionPreference = "Stop"

$source = @"
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;

[ComImport]
[Guid("62BE5D10-60EB-11D0-BD3B-00A0C911CE86")]
class CreateDevEnum {{}}

[ComImport]
[Guid("29840822-5B84-11D0-BD3B-00A0C911CE86")]
[InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface ICreateDevEnum
{{
    [PreserveSig]
    int CreateClassEnumerator(
        [In] ref Guid pType,
        [Out] out IEnumMoniker ppEnumMoniker,
        int dwFlags
    );
}}

[ComImport]
[Guid("55272A00-42CB-11CE-8135-00AA004BB851")]
[InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IPropertyBag
{{
    [PreserveSig]
    int Read(
        [MarshalAs(UnmanagedType.LPWStr)] string name,
        [In, Out, MarshalAs(UnmanagedType.Struct)] ref object value,
        IntPtr errorLog
    );
}}

[ComImport]
[Guid("28F54685-06FD-11D2-B27A-00A0C9223196")]
[InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IKsControl
{{
    [PreserveSig]
    int KsProperty(
        IntPtr Property,
        int PropertyLength,
        IntPtr PropertyData,
        int DataLength,
        out int BytesReturned
    );

    [PreserveSig]
    int KsMethod(
        IntPtr Method,
        int MethodLength,
        IntPtr MethodData,
        int DataLength,
        out int BytesReturned
    );

    [PreserveSig]
    int KsEvent(
        IntPtr Event,
        int EventLength,
        IntPtr EventData,
        int DataLength,
        out int BytesReturned
    );
}}

[StructLayout(LayoutKind.Sequential)]
struct KSPROPERTY
{{
    public Guid Set;
    public UInt32 Id;
    public UInt32 Flags;
}}

[StructLayout(LayoutKind.Sequential)]
struct KSP_NODE
{{
    public KSPROPERTY Property;
    public UInt32 NodeId;
    public UInt32 Reserved;
}}

public static class XuLive
{{
    const UInt32 KSPROPERTY_TYPE_GET = 0x00000001;
    const UInt32 KSPROPERTY_TYPE_TOPOLOGY = 0x10000000;

    static readonly Guid VideoInputDeviceCategory =
        new Guid("860BB310-5D01-11D0-BD3B-00A0C911CE86");

    static readonly Guid IPropertyBagGuid =
        new Guid("55272A00-42CB-11CE-8135-00AA004BB851");

    static readonly Guid IUnknownGuid =
        new Guid("00000000-0000-0000-C000-000000000046");

    static readonly Guid XuGuid =
        new Guid("{XU_GUID}");

    static string ReadProperty(IMoniker moniker, string name)
    {{
        try
        {{
            object bagObject;
            Guid iid = IPropertyBagGuid;

            moniker.BindToStorage(
                null, null, ref iid, out bagObject
            );

            IPropertyBag bag = (IPropertyBag)bagObject;

            object value = null;

            int hr = bag.Read(
                name, ref value, IntPtr.Zero
            );

            if (hr < 0 || value == null)
                return null;

            return value.ToString();
        }}
        catch
        {{
            return null;
        }}
    }}

    static IKsControl FindLifeCam()
    {{
        ICreateDevEnum devEnum =
            (ICreateDevEnum)new CreateDevEnum();

        IEnumMoniker enumMoniker;

        Guid category = VideoInputDeviceCategory;

        int hr = devEnum.CreateClassEnumerator(
            ref category,
            out enumMoniker,
            0
        );

        if (hr != 0 || enumMoniker == null)
            return null;

        IMoniker[] monikers = new IMoniker[1];

        while (
            enumMoniker.Next(
                1,
                monikers,
                IntPtr.Zero
            ) == 0
        )
        {{
            IMoniker moniker = monikers[0];

            string path = ReadProperty(
                moniker,
                "DevicePath"
            );

            if (
                path == null ||
                path.IndexOf(
                    "vid_045e&pid_0772",
                    StringComparison.OrdinalIgnoreCase
                ) < 0
            )
                continue;

            object filter;

            Guid iid = IUnknownGuid;

            moniker.BindToObject(
                null,
                null,
                ref iid,
                out filter
            );

            return filter as IKsControl;
        }}

        return null;
    }}

    static string Hex(byte[] data)
    {{
        string[] parts = new string[data.Length];

        for (int i = 0; i < data.Length; i++)
            parts[i] = data[i].ToString("X2");

        return String.Join(" ", parts);
    }}

    public static string Read(
        int selector,
        int size
    )
    {{
        IKsControl ks = FindLifeCam();

        if (ks == null)
            return null;

        KSP_NODE prop = new KSP_NODE();

        prop.Property.Set = XuGuid;
        prop.Property.Id = (UInt32)selector;

        prop.Property.Flags =
            KSPROPERTY_TYPE_GET |
            KSPROPERTY_TYPE_TOPOLOGY;

        prop.NodeId = {XU_NODE};
        prop.Reserved = 0;

        int propSize =
            Marshal.SizeOf(typeof(KSP_NODE));

        IntPtr pProp =
            Marshal.AllocHGlobal(propSize);

        IntPtr pData =
            Marshal.AllocHGlobal(size);

        try
        {{
            Marshal.StructureToPtr(
                prop,
                pProp,
                false
            );

            for (int i = 0; i < size; i++)
                Marshal.WriteByte(pData, i, 0);

            int returned;

            int hr = ks.KsProperty(
                pProp,
                propSize,
                pData,
                size,
                out returned
            );

            if (hr < 0 || returned <= 0)
                return null;

            byte[] data = new byte[returned];

            Marshal.Copy(
                pData,
                data,
                0,
                returned
            );

            return Hex(data);
        }}
        finally
        {{
            Marshal.FreeHGlobal(pData);
            Marshal.FreeHGlobal(pProp);
        }}
    }}
}}
"@

Add-Type -TypeDefinition $source -Language CSharp

$selectors = "{selectors}".Split(",")

while ($true)
{{
    $result = @{{}}

    foreach ($item in $selectors)
    {{
        $parts = $item.Split(":")

        $selector = [int]$parts[0]
        $size = [int]$parts[1]

        try
        {{
            $value = [XuLive]::Read(
                $selector,
                $size
            )
        }}
        catch
        {{
            $value = $null
        }}

        $result["s$selector"] = $value
    }}

    $result["unix"] =
        [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() / 1000.0

    $result |
        ConvertTo-Json -Compress

    Start-Sleep -Milliseconds {int(XU_POLL_INTERVAL * 1000)}
}}
'''


def xu_reader(proc, output_queue, log_handle):
    while True:
        line = proc.stdout.readline()

        if not line:
            break

        line = line.strip()

        if not line:
            continue

        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue

        log_handle.write(
            json.dumps(item) + "\n"
        )
        log_handle.flush()

        output_queue.put(item)


def show_step(index, level):
    print()
    print("=" * 72)
    print(
        f"STEP {index + 1}/{len(LAMP_SEQUENCE)}"
        f"   SET LAMP TO: {level}"
    )
    print("=" * 72)


def main():
    target = get_capture_target(CAMERA)

    if not target:
        raise RuntimeError(
            "Microsoft LifeCam Studio not found."
        )

    caps = get_control_capabilities(CAMERA)

    cap = cv2.VideoCapture(
        int(target["index"]),
        cv2.CAP_DSHOW,
    )

    if not cap.isOpened():
        raise RuntimeError(
            "Unable to open LifeCam."
        )

    xu_proc = None
    xu_thread = None
    xu_log = None

    rows = []

    try:
        cap.set(
            cv2.CAP_PROP_FOURCC,
            cv2.VideoWriter_fourcc(*"YUYV"),
        )

        cap.set(
            cv2.CAP_PROP_FRAME_WIDTH,
            WIDTH,
        )

        cap.set(
            cv2.CAP_PROP_FRAME_HEIGHT,
            HEIGHT,
        )

        cap.set(
            cv2.CAP_PROP_FPS,
            FPS,
        )

        print(
            "Capture: "
            f"{cap.get(cv2.CAP_PROP_FRAME_WIDTH):g} x "
            f"{cap.get(cv2.CAP_PROP_FRAME_HEIGHT):g}, "
            f"{cap.get(cv2.CAP_PROP_FPS):g} fps"
        )

        # Warm-up.
        for _ in range(15):
            ok, _ = cap.read()

            if not ok:
                raise RuntimeError(
                    "Initial camera read failed."
                )

        result = set_exposure_ms(
            cap,
            EXPOSURE_MS,
            capabilities=caps,
        )

        native = get_native_exposure(caps)

        print(
            f"Exposure locked: "
            f"requested={EXPOSURE_MS:g} ms, "
            f"actual={result['actual_ms']:.6f} ms, "
            f"raw={result['raw']}, "
            f"native={native['raw']}, "
            f"flags=0x{native['flags']:X}"
        )

        print()
        print(
            "XU node: "
            f"{XU_NODE}"
        )

        print(
            "XU selectors: "
            + ", ".join(
                str(x)
                for x in XU_SELECTORS
            )
        )

        print(
            f"XU poll interval: "
            f"{XU_POLL_INTERVAL:g} s"
        )

        print()
        print(
            "Lamp sequence: "
            + " -> ".join(LAMP_SEQUENCE)
        )

        print()

        input(
            "Set lamp to OFF and press Enter to start..."
        )

        xu_queue = queue.Queue()

        xu_log = OUTPUT_XU.open(
            "w",
            encoding="utf-8",
        )

        xu_proc = subprocess.Popen(
            [
                POWERSHELL,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                make_xu_powershell(),
            ],
            text=True,
            encoding="utf-8",
            errors="replace",
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=1,
        )

        xu_thread = threading.Thread(
            target=xu_reader,
            args=(
                xu_proc,
                xu_queue,
                xu_log,
            ),
            daemon=True,
        )

        xu_thread.start()

        # Give helper a moment to initialize C#.
        time.sleep(1.0)

        # Flush frames.
        for _ in range(8):
            cap.read()

        test_start = time.perf_counter()

        frame_number = 0
        previous_gray = None

        latest_xu = {
            f"s{x}": None
            for x in XU_SELECTORS
        }

        latest_xu_time = None

        for step_index, lamp_level in enumerate(
            LAMP_SEQUENCE
        ):
            show_step(
                step_index,
                lamp_level,
            )

            step_start = time.perf_counter()
            step_end = step_start + STEP_SECONDS

            last_countdown = None

            while True:
                now = time.perf_counter()

                if now >= step_end:
                    break

                # Consume any new XU samples.
                while True:
                    try:
                        item = xu_queue.get_nowait()
                    except queue.Empty:
                        break

                    latest_xu.update(
                        {
                            key: value
                            for key, value in item.items()
                            if key.startswith("s")
                        }
                    )

                    latest_xu_time = item.get(
                        "unix"
                    )

                remaining = step_end - now

                countdown = int(
                    np.ceil(remaining)
                )

                if countdown != last_countdown:
                    print(
                        f"\rLamp {lamp_level:>3} | "
                        f"next change in "
                        f"{countdown:2d} s",
                        end="",
                        flush=True,
                    )

                    last_countdown = countdown

                ok, frame = cap.read()

                if not ok:
                    continue

                frame_number += 1

                now = time.perf_counter()

                elapsed = now - test_start
                step_elapsed = now - step_start

                roi = center_roi(frame)

                gray = cv2.cvtColor(
                    roi,
                    cv2.COLOR_BGR2GRAY,
                ).astype(np.float32)

                mean = float(
                    np.mean(gray)
                )

                median = float(
                    np.median(gray)
                )

                b_mean = float(
                    np.mean(roi[..., 0])
                )

                g_mean = float(
                    np.mean(roi[..., 1])
                )

                r_mean = float(
                    np.mean(roi[..., 2])
                )

                temporal_noise = None

                if previous_gray is not None:
                    diff = (
                        gray - previous_gray
                    )

                    temporal_noise = float(
                        np.std(diff)
                        / np.sqrt(2.0)
                    )

                previous_gray = gray.copy()

                row = {
                    "time_s": elapsed,
                    "step": step_index + 1,
                    "step_time_s": step_elapsed,
                    "lamp_level": lamp_level,
                    "frame": frame_number,

                    "mean": mean,
                    "median": median,

                    "r_mean": r_mean,
                    "g_mean": g_mean,
                    "b_mean": b_mean,

                    "temporal_noise":
                        temporal_noise,

                    "xu_unix":
                        latest_xu_time,
                }

                for selector in XU_SELECTORS:
                    row[
                        f"xu_s{selector}"
                    ] = latest_xu.get(
                        f"s{selector}"
                    )

                rows.append(row)

            print()

            native_now = get_native_exposure(
                caps
            )

            print(
                "Native exposure: "
                f"raw={native_now['raw']}, "
                f"flags=0x{native_now['flags']:X}"
            )

            print(
                "XU: "
                + "  ".join(
                    f"s{selector}="
                    f"{latest_xu.get(f's{selector}')}"
                    for selector
                    in XU_SELECTORS
                )
            )

    finally:
        cap.release()

        if xu_proc is not None:
            try:
                xu_proc.terminate()
            except Exception:
                pass

        if xu_log is not None:
            xu_log.close()

    if not rows:
        raise RuntimeError(
            "No frames captured."
        )

    with OUTPUT_CSV.open(
        "w",
        newline="",
        encoding="utf-8",
    ) as handle:

        writer = csv.DictWriter(
            handle,
            fieldnames=list(
                rows[0].keys()
            ),
        )

        writer.writeheader()
        writer.writerows(rows)

    print()
    print("TEST COMPLETE")
    print(f"CSV: {OUTPUT_CSV}")
    print(f"Raw XU samples: {OUTPUT_XU}")


if __name__ == "__main__":
    main()