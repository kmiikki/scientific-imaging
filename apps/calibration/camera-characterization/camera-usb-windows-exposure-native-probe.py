#!/usr/bin/env python3
"""
camera-usb-windows-exposure-native-probe.py

Native DirectShow exposure mode probe.

Queries and optionally sets IAMCameraControl Exposure using explicit
CameraControl_Flags_Manual / CameraControl_Flags_Auto, then reads back both the
raw exposure value and mode flags.

No image is saved and no OpenCV control write is used.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PROGRAM_NAME = "camera-usb-windows-exposure-native-probe.py"

PS_TEMPLATE = r"""
$ErrorActionPreference = "Stop"

$source = @"
using System;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;

[ComImport]
[Guid("62BE5D10-60EB-11D0-BD3B-00A0C911CE86")]
class CreateDevEnum {}

[ComImport]
[Guid("29840822-5B84-11D0-BD3B-00A0C911CE86")]
[InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface ICreateDevEnum
{
    [PreserveSig]
    int CreateClassEnumerator(
        [In] ref Guid pType,
        [Out] out IEnumMoniker ppEnumMoniker,
        int dwFlags
    );
}

[ComImport]
[Guid("55272A00-42CB-11CE-8135-00AA004BB851")]
[InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IPropertyBag
{
    [PreserveSig]
    int Read(
        [MarshalAs(UnmanagedType.LPWStr)] string name,
        [In, Out, MarshalAs(UnmanagedType.Struct)] ref object value,
        IntPtr errorLog
    );

    [PreserveSig]
    int Write(
        [MarshalAs(UnmanagedType.LPWStr)] string name,
        [In, MarshalAs(UnmanagedType.Struct)] ref object value
    );
}

[ComImport]
[Guid("C6E13370-30AC-11D0-A18C-00A0C9118956")]
[InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAMCameraControl
{
    [PreserveSig]
    int GetRange(int property, out int min, out int max, out int step,
                 out int def, out int caps);

    [PreserveSig]
    int Set(int property, int value, int flags);

    [PreserveSig]
    int Get(int property, out int value, out int flags);
}

public static class NativeExposureProbe
{
    const int CameraControl_Exposure = 4;
    const int Manual = 0x1;
    const int Auto = 0x2;

    static readonly Guid VideoInputDeviceCategory =
        new Guid("860BB310-5D01-11D0-BD3B-00A0C911CE86");
    static readonly Guid IPropertyBagGuid =
        new Guid("55272A00-42CB-11CE-8135-00AA004BB851");
    static readonly Guid IUnknownGuid =
        new Guid("00000000-0000-0000-C000-000000000046");

    static string ReadProperty(IMoniker moniker, string name)
    {
        try
        {
            object bagObject;
            Guid iid = IPropertyBagGuid;
            moniker.BindToStorage(null, null, ref iid, out bagObject);
            IPropertyBag bag = (IPropertyBag)bagObject;
            object value = null;
            int hr = bag.Read(name, ref value, IntPtr.Zero);
            return (hr >= 0 && value != null) ? value.ToString() : null;
        }
        catch
        {
            return null;
        }
    }

    static string FlagsText(int flags)
    {
        string s = "";
        if ((flags & Manual) != 0) s += "manual";
        if ((flags & Auto) != 0) s += (s.Length > 0 ? "|auto" : "auto");
        return s.Length > 0 ? s : String.Format("0x{0:X}", flags);
    }

    public static int Run(string nameContains, string mode, int rawValue)
    {
        ICreateDevEnum devEnum = (ICreateDevEnum)new CreateDevEnum();
        IEnumMoniker enumMoniker;
        Guid category = VideoInputDeviceCategory;

        int hr = devEnum.CreateClassEnumerator(ref category, out enumMoniker, 0);
        if (hr == 1 || enumMoniker == null)
        {
            Console.Error.WriteLine("No DirectShow cameras found.");
            return 2;
        }
        if (hr < 0)
            Marshal.ThrowExceptionForHR(hr);

        IMoniker[] monikers = new IMoniker[1];

        while (enumMoniker.Next(1, monikers, IntPtr.Zero) == 0)
        {
            IMoniker moniker = monikers[0];
            string friendly = ReadProperty(moniker, "FriendlyName") ?? "<unknown>";
            string path = ReadProperty(moniker, "DevicePath") ?? "";

            if (!friendly.ToLowerInvariant().Contains(nameContains.ToLowerInvariant()) &&
                !path.ToLowerInvariant().Contains(nameContains.ToLowerInvariant()))
                continue;

            object filter;
            Guid iid = IUnknownGuid;
            moniker.BindToObject(null, null, ref iid, out filter);

            IAMCameraControl cc = filter as IAMCameraControl;
            if (cc == null)
            {
                Console.Error.WriteLine("IAMCameraControl unavailable.");
                return 3;
            }

            int min, max, step, def, caps;
            hr = cc.GetRange(
                CameraControl_Exposure, out min, out max, out step, out def, out caps
            );
            if (hr < 0)
            {
                Console.Error.WriteLine(
                    String.Format("Exposure GetRange failed: 0x{0:X8}", hr)
                );
                return 4;
            }

            int beforeValue, beforeFlags;
            hr = cc.Get(CameraControl_Exposure, out beforeValue, out beforeFlags);
            if (hr < 0)
            {
                Console.Error.WriteLine(
                    String.Format("Exposure Get failed: 0x{0:X8}", hr)
                );
                return 5;
            }

            Console.WriteLine("Camera:        " + friendly);
            Console.WriteLine("DevicePath:    " + path);
            Console.WriteLine(
                String.Format(
                    "Range:         {0}..{1}, step={2}, default={3}, caps={4}",
                    min, max, step, def, FlagsText(caps)
                )
            );
            Console.WriteLine(
                String.Format(
                    "Before:        raw={0}, flags={1}",
                    beforeValue, FlagsText(beforeFlags)
                )
            );

            if (mode == "read")
                return 0;

            int setFlags = mode == "manual" ? Manual : Auto;
            int setValue = mode == "manual" ? rawValue : beforeValue;

            hr = cc.Set(CameraControl_Exposure, setValue, setFlags);
            Console.WriteLine(
                String.Format(
                    "Set:           value={0}, flags={1}, hr=0x{2:X8}",
                    setValue, FlagsText(setFlags), unchecked((uint)hr)
                )
            );

            int afterValue, afterFlags;
            int hr2 = cc.Get(
                CameraControl_Exposure, out afterValue, out afterFlags
            );
            Console.WriteLine(
                String.Format(
                    "After:         raw={0}, flags={1}, hr=0x{2:X8}",
                    afterValue, FlagsText(afterFlags), unchecked((uint)hr2)
                )
            );

            return (hr < 0 || hr2 < 0) ? 6 : 0;
        }

        Console.Error.WriteLine("Matching camera not found.");
        return 7;
    }
}
"@

Add-Type -TypeDefinition $source -Language CSharp
exit [NativeExposureProbe]::Run("__CAMERA__", "__MODE__", __RAW__)
"""


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Probe native DirectShow exposure mode."
    )
    p.add_argument(
        "--camera",
        required=True,
        help="Substring of FriendlyName or DevicePath, e.g. 'HP HD Camera'.",
    )
    p.add_argument(
        "--mode",
        choices=("read", "manual", "auto"),
        default="read",
        help="Read only, force manual, or force auto (default: read).",
    )
    p.add_argument(
        "--raw",
        type=int,
        default=-5,
        help="Raw DirectShow exposure value for --mode manual (default: -5).",
    )
    return p.parse_args()


def main() -> int:
    if sys.platform != "win32":
        print("ERROR: Windows only.", file=sys.stderr)
        return 2

    args = parse_args()
    powershell = shutil.which("powershell") or shutil.which("pwsh")
    if powershell is None:
        print("ERROR: PowerShell not found.", file=sys.stderr)
        return 2

    camera = args.camera.replace('"', '""')
    ps = (
        PS_TEMPLATE
        .replace("__CAMERA__", camera)
        .replace("__MODE__", args.mode)
        .replace("__RAW__", str(args.raw))
    )

    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8-sig",
            suffix=".ps1",
            delete=False,
        ) as handle:
            handle.write(ps)
            temp_path = Path(handle.name)

        result = subprocess.run(
            [
                powershell,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(temp_path),
            ],
            check=False,
        )
        return int(result.returncode)
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink()
            except OSError:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
