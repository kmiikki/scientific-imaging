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

XU_GUID = "c987a729-59d3-4569-8467-ff0849fc19e8"
XU_NODE = 4
XU_SELECTOR = 22
XU_SIZE = 64

XU_POLL_INTERVAL = 0.10

SEQUENCE = [
    ("OFF", 20.0),
    ("4",   20.0),
    ("OFF", 20.0),
]

OUTPUT = Path("lifecam-xu22-dynamics.csv")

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


def make_powershell():
    return rf'''
$ErrorActionPreference = "Stop"

$source = @"
using System;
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

public static class Xu22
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

            IPropertyBag bag =
                (IPropertyBag)bagObject;

            object value = null;

            int hr = bag.Read(
                name,
                ref value,
                IntPtr.Zero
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

        Guid category =
            VideoInputDeviceCategory;

        int hr =
            devEnum.CreateClassEnumerator(
                ref category,
                out enumMoniker,
                0
            );

        if (hr != 0 || enumMoniker == null)
            return null;

        IMoniker[] monikers =
            new IMoniker[1];

        while (
            enumMoniker.Next(
                1,
                monikers,
                IntPtr.Zero
            ) == 0
        )
        {{
            IMoniker moniker = monikers[0];

            string path =
                ReadProperty(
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

    public static byte[] Read()
    {{
        IKsControl ks = FindLifeCam();

        if (ks == null)
            return null;

        KSP_NODE prop = new KSP_NODE();

        prop.Property.Set = XuGuid;
        prop.Property.Id = {XU_SELECTOR};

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
            Marshal.AllocHGlobal({XU_SIZE});

        try
        {{
            Marshal.StructureToPtr(
                prop,
                pProp,
                false
            );

            for (int i = 0; i < {XU_SIZE}; i++)
                Marshal.WriteByte(
                    pData,
                    i,
                    0
                );

            int returned;

            int hr = ks.KsProperty(
                pProp,
                propSize,
                pData,
                {XU_SIZE},
                out returned
            );

            if (
                hr < 0 ||
                returned <= 0
            )
                return null;

            byte[] data =
                new byte[returned];

            Marshal.Copy(
                pData,
                data,
                0,
                returned
            );

            return data;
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

while ($true)
{{
    try
    {{
        $data = [Xu22]::Read()

        if ($data -ne $null)
        {{
            $obj = @{{
                unix =
                    [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() /
                    1000.0

                bytes = @(
                    $data |
                    ForEach-Object {{ [int]$_ }}
                )
            }}

            $obj |
                ConvertTo-Json -Compress
        }}
    }}
    catch
    {{
    }}

    Start-Sleep -Milliseconds 100
}}
'''


def xu_reader(proc, q):
    while True:
        line = proc.stdout.readline()

        if not line:
            break

        line = line.strip()

        if not line:
            continue

        try:
            item = json.loads(line)
        except Exception:
            continue

        q.put(item)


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

    proc = None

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
            "Microsoft LifeCam XU selector 22 dynamics test"
        )
        print("=" * 72)

        print(
            f"Capture: "
            f"{cap.get(cv2.CAP_PROP_FRAME_WIDTH):g} x "
            f"{cap.get(cv2.CAP_PROP_FRAME_HEIGHT):g}, "
            f"{cap.get(cv2.CAP_PROP_FPS):g} fps"
        )

        print(
            f"Exposure: "
            f"requested={EXPOSURE_MS:g} ms, "
            f"actual={result['actual_ms']:.6f} ms, "
            f"raw={result['raw']}, "
            f"native={native['raw']}, "
            f"flags=0x{native['flags']:X}"
        )

        print(
            f"XU: node={XU_NODE}, "
            f"selector={XU_SELECTOR}, "
            f"size={XU_SIZE}, "
            f"poll={XU_POLL_INTERVAL:g} s"
        )

        print()
        print("Sequence:")
        for level, seconds in SEQUENCE:
            print(
                f"  {level:>3}   {seconds:g} s"
            )

        print()
        input(
            "Set lamp to OFF and press Enter..."
        )

        q = queue.Queue()

        proc = subprocess.Popen(
            [
                POWERSHELL,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                make_powershell(),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )

        thread = threading.Thread(
            target=xu_reader,
            args=(proc, q),
            daemon=True,
        )

        thread.start()

        time.sleep(1.0)

        for _ in range(8):
            cap.read()

        latest_xu = None
        latest_xu_unix = None

        rows = []

        test_start = time.perf_counter()
        frame_number = 0

        previous_gray = None

        for step_index, (level, duration) in enumerate(
            SEQUENCE,
            start=1,
        ):
            print()
            print("=" * 72)
            print(
                f"STEP {step_index}/{len(SEQUENCE)} "
                f"SET LAMP TO: {level}"
            )
            print("=" * 72)

            step_start = time.perf_counter()
            step_end = step_start + duration

            last_countdown = None

            while time.perf_counter() < step_end:

                while True:
                    try:
                        item = q.get_nowait()
                    except queue.Empty:
                        break

                    data = item.get("bytes")

                    if (
                        isinstance(data, list)
                        and len(data) == XU_SIZE
                    ):
                        latest_xu = data
                        latest_xu_unix = item.get(
                            "unix"
                        )

                remaining = (
                    step_end -
                    time.perf_counter()
                )

                countdown = int(
                    np.ceil(remaining)
                )

                if countdown != last_countdown:
                    print(
                        f"\rLamp {level:>3} | "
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

                roi = center_roi(frame)

                gray = cv2.cvtColor(
                    roi,
                    cv2.COLOR_BGR2GRAY,
                ).astype(np.float32)

                mean = float(np.mean(gray))
                std = float(np.std(gray))

                r_mean = float(
                    np.mean(roi[..., 2])
                )

                g_mean = float(
                    np.mean(roi[..., 1])
                )

                b_mean = float(
                    np.mean(roi[..., 0])
                )

                temporal_noise = None

                if previous_gray is not None:
                    temporal_noise = float(
                        np.std(
                            gray - previous_gray
                        ) / np.sqrt(2.0)
                    )

                previous_gray = gray.copy()

                row = {
                    "time_s":
                        now - test_start,

                    "step":
                        step_index,

                    "step_time_s":
                        now - step_start,

                    "lamp_level":
                        level,

                    "frame":
                        frame_number,

                    "mean":
                        mean,

                    "std":
                        std,

                    "r_mean":
                        r_mean,

                    "g_mean":
                        g_mean,

                    "b_mean":
                        b_mean,

                    "temporal_noise":
                        temporal_noise,

                    "xu_unix":
                        latest_xu_unix,
                }

                for i in range(XU_SIZE):
                    row[f"b{i:02d}"] = (
                        latest_xu[i]
                        if latest_xu is not None
                        else None
                    )

                rows.append(row)

            print()

            native_now = get_native_exposure(
                caps
            )

            print(
                f"Exposure raw="
                f"{native_now['raw']}, "
                f"flags=0x"
                f"{native_now['flags']:X}"
            )

            if latest_xu is not None:
                print(
                    "XU22: "
                    + " ".join(
                        f"{x:02X}"
                        for x in latest_xu
                    )
                )

    finally:
        cap.release()

        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass

    if not rows:
        raise RuntimeError(
            "No data captured."
        )

    fieldnames = list(
        rows[0].keys()
    )

    with OUTPUT.open(
        "w",
        newline="",
        encoding="utf-8",
    ) as f:

        writer = csv.DictWriter(
            f,
            fieldnames=fieldnames,
        )

        writer.writeheader()
        writer.writerows(rows)

    print()
    print(
        f"Saved: {OUTPUT}"
    )


if __name__ == "__main__":
    main()